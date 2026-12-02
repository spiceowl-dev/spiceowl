"""Operator-bound capabilities for the standalone window; no second Runner."""
import hashlib
import importlib
import json
from pathlib import Path
import sys

from spiceowl.domain.common import DomainError
from spiceowl.simulation_tools import SimulationToolDispatcher, _validate

OWNER_OPERATIONS = frozenset('''projects read sim_plan sim_preflight sim_submit sim_status
    sim_results request_status sim_runtime sim_saved_run sim_execute
    onboarding_netlist onboarding_ssh_hosts onboarding_session onboarding_probe
    onboarding_discover_pdk onboarding_veriloga_headers onboarding_pdk_scopes
    onboarding_select_pdk_scope onboarding_prepare onboarding_run onboarding_submission
    onboarding_inspect onboarding_waveforms_catalog onboarding_waveforms_mapping
    onboarding_waveforms_window onboarding_source onboarding_agent_tb_review
    onboarding_agent_tb onboarding_agent_tb_draft onboarding_agent_tb_prepare
    onboarding_analysis'''.split())


class CircuitGitOwner:
    """Typed calls to an explicitly installed/selected CircuitGit client SDK.

Service owns its existing config/journal and approval requests. No resolve,
approve, generic HTTP, shell, publication or canonical-source edit is exported.
"""
    def __init__(self, client_config, sdk_path=None):
        if sdk_path is not None:
            path = Path(sdk_path).expanduser()
            if not path.is_absolute() or not (path / 'ic_gateway' / 'service.py').is_file():
                raise DomainError('Select the explicit installed CircuitGit SDK parent directory.', 'owner_sdk_unavailable')
            # Only operator startup configuration controls import provenance.
            existing = sys.modules.get('ic_gateway.service')
            if existing and not Path(existing.__file__).resolve().is_relative_to(path.resolve()):
                raise DomainError('A different CircuitGit SDK is already loaded.', 'owner_sdk_conflict')
            sys.path.insert(0, str(path.resolve()))
        try:
            service = importlib.import_module('ic_gateway.service')
            contracts = importlib.import_module('ic_gateway.contracts')
        except ImportError:
            raise DomainError('Install or explicitly select the reviewed CircuitGit SDK.', 'owner_sdk_unavailable') from None
        try:
            self.service = service.Service(service.load_config(client_config))
            self.failure = service.Failure
            definitions = contracts.tools()
        except service.Failure as exc:
            raise DomainError('CircuitGit rejected the operator client configuration: ' + exc.code, 'owner_configuration_invalid') from None
        self.contracts = {row['name'].removeprefix('ic_'): row for row in definitions
                          if row['name'].removeprefix('ic_') in OWNER_OPERATIONS}
        self.operation_names = ['catalog', *sorted(self.contracts)]
        self.read_operations = {'catalog'} | (set(getattr(contracts, 'READ_ONLY', ())) & set(self.contracts))

    def __call__(self, payload, *, context):
        operation, arguments = payload['operation'], payload['arguments']
        if operation == 'catalog':
            if arguments:
                raise DomainError('Owner catalog takes empty arguments.', 'invalid_tool_arguments')
            return {'schema': 'spiceowl.owner-tool-catalog.v1', 'owner': 'circuitgit',
                'tools': list(self.contracts.values()), 'automatic_approval': False,
                'review': 'Use the existing gateway human review page; model calls cannot resolve requests.'}
        if operation not in self.contracts:
            raise DomainError('This owner operation is not exposed to the Agent.', 'tool_unavailable')
        _validate(arguments, self.contracts[operation]['inputSchema'])
        try:
            return self.service.call(operation, arguments)
        except self.failure as exc:
            # Keep safe review/reconciliation identity; never return config/key paths.
            allowed = {'review_url', 'request_id', 'fingerprint', 'state', 'status', 'operation',
                       'intake_id', 'plan_id', 'run_id', 'job_id', 'submission_key', 'revision'}
            details = {key: value for key, value in (exc.details or {}).items() if key in allowed}
            return {'ok': False, 'error': {'code': exc.code,
                'message': 'The execution owner returned ' + exc.code + '. Preserve the original request; use its human review page or status tool.'},
                'details': details, 'automatic_approval': False, 'replayed': False}


def _resolve_library_host(controller, host_id=None):
    hosts = controller.hosts.list() if hasattr(controller, 'hosts') else []
    if not hosts:
        raise DomainError('No registered SSH hosts are available. Connect at least one EDA server first.', 'host_unavailable')
    if host_id:
        for h in hosts:
            if h.get('host_id') == host_id:
                return h
        available = ', '.join(str(h.get('host_id')) for h in hosts[:12])
        raise DomainError(f'Host {host_id!r} is not registered. Available hosts: {available}.', 'host_not_found')
    verified = [h for h in hosts if (h.get('last_probe') or {}).get('identity', {}).get('verified')]
    return verified[0] if verified else hosts[0]


def _strip_rnl_preview(text, limit=12000):
    lines = []
    skip = False
    depth = 0
    for line in str(text or '').splitlines():
        if not skip and line.lstrip().startswith('//') and '@RNL' in line:
            skip = True
            depth = line.count('{') - line.count('}')
            if depth <= 0:
                skip = False
            continue
        if skip:
            depth += line.count('{') - line.count('}')
            if depth <= 0:
                skip = False
            continue
        lines.append(line)
    clean = '\n'.join(lines).strip()
    return clean[:limit] + ('\n... (truncated)' if len(clean) > limit else '')


def _apply_netlist_edits(netlist_text: str, edits: list) -> str:
    if not isinstance(netlist_text, str):
        raise DomainError('Active netlist text must be a string.', 'invalid_tool_arguments')
    if not isinstance(edits, list) or len(edits) > 32:
        raise DomainError('netlist_edits must be a list of at most 32 edit objects.', 'invalid_tool_arguments')
    updated = netlist_text
    for item in edits:
        if not isinstance(item, dict):
            raise DomainError('Each netlist_edits item must be an object with find and replace.', 'invalid_tool_arguments')
        if set(item) - {'find', 'replace', 'replace_all'}:
            raise DomainError('netlist_edits items accept only find, replace, and optional replace_all.', 'invalid_tool_arguments')
        find = item.get('find')
        replace = item.get('replace')
        replace_all = item.get('replace_all', False)
        if not isinstance(find, str) or not find or len(find) > 8192:
            raise DomainError('Each netlist_edits item requires a non-empty find string.', 'invalid_tool_arguments')
        if not isinstance(replace, str) or len(replace) > 16384:
            raise DomainError('Each netlist_edits item requires a replace string.', 'invalid_tool_arguments')
        if type(replace_all) is not bool:
            raise DomainError('netlist_edits replace_all must be a boolean.', 'invalid_tool_arguments')
        count = updated.count(find)
        if count == 0:
            raise DomainError('netlist_edits target was not found in the active netlist.', 'invalid_tool_arguments')
        if count > 1 and not replace_all:
            raise DomainError(
                'netlist_edits target matched multiple locations; add more context or set replace_all=true.',
                'invalid_tool_arguments',
            )
        updated = updated.replace(find, replace) if replace_all else updated.replace(find, replace, 1)
    return updated


