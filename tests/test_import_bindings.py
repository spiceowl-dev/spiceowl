"""Read-only SI/OA handoff, followed by explicit workspace import."""
from contextlib import closing
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from spiceowl.domain.common import DomainError
from spiceowl.local_library import LocalLibraryWorkflow, LocalLibraryError
from spiceowl.onboarding import ssh_import
from spiceowl.service import Controller
from spiceowl.standalone_agent import build_standalone_dispatcher
from tests.support import seed_library_repo


def exported(*, flat=False, conflict=False, spectre=True):
    body = "I0 (d g) nfet_mac\nI1 (d g) nfet_mac\nR0 (d g) resistor r=1k\n"
    text = "// SI\nsimulator lang=spectre\n"
    text += body if flat else "subckt Stage d g\n" + body + "ends Stage\nX1 (out in) Stage\n"
    instances, symbols = [], {}
    for name, master in [("I0", "Fet"), ("I1", "Other" if conflict else "Fet"), ("R0", "res")]:
        instances.append(dict(name=name, lib="OA", cell=master, view="symbol", xy=[len(instances), 1]))
        symbols[f"OA/{master}/symbol"] = dict(
            lib="OA", cell=master, view="symbol", cdf={"model": "base_default"},
            termOrder=["D", "G"], spectreTermOrder=["D", "G"] if spectre else [],
            terms=[dict(name="G", bBox=[0, 0, 0, 0]), dict(name="D", bBox=[1, 0, 1, 0])],
            shapes=[dict(type="line", layer="device", pts=[[0, 0], [1, 0]])])
    cells = [dict(cell="tb" if flat else "Stage", instances=instances)]
    if not flat:
        cells.append(dict(cell="tb", instances=[dict(name="X1", lib="demo", cell="Stage", view="symbol", xy=[0, 0])]))
    geometry = dict(ok=True, top={"cell": "tb"}, cells=cells, symbols=symbols)
    data = dict(text=text, support_files={}, file_name="tb.scs", cell_name="tb", oa_geometry=geometry)
    with patch.object(ssh_import, "_run_remote", return_value=data):
        return ssh_import.export_remote_schematic("eda", None, "/project/demo/tb/schematic")


class ImportBindings(unittest.TestCase):
    def test_actual_spectre_model_and_matched_master_only(self):
        data = exported()
        self.assertEqual(data["model_bindings"], {
            "nfet_mac": dict(kind="pdk", port_count=2, symbol=dict(
                library="OA", cell="Fet", view="symbol", terminal_order=["D", "G"]))})
        self.assertIn("@SET-SYMBOL", data["support_files"]["cells/Stage.scs"])
        self.assertNotIn("terminal_order", exported(spectre=False)["model_bindings"]["nfet_mac"]["symbol"])
        with self.assertRaisesRegex(DomainError, "Conflicting cell"):
            exported(conflict=True)

    def test_agent_opens_without_library_writes(self):
        with tempfile.TemporaryDirectory() as tmp, closing(Controller(Path(tmp), agent_mode="standalone")) as ctrl:
            entry, box, events = {}, {}, []
            disp = build_standalone_dispatcher(ctrl, active_source_box=box, circuitgit_entry_box=entry,
                                               ui_patch_sink=lambda k, v: events.append((k, v)) or 1)
            data = exported()
            with patch("spiceowl.standalone_agent._resolve_library_host", return_value={"host_id": "eda"}), \
                    patch.object(ssh_import, "export_remote_schematic", return_value=data):
                disp.dispatch("spiceowl_library_open", dict(mode="schematic", host_id="eda",
                              remote_path="/project/demo/tb/schematic"))
            self.assertEqual(entry["entry"]["model_bindings"], data["model_bindings"])
            self.assertEqual(box["external_models"], data["model_bindings"])
            self.assertEqual(events[0][1]["payload"]["model_bindings"], data["model_bindings"])
            state = disp.dispatch("chipdock_workbench", dict(operation="read_state", arguments={}))
            self.assertEqual(state["active_circuit"]["reference_issues"], [])
            disp.dispatch("chipdock_workbench", dict(operation="switch_project", arguments={"project": "tb"}))
            self.assertEqual(events[-1][1]["import_rnl"]["model_bindings"], data["model_bindings"])

    def test_import_draft_and_reopen(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            head = seed_library_repo(repo)
            wf = LocalLibraryWorkflow(repo, Path(tmp) / "state")
            for lid in ("analog", "another"):
                wf.execute("create_library", dict(library_id=lid, base_commit=head), "create-lib-" + lid)
            path = repo / "lib/analog/library.json"
            other = repo / "lib/another/library.json"
            richer = dict(kind="pdk", library="Process", section="tt", port_count=2, fingerprint="a"*64)
            for file in (path, other):
                obj = json.loads(file.read_bytes())
                obj["model_bindings"] = {"nfet_mac": richer}
                file.write_text(json.dumps(obj), encoding="utf8")
            wf.execute("create_cell", dict(library_id="another", cell_id="control", base_commit=head,
                                           content="M0 (a b) nfet_mac\n"), "create-control")
            untouched = other.read_bytes()
            data = exported()
            args = dict(library_id="analog", cell_id="tb", content=data["text"], support_files=data["support_files"],
                        base_commit=head, model_bindings=data["model_bindings"])
            result = wf.execute("create_cell", args, "import-stage")
            self.assertFalse(result["committed"])
            self.assertEqual(other.read_bytes(), untouched)
            saved = json.loads(path.read_bytes())
            self.assertEqual(saved["model_bindings"]["nfet_mac"],
                             dict(richer, symbol=data["model_bindings"]["nfet_mac"]["symbol"]))
            reopened = LocalLibraryWorkflow(repo, Path(tmp) / "state")
            unchanged = reopened.read("read_design", dict(library_id="another", cell_id="control"))
            self.assertEqual(unchanged["manifest"]["model_bindings"]["nfet_mac"], richer)
            for cid in ["Stage", "tb"]:
                design = reopened.read("read_design", dict(library_id="analog", cell_id=cid))
                self.assertEqual(design["model_status"], {"nfet_mac": "declared_unverified"})
                self.assertEqual(design["base_commit"], head)

    def test_flat_conflict_or_unknown_never_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            head = seed_library_repo(repo)
            wf = LocalLibraryWorkflow(repo, Path(tmp) / "state")
            base = dict(library_id="demo", base_commit=head)
            wf.execute("create_library", base, "create-demo")
            path = repo / "lib/demo/library.json"
            data = exported(flat=True)
            args = dict(base, cell_id="tb", content=data["text"], model_bindings=data["model_bindings"])
            before = path.read_bytes()
            with self.assertRaisesRegex(LocalLibraryError, "unresolved Cell"):
                wf.execute("create_cell", dict(args, content=data["text"]+"Xbad (a b) Missing\n"), "unknown-cell")
            self.assertEqual(before, path.read_bytes())
            wf.execute("create_cell", args, "first-import")
            before = path.read_bytes()
            data["model_bindings"]["nfet_mac"]["symbol"]["cell"] = "different"
            with self.assertRaisesRegex(LocalLibraryError, "Conflicting cell"):
                wf.execute("create_cell", dict(args, cell_id="other"), "bad-import")
            self.assertEqual(before, path.read_bytes())
            self.assertFalse((repo / "lib/demo/other").exists())
            with self.assertRaises(DomainError):
                ssh_import.validate_circuitgit_entry(dict(netlist_text=data["text"], model_bindings={
                    "bad": dict(kind="pdk", port_count=2, verified=True, path="/private/models.scs")}))
