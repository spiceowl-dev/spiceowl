"""Transport-neutral, bounded simulation tools. Active operations belong to hosts.

An embedding host supplies explicit readers and finite operation callbacks. It
must enforce policy(name, arguments) before dispatch. The standalone Codex bridge
does so with a frozen human-review card. No model argument grants authorization.
"""
from copy import deepcopy
import json
import re

from spiceowl.domain.common import DomainError
from spiceowl.embedded import dispatch_read_tool, read_tool_definitions

MAX_ARGUMENT_BYTES = 2 * 1024 * 1024
MAX_RESULT_BYTES = 2 * 1024 * 1024


def _object(properties=None, required=()):
    return {'type': 'object', 'properties': properties or {}, 'required': list(required), 'additionalProperties': False}


_TEXT = {'type': 'string', 'maxLength': 1024 * 1024}
_ID = {'type': 'string', 'minLength': 1, 'maxLength': 180, 'pattern': r'^[A-Za-z0-9_][A-Za-z0-9_.-]{0,179}$'}
_SHA = {'type': 'string', 'pattern': r'^[a-f0-9]{40}$'}
_JSON = {'type': 'object'}
_SUPPORT = {'type': 'object', 'maxProperties': 64, 'additionalProperties': _TEXT}
_HOSTS = {'type': 'array', 'minItems': 1, 'maxItems': 32, 'uniqueItems': True, 'items': _ID}
_OPS = ['spec_analyze', 'coherent_fft', 'sine_fit3', 'sine_fit4', 'weight_calibrate',
        'reconstruct_codes', 'histogram_linearity', 'tran_metrics', 'ac_metrics', 'dc_op_metrics']


def _definition(name, description, schema, effect='read'):
    return {'name': name, 'description': description, 'inputSchema': schema,
            'annotations': {'readOnlyHint': effect == 'read', 'destructiveHint': False,
                'idempotentHint': effect == 'read', 'openWorldHint': effect != 'read'}}


_PURE = [
    _definition('spiceowl_inspect_agent_source', 'Inspect supplied Spectre/Verilog-A source bytes and explicit helpers. Never reads a path or runs a solver.',
        _object({'source': _TEXT, 'source_id': {'type': 'string', 'maxLength': 512}, 'support_files': _SUPPORT}, ('source',))),
    _definition('spiceowl_netlist_requirements', 'Inspect supplied netlist for model requirements. For managed hierarchies check read_design dependencies and model_status. Never infer binding from an instance prefix, symbol or cache hit.',
        _object({'source': _TEXT, 'mode': {'type': 'string', 'enum': ['model-discovery', 'agent-tb']}, 'support_files': _SUPPORT}, ('source',))),
    _definition('spiceowl_validate_agent_tb', 'Statically validate authored DUT/TB, dependencies and complete criteria. static_ready grants no simulation authority.',
        _object({'source': _TEXT, 'testbench': _TEXT, 'criteria': _JSON, 'pdk_binding': _JSON, 'support_files': _SUPPORT}, ('source', 'testbench', 'criteria', 'pdk_binding'))),
    _definition('spiceowl_prepare_experiment', 'Compile explicit committed source text and a registered recipe into a frozen bundle. Does not stage or launch.',
        _object({'sources': _SUPPORT, 'selection': _JSON, 'spec': _JSON, 'model_profile': _JSON}, ('sources', 'selection', 'spec', 'model_profile'))),
    _definition('spiceowl_pdk_scope_catalog', 'Page entry/section IDs in an already supplied PDK metadata inventory; no filesystem or network read.',
        _object({'library': _JSON, 'entry_id': {'type': ['string', 'null']}, 'offset': {'type': 'integer', 'minimum': 0},
                 'limit': {'type': 'integer', 'minimum': 1, 'maximum': 64}}, ('library',))),
    _definition('spiceowl_project_pdk_scopes', 'Project explicitly selected same-entry sections into a frozen dependency proposal; never selects a corner or runs an audit.',
        _object({'library': _JSON, 'requirements': _JSON, 'server_identity': _JSON, 'entry_id': {'type': 'string'},
                 'section_ids': {'type': 'array', 'minItems': 1, 'maxItems': 64, 'items': {'type': 'string'}},
                 'tmi_option_id': {'type': ['string', 'null']}}, ('library', 'requirements', 'server_identity', 'entry_id', 'section_ids'))),
    _definition('spiceowl_verify_scope_audit', 'Compare an explicit selected scope with its audit receipt. Comparison alone does not prove current remote freshness or authorize execution.',
        _object({'selection': _JSON, 'audit': _JSON, 'audit_config': _JSON}, ('selection', 'audit', 'audit_config'))),
    _definition('spiceowl_diagnose_spectre', 'Classify supplied bounded log evidence. Connection loss is not job failure; suggestions cannot change settings.',
        _object({'log_text': _TEXT, 'execution_state': {'type': 'string', 'enum': ['queued', 'running', 'completed', 'failed', 'cancelled', 'unknown']},
                 'exit_code': {'type': ['integer', 'null'], 'minimum': -255, 'maximum': 255},
                 'acceptance': {'type': ['object', 'null']}, 'oom_evidence': {'type': ['object', 'null']}}, ('log_text', 'execution_state', 'exit_code'))),
    _definition('spiceowl_parse_psf', 'Parse supplied bounded native PSF ASCII. Does not read server files or infer scientific validity from a parse.',
        _object({'text': _TEXT, 'analysis_kind': {'type': 'string', 'enum': ['tran', 'ac', 'dc', 'dc_op']},
                 'analysis_name': {'type': ['string', 'null']}}, ('text', 'analysis_kind'))),
    _definition('spiceowl_adctools', 'Deterministic metrics on explicit arrays. Supply backend in arguments. For required fields use chipdock_workbench help {name:"coherent_fft"}.',
        _object({'operation': {'type': 'string', 'enum': _OPS}, 'arguments': _JSON}, ('operation', 'arguments'))),
    _definition('spiceowl_next_action', 'Evaluate an explicit experiment/run snapshot and return bounded missing fields, permitted next operations, and forbidden actions without network or filesystem I/O.',
        _object({'state': _JSON}, ('state',))),
]

