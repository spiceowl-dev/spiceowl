#!/usr/bin/env python3
"""Fast domain-targeted test runner for rapid local SpiceOwl verification."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]

GROUPS: dict[str, list[str]] = {
    "agent": [
        "tests/test_acp_bridge.py",
        "tests/test_workbench_tools.py",
        "tests/test_agent_rnl.py",
        "tests/test_zcode_desktop_index.py",
        "tests/test_codex_bridge.py",
        "tests/test_codex_http.py",
        "tests/test_standalone_agent.py",
    ],
    "web": [
        "tests/test_http.py",
        "tests/test_connector.py",
        "tests/test_cross_platform.py",
        "tests/test_local_library.py",
    ],
    "ssh": [
        "tests/test_ssh_hosts.py",
        "tests/test_ssh_setup.py",
        "tests/test_library_import.py",
        "tests/test_oa_names.py",
        "tests/test_virtuoso_export.py",
        "tests/test_library_handoff.py",
    ],
    "direct": [
        "tests/test_direct_execution.py",
        "tests/test_night_watch.py",
        "tests/test_batch_experiments.py",
        "tests/test_analog_metrics.py",
        "tests/test_binary_waveforms.py",
    ],
    "ui": [
        "tests/ui-host-onboarding.mjs",
        "tests/ui-agent-channel.mjs",
        "tests/ui-library-manager.mjs",
        "tests/workflow-page.mjs",
    ],
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "targets",
        nargs="*",
        default=["web", "agent"],
        help=f"Groups to run ({', '.join(sorted(GROUPS))} or 'all'). Defaults to web + agent.",
    )
    args = parser.parse_args(argv)

    selected = list(GROUPS.keys()) if "all" in args.targets else args.targets
    py_tests: list[str] = []
    node_tests: list[str] = []
    for name in selected:
        if name not in GROUPS:
            print(f"Unknown test group: {name}. Choices: {', '.join(sorted(GROUPS))}", file=sys.stderr)
            return 2
        for rel in GROUPS[name]:
            if not (ROOT / rel).is_file():
                parser.error(f"Missing test: {rel}")
            if rel.endswith(".py"):
                py_tests.append(rel)
            else:
                node_tests.append(rel)

    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src") + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")

    t0 = time.monotonic()
    if py_tests:
        cmd = [sys.executable, "-B", "-m", "unittest", "-v", *py_tests]
        rc = subprocess.run(cmd, cwd=str(ROOT), env=env, stdin=subprocess.DEVNULL).returncode
        if rc != 0:
            return rc
    for rel in node_tests:
        rc = subprocess.run(["node", rel], cwd=str(ROOT), env=env, stdin=subprocess.DEVNULL).returncode
        if rc != 0:
            return rc
    print(f"[spiceowl-fast] passed in {time.monotonic() - t0:.2f}s ({len(py_tests)} py, {len(node_tests)} node)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
