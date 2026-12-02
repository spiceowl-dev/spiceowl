"""Tests for lightweight CLI-only installers, `direct run`, interactive `init`, table formatters, and PyPI packaging."""

from __future__ import annotations

from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

from spiceowl import __version__
from spiceowl.cli.formatting import (
    format_batches_table,
    format_direct_report,
    format_direct_run_summary,
    format_direct_runs_table,
    format_host_recommend,
    format_host_resources,
    format_host_scan_table,
    format_hosts_table,
    format_remote_profiles_table,
    render_table,
)
from spiceowl.cli.main import main as cli_main
from spiceowl.direct import DirectExecutionManager
from spiceowl.domain.common import utcnow
from spiceowl.hosts import HostRegistry


ROOT = Path(__file__).resolve().parents[1]

PROFILE = {
    "schema": "spiceowl.host.v2",
    "host_id": "lab-sim-01",
    "label": "Lab Sim 01",
    "ssh_target": "lab-sim",
    "ssh_hostname": "lab-sim-01.example.invalid",
    "expected_host": "lab-sim-01",
    "expected_user": "alice",
    "tools": [
        {"kind": "spectre", "executable": "/opt/cadence/bin/spectre"},
        {"kind": "ngspice", "executable": "/usr/bin/ngspice"},
    ],
}

NETLIST = (
    "simulator lang=spectre\n"
    "model nch mos1 type=n vto=0.4\n"
    "V1 (in 0) vsource dc=1.0\n"
    "tran tran stop=10n\n"
)


def _seed_host(data_dir: Path, profile: dict = PROFILE) -> HostRegistry:
    reg = HostRegistry(data_dir)
    reg.add(profile)
    now = utcnow()
    probe = {
        "host_id": profile["host_id"],
        "synthetic": False,
        "scope": "connectivity_only",
        "observed_at": now,
        "transport": "reachable",
        "identity": {"verified": True, "hostname": profile["expected_host"], "username": profile["expected_user"]},
        "tools": [
            {"kind": "spectre", "status": "available", "version": "23.1.0", "error": None},
            {"kind": "ngspice", "status": "available", "version": "42", "error": None},
        ],
        "error": None,
    }
    resources = {
        "host_id": profile["host_id"],
        "synthetic": False,
        "scope": "host_resources",
        "observed_at": now,
        "transport": "reachable",
        "identity": {"verified": True, "hostname": profile["expected_host"], "username": profile["expected_user"]},
        "resources": {
            "cpu_count": 32,
            "cpu_busy_percent": 12.0,
            "load_1m": 1.5,
            "memory_total_bytes": 128 * 1024**3,
            "memory_available_bytes": 96 * 1024**3,
            "home_disk_available_bytes": 200 * 1024**3,
        },
        "error": None,
    }
    reg.store.update("host", profile["host_id"], lambda rec: rec | {"last_probe": probe, "last_resources": resources})
    return reg


def _run_cli(argv: list[str]) -> tuple[int, str]:
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = cli_main(argv)
    return rc, buf.getvalue()


