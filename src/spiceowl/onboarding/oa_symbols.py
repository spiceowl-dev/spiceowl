"""Read only explicitly selected OA masters. No schematic traversal or model inference."""
import json
import re
from pathlib import Path

from ..local_library_templates import require
from . import ssh_import as ssh
from .virtuoso_rnl import OA_SYMBOL_PROCEDURES, _box_center, _fmt_num

_NAME = re.compile(r"[A-Za-z0-9_+.$-]{1,160}")


def name(value):
    require(isinstance(value, str) and _NAME.fullmatch(value) and value not in (".", "..")
            and "__OUT_JSON__" not in value,
            "Expected a simple OA name")
    return value


def master(source):
    require(isinstance(source, dict), "Expected symbol.library and symbol.cell")
    return name(source.get("library")), name(source.get("cell")), name(source.get("view", "symbol"))


_FIND = r"""
let((lib cv item cell first port count)
  lib = ddGetObj(__LIB__)
  port = outfile("__OUT_JSON__")
  fprintf(port "{\"ok\":true,\"found\":%s,\"cells\":[" if(lib "true" "false"))
  first = t
  count = 0
  when(lib
    foreach(item lib~>cells
      cell = item~>name
      when(count < 101 && rexMatchp(__QUERY__ lowerCase(cell)) && ddGetObj(__LIB__ cell __VIEW__)
        cv = nil
        errset(cv = dbOpenCellViewByType(__LIB__ cell __VIEW__ "schematicSymbol" "r") nil)
        when(cv
          dbClose(cv)
          unless(first fprintf(port ","))
          first = nil
          fprintf(port "%s" soJsonStr(cell))
          count = count + 1
        )
      )
    )
  )
  fprintf(port "]}")
  close(port)
)
exit()
"""

_DUMP = r"""
soSpectreOnly = t
let((cv item lib cell view first port)
  port = outfile("__OUT_JSON__")
  fprintf(port "{\"ok\":true,\"symbols\":[")
  first = t
  foreach(item __MASTERS__
    lib = car(item)
    cell = cadr(item)
    view = caddr(item)
    cv = nil
    errset(cv = dbOpenCellViewByType(lib cell view "schematicSymbol" "r") nil)
    when(cv
      unless(first fprintf(port ","))
      first = nil
      fprintf(port "%s" soDumpSymbolJson(cv lib cell view))
      dbClose(cv)
    )
  )
  fprintf(port "]}")
  close(port)
)
exit()
"""


def inspect(sym):
    scale = float(sym.get("dbu") or 160) / 10
    require(scale > 0, "Invalid OA DBU")
    def coords(point):
        return [float(_fmt_num(v * scale)) for v in point] if point else None
    order = sym.get("termOrder") or []
    terms = []
    for pin in sym["terms"]:
        key = pin["name"]
        terms.append(dict(name=key, direction=pin["dir"], xy=coords(_box_center(pin["bBox"])),
                          terminal=order.index(key) + 1 if key in order else None))
    issues = []
    names = [t["name"] for t in terms]
    if not order or len(order) != len(names) or set(order) != set(names) or len(set(names)) != len(names):
        issues.append("Verify terminal order explicitly")
    if not sym.get("bBox") or any(t["xy"] is None for t in terms):
        issues.append("Missing symbol or pin geometry")
    return dict(issues=issues, library=sym["lib"], cell=sym["cell"], view=sym["view"], cdf=sym.get("cdf", {}),
                terminal_order=order, terminals=terms, bounding_box=coords(sym["bBox"]),
                coordinates="RNL local R0, origin (0,0)", rnl_units_per_oa_unit=scale)


def connector(controller, ssh_dir):
    from ..standalone_agent import _resolve_library_host
    cfg = (Path(ssh_dir) if ssh_dir else Path.home() / ".ssh") / "config"

    def request(op, args, masters=None):
        require(isinstance(args.get("host_id"), str) and args["host_id"], "Select host_id")
        host = _resolve_library_host(controller, args["host_id"])
        catalog = ssh.validate_remote_path(args.get("cds_lib"))
        require(catalog.endswith("/cds.lib"), "Specify the project cds.lib")
        if op == "find_symbol":
            lib, view = name(args.get("library")), name(args.get("view", "symbol"))
            query = name(args.get("query")).lower()
            script = _FIND.replace("__LIB__", json.dumps(lib)).replace("__VIEW__", json.dumps(view))
            script = script.replace("__QUERY__", json.dumps(re.escape(query)))
        else:
            targets = sorted(set(masters if masters is not None else [master(args)]))
            require(0 < len(targets) <= 64, "Select 1–64 OA masters per batch")
            items = " ".join("list(" + " ".join(json.dumps(name(n)) for n in row) + ")" for row in targets)
            script = _DUMP.replace("__MASTERS__", "list(" + items + ")")
        payload = dict(action="oa_symbols", cds_lib=catalog, skill=OA_SYMBOL_PROCEDURES + script,
                       allowed_exts=[], sensitive_exact=sorted(ssh._SENSITIVE_EXACT),
                       sensitive_suffixes=list(ssh._SENSITIVE_SUFFIXES),
                       sensitive_substrings=list(ssh._SENSITIVE_SUBSTRINGS))
        result = ssh._run_remote(ssh.validate_ssh_target(host.get("ssh_target") or host["host_id"]),
                                 cfg if cfg.is_file() else None, payload, ssh_hostname=host.get("ssh_hostname"),
                                 timeout=ssh.SCHEMATIC_EXPORT_TIMEOUT_SECONDS)
        info = dict(host_id=host["host_id"], cds_lib=catalog, tool=result["tool"])
        if op == "find_symbol":
            require(result.get("found"), "OA library not found in cds.lib")
            cells = result["cells"]
            return dict(**info, library=lib, view=view, cells=cells[:100], truncated=len(cells) > 100)
        symbols = {(s["lib"], s["cell"], s["view"]): s for s in result["symbols"]}
        require(symbols.keys() <= set(targets), "Unexpected OA identity")
        if masters is not None:
            return symbols
        require(targets[0] in symbols, "Symbol view unavailable")
        return {**info, **inspect(symbols[targets[0]])}
    return request
