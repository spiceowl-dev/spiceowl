from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import shutil
from tests.support import seed_library_repo
from spiceowl.local_library import LocalLibraryWorkflow, LocalLibraryError
from spiceowl.circuit_vcs import CircuitVcsStore
from spiceowl.rnl_design import Design, sha
from spiceowl.domain.common import DomainError


class WorkingDesign(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "repo"
        self.head = seed_library_repo(self.root)
        self.w = LocalLibraryWorkflow(self.root, self.root.parent / "state")
        self.n = 0

    def do(self, op, **kw):
        self.n += 1
        return self.w.execute(
            op, {"library_id": "analog", "base_commit": self.w._head(), **kw}, "op-key-000" + str(self.n)
        )

    @classmethod
    def setUpClass(cls):
        tmp = TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.fixture = Path(tmp.name) / "lib"
        cls.paths = None

    def tree(self):
        cls = type(self)
        if cls.paths:
            self.c, self.p = cls.paths
            shutil.copytree(cls.fixture, self.root / "lib", dirs_exist_ok=True)
            return self.design()

        self.do("create_library")
        self.c = self.do(
            "create_cell", cell_id="C", content="subckt C a b\nR0 (a b) resistor r=1k\nends C\n"
        )["entry"]
        self.p = self.do(
            "create_cell",
            cell_id="tb",
            kind="testbench",
            content='include "../../C/schematic/C.scs"\nI0 (a b) C\nI1 (b a) C\n',
        )["entry"]
        self.assertEqual(self.head, self.w._head())
        shutil.copytree(self.root / "lib", cls.fixture)
        cls.paths = self.c, self.p
        return self.design()

    def design(self, **kw):
        return self.w.read("read_design", dict(library_id="analog", cell_id="tb", **kw))

    def commit(self, paths):
        preview = self.w.read("commit_preview", {"paths": paths})
        return self.do("commit", paths=paths, preview_id=preview["preview_id"], message="reviewed design")[
            "commit"
        ]

    def test_tree_and_commit(self):
        d = self.tree()
        self.assertIn(self.c, d["untracked_files"])
        self.assertEqual(len(d["sources"]), 2)
        (self.root / "note").write_text("keep")
        self.w._git("add", "note")
        commit = self.commit(["lib/catalog.json", *self.w.read("workspace_status", {})["untracked_files"]])
        self.assertEqual(self.w._git("diff", "--cached", "--name-only").stdout.strip(), b"note")
        old = self.design(source_mode="commit", commit=commit)
        changes = {self.c: d["sources"][self.c].replace("1k", "2k")}
        args = dict(
            cell_id="tb",
            branch="main",
            changes=changes,
            hashes={self.c: sha(d["sources"][self.c])},
            design_sha256=d["manifest"]["design_sha256"],
        )
        self.do("apply_changes", **args)
        self.assertNotEqual(old["sources"], self.design()["sources"])
        self.assertEqual(old["sources"], self.design(source_mode="commit", commit=commit)["sources"])
        with self.assertRaises(LocalLibraryError):
            self.do("apply_changes", **args)
        self.assertIn("tb", [x["cell_id"] for x in self.w.read("impact", {"paths": [self.c]})["testbenches"]])

    def test_delete_must_include_parent(self):
        self.tree()
        self.commit(["lib/catalog.json", *self.w.read("workspace_status", {})["untracked_files"]])
        with self.assertRaises(LocalLibraryError):
            self.do("delete_cell", cell_id="C")
        (self.root / self.p).write_text("R1 (a b) resistor r=1k\n")
        r = self.do("delete_cell", cell_id="C")
        with self.assertRaises(LocalLibraryError):
            self.commit(r["files"])
        self.commit(r["files"] + [self.p])
        self.assertEqual(len(self.design()["sources"]), 1)

    def test_binding(self):
        for prefix in ("I", "X"):
            with self.assertRaises(DomainError):
                Design(prefix + "0 (a b) Missing")
        self.assertFalse(Design("Xc (a b) cfmom_2t", external=["cfmom_2t"]).issues)
        lenient = Design("M1 (d g s b) nch_18_mac w=1u", allow_unresolved=True)
        self.assertEqual(lenient.unresolved, {"nch_18_mac"})
        self.assertEqual(lenient.models, {"nch_18_mac": {}})
        self.assertFalse(lenient.issues)

    def test_external_models_open_and_edit(self):
        self.tree()
        created = self.do(
            "create_cell",
            cell_id="pdkmos",
            content="subckt pdkmos d g s b\nM1 (d g s b) nch_18_mac w=1u l=0.1u\nends pdkmos\n",
        )
        desc = self.w.read("describe", {"library_id": "analog", "cell_id": "pdkmos"})
        self.assertTrue(desc["cell"]["requires_external_models"])
        design = self.w.read("read_design", {"library_id": "analog", "cell_id": "pdkmos"})
        self.assertEqual(design["manifest"]["model_bindings"], {"nch_18_mac": {}})
        self.assertEqual(design["model_status"], {"nch_18_mac": "declared_unverified"})
        source = self.w.read(
            "read_source", {"library_id": "analog", "cell_id": "pdkmos", "file": created["entry"]}
        )
        self.assertIn("nch_18_mac", source["text"])
        saved = self.do(
            "save_design",
            cell_id="pdkmos",
            branch=design["branch"],
            design_sha256=design["manifest"]["design_sha256"],
            changes={created["entry"]: design["sources"][created["entry"]].replace("1u", "2u")},
            hashes={created["entry"]: design["manifest"]["files"][created["entry"]]["sha256"]},
        )
        self.assertEqual(saved["files"], [created["entry"]])
        self.assertIn(b"2u", self.w._file(created["entry"]))
        self.assertIn("nch_18_mac", saved["manifest"]["model_bindings"])
        imported = self.do(
            "create_cell",
            cell_id="pdktb",
            content=(
                'include "cells/Amp.scs"\nsubckt pdktb a b\nX1 (a b) Amp\n'
                "M0 (a b b a) pch_18_mac w=1u l=0.1u\nends pdktb\n"
            ),
            support_files={"cells/Amp.scs": "subckt Amp p n\nR1 (p n) resistor r=1k\nends Amp\n"},
        )
        imported_design = self.w.read("read_design", {"library_id": "analog", "cell_id": "pdktb"})
        self.assertIn("lib/analog/Amp/schematic/Amp.scs", imported_design["sources"])
        self.assertEqual(imported_design["manifest"]["model_bindings"], {"pch_18_mac": {}})
        self.assertIn(imported["entry"], imported_design["sources"])
        self.do(
            "create_cell",
            cell_id="broken",
            content='include "missing.scs"\nsubckt broken a b\nR0 (a b) resistor r=1k\nends broken\n',
        )
        with self.assertRaises(LocalLibraryError) as broken:
            self.w.read("read_design", {"library_id": "analog", "cell_id": "broken"})
        self.assertIn("missing include", str(broken.exception))

    def test_old_ci_and_rollback(self):
        store = CircuitVcsStore(self.root.parent / "vcs")
        text = 'include "c.scs"\nI0 (a b) C\n'

        def dep(n):
            return {"c.scs": f"subckt C a b\nR1 (a b) resistor r={n}k\nends C\n"}

        k = ("a", "tb")
        v1 = store.submit_pr(
            *k, title="first", netlist_text=text, support_files=dep(1), metrics={"gain": 55}, run_id="old"
        )["pull_request"]
        store.submit_pr(*k, title="second", netlist_text=text, support_files=dep(2))
        store.save_tb_ci(
            *k, tb_netlist=text, support_files=dep(2), specs=[dict(metric="gain", op=">=", target=45)]
        )
        self.assertEqual(store.run_tb_ci(*k)["ci_run"]["status"], "unverified")
        with self.assertRaises(DomainError):
            store.rollback(*k, v1["source_sha256"])
        self.assertEqual(store.rollback(*k, v1["design_sha256"])["restored"]["support_files"], dep(1))

    def test_freeze_and_replay(self):
        from spiceowl.workspace_sim import reference, wire
        from spiceowl.direct import DirectExecutionManager
        from tests.test_direct_execution import _register_ready_host
        from unittest.mock import patch

        d = self.tree()
        ref = reference(d)
        _register_ready_host(self.w.state)
        m = DirectExecutionManager(self.w.state)
        m.local_library = self.w
        measurement = {"specs": [dict(name="peak", signal="out", min=0.5)]}
        r = m.prepare(run_key="tb-1", workspace_ref=ref, host_id="sim-node-01", measurement=measurement)
        self.assertIsNone(r["source_commit"])
        self.assertTrue(r["dirty"])
        self.assertEqual(m.read_inputs("tb-1")["netlist_text"], wire(d)["netlist_text"])
        self.assertEqual(self.design(source_mode="run", run_id="tb-1")["sources"], d["sources"])
        self.commit(["lib/catalog.json", *d["untracked_files"]])
        record = m.read("tb-1")
        record.update(state="simulator_complete_pending_measurements", collection_phase="complete")
        with (
            patch.object(DirectExecutionManager, "read", return_value=record),
            patch("spiceowl.batch._extract_metrics_from_local_waveforms", return_value={"peak": 1}),
        ):

            def ci():
                return self.do(
                    "run_tb_ci", run_id="tb-1", measurement=measurement, **reference(self.design())
                )["ci_run"]

            self.assertEqual(ci()["status"], "passed")
            (self.root / self.c).write_text(d["sources"][self.c].replace("1k", "2k"), newline="\n")
            self.assertEqual(ci()["status"], "unverified")
        self.assertEqual(self.design(source_mode="run", run_id="tb-1")["sources"], d["sources"])
        with self.assertRaises(LocalLibraryError):
            m.prepare(run_key="tb-2", workspace_ref=ref, host_id="sim-node-01")

    def test_restore_and_branch(self):
        d = self.tree()
        c = self.commit(["lib/catalog.json", *d["untracked_files"]])
        before = self.design()
        self.do("create_branch", name="draft")
        with self.assertRaises(LocalLibraryError):
            self.do("delete_cell", cell_id="tb", workspace_revision=before["workspace_revision"])
        (self.root / self.c).write_text(d["sources"][self.c].replace("1k", "2k"), newline="\n")
        with self.assertRaises(LocalLibraryError):
            self.do("switch_branch", name="main")
        args = dict(library_id="analog", cell_id="tb", scope="design", target=c)
        preview = self.w.read("restore_preview", args)
        self.assertEqual(preview["files"], [self.c])
        self.do("restore", **args, preview_id=preview["preview_id"])
        self.assertEqual(self.design()["sources"], d["sources"])
        self.do("switch_branch", name="main")

    def test_edit_shared_child_and_conflict(self):
        from spiceowl.workspace_sim import write_agent, reference, wire

        d = self.tree()
        pair = wire(d)
        self.assertIn(self.c, pair["netlist_text"])
        payload = {
            "text": pair["netlist_text"],
            "support_files": {self.c: d["sources"][self.c].replace("1k", "2k")},
        }
        write_agent(self.w, reference(d), payload)
        self.assertEqual(self.design()["sources"][self.p], d["sources"][self.p])
        self.assertIn("2k", self.design()["sources"][self.c])
        with self.assertRaises(LocalLibraryError):
            write_agent(self.w, reference(d), payload)

    def test_interrupted_transaction(self):
        from spiceowl import workspace_tree as tree
        from unittest.mock import patch

        d = self.tree()
        raw = tree.replace_file
        calls = []

        def fail(w, p, t):
            calls.append(p)
            if len(calls) == 2:
                raise OSError("simulated failure")
            raw(w, p, t)

        with patch.object(tree, "replace_file", fail), self.assertRaises(OSError):
            self.do("delete_cell", cell_id="tb")
        self.assertEqual(self.design()["sources"], d["sources"])
        self.assertFalse((self.w.journal / "pending.json").exists())

    def test_managed_dispatcher(self):
        from spiceowl.workspace_sim import bind, reference
        from spiceowl.service import Controller
        from spiceowl.standalone_agent import build_standalone_dispatcher

        d = self.tree()
        controller = Controller(self.w.state, agent_mode="standalone")
        self.addCleanup(controller.close)
        controller.local_library = self.w
        _, data = bind(self.w, reference(d))
        active = dict(**data, file_name="tb.scs", cell_name="tb", library_name="analog")
        dispatcher = build_standalone_dispatcher(
            controller, active_source_box=active, ui_patch_sink=lambda *_: 1
        )

        def call(op, **params):
            return dispatcher.dispatch("chipdock_workbench", dict(operation=op, arguments=params))

        self.assertEqual(call("workspace_status")["workspace_id"], d["workspace_id"])
        self.assertEqual(call("read_design", **d["root"])["sources"], d["sources"])
        state = call("read_state")["active_circuit"]
        self.assertEqual(state["workspace_ref"], reference(d))
        canonical = call("read_source", **d["root"], file=self.c)
        self.assertEqual(canonical["design_sha256"], d["design_sha256"])
        src = call("read_source", file=self.c)
        self.assertEqual(src["design_sha256"], state["design_sha256"])
        self.assertNotEqual(src["design_sha256"], canonical["design_sha256"])
        call(
            "load_rnl",
            file=self.c,
            design_sha256=src["design_sha256"],
            sha256=src["sha256"],
            netlist_text=d["sources"][self.c].replace("1k", "3k"),
            wait_for_render=False,
        )
        self.assertIn("3k", self.design()["sources"][self.c])
        self.assertEqual(self.design()["sources"][self.p], d["sources"][self.p])
        self.assertEqual(self.head, self.w._head())

    def test_unborn_workspace(self):
        from spiceowl.local_library import LocalLibraryManager

        self.w = LocalLibraryManager(self.w.state)._resolve_workflow()
        self.assertEqual(self.w._head(), "0" * 40)
        self.do("create_library")
        commit = self.commit(["lib/catalog.json", "lib/analog/library.json"])
        self.assertEqual(self.w._head(), commit)

    def test_rename_and_invalid_draft(self):
        self.tree()
        self.do("rename_cell", cell_id="C", new_cell_id="Cap")
        renamed = self.design()
        self.assertIn("I1 (b a) Cap", renamed["sources"][self.p])
        new = self.c.replace("/C/", "/Cap/")
        invalid = self.do(
            "apply_changes",
            workspace_revision=renamed["workspace_revision"],
            allow_invalid=True,
            changes={new: "subckt Cap a b\n"},
            hashes={new: sha(renamed["sources"][new])},
        )
        self.assertFalse(invalid["valid"])
        with self.assertRaises(LocalLibraryError):
            self.design()
        with self.assertRaises(LocalLibraryError):
            self.commit(["lib/catalog.json", *renamed["untracked_files"]])

    def test_diamond_staged_and_external(self):
        d = self.tree()

        def add(name, children, tb=False):
            inc = "".join(f'include "../../{x}/schematic/{x}.scs"\n' for x in children)
            body = "".join(f"I{i} (p n) {x}\n" for i, x in enumerate(children))
            return self.do(
                "create_cell",
                cell_id=name,
                kind="testbench" if tb else "circuit",
                content=inc + (body if tb else f"subckt {name} p n\n{body}ends {name}\n"),
            )["entry"]

        for name in ("Left", "Right"):
            add(name, ["C"])
        add("Pair", ["Left", "Right"])
        add("tbPair", ["Pair"], True)
        add("tbLeft", ["Left"], True)
        root = dict(library_id="analog", cell_id="tbPair")
        design = self.w.read("read_design", root)
        self.assertEqual(len(design["sources"]), 5)
        for side in ("I0", "I1"):
            source = self.w.read("read_source", dict(**root, instance_path="I0." + side + ".I0"))
            self.assertEqual(source["file"], self.c)
        self.commit(["lib/catalog.json", *design["untracked_files"]])
        target = self.root / self.c
        target.write_text(d["sources"][self.c].replace("1k", "2k"), newline="\n")
        self.w._git("add", self.c)
        target.write_text(d["sources"][self.c].replace("1k", "3k"), newline="\n")
        paths = [self.c]
        with self.assertRaises(LocalLibraryError):
            self.w.read("commit_preview", dict(paths=paths))
        args = dict(paths=paths, versions={self.c: "index"})
        preview = self.w.read("commit_preview", args)
        self.assertCountEqual([r["cell_id"] for r in preview["testbenches"]], ["tb", "tbPair", "tbLeft"])
        self.do("commit", preview_id=preview["preview_id"], message="staged C", **args)
        self.assertIn("3k", target.read_text())
        self.assertIn("2k", self.w._git("show", "HEAD:" + self.c).stdout.decode())
        target.unlink()
        with self.assertRaises(LocalLibraryError) as ex:
            self.design()
        self.assertEqual(ex.exception.code, "deleted")

    def test_binding_status(self):
        for model, n in [("cfmom_2t", 2), ("nch_mac", 4), ("INVD2BWP12T30P140", 4)]:
            text = f"X0 ({' '.join(str(i) for i in range(n))}) {model}"
            self.assertIn(model, Design(text, external={model: dict(port_count=n)}).models)
            with self.assertRaises(DomainError):
                Design(text, external={model: dict(port_count=n + 1)})
            with self.assertRaises(DomainError):
                Design(text, external={model: dict(ambiguous=True)})

    def test_contract_and_workspace_review(self):
        import json
        from spiceowl.local_library_templates import READ_OPERATIONS, EXECUTE_OPERATIONS

        contract = json.loads(
            (Path(__file__).parents[1] / "docs/contracts/library-workspace.v1.json").read_bytes()
        )
        self.assertEqual(sorted(READ_OPERATIONS), contract["read"]["operations"])
        self.assertEqual(sorted(EXECUTE_OPERATIONS), contract["execute"]["operations"])
        d = self.tree()
        commit = self.commit(["lib/catalog.json", *d["untracked_files"]])
        review = self.do("submit_pr", base_commit_for_review=self.head, title="Test review")
        self.assertEqual(review["target"], commit)
        self.assertEqual(review["kind"], "local")
        self.assertEqual(self.w.read("workspace_status")["reviews"][0]["target"], commit)
        self.assertFalse(list((self.w.state / "circuit_vcs").rglob(".git")))
