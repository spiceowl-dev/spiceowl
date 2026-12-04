"""Unit and HTTP integration tests for the universal ACP Agent Bridge & stdio MCP proxy."""

from __future__ import annotations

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
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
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


if __name__ == "__main__":
    unittest.main()
