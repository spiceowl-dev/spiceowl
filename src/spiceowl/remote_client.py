"""Lightweight thin client & auto-configuring tunnel engine for remote SpiceOwl Servers.

Shared by BOTH:
  - The lightweight CLI (`spiceowl open`, `spiceowl remote ...`), and
  - The local SpiceOwl Connector (`POST /api/remote-connect/...`) driving the Web UI.

Capabilities:
  1. Compact one-line connect codes (`spwlink1_...`) encoding server name, LAN IPs,
     user, port, persistent `spw_...` login token, and optional lab jump host.
  2. Automatic configuration inference: paste a connect code, OR just supply
     `port` + `token` (reusing remembered server / jump host / `~/.ssh/config` aliases).
  3. Zero-friction auto-probing:
     - Direct HTTP reachability first (with optional local loopback TCP relay so
       HTTPS web apps never hit Mixed Content blocks).
     - Automatic OpenSSH tunnel fallback with ephemeral OS-assigned local ports,
       automatic `legacy_rsa` (`+ssh-rsa`) negotiation detection, candidate IP fallback,
       and `jump_direct` (1-hop) -> `proxy_jump` (2-hop) fallback.
  4. Non-persisted ephemeral `SSH_ASKPASS` support for Web UI password prompts
     (cleaned up immediately once the tunnel comes online; never logged or saved).
"""

from __future__ import annotations

import base64
import getpass
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
from urllib.parse import parse_qs, urlsplit
import urllib.request
import webbrowser

from spiceowl._platform import (
    IS_WINDOWS,
    chmod_private,
    popen_isolation_kwargs,
    resolve_ssh_executable,
    ssh_client_options,
    terminate_process_tree,
)
from spiceowl.domain.common import DomainError, utcnow


REGISTRY_SCHEMA = "spiceowl.remote-registry.v1"
CONNECT_CODE_PREFIX = "spwlink1_"
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_SSH_PART_RE = re.compile(r"^[A-Za-z0-9_@.:-]{1,240}$")
_CONNECT_CODE_FIND_RE = re.compile(r"spwlink1_[A-Za-z0-9_-]{12,2048}")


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
        return {"schema": REGISTRY_SCHEMA, "default": None, "last_jump_host": None, "servers": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("servers"), dict):
            return {
                "schema": REGISTRY_SCHEMA,
                "default": data.get("default"),
                "last_jump_host": data.get("last_jump_host"),
                "servers": dict(data["servers"]),
            }
    except (OSError, ValueError):
        pass
    return {"schema": REGISTRY_SCHEMA, "default": None, "last_jump_host": None, "servers": {}}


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


def _sanitize_profile_name(raw: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "-", str(raw or "").strip()).strip("-.")
    if not cleaned or not cleaned[0].isalnum():
        cleaned = "eda-" + (cleaned or "server")
    return cleaned[:64]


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


def _validate_token_str(token: str) -> str:
    cleaned = str(token or "").strip()
    if not cleaned or any(ch.isspace() or ord(ch) < 33 or ord(ch) > 126 for ch in cleaned) or len(cleaned) > 256:
        raise DomainError("Invalid SpiceOwl login token format.", "invalid_server_token")
    return cleaned


def _extract_host_part(target: str) -> str:
    return str(target or "").rsplit("@", 1)[-1]


def _extract_user_part(target: str) -> str | None:
    text = str(target or "")
    return text.rsplit("@", 1)[0] if "@" in text else None


def _clean_ip_list(ips: list[str] | tuple[str, ...] | None, primary: str | None = None) -> list[str]:
    out: list[str] = []
    for item in [*(ips or ()), *( [primary] if primary else [] )]:
        s = str(item or "").strip()
        if not s or s.startswith("-") or not _SSH_PART_RE.fullmatch(s):
            continue
        if s.startswith(("127.", "0.")) or s == "localhost":
            continue
        if s not in out:
            out.append(s)
        if len(out) >= 4:
            break
    return out


# ---------------------------------------------------------------------------
# Compact Connect Code (`spwlink1_...`) encode / decode
# ---------------------------------------------------------------------------

def encode_connect_code(
    *,
    name: str,
    host: str,
    port: int,
    token: str,
    user: str | None = None,
    ips: list[str] | None = None,
    jump_host: str | None = None,
) -> str:
    """Build a compact copy-pasteable one-line connect code (`spwlink1_...`)."""
    clean_name = _sanitize_profile_name(name)
    clean_host = _validate_ssh_spec(host, "host")
    clean_port = int(port)
    if not (1 <= clean_port <= 65535):
        raise DomainError("Port must be between 1 and 65535.", "invalid_server_profile")
    clean_token = _validate_token_str(token)
    payload: dict = {
        "v": 1,
        "n": clean_name,
        "h": clean_host,
        "p": clean_port,
        "t": clean_token,
    }
    if user and str(user).strip():
        payload["u"] = _validate_ssh_spec(str(user).strip(), "username")
    cleaned_ips = _clean_ip_list(ips, primary=clean_host)
    if cleaned_ips:
        payload["ips"] = cleaned_ips
    if jump_host and str(jump_host).strip():
        payload["j"] = _validate_ssh_spec(str(jump_host).strip(), "jump host")
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    encoded = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    return CONNECT_CODE_PREFIX + encoded


def _read_connect_code_from_file(raw: str) -> str | None:
    """If `raw` is a local file path (e.g. downloaded `server.token` or `server.code`), read its text."""
    text = str(raw or "").strip().strip("'\"")
    if not text or "\n" in text or "\r" in text or len(text) > 512:
        return None
    if text.startswith(("http://", "https://")) or _CONNECT_CODE_FIND_RE.search(text):
        return None
    try:
        p = Path(text).expanduser()
        if p.is_file() and p.stat().st_size <= 8192:
            content = p.read_text(encoding="utf-8", errors="replace")
            if _CONNECT_CODE_FIND_RE.search(content):
                return content
    except OSError:
        return None
    return None


def looks_like_connect_code(raw: str | None) -> bool:
    text = str(raw or "").strip()
    if not text:
        return False
    if bool(_CONNECT_CODE_FIND_RE.search(text)) or text.startswith(("http://", "https://")):
        return True
    return _read_connect_code_from_file(text) is not None


