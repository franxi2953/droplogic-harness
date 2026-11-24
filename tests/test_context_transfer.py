"""Regression tests for real calibration imports and cross-provider run memory."""
from copy import deepcopy
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest

from backend.ai_provider import AiProvider
from backend.config import AiConfig
from backend.context_events import clean_imported_history, imported_evidence
from backend.context_heap import HeapSession
from backend.context_transfer import atomic_json, load_heap_session, transcode_entries, transcode_wire
from backend.heap_provider import import_event_delta, text_wire


RUN = 'test-run'


def test_run_memory_save_recovers_from_transient_windows_lock(tmp_path):
    path = tmp_path / 'run-memory.json'
    atomic_json(path, {'version': 1, 'session': {'turn': 1}})
    replace = os.replace
    attempts = []

    def locked_replace(source, destination):
        attempts.append(source)
        if len(attempts) <= 2:
            assert json.loads(path.read_text())['session']['turn'] == 1
            raise PermissionError('[WinError 5] Access is denied')
        replace(source, destination)

    with patch('backend.atomic_state.os.replace', side_effect=locked_replace), patch('backend.atomic_state.time.sleep'):
        atomic_json(path, {'version': 1, 'session': {'turn': 2}})
    assert len(attempts) == 3
    assert json.loads(path.read_text())['session']['turn'] == 2
    assert list(tmp_path.glob('*.tmp')) == []


def test_run_memory_persistent_lock_keeps_previous_snapshot(tmp_path):
    path = tmp_path / 'run-memory.json'
    atomic_json(path, {'session': {'turn': 1}})
    with patch('backend.atomic_state.os.replace', side_effect=PermissionError('locked')), patch('backend.atomic_state.time.sleep'):
        with pytest.raises(PermissionError):
            atomic_json(path, {'session': {'turn': 2}})
    assert json.loads(path.read_text())['session']['turn'] == 1
    assert list(tmp_path.glob('*.tmp')) == []


def identity(profile, transport):
    return {'session_key': RUN + ':' + profile, 'profile': profile, 'model': profile,
            'base_url': 'https://example.invalid/v1', 'transport': transport, 'engine': 'heap-v1'}


def open_session(root, profile, transport):
    return load_heap_session(identity(profile, transport), root / (profile + '.heap.json'),
                             root / 'run-memory.json', RUN)


def calibration_events():
    # Same UI provenance and MCP result envelopes as the lab's 102 stage jogs.
    events = []
    for n in range(102):
        result = {'ok': True, 'position': {'X': n, 'Y': 2188, 'Z': 11038}}
        events.append({'type': 'mcp_tool_result', 'tool': 'calibration_stage_jog', 'via': 'calibration',
                       'provenance': {'actor': 'operator', 'source': 'calibration'},
                       'result': {'ok': True, 'result': {'content': [{'type': 'text', 'text': json.dumps(result)}],
                                                       'structuredContent': {'result': result}}}})
    return events


@pytest.mark.parametrize('initial', [False, True])
def test_calibration_results_never_enter_context_even_on_first_import(initial):
    events = calibration_events()
    original = deepcopy(events)
    session = HeapSession(identity('gpt', 'responses'))
    import_event_delta(session, events, 'responses', 'continue', initial=initial)
    assert session.entries == []
    assert session.event_cursor == len(events)
    assert events == original  # operator logs remain complete


@pytest.mark.parametrize('event', [
    {'tool': 'configure_microscope_imaging', 'via': 'calibration'},
    {'tool': 'move_stage', 'provenance': {'source': 'calibration'}},
    {'tool': 'calibration_stage_jog'},
    {'tool': 'set_stage_motion_params', 'result': {'provenance': {'source': 'calibration'}}},
])
def test_all_explicit_calibration_origins_are_excluded(event):
    session = HeapSession({})
    import_event_delta(session, [{'type': 'mcp_tool_result', **event}], 'responses', 'start', initial=True)
    assert session.entries == []


