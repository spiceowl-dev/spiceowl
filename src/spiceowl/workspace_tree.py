"""Point-in-time library reads and crash recoverable, optimistic working-tree writes."""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import tempfile
import uuid
from contextlib import contextmanager
from copy import copy

from ._platform import file_lock, fsync_dir
from .local_library_templates import (
    MAX_FILE,
    TEXT_EXTS,
    SHA_RE,
    LocalLibraryError,
    atomic_write_json,
    digest,
    relative_path,
    require,
)

CAT = "lib/catalog.json"


def conflict(ok, message):
    require(ok, message, "conflict", 409)


def allowed(path):
    try:
        return Path(relative_path(path)).suffix.lower() in TEXT_EXTS
    except LocalLibraryError:
        return False


def disk(root):
    out = {}
    for parent, dirs, files in os.walk(root / "lib", followlinks=False, onerror=lambda e: raise_io(e)):
        parent = Path(parent)
        conflict(not parent.is_symlink(), "Library directory is a link")
        dirs[:] = [d for d in dirs if not d.startswith(".") and not (parent / d).is_symlink()]
        for name in files:
            p = parent / name
            rel = p.relative_to(root).as_posix()
            if not allowed(rel):
                continue
            conflict(not p.is_symlink() and p.is_file(), "Invalid library path " + rel)
            require(p.stat().st_size <= MAX_FILE, "File too large: " + rel, "too_large", 413)
            out[rel] = p.read_bytes()
    return out


def raise_io(exc):
    raise LocalLibraryError("conflict", "Cannot read workspace: " + str(exc), 409)


def git_files(w, tree):
    """One batch subprocess, including for nested shared cells."""
    if tree == "0" * 40:
        return {}
    listing = w._git("ls-tree", "-rlz", tree, "--", "lib").stdout
    paths, ids = [], []
    for row in listing.split(b"\0"):
        if not row:
            continue
        mode, path = row.decode().split("\t", 1)
        if not allowed(path):
            continue
        bits = mode.split()
        require(bits[0].startswith("100") and int(bits[-1]) <= MAX_FILE, "Unsupported file " + path)
        paths.append(path)
        ids.append(bits[2])
    if not ids:
        return {}
    data = w._git("cat-file", "--batch", stdin_bytes=("\n".join(ids) + "\n").encode()).stdout
    result = {}
    offset = 0
    for p in paths:
        end = data.index(b"\n", offset)
        length = int(data[offset:end].split()[-1])
        result[p] = data[end + 1 : end + 1 + length]
        offset = end + length + 2
    return result


def revision(head, branch, files):
    return digest([head, branch, {k: digest(v) for k, v in files.items()}])


def index_tree(w):
    # Git may update cache-tree extensions on write-tree. Work on a private copy.
    path = Path(w._git("rev-parse", "--path-format=absolute", "--git-path", "index").stdout.decode().strip())
    source = getattr(w, "_cli_index", None) or path
    with tempfile.TemporaryDirectory(prefix="spiceowl-index-") as td:
        index = Path(td) / "index"
        if source.exists():
            index.write_bytes(source.read_bytes())
        result = w._git("write-tree", index=index, check=False)
        require(not result.returncode, "Cannot read staged tree. Resolve index conflicts first.", "invalid_index")
        return result.stdout.decode().strip()


