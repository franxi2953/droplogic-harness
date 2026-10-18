"""Describe and compare the context actually submitted, without rewriting it.

The manifest is a sidecar: categories, hashes and estimates never enter prompts.
Provider-internal formatting is private, so these token counts are estimates.
"""
from __future__ import annotations

from copy import deepcopy
from functools import lru_cache
import hashlib
import json
import re
from typing import Any


REGION_LABELS = {
    'tools': 'TOOLS · Constant tools',
    'system': 'SYSTEM · Fixed at run start',
    'messages_heap': 'MESSAGES · Growing HEAP',
    'long_term_memory': 'LONG-TERM MEMORY · Editable scratchpad',
    'messages_suffix': 'MESSAGES · Temporary suffix',
}
CATEGORY_LABELS = {
    'tool_schema': 'Tool schema', 'tool_call': 'Tool call', 'tool_response': 'Tool response',
    'harness_instructions': 'Harness instructions', 'harness_guide': 'Harness guide',
    'harness_mode': 'Harness mode', 'configuration': 'Harness configuration',
    'objective': 'Active goal', 'checkpoint': 'Checkpoint', 'reasoning': 'Reasoning',
    'user_message': 'User message', 'assistant_message': 'Assistant message',
    'current_state': 'Current state', 'image': 'Image', 'history': 'Historical evidence',
    'memory': 'Long-term memory scratchpad', 'artifact': 'Evidence reference',
}


def compact_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), sort_keys=True, default=str)


@lru_cache(maxsize=1)
def tokenizer():
    try:
        import tiktoken
        return tiktoken.get_encoding('o200k_base')
    except ImportError:
        return None


def token_estimate(value: Any) -> int:
    text = value if isinstance(value, str) else compact_json(value)
    enc = tokenizer()
    return len(enc.encode(text, disallowed_special=())) if enc else (len(text) + 3) // 4


def without_cache_controls(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: without_cache_controls(v) for k, v in value.items()
                if k not in {'cache_control', 'prompt_cache_breakpoint'}}
    if isinstance(value, list):
        return [without_cache_controls(v) for v in value]
    return value


def category(value: Any, role: str = '', tool: str = '') -> str:
    if role == 'tool':
        return 'tool_schema' if tool in {'search_tools', 'inspect_tool'} else 'tool_response'
    if isinstance(value, dict):
        kind = value.get('type')
        if kind in {'function_call', 'tool_call', 'tool_use', 'tool_search_call'}:
            return 'tool_call'
        if kind in {'tool_search_output', 'additional_tools', 'tool_reference'}:
            return 'tool_schema'
        if kind in {'function_call_output', 'tool_result'} or role == 'tool':
            return 'tool_schema' if tool in {'search_tools', 'inspect_tool'} else 'tool_response'
        if kind in {'reasoning', 'thinking', 'redacted_thinking'}:
            return 'reasoning'
        if kind in {'image', 'input_image', 'image_url'}:
            return 'image'
        text = value.get('text', '')
    else:
        text = str(value or '')
    prefix = str(text).strip()
    if prefix.startswith('TOOL_SCHEMA:'):
        return 'tool_schema'
    if prefix.startswith('CURRENT_STATE'):
        return 'current_state'
    if prefix.startswith(('CURRENT_OPERATING_GUIDES', 'HARNESS_GUIDE', '# Turn-Scoped', '# Harness guide')):
        return 'harness_guide'
    if prefix.startswith('### Harness guide'):
        return 'harness_guide'
    if prefix.startswith('### Harness mode'):
        return 'harness_mode'
    if prefix.startswith('### Harness configuration'):
        return 'configuration'
    if prefix.startswith(('CONTEXT_CHECKPOINT', 'HEAP_CHECKPOINT')):
        return 'checkpoint'
    if prefix.startswith('HISTORICAL_TIMELINE'):
        return 'history'
    if prefix.startswith('LONG_TERM_MEMORY'):
        return 'memory'
    if prefix.startswith(('ACTIVE_GOAL', 'INITIAL_OBJECTIVE')):
        return 'objective'
    if re.match(r'###\s+(?:\S*/)?(?:agent-guide|harness-guide)', prefix):
        return 'harness_guide'
    if re.match(r'###\s+(?:\S*/)?(?:cockpit-mode|harness-mode)', prefix):
        return 'harness_mode'
    if re.match(r'###\s+\S*\.json\b', prefix):
        return 'configuration'
    if role in {'system', 'developer'}:
        return 'harness_instructions'
    return 'assistant_message' if role == 'assistant' else 'user_message'


