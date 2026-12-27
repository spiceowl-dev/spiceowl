"""External declarations transported with a Virtuoso import. Never host verification receipts."""
import re

from .domain.common import DomainError
from .local_library_templates import LocalLibraryError, require
from .rnl_design import Design


def validate_bindings(rows):
    """Limit browser-supplied metadata to public model and OA identities."""
    from .workspace_symbols import validate_source

    require(isinstance(rows, dict), "Expected a model_bindings object")
    for model, row in rows.items():
        require(isinstance(model, str) and re.fullmatch(r"[\w.$+-]+", model)
                and isinstance(row, dict) and set(row) <= {"kind", "port_count", "symbol", "library", "section"},
                "Invalid imported model declaration")
        count = row.get("port_count")
        require(type(count) is int and count > 0 and row.get("kind") in ("pdk", "standard_cell"),
                f"Invalid model kind or port count: {model}")
        for field in ("library", "section"):
            if field in row:
                require(isinstance(row[field], str) and re.fullmatch(r"[\w.+-]+", row[field]),
                        f"Invalid {field} for {model}")
        if "symbol" in row:
            validate_source(row["symbol"], count)
            for terminal in row["symbol"].get("terminal_order", []):
                require(not re.search(r"[/\\\x00-\x1f]", terminal), "Invalid OA terminal")
    return rows


def _merge(name, old, new):
    """Fill missing fields, retaining richer records and rejecting incompatible identities."""
    result = dict(old)
    for key, value in new.items():
        prior = old.get(key)
        if key == "symbol" and prior is not None and value is not None:
            require(isinstance(prior, dict) and isinstance(value, dict), f"Invalid symbol for {name}")
            require(prior.get("view", "symbol") == value.get("view", "symbol"),
                    f"Conflicting OA view for {name}", "conflict", 409)
            result[key] = _merge(name, prior, value)
        elif prior is None:
            result[key] = value
        elif value is not None and prior != value:
            raise LocalLibraryError("conflict", f"Conflicting {key} for external model {name}", 409)
    return result


def exported_bindings(text, support, matches):
    """Use SI's actual model token and the matched OA instance, never a name lookup."""
    if not matches:
        return {}
    graph = Design(text, support, strict=False)
    rows = {}
    for instance, master, symbol in matches:
        name = instance["model"]
        if name not in graph.unresolved_models:
            continue
        count = len(instance["nets"])
        row = {"kind": "pdk", "port_count": count}
        if symbol:
            source = dict(zip(("library", "cell", "view"), master))
            order = symbol.get("spectreTermOrder", symbol.get("termOrder"))
            names = [term.get("name") for term in symbol.get("terms", [])]
            if (isinstance(order, list) and len(order) == count == len(names)
                    and all(isinstance(t, str) and t for t in order)
                    and len(set(order)) == count and set(order) == set(names)):
                source["terminal_order"] = order
            row["symbol"] = source
        try:
            validate_bindings({name: row})
            rows[name] = _merge(name, rows.get(name, {}), row)
        except LocalLibraryError as exc:
            raise DomainError(str(exc), "invalid_design") from exc
    return rows


def workspace_models(manifests, owner=None):
    """A missing optional OA source is compatible with an otherwise identical declaration."""
    models = {}
    for manifest in manifests.values():
        for name, row in manifest.get("model_bindings", {}).items():
            if name not in models:
                models[name] = row
                continue
            prior = models[name]
            if prior == row:
                continue
            try:
                electrical = {k: v for k, v in row.items() if k != "symbol"}
                if electrical != {k: v for k, v in prior.items() if k != "symbol"}:
                    models[name] = {"ambiguous": True}
                else:
                    models[name] = _merge(name, prior, row)
            except (LocalLibraryError, AttributeError):
                models[name] = {"ambiguous": True}
    # Do not change another library's active declaration merely because an
    # import elsewhere added compatible drawing metadata.
    for name, row in (manifests.get(owner) or {}).get("model_bindings", {}).items():
        if isinstance(models[name], dict) and not models[name].get("ambiguous"):
            models[name] = row
    return models


def import_manifest(workflow, head, manifest, text, support, bindings):
    """Plan the target manifest before either hierarchy validation or any draft write."""
    validate_bindings(bindings)
    try:
        needed = Design(text, support, strict=False).unresolved_models
    except DomainError as exc:
        raise LocalLibraryError("invalid_design", str(exc), 409) from exc
    _, manifests = workflow._load_all_manifests(head)
    known = workspace_models(manifests)
    target = dict(manifest.get("model_bindings", {}))
    for name in sorted(needed):
        existing = known.get(name, {})
        require(isinstance(existing, dict) and not existing.get("ambiguous"),
                f"Ambiguous external model {name}", "conflict", 409)
        if name in bindings:
            incoming = bindings[name]
            # SI has no standard-cell taxonomy. Keep a registered classification.
            if (existing.get("kind") == "standard_cell" and incoming.get("kind") == "pdk"
                    and "library" not in incoming and "section" not in incoming):
                incoming = {**incoming, "kind": "standard_cell"}
            target[name] = _merge(name, existing, incoming)
    updated = {**manifest, "model_bindings": target} if target else manifest
    effective = workspace_models({**manifests, manifest["id"]: updated})
    for name in needed:
        require(not effective.get(name, {}).get("ambiguous"),
                f"Ambiguous external model {name}", "conflict", 409)
    return updated
