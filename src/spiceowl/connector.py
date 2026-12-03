"""Headless local SpiceOwl Connector & custom URI scheme (spiceowl://) registration.

Allows https://spiceowl-dev.github.io/spiceowl/ to act as the single formal
product interface while the local Python process stays silently in the
background:
- One-time user-level installation (zero admin privileges required):
  - Windows: HKCU\\Software\\Classes\\spiceowl + optional HKCU Run autostart.
  - macOS: ~/Applications/SpiceOwl Connector.app + optional ~/Library/LaunchAgents.
  - Linux: ~/.local/share/applications/spiceowl-connector.desktop.
- Clicking "Connect local connector" on github.io probes http://127.0.0.1:8765/health;
  if not already running, triggers spiceowl://start which launches the headless
  connector idempotently without opening a second local browser interface.
"""

from __future__ import annotations

import errno
import json
import os
from pathlib import Path
import plistlib
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
from urllib.parse import urlsplit
import urllib.request

from spiceowl._platform import IS_MACOS, IS_WINDOWS, default_state_dir, popen_isolation_kwargs, resolve_codex_executable, resolve_ssh_executable, windows_no_window_kwargs
from spiceowl.domain.common import DomainError


DEFAULT_CONNECTOR_PORT = 8765
# Deterministic loopback-only fallback list for Windows machines where Hyper-V,
# WSL2, Docker Desktop, or WinNAT excludes port 8765 (WinError 10013), or another
# local tool already holds 8765 (WinError 10048 / EADDRINUSE). Must stay in sync
# with scripts/build_pages.py CSP connect-src and src/spiceowl/web/static/app.js.
CONNECTOR_FALLBACK_PORTS: tuple[int, ...] = (8765, 18765, 28765, 38765, 48765)
SCHEME_NAME = "spiceowl"
OFFICIAL_WEB_URL = "https://spiceowl-dev.github.io/spiceowl/"

_PORT_BIND_WINERRORS = frozenset({10013, 10048, 10049})
_PORT_BIND_ERRNOS = frozenset({
    e for e in (
        getattr(errno, "EADDRINUSE", None),
        getattr(errno, "EACCES", None),
        getattr(errno, "EADDRNOTAVAIL", None),
    )
    if e is not None
})


def is_port_bind_error(exc: OSError) -> bool:
    """Return True when ``exc`` indicates a local TCP loopback port cannot be bound."""
    winerror = getattr(exc, "winerror", None)
    if winerror in _PORT_BIND_WINERRORS:
        return True
    err_no = getattr(exc, "errno", None)
    if err_no in _PORT_BIND_ERRNOS:
        return True
    return False


def describe_local_io_error(exc: OSError, *, port: int | None = None) -> dict:
    """Build a structured, secret-free error payload with actionable OS diagnostics."""
    exc_type = type(exc).__name__
    err_no = getattr(exc, "errno", None)
    winerror = getattr(exc, "winerror", None)
    port_label = f"127.0.0.1:{int(port)}" if isinstance(port, int) and port > 0 else "the requested loopback port"

    if winerror == 10013:
        message = (
            f"Cannot bind {port_label} (WinError 10013 / WSAEACCES): Windows Hyper-V, WSL2, "
            "Docker Desktop, or WinNAT likely reserved this TCP port range, or another service "
            "holds exclusive access. Check with 'netsh interface ipv4 show excludedportrange protocol=tcp' "
            "or start SpiceOwl on an unblocked port."
        )
    elif winerror == 10048 or (err_no is not None and err_no == getattr(errno, "EADDRINUSE", None)):
        message = (
            f"Cannot bind {port_label} (address already in use): another process is already "
            "listening on this port. Stop the existing process or choose a different --port."
        )
    elif winerror == 5 or (err_no is not None and err_no == getattr(errno, "EACCES", None)):
        message = (
            f"Local permission denied ({exc_type}"
            + (f", winerror={winerror}" if winerror is not None else "")
            + (f", errno={err_no}" if err_no is not None else "")
            + "): cannot access the local state directory or bind the requested port. "
            "Check directory permissions, antivirus/Controlled Folder Access, or try another --data-dir / --port."
        )
    elif winerror == 112 or (err_no is not None and err_no == getattr(errno, "ENOSPC", None)):
        message = "Cannot write local state (disk full / ENOSPC). Free disk space or choose another --data-dir."
    elif err_no is not None and err_no == getattr(errno, "EROFS", None):
        message = "Cannot write local state (read-only filesystem / EROFS). Choose a writable --data-dir."
    else:
        details = [exc_type]
        if winerror is not None:
            details.append(f"winerror={winerror}")
        if err_no is not None:
            details.append(f"errno={err_no}")
        message = (
            f"Cannot access local state or bind {port_label} ({', '.join(details)}). "
            "Check the directory permissions and port availability."
        )

    payload: dict[str, object] = {
        "code": "local_io_error",
        "message": message,
        "os_error": exc_type,
    }
    if err_no is not None:
        payload["errno"] = int(err_no)
    if winerror is not None:
        payload["winerror"] = int(winerror)
    if isinstance(port, int) and port > 0:
        payload["port"] = int(port)
    return payload


