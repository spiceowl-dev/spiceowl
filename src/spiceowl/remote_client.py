"""Lightweight thin CLI client for connecting to remote SpiceOwl Servers.

Zero heavy dependencies: this module never imports SQLite, Controller, or the
simulation engine. It only:
  1. Stores server profiles and cached `/api/v1/discovery` API catalogs in
     `~/.spiceowl/servers.json`.
  2. Automatically opens an ephemeral-port OpenSSH tunnel (handling jump hosts
     and legacy `ssh-rsa` servers cleanly) with zero hardcoded local ports.
  3. Launches the decoupled Web UI in the system browser with a one-time
     `#token=` fragment (never sent over the network, cleared immediately by
     `app.js`).
  4. Provides a thin standard HTTP API caller (`spiceowl remote api ...`) for
     terminal workflows and local Codex / Claude Code agents.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shlex
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser

from spiceowl._platform import chmod_private, resolve_ssh_executable
from spiceowl.domain.common import DomainError, utcnow


REGISTRY_SCHEMA = "spiceowl.remote-registry.v1"
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_SSH_PART_RE = re.compile(r"^[A-Za-z0-9_@.:-]{1,240}$")


def default_client_dir() -> Path:
    override = os.environ.get("SPICEOWL_CLIENT_DIR")
    if override:
        return Path(override).expanduser().resolve()
    return (Path.home() / ".spiceowl").resolve()


def default_registry_path() -> Path:
    override = os.environ.get("SPICEOWL_CLIENT_CONFIG")
    if override:
        return Path(override).expanduser().resolve()
    return default_client_dir() / "servers.json"


def _active_tunnels_path(registry_path: Path) -> Path:
    return registry_path.parent / "active-tunnels.json"


def load_registry(registry_path: Path | None = None) -> dict:
    path = registry_path or default_registry_path()
    if not path.is_file():
        return {"schema": REGISTRY_SCHEMA, "default": None, "servers": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("servers"), dict):
            return {
                "schema": REGISTRY_SCHEMA,
                "default": data.get("default"),
                "servers": dict(data["servers"]),
            }
    except (OSError, ValueError):
        pass
    return {"schema": REGISTRY_SCHEMA, "default": None, "servers": {}}


def save_registry(data: dict, registry_path: Path | None = None) -> Path:
    path = registry_path or default_registry_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    payload = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
        chmod_private(tmp, 0o600)
        tmp.replace(path)
        chmod_private(path, 0o600)
    finally:
        tmp.unlink(missing_ok=True)
    return path


def _validate_name(name: str) -> str:
    cleaned = str(name or "").strip()
    if not _NAME_RE.fullmatch(cleaned):
        raise DomainError("Server profile name must be 1–64 alphanumeric/._- characters.", "invalid_server_profile")
    return cleaned


def _validate_ssh_spec(value: str, label: str) -> str:
    cleaned = str(value or "").strip()
    if not cleaned or cleaned.startswith("-") or not _SSH_PART_RE.fullmatch(cleaned):
        raise DomainError(f"Invalid {label}.", "invalid_server_profile")
    return cleaned


def _extract_host_part(target: str) -> str:
    return target.rsplit("@", 1)[-1]


def add_server_profile(
    name: str,
    *,
    url: str | None = None,
    ssh_target: str | None = None,
    jump_host: str | None = None,
    tunnel_mode: str | None = None,
    remote_port: int = 8765,
    token: str | None = None,
    legacy_rsa: bool = False,
    make_default: bool = True,
    registry_path: Path | None = None,
) -> dict:
    """Save or update a lightweight remote SpiceOwl Server profile."""
    profile_name = _validate_name(name)
    if not url and not ssh_target:
        raise DomainError("Provide either --url (direct access) or --target (SSH tunnel).", "invalid_server_profile")
    if not (1 <= int(remote_port) <= 65535):
        raise DomainError("Remote port must be between 1 and 65535.", "invalid_server_profile")

    reg = load_registry(registry_path)
    existing = reg["servers"].get(profile_name) or {}

    if url:
        clean_url = str(url).strip().rstrip("/")
        if not clean_url.startswith(("http://", "https://")):
            raise DomainError("Direct server --url must start with http:// or https://.", "invalid_server_profile")
        profile = {
            "name": profile_name,
            "mode": "direct_url",
            "url": clean_url,
            "ssh_target": None,
            "jump_host": None,
            "tunnel_mode": None,
            "remote_port": int(remote_port),
            "legacy_rsa": False,
            "token": (token.strip() if isinstance(token, str) and token.strip() else existing.get("token")),
            "discovery": existing.get("discovery"),
            "updated_at": utcnow(),
        }
    else:
        clean_target = _validate_ssh_spec(ssh_target or "", "SSH target")
        clean_jump = _validate_ssh_spec(jump_host, "jump host") if jump_host else None
        effective_tunnel = tunnel_mode or ("jump_direct" if clean_jump else "direct_ssh")
        if effective_tunnel not in ("jump_direct", "proxy_jump", "direct_ssh"):
            raise DomainError("tunnel_mode must be jump_direct, proxy_jump, or direct_ssh.", "invalid_server_profile")
        profile = {
            "name": profile_name,
            "mode": "ssh_tunnel",
            "url": None,
            "ssh_target": clean_target,
            "jump_host": clean_jump,
            "tunnel_mode": effective_tunnel,
            "remote_port": int(remote_port),
            "legacy_rsa": bool(legacy_rsa),
            "token": (token.strip() if isinstance(token, str) and token.strip() else existing.get("token")),
            "discovery": existing.get("discovery"),
            "updated_at": utcnow(),
        }

    reg["servers"][profile_name] = profile
    if make_default or not reg.get("default"):
        reg["default"] = profile_name
    saved_path = save_registry(reg, registry_path)
    return {
        "profile": _redact_profile(profile),
        "default": reg["default"],
        "registry_path": str(saved_path),
    }


def _redact_profile(profile: dict) -> dict:
    out = dict(profile)
    tok = out.get("token")
    out["has_token"] = bool(tok)
    if tok:
        out["token"] = tok[:8] + "..." if len(tok) > 12 else "***"
    return out


def list_server_profiles(*, registry_path: Path | None = None) -> dict:
    reg = load_registry(registry_path)
    return {
        "default": reg.get("default"),
        "servers": [_redact_profile(p) for p in reg["servers"].values()],
    }


def remove_server_profile(name: str, *, registry_path: Path | None = None) -> dict:
    profile_name = _validate_name(name)
    reg = load_registry(registry_path)
    removed = reg["servers"].pop(profile_name, None) is not None
    if reg.get("default") == profile_name:
        reg["default"] = next(iter(reg["servers"]), None)
    save_registry(reg, registry_path)
    return {"removed": removed, "name": profile_name, "default": reg["default"]}


def resolve_profile(name: str | None = None, *, registry_path: Path | None = None) -> dict:
    reg = load_registry(registry_path)
    target_name = name or reg.get("default")
    if not target_name:
        raise DomainError(
            "No remote SpiceOwl Server configured yet. Run 'spiceowl remote add <name> ...' first.",
            "server_profile_missing",
        )
    profile = reg["servers"].get(target_name)
    if not profile:
        raise DomainError(f"Unknown remote server profile '{target_name}'.", "not_found")
    return profile


def pick_free_loopback_port() -> int:
    """Ask the OS for an ephemeral free port on 127.0.0.1 (avoids WinError 10013/8765 clashes)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])
    finally:
        try:
            sock.close()
        except OSError:
            pass


