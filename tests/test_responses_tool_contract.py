"""Check the actual SSE/HTTP wire and HEAP state, without hardware or API keys."""
from copy import deepcopy
import json
from pathlib import Path

import httpx
import pytest

from backend.ai_provider import AiProvider, RetryableProviderStreamError, decode_response_event_stream
from backend.config import AiConfig
from backend.context_heap import HeapSession
from backend.responses_contract import ResponsesTranscriptError, project_response_items, validate_response_items

MODELS = ('gpt-5.6-sol', 'gpt-6-sol', 'gpt-6.1-sol')
TOOL = {'name': 'execution_status_summary', 'inputSchema': {'type': 'object'}}


def call(cid='c1', **extra):
    return {'type': 'function_call', 'id': 'fc_' + cid, 'call_id': cid,
            'name': TOOL['name'], 'arguments': '{}', **extra}


def history(model):
    return {'model': model, 'prompt_cache_key': 'fixture-session', 'instructions': 'Immutable contract',
            'tools': [{'type': 'function', 'name': TOOL['name'], 'parameters': {'type': 'object'}}], 'input': [
        {'role': 'developer', 'content': 'Immutable objective and instructions'},
        {'role': 'user', 'content': 'User constraint: preserve D6.'},
        {'type': 'reasoning', 'id': 'rs_old', 'encrypted_content': 'opaque_provider_state',
         'summary': [{'type': 'summary_text', 'text': 'Check the physical frame before moving.'}]},
        call(), {'type': 'function_call_output', 'call_id': 'c1', 'output':
                 json.dumps({'verified': None, 'ok': False, 'evidence': 'X' * 30000 + 'EXACT_FINAL_SENTINEL'})},
        {'role': 'user', 'content': [{'type': 'input_image', 'image_url': 'data:image/png;base64,AAAA'}]},
        {'role': 'developer', 'content': 'CURRENT_STATE\n{"position":[4,5]}'}]}


def sse(output=(), **extra):
    data = {'id': 'response_fixture', 'status': 'completed', 'output': list(output), 'usage': {}, **extra}
    return httpx.Response(200, headers={'content-type': 'text/event-stream'},
        text='data: ' + json.dumps({'type': 'response.completed', 'response': data}) + '\n\n')


@pytest.fixture
def mock_http(monkeypatch):
    client = httpx.AsyncClient
    def install(handler):
        monkeypatch.setattr('backend.ai_provider.httpx.AsyncClient',
                            lambda **kw: client(transport=httpx.MockTransport(handler), **kw))
    return install


@pytest.mark.asyncio
@pytest.mark.parametrize('model', MODELS)
@pytest.mark.parametrize('stream_error', [False, True])
async def test_matching_output_rejection_retries_identical_wire_once(model, stream_error, mock_http):
    received, notices = [], []
    def handle(request):
        received.append(json.loads(request.content))
        if len(received) == 1:
            error = {'type': 'invalid_request_error', 'message': 'No tool output found for function call c1.'}
            if stream_error:
                return httpx.Response(200, headers={'content-type': 'text/event-stream'},
                    text='data: ' + json.dumps({'type': 'response.failed', 'error': error}) + '\n\n')
            return httpx.Response(400, json={'error': error})
        return sse()
    async def notice(value): notices.append(value)
    mock_http(handle)
    provider = AiProvider(AiConfig(model=model, base_url='https://unit.invalid/v1', api_key='test'))
    payload = history(model)
    original = deepcopy(payload)
    result = await provider._post_response(payload, on_retry=notice)
    assert len(received) == 2 and received[0] == received[1]
    assert payload == original
    assert result['_harness_responses_history_recovery']['steps'] == ['unchanged']
    assert notices[-1]['reason'] == 'responses_history_rejected'


@pytest.mark.asyncio
@pytest.mark.parametrize('model', MODELS)
@pytest.mark.parametrize('mode', ['implicit', 'explicit'])
async def test_inline_recovery_preserves_all_results_reasoning_images_and_cache(model, mode, mock_http):
    received = []
    def handle(request):
        body = json.loads(request.content); received.append(body)
        if any(i.get('type') == 'function_call' and i.get('id') for i in body['input']):
            return httpx.Response(400, json={'error': {'type': 'invalid_request_error',
                'message': 'No tool output found for function call c1.'}})
        return sse()
    mock_http(handle)
    provider = AiProvider(AiConfig(model=model, base_url='https://unit.invalid/v1', api_key='test'))
    payload = history(model)
    if mode == 'explicit':
        payload['prompt_cache_options'] = {'mode': 'explicit', 'ttl': '30m'}
        payload['input'][0]['content'] = [{'type': 'input_text', 'text': 'Contract',
                                         'prompt_cache_breakpoint': {'mode': 'explicit'}}]
    original = deepcopy(payload)
    result = await provider._post_response(payload)
    assert len(received) == 3
    assert result['_harness_responses_history_recovery'] == {'steps': ['unchanged', 'inline'], 'mode': 'inline'}
    assert payload['input'] == project_response_items(original['input'], 'inline')[0]
    for key in ('model', 'instructions', 'tools', 'prompt_cache_key', 'prompt_cache_options'):
        assert payload.get(key) == original.get(key)
    assert payload['input'][2] == original['input'][2]  # opaque reasoning intact
    assert payload['input'][4:] == original['input'][4:]
    assert 'EXACT_FINAL_SENTINEL' in json.dumps(received[-1])