def probe_port_bindable(port: int) -> tuple[bool, OSError | None]:
    """Test whether 127.0.0.1:<port> can be bound cleanly on this machine."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if not IS_WINDOWS:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", int(port)))
        return True, None
    except OSError as exc:
        return False, exc
    finally:
        try:
            sock.close()
        except OSError:
            pass


def candidate_connector_ports(preferred_port: int = DEFAULT_CONNECTOR_PORT) -> tuple[int, ...]:
    """Return ordered candidate ports; fallbacks apply only for the default port 8765."""
    pref = int(preferred_port)
    if pref != DEFAULT_CONNECTOR_PORT:
        return (pref,)
    return CONNECTOR_FALLBACK_PORTS


def select_connector_port(
    preferred_port: int = DEFAULT_CONNECTOR_PORT,
    *,
    allow_fallback: bool = True,
) -> tuple[int, list[dict]]:
    """Choose the first bindable loopback port and record any skipped ports."""
    ports = candidate_connector_ports(preferred_port) if allow_fallback else (int(preferred_port),)
    skipped: list[dict] = []
    for candidate in ports:
        ok, exc = probe_port_bindable(candidate)
        if ok:
            return candidate, skipped
        if exc is not None:
            skipped.append(describe_local_io_error(exc, port=candidate))
            if not is_port_bind_error(exc):
                break
    return int(preferred_port), skipped


def connector_health(port: int = DEFAULT_CONNECTOR_PORT, *, timeout: float = 1.2) -> dict:
    """Probe http://127.0.0.1:<port>/health locally without modifying anything."""
    url = f"http://127.0.0.1:{int(port)}/health"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            if int(getattr(resp, "status", 0)) == 200:
                data = json.loads(resp.read().decode("utf-8"))
                if (
                    isinstance(data, dict)
                    and data.get("ok") is True
                    and data.get("product") == "spiceowl"
                    and not data.get("server_mode")
                ):
                    return {"running": True, "port": int(port), "url": f"http://127.0.0.1:{int(port)}", "health": data}
    except (OSError, ValueError, urllib.error.URLError):
        pass
    return {"running": False, "port": int(port), "url": f"http://127.0.0.1:{int(port)}", "health": None}


def _connector_port_file(state_root: Path) -> Path:
    return state_root / "connector.port"


def _read_recorded_port(state_root: Path) -> int | None:
    port_file = _connector_port_file(state_root)
    if not port_file.is_file():
        return None
    try:
        val = int(port_file.read_text(encoding="utf-8").strip())
        if 1024 <= val <= 65535:
            return val
    except (OSError, ValueError):
        pass
    return None


def write_connector_runtime_files(state_root: str | Path, port: int, *, pid: int | None = None) -> None:
    """Persist active headless Connector PID and port for reliable stop/status/restart."""
    root = Path(state_root).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    owner_pid = int(pid) if pid is not None else os.getpid()
    try:
        _connector_pid_file(root, int(port)).write_text(f"{owner_pid}\n", encoding="utf-8")
    except OSError:
        pass
    if int(port) in CONNECTOR_FALLBACK_PORTS:
        try:
            _connector_port_file(root).write_text(f"{int(port)}\n", encoding="utf-8")
        except OSError:
            pass
        if int(port) != DEFAULT_CONNECTOR_PORT:
            try:
                _connector_pid_file(root, DEFAULT_CONNECTOR_PORT).write_text(f"{owner_pid}\n", encoding="utf-8")
            except OSError:
                pass


