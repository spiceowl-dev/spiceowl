from __future__ import annotations
import http.client
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from urllib.request import urlopen
from spiceowl.service import Controller
from spiceowl.domain.common import DomainError
from spiceowl.onboarding.ssh_import import CIRCUITGIT_ENTRY_SCHEMA, FIND_SCHEMA, find_remote_library_targets, validate_circuitgit_entry
from spiceowl.web.server import make_server


class TestCircuitGitEntryContractAndHttp(unittest.TestCase):
    def test_validate_circuitgit_entry_accepts_valid_and_rejects_bad(self):
        valid = validate_circuitgit_entry({
            "schema": CIRCUITGIT_ENTRY_SCHEMA,
            "source": "circuitgit",
            "project_id": "pipetisar-real",
            "project_name": "1G 12-bit PIPE-TI-SAR ADC",
            "library_id": "pipetisar-real",
            "cell_id": "TB_PIPE_TOP",
            "entry_path": "TB_PIPE_TOP.scs",
            "netlist_text": "simulator lang=spectre\nR1 (in out) resistor r=1k\n",
            "support_files": {"sub/block.scs": "subckt b a\nends b\n"},
            "simulator": "spectre",
            "source_commit": "a" * 40,
            "return_url": "https://ainalog-dev.github.io/AInalog/",
        })
        self.assertEqual(valid["file_name"], "TB_PIPE_TOP.scs")
        self.assertEqual(list(valid["support_files"].keys()), ["sub/block.scs"])

        with self.assertRaises(DomainError):
            validate_circuitgit_entry({"netlist_text": ""})
        with self.assertRaises(DomainError):
            validate_circuitgit_entry({"netlist_text": "ok", "support_files": {"../escape.scs": "x"}})
        with self.assertRaises(DomainError):
            validate_circuitgit_entry({"netlist_text": "ok", "return_url": "javascript:alert(1)"})

    def test_http_endpoints_for_circuitgit_entry_and_support_files_prepare(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctrl = Controller(Path(tmp) / "store")
            srv = make_server(ctrl, port=0)
            thread = threading.Thread(target=srv.serve_forever, daemon=True)
            thread.start()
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

                st, data = req("GET", "/api/library/circuitgit-entry")
                self.assertEqual(st, 200)
                self.assertFalse(data["active"])

                st, data = req("POST", "/api/library/circuitgit-entry", {
                    "project_id": "demo-proj",
                    "cell_id": "inv_tb",
                    "model_bindings": {"nfet": {"kind": "pdk", "port_count": 4}},
                    "entry_path": "inv_tb.scs",
                    "netlist_text": "simulator lang=spectre\ninclude \"inv.scs\"\n",
                    "support_files": {"inv.scs": "subckt inv in out\nends inv\n"},
                    "simulator": "spectre",
                })
                self.assertEqual(st, 200)
                self.assertTrue(data["active"])
                self.assertEqual(data["entry"]["cell_id"], "inv_tb")

                st, data = req("GET", "/api/library/circuitgit-entry")
                self.assertEqual(st, 200)
                self.assertTrue(data["active"])
                self.assertEqual(data["entry"]["file_name"], "inv_tb.scs")
                self.assertEqual(srv.workspace_source_box["external_models"]["nfet"]["port_count"], 4)
                self.assertEqual(data["entry"]["model_bindings"], srv.workspace_source_box["external_models"])

                # Register a host and verify /api/direct/prepare forwards support_files
                st, _ = req("POST", "/api/hosts", {
                    "schema": "spiceowl.host.v1",
                    "host_id": "sim-node-a",
                    "label": "Sim Node A",
                    "ssh_target": "sim-node-a",
                    "expected_host": "sim-node-a",
                    "expected_user": "researcher",
                    "tools": [{"kind": "spectre", "executable": "/opt/cadence/bin/spectre"}],
                })
                self.assertEqual(st, 201)

                st, prep = req("POST", "/api/direct/prepare", {
                    "run_key": "cg-handoff-01",
                    "host_id": "sim-node-a",
                    "simulator": "spectre",
                    "netlist_text": 'simulator lang=spectre\ninclude "inv.scs"\n',
                    "support_files": {"inv.scs": "subckt inv in out\nends inv\n"},
                })
                self.assertEqual(st, 201)
                self.assertEqual(prep["run"]["run_id"], "cg-handoff-01")

                st, data = req("DELETE", "/api/library/circuitgit-entry")
                self.assertEqual(st, 200)
                self.assertFalse(data["active"])
            finally:
                srv.shutdown()
                srv.server_close()
                ctrl.close()

    def test_find_remote_library_targets_and_agent_ui_configure_tools(self):
        import os
        from spiceowl.standalone_agent import build_standalone_dispatcher

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            proj = root / "2026_pipeline"
            lib = proj / "research4"
            sch = lib / "tb_const_gain_amplifier" / "schematic"
            maestro = lib / "tb_const_gain_amplifier" / "maestro"
            sch.mkdir(parents=True)
            maestro.mkdir(parents=True)
            (proj / "cds.lib").write_text("DEFINE research4 ./research4\n", encoding="utf-8")
            (sch / "sch.oa").write_bytes(b"OA")
            (maestro / "maestro.sdb").write_text("<setupdb/>", encoding="utf-8")

            if os.name != "nt":
                def local_runner(argv, *, input=b"", capture_output=True, timeout=25):
                    return subprocess.run(["/bin/sh", "-s"], input=input, capture_output=capture_output, timeout=timeout)

                res = find_remote_library_targets(
                    "sim-node-a",
                    None,
                    query="2026_pipeline research4 tb_constant_gain_amplifier",
                    path=str(root),
                    runner=local_runner,
                )
                self.assertEqual(res["schema"], FIND_SCHEMA)
                self.assertGreaterEqual(len(res["matches"]), 1)
                top = res["matches"][0]
                self.assertEqual(top["kind"], "schematic")
                self.assertEqual(top["lib_name"], "research4")
                self.assertEqual(top["cell_name"], "tb_const_gain_amplifier")
                self.assertEqual(top["maestro_views"], ["maestro"])

            # Verify standalone agent tools have read policy (no approval popup) and emit UI patches
            ctrl = Controller(root / "state", agent_mode="standalone")
            try:
                ctrl.hosts.register({
                    "schema": "spiceowl.host.v1",
                    "host_id": "sim-node-a",
                    "label": "Sim Node A",
                    "ssh_target": "sim-node-a",
                    "expected_host": "sim-node-a",
                    "expected_user": "researcher",
                    "tools": [{"kind": "spectre", "executable": "/opt/cadence/bin/spectre"}],
                })
                emitted = []
                disp = build_standalone_dispatcher(
                    ctrl,
                    ui_patch_sink=lambda kind, payload: (emitted.append((kind, payload)), len(emitted))[1],
                )
                self.assertEqual(disp.policy("spiceowl_library_browse", {"query": "amp"}), "read")
                self.assertEqual(disp.policy("spiceowl_library_open", {"mode": "schematic", "remote_path": "/a/b"}), "read")
                self.assertEqual(disp.policy("spiceowl_ui_configure", {"cpus": 8}), "read")
                out = disp.dispatch("spiceowl_ui_configure", {"host_id": "sim-node-a", "cpus": 8, "memory_gib": 16})
                self.assertTrue(out["applied"])
                self.assertEqual(out["revision"], 1)
                self.assertEqual(emitted[0][0], "ui_configure")
                self.assertEqual(emitted[0][1]["cpus"], 8)
            finally:
                ctrl.close()

    def test_direct_run_organization_metadata_inference_and_grouping(self):
        from spiceowl.batch import DirectBatchManager
        from spiceowl.direct import DirectExecutionManager
        from spiceowl.service import Controller
        from spiceowl.standalone_agent import build_standalone_dispatcher

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ctrl = Controller(root / "state", agent_mode="standalone")
            try:
                ctrl.hosts.register({
                    "schema": "spiceowl.host.v1",
                    "host_id": "sim-node-a",
                    "label": "Sim Node A",
                    "ssh_target": "sim-node-a",
                    "expected_host": "sim-node-a",
                    "expected_user": "researcher",
                    "tools": [{"kind": "spectre", "executable": "/opt/cadence/bin/spectre"}],
                })
                dm = DirectExecutionManager(ctrl.store.directory, hosts=ctrl.hosts)
                bm = DirectBatchManager(ctrl.store.directory, dm)

                # 1. Legacy-style run without explicit metadata still infers Project/TB from Virtuoso header
                r_legacy = dm.prepare(
                    run_key="tb_amp-123456",
                    host_id="sim-node-a",
                    netlist_text="// Exported from Virtuoso schematic analog_lib/tb_const_amp (schematic)\nsimulator lang=spectre\nR0 (a 0) resistor r=1k\n",
                )
                self.assertEqual(r_legacy["organization"]["project"], "analog_lib")
                self.assertEqual(r_legacy["organization"]["testbench"], "tb_const_amp")
                self.assertEqual(r_legacy["organization"]["view"], "schematic")

                # Strip fields on disk to verify read()/list() fallback from plan.json
                run_json_path = dm.path("tb_amp-123456") / "run.json"
                raw = json.loads(run_json_path.read_text(encoding="utf-8"))
                for k in ("project_name", "library_name", "cell_name", "view_name", "organization"):
                    raw.pop(k, None)
                run_json_path.write_text(json.dumps(raw), encoding="utf-8")
                inferred = dm.read("tb_amp-123456")
                self.assertEqual(inferred["organization"]["project"], "analog_lib")
                self.assertEqual(inferred["organization"]["testbench"], "tb_const_amp")

                # 2. Batch runs are co-archived under batch:<batch_id> with Project & TB
                bm.prepare(
                    batch_id="amp-pvt-01",
                    title="Amp PVT Corners",
                    netlist_template="// Library name: analog_lib\n// Cell name: tb_const_amp\nsimulator lang=spectre\nR0 (a 0) resistor r=1k\n",
                    kind="pvt",
                    process_corners=["tt", "ss"],
                    voltages=[1.2],
                    temperatures=[27.0],
                    host_id="sim-node-a",
                )
                listed = dm.list(batch_map=bm.run_batch_map())
                batch_children = [r for r in listed if r["organization"]["batch_id"] == "amp-pvt-01"]
                self.assertEqual(len(batch_children), 2)
                self.assertEqual({r["organization"]["submission_group_id"] for r in batch_children}, {"batch:amp-pvt-01"})
                self.assertEqual({r["organization"]["project"] for r in batch_children}, {"analog_lib"})
                self.assertEqual({r["organization"]["testbench"] for r in batch_children}, {"tb_const_amp"})

                # 3. Multiple runs prepared by Agent in one turn share submission_group_id = turn:<turn_id>
                disp = build_standalone_dispatcher(ctrl, direct_manager=dm)
                ctx = {"turn_id": "turn-multi-99"}
                r_a1 = disp.dispatch("spiceowl_direct_control", {
                    "operation": "prepare",
                    "arguments": {
                        "run_key": "agent-tt-01",
                        "host_id": "sim-node-a",
                        "netlist_text": "simulator lang=spectre\nR0 (a 0) resistor r=1k\n",
                        "project_name": "adc_proj",
                        "cell_name": "tb_sar",
                    },
                }, context=ctx)
                r_a2 = disp.dispatch("spiceowl_direct_control", {
                    "operation": "prepare",
                    "arguments": {
                        "run_key": "agent-ff-02",
                        "host_id": "sim-node-a",
                        "netlist_text": "simulator lang=spectre\nR0 (a 0) resistor r=2k\n",
                        "project_name": "adc_proj",
                        "cell_name": "tb_sar",
                    },
                }, context=ctx)
                self.assertEqual(r_a1["organization"]["submission_group_id"], "turn:turn-multi-99")
                self.assertEqual(r_a2["organization"]["submission_group_id"], "turn:turn-multi-99")
                self.assertEqual(r_a1["organization"]["project"], "adc_proj")
                self.assertEqual(r_a2["organization"]["testbench"], "tb_sar")

                # 4. read_inputs returns frozen netlist & config; delete removes prepared runs and refuses active runs
                inputs = dm.read_inputs("agent-tt-01")
                self.assertIn("R0 (a 0) resistor r=1k", inputs["netlist_text"])
                self.assertEqual(inputs["organization"]["project"], "adc_proj")

                deleted = dm.delete("agent-tt-01")
                self.assertEqual(deleted, {"deleted": True, "run_id": "agent-tt-01"})
                self.assertFalse(dm.path("agent-tt-01").exists())

                # Simulate active dispatched run on disk: delete must fail closed
                active_json = dm.path("agent-ff-02") / "run.json"
                active_rec = json.loads(active_json.read_text(encoding="utf-8"))
                active_rec["dispatch_claimed"] = True
                active_rec["state"] = "running_observed"
                active_rec["remote_state"] = "running"
                active_rec["remote_directory"] = "/tmp/fake-remote-run"
                active_json.write_text(json.dumps(active_rec), encoding="utf-8")
                with self.assertRaises(DomainError) as ctx_err:
                    dm.delete("agent-ff-02")
                self.assertEqual(ctx_err.exception.code, "run_active_cannot_delete")

                # 5. Agent direct_control prepare validates cleanly (DomainError, never raw TypeError)
                # and accepts flat cpus/memory_gib + auto-reuses netlist from ui_configure/library_open
                with self.assertRaises(DomainError) as missing_err:
                    disp.dispatch("spiceowl_direct_control", {
                        "operation": "prepare",
                        "arguments": {"host_id": "sim-node-a", "simulator": "spectre"},
                    }, context={"turn_id": "turn-val-1"})
                self.assertEqual(missing_err.exception.code, "invalid_tool_arguments")

                disp.dispatch("spiceowl_ui_configure", {"netlist_text": "simulator lang=spectre\nR1 (a 0) resistor r=5k\n"})
                auto_run = disp.dispatch("spiceowl_direct_control", {
                    "operation": "prepare",
                    "arguments": {"host_id": "sim-node-a", "simulator": "spectre", "cpus": 4, "memory_gib": 16, "cell_name": "tb_auto"},
                }, context={"turn_id": "turn-auto-1"})
                self.assertTrue(auto_run["run_id"].startswith("tb_auto-"))
                self.assertEqual(auto_run["limits"]["cpu_count"], 4)
                self.assertEqual(auto_run["limits"]["memory_bytes"], 16 * 2**30)
            finally:
                ctrl.close()
