"""Unit and HTTP integration tests for SpiceOwl's persistent local MCP gateway, config installer, and `spiceowl_open_ui`."""

from __future__ import annotations

import http.client
import json
from pathlib import Path
import tempfile
import unittest
from tests.support import start_server
from unittest import mock

from spiceowl.acp_bridge.mcp_connector import (
    _open_system_browser,
    build_mcp_setup_payload,
    ensure_mcp_token,
    install_mcp_config,
    open_spiceowl_ui,
    uninstall_mcp_config,
)
from spiceowl.domain.common import DomainError
from spiceowl.service import Controller
from spiceowl.web.server import make_server


class McpConfigInstallerTests(unittest.TestCase):
    def test_ensure_mcp_token_persists_and_rejects_symlinks(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            tok1, p1 = ensure_mcp_token(root)
            tok2, p2 = ensure_mcp_token(root)
            self.assertEqual(tok1, tok2)
            self.assertEqual(p1, p2)
            self.assertTrue(tok1.startswith("spwmcp_"))
            p1.unlink()
            decoy = root / "decoy.txt"
            decoy.write_text("x", encoding="utf-8")
            p1.symlink_to(decoy)
            with self.assertRaises(DomainError):
                ensure_mcp_token(root)

    def test_install_update_and_uninstall_preserve_existing_json_and_toml(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            mcp_url = "http://127.0.0.1:8765/mcp"
            tok = "spwmcp_test_token_1234567890abcdef"

            # Pre-populate Cursor JSON & Codex TOML with existing user settings
            cursor_cfg = home / ".cursor" / "mcp.json"
            cursor_cfg.parent.mkdir(parents=True, exist_ok=True)
            cursor_cfg.write_text(json.dumps({"mcpServers": {"keep_me": {"command": "echo"}}}), encoding="utf-8")

            codex_cfg = home / ".codex" / "config.toml"
            codex_cfg.parent.mkdir(parents=True, exist_ok=True)
            codex_cfg.write_text('model = "o3"\n\n[mcp_servers.other]\nurl = "http://127.0.0.1:9999"\n', encoding="utf-8")

            for bid in ("cursor", "claude", "gemini", "codex", "opencode", "kimi", "deepseek"):
                res = install_mcp_config(bid, mcp_url=mcp_url, token=tok, home_dir=home)
                self.assertTrue(res["ok"])
                self.assertTrue(res["installed"])

            # Verify backups + preservation
            self.assertTrue((home / ".cursor" / "mcp.json.spiceowl.bak").is_file())
            cur_data = json.loads(cursor_cfg.read_text(encoding="utf-8"))
            self.assertIn("keep_me", cur_data["mcpServers"])
            self.assertEqual(cur_data["mcpServers"]["spiceowl"]["url"], mcp_url)

            oc_data = json.loads((home / ".config" / "opencode" / "opencode.json").read_text(encoding="utf-8"))
            self.assertEqual(oc_data["mcp"]["spiceowl"]["type"], "remote")
            self.assertEqual(oc_data["mcp"]["spiceowl"]["url"], mcp_url)

            gem_data = json.loads((home / ".gemini" / "settings.json").read_text(encoding="utf-8"))
            self.assertEqual(gem_data["mcpServers"]["spiceowl"]["httpUrl"], mcp_url)

            codex_text = codex_cfg.read_text(encoding="utf-8")
            self.assertIn('model = "o3"', codex_text)
            self.assertIn("[mcp_servers.other]", codex_text)
            self.assertIn("[mcp_servers.spiceowl]", codex_text)

            dsh_cfg = home / ".dsh" / "profiles" / "desktop" / "cordis.patch.yml"
            dsh_text = dsh_cfg.read_text(encoding="utf-8")
            self.assertIn("- id: mcp-manager", dsh_text)
            self.assertIn("transport: streamable-http", dsh_text)
            self.assertIn(mcp_url, dsh_text)

            payload = build_mcp_setup_payload(
                mcp_url=mcp_url,
                ui_url="http://127.0.0.1:8765",
                token=tok,
                tool_count=12,
                permission_mode="safe",
                home_dir=home,
            )
            for bid in ("cursor", "claude", "gemini", "codex", "opencode", "kimi", "deepseek"):
                self.assertTrue(payload["clients"][bid]["configured"], bid)
                self.assertTrue(payload["clients"][bid]["can_install"], bid)
            self.assertTrue(payload["clients"]["deepseek"]["supports_inline_browser_preview"])

            # Uninstall preserves existing user configs
            for bid in ("cursor", "codex", "opencode", "deepseek"):
                rm = uninstall_mcp_config(bid, home_dir=home)
                self.assertTrue(rm["removed"])
            cur_after = json.loads(cursor_cfg.read_text(encoding="utf-8"))
            self.assertIn("keep_me", cur_after["mcpServers"])
            self.assertNotIn("spiceowl", cur_after["mcpServers"])
            codex_after = codex_cfg.read_text(encoding="utf-8")
            self.assertIn("[mcp_servers.other]", codex_after)
            self.assertNotIn("[mcp_servers.spiceowl]", codex_after)
            self.assertNotIn("spiceowl:", dsh_cfg.read_text(encoding="utf-8"))

            with self.assertRaises(DomainError):
                install_mcp_config("unknown_agent", mcp_url=mcp_url, token=tok, home_dir=home)

    def test_deepseek_yaml_preserves_profile_and_sibling_mcp_servers(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            dsh_cfg = home / ".dsh" / "profiles" / "desktop" / "cordis.patch.yml"
            dsh_cfg.parent.mkdir(parents=True, exist_ok=True)
            dsh_cfg.write_text(
                "# user patch\n"
                "- id: ui-chat\n"
                '  name: "@deepseek-ai/dsh-client-ui-chat"\n'
                "  config:\n"
                "    transcriptView: standard\n"
                "- id: mcp-manager\n"
                '  name: "@deepseek-ai/dsh-mcp-manager"\n'
                "  config:\n"
                "    servers:\n"
                "      github:\n"
                "        transport: stdio\n"
                "        command: npx\n",
                encoding="utf-8",
            )
            install_mcp_config("deepseek", mcp_url="http://127.0.0.1:8765/mcp", token="tok1", home_dir=home)
            self.assertTrue((dsh_cfg.parent / "cordis.patch.yml.spiceowl.bak").is_file())
            first = dsh_cfg.read_text(encoding="utf-8")
            self.assertEqual(first.count("id: mcp-manager"), 1)
            self.assertIn("github:", first)
            self.assertIn("Bearer tok1", first)
            self.assertIn("transcriptView: standard", first)

            # Re-install updates token idempotently without duplicating spiceowl
            install_mcp_config("deepseek", mcp_url="http://127.0.0.1:8765/mcp", token="tok2", home_dir=home)
            second = dsh_cfg.read_text(encoding="utf-8")
            self.assertEqual(second.count("spiceowl:"), 1)
            self.assertNotIn("Bearer tok1", second)
            self.assertIn("Bearer tok2", second)
            self.assertIn("github:", second)

            # Uninstall removes ONLY spiceowl and keeps github + ui-chat intact
            rm = uninstall_mcp_config("deepseek", home_dir=home)
            self.assertTrue(rm["removed"])
            after = dsh_cfg.read_text(encoding="utf-8")
            self.assertNotIn("spiceowl:", after)
            self.assertIn("github:", after)
            self.assertIn("id: mcp-manager", after)
            self.assertIn("transcriptView: standard", after)

    def test_open_spiceowl_ui_helper(self):
        opened_urls = []
        patches = []
        res = open_spiceowl_ui(
            "http://127.0.0.1:8765",
            view="overview",
            run_id="run-demo-1",
            open_browser=True,
            ui_patch_sink=lambda k, p: patches.append((k, p)),
            browser_opener=lambda u: (opened_urls.append(u), True)[1],
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["url"], "http://127.0.0.1:8765/#overview")
        self.assertIn("http://127.0.0.1:8765/#overview", res["markdown_link"])
        self.assertTrue(res["browser_opened"])
        self.assertEqual(opened_urls, ["http://127.0.0.1:8765/#overview"])
        self.assertEqual(patches, [("ui_configure", {"page": "overview", "selected_run_id": "run-demo-1"})])

    def test_open_system_browser_bypasses_hijacked_env_on_macos(self):
        with self.assertRaises(DomainError):
            _open_system_browser("file:///etc/passwd")

        fake_proc = mock.Mock()
        fake_proc.wait.return_value = 0
        with (
            mock.patch("spiceowl.acp_bridge.mcp_connector.sys.platform", "darwin"),
            mock.patch("spiceowl.acp_bridge.mcp_connector.shutil.which", return_value="/usr/bin/open"),
            mock.patch("spiceowl.acp_bridge.mcp_connector.subprocess.Popen", return_value=fake_proc) as popen_mock,
            mock.patch.dict("os.environ", {"BROWSER": "/fake/hijacked/script %s"}),
        ):
            self.assertTrue(_open_system_browser("http://127.0.0.1:8765/#direct"))
            popen_mock.assert_called_once()
            cmd = popen_mock.call_args.args[0]
            self.assertEqual(cmd[-1], "http://127.0.0.1:8765/#direct")
            self.assertTrue(cmd[0].endswith("open"))

    def test_open_system_browser_uses_startfile_on_windows(self):
        opened: list[str] = []
        with (
            mock.patch("spiceowl.acp_bridge.mcp_connector.sys.platform", "win32"),
            mock.patch("spiceowl.acp_bridge.mcp_connector.IS_WINDOWS", True),
            mock.patch("spiceowl.acp_bridge.mcp_connector.os.startfile", side_effect=opened.append, create=True),
        ):
            self.assertTrue(_open_system_browser("http://127.0.0.1:8765/#direct"))
        self.assertEqual(opened, ["http://127.0.0.1:8765/#direct"])


class McpHttpServerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.app = Controller(self.temp.name, agent_mode="standalone")
        self.server = make_server(self.app)
        self.thread = start_server(self.server)
        self.port = self.server.server_address[1]
        self.csrf = self.req("GET", "/api/state")[1]["csrf_token"]

    def tearDown(self):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()
        self.app.close()
        self.temp.cleanup()

    def req(self, method, path, data=None, *, csrf=False, headers=None):
        client = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            hdrs = {"Content-Type": "application/json"} | (headers or {})
            if csrf:
                hdrs["X-SpiceOwl-Token"] = self.csrf
            body = json.dumps(data) if data is not None else None
            client.request(method, path, body, hdrs)
            resp = client.getresponse()
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else None)
        finally:
            client.close()

    def test_symbol_reads_over_mcp_and_library(self):
        from tests.test_oa_symbols import ARGS, symbol
        with mock.patch.object(self.app.hosts, "list", return_value=[{"host_id": "eda"}]), \
                mock.patch("spiceowl.onboarding.ssh_import._run_remote") as remote:
            remote.return_value = dict(tool="dbAccess", symbols=[symbol()])
            code, reply = self.req("POST", "/mcp", {
                "jsonrpc": "2.0", "id": 7, "method": "tools/call",
                "params": {"name": "chipdock_workbench",
                           "arguments": {"operation": "inspect_symbol", "arguments": dict(ARGS, cell="Buffer")}},
            }, headers={"Authorization": "Bearer " + self.server.get_mcp_token()})
            self.assertEqual(code, 200)
            self.assertFalse(reply["result"]["isError"], reply)
            self.assertEqual(json.loads(reply["result"]["content"][0]["text"])["terminal_order"], ["A", "Z"])
            remote.return_value = dict(tool="dbAccess", found=True, cells=["Buffer"])
            code, result = self.req("POST", "/api/library/read",
                                    dict(operation="find_symbol", args=dict(ARGS, query="buf")), csrf=True)
            self.assertEqual(code, 200, result)
            self.assertEqual(result["cells"], ["Buffer"])

    def test_managed_design_over_http_mcp(self):
        from spiceowl.local_library import LocalLibraryWorkflow
        from tests.support import seed_library_repo

        root = Path(self.temp.name) / "fixture"
        head = seed_library_repo(root)
        workflow = LocalLibraryWorkflow(root, root.parent / "state")
        self.app.local_library = workflow
        base = {"library_id": "analog", "base_commit": head}
        workflow.execute("create_library", base, "mcp-test-library")
        child = "subckt Amp p n\nR0 (p n) resistor r=1k\nends Amp\n" + "// synthetic geometry\n" * 14000
        workflow.execute("create_cell", dict(base, cell_id="Amp", content=child), "mcp-test-child")
        workflow.execute("create_cell", dict(base, cell_id="tb", kind="testbench",
                         content='include "../../Amp/schematic/Amp.scs"\nI0 (a b) Amp\nI1 (c d) Amp\n'),
                         "mcp-test-parent")
        args = dict(library_id="analog", cell_id="tb", view_id="schematic")
        design = workflow.read("read_design", args)
        chunks = []
        for _ in range(30):
            code, reply = self.req("POST", "/mcp", {
                "jsonrpc": "2.0", "id": 7, "method": "tools/call",
                "params": {"name": "chipdock_workbench",
                           "arguments": {"operation": "read_design", "arguments": args}},
            }, headers={"Authorization": "Bearer " + self.server.get_mcp_token()})
            self.assertEqual(code, 200)
            payload = json.loads(reply["result"]["content"][0]["text"])
            self.assertFalse(reply["result"]["isError"], str(payload)[:200])
            self.assertEqual(payload["view"], "json_fragment")
            chunks.append(payload["text"])
            if payload["next_page"] is None:
                break
            args["page"] = dict(payload["next_page"], limit=16384)
        else:
            self.fail("Managed design did not finish paging")
        self.assertGreater(len(chunks), 1)
        payload = json.loads("".join(chunks))
        self.assertEqual(payload["design_sha256"], design["design_sha256"])
        self.assertEqual(payload["sources"], design["sources"])
        self.assertEqual(len(payload["sources"]), 2)
        self.assertEqual(payload["owners"], json.loads(json.dumps(design["owners"])))

    def test_streamable_http_mcp_endpoint_and_setup_api(self):
        # 1. /api/mcp/status works and exposes token + 7 clients
        code, setup = self.req("GET", "/api/mcp/status")
        self.assertEqual(code, 200)
        self.assertTrue(setup["enabled"])
        self.assertEqual(setup["mcp_url"], f"http://127.0.0.1:{self.port}/mcp")
        self.assertFalse(setup["writes_allowed"])
        self.assertIn("cursor", setup["clients"])
        self.assertIn("gemini", setup["clients"])
        mcp_tok = self.server.get_mcp_token()

        # 2. Security guards on /mcp and /api/mcp/install
        self.assertEqual(self.req("POST", "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "ping"})[0], 401)
        self.assertEqual(
            self.req("POST", "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "ping"}, headers={"Origin": "https://evil.invalid", "Authorization": f"Bearer {mcp_tok}"})[0],
            403,
        )
        self.assertEqual(self.req("POST", "/api/mcp/install", {"backend": "cursor"})[0], 403)
        self.assertEqual(self.req("POST", "/api/mcp/install", {"backend": "cursor", "extra": 1}, csrf=True)[0], 400)

        auth_h = {"Authorization": f"Bearer {mcp_tok}"}
        self.assertEqual(self.req("GET", "/mcp", headers=auth_h)[0], 405)
        self.assertEqual(self.req("DELETE", "/mcp", headers=auth_h)[0], 204)

        # 3. Full MCP JSON-RPC 2.0 roundtrip on /mcp
        c_init, r_init = self.req("POST", "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}}, headers=auth_h)
        self.assertEqual(c_init, 200)
        self.assertEqual(r_init["result"]["serverInfo"]["name"], "spiceowl")

        c_notif, _ = self.req("POST", "/mcp", {"jsonrpc": "2.0", "method": "notifications/initialized"}, headers=auth_h)
        self.assertEqual(c_notif, 202)

        c_list, r_list = self.req("POST", "/mcp", {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}, headers=auth_h)
        self.assertEqual(c_list, 200)
        tool_names = {t["name"] for t in r_list["result"]["tools"]}
        self.assertIn("spiceowl_status", tool_names)
        self.assertIn("spiceowl_open_ui", tool_names)
        self.assertIn("spiceowl_library_browse", tool_names)

        # Read-only status tool works immediately
        c_st, r_st = self.req("POST", "/mcp", {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "spiceowl_status", "arguments": {}}}, headers=auth_h)
        self.assertEqual(c_st, 200)
        self.assertFalse(r_st["result"]["isError"])
        self.assertIn("read_only_sdk", r_st["result"]["content"][0]["text"])

        # spiceowl_open_ui returns exact local URL + records UI patch
        c_ui, r_ui = self.req("POST", "/mcp", {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "spiceowl_open_ui", "arguments": {"view": "overview", "open_browser": False}}}, headers=auth_h)
        self.assertEqual(c_ui, 200)
        self.assertFalse(r_ui["result"]["isError"])
        ui_data = json.loads(r_ui["result"]["content"][0]["text"])
        self.assertEqual(ui_data["url"], f"http://127.0.0.1:{self.port}/#overview")
        self.assertIn("Preview", ui_data["host_preview_instruction"])
        _, patches = self.req("GET", "/api/codex/ui-patches?after=0")
        self.assertTrue(any(p["kind"] == "ui_configure" and p["payload"].get("page") == "overview" for p in patches["patches"]))

        # Approval-gated write tool blocked in safe mode with helpful message
        c_wr, r_wr = self.req("POST", "/mcp", {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "spiceowl_probe_host", "arguments": {"host_id": "demo-host"}}}, headers=auth_h)
        self.assertEqual(c_wr, 200)
        self.assertTrue(r_wr["result"]["isError"])
        self.assertIn("mcp_write_requires_elevated_mode", r_wr["result"]["content"][0]["text"])

        # Switching permission mode to supervised flips writes_allowed=True (legacy fallback before explicit MCP mode)
        self.assertEqual(self.req("POST", "/api/codex/permission", {"permission_mode": "supervised"}, csrf=True)[0], 202)
        _, setup2 = self.req("GET", "/api/mcp/status")
        self.assertTrue(setup2["writes_allowed"])
        self.assertEqual(setup2["mcp_access_mode"], "read_write")

        # 4. Standard MCP tool annotations (readOnlyHint / destructiveHint) are forwarded in tools/list
        tools_by_name = {t["name"]: t for t in r_list["result"]["tools"]}
        self.assertIn("annotations", tools_by_name["spiceowl_status"])
        self.assertTrue(tools_by_name["spiceowl_status"]["annotations"].get("readOnlyHint"))
        self.assertIn("annotations", tools_by_name["spiceowl_probe_host"])
        self.assertFalse(tools_by_name["spiceowl_probe_host"]["annotations"].get("readOnlyHint"))

        # 5. Dedicated 2-level MCP access endpoint (/api/mcp/access) decouples MCP from ACP 3-tier mode
        self.assertEqual(self.req("POST", "/api/mcp/access", {"mcp_access_mode": "read_only"})[0], 403)
        self.assertEqual(self.req("POST", "/api/mcp/access", {"mcp_access_mode": "supervised"}, csrf=True)[0], 400)
        self.assertEqual(self.req("POST", "/api/mcp/access", {"mcp_access_mode": "read_only", "extra": 1}, csrf=True)[0], 400)

        code_ro, res_ro = self.req("POST", "/api/mcp/access", {"mcp_access_mode": "read_only"}, csrf=True)
        self.assertEqual(code_ro, 200)
        self.assertEqual(res_ro["mcp_access_mode"], "read_only")
        self.assertFalse(res_ro["writes_allowed"])
        # ACP mode stays supervised while MCP is explicitly locked read-only
        _, acp_status = self.req("GET", "/api/codex/status")
        self.assertEqual(acp_status["permission_mode"], "supervised")
        c_wr2, r_wr2 = self.req("POST", "/mcp", {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "spiceowl_probe_host", "arguments": {"host_id": "demo-host"}}}, headers=auth_h)
        self.assertEqual(c_wr2, 200)
        self.assertTrue(r_wr2["result"]["isError"])
        self.assertIn("mcp_write_requires_elevated_mode", r_wr2["result"]["content"][0]["text"])

        # Switching MCP to read_write enables write tools while preserving ACP mode independently
        code_rw, res_rw = self.req("POST", "/api/mcp/access", {"mcp_access_mode": "read_write"}, csrf=True)
        self.assertEqual(code_rw, 200)
        self.assertEqual(res_rw["mcp_access_mode"], "read_write")
        self.assertTrue(res_rw["writes_allowed"])
        self.assertEqual(res_rw["setup"]["mcp_access_modes"], ["read_only", "read_write"])


if __name__ == "__main__":
    unittest.main()
