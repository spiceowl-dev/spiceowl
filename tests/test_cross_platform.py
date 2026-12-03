"""Cross-platform compatibility tests and project-wide static POSIX guardrail.

Ensures SpiceOwl's local control plane supports macOS, Linux, and native Windows
without regressions, and prevents new local modules from reintroducing unguarded
POSIX-only calls outside ``spiceowl._platform``.
"""

from __future__ import annotations

import ast
import errno
import importlib.util
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import patch

from spiceowl import _platform
from spiceowl.agent.native_support import transport as native_transport
from spiceowl.codex_bridge import transport as codex_transport


ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = ROOT / "src" / "spiceowl"


def _load_setup_dev():
    spec = importlib.util.spec_from_file_location("setup_dev_xplat", ROOT / "scripts" / "setup_dev.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class PlatformPrimitivesTests(unittest.TestCase):
    def test_venv_executable_and_isolation_kwargs(self):
        self.assertEqual(_platform.venv_executable("/tmp/v", "python", windows=False), Path("/tmp/v/bin/python"))
        self.assertEqual(_platform.venv_executable("/tmp/v", "spiceowl", windows=True), Path("/tmp/v/Scripts/spiceowl.exe"))
        self.assertEqual(_platform.venv_executable("/tmp/v", "spiceowl.exe", windows=True), Path("/tmp/v/Scripts/spiceowl.exe"))
        self.assertEqual(_platform.popen_isolation_kwargs(windows=False), {"start_new_session": True})
        win_iso = _platform.popen_isolation_kwargs(windows=True)
        self.assertIn("creationflags", win_iso)
        self.assertNotIn("start_new_session", win_iso)
        self.assertTrue(win_iso["creationflags"] & 0x08000000)
        self.assertEqual(_platform.windows_no_window_kwargs(windows=False), {})
        self.assertTrue(_platform.windows_no_window_kwargs(windows=True)["creationflags"] & 0x08000000)
        self.assertEqual(
            _platform.windows_batch_argv([r"C:\Users\John Doe\AppData\Roaming\npm\codex.cmd", "app-server"], windows=True)[1:4],
            ["/d", "/c", "call"],
        )
        self.assertEqual(
            _platform.windows_batch_argv([r"C:\Python312\python.exe", "-V"], windows=True),
            [r"C:\Python312\python.exe", "-V"],
        )

    def test_windows_connector_bat_avoids_cmd_quote_stripping_and_stops_before_upgrade(self):
        bat_path = ROOT / "Install SpiceOwl Connector.bat"
        raw = bat_path.read_bytes()
        text = raw.decode("utf-8")
        # Never use `for /f "usebackq" ... (`"%PERM_PY%" -c "..."`)`, which triggers cmd.exe /c quote stripping.
        self.assertNotIn('for /f "usebackq', text.lower())
        # Must pre-stop running Connector before overwriting site-packages on Windows.
        self.assertLess(text.index("connector stop"), text.index("copytree"))
        # Must tolerate locked dirs with dirs_exist_ok=True and verify package import.
        self.assertIn("dirs_exist_ok=True", text)
        self.assertIn("chcp 65001", text)
        self.assertIn("-X utf8", text)
        self.assertIn("SPICEOWL_NO_PAUSE", text)
        self.assertIn("SPICEOWL_NO_BROWSER", text)
        if _platform.IS_WINDOWS:
            with tempfile.TemporaryDirectory(prefix="spiceowl-win-cmd-") as tmp:
                spaced = Path(tmp) / "My Tools"
                spaced.mkdir()
                shim = spaced / "echo_args.cmd"
                shim.write_bytes(b'@echo off\r\necho %1^|%~2\r\n')
                res = subprocess.run(
                    _platform.windows_batch_argv([str(shim), "--flag", "hello world"]),
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=10,
                    **_platform.windows_no_window_kwargs(),
                )
                self.assertEqual(res.returncode, 0, msg=res.stderr)
                self.assertEqual(res.stdout.strip(), "--flag|hello world")

                # Exercise the exact status-file capture pattern used in Install SpiceOwl Connector.bat
                u_dir = Path(tmp) / "用户 测试"
                u_dir.mkdir()
                probe_bat = u_dir / "probe_status.bat"
                probe_bat.write_bytes(
                    b"@echo off\r\n"
                    b"setlocal EnableExtensions\r\n"
                    b'set "STATUS_TMP=%~dp0.install-status.tmp"\r\n'
                    b'"%PERM_PY%" -X utf8 -c "import pathlib, sys; pathlib.Path(sys.argv[1]).write_text(\'http://127.0.0.1:18765\', encoding=\'utf-8\')" "%STATUS_TMP%"\r\n'
                    b'set "CONN_URL="\r\n'
                    b'if exist "%STATUS_TMP%" set /p CONN_URL=<"%STATUS_TMP%"\r\n'
                    b'echo CAPTURED=%CONN_URL%\r\n'
                )
                probe_res = subprocess.run(
                    ["cmd.exe", "/d", "/c", "call", str(probe_bat)],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    env={**os.environ, "PERM_PY": sys.executable},
                    check=False,
                    timeout=10,
                    **_platform.windows_no_window_kwargs(),
                )
                self.assertEqual(probe_res.returncode, 0, msg=probe_res.stderr)
                self.assertIn("CAPTURED=http://127.0.0.1:18765", probe_res.stdout)

    def test_default_state_dir_respects_xdg_and_windows_localappdata(self):
        with patch.dict(os.environ, {"XDG_STATE_HOME": "/custom/state", "LOCALAPPDATA": r"C:\Users\u\AppData\Local"}, clear=False):
            self.assertEqual(_platform.default_state_dir(), Path("/custom/state/spiceowl"))
        env_no_xdg = {k: v for k, v in os.environ.items() if k != "XDG_STATE_HOME"}
        env_no_xdg["LOCALAPPDATA"] = "/fake/localappdata"
        with patch.dict(os.environ, env_no_xdg, clear=True), patch.object(_platform, "IS_WINDOWS", True):
            self.assertEqual(_platform.default_state_dir(), Path("/fake/localappdata/spiceowl"))

    def test_ssh_executable_and_windows_option_filtering(self):
        with patch.dict(os.environ, {"SPICEOWL_SSH_EXECUTABLE": "/custom/bin/ssh"}, clear=False):
            self.assertEqual(_platform.resolve_ssh_executable(windows=True), "/custom/bin/ssh")
        env_clean = {k: v for k, v in os.environ.items() if k != "SPICEOWL_SSH_EXECUTABLE"}
        with patch.dict(os.environ, env_clean, clear=True), \
                patch.object(_platform.shutil, "which", return_value=r"C:\Windows\System32\OpenSSH\ssh.exe"):
            self.assertEqual(_platform.resolve_ssh_executable(windows=True), r"C:\Windows\System32\OpenSSH\ssh.exe")
        base = ("BatchMode=yes", "ControlMaster=no", "ControlPath=none", "ControlPersist=no", "SessionType=default", "ForkAfterAuthentication=no", "StdinNull=no")
        # POSIX preserves all options verbatim
        self.assertEqual(_platform.ssh_client_options(base, windows=False), base)
        # Windows drops OpenSSH 8.7+ options purely (without spawning subprocesses)
        with patch("subprocess.run", side_effect=AssertionError("ssh_client_options must be pure")):
            self.assertEqual(
                _platform.ssh_client_options(base, executable="ssh.exe", windows=True),
                ("BatchMode=yes", "ControlMaster=no", "ControlPath=none", "ControlPersist=no"),
            )

    def test_file_lock_contention_on_current_os(self):
        with tempfile.TemporaryDirectory() as temp:
            lock_path = Path(temp) / "demo.lock"
            with _platform.file_lock(lock_path, nonblocking=True):
                with self.assertRaises(BlockingIOError):
                    with _platform.file_lock(lock_path, nonblocking=True):
                        pass
            # After release, locking succeeds again
            with _platform.file_lock(lock_path, nonblocking=True):
                pass

    def test_windows_msvcrt_lock_emulation(self):
        state = {"locked": False, "calls": []}

        class FakeMsvcrt:
            LK_NBLCK = 2
            LK_UNLCK = 0

            @staticmethod
            def locking(fd, mode, nbytes):
                state["calls"].append((mode, nbytes))
                if mode == FakeMsvcrt.LK_NBLCK:
                    if state["locked"]:
                        raise OSError(errno.EACCES, "locked")
                    state["locked"] = True
                elif mode == FakeMsvcrt.LK_UNLCK:
                    state["locked"] = False

        with tempfile.TemporaryDirectory() as temp:
            lock_path = Path(temp) / "win.lock"
            with patch.object(_platform, "IS_WINDOWS", True), \
                    patch.object(_platform, "msvcrt", FakeMsvcrt):
                with _platform.file_lock(lock_path, nonblocking=True):
                    self.assertTrue(state["locked"])
                    with self.assertRaises(BlockingIOError):
                        with _platform.file_lock(lock_path, nonblocking=True):
                            pass
                self.assertFalse(state["locked"])

    def test_windows_privacy_checks_and_symlink_rejection(self):
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp) / "secret.json"
            target.write_text("{}", encoding="utf-8")
            link = Path(temp) / "link.json"
            link.symlink_to(target)
            # Simulate Windows synthetic mode 0o100666 where group/other bits mirror owner bits
            fake_stat = types.SimpleNamespace(st_mode=stat.S_IFREG | 0o666, st_uid=0)
            with patch.object(_platform, "IS_WINDOWS", True):
                self.assertTrue(_platform.is_owner_private_file(fake_stat))
                self.assertTrue(_platform.is_owner_private_dir(types.SimpleNamespace(st_mode=stat.S_IFDIR | 0o777, st_uid=0)))
                # Symlink must still be refused on Windows
                with self.assertRaises(OSError):
                    _platform.open_readonly_nofollow(link)
                with self.assertRaises(OSError):
                    _platform.open_lock_nofollow(link)
                # Regular file opens cleanly and fsync_dir is a safe no-op
                fd = _platform.open_readonly_nofollow(target)
                os.close(fd)
                _platform.fsync_dir(Path(temp))
                _platform.chmod_private(target, 0o600)

    def test_communicate_bounded_both_selector_and_threaded_modes(self):
        # Windows select()/selectors only accepts sockets, not pipes, so Windows
        # tests the threaded path while POSIX tests both selector and threaded paths.
        modes = (True,) if _platform.IS_WINDOWS else (False, True)
        for use_threads in modes:
            with self.subTest(use_threads=use_threads):
                # 1. Normal stdin -> stdout + stderr echo
                script = (
                    "import sys; data = sys.stdin.buffer.read(); "
                    "sys.stdout.buffer.write(b'OUT:' + data); sys.stdout.buffer.flush(); "
                    "sys.stderr.buffer.write(b'ERR:ok'); sys.stderr.buffer.flush()"
                )
                proc = subprocess.Popen(
                    [sys.executable, "-c", script],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    **_platform.popen_isolation_kwargs(),
                )
                out, err = bytearray(), bytearray()
                try:
                    rc = _platform.communicate_bounded(
                        proc, deadline=time.monotonic() + 5.0, max_output_bytes=4096,
                        stdin_bytes=b"hello-spiceowl", on_stdout=out.extend, on_stderr=err.extend,
                        use_threads=use_threads,
                    )
                finally:
                    if proc.poll() is None:
                        _platform.terminate_process_tree(proc)
                    proc.stdout.close()
                    proc.stderr.close()
                self.assertEqual(rc, 0)
                self.assertEqual(bytes(out), b"OUT:hello-spiceowl")
                self.assertEqual(bytes(err), b"ERR:ok")

                # 2. Output limit enforcement
                flood = "import sys; sys.stdout.buffer.write(b'x' * 8192); sys.stdout.buffer.flush()"
                proc2 = subprocess.Popen(
                    [sys.executable, "-c", flood],
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    **_platform.popen_isolation_kwargs(),
                )
                try:
                    with self.assertRaises(_platform.BoundedIOError) as ctx:
                        _platform.communicate_bounded(
                            proc2, deadline=time.monotonic() + 5.0, max_output_bytes=512,
                            use_threads=use_threads,
                        )
                    self.assertEqual(ctx.exception.kind, "output_limit")
                finally:
                    if proc2.poll() is None:
                        _platform.terminate_process_tree(proc2)
                    proc2.stdout.close()
                    proc2.stderr.close()

                # 3. Timeout enforcement
                sleeper = "import time; time.sleep(10)"
                proc3 = subprocess.Popen(
                    [sys.executable, "-c", sleeper],
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    **_platform.popen_isolation_kwargs(),
                )
                try:
                    with self.assertRaises(_platform.BoundedIOError) as ctx:
                        _platform.communicate_bounded(
                            proc3, deadline=time.monotonic() + 0.15, max_output_bytes=1024,
                            use_threads=use_threads,
                        )
                    self.assertEqual(ctx.exception.kind, "timeout")
                finally:
                    if proc3.poll() is None:
                        _platform.terminate_process_tree(proc3)
                    proc3.stdout.close()
                    proc3.stderr.close()

    def test_windows_mode_native_and_codex_transports_work_over_stdio(self):
        # Exercise NativeProcess threaded path (Windows mode) against a local echo peer
        peer = (
            "import json, sys\n"
            "line = sys.stdin.readline()\n"
            "req = json.loads(line)\n"
            "sys.stdout.write(json.dumps({'id': req['id'], 'result': {'ok': True}}) + '\\n')\n"
            "sys.stdout.flush()\n"
        )
        with tempfile.TemporaryDirectory() as temp:
            with patch.object(native_transport, "IS_WINDOWS", True):
                with native_transport.NativeProcess([sys.executable, "-c", peer], temp, 5.0) as proc:
                    reply = proc.request("ping", {"hello": 1}, lambda _msg: None)
                    self.assertEqual(reply, {"ok": True})

            received = []
            with patch.object(codex_transport, "IS_WINDOWS", True):
                rpc = codex_transport.StdioTransport([sys.executable, "-c", peer], temp, received.append, timeout=5.0)
                rpc.start()
                try:
                    reply = rpc.call("ping", {"hello": 2})
                    self.assertEqual(reply, {"ok": True})
                finally:
                    rpc.close()

    def test_setup_dev_accepts_windows_and_resolves_scripts_dir(self):
        setup = _load_setup_dev()
        with patch.object(setup, "is_windows", return_value=True):
            self.assertEqual(setup.venv_exe(Path("/fake/venv"), "python"), Path("/fake/venv/Scripts/python.exe"))
            self.assertEqual(setup.venv_exe(Path("/fake/venv"), "spiceowl"), Path("/fake/venv/Scripts/spiceowl.exe"))
        with patch.object(setup.sys, "platform", "win32"), \
                patch.object(setup, "inspect_target", return_value=Path("/fake/venv/Scripts/python.exe")), \
                patch.object(setup, "run"):
            self.assertEqual(setup.main(["--check-only"]), 0)

    def test_windows_openssh81_compat_in_ssh_import_setup_and_tunnel(self):
        from spiceowl.onboarding import ssh_import, ssh_setup
        from spiceowl import remote_client

        with patch.object(_platform, "IS_WINDOWS", True):
            argv = ssh_import._build_ssh_argv("eda-box")
            self.assertNotIn("StdinNull=no", argv)
            self.assertNotIn("SessionType=default", argv)
            self.assertNotIn("ForkAfterAuthentication=no", argv)

            # Managed host block uses PubkeyAcceptedKeyTypes (Win10 OpenSSH 8.1+ safe) & quotes spaced paths
            block = ssh_setup._render_host_block({
                "alias": "eda-win",
                "hostname": "10.0.0.5",
                "port": 22,
                "user": "alice",
                "identity_file": r"C:\Users\John Doe\.ssh\id_rsa_spiceowl",
                "legacy_rsa": True,
                "legacy_kex": False,
            })
            self.assertIn("PubkeyAcceptedKeyTypes +ssh-rsa", block)
            self.assertNotIn("PubkeyAcceptedAlgorithms", block)
            self.assertIn('IdentityFile "C:\\Users\\John Doe\\.ssh\\id_rsa_spiceowl"', block)
            parsed, _ = ssh_setup._parse_managed_file(block)
            self.assertEqual(parsed[0]["identity_file"], r"C:\Users\John Doe\.ssh\id_rsa_spiceowl")
            self.assertTrue(parsed[0]["legacy_rsa"])

            tunnel_argv = remote_client.build_ssh_tunnel_argv(
                {"ssh_target": "eda-box", "remote_port": 8765, "legacy_rsa": True},
                18765,
                ssh_executable="ssh.exe",
            )
            self.assertIn("PubkeyAcceptedKeyTypes=+ssh-rsa", tunnel_argv)
            self.assertNotIn("PubkeyAcceptedAlgorithms=+ssh-rsa", tunnel_argv)

    def test_windows_askpass_prefers_pe_exe_and_cli_reads_secret_file(self):
        import io
        from spiceowl.onboarding import ssh_setup

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            fake_exe = tmp_dir / "spiceowl-askpass.exe"
            fake_exe.write_bytes(b"MZ")
            with patch.object(ssh_setup, "IS_WINDOWS", True), \
                    patch.object(ssh_setup, "_resolve_windows_askpass_exe", return_value=str(fake_exe)):
                env = ssh_setup.build_askpass_env(tmp_dir, "s3cr3t-pw!")
                self.assertEqual(env["SSH_ASKPASS"], str(fake_exe))
                self.assertTrue(Path(env["SPICEOWL_ASKPASS_SECRET_FILE"]).is_file())

            fake_buf = io.BytesIO()
            fake_stdout = types.SimpleNamespace(buffer=fake_buf)
            with patch.dict(os.environ, {"SPICEOWL_ASKPASS_SECRET_FILE": env["SPICEOWL_ASKPASS_SECRET_FILE"]}, clear=False), \
                    patch.object(sys, "stdout", fake_stdout):
                rc = ssh_setup._askpass_cli()
            self.assertEqual(rc, 0)
            self.assertEqual(fake_buf.getvalue(), b"s3cr3t-pw!")

    def test_windows_npm_cmd_shim_unwrapping_and_presets_filter(self):
        from spiceowl.acp_bridge import presets

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            js_entry = root / "node_modules" / "@openai" / "codex" / "bin" / "codex.js"
            js_entry.parent.mkdir(parents=True)
            js_entry.write_text("console.log('ok');\n", encoding="utf-8")
            fake_node = root / "node.exe"
            fake_node.write_bytes(b"MZ")
            shim = root / "codex.cmd"
            shim.write_bytes(
                b'@ECHO off\r\n'
                b'"%_prog%"  "%dp0%\\node_modules\\@openai\\codex\\bin\\codex.js" %*\r\n'
            )
            unwrapped = _platform.windows_batch_argv(
                [str(shim), "-c", 'sandbox_mode="read-only"'],
                windows=True,
            )
            self.assertEqual(unwrapped[0], str(fake_node))
            self.assertEqual(Path(unwrapped[1]).resolve(), js_entry.resolve())
            self.assertEqual(unwrapped[2:], ["-c", 'sandbox_mode="read-only"'])

            # Extensionless POSIX shim must NOT be returned on Windows
            extless = root / "gemini"
            extless.write_text("#!/bin/sh\necho posix\n", encoding="utf-8")
            extless.chmod(0o755)
            with patch.object(presets, "IS_WINDOWS", True), \
                    patch.object(presets, "extra_bin_dirs", return_value=(root,)), \
                    patch.object(presets.shutil, "which", return_value=None):
                self.assertIsNone(presets.find_cli_executable("gemini"))

    def test_mcp_stdio_and_cli_utf8_safety_under_legacy_codepage(self):
        import io
        from spiceowl.acp_bridge import mcp_stdio
        from spiceowl.acp_bridge.mcp_connector import open_spiceowl_ui
        from spiceowl.cli import main as cli_main

        payload = open_spiceowl_ui("http://127.0.0.1:8765", open_browser=False)
        raw_buf = io.BytesIO()
        gbk_stdout = io.TextIOWrapper(raw_buf, encoding="gbk", newline="\r\n")
        with patch.object(sys, "stdout", gbk_stdout):
            mcp_stdio._send({"jsonrpc": "2.0", "id": 1, "result": payload})
        written = raw_buf.getvalue()
        self.assertNotIn(b"\r\n", written)
        parsed = json.loads(written.decode("utf-8"))
        self.assertIn("🌐", parsed["result"]["markdown_link"])

        raw_cli_buf = io.BytesIO()
        gbk_cli_stdout = io.TextIOWrapper(raw_cli_buf, encoding="gbk", newline="\r\n")
        with patch.object(sys, "stdout", gbk_cli_stdout):
            cli_main.output({"status": "ok", "badge": "🌐 ✓ ⚡"})
        self.assertIn("🌐", raw_cli_buf.getvalue().decode("utf-8"))

    def test_claude_acp_close_uses_grace_timeout_and_console_python(self):
        from spiceowl.acp_bridge.claude_acp import _ClaudeSession
        from spiceowl.acp_bridge import presets

        with tempfile.TemporaryDirectory() as tmp:
            pyw = Path(tmp) / "pythonw.exe"
            py = Path(tmp) / "python.exe"
            pyw.write_bytes(b"MZ")
            py.write_bytes(b"MZ")
            self.assertEqual(_platform.console_python_executable(pyw, windows=True), str(py))

        sess = _ClaudeSession("s1", "claude", "/tmp", [], None)
        fake_proc = types.SimpleNamespace(stdin=None, pid=999999)
        sess._proc = fake_proc
        called = {}

        def _fake_term(proc, **kwargs):
            called["proc"] = proc
            called["kwargs"] = kwargs

        with patch("spiceowl.acp_bridge.claude_acp.terminate_process_tree", side_effect=_fake_term):
            sess.close()
        self.assertIs(called["proc"], fake_proc)
        self.assertEqual(called["kwargs"], {"grace_timeout": 1.5})

    def test_windows_connector_install_includes_frame_ancestors_and_taskkill_tree(self):
        from spiceowl import connector

        with tempfile.TemporaryDirectory() as tmp:
            res = connector._install_windows(port=8765, data_dir=Path(tmp), autostart=True, dry_run=True)
            self.assertIn("https://ainalog-dev.github.io", res["autostart_command"])
            self.assertIn("https://chipdock-dev.github.io", res["autostart_command"])

        # force=False on Windows must invoke taskkill /T BEFORE process.terminate()
        events = []

        class _FakeProc:
            pid = 42424

            def terminate(self):
                events.append("terminate")

            def wait(self, timeout=None):
                events.append("wait")
                return 0

        with patch.object(_platform, "IS_WINDOWS", True), \
                patch.object(_platform, "_run_windows_taskkill", side_effect=lambda pid, force: events.append(f"taskkill:{force}")):
            _platform.terminate_process_tree(_FakeProc(), force=False, grace_timeout=0.5)
        self.assertEqual(events, ["taskkill:False", "wait"])


