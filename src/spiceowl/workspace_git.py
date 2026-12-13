"""Worktree operations. Only the explicit commit endpoint advances a branch."""

from __future__ import annotations

import difflib
import json
import os
import posixpath
import re
import subprocess
import tempfile
from pathlib import Path

from .domain.common import DomainError
from .local_library_deps import inventory, resolve_design, save_design, find_dependents
from .local_library_templates import (
    branch_name,
    identifier,
    digest,
    relative_path,
    require,
    LocalLibraryError,
    validate_text_content,
    atomic_write_json,
    safe_subckt_id,
)
from .workspace_tree import WorkspaceSnapshot, conflict, allowed, unpack, git_files
from .rnl_design import scan
from ._platform import windows_no_window_kwargs


def status(s):
    info = s.info()
    staged = set(
        s.w._git("diff", "--cached", "--name-only", "-z", "--", "lib").stdout.decode().strip("\0").split("\0")
    ) - {""}
    conflicts = set(
        s.w._git("diff", "--name-only", "--diff-filter=U", "-z", "--", "lib")
        .stdout.decode()
        .strip("\0")
        .split("\0")
    ) - {""}
    rows = []
    for p in sorted(
        set(info["untracked_files"] + info["modified_files"] + info["deleted_files"]) | staged | conflicts
    ):
        if not allowed(p):
            continue
        kind = "D" if p not in s.files else "A" if p not in s.base else "M"
        old = (
            next((x for x in info["deleted_files"] if s.base[x] == s.files[p]), None) if kind == "A" else None
        )
        rows.append(
            dict(
                path=p,
                status="U" if p in conflicts else "R" if old else kind,
                old_path=old,
                staged=p in staged,
                conflict=p in conflicts,
            )
        )
    return rows


def changeset(s, paths):
    return [
        {
            "path": p,
            "category": category(p, s.base.get(p), s.files.get(p)),
            "diff": "".join(
                difflib.unified_diff(
                    (s.base.get(p) or b"").decode().splitlines(True),
                    (s.files.get(p) or b"").decode().splitlines(True),
                    "a/" + p,
                    "b/" + p,
                )
            ),
        }
        for p in paths
    ]


def category(p, a, b):
    if p.endswith(".json"):
        return "configuration"
    if p.endswith((".va", ".v", ".sv")):
        return "model"

    def electrical(t):
        return [
            x.strip()
            for x in (t or b"").splitlines()
            if x.strip() and not x.lstrip().startswith((b"//", b"*"))
        ]

    return "layout" if electrical(a) == electrical(b) else "electrical"


def edge_reader(s):
    # Only derived edges are cached. Never use this index to validate a
    # mutation, create a commit, or generate simulator input.
    from types import SimpleNamespace

    folder = s.w.state / "library-edges" / s.w.workspace_id
    path = folder / "references.json"
    try:
        prior = json.loads(path.read_bytes())
        if not isinstance(prior, dict):
            prior = {}
    except (OSError, ValueError):
        prior = {}
    entries = {}

    def edges(p, data):
        key = digest(["v1", p, digest(data)])
        cached = prior.get(key)
        if (
            not isinstance(cached, dict)
            or not isinstance(cached.get("targets"), list)
            or not all(isinstance(t, str) for t in cached["targets"])
        ):
            unit = scan(p, data.decode())
            cached = dict(targets=[r["target"] for r in unit.references])
        entries[key] = cached
        return SimpleNamespace(references=[dict(target=t) for t in cached["targets"]], instances=[])

    def save():
        if entries and entries != prior:
            try:
                atomic_write_json(path, entries)
            except OSError:
                pass

    return edges, save