def cleanup_connector_runtime_files(state_root: str | Path, port: int, *, pid: int | None = None) -> None:
    """Remove runtime PID/port markers only if they still point to this process."""
    root = Path(state_root).expanduser().resolve()
    owner_pid = str(int(pid) if pid is not None else os.getpid())
    for marker in (_connector_pid_file(root, int(port)), _connector_pid_file(root, DEFAULT_CONNECTOR_PORT)):
        try:
            if marker.is_file() and marker.read_text(encoding="utf-8").strip() == owner_pid:
                marker.unlink(missing_ok=True)
        except OSError:
            pass
    try:
        port_file = _connector_port_file(root)
        if port_file.is_file() and port_file.read_text(encoding="utf-8").strip() == str(int(port)):
            # Only remove connector.port if no newer process overwrote connector.pid.
            pid_file = _connector_pid_file(root, DEFAULT_CONNECTOR_PORT)
            if not pid_file.exists():
                port_file.unlink(missing_ok=True)
    except OSError:
        pass


def connector_status(
    port: int = DEFAULT_CONNECTOR_PORT,
    *,
    data_dir: str | Path | None = None,
    timeout: float = 1.0,
) -> dict:
    """Check Connector health on ``port``, scanning fallback loopback ports for default 8765."""
    st = connector_health(port, timeout=timeout)
    if st["running"] or int(port) != DEFAULT_CONNECTOR_PORT:
        return st
    state_root = Path(data_dir).expanduser().resolve() if data_dir is not None else default_state_dir("spiceowl")
    checked = {int(port)}
    recorded = _read_recorded_port(state_root)
    ordered: list[int] = []
    if recorded is not None and recorded in CONNECTOR_FALLBACK_PORTS and recorded not in checked:
        ordered.append(recorded)
    for candidate in CONNECTOR_FALLBACK_PORTS:
        if candidate not in checked and candidate not in ordered:
            ordered.append(candidate)
    for candidate in ordered:
        probe = connector_health(candidate, timeout=min(timeout, 0.5))
        if probe["running"]:
            return probe
    return st


def _needs_source_pythonpath() -> Path | None:
    """Return src root ONLY when running from a source checkout outside site-packages."""
    src_root = Path(__file__).resolve().parents[1]
    prefix = Path(sys.prefix).resolve()
    try:
        src_root.relative_to(prefix)
        return None  # Installed inside the Python environment's own site-packages (permanent!)
    except ValueError:
        pass
    if (src_root / "spiceowl" / "__init__.py").is_file():
        return src_root
    return None


def connector_readiness_summary() -> dict:
    """Inspect local OpenSSH aliases and optional Codex CLI presence without network I/O."""
    from spiceowl.onboarding.ssh_discovery import discover_ssh_hosts

    raw_ssh = resolve_ssh_executable()
    ssh_bin = raw_ssh if (Path(raw_ssh).is_file() or shutil.which(raw_ssh)) else None
    codex_bin = resolve_codex_executable()
    aliases = []
    try:
        cfg = Path.home() / ".ssh" / "config"
        if cfg.is_file():
            res = discover_ssh_hosts(cfg)
            if isinstance(res, dict) and isinstance(res.get("hosts"), list):
                aliases = res["hosts"]
    except Exception:
        aliases = []
    return {
        "python_version": ".".join(map(str, sys.version_info[:3])),
        "python_executable": str(Path(sys.executable)),
        "installed_in_venv": _needs_source_pythonpath() is None,
        "ssh_available": bool(ssh_bin),
        "ssh_alias_count": len(aliases),
        "codex_available": bool(codex_bin),
        "codex_executable": codex_bin,
    }


def _connector_pid_file(state_root: Path, port: int) -> Path:
    return state_root / (f"connector-{int(port)}.pid" if int(port) != DEFAULT_CONNECTOR_PORT else "connector.pid")


def _terminate_pid(pid: int) -> bool:
    if pid <= 0 or pid == os.getpid():
        return False
    if IS_WINDOWS:
        res = subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(pid)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=5,
            **windows_no_window_kwargs(),
        )
        return res.returncode == 0
    try:
        os.kill(pid, signal.SIGTERM)
        return True
    except OSError:
        return False


