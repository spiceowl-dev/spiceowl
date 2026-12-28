"""Circuit-specific queries over immutable trees and local verification records."""
from copy import copy
import json
import re

from .domain.common import DomainError
from .local_library_deps import inventory, resolve_design
from .local_library_templates import digest, relative_path, require
from .rnl_design import scan
from .rnl_electrical import electrical_text
from .workspace_tree import WorkspaceSnapshot, git_files, conflict, CAT


def change_kind(path, old, new):
    if path.endswith("/library.json"):
        def bindings(raw):
            return json.loads(raw or b"{}").get("model_bindings", {})
        try:
            if bindings(old) != bindings(new):
                return "model_binding"
        except (ValueError, AttributeError):
            pass
        return "metadata"
    if path == CAT:
        return "metadata"
    if path.endswith(".json"):
        return "simulation_config" if "/simulation/" in path else "metadata"
    if not path.endswith((".scs", ".sp", ".cir", ".rnl", ".va", ".v", ".sv")):
        return "metadata"
    if old is None or new is None:
        return "electrical"
    def parts(raw):
        text = electrical_text(raw.decode(errors="replace"), package=path.endswith(".rnl"))
        return [line.strip() for line in text.splitlines()
                if line.strip() and not line.lstrip().startswith(("//", "*"))], text
    left, right = parts(old), parts(new)
    if left[0] != right[0]:
        return "electrical"
    return "layout" if left[1] == right[1] else "semantic"


def impact_query(s, args, *, comparison=False):
    from .workspace_git import impact
    direction = args.get("direction", "upstream")
    require(direction in ("upstream", "downstream", "both"), "Invalid direction")
    if s.mode == "commit" and s.base == s.files and not comparison:
        parent = s.w._git("rev-parse", "--verify", s.head + "^", check=False)
        s = copy(s)
        s.base = git_files(s.w, parent.stdout.decode().strip()) if not parent.returncode else {}
    _, libs = s.view._load_all_manifests(s.head)
    _, _, owners = inventory(libs)
    try:
        previous = WorkspaceSnapshot(s.w, files=s.base, base=s.base)
        _, prior = previous.view._load_all_manifests(previous.head)
        owners = {**inventory(prior)[2], **owners}
    except ValueError:
        pass
    paths = args.get("paths", sorted(s.changes_from_base()))
    require(isinstance(paths, list), "Expected paths[]")
    paths = [relative_path(p) for p in paths]
    if "cell_id" in args or "library_id" in args:
        require("paths" not in args and args.get("cell_id") and args.get("library_id"),
                "Specify paths or a library_id and cell_id")
        paths = [p for p, owner in owners.items() if owner == (args["library_id"], args["cell_id"])]
        require(paths, "Unknown Cell")
    cells = sorted({owners[p] for p in paths if p in owners})
    result = dict(changed_cells=[dict(library_id=l, cell_id=c) for l, c in cells],
                  changes=[dict(file=p, change_kind=change_kind(p, s.base.get(p), s.files.get(p)))
                           for p in paths if s.base.get(p) != s.files.get(p)])
    if direction != "downstream":
        result.update(impact(s, paths))
        result["dependents"] = [r for r in result["dependents"]
                                if (r["library_id"], r["cell_id"]) not in cells]
        evidence = s.w.records.workspace_records(s.w.workspace_id, "ci")
        for row in result["testbenches"]:
            rows = [r for r in evidence if all(r["root"][k] == row[k] for k in ("library_id", "cell_id"))
                    and r["status"] in ("passed", "failed") and r.get("files")]
            row["last_run_id"] = rows[0]["run_id"] if rows else None
            match = next((r for r in rows if all(p in s.files and digest(s.files[p]) == h
                                                  for p, h in r["files"].items())), None)
            if match:
                row.update(status=match["status"], run_id=match["run_id"], checks=match.get("checks", []))
            else:
                row["reason"] = "no_matching_evidence"
        for row in result["dependents"]:
            try:
                graph = resolve_design(s.view, {k: row[k] for k in ("library_id", "cell_id")})
                entry = graph["manifest"]["entry"]
                row["instances"] = [i["name"] for i in scan(entry, graph["sources"][entry]).instances
                                    if any(i["model"].casefold() == c.casefold() for _, c in cells)]
            except (DomainError, ValueError):
                continue
    if direction != "upstream":
        result["dependencies"] = []
        for lid, cid in cells:
            design = resolve_design(s.view, dict(library_id=lid, cell_id=cid,
                                                  view_id=args.get("view_id", "schematic")))
            manifest = design["manifest"]
            result["dependencies"].append(dict(library_id=lid, cell_id=cid,
                files=sorted(design["sources"]), models=sorted(manifest["model_bindings"]),
                external=manifest["external"], entry=manifest["entry"]))
    return result