def impact(s, paths):
    hits, errors = {}, []
    edges, save = edge_reader(s)
    for files in [s.base, s.files]:
        key = digest([sorted(paths), sorted((p, digest(v)) for p, v in files.items())])
        if key in s.w._impact_cache:
            rows = s.w._impact_cache[key]
        else:
            tmp = WorkspaceSnapshot(s.w, files=files, base=s.base)
            try:
                _, libs = tmp.view._load_all_manifests(tmp.head)
                touched = set(paths)
                for lib, m in libs.items():
                    if "lib/" + lib + "/library.json" in touched:
                        old = s.base.get("lib/" + lib + "/library.json")
                        new = s.files.get("lib/" + lib + "/library.json")
                        if old and new:
                            old_models = json.loads(old).get("model_bindings", {})
                            new_models = json.loads(new).get("model_bindings", {})
                            affected = {
                                k
                                for k in old_models.keys() | new_models.keys()
                                if old_models.get(k) != new_models.get(k)
                            }
                            if affected:
                                for p, data in files.items():
                                    if p.endswith(".scs") and any(
                                        i["model"] in affected for i in scan(p, data.decode()).instances
                                    ):
                                        touched.add(p)
                    for cell in m["cells"]:
                        if any(v["entry"] in paths and v["kind"] == "json" for v in cell["views"]):
                            touched.update(v["entry"] for v in cell["views"])
                result = find_dependents(
                    None,
                    libs,
                    files.get,
                    scope="changes",
                    library_id="",
                    files_to_delete=touched,
                    limit=None,
                    edge_cache=edges,
                )
                rows = []
                for row in result["dependents"]:
                    c = next(c for c in libs[row["library_id"]]["cells"] if c["id"] == row["cell_id"])
                    tb = c.get("kind") == "testbench" or any(v["id"] == "simulation" for v in c["views"])
                    rows.append({**row, "testbench": tb})
                if len(s.w._impact_cache) > 64:
                    s.w._impact_cache.clear()
                s.w._impact_cache[key] = rows
            except (LocalLibraryError, DomainError, ValueError, KeyError) as exc:
                errors.append(str(exc))
                continue
        for row in rows:
            hits[row["library_id"], row["cell_id"]] = row
    save()
    return dict(
        dependents=list(hits.values()),
        testbenches=[dict(r, status="pending") for r in hits.values() if r["testbench"]],
        issues=errors,
    )


def validate(s, files):
    """Validate candidate tree, never consult unselected worktree files."""
    wf = WorkspaceSnapshot(s.w, files=files, base=s.base).view
    cat, libs = wf._load_all_manifests(s.head)
    registered, _, _ = inventory(libs)
    for p in registered:
        conflict(p in files, "Candidate missing " + p + "; include its source and manifest")
    conflict(len({p.casefold() for p in registered}) == len(registered), "Case collision")
    for lib, m in libs.items():
        conflict(
            sum(x["id"] == lib and x["manifest"] == f"lib/{lib}/library.json" for x in cat["libraries"]) == 1,
            "Invalid catalog entry " + lib,
        )
        conflict(len({c["id"].casefold() for c in m["cells"]}) == len(m["cells"]), "Duplicate cell")
        for c in m["cells"]:
            for v in c["views"]:
                path = v["entry"]
                if v["kind"] == "json":
                    try:
                        json.loads(files[path])
                    except ValueError as ex:
                        raise LocalLibraryError("invalid_design", path + ": " + str(ex), 409) from ex
                if v["kind"] not in ("rnl", "spectre", "veriloga"):
                    continue
                if v["kind"] == "rnl":
                    resolve_design(wf, dict(library_id=lib, cell_id=c["id"], view_id=v["id"]))
                unit = scan(path, files[path].decode())
                if path in s.base and files[path] != s.base[path]:
                    try:
                        old = scan(path, s.base[path].decode())
                    except DomainError:
                        continue  # Explicit migration from legacy inline definitions.
                    if old.name and (old.name, old.ports) != (unit.name, unit.ports):
                        for parent in registered:
                            if not parent.endswith(".scs") or parent == path:
                                continue
                            if files[parent] == s.base.get(parent):
                                src = scan(parent, files[parent].decode())
                                conflict(
                                    not any(
                                        i["model"].casefold() == old.name.casefold() for i in src.instances
                                    ),
                                    "Update parent interface: " + parent,
                                )
    return registered


