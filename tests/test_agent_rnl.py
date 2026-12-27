import inspect
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from spiceowl.agent_reference import HELP, mcp_tools, operation_help
from spiceowl.agent_source import render_outcome, sha
from spiceowl.circuit_vcs import CircuitVcsStore
from spiceowl.direct import DirectExecutionManager
from spiceowl.domain.common import DomainError
from spiceowl.service import Controller
from spiceowl.standalone_agent import build_standalone_dispatcher, validate_chipdock_schematic_status


DRAFT = """// Test
simulator lang=spectre
parameters W1=10u
R1 (in out) resistor r=1k
R2 (out 0) resistor r=1k
// @RNL { #R1 @TEXT("上臂", key="role") }
"""
LAYOUT = """// @RNL {
// #R1 @PLACE(0,5); #R2 @PLACE(0,-5);
// &out @WIRE {#R1:2 #R2:1}
// }
"""


class AgentRnlTests(unittest.TestCase):
    def setUp(self):
        td = TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.path = Path(td.name)
        self.controller = Controller(self.path, agent_mode='standalone')
        self.addCleanup(self.controller.close)
        self.active = {}
        self.canvas = {}
        self.patches = []
        self.dispatcher = build_standalone_dispatcher(
            self.controller, active_source_box=self.active, chipdock_status_box=self.canvas,
            ui_patch_sink=lambda kind, action: self.patches.append(action) or len(self.patches))

    def op(self, operation, **arguments):
        return self.dispatcher.dispatch('chipdock_workbench', dict(operation=operation, arguments=arguments))

    def test_library_guidance_reaches_mcp_acp_and_operation_help(self):
        from spiceowl.acp_bridge.bridge import _acp_system_guidance
        from spiceowl.agent_reference import ACP_INIT, MCP_GUIDANCE
        from spiceowl.skills import list_skills

        for guide in (MCP_GUIDANCE, ACP_INIT, *(_acp_system_guidance(mode)
                      for mode in ('safe', 'supervised', 'full_access'))):
            for term in ('workspace_info', 'workspace_ref', 'read_design', 'apply_changes', 'impact'):
                self.assertIn(term, guide)
        requirements = {
            'read_source': ['library_id', 'canonical', 'raw', 'instance_path', 'electrical', 'source_sha256'],
            'read_design': ['working', 'commit', 'run_id', 'design_sha256'],
            'apply_changes': ['workspace_revision', 'design_sha256', 'changes', 'hashes', 'file_edit'],
            'check_library': ['index', 'diagnostics', 'coverage'],
            'restore_design': ['target_commit', 'scope', 'preview_id', 'apply:true'],
            'review': ['base_commit', 'target_commit', 'review_id'],
            'run_tb_ci': ['run_id', 'measurement', 'submit_sim:true', 'run_key'],
        }
        for op, terms in requirements.items():
            description = self.op('help', name=op)['arguments']
            for term in terms:
                self.assertIn(term, description, op)
        for row in list_skills()['skills']:
            self.assertNotIn('PR on every circuit revision', row['summary'])
        loop = self.dispatcher.dispatch('spiceowl_direct_read', dict(
            operation='skill', arguments={'name': 'spiceowl-analog-design-loop'}))['content']
        self.assertIn('check_library', loop)
        self.assertNotIn('submit_pr=true', loop)
        self.assertNotIn('自动提 PR', loop)

    def test_guides_without_execution_and_reuse(self):
        def read(op, **params):
            return self.dispatcher.dispatch('spiceowl_direct_read', dict(operation=op, arguments=params))
        self.assertIn('rnl-syntax', [row['name'] for row in read('skills')['skills']])
        guide = read('skill', name='rnl-syntax')
        self.assertIn('@AS', guide['content'])
        self.assertIn('@WIRE', guide['content'])
        self.assertEqual(guide['sha256'], sha(guide['content']))
        cached = read('skill', name='rnl-syntax', if_sha256=guide['sha256'])
        self.assertTrue(cached['unchanged'])
        self.assertNotIn('content', cached)
        with self.assertRaises(DomainError):
            self.op('help', name='submit')

    def test_available_signatures_and_live_filter(self):
        disp = build_standalone_dispatcher(self.controller, direct_manager=SimpleNamespace(data_dir=self.path))
        definitions = disp.definitions()
        operations = {name for row in definitions if row['name'] in (
            'chipdock_workbench', 'spiceowl_direct_read', 'spiceowl_direct_control')
            for name in row['inputSchema']['properties']['operation']['enum']}
        self.assertEqual(set(HELP), operations)
        optional = build_standalone_dispatcher(self.controller, direct_manager=SimpleNamespace(data_dir=self.path),
                                               pdk_lut_path=self.path/'test.db', live_client=SimpleNamespace())
        def query(tool, name):
            return optional.dispatch('chipdock_workbench', dict(operation='help', arguments=dict(tool=tool, name=name)))
        self.assertIn('required_masters', query('spiceowl_pdk_lookup', 'lookup')['arguments'])
        self.assertIn('job_id', query('spiceowl_live_control', 'inspect')['arguments'])
        with self.assertRaises(DomainError):
            query('spiceowl_live_control', 'submit')
        for name in operations:
            self.assertTrue(operation_help({'name':name}, definitions)['arguments'])
        self.assertIn('sample_rate_hz', self.op('help', name='coherent_fft')['arguments'])
        tools = [{'name':'spiceowl_live_control','inputSchema':{'properties':{
            'operation':{'enum':['run','submit','collect','status']}}}}]
        self.assertEqual(mcp_tools(tools)[0]['inputSchema']['properties']['operation']['enum'], ['status'])

    def test_workspace_policy_separates_previews_from_writes(self):
        def policy(operation, **params):
            return self.dispatcher.policy("chipdock_workbench", dict(operation=operation, arguments=params))

        self.assertEqual(policy("restore_design"), "read")
        self.assertEqual(policy("restore_design", apply=True), "approval")
        self.assertEqual(policy("review", action="get"), "read")
        self.assertEqual(policy("review", action="create"), "approval")
        self.assertEqual(policy("check_library", source_mode="index"), "read")
        self.assertEqual(policy("restore_checkpoint"), "approval")

    def test_removed_operations_are_not_discoverable_or_callable(self):
        spec = next(t for t in self.dispatcher.definitions() if t['name'] == 'chipdock_workbench')
        for op in ['load_rnl', 'edit_design_vars', 'register_model_symbols', 'register_cell', 'preview_unregistered', 'save_design', 'new_project', 'save_tb_ci', 'list_versions', 'rollback_version',
                   'history', 'diff', 'create_branch', 'switch_branch', 'commit', 'commit_preview',
                   'workspace_status', 'submit_pr', 'restore_preview', 'restore', 'rename_cell']:
            self.assertNotIn(op, spec['inputSchema']['properties']['operation']['enum'])
            self.assertNotIn(op, HELP)
            with self.assertRaises(DomainError):
                self.op(op)
            with self.assertRaises(DomainError):
                self.op('help', name=op)

    def test_electrical_read_keeps_notes_and_intent_in_mixed_geometry(self):
        header = '// Comparator\n// @RNL(type="header") { @VERSION("0.4"); @USE-PACKAGE(name="std") }\n'
        notes = '// 开发笔记 @WIRE { keep; }  \nR1 (in out) resistor r=1k // trim\n'
        layout = """// @RNL {
// %s = @DEFINE-SYMBOL(box=[-1,-1,1,1]) {
//   (0,1) @PIN(terminal=1); ? @TEXT("${name}") => @PLACE(1,0)
// };
// #R1 @SET-SYMBOL %s; #R1 @PLACE(1,2) => @ORIENT("MX");
// %j = (1,2); %w = &out @WIRE {#R1:2 %j}; %w @TEXT("out") => @PLACE(1,2);
// #R1 @TEXT("bias; } @WIRE", key="role", dy=3) => @PLACE(1,3);
// {#R1 #R2} @AS $MATCHED
// }
"""
        raw = header + notes + layout + '// next iteration\n'
        self.active.update(netlist_text=raw)
        page = self.op('read_source', view='electrical', limit=15)
        rest = self.op('read_source', view='electrical', offset=page['next_offset'],
                       sha256=page['sha256'], design_sha256=page['design_sha256'])
        text = page['text'] + rest['text']
        self.assertEqual(text, header + notes +
                         '// @RNL { #R1 @TEXT("bias; } @WIRE", key="role"); {#R1 #R2} @AS $MATCHED }\n'
                         '// next iteration\n')
        self.assertEqual(page['sha256'], sha(text))
        self.assertEqual(page['source_sha256'], sha(raw))
        self.assertEqual(self.op('read_source')['text'], raw)
        self.assertEqual(self.op('read_state')['active_circuit']['netlist_preview'], text.strip())
        self.assertTrue(self.op('read_source', view='electrical', find='bias')['text'].startswith('bias'))
        self.active['netlist_text'] = raw.replace('MX', 'MY')
        with self.assertRaises(DomainError):
            self.op('read_source', view='electrical', design_sha256=page['design_sha256'])

    def test_spice_electrical_preserves_line_endings_and_incomplete_drafts(self):
        from spiceowl.rnl_electrical import electrical_text
        before = '* Example\r\n* @RNL(type="header") { @VERSION("0.3") }\r\n* @PLACE is a note\r\n'
        after = 'R1 a b 1k\r\n* @RNL { #R1 @PLACE(1,2)\r\n.end'
        self.assertEqual(electrical_text(before + '* @RNL { #R1 @PLACE(0,0) }\r\n' + after), before + after)
        package = '@RNL { %s = @DEFINE-SYMBOL { @LINE {(0,0) (1,1)} } }\n'
        self.assertEqual(electrical_text(package, package=True), '')
        self.assertEqual(electrical_text(package), package)

    def test_source_roundtrip_dependencies(self):
        self.active.update(netlist_text=DRAFT, support_files={'dev.va':'module dev; endmodule'})
        self.assertIn('@TEXT', self.op('read_state')['active_circuit']['netlist_preview'])
        first = self.op('read_source', limit=12)
        rest = self.op('read_source', offset=first['next_offset'], sha256=first['sha256'])
        self.assertEqual(first['text']+rest['text'], DRAFT)
        self.assertIn('dev.va', self.op('read_source', view='manifest')['text'])
        self.assertEqual(self.op('read_source', file='dev.va')['text'], 'module dev; endmodule')
        with self.assertRaises(DomainError):
            self.op('read_source', file='../dev.va')
        self.active['maestro_config'] = {'corner':'TT'}
        self.assertIn('TT', self.op('read_source', view='maestro')['text'])
        self.active['netlist_text'] = DRAFT.replace('10u','5u')
        self.assertTrue(self.op('read_source', find='W1=')['text'].startswith('W1=5u'))
        with self.assertRaises(DomainError):
            self.op('read_source', sha256=first['sha256'])

    def test_shared_cell_edit_by_instance_is_atomic_and_invalidates_old_receipt(self):
        root = 'include "A.scs"\ninclude "B.scs"\nX1 (a b) A\nX2 (a b) B\n'
        children = {n+'.scs': f'include "C.scs"\nsubckt {n} p n\nXC (p n) C\nends {n}\n' for n in 'AB'}
        children['C.scs'] = 'subckt C p n\nR1 (p n) resistor r=1k\nends C\n'
        self.active.update(netlist_text=root, support_files=children)
        info = self.op('read_source', instance_path='X1.XC')
        self.assertEqual(info['file'], 'C.scs')
        old = self.op('read_state')['active_circuit']
        self.assertNotIn('R1', old['netlist_preview'])
        self.assertEqual(len(old['instances']), 2)
        self.canvas['status'] = {'status':'ready', 'source_sha256':sha(root), 'design_sha256':old['design_sha256']}
        children['C.scs'] = children['C.scs'].replace('1k','2k')
        self.assertNotEqual(self.op('read_source')['design_sha256'], old['design_sha256'])
        self.assertFalse(self.op('check_delivery')['checks']['matching_design'])
        self.assertIn('2k', self.op('read_source', instance_path=['X2','XC'])['text'])
        self.assertEqual(self.op('read_source')['text'], root)
        with self.assertRaises(DomainError):
            self.op('read_source', cell='C', sha256=info['sha256'])

    def test_delivery_needs_saved_geometry_and_matching_receipt(self):
        self.active.update(netlist_text=DRAFT)
        self.assertIn('wiring_in_file', self.op('check_delivery')['issues'])
        self.active.update(netlist_text=DRAFT + LAYOUT)
        out = self.op('read_state')['active_circuit']
        status = validate_chipdock_schematic_status({
            'status':'ready', 'source_sha256':out['source_sha256'], 'error_count':0,
            'stats':{'instances':2, 'placed_instances':2, 'unplaced_instances':0, 'wire_segments':1, 'unrouted':0}})
        self.canvas['status'] = status
        self.assertTrue(self.op('check_delivery')['preflight_passed'])
        for key in ('wire_segments','placed_instances'):
            old = status['stats'][key]
            status['stats'][key] = 0
            self.assertFalse(self.op('check_delivery')['preflight_passed'])
            status['stats'][key] = old
        status['status'] = 'error'
        self.assertFalse(render_outcome(DRAFT + LAYOUT, status)['render_ok'])
        status.update(status='ready', source_sha256=sha(DRAFT))
        self.assertIn('matching_canvas', self.op('check_delivery')['issues'])

    def test_large_frozen_inputs_can_be_reassembled_across_transports(self):
        inputs = {'netlist_text':'// 注释' * 20000}
        manager = SimpleNamespace(data_dir=self.path, read_inputs=lambda run_id: inputs)
        disp = build_standalone_dispatcher(self.controller, direct_manager=manager)
        args = {'run_id':'fixture'}
        chunks = []
        while True:
            chunk = disp.dispatch('spiceowl_direct_read', {'operation':'inputs', 'arguments':args})
            self.assertLess(len(json.dumps(chunk)), 256*1024)
            self.assertEqual(chunk['run_id'], 'fixture')
            chunks.append(chunk['text'])
            if chunk['next_page'] is None:
                break
            args['page'] = chunk['next_page']
        self.assertEqual(json.loads(''.join(chunks)), inputs)

    def test_ci_does_not_borrow_historical_metrics_for_explicit_run(self):
        store = CircuitVcsStore(self.path/'ci')
        store.save_tb_ci('lib','tb', name='CI', tb_netlist=DRAFT,
                         specs=[{'metric':'gain','op':'>=','target':5}])
        store.submit_pr('lib','tb', title='previous', netlist_text=DRAFT, metrics={'gain':7})
        run = store.run_tb_ci('lib','tb', run_id='missing')['ci_run']
        self.assertEqual(run['metrics'], {})
        self.assertFalse(run['passed'])
        def submit(**kwargs):
            inspect.signature(DirectExecutionManager.prepare).bind(None, **kwargs)
            return {'run_id':'new'}
        fake = SimpleNamespace(submit=submit, read=lambda rid: {})
        run = store.run_tb_ci('lib','tb', submit_sim=True, host_id='test', direct_manager=fake)['ci_run']
        self.assertEqual(run['run_id'], 'new')
        self.assertEqual(run['status'], 'running')
        with self.assertRaises(DomainError):
            self.op('run_tb_ci', submit_sim=True)
