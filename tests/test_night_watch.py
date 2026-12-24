from __future__ import annotations
import json
from pathlib import Path
import tempfile
import threading
import unittest
from spiceowl.service import Controller
from spiceowl.domain.common import DomainError
from spiceowl.web.server import make_server


class NightWatchTests(unittest.TestCase):
    def test_fast_submit_skill_netlist_edits_none_safe_stage_and_overnight_redline(self):
        from unittest.mock import patch
        from spiceowl.direct import DirectExecutionManager
        from spiceowl.service import Controller
        from spiceowl.skills import BUILTIN_SKILLS, get_skill, list_skills
        from spiceowl.standalone_agent import build_standalone_dispatcher
        from spiceowl.watch_handoff import WatchHandoffManager

        # 1. Canonical SKILL.md stays byte-identical to embedded BUILTIN_SKILLS fallback
        repo_skill = Path(__file__).resolve().parents[1] / "skills" / "spiceowl-sim-submit" / "SKILL.md"
        self.assertTrue(repo_skill.is_file())
        self.assertEqual(repo_skill.read_text(encoding="utf-8"), BUILTIN_SKILLS["spiceowl-sim-submit"]["content"])
        self.assertEqual(get_skill("spiceowl-sim-submit")["content"], repo_skill.read_text(encoding="utf-8"))
        self.assertTrue(any(s["name"] == "spiceowl-sim-submit" for s in list_skills()["skills"]))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ctrl = Controller(root / "state", agent_mode="standalone")
            try:
                ctrl.hosts.register({
                    "schema": "spiceowl.host.v1",
                    "host_id": "eda-node-01",
                    "label": "EDA Node 01",
                    "ssh_target": "eda-node-01",
                    "expected_host": "eda-node-01",
                    "expected_user": "researcher",
                    "tools": [{"kind": "spectre", "executable": "/opt/cadence/bin/spectre"}],
                })
                dm = DirectExecutionManager(ctrl.store.directory, hosts=ctrl.hosts)
                hm = WatchHandoffManager(ctrl.store.directory)
                shared_box = {
                    "host_id": "eda-node-01",
                    "netlist_text": "simulator lang=spectre\nparameters R=10K\ntran tran stop=10n\n",
                    "support_files": {"helper.scs": "// helper\n"},
                    "project_name": "analog_lib",
                    "library_name": "analog_lib",
                    "cell_name": "tb_amp",
                    "view_name": "schematic",
                    "source_origin": "ssh",
                }
                patches = []
                disp = build_standalone_dispatcher(
                    ctrl,
                    direct_manager=dm,
                    handoff_manager=hm,
                    active_source_box=shared_box,
                    ui_patch_sink=lambda k, p: patches.append((k, p)) or len(patches),
                )

                # 2. Agent can read built-in skill without approval
                self.assertEqual(disp.policy("spiceowl_direct_read", {"operation": "skill", "arguments": {"name": "spiceowl-sim-submit"}}), "read")
                skill_res = disp.dispatch("spiceowl_direct_read", {"operation": "skill", "arguments": {"name": "spiceowl-sim-submit"}})
                self.assertIn("spiceowl-sim-submit", skill_res["content"])

                # 3. Direct stage() must tolerate explicit null accepted/error/result fields without AttributeError
                prep = dm.prepare(
                    run_key="null-receipt-01",
                    host_id="eda-node-01",
                    netlist_text="simulator lang=spectre\nR0 (a 0) resistor r=1k\n",
                )
                with patch("spiceowl.direct.transport.stage", return_value={
                    "state": "staged",
                    "accepted": None,
                    "error": None,
                    "result": None,
                    "manifest_sha256": prep["manifest_sha256"],
                    "remote_directory": "/tmp/run-null-01",
                }):
                    staged = dm.stage("null-receipt-01")
                self.assertEqual(staged["state"], "staged")
                self.assertEqual(staged["remote_directory"], "/tmp/run-null-01")

                # 4. Single-call submit + surgical netlist_edits + UI patch sync
                self.assertEqual(
                    disp.policy("spiceowl_direct_control", {"operation": "submit", "arguments": {"host_id": "eda-node-01"}}),
                    "approval",
                )
                with patch("spiceowl.direct.transport.stage_and_launch", side_effect=lambda plan: {
                    "state": "running",
                    "accepted": {"dispatch_claimed": True, "accepted_at": "2026-11-27T03:00:00Z"},
                    "result": None,
                    "manifest_sha256": plan["manifest_sha256"],
                    "remote_directory": "/tmp/run-submit-01",
                }):
                    sub = disp.dispatch("spiceowl_direct_control", {
                        "operation": "submit",
                        "arguments": {
                            "host_id": "eda-node-01",
                            "simulator": "spectre",
                            "cpus": 2,
                            "memory_gib": 8,
                            "netlist_edits": [{"find": "stop=10n", "replace": "stop=50n"}],
                        },
                    }, context={"turn_id": "turn-fast-1"})
                self.assertEqual(sub["state"], "running_observed")
                self.assertTrue(sub["dispatch_claimed"])
                self.assertEqual(sub["organization"]["project"], "analog_lib")
                self.assertEqual(sub["organization"]["testbench"], "tb_amp")
                self.assertIn("stop=50n", dm.read_inputs(sub["run_id"])["netlist_text"])
                self.assertTrue(any(k == "direct_run_submitted" and p.get("run_id") == sub["run_id"] for k, p in patches))

                # 5. Overnight autonomy policy enforces scientific redline (blocks netlist_edits and memory cap excess on submit)
                hm.update_policy({"enabled": True, "max_memory_gib": 32, "max_agent_resubmissions": 2})
                self.assertEqual(
                    disp.policy("spiceowl_direct_control", {"operation": "submit", "arguments": {"host_id": "eda-node-01", "memory_gib": 8}}),
                    "read",
                )
                self.assertEqual(
                    disp.policy("spiceowl_direct_control", {
                        "operation": "submit",
                        "arguments": {"host_id": "eda-node-01", "netlist_edits": [{"find": "R=10K", "replace": "R=20K"}]},
                    }),
                    "approval",
                )
                self.assertEqual(
                    disp.policy("spiceowl_direct_control", {"operation": "submit", "arguments": {"host_id": "eda-node-01", "memory_gib": 64}}),
                    "approval",
                )
            finally:
                ctrl.close()

    def test_auto_watch_completion_handoff_and_interactive_html_reports(self):
        import http.client
        import threading
        import time
        from unittest.mock import patch
        from urllib.parse import urlencode
        from spiceowl.direct import DirectExecutionManager, DirectRecoverySupervisor
        from spiceowl.service import Controller
        from spiceowl.skills import BUILTIN_SKILLS, get_skill, list_skills
        from spiceowl.standalone_agent import build_standalone_dispatcher
        from spiceowl.watch_handoff import WatchHandoffManager
        from spiceowl.web.server import make_server

        # 1. Canonical spiceowl-sim-report SKILL.md stays byte-identical to BUILTIN_SKILLS
        report_skill_file = Path(__file__).resolve().parents[1] / "skills" / "spiceowl-sim-report" / "SKILL.md"
        self.assertTrue(report_skill_file.is_file())
        self.assertEqual(report_skill_file.read_text(encoding="utf-8"), BUILTIN_SKILLS["spiceowl-sim-report"]["content"])
        self.assertEqual(get_skill("spiceowl-sim-report")["content"], report_skill_file.read_text(encoding="utf-8"))
        self.assertTrue(any(s["name"] == "spiceowl-sim-report" for s in list_skills()["skills"]))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ctrl = Controller(root / "state", agent_mode="standalone")
            try:
                ctrl.hosts.register({
                    "schema": "spiceowl.host.v1",
                    "host_id": "eda-node-01",
                    "label": "EDA Node 01",
                    "ssh_target": "eda-node-01",
                    "expected_host": "eda-node-01",
                    "expected_user": "researcher",
                    "tools": [{"kind": "spectre", "executable": "/opt/cadence/bin/spectre"}],
                })
                dm = DirectExecutionManager(ctrl.store.directory, hosts=ctrl.hosts)
                hm = WatchHandoffManager(ctrl.store.directory)
                launched = []
                patches = []
                disp = build_standalone_dispatcher(
                    ctrl,
                    direct_manager=dm,
                    handoff_manager=hm,
                    ui_patch_sink=lambda k, p: patches.append((k, p)) or len(patches),
                    on_run_launched=lambda rec: launched.append(rec.get("run_id")),
                )

                # 2. Zero-approval policy for save_ai_report and save_scope_report even with overnight OFF
                self.assertEqual(disp.policy("spiceowl_direct_control", {"operation": "save_ai_report", "arguments": {"run_id": "r1"}}), "read")
                self.assertEqual(disp.policy("spiceowl_direct_control", {"operation": "save_scope_report", "arguments": {"scope": "testbench"}}), "read")
                self.assertEqual(disp.policy("spiceowl_direct_read", {"operation": "skill", "arguments": {"name": "spiceowl-sim-report"}}), "read")

                # 3. Single-call submit triggers on_run_launched hook
                with patch("spiceowl.direct.transport.stage_and_launch", side_effect=lambda plan: {
                    "state": "running",
                    "accepted": {"dispatch_claimed": True, "accepted_at": "2026-11-27T04:00:00Z"},
                    "result": None,
                    "manifest_sha256": plan["manifest_sha256"],
                    "remote_directory": "/tmp/run-watch-01",
                }):
                    sub = disp.dispatch("spiceowl_direct_control", {
                        "operation": "submit",
                        "arguments": {
                            "host_id": "eda-node-01",
                            "simulator": "spectre",
                            "netlist_text": "simulator lang=spectre\nR0 (a 0) resistor r=1k\n",
                            "project_name": "analog_lib",
                            "cell_name": "tb_amp",
                        },
                    }, context={"turn_id": "turn-watch-1"})
                run_id = sub["run_id"]
                self.assertIn(run_id, launched)

                # 4. Run-level HTML/MD save & direct disk edit detection
                saved = disp.dispatch("spiceowl_direct_control", {
                    "operation": "save_ai_report",
                    "arguments": {
                        "run_id": run_id,
                        "title": "tb_amp 瞬态仿真报告",
                        "summary": "增益 7.38x，功耗 2.59 mW",
                        "html": "<!doctype html><html><body><h1>Initial Report</h1></body></html>",
                        "markdown": "| 指标 | 数值 |\n|---|---:|\n| 增益 | 7.38x |",
                    },
                })
                self.assertTrue(saved["has_html"])
                self.assertTrue(any(k == "direct_run_updated" and p.get("ai_report_ready") for k, p in patches))

                # Agent editing ai_report.html directly on disk must be read back immediately
                html_path = Path(dm.ai_report_html_path(run_id))
                html_path.write_text("<!doctype html><html><body><h1>Disk Updated Plot</h1><svg></svg></body></html>", encoding="utf-8")
                disk_read = dm.read_ai_report(run_id)
                self.assertIn("Disk Updated Plot", disk_read["html"])

                # 5. Testbench & Project scope reports + dm.list() skips _scope_reports
                tb_saved = disp.dispatch("spiceowl_direct_control", {
                    "operation": "save_scope_report",
                    "arguments": {
                        "scope": "testbench",
                        "project": "analog_lib",
                        "testbench": "tb_amp",
                        "title": "tb_amp 综合对比报告",
                        "summary": "汇总 1 次仿真",
                        "html": "<!doctype html><html><body><h1>TB Rollup</h1></body></html>",
                        "run_ids": [run_id],
                    },
                })
                self.assertEqual(tb_saved["scope"], "testbench")
                self.assertTrue(any(k == "direct_scope_report_updated" and p.get("testbench") == "tb_amp" for k, p in patches))
                proj_saved = dm.save_scope_report(
                    scope="project",
                    project="analog_lib",
                    title="analog_lib 项目总报告",
                    html="<!doctype html><html><body><h1>Project Rollup</h1></body></html>",
                    run_ids=[run_id],
                )
                self.assertEqual(proj_saved["scope"], "project")
                self.assertEqual(len(dm.list_scope_reports()), 2)
                self.assertEqual([r["run_id"] for r in dm.list()], [run_id])

                # 6. Supervisor auto-push completion report with busy retry, idempotency, and custom_prompt
                push_calls = []

                def fake_pusher(*, event, prompt, request_key=None, policy=None):
                    push_calls.append((event.get("kind"), prompt, request_key))
                    if len(push_calls) == 1:
                        return {"pushed": False, "status": "agent_busy", "note": "busy"}
                    return {"pushed": True, "status": "pushed", "thread_id": "th-1", "note": "ok"}

                updates = []
                sup = DirectRecoverySupervisor(
                    dm,
                    interval_seconds=4,
                    handoff_manager=hm,
                    agent_pusher=fake_pusher,
                    on_run_update=lambda rec: updates.append(rec.get("run_id")),
                )
                # First direct push returns busy; second succeeds; third without force is deduped
                r1 = sup.push_completion_report(run_id, force=False)
                self.assertFalse(r1["pushed"])
                r2 = sup.push_completion_report(run_id, force=False)
                self.assertTrue(r2["pushed"])
                self.assertIn("spiceowl-sim-report", push_calls[-1][1])
                r3 = sup.push_completion_report(run_id, force=False)
                self.assertTrue(r3["pushed"])
                self.assertEqual(len(push_calls), 2)
                r4 = sup.push_completion_report(run_id, force=True, custom_prompt="请补充相位裕度曲线图")
                self.assertTrue(r4["pushed"])
                self.assertIn("请补充相位裕度曲线图", push_calls[-1][1])
                r_scope = sup.push_scope_report(scope="testbench", project="analog_lib", testbench="tb_amp", custom_prompt="对比温度漂移")
                self.assertTrue(r_scope["pushed"])
                self.assertIn("对比温度漂移", push_calls[-1][1])
                sup.stop()

                # 7. End-to-end Web API HTTP routes for run & scope HTML reports
                srv = make_server(ctrl, port=0, enable_direct_exec=True)
                port = srv.server_address[1]
                t_srv = threading.Thread(target=srv.serve_forever, daemon=True)
                t_srv.start()
                try:
                    conn0 = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                    conn0.request("GET", "/api/state")
                    token = json.loads(conn0.getresponse().read().decode("utf-8"))["csrf_token"]
                    conn0.close()
                    def req_raw(method: str, path: str, body: dict | None = None):
                        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                        headers = {"X-SpiceOwl-Token": token}
                        raw = None
                        if body is not None:
                            headers["Content-Type"] = "application/json"
                            raw = json.dumps(body).encode("utf-8")
                        conn.request(method, path, body=raw, headers=headers)
                        resp = conn.getresponse()
                        payload = resp.read()
                        resp_headers = dict(resp.getheaders())
                        conn.close()
                        return resp.status, payload, resp_headers

                    st, raw_runs, _ = req_raw("GET", "/api/direct/runs")
                    self.assertEqual(st, 200)
                    runs_json = json.loads(raw_runs.decode("utf-8"))
                    self.assertEqual(len(runs_json["scope_reports"]), 2)

                    st, raw_rep, _ = req_raw("GET", f"/api/direct/runs/{run_id}/ai-report")
                    self.assertEqual(st, 200)
                    self.assertIn("Disk Updated Plot", json.loads(raw_rep.decode("utf-8"))["ai_report"]["html"])

                    st, raw_html, hdrs = req_raw("GET", f"/api/direct/runs/{run_id}/ai-report.html?download=1")
                    self.assertEqual(st, 200)
                    self.assertIn("attachment", hdrs.get("Content-Disposition", ""))
                    self.assertIn(b"Disk Updated Plot", raw_html)

                    st, raw_put, _ = req_raw("PUT", f"/api/direct/runs/{run_id}/ai-report", {
                        "title": "PUT Updated",
                        "html": "<!doctype html><html><body><h1>PUT HTML</h1></body></html>",
                    })
                    self.assertEqual(st, 200)
                    self.assertEqual(json.loads(raw_put.decode("utf-8"))["ai_report"]["title"], "PUT Updated")

                    qs = urlencode({"scope": "testbench", "project": "analog_lib", "testbench": "tb_amp"})
                    st, raw_scope, _ = req_raw("GET", f"/api/direct/scope-reports/read?{qs}")
                    self.assertEqual(st, 200)
                    self.assertIn("TB Rollup", json.loads(raw_scope.decode("utf-8"))["report"]["html"])

                    st, raw_scope_html, hdrs2 = req_raw("GET", f"/api/direct/scope-reports/html?{qs}&download=1")
                    self.assertEqual(st, 200)
                    self.assertIn("attachment", hdrs2.get("Content-Disposition", ""))
                    self.assertIn(b"TB Rollup", raw_scope_html)

                    st, raw_gen, _ = req_raw("POST", "/api/direct/scope-reports/generate", {
                        "scope": "project",
                        "project": "analog_lib",
                        "mode": "deep",
                        "custom_prompt": "总结全部指标",
                    })
                    self.assertEqual(st, 202)
                    self.assertEqual(json.loads(raw_gen.decode("utf-8"))["handoff"]["mode"], "deep")

                    st_bad, _, _ = req_raw("POST", f"/api/direct/runs/{run_id}/ai-report", {"mode": "bogus"})
                    self.assertEqual(st_bad, 400)

                    st_inst, raw_inst, _ = req_raw("POST", f"/api/direct/runs/{run_id}/ai-report/instant", {})
                    self.assertEqual(st_inst, 200)
                    inst_rep = json.loads(raw_inst.decode("utf-8"))["ai_report"]
                    self.assertEqual(inst_rep["mode"], "instant")
                    self.assertTrue(inst_rep["has_html"])

                    st_sinst, raw_sinst, _ = req_raw("POST", "/api/direct/scope-reports/instant", {
                        "scope": "testbench",
                        "project": "analog_lib",
                        "testbench": "tb_amp",
                    })
                    self.assertEqual(st_sinst, 200)
                    self.assertEqual(json.loads(raw_sinst.decode("utf-8"))["report"]["mode"], "instant")
                finally:
                    srv.shutdown()
                    srv.server_close()

                # 8. Fast-report skill byte-parity + zero-approval render_fast_report & render_fast_scope_report
                fast_skill_file = Path(__file__).resolve().parents[1] / "skills" / "spiceowl-sim-report-fast" / "SKILL.md"
                self.assertTrue(fast_skill_file.is_file())
                self.assertEqual(fast_skill_file.read_text(encoding="utf-8"), BUILTIN_SKILLS["spiceowl-sim-report-fast"]["content"])
                self.assertEqual(disp.policy("spiceowl_direct_control", {"operation": "render_fast_report", "arguments": {"run_id": run_id}}), "read")
                self.assertEqual(disp.policy("spiceowl_direct_control", {"operation": "render_fast_scope_report", "arguments": {"scope": "testbench"}}), "read")

                fast_saved = disp.dispatch("spiceowl_direct_control", {
                    "operation": "render_fast_report",
                    "arguments": {
                        "run_id": run_id,
                        "title": "快速测试报告",
                        "summary": "瞬态仿真正常收敛。",
                        "highlights": ["0 错误", "耗时极短"],
                        "kpis": [{"label": "增益", "value": "7.38", "unit": "V/V", "status": "pass"}],
                    },
                })
                self.assertEqual(fast_saved["mode"], "fast")
                self.assertTrue(fast_saved["has_html"])
                fast_read = dm.read_ai_report(run_id)
                self.assertIn("快速测试报告", fast_read["html"])
                self.assertNotIn("https://", fast_read["html"])
                self.assertTrue(any(k == "direct_run_updated" and p.get("mode") == "fast" for k, p in patches))

                fast_scope = disp.dispatch("spiceowl_direct_control", {
                    "operation": "render_fast_scope_report",
                    "arguments": {
                        "scope": "project",
                        "project": "analog_lib",
                        "title": "项目快速总览",
                        "summary": "全部任务已完成。",
                    },
                })
                self.assertEqual(fast_scope["mode"], "fast")
                self.assertTrue(fast_scope["has_html"])
                self.assertTrue(any(k == "direct_scope_report_updated" and p.get("mode") == "fast" for k, p in patches))
            finally:
                ctrl.close()

    def test_programmable_night_watch_script_skill_tools_and_http_api(self):
        import http.client
        import threading
        from spiceowl.direct import DirectExecutionManager
        from spiceowl.service import Controller
        from spiceowl.skills import BUILTIN_SKILLS, get_skill, list_skills
        from spiceowl.standalone_agent import build_standalone_dispatcher
        from spiceowl.watch_handoff import WatchHandoffManager
        from spiceowl.web.server import make_server

        # 1. Canonical spiceowl-night-watch SKILL.md matches embedded BUILTIN_SKILLS byte-for-byte
        nw_skill_file = Path(__file__).resolve().parents[1] / "skills" / "spiceowl-night-watch" / "SKILL.md"
        self.assertTrue(nw_skill_file.is_file())
        self.assertEqual(nw_skill_file.read_text(encoding="utf-8"), BUILTIN_SKILLS["spiceowl-night-watch"]["content"])
        self.assertEqual(get_skill("spiceowl-night-watch")["content"], nw_skill_file.read_text(encoding="utf-8"))
        self.assertTrue(any(s["name"] == "spiceowl-night-watch" for s in list_skills()["skills"]))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ctrl = Controller(root / "state", agent_mode="standalone")
            try:
                dm = DirectExecutionManager(ctrl.store.directory, hosts=ctrl.hosts)
                hm = WatchHandoffManager(ctrl.store.directory)
                patches = []
                disp = build_standalone_dispatcher(
                    ctrl,
                    direct_manager=dm,
                    handoff_manager=hm,
                    ui_patch_sink=lambda k, p: patches.append((k, p)) or len(patches),
                )

                # 2. Zero-approval policies for watch_script read/save/test
                self.assertEqual(disp.policy("spiceowl_direct_read", {"operation": "watch_script", "arguments": {}}), "read")
                self.assertEqual(disp.policy("spiceowl_direct_control", {"operation": "save_watch_script", "arguments": {}}), "read")
                self.assertEqual(disp.policy("spiceowl_direct_control", {"operation": "test_watch_script", "arguments": {}}), "read")

                # 3. Default script auto-materializes with 5 rules and passes dry-run on unknown_bug fallback
                script0 = disp.dispatch("spiceowl_direct_read", {"operation": "watch_script", "arguments": {}})
                self.assertTrue(script0["is_default"])
                self.assertTrue(script0["valid"])
                self.assertIn("rule_queue_timeout", script0["rules"])
                self.assertIn("rule_confirmed_oom", script0["rules"])
                self.assertIn("rule_license_unavailable", script0["rules"])

                t0 = disp.dispatch("spiceowl_direct_control", {
                    "operation": "test_watch_script",
                    "arguments": {"scenario": "unknown_bug"},
                })
                self.assertTrue(t0["ok"])
                self.assertEqual(t0["decision"]["rule"], "unknown_bug_fallback")
                self.assertEqual(t0["decision"]["action"], "handoff_to_agent")

                # 4. Agent surgically adds a custom bug rule via edits and verifies with dry-run
                custom_rule = (
                    "def rule_custom_cmi(run, report, log_tail, host_pool, config):\n"
                    "    if 'CMI-2116' in (log_tail or ''):\n"
                    "        return {'action': 'retry_later', 'rule': 'rule_custom_cmi', 'delay_seconds': 60, 'reason': '检测到 CMI-2116 模型表短暂缺失，60 秒后重试'}\n"
                    "    return None\n\n"
                    "BUG_RULES = [\n"
                    "    rule_custom_cmi,\n"
                )
                saved = disp.dispatch("spiceowl_direct_control", {
                    "operation": "save_watch_script",
                    "arguments": {
                        "edits": [{"find": "BUG_RULES = [\n", "replace": custom_rule}],
                        "note": "新增 CMI-2116 自定义恢复规则",
                    },
                })
                self.assertFalse(saved["is_default"])
                self.assertIn("rule_custom_cmi", saved["rules"])
                self.assertTrue(any(k == "direct_watch_script_updated" for k, _ in patches))

                t1 = disp.dispatch("spiceowl_direct_control", {
                    "operation": "test_watch_script",
                    "arguments": {"scenario": "unknown_bug", "log_excerpt": "ERROR (CMI-2116): custom model table missing"},
                })
                self.assertTrue(t1["ok"])
                self.assertEqual(t1["decision"]["rule"], "rule_custom_cmi")
                self.assertEqual(t1["decision"]["action"], "retry_later")

                # 5. End-to-end HTTP endpoints: GET/PUT /api/direct/watch-script, /test, /ai-edit
                srv = make_server(ctrl, port=0, enable_direct_exec=True)
                port = srv.server_address[1]
                t_srv = threading.Thread(target=srv.serve_forever, daemon=True)
                t_srv.start()
                try:
                    conn0 = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                    conn0.request("GET", "/api/state")
                    token = json.loads(conn0.getresponse().read().decode("utf-8"))["csrf_token"]
                    conn0.close()

                    def req_json(method: str, path: str, body: dict | None = None):
                        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                        headers = {"X-SpiceOwl-Token": token}
                        raw = None
                        if body is not None:
                            headers["Content-Type"] = "application/json"
                            raw = json.dumps(body).encode("utf-8")
                        conn.request(method, path, body=raw, headers=headers)
                        resp = conn.getresponse()
                        data = json.loads(resp.read().decode("utf-8"))
                        conn.close()
                        return resp.status, data

                    st, got = req_json("GET", "/api/direct/watch-script")
                    self.assertEqual(st, 200)
                    self.assertIn("rule_custom_cmi", got["script"]["rules"])

                    # Fast 1-call update_watch_config via zero-approval Agent tool + HTTP endpoint
                    self.assertEqual(
                        disp.policy("spiceowl_direct_control", {"operation": "update_watch_config", "arguments": {"enabled": False}}),
                        "read",
                    )
                    quick_skill_file = Path(__file__).resolve().parents[1] / "skills" / "spiceowl-quick-ops" / "SKILL.md"
                    self.assertEqual(quick_skill_file.read_text(encoding="utf-8"), BUILTIN_SKILLS["spiceowl-quick-ops"]["content"])
                    self.assertTrue(any(s["name"] == "spiceowl-quick-ops" for s in list_skills()["skills"]))

                    upd_tool = disp.dispatch("spiceowl_direct_control", {
                        "operation": "update_watch_config",
                        "arguments": {
                            "enabled": False,
                            "max_memory_gib": 96,
                            "auto_report_mode": "deep",
                            "note": "极速关闭夜间值守并调整内存上限",
                        },
                    })
                    self.assertTrue(upd_tool["ok"])
                    self.assertFalse(upd_tool["config"]["enabled"])
                    self.assertFalse(upd_tool["policy"]["enabled"])
                    self.assertEqual(upd_tool["config"]["max_memory_gib"], 96)
                    self.assertEqual(upd_tool["policy"]["max_memory_gib"], 96)
                    self.assertEqual(upd_tool["config"]["auto_report_mode"], "deep")
                    # Comments & custom rules preserved
                    after_upd = disp.dispatch("spiceowl_direct_read", {"operation": "watch_script", "arguments": {}})
                    self.assertIn("rule_custom_cmi", after_upd["rules"])
                    self.assertIn("夜间自主处置总开关", after_upd["code"])
                    # Scientific redline cannot be weakened
                    with self.assertRaises(DomainError):
                        disp.dispatch("spiceowl_direct_control", {
                            "operation": "update_watch_config",
                            "arguments": {"protect_netlist_and_spec": False},
                        })

                    # HTTP 1-click toggle endpoint
                    st, cfg_res = req_json("POST", "/api/direct/watch-script/config", {"enabled": True})
                    self.assertEqual(st, 200)
                    self.assertTrue(cfg_res["script"]["config"]["enabled"])
                    self.assertTrue(cfg_res["policy"]["enabled"])

                    st, tested = req_json("POST", "/api/direct/watch-script/test", {
                        "scenario": "confirmed_oom",
                    })
                    self.assertEqual(st, 200)
                    self.assertTrue(tested["test_result"]["ok"])
                    self.assertEqual(tested["test_result"]["decision"]["rule"], "rule_confirmed_oom")

                    st, ai_edit = req_json("POST", "/api/direct/watch-script/ai-edit", {
                        "instruction": "将内存上限调到 96 GiB 并优先选择空闲节点",
                    })
                    self.assertEqual(st, 202)
                    self.assertIn("handoff", ai_edit)

                    st, reset_res = req_json("PUT", "/api/direct/watch-script", {"reset": True})
                    self.assertEqual(st, 200)
                    self.assertTrue(reset_res["script"]["is_default"])
                    self.assertNotIn("rule_custom_cmi", reset_res["script"]["rules"])
                finally:
                    srv.shutdown()
                    srv.server_close()
            finally:
                ctrl.close()