def _discover_headless_connector_pids(ports: tuple[int, ...]) -> list[int]:
    """Find running SpiceOwl headless Connector PIDs matching any of ``ports``."""
    pids: list[int] = []
    port_tokens = tuple(f"--port {int(p)}" for p in ports)
    if IS_WINDOWS:
        # Fallback for Windows connectors started via HKCU Run autostart or before PID markers.
        ps_cmd = (
            "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
            "Get-CimInstance Win32_Process | "
            "Where-Object { $_.CommandLine -and $_.CommandLine -like '*spiceowl*' -and $_.CommandLine -like '*--headless*' } | "
            "ForEach-Object { \"$($_.ProcessId) $($_.CommandLine)\" }"
        )
        try:
            res = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
                timeout=6,
                creationflags=int(getattr(subprocess, "CREATE_NO_WINDOW", 0)),
            )
            for line in res.stdout.splitlines():
                parts = line.strip().split(None, 1)
                if len(parts) != 2 or not parts[0].isdigit():
                    continue
                cmdline = parts[1]
                if "spiceowl" in cmdline and " serve " in f" {cmdline} " and "--headless" in cmdline:
                    if any(tok in cmdline for tok in port_tokens):
                        pids.append(int(parts[0]))
        except (OSError, subprocess.SubprocessError, UnicodeError):
            pass
        return pids

    try:
        ps_out = subprocess.run(
            ["ps", "-axo", "pid=,command="],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=5,
        )
        for line in ps_out.stdout.splitlines():
            parts = line.strip().split(None, 1)
            if len(parts) != 2 or not parts[0].isdigit():
                continue
            cmdline = parts[1]
            if "spiceowl" in cmdline and " serve " in f" {cmdline} " and "--headless" in cmdline:
                if any(tok in cmdline for tok in port_tokens):
                    pids.append(int(parts[0]))
    except (OSError, subprocess.SubprocessError):
        pass
    return pids


def _read_log_tail(log_path: Path, *, max_bytes: int = 1200) -> str:
    """Read the last lines of connector.log for immediate failure diagnostics."""
    try:
        if not log_path.is_file():
            return ""
        size = log_path.stat().st_size
        with log_path.open("rb") as fh:
            if size > max_bytes:
                fh.seek(size - max_bytes)
            raw = fh.read(max_bytes)
        lines = [ln.strip() for ln in raw.decode("utf-8", errors="replace").splitlines() if ln.strip()]
        return "\n".join(lines[-4:])
    except OSError:
        return ""


def stop_connector_background(
    *,
    port: int = DEFAULT_CONNECTOR_PORT,
    data_dir: str | Path | None = None,
) -> dict:
    """Cleanly stop any previously running SpiceOwl headless Connector on this port."""
    state_root = Path(data_dir).expanduser().resolve() if data_dir is not None else default_state_dir("spiceowl")
    ports_to_check = candidate_connector_ports(port)
    recorded_port = _read_recorded_port(state_root)
    if int(port) == DEFAULT_CONNECTOR_PORT and recorded_port and recorded_port not in ports_to_check:
        ports_to_check = (*ports_to_check, recorded_port)

    pid_files = [_connector_pid_file(state_root, p) for p in ports_to_check]
    stopped_pids: list[int] = []
    candidate_pids: list[int] = []
    for pid_file in pid_files:
        if pid_file.is_file():
            try:
                recorded = int(pid_file.read_text(encoding="utf-8").strip())
                if recorded > 0:
                    candidate_pids.append(recorded)
            except (OSError, ValueError):
                pass
    if not candidate_pids and connector_status(port=port, data_dir=state_root, timeout=0.6)["running"]:
        candidate_pids.extend(_discover_headless_connector_pids(ports_to_check))
    for pid in dict.fromkeys(candidate_pids):
        if _terminate_pid(pid):
            stopped_pids.append(pid)
    if stopped_pids:
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if not connector_status(port=port, data_dir=state_root, timeout=0.35)["running"]:
                break
            time.sleep(0.15)
        for pid_file in pid_files:
            try:
                pid_file.unlink(missing_ok=True)
            except OSError:
                pass
        if int(port) == DEFAULT_CONNECTOR_PORT:
            try:
                _connector_port_file(state_root).unlink(missing_ok=True)
            except OSError:
                pass
    return {"stopped": bool(stopped_pids), "pids": stopped_pids, "port": int(port)}


def _python_for_background() -> str:
    exe = Path(sys.executable)
    if IS_WINDOWS:
        pythonw = exe.with_name("pythonw.exe")
        if pythonw.is_file():
            return str(pythonw)
    return str(exe)


