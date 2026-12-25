"""Static checks on one pinned library tree. Never prepare a run or change a Git ref."""
import json
import os
from pathlib import Path
import re

from .domain.common import DomainError
from .local_library_deps import inventory, resolve_design
from .local_library_templates import identifier, require
from .rnl_design import scan
from .workspace_tree import CAT, WorkspaceSnapshot, conflict, git_files

INVALID = (DomainError, ValueError, KeyError, TypeError, AttributeError, IndexError)


def inspect_tree(s, args, *, candidate=False):
    diagnostics = []
    files = s.files
    checked = set()
    models = set()
    registered = set()
    focus = args.get("library_id")
    target = args.get("cell_id")
    if s.mode == "run":
        require(not target or focus, "cell_id requires library_id")
        focus = focus or s.run_root["library_id"]
        target = target or s.run_root["cell_id"]
    require(not target or focus, "cell_id requires library_id")

    def issue(code, path, message, severity="error", related=(), line=None):
        location = re.search(r'(lib/[^:\n]+):(\d+)', str(message))
        if location:
            path, line = location[1], int(location[2])
        diagnostics.append(dict(code=code, file=path, line=line, severity=severity,
                                message=str(message), related_paths=sorted(set(related))))

    def inspect_view(lid, cid, view):
        path = view["entry"]
        for p in {path, *view.get("files", [])}:
            if p not in files:
                issue("MISSING_FILE", p, "Candidate missing " + p + "; include its source and manifest",
                      related=[f"lib/{lid}/library.json"])
            elif not files[p].strip() and p.endswith((".scs", ".va", ".rnl", ".json", ".sp", ".cir")):
                issue("EMPTY_FILE", p, "Empty source")
        if path not in files:
            return
        kind = view["kind"]
        if kind == "json" or path.endswith(".json"):
            try:
                config = json.loads(files[path])
                if view["id"] == "simulation" and not isinstance(config, dict):
                    issue("INVALID_CONFIG", path, "Simulation config must be a JSON object")
            except json.JSONDecodeError as exc:
                issue("INVALID_JSON", path, exc, line=exc.lineno)
            return
        if kind not in ("rnl", "spectre", "veriloga"):
            return
        text = files[path].decode()
        unit = scan(path, text)
        if kind == "rnl":
            try:
                design = resolve_design(s.view, dict(library_id=lid, cell_id=cid, view_id=view["id"]))
                models.update(design["manifest"]["model_bindings"])
            except INVALID as exc:
                missing = re.search(r"(?:missing \S+ |Missing library file )(lib/[^\n;]+)", str(exc))
                related = [f"lib/{lid}/library.json"]
                if missing:
                    related.append(missing[1])
                issue("MISSING_REFERENCE" if missing else "INVALID_DESIGN", path, exc, related=related)
            depth = 0
            for n, line in enumerate(text.splitlines(), 1):
                if depth or re.match(r'^\s*(?://|\*)\s*@RNL\b', line):
                    body = re.sub(r'"(?:\\.|[^"\\])*"', '', line)
                    depth += body.count("{") - body.count("}")
                    if depth < 0 or (depth and not line.lstrip().startswith(("//", "*"))):
                        issue("INVALID_RNL_BLOCK", path, "Unbalanced RNL block", line=n)
                        depth = 0
                if re.match(r'^\s*(?://|\*)\s*@RNL\b', line):
                    version = re.search(r'@VERSION\("([^"]+)"\)', line)
                    if version and version[1] not in ("0.3", "0.4"):
                        issue("UNKNOWN_RNL_VERSION", path, version[1], "warning", line=n)
            if depth:
                issue("INVALID_RNL_BLOCK", path, "Unclosed RNL block", line=len(text.splitlines()))
        if path not in s.base or files[path] == s.base[path]:
            return
        try:
            old = scan(path, s.base[path].decode())
        except (DomainError, UnicodeError):
            return
        if old.name and (old.name, old.ports) != (unit.name, unit.ports):
            for parent in registered:
                if parent != path and parent.endswith(".scs") and parent in files and files[parent] == s.base.get(parent):
                    src = scan(parent, files[parent].decode())
                    if any(i["model"].casefold() == old.name.casefold() for i in src.instances):
                        issue("STALE_INTERFACE", parent, "Update parent interface: " + parent, related=[path])

    try:
        cat, libs = s.view._load_all_manifests(s.head)
        registered, _, owners = inventory(libs)
        if len({p.casefold() for p in registered}) != len(registered):
            issue("CASE_COLLISION", CAT, "Case collision")
        selected = None
        if s.mode == "run":
            selected = {owners[p] for p in files if p in owners}
            selected.add((s.run_root["library_id"], s.run_root["cell_id"]))
        elif target:
            selected = {(focus, target)}
            try:
                design = resolve_design(s.view, dict(library_id=focus, cell_id=target,
                                                      view_id=args.get("view_id", "schematic")))
                selected.update(o for o in design["owners"].values() if o)
            except INVALID:
                pass  # Report the failing view below.
        for lid, manifest in libs.items():
            if focus and not selected and lid != focus:
                continue
            header = f"lib/{lid}/library.json"
            if sum(x["id"] == lid and x["manifest"] == header for x in cat["libraries"]) != 1:
                issue("INVALID_CATALOG", CAT, "Invalid catalog entry " + lid)
            seen = set()
            for cell in manifest["cells"]:
                cid = identifier(cell["id"])
                if selected is not None and (lid, cid) not in selected:
                    continue
                checked.add((lid, cid))
                if cid.casefold() in seen:
                    issue("DUPLICATE_CELL", header, "Duplicate cell " + cid)
                seen.add(cid.casefold())
                views = cell["views"]
                if not views or len({v["id"] for v in views}) != len(views):
                    issue("INVALID_VIEWS", header, "Missing or duplicate views for " + cid)
                for view in views:
                    try:
                        inspect_view(lid, cid, view)
                    except INVALID as exc:
                        issue("INVALID_VIEW", view.get("entry", header), exc)
        if (focus and focus not in libs) or (target and (focus, target) not in checked):
            issue("UNKNOWN_CELL", CAT, "Unknown library or Cell")
        if not candidate and s.mode != "run" and not target:
            for p in sorted(files.keys() - registered):
                if focus and not p.startswith(f"lib/{focus}/"):
                    continue
                if p.endswith((".scs", ".va", ".rnl", ".sp", ".cir", "/library.json")) and not any(
                        p == f"lib/{lid}/library.json" for lid in libs):
                    issue("UNREGISTERED_FILE", p, "Missing manifest registration for " + p)
    except INVALID as exc:
        issue("INVALID_MANIFEST", CAT, exc)
        for p, data in files.items():
            if p == CAT or p.endswith("/library.json"):
                try:
                    json.loads(data)
                except (UnicodeError, ValueError) as cause:
                    issue("INVALID_JSON", p, cause, line=getattr(cause, "lineno", None))
    return registered, diagnostics, checked, models


