"""Git-backed local circuit library CRUD workflow and workspace manager for SpiceOwl."""

from __future__ import annotations

import json
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import threading

from spiceowl._platform import default_state_dir, windows_no_window_kwargs
from spiceowl.local_library_deps import (
    DELETE_SCOPES,
    collect_view_removable_paths,
    find_dependents, clone_text, plan_import, resolve_design, save_design, split_embedded_entry,
)
from spiceowl.local_library_templates import (
    CATALOG_SCHEMA,
    CELL_KINDS,
    EXECUTE_OPERATIONS,
    LIBRARY_SCHEMA,
    MAX_FILE,
    MAX_OUTPUT,
    MAX_VIEWS_PER_CELL,
    PRIVATE_RE,
    READ_OPERATIONS,
    SCHEMA,
    SHA_RE,
    VIEW_SPECS,
    LocalLibraryError,
    atomic_write_json,
    branch_name,
    canonical,
    default_cell_netlist,
    default_view_content,
    digest,
    identifier,
    norm_lf,
    relative_path,
    require,
    safe_subckt_id,
    validate_text_content,
)


class LocalLibraryWorkflow:
    """Git-versioned local circuit library catalog, reader, and CRUD executor."""

    def __init__(self, root: str | Path, state_dir: str | Path, *, managed: bool = False):
        self.root = Path(root).expanduser().resolve(strict=True)
        self.state = Path(state_dir).expanduser().resolve()
        self.managed = bool(managed)
        self.git_bin = shutil.which("git") or "git"
        self._lock = threading.RLock()
        self.workspace_id = digest(str(self.root).encode())
        self._receipts_dir = self.state / "local-library-receipts" / self.workspace_id
        self.journal = self.state / "workspace-journals" / self.workspace_id
        from .circuit_vcs import CircuitVcsStore
        self.records = CircuitVcsStore(self.state/'circuit_vcs')
        self._impact_cache = {}
        self._assert_repository()

    def _safe_repo_path(self, target: Path) -> None:
        resolved = target.resolve()
        require(resolved == self.root or resolved.is_relative_to(self.root), "Path escaped library workspace", "forbidden", 403)
        cur = target
        while True:
            require(not cur.is_symlink(), "Symlinks are not allowed inside circuit library paths", "forbidden", 403)
            if cur == self.root or cur.parent == cur:
                break
            cur = cur.parent

    def _git(self, *args: str, check: bool = True, identity: dict | None = None, read_user_config: bool = False, stdin_bytes=None, index=None) -> subprocess.CompletedProcess:
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(
            GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0",
            GIT_NO_REPLACE_OBJECTS="1", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
            GIT_ATTR_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="", GIT_PROTOCOL_FROM_USER="0", LC_ALL="C",
        )
        env["GIT_LITERAL_PATHSPECS"]="1"
        if index is not None:
            env["GIT_INDEX_FILE"]=str(index)
        if read_user_config:
            env.pop("GIT_CONFIG_GLOBAL", None)
        if identity:
            env.update(
                GIT_AUTHOR_NAME=identity["name"], GIT_AUTHOR_EMAIL=identity["email"],
                GIT_COMMITTER_NAME=identity["name"], GIT_COMMITTER_EMAIL=identity["email"],
            )
        cmd = [self.git_bin, "-C", str(self.root), "-c", "core.autocrlf=false", *args]
        res = subprocess.run(cmd, env=env, input=stdin_bytes, stdin=None if stdin_bytes is not None else subprocess.DEVNULL, capture_output=True, timeout=30, **windows_no_window_kwargs())
        if check and res.returncode != 0:
            err = res.stderr.decode("utf-8", errors="replace").strip() or "Git library operation failed"
            raise LocalLibraryError("git_error", err, 409)
        return res

    def _assert_repository(self) -> None:
        require((self.root / ".git").exists(), "Library workspace must be a Git repository")
        inside = self._git("rev-parse", "--is-inside-work-tree").stdout.decode("utf-8", errors="replace").strip()
        require(inside == "true", "Library workspace is not a Git work tree")
        self._head()

    def _head(self) -> str:
        head = self._git("rev-parse", "--verify", "HEAD",check=False).stdout.decode("utf-8", errors="replace").strip()
        if not head and self._branch() and not self._git('show-ref','--heads',check=False).stdout:
            return '0'*40
        require(bool(SHA_RE.fullmatch(head)), "Invalid HEAD commit")
        return head

    def _branch(self) -> str | None:
        res = self._git("symbolic-ref", "--quiet", "--short", "HEAD", check=False)
        if res.returncode != 0:
            return None
        name = res.stdout.decode("utf-8", errors="replace").strip()
        return branch_name(name) if name else None

    def _identity(self) -> dict[str, str]:
        name = self._git("config", "--get", "user.name", check=False, read_user_config=True).stdout.decode("utf-8", errors="replace").strip()
        email = self._git("config", "--get", "user.email", check=False, read_user_config=True).stdout.decode("utf-8", errors="replace").strip()
        return {"name": name or "ChipDock", "email": email or "local@chipdock.invalid"}

    def _blob(self, commit: str, rel: str) -> bytes | None:
        rel = relative_path(rel)
        res = self._git("cat-file", "-p", f"{commit}:{rel}", check=False)
        if res.returncode != 0:
            return None
        require(len(res.stdout) <= MAX_FILE, f"File exceeds {MAX_FILE} byte limit", "too_large", 413)
        return res.stdout

    def _json_blob(self, commit: str, rel: str) -> tuple[dict, str]:
        raw = self._file(rel)
        require(raw is not None, f"Missing manifest: {rel}", "not_found", 404)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeError, ValueError):
            raise LocalLibraryError("invalid_manifest", f"Invalid JSON manifest: {rel}", 400) from None
        require(isinstance(data, dict), f"Manifest must be a JSON object: {rel}")
        return data, digest(raw)

    def _file(self, rel: str) -> bytes | None:
        rel = relative_path(rel)
        target = self.root / rel
        self._safe_repo_path(target)
        if not target.is_file():
            return None
        raw = target.read_bytes()
        require(len(raw) <= MAX_FILE, f"File exceeds {MAX_FILE} byte limit", "too_large", 413)
        return raw

    def _load_all_manifests(self, commit: str) -> tuple[dict, dict[str, dict]]:
        catalog, _ = self._json_blob(commit, "lib/catalog.json")
        require(catalog.get("schema") == CATALOG_SCHEMA and isinstance(catalog.get("libraries"), list), "Invalid library catalog")
        manifests: dict[str, dict] = {}
        for item in catalog["libraries"]:
            if not isinstance(item, dict) or not isinstance(item.get("id"), str):
                continue
            try:
                lid = identifier(item["id"])
                manifest, _ = self._json_blob(commit, f"lib/{lid}/library.json")
                if manifest.get("schema") == LIBRARY_SCHEMA and manifest.get("id") == lid and isinstance(manifest.get("cells"), list):
                    manifests[lid] = manifest
            except LocalLibraryError:
                continue
        require(len(manifests) == len(catalog['libraries']), 'Incomplete library index', 'conflict', 409)
        return catalog, manifests

    def _resolve_delete_plan(self, commit: str, scope: str, library_id: str, cell_id: str | None = None, view_id: str | None = None) -> dict:
        require(isinstance(scope, str) and scope in DELETE_SCOPES, f"Unsupported delete scope: {scope}")
        lid = identifier(library_id)
        cid = identifier(cell_id) if scope in ("cell", "view") else None
        vid = identifier(view_id) if scope == "view" else None

        catalog, manifests = self._load_all_manifests(commit)
        manifest_path = f"lib/{lid}/library.json"
        require(any(isinstance(item, dict) and item.get("id") == lid and item.get("manifest") == manifest_path for item in catalog["libraries"]), f"Library is not registered: {lid}", "not_found", 404)
        manifest, _ = self._json_blob(commit, manifest_path)
        require(manifest.get("schema") == LIBRARY_SCHEMA and manifest.get("id") == lid and isinstance(manifest.get("cells"), list), f"Invalid library manifest: {manifest_path}")
        manifests[lid] = manifest

        cell = None
        view = None
        cell_dir = None
        preserved_shared: list[str] = []
        if scope == "library":
            tracked = self._tracked_files_under(commit, f"lib/{lid}")
            files_to_delete = sorted({manifest_path, *(p for cell in manifest["cells"] for p in self._cell_paths(cell) if p in tracked)})
            affected_cells = len([c for c in manifest["cells"] if isinstance(c, dict)])
        elif scope == "cell":
            cell = next((c for c in manifest["cells"] if isinstance(c, dict) and c.get("id") == cid), None)
            require(cell is not None, f"Cell is not registered: {lid}/{cid}", "not_found", 404)
            cell_dir = relative_path(str(cell.get("directory") or f"lib/{lid}/{cid}").rstrip("/"))
            require(cell_dir.startswith(f"lib/{lid}/") and cell_dir != f"lib/{lid}", f"Unsafe cell directory: {cell_dir}")
            tracked_set = set(self._tracked_files_under(commit, cell_dir))
            owned_declared = {p for p in self._cell_paths(cell) if p.startswith(cell_dir + "/") and p in tracked_set}
            files_to_delete = sorted(owned_declared)
            affected_cells = 1
        else:
            cell = next((c for c in manifest["cells"] if isinstance(c, dict) and c.get("id") == cid), None)
            require(cell is not None, f"Cell is not registered: {lid}/{cid}", "not_found", 404)
            views = cell.get("views")
            require(isinstance(views, list), "Invalid cell views manifest")
            view = next((v for v in views if isinstance(v, dict) and v.get("id") == vid), None)
            require(view is not None, f"View is not registered: {lid}/{cid}/{vid}", "not_found", 404)
            cell_dir = relative_path(str(cell.get("directory") or f"lib/{lid}/{cid}").rstrip("/"))
            require(cell_dir.startswith(f"lib/{lid}/") and cell_dir != f"lib/{lid}", f"Unsafe cell directory: {cell_dir}")
            tracked_set = set(self._tracked_files_under(commit, cell_dir))
            files_to_delete, preserved_shared = collect_view_removable_paths(cell, view, cell_dir, tracked_set)
            affected_cells = 1

        deps = find_dependents(
            catalog, manifests, self._file,
            scope=scope, library_id=lid, cell_id=cid, view_id=vid,
            cell_dir=cell_dir, files_to_delete=files_to_delete,
            target_view_kind=(view.get("kind") if isinstance(view, dict) else None),
        )
        return {
            "scope": scope, "library_id": lid, "cell_id": cid, "view_id": vid,
            "catalog": catalog, "manifest": manifest, "manifest_path": manifest_path,
            "cell": cell, "view": view, "cell_dir": cell_dir,
            "files_to_delete": files_to_delete, "preserved_shared_files": preserved_shared,
            "affected_cells_count": affected_cells,
            **deps,
        }

    def _cell_paths(self, cell: dict) -> set[str]:
        paths: set[str] = set()
        if isinstance(cell.get("readme"), str):
            paths.add(relative_path(cell["readme"]))
        for view in cell.get("views", []):
            if not isinstance(view, dict):
                continue
            if isinstance(view.get("entry"), str):
                paths.add(relative_path(view["entry"]))
            for fp in view.get("files", []):
                if isinstance(fp, str):
                    paths.add(relative_path(fp))
            aliases = view.get("aliases")
            if isinstance(aliases, dict):
                for fp in aliases.values():
                    if isinstance(fp, str):
                        paths.add(relative_path(fp))
        return paths

    def _resolve_cell(self, commit: str, lid: str, cid: str) -> tuple[dict, str, dict, str, dict]:
        catalog, catalog_hash = self._json_blob(commit, "lib/catalog.json")
        require(catalog.get("schema") == CATALOG_SCHEMA and isinstance(catalog.get("libraries"), list), "Invalid library catalog")
        manifest_path = f"lib/{lid}/library.json"
        require(any(isinstance(item, dict) and item.get("id") == lid and item.get("manifest") == manifest_path for item in catalog["libraries"]), f"Library is not registered: {lid}", "not_found", 404)
        manifest, manifest_hash = self._json_blob(commit, manifest_path)
        require(manifest.get("schema") == LIBRARY_SCHEMA and manifest.get("id") == lid and isinstance(manifest.get("cells"), list), f"Invalid library manifest: {manifest_path}")
        cell = next((c for c in manifest["cells"] if isinstance(c, dict) and c.get("id") == cid), None)
        require(cell is not None, f"Cell is not registered: {lid}/{cid}", "not_found", 404)
        return catalog, catalog_hash, manifest, manifest_hash, cell

    def _source_path_for_cell(self, cid: str, cell: dict, paths: set[str]) -> str | None:
        directory = str(cell.get("directory") or "")
        ordered = sorted((v for v in cell.get("views", []) if isinstance(v, dict)), key=lambda row: {"spectre": 0, "rnl": 1}.get(row.get("kind"), 2))
        src = next((v.get("entry") for v in ordered if v.get("kind") == "spectre" and v.get("entry") in paths), None)
        if src is None:
            src = next((fp for v in ordered if v.get("kind") == "rnl" for fp in sorted(v.get("files") or []) if directory and fp.startswith(directory + "/") and PurePosixPath(fp).name == f"{cid}.scs" and fp in paths), None)
        return src or next((v.get("entry") for v in ordered if v.get("entry") in paths), None)

    def capability(self) -> dict:
        return {
            "schema": SCHEMA,
            "available": True,
            "workspace_dir": str(self.root),
            "managed": self.managed,
            "operations": sorted(READ_OPERATIONS | EXECUTE_OPERATIONS),
            "read_operations": sorted(READ_OPERATIONS),
            "execute_operations": sorted(EXECUTE_OPERATIONS),
        }

    def catalog(self) -> dict:
        with self._lock:
            head, branch = self._head(), self._branch()
            catalog, _ = self._json_blob(head, "lib/catalog.json")
            require(catalog.get("schema") == CATALOG_SCHEMA and isinstance(catalog.get("libraries"), list), "Invalid workspace catalog")
            libraries, seen = [], set()
            for item in catalog["libraries"]:
                require(isinstance(item, dict), "Invalid catalog library entry")
                lid = identifier(item.get("id"))
                manifest_path = f"lib/{lid}/library.json"
                require(lid not in seen and item.get("manifest") == manifest_path, "Library is not uniquely registered")
                seen.add(lid)
                manifest, _ = self._json_blob(head, manifest_path)
                require(manifest.get("schema") == LIBRARY_SCHEMA and manifest.get("id") == lid and isinstance(manifest.get("cells"), list), "Invalid committed library")
                cells = []
                for cell in manifest["cells"]:
                    require(isinstance(cell, dict), "Invalid registered cell")
                    cid = identifier(cell.get("id"))
                    entry = {k: cell.get(k) for k in ("id", "name", "description", "directory", "readme", "views", "project_id", "requires_external_models", "kind")}
                    entry["source_path"] = self._source_path_for_cell(cid, cell, self._cell_paths(cell))
                    cells.append(entry)
                libraries.append({"id": lid, "name": manifest.get("name", item.get("name", lid)), "description": manifest.get("description", item.get("description", "")), "cells": cells})
            result = {"schema": SCHEMA, "workspace_dir": str(self.root), "managed": self.managed, "base_commit": head, "branch": branch, "libraries": libraries}
            require(len(canonical(result).encode("utf-8")) <= MAX_OUTPUT, "Library catalog exceeds output bounds", "output_limit", 413)
            return result

    def describe(self, library_id: str, cell_id: str) -> dict:
        with self._lock:
            lid, cid = identifier(library_id), identifier(cell_id)
            head = self._head()
            _, _, manifest, _, cell = self._resolve_cell(head, lid, cid)
            return {"schema": SCHEMA, "library": {"id": lid, "name": manifest.get("name", lid)}, "cell": cell, "base_commit": head, "branch": self._branch()}

    def read_file(self, library_id: str, cell_id: str, path: str) -> dict:
        with self._lock:
            lid, cid, rel = identifier(library_id), identifier(cell_id), relative_path(path)
            head = self._head()
            _, _, _, _, cell = self._resolve_cell(head, lid, cid)
            require(rel in self._cell_paths(cell), "File is not in this cell's working inventory", "out_of_scope", 403)
            raw = self._file(rel)
            require(raw is not None, "Source file is missing", "not_found", 404)
            try:
                content = raw.decode("utf-8")
            except UnicodeError:
                raise LocalLibraryError("not_text", "This source is not editable UTF-8 text", 400) from None
            return {"path": rel, "content": content, "text": content, "sha256": digest(raw), "base_commit": head}

    def branches(self) -> dict:
        with self._lock:
            out = self._git("for-each-ref", "--format=%(refname:short)", "refs/heads").stdout.decode("utf-8", errors="replace")
            return {"schema": SCHEMA, "current_branch": self._branch(), "base_commit": self._head(), "branches": [ln.strip() for ln in out.splitlines() if ln.strip()]}

    def _receipt_path(self, key: str) -> Path:
        return self._receipts_dir / f"{digest(key.encode('utf-8'))}.json"

    def receipt(self, idempotency_key: str) -> dict:
        require(isinstance(idempotency_key, str) and 8 <= len(idempotency_key) <= 160 and idempotency_key.isprintable(), "Invalid idempotency key")
        path = self._receipt_path(idempotency_key)
        require(path.is_file(), "Receipt not found", "not_found", 404)
        return json.loads(path.read_text(encoding="utf-8"))["response"]

    def delete_preview(self, scope: str | None, library_id: str, cell_id: str | None = None, view_id: str | None = None) -> dict:
        with self._lock:
            resolved_scope = scope if scope is not None else ("view" if view_id else "cell" if cell_id else "library")
            head = self._head()
            plan = self._resolve_delete_plan(head, resolved_scope, library_id, cell_id, view_id)
            return {
                "schema": SCHEMA,
                "scope": plan["scope"],
                "library_id": plan["library_id"],
                "cell_id": plan["cell_id"],
                "view_id": plan["view_id"],
                "base_commit": head,
                "branch": self._branch(),
                "affected_cells_count": plan["affected_cells_count"],
                "files_to_delete": plan["files_to_delete"],
                "preserved_shared_files": plan["preserved_shared_files"],
                "dependents": plan["dependents"],
                "total_dependents": plan["total_dependents"],
                "truncated": plan["truncated"],
                "warning": plan["warning"],
            }

    def read(self, operation, args=None):
        from .workspace_tree import read
        require(isinstance(operation,str) and operation in READ_OPERATIONS, "Unsupported library read operation")
        require(args is None or isinstance(args,dict), "Expected object")
        if operation in ("find_symbol", "inspect_symbol"):
            require(callable(getattr(self, "oa_request", None)), "OA Connector unavailable")
            return self.oa_request(operation, args or {})
        with self._lock:
            if operation in ("branches","receipt","capability"):
                return self._read(operation,args)
            return read(self,operation,args or {})

    def _read(self, operation: str, args: dict | None = None) -> dict:
        require(isinstance(operation, str) and operation in READ_OPERATIONS, f"Unsupported library read operation: {operation}")
        payload = {} if args is None else args
        require(isinstance(payload, dict), "Operation arguments must be a JSON object")
        if operation == "capability":
            return self.capability()
        if operation == "catalog":
            return self.catalog()
        if operation == "branches":
            return self.branches()
        if operation == "describe":
            return self.describe(payload.get("library_id"), payload.get("cell_id"))
        if operation == "read_design":
            with self._lock:
                return resolve_design(self, payload)
        if operation == "read_file":
            return self.read_file(payload.get("library_id"), payload.get("cell_id"), payload.get("path"))
        if operation == "delete_preview":
            return self.delete_preview(payload.get("scope"), payload.get("library_id"), payload.get("cell_id"), payload.get("view_id"))
        return self.receipt(payload.get("idempotency_key"))

    def _create_library_impl(self, args: dict) -> dict:
        lid, base_commit = identifier(args.get("library_id")), args.get("base_commit")
        name, description = args.get("name", lid), args.get("description", "")
        head = self._head()
        require(base_commit == head and self._branch() is not None, "Base commit changed or checkout is detached", "conflict", 409)
        require(isinstance(name, str) and 0 < len(name.strip()) <= 120 and not any(ord(c) < 32 for c in name), "Invalid library name")
        require(isinstance(description, str) and len(description) <= 2000 and "\0" not in description and not PRIVATE_RE.search(name + "\n" + description), "Invalid library description")
        catalog, _ = self._json_blob(head, "lib/catalog.json")
        require(catalog.get("schema") == CATALOG_SCHEMA and isinstance(catalog.get("libraries"), list), "Invalid workspace catalog")
        require(not any(isinstance(item, dict) and str(item.get("id", "")).casefold() == lid.casefold() for item in catalog["libraries"]), "Library already exists", "conflict", 409)
        manifest_path = f"lib/{lid}/library.json"
        require(self._file(manifest_path) is None, "Library manifest already exists", "conflict", 409)

        updated_catalog = {**catalog, "libraries": [*catalog["libraries"], {"id": lid, "name": name.strip(), "description": description.strip(), "manifest": manifest_path}]}
        new_manifest = {"schema": LIBRARY_SCHEMA, "id": lid, "name": name.strip(), "description": description.strip(), "cells": []}
        self._write_repo_file("lib/catalog.json", json.dumps(updated_catalog, indent=2, ensure_ascii=False) + "\n")
        self._write_repo_file(manifest_path, json.dumps(new_manifest, indent=2, ensure_ascii=False) + "\n")
        return {"schema": SCHEMA, "state": "complete", "status": "complete", "operation": "create_library", "library_id": lid, "base_commit": head,  "files": ["lib/catalog.json", manifest_path]}

    def _create_cell_impl(self, args: dict) -> dict:
        lid, cid, base_commit = identifier(args.get("library_id")), identifier(args.get("cell_id")), args.get("base_commit")
        head = self._head()
        require(base_commit == head and self._branch() is not None, "Base commit changed or checkout is detached", "conflict", 409)
        raw_name, description, kind = args.get("name"), args.get("description", ""), args.get("kind", "circuit")
        cell_name = (raw_name if isinstance(raw_name, str) and raw_name.strip() else cid).strip()
        content, readme, req_ext = args.get("content"), args.get("readme"), args.get("requires_external_models", False)
        require(0 < len(cell_name) <= 120 and not any(ord(c) < 32 for c in cell_name), "Invalid cell name")
        require(isinstance(description, str) and len(description) <= 2000 and "\0" not in description and not PRIVATE_RE.search(cell_name + "\n" + description), "Invalid cell description")
        require(kind in CELL_KINDS, "Unsupported cell kind")
        require(isinstance(req_ext, bool), "requires_external_models must be boolean")

        catalog, _ = self._json_blob(head, "lib/catalog.json")
        manifest_path = f"lib/{lid}/library.json"
        require(any(isinstance(item, dict) and item.get("id") == lid and item.get("manifest") == manifest_path for item in catalog.get("libraries", [])), "Library is not registered", "not_found", 404)
        manifest, _ = self._json_blob(head, manifest_path)
        require(manifest.get("schema") == LIBRARY_SCHEMA and manifest.get("id") == lid and isinstance(manifest.get("cells"), list), "Invalid library manifest")
        require(not any(isinstance(c, dict) and str(c.get("id", "")).casefold() == cid.casefold() for c in manifest["cells"]), "Cell already exists in library", "conflict", 409)

        directory = f"lib/{lid}/{cid}"
        scs_path, readme_path = f"{directory}/schematic/{cid}.scs", f"{directory}/README.md"
        for fp in (scs_path, readme_path):
            require(self._file(fp) is None, f"Target cell file already exists: {fp}", "conflict", 409)

        scs_text = default_cell_netlist(cid) if content is None else content
        readme_text = f"# {cell_name}\n\n{description.strip() or 'Circuit cell created in ChipDock.'}\n" if readme is None else readme
        validate_text_content(scs_path, scs_text)
        validate_text_content(readme_path, readme_text)
        scs_text, support_files, embedded = split_embedded_entry(scs_text, args.get("support_files") or {})
        children, dependencies, attachments = [], {}, []
        testbench = None
        primary_embedded = embedded.get(cid.casefold())
        if primary_embedded:
            cid = identifier(primary_embedded)
            existing_ids = {c["id"].casefold() for c in manifest["cells"]}
            reserved_ids = set(embedded)
            tb_stem = cid[:88]
            suffix = 1
            while True:
                tb_id = identifier(f"{tb_stem}_tb" if suffix == 1 else f"{tb_stem}_tb_{suffix}")
                tb_dir = f"lib/{lid}/{tb_id}"
                tb_scs_path, tb_readme_path = f"{tb_dir}/schematic/{tb_id}.scs", f"{tb_dir}/README.md"
                if (tb_id.casefold() not in existing_ids and tb_id.casefold() not in reserved_ids
                        and self._file(tb_scs_path) is None and self._file(tb_readme_path) is None):
                    break
                suffix += 1
            tb_text, children, dependencies, attachments = plan_import(
                self, head, manifest, tb_id, tb_scs_path, scs_text, support_files)
            primary_child = next((c for c in children if c["id"].casefold() == cid.casefold()), None)
            require(primary_child is not None, "Imported assembly is missing its circuit Cell", "invalid_design", 409)
            children = [c for c in children if c is not primary_child]
            directory = primary_child["directory"]
            scs_path = primary_child["views"][0]["entry"]
            readme_path = primary_child["readme"]
            require(scs_path in dependencies and readme_path in dependencies,
                    "Imported circuit Cell was not planned", "invalid_design", 409)
            dependencies[readme_path] = readme_text
            tb_readme_text = f"# {tb_id}\n\nTestbench separated from imported Cell {cid}.\n"
            validate_text_content(tb_scs_path, tb_text)
            validate_text_content(tb_readme_path, tb_readme_text)
            tb_view = {"id": "schematic", "label": "Schematic", "kind": "rnl",
                       "entry": tb_scs_path, "files": [tb_scs_path, *attachments]}
            testbench = {
                "id": tb_id, "name": tb_id,
                "description": f"Testbench separated from imported Cell {cid}.",
                "directory": tb_dir, "kind": "testbench", "readme": tb_readme_path,
                "project_id": None, "requires_external_models": req_ext,
                "views": [tb_view, {"id": "docs", "label": "Documentation", "kind": "markdown",
                                    "entry": tb_readme_path, "files": [tb_readme_path]}],
            }
            schematic_view = primary_child["views"][0]
            schematic_view["files"] = [scs_path, *[p for p in schematic_view.get("files", []) if p != scs_path]]
        elif support_files or embedded:
            scs_text, children, dependencies, attachments = plan_import(
                self, head, manifest, cid, scs_path, scs_text, support_files)
        if testbench is None:
            from spiceowl.rnl_design import scan
            from spiceowl.domain.common import DomainError
            try:
                definition = scan(scs_path, scs_text)
            except DomainError as exc:
                raise LocalLibraryError("invalid_design", str(exc), 409) from exc
            schematic_view: dict = {"id": "schematic", "label": "Schematic", "kind": "rnl", "entry": scs_path, "files": [scs_path, *attachments]}
            if definition.name:
                schematic_view["level"] = definition.name
        new_cell = {
            "id": cid, "name": cell_name, "description": description.strip(), "directory": directory,
            "kind": "circuit" if testbench is not None and kind == "testbench" else kind,
            "readme": readme_path, "project_id": None, "requires_external_models": req_ext,
            "views": [schematic_view, {"id": "docs", "label": "Documentation", "kind": "markdown", "entry": readme_path, "files": [readme_path]}],
        }
        added = [new_cell] + ([testbench] if testbench is not None else [])
        updated_manifest = {**manifest, "cells": [*manifest["cells"], *added, *children]}
        self._write_repo_file(manifest_path, json.dumps(updated_manifest, indent=2, ensure_ascii=False) + "\n")
        if testbench is not None:
            self._write_repo_file(tb_scs_path, tb_text)
            self._write_repo_file(tb_readme_path, tb_readme_text)
            for path, body in dependencies.items():
                self._write_repo_file(path, body)
            files = list(dict.fromkeys([manifest_path, scs_path, readme_path, tb_scs_path, tb_readme_path, *dependencies]))
        else:
            self._write_repo_file(scs_path, scs_text)
            self._write_repo_file(readme_path, readme_text)
            for path, body in dependencies.items():
                self._write_repo_file(path, body)
            files = [manifest_path, scs_path, readme_path, *dependencies]
        result = {"schema": SCHEMA, "state": "complete", "status": "complete", "operation": "create_cell", "library_id": lid, "cell_id": cid, "directory": directory, "entry": scs_path, "base_commit": head,  "files": files}
        if testbench is not None:
            result["testbench_cell_id"] = testbench["id"]
        return result

    def _clone_cell_impl(self, args: dict) -> dict:
        src_lid, src_cid = identifier(args.get("source_library_id")), identifier(args.get("source_cell_id"))
        dst_lid, dst_cid = identifier(args.get("library_id")), identifier(args.get("cell_id"))
        base_commit, head = args.get("base_commit"), self._head()
        require(base_commit == head and self._branch() is not None, "Base commit changed or checkout is detached", "conflict", 409)

        catalog, _, _, _, src_cell = self._resolve_cell(head, src_lid, src_cid)
        manifest_path = f"lib/{dst_lid}/library.json"
        require(any(isinstance(item, dict) and item.get("id") == dst_lid and item.get("manifest") == manifest_path for item in catalog.get("libraries", [])), "Target library is not registered", "not_found", 404)
        manifest, _ = self._json_blob(head, manifest_path)
        require(not any(isinstance(c, dict) and str(c.get("id", "")).casefold() == dst_cid.casefold() for c in manifest.get("cells", [])), "Target cell already exists", "conflict", 409)

        src_dir, dst_dir = str(src_cell.get("directory") or f"lib/{src_lid}/{src_cid}"), f"lib/{dst_lid}/{dst_cid}"
        owned = sorted(p for p in self._cell_paths(src_cell) if p.startswith(src_dir + "/") and not p.endswith(("/docs/provenance.json", "/provenance.json")))
        require(bool(owned) and len(owned) <= 100, "Source cell has no cloneable owned files or exceeds clone limit")

        path_map, written = {}, [manifest_path]
        for old_path in owned:
            new_path = relative_path(f"{dst_dir}/{old_path[len(src_dir) + 1:]}")
            require(self._file(new_path) is None, f"Target file already exists: {new_path}", "conflict", 409)
            raw = self._file(old_path)
            require(raw is not None, f"Source cell file missing at HEAD: {old_path}", "not_found", 404)
            text = clone_text(raw.decode("utf-8"), old_path, new_path, src_dir, dst_dir, src_cid, dst_cid)
            validate_text_content(new_path, text)
            self._write_repo_file(new_path, text)
            path_map[old_path] = new_path
            written.append(new_path)

        new_views = []
        for view in src_cell.get("views", []):
            if not isinstance(view, dict):
                continue
            mapped = [path_map[fp] if fp in path_map else fp for fp in view.get("files", []) if fp in path_map or not fp.startswith(src_dir + "/")]
            if not mapped:
                continue
            entry = path_map.get(view["entry"], view["entry"])
            cloned = {**view, "entry": entry if entry in mapped else mapped[0], "files": mapped}
            if cloned.get("level") == safe_subckt_id(src_cid):
                cloned["level"] = safe_subckt_id(dst_cid)
            if isinstance(cloned.get("aliases"), dict):
                cloned["aliases"] = {(dst_dir + k[len(src_dir):] if k.startswith(src_dir + "/") else k):
                                     path_map.get(v, v) for k, v in cloned["aliases"].items()}
            new_views.append(cloned)

        raw_name, raw_desc = args.get("name"), args.get("description")
        cell_name = (raw_name if isinstance(raw_name, str) and raw_name.strip() else dst_cid).strip()
        cell_desc = (raw_desc if isinstance(raw_desc, str) else f"Cloned from {src_lid}/{src_cid}").strip()
        require(0 < len(cell_name) <= 120 and not any(ord(c) < 32 for c in cell_name), "Invalid cell name")
        require(len(cell_desc) <= 2000 and "\0" not in cell_desc and not PRIVATE_RE.search(cell_name + "\n" + cell_desc), "Invalid cell description")

        src_readme = src_cell.get("readme") if isinstance(src_cell.get("readme"), str) else f"{src_dir}/README.md"
        new_readme = path_map.get(src_readme, f"{dst_dir}/README.md")
        if new_readme not in path_map.values():
            readme_text = f"# {cell_name}\n\nCloned from `{src_lid}/{src_cid}` at `{head[:12]}`.\n"
            validate_text_content(new_readme, readme_text)
            self._write_repo_file(new_readme, readme_text)
            written.append(new_readme)

        new_cell = {
            "id": dst_cid, "name": cell_name, "description": cell_desc, "directory": dst_dir,
            "kind": src_cell.get("kind", "circuit"), "readme": new_readme, "project_id": None,
            "requires_external_models": bool(src_cell.get("requires_external_models", False)), "views": new_views,
        }
        updated_manifest = {**manifest, "cells": [*manifest["cells"], new_cell]}
        self._write_repo_file(manifest_path, json.dumps(updated_manifest, indent=2, ensure_ascii=False) + "\n")
        return {"schema": SCHEMA, "state": "complete", "status": "complete", "operation": "clone_cell", "source_library_id": src_lid, "source_cell_id": src_cid, "library_id": dst_lid, "cell_id": dst_cid, "directory": dst_dir, "base_commit": head,  "files": written}

    def _create_view_impl(self, args: dict) -> dict:
        lid, cid, vid = identifier(args.get("library_id")), identifier(args.get("cell_id")), identifier(args.get("view_id"))
        base_commit = args.get("base_commit")
        require(vid in VIEW_SPECS, f"Unsupported view id: {vid}")
        spec = VIEW_SPECS[vid]
        kind = args.get("kind")
        resolved_kind = spec["kind"] if kind is None else kind
        require(resolved_kind == spec["kind"], f"View {vid} requires kind={spec['kind']}")

        label = args.get("label")
        resolved_label = spec["default_label"] if label is None else str(label).strip()
        require(0 < len(resolved_label) <= 120 and not any(ord(c) < 32 for c in resolved_label) and not PRIVATE_RE.search(resolved_label), "Invalid view label")

        level, resolved_level = args.get("level"), None
        if level is not None:
            require(resolved_kind == "rnl", "View level is only supported for RNL schematic/symbol views")
            require(isinstance(level, str) and 0 < len(level.strip()) <= 120 and not any(ord(c) < 32 for c in level) and not PRIVATE_RE.search(level), "Invalid view level")
            resolved_level = level.strip()

        head = self._head()
        require(base_commit == head and self._branch() is not None, "Base commit changed or checkout is detached", "conflict", 409)
        _, _, manifest, _, cell = self._resolve_cell(head, lid, cid)
        manifest_path = f"lib/{lid}/library.json"

        cell_idx = next(idx for idx, item in enumerate(manifest["cells"]) if isinstance(item, dict) and item.get("id") == cid)
        views = cell.get("views", [])
        require(isinstance(views, list) and len(views) < MAX_VIEWS_PER_CELL, "Cell reached view limit or invalid views manifest", "conflict", 409)
        require(not any(isinstance(v, dict) and v.get("id") == vid for v in views), f"View already exists in cell: {vid}", "conflict", 409)

        filename = args.get("filename")
        if filename is None:
            resolved_filename = "config.json" if vid == "simulation" else "notes.md" if vid == "docs" else f"{cid}{spec['default_ext']}"
        else:
            require(isinstance(filename, str) and "/" not in filename and "\\" not in filename and ".." not in filename, "Invalid view filename")
            resolved_filename = identifier(filename)
            require(PurePosixPath(resolved_filename).suffix.lower() in spec["allowed_exts"], f"Unsupported file extension for view {vid}")

        directory = str(cell.get("directory") or f"lib/{lid}/{cid}")
        entry_path = relative_path(f"{directory}/{spec['subdir']}/{resolved_filename}")
        require(self._file(entry_path) is None, f"Target view file already exists: {entry_path}", "conflict", 409)

        content = args.get("content")
        view_text = default_view_content(lid, cid, cell.get("name") or cid, vid) if content is None else content
        validate_text_content(entry_path, view_text)
        if resolved_kind == "json":
            try:
                parsed = json.loads(view_text)
            except ValueError:
                raise LocalLibraryError("invalid_json", "Simulation view JSON is invalid", 400) from None
            require(isinstance(parsed, dict), "Simulation view JSON must be an object", "invalid_json", 400)

        new_view: dict = {"id": vid, "label": resolved_label, "kind": resolved_kind, "entry": entry_path, "files": [entry_path]}
        if resolved_level is not None:
            new_view["level"] = resolved_level
        elif vid == "schematic" and content is None:
            new_view["level"] = safe_subckt_id(cid)

        updated_cell = {**cell, "views": [*views, new_view]}
        updated_cells = [*manifest["cells"][:cell_idx], updated_cell, *manifest["cells"][cell_idx + 1:]]
        updated_manifest = {**manifest, "cells": updated_cells}
        self._write_repo_file(manifest_path, json.dumps(updated_manifest, indent=2, ensure_ascii=False) + "\n")
        self._write_repo_file(entry_path, view_text)
        files = [manifest_path, entry_path]
        return {"schema": SCHEMA, "state": "complete", "status": "complete", "operation": "create_view", "library_id": lid, "cell_id": cid, "view_id": vid, "view_kind": resolved_kind, "view": new_view, "entry": entry_path, "base_commit": head,  "files": files}

    def _finalize_delete(self, operation: str, head: str, plan: dict, manifest_rel: str, manifest_data: dict, stop_dir: str, prune_dir: str | None, msg: str, extra: dict) -> dict:
        require(not plan["total_dependents"], plan["warning"], "referenced_object", 409)
        self._write_repo_file(manifest_rel, json.dumps(manifest_data, indent=2, ensure_ascii=False) + "\n")
        self._remove_repo_files(plan["files_to_delete"], stop_dir=stop_dir, prune_dir=prune_dir)
        commit_files = [manifest_rel, *plan["files_to_delete"]]
        return {
            "schema": SCHEMA, "state": "complete", "status": "complete", "operation": operation,
            "library_id": plan["library_id"], "base_commit": head,
            "deleted_files": plan["files_to_delete"], "dependents": plan["dependents"],
            "total_dependents": plan["total_dependents"], "truncated": plan["truncated"], "warning": plan["warning"], "files": commit_files,
            **extra,
        }

    def _delete_library_impl(self, args: dict) -> dict:
        base_commit, head = args.get("base_commit"), self._head()
        require(base_commit == head and self._branch() is not None, "Base commit changed or checkout is detached", "conflict", 409)
        plan = self._resolve_delete_plan(head, "library", args.get("library_id"))
        lid, manifest_path = plan["library_id"], plan["manifest_path"]
        updated_catalog = {**plan["catalog"], "libraries": [item for item in plan["catalog"]["libraries"] if not (isinstance(item, dict) and item.get("id") == lid)]}
        return self._finalize_delete("delete_library", head, plan, "lib/catalog.json", updated_catalog, "lib", f"lib/{lid}", f"Delete library {lid}", {"affected_cells_count": plan["affected_cells_count"]})

    def _delete_cell_impl(self, args: dict) -> dict:
        base_commit, head = args.get("base_commit"), self._head()
        require(base_commit == head and self._branch() is not None, "Base commit changed or checkout is detached", "conflict", 409)
        plan = self._resolve_delete_plan(head, "cell", args.get("library_id"), args.get("cell_id"))
        lid, cid, manifest_path = plan["library_id"], plan["cell_id"], plan["manifest_path"]
        updated_manifest = {**plan["manifest"], "cells": [c for c in plan["manifest"]["cells"] if not (isinstance(c, dict) and c.get("id") == cid)]}
        return self._finalize_delete("delete_cell", head, plan, manifest_path, updated_manifest, f"lib/{lid}", plan["cell_dir"], f"Delete cell {lid}/{cid}", {"cell_id": cid})

    def _delete_view_impl(self, args: dict) -> dict:
        base_commit, head = args.get("base_commit"), self._head()
        require(base_commit == head and self._branch() is not None, "Base commit changed or checkout is detached", "conflict", 409)
        plan = self._resolve_delete_plan(head, "view", args.get("library_id"), args.get("cell_id"), args.get("view_id"))
        lid, cid, vid, manifest_path = plan["library_id"], plan["cell_id"], plan["view_id"], plan["manifest_path"]
        manifest, cell = plan["manifest"], plan["cell"]
        cell_idx = next(idx for idx, item in enumerate(manifest["cells"]) if isinstance(item, dict) and item.get("id") == cid)
        updated_cell = {**cell, "views": [v for v in cell["views"] if not (isinstance(v, dict) and v.get("id") == vid)]}
        updated_manifest = {**manifest, "cells": [*manifest["cells"][:cell_idx], updated_cell, *manifest["cells"][cell_idx + 1 :]]}
        return self._finalize_delete("delete_view", head, plan, manifest_path, updated_manifest, plan["cell_dir"], None, f"Delete view {vid} in {lid}/{cid}", {"cell_id": cid, "view_id": vid, "preserved_shared_files": plan["preserved_shared_files"]})

    def execute(self, operation: str, args: dict, idempotency_key: str) -> dict:
        require(isinstance(operation, str) and operation in EXECUTE_OPERATIONS, f"Unsupported library write operation: {operation}")
        require(isinstance(args, dict), "Write operation arguments must be a JSON object")
        require(isinstance(idempotency_key, str) and 8 <= len(idempotency_key) <= 160 and idempotency_key.isprintable(), "A printable idempotency_key (8-160 chars) is required")

        fingerprint = digest({"workspace":self.workspace_id,"operation": operation, "args": args})
        receipt_path = self._receipt_path(idempotency_key)
        from .workspace_tree import transaction, execute
        with self._lock,transaction(self):
            if receipt_path.is_file():
                saved = json.loads(receipt_path.read_text(encoding="utf-8"))
                if saved.get("fingerprint") != fingerprint:
                    raise LocalLibraryError("conflict", "Idempotency key already used with different library arguments", 409)
                return saved["response"]
            response = execute(self,operation,args)
            atomic_write_json(receipt_path, {"fingerprint": fingerprint, "operation": operation, "response": response})
            return response


    def _execute_draft(self, operation, args):
        return getattr(self, "_"+operation+"_impl")(args)


