"""Live Agent-driven waveform stage builder and multi-run PVT overlay engine.

Builds compact, bounded, multi-strip waveform datasets directly from collected
SpiceOwl runs (single-run debug focus, multi-run PVT/iteration overlays, direct
pre-computed series, and final curated galleries up to 10 views) for zero-flicker
live rendering inside AInalog/ChipDock's interactive Waveform Viewer.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import re
import threading
from typing import Any

from spiceowl.domain.common import DomainError
from spiceowl.report_builder import (
    DEFAULT_QUERY_MAX_POINTS,
    _as_dict,
    _extract_ds_signals,
    _is_finite_number,
    _normalize_unit,
    _resolve_dataset_for_plot,
    evaluate_query_expressions,
    format_si,
    parse_signal_expression,
)


MAX_STAGE_VIEWS = 10
MAX_DEBUG_HISTORY_VIEWS = 6
MAX_STRIPS_PER_VIEW = 4
MAX_TRACES_PER_STRIP = 12
MAX_POINTS_PER_TRACE = 720
MAX_STAGE_SPECS = 16

STAGE_TRACE_PALETTE: tuple[str, ...] = (
    "#d62728",
    "#1d5fa7",
    "#0f7a54",
    "#b45309",
    "#7c3aed",
    "#0891b2",
    "#db2777",
    "#4f46e5",
    "#059669",
    "#ea580c",
    "#0284c7",
    "#65a30d",
)

_FREQ_KEYWORDS = ("freq", "frequency", "hz", "stb", "ac", "noise", "xf", "sp")
_SLUG_RE = re.compile(r"[^A-Za-z0-9_.-]+")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _slugify(text: str, fallback: str = "view") -> str:
    clean = _SLUG_RE.sub("_", str(text or "").strip()).strip("_.-").lower()
    return (clean[:48] or fallback)


def _display_unit(unit: str | None) -> str:
    norm = _normalize_unit(unit)
    if norm == "deg":
        return "°"
    return norm


def _looks_like_frequency(x_label: str, x_unit: str, dataset_name: str = "") -> bool:
    xl = str(x_label or "").strip().lower()
    xu = str(x_unit or "").strip().lower()
    ds = str(dataset_name or "").strip().lower()
    if xu in ("hz", "khz", "mhz", "ghz") or xl in ("freq", "frequency", "f"):
        return True
    return any(tok in ds for tok in (".stb", ".ac", ".noise", ".xf", ".sp", "stbsim", "acsim", "noisesim"))


def _decimate_xy(xs: list[float], ys: list[float], max_points: int = MAX_POINTS_PER_TRACE) -> list[list[float]]:
    """Peak-preserving decimation into [[x, y], ...] pairs."""
    pairs: list[tuple[float, float]] = []
    for x, y in zip(xs, ys):
        if _is_finite_number(x) and _is_finite_number(y):
            pairs.append((float(x), float(y)))
    n = len(pairs)
    if n <= max_points:
        return [[x, y] for x, y in pairs]
    if max_points < 4:
        return [[pairs[0][0], pairs[0][1]], [pairs[-1][0], pairs[-1][1]]]

    interior = pairs[1:-1]
    buckets = max(1, (max_points - 2) // 2)
    step = len(interior) / buckets
    out: list[list[float]] = [[pairs[0][0], pairs[0][1]]]
    for b in range(buckets):
        lo = int(b * step)
        hi = int((b + 1) * step) if b + 1 < buckets else len(interior)
        seg = interior[lo:hi]
        if not seg:
            continue
        min_idx = 0
        max_idx = 0
        min_v = seg[0][1]
        max_v = seg[0][1]
        for idx, (_x, v) in enumerate(seg):
            if v < min_v:
                min_v = v
                min_idx = idx
            if v > max_v:
                max_v = v
                max_idx = idx
        if min_idx == max_idx:
            out.append([seg[min_idx][0], seg[min_idx][1]])
        elif min_idx < max_idx:
            out.append([seg[min_idx][0], seg[min_idx][1]])
            out.append([seg[max_idx][0], seg[max_idx][1]])
        else:
            out.append([seg[max_idx][0], seg[max_idx][1]])
            out.append([seg[min_idx][0], seg[min_idx][1]])
    out.append([pairs[-1][0], pairs[-1][1]])
    return out


def _normalize_ref_lines(raw: Any) -> list[dict]:
    if not isinstance(raw, list):
        return []
    out: list[dict] = []
    for item in raw[:16]:
        if isinstance(item, dict) and _is_finite_number(item.get("y")):
            rec: dict[str, Any] = {"y": float(item["y"])}
            if item.get("label"):
                rec["label"] = str(item["label"]).strip()[:80]
            if item.get("color"):
                rec["color"] = str(item["color"]).strip()[:32]
            out.append(rec)
    return out


def _normalize_v_lines(raw: Any) -> list[dict]:
    if not isinstance(raw, list):
        return []
    out: list[dict] = []
    for item in raw[:16]:
        if isinstance(item, dict) and _is_finite_number(item.get("x")):
            rec: dict[str, Any] = {"x": float(item["x"])}
            if item.get("label"):
                rec["label"] = str(item["label"]).strip()[:80]
            if item.get("color"):
                rec["color"] = str(item["color"]).strip()[:32]
            out.append(rec)
    return out


def _normalize_markers(raw: Any) -> list[dict]:
    if not isinstance(raw, list):
        return []
    out: list[dict] = []
    for item in raw[:24]:
        if isinstance(item, dict) and _is_finite_number(item.get("x")) and _is_finite_number(item.get("y")):
            rec: dict[str, Any] = {
                "x": float(item["x"]),
                "y": float(item["y"]),
            }
            lbl = item.get("label") or item.get("text")
            if lbl:
                rec["label"] = str(lbl).strip()[:96]
            if item.get("color"):
                rec["color"] = str(item["color"]).strip()[:32]
            out.append(rec)
    return out


def _normalize_bands(raw: Any) -> list[dict]:
    if not isinstance(raw, list):
        return []
    out: list[dict] = []
    for item in raw[:12]:
        if isinstance(item, dict) and _is_finite_number(item.get("x0")) and _is_finite_number(item.get("x1")):
            rec: dict[str, Any] = {"x0": float(item["x0"]), "x1": float(item["x1"])}
            if item.get("color"):
                rec["color"] = str(item["color"]).strip()[:48]
            out.append(rec)
    return out


def _normalize_specs(raw: Any) -> list[dict]:
    if not isinstance(raw, list):
        return []
    out: list[dict] = []
    for item in raw[:MAX_STAGE_SPECS]:
        if not isinstance(item, dict):
            continue
        label = str(item.get("label") or item.get("metric") or "").strip()
        value = str(item.get("value") or item.get("measured") or "").strip()
        if not label or not value:
            continue
        rec: dict[str, Any] = {
            "label": label[:64],
            "value": value[:64],
        }
        target = item.get("target") or item.get("spec")
        if target:
            rec["target"] = str(target).strip()[:64]
        if isinstance(item.get("pass"), bool):
            rec["pass"] = item["pass"]
        elif isinstance(item.get("status"), str):
            st = item["status"].strip().lower()
            if st in ("pass", "ok"):
                rec["pass"] = True
            elif st in ("fail", "warn"):
                rec["pass"] = False
        if item.get("prev"):
            rec["prev"] = str(item["prev"]).strip()[:48]
        if item.get("delta") or item.get("margin"):
            rec["delta"] = str(item.get("delta") or item.get("margin")).strip()[:48]
        out.append(rec)
    return out


def _normalize_runs_spec(raw_runs: Any) -> list[dict]:
    if not isinstance(raw_runs, list):
        return []
    out: list[dict] = []
    for idx, item in enumerate(raw_runs[:MAX_TRACES_PER_STRIP]):
        if isinstance(item, str) and item.strip():
            rid = item.strip()
            out.append({"run_id": rid, "label": rid, "color": None})
        elif isinstance(item, dict):
            rid = str(item.get("run_id") or "").strip()
            if not rid:
                continue
            label = str(item.get("label") or item.get("name") or item.get("corner") or rid).strip()[:64]
            color = str(item.get("color") or "").strip()[:32] or None
            out.append({"run_id": rid, "label": label, "color": color})
    return out


def _sample_log_or_linear(points: list[list[float]], x: float, *, is_log: bool = False) -> float | None:
    if not points or not math.isfinite(x):
        return None
    if x < points[0][0] or x > points[-1][0]:
        return None
    lo, hi = 0, len(points) - 1
    while hi - lo > 1:
        mid = (lo + hi) >> 1
        if points[mid][0] <= x:
            lo = mid
        else:
            hi = mid
    x0, y0 = points[lo]
    x1, y1 = points[hi]
    if is_log and x0 > 0 and x1 > 0 and x > 0:
        lx0, lx1, lx = math.log10(x0), math.log10(x1), math.log10(x)
        if lx1 == lx0:
            return y0
        return y0 + (y1 - y0) * ((lx - lx0) / (lx1 - lx0))
    if x1 == x0:
        return y0
    return y0 + (y1 - y0) * ((x - x0) / (x1 - x0))


def _find_zero_db_crossing(points: list[list[float]], *, is_log: bool = True) -> float | None:
    """Return the first downward 0 dB crossing frequency from gain(dB) points."""
    if len(points) < 2:
        return None
    for idx in range(len(points) - 1):
        x0, y0 = points[idx]
        x1, y1 = points[idx + 1]
        if y0 >= 0.0 and y1 < 0.0 and x1 > x0:
            dy = y0 - y1
            frac = (y0 / dy) if dy > 0 else 0.0
            if is_log and x0 > 0 and x1 > 0:
                return 10.0 ** (math.log10(x0) + frac * (math.log10(x1) - math.log10(x0)))
            return x0 + frac * (x1 - x0)
    return None


def _auto_annotate_bode_view(view: dict) -> list[str]:
    """Attach clean UGBW / PM / A0 markers & reference lines when omitted on Bode views."""
    strips = view.get("strips")
    if not isinstance(strips, list) or not strips:
        return []
    is_log = view.get("x_scale") == "log"
    mag_strip = next((s for s in strips if str(s.get("y_unit") or "") == "dB" and s.get("traces")), None)
    phase_strip = next((s for s in strips if str(s.get("y_unit") or "") in ("°", "deg") and s.get("traces")), None)
    if mag_strip is None:
        return []

    added: list[str] = []
    if not any(abs(float(r.get("y", 999.0))) < 1e-9 for r in mag_strip.get("ref_lines") or []):
        mag_strip.setdefault("ref_lines", []).append({"y": 0.0, "label": "0 dB", "color": "#64748b"})

    primary_mag_pts = mag_strip["traces"][0].get("points") or []
    if not primary_mag_pts:
        return added

    single_trace = len(mag_strip["traces"]) == 1
    ugbw = _find_zero_db_crossing(primary_mag_pts, is_log=is_log) if single_trace else None

    if single_trace and not mag_strip.get("markers"):
        x0, y0 = primary_mag_pts[0]
        if y0 > 3.0 and (ugbw is None or x0 < ugbw * 0.2):
            lbl = f"A0 = {y0:.1f} dB"
            mag_strip.setdefault("markers", []).append({"x": x0, "y": y0, "label": lbl, "color": "#1d5fa7"})
            added.append(lbl)
        if ugbw is not None:
            lbl = f"UGBW = {format_si(ugbw, 'Hz')}"
            mag_strip.setdefault("markers", []).append({"x": ugbw, "y": 0.0, "label": lbl, "color": "#0f7a54"})
            added.append(lbl)

    if ugbw is not None:
        if not mag_strip.get("v_lines"):
            mag_strip.setdefault("v_lines", []).append({"x": ugbw, "label": f"UGBW {format_si(ugbw, 'Hz')}", "color": "#0f7a54"})
        if phase_strip is not None:
            if not phase_strip.get("v_lines"):
                phase_strip.setdefault("v_lines", []).append({"x": ugbw, "label": f"UGBW", "color": "#0f7a54"})
            primary_ph_pts = phase_strip["traces"][0].get("points") or []
            ph_at_ugbw = _sample_log_or_linear(primary_ph_pts, ugbw, is_log=is_log)
            if ph_at_ugbw is not None and not phase_strip.get("markers"):
                if -270.0 < ph_at_ugbw < 0.0:
                    pm = 180.0 + ph_at_ugbw
                    if not any(abs(float(r.get("y", 0.0)) + 180.0) < 1e-6 for r in phase_strip.get("ref_lines") or []):
                        phase_strip.setdefault("ref_lines", []).append({"y": -180.0, "label": "-180°", "color": "#94a3b8"})
                elif 0.0 <= ph_at_ugbw <= 180.0:
                    pm = ph_at_ugbw
                else:
                    pm = None
                if pm is not None:
                    pm_color = "#0f7a54" if pm >= 60.0 else ("#b45309" if pm >= 45.0 else "#dc2626")
                    lbl = f"PM = {pm:.1f}°"
                    phase_strip.setdefault("markers", []).append({"x": ugbw, "y": ph_at_ugbw, "label": lbl, "color": pm_color})
                    added.append(lbl)
    return added


def _split_mixed_bode_signals(expr_list: list[str]) -> list[dict] | None:
    """If flat signals mix dB magnitude and phase(deg), auto-split into 2 clean strips."""
    mag_sigs: list[str] = []
    phase_sigs: list[str] = []
    other_sigs: list[str] = []
    for expr in expr_list:
        parsed = parse_signal_expression(expr)
        tr = parsed.get("transform")
        if tr == "db20":
            mag_sigs.append(expr)
        elif tr == "phase":
            phase_sigs.append(expr)
        else:
            other_sigs.append(expr)
    if mag_sigs and phase_sigs and not other_sigs:
        return [
            {"title": "幅度 (dB)", "signals": mag_sigs, "y_unit": "dB"},
            {"title": "相位 (°)", "signals": phase_sigs, "y_unit": "°"},
        ]
    return None


def _extract_series_for_runs(
    manager: Any,
    runs: list[dict],
    *,
    dataset: str | None,
    signals: list[str],
    x_min: float | None = None,
    x_max: float | None = None,
    wf_cache: dict[str, dict | None],
    warnings: list[str],
) -> tuple[list[dict], str, str, str]:
    """Query one or more runs and return (traces, x_label, x_unit, y_unit)."""
    traces: list[dict] = []
    x_label_out = ""
    x_unit_out = ""
    y_unit_out = ""
    multi_run = len(runs) > 1
    multi_sig = len(signals) > 1

    def _get_idx(rid: str) -> dict | None:
        if rid not in wf_cache:
            try:
                wf_cache[rid] = manager.waveform_index(rid, allow_remote=False)
            except DomainError:
                wf_cache[rid] = None
        return wf_cache[rid]

    color_idx = 0
    for run_entry in runs:
        rid = run_entry["run_id"]
        run_label = run_entry["label"]
        run_color = run_entry.get("color")
        wf_idx = _get_idx(rid)
        ds_name, ds_meta = _resolve_dataset_for_plot(wf_idx, dataset, signals)
        if not ds_name:
            warnings.append(f"运行 {rid} 未找到匹配的本地波形数据集（请求: {dataset or 'auto'}）。")
            continue
        ds_sigs = _extract_ds_signals(ds_meta) if isinstance(ds_meta, dict) else []
        known_names = {s["name"] for s in ds_sigs}
        sig_units = {s["name"]: s["unit"] for s in ds_sigs if s.get("unit")}
        sweep_meta = _as_dict(ds_meta.get("sweep")) if isinstance(ds_meta, dict) else {}

        try:
            parsed_exprs = [parse_signal_expression(expr, known_names or None) for expr in signals]
            raw_fetch: list[str] = []
            seen_raw: set[str] = set()
            for p in parsed_exprs:
                for rs in p["raw_signals"]:
                    if rs not in seen_raw:
                        seen_raw.add(rs)
                        raw_fetch.append(rs)
            q = manager.waveform_query(
                rid,
                ds_name,
                raw_fetch,
                x_min=x_min,
                x_max=x_max,
                max_points=DEFAULT_QUERY_MAX_POINTS,
                allow_remote=False,
            )
            series_list = evaluate_query_expressions(q, parsed_exprs, signal_units=sig_units)
            q_sweep = _as_dict(q.get("sweep"))
            if not x_label_out:
                x_label_out = str(q_sweep.get("name") or sweep_meta.get("name") or "time")
            if not x_unit_out:
                x_unit_out = str(q_sweep.get("unit") or sweep_meta.get("unit") or ("s" if x_label_out.lower() == "time" else ""))

            for s in series_list:
                pts = _decimate_xy(s.get("x") or [], s.get("y") or [], max_points=MAX_POINTS_PER_TRACE)
                if not pts:
                    continue
                unit = _display_unit(s.get("unit"))
                if unit and not y_unit_out:
                    y_unit_out = unit
                sig_name = str(s.get("name") or "signal")
                if multi_run and not multi_sig:
                    tr_label = run_label
                elif multi_run and multi_sig:
                    tr_label = f"{run_label} · {sig_name}"
                else:
                    tr_label = sig_name
                color = run_color if (run_color and not multi_sig) else STAGE_TRACE_PALETTE[color_idx % len(STAGE_TRACE_PALETTE)]
                color_idx += 1
                raw_node = None
                if not multi_run and len(s.get("name", "")) < 48 and "(" not in sig_name and " " not in sig_name and ":" not in sig_name:
                    raw_node = sig_name
                traces.append({
                    "id": _slugify(f"{rid}_{sig_name}", f"tr_{color_idx}"),
                    "label": tr_label[:72],
                    "color": color,
                    "unit": unit,
                    **({"node": raw_node} if raw_node else {}),
                    "run_id": rid,
                    "dataset": ds_name,
                    "points": pts,
                })
                if len(traces) >= MAX_TRACES_PER_STRIP:
                    break
        except (DomainError, ValueError, KeyError, TypeError) as exc:
            warnings.append(f"运行 {rid} ({ds_name}) 波形提取失败：{exc}")
        if len(traces) >= MAX_TRACES_PER_STRIP:
            break

    return traces, x_label_out, x_unit_out, y_unit_out


def _extract_direct_series_traces(raw_series: list[Any]) -> tuple[list[dict], str]:
    traces: list[dict] = []
    y_unit_out = ""
    for idx, item in enumerate(raw_series[:MAX_TRACES_PER_STRIP]):
        if not isinstance(item, dict):
            continue
        pts: list[list[float]] = []
        if isinstance(item.get("points"), list) and item["points"]:
            xs_p: list[float] = []
            ys_p: list[float] = []
            for pair in item["points"]:
                if isinstance(pair, (list, tuple)) and len(pair) >= 2 and _is_finite_number(pair[0]) and _is_finite_number(pair[1]):
                    xs_p.append(float(pair[0]))
                    ys_p.append(float(pair[1]))
            pts = _decimate_xy(xs_p, ys_p, max_points=MAX_POINTS_PER_TRACE)
        elif isinstance(item.get("x"), list) and isinstance(item.get("y"), list):
            pts = _decimate_xy(item["x"], item["y"], max_points=MAX_POINTS_PER_TRACE)
        if not pts:
            continue
        unit = _display_unit(item.get("unit"))
        if unit and not y_unit_out:
            y_unit_out = unit
        label = str(item.get("label") or item.get("name") or f"trace_{idx + 1}").strip()[:72]
        color = str(item.get("color") or "").strip()[:32] or STAGE_TRACE_PALETTE[idx % len(STAGE_TRACE_PALETTE)]
        traces.append({
            "id": _slugify(item.get("id") or label, f"tr_{idx + 1}"),
            "label": label,
            "color": color,
            "unit": unit,
            "points": pts,
        })
    return traces, y_unit_out


def _resolve_single_view(
    manager: Any,
    spec: dict,
    *,
    default_run_id: str | None,
    default_runs: list[dict],
    view_index: int,
    wf_cache: dict[str, dict | None],
    warnings: list[str],
) -> tuple[dict | None, dict]:
    """Resolve one agent view specification into a mountMultiStripView view dict."""
    raw_label = str(spec.get("label") or spec.get("title") or f"视图 {view_index + 1}").strip()[:64]
    raw_title = str(spec.get("title") or raw_label).strip()[:120]
    view_id = _slugify(spec.get("id") or spec.get("view_id") or raw_label, f"view_{view_index + 1}")
    focus_reason = str(spec.get("focus_reason") or spec.get("reason") or spec.get("subtitle") or "").strip()[:240]

    view_runs = _normalize_runs_spec(spec.get("runs")) or list(default_runs)
    view_run_id = str(spec.get("run_id") or default_run_id or "").strip() or None
    if not view_runs and view_run_id:
        view_runs = [{"run_id": view_run_id, "label": view_run_id, "color": None}]

    view_dataset = str(spec.get("dataset") or "").strip() or None
    view_x_min = float(spec["x_min"]) if _is_finite_number(spec.get("x_min")) else None
    view_x_max = float(spec["x_max"]) if _is_finite_number(spec.get("x_max")) else None
    req_x_scale = str(spec.get("x_scale") or "auto").strip().lower()
    req_y_scale = str(spec.get("y_scale") or "auto").strip().lower()
    auto_annotate = bool(spec.get("auto_annotate", True))

    raw_strips = spec.get("strips")
    strip_specs: list[dict] = []
    if isinstance(raw_strips, list) and raw_strips:
        strip_specs = [s for s in raw_strips[:MAX_STRIPS_PER_VIEW] if isinstance(s, dict)]
    else:
        raw_sigs = spec.get("signals")
        expr_list = [str(s).strip() for s in raw_sigs if isinstance(s, str) and s.strip()] if isinstance(raw_sigs, list) else []
        split_bode = _split_mixed_bode_signals(expr_list) if expr_list else None
        if split_bode:
            strip_specs = [
                {
                    **split_bode[0],
                    "ref_lines": spec.get("ref_lines") or spec.get("hlines"),
                    "v_lines": spec.get("v_lines") or spec.get("vlines"),
                    "markers": spec.get("markers") or spec.get("annotations"),
                    "bands": spec.get("bands"),
                },
                {
                    **split_bode[1],
                    "v_lines": spec.get("v_lines") or spec.get("vlines"),
                },
            ]
        else:
            strip_specs = [{
                "title": raw_title,
                "subtitle": spec.get("subtitle") or "",
                "dataset": view_dataset,
                "signals": expr_list,
                "series": spec.get("series"),
                "runs": spec.get("runs"),
                "run_id": view_run_id,
                "x_min": view_x_min,
                "x_max": view_x_max,
                "y_unit": spec.get("y_unit"),
                "y_scale": req_y_scale,
                "y_range": spec.get("y_range"),
                "ref_lines": spec.get("ref_lines") or spec.get("hlines"),
                "v_lines": spec.get("v_lines") or spec.get("vlines"),
                "markers": spec.get("markers") or spec.get("annotations"),
                "bands": spec.get("bands"),
            }]

    resolved_strips: list[dict] = []
    inferred_x_label = str(spec.get("x_label") or "").strip()
    inferred_x_unit = str(spec.get("x_unit") or "").strip()
    inferred_dataset = view_dataset or ""
    total_traces = 0
    total_points = 0

    for s_idx, s_spec in enumerate(strip_specs):
        s_runs = _normalize_runs_spec(s_spec.get("runs")) or list(view_runs)
        s_run_id = str(s_spec.get("run_id") or "").strip() or None
        if s_run_id and not s_spec.get("runs"):
            s_runs = [{"run_id": s_run_id, "label": s_run_id, "color": None}]
        s_ds = str(s_spec.get("dataset") or view_dataset or "").strip() or None
        if s_ds and not inferred_dataset:
            inferred_dataset = s_ds
        s_x_min = float(s_spec["x_min"]) if _is_finite_number(s_spec.get("x_min")) else view_x_min
        s_x_max = float(s_spec["x_max"]) if _is_finite_number(s_spec.get("x_max")) else view_x_max

        traces: list[dict] = []
        s_y_unit = _display_unit(s_spec.get("y_unit"))

        if isinstance(s_spec.get("series"), list) and s_spec["series"]:
            traces, ser_y_unit = _extract_direct_series_traces(s_spec["series"])
            if not s_y_unit:
                s_y_unit = ser_y_unit
        else:
            raw_sigs = s_spec.get("signals")
            sig_list = [str(s).strip() for s in raw_sigs if isinstance(s, str) and s.strip()] if isinstance(raw_sigs, list) else []
            if not sig_list:
                warnings.append(f"视图「{raw_label}」第 {s_idx + 1} 轨未指定 signals 或 series。")
                continue
            if not s_runs:
                warnings.append(f"视图「{raw_label}」缺少 run_id / runs，无法读取实测波形。")
                continue
            if manager is None:
                warnings.append("当前连接器未启用 direct_manager，无法读取实测波形。")
                continue
            traces, xl, xu, yu = _extract_series_for_runs(
                manager,
                s_runs,
                dataset=s_ds,
                signals=sig_list,
                x_min=s_x_min,
                x_max=s_x_max,
                wf_cache=wf_cache,
                warnings=warnings,
            )
            if xl and not inferred_x_label:
                inferred_x_label = xl
            if xu and not inferred_x_unit:
                inferred_x_unit = xu
            if yu and not s_y_unit:
                s_y_unit = yu

        if not traces:
            continue

        s_y_scale = str(s_spec.get("y_scale") or req_y_scale or "auto").strip().lower()
        if s_y_scale == "auto":
            ds_low = str(s_ds or inferred_dataset).lower()
            if "noise" in ds_low or "/√hz" in s_y_unit.lower() or "sqrt(hz)" in s_y_unit.lower():
                all_pos_y = [pt[1] for tr in traces for pt in tr["points"] if pt[1] > 0]
                if len(all_pos_y) >= 2 and (max(all_pos_y) / max(1e-30, min(all_pos_y))) >= 15.0:
                    s_y_scale = "log"
                else:
                    s_y_scale = "linear"
            else:
                s_y_scale = "linear"
        elif s_y_scale != "log":
            s_y_scale = "linear"

        strip_obj: dict[str, Any] = {
            "title": str(s_spec.get("title") or (raw_title if len(strip_specs) == 1 else f"曲线 {s_idx + 1}")).strip()[:96],
            "subtitle": str(s_spec.get("subtitle") or "").strip()[:140],
            "y_unit": s_y_unit,
            "y_scale": s_y_scale,
            "traces": traces,
            "ref_lines": _normalize_ref_lines(s_spec.get("ref_lines") if s_spec.get("ref_lines") is not None else s_spec.get("hlines")),
            "v_lines": _normalize_v_lines(s_spec.get("v_lines") if s_spec.get("v_lines") is not None else s_spec.get("vlines")),
            "markers": _normalize_markers(s_spec.get("markers") if s_spec.get("markers") is not None else s_spec.get("annotations")),
            "bands": _normalize_bands(s_spec.get("bands")),
        }
        if isinstance(s_spec.get("y_range"), list) and len(s_spec["y_range"]) == 2 and all(_is_finite_number(v) for v in s_spec["y_range"]):
            strip_obj["y_range"] = [float(s_spec["y_range"][0]), float(s_spec["y_range"][1])]

        resolved_strips.append(strip_obj)
        total_traces += len(traces)
        total_points += sum(len(t["points"]) for t in traces)

    if not resolved_strips:
        return None, {"id": view_id, "label": raw_label, "ok": False, "strips": 0, "traces": 0, "points": 0}

    is_log_x = req_x_scale == "log" or (
        req_x_scale == "auto" and _looks_like_frequency(inferred_x_label, inferred_x_unit, inferred_dataset)
    )
    if is_log_x:
        # Ensure all points have positive x; otherwise gracefully fall back to linear
        has_positive_x = any(pt[0] > 0 for st in resolved_strips for tr in st["traces"] for pt in tr["points"])
        if not has_positive_x:
            is_log_x = False

    view_obj: dict[str, Any] = {
        "id": view_id,
        "label": raw_label,
        "title": raw_title,
        "focus_reason": focus_reason,
        "x_scale": "log" if is_log_x else "linear",
        "x_label": inferred_x_label or ("freq" if is_log_x else "time"),
        "x_unit": inferred_x_unit or ("Hz" if is_log_x else "s"),
        "run_id": view_run_id or (view_runs[0]["run_id"] if view_runs else None),
        "runs": [r["run_id"] for r in view_runs],
        "strips": resolved_strips,
    }
    if view_x_min is not None and view_x_max is not None and view_x_max > view_x_min:
        view_obj["x_range"] = [view_x_min, view_x_max]

    auto_markers: list[str] = []
    if auto_annotate:
        auto_markers = _auto_annotate_bode_view(view_obj)

    summary = {
        "id": view_id,
        "label": raw_label,
        "ok": True,
        "strips": len(resolved_strips),
        "traces": total_traces,
        "points": total_points,
        "x_scale": view_obj["x_scale"],
        **({"auto_markers": auto_markers} if auto_markers else {}),
    }
    return view_obj, summary


def build_waveform_stage_dataset(
    manager: Any,
    params: dict,
    *,
    previous_stage: dict | None = None,
) -> tuple[dict, dict]:
    """Resolve an Agent `open_waveforms` debug or gallery payload into a live stage object.

    Returns ``(stage_record, summary_dict)``.
    """
    raw_mode = str(params.get("mode") or "").strip().lower()
    has_views_array = isinstance(params.get("views"), list) and len(params["views"]) > 0
    if raw_mode in ("debug", "gallery"):
        mode = raw_mode
    elif has_views_array and len(params["views"]) > 1:
        mode = "gallery"
    else:
        mode = "debug"

    warnings: list[str] = []
    wf_cache: dict[str, dict | None] = {}

    default_run_id = str(params.get("run_id") or "").strip() or None
    default_runs = _normalize_runs_spec(params.get("runs"))
    if not default_run_id and default_runs:
        default_run_id = default_runs[0]["run_id"]

    raw_view_specs: list[dict] = []
    if has_views_array:
        raw_list = [v for v in params["views"] if isinstance(v, dict)]
        if len(raw_list) > MAX_STAGE_VIEWS:
            warnings.append(f"views 超过上限 {MAX_STAGE_VIEWS} 组，已按顺序保留前 {MAX_STAGE_VIEWS} 组。")
            raw_list = raw_list[:MAX_STAGE_VIEWS]
        raw_view_specs = raw_list
    else:
        raw_view_specs = [params]

    new_views: list[dict] = []
    views_summary: list[dict] = []
    seen_ids: set[str] = set()
    for idx, v_spec in enumerate(raw_view_specs):
        resolved, v_sum = _resolve_single_view(
            manager,
            v_spec,
            default_run_id=default_run_id,
            default_runs=default_runs,
            view_index=idx,
            wf_cache=wf_cache,
            warnings=warnings,
        )
        views_summary.append(v_sum)
        if resolved is None:
            continue
        vid = resolved["id"]
        if vid in seen_ids:
            suffix = 2
            while f"{vid}_{suffix}" in seen_ids:
                suffix += 1
            vid = f"{vid}_{suffix}"
            resolved["id"] = vid
            v_sum["id"] = vid
        seen_ids.add(vid)
        new_views.append(resolved)

    if not new_views:
        detail = "；".join(warnings[:3]) if warnings else "未能解析出任何有效波形曲线。"
        raise DomainError(f"open_waveforms 未能生成可展示的波形视图：{detail}", "invalid_waveform_stage")

    # In debug mode, keep recent debug history tabs (newest first & active) unless replace=True
    replace_stage = bool(params.get("replace", mode == "gallery"))
    merged_views: list[dict] = list(new_views)
    if mode == "debug" and not replace_stage and isinstance(previous_stage, dict):
        prev_ds = _as_dict(previous_stage.get("dataset"))
        prev_mode = str(_as_dict(prev_ds.get("agent_stage")).get("mode") or "")
        if prev_mode == "debug":
            existing_ids = {v["id"] for v in merged_views}
            for pv in prev_ds.get("views") or []:
                if isinstance(pv, dict) and pv.get("id") and pv["id"] not in existing_ids:
                    merged_views.append(deepcopy(pv))
                    existing_ids.add(pv["id"])
                    if len(merged_views) >= MAX_DEBUG_HISTORY_VIEWS:
                        break

    merged_views = merged_views[:MAX_STAGE_VIEWS]
    req_active = str(params.get("active_view_id") or params.get("view_id") or "").strip()
    active_view_id = req_active if any(v["id"] == req_active for v in merged_views) else new_views[0]["id"]
    active_view = next((v for v in merged_views if v["id"] == active_view_id), merged_views[0])

    stage_title = str(params.get("title") or active_view.get("title") or active_view.get("label") or "AI 实时波形").strip()[:120]
    stage_reason = str(params.get("focus_reason") or params.get("reason") or active_view.get("focus_reason") or "").strip()[:240]
    specs = _normalize_specs(params.get("specs"))
    primary_run_id = default_run_id or active_view.get("run_id") or (
        next((v.get("run_id") for v in merged_views if v.get("run_id")), None)
    )

    updated_at = _utc_now_iso()
    dataset_payload: dict[str, Any] = {
        "schema": "ainalog.waveform-stage.v1",
        "circuit_id": str(params.get("circuit_id") or primary_run_id or "live"),
        "primary_run_id": primary_run_id,
        "default_view": active_view_id,
        "provenance_badge": f"SpiceOwl · {primary_run_id}" if primary_run_id else "SpiceOwl Live",
        "agent_stage": {
            "mode": mode,
            "title": stage_title,
            "focus_reason": stage_reason,
            "updated_at": updated_at,
            "view_count": len(merged_views),
            "primary_run_id": primary_run_id,
        },
        "specs": specs,
        "views": merged_views,
    }

    stage_record = {
        "schema": "spiceowl.waveform-stage.v1",
        "mode": mode,
        "title": stage_title,
        "focus_reason": stage_reason,
        "primary_run_id": primary_run_id,
        "active_view_id": active_view_id,
        "view_count": len(merged_views),
        "updated_at": updated_at,
        "dataset": dataset_payload,
    }
    summary = {
        "mode": mode,
        "title": stage_title,
        "focus_reason": stage_reason,
        "primary_run_id": primary_run_id,
        "active_view_id": active_view_id,
        "view_count": len(merged_views),
        "views_summary": views_summary,
        "warnings": warnings,
    }
    return stage_record, summary


class WaveformStageStore:
    """Thread-safe in-memory + atomic JSON store for the live Agent waveform stage."""

    def __init__(self, state_path: Path | None = None) -> None:
        self._lock = threading.RLock()
        self._path = Path(state_path) if state_path is not None else None
        self._revision = 0
        self._stage: dict | None = None
        if self._path is not None and self._path.is_file():
            try:
                loaded = json.loads(self._path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict) and isinstance(loaded.get("stage"), dict):
                    self._revision = max(1, int(loaded.get("revision") or 1))
                    self._stage = loaded["stage"]
            except Exception:
                pass

    def get(self) -> dict:
        with self._lock:
            return {
                "active": self._stage is not None,
                "revision": self._revision,
                "stage": deepcopy(self._stage) if self._stage is not None else None,
            }

    def update(self, stage_record: dict) -> dict:
        with self._lock:
            self._revision += 1
            rec = deepcopy(stage_record)
            rec["revision"] = self._revision
            if isinstance(rec.get("dataset"), dict) and isinstance(rec["dataset"].get("agent_stage"), dict):
                rec["dataset"]["agent_stage"]["revision"] = self._revision
            self._stage = rec
            if self._path is not None:
                try:
                    self._path.parent.mkdir(parents=True, exist_ok=True)
                    tmp = self._path.with_suffix(".json.tmp")
                    tmp.write_text(
                        json.dumps({"revision": self._revision, "stage": rec}, ensure_ascii=False),
                        encoding="utf-8",
                    )
                    tmp.replace(self._path)
                except Exception:
                    pass
            return {"revision": self._revision, "stage": deepcopy(rec)}

    def clear(self) -> None:
        with self._lock:
            self._stage = None
            self._revision += 1
            if self._path is not None and self._path.exists():
                try:
                    self._path.unlink()
                except Exception:
                    pass
