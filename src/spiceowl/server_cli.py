"""Zero-config remote SpiceOwl Server entry point (`spiceowl-server --port 8765`).

Starts a persistent, authenticated SpiceOwl control plane on a Linux/EDA server
so engineers can connect directly from any browser without installing anything
on their personal computer:
- Binds 0.0.0.0:<port> by default (reachable over LAN/VPN and via `ssh -L`).
- Serves the built-in SpiceOwl Web UI on `/` AND allows official external web
  origins (CORS + Authorization: Bearer / X-SpiceOwl-Token).
- Auto-generates and persists an owner-private login token in
  `<data_dir>/server.token` (mode 0600) so restarts never break logins.
- Enforces authentication on every `/api/*` and `/ssh/setup` endpoint.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
from pathlib import Path
import secrets
import socket
import sys

from spiceowl import __version__
from spiceowl._platform import chmod_private, default_state_dir
from spiceowl.connector import describe_local_io_error
from spiceowl.domain.common import DomainError
from spiceowl.service import Controller


TOKEN_FILENAME = "server.token"
MIN_TOKEN_LEN = 16
MAX_TOKEN_LEN = 256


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
    """Load or create a persistent owner-private login token for `spiceowl-server`.

    Returns ``(token, token_path, created_new)``.
    If ``SPICEOWL_SERVER_TOKEN`` is set in the environment (and ``reset`` is
    False), that value is used without modifying disk state.
    """
    state_root = Path(data_dir).expanduser().resolve()
    state_root.mkdir(parents=True, exist_ok=True, mode=0o700)
    token_path = state_root / TOKEN_FILENAME

    env_token = os.environ.get("SPICEOWL_SERVER_TOKEN")
    if env_token and not reset:
        return _validate_token_value(env_token), token_path, False

    if token_path.is_symlink():
        raise DomainError("Server token file cannot be a symbolic link.", "invalid_server_token")

    if not reset and token_path.is_file():
        existing = token_path.read_text(encoding="utf-8").strip()
        if existing:
            return _validate_token_value(existing), token_path, False

    new_token = f"spw_{secrets.token_urlsafe(32)}"
    temp_path = state_root / f".{TOKEN_FILENAME}.{secrets.token_hex(6)}.tmp"
    fd = os.open(temp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(new_token + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        chmod_private(temp_path, 0o600)
        temp_path.replace(token_path)
        chmod_private(token_path, 0o600)
    finally:
        temp_path.unlink(missing_ok=True)
    return new_token, token_path, True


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
) -> str:
    lines = [
        "============================================================",
        f"  SpiceOwl Server v{__version__} 已启动 (远程服务模式 / 零客户端下载)",
        "============================================================",
    ]
    if lan_ips:
        for ip in lan_ips[:3]:
            lines.append(f"  - 内网浏览器直连：http://{ip}:{port}")
    lines.append(f"  - 本机地址：      http://127.0.0.1:{port}")
    lines.append(f"  - SSH 隧道转发（若机房防火墙未放行 {port} 端口，在个人电脑终端运行）：")
    lines.append(f"      ssh -N -L {port}:127.0.0.1:{port} {username}@{hostname}")
    lines.append(f"    隧道建立后浏览器打开：http://127.0.0.1:{port}")
    lines.append("    或从外部打开官方网页：https://spiceowl-dev.github.io/spiceowl/")
    lines.append("  - 网页登录口令（已持久化保存，重启不变）：")
    lines.append(f"      {token}")
    lines.append(f"  - 口令文件：{token_path}")
    lines.append(f"  - 数据目录：{data_dir}")
    lines.append("============================================================")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="spiceowl-server",
        description="Run the persistent, authenticated SpiceOwl remote server (0.0.0.0, built-in Web UI, persistent login token).",
    )
    p.add_argument("--version", action="version", version=f"SpiceOwl Server {__version__}")
    p.add_argument("--port", type=int, default=8765, help="TCP port to listen on (default: 8765).")
    p.add_argument(
        "--data-dir",
        default=str(default_state_dir("spiceowl")),
        help="Persistent state directory for runs, hosts, and server.token.",
    )
    p.add_argument(
        "--reset-token",
        action="store_true",
        help="Generate a fresh persistent login token before starting.",
    )
    p.add_argument(
        "--demo",
        action="store_true",
        help="Seed synthetic demo runs idempotently on startup.",
    )
    return p


def run_server(
    *,
    port: int = 8765,
    data_dir: str | Path | None = None,
    reset_token: bool = False,
    demo: bool = False,
    bind_host: str = "0.0.0.0",
) -> int:
    if not 0 <= int(port) <= 65535:
        raise DomainError("Port must be between 0 and 65535.")
    state_dir = Path(data_dir).expanduser().resolve() if data_dir is not None else default_state_dir("spiceowl")
    token, token_path, _ = ensure_server_token(state_dir, reset=reset_token)

    from spiceowl.web.server import make_server

    with Controller(state_dir, agent_mode="standalone") as app:
        if demo:
            app.seed_demo()
        with make_server(
            app,
            int(port),
            bind_host=bind_host,
            auth_token=token,
            remote_server=True,
            enable_direct_exec=True,
        ) as server:
            bound_port = int(server.server_address[1])
            try:
                username = getpass.getuser()
            except Exception:
                username = "user"
            try:
                hostname = socket.gethostname() or "eda-server"
            except OSError:
                hostname = "eda-server"
            banner = format_startup_banner(
                port=bound_port,
                token=token,
                token_path=token_path,
                data_dir=app.store.directory,
                lan_ips=detect_lan_ipv4(),
                hostname=hostname,
                username=username,
            )
            _safe_print(banner)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return run_server(
            port=args.port,
            data_dir=args.data_dir,
            reset_token=bool(args.reset_token),
            demo=bool(args.demo),
        )
    except (DomainError, OSError) as exc:
        if isinstance(exc, DomainError):
            error_obj = {"code": exc.code, "message": str(exc)}
        else:
            error_obj = describe_local_io_error(exc, port=getattr(args, "port", None))
        print(json.dumps({"error": error_obj}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
