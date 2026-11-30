"""Zero-config remote SpiceOwl Server entry point (`spiceowl-server`).

Starts a persistent, authenticated SpiceOwl control plane on a Linux/EDA server
so engineers can connect from any browser without installing heavy local tools:
- Binds 0.0.0.0:<port> by default (auto-falling back across loopback/LAN ports
  if default 8765 is occupied on a shared server).
- Auto-registers this POSIX host as a direct zero-SSH local EDA compute node
  (`ssh_target="spiceowl-local"`) and probes its identity & resources on boot.
- Serves the built-in SpiceOwl Web UI on `/` AND allows official external web
  origins (CORS + Authorization: Bearer / X-SpiceOwl-Token).
- Auto-generates and persists an owner-private login token in
  `<data_dir>/server.token` (mode 0600) so restarts never break logins.
- Supports both direct foreground run (`spiceowl-server --port 8765`) and
  daemon lifecycle subcommands (`start`, `stop`, `status`, `logs`, `token`).
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import zlib

from spiceowl import __version__
from spiceowl._platform import IS_WINDOWS, chmod_private, default_state_dir, popen_isolation_kwargs
from spiceowl.adapters.executors.ssh import LOCAL_SSH_TARGET
from spiceowl.adapters.simulators.probes import validate_tool
from spiceowl.connector import (
    DEFAULT_CONNECTOR_PORT,
    candidate_connector_ports,
    describe_local_io_error,
    is_port_bind_error,
)
from spiceowl.domain.common import DomainError
from spiceowl.service import Controller


TOKEN_FILENAME = "server.token"
CODE_FILENAME = "server.code"
CONNECTION_INFO_FILENAME = "connection-info.txt"
PID_FILENAME = "server.pid"
PORT_FILENAME = "server.port"
LAST_PORT_FILENAME = "server.last_port"
LOG_FILENAME = "server.log"
JUMP_FILENAME = "server.jump"
LAB_CONFIG_FILENAME = "lab-config.json"
MIN_TOKEN_LEN = 16
MAX_TOKEN_LEN = 256
_MULTIUSER_PORT_BASE = 18800
_MULTIUSER_PORT_SPAN = 9000


def load_lab_config() -> dict:
    """Read optional shared lab defaults (`lab-config.json`) placed by IT / lab admin."""
    candidates: list[Path] = []
    env_cfg = (os.environ.get("SPICEOWL_LAB_CONFIG") or "").strip()
    if env_cfg:
        candidates.append(Path(env_cfg).expanduser())
    try:
        # Bundle/shared layout: <prefix>/src/spiceowl/server_cli.py -> <prefix>/lab-config.json
        candidates.append(Path(__file__).resolve().parents[3] / LAB_CONFIG_FILENAME)
        candidates.append(Path(__file__).resolve().parents[2] / LAB_CONFIG_FILENAME)
    except IndexError:
        pass
    if not IS_WINDOWS:
        candidates.append(Path("/etc/spiceowl") / LAB_CONFIG_FILENAME)
    for path in candidates:
        try:
            if not path.is_file() or path.stat().st_size > 16384:
                continue
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except (OSError, ValueError):
            continue
    return {}


def resolve_server_jump_host(data_dir: str | Path, *, explicit_jump: str | None = None) -> str | None:
    """Resolve preset lab jump host from CLI flag, SPICEOWL_JUMP_HOST, server.jump, or shared lab-config.json."""
    state_root = Path(data_dir).expanduser().resolve()
    jump_path = state_root / JUMP_FILENAME
    if explicit_jump is not None:
        cleaned = str(explicit_jump).strip()
        if not cleaned or cleaned.lower() in ("none", "off", "clear"):
            try:
                jump_path.unlink(missing_ok=True)
            except OSError:
                pass
            return None
        state_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        jump_path.write_text(cleaned + "\n", encoding="utf-8")
        chmod_private(jump_path, 0o600)
        return cleaned
    env_jump = (os.environ.get("SPICEOWL_JUMP_HOST") or "").strip()
    if env_jump:
        return env_jump
    if jump_path.is_file():
        try:
            saved = jump_path.read_text(encoding="utf-8").strip()
            if saved:
                return saved
        except OSError:
            pass
    lab_jump = str(load_lab_config().get("jump_host") or "").strip()
    return lab_jump or None


def select_server_candidate_ports(
    requested_port: int,
    *,
    state_dir: Path | None = None,
    username: str | None = None,
    auto_fallback: bool = True,
) -> tuple[int, ...]:
    """Build a multi-user zero-collision port candidate sequence for shared lab servers.

    - Explicit non-default port or port 0: honored verbatim.
    - Default 8765 with auto_fallback=True:
      1. User's own previously bound port (`server.last_port`) for stability across restarts.
      2. Standard fallback ports (`8765, 18765, 28765, 38765, 48765`).
      3. Deterministic per-user port block inside `18800..27799` (64 probes) so
         dozens of students sharing one EDA server never collide and keep stable ports.
      4. Final safety fallback `0` (OS ephemeral port).
    """
    req = int(requested_port)
    if not auto_fallback or req != DEFAULT_CONNECTOR_PORT:
        return (req,)

    ordered: list[int] = []
    if state_dir is not None:
        try:
            lp = state_dir / LAST_PORT_FILENAME
            if lp.is_file():
                prev = int(lp.read_text(encoding="utf-8").strip())
                if 1024 <= prev <= 65535 and prev not in ordered:
                    ordered.append(prev)
        except (OSError, ValueError):
            pass

    for p in candidate_connector_ports(req):
        if p not in ordered:
            ordered.append(p)

    user_key = (username or "").strip() or getpass.getuser() or "user"
    offset = zlib.crc32(user_key.encode("utf-8")) % _MULTIUSER_PORT_SPAN
    for step in range(64):
        cand = _MULTIUSER_PORT_BASE + ((offset + step) % _MULTIUSER_PORT_SPAN)
        if cand not in ordered:
            ordered.append(cand)
    ordered.append(0)
    return tuple(ordered)


def _validate_token_value(raw: str) -> str:
    cleaned = raw.strip()
    if not (MIN_TOKEN_LEN <= len(cleaned) <= MAX_TOKEN_LEN):
        raise DomainError(
            f"Server login token must be between {MIN_TOKEN_LEN} and {MAX_TOKEN_LEN} characters.",
            "invalid_server_token",
        )
    if any(ch.isspace() or ord(ch) < 33 or ord(ch) > 126 for ch in cleaned):
        raise DomainError(
            "Server login token must contain only printable ASCII characters without spaces.",
            "invalid_server_token",
        )
    return cleaned


def ensure_server_token(data_dir: str | Path, *, reset: bool = False) -> tuple[str, Path, bool]:
    """Load or create a persistent owner-private login token for `spiceowl-server`."""
    state_root = Path(data_dir).expanduser().resolve()
    state_root.mkdir(parents=True, exist_ok=True, mode=0o700)
    token_path = state_root / TOKEN_FILENAME

    env_token = os.environ.get("SPICEOWL_SERVER_TOKEN")
    if env_token and not reset:
        return _validate_token_value(env_token), token_path, False

    if token_path.is_symlink():
        raise DomainError("Server token file cannot be a symbolic link.", "invalid_server_token")

    if not reset and token_path.is_file():
        lines = [ln.strip() for ln in token_path.read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.strip().startswith("#")]
        if lines:
            return _validate_token_value(lines[0]), token_path, False

    new_token = f"spw_{secrets.token_urlsafe(32)}"
    _write_private_text_atomic(state_root, token_path, new_token + "\n")
    return new_token, token_path, True


def _write_private_text_atomic(state_root: Path, target_path: Path, text: str) -> None:
    state_root.mkdir(parents=True, exist_ok=True, mode=0o700)
    temp_path = state_root / f".{target_path.name}.{secrets.token_hex(6)}.tmp"
    fd = os.open(temp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        chmod_private(temp_path, 0o600)
        temp_path.replace(target_path)
        chmod_private(target_path, 0o600)
    finally:
        temp_path.unlink(missing_ok=True)


def persist_connect_code_files(
    data_dir: str | Path,
    *,
    token: str,
    connect_code: str,
    token_path: Path | None = None,
) -> Path:
    """Save the one-line connect code into both `server.code` and line 2 of `server.token` (mode 0600)."""
    state_root = Path(data_dir).expanduser().resolve()
    code_path = state_root / CODE_FILENAME
    tok_path = token_path or (state_root / TOKEN_FILENAME)
    clean_code = str(connect_code or "").strip()
    if clean_code:
        if not code_path.is_symlink():
            _write_private_text_atomic(state_root, code_path, clean_code + "\n")
        if not os.environ.get("SPICEOWL_SERVER_TOKEN") and not tok_path.is_symlink():
            _write_private_text_atomic(state_root, tok_path, f"{token.strip()}\n{clean_code}\n")
    return code_path


def persist_connection_info_file(data_dir: str | Path, text: str) -> Path:
    """Save the complete startup connection banner to `<data_dir>/connection-info.txt` (mode 0600)."""
    state_root = Path(data_dir).expanduser().resolve()
    info_path = state_root / CONNECTION_INFO_FILENAME
    if not info_path.is_symlink():
        _write_private_text_atomic(state_root, info_path, text.rstrip("\n") + "\n")
    return info_path


def _local_identity() -> tuple[str, str]:
    """Match `/bin/hostname` and `/usr/bin/id -un` used by host verification probes."""
    host = ""
    user = ""
    if not IS_WINDOWS:
        for cmd, idx in (("/bin/hostname", 0), ("/usr/bin/id", 1)):
            try:
                args = [cmd] if idx == 0 else [cmd, "-un"]
                res = subprocess.run(args, capture_output=True, text=True, timeout=3, check=False)
                val = (res.stdout or "").strip()
                if res.returncode == 0 and val:
                    if idx == 0:
                        host = val
                    else:
                        user = val
            except (OSError, subprocess.SubprocessError):
                pass
    if not host:
        try:
            host = socket.gethostname() or "eda-server"
        except OSError:
            host = "eda-server"
    if not user:
        try:
            user = getpass.getuser() or "user"
        except Exception:
            user = "user"
    return host, user


def discover_local_eda_tools() -> list[dict]:
    """Find schema-valid local EDA executables on PATH (spectre / virtuoso / ngspice)."""
    if IS_WINDOWS:
        return []
    found: list[dict] = []
    for kind in ("spectre", "virtuoso", "ngspice"):
        exe = shutil.which(kind)
        if not exe:
            continue
        try:
            cand = str(Path(exe))
            found.append(validate_tool({"kind": kind, "executable": cand}))
        except (DomainError, OSError):
            continue
    return found


def register_local_eda_host(hosts, *, probe: bool = True) -> dict | None:
    """Idempotently register and probe this POSIX server as a direct zero-SSH compute host."""
    if IS_WINDOWS:
        return None
    hostname, username = _local_identity()
    host_id = re.sub(r"[^A-Za-z0-9_-]", "-", hostname).strip("-") or "local-eda"
    if not host_id[0].isalnum():
        host_id = "h-" + host_id
    host_id = host_id[:96]
    tools = discover_local_eda_tools()

    # Preserve existing local registration if already bound to this host/user.
    for existing in hosts.store.list("host"):
        if (
            existing.get("ssh_target") == LOCAL_SSH_TARGET
            and existing.get("expected_host") == hostname
            and existing.get("expected_user") == username
        ):
            target_id = existing["host_id"]
            if probe:
                try:
                    hosts.probe(target_id)
                except Exception:
                    pass
                try:
                    hosts.resources(target_id)
                except Exception:
                    pass
            return hosts.inspect(target_id)

    profile = {
        "schema": "spiceowl.host.v1",
        "host_id": host_id,
        "label": f"{hostname} (本机算力)",
        "ssh_target": LOCAL_SSH_TARGET,
        "expected_host": hostname,
        "expected_user": username,
        "tools": tools,
    }
    try:
        hosts.register(profile)
    except DomainError as exc:
        if exc.code != "conflict":
            return None
        alt_id = f"local-{host_id}"[:96]
        profile["host_id"] = alt_id
        try:
            hosts.register(profile)
            host_id = alt_id
        except DomainError:
            return None

    if probe:
        try:
            hosts.probe(host_id)
        except Exception:
            pass
        try:
            hosts.resources(host_id)
        except Exception:
            pass
    try:
        return hosts.inspect(host_id)
    except DomainError:
        return None


def detect_lan_ipv4() -> list[str]:
    """Discover non-loopback local IPv4 addresses without sending external traffic."""
    candidates: list[str] = []
    for probe_ip in ("10.255.255.255", "192.0.2.1"):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect((probe_ip, 1))
            addr = sock.getsockname()[0]
            if addr and not addr.startswith(("127.", "169.254.", "0.")) and addr not in candidates:
                candidates.append(addr)
        except OSError:
            pass
        finally:
            try:
                sock.close()
            except OSError:
                pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET, socket.SOCK_STREAM):
            addr = info[4][0]
            if addr and not addr.startswith(("127.", "169.254.", "0.")) and addr not in candidates:
                candidates.append(addr)
    except OSError:
        pass
    return candidates


def _safe_print(text: str) -> None:
    """Print text safely even under GBK / ASCII / C locales without UnicodeEncodeError."""
    try:
        print(text, flush=True)
    except UnicodeEncodeError:
        enc = getattr(sys.stdout, "encoding", None) or "utf-8"
        safe = text.encode(enc, errors="replace").decode(enc, errors="replace")
        print(safe, flush=True)


def format_startup_banner(
    *,
    port: int,
    token: str,
    token_path: Path,
    data_dir: Path,
    lan_ips: list[str],
    hostname: str,
    username: str,
    local_host_id: str | None = None,
    jump_host: str | None = None,
) -> str:
    from spiceowl.remote_client import encode_connect_code

    primary_host = lan_ips[0] if lan_ips else hostname
    connect_code = ""
    try:
        connect_code = encode_connect_code(
            name=hostname,
            host=primary_host,
            ips=lan_ips,
            user=username,
            port=port,
            token=token,
            jump_host=jump_host,
        )
    except Exception:
        connect_code = ""

    lines = [
        "============================================================",
        f"  SpiceOwl Server v{__version__} 已启动 (远程服务模式 / 零客户端下载)",
        "============================================================",
    ]
    if local_host_id:
        lines.append(f"  - 本机 EDA 算力已自动纳管：{local_host_id} (零 SSH 直跑)")
    if connect_code:
        lines.append("  - 一键连接码（复制整行，网页端粘贴或执行 spiceowl open <连接码> 自动配置）：")
        lines.append(f"      {connect_code}")
    if jump_host:
        lines.append(f"  - 预设跳板机：    {jump_host}（已写入连接码）")
    if lan_ips:
        for ip in lan_ips[:3]:
            lines.append(f"  - 内网浏览器直连：http://{ip}:{port}")
    lines.append(f"  - 本机地址：      http://127.0.0.1:{port}")
    lines.append(f"  - 端口号 / 口令（已记住主机时，网页端或 CLI 只需输入此两项）：")
    lines.append(f"      端口: {port}   口令: {token}")
    lines.append(f"  - SSH 隧道转发（若机房防火墙未放行 {port} 端口，也可手动在个人电脑运行）：")
    lines.append(f"      ssh -N -L {port}:127.0.0.1:{port} {username}@{hostname}")
    lines.append(f"    或从外部打开官方网页：https://spiceowl-dev.github.io/spiceowl/")
    lines.append(f"  - 完整连接信息文件：{data_dir / CONNECTION_INFO_FILENAME}（可传回本机直接导入）")
    lines.append(f"  - 口令与连接码文件：{token_path}（第1行口令，第2行连接码）")
    lines.append(f"  - 纯连接码文件：    {data_dir / CODE_FILENAME}")
    lines.append(f"  - 数据目录：{data_dir}")
    lines.append("============================================================")
    return "\n".join(lines)


def _probe_local_server(port: int, *, timeout: float = 0.8) -> dict | None:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{int(port)}/health", timeout=timeout) as resp:
            if int(getattr(resp, "status", 0)) == 200:
                data = json.loads(resp.read().decode("utf-8"))
                if isinstance(data, dict) and data.get("ok") is True and data.get("product") == "spiceowl":
                    return data
    except (OSError, ValueError, urllib.error.URLError):
        pass
    return None


def _is_pid_alive(pid: int | None) -> bool:
    if not pid or pid <= 0:
        return False
    if IS_WINDOWS:
        return True
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _write_server_markers(state_dir: Path, *, pid: int, port: int) -> None:
    try:
        (state_dir / PID_FILENAME).write_text(f"{int(pid)}\n", encoding="utf-8")
        (state_dir / PORT_FILENAME).write_text(f"{int(port)}\n", encoding="utf-8")
        if int(port) > 0:
            (state_dir / LAST_PORT_FILENAME).write_text(f"{int(port)}\n", encoding="utf-8")
    except OSError:
        pass


def _cleanup_server_markers(state_dir: Path, *, pid: int) -> None:
    pid_path = state_dir / PID_FILENAME
    port_path = state_dir / PORT_FILENAME
    try:
        if pid_path.is_file() and pid_path.read_text(encoding="utf-8").strip() == str(int(pid)):
            pid_path.unlink(missing_ok=True)
            port_path.unlink(missing_ok=True)
    except OSError:
        pass


def _read_server_markers(state_dir: Path) -> tuple[int | None, int | None]:
    pid, port = None, None
    try:
        p = state_dir / PID_FILENAME
        if p.is_file():
            pid = int(p.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        pid = None
    try:
        pf = state_dir / PORT_FILENAME
        if pf.is_file():
            port = int(pf.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        port = None
    return pid, port


def server_status(*, data_dir: str | Path | None = None, port: int | None = None) -> dict:
    state_dir = Path(data_dir).expanduser().resolve() if data_dir is not None else default_state_dir("spiceowl")
    pid, recorded_port = _read_server_markers(state_dir)
    if port is not None:
        check_port = int(port)
        health = _probe_local_server(check_port)
        running = bool(health and health.get("server_mode") is True)
    else:
        # Multi-user isolation: NEVER mistake another student's server on port 8765 for our own.
        check_port = recorded_port
        if pid and recorded_port and _is_pid_alive(pid):
            health = _probe_local_server(recorded_port)
            running = bool(health and health.get("server_mode") is True)
        else:
            health = None
            running = False
    return {
        "running": running,
        "pid": pid if running else None,
        "port": check_port if running else recorded_port,
        "url": f"http://127.0.0.1:{check_port}" if (running and check_port) else None,
        "token_path": str(state_dir / TOKEN_FILENAME),
        "log_path": str(state_dir / LOG_FILENAME),
        "data_dir": str(state_dir),
        "health": health,
    }


def stop_server_daemon(*, data_dir: str | Path | None = None) -> dict:
    state_dir = Path(data_dir).expanduser().resolve() if data_dir is not None else default_state_dir("spiceowl")
    pid, recorded_port = _read_server_markers(state_dir)
    stopped = False
    if pid and pid > 0 and pid != os.getpid():
        if IS_WINDOWS:
            res = subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=5,
            )
            stopped = res.returncode == 0
        else:
            try:
                os.kill(pid, signal.SIGTERM)
                stopped = True
            except OSError:
                stopped = False
    if stopped and recorded_port:
        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline:
            if not _probe_local_server(recorded_port, timeout=0.35):
                break
            time.sleep(0.15)
    try:
        (state_dir / PID_FILENAME).unlink(missing_ok=True)
        (state_dir / PORT_FILENAME).unlink(missing_ok=True)
    except OSError:
        pass
    return {"stopped": stopped, "pid": pid, "port": recorded_port, "data_dir": str(state_dir)}


def start_server_daemon(
    *,
    port: int = DEFAULT_CONNECTOR_PORT,
    data_dir: str | Path | None = None,
    reset_token: bool = False,
    demo: bool = False,
    jump_host: str | None = None,
) -> dict:
    state_dir = Path(data_dir).expanduser().resolve() if data_dir is not None else default_state_dir("spiceowl")
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    resolved_jump = resolve_server_jump_host(state_dir, explicit_jump=jump_host)

    current = server_status(data_dir=state_dir)
    if current["running"] and not reset_token:
        tok, tok_path, _ = ensure_server_token(state_dir, reset=False)
        return current | {
            "already_running": True,
            "started": False,
            "token": tok,
            "token_path": str(tok_path),
            "lan_ips": detect_lan_ipv4(),
            "jump_host": resolved_jump,
        }
    if current["running"] and reset_token:
        stop_server_daemon(data_dir=state_dir)

    token, token_path, _ = ensure_server_token(state_dir, reset=reset_token)
    log_path = state_dir / LOG_FILENAME

    cmd = [
        sys.executable,
        "-m",
        "spiceowl.server_cli",
        "run",
        "--port",
        str(int(port)),
        "--data-dir",
        str(state_dir),
    ]
    if demo:
        cmd.append("--demo")
    if resolved_jump:
        cmd.extend(["--jump-host", resolved_jump])

    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    src_root = Path(__file__).resolve().parents[1]
    if (src_root / "spiceowl" / "__init__.py").is_file():
        existing_pp = env.get("PYTHONPATH", "")
        if str(src_root) not in existing_pp.split(os.pathsep):
            env["PYTHONPATH"] = str(src_root) + (os.pathsep + existing_pp if existing_pp else "")

    # Clear stale markers before spawning so readiness strictly matches THIS child's PID & port
    try:
        (state_dir / PID_FILENAME).unlink(missing_ok=True)
        (state_dir / PORT_FILENAME).unlink(missing_ok=True)
    except OSError:
        pass

    kwargs = popen_isolation_kwargs()
    if IS_WINDOWS:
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

    ready_port = None
    deadline = time.monotonic() + 15.0
    while time.monotonic() < deadline:
        rec_pid, rec_port = _read_server_markers(state_dir)
        if rec_pid == proc.pid and rec_port and rec_port > 0:
            h = _probe_local_server(rec_port, timeout=0.45)
            if h and h.get("server_mode") is True:
                ready_port = rec_port
                break
        if proc.poll() is not None:
            break
        time.sleep(0.2)

    log_tail = None
    if ready_port is None and log_path.is_file():
        try:
            log_tail = "\n".join(log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-20:])
        except OSError:
            pass

    return {
        "started": True,
        "already_running": False,
        "running": ready_port is not None,
        "pid": proc.pid,
        "port": ready_port,
        "url": f"http://127.0.0.1:{ready_port}" if ready_port else None,
        "lan_ips": detect_lan_ipv4(),
        "token": token,
        "token_path": str(token_path),
        "log_path": str(log_path),
        "log_tail": log_tail,
        "data_dir": str(state_dir),
        "jump_host": resolved_jump,
    }


def run_server(
    *,
    port: int = DEFAULT_CONNECTOR_PORT,
    data_dir: str | Path | None = None,
    reset_token: bool = False,
    demo: bool = False,
    bind_host: str = "0.0.0.0",
    auto_fallback: bool = True,
    register_local_host: bool = True,
    jump_host: str | None = None,
) -> int:
    if not 0 <= int(port) <= 65535:
        raise DomainError("Port must be between 0 and 65535.")
    state_dir = Path(data_dir).expanduser().resolve() if data_dir is not None else default_state_dir("spiceowl")
    token, token_path, _ = ensure_server_token(state_dir, reset=reset_token)
    resolved_jump = resolve_server_jump_host(state_dir, explicit_jump=jump_host)

    from spiceowl.web.server import make_server

    with Controller(state_dir, agent_mode="standalone") as app:
        if demo:
            app.seed_demo()
        local_host_id = None
        if register_local_host:
            # Register profile instantly before socket bind so HTTP /health comes up in <0.5s;
            # run live probe/resources asynchronously after binding to avoid blocking startup.
            rec = register_local_eda_host(app.hosts, probe=False)
            if isinstance(rec, dict):
                local_host_id = rec.get("host_id")

        _, username_for_ports = _local_identity()
        ports_to_try = select_server_candidate_ports(
            int(port),
            state_dir=app.store.directory,
            username=username_for_ports,
            auto_fallback=auto_fallback,
        )
        server = None
        for idx, candidate_port in enumerate(ports_to_try):
            try:
                server = make_server(
                    app,
                    candidate_port,
                    bind_host=bind_host,
                    auth_token=token,
                    remote_server=True,
                    enable_direct_exec=True,
                )
                break
            except OSError as exc:
                if not is_port_bind_error(exc) or idx == len(ports_to_try) - 1:
                    raise
                if idx < 3:
                    _safe_print(
                        f"[SpiceOwl Server] 端口 {candidate_port} 已被占用，自动顺延到空闲端口..."
                    )

        assert server is not None
        with server:
            bound_port = int(server.server_address[1])
            _write_server_markers(app.store.directory, pid=os.getpid(), port=bound_port)
            stop_probe_evt = threading.Event()
            if local_host_id:
                def _bg_probe_local(hid: str) -> None:
                    if stop_probe_evt.is_set() or getattr(app, "_closing", None) and app._closing.is_set():
                        return
                    try:
                        app.hosts.probe(hid)
                    except Exception:
                        pass
                    if stop_probe_evt.is_set() or getattr(app, "_closing", None) and app._closing.is_set():
                        return
                    try:
                        app.hosts.resources(hid)
                    except Exception:
                        pass

                threading.Thread(target=_bg_probe_local, args=(local_host_id,), daemon=True).start()
            hostname, username = _local_identity()
            lan_ips = detect_lan_ipv4()
            try:
                from spiceowl.remote_client import encode_connect_code
                live_code = encode_connect_code(
                    name=hostname,
                    host=lan_ips[0] if lan_ips else hostname,
                    ips=lan_ips,
                    user=username,
                    port=bound_port,
                    token=token,
                    jump_host=resolved_jump,
                )
                persist_connect_code_files(app.store.directory, token=token, connect_code=live_code, token_path=token_path)
            except Exception:
                pass
            banner = format_startup_banner(
                port=bound_port,
                token=token,
                token_path=token_path,
                data_dir=app.store.directory,
                lan_ips=lan_ips,
                hostname=hostname,
                username=username,
                local_host_id=local_host_id,
                jump_host=resolved_jump,
            )
            try:
                persist_connection_info_file(app.store.directory, banner)
            except OSError:
                pass
            _safe_print(banner)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                stop_probe_evt.set()
                _cleanup_server_markers(app.store.directory, pid=os.getpid())
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="spiceowl-server",
        description="Run or manage the persistent, authenticated SpiceOwl remote server.",
    )
    p.add_argument("--version", action="version", version=f"SpiceOwl Server {__version__}")
    p.add_argument("--port", type=int, default=DEFAULT_CONNECTOR_PORT, help="TCP port to listen on (default: 8765, auto-fallback if occupied).")
    p.add_argument(
        "--data-dir",
        default=str(default_state_dir("spiceowl")),
        help="Persistent state directory for runs, hosts, and server.token.",
    )
    p.add_argument("--jump-host", default=None, help="Optional lab jump host (e.g. 101.6.x.x) baked into connect codes.")
    p.add_argument("--reset-token", action="store_true", help="Generate a fresh persistent login token.")
    p.add_argument("--demo", action="store_true", help="Seed synthetic demo runs idempotently on startup.")

    sub = p.add_subparsers(dest="action")
    for name, help_text in (
        ("run", "Run SpiceOwl Server in the foreground."),
        ("start", "Start SpiceOwl Server as a persistent background daemon."),
        ("stop", "Stop the background SpiceOwl Server daemon."),
        ("status", "Check whether SpiceOwl Server is running."),
        ("logs", "Show the recent tail of server.log."),
        ("token", "Print (or rotate with --reset) the persistent login token."),
        ("code", "Print the copy-pasteable one-line connect code (spwlink1_...)."),
        ("info", "Print the full saved connection summary (connection-info.txt)."),
    ):
        sp = sub.add_parser(name, help=help_text)
        sp.add_argument("--data-dir", default=None, help="Override persistent state directory.")
        if name in ("run", "start", "status", "code"):
            sp.add_argument("--port", type=int, default=None, help="TCP port (default: 8765).")
        if name in ("run", "start", "code"):
            sp.add_argument("--jump-host", default=None, help="Optional lab jump host baked into connect codes (or 'none' to clear).")
        if name in ("run", "start"):
            sp.add_argument("--reset-token", action="store_true", help="Rotate login token before starting.")
            sp.add_argument("--demo", action="store_true", help="Seed synthetic demo runs.")
        if name == "logs":
            sp.add_argument("--lines", type=int, default=40, help="Number of trailing lines to show.")
        if name == "token":
            sp.add_argument("--reset", action="store_true", help="Generate and save a fresh login token.")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    action = args.action or "run"
    data_dir = getattr(args, "data_dir", None) or str(default_state_dir("spiceowl"))
    port = getattr(args, "port", None)
    effective_port = DEFAULT_CONNECTOR_PORT if port is None else int(port)
    reset_tok = bool(getattr(args, "reset_token", False) or getattr(args, "reset", False))
    demo = bool(getattr(args, "demo", False))
    jump_host = getattr(args, "jump_host", None)
    try:
        if action == "run":
            return run_server(
                port=effective_port,
                data_dir=data_dir,
                reset_token=reset_tok,
                demo=demo,
                jump_host=jump_host,
            )
        if action == "start":
            res = start_server_daemon(
                port=effective_port,
                data_dir=data_dir,
                reset_token=reset_tok,
                demo=demo,
                jump_host=jump_host,
            )
            if res.get("running"):
                hostname, username = _local_identity()
                if res.get("token"):
                    banner = format_startup_banner(
                        port=int(res["port"]),
                        token=str(res["token"]),
                        token_path=Path(str(res["token_path"])),
                        data_dir=Path(str(res["data_dir"])),
                        lan_ips=list(res.get("lan_ips") or detect_lan_ipv4()),
                        hostname=hostname,
                        username=username,
                        jump_host=res.get("jump_host"),
                    )
                    status_note = "已在后台运行" if res.get("already_running") else "后台常驻已就绪"
                    tail_line = f"  {status_note} (PID {res['pid']})，日志：{res['log_path']}"
                    try:
                        persist_connection_info_file(Path(str(res["data_dir"])), banner + "\n" + tail_line)
                    except OSError:
                        pass
                    _safe_print(banner)
                    _safe_print(tail_line)
                else:
                    _safe_print(f"SpiceOwl Server 已在后台运行：http://127.0.0.1:{res['port']} (PID {res['pid']})")
                return 0
            _safe_print(json.dumps(res, indent=2, ensure_ascii=False))
            return 1
        if action == "code":
            from spiceowl.remote_client import encode_connect_code
            state_root = Path(data_dir).expanduser().resolve()
            tok, tok_path, _ = ensure_server_token(state_root, reset=False)
            _, rec_port = _read_server_markers(state_root)
            code_port = int(port) if port is not None else (rec_port or DEFAULT_CONNECTOR_PORT)
            resolved_jump = resolve_server_jump_host(state_root, explicit_jump=jump_host)
            hostname, username = _local_identity()
            lan_ips = detect_lan_ipv4()
            code = encode_connect_code(
                name=hostname,
                host=lan_ips[0] if lan_ips else hostname,
                ips=lan_ips,
                user=username,
                port=code_port,
                token=tok,
                jump_host=resolved_jump,
            )
            persist_connect_code_files(state_root, token=tok, connect_code=code, token_path=tok_path)
            banner = format_startup_banner(
                port=code_port,
                token=tok,
                token_path=tok_path,
                data_dir=state_root,
                lan_ips=lan_ips,
                hostname=hostname,
                username=username,
                jump_host=resolved_jump,
            )
            try:
                persist_connection_info_file(state_root, banner)
            except OSError:
                pass
            _safe_print(code)
            return 0
        if action == "info":
            state_root = Path(data_dir).expanduser().resolve()
            info_path = state_root / CONNECTION_INFO_FILENAME
            if info_path.is_file():
                _safe_print(info_path.read_text(encoding="utf-8", errors="replace").rstrip("\n"))
                return 0
            tok, tok_path, _ = ensure_server_token(state_root, reset=False)
            _, rec_port = _read_server_markers(state_root)
            info_port = rec_port or DEFAULT_CONNECTOR_PORT
            resolved_jump = resolve_server_jump_host(state_root)
            hostname, username = _local_identity()
            banner = format_startup_banner(
                port=info_port,
                token=tok,
                token_path=tok_path,
                data_dir=state_root,
                lan_ips=detect_lan_ipv4(),
                hostname=hostname,
                username=username,
                jump_host=resolved_jump,
            )
            persist_connection_info_file(state_root, banner)
            _safe_print(banner)
            return 0
        if action == "stop":
            res = stop_server_daemon(data_dir=data_dir)
            _safe_print(json.dumps(res, indent=2, ensure_ascii=False))
            return 0
        if action == "status":
            res = server_status(data_dir=data_dir, port=port)
            _safe_print(json.dumps(res, indent=2, ensure_ascii=False))
            return 0 if res["running"] else 1
        if action == "logs":
            log_path = Path(data_dir).expanduser().resolve() / LOG_FILENAME
            if not log_path.is_file():
                _safe_print(f"No server log yet at {log_path}")
                return 0
            lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
            tail = lines[-max(1, int(args.lines)):]
            _safe_print("\n".join(tail))
            return 0
        if action == "token":
            tok, tok_path, rotated = ensure_server_token(data_dir, reset=reset_tok)
            _safe_print(tok)
            if rotated:
                _safe_print(f"(已生成并保存至 {tok_path}，如后台服务正在运行请重启生效)")
            return 0
        return 0
    except (DomainError, OSError) as exc:
        if isinstance(exc, DomainError):
            error_obj = {"code": exc.code, "message": str(exc)}
        else:
            error_obj = describe_local_io_error(exc, port=effective_port)
        print(json.dumps({"error": error_obj}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