def test_manual_protocol_result_is_canonical_once_with_failure_and_extra_evidence():
    payload = {'ok': False, 'validation_results': {'6': False}, 'evidence_ref': 'failed-frame.jpg'}
    event = {'type': 'mcp_tool_result', 'tool': 'verify_droplets', 'via': 'ui',
             'result': {'ok': True, 'result': {'content': [
                 {'type': 'text', 'text': json.dumps(payload)}, {'type': 'text', 'text': 'Inspect the neck.'}],
                 'structuredContent': {'result': payload}}}}
    session = HeapSession({})
    import_event_delta(session, [event], 'responses', 'start', initial=True)
    evidence = imported_evidence(session.entries[0]['wire'])
    assert evidence['result']['validation_results'] == {'6': False}
    assert evidence['result']['_mcp_additional_content'] == [{'text': 'Inspect the neck.'}]
    assert 'structuredContent' not in json.dumps(evidence)
    import_event_delta(session, [event], 'responses', 'start')
    assert len(session.entries) == 1


def test_existing_raw_imports_are_cleaned_without_changing_native_results():
    session = HeapSession({})
    for event in calibration_events():
        session.add('history', text_wire('responses', 'IMPORTED_HISTORICAL_EVIDENCE:\n' + json.dumps(event)))
    session.add('tool_response', [{'type': 'function_call_output', 'call_id': 'c1', 'output': '{"verified":false}'}])
    native = deepcopy(session.entries[-1])
    clean_imported_history(session, lambda text: text_wire('responses', text))
    assert session.entries == [native]


def populate_compacted_gpt(root):
    session = open_session(root, 'gpt', 'responses')
    session.system = 'Initial protocol: incubate at 30C. Later corrections supersede this.'
    guide, _ = session.register('harness_guide', 'safety.md', 'Never replay a hardware action.')
    schema, _ = session.register('tool_schema', 'verify_droplets', {'name': 'verify_droplets', 'inputSchema': {'type': 'object'}})
    session.base = [guide, schema]
    session.checkpoint = 'User corrected temperature to 35C; extraction 6 executed at frame 171. Retired evidence: frame171.jpg.'
    session.epoch = 2
    session.event_cursor = 411
    session.add('user_message', text_wire('responses', 'Keep D6, do not reset.'), group='turn2')
    session.add('reasoning', [{'type': 'reasoning', 'encrypted_content': 'PRIVATE_PROVIDER_OPAQUE',
                             'summary': [{'text': 'Check the latest frame before moving.'}]}], group='turn2')
    session.add('tool_call', [{'type': 'function_call', 'call_id': 'c1', 'name': 'call_tool',
                             'arguments': '{"name":"verify_droplets","arguments":{"droplet_ids":[6]}}'}], group='turn2')
    session.add('tool_response', [{'type': 'function_call_output', 'call_id': 'c1',
                                 'output': '{"ok":true,"verified":null,"evidence_ref":"frame172.jpg"}'}], group='turn2', resource=schema)
    session.add('image', [{'role': 'user', 'content': [{'type': 'input_image', 'image_url': 'data:image/png;base64,AAAA'}]}], group='turn2')
    session.save()
    return session


def test_gpt_claude_gpt_uses_latest_run_memory_with_checkpoint_calls_images_and_resources():
    with TemporaryDirectory() as directory:
        root = Path(directory)
        gpt = populate_compacted_gpt(root)
        claude = open_session(root, 'claude', 'anthropic_messages')
        assert claude.checkpoint == gpt.checkpoint
        assert claude.epoch == 2 and claude.event_cursor == 411
        assert claude.resources == gpt.resources and claude.base == gpt.base
        serialized = json.dumps(claude.entries)
        assert 'PRIVATE_PROVIDER_OPAQUE' not in serialized
        assert 'Check the latest frame before moving.' in serialized
        assert '"tool_use_id": "c1"' in serialized and '"id": "c1"' in serialized
        assert 'frame172.jpg' in serialized and '"data": "AAAA"' in serialized
        claude.add('user_message', text_wire('anthropic_messages', 'New correction: leave D6 in quarantine.'))
        claude.event_cursor = 450
        claude.save()
        restored = open_session(root, 'gpt', 'responses')
        assert restored.event_cursor == 450  # not GPT's stale cursor 411
        assert 'leave D6 in quarantine' in json.dumps(restored.entries)
        assert '"call_id": "c1"' in json.dumps(restored.entries)
        assert restored.checkpoint == gpt.checkpoint
        assert restored.system == gpt.system
        assert len(list((root / 'handoffs').glob('*.heap.json'))) == 2
        assert any('PRIVATE_PROVIDER_OPAQUE' in p.read_text() for p in (root / 'handoffs').glob('*.heap.json'))