def build_ssh_tunnel_argv(profile: dict, local_port: int, *, ssh_executable: str | None = None) -> list[str]:
    """Construct the exact OpenSSH port-forwarding command for a saved server profile."""
    ssh_bin = ssh_executable or resolve_ssh_executable()
    remote_port = int(profile.get("remote_port") or 8765)
    target = str(profile.get("ssh_target") or "")
    jump = profile.get("jump_host")
    tunnel_mode = profile.get("tunnel_mode") or ("jump_direct" if jump else "direct_ssh")
    legacy_rsa = bool(profile.get("legacy_rsa"))

    argv = [
        ssh_bin,
        "-N",
        "-o", "ExitOnForwardFailure=yes",
        "-o", "ServerAliveInterval=30",
        "-o", "ServerAliveCountMax=3",
    ]
    rsa_opts: list[str] = []
    if legacy_rsa:
        rsa_opts = [
            "-o", "HostKeyAlgorithms=+ssh-rsa",
            "-o", "PubkeyAcceptedAlgorithms=+ssh-rsa",
        ]
        argv.extend(rsa_opts)

    if jump and tunnel_mode == "jump_direct":
        target_host = _extract_host_part(target)
        argv.extend(["-L", f"127.0.0.1:{int(local_port)}:{target_host}:{remote_port}", str(jump)])
        return argv

    if jump and tunnel_mode == "proxy_jump":
        proxy_parts = [ssh_bin, *rsa_opts, "-W", "%h:%p", str(jump)]
        proxy_cmd = " ".join(shlex.quote(p) for p in proxy_parts)
        argv.extend(["-o", f"ProxyCommand={proxy_cmd}"])
        argv.extend(["-L", f"127.0.0.1:{int(local_port)}:127.0.0.1:{remote_port}", target])
        return argv

    argv.extend(["-L", f"127.0.0.1:{int(local_port)}:127.0.0.1:{remote_port}", target])
    return argv


