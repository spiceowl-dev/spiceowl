"""Tests for durable per-thread transcript archiving and paginated /api/codex/history endpoints."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from spiceowl.acp_bridge.router import UnifiedAgentBridge
from spiceowl.codex_bridge.transcript import TranscriptArchive
from spiceowl.web.server import make_server
from spiceowl.service import Controller


def _http_json(url: str, *, headers: dict | None = None):
    req = Request(url, headers=headers or {})
    try:
        with urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        try:
            payload = json.loads(body)
        except ValueError:
            payload = {"raw": body}
        return exc.code, payload


class TranscriptArchiveTests(unittest.TestCase):
    def test_persists_full_session_beyond_ring_buffer_and_paginates(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = TranscriptArchive(Path(tmp), persist=True)
            tid = "thread-ota-long-001"
            archive.record_event({
                "id": 1,
                "method": "bridge/user_message",
                "thread_id": tid,
                "request_key": "req-1",
                "timestamp": "2026-12-04T00:00:01+00:00",
                "params": {"text": "[AInalog 工作台上下文]\n当前电路: ota5t\n[/AInalog 工作台上下文]\n请帮我设计五管 OTA，GBW>=100MHz"},
            })
            # Simulate 140 tool calls + assistant replies + noisy ui/workspace_patch events
            ev_id = 2
            for step in range(1, 141):
                archive.record_event({
                    "id": ev_id,
                    "method": "ui/workspace_patch",
                    "thread_id": tid,
                    "timestamp": f"2026-12-04T00:01:{step % 60:02d}+00:00",
                    "params": {"revision": step, "kind": "direct_run_updated"},
                })
                ev_id += 1
                call_id = f"call-{step:03d}"
                archive.record_event({
                    "id": ev_id,
                    "method": "item/started",
                    "thread_id": tid,
                    "turn_id": "turn-1",
                    "timestamp": "2026-12-04T00:02:00+00:00",
                    "params": {
                        "threadId": tid,
                        "turnId": "turn-1",
                        "item": {"id": call_id, "type": "dynamicToolCall", "tool": "chipdock_workbench", "arguments": {"operation": "load_rnl"}},
                    },
                })
                ev_id += 1
                archive.record_event({
                    "id": ev_id,
                    "method": "tool/result",
                    "thread_id": tid,
                    "turn_id": "turn-1",
                    "timestamp": "2026-12-04T00:02:01+00:00",
                    "params": {"call_id": call_id, "tool": "chipdock_workbench", "success": True, "result": {"operation": "load_rnl", "step": step, "token": "secret-should-redact"}},
                })
                ev_id += 1
                archive.record_event({
                    "id": ev_id,
                    "method": "item/completed",
                    "thread_id": tid,
                    "turn_id": "turn-1",
                    "timestamp": "2026-12-04T00:02:02+00:00",
                    "params": {
                        "threadId": tid,
                        "turnId": "turn-1",
                        "item": {"id": call_id, "type": "dynamicToolCall", "name": "dynamicToolCall", "status": "completed"},
                    },
                })
                ev_id += 1
            archive.record_event({
                "id": ev_id,
                "method": "item/agentMessage/delta",
                "thread_id": tid,
                "turn_id": "turn-1",
                "timestamp": "2026-12-04T00:03:00+00:00",
                "params": {"threadId": tid, "turnId": "turn-1", "itemId": "msg-final", "delta": "OTA 设计完成，"},
            })
            archive.record_event({
                "id": ev_id + 1,
                "method": "item/completed",
                "thread_id": tid,
                "turn_id": "turn-1",
                "timestamp": "2026-12-04T00:03:05+00:00",
                "params": {"threadId": tid, "turnId": "turn-1", "item": {"id": "msg-final", "type": "agentMessage", "text": "OTA 设计完成，GBW=120MHz。"}},
            })
            archive.record_event({
                "id": ev_id + 2,
                "method": "turn/completed",
                "thread_id": tid,
                "turn_id": "turn-1",
                "timestamp": "2026-12-04T00:03:05+00:00",
                "params": {"threadId": tid, "turn": {"id": "turn-1", "status": "completed", "durationMs": 5000}},
            })

            # Reload from a brand-new TranscriptArchive instance (simulating Connector restart!)
            reloaded = TranscriptArchive(Path(tmp), persist=True)
            # 1 user + 140 tool calls + 1 assistant = 142 clean items (zero ui/workspace_patch pollution)
            latest = reloaded.read_page(tid, limit=50)
            self.assertEqual(latest["total"], 142)
            self.assertEqual(latest["message_count"], 2)
            self.assertEqual(len(latest["items"]), 50)
            self.assertTrue(latest["has_more"])
            self.assertEqual(latest["start_index"], 92)
            self.assertEqual(latest["next_before"], 92)
            self.assertIn("请帮我设计五管 OTA", latest["title"])
            self.assertNotIn("[AInalog", latest["title"])
            # Check secret redaction & tool name preservation
            tool_item = latest["items"][0]
            self.assertEqual(tool_item["name"], "chipdock_workbench · load_rnl")
            self.assertIn("[redacted]", tool_item["text"])
            self.assertNotIn("secret-should-redact", tool_item["text"])

            # Metadata-only probe using before_id (limit=0)
            oldest_loaded_id = latest["items"][0]["id"]
            probe = reloaded.read_page(tid, before_id=oldest_loaded_id, limit=0)
            self.assertTrue(probe["anchor_found"])
            self.assertTrue(probe["has_more"])
            self.assertEqual(probe["next_before"], 92)
            self.assertEqual(probe["items"], [])

            # Fetch older page anchored by before_id
            page2 = reloaded.read_page(tid, before_id=oldest_loaded_id, limit=50)
            self.assertEqual(len(page2["items"]), 50)
            self.assertEqual(page2["start_index"], 42)
            self.assertTrue(page2["has_more"])

            # Fetch final oldest page reaching user's opening prompt
            page3 = reloaded.read_page(tid, before_id=page2["items"][0]["id"], limit=50)
            self.assertEqual(len(page3["items"]), 42)
            self.assertEqual(page3["start_index"], 0)
            self.assertFalse(page3["has_more"])
            self.assertEqual(page3["items"][0]["role"], "user")
            self.assertEqual(page3["items"][0]["id"], "user:req-1")

            # Thread listing returns our persisted thread
            listed = reloaded.list_threads(limit=20)
            self.assertEqual(len(listed), 1)
            self.assertEqual(listed[0]["id"], tid)
            self.assertEqual(listed[0]["total"], 142)

    def test_reconstructs_legacy_thread_from_fallback_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = TranscriptArchive(Path(tmp), persist=True)
            legacy_events = [
                {"id": 10, "method": "bridge/user_message", "thread_id": "legacy-th", "request_key": "rk1", "timestamp": "2026-12-03T10:00:00+00:00", "params": {"text": "检查偏置电流"}},
                {"id": 11, "method": "item/completed", "thread_id": "legacy-th", "turn_id": "t1", "timestamp": "2026-12-03T10:00:05+00:00", "params": {"threadId": "legacy-th", "turnId": "t1", "item": {"id": "a1", "type": "agentMessage", "text": "当前尾电流为 30 uA。"}}},
            ]
            page = archive.read_page("legacy-th", limit=20, fallback_events=legacy_events)
            self.assertEqual(page["total"], 2)
            self.assertEqual(page["items"][0]["role"], "user")
            self.assertEqual(page["items"][1]["text"], "当前尾电流为 30 uA。")
            # Unknown before_id does not fabricate older items
            miss = archive.read_page("legacy-th", before_id="nonexistent-id", limit=20, fallback_events=legacy_events)
            self.assertFalse(miss["anchor_found"])
            self.assertFalse(miss["has_more"])
            self.assertEqual(miss["items"], [])


class CodexHistoryHttpTests(unittest.TestCase):
    def test_http_history_and_threads_endpoints(self):
        with tempfile.TemporaryDirectory() as tmp:
            controller = Controller(Path(tmp))
            token = "test-history-token-123"
            server = make_server(controller, port=0, auth_token=token)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                base = f"http://127.0.0.1:{server.server_address[1]}"
                tid = "http-th-01"
                bridge = controller.codex
                assert isinstance(bridge, UnifiedAgentBridge)
                # Populate 12 items via transcript archive directly on the server's bridge
                for i in range(12):
                    bridge._codex.transcripts.record_event({
                        "id": i + 1,
                        "method": "bridge/user_message" if i % 2 == 0 else "item/completed",
                        "thread_id": tid,
                        "turn_id": f"turn-{i}",
                        "request_key": f"rk-{i}",
                        "timestamp": "2026-12-04T00:10:00+00:00",
                        "params": (
                            {"text": f"用户提问 #{i}"}
                            if i % 2 == 0
                            else {"threadId": tid, "turnId": f"turn-{i}", "item": {"id": f"asst-{i}", "type": "agentMessage", "text": f"助手回复 #{i}"}}
                        ),
                    })

                st_h, health = _http_json(f"{base}/health")
                self.assertEqual(st_h, 200)
                self.assertTrue(health["capabilities"].get("codex_history"))

                st_t, tdata = _http_json(f"{base}/api/codex/threads?limit=10")
                self.assertEqual(st_t, 200)
                self.assertEqual(tdata["schema"], "spiceowl.codex-threads.v1")
                self.assertEqual(len(tdata["threads"]), 1)
                self.assertEqual(tdata["threads"][0]["total"], 12)

                st_1, p1 = _http_json(f"{base}/api/codex/history?thread_id={tid}&limit=5")
                self.assertEqual(st_1, 200)
                self.assertEqual(p1["total"], 12)
                self.assertEqual(len(p1["items"]), 5)
                self.assertTrue(p1["has_more"])
                self.assertEqual(p1["next_before"], 7)

                st_2, p2 = _http_json(f"{base}/api/codex/history?thread_id={tid}&before_id={p1['items'][0]['id']}&limit=5")
                self.assertEqual(st_2, 200)
                self.assertEqual(len(p2["items"]), 5)
                self.assertTrue(p2["has_more"])
                self.assertEqual(p2["next_before"], 2)

                st_3, p3 = _http_json(f"{base}/api/codex/history?thread_id={tid}&before=2&limit=5")
                self.assertEqual(st_3, 200)
                self.assertEqual(len(p3["items"]), 2)
                self.assertFalse(p3["has_more"])

                # Cross-origin requires paired token
                st_unauth, _ = _http_json(
                    f"{base}/api/codex/history?thread_id={tid}&limit=5",
                    headers={"Origin": "https://ainalog-dev.github.io"},
                )
                self.assertEqual(st_unauth, 403)
                st_auth, p_auth = _http_json(
                    f"{base}/api/codex/history?thread_id={tid}&limit=5",
                    headers={"Origin": "https://ainalog-dev.github.io", "X-SpiceOwl-Token": token},
                )
                self.assertEqual(st_auth, 200)
                self.assertEqual(len(p_auth["items"]), 5)

                # Invalid params rejected cleanly
                st_bad, _ = _http_json(f"{base}/api/codex/history?limit=5")
                self.assertEqual(st_bad, 400)
            finally:
                server.shutdown()
                server.server_close()
                controller.close()


if __name__ == "__main__":
    unittest.main()
