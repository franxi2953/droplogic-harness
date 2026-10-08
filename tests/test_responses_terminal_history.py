from __future__ import annotations
from collections import Counter
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest

sys.modules.setdefault('httpx', types.SimpleNamespace(Response=object))
from backend.ai_provider import (AiProvider, deduplicate_response_items,
    response_context_items, load_response_context_session)
from backend.config import AiConfig


class TerminalHistoryTests(unittest.IsolatedAsyncioTestCase):
    def test_legacy_duplicate_blocks_preserve_pairs_and_unidentified_messages(self):
        output = [
            {'type': 'reasoning', 'id': 'rs1', 'encrypted_content': 'opaque'},
            {'type': 'message', 'id': 'msg1', 'content': []},
            {'type': 'function_call', 'id': 'fc1', 'call_id': 'c1', 'name': 'ask', 'arguments': '{}'},
        ]
        result = {'type': 'function_call_output', 'call_id': 'c1', 'output': '{"ok":true}'}
        repeated_text = {'role': 'user', 'content': 'Continue'}
        items = [repeated_text, *output, result, *deepcopy(output), repeated_text]
        repaired = response_context_items(items, {'output': output})
        self.assertEqual(repaired, [repeated_text, *output, result, repeated_text])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'session.json'
            path.write_text(json.dumps({'schema_version': 1, 'profile_id': 'test',
                'model': 'test', 'revision': 2, 'items': items}))
            session = load_response_context_session(path, 'test', 'test')
            self.assertEqual(session.items, repaired)
            self.assertEqual(session.revision, 2)

    def test_conflicting_records_are_not_silently_discarded(self):
        with self.assertRaisesRegex(ValueError, 'Conflicting'):
            deduplicate_response_items([
                {'type': 'function_call_output', 'call_id': 'c', 'output': 'success'},
                {'type': 'function_call_output', 'call_id': 'c', 'output': 'failure'},
            ])

    async def test_opaque_rk_rejection_recovers_inference_without_repeating_actions(self):
        provider = AiProvider(AiConfig(context_engine='legacy', base_url='https://example.invalid', api_key='test', model='test'))
        requests = []
        notices = []
        items = [
            {'role': 'user', 'content': 'CURRENT_USER_REQUEST:\nPreserve the protocol'},
            {'type': 'reasoning', 'id': 'rs1', 'encrypted_content': 'opaque'},
            {'type': 'function_call', 'call_id': 'c1', 'name': 'verify_droplets', 'arguments': '{}'},
            {'type': 'function_call_output', 'call_id': 'c1', 'output': '{"ok":true,"verified":[22]}'},
            {'role': 'user', 'content': 'CURRENT_STATE (authoritative, replaceable):\n{"frame":834}'},
        ]
        async def post(payload, **kwargs):
            requests.append(deepcopy(payload))
            if len(requests) == 1:
                raise RuntimeError('HTTP 400 upstream request failed: reason_code=upstream_response_rejected status=400 body_sha256=opaque bad_response_status_code')
            return {'output': []}
        async def notice(details):
            notices.append(details)
        provider._post_response = post
        await provider._post_response_with_tool_history_recovery(
            {'model': 'test', 'input': items}, on_retry=None, on_retry_compact=None,
            on_context_compacted=notice, on_context_capture=None, round_index=0)
        self.assertEqual(len(requests), 2)
        self.assertFalse(any(x.get('type') in ('reasoning', 'function_call', 'function_call_output') for x in requests[1]['input']))
        self.assertIn('verified', json.dumps(requests[1]))
        self.assertIn('Preserve the protocol', json.dumps(requests[1]))
        self.assertEqual(requests[1]['input'][-1], requests[0]['input'][-1])
        self.assertEqual(notices[0]['rejection'], 'upstream_history_rejected')

    async def test_other_400_and_unanswered_calls_do_not_trigger_recovery(self):
        for error, paired in (
            ('HTTP 400 invalid tool schema', True),
            ('HTTP 400 upstream request failed: reason_code=upstream_response_rejected status=400 bad_response_status_code', False),
        ):
            provider = AiProvider(AiConfig(api_key='test'))
            requests = []
            async def post(payload, **kwargs):
                requests.append(deepcopy(payload))
                raise RuntimeError(error)
            provider._post_response = post
            items = [{'type': 'function_call', 'call_id': 'c1', 'name': 'move', 'arguments': '{}'}]
            if paired:
                items.append({'type': 'function_call_output', 'call_id': 'c1', 'output': '{"ok":true}'})
            with self.assertRaises(RuntimeError):
                await provider._post_response_with_tool_history_recovery(
                    {'input': items}, on_retry=None, on_retry_compact=None,
                    on_context_compacted=None, on_context_capture=None, round_index=0)
            self.assertEqual(len(requests), 1)

    async def test_terminal_turns_round_trip_without_duplicates_or_tool_replay(self):
        for terminal in ('dashboard_request_user_input', 'dashboard_complete_goal'):
            with self.subTest(terminal=terminal), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / 'session.json'
                executed = []
                requests = []
                state = {'PENDING_OBJECTIVE': {'status': 'active', 'objective': 'Test protocol'}}
                for turn in range(3):
                    provider = AiProvider(AiConfig(context_engine='legacy', base_url='https://example.invalid',
                        api_key='test', model='test', wire_api='responses'))
                    async def post(payload, **kwargs):
                        requests.append(deepcopy(payload))
                        for kind in ('function_call', 'function_call_output'):
                            counts = Counter(item['call_id'] for item in payload['input'] if item.get('type') == kind)
                            self.assertTrue(all(n == 1 for n in counts.values()))
                        calls = {x['call_id'] for x in payload['input'] if x.get('type') == 'function_call'}
                        results = {x['call_id'] for x in payload['input'] if x.get('type') == 'function_call_output'}
                        self.assertEqual(calls, results)
                        return {'id': f'r{turn}', 'output': [
                            {'type': 'reasoning', 'id': f'rs{turn}', 'encrypted_content': 'opaque'},
                            {'type': 'message', 'id': f'msg{turn}', 'role': 'assistant',
                             'content': [{'type': 'output_text', 'text': 'Checkpoint'}]},
                            {'type': 'function_call', 'id': f'fc{turn}', 'call_id': f'c{turn}',
                             'name': terminal, 'arguments': '{}'},
                            {'type': 'function_call', 'id': f'skipfc{turn}', 'call_id': f'skip{turn}',
                             'name': 'move_stage', 'arguments': '{}'},
                        ]}
                    async def tool(name, arguments):
                        executed.append(name)
                        if terminal == 'dashboard_complete_goal':
                            state['PENDING_OBJECTIVE']['status'] = 'complete'
                            return {'ok': True, 'status': 'complete', 'summary': 'Done'}
                        return {'ok': True, 'handoff': True, 'question': 'Inject please'}
                    provider._post_response = post
                    await provider.ask_with_tools('Test protocol', [], [], tool,
                        current_state_provider=lambda: deepcopy(state),
                        response_session_key='run:test', response_session_path=path,
                        response_session_profile_id='test')
                    saved = json.loads(path.read_text())['items']
                    self.assertEqual(sum(x.get('call_id') == f'c{turn}' and x.get('type') == 'function_call' for x in saved), 1)
                    self.assertEqual(sum(x.get('id') == f'rs{turn}' for x in saved), 1)
                    self.assertEqual(sum(x.get('id') == f'msg{turn}' for x in saved), 1)
                    self.assertTrue(any(x.get('call_id') == f'skip{turn}' and x.get('type') == 'function_call_output' and 'Not executed' in x['output'] for x in saved))
                    state['PENDING_OBJECTIVE']['status'] = 'active'
                self.assertEqual(executed, [terminal] * 3)
                self.assertEqual(len(requests), 3)

if __name__ == '__main__':
    unittest.main()
