"""Resolve a bounded virtual circuit tree. No disk access or implicit library search."""
from __future__ import annotations

from dataclasses import dataclass, field
import threading
import hashlib
import json
import posixpath
import re

from spiceowl.domain.common import DomainError
from .experiments.source import PRIMITIVES
from .rnl_headers import SPECTRE_HEADER

DESIGN_LOCK = threading.RLock()
ROOT = "input.scs"
INCLUDE = re.compile(r"""^\s*(include|\.inc(?:lude)?|ahdl_include|`include|\.lib)\s+(?:"([^"]+)"|'([^']+)'|([^\s;]+))(.*)$""", re.I)
PACKAGE = re.compile(r'@USE-PACKAGE\s*\(([^)]*)\)', re.I)
PATH = re.compile(r'\bpath\s*=\s*"([^"]+)"')
SUB = re.compile(r"^\s*\.?subckt\s+(\S+)(.*)", re.I)
ENDS = re.compile(r"^\s*\.?ends(?:\s+(\S+))?\s*$", re.I)
INST = re.compile(r"^\s*([^\s()]+)\s*\(([^)]*)\)\s*([^\s()]+)")
MODULE = re.compile(r"\bmodule\s+([\w$]+)\s*\(([^)]*)\)", re.S)
MAX_DEPTH = 96

NATIVE = set(PRIMITIVES) | set("iprobe port switch diode bjt mos1 mos2 mos3 mos4 bsimbulk bsim3v3 bsim4 cccs ccvs transformer tline nport mutual_inductor pvcvs bsource idc vdc vexp vsin vpulse isine".split())
MODEL = re.compile(r"(?im)^\s*\.?model\s+([^\s(]+)")


class EmbeddedCellError(DomainError):
    """Historical multi-definition netlist, before Cell extraction."""


def fail(message):
    raise DomainError(message, "invalid_design")


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def design_sha(text, support):
    """Wire format also implemented by the static viewer. The entry has a fixed key."""
    if not support:
        return sha(text)
    if not isinstance(support, dict) or not all(isinstance(p, str) and isinstance(t, str) for p, t in support.items()):
        fail("Expected a mapping of UTF-8 text support files")
    if any(p.casefold() == ROOT for p in support):
        fail(f"Reserved entry path {ROOT} in support files")
    files = {ROOT: text, **support}
    rows = [[p, sha(files[p])] for p in sorted(files)]
    return sha(json.dumps(rows, ensure_ascii=False, separators=(",", ":")))


def checked_path(path):
    if (not isinstance(path, str) or not path or path.startswith("/") or
            any(p.casefold() in ("", ".", "..", ".git") or p.endswith((" ", ".")) for p in path.split("/")) or
            re.search(r'[:\\\x00-\x1f]', path)):
        fail(f"Invalid workspace path {path!r}")
    return path


def relative(owner, target):
    if target.startswith("/") or re.match(r"^[A-Za-z]:", target):
        fail(f"{owner}: expected a relative circuit reference, got {target}")
    return checked_path(posixpath.normpath(posixpath.join(posixpath.dirname(owner), target)))


def statements(text):
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        start = i
        line = lines[i].strip()
        i += 1
        if not line or line.startswith(("//", "*")):
            continue
        while i < len(lines) and (line.endswith("\\") or lines[i].lstrip().startswith("+")):
            if line.endswith("\\"):
                line = line[:-1] + " " + lines[i].strip()
            else:
                line += " " + lines[i].lstrip()[1:].strip()
            i += 1
        yield start, i, line.split("//", 1)[0].rstrip()


@dataclass
class Unit:
    path: str
    name: str = ""
    ports: list = field(default_factory=list)
    instances: list = field(default_factory=list)
    references: list = field(default_factory=list)
    pure: bool = True

    def summary(self):
        return {"file": self.path, "cell": self.name, "ports": self.ports,
                "instances": self.instances, "references": self.references}