def candidate(s, a, commit=False):
    w = s.w
    require(s.branch and isinstance(a.get("paths"), list) and a["paths"], "Select paths on a branch")
    paths = sorted({relative_path(p) for p in a["paths"]})
    conflict(
        all(p.startswith("lib/") and allowed(p) and (p in s.files or p in s.base) for p in paths),
        "Invalid change set",
    )
    conflict(not w._git("ls-files", "-u").stdout, "Resolve index conflicts first")
    selected_index = w._git("ls-files", "--stage", "-z", "--", *paths).stdout
    modes = a.get("versions", {})
    staged = set(w._git("diff", "--cached", "--name-only", "-z", "--", *paths).stdout.decode().split("\0"))
    with tempfile.TemporaryDirectory(prefix="rnl-index-") as td:
        idx = Path(td) / "index"
        w._git("read-tree", "--empty" if s.head == "0" * 40 else s.head, index=idx)
        items = []
        for p in paths:
            data = s.files.get(p)
            if p in staged:
                r = w._git("show", ":" + p, check=False)
                cached = r.stdout if not r.returncode else None
                conflict(
                    data == cached or modes.get(p) in ("index", "working"),
                    "Select index or working version: " + p,
                )
                if modes.get(p) == "index":
                    data = cached
            if data is None:
                items.append("0 " + "0" * 40 + "\t" + p)
            else:
                validate_text_content(p, data.decode())
                oid = w._git("hash-object", "-w", "--stdin", stdin_bytes=data).stdout.decode().strip()
                items.append("100644 " + oid + "\t" + p)
        w._git(
            "update-index", "-z", "--index-info", index=idx, stdin_bytes=("\0".join(items) + "\0").encode()
        )
        tree = w._git("write-tree", index=idx).stdout.decode().strip()
        conflict(
            s.head == "0" * 40 or tree != w._git("rev-parse", "HEAD^{tree}").stdout.decode().strip(),
            "No change selected",
        )
        proposed = git_files(w, tree)
        try:
            registered = validate(s, proposed)
            for p in paths:
                if p in proposed and p.endswith((".scs", ".va", ".rnl")):
                    conflict(p in registered, "Missing manifest registration for " + p)
        except (LocalLibraryError, DomainError, KeyError, ValueError) as ex:
            # Offer affected parents and registration files, never unrelated edits.
            affected = impact(s, paths)["dependents"]
            owners = {tuple(p.split("/")[1:3]) for p in paths}
            owners.update((row["library_id"], row["cell_id"]) for row in affected)
            manifests = {"lib/" + pair[0] + "/library.json" for pair in owners if pair}
            related = sorted(
                p
                for p in s.changes_from_base()
                if p not in paths
                and (p == "lib/catalog.json" or p in manifests or tuple(p.split("/")[1:3]) in owners)
            )
            raise LocalLibraryError("invalid_candidate", str(ex), 409, {"related_paths": related}) from ex
        token = digest([w.workspace_id, s.head, s.branch, tree, s.rev, paths, digest(selected_index)])
        if not commit:
            return dict(preview_id=token, tree=tree, paths=paths, **impact(s, paths))
        conflict(a.get("preview_id") == token, "Commit preview expired")
        title = a.get("message", "").strip()
        require(title and len(title) <= 4000, "Provide a commit message")
        s.verify()
        new = (
            w._git(
                "commit-tree",
                tree,
                *([] if s.head == "0" * 40 else ["-p", s.head]),
                "-m",
                title,
                identity=w._identity(),
            )
            .stdout.decode()
            .strip()
        )
        # Serialize with ordinary Git clients. Keep every unrelated staged entry.
        real = Path(
            w._git("rev-parse", "--path-format=absolute", "--git-path", "index").stdout.decode().strip()
        )
        lock = real.with_name(real.name + ".lock")
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError as exc:
            raise LocalLibraryError("conflict", "Git index is busy", 409) from exc
        try:
            with os.fdopen(fd, "wb") as stream:
                conflict(
                    selected_index == w._git("ls-files", "--stage", "-z", "--", *paths).stdout,
                    "Staged content changed",
                )
                real_index = Path(td) / "real"
                if real.exists():
                    real_index.write_bytes(real.read_bytes())
                w._git(
                    "update-index",
                    "-z",
                    "--index-info",
                    index=real_index,
                    stdin_bytes=("\0".join(items) + "\0").encode(),
                )
                stream.write(real_index.read_bytes())
                stream.flush()
                os.fsync(stream.fileno())
            s.verify()
            w._git("update-ref", "-m", title.splitlines()[0], "refs/heads/" + s.branch, new, s.head)
            try:
                os.replace(lock, real)
            except OSError:
                w._git("update-ref", "refs/heads/" + s.branch, s.head, new)
                raise
        finally:
            lock.unlink(missing_ok=True)
        return dict(
            commit=new, base_commit=new, previous_commit=s.head, branch=s.branch, files=paths, committed=True
        )