class LocalLibraryManager:
    """Resolve and persist the active local circuit library Git workspace for SpiceOwl Connector."""

    CONFIG_FILENAME = "local-library-workspace.json"
    DEFAULT_DIRNAME = "local-libraries"

    def __init__(self, data_dir: str | Path | None = None, *, explicit_workspace: str | Path | None = None):
        self.data_dir = Path(data_dir).expanduser().resolve() if data_dir is not None else default_state_dir("spiceowl")
        self._config_path = self.data_dir / self.CONFIG_FILENAME
        self._explicit = Path(explicit_workspace).expanduser().resolve() if explicit_workspace else None
        self._lock = threading.RLock()
        self._workflow: LocalLibraryWorkflow | None = None

    def _validate_workspace_dir(self, path: Path) -> Path:
        require(path.exists() and path.is_dir() and not path.is_symlink(), f"Library workspace directory not found: {path}", "not_found", 404)
        resolved = path.resolve(strict=True)
        require((resolved / ".git").exists(), f"Library workspace is not a Git repository: {resolved}")
        require((resolved / "lib" / "catalog.json").is_file(), f"Library workspace is missing lib/catalog.json: {resolved}")
        return resolved

    def _ensure_default_workspace(self) -> Path:
        self.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        repo_dir = self.data_dir / self.DEFAULT_DIRNAME
        repo_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        git_bin = shutil.which("git") or "git"
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_AUTHOR_NAME="ChipDock", GIT_AUTHOR_EMAIL="local@chipdock.invalid", GIT_COMMITTER_NAME="ChipDock", GIT_COMMITTER_EMAIL="local@chipdock.invalid", LC_ALL="C")
        if (repo_dir / ".git").exists():
            return self._validate_workspace_dir(repo_dir)
        subprocess.run([git_bin, "init", "--initial-branch=main", str(repo_dir)], env=env, stdin=subprocess.DEVNULL, capture_output=True, check=True, **windows_no_window_kwargs())
        cat_path = repo_dir / "lib" / "catalog.json"
        if not cat_path.is_file():
            cat_path.parent.mkdir(parents=True, exist_ok=True)
            cat_path.write_bytes((json.dumps({"schema": CATALOG_SCHEMA, "libraries": []}, indent=2) + "\n").encode("utf-8"))
        return repo_dir

    def _resolve_workflow(self) -> LocalLibraryWorkflow:
        with self._lock:
            if self._explicit is not None:
                root = self._validate_workspace_dir(self._explicit)
                if self._workflow is None or self._workflow.root != root or self._workflow.managed:
                    self._workflow = LocalLibraryWorkflow(root, self.data_dir, managed=False)
                return self._workflow
            if self._config_path.is_file() and not self._config_path.is_symlink():
                try:
                    raw = json.loads(self._config_path.read_text(encoding="utf-8"))
                    ws = raw.get("workspace_dir") if isinstance(raw, dict) else None
                    if isinstance(ws, str) and ws.strip():
                        root = self._validate_workspace_dir(Path(ws).expanduser())
                        if self._workflow is None or self._workflow.root != root or self._workflow.managed:
                            self._workflow = LocalLibraryWorkflow(root, self.data_dir, managed=False)
                        return self._workflow
                except (OSError, ValueError) as exc:
                    raise LocalLibraryError("conflict","Selected library unavailable: "+str(exc),409) from exc
            root = self._ensure_default_workspace()
            if self._workflow is None or self._workflow.root != root or not self._workflow.managed:
                self._workflow = LocalLibraryWorkflow(root, self.data_dir, managed=True)
            return self._workflow

    def get_workspace_info(self) -> dict:
        wf = self._resolve_workflow()
        return {"schema": SCHEMA, "workspace_dir": str(wf.root), "managed": wf.managed, "branch": wf._branch(), "base_commit": wf._head()}

    def set_workspace(self, *, workspace_dir: str | None = None, reset: bool = False) -> dict:
        with self._lock:
            require(self._explicit is None, "Workspace is locked by explicit --library-workspace configuration", "conflict", 409)
            if reset:
                if self._config_path.exists():
                    self._config_path.unlink()
                self._workflow = None
                return self.get_workspace_info()
            require(isinstance(workspace_dir, str) and bool(workspace_dir.strip()), "workspace_dir must be a non-empty path")
            root = self._validate_workspace_dir(Path(workspace_dir).expanduser())
            wf = LocalLibraryWorkflow(root, self.data_dir, managed=False)
            atomic_write_json(self._config_path, {"workspace_dir": str(root)})
            self._workflow = wf
            return self.get_workspace_info()

    def read(self, operation: str, args: dict | None = None) -> dict:
        if operation in ("find_symbol", "inspect_symbol"):
            require(callable(getattr(self, "oa_request", None)), "OA Connector unavailable")
            return self.oa_request(operation, args or {})
        return self._resolve_workflow().read(operation, args)

    def execute(self, operation: str, args: dict, idempotency_key: str) -> dict:
        workflow=self._resolve_workflow()
        workflow.oa_request = getattr(self, "oa_request", None)
        workflow.pdk_lut_path=getattr(self,'pdk_lut_path',None)
        workflow.direct_manager=getattr(self,'direct_manager',None)
        return workflow.execute(operation, args, idempotency_key)