def validate_symbol(path, records, ports):
    """Named pins map by name. Numeric terminals index the ordered electrical interface."""
    selected = re.search(r'#\s+@SET-SYMBOL\s+(%[\w.-]+)', records)
    if not selected:
        return
    symbol = re.search(re.escape(selected[1]) + r'\s*=\s*@DEFINE-SYMBOL\b', records)
    if not symbol:
        return  # May be supplied by a package.
    body = re.split(r'(?m)^\s*}\s*;?', records[symbol.end():], maxsplit=1)[0]
    pins = []
    for pin in re.finditer(r'@PIN\s*\([^)]*\bterminal\s*=\s*(\[[^\]]*\]|"[^"]+"|\d+)', body):
        try:
            terminal = json.loads(pin[1])
        except ValueError:
            fail(f"{path}: invalid symbol terminal {pin[1]}")
        for value in terminal if isinstance(terminal, list) else [terminal]:
            if isinstance(value, str):
                pins.append(value)
            elif type(value) is int and 1 <= value <= len(ports):
                pins.append(ports[value - 1])
            else:
                fail(f"{path}: invalid symbol terminal {value}")
    if pins and sorted(pins) != sorted(ports):
        fail(f"{path}: {selected[1]} terminals do not match the public ports of the Cell")


def scan(path, text):
    unit = Unit(path)
    is_va = path.lower().endswith((".va", ".vams", ".v", ".sv"))
    if is_va:
        module = MODULE.search(text)
        if module:
            unit.name = module[1]
            unit.ports = [s.split()[-1] for s in module[2].split(",") if s.strip()]
    if not is_va:
        records = "\n".join(re.sub(r'^\s*(?://|\*)\s?', '', s) for s in text.splitlines()
                            if path.endswith(".rnl") or s.lstrip().startswith(("//", "*")))
        for pkg in PACKAGE.finditer(records):
            target = PATH.search(pkg[1])
            if target:
                unit.references.append({"kind": "package", "target": target[1]})
    inside = False
    conditional = 0
    for start, end, line in statements(text):
        where = f"{path}:{start + 1}"
        if re.match(r"^\.?(?:if|section|library)\b", line, re.I):
            conditional += 1
        if re.match(r"^\.?(?:endif|endsection|endlibrary)\b|^}", line, re.I):
            conditional = max(0, conditional - 1)
        inc = INCLUDE.match(line)
        if inc:
            kind = inc[1].lower()
            ref = next(x for x in inc.groups()[1:4] if x is not None)
            unit.references.append({"kind": kind, "target": ref, "line": start + 1,
                                    "end": end, "scoped": bool(inside or conditional or inc[5].strip())})
            if inside or conditional or inc[5].strip() or kind not in ("include", ".include", ".inc"):
                unit.pure = False
            continue
        if is_va or path.endswith(".rnl"):
            continue
        sub = SUB.match(line)
        if sub:
            if unit.name or unit.instances:
                raise EmbeddedCellError(f"{where}: embedded Cell {sub[1]}; provide one definition per file", "invalid_design")
            unit.name = sub[1]
            for port in sub[2].strip().strip("()").split():
                if "=" in port or port.lower() in ("parameters", "params:"):
                    break
                unit.ports.append(port)
            inside = True
            continue
        ends = ENDS.match(line)
        if ends:
            if not inside or (ends[1] and ends[1].lower() != unit.name.lower()):
                fail(f"{where}: mismatched ends")
            inside = False
            continue
        if not inside and not line.lower().startswith(("simulator lang=", ".title ")):
            unit.pure = False
        match = INST.match(line)
        if not match and re.match(r'^\S+\s*\(',line) and line.count('(')!=line.count(')'):
            fail(f'{where}: incomplete instance or expression')
        if match:
            name, nets, model = match.groups()
            nodes = nets.split()
        elif re.match(r"^x\S+\s+", line, re.I):
            args = re.split(r"\s+(?:params:|\S+=)", line, maxsplit=1, flags=re.I)[0].split()
            if len(args) < 3:
                continue
            name, *nodes, model = args
        else:
            continue
        if unit.name and not inside:
            raise EmbeddedCellError(f"{where}: embedded {unit.name} and top-level instances must be separate files", "invalid_design")
        unit.instances.append({"name": name, "model": model, "nodes": nodes, "line": start + 1})
    if inside:
        fail(f"{path}: unterminated subckt {unit.name}")
    if unit.name and not is_va:
        validate_symbol(path, records, unit.ports)
    return unit