def start_connector_background(
    *,
    port: int = DEFAULT_CONNECTOR_PORT,
    data_dir: str | Path | None = None,
    enable_direct_exec: bool = True,
    restart: bool = False,
) -> dict:
    """Ensure the headless SpiceOwl Connector is running on 127.0.0.1:<port> (or fallback)."""
    state_root = Path(data_dir).expanduser().resolve() if data_dir is not None else default_state_dir("spiceowl")
    restarted = False
    st = connector_status(port=port, data_dir=state_root)
    if st["running"]:
        active_port = int(st["port"])
        if not restart:
            return {
                "started": False,
                "already_running": True,
                "ready": True,
                "port": active_port,
                "url": f"http://127.0.0.1:{active_port}",
            }
        stop_res = stop_connector_background(port=port, data_dir=state_root)
        restarted = stop_res["stopped"]
        still = connector_status(port=port, data_dir=state_root, timeout=0.5)
        if still["running"]:
            still_port = int(still["port"])
            return {
                "started": False,
                "already_running": True,
                "restarted": False,
                "ready": True,
                "port": still_port,
                "url": f"http://127.0.0.1:{still_port}",
            }

    state_root.mkdir(parents=True, exist_ok=True, mode=0o700)
    log_path = state_root / "connector.log"

    target_port, skipped_ports = select_connector_port(port, allow_fallback=(int(port) == DEFAULT_CONNECTOR_PORT))
    if skipped_ports:
        try:
            with log_path.open("ab") as log_file:
                for item in skipped_ports:
                    note = (
                        f"[SpiceOwl Connector] Port {item.get('port')} unavailable "
                        f"({item.get('os_error')}"
                        + (f", winerror={item.get('winerror')}" if item.get("winerror") is not None else "")
                        + (f", errno={item.get('errno')}" if item.get("errno") is not None else "")
                        + f"); using loopback port {target_port}.\n"
                    )
                    log_file.write(note.encode("utf-8", errors="replace"))
        except OSError:
            pass

    pid_file = _connector_pid_file(state_root, target_port)

    cmd = [
        _python_for_background(),
        "-X",
        "utf8",
        "-m",
        "spiceowl",
        "--data-dir",
        str(state_root),
        "serve",
        "--port",
        str(int(target_port)),
        "--headless",
        "--frame-ancestor",
        "https://ainalog-dev.github.io",
        "--frame-ancestor",
        "https://chipdock-dev.github.io",
    ]
    if enable_direct_exec:
        cmd.append("--enable-direct-exec")

    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    src_root = _needs_source_pythonpath()
    if src_root is not None:
        existing_pp = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = str(src_root) + (os.pathsep + existing_pp if existing_pp else "")

    kwargs = popen_isolation_kwargs()
    if IS_WINDOWS:
        # Prevent flashing console window on Windows when launched via spiceowl://
        no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        if no_window:
            kwargs["creationflags"] = int(kwargs.get("creationflags", 0)) | int(no_window)

    with log_path.open("ab") as log_file:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=log_file,
            stderr=log_file,
            env=env,
            **kwargs,
        )
    write_connector_runtime_files(state_root, target_port, pid=proc.pid)

    ready = False
    active_port = int(target_port)
    # Cold venv + Windows Defender scans can take >4s; poll up to 8s while
    # returning immediately if the child exits with an error.
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        if connector_health(active_port, timeout=0.5)["running"]:
            ready = True
            break
        if int(port) == DEFAULT_CONNECTOR_PORT:
            rec_port = _read_recorded_port(state_root)
            if rec_port and rec_port != active_port and connector_health(rec_port, timeout=0.35)["running"]:
                active_port = rec_port
                ready = True
                break
        if proc.poll() is not None:
            break
        time.sleep(0.2)

    exit_code = proc.poll()
    if not ready and exit_code is not None:
        cleanup_connector_runtime_files(state_root, target_port, pid=proc.pid)
        try:
            pid_file.unlink(missing_ok=True)
        except OSError:
            pass

    result: dict[str, object] = {
        "started": True,
        "already_running": False,
        "restarted": restarted,
        "ready": ready,
        "pid": proc.pid,
        "port": active_port,
        "url": f"http://127.0.0.1:{active_port}",
        "log_path": str(log_path),
    }
    if skipped_ports:
        result["skipped_ports"] = skipped_ports
    if not ready:
        result["exit_code"] = exit_code
        tail = _read_log_tail(log_path)
        if tail:
            result["last_error"] = tail
    return result


