"""Pure HTTP payload validation and host-registration helpers for SpiceOwl web server."""

from __future__ import annotations

import re

from spiceowl.domain.common import DomainError


def prepare_kwargs_from_payload(payload: dict, *, allow_recheck: bool = False) -> tuple[dict, bool]:
    allowed = {
        "workspace_ref", "measurement", "run_key", "netlist_text", "support_files", "host_id", "host_ids", "backend", "simulator",
        "output_format", "expected_version", "pin_version", "cpus", "memory_gib",
        "wall_seconds", "license_queue_seconds", "enforce_rlimit_as", "scheduler",
        "include_dirs", "remote_python", "remote_root", "source_commit", "recovery_policy",
        "remote_env",
        "project_name", "library_name", "cell_name", "view_name",
        "submission_group_id", "submission_label", "source_origin",
    }
    if allow_recheck:
        allowed.add("recheck_resources")
    if set(payload) - allowed or "run_key" not in payload or not ("netlist_text" in payload or "workspace_ref" in payload):
        label = "Direct submit" if allow_recheck else "Direct prepare"
        raise DomainError(f"{label} requires run_key, netlist_text, and supported direct parameters only.")
    recheck_resources = payload.get("recheck_resources", False)
    if allow_recheck and type(recheck_resources) is not bool:
        raise DomainError("recheck_resources must be boolean.")
    cpus = payload.get("cpus", 1)
    memory_gib = payload.get("memory_gib", 4.0)
    wall_seconds = payload.get("wall_seconds", 3600)
    lq_seconds = payload.get("license_queue_seconds", 120)
    enforce_as = payload.get("enforce_rlimit_as", False)
    if type(cpus) is not int or not 1 <= cpus <= 4096:
        raise DomainError("cpus must be an integer between 1 and 4096.")
    if isinstance(memory_gib, bool) or not isinstance(memory_gib, (int, float)) or not 0.0625 <= float(memory_gib) <= 16384:
        raise DomainError("memory_gib must be a number between 0.0625 and 16384.")
    limits = {
        "cpu_count": cpus,
        "memory_bytes": int(round(float(memory_gib) * 2**30)),
        "wall_seconds": wall_seconds,
        "license_queue_seconds": lq_seconds,
        "enforce_rlimit_as": enforce_as,
    }
    return {
        "run_key": payload["run_key"],
        "netlist_text": payload.get("netlist_text"),
        "workspace_ref":payload.get("workspace_ref"), "measurement":payload.get("measurement"),
        "support_files": payload.get("support_files"),
        "host_id": payload.get("host_id"),
        "host_ids": payload.get("host_ids"),
        "backend": payload.get("backend", "ssh_direct"),
        "simulator": payload.get("simulator", "spectre"),
        "expected_version": payload.get("expected_version"),
        "pin_version": payload.get("pin_version", True),
        "limits": limits,
        "scheduler": payload.get("scheduler"),
        "output_format": payload.get("output_format", "psfascii"),
        "include_dirs": payload.get("include_dirs"),
        "remote_python": payload.get("remote_python", "/usr/bin/python3"),
        "remote_root": payload.get("remote_root", ".spiceowl-runs"),
        "remote_env": payload.get("remote_env"),
        "source_commit": payload.get("source_commit"),
        "recovery_policy": payload.get("recovery_policy"),
        "project_name": payload.get("project_name"),
        "library_name": payload.get("library_name"),
        "cell_name": payload.get("cell_name"),
        "view_name": payload.get("view_name"),
        "submission_group_id": payload.get("submission_group_id"),
        "submission_label": payload.get("submission_label"),
        "source_origin": payload.get("source_origin"),
    }, bool(recheck_resources)


def register_and_probe_diagnosed_host(hosts, alias: str, diag: dict):
    from spiceowl.onboarding_wizard import quick_register_eda_host
    remote = diag.get("remote") or {}
    r_host = remote.get("hostname")
    r_user = remote.get("username")
    if not r_host or not r_user:
        return None, False, None
    host_id = re.sub(r"[^A-Za-z0-9_-]", "-", alias).strip("-") or "eda-host"
    if not host_id[0].isalnum():
        host_id = "h-" + host_id
    host_id = host_id[:96]
    sim = "spectre" if remote.get("spectre") else ("ngspice" if remote.get("ngspice") else "spectre")
    sim_exe = remote.get("spectre") or remote.get("ngspice") or None
    try:
        host, created = quick_register_eda_host(
            hosts,
            host_id=host_id,
            label=f"EDA ({alias})",
            ssh_target=alias,
            expected_host=r_host,
            expected_user=r_user,
            simulator=sim,
            simulator_executable=sim_exe,
        )
    except DomainError as exc:
        if exc.code != "conflict":
            raise
        hosts.remove(host_id)
        host, created = quick_register_eda_host(
            hosts,
            host_id=host_id,
            label=f"EDA ({alias})",
            ssh_target=alias,
            expected_host=r_host,
            expected_user=r_user,
            simulator=sim,
            simulator_executable=sim_exe,
        )
    probe_res = hosts.probe(host["host_id"])
    host = hosts.inspect(host["host_id"])
    return host, created, probe_res