# Only these host-bound operations can be attached. Their handlers retain the
# execution owner's authentication, target validation and review ledger.
_OWNER = [
    _definition('spiceowl_probe_host', 'Refresh one registered SSH host only when requested. Prefer stored observations for recommendations.', _object({'host_id': _ID}, ('host_id',)), 'approval'),
    _definition('spiceowl_scan_resources', 'Refresh selected SSH hosts together on request. Reuse current telemetry when available.', _object({'host_ids': _HOSTS}, ('host_ids',)), 'approval'),
    _definition('spiceowl_recommend_hosts', 'Evaluate explicit CPU/RAM requirements (requirements: {cpu_count or cpus, memory_bytes or memory_gib, simulator}) against stored resource observations; does not contact a host.', _object({'host_ids': _HOSTS, 'requirements': _JSON}, ('host_ids', 'requirements'))),
    _definition('spiceowl_pdk_lookup', 'Query an operator-selected existing PDK LUT with explicit observation scope. A cache hit never replaces a fresh audit.',
        _object({'operation': {'type': 'string', 'enum': ['lookup', 'query_bindings', 'query_best_bindings', 'query_library_devices', 'lookup_library_models']}, 'arguments': _JSON}, ('operation', 'arguments'))),
    _definition('spiceowl_onboarding', 'Call the configured execution owner for one finite onboarding operation. Writes/remote checks require human review; Service review and submission remain separate.',
        _object({'operation': {'type': 'string'}, 'arguments': _JSON}, ('operation', 'arguments')), 'approval'),
    _definition('spiceowl_runtime', 'Read the configured execution owner runtime snapshot; never creates a second Runner.', _object()),
    _definition('spiceowl_live_control', 'Request one configured Runner action after human tool review. Preserve original identity after uncertainty; never retries automatically.',
        _object({'operation': {'type': 'string', 'enum': ['scan', 'prepare', 'run', 'inspect', 'submit', 'status', 'collect', 'watch', 'unwatch']},
                 'arguments': _JSON}, ('operation', 'arguments')), 'approval'),
    _definition('spiceowl_lookup_submission', 'Reconcile one original submission key through the configured owner. Lookup never authorizes replay.',
        _object({'key': {'type': 'string', 'minLength': 8, 'maxLength': 160}}, ('key',))),
    _definition('spiceowl_direct_read', 'Read saved direct runs and local waveforms, or guides. skills {} lists guides; skill {name,if_sha256?} reads one. Use rnl-syntax only if absent from context. inspect/inputs/report {run_id}; waveform_query {run_id,dataset,signals:[...]}, waveform_measure {run_id,dataset,signal} (local collected data only; allow_remote unsupported). For paged JSON repeat with arguments.page=next_page.',
        _object({'operation': {'type': 'string', 'enum': ['list', 'inspect', 'inputs', 'lookup', 'report', 'ai_report', 'scope_reports', 'scope_report', 'waveform_index', 'waveform_query', 'waveform_cycles', 'waveform_measure', 'recovery_reports', 'log_tail', 'watch_events', 'watch_policy', 'watch_script', 'batch_list', 'batch_inspect', 'batch_report', 'skills', 'skill']},
                 'arguments': _JSON}, ('operation', 'arguments'))),
    _definition('spiceowl_direct_control', 'Direct simulation, reports and watch settings. For managed submit verify active TB workspace_ref via read_state, pass host_id and active design_sha256, omit netlist overrides. Connector freezes disk inputs. For managed batch_prepare supply workspace_ref explicitly. Standalone decks need their support_files. submit returns run_id. stage_and_launch/status/collect/cancel/delete take run_id. Check authorization and reconcile uncertain submissions. Use chipdock_workbench help {name:"submit"}.',
        _object({'operation': {'type': 'string', 'enum': ['submit', 'stage_and_launch', 'prepare', 'stage', 'launch', 'status', 'cancel', 'collect', 'delete', 'render_fast_report', 'render_fast_scope_report', 'save_ai_report', 'save_scope_report', 'update_watch_config', 'save_watch_script', 'test_watch_script', 'watch_record_decision', 'batch_prepare', 'batch_dispatch', 'batch_refresh', 'batch_cancel']},
                 'arguments': _JSON}, ('operation', 'arguments')), 'approval'),
    _definition('spiceowl_library_browse', 'Read-only browse or search remote SSH directories, Cadence cds.lib libraries, Virtuoso schematic/maestro views, and circuit netlists on a registered host. Runs immediately without human approval. Use operation="find" with query (e.g. "2026_pipeline research4 tb_amp") to locate libraries/schematics quickly.',
        _object({
            'host_id': _ID,
            'operation': {'type': 'string', 'enum': ['browse', 'find']},
            'path': {'type': 'string', 'maxLength': 2048},
            'query': {'type': 'string', 'minLength': 1, 'maxLength': 512},
            'max_depth': {'type': 'integer', 'minimum': 1, 'maximum': 6},
        }), 'read'),
    _definition('spiceowl_library_open', 'Read-only open a remote netlist or export a Virtuoso OA schematic (with Maestro simulation setup and RNL 0.4 geometry) directly into the user webpage editor and Library Manager state. Remote import only. Use chipdock_workbench read_design for local managed Cells. Does not write remote files or launch simulation.',
        _object({
            'host_id': _ID,
            'mode': {'type': 'string', 'enum': ['schematic', 'netlist']},
            'remote_path': {'type': 'string', 'minLength': 1, 'maxLength': 2048},
            'include_maestro': {'type': 'boolean'},
            'maestro_view': {'type': 'string', 'maxLength': 120},
            'preserve_rnl': {'type': 'boolean'},
            'cds_lib': {'type': 'string', 'maxLength': 2048},
        }, ('mode', 'remote_path')), 'read'),
    _definition('spiceowl_ui_configure', 'Update any option on the active SpiceOwl webpage immediately (target server, simulator, backend, CPUs, memory, wall time, output format, run name, netlist text, surgical netlist_edits, or appended statements, include dirs, remote env, LSF/Slurm scheduler, overnight recovery policy, or active page/tab: setup, recovery on direct; overview for run history & control). Only updates UI drafts and view options. For managed source edits prefer native files. With no native access use chipdock_workbench apply_changes. This tool neither writes library files nor launches simulation.',
        _object({
            'page': {'type': 'string', 'enum': ['quickstart', 'hosts', 'direct', 'overview', 'agents']},
            'direct_tab': {'type': 'string', 'enum': ['setup', 'recovery']},
            'host_id': _ID,
            'target_mode': {'type': 'string', 'enum': ['host', 'pool']},
            'simulator': {'type': 'string', 'enum': ['spectre', 'ngspice']},
            'backend': {'type': 'string', 'enum': ['ssh_direct', 'lsf', 'slurm']},
            'run_key': {'type': 'string', 'maxLength': 128},
            'cpus': {'type': 'integer', 'minimum': 1, 'maximum': 4096},
            'memory_gib': {'type': 'number', 'minimum': 0.001, 'maximum': 1048576},
            'wall_seconds': {'type': 'integer', 'minimum': 60, 'maximum': 604800},
            'output_format': {'type': 'string', 'enum': ['psfbin', 'psfascii', 'raw']},
            'recheck_resources': {'type': 'boolean'},
            'allow_collect': {'type': 'boolean'},
            'netlist_text': _TEXT,
            'netlist_edits': {
                'type': 'array',
                'maxItems': 32,
                'items': _object({
                    'find': {'type': 'string', 'minLength': 1, 'maxLength': 8192},
                    'replace': {'type': 'string', 'maxLength': 16384},
                    'replace_all': {'type': 'boolean'},
                }, ('find', 'replace')),
            },
            'append_netlist': _TEXT,
            'include_dirs': {'type': 'array', 'maxItems': 64, 'items': {'type': 'string', 'maxLength': 1024}},
            'env_modules': {'type': 'array', 'maxItems': 32, 'items': {'type': 'string', 'maxLength': 128}},
            'env_scripts': {'type': 'array', 'maxItems': 32, 'items': {'type': 'string', 'maxLength': 512}},
            'remote_python': {'type': 'string', 'maxLength': 256},
            'remote_root': {'type': 'string', 'maxLength': 256},
            'scheduler': _JSON,
            'recovery_policy': _JSON,
        }), 'read'),
    _definition('spiceowl_open_ui', 'Open SpiceOwl UI or report. Return markdown_link; use available host preview if requested.',
        _object({
            'view': {'type': 'string', 'enum': ['direct', 'overview', 'hosts', 'quickstart', 'agents']},
            'run_id': _ID,
            'open_browser': {'type': 'boolean'},
        }), 'read'),
    _definition('chipdock_workbench', 'AInalog circuit, canvas, working tree, Git, reviews and TB CI. Always pass arguments ({} if empty). help {name:"operation",tool?:full_name} gives inputs. read_state shows active_circuit.workspace_ref when bound. For managed roots use workspace_info and read_design (working by default). Prefer native file tools on the managed working tree. Use read_source view=electrical for text without layout, raw for canonical paths and hashes, apply_changes for registered files when native access is unavailable. Disk edits affect all parents. Before layout use find_symbol and inspect_symbol, edit model_bindings in library.json and sync_pdk_symbols per entry. Check impact, check_library and check_delivery. Use native Git. Before an authorized commit check_library source_mode=index. review is local only. Use matched run evidence for CI.',
        _object({
            'operation': {'type': 'string', 'enum': ['help', 'read_source', 'check_delivery', 'read_state', 'switch_project', 'sync_to_sim', 'open_waveforms', 'set_dc_annotation', 'focus_panel', 'manage_panels', 'log_milestone', 'run_tb_ci', 'find_symbol', 'inspect_symbol', 'sync_pdk_symbols', 'workspace_info', 'read_design', 'check_library', 'apply_changes', 'impact', 'review', 'restore_design', 'restore_checkpoint']},
            'arguments': _JSON,
        }, ('operation', 'arguments')), 'approval'),
]


