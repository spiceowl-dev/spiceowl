"""Regression tests for zero-spam UI patches, tolerant Agent tools, milestones, and safe local report previews."""

import json
import os
from copy import deepcopy
from pathlib import Path
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from spiceowl.service import Controller
from spiceowl.direct import DirectExecutionManager, DirectRecoverySupervisor
from spiceowl.domain.common import DomainError
from spiceowl.skills import get_skill
from spiceowl.standalone_agent import build_standalone_dispatcher
from spiceowl.web.server import make_server


def _http_json(url: str, *, method: str = "GET", body: dict | None = None, headers: dict | None = None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req_headers = {"Content-Type": "application/json", **(headers or {})}
    req = Request(url, data=data, method=method, headers=req_headers)
    try:
        with urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def _sample_host(host_id: str = "eda-01") -> dict:
    return {
        "schema": "spiceowl.host.v1",
        "host_id": host_id,
        "label": "EDA 01",
        "ssh_target": host_id,
        "expected_host": "eda01.local",
        "expected_user": "tester",
        "tools": [{"kind": "spectre", "executable": "/eda/bin/spectre"}],
    }


class WorkbenchEnhancementsTest(unittest.TestCase):
    def test_skills_disk_and_module_byte_identical(self):
        repo_root = Path(__file__).resolve().parents[1]
        skill_files = sorted((repo_root / "skills").glob("*/SKILL.md"))
        self.assertGreaterEqual(len(skill_files), 8)
        for sf in skill_files:
            name = sf.parent.name
            self.assertEqual(sf.read_text(encoding="utf-8"), get_skill(name)["content"], f"Skill drift: {name}")

    def test_edit_design_vars_syncs_backend_netlist_and_whitespace_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            ctrl = Controller(Path(td), agent_mode="standalone")
            try:
                dm = DirectExecutionManager(ctrl.store.directory, hosts=ctrl.hosts)
                source_box: dict = {}
                entry_box: dict = {"entry": None}
                patches: list[tuple[str, dict]] = []

                def sink(kind, payload):
                    patches.append((kind, payload))
                    return len(patches)

                disp = build_standalone_dispatcher(
                    ctrl,
                    direct_manager=dm,
                    ui_patch_sink=sink,
                    active_source_box=source_box,
                    circuitgit_entry_box=entry_box,
                    ui_base_url_box={"url": "http://127.0.0.1:8765"},
                )
                netlist = (
                    "// T28 OTA\n"
                    "simulator lang=spectre\n"
                    "parameters W1=40u L1=360n W5=96u NF5=96\n"
                    "R1 in out resistor r=1k\n"
                )
                disp.dispatch("chipdock_workbench", {
                    "operation": "new_project",
                    "arguments": {
                        "project_name": "T28_OTA",
                        "cell_name": "ota5t_tb",
                        "netlist_text": netlist,
                        "wait_for_render": False,
                    },
                })
                # Update design vars via edit_design_vars -> backend netlist must stay in sync
                disp.dispatch("chipdock_workbench", {
                    "operation": "edit_design_vars",
                    "arguments": {"edits": [{"name": "W1", "value": "80u"}, {"name": "NF5", "value": "192"}]},
                })
                self.assertIn("W1=80u", source_box["netlist_text"])
                self.assertIn("NF5=192", source_box["netlist_text"])
                self.assertIn("W1=80u", entry_box["entry"]["netlist_text"])

                # Follow-up netlist_edits targeting the newly updated values (even with extra spaces) succeeds!
                res = disp.dispatch("chipdock_workbench", {
                    "operation": "load_rnl",
                    "arguments": {
                        "netlist_edits": [{"find": "W1=80u   L1=360n W5=96u NF5=192", "replace": "W1=100u L1=360n W5=120u NF5=192"}],
                        "wait_for_render": False,
                    },
                })
                self.assertTrue(res["applied"])
                self.assertIn("W1=100u", source_box["netlist_text"])
            finally:
                ctrl.close()

    def test_log_milestone_tool_and_policy(self):
        with tempfile.TemporaryDirectory() as td:
            ctrl = Controller(Path(td), agent_mode="standalone")
            try:
                dm = DirectExecutionManager(ctrl.store.directory, hosts=ctrl.hosts)
                patches: list[tuple[str, dict]] = []
                disp = build_standalone_dispatcher(
                    ctrl,
                    direct_manager=dm,
                    ui_patch_sink=lambda k, p: (patches.append((k, p)) or len(patches)),
                )
                args = {
                    "operation": "log_milestone",
                    "arguments": {
                        "version": "v2",
                        "title": "增大输入管与尾电流提带宽",
                        "status": "pass",
                        "reason_unmet": "v1 实测 UGBW=210 MHz 低于 300 MHz 目标",
                        "circuit_changes": "W1: 40u->80u, W5: 48u->96u",
                        "metrics": {"Gain": "43.5 dB", "UGBW": "360.8 MHz", "PM": "62.1 deg"},
                        "run_id": "ota5t_tb-152203",
                        "steps": ["编辑参数 W1/W5", "提交 TT 仿真", "采集并验证波形"],
                    },
                }
                self.assertEqual(disp.policy("chipdock_workbench", args), "read")
                res = disp.dispatch("chipdock_workbench", args)
                self.assertTrue(res["applied"])
                self.assertEqual(res["version"], "v2")
                self.assertEqual(res["metrics"]["UGBW"], "360.8 MHz")
                self.assertEqual(patches[-1][0], "chipdock_action")
                self.assertEqual(patches[-1][1]["operation"], "log_milestone")
            finally:
                ctrl.close()

    def test_direct_read_list_filters_report_ready_false_and_recommend_hosts_aliases(self):
        with tempfile.TemporaryDirectory() as td:
            ctrl = Controller(Path(td), agent_mode="standalone")
            try:
                ctrl.hosts.register(_sample_host("eda-01"))
                dm = DirectExecutionManager(ctrl.store.directory, hosts=ctrl.hosts)
                dm.prepare(
                    host_id="eda-01",
                    simulator="spectre",
                    netlist_text="simulator lang=spectre\nR1 in 0 resistor r=1k\n",
                    run_key="ota-v1",
                    project_name="T28_5T_OTA",
                    cell_name="ota5t_tb",
                )
                dm.prepare(
                    host_id="eda-01",
                    simulator="spectre",
                    netlist_text="simulator lang=spectre\nR1 in 0 resistor r=2k\n",
                    run_key="adc-v1",
                    project_name="ADC_PROJ",
                    cell_name="adc_tb",
                )
                disp = build_standalone_dispatcher(ctrl, direct_manager=dm)

                # list accepts optional filters cleanly
                filtered = disp.dispatch("spiceowl_direct_read", {
                    "operation": "list",
                    "arguments": {"project_name": "T28_5T_OTA", "limit": 5},
                })
                self.assertEqual(len(filtered["runs"]), 1)
                self.assertEqual(filtered["runs"][0]["run_id"], "ota-v1")

                # report on uncollected run returns structured ready=False instead of failing
                rep = disp.dispatch("spiceowl_direct_read", {
                    "operation": "report",
                    "arguments": {"run_id": "ota-v1"},
                })
                self.assertIs(rep["ready"], False)
                self.assertEqual(rep["run_id"], "ota-v1")

                # recommend_hosts tolerates cpus & memory_gib aliases
                rec = disp.dispatch("spiceowl_recommend_hosts", {
                    "host_ids": ["eda-01"],
                    "requirements": {"cpus": 2, "memory_gib": 4, "simulator": "spectre"},
                })
                self.assertIn("candidates", rec)

                # save_ai_report returns clickable report_url & markdown_link
                saved = disp.dispatch("spiceowl_direct_control", {
                    "operation": "save_ai_report",
                    "arguments": {
                        "run_id": "ota-v1",
                        "title": "T28 OTA 报告",
                        "summary": "测试总结",
                        "html": "<!doctype html><html><body><h1>OK</h1></body></html>",
                    },
                })
                self.assertIn("/api/direct/runs/ota-v1/ai-report.html", saved["report_url"])
                self.assertIn("[T28 OTA 报告](", saved["markdown_link"])
            finally:
                ctrl.close()

    def test_busy_completion_handoff_does_not_spam_run_updates(self):
        with tempfile.TemporaryDirectory() as td:
            ctrl = Controller(Path(td), agent_mode="standalone")
            try:
                ctrl.hosts.register(_sample_host("eda-01"))
                dm = DirectExecutionManager(ctrl.store.directory, hosts=ctrl.hosts)
                dm.prepare(
                    host_id="eda-01",
                    simulator="spectre",
                    netlist_text="simulator lang=spectre\nR1 in 0 resistor r=1k\n",
                    run_key="busy-run",
                )
                updates: list[dict] = []

                def busy_pusher(**_kwargs):
                    raise DomainError("Agent turn is busy.", "codex_turn_busy")

                sup = DirectRecoverySupervisor(
                    dm,
                    agent_pusher=busy_pusher,
                    on_run_update=lambda rec: updates.append(rec),
                )
                for _ in range(5):
                    rec = sup.push_completion_report("busy-run", force=False, _notify_on_busy=False)
                    self.assertEqual(rec["status"], "agent_busy")
                self.assertEqual(len(updates), 0)
            finally:
                ctrl.close()

    def test_local_report_read_endpoint_and_security_bounds(self):
        with tempfile.TemporaryDirectory() as td:
            ctrl = Controller(Path(td), agent_mode="standalone")
            server = make_server(
                ctrl,
                port=0,
                enable_direct_exec=True,
                allowed_origins={"https://ainalog-dev.github.io"},
            )
            port = server.server_address[1]
            token = server.spiceowl_token
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                base = f"http://127.0.0.1:{port}"
                auth_headers = {
                    "Origin": "https://ainalog-dev.github.io",
                    "Authorization": f"Bearer {token}",
                }
                # Allowed HTML report inside SpiceOwl state directory
                html_file = ctrl.store.directory / "final_report.html"
                html_file.write_text("<!doctype html><html><body><h1>OTA Report</h1></body></html>", encoding="utf-8")
                code, res = _http_json(
                    f"{base}/api/local-report/read",
                    method="POST",
                    body={"path": str(html_file)},
                    headers=auth_headers,
                )
                self.assertEqual(code, 200)
                self.assertEqual(res["kind"], "html")
                self.assertIn("OTA Report", res["content"])

                # Reject missing auth token on cross-origin web request
                code_noauth, _ = _http_json(
                    f"{base}/api/local-report/read",
                    method="POST",
                    body={"path": str(html_file)},
                    headers={"Origin": "https://ainalog-dev.github.io"},
                )
                self.assertEqual(code_noauth, 403)

                # Reject disallowed extension (.py)
                py_file = ctrl.store.directory / "secret.py"
                py_file.write_text("TOKEN = 'x'\n", encoding="utf-8")
                code_ext, _ = _http_json(
                    f"{base}/api/local-report/read",
                    method="POST",
                    body={"path": str(py_file)},
                    headers=auth_headers,
                )
                self.assertEqual(code_ext, 400)

                # Reject symlink to valid HTML file
                link_file = ctrl.store.directory / "link_report.html"
                try:
                    os.symlink(html_file, link_file)
                except OSError:
                    pass
                else:
                    code_sym, _ = _http_json(
                        f"{base}/api/local-report/read",
                        method="POST",
                        body={"path": str(link_file)},
                        headers=auth_headers,
                    )
                    self.assertEqual(code_sym, 403)

                # Reject hidden dotdir inside home (e.g., ~/.ssh/foo.txt)
                ssh_fake = Path.home() / ".ssh" / "not_a_report.txt"
                code_ssh, _ = _http_json(
                    f"{base}/api/local-report/read",
                    method="POST",
                    body={"path": str(ssh_fake)},
                    headers=auth_headers,
                )
                self.assertIn(code_ssh, (403, 404))

                # Verify direct_run_updated UI patch deduplication
                ctrl.hosts.register(_sample_host("eda-01"))
                server.direct_manager.prepare(
                    host_id="eda-01",
                    simulator="spectre",
                    netlist_text="simulator lang=spectre\nR1 in 0 resistor r=1k\n",
                    run_key="dedup-run",
                )
                rec = server.direct_manager.read("dedup-run")
                for _ in range(5):
                    server.direct_supervisor._notify_update(rec)
                code_p, res_p = _http_json(f"{base}/api/codex/ui-patches?after=0", headers=auth_headers)
                self.assertEqual(code_p, 200)
                run_patches = [p for p in res_p.get("patches", []) if p.get("kind") == "direct_run_updated" and (p.get("payload") or {}).get("run_id") == "dedup-run"]
                self.assertEqual(len(run_patches), 1)
            finally:
                server.shutdown()
                server.server_close()
                ctrl.close()


    def test_plugin_catalog_and_result_http_endpoints(self):
        with tempfile.TemporaryDirectory() as td:
            ctrl = Controller(Path(td), agent_mode="standalone")
            server = make_server(
                ctrl,
                port=0,
                enable_direct_exec=True,
                allowed_origins={"https://ainalog-dev.github.io"},
            )
            port = server.server_address[1]
            token = server.spiceowl_token
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                base = f"http://127.0.0.1:{port}"
                headers = {
                    "Origin": "https://ainalog-dev.github.io",
                    "Authorization": f"Bearer {token}",
                }
                catalog = {
                    "schema": "chipdock.plugin-catalog.v1",
                    "revision": 2,
                    "plugins": [{
                        "id": "com.example.bias",
                        "name": "Bias",
                        "version": "1.0.0",
                        "actions": [{
                            "id": "generate",
                            "title": "Generate",
                            "target": {"selection": "instance", "kinds": ["instance"]},
                            "callable": True,
                            "options": [],
                        }],
                    }],
                }
                code, posted = _http_json(
                    f"{base}/api/chipdock/plugin-catalog",
                    method="POST",
                    body=catalog,
                    headers=headers,
                )
                self.assertEqual(code, 200)
                self.assertEqual(posted["catalog"]["revision"], 2)
                code_get, got = _http_json(
                    f"{base}/api/chipdock/plugin-catalog",
                    headers=headers,
                )
                self.assertEqual(code_get, 200)
                self.assertTrue(got["active"])
                self.assertEqual(got["catalog"]["plugins"][0]["actions"][0]["id"], "generate")
                self.assertTrue(server.chipdock_plugin_result_box["client_seen"])

                result = {
                    "schema": "chipdock.plugin-result.v1",
                    "invocation_id": "inv-1",
                    "plugin_id": "com.example.bias",
                    "action_id": "generate",
                    "status": "applied",
                    "applied": True,
                    "summary": "ok",
                }
                code_post_result, posted_result = _http_json(
                    f"{base}/api/chipdock/plugin-result",
                    method="POST",
                    body=result,
                    headers=headers,
                )
                self.assertEqual(code_post_result, 200)
                self.assertTrue(posted_result["result"]["applied"])

                bad = dict(catalog)
                bad["unexpected"] = True
                code_bad, _ = _http_json(
                    f"{base}/api/chipdock/plugin-catalog",
                    method="POST",
                    body=bad,
                    headers=headers,
                )
                self.assertEqual(code_bad, 400)
            finally:
                server.shutdown()
                server.server_close()
                ctrl.close()


    def test_plugin_catalog_and_agent_invocation_bridge(self):
        with tempfile.TemporaryDirectory() as td:
            ctrl = Controller(Path(td), agent_mode="standalone")
            try:
                dm = DirectExecutionManager(ctrl.store.directory, hosts=ctrl.hosts)
                catalog = {
                    "schema": "chipdock.plugin-catalog.v1",
                    "revision": 7,
                    "plugins": [{
                        "id": "com.example.bias",
                        "name": "Bias",
                        "version": "1.0.0",
                        "description": "",
                        "author": "",
                        "actions": [{
                            "id": "generate",
                            "title": "Generate",
                            "description": "",
                            "category": "generator",
                            "target": {"selection": "required", "kinds": ["instance"]},
                            "callable": True,
                            "hint": "",
                            "options": [],
                            "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
                        }],
                    }],
                }
                catalog_box = {
                    "catalog": catalog,
                    "revision": 7,
                    "cond": threading.Condition(),
                }
                result_box = {
                    "result": None,
                    "seq": 0,
                    "client_seen": True,
                    "cond": threading.Condition(),
                }

                def sink(kind, payload):
                    self.assertEqual(kind, "chipdock_action")
                    self.assertEqual(payload["operation"], "plugin.run")
                    with result_box["cond"]:
                        result_box["seq"] = 1
                        result_box["result"] = {
                            "schema": "chipdock.plugin-result.v1",
                            "invocation_id": payload["invocation_id"],
                            "plugin_id": payload["plugin_id"],
                            "action_id": payload["action_id"],
                            "status": "applied",
                            "applied": True,
                            "summary": "added bias",
                            "warnings": [],
                            "target": {"kind": "instance", "name": "M5"},
                            "revision": 3,
                        }
                        result_box["cond"].notify_all()
                    return 1

                disp = build_standalone_dispatcher(
                    ctrl,
                    direct_manager=dm,
                    ui_patch_sink=sink,
                    chipdock_plugin_catalog_box=catalog_box,
                    chipdock_plugin_result_box=result_box,
                )
                listed = disp.dispatch("chipdock_workbench", {"operation": "list_plugins", "arguments": {}})
                self.assertEqual(listed["revision"], 7)
                self.assertEqual(listed["plugins"][0]["actions"][0]["id"], "generate")

                out = disp.dispatch("chipdock_workbench", {
                    "operation": "run_plugin",
                    "arguments": {
                        "plugin_id": "com.example.bias",
                        "action_id": "generate",
                        "target": "M5",
                        "options": {},
                    },
                })
                self.assertEqual(out["status"], "applied")
                self.assertTrue(out["applied"])
                self.assertEqual(out["operation"], "run_plugin")
                self.assertEqual(out["target"]["name"], "M5")

                # Without a connected browser the call is emitted but reported pending.
                result_box["client_seen"] = False
                pending = disp.dispatch("chipdock_workbench", {
                    "operation": "run_plugin",
                    "arguments": {"plugin_id": "com.example.bias", "action_id": "generate", "target": "M5"},
                })
                self.assertEqual(pending["status"], "pending")
                self.assertEqual(pending["error"]["code"], "plugin_client_unavailable")

                bad = deepcopy(catalog)
                bad["plugins"][0]["unexpected"] = True
                from spiceowl.standalone_agent import validate_chipdock_plugin_catalog
                with self.assertRaises(DomainError):
                    validate_chipdock_plugin_catalog(bad)
            finally:
                ctrl.close()


if __name__ == "__main__":
    unittest.main()
