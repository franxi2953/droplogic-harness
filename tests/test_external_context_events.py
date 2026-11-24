"""Supervisor observations are audit-only; operator evidence remains causal."""
from copy import deepcopy
import json
from unittest.mock import AsyncMock

import pytest

from backend.context_events import clean_imported_history, imported_evidence, tool_context_audience
from backend.context_heap import HeapSession
from backend.heap_provider import import_event_delta, text_wire


@pytest.mark.parametrize('transport', ['responses', 'anthropic_messages', 'chat_completions'])
@pytest.mark.parametrize('initial', [False, True])
def test_supervision_never_enters_heap_but_log_and_cursor_remain_complete(transport, initial):
    events = [
        {'t': 1, 'type': 'mcp_tool_call', 'tool': 'execution_status_summary',
         'arguments': {}, 'context_audience': 'audit', 'via': 'dashboard_user'},
        {'t': 2, 'type': 'mcp_tool_result', 'call_event_id': 1, 'tool': 'execution_status_summary',
         'ok': True, 'result': {'executor': {'is_executing': False}}},
        {'t': 3, 'type': 'mcp_tool_result', 'tool': 'matrix_summary', 'context_audience': 'audit',
         'ok': False, 'error': 'Observer could not read the matrix'},
        {'t': 4, 'type': 'agent_prompt', 'prompt': 'Current request'},
    ]
    original = deepcopy(events)
    session = HeapSession({})
    import_event_delta(session, events, transport, 'Current request', initial=initial)
    assert session.entries == []
    assert session.event_cursor == len(events)
    assert events == original
    events.append({'t': 5, 'type': 'agent_steer', 'prompt': 'Keep droplet 6 intact'})
    import_event_delta(session, events, transport, 'Current request')
    assert imported_evidence(session.entries[0]['wire'])['prompt'] == 'Keep droplet 6 intact'


def test_manual_action_retains_arguments_failure_and_exact_log_reference_once():
    events = [
        {'t': 1, 'type': 'mcp_tool_call', 'tool': 'verify_droplets',
         'arguments': {'droplet_ids': [6]}, 'via': 'dashboard_user'},
        {'t': 2, 'type': 'mcp_tool_result', 'tool': 'verify_droplets', 'via': 'dashboard_user',
         'call_event_id': 1, 'ok': False,
         'result': {'validation_results': {'6': False}, 'image_artifacts': [{'path': 'frame.jpg'}]},
         'model_output_chars': 99999, 'estimated_model_output_tokens': 25000,
         'run_id': 'current-run', 'ts': 'redundant timestamp', 'dashboard_timing': {'seconds': 10}},
    ]
    session = HeapSession({})
    import_event_delta(session, events, 'responses', 'continue')
    evidence = imported_evidence(session.entries[0]['wire'])
    assert evidence['arguments'] == {'droplet_ids': [6]}
    assert evidence['ok'] is False
    assert evidence['result']['validation_results'] == {'6': False}
    assert evidence['result']['image_artifacts'][0]['path'] == 'frame.jpg'
    assert evidence['evidence_ref'] == {'path': 'events.jsonl', 'event_type': 'mcp_tool_result', 'call_event_id': 1}
    assert not {'model_output_chars', 'estimated_model_output_tokens', 'run_id', 'ts', 'dashboard_timing'} & evidence.keys()
    before = deepcopy(session.entries)
    import_event_delta(session, events, 'responses', 'continue')
    clean_imported_history(session, lambda text: text_wire('responses', text))
    assert session.entries == before


def test_external_status_uses_native_reduction_without_recompacting_saved_history():
    payload = {'executor': {'is_executing': False, 'current_frame': 21, 'frames_executed': 22},
               'system': {'loaded': True, 'host_platform': {'verbose': 'x' * 20000}},
               'updated_at': 12345,
               '_mcp_additional_content': [{'text': 'Operator observed a failed movement.'}]}
    event = {'type': 'mcp_tool_result', 't': 2, 'tool': 'execution_status_summary',
             'call_event_id': 1, 'via': 'dashboard_user', 'ok': True, 'result': payload}
    session = HeapSession({})
    import_event_delta(session, [event], 'chat_completions', 'continue')
    evidence = imported_evidence(session.entries[0]['wire'])
    assert 'host_platform' not in evidence['result'].get('system', {})
    assert evidence['result']['executor']['current_frame'] == 21
    assert evidence['result']['_mcp_additional_content'] == payload['_mcp_additional_content']
    before = deepcopy(session.entries)
    for _ in range(3):
        clean_imported_history(session, lambda text: text_wire('chat_completions', text))
    assert session.entries == before
    assert len(str(evidence)) < 1500


def test_new_goal_events_are_delivered_without_reimporting_native_tool_results():
    session = HeapSession({})
    events = [{'type': 'mcp_tool_result', 'via': 'agent', 'result': {'already': 'native'}},
              {'type': 'goal_paused', 'objective': 'Retain the current matrix'},
              {'type': 'goal_resumed', 'objective': 'Retain the current matrix'},
              {'type': 'goal_completed', 'evidence': 'Execution verified'}]
    import_event_delta(session, events, 'responses', 'continue')
    assert [imported_evidence(e['wire'])['type'] for e in session.entries] == [
        'goal_paused', 'goal_resumed', 'goal_completed']


@pytest.mark.parametrize('invalid', [None, '', 'supervisor', [], {}])
def test_unknown_context_audience_fails_before_dispatch(invalid):
    with pytest.raises(ValueError, match='context_audience'):
        tool_context_audience(invalid)


@pytest.mark.asyncio
@pytest.mark.parametrize('audience', ['model', 'audit'])
@pytest.mark.parametrize('fails', [False, True])
async def test_websocket_records_audience_on_call_and_success_or_error(audience, fails):
    from backend.server import CockpitApp
    app = object.__new__(CockpitApp)
    recorded, sent = [], []

    class Socket:
        async def send(self, raw):
            sent.append(json.loads(raw))

    async def record(kind, **fields):
        event = {'type': kind, 't': len(recorded) + 1, **fields}
        recorded.append(event)
        return event

    async def identity(_tool, result, **_kwargs):
        return result

    app.record = record
    app.ensure_mcp_started_for_tool = AsyncMock(return_value=False)
    app.mcp_health_guard_result = AsyncMock(return_value=None)
    app._call_mcp_timed_with_initialization_progress = AsyncMock(
        side_effect=RuntimeError('Observation unavailable') if fails else None,
        return_value=({'ok': True, 'loaded': True}, {}))
    app.track_mcp_operation = identity
    app.prepare_visual_tool_result_for_model = lambda _tool, _args, result, **_kw: (result, result, [])
    app.dashboard_user_tool_timeout_seconds = lambda *_: 10
    app.dashboard_tool_timing = lambda **_: {}
    app.maybe_start_melting_curve_monitor = lambda *_, **_kw: None
    app.safe_send = AsyncMock()
    app.status = lambda: {}
    await app.handle_message(Socket(), {'type': 'mcp_tool', 'tool': 'runtime_status',
                                       'context_audience': audience})
    assert [e['type'] for e in recorded] == ['mcp_tool_call', 'mcp_tool_result']
    assert all(e['context_audience'] == audience for e in recorded)
    assert recorded[-1]['ok'] is not fails
    assert sent[-1]['type'] == 'tool_result'