def decode_connect_code(raw: str) -> dict:
    """Decode a `spwlink1_...` connect code, file path (`server.token`/`server.code`), or URL."""
    text = str(raw or "").strip().strip("'\"")
    if not text:
        raise DomainError("请粘贴服务端打印的一键连接码（spwlink1_...）。", "invalid_connect_code")
    file_text = _read_connect_code_from_file(text)
    if file_text is not None:
        text = file_text.strip()

    match = _CONNECT_CODE_FIND_RE.search(text)
    if match:
        code_str = match.group(0)
        b64 = code_str[len(CONNECT_CODE_PREFIX):]
        padded = b64 + ("=" * ((4 - len(b64) % 4) % 4))
        try:
            data = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        except Exception as exc:
            raise DomainError("连接码格式无效或被截断，请重新完整复制服务端打印的 spwlink1_... 连接码。", "invalid_connect_code") from exc
        if not isinstance(data, dict) or int(data.get("v") or 0) != 1:
            raise DomainError("不支持的连接码版本。", "invalid_connect_code")
        host = _validate_ssh_spec(str(data.get("h") or ""), "host")
        port = int(data.get("p") or 0)
        if not (1 <= port <= 65535):
            raise DomainError("连接码中的端口号无效。", "invalid_connect_code")
        token = _validate_token_str(str(data.get("t") or ""))
        user = _validate_ssh_spec(str(data["u"]), "username") if data.get("u") else None
        jump = _validate_ssh_spec(str(data["j"]), "jump host") if data.get("j") else None
        raw_ips = data.get("ips") if isinstance(data.get("ips"), list) else []
        ips = _clean_ip_list(raw_ips, primary=host)
        name = _sanitize_profile_name(str(data.get("n") or host))
        ssh_target = f"{user}@{host}" if user and "@" not in host else host
        return {
            "source_kind": "connect_code",
            "name": name,
            "host": host,
            "ips": ips or [host],
            "user": user,
            "ssh_target": ssh_target,
            "port": port,
            "token": token,
            "jump_host": jump,
            "direct_url": f"http://{host}:{port}",
        }

    if text.startswith(("http://", "https://")):
        parsed = urlsplit(text)
        if not parsed.hostname:
            raise DomainError("无效的服务器 URL。", "invalid_connect_code")
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        token = None
        if parsed.fragment:
            frag_qs = parse_qs(parsed.fragment, keep_blank_values=False)
            if frag_qs.get("token"):
                token = _validate_token_str(frag_qs["token"][0])
        if not token and parsed.query:
            q_qs = parse_qs(parsed.query, keep_blank_values=False)
            if q_qs.get("token"):
                token = _validate_token_str(q_qs["token"][0])
        host = _validate_ssh_spec(parsed.hostname, "host")
        base_url = f"{parsed.scheme}://{parsed.netloc}"
        return {
            "source_kind": "url",
            "name": _sanitize_profile_name(host),
            "host": host,
            "ips": _clean_ip_list([host]),
            "user": None,
            "ssh_target": host,
            "port": int(port),
            "token": token,
            "jump_host": None,
            "direct_url": base_url,
        }

    raise DomainError("无法识别连接码：请粘贴 spwlink1_... 连接码或完整的 http(s):// 地址。", "invalid_connect_code")


# ---------------------------------------------------------------------------
# Local context discovery (`~/.spiceowl/servers.json` + `~/.ssh/config`)
# ---------------------------------------------------------------------------

def _safe_ssh_aliases(ssh_config_path: str | Path | None = None) -> list[dict]:
    try:
        from spiceowl.onboarding_wizard import parse_ssh_config_aliases
        return parse_ssh_config_aliases(ssh_config_path)
    except Exception:
        return []


def discover_remote_context(
    *,
    registry_path: Path | None = None,
    ssh_config_path: str | Path | None = None,
) -> dict:
    """Return saved profiles, remembered jump host, and read-only `~/.ssh/config` aliases."""
    reg_path = registry_path or default_registry_path()
    reg = load_registry(reg_path)
    aliases = _safe_ssh_aliases(ssh_config_path)
    detected_jumps: list[str] = []
    if reg.get("last_jump_host"):
        detected_jumps.append(str(reg["last_jump_host"]))
    for prof in reg["servers"].values():
        j = prof.get("jump_host")
        if j and str(j) not in detected_jumps:
            detected_jumps.append(str(j))
    for entry in aliases:
        pj = entry.get("proxy_jump")
        if pj and str(pj) not in detected_jumps:
            detected_jumps.append(str(pj))
    return {
        "default": reg.get("default"),
        "last_jump_host": reg.get("last_jump_host"),
        "detected_jump_hosts": detected_jumps,
        "servers": [_redact_profile(p) for p in reg["servers"].values()],
        "ssh_aliases": aliases,
    }


def _match_ssh_alias(aliases: list[dict], target_or_host: str | None) -> dict | None:
    if not target_or_host:
        return None
    host = _extract_host_part(target_or_host)
    for entry in aliases:
        if entry.get("alias") == target_or_host or entry.get("alias") == host:
            return entry
        if entry.get("hostname") and entry.get("hostname") == host:
            return entry
    return None


def _normalize_jump_with_user(jump: str | None, fallback_user: str | None) -> str | None:
    if not jump:
        return None
    clean = str(jump).strip()
    if not clean or clean.lower() in ("none", "off", "direct"):
        return None
    clean = _validate_ssh_spec(clean, "jump host")
    if "@" not in clean and fallback_user:
        return f"{fallback_user}@{clean}"
    return clean