def probe_remote_health(base_url: str, *, timeout: float = 1.0) -> dict | None:
    try:
        with urllib.request.urlopen(f"{base_url.rstrip('/')}/health", timeout=timeout) as resp:
            if int(getattr(resp, "status", 0)) == 200:
                data = json.loads(resp.read().decode("utf-8"))
                if isinstance(data, dict) and data.get("ok") is True and data.get("product") == "spiceowl":
                    return data
    except (OSError, ValueError, urllib.error.URLError):
        pass
    return None


def call_remote_api(
    base_url: str,
    method: str,
    path: str,
    *,
    token: str | None = None,
    body: dict | None = None,
    timeout: float = 15.0,
) -> dict:
    """Execute one bounded standard HTTP JSON request against a SpiceOwl Server."""
    verb = str(method or "GET").upper()
    if verb not in ("GET", "POST", "PUT", "PATCH", "DELETE"):
        raise DomainError(f"Unsupported HTTP method '{verb}'.", "invalid_request")
    rel_path = path if path.startswith("/") else "/" + path
    url = base_url.rstrip("/") + rel_path
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
        headers["X-SpiceOwl-Token"] = token
    payload = None
    if verb != "GET":
        headers["Content-Type"] = "application/json"
        payload = json.dumps(body if body is not None else {}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=payload, headers=headers, method=verb)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return json.loads(raw.decode("utf-8")) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            err_data = json.loads(raw.decode("utf-8"))
            err_obj = err_data.get("error") if isinstance(err_data, dict) else None
            if isinstance(err_obj, dict):
                raise DomainError(
                    str(err_obj.get("message") or f"HTTP {exc.code}"),
                    str(err_obj.get("code") or f"http_{exc.code}"),
                ) from None
        except ValueError:
            pass
        raise DomainError(f"Remote server returned HTTP {exc.code}.", f"http_{exc.code}") from None
    except (OSError, urllib.error.URLError) as exc:
        raise DomainError(f"Cannot reach SpiceOwl Server at {base_url}: {exc}", "remote_unreachable") from None


def sync_discovery(
    name: str | None = None,
    *,
    base_url: str | None = None,
    registry_path: Path | None = None,
) -> dict:
    """Query `/api/v1/discovery` and cache the standard API list in local registry."""
    reg = load_registry(registry_path)
    profile = resolve_profile(name, registry_path=registry_path)
    target_url = base_url or _resolve_live_base_url(profile, registry_path=registry_path)
    token = profile.get("token")
    res = call_remote_api(target_url, "GET", "/api/v1/discovery", token=token, timeout=6.0)
    data = res.get("data") if isinstance(res, dict) and isinstance(res.get("data"), dict) else res
    reg["servers"][profile["name"]]["discovery"] = {
        "synced_at": utcnow(),
        "version": data.get("version"),
        "api_version": data.get("api_version"),
        "capabilities": data.get("capabilities"),
        "endpoints": data.get("endpoints"),
    }
    save_registry(reg, registry_path)
    return reg["servers"][profile["name"]]["discovery"]


def _load_active_tunnels(registry_path: Path) -> dict:
    p = _active_tunnels_path(registry_path)
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_active_tunnel(registry_path: Path, name: str, entry: dict | None) -> None:
    p = _active_tunnels_path(registry_path)
    tunnels = _load_active_tunnels(registry_path)
    if entry is None:
        tunnels.pop(name, None)
    else:
        tunnels[name] = entry
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        p.write_text(json.dumps(tunnels, indent=2) + "\n", encoding="utf-8")
        chmod_private(p, 0o600)
    except OSError:
        pass


