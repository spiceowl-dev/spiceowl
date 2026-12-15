"""Unified multi-backend Agent bridge routing between native CodexBridge and universal AcpBridge.

Preserves 100% backward compatibility with all existing `/api/codex/*` routes,
tests, and CircuitGit embedded mode while allowing the user to seamlessly pick
any ACP-compatible Agent (Gemini / Antigravity, Claude Code ACP, OpenCode,
Kimi CLI, ZCode, Qwen Code, Goose, or custom ACP command) from the same Web UI.
"""

from __future__ import annotations

from pathlib import Path
import threading

from spiceowl.codex_bridge import CodexBridge
from spiceowl.domain.common import DomainError

from .bridge import AcpBridge
from .presets import KNOWN_BACKEND_IDS, discover_agent_backends


class UnifiedAgentBridge:
    """Drop-in replacement for ``controller.codex`` supporting Codex native + universal ACP."""

    def __init__(
        self,
        directory,
        *,
        mode: str = "standalone",
        dispatch_tool=None,
        tool_definitions=(),
        tool_policy=None,
        codex_executable=None,
        codex_model=None,
        acp_custom_command=None,
        request_timeout: float = 15.0,
        workspace_dir=None,
    ) -> None:
        self.mode = "embedded_in_circuitgit" if mode == "embedded" else mode
        self.directory = Path(directory).expanduser().absolute()
        self.codex_executable = codex_executable
        self.acp_custom_command = acp_custom_command
        self._lock = threading.RLock()

        self._codex = CodexBridge(
            self.directory,
            mode=self.mode,
            dispatch_tool=dispatch_tool,
            tool_definitions=tool_definitions,
            tool_policy=tool_policy,
            executable=codex_executable,
            model=codex_model,
            request_timeout=request_timeout,
            workspace_dir=workspace_dir,
        )
        self._acp = AcpBridge(
            self.directory,
            mode=self.mode,
            dispatch_tool=dispatch_tool,
            tool_definitions=tool_definitions,
            tool_policy=tool_policy,
            custom_command=acp_custom_command,
            model=codex_model,
            request_timeout=max(request_timeout, 20.0),
            workspace_dir=workspace_dir,
            transcripts=self._codex.transcripts,
        )
        self._active_kind: str = "codex"  # "codex" | "acp"

    def _current(self):
        return self._acp if self._active_kind == "acp" else self._codex

    def list_backends(self) -> dict:
        backends = discover_agent_backends(
            codex_executable=self.codex_executable,
            acp_custom_command=self.acp_custom_command,
        )
        # Prefer the first installed backend (Gemini ACP if available on this machine, else Codex)
        recommended = next((b["id"] for b in backends if b["installed"]), "gemini")
        with self._lock:
            active_status = self._current().status()
            active_backend = active_status.get("backend", "codex") if active_status.get("connected") else None
        return {
            "schema": "spiceowl.agent-backends.v1",
            "backends": backends,
            "recommended": recommended,
            "active_backend": active_backend,
        }

    def status(self) -> dict:
        with self._lock:
            st = dict(self._current().status())
            if "protocol" not in st:
                st["protocol"] = "codex"
            if "backend" not in st:
                st["backend"] = "codex"
            if "backend_label" not in st:
                st["backend_label"] = "Codex（原生）"
            return st

    def connect(self, profile: dict | None = None) -> dict:
        profile = {} if profile is None else dict(profile)
        raw_backend = profile.get("backend")
        if raw_backend is None:
            backend = "codex"
        else:
            if not isinstance(raw_backend, str) or raw_backend.strip().lower() not in KNOWN_BACKEND_IDS:
                raise DomainError(f"Unsupported agent backend: {raw_backend!r}.", "acp_unknown_backend")
            backend = raw_backend.strip().lower()

        with self._lock:
            # Cleanly disconnect the other bridge if switching backends
            other = self._codex if backend != "codex" else self._acp
            if other.status().get("connected"):
                other.disconnect()

            if backend == "codex":
                self._active_kind = "codex"
                clean = {k: v for k, v in profile.items() if k not in ("backend", "auth_method")}
                st = self._codex.connect(clean)
                return dict(st) | {"protocol": "codex", "backend": "codex", "backend_label": "Codex（原生）"}

            self._active_kind = "acp"
            return self._acp.connect(profile)

    def create_thread(self, permission_mode=None):
        return self._current().create_thread(permission_mode=permission_mode)

    def select_thread(self, thread_id):
        return self._current().select_thread(thread_id)

    def send_message(self, thread_id, text, request_key, model=None, reasoning_effort=None):
        return self._current().send_message(
            thread_id,
            text,
            request_key,
            model=model,
            reasoning_effort=reasoning_effort,
        )

    def decide(self, approval_id, decision):
        return self._current().decide(approval_id, decision)

    def interrupt(self, reason="user_interrupt"):
        return self._current().interrupt(reason=reason)

    def disconnect(self):
        return self._current().disconnect()

    def set_permission_mode(self, permission_mode, *, confirmed_full_access=False):
        # Keep both bridges aligned on permission mode when disconnected
        with self._lock:
            cur = self._current()
            res = cur.set_permission_mode(permission_mode, confirmed_full_access=confirmed_full_access)
            other = self._codex if cur is self._acp else self._acp
            if not other.status().get("connected"):
                try:
                    other.set_permission_mode(permission_mode, confirmed_full_access=confirmed_full_access)
                except Exception:
                    pass
            return res

    def recovery_report(self):
        return self._current().recovery_report()

    def reconcile_interrupted(self, *, resolution="acknowledge_and_archive", note="", confirmed_side_effects_checked=False):
        return self._current().reconcile_interrupted(
            resolution=resolution,
            note=note,
            confirmed_side_effects_checked=confirmed_side_effects_checked,
        )

    def approval_details(self, approval_id):
        return self._current().approval_details(approval_id)

    def events(self, after=0, limit=200):
        return self._current().events(after=after, limit=limit)

    def history(self, thread_id, *, before=None, before_id=None, limit=60):
        cur = self._current()
        other = self._codex if cur is self._acp else self._acp
        res = cur.history(thread_id, before=before, before_id=before_id, limit=limit)
        if res.get("total", 0) == 0:
            alt = other.history(thread_id, before=before, before_id=before_id, limit=limit)
            if alt.get("total", 0) > 0:
                return alt
        return res

    def list_threads(self, *, limit=50):
        combined: dict[str, dict] = {}
        for bridge in (self._codex, self._acp):
            res = bridge.list_threads(limit=limit)
            for row in res.get("threads") or ():
                tid = row.get("id")
                if not tid:
                    continue
                prev = combined.get(tid)
                if prev is None or (row.get("updated_at") or 0) >= (prev.get("updated_at") or 0):
                    combined[tid] = row
        ordered = sorted(combined.values(), key=lambda r: r.get("updated_at") or 0, reverse=True)
        return {"schema": "spiceowl.codex-threads.v1", "threads": ordered[:limit]}

    def list_models(self):
        return self._current().list_models()

    def auth_status(self):
        return self._current().auth_status()

    def emit_ui_patch(self, meta):
        self._current().emit_ui_patch(meta)

    def close(self):
        try:
            self._acp.close()
        finally:
            self._codex.close()

    def __getattr__(self, name: str):
        return getattr(self._current(), name)
