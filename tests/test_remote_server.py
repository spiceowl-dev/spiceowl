"""Tests for zero-config `spiceowl-server` remote server mode, persistent login token, and web auth."""

from __future__ import annotations

import errno
import http.client
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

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

            # On Windows, ProxyCommand MUST use Windows double-quoting (never POSIX single quotes `'...'`)
            with patch.object(remote_client, "IS_WINDOWS", True):
                argv_win_2hop = remote_client.build_ssh_tunnel_argv(
                    prof_2hop,
                    54321,
                    ssh_executable=r"C:\Program Files\Git\usr\bin\ssh.exe",
                )
            proxy_opt = next(arg for arg in argv_win_2hop if arg.startswith("ProxyCommand="))
            self.assertNotIn("'", proxy_opt)
            self.assertIn('"C:\\Program Files\\Git\\usr\\bin\\ssh.exe"', proxy_opt)
            self.assertIn("%h:%p", proxy_opt)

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
                self.assertTrue(started["running"], msg=started)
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

    def test_connect_code_auto_inference_and_ssh_stderr_classification(self) -> None:
        with tempfile.TemporaryDirectory(prefix="spiceowl-autoconf-") as tmp:
            root = Path(tmp)
            reg_path = root / "servers.json"
            ssh_cfg = root / "ssh_config"
            ssh_cfg.write_text(
                "Host lab-eda\n"
                "  HostName 10.20.30.40\n"
                "  User alice\n"
                "  ProxyJump alice@10.0.0.1\n",
                encoding="utf-8",
            )
            tok = "spw_autoconf_token_1234567890"
            code = remote_client.encode_connect_code(
                name="lab-eda",
                host="10.20.30.40",
                ips=["10.20.30.40", "192.168.10.40"],
                user="alice",
                port=18765,
                token=tok,
            )
            self.assertTrue(code.startswith(remote_client.CONNECT_CODE_PREFIX))
            self.assertTrue(remote_client.looks_like_connect_code(code))

            # Connect code auto-inherits ProxyJump from ~/.ssh/config
            spec = remote_client.infer_connection_spec(
                connect_code=code,
                registry_path=reg_path,
                ssh_config_path=ssh_cfg,
            )
            self.assertEqual(spec["name"], "lab-eda")
            self.assertEqual(spec["remote_port"], 18765)
            self.assertEqual(spec["token"], tok)
            self.assertEqual(spec["jump_host"], "alice@10.0.0.1")
            self.assertEqual(spec["jump_source"], "ssh_config")

            # Save once -> later user only enters port + token!
            remote_client.add_server_profile(
                connect_code=code,
                registry_path=reg_path,
                ssh_config_path=ssh_cfg,
            )
            spec_port_only = remote_client.infer_connection_spec(
                remote_port=28765,
                token="spw_rotated_token_9876543210",
                registry_path=reg_path,
                ssh_config_path=ssh_cfg,
            )
            self.assertEqual(spec_port_only["name"], "lab-eda")
            self.assertEqual(spec_port_only["ssh_target"], "alice@10.20.30.40")
            self.assertEqual(spec_port_only["jump_host"], "alice@10.0.0.1")
            self.assertEqual(spec_port_only["remote_port"], 28765)
            self.assertEqual(spec_port_only["token"], "spw_rotated_token_9876543210")

            # New server in the same lab auto-inherits last_jump_host even without ~/.ssh/config entry
            code2 = remote_client.encode_connect_code(
                name="lab-gpu2",
                host="10.20.30.55",
                user="alice",
                port=18765,
                token=tok,
            )
            spec2 = remote_client.infer_connection_spec(
                connect_code=code2,
                registry_path=reg_path,
                ssh_config_path=root / "missing_ssh_config",
            )
            self.assertEqual(spec2["jump_host"], "alice@10.0.0.1")
            self.assertEqual(spec2["jump_source"], "last_jump_host")

            # Server banner & jump_host persistence include the connect code
            data_dir = root / "srv_state"
            saved_jump = server_cli.resolve_server_jump_host(data_dir, explicit_jump="10.0.0.1")
            self.assertEqual(saved_jump, "10.0.0.1")
            self.assertEqual(server_cli.resolve_server_jump_host(data_dir), "10.0.0.1")
            banner = server_cli.format_startup_banner(
                port=18765,
                token=tok,
                token_path=data_dir / "server.token",
                data_dir=data_dir,
                lan_ips=["10.20.30.40"],
                hostname="lab-eda",
                username="alice",
                jump_host=saved_jump,
            )
            self.assertIn("spwlink1_", banner)
            self.assertIn("10.0.0.1", banner)

            # SSH stderr classifier catches legacy ssh-rsa, password prompt, and route errors
            c_rsa = remote_client.classify_ssh_stderr(
                "Unable to negotiate with 10.0.0.1 port 22: no matching host key type found. Their offer: ssh-rsa,ssh-dss"
            )
            self.assertTrue(c_rsa["needs_legacy_rsa"])
            c_pw = remote_client.classify_ssh_stderr("alice@10.0.0.1: Permission denied (publickey,password).")
            self.assertTrue(c_pw["needs_password"])
            c_route = remote_client.classify_ssh_stderr("channel 0: open failed: connect failed: No route to host")
            self.assertTrue(c_route["route_failed"])

    def test_connector_remote_connect_api_autoconfig_and_rsa_password_flow(self) -> None:
        with tempfile.TemporaryDirectory(prefix="spiceowl-web-remote-") as tmp:
            root = Path(tmp)
            remote_tok = "spw_remote_api_token_1234567890"
            reg_path = root / "servers.json"
            ssh_dir = root / "ssh"
            ssh_dir.mkdir(mode=0o700)
            (ssh_dir / "config").write_text(
                "Host eda-box\n  HostName 10.99.0.10\n  User bob\n  ProxyJump bob@10.99.0.1\n",
                encoding="utf-8",
            )

            # 1. Start a real remote SpiceOwl Server + a real local Connector
            ctrl_remote = Controller(root / "remote_state", agent_mode="standalone")
            srv_remote = make_server(
                ctrl_remote,
                port=0,
                bind_host="127.0.0.1",
                auth_token=remote_tok,
                remote_server=True,
                owner_user="bob",
            )
            t_rem = threading.Thread(target=srv_remote.serve_forever, daemon=True)
            t_rem.start()

            ctrl_local = Controller(root / "local_state", agent_mode="standalone")
            srv_local = make_server(
                ctrl_local,
                port=0,
                bind_host="127.0.0.1",
                ssh_dir=ssh_dir,
                remote_registry_path=reg_path,
            )
            t_loc = threading.Thread(target=srv_local.serve_forever, daemon=True)
            t_loc.start()

            try:
                rem_port = srv_remote.server_address[1]
                loc_port = srv_local.server_address[1]
                loc_tok = srv_local.spiceowl_token

                # Capabilities check: local Connector exposes remote_tunnel=True; remote server exposes False
                loc_health = remote_client.probe_remote_health(f"http://127.0.0.1:{loc_port}")
                rem_health = remote_client.probe_remote_health(f"http://127.0.0.1:{rem_port}")
                self.assertTrue(loc_health["capabilities"]["remote_tunnel"])
                self.assertFalse(rem_health["capabilities"]["remote_tunnel"])
                # connector_health MUST NOT mistake a forwarded remote server (`server_mode=True`) for the local Connector
                from spiceowl import connector as local_connector
                self.assertTrue(local_connector.connector_health(loc_port)["running"])
                self.assertFalse(local_connector.connector_health(rem_port)["running"])

                # Context endpoint returns ~/.ssh/config aliases
                ctx = remote_client.call_remote_api(
                    f"http://127.0.0.1:{loc_port}", "GET", "/api/remote-connect/context", token=loc_tok
                )
                self.assertTrue(any(a["alias"] == "eda-box" for a in ctx["ssh_aliases"]))

                # Connect via connect code pointing to our real local test remote server -> direct reachability auto-detected
                code_live = remote_client.encode_connect_code(
                    name="local-test-eda",
                    host="127.0.0.1",
                    user="bob",
                    port=rem_port,
                    token=remote_tok,
                )
                conn_res = remote_client.call_remote_api(
                    f"http://127.0.0.1:{loc_port}",
                    "POST",
                    "/api/remote-connect/connect",
                    token=loc_tok,
                    body={"connect_code": code_live, "remember": True},
                )
                self.assertTrue(conn_res["ok"])
                self.assertEqual(conn_res["mode"], "direct")
                self.assertEqual(conn_res["token"], remote_tok)

                # Subsequent connect with ONLY remote_port + token reuses remembered host automatically!
                conn_res2 = remote_client.call_remote_api(
                    f"http://127.0.0.1:{loc_port}",
                    "POST",
                    "/api/remote-connect/connect",
                    token=loc_tok,
                    body={"remote_port": rem_port, "token": remote_tok},
                )
                self.assertTrue(conn_res2["ok"])
                self.assertEqual(conn_res2["profile"]["name"], "local-test-eda")

                # Simulate an SSH-only jump host requiring legacy ssh-rsa + password:
                # 1st attempt reports no matching host key type (ssh-rsa); 2nd reports Permission denied -> needs_password!
                call_log: list[bool] = []

                def fake_ssh_attempt(prof, **kwargs):
                    call_log.append(bool(prof.get("legacy_rsa")))
                    if not prof.get("legacy_rsa"):
                        err = "Unable to negotiate with 10.99.0.1 port 22: no matching host key type found. Their offer: ssh-rsa"
                        return {"ok": False, "stderr": err, "classified": remote_client.classify_ssh_stderr(err)}
                    err = "bob@10.99.0.1: Permission denied (publickey,password)."
                    return {"ok": False, "stderr": err, "classified": remote_client.classify_ssh_stderr(err)}

                with patch.object(remote_client, "_find_direct_reachable_url", return_value=None), \
                        patch.object(remote_client, "_start_ssh_tunnel_attempt", side_effect=fake_ssh_attempt):
                    pw_res = remote_client.call_remote_api(
                        f"http://127.0.0.1:{loc_port}",
                        "POST",
                        "/api/remote-connect/connect",
                        token=loc_tok,
                        body={"ssh_target": "eda-box", "remote_port": 18765, "token": remote_tok},
                    )
                self.assertEqual(call_log, [False, True])
                self.assertFalse(pw_res["ok"])
                self.assertTrue(pw_res["needs_password"])
                self.assertTrue(pw_res["legacy_rsa"])
                self.assertEqual(pw_res["auth_target"], "bob@10.99.0.1")

                # Password submit with deploy_key=True uses ensure_managed_key(key_type='rsa' when legacy_rsa)
                # and only marks key_deployed=True when deploy_public_key returns ok=True.
                deploy_calls: list[dict] = []
                fake_proc = Mock()
                fake_proc.poll.return_value = None
                fake_proc.pid = 42424
                fake_proc.stderr = None

                def fake_ok_tunnel(prof, **kwargs):
                    return {
                        "ok": True,
                        "proc": fake_proc,
                        "local_port": rem_port,
                        "local_url": f"http://127.0.0.1:{rem_port}",
                        "health": rem_health,
                    }

                def fake_ensure_key(ssh_dir=None, *, key_name=None, key_type="ed25519"):
                    deploy_calls.append({"ensure_key_type": key_type})
                    return {"public_key": "ssh-rsa AAAA test-key"}

                def fake_deploy_key(**kwargs):
                    deploy_calls.append({"deploy_kwargs": kwargs})
                    return {"ok": True, "code": "deployed"}

                with patch.object(remote_client, "_find_direct_reachable_url", return_value=None), \
                        patch.object(remote_client, "_start_ssh_tunnel_attempt", side_effect=fake_ok_tunnel), \
                        patch("spiceowl.onboarding.ssh_setup.ensure_managed_key", side_effect=fake_ensure_key), \
                        patch("spiceowl.onboarding.ssh_setup.deploy_public_key", side_effect=fake_deploy_key):
                    ok_pw_res = remote_client.call_remote_api(
                        f"http://127.0.0.1:{loc_port}",
                        "POST",
                        "/api/remote-connect/connect",
                        token=loc_tok,
                        body={
                            "ssh_target": "eda-box",
                            "remote_port": 18765,
                            "token": remote_tok,
                            "legacy_rsa": True,
                            "ssh_password": "one-time-jump-password",
                            "deploy_key": True,
                        },
                    )
                self.assertTrue(ok_pw_res["ok"])
                self.assertTrue(ok_pw_res["key_deployed"])
                self.assertEqual(deploy_calls[0]["ensure_key_type"], "rsa")
                self.assertEqual(deploy_calls[1]["deploy_kwargs"]["hostname"], "10.99.0.1")
                self.assertEqual(deploy_calls[1]["deploy_kwargs"]["username"], "bob")
                self.assertTrue(deploy_calls[1]["deploy_kwargs"]["legacy_rsa"])

                # Disconnect endpoint cleanly closes tunnels
                disc_res = remote_client.call_remote_api(
                    f"http://127.0.0.1:{loc_port}", "POST", "/api/remote-connect/disconnect", token=loc_tok, body={}
                )
                self.assertIn("closed", disc_res)
            finally:
                srv_local.shutdown()
                srv_local.server_close()
                ctrl_local.close()
                srv_remote.shutdown()
                srv_remote.server_close()
                ctrl_remote.close()

    @unittest.skipIf(IS_WINDOWS, "Shared POSIX lab installer & multi-user daemon test targets Linux/macOS")
    def test_multiuser_port_pool_isolation_and_shared_lab_installer(self) -> None:
        with tempfile.TemporaryDirectory(prefix="spiceowl-lab-shared-") as tmp:
            root = Path(tmp)

            # 1. Deterministic per-user high-port pools prevent collisions and never fight over 8765
            p_alice = server_cli.select_server_candidate_ports(None, username="alice")
            p_bob = server_cli.select_server_candidate_ports(None, username="bob")
            self.assertGreaterEqual(len(p_alice), 65)
            self.assertEqual(p_alice[-1], 0)
            self.assertNotEqual(p_alice[0], p_bob[0])
            self.assertNotIn(8765, p_alice)
            self.assertEqual(p_alice[0], server_cli.derive_user_port("alice"))
            # Explicit --port 8765 is still honored verbatim
            self.assertEqual(server_cli.select_server_candidate_ports(8765, username="alice"), (8765,))
            # Remembered last_port in 18800..27799 is tried first on restart, while legacy 8765 auto-migrates
            s_dir = root / "remember_port"
            s_dir.mkdir()
            (s_dir / server_cli.LAST_PORT_FILENAME).write_text("8765\n", encoding="utf-8")
            self.assertEqual(
                server_cli.select_server_candidate_ports(None, state_dir=s_dir, username="alice")[0],
                server_cli.derive_user_port("alice"),
            )
            (s_dir / server_cli.LAST_PORT_FILENAME).write_text("21234\n", encoding="utf-8")
            self.assertEqual(server_cli.select_server_candidate_ports(None, state_dir=s_dir, username="alice")[0], 21234)

            # 2. Two independent users running daemons concurrently stay strictly isolated
            user_a = root / "user_a_state"
            user_b = root / "user_b_state"
            started_a = server_cli.start_server_daemon(port=0, data_dir=user_a)
            started_b = None
            try:
                self.assertTrue(started_a["running"], msg=started_a)
                # Before user B starts, user B status MUST be False (never confuses A's daemon for B)
                self.assertFalse(server_cli.server_status(data_dir=user_b)["running"])
                started_b = server_cli.start_server_daemon(port=0, data_dir=user_b)
                self.assertTrue(started_b["running"], msg=started_b)
                self.assertNotEqual(started_a["port"], started_b["port"])
                self.assertNotEqual(started_a["token"], started_b["token"])
                self.assertNotEqual(started_a["pid"], started_b["pid"])
            finally:
                server_cli.stop_server_daemon(data_dir=user_a)
                if started_b:
                    server_cli.stop_server_daemon(data_dir=user_b)

            # 3. End-to-end build_server_bundle -> extract -> run install-shared.sh -> student runs `spiceowl-server code`
            bundle_script = Path(__file__).resolve().parents[1] / "scripts" / "build_server_bundle.py"
            spec = importlib.util.spec_from_file_location("build_server_bundle_shared_test", bundle_script)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            tar_path = root / "spiceowl-server-lite.tar.gz"
            mod.build_bundle(tar_path)

            unpack_dir = root / "unpacked"
            with tarfile.open(tar_path, "r:gz") as tf:
                if sys.version_info >= (3, 12):
                    tf.extractall(unpack_dir, filter="data")
                else:
                    tf.extractall(unpack_dir)
            bundle_dir = unpack_dir / "spiceowl-server-lite"
            self.assertTrue((bundle_dir / "install-shared.sh").is_file())

            shared_prefix = root / "shared_lab"
            inst = subprocess.run(
                [
                    "bash",
                    str(bundle_dir / "install-shared.sh"),
                    "--prefix",
                    str(shared_prefix),
                    "--jump-host",
                    "10.0.0.50",
                    "--python",
                    sys.executable,
                ],
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            self.assertEqual(inst.returncode, 0, msg=inst.stdout + inst.stderr)
            self.assertTrue((shared_prefix / "spiceowl-server").is_file())
            lab_cfg = json.loads((shared_prefix / "lab-config.json").read_text(encoding="utf-8"))
            self.assertEqual(lab_cfg["jump_host"], "10.0.0.50")

            # Student runs the shared launcher directly without unpacking or setting SPICEOWL_JUMP_HOST
            student_state = root / "student_state"
            clean_env = {k: v for k, v in os.environ.items() if not k.startswith("SPICEOWL_")}
            code_run = subprocess.run(
                [str(shared_prefix / "spiceowl-server"), "code", "--data-dir", str(student_state), "--port", "21888"],
                env=clean_env,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            self.assertEqual(code_run.returncode, 0, msg=code_run.stdout + code_run.stderr)
            decoded = remote_client.decode_connect_code(code_run.stdout.strip())
            self.assertEqual(decoded["port"], 21888)
            self.assertEqual(decoded["jump_host"], "10.0.0.50")
            # Connect code is persisted in BOTH server.code and line 2 of server.token
            code_file = student_state / server_cli.CODE_FILENAME
            tok_file = student_state / server_cli.TOKEN_FILENAME
            self.assertTrue(code_file.is_file())
            self.assertEqual(code_file.read_text(encoding="utf-8").strip(), code_run.stdout.strip())
            tok_lines = tok_file.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(tok_lines), 2)
            self.assertTrue(tok_lines[0].startswith("spw_"))
            self.assertEqual(tok_lines[1], code_run.stdout.strip())
            # ensure_server_token cleanly reloads line 1 (raw spw_...) from 2-line server.token
            reloaded_tok, _, _ = server_cli.ensure_server_token(student_state)
            self.assertEqual(reloaded_tok, tok_lines[0])
            # CLI / remote_client can directly decode from server.token, server.code, or connection-info.txt
            info_file = student_state / server_cli.CONNECTION_INFO_FILENAME
            self.assertTrue(info_file.is_file())
            info_text = info_file.read_text(encoding="utf-8")
            self.assertIn(code_run.stdout.strip(), info_text)
            self.assertIn(tok_lines[0], info_text)
            self.assertTrue(remote_client.looks_like_connect_code(str(tok_file)))
            self.assertTrue(remote_client.looks_like_connect_code(str(info_file)))
            self.assertEqual(remote_client.decode_connect_code(str(tok_file))["port"], 21888)
            self.assertEqual(remote_client.decode_connect_code(str(code_file))["jump_host"], "10.0.0.50")
            self.assertEqual(remote_client.decode_connect_code(str(info_file))["port"], 21888)
            # `spiceowl-server info` prints the saved connection summary
            info_run = subprocess.run(
                [str(shared_prefix / "spiceowl-server"), "info", "--data-dir", str(student_state)],
                env=clean_env,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            self.assertEqual(info_run.returncode, 0, msg=info_run.stdout + info_run.stderr)
            self.assertIn(code_run.stdout.strip(), info_run.stdout)
            # PYTHONDONTWRITEBYTECODE=1 ensures shared read-only dir stays free of __pycache__
            self.assertEqual(list(shared_prefix.rglob("__pycache__")), [])

    def test_short_code_custom_password_owner_check_rate_limit_and_local_only(self) -> None:
        from spiceowl import server_auth

        with tempfile.TemporaryDirectory(prefix="spiceowl-auth-hardened-") as tmp:
            root = Path(tmp)
            srv_state = root / "srv_state"
            token, _, _ = server_cli.ensure_server_token(srv_state)
            auth_cfg, auth_path, created = server_auth.ensure_auth_config(srv_state)
            self.assertTrue(created)
            self.assertEqual(auth_cfg["mode"], "short_code")
            short_code = auth_cfg["short_code_display"]
            self.assertRegex(short_code, r"^[23456789ABCDEFGHJKMNPQRSTUVWXYZ]{4}-[23456789ABCDEFGHJKMNPQRSTUVWXYZ]{4}$")
            for ambiguous in ("0", "O", "1", "I", "L"):
                self.assertNotIn(ambiguous, short_code)

            # Auto-port inference from username (zero manual port entry!)
            reg_path = root / "servers.json"
            spec_auto = remote_client.infer_connection_spec(
                ssh_target="alice@10.20.30.40",
                token=short_code,
                registry_path=reg_path,
                ssh_config_path=root / "no_ssh_cfg",
            )
            self.assertEqual(spec_auto["remote_port"], server_auth.derive_user_port("alice"))
            self.assertEqual(spec_auto["expected_user"], "alice")
            self.assertFalse(spec_auto["port_explicit"])

            # Start real remote server with custom rate limiter + explicit owner_user="alice" + local-only bind
            clock = {"t": 1000.0}
            limiter = server_auth.LoginRateLimiter(
                max_failures=3,
                window_seconds=60.0,
                base_lockout_seconds=30.0,
                time_fn=lambda: clock["t"],
            )
            ctrl = Controller(srv_state, agent_mode="standalone")
            srv = make_server(
                ctrl,
                port=0,
                bind_host="127.0.0.1",
                auth_token=token,
                remote_server=True,
                owner_user="alice",
                owner_hostname="lab-node-7",
                rate_limiter=limiter,
            )
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                port = srv.server_address[1]
                base_url = f"http://127.0.0.1:{port}"

                # /health shows auth_mode & local_only without leaking owner_user
                health = remote_client.probe_remote_health(base_url)
                self.assertIsNotNone(health)
                self.assertEqual(health["auth_mode"], "short_code")
                self.assertTrue(health["local_only"])
                self.assertNotIn("owner_user", health)

                # Short code login accepts lowercase & spaces, returns high-entropy session_token & owner_user
                typed_code = short_code.lower().replace("-", " ")
                res_sc = remote_client.verify_remote_token(base_url, typed_code, expected_user="alice")
                self.assertTrue(res_sc["authenticated"])
                self.assertEqual(res_sc["auth_mode"], "short_code")
                self.assertEqual(res_sc["owner_user"], "alice")
                self.assertEqual(res_sc["session_token"], token)

                # Short code is NOT accepted directly as an API Bearer header (only session_token is!)
                with self.assertRaises(server_cli.DomainError) as ctx_direct:
                    remote_client.call_remote_api(base_url, "GET", "/api/state", token=short_code)
                self.assertEqual(ctx_direct.exception.code, "auth_required")
                # Exchanged session_token unlocks API
                st_ok = remote_client.call_remote_api(base_url, "GET", "/api/state", token=res_sc["session_token"])
                self.assertEqual(st_ok["owner_user"], "alice")

                # Ownership mismatch blocks connecting to another user's port even with the right secret!
                with self.assertRaises(server_cli.DomainError) as ctx_owner:
                    remote_client.verify_remote_token(base_url, short_code, expected_user="bob")
                self.assertEqual(ctx_owner.exception.code, "server_owner_mismatch")

                # Hot-reload custom password via CLI (`passwd --password-stdin`) without restarting server!
                custom_pw = "My Lab Pass 2026!"
                pw_proc = subprocess.run(
                    [sys.executable, "-m", "spiceowl.server_cli", "passwd", "--data-dir", str(srv_state), "--password-stdin"],
                    input=custom_pw + "\n",
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
                self.assertEqual(pw_proc.returncode, 0, msg=pw_proc.stdout + pw_proc.stderr)
                # Plaintext password MUST NEVER appear on disk!
                raw_auth_text = auth_path.read_text(encoding="utf-8")
                self.assertNotIn(custom_pw, raw_auth_text)
                self.assertIn("pbkdf2_sha256$", raw_auth_text)

                # Running server immediately switches to password mode (old short code rejected, custom password works!)
                health2 = remote_client.probe_remote_health(base_url)
                self.assertEqual(health2["auth_mode"], "password")
                with self.assertRaises(server_cli.DomainError) as ctx_old_sc:
                    remote_client.verify_remote_token(base_url, short_code, expected_user="alice")
                self.assertEqual(ctx_old_sc.exception.code, "auth_required")

                res_pw = remote_client.verify_remote_token(base_url, custom_pw, expected_user="alice")
                self.assertTrue(res_pw["authenticated"])
                self.assertEqual(res_pw["auth_mode"], "password")
                self.assertEqual(res_pw["session_token"], token)

                # RemoteTunnelManager exchanges custom password for session_token and NEVER saves raw password!
                mgr = remote_client.RemoteTunnelManager(registry_path=reg_path, ssh_config_path=root / "no_ssh_cfg")
                try:
                    conn = mgr.connect(
                        url=base_url,
                        token=custom_pw,
                        expected_user="alice",
                        remember=True,
                    )
                    self.assertTrue(conn["ok"])
                    self.assertEqual(conn["token"], token)
                    self.assertEqual(conn["owner_user"], "alice")
                    saved_json = reg_path.read_text(encoding="utf-8")
                    self.assertNotIn(custom_pw, saved_json)
                    self.assertIn(token, saved_json)
                finally:
                    mgr.close_all()

                # Login failure rate limiting triggers HTTP 429 + Retry-After after 3 failures
                for attempt_idx in range(2):
                    with self.assertRaises(server_cli.DomainError) as ctx_fail:
                        remote_client.verify_remote_token(base_url, f"wrong-pass-{attempt_idx}")
                    self.assertEqual(ctx_fail.exception.code, "auth_required")
                # 3rd failure locks out immediately
                conn_http = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn_http.request(
                    "POST",
                    "/api/auth/verify",
                    body=json.dumps({"secret": "wrong-pass-final"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                )
                resp_rl = conn_http.getresponse()
                body_rl = json.loads(resp_rl.read().decode("utf-8"))
                retry_hdr = resp_rl.getheader("Retry-After")
                conn_http.close()
                self.assertEqual(resp_rl.status, 429)
                self.assertEqual(body_rl["error"]["code"], "rate_limited")
                self.assertIsNotNone(retry_hdr)
                self.assertGreaterEqual(int(retry_hdr), 1)
                # Even valid password is blocked while locked out
                with self.assertRaises(server_cli.DomainError) as ctx_locked:
                    remote_client.verify_remote_token(base_url, custom_pw, expected_user="alice")
                self.assertEqual(ctx_locked.exception.code, "rate_limited")
                # After lockout expires, valid password succeeds again
                clock["t"] += 35.0
                res_after = remote_client.verify_remote_token(base_url, custom_pw, expected_user="alice")
                self.assertTrue(res_after["authenticated"])

                # `passwd --clear` reverts cleanly to a fresh 8-char short code
                clr_proc = subprocess.run(
                    [sys.executable, "-m", "spiceowl.server_cli", "passwd", "--data-dir", str(srv_state), "--clear"],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
                self.assertEqual(clr_proc.returncode, 0, msg=clr_proc.stdout + clr_proc.stderr)
                new_cfg = server_auth.load_auth_config(srv_state)
                self.assertEqual(new_cfg["mode"], "short_code")
                self.assertNotEqual(new_cfg["short_code_display"], short_code)
            finally:
                srv.shutdown()
                srv.server_close()
                ctrl.close()

            # --local-only connect code sets lo=1 and chooses proxy_jump over jump_direct
            lo_code = remote_client.encode_connect_code(
                name="lab-lo",
                host="10.20.30.40",
                user="alice",
                port=21234,
                token=token,
                jump_host="10.0.0.1",
                local_only=True,
            )
            lo_dec = remote_client.decode_connect_code(lo_code)
            self.assertTrue(lo_dec["local_only"])
            lo_spec = remote_client.infer_connection_spec(
                connect_code=lo_code,
                registry_path=root / "empty_reg.json",
                ssh_config_path=root / "no_ssh_cfg",
            )
            self.assertTrue(lo_spec["local_only"])
            self.assertEqual(lo_spec["tunnel_mode"], "proxy_jump")
            self.assertIsNone(lo_spec["direct_url"])

            # Banner in local-only password mode hides LAN URLs and never leaks plaintext password
            lo_banner = server_cli.format_startup_banner(
                port=21234,
                token=token,
                token_path=srv_state / "server.token",
                data_dir=srv_state,
                lan_ips=["10.20.30.40"],
                hostname="lab-lo",
                username="alice",
                auth_mode="password",
                bind_host="127.0.0.1",
            )
            self.assertNotIn("http://10.20.30.40:21234", lo_banner)
            self.assertIn("--local-only", lo_banner)
            self.assertIn("自定义密码", lo_banner)
            lo_banner.encode("gbk")

            # macOS `.local` mDNS regression guard: detect_lan_ipv4 must NOT block on `.local` getaddrinfo
            with patch("socket.gethostname", return_value="Mac-ci-runner.local"), \
                    patch("socket.getaddrinfo", side_effect=AssertionError("must not call blocking .local mDNS")):
                ips = server_cli.detect_lan_ipv4()
                self.assertIsInstance(ips, list)

            # Top-level flags placed before a subcommand must not be clobbered by subparser defaults.
            parsed = server_cli.build_parser().parse_args(
                ["--local-only", "--data-dir", "/tmp/custom-spw", "--port", "19999", "--jump-host", "10.0.0.1", "start"]
            )
            self.assertEqual(parsed.action, "start")
            self.assertTrue(parsed.local_only)
            self.assertEqual(parsed.data_dir, "/tmp/custom-spw")
            self.assertEqual(parsed.port, 19999)
            self.assertEqual(parsed.jump_host, "10.0.0.1")


if __name__ == "__main__":
    unittest.main()
