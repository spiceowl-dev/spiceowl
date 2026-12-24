"""Pre-layout symbol annotations for exactly one managed Spectre entry."""
import json
import re

from .local_library_deps import resolve_design, save_design
from .local_library_templates import MAX_FILE, digest, identifier, require
from .onboarding.oa_symbols import master, name
from .onboarding.virtuoso_rnl import _build_symbol_definition, _rnl_quote
from .rnl_design import scan

_MARK = "// spiceowl-oa-begin "
_END = "// spiceowl-oa-end\n"
_BLOCK = re.compile(r"^// spiceowl-oa-begin ([a-f0-9]{64})\n(.*?)^// spiceowl-oa-end\n", re.M | re.S)


def validate_source(src, count):
    key = master(src)
    require(set(src) <= {"library", "cell", "view", "terminal_order"}, "Unknown symbol field")
    if "terminal_order" in src:
        order = src["terminal_order"]
        require(isinstance(order, list) and len(order) == count
                and all(isinstance(t, str) and t.strip() for t in order)
                and len(set(order)) == count, "Expected one unique terminal name per port")
    return key


def register(s, a):
    lid = identifier(a.get("library_id"))
    _, libs = s.view._load_all_manifests(s.head)
    require(lid in libs, "Unknown library")
    path = f"lib/{lid}/library.json"
    bindings = libs[lid].setdefault("model_bindings", {})
    updates = a.get("model_bindings")
    require(isinstance(updates, dict) and 0 < len(updates) <= 128, "Expected model_bindings")
    changed = []
    for model, fields in updates.items():
        name(model)
        require(isinstance(fields, dict) and "symbol" in fields, "Supply a symbol source")
        old = bindings.get(model)
        if old is not None:
            require(all(k == "symbol" or old.get(k) == v for k, v in fields.items()),
                    "Existing electrical declarations cannot be changed here")
            row = dict(old, symbol=fields["symbol"])
        else:
            row = fields
            require(set(row) <= {"kind", "library", "section", "fingerprint", "port_count", "symbol"}
                    and row.get("kind") in ("pdk", "standard_cell")
                    and all(isinstance(row.get(k, ""), str) for k in ("section", "fingerprint")),
                    "Invalid PDK or standard cell declaration")
            name(row.get("library"))
        count = row.get("port_count")
        require(type(count) is int and count > 0, "Expected a positive port_count")
        validate_source(row["symbol"], count)
        if row != old:
            bindings[model] = row
            changed.append(model)
    if changed:
        content = json.dumps(libs[lid], ensure_ascii=False, indent=2) + "\n"
        require(len(content.encode()) <= MAX_FILE, "Library manifest too large")
        s.put(path, content)
    return dict(operation="register_model_symbols", models=changed, files=[path] if changed else [])


def definition(sym, row, var, modern):
    names = [t["name"] for t in sym["terms"]]
    order = row["symbol"].get("terminal_order", sym.get("termOrder"))
    if not names or len(names) != row["port_count"]:
        raise ValueError("OA pin count differs from electrical declaration")
    if not order or len(order) != len(names) or len(set(order)) != len(names) or set(order) != set(names):
        raise ValueError("Missing or inconsistent Spectre terminal order")
    text, pins = _build_symbol_definition(
        sym, var, terminal_binding={key: i for i, key in enumerate(order, 1)}, require_geometry=True)
    if len(pins) != len(order):
        raise ValueError("Missing terminal geometry")
    # The standard 0.4 routing package needs a geometric exit direction even
    # before any wires exist. Electrical input/output is unrelated to that.
    left, bottom, right, top = json.loads(text.split("box=", 1)[1].split(")", 1)[0])

    def pin(m):
        index = int(m[2])
        x, y = pins[index]
        side = min(((abs(x-left), "left"), (abs(right-x), "right"),
                    (abs(y-bottom), "down"), (abs(top-y), "up")), key=lambda pair: pair[0])[1]
        prefix = f"{var}_p{index} = " if modern else ""
        return f'    {prefix}{m[1]}, direction="{side}")'

    return re.sub(r"(?m)^    (\([^\n]+? @PIN\(terminal=(\d+))\)", pin, text)


