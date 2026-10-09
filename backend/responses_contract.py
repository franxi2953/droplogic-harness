"""Validate native tool causality and recover rejected replays without actions."""
from __future__ import annotations

from copy import deepcopy
import re


class ResponsesTranscriptError(ValueError):
    """Local history is malformed; never send it or manufacture a result."""


def validate_response_items(items, *, require_outputs=True, allow_external_outputs=False):
    if not isinstance(items, list):
        return  # Responses also accepts a plain-text input.
    calls, outputs, item_ids = {}, set(), set()
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        item_id = item.get('id')
        if item_id:
            if item_id in item_ids:
                raise ResponsesTranscriptError(f'Duplicate Responses item ID: {item_id}')
            item_ids.add(item_id)
        kind = item.get('type')
        if kind not in {'function_call', 'tool_call', 'function_call_output'}:
            continue
        call_id = item.get('call_id')
        if not isinstance(call_id, str) or not call_id:
            raise ResponsesTranscriptError(f'Responses {kind} at input {index} has no call_id')
        if kind != 'function_call_output':
            if call_id in calls:
                raise ResponsesTranscriptError(f'Duplicate Responses function call: {call_id}')
            if not item.get('name') or 'arguments' not in item:
                raise ResponsesTranscriptError(f'Malformed Responses function call: {call_id}')
            calls[call_id] = index
        else:
            if call_id in outputs:
                raise ResponsesTranscriptError(f'Duplicate Responses tool output: {call_id}')
            if call_id not in calls and not allow_external_outputs:
                raise ResponsesTranscriptError(f'Tool output precedes or has no function call: {call_id}')
            if 'output' not in item or item['output'] is None:
                raise ResponsesTranscriptError(f'Responses tool output has no output value: {call_id}')
            outputs.add(call_id)
    if require_outputs and calls.keys() - outputs:
        raise ResponsesTranscriptError('Missing Responses tool outputs: ' + ', '.join(sorted(calls.keys() - outputs)))


def project_response_items(items, mode):
    """Keep every call/result/body; portable mode only removes opaque state.

    Item IDs are provider storage references. call_id is the causal identity
    and is always retained. Original native records remain in the saved HEAP.
    """
    projected, index_map = [], {}
    for index, original in enumerate(items):
        item = deepcopy(original)
        if mode == 'portable' and item.get('type') == 'reasoning':
            summary = '\n'.join(part['text'] for part in item.get('summary') or [] if part.get('text'))
            if not summary:
                continue
            item = {'role': 'assistant', 'content': [{'type': 'output_text',
                'text': 'PREVIOUS_MODEL_REASONING (historical, not confirmed observations):\n' + summary}]}
        elif mode in {'inline', 'portable'} and item.get('type') in {'function_call', 'tool_call', 'function_call_output', 'message'}:
            item.pop('id', None)
        index_map[index] = len(projected)
        projected.append(item)
    return projected, index_map


def remap_response_hints(hints, index_map):
    remapped = {}
    for path, hint in hints.items():
        parts = path.split('/')
        if len(parts) > 1 and parts[0] == 'input' and parts[1].isdigit():
            old = int(parts[1])
            if old not in index_map:
                continue
            parts[1] = str(index_map[old])
        remapped['/'.join(parts)] = hint
    return remapped


def history_rejection(error):
    text = str(error).lower()
    return ('no tool output found for function call' in text or 'tool_output_missing' in text
            or 'invalid_encrypted_content' in text
            or ('reason_code=upstream_response_rejected' in text and 'status=400' in text
                and 'bad_response_status_code' in text))


async def post_with_history_recovery(payload, post, on_retry=None):
    """Retry inference only, at most once unchanged and once per replay mode."""
    external = bool(payload.get('previous_response_id') or payload.get('conversation'))
    validate_response_items(payload.get('input'), allow_external_outputs=external)
    source = deepcopy(payload.get('input'))
    recoveries, index_map = [], {i: i for i in range(len(source))} if isinstance(source, list) else {}
    mode = None
    plans = iter(('unchanged', 'inline', 'portable'))
    while True:
        try:
            data = await post(payload)
            # Validate the complete batch before the Harness can dispatch any of it.
            validate_response_items(data.get('output'), require_outputs=False)
            if recoveries:
                data['_harness_responses_history_recovery'] = {'steps': recoveries, 'mode': mode or 'native'}
                data['_harness_responses_index_map'] = index_map
            return data
        except ResponsesTranscriptError:
            raise
        except RuntimeError as exc:
            if external or not history_rejection(exc) or not isinstance(source, list):
                raise
            # A provider contradiction is recoverable only with actual complete
            # tool evidence. A real omission must remain a local validation error.
            if not any(i.get('type') in {'function_call', 'tool_call'} for i in source):
                raise
            missing = re.search(r'no tool output found for function call\s+([\w-]+)', str(exc), re.I)
            if missing and not any(i.get('type') == 'function_call_output' and i.get('call_id') == missing.group(1) for i in source):
                raise
            for plan in plans:
                if plan == 'unchanged':
                    break
                candidate, candidate_map = project_response_items(source, plan)
                if candidate != payload['input']:
                    payload['input'] = candidate
                    index_map = candidate_map
                    mode = plan
                    break
            else:
                raise
            recoveries.append(plan)
            if on_retry:
                await on_retry({'reason': 'responses_history_rejected', 'history_replay_mode': plan,
                    'attempt': len(recoveries), 'delay_seconds': 0,
                    'message': 'Retrying inference with recorded tool evidence; no tools are re-executed.'})


def validate_streamed_calls(observed, response):
    """A terminal stream object must not lose calls emitted earlier in SSE."""
    calls = {item.get('call_id'): item for item in response.get('output') or []
             if item.get('type') in {'function_call', 'tool_call'}}
    for item, finished in observed:
        final = calls.get(item.get('call_id'))
        if final is None or final.get('name') != item.get('name'):
            raise ResponsesTranscriptError('Responses terminal event omitted or changed a streamed function call')
        if finished and final.get('arguments') != item.get('arguments'):
            raise ResponsesTranscriptError('Responses terminal event changed streamed function arguments')
