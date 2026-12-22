"""Tests for Circuit VCS, Milestone PRs, Instant Rollback, Testbench-as-CI, Agent tools, and HTTP routes."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import threading
import unittest
from urllib.request import Request, urlopen

from spiceowl.circuit_vcs import (
    CircuitVcsStore,
    compute_unified_diff,
    evaluate_tb_specs,
    generate_github_actions_yaml,
    parse_engineering_value,
)
from spiceowl.service import Controller
from spiceowl.skills import BUILTIN_SKILLS, get_skill
from spiceowl.standalone_agent import build_standalone_dispatcher
from spiceowl.web.server import make_server


_NETLIST_V1 = """// @RNL schema=1.0
simulator lang=spectre
parameters VDD=1.8 VCM=0.9 CL=1p IBIAS=15u W1=6u L1=0.5u W3=6u L3=0.5u W5=12u WB=6u L5=0.5u
model nmos_180 mos1 type=n
M1 (voutn vinp vtail 0) nmos_180 w=W1 l=L1
M2 (vout vinn vtail 0) nmos_180 w=W1 l=L1
dcOp dc
stbSim stb start=10 stop=1G dec=20
"""

_NETLIST_V2 = """// @RNL schema=1.0
simulator lang=spectre
parameters VDD=1.8 VCM=0.9 CL=1p IBIAS=30u W1=20u L1=0.8u W3=14u L3=0.8u W5=24u WB=12u L5=0.8u
model nmos_180 mos1 type=n
M1 (voutn vinp vtail 0) nmos_180 w=W1 l=L1
M2 (vout vinn vtail 0) nmos_180 w=W1 l=L1
dcOp dc
stbSim stb start=10 stop=1G dec=20
"""


def _http_json(url: str, *, method: str = "GET", payload: dict | None = None, token: str = "") -> tuple[int, dict]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if token:
        headers["X-SpiceOwl-Token"] = token
    req = Request(url, data=data, headers=headers, method=method)
    with urlopen(req, timeout=5) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


class CircuitVcsUnitTests(unittest.TestCase):
    def test_parse_engineering_value_and_unit_scaling(self) -> None:
        v_mhz, fam1 = parse_engineering_value("80.1 MHz", "MHz")
        v_khz, fam2 = parse_engineering_value("80100 kHz", "MHz")
        self.assertEqual(fam1, "hz")
        self.assertEqual(fam2, "hz")
        self.assertAlmostEqual(v_mhz or 0.0, v_khz or 0.0, places=3)

        v_ua, fam_a1 = parse_engineering_value("527 uA", "mA")
        v_ma, fam_a2 = parse_engineering_value("0.527 mA", "mA")
        self.assertEqual(fam_a1, "a")
        self.assertEqual(fam_a2, "a")
        self.assertAlmostEqual(v_ua or 0.0, v_ma or 0.0, places=9)

        v_deg, fam_d = parse_engineering_value("79.8°", "deg")
        self.assertEqual(fam_d, "deg")
        self.assertAlmostEqual(v_deg or 0.0, 79.8, places=6)

    def test_evaluate_tb_specs_pass_fail_missing_and_aliases(self) -> None:
        specs = [
            {"metric": "A0", "label": "低频增益", "op": ">=", "target": 45, "unit": "dB"},
            {"metric": "UGBW", "label": "单位增益带宽", "op": ">=", "target": 60, "unit": "MHz"},
            {"metric": "PM", "label": "相位裕度", "op": ">=", "target": 60, "unit": "deg"},
            {"metric": "Iq", "label": "静态电流", "op": "<=", "target": 120, "unit": "uA"},
            {"metric": "Vout_cm", "label": "输出共模", "op": "between", "target": 0.85, "target_max": 0.95, "unit": "V"},
        ]
        # Pass case (using alias GBW -> UGBW and Idd -> Iq)
        verdict = evaluate_tb_specs(
            specs,
            {
                "A0": "48.1 dB",
                "GBW": "80.1 MHz",
                "PM": "79.8°",
                "Idd": "0.092 mA",
                "Vout_cm": "0.90 V",
            },
        )
        self.assertEqual(verdict["status"], "passed")
        self.assertTrue(verdict["passed"])
        self.assertEqual(verdict["passed_count"], 5)
        self.assertEqual(verdict["failed_count"], 0)

        # Fail + missing case
        verdict_bad = evaluate_tb_specs(
            specs,
            {"A0": "42.5 dB", "GBW": "42.4 MHz", "PM": "87.8°"},
        )
        self.assertEqual(verdict_bad["status"], "failed")
        self.assertFalse(verdict_bad["passed"])
        self.assertEqual(verdict_bad["passed_count"], 1)
        self.assertEqual(verdict_bad["failed_count"], 2)
        self.assertEqual(verdict_bad["missing_count"], 2)

    def test_generate_github_actions_yaml(self) -> None:
        yml_spectre = generate_github_actions_yaml({
            "name": "5T-OTA CI",
            "tb_cell": "ota5t_tb",
            "tb_file": "ota5t_tb.scs",
            "simulator": "spectre",
            "corners": ["TT", "SS", "FF"],
            "analyses": ["dcOp", "stb", "tran"],
            "specs": [{"metric": "A0", "op": ">=", "target": 45, "unit": "dB"}],
        })
        self.assertIn("runs-on: self-hosted", yml_spectre)
        self.assertIn("corner: [TT, SS, FF]", yml_spectre)
        self.assertIn("spectre +escchars", yml_spectre)

        yml_ngspice = generate_github_actions_yaml({
            "name": "5T-OTA ngspice CI",
            "tb_cell": "ota5t_tb",
            "tb_file": "five-t-ota.scs",
            "simulator": "ngspice",
            "corners": ["TT"],
            "specs": [],
        })
        self.assertIn("runs-on: ubuntu-latest", yml_ngspice)
        self.assertIn("ngspice -b five-t-ota.scs", yml_ngspice)

    def test_store_lifecycle_pr_ci_rollback_and_lib_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = CircuitVcsStore(Path(td) / "circuit_vcs")

            # Same basename in separate directories, only a shared child changes.
            deps = {f'cell{i}/device.scs': f'// cell {i}\n' for i in range(50)}
            first = store.save_snapshot('blocks', 'tb', netlist_text=_NETLIST_V1, support_files=deps, file_name='tb.scs')
            deps['cell49/device.scs'] = '// updated\n'
            second = store.save_snapshot('blocks', 'tb', netlist_text=_NETLIST_V1, support_files=deps, file_name='tb.scs')
            r1, r2 = second['state']['revisions']
            self.assertEqual(r1['source_sha256'], r2['source_sha256'])
            self.assertNotEqual(r1['design_sha256'], r2['design_sha256'])
            self.assertEqual(r2['changed_files'], ['cell49/device.scs'])
            self.assertIn('cell49/device.scs', r2['diff'])
            restored = store.rollback('blocks', 'tb', r1['rev_id'])['restored']
            self.assertEqual(restored['support_files']['cell49/device.scs'], '// cell 49\n')

            # Configure Testbench CI first
            ci_out = store.save_tb_ci(
                "lib_analog",
                "five_t_ota",
                name="5T-OTA 回归 CI",
                enabled=True,
                tb_cell="five_t_ota_tb",
                tb_file="five-t-ota.scs",
                tb_netlist=_NETLIST_V1,
                simulator="ngspice",
                analyses=["dcOp", "stb"],
                corners=["TT", "SS"],
                specs=[
                    {"metric": "A0", "label": "低频增益", "op": ">=", "target": 45, "unit": "dB"},
                    {"metric": "GBW", "label": "带宽", "op": ">=", "target": 60, "unit": "MHz"},
                    {"metric": "PM", "label": "相位裕度", "op": ">=", "target": 60, "unit": "deg"},
                ],
                lib_label="基础电路",
                cell_label="5T-OTA",
            )
            self.assertEqual(ci_out["ci_suite"]["simulator"], "ngspice")
            self.assertIn("github_actions_yaml", ci_out["ci_suite"])

            # PR #1 (v1) - fails A0 & GBW against TB CI
            pr1 = store.submit_pr(
                "lib_analog",
                "five_t_ota",
                title="建立对称五管 OTA 初始拓扑与偏置镜 (v1)",
                version="v1",
                labels=["v1", "baseline"],
                circuit_changes="W1=6u L1=0.5u IBIAS=15u",
                metrics={"A0": "42.5 dB", "GBW": "42.4 MHz", "PM": "87.8°"},
                file_name="five-t-ota.scs",
                netlist_text=_NETLIST_V1,
                actor="ai",
            )
            self.assertEqual(pr1["pull_request"]["pr_number"], 1)
            self.assertEqual(pr1["pull_request"]["ci_status"], "failed")
            self.assertEqual(pr1["pull_request"]["ci_summary"], "1/3")
            self.assertIn("v1", pr1["pull_request"]["labels"])

            # PR #2 (v2) - passes all specs & produces real unified diff
            pr2 = store.submit_pr(
                "lib_analog",
                "five_t_ota",
                title="放大沟道长度 L 提升 ro 并增大 W1/IBIAS 拉高 GBW (v2)",
                version="v2",
                reason_unmet="v1 A0=42.5 dB < 45 dB, GBW=42.4 MHz < 60 MHz",
                circuit_changes="W1: 6u->20u, L1: 0.5u->0.8u, IBIAS: 15u->30u",
                metrics={"A0": "48.1 dB", "GBW": "80.1 MHz", "PM": "79.8°"},
                file_name="five-t-ota.scs",
                netlist_text=_NETLIST_V2,
                actor="ai",
            )
            self.assertEqual(pr2["pull_request"]["pr_number"], 2)
            self.assertEqual(pr2["pull_request"]["ci_status"], "passed")
            self.assertEqual(pr2["pull_request"]["ci_summary"], "3/3")
            self.assertGreater(pr2["pull_request"]["added"], 0)
            self.assertIn("-parameters VDD=1.8", pr2["pull_request"]["diff"])
            self.assertIn("+parameters VDD=1.8", pr2["pull_request"]["diff"])

            # Merge PR #2
            merged = store.update_pr_status("lib_analog", "five_t_ota", 2, "merged")
            self.assertEqual(merged["pull_request"]["status"], "merged")

            # Non-destructive rollback to v1 by version label
            rb1 = store.rollback("lib_analog", "five_t_ota", "v1", reason="回退验证 v1", actor="ai")
            self.assertEqual(rb1["restored"]["text"], _NETLIST_V1)
            self.assertEqual(rb1["target_revision"]["version"], "v1")
            self.assertEqual(rb1["rollback_revision"]["version"], "rb-v1")
            self.assertEqual(len(rb1["state"]["revisions"]), 3)

            # Rollback by PR reference ("pr#2")
            rb2 = store.rollback("lib_analog", "five_t_ota", "pr#2", reason="恢复到 PR #2", actor="user")
            self.assertEqual(rb2["restored"]["text"], _NETLIST_V2)
            self.assertEqual(len(rb2["state"]["revisions"]), 4)

            # Another library is cleanly isolated
            other_state = store.get_state("lib_other", "five_t_ota")
            self.assertEqual(other_state["revisions"], [])
            self.assertEqual(other_state["pull_requests"], [])
            self.assertIsNone(other_state["ci_suite"])

            # Persistence across fresh store instance
            reloaded = CircuitVcsStore(Path(td) / "circuit_vcs")
            st = reloaded.get_state("lib_analog", "five_t_ota")
            self.assertEqual(len(st["revisions"]), 4)
            self.assertEqual(len(st["pull_requests"]), 2)
            self.assertEqual(st["pull_requests"][1]["status"], "merged")


class CircuitVcsAgentAndHttpTests(unittest.TestCase):
    def test_dispatcher_vcs_tools_and_rollback_patch(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ctrl = Controller(Path(td), agent_mode="standalone")
            try:
                vcs_store = CircuitVcsStore(Path(td) / "circuit_vcs")
                patches: list[tuple[str, dict]] = []

                def sink(kind: str, payload: dict) -> int:
                    patches.append((kind, payload))
                    return len(patches)

                dispatcher = build_standalone_dispatcher(
                    ctrl,
                    ui_patch_sink=sink,
                    vcs_store=vcs_store,
                )
                # Ensure all 5 new VCS ops are zero-approval ('read' policy)
                for op in ("submit_pr", "list_versions", "rollback_version", "save_tb_ci", "run_tb_ci"):
                    self.assertEqual(
                        dispatcher.policy("chipdock_workbench", {"operation": op, "arguments": {}}),
                        "read",
                    )

                # Load v1 circuit via load_rnl to seed active project
                dispatcher.dispatch(
                    "chipdock_workbench",
                    {
                        "operation": "new_project",
                        "arguments": {
                            "project_name": "ota_demo_lib",
                            "cell_name": "ota5t",
                            "file_name": "ota5t.scs",
                            "netlist_text": _NETLIST_V1,
                        },
                    },
                )

                # 1. Save Testbench CI
                ci_res = dispatcher.dispatch(
                    "chipdock_workbench",
                    {
                        "operation": "save_tb_ci",
                        "arguments": {
                            "name": "OTA 5T CI",
                            "simulator": "spectre",
                            "corners": ["TT", "SS", "FF"],
                            "specs": [
                                {"metric": "A0", "op": ">=", "target": 45, "unit": "dB"},
                                {"metric": "GBW", "op": ">=", "target": 60, "unit": "MHz"},
                            ],
                        },
                    },
                )
                self.assertTrue(ci_res["applied"])
                self.assertEqual(len(ci_res["ci_suite"]["specs"]), 2)
                self.assertEqual(patches[-1][1]["operation"], "vcs_updated")

                # 2. log_milestone with submit_pr=True reuses milestone description
                m1 = dispatcher.dispatch(
                    "chipdock_workbench",
                    {
                        "operation": "log_milestone",
                        "arguments": {
                            "version": "v1",
                            "title": "初始对称 5T-OTA 基线",
                            "status": "fail",
                            "circuit_changes": "W1=6u L1=0.5u IBIAS=15u",
                            "metrics": {"A0": "42.5 dB", "GBW": "42.4 MHz"},
                            "submit_pr": True,
                        },
                    },
                )
                self.assertTrue(m1["applied"])
                self.assertIn("pull_request", m1)
                self.assertEqual(m1["pull_request"]["pr_number"], 1)
                self.assertEqual(m1["pull_request"]["ci_status"], "failed")

                # 3. Direct submit_pr for v2 with updated netlist
                pr2 = dispatcher.dispatch(
                    "chipdock_workbench",
                    {
                        "operation": "submit_pr",
                        "arguments": {
                            "version": "v2",
                            "title": "拉大 L 与电流后全部达标",
                            "reason_unmet": "v1 增益与带宽不足",
                            "circuit_changes": "W1->20u, L1->0.8u, IBIAS->30u",
                            "metrics": {"A0": "48.1 dB", "GBW": "80.1 MHz"},
                            "netlist_text": _NETLIST_V2,
                        },
                    },
                )
                self.assertTrue(pr2["applied"])
                self.assertEqual(pr2["pull_request"]["pr_number"], 2)
                self.assertEqual(pr2["pull_request"]["ci_status"], "passed")

                # 4. list_versions returns both revisions + PRs + CI
                listing = dispatcher.dispatch(
                    "chipdock_workbench",
                    {"operation": "list_versions", "arguments": {}},
                )
                self.assertEqual(len(listing["revisions"]), 2)
                self.assertEqual(len(listing["pull_requests"]), 2)
                self.assertTrue(listing["ci_suite"]["enabled"])

                # 5. run_tb_ci evaluates explicitly passed corner metrics
                ci_run = dispatcher.dispatch(
                    "chipdock_workbench",
                    {
                        "operation": "run_tb_ci",
                        "arguments": {
                            "corner": "SS",
                            "pr_number": 2,
                            "metrics": {"A0": "49.0 dB", "GBW": "74.5 MHz"},
                        },
                    },
                )
                self.assertTrue(ci_run["applied"])
                self.assertEqual(ci_run["ci_run"]["status"], "unverified")
                self.assertEqual(ci_run["ci_run"]["corner"], "SS")

                # 6. rollback_version restores v1 & emits rollback_version UI patch with payload
                rb = dispatcher.dispatch(
                    "chipdock_workbench",
                    {
                        "operation": "rollback_version",
                        "arguments": {"target": "v1", "reason": "按用户指令回档测试"},
                    },
                )
                self.assertTrue(rb["applied"])
                self.assertEqual(rb["restored_version"], "v1")
                self.assertEqual(rb["rollback_revision"]["version"], "rb-v1")
                rb_patch = next(p for k, p in reversed(patches) if k == "chipdock_action" and p.get("operation") == "rollback_version")
                self.assertEqual(rb_patch["payload"]["text"], _NETLIST_V1)
            finally:
                ctrl.close()

    def test_http_vcs_endpoints_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ctrl = Controller(Path(td), agent_mode="standalone")
            server = make_server(ctrl, port=0, enable_direct_exec=True)
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            base = f"http://127.0.0.1:{server.server_port}"
            try:
                _, api_state = _http_json(f"{base}/api/state")
                tok = str(api_state.get("csrf_token") or "")
                self.assertTrue(tok)

                st_code, state0 = _http_json(f"{base}/api/chipdock/vcs/state?lib_key=ota_lib&cell_key=ota5t")
                self.assertEqual(st_code, 200)
                self.assertEqual(state0["revisions"], [])

                # Save snapshot
                st_code, snap = _http_json(
                    f"{base}/api/chipdock/vcs/snapshot",
                    method="POST",
                    token=tok,
                    payload={
                        "lib_key": "ota_lib",
                        "cell_key": "ota5t",
                        "file_name": "ota5t.scs",
                        "netlist_text": _NETLIST_V1,
                        "title": "初始快照 v1",
                        "version": "v1",
                    },
                )
                self.assertEqual(st_code, 201)
                self.assertEqual(snap["revision"]["version"], "v1")

                # Save TB CI
                st_code, ci_saved = _http_json(
                    f"{base}/api/chipdock/vcs/ci/save",
                    method="POST",
                    token=tok,
                    payload={
                        "lib_key": "ota_lib",
                        "cell_key": "ota5t",
                        "name": "5T-OTA CI",
                        "simulator": "ngspice",
                        "tb_file": "ota5t.scs",
                        "tb_netlist": _NETLIST_V2,
                        "specs": [{"metric": "A0", "op": ">=", "target": 45, "unit": "dB"}],
                    },
                )
                self.assertEqual(st_code, 200)
                self.assertTrue(ci_saved["ci_suite"]["enabled"])

                # Submit PR
                st_code, pr_out = _http_json(
                    f"{base}/api/chipdock/vcs/pr",
                    method="POST",
                    token=tok,
                    payload={
                        "lib_key": "ota_lib",
                        "cell_key": "ota5t",
                        "version": "v2",
                        "title": "优化尺寸提升增益",
                        "metrics": {"A0": "48.1 dB"},
                        "file_name": "ota5t.scs",
                        "netlist_text": _NETLIST_V2,
                    },
                )
                self.assertEqual(st_code, 201)
                self.assertEqual(pr_out["pull_request"]["ci_status"], "passed")

                # Merge PR
                st_code, merged = _http_json(
                    f"{base}/api/chipdock/vcs/pr/status",
                    method="POST",
                    token=tok,
                    payload={"lib_key": "ota_lib", "cell_key": "ota5t", "pr_number": 1, "status": "merged"},
                )
                self.assertEqual(st_code, 200)
                self.assertEqual(merged["pull_request"]["status"], "merged")

                # Run TB CI
                st_code, ci_run = _http_json(
                    f"{base}/api/chipdock/vcs/ci/run",
                    method="POST",
                    token=tok,
                    payload={"lib_key": "ota_lib", "cell_key": "ota5t", "metrics": {"A0": "48.1 dB"}},
                )
                self.assertEqual(st_code, 200)
                self.assertEqual(ci_run["ci_run"]["status"], "passed")

                # Rollback to v1
                st_code, rb = _http_json(
                    f"{base}/api/chipdock/vcs/rollback",
                    method="POST",
                    token=tok,
                    payload={"lib_key": "ota_lib", "cell_key": "ota5t", "target": "v1", "reason": "恢复 v1"},
                )
                self.assertEqual(st_code, 200)
                self.assertEqual(rb["restored"]["text"], _NETLIST_V1)
                self.assertEqual(len(rb["state"]["revisions"]), 3)
            finally:
                server.shutdown()
                server.server_close()
                t.join(timeout=3)
                ctrl.close()

    def test_vcs_ci_skill_registered_and_synced(self) -> None:
        self.assertIn("spiceowl-circuit-vcs-ci", BUILTIN_SKILLS)
        sk = get_skill("spiceowl-circuit-vcs-ci")
        self.assertIn("save_tb_ci", sk["content"])
        self.assertIn("submit_pr", sk["content"])
        self.assertIn("rollback_version", sk["content"])
        self.assertEqual(compute_unified_diff("a.scs", "x\n", "y\n")["added"], 1)


if __name__ == "__main__":
    unittest.main()