def infer_connection_spec(
    *,
    connect_code: str | None = None,
    name: str | None = None,
    url: str | None = None,
    ssh_target: str | None = None,
    jump_host: str | None = None,
    tunnel_mode: str | None = None,
    remote_port: int | None = None,
    token: str | None = None,
    legacy_rsa: bool | None = None,
    registry_path: Path | None = None,
    ssh_config_path: str | Path | None = None,
) -> dict:
    """Merge partial user inputs with connect code, saved registry, and `~/.ssh/config`.

    Enables ultra-minimal workflows:
      - Paste only `spwlink1_...` connect code; OR
      - Enter only `port` + `token` (reusing remembered server & jump host).
    """
    reg_path = registry_path or default_registry_path()
    reg = load_registry(reg_path)
    aliases = _safe_ssh_aliases(ssh_config_path)

    decoded: dict | None = None
    raw_code = connect_code
    if not raw_code and name and looks_like_connect_code(name):
        raw_code = name
        name = None
    if raw_code:
        decoded = decode_connect_code(raw_code)

    # Locate an existing saved profile to inherit remembered host / jump / legacy_rsa
    existing: dict | None = None
    if name and name in reg["servers"]:
        existing = reg["servers"][name]
    elif decoded and decoded["name"] in reg["servers"]:
        existing = reg["servers"][decoded["name"]]
    elif decoded:
        for prof in reg["servers"].values():
            if _extract_host_part(prof.get("ssh_target") or "") == decoded["host"]:
                existing = prof
                break
    elif ssh_target:
        t_host = _extract_host_part(ssh_target)
        for prof in reg["servers"].values():
            if prof.get("ssh_target") == ssh_target or _extract_host_part(prof.get("ssh_target") or "") == t_host:
                existing = prof
                break
    elif not url and reg.get("default") and reg["default"] in reg["servers"]:
        existing = reg["servers"][reg["default"]]

    explicit_clear_jump = isinstance(jump_host, str) and jump_host.strip().lower() in ("none", "off", "direct")
    explicit_jump = None if explicit_clear_jump else (jump_host.strip() if isinstance(jump_host, str) and jump_host.strip() else None)

    resolved_url = (url.strip().rstrip("/") if isinstance(url, str) and url.strip() else None)
    if not resolved_url and decoded and decoded["source_kind"] == "url":
        resolved_url = decoded["direct_url"]

    resolved_target = (ssh_target.strip() if isinstance(ssh_target, str) and ssh_target.strip() else None)
    if not resolved_target and decoded and decoded.get("ssh_target"):
        resolved_target = decoded["ssh_target"]
    if not resolved_target and existing:
        resolved_target = existing.get("ssh_target")
    if not resolved_target and not resolved_url and len(aliases) == 1:
        only = aliases[0]
        resolved_target = only["alias"]

    # Enrich from ~/.ssh/config if target matches an alias or hostname
    ssh_match = _match_ssh_alias(aliases, resolved_target or (decoded["host"] if decoded else None))
    if ssh_match and not resolved_target:
        resolved_target = ssh_match["alias"]

    resolved_user = (
        (decoded.get("user") if decoded else None)
        or _extract_user_part(resolved_target or "")
        or (ssh_match.get("user") if ssh_match else None)
        or _extract_user_part((existing or {}).get("ssh_target") or "")
    )
    if resolved_target and "@" not in resolved_target and ssh_match is None and resolved_user:
        # Don't mutate an explicit ~/.ssh/config alias; only prepend user to raw IP/hostname
        resolved_target = f"{resolved_user}@{resolved_target}"

    # Jump host auto-configuration cascade
    resolved_jump: str | None = None
    jump_source = "none"
    if explicit_clear_jump:
        resolved_jump = None
        jump_source = "cleared"
    elif explicit_jump:
        resolved_jump = _normalize_jump_with_user(explicit_jump, resolved_user)
        jump_source = "explicit"
    elif decoded and decoded.get("jump_host"):
        resolved_jump = _normalize_jump_with_user(decoded["jump_host"], resolved_user)
        jump_source = "connect_code"
    elif existing and existing.get("jump_host"):
        resolved_jump = _normalize_jump_with_user(existing["jump_host"], resolved_user)
        jump_source = "saved_profile"
    elif ssh_match and ssh_match.get("proxy_jump"):
        resolved_jump = _normalize_jump_with_user(ssh_match["proxy_jump"], resolved_user)
        jump_source = "ssh_config"
    elif reg.get("last_jump_host"):
        resolved_jump = _normalize_jump_with_user(reg["last_jump_host"], resolved_user)
        jump_source = "last_jump_host"
    else:
        unique_cfg_jumps = sorted({str(a["proxy_jump"]) for a in aliases if a.get("proxy_jump")})
        if len(unique_cfg_jumps) == 1:
            resolved_jump = _normalize_jump_with_user(unique_cfg_jumps[0], resolved_user)
            jump_source = "ssh_config_default"

    resolved_port = (
        int(remote_port)
        if remote_port is not None
        else (
            int(decoded["port"])
            if decoded and decoded.get("port")
            else int((existing or {}).get("remote_port") or 8765)
        )
    )
    if not (1 <= resolved_port <= 65535):
        raise DomainError("Remote port must be between 1 and 65535.", "invalid_server_profile")

    raw_tok = token.strip() if isinstance(token, str) and token.strip() else None
    if raw_tok and looks_like_connect_code(raw_tok):
        # User pasted connect code into the token field by mistake -> handle gracefully!
        sub_dec = decode_connect_code(raw_tok)
        raw_tok = sub_dec.get("token")
    resolved_token = (
        _validate_token_str(raw_tok)
        if raw_tok
        else (
            decoded.get("token")
            if decoded and decoded.get("token")
            else (existing or {}).get("token")
        )
    )

    candidate_ips = _clean_ip_list(
        [
            *((decoded or {}).get("ips") or []),
            *((existing or {}).get("candidate_ips") or []),
            *([_extract_host_part(resolved_target)] if resolved_target else []),
            *([ssh_match["hostname"]] if ssh_match and ssh_match.get("hostname") else []),
        ]
    )

    resolved_name = (
        _validate_name(name)
        if name
        else (
            decoded["name"]
            if decoded
            else (
                existing["name"]
                if existing
                else _sanitize_profile_name(
                    _extract_host_part(resolved_target or "") or (urlsplit(resolved_url).hostname if resolved_url else "eda-server")
                )
            )
        )
    )

    resolved_legacy_rsa = (
        bool(legacy_rsa)
        if legacy_rsa is not None
        else bool((existing or {}).get("legacy_rsa", False))
    )

    # Determine mode
    if resolved_url and not resolved_target and not resolved_jump:
        mode = "direct_url"
        eff_tunnel_mode = None
    elif resolved_target:
        mode = "ssh_tunnel"
        eff_tunnel_mode = tunnel_mode or (
            (existing or {}).get("tunnel_mode") if existing and existing.get("jump_host") == resolved_jump else None
        ) or ("jump_direct" if resolved_jump else "direct_ssh")
    elif resolved_url:
        mode = "direct_url"
        eff_tunnel_mode = None
    else:
        raise DomainError(
            "未找到已保存的服务器主机：请粘贴服务端一键连接码（spwlink1_...），或指定服务器地址。",
            "server_profile_missing",
        )

    direct_url = resolved_url
    if not direct_url and candidate_ips:
        direct_url = f"http://{candidate_ips[0]}:{resolved_port}"
    if not direct_url and decoded and decoded.get("direct_url"):
        direct_url = decoded["direct_url"]
    if not direct_url and resolved_target:
        th = _extract_host_part(resolved_target)
        if th:
            direct_url = f"http://{th}:{resolved_port}"

    return {
        "name": resolved_name,
        "mode": mode,
        "url": resolved_url if mode == "direct_url" else None,
        "direct_url": direct_url,
        "ssh_target": resolved_target,
        "candidate_ips": candidate_ips,
        "jump_host": resolved_jump,
        "jump_source": jump_source,
        "tunnel_mode": eff_tunnel_mode,
        "remote_port": resolved_port,
        "legacy_rsa": resolved_legacy_rsa,
        "token": resolved_token,
        "matched_existing": existing["name"] if existing else None,
        "matched_ssh_alias": ssh_match["alias"] if ssh_match else None,
    }


