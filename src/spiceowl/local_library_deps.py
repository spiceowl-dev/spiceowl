"""Dependency scanning and file-ownership helpers for deleting local circuit libraries, cells, and views."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import PurePosixPath
import re

from spiceowl.local_library_templates import relative_path, safe_subckt_id

DELETE_SCOPES = frozenset({"library", "cell", "view"})
MAX_DEPENDENTS = 50
MAX_SOURCE_SCANS = 500
CIRCUIT_EXTS = frozenset({".scs", ".rnl", ".va", ".v", ".sv"})

SPECTRE_INCLUDE_RE = re.compile(r'^\s*(?:ahdl_include|include|\.include|\.lib)\s+["\']?([^"\'\s]+)["\']?', re.I)
VA_INCLUDE_RE = re.compile(r'^\s*`include\s+"([^"]+)"')
RNL_INCLUDE_RE = re.compile(r'@INCLUDE\s*\(\s*["\']([^"\']+)["\']')
SUBCKT_INST_RE = re.compile(r'^\s*([A-Za-z_][\w.$<>\[\]]*)\s*\([^)]*\)\s+([A-Za-z_][\w.$]*)(?:\s|$)')

NON_INSTANCE_KEYWORDS = frozenset(
    {
        "subckt",
        "ends",
        "model",
        "parameters",
        "simulator",
        "options",
        "include",
        "ahdl_include",
        "global",
        "section",
        "endsection",
        "library",
        "endlibrary",
        "alter",
        "save",
        "ic",
        "nodeset",
        "module",
        "endmodule",
    }
)


def _norm_ref(raw: str) -> str:
    return raw.strip().replace("\\", "/")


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


def format_dependency_warning(scope: str, total_dependents: int) -> str:
    """Return Cadence Virtuoso Library Manager-style warning message (warn only, never auto-fix)."""
    del scope
    if total_dependents > 0:
        return (
            f"检测到 {total_dependents} 处其他单元/视图引用了待删除对象。"
            "遵循 Virtuoso Library Manager 管理方式：系统仅提示依赖警告，不会自动修改或修复引用方，"
            "继续删除可能导致上述单元依赖损坏（可通过 Git 历史恢复）。"
        )
    return (
        "未在当前工作区检测到显式跨单元引用。"
        "遵循 Virtuoso Library Manager 管理方式：系统不对外部或隐式依赖关系损坏负责；"
        "删除将提交至当前 Git 分支（可通过 Git 历史恢复）。"
    )


def _match_include_path(inc: str, target_prefix: str, scope: str, cell_id: str | None, delete_set: set[str], basenames: set[str]) -> bool:
    norm = _norm_ref(inc)
    if not norm:
        return False
    if target_prefix and target_prefix in norm:
        return True
    if scope == "cell" and cell_id and f"/{cell_id}/" in norm:
        return True
    if any(norm == p or norm.endswith("/" + p) or p.endswith("/" + norm.lstrip("./")) for p in delete_set):
        return True
    return PurePosixPath(norm).name in basenames


def _cell_subckt_names(cell: dict) -> set[str]:
    names: set[str] = set()
    cid = cell.get("id")
    if isinstance(cid, str) and cid:
        names.add(cid)
        names.add(safe_subckt_id(cid))
    for v in cell.get("views") or []:
        if isinstance(v, dict) and v.get("kind") == "rnl":
            lvl = v.get("level")
            if isinstance(lvl, str) and lvl and lvl != "@top":
                names.add(lvl)
    return names


def find_dependents(
    catalog: dict,
    manifests_by_lib: dict[str, dict],
    read_blob: Callable[[str], bytes | None],
    *,
    scope: str,
    library_id: str,
    cell_id: str | None = None,
    view_id: str | None = None,
    cell_dir: str | None = None,
    files_to_delete: list[str] | tuple[str, ...] = (),
    target_view_kind: str | None = None,
) -> dict:
    """Scan manifests and circuit sources in the workspace for references to the delete target."""
    del catalog, view_id
    delete_set = set(files_to_delete)
    target_prefix = f"lib/{library_id}/" if scope == "library" else (cell_dir.rstrip("/") + "/" if scope == "cell" and cell_dir else "")
    target_basenames = {PurePosixPath(p).name for p in delete_set if PurePosixPath(p).suffix.lower() in CIRCUIT_EXTS}

    target_subckts: set[str] = set()
    if scope == "library":
        for c in manifests_by_lib.get(library_id, {}).get("cells", []):
            if isinstance(c, dict):
                target_subckts.update(_cell_subckt_names(c))
    elif scope == "cell" or (scope == "view" and target_view_kind in ("rnl", "spectre", "veriloga")):
        target_cell = next(
            (c for c in manifests_by_lib.get(library_id, {}).get("cells", []) if isinstance(c, dict) and c.get("id") == cell_id),
            None,
        )
        if target_cell:
            target_subckts.update(_cell_subckt_names(target_cell))

    hits: dict[tuple[str, str, str], dict] = {}
    scanned_entries: set[tuple[str, str, str, str]] = set()
    scanned = 0

    for other_lid, other_manifest in manifests_by_lib.items():
        if scope == "library" and other_lid == library_id:
            continue
        for other_cell in other_manifest.get("cells") or []:
            if not isinstance(other_cell, dict):
                continue
            other_cid = str(other_cell.get("id") or "")
            if not other_cid:
                continue
            if scope in ("cell", "view") and other_lid == library_id and other_cid == cell_id:
                continue
            other_cell_dir = str(other_cell.get("directory") or f"lib/{other_lid}/{other_cid}").rstrip("/")
            other_prefix = other_cell_dir + "/"

            for other_view in other_cell.get("views") or []:
                if not isinstance(other_view, dict):
                    continue
                other_vid = str(other_view.get("id") or "")
                if not other_vid:
                    continue
                key = (other_lid, other_cid, other_vid)
                reasons: set[str] = set()
                matched: list[str] = []

                try:
                    refs = _view_all_refs(other_view)
                except Exception:
                    refs = set()
                for ref in sorted(refs):
                    if ref in delete_set or (target_prefix and ref.startswith(target_prefix)):
                        reasons.add("manifest_file")
                        if ref not in matched and len(matched) < 5:
                            matched.append(ref)

                other_entry = other_view.get("entry")
                if (
                    scanned < MAX_SOURCE_SCANS
                    and other_view.get("kind") in ("rnl", "spectre", "veriloga")
                    and isinstance(other_entry, str)
                    and other_entry.startswith(other_prefix)
                ):
                    scan_key = (other_lid, other_cid, other_vid, other_entry)
                    if scan_key not in scanned_entries:
                        scanned_entries.add(scan_key)
                        scanned += 1
                        raw = read_blob(other_entry)
                        if raw is not None:
                            text = raw.decode("utf-8", errors="ignore")
                            for line in text.splitlines():
                                for regex in (SPECTRE_INCLUDE_RE, VA_INCLUDE_RE, RNL_INCLUDE_RE):
                                    m_inc = regex.search(line)
                                    if m_inc and _match_include_path(m_inc.group(1), target_prefix, scope, cell_id, delete_set, target_basenames):
                                        reasons.add("netlist_include")
                                        inc_val = _norm_ref(m_inc.group(1))
                                        if inc_val not in matched and len(matched) < 5:
                                            matched.append(inc_val)
                                stripped = line.lstrip()
                                if target_subckts and not stripped.startswith(("//", "*")):
                                    m_inst = SUBCKT_INST_RE.match(line)
                                    if m_inst and m_inst.group(1).lower() not in NON_INSTANCE_KEYWORDS and m_inst.group(2) in target_subckts:
                                        reasons.add("subckt_instance")
                                        if m_inst.group(2) not in matched and len(matched) < 5:
                                            matched.append(m_inst.group(2))

                if reasons:
                    hits[key] = {
                        "library_id": other_lid,
                        "cell_id": other_cid,
                        "cell_name": str(other_cell.get("name") or other_cid),
                        "view_id": other_vid,
                        "reasons": sorted(reasons),
                        "matched": matched,
                    }

    items = [hits[k] for k in sorted(hits)]
    total = len(items)
    return {
        "dependents": items[:MAX_DEPENDENTS],
        "total_dependents": total,
        "truncated": total > MAX_DEPENDENTS,
        "warning": format_dependency_warning(scope, total),
    }