def build_standalone_dispatcher(controller, *, live_client=None, pdk_lut_path=None,
                                circuitgit_client_config=None, circuitgit_sdk_path=None,
                                direct_manager=None, handoff_manager=None,
                                ui_patch_sink=None, ssh_dir=None,
                                active_source_box=None, circuitgit_entry_box=None,
                                on_run_launched=None,
                                ui_base_url_box=None, browser_opener=None):
    from spiceowl.read_api import open_read_views
    ssh_cfg = (Path(ssh_dir) / 'config') if ssh_dir else (Path.home() / '.ssh' / 'config')

    def library_browse(args, **_):
        from spiceowl.onboarding.ssh_import import browse_remote_netlists, find_remote_library_targets
        host = _resolve_library_host(controller, args.get('host_id'))
        ssh_target = host.get('ssh_target') or host.get('host_id')
        ssh_hostname = host.get('ssh_hostname')
        op = args.get('operation') or ('find' if args.get('query') else 'browse')
        if op == 'find':
            query = str(args.get('query') or '').strip()
            if not query:
                raise DomainError('operation="find" requires a non-empty query string.', 'invalid_tool_arguments')
            res = find_remote_library_targets(
                ssh_target,
                ssh_cfg if ssh_cfg.is_file() else None,
                query=query,
                path=args.get('path') or '~',
                max_depth=int(args.get('max_depth') or 5),
                max_results=int(args.get('max_results') or 12),
                ssh_hostname=ssh_hostname,
            )
            return {'host_id': host['host_id'], **res}
        res = browse_remote_netlists(
            ssh_target,
            ssh_cfg if ssh_cfg.is_file() else None,
            path=args.get('path') or '~',
            ssh_hostname=ssh_hostname,
        )
        return {'host_id': host['host_id'], **res}

    source_box = active_source_box if isinstance(active_source_box, dict) else {}

    def library_open(args, **_):
        from spiceowl.onboarding.ssh_import import export_remote_schematic, fetch_remote_netlist
        host = _resolve_library_host(controller, args.get('host_id'))
        ssh_target = host.get('ssh_target') or host.get('host_id')
        ssh_hostname = host.get('ssh_hostname')
        mode = args['mode']
        remote_path = args['remote_path']
        if mode == 'schematic':
            res = export_remote_schematic(
                ssh_target,
                ssh_cfg if ssh_cfg.is_file() else None,
                path=remote_path,
                include_maestro=bool(args.get('include_maestro', True)),
                preserve_rnl=bool(args.get('preserve_rnl', True)),
                maestro_view=args.get('maestro_view'),
                cds_lib=args.get('cds_lib'),
                ssh_hostname=ssh_hostname,
            )
        else:
            res = fetch_remote_netlist(
                ssh_target,
                ssh_cfg if ssh_cfg.is_file() else None,
                path=remote_path,
                include_dependencies=True,
                ssh_hostname=ssh_hostname,
            )
        source_box.clear()
        source_box.update({
            'host_id': host['host_id'],
            'ssh_target': ssh_target,
            'remote_path': res.get('remote_path') or remote_path,
            'file_name': res.get('file_name') or (f"{res.get('cell_name')}.scs" if res.get('cell_name') else 'exported_schematic.scs'),
            'netlist_text': res.get('text') or '',
            'support_files': dict(res.get('support_files') or {}),
            'project_name': res.get('lib_name') or res.get('cell_name') or None,
            'library_name': res.get('lib_name') or None,
            'cell_name': res.get('cell_name') or None,
            'view_name': res.get('view_name') or None,
            'from_schematic': mode == 'schematic',
            'maestro_applied': bool(res.get('maestro_applied')),
            'maestro_config': res.get('maestro_config') if isinstance(res.get('maestro_config'), dict) else None,
            'rnl_applied': bool(res.get('rnl_applied')),
            'rnl_stats': res.get('rnl_stats') if isinstance(res.get('rnl_stats'), dict) else None,
            'warnings': list(res.get('warnings') or []),
            'source_origin': 'ssh',
        })
        if isinstance(circuitgit_entry_box, dict):
            circuitgit_entry_box['entry'] = {
                'schema': 'spiceowl.circuitgit-entry.v1',
                'source': 'spiceowl_library_open',
                'project_name': source_box.get('project_name') or source_box.get('file_name'),
                'library_name': source_box.get('library_name'),
                'cell_name': source_box.get('cell_name'),
                'view_name': source_box.get('view_name'),
                'file_name': source_box.get('file_name'),
                'netlist_text': source_box.get('netlist_text') or '',
                'support_files': dict(source_box.get('support_files') or {}),
                'ssh_target': ssh_target,
                'remote_path': source_box.get('remote_path'),
                'from_schematic': bool(source_box.get('from_schematic')),
                'maestro_applied': bool(source_box.get('maestro_applied')),
                'maestro_config': source_box.get('maestro_config'),
                'rnl_applied': bool(source_box.get('rnl_applied')),
                'rnl_stats': source_box.get('rnl_stats'),
                'warnings': list(source_box.get('warnings') or []),
            }
        revision = None
        if callable(ui_patch_sink):
            revision = ui_patch_sink('library_open', {
                'host_id': host['host_id'],
                'ssh_target': ssh_target,
                'mode': mode,
                'payload': res,
            })
        summary = {
            'loaded_in_ui': revision is not None,
            'revision': revision,
            'host_id': host['host_id'],
            'mode': mode,
            'file_name': res.get('file_name'),
            'remote_path': res.get('remote_path'),
            'lib_name': res.get('lib_name'),
            'cell_name': res.get('cell_name'),
            'view_name': res.get('view_name'),
            'bytes': len((res.get('text') or '').encode('utf-8')),
            'support_files': sorted((res.get('support_files') or {}).keys())[:32],
            'maestro_applied': bool(res.get('maestro_applied')),
            'maestro_summary': (
                {
                    'view_name': (res.get('maestro_config') or {}).get('view_name'),
                    'analyses': (res.get('maestro_config') or {}).get('analyses') or [],
                    'variables': (res.get('maestro_config') or {}).get('variables') or {},
                    'corners': [c.get('name') for c in ((res.get('maestro_config') or {}).get('corners') or []) if c.get('enabled')],
                    'model_files_count': len((res.get('maestro_config') or {}).get('model_files') or []),
                } if isinstance(res.get('maestro_config'), dict) else None
            ),
            'rnl_applied': bool(res.get('rnl_applied')),
            'rnl_stats': res.get('rnl_stats'),
            'warnings': res.get('warnings') or [],
            'netlist_preview': _strip_rnl_preview(res.get('text') or ''),
        }
        return summary

    def ui_configure(args, **_):
        if not args:
            raise DomainError('Provide at least one UI option to configure.', 'invalid_tool_arguments')
        if 'host_id' in args:
            _resolve_library_host(controller, args['host_id'])
        patch_args = dict(args)
        if isinstance(args.get('netlist_text'), str) and args['netlist_text'].strip():
            source_box['netlist_text'] = args['netlist_text']
        if 'netlist_edits' in args:
            edits = patch_args.pop('netlist_edits')
            if edits:
                base_text = source_box.get('netlist_text')
                if not isinstance(base_text, str) or not base_text.strip():
                    raise DomainError(
                        'netlist_edits requires an active netlist (open a schematic/netlist or set netlist_text first).',
                        'invalid_tool_arguments',
                    )
                updated_text = _apply_netlist_edits(base_text, edits)
                source_box['netlist_text'] = updated_text
                patch_args['netlist_text'] = updated_text
        if isinstance(args.get('append_netlist'), str) and args['append_netlist'].strip():
            if source_box.get('netlist_text'):
                combined = source_box['netlist_text'].rstrip() + '\n\n' + args['append_netlist'].strip() + '\n'
                source_box['netlist_text'] = combined
                if 'netlist_text' in patch_args:
                    patch_args['netlist_text'] = combined
                    patch_args.pop('append_netlist', None)
        revision = None
        if callable(ui_patch_sink):
            revision = ui_patch_sink('ui_configure', patch_args)
        return {
            'applied': True,
            'revision': revision,
            'changed_fields': sorted(patch_args.keys()),
        }

    def open_ui_tool(args, **_):
        from spiceowl.acp_bridge.mcp_connector import open_spiceowl_ui
        base_url = (
            (ui_base_url_box.get('url') if isinstance(ui_base_url_box, dict) else None)
            or 'http://127.0.0.1:8765'
        )
        return open_spiceowl_ui(
            base_url,
            view=args.get('view', 'direct'),
            run_id=args.get('run_id'),
            open_browser=bool(args.get('open_browser', True)),
            ui_patch_sink=ui_patch_sink,
            browser_opener=browser_opener,
        )

    def chipdock_workbench(args, **_):
        op = args['operation']
        params = args.get('arguments') if isinstance(args.get('arguments'), dict) else {}
        builtin_projects = [
            {'project': '5t-ota', 'library_id': 'basics', 'cell_id': 'five-t-ota', 'label': '5T-OTA · 五管跨导运放'},
            {'project': '1g-adc', 'library_id': 'pipetisar-real', 'cell_id': 'TB_PIPE_RS9_N06', 'label': '1G 12-bit Pipeline-SAR ADC'},
            {'project': 'rc-smoke', 'library_id': 'basics', 'cell_id': 'rc-smoke', 'label': 'RC 低通滤波示例'},
        ]

        def _active_cached_payload():
            entry = circuitgit_entry_box.get('entry') if isinstance(circuitgit_entry_box, dict) else None
            entry_dict = entry if isinstance(entry, dict) else {}
            text = source_box.get('netlist_text') or entry_dict.get('netlist_text') or ''
            if not isinstance(text, str) or not text.strip():
                return None
            file_name = (
                source_box.get('file_name')
                or entry_dict.get('file_name')
                or (f"{source_box.get('cell_name') or entry_dict.get('cell_name')}.scs"
                    if (source_box.get('cell_name') or entry_dict.get('cell_name')) else 'circuit.scs')
            )
            return {
                'text': text,
                'file_name': file_name,
                'project_name': source_box.get('project_name') or entry_dict.get('project_name') or source_box.get('library_name') or entry_dict.get('library_name') or file_name,
                'lib_name': source_box.get('library_name') or entry_dict.get('library_name') or '',
                'cell_name': source_box.get('cell_name') or entry_dict.get('cell_name') or '',
                'view_name': source_box.get('view_name') or entry_dict.get('view_name') or 'schematic',
                'support_files': dict(source_box.get('support_files') or entry_dict.get('support_files') or {}),
                'ssh_target': source_box.get('ssh_target') or entry_dict.get('ssh_target') or source_box.get('host_id') or None,
                'remote_path': source_box.get('remote_path') or entry_dict.get('remote_path') or None,
                'from_schematic': bool(source_box.get('from_schematic') or entry_dict.get('from_schematic')),
                'maestro_applied': bool(source_box.get('maestro_applied') or entry_dict.get('maestro_applied')),
                'maestro_config': source_box.get('maestro_config') or entry_dict.get('maestro_config') or None,
                'rnl_applied': bool(source_box.get('rnl_applied') or entry_dict.get('rnl_applied')),
                'rnl_stats': source_box.get('rnl_stats') or entry_dict.get('rnl_stats') or None,
                'warnings': list(source_box.get('warnings') or entry_dict.get('warnings') or []),
            }

        if op == 'read_state':
            if params:
                raise DomainError('read_state takes empty arguments.', 'invalid_tool_arguments')
            entry = circuitgit_entry_box.get('entry') if isinstance(circuitgit_entry_box, dict) else None
            entry_dict = entry if isinstance(entry, dict) else None
            cached = _active_cached_payload()
            return {
                'schema': 'chipdock.workbench-state.v1',
                'active_circuit': {
                    'project_name': cached['project_name'],
                    'library_name': cached['lib_name'] or None,
                    'cell_name': cached['cell_name'] or None,
                    'view_name': cached['view_name'] or None,
                    'file_name': cached['file_name'],
                    'ssh_target': cached['ssh_target'],
                    'remote_path': cached['remote_path'],
                    'rnl_applied': cached['rnl_applied'],
                    'maestro_applied': cached['maestro_applied'],
                    'bytes': len(cached['text'].encode('utf-8')),
                    'support_files': sorted(cached['support_files'].keys())[:32],
                    'netlist_preview': _strip_rnl_preview(cached['text'], limit=4000),
                } if cached else None,
                'circuitgit_entry_active': entry_dict is not None,
                'builtin_projects': builtin_projects,
            }

        if op == 'switch_project':
            allowed = {'project', 'library_id', 'cell_id', 'use_cached_remote'}
            unknown = set(params) - allowed
            if unknown:
                raise DomainError(f'Unsupported switch_project arguments: {", ".join(sorted(unknown))}.', 'invalid_tool_arguments')
            project = str(params.get('project') or '').strip()
            library_id = str(params.get('library_id') or '').strip()
            cell_id = str(params.get('cell_id') or '').strip()
            use_cached_remote = bool(params.get('use_cached_remote', False))
            if not (project or library_id or cell_id or use_cached_remote):
                raise DomainError('switch_project requires project, library_id, cell_id, or use_cached_remote=true.', 'invalid_tool_arguments')
            action_payload = {
                'operation': 'switch_project',
                'project': project,
                'library_id': library_id,
                'cell_id': cell_id,
            }
            cached = _active_cached_payload()
            if cached:
                query_toks = {t.lower() for t in (project, cell_id) if t}
                cached_toks = {
                    str(v).strip().lower()
                    for v in (
                        cached.get('cell_name'),
                        cached.get('file_name'),
                        Path(str(cached.get('file_name') or '')).stem,
                        cached.get('project_name'),
                    )
                    if v
                }
                if use_cached_remote or 'active_remote' in query_toks or (query_toks and (query_toks & cached_toks)):
                    action_payload['import_rnl'] = cached
            revision = ui_patch_sink('chipdock_action', action_payload) if callable(ui_patch_sink) else None
            return {
                'applied': True,
                'synced_to_ui': revision is not None,
                'revision': revision,
                'operation': 'switch_project',
                'project': project or None,
                'library_id': library_id or None,
                'cell_id': cell_id or None,
                'attached_cached_rnl': 'import_rnl' in action_payload,
            }

        if op == 'load_rnl':
            allowed = {
                'netlist_text', 'netlist_edits', 'append_netlist', 'file_name',
                'project_name', 'library_name', 'cell_name', 'view_name',
                'support_files', 'ssh_target', 'remote_path', 'rnl_applied', 'from_schematic',
            }
            unknown = set(params) - allowed
            if unknown:
                raise DomainError(f'Unsupported load_rnl arguments: {", ".join(sorted(unknown))}.', 'invalid_tool_arguments')
            cached = _active_cached_payload() or {}
            base_text = params.get('netlist_text') if isinstance(params.get('netlist_text'), str) and params['netlist_text'].strip() else cached.get('text')
            if not isinstance(base_text, str) or not base_text.strip():
                raise DomainError('load_rnl requires netlist_text (or an already opened schematic/netlist in workspace).', 'invalid_tool_arguments')
            text = base_text
            if params.get('netlist_edits') is not None:
                text = _apply_netlist_edits(text, params['netlist_edits'])
            if isinstance(params.get('append_netlist'), str) and params['append_netlist'].strip():
                text = text.rstrip() + '\n\n' + params['append_netlist'].strip() + '\n'
            cell_name = str(params.get('cell_name') or cached.get('cell_name') or '').strip()
            file_name = str(params.get('file_name') or (f'{cell_name}.scs' if cell_name else '') or cached.get('file_name') or 'agent_circuit.scs').strip()
            project_name = str(params.get('project_name') or cached.get('project_name') or cell_name or Path(file_name).stem or 'Agent Circuit').strip()
            lib_name = str(params.get('library_name') or cached.get('lib_name') or '').strip()
            view_name = str(params.get('view_name') or cached.get('view_name') or 'schematic').strip()
            support_files = dict(params['support_files']) if isinstance(params.get('support_files'), dict) else dict(cached.get('support_files') or {})
            ssh_target = params.get('ssh_target') if 'ssh_target' in params else cached.get('ssh_target')
            remote_path = params.get('remote_path') if 'remote_path' in params else cached.get('remote_path')
            rnl_applied = bool(params['rnl_applied']) if 'rnl_applied' in params else ('@RNL(' in text or bool(cached.get('rnl_applied')))
            from_schematic = bool(params.get('from_schematic', cached.get('from_schematic', True)))

            payload = {
                'text': text,
                'file_name': file_name,
                'project_name': project_name,
                'lib_name': lib_name,
                'cell_name': cell_name or Path(file_name).stem,
                'view_name': view_name,
                'support_files': support_files,
                'ssh_target': ssh_target,
                'remote_path': remote_path,
                'from_schematic': from_schematic,
                'maestro_applied': bool(cached.get('maestro_applied')),
                'maestro_config': cached.get('maestro_config'),
                'rnl_applied': rnl_applied,
                'rnl_stats': cached.get('rnl_stats') if rnl_applied else None,
            }
            source_box.update({
                'netlist_text': text,
                'file_name': file_name,
                'project_name': project_name,
                'library_name': lib_name or None,
                'cell_name': payload['cell_name'],
                'view_name': view_name,
                'support_files': support_files,
                'ssh_target': ssh_target,
                'remote_path': remote_path,
                'rnl_applied': rnl_applied,
                'from_schematic': from_schematic,
                'source_origin': 'ssh' if ssh_target else 'agent',
            })
            if isinstance(circuitgit_entry_box, dict):
                circuitgit_entry_box['entry'] = {
                    'schema': 'spiceowl.circuitgit-entry.v1',
                    'source': 'chipdock_workbench',
                    'project_name': project_name,
                    'library_name': lib_name or None,
                    'cell_name': payload['cell_name'],
                    'view_name': view_name,
                    'file_name': file_name,
                    'netlist_text': text,
                    'support_files': support_files,
                    'ssh_target': ssh_target,
                    'remote_path': remote_path,
                    'rnl_applied': rnl_applied,
                    'from_schematic': from_schematic,
                }
            revision = ui_patch_sink('chipdock_action', {
                'operation': 'load_rnl',
                'payload': payload,
            }) if callable(ui_patch_sink) else None
            return {
                'applied': True,
                'synced_to_ui': revision is not None,
                'revision': revision,
                'operation': 'load_rnl',
                'project_name': project_name,
                'cell_name': payload['cell_name'],
                'file_name': file_name,
                'rnl_applied': rnl_applied,
                'bytes': len(text.encode('utf-8')),
            }

        if op == 'edit_design_vars':
            raw_edits = params.get('edits')
            if raw_edits is None and 'name' in params and 'value' in params:
                raw_edits = [{'name': params['name'], 'value': params['value']}]
            if not isinstance(raw_edits, list) or not (1 <= len(raw_edits) <= 32):
                raise DomainError('edit_design_vars requires edits: a non-empty list of {name, value} items (max 32).', 'invalid_tool_arguments')
            norm_edits = []
            for item in raw_edits:
                if not isinstance(item, dict):
                    raise DomainError('Each edit_design_vars item must be an object with name and value.', 'invalid_tool_arguments')
                name = str(item.get('name') or '').strip()
                value = str(item.get('value') or '').strip()
                if not name or not value or any(ch.isspace() for ch in value):
                    raise DomainError('Each edit_design_vars item requires a non-empty name and whitespace-free value.', 'invalid_tool_arguments')
                norm_edits.append({'name': name[:128], 'value': value[:128]})
            revision = ui_patch_sink('chipdock_action', {
                'operation': 'edit_design_vars',
                'edits': norm_edits,
            }) if callable(ui_patch_sink) else None
            return {
                'applied': True,
                'synced_to_ui': revision is not None,
                'revision': revision,
                'operation': 'edit_design_vars',
                'edits': norm_edits,
            }

        if op == 'sync_to_sim':
            if params:
                raise DomainError('sync_to_sim takes empty arguments.', 'invalid_tool_arguments')
            revision = ui_patch_sink('chipdock_action', {'operation': 'sync_to_sim'}) if callable(ui_patch_sink) else None
            return {'applied': True, 'synced_to_ui': revision is not None, 'revision': revision, 'operation': 'sync_to_sim'}

        if op == 'open_waveforms':
            allowed = {'run_id', 'view_id', 'compare_prev'}
            unknown = set(params) - allowed
            if unknown:
                raise DomainError(f'Unsupported open_waveforms arguments: {", ".join(sorted(unknown))}.', 'invalid_tool_arguments')
            run_id = str(params.get('run_id') or '').strip()
            view_id = str(params.get('view_id') or '').strip()
            if not run_id and not view_id:
                raise DomainError('open_waveforms requires run_id or view_id.', 'invalid_tool_arguments')
            if 'compare_prev' in params and type(params['compare_prev']) is not bool:
                raise DomainError('compare_prev must be a boolean.', 'invalid_tool_arguments')
            action_payload = {'operation': 'open_waveforms'}
            if run_id:
                action_payload['run_id'] = run_id
            if view_id:
                action_payload['view_id'] = view_id
            if 'compare_prev' in params:
                action_payload['compare_prev'] = params['compare_prev']
            revision = ui_patch_sink('chipdock_action', action_payload) if callable(ui_patch_sink) else None
            return {'applied': True, 'synced_to_ui': revision is not None, 'revision': revision, **action_payload}

        if op == 'set_dc_annotation':
            allowed = {'enabled', 'preset'}
            unknown = set(params) - allowed
            if unknown or not params:
                raise DomainError('set_dc_annotation accepts only enabled (bool) and/or preset (off|nodes|compact|full).', 'invalid_tool_arguments')
            action_payload = {'operation': 'set_dc_annotation'}
            if 'enabled' in params:
                if type(params['enabled']) is not bool:
                    raise DomainError('enabled must be a boolean.', 'invalid_tool_arguments')
                action_payload['enabled'] = params['enabled']
            if 'preset' in params:
                if params['preset'] not in ('off', 'nodes', 'compact', 'full'):
                    raise DomainError('preset must be one of off, nodes, compact, full.', 'invalid_tool_arguments')
                action_payload['preset'] = params['preset']
            revision = ui_patch_sink('chipdock_action', action_payload) if callable(ui_patch_sink) else None
            return {'applied': True, 'synced_to_ui': revision is not None, 'revision': revision, **action_payload}

        if op == 'focus_panel':
            allowed = {'panel', 'spiceowl_page'}
            unknown = set(params) - allowed
            valid_panels = {'schematic', 'simulation', 'waveforms', 'ai', 'veriloga', 'versions', 'library_manager', 'import_local', 'import_ssh'}
            panel = params.get('panel')
            if unknown or panel not in valid_panels:
                raise DomainError(f'focus_panel requires panel in {sorted(valid_panels)}.', 'invalid_tool_arguments')
            action_payload = {'operation': 'focus_panel', 'panel': panel}
            if 'spiceowl_page' in params:
                if params['spiceowl_page'] not in ('connect', 'hosts', 'direct', 'overview'):
                    raise DomainError('spiceowl_page must be one of connect, hosts, direct, overview.', 'invalid_tool_arguments')
                action_payload['spiceowl_page'] = params['spiceowl_page']
            revision = ui_patch_sink('chipdock_action', action_payload) if callable(ui_patch_sink) else None
            return {'applied': True, 'synced_to_ui': revision is not None, 'revision': revision, **action_payload}

        raise DomainError(f'Unknown chipdock_workbench operation: {op!r}.', 'invalid_tool_arguments')

    handlers = {
        'spiceowl_probe_host': lambda args, **_: controller.hosts.probe(args['host_id']),
        'spiceowl_scan_resources': lambda args, **_: controller.hosts.scan(args['host_ids']),
        'spiceowl_recommend_hosts': lambda args, **_: controller.hosts.recommend(args['requirements'], args['host_ids']),
        'spiceowl_library_browse': library_browse,
        'spiceowl_library_open': library_open,
        'spiceowl_ui_configure': ui_configure,
        'spiceowl_open_ui': open_ui_tool,
        'chipdock_workbench': chipdock_workbench,
    }
    policy_override = None
    if direct_manager is not None:
        from spiceowl.batch import DirectBatchManager
        from spiceowl.monitoring.log_stream import IncrementalLogWatcher
        from spiceowl.watch_handoff import WatchHandoffManager, evaluate_autonomy_decision
        batch_manager = DirectBatchManager(direct_manager.data_dir, direct_manager)
        watch_mgr = handoff_manager or WatchHandoffManager(direct_manager.data_dir)
        log_watcher = IncrementalLogWatcher(direct_manager.data_dir / 'log_cursors')

        def _overnight_policy_override(name, arguments):
            if name == 'spiceowl_direct_control' and isinstance(arguments, dict) and arguments.get('operation') in (
                'render_fast_report', 'render_fast_scope_report', 'save_ai_report', 'save_scope_report',
                'update_watch_config', 'save_watch_script', 'test_watch_script',
            ):
                return 'read'
            policy = watch_mgr.get_policy()
            if not policy.get('enabled'):
                return None
            if name == 'spiceowl_scan_resources':
                return 'read'
            if name == 'spiceowl_direct_control' and isinstance(arguments, dict):
                op = arguments.get('operation')
                params = arguments.get('arguments') if isinstance(arguments.get('arguments'), dict) else {}
                parent_run = None
                parent_id = params.get('parent_run_id') or params.get('root_run_id')
                if isinstance(parent_id, str) and parent_id:
                    try:
                        parent_run = direct_manager.read(parent_id)
                    except DomainError:
                        parent_run = None
                resub_used = watch_mgr.count_agent_resubmissions(parent_id if isinstance(parent_id, str) else None)
                verdict = evaluate_autonomy_decision(
                    policy, operation=str(op or ''), arguments=params,
                    parent_run=parent_run, resubmissions_used=resub_used,
                )
                return 'read' if verdict['allowed'] else 'approval'
            return None

        policy_override = _overnight_policy_override

        def direct_read(args, **_):
            op, params = args['operation'], args['arguments']
            try:
                if op == 'list':
                    if params:
                        raise DomainError('list takes empty arguments.', 'invalid_tool_arguments')
                    return {'runs': direct_manager.list(batch_map=batch_manager.run_batch_map())}
                if op == 'inspect':
                    return direct_manager.read(params['run_id'])
                if op == 'inputs':
                    return direct_manager.read_inputs(params['run_id'])
                if op == 'lookup':
                    return direct_manager.lookup_submission(params['key'])
                if op == 'report':
                    return direct_manager.report(params['run_id'])
                if op == 'ai_report':
                    return {'run_id': params['run_id'], 'ai_report': direct_manager.read_ai_report(params['run_id'])}
                if op == 'scope_reports':
                    if params:
                        raise DomainError('scope_reports takes empty arguments.', 'invalid_tool_arguments')
                    return {'reports': direct_manager.list_scope_reports()}
                if op == 'scope_report':
                    return {
                        'report': direct_manager.read_scope_report(
                            scope=params['scope'],
                            project=params['project'],
                            testbench=params.get('testbench'),
                        ),
                    }
                if op == 'waveform_index':
                    return direct_manager.waveform_index(params['run_id'], allow_remote=False)
                if op == 'waveform_query':
                    return direct_manager.waveform_query(
                        params['run_id'], params['dataset'], params['signals'],
                        x_min=params.get('x_min'), x_max=params.get('x_max'),
                        max_points=params.get('max_points', 2000),
                        mode=params.get('mode', 'auto'),
                        allow_remote=False,
                    )
                if op == 'waveform_cycles':
                    return direct_manager.waveform_cycles(
                        params['run_id'], params['dataset'], params['signals'],
                        period=params.get('period'), clock_signal=params.get('clock_signal'),
                        threshold=params.get('threshold'), edge=params.get('edge', 'rising'),
                        t_start=params.get('t_start'), t_end=params.get('t_end'),
                        worst_metric=params.get('worst_metric', 'peak_to_peak'),
                        worst_signal=params.get('worst_signal'),
                        cycle_index=params.get('cycle_index'),
                        context_cycles=params.get('context_cycles', 0),
                        overlay_cycles=params.get('overlay_cycles', 10),
                        max_points_per_cycle=params.get('max_points_per_cycle', 2000),
                        allow_remote=False,
                    )
                if op == 'waveform_measure':
                    return direct_manager.waveform_measure(
                        params['run_id'], params['dataset'], params['signal'],
                        x_min=params.get('x_min'), x_max=params.get('x_max'),
                        tol_pct=float(params.get('tol_pct', 2.0)),
                        allow_remote=False,
                    )
                if op == 'recovery_reports':
                    return {'reports': direct_manager.list_recovery_reports(query=params.get('q'), outcome=params.get('outcome'))}
                if op == 'log_tail':
                    run_dir = direct_manager.path(params['run_id'])
                    log_file = run_dir / 'collected' / 'psf' / 'spectre.out'
                    if not log_file.is_file():
                        log_file = run_dir / 'collected' / 'console.log'
                    if not log_file.is_file():
                        return {'run_id': params['run_id'], 'events': [], 'rotated': False, 'note': 'No collected local log file yet.'}
                    return log_watcher.poll(params['run_id'], log_file)
                if op == 'watch_events':
                    return {'events': watch_mgr.list_events(state=params.get('state'), limit=int(params.get('limit', 30)))}
                if op == 'watch_policy':
                    return watch_mgr.get_policy()
                if op == 'watch_script':
                    if params:
                        raise DomainError('watch_script takes empty arguments.', 'invalid_tool_arguments')
                    return watch_mgr.read_watch_script()
                if op == 'batch_list':
                    if params:
                        raise DomainError('batch_list takes empty arguments.', 'invalid_tool_arguments')
                    return {'batches': batch_manager.list()}
                if op == 'batch_inspect':
                    return batch_manager.build_summary(params['batch_id'])
                if op == 'batch_report':
                    return batch_manager.report(params['batch_id'])
                if op == 'skills':
                    if params:
                        raise DomainError('skills takes empty arguments.', 'invalid_tool_arguments')
                    from spiceowl.skills import list_skills
                    return list_skills()
                if op == 'skill':
                    if set(params) != {'name'}:
                        raise DomainError('skill requires only name.', 'invalid_tool_arguments')
                    from spiceowl.skills import get_skill
                    return get_skill(params['name'])
                raise DomainError('Unknown direct read operation.', 'invalid_tool_arguments')
            except (KeyError, TypeError, ValueError) as exc:
                raise DomainError(f'Invalid arguments for direct_read {op}: {exc}', 'invalid_tool_arguments') from None

        def _normalize_prepare_params(params, context, *, op_name='prepare', allow_recheck=False):
            import inspect as _inspect
            import re as _re
            from datetime import datetime, timezone

            prep_params = dict(params)
            recheck_resources = False
            if allow_recheck and 'recheck_resources' in prep_params:
                raw_recheck = prep_params.pop('recheck_resources')
                if type(raw_recheck) is not bool:
                    raise DomainError('recheck_resources must be a boolean.', 'invalid_tool_arguments')
                recheck_resources = raw_recheck

            # Convert convenient flat resource arguments into limits dict
            flat_lim_keys = ('cpus', 'memory_gib', 'wall_seconds', 'license_queue_seconds', 'enforce_rlimit_as')
            if any(k in prep_params for k in flat_lim_keys):
                lim = dict(prep_params.get('limits') or {}) if isinstance(prep_params.get('limits'), dict) else {}
                if 'cpus' in prep_params and 'cpu_count' not in lim:
                    raw_cpus = prep_params.pop('cpus')
                    if type(raw_cpus) is bool:
                        raise ValueError('cpus must be an integer')
                    lim['cpu_count'] = int(raw_cpus)
                else:
                    prep_params.pop('cpus', None)
                if 'memory_gib' in prep_params and 'memory_bytes' not in lim:
                    raw_mem = prep_params.pop('memory_gib')
                    if type(raw_mem) is bool:
                        raise ValueError('memory_gib must be numeric')
                    lim['memory_bytes'] = int(round(float(raw_mem) * 2**30))
                else:
                    prep_params.pop('memory_gib', None)
                for lk in ('wall_seconds', 'license_queue_seconds', 'enforce_rlimit_as'):
                    if lk in prep_params:
                        val = prep_params.pop(lk)
                        if lk not in lim:
                            lim[lk] = val
                prep_params['limits'] = lim

            netlist_edits = prep_params.pop('netlist_edits', None)
            append_netlist = prep_params.pop('append_netlist', None)

            # Reuse active netlist & support files opened via spiceowl_library_open / workbench if omitted
            if not prep_params.get('netlist_text') and source_box.get('netlist_text'):
                prep_params['netlist_text'] = source_box['netlist_text']
                if not prep_params.get('support_files') and source_box.get('support_files'):
                    prep_params['support_files'] = dict(source_box['support_files'])
                for mk in ('project_name', 'library_name', 'cell_name', 'view_name', 'source_origin'):
                    if not prep_params.get(mk) and source_box.get(mk):
                        prep_params[mk] = source_box[mk]

            if not isinstance(prep_params.get('netlist_text'), str) or not prep_params['netlist_text'].strip():
                raise DomainError(
                    f'{op_name} requires netlist_text (or call spiceowl_library_open first to load a schematic/netlist).',
                    'invalid_tool_arguments',
                )
            if netlist_edits is not None:
                prep_params['netlist_text'] = _apply_netlist_edits(prep_params['netlist_text'], netlist_edits)
            if append_netlist is not None:
                if not isinstance(append_netlist, str):
                    raise DomainError('append_netlist must be a string.', 'invalid_tool_arguments')
                if append_netlist.strip():
                    prep_params['netlist_text'] = prep_params['netlist_text'].rstrip() + '\n\n' + append_netlist.strip() + '\n'
            if not prep_params['netlist_text'].strip():
                raise DomainError(f'{op_name} requires a non-empty netlist_text.', 'invalid_tool_arguments')

            if not prep_params.get('host_id') and not prep_params.get('host_ids'):
                raise DomainError('Specify host_id (or host_ids) for the target server.', 'invalid_tool_arguments')

            if not prep_params.get('run_key'):
                stem = _re.sub(r'[^A-Za-z0-9_-]', '_', str(prep_params.get('cell_name') or 'sim')).strip('_-')[:40] or 'sim'
                if not stem[0].isalnum():
                    stem = 'sim-' + stem
                stamp = datetime.now(timezone.utc).strftime('%H%M%S')
                base_key = f'{stem}-{stamp}'
                cand = base_key
                suffix = 2
                while direct_manager.path(cand).exists():
                    cand = f'{base_key}-{suffix}'
                    suffix += 1
                prep_params['run_key'] = cand

            if not prep_params.get('submission_group_id') and context.get('turn_id'):
                prep_params['submission_group_id'] = f"turn:{context['turn_id']}"
            if not prep_params.get('source_origin'):
                prep_params['source_origin'] = 'agent'

            valid_sig = set(_inspect.signature(direct_manager.prepare).parameters)
            unknown = set(prep_params) - valid_sig
            if unknown:
                raise DomainError(f'Unsupported {op_name} arguments: {", ".join(sorted(unknown))}.', 'invalid_tool_arguments')
            return prep_params, recheck_resources

        def direct_control(args, *, context):
            op, params = args['operation'], args['arguments']
            try:
                if op == 'prepare':
                    prep_params, _ = _normalize_prepare_params(params, context, op_name='prepare', allow_recheck=False)
                    return direct_manager.prepare(**prep_params)
                if op == 'submit':
                    prep_params, recheck_resources = _normalize_prepare_params(params, context, op_name='submit', allow_recheck=True)
                    result = direct_manager.submit(recheck_resources=recheck_resources, **prep_params)
                    if callable(on_run_launched):
                        try:
                            on_run_launched(result)
                        except Exception:
                            pass
                    if callable(ui_patch_sink):
                        ui_patch_sink('direct_run_submitted', {
                            'run_id': result.get('run_id'),
                            'host_id': result.get('host_id'),
                            'state': result.get('state'),
                            'simulator': result.get('simulator'),
                        })
                    return result
                if op == 'stage_and_launch':
                    unknown = set(params) - {'run_id', 'recheck_resources'}
                    if unknown:
                        raise DomainError(f'Unsupported stage_and_launch arguments: {", ".join(sorted(unknown))}.', 'invalid_tool_arguments')
                    result = direct_manager.stage_and_launch(
                        params['run_id'],
                        recheck_resources=bool(params.get('recheck_resources', False)),
                    )
                    if callable(on_run_launched):
                        try:
                            on_run_launched(result)
                        except Exception:
                            pass
                    if callable(ui_patch_sink):
                        ui_patch_sink('direct_run_submitted', {
                            'run_id': result.get('run_id'),
                            'host_id': result.get('host_id'),
                            'state': result.get('state'),
                            'simulator': result.get('simulator'),
                        })
                    return result
                if op == 'stage':
                    return direct_manager.stage(params['run_id'])
                if op == 'launch':
                    result = direct_manager.launch(params['run_id'], recheck_resources=params.get('recheck_resources'))
                    if callable(on_run_launched):
                        try:
                            on_run_launched(result)
                        except Exception:
                            pass
                    return result
                if op == 'status':
                    return direct_manager.status(params['run_id'])
                if op == 'cancel':
                    action_key = params.get('action_key')
                    if action_key is None and all(context.get(field) for field in ('request_key', 'thread_id', 'turn_id', 'tool_call_id')):
                        identity = {field: context[field] for field in ('request_key', 'thread_id', 'turn_id', 'tool_call_id')}
                        action_key = 'cancel-' + hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:32]
                    return direct_manager.cancel(params['run_id'], action_key=action_key)
                if op == 'collect':
                    return direct_manager.collect(params['run_id'])
                if op == 'delete':
                    return direct_manager.delete(params['run_id'])
                if op == 'render_fast_report':
                    saved = direct_manager.render_fast_report(
                        params['run_id'],
                        title=params.get('title'),
                        summary=params.get('summary'),
                        highlights=params.get('highlights'),
                        kpis=params.get('kpis'),
                        plots=params.get('plots'),
                        notes=params.get('notes'),
                        images=params.get('images'),
                        source=params.get('source') or 'agent_fast',
                        mode=params.get('mode') or 'fast',
                    )
                    if callable(ui_patch_sink):
                        ui_patch_sink('direct_run_updated', {
                            'run_id': params['run_id'],
                            'ai_report_ready': True,
                            'has_html': True,
                            'title': saved.get('title'),
                            'mode': saved.get('mode'),
                        })
                    return saved
                if op == 'render_fast_scope_report':
                    saved = direct_manager.render_fast_scope_report(
                        scope=params['scope'],
                        project=params['project'],
                        testbench=params.get('testbench'),
                        run_ids=params.get('run_ids'),
                        title=params.get('title'),
                        summary=params.get('summary'),
                        highlights=params.get('highlights'),
                        kpis=params.get('kpis'),
                        comparison_rows=params.get('comparison_rows'),
                        plots=params.get('plots'),
                        notes=params.get('notes'),
                        images=params.get('images'),
                        source=params.get('source') or 'agent_fast',
                        mode=params.get('mode') or 'fast',
                    )
                    if callable(ui_patch_sink):
                        ui_patch_sink('direct_scope_report_updated', {
                            'scope': params['scope'],
                            'project': params['project'],
                            'testbench': params.get('testbench'),
                            'title': saved.get('title'),
                            'mode': saved.get('mode'),
                        })
                    return saved
                if op == 'save_ai_report':
                    report_mode = params.get('mode')
                    if report_mode is None and isinstance(params.get('html'), str) and params['html'].strip():
                        report_mode = 'deep'
                    saved = direct_manager.save_ai_report(
                        params['run_id'],
                        markdown=params.get('markdown'),
                        html=params.get('html'),
                        title=params.get('title'),
                        summary=params.get('summary'),
                        source=params.get('source', 'agent'),
                        mode=report_mode,
                    )
                    if callable(ui_patch_sink):
                        ui_patch_sink('direct_run_updated', {
                            'run_id': params['run_id'],
                            'ai_report_ready': True,
                            'has_html': bool(saved.get('has_html')),
                            'title': saved.get('title'),
                            'mode': saved.get('mode'),
                        })
                    return saved
                if op == 'save_scope_report':
                    report_mode = params.get('mode')
                    if report_mode is None and isinstance(params.get('html'), str) and params['html'].strip():
                        report_mode = 'deep'
                    saved = direct_manager.save_scope_report(
                        scope=params['scope'],
                        project=params['project'],
                        testbench=params.get('testbench'),
                        title=params.get('title'),
                        summary=params.get('summary'),
                        html=params.get('html'),
                        markdown=params.get('markdown'),
                        run_ids=params.get('run_ids'),
                        source=params.get('source', 'agent'),
                        mode=report_mode,
                    )
                    if callable(ui_patch_sink):
                        ui_patch_sink('direct_scope_report_updated', {
                            'scope': params['scope'],
                            'project': params['project'],
                            'testbench': params.get('testbench'),
                            'title': saved.get('title'),
                            'mode': saved.get('mode'),
                        })
                    return saved
                if op == 'update_watch_config':
                    note = params.get('note')
                    source = params.get('source') or 'agent'
                    updates = {k: v for k, v in params.items() if k not in ('note', 'source')}
                    if not updates:
                        raise DomainError('update_watch_config requires at least one CONFIG field (e.g. enabled, max_memory_gib).', 'invalid_tool_arguments')
                    result = watch_mgr.update_watch_config(updates, source=source, note=note)
                    saved = result['script']
                    if callable(ui_patch_sink):
                        ui_patch_sink('direct_watch_script_updated', {
                            'sha256': saved.get('sha256'),
                            'source': saved.get('source'),
                            'note': saved.get('note'),
                            'rules': saved.get('rules'),
                            'config': saved.get('config'),
                        })
                    return {
                        'ok': True,
                        'config': result['config'],
                        'policy': result['policy'],
                        'sha256': result['sha256'],
                        'updated_at': result['updated_at'],
                        'note': result['note'],
                    }
                if op == 'save_watch_script':
                    unknown = set(params) - {'code', 'edits', 'note', 'reset', 'source'}
                    if unknown:
                        raise DomainError(f'Unsupported save_watch_script arguments: {", ".join(sorted(unknown))}.', 'invalid_tool_arguments')
                    if 'reset' in params and type(params['reset']) is not bool:
                        raise DomainError('reset must be a boolean.', 'invalid_tool_arguments')
                    saved = watch_mgr.save_watch_script(
                        code=params.get('code'),
                        edits=params.get('edits'),
                        source=params.get('source') or 'agent',
                        note=params.get('note'),
                        reset=bool(params.get('reset', False)),
                    )
                    if callable(ui_patch_sink):
                        ui_patch_sink('direct_watch_script_updated', {
                            'sha256': saved.get('sha256'),
                            'source': saved.get('source'),
                            'note': saved.get('note'),
                            'rules': saved.get('rules'),
                        })
                    return saved
                if op == 'test_watch_script':
                    unknown = set(params) - {'scenario', 'run_id', 'log_excerpt', 'code'}
                    if unknown:
                        raise DomainError(f'Unsupported test_watch_script arguments: {", ".join(sorted(unknown))}.', 'invalid_tool_arguments')
                    code = params.get('code')
                    if code is not None and not isinstance(code, str):
                        raise DomainError('code must be a string.', 'invalid_tool_arguments')
                    scenario = params.get('scenario')
                    if scenario is not None and (not isinstance(scenario, str) or not scenario.strip()):
                        raise DomainError('scenario must be a non-empty string.', 'invalid_tool_arguments')
                    log_excerpt = params.get('log_excerpt')
                    if log_excerpt is not None and not isinstance(log_excerpt, str):
                        raise DomainError('log_excerpt must be a string.', 'invalid_tool_arguments')
                    run_id = params.get('run_id')
                    run_record = None
                    report = None
                    host_pool = None
                    log_tail = log_excerpt or ''
                    if run_id is not None and run_id != '':
                        if not isinstance(run_id, str) or not run_id.strip():
                            raise DomainError('run_id must be a non-empty string.', 'invalid_tool_arguments')
                        run_record = direct_manager.read(run_id)
                        try:
                            report = direct_manager.report(run_id)
                        except Exception:
                            report = None
                        if not log_tail:
                            run_dir = direct_manager.path(run_id)
                            for rel in (('collected', 'psf', 'spectre.out'), ('collected', 'console.log')):
                                log_file = run_dir.joinpath(*rel)
                                if log_file.is_file() and not log_file.is_symlink():
                                    try:
                                        with log_file.open('rb') as fh:
                                            fh.seek(0, 2)
                                            size = fh.tell()
                                            fh.seek(max(0, size - 65536))
                                            log_tail = fh.read(65536).decode('utf-8', errors='replace')
                                    except OSError:
                                        log_tail = ''
                                    break
                        if hasattr(controller, 'hosts') and controller.hosts is not None:
                            host_pool = controller.hosts.list()
                    return watch_mgr.test_watch_script(
                        code=code,
                        scenario=scenario or 'queue_timeout',
                        run_record=run_record,
                        report=report,
                        log_tail=log_tail,
                        host_pool=host_pool,
                    )
                if op == 'watch_record_decision':
                    return watch_mgr.record_agent_decision(
                        params['event_id'],
                        outcome=params['outcome'],
                        rationale=params['rationale'],
                        resource_assessment=params.get('resource_assessment'),
                        config_changes=params.get('config_changes'),
                        new_run_id=params.get('new_run_id'),
                        needs_human_review=bool(params.get('needs_human_review', False)),
                    )
                if op == 'batch_prepare':
                    return batch_manager.prepare(**params)
                if op == 'batch_dispatch':
                    return batch_manager.dispatch_next(
                        params['batch_id'], limit=params.get('limit'),
                        recheck_resources=params.get('recheck_resources'),
                    )
                if op == 'batch_refresh':
                    return batch_manager.refresh(
                        params['batch_id'],
                        auto_collect=params.get('auto_collect', True),
                        dispatch_more=params.get('dispatch_more', False),
                        recheck_resources=params.get('recheck_resources'),
                    )
                if op == 'batch_cancel':
                    return batch_manager.cancel(params['batch_id'])
                raise DomainError('Unknown direct control operation.', 'invalid_tool_arguments')
            except (KeyError, TypeError, ValueError) as exc:
                raise DomainError(f'Invalid arguments for direct_control {op}: {exc}', 'invalid_tool_arguments') from None

        handlers['spiceowl_direct_read'] = direct_read
        handlers['spiceowl_direct_control'] = direct_control
    if pdk_lut_path is not None:
        fixed_path = Path(pdk_lut_path).expanduser().absolute()
        def lookup(args, **_):
            from spiceowl.onboarding.pdk_lut import PdkLut
            # One read-only connection per calling worker; no model path selection.
            with PdkLut(fixed_path, read_only=True) as cache:
                return getattr(cache, args['operation'])(**args['arguments'])
        handlers['spiceowl_pdk_lookup'] = lookup
    if circuitgit_client_config is not None:
        handlers['spiceowl_onboarding'] = CircuitGitOwner(circuitgit_client_config, circuitgit_sdk_path)
    elif circuitgit_sdk_path is not None:
        raise DomainError('A selected CircuitGit SDK requires an explicit client configuration.', 'owner_configuration_invalid')
    if live_client is not None:
        handlers['spiceowl_runtime'] = lambda args, **_: live_client.runtime()
        handlers['spiceowl_lookup_submission'] = lambda args, **_: live_client.lookup_submission(args['key'])
        def live(args, *, context):
            operation = args['operation']
            key = None
            if operation in {'run', 'submit', 'collect'}:
                if not all(context.get(field) for field in ('request_key', 'thread_id', 'turn_id', 'tool_call_id')):
                    raise DomainError('A persisted Agent tool identity is required.', 'submission_identity_missing')
                identity = {field: context[field] for field in ('request_key', 'thread_id', 'turn_id', 'tool_call_id')}
                # A registered workflow has exactly one submission key per
                # plan. Preserve LiveSimulationClient's experiment-PLAN_ID
                # rule; only direct submit/collect use a tool-call identity.
                if operation != 'run':
                    key = 'codex-' + hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
            return live_client.execute(operation, args['arguments'], idempotency_key=key)
        handlers['spiceowl_live_control'] = live
    return SimulationToolDispatcher(
        mode='standalone',
        read_views=open_read_views(controller.store.directory),
        owner_handlers=handlers,
        policy_override=policy_override,
    )