def parse_connector_uri(uri: str) -> dict:
    """Validate and parse a spiceowl:// action URI."""
    if not isinstance(uri, str) or not uri.strip():
        raise DomainError("URI must be a non-empty string.", "invalid_connector_uri")
    parsed = urlsplit(uri.strip())
    if parsed.scheme.lower() != SCHEME_NAME:
        raise DomainError(f"Unsupported URI scheme '{parsed.scheme}'; expected 'spiceowl://'.", "invalid_connector_uri")
    action = (parsed.netloc or parsed.path.lstrip("/")).lower() or "start"
    if action not in ("start", "connect", "status"):
        raise DomainError(f"Unsupported spiceowl:// action '{action}'.", "invalid_connector_uri")
    return {"scheme": SCHEME_NAME, "action": action}


def handle_connector_uri(
    uri: str,
    *,
    port: int = DEFAULT_CONNECTOR_PORT,
    data_dir: str | Path | None = None,
) -> dict:
    """Handle a spiceowl:// URI dispatched by the OS protocol handler."""
    parsed = parse_connector_uri(uri)
    if parsed["action"] == "status":
        return connector_status(port=port, data_dir=data_dir)
    return start_connector_background(port=port, data_dir=data_dir, enable_direct_exec=True)


def _install_macos(
    *,
    port: int,
    data_dir: Path,
    autostart: bool,
    home_dir: Path,
) -> dict:
    app_dir = home_dir / "Applications" / "SpiceOwl Connector.app"
    contents = app_dir / "Contents"
    macos_dir = contents / "MacOS"
    macos_dir.mkdir(parents=True, exist_ok=True)

    python_bin = str(Path(sys.executable))
    src_root = _needs_source_pythonpath()
    macos_path = ":".join([
        "/opt/homebrew/bin",
        "/usr/local/bin",
        str(home_dir / ".local" / "bin"),
        "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS",
        "/usr/bin",
        "/bin",
        "/usr/sbin",
        "/sbin",
    ])
    launcher = macos_dir / "spiceowl-connector"
    script_lines = [
        "#!/bin/sh",
        f'export PATH="{macos_path}${{PATH:+:$PATH}}"',
    ]
    if src_root is not None:
        script_lines.append(f'export PYTHONPATH="{src_root}${{PYTHONPATH:+:$PYTHONPATH}}"')
    script_lines.extend([
        'case "${1:-}" in',
        '  spiceowl://*) URI="$1" ;;',
        '  *) URI="spiceowl://start" ;;',
        'esac',
        f'exec "{python_bin}" -m spiceowl --data-dir "{data_dir}" connector handle-uri "$URI" --port {int(port)}',
        "",
    ])
    launcher.write_text("\n".join(script_lines), encoding="utf-8")
    launcher.chmod(0o755)

    info_plist = {
        "CFBundleDevelopmentRegion": "en",
        "CFBundleExecutable": "spiceowl-connector",
        "CFBundleIdentifier": "io.github.spiceowl.connector",
        "CFBundleInfoDictionaryVersion": "6.0",
        "CFBundleName": "SpiceOwl Connector",
        "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": "1.0",
        "CFBundleVersion": "1",
        "LSBackgroundOnly": True,
        "LSUIElement": True,
        "CFBundleURLTypes": [
            {
                "CFBundleURLName": "SpiceOwl Local Connector",
                "CFBundleURLSchemes": [SCHEME_NAME],
            }
        ],
    }
    with (contents / "Info.plist").open("wb") as fh:
        plistlib.dump(info_plist, fh)

    # Register app bundle with macOS LaunchServices (best-effort; skipped if tool missing)
    lsreg = Path("/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister")
    registered_ls = False
    if lsreg.is_file():
        res = subprocess.run([str(lsreg), "-f", str(app_dir)], capture_output=True, check=False, timeout=15)
        registered_ls = res.returncode == 0

    launch_agent_path = None
    if autostart:
        agents_dir = home_dir / "Library" / "LaunchAgents"
        agents_dir.mkdir(parents=True, exist_ok=True)
        launch_agent_path = agents_dir / "io.github.spiceowl.connector.plist"
        agent_plist = {
            "Label": "io.github.spiceowl.connector",
            "ProgramArguments": [
                python_bin,
                "-m",
                "spiceowl",
                "--data-dir",
                str(data_dir),
                "serve",
                "--port",
                str(int(port)),
                "--headless",
                "--enable-direct-exec",
            ],
            "RunAtLoad": True,
            "KeepAlive": False,
            "StandardOutPath": str(data_dir / "connector.log"),
            "StandardErrorPath": str(data_dir / "connector.log"),
        }
        agent_env = {"PATH": macos_path}
        if src_root is not None:
            agent_env["PYTHONPATH"] = str(src_root)
        agent_plist["EnvironmentVariables"] = agent_env
        with launch_agent_path.open("wb") as fh:
            plistlib.dump(agent_plist, fh)

    return {
        "platform": "macos",
        "scheme": f"{SCHEME_NAME}://",
        "app_bundle": str(app_dir),
        "launch_services_registered": registered_ls,
        "autostart_enabled": bool(autostart),
        "autostart_path": str(launch_agent_path) if launch_agent_path else None,
        "port": int(port),
        "web_url": OFFICIAL_WEB_URL,
    }


