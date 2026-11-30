"""Tests for zero-config `spiceowl-server` remote server mode, persistent login token, and web auth."""

from __future__ import annotations

import errno
import http.client
import importlib.util
import json
import os
from pathlib import Path
import tarfile
import tempfile
import threading
import unittest
from unittest.mock import patch

from spiceowl import remote_client, server_cli
from spiceowl._platform import IS_WINDOWS
from spiceowl.adapters.executors import ssh as ssh_exec
from spiceowl.hosts import HostRegistry
from spiceowl.onboarding import ssh_import
from spiceowl.onboarding_wizard import diagnose_local_environment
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

    @unittest.skipIf(IS_WINDOWS, "Local POSIX /bin/sh transport applies on Linux/macOS servers")
    def test_local_eda_transport_auto_registration_and_zero_ssh_browse(self) -> None:
        self.assertEqual(ssh_exec._ssh_argv(ssh_exec.LOCAL_SSH_TARGET, "echo hi"), ["/bin/sh", "-c", "echo hi"])
        self.assertEqual(ssh_import._build_ssh_argv(ssh_exec.LOCAL_SSH_TARGET), ["/bin/sh", "-s"])

        with tempfile.TemporaryDirectory(prefix="spiceowl-local-eda-") as tmp:
            root = Path(tmp)
            hosts = HostRegistry(root)
            rec = server_cli.register_local_eda_host(hosts, probe=True)
            self.assertIsNotNone(rec)
            self.assertEqual(rec["ssh_target"], ssh_exec.LOCAL_SSH_TARGET)
            self.assertTrue((rec.get("last_probe") or {}).get("identity", {}).get("verified"))

            # Idempotent re-registration reuses the same local host without conflict
            rec2 = server_cli.register_local_eda_host(hosts, probe=False)
            self.assertEqual(rec2["host_id"], rec["host_id"])

            # Onboarding wizard surfaces local host in verified_host_count & local_host_ids
            env = diagnose_local_environment(root, hosts=hosts, ssh_config_path=root / "missing-ssh-config")
            self.assertIn(rec["host_id"], env["workspace"]["local_host_ids"])
            self.assertGreaterEqual(env["workspace"]["verified_host_count"], 1)

            # Library Manager remote browse runs locally with zero SSH
            sample_dir = root / "circuits"
            sample_dir.mkdir()
            (sample_dir / "inv_tb.scs").write_text("simulator lang=spectre\n", encoding="utf-8")
            listing = ssh_import.browse_remote_netlists(ssh_exec.LOCAL_SSH_TARGET, path=str(sample_dir))
            names = [item["name"] for item in listing.get("entries", [])]
            self.assertIn("inv_tb.scs", names)

    def test_thin_remote_client_profiles_tunnel_argv_and_api_discovery(self) -> None:
        with tempfile.TemporaryDirectory(prefix="spiceowl-thin-cli-") as tmp:
            reg_path = Path(tmp) / "servers.json"
            token = "spw_thin_client_test_token_123456"

            added = remote_client.add_server_profile(
                "lab-eda",
                ssh_target="alice@10.20.30.40",
                jump_host="alice@10.0.0.1",
                remote_port=18765,
                token=token,
                legacy_rsa=True,
                registry_path=reg_path,
            )
            self.assertEqual(added["default"], "lab-eda")
            self.assertTrue(added["profile"]["has_token"])
            self.assertNotIn(token, added["profile"]["token"])

            # Verify jump_direct (1-hop) and proxy_jump (2-hop) tunnel argv
            prof = remote_client.resolve_profile("lab-eda", registry_path=reg_path)
            argv_1hop = remote_client.build_ssh_tunnel_argv(prof, 54321, ssh_executable="ssh")
            self.assertIn("HostKeyAlgorithms=+ssh-rsa", argv_1hop)
            self.assertIn("127.0.0.1:54321:10.20.30.40:18765", argv_1hop)
            self.assertEqual(argv_1hop[-1], "alice@10.0.0.1")

            prof_2hop = dict(prof, tunnel_mode="proxy_jump")
            argv_2hop = remote_client.build_ssh_tunnel_argv(prof_2hop, 54321, ssh_executable="ssh")
            self.assertTrue(any(arg.startswith("ProxyCommand=") and "ssh-rsa" in arg for arg in argv_2hop))
            self.assertIn("127.0.0.1:54321:127.0.0.1:18765", argv_2hop)
            self.assertEqual(argv_2hop[-1], "alice@10.20.30.40")

            # Ephemeral port picker returns a free non-privileged port
            ephemeral = remote_client.pick_free_loopback_port()
            self.assertGreater(ephemeral, 1024)

            # Live discovery sync & thin API call against a real remote_server instance
            ctrl = Controller(tmp, agent_mode="standalone")
            srv = make_server(ctrl, port=0, bind_host="127.0.0.1", auth_token=token, remote_server=True)
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                port = srv.server_address[1]
                base_url = f"http://127.0.0.1:{port}"
                remote_client.add_server_profile(
                    "direct-lab",
                    url=base_url,
                    token=token,
                    registry_path=reg_path,
                )
                disc = remote_client.sync_discovery("direct-lab", registry_path=reg_path)
                self.assertEqual(disc["api_version"], "1.0")
                self.assertIn("direct.runs.submit", disc["endpoints"])
                state = remote_client.call_remote_api(base_url, "GET", "/api/state", token=token)
                self.assertTrue(state["server_mode"])
            finally:
                srv.shutdown()
                srv.server_close()
                ctrl.close()

            removed = remote_client.remove_server_profile("direct-lab", registry_path=reg_path)
            self.assertTrue(removed["removed"])

    @unittest.skipIf(IS_WINDOWS, "Daemon lifecycle smoke test targets POSIX Linux/macOS servers")
    def test_server_daemon_start_status_stop_and_bundle_builder(self) -> None:
        with tempfile.TemporaryDirectory(prefix="spiceowl-daemon-") as tmp:
            data_dir = Path(tmp) / "state"
            started = server_cli.start_server_daemon(port=0, data_dir=data_dir)
            try:
                self.assertTrue(started["running"])
                self.assertGreater(int(started["port"]), 0)
                st = server_cli.server_status(data_dir=data_dir)
                self.assertTrue(st["running"])
                self.assertEqual(st["port"], started["port"])
            finally:
                stopped = server_cli.stop_server_daemon(data_dir=data_dir)
            self.assertTrue(stopped["stopped"])
            self.assertFalse(server_cli.server_status(data_dir=data_dir)["running"])

            # Verify formal server bundle script produces a clean <1.5 MiB tarball
            bundle_script = Path(__file__).resolve().parents[1] / "scripts" / "build_server_bundle.py"
            spec = importlib.util.spec_from_file_location("build_server_bundle_test", bundle_script)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            out_tar = Path(tmp) / "spiceowl-server-lite.tar.gz"
            info = mod.build_bundle(out_tar)
            self.assertTrue(out_tar.is_file())
            self.assertLess(info["compressed_bytes"], 1_500_000)
            with tarfile.open(out_tar, "r:gz") as tf:
                names = tf.getnames()
            self.assertIn("spiceowl-server-lite/start-server.sh", names)
            self.assertIn("spiceowl-server-lite/src/spiceowl/server_cli.py", names)
            self.assertFalse(any("__pycache__" in n or "demo-poster-" in n for n in names))


if __name__ == "__main__":
    unittest.main()
