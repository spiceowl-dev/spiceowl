"""Tests for the headless local SpiceOwl Connector, CORS pairing flow, and spiceowl:// URI registration."""

from __future__ import annotations

import errno
import http.client
import io
import json
import os
import plistlib
import re
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from spiceowl import connector as connector_mod
from spiceowl.cli import main as cli_main
from spiceowl.connector import (
    CONNECTOR_FALLBACK_PORTS,
    cleanup_connector_runtime_files,
    connector_status,
    describe_local_io_error,
    install_connector,
    parse_connector_uri,
    select_connector_port,
    uninstall_connector,
    write_connector_runtime_files,
)
from spiceowl.domain.common import DomainError
from spiceowl.service import Controller
from spiceowl.web import server as web_server
from spiceowl.web.server import make_server


OFFICIAL_ORIGIN = "https://spiceowl-dev.github.io"
EVIL_ORIGIN = "https://evil.example"


class TestLocalConnectorAndPairing(unittest.TestCase):
    def test_uri_scheme_parser(self) -> None:
        self.assertEqual(parse_connector_uri("spiceowl://start"), {"scheme": "spiceowl", "action": "start"})
        self.assertEqual(parse_connector_uri("spiceowl://connect"), {"scheme": "spiceowl", "action": "connect"})
        self.assertEqual(parse_connector_uri("SPICEOWL://status"), {"scheme": "spiceowl", "action": "status"})
        for bad in ("", "http://127.0.0.1:8765", "spiceowl://delete-all", "javascript:alert(1)"):
            with self.assertRaises(DomainError):
                parse_connector_uri(bad)

    def test_cross_platform_connector_installer_artifacts(self) -> None:
        with tempfile.TemporaryDirectory(prefix="spiceowl-conn-inst-") as tmp:
            root = Path(tmp)
            home = root / "home"
            data = root / "data"

            # macOS .app bundle + LaunchAgent plist
            mac = install_connector(port=8765, data_dir=data, autostart=True, home_dir=home, platform_override="macos")
            self.assertIn("readiness", mac)
            self.assertIn("python_version", mac["readiness"])
            app_dir = Path(mac["app_bundle"])
            launcher_text = (app_dir / "Contents" / "MacOS" / "spiceowl-connector").read_text(encoding="utf-8")
            self.assertIn("spiceowl://*)", launcher_text)
            self.assertIn("export PATH=", launcher_text)
            plist = plistlib.loads((app_dir / "Contents" / "Info.plist").read_bytes())
            self.assertEqual(plist["CFBundleURLTypes"][0]["CFBundleURLSchemes"], ["spiceowl"])
            self.assertTrue(plist["LSBackgroundOnly"])
            self.assertTrue(Path(mac["autostart_path"]).is_file())
            agent_plist = plistlib.loads(Path(mac["autostart_path"]).read_bytes())
            self.assertIn("PATH", agent_plist.get("EnvironmentVariables", {}))
            un_mac = uninstall_connector(home_dir=home, platform_override="macos")
            self.assertEqual(len(un_mac["removed"]), 2)
            self.assertFalse(app_dir.exists())

            # Linux .desktop + autostart
            lin = install_connector(port=8765, data_dir=data, autostart=True, home_dir=home, platform_override="linux")
            self.assertIn("x-scheme-handler/spiceowl", Path(lin["desktop_file"]).read_text(encoding="utf-8"))
            self.assertTrue(Path(lin["autostart_path"]).is_file())
            un_lin = uninstall_connector(home_dir=home, platform_override="linux")
            self.assertEqual(len(un_lin["removed"]), 2)

            # Windows HKCU registry key generation (dry_run works on all OSes)
            win = install_connector(port=8765, data_dir=data, autostart=True, home_dir=home, platform_override="windows", dry_run=True)
            self.assertIn(r"HKCU\Software\Classes\spiceowl\shell\open\command", win["registry_keys"])
            self.assertIn("-X utf8", win["registry_keys"][r"HKCU\Software\Classes\spiceowl\shell\open\command"])
            self.assertIn("connector handle-uri", win["registry_keys"][r"HKCU\Software\Classes\spiceowl\shell\open\command"])
            self.assertIn("-X utf8", win["autostart_command"])
            self.assertIn("--headless", win["autostart_command"])

    def test_connector_health_cors_and_pairing_security_boundary(self) -> None:
        with tempfile.TemporaryDirectory(prefix="spiceowl-conn-srv-") as tmp:
            ctrl = Controller(tmp, agent_mode="standalone")
            srv = make_server(ctrl, port=0, enable_direct_exec=True)
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                port = srv.server_address[1]

                def raw_req(method: str, path: str, headers: dict | None = None, body: dict | None = None):
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                    hdrs = dict(headers or {})
                    payload = None
                    if body is not None:
                        hdrs["Content-Type"] = "application/json"
                        payload = json.dumps(body).encode("utf-8")
                    conn.request(method, path, body=payload, headers=hdrs)
                    resp = conn.getresponse()
                    raw_body = resp.read()
                    resp_headers = {k.lower(): v for k, v in resp.getheaders()}
                    conn.close()
                    return resp.status, resp_headers, raw_body

                # 1. GET /health succeeds for official github.io origin and returns CORS + PNA headers
                st, hdrs, raw = raw_req("GET", "/health", {"Origin": OFFICIAL_ORIGIN})
                self.assertEqual(st, 200)
                self.assertEqual(hdrs.get("access-control-allow-origin"), OFFICIAL_ORIGIN)
                self.assertEqual(hdrs.get("access-control-allow-private-network"), "true")
                health = json.loads(raw.decode("utf-8"))
                self.assertTrue(health["ok"])
                self.assertEqual(health["product"], "spiceowl")
                self.assertTrue(health.get("capabilities", {}).get("ssh_setup"))

                # 1b. GET /ssh/setup succeeds from loopback popup with official target origin
                st, _, ssh_html_bytes = raw_req("GET", f"/ssh/setup?origin={OFFICIAL_ORIGIN}")
                self.assertEqual(st, 200)
                ssh_html = ssh_html_bytes.decode("utf-8")
                self.assertIn("/ssh/setup/action", ssh_html)
                self.assertIn("SpiceOwl", ssh_html)
                self.assertEqual(raw_req("GET", f"/ssh/setup?origin={EVIL_ORIGIN}")[0], 403)

                # 2. Foreign origin is STRICTLY rejected on /health, OPTIONS, /api/state, and /connect
                self.assertEqual(raw_req("GET", "/health", {"Origin": EVIL_ORIGIN})[0], 403)
                self.assertEqual(raw_req("OPTIONS", "/api/state", {"Origin": EVIL_ORIGIN})[0], 403)
                self.assertEqual(raw_req("GET", "/api/state", {"Origin": EVIL_ORIGIN})[0], 403)
                self.assertEqual(raw_req("GET", f"/connect?origin={EVIL_ORIGIN}")[0], 403)

                # 3. OPTIONS preflight succeeds for official origin with Private Network Access header
                st, hdrs, _ = raw_req("OPTIONS", "/api/state", {"Origin": OFFICIAL_ORIGIN})
                self.assertEqual(st, 204)
                self.assertEqual(hdrs.get("access-control-allow-origin"), OFFICIAL_ORIGIN)
                self.assertEqual(hdrs.get("access-control-allow-private-network"), "true")
                self.assertIn("X-SpiceOwl-Token", hdrs.get("access-control-allow-headers", ""))

                # 4. Unpaired official origin CANNOT read /api/state without the paired token!
                self.assertEqual(raw_req("GET", "/api/state", {"Origin": OFFICIAL_ORIGIN})[0], 403)

                # 5. User completes 1-click pairing popup on loopback /connect -> /connect/approve
                st, _, html_bytes = raw_req("GET", f"/connect?origin={OFFICIAL_ORIGIN}")
                self.assertEqual(st, 200)
                html = html_bytes.decode("utf-8")
                m = re.search(r'const nonce = "([^"]+)"', html)
                self.assertIsNotNone(m)
                nonce = m.group(1)

                st, _, appr_raw = raw_req(
                    "POST",
                    "/connect/approve",
                    {"Origin": f"http://127.0.0.1:{port}"},
                    {"origin": OFFICIAL_ORIGIN, "nonce": nonce},
                )
                self.assertEqual(st, 200)
                appr_data = json.loads(appr_raw.decode("utf-8"))
                token = appr_data["token"]
                self.assertTrue(len(token) >= 20)
                self.assertTrue(appr_data.get("capabilities", {}).get("remote_tunnel"))

                # Replaying the one-time nonce must fail!
                self.assertEqual(
                    raw_req(
                        "POST",
                        "/connect/approve",
                        {"Origin": f"http://127.0.0.1:{port}"},
                        {"origin": OFFICIAL_ORIGIN, "nonce": nonce},
                    )[0],
                    403,
                )

                # 6. Paired official origin can now read /api/state and mutate /api/direct/watch-policy
                st, hdrs, state_raw = raw_req(
                    "GET",
                    "/api/state",
                    {"Origin": OFFICIAL_ORIGIN, "X-SpiceOwl-Token": token},
                )
                self.assertEqual(st, 200)
                self.assertEqual(hdrs.get("access-control-allow-origin"), OFFICIAL_ORIGIN)
                self.assertIn("version", json.loads(state_raw.decode("utf-8")))

                st, hdrs, pol_raw = raw_req(
                    "POST",
                    "/api/direct/watch-policy",
                    {"Origin": OFFICIAL_ORIGIN, "X-SpiceOwl-Token": token},
                    {"enabled": True, "queue_timeout_seconds": 600},
                )
                self.assertEqual(st, 200)
                self.assertTrue(json.loads(pol_raw.decode("utf-8"))["policy"]["enabled"])
            finally:
                srv.shutdown()
                srv.server_close()
                ctrl.close()

    def test_local_io_error_diagnostics_surface_windows_and_posix_causes(self) -> None:
        win_10013 = PermissionError(errno.EACCES, "forbidden", None)
        win_10013.winerror = 10013
        desc_10013 = describe_local_io_error(win_10013, port=8765)
        self.assertEqual(desc_10013["code"], "local_io_error")
        self.assertEqual(desc_10013["winerror"], 10013)
        self.assertEqual(desc_10013["port"], 8765)
        self.assertIn("WinError 10013", desc_10013["message"])
        self.assertIn("excludedportrange", desc_10013["message"])

        win_10048 = OSError(errno.EADDRINUSE, "in use")
        win_10048.winerror = 10048
        desc_10048 = describe_local_io_error(win_10048, port=8765)
        self.assertEqual(desc_10048["code"], "local_io_error")
        self.assertEqual(desc_10048["winerror"], 10048)
        self.assertIn("already in use", desc_10048["message"])

        # CLI serve surfaces structured error details instead of hiding the OS cause
        with tempfile.TemporaryDirectory(prefix="spiceowl-cli-err-") as tmp:
            stderr_buf = io.StringIO()
            with patch.object(web_server, "make_server", side_effect=win_10013), \
                    patch("sys.stderr", stderr_buf):
                rc = cli_main.main(["--data-dir", tmp, "serve", "--port", "9999"])
            self.assertEqual(rc, 1)
            payload = json.loads(stderr_buf.getvalue().strip())
            self.assertEqual(payload["error"]["code"], "local_io_error")
            self.assertEqual(payload["error"]["winerror"], 10013)
            self.assertEqual(payload["error"]["port"], 9999)
            self.assertNotIn(tmp, payload["error"]["message"])

    def test_connector_fallback_port_selection_and_headless_retry(self) -> None:
        win_10013 = PermissionError(errno.EACCES, "forbidden")
        win_10013.winerror = 10013

        def fake_probe(port: int):
            if port == 8765:
                return False, win_10013
            return True, None

        with patch.object(connector_mod, "probe_port_bindable", side_effect=fake_probe):
            chosen, skipped = select_connector_port(8765, allow_fallback=True)
            self.assertEqual(chosen, CONNECTOR_FALLBACK_PORTS[1])
            self.assertEqual(len(skipped), 1)
            self.assertEqual(skipped[0]["winerror"], 10013)

            # Custom non-default ports never silently switch ports
            chosen_custom, skipped_custom = select_connector_port(9123, allow_fallback=True)
            self.assertEqual(chosen_custom, 9123)
            self.assertEqual(skipped_custom, [])

        # End-to-end CLI serve --headless retries on fallback port and manages PID/port files
        with tempfile.TemporaryDirectory(prefix="spiceowl-headless-fb-") as tmp:
            real_make_server = web_server.make_server
            calls: list[int] = []

            class DummyServer:
                def __init__(self, port: int):
                    self.server_address = ("127.0.0.1", port)
                    self.closed = False
                    self.observed_pid_file = None
                    self.observed_port_file = None

                def __enter__(self):
                    return self

                def __exit__(self, *_):
                    self.closed = True

                def serve_forever(self):
                    self.observed_pid_file = (Path(tmp) / "connector.pid").read_text(encoding="utf-8").strip()
                    self.observed_port_file = (Path(tmp) / "connector.port").read_text(encoding="utf-8").strip()
                    raise KeyboardInterrupt()

            created: list[DummyServer] = []

            def fake_make_server(app, port=0, **kwargs):
                calls.append(port)
                if port == 8765:
                    raise win_10013
                srv = DummyServer(port)
                created.append(srv)
                return srv

            stdout_buf, stderr_buf = io.StringIO(), io.StringIO()
            with patch.object(web_server, "make_server", side_effect=fake_make_server), \
                    patch("sys.stdout", stdout_buf), \
                    patch("sys.stderr", stderr_buf):
                rc = cli_main.main(["--data-dir", tmp, "serve", "--port", "8765", "--headless"])
            self.assertEqual(rc, 0)
            self.assertEqual(calls, [8765, CONNECTOR_FALLBACK_PORTS[1]])
            self.assertEqual(created[0].observed_pid_file, str(os.getpid()))
            self.assertEqual(created[0].observed_port_file, str(CONNECTOR_FALLBACK_PORTS[1]))
            self.assertIn(f"http://127.0.0.1:{CONNECTOR_FALLBACK_PORTS[1]}", stdout_buf.getvalue())
            self.assertFalse((Path(tmp) / "connector.pid").exists())
            self.assertFalse((Path(tmp) / "connector.port").exists())

            # Real make_server cleans up CodexBridge lock if _LoopbackHTTPServer bind fails
            with Controller(tmp, agent_mode="standalone") as ctrl:
                with patch.object(web_server, "_LoopbackHTTPServer", side_effect=win_10013):
                    with self.assertRaises(PermissionError):
                        real_make_server(ctrl, port=8765)
                self.assertIsNone(ctrl.codex)
                # Subsequent bind on port 0 succeeds cleanly without codex_session_busy
                with real_make_server(ctrl, port=0) as srv:
                    self.assertEqual(srv.server_name, "127.0.0.1")
                    self.assertGreater(srv.server_address[1], 0)

    def test_connector_runtime_files_status_and_windows_process_discovery(self) -> None:
        with tempfile.TemporaryDirectory(prefix="spiceowl-conn-meta-") as tmp:
            root = Path(tmp)
            write_connector_runtime_files(root, 18765, pid=424242)
            self.assertEqual((root / "connector.port").read_text(encoding="utf-8").strip(), "18765")
            self.assertEqual((root / "connector.pid").read_text(encoding="utf-8").strip(), "424242")
            # Cleanup with a different PID must NOT remove another process's markers
            cleanup_connector_runtime_files(root, 18765, pid=111111)
            self.assertTrue((root / "connector.port").is_file())
            # Cleanup with matching PID removes markers
            cleanup_connector_runtime_files(root, 18765, pid=424242)
            self.assertFalse((root / "connector.pid").exists())
            self.assertFalse((root / "connector.port").exists())

            # connector_status finds a live connector on a fallback port
            write_connector_runtime_files(root, 18765, pid=999)
            def fake_health(port: int, *, timeout: float = 1.2):
                if port == 18765:
                    return {"running": True, "port": 18765, "url": "http://127.0.0.1:18765", "health": {"ok": True}}
                return {"running": False, "port": port, "url": f"http://127.0.0.1:{port}", "health": None}

            with patch.object(connector_mod, "connector_health", side_effect=fake_health):
                st = connector_status(port=8765, data_dir=root)
                self.assertTrue(st["running"])
                self.assertEqual(st["port"], 18765)
                self.assertEqual(st["url"], "http://127.0.0.1:18765")

        # Windows CIM discovery strictly matches headless spiceowl serve on target ports
        fake_ps = subprocess.CompletedProcess(
            args=["powershell"],
            returncode=0,
            stdout=(
                "1234 C:\\Users\\u\\AppData\\Local\\SpiceOwl\\venv\\Scripts\\pythonw.exe -m spiceowl serve --port 8765 --headless --enable-direct-exec\n"
                "5678 C:\\Windows\\System32\\notepad.exe --port 8765\n"
                "9012 C:\\Python312\\python.exe -m spiceowl serve --port 9999 --headless\n"
            ),
            stderr="",
        )
        with patch.object(connector_mod, "IS_WINDOWS", True), \
                patch.object(connector_mod.subprocess, "run", return_value=fake_ps):
            self.assertEqual(connector_mod._discover_headless_connector_pids((8765, 18765)), [1234])

        # _LoopbackHTTPServer avoids socket.getfqdn DNS stalls on bind
        with patch.object(socket, "getfqdn", side_effect=AssertionError("must not call getfqdn")):
            with web_server._LoopbackHTTPServer(("127.0.0.1", 0), web_server.BaseHTTPRequestHandler) as srv:
                self.assertEqual(srv.server_name, "127.0.0.1")
                self.assertEqual(srv.allow_reuse_address, not web_server.IS_WINDOWS)

    def test_ensure_headless_stdio_handles_pythonw_none_streams(self):
        from spiceowl.cli.main import _ensure_headless_stdio

        with tempfile.TemporaryDirectory(prefix="spiceowl-pythonw-") as tmp:
            root = Path(tmp)
            orig_out, orig_err = sys.stdout, sys.stderr
            fh = None
            try:
                sys.stdout = None
                sys.stderr = None
                fh = _ensure_headless_stdio(root)
                self.assertIsNotNone(fh)
                self.assertIs(sys.stdout, fh)
                self.assertIs(sys.stderr, fh)
                sys.stderr.write("pythonw diagnostic line\n")
                sys.stderr.flush()
            finally:
                sys.stdout = orig_out
                sys.stderr = orig_err
                if fh is not None:
                    fh.close()
            log_text = (root / "connector.log").read_text(encoding="utf-8")
            self.assertIn("pythonw diagnostic line", log_text)


if __name__ == "__main__":
    unittest.main()
