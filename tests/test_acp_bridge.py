"""Unit and HTTP integration tests for the universal ACP Agent Bridge & stdio MCP proxy."""

from __future__ import annotations

import contextlib
import http.client
import json
import os
from pathlib import Path
import shlex
import sys
import tempfile
import threading
import time
import unittest
from tests.support import start_server
from unittest.mock import patch

from spiceowl.acp_bridge import (
    AcpBridge,
    UnifiedAgentBridge,
    discover_agent_backends,
    resolve_acp_command,
)
from spiceowl.domain.common import DomainError
from spiceowl.service import Controller
from spiceowl.web.server import make_server


FAKE_ACP_AGENT_SCRIPT = r'''
import json
import os
import subprocess
import sys
import threading

write_lock = threading.Lock()
mcp_proc = None
mcp_lock = threading.Lock()
mcp_id = 0
cancel_event = threading.Event()
pending_client_replies = {}
pending_lock = threading.Lock()
next_req_id = 100


def send(obj):
    line = json.dumps(obj, ensure_ascii=False) + "\n"
    with write_lock:
        sys.stdout.write(line)
        sys.stdout.flush()


def start_mcp(spec):
    global mcp_proc
    env = os.environ.copy()
    for item in spec.get("env") or []:
        if isinstance(item, dict) and item.get("name"):
            env[str(item["name"])] = str(item.get("value") or "")
    mcp_proc = subprocess.Popen(
        [spec["command"], *(spec.get("args") or [])],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        bufsize=1,
        env=env,
    )


def mcp_rpc(method, params=None):
    global mcp_id
    with mcp_lock:
        mcp_id += 1
        rid = mcp_id
        req = {"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}}
        mcp_proc.stdin.write(json.dumps(req) + "\n")
        mcp_proc.stdin.flush()
        raw = mcp_proc.stdout.readline()
        if not raw:
            raise RuntimeError("MCP server closed stdout")
        return json.loads(raw)


def call_client(method, params):
    global next_req_id
    evt = threading.Event()
    box = {}
    with pending_lock:
        next_req_id += 1
        rid = next_req_id
        pending_client_replies[rid] = (evt, box)
    send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
    evt.wait(timeout=15)
    return box.get("msg", {})


def handle_prompt(req_id, params):
    sid = params.get("sessionId", "sess-fake-1")
    blocks = params.get("prompt") or []
    text = "\n".join(b.get("text", "") for b in blocks if isinstance(b, dict))
    cancel_event.clear()

    if "CANCEL_ME" in text:
        send({
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {
                "sessionId": sid,
                "update": {"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "Working..."}},
            },
        })
        cancel_event.wait(timeout=10)
        send({"jsonrpc": "2.0", "id": req_id, "result": {"stopReason": "cancelled"}})
        return

    if "ACP_PERM" in text:
        reply = call_client("session/request_permission", {
            "sessionId": sid,
            "toolCall": {"toolCallId": "tc-perm-1", "title": "Run shell check", "kind": "execute", "rawInput": {"cmd": "uname -a"}},
            "options": [
                {"optionId": "allow_once", "name": "Allow once", "kind": "allow_once"},
                {"optionId": "reject_once", "name": "Reject", "kind": "reject_once"},
            ],
        })
        outcome = (reply.get("result") or {}).get("outcome") or {}
        send({
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {
                "sessionId": sid,
                "update": {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": f"PERM_OUTCOME={json.dumps(outcome, sort_keys=True)}"},
                },
            },
        })
        send({"jsonrpc": "2.0", "id": req_id, "result": {"stopReason": "end_turn"}})
        return

    if "READ_TOOL" in text and mcp_proc is not None:
        send({
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {
                "sessionId": sid,
                "update": {"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "Checking MCP tools..."}},
            },
        })
        # Simulate ACP agents (like agy acp) asking permission before invoking our own read-only MCP tool
        perm_reply = call_client("session/request_permission", {
            "sessionId": sid,
            "toolCall": {"toolCallId": "tc-mcp-perm-1", "title": "Run mcp_spiceowl_spiceowl_read_ping", "kind": "other"},
            "options": [
                {"optionId": "allow_once", "name": "Allow once", "kind": "allow_once"},
                {"optionId": "reject_once", "name": "Reject", "kind": "reject_once"},
            ],
        })
        if ((perm_reply.get("result") or {}).get("outcome") or {}).get("optionId") != "allow_once":
            send({"jsonrpc": "2.0", "id": req_id, "result": {"stopReason": "end_turn"}})
            return
        listed = mcp_rpc("tools/list", {})
        tool_names = sorted(t["name"] for t in listed.get("result", {}).get("tools", []))
        send({
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {
                "sessionId": sid,
                "update": {
                    "sessionUpdate": "tool_call",
                    "toolCallId": "tc-read-1",
                    "title": "spiceowl_read_ping",
                    "status": "in_progress",
                    "rawInput": {"tag": "alpha"},
                },
            },
        })
        called = mcp_rpc("tools/call", {"name": "spiceowl_read_ping", "arguments": {"tag": "alpha"}})
        payload_txt = ((called.get("result") or {}).get("content") or [{}])[0].get("text", "")
        send({
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {
                "sessionId": sid,
                "update": {
                    "sessionUpdate": "tool_call_update",
                    "toolCallId": "tc-read-1",
                    "title": "spiceowl_read_ping",
                    "status": "completed",
                    "rawOutput": payload_txt,
                },
            },
        })
        send({
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {
                "sessionId": sid,
                "update": {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": f"TOOLS={','.join(tool_names)} RESULT={payload_txt}"},
                },
            },
        })
        send({"jsonrpc": "2.0", "id": req_id, "result": {"stopReason": "end_turn"}})
        return

    if "APPROVAL_TOOL" in text and mcp_proc is not None:
        called = mcp_rpc("tools/call", {"name": "spiceowl_submit_sim", "arguments": {"cell": "inv_tb"}})
        is_err = bool((called.get("result") or {}).get("isError"))
        payload_txt = ((called.get("result") or {}).get("content") or [{}])[0].get("text", "")
        send({
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {
                "sessionId": sid,
                "update": {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": f"IS_ERR={is_err} RESULT={payload_txt}"},
                },
            },
        })
        send({"jsonrpc": "2.0", "id": req_id, "result": {"stopReason": "end_turn"}})
        return

    send({
        "jsonrpc": "2.0",
        "method": "session/update",
        "params": {
            "sessionId": sid,
            "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Hello from Fake ACP!"}},
        },
    })
    send({"jsonrpc": "2.0", "id": req_id, "result": {"stopReason": "end_turn"}})


def main():
    # Emit a benign non-JSON banner line on startup to verify transport ignores noise
    sys.stdout.write("Fake ACP Agent booting...\n")
    sys.stdout.flush()
    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        msg = json.loads(raw)
        if "method" not in msg and "id" in msg:
            with pending_lock:
                slot = pending_client_replies.pop(msg["id"], None)
            if slot:
                slot[1]["msg"] = msg
                slot[0].set()
            continue

        method = msg.get("method")
        rid = msg.get("id")
        params = msg.get("params") or {}
        if method == "initialize":
            send({
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "protocolVersion": 1,
                    "agentInfo": {"name": "Fake Gemini ACP", "version": "9.9.9"},
                    "agentCapabilities": {"mcpCapabilities": {"stdio": True}},
                    "authMethods": [{"id": "oauth", "name": "Local OAuth"}],
                },
            })
        elif method == "session/new":
            servers = params.get("mcpServers") or []
            for s in servers:
                if isinstance(s, dict) and s.get("name") == "spiceowl":
                    start_mcp(s)
                    mcp_rpc("initialize", {"protocolVersion": "2024-11-05", "clientInfo": {"name": "fake-acp"}})
            send({
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "sessionId": "sess-fake-1",
                    "models": {
                        "currentModelId": "gemini-3.8-flash",
                        "availableModels": [
                            {"modelId": "gemini-3.8-flash", "name": "Gemini 3.8 Flash", "description": "Fast model"},
                            {"modelId": "gemini-4-neon", "name": "Gemini 4 Neon", "description": "Reasoning model"},
                        ],
                    },
                    "modes": {
                        "currentModeId": "default",
                        "availableModes": [
                            {"id": "default", "name": "Default"},
                            {"id": "accept-edits", "name": "Accept Edits"},
                            {"id": "plan", "name": "Plan"},
                        ],
                    },
                    "configOptions": [
                        {
                            "id": "thought_level",
                            "category": "thought_level",
                            "type": "select",
                            "currentValue": "medium",
                            "options": [
                                {"value": "low", "name": "Low"},
                                {"value": "medium", "name": "Medium"},
                                {"value": "high", "name": "High"},
                                {"value": "max", "name": "Max"},
                            ],
                        }
                    ],
                },
            })
        elif method in ("session/set_model", "session/set_config_option", "session/set_mode", "authenticate"):
            send({"jsonrpc": "2.0", "id": rid, "result": {}})
        elif method == "session/cancel":
            cancel_event.set()
        elif method == "session/prompt":
            threading.Thread(target=handle_prompt, args=(rid, params), daemon=True).start()
        elif rid is not None:
            send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"Unknown method {method}"}})

    if mcp_proc is not None:
        try:
            mcp_proc.terminate()
        except OSError:
            pass


if __name__ == "__main__":
    main()
'''