def build_context_stack(payload: dict[str, Any], previous: dict[str, Any] | None = None,
                        hints: dict[str, Any] | None = None) -> dict[str, Any]:
    """Manifest in provider order; ``path``/``span`` resolve exact saved content.

    Hints from a typed HEAP override semantic inference, never content or order.
    Existing captures can therefore be inspected honestly before HEAP activation.
    """
    entries: list[dict[str, Any]] = []
    hints = hints or {}
    call_names: dict[str, str] = {}

    def add(value: Any, path: list[Any], region: str, role: str = '',
            header: dict[str, Any] | None = None, span: list[int] | None = None,
            forced: str | None = None):
        clean = without_cache_controls(value)
        call_id = (clean.get('call_id') or clean.get('tool_use_id')) if isinstance(clean, dict) else (header or {}).get('tool_call_id')
        kind = forced or category(clean, role, call_names.get(str(call_id or ''), ''))
        hint = hints.get('/'.join(map(str, path)), {})
        kind = hint.get('category', kind)
        region = hint.get('region', region)
        if kind == 'current_state':
            region = 'messages_suffix'
        elif kind == 'memory':
            region = 'long_term_memory'
        identity = compact_json({'role': role, 'header': without_cache_controls(header or {}), 'content': clean})
        name = (clean.get('name') or clean.get('function', {}).get('name')) if isinstance(clean, dict) else None
        if kind == 'tool_response' and isinstance(clean, dict):
            name = call_names.get(str(clean.get('call_id') or clean.get('tool_use_id') or ''), '')
        text = clean if isinstance(clean, str) else str(clean.get('text') or '') if isinstance(clean, dict) else ''
        if not name and kind in {'tool_schema', 'harness_guide'}:
            resource_header = re.match(r'^(?:TOOL_SCHEMA|HARNESS_GUIDE):\s*([^\n]+)', text.strip())
            if resource_header:
                name = resource_header[1].strip()
        label = hint.get('label') or (f'{CATEGORY_LABELS.get(kind, kind)} · {name}' if name else CATEGORY_LABELS.get(kind, kind))
        if text.startswith('### '):
            # Human labels use Harness names; the detail panel preserves the real source.
            filename = text.splitlines()[0].removeprefix('### ').strip()
            if kind in {'harness_guide', 'harness_mode', 'configuration'}:
                label = CATEGORY_LABELS[kind]
            else:
                label += ' · ' + filename
        cost = 1600 if kind == 'image' else token_estimate({'header': header or {}, 'content': clean})
        entries.append({'index': len(entries), 'path': path, 'span': span, 'region': region,
                        'category': kind, 'label': label, 'hash': hashlib.sha256(identity.encode()).hexdigest(),
                        'tokens': cost, 'bytes': len(compact_json(value).encode()),
                        'token_method': 'media_estimate' if kind == 'image' else
                            'o200k_base_serialization_estimate' if tokenizer() else 'chars_estimate',
                        **{k: hint[k] for k in ('entry_id', 'version', 'call_id', 'score') if k in hint}})

    def text_blocks(text: str, path: list[Any], region: str, role: str = '', header=None):
        # Split existing instruction sources for exploration without changing any bytes.
        starts = [0, *[m.start() for m in re.finditer(
            r'(?m)^###\s+(?:\S+\.(?:md|json)\b|Harness (?:guide|mode|configuration)\b)'
            r'|^INITIAL_OBJECTIVE\b|^ACTIVE_GOAL(?:\s|\()', text
        ) if m.start()]]
        for i, start in enumerate(starts):
            end = starts[i+1] if i+1 < len(starts) else len(text)
            add(text[start:end], path, region, role, header, [start, end])

    for i, tool in enumerate(payload.get('tools') or []):
        add(tool, ['tools', i], 'tools', forced='tool_schema')
    if payload.get('instructions') is not None:
        text_blocks(str(payload['instructions']), ['instructions'], 'system', 'developer')
    system = payload.get('system')
    if isinstance(system, str):
        text_blocks(system, ['system'], 'system', 'system')
    elif isinstance(system, list):
        for i, block in enumerate(system):
            if block.get('type') == 'text':
                text_blocks(block.get('text', ''), ['system', i, 'text'], 'system', 'system')
            else:
                add(block, ['system', i], 'system', 'system')
    key = 'input' if isinstance(payload.get('input'), list) else 'messages'
    initial_system = True
    suffix = False
    for i, item in enumerate(payload.get(key) or []):
        if not isinstance(item, dict):
            add(item, [key, i], 'messages_heap')
            continue
        role = str(item.get('role') or '')
        kind = item.get('type')
        if kind in {'function_call', 'tool_call', 'tool_search_call'}:
            call_names[str(item.get('call_id') or item.get('id') or '')] = str(item.get('name') or 'search_tools')
        for block in item.get('content', []) if isinstance(item.get('content'), list) else []:
            if isinstance(block, dict) and block.get('type') == 'tool_use':
                call_names[str(block.get('id') or '')] = str(block.get('name') or '')
        for call in item.get('tool_calls', []) or []:
            call_names[str(call.get('id') or '')] = str(call.get('function', {}).get('name') or '')
        region = 'system' if initial_system and role in {'system', 'developer'} else 'messages_heap'
        if role not in {'system', 'developer'}:
            initial_system = False
        content = item.get('content')
        header = {k: v for k, v in item.items() if k not in {'content', 'tool_calls', 'reasoning_content', 'reasoning', 'thinking'}}
        for field in ('reasoning_content', 'reasoning', 'thinking'):
            if item.get(field):
                add(item[field], [key, i, field], region, role, header, forced='reasoning')
        if isinstance(content, str):
            if category(content, role) == 'current_state':
                suffix = True
            text_blocks(content, [key, i, 'content'], 'messages_suffix' if suffix else region, role, header)
        elif isinstance(content, list):
            for j, block in enumerate(content):
                if category(block, role) == 'current_state':
                    suffix = True
                if region == 'system' and block.get('type') in {'text', 'input_text'}:
                    text_blocks(block.get('text', ''), [key, i, 'content', j, 'text'], region, role, header)
                else:
                    add(block, [key, i, 'content', j], 'messages_suffix' if suffix else region, role, header)
        else:
            add(item, [key, i], 'messages_suffix' if suffix else region, role)
        for j, call in enumerate(item.get('tool_calls') or []):
            add(call, [key, i, 'tool_calls', j], region, role, header, forced='tool_call')
    settings = {k: payload[k] for k in ('model', 'reasoning', 'reasoning_effort', 'thinking', 'output_config', 'text', 'parallel_tool_calls',
                                       'tool_choice', 'chat_template_kwargs') if k in payload}
    settings_hash = hashlib.sha256(compact_json(settings).encode()).hexdigest()
    shared = 0
    reason = 'no_previous_capture'
    if previous:
        reason = 'settings_changed' if previous.get('settings_hash') != settings_hash else 'content_changed'
        if previous.get('settings_hash') == settings_hash:
            for current, old in zip(entries, previous.get('entries', [])):
                if current['hash'] != old['hash']:
                    break
                shared += 1
            if shared == len(entries):
                reason = 'identical_context'
    total = sum(entry['tokens'] for entry in entries)
    prefix = sum(entry['tokens'] for entry in entries[:shared])
    for entry in entries:
        entry['unchanged'] = bool(previous) and entry['index'] < shared
    return {'version': 1, 'settings_hash': settings_hash, 'entries': entries,
            'regions': REGION_LABELS, 'total_tokens_estimate': total,
            'token_method': 'provider_serialization_estimate',
            'prefix': {'available': previous is not None, 'entries': shared, 'tokens_estimate': prefix,
                       'fraction': prefix/total if total else 0, 'reason': reason,
                       'first_changed_index': shared if shared < len(entries) else None}}


def resolve_entry(payload: dict[str, Any], entry: dict[str, Any]) -> Any:
    value: Any = payload
    for part in entry['path']:
        value = value[part]
    if entry.get('span') is not None:
        a, b = entry['span']
        return value[a:b]
    return deepcopy(value)
