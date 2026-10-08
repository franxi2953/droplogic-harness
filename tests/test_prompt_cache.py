from __future__ import annotations

from copy import deepcopy
import json
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

import httpx

from backend.config import AiConfig, load_config, select_ai_profile
from backend.ai_provider import apply_response_context_options
from backend.context_stack import build_context_stack
from backend.heap_provider import add_cache_boundaries
from backend.prompt_cache import prompt_cache_mode, test_explicit_cache_support as probe
from backend.settings import effective_document, toml_document


class CachePolicyTests(unittest.TestCase):
    def test_explicit_legacy_responses_adds_breakpoint_to_reusable_prefix(self):
        config = AiConfig(model='gpt-6.1-sol', wire_api='responses', context_engine='legacy',
                          responses_cache_mode='explicit')
        payload = {'input': [
            {'role': 'developer', 'content': 'Stable Harness instructions'},
            {'type': 'function_call_output', 'call_id': 'c1', 'output': 'Physical evidence'},
            {'role': 'user', 'content': 'CURRENT_STATE (authoritative, replaceable):\n{}'},
        ]}
        apply_response_context_options(payload, config)
        self.assertEqual(payload['prompt_cache_options'], {'mode': 'explicit', 'ttl': '30m'})
        self.assertEqual(payload['input'][0]['content'][0]['prompt_cache_breakpoint'], {'mode': 'explicit'})
        self.assertEqual(payload['input'][1]['output'][0]['prompt_cache_breakpoint'], {'mode': 'explicit'})
        self.assertNotIn('prompt_cache_breakpoint', payload['input'][2]['content'])

    def test_implicit_overrides_both_old_explicit_flags_on_wire(self):
        config = AiConfig(model='gpt-5.6-sol', responses_cache_mode='implicit',
                          responses_explicit_cache_enabled=True, heap_responses_explicit_cache=True)
        payload = {'input': [{'role': 'developer', 'content': 'Stable instructions'},
                            {'type': 'function_call_output', 'call_id': 'c1', 'output': 'Physical evidence'},
                            {'role': 'user', 'content': 'CURRENT_STATE\n{"x":1}'}]}
        original = deepcopy(payload)
        add_cache_boundaries(payload, 'responses', build_context_stack(payload), config)
        apply_response_context_options(payload, config)
        self.assertEqual(payload, original)
        self.assertEqual(prompt_cache_mode(config), 'implicit')

    def test_profile_roundtrip_and_switching_do_not_leak_cache_mode(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'config.toml'
            raw = {'researcher': {'enabled': False}, 'ai': {'active_profile': 'sol', 'profiles': [
                {'id': 'sol', 'model': 'gpt-5.6-sol', 'wire_api': 'responses', 'responses_cache_mode': 'implicit'},
                {'id': 'other', 'model': 'gpt-6', 'wire_api': 'responses', 'responses_cache_mode': 'explicit'},
                {'id': 'claude', 'model': 'claude-opus-5', 'wire_api': 'anthropic_messages'}]}}
            path.write_text(toml_document(raw))
            config = load_config(str(path), apply_environment=False)
            self.assertEqual(config.ai.responses_cache_mode, 'implicit')
            select_ai_profile(config.ai, 'other')
            self.assertEqual(config.ai.responses_cache_mode, 'explicit')
            document = effective_document(config)
            self.assertNotIn('responses_cache_mode', document['ai'])
            path.write_text(toml_document(document))
            config = load_config(str(path), apply_environment=False)
            select_ai_profile(config.ai, 'sol')
            self.assertEqual(config.ai.responses_cache_mode, 'implicit')
            select_ai_profile(config.ai, 'claude')
            self.assertTrue(config.ai.anthropic_prompt_cache_enabled)

    def test_default_development_policy_is_explicit_for_all_responses_models(self):
        raw = {'researcher': {'enabled': False}, 'ai': {'active_profile': 'sol', 'profiles': [
            {'id': 'sol', 'model': 'gpt-5.6-sol', 'wire_api': 'responses'},
            {'id': 'other', 'model': 'gpt-6', 'wire_api': 'responses'}]}}
        cfg = load_config(raw_config=raw, apply_environment=False)
        self.assertEqual(cfg.ai.profiles[0].responses_cache_mode, 'explicit')
        self.assertEqual(cfg.ai.profiles[1].responses_cache_mode, 'explicit')


def stream_event(value):
    return 'data: ' + json.dumps(value) + '\n\n'

def completed(read=0, write=0, options=None):
    response = {'usage': {'input_tokens': 7000, 'input_tokens_details': {'cached_tokens': read, 'cache_write_tokens': write}}}
    if options is not None:
        response['prompt_cache_options'] = options
    return stream_event({'type': 'response.completed', 'response': response})

class CacheProbeTests(unittest.IsolatedAsyncioTestCase):
    async def run_probe(self, responses, transport='responses'):
        self.requests = []
        def handle(request):
            self.requests.append(json.loads(request.content))
            return responses[len(self.requests) - 1]
        original_client = httpx.AsyncClient
        with patch('backend.prompt_cache.httpx.AsyncClient', side_effect=lambda **kwargs: original_client(transport=httpx.MockTransport(handle), **kwargs)):
            result = await probe(AiConfig(model='gpt-5.6-sol', base_url='https://unit.invalid/v1',
                                         api_key='private-test-key', wire_api=transport))
        self.assertNotIn('private-test-key', json.dumps(result))
        for request in self.requests:
            self.assertTrue(request['stream'])
            self.assertNotIn('tools', request)
        return result

    def sse(self, text):
        return httpx.Response(200, headers={'content-type': 'text/event-stream'}, text=text)

    async def test_rejection_never_falls_back_to_implicit(self):
        result = await self.run_probe([httpx.Response(400, json={'error': {'message': 'prompt_cache_breakpoint is not supported on this model'}})])
        self.assertEqual(result['status'], 'unsupported')
        self.assertIs(result['supported'], False)
        self.assertEqual(len(self.requests), 1)

    async def test_implicit_hit_does_not_prove_explicit_support(self):
        result = await self.run_probe([self.sse(completed()), self.sse(completed(read=6912))])
        self.assertEqual(result['status'], 'unverified')
        self.assertIsNone(result['supported'])
        self.assertTrue(result['cache_reuse_confirmed'])
        self.assertFalse(result['ok'])
        first, second = self.requests
        self.assertEqual(first['input'][0], second['input'][0])
        self.assertNotEqual(first['input'][1], second['input'][1])

    async def test_native_write_and_read_confirm_support_and_reuse(self):
        result = await self.run_probe([self.sse(completed(write=6912)), self.sse(completed(read=6912))])
        self.assertTrue(result['supported'])
        self.assertTrue(result['cache_reuse_confirmed'])
        self.assertEqual(result['samples'][0]['cache_write_tokens'], 6912)

    async def test_writes_into_changed_suffix_do_not_prove_explicit_support(self):
        result = await self.run_probe([self.sse(completed(write=5319)), self.sse(completed(read=5307, write=12))])
        self.assertEqual(result['status'], 'unverified')
        self.assertIsNone(result['supported'])
        self.assertTrue(result['cache_reuse_confirmed'])

    async def test_applied_options_with_no_hit_confirms_support_only(self):
        result = await self.run_probe([self.sse(completed(options={'mode': 'explicit'}))] * 2)
        self.assertTrue(result['supported'])
        self.assertFalse(result['cache_reuse_confirmed'])

    async def test_claude_creation_and_read_fields(self):
        def event(write, read):
            return stream_event({'type': 'message_start', 'message': {'usage': {
                'input_tokens': 10, 'cache_creation_input_tokens': write, 'cache_read_input_tokens': read}}}) + stream_event({'type': 'message_stop'})
        result = await self.run_probe([self.sse(event(7000, 0)), self.sse(event(0, 7000))], 'anthropic_messages')
        self.assertTrue(result['supported'])
        self.assertTrue(result['cache_reuse_confirmed'])
        self.assertEqual(result['samples'][1]['input_tokens'], 7010)

    async def test_failed_incomplete_nonstream_and_invalid_stream_are_inconclusive(self):
        responses = [httpx.Response(401, json={'error': {'message': 'Invalid credential'}}),
                     httpx.Response(200, json={'id': 'response'}), self.sse('data: invalid\n\n'),
                     self.sse(stream_event({'type': 'response.incomplete', 'response': {'status': 'incomplete'}}))]
        for response in responses:
            with self.subTest(response=response):
                result = await self.run_probe([response])
                self.assertEqual(result['status'], 'inconclusive')
                self.assertIsNone(result['supported'])

    async def test_stream_rejection_is_unsupported(self):
        result = await self.run_probe([self.sse(stream_event({'type': 'error', 'error': {'message': 'Unknown prompt_cache_options'}}))])
        self.assertEqual(result['status'], 'unsupported')
