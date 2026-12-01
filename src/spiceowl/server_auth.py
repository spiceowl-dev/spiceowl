"""Authentication, per-user port derivation, and rate limiting for SpiceOwl Server.

Keeps remote EDA server access both human-friendly (works cleanly inside VNC
terminals without shared clipboards) and hardened for multi-user lab servers:
- Deterministic per-user server ports in ``18800..27799`` so teammates never
  compete for ``8765`` and clients can derive the server port automatically from
  the Linux/SSH username without asking the user to type a port.
- Ambiguity-free 8-character short pairing codes (``XXXX-XXXX``, excluding
  ``0/O/1/I/L``) by default, plus optional user-defined passwords stored solely
  as salted PBKDF2-HMAC-SHA256 hashes in ``server.auth.json`` (mode 0600).
- Constant-time verification, per-IP + global login failure rate limiting with
  exponential backoff (HTTP 429 + Retry-After), and Linux owner username
  verification to prevent accidental cross-user logins on shared machines.
"""

from __future__ import annotations

import base64
import getpass
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import threading
import time
import zlib

from spiceowl._platform import chmod_private
from spiceowl.domain.common import DomainError, utcnow


AUTH_CONFIG_FILENAME = "server.auth.json"
AUTH_SCHEMA = "spiceowl.server-auth.v1"

MULTIUSER_PORT_BASE = 18800
MULTIUSER_PORT_SPAN = 9000

# 31 visually unambiguous uppercase ASCII characters (no 0/O/1/I/L).
SHORT_CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
SHORT_CODE_RAW_LEN = 8

MIN_PASSWORD_LEN = 6
MAX_PASSWORD_LEN = 128
PBKDF2_ITERATIONS = 200_000


def derive_user_port(username: str | None = None) -> int:
    """Deterministically map a username to its dedicated SpiceOwl Server port (18800..27799)."""
    key = str(username or "").strip()
    if not key:
        try:
            key = getpass.getuser() or "user"
        except Exception:
            key = "user"
    crc = zlib.crc32(key.encode("utf-8")) & 0xFFFFFFFF
    return MULTIUSER_PORT_BASE + (crc % MULTIUSER_PORT_SPAN)


def generate_short_code() -> str:
    """Generate an 8-character ambiguity-free short pairing code formatted as ``XXXX-XXXX``."""
    raw = "".join(secrets.choice(SHORT_CODE_ALPHABET) for _ in range(SHORT_CODE_RAW_LEN))
    return f"{raw[:4]}-{raw[4:]}"


def normalize_short_code(value: str) -> str:
    """Normalize user-typed short pairing code (case-insensitive, ignores spaces and hyphens)."""
    cleaned = "".join(ch for ch in str(value or "").strip().upper() if ch not in ("-", " ", "\t"))
    return cleaned


def looks_like_short_code(value: str) -> bool:
    norm = normalize_short_code(value)
    return len(norm) == SHORT_CODE_RAW_LEN and all(ch in SHORT_CODE_ALPHABET for ch in norm)


def validate_custom_password(password: str) -> str:
    """Validate a user-chosen server login password (never stripped of intentional interior spaces)."""
    if not isinstance(password, str):
        raise DomainError("密码必须是文本字符串。", "invalid_password")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in password):
        raise DomainError("密码不能包含换行或控制字符。", "invalid_password")
    if len(password) < MIN_PASSWORD_LEN or len(password) > MAX_PASSWORD_LEN:
        raise DomainError(
            f"密码长度需在 {MIN_PASSWORD_LEN} 到 {MAX_PASSWORD_LEN} 个字符之间。",
            "invalid_password",
        )
    if not password.strip():
        raise DomainError("密码不能全为空格。", "invalid_password")
    return password


def hash_secret(secret: str, *, iterations: int = PBKDF2_ITERATIONS) -> str:
    """Hash a password or normalized short code with a random 16-byte salt (PBKDF2-HMAC-SHA256)."""
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", secret.encode("utf-8"), salt, int(iterations))
    salt_b64 = base64.urlsafe_b64encode(salt).decode("ascii").rstrip("=")
    dig_b64 = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return f"pbkdf2_sha256${int(iterations)}${salt_b64}${dig_b64}"


