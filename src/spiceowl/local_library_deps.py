"""Dependency scanning and file-ownership helpers for deleting local circuit libraries, cells, and views."""

from __future__ import annotations

from collections.abc import Callable
import posixpath
import re

from spiceowl.domain.common import DomainError
from spiceowl.rnl_design import Design, scan, split_export, statements, SUB, ENDS, INST
from spiceowl.local_library_templates import identifier, relative_path, safe_subckt_id, require, LocalLibraryError

DELETE_SCOPES = frozenset({"library", "cell", "view"})
MAX_DEPENDENTS = 50


def _view_all_refs(view: dict) -> set[str]:
    refs: set[str] = set()
    if isinstance(view.get("entry"), str):
        refs.add(relative_path(view["entry"]))
    for fp in view.get("files") or []:
        if isinstance(fp, str):
            refs.add(relative_path(fp))
    aliases = view.get("aliases")
    if isinstance(aliases, dict):
        for fp in aliases.values():
            if isinstance(fp, str):
                refs.add(relative_path(fp))
    return refs


def collect_view_removable_paths(
    cell: dict,
    view: dict,
    cell_dir: str,
    tracked_cell_files: set[str],
) -> tuple[list[str], list[str]]:
    """Partition tracked view files under `cell_dir` into removable vs shared with other views."""
    prefix = cell_dir.rstrip("/") + "/"
    vid = view.get("id")
    candidates: set[str] = set()
    if isinstance(view.get("entry"), str):
        ent = relative_path(view["entry"])
        if ent.startswith(prefix) and ent in tracked_cell_files:
            candidates.add(ent)
    for fp in view.get("files") or []:
        if isinstance(fp, str):
            norm = relative_path(fp)
            if norm.startswith(prefix) and norm in tracked_cell_files:
                candidates.add(norm)

    other_refs: set[str] = set()
    for other in cell.get("views") or []:
        if not isinstance(other, dict) or other.get("id") == vid:
            continue
        other_refs.update(_view_all_refs(other))
    if vid != "docs" and isinstance(cell.get("readme"), str):
        other_refs.add(relative_path(cell["readme"]))

    files_to_delete = sorted(p for p in candidates if p not in other_refs)
    preserved_shared = sorted(p for p in candidates if p in other_refs)
    return files_to_delete, preserved_shared


def format_dependency_warning(scope, total_dependents):
    if total_dependents:
        return f"检测到 {total_dependents} 处引用，请先移除或改绑引用再删除。"
    return "未检测到引用，删除只更新本地工作树。"


def inventory(manifests):
    aliases, files, owners = {}, set(), {}
    for lib, manifest in manifests.items():
        for cell in manifest['cells']:
            for view in cell.get('views', []):
                refs = {relative_path(p) for p in [view["entry"], *view.get("files", [])]}
                files.update(refs)
                for path in refs:
                    if path.startswith(f"lib/{lib}/{cell['id']}/"):
                        owners[path] = (lib, cell['id'])
                for key, target in view.get('aliases', {}).items():
                    key, target = relative_path(key), relative_path(target)
                    require(aliases.setdefault(key, target) == target, f"Conflicting alias {key}")
    return files, aliases, owners


def resolve_design(workflow, args, changes=None):
    head = workflow._head()
    require(args.get("base_commit", head) == head, "Library changed, refresh catalog", "conflict", 409)
    _, manifests = workflow._load_all_manifests(head)
    _, _, _, _, cell = workflow._resolve_cell(head, identifier(args.get('library_id')), identifier(args.get('cell_id')))
    view = next((v for v in cell["views"] if v["id"] == args.get("view_id", "schematic")), None)
    require(view and view["kind"] == "rnl", "Expected an RNL view")
    files, aliases, owners = inventory(manifests)
    raw, modified = {}, []

    def load(path):
        if path not in files:
            return None
        committed = workflow._blob(head, path)
        data = workflow._file(path)
        require(data is not None, f"Missing library file {path}", "deleted" if committed is not None else "not_found", 404)
        require(data.strip(),f"Empty source: {path}","empty_file",409)
        if data != committed:
            modified.append(path)
        raw[path] = data
        return changes[path] if changes and path in changes else data.decode("utf-8")

    entry = relative_path(view["entry"])
    require(entry in files, f"Unregistered entry {entry}")
    try:
        models = {}
        for m in manifests.values():
            for name, decl in m.get("model_bindings",{}).items():
                if models.setdefault(name,decl) != decl:
                    models[name] = {"ambiguous":True}
        graph = Design(load(entry), entry=entry, loader=load, aliases=aliases, external=models, strict=True)
        require(all(graph.sources[p].strip() for p in graph.units), "Empty source in "+entry, "invalid_design",409)
    except (DomainError, UnicodeError) as exc:
        raise LocalLibraryError("invalid_design", str(exc), 409) from exc
    require(workflow._head() == head and all(workflow._file(p) == t for p, t in raw.items()),
            "Library changed during read", "conflict", 409)
    return {"base_commit": head, "branch": workflow._branch(), "modified": modified, "manifest": graph.manifest(),
            "owners": {p: owners.get(p) for p in raw}, "sources": graph.sources}


