"""Zero-dependency pure-Python ACP v1 server wrapping the native Claude Code CLI.

Bridges standard Agent Client Protocol v1 JSON-RPC 2.0 over stdio to Claude Code's
built-in bidirectional ``--print --input-format stream-json --output-format stream-json``
SDK transport, so any machine with the native ``claude`` CLI installed can connect
directly to SpiceOwl without requiring Node.js, npm, or external ACP adapter packages.

Usage:
    python -m spiceowl.acp_bridge.claude_acp
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from uuid import uuid4

from spiceowl import __version__
from spiceowl._platform import popen_isolation_kwargs, terminate_process_tree, windows_batch_argv
from spiceowl.acp_bridge.presets import augmented_path_env, find_cli_executable


ACP_PROTOCOL_VERSION = 1

_MODE_TO_CLAUDE: dict[str, str] = {
    "default": "default",
    "code": "default",
    "plan": "plan",
    "accept-edits": "acceptEdits",
    "acceptEdits": "acceptEdits",
    "auto": "auto",
    "bypassPermissions": "bypassPermissions",
}


def _build_mcp_config_dict(mcp_servers: list) -> dict:
    """Convert ACP `session/new` mcpServers array into Claude `--mcp-config` schema."""
    servers: dict[str, dict] = {}
    for entry in mcp_servers or []:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name") or "").strip()
        cmd = str(entry.get("command") or "").strip()
        if not name or not cmd:
            continue
        raw_args = entry.get("args")
        args = [str(a) for a in raw_args] if isinstance(raw_args, list) else []
        env_map: dict[str, str] = {}
        raw_env = entry.get("env")
        if isinstance(raw_env, list):
            for kv in raw_env:
                if isinstance(kv, dict) and kv.get("name"):
                    env_map[str(kv["name"])] = str(kv.get("value") or "")
        elif isinstance(raw_env, dict):
            for k, v in raw_env.items():
                if k:
                    env_map[str(k)] = str(v or "")
        spec: dict = {"type": "stdio", "command": cmd, "args": args}
        if env_map:
            spec["env"] = env_map
        servers[name] = spec
    return {"mcpServers": servers}


def _extract_claude_models(init_resp: dict) -> tuple[str, list[dict], list[str]]:
    raw_models = init_resp.get("models")
    models_out: list[dict] = []
    efforts: list[str] = []
    default_id = ""
    if isinstance(raw_models, list):
        for item in raw_models:
            if not isinstance(item, dict):
                continue
            val = str(item.get("value") or "").strip()
            if not val:
                continue
            if not default_id:
                default_id = val
            if isinstance(item.get("supportedEffortLevels"), list) and not efforts:
                efforts = [str(e) for e in item["supportedEffortLevels"] if isinstance(e, str) and e]
            models_out.append({
                "modelId": val,
                "name": str(item.get("displayName") or val)[:120],
                "description": str(item.get("description") or "")[:240],
            })
    if not models_out:
        models_out = [
            {"modelId": "sonnet", "name": "Claude Sonnet", "description": "Balanced & fast"},
            {"modelId": "opus", "name": "Claude Opus", "description": "Deep reasoning"},
            {"modelId": "haiku", "name": "Claude Haiku", "description": "Fastest responses"},
        ]
        default_id = "sonnet"
    if not efforts:
        efforts = ["low", "medium", "high", "xhigh", "max"]
    return default_id, models_out, efforts


def _text_from_tool_result(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                txt = item.get("text")
                if isinstance(txt, str) and txt:
                    parts.append(txt)
                else:
                    parts.append(json.dumps(item, ensure_ascii=False))
        return "\n".join(parts)
    if content is None:
        return ""
    return json.dumps(content, ensure_ascii=False)


class _ClaudeSession:
    """One persistent Claude Code CLI subprocess managed via bidirectional stream-json."""

    def __init__(
        self,
        session_id: str,
        claude_exe: str,
        cwd: str,
        mcp_servers: list,
        server: "ClaudeAcpServer",
    ) -> None:
        self.session_id = session_id
        self.claude_exe = claude_exe
        self.cwd = cwd
        self.mcp_servers = list(mcp_servers or [])
        self.server = server

        self._lock = threading.RLock()
        self._stdin_lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._tmp_dir: Path | None = None
        self._closed = False

        self._ctrl_waiters: dict[str, tuple[threading.Event, dict]] = {}
        self._turn_done: threading.Event | None = None
        self._turn_result: dict = {}
        self._turn_streamed_text = False
        self._turn_cancelled = False
        self._tool_blocks: dict[int, dict] = {}
        self._tool_names_by_id: dict[str, str] = {}
        self._stderr_tail: list[str] = []

        self.claude_version: str = ""
        self.current_model: str = ""
        self.available_models: list[dict] = []
        self.supported_efforts: list[str] = []
        self.current_mode: str = "default"
        self.current_effort: str = "medium"

    def start(self) -> dict:
        self._tmp_dir = Path(tempfile.mkdtemp(prefix="spiceowl-claude-acp-"))
        argv = [
            self.claude_exe,
            "--print",
            "--input-format", "stream-json",
            "--output-format", "stream-json",
            "--verbose",
            "--include-partial-messages",
            "--permission-prompt-tool", "stdio",
        ]
        mcp_cfg = _build_mcp_config_dict(self.mcp_servers)
        if mcp_cfg["mcpServers"]:
            cfg_path = self._tmp_dir / "mcp-config.json"
            cfg_path.write_text(json.dumps(mcp_cfg, ensure_ascii=False), encoding="utf-8")
            argv.extend(["--mcp-config", str(cfg_path)])

        env = augmented_path_env()
        env.setdefault("PYTHONUTF8", "1")
        env.setdefault("PYTHONIOENCODING", "utf-8")
        self._proc = subprocess.Popen(
            windows_batch_argv(argv),
            cwd=self.cwd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=env,
            **popen_isolation_kwargs(),
        )
        threading.Thread(target=self._read_stdout, name="claude-acp-out", daemon=True).start()
        threading.Thread(target=self._read_stderr, name="claude-acp-err", daemon=True).start()

        init_reply = self._send_control({"subtype": "initialize"}, timeout=20.0)
        self.claude_version = str(init_reply.get("claude_code_version") or "")
        self.current_mode = str(init_reply.get("current_permission_mode") or "default")
        self.current_model, self.available_models, self.supported_efforts = _extract_claude_models(init_reply)
        return init_reply

    def _write_claude(self, obj: dict) -> None:
        line = json.dumps(obj, ensure_ascii=False) + "\n"
        with self._stdin_lock:
            proc = self._proc
            if proc is None or proc.stdin is None or proc.poll() is not None:
                raise RuntimeError("Claude CLI process is not running.")
            proc.stdin.write(line)
            proc.stdin.flush()

    def _send_control(self, request_body: dict, *, timeout: float = 15.0) -> dict:
        req_id = f"ctrl-{uuid4().hex[:10]}"
        evt = threading.Event()
        box: dict = {}
        with self._lock:
            self._ctrl_waiters[req_id] = (evt, box)
        try:
            self._write_claude({
                "type": "control_request",
                "request_id": req_id,
                "request": request_body,
            })
        except Exception:
            with self._lock:
                self._ctrl_waiters.pop(req_id, None)
            raise
        if not evt.wait(timeout=timeout):
            with self._lock:
                self._ctrl_waiters.pop(req_id, None)
            raise TimeoutError(f"Claude control_request '{request_body.get('subtype')}' timed out.")
        if box.get("error"):
            raise RuntimeError(str(box["error"]))
        return box.get("response") or {}

    def set_model(self, model_id: str) -> None:
        if not model_id:
            return
        try:
            self._send_control({"subtype": "set_model", "model": model_id}, timeout=10.0)
            self.current_model = model_id
        except Exception:
            self.current_model = model_id

    def set_mode(self, mode_id: str) -> None:
        mapped = _MODE_TO_CLAUDE.get(mode_id, mode_id)
        try:
            self._send_control({"subtype": "set_permission_mode", "mode": mapped}, timeout=10.0)
            self.current_mode = mapped
        except Exception:
            pass

    def set_effort(self, effort: str) -> None:
        if effort in ("low", "medium", "high", "xhigh", "max"):
            self.current_effort = effort

    def cancel(self) -> None:
        with self._lock:
            self._turn_cancelled = True
        try:
            self._send_control({"subtype": "interrupt"}, timeout=5.0)
        except Exception:
            pass

    def run_prompt(self, prompt_text: str) -> dict:
        done_evt = threading.Event()
        with self._lock:
            self._turn_done = done_evt
            self._turn_result = {}
            self._turn_streamed_text = False
            self._turn_cancelled = False
            self._tool_blocks.clear()

        self._write_claude({
            "type": "user",
            "message": {"role": "user", "content": prompt_text},
        })
        done_evt.wait()
        with self._lock:
            result = dict(self._turn_result)
            self._turn_done = None
        if result.get("fatal_error"):
            raise RuntimeError(str(result["fatal_error"]))
        return {"stopReason": result.get("stopReason", "end_turn")}

    def _read_stderr(self) -> None:
        proc = self._proc
        if proc is None or proc.stderr is None:
            return
        try:
            for line in proc.stderr:
                s = line.strip()
                if s:
                    with self._lock:
                        self._stderr_tail.append(s[:400])
                        self._stderr_tail = self._stderr_tail[-20:]
        except Exception:
            pass

    def _read_stdout(self) -> None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        try:
            for raw in proc.stdout:
                line = raw.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if isinstance(msg, dict):
                    self._handle_claude_event(msg)
        except Exception:
            pass
        finally:
            with self._lock:
                for _, (evt, box) in list(self._ctrl_waiters.items()):
                    box["error"] = "Claude CLI closed stdout unexpectedly."
                    evt.set()
                self._ctrl_waiters.clear()
                if self._turn_done is not None and not self._turn_done.is_set():
                    tail = " | ".join(self._stderr_tail[-3:])
                    self._turn_result = {
                        "fatal_error": f"Claude CLI process exited unexpectedly.{(' ' + tail) if tail else ''}"
                    }
                    self._turn_done.set()

    def _emit_update(self, update: dict) -> None:
        self.server.send_notification("session/update", {
            "sessionId": self.session_id,
            "update": update,
        })

    def _handle_claude_event(self, msg: dict) -> None:
        mtype = msg.get("type")

        if mtype == "control_response":
            resp = msg.get("response") or {}
            req_id = resp.get("request_id")
            with self._lock:
                slot = self._ctrl_waiters.pop(req_id, None)
            if slot is not None:
                evt, box = slot
                if resp.get("subtype") == "error":
                    box["error"] = resp.get("error") or "Claude control_request failed."
                else:
                    box["response"] = resp.get("response") or {}
                evt.set()
            return

        if mtype == "control_request":
            threading.Thread(
                target=self._handle_claude_control_request,
                args=(msg,),
                name="claude-acp-perm",
                daemon=True,
            ).start()
            return

        if mtype == "stream_event":
            ev = msg.get("event")
            if not isinstance(ev, dict):
                return
            ev_type = ev.get("type")
            if ev_type == "content_block_start":
                idx = ev.get("index")
                block = ev.get("content_block") or {}
                if isinstance(idx, int) and block.get("type") == "tool_use":
                    tc_id = str(block.get("id") or f"claude-tc-{uuid4().hex[:8]}")
                    tname = str(block.get("name") or "Tool call")
                    with self._lock:
                        self._tool_blocks[idx] = {"id": tc_id, "name": tname, "input_parts": []}
                        self._tool_names_by_id[tc_id] = tname
                    self._emit_update({
                        "sessionUpdate": "tool_call",
                        "toolCallId": tc_id,
                        "title": tname,
                        "status": "in_progress",
                    })
            elif ev_type == "content_block_delta":
                idx = ev.get("index")
                delta = ev.get("delta") or {}
                dtype = delta.get("type")
                if dtype == "text_delta":
                    txt = delta.get("text")
                    if isinstance(txt, str) and txt:
                        with self._lock:
                            self._turn_streamed_text = True
                        self._emit_update({
                            "sessionUpdate": "agent_message_chunk",
                            "content": {"type": "text", "text": txt},
                        })
                elif dtype == "thinking_delta":
                    txt = delta.get("thinking")
                    if isinstance(txt, str) and txt:
                        self._emit_update({
                            "sessionUpdate": "agent_thought_chunk",
                            "content": {"type": "text", "text": txt},
                        })
                elif dtype == "input_json_delta" and isinstance(idx, int):
                    pj = delta.get("partial_json")
                    if isinstance(pj, str):
                        with self._lock:
                            tb = self._tool_blocks.get(idx)
                            if tb is not None:
                                tb["input_parts"].append(pj)
            elif ev_type == "content_block_stop":
                idx = ev.get("index")
                if isinstance(idx, int):
                    with self._lock:
                        tb = self._tool_blocks.pop(idx, None)
                    if tb is not None:
                        raw_str = "".join(tb["input_parts"]).strip()
                        raw_input: object = None
                        if raw_str:
                            try:
                                raw_input = json.loads(raw_str)
                            except ValueError:
                                raw_input = raw_str
                        self._emit_update({
                            "sessionUpdate": "tool_call_update",
                            "toolCallId": tb["id"],
                            "title": tb["name"],
                            "status": "in_progress",
                            "rawInput": raw_input,
                        })
            return

        if mtype == "assistant":
            message = msg.get("message") or {}
            content = message.get("content") or []
            if isinstance(content, list):
                for block in content:
                    if not isinstance(block, dict):
                        continue
                    btype = block.get("type")
                    if btype == "tool_use":
                        tc_id = str(block.get("id") or "")
                        tname = str(block.get("name") or "Tool call")
                        if tc_id:
                            with self._lock:
                                self._tool_names_by_id[tc_id] = tname
                            self._emit_update({
                                "sessionUpdate": "tool_call_update",
                                "toolCallId": tc_id,
                                "title": tname,
                                "status": "in_progress",
                                "rawInput": block.get("input"),
                            })
                    elif btype == "text":
                        txt = block.get("text")
                        if isinstance(txt, str) and txt:
                            with self._lock:
                                already = self._turn_streamed_text
                            if not already:
                                if msg.get("error") == "authentication_failed" or "Not logged in" in txt:
                                    # Surface in final result error cleanly without duplicate text
                                    continue
                                with self._lock:
                                    self._turn_streamed_text = True
                                self._emit_update({
                                    "sessionUpdate": "agent_message_chunk",
                                    "content": {"type": "text", "text": txt},
                                })
            return

        if mtype == "user":
            message = msg.get("message") or {}
            content = message.get("content") or []
            if isinstance(content, list):
                for block in content:
                    if not isinstance(block, dict) or block.get("type") != "tool_result":
                        continue
                    tc_id = str(block.get("tool_use_id") or "")
                    if not tc_id:
                        continue
                    with self._lock:
                        tname = self._tool_names_by_id.get(tc_id, "Tool call")
                    out_txt = _text_from_tool_result(block.get("content"))
                    self._emit_update({
                        "sessionUpdate": "tool_call_update",
                        "toolCallId": tc_id,
                        "title": tname,
                        "status": "failed" if block.get("is_error") else "completed",
                        "rawOutput": out_txt[:8000],
                    })
            return

        if mtype == "result":
            is_err = bool(msg.get("is_error"))
            res_txt = str(msg.get("result") or "").strip()
            with self._lock:
                cancelled = self._turn_cancelled
                streamed = self._turn_streamed_text
                if cancelled:
                    self._turn_result = {"stopReason": "cancelled"}
                elif is_err:
                    low = res_txt.lower()
                    if "not logged in" in low or "login" in low or "authentication" in low:
                        self._turn_result = {
                            "fatal_error": (
                                "Claude Code 尚未在本机完成登录认证，请先在终端运行 `claude`（或 `claude auth login`）"
                                "完成一次登录，或设置 `ANTHROPIC_API_KEY` 后重试。"
                            )
                        }
                    else:
                        self._turn_result = {"fatal_error": res_txt or "Claude Code returned an execution error."}
                else:
                    if not streamed and res_txt:
                        self._emit_update({
                            "sessionUpdate": "agent_message_chunk",
                            "content": {"type": "text", "text": res_txt},
                        })
                    self._turn_result = {"stopReason": "end_turn"}
                if self._turn_done is not None:
                    self._turn_done.set()

    def _handle_claude_control_request(self, msg: dict) -> None:
        req_id = msg.get("request_id")
        req = msg.get("request") or {}
        subtype = req.get("subtype")
        if subtype == "can_use_tool":
            tool_name = str(req.get("tool_name") or "Tool call")
            tool_input = req.get("input") if isinstance(req.get("input"), dict) else {}
            tool_use_id = str(req.get("tool_use_id") or f"claude-perm-{uuid4().hex[:8]}")
            kind = "execute" if tool_name in ("Bash", "PowerShell") else ("edit" if tool_name in ("Edit", "Write", "NotebookEdit") else "other")
            try:
                reply = self.server.call_client(
                    "session/request_permission",
                    {
                        "sessionId": self.session_id,
                        "toolCall": {
                            "toolCallId": tool_use_id,
                            "title": tool_name,
                            "kind": kind,
                            "rawInput": tool_input,
                        },
                        "options": [
                            {"optionId": "allow_once", "name": "Allow once", "kind": "allow_once"},
                            {"optionId": "reject_once", "name": "Reject", "kind": "reject_once"},
                        ],
                    },
                    timeout=300.0,
                )
                outcome = ((reply.get("result") or {}).get("outcome") or {})
                allowed = outcome.get("outcome") == "selected" and outcome.get("optionId") == "allow_once"
            except Exception:
                allowed = False

            if allowed:
                payload = {"behavior": "allow", "updatedInput": tool_input}
            else:
                payload = {"behavior": "deny", "message": "User denied this tool execution in SpiceOwl."}
            try:
                self._write_claude({
                    "type": "control_response",
                    "response": {"subtype": "success", "request_id": req_id, "response": payload},
                })
            except Exception:
                pass
            return

        # Acknowledge any other unknown control request gracefully
        try:
            self._write_claude({
                "type": "control_response",
                "response": {"subtype": "error", "request_id": req_id, "error": f"Unsupported control subtype: {subtype}"},
            })
        except Exception:
            pass

    def close(self) -> None:
        self._closed = True
        proc = self._proc
        self._proc = None
        if proc is not None:
            try:
                if proc.stdin is not None:
                    proc.stdin.close()
            except OSError:
                pass
            terminate_process_tree(proc, grace_timeout=1.5)
        tmp = self._tmp_dir
        self._tmp_dir = None
        if tmp is not None:
            shutil.rmtree(tmp, ignore_errors=True)


class ClaudeAcpServer:
    """Standard ACP v1 JSON-RPC 2.0 server over stdio backed by native `claude` CLI."""

    def __init__(self, claude_exe: str | None = None) -> None:
        self.claude_exe = claude_exe or os.environ.get("SPICEOWL_CLAUDE_EXECUTABLE") or find_cli_executable("claude")
        self._write_lock = threading.Lock()
        self._lock = threading.RLock()
        self._sessions: dict[str, _ClaudeSession] = {}
        self._client_waiters: dict[int, tuple[threading.Event, dict]] = {}
        self._next_client_id = 1000

    def _send(self, payload: dict) -> None:
        raw = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        with self._write_lock:
            buf = getattr(sys.stdout, "buffer", None)
            if buf is not None:
                buf.write(raw)
                buf.flush()
            else:
                sys.stdout.write(raw.decode("utf-8"))
                sys.stdout.flush()

    def send_notification(self, method: str, params: dict) -> None:
        self._send({"jsonrpc": "2.0", "method": method, "params": params})

    def send_result(self, req_id, result: dict) -> None:
        self._send({"jsonrpc": "2.0", "id": req_id, "result": result})

    def send_error(self, req_id, code: int, message: str) -> None:
        self._send({"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}})

    def call_client(self, method: str, params: dict, *, timeout: float = 300.0) -> dict:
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

    def _handle_request(self, msg: dict) -> None:
        method = msg.get("method")
        rid = msg.get("id")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

        if method == "initialize":
            if not self.claude_exe:
                self.send_error(rid, -32000, "未找到本机 claude 可执行文件，请先安装 Claude Code CLI。")
                return
            self.send_result(rid, {
                "protocolVersion": ACP_PROTOCOL_VERSION,
                "agentInfo": {
                    "name": "Claude Code (SpiceOwl ACP)",
                    "version": __version__,
                },
                "agentCapabilities": {
                    "mcpCapabilities": {"stdio": True},
                },
                "authMethods": [
                    {
                        "id": "claude-login",
                        "name": "Claude Code CLI Login",
                        "description": "Use your existing local Claude Code CLI login (`claude auth login`).",
                    }
                ],
            })
            return

        if method == "authenticate":
            self.send_result(rid, {})
            return

        if method == "session/new":
            if not self.claude_exe:
                self.send_error(rid, -32000, "未找到本机 claude 可执行文件。")
                return
            cwd = str(params.get("cwd") or os.getcwd())
            mcp_servers = params.get("mcpServers") if isinstance(params.get("mcpServers"), list) else []
            sid = f"claude-sess-{uuid4().hex[:12]}"
            sess = _ClaudeSession(sid, self.claude_exe, cwd, mcp_servers, self)
            try:
                sess.start()
            except Exception as exc:
                sess.close()
                self.send_error(rid, -32000, f"启动 Claude Code 会话失败：{exc}")
                return
            with self._lock:
                self._sessions[sid] = sess
            self.send_result(rid, {
                "sessionId": sid,
                "models": {
                    "currentModelId": sess.current_model,
                    "availableModels": sess.available_models,
                },
                "modes": {
                    "currentModeId": sess.current_mode,
                    "availableModes": [
                        {"id": "default", "name": "Default"},
                        {"id": "acceptEdits", "name": "Accept Edits"},
                        {"id": "auto", "name": "Auto"},
                        {"id": "plan", "name": "Plan"},
                    ],
                },
                "configOptions": [
                    {
                        "id": "thought_level",
                        "category": "thought_level",
                        "type": "select",
                        "currentValue": sess.current_effort,
                        "options": [{"value": e, "name": e.capitalize()} for e in sess.supported_efforts],
                    }
                ],
            })
            return

        if method == "session/set_model":
            sid = str(params.get("sessionId") or "")
            mid = str(params.get("modelId") or "")
            with self._lock:
                sess = self._sessions.get(sid)
            if sess is None:
                self.send_error(rid, -32602, "Unknown sessionId.")
                return
            sess.set_model(mid)
            self.send_result(rid, {})
            return

        if method == "session/set_mode":
            sid = str(params.get("sessionId") or "")
            mode_id = str(params.get("modeId") or "")
            with self._lock:
                sess = self._sessions.get(sid)
            if sess is None:
                self.send_error(rid, -32602, "Unknown sessionId.")
                return
            sess.set_mode(mode_id)
            self.send_result(rid, {})
            return

        if method == "session/set_config_option":
            sid = str(params.get("sessionId") or "")
            cid = str(params.get("configId") or "")
            val = str(params.get("value") or "")
            with self._lock:
                sess = self._sessions.get(sid)
            if sess is None:
                self.send_error(rid, -32602, "Unknown sessionId.")
                return
            if cid == "model":
                sess.set_model(val)
            elif cid in ("thought_level", "reasoning_effort", "thinking_level"):
                sess.set_effort(val)
            self.send_result(rid, {})
            return

        if method == "session/cancel":
            sid = str(params.get("sessionId") or "")
            with self._lock:
                sess = self._sessions.get(sid)
            if sess is not None:
                sess.cancel()
            return

        if method == "session/prompt":
            sid = str(params.get("sessionId") or "")
            with self._lock:
                sess = self._sessions.get(sid)
            if sess is None:
                self.send_error(rid, -32602, "Unknown sessionId.")
                return
            blocks = params.get("prompt") if isinstance(params.get("prompt"), list) else []
            prompt_text = "\n".join(
                str(b.get("text") or "") for b in blocks if isinstance(b, dict) and b.get("text")
            ).strip()

            def _run() -> None:
                try:
                    res = sess.run_prompt(prompt_text)
                    self.send_result(rid, res)
                except Exception as exc:
                    self.send_error(rid, -32001, str(exc))

            threading.Thread(target=_run, name="claude-acp-prompt", daemon=True).start()
            return

        if rid is not None:
            self.send_error(rid, -32601, f"Unsupported ACP method: {method}")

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
                self._handle_request(msg)
        finally:
            with self._lock:
                sessions = list(self._sessions.values())
                self._sessions.clear()
            for sess in sessions:
                sess.close()
        return 0


def main() -> int:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        reconf = getattr(stream, "reconfigure", None)
        if callable(reconf):
            try:
                reconf(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass
    return ClaudeAcpServer().run_forever()


if __name__ == "__main__":
    raise SystemExit(main())
