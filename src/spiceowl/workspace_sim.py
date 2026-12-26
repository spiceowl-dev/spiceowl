"""Library <-> simulator projection. Only the connector may mint frozen worktree identities."""

from __future__ import annotations
import json
import posixpath as posix
import re
import uuid
from .domain.common import DomainError
from .local_library_templates import digest, require
from .rnl_design import design_sha
from .workspace_tree import conflict, WorkspaceSnapshot, CAT

REF_KEYS = ("workspace_id", "workspace_revision", "branch", "base_commit", "design_sha256")
REF = re.compile(
    r"""(^[ \t]*(?:\.?include|\.inc|ahdl_include|\x60include)\s+["']?|@USE-PACKAGE\b[^)\n]*?\bpath\s*=\s*")([^"'\s]+)""",
    re.M | re.I,
)


def wire(d):
    entry = d["manifest"]["entry"]
    aliases = d["manifest"].get("aliases", {})
    files = {}
    for p, text in d["sources"].items():
        if p in aliases and aliases[p] != p:
            continue
        out = "input.scs" if p == entry else p

        def rewrite(m):
            ref = m[2]
            if ref.startswith(("/", "$", "~")):
                return m[0]
            target = posix.normpath(posix.join(posix.dirname(p), ref))
            target = aliases.get(target, target)
            return m[1] + posix.relpath(target, posix.dirname(out) or ".") if target in d["sources"] else m[0]

        files[out] = REF.sub(rewrite, text)
    return dict(netlist_text=files.pop("input.scs"), support_files=files)


def reference(d):
    return {**d["root"], **{k: d[k] for k in REF_KEYS}}


def bind(library, ref, *, refresh=False):
    require(
        library and isinstance(ref, dict) and all(ref.get(k) for k in REF_KEYS), "Missing workspace identity"
    )
    args = {k: ref[k] for k in ("workspace_id", "library_id", "cell_id", "view_id")}
    if not refresh:
        args.update({k: ref[k] for k in REF_KEYS})
    d = library.read("read_design", args)
    conflict(refresh or ref["design_sha256"] == d["design_sha256"], "Design changed")
    return d, dict(**wire(d), workspace_ref=reference(d), external_models=d["manifest"]["model_bindings"])


def write_agent(library, ref, payload):
    d, old = bind(library, ref)
    entry = d["manifest"]["entry"]
    before = {**old["support_files"], entry: old["netlist_text"]}
    after = {**payload["support_files"], entry: payload["text"]}
    conflict(before.keys() == after.keys(), "Change library membership via apply_changes")
    changes = {}
    for p, t in after.items():
        if before[p] == t:
            continue
        refs = {m[2]: src[2] for m, src in zip(REF.finditer(before[p]), REF.finditer(d["sources"][p]))}
        changes[p] = REF.sub(lambda m: m[1] + refs.get(m[2], m[2]), t)
    if changes:
        hashes = {p: digest(d["sources"][p].encode()) for p in changes}
        library.execute("apply_changes", dict(**ref, changes=changes, hashes=hashes), uuid.uuid4().hex)
    updated, wire_data = bind(library, ref, refresh=True)
    conflict(
        payload["text"] == wire_data["netlist_text"]
        and payload["support_files"] == wire_data["support_files"],
        "Workspace changed after write. Reload.",
    )
    payload.update(workspace_ref=reference(updated), external_models=wire_data["external_models"])