def local_review(w, args):
    """Read or create local records. No remote operations, staging, or checkout."""
    action = args.get("action")
    records = w.records.workspace_records
    if action in ("list", "get"):
        rows = records(w.workspace_id, "review")
        if action == "list":
            return dict(reviews=[dict(review_id=digest(r), **{k: r.get(k) for k in
                        ("title", "base", "target", "kind", "url")}) for r in rows])
        key = args.get("review_id")
        require(isinstance(key, str) and re.fullmatch("[a-f0-9]{64}", key), "Invalid review_id")
        path = w.records.root_dir / "managed" / w.workspace_id / "review" / (key + ".json")
        require(path.is_file(), "Unknown review")
        record = json.loads(path.read_bytes())
        conflict(digest(record) == key, "Review changed")
        return dict(review_id=key, **record)
    require(action == "create" and not set(args) - {"action", "title", "description", "workspace_id",
            "base_commit", "target_commit", "url"}, "Expected local review create, list or get")
    title = args.get("title")
    require(isinstance(title, str) and title.strip() and len(title) <= 256, "Provide a title")
    require(isinstance(args.get("description", ""), str) and len(args.get("description", "")) <= 8000,
            "Invalid description")
    if "url" in args:
        require(isinstance(args["url"], str) and re.fullmatch(r"https://github\.com/[\w.-]+/[\w.-]+/pull/\d+", args["url"]),
                "Expected a GitHub PR URL")
    base, target = [WorkspaceSnapshot(w, dict(source_mode="commit", commit=args.get(k)))
                    for k in ("base_commit", "target_commit")]
    require(base.head != target.head, "Choose distinct commits")
    w._git("merge-base", "--is-ancestor", base.head, target.head)
    target.base = base.files
    analysis = impact_query(target, {}, comparison=True)
    record = dict(title=title.strip(), description=args.get("description", ""), base=base.head,
                  target=target.head, kind="local", url=args.get("url"), **analysis)
    records(w.workspace_id, "review", record)
    return dict(review_id=digest(record), **record)


def agent_operation(library, op, params, bound=None, *, local=True):
    """Agent-only adapter. Browser commands retain their existing wire contract."""
    from uuid import uuid4
    from .agent_source import bounded_read

    # OA reads require a configured host but no active circuit workspace.
    if op in ("find_symbol", "inspect_symbol"):
        return library.read(op, params)
    if op == "sync_pdk_symbols":
        args = dict(params)
        key = args.pop("idempotency_key", uuid4().hex)
        return library.execute(op, args, key)

    w = library._resolve_workflow() if hasattr(library, "_resolve_workflow") else library
    if hasattr(library, "pdk_lut_path"):
        w.pdk_lut_path = library.pdk_lut_path
    if hasattr(library, "direct_manager"):
        w.direct_manager = library.direct_manager
    args = dict(params)
    page = args.pop("page", None)
    key = args.pop("idempotency_key", uuid4().hex)
    require(args.get("workspace_id", w.workspace_id) == w.workspace_id, "Workspace changed")
    if op == "workspace_info":
        s = WorkspaceSnapshot(w)
        active = None
        if bound and bound.get("workspace_id") == w.workspace_id:
            root = {k: bound[k] for k in ("library_id", "cell_id", "view_id")}
            try:
                cell = s.view._resolve_cell(s.head, root["library_id"], root["cell_id"])[-1]
                view = next(v for v in cell["views"] if v["id"] == root["view_id"])
                active = dict(**root, entry=view["entry"])
            except (ValueError, StopIteration, KeyError):
                active = dict(**root, missing=True)
        s.verify()
        return dict(workspace_id=w.workspace_id, workspace_root=str(w.root) if local else None,
                    library_root="lib", catalog=CAT, workspace_revision=s.rev,
                    branch=s.branch, base_commit=s.head, active_design=active)
    if op == "review":
        result = local_review(w, args)
        if args.get("action") == "create":
            return {k: result[k] for k in ("review_id", "base", "target", "title", "kind")}
    elif op == "restore_design":
        apply = args.pop("apply", False)
        require(type(apply) is bool and "target" not in args, "Expected boolean apply and target_commit")
        args["target"] = args.pop("target_commit", None)
        if apply:
            require(args.get("preview_id") and page is None, "Preview the restore before applying")
            return w.execute("restore", args, key)
        result = w.read("restore_preview", args)
    elif op in ("read_design", "impact", "check_library"):
        result = w.read(op, args)
    else:
        require(op in ("run_tb_ci", "restore_checkpoint", "apply_changes"), "Unsupported operation")
        if op == "run_tb_ci" and bound:
            args = {**bound, **args}
        result = w.execute(op, args, key)
    if isinstance(result.get("owners"), dict):
        result = {**result, "owners": {p: list(owner) if owner else None
                                       for p, owner in result["owners"].items()}}
    if op in ("run_tb_ci", "restore_checkpoint", "apply_changes"):
        return result
    return bounded_read(result, page, op, args)