def test_upgrade_adopts_latest_profile_and_never_reimports_retired_log():
    with TemporaryDirectory() as directory:
        root = Path(directory)
        gpt = HeapSession(identity('gpt', 'responses'), root / 'gpt.heap.json')
        gpt.system, gpt.checkpoint, gpt.event_cursor, gpt.epoch = 'original', 'Important compacted evidence', 411, 2
        gpt.save()
        session = open_session(root, 'claude', 'anthropic_messages')
        assert session.checkpoint == 'Important compacted evidence'
        events = calibration_events() + [{'type': 'agent_prompt', 'prompt': 'obsolete task'}] * 309
        events.append({'type': 'agent_steer', 'prompt': 'Actual new correction'})
        import_event_delta(session, events, 'anthropic_messages', 'continue')
        assert 'Actual new correction' in json.dumps(session.entries)
        assert 'obsolete task' not in json.dumps(session.entries)
        assert 'calibration_stage_jog' not in json.dumps(session.entries)


def test_pending_hardware_call_blocks_every_model_and_does_not_overwrite_shared_state():
    with TemporaryDirectory() as directory:
        root = Path(directory)
        session = populate_compacted_gpt(root)
        session.pending = ['physical-action-c2']
        session.save()
        before = (root / 'run-memory.json').read_bytes()
        for profile, transport in [('gpt', 'responses'), ('claude', 'anthropic_messages')]:
            with pytest.raises(RuntimeError, match='unresolved tool calls'):
                open_session(root, profile, transport)
        assert (root / 'run-memory.json').read_bytes() == before


def test_wrong_run_and_unsupported_blocks_fail_without_discarding_memory():
    with TemporaryDirectory() as directory:
        root = Path(directory)
        populate_compacted_gpt(root)
        with pytest.raises(RuntimeError, match='different run'):
            load_heap_session(identity('claude', 'anthropic_messages'), root / 'claude.heap.json',
                              root / 'run-memory.json', 'another-run')
    with pytest.raises(ValueError, match='unsupported'):
        transcode_wire([{'role': 'assistant', 'content': [{'type': 'unknown_new_provider_block'}]}], 'responses')


@pytest.mark.parametrize('transport', ['responses', 'anthropic_messages', 'chat_completions'])
def test_signed_thinking_stays_off_destination_wire_and_preserves_plain_evidence(transport):
    wire = [{'role': 'assistant', 'content': [
        {'type': 'thinking', 'thinking': 'A failed check requires recovery.', 'signature': 'PRIVATE_SIGNATURE'},
        {'type': 'redacted_thinking', 'data': 'PRIVATE_REDACTED'},
        {'type': 'text', 'text': 'Frame 9 was not confirmed.'}]}]
    encoded = json.dumps(transcode_wire(wire, transport))
    assert 'PRIVATE_' not in encoded
    assert 'failed check requires recovery' in encoded
    assert 'Frame 9 was not confirmed' in encoded