def freeze(library, ref, text=None, support=None):
    d, data = bind(library, ref)
    conflict(
        (text is None or text == data["netlist_text"])
        and (support is None or support == data["support_files"]),
        "Canvas differs from disk. Apply edits and refresh before simulation.",
    )
    w = library._resolve_workflow() if hasattr(library, "_resolve_workflow") else library
    s = WorkspaceSnapshot(w)
    s.check(ref)
    _, libs = s.view._load_all_manifests(s.head)
    # A reordered port list can pass arity checks. Compare the unchanged consumers.
    from .rnl_design import EmbeddedCellError, scan

    for path in d["sources"]:
        if path not in s.base or s.base[path] == s.files[path] or not path.endswith((".scs", ".va")):
            continue
        try:
            old = scan(path, s.base[path].decode())
        except EmbeddedCellError:
            continue  # legacy embedded tree
        except DomainError as exc:
            raise DomainError(f"Cannot compare baseline interface for {path}: {exc}", "invalid_design") from exc
        new = scan(path, d["sources"][path])
        if old.name and (old.name, old.ports) != (new.name, new.ports):
            for parent, t in d["sources"].items():
                if s.files[parent] == s.base.get(parent) and parent != path:
                    conflict(
                        not any(
                            i["model"].casefold() == old.name.casefold() for i in scan(parent, t).instances
                        ),
                        "Update parent interface: " + parent,
                    )
    paths = {CAT, *d["sources"], *("lib/" + lid + "/library.json" for lid in libs)}
    configs = {}
    for lid, cid in set(filter(None, d["owners"].values())):
        cell = next(c for c in libs[lid]["cells"] if c["id"] == cid)
        for v in cell["views"]:
            for p in [v["entry"], *v.get("files", [])]:
                paths.add(p)
                require(p in s.files, "Missing view " + p)
                if v["id"] == "simulation" and p.endswith(".json"):
                    configs[p] = json.loads(s.files[p])
    changes = {p: digest(s.files[p]) if p in s.files else None for p in s.changes_from_base()}
    s.verify()
    return dict(
        ref=reference(d),
        root=d["root"],
        files={p: s.files[p].decode() for p in sorted(paths)},
        configs=configs,
        changes=changes,
        models=data["external_models"],
        entry=d["manifest"]["entry"],
        wire_sha256=design_sha(data["netlist_text"], data["support_files"]),
    ), data


def run_snapshot(w, args):
    from .direct import DirectExecutionManager

    mgr = DirectExecutionManager(w.state)
    rid = args.get("run_id")
    record = mgr.read_inputs(rid)["run"]
    frozen = json.loads((mgr.path(rid) / "design.json").read_bytes()).get("workspace")
    conflict(
        frozen
        and record.get("snapshot_sha256") == digest(frozen)
        and frozen["ref"]["workspace_id"] == w.workspace_id,
        "No verified workspace snapshot for run",
    )
    return frozen["ref"]["base_commit"], {p: t.encode() for p, t in frozen["files"].items()}


def proof(state, host, models, lut=None):
    # Host-specific, private verification receipts. Paths never enter the public library.
    if not models:
        return {}
    path = state / "model-bindings" / (host + ".json")
    if not path.is_file():
        raise DomainError(
            "Verify model bindings on " + host + ": " + ", ".join(sorted(models)), "model_unverified"
        )
    private = json.loads(path.read_bytes())
    result = {}
    for name, decl in models.items():
        row = private.get(name, {})
        if not (
            row.get("verified") is True
            and re.fullmatch(r"[a-f0-9]{64}", row.get("fingerprint") or "")
            and all(row.get(k) == v for k, v in decl.items() if v is not None)
            and re.fullmatch(r"/[\w./+-]+", row.get("path", ""))
            and re.fullmatch(r"[\w.-]*", row.get("section") or "")
        ):
            raise DomainError("Missing or conflicting binding " + name, "model_unverified")
        if row.get("lut_scope"):
            from .onboarding.pdk_lut import PdkLut

            if not lut:
                raise DomainError("Binding requires a configured PDK LUT", "model_unverified")
            with PdkLut(lut, read_only=True) as cache:
                resolved = cache.query_bindings(model_names=[name], **row["lut_scope"])
            valid = [
                candidate
                for candidate in resolved["mappings"]
                if candidate["entry_sha256"] == row["fingerprint"]
                and candidate["entry_path"] == row["path"]
                and candidate["coverage_complete"]
                and (not row.get("section") or row["section"] in candidate["available_sections"])
                and (not row.get("candidate_id") or candidate["candidate_id"] == row["candidate_id"])
            ]
            if len(valid) != 1 or resolved["truncated"]:
                raise DomainError("Ambiguous or missing PDK candidate: " + name, "model_unverified")
        result[name] = row
    return result


def identity(frozen, bindings, simulator, output, netlist, measurement):
    if not frozen:
        return {"source_mode": "standalone"}
    r = frozen["ref"]
    return dict(
        source_mode="working",
        snapshot_sha256=digest(frozen),
        workspace_id=r["workspace_id"],
        workspace_revision=r["workspace_revision"],
        base_commit=r["base_commit"],
        branch=r["branch"],
        root=frozen["root"],
        changed_files=frozen["changes"],
        dirty=bool(frozen["changes"]),
        library_design_sha256=r["design_sha256"],
        path_map={"input.scs": frozen["entry"]},
        simulation_config_sha256=digest([simulator, output, frozen["configs"], netlist]),
        model_binding_sha256=digest(bindings),
        measurement_sha256=digest(measurement),
    )


