"""Tests for SpiceOwl CircuitGit iframe embedding, frame-ancestors, and bridge handles."""
import json
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from spiceowl.service import Controller
from spiceowl.web.server import make_server


class CircuitGitEmbedServerTests(unittest.TestCase):
    def _start(self, *, agent_mode="embedded_in_circuitgit", allowed_origins=None, frame_ancestors=None):
        tmp = tempfile.TemporaryDirectory(prefix="spiceowl-embed-test-")
        self.addCleanup(tmp.cleanup)
        controller = Controller(tmp.name, agent_mode=agent_mode)
        self.addCleanup(controller.close)
        server = make_server(
            controller,
            port=0,
            allowed_origins=allowed_origins,
            frame_ancestors=frame_ancestors,
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        def _stop():
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)
        self.addCleanup(_stop)
        return server, f"http://127.0.0.1:{server.server_address[1]}"

    def test_default_csp_keeps_frame_ancestors_none(self):
        _, base = self._start()
        with urlopen(f"{base}/", timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            csp = resp.headers.get("Content-Security-Policy", "")
            self.assertIn("frame-ancestors 'none'", csp)

    def test_explicit_frame_ancestors_allows_only_configured_origins_and_keeps_popups_locked(self):
        server, base = self._start(
            allowed_origins={"https://circuitgit-dev.github.io", "http://127.0.0.1:8766"},
            frame_ancestors=["https://circuitgit-dev.github.io", "http://127.0.0.1:8766", "javascript:bad"],
        )
        # Main SPA allows only validated frame-ancestors.
        with urlopen(f"{base}/", timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            csp = resp.headers.get("Content-Security-Policy", "")
            self.assertIn("frame-ancestors 'self' http://127.0.0.1:8766 https://circuitgit-dev.github.io", csp)
            self.assertNotIn("javascript:bad", csp)

        # /health advertises embed + ssh_setup capabilities.
        with urlopen(f"{base}/health", timeout=5) as resp:
            health = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(health["capabilities"]["ssh_setup"])
            self.assertTrue(health["capabilities"]["embed"])

        # /connect and /ssh/setup remain strictly frame-ancestors 'none'.
        with urlopen(f"{base}/connect?origin=http://127.0.0.1:8766", timeout=5) as resp:
            self.assertIn("frame-ancestors 'none'", resp.headers.get("Content-Security-Policy", ""))
        with urlopen(f"{base}/ssh/setup?origin=http://127.0.0.1:8766", timeout=5) as resp:
            self.assertIn("frame-ancestors 'none'", resp.headers.get("Content-Security-Policy", ""))

        # Explicit allowed_origins grants CORS API access with token and rejects unlisted origins.
        req_ok = Request(
            f"{base}/api/state",
            headers={"Origin": "http://127.0.0.1:8766", "X-SpiceOwl-Token": server.spiceowl_token},
        )
        with urlopen(req_ok, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.headers.get("Access-Control-Allow-Origin"), "http://127.0.0.1:8766")

        req_bad = Request(
            f"{base}/api/state",
            headers={"Origin": "http://127.0.0.1:9999", "X-SpiceOwl-Token": server.spiceowl_token},
        )
        with self.assertRaises(HTTPError) as exc:
            urlopen(req_bad, timeout=5)
        self.assertEqual(exc.exception.code, 403)

    def test_in_process_handles_are_exposed_on_server(self):
        server, _ = self._start()
        self.assertTrue(isinstance(server.spiceowl_token, str) and len(server.spiceowl_token) >= 20)
        self.assertIsNotNone(server.direct_manager)
        self.assertIsNotNone(server.batch_manager)
        self.assertIsNotNone(server.handoff_manager)
        self.assertIsNotNone(server.direct_supervisor)
        self.assertIsInstance(server.circuitgit_entry_box, dict)
        self.assertIsInstance(server.workspace_source_box, dict)


if __name__ == "__main__":
    unittest.main()