@pytest.mark.parametrize('transport', ['anthropic_messages', 'chat_completions'])
def test_parallel_calls_remain_one_assistant_exchange_before_their_results(transport):
    session = HeapSession({})
    for call_id in ['c1', 'c2']:
        session.add('tool_call', [{'type': 'function_call', 'call_id': call_id,
                                 'name': 'read_state', 'arguments': '{}'}], group='t1r1')
    for call_id in ['c1', 'c2']:
        session.add('tool_response', [{'type': 'function_call_output', 'call_id': call_id,
                                     'output': '{}'}], group='t1r1')
    original = deepcopy(session.entries)
    entries = transcode_entries(session.entries, transport)
    wire = [item for entry in entries for item in entry['wire']]
    assert session.entries == original
    assert [e['entry_id'] for e in entries] == [e['entry_id'] for e in original]
    calls = wire[0]['tool_calls'] if transport == 'chat_completions' else wire[0]['content']
    assert [c['id'] for c in calls] == ['c1', 'c2']
    assert len(wire) == 3 and wire[1]['role'] != 'assistant'


def test_handoff_does_not_merge_resource_definitions_across_entry_boundaries():
    session = HeapSession({})
    session.add('history', text_wire('responses', 'User evidence'))
    session.add('harness_guide', text_wire('responses', 'GUIDE: extraction'), resource='guide1')
    entries = transcode_entries(session.entries, 'anthropic_messages')
    assert entries[1]['wire'][0]['content'][0]['text'] == 'GUIDE: extraction'


def test_chat_reasoning_does_not_interrupt_call_result_pair_on_claude_handoff():
    session = HeapSession({})
    session.add('assistant_message', [{'role': 'assistant', 'content': 'Checking.',
        'reasoning_content': 'Read before moving.', 'tool_calls': [
            {'id': 'c1', 'function': {'name': 'read_state', 'arguments': '{}'}}]}], group='t1r1')
    session.add('tool_response', [{'role': 'tool', 'tool_call_id': 'c1', 'content': '{}'}], group='t1r1')
    entries = transcode_entries(session.entries, 'anthropic_messages')
    wire = [item for entry in entries for item in entry['wire']]
    assert [item['role'] for item in wire] == ['assistant', 'user']
    assert wire[0]['content'][-1]['type'] == 'tool_use'
    assert wire[1]['content'][0]['type'] == 'tool_result'
    assert 'Read before moving.' in wire[0]['content'][0]['text']


@pytest.mark.asyncio
async def test_provider_model_switch_consumes_shared_checkpoint_and_new_external_events_once():
    with TemporaryDirectory() as directory:
        root = Path(directory)
        gpt = populate_compacted_gpt(root)
        events = [{'type': 'agent_prompt', 'prompt': 'obsolete'}] * 411
        events += calibration_events() + [{'type': 'agent_steer', 'prompt': 'Incubate at 35C, not 30C.'}]
        captures = []
        async def post(provider, payload, on_retry=None):
            captures.append(deepcopy(payload))
            return {'content': [{'type': 'text', 'text': 'Inspected; continuing from the preserved evidence.'}], 'usage': {}}
        provider = AiProvider(AiConfig(context_engine='heap', wire_api='anthropic_messages',
                             model='claude', active_profile='claude', api_key='test', base_url='https://example.invalid/v1'))
        with patch('backend.heap_provider.post_claude_stream', post):
            await provider.ask_with_tools('Continue', events, [], lambda *a: pytest.fail('No hardware calls allowed'),
                response_session_path=root / 'claude.json', response_session_key=RUN + ':claude',
                response_session_profile_id='claude', heap_run_memory_path=root / 'run-memory.json', heap_run_id=RUN,
                current_state_provider=lambda: {'PENDING_OBJECTIVE': {'status': 'request'}, 'CURRENT_STATE_ESSENTIAL': {'frame': 172}})
        wire = json.dumps(captures[0])
        assert gpt.checkpoint in wire.replace('\\n', '\n')
        assert 'obsolete' not in wire and 'calibration_stage_jog' not in wire
        assert 'Incubate at 35C, not 30C.' in wire
        assert 'frame172.jpg' in wire
        assert captures[0]['messages'][-1]['content'][0]['text'].startswith('CURRENT_STATE')
        saved = json.loads((root / 'run-memory.json').read_text())['session']
        assert saved['event_cursor'] == len(events)
        assert saved['checkpoint'] == gpt.checkpoint