class WorkspaceSnapshot:
    def __init__(self, wf, args=None, *, files=None, base=None):
        args = args or {}
        self.w = wf
        self.mode = args.get("source_mode", "working")
        require(self.mode in ("working", "commit", "run", "index"), "Unknown source mode")
        self.branch = wf._branch() if self.mode in ("working", "index") else None
        self.head = args.get("commit") if self.mode == "commit" else wf._head()
        if self.mode == "commit":
            require(
                isinstance(self.head, str) and SHA_RE.fullmatch(self.head) and self.head != "0" * 40,
                "Expected full commit hash",
            )
            require(
                wf._git("cat-file", "-t", self.head, check=False).stdout.strip() == b"commit",
                "Unknown commit",
            )
        if self.mode == "index":
            self.tree_id = index_tree(wf)
            files = git_files(wf, self.tree_id)
        if self.mode == "run":
            from .workspace_sim import run_snapshot

            self.head, files, self.run_root = run_snapshot(wf, args)
        require(isinstance(self.head, str) and SHA_RE.fullmatch(self.head), "Expected full commit hash")
        self.base = base if base is not None else (git_files(wf, self.head) if self.mode != "run" else files)
        self.files = (
            files if files is not None else (disk(wf.root) if self.mode == "working" else dict(self.base))
        )
        self.rev = revision(self.head, self.branch, self.files)
        self.initial = dict(self.files)
        # Reuse the library's object/ownership rules with pinned bytes throughout a request.
        f = self.view = copy(wf)
        f._head = lambda: self.head
        f._branch = lambda: self.branch
        f._file = lambda p: self.files.get(relative_path(p))
        f._blob = lambda commit, p: self.base.get(relative_path(p))
        f._tracked_files_under = lambda commit, prefix: sorted(
            p for p in self.files if p.startswith(prefix + "/")
        )
        f._write_repo_file = self.put
        f._remove_repo_files = self.remove

    def put(self, p, text):
        rel = relative_path(p)
        if rel not in self.files:
            colliding = next((k for k in self.files if k.casefold() == rel.casefold()), None)
            conflict(colliding is None, f"Case-colliding path already exists: {colliding}")
        self.files[rel] = text.replace("\r\n", "\n").encode()

    def remove(self, paths, **_):
        for p in paths:
            self.files.pop(relative_path(p), None)

    def verify(self):
        if self.mode == "index":
            conflict(self.head == self.w._head() and self.branch == self.w._branch()
                     and self.tree_id == index_tree(self.w), "Staged inputs changed during check")
        if self.mode == "working":
            conflict(
                self.rev == revision(self.w._head(), self.w._branch(), disk(self.w.root)),
                "Workspace changed during operation. Refresh before retrying.",
            )

    def info(self):
        paths, old = self.files.keys(), self.base.keys()
        return dict(
            workspace_id=self.w.workspace_id,
            branch=self.branch,
            base_commit=self.head,
            source_mode=self.mode,
            workspace_revision=revision(self.head, self.branch, self.files),
            catalog_sha256=digest(self.files.get(CAT, b"")),
            modified_files=sorted(p for p in paths & old if self.files[p] != self.base[p]),
            untracked_files=sorted(paths - old),
            deleted_files=sorted(old - paths),
        )

    def check(self, a):
        for key, expected in [
            ("workspace_id", self.w.workspace_id),
            ("workspace_revision", self.rev),
            ("branch", self.branch),
            ("base_commit", self.head),
        ]:
            conflict(a.get(key, expected) == expected, "Workspace changed: " + key)

    def changes_from_base(self):
        return {p for p in self.files.keys() | self.base.keys() if self.files.get(p) != self.base.get(p)}

    def changes(self):
        return {
            p: self.files.get(p)
            for p in self.files.keys() | self.initial.keys()
            if self.files.get(p) != self.initial.get(p)
        }

    def persist(self):
        self.verify()
        changes = self.changes()
        if not changes:
            return None
        before = {p: self.initial.get(p) for p in changes}

        def pack(data):
            return {p: base64.b64encode(v).decode() if v is not None else None for p, v in data.items()}

        checkpoint = uuid.uuid4().hex
        entry = dict(
            id=checkpoint, branch=self.branch, head=self.head, before=pack(before), after=pack(changes)
        )
        journal = self.w.journal / "pending.json"
        atomic_write_json(journal, entry)
        fsync_dir(self.w.journal)
        try:
            for p, v in changes.items():
                conflict(self.w._file(p) == before[p], "Concurrent file change: " + p)
                replace_file(self.w, p, v)
            conflict(
                self.w._head() == self.head
                and self.w._branch() == self.branch
                and disk(self.w.root) == self.files,
                "Workspace changed during write",
            )
            os.replace(journal, self.w.journal / (checkpoint + ".json"))
            fsync_dir(self.w.journal)
        except BaseException:
            recover(self.w)
            raise
        return checkpoint