class CliFormattingTests(unittest.TestCase):
    def test_render_table_handles_cjk_truncation_and_empty(self):
        self.assertEqual(render_table(["A", "B"], [], empty_text="EMPTY"), "EMPTY")
        tbl = render_table(
            ["HOST", "NOTE"],
            [["sim-1", "中文状态测试很长很长很长"], ["sim-2", "ok"]],
            max_widths=[10, 12],
        )
        lines = tbl.splitlines()
        self.assertEqual(len(lines), 4)
        self.assertIn("HOST", lines[0])
        self.assertIn("sim-1", lines[2])
        self.assertIn("…", lines[2])

    def test_domain_formatters_render_readable_summaries(self):
        with tempfile.TemporaryDirectory(prefix="spiceowl-fmt-") as td:
            reg = _seed_host(Path(td))
            hosts_txt = format_hosts_table(reg.list())
            self.assertIn("lab-sim-01", hosts_txt)
            self.assertIn("verified", hosts_txt)
            self.assertIn("32c", hosts_txt)

            res_txt = format_host_resources({
                "host_id": "lab-sim-01",
                "transport": "reachable",
                "resources": {
                    "cpu_count": 32,
                    "cpu_busy_percent": 15.0,
                    "load_1m": 2.0,
                    "memory_available_bytes": 64 * 1024**3,
                    "memory_total_bytes": 128 * 1024**3,
                    "home_disk_available_bytes": 100 * 1024**3,
                },
            })
            self.assertIn("32 cores", res_txt)
            self.assertIn("64.0G free / 128.0G total", res_txt)

            scan_txt = format_host_scan_table({"results": [{"host_id": "lab-sim-01", "transport": "reachable", "resources": {"cpu_count": 16}}]})
            self.assertIn("lab-sim-01", scan_txt)

            rec_txt = format_host_recommend({
                "recommended_host_id": "lab-sim-01",
                "reason": "highest headroom",
                "candidates": [{"host_id": "lab-sim-01", "eligible": True, "score": 95, "reasons": ["ok"]}],
            })
            self.assertIn("Recommended host: lab-sim-01", rec_txt)

            runs_txt = format_direct_runs_table([{"run_id": "amp-1", "state": "completed", "simulator": "spectre", "backend": "slurm", "host_id": "lab-sim-01"}])
            self.assertIn("amp-1", runs_txt)

            rep_txt = format_direct_report({
                "run_id": "amp-1",
                "execution_status": {"state": "completed"},
                "measurement_validity": {"state": "valid"},
                "functional_performance": {"state": "pass"},
                "operating_qualification": {"state": "qualified"},
                "dependency_provenance": {"state": "verified"},
                "diagnostics": {"summary": "0 errors", "counts": {"errors": 0, "warnings": 0, "notices": 1}},
            })
            self.assertIn("SpiceOwl Five-Dimensional Report", rep_txt)
            self.assertIn("1. Execution Status", rep_txt)
            self.assertIn("5. Dependency Provenance", rep_txt)

            batch_txt = format_batches_table([{"batch_id": "pvt-1", "kind": "pvt", "state": "completed", "counts": {"total": 9, "completed": 9, "failed": 0}, "title": "PVT"}])
            self.assertIn("pvt-1", batch_txt)

            rem_txt = format_remote_profiles_table({"servers": [{"name": "lab", "ssh_target": "u@h", "jump_host": "u@j", "remote_port": 18765, "has_token": True, "cached_api_count": 42}]})
            self.assertIn("18765", rem_txt)
            self.assertIn("saved", rem_txt)

            sum_txt = format_direct_run_summary({
                "run_id": "amp-1",
                "watched": True,
                "detached": True,
                "remote_cancelled": False,
                "run": {"run_id": "amp-1", "state": "running", "host_id": "lab-sim-01", "backend": "ssh_direct", "simulator": "spectre"},
                "monitor": {"watch_state": "armed"},
            })
            self.assertIn("spiceowl direct watch amp-1 --allow-collect", sum_txt)