def clone_text(text, old, new, src_dir, dst_dir, src_id, dst_id):
    """Rebase outgoing edges. Only rename the cloned declaration, never its children."""
    if not old.lower().endswith(('.scs', '.rnl', '.va')):
        return text
    a, b = safe_subckt_id(src_id), safe_subckt_id(dst_id)
    text = re.sub(r'(?im)^(\s*(?:\.?subckt|\.?ends|module)\s+)' + re.escape(a) + r'\b',
                  lambda m: m[1] + b, text)
    def rebase(m):
        ref = m[2]
        if ref.startswith(('/', '$', '~')):
            return m[0]
        path = posixpath.normpath(posixpath.join(posixpath.dirname(old), ref))
        if path.startswith(src_dir + '/'):
            return m[0]
        return m[1] + posixpath.relpath(path, posixpath.dirname(new))
    return re.sub(r"""(?im)^(\s*(?:\.?include|ahdl_include|`include|\.inc)\s+["']?|.*?@USE-PACKAGE\b.*?\bpath\s*=\s*")([^"'\s]+)""",
                  rebase, text)


def find_dependents(catalog, manifests_by_lib, read_blob: Callable, *, scope, library_id,
                    cell_id=None, view_id=None, cell_dir=None, files_to_delete=(), target_view_kind=None, limit=MAX_DEPENDENTS, edge_cache=None):
    """Compute the whole reverse closure before limiting presentation."""
    _, aliases, _ = inventory(manifests_by_lib)
    impacted = set(files_to_delete)
    rows, hits, sources = {}, {}, {}
    for lib, manifest in manifests_by_lib.items():
        for cell in manifest["cells"]:
            for view in cell.get("views", []):
                key = lib, cell["id"], view["id"]
                if lib == library_id and (scope == "library" or
                        (cell_id == cell["id"] and (scope == "cell" or view["id"] == view_id))):
                    continue
                refs = _view_all_refs(view)
                entry = view["entry"]
                edges = set()
                if view["kind"] in ("rnl", "spectre", "veriloga"):
                    for path in refs:
                        if not path.endswith((".scs", ".rnl", ".va", ".v", ".sv",".vams",".vh",".inc",".sp",".cir")):
                            continue
                        if path not in sources:
                            data = read_blob(path)
                            require(data is not None, f"Cannot verify references in {path}", "conflict", 409)
                            try:
                                sources[path] = edge_cache(path,data) if edge_cache else scan(path,data.decode("utf-8"))
                            except DomainError as exc:
                                raise LocalLibraryError("invalid_design", str(exc), 409) from exc
                        for ref in sources[path].references:
                            logical = posixpath.normpath(posixpath.join(posixpath.dirname(path), ref['target']))
                            edges.add(aliases.get(logical, logical))
                rows[key] = cell, entry, refs, edges
    while True:
        count = len(hits)
        for key, (cell, entry, refs, edges) in rows.items():
            matches = (refs | edges) & impacted
            if not matches or key in hits:
                continue
            reasons = []
            if refs & impacted:
                reasons.append("manifest_file")
            if edges & impacted:
                reasons.append("netlist_include")
                if entry in sources and any(i['model'] == cell_id for i in sources[entry].instances):
                    reasons.append("subckt_instance")
            hits[key] = dict(library_id=key[0], cell_id=key[1], cell_name=cell.get('name', key[1]),
                             view_id=key[2], reasons=reasons, matched=sorted(matches)[:5])
            impacted.add(entry)
        if len(hits) == count:
            break
    return {"dependents": [hits[k] for k in sorted(hits)[:limit]],
            "total_dependents": len(hits), "truncated": limit is not None and len(hits) > limit,
            "warning": format_dependency_warning(scope, len(hits))}