def _resolve_live_base_url(profile: dict, *, registry_path: Path | None = None) -> str:
    if profile.get("mode") == "direct_url" and profile.get("url"):
        return str(profile["url"]).rstrip("/")
    reg_path = registry_path or default_registry_path()
    tunnels = _load_active_tunnels(reg_path)
    active = tunnels.get(profile["name"])
    if isinstance(active, dict) and active.get("url"):
        if probe_remote_health(str(active["url"]), timeout=0.6):
            return str(active["url"]).rstrip("/")
    raise DomainError(
        f"No active SSH tunnel for '{profile['name']}'. Run 'spiceowl open {profile['name']}' first.",
        "tunnel_not_running",
    )


def open_remote_server(
    name: str | None = None,
    *,
    no_browser: bool = False,
    registry_path: Path | None = None,
) -> int:
    """Open a configured remote SpiceOwl Server (auto SSH tunnel + API discovery + auto-login browser)."""
    reg_path = registry_path or default_registry_path()
    profile = resolve_profile(name, registry_path=reg_path)
    token = profile.get("token") or ""

    def _browser_url(base: str) -> str:
        if token:
            return f"{base.rstrip('/')}/#token={token}"
        return base.rstrip("/") + "/"

    if profile.get("mode") == "direct_url":
        base = str(profile["url"]).rstrip("/")
        health = probe_remote_health(base, timeout=3.0)
        if not health:
            raise DomainError(f"SpiceOwl Server at {base} is not reachable.", "remote_unreachable")
        if token:
            try:
                disc = sync_discovery(profile["name"], base_url=base, registry_path=reg_path)
                print(f"Synced {len(disc.get('endpoints') or {})} API endpoints from {base}", flush=True)
            except DomainError:
                pass
        print(f"SpiceOwl Server ready: {base}", flush=True)
        if not no_browser:
            webbrowser.open(_browser_url(base))
        return 0

    # Reuse existing live tunnel if already open for this profile
    tunnels = _load_active_tunnels(reg_path)
    existing = tunnels.get(profile["name"])
    if isinstance(existing, dict) and existing.get("url") and probe_remote_health(str(existing["url"]), timeout=0.6):
        base = str(existing["url"]).rstrip("/")
        print(f"Reusing active SpiceOwl tunnel: {base}", flush=True)
        if not no_browser:
            webbrowser.open(_browser_url(base))
        return 0

    local_port = pick_free_loopback_port()
    base = f"http://127.0.0.1:{local_port}"
    argv = build_ssh_tunnel_argv(profile, local_port)
    print(f"Opening encrypted SSH tunnel for '{profile['name']}' -> {base} ...", flush=True)
    proc = subprocess.Popen(argv)
    try:
        ready_health = None
        deadline = time.monotonic() + 60.0
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise DomainError(
                    f"SSH tunnel exited with code {proc.returncode}. Check jump host, target, or SSH credentials.",
                    "ssh_tunnel_failed",
                )
            ready_health = probe_remote_health(base, timeout=0.5)
            if ready_health:
                break
            time.sleep(0.25)
        if not ready_health:
            raise DomainError("Timed out waiting for SSH tunnel to reach SpiceOwl Server.", "ssh_tunnel_timeout")

        _save_active_tunnel(reg_path, profile["name"], {
            "pid": proc.pid,
            "local_port": local_port,
            "url": base,
            "started_at": utcnow(),
        })
        if token:
            try:
                disc = sync_discovery(profile["name"], base_url=base, registry_path=reg_path)
                print(
                    f"Connected! Synced {len(disc.get('endpoints') or {})} standard API endpoints to {reg_path}",
                    flush=True,
                )
            except DomainError:
                pass
        print(f"SpiceOwl Web UI: {base}  (Press Ctrl+C to close tunnel; remote server keeps running)", flush=True)
        if not no_browser:
            webbrowser.open(_browser_url(base))
        try:
            proc.wait()
        except KeyboardInterrupt:
            pass
        return 0
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
        _save_active_tunnel(reg_path, profile["name"], None)
