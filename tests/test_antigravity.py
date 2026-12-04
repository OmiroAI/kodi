import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from kodi.policy import validate_review
from kodi.runner import run_worker

VERDICT={'approved':True,'criteria_met':True,'simple':True,'blocking_findings':[], 'summary':'Reviewed'}


class AntigravityTests(unittest.TestCase):
    def invoke(self, envelope, returncode=0, prompt='Review this diff', model='gemini-4-argon-high', raw=None, session=None, history=False):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); checkout=root/'checkout'; checkout.mkdir(); (checkout/'.git').mkdir()
            config={'state_dir':directory,'proxy_dir':directory,'worker_image':'worker',
                    'antigravity_model':model}
            config['review_session']=session
            if history:
                path=root/'auth/antigravity/.gemini/antigravity-cli/conversations'
                path.mkdir(parents=True)
                (path/(session+'.db')).touch()
            result=subprocess.CompletedProcess([],returncode,
                stdout=raw if raw is not None else json.dumps({'event':'result','result':envelope})+'\n',stderr='')
            self.records=[]
            with patch('kodi.runner.subprocess.run',return_value=result) as execute:
                try:
                    return run_worker(config,checkout,root,prompt,'review','antigravity',
                                      lambda u,s:self.records.append(u))
                finally:
                    self.calls=execute.call_args_list

    def test_schema_verdict_usage_and_large_prompt_over_stdin(self):
        prompt='x'*200000
        value,usage,_=self.invoke({'status':'SUCCESS','structured_output':VERDICT,
                                 'usage':{'input_tokens':101,'output_tokens':20}},prompt=prompt)
        self.assertEqual(validate_review(value,'openai','google')['approved'],True)
        self.assertEqual(self.records,[usage])
        args=self.calls[0].args[0]
        self.assertNotIn(prompt,args)
        self.assertEqual(json.loads(self.calls[0].kwargs['input'])['message']['content'],prompt)
        self.assertEqual(args[args.index('--model')+1],'gemini-4-argon-high')
        self.assertNotIn('--effort',args)
        self.assertIn('--json-schema',args)
        self.assertIn('--dangerously-skip-permissions',args)
        self.assertIn('--read-only',args)
        self.assertNotIn('/var/run/docker.sock',' '.join(args))
        self.assertTrue(any('dst=/workspace,readonly' in arg for arg in args))
        self.assertEqual(args[args.index('--network')+1],'none')

    def test_conversation_identity_and_missing_history(self):
        key='12345678-abcd-0000-1000-123456789abc'
        verdict=dict(status='SUCCESS',structured_output=VERDICT,conversation_id=key)
        raw='\n'.join(json.dumps(x) for x in [dict(event='init',conversation_id=key),dict(event='result',result=verdict)])
        for session,exists in [(key,True),(key,False),('invalid',False),(123,False)]:
            _,usage,_=self.invoke(verdict,raw=raw,session=session,history=exists)
            self.assertEqual('--conversation' in self.calls[0].args[0],exists)
            self.assertEqual(usage['review_session'],key)
            self.assertNotIn('review_session',self.records[0])
        _,usage,_=self.invoke(verdict,raw=raw.replace(key,'invalid',1))
        self.assertNotIn('review_session',usage)

    def test_terminal_error_releases_only_after_verified_worker_exit(self):
        from kodi.failures import ReviewWorkerExited
        envelope={'status':'ERROR','error':'The stream was interrupted','structured_output':VERDICT}
        for stopped in (True,False):
            with self.subTest(stopped=stopped), patch('kodi.runner.review_workers_stopped',return_value=stopped):
                with self.assertRaises(RuntimeError) as caught: self.invoke(envelope)
                self.assertEqual(isinstance(caught.exception,ReviewWorkerExited),stopped)

    def test_worker_inventory_checks_both_hosts_and_fails_closed(self):
        from kodi.runner import review_workers_stopped
        stopped=subprocess.CompletedProcess([],0,'','')
        active=subprocess.CompletedProcess([],0,'container-id','')
        offline=subprocess.CompletedProcess([],255,'','unreachable')
        for observations,expected in [([stopped,stopped],True),([stopped,active],False),
                                      ([active],False),([stopped,offline],False)]:
            with patch('kodi.runner.subprocess.run',side_effect=observations) as run:
                self.assertEqual(review_workers_stopped('kodi-review-7','qa.example'),expected)
                self.assertEqual(run.call_count,len(observations))

    def test_non_success_status_cannot_pass_even_with_approval(self):
        for status in ['ERROR','CANCELED','WAITING','RUNNING',None]:
            with self.subTest(status=status),self.assertRaises(RuntimeError):
                self.invoke({'status':status,'structured_output':VERDICT,'usage':{'input_tokens':9}})
            self.assertEqual(self.records,[{'input_tokens':9}])

    def test_retired_model_requires_a_preflight_error_for_the_requested_model(self):
        from kodi.failures import ReviewModelUnavailable
        envelope = dict(status='ERROR', num_turns=0,
                        error='invalid model selection (--model "gemini-4-argon-high" --effort "")')
        with self.assertRaises(ReviewModelUnavailable):
            self.invoke(envelope, returncode=1)
        for change in (dict(num_turns=1), dict(denied_actions=['read']), dict(error='unavailable')):
            with self.assertRaises(RuntimeError) as caught:
                self.invoke(dict(envelope, **change), returncode=1)
            self.assertNotIsInstance(caught.exception, ReviewModelUnavailable)

    def test_denied_tools_cannot_pass_success_payload(self):
        with self.assertRaises(RuntimeError):
            self.invoke({'status':'SUCCESS','structured_output':VERDICT,
                         'denied_actions':[{'action':'command'}],'usage':{'input_tokens':7}})
        self.assertEqual(self.records,[{'input_tokens':7}])

    def test_nonzero_exit_cannot_pass_success_payload(self):
        with self.assertRaises(RuntimeError):
            self.invoke({'status':'SUCCESS','structured_output':VERDICT},returncode=1)

    def test_free_text_approval_cannot_replace_schema_result(self):
        with self.assertRaises(RuntimeError):
            self.invoke({'status':'SUCCESS','response':json.dumps(VERDICT)})

    def test_malformed_or_missing_result_records_unknown_usage(self):
        for raw in ['not json','[]','{"event":"init"}\n','{"event":"result","result":null}\n']:
            with self.subTest(raw=raw),self.assertRaises(RuntimeError): self.invoke({},raw=raw)
            self.assertEqual(self.records,[{'usage_unknown':True}])

    def test_different_family_is_enforced_at_model_selection(self):
        for model in ['claude-opus','gpt-oss-120b',None]:
            with self.subTest(model=model),self.assertRaises(ValueError): self.invoke({},model=model)
            self.assertEqual(self.calls,[])

    def test_events_before_result_are_supported(self):
        raw=json.dumps({'event':'init'})+'\n'+json.dumps({'event':'step_update'})+'\n'+json.dumps(
            {'event':'result','result':{'status':'SUCCESS','structured_output':VERDICT}})+'\n'
        self.assertEqual(self.invoke({},raw=raw)[0],VERDICT)
