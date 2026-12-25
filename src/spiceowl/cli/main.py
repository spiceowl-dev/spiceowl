"""Simulation engine CLI; CircuitGit owns the Codex agent conversation."""

import argparse
from datetime import datetime, timezone
import getpass
import json
import os
from pathlib import Path
import re
import secrets
import sys
import time

from spiceowl import __version__
from spiceowl._platform import default_state_dir
from spiceowl.agent_channel import agent_channel_error, agent_channel_info
from spiceowl.cli.formatting import (
    format_batches_table,
    format_direct_report,
    format_direct_run_summary,
    format_direct_runs_table,
    format_host_recommend,
    format_host_resources,
    format_host_scan_table,
    format_hosts_table,
    format_remote_profiles_table,
)
from spiceowl.domain.common import DomainError, new_id
from spiceowl.service import Controller
from spiceowl.storage.sqlite import Store


def _ensure_headless_stdio(data_dir: str | Path):
    """Ensure sys.stdout/sys.stderr are writable streams under Windows pythonw.exe.

    When Windows HKCU Run autostart launches `pythonw.exe` without a console,
    Python initializes `sys.stdout` and `sys.stderr` to `None`. Attaching them
    to `<data_dir>/connector.log` (falling back to `os.devnull`) prevents
    `AttributeError` inside `traceback.print_exc()` or `sys.stderr.write()` and
    captures login-time startup diagnostics.
    """
    if sys.stdout is not None and sys.stderr is not None:
        return None
    log_fh = None
    try:
        state_root = Path(data_dir).expanduser().resolve()
        state_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        log_fh = (state_root / "connector.log").open("a", encoding="utf-8", errors="replace")
    except OSError:
        try:
            log_fh = open(os.devnull, "a", encoding="utf-8", errors="replace")
        except OSError:
            return None
    if sys.stdout is None:
        sys.stdout = log_fh
    if sys.stderr is None:
        sys.stderr = log_fh
    return log_fh


def _add_direct_prepare_arguments(cmd: argparse.ArgumentParser, *, require_run_key: bool) -> None:
    cmd.add_argument(
        "--run-key",
        required=require_run_key,
        help="Stable unique run/submission key" + ("" if require_run_key else " (auto-generated from netlist name if omitted)."),
    )
    cmd.add_argument("--netlist", required=True, help="Local Spectre or ngspice netlist file.")
    cmd.add_argument("--support", action="append", default=[], help="Optional support file as RELATIVE_PATH=LOCAL_FILE (repeatable).")
    cmd.add_argument("--host", help="Explicit registered host ID.")
    cmd.add_argument("--hosts", nargs="+", help="Registered host pool IDs for resource-aware host recommendation.")
    cmd.add_argument("--scan-hosts", action="store_true", help="Actively scan --hosts before selecting a host.")
    cmd.add_argument("--backend", choices=("ssh_direct", "lsf", "slurm"), default="ssh_direct")
    cmd.add_argument("--simulator", choices=("spectre", "ngspice"), default="spectre")
    cmd.add_argument("--output-format", choices=("psfascii", "psfbin", "psfxl"), default="psfascii")
    cmd.add_argument("--expected-version", help="Explicit expected simulator version token.")
    cmd.add_argument("--no-pin-version", action="store_true", help="Do not auto-pin the last probed simulator version.")
    cmd.add_argument("--cpus", type=int, default=1)
    cmd.add_argument("--memory-gib", type=float, default=4.0)
    cmd.add_argument("--wall-seconds", type=int, default=3600)
    cmd.add_argument("--license-queue-seconds", type=int, default=120)
    cmd.add_argument("--enforce-rlimit-as", action="store_true")
    cmd.add_argument("--include-dir", action="append", default=[], help="Remote absolute include directory passed via -I (repeatable).")
    cmd.add_argument("--remote-python", default="/usr/bin/python3")
    cmd.add_argument("--remote-root", default=".spiceowl-runs")
    cmd.add_argument("--license-env-json", help="Private JSON file with CDS_LIC_FILE / LM_LICENSE_FILE / CDS_AUTO_64BIT.")
    cmd.add_argument("--source-commit", help="Optional lowercase 40-character Git SHA for provenance.")
    cmd.add_argument("--queue", help="LSF queue name (required for --backend lsf).")
    cmd.add_argument("--project", help="Optional LSF project name.")
    cmd.add_argument("--job-group", help="Optional LSF job group path (e.g. /analog/sim).")
    cmd.add_argument("--partition", help="Slurm partition name (required for --backend slurm).")
    cmd.add_argument("--account", help="Optional Slurm account.")
    cmd.add_argument("--qos", help="Optional Slurm QoS.")
    cmd.add_argument("--exclusive", action="store_true", help="Request exclusive node allocation on LSF or Slurm.")
    cmd.add_argument("--enable-recovery", action="store_true", help="Enable bounded M4 recovery policy for license/OOM operational failures.")
    cmd.add_argument("--max-recovery-attempts", type=int, default=2)
    cmd.add_argument("--max-memory-gib", type=float, default=64.0)
    cmd.add_argument("--license-backoff-seconds", type=int, default=300)