def evaluate(s, a):
    """Link only collected, exact data to an explicitly selected current design."""
    from .batch import _validate_specs, _extract_metrics_from_local_waveforms, _evaluate_specs_on_metrics
    from .direct import DirectExecutionManager
    from .domain.common import utcnow

    manager = DirectExecutionManager(s.w.state)
    frozen, data = freeze(s.w, a)
    rid = a.get("run_id")
    if a.get("submit_sim") is True:
        direct = getattr(s.w, "direct_manager", None)
        require(
            direct is not None and a.get("host_id") and not rid and not a.get("metrics"),
            "Explicit direct execution and a selected host are required for new TB CI",
        )
        require(a.get("run_key"), "Use a unique run_key for the requested simulation")
        run = direct.submit(
            run_key=a["run_key"],
            host_id=a["host_id"],
            workspace_ref=frozen["ref"],
            simulator=a.get("simulator", "spectre"),
            output_format=a.get("output_format", "psfascii"),
            measurement=a.get("measurement"),
            library_name=a["library_id"],
            cell_name=a["cell_id"],
            submission_label="TB CI",
            recheck_resources=True,
        )
        result = dict(
            status="running",
            root=frozen["root"],
            target=frozen["ref"],
            run_id=run["run_id"],
            design_sha256=frozen["wire_sha256"],
            at=utcnow(),
        )
        s.w.records.workspace_records(s.w.workspace_id, "ci", result)
        return result
    require(rid and not a.get("metrics"), "Provide a run_id. Manual metrics are not evidence.")
    rec = manager.read(rid)
    result = dict(
        status="unverified",
        root=frozen["root"],
        target=frozen["ref"],
        run_id=rid,
        design_sha256=frozen["wire_sha256"],
        at=utcnow(),
    )

    def finish(status):
        s.verify()
        result.update(status=status)
        s.w.records.workspace_records(s.w.workspace_id, "ci", result)
        return result

    if rec.get("source_mode") != "working" or rec.get("workspace_id") != s.w.workspace_id:
        return finish("unverified")
    archive = json.loads((manager.path(rid) / "design.json").read_bytes())
    measurement = a.get("measurement")
    if measurement is None:
        measurement = next(
            (
                v["measurement"]
                for p, v in frozen["configs"].items()
                if "measurement" in v and p.startswith("lib/" + a["library_id"] + "/" + a["cell_id"] + "/")
            ),
            {},
        )
    try:
        models = proof(s.w.state, rec["host_id"], frozen["models"], getattr(s.w, "pdk_lut_path", None))
        expected = identity(
            frozen,
            models,
            a.get("simulator", "spectre"),
            a.get("output_format", rec.get("output_format", "psfascii")),
            data["netlist_text"],
            measurement,
        )
        manager.read_inputs(rid)
    except DomainError:
        return finish("unverified")
    if (
        not measurement
        or digest(archive.get("workspace")) != rec.get("snapshot_sha256")
        or rec.get("design_sha256") != frozen["wire_sha256"]
        or any(
            rec.get(k) != expected[k]
            for k in (
                "root",
                "model_binding_sha256",
                "simulation_config_sha256",
                "measurement_sha256",
                "library_design_sha256",
            )
        )
    ):
        return finish("unverified")
    if rec.get("state") != "simulator_complete_pending_measurements":
        return finish(
            "running"
            if rec.get("state") in ("running", "queued", "submitted")
            else "pending"
            if rec.get("state") == "prepared"
            else "error"
        )
    if rec.get("collection_phase") != "complete":
        return finish("error")
    specs = _validate_specs(measurement.get("specs"))
    if not specs or any(not v["signal"] or v["min"] is None and v["max"] is None for v in specs):
        return finish("unverified")
    metrics = _extract_metrics_from_local_waveforms(manager, rid, specs)
    status, checks = _evaluate_specs_on_metrics(metrics, specs)
    result.update(
        checks=checks,
        manifest_sha256=rec["manifest_sha256"],
        files={p: digest(text.encode()) for p, text in frozen["files"].items()},
        evidence={
            k: rec[k] for k in ("simulation_config_sha256", "model_binding_sha256", "measurement_sha256")
        },
    )
    if any(v["status"] == "missing" for v in checks):
        return finish("error")
    return finish("passed" if status == "passed" else "failed")