def validate(s, files):
    """GUI commits and transactions share the same static checks."""
    snapshot = WorkspaceSnapshot(s.w, files=files, base=s.base)
    registered, rows, _, _ = inspect_tree(snapshot, {}, candidate=True)
    for row in rows:
        conflict(row["severity"] != "error", row["message"])
    return registered


def check_library(w, args):
    s = WorkspaceSnapshot(w, args)
    s.check(args)
    if s.mode == "commit":
        parent = w._git("rev-parse", "--verify", s.head + "^", check=False)
        if not parent.returncode:
            s.base = git_files(w, parent.stdout.decode().strip())
    _, rows, checked, models = inspect_tree(s, args)
    s.verify()
    errors = sum(r["severity"] == "error" for r in rows)
    return dict(valid=not errors, source_mode=s.mode, workspace_id=w.workspace_id,
                tree_id=getattr(s, "tree_id", s.rev), base_commit=s.head,
                summary=dict(errors=errors, warnings=len(rows)-errors, cells=len(checked)),
                diagnostics=rows, coverage=dict(rnl="version_blocks_and_references_only",
                geometry="unverified", simulation_config="json_syntax_and_registered_files",
                host_bindings="unverified", declared_models=sorted(models)))


def add_check_parser(commands):
    cmd = commands.add_parser("check", help="Statically check a circuit library without launching simulations.")
    group = cmd.add_mutually_exclusive_group()
    group.add_argument("--staged", action="store_true")
    group.add_argument("--ref")
    group.add_argument("--run")
    cmd.add_argument("--library")
    cmd.add_argument("--cell")
    cmd.add_argument("--json", action="store_true")
    cmd.add_argument("--workspace", type=Path)


def cli_check(args):
    from .local_library import LocalLibraryWorkflow
    cwd = Path.cwd()
    root = args.workspace or next((p for p in (cwd, *cwd.parents) if (p / ".git").exists()), cwd)
    try:
        w = LocalLibraryWorkflow(root, args.data_dir)
        params = {}
        if args.staged:
            params["source_mode"] = "index"
            if os.environ.get("GIT_INDEX_FILE"):
                w._cli_index = Path(os.environ["GIT_INDEX_FILE"]).resolve(strict=True)
        elif args.ref:
            ref = w._git("rev-parse", "--verify", "--end-of-options", args.ref + "^{commit}")
            params.update(source_mode="commit", commit=ref.stdout.decode().strip())
        elif args.run:
            params.update(source_mode="run", run_id=args.run)
        if args.library:
            params["library_id"] = args.library
        if args.cell:
            params["cell_id"] = args.cell
        result = check_library(w, params)
    except (ValueError, OSError, DomainError) as exc:
        print(json.dumps(dict(valid=False, error=str(exc))) if args.json else str(exc))
        return 2
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    else:
        for row in result["diagnostics"]:
            print(f"{row['file']}:{row['line'] or '-'} {row['severity']} {row['code']} {row['message']}")
        print(result["summary"], result["coverage"])
    return 0 if result["valid"] else 1
