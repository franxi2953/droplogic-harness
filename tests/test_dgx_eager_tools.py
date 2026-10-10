from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from backend.ai_provider import AiProvider
from backend.config import AiConfig
from backend.heap_provider import request_tool_catalog, dgx_full_tools

TOOL={'name':'verify_droplets','description':'Verify the simulated diagnostic.','inputSchema':{
    'type':'object','properties':{'frame_idx':{'type':'integer'}},'required':['frame_idx'],'additionalProperties':False}}
READ={'name':'read_context_file','inputSchema':{'type':'object','properties':{'path':{'type':'string'}},'required':['path']}}
GUIDE='agent-guide/safety.md'

class DGXEagerTests(unittest.IsolatedAsyncioTestCase):
    def test_other_providers_keep_original_catalog_object_and_behavior(self):
        class Session: initial_tools=[{'name':'search_tools'},{'name':'call_tool'}]
        for provider in ('openai','claude','local','',None):
            class Config: provider_name=provider
            self.assertFalse(dgx_full_tools(Config()))
            self.assertIs(request_tool_catalog(Session(),{'verify_droplets':TOOL},False),Session.initial_tools)
        class Config:provider_name='DGX'
        self.assertTrue(dgx_full_tools(Config()))
        self.assertEqual(request_tool_catalog(Session(),{'verify_droplets':TOOL},True),[TOOL])

    async def test_full_catalog_direct_calls_no_discovery_chat_and_responses(self):
        for transport in ('chat_completions','responses'):
            for loaded_guide in (False,True):
                with self.subTest(transport=transport,loaded_guide=loaded_guide):
                    provider=AiProvider(AiConfig(context_engine='heap',provider_name='dgx',model='dgx-auto',wire_api=transport,
                        api_key='test',base_url='http://example.invalid/v1',responses_explicit_cache_enabled=False))
                    requests,executed=[],[]
                    async def post(payload,**options):
                        requests.append(deepcopy(payload))
                        if len(requests)==1:
                            if transport=='responses':return {'output':[{'type':'function_call','name':'verify_droplets','call_id':'c1','arguments':'{"frame_idx":2}'}],'usage':{}}
                            return {'choices':[{'message':{'role':'assistant','content':'NEXT_GUIDES: ["'+GUIDE+'"]','tool_calls':[{'id':'c1','type':'function','function':{'name':'verify_droplets','arguments':'{"frame_idx":2}'}}]},'finish_reason':'tool_calls'}],'usage':{}}
                        if transport=='responses':return {'output':[{'type':'message','role':'assistant','content':[{'type':'output_text','text':'Done.'}]}],'usage':{}}
                        return {'choices':[{'message':{'role':'assistant','content':'Done.'},'finish_reason':'stop'}],'usage':{}}
                    async def stream(_provider,payload,on_retry=None):return await post(payload)
                    async def call(name,args):executed.append((name,args));return {'ok':True,'verified':True}
                    provider._post_response=post
                    with tempfile.TemporaryDirectory() as directory, patch('backend.heap_provider.post_chat_stream',stream):
                        path=Path(directory)/'session.json'
                        result=await provider.ask_with_tools('Verify the simulated diagnostic.',[],[TOOL,READ],call,
                            response_session_path=path,current_state_provider=lambda:{'PENDING_OBJECTIVE':{'status':'request'}},
                            heap_required_guides_provider=lambda name,args:[GUIDE] if name=='verify_droplets' else [],
                            heap_resources_provider=lambda:{'revision':1,'guides':[{'path':GUIDE,'text':'Diagnostic guide.'}] if loaded_guide else []})
                        saved=json.loads(path.with_suffix('.heap.json').read_text())
                    for payload in requests:
                        names=[(t.get('function') or t)['name'] for t in payload['tools']]
                        self.assertCountEqual(names,['verify_droplets','read_context_file'])
                        self.assertNotIn('defer_loading',json.dumps(payload['tools']))
                        self.assertNotIn('deferred',json.dumps(payload['tools']))
                        self.assertIn('independent Tool Caller',json.dumps(payload))
                    self.assertEqual(executed,[('verify_droplets',{'frame_idx':2})] if loaded_guide else [])
                    if not loaded_guide:self.assertEqual(result['tool_calls'][0]['result']['reason'],'harness_guides_required')
                    self.assertEqual(saved['pending'],[])
                    self.assertNotIn('DGX tool routing for this provider',saved['system'])

if __name__=='__main__':unittest.main()