def add_server_profile(
    name: str | None = None,
    *,
    connect_code: str | None = None,
    url: str | None = None,
    ssh_target: str | None = None,
    jump_host: str | None = None,
    tunnel_mode: str | None = None,
    remote_port: int | None = None,
    token: str | None = None,
    legacy_rsa: bool | None = None,
    candidate_ips: list[str] | None = None,
    make_default: bool = True,
    registry_path: Path | None = None,
    ssh_config_path: str | Path | None = None,
) -> dict:
    """Save or update a lightweight remote SpiceOwl Server profile (auto-fills missing fields)."""
    reg_path = registry_path or default_registry_path()
    reg = load_registry(reg_path)

    if connect_code or (name and looks_like_connect_code(name)) or (not url and not ssh_target):
        spec = infer_connection_spec(
            connect_code=connect_code,
            name=name,
            url=url,
            ssh_target=ssh_target,
            jump_host=jump_host,
            tunnel_mode=tunnel_mode,
            remote_port=remote_port,
            token=token,
            legacy_rsa=legacy_rsa,
            registry_path=reg_path,
            ssh_config_path=ssh_config_path,
        )
        profile_name = spec["name"]
        existing = reg["servers"].get(profile_name) or {}
        profile = {
            "name": profile_name,
            "mode": spec["mode"],
            "url": spec["url"],
            "ssh_target": spec["ssh_target"],
            "candidate_ips": _clean_ip_list(candidate_ips or spec.get("candidate_ips")),
            "jump_host": spec["jump_host"],
            "tunnel_mode": spec["tunnel_mode"],
            "remote_port": int(spec["remote_port"]),
            "legacy_rsa": bool(spec["legacy_rsa"]),
            "token": spec["token"],
            "discovery": existing.get("discovery"),
            "updated_at": utcnow(),
        }
    else:
        profile_name = _validate_name(name or _sanitize_profile_name(_extract_host_part(ssh_target or "") or "eda-server"))
        port_val = int(remote_port if remote_port is not None else 8765)
        if not (1 <= port_val <= 65535):
            raise DomainError("Remote port must be between 1 and 65535.", "invalid_server_profile")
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
                "candidate_ips": _clean_ip_list(candidate_ips),
                "jump_host": None,
                "tunnel_mode": None,
                "remote_port": port_val,
                "legacy_rsa": False,
                "token": (token.strip() if isinstance(token, str) and token.strip() else existing.get("token")),
                "discovery": existing.get("discovery"),
                "updated_at": utcnow(),
            }
        else:
            clean_target = _validate_ssh_spec(ssh_target or "", "SSH target")
            explicit_clear = isinstance(jump_host, str) and jump_host.strip().lower() in ("none", "off", "direct")
            clean_jump = None if explicit_clear else (
                _validate_ssh_spec(jump_host, "jump host")
                if jump_host
                else (existing.get("jump_host") or None)
            )
            effective_tunnel = tunnel_mode or ("jump_direct" if clean_jump else "direct_ssh")
            if effective_tunnel not in ("jump_direct", "proxy_jump", "direct_ssh"):
                raise DomainError("tunnel_mode must be jump_direct, proxy_jump, or direct_ssh.", "invalid_server_profile")
            profile = {
                "name": profile_name,
                "mode": "ssh_tunnel",
                "url": None,
                "ssh_target": clean_target,
                "candidate_ips": _clean_ip_list(candidate_ips or existing.get("candidate_ips"), primary=_extract_host_part(clean_target)),
                "jump_host": clean_jump,
                "tunnel_mode": effective_tunnel,
                "remote_port": port_val,
                "legacy_rsa": bool(legacy_rsa) if legacy_rsa is not None else bool(existing.get("legacy_rsa", False)),
                "token": (token.strip() if isinstance(token, str) and token.strip() else existing.get("token")),
                "discovery": existing.get("discovery"),
                "updated_at": utcnow(),
            }

    reg["servers"][profile_name] = profile
    if profile.get("jump_host"):
        reg["last_jump_host"] = profile["jump_host"]
    if make_default or not reg.get("default"):
        reg["default"] = profile_name
    saved_path = save_registry(reg, reg_path)
    return {
        "profile": _redact_profile(profile),
        "default": reg["default"],
        "last_jump_host": reg.get("last_jump_host"),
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
        "last_jump_host": reg.get("last_jump_host"),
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
            "No remote SpiceOwl Server configured yet. Run 'spiceowl open <spwlink1_...>' or 'spiceowl remote add' first.",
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


def build_ssh_tunnel_argv(
    profile: dict,
    local_port: int,
    *,
    ssh_executable: str | None = None,
    batch_mode: bool | None = None,
    accept_new_host_key: bool = True,
    connect_timeout: int = 10,
    legacy_kex: bool = False,
    password_prompts: int | None = None,
    target_host_override: str | None = None,
) -> list[str]:
    """Construct the exact OpenSSH port-forwarding command for a saved server profile."""
    ssh_bin = ssh_executable or resolve_ssh_executable()
    remote_port = int(profile.get("remote_port") or 8765)
    target = str(profile.get("ssh_target") or "")
    jump = profile.get("jump_host")
    tunnel_mode = profile.get("tunnel_mode") or ("jump_direct" if jump else "direct_ssh")
    legacy_rsa = bool(profile.get("legacy_rsa"))

    base_opts: list[str] = [
        "ExitOnForwardFailure=yes",
        "ServerAliveInterval=30",
        "ServerAliveCountMax=3",
        f"ConnectTimeout={int(connect_timeout)}",
        "StrictHostKeyChecking=accept-new" if accept_new_host_key else "StrictHostKeyChecking=yes",
    ]
    if batch_mode is True:
        base_opts.append("BatchMode=yes")
    elif batch_mode is False:
        base_opts.append("BatchMode=no")
    if password_prompts is not None:
        base_opts.append(f"NumberOfPasswordPrompts={int(password_prompts)}")

    rsa_opts: list[str] = []
    if legacy_rsa:
        rsa_opts.extend([
            "HostKeyAlgorithms=+ssh-rsa",
            "PubkeyAcceptedAlgorithms=+ssh-rsa",
        ])
    if legacy_kex:
        rsa_opts.append("KexAlgorithms=+diffie-hellman-group14-sha1,diffie-hellman-group-exchange-sha1")

    argv = [ssh_bin, "-N"]
    for opt in ssh_client_options(tuple(base_opts + rsa_opts)):
        argv.extend(["-o", opt])

    if jump and tunnel_mode == "jump_direct":
        target_host = target_host_override or _extract_host_part(target)
        argv.extend(["-L", f"127.0.0.1:{int(local_port)}:{target_host}:{remote_port}", str(jump)])
        return argv

    if jump and tunnel_mode == "proxy_jump":
        proxy_parts = [ssh_bin]
        for opt in ssh_client_options(tuple(
            (["BatchMode=yes"] if batch_mode is True else [])
            + (["StrictHostKeyChecking=accept-new"] if accept_new_host_key else [])
            + rsa_opts
        )):
            proxy_parts.extend(["-o", opt])
        proxy_parts.extend(["-W", "%h:%p", str(jump)])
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


def verify_remote_token(base_url: str, token: str, *, timeout: float = 5.0) -> dict:
    """Verify a `spw_...` login token against `POST /api/auth/verify`."""
    return call_remote_api(base_url, "POST", "/api/auth/verify", token=token, body={}, timeout=timeout)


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
        err_obj = None
        try:
            err_data = json.loads(raw.decode("utf-8"))
            if isinstance(err_data, dict) and isinstance(err_data.get("error"), dict):
                err_obj = err_data["error"]
        except (UnicodeError, ValueError):
            err_obj = None
        if isinstance(err_obj, dict):
            raise DomainError(
                str(err_obj.get("message") or f"HTTP {exc.code}"),
                str(err_obj.get("code") or f"http_{exc.code}"),
            ) from None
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


# ---------------------------------------------------------------------------
# SSH error classification + loopback direct relay + Managed Tunnel Engine
# ---------------------------------------------------------------------------

def classify_ssh_stderr(stderr_text: str) -> dict:
    """Classify OpenSSH error diagnostics for automatic retry & UX guidance."""
    low = (stderr_text or "").lower()
    needs_legacy_rsa = (
        "no matching host key type found" in low
        or ("unable to negotiate" in low and "ssh-rsa" in low)
        or "no mutual signature algorithm" in low
    )
    needs_legacy_kex = "no matching key exchange method found" in low
    needs_password = (
        "permission denied" in low
        or "authentication failed" in low
        or "too many authentication failures" in low
    )
    host_key_mismatch = "remote host identification has changed" in low or "host key verification failed" in low
    route_failed = (
        "no route to host" in low
        or "connection refused" in low
        or "could not resolve hostname" in low
        or "administratively prohibited" in low
        or "connect failed" in low
    )
    return {
        "needs_legacy_rsa": needs_legacy_rsa,
        "needs_legacy_kex": needs_legacy_kex,
        "needs_password": needs_password,
        "host_key_mismatch": host_key_mismatch,
        "route_failed": route_failed,
        "summary": next((ln.strip() for ln in reversed((stderr_text or "").splitlines()) if ln.strip()), "")[:240],
    }


def _find_direct_reachable_url(spec: dict, *, timeout: float = 0.85) -> tuple[str, dict] | None:
    """Quickly check whether the remote SpiceOwl Server is directly reachable without SSH."""
    port = int(spec.get("remote_port") or 8765)
    candidates: list[str] = []
    if spec.get("url"):
        candidates.append(str(spec["url"]).rstrip("/"))
    for ip in spec.get("candidate_ips") or []:
        u = f"http://{ip}:{port}"
        if u not in candidates:
            candidates.append(u)
    if spec.get("direct_url") and str(spec["direct_url"]).rstrip("/") not in candidates:
        candidates.append(str(spec["direct_url"]).rstrip("/"))
    for base in candidates[:3]:
        health = probe_remote_health(base, timeout=timeout)
        if health:
            return base, health
    return None


class _LocalTcpRelay:
    """Minimal loopback TCP relay `127.0.0.1:<ephemeral> -> (host, port)` for verified direct servers.

    Lets HTTPS hosted web apps (`https://spiceowl-dev.github.io`) talk to a directly
    reachable LAN HTTP `spiceowl-server` over `http://127.0.0.1:<ephemeral>` without
    hitting browser Mixed Content blocks or needing SSH.
    """

    def __init__(self, target_host: str, target_port: int) -> None:
        self.target_host = target_host
        self.target_port = int(target_port)

        relay = self

        class _RelayHandler(socketserver.BaseRequestHandler):
            def handle(self) -> None:
                upstream = None
                try:
                    upstream = socket.create_connection((relay.target_host, relay.target_port), timeout=5.0)
                    upstream.settimeout(None)
                    self.request.settimeout(None)
                    stop_evt = threading.Event()

                    def _pump(src: socket.socket, dst: socket.socket) -> None:
                        try:
                            while not stop_evt.is_set():
                                chunk = src.recv(65536)
                                if not chunk:
                                    break
                                dst.sendall(chunk)
                        except OSError:
                            pass
                        finally:
                            stop_evt.set()
                            try:
                                dst.shutdown(socket.SHUT_WR)
                            except OSError:
                                pass

                    t1 = threading.Thread(target=_pump, args=(self.request, upstream), daemon=True)
                    t2 = threading.Thread(target=_pump, args=(upstream, self.request), daemon=True)
                    t1.start()
                    t2.start()
                    t1.join()
                    t2.join()
                except OSError:
                    pass
                finally:
                    if upstream is not None:
                        try:
                            upstream.close()
                        except OSError:
                            pass

        class _RelayServer(socketserver.ThreadingTCPServer):
            allow_reuse_address = not IS_WINDOWS
            daemon_threads = True

        self._server = _RelayServer(("127.0.0.1", 0), _RelayHandler)
        self.local_port = int(self._server.server_address[1])
        self.local_url = f"http://127.0.0.1:{self.local_port}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def is_alive(self) -> bool:
        return self._thread.is_alive()

    def close(self) -> None:
        try:
            self._server.shutdown()
        except Exception:
            pass
        try:
            self._server.server_close()
        except Exception:
            pass


def _start_ssh_tunnel_attempt(
    profile: dict,
    *,
    batch_mode: bool,
    password: str | None = None,
    legacy_kex: bool = False,
    target_host_override: str | None = None,
    timeout: float = 12.0,
) -> dict:
    """Spawn one SSH tunnel attempt and classify outcome (ready / retryable / needs_password / error)."""
    local_port = pick_free_loopback_port()
    base_url = f"http://127.0.0.1:{local_port}"
    argv = build_ssh_tunnel_argv(
        profile,
        local_port,
        batch_mode=batch_mode,
        accept_new_host_key=True,
        connect_timeout=min(10, max(4, int(timeout))),
        legacy_kex=legacy_kex,
        password_prompts=1 if password is not None else None,
        target_host_override=target_host_override,
    )

    tmp_dir: Path | None = None
    env = dict(os.environ)
    if password is not None:
        from spiceowl.onboarding.ssh_setup import _create_askpass_helper
        tmp_dir = Path(tempfile.mkdtemp(prefix="spiceowl-tunnel-ap-"))
        chmod_private(tmp_dir, 0o700)
        helper = _create_askpass_helper(tmp_dir, password)
        env["SSH_ASKPASS"] = str(helper)
        env["SSH_ASKPASS_REQUIRE"] = "force"
        env["DISPLAY"] = env.get("DISPLAY") or "spiceowl:0"
        env.pop("SSH_AUTH_SOCK", None)

    stderr_chunks: list[bytes] = []
    proc = subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        env=env,
        **popen_isolation_kwargs(),
    )

    def _drain_stderr() -> None:
        assert proc.stderr is not None
        try:
            while True:
                chunk = proc.stderr.read(4096)
                if not chunk:
                    break
                if sum(len(c) for c in stderr_chunks) < 16384:
                    stderr_chunks.append(chunk)
        except OSError:
            pass

    err_thread = threading.Thread(target=_drain_stderr, daemon=True)
    err_thread.start()

    try:
        deadline = time.monotonic() + float(timeout)
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                err_thread.join(timeout=0.5)
                if proc.stderr is not None:
                    try:
                        proc.stderr.close()
                    except OSError:
                        pass
                stderr_text = b"".join(stderr_chunks).decode("utf-8", errors="replace")
                return {
                    "ok": False,
                    "returncode": proc.returncode,
                    "stderr": stderr_text,
                    "classified": classify_ssh_stderr(stderr_text),
                }
            health = probe_remote_health(base_url, timeout=0.45)
            if health:
                return {
                    "ok": True,
                    "proc": proc,
                    "local_port": local_port,
                    "local_url": base_url,
                    "health": health,
                }
            time.sleep(0.2)

        # Timed out waiting for forward
        terminate_process_tree(proc)
        err_thread.join(timeout=0.5)
        if proc.stderr is not None:
            try:
                proc.stderr.close()
            except OSError:
                pass
        stderr_text = b"".join(stderr_chunks).decode("utf-8", errors="replace")
        return {
            "ok": False,
            "timeout": True,
            "stderr": stderr_text,
            "classified": classify_ssh_stderr(stderr_text),
        }
    finally:
        # Askpass secret file is only read during initial SSH handshake; wipe immediately!
        if tmp_dir is not None:
            shutil.rmtree(tmp_dir, ignore_errors=True)


