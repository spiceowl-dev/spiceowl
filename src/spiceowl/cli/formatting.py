"""Zero-dependency terminal table & engineering report formatters for SpiceOwl CLI."""

from __future__ import annotations

import unicodedata
from typing import Iterable, Sequence


def _display_width(text: str) -> int:
    width = 0
    for ch in text:
        if unicodedata.combining(ch):
            continue
        width += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return width


def _truncate(text: str, max_width: int) -> str:
    if max_width <= 0 or _display_width(text) <= max_width:
        return text
    if max_width <= 3:
        return text[:max_width]
    out: list[str] = []
    cur = 0
    target = max_width - 1
    for ch in text:
        cw = 0 if unicodedata.combining(ch) else (2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1)
        if cur + cw > target:
            break
        out.append(ch)
        cur += cw
    return "".join(out) + "…"


def _pad(text: str, width: int) -> str:
    pad = max(0, width - _display_width(text))
    return text + (" " * pad)


def render_table(
    headers: Sequence[str],
    rows: Iterable[Sequence[object]],
    *,
    empty_text: str = "(none)",
    max_widths: Sequence[int] | None = None,
) -> str:
    """Format rows into a crisp ASCII/Unicode aligned table for terminal display."""
    str_headers = [str(h) for h in headers]
    str_rows = [[str("" if cell is None else cell) for cell in row] for row in rows]
    if not str_rows:
        return empty_text

    col_count = len(str_headers)
    norm_rows: list[list[str]] = []
    for row in str_rows:
        padded = list(row[:col_count]) + [""] * max(0, col_count - len(row))
        if max_widths:
            padded = [
                _truncate(cell, max_widths[i]) if i < len(max_widths) and max_widths[i] > 0 else cell
                for i, cell in enumerate(padded)
            ]
        norm_rows.append(padded)

    widths = [_display_width(h) for h in str_headers]
    for row in norm_rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], _display_width(cell))

    header_line = "  ".join(_pad(str_headers[i], widths[i]) for i in range(col_count)).rstrip()
    sep_line = "  ".join("-" * widths[i] for i in range(col_count)).rstrip()
    body_lines = [
        "  ".join(_pad(row[i], widths[i]) for i in range(col_count)).rstrip()
        for row in norm_rows
    ]
    return "\n".join([header_line, sep_line, *body_lines])


def _fmt_gib(num_bytes: object) -> str:
    if not isinstance(num_bytes, (int, float)) or num_bytes <= 0:
        return "-"
    return f"{float(num_bytes) / (1024 ** 3):.1f}G"


def _short_ts(ts: object) -> str:
    text = str(ts or "").strip()
    if len(text) >= 19 and "T" in text:
        return text[:19].replace("T", " ")
    return text or "-"


def format_hosts_table(hosts: list[dict]) -> str:
    rows = []
    for h in hosts:
        tools = [str(t.get("kind") or "") for t in (h.get("tools") or []) if isinstance(t, dict) and t.get("kind")]
        probe = h.get("last_probe") if isinstance(h.get("last_probe"), dict) else None
        if probe:
            ident = probe.get("identity") if isinstance(probe.get("identity"), dict) else {}
            probe_status = "verified" if ident.get("verified") and not probe.get("error") else (probe.get("transport") or "error")
        else:
            probe_status = "unprobed"
        res_wrap = h.get("last_resources") if isinstance(h.get("last_resources"), dict) else None
        res = res_wrap.get("resources") if isinstance(res_wrap, dict) and isinstance(res_wrap.get("resources"), dict) else None
        if res:
            cpus = res.get("cpu_count")
            cpu_str = f"{cpus}c" if cpus is not None else "?c"
            mem_str = f"{_fmt_gib(res.get('memory_available_bytes'))}/{_fmt_gib(res.get('memory_total_bytes'))}"
            res_text = f"{cpu_str} · {mem_str} free"
        else:
            res_text = "-"
        rows.append([
            h.get("host_id") or "-",
            h.get("label") or "-",
            ",".join(tools) or "-",
            probe_status,
            res_text,
        ])
    return render_table(
        ["HOST ID", "LABEL", "SIMULATORS", "PROBE", "RESOURCES"],
        rows,
        empty_text="No EDA hosts registered yet. Run 'spiceowl init' to add one.",
        max_widths=[24, 24, 18, 12, 26],
    )