def replace_file(w, p, data):
    target = w.root / relative_path(p)
    w._safe_repo_path(target)
    if data is None:
        target.unlink(missing_ok=True)
        d = target.parent
        while d != w.root / "lib" and d != w.root:
            try:
                d.rmdir()
            except OSError:
                break
            d = d.parent
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False, prefix=".rnl-") as temp:
        name = Path(temp.name)
        temp.write(data)
        temp.flush()
        os.fsync(temp.fileno())
    try:
        os.replace(name, target)
        fsync_dir(target.parent)
    finally:
        name.unlink(missing_ok=True)


def recover(w):
    journal = w.journal / "pending.json"
    if not journal.exists():
        return
    entry = json.loads(journal.read_bytes())
    conflict(
        w._branch() == entry["branch"] and w._head() == entry["head"], "Interrupted write: branch changed"
    )
    old, new = unpack(entry)
    for p in old:
        conflict(w._file(p) in (old[p], new[p]), "Recovery requires review: " + p)
    for p in old:
        if w._file(p) != old[p]:
            replace_file(w, p, old[p])
    os.replace(journal, w.journal / (entry["id"] + ".aborted.json"))


def unpack(entry):
    return tuple(
        {p: base64.b64decode(v) if v is not None else None for p, v in entry[key].items()}
        for key in ("before", "after")
    )


@contextmanager
def transaction(w):
    w.journal.mkdir(parents=True, exist_ok=True, mode=0o700)
    with file_lock(w.journal / "workspace.lock"):
        recover(w)
        yield


def pending(snapshot, libraries):
    names = {(lib["id"], c["id"]) for lib in libraries for c in lib["cells"]}
    ids = {lib["id"] for lib in libraries}
    return sorted(
        {
            "/".join(parts[:3])
            for p in snapshot.files
            if len(parts := p.split("/")) >= 4 and parts[1] in ids and (parts[1], parts[2]) not in names
        }
    )


REF_KEYS = ("workspace_id", "workspace_revision", "branch", "base_commit", "design_sha256")


def reference(d):
    return {**d["root"], **{k: d[k] for k in REF_KEYS}}


def resolve_workspace(library, ref, *, refresh=False):
    require(
        library and isinstance(ref, dict) and all(ref.get(k) for k in REF_KEYS), "Missing workspace identity"
    )
    args = {k: ref[k] for k in ("workspace_id", "library_id", "cell_id", "view_id")}
    if not refresh:
        args.update({k: ref[k] for k in REF_KEYS})
    d = library.read("read_design", args)
    conflict(refresh or ref["design_sha256"] == d["design_sha256"], "Design changed")
    return d


def canonical_source(d):
    """Preserve the library entry, relative includes and every original source byte."""
    manifest = d["manifest"]
    entry = manifest["entry"]
    return dict(workspace_ref=reference(d), entry_path=entry, netlist_text=d["sources"][entry],
                support_files={p: t for p, t in d["sources"].items() if p != entry},
                external_models=manifest["model_bindings"], aliases=manifest.get("aliases", {}))


def read(w, op, a):
    from .workspace_git import git_read

    if (w.journal / "pending.json").exists():
        with transaction(w):
            pass
    if op == "check_library":
        from .library_check import check_library
        return check_library(w, a)
    require(a.get("source_mode") != "index" or op == "impact", "Index is for check_library and impact")
    s = WorkspaceSnapshot(w, a)
    s.check(a)
    if op in ("workspace_status", "diff", "impact", "commit_preview", "restore_preview", "history"):
        out = git_read(s, op, a)
    elif op == "read_source":
        from .rnl_design import Design

        d = s.view._read("read_design", a)
        meta = d["manifest"]
        entry = meta["entry"]
        graph = Design(
            d["sources"][entry],
            {p: t for p, t in d["sources"].items() if p != entry},
            entry=entry,
            aliases=meta["aliases"],
            external=meta["model_bindings"],
        )
        p = graph.target(file=a.get("file"), cell=a.get("cell"), instance_path=a.get("instance_path"))
        require(a.get("view", "raw") in ("raw", "electrical"), "Expected raw or electrical view")
        if a.get("view") == "electrical":
            from .agent_source import source_page

            conflict(a.get("design_sha256", graph.digest) == graph.digest, "Design changed")
            out = source_page(graph.sources[p], a, p, graph.digest)
        else:
            out = dict(
                file=p, text=graph.sources[p], sha256=digest(s.files[p]), design_sha256=meta["design_sha256"]
            )
    elif op == "preview_unregistered":
        directory = relative_path(a.get("directory"))
        require(directory in pending(s, s.view.catalog()["libraries"]), "Not an unregistered cell")
        out = {"files": {p: digest(v) for p, v in s.files.items() if p.startswith(directory + "/")}}
        if a.get("path"):
            require(a["path"] in out["files"], "Not in the selected directory")
            out["text"] = s.files[a["path"]].decode()
    else:
        out = s.view._read(op, a)
        if op == "delete_preview":
            out["dirty_paths"] = sorted(set(out["files_to_delete"]) & s.changes_from_base())
        if op == "catalog":
            out["pending_registration"] = pending(s, out["libraries"])
        if op == "read_design":
            out["model_status"] = {name: "declared_unverified" for name in out["manifest"]["model_bindings"]}
            out["root"] = {k: a.get(k, "schematic") for k in ("library_id", "cell_id", "view_id")}
            out["design_sha256"] = out["manifest"]["design_sha256"]
    s.verify()
    return {**s.info(), **out}