class RemoteTunnelManager:
    """Thread-safe manager of live remote tunnels/relays owned by the local Connector."""

    def __init__(self, *, registry_path: Path | None = None, ssh_config_path: Path | None = None) -> None:
        self._lock = threading.Lock()
        self._tunnels: dict[str, dict] = {}
        self._registry_path = registry_path
        self._ssh_config_path = ssh_config_path

    def _reg_path(self) -> Path:
        return self._registry_path or default_registry_path()

    def _is_entry_alive(self, entry: dict) -> bool:
        relay = entry.get("relay")
        proc = entry.get("proc")
        if relay is not None and not relay.is_alive():
            return False
        if proc is not None and proc.poll() is not None:
            return False
        return bool(probe_remote_health(entry["local_url"], timeout=0.6))

    def _stop_entry(self, entry: dict) -> None:
        relay = entry.get("relay")
        if relay is not None:
            try:
                relay.close()
            except Exception:
                pass
        proc = entry.get("proc")
        if proc is not None and proc.poll() is None:
            try:
                terminate_process_tree(proc)
            except Exception:
                pass
        if proc is not None and proc.stderr is not None:
            try:
                proc.stderr.close()
            except OSError:
                pass

    def list_active(self) -> dict[str, dict]:
        out: dict[str, dict] = {}
        with self._lock:
            dead: list[str] = []
            for name, entry in self._tunnels.items():
                if self._is_entry_alive(entry):
                    out[name] = {
                        "name": name,
                        "local_url": entry["local_url"],
                        "remote_port": entry["remote_port"],
                        "mode": entry["mode"],
                        "ssh_target": entry.get("ssh_target"),
                        "jump_host": entry.get("jump_host"),
                        "started_at": entry["started_at"],
                    }
                else:
                    dead.append(name)
            for name in dead:
                self._stop_entry(self._tunnels.pop(name))
                _save_active_tunnel(self._reg_path(), name, None)
        return out

    def disconnect(self, name: str | None = None) -> dict:
        closed: list[str] = []
        with self._lock:
            targets = [name] if name else list(self._tunnels.keys())
            for key in targets:
                entry = self._tunnels.pop(key, None)
                if entry is not None:
                    self._stop_entry(entry)
                    _save_active_tunnel(self._reg_path(), key, None)
                    closed.append(key)
        return {"closed": closed}

    def close_all(self) -> None:
        self.disconnect(None)

    def context(self) -> dict:
        ctx = discover_remote_context(registry_path=self._reg_path(), ssh_config_path=self._ssh_config_path)
        ctx["active_tunnels"] = self.list_active()
        return ctx

    def connect(
        self,
        *,
        connect_code: str | None = None,
        name: str | None = None,
        url: str | None = None,
        ssh_target: str | None = None,
        jump_host: str | None = None,
        tunnel_mode: str | None = None,
        remote_port: int | None = None,
        token: str | None = None,
        legacy_rsa: bool | None = None,
        ssh_password: str | None = None,
        deploy_key: bool = False,
        prefer_loopback: bool = True,
        remember: bool = True,
    ) -> dict:
        """Auto-configure and connect to a remote SpiceOwl Server for Web UI / Connector."""
        spec = infer_connection_spec(
            connect_code=connect_code,
            name=name,
            url=url,
            ssh_target=ssh_target,
            jump_host=jump_host,
            tunnel_mode=tunnel_mode,
            remote_port=remote_port,
            token=token,
            legacy_rsa=legacy_rsa,
            registry_path=self._reg_path(),
            ssh_config_path=self._ssh_config_path,
        )
        if not spec.get("token"):
            raise DomainError("请输入服务器登录口令（spw_...）或粘贴一键连接码。", "auth_required")

        prof_name = spec["name"]
        tok = str(spec["token"])
        auto_notes: list[str] = []

        # 1. Reuse existing live connector-managed tunnel if port & target match
        with self._lock:
            cur = self._tunnels.get(prof_name)
            if (
                cur
                and int(cur.get("remote_port") or 0) == int(spec["remote_port"])
                and cur.get("ssh_target") == spec.get("ssh_target")
                and self._is_entry_alive(cur)
            ):
                local_url = cur["local_url"]
                verify_remote_token(local_url, tok)
                if remember:
                    add_server_profile(
                        prof_name,
                        url=spec["url"],
                        ssh_target=spec["ssh_target"],
                        jump_host=spec["jump_host"],
                        tunnel_mode=spec["tunnel_mode"],
                        remote_port=spec["remote_port"],
                        token=tok,
                        legacy_rsa=spec["legacy_rsa"],
                        candidate_ips=spec.get("candidate_ips"),
                        registry_path=self._reg_path(),
                        ssh_config_path=self._ssh_config_path,
                    )
                return {
                    "ok": True,
                    "reused": True,
                    "mode": cur["mode"],
                    "base_url": local_url,
                    "token": tok,
                    "profile": _redact_profile(spec),
                    "auto_notes": ["已复用当前在线通道"],
                }

        # 2. Fast direct HTTP reachability check (skip SSH completely when LAN/VPN direct works!)
        direct_hit = _find_direct_reachable_url(spec, timeout=0.85)
        if direct_hit:
            direct_base, health = direct_hit
            verify_remote_token(direct_base, tok)
            parsed = urlsplit(direct_base)
            is_loopback_direct = (parsed.hostname or "").lower() in ("127.0.0.1", "localhost")
            if prefer_loopback and parsed.scheme == "http" and not is_loopback_direct and parsed.hostname:
                relay = _LocalTcpRelay(parsed.hostname, parsed.port or 80)
                entry = {
                    "relay": relay,
                    "local_url": relay.local_url,
                    "remote_port": spec["remote_port"],
                    "mode": "direct_relay",
                    "ssh_target": spec.get("ssh_target"),
                    "jump_host": spec.get("jump_host"),
                    "started_at": utcnow(),
                }
                with self._lock:
                    old = self._tunnels.pop(prof_name, None)
                    if old:
                        self._stop_entry(old)
                    self._tunnels[prof_name] = entry
                _save_active_tunnel(self._reg_path(), prof_name, {
                    "pid": os.getpid(),
                    "local_port": relay.local_port,
                    "url": relay.local_url,
                    "started_at": entry["started_at"],
                })
                final_url = relay.local_url
                auto_notes.append(f"检测到内网直通 ({direct_base})，已零 SSH 自动桥接")
            else:
                final_url = direct_base
                auto_notes.append(f"检测到内网直通 ({direct_base})，无需 SSH 隧道")

            if remember:
                add_server_profile(
                    prof_name,
                    url=direct_base if not spec.get("ssh_target") else None,
                    ssh_target=spec.get("ssh_target"),
                    jump_host=spec.get("jump_host"),
                    tunnel_mode=spec.get("tunnel_mode"),
                    remote_port=spec["remote_port"],
                    token=tok,
                    legacy_rsa=spec["legacy_rsa"],
                    candidate_ips=spec.get("candidate_ips"),
                    registry_path=self._reg_path(),
                    ssh_config_path=self._ssh_config_path,
                )
                try:
                    sync_discovery(prof_name, base_url=final_url, registry_path=self._reg_path())
                except DomainError:
                    pass
            return {
                "ok": True,
                "mode": "direct",
                "base_url": final_url,
                "token": tok,
                "version": health.get("version"),
                "capabilities": health.get("capabilities"),
                "profile": _redact_profile(spec),
                "auto_notes": auto_notes,
            }

        if not spec.get("ssh_target"):
            raise DomainError(
                f"无法直连 {spec.get('direct_url') or '远程服务器'}，且未配置 SSH 目标主机；请填写服务器 SSH 地址或跳板机。",
                "remote_unreachable",
            )

        # 3. Auto SSH tunnel with automatic legacy_rsa + candidate IP + jump_direct -> proxy_jump fallback
        working_spec = dict(spec)
        candidate_ips = list(working_spec.get("candidate_ips") or [])
        target_host = _extract_host_part(working_spec["ssh_target"])
        if target_host and target_host not in candidate_ips:
            candidate_ips.insert(0, target_host)

        # Build ordered candidate route plans
        plans: list[tuple[str, str | None]] = []
        if working_spec.get("jump_host"):
            preferred_mode = working_spec.get("tunnel_mode") or "jump_direct"
            if preferred_mode == "jump_direct":
                for ip in candidate_ips[:3]:
                    plans.append(("jump_direct", ip))
                plans.append(("proxy_jump", None))
            else:
                plans.append(("proxy_jump", None))
                for ip in candidate_ips[:3]:
                    plans.append(("jump_direct", ip))
        else:
            plans.append(("direct_ssh", None))

        use_password = isinstance(ssh_password, str) and len(ssh_password) > 0
        legacy_rsa_flag = bool(working_spec.get("legacy_rsa"))
        legacy_kex_flag = False
        last_classified: dict = {}
        last_stderr = ""
        winning_attempt: dict | None = None
        winning_mode = working_spec.get("tunnel_mode") or "direct_ssh"
        winning_ip: str | None = None

        for mode_cand, ip_cand in plans:
            working_spec["tunnel_mode"] = mode_cand
            working_spec["legacy_rsa"] = legacy_rsa_flag
            for retry_pass in range(2):
                working_spec["legacy_rsa"] = legacy_rsa_flag
                attempt = _start_ssh_tunnel_attempt(
                    working_spec,
                    batch_mode=not use_password,
                    password=ssh_password if use_password else None,
                    legacy_kex=legacy_kex_flag,
                    target_host_override=ip_cand,
                    timeout=14.0 if use_password else 8.0,
                )
                if attempt.get("ok"):
                    winning_attempt = attempt
                    winning_mode = mode_cand
                    winning_ip = ip_cand
                    break
                classified = attempt.get("classified") or {}
                last_classified = classified
                last_stderr = str(attempt.get("stderr") or "")
                if (classified.get("needs_legacy_rsa") and not legacy_rsa_flag) or (
                    classified.get("needs_legacy_kex") and not legacy_kex_flag
                ):
                    if classified.get("needs_legacy_rsa"):
                        legacy_rsa_flag = True
                        auto_notes.append("已自动兼容旧版 ssh-rsa 跳板机算法")
                    if classified.get("needs_legacy_kex"):
                        legacy_kex_flag = True
                    continue
                break

            if winning_attempt is not None:
                break
            if last_classified.get("needs_password"):
                auth_target = str(working_spec.get("jump_host") or working_spec.get("ssh_target"))
                if use_password:
                    raise DomainError(
                        f"SSH 认证失败（{auth_target}）：请检查输入的密码或动态口令是否正确。",
                        "ssh_auth_failed",
                    )
                return {
                    "ok": False,
                    "needs_password": True,
                    "auth_target": auth_target,
                    "legacy_rsa": legacy_rsa_flag,
                    "tunnel_mode": mode_cand,
                    "profile": _redact_profile(working_spec | {"legacy_rsa": legacy_rsa_flag}),
                    "auto_notes": auto_notes,
                    "message": f"{auth_target} 需要 SSH 密码认证（仅通过本机 127.0.0.1 临时传给 OpenSSH，不落盘、不上云）。",
                }
            if last_classified.get("host_key_mismatch"):
                raise DomainError(
                    f"SSH 主机指纹校验未通过：{last_classified.get('summary') or last_stderr[:180]}",
                    "ssh_host_key_failed",
                )
            if not last_classified.get("route_failed"):
                break

        if winning_attempt is None:
            detail = last_classified.get("summary") or last_stderr.strip() or "SSH 隧道超时未响应"
            raise DomainError(
                f"无法通过 SSH 连接到远程 SpiceOwl Server：{detail}",
                "ssh_tunnel_failed",
            )

        proc = winning_attempt["proc"]
        local_url = winning_attempt["local_url"]
        local_port = winning_attempt["local_port"]
        health = winning_attempt["health"]

        # Verify spw_... login token before handing back to the browser
        try:
            verify_remote_token(local_url, tok)
        except Exception:
            terminate_process_tree(proc)
            raise

        # Optional 1-click public key deployment so future connects require zero password!
        key_deployed = False
        if deploy_key and use_password:
            try:
                from spiceowl.onboarding.ssh_setup import deploy_public_key, ensure_ed25519_keypair
                auth_target = str(working_spec.get("jump_host") or working_spec.get("ssh_target"))
                auth_user = _extract_user_part(auth_target) or getpass.getuser()
                auth_host = _extract_host_part(auth_target)
                kp = ensure_ed25519_keypair(None)
                deploy_public_key(
                    ssh_dir=None,
                    hostname=auth_host,
                    username=auth_user,
                    public_key=kp["public_key"],
                    password=ssh_password or "",
                    accept_new_host_key=True,
                    legacy_rsa=legacy_rsa_flag,
                    legacy_kex=legacy_kex_flag,
                )
                key_deployed = True
                auto_notes.append(f"已顺手为 {auth_target} 配置免密公钥，下次连接免输密码")
            except Exception:
                auto_notes.append("隧道已打通（自动部署免密公钥未成功，不影响当前使用）")

        final_target = working_spec["ssh_target"]
        if winning_ip and _extract_host_part(final_target) != winning_ip:
            u = _extract_user_part(final_target)
            final_target = f"{u}@{winning_ip}" if u else winning_ip

        entry = {
            "proc": proc,
            "local_url": local_url,
            "local_port": local_port,
            "remote_port": working_spec["remote_port"],
            "mode": f"ssh_{winning_mode}",
            "ssh_target": final_target,
            "jump_host": working_spec.get("jump_host"),
            "started_at": utcnow(),
        }
        with self._lock:
            old = self._tunnels.pop(prof_name, None)
            if old:
                self._stop_entry(old)
            self._tunnels[prof_name] = entry
        _save_active_tunnel(self._reg_path(), prof_name, {
            "pid": proc.pid,
            "local_port": local_port,
            "url": local_url,
            "started_at": entry["started_at"],
        })

        if remember:
            add_server_profile(
                prof_name,
                ssh_target=final_target,
                jump_host=working_spec.get("jump_host"),
                tunnel_mode=winning_mode,
                remote_port=working_spec["remote_port"],
                token=tok,
                legacy_rsa=legacy_rsa_flag,
                candidate_ips=candidate_ips,
                registry_path=self._reg_path(),
                ssh_config_path=self._ssh_config_path,
            )
            try:
                sync_discovery(prof_name, base_url=local_url, registry_path=self._reg_path())
            except DomainError:
                pass

        return {
            "ok": True,
            "mode": f"ssh_{winning_mode}",
            "base_url": local_url,
            "token": tok,
            "version": health.get("version"),
            "capabilities": health.get("capabilities"),
            "legacy_rsa": legacy_rsa_flag,
            "key_deployed": key_deployed,
            "profile": _redact_profile(working_spec | {
                "ssh_target": final_target,
                "tunnel_mode": winning_mode,
                "legacy_rsa": legacy_rsa_flag,
            }),
            "auto_notes": auto_notes,
        }


