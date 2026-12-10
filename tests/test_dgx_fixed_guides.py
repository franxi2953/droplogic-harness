from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from backend.ai_provider import AiProvider
from backend.config import AiConfig
from backend.context_heap import HeapSession
from backend.context_transfer import load_heap_session
from backend.dgx_context import fixed_guide_instructions, load_fixed_guides, project_guide_history
from backend.heap_provider import HeapContextRejected

GUIDES=[{'path':f'agent-guide/{n:02}-guide.md','text':f'Complete operating body {n}.'} for n in range(1,15)]

class FixedGuideTests(unittest.IsolatedAsyncioTestCase):
    def test_loading_full_bundle_and_missing_files_fail_before_inference(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);(root/'agent-guide').mkdir()
            for guide in GUIDES:(root/guide['path']).write_text(guide['text'])
            catalog=[{'path':g['path']} for g in reversed(GUIDES)]
            loaded=load_fixed_guides(catalog,[('test',root)])
            self.assertEqual([g['path'] for g in loaded],[g['path'] for g in GUIDES])
            self.assertEqual([g['text'] for g in loaded],[g['text'] for g in GUIDES])
            (root/GUIDES[-1]['path']).unlink()
            with self.assertRaisesRegex(RuntimeError,'Missing fixed'):load_fixed_guides(catalog,[('test',root)])

    def test_policy_projection_preserves_goal_and_hardware_rules(self):
        text=(Path(__file__).parents[1]/'context/harness-instructions.md').read_text(encoding='utf-8')
        mode=(Path(__file__).parents[1]/'context/boxmini/harness-mode.md').read_text(encoding='utf-8')
        result=fixed_guide_instructions(text+'\n'+mode)
        self.assertNotIn('NEXT_GUIDES',result)
        self.assertIn('dashboard_complete_goal',result)
        self.assertIn('CURRENT_STATE',result)
        self.assertIn('dashboard_wait_for_event',result)
        self.assertNotIn('Use search_tools',result)
        self.assertIn('complete function catalog',result)

    def test_deduplication_preserves_native_result_ids(self):
        for role in ('tool','responses'):
            result={'role':'tool','tool_call_id':'c1','content':json.dumps({'path':GUIDES[0]['path'],'content':GUIDES[0]['text']})} if role=='tool' else {
                'type':'function_call_output','call_id':'c1','output':json.dumps({'path':GUIDES[0]['path'],'content':GUIDES[0]['text']})}
            items=[{'role':'user','content':'HARNESS_GUIDE: '+GUIDES[0]['path']+'\n'+GUIDES[0]['text']},result]
            before=deepcopy(items)
            projected,hints=project_guide_history(items,{'0':{'category':'harness_guide'},'1':{'category':'harness_guide'}},[{**g,'version':'v1'} for g in GUIDES])
            self.assertEqual(items,before);self.assertEqual(len(projected),1)
            self.assertEqual(projected[0].get('call_id',projected[0].get('tool_call_id')),'c1')
            self.assertNotIn(GUIDES[0]['text'],json.dumps(projected))
            self.assertIn('system_prefix',json.dumps(projected));self.assertEqual(list(hints),['0'])

    async def test_all_guides_once_in_prefix_persist_across_rounds_restart_and_compaction(self):
        for transport in ('chat_completions','responses'):
            with self.subTest(transport=transport),tempfile.TemporaryDirectory() as folder:
                path=Path(folder)/'session.json';shared=Path(folder)/'run-memory.json'
                provider=AiProvider(AiConfig(context_engine='heap',provider_name='dgx',wire_api=transport,
                    model='dgx-super-low',api_key='test',base_url='http://invalid/v1',responses_explicit_cache_enabled=False))
                captures=[]
                async def stream(_provider,payload,on_retry=None):
                    captures.append(deepcopy(payload))
                    return {'choices':[{'message':{'role':'assistant','content':'Complete.'},'finish_reason':'stop'}],'usage':{}}
                async def response(payload,**kwargs):
                    captures.append(deepcopy(payload))
                    return {'output':[{'type':'message','role':'assistant','content':[{'type':'output_text','text':'Complete.'}]}],'usage':{}}
                provider._post_response=response
                loader=AsyncMock(return_value=deepcopy(GUIDES))
                kwargs=dict(response_session_path=path,response_session_key='run:profile',heap_run_memory_path=shared,heap_run_id='run',
                    current_state_provider=lambda:{'PENDING_OBJECTIVE':{'status':'request'}},heap_fixed_guides_provider=loader,
                    heap_resources_provider=lambda:{'guides':[],'memory':'fresh memory'})
                with patch('backend.heap_provider.dgx_context_config',AsyncMock(side_effect=lambda c:c)),patch('backend.heap_provider.post_chat_stream',stream):
                    await provider.ask_with_tools('Read-only first question.',[],[],AsyncMock(),**kwargs)
                    saved=json.loads(shared.read_text(encoding='utf-8'))['session']
                    identity=saved['identity']
                    session=load_heap_session(identity,path.with_suffix('.heap.json'),shared,'run')
                    session.add('user_message',[{'role':'user','content':'Old evidence.'}],group='old')
                    session.add('user_message',[{'role':'user','content':'Recent evidence.'}],group='new')
                    session.commit_compaction(session.compaction_candidate(recent_rounds=1,guide_budget=0),'Confirmed old evidence.')
                    await provider.ask_with_tools('Read-only second question.',[],[],AsyncMock(),**kwargs)
                self.assertEqual(loader.await_count,1)
                self.assertEqual(saved['fixed_guides'],json.loads(shared.read_text(encoding='utf-8'))['session']['fixed_guides'])
                for payload in captures:
                    self.assertEqual(payload['x_dgx_guides_mode'],'all')
                    items=payload.get('messages',payload.get('input'))
                    for i,guide in enumerate(GUIDES,1):
                        text=items[i]['content'];text=text if isinstance(text,str) else text[0]['text']
                        self.assertEqual(text,'HARNESS_GUIDE: '+guide['path']+'\n'+guide['text'])
                        self.assertEqual(json.dumps(payload).count(guide['text']),1)
                    self.assertNotIn('NEXT_GUIDES',json.dumps(payload))
                    self.assertIn('CURRENT_STATE',json.dumps(items[-1]))
                self.assertEqual(captures[0].get('messages',captures[0].get('input'))[:15],captures[1].get('messages',captures[1].get('input'))[:15])

    async def test_dgx_compaction_uses_reasoner_output_as_checkpoint(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'session.json'; shared=Path(folder)/'run-memory.json'
            provider=AiProvider(AiConfig(context_engine='heap',provider_name='dgx',wire_api='chat_completions',
                model='dgx-super-low',api_key='test',base_url='http://invalid/v1',heap_compact_tokens=100000))
            requests=[]
            async def stream(_provider,payload,on_retry=None):
                requests.append(deepcopy(payload))
                if payload.get('x_dgx_execution_mode')=='reasoner_only':
                    return {'choices':[{'message':{'role':'assistant','content':'Frame 9 was executed; verification failed.'},
                                        'finish_reason':'stop'}],'usage':{}}
                return {'choices':[{'message':{'role':'assistant','content':'Complete.'},
                                    'finish_reason':'stop'}],'usage':{}}
            kwargs=dict(response_session_path=path,response_session_key='run:profile',heap_run_memory_path=shared,
                heap_run_id='run',current_state_provider=lambda:{'PENDING_OBJECTIVE':{'status':'request'}},
                heap_fixed_guides_provider=lambda:deepcopy(GUIDES),heap_resources_provider=lambda:{'guides':[]})
            with patch('backend.heap_provider.dgx_context_config',AsyncMock(side_effect=lambda c:c)), \
                 patch('backend.heap_provider.post_chat_stream',stream):
                await provider.ask_with_tools('First question.',[],[],AsyncMock(),**kwargs)
                saved=json.loads(shared.read_text(encoding='utf-8'))['session']
                session=load_heap_session(saved['identity'],path.with_suffix('.heap.json'),shared,'run')
                for i in range(40):
                    session.add('assistant_message',[{'role':'assistant','content':f'Historical observation {i}. '+('evidence '*100)}],group=f'old-{i}')
                session.save()
                provider.config.heap_compact_tokens=9000
                await provider.ask_with_tools('Second question.',[],[],AsyncMock(),**kwargs)
            compact_request=next(item for item in requests if item.get('x_dgx_execution_mode')=='reasoner_only')
            self.assertEqual(compact_request['tool_choice'],'none')
            self.assertEqual(compact_request['x_dgx_reasoning_visibility'],'hidden')
            self.assertNotIn('tools',compact_request)
            saved=json.loads(shared.read_text(encoding='utf-8'))['session']
            self.assertEqual(saved['checkpoint'],'Frame 9 was executed; verification failed.')

    async def test_dgx_context_rejection_compacts_once_before_retrying(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'session.json';shared=Path(folder)/'run-memory.json'
            provider=AiProvider(AiConfig(context_engine='heap',provider_name='dgx',wire_api='chat_completions',
                model='dgx-super-low',api_key='test',base_url='http://invalid/v1',heap_compact_tokens=100000))
            requests=[]
            async def stream(_provider,payload,on_retry=None):
                requests.append(deepcopy(payload))
                if payload.get('x_dgx_execution_mode')=='reasoner_only':
                    content='Earlier frame execution was verified.'
                elif len([item for item in requests if item.get('x_dgx_execution_mode')!='reasoner_only'])==2:
                    raise HeapContextRejected('DGX rejected the context before inference.')
                else:
                    content='Ready.'
                return {'choices':[{'message':{'role':'assistant','content':content},'finish_reason':'stop'}],'usage':{}}
            kwargs=dict(response_session_path=path,response_session_key='run:profile',heap_run_memory_path=shared,
                heap_run_id='run',current_state_provider=lambda:{'PENDING_OBJECTIVE':{'status':'request'}},
                heap_fixed_guides_provider=lambda:deepcopy(GUIDES),heap_resources_provider=lambda:{'guides':[]})
            with patch('backend.heap_provider.dgx_context_config',AsyncMock(side_effect=lambda c:c)), \
                 patch('backend.heap_provider.post_chat_stream',stream):
                await provider.ask_with_tools('First question.',[],[],AsyncMock(),**kwargs)
                saved=json.loads(shared.read_text(encoding='utf-8'))['session']
                session=load_heap_session(saved['identity'],path.with_suffix('.heap.json'),shared,'run')
                for index in range(12):
                    session.add('assistant_message',[{'role':'assistant','content':'Historical result '+str(index)+' '+('evidence '*60)}],group=f'old-{index}')
                session.save()
                await provider.ask_with_tools('Second question.',[],[],AsyncMock(),**kwargs)
            self.assertEqual([item.get('x_dgx_execution_mode') for item in requests],
                             [None,None,'reasoner_only',None])
            saved=json.loads(shared.read_text(encoding='utf-8'))['session']
            self.assertEqual(saved['epoch'],1)
            self.assertEqual(saved['checkpoint'],'Earlier frame execution was verified.')
