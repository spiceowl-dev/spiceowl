import http.client
import json
from pathlib import Path
import tempfile
import unittest

from spiceowl.local_library import LocalLibraryError, LocalLibraryManager, LocalLibraryWorkflow
from spiceowl.service import Controller
from spiceowl.web.server import make_server
from tests.support import git, seed_library_repo, start_server


class LocalLibraryUnitTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.data_dir = self.root / "data"
        self.repo_dir = self.root / "repo"
        self.data_dir.mkdir()
        self.head = seed_library_repo(self.repo_dir)
        self.wf = LocalLibraryWorkflow(self.repo_dir, self.data_dir)

    def tearDown(self):
        self.temp.cleanup()

    def test_full_crud_lifecycle_idempotency_and_guards(self):
        cap = self.wf.read("capability", {})
        self.assertTrue(cap["available"])
        self.assertIn("create_view", cap["operations"])
        for op in ("create_library", "create_cell", "clone_cell", "create_view", "delete_library", "delete_cell", "delete_view"):
            self.assertIn(op, cap["execute_operations"])
        for op in ("catalog", "read_file", "delete_preview"):
            self.assertIn(op, cap["read_operations"])

        # 1. Create library
        lib_args = {"library_id": "analog", "name": "Analog Blocks", "description": "Custom circuits", "base_commit": self.head}
        res_lib = self.wf.execute("create_library", lib_args, "key-lib-0001")
        self.assertEqual(res_lib["state"], "complete")
        self.assertEqual(res_lib["library_id"], "analog")
        head1 = res_lib["base_commit"]

        # Idempotent replay returns identical receipt without extra commit
        replay = self.wf.execute("create_library", lib_args, "key-lib-0001")
        self.assertEqual(replay, res_lib)
        self.assertEqual(self.wf.read("receipt", {"idempotency_key": "key-lib-0001"}), res_lib)

        # Same idempotency key with different args -> 409 conflict
        with self.assertRaises(LocalLibraryError) as conflict_ctx:
            self.wf.execute("create_library", {**lib_args, "name": "Changed"}, "key-lib-0001")
        self.assertEqual(conflict_ctx.exception.status, 409)

        # Stale base_commit -> 409 conflict
        with self.assertRaises(LocalLibraryError) as stale_ctx:
            self.wf.execute("create_cell", {"library_id": "analog", "cell_id": "ota", "base_commit": "0"*40}, "key-stale-0001")
        self.assertEqual(stale_ctx.exception.status, 409)

        # 2. Create cell (starter schematic + docs)
        res_cell = self.wf.execute(
            "create_cell",
            {"library_id": "analog", "cell_id": "ota_core", "name": "OTA Core", "kind": "circuit", "base_commit": head1},
            "key-cell-0001",
        )
        self.assertEqual(res_cell["state"], "complete")
        head2 = res_cell["base_commit"]

        # Read back starter schematic
        cat = self.wf.read("catalog", {})
        self.assertEqual(cat["base_commit"], head2)
        self.assertEqual(cat["libraries"][0]["cells"][0]["id"], "ota_core")
        scs_read = self.wf.read("read_file", {"library_id": "analog", "cell_id": "ota_core", "path": "lib/analog/ota_core/schematic/ota_core.scs"})
        starter = scs_read["text"]
        self.assertIn("subckt ota_core IN OUT VDD VSS", starter)
        self.assertEqual(starter.splitlines()[1],
                         '// @RNL(type="header") { @VERSION("0.4"); @USE-PACKAGE(name="rnl-std-all", version="0.4") }')
        self.assertIn('{%in::pin #"R0":1}', starter)
        self.assertIn('{#"R0":2 %out::pin}', starter)

        # 3. Create missing view types on ota_core (docs already exists from create_cell)
        head_cur = head2
        for idx, (vid, extra) in enumerate([
            ("symbol", {"label": "Block Symbol", "level": "ota_core"}),
            ("veriloga", {"label": "Behavior VA", "filename": "ota_behav.va"}),
            ("netlist", {"label": "Standalone Netlist"}),
            ("simulation", {"label": "AC Sim Config"}),
        ]):
            v_res = self.wf.execute(
                "create_view",
                {"library_id": "analog", "cell_id": "ota_core", "view_id": vid, "base_commit": head_cur, **extra},
                f"key-view-000{idx}",
            )
            self.assertEqual(v_res["state"], "complete")
            self.assertEqual(v_res["view_id"], vid)
            head_cur = v_res["base_commit"]
            if vid == "symbol":
                symbol = self.wf.read("read_file", {
                    "library_id": "analog", "cell_id": "ota_core", "path": v_res["entry"],
                })["text"]
                self.assertIn('@VERSION("0.4");', symbol)
                self.assertIn('@PACKAGE(name="ota_core_symbol", version="0.1");', symbol)
                self.assertIn('@USE-PACKAGE(name="rnl-std-basic", version="0.4")', symbol)
                for index, pin in enumerate(("in", "out", "vdd", "vss"), 1):
                    self.assertRegex(symbol, rf'%{pin} = \([^)]*\) @PIN\(terminal={index},')

        # Duplicate view (docs & veriloga) -> 409 conflict
        for dup_id, key in (("docs", "key-dup-docs1"), ("veriloga", "key-dup-va1")):
            with self.assertRaises(LocalLibraryError) as dup_view:
                self.wf.execute("create_view", {"library_id": "analog", "cell_id": "ota_core", "view_id": dup_id, "base_commit": head_cur}, key)
            self.assertEqual(dup_view.exception.status, 409)

        # Level on non-RNL view -> 400
        with self.assertRaises(LocalLibraryError) as bad_level:
            self.wf.execute("create_view", {"library_id": "analog", "cell_id": "ota_core", "view_id": "netlist", "level": "x", "base_commit": head_cur}, "key-bad-lvl1")
        self.assertEqual(bad_level.exception.status, 400)

        # 4. Clone cell
        clone_res = self.wf.execute(
            "clone_cell",
            {"source_library_id": "analog", "source_cell_id": "ota_core", "library_id": "analog", "cell_id": "ota_v2", "name": "OTA v2", "base_commit": head_cur},
            "key-clone-0001",
        )
        self.assertEqual(clone_res["state"], "complete")
        desc = self.wf.read("describe", {"library_id": "analog", "cell_id": "ota_v2"})
        self.assertEqual(len(desc["cell"]["views"]), 6)
        va_view = next(v for v in desc["cell"]["views"] if v["id"] == "veriloga")
        self.assertEqual(va_view["entry"], "lib/analog/ota_v2/veriloga/ota_behav.va")

        # 5. Security guards: secret rejection & path traversal
        with self.assertRaises(LocalLibraryError) as sec_ctx:
            self.wf.execute(
                "create_cell",
                {"library_id": "analog", "cell_id": "bad_secret", "base_commit": clone_res["base_commit"], "content": "// sk-1234567890abcdef1234567890abcdef\n"},
                "key-secret-0001",
            )
        self.assertEqual(sec_ctx.exception.status, 400)
        with self.assertRaises(LocalLibraryError) as path_ctx:
            self.wf.read("read_file", {"library_id": "analog", "cell_id": "ota_core", "path": "../outside.scs"})
        self.assertEqual(path_ctx.exception.status, 400)

        # Imported parents share the same child Cell, even across separate saves.
        head = clone_res["base_commit"]
        for parent in ("tb_a", "tb_b"):
            head = self.wf.execute("create_cell", {
                "library_id": "analog", "cell_id": parent, "base_commit": head,
                "content": 'include "cells/Amp.scs"\nX1 (a b) Amp\n',
                "support_files": {"cells/Amp.scs": "subckt Amp p n\nR1 (p n) resistor r=1k\nends Amp\n"}
            }, "import-cell-" + parent)["base_commit"]
            tree = self.wf.read("read_design", {"library_id":"analog", "cell_id":parent})
            self.assertIn("lib/analog/Amp/schematic/Amp.scs", tree["sources"])
            self.assertEqual(len(tree["sources"]), 2)

    def test_create_cell_splits_one_file_with_embedded_subcircuit_and_top_level_testbench(self):
        head = self.wf.execute(
            "create_library",
            {"library_id": "folded", "name": "Folded Cascode", "base_commit": self.head},
            "mix-lib-0001",
        )["base_commit"]
        mixed = (
            '// @RNL(type="header") { @VERSION("0.3") }\n'
            "simulator lang=spectre\n"
            "subckt folded_cell (inp inn out)\n"
            "R1 (inp out) resistor r=1k\n"
            "R2 (inn out) resistor r=2k\n"
            "ends folded_cell\n"
            "XDUT (inp inn out) folded_cell\n"
            "V1 (inp 0) vsource dc=1\n"
            "V2 (inn 0) vsource dc=0\n"
            "dcOp dc\n"
        )

        # The imported cell id matches the embedded definition, so the top-level TB gets its own cell id.
        result = self.wf.execute(
            "create_cell",
            {
                "library_id": "folded", "cell_id": "folded_cell", "name": "Folded Cell",
                "kind": "circuit", "base_commit": head, "content": mixed,
            },
            "mix-cell-same-0001",
        )
        self.assertEqual(result["state"], "complete")
        self.assertEqual(result["cell_id"], "folded_cell")
        self.assertEqual(result["testbench_cell_id"], "folded_cell_tb")
        self.assertEqual(result["entry"], "lib/folded/folded_cell/schematic/folded_cell.scs")
        cat = self.wf.read("catalog", {})
        cells = cat["libraries"][0]["cells"]
        self.assertEqual({c["id"] for c in cells}, {"folded_cell", "folded_cell_tb"})
        primary = self.wf.read("read_file", {
            "library_id": "folded", "cell_id": "folded_cell",
            "path": "lib/folded/folded_cell/schematic/folded_cell.scs",
        })["text"]
        tb = self.wf.read("read_file", {
            "library_id": "folded", "cell_id": "folded_cell_tb",
            "path": "lib/folded/folded_cell_tb/schematic/folded_cell_tb.scs",
        })["text"]
        self.assertIn("subckt folded_cell", primary)
        self.assertNotIn("XDUT", primary)
        self.assertNotIn("subckt folded_cell", tb)
        self.assertIn("XDUT", tb)
        self.assertIn("folded_cell.scs", tb)
        self.assertEqual(
            self.wf.read("describe", {"library_id": "folded", "cell_id": "folded_cell_tb"})["cell"]["kind"],
            "testbench",
        )

        # Both the standalone Cell and the generated TB must read cleanly through the strict Design path.
        cell_tree = self.wf.read("read_design", {"library_id": "folded", "cell_id": "folded_cell"})
        self.assertEqual(list(cell_tree["sources"]), ["lib/folded/folded_cell/schematic/folded_cell.scs"])
        tb_tree = self.wf.read("read_design", {"library_id": "folded", "cell_id": "folded_cell_tb"})
        self.assertEqual(len(tb_tree["sources"]), 2)
        self.assertIn("lib/folded/folded_cell/schematic/folded_cell.scs", tb_tree["sources"])

        # A caller supplied id different from the embedded Cell keeps that id as the TB and extracts the child.
        other = (
            "simulator lang=spectre\n"
            "subckt embedded_cell (a b)\n"
            "R1 (a b) resistor r=1k\n"
            "ends embedded_cell\n"
            "XDUT (a b) embedded_cell\n"
            "V1 (a 0) vsource dc=1\n"
        )
        head = self.wf.execute(
            "create_cell",
            {
                "library_id": "folded", "cell_id": "top_tb", "name": "Top TB",
                "kind": "testbench", "base_commit": result["base_commit"], "content": other,
            },
            "mix-cell-other-0001",
        )
        self.assertEqual(head["entry"], "lib/folded/top_tb/schematic/top_tb.scs")
        cat = self.wf.read("catalog", {})
        ids = {c["id"] for c in cat["libraries"][0]["cells"]}
        self.assertIn("embedded_cell", ids)
        self.assertIn("top_tb", ids)
        self.assertEqual(
            self.wf.read("describe", {"library_id": "folded", "cell_id": "top_tb"})["cell"]["kind"],
            "testbench",
        )
        top_tree = self.wf.read("read_design", {"library_id": "folded", "cell_id": "top_tb"})
        self.assertEqual(len(top_tree["sources"]), 2)
        self.assertIn("lib/folded/embedded_cell/schematic/embedded_cell.scs", top_tree["sources"])

        # Case-colliding cell/library ids must fail cleanly with 409 without wedging pending.json.
        with self.assertRaises(LocalLibraryError) as dup_lib:
            self.wf.execute("create_library", {"library_id": "FOLDED", "base_commit": head["base_commit"]}, "dup-lib-0001")
        self.assertEqual(dup_lib.exception.status, 409)
        with self.assertRaises(LocalLibraryError) as dup_cell:
            self.wf.execute("create_cell", {"library_id": "folded", "cell_id": "FOLDED_CELL", "base_commit": head["base_commit"]}, "dup-cell-0001")
        self.assertEqual(dup_cell.exception.status, 409)
        self.assertFalse((self.wf.journal / "pending.json").exists())

        # Mixed import with different cell_id casing + external support include must stay owned,
        # classify the extracted cell as circuit (not testbench), and pass check_library.
        bias_src = "simulator lang=spectre\nsubckt bias_gen (a b)\nR0 (a b) resistor r=10k\nends bias_gen\n"
        amp_mixed = (
            "simulator lang=spectre\n"
            'include "bias_gen.scs"\n'
            "subckt cascode_amp (inp out)\n"
            "I0 (inp out) bias_gen\n"
            "ends cascode_amp\n"
            "XDUT (inp out) cascode_amp\n"
            "V1 (inp 0) vsource dc=1\n"
        )
        res_case = self.wf.execute(
            "create_cell",
            {
                "library_id": "folded", "cell_id": "Cascode_Amp", "kind": "testbench",
                "base_commit": head["base_commit"], "content": amp_mixed,
                "support_files": {"bias_gen.scs": bias_src},
            },
            "mix-case-support-0001",
        )
        self.assertEqual(res_case["cell_id"], "cascode_amp")
        self.assertEqual(
            self.wf.read("describe", {"library_id": "folded", "cell_id": "cascode_amp"})["cell"]["kind"],
            "circuit",
        )
        amp_design = self.wf.read("read_design", {"library_id": "folded", "cell_id": "cascode_amp"})
        self.assertIsNotNone(amp_design["owners"].get("lib/folded/cascode_amp/schematic/cascode_amp.scs"))
        self.assertIn("lib/folded/bias_gen/schematic/bias_gen.scs", amp_design["sources"])
        check = self.wf.read("check_library", {})
        self.assertTrue(check["valid"], check["diagnostics"])
        self.assertEqual(check["diagnostics"], [])

        # agent_operation must forward direct_manager from LocalLibraryManager for run_tb_ci.
        from unittest.mock import patch
        from spiceowl.library_analysis import agent_operation
        mgr = LocalLibraryManager(self.data_dir)
        mgr.set_workspace(workspace_dir=str(self.repo_dir))
        sentinel = object()
        mgr.direct_manager = sentinel
        with patch.object(LocalLibraryWorkflow, "execute", return_value={"status": "ok"}) as mocked_exec:
            wf_resolved = mgr._resolve_workflow()
            ws = wf_resolved.read("workspace_status", {})
            agent_operation(mgr, "run_tb_ci", {
                "workspace_id": ws["workspace_id"], "branch": ws["branch"],
                "base_commit": ws["base_commit"], "workspace_revision": ws["workspace_revision"],
                "library_id": "folded", "cell_id": "cascode_amp_tb", "submit_sim": True, "host_id": "eda",
            })
            self.assertIs(wf_resolved.direct_manager, sentinel)
            mocked_exec.assert_called_once()

    def test_manager_auto_initializes_managed_workspace_and_binds_explicit_repo(self):
        mgr = LocalLibraryManager(self.data_dir)
        info = mgr.get_workspace_info()
        self.assertTrue(info["managed"])
        self.assertTrue((self.data_dir / "local-libraries" / "lib" / "catalog.json").is_file())
        cat = mgr.read("catalog", {})
        self.assertEqual(cat["libraries"], [])

        bound = mgr.set_workspace(workspace_dir=str(self.repo_dir))
        self.assertFalse(bound["managed"])
        self.assertEqual(Path(bound["workspace_dir"]), self.repo_dir.resolve())

        mgr2 = LocalLibraryManager(self.data_dir)
        self.assertEqual(Path(mgr2.get_workspace_info()["workspace_dir"]), self.repo_dir.resolve())

    def test_delete_view_cell_library_and_virtuoso_dependency_warnings(self):
        # Create two libraries: analog and top_lib
        h = self.wf.execute("create_library", {"library_id": "analog", "name": "Analog", "base_commit": self.head}, "del-lib-analog")["base_commit"]
        h = self.wf.execute("create_library", {"library_id": "top_lib", "name": "Top Lib", "base_commit": h}, "del-lib-top")["base_commit"]

        # Create sub_ota with schematic, veriloga, and netlist sharing the schematic .scs file
        h = self.wf.execute("create_cell", {"library_id": "analog", "cell_id": "sub_ota", "base_commit": h}, "del-cell-sub")["base_commit"]
        h = self.wf.execute(
            "create_view",
            {"library_id": "analog", "cell_id": "sub_ota", "view_id": "veriloga", "base_commit": h},
            "del-view-sub-va",
        )["base_commit"]

        # Inject a netlist view on sub_ota that shares schematic/sub_ota.scs (like cmos-inverter)
        manifest_path = self.repo_dir / "lib" / "analog" / "library.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        sub_cell = next(c for c in manifest["cells"] if c["id"] == "sub_ota")
        shared_scs = "lib/analog/sub_ota/schematic/sub_ota.scs"
        sub_cell["views"].append({"id": "netlist", "label": "Netlist", "kind": "spectre", "entry": shared_scs, "files": [shared_scs]})
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        git(["git", "-C", str(self.repo_dir), "add", "--", "lib/analog/library.json"], check=True, capture_output=True)
        git(
            ["git", "-C", str(self.repo_dir), "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-m", "Add shared netlist view"],
            check=True, capture_output=True,
        )
        h = git(["git", "-C", str(self.repo_dir), "rev-parse", "HEAD"], text=True, check=True, capture_output=True).stdout.strip()

        # Create analog/amp_top referencing sub_ota via include + subckt instance
        amp_scs = (
            "simulator lang=spectre\n"
            'include "../../sub_ota/schematic/sub_ota.scs"\n'
            "subckt amp_top IN OUT VDD VSS\n"
            "    X0 (IN OUT VDD VSS) sub_ota\n"
            "ends amp_top\n"
        )
        h = self.wf.execute(
            "create_cell",
            {"library_id": "analog", "cell_id": "amp_top", "content": amp_scs, "base_commit": h},
            "del-cell-amp",
        )["base_commit"]

        # Create top_lib/chip_tb referencing lib/analog/sub_ota/schematic/sub_ota.scs in its manifest
        h = self.wf.execute("create_cell", {"library_id": "top_lib", "cell_id": "chip_tb", "base_commit": h}, "del-cell-tb")["base_commit"]
        top_manifest_path = self.repo_dir / "lib" / "top_lib" / "library.json"
        top_manifest = json.loads(top_manifest_path.read_text(encoding="utf-8"))
        top_manifest["cells"][0]["views"][0]["files"].append(shared_scs)
        top_manifest_path.write_text(json.dumps(top_manifest, indent=2) + "\n", encoding="utf-8")
        git(["git", "-C", str(self.repo_dir), "add", "--", "lib/top_lib/library.json"], check=True, capture_output=True)
        git(
            ["git", "-C", str(self.repo_dir), "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-m", "Add cross-lib manifest ref"],
            check=True, capture_output=True,
        )
        h = git(["git", "-C", str(self.repo_dir), "rev-parse", "HEAD"], text=True, check=True, capture_output=True).stdout.strip()

        # Preview delete on cell sub_ota -> detects amp_top (include + subckt) and chip_tb (manifest_file)
        prev_cell = self.wf.read("delete_preview", {"scope": "cell", "library_id": "analog", "cell_id": "sub_ota"})
        self.assertGreaterEqual(prev_cell["total_dependents"], 2)
        dep_by_id = {(d["library_id"], d["cell_id"]): d for d in prev_cell["dependents"]}
        self.assertIn(("analog", "amp_top"), dep_by_id)
        self.assertIn("netlist_include", dep_by_id[("analog", "amp_top")]["reasons"])
        self.assertIn("subckt_instance", dep_by_id[("analog", "amp_top")]["reasons"])
        self.assertIn(("top_lib", "chip_tb"), dep_by_id)
        self.assertIn("manifest_file", dep_by_id[("top_lib", "chip_tb")]["reasons"])
        self.assertIn("引用", prev_cell["warning"])
        design = self.wf.read("read_design", {"library_id":"analog", "cell_id":"amp_top"})
        self.assertIn(shared_scs, design["sources"])
        self.assertEqual(design["owners"][shared_scs], ("analog", "sub_ota"))
        original = design["sources"][shared_scs]
        save = {"library_id":"analog", "cell_id":"amp_top", "branch":design["branch"], "base_commit":h,
                "design_sha256":design["manifest"]["design_sha256"],
                "changes":{shared_scs:original.replace("r=1k","r=2k")},
                "hashes":{shared_scs:design["manifest"]["files"][shared_scs]["sha256"]}}
        saved = self.wf.execute("save_design", save, "edit-shared")
        self.assertEqual(saved["files"], [shared_scs])
        self.assertNotEqual(saved["manifest"]["design_sha256"], design["manifest"]["design_sha256"])
        with self.assertRaises(LocalLibraryError):
            self.wf.execute("save_design", save, "edit-stale")
        (self.repo_dir/shared_scs).write_bytes(original.encode())

        # Preview delete on analog library -> detects top_lib/chip_tb
        prev_lib = self.wf.read("delete_preview", {"scope": "library", "library_id": "analog"})
        self.assertEqual(prev_lib["affected_cells_count"], 2)
        self.assertEqual(prev_lib["total_dependents"], 1)
        self.assertEqual(prev_lib["dependents"][0]["library_id"], "top_lib")

        # Preview and delete shared view netlist -> preserves schematic/sub_ota.scs!
        prev_shared = self.wf.read("delete_preview", {"scope": "view", "library_id": "analog", "cell_id": "sub_ota", "view_id": "netlist"})
        self.assertEqual(prev_shared["files_to_delete"], [])
        self.assertEqual(prev_shared["preserved_shared_files"], [shared_scs])
        res_del_shared = self.wf.execute(
            "delete_view",
            {"library_id": "analog", "cell_id": "sub_ota", "view_id": "netlist", "base_commit": h},
            "del-exec-shared",
        )
        self.assertEqual(res_del_shared["preserved_shared_files"], [shared_scs])
        self.assertTrue((self.repo_dir / shared_scs).is_file())
        h = res_del_shared["base_commit"]

        # Delete unshared view veriloga -> removes .va file and allows recreating it
        va_file = "lib/analog/sub_ota/veriloga/sub_ota.va"
        self.assertTrue((self.repo_dir / va_file).is_file())
        res_del_va = self.wf.execute(
            "delete_view",
            {"library_id": "analog", "cell_id": "sub_ota", "view_id": "veriloga", "base_commit": h},
            "del-exec-va",
        )
        self.assertEqual(res_del_va["deleted_files"], [va_file])
        self.assertFalse((self.repo_dir / va_file).is_file())
        h = self.wf.execute(
            "create_view",
            {"library_id": "analog", "cell_id": "sub_ota", "view_id": "veriloga", "base_commit": res_del_va["base_commit"]},
            "del-recreate-va",
        )["base_commit"]
        self.assertTrue((self.repo_dir / va_file).is_file())

        # Keep an unrelated dirty file and an untracked file inside sub_ota to verify isolation
        unrelated_notes = self.repo_dir / "notes.txt"
        unrelated_notes.write_text("unrelated user edit\n", encoding="utf-8")
        untracked_in_cell = self.repo_dir / "lib" / "analog" / "sub_ota" / "local_scratch.txt"
        untracked_in_cell.write_text("keep untracked\n", encoding="utf-8")

        with self.assertRaises(LocalLibraryError) as blocked:
            self.wf.execute("delete_cell", {"library_id":"analog","cell_id":"sub_ota","base_commit":h}, "del-blocked")
        self.assertEqual(blocked.exception.status, 409)
        self.assertTrue((self.repo_dir / shared_scs).exists())
        for lib, cell in (("analog","amp_top"), ("top_lib","chip_tb")):
            h = self.wf.execute("delete_cell", {"library_id":lib,"cell_id":cell,"base_commit":h}, "unlink-"+cell)["base_commit"]
        res_del_cell = self.wf.execute(
            "delete_cell",
            {"library_id": "analog", "cell_id": "sub_ota", "base_commit": h},
            "del-exec-cell",
        )
        self.assertEqual(res_del_cell["state"], "complete")
        self.assertEqual(res_del_cell["total_dependents"], 0)
        self.assertFalse((self.repo_dir / shared_scs).exists())
        self.assertTrue(unrelated_notes.is_file())
        self.assertTrue(untracked_in_cell.is_file())
        # Idempotent replay returns saved receipt instead of 404
        self.assertEqual(
            self.wf.execute("delete_cell", {"library_id": "analog", "cell_id": "sub_ota", "base_commit": h}, "del-exec-cell"),
            res_del_cell,
        )
        # Stale base_commit -> 409, missing cell -> 404
        with self.assertRaises(LocalLibraryError) as stale_ctx:
            self.wf.execute("delete_cell", {"library_id": "analog", "cell_id": "amp_top", "base_commit": "0"*40}, "del-stale-key")
        self.assertEqual(stale_ctx.exception.status, 409)
        h = res_del_cell["base_commit"]
        with self.assertRaises(LocalLibraryError) as missing_ctx:
            self.wf.execute("delete_cell", {"library_id": "analog", "cell_id": "sub_ota", "base_commit": h}, "del-miss-key")
        self.assertEqual(missing_ctx.exception.status, 404)

        # Clean untracked scratch inside analog before deleting library, then delete & recreate analog
        untracked_in_cell.unlink()
        res_del_lib = self.wf.execute(
            "delete_library",
            {"library_id": "analog", "base_commit": h},
            "del-exec-lib",
        )
        self.assertEqual(res_del_lib["state"], "complete")
        self.assertFalse((self.repo_dir / "lib" / "analog").exists())
        self.assertTrue(unrelated_notes.is_file())
        recreate_lib = self.wf.execute(
            "create_library",
            {"library_id": "analog", "name": "Analog Reborn", "base_commit": res_del_lib["base_commit"]},
            "del-recreate-lib",
        )
        self.assertEqual(recreate_lib["library_id"], "analog")


class LocalLibraryHttpTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.app = Controller(self.temp.name)
        self.server = make_server(self.app)
        self.port = self.server.server_address[1]
        self.thread = start_server(self.server)
        self.token = ""
        _, state, _ = self.request("GET", "/api/state")
        self.token = state["csrf_token"]

    def tearDown(self):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()
        self.app.close()
        self.temp.cleanup()

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            hdrs = {"Content-Type": "application/json"}
            if self.token:
                hdrs["X-SpiceOwl-Token"] = self.token
            if headers:
                hdrs.update(headers)
            encoded = json.dumps(body) if isinstance(body, dict) else body
            conn.request(method, path, body=encoded, headers=hdrs)
            resp = conn.getresponse()
            raw = resp.read()
            data = json.loads(raw.decode("utf-8")) if raw else None
            return resp.status, data, dict(resp.getheaders())
        finally:
            conn.close()

    def test_http_library_endpoints_and_web_origin_cors(self):
        st, health, _ = self.request("GET", "/health")
        self.assertEqual(st, 200)
        self.assertTrue(health["capabilities"]["local_library"])

        web_origin = "https://chipdock-dev.github.io"
        st, ws, hdrs = self.request("GET", "/api/library/local/workspace", headers={"Origin": web_origin})
        self.assertEqual(st, 200)
        self.assertEqual(hdrs.get("Access-Control-Allow-Origin"), web_origin)
        self.assertTrue(ws["managed"])
        head = ws["base_commit"]

        st, res1, _ = self.request("POST", "/api/library/execute", {
            "operation": "create_library",
            "args": {"library_id": "userlib", "name": "User Lib", "description": "Created over HTTP", "base_commit": head},
            "idempotency_key": "http-lib-0001",
        }, headers={"Origin": web_origin})
        self.assertEqual(st, 200)
        self.assertEqual(res1["state"], "complete")

        st, res2, _ = self.request("POST", "/api/library/execute", {
            "operation": "create_cell",
            "args": {"library_id": "userlib", "cell_id": "amp1", "name": "Amp 1", "content": "simulator lang=spectre\nR0 (in out) resistor r=2k\n", "base_commit": res1["base_commit"]},
            "idempotency_key": "http-cell-0001",
        }, headers={"Origin": web_origin})
        self.assertEqual(st, 200)

        st, res3, _ = self.request("POST", "/api/library/execute", {
            "operation": "create_view",
            "args": {"library_id": "userlib", "cell_id": "amp1", "view_id": "veriloga", "base_commit": res2["base_commit"]},
            "idempotency_key": "http-view-0001",
        }, headers={"Origin": web_origin})
        self.assertEqual(st, 200)
        self.assertEqual(res3["view_id"], "veriloga")

        st, file_res, _ = self.request("POST", "/api/library/read", {
            "operation": "read_file",
            "args": {"library_id": "userlib", "cell_id": "amp1", "path": "lib/userlib/amp1/schematic/amp1.scs"},
        }, headers={"Origin": web_origin})
        self.assertEqual(st, 200)
        self.assertIn("resistor r=2k", file_res["text"])

        # Delete preview & delete lifecycle over HTTP with CORS
        st, prev_res, _ = self.request("POST", "/api/library/read", {
            "operation": "delete_preview",
            "args": {"scope": "view", "library_id": "userlib", "cell_id": "amp1", "view_id": "veriloga"},
        }, headers={"Origin": web_origin})
        self.assertEqual(st, 200)
        self.assertEqual(prev_res["scope"], "view")

        st, dv_res, _ = self.request("POST", "/api/library/execute", {
            "operation": "delete_view",
            "args": {"library_id": "userlib", "cell_id": "amp1", "view_id": "veriloga", "base_commit": res3["base_commit"]},
            "idempotency_key": "http-del-view-0001",
        }, headers={"Origin": web_origin})
        self.assertEqual(st, 200)
        self.assertEqual(dv_res["operation"], "delete_view")

        st, dc_res, _ = self.request("POST", "/api/library/execute", {
            "operation": "delete_cell",
            "args": {"library_id": "userlib", "cell_id": "amp1", "base_commit": dv_res["base_commit"]},
            "idempotency_key": "http-del-cell-0001",
        }, headers={"Origin": web_origin})
        self.assertEqual(st, 200)
        self.assertEqual(dc_res["operation"], "delete_cell")

        st, dl_res, _ = self.request("POST", "/api/library/execute", {
            "operation": "delete_library",
            "args": {"library_id": "userlib", "base_commit": dc_res["base_commit"]},
            "idempotency_key": "http-del-lib-0001",
        }, headers={"Origin": web_origin})
        self.assertEqual(st, 200)
        self.assertEqual(dl_res["operation"], "delete_library")

        # Unauthorized web origin request must fail with 403
        st_unauth, _, _ = self.request("POST", "/api/library/read", {"operation": "catalog", "args": {}}, headers={"Origin": web_origin, "X-SpiceOwl-Token": "wrong-token"})
        self.assertEqual(st_unauth, 403)

        # Invalid args -> 400
        st_bad, _, _ = self.request("POST", "/api/library/execute", {"operation": "create_library", "args": {}}, headers={"Origin": web_origin})
        self.assertEqual(st_bad, 400)

    def test_lazy_directory_creation_does_not_touch_disk_on_init_or_reads(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lazy_data_dir = base / "lazy-data-dir"
            mgr = LocalLibraryManager(lazy_data_dir)
            self.assertFalse(lazy_data_dir.exists())

            repo_dir = base / "repo"
            head = seed_library_repo(repo_dir)
            lazy_state_dir = base / "lazy-state-dir"
            wf = LocalLibraryWorkflow(repo_dir, lazy_state_dir)
            self.assertFalse(lazy_state_dir.exists())

            cat = wf.read("catalog", {})
            self.assertEqual(cat["libraries"], [])
            with self.assertRaises(LocalLibraryError) as err_ctx:
                wf.read("receipt", {"idempotency_key": "missing-key-0001"})
            self.assertEqual(err_ctx.exception.status, 404)
            self.assertFalse(lazy_state_dir.exists())

            wf.execute(
                "create_library",
                {"library_id": "lazy_lib", "name": "Lazy Lib", "base_commit": head},
                "lazy-exec-key-0001",
            )
            self.assertTrue((lazy_state_dir / "local-library-receipts").is_dir())
            # Verify delete_preview on an isolated state dir does not create dirs on disk
            lazy_read_state = base / "lazy-read-state"
            wf_read = LocalLibraryWorkflow(repo_dir, lazy_read_state)
            prev = wf_read.read("delete_preview", {"scope": "library", "library_id": "lazy_lib"})
            self.assertEqual(prev["total_dependents"], 0)
            self.assertFalse(lazy_read_state.exists())
            self.assertFalse(mgr._config_path.exists())
            mgr.set_workspace(workspace_dir=str(repo_dir))
            self.assertTrue(lazy_data_dir.is_dir())
            self.assertTrue(mgr._config_path.is_file())


if __name__ == "__main__":
    unittest.main()