def annotate(text, unit, bindings, fetch):
    match = _BLOCK.search(text)
    if _MARK in text or _END.strip() in text:
        require(match and text.count(_MARK) == text.count(_END.strip()) == 1
                and digest(match[2].encode()) == match[1], "Edited OA block; review it before syncing")
    raw = _BLOCK.sub("", text)
    modern = not re.search(r'@VERSION\s*\(\s*"0\.3"', raw)
    groups = {}
    for inst in unit.instances:
        if inst["model"] in bindings:
            groups.setdefault(inst["model"], []).append(inst)
    if not groups:
        require(not match, "Review obsolete symbol assignments after removing external devices")
        return text, {}, []
    # Any route or placement freezes layout. Unrelated symbol-only assignments
    # (e.g. native sources) can coexist with generated bindings before layout.
    layout = re.search(r'@WIRE\b|#\s*(?:"[^"]+"|[^\s;]+)\s+@(?:PLACE|ORIENT)\b', raw)
    assigned = set(re.findall(r'#\s*("[^"]+"|[^\s;]+)\s+@SET-SYMBOL\b', raw))
    overlap = any(i["name"] in assigned or _rnl_quote(i["name"]) in assigned
                  for items in groups.values() for i in items)
    require(not overlap, "Review existing symbol assignments first", "conflict", 409)
    if not match:
        require(not layout, "Sync before placement and routing", "conflict", 409)
    errors, targets = {}, {}
    for model, instances in groups.items():
        row = bindings[model]
        if not row.get("symbol"):
            errors[model] = "Missing symbol declaration"
            continue
        count = row.get("port_count")
        require(all(len(i["nodes"]) == count for i in instances), "Invalid port count: " + model)
        targets[model] = validate_source(row["symbol"], count)
    if errors:
        return text, errors, []
    symbols = {}
    keys = sorted(set(targets.values()))
    for i in range(0, len(keys), 64):
        symbols.update(fetch(keys[i:i + 64]))
    statements = []
    for model, key in sorted(targets.items()):
        sym = symbols.get(key)
        if not sym:
            errors[model] = "Symbol view unavailable"
            continue
        var = "%oa_" + digest(model)[:16]
        require(var not in raw, "Symbol variable collision")
        try:
            statements.append(definition(sym, bindings[model], var, modern))
        except (ValueError, TypeError, KeyError) as exc:
            errors[model] = str(exc)
            continue
        for inst in groups[model]:
            statements.append(f'  #{_rnl_quote(inst["name"])} @SET-SYMBOL {var}')
    if errors:
        return text, errors, []
    body = '// @RNL(author="spiceowl-oa") {\n'
    body += "".join("// " + line + "\n" for line in ";\n".join(statements).splitlines())
    body += "// }\n"
    block = _MARK + digest(body.encode()) + "\n" + body + _END
    if match and match[0] == block:
        return text, {}, sorted(groups)
    # Never silently replace user symbols, placements or routed endpoints.
    require(not layout, "Sync before placement and routing", "conflict", 409)
    require(not re.search(r"@VERSION\b", raw) or re.search(r'@VERSION\s*\(\s*"0\.[34]"', raw),
            "Expected RNL 0.3 or 0.4")
    if "@VERSION" not in raw:
        raw = '// Spectre\n// @RNL(type="header") { @VERSION("0.4") }\n' + raw
    end = re.search(r"(?im)^[ \t]*\.?ends\b", raw) if unit.name else re.search(r"(?im)^[ \t]*\.end\b", raw)
    at = end.start() if end else len(raw)
    before = raw[:at]
    result = before + ("" if before.endswith("\n") else "\n") + block + raw[at:]
    def electrical(t):
        return [l for l in t.splitlines() if not l.lstrip().startswith("//")]
    require(electrical(result) == electrical(text), "Electrical source changed")
    return result, {}, sorted(groups)


def execute(s, op, a):
    require(all(k in a for k in ("workspace_id", "branch", "base_commit", "workspace_revision")),
            "Supply fresh workspace baseline")
    if op == "register_model_symbols":
        return register(s, a)
    require(not a.get("recursive") and not a.get("file") and not a.get("instance_path"),
            "Select one Cell view entry only")
    design = resolve_design(s.view, a)
    meta = design["manifest"]
    require(a.get("design_sha256") == meta["design_sha256"], "Design changed", "conflict", 409)
    entry = meta["entry"]
    require(entry.lower().endswith(".scs"), "Select a Spectre .scs entry")
    text = design["sources"][entry].replace("\r\n", "\n")
    def fetch(keys):
        require(callable(getattr(s.w, "oa_request", None)), "OA Connector unavailable")
        return s.w.oa_request(op, a, keys)
    new, errors, models = annotate(text, scan(entry, text), meta["model_bindings"], fetch)
    changed = new != text
    if changed:
        result = save_design(s.view, dict(a, changes={entry: new}, hashes={entry: digest(s.files[entry])}))
        meta = result["manifest"]
    return dict(operation=op, entry=entry, files=[entry] if changed else [], models=models,
                status="blocked" if errors else "updated" if changed else "unchanged",
                errors=errors, design_sha256=meta["design_sha256"], electrical_content_changed=False)