def _json_copy(value, limit):
    def bounded(item, depth=0):
        if depth > 32:
            raise ValueError('depth')
        if type(item) is dict:
            if len(item) > 16384 or any(type(key) is not str for key in item): raise ValueError('object')
            for value in item.values(): bounded(value, depth + 1)
        elif type(item) is list:
            if len(item) > 200000: raise ValueError('array')
            for value in item: bounded(value, depth + 1)
        elif item is not None and type(item) not in (str, int, float, bool): raise ValueError('type')
    try:
        bounded(value)
        raw = json.dumps(value, ensure_ascii=True, allow_nan=False)
        if len(raw.encode()) > limit: raise ValueError('size')
        return json.loads(raw)
    except (ValueError, TypeError, RecursionError, OverflowError):
        raise DomainError('Tool data exceeds its finite JSON limits or is not valid JSON.', 'invalid_tool_data') from None


def _validate(value, schema, _path='arguments'):
    expected = schema.get('type')
    if isinstance(expected, list):
        matches = any(_type_matches(value, item) for item in expected)
    else:
        matches = expected is None or _type_matches(value, expected)
    if not matches or 'enum' in schema and value not in schema['enum']:
        if 'enum' in schema and matches:
            allowed = ', '.join(repr(x) for x in schema['enum'][:24])
            raise DomainError(f"Tool argument '{_path}' value {value!r} does not match allowed enum [{allowed}].", 'invalid_tool_arguments')
        raise DomainError(f"Tool argument '{_path}' type does not match its schema (expected {expected}).", 'invalid_tool_arguments')
    if type(value) is dict:
        properties = schema.get('properties', {})
        missing = sorted(set(schema.get('required', ())) - set(value))
        if missing or len(value) > schema.get('maxProperties', 16384):
            detail = f" missing required fields: {', '.join(missing)}" if missing else ' oversized object'
            raise DomainError(f"Tool argument '{_path}' fields are incomplete or oversized ({detail.strip()}).", 'invalid_tool_arguments')
        for key, item in value.items():
            child_path = f'{_path}.{key}' if _path else key
            if key in properties: _validate(item, properties[key], child_path)
            elif schema.get('additionalProperties') is False:
                raise DomainError(f"Unexpected tool argument '{child_path}'; model arguments cannot choose paths or approvals.", 'invalid_tool_arguments')
            elif isinstance(schema.get('additionalProperties'), dict): _validate(item, schema['additionalProperties'], child_path)
    elif type(value) is list:
        if not schema.get('minItems', 0) <= len(value) <= schema.get('maxItems', 200000):
            raise DomainError(f"Tool array '{_path}' length is out of bounds.", 'invalid_tool_arguments')
        if schema.get('uniqueItems') and len({json.dumps(item, sort_keys=True) for item in value}) != len(value):
            raise DomainError(f"Tool array '{_path}' items must be distinct.", 'invalid_tool_arguments')
        for idx, item in enumerate(value): _validate(item, schema.get('items', {}), f'{_path}[{idx}]')
    elif type(value) is str:
        if not schema.get('minLength', 0) <= len(value) <= schema.get('maxLength', 1024 * 1024) or 'pattern' in schema and not re.fullmatch(schema['pattern'], value):
            raise DomainError(f"Tool string '{_path}' length or format is invalid.", 'invalid_tool_arguments')
    elif type(value) in (int, float):
        if value < schema.get('minimum', float('-inf')) or value > schema.get('maximum', float('inf')):
            raise DomainError(f"Tool numeric argument '{_path}' is out of bounds.", 'invalid_tool_arguments')


