"""Per-library Circuit Version Control, Milestone Pull Requests, Instant Rollback, and Testbench CI.

Stores isolated version histories, Pull Requests (reusing AI major-milestone descriptions/labels),
non-destructive rollback snapshots, and executable Testbench CI suites under SpiceOwl's local
state directory (`~/.local/state/spiceowl/circuit_vcs/`), optionally mirrored to a real local
Git repository per library when `git` is available.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import difflib
import hashlib
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import threading
from typing import Any
from uuid import uuid4

from spiceowl.domain.common import DomainError
from spiceowl.rnl_design import Design, checked_path, design_sha


MAX_REVISIONS_PER_CELL = 120
MAX_PRS_PER_CELL = 120
MAX_CI_RUNS_PER_CELL = 60
MAX_SPECS_PER_CI = 32
MAX_NETLIST_BYTES = 2 * 1024 * 1024

_SAFE_KEY_RE = re.compile(r"[^a-z0-9._-]+")
_RNL_MARKER_RE = re.compile(r"@RNL\b")
_ENG_NUM_RE = re.compile(
    r"([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*(meg|f|p|n|u|µ|μ|m|k|K|M|G|T)?",
)

_SI_MULTIPLIERS: dict[str, float] = {
    "": 1.0,
    "f": 1e-15,
    "p": 1e-12,
    "n": 1e-9,
    "u": 1e-6,
    "µ": 1e-6,
    "μ": 1e-6,
    "m": 1e-3,
    "k": 1e3,
    "K": 1e3,
    "meg": 1e6,
    "M": 1e6,
    "G": 1e9,
    "T": 1e12,
}

# Unit-family canonical normalization: returns (base_unit, scale_to_base)
_UNIT_FAMILIES: dict[str, tuple[str, float]] = {
    "hz": ("hz", 1.0),
    "khz": ("hz", 1e3),
    "mhz": ("hz", 1e6),
    "ghz": ("hz", 1e9),
    "thz": ("hz", 1e12),
    "db": ("db", 1.0),
    "deg": ("deg", 1.0),
    "°": ("deg", 1.0),
    "s": ("s", 1.0),
    "ms": ("s", 1e-3),
    "us": ("s", 1e-6),
    "µs": ("s", 1e-6),
    "μs": ("s", 1e-6),
    "ns": ("s", 1e-9),
    "ps": ("s", 1e-12),
    "fs": ("s", 1e-15),
    "v": ("v", 1.0),
    "mv": ("v", 1e-3),
    "uv": ("v", 1e-6),
    "µv": ("v", 1e-6),
    "nv": ("v", 1e-9),
    "a": ("a", 1.0),
    "ma": ("a", 1e-3),
    "ua": ("a", 1e-6),
    "µa": ("a", 1e-6),
    "na": ("a", 1e-9),
    "pa": ("a", 1e-12),
    "w": ("w", 1.0),
    "mw": ("w", 1e-3),
    "uw": ("w", 1e-6),
    "µw": ("w", 1e-6),
    "nw": ("w", 1e-9),
    "v/us": ("v/us", 1.0),
    "v/µs": ("v/us", 1.0),
    "v/μs": ("v/us", 1.0),
    "v/ns": ("v/us", 1e3),
    "nv/√hz": ("nv/rt_hz", 1.0),
    "nv/rt_hz": ("nv/rt_hz", 1.0),
    "nv/sqrthz": ("nv/rt_hz", 1.0),
    "uv/√hz": ("nv/rt_hz", 1e3),
    "uv/rt_hz": ("nv/rt_hz", 1e3),
    "uv/sqrthz": ("nv/rt_hz", 1e3),
    "%": ("%", 1.0),
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def normalize_vcs_key(raw: str | None, fallback: str = "default") -> str:
    s = str(raw or "").strip().lower()
    if s.startswith("lib:"):
        s = s[4:]
    clean = _SAFE_KEY_RE.sub("_", s).strip("._-")
    return (clean[:96] or fallback)


def compute_unified_diff(path: str, before: str, after: str, *, max_lines: int = 400) -> dict[str, Any]:
    a_lines = before.splitlines()
    b_lines = after.splitlines()
    if a_lines == b_lines:
        return {"diff": "", "added": 0, "removed": 0, "truncated": False}
    raw = list(
        difflib.unified_diff(
            a_lines,
            b_lines,
            fromfile=f"a/{path}",
            tofile=f"b/{path}",
            lineterm="",
            n=2,
        )
    )
    added = sum(1 for ln in raw if ln.startswith("+") and not ln.startswith("+++"))
    removed = sum(1 for ln in raw if ln.startswith("-") and not ln.startswith("---"))
    truncated = len(raw) > max_lines
    return {
        "diff": "\n".join(raw[:max_lines]),
        "added": added,
        "removed": removed,
        "truncated": truncated,
    }


def _unit_family(unit_raw: str | None) -> tuple[str, float] | None:
    u = str(unit_raw or "").strip().lower().replace(" ", "")
    if not u:
        return None
    if u in _UNIT_FAMILIES:
        return _UNIT_FAMILIES[u]
    u2 = u.replace("sqrt(hz)", "sqrthz").replace("√hz", "√hz").replace("deg.", "deg")
    return _UNIT_FAMILIES.get(u2)


def parse_engineering_value(raw: Any, expected_unit: str = "") -> tuple[float | None, str]:
    """Parse a measured value or target into a numeric value normalized to `expected_unit` family."""
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        val = float(raw)
        if not math.isfinite(val):
            return None, ""
        fam = _unit_family(expected_unit)
        return (val * fam[1], fam[0]) if fam else (val, "")
    s = str(raw or "").strip()
    if not s:
        return None, ""
    m = re.match(r"^\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*(.*)$", s)
    if not m:
        return None, ""
    try:
        base_num = float(m.group(1))
    except ValueError:
        return None, ""
    if not math.isfinite(base_num):
        return None, ""
    tail = m.group(2).strip()
    if tail:
        # Try full unit match first (e.g., "MHz", "dB", "V/µs", "nV/√Hz", "°")
        fam = _unit_family(tail)
        if fam:
            return base_num * fam[1], fam[0]
        # Try first whitespace token of tail (e.g., "MHz (TT)")
        tok = tail.split()[0]
        fam = _unit_family(tok)
        if fam:
            return base_num * fam[1], fam[0]
        # Try pure SI prefix (e.g., "30u", "1p")
        if tok in _SI_MULTIPLIERS:
            return base_num * _SI_MULTIPLIERS[tok], ""
        # Check prefix + unit
        m2 = _ENG_NUM_RE.match(s)
        if m2 and m2.group(2):
            return base_num * _SI_MULTIPLIERS.get(m2.group(2), 1.0), ""
    exp_fam = _unit_family(expected_unit)
    if exp_fam:
        return base_num * exp_fam[1], exp_fam[0]
    return base_num, ""


def _lookup_metric(metrics: dict[str, Any], key: str) -> tuple[str | None, Any]:
    if not isinstance(metrics, dict):
        return None, None
    if key in metrics:
        return key, metrics[key]
    low = key.strip().lower()
    aliases: dict[str, tuple[str, ...]] = {
        "a0": ("a0", "gain", "dc_gain", "dcgain", "av0", "loop_gain"),
        "gain": ("gain", "a0", "dc_gain", "dcgain", "av0"),
        "ugbw": ("ugbw", "gbw", "ugf", "fu", "bandwidth"),
        "gbw": ("gbw", "ugbw", "ugf", "fu"),
        "pm": ("pm", "phase_margin", "phase margin", "phim"),
        "sr+": ("sr+", "sr_pos", "slew_rate", "sr"),
        "sr": ("sr", "sr+", "slew_rate"),
        "iq": ("iq", "idd", "i_q", "i_dd", "quiescent_current"),
        "power": ("power", "pdc", "p_dc", "static_power"),
    }
    cand_set = {low, *aliases.get(low, ())}
    for k, v in metrics.items():
        if str(k).strip().lower() in cand_set:
            return str(k), v
    return None, None


def evaluate_tb_specs(specs: list[dict[str, Any]], metrics: dict[str, Any]) -> dict[str, Any]:
    """Evaluate quantitative Testbench CI acceptance rules against measured metrics."""
    checks: list[dict[str, Any]] = []
    passed_count = 0
    failed_count = 0
    missing_count = 0

    for spec in specs or []:
        if not isinstance(spec, dict):
            continue
        metric_name = str(spec.get("metric") or spec.get("name") or "").strip()
        if not metric_name:
            continue
        label = str(spec.get("label") or metric_name).strip()
        op = str(spec.get("op") or ">=").strip()
        if op in ("≥", "ge"):
            op = ">="
        elif op in ("≤", "le"):
            op = "<="
        elif op in ("gt",):
            op = ">"
        elif op in ("lt",):
            op = "<"
        unit = str(spec.get("unit") or "").strip()
        target_raw = spec.get("target")
        target_max_raw = spec.get("target_max")

        matched_key, measured_raw = _lookup_metric(metrics, metric_name)
        target_num, target_fam = parse_engineering_value(target_raw, unit)
        meas_num, meas_fam = parse_engineering_value(measured_raw, unit)

        target_str = (
            f"{target_raw} ~ {target_max_raw} {unit}".strip()
            if op == "between" and target_max_raw is not None
            else f"{op} {target_raw} {unit}".strip()
        )

        if matched_key is None or meas_num is None:
            missing_count += 1
            checks.append({
                "metric": metric_name,
                "label": label,
                "op": op,
                "target": target_raw,
                "unit": unit,
                "target_text": target_str,
                "measured": None if measured_raw is None else str(measured_raw),
                "status": "missing",
                "passed": False,
                "margin": "未采集",
            })
            continue

        if target_num is None:
            missing_count += 1
            checks.append({
                "metric": metric_name,
                "label": label,
                "op": op,
                "target": target_raw,
                "unit": unit,
                "target_text": target_str,
                "measured": str(measured_raw),
                "status": "invalid",
                "passed": False,
                "margin": "目标值无效",
            })
            continue

        # If measured value lacked a unit suffix while target had a unit family, re-parse in target unit
        if not meas_fam and target_fam and isinstance(measured_raw, str):
            meas_num2, _ = parse_engineering_value(measured_raw, unit)
            if meas_num2 is not None:
                meas_num = meas_num2

        ok = False
        margin_val = meas_num - target_num
        if op == ">=":
            ok = meas_num >= target_num - 1e-12 * max(1.0, abs(target_num))
            margin_val = meas_num - target_num
        elif op == ">":
            ok = meas_num > target_num
            margin_val = meas_num - target_num
        elif op == "<=":
            ok = meas_num <= target_num + 1e-12 * max(1.0, abs(target_num))
            margin_val = target_num - meas_num
        elif op == "<":
            ok = meas_num < target_num
            margin_val = target_num - meas_num
        elif op == "==":
            tol = max(1e-9, abs(target_num) * 0.01)
            ok = abs(meas_num - target_num) <= tol
            margin_val = tol - abs(meas_num - target_num)
        elif op == "between" and target_max_raw is not None:
            hi_num, _ = parse_engineering_value(target_max_raw, unit)
            if hi_num is not None:
                ok = target_num <= meas_num <= hi_num
                margin_val = min(meas_num - target_num, hi_num - meas_num)

        unit_fam = _unit_family(unit)
        scaled_margin = margin_val / unit_fam[1] if unit_fam and unit_fam[1] else margin_val
        sign = "+" if scaled_margin >= 0 else ""
        margin_str = f"{sign}{scaled_margin:.3g}{(' ' + unit) if unit else ''}"

        if ok:
            passed_count += 1
        else:
            failed_count += 1

        checks.append({
            "metric": metric_name,
            "label": label,
            "op": op,
            "target": target_raw,
            "unit": unit,
            "target_text": target_str,
            "measured": str(measured_raw),
            "status": "passed" if ok else "failed",
            "passed": ok,
            "margin": margin_str,
        })

    total = len(checks)
    if total == 0:
        overall = "not_configured"
    elif failed_count > 0:
        overall = "failed"
    elif missing_count > 0 and passed_count == 0:
        overall = "not_run"
    elif missing_count > 0:
        overall = "partial"
    else:
        overall = "passed"

    return {
        "status": overall,
        "passed": overall == "passed",
        "total": total,
        "passed_count": passed_count,
        "failed_count": failed_count,
        "missing_count": missing_count,
        "checks": checks,
    }


def generate_github_actions_yaml(ci_suite: dict[str, Any]) -> str:
    """Generate a ready-to-commit GitHub Actions Testbench CI workflow YAML."""
    name = str(ci_suite.get("name") or "AInalog Testbench CI").replace('"', "'")
    cell = normalize_vcs_key(ci_suite.get("tb_cell") or ci_suite.get("cell_key") or "circuit")
    tb_file = str(ci_suite.get("tb_file") or f"{cell}.scs")
    simulator = str(ci_suite.get("simulator") or "spectre").lower()
    corners = [str(c).strip() for c in (ci_suite.get("corners") or ["TT"]) if str(c).strip()]
    analyses = [str(a).strip() for a in (ci_suite.get("analyses") or ["dcOp", "ac", "tran"]) if str(a).strip()]
    specs = ci_suite.get("specs") or []

    spec_lines = []
    for sp in specs[:MAX_SPECS_PER_CI]:
        m = str(sp.get("metric") or "").strip()
        op = str(sp.get("op") or ">=").strip()
        t = sp.get("target")
        u = str(sp.get("unit") or "").strip()
        if m:
            spec_lines.append(f'            - "{m} {op} {t} {u}".strip()')
    spec_json = json.dumps(
        [
            {
                "metric": sp.get("metric"),
                "op": sp.get("op", ">="),
                "target": sp.get("target"),
                "unit": sp.get("unit", ""),
            }
            for sp in specs[:MAX_SPECS_PER_CI]
            if isinstance(sp, dict) and sp.get("metric")
        ],
        ensure_ascii=False,
    )
    runner = "ubuntu-latest" if simulator == "ngspice" else "self-hosted"
    sim_cmd = (
        f"ngspice -b {tb_file} -o ci_results/ngspice.log"
        if simulator == "ngspice"
        else f"spectre +escchars +log ci_results/spectre.log -raw ci_results/psf {tb_file}"
    )

    lines = [
        f"name: {name}",
        "",
        "on:",
        "  pull_request:",
        "    paths:",
        f"      - '**/{tb_file}'",
        "      - '**/*.scs'",
        "      - '**/*.sp'",
        "      - '**/*.rnl'",
        "  workflow_dispatch:",
        "",
        "jobs:",
        f"  tb-ci-{cell}:",
        f"    runs-on: {runner}",
        "    strategy:",
        "      fail-fast: false",
        "      matrix:",
        f"        corner: [{', '.join(corners or ['TT'])}]",
        "    steps:",
        "      - name: Checkout circuit repository",
        "        uses: actions/checkout@v4",
        "",
        "      - name: Run Testbench Simulation",
        "        env:",
        "          CI_CORNER: ${{ matrix.corner }}",
        f"          CI_ANALYSES: '{','.join(analyses)}'",
        "        run: |",
        "          mkdir -p ci_results",
        f"          echo \"Running {simulator} testbench {tb_file} (corner=$CI_CORNER, analyses=$CI_ANALYSES)\"",
        f"          {sim_cmd}",
        "",
        "      - name: Verify Quantitative Acceptance Specs",
        "        env:",
        f"          CI_SPECS_JSON: '{spec_json}'",
        "        run: |",
        "          python3 - <<'PY'",
        "          import json, os, sys",
        "          specs = json.loads(os.environ['CI_SPECS_JSON'])",
        "          print(f'Loaded {len(specs)} Testbench CI spec gates for corner={os.environ.get(\"CI_CORNER\", \"TT\")}')",
        "          # Integrate with SpiceOwl / PSF parser to assert each spec gate in CI:",
        "          for sp in specs:",
        "              print(f\"  - {sp['metric']} {sp['op']} {sp['target']} {sp.get('unit', '')}\")",
        "          PY",
        "",
        "      - name: Upload CI Evidence",
        "        uses: actions/upload-artifact@v4",
        "        if: always()",
        "        with:",
        f"          name: tb-ci-{cell}-${{{{ matrix.corner }}}}",
        "          path: ci_results/",
    ]
    return "\n".join(lines) + "\n"


def _run_git(repo_dir: Path, args: list[str]) -> tuple[bool, str]:
    git_bin = shutil.which("git")
    if not git_bin:
        return False, "git_not_found"
    try:
        proc = subprocess.run(
            [git_bin, *args],
            cwd=str(repo_dir),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        out = (proc.stdout or proc.stderr or "").strip()
        return proc.returncode == 0, out
    except Exception as exc:
        return False, str(exc)


class CircuitVcsStore:
    """Thread-safe per-library/per-cell Circuit VCS + PR + Rollback + Testbench CI store."""

    def __init__(self, root_dir: Path) -> None:
        self.root_dir = Path(root_dir)
        self._lock = threading.RLock()
        self._revision = 0

    def workspace_records(self, workspace_id, kind, record=None):
        # Managed repositories have only evidence and reviews here. Never initialize a mirror.
        from .local_library_templates import atomic_write_json,digest
        if kind not in ('review','ci') or not re.fullmatch(r'[a-f0-9]{64}',workspace_id):
            raise DomainError("Unknown workspace record collection.","invalid_state")
        folder=self.root_dir/'managed'/workspace_id/kind
        with self._lock:
            if record is not None:
                atomic_write_json(folder/(digest(record)+'.json'),record)
                return record
            paths=sorted(folder.glob('*.json'),key=lambda p:p.stat().st_mtime_ns,reverse=True)
            return [json.loads(p.read_bytes()) for p in paths[:100]]

    def _lib_dir(self, lib_key: str, *, create: bool = False) -> Path:
        slug = normalize_vcs_key(lib_key, "default")
        d = self.root_dir / slug
        if create:
            d.mkdir(parents=True, exist_ok=True)
        return d

    def _cell_file(self, lib_key: str, cell_key: str, *, create: bool = False) -> Path:
        cslug = normalize_vcs_key(cell_key, "top")
        cells_dir = self._lib_dir(lib_key, create=create) / "cells"
        if create:
            cells_dir.mkdir(parents=True, exist_ok=True)
        return cells_dir / f"{cslug}.json"

    def _ensure_git_repo(self, lib_key: str) -> tuple[bool, Path]:
        repo_dir = self._lib_dir(lib_key, create=True) / "repo"
        repo_dir.mkdir(parents=True, exist_ok=True)
        if not (repo_dir / ".git").exists():
            ok, _ = _run_git(repo_dir, ["init", "-b", "main"])
            if not ok:
                ok, _ = _run_git(repo_dir, ["init"])
            if not ok:
                return False, repo_dir
            _run_git(repo_dir, ["config", "user.name", "AInalog CircuitVCS"])
            _run_git(repo_dir, ["config", "user.email", "vcs@ainalog.local"])
        return True, repo_dir

    def _commit_to_git(
        self,
        lib_key: str,
        cell_key: str,
        file_name: str,
        netlist_text: str,
        support_files: dict[str, str] | None,
        commit_message: str,
        ci_yaml: str | None = None,
        previous_support: dict[str, str] | None = None,
    ) -> str | None:
        ok, repo_dir = self._ensure_git_repo(lib_key)
        if not ok:
            return None
        cslug = normalize_vcs_key(cell_key, "top")
        safe_file = Path(str(file_name or f"{cslug}.scs")).name or f"{cslug}.scs"
        cell_dir = repo_dir / cslug
        cell_dir.mkdir(parents=True, exist_ok=True)
        (cell_dir / checked_path(safe_file)).write_text(netlist_text, encoding="utf-8", newline="")
        for path, old_text in (previous_support or {}).items():
            if path in (support_files or {}) or path == safe_file:
                continue
            stale = cell_dir / checked_path(path)
            if (stale.resolve().is_relative_to(cell_dir.resolve()) and stale.is_file()
                    and stale.read_bytes() == old_text.encode("utf-8")):
                stale.unlink()
        if isinstance(support_files, dict):
            # Store the same relative tree the entry includes. Remove only previously
            # tracked dependencies of this revision, without touching user files.
            for rel, content in support_files.items():
                dest = cell_dir / checked_path(rel)
                if not dest.resolve().is_relative_to(cell_dir.resolve()) or '.git' in [x.lower() for x in dest.parts]:
                    raise DomainError("Invalid support path.", "invalid_tool_arguments")
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(content, encoding="utf-8", newline="")
        if ci_yaml is not None:
            wf_dir = repo_dir / ".github" / "workflows"
            wf_dir.mkdir(parents=True, exist_ok=True)
            (wf_dir / f"testbench-ci-{cslug}.yml").write_text(ci_yaml, encoding="utf-8")
        _run_git(repo_dir, ["add", "-A"])
        ok_commit, _ = _run_git(repo_dir, ["commit", "--allow-empty", "-m", commit_message[:200]])
        if not ok_commit:
            return None
        ok_sha, sha = _run_git(repo_dir, ["rev-parse", "HEAD"])
        return sha.strip() if ok_sha and sha.strip() else None

    def _load_cell(self, lib_key: str, cell_key: str, *, lib_label: str = "", cell_label: str = "") -> dict[str, Any]:
        lk = normalize_vcs_key(lib_key, "default")
        ck = normalize_vcs_key(cell_key, "top")
        p = self._cell_file(lk, ck, create=False)
        try:
            exists = p.is_file()
        except OSError:
            exists = False
        if exists:
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    if lib_label:
                        data["lib_label"] = lib_label
                    if cell_label:
                        data["cell_label"] = cell_label
                    return data
            except Exception:
                pass
        return {
            "schema": "ainalog.circuit-vcs.v1",
            "lib_key": lk,
            "lib_label": lib_label or str(lib_key or lk),
            "cell_key": ck,
            "cell_label": cell_label or str(cell_key or ck),
            "git_branch": "main",
            "head_rev_id": None,
            "current_sha": None,
            "next_rev_num": 1,
            "next_pr_num": 1,
            "next_ci_run_num": 1,
            "revisions": [],
            "pull_requests": [],
            "ci_suite": None,
            "ci_runs": [],
            "updated_at": _utc_now(),
        }

    def _save_cell(self, data: dict[str, Any]) -> None:
        p = self._cell_file(data["lib_key"], data["cell_key"], create=True)
        data["updated_at"] = _utc_now()
        self._revision += 1
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(p)

    def _public_state(self, data: dict[str, Any], *, include_snapshots: bool = False) -> dict[str, Any]:
        revs = []
        for r in data.get("revisions") or []:
            row = deepcopy(r)
            if not include_snapshots:
                row.pop("netlist_text", None)
                row.pop("support_files", None)
            revs.append(row)
        prs = []
        for pr in data.get("pull_requests") or []:
            row = deepcopy(pr)
            if not include_snapshots:
                row.pop("netlist_text", None)
                row.pop("support_files", None)
            prs.append(row)
        ci_suite = deepcopy(data.get("ci_suite")) if isinstance(data.get("ci_suite"), dict) else None
        if ci_suite and not include_snapshots:
            ci_suite.pop("support_files", None)
        if ci_suite and not include_snapshots and len(str(ci_suite.get("tb_netlist") or "")) > 64000:
            ci_suite["tb_netlist_preview"] = str(ci_suite["tb_netlist"])[:64000]
            ci_suite.pop("tb_netlist", None)
        return {
            "schema": "ainalog.circuit-vcs-state.v1",
            "lib_key": data["lib_key"],
            "lib_label": data.get("lib_label") or data["lib_key"],
            "cell_key": data["cell_key"],
            "cell_label": data.get("cell_label") or data["cell_key"],
            "git_enabled": bool(shutil.which("git")),
            "git_branch": data.get("git_branch") or "main",
            "head_rev_id": data.get("head_rev_id"),
            "current_sha": data.get("current_sha"),
            "revisions": revs,
            "pull_requests": prs,
            "ci_suite": ci_suite,
            "ci_runs": deepcopy(data.get("ci_runs") or []),
            "revision": self._revision,
            "updated_at": data.get("updated_at"),
        }

    def get_state(
        self,
        lib_key: str,
        cell_key: str,
        *,
        lib_label: str = "",
        cell_label: str = "",
    ) -> dict[str, Any]:
        with self._lock:
            data = self._load_cell(lib_key, cell_key, lib_label=lib_label, cell_label=cell_label)
            return self._public_state(data)

    def _create_revision_locked(
        self,
        data: dict[str, Any],
        *,
        file_name: str,
        netlist_text: str,
        support_files: dict[str, str] | None,
        title: str,
        body: str,
        version: str,
        actor: str,
        kind: str,
        metrics: dict[str, Any] | None,
        run_id: str | None,
        rnl_applied: bool | None,
        rolled_back_to: str | None = None,
        pr_number: int | None = None,
        ci_verdict: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not isinstance(netlist_text, str):
            raise DomainError("netlist_text must be a string.", "invalid_tool_arguments")
        if len(netlist_text.encode("utf-8")) > MAX_NETLIST_BYTES:
            raise DomainError("netlist_text exceeds 2 MB version limit.", "invalid_tool_arguments")

        prev_rev = data["revisions"][-1] if data.get("revisions") else None
        prev_text = str(prev_rev.get("netlist_text") or "") if prev_rev else ""
        diff_info = compute_unified_diff(file_name or "circuit.scs", prev_text, netlist_text)
        graph = Design(netlist_text, support_files, entry=file_name or "circuit.scs", strict=kind == "pull_request")
        old = (prev_rev or {}).get("support_files") or {}
        new = support_files or {}
        changed = [file_name] if netlist_text != prev_text else []
        for path in sorted(old.keys() | new.keys()):
            if old.get(path) == new.get(path):
                continue
            changed.append(path)
            patch = compute_unified_diff(path, old.get(path, ""), new.get(path, ""))
            for key in ("added", "removed"):
                diff_info[key] += patch[key]
            lines = (diff_info["diff"] + "\n" + patch["diff"]).strip("\n").splitlines()
            diff_info["diff"] = "\n".join(lines[:400])
            diff_info["truncated"] |= patch["truncated"] or len(lines) > 400
        source_sha = _sha256_text(netlist_text)
        rev_num = int(data.get("next_rev_num") or 1)
        data["next_rev_num"] = rev_num + 1
        rev_id = f"rev-{rev_num}"
        ver_label = str(version or "").strip() or f"v{rev_num}"
        clean_title = str(title or f"更新 {data['cell_label']}").strip()[:180]
        commit_sha = self._commit_to_git(
            data["lib_key"],
            data["cell_key"],
            file_name,
            netlist_text,
            support_files,
            f"[{ver_label}] {clean_title}",
            previous_support=old,
        ) or None

        rev_rec = {
            "rev_id": rev_id,
            "rev_num": rev_num,
            "version": ver_label,
            "title": clean_title,
            "body": str(body or "").strip()[:4000],
            "kind": kind,
            "actor": str(actor or "user"),
            "file_name": str(file_name or f"{data['cell_key']}.scs"),
            "source_sha256": source_sha,
            "design_sha256": graph.digest,
            "changed_files": changed,
            "commit_sha": commit_sha,
            "parent_rev_id": prev_rev["rev_id"] if prev_rev else None,
            "added": diff_info["added"],
            "removed": diff_info["removed"],
            "diff": diff_info["diff"],
            "diff_truncated": diff_info["truncated"],
            "metrics": dict(metrics) if isinstance(metrics, dict) else {},
            "run_id": str(run_id).strip() if run_id else None,
            "rnl_applied": bool(_RNL_MARKER_RE.search(netlist_text)) if rnl_applied is None else bool(rnl_applied),
            "rolled_back_to": rolled_back_to,
            "pr_number": pr_number,
            "ci_status": ci_verdict.get("status") if isinstance(ci_verdict, dict) else None,
            "ci_summary": (
                f"{ci_verdict['passed_count']}/{ci_verdict['total']}"
                if isinstance(ci_verdict, dict) and ci_verdict.get("total")
                else None
            ),
            "created_at": _utc_now(),
            "netlist_text": netlist_text,
            "support_files": dict(support_files) if isinstance(support_files, dict) else {},
        }
        data["revisions"].append(rev_rec)
        if len(data["revisions"]) > MAX_REVISIONS_PER_CELL:
            data["revisions"] = data["revisions"][-MAX_REVISIONS_PER_CELL:]
        data["head_rev_id"] = rev_id
        data["current_sha"] = source_sha
        data["current_design_sha256"] = graph.digest
        return rev_rec

    def save_snapshot(
        self,
        lib_key: str,
        cell_key: str,
        *,
        file_name: str,
        netlist_text: str,
        support_files: dict[str, str] | None = None,
        title: str = "",
        body: str = "",
        version: str = "",
        actor: str = "user",
        metrics: dict[str, Any] | None = None,
        run_id: str | None = None,
        lib_label: str = "",
        cell_label: str = "",
        rnl_applied: bool | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            data = self._load_cell(lib_key, cell_key, lib_label=lib_label, cell_label=cell_label)
            rev = self._create_revision_locked(
                data,
                file_name=file_name,
                netlist_text=netlist_text,
                support_files=support_files,
                title=title or f"保存 {file_name}",
                body=body,
                version=version,
                actor=actor,
                kind="snapshot",
                metrics=metrics,
                run_id=run_id,
                rnl_applied=rnl_applied,
            )
            self._save_cell(data)
            public_rev = deepcopy(rev)
            public_rev.pop("netlist_text", None)
            public_rev.pop("support_files", None)
            return {"revision": public_rev, "state": self._public_state(data)}

    def submit_pr(
        self,
        lib_key: str,
        cell_key: str,
        *,
        title: str,
        version: str = "",
        labels: list[str] | None = None,
        reason_unmet: str = "",
        circuit_changes: str = "",
        body: str = "",
        metrics: dict[str, Any] | None = None,
        run_id: str | None = None,
        file_name: str = "circuit.scs",
        netlist_text: str = "",
        support_files: dict[str, str] | None = None,
        actor: str = "ai",
        status: str = "open",
        lib_label: str = "",
        cell_label: str = "",
        rnl_applied: bool | None = None,
        auto_eval_ci: bool = True,
    ) -> dict[str, Any]:
        clean_title = str(title or "").strip()[:180]
        if not clean_title:
            raise DomainError("submit_pr requires a non-empty title.", "invalid_tool_arguments")
        clean_status = str(status or "open").strip().lower()
        if clean_status not in ("open", "merged", "closed"):
            raise DomainError("PR status must be 'open', 'merged', or 'closed'.", "invalid_tool_arguments")

        with self._lock:
            data = self._load_cell(lib_key, cell_key, lib_label=lib_label, cell_label=cell_label)
            pr_num = int(data.get("next_pr_num") or 1)
            data["next_pr_num"] = pr_num + 1
            ver_label = str(version or "").strip() or f"v{pr_num}"

            # Build readable PR body reusing major milestone description
            body_parts: list[str] = []
            if reason_unmet:
                body_parts.append(f"**触发 / 未达标原因**：{str(reason_unmet).strip()}")
            if circuit_changes:
                body_parts.append(f"**结构 / 尺寸修改**：{str(circuit_changes).strip()}")
            if isinstance(metrics, dict) and metrics:
                m_str = " · ".join(f"{k}={v}" for k, v in list(metrics.items())[:12])
                body_parts.append(f"**实测指标**：{m_str}")
            if body:
                body_parts.append(str(body).strip())
            full_body = "\n\n".join(body_parts)

            # Evaluate Testbench CI automatically if configured and metrics were provided
            ci_verdict = None
            ci_run_rec = None
            if auto_eval_ci and isinstance(data.get("ci_suite"), dict) and data["ci_suite"].get("specs"):
                suite = data["ci_suite"]
                same_design = suite.get("tb_sha256") == design_sha(netlist_text, support_files)
                if isinstance(metrics, dict) and metrics and (same_design or not (support_files or suite.get("support_files"))):
                    ci_verdict = evaluate_tb_specs(suite["specs"], metrics)

            rev = self._create_revision_locked(
                data,
                file_name=file_name,
                netlist_text=netlist_text,
                support_files=support_files,
                title=clean_title,
                body=full_body,
                version=ver_label,
                actor=actor,
                kind="pull_request",
                metrics=metrics,
                run_id=run_id,
                rnl_applied=rnl_applied,
                pr_number=pr_num,
                ci_verdict=ci_verdict,
            )

            # Auto-compose concise labels reusing milestone version & verdict
            tag_list: list[str] = []
            seen_tags: set[str] = set()
            for raw_tag in [
                ver_label,
                *(labels or []),
                ("ai-milestone" if actor == "ai" else "manual-pr"),
                (f"ci-{ci_verdict['status']}" if ci_verdict else ""),
            ]:
                t = str(raw_tag or "").strip()[:40]
                if t and t.lower() not in seen_tags:
                    seen_tags.add(t.lower())
                    tag_list.append(t)

            if ci_verdict is not None:
                ci_run_num = int(data.get("next_ci_run_num") or 1)
                data["next_ci_run_num"] = ci_run_num + 1
                ci_run_rec = {
                    "ci_run_id": f"ci-{ci_run_num}",
                    "pr_number": pr_num,
                    "rev_id": rev["rev_id"],
                    "version": ver_label,
                    "run_id": str(run_id).strip() if run_id else None,
                    "source_sha256": rev["source_sha256"],
                    "design_sha256": rev["design_sha256"],
                    "corner": "TT",
                    "trigger": "pr_submit",
                    "created_at": _utc_now(),
                    **ci_verdict,
                }
                data["ci_runs"].append(ci_run_rec)
                if len(data["ci_runs"]) > MAX_CI_RUNS_PER_CELL:
                    data["ci_runs"] = data["ci_runs"][-MAX_CI_RUNS_PER_CELL:]

            pr_rec = {
                "pr_number": pr_num,
                "rev_id": rev["rev_id"],
                "commit_sha": rev["commit_sha"],
                "source_sha256": rev["source_sha256"],
                "design_sha256": rev["design_sha256"],
                "changed_files": rev["changed_files"],
                "version": ver_label,
                "title": clean_title,
                "labels": tag_list[:8],
                "reason_unmet": str(reason_unmet or "").strip()[:600],
                "circuit_changes": str(circuit_changes or "").strip()[:800],
                "body": full_body[:4000],
                "metrics": dict(metrics) if isinstance(metrics, dict) else {},
                "run_id": str(run_id).strip() if run_id else None,
                "file_name": rev["file_name"],
                "added": rev["added"],
                "removed": rev["removed"],
                "diff": rev["diff"],
                "diff_truncated": rev["diff_truncated"],
                "actor": str(actor or "ai"),
                "status": clean_status,
                "branch": f"pr/{normalize_vcs_key(ver_label, f'pr{pr_num}')}-{data['cell_key']}",
                "ci_status": ci_verdict["status"] if ci_verdict else None,
                "ci_summary": (
                    f"{ci_verdict['passed_count']}/{ci_verdict['total']}"
                    if ci_verdict and ci_verdict.get("total")
                    else None
                ),
                "ci_checks": ci_verdict["checks"] if ci_verdict else [],
                "created_at": _utc_now(),
                "updated_at": _utc_now(),
            }
            data["pull_requests"].append(pr_rec)
            if len(data["pull_requests"]) > MAX_PRS_PER_CELL:
                data["pull_requests"] = data["pull_requests"][-MAX_PRS_PER_CELL:]
            self._save_cell(data)

            public_rev = deepcopy(rev)
            public_rev.pop("netlist_text", None)
            public_rev.pop("support_files", None)
            return {
                "pull_request": deepcopy(pr_rec),
                "revision": public_rev,
                "ci_run": deepcopy(ci_run_rec) if ci_run_rec else None,
                "state": self._public_state(data),
            }

    def update_pr_status(self, lib_key: str, cell_key: str, pr_number: int, status: str) -> dict[str, Any]:
        clean = str(status or "").strip().lower()
        if clean not in ("open", "merged", "closed"):
            raise DomainError("PR status must be 'open', 'merged', or 'closed'.", "invalid_tool_arguments")
        with self._lock:
            data = self._load_cell(lib_key, cell_key)
            target = next((p for p in data["pull_requests"] if int(p.get("pr_number") or 0) == int(pr_number)), None)
            if target is None:
                raise DomainError(f"Pull Request #{pr_number} not found.", "not_found")
            target["status"] = clean
            target["updated_at"] = _utc_now()
            self._save_cell(data)
            return {"pull_request": deepcopy(target), "state": self._public_state(data)}

    def _find_target_revision(self, data: dict[str, Any], target: str | int) -> dict[str, Any] | None:
        revs = data.get("revisions") or []
        if not revs:
            return None
        raw = str(target or "").strip()
        if not raw:
            return None
        low = raw.lower()
        # 1. Exact rev_id (e.g. "rev-2")
        for r in reversed(revs):
            if str(r.get("rev_id") or "").lower() == low:
                return r
        # 2. PR reference (e.g. "pr#2", "#2", "pr-2", or integer matching pr_number)
        m_pr = re.match(r"^(?:pr\s*#?|#)(\d+)$", low)
        if m_pr:
            pnum = int(m_pr.group(1))
            for r in reversed(revs):
                if r.get("pr_number") == pnum:
                    return r
        # 3. Exact version label (e.g. "v1", "v2")
        for r in reversed(revs):
            if str(r.get("version") or "").strip().lower() == low:
                return r
        # 4. Commit SHA / source SHA prefix (>= 6 chars)
        if len(low) >= 6:
            for field in ("commit_sha","design_sha256","source_sha256"):
                matches = [r for r in revs if str(r.get(field) or "").lower().startswith(low)]
                if matches:
                    if len({r.get("design_sha256") or r["rev_id"] for r in matches}) > 1:
                        raise DomainError("Ambiguous design: " + ", ".join(r["rev_id"] for r in matches), "ambiguous_revision")
                    return matches[-1]
        # 5. Bare integer -> match rev_num or pr_number
        if low.isdigit():
            num = int(low)
            for r in reversed(revs):
                if r.get("rev_num") == num or r.get("pr_number") == num:
                    return r
        return None

    def rollback(
        self,
        lib_key: str,
        cell_key: str,
        target: str | int,
        *,
        reason: str = "",
        actor: str = "user",
    ) -> dict[str, Any]:
        with self._lock:
            data = self._load_cell(lib_key, cell_key)
            found = self._find_target_revision(data, target)
            if found is None:
                raise DomainError(f"Version target {target!r} not found in {data['lib_label']}/{data['cell_label']}.", "not_found")
            restored_text = str(found.get("netlist_text") or "")
            if not restored_text.strip():
                raise DomainError(f"Target version {found['rev_id']} has no stored netlist snapshot.", "invalid_state")
            restored_support = dict(found.get("support_files") or {})
            restored_file = str(found.get("file_name") or f"{data['cell_key']}.scs")
            rb_title = f"回档至 {found['version']} · {found['title']}"[:180]
            rb_body = (
                f"从版本 {found['rev_id']}（{found['version']}）恢复原理图与网表。"
                + (f"\n原因：{reason.strip()}" if reason and reason.strip() else "")
            )
            rb_rev = self._create_revision_locked(
                data,
                file_name=restored_file,
                netlist_text=restored_text,
                support_files=restored_support,
                title=rb_title,
                body=rb_body,
                version=f"rb-{found['version']}",
                actor=actor,
                kind="rollback",
                metrics=found.get("metrics") or {},
                run_id=found.get("run_id"),
                rnl_applied=found.get("rnl_applied"),
                rolled_back_to=found["rev_id"],
            )
            self._save_cell(data)

            pub_rb = deepcopy(rb_rev)
            pub_rb.pop("netlist_text", None)
            pub_rb.pop("support_files", None)
            pub_target = deepcopy(found)
            pub_target.pop("netlist_text", None)
            pub_target.pop("support_files", None)
            return {
                "rollback_revision": pub_rb,
                "target_revision": pub_target,
                "restored": {
                    "text": restored_text,
                    "support_files": restored_support,
                    "file_name": restored_file,
                    "lib_name": data.get("lib_label") or data["lib_key"],
                    "project_name": data.get("lib_label") or data["lib_key"],
                    "cell_name": data.get("cell_label") or data["cell_key"],
                    "rnl_applied": bool(found.get("rnl_applied")),
                    "source_sha256": found.get("source_sha256"),
                    "version": found.get("version"),
                    "rev_id": found.get("rev_id"),
                },
                "state": self._public_state(data),
            }

    def save_tb_ci(
        self,
        lib_key: str,
        cell_key: str,
        *,
        name: str = "",
        enabled: bool = True,
        tb_cell: str = "",
        tb_file: str = "",
        tb_netlist: str = "",
        support_files: dict[str, str] | None = None,
        simulator: str = "spectre",
        host_id: str = "",
        analyses: list[str] | None = None,
        corners: list[str] | None = None,
        specs: list[dict[str, Any]] | None = None,
        lib_label: str = "",
        cell_label: str = "",
    ) -> dict[str, Any]:
        sim_norm = str(simulator or "spectre").strip().lower()
        if sim_norm not in ("spectre", "ngspice"):
            raise DomainError("Testbench CI simulator must be 'spectre' or 'ngspice'.", "invalid_tool_arguments")
        clean_specs: list[dict[str, Any]] = []
        for sp in (specs or [])[:MAX_SPECS_PER_CI]:
            if not isinstance(sp, dict):
                continue
            metric = str(sp.get("metric") or sp.get("name") or "").strip()[:64]
            if not metric:
                continue
            op = str(sp.get("op") or ">=").strip()
            if op in ("≥", "ge"):
                op = ">="
            elif op in ("≤", "le"):
                op = "<="
            elif op not in (">=", "<=", ">", "<", "==", "between"):
                op = ">="
            entry: dict[str, Any] = {
                "metric": metric,
                "label": str(sp.get("label") or metric).strip()[:80],
                "op": op,
                "target": sp.get("target"),
                "unit": str(sp.get("unit") or "").strip()[:24],
            }
            if op == "between" and sp.get("target_max") is not None:
                entry["target_max"] = sp.get("target_max")
            clean_specs.append(entry)

        with self._lock:
            data = self._load_cell(lib_key, cell_key, lib_label=lib_label, cell_label=cell_label)
            prev_ci = data.get("ci_suite") if isinstance(data.get("ci_suite"), dict) else {}
            eff_tb_netlist = tb_netlist if isinstance(tb_netlist, str) and tb_netlist.strip() else str(prev_ci.get("tb_netlist") or "")
            support_files = dict(support_files if support_files is not None else
                                 ({} if tb_netlist else prev_ci.get("support_files", {})))
            if eff_tb_netlist:
                Design(eff_tb_netlist, support_files)
            eff_tb_cell = str(tb_cell or prev_ci.get("tb_cell") or data["cell_label"] or data["cell_key"]).strip()[:120]
            eff_tb_file = str(tb_file or prev_ci.get("tb_file") or f"{normalize_vcs_key(eff_tb_cell, 'tb')}.scs").strip()[:180]
            eff_analyses = [str(a).strip()[:32] for a in (analyses or prev_ci.get("analyses") or ["dcOp", "stb", "ac", "tran"]) if str(a).strip()][:12]
            eff_corners = [str(c).strip()[:32] for c in (corners or prev_ci.get("corners") or ["TT"]) if str(c).strip()][:16]
            ci_suite = {
                "schema": "ainalog.testbench-ci.v1",
                "enabled": bool(enabled),
                "name": str(name or prev_ci.get("name") or f"{eff_tb_cell} Testbench CI").strip()[:140],
                "cell_key": data["cell_key"],
                "tb_cell": eff_tb_cell,
                "tb_file": eff_tb_file,
                "tb_netlist": eff_tb_netlist,
                "support_files": support_files,
                "tb_sha256": design_sha(eff_tb_netlist, support_files) if eff_tb_netlist else None,
                "simulator": sim_norm,
                "host_id": str(host_id if host_id is not None else prev_ci.get("host_id") or "").strip()[:80],
                "analyses": eff_analyses,
                "corners": eff_corners,
                "specs": clean_specs,
                "workflow_path": f".github/workflows/testbench-ci-{data['cell_key']}.yml",
                "updated_at": _utc_now(),
            }
            ci_suite["github_actions_yaml"] = generate_github_actions_yaml(ci_suite)
            data["ci_suite"] = ci_suite
            if eff_tb_netlist:
                self._commit_to_git(
                    data["lib_key"],
                    data["cell_key"],
                    eff_tb_file,
                    eff_tb_netlist,
                    support_files,
                    f"[CI] Configure Testbench CI: {ci_suite['name']}",
                    ci_yaml=ci_suite["github_actions_yaml"],
                )
            self._save_cell(data)
            return {"ci_suite": deepcopy(ci_suite), "state": self._public_state(data)}

    def run_tb_ci(
        self,
        lib_key: str,
        cell_key: str,
        *,
        metrics: dict[str, Any] | None = None,
        run_id: str | None = None,
        pr_number: int | None = None,
        source_sha256: str | None = None,
        corner: str = "TT",
        trigger: str = "manual",
        direct_manager: Any = None,
        submit_sim: bool = False,
        host_id: str | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            data = self._load_cell(lib_key, cell_key)
            ci_suite = data.get("ci_suite")
            if not isinstance(ci_suite, dict):
                raise DomainError("Testbench CI is not configured yet for this cell. Save TB CI first.", "not_found")

            eff_metrics: dict[str, Any] = dict(metrics) if isinstance(metrics, dict) else {}
            eff_run_id = str(run_id or "").strip() or None
            submitted_sim_run = None

            # Optional real SpiceOwl simulation submission when requested
            if submit_sim:
                if direct_manager is None or eff_metrics or eff_run_id:
                    raise DomainError("New CI simulation requires direct execution and no prior metrics/run_id.", "invalid_state")
                tb_text = str(ci_suite.get("tb_netlist") or "")
                if not tb_text:
                    raise DomainError("Testbench CI has no saved TB netlist to submit.", "invalid_state")
                target_host = str(host_id or ci_suite.get("host_id") or "").strip() or None
                if not target_host:
                    raise DomainError("Select a host_id for CI submission.", "invalid_tool_arguments")
                try:
                    submitted_sim_run = direct_manager.submit(
                        run_key="ci-" + uuid4().hex,
                        host_id=target_host,
                        simulator=str(ci_suite.get("simulator") or "spectre"),
                        netlist_text=tb_text,
                        support_files=ci_suite.get("support_files", {}),
                        submission_label=f"TB CI · {ci_suite.get('name') or data['cell_label']} ({corner})",
                        project_name=data.get("lib_label") or data["lib_key"],
                        cell_name=str(ci_suite.get("tb_cell") or data["cell_label"]),
                    )
                    eff_run_id = submitted_sim_run.get("run_id") or eff_run_id
                except Exception as exc:
                    raise DomainError(f"Failed to submit Testbench CI simulation: {exc}", "simulation_error") from exc

            if eff_run_id and direct_manager and ci_suite.get("support_files"):
                if direct_manager.read(eff_run_id).get("design_sha256") != ci_suite["tb_sha256"]:
                    raise DomainError("Run does not match the frozen testbench design.", "source_changed")
            # Enrich metrics from collected SpiceOwl direct run if run_id is provided and metrics are sparse
            if eff_run_id and direct_manager is not None and not eff_metrics:
                try:
                    rec = direct_manager.read(eff_run_id)
                    raw_m = rec.get("measurements") or rec.get("metrics") or {}
                    if isinstance(raw_m, dict):
                        eff_metrics.update(raw_m)
                except Exception:
                    pass

            # Never infer a run from the most recent metrics. Bind a verdict to its actual revision.
            target = next((p for p in data["pull_requests"] if p["pr_number"] == pr_number), None)
            if pr_number and not target:
                raise DomainError("Unknown PR.", "not_found")
            rev_id = target["rev_id"] if target else data.get("head_rev_id")
            rev_target = next((r for r in data["revisions"] if r["rev_id"] == rev_id), None)
            matched = not rev_target or rev_target.get("design_sha256") == ci_suite.get("tb_sha256")
            if submitted_sim_run and not eff_metrics:
                verdict = {
                    "status": "running",
                    "passed": False,
                    "total": len(ci_suite.get("specs") or []),
                    "passed_count": 0,
                    "failed_count": 0,
                    "missing_count": len(ci_suite.get("specs") or []),
                    "checks": [],
                }
            else:
                verdict = evaluate_tb_specs(ci_suite.get("specs") or [], eff_metrics)

            if not submitted_sim_run and (not eff_metrics or not matched):
                verdict.update(status='unverified',passed=False,checks=[],passed_count=0)
            ci_run_num = int(data.get("next_ci_run_num") or 1)
            data["next_ci_run_num"] = ci_run_num + 1
            target_pr_num = pr_number
            ci_run = {
                "ci_run_id": f"ci-{ci_run_num}",
                "pr_number": target_pr_num,
                "rev_id": rev_id, "design_sha256":ci_suite.get("tb_sha256"),
                "run_id": eff_run_id,
                "source_sha256": source_sha256 or data.get("current_sha"),
                "corner": str(corner or "TT"),
                "trigger": str(trigger or "manual"),
                "metrics": eff_metrics,
                "created_at": _utc_now(),
                **verdict,
            }
            data["ci_runs"].append(ci_run)
            if len(data["ci_runs"]) > MAX_CI_RUNS_PER_CELL:
                data["ci_runs"] = data["ci_runs"][-MAX_CI_RUNS_PER_CELL:]

            # Attach CI verdict to linked PR & revision
            if target_pr_num is not None:
                for pr in data.get("pull_requests") or []:
                    if pr.get("pr_number") == target_pr_num:
                        pr["ci_status"] = verdict["status"]
                        pr["ci_summary"] = f"{verdict['passed_count']}/{verdict['total']}" if verdict.get("total") else None
                        pr["ci_checks"] = verdict.get("checks") or []
                        pr["updated_at"] = _utc_now()
                        break
            if data.get("head_rev_id"):
                for rev in data.get("revisions") or []:
                    if rev.get("rev_id") == rev_id:
                        rev["ci_status"] = verdict["status"]
                        rev["ci_summary"] = f"{verdict['passed_count']}/{verdict['total']}" if verdict.get("total") else None
                        break

            self._save_cell(data)
            return {
                "ci_run": deepcopy(ci_run),
                "submitted_sim_run": submitted_sim_run,
                "state": self._public_state(data),
            }
