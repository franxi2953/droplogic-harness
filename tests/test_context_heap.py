from __future__ import annotations

from copy import deepcopy
import asyncio
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import httpx  # load the real transport before older tests install optional stubs

from backend.ai_provider import AiProvider, MODEL_ATTACHMENTS_KEY, count_input_images, responses_cache_wire_payload
from backend.config import AiConfig
from backend.context_heap import HeapSession, resource_hash
from backend.context_stack import build_context_stack, resolve_entry, token_estimate, without_cache_controls
from backend.heap_provider import add_cache_boundaries, checkpoint_batches, checkpoint_evidence, decode_anthropic_stream, decode_chat_stream, import_event_delta, align_capture_hints, prepare_responses_cache_blocks, text_wire, validate_checkpoint_response


TOOL = {'name': 'verify_droplets', 'description': 'Verify physical droplet positions.',
        'inputSchema': {'type': 'object', 'properties': {'frame_idx': {'type': 'integer'}}, 'required': ['frame_idx'], 'additionalProperties': False}}


class StackTests(unittest.TestCase):
    def test_growing_heap_reuses_marked_endpoint_when_memory_changes(self):
        for transport in ('responses', 'anthropic_messages'):
            with self.subTest(transport=transport):
                config = AiConfig(heap_responses_explicit_cache=True)
                previous = None
                previous_payload = None
                for count, memory in ((1, 'First note'), (2, 'First note'), (2, 'Edited note'), (3, 'Edited note')):
                    items = []
                    for i in range(count):
                        items.extend(text_wire(transport, f'HEAP evidence {i}'))
                    items.extend(text_wire(transport, 'LONG_TERM_MEMORY\n' + memory))
                    items.extend(text_wire(transport, 'CURRENT_STATE\n' + str(count)))
                    if transport == 'responses':
                        payload = {'model': 'test', 'input': [
                            {'role': 'developer', 'content': [{'type': 'input_text', 'text': 'SYSTEM'}]}, *items]}
                        key, heap_start, marker = 'input', 1, 'prompt_cache_breakpoint'
                    else:
                        payload = {'model': 'test', 'system': [{'type': 'text', 'text': 'SYSTEM'}], 'messages': items}
                        key, heap_start, marker = 'messages', 0, 'cache_control'
                    before = deepcopy(payload)
                    stack = build_context_stack(payload, previous)
                    add_cache_boundaries(payload, transport, stack, config)
                    self.assertEqual(without_cache_controls(payload[key]), before[key])
                    heap_end = heap_start + count - 1
                    self.assertIn(marker, payload[key][heap_end]['content'][0])
                    self.assertNotIn(marker, payload[key][-2]['content'][0])
                    self.assertNotIn(marker, payload[key][-1]['content'][0])
                    self.assertEqual([e['region'] for e in stack['entries'][-2:]], ['long_term_memory', 'messages_suffix'])
                    if previous_payload is not None:
                        old_heap_end = len(previous_payload[key]) - 3
                        self.assertIn(marker, payload[key][old_heap_end]['content'][0])
                        self.assertEqual(without_cache_controls(previous_payload[key][:old_heap_end + 1]),
                                         without_cache_controls(payload[key][:old_heap_end + 1]))
                    previous = build_context_stack(payload)
                    previous_payload = payload

    def test_responses_cache_boundary_stays_before_mutable_long_term_memory(self):
        config = AiConfig(heap_responses_explicit_cache=True)
        payload = {'model': 'gpt-test', 'input': [
            {'role': 'developer', 'content': [{'type': 'input_text', 'text': 'Stable Harness instructions'}]},
            {'role': 'user', 'content': [{'type': 'input_text', 'text': 'HEAP result one'}]},
            {'role': 'user', 'content': [{'type': 'input_text', 'text': 'LONG_TERM_MEMORY\nKeep this short.'}]},
            {'role': 'user', 'content': [{'type': 'input_text', 'text': 'CURRENT_STATE\n{"x":1}'}]},
        ]}
        first = build_context_stack(payload)
        add_cache_boundaries(payload, 'responses', first, config)
        self.assertIn('prompt_cache_breakpoint', payload['input'][1]['content'][0])
        self.assertNotIn('prompt_cache_breakpoint', payload['input'][2]['content'][0])
        self.assertNotIn('prompt_cache_breakpoint', payload['input'][3]['content'][0])

        previous = build_context_stack(payload)
        payload['input'].insert(2, {'role': 'user', 'content': [{'type': 'input_text', 'text': 'HEAP result two'}]})
        payload['input'][-2]['content'][0]['text'] = 'LONG_TERM_MEMORY\nKeep this short.'
        payload['input'][-1]['content'][0]['text'] = 'CURRENT_STATE\n{"x":2}'
        current = build_context_stack(payload, previous)
        add_cache_boundaries(payload, 'responses', current, config)
        marked = [index for index, item in enumerate(payload['input'])
                  if any('prompt_cache_breakpoint' in block for block in item.get('content', []))]
        self.assertIn(1, marked)
        self.assertIn(2, marked)
        self.assertNotIn(3, marked)
        self.assertNotIn(4, marked)

    def test_responses_explicit_cache_marks_previous_and_new_tool_result_boundaries(self):
        config = AiConfig(heap_responses_explicit_cache=True)
        payload = {'model': 'gpt-test', 'input': [
            {'role': 'developer', 'content': [{'type': 'input_text', 'text': 'Stable Harness instructions'}]},
            {'type': 'function_call', 'call_id': 'c1', 'name': 'search_tools', 'arguments': '{}'},
            {'type': 'function_call_output', 'call_id': 'c1', 'output': json.dumps({'schemas': [TOOL]})},
            {'role': 'user', 'content': [{'type': 'input_text', 'text': 'CURRENT_STATE\n{"x":1}'}]},
        ]}
        prepare_responses_cache_blocks(payload)
        first = build_context_stack(payload)
        add_cache_boundaries(payload, 'responses', first, config)
        self.assertIn('prompt_cache_breakpoint', payload['input'][2]['output'][0])
        prior = build_context_stack(payload)
        payload['input'].insert(-1, {'type': 'function_call', 'call_id': 'c2', 'name': 'call_tool', 'arguments': '{}'})
        payload['input'].insert(-1, {'type': 'function_call_output', 'call_id': 'c2', 'output': '{"verified":false}'})
        payload['input'][-1]['content'][0]['text'] = 'CURRENT_STATE\n{"x":2}'
        prepare_responses_cache_blocks(payload)
        manifest = build_context_stack(payload, prior)
        self.assertEqual(manifest['prefix']['entries'], 3)
        add_cache_boundaries(payload, 'responses', manifest, config)
        self.assertIn('prompt_cache_breakpoint', payload['input'][4]['output'][0])
        self.assertNotIn('prompt_cache_breakpoint', payload['input'][-1]['content'][0])
        self.assertEqual(payload['prompt_cache_options']['mode'], 'explicit')
        self.assertEqual(responses_cache_wire_payload(payload), payload)
        self.assertNotIn('prompt_cache_breakpoint', responses_cache_wire_payload(payload)['input'][-1]['content'][0])

    def test_real_order_prefix_stops_at_state_and_all_values_resolve(self):
        first = {'model': 'test', 'tools': [TOOL], 'system': [{'type': 'text', 'text': 'Permanent Harness instructions'}],
                 'messages': [{'role': 'user', 'content': [{'type': 'text', 'text': 'Past evidence'}, {'type': 'text', 'text': 'CURRENT_STATE\n{"x":1}'}]}]}
        old = build_context_stack(first)
        second = deepcopy(first)
        second['messages'][0]['content'][-1]['text'] = 'CURRENT_STATE\n{"x":2}'
        current = build_context_stack(second, old)
        self.assertEqual([e['region'] for e in current['entries']], ['tools', 'system', 'messages_heap', 'messages_suffix'])
        self.assertEqual(current['prefix']['entries'], 3)
        self.assertTrue(current['entries'][2]['unchanged'])
        self.assertFalse(current['entries'][3]['unchanged'])
        for entry in current['entries']:
            self.assertIsNotNone(resolve_entry(second, entry))

    def test_cache_markers_are_not_prompt_changes_but_model_settings_are(self):
        payload = {'model': 'a', 'system': [{'type': 'text', 'text': 'same'}], 'messages': []}
        first = build_context_stack(payload)
        payload['system'][0]['cache_control'] = {'type': 'ephemeral'}
        self.assertEqual(build_context_stack(payload, first)['prefix']['entries'], 1)
        payload['model'] = 'b'
        self.assertEqual(build_context_stack(payload, first)['prefix']['entries'], 0)

    def test_responses_profile_cache_opt_in_enables_explicit_markers(self):
        config = AiConfig(responses_explicit_cache_enabled=True)
        self.assertTrue(__import__('backend.heap_provider', fromlist=['responses_explicit_cache_enabled']).responses_explicit_cache_enabled(config))

    def test_discovery_result_is_schema_and_native_tool_pair_is_preserved(self):
        payload = {'model': 'test', 'input': [{'type': 'function_call', 'name': 'search_tools', 'call_id': 'c1', 'arguments': '{}'},
                   {'type': 'function_call_output', 'call_id': 'c1', 'output': json.dumps({'schemas': [TOOL]})}]}
        manifest = build_context_stack(payload)
        self.assertEqual([e['category'] for e in manifest['entries']], ['tool_call', 'tool_schema'])
        self.assertEqual(resolve_entry(payload, manifest['entries'][1])['call_id'], 'c1')


    def test_retained_resources_keep_their_types_without_heap_hints(self):
        for transport in ['responses', 'chat_completions', 'anthropic_messages']:
            key = 'input' if transport == 'responses' else 'messages'
            payload = {key: [*text_wire(transport, 'TOOL_SCHEMA: verify_droplets\n' + json.dumps(TOOL)),
                             *text_wire(transport, 'HARNESS_GUIDE: agent-guide/08-extraction.md\nUse the reservoir.'),
                             *text_wire(transport, 'CURRENT_USER_REQUEST:\nContinue.')]}
            manifest = build_context_stack(payload)
            self.assertEqual([e['category'] for e in manifest['entries']],
                             ['tool_schema', 'harness_guide', 'user_message'])
            self.assertEqual(manifest['entries'][0]['label'], 'Tool schema · verify_droplets')
            self.assertEqual(manifest['entries'][1]['label'], 'Harness guide · agent-guide/08-extraction.md')

    def test_recovery_hints_follow_retained_bodies_not_old_indices(self):
        original = {'input': [{'type': 'reasoning'}, *text_wire('responses', 'TOOL_SCHEMA: verify\n{}'),
                              *text_wire('responses', 'CURRENT_STATE\n{}')]}
        recovered = {'input': original['input'][1:]}
        hints = {'input/1/content/0': {'category': 'tool_schema', 'score': 7},
                 'input/2/content/0': {'category': 'current_state'}}
        aligned = align_capture_hints(original, recovered, hints)
        self.assertEqual(aligned['input/0/content/0'], {'category': 'tool_schema', 'score': 7})
        self.assertEqual(aligned['input/1/content/0']['category'], 'current_state')
        self.assertEqual(align_capture_hints(original, {'input': []}, hints), {})


