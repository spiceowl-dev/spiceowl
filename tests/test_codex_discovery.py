"""Desktop Codex discovery without depending on the host machine's PATH."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from spiceowl import _platform as platform


class CodexDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        for mock in (patch.dict(os.environ, {}, clear=True),
                     patch.object(Path, 'home', return_value=self.home),
                     patch.object(platform.shutil, 'which', return_value=None)):
            mock.start()
            self.addCleanup(mock.stop)

    def file(self, relative):
        path = self.home / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        return path

    def test_override_and_path_take_priority_without_package_query(self):
        override = self.file('custom/codex.exe')
        with patch.object(platform, '_windows_codex_app_executables') as query:
            with patch.dict(os.environ, {'SPICEOWL_CODEX_EXECUTABLE': str(override)}):
                self.assertEqual(platform.resolve_codex_executable(windows=True), str(override))
            with patch.object(platform.shutil, 'which', return_value='from-path'):
                self.assertEqual(platform.resolve_codex_executable(windows=True), 'from-path')
            query.assert_not_called()

    def test_existing_windows_cli_wins_over_desktop(self):
        cli = self.file('AppData/npm/codex.cmd')
        with patch.dict(os.environ, {'APPDATA': str(self.home/'AppData')}), \
                patch.object(platform, '_windows_codex_app_executables') as query:
            self.assertEqual(platform.resolve_codex_executable(windows=True), str(cli))
            query.assert_not_called()

    def test_passive_backend_list_only_reuses_existing_store_path(self):
        from spiceowl.acp_bridge.presets import discover_agent_backends

        def installed():
            return next(row["installed"] for row in discover_agent_backends() if row["id"] == "codex")

        cli = self.file("Store/app/resources/codex.exe")
        with (patch.object(platform, "IS_WINDOWS", True),
              patch.object(platform, "_known_store_cli", None),
              patch.object(platform, "_windows_codex_app_executables", return_value=[cli]) as query):
            self.assertFalse(installed())
            query.assert_not_called()
            self.assertEqual(platform.resolve_codex_executable(), str(cli))
            self.assertTrue(installed())
            cli.unlink()
            self.assertFalse(installed())
            query.assert_called_once_with()

    def test_store_package_without_path(self):
        cli = self.file('Other Drive/OpenAI.Codex_26.1/app/resources/codex.exe')
        result = subprocess.CompletedProcess([], 0, json.dumps(str(cli.parents[2])), '')
        with patch.object(platform.subprocess, 'run', return_value=result) as run:
            self.assertEqual(platform.resolve_codex_executable(windows=True), str(cli))
            kwargs = run.call_args.kwargs
            self.assertEqual(kwargs['timeout'], 5)
            self.assertIn('Get-AppxPackage -Name OpenAI.Codex', run.call_args.args[0][-1])
            self.assertNotIn('-AllUsers', run.call_args.args[0][-1])

    def test_stale_package_falls_back_to_existing_package(self):
        cli = self.file('Current/app/resources/codex.exe')
        locations = [str(self.home/'Removed'), str(cli.parents[2])]
        result = subprocess.CompletedProcess([], 0, json.dumps(locations), '')
        with patch.object(platform.subprocess, 'run', return_value=result):
            self.assertEqual(platform.resolve_codex_executable(windows=True), str(cli))

    def test_package_query_failures_are_nonfatal(self):
        for output in ('', 'null', '{}', 'not json', '[null, "", "relative"]'):
            with self.subTest(output=output), patch.object(platform.subprocess, 'run',
                    return_value=subprocess.CompletedProcess([], 0, output, '')):
                self.assertIsNone(platform.resolve_codex_executable(windows=True))
        for error in (OSError('denied'), subprocess.TimeoutExpired('powershell', 5)):
            with self.subTest(error=error), patch.object(platform.subprocess, 'run', side_effect=error):
                self.assertIsNone(platform.resolve_codex_executable(windows=True))
        with patch.object(platform.subprocess, 'run',
                return_value=subprocess.CompletedProcess([], 1, '[]', 'denied')):
            self.assertIsNone(platform.resolve_codex_executable(windows=True))

    def test_macos_bundle_layouts(self):
        for directory in (Path('/Applications'), self.home/'Applications'):
            for app, suffix in (
                ('Codex.app', 'Contents/Resources/codex'),
                ('ChatGPT.app', 'Contents/Resources/codex'),
                ('ChatGPT.app', 'Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex'),
            ):
                cli = directory/app/suffix
                with self.subTest(cli=cli), \
                        patch.object(Path, 'is_file', lambda p: p == cli), \
                        patch.object(platform.os, 'access', return_value=True), \
                        patch.object(platform.subprocess, 'run') as run:
                    self.assertEqual(platform.resolve_codex_executable(windows=False, macos=True), str(cli))
                    run.assert_not_called()

    def test_macos_nonexecutable_bundle_is_not_reported(self):
        cli = self.home/'Applications/Codex.app/Contents/Resources/codex'
        with patch.object(Path, 'is_file', lambda p: p == cli), \
                patch.object(platform.os, 'access', return_value=False):
            self.assertIsNone(platform.resolve_codex_executable(windows=False, macos=True))

    def test_linux_cli_fallback_is_unchanged(self):
        cli = self.file('.local/bin/codex')
        with patch.object(platform.os, 'access', return_value=True), \
                patch.object(platform.subprocess, 'run') as run:
            self.assertEqual(platform.resolve_codex_executable(windows=False, macos=False), str(cli))
            run.assert_not_called()


if __name__ == '__main__':
    unittest.main()