class Design:
    """One canonical definition per path, no expansion of instance trees."""
    def __init__(self, text, support=None, *, entry=ROOT, aliases=None, loader=None, strict=True,
                 external=(), allow_remote=False):
        self.entry = checked_path(entry)
        if not isinstance(text, str) or "\0" in text:
            fail(f"{entry}: expected UTF-8 text")
        self.sources = {entry: text}
        self.units = {}
        self.projected = {}
        self.definitions = {}
        self.external = []
        self.issues = []
        self.aliases = {}
        self._loader = loader
        self._aliases = aliases or {}
        self._case = {entry.casefold(): entry}
        self._stack = []
        self._remote = allow_remote
        if support is not None and not isinstance(support, dict):
            fail("Expected a mapping of support files")
        for path, data in (support or {}).items():
            self.add(path, data)
        self._visit(entry)
        ext = dict(external) if isinstance(external,dict) else dict.fromkeys(external,{})
        self.models = {}
        local = {name for p in self.units for name in MODEL.findall(self.sources[p])}
        for path, unit in self.units.items():
            names = set()
            for item in unit.instances:
                target = self.definitions.get(item["model"].casefold())
                at = f"{path}:{item['line']} {item['name']}"
                if item["name"] in names:
                    self.issues.append(f"{at}: duplicate instance name")
                names.add(item["name"])
                if target:
                    if item["model"] in ext:
                        self.issues.append(f"{at}: ambiguous external and local definition {item['model']}")
                    item["file"] = target
                    dst = self.units[target]
                    if len(item["nodes"]) != len(dst.ports):
                        self.issues.append(f"{at}: {dst.name} expects ports {dst.ports}, got {item['nodes']}")
                elif item["model"] in ext:
                    model = item["model"]
                    decl = ext[model]
                    self.models[model] = decl
                    if not isinstance(decl,dict) or decl.get("ambiguous"):
                        self.issues.append(f"{at}: ambiguous external model {model}")
                    elif decl.get("port_count") and len(item["nodes"]) != decl['port_count']:
                        self.issues.append(f"{at}: external port mismatch {model}")
                elif item["model"].lower() not in NATIVE and item["model"] not in local:
                    self.issues.append(f"{at}: unresolved Cell {item['model']}")
        self._check_recursion()
        if strict and self.issues:
            fail("; ".join(self.issues[:8]))
        self.digest = design_sha(text, self.support())

    def add(self, path, value):
        key = checked_path(path).casefold()
        if key in self._case:
            fail(f"Duplicate file {path} / {self._case[key]}")
        if not isinstance(value, str) or "\0" in value:
            fail(f"{path}: expected UTF-8 text")
        self._case[key] = path
        self.sources[path] = value

    def _check_recursion(self):
        seen, active = set(), []
        def walk(path):
            if path in active or len(active) >= MAX_DEPTH:
                fail("Recursive Cell: " + " -> ".join(active + [path]))
            if path in seen:
                return
            active.append(path)
            for inst in self.units[path].instances:
                if inst.get("file"):
                    walk(inst["file"])
            active.pop()
            seen.add(path)
        for path in self.units:
            walk(path)

    def _visit(self, path):
        if path in self._stack or len(self._stack) >= MAX_DEPTH:
            fail("Include cycle or depth exceeded: " + " -> ".join(self._stack + [path]))
        if path in self.units:
            return
        self._stack.append(path)
        text = self.sources[path]
        if re.search(r"(?im)^\s*(?://|\*)\s*(?:VIEWER-ONLY\b|External remote PDK include placeholder)", text):
            self.issues.append(f"{path}: viewer-only placeholder, provide the electrical implementation")
        unit = scan(path, text)
        self.units[path] = unit
        if unit.name:
            key = unit.name.casefold()
            if key in self.definitions:
                fail(f"Conflicting {unit.name} definitions in {path} and {self.definitions[key]}")
            self.definitions[key] = path
        lines = text.splitlines(keepends=True)
        for ref in unit.references:
            raw, kind = ref["target"], ref["kind"]
            at = f"{path}:{ref.get('line', 1)}"
            if raw in ("constants.vams", "disciplines.vams") or (
                    kind != "package" and (raw.startswith(("/", "$", "~")) or re.match(r"^[a-zA-Z]:", raw))):
                self.external.append(raw)
                unit.pure = False
                continue
            logical = relative(path, raw)
            target = logical
            while target in self._aliases:
                if target in self.sources or target in self.aliases and target == self._aliases[target]:
                    fail(f"{at}: ambiguous alias {target}")
                target = checked_path(self._aliases[target])
                if target in self._aliases:
                    fail(f"{at}: chained or circular alias {logical}")
                self.aliases[logical] = target
            if target.casefold() in self._case and self._case[target.casefold()] != target:
                fail(f"{at}: path case does not match {self._case[target.casefold()]}")
            if target not in self.sources and self._loader:
                data = self._loader(target)
                if data is not None:
                    self.add(target, data)
            if target not in self.sources:
                if self._remote and kind != "package" and (ref.get("scoped") or kind == ".lib"):
                    self.external.append(raw)
                else:
                    self.issues.append(f"{at}: missing {kind} {target}")
                unit.pure = False
                continue
            ref["file"] = target
            duplicate = target in self.units
            self._visit(target)
            child = self.units[target]
            if kind == "package":
                continue
            if child.name and ref.get("scoped") and not target.lower().endswith((".va", ".vams")):
                fail(f"{at}: cannot safely bind scoped Cell {target}")
            if not child.pure:
                unit.pure = False
            if duplicate and child.name:
                if not child.pure or ref.get("scoped"):
                    fail(f"{at}: repeated non-pure definition {target}")
                for i in range(ref["line"] - 1, ref["end"]):
                    lines[i] = ("*" if kind.startswith(".") else "//") + lines[i]
            elif logical != target:
                i = ref["line"] - 1
                lines[i] = lines[i].replace(raw, posixpath.relpath(target, posixpath.dirname(path) or "."), 1)
        self.projected[path] = "".join(lines)
        self._stack.pop()

    def rebase_spice_includes(self):
        """Stage nested SPICE includes relative to the execution directory."""
        for owner, unit in self.units.items():
            if "/" not in owner:
                continue
            lines = self.projected[owner].splitlines(keepends=True)
            for ref in unit.references:
                if ref["kind"] not in (".inc", ".include", ".lib") or not ref.get("file"):
                    continue
                i = ref["line"] - 1
                if not lines[i].lstrip().startswith("*"):
                    lines[i] = lines[i].replace(ref["target"], ref["file"], 1)
            self.projected[owner] = "".join(lines)

    def support(self, projected=False):
        return {p: self.projected.get(p, s) if projected else s
                for p, s in self.sources.items() if p != self.entry}

    def target(self, *, file=None, cell=None, instance_path=None):
        if sum(x is not None for x in (file, cell, instance_path)) > 1:
            fail("Specify only one of file, cell, instance_path")
        path = self.entry
        if instance_path is not None:
            names = instance_path.split(".") if isinstance(instance_path, str) else instance_path
            if not isinstance(names, list) or len(names) > MAX_DEPTH:
                fail("Invalid instance path")
            for name in names:
                matches = [i for i in self.units[path].instances if i["name"] == name and i.get("file")]
                if len(matches) != 1:
                    fail(f"Unresolved instance {name} in {path}")
                path = matches[0]["file"]
        elif cell is not None:
            path = self.definitions.get(str(cell).casefold())
        elif file is not None:
            checked_path(file)
            path = self.aliases.get(file, file)
        if path not in self.sources:
            fail("Unknown file or Cell. Read view=manifest for exact file names.")
        return path

    def check_interfaces(self, updated, changed):
        """A reordered port list can silently rewire every instance even with equal arity."""
        for owner, unit in self.units.items():
            if owner in changed:
                continue
            for item in unit.instances:
                path = item.get("file")
                if path in changed and path in updated.units:
                    before, after = self.units[path], updated.units[path]
                    if (before.name, before.ports) != (after.name, after.ports):
                        fail(f"{path}: interface changed; update {owner}:{item['line']} {item['name']} together")

    def manifest(self):
        parents = {p: [] for p in self.sources}
        for owner, unit in self.units.items():
            for ref in unit.references:
                if "file" in ref:
                    parents[ref["file"]].append(owner)
        return {"schema": "rnl.design.v1", "entry": self.entry, "design_sha256": self.digest,
                "aliases": self.aliases, "issues": self.issues, "model_bindings": self.models, "external": sorted(set(self.external)),
                "files": {p: {"sha256": sha(t), "parents": sorted(set(parents[p])), "cell": self.units[p].name if p in self.units else "",
                               "dependencies": [r["file"] for r in self.units[p].references if "file" in r]
                               if p in self.units else []} for p, t in sorted(self.sources.items())}}


