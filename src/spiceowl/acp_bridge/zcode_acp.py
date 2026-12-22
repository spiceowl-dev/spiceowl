"""Zero-dependency pure-Python ACP v1 server wrapping the native ZCode agent runtime.

Bridges standard Agent Client Protocol v1 JSON-RPC 2.0 over stdio to ZCode's
``app-server --stdio`` mode, so any machine with ZCode installed connects to
SpiceOwl without Node.js, npm, or third-party ACP adapters.

Usage:
    python -m spiceowl.acp_bridge.zcode_acp

The ZCode Protocol is undocumented and has changed between ZCode releases (0.16
removed ``session/steer`` and ``session/rewind``). This module relies only on the
surface verified against CLI 0.18.0 and reports a protocol mismatch instead of
guessing when the runtime answers with a different shape.

Every prompted session is also registered in the ZCode desktop task index, where
the desktop app would otherwise never list it (see ``zcode_desktop_index``).
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from uuid import uuid4

from spiceowl import __version__
from spiceowl.acp_bridge.zcode_desktop_index import ZcodeDesktopIndex
from spiceowl.acp_bridge.zcode_runtime import (
    ZcodeRuntime,
    ZcodeRuntimeError,
    ZcodeRuntimeProcess,
    find_zcode_runtime,
)
from spiceowl.codex_bridge.transcript import derive_thread_title

ACP_PROTOCOL_VERSION = 1
ZCODE_PROTOCOL_NAME = "ZCode Protocol"
_DELIVERY_KIND = "desktop-continuous"
_DEFAULT_MODE = "build"
_CREATE_TIMEOUT_SECONDS = 60.0
_PROMPT_TIMEOUT_SECONDS = 24 * 60 * 60
_PERMISSION_TIMEOUT_SECONDS = 300.0
_MAX_TOOL_OUTPUT = 8000

# ACP mode ids are the ids SpiceOwl's bridge maps its permission modes onto:
# full_access -> "auto", supervised/safe -> "default". `build` asks before
# side-effecting tools and auto-runs read-only commands; `guarded` is excluded
# because it approves everything.
ACP_MODE_TO_ZCODE = {"default": "build", "plan": "plan", "auto": "yolo"}
ZCODE_MODE_TO_ACP = {"build": "default", "edit": "default", "guarded": "default", "plan": "plan", "yolo": "auto"}
ACP_MODES = (
    {"id": "default", "name": "受控（写入需批准）"},
    {"id": "auto", "name": "全自动（yolo）"},
)
# SpiceOwl's effort vocabulary has no "disabled"; ZCode has no "none".
ACP_THOUGHT_TO_ZCODE = {"none": "disabled", "off": "disabled"}
ZCODE_THOUGHT_TO_ACP = {"disabled": "none"}
# Answered for every `session/requestRuntimePreferences`; the remaining
# preference fields are optional and fall back to the runtime defaults.
_RUNTIME_PREFERENCES = {"nativeSearchEnhancementsEnabled": True}

_NO_RUNTIME_MESSAGE = "未找到本机 ZCode 运行时。请安装 ZCode 桌面版（或在 PATH 上提供 zcode 命令）后重试。"
_NO_MODELS_MESSAGE = (
    "ZCode 运行时没有报告任何可用模型。独立运行的 ZCode 只能使用以 API Key 配置的模型 Provider："
    "请先在 ZCode 设置中添加一个 API Key 模型；若 ZCode 桌面端使用了自定义数据目录，"
    "还需为 SpiceOwl Connector 设置相同的 ZCODE_DATA_BASE_DIR 环境变量。"
)
_MISMATCH_MESSAGE = (
    "ZCode 运行时返回的会话快照与已验证的 ZCode Protocol 不一致（zcode_protocol_mismatch）。"
    "ZCode 可能已更新，请升级 SpiceOwl 后重试。"
)


class _MismatchError(RuntimeError):
    """The runtime answered outside the verified ZCode Protocol surface."""


def _text(value, limit: int) -> str:
    if isinstance(value, str):
        return value[:limit]
    if value is None:
        return ""
    try:
        return json.dumps(value, ensure_ascii=False)[:limit]
    except (TypeError, ValueError):
        return str(value)[:limit]


def _acp_level(level: str) -> str:
    return ZCODE_THOUGHT_TO_ACP.get(level, level)


def _convert_mcp_servers(entries) -> list[dict]:
    """Convert ACP ``session/new`` mcpServers into ZCode ``session/create`` entries."""
    out: list[dict] = []
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name") or "").strip()
        command = str(entry.get("command") or "").strip()
        if not name or not command:
            continue
        args = [str(a) for a in entry.get("args")] if isinstance(entry.get("args"), list) else []
        env: list[dict] = []
        raw_env = entry.get("env")
        if isinstance(raw_env, list):
            env = [{"name": str(kv["name"]), "value": str(kv.get("value") or "")} for kv in raw_env if isinstance(kv, dict) and kv.get("name")]
        elif isinstance(raw_env, dict):
            env = [{"name": str(k), "value": str(v or "")} for k, v in raw_env.items() if k]
        out.append({"name": name, "command": command, "args": args, "env": env})
    return out


def _model_ref(value) -> dict:
    """Return ``{providerId, modelId}`` from a ZCode model reference, or ``{}``."""
    if not isinstance(value, dict):
        return {}
    provider_id = value.get("providerId")
    model_id = value.get("modelId")
    if isinstance(provider_id, str) and isinstance(model_id, str) and provider_id.strip() and model_id.strip():
        return {"providerId": provider_id.strip(), "modelId": model_id.strip()}
    return {}


def _model_id(ref: dict) -> str:
    return f"{ref['providerId']}/{ref['modelId']}" if ref else ""


def _parse_model_id(value: str, fallback_provider: str) -> dict:
    provider, sep, model = str(value or "").strip().partition("/")
    if sep and provider.strip() and model.strip():
        return {"providerId": provider.strip(), "modelId": model.strip()}
    if not sep and model.strip():
        return {"providerId": fallback_provider, "modelId": model.strip()}
    return {}


def _update(session_id: str, update: dict) -> dict:
    return {"sessionId": session_id, "update": update}


class _Turn:
    def __init__(self) -> None:
        self.done = threading.Event()
        self.stop_reason: str | None = None
        self.error: str | None = None
        self.streamed_text = False


class _ZcodeSession:
    def __init__(self, session_id: str, cwd: str) -> None:
        self.session_id = session_id
        self.cwd = cwd  # the workspace the runtime was given; the desktop files the task under it
        self.created_ms = time.time_ns() // 1_000_000
        self.turn: _Turn | None = None
        self.mode = _DEFAULT_MODE
        self.model: dict = {}
        self.available: list[dict] = []
        self.thought_levels: list[str] = []
        self.current_thought: str | None = None  # level reported by the latest snapshot
        self.thought_level: str | None = None    # level the user explicitly chose
        self.default_thought: str | None = None  # level the runtime starts the model at, when it names one

    def ingest_settings(self, settings: dict) -> None:
        model_block = settings.get("model") if isinstance(settings.get("model"), dict) else {}
        self.available = [m for m in (model_block.get("available") or []) if isinstance(m, dict) and _model_ref(m.get("ref"))]
        self.model = _model_ref(model_block.get("current")) or (self.available[0]["ref"] if self.available else {})
        thought = settings.get("thoughtLevel") if isinstance(settings.get("thoughtLevel"), dict) else {}
        self.thought_levels = [str(level.get("value")) for level in (thought.get("available") or []) if isinstance(level, dict) and level.get("value")]
        self.current_thought = str(thought.get("current")) if isinstance(thought.get("current"), str) else None
        self.default_thought = str(thought.get("defaultLevel")) if isinstance(thought.get("defaultLevel"), str) else None

    def preferred_thought(self) -> str | None:
        """The level for a session whose user chose none.

        The runtime runs a selection without a level at the lowest one (`disabled` on
        DeepSeek), so a level has to be named. Use the model default when the runtime
        reports one; catalogs list levels from lowest to highest, so otherwise take the last.
        """
        for level in (self.default_thought, *reversed(self.thought_levels)):
            if level in self.thought_levels:
                return level
        return None

    def ingest_snapshot(self, reply: dict) -> None:
        settings = reply.get("settings") if isinstance(reply.get("settings"), dict) else {}
        if settings:
            self.ingest_settings(settings)
        session = reply.get("session") if isinstance(reply.get("session"), dict) else {}
        mode_block = settings.get("mode") if isinstance(settings.get("mode"), dict) else {}
        if mode_block.get("current") or session.get("mode"):
            self.mode = str(mode_block.get("current") or session.get("mode"))

    def acp_reply(self) -> dict:
        options = [{"value": _acp_level(level), "name": _acp_level(level).capitalize()} for level in self.thought_levels]
        current = self.thought_level or self.current_thought or self.preferred_thought()
        return {
            "sessionId": self.session_id,
            "models": {
                "currentModelId": _model_id(self.model),
                "availableModels": [
                    {"modelId": _model_id(m["ref"]), "name": str(m.get("label") or m["ref"]["modelId"])[:120]}
                    for m in self.available
                ],
            },
            "modes": {"currentModeId": ZCODE_MODE_TO_ACP.get(self.mode, "default"), "availableModes": [dict(m) for m in ACP_MODES]},
            "configOptions": [
                {
                    "id": "thought_level",
                    "category": "thought_level",
                    "type": "select",
                    "currentValue": _acp_level(current) if current else "",
                    "options": options,
                }
            ] if options else [],
        }


class ZcodeAcpServer:
    """Standard ACP v1 JSON-RPC 2.0 server over stdio backed by the native ZCode runtime."""

    def __init__(self, runtime: ZcodeRuntime | None = None, desktop_index: ZcodeDesktopIndex | None = None) -> None:
        self.runtime_spec = runtime if runtime is not None else find_zcode_runtime()
        self.desktop = desktop_index if desktop_index is not None else ZcodeDesktopIndex.from_env()  # None leaves the desktop index untouched
        self.process: ZcodeRuntimeProcess | None = None
        self._write_lock = threading.Lock()
        self._lock = threading.RLock()
        self._sessions: dict[str, _ZcodeSession] = {}
        self._client_waiters: dict[int, tuple[threading.Event, dict]] = {}
        self._next_client_id = 1000

    # ------------------------------------------------------------------
    # ACP transport
    # ------------------------------------------------------------------
    def _send(self, payload: dict) -> None:
        raw = json.dumps(payload, ensure_ascii=False) + "\n"
        with self._write_lock:
            sys.stdout.write(raw)
            sys.stdout.flush()

    def send_notification(self, method: str, params: dict) -> None:
        self._send({"jsonrpc": "2.0", "method": method, "params": params})

    def send_result(self, req_id, result: dict) -> None:
        self._send({"jsonrpc": "2.0", "id": req_id, "result": result})

    def send_error(self, req_id, code: int, message: str) -> None:
        self._send({"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}})

    def call_client(self, method: str, params: dict, *, timeout: float = _PERMISSION_TIMEOUT_SECONDS) -> dict:
        evt = threading.Event()
        box: dict = {}
        with self._lock:
            self._next_client_id += 1
            rid = self._next_client_id
            self._client_waiters[rid] = (evt, box)
        self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        if not evt.wait(timeout=timeout):
            with self._lock:
                self._client_waiters.pop(rid, None)
            raise TimeoutError(f"ACP client request '{method}' timed out.")
        return box.get("message") or {}

    def run_forever(self) -> int:
        try:
            for raw in sys.stdin:
                line = raw.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(msg, dict):
                    continue
                if "method" not in msg and "id" in msg:
                    with self._lock:
                        slot = self._client_waiters.pop(msg["id"], None)
                    if slot is not None:
                        slot[1]["message"] = msg
                        slot[0].set()
                    continue
                try:
                    self._handle_request(msg)
                except (_MismatchError, RuntimeError) as exc:
                    if msg.get("id") is not None:
                        self.send_error(msg["id"], -32002 if isinstance(exc, _MismatchError) else -32000, str(exc)[:800])
        finally:
            self.close()
        return 0

    # ------------------------------------------------------------------
    # ZCode runtime process
    # ------------------------------------------------------------------
    def _ensure_runtime(self) -> ZcodeRuntimeProcess:
        with self._lock:
            if self.process is not None and not self.process.closed:
                return self.process
            if self.runtime_spec is None:
                raise ZcodeRuntimeError(_NO_RUNTIME_MESSAGE)
        proc = ZcodeRuntimeProcess(self.runtime_spec, self._on_notification, self._on_request)
        proc.start(os.getcwd())
        with self._lock:
            self.process = proc
        return proc

    def _runtime(self) -> ZcodeRuntimeProcess:
        proc = self.process
        if proc is None or proc.closed:
            raise ZcodeRuntimeError(proc.failure if proc is not None and proc.failure else "ZCode 运行时未启动。")
        return proc

    def close(self) -> None:
        with self._lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
            proc = self.process
            self.process = None
        if proc is None:
            return
        for sess in sessions:
            try:
                proc.call("session/close", {"sessionId": sess.session_id}, timeout=5.0)
            except ZcodeRuntimeError:
                break
        proc.close()

    def _session(self, session_id) -> _ZcodeSession:
        sess = self._sessions.get(str(session_id or ""))
        if sess is None:
            raise ZcodeRuntimeError("Unknown sessionId.")
        return sess

    # ------------------------------------------------------------------
    # Runtime -> ACP event translation
    # ------------------------------------------------------------------
    def _on_notification(self, method: str, params: dict) -> None:
        if method == "transport/disconnected":
            with self._lock:
                if self.process is not None and self.process.closed:
                    self.process = None
                turns = [s.turn for s in self._sessions.values() if s.turn is not None and not s.turn.done.is_set()]
            for turn in turns:
                turn.error = str(params.get("message") or "ZCode 运行时已断开。")
                turn.done.set()
            return
        sess = self._sessions.get(str(params.get("sessionId") or ""))
        if sess is None:
            return
        if method == "session/event":
            self._on_session_event(sess, params)
        elif method == "session/lifecycle/changed" and params.get("state") == "failed":
            turn = sess.turn
            if turn is not None and not turn.done.is_set():
                last_error = params.get("lastError") if isinstance(params.get("lastError"), dict) else {}
                turn.error = _text(last_error.get("message"), 400) or "ZCode 会话运行时启动失败。"
                turn.done.set()

    def _on_session_event(self, sess: _ZcodeSession, params: dict) -> None:
        payload = params.get("payload") if isinstance(params.get("payload"), dict) else {}
        event_type = str(params.get("type") or "")
        turn = sess.turn
        if turn is None or turn.done.is_set():
            return
        update: dict = {"sessionUpdate": ""}
        if event_type == "turn.completed":
            self._complete_turn(sess, payload)
            return
        if event_type in ("turn.failed", "turn.error", "turn.aborted"):
            turn.error = _text(payload.get("error") or payload.get("message"), 600) or f"ZCode 回合异常结束（{event_type}）。"
            turn.done.set()
            return
        if event_type == "turn.cancelled":
            turn.stop_reason = "cancelled"
            turn.done.set()
            return
        if event_type == "model.streaming":
            kind = str(payload.get("kind") or "")
            if kind == "text_delta":
                delta = payload.get("delta")
                if isinstance(delta, str) and delta:
                    turn.streamed_text = True
                    update = {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": delta}}
            elif kind in ("reasoning_delta", "thinking_delta"):
                delta = payload.get("delta") or payload.get("text") or payload.get("thinking")
                if isinstance(delta, str) and delta:
                    update = {"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": delta}}
            elif kind == "tool_call":
                update = {
                    "sessionUpdate": "tool_call",
                    "toolCallId": str(payload.get("toolCallId") or ""),
                    "title": str(payload.get("toolName") or "Tool call")[:120],
                    "status": "in_progress",
                    "rawInput": payload.get("input"),
                }
        elif event_type == "tool.updated":
            tool_call_id = str(payload.get("toolCallId") or "")
            if payload.get("kind") == "result":
                result = payload.get("result") if isinstance(payload.get("result"), dict) else {}
                update = {
                    "sessionUpdate": "tool_call_update",
                    "toolCallId": tool_call_id,
                    "status": "completed" if result.get("success") is not False else "failed",
                    "rawOutput": _text(result.get("content"), _MAX_TOOL_OUTPUT),
                }
            elif payload.get("kind") == "error":
                error = payload.get("error") if isinstance(payload.get("error"), dict) else {}
                update = {
                    "sessionUpdate": "tool_call_update",
                    "toolCallId": tool_call_id,
                    "status": "failed",
                    "content": _text(error.get("message"), 2000),
                }
        if update["sessionUpdate"]:
            self.send_notification("session/update", _update(sess.session_id, update))

    def _complete_turn(self, sess: _ZcodeSession, payload: dict) -> None:
        turn = sess.turn
        assert turn is not None
        result_type = str(payload.get("resultType") or "")
        response = payload.get("response")
        if result_type == "success":
            turn.stop_reason = "end_turn"
        elif result_type == "cancelled":
            turn.stop_reason = "cancelled"
        else:
            turn.error = _text(payload.get("error") or payload.get("message"), 600) or f"ZCode 回合以 {result_type or '未知状态'} 结束。"
        # Sessions with no streamed deltas still owe the client their final text.
        if turn.stop_reason and isinstance(response, str) and response.strip() and not turn.streamed_text:
            self.send_notification("session/update", _update(sess.session_id, {
                "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": response},
            }))
        turn.done.set()

    def _register_desktop(self, sess: _ZcodeSession, prompt: str, outcome: str | None) -> None:
        """File the session in the ZCode desktop task index; best effort, so a failure there never reaches the turn."""
        if self.desktop is None:
            return
        self.desktop.register({
            "id": sess.session_id,
            "cwd": sess.cwd,
            "title": derive_thread_title(prompt, "SpiceOwl 对话"),
            "mode": sess.mode,
            "model": _model_id(sess.model) or None,
            "created_ms": sess.created_ms,
            "now_ms": time.time_ns() // 1_000_000,
        }, outcome=outcome)

    # ------------------------------------------------------------------
    # Runtime -> client requests
    # ------------------------------------------------------------------
    def _on_request(self, msg: dict) -> None:
        method = str(msg.get("method") or "")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
        proc = self.process
        if proc is None:
            return
        if method == "session/requestRuntimePreferences":
            proc.reply(msg["id"], _RUNTIME_PREFERENCES)
        elif method == "session/readReplyLanguage":
            proc.reply(msg["id"], {})
        elif method == "interaction/requestPermission":
            self._serve_permission(proc, msg, params)
        else:
            proc.reply_error(msg["id"], f"SpiceOwl 的 ZCode ACP 桥不支持的运行时请求：{method}")

    def _serve_permission(self, proc: ZcodeRuntimeProcess, msg: dict, params: dict) -> None:
        options = [o for o in (params.get("options") or []) if isinstance(o, dict) and isinstance(o.get("response"), dict)]
        # The runtime supplies the response for every option it offers; only the
        # one-shot answers are reused so no persistent allow rule is ever written.
        allow = next((o["response"] for o in options if o.get("kind") == "allow_once"), {"decision": "allow"})
        deny = next((o["response"] for o in options if o.get("kind") == "deny"), {"decision": "deny", "reason": "User rejected this tool call in SpiceOwl."})
        tool_name = str(params.get("toolName") or "Tool call")
        if tool_name in ("Bash", "PowerShell", "Shell"):
            kind = "execute"
        elif tool_name in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
            kind = "edit"
        else:
            kind = "other"
        session_id = str(params.get("sessionId") or "")
        allowed = False
        if session_id in self._sessions:
            try:
                reply = self.call_client("session/request_permission", {
                    "sessionId": session_id,
                    "toolCall": {
                        "toolCallId": str(params.get("toolCallId") or f"zcode-perm-{uuid4().hex[:8]}"),
                        "title": tool_name,
                        "kind": kind,
                        "rawInput": params.get("input") if isinstance(params.get("input"), dict) else {},
                    },
                    "options": [
                        {"optionId": "allow_once", "name": "Allow once", "kind": "allow_once"},
                        {"optionId": "reject_once", "name": "Reject", "kind": "reject_once"},
                    ],
                })
                outcome = (reply.get("result") or {}).get("outcome") or {}
                allowed = outcome.get("outcome") == "selected" and outcome.get("optionId") == "allow_once"
            except Exception:  # noqa: BLE001 - an unanswered question is a denial
                allowed = False
        proc.reply(msg["id"], allow if allowed else deny)

    # ------------------------------------------------------------------
    # ACP methods
    # ------------------------------------------------------------------
    def _adopt_session(self, method: str, params: dict, cwd: str) -> dict:
        """Run ``session/create`` or ``session/resume`` and start tracking the returned session."""
        proc = self._ensure_runtime()
        reply = proc.call(method, params, timeout=_CREATE_TIMEOUT_SECONDS)
        protocol = reply.get("protocol") if isinstance(reply.get("protocol"), dict) else {}
        session = reply.get("session") if isinstance(reply.get("session"), dict) else {}
        session_id = session.get("sessionId")
        if protocol.get("name") not in (None, ZCODE_PROTOCOL_NAME) or not isinstance(session_id, str) or not session_id.strip():
            raise _MismatchError(_MISMATCH_MESSAGE)
        sess = _ZcodeSession(session_id, cwd)
        sess.ingest_snapshot(reply)
        if not sess.available:
            try:
                proc.call("session/close", {"sessionId": session_id}, timeout=10.0)
            except ZcodeRuntimeError:
                pass
            raise ZcodeRuntimeError(_NO_MODELS_MESSAGE)
        # A session that carries no level runs at the lowest one; start it at the model default instead.
        level = sess.preferred_thought() if sess.current_thought is None else None
        if level:
            try:
                proc.call("session/setThoughtLevel", {"sessionId": session_id, "thoughtLevel": level}, timeout=20.0)
                sess.current_thought = level
            except ZcodeRuntimeError:
                pass  # the session still works, only at the runtime default
        proc.call("session/subscribe", {"sessionId": session_id, "deliveryKind": _DELIVERY_KIND}, timeout=15.0)
        with self._lock:
            self._sessions[session_id] = sess
        return sess.acp_reply()

    def _handle_request(self, msg: dict) -> None:
        method = msg.get("method")
        rid = msg.get("id")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

        if method == "initialize":
            if self.runtime_spec is None:
                raise ZcodeRuntimeError(_NO_RUNTIME_MESSAGE)
            self._ensure_runtime()
            self.send_result(rid, {
                "protocolVersion": ACP_PROTOCOL_VERSION,
                "agentInfo": {"name": "ZCode (SpiceOwl ACP)", "version": __version__},
                "agentCapabilities": {"loadSession": True, "mcpCapabilities": {"stdio": True}},
                "authMethods": [
                    {
                        "id": "zcode-provider-login",
                        "name": "ZCode Model Providers",
                        "description": "Use the model providers already configured in your local ZCode (API key providers).",
                    }
                ],
            })
            return

        if method == "authenticate":
            self.send_result(rid, {})
            return

        if method == "session/new":
            cwd = str(params.get("cwd") or os.getcwd())
            create_params: dict = {
                "workspace": {"workspacePath": cwd, "workspaceKey": cwd},
                "mode": _DEFAULT_MODE,
                # SpiceOwl derives its own thread titles; skip the extra model call.
                "titleGenerationEnabled": False,
            }
            mcp_servers = _convert_mcp_servers(params.get("mcpServers"))
            if mcp_servers:
                create_params["mcpServers"] = mcp_servers
            self.send_result(rid, self._adopt_session("session/create", create_params, cwd))
            return

        if method == "session/load":
            session_id = str(params.get("sessionId") or "").strip()
            if not session_id:
                raise ZcodeRuntimeError("sessionId is required.")
            if session_id in self._sessions:
                self.send_result(rid, self._sessions[session_id].acp_reply())
                return
            resume_params: dict = {"sessionId": session_id}
            mcp_servers = _convert_mcp_servers(params.get("mcpServers"))
            if mcp_servers:
                resume_params["mcpServers"] = mcp_servers
            self.send_result(rid, self._adopt_session("session/resume", resume_params, str(params.get("cwd") or os.getcwd())))
            return

        if method in ("session/set_model", "session/set_mode", "session/set_config_option", "session/cancel", "session/prompt"):
            self._handle_session_method(method, rid, params)
            return

        if rid is not None:
            self.send_error(rid, -32601, f"Unsupported ACP method: {method}")

    def _handle_session_method(self, method: str, rid, params: dict) -> None:
        sess = self._session(params.get("sessionId"))
        proc = self._runtime()

        if method == "session/set_model":
            ref = _parse_model_id(str(params.get("modelId") or ""), sess.model.get("providerId", ""))
            if not ref:
                raise ZcodeRuntimeError("Invalid modelId.")
            selection: dict = dict(ref)
            # The selection needs a level; without a chosen one the runtime would drop to the lowest.
            level = sess.thought_level or sess.preferred_thought()
            if level:
                selection["options"] = {"reasoningLevel": level}
            reply = proc.call("session/setModel", {"sessionId": sess.session_id, "model": selection}, timeout=20.0)
            sess.ingest_snapshot(reply)
            # A model change can reset the effort to the model default.
            level = sess.thought_level if sess.thought_level in sess.thought_levels else sess.preferred_thought()
            if level and sess.current_thought != level:
                proc.call("session/setThoughtLevel", {"sessionId": sess.session_id, "thoughtLevel": level}, timeout=20.0)
                sess.current_thought = level
            self.send_result(rid, {})
            return

        if method == "session/set_mode":
            zcode_mode = ACP_MODE_TO_ZCODE.get(str(params.get("modeId") or ""), str(params.get("modeId") or ""))
            reply = proc.call("session/setMode", {"sessionId": sess.session_id, "mode": zcode_mode}, timeout=20.0)
            sess.mode = zcode_mode
            sess.ingest_snapshot(reply)
            self.send_result(rid, {})
            return

        if method == "session/set_config_option":
            config_id = str(params.get("configId") or "")
            value = str(params.get("value") or "")
            if config_id == "model":
                ref = _parse_model_id(value, sess.model.get("providerId", ""))
                if ref:
                    reply = proc.call("session/setModel", {"sessionId": sess.session_id, "model": ref}, timeout=20.0)
                    sess.ingest_snapshot(reply)
            elif config_id in ("thought_level", "reasoning_effort", "thinking_level"):
                level = ACP_THOUGHT_TO_ZCODE.get(value.lower(), value.lower())
                if level in sess.thought_levels:
                    proc.call("session/setThoughtLevel", {"sessionId": sess.session_id, "thoughtLevel": level}, timeout=20.0)
                    sess.thought_level = level
                    sess.current_thought = level
            self.send_result(rid, {})
            return

        if method == "session/cancel":
            proc.call("session/stop", {"sessionId": sess.session_id}, timeout=10.0)
            if rid is not None:
                self.send_result(rid, {})
            return

        # session/prompt: ZCode acknowledges `session/send` at once and streams
        # `session/event` notifications until `turn.completed`.
        if sess.turn is not None and not sess.turn.done.is_set():
            raise ZcodeRuntimeError("The previous turn is still running.")
        text = "\n".join(
            str(block.get("text") or "") for block in (params.get("prompt") or []) if isinstance(block, dict) and block.get("type", "text") == "text"
        ).strip()
        turn = _Turn()
        # Registered before `session/send` so no early event is dropped, and
        # cleared again if the runtime never accepts the turn.
        sess.turn = turn
        try:
            proc.call("session/send", {"sessionId": sess.session_id, "content": text}, timeout=30.0)
        except Exception:
            sess.turn = None
            raise

        def _finish() -> None:
            self._register_desktop(sess, text, None)
            turn.done.wait(_PROMPT_TIMEOUT_SECONDS)
            self._register_desktop(sess, text, "error" if turn.error else ("interrupted" if turn.stop_reason == "cancelled" else "completed"))
            if turn.error:
                self.send_error(rid, -32001, turn.error[:800])
            else:
                self.send_result(rid, {"stopReason": turn.stop_reason or "end_turn"})

        threading.Thread(target=_finish, name="zcode-acp-prompt", daemon=True).start()


def main() -> int:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        reconf = getattr(stream, "reconfigure", None)
        if callable(reconf):
            try:
                reconf(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass
    return ZcodeAcpServer().run_forever()


if __name__ == "__main__":
    raise SystemExit(main())