def save_design(workflow, args):
    """Explicit working-tree save, not a commit or a PR. Verify all bases before writing."""
    from spiceowl.local_library_templates import digest, validate_text_content
    base = resolve_design(workflow, args)
    require(args.get('base_commit') == base['base_commit'] and args.get('branch') == base['branch']
            and base['branch'], 'Branch or commit changed', 'conflict', 409)
    require(args.get("design_sha256") == base["manifest"]["design_sha256"],
            "Design changed, reload the library", "conflict", 409)
    changes = args.get("changes")
    hashes = args.get("hashes")
    require(isinstance(changes, dict) and changes and isinstance(hashes, dict), "Missing file changes or hashes")
    for path, value in changes.items():
        validate_text_content(path, value)
        require(path.endswith((".scs", ".rnl", ".va")), "Not an editable design source")
    new = resolve_design(workflow, args, changes)
    allowed = {**base['owners'], **new['owners']}
    for path in new["sources"].keys() - base["sources"].keys():
        require(hashes.get(path) == digest(workflow._file(path)), f"New dependency changed: {path}", "conflict", 409)
    previous = {}
    for path in changes:
        require(allowed.get(path), f"Not an owned file in this design: {path}", "forbidden", 403)
        data = workflow._file(path)
        require(data is not None and hashes.get(path) == digest(data), f"Source changed: {path}", "conflict", 409)
        previous[path] = data

    # Check incoming references, including parents outside the open root.
    _, manifests = workflow._load_all_manifests(base["base_commit"])
    affected = find_dependents(None, manifests, workflow._file, scope="changes", library_id="",
                               files_to_delete=list(changes), limit=None)
    for view in affected["dependents"]:
        lib = manifests[view["library_id"]]
        cell = next(c for c in lib["cells"] if c["id"] == view["cell_id"])
        info = next(v for v in cell["views"] if v["id"] == view["view_id"])
        if info["kind"] == "rnl":
            selection = {**view, "base_commit": base["base_commit"]}
            resolve_design(workflow, selection, changes)
            entry = info["entry"]
            if entry not in changes:
                unit = scan(entry, workflow._file(entry).decode("utf-8"))
                for path in changes:
                    before = scan(path, previous[path].decode("utf-8"))
                    after = scan(path, changes[path])
                    if before.name and (before.name, before.ports) != (after.name, after.ports):
                        require(not any(i["model"].casefold() == before.name.casefold() for i in unit.instances),
                                f"Interface changed in {path}, update parent {entry} together", "conflict", 409)
    for path, value in changes.items():
        workflow._write_repo_file(path,value)
    saved = resolve_design(workflow,args)
    return {"state": "complete", "operation": "save_design", "base_commit": saved["base_commit"],
            "files": list(changes), "owners": saved["owners"], "manifest": saved["manifest"], "dependents": affected["dependents"]}


def _mixed_entry(text: str) -> bool:
    """Whether one source embeds a subcircuit definition and also holds top-level instances."""
    has_subckt = has_top = inside = False
    try:
        rows = statements(text)
        for _, _, line in rows:
            if SUB.match(line):
                inside = True
                has_subckt = True
                continue
            if inside:
                if ENDS.match(line):
                    inside = False
                continue
            if INST.match(line):
                has_top = True
    except (AttributeError, TypeError):
        return False
    return has_subckt and has_top