def format_host_scan_table(scan_result: dict) -> str:
    items = scan_result.get("results") if isinstance(scan_result, dict) else None
    if not isinstance(items, list):
        items = scan_result.get("hosts") if isinstance(scan_result, dict) and isinstance(scan_result.get("hosts"), list) else []
    rows = []
    for item in items:
        if not isinstance(item, dict):
            continue
        res = item.get("resources") if isinstance(item.get("resources"), dict) else {}
        cpu_busy = res.get("cpu_busy_percent")
        busy_str = f"{cpu_busy:.0f}%" if isinstance(cpu_busy, (int, float)) else "-"
        rows.append([
            item.get("host_id") or "-",
            item.get("transport") or ("error" if item.get("error") else "ok"),
            res.get("cpu_count") if res.get("cpu_count") is not None else "-",
            busy_str,
            f"{_fmt_gib(res.get('memory_available_bytes'))}/{_fmt_gib(res.get('memory_total_bytes'))}",
            _fmt_gib(res.get("home_disk_available_bytes")),
            (item.get("error") or {}).get("message", "") if isinstance(item.get("error"), dict) else str(item.get("error") or ""),
        ])
    return render_table(
        ["HOST ID", "TRANSPORT", "CPUS", "BUSY", "MEM FREE/TOTAL", "DISK FREE", "NOTE"],
        rows,
        empty_text="No host scan results.",
        max_widths=[22, 12, 6, 6, 16, 10, 36],
    )


def format_host_resources(res_payload: dict) -> str:
    res = res_payload.get("resources") if isinstance(res_payload.get("resources"), dict) else {}
    lines = [
        f"Host      : {res_payload.get('host_id') or '-'}",
        f"Transport : {res_payload.get('transport') or '-'}",
    ]
    if res:
        busy = res.get("cpu_busy_percent")
        busy_text = f" ({busy:.1f}% busy)" if isinstance(busy, (int, float)) else ""
        lines.extend([
            f"CPU       : {res.get('cpu_count', '-')} cores{busy_text} · load1m={res.get('load_1m', '-')}",
            f"Memory    : {_fmt_gib(res.get('memory_available_bytes'))} free / {_fmt_gib(res.get('memory_total_bytes'))} total",
            f"Home Disk : {_fmt_gib(res.get('home_disk_available_bytes'))} free",
        ])
    err = res_payload.get("error")
    if err:
        msg = err.get("message") if isinstance(err, dict) else str(err)
        lines.append(f"Error     : {msg}")
    return "\n".join(lines)


def format_host_recommend(rec: dict) -> str:
    chosen = rec.get("recommended_host_id") or rec.get("host_id") or "(none)"
    lines = [f"Recommended host: {chosen}"]
    if rec.get("reason"):
        lines.append(f"Reason          : {rec['reason']}")
    candidates = rec.get("candidates")
    if isinstance(candidates, list) and candidates:
        rows = [
            [
                c.get("host_id") or "-",
                "yes" if c.get("eligible") else "no",
                c.get("score") if c.get("score") is not None else "-",
                ", ".join(c.get("reasons") or []) if isinstance(c.get("reasons"), list) else str(c.get("reason") or ""),
            ]
            for c in candidates
            if isinstance(c, dict)
        ]
        lines.append("")
        lines.append(render_table(["HOST ID", "ELIGIBLE", "SCORE", "NOTES"], rows, max_widths=[24, 9, 8, 48]))
    return "\n".join(lines)


def format_direct_runs_table(runs: list[dict]) -> str:
    rows = [
        [
            r.get("run_id") or "-",
            r.get("state") or "-",
            r.get("simulator") or "-",
            r.get("backend") or "-",
            r.get("host_id") or "-",
            _short_ts(r.get("updated_at") or r.get("created_at")),
        ]
        for r in runs
        if isinstance(r, dict)
    ]
    return render_table(
        ["RUN ID", "STATE", "SIM", "BACKEND", "HOST", "UPDATED"],
        rows,
        empty_text="No direct simulation runs yet. Run 'spiceowl direct run --netlist <file>' to start one.",
        max_widths=[28, 22, 10, 12, 20, 19],
    )


def _dim_label(entry: object) -> str:
    if not isinstance(entry, dict):
        return str(entry or "unknown")
    state = entry.get("state") or entry.get("status") or "unknown"
    reason = entry.get("reason") or entry.get("summary") or ""
    if not reason and isinstance(entry.get("evidence"), list) and entry["evidence"]:
        first = entry["evidence"][0]
        if isinstance(first, dict) and first.get("code"):
            reason = str(first["code"])
    return f"{state} ({reason})" if reason else str(state)