class HeapTests(unittest.TestCase):
    def test_external_events_append_once_and_native_agent_results_do_not_duplicate(self):
        session = HeapSession({'model': 'test'})
        events = [{'type': 'agent_prompt', 'prompt': 'Start'},
                  {'type': 'mcp_tool_result', 'via': 'ui', 'tool': 'verify_droplets', 'result': {'verified': False}}]
        import_event_delta(session, events, 'responses', 'Start', initial=True)
        self.assertEqual(len(session.entries), 1)
        events.extend([{'type': 'mcp_tool_result', 'via': 'agent', 'result': {'native': 'already saved'}},
                       {'type': 'goal_updated', 'objective': 'Keep C4 intact'},
                       {'type': 'dashboard_event_wakeup_triggered', 'event': {'verified': None}}])
        import_event_delta(session, events, 'responses', 'Continue')
        self.assertEqual(len(session.entries), 3)
        self.assertNotIn('already saved', json.dumps(session.entries))
        import_event_delta(session, events, 'responses', 'Continue')
        self.assertEqual(len(session.entries), 3)
        self.assertEqual(session.event_cursor, len(events))
        self.assertIn('Keep C4 intact', json.dumps(session.entries))

    def test_checkpoint_omits_opaque_state_but_preserves_accessible_evidence(self):
        original = {'summary': [{'text': 'Verification failed.'}], 'encrypted_content': 'opaque-encrypted',
                    'blocks': [{'type': 'thinking', 'thinking': 'Inspect frame 2.', 'signature': 'opaque-signature'},
                               {'type': 'redacted_thinking', 'data': 'opaque-redacted'}]}
        evidence = checkpoint_evidence(original)
        self.assertNotIn('opaque-', json.dumps(evidence))
        self.assertIn('Verification failed', json.dumps(evidence))
        self.assertIn('Inspect frame 2', json.dumps(evidence))
        self.assertEqual(original['encrypted_content'], 'opaque-encrypted')

    def test_repeat_discovery_keeps_one_schema_and_score_in_host(self):
        session = HeapSession({'model': 'test'})
        result, keys = session.search({'verify_droplets': TOOL}, {'query': 'verify'})
        session.add('tool_schema', text_wire('responses', json.dumps(result)), resource='|'.join(keys))
        again, repeated = session.search({'verify_droplets': TOOL}, {'query': 'verify'})
        self.assertEqual(again['schemas'], [])
        self.assertTrue(again['loaded'][0]['already_loaded'])
        self.assertEqual(repeated, keys)
        self.assertEqual(session.resources[keys[0]]['score'], 2)

    def test_compaction_preserves_pairs_recent_evidence_and_stable_base(self):
        session = HeapSession({'model': 'test'})
        key, _ = session.register('harness_guide', 'guide.md', 'Important guide')
        session.base = [key]
        schema, _ = session.register('tool_schema', TOOL['name'], TOOL)
        session.add('tool_schema', text_wire('responses', 'schema'), group='r0', resource=schema)
        for i in range(10):
            group = f'r{i}'
            session.add('tool_call', [{'type': 'function_call', 'name': 'verify_droplets', 'call_id': f'c{i}', 'arguments': '{}'}], group=group)
            session.add('tool_response', [{'type': 'function_call_output', 'call_id': f'c{i}', 'output': f'evidence-{i}'}], group=group, resource=schema)
        candidate = session.compaction_candidate(recent_rounds=5)
        self.assertEqual(candidate['base'], [schema, key])
        session.commit_compaction(candidate, 'Earlier verification results are confirmed; preserve reference to the evidence log.')
        self.assertEqual(session.base, [schema, key])
        self.assertEqual(len(session.entries), 10)
        for call, result in zip(session.entries[::2], session.entries[1::2]):
            self.assertEqual(call['wire'][0]['call_id'], result['wire'][0]['call_id'])
        self.assertIn('evidence-9', json.dumps(session.entries))
        self.assertIn(schema, session.resources)
        self.assertIn('Verify physical droplet positions.', json.dumps(session.context_items(lambda text: text_wire('responses', text))))

    def test_required_guide_survives_budget_and_recent_definition_is_not_duplicated(self):
        session = HeapSession({'model': 'test'})
        required, _ = session.register('harness_guide', 'required.md', 'hardware constraint')
        recent, _ = session.register('tool_schema', TOOL['name'], TOOL)
        session.add('harness_guide', text_wire('responses', 'hardware constraint'), resource=required)
        for i in range(8):
            session.add('assistant_message', text_wire('responses', f'observation-{i}'), group=f'r{i}')
        session.add('tool_schema', text_wire('responses', json.dumps(TOOL)), resource=recent, group='r7')
        candidate = session.compaction_candidate(guide_budget=0, schema_budget=0, required_resources={required})
        self.assertEqual(candidate['base'], [required])
        session.commit_compaction(candidate, 'Confirmed previous observations.')
        self.assertIn(recent, session.active_resource_keys())
        self.assertNotIn(recent, session.base)

    def test_oversized_checkpoint_evidence_is_covered_and_incomplete_response_rejected(self):
        entry = {'entry_id': 'e1', 'wire': [{'output': '中文 evidence "quoted" \\path ' * 1600}]}
        batches = checkpoint_batches([entry], 1200)
        parts = [part for batch in batches for part in batch]
        self.assertGreater(len(batches), 1)
        self.assertTrue(all(token_estimate(batch) <= 1200 for batch in batches))
        self.assertEqual(''.join(part['serialized_entry_fragment'] for part in parts),
                         json.dumps(entry, ensure_ascii=False, separators=(',', ':'), sort_keys=True))
        with self.assertRaisesRegex(ValueError, 'incomplete'):
            validate_checkpoint_response({'status': 'incomplete'}, 'responses')

    def test_pending_calls_stop_restart_and_failed_compaction_is_atomic(self):
        session = HeapSession({'model': 'test'})
        session.pending = ['hardware-c1']
        with self.assertRaisesRegex(RuntimeError, 'pending'):
            session.commit_compaction({'base': [], 'recent': []}, 'summary')
        self.assertEqual(session.epoch, 0)

    def test_compaction_groups_resource_families_and_preserves_recent_chronology(self):
        session = HeapSession({'model': 'test'})
        guide_a, _ = session.register('harness_guide', 'a.md', 'A')
        schema_a, _ = session.register('tool_schema', 'verify_droplets', TOOL)
        guide_b, _ = session.register('harness_guide', 'b.md', 'B')
        other_tool = {**TOOL, 'name': 'other_tool'}
        schema_b, _ = session.register('tool_schema', 'other_tool', other_tool)
        session.base = [guide_a, schema_a, guide_b, schema_b]
        for i in range(8):
            session.add('assistant_message', text_wire('responses', f'observation-{i}'), group=f'r{i}')
        recent = deepcopy(session.entries[-5:])
        candidate = session.compaction_candidate()
        self.assertEqual(candidate['base'], [schema_a, schema_b, guide_a, guide_b])
        self.assertEqual(candidate['recent'], recent)
        session.commit_compaction(candidate, 'Confirmed prior observations.')
        session.resources[guide_b]['score'] = 100
        session.resources[schema_b]['score'] = 100
        for i in range(8, 11):
            session.add('assistant_message', text_wire('responses', f'observation-{i}'), group=f'r{i}')
        self.assertEqual(session.compaction_candidate()['base'], [schema_a, schema_b, guide_a, guide_b])

    def test_resource_survivors_are_not_reordered_by_score(self):
        session = HeapSession({'model': 'test'})
        a, _ = session.register('harness_guide', 'a', 'A')
        b, _ = session.register('harness_guide', 'b', 'B')
        session.base = [a, b]
        session.resources[b]['score'] = 100
        for i in range(8):
            session.add('assistant_message', text_wire('responses', f'observation-{i}'), group=f'r{i}')
        candidate = session.compaction_candidate()
        self.assertEqual(candidate['base'], [a, b])