def _auto_run_key(netlist_path: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", Path(netlist_path).stem).strip(".-_")[:24] or "sim"
    if not stem[0].isalnum():
        stem = "r-" + stem
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    return f"{stem}-{stamp}-{secrets.token_hex(2)}"


def _build_direct_prepare_kwargs(args: argparse.Namespace, *, run_key: str, host_id: str | None) -> dict:
    if not 0 < args.memory_gib <= 16384:
        raise DomainError("Memory must be a positive finite GiB value.")
    netlist_text = Path(args.netlist).expanduser().read_text(encoding="utf-8")
    support = {}
    for entry in args.support:
        if "=" not in entry:
            raise DomainError("Support file must be formatted as RELATIVE_PATH=LOCAL_FILE.")
        rel, local = entry.split("=", 1)
        support[rel] = Path(local).expanduser().read_bytes()
    license_env = None
    if args.license_env_json:
        from spiceowl.hosts import load_profile
        license_env = load_profile(args.license_env_json)
    scheduler = {}
    if args.backend == "lsf":
        scheduler = {"queue": args.queue, "exclusive": args.exclusive}
        if args.project is not None:
            scheduler["project"] = args.project
        if args.job_group is not None:
            scheduler["job_group"] = args.job_group
    elif args.backend == "slurm":
        scheduler = {"partition": args.partition, "exclusive": args.exclusive}
        if args.account is not None:
            scheduler["account"] = args.account
        if args.qos is not None:
            scheduler["qos"] = args.qos
    limits = {
        "cpu_count": args.cpus,
        "memory_bytes": int(args.memory_gib * 2**30),
        "wall_seconds": args.wall_seconds,
        "license_queue_seconds": args.license_queue_seconds,
        "enforce_rlimit_as": args.enforce_rlimit_as,
    }
    recovery_policy = {
        "enabled": bool(args.enable_recovery),
        "max_recovery_attempts": args.max_recovery_attempts,
        "max_memory_bytes": int(round(max(float(args.max_memory_gib), float(args.memory_gib)) * 2**30)),
        "license_backoff_seconds": args.license_backoff_seconds,
        "candidate_host_ids": list(args.hosts) if args.hosts else [],
    }
    return {
        "run_key": run_key,
        "netlist_text": netlist_text,
        "host_id": host_id,
        "host_ids": args.hosts,
        "scan_hosts": args.scan_hosts,
        "backend": args.backend,
        "simulator": args.simulator,
        "expected_version": args.expected_version,
        "pin_version": not args.no_pin_version,
        "support_files": support or None,
        "limits": limits,
        "scheduler": scheduler or None,
        "output_format": args.output_format,
        "include_dirs": args.include_dir or None,
        "remote_python": args.remote_python,
        "remote_root": args.remote_root,
        "license_environment": license_env,
        "source_commit": args.source_commit,
        "recovery_policy": recovery_policy,
    }


def _prompt_with_default(label: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    raw = input(f"{label}{suffix}: ").strip()
    return raw or default


def _prompt_yes_no(label: str, *, default: bool = False) -> bool:
    hint = "Y/n" if default else "y/N"
    raw = input(f"{label} [{hint}]: ").strip().lower()
    if not raw:
        return default
    return raw in ("y", "yes", "1", "true")


def _run_interactive_init(env: dict, app, dm, *, default_simulator: str, default_backend: str) -> dict:
    """Interactive terminal onboarding for pure-CLI users without touching any web UI."""
    extras: dict = {}
    aliases = env.get("ssh_aliases") or []
    print("\n--- Interactive CLI Setup (press Enter to accept defaults or skip) ---")
    if aliases:
        print("Detected ~/.ssh/config aliases:")
        for idx, item in enumerate(aliases[:12], start=1):
            host_hint = f" ({item['user']}@{item['hostname']})" if item.get("hostname") and item.get("user") else (
                f" ({item['hostname']})" if item.get("hostname") else ""
            )
            print(f"  {idx}. {item['alias']}{host_hint}")
    try:
        choice = input("Select alias number or type SSH alias to register (Enter to skip): ").strip()
    except EOFError:
        return extras
    if not choice:
        return extras

    selected_alias = None
    if choice.isdigit():
        idx = int(choice) - 1
        if 0 <= idx < len(aliases[:12]):
            selected_alias = aliases[idx]
            ssh_target = str(selected_alias["alias"])
        else:
            raise DomainError(f"Alias index {choice} is out of range.")
    else:
        ssh_target = choice
        selected_alias = next((a for a in aliases if a.get("alias") == choice), None)

    default_host_id = re.sub(r"[^A-Za-z0-9._-]+", "-", ssh_target).strip(".-_") or "eda-host"
    default_expected_host = str((selected_alias or {}).get("hostname") or ssh_target).split(".")[0]
    default_expected_user = str((selected_alias or {}).get("user") or getpass.getuser())

    try:
        host_id = _prompt_with_default("Stable host ID", default_host_id)
        label = _prompt_with_default("Display label", host_id)
        expected_host = _prompt_with_default("Expected remote hostname (`hostname`)", default_expected_host)
        expected_user = _prompt_with_default("Expected remote username (`id -un`)", default_expected_user)
        simulator = _prompt_with_default("Primary simulator (spectre/ngspice)", default_simulator).lower()
        if simulator not in ("spectre", "ngspice"):
            raise DomainError("Simulator must be 'spectre' or 'ngspice'.")
        sim_path = _prompt_with_default("Optional remote simulator absolute path (Enter for default)", "")
        do_probe = _prompt_yes_no("Probe SSH connectivity now?", default=True)
        do_smoke = _prompt_yes_no("Freeze a zero-PDK RC smoke test locally?", default=False)
    except EOFError:
        return extras

    from spiceowl.onboarding_wizard import prepare_first_simulation, quick_register_eda_host
    host, created = quick_register_eda_host(
        app.hosts,
        host_id=host_id,
        label=label,
        ssh_target=ssh_target,
        expected_host=expected_host,
        expected_user=expected_user,
        simulator=simulator,
        simulator_executable=sim_path or None,
    )
    probe_res = app.hosts.probe(host["host_id"]) if do_probe else None
    extras["registered_host"] = {
        "host": app.hosts.inspect(host["host_id"]),
        "created": created,
        "probe": probe_res,
    }
    if do_smoke:
        extras["first_simulation"] = prepare_first_simulation(
            dm,
            host_id=host["host_id"],
            simulator=simulator,
            backend=default_backend,
        )
    return extras


def parser():
    result = argparse.ArgumentParser(prog="spiceowl", description="Simulation engine SDK/CLI with standalone Codex and embedded CircuitGit Agent modes.")
    result.add_argument("--version", action="version", version=f"SpiceOwl {__version__}")
    default = default_state_dir("spiceowl")
    result.add_argument("--data-dir", default=str(default), help="Local persistent state directory (put before the command).")
    commands = result.add_subparsers(dest="command", required=True)
    from spiceowl.library_check import add_check_parser
    add_check_parser(commands)
    serve = commands.add_parser("serve", help="Open the standalone Codex/engine console, or explicitly select CircuitGit embedding.")
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument('--agent-mode', choices=('standalone', 'embedded_in_circuitgit'), default='standalone',
                       help='Standalone owns one explicitly connected Codex window; embedded starts no Agent.')
    serve.add_argument('--codex-executable', help='Operator-selected local Codex executable; otherwise resolve codex on PATH at Connect.')
    serve.add_argument('--codex-model', help='Optional explicit native model; no provider/model fallback.')
    serve.add_argument('--acp-command', help='Optional operator-configured custom ACP Agent command (also configurable via SPICEOWL_ACP_COMMAND).')
    serve.add_argument('--pdk-lut', help='Operator-selected existing private PDK SQLite LUT for read-only Agent queries.')
    serve.add_argument('--circuitgit-client-config', help='Explicit existing CircuitGit client.json; reuse its Service and human review.')
    serve.add_argument('--circuitgit-sdk-path', help='Explicit parent of ic_gateway when it is not installed in this Python environment.')
    serve.add_argument("--demo", action="store_true", help="Idempotently add synthetic demo data.")
    serve.add_argument("--live-client-config", help="Private CircuitGit simulation client configuration; enables a separate real simulation panel.")
    serve.add_argument("--enable-direct-exec", action="store_true", help="Expose standalone SSH Direct / LSF / Slurm execution tools to the local Codex window (still requires human tool approval).")
    serve.add_argument("--allowed-origin", action="append", default=None, help="Additional allowed web origin(s) for CORS/token requests (repeatable).")
    serve.add_argument("--frame-ancestor", action="append", default=None, help="Explicit parent origin(s) permitted to embed the SpiceOwl UI in an iframe (repeatable).")
    serve.add_argument("--library-workspace", help="Explicit local Git circuit library workspace root (also configurable via SPICEOWL_LIBRARY_WORKSPACE).")
    serve.add_argument("--headless", action="store_true", help="Run silently as the local Connector for https://spiceowl-dev.github.io/spiceowl/ without promoting a second local web UI.")
    srv_cmd = commands.add_parser("server", help="Run or manage the persistent, authenticated SpiceOwl remote server (equivalent to spiceowl-server).")
    srv_cmd.add_argument("server_args", nargs=argparse.REMAINDER, help="Arguments passed to spiceowl-server (e.g. start, passwd, stop, status, logs, code, --local-only).")
    open_cmd = commands.add_parser("open", help="One-command thin client: pass a server connect code (spwlink1_...), profile name, or --target + --token/--password (port auto-derived from username).")
    open_cmd.add_argument("name", nargs="?", default=None, help="Connect code (spwlink1_...), URL, or saved profile name (optional; defaults to remembered server).")
    open_cmd.add_argument("--port", type=int, default=None, help="Optional explicit remote port (normally auto-derived from username).")
    open_cmd.add_argument("--token", "--password", dest="token", default=None, help="Login password, 8-char short pairing code (XXXX-XXXX), or spw_... API token.")
    open_cmd.add_argument("--target", default=None, help="Optional SSH target user@host (auto-inferred from connect code or ~/.ssh/config).")
    open_cmd.add_argument("--jump", default=None, help="Optional jump host user@jump_ip (remembered automatically for future servers; 'none' for direct).")
    open_cmd.add_argument("--legacy-rsa", action="store_true", default=None, help="Force ssh-rsa compatibility (normally auto-detected automatically).")
    open_cmd.add_argument("--no-browser", action="store_true", help="Keep tunnel open without launching a browser window.")
    rem_cmd = commands.add_parser("remote", help="Lightweight thin CLI client: manage remote SpiceOwl Server profiles, cache /api/v1/discovery, and call standard APIs.")
    rem_sub = rem_cmd.add_subparsers(dest="rem_action", required=True)
    r_add = rem_sub.add_parser("add", help="Save a remote SpiceOwl Server profile (accepts a spwlink1_... connect code, or --target; port auto-derived from username).")
    r_add.add_argument("name", nargs="?", default=None, help="Profile name OR a spwlink1_... connect code (name auto-inferred when omitted).")
    r_add.add_argument("--code", default=None, help="One-line server connect code (spwlink1_...) printed by spiceowl-server.")
    r_add.add_argument("--url", default=None, help="Direct http(s):// URL if reachable without SSH.")
    r_add.add_argument("--target", default=None, help="SSH target user@host (optional when using --code or updating an existing profile).")
    r_add.add_argument("--jump", default=None, help="Optional SSH jump host (e.g. user@101.6.x.x); remembered automatically for next time.")
    r_add.add_argument("--tunnel-mode", choices=("jump_direct", "proxy_jump", "direct_ssh"), default=None)
    r_add.add_argument("--port", type=int, default=None, help="Optional explicit remote port (default: auto per-user port).")
    r_add.add_argument("--token", default=None, help="Persistent spw_... login token.")
    r_add.add_argument("--legacy-rsa", action="store_true", default=None, help="Optional: enable HostKeyAlgorithms=+ssh-rsa (also auto-detected on open).")
    r_list = rem_sub.add_parser("list", help="List saved remote server profiles and cached API counts.")
    r_list.add_argument("--table", "--human", dest="table", action="store_true", help="Print a human-readable terminal table instead of JSON.")
    r_rm = rem_sub.add_parser("remove", help="Remove a saved remote server profile.")
    r_rm.add_argument("name")
    r_open = rem_sub.add_parser("open", help="Open SSH tunnel + auto-login browser for a saved remote server or connect code.")
    r_open.add_argument("name", nargs="?", default=None)
    r_open.add_argument("--port", type=int, default=None)
    r_open.add_argument("--token", "--password", dest="token", default=None)
    r_open.add_argument("--target", default=None)
    r_open.add_argument("--jump", default=None)
    r_open.add_argument("--legacy-rsa", action="store_true", default=None)
    r_open.add_argument("--no-browser", action="store_true")
    r_disc = rem_sub.add_parser("discovery", help="Fetch and cache /api/v1/discovery API list from a connected remote server.")
    r_disc.add_argument("name", nargs="?", default=None)
    r_api = rem_sub.add_parser("api", help="Call a standard HTTP JSON endpoint on a remote SpiceOwl Server (for scripts & local AI agents).")
    r_api.add_argument("method", help="HTTP method: GET, POST, PATCH, DELETE.")
    r_api.add_argument("path", help="API path (e.g. /api/direct/runs or /api/v1/discovery).")
    r_api.add_argument("--server", dest="name", default=None, help="Saved remote server profile name.")
    r_api.add_argument("--json", dest="body_json", default=None, help="Optional JSON object body for POST/PATCH.")
    conn_cmd = commands.add_parser("connector", help="Install, wake, or check the headless local SpiceOwl Connector (spiceowl://) for the official github.io web app.")
    conn_sub = conn_cmd.add_subparsers(dest="conn_action", required=True)
    c_inst = conn_sub.add_parser("install", help="One-time user-level registration of spiceowl:// protocol and optional background autostart (no admin needed).")
    c_inst.add_argument("--port", type=int, default=8765)
    c_inst.add_argument("--no-autostart", action="store_true", help="Register spiceowl:// on-demand wake only without login autostart.")
    c_inst.add_argument("--no-start-now", action="store_true", help="Do not start the background connector immediately after installing.")
    c_inst.add_argument("--restart", action="store_true", help="Restart any existing headless Connector so newly installed updates take effect immediately.")
    conn_sub.add_parser("uninstall", help="Remove user-level spiceowl:// registration and autostart.")
    c_start = conn_sub.add_parser("start", help="Ensure the headless local Connector is running in the background.")
    c_start.add_argument("--port", type=int, default=8765)
    c_start.add_argument("--restart", action="store_true", help="Restart any existing headless Connector on this port.")
    c_stop = conn_sub.add_parser("stop", help="Stop the background headless local Connector on this port.")
    c_stop.add_argument("--port", type=int, default=8765)
    c_stat = conn_sub.add_parser("status", help="Check whether the local Connector is reachable on 127.0.0.1:<port>/health.")
    c_stat.add_argument("--port", type=int, default=8765)
    c_uri = conn_sub.add_parser("handle-uri", help="Handle an OS-dispatched spiceowl:// URI.")
    c_uri.add_argument("uri")
    c_uri.add_argument("--port", type=int, default=8765)
    commands.add_parser("demo", help="Create the synthetic demo workspace.")
    init_cmd = commands.add_parser("init", help="Cross-platform quickstart wizard: check local OS/SSH, bootstrap vivid demos, or register & prepare your first EDA simulation.")
    init_cmd.add_argument("--check", action="store_true", help="Inspect local OS, OpenSSH, ~/.ssh/config aliases, and workspace readiness.")
    init_cmd.add_argument("--demo", action="store_true", help="Bootstrap the full vivid offline demo workspace (overview + 500-cycle PSF Binary + 27-corner PVT + 40-sample MC + Agent Eval).")
    init_cmd.add_argument("--host-id", help="Register an EDA server with this stable host ID.")
    init_cmd.add_argument("--label", help="Display label for the EDA server.")
    init_cmd.add_argument("--ssh-target", help="Existing OpenSSH alias from ~/.ssh/config (e.g. eda-sim).")
    init_cmd.add_argument("--expected-host", help="Exact remote hostname returned by 'hostname'.")
    init_cmd.add_argument("--expected-user", help="Exact remote username returned by 'id -un'.")
    init_cmd.add_argument("--simulator", choices=("spectre", "ngspice"), default="spectre")
    init_cmd.add_argument("--simulator-path", help="Remote absolute path to spectre or ngspice executable.")
    init_cmd.add_argument("--probe", action="store_true", help="Actively verify SSH connectivity and simulator version right after registering.")
    init_cmd.add_argument("--prepare-smoke", action="store_true", help="Freeze a zero-PDK RC smoke simulation targeting the registered EDA host.")
    init_cmd.add_argument("--backend", choices=("ssh_direct", "lsf", "slurm"), default="ssh_direct")
    init_cmd.add_argument("--queue", help="LSF queue name (if --backend lsf).")
    init_cmd.add_argument("--partition", help="Slurm partition name (if --backend slurm).")
    init_cmd.add_argument("--json", action="store_true", help="Print structured JSON output.")
    init_cmd.add_argument("-i", "--interactive", action="store_true", help="Run the interactive terminal onboarding wizard.")
    init_cmd.add_argument("--no-interactive", action="store_true", help="Skip interactive prompts even when stdin is a TTY.")
    na_cmd = commands.add_parser("next-action", help="Evaluate an experiment/run snapshot JSON with the deterministic next-action orchestrator.")
    na_cmd.add_argument("--state-json", required=True, help="JSON file describing experiment/dependencies/plan/run/measurement state.")
    ev_cmd = commands.add_parser("eval-agent", help="Run the frozen 10-case Agent end-to-end evaluation benchmark.")
    ev_cmd.add_argument("--baseline", choices=("deterministic", "weak_naive", "compare"), default="compare")
    ev_cmd.add_argument("--repeats", type=int, default=1)
    ev_cmd.add_argument("--markdown", action="store_true", help="Print the human-readable Markdown scorecard.")
    direct = commands.add_parser("direct", help="Run simulations directly over SSH, LSF, or Slurm without a CircuitGit gateway.")
    direct_actions = direct.add_subparsers(dest="action", required=True)
    d_prep = direct_actions.add_parser("prepare", help="Freeze netlist, support files, and host/scheduler plan locally without launching.")
    _add_direct_prepare_arguments(d_prep, require_run_key=True)
    d_run = direct_actions.add_parser("run", help="One-command CLI flow: prepare, stage, launch, watch, collect, and print the 5D simulation summary.")
    _add_direct_prepare_arguments(d_run, require_run_key=False)
    d_run.add_argument("--interval", type=float, default=5.0, help="Polling interval in seconds while watching (default: 5).")
    d_run.add_argument("--max-wait", type=float, default=600.0, help="Maximum watch time in seconds before detaching cleanly (default: 600).")
    d_run.add_argument("--no-watch", action="store_true", help="Return right after launch without polling; remote job keeps running.")
    d_run.add_argument("--no-collect", action="store_true", help="Watch to terminal state without auto-collecting artifacts.")
    d_run.add_argument("--skip-resource-recheck", action="store_true", help="Skip pre-launch host headroom recheck.")
    d_run.add_argument("--json", action="store_true", help="Print structured JSON instead of a human summary.")
    d_runs = direct_actions.add_parser("runs", help="List locally recorded direct-execution runs.")
    d_runs.add_argument("--table", "--human", dest="table", action="store_true", help="Print a human-readable terminal table instead of JSON.")
    for name in ("inspect", "stage", "launch", "status", "cancel", "collect", "report", "watch", "recover"):
        cmd = direct_actions.add_parser(name, help={
            "inspect": "Read local run state without contacting the remote host.",
            "stage": "Write frozen inputs into the isolated remote run directory.",
            "launch": "Claim and dispatch at most one remote execution.",
            "status": "Query remote process or scheduler state without re-launching.",
            "cancel": "Cancel only the verified owned process group or scheduler job.",
            "collect": "Collect verified terminal artifacts and build the five-dimensional report.",
            "report": "Read the collected five-dimensional simulation report.",
            "watch": "Poll an existing run via RuntimeMonitor until terminal or --max-wait; Ctrl-C never cancels the remote job.",
            "recover": "Evaluate bounded M4 recovery policy and optionally spawn/launch a child attempt with a saved recovery report.",
        }[name])
        cmd.add_argument("run_id")
        if name == "launch":
            cmd.add_argument("--skip-resource-recheck", action="store_true", help="Skip pre-launch host headroom recheck.")
        elif name == "cancel":
            cmd.add_argument("--action-key", help="Explicit stable cancel action key.")
        elif name == "report":
            cmd.add_argument("--human", "--summary", dest="human", action="store_true", help="Print a human-readable 5D engineering verdict summary instead of JSON.")
        elif name == "watch":
            cmd.add_argument("--interval", type=float, default=15.0)
            cmd.add_argument("--max-wait", type=float, default=600.0)
            cmd.add_argument("--allow-collect", action="store_true", help="Collect terminal artifacts automatically once confirmed terminal.")
        elif name == "recover":
            cmd.add_argument("--dry-run", action="store_true", help="Evaluate policy and create child plan without staging or launching.")
    d_lookup = direct_actions.add_parser("lookup", help="Look up a direct submission key locally without replaying.")
    d_lookup.add_argument("--key", required=True)
    d_rec_list = direct_actions.add_parser("recovery-reports", help="Search and list persisted bounded recovery reports.")
    d_rec_list.add_argument("--query", help="Filter by run ID, host, failure class, or summary.")
    d_rec_list.add_argument("--outcome", choices=("recovered", "in_progress", "exhausted", "not_recoverable", "policy_disabled", "completed_first_try"))
    d_rec_get = direct_actions.add_parser("recovery-report", help="Read one persisted recovery report by root or child run ID.")
    d_rec_get.add_argument("run_id")
    d_rec_get.add_argument("--markdown", action="store_true", help="Print the human-readable Markdown report.")
    d_demo_wf = direct_actions.add_parser("demo-waveform", help="Create a synthetic multi-cycle PSF Binary demo run with a hidden glitch for offline inspection.")
    d_demo_wf.add_argument("--run-id", default="demo-psfbin-500c")
    d_demo_wf.add_argument("--cycles", type=int, default=500)
    d_demo_wf.add_argument("--glitch-cycle", type=int, default=317)
    d_wf = direct_actions.add_parser("waveforms", help="List indexed waveform datasets (PSF Binary / PSFXL / ASCII) for a direct run.")
    d_wf.add_argument("run_id")
    d_wf.add_argument("--refresh-remote", action="store_true", help="Actively re-index results.raw in place on the remote host.")
    d_wfq = direct_actions.add_parser("waveform-query", help="Query a waveform window (Min-Max envelope preview or automatic exact_window).")
    d_wfq.add_argument("run_id")
    d_wfq.add_argument("--dataset", required=True, help="Dataset relative path inside results.raw (e.g. tran.tran.tran).")
    d_wfq.add_argument("--signals", nargs="+", required=True, help="One or more signal names to extract.")
    d_wfq.add_argument("--x-min", type=float)
    d_wfq.add_argument("--x-max", type=float)
    d_wfq.add_argument("--max-points", type=int, default=2000)
    d_wfq.add_argument("--exact", action="store_true", help="Require 100%% lossless exact samples (refuses downsampling).")
    d_wfc = direct_actions.add_parser("waveform-cycles", help="Run Cycle Slicer, per-cycle trend metrics, worst-case detection, and cycle overlay.")
    d_wfc.add_argument("run_id")
    d_wfc.add_argument("--dataset", required=True)
    d_wfc.add_argument("--signals", nargs="+", required=True)
    d_wfc.add_argument("--period", type=float, help="Fixed cycle period in sweep units.")
    d_wfc.add_argument("--clock", help="Clock signal name for edge-based cycle slicing.")
    d_wfc.add_argument("--threshold", type=float, help="Optional clock crossing threshold (defaults to midpoint).")
    d_wfc.add_argument("--edge", choices=("rising", "falling"), default="rising")
    d_wfc.add_argument("--t-start", type=float)
    d_wfc.add_argument("--t-end", type=float)
    d_wfc.add_argument("--worst-metric", choices=("peak_to_peak", "max_value", "min_value", "overshoot", "period_deviation"), default="peak_to_peak")
    d_wfc.add_argument("--worst-signal", help="Signal scored for worst-case cycle detection (defaults to first signal).")
    d_wfc.add_argument("--cycle-index", type=int, help="Optional 0-based cycle index to drill down into.")
    d_wfc.add_argument("--context-cycles", type=int, default=0)
    d_wfc.add_argument("--overlay-cycles", type=int, default=10)
    d_wfc.add_argument("--max-points-per-cycle", type=int, default=2000)
    d_batches = direct_actions.add_parser("batches", help="List persisted PVT / Corner / Monte Carlo batch experiments.")
    d_batches.add_argument("--table", "--human", dest="table", action="store_true", help="Print a human-readable terminal table instead of JSON.")
    d_bdemo = direct_actions.add_parser("batch-demo", help="Create a synthetic 27-corner PVT or 40-sample Monte Carlo demo batch.")
    d_bdemo.add_argument("--kind", choices=("pvt", "monte_carlo"), default="pvt")
    d_bdemo.add_argument("--batch-id", help="Optional custom demo batch ID.")
    d_bprep = direct_actions.add_parser("batch-prepare", help="Freeze a PVT / Corner / Monte Carlo batch matrix locally without launching.")
    d_bprep.add_argument("--batch-id", required=True)
    d_bprep.add_argument("--netlist", required=True, help="Local netlist template file.")
    d_bprep.add_argument("--kind", choices=("pvt", "monte_carlo", "pvt_mc"), default="pvt")
    d_bprep.add_argument("--title", help="Optional human-readable batch title.")
    d_bprep.add_argument("--corners", nargs="+", default=["tt"], help="Process corners (e.g. tt ss ff).")
    d_bprep.add_argument("--voltages", nargs="+", type=float, default=[1.2], help="Supply voltages (e.g. 1.08 1.20 1.32).")
    d_bprep.add_argument("--temps", nargs="+", type=float, default=[27.0], help="Temperatures in degC (e.g. -40 27 125).")
    d_bprep.add_argument("--voltage-param", default="vdd")
    d_bprep.add_argument("--mc-samples", type=int, default=0)
    d_bprep.add_argument("--mc-base-seed", type=int, default=1001)
    d_bprep.add_argument("--mc-variation", choices=("all", "mismatch", "process"), default="all")
    d_bprep.add_argument("--specs-json", help="Optional JSON file containing acceptance spec list.")
    d_bprep.add_argument("--max-concurrency", type=int, default=4)
    d_bprep.add_argument("--host", help="Explicit registered host ID.")
    d_bprep.add_argument("--hosts", nargs="+", help="Registered host pool IDs.")
    d_bprep.add_argument("--backend", choices=("ssh_direct", "lsf", "slurm"), default="ssh_direct")
    d_bprep.add_argument("--simulator", choices=("spectre", "ngspice"), default="spectre")
    d_bprep.add_argument("--output-format", choices=("psfascii", "psfbin", "psfxl"), default="psfbin")
    d_bprep.add_argument("--cpus", type=int, default=1)
    d_bprep.add_argument("--memory-gib", type=float, default=4.0)
    d_bprep.add_argument("--wall-seconds", type=int, default=3600)
    d_bprep.add_argument("--queue", help="LSF queue name.")
    d_bprep.add_argument("--partition", help="Slurm partition name.")
    d_bprep.add_argument("--remote-python", default="/usr/bin/python3")
    d_bprep.add_argument("--remote-root", default=".spiceowl-runs")
    for bcmd, bhelp in (
        ("batch-inspect", "Read persisted PVT / MC batch summary and case states."),
        ("batch-dispatch", "Stage and launch pending batch cases up to max_concurrency."),
        ("batch-refresh", "Poll active cases, collect terminal artifacts, and update batch summary."),
        ("batch-cancel", "Cancel active cases and block queued cases in a batch."),
        ("batch-report", "Print batch report as JSON, --markdown, or --csv."),
    ):
        bp = direct_actions.add_parser(bcmd, help=bhelp)
        bp.add_argument("batch_id")
        if bcmd == "batch-dispatch":
            bp.add_argument("--limit", type=int)
            bp.add_argument("--skip-resource-recheck", action="store_true")
        elif bcmd == "batch-refresh":
            bp.add_argument("--no-auto-collect", action="store_true")
            bp.add_argument("--dispatch-more", action="store_true")
            bp.add_argument("--skip-resource-recheck", action="store_true")
        elif bcmd == "batch-report":
            bp.add_argument("--markdown", action="store_true")
            bp.add_argument("--csv", action="store_true")
    live = commands.add_parser("live", help="Use the configured real CircuitGit Runner with an explicitly bound project.")
    live.add_argument("--client-config", required=True, help="Private spiceowl.live-client.v1 JSON file.")
    live_actions = live.add_subparsers(dest="action", required=True)
    for name in ("runtime", "scan", "submit", "status", "collect", "watch", "unwatch", "lookup"):
        command = live_actions.add_parser(name, help={
            "runtime": "Read stored real simulation and pool observations.",
            "scan": "Explicitly scan the configured simulation host pool.",
            "submit": "Submit exact configured inputs through CircuitGit's existing Runner.",
            "status": "Observe one exact real run.",
            "collect": "Collect one exact run through the existing Runner.",
            "watch": "Enable background observation of one exact run.",
            "unwatch": "Stop background observation without cancelling the simulation.",
            "lookup": "Read the original submission key mapping; never replay a request.",
        }[name])
        if name == "lookup":
            command.add_argument("--key", required=True)
            continue
        command.add_argument("--project", help="Must match the configured project; defaults to that binding.")
        if name not in ("runtime", "scan"):
            command.add_argument("--configuration", required=True)
            command.add_argument("--source-commit", required=True)
        if name in ("status", "collect", "watch", "unwatch"):
            command.add_argument("--run-id", required=True)
        if name in ("submit", "collect"):
            command.add_argument("--key", help="Stable request key; omitted keys are privately persisted before sending.")
    workflow = commands.add_parser("workflow", help="Run a registered deterministic experiment through CircuitGit's existing Runner.")
    workflow.add_argument("--client-config", required=True, help="Private spiceowl.live-client.v1 JSON file.")
    workflow_actions = workflow.add_subparsers(dest="action", required=True)
    for name in ("prepare", "run", "inspect", "execute", "lookup"):
        command = workflow_actions.add_parser(name, help={
            "prepare": "Freeze registered source and recipe with a remote dependency audit; report missing conditions.",
            "run": "Submit one prepared plan with its fixed experiment key.",
            "inspect": "Observe one job and automatically collect terminal artifacts through the Runner.",
            "execute": "Prepare, run and inspect one experiment until completion, uncertainty or timeout.",
            "lookup": "Read the original submission mapping without clearing an uncertain request.",
        }[name])
        if name in ("prepare", "execute"):
            command.add_argument("--recipe", required=True)
            command.add_argument("--source-commit", required=True)
        elif name == "run":
            command.add_argument("--plan-id", required=True)
        elif name == "inspect":
            command.add_argument("--job-id", required=True)
        else:
            command.add_argument("--key", required=True)
        if name == "execute":
            command.add_argument("--timeout", type=float, default=600.0, help="Total waiting deadline in seconds; original IDs are returned on timeout.")
            command.add_argument("--poll-seconds", type=float, default=3.0)
    commands.add_parser("status", help="Print locally stored connection/run/session records as JSON.")
    commands.add_parser("mcp", help="Retired launcher; use CircuitGit's Codex tool bridge or 'spiceowl read'.",
                        description="Agent tools belong to CircuitGit's Codex channel. This command starts no MCP server; use 'spiceowl read' for local SDK projections.")
    reads = commands.add_parser("read", help="Read bounded stored SDK views without an Agent or MCP server.").add_subparsers(dest="action", required=True)
    for name in ("status", "runs", "run", "connections", "hosts", "ic-gateways", "ic-runs", "ic-run"):
        command = reads.add_parser(name)
        if name in ("ic-runs", "ic-run"):
            command.add_argument("gateway_id")
        if name in ("run", "ic-run"):
            command.add_argument("run_id")
    ic = commands.add_parser("ic", help="Read saved IC Workbench tasks through a registered local gateway.").add_subparsers(dest="action", required=True)
    ic.add_parser("list", help="List registered gateways without a network request.")
    ic.add_parser("register", help="Save an explicit private gateway profile; no network request.").add_argument("--file", required=True)
    for action in ("sync", "runs", "inspect", "lookup"):
        command = ic.add_parser(action, help={
            "sync": "Read a stored gateway snapshot; never probes SSH or the simulator.",
            "runs": "List locally cached IC runs.",
            "inspect": "Read one locally cached IC run.",
            "lookup": "Look up an existing submission key without submitting anything.",
        }[action])
        command.add_argument("gateway_id")
        if action == "inspect":
            command.add_argument("run_id")
        elif action == "lookup":
            command.add_argument("submission_key")
    hosts = commands.add_parser("hosts", help="Register private SSH profiles and explicitly probe connectivity.").add_subparsers(dest="action", required=True)
    h_list = hosts.add_parser("list", help="List stored metadata; no network requests.")
    h_list.add_argument("--table", "--human", dest="table", action="store_true", help="Print a human-readable terminal table instead of JSON.")
    host_add = hosts.add_parser("add", help="Import a private JSON profile; no network requests.")
    host_add.add_argument("--file", required=True)
    pool = hosts.add_parser("import-pool", help="Register named hosts using an existing SSH route template; no network calls.")
    pool.add_argument("--template", required=True)
    pool.add_argument("--names", nargs="+", required=True)
    scan = hosts.add_parser("scan", help="Explicitly check selected hosts and their resources (two hosts at a time).")
    scan.add_argument("--hosts", nargs="+")
    scan.add_argument("--table", "--human", dest="table", action="store_true", help="Print a human-readable terminal table instead of JSON.")
    resources = hosts.add_parser("resources", help="Read one host's current aggregate Linux resources.")
    resources.add_argument("host_id")
    resources.add_argument("--table", "--human", dest="table", action="store_true", help="Print a human-readable summary instead of JSON.")
    recommend = hosts.add_parser("recommend", help="Evaluate stored resource snapshots; no network calls or reservation.")
    recommend.add_argument("--cpus", type=int, required=True)
    recommend.add_argument("--memory-gib", type=float, required=True)
    recommend.add_argument("--simulator", choices=("spectre", "ngspice"), default="spectre")
    recommend.add_argument("--table", "--human", dest="table", action="store_true", help="Print a human-readable summary instead of JSON.")
    for name in ("inspect", "probe"):
        command = hosts.add_parser(name, help="Read stored profile." if name == "inspect" else "Check SSH identity and tool versions. Does not start a simulation.")
        command.add_argument("host_id")
    agents = commands.add_parser("agents", help="Inspect legacy agent metadata; new conversations use CircuitGit.",
        description="Legacy list/inspect remain available. Add/probe/ask are retired; use CircuitGit's Codex conversation and existing authentication.").add_subparsers(dest="action", required=True)
    agents.add_parser("list", help="List saved legacy metadata without launching a runtime.")
    agent_add = agents.add_parser("add", help="Retired; configure the Agent in CircuitGit.")
    agent_add.add_argument("--file", required=True)
    for name in ("inspect", "probe", "ask"):
        command = agents.add_parser(name, help="Read saved legacy metadata." if name == "inspect" else "Retired; use CircuitGit's Codex channel.")
        command.add_argument("agent_id")
        if name == "ask":
            command.add_argument("--question", required=True)
            command.add_argument("--request-key", default=None)
    questions = commands.add_parser("questions", help="Read saved legacy Q&A history; does not resume requests.").add_subparsers(dest="action", required=True)
    questions.add_parser("list")
    questions.add_parser("inspect").add_argument("qa_id")
    execution = commands.add_parser("execution").add_subparsers(dest="action", required=True)
    plan = execution.add_parser("plan", help="Prepare a placement/native-origin plan; does not submit a simulation.")
    plan.add_argument("--file", required=True)
    connections = commands.add_parser("connections").add_subparsers(dest="action", required=True)
    connections.add_parser("list")
    add = connections.add_parser("add")
    add.add_argument("--label", required=True)
    add.add_argument("--kind", choices=("agent", "model"), required=True)
    add.add_argument("--scenario", choices=("success", "inference_denied", "disconnect", "permission_denied"), default="success")
    for name in ("inspect", "disable", "enable", "remove", "probe"):
        command = connections.add_parser(name)
        command.add_argument("connection_id")
        if name == "probe":
            command.add_argument("--level", choices=("transport", "auth", "models"), default="models")
    runs = commands.add_parser("runs").add_subparsers(dest="action", required=True)
    runs.add_parser("list")
    advance = runs.add_parser("advance")
    advance.add_argument("run_id")
    diagnose = commands.add_parser("diagnose")
    diagnose.add_argument("run_id")
    diagnose.add_argument("--connection", required=True)
    diagnose.add_argument("--question", default="Explain the current evidence and the next read-only check.")
    diagnose.add_argument("--request-key", default=None)
    session = commands.add_parser("session")
    session.add_argument("session_id")
    session.add_argument("--after", type=int, default=0)
    return result


def _ensure_utf8_console_stdio() -> None:
    """Prevent UnicodeEncodeError on Chinese Windows (cp936/GBK) consoles when printing UTF-8/emoji."""
    for stream in (sys.stdout, sys.stderr):
        if stream is None:
            continue
        reconf = getattr(stream, "reconfigure", None)
        if callable(reconf):
            try:
                reconf(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


def output(value):
    text = json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False)
    if sys.stdout is None:
        return
    try:
        print(text)
    except UnicodeEncodeError:
        buf = getattr(sys.stdout, "buffer", None)
        if buf is not None:
            buf.write((text + "\n").encode("utf-8", errors="replace"))
            buf.flush()
        else:
            print(json.dumps(value, indent=2, ensure_ascii=True, allow_nan=False))


def main(argv=None):
    _ensure_utf8_console_stdio()
    args = parser().parse_args(argv)
    try:
        if args.command == "check":
            from spiceowl.library_check import cli_check
            return cli_check(args)
        if args.command == "server":
            from spiceowl.server_cli import main as server_main
            forwarded = list(args.server_args or [])
            if args.data_dir and "--data-dir" not in forwarded:
                forwarded = ["--data-dir", str(args.data_dir), *forwarded]
            return server_main(forwarded)
        if args.command == "open":
            from spiceowl.remote_client import open_remote_server
            return open_remote_server(
                args.name,
                port=args.port,
                token=args.token,
                ssh_target=args.target,
                jump_host=args.jump,
                legacy_rsa=args.legacy_rsa,
                no_browser=bool(args.no_browser),
            )
        if args.command == "remote":
            from spiceowl.remote_client import (
                add_server_profile,
                call_remote_api,
                list_server_profiles,
                open_remote_server,
                remove_server_profile,
                resolve_profile,
                sync_discovery,
                _resolve_live_base_url,
            )
            if args.rem_action == "add":
                output(add_server_profile(
                    args.name,
                    connect_code=args.code,
                    url=args.url,
                    ssh_target=args.target,
                    jump_host=args.jump,
                    tunnel_mode=args.tunnel_mode,
                    remote_port=args.port,
                    token=args.token,
                    legacy_rsa=args.legacy_rsa,
                ))
                return 0
            if args.rem_action == "list":
                profs = list_server_profiles()
                if args.table:
                    print(format_remote_profiles_table(profs))
                else:
                    output(profs)
                return 0
            if args.rem_action == "remove":
                output(remove_server_profile(args.name))
                return 0
            if args.rem_action == "open":
                return open_remote_server(
                    args.name,
                    port=args.port,
                    token=args.token,
                    ssh_target=args.target,
                    jump_host=args.jump,
                    legacy_rsa=args.legacy_rsa,
                    no_browser=bool(args.no_browser),
                )
            if args.rem_action == "discovery":
                output(sync_discovery(args.name))
                return 0
            if args.rem_action == "api":
                prof = resolve_profile(args.name)
                base_url = _resolve_live_base_url(prof)
                body = json.loads(args.body_json) if args.body_json else None
                output(call_remote_api(base_url, args.method, args.path, token=prof.get("token"), body=body))
                return 0
            return 0
        if args.command == "next-action":
            from spiceowl.orchestrator import evaluate_next_action
            state = json.loads(Path(args.state_json).expanduser().read_text(encoding="utf-8"))
            output(evaluate_next_action(state))
            return 0
        if args.command == "eval-agent":
            from spiceowl.agent_eval import compare_baselines, render_eval_markdown, run_agent_eval
            if args.baseline == "compare":
                res = compare_baselines(repeats=args.repeats)
                if args.markdown:
                    print(res["markdown"])
                else:
                    output(res)
                return 0 if res["deterministic"]["strict_qualification_passed"] else 2
            res = run_agent_eval(baseline=args.baseline, repeats=args.repeats)
            if args.markdown:
                print(render_eval_markdown(res))
            else:
                output(res)
            return 0 if res["strict_qualification_passed"] else 2
        if args.command == "init":
            from spiceowl.batch import DirectBatchManager
            from spiceowl.direct import DirectExecutionManager
            from spiceowl.onboarding_wizard import (
                bootstrap_vivid_demo,
                diagnose_local_environment,
                prepare_first_simulation,
                quick_register_eda_host,
            )
            with Controller(args.data_dir, agent_mode="standalone") as app:
                dm = DirectExecutionManager(app.store.directory, hosts=app.hosts)
                bm = DirectBatchManager(app.store.directory, dm)
                result: dict = {"environment": diagnose_local_environment(
                    app.store.directory, hosts=app.hosts, direct_manager=dm, batch_manager=bm,
                )}
                has_explicit_action = any((
                    args.check,
                    args.demo,
                    args.host_id,
                    args.ssh_target,
                    args.prepare_smoke,
                    args.json,
                ))
                want_interactive = bool(args.interactive) or (
                    not args.no_interactive
                    and not has_explicit_action
                    and sys.stdin is not None
                    and bool(getattr(sys.stdin, "isatty", lambda: False)())
                )
                if args.demo:
                    result["demo"] = bootstrap_vivid_demo(app, dm, bm)
                if args.host_id or args.ssh_target:
                    if not all((args.host_id, args.ssh_target, args.expected_host, args.expected_user)):
                        raise DomainError("Registering an EDA host requires --host-id, --ssh-target, --expected-host, and --expected-user.")
                    host, created = quick_register_eda_host(
                        app.hosts,
                        host_id=args.host_id,
                        label=args.label or args.host_id,
                        ssh_target=args.ssh_target,
                        expected_host=args.expected_host,
                        expected_user=args.expected_user,
                        simulator=args.simulator,
                        simulator_executable=args.simulator_path,
                    )
                    probe_res = app.hosts.probe(host["host_id"]) if args.probe else None
                    result["registered_host"] = {"host": app.hosts.inspect(host["host_id"]), "created": created, "probe": probe_res}
                if args.prepare_smoke:
                    target_host = args.host_id or (app.hosts.list()[0]["host_id"] if app.hosts.list() else None)
                    if not target_host:
                        raise DomainError("Register an EDA host first (or pass --host-id) before --prepare-smoke.")
                    result["first_simulation"] = prepare_first_simulation(
                        dm,
                        host_id=target_host,
                        simulator=args.simulator,
                        backend=args.backend,
                        queue=args.queue,
                        partition=args.partition,
                    )
                if want_interactive and not (args.host_id or args.ssh_target):
                    env = result["environment"]
                    print(f"SpiceOwl {__version__} Quickstart ({env['platform']['system']} / Python {env['platform']['python']})")
                    print(f"Workspace: {env['platform']['data_dir']}")
                    print("-" * 64)
                    for chk in env["checks"]:
                        tag = {"ok": "[OK]", "warning": "[WARN]", "missing": "[MISS]"}.get(chk["status"], "[?]")
                        print(f"  {tag:6s} {chk['label']}: {chk['detail']}")
                    interactive_res = _run_interactive_init(
                        env,
                        app,
                        dm,
                        default_simulator=args.simulator,
                        default_backend=args.backend,
                    )
                    result.update(interactive_res)
                if args.json:
                    output(result)
                else:
                    env = result["environment"]
                    if not (want_interactive and not (args.host_id or args.ssh_target)):
                        print(f"SpiceOwl {__version__} Quickstart ({env['platform']['system']} / Python {env['platform']['python']})")
                        print(f"Workspace: {env['platform']['data_dir']}")
                        print("-" * 64)
                        for chk in env["checks"]:
                            tag = {"ok": "[OK]", "warning": "[WARN]", "missing": "[MISS]"}.get(chk["status"], "[?]")
                            print(f"  {tag:6s} {chk['label']}: {chk['detail']}")
                        if env["ssh_aliases"]:
                            names = ", ".join(a["alias"] for a in env["ssh_aliases"][:12])
                            print(f"\nDetected ~/.ssh/config aliases: {names}")
                    if "demo" in result:
                        print("\nVivid demo workspace bootstrapped:")
                        for st in result["demo"]["stations"]:
                            print(f"  {st['step']}. {st['title']} ({st['badge']}) -> {st['route']}")
                    if "registered_host" in result:
                        h = result["registered_host"]["host"]
                        probe_info = result["registered_host"].get("probe")
                        probe_tag = ""
                        if isinstance(probe_info, dict):
                            verified = bool((probe_info.get("identity") or {}).get("verified")) and not probe_info.get("error")
                            probe_tag = " [probe OK]" if verified else f" [probe warning: {(probe_info.get('error') or {}).get('message', 'check SSH')}]"
                        print(f"\nRegistered EDA host: {h['host_id']} (alias={h['ssh_target']}){probe_tag}")
                    if "first_simulation" in result:
                        fs = result["first_simulation"]["run"]
                        print(f"\nFirst smoke simulation frozen: {fs['run_id']} ({fs['simulator']} via {fs['backend']})")
                        print(f"  Next: spiceowl direct stage {fs['run_id']} && spiceowl direct launch {fs['run_id']}")
                    print("\nPure-CLI commands (no web UI required):")
                    print("  spiceowl hosts list --table")
                    print("  spiceowl direct run --netlist ./tb.scs --host <host_id>")
                    print("  spiceowl direct runs --table")
                    print("\nOptional local web console:")
                    print("  spiceowl serve")
            return 0
        if args.command == "direct":
            from spiceowl.direct import DirectExecutionManager
            manager = DirectExecutionManager(args.data_dir)
            if args.action == "prepare":
                prep_kwargs = _build_direct_prepare_kwargs(args, run_key=args.run_key, host_id=args.host)
                output(manager.prepare(**prep_kwargs))
            elif args.action == "run":
                chosen_host = args.host
                if not chosen_host and not args.hosts:
                    from spiceowl.hosts import HostRegistry
                    saved_hosts = HostRegistry(args.data_dir).list()
                    if len(saved_hosts) == 1:
                        chosen_host = saved_hosts[0]["host_id"]
                    elif not saved_hosts:
                        raise DomainError("No EDA host registered yet. Run 'spiceowl init' or pass --host <host_id>.")
                    else:
                        ids = ", ".join(h["host_id"] for h in saved_hosts[:10])
                        raise DomainError(f"Multiple EDA hosts are registered ({ids}); specify --host <host_id> or --hosts ...")
                run_key = args.run_key or _auto_run_key(args.netlist)
                prep_kwargs = _build_direct_prepare_kwargs(args, run_key=run_key, host_id=chosen_host)
                prepared = manager.prepare(**prep_kwargs)
                run_id = prepared["run_id"]
                staged = manager.stage(run_id)
                recheck = False if args.skip_resource_recheck else None
                launched = manager.launch(run_id, recheck_resources=recheck)
                payload: dict = {
                    "run_id": run_id,
                    "prepare": prepared,
                    "stage": staged,
                    "launch": launched,
                    "watched": False,
                    "detached": False,
                    "remote_cancelled": False,
                    "monitor": None,
                    "run": manager.read(run_id),
                    "report": None,
                }
                if launched.get("state") in ("launch_outcome_unknown", "reconcile_required", "job_setup_failed"):
                    if args.json:
                        output(payload)
                    else:
                        print(format_direct_run_summary(payload))
                    return 2
                if not args.no_watch:
                    payload["watched"] = True
                    monitor = manager.monitor(
                        interval_seconds=max(0.1, float(args.interval)),
                        max_backoff_seconds=max(float(args.interval), 300.0),
                    )
                    monitor.watch(run_id, allow_collect=not args.no_collect)
                    deadline = time.monotonic() + max(0.0, float(args.max_wait))
                    receipt = None
                    try:
                        while True:
                            receipt = monitor.poll_once(run_id)
                            if receipt["watch_state"] != "armed" or time.monotonic() >= deadline:
                                break
                            sleep_for = min(float(args.interval), max(0.0, deadline - time.monotonic()))
                            if sleep_for > 0:
                                time.sleep(sleep_for)
                    except KeyboardInterrupt:
                        payload["detached"] = True
                        receipt = monitor.snapshot(run_id)
                    payload["monitor"] = receipt
                    payload["run"] = manager.read(run_id)
                    if not args.no_collect:
                        try:
                            payload["report"] = manager.report(run_id)
                        except DomainError:
                            payload["report"] = None
                    if args.json:
                        output(payload)
                    else:
                        print(format_direct_run_summary(payload))
                    return 0 if (not payload["detached"] and receipt and receipt.get("watch_state") == "terminal") else 2
                if args.json:
                    output(payload)
                else:
                    print(format_direct_run_summary(payload))
                return 0
            elif args.action == "runs":
                runs_data = manager.list()
                if args.table:
                    print(format_direct_runs_table(runs_data))
                else:
                    output(runs_data)
            elif args.action == "inspect":
                output(manager.read(args.run_id))
            elif args.action == "lookup":
                output(manager.lookup_submission(args.key))
            elif args.action == "stage":
                output(manager.stage(args.run_id))
            elif args.action == "launch":
                recheck = False if args.skip_resource_recheck else None
                result = manager.launch(args.run_id, recheck_resources=recheck)
                output(result)
                return 2 if result.get("state") in ("launch_outcome_unknown", "reconcile_required", "job_setup_failed") else 0
            elif args.action == "status":
                result = manager.status(args.run_id)
                output(result)
                return 2 if result.get("status_transport") != "connected" else 0
            elif args.action == "cancel":
                result = manager.cancel(args.run_id, action_key=args.action_key)
                output(result)
                return 2 if result.get("outcome") not in ("confirmed", "already_terminal") else 0
            elif args.action == "collect":
                output(manager.collect(args.run_id))
            elif args.action == "report":
                rep = manager.report(args.run_id)
                if args.human:
                    print(format_direct_report(rep))
                else:
                    output(rep)
            elif args.action == "recover":
                res = manager.evaluate_and_recover(args.run_id, execute=not args.dry_run)
                output(res)
                return 0 if res["decision"].get("result") in ("allow", "already_recovered") else 2
            elif args.action == "recovery-reports":
                output({"reports": manager.list_recovery_reports(query=args.query, outcome=args.outcome)})
            elif args.action == "recovery-report":
                res = manager.get_recovery_report(args.run_id)
                if args.markdown:
                    print(res["markdown"])
                else:
                    output(res)
            elif args.action == "demo-waveform":
                run = manager.create_demo_waveform_run(
                    run_id=args.run_id, cycles=args.cycles, glitch_cycle=args.glitch_cycle,
                )
                output({"run": run, "waveforms": manager.waveform_index(run["run_id"], allow_remote=False)})
            elif args.action == "waveforms":
                output(manager.waveform_index(args.run_id, refresh_remote=args.refresh_remote))
            elif args.action == "waveform-query":
                output(manager.waveform_query(
                    args.run_id, args.dataset, args.signals,
                    x_min=args.x_min, x_max=args.x_max,
                    max_points=args.max_points, mode="exact" if args.exact else "auto",
                ))
            elif args.action == "waveform-cycles":
                output(manager.waveform_cycles(
                    args.run_id, args.dataset, args.signals,
                    period=args.period, clock_signal=args.clock,
                    threshold=args.threshold, edge=args.edge,
                    t_start=args.t_start, t_end=args.t_end,
                    worst_metric=args.worst_metric, worst_signal=args.worst_signal,
                    cycle_index=args.cycle_index, context_cycles=args.context_cycles,
                    overlay_cycles=args.overlay_cycles, max_points_per_cycle=args.max_points_per_cycle,
                ))
            elif args.action in ("batches", "batch-demo", "batch-prepare", "batch-inspect", "batch-dispatch", "batch-refresh", "batch-cancel", "batch-report"):
                from spiceowl.batch import DirectBatchManager
                bman = DirectBatchManager(manager.data_dir, manager)
                if args.action == "batches":
                    batches_data = bman.list()
                    if args.table:
                        print(format_batches_table(batches_data))
                    else:
                        output({"batches": batches_data})
                elif args.action == "batch-demo":
                    res = bman.create_demo_batch(kind=args.kind, batch_id=args.batch_id)
                    output({"batch": res["batch"], "summary": res["summary"]})
                elif args.action == "batch-prepare":
                    tpl = Path(args.netlist).read_text(encoding="utf-8")
                    specs = json.loads(Path(args.specs_json).read_text(encoding="utf-8")) if args.specs_json else None
                    limits = {
                        "cpu_count": args.cpus,
                        "memory_bytes": int(round(args.memory_gib * 2**30)),
                        "wall_seconds": args.wall_seconds,
                    }
                    scheduler = {}
                    if args.backend == "lsf" and args.queue:
                        scheduler["queue"] = args.queue
                    elif args.backend == "slurm" and args.partition:
                        scheduler["partition"] = args.partition
                    output(bman.prepare(
                        batch_id=args.batch_id,
                        netlist_template=tpl,
                        kind=args.kind,
                        title=args.title,
                        process_corners=args.corners,
                        voltages=args.voltages,
                        temperatures=args.temps,
                        voltage_param=args.voltage_param,
                        mc_samples=args.mc_samples,
                        mc_base_seed=args.mc_base_seed,
                        mc_variation=args.mc_variation,
                        specs=specs,
                        max_concurrency=args.max_concurrency,
                        host_id=args.host,
                        host_ids=args.hosts,
                        backend=args.backend,
                        simulator=args.simulator,
                        output_format=args.output_format,
                        limits=limits,
                        scheduler=scheduler or None,
                        remote_python=args.remote_python,
                        remote_root=args.remote_root,
                    ))
                elif args.action == "batch-inspect":
                    output(bman.build_summary(args.batch_id))
                elif args.action == "batch-dispatch":
                    recheck = False if args.skip_resource_recheck else None
                    output(bman.dispatch_next(args.batch_id, limit=args.limit, recheck_resources=recheck))
                elif args.action == "batch-refresh":
                    recheck = False if args.skip_resource_recheck else None
                    output(bman.refresh(
                        args.batch_id,
                        auto_collect=not args.no_auto_collect,
                        dispatch_more=args.dispatch_more,
                        recheck_resources=recheck,
                    ))
                elif args.action == "batch-cancel":
                    output(bman.cancel(args.batch_id))
                elif args.action == "batch-report":
                    rep = bman.report(args.batch_id)
                    if args.markdown:
                        print(rep["markdown"])
                    elif args.csv:
                        print(rep["csv"], end="")
                    else:
                        output(rep["summary"])
            elif args.action == "watch":
                monitor = manager.monitor(interval_seconds=args.interval, max_backoff_seconds=max(args.interval, 300.0))
                monitor.watch(args.run_id, allow_collect=args.allow_collect)
                deadline = time.monotonic() + max(0.0, args.max_wait)
                receipt = None
                try:
                    while True:
                        receipt = monitor.poll_once(args.run_id)
                        if receipt["watch_state"] != "armed" or time.monotonic() >= deadline:
                            break
                        sleep_for = min(args.interval, max(0.0, deadline - time.monotonic()))
                        if sleep_for > 0:
                            time.sleep(sleep_for)
                except KeyboardInterrupt:
                    receipt = monitor.snapshot(args.run_id)
                output({"run": manager.read(args.run_id), "monitor": receipt, "remote_cancelled": False})
                return 0 if receipt and receipt.get("watch_state") == "terminal" else 2
            return 0
        if args.command == "workflow":
            from spiceowl.integrations.live import LiveSimulationClient
            client = LiveSimulationClient(args.client_config)
            if args.action == "lookup":
                value = client.lookup_submission(args.key)
            elif args.action == "execute":
                value = client.workflow(args.recipe, args.source_commit, timeout=args.timeout, poll_seconds=args.poll_seconds)
            elif args.action == "prepare":
                value = client.execute("prepare", {"recipe_id": args.recipe, "source_commit": args.source_commit})
            elif args.action == "run":
                value = client.execute("run", {"plan_id": args.plan_id})
            else:
                value = client.execute("inspect", {"job_id": args.job_id})
            output(value)
            return 1 if value.get("state") in ("blocked", "uncertain", "timed_out") or value.get("inspection_state") == "uncertain" else 0
        if args.command == "live":
            from spiceowl.integrations.live import LiveSimulationClient
            client = LiveSimulationClient(args.client_config)
            if args.action == "lookup":
                output(client.lookup_submission(args.key))
            else:
                values = {name: getattr(args, name) for name in ("configuration", "source_commit", "run_id") if hasattr(args, name)}
                if args.project is not None:
                    values["project_id"] = args.project
                output(client.execute(args.action, values, getattr(args, "key", None)))
            return 0
        if args.command == "ic":
            from spiceowl.integrations.ic_workbench import ICGatewayBackend
            from spiceowl.hosts import load_profile
            backend = ICGatewayBackend(args.data_dir)
            if args.action == "register":
                record, created = backend.register(load_profile(args.file))
                output({"gateway": record, "created": created})
            elif args.action == "list":
                output(backend.list())
            elif args.action == "sync":
                receipt = backend.refresh(args.gateway_id)
                output(receipt)
                return 0 if receipt.get("updated") is True else 1
            elif args.action == "runs":
                output(backend.runs(args.gateway_id))
            elif args.action == "inspect":
                output(backend.run(args.gateway_id, args.run_id))
            else:
                receipt = backend.lookup_submission(args.gateway_id, args.submission_key)
                output(receipt)
                return 0 if receipt["observation"]["state"] == "readable" else 1
            return 0
        if args.command == "mcp" or args.command == "agents" and args.action in ("add", "probe", "ask"):
            raise agent_channel_error()
        if args.command == "read":
            from spiceowl.read_api import open_read_views
            views = open_read_views(args.data_dir)
            methods = {"status": views.status, "runs": views.list_runs, "run": views.get_run,
                       "connections": views.list_connections, "hosts": views.list_hosts,
                       "ic-gateways": views.list_ic_gateways, "ic-runs": views.list_ic_runs,
                       "ic-run": views.get_ic_run}
            values = [getattr(args, name) for name in ("gateway_id", "run_id") if hasattr(args, name)]
            output(methods[args.action](*values))
            return 0
        if args.command == "hosts":
            from spiceowl.hosts import HostRegistry, load_profile
            registry = HostRegistry(args.data_dir)
            if args.action == "add":
                output(registry.add(load_profile(args.file)))
            elif args.action == "list":
                hosts_data = registry.list()
                if args.table:
                    print(format_hosts_table(hosts_data))
                else:
                    output(hosts_data)
            elif args.action == "inspect":
                output(registry.inspect(args.host_id))
            elif args.action == "import-pool":
                output(registry.import_pool(args.template, args.names))
            elif args.action == "scan":
                scan_res = registry.scan(args.hosts)
                if args.table:
                    print(format_host_scan_table(scan_res))
                else:
                    output(scan_res)
            elif args.action == "resources":
                res_data = registry.resources(args.host_id)
                if args.table:
                    print(format_host_resources(res_data))
                else:
                    output(res_data)
            elif args.action == "recommend":
                if not 0 < args.memory_gib <= 1048576:
                    raise DomainError("Memory must be a positive finite GiB value.")
                rec_data = registry.recommend({"cpu_count": args.cpus, "memory_bytes": int(args.memory_gib * 2**30), "simulator": args.simulator})
                if args.table:
                    print(format_host_recommend(rec_data))
                else:
                    output(rec_data)
            else:
                result = registry.probe(args.host_id)
                output(result)
                return 0 if result["identity"]["verified"] and not result.get("error") and all(t["status"] == "available" for t in result["tools"]) else 1
            return 0
        if args.command == "connector":
            from spiceowl.connector import (
                connector_status,
                handle_connector_uri,
                install_connector,
                start_connector_background,
                stop_connector_background,
                uninstall_connector,
            )
            if args.conn_action == "install":
                res = install_connector(port=args.port, data_dir=args.data_dir, autostart=not args.no_autostart)
                if not args.no_start_now:
                    res["background_start"] = start_connector_background(port=args.port, data_dir=args.data_dir, restart=bool(args.restart))
                output(res)
                return 0
            if args.conn_action == "uninstall":
                output(uninstall_connector())
                return 0
            if args.conn_action == "start":
                output(start_connector_background(port=args.port, data_dir=args.data_dir, restart=bool(args.restart)))
                return 0
            if args.conn_action == "stop":
                output(stop_connector_background(port=args.port, data_dir=args.data_dir))
                return 0
            if args.conn_action == "status":
                res = connector_status(port=args.port, data_dir=args.data_dir)
                output(res)
                return 0 if res["running"] else 1
            if args.conn_action == "handle-uri":
                output(handle_connector_uri(args.uri, port=args.port, data_dir=args.data_dir))
                return 0
            return 0
        if args.command == "agents":
            from spiceowl.agent.qa import NativeRegistry
            registry = NativeRegistry(args.data_dir)
            if args.action == "list":
                output(registry.list())
            else:
                output(registry.inspect(args.agent_id))
            return 0
        if args.command == "questions":
            from spiceowl.agent.qa import Questions
            questions = Questions(Store(args.data_dir))
            output(questions.list() if args.action == "list" else questions.get(args.qa_id))
            return 0
        if args.command == "execution":
            from spiceowl.hosts import HostRegistry, load_profile
            from spiceowl.scheduling.origins import plan_execution, validate_origin
            data = load_profile(args.file)
            if not isinstance(data, dict) or set(data) != {"origin", "requirements"}:
                raise DomainError("An execution plan needs origin and requirements.")
            output(plan_execution(validate_origin(data["origin"]), HostRegistry(args.data_dir).recommend(data["requirements"])))
            return 0
        if args.command in ("status", "session") or (args.command in ("connections", "runs") and args.action in ("list", "inspect")):
            store = Store(args.data_dir)
            if args.command == "status":
                from spiceowl.hosts import host_summary
                from spiceowl.agent.qa import agent_summary, question_summary
                output({"mode": "engine_console", "agent_channel": agent_channel_info(), "connections": [c for c in store.list("connection") if not c.get("deleted")], "hosts": [host_summary(h) for h in store.list("host")], "native_agents": [agent_summary(a) for a in store.list("agent_profile")], "questions": [question_summary(q) for q in store.list("qa")[:50]], "runs": store.list("run"), "sessions": store.list("session")})
            elif args.command == "session":
                if args.after < 0:
                    raise DomainError("Event cursor must be nonnegative.")
                output(store.session(args.session_id, args.after))
            else:
                kind = "connection" if args.command == "connections" else "run"
                output(store.get(kind, args.connection_id) if args.action == "inspect" else [c for c in store.list(kind) if not c.get("deleted")])
            return 0
        with Controller(args.data_dir, agent_mode=args.agent_mode if args.command == 'serve' else 'embedded_in_circuitgit') as app:
            if args.command == "serve":
                headless_stdio_fh = _ensure_headless_stdio(app.store.directory) if args.headless else None
                from spiceowl.connector import (
                    DEFAULT_CONNECTOR_PORT,
                    candidate_connector_ports,
                    cleanup_connector_runtime_files,
                    is_port_bind_error,
                    write_connector_runtime_files,
                )
                from spiceowl.web.server import make_server
                if not 0 <= args.port <= 65535:
                    raise DomainError("Port must be between 0 and 65535.")
                if args.demo:
                    app.seed_demo()
                extra_origins = None
                if args.allowed_origin:
                    from spiceowl.web.server import DEFAULT_WEB_ORIGINS
                    extra_origins = set(DEFAULT_WEB_ORIGINS) | set(args.allowed_origin)
                frame_ancestors = list(args.frame_ancestor or ())
                if args.headless:
                    for default_ancestor in ("https://ainalog-dev.github.io", "https://chipdock-dev.github.io"):
                        if default_ancestor not in frame_ancestors:
                            frame_ancestors.append(default_ancestor)
                server_kwargs = dict(
                    live_client_config=args.live_client_config,
                    codex_executable=args.codex_executable,
                    codex_model=args.codex_model,
                    acp_custom_command=args.acp_command,
                    pdk_lut_path=args.pdk_lut,
                    circuitgit_client_config=args.circuitgit_client_config,
                    circuitgit_sdk_path=args.circuitgit_sdk_path,
                    enable_direct_exec=args.enable_direct_exec,
                    allowed_origins=extra_origins,
                    frame_ancestors=frame_ancestors or None,
                    library_workspace=args.library_workspace or os.environ.get("SPICEOWL_LIBRARY_WORKSPACE"),
                )
                ports_to_try = (
                    candidate_connector_ports(args.port)
                    if (args.headless and args.port == DEFAULT_CONNECTOR_PORT)
                    else (args.port,)
                )
                server = None
                last_bind_exc = None
                for idx, candidate_port in enumerate(ports_to_try):
                    try:
                        server = make_server(app, candidate_port, **server_kwargs)
                        break
                    except OSError as exc:
                        if not is_port_bind_error(exc) or idx == len(ports_to_try) - 1:
                            raise
                        last_bind_exc = exc
                        win_err = getattr(exc, "winerror", None)
                        err_no = getattr(exc, "errno", None)
                        detail = f"winerror={win_err}" if win_err is not None else f"errno={err_no}"
                        print(
                            f"[SpiceOwl Connector] Port {candidate_port} unavailable ({type(exc).__name__}, {detail}); "
                            f"trying fallback port {ports_to_try[idx + 1]}...",
                            file=sys.stderr,
                            flush=True,
                        )
                if server is None and last_bind_exc is not None:
                    raise last_bind_exc
                with server:
                    bound_port = int(server.server_address[1])
                    if args.headless:
                        write_connector_runtime_files(app.store.directory, bound_port)
                    simulation_mode = "configured real simulation client + separate synthetic demos" if args.live_client_config else "synthetic simulation runs"
                    print(f"SpiceOwl {__version__} · simulation engine · Agent mode: {args.agent_mode} · {simulation_mode}", flush=True)
                    print(f"http://127.0.0.1:{bound_port}", flush=True)
                    try:
                        server.serve_forever()
                    except KeyboardInterrupt:
                        pass
                    finally:
                        if args.headless:
                            cleanup_connector_runtime_files(app.store.directory, bound_port)
                        if headless_stdio_fh is not None:
                            try:
                                if sys.stdout is headless_stdio_fh:
                                    sys.stdout = None
                                if sys.stderr is headless_stdio_fh:
                                    sys.stderr = None
                                headless_stdio_fh.close()
                            except OSError:
                                pass
            elif args.command == "demo":
                output(app.seed_demo())
            elif args.command == "connections":
                if args.action == "add":
                    output(app.add_connection({"label": args.label, "kind": args.kind, "backend": f"fake_{args.kind}", "scenario": args.scenario}))
                elif args.action == "probe":
                    output(app.probe(args.connection_id, args.level))
                elif args.action == "remove":
                    output(app.remove_connection(args.connection_id))
                else:
                    output(app.change_connection(args.connection_id, {"enabled": args.action == "enable"}))
            elif args.command == "runs":
                output(app.advance(args.run_id))
            elif args.command == "diagnose":
                receipt = app.diagnose({"connection_id": args.connection, "run_id": args.run_id, "question": args.question, "request_key": args.request_key or new_id("request")})
                for _ in range(300):
                    turn = app.store.get_turn(receipt["turn_id"])
                    if turn["status"] not in ("dispatching", "running"):
                        break
                    time.sleep(0.05)
                output(app.store.session(receipt["session_id"]))
        return 0
    except (DomainError, OSError) as exc:
        if isinstance(exc, DomainError):
            error_obj = {"code": exc.code, "message": str(exc)}
        else:
            from spiceowl.connector import describe_local_io_error
            requested_port = getattr(args, "port", None) if getattr(args, "command", None) == "serve" else None
            error_obj = describe_local_io_error(exc, port=requested_port)
        print(json.dumps({"error": error_obj}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
