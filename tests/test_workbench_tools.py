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

                source_box.update(cell_name="tb_const_gain_amplifier", file_name="tb.scs",
                                  netlist_text="simulator lang=spectre\nR1 (in out) resistor r=1k\n")
                entry_box["entry"] = dict(source_box)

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

            finally:
                ctrl.close()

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
