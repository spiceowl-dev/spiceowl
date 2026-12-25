from __future__ import annotations
import http.client
import json
from pathlib import Path
import tempfile
import threading
import unittest
from urllib.request import urlopen
from spiceowl.service import Controller
from spiceowl.domain.common import DomainError
from spiceowl.web.server import make_server


class WorkbenchToolTests(unittest.TestCase):
    def test_chipdock_workbench_tool_and_skills(self):
        from spiceowl.direct import DirectExecutionManager
        from spiceowl.domain.common import DomainError
        from spiceowl.skills import BUILTIN_SKILLS, get_skill, list_skills
        from spiceowl.standalone_agent import build_standalone_dispatcher

        # 1. All ChipDock skills exist and stay byte-identical to canonical skills/*/SKILL.md
        skill_names = {s["name"] for s in list_skills()["skills"]}
        for name in ("chipdock-workbench-ops", "chipdock-window-orchestration", "chipdock-rnl-design"):
            self.assertIn(name, skill_names)
            repo_skill = Path(__file__).resolve().parents[1] / "skills" / name / "SKILL.md"
            self.assertTrue(repo_skill.is_file(), f"Missing canonical {repo_skill}")
            self.assertEqual(repo_skill.read_text(encoding="utf-8"), BUILTIN_SKILLS[name]["content"])
            fetched = get_skill(name)
            self.assertEqual(fetched["name"], name)
            self.assertIn("chipdock_workbench", fetched["content"])

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ctrl = Controller(root, agent_mode="standalone")
            try:
                dm = DirectExecutionManager(root, hosts=ctrl.hosts)
                patches: list[tuple[str, dict]] = []
                source_box: dict = {}
                entry_box: dict = {"entry": None}

                def sink(kind: str, payload: dict) -> int:
                    patches.append((kind, payload))
                    return len(patches)

                disp = build_standalone_dispatcher(
                    ctrl,
                    direct_manager=dm,
                    ui_patch_sink=sink,
                    active_source_box=source_box,
                    circuitgit_entry_box=entry_box,
                )

                # Zero approval policy for chipdock_workbench
                self.assertEqual(
                    disp.policy("chipdock_workbench", {"operation": "switch_project", "arguments": {"project": "1g-adc"}}),
                    "read",
                )

                # Skills accessible via spiceowl_direct_read
                skill_doc = disp.dispatch("spiceowl_direct_read", {"operation": "skill", "arguments": {"name": "chipdock-workbench-ops"}})
                self.assertIn("chipdock_workbench", skill_doc["content"])

                # load_rnl renders netlist, updates source_box + circuitgit_entry_box, emits chipdock_action
                rnl = "simulator lang=spectre\nparameters VDD=1.2 W1=10u\nR1 (in out) resistor r=1k\n"
                loaded = disp.dispatch("chipdock_workbench", {
                    "operation": "load_rnl",
                    "arguments": {
                        "netlist_text": rnl,
                        "file_name": "tb_const_gain_amplifier.scs",
                        "project_name": "2026_PIPELINE_28",
                        "cell_name": "tb_const_gain_amplifier",
                    },
                })
                self.assertTrue(loaded["applied"])
                self.assertTrue(loaded["ui_queued"])
                self.assertFalse(loaded["synced_to_ui"])
                self.assertEqual(loaded["cell_name"], "tb_const_gain_amplifier")
                self.assertEqual(entry_box["entry"]["cell_name"], "tb_const_gain_amplifier")
                self.assertEqual(patches[-1][0], "chipdock_action")
                self.assertEqual(patches[-1][1]["operation"], "load_rnl")

                # load_rnl with surgical netlist_edits patches active source_box
                edited = disp.dispatch("chipdock_workbench", {
                    "operation": "load_rnl",
                    "arguments": {
                        "netlist_edits": [{"find": "W1=10u", "replace": "W1=16u"}],
                    },
                })
                self.assertTrue(edited["applied"])
                self.assertIn("W1=16u", source_box["netlist_text"])
                self.assertIn("W1=16u", entry_box["entry"]["netlist_text"])

                # switch_project matching cached remote cell attaches cached RNL payload automatically
                sw_remote = disp.dispatch("chipdock_workbench", {
                    "operation": "switch_project",
                    "arguments": {"project": "tb_const_gain_amplifier"},
                })
                self.assertTrue(sw_remote["attached_cached_rnl"])
                self.assertEqual(patches[-1][1]["import_rnl"]["cell_name"], "tb_const_gain_amplifier")

                # switch_project for built-in project
                sw_builtin = disp.dispatch("chipdock_workbench", {
                    "operation": "switch_project",
                    "arguments": {"project": "1g-adc"},
                })
                self.assertTrue(sw_builtin["applied"])
                self.assertFalse(sw_builtin["attached_cached_rnl"])

                # edit_design_vars, open_waveforms, set_dc_annotation, focus_panel, sync_to_sim, read_state
                ev = disp.dispatch("chipdock_workbench", {
                    "operation": "edit_design_vars",
                    "arguments": {"edits": [{"name": "W1", "value": "20u"}]},
                })
                self.assertEqual(ev["edits"], [{"name": "W1", "value": "20u"}])

                ow = disp.dispatch("chipdock_workbench", {
                    "operation": "open_waveforms",
                    "arguments": {"view_id": "ac", "compare_prev": True},
                })
                self.assertEqual(ow["view_id"], "ac")

                dc = disp.dispatch("chipdock_workbench", {
                    "operation": "set_dc_annotation",
                    "arguments": {"enabled": True, "preset": "compact"},
                })
                self.assertTrue(dc["enabled"])

                fp = disp.dispatch("chipdock_workbench", {
                    "operation": "focus_panel",
                    "arguments": {"panel": "simulation", "spiceowl_page": "overview"},
                })
                self.assertEqual(fp["panel"], "simulation")

                st = disp.dispatch("chipdock_workbench", {"operation": "read_state", "arguments": {}})
                self.assertEqual(st["active_circuit"]["cell_name"], "tb_const_gain_amplifier")
                self.assertTrue(st["circuitgit_entry_active"])
                self.assertEqual([p["project"] for p in st["builtin_projects"]], ["5t-ota", "1g-adc"])

                # Invalid edit_design_vars rejected
                with self.assertRaises(DomainError):
                    disp.dispatch("chipdock_workbench", {
                        "operation": "edit_design_vars",
                        "arguments": {"edits": []},
                    })
            finally:
                ctrl.close()

    def test_chipdock_new_project_isolates_cache_and_returns_live_render_receipt(self):
        import time
        from spiceowl.direct import DirectExecutionManager
        from spiceowl.standalone_agent import build_standalone_dispatcher, validate_chipdock_schematic_status

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ctrl = Controller(root, agent_mode="standalone")
            try:
                dm = DirectExecutionManager(root, hosts=ctrl.hosts)
                patches = []
                # Pre-populate source_box & entry_box with stale Virtuoso SSH schematic metadata
                source_box: dict = {
                    "host_id": "eda-old",
                    "ssh_target": "eda-old",
                    "remote_path": "/proj/old/sch.oa",
                    "file_name": "old_virtuoso.scs",
                    "project_name": "OLD_VIRTUOSO",
                    "library_name": "old_lib",
                    "cell_name": "old_amp",
                    "view_name": "schematic",
                    "netlist_text": "// @RNL(author=\"spiceowl-virtuoso\") {\n//   #M1 @PLACE(0 0)\n// }\n",
                    "support_files": {"old_dep.scs": "// old"},
                    "rnl_applied": True,
                    "rnl_stats": {"placed": 5},
                    "from_schematic": True,
                    "maestro_applied": True,
                    "maestro_config": {"simulator": "spectre"},
                }
                entry_box: dict = {"entry": dict(source_box)}
                status_box: dict = {
                    "status": None,
                    "seq": 0,
                    "client_seen": False,
                    "cond": threading.Condition(),
                }

                def sink(kind: str, payload: dict) -> int:
                    patches.append((kind, payload))
                    return len(patches)

                disp = build_standalone_dispatcher(
                    ctrl,
                    direct_manager=dm,
                    ui_patch_sink=sink,
                    active_source_box=source_box,
                    circuitgit_entry_box=entry_box,
                    chipdock_status_box=status_box,
                )

                # 1. new_project isolates stale Virtuoso metadata completely and triggers auto-layout
                created = disp.dispatch("chipdock_workbench", {
                    "operation": "new_project",
                    "arguments": {
                        "project_name": "FreshLDO",
                        "cell_name": "ldo_core",
                        "template": "diffpair",
                    },
                })
                self.assertTrue(created["applied"])
                self.assertEqual(created["operation"], "new_project")
                self.assertEqual(created["cell_name"], "ldo_core")
                self.assertFalse(created["rnl_applied"])
                self.assertFalse(created["auto_layout_expected"])
                self.assertTrue(created["iteration_draft"])
                self.assertIsNone(source_box["ssh_target"])
                self.assertIsNone(source_box["remote_path"])
                self.assertEqual(source_box["support_files"], {})
                self.assertFalse(source_box["maestro_applied"])
                self.assertIsNone(source_box["maestro_config"])
                self.assertFalse(source_box["rnl_applied"])
                self.assertIn("simulator lang=spectre", source_box["netlist_text"])
                self.assertIn("acSim ac", source_box["netlist_text"])
                self.assertEqual(patches[-1][1]["operation"], "new_project")

                # 2. Re-seed stale Virtuoso metadata, then call load_rnl with a brand-new plain netlist
                source_box.update({
                    "ssh_target": "eda-old",
                    "remote_path": "/proj/old/sch.oa",
                    "support_files": {"stale.scs": "x"},
                    "rnl_applied": True,
                    "maestro_applied": True,
                    "maestro_config": {"simulator": "spectre"},
                    "cell_name": "old_amp",
                    "file_name": "old_amp.scs",
                    "project_name": "OLD_VIRTUOSO",
                })
                loaded_plain = disp.dispatch("chipdock_workbench", {
                    "operation": "load_rnl",
                    "arguments": {
                        "netlist_text": "// fresh\nsimulator lang=spectre\nR1 (in out) resistor r=1k\n",
                        "cell_name": "brand_new_rc",
                        "file_name": "brand_new_rc.scs",
                    },
                })
                self.assertTrue(loaded_plain["fresh_project"])
                self.assertFalse(loaded_plain["rnl_applied"])
                self.assertFalse(loaded_plain["auto_layout_expected"])
                self.assertTrue(loaded_plain["iteration_draft"])
                self.assertIsNone(source_box["ssh_target"])
                self.assertEqual(source_box["support_files"], {})
                self.assertFalse(source_box["maestro_applied"])

                # 3. Auto-generated chipdock-autolayout block is NOT mistaken for authored geometry,
                #    whereas explicit @PLACE geometry IS detected as authored.
                gen_only = disp.dispatch("chipdock_workbench", {
                    "operation": "load_rnl",
                    "arguments": {
                        "netlist_text": "// @RNL(author=\"chipdock-autolayout\") {\n//   &\"out\" @ROUTE\n// }\nR1 (in out) resistor r=1k\n",
                        "cell_name": "brand_new_rc",
                    },
                })
                self.assertFalse(gen_only["rnl_applied"])
                authored = disp.dispatch("chipdock_workbench", {
                    "operation": "load_rnl",
                    "arguments": {
                        "netlist_text": "// @RNL {\n//   #R1 @PLACE(0 0)\n// }\nR1 (in out) resistor r=1k\n",
                        "cell_name": "brand_new_rc",
                    },
                })
                self.assertTrue(authored["rnl_applied"])

                # 4. Synchronous render_receipt wait when a live browser client has reported status
                with status_box["cond"]:
                    status_box["client_seen"] = True

                def fake_browser_post():
                    time.sleep(0.05)
                    rec = validate_chipdock_schematic_status({
                        "schema": "chipdock.schematic-status.v1",
                        "status": "ready",
                        "revision": len(patches) + 1,
                        "file_name": "sync_test.scs",
                        "project_name": "SyncProj",
                        "cell_name": "sync_test",
                        "layout_mode": "autolayout",
                        "auto_layout_applied": True,
                        "stats": {"levels": 1, "instances": 3, "placed_instances": 3, "unplaced_instances": 0},
                        "diagnostics": [],
                    })
                    with status_box["cond"]:
                        status_box["seq"] += 1
                        rec["reported_seq"] = status_box["seq"]
                        status_box["status"] = rec
                        status_box["cond"].notify_all()

                t = threading.Thread(target=fake_browser_post, daemon=True)
                t.start()
                with_receipt = disp.dispatch("chipdock_workbench", {
                    "operation": "new_project",
                    "arguments": {
                        "project_name": "SyncProj",
                        "cell_name": "sync_test",
                        "template": "rc",
                        "wait_seconds": 2.0,
                    },
                })
                t.join(timeout=2.0)
                self.assertTrue(with_receipt["receipt_received"])
                self.assertFalse(with_receipt["render_verified"])  # browser supplied no source hash
                self.assertEqual(with_receipt["render_receipt"]["status"], "ready")
                self.assertEqual(with_receipt["render_receipt"]["stats"]["placed_instances"], 3)

                # read_state includes latest schematic_status
                st = disp.dispatch("chipdock_workbench", {"operation": "read_state", "arguments": {}})
                self.assertEqual(st["schematic_status"]["cell_name"], "sync_test")
                self.assertEqual(st["schematic_status"]["error_count"], 0)
            finally:
                ctrl.close()

            # 5. Live HTTP endpoint GET/POST /api/chipdock/schematic-status
            http_ctrl = Controller(root / "http_srv", agent_mode="standalone")
            srv = make_server(http_ctrl, port=0)
            th = threading.Thread(target=srv.serve_forever, daemon=True)
            th.start()
            try:
                port = srv.server_address[1]
                base = f"http://127.0.0.1:{port}"
                with urlopen(f"{base}/api/state", timeout=5) as resp:
                    csrf = json.loads(resp.read().decode("utf-8"))["csrf_token"]

                def req(method, path, body=None):
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                    headers = {"Origin": base, "X-SpiceOwl-Token": csrf}
                    data = None
                    if body is not None:
                        headers["Content-Type"] = "application/json"
                        data = json.dumps(body).encode("utf-8")
                    conn.request(method, path, body=data, headers=headers)
                    resp = conn.getresponse()
                    raw = resp.read().decode("utf-8")
                    conn.close()
                    return resp.status, json.loads(raw)

                st_code, empty_res = req("GET", "/api/chipdock/schematic-status")
                self.assertEqual(st_code, 200)
                self.assertFalse(empty_res["active"])

                st_code, post_res = req("POST", "/api/chipdock/schematic-status", {
                    "schema": "chipdock.schematic-status.v1",
                    "status": "error",
                    "revision": 2,
                    "file_name": "bad.scs",
                    "error_count": 1,
                    "diagnostics": [{"severity": "error", "line": 4, "message": "unexpected token"}],
                })
                self.assertEqual(st_code, 200)
                self.assertTrue(post_res["ok"])
                self.assertEqual(post_res["status"]["reported_seq"], 1)
                self.assertEqual(post_res["status"]["error_count"], 1)

                st_code, get_res = req("GET", "/api/chipdock/schematic-status")
                self.assertEqual(st_code, 200)
                self.assertTrue(get_res["active"])
                self.assertEqual(get_res["status"]["diagnostics"][0]["line"], 4)

                # 6. Panels field round-trips through /api/chipdock/schematic-status
                st_code, panel_post = req("POST", "/api/chipdock/schematic-status", {
                    "schema": "chipdock.schematic-status.v1",
                    "status": "ready",
                    "revision": 3,
                    "file_name": "cell_1.scs",
                    "panels": {
                        "open": ["ai", "schematic"],
                        "visible": ["ai", "schematic"],
                        "closed": ["simulation", "waveforms", "veriloga", "versions"],
                        "active": "schematic",
                        "maximized": None,
                        "floating": [],
                    },
                })
                self.assertEqual(st_code, 200)
                self.assertEqual(panel_post["status"]["panels"]["open"], ["ai", "schematic"])
                self.assertEqual(panel_post["status"]["panels"]["active"], "schematic")
            finally:
                srv.shutdown()
                srv.server_close()
                http_ctrl.close()

    def test_chipdock_manage_panels_orchestration_and_guardrails(self):
        import threading
        import time
        from spiceowl.direct import DirectExecutionManager
        from spiceowl.domain.common import DomainError
        from spiceowl.standalone_agent import build_standalone_dispatcher, validate_chipdock_schematic_status

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ctrl = Controller(root, agent_mode="standalone")
            try:
                dm = DirectExecutionManager(root, hosts=ctrl.hosts)
                patches: list[tuple[str, dict]] = []
                status_box = {"cond": threading.Condition(), "seq": 0, "status": None, "client_seen": False}

                def sink(kind: str, payload: dict) -> int:
                    patches.append((kind, payload))
                    return len(patches)

                disp = build_standalone_dispatcher(
                    ctrl,
                    direct_manager=dm,
                    ui_patch_sink=sink,
                    chipdock_status_box=status_box,
                )

                # Zero approval policy for manage_panels
                self.assertEqual(
                    disp.policy("chipdock_workbench", {"operation": "manage_panels", "arguments": {"preset": "schematic"}}),
                    "read",
                )

                # Guardrail: closing AI without allow_close_ai=True is rejected
                with self.assertRaises(DomainError):
                    disp.dispatch("chipdock_workbench", {
                        "operation": "manage_panels",
                        "arguments": {"close": ["ai"]},
                    })

                # Explicit allow_close_ai=True succeeds when user explicitly asks
                closed_ai = disp.dispatch("chipdock_workbench", {
                    "operation": "manage_panels",
                    "arguments": {"close": ["ai"], "allow_close_ai": True},
                })
                self.assertTrue(closed_ai["applied"])
                self.assertEqual(patches[-1][1]["close"], ["ai"])
                self.assertTrue(patches[-1][1]["allow_close_ai"])

                # Stage preset + spiceowl_page + synchronous panels receipt
                with status_box["cond"]:
                    status_box["client_seen"] = True

                def fake_panel_ack():
                    time.sleep(0.04)
                    rec = validate_chipdock_schematic_status({
                        "schema": "chipdock.schematic-status.v1",
                        "status": "ready",
                        "revision": len(patches) + 1,
                        "panels": {
                            "open": ["schematic", "waveforms", "ai"],
                            "visible": ["schematic", "waveforms", "ai"],
                            "closed": ["simulation", "veriloga", "versions"],
                            "active": "waveforms",
                            "maximized": None,
                            "floating": [],
                        },
                    })
                    with status_box["cond"]:
                        status_box["seq"] += 1
                        status_box["status"] = rec
                        status_box["cond"].notify_all()

                th = threading.Thread(target=fake_panel_ack, daemon=True)
                th.start()
                staged = disp.dispatch("chipdock_workbench", {
                    "operation": "manage_panels",
                    "arguments": {
                        "preset": "analyze",
                        "open": ["schematic", "waveforms"],
                        "close": ["simulation"],
                        "focus": "waveforms",
                    },
                })
                th.join(timeout=2.0)
                self.assertTrue(staged["applied"])
                self.assertEqual(staged["preset"], "analyze")
                self.assertEqual(staged["panels"]["open"], ["schematic", "waveforms", "ai"])
                self.assertEqual(staged["panels"]["closed"], ["simulation", "veriloga", "versions"])

                # read_state exposes top-level panels snapshot
                st = disp.dispatch("chipdock_workbench", {"operation": "read_state", "arguments": {}})
                self.assertEqual(st["panels"]["active"], "waveforms")

                # Empty or invalid preset rejected
                with self.assertRaises(DomainError):
                    disp.dispatch("chipdock_workbench", {"operation": "manage_panels", "arguments": {}})
                with self.assertRaises(DomainError):
                    disp.dispatch("chipdock_workbench", {"operation": "manage_panels", "arguments": {"preset": "unknown"}})
            finally:
                ctrl.close()