def format_direct_report(report: dict) -> str:
    """Format a five-dimensional simulation report cleanly for terminal reading."""
    run_id = report.get("run_id") or "-"
    lines = [
        f"SpiceOwl Five-Dimensional Report · {run_id}",
        "=" * 64,
        f"  1. Execution Status        : {_dim_label(report.get('execution_status'))}",
        f"  2. Measurement Validity    : {_dim_label(report.get('measurement_validity'))}",
        f"  3. Functional Performance  : {_dim_label(report.get('functional_performance'))}",
        f"  4. Operating Qualification : {_dim_label(report.get('operating_qualification'))}",
        f"  5. Dependency Provenance   : {_dim_label(report.get('dependency_provenance'))}",
    ]
    diag = report.get("diagnostics") if isinstance(report.get("diagnostics"), dict) else None
    if diag:
        counts = diag.get("counts") if isinstance(diag.get("counts"), dict) else {}
        summary = diag.get("summary") or ""
        if summary:
            lines.append(f"\nSummary: {summary}")
        if counts:
            lines.append(
                f"Diagnostics: errors={counts.get('errors', 0)}, "
                f"warnings={counts.get('warnings', 0)}, notices={counts.get('notices', 0)}"
            )
        findings = diag.get("findings") if isinstance(diag.get("findings"), list) else []
        if findings:
            lines.append("Highlights:")
            for f in findings[:6]:
                if isinstance(f, dict):
                    sev = str(f.get("severity") or f.get("kind") or "info").upper()
                    msg = str(f.get("message") or f.get("code") or f).strip()
                    lines.append(f"  - [{sev}] {_truncate(msg, 88)}")
    elif report.get("simulator"):
        lines.append(f"\nSimulator: {report.get('simulator')} · log_present={report.get('log_present')}")
    return "\n".join(lines)


def format_batches_table(batches: list[dict]) -> str:
    rows = []
    for b in batches:
        if not isinstance(b, dict):
            continue
        counts = b.get("counts") if isinstance(b.get("counts"), dict) else {}
        total = counts.get("total", b.get("case_count", "-"))
        passed = counts.get("completed", counts.get("passed", "-"))
        failed = counts.get("failed", "-")
        rows.append([
            b.get("batch_id") or "-",
            b.get("kind") or "-",
            b.get("state") or "-",
            total,
            passed,
            failed,
            b.get("title") or "-",
        ])
    return render_table(
        ["BATCH ID", "KIND", "STATE", "CASES", "DONE", "FAIL", "TITLE"],
        rows,
        empty_text="No PVT / Monte Carlo batches yet.",
        max_widths=[26, 12, 14, 6, 6, 6, 30],
    )


def format_remote_profiles_table(profiles_payload: dict | list) -> str:
    items = profiles_payload.get("servers") if isinstance(profiles_payload, dict) else profiles_payload
    if not isinstance(items, list):
        items = []
    rows = []
    for p in items:
        if not isinstance(p, dict):
            continue
        target = p.get("ssh_target") or p.get("url") or "-"
        rows.append([
            p.get("name") or "-",
            target,
            p.get("jump_host") or "-",
            p.get("remote_port") or "auto",
            "saved" if p.get("has_token") or p.get("token") else "none",
            p.get("cached_api_count") if p.get("cached_api_count") is not None else "-",
        ])
    return render_table(
        ["PROFILE", "TARGET / URL", "JUMP HOST", "PORT", "TOKEN", "CACHED APIS"],
        rows,
        empty_text="No remote server profiles saved yet. Run 'spiceowl remote add --code spwlink1_...' to add one.",
        max_widths=[20, 28, 24, 7, 7, 11],
    )


def format_direct_run_summary(payload: dict) -> str:
    """Render a concise terminal summary for one-shot `spiceowl direct run`."""
    run = payload.get("run") if isinstance(payload.get("run"), dict) else {}
    run_id = payload.get("run_id") or run.get("run_id") or "-"
    launch_state = (payload.get("launch") or {}).get("state") if isinstance(payload.get("launch"), dict) else None
    state = (
        launch_state
        if launch_state in ("launch_outcome_unknown", "reconcile_required", "job_setup_failed")
        else (run.get("state") or launch_state or "-")
    )
    host_id = run.get("host_id") or "-"
    backend = run.get("backend") or "-"
    simulator = run.get("simulator") or "-"
    lines = [
        f"Run ID    : {run_id}",
        f"Target    : {host_id} ({simulator} via {backend})",
        f"State     : {state}",
    ]
    monitor = payload.get("monitor") if isinstance(payload.get("monitor"), dict) else None
    if monitor:
        lines.append(f"Watch     : {monitor.get('watch_state') or '-'} (remote_cancelled={bool(payload.get('remote_cancelled', False))})")
    if payload.get("detached"):
        lines.append("Note      : Detached cleanly on Ctrl-C; remote simulation is STILL running.")
        lines.append(f"Resume    : spiceowl direct watch {run_id} --allow-collect")
    elif state in ("launch_outcome_unknown", "reconcile_required"):
        lines.append("WARNING   : Launch outcome is uncertain. Do NOT resubmit with a new key.")
        lines.append(f"Reconcile : spiceowl direct status {run_id}")
    elif not payload.get("watched") and state not in ("completed", "failed", "cancelled"):
        lines.append(f"Monitor   : spiceowl direct watch {run_id} --allow-collect")
    elif monitor and monitor.get("watch_state") != "terminal":
        lines.append(f"Resume    : spiceowl direct watch {run_id} --allow-collect")

    report = payload.get("report")
    if isinstance(report, dict):
        lines.append("")
        lines.append(format_direct_report(report))
    return "\n".join(lines)