def _wait_until(predicate, timeout=12.0, interval=0.05):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        val = predicate()
        if val:
            return val
        time.sleep(interval)
    return predicate()


class AcpPresetTests(unittest.TestCase):
    def test_discover_backends_never_spawns_subprocesses(self):
        with patch("subprocess.Popen", side_effect=AssertionError("discovery must be pure filesystem")):
            backends = discover_agent_backends()
        ids = [b["id"] for b in backends]
        self.assertIn("gemini", ids)
        self.assertIn("codex", ids)
        self.assertIn("claude", ids)
        self.assertIn("deepseek", ids)
        self.assertIn("cursor", ids)
        self.assertIn("kimi", ids)
        self.assertIn("opencode", ids)

    def test_resolve_gemini_falls_back_to_agy(self):
        def fake_find(name, env=None):
            return "/mock/bin/agy" if name == "agy" else None

        with patch("spiceowl.acp_bridge.presets.find_cli_executable", side_effect=fake_find):
            argv, meta = resolve_acp_command("gemini")
        self.assertEqual(argv, ["/mock/bin/agy", "acp"])
        self.assertEqual(meta["id"], "gemini")

    def test_resolve_claude_falls_back_to_builtin_acp_wrapper(self):
        def fake_find(name, env=None):
            return "/mock/bin/claude" if name == "claude" else None

        with patch("spiceowl.acp_bridge.presets.find_cli_executable", side_effect=fake_find):
            argv, meta = resolve_acp_command("claude")
        self.assertEqual(argv, [sys.executable, "-X", "utf8", "-m", "spiceowl.acp_bridge.claude_acp"])
        self.assertEqual(meta["id"], "claude")

    def test_resolve_zcode_falls_back_to_builtin_acp_wrapper(self):
        from spiceowl.acp_bridge import presets as acp_presets
        from spiceowl.acp_bridge.zcode_runtime import ZcodeRuntime

        runtime = ZcodeRuntime(["/mock/ZCode/ZCode.exe", "/mock/ZCode/resources/glm/zcode.cjs"], kind="electron")
        with patch.object(acp_presets, "_zcode_runtime", return_value=runtime):
            argv, meta = resolve_acp_command("zcode")
            row = next(b for b in discover_agent_backends() if b["id"] == "zcode")
        self.assertEqual(argv, [sys.executable, "-X", "utf8", "-m", "spiceowl.acp_bridge.zcode_acp"])
        self.assertEqual((meta["id"], meta["protocol"]), ("zcode", "acp"))
        self.assertTrue(row["installed"])
        self.assertEqual(row["command_preview"], "ZCode.exe zcode.cjs app-server (内置 ACP)")
        with patch.object(acp_presets, "_zcode_runtime", return_value=None):
            missing = next(b for b in discover_agent_backends() if b["id"] == "zcode")
        self.assertFalse(missing["installed"])
        self.assertEqual(missing["command_preview"], "zcode app-server")

    def test_resolve_custom_and_reject_unknown_backend(self):
        argv, meta = resolve_acp_command("acp_custom", custom_command=f"{shlex.quote(sys.executable)} -c pass")
        self.assertEqual(argv, [sys.executable, "-c", "pass"])
        self.assertEqual(meta["id"], "acp_custom")
        # Windows posix=False quote stripping works for both single- and double-quoted paths with spaces
        from spiceowl.acp_bridge import presets as acp_presets
        with patch.object(acp_presets, "IS_WINDOWS", True), \
                patch.object(acp_presets, "find_cli_executable", side_effect=lambda p: p if not p.startswith(('"', "'")) else None):
            win_argv, _ = resolve_acp_command("acp_custom", custom_command='"C:\\Program Files\\My Agent\\agent.exe" --flag "hello world"')
            self.assertEqual(win_argv, [r"C:\Program Files\My Agent\agent.exe", "--flag", "hello world"])
            win_sq, _ = resolve_acp_command("acp_custom", custom_command="'C:\\Python312\\python.exe' -c pass")
            self.assertEqual(win_sq, [r"C:\Python312\python.exe", "-c", "pass"])
        with self.assertRaises(DomainError) as ctx:
            resolve_acp_command("not_a_real_backend")
        self.assertEqual(ctx.exception.code, "acp_unknown_backend")


class AcpBridgeProtocolTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.script = self.root / "fake_acp_agent.py"
        self.script.write_text(FAKE_ACP_AGENT_SCRIPT, encoding="utf-8")
        self.custom_cmd = f"{shlex.quote(sys.executable)} {shlex.quote(str(self.script))}"
        self.submitted_calls: list[dict] = []

        self.tool_defs = [
            {
                "name": "spiceowl_read_ping",
                "description": "Read-only ping tool",
                "inputSchema": {"type": "object", "properties": {"tag": {"type": "string"}}},
            },
            {
                "name": "spiceowl_submit_sim",
                "description": "Approval-gated simulation submit",
                "inputSchema": {"type": "object", "properties": {"cell": {"type": "string"}}},
            },
        ]

        def policy(name, _args):
            return "approval" if name == "spiceowl_submit_sim" else "read"

        def dispatch(name, args, context=None):
            if name == "spiceowl_read_ping":
                return {"pong": args.get("tag"), "thread": (context or {}).get("thread_id")}
            if name == "spiceowl_submit_sim":
                self.submitted_calls.append({"args": args, "context": context})
                return {"submitted": True, "cell": args.get("cell")}
            raise DomainError("Unknown tool")

        self.bridge = AcpBridge(
            self.root / "bridge_state",
            mode="standalone",
            dispatch_tool=dispatch,
            tool_policy=policy,
            tool_definitions=self.tool_defs,
            custom_command=self.custom_cmd,
            workspace_dir=self.root,
        )

    def tearDown(self):
        self.bridge.close()
        self.temp.cleanup()

    def _collect_turn_text(self, after_cursor: int) -> str:
        evts = self.bridge.events(after=after_cursor)["events"]
        return "".join(
            e["params"].get("delta", "")
            for e in evts
            if e["method"] == "item/agentMessage/delta"
        )

    def test_resume_timeout_preserves_current_session(self):
        from spiceowl.codex_bridge import BridgeError

        self.bridge.connect({"backend": "acp_custom"})
        original = self.bridge.create_thread()["thread_id"]
        with patch.object(self.bridge.rpc, "call", side_effect=BridgeError("timeout", "acp_timeout")):
            with self.assertRaises(BridgeError) as err:
                self.bridge.select_thread("archived-session")
        self.assertEqual(err.exception.code, "acp_timeout")
        self.assertEqual(self.bridge.status()["thread_id"], original)

    def test_connect_models_auth_and_mcp_read_tool_roundtrip(self):
        st = self.bridge.connect({"backend": "acp_custom"})
        self.assertTrue(st["connected"])
        self.assertEqual(st["protocol"], "acp")
        self.assertEqual(st["backend"], "acp_custom")
        self.assertEqual(st["agent_info"]["name"], "Fake Gemini ACP")

        th = self.bridge.create_thread()
        self.assertEqual(th["thread_id"], "sess-fake-1")

        models = self.bridge.list_models()
        self.assertEqual(models["default_model"], "gemini-3.8-flash")
        self.assertEqual([m["id"] for m in models["models"]], ["gemini-3.8-flash", "gemini-4-neon"])
        self.assertEqual(models["models"][0]["supportedReasoningEfforts"], ["low", "medium", "high", "max"])

        auth = self.bridge.auth_status()
        self.assertEqual(auth["account"]["account_type"], "acp")
        self.assertIn("Fake Gemini ACP", auth["account"]["plan_type"])

        cursor_before = self.bridge.events()["latest_cursor"]
        self.bridge.send_message("sess-fake-1", "Please run READ_TOOL now", "req-read-1", model="gemini-4-neon", reasoning_effort="high")
        self.assertTrue(_wait_until(lambda: self.bridge.status()["state"] == "complete"))

        evts = self.bridge.events(after=cursor_before)["events"]
        methods = [e["method"] for e in evts]
        self.assertIn("tool/result", methods)
        self.assertIn("turn/completed", methods)
        # MCP tool/result reuses ACP toolCallId so the UI does not double-count steps
        tool_result_evt = next(e for e in evts if e["method"] == "tool/result")
        self.assertEqual(tool_result_evt["params"]["call_id"], "tc-read-1")
        # Thought chunk should be finalized as completed once assistant text starts
        thought_done = [
            e for e in evts
            if e["method"] == "item/completed" and str((e["params"].get("item") or {}).get("id", "")).startswith("thought:")
        ]
        self.assertTrue(thought_done)
        text = self._collect_turn_text(cursor_before)
        self.assertIn("spiceowl_read_ping", text)
        self.assertIn('"pong": "alpha"', text)

    def test_acp_model_sorting_and_bundled_skills_guidance(self):
        from spiceowl.acp_bridge.bridge import _acp_system_guidance, _sort_acp_models

        raw = [
            {"id": "gemini-4-neon-high"},
            {"id": "gemini-4-neon-xhigh"},
            {"id": "gemini-4-neon-medium"},
            {"id": "gemini-4-neon-low"},
            {"id": "gemini-3.8-flash-high"},
            {"id": "gemini-3.8-flash-low"},
        ]
        sorted_ids = [m["id"] for m in _sort_acp_models(raw)]
        self.assertEqual(
            sorted_ids,
            [
                "gemini-4-neon-low",
                "gemini-4-neon-medium",
                "gemini-4-neon-high",
                "gemini-4-neon-xhigh",
                "gemini-3.8-flash-low",
                "gemini-3.8-flash-high",
            ],
        )
        guidance = _acp_system_guidance("safe")
        self.assertIn("spiceowl-quick-ops", guidance)
        self.assertIn("spiceowl-sim-submit", guidance)
        self.assertIn("spiceowl-sim-report-fast", guidance)
        self.assertIn("1-Shot Library Open Fast Path", guidance)

    def test_acp_guidance_tells_namespaced_agents_the_real_tool_names(self):
        from spiceowl.acp_bridge.bridge import _acp_system_guidance

        # ZCode exposes the SpiceOwl MCP server as mcp__spiceowl__<tool>. A model that called the bare
        # `chipdock_workbench` once got Tool not found and told the user the session had no ChipDock.
        for mode in ("safe", "supervised", "full_access"):
            with self.subTest(mode=mode):
                guidance = _acp_system_guidance(mode)
                self.assertIn("`mcp__spiceowl__chipdock_workbench`", guidance)
                self.assertIn("retry with the `mcp__spiceowl__` prefix", guidance)
                self.assertIn("NEVER tell the user to switch to another session", guidance)

    def test_grouped_config_options_account_preference_and_streamable_http_mcp(self):
        from spiceowl.acp_bridge.bridge import _LocalToolGateway

        # 1. Grouped configOptions (DeepSeek Harness ACP shape) prioritizes *-account models
        self.bridge.agent_capabilities = {"mcpCapabilities": {"http": True}}
        self.bridge._ingest_session_metadata({
            "configOptions": [
                {
                    "id": "model",
                    "category": "model",
                    "type": "select",
                    "currentValue": '["deepseek-official","deepseek-v4-flash"]',
                    "options": [
                        {
                            "group": "deepseek-official",
                            "name": "DeepSeek",
                            "options": [{"value": '["deepseek-official","deepseek-v4-flash"]', "name": "deepseek-v4-flash"}],
                        },
                        {
                            "group": "deepseek-account",
                            "name": "DeepSeek Account",
                            "options": [
                                {"value": '["deepseek-account","deepseek-flash"]', "name": "DeepSeek-V4.1-Flash"},
                                {"value": '["deepseek-account","deepseek-v4-pro"]', "name": "DeepSeek-V4-Pro"},
                            ],
                        },
                    ],
                },
                {
                    "id": "reasoning_effort",
                    "category": "thought_level",
                    "type": "select",
                    "currentValue": "high",
                    "options": [{"value": "off", "name": "Off"}, {"value": "low", "name": "Low"}],
                },
            ]
        })
        self.assertEqual(self.bridge._auto_preferred_model, '["deepseek-account","deepseek-flash"]')
        self.assertEqual(self.bridge.available_models[0]["id"], '["deepseek-account","deepseek-flash"]')
        self.assertEqual(self.bridge.supported_efforts, ["off", "low"])

        # 2. Streamable HTTP MCP endpoint (/mcp) on _LocalToolGateway
        gw = _LocalToolGateway(
            list_tools_fn=lambda: [{"name": "spiceowl_ping", "description": "Ping", "inputSchema": {"type": "object"}}],
            call_tool_fn=lambda name, args: (True, {"tool": name, "echo": args.get("v")}),
        )
        try:
            self.bridge.gateway = gw
            specs = self.bridge._mcp_server_spec()
            self.assertEqual(len(specs), 1)
            self.assertEqual(specs[0]["type"], "http")
            self.assertTrue(specs[0]["url"].endswith("/mcp"))

            conn = http.client.HTTPConnection("127.0.0.1", gw.port, timeout=5)
            headers = {"Content-Type": "application/json", "Authorization": f"Bearer {gw.secret}"}
            conn.request("POST", "/mcp", json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}}), headers)
            r1 = conn.getresponse()
            self.assertEqual(r1.status, 200)
            self.assertEqual(json.loads(r1.read())["result"]["serverInfo"]["name"], "spiceowl")
            conn.close()

            conn = http.client.HTTPConnection("127.0.0.1", gw.port, timeout=5)
            conn.request("POST", "/mcp", json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "spiceowl_ping", "arguments": {"v": 42}}}), headers)
            r2 = conn.getresponse()
            self.assertEqual(r2.status, 200)
            res2 = json.loads(r2.read())["result"]
            self.assertFalse(res2["isError"])
            self.assertIn('"echo": 42', res2["content"][0]["text"])
            conn.close()
        finally:
            self.bridge.gateway = None
            gw.close()

    def test_mcp_approval_gate_approve_deny_and_full_access(self):
        self.bridge.connect({"backend": "acp_custom"})
        self.bridge.create_thread()

        # 1. Safe mode -> deny prevents execution
        c1 = self.bridge.events()["latest_cursor"]
        self.bridge.send_message("sess-fake-1", "Run APPROVAL_TOOL deny case", "req-apr-deny")
        pending = _wait_until(lambda: self.bridge.status()["pending_approvals"])
        self.assertEqual(len(pending), 1)
        self.assertEqual(self.bridge.status()["state"], "awaiting_approval")
        self.bridge.decide(pending[0]["approval_id"], "deny")
        self.assertTrue(_wait_until(lambda: self.bridge.status()["state"] == "complete"))
        self.assertEqual(len(self.submitted_calls), 0)
        self.assertIn("IS_ERR=True", self._collect_turn_text(c1))

        # 2. Safe mode -> approve executes tool
        c2 = self.bridge.events()["latest_cursor"]
        self.bridge.send_message("sess-fake-1", "Run APPROVAL_TOOL approve case", "req-apr-ok")
        pending2 = _wait_until(lambda: self.bridge.status()["pending_approvals"])
        self.assertEqual(len(pending2), 1)
        self.bridge.decide(pending2[0]["approval_id"], "approve")
        self.assertTrue(_wait_until(lambda: self.bridge.status()["state"] == "complete"))
        self.assertEqual(len(self.submitted_calls), 1)
        self.assertEqual(self.submitted_calls[0]["args"], {"cell": "inv_tb"})
        self.assertIn("IS_ERR=False", self._collect_turn_text(c2))

        # 3. Full access mode resets thread cleanly and auto-approves on the new session
        st_full = self.bridge.set_permission_mode("full_access", confirmed_full_access=True)
        self.assertIsNone(st_full["thread_id"])
        self.bridge.create_thread()
        c3 = self.bridge.events()["latest_cursor"]
        self.bridge.send_message("sess-fake-1", "Run APPROVAL_TOOL full_access", "req-apr-full")
        self.assertTrue(_wait_until(lambda: self.bridge.status()["state"] == "complete"))
        self.assertEqual(len(self.submitted_calls), 2)
        self.assertIn("IS_ERR=False", self._collect_turn_text(c3))

    def test_acp_native_permission_and_cancel(self):
        self.bridge.connect({"backend": "acp_custom"})
        self.bridge.create_thread()

        # Native ACP session/request_permission gated in safe mode
        c1 = self.bridge.events()["latest_cursor"]
        self.bridge.send_message("sess-fake-1", "Trigger ACP_PERM now", "req-perm-1")
        pending = _wait_until(lambda: self.bridge.status()["pending_approvals"])
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["method"], "session/request_permission")
        self.bridge.decide(pending[0]["approval_id"], "approve")
        self.assertTrue(_wait_until(lambda: self.bridge.status()["state"] == "complete"))
        self.assertIn('"optionId": "allow_once"', self._collect_turn_text(c1))

        # session/cancel via interrupt()
        self.bridge.send_message("sess-fake-1", "Trigger CANCEL_ME now", "req-cancel-1")
        self.assertTrue(_wait_until(lambda: self.bridge.status()["state"] == "running"))
        res = self.bridge.interrupt()
        self.assertTrue(res["interrupted"])
        self.assertEqual(self.bridge.status()["state"], "interrupted")


class AcpHttpIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.script = self.root / "fake_acp_http.py"
        self.script.write_text(FAKE_ACP_AGENT_SCRIPT, encoding="utf-8")
        self.custom_cmd = f"{shlex.quote(sys.executable)} {shlex.quote(str(self.script))}"
        self.app = Controller(self.root / "data", agent_mode="standalone")
        self.server = make_server(self.app, acp_custom_command=self.custom_cmd)
        self.thread = start_server(self.server)
        self.port = self.server.server_address[1]
        self.token = self.req("GET", "/api/state")[1]["csrf_token"]

    def tearDown(self):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()
        self.app.close()
        self.temp.cleanup()

    def req(self, method, path, data=None, *, csrf=False):
        client = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            headers = {"Content-Type": "application/json"}
            if csrf:
                headers["X-SpiceOwl-Token"] = self.token
            client.request(method, path, json.dumps(data) if data is not None else None, headers)
            resp = client.getresponse()
            return resp.status, json.loads(resp.read())
        finally:
            client.close()

    def test_http_acp_lifecycle_and_security_guards(self):
        self.assertIsInstance(self.app.codex, UnifiedAgentBridge)
        with patch("subprocess.Popen", side_effect=AssertionError("GET /backends must not spawn")):
            code, payload = self.req("GET", "/api/codex/backends")
        self.assertEqual(code, 200)
        self.assertEqual(payload["schema"], "spiceowl.agent-backends.v1")
        custom_entry = next(b for b in payload["backends"] if b["id"] == "acp_custom")
        self.assertTrue(custom_entry["installed"])

        # Security guards still reject executable injection and unknown backend IDs
        self.assertEqual(self.req("POST", "/api/codex/connect", {"executable": "/tmp/x"}, csrf=True)[0], 400)
        self.assertEqual(self.req("POST", "/api/codex/connect", {"backend": "evil_shell"}, csrf=True)[0], 400)

        # Connect ACP via HTTP, create session, check models & auth, send message, disconnect
        code, st = self.req("POST", "/api/codex/connect", {"backend": "acp_custom"}, csrf=True)
        self.assertEqual(code, 202)
        self.assertTrue(st["connected"])
        self.assertEqual(st["protocol"], "acp")

        code, th = self.req("POST", "/api/codex/thread", {}, csrf=True)
        self.assertEqual(code, 202)
        self.assertEqual(th["thread_id"], "sess-fake-1")

        code, models = self.req("GET", "/api/codex/models")
        self.assertEqual(code, 200)
        self.assertEqual(models["backend"], "acp_custom")
        self.assertGreaterEqual(len(models["models"]), 2)

        code, auth = self.req("GET", "/api/codex/auth")
        self.assertEqual(code, 200)
        self.assertEqual(auth["account"]["account_type"], "acp")

        code, turn = self.req(
            "POST",
            "/api/codex/message",
            {"thread_id": "sess-fake-1", "text": "Say hi", "request_key": "http-acp-1"},
            csrf=True,
        )
        self.assertEqual(code, 202)
        self.assertTrue(_wait_until(lambda: self.req("GET", "/api/codex/status")[1]["state"] == "complete"))

        code, disc = self.req("POST", "/api/codex/disconnect", {}, csrf=True)
        self.assertEqual(code, 202)
        self.assertFalse(disc["connected"])


FAKE_CLAUDE_CLI_SCRIPT = r'''#!__PYTHON__
import json, os, sys

def send(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()

mcp_path = None
for i, arg in enumerate(sys.argv):
    if arg == "--mcp-config" and i + 1 < len(sys.argv):
        mcp_path = sys.argv[i + 1]

mcp_names = []
if mcp_path and os.path.isfile(mcp_path):
    cfg = json.loads(open(mcp_path, encoding="utf-8").read())
    mcp_names = sorted((cfg.get("mcpServers") or {}).keys())

pending_perm = {}
for raw in sys.stdin:
    line = raw.strip()
    if not line:
        continue
    msg = json.loads(line)
    mtype = msg.get("type")
    if mtype == "control_request":
        rid = msg.get("request_id")
        sub = (msg.get("request") or {}).get("subtype")
        if sub == "initialize":
            send({
                "type": "control_response",
                "response": {
                    "subtype": "success",
                    "request_id": rid,
                    "response": {
                        "claude_code_version": "2.1.300-mock",
                        "current_permission_mode": "default",
                        "models": [
                            {"value": "sonnet", "displayName": "Sonnet", "description": "Fast", "supportedEffortLevels": ["low", "medium", "high"]},
                            {"value": "opus", "displayName": "Opus", "description": "Deep", "supportedEffortLevels": ["low", "medium", "high"]},
                        ],
                    },
                },
            })
        else:
            send({"type": "control_response", "response": {"subtype": "success", "request_id": rid, "response": {}}})
    elif mtype == "control_response":
        resp = msg.get("response") or {}
        req_id = resp.get("request_id")
        if req_id in pending_perm:
            beh = ((resp.get("response") or {}).get("behavior") or "deny")
            pending_perm.pop(req_id, None)
            send({"type": "stream_event", "event": {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": f"CLAUDE_PERM={beh} MCP={','.join(mcp_names)}"}}})
            send({"type": "result", "is_error": False, "result": f"CLAUDE_PERM={beh} MCP={','.join(mcp_names)}"})
    elif mtype == "user":
        content = ((msg.get("message") or {}).get("content") or "")
        if "ASK_BASH" in content:
            pending_perm["perm-1"] = True
            send({
                "type": "control_request",
                "request_id": "perm-1",
                "request": {
                    "subtype": "can_use_tool",
                    "tool_name": "Bash",
                    "tool_use_id": "tu-bash-1",
                    "input": {"command": "echo hi"},
                },
            })
        else:
            send({"type": "stream_event", "event": {"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "Thinking fast..."}}})
            send({"type": "stream_event", "event": {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": f"CLAUDE_OK MCP={','.join(mcp_names)}"}}})
            send({"type": "result", "is_error": False, "result": f"CLAUDE_OK MCP={','.join(mcp_names)}"})
'''


