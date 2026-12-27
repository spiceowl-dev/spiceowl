"""Constants, path/content guards, and default RNL/Verilog-A templates for local circuit libraries."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re

from spiceowl._platform import chmod_private
from spiceowl.rnl_headers import SPECTRE_HEADER, symbol_header

SCHEMA = "circuitgit.library-workflow.v1"
CATALOG_SCHEMA = "circuitgit.libraries.v1"
LIBRARY_SCHEMA = "circuitgit.library.v1"
ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
SHA_RE = re.compile(r"[a-f0-9]{40}\Z")
PRIVATE_RE = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|"
    r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9_-]{24,})\b|"
    r"https?://[^\s/@:]+:[^\s/@]+@|/(?:Users|home)/[^/\s]+/",
    re.I,
)
MAX_FILE = 1024 * 1024
MAX_OUTPUT = 4 * 1024 * 1024
MAX_VIEWS_PER_CELL = 32
TEXT_EXTS = {".vams", ".vh", ".vamsinc", ".inc", ".sp", ".spi", ".cir", ".spice", ".scs", ".rnl", ".va", ".v", ".sv", ".json", ".md", ".txt", ".ocn", ".il"}
CELL_KINDS = {"circuit", "testbench", "primitive", "subcircuit", "symbol"}

VIEW_SPECS = {
    "schematic": {"kind": "rnl", "default_label": "Schematic", "subdir": "schematic", "default_ext": ".scs", "allowed_exts": {".scs", ".rnl"}},
    "symbol": {"kind": "rnl", "default_label": "Symbol", "subdir": "symbol", "default_ext": ".rnl", "allowed_exts": {".rnl", ".scs"}},
    "veriloga": {"kind": "veriloga", "default_label": "Verilog-A", "subdir": "veriloga", "default_ext": ".va", "allowed_exts": {".va"}},
    "netlist": {"kind": "spectre", "default_label": "Netlist", "subdir": "netlist", "default_ext": ".scs", "allowed_exts": {".scs", ".txt"}},
    "simulation": {"kind": "json", "default_label": "Simulation", "subdir": "simulation", "default_ext": ".json", "allowed_exts": {".json"}},
    "docs": {"kind": "markdown", "default_label": "Documentation", "subdir": "docs", "default_ext": ".md", "allowed_exts": {".md", ".txt"}},
}

READ_OPERATIONS = frozenset({"find_symbol", "inspect_symbol", "check_library", "capability", "catalog", "describe", "read_design", "read_source", "read_file", "receipt", "branches", "delete_preview","workspace_status","impact","history","restore_preview","commit_preview","diff","preview_unregistered"})
EXECUTE_OPERATIONS = frozenset(
    {"sync_pdk_symbols","run_tb_ci","apply_changes","register_cell","rename_cell","restore_checkpoint","commit","restore","switch_branch","create_branch","submit_pr","save_design", "create_library", "create_cell", "clone_cell", "create_view", "delete_library", "delete_cell", "delete_view"}
)


class LocalLibraryError(ValueError):
    """Structured error mapped to HTTP status codes by SpiceOwl's web server."""

    def __init__(self, code: str, message: str, status: int = 400, details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.status = int(status)
        self.details = dict(details or {})


def require(condition: bool, message: str, code: str = "invalid_request", status: int = 400) -> None:
    if not condition:
        raise LocalLibraryError(code, message, status)


def canonical(value) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def digest(value) -> str:
    raw = value if isinstance(value, bytes) else canonical(value).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def identifier(value) -> str:
    require(isinstance(value, str) and bool(ID_RE.fullmatch(value)) and ".." not in value, "Invalid library/cell identifier")
    return value


def branch_name(value) -> str:
    require(
        isinstance(value, str)
        and len(value) <= 180
        and bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_./-]*", value))
        and ".." not in value
        and "//" not in value
        and not value.endswith(("/", ".", ".lock"))
        and all(not p.startswith(".") for p in value.split("/")),
        "Invalid branch name",
    )
    return value


def relative_path(value) -> str:
    require(isinstance(value, str) and 0 < len(value.encode("utf-8")) <= 512, "Invalid source path")
    parts = value.split("/")
    require(
        parts[0] in {"lib", "projects"}
        and all(p and p not in {".", ".."} and not p.startswith(".") for p in parts)
        and not any(c in value for c in "\\:%?#")
        and not any(ord(c) < 32 or ord(c) == 127 for c in value),
        "Invalid source path",
    )
    require(
        not any(p.lower() in {"private", "pdks", "psf", "ahdlsimdb", "node_modules"} for p in parts)
        and not value.endswith(".local.json"),
        "Private/runtime files are outside the library workflow",
    )
    return value