class CrossPlatformStaticGuardTests(unittest.TestCase):
    """Static AST guard: local package modules must route POSIX-only APIs through _platform.py."""

    FORBIDDEN_OS_ATTRS = frozenset({
        "killpg", "getuid", "geteuid", "setsid",
        "O_NOFOLLOW", "O_NONBLOCK", "O_DIRECTORY",
    })

    def test_no_raw_posix_only_calls_outside_platform_module(self):
        violations: list[str] = []
        for py_file in sorted(SRC_ROOT.rglob("*.py")):
            rel = py_file.relative_to(ROOT).as_posix()
            if rel == "src/spiceowl/_platform.py":
                continue
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=rel)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name in ("fcntl", "pwd", "grp", "termios", "pty", "resource"):
                            violations.append(f"{rel}:{node.lineno}: forbidden direct import '{alias.name}'")
                elif isinstance(node, ast.ImportFrom):
                    if node.module in ("fcntl", "pwd", "grp", "termios", "pty", "resource"):
                        violations.append(f"{rel}:{node.lineno}: forbidden direct import from '{node.module}'")
                elif isinstance(node, ast.Attribute):
                    if isinstance(node.value, ast.Name) and node.value.id == "os" and node.attr in self.FORBIDDEN_OS_ATTRS:
                        violations.append(f"{rel}:{node.lineno}: forbidden bare 'os.{node.attr}' (use spiceowl._platform)")
                elif isinstance(node, ast.keyword) and node.arg == "start_new_session":
                    violations.append(f"{rel}:{node.lineno}: forbidden 'start_new_session=' (use popen_isolation_kwargs())")
                elif isinstance(node, ast.Constant) and node.value == "/usr/bin/ssh":
                    violations.append(f"{rel}:{node.lineno}: hardcoded '/usr/bin/ssh' (use resolve_ssh_executable())")
        self.assertEqual(
            violations, [],
            "Local modules must remain Windows/macOS/Linux compatible via spiceowl._platform:\n"
            + "\n".join(violations),
        )


if __name__ == "__main__":
    unittest.main()