@pytest.mark.asyncio
@pytest.mark.parametrize('model', MODELS)
async def test_portable_recovery_keeps_exact_evidence_and_reasoning_summary(model, mock_http):
    received = []
    def handle(request):
        body = json.loads(request.content); received.append(body)
        if any(i.get('type') == 'reasoning' for i in body['input']):
            return httpx.Response(400, json={'error': {'type': 'bad_response_status_code', 'message':
                'upstream request failed: reason_code=upstream_response_rejected status=400 bad_response_status_code'}})
        return sse()
    mock_http(handle)
    provider = AiProvider(AiConfig(model=model, base_url='https://unit.invalid/v1', api_key='test'))
    payload = history(model); original = deepcopy(payload)
    result = await provider._post_response(payload)
    assert len(received) == 4
    assert result['_harness_responses_history_recovery']['steps'] == ['unchanged', 'inline', 'portable']
    assert payload['input'] == project_response_items(original['input'], 'portable')[0]
    assert payload['input'][4:] == original['input'][4:]
    assert 'Check the physical frame before moving.' in json.dumps(payload)
    assert 'EXACT_FINAL_SENTINEL' in json.dumps(payload)
    assert 'opaque_provider_state' not in json.dumps(payload)


@pytest.mark.asyncio
@pytest.mark.parametrize('model', MODELS)
async def test_recovery_is_bounded_and_unknown_or_unrelated_errors_are_not_retried(model, mock_http):
    for error, expected in (('No tool output found for function call c1.', 4),
                            ('No tool output found for function call invisible_call.', 1),
                            ('invalid tool schema', 1), ('invalid_api_key', 1)):
        received = []
        def handle(request):
            received.append(json.loads(request.content))
            return httpx.Response(400, json={'error': {'type': 'invalid_request_error', 'message': error}})
        mock_http(handle)
        provider = AiProvider(AiConfig(model=model, base_url='https://unit.invalid/v1', api_key='test'))
        with pytest.raises(RuntimeError): await provider._post_response(history(model))
        assert len(received) == expected


@pytest.mark.parametrize('fault', ['missing', 'orphan', 'duplicate_call', 'duplicate_output', 'backwards', 'no_id', 'no_name'])
def test_invalid_history_fails_before_any_request(fault):
    items = [call(), {'type': 'function_call_output', 'call_id': 'c1', 'output': '{"verified":false}'}]
    if fault == 'missing': items.pop()
    elif fault == 'orphan': items.pop(0)
    elif fault == 'duplicate_call': items.insert(1, deepcopy(items[0]))
    elif fault == 'duplicate_output': items.append(deepcopy(items[1]))
    elif fault == 'backwards': items.reverse()
    elif fault == 'no_id': items[0].pop('call_id')
    elif fault == 'no_name': items[0].pop('name')
    with pytest.raises(ResponsesTranscriptError): validate_response_items(items)


@pytest.mark.asyncio
async def test_missing_local_result_is_not_invented_or_sent(mock_http):
    def handle(request): raise AssertionError('Malformed transcript reached the network')
    mock_http(handle)
    provider = AiProvider(AiConfig(model='gpt-6.1-sol', base_url='https://unit.invalid/v1', api_key='test'))
    with pytest.raises(ResponsesTranscriptError, match='Missing'):
        await provider._post_response({'input': [call()]})


