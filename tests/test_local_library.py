import http.client
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest

from spiceowl.local_library import LocalLibraryError, LocalLibraryManager, LocalLibraryWorkflow
from spiceowl.service import Controller
from spiceowl.web.server import make_server


def _seed_library_repo(root: Path) -> str:
    subprocess.run(["git", "init", "--initial-branch=main", str(root)], check=True, capture_output=True)
    lib_dir = root / "lib"
    lib_dir.mkdir(parents=True, exist_ok=True)
    (lib_dir / "catalog.json").write_bytes(
        (json.dumps({"schema": "circuitgit.libraries.v1", "libraries": []}, indent=2) + "\n").encode("utf-8")
    )
    subprocess.run(["git", "-C", str(root), "add", "--", "lib/catalog.json"], check=True, capture_output=True)
    subprocess.run(
        [
            "git", "-C", str(root),
            "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
            "commit", "-m", "Seed empty library catalog",
        ],
        check=True,
        capture_output=True,
    )
    return subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()


class LocalLibraryUnitTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.data_dir = self.root / "data"
        self.repo_dir = self.root / "repo"
        self.data_dir.mkdir()
        self.head = _seed_library_repo(self.repo_dir)
        self.wf = LocalLibraryWorkflow(self.repo_dir, self.data_dir)

    def tearDown(self):
        self.temp.cleanup()

    def test_full_crud_lifecycle_idempotency_and_guards(self):
        cap = self.wf.read("capability", {})
        self.assertTrue(cap["available"])
        self.assertIn("create_view", cap["operations"])
        for op in ("create_library", "create_cell", "clone_cell", "create_view"):
            self.assertIn(op, cap["execute_operations"])
        for op in ("catalog", "read_file"):
            self.assertIn(op, cap["read_operations"])

        # 1. Create library
        lib_args = {"library_id": "analog", "name": "Analog Blocks", "description": "Custom circuits", "base_commit": self.head}
        res_lib = self.wf.execute("create_library", lib_args, "key-lib-0001")
        self.assertEqual(res_lib["state"], "complete")
        self.assertEqual(res_lib["library_id"], "analog")
        head1 = res_lib["commit"]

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
            self.wf.execute("create_cell", {"library_id": "analog", "cell_id": "ota", "base_commit": self.head}, "key-stale-0001")
        self.assertEqual(stale_ctx.exception.status, 409)

        # 2. Create cell (starter schematic + docs)
        res_cell = self.wf.execute(
            "create_cell",
            {"library_id": "analog", "cell_id": "ota_core", "name": "OTA Core", "kind": "circuit", "base_commit": head1},
            "key-cell-0001",
        )
        self.assertEqual(res_cell["state"], "complete")
        head2 = res_cell["commit"]

        # Read back starter schematic
        cat = self.wf.read("catalog", {})
        self.assertEqual(cat["base_commit"], head2)
        self.assertEqual(cat["libraries"][0]["cells"][0]["id"], "ota_core")
        scs_read = self.wf.read("read_file", {"library_id": "analog", "cell_id": "ota_core", "path": "lib/analog/ota_core/schematic/ota_core.scs"})
        self.assertIn("subckt ota_core", scs_read["text"])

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
            head_cur = v_res["commit"]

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
                {"library_id": "analog", "cell_id": "bad_secret", "base_commit": clone_res["commit"], "content": "// sk-1234567890abcdef1234567890abcdef\n"},
                "key-secret-0001",
            )
        self.assertEqual(sec_ctx.exception.status, 400)
        with self.assertRaises(LocalLibraryError) as path_ctx:
            self.wf.read("read_file", {"library_id": "analog", "cell_id": "ota_core", "path": "../outside.scs"})
        self.assertEqual(path_ctx.exception.status, 400)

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


class LocalLibraryHttpTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.app = Controller(self.temp.name)
        self.server = make_server(self.app)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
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
            "args": {"library_id": "userlib", "cell_id": "amp1", "name": "Amp 1", "content": "simulator lang=spectre\nR0 (in out) resistor r=2k\n", "base_commit": res1["commit"]},
            "idempotency_key": "http-cell-0001",
        }, headers={"Origin": web_origin})
        self.assertEqual(st, 200)

        st, res3, _ = self.request("POST", "/api/library/execute", {
            "operation": "create_view",
            "args": {"library_id": "userlib", "cell_id": "amp1", "view_id": "veriloga", "base_commit": res2["commit"]},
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
            head = _seed_library_repo(repo_dir)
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
            self.assertFalse(mgr._config_path.exists())
            mgr.set_workspace(workspace_dir=str(repo_dir))
            self.assertTrue(lazy_data_dir.is_dir())
            self.assertTrue(mgr._config_path.is_file())


if __name__ == "__main__":
    unittest.main()