def restore(s, a):
    mode = a.get("scope", "cell")
    require(mode in ("cell", "design"), "Invalid restore scope")
    old = WorkspaceSnapshot(s.w, dict(source_mode="commit", commit=a.get("target")))
    _, libs = old.view._load_all_manifests(old.head)
    _, current = s.view._load_all_manifests(s.head)
    lid, cid = identifier(a.get("library_id")), identifier(a.get("cell_id"))
    selected = {(lid, cid)}
    if mode == "design":
        design = resolve_design(
            old.view, dict(library_id=lid, cell_id=cid, view_id=a.get("view_id", "schematic"))
        )
        selected.update(tuple(x) for x in design["owners"].values() if x)
        for lib, manifest in libs.items():
            for model in design["manifest"]["model_bindings"]:
                if model in manifest.get("model_bindings", {}) and lib in current:
                    if manifest["model_bindings"][model] != current[lib].get("model_bindings", {}).get(model):
                        current[lib].setdefault("model_bindings", {})[model] = manifest["model_bindings"][
                            model
                        ]
                        s.put(
                            "lib/" + lib + "/library.json",
                            json.dumps(current[lib], ensure_ascii=False, indent=2) + "\n",
                        )
        for p in design["sources"]:
            s.files[p] = old.files[p]
    for lib, name in sorted(selected):
        require(lib in current and lib in libs, "Restore containing library first")
        record = next((x for x in libs[lib]["cells"] if x["id"] == name), None)
        require(record, "Unknown historical cell")
        cells = current[lib]["cells"]
        prior = next((c for c in cells if c["id"] == name), None)
        prefix = "lib/" + lib + "/" + name + "/"
        for path in s.w._cell_paths(record):
            if path.startswith(prefix):
                s.files[path] = old.files[path]
        if prior != record:
            if prior:
                for p in s.w._cell_paths(prior) - s.w._cell_paths(record):
                    if p.startswith(prefix):
                        s.files.pop(p, None)
                cells[cells.index(prior)] = record
            else:
                cells.append(record)
            s.put(
                "lib/" + lib + "/library.json", json.dumps(current[lib], ensure_ascii=False, indent=2) + "\n"
            )
    changes = sorted(s.changes())
    return dict(
        files=changes,
        preview_id=digest([s.rev, a["target"], mode, changes, s.info()["workspace_revision"]]),
        **impact(s, changes),
    )


def git_read(s, op, a):
    if op in ("commit_preview", "restore_preview", "workspace_status"):
        require(s.mode == "working", "Use working mode for mutation previews and status")
    if op == "commit_preview":
        return candidate(s, a)
    if op == "restore_preview":
        result = restore(s, a)
        s.files = dict(s.initial)
        return result
    if op == "history":
        if s.head == "0" * 40:
            return {"history": []}
        rows = s.w._git("log", "-100", "--format=%H%x09%at%x09%s", "--", "lib").stdout.decode().splitlines()
        return {"history": [dict(zip(("commit", "timestamp", "title"), r.split("\t", 2))) for r in rows]}
    paths = [relative_path(p) for p in a.get("paths", sorted(s.changes_from_base()))]
    if op == "diff":
        return {"files": changeset(s, paths)}
    if op == "impact":
        return impact(s, paths)
    from .workspace_tree import pending

    def records(prefix):
        return s.w.records.workspace_records(s.w.workspace_id, prefix)

    scope = impact(s, paths)
    ci = records("ci")
    # A commit does not clear pending verification. Re-evaluate against its parent.
    if s.head != "0" * 40:
        parent = s.w._git("rev-parse", "--verify", s.head + "^", check=False)
        if not parent.returncode:
            last = git_files(s.w, parent.stdout.decode().strip())
            extra = {p for p in last.keys() | s.base.keys() if last.get(p) != s.base.get(p)}
            from copy import copy

            prev = copy(s)
            prev.base = last
            previous = impact(prev, extra)
            current = {(r["library_id"], r["cell_id"]) for r in scope["testbenches"]}
            scope["testbenches"].extend(
                r for r in previous["testbenches"] if (r["library_id"], r["cell_id"]) not in current
            )
    for row in scope["testbenches"]:
        row["last_result"] = next(
            (
                r
                for r in ci
                if r["root"]["library_id"] == row["library_id"]
                and r["root"]["cell_id"] == row["cell_id"]
                and r["status"] in ("passed", "failed")
            ),
            None,
        )
        evidence = row["last_result"]
        if (
            evidence
            and evidence.get("files")
            and all(p in s.files and digest(s.files[p]) == h for p, h in evidence["files"].items())
        ):
            row["status"] = evidence["status"]
    return {
        "changes": status(s),
        "branches": s.view.branches()["branches"],
        **scope,
        "pending_registration": pending(s, s.view.catalog()["libraries"]),
        "reviews": records("review"),
        "ci_runs": ci,
    }