def _type_matches(value, expected):
    return {'object': type(value) is dict, 'array': type(value) is list, 'string': type(value) is str,
            'integer': type(value) is int, 'number': type(value) in (int, float),
            'boolean': type(value) is bool, 'null': value is None}.get(expected, False)


class SimulationToolDispatcher:
    """Pure engine calls plus explicitly injected host capabilities, without IO at init."""
    def __init__(self, *, mode='embedded_in_circuitgit', read_views=None, owner_handlers=None, policy_override=None):
        from spiceowl.agent_channel import normalize_agent_mode
        self.mode = normalize_agent_mode(mode)
        if read_views is not None:
            from spiceowl.read_api import ReadViews
            if not isinstance(read_views, ReadViews):
                raise DomainError('Provide an already opened ReadViews, never a data directory.', 'read_views_unavailable')
        self.read_views = read_views
        self._policy_override = policy_override
        self._handlers = dict(owner_handlers or {})
        allowed = {entry['name'] for entry in _OWNER}
        if set(self._handlers) - allowed or any(not callable(value) for value in self._handlers.values()):
            raise DomainError('Only finite host-owned operations can be bound.', 'invalid_tool_binding')
        definitions = [*_PURE, *(entry for entry in _OWNER if entry['name'] in self._handlers)]
        if read_views is not None: definitions = [*read_tool_definitions(), *definitions]
        self._definitions = {entry['name']: deepcopy(entry) for entry in definitions}
        reader = self._handlers.get('spiceowl_direct_read')
        if reader is not None and hasattr(reader, 'operation_names'):
            tool = self._definitions['spiceowl_direct_read']
            tool['inputSchema']['properties']['operation']['enum'] = list(reader.operation_names)
            tool['description'] = 'Workflow guides only. skills {} lists guides, skill {name,if_sha256?} reads one. Direct execution disabled.'
        owner = self._handlers.get('spiceowl_onboarding')
        if owner is not None and hasattr(owner, 'operation_names'):
            self._definitions['spiceowl_onboarding']['inputSchema']['properties']['operation']['enum'] = list(owner.operation_names)
            self._definitions['spiceowl_onboarding']['description'] += ' Call operation=catalog with empty arguments first for exact per-operation schemas.'

    def definitions(self):
        return deepcopy(list(self._definitions.values()))

    def policy(self, name, arguments):
        entry = self._definitions.get(name)
        if entry is None: return 'deny'
        if name == 'chipdock_workbench' and isinstance(arguments, dict):
            op = arguments.get('operation')
            params = arguments.get('arguments') or {}
            if not isinstance(params, dict):
                return 'deny'
            if (op in ('apply_changes', 'restore_checkpoint', 'run_tb_ci', 'sync_pdk_symbols')
                    or (op == 'restore_design' and params.get('apply') is True)
                    or (op == 'review' and params.get('action') == 'create')):
                return 'approval'
            return 'read'
        if name == 'spiceowl_onboarding' and isinstance(arguments, dict):
            if arguments.get('operation') in getattr(self._handlers[name], 'read_operations', ()):
                return 'read'
        if callable(self._policy_override):
            override = self._policy_override(name, arguments)
            if override in ('read', 'approval', 'deny'):
                return override
        return 'read' if entry['annotations']['readOnlyHint'] else 'approval'

    def dispatch(self, name, arguments, *, context=None):
        entry = self._definitions.get(name)
        if entry is None:
            raise DomainError('Tool is unknown or not configured by the execution owner.', 'tool_unavailable')
        arguments = _json_copy(arguments, MAX_ARGUMENT_BYTES)
        _validate(arguments, entry['inputSchema'])
        if name in {row['name'] for row in read_tool_definitions()}:
            result = dispatch_read_tool(self.read_views, name, arguments)
        elif name in self._handlers:
            result = self._handlers[name](arguments, context=_json_copy(context or {}, 16384))
        else:
            result = self._pure(name, arguments)
        return _json_copy(result, MAX_RESULT_BYTES)

    @staticmethod
    def _pure(name, args):
        if name == 'spiceowl_inspect_agent_source':
            from spiceowl.onboarding.agent_tb import inspect_agent_source
            return inspect_agent_source(**args)
        if name == 'spiceowl_netlist_requirements':
            from spiceowl.onboarding.pdk_discovery import inspect_netlist
            return inspect_netlist(**args)
        if name == 'spiceowl_validate_agent_tb':
            from spiceowl.onboarding.agent_tb import validate_agent_tb
            return validate_agent_tb(**args)
        if name == 'spiceowl_prepare_experiment':
            from spiceowl.experiments.recipes import prepare_experiment
            # Engine compilation returns byte-preserved files. JSON uses exact
            # UTF-8 text here; its existing manifest still binds original bytes.
            result = prepare_experiment(**(args | {'sources': {key: text.encode('utf-8') for key, text in args['sources'].items()}}))
            def text_files(value):
                if isinstance(value, bytes): return value.decode('utf-8')
                if isinstance(value, dict): return {key: text_files(item) for key, item in value.items()}
                if isinstance(value, list): return [text_files(item) for item in value]
                return value
            return text_files(result)
        if name == 'spiceowl_pdk_scope_catalog':
            from spiceowl.onboarding.pdk_scope import library_scope_catalog
            return library_scope_catalog(**args)
        if name == 'spiceowl_project_pdk_scopes':
            from spiceowl.onboarding.pdk_scope import project_library_scopes
            return project_library_scopes(**args)
        if name == 'spiceowl_verify_scope_audit':
            from spiceowl.onboarding.pdk_scope import verify_scope_selection_audit
            return verify_scope_selection_audit(**args)
        if name == 'spiceowl_diagnose_spectre':
            from spiceowl.integrations.spectre_diagnostics import diagnose_spectre
            return diagnose_spectre(**args)
        if name == 'spiceowl_parse_psf':
            from spiceowl.integrations.spectre_results import parse_psf_ascii, parse_psf_analysis
            if args['analysis_kind'] == 'tran': return parse_psf_ascii(args['text'])
            return parse_psf_analysis(**args)
        if name == 'spiceowl_adctools':
            from spiceowl.adctools import AnalysisError, analyze
            try:
                return analyze(**args)
            except AnalysisError as exc:
                # This pure algorithm's declared validation/dependency errors
                # are correctable inputs, never uncertain remote execution.
                raise DomainError(str(exc), exc.code) from None
        if name == 'spiceowl_next_action':
            from spiceowl.orchestrator import evaluate_next_action
            return evaluate_next_action(args['state'])
        raise DomainError('Unknown engine tool.', 'unknown_tool')