def split_embedded_entry(text: str, support: dict | None = None):
    """Split a file mixing embedded subcircuits with top-level instances into a TB entry + cell files.

    The normal library import accepts an already-valid entry (a top-level testbench or a single
    cell file) plus support sources. Agent exports can instead put a cell definition and its
    testbench into the same file. Return the unchanged pair when that mixed shape is absent;
    otherwise reuse SpiceOwl's bounded export splitter and report the extracted cell names.
    """
    files = dict(support or {})
    if not _mixed_entry(text):
        return text, files, {}
    try:
        top, result = split_export(text, files)
    except DomainError as exc:
        raise LocalLibraryError("invalid_design", str(exc), 409) from exc
    embedded = {}
    for path in result:
        if path in files:
            continue
        matched = re.fullmatch(r"cells/([^/]+)\.scs", path)
        if matched:
            embedded[identifier(matched[1]).casefold()] = matched[1]
    return top, result, embedded


def plan_import(workflow, head, manifest, root_id, entry, text, support):
    """Relocate only reachable inputs. Resolve every destination before writing anything."""
    from spiceowl.local_library_templates import validate_text_content
    try:
        graph = Design(text, support, external=manifest.get("model_bindings",{}))
    except DomainError as exc:
        raise LocalLibraryError("invalid_design", str(exc), 409) from exc
    destinations = {graph.entry: entry}
    children, writes, attachments = [], {}, []
    existing = {c["id"].casefold(): c for c in manifest["cells"]}
    library = manifest["id"]
    for path, unit in graph.units.items():
        if path == graph.entry:
            continue
        if not unit.name:
            target = relative_path(f"lib/{library}/{root_id}/support/{path}")
            attachments.append(target)
        else:
            cid = identifier(unit.name)
            require(cid.casefold() != root_id.casefold(), "Imported Cell conflicts with the entry", "conflict", 409)
            va = path.lower().endswith((".va", ".vams", ".v", ".sv"))
            vid, kind, suffix = ("veriloga", "veriloga", "va") if va else ("schematic", "rnl", "scs")
            directory = f"lib/{library}/{cid}"
            target = f"{directory}/{vid}/{cid}.{suffix}"
            prior = existing.get(cid.casefold())
            if prior:
                require(any(v["entry"] == target for v in prior["views"]), f"Conflicting Cell {cid}", "conflict", 409)
            else:
                readme = directory + "/README.md"
                writes[readme] = f"# {cid}\n"
                children.append({"id": cid, "name": cid, "directory": directory, "kind": "circuit",
                                 "description": "", "readme": readme, "requires_external_models": False,
                                 "project_id": None, "views": [{"id": vid, "kind": kind, "label": vid.title(),
                                 "entry": target, "files": [target], **({} if va else {"level": cid})}]})
        destinations[path] = target

    relocated = {}
    for path, dest in destinations.items():
        refs = {r["target"]: posixpath.relpath(destinations[r["file"]], posixpath.dirname(dest))
                for r in graph.units[path].references if r.get("file")}
        body = re.sub(r"""(?im)^(\s*(?:\.?include|\.inc|\.lib|ahdl_include|`include)\s+["']?|.*?@USE-PACKAGE\b.*?\bpath\s*=\s*")([^"'\s]+)""",
                      lambda m: m[1] + refs.get(m[2], m[2]), graph.sources[path])
        validate_text_content(dest, body)
        relocated[dest] = body
        if dest == entry:
            text = body
        elif graph.units[path].name.casefold() in existing:
            require(workflow._file(dest) == body.replace("\r\n", "\n").encode(),
                    f"Different definition already exists at {dest}", "conflict", 409)
        else:
            writes[dest] = body
    for dest, content in writes.items():
        validate_text_content(dest, content)
        require(workflow._file(dest) is None,
                f"Import would overwrite {dest}", "conflict", 409)
    try:
        relocated_all = dict(relocated)
        result = Design(relocated.pop(entry), relocated, entry=entry,external=manifest.get("model_bindings",{}))
        require(len(result.units) == len(destinations), "Imported design has disconnected files")
        for child in children:
            child_view = child["views"][0]
            if child_view["kind"] != "rnl":
                continue
            child_entry = child_view["entry"]
            child_support = {k: v for k, v in relocated_all.items() if k != child_entry}
            Design(relocated_all[child_entry], child_support, entry=child_entry, external=manifest.get("model_bindings", {}))
    except DomainError as exc:
        raise LocalLibraryError("invalid_design", str(exc), 409) from exc
    return text, children, writes, attachments
