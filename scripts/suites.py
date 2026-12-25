"""Run selected unittest modules once and report module durations."""
import argparse
import json
import os
from pathlib import Path
import sys
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
GROUPS = {
    "guidance": "agent_rnl workbench_tools".split(),
    "library": "circuit_vcs local_library working_design library_import library_handoff oa_names oa_symbols virtuoso_export".split(),
    "agent": "acp_bridge agent_channel agent_e2e_eval ai codex_bridge codex_discovery codex_history codex_http native_agent native_questions runtime_feedback standalone_agent zcode_desktop_index".split(),
    "contracts": "embed_circuitgit ic_cli ic_execution_target ic_library_context ic_workbench live_client live_http mcp mcp_connector read_api read_cli readonly simulation_authority simulation_contracts simulation_tools".split(),
    "platform": "cli_help cross_platform connector".split(),
    "remote": "host_activity host_onboarding host_registry host_resources onboarding_boundaries onboarding_environment onboarding_recommendations onboarding_wizard pool_registry remote_env_and_templates remote_server ssh_hosts ssh_setup".split(),
    "pdk": "model_dependencies veriloga veriloga_headers pdk_discovery pdk_library pdk_library_scaling_review pdk_library_snapshot pdk_lut pdk_lut_ingestion pdk_scan_index pdk_scope pdk_scope_adversarial pdk_scope_audit pdk_scope_graph pdk_scope_tmi".split(),
    "waveform": "analog_metrics binary_waveforms fast_report_engine ngspice_measurement ngspice_raw spectre_diagnostics spectre_report spectre_results waveform_parity waveform_stage".split(),
    "execution": "agent_tb agent_tb_scope_binding batch_experiments bounded_recovery direct_execution experiment_measurement experiment_recipes experiment_workflow log_stream placement remote_monitor smoke_results smoke_runner smoke_transport watch_handoff night_watch".split(),
    "core": "debug mock service ci_routes".split(),
    "web": "http pages_build workbench_enhancements".split(),
    "numerical": "ac_dc adctools".split(),
    "packaging": "dev_setup cli_lightweight".split(),
}


def validate():
    entries = [item for modules in GROUPS.values() for item in modules]
    found = {p.stem[5:] for p in (ROOT / "tests").glob("test_*.py")}
    if set(entries) != found or len(entries) != len(found):
        raise ValueError(f"Duplicate or unmapped test modules: {found ^ set(entries)}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--suite", default="all")
    parser.add_argument("--report", type=Path)
    parser.add_argument("--installed", action="store_true")
    parser.add_argument("--strict", action="store_true", help="Reject skips in optional integration checks")
    args = parser.parse_args()
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    if not args.installed:
        sys.path.insert(1, str(ROOT / "src"))
        os.environ["PYTHONPATH"] = os.pathsep.join(sys.path[:2] + [os.environ.get("PYTHONPATH", "")])
    validate()
    groups = GROUPS if args.suite == "all" else args.suite.split(",")
    if not set(groups) <= GROUPS.keys():
        parser.error("Choose groups from " + ", ".join(GROUPS))
    modules = dict.fromkeys(m for group in groups for m in GROUPS[group])
    report = {}
    failed = False
    for module in modules:
        start = time.monotonic()
        suite = unittest.defaultTestLoader.loadTestsFromName("tests.test_" + module)
        result = unittest.TextTestRunner().run(suite)
        ok = result.wasSuccessful() and result.testsRun > 0 and not (args.strict and result.skipped)
        failed |= not ok
        report[module] = dict(seconds=round(time.monotonic()-start, 3), tests=result.testsRun,
                              skipped=len(result.skipped), ok=ok)
        print(module, report[module], flush=True)
    if args.report:
        args.report.parent.mkdir(exist_ok=True, parents=True)
        args.report.write_text(json.dumps(report, indent=2), encoding="utf8")
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