@pytest.mark.asyncio
@pytest.mark.parametrize('model', MODELS)
@pytest.mark.parametrize('failure', [RuntimeError, ValueError, TimeoutError])
async def test_dispatch_failure_answers_whole_batch_and_never_repeats_actions(model, failure, tmp_path):
    provider = AiProvider(AiConfig(model=model, base_url='https://unit.invalid/v1', api_key='test'))
    requests, executed = [], []
    async def post(payload, **kw):
        requests.append(deepcopy(payload))
        return {'output': [call('a'), call('b'), call('c')] if len(requests) == 1 else [], 'usage': {}}
    async def dispatch(name, args):
        executed.append(name)
        raise failure('connection lost after command submission')
    provider._post_response = post
    path = tmp_path / 'session.json'
    opts = {'response_session_path': path, 'response_session_key': 'batch', 'current_state_provider': lambda: {}}
    await provider.ask_with_tools('Inspect.', [], [TOOL], dispatch, **opts)
    saved = json.loads(path.with_suffix('.heap.json').read_bytes())
    assert saved['pending'] == [] and len(executed) == 1
    items = [item for entry in saved['entries'] for item in entry['wire']]
    validate_response_items(items)
    results = {i['call_id']: json.loads(i['output']) for i in items if i.get('type') == 'function_call_output'}
    assert results['a']['outcome_unknown'] is True and results['a']['automatic_retry_safe'] is False
    assert results['b']['not_executed'] is True and results['c']['not_executed'] is True
    await provider.ask_with_tools('Read saved evidence without retrying.', [], [TOOL], dispatch, **opts)
    assert len(executed) == 1
    assert 'connection lost after command submission' in json.dumps(requests[-1])


@pytest.mark.asyncio
@pytest.mark.parametrize('model', MODELS)
async def test_malformed_batch_never_dispatches_even_its_first_valid_call(model, tmp_path):
    provider = AiProvider(AiConfig(model=model, base_url='https://unit.invalid/v1', api_key='test'))
    async def post(payload, **kw): return {'output': [call('valid'), {'type': 'function_call', 'name': TOOL['name'], 'arguments': '{}'}]}
    async def dispatch(*args): raise AssertionError('A partially validated batch was executed')
    provider._post_response = post
    with pytest.raises(ResponsesTranscriptError):
        await provider.ask_with_tools('Inspect.', [], [TOOL], dispatch, response_session_path=tmp_path/'session.json')
    saved = json.loads((tmp_path/'session.heap.json').read_bytes())
    assert saved['pending'] == []
    assert not any(i.get('type') == 'function_call' for e in saved['entries'] for i in e['wire'])


@pytest.mark.asyncio
@pytest.mark.parametrize('fault', ['omitted', 'different_args'])
async def test_stream_cannot_silently_drop_or_change_an_emitted_call(fault):
    finished = call('streamed')
    output = [] if fault == 'omitted' else [call('streamed', arguments='{"changed":true}')]
    async def lines():
        yield 'data: ' + json.dumps({'type': 'response.output_item.done', 'item': finished})
        yield 'data: ' + json.dumps({'type': 'response.completed', 'response': {'status': 'completed', 'output': output}})
    with pytest.raises(RetryableProviderStreamError): await decode_response_event_stream(lines())


@pytest.mark.asyncio
@pytest.mark.parametrize('model', MODELS)
async def test_inline_mode_persists_after_restart_and_captures_actual_wire(model, tmp_path, mock_http):
    identity = {'session_key': 'saved', 'model': model, 'base_url': 'https://unit.invalid/v1',
                'profile': None, 'transport': 'responses', 'engine': 'heap-v1'}
    path = tmp_path/'session.json'; heap = HeapSession(identity, path.with_suffix('.heap.json'))
    heap.system = 'Immutable goal and Harness instructions.'
    heap.initial_tools = [TOOL]
    heap.add('reasoning', [history(model)['input'][2]])
    heap.add('tool_call', [call()])
    heap.add('tool_response', [history(model)['input'][4]])
    heap.save()
    native_before = deepcopy(heap.entries)
    received, captured = [], []
    def handle(request):
        body = json.loads(request.content); received.append(body)
        if any(i.get('type') == 'function_call' and i.get('id') for i in body['input']):
            return httpx.Response(400, json={'error': {'type': 'invalid_request_error',
                'message': 'No tool output found for function call c1.'}})
        return sse()
    async def capture(payload, metadata):
        captured.append((deepcopy(payload), deepcopy(metadata))); return {'fixture_capture': len(captured)}
    mock_http(handle)
    opts = {'response_session_path': path, 'response_session_key': 'saved',
            'current_state_provider': lambda: {}, 'on_context_capture': capture}
    for prompt in ('Inspect history.', 'Inspect again after restart.'):
        provider = AiProvider(AiConfig(model=model, base_url=identity['base_url'], api_key='test'))
        await provider.ask_with_tools(prompt, [], [], None, **opts)
    saved = json.loads(path.with_suffix('.heap.json').read_bytes())
    assert saved['responses_replay_mode'] == 'inline'
    assert saved['entries'][:3] == native_before  # native audit records untouched
    assert len(received) == 4  # native reject, unchanged reject, inline accepted, restart accepted
    assert captured[-1][0] == received[-1]
    assert captured[1][0] == received[2]
    assert captured[1][1]['responses_history_recovery']['mode'] == 'inline'