class LightweightCliCommandsTests(unittest.TestCase):
    def test_table_and_human_flags_preserve_json_defaults(self):
        with tempfile.TemporaryDirectory(prefix="spiceowl-cli-tbl-") as td:
            root = Path(td)
            _seed_host(root)

            # Default JSON preserved
            rc, out = _run_cli(["--data-dir", str(root), "hosts", "list"])
            self.assertEqual(rc, 0)
            parsed = json.loads(out)
            self.assertEqual(parsed[0]["host_id"], "lab-sim-01")

            # --table renders readable table
            rc, out = _run_cli(["--data-dir", str(root), "hosts", "list", "--table"])
            self.assertEqual(rc, 0)
            self.assertIn("HOST ID", out)
            self.assertIn("lab-sim-01", out)

            # direct runs JSON vs --table
            rc, out = _run_cli(["--data-dir", str(root), "direct", "runs"])
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(out), [])
            rc, out = _run_cli(["--data-dir", str(root), "direct", "runs", "--table"])
            self.assertEqual(rc, 0)
            self.assertIn("spiceowl direct run", out)

            # direct batches JSON vs --table
            rc, out = _run_cli(["--data-dir", str(root), "direct", "batches"])
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(out), {"batches": []})
            rc, out = _run_cli(["--data-dir", str(root), "direct", "batches", "--table"])
            self.assertEqual(rc, 0)
            self.assertIn("No PVT / Monte Carlo batches", out)

    def test_direct_run_one_shot_happy_path_no_watch_and_ctrl_c_detach(self):
        with tempfile.TemporaryDirectory(prefix="spiceowl-direct-run-") as td:
            root = Path(td)
            _seed_host(root)
            netlist = root / "amp_tb.scs"
            netlist.write_text(NETLIST, encoding="utf-8")

            fake_report = {
                "run_id": "amp-one",
                "execution_status": {"state": "completed"},
                "measurement_validity": {"state": "valid"},
                "functional_performance": {"state": "pass"},
                "operating_qualification": {"state": "qualified"},
                "dependency_provenance": {"state": "verified"},
            }

            class _FakeMonitor:
                def __init__(self, *, interrupt=False):
                    self.interrupt = interrupt
                    self.watched = []

                def watch(self, run_id, *, allow_collect=False):
                    self.watched.append((run_id, allow_collect))

                def poll_once(self, run_id):
                    if self.interrupt:
                        raise KeyboardInterrupt()
                    return {"run_id": run_id, "watch_state": "terminal"}

                def snapshot(self, run_id):
                    return {"run_id": run_id, "watch_state": "armed"}

            # 1. Full one-shot happy path (auto-selects sole registered host & auto-generates run_key)
            with patch.object(DirectExecutionManager, "stage", return_value={"state": "staged"}), \
                    patch.object(DirectExecutionManager, "launch", return_value={"state": "running"}), \
                    patch.object(DirectExecutionManager, "monitor", return_value=_FakeMonitor()), \
                    patch.object(DirectExecutionManager, "report", return_value=fake_report):
                rc, out = _run_cli([
                    "--data-dir", str(root), "direct", "run",
                    "--netlist", str(netlist),
                    "--interval", "0.1",
                ])
                self.assertEqual(rc, 0)
                self.assertIn("lab-sim-01", out)
                self.assertIn("SpiceOwl Five-Dimensional Report", out)

                # --json returns structured payload
                rc_j, out_j = _run_cli([
                    "--data-dir", str(root), "direct", "run",
                    "--netlist", str(netlist),
                    "--run-key", "amp-json-01",
                    "--interval", "0.1",
                    "--json",
                ])
                self.assertEqual(rc_j, 0)
                data = json.loads(out_j)
                self.assertEqual(data["run_id"], "amp-json-01")
                self.assertTrue(data["watched"])
                self.assertFalse(data["detached"])
                self.assertEqual(data["report"]["execution_status"]["state"], "completed")

            # 2. --no-watch returns immediately with exit 0 and resume hint
            with patch.object(DirectExecutionManager, "stage", return_value={"state": "staged"}), \
                    patch.object(DirectExecutionManager, "launch", return_value={"state": "running"}):
                rc, out = _run_cli([
                    "--data-dir", str(root), "direct", "run",
                    "--netlist", str(netlist),
                    "--run-key", "amp-nowatch",
                    "--no-watch",
                ])
                self.assertEqual(rc, 0)
                self.assertIn("spiceowl direct watch amp-nowatch --allow-collect", out)

            # 3. Ctrl-C during watch detaches cleanly without cancelling remote job
            with patch.object(DirectExecutionManager, "stage", return_value={"state": "staged"}), \
                    patch.object(DirectExecutionManager, "launch", return_value={"state": "running"}), \
                    patch.object(DirectExecutionManager, "monitor", return_value=_FakeMonitor(interrupt=True)):
                rc, out = _run_cli([
                    "--data-dir", str(root), "direct", "run",
                    "--netlist", str(netlist),
                    "--run-key", "amp-ctrlc",
                    "--json",
                ])
                self.assertEqual(rc, 2)
                data = json.loads(out)
                self.assertTrue(data["detached"])
                self.assertFalse(data["remote_cancelled"])

            # 4. launch_outcome_unknown stops safely with exit 2 and reconcile guidance
            with patch.object(DirectExecutionManager, "stage", return_value={"state": "staged"}), \
                    patch.object(DirectExecutionManager, "launch", return_value={"state": "launch_outcome_unknown"}):
                rc, out = _run_cli([
                    "--data-dir", str(root), "direct", "run",
                    "--netlist", str(netlist),
                    "--run-key", "amp-unknown",
                ])
                self.assertEqual(rc, 2)
                self.assertIn("Do NOT resubmit", out)
                self.assertIn("spiceowl direct status amp-unknown", out)

    def test_interactive_init_registers_host_from_ssh_alias_and_freezes_smoke(self):
        with tempfile.TemporaryDirectory(prefix="spiceowl-init-i-") as td:
            root = Path(td)
            fake_env = {
                "platform": {"system": "TestOS", "python": "3.12", "data_dir": str(root)},
                "checks": [{"status": "ok", "label": "Python", "detail": "3.12"}],
                "ssh_aliases": [{"alias": "eda-lab", "hostname": "eda01.lab.internal", "user": "alice"}],
            }
            answers = iter([
                "1",        # pick alias #1 (eda-lab)
                "",         # default host_id = eda-lab
                "",         # default label = eda-lab
                "",         # default expected_host = eda01
                "",         # default expected_user = alice
                "spectre",  # simulator
                "",         # default simulator path
                "n",        # skip live SSH probe
                "y",        # freeze smoke test
            ])
            with patch("spiceowl.onboarding_wizard.diagnose_local_environment", return_value=fake_env), \
                    patch("builtins.input", side_effect=lambda _prompt="": next(answers)):
                rc, out = _run_cli(["--data-dir", str(root), "init", "--interactive"])
            self.assertEqual(rc, 0)
            self.assertIn("Registered EDA host: eda-lab", out)
            self.assertIn("First smoke simulation frozen:", out)
            self.assertIn("spiceowl direct run", out)
            reg = HostRegistry(root)
            hosts = reg.list()
            self.assertEqual(len(hosts), 1)
            self.assertEqual(hosts[0]["host_id"], "eda-lab")
            inspected = reg.inspect("eda-lab")
            self.assertEqual(inspected["ssh_target"], "eda-lab")
            self.assertEqual(inspected["expected_user"], "alice")