# ---------------------------------------------------------------------------
# Streamlined CLI `spiceowl open` (auto-config + auto-RSA + interactive TTY)
# ---------------------------------------------------------------------------

def _prompt_interactive_setup(reg_path: Path) -> dict:
    """Minimal 2-step interactive CLI setup when no server has been saved yet."""
    print("尚未配置远程 SpiceOwl Server，下面只需 1 步完成自动配置：", flush=True)
    print("  直接粘贴服务端打印的一键连接码 (spwlink1_...)，或回车按提示填写主机/端口/口令：", flush=True)
    raw = input("连接码 (留空手填): ").strip()
    if raw and looks_like_connect_code(raw):
        dec = decode_connect_code(raw)
        jump = dec.get("jump_host")
        if not jump:
            reg = load_registry(reg_path)
            default_j = reg.get("last_jump_host") or ""
            prompt = f"跳板机 user@jump_ip（直连直接回车，默认 {default_j}）: " if default_j else "跳板机 user@jump_ip（直连直接回车）: "
            j_in = input(prompt).strip()
            jump = j_in or default_j or None
        saved = add_server_profile(connect_code=raw, jump_host=jump, registry_path=reg_path)
        return resolve_profile(saved["default"], registry_path=reg_path)

    target = input("服务器 SSH 地址 (如 user@10.0.0.10 或 ~/.ssh/config 别名): ").strip()
    port_in = input("服务端口 [8765]: ").strip() or "8765"
    token_in = input("登录口令 (spw_...): ").strip()
    jump_in = input("跳板机 user@jump_ip (直连直接回车): ").strip() or None
    saved = add_server_profile(
        ssh_target=target,
        remote_port=int(port_in),
        token=token_in,
        jump_host=jump_in,
        registry_path=reg_path,
    )
    return resolve_profile(saved["default"], registry_path=reg_path)


