"""Tests for zero-config `spiceowl-server` remote server mode, persistent login token, and web auth."""

from __future__ import annotations

import http.client
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from spiceowl import server_cli
from spiceowl.service import Controller
from spiceowl.web.server import make_server


OFFICIAL_ORIGIN = "https://spiceowl-dev.github.io"
EVIL_ORIGIN = "https://evil.example"


class TestRemoteSpiceOwlServer(unittest.TestCase):
    def test_persistent_server_token_created_reused_and_reset(self) -> None:
        with tempfile.TemporaryDirectory(prefix="spiceowl-srv-tok-") as tmp:
            root = Path(tmp)
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("SPICEOWL_SERVER_TOKEN", None)
                tok1, path1, created1 = server_cli.ensure_server_token(root)
                self.assertTrue(created1)
                self.assertTrue(tok1.startswith("spw_"))
                self.assertTrue(path1.is_file())
                self.assertEqual(path1.read_text(encoding="utf-8").strip(), tok1)

                # Second call reuses the exact persisted token
                tok2, path2, created2 = server_cli.ensure_server_token(root)
                self.assertFalse(created2)
                self.assertEqual(tok2, tok1)
                self.assertEqual(path2, path1)

                # Explicit reset rotates the token
                tok3, _, created3 = server_cli.ensure_server_token(root, reset=True)
                self.assertTrue(created3)
                self.assertNotEqual(tok3, tok1)
                self.assertEqual(path1.read_text(encoding="utf-8").strip(), tok3)

            # Env override works without overwriting disk token
            custom_tok = "spw_env_override_token_123456"
            with patch.dict(os.environ, {"SPICEOWL_SERVER_TOKEN": custom_tok}, clear=False):
                tok_env, _, created_env = server_cli.ensure_server_token(root)
                self.assertFalse(created_env)
                self.assertEqual(tok_env, custom_tok)
                self.assertEqual(path1.read_text(encoding="utf-8").strip(), tok3)

    def test_remote_server_mode_auth_host_headers_cors_and_discovery(self) -> None:
        with tempfile.TemporaryDirectory(prefix="spiceowl-remote-srv-") as tmp:
            token = "spw_test_persistent_token_abcdef123456"
            ctrl = Controller(tmp, agent_mode="standalone")
            srv = make_server(
                ctrl,
                port=0,
                bind_host="127.0.0.1",
                auth_token=token,
                remote_server=True,
                enable_direct_exec=True,
            )
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                port = srv.server_address[1]
                lan_host = f"10.20.30.40:{port}"

                def raw_req(method: str, path: str, headers: dict | None = None, body: dict | None = None):
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                    hdrs = dict(headers or {})
                    payload = None
                    if body is not None:
                        hdrs["Content-Type"] = "application/json"
                        payload = json.dumps(body).encode("utf-8")
                    conn.request(method, path, body=payload, headers=hdrs)
                    resp = conn.getresponse()
                    raw = resp.read()
                    resp_hdrs = {k.lower(): v for k, v in resp.getheaders()}
                    conn.close()
                    return resp.status, resp_hdrs, raw

                # 1. Built-in Web UI and /health work via external LAN IP Host header without auth
                st, _, html_raw = raw_req("GET", "/", {"Host": lan_host})
                self.assertEqual(st, 200)
                self.assertIn(b"SpiceOwl", html_raw)

                st, _, health_raw = raw_req("GET", "/health", {"Host": lan_host})
                self.assertEqual(st, 200)
                health = json.loads(health_raw.decode("utf-8"))
                self.assertTrue(health["ok"])
                self.assertTrue(health["server_mode"])
                self.assertTrue(health["auth_required"])

                # 2. Unauthenticated API calls and /ssh/setup are strictly rejected with 401 auth_required
                st, _, unauth_raw = raw_req("GET", "/api/state", {"Host": lan_host})
                self.assertEqual(st, 401)
                self.assertEqual(json.loads(unauth_raw.decode("utf-8"))["error"]["code"], "auth_required")

                st, _, _ = raw_req("GET", "/api/v1/discovery", {"Host": lan_host})
                self.assertEqual(st, 401)

                st, _, _ = raw_req("GET", "/ssh/setup", {"Host": lan_host})
                self.assertEqual(st, 401)

                # 3. POST /api/auth/verify rejects wrong token and accepts valid Bearer token
                st, _, _ = raw_req("POST", "/api/auth/verify", {"Host": lan_host}, {"token": "wrong-token"})
                self.assertEqual(st, 401)

                st, _, verify_raw = raw_req(
                    "POST",
                    "/api/auth/verify",
                    {"Host": lan_host, "Authorization": f"Bearer {token}"},
                    {},
                )
                self.assertEqual(st, 200)
                self.assertTrue(json.loads(verify_raw.decode("utf-8"))["authenticated"])

                # 4. Authenticated LAN browser (same-origin) accesses /api/state, /api/v1/discovery, and mutations
                auth_headers = {
                    "Host": lan_host,
                    "Origin": f"http://{lan_host}",
                    "Authorization": f"Bearer {token}",
                }
                st, _, state_raw = raw_req("GET", "/api/state", auth_headers)
                self.assertEqual(st, 200)
                state_data = json.loads(state_raw.decode("utf-8"))
                self.assertTrue(state_data["server_mode"])

                st, _, disc_raw = raw_req("GET", "/api/v1/discovery", auth_headers)
                self.assertEqual(st, 200)
                disc = json.loads(disc_raw.decode("utf-8"))
                self.assertTrue(disc["ok"])
                self.assertIn("direct.runs.submit", disc["data"]["endpoints"])

                st, _, _ = raw_req("POST", "/api/demo", auth_headers, {})
                self.assertEqual(st, 200)

                # 5. Authenticated /ssh/setup works with ?token= and same-host origin
                st, _, ssh_raw = raw_req(
                    "GET",
                    f"/ssh/setup?origin=http://{lan_host}&token={token}",
                    {"Host": lan_host},
                )
                self.assertEqual(st, 200)
                self.assertIn(b"/ssh/setup/action", ssh_raw)

                # 6. Official external web origin (github.io) works over CORS with Bearer auth; evil origin blocked
                st, pre_hdrs, _ = raw_req("OPTIONS", "/api/auth/verify", {"Host": lan_host, "Origin": OFFICIAL_ORIGIN})
                self.assertEqual(st, 204)
                self.assertEqual(pre_hdrs.get("access-control-allow-origin"), OFFICIAL_ORIGIN)
                self.assertIn("Authorization", pre_hdrs.get("access-control-allow-headers", ""))

                st, cors_hdrs, _ = raw_req(
                    "GET",
                    "/api/state",
                    {"Host": lan_host, "Origin": OFFICIAL_ORIGIN, "Authorization": f"Bearer {token}"},
                )
                self.assertEqual(st, 200)
                self.assertEqual(cors_hdrs.get("access-control-allow-origin"), OFFICIAL_ORIGIN)

                st, _, _ = raw_req(
                    "GET",
                    "/api/state",
                    {"Host": lan_host, "Origin": EVIL_ORIGIN, "Authorization": f"Bearer {token}"},
                )
                self.assertEqual(st, 403)
            finally:
                srv.shutdown()
                srv.server_close()
                ctrl.close()

    def test_startup_banner_contains_direct_tunnel_and_token(self) -> None:
        banner = server_cli.format_startup_banner(
            port=8765,
            token="spw_sample_token_1234567890",
            token_path=Path("/tmp/spiceowl/server.token"),
            data_dir=Path("/tmp/spiceowl"),
            lan_ips=["10.0.1.5"],
            hostname="eda-node-01",
            username="alice",
        )
        self.assertIn("http://10.0.1.5:8765", banner)
        self.assertIn("ssh -N -L 8765:127.0.0.1:8765 alice@eda-node-01", banner)
        self.assertIn("spw_sample_token_1234567890", banner)
        # Must encode cleanly under GBK terminals (e.g. zh_CN.gbk Linux VNC sessions)
        banner.encode("gbk")
        # _safe_print must also survive strict ASCII / POSIX C locale stdout
        import io
        raw_buf = io.BytesIO()
        ascii_out = io.TextIOWrapper(raw_buf, encoding="ascii")
        with patch("sys.stdout", ascii_out):
            server_cli._safe_print(banner)
        ascii_out.flush()
        self.assertIn(b"spw_sample_token_1234567890", raw_buf.getvalue())


if __name__ == "__main__":
    unittest.main()