def git_write(s, op, a):
    w = s.w
    if op == "commit":
        return candidate(s, a, True)
    if op in ("switch_branch", "create_branch"):
        name = branch_name(a["name"])
        require(not name.startswith("-"), "Invalid branch")
        s.verify()
        if op == "switch_branch":
            conflict(
                w._git("show-ref", "--verify", "--quiet", "refs/heads/" + name, check=False).returncode == 0,
                "Unknown branch",
            )
            if w._git("status", "--porcelain").stdout:
                conflict(a.get("stash") is True, "Uncommitted changes. Commit or explicitly stash.")
                w._git("stash", "push", "-u", "-m", "AInalog " + str(s.branch), identity=w._identity())
            w._git("switch", "--no-guess", name)
        else:
            w._git("switch", "-c", name)
        return dict(branch=w._branch(), base_commit=w._head())
    if op == "restore":
        result = restore(s, a)
        conflict(result["preview_id"] == a.get("preview_id"), "Restore preview expired")
        validate(s, s.files)
        return result
    if op == "restore_checkpoint":
        key = a.get("checkpoint", "")
        require(re.fullmatch("[0-9a-f]{32}", key), "Invalid checkpoint")
        old, new = unpack(json.loads((w.journal / (key + ".json")).read_bytes()))
        for p, v in old.items():
            conflict(s.files.get(p) == new[p], "Source changed: " + p)
            if v is None:
                s.files.pop(p, None)
            else:
                s.files[p] = v
        return {"files": list(old)}
    if op == "submit_pr":
        conflict(a.get("base_commit") == s.head, "Select the exact target commit")
        return review(s, a)
    if op in ("register_cell", "rename_cell"):
        return manage_cell(s, op, a)
    if a.get("allow_invalid") or a.get("file_edit"):
        return raw_edit(s, a)
    return save_design(s.view, a)


def raw_edit(s, a):
    """Explicit raw editor, including correction of a temporarily incomplete source."""
    _, libs = s.view._load_all_manifests(s.head)
    _, _, owners = inventory(libs)
    changes = a.get("changes")
    require(
        isinstance(changes, dict) and changes and a.get("workspace_revision") == s.rev,
        "Missing edit baseline",
    )
    for path, t in changes.items():
        require(path in owners and path in s.files, "Unowned file")
        conflict(digest(s.files[path]) == a.get("hashes", {}).get(path), "Source changed: " + path)
        validate_text_content(path, t)
        s.put(path, t)
    try:
        validate(s, s.files)
        issues = []
    except (LocalLibraryError, DomainError, ValueError, KeyError) as exc:
        if not a.get("allow_invalid"):
            raise
        issues = [str(exc)]
    return dict(files=list(changes), issues=issues, valid=not issues)


def manage_cell(s, op, a):
    lid, cid = identifier(a.get("library_id")), identifier(a.get("cell_id"))
    path = f"lib/{lid}/library.json"
    _, libs = s.view._load_all_manifests(s.head)
    m = libs[lid]
    prefix = f"lib/{lid}/{cid}/"
    if op == "register_cell":
        record = a["cell"]
        require(
            record["id"] == cid and record["directory"] == prefix[:-1] and record["views"],
            "Provide complete cell registration",
        )
        require(not any(c["id"] == cid for c in m["cells"]), "Cell exists")
        for f in s.w._cell_paths(record):
            require(f.startswith(prefix) and f in s.files, "Missing source " + f)
        m["cells"].append(record)
        s.put(path, json.dumps(m, indent=2, ensure_ascii=False) + "\n")
    else:
        rename(s, libs, lid, cid, identifier(a["new_cell_id"]))
    validate(s, s.files)
    return {"files": sorted(s.changes())}