def verify_secret_hash(secret: str, encoded_hash: str) -> bool:
    """Constant-time verification of ``secret`` against an encoded PBKDF2-HMAC-SHA256 hash."""
    if not isinstance(secret, str) or not isinstance(encoded_hash, str):
        return False
    parts = encoded_hash.split("$")
    if len(parts) != 4 or parts[0] != "pbkdf2_sha256":
        return False
    try:
        iterations = int(parts[1])
        if iterations < 10_000 or iterations > 5_000_000:
            return False
        salt_b64 = parts[2] + ("=" * ((4 - len(parts[2]) % 4) % 4))
        dig_b64 = parts[3] + ("=" * ((4 - len(parts[3]) % 4) % 4))
        salt = base64.urlsafe_b64decode(salt_b64.encode("ascii"))
        expected = base64.urlsafe_b64decode(dig_b64.encode("ascii"))
    except Exception:
        return False
    computed = hashlib.pbkdf2_hmac("sha256", secret.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(computed, expected)


def _write_private_json_atomic(state_root: Path, target_path: Path, payload: dict) -> None:
    state_root.mkdir(parents=True, exist_ok=True, mode=0o700)
    temp_path = state_root / f".{target_path.name}.{secrets.token_hex(6)}.tmp"
    text = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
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


def load_auth_config(data_dir: str | Path) -> dict | None:
    """Read ``server.auth.json`` if present and valid; refuses symlinks."""
    state_root = Path(data_dir).expanduser().resolve()
    path = state_root / AUTH_CONFIG_FILENAME
    if path.is_symlink():
        raise DomainError("Server auth file cannot be a symbolic link.", "invalid_server_auth")
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("schema") != AUTH_SCHEMA:
        return None
    mode = data.get("mode")
    if mode not in ("short_code", "password"):
        return None
    return data


def ensure_auth_config(data_dir: str | Path, *, reset_short_code: bool = False) -> tuple[dict, Path, bool]:
    """Load existing ``server.auth.json`` or initialize default 8-char short pairing code."""
    state_root = Path(data_dir).expanduser().resolve()
    state_root.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = state_root / AUTH_CONFIG_FILENAME
    existing = load_auth_config(state_root)
    if existing is not None and not reset_short_code:
        if existing.get("mode") == "password" and isinstance(existing.get("password_hash"), str):
            return existing, path, False
        if (
            existing.get("mode") == "short_code"
            and isinstance(existing.get("short_code_hash"), str)
            and isinstance(existing.get("short_code_display"), str)
        ):
            return existing, path, False

    code = generate_short_code()
    record = {
        "schema": AUTH_SCHEMA,
        "mode": "short_code",
        "short_code_display": code,
        "short_code_hash": hash_secret(normalize_short_code(code)),
        "password_hash": None,
        "updated_at": utcnow(),
    }
    _write_private_json_atomic(state_root, path, record)
    return record, path, True


def set_custom_password(data_dir: str | Path, password: str) -> tuple[dict, Path]:
    """Store a salted PBKDF2 hash of a user-chosen password (never writes plaintext to disk)."""
    valid_pw = validate_custom_password(password)
    state_root = Path(data_dir).expanduser().resolve()
    path = state_root / AUTH_CONFIG_FILENAME
    if path.is_symlink():
        raise DomainError("Server auth file cannot be a symbolic link.", "invalid_server_auth")
    record = {
        "schema": AUTH_SCHEMA,
        "mode": "password",
        "short_code_display": None,
        "short_code_hash": None,
        "password_hash": hash_secret(valid_pw),
        "updated_at": utcnow(),
    }
    _write_private_json_atomic(state_root, path, record)
    return record, path


def clear_custom_password(data_dir: str | Path) -> tuple[dict, Path]:
    """Remove any custom password and generate a fresh 8-char short pairing code."""
    record, path, _ = ensure_auth_config(data_dir, reset_short_code=True)
    return record, path


class LoginRateLimiter:
    """Thread-safe per-IP + global sliding-window rate limiter with exponential lockout."""

    def __init__(
        self,
        *,
        max_failures: int = 5,
        window_seconds: float = 60.0,
        base_lockout_seconds: float = 60.0,
        max_lockout_seconds: float = 600.0,
        global_max_failures: int = 20,
        time_fn=time.monotonic,
    ) -> None:
        self._lock = threading.Lock()
        self._max_failures = max(1, int(max_failures))
        self._window = max(1.0, float(window_seconds))
        self._base_lockout = max(1.0, float(base_lockout_seconds))
        self._max_lockout = max(self._base_lockout, float(max_lockout_seconds))
        self._global_max = max(self._max_failures, int(global_max_failures))
        self._time = time_fn
        # ip -> {"fails": [timestamps], "locked_until": float, "streak": int}
        self._by_ip: dict[str, dict] = {}
        self._global_fails: list[float] = []
        self._global_locked_until: float = 0.0

    def _prune(self, now: float) -> None:
        cutoff = now - self._window
        self._global_fails = [t for t in self._global_fails if t > cutoff]
        if len(self._by_ip) > 512:
            stale = [
                ip for ip, rec in self._by_ip.items()
                if rec["locked_until"] <= now and not any(t > cutoff for t in rec["fails"])
            ]
            for ip in stale[:256]:
                self._by_ip.pop(ip, None)

    def check(self, client_ip: str) -> tuple[bool, int]:
        """Return ``(allowed, retry_after_seconds)``."""
        now = self._time()
        ip = str(client_ip or "unknown")
        with self._lock:
            self._prune(now)
            if self._global_locked_until > now:
                return False, max(1, int(self._global_locked_until - now + 0.999))
            rec = self._by_ip.get(ip)
            if rec and rec["locked_until"] > now:
                return False, max(1, int(rec["locked_until"] - now + 0.999))
            return True, 0

    def record_failure(self, client_ip: str) -> dict:
        """Record a failed login attempt and return remaining attempts / lockout status."""
        now = self._time()
        cutoff = now - self._window
        ip = str(client_ip or "unknown")
        with self._lock:
            self._prune(now)
            self._global_fails.append(now)
            if len(self._global_fails) >= self._global_max:
                self._global_locked_until = max(self._global_locked_until, now + self._base_lockout)

            rec = self._by_ip.setdefault(ip, {"fails": [], "locked_until": 0.0, "streak": 0})
            rec["fails"] = [t for t in rec["fails"] if t > cutoff]
            rec["fails"].append(now)

            if len(rec["fails"]) >= self._max_failures:
                rec["streak"] = min(int(rec["streak"]) + 1, 6)
                lock_secs = min(self._max_lockout, self._base_lockout * (2 ** (rec["streak"] - 1)))
                rec["locked_until"] = now + lock_secs
                rec["fails"] = []
                return {
                    "locked": True,
                    "retry_after": max(1, int(lock_secs + 0.999)),
                    "remaining_attempts": 0,
                }

            if self._global_locked_until > now:
                return {
                    "locked": True,
                    "retry_after": max(1, int(self._global_locked_until - now + 0.999)),
                    "remaining_attempts": 0,
                }

            return {
                "locked": False,
                "retry_after": 0,
                "remaining_attempts": max(0, self._max_failures - len(rec["fails"])),
            }

    def record_success(self, client_ip: str) -> None:
        """Clear per-IP failure history after a verified login."""
        ip = str(client_ip or "unknown")
        with self._lock:
            self._by_ip.pop(ip, None)


class ServerAuthVerifier:
    """Live credential verifier for ``remote_server=True`` with hot-reload of ``server.auth.json``."""

    def __init__(
        self,
        *,
        bearer_token: str,
        data_dir: str | Path | None = None,
        owner_user: str | None = None,
        hostname: str | None = None,
        rate_limiter: LoginRateLimiter | None = None,
    ) -> None:
        self._bearer_token = str(bearer_token)
        self._data_dir = Path(data_dir).expanduser().resolve() if data_dir is not None else None
        self._owner_user = str(owner_user or "").strip() or None
        self._hostname = str(hostname or "").strip() or None
        self._rate_limiter = rate_limiter or LoginRateLimiter()
        self._lock = threading.Lock()
        self._cached_mtime: float | None = None
        self._cached_cfg: dict | None = None

    @property
    def bearer_token(self) -> str:
        return self._bearer_token

    @property
    def owner_user(self) -> str | None:
        return self._owner_user

    @property
    def hostname(self) -> str | None:
        return self._hostname

    @property
    def rate_limiter(self) -> LoginRateLimiter:
        return self._rate_limiter

    def _current_auth_cfg(self) -> dict | None:
        if self._data_dir is None:
            return None
        path = self._data_dir / AUTH_CONFIG_FILENAME
        with self._lock:
            try:
                if path.is_symlink() or not path.is_file():
                    self._cached_mtime = None
                    self._cached_cfg = None
                    return None
                st = path.stat()
                mtime = float(st.st_mtime)
                if self._cached_mtime == mtime and self._cached_cfg is not None:
                    return self._cached_cfg
                cfg = load_auth_config(self._data_dir)
                self._cached_mtime = mtime
                self._cached_cfg = cfg
                return cfg
            except (OSError, DomainError):
                return None

    def auth_mode(self) -> str:
        cfg = self._current_auth_cfg()
        if cfg and cfg.get("mode") in ("password", "short_code"):
            return str(cfg["mode"])
        return "token"

    def verify_bearer(self, supplied: str) -> bool:
        """Verify an API Bearer / X-SpiceOwl-Token header against the active high-entropy token."""
        if not isinstance(supplied, str) or not supplied:
            return False
        return secrets.compare_digest(supplied, self._bearer_token)

    def verify_login_secret(self, secret: str) -> tuple[bool, str]:
        """Verify a login credential submitted to ``POST /api/auth/verify``.

        Accepts:
          - Active high-entropy Bearer token (``spw_...``)
          - Configured custom password (if ``mode == 'password'``)
          - Configured 8-char short pairing code (if ``mode == 'short_code'``, case/hyphen-insensitive)
        """
        if not isinstance(secret, str) or not secret:
            return False, self.auth_mode()
        stripped = secret.strip()
        if stripped and self.verify_bearer(stripped):
            return True, "token"
        cfg = self._current_auth_cfg()
        if not cfg:
            return False, "token"
        mode = cfg.get("mode")
        if mode == "password":
            pw_hash = cfg.get("password_hash")
            if isinstance(pw_hash, str) and verify_secret_hash(secret, pw_hash):
                return True, "password"
            return False, "password"
        if mode == "short_code":
            sc_hash = cfg.get("short_code_hash")
            norm = normalize_short_code(secret)
            if isinstance(sc_hash, str) and len(norm) == SHORT_CODE_RAW_LEN and verify_secret_hash(norm, sc_hash):
                return True, "short_code"
            return False, "short_code"
        return False, "token"