class PureCliInstallersAndPackagingTests(unittest.TestCase):
    def test_pure_cli_installers_never_register_daemon_or_browser(self):
        sh_path = ROOT / "scripts" / "install-cli.sh"
        ps_path = ROOT / "scripts" / "install-cli.ps1"
        sh_text = sh_path.read_text(encoding="utf-8")
        ps_text = ps_path.read_text(encoding="utf-8")

        # Pure ASCII in PowerShell script prevents PS 5.1 UTF-8/ANSI codepage mangling
        ps_text.encode("ascii")

        for text in (sh_text, ps_text):
            self.assertNotIn("LaunchAgents", text)
            self.assertNotIn("Software\\Classes\\spiceowl", text)
            self.assertNotIn("CurrentVersion\\Run", text)
            self.assertNotIn("connector install", text)
            self.assertNotIn("start \"\" \"https://", text)

        self.assertIn("--from-pypi", sh_text)
        self.assertIn("--uninstall", sh_text)
        self.assertIn("-FromPyPI", ps_text)
        self.assertIn("-Uninstall", ps_text)

        if os.name != "nt":
            # Verify POSIX sh syntax and safe --uninstall isolation
            self.assertEqual(subprocess.run(["sh", "-n", str(sh_path)], check=False).returncode, 0)
            help_res = subprocess.run(["sh", str(sh_path), "--help"], capture_output=True, text=True, check=False)
            self.assertEqual(help_res.returncode, 0)
            self.assertIn("--uninstall", help_res.stdout)

            with tempfile.TemporaryDirectory(prefix="spiceowl-sh-uninst-") as td:
                tmp = Path(td)
                venv_bin = tmp / "venv" / "bin"
                venv_bin.mkdir(parents=True)
                fake_so = venv_bin / "spiceowl"
                fake_so.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
                bin_dir = tmp / "bin"
                bin_dir.mkdir()
                os.symlink(fake_so, bin_dir / "spiceowl")
                unrelated = bin_dir / "other-tool"
                unrelated.write_text("keep", encoding="utf-8")
                res = subprocess.run(
                    ["sh", str(sh_path), "--uninstall", "--bin-dir", str(bin_dir), "--venv-dir", str(tmp / "venv")],
                    capture_output=True, text=True, check=False,
                )
                self.assertEqual(res.returncode, 0, msg=res.stderr)
                self.assertFalse((bin_dir / "spiceowl").exists())
                self.assertFalse((tmp / "venv").exists())
                self.assertTrue(unrelated.is_file())
        else:
            # Verify PowerShell AST parses cleanly with 0 syntax errors and -Uninstall works
            ps_check = (
                "$errs = $null; "
                f"[System.Management.Automation.Language.Parser]::ParseFile('{str(ps_path)}', [ref]$null, [ref]$errs) | Out-Null; "
                "if ($errs.Count -gt 0) { $errs | ForEach-Object { Write-Error $_.Message }; exit 1 }"
            )
            res = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_check],
                capture_output=True, text=True, check=False, timeout=20,
            )
            self.assertEqual(res.returncode, 0, msg=res.stderr)
            with tempfile.TemporaryDirectory(prefix="spiceowl-ps-uninst-") as td:
                inst = Path(td) / "SpiceOwl-CLI"
                (inst / "venv" / "Scripts").mkdir(parents=True)
                (inst / "venv" / "Scripts" / "spiceowl.exe").write_bytes(b"stub")
                u_res = subprocess.run(
                    ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps_path), "-InstallDir", str(inst), "-Uninstall", "-NoPathUpdate"],
                    capture_output=True, text=True, check=False, timeout=20,
                )
                self.assertEqual(u_res.returncode, 0, msg=u_res.stderr)
                self.assertFalse(inst.exists())

    def test_pypi_metadata_workflow_and_docs_stay_consistent(self):
        pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        proj = pyproject["project"]
        self.assertEqual(proj["name"], "spiceowl")
        self.assertEqual(proj["version"], __version__)
        self.assertEqual(proj["dependencies"], [])
        self.assertIn("spiceowl", proj["scripts"])
        self.assertIn("spiceowl-server", proj["scripts"])
        self.assertIn("spiceowl-adctools", proj["scripts"])
        self.assertIn("web/static/*", pyproject["tool"]["setuptools"]["package-data"]["spiceowl"])

        wf_text = (ROOT / ".github" / "workflows" / "publish-pypi.yml").read_text(encoding="utf-8")
        self.assertIn("id-token: write", wf_text)
        self.assertIn("pypa/gh-action-pypi-publish@release/v1", wf_text)
        self.assertIn("twine check --strict", wf_text)
        self.assertIn("testpypi", wf_text)

        self.assertTrue((ROOT / "docs" / "cli-guide.md").is_file())
        self.assertTrue((ROOT / "docs" / "releasing.md").is_file())

        for readme_name in ("README.md", "README.zh-CN.md"):
            text = (ROOT / readme_name).read_text(encoding="utf-8")
            self.assertIn("install-cli.sh", text)
            self.assertIn("install-cli.ps1", text)
            self.assertIn("spiceowl direct run", text)
            self.assertNotIn("--max-memory-gb", text)
            self.assertNotIn("--allow-host-relocation", text)
            self.assertNotIn("--auto-resume-watch", text)

        static_dir = ROOT / "src" / "spiceowl" / "web" / "static"
        app_js = "\n".join(
            (static_dir / name).read_text(encoding="utf-8")
            for name in ("app-core.js", "app-direct.js", "app-library.js", "app-overview.js", "app-agent.js", "app.js")
        )
        self.assertIn('data-cli-install-card="1"', app_js)
        self.assertIn('data-cli-quickstart="1"', app_js)
        self.assertIn("scripts/install-cli.sh", app_js)
        self.assertIn("scripts/install-cli.ps1", app_js)


if __name__ == "__main__":
    unittest.main()