class ProviderTests(unittest.IsolatedAsyncioTestCase):
    async def test_dgx_compaction_uses_explicit_text_mode_then_resumes_normal_inference(self):
        for transport in ('chat_completions', 'responses'):
            with self.subTest(transport=transport):
                config = AiConfig(context_engine='heap', model='dgx-super-high', provider_name='dgx-deferred',
                    wire_api=transport, api_key='test', base_url='https://example.invalid/v1', heap_compact_tokens=12000)
                provider = AiProvider(config)
                session = HeapSession({'model': 'dgx-super-high'})
                session.system = 'Test Harness instructions.'
                for i in range(14):
                    session.add('assistant_message', text_wire(transport,
                        f'Confirmed observation {i}. ' + 'Recorded evidence remains accessible. ' * 160), group=f'old-{i}')
                captures, compacted = [], []

                async def post(payload, **_):
                    captures.append(deepcopy(payload))
                    text = 'Confirmed observations 0–8 are preserved; evidence remains accessible.' if payload.get('x_dgx_execution_mode') else 'Ready.'
                    if transport == 'responses':
                        return {'output': [{'type': 'message', 'role': 'assistant',
                            'content': [{'type': 'output_text', 'text': text}]}], 'usage': {}}
                    return {'choices': [{'message': {'role': 'assistant', 'content': text}, 'finish_reason': 'stop'}], 'usage': {}}

                async def chat(_provider, payload, on_retry=None):
                    return await post(payload)

                async def compacted_callback(details):
                    compacted.append(details)

                provider._post_response = post
                with patch('backend.context_transfer.load_heap_session', return_value=session), \
                     patch('backend.heap_provider.post_chat_stream', chat):
                    await provider.ask_with_tools('Continue from the confirmed evidence.', [], [], AsyncMock(),
                        current_state_provider=lambda: {'PENDING_OBJECTIVE': {'status': 'request'}},
                        on_context_compacted=compacted_callback)
                self.assertTrue(compacted)
                checkpoint = captures[0]
                self.assertEqual(checkpoint['x_dgx_execution_mode'], 'reasoner_only')
                self.assertEqual(checkpoint['tool_choice'], 'none')
                self.assertEqual(checkpoint.get('reasoning_effort', checkpoint.get('reasoning')), {'effort': 'none'} if transport == 'responses' else 'none')
                self.assertEqual(checkpoint['x_dgx_reasoning_visibility'], 'hidden')
                self.assertEqual(checkpoint.get('max_tokens', checkpoint.get('max_output_tokens')), 4000)
                self.assertNotIn('tools', checkpoint)
                self.assertNotIn('x_dgx_execution_mode', captures[-1])
                self.assertIn('Confirmed observations', json.dumps(captures[-1]))
                if transport == 'responses':
                    self.assertIn('Never copy the history array', captures[0]['instructions'])
                    evidence_text = captures[0]['input'][0]['content'][0]['text']
                else:
                    self.assertIn('Never copy the history array', captures[0]['messages'][0]['content'])
                    evidence_text = captures[0]['messages'][1]['content']
                self.assertIn('"history"', evidence_text)

    async def test_cancelled_tool_dispatch_is_persisted_as_unknown_without_replay(self):
        provider = AiProvider(AiConfig(context_engine='heap', model='cancel-test', wire_api='responses',
            api_key='test', base_url='https://example.invalid/v1'))
        requests = []
        responses = [
            {'output': [{'type': 'function_call', 'name': 'search_tools', 'call_id': 'search-1',
                         'arguments': json.dumps({'query': 'verify_droplets'})}], 'usage': {}},
            {'output': [{'type': 'function_call', 'name': 'call_tool', 'call_id': 'cancel-1',
                         'arguments': json.dumps({'name': 'verify_droplets', 'arguments': {'frame_idx': 7}})}], 'usage': {}},
        ]

        async def post(payload, **_):
            requests.append(deepcopy(payload))
            return responses.pop(0)

        async def cancelled_call(_name, _arguments):
            raise asyncio.CancelledError()

        provider._post_response = post
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'session.json'
            result = await provider.ask_with_tools(
                'Run the verification.', [], [TOOL], cancelled_call,
                response_session_path=path,
                current_state_provider=lambda: {'PENDING_OBJECTIVE': {'status': 'request'}},
            )
            saved = json.loads((path.with_suffix('.heap.json')).read_text(encoding='utf-8'))
            self.assertEqual(saved['pending'], [])
            output = [item for entry in saved['entries'] for item in entry['wire']
                      if item.get('type') == 'function_call_output' and item.get('call_id') == 'cancel-1']
            self.assertEqual(len(output), 1)
            self.assertTrue(json.loads(output[0]['output'])['outcome_unknown'])
            self.assertTrue(json.loads(output[0]['output'])['not_replayed'])
            self.assertEqual(result['tool_calls'][-1]['result']['error_type'], 'CancelledError')

    async def test_cache_fallback_capture_keeps_heap_metadata_and_memory_position(self):
        provider = AiProvider(AiConfig(context_engine='heap', model='test-model', wire_api='responses',
                                      api_key='test', base_url='https://example.invalid/v1'))
        captures = []

        async def post(payload, **_options):
            return {'output': [{'type': 'message', 'role': 'assistant', 'content': [
                {'type': 'output_text', 'text': 'Done.'}]}], 'usage': {}, '_cockpit_cache_fallback': True}

        async def capture(payload, metadata):
            captures.append((deepcopy(payload), deepcopy(metadata)))
            return {'artifact_path': f'capture-{len(captures)}.json'}

        provider._post_response = post
        with tempfile.TemporaryDirectory() as directory:
            await provider.ask_with_tools('Inspect only.', [], [TOOL], AsyncMock(),
                response_session_path=Path(directory) / 'session.json',
                response_session_key='run:test', response_session_profile_id='test-profile',
                current_state_provider=lambda: {'PENDING_OBJECTIVE': {'status': 'request'}},
                heap_resources_provider=lambda: {'revision': 'r1', 'guides': [
                    {'path': 'agent-guide/example.md', 'text': 'Read-only inspection.'}],
                    'memory': 'LONG_TERM_MEMORY\nmax_chars: 1000\nConfirmed fact.'},
                on_context_capture=capture)
        self.assertEqual(len(captures), 2)
        for payload, metadata in captures:
            self.assertEqual(metadata['context_engine'], 'heap')
            self.assertEqual(metadata['purpose'], 'agent_turn')
            self.assertEqual(metadata['context_session_key'], 'run:test')
            self.assertEqual(metadata['context_profile'], 'test-profile')
            manifest = build_context_stack(payload, hints=metadata['stack_hints'])
            self.assertEqual([e['category'] for e in manifest['entries'][-2:]], ['memory', 'current_state'])
            guide = next(e for e in manifest['entries'] if e['label'].endswith('agent-guide/example.md'))
            self.assertEqual(guide['category'], 'harness_guide')
            self.assertEqual(guide['score'], 1)

    def test_active_goal_is_referenced_without_modifying_native_history(self):
        from backend.heap_provider import project_heap_objectives
        goal = 'Route six droplets and execute the frames.'
        native = {'role': 'assistant', 'content': [
            {'type': 'thinking', 'thinking': 'Inspect before acting.', 'signature': 'opaque'},
            {'type': 'tool_use', 'id': 'c1', 'name': 'read_state', 'input': {}},
        ]}
        items = [*text_wire('anthropic_messages', 'CURRENT_USER_REQUEST:\n' + goal),
                 *text_wire('anthropic_messages', 'IMPORTED_HISTORICAL_EVIDENCE:\n' + json.dumps({
                     'type': 'goal_set', 'objective': goal, 'revision': 2})), native]
        original = deepcopy(items)
        projected = project_heap_objectives(items, {'PENDING_OBJECTIVE': {
            'status': 'active', 'objective': goal}})
        self.assertNotIn(goal, json.dumps(projected))
        self.assertIn('SYSTEM_ACTIVE_GOAL', json.dumps(projected))
        self.assertEqual(projected[-1], native)
        self.assertEqual(items, original)
        self.assertEqual(project_heap_objectives(items, {}), original)

    async def test_long_replay_preserves_evidence_and_prefix_across_three_transports(self):
        for transport in ('responses', 'anthropic_messages', 'chat_completions'):
            with self.subTest(transport=transport):
                await self.long_replay(transport)

    async def long_replay(self, transport):
        provider = AiProvider(AiConfig(context_engine='heap', model='replay-model', wire_api=transport,
            api_key='test', base_url='https://example.invalid/v1', heap_compact_tokens=12000,
            responses_explicit_cache_enabled=False))
        completed, captures, capture_metadata, compacted = [], [], [], []
        guide = 'Hardware constraint: never repeat an unconfirmed mutation. ' * 30
        state = {'CURRENT_STATE_ESSENTIAL': {'frame_idx': -1}, 'PENDING_OBJECTIVE': {'status': 'request'}}

        def result_data(text='', name=None, args=None, call_id=None):
            if transport == 'responses':
                output = [{'type': 'function_call', 'name': name, 'call_id': call_id, 'arguments': json.dumps(args)}] if name else [
                    {'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': text}]}]
                return {'output': output, 'usage': {}}
            if transport == 'anthropic_messages':
                blocks = [{'type': 'thinking', 'thinking': 'Inspect actual evidence.', 'signature': 'valid-signature'},
                          {'type': 'tool_use', 'id': call_id, 'name': name, 'input': args}] if name else [{'type': 'text', 'text': text}]
                return {'content': blocks, 'usage': {}}
            message = {'role': 'assistant', 'content': text, 'reasoning_content': 'Inspect actual evidence.'}
            if name:
                message['tool_calls'] = [{'id': call_id, 'type': 'function', 'function': {'name': name, 'arguments': json.dumps(args)}}]
            return {'choices': [{'message': message}], 'usage': {}}

        async def fake_post(payload, **_):
            serialized = json.dumps(payload)
            key = 'input' if transport == 'responses' else 'messages'
            first = payload[key][0]
            content = first.get('content')
            prompt_text = content if isinstance(content, str) else content[0]['text'] if isinstance(content, list) else ''
            if prompt_text.startswith('Produce a factual checkpoint'):
                evidence = json.loads(prompt_text.split('\n', 1)[1])
                prior = json.loads(evidence['previous_checkpoint']) if evidence['previous_checkpoint'] else {'observed': {}, 'constraint': 'never repeat an unconfirmed mutation'}
                for entry in evidence['history']:
                    for item in entry['wire']:
                        outputs = [item['output']] if item.get('type') == 'function_call_output' else [item['content']] if item.get('role') == 'tool' else [
                            b['content'] for b in item.get('content', []) if isinstance(b, dict) and b.get('type') == 'tool_result'] if isinstance(item.get('content'), list) else []
                        for output in outputs:
                            result = json.loads(output)
                            if 'frame_idx' in result:
                                prior['observed'][str(result['frame_idx'])] = {'verified': result['verified'], 'evidence_ref': result['evidence_ref']}
                return result_data(json.dumps(prior))
            captures.append(deepcopy(payload))
            # Every request must contain all outcomes: retired ones in the
            # checkpoint and recent ones as full native responses.
            observed = {}
            for item in payload[key]:
                content = item.get('content')
                strings = [content] if isinstance(content, str) else [b.get('text') or b.get('content') for b in content if isinstance(b, dict)] if isinstance(content, list) else []
                if item.get('type') == 'function_call_output':
                    strings.append(item['output'])
                for value in strings:
                    if not isinstance(value, str):
                        continue
                    if value.startswith('HEAP_CHECKPOINT'):
                        observed.update(json.loads(value.split('\n', 1)[1])['observed'])
                    elif value.startswith('{'):
                        result = json.loads(value)
                        if 'frame_idx' in result:
                            observed[str(result['frame_idx'])] = {'verified': result['verified'], 'evidence_ref': result['evidence_ref']}
            for index in completed:
                self.assertIn(f'frame-{index}.jpg', serialized)
                self.assertEqual(observed[str(index)], {'verified': [True, False, None][index % 3], 'evidence_ref': f'frame-{index}.jpg'})
            if completed:
                last = completed[-1]
                self.assertIn(f'"frame_idx": {last}', serialized.replace('\\"', '"').replace(':', ': ').replace(':  ', ': '))
            if not completed and len(captures) == 1:
                return result_data(name='search_tools', args={'query': TOOL['name']}, call_id='search')
            if len(completed) == 120:
                return result_data('All 120 actual results have been inspected, including failed and unchecked verifications.')
            return result_data(name='call_tool', args={'name': TOOL['name'], 'arguments': {'frame_idx': len(completed)}}, call_id=f'call-{len(completed)}')

        async def call(name, args):
            index = args['frame_idx']
            self.assertEqual(index, len(completed))
            completed.append(index); state['CURRENT_STATE_ESSENTIAL']['frame_idx'] = index
            return {'ok': True, 'frame_idx': index, 'verified': [True, False, None][index % 3],
                    'attempts': [False, None, True], 'position': [index, 2], 'evidence_ref': f'frame-{index}.jpg',
                    'detail': 'Observed geometry and measurement evidence. ' * 60}

        async def compaction(details):
            compacted.append(details)

        async def capture_context(_payload, metadata):
            if metadata['purpose'] == 'agent_turn':
                capture_metadata.append(deepcopy(metadata))

        async def stream(_provider, payload, on_retry=None):
            return await fake_post(payload)

        provider._post_response = fake_post
        with tempfile.TemporaryDirectory() as directory, patch('backend.heap_provider.post_claude_stream', stream), patch('backend.heap_provider.post_chat_stream', stream):
            path = Path(directory)/'session.json'
            await provider.ask_with_tools('Inspect each verification without repeating actions.', [], [TOOL], call,
                response_session_key='long-replay', response_session_path=path,
                current_state_provider=lambda: deepcopy(state),
                heap_resources_provider=lambda: {'revision': len(completed), 'guides': [{'path': 'agent-guide/safety.md', 'text': guide}], 'memory': 'LONG_TERM_MEMORY (current Harness session/run)\n\nConfirmed operator constraint.'},
                on_context_compacted=compaction, on_context_capture=capture_context)
            saved = json.loads(path.with_suffix('.heap.json').read_text())
            self.assertGreaterEqual(saved['epoch'], 3)
            self.assertGreaterEqual(len(compacted), 3)
            self.assertEqual(saved['pending'], [])
            self.assertEqual(len(completed), 120)
            self.assertEqual(sum(1 for key in saved['base'] if key.startswith('harness_guide:')), 1)
            self.assertEqual(sum(1 for key in saved['base'] if key.startswith('tool_schema:')), 1)
            self.assertEqual(sum(1 for key in saved['base'] if key.startswith('memory:')), 0)
            self.assertFalse(any(entry['category'] == 'memory' for entry in saved['entries']))
            previous = None
            resets = 0
            for payload, metadata in zip(captures, capture_metadata):
                manifest = build_context_stack(payload, previous, hints=metadata['stack_hints'])
                key = 'input' if transport == 'responses' else 'messages'
                memory_item = payload[key][-2]
                memory_text = memory_item.get('content')
                if isinstance(memory_text, list):
                    memory_text = memory_text[0].get('text')
                self.assertIn('LONG_TERM_MEMORY', memory_text)
                self.assertIn('Confirmed operator constraint.', memory_text)
                self.assertEqual(manifest['entries'][-2]['category'], 'memory')
                self.assertEqual(manifest['entries'][-1]['category'], 'current_state')
                self.assertEqual(manifest['entries'][-2]['region'], 'long_term_memory')
                if previous:
                    self.assertGreater(manifest['prefix']['entries'], 0)
                    if manifest['prefix']['tokens_estimate'] < previous['prefix']['tokens_estimate']:
                        resets += 1
                previous = manifest
            self.assertGreaterEqual(resets, 3)

    async def exercise(self, transport):
        config = AiConfig(context_engine='heap', model='test-model', wire_api=transport, api_key='test', base_url='https://example.invalid/v1')
        provider = AiProvider(config)
        requests, captures = [], []
        state = {'CURRENT_STATE_ESSENTIAL': {'position': [0, 0]}, 'PENDING_OBJECTIVE': {'status': 'request'}, 'ACTIVE_EVENT_WAITS': {'count': 0}}
        responses = [
            ('search_tools', {'query': 'verify_droplets'}, 'c1'),
            ('call_tool', {'name': 'verify_droplets', 'arguments': {'frame_idx': 2}}, 'c2'),
            (None, {}, None),
        ]

        async def fake_post(payload, **_options):
            requests.append(deepcopy(payload))
            name, args, call_id = responses.pop(0)
            if transport == 'responses':
                output = [{'type': 'function_call', 'name': name, 'call_id': call_id, 'arguments': json.dumps(args)}] if name else [
                    {'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': 'Verified from the actual result.'}]}]
                return {'output': output, 'usage': {'input_tokens': 2000, 'output_tokens': 20, 'input_tokens_details': {'cached_tokens': 1500}}}
            if transport == 'chat_completions':
                message = {'role': 'assistant', 'content': '' if name else 'Verified from the actual result.'}
                if name:
                    message['tool_calls'] = [{'id': call_id, 'type': 'function', 'function': {'name': name, 'arguments': json.dumps(args)}}]
                return {'choices': [{'message': message}], 'usage': {'prompt_tokens': 2000, 'completion_tokens': 20}}
            return {'content': [{'type': 'tool_use', 'id': call_id, 'name': name, 'input': args}] if name else [{'type': 'text', 'text': 'Verified from the actual result.'}],
                    'usage': {'input_tokens': 400, 'cache_read_input_tokens': 1500, 'output_tokens': 20}}

        async def capture(payload, metadata):
            captures.append((deepcopy(payload), deepcopy(metadata)))
            return {'artifact_path': f'round-{len(captures)}.json'}

        async def call(name, arguments):
            self.assertEqual((name, arguments), ('verify_droplets', {'frame_idx': 2}))
            state['CURRENT_STATE_ESSENTIAL']['position'] = [2, 3]
            return {'ok': True, 'verified': None, 'attempts': [False, None, True], 'position': [2, 3], 'evidence_ref': 'frame-2.jpg',
                    MODEL_ATTACHMENTS_KEY: [{'type': 'input_image', 'base64': 'AAAA', 'mime_type': 'image/png', 'artifact': {'path': 'frame-2.jpg'}}]}

        provider._post_response = fake_post
        provider._post_chat_completion = fake_post
        async def fake_chat_stream(_provider, payload, on_retry=None):
            return await fake_post(payload)
        async def fake_claude_stream(_provider, payload, on_retry=None):
            return await fake_post(payload)
        with tempfile.TemporaryDirectory() as directory, patch('backend.heap_provider.post_claude_stream', fake_claude_stream), patch('backend.heap_provider.post_chat_stream', fake_chat_stream):
            options = {'response_session_path': Path(directory)/'session.json', 'response_session_key': 'run:test',
                       'current_state_provider': lambda: deepcopy(state), 'on_context_capture': capture}
            result = await provider.ask_with_tools('Verify droplets.', [], [TOOL], call, **options)
            self.assertEqual(result['tool_calls'][-1]['result']['attempts'], [False, None, True])
            self.assertIn('actual result', result['text'])
            self.assertEqual(len(requests), 3)
            initial_tools = requests[0]['tools']
            for request in requests:
                self.assertEqual(without_controls(request['tools']), without_controls(initial_tools))
                self.assertNotIn('verify_droplets', [t.get('name') or t.get('function', {}).get('name') for t in request['tools']])
            request_text = json.dumps(requests[-1])
            self.assertIn('frame-2.jpg', request_text)
            self.assertEqual(count_input_images(requests[-1]), 1)
            self.assertNotIn(MODEL_ATTACHMENTS_KEY, request_text)
            manifest = build_context_stack(requests[-1], hints=captures[-1][1]['stack_hints'])
            self.assertEqual(sum(e['category'] == 'image' for e in manifest['entries']), 1)
            self.assertEqual(sum(e['category'] == 'artifact' for e in manifest['entries']), 1)
            for entry in manifest['entries']:
                if entry['category'] != 'image':
                    self.assertNotIn('AAAA', json.dumps(resolve_entry(requests[-1], entry)))
            self.assertIn('"category": "tool_schema"', json.dumps(captures[1][1]))
            self.assertNotIn('_forced_compaction', request_text)
            saved = json.loads((Path(directory)/'session.heap.json').read_text())
            self.assertEqual(saved['pending'], [])
            self.assertEqual(len([e for e in saved['entries'] if e['category'] == 'tool_schema']), 1)
            # A later conversation turn reuses saved evidence and SYSTEM while
            # appending the correction rather than editing the initial goal.
            responses.append((None, {}, None))
            await provider.ask_with_tools('Now inspect the evidence only.', [], [TOOL], call, **options)
            self.assertIn('frame-2.jpg', json.dumps(requests[-1]))
            self.assertIn('Now inspect the evidence only.', json.dumps(requests[-1]))

    async def test_responses(self):
        await self.exercise('responses')

    async def test_heap_responses_history_recovery_retries_without_replaying_tools(self):
        """A Responses history 400 is recovered inside HEAP, once, read-only."""
        provider = AiProvider(AiConfig(
            context_engine='heap', model='test-model', wire_api='responses',
            api_key='test', base_url='https://example.invalid/v1',
        ))
        requests, executed, recovery_events = [], [], []
        failure_once = True

        async def post(payload, **_options):
            nonlocal failure_once
            requests.append(deepcopy(payload))
            if len(requests) == 1:
                return {'output': [{'type': 'function_call', 'name': 'search_tools',
                                    'call_id': 'search-1', 'arguments': '{"query":"verify"}'}], 'usage': {}}
            if len(requests) == 2:
                return {'output': [{'type': 'function_call', 'name': 'call_tool',
                                    'call_id': 'verify-1', 'arguments': json.dumps({
                                        'name': 'verify_droplets', 'arguments': {'frame_idx': 3},
                                    })}], 'usage': {}}
            if failure_once:
                failure_once = False
                raise RuntimeError('400 Bad Request: No tool output found for function call verify-1')
            self.assertIn('PROVIDER TOOL HISTORY RECOVERY', json.dumps(payload))
            return {'output': [{'type': 'message', 'role': 'assistant',
                                'content': [{'type': 'output_text', 'text': 'Recovered and continued.'}]}], 'usage': {}}

        async def call(name, args):
            executed.append((name, args))
            if name == 'verify_droplets':
                return {'ok': True, 'verified': True, 'frame_idx': args['frame_idx']}
            raise AssertionError(f'unexpected tool: {name}')

        async def compacted(details):
            recovery_events.append(details)

        provider._post_response = post
        with tempfile.TemporaryDirectory() as directory:
            result = await provider.ask_with_tools(
                'Verify the droplets.', [], [TOOL], call,
                response_session_path=Path(directory) / 'session.json',
                on_context_compacted=compacted,
            )

        self.assertEqual(executed, [('verify_droplets', {'frame_idx': 3})])
        self.assertIn('Recovered and continued.', result['text'])
        self.assertEqual(len(requests), 4)
        self.assertTrue(any(item.get('scope') == 'provider_tool_history_recovery' for item in recovery_events))

    async def test_chat_local(self):
        await self.exercise('chat_completions')

    async def test_anthropic(self):
        await self.exercise('anthropic_messages')

    async def test_guide_gate_bad_arguments_and_terminal_batch_do_not_execute_extra_actions(self):
        read = {'name': 'read_context_file', 'inputSchema': {'type': 'object', 'properties': {'path': {'type': 'string'}}, 'required': ['path']}}
        complete = {'name': 'dashboard_complete_goal', 'description': 'Complete the objective with evidence.', 'inputSchema': {'type': 'object'}}
        provider = AiProvider(AiConfig(context_engine='heap', model='test', api_key='test'))
        requests, executed = [], []
        planned = [
            [('call_tool', ['invalid'])],
            [('search_tools', {'query': 'verify_droplets'})],
            [('call_tool', {'name': 'verify_droplets', 'arguments': {'frame_idx': 2}})],
            [('read_context_file', {'path': 'agent-guide/safety.md'})],
            [('call_tool', {'name': 'verify_droplets', 'arguments': {'frame_idx': 2}})],
            [('search_tools', {'query': 'dashboard_complete_goal'})],
            [('call_tool', {'name': 'dashboard_complete_goal', 'arguments': {}}),
             ('read_context_file', {'path': 'must-not-run.md'})],
        ]
        async def post(payload, **_):
            index = len(requests)
            requests.append(deepcopy(payload))
            return {'output': [{'type': 'function_call', 'name': name, 'call_id': f'c{index}-{i}', 'arguments': json.dumps(args)}
                               for i, (name, args) in enumerate(planned[index])], 'usage': {}}
        async def call(name, args):
            executed.append((name, args))
            if name == 'read_context_file':
                return {'ok': True, 'path': args['path'], 'content': 'Never move an unverified droplet.'}
            if name == 'dashboard_complete_goal':
                return {'ok': True, 'status': 'complete'}
            return {'ok': True, 'verified': False, 'attempts': [False, None, True], 'position': [2, 3]}
        provider._post_response = post
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'session.json'
            result = await provider.ask_with_tools('Verify, then finish.', [], [TOOL, read, complete], call,
                response_session_path=path, current_state_provider=lambda: {'PENDING_OBJECTIVE': {'status': 'active'}},
                heap_required_guides_provider=lambda name, args: ['agent-guide/safety.md'] if name == 'verify_droplets' else [])
            self.assertEqual([name for name, _ in executed], ['read_context_file', 'verify_droplets', 'dashboard_complete_goal'])
            self.assertIn('harness_guides_required', json.dumps(requests[3]))
            self.assertIn('Never move an unverified droplet', json.dumps(requests[4]))
            self.assertTrue(result['tool_calls'][0]['result']['not_executed'])
            self.assertEqual(result['tool_calls'][-1]['result']['reason'], 'goal_completed')
            self.assertEqual(json.loads(path.with_suffix('.heap.json').read_text())['pending'], [])

    async def test_goal_completion_can_arm_analysis_wait_after_handoff(self):
        provider = AiProvider(AiConfig(context_engine='heap', model='test', api_key='test'))
        requests, executed = [], []
        complete = {'name': 'dashboard_complete_goal', 'description': 'Complete the experiment after handing off analysis.', 'inputSchema': {'type': 'object'}}
        wait = {'name': 'dashboard_wait_for_event', 'description': 'Wait for the researcher terminal event.', 'inputSchema': {'type': 'object'}}
        async def post(payload, **_):
            requests.append(deepcopy(payload))
            if len(requests) == 1:
                return {'output': [{'type': 'function_call', 'name': 'search_tools', 'call_id': 'search-0', 'arguments': json.dumps({'query': 'dashboard'})}], 'usage': {}}
            if len(requests) == 2:
                calls = [
                    ('call_tool', {'name': 'dashboard_complete_goal', 'arguments': {'summary': 'Experiment complete; scientific analysis is running.'}}),
                    ('call_tool', {'name': 'dashboard_wait_for_event', 'arguments': {'event_types': ['researcher_task_finished'], 'filter': {'task_id': 'task-a'}, 'instruction': 'Inspect the finished analysis.'}}),
                ]
                return {'output': [{'type': 'function_call', 'name': name, 'call_id': f'c-{i}', 'arguments': json.dumps(args)} for i, (name, args) in enumerate(calls)], 'usage': {}}
            return {'output': [{'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': 'Done.'}]}], 'usage': {}}
        async def call(name, args):
            executed.append(name)
            if name == 'dashboard_complete_goal':
                return {'ok': True, 'status': 'complete'}
            if name == 'search_tools':
                return {'ok': True, 'schemas': [complete, wait]}
            return {'ok': True, 'armed': True, 'subscription_id': 'wake-a'}
        provider._post_response = post
        with tempfile.TemporaryDirectory() as directory:
            result = await provider.ask_with_tools(
                'Hand off the analysis and finish the experiment.', [], [complete, wait], call,
                response_session_path=Path(directory) / 'session.json',
                current_state_provider=lambda: {'PENDING_OBJECTIVE': {'status': 'active'}},
            )
        self.assertEqual(executed, ['dashboard_complete_goal', 'dashboard_wait_for_event'])
        self.assertEqual(result['context_engine'], 'heap')

    async def test_changed_catalog_schema_requires_discovery_before_reexecution(self):
        provider = AiProvider(AiConfig(context_engine='heap', model='test', api_key='test'))
        requests, executed = [], []
        planned = [('search_tools', {'query': 'verify_droplets'}), (None, {}),
                   ('call_tool', {'name': 'verify_droplets', 'arguments': {'frame_idx': 2}}),
                   ('search_tools', {'query': 'verify_droplets'}),
                   ('call_tool', {'name': 'verify_droplets', 'arguments': {'frame_idx': 2}}), (None, {})]
        async def post(payload, **_):
            name, args = planned[len(requests)]
            requests.append(deepcopy(payload))
            return {'output': [{'type': 'function_call', 'name': name, 'call_id': f'c{len(requests)}', 'arguments': json.dumps(args)}]
                    if name else [{'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': 'Done.'}]}], 'usage': {}}
        async def call(name, args):
            executed.append((name, args)); return {'ok': True}
        provider._post_response = post
        with tempfile.TemporaryDirectory() as directory:
            options = {'response_session_path': Path(directory)/'session.json'}
            await provider.ask_with_tools('Discover.', [], [TOOL], call, **options)
            updated = deepcopy(TOOL)
            updated['inputSchema']['properties']['frame_idx']['minimum'] = 0
            result = await provider.ask_with_tools('Execute.', [], [updated], call, **options)
            self.assertEqual(len(executed), 1)
            self.assertIn('schema is not loaded', result['tool_calls'][0]['result']['error'])
            self.assertIn('minimum', json.dumps(requests[4]))

    async def test_anthropic_stream_keeps_signature_tool_args_and_usage(self):
        events = [
            {'type': 'message_start', 'message': {'usage': {'input_tokens': 10, 'cache_read_input_tokens': 30}}},
            {'type': 'content_block_start', 'index': 0, 'content_block': {'type': 'thinking', 'thinking': '', 'signature': ''}},
            {'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'thinking_delta', 'thinking': 'Check evidence'}},
            {'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'signature_delta', 'signature': 'opaque-signature'}},
            {'type': 'content_block_start', 'index': 1, 'content_block': {'type': 'tool_use', 'id': 'c1', 'name': 'stop_plan', 'input': {}}},
            {'type': 'content_block_delta', 'index': 1, 'delta': {'type': 'input_json_delta', 'partial_json': '{"frame_idx":2}'}},
            {'type': 'message_delta', 'delta': {'stop_reason': 'tool_use'}, 'usage': {'output_tokens': 20}},
            {'type': 'message_stop'},
        ]
        async def lines():
            for event in events:
                yield 'data: ' + json.dumps(event)
                yield ''
        result = await decode_anthropic_stream(lines())
        self.assertEqual(result['content'][0]['signature'], 'opaque-signature')
        self.assertEqual(result['content'][1]['input'], {'frame_idx': 2})
        self.assertEqual(result['usage'], {'input_tokens': 10, 'cache_read_input_tokens': 30, 'output_tokens': 20})

        events = [event for event in events if event.get('delta', {}).get('type') != 'signature_delta']
        with self.assertRaisesRegex(RuntimeError, 'without its signature'):
            await decode_anthropic_stream(lines())

    async def test_local_stream_reassembles_tool_args_reasoning_and_cache_usage(self):
        chunks = [
            {'choices': [{'delta': {'reasoning_content': 'Check the result. '}}]},
            {'choices': [{'delta': {'tool_calls': [{'index': 0, 'id': 'c1', 'function': {'name': 'call_tool', 'arguments': '{"name":"verify_droplets",'}}]}}]},
            {'choices': [{'delta': {'tool_calls': [{'index': 0, 'function': {'arguments': '"arguments":{"frame_idx":2}}'}}]}, 'finish_reason': 'tool_calls'}]},
            {'choices': [], 'usage': {'prompt_tokens': 100, 'prompt_tokens_details': {'cached_tokens': 80}}},
        ]
        async def lines():
            for chunk in chunks:
                yield 'data: ' + json.dumps(chunk)
            yield 'data: [DONE]'
        data = await decode_chat_stream(lines())
        message = data['choices'][0]['message']
        self.assertEqual(json.loads(message['tool_calls'][0]['function']['arguments'])['arguments'], {'frame_idx': 2})
        self.assertIn('Check the result', message['reasoning_content'])
        self.assertEqual(data['usage']['prompt_tokens_details']['cached_tokens'], 80)
        self.assertEqual(data['choices'][0]['finish_reason'], 'tool_calls')

    async def test_truncated_local_stream_remains_identifiable_to_checkpoint_validation(self):
        async def lines():
            yield 'data: ' + json.dumps({'choices': [{'delta': {'content': 'Partial evidence'}, 'finish_reason': 'length'}]})
            yield 'data: [DONE]'
        data = await decode_chat_stream(lines())
        with self.assertRaisesRegex(ValueError, 'truncated'):
            validate_checkpoint_response(data, 'chat_completions')


def without_controls(value):
    if isinstance(value, dict):
        return {k: without_controls(v) for k, v in value.items() if k != 'cache_control'}
    if isinstance(value, list):
        return [without_controls(v) for v in value]
    return value