def split_export(text, support):
    """Split a fresh SI export after OA alignment. Preserve the original subckt bodies."""
    lines = text.splitlines(keepends=True)
    blocks = {}
    current = None
    for start, end, line in statements(text):
        sub = SUB.match(line)
        if sub:
            if current or sub[1] in blocks or not re.fullmatch(r'[\w.-]+', sub[1]):
                fail(f"Cannot bind exported declaration at line {start + 1}")
            current = (sub[1], start)
        elif current and ENDS.match(line):
            name, first = current
            blocks[name] = ''.join(lines[first:end])
            lines[first:end] = [''] * (end - first)
            current = None
    if current:
        fail(f"Missing ends for {current[0]}")
    if not blocks:
        return text, support
    top = ''.join(lines)
    result = dict(support)
    external_defs = {}
    for sup_path, sup_text in support.items():
        if not isinstance(sup_text, str):
            continue
        if not sup_path.lower().endswith(('.scs', '.sp', '.spi', '.cir', '.spice', '.va', '.vams', '.v', '.sv')):
            continue
        try:
            sup_unit = scan(sup_path, sup_text)
        except DomainError:
            continue
        if sup_unit.name and sup_unit.name not in blocks:
            external_defs.setdefault(sup_unit.name.casefold(), checked_path(sup_path))

    def add_edges(body, prefix):
        unit = scan('export.scs', body)
        base_dir = '' if prefix else 'cells'
        seen_inc = {
            posixpath.normpath(posixpath.join(base_dir, r['target']))
            for r in unit.references if r.get('target')
        }
        edges = []
        added_names = set()
        for inst in unit.instances:
            model = inst["model"]
            if model in blocks:
                if model in added_names:
                    continue
                added_names.add(model)
                edges.append(f'include "{prefix}{model}.scs"\n')
            else:
                ext_path = external_defs.get(model.casefold())
                if ext_path and ext_path not in seen_inc:
                    seen_inc.add(ext_path)
                    rel = posixpath.relpath(ext_path, base_dir) if base_dir else ext_path
                    directive = 'ahdl_include' if ext_path.lower().endswith(('.va', '.vams', '.v', '.sv')) else 'include'
                    edges.append(f'{directive} "{rel}"\n')
        return ''.join(edges)
    if not scan("export.scs", top).instances:
        children = {i["model"] for body in blocks.values() for i in scan("export.scs", body).instances}
        roots = set(blocks) - children
        if len(roots) != 1:
            fail("Export has no unique root Cell")
        root = blocks.pop(roots.pop())
        top = top.rstrip() + "\n" + add_edges(root, "cells/") + root
    for name, body in blocks.items():
        key = checked_path(f'cells/{name}.scs')
        data = (f'// {name}\n{SPECTRE_HEADER}\n'
                'simulator lang=spectre\n' + add_edges(body, '') + body)
        if key in result and result[key] != data:
            fail(f"Conflicting imported source {key}")
        result[key] = data
    # Insert after the language header and before the first top instance, preserving model setup.
    first = next((i for i, _, line in statements(top) if INST.match(line)), None)
    rows = top.splitlines(keepends=True)
    idx = first if first is not None else len(rows)
    if first is not None and not scan("export.scs", top).name:
        rows.insert(idx, add_edges(top, 'cells/'))
    top = ''.join(rows)
    graph = Design(top, result, strict=False)
    unused = [name for name in blocks if f'cells/{name}.scs' not in graph.units]
    if unused:
        fail(f"Unbound exported subcircuits: {unused[:8]}")
    return top, result