def rename(s, libs, lid, cid, new):
    from .local_library_deps import clone_text

    old_dir = f"lib/{lid}/{cid}"
    new_dir = f"lib/{lid}/{new}"
    require(not any(c["id"].casefold() == new.casefold() for c in libs[lid]["cells"]), "Cell exists")
    cell = next((c for c in libs[lid]["cells"] if c["id"] == cid), None)
    require(cell is not None, "No such Cell")
    paths = {
        p: p.replace(old_dir + "/", new_dir + "/", 1)
        for p in s.w._cell_paths(cell)
        if p.startswith(old_dir + "/")
    }
    require(all(p not in s.files for p in paths.values()), "Rename collision")
    registered, _, _ = inventory(libs)
    for p in registered:
        if p.endswith((".scs", ".va", ".rnl")):
            body = s.files[p].decode()
            unit = scan(p, body)
            lines = body.splitlines(keepends=True)
            for ref in unit.references:
                if not ref.get("line"):
                    continue
                t = posixpath.normpath(posixpath.join(posixpath.dirname(p), ref["target"]))
                if t in paths:
                    idx = ref["line"] - 1
                    rel = posixpath.relpath(paths[t], posixpath.dirname(paths.get(p, p)))
                    lines[idx] = lines[idx].replace(ref["target"], rel, 1)
            if any(
                posixpath.normpath(posixpath.join(posixpath.dirname(p), r["target"])) in paths
                for r in unit.references
            ):
                for inst in unit.instances:
                    if inst["model"] == safe_subckt_id(cid):
                        idx = inst["line"] - 1
                        lines[idx] = re.sub(
                            r"(\)\s*)" + re.escape(inst["model"]) + r"\b",
                            r"\g<1>" + safe_subckt_id(new),
                            lines[idx],
                        )
            body = "".join(lines)
            if p in paths:
                body = clone_text(body, p, paths[p], old_dir, new_dir, cid, new)
            s.files[p] = body.encode()
    for p, q in paths.items():
        s.files[q] = s.files.pop(p)
    cell.update(id=new, name=new, directory=new_dir)
    for lib, m in libs.items():
        before = json.dumps(m)
        for c in m["cells"]:
            if "readme" in c:
                c["readme"] = paths.get(c["readme"], c["readme"])
            for view in c["views"]:
                view["entry"] = paths.get(view["entry"], view["entry"])
                view["files"] = [paths.get(p, p) for p in view.get("files", [])]
                if c is cell and view.get("level") == safe_subckt_id(cid):
                    view["level"] = safe_subckt_id(new)
                if view.get("aliases"):
                    view["aliases"] = {k: paths.get(v, v) for k, v in view["aliases"].items()}
        if before != json.dumps(m) or lib == lid:
            s.put("lib/" + lib + "/library.json", json.dumps(m, indent=2, ensure_ascii=False) + "\n")


def review(s, a):
    title = a.get("title", "").strip()
    base = a.get("base_commit_for_review")
    require(title and base and re.fullmatch("[0-9a-f]{40}", base) and base != s.head, "Choose base and title")
    w = s.w
    w._git("merge-base", "--is-ancestor", base, s.head)
    s.verify()
    record = dict(title=title, base=base, target=s.head, branch=s.branch, kind="local")
    if a.get("publish") is True:
        branch = branch_name(a.get("base_branch"))
        require(s.branch and branch != s.branch and not branch.startswith("-"), "Select different branches")
        conflict(
            w._git("rev-parse", "refs/remotes/origin/" + branch).stdout.decode().strip() == base,
            "Remote base changed",
        )
        # Explicit publish only. Never push a working tree or include local untracked files.
        for cmd in (
            ["git", "push", "origin", s.head + ":refs/heads/" + s.branch],
            [
                "gh",
                "pr",
                "create",
                "--base",
                branch,
                "--head",
                s.branch,
                "--title",
                title,
                "--body",
                a.get("body", ""),
            ],
        ):
            r = subprocess.run(cmd, cwd=w.root, timeout=90, capture_output=True, **windows_no_window_kwargs())
            conflict(r.returncode == 0, "Publish incomplete. Check remote state before retrying.")
        record.update(kind="github", url=r.stdout.decode().strip())
    w.records.workspace_records(w.workspace_id, "review", record)
    return record