def _install_windows(
    *,
    port: int,
    data_dir: Path,
    autostart: bool,
    dry_run: bool = False,
) -> dict:
    py = _python_for_background()
    src_root = _needs_source_pythonpath()
    frame_flags = "--frame-ancestor https://ainalog-dev.github.io --frame-ancestor https://chipdock-dev.github.io"
    if src_root is not None:
        launcher = data_dir / "connector_launcher.pyw"
        if not dry_run:
            data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            launcher.write_text(
                "import sys\n"
                f"sys.path.insert(0, {str(src_root)!r})\n"
                "from spiceowl.cli.main import main\n"
                "raise SystemExit(main(sys.argv[1:]))\n",
                encoding="utf-8",
                newline="\n",
            )
        command = f'"{py}" -X utf8 "{launcher}" --data-dir "{data_dir}" connector handle-uri "%1" --port {int(port)}'
        autostart_cmd = f'"{py}" -X utf8 "{launcher}" --data-dir "{data_dir}" serve --port {int(port)} --headless {frame_flags} --enable-direct-exec'
    else:
        command = f'"{py}" -X utf8 -m spiceowl --data-dir "{data_dir}" connector handle-uri "%1" --port {int(port)}'
        autostart_cmd = f'"{py}" -X utf8 -m spiceowl --data-dir "{data_dir}" serve --port {int(port)} --headless {frame_flags} --enable-direct-exec'
    reg_entries = {
        r"HKCU\Software\Classes\spiceowl": "URL:SpiceOwl Connector Protocol",
        r"HKCU\Software\Classes\spiceowl\URL Protocol": "",
        r"HKCU\Software\Classes\spiceowl\shell\open\command": command,
    }
    if not dry_run:
        import winreg  # type: ignore[import-not-found]
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Software\Classes\spiceowl") as key:
            winreg.SetValueEx(key, "", 0, winreg.REG_SZ, "URL:SpiceOwl Connector Protocol")
            winreg.SetValueEx(key, "URL Protocol", 0, winreg.REG_SZ, "")
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Software\Classes\spiceowl\shell\open\command") as key:
            winreg.SetValueEx(key, "", 0, winreg.REG_SZ, command)
        if autostart:
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run") as key:
                winreg.SetValueEx(key, "SpiceOwlConnector", 0, winreg.REG_SZ, autostart_cmd)

    return {
        "platform": "windows",
        "scheme": f"{SCHEME_NAME}://",
        "registry_keys": reg_entries,
        "autostart_enabled": bool(autostart),
        "autostart_command": autostart_cmd if autostart else None,
        "port": int(port),
        "web_url": OFFICIAL_WEB_URL,
        "dry_run": bool(dry_run),
    }