def open_remote_server(
    name_or_code: str | None = None,
    *,
    port: int | None = None,
    token: str | None = None,
    ssh_target: str | None = None,
    jump_host: str | None = None,
    legacy_rsa: bool | None = None,
    no_browser: bool = False,
    registry_path: Path | None = None,
    ssh_config_path: Path | None = None,
) -> int:
    """One-command CLI launcher: auto-config, auto-direct/SSH/RSA detection, auto-login Web UI."""
    reg_path = registry_path or default_registry_path()

    # Handle inline connect code OR inline --port / --token / --target / --jump overrides seamlessly
    has_inline = any(x is not None for x in (port, token, ssh_target, jump_host, legacy_rsa)) or looks_like_connect_code(name_or_code)
    if has_inline:
        add_server_profile(
            name=None if looks_like_connect_code(name_or_code) else name_or_code,
            connect_code=name_or_code if looks_like_connect_code(name_or_code) else None,
            ssh_target=ssh_target,
            jump_host=jump_host,
            remote_port=port,
            token=token,
            legacy_rsa=legacy_rsa,
            registry_path=reg_path,
            ssh_config_path=ssh_config_path,
        )
        profile = resolve_profile(
            None if looks_like_connect_code(name_or_code) else name_or_code,
            registry_path=reg_path,
        )
    else:
        try:
            profile = resolve_profile(name_or_code, registry_path=reg_path)
        except DomainError as exc:
            if exc.code == "server_profile_missing" and sys.stdin.isatty():
                profile = _prompt_interactive_setup(reg_path)
            else:
                raise

    tok = str(profile.get("token") or "")

    def _browser_url(base: str) -> str:
        return f"{base.rstrip('/')}/#token={tok}" if tok else f"{base.rstrip('/')}/"

    # 1. Direct URL or auto-detected direct LAN reachability (skip SSH completely!)
    direct_hit = _find_direct_reachable_url(profile, timeout=0.9)
    if direct_hit:
        base, _ = direct_hit
        if tok:
            try:
                disc = sync_discovery(profile["name"], base_url=base, registry_path=reg_path)
                print(f"内网直连成功，已同步 {len(disc.get('endpoints') or {})} 个标准 API：{base}", flush=True)
            except DomainError:
                pass
        print(f"SpiceOwl Server 已就绪：{base}", flush=True)
        if not no_browser:
            webbrowser.open(_browser_url(base))
        return 0

    if profile.get("mode") == "direct_url" and not profile.get("ssh_target"):
        raise DomainError(f"SpiceOwl Server at {profile.get('url')} is not reachable.", "remote_unreachable")

    # 2. Reuse existing live tunnel if already running for this profile
    tunnels = _load_active_tunnels(reg_path)
    existing = tunnels.get(profile["name"])
    if isinstance(existing, dict) and existing.get("url") and probe_remote_health(str(existing["url"]), timeout=0.6):
        base = str(existing["url"]).rstrip("/")
        print(f"复用已有 SpiceOwl 隧道：{base}", flush=True)
        if not no_browser:
            webbrowser.open(_browser_url(base))
        return 0

    # 3. Fast non-interactive BatchMode probe: handles passwordless keys AND auto-detects legacy ssh-rsa!
    working_profile = dict(profile)
    legacy_flag = bool(working_profile.get("legacy_rsa"))
    legacy_kex = False
    proc = None
    local_port = 0
    base = ""

    for _ in range(2):
        working_profile["legacy_rsa"] = legacy_flag
        attempt = _start_ssh_tunnel_attempt(
            working_profile,
            batch_mode=True,
            legacy_kex=legacy_kex,
            timeout=5.0,
        )
        if attempt.get("ok"):
            proc = attempt["proc"]
            local_port = attempt["local_port"]
            base = attempt["local_url"]
            if legacy_flag != bool(profile.get("legacy_rsa")):
                add_server_profile(
                    profile["name"],
                    ssh_target=profile.get("ssh_target"),
                    jump_host=profile.get("jump_host"),
                    tunnel_mode=profile.get("tunnel_mode"),
                    remote_port=profile.get("remote_port"),
                    token=tok,
                    legacy_rsa=legacy_flag,
                    registry_path=reg_path,
                )
            break
        classified = attempt.get("classified") or {}
        if classified.get("needs_legacy_rsa") and not legacy_flag:
            legacy_flag = True
            print("检测到旧版 SSH 主机密钥算法，已自动开启 ssh-rsa 兼容并保存配置...", flush=True)
            continue
        if classified.get("needs_legacy_kex") and not legacy_kex:
            legacy_kex = True
            continue
        break

    # 4. If BatchMode needed interactive password, launch interactive TTY SSH with the auto-detected RSA flags!
    if proc is None:
        if legacy_flag != bool(profile.get("legacy_rsa")):
            add_server_profile(
                profile["name"],
                ssh_target=profile.get("ssh_target"),
                jump_host=profile.get("jump_host"),
                tunnel_mode=profile.get("tunnel_mode"),
                remote_port=profile.get("remote_port"),
                token=tok,
                legacy_rsa=legacy_flag,
                registry_path=reg_path,
            )
        working_profile["legacy_rsa"] = legacy_flag
        local_port = pick_free_loopback_port()
        base = f"http://127.0.0.1:{local_port}"
        argv = build_ssh_tunnel_argv(
            working_profile,
            local_port,
            accept_new_host_key=True,
            legacy_kex=legacy_kex,
        )
        print(f"正在打通加密 SSH 隧道 ({profile['name']}) -> {base} ...", flush=True)
        proc = subprocess.Popen(argv)

    try:
        ready_health = probe_remote_health(base, timeout=0.5)
        deadline = time.monotonic() + 60.0
        while not ready_health and time.monotonic() < deadline:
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
        if tok:
            try:
                disc = sync_discovery(profile["name"], base_url=base, registry_path=reg_path)
                print(
                    f"已连通！同步 {len(disc.get('endpoints') or {})} 个标准 API 至 {reg_path}",
                    flush=True,
                )
            except DomainError:
                pass
        print(f"SpiceOwl Web UI: {base}  （按 Ctrl+C 关闭本机隧道；远程服务器继续 24h 运行）", flush=True)
        if not no_browser:
            webbrowser.open(_browser_url(base))
        try:
            proc.wait()
        except KeyboardInterrupt:
            pass
        return 0
    finally:
        if proc.poll() is None:
            terminate_process_tree(proc)
        _save_active_tunnel(reg_path, profile["name"], None)