def execute(w, op, a):
    from .workspace_git import git_write

    require(a.get("source_mode", "working") == "working", "History is read-only")
    s = WorkspaceSnapshot(w)
    s.check(a)
    if op in (
        "apply_changes",
        "register_cell",
        "rename_cell",
        "switch_branch",
        "create_branch",
        "submit_pr",
    ) and a.get("workspace_id"):
        require(
            all(k in a for k in ("workspace_revision", "base_commit", "branch")), "Missing workspace baseline"
        )
    if op == "run_tb_ci":
        from .workspace_sim import evaluate

        return {"state": "complete", "operation": op, "ci_run": evaluate(s, a)}
    if op == "sync_pdk_symbols":
        from .workspace_symbols import execute as symbol_action
        out = symbol_action(s, op, a)
    elif op in (
        "commit",
        "create_branch",
        "switch_branch",
        "restore",
        "register_cell",
        "rename_cell",
        "restore_checkpoint",
        "submit_pr",
        "apply_changes",
        "save_design",
    ):
        out = git_write(s, op, a)
        if op in ("commit", "create_branch", "switch_branch", "submit_pr"):
            return {"state": "complete", "operation": op, **out}
    else:
        out = s.view._execute_draft(op, a)
        out.pop("commit", None)
    token = s.persist()
    if op == "delete_library":
        root = w.root / "lib" / out["library_id"]
        for folder, _, _ in os.walk(root, topdown=False, followlinks=False):
            try:
                Path(folder).rmdir()
            except OSError:
                pass  # Preserve any unregistered files.
    return {**s.info(), **out, "state": "complete", "checkpoint": token, "committed": False}


def watch(manager, emit):
    """Only watch a workspace once opened. Do not bootstrap on a timer."""
    import threading

    stop = threading.Event()

    def ticks():
        try:
            from watchfiles import watch as notifications
        except ImportError:
            notifications = None
        while not stop.is_set():
            w = manager._workflow
            if not w or not notifications:
                if not stop.wait(1.5):
                    yield
                continue
            try:
                for _ in notifications(
                    w.root, stop_event=stop, rust_timeout=2500, yield_on_timeout=True, watch_filter=None
                ):
                    yield
                    if manager._workflow is not w:
                        break
            except OSError:
                notifications = None

    def poll():
        previous = None
        for _ in ticks():
            w = manager._workflow
            if w is None:
                continue
            try:
                with w._lock:
                    head, branch = w._head(), w._branch()
                    rev = revision(head, branch, disk(w.root))
                if previous != (w.workspace_id, rev):
                    emit(
                        "workspace_changed",
                        dict(
                            workspace_id=w.workspace_id,
                            workspace_revision=rev,
                            branch=branch,
                            base_commit=head,
                        ),
                    )
                    previous = (w.workspace_id, rev)
            except (OSError, ValueError):
                previous = None

    worker = threading.Thread(target=poll, daemon=True, name="library-monitor")
    worker.start()

    def close():
        stop.set()
        worker.join()

    return close