def _install_linux(
    *,
    port: int,
    data_dir: Path,
    autostart: bool,
    home_dir: Path,
) -> dict:
    apps_dir = home_dir / ".local" / "share" / "applications"
    apps_dir.mkdir(parents=True, exist_ok=True)
    desktop_path = apps_dir / "spiceowl-connector.desktop"
    py = str(Path(sys.executable))
    desktop_text = "\n".join([
        "[Desktop Entry]",
        "Type=Application",
        "Name=SpiceOwl Connector",
        "Comment=Headless local SSH and Agent connector for SpiceOwl Web",
        f'Exec="{py}" -m spiceowl --data-dir "{data_dir}" connector handle-uri %u --port {int(port)}',
        "Terminal=false",
        "NoDisplay=true",
        f"MimeType=x-scheme-handler/{SCHEME_NAME};",
        "",
    ])
    desktop_path.write_text(desktop_text, encoding="utf-8")

    xdg_registered = False
    if shutil.which("xdg-mime"):
        res = subprocess.run(
            ["xdg-mime", "default", "spiceowl-connector.desktop", f"x-scheme-handler/{SCHEME_NAME}"],
            capture_output=True,
            check=False,
            timeout=10,
        )
        xdg_registered = res.returncode == 0

    autostart_path = None
    if autostart:
        auto_dir = home_dir / ".config" / "autostart"
        auto_dir.mkdir(parents=True, exist_ok=True)
        autostart_path = auto_dir / "spiceowl-connector.desktop"
        autostart_path.write_text(
            "\n".join([
                "[Desktop Entry]",
                "Type=Application",
                "Name=SpiceOwl Connector",
                f'Exec="{py}" -m spiceowl --data-dir "{data_dir}" serve --port {int(port)} --headless --enable-direct-exec',
                "Terminal=false",
                "X-GNOME-Autostart-enabled=true",
                "",
            ]),
            encoding="utf-8",
        )

    return {
        "platform": "linux",
        "scheme": f"{SCHEME_NAME}://",
        "desktop_file": str(desktop_path),
        "xdg_mime_registered": xdg_registered,
        "autostart_enabled": bool(autostart),
        "autostart_path": str(autostart_path) if autostart_path else None,
        "port": int(port),
        "web_url": OFFICIAL_WEB_URL,
    }


def install_connector(
    *,
    port: int = DEFAULT_CONNECTOR_PORT,
    data_dir: str | Path | None = None,
    autostart: bool = True,
    home_dir: str | Path | None = None,
    platform_override: str | None = None,
    dry_run: bool = False,
) -> dict:
    """Register spiceowl:// protocol handler and optional user-level background autostart."""
    if not isinstance(port, int) or not (1024 <= port <= 65535):
        raise DomainError("Connector port must be an integer between 1024 and 65535.", "invalid_port")
    state_root = Path(data_dir).expanduser().resolve() if data_dir is not None else default_state_dir("spiceowl")
    state_root.mkdir(parents=True, exist_ok=True, mode=0o700)
    home = Path(home_dir).expanduser().resolve() if home_dir is not None else Path.home()
    plat = platform_override or ("windows" if IS_WINDOWS else "macos" if IS_MACOS else "linux")
    if plat == "windows":
        res = _install_windows(port=port, data_dir=state_root, autostart=autostart, dry_run=dry_run)
    elif plat == "macos":
        res = _install_macos(port=port, data_dir=state_root, autostart=autostart, home_dir=home)
    else:
        res = _install_linux(port=port, data_dir=state_root, autostart=autostart, home_dir=home)
    res["readiness"] = connector_readiness_summary()
    return res


def uninstall_connector(
    *,
    home_dir: str | Path | None = None,
    platform_override: str | None = None,
) -> dict:
    """Remove user-level spiceowl:// registration and autostart files."""
    home = Path(home_dir).expanduser().resolve() if home_dir is not None else Path.home()
    plat = platform_override or ("windows" if IS_WINDOWS else "macos" if IS_MACOS else "linux")
    removed: list[str] = []
    if plat == "macos":
        app_dir = home / "Applications" / "SpiceOwl Connector.app"
        if app_dir.exists():
            shutil.rmtree(app_dir)
            removed.append(str(app_dir))
        plist = home / "Library" / "LaunchAgents" / "io.github.spiceowl.connector.plist"
        if plist.exists():
            plist.unlink()
            removed.append(str(plist))
    elif plat == "linux":
        for path in (
            home / ".local" / "share" / "applications" / "spiceowl-connector.desktop",
            home / ".config" / "autostart" / "spiceowl-connector.desktop",
        ):
            if path.exists():
                path.unlink()
                removed.append(str(path))
    elif plat == "windows" and IS_WINDOWS:
        import winreg  # type: ignore[import-not-found]
        for subkey in (
            r"Software\Classes\spiceowl\shell\open\command",
            r"Software\Classes\spiceowl\shell\open",
            r"Software\Classes\spiceowl\shell",
            r"Software\Classes\spiceowl",
        ):
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, subkey)
                removed.append(f"HKCU\\{subkey}")
            except OSError:
                pass
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, "SpiceOwlConnector")
                removed.append(r"HKCU\Software\Microsoft\Windows\CurrentVersion\Run\SpiceOwlConnector")
        except OSError:
            pass
    return {"platform": plat, "removed": removed}
