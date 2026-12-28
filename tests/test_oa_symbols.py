import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from spiceowl.library_analysis import agent_operation
from spiceowl.local_library import LocalLibraryWorkflow, LocalLibraryError
from spiceowl.onboarding.oa_symbols import connector
from spiceowl.onboarding import ssh_import
from spiceowl.workspace_symbols import annotate
from spiceowl.rnl_design import scan
from tests.support import seed_library_repo


def symbol():
    return dict(lib="Devices", cell="Buffer", view="symbol", dbu=100,
                cdf={"component": "subckt", "model": "buf1"}, bBox=[0, -0.2, 0.4, 0.2],
                termOrder=["A", "Z"],
                terms=[dict(name="Z", dir="output", bBox=[.4, 0, .4, 0]),
                       dict(name="A", dir="input", bBox=[0, 0, 0, 0])],
                shapes=[dict(layer="device", type="line", pts=[[0, 0], [.4, 0]])])


ARGS = dict(host_id="eda", cds_lib="/project/cds.lib", library="Devices")
BIND = dict(kind="standard_cell", library="Logic", port_count=2,
            symbol=dict(library="Devices", cell="Buffer"))
KEY = ("Devices", "Buffer", "symbol")


class Symbols(unittest.TestCase):
    def test_query(self):
        ctl = SimpleNamespace(hosts=SimpleNamespace(list=lambda: [dict(host_id="eda")]))
        query = connector(ctl, None)
        with patch.object(ssh_import, "_run_remote") as remote:
            remote.return_value = dict(tool="dbAccess", found=True, cells=["Buffer"])
            self.assertEqual(query("find_symbol", dict(ARGS, query="buf"))["cells"], ["Buffer"])
            script = remote.call_args.args[2]["skill"]
            self.assertIn("lib~>cells", script)
            self.assertNotIn("visitedCells", script)
            remote.return_value = dict(tool="dbAccess", symbols=[symbol()])
            row = query("inspect_symbol", dict(ARGS, cell="Buffer"))
            self.assertEqual(row["terminals"][0]["terminal"], 2)
            self.assertEqual(row["terminals"][0]["xy"], [4, 0])
            self.assertEqual(row["bounding_box"], [0, -2, 4, 2])
            self.assertEqual(row["cdf"]["model"], "buf1")
            with self.assertRaises(LocalLibraryError):
                query("find_symbol", dict(ARGS, query='") exit()'))
            self.assertEqual(remote.call_count, 2)

    def test_terminal_guards(self):
        raw = '// cell\n// @RNL(type="header") { @VERSION("0.3") }\nI0 (a b) buf1\n'
        unit = scan("tb.scs", raw)
        sym = symbol()
        sym["termOrder"] = []
        def run(source, binding=BIND):
            return annotate(source, unit, {"buf1": binding}, lambda keys: {KEY: sym})
        self.assertIn("buf1", run(raw)[1])
        explicit = dict(BIND, symbol=dict(BIND["symbol"], terminal_order=["Z", "A"]))
        text, errors, _ = run(raw, explicit)
        self.assertIn('#"I0" @SET-SYMBOL', run(raw + '// #"V0" @SET-SYMBOL %supply\n', explicit)[0])
        self.assertFalse(errors)
        self.assertIn("(4, 0) @PIN(terminal=1, direction=\"right\")", text)
        self.assertNotIn("_p1 =", text)
        self.assertNotIn("%_pin_", text)
        with self.assertRaises(LocalLibraryError):
            run(raw + '// #"I0" @PLACE(0,0)\n', explicit)
        with self.assertRaises(LocalLibraryError):
            run(text.replace("(4, 0)", "(5, 0)"), explicit)
        sym["terms"].pop()
        sym["termOrder"] = ["Z"]
        self.assertIn("buf1", run(raw)[1])
        sym = symbol()
        sym["terms"][0]["bBox"] = None
        self.assertIn("buf1", run(raw, explicit)[1])

    def test_entry_transaction(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            head = seed_library_repo(root)
            w = LocalLibraryWorkflow(root, Path(tmp) / "state")
            def request(op, a, keys):
                self.assertEqual(keys, [KEY])
                return {KEY: symbol()}
            w.oa_request = request
            def write(op, key, **fields):
                state = w.read("workspace_status", {})
                args = {k: state[k] for k in ("workspace_id", "branch", "base_commit", "workspace_revision")}
                if op == "sync_pdk_symbols":
                    return agent_operation(w, op, dict(args, library_id="analog", idempotency_key="request-" + key, **fields))
                return w.execute(op, dict(args, library_id="analog", **fields), "request-" + key)
            write("create_library", "lib")
            manifest = root / "lib/analog/library.json"
            data = json.loads(manifest.read_text(encoding="utf-8"))
            data.setdefault("model_bindings", {})["buf1"] = BIND
            manifest.write_text(json.dumps(data), encoding="utf-8")
            child = write("create_cell", "child", cell_id="C",
                          content="subckt C a b\nI0 (a b) buf1\nends C\n")["entry"]
            parent = write("create_cell", "parent", cell_id="tb", kind="testbench",
                           content='include "../../C/schematic/C.scs"\nI0 (a b) C\nI1 (a b) buf1\nI2 (b a) buf1\n')["entry"]
            initial = (root / child).read_bytes()
            def sync(key, cell="tb", **kw):
                design = w.read("read_design", dict(library_id="analog", cell_id=cell))
                return write("sync_pdk_symbols", key, cell_id=cell, design_sha256=design["design_sha256"], **kw)
            previous = (root / parent).read_bytes()
            w.oa_request = lambda *args: {}
            blocked = sync("missing")
            self.assertEqual(blocked["status"], "blocked")
            self.assertEqual((root / parent).read_bytes(), previous)
            w.oa_request = request
            self.assertEqual(sync("sync")["files"], [parent])
            self.assertEqual((root / child).read_bytes(), initial)
            text = (root / parent).read_text()
            self.assertEqual(text.count("@DEFINE-SYMBOL"), 1)
            self.assertEqual(text.count("@SET-SYMBOL"), 2)
            self.assertIn('@USE-PACKAGE(name="rnl-std-all", version="0.4")', text)
            self.assertIn("_p2 = (4, 0) @PIN(terminal=2, direction=\"right\")", text)
            self.assertEqual(sync("again")["status"], "unchanged")
            self.assertEqual(sync("child-sync", "C")["files"], [child])
            self.assertLess((root/child).read_text().index("@SET-SYMBOL"), (root/child).read_text().index("ends C"))
            with self.assertRaises(LocalLibraryError):
                sync("recursive", recursive=True)
            self.assertEqual(head, w._head())

            # Adding visual OA "symbol" metadata to model_bindings must not break proof().
            from spiceowl.workspace_sim import proof
            receipt_dir = Path(tmp) / "state" / "model-bindings"
            receipt_dir.mkdir(parents=True, exist_ok=True)
            fp = "a" * 64
            (receipt_dir / "eda.json").write_text(json.dumps({
                "buf1": {
                    "verified": True, "kind": "standard_cell", "library": "Logic",
                    "port_count": 2, "fingerprint": fp, "path": "/pdk/logic.scs", "section": "",
                },
            }), encoding="utf-8")
            verified = proof(Path(tmp) / "state", "eda", {"buf1": BIND})
            self.assertEqual(verified["buf1"]["fingerprint"], fp)