def safe_subckt_id(cell_id: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_]", "_", cell_id)
    return ("CELL_" + safe) if (not safe or not safe[0].isalpha()) else safe


def norm_lf(raw: bytes | None) -> bytes | None:
    return raw.replace(b"\r\n", b"\n") if raw is not None else None


def atomic_write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    chmod_private(tmp, 0o600)
    with tmp.open('rb+') as stream:
        os.fsync(stream.fileno())
    os.replace(tmp, path)
    chmod_private(path, 0o600)


def validate_text_content(rel: str, text: str) -> None:
    rel = relative_path(rel)
    require(PurePosixPath(rel).suffix.lower() in TEXT_EXTS, f"Unsupported text file extension: {rel}")
    require(isinstance(text, str) and len(text.encode("utf-8")) <= MAX_FILE, "Text content exceeds 1 MiB limit", "too_large", 413)
    require("\0" not in text, "Binary content is not allowed")
    require(not PRIVATE_RE.search(text), "Private keys, credentials, or home directories cannot be committed", "invalid_content", 400)


def default_cell_netlist(cell_id: str) -> str:
    safe = safe_subckt_id(cell_id)
    return (
        f"// ChipDock starter schematic for {safe}\n"
        f"{SPECTRE_HEADER}\n"
        "simulator lang=spectre\n"
        f"subckt {safe} IN OUT VDD VSS\n"
        "    R0 (IN OUT) resistor r=1k\n"
        '// @RNL(author="chipdock-starter") {\n'
        '//   #"R0" @PLACE(0, 0) => @ORIENT("R90");\n'
        '//   %in = $IO_PORT @ATTACH &"IN" => @PLACE(-12, 0) => @ORIENT("R0");\n'
        '//   %out = $IO_PORT @ATTACH &"OUT" => @PLACE(12, 0) => @ORIENT("R180");\n'
        '//   %vdd = $IO_PORT @ATTACH &"VDD" => @PLACE(0, 10) => @ORIENT("R270");\n'
        '//   %vss = $IO_PORT @ATTACH &"VSS" => @PLACE(0, -10) => @ORIENT("R90");\n'
        '//   &"IN" @WIRE(mode="straight") {%in::pin #"R0":1};\n'
        '//   &"OUT" @WIRE(mode="straight") {#"R0":2 %out::pin}\n'
        "// }\n"
        f"ends {safe}\n"
    )


def default_view_content(lid: str, cid: str, cell_name: str, vid: str) -> str:
    safe = safe_subckt_id(cid)
    if vid == "schematic":
        return default_cell_netlist(cid)
    if vid == "symbol":
        sym, pkg = safe.upper(), f"{safe.lower()}_symbol"
        return (
            f"{symbol_header(pkg)}@RNL {{\n"
            f"  ${sym} = @DEFINE-SYMBOL(box=[-4, -3, 4, 3]) {{\n"
            "    @LINE {(-3, -2) (3, -2) (3, 2) (-3, 2) (-3, -2)};\n"
            "    @LINE {(-4, 0) (-3, 0)}; @LINE {(3, 0) (4, 0)};\n"
            "    @LINE {(0, 3) (0, 2)}; @LINE {(0, -2) (0, -3)};\n"
            '    %in = (-4, 0) @PIN(terminal=1, direction="left");\n'
            '    %out = (4, 0) @PIN(terminal=2, direction="right");\n'
            '    %vdd = (0, 3) @PIN(terminal=3, direction="up");\n'
            '    %vss = (0, -3) @PIN(terminal=4, direction="down");\n'
            '    ? @TEXT("${name}", key="name", halign="middle") => @PLACE(0, 4)\n'
            "  }\n}\n"
        )
    if vid == "veriloga":
        return (
            '`include "disciplines.vams"\n`include "constants.vams"\n\n'
            f"module {safe}(in, out);\n  inout in, out;\n  electrical in, out;\n"
            "  analog begin\n    V(out) <+ V(in);\n  end\nendmodule\n"
        )
    if vid == "netlist":
        return f"simulator lang=spectre\nsubckt {safe} IN OUT VDD VSS\n    R0 (IN OUT) resistor r=1k\nends {safe}\n"
    if vid == "simulation":
        return json.dumps({"parameters": {}, "analysis": {}, "description": f"Simulation configuration for {cid}"}, indent=2, ensure_ascii=False) + "\n"
    return f"# {cell_name}\n\nDocumentation for `{lid}/{cid}`.\n"
