"""Bounded access to the synchronized in-memory project. Never resolve host paths."""
import hashlib
import json
import re

from spiceowl.domain.common import DomainError
from spiceowl.rnl_design import Design, design_sha
from spiceowl.rnl_electrical import electrical_text


def active_design(active, strict=False):
    return Design(active['text'], active.get('support_files'), entry=active.get('entry_path') or active['file_name'], aliases=active.get('aliases'), external=active.get('external_models',{}),strict=strict)


def selected_file(design, params):
    return design.target(**{key: params[key] for key in ('cell', 'file', 'instance_path') if key in params})


def design_state(active):
    design = active_design(active)
    unit = design.units[design.entry]
    return {'workspace_ref':active.get('workspace_ref'),'design_sha256': design.digest, 'ports': unit.ports[:128],
            'instances': [{k: i[k] for k in ('name', 'model', 'file') if k in i}
                          for i in unit.instances[:48]],
            'instance_count': len(unit.instances), 'file_count': len(design.sources),
            'truncated': len(unit.ports) > 128 or len(unit.instances) > 48 or len(design.sources) > 33,
            'reference_issues': design.issues[:10]}


def sha(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def _require(ok, message):
    if not ok:
        raise DomainError(message, 'invalid_tool_arguments')


def read_source(active, params):
    if not active:
        raise DomainError('No synced circuit. Open or sync a project first.', 'no_active_circuit')
    _require(not set(params) - {'file', 'cell', 'instance_path', 'design_sha256', 'offset', 'limit', 'view', 'find', 'sha256'},
             'Expected file, view, offset, limit, find or sha256.')
    view = params.get('view', 'raw')
    file = params.get('file', active['file_name'])
    _require(view in ('raw', 'electrical', 'manifest', 'maestro', 'summary') and isinstance(file, str), 'Invalid view or file.')
    support = active.get('support_files') or {}
    design = active_design(active)
    if 'design_sha256' in params and params['design_sha256'] != design.digest:
        raise DomainError('Design changed. Refresh read_state.', 'source_changed')
    file = selected_file(design, params)
    if view == 'summary':
        _require(file in design.units, 'Not a referenced Cell.')
        text = json.dumps(design.units[file].summary(), ensure_ascii=False)
    elif view == 'manifest':
        data = {**design.manifest(), 'entry': design.entry, 'entry_sha256': sha(active['text']),
                'support_files': sorted(support), 'maestro': isinstance(active.get('maestro_config'), dict)}
        text = json.dumps(data, ensure_ascii=False)
    elif view == 'maestro':
        _require(isinstance(active.get('maestro_config'), dict), 'No synced Maestro config.')
        text = json.dumps(active['maestro_config'], ensure_ascii=False, indent=2)
    else:
        text = active['text'] if file == design.entry else support.get(file)
        _require(isinstance(text, str), 'Unknown text file. Read view=manifest for exact file names.')
    return source_page(text, params, file, design.digest, active.get('workspace_ref'))


def source_page(text, params, file, design_digest, workspace_ref=None):
    view = params.get('view', 'raw')
    meta = {}
    if view == 'electrical':
        meta['source_sha256'] = sha(text)
        text = electrical_text(text, package=file.lower().endswith('.rnl'))
    digest = sha(text)
    if 'sha256' in params and digest != params['sha256']:
        raise DomainError('Source changed. Read again from offset 0.', 'source_changed')
    offset = params.get('offset', 0)
    limit = params.get('limit', 4096)
    _require(type(offset) is int and 0 <= offset <= len(text), 'Invalid character offset.')
    _require(type(limit) is int and 1 <= limit <= 16384, 'limit must be 1..16384 characters.')
    if 'find' in params:
        query = params['find']
        _require(isinstance(query, str) and 0 < len(query) <= 1024, 'Expected a non-empty literal find string.')
        offset = text.find(query, offset)
        _require(offset >= 0, 'Text not found in the selected source.')
    end = min(len(text), offset + limit)
    return {**meta, 'workspace_ref': workspace_ref, 'view': view, 'design_sha256': design_digest,
            'file': file if view in ('raw', 'electrical') else None, 'sha256': digest,
            'offset': offset, 'total_chars': len(text), 'text': text[offset:end],
            'next_offset': end if end < len(text) else None, 'truncated': end < len(text)}


def delivery(active, status):
    """Conservative source + canvas preflight, not electrical or visual signoff."""
    if not active:
        raise DomainError('No synced circuit.', 'no_active_circuit')
    text = active['text']
    digest = sha(text)
    # Only consider directives inside actual RNL comment records, not prose or label strings.
    records = []
    depth = 0
    for line in text.splitlines():
        match = re.match(r'^\s*(?://|\*)\s*(.*)', line)
        if not match:
            depth = 0
            continue
        body = re.sub(r'"(?:\\.|[^"\\])*"', '""', match[1])
        if not depth and not re.match(r'@RNL\b', body):
            continue
        records.append(body)
        depth = max(0, depth + body.count('{') - body.count('}'))
    rnl = '\n'.join(records)
    status = status or {}
    stats = status.get('stats') or {}
    count = stats.get('instances', 0)
    design = active_design(active)
    checks = {
        'references': not design.issues,
        'matching_design': status.get('design_sha256', digest) == design.digest,
        'placement_in_file': bool(re.search(r'@PLACE\s*\(', rnl)),
        'wiring_in_file': bool(re.search(r'@WIRE\b', rnl)),
        'matching_canvas': status.get('source_sha256') == digest,
        'compiled': status.get('status') == 'ready' and status.get('error_count') == 0
                    and not status.get('auto_layout_error'),
        'all_instances_placed': count > 0 and stats.get('placed_instances') == count
                                and stats.get('unplaced_instances') == 0,
        'wires_drawn': stats.get('wire_segments', 0) > 0 and stats.get('unrouted') == 0,
    }
    issues = [key for key, ok in checks.items() if not ok] + design.issues[:8]
    for path, unit in design.units.items():
        if path != design.entry and unit.instances:
            body = design.sources[path]
            if not all(re.search(r'@' + key + r'\b', body) for key in ('PLACE', 'WIRE')):
                issues.append('missing saved geometry: ' + path)
    return {'workspace_ref':active.get('workspace_ref'),'model_bindings':design.models,
            'written_to_disk':bool(active.get('workspace_ref')), 'verification':'unverified',
            'file': active['file_name'], 'design_sha256': design.digest, 'source_sha256': digest, 'checks': checks,
            'issues': issues, 'preflight_passed': not issues,
            'next': ('Complete placement and wiring in the saved RNL.' if not all(
                checks[k] for k in ('placement_in_file', 'wiring_in_file')) else
                'Open the same source in AInalog and verify compilation and routing.' if issues else
                'Inspect every level for readable labels, correct pins and complete routing before delivery.')}


def render_outcome(text, receipt, support=None):
    digest = sha(text)
    design = design_sha(text, support)
    matches = bool(receipt and receipt.get('source_sha256') == digest and receipt.get('design_sha256', digest) == design)
    ok = matches and receipt.get('status') == 'ready' and receipt.get('error_count') == 0
    return {'source_sha256': digest, 'design_sha256': design, 'receipt_received': receipt is not None,
            'synced_to_ui': matches, 'render_verified': ok, 'render_ok': ok}


def bounded_read(result, page, operation, params):
    """Keep direct read responses inside all three transports, including JSON escaping."""
    text = json.dumps(result, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
    if page is None and len(text) <= 240000 and len(json.dumps(result)) <= 240000:
        return result
    page = {} if page is None else page
    _require(isinstance(page, dict) and not set(page) - {'offset', 'limit', 'sha256'},
             'page accepts offset, limit and sha256.')
    chunk = read_source({'file_name': operation + '.json', 'text': text}, page)
    next_offset = chunk['next_offset']
    return {**chunk, 'view': 'json_fragment', 'operation': operation,
            **{key: params[key] for key in ('run_id', 'dataset', 'batch_id') if key in params},
            'next_page': {'offset': next_offset, 'sha256': chunk['sha256']} if next_offset is not None else None,
            'instructions': 'Repeat this read with arguments.page=next_page. Join text pages before parsing JSON.'}