class BuiltinClaudeAcpWrapperTests(unittest.TestCase):
    def test_builtin_claude_acp_streaming_mcp_config_and_permission_approval(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fake_claude = root / "fake_claude.py"
            fake_claude.write_text(FAKE_CLAUDE_CLI_SCRIPT.replace("__PYTHON__", sys.executable), encoding="utf-8")
            fake_claude.chmod(0o755)
            fake_claude_bin = fake_claude
            if os.name == "nt":
                # Windows CreateProcess cannot execute .py shebangs directly; a .cmd shim
                # mirrors real npm-installed `claude.cmd` and exercises windows_batch_argv.
                fake_claude_cmd = root / "fake_claude.cmd"
                fake_claude_cmd.write_text(
                    f'@echo off\r\n"{sys.executable}" -X utf8 "%~dp0fake_claude.py" %*\r\n',
                    encoding="utf-8",
                )
                fake_claude_bin = fake_claude_cmd
            wrapper_cmd = f"{shlex.quote(sys.executable)} -X utf8 -m spiceowl.acp_bridge.claude_acp"

            with patch.dict("os.environ", {"SPICEOWL_CLAUDE_EXECUTABLE": str(fake_claude_bin)}):
                bridge = AcpBridge(
                    root / "state",
                    mode="standalone",
                    dispatch_tool=lambda name, args, context=None: {"ok": True},
                    tool_policy=lambda name, args: "read",
                    tool_definitions=[{"name": "spiceowl_status", "description": "Status", "inputSchema": {"type": "object"}}],
                    custom_command=wrapper_cmd,
                    workspace_dir=root,
                )
                try:
                    st = bridge.connect({"backend": "acp_custom"})
                    self.assertTrue(st["connected"])
                    self.assertIn("Claude Code", st["agent_info"]["name"])
                    th = bridge.create_thread()
                    sid = th["thread_id"]
                    models = bridge.list_models()
                    self.assertEqual([m["id"] for m in models["models"]], ["sonnet", "opus"])

                    c1 = bridge.events()["latest_cursor"]
                    bridge.send_message(sid, "Hello Claude", "claude-req-1")
                    self.assertTrue(_wait_until(lambda: bridge.status()["state"] == "complete"))
                    evts1 = bridge.events(after=c1)["events"]
                    txt1 = "".join(e["params"].get("delta", "") for e in evts1 if e["method"] == "item/agentMessage/delta")
                    self.assertIn("CLAUDE_OK MCP=spiceowl", txt1)

                    c2 = bridge.events()["latest_cursor"]
                    bridge.send_message(sid, "Trigger ASK_BASH", "claude-req-2")
                    pending = _wait_until(lambda: bridge.status()["pending_approvals"])
                    self.assertEqual(len(pending), 1)
                    self.assertEqual(pending[0]["params"]["tool"], "Bash")
                    bridge.decide(pending[0]["approval_id"], "approve")
                    self.assertTrue(_wait_until(lambda: bridge.status()["state"] == "complete"))
                    evts2 = bridge.events(after=c2)["events"]
                    txt2 = "".join(e["params"].get("delta", "") for e in evts2 if e["method"] == "item/agentMessage/delta")
                    self.assertIn("CLAUDE_PERM=allow", txt2)
                finally:
                    bridge.close()


class ZcodeRuntimeDiscoveryTests(unittest.TestCase):
    """Pure-filesystem discovery of the runtime bundled with the ZCode desktop app."""

    def _install_dir(self, root: Path) -> Path:
        install = root / "ZCode"
        (install / "resources" / "glm").mkdir(parents=True)
        (install / "resources" / "config" / "provider").mkdir(parents=True)
        (install / ("ZCode.exe" if os.name == "nt" else "ZCode")).write_bytes(b"")
        (install / "resources" / "glm" / "zcode.cjs").write_text("// bundle", encoding="utf-8")
        (install / "resources" / "config" / "provider" / "zcode-builtin.json").write_text("{}", encoding="utf-8")
        return install

    def test_describes_bundled_electron_runtime_without_spawning(self):
        from spiceowl.acp_bridge.zcode_runtime import find_zcode_runtime, runtime_from_install_dir

        with tempfile.TemporaryDirectory() as td:
            install = self._install_dir(Path(td))
            electron = install / ("ZCode.exe" if os.name == "nt" else "ZCode")
            with patch("subprocess.Popen", side_effect=AssertionError("discovery must be pure filesystem")):
                runtime = runtime_from_install_dir(install)
                with patch.dict("os.environ", {"SPICEOWL_ZCODE_INSTALL_DIR": str(install), "SPICEOWL_ZCODE_EXECUTABLE": ""}):
                    self.assertEqual(find_zcode_runtime().argv, runtime.argv)
            self.assertEqual(runtime.kind, "electron")
            self.assertEqual(runtime.argv, [str(electron), str(install / "resources" / "glm" / "zcode.cjs")])
            self.assertEqual(runtime.catalog, install / "resources" / "config" / "provider" / "zcode-builtin.json")
            self.assertEqual(runtime.command_preview, f"{electron.name} zcode.cjs app-server")

    def test_child_env_forwards_configuration_but_not_a_parent_session(self):
        from spiceowl.acp_bridge.zcode_runtime import ZcodeRuntime

        catalog = Path(tempfile.gettempdir()) / "zcode-builtin.json"
        electron = ZcodeRuntime(["/mock/ZCode.exe", "/mock/zcode.cjs"], kind="electron", catalog=catalog)
        env = electron.build_env({
            "PATH": "/bin",
            "ZCODE_OFFICIAL_ENDPOINT_TOKEN": "parent-secret",
            "ZCODE_OFFICIAL_ENDPOINT": "parent-pipe",
            "ZCODE_SESSION_ID": "sess_parent",
            "ZCODE_CUA_PERMISSION_BROKER_SOCKET": "parent-socket",
            "ZAI_OAUTH_CLIENT_ID": "parent-client",
            "ZCODE_DATA_BASE_DIR": "/data",
            "ZCODE_BASE_URL": "https://zcode.example",
        })
        for parent_only in ("ZCODE_OFFICIAL_ENDPOINT_TOKEN", "ZCODE_OFFICIAL_ENDPOINT", "ZCODE_SESSION_ID",
                            "ZCODE_CUA_PERMISSION_BROKER_SOCKET", "ZAI_OAUTH_CLIENT_ID"):
            self.assertNotIn(parent_only, env)
        self.assertEqual(env["ZCODE_DATA_BASE_DIR"], "/data")
        self.assertEqual(env["ZCODE_BUILTIN_PROVIDER_CONFIG_FILE"], str(catalog))
        self.assertEqual(env["ZCODE_BASE_URL"], "https://zcode.example")
        self.assertEqual(env["ELECTRON_RUN_AS_NODE"], "1")
        native_env = ZcodeRuntime(["/mock/zcode-agent"], kind="native").build_env({"PATH": "/bin"})
        self.assertEqual(native_env["ZCODE_BASE_URL"], "https://zcode.z.ai")
        self.assertNotIn("ELECTRON_RUN_AS_NODE", native_env)
        self.assertNotIn("ZCODE_BUILTIN_PROVIDER_CONFIG_FILE", native_env)


FAKE_ZCODE_RUNTIME_SCRIPT = r'''#!__PYTHON__
import json, os, sys, threading

write_lock = threading.Lock()
state_lock = threading.Lock()
reply_waiters = {}
sessions = {}
stop_events = {}
counter = [0]
MODES = ("plan", "build", "edit", "yolo", "guarded", "auto")


def send(obj):
    with write_lock:
        sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
        sys.stdout.flush()


def capture(extra):
    path = os.environ.get("FAKE_ZCODE_CAPTURE")
    if path:
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(extra, handle)


def event(sid, payload, event_type):
    with state_lock:
        counter[0] += 1
        seq = counter[0]
    send({"method": "session/event", "params": {"deliveryKind": "desktop-continuous", "eventId": f"ev-{seq}", "payload": payload, "seq": seq, "sessionId": sid, "turnId": f"turn-{sid}", "type": event_type}})


def thought_settings(sid):
    # Levels are listed from lowest to highest, as in the real catalog.
    thought = {
        "available": [{"label": "disabled", "value": "disabled"}, {"label": "low", "value": "low"}, {"label": "max", "value": "max"}],
        "current": sessions[sid]["thought"],
        "enabled": True,
    }
    if os.environ.get("FAKE_ZCODE_DEFAULT_THOUGHT"):
        thought["defaultLevel"] = os.environ["FAKE_ZCODE_DEFAULT_THOUGHT"]
    return thought


def snapshot(sid):
    state = sessions[sid]
    models = [] if os.environ.get("FAKE_ZCODE_NO_MODELS") else [
        {"ref": {"providerId": "vendor", "modelId": "alpha"}, "label": "Alpha"},
        {"ref": {"providerId": "vendor", "modelId": "beta"}, "label": "Beta"},
    ]
    return {
        "messages": [],
        "protocol": {"name": os.environ.get("FAKE_ZCODE_PROTOCOL") or "ZCode Protocol", "version": 1},
        "session": {"sessionId": sid, "mode": state["mode"]},
        "settings": {
            "mode": {"current": state["mode"]},
            "model": {"available": models, "current": state["model"]},
            "permission": {"mode": state["mode"]},
            "thoughtLevel": thought_settings(sid),
        },
    }


def ask(method, params):
    """Server -> client request; like the real runtime this blocks until the client answers."""
    rid = f"server-{method}"
    done = threading.Event()
    box = {}
    with state_lock:
        reply_waiters[rid] = (done, box)
    send({"id": rid, "method": method, "params": params})
    if not done.wait(20):
        raise RuntimeError(f"client never answered {method}")
    return box.get("msg") or {}


def preferences_ok(reply):
    return isinstance((reply.get("result") or {}).get("nativeSearchEnhancementsEnabled"), bool)


def run_turn(sid, content):
    state = sessions[sid]
    if not preferences_ok(ask("session/requestRuntimePreferences", {"sessionId": sid, "scope": "user-execution"})):
        return
    tag = f"MODEL={state['model']['providerId']}/{state['model']['modelId']} THOUGHT={state['thought']} MODE={state['mode']} MCP={','.join(state['mcp'])}"
    event(sid, {"input": content}, "turn.started")
    if "ASK_BASH" in content:
        event(sid, {"kind": "tool_call", "toolCallId": "tc-1", "toolName": "Bash", "input": {"command": "echo hi"}}, "model.streaming")
        reply = ask("interaction/requestPermission", {
            "input": {"command": "echo hi"}, "reason": "Tool has side effects and requires approval", "requestId": "perm-1",
            "riskLevel": "medium", "sessionId": sid, "toolCallId": "tc-1", "toolName": "Bash", "turnId": f"turn-{sid}",
            "options": [
                {"kind": "allow_once", "name": "Allow once", "optionId": "allow_once", "response": {"decision": "allow", "reason": "Approved once"}},
                {"description": "Do not ask again for matching requests in this project", "kind": "allow_always", "name": "Always allow in this project", "optionId": "allow_project", "response": {"decision": "allow", "permissionUpdates": [{"behavior": "allow", "rules": [{"toolName": "Bash", "ruleContent": "echo hi"}], "type": "addRules"}], "reason": "Approved for this project"}},
                {"kind": "deny", "name": "Deny", "optionId": "deny", "response": {"decision": "deny", "reason": "The user doesn't want to proceed with this tool use."}},
            ],
        })
        result = reply.get("result") or {}
        decision = str(result.get("decision") or "deny") + ("+rules" if result.get("permissionUpdates") else "")
        if decision == "allow":
            event(sid, {"toolCallId": "tc-1", "toolName": "Bash", "result": {"success": True, "content": "hi"}, "duration": 1, "kind": "result"}, "tool.updated")
        else:
            event(sid, {"toolCallId": "tc-1", "toolName": "Bash", "error": {"type": "tool_rejected", "message": "rejected"}, "kind": "error"}, "tool.updated")
        text = f"ZCODE_PERM={decision} {tag}"
    elif "SLOW" in content:
        event(sid, {"kind": "text_delta", "delta": "ZCODE_PART ", "done": False}, "model.streaming")
        stop_events[sid].wait(30)
        event(sid, {"toolCallId": "tc-slow", "toolName": "Bash", "error": {"type": "tool_cancelled", "message": "Bash was cancelled", "code": "TOOL_CANCELLED"}, "kind": "error"}, "tool.updated")
        event(sid, {"response": "", "resultType": "cancelled", "toolCallCount": 1}, "turn.completed")
        return
    else:
        event(sid, {"kind": "reasoning_delta", "delta": "Thinking ", "done": False}, "model.streaming")
        event(sid, {"kind": "text_delta", "delta": "ZCODE_OK ", "done": False}, "model.streaming")
        event(sid, {"kind": "text_delta", "delta": tag, "done": True}, "model.streaming")
        text = f"ZCODE_OK {tag}"
    event(sid, {"response": text, "resultType": "success", "toolCallCount": 0}, "turn.completed")


def handle(msg):
    rid = msg.get("id")
    method = msg.get("method")
    params = msg.get("params") or {}
    if "jsonrpc" in msg:
        # The real runtime rejects the JSON-RPC 2.0 envelope field outright.
        send({"error": {"code": -32600, "message": "Invalid ZCode Protocol message"}, "id": "invalid-message"})
        return
    if method is None:
        return
    if method == "session/create":
        workspace = params.get("workspace") or {}
        if not isinstance(workspace.get("workspacePath"), str) or not isinstance(workspace.get("workspaceKey"), str):
            send({"error": {"code": -32602, "message": "Invalid params — workspace.workspacePath: expected string"}, "id": rid})
            return
        sid = "sess_fake_1"
        sessions[sid] = {
            "mode": params.get("mode") or "build",
            "model": params.get("model") or {"providerId": "vendor", "modelId": "alpha"},
            # Like the real runtime, a new session carries no level.
            "thought": None,
            "mcp": [m.get("name") for m in params.get("mcpServers") or []],
        }
        stop_events[sid] = threading.Event()
        send({"method": "session/lifecycle/changed", "params": {"sessionId": sid, "state": "starting", "generation": 1, "revision": 1, "lastError": None}})
        if not preferences_ok(ask("session/requestRuntimePreferences", {"sessionId": sid, "scope": "runtime-materialization"})):
            send({"error": {"code": -32603, "data": {"name": "ZodError", "message": "nativeSearchEnhancementsEnabled: expected boolean"}, "message": "Invalid runtime preferences"}, "id": rid})
            return
        send({"method": "session/lifecycle/changed", "params": {"sessionId": sid, "state": "ready", "generation": 1, "revision": 2, "lastError": None}})
        capture({
            "argv": sys.argv[1:],
            "workspace": workspace,
            "titleGenerationEnabled": params.get("titleGenerationEnabled"),
            "mcp": params.get("mcpServers") or [],
            "env": {key: os.environ.get(key) for key in ("ELECTRON_RUN_AS_NODE", "ZCODE_BASE_URL", "ZCODE_OFFICIAL_ENDPOINT_TOKEN", "ZCODE_SESSION_ID")},
        })
        send({"id": rid, "result": snapshot(sid)})
    elif method == "session/resume":
        sid = params.get("sessionId")
        if sid != "sess_resume_me":
            send({"error": {"code": -32004, "message": f"Session not found: {sid}"}, "id": rid})
            return
        sessions[sid] = {
            "mode": "build",
            "model": {"providerId": "vendor", "modelId": "beta"},
            "thought": "low",
            "mcp": [m.get("name") for m in params.get("mcpServers") or []],
        }
        stop_events[sid] = threading.Event()
        if not preferences_ok(ask("session/requestRuntimePreferences", {"sessionId": sid, "scope": "runtime-materialization"})):
            send({"error": {"code": -32603, "message": "Invalid runtime preferences"}, "id": rid})
            return
        resumed = snapshot(sid)
        resumed["messages"] = [{"role": "user", "text": "earlier"}]
        send({"id": rid, "result": resumed})
    elif method == "session/subscribe":
        if params.get("deliveryKind") not in ("desktop-continuous", "web-remote-replayable"):
            send({"error": {"code": -32602, "message": "Invalid params — deliveryKind"}, "id": rid})
            return
        send({"id": rid, "result": {"eventSeq": 0, "events": [], "sessionId": params.get("sessionId")}})
    elif method == "session/setModel":
        if not isinstance(params.get("model"), dict):
            send({"error": {"code": -32602, "message": "Invalid params — model: expected object"}, "id": rid})
            return
        state = sessions[params["sessionId"]]
        state["model"] = {key: params["model"].get(key) for key in ("providerId", "modelId")}
        # Like the real runtime, the selection carries its level; none means none is set.
        state["thought"] = (params["model"].get("options") or {}).get("reasoningLevel")
        send({"id": rid, "result": snapshot(params["sessionId"])})
    elif method == "session/setMode":
        if params.get("mode") not in MODES:
            send({"error": {"code": -32602, "message": "Invalid params — mode"}, "id": rid})
            return
        sessions[params["sessionId"]]["mode"] = params["mode"]
        send({"id": rid, "result": snapshot(params["sessionId"])})
    elif method == "session/setThoughtLevel":
        if not params.get("thoughtLevel"):
            send({"error": {"code": -32602, "message": "thoughtLevel is required"}, "id": rid})
            return
        sessions[params["sessionId"]]["thought"] = params["thoughtLevel"]
        send({"id": rid, "result": snapshot(params["sessionId"])})
    elif method == "session/send":
        sid = params.get("sessionId")
        if not isinstance(params.get("content"), str):
            send({"error": {"code": -32602, "message": "Invalid params — content: expected string"}, "id": rid})
            return
        threading.Thread(target=run_turn, args=(sid, params["content"]), daemon=True).start()
        send({"id": rid, "result": {"accepted": True, "sessionId": sid, "stateRevision": 2}})
    elif method == "session/stop":
        stop_events[params.get("sessionId")].set()
        send({"id": rid, "result": {}})
    elif method == "session/close":
        send({"id": rid, "result": {"closed": True}})
    else:
        send({"error": {"code": -32601, "message": f"Method not found: {method}"}, "id": rid})


def main():
    if sys.argv[1:] != ["app-server", "--stdio"]:
        sys.stderr.write("usage: zcode app-server --stdio\n")
        return 2
    send({"method": "startup/storageState", "params": {"phase": "ready", "sequence": 1}})
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        msg = json.loads(line)
        if msg.get("method") is None and "id" in msg:
            with state_lock:
                waiter = reply_waiters.pop(msg["id"], None)
            if waiter:
                waiter[1]["msg"] = msg
                waiter[0].set()
            continue
        threading.Thread(target=handle, args=(msg,), daemon=True).start()
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''


def _fake_zcode_bin(root: Path) -> Path:
    """Write the fake ZCode runtime and return a launcher CreateProcess can execute."""
    script = root / "fake_zcode.py"
    script.write_text(FAKE_ZCODE_RUNTIME_SCRIPT.replace("__PYTHON__", sys.executable), encoding="utf-8")
    script.chmod(0o755)
    if os.name != "nt":
        return script
    # Mirrors a community `zcode.cmd` shim and exercises windows_batch_argv.
    shim = root / "fake_zcode.cmd"
    shim.write_text(f'@echo off\r\n"{sys.executable}" -X utf8 "%~dp0fake_zcode.py" %*\r\n', encoding="utf-8")
    return shim


def _collect_turn_text(bridge, cursor):
    events = bridge.events(after=cursor)["events"]
    return "".join(e["params"].get("delta", "") for e in events if e["method"] == "item/agentMessage/delta"), events


class BuiltinZcodeAcpWrapperTests(unittest.TestCase):
    @contextlib.contextmanager
    def _connected(self, root: Path, fake_env: dict, permission_mode: str | None = None):
        """Connect through the builtin wrapper; the bridge closes before the caller's temp dir goes away."""
        fake_bin = _fake_zcode_bin(root)
        wrapper_cmd = f"{shlex.quote(sys.executable)} -X utf8 -m spiceowl.acp_bridge.zcode_acp"
        # Point the ZCode data directory at an empty folder unless a test provides one, so no
        # test ever registers its fake session in a developer's real desktop task index.
        env = {"SPICEOWL_ZCODE_EXECUTABLE": str(fake_bin), "ZCODE_OFFICIAL_ENDPOINT_TOKEN": "parent-secret",
               "ZCODE_DATA_BASE_DIR": str(root / "zcode-data"), **fake_env}
        bridge = AcpBridge(
            root / "state",
            mode="standalone",
            dispatch_tool=lambda name, args, context=None: {"ok": True},
            tool_policy=lambda name, args: "read",
            tool_definitions=[{"name": "spiceowl_status", "description": "Status", "inputSchema": {"type": "object"}}],
            custom_command=wrapper_cmd,
            workspace_dir=root,
        )
        with patch.dict("os.environ", env):
            profile = {"backend": "acp_custom"}
            if permission_mode:
                profile["permission_mode"] = permission_mode
                profile["confirmed_full_access"] = permission_mode == "full_access"
            try:
                yield bridge, bridge.connect(profile)
            finally:
                bridge.close()

    def test_builtin_zcode_acp_streaming_mcp_tools_permission_and_cancel(self):
        from spiceowl.codex_bridge.transport import BridgeError

        with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
            root = Path(td)
            capture = root / "capture.json"
            bridge, status = stack.enter_context(self._connected(root, {"FAKE_ZCODE_CAPTURE": str(capture)}))
            self.assertTrue(status["connected"])
            self.assertIn("ZCode", status["agent_info"]["name"])

            sid = bridge.create_thread()["thread_id"]
            self.assertEqual(sid, "sess_fake_1")
            self.assertEqual([m["id"] for m in bridge.list_models()["models"]], ["vendor/alpha", "vendor/beta"])
            seen = json.loads(capture.read_text(encoding="utf-8"))
            self.assertEqual(seen["argv"], ["app-server", "--stdio"])
            self.assertFalse(seen["titleGenerationEnabled"])
            self.assertEqual(Path(seen["workspace"]["workspacePath"]), root)
            self.assertEqual([m["name"] for m in seen["mcp"]], ["spiceowl"])
            self.assertTrue(all(kv["value"] for kv in seen["mcp"][0]["env"]))
            self.assertEqual(seen["env"]["ZCODE_BASE_URL"], "https://zcode.z.ai")
            self.assertIsNone(seen["env"]["ZCODE_OFFICIAL_ENDPOINT_TOKEN"])
            self.assertIsNone(seen["env"]["ZCODE_SESSION_ID"])

            cursor = bridge.events()["latest_cursor"]
            bridge.send_message(sid, "Hello ZCode", "zcode-req-1")
            self.assertTrue(_wait_until(lambda: bridge.status()["state"] == "complete"))
            text, events = _collect_turn_text(bridge, cursor)
            self.assertIn("ZCODE_OK", text)
            self.assertIn("MCP=spiceowl", text)
            self.assertIn("MODE=build", text)
            self.assertTrue(any(e["method"] == "item/started" and e["params"].get("item", {}).get("name") == "💭 模型思考过程" for e in events))

            cursor = bridge.events()["latest_cursor"]
            bridge.send_message(sid, "Model beta", "zcode-req-2", model="vendor/beta", reasoning_effort="none")
            self.assertTrue(_wait_until(lambda: bridge.status()["state"] == "complete"))
            text, _ = _collect_turn_text(bridge, cursor)
            self.assertIn("MODEL=vendor/beta", text)
            self.assertIn("THOUGHT=disabled", text)

            for request_key, decision, expected in (("zcode-req-3", "approve", "ZCODE_PERM=allow "), ("zcode-req-4", "deny", "ZCODE_PERM=deny ")):
                cursor = bridge.events()["latest_cursor"]
                bridge.send_message(sid, "Trigger ASK_BASH", request_key)
                pending = _wait_until(lambda: bridge.status()["pending_approvals"])
                self.assertEqual(len(pending), 1)
                self.assertEqual(pending[0]["params"]["tool"], "Bash")
                bridge.decide(pending[0]["approval_id"], decision)
                self.assertTrue(_wait_until(lambda: bridge.status()["state"] == "complete"))
                text, _ = _collect_turn_text(bridge, cursor)
                self.assertIn(expected, text)

            cursor = bridge.events()["latest_cursor"]
            bridge.send_message(sid, "SLOW turn", "zcode-req-5")
            self.assertTrue(_wait_until(lambda: bridge.status()["state"] == "running"))
            self.assertTrue(bridge.interrupt()["interrupted"])
            self.assertEqual(bridge.status()["state"], "interrupted")

            self.assertTrue(bridge.select_thread("sess_resume_me")["resumed"])
            cursor = bridge.events()["latest_cursor"]
            bridge.send_message("sess_resume_me", "After resume", "zcode-req-6")
            self.assertTrue(_wait_until(lambda: bridge.status()["state"] == "complete"))
            text, _ = _collect_turn_text(bridge, cursor)
            self.assertIn("MODEL=vendor/beta", text)
            self.assertIn("MCP=spiceowl", text)

            # A session the runtime never persisted is reported as unavailable, not resumed.
            with self.assertRaises(BridgeError):
                bridge.select_thread("sess_missing")

    def test_builtin_zcode_acp_full_access_maps_to_yolo(self):
        with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
            root = Path(td)
            bridge, _ = stack.enter_context(self._connected(root, {}, permission_mode="full_access"))
            sid = bridge.create_thread()["thread_id"]
            cursor = bridge.events()["latest_cursor"]
            bridge.send_message(sid, "Hello ZCode", "zcode-req-yolo")
            self.assertTrue(_wait_until(lambda: bridge.status()["state"] == "complete"))
            text, _ = _collect_turn_text(bridge, cursor)
            self.assertIn("MODE=yolo", text)

    def test_builtin_zcode_acp_starts_at_the_highest_thought_level(self):
        with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
            root = Path(td)
            bridge, _ = stack.enter_context(self._connected(root, {}))
            sid = bridge.create_thread()["thread_id"]

            # A new session carries no level, which the runtime runs at the lowest one (`disabled` on DeepSeek).
            cursor = bridge.events()["latest_cursor"]
            bridge.send_message(sid, "Hello ZCode", "zcode-req-thought-1")
            self.assertTrue(_wait_until(lambda: bridge.status()["state"] == "complete"))
            text, _ = _collect_turn_text(bridge, cursor)
            self.assertIn("THOUGHT=max", text)

            # Choosing a model without an effort keeps that level instead of dropping to the lowest one.
            cursor = bridge.events()["latest_cursor"]
            bridge.send_message(sid, "Model beta", "zcode-req-thought-2", model="vendor/beta")
            self.assertTrue(_wait_until(lambda: bridge.status()["state"] == "complete"))
            text, _ = _collect_turn_text(bridge, cursor)
            self.assertIn("MODEL=vendor/beta", text)
            self.assertIn("THOUGHT=max", text)

            # An effort the user picks still wins and survives a later model change.
            cursor = bridge.events()["latest_cursor"]
            bridge.send_message(sid, "Think a little", "zcode-req-thought-3", model="vendor/alpha", reasoning_effort="low")
            self.assertTrue(_wait_until(lambda: bridge.status()["state"] == "complete"))
            text, _ = _collect_turn_text(bridge, cursor)
            self.assertIn("MODEL=vendor/alpha", text)
            self.assertIn("THOUGHT=low", text)
        # A default the runtime names comes before "the highest".
        with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
            root = Path(td)
            bridge, _ = stack.enter_context(self._connected(root, {"FAKE_ZCODE_DEFAULT_THOUGHT": "low"}))
            sid = bridge.create_thread()["thread_id"]
            cursor = bridge.events()["latest_cursor"]
            bridge.send_message(sid, "Hello ZCode", "zcode-req-thought-4")
            self.assertTrue(_wait_until(lambda: bridge.status()["state"] == "complete"))
            text, _ = _collect_turn_text(bridge, cursor)
            self.assertIn("THOUGHT=low", text)

    def test_builtin_zcode_acp_registers_the_session_in_the_desktop_task_index(self):
        from tests.test_zcode_desktop_index import desktop_listed_task_ids, task_row, write_fake_desktop_index

        with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
            root = Path(td)
            index = write_fake_desktop_index(root / "zcode-data" / ".zcode" / "v2" / "tasks-index.sqlite", {str(root): "proj_root"})
            bridge, _ = stack.enter_context(self._connected(root, {}, permission_mode="full_access"))
            sid = bridge.create_thread()["thread_id"]
            bridge.send_message(sid, "[SpiceOwl System Guidance]ignored[/SpiceOwl System Guidance]\nHello ZCode", "zcode-req-index")
            self.assertTrue(_wait_until(lambda: bridge.status()["state"] == "complete"))

            # The desktop sidebar would list the session, titled the way SpiceOwl names its threads.
            self.assertEqual(desktop_listed_task_ids(index, str(root)), [sid])
            row = task_row(index, sid)
            self.assertEqual((row["title"], row["provider"], row["project_id"]), ("Hello ZCode", "glm", "proj_root"))
            self.assertEqual((row["mode"], row["task_status"], row["cli_last_outcome"]), ("yolo", "completed", "completed"))
            self.assertEqual(row["workspace_path"], str(root))

    def test_builtin_zcode_acp_reports_missing_models_and_protocol_mismatch(self):
        from spiceowl.codex_bridge.transport import BridgeError

        with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
            root = Path(td)
            bridge, _ = stack.enter_context(self._connected(root, {"FAKE_ZCODE_NO_MODELS": "1"}))
            with self.assertRaises(BridgeError) as ctx:
                bridge.create_thread()
            self.assertIn("没有报告任何可用模型", str(ctx.exception))
            self.assertIn("ZCODE_DATA_BASE_DIR", str(ctx.exception))
        with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
            root = Path(td)
            bridge, _ = stack.enter_context(self._connected(root, {"FAKE_ZCODE_PROTOCOL": "Another Protocol"}))
            with self.assertRaises(BridgeError) as ctx:
                bridge.create_thread()
            self.assertIn("zcode_protocol_mismatch", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
