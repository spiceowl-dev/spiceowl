"""Error snapshots survive refresh without replaying failed work."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
from spiceowl.codex_bridge import CodexBridge
from spiceowl.service import Controller
from spiceowl.direct import DirectExecutionManager
from spiceowl.standalone_agent import build_standalone_dispatcher
from spiceowl.domain.common import DomainError

class RuntimeFeedbackTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.bridge = CodexBridge(Path(self.temp.name)/'bridge')
        self.addCleanup(self.bridge.close)
        self.bridge.data.update(thread_id='thread-1', turn_id='turn-1', request_key='request-1', state='running')
        self.bridge.data['requests']['request-1'] = {'request_key':'request-1','thread_id':'thread-1','turn_id':'turn-1','state':'running','fingerprint':'seed'}

    def emit(self, method, **params):
        self.bridge._receive({'method':method,'params':{'threadId':'thread-1','turnId':'turn-1',**params}})

    def test_usage_error_survives_terminal_event_and_reload(self):
        error={'codexErrorInfo':'usageLimitExceeded','message':'Usage limit reached; Bearer secret-token'}
        self.emit('error',error=error,willRetry=False)
        self.emit('turn/completed',turn={'id':'turn-1','status':'failed','error':error})
        status=self.bridge.status()
        self.assertEqual(status['state'],'failed')
        self.assertEqual(status['last_error']['code'],'usageLimitExceeded')
        self.assertNotIn('secret-token',status['last_error']['message'])
        self.bridge.close()
        restored=CodexBridge(Path(self.temp.name)/'bridge')
        self.addCleanup(restored.close)
        self.assertEqual(restored.status()['last_error'],status['last_error'])

    def test_completed_after_retry_clears_transient_error(self):
        self.emit('error',error={'message':'Temporary failure'},willRetry=True)
        self.assertTrue(self.bridge.status()['last_error']['will_retry'])
        self.emit('turn/completed',turn={'id':'turn-1','status':'completed'})
        self.assertIsNone(self.bridge.status()['last_error'])

    def test_foreign_turn_error_is_ignored(self):
        self.emit('error',turnId='other-turn',error={'message':'unrelated'})
        self.assertIsNone(self.bridge.status()['last_error'])

    def test_ultra_effort_is_forwarded(self):
        self.bridge.data.update(state='ready',request_key=None,turn_id=None)
        rpc=Mock(closed=False)
        rpc.call.return_value={'turn':{'id':'turn-2'}}
        self.bridge.rpc=rpc
        self.bridge.send_message('thread-1','hello','request-2',reasoning_effort='ultra')
        self.assertEqual(rpc.call.call_args.args[1]['effort'],'ultra')

    def test_waveform_arguments_fail_before_reading_data(self):
        with Controller(Path(self.temp.name)/'controller',agent_mode='standalone') as controller:
            manager=DirectExecutionManager(Path(self.temp.name)/'controller',hosts=controller.hosts)
            dispatcher=build_standalone_dispatcher(controller,direct_manager=manager)
            for operation,arguments,expected in (
                ('waveform_measure',{'run_id':'sample','dataset':'tran'},'signal'),
                ('waveform_query',{'run_id':'sample','dataset':'tran'},'signals'),
                ('waveform_query',{'run_id':'sample','dataset':'tran','signals':['VOUT'],'allow_remote':True},'allow_remote'),
            ):
                with self.subTest(operation=operation,arguments=arguments), self.assertRaisesRegex(DomainError,expected):
                    dispatcher.dispatch('spiceowl_direct_read',{'operation':operation,'arguments':arguments})

if __name__=='__main__': unittest.main()
