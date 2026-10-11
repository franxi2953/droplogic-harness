"""One authoritative run memory with deterministic provider format conversion.

The shared file stores the latest native HEAP, including pending calls. Profile
files and handoff archives preserve provider-specific history for inspection.
Changing models converts the retained history; it never replays the event log.
"""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import uuid

from .context_heap import HeapSession, resource_hash

FIELDS = ('entries', 'resources', 'base', 'pending', 'system',
          'system_base_token_limit', 'system_goal_tokens', 'system_token_limit',
          'initial_tools', 'epoch', 'turn', 'sequence', 'checkpoint',
          'previous_stack', 'event_cursor', 'responses_replay_mode')


def atomic_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        temp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def _records(wire):
    """Decode native messages into semantic records, without opaque state."""
    records = []
    for item in wire:
        kind, role = item.get('type'), item.get('role', 'user')
        if kind == 'function_call':
            records.append({'kind': 'call', 'id': item['call_id'], 'name': item['name'], 'args': item['arguments']})
            continue
        if kind == 'function_call_output' or role == 'tool':
            records.append({'kind': 'result', 'id': item.get('call_id') or item['tool_call_id'],
                            'content': item.get('output') if kind == 'function_call_output' else item.get('content', '')})
            continue
        if kind == 'reasoning':
            text = '\n'.join(b['text'] for b in item.get('summary', []) if b.get('text'))
            if text:
                records.append({'kind': 'reasoning', 'role': 'assistant', 'text': text})
            continue  # encrypted_content stays only in the archived native HEAP
        for key in ('reasoning_content', 'reasoning', 'thinking'):
            if item.get(key):
                if not isinstance(item[key], str):
                    raise ValueError('Cannot transfer unsupported reasoning field: ' + key)
                records.append({'kind': 'reasoning', 'role': 'assistant', 'text': item[key]})
        content = item.get('content')
        if isinstance(content, str):
            if content:
                records.append({'kind': 'text', 'role': role, 'text': content})
        elif isinstance(content, list):
            for block in content:
                bkind = block.get('type')
                if bkind in {'text', 'input_text', 'output_text'}:
                    records.append({'kind': 'text', 'role': role, 'text': block['text']})
                elif bkind == 'tool_use':
                    records.append({'kind': 'call', 'id': block['id'], 'name': block['name'], 'args': block['input']})
                elif bkind == 'tool_result':
                    records.append({'kind': 'result', 'id': block['tool_use_id'],
                                    'content': block.get('content', ''), 'error': bool(block.get('is_error'))})
                elif bkind == 'thinking':
                    if block.get('thinking'):
                        records.append({'kind': 'reasoning', 'role': 'assistant', 'text': block['thinking']})
                elif bkind == 'redacted_thinking':
                    continue  # signatures and redacted_thinking cannot cross providers
                elif bkind in {'image', 'input_image', 'image_url'}:
                    if bkind == 'image':
                        source = block['source']
                        url = ('data:' + source['media_type'] + ';base64,' + source['data']) if source['type'] == 'base64' else source['url']
                    else:
                        url = block['image_url']
                        if isinstance(url, dict):
                            url = url['url']
                    records.append({'kind': 'image', 'role': role, 'url': url})
                else:
                    raise ValueError('Cannot transfer unsupported history block: ' + str(bkind))
        elif content is not None:
            raise ValueError('Cannot transfer malformed history content.')
        for call in item.get('tool_calls', []):
            records.append({'kind': 'call', 'id': call['id'], 'name': call['function']['name'],
                            'args': call['function']['arguments']})
        if content is None and kind not in {'message', None}:
            raise ValueError('Cannot transfer unsupported history item: ' + str(kind))
    return records


def transcode_wire(wire, transport):
    """Retain calls/results/IDs and multimodal evidence in the destination wire."""
    out = []
    for r in _records(wire):
        kind = r['kind']
        if kind == 'call':
            args = r['args'] if isinstance(r['args'], str) else json.dumps(r['args'], ensure_ascii=False)
            if transport == 'responses':
                out.append({'type': 'function_call', 'call_id': r['id'], 'name': r['name'], 'arguments': args})
            elif transport == 'anthropic_messages':
                out.append({'role': 'assistant', 'content': [{'type': 'tool_use', 'id': r['id'],
                            'name': r['name'], 'input': json.loads(args)}]})
            else:
                out.append({'role': 'assistant', 'content': '', 'tool_calls': [{'id': r['id'], 'type': 'function',
                            'function': {'name': r['name'], 'arguments': args}}]})
        elif kind == 'result':
            content = r['content']
            if not isinstance(content, str):
                # Native tool outputs in the HEAP are normally JSON strings.
                # Preserve text/image result blocks without losing their data.
                content = json.dumps(content, ensure_ascii=False)
            if transport == 'responses':
                out.append({'type': 'function_call_output', 'call_id': r['id'], 'output': content})
            elif transport == 'anthropic_messages':
                out.append({'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': r['id'],
                            'content': content, 'is_error': r.get('error', False)}]})
            else:
                out.append({'role': 'tool', 'tool_call_id': r['id'], 'content': content})
        else:
            role = r.get('role', 'user')
            if kind == 'image':
                url = r['url']
                if transport == 'anthropic_messages':
                    if url.startswith('data:'):
                        header, data = url.split(',', 1)
                        source = {'type': 'base64', 'media_type': header[5:].split(';')[0], 'data': data}
                    else:
                        source = {'type': 'url', 'url': url}
                    block = {'type': 'image', 'source': source}
                elif transport == 'responses':
                    block = {'type': 'input_image', 'image_url': url}
                else:
                    block = {'type': 'image_url', 'image_url': {'url': url}}
            else:
                text = r['text']
                if kind == 'reasoning':
                    text = 'PREVIOUS_MODEL_REASONING (historical, not confirmed observations):\n' + text
                if transport == 'chat_completions':
                    out.append({'role': role, 'content': text})
                    continue
                block = {'type': 'text' if transport == 'anthropic_messages' else
                         'output_text' if role == 'assistant' else 'input_text', 'text': text}
            out.append({'role': role, 'content': [block]})
    return out


def transcode_entries(entries, transport):
    """Keep native entry metadata while grouping destination message blocks.

    Responses stores parallel calls as separate items/entries. Messages APIs
    need their calls together before any tool result, particularly Chat.
    """
    converted = deepcopy(entries)
    prior = None
    prior_entry = None
    for entry in converted:
        normalized = []
        for item in transcode_wire(entry['wire'], transport):
            role = item.get('role')
            same_exchange = (prior_entry is entry or
                             role == 'assistant' and entry.get('group') and
                             entry.get('group') == prior_entry.get('group')) if prior_entry is not None else False
            merge = (prior is not None and same_exchange and role == prior.get('role') and
                     (transport == 'anthropic_messages' or
                      transport == 'chat_completions' and role == 'assistant'))
            if merge:
                if transport == 'anthropic_messages':
                    prior['content'].extend(item['content'])
                else:
                    if item.get('content'):
                        prior['content'] = (prior.get('content') or '') + item['content']
                    if item.get('tool_calls'):
                        prior.setdefault('tool_calls', []).extend(item['tool_calls'])
            else:
                normalized.append(item)
                prior = item
                prior_entry = entry
        entry['wire'] = normalized
    return converted


def redact_provider_opaque(wire, transport, *, return_mapping=False):
    """Build curated wire history without provider-only reasoning attestations.

    Native HEAP entries remain untouched for audit/recovery. The request-facing
    history is portable evidence: Anthropic thinking blocks become ordinary
    historical text, while OpenAI Responses reasoning items retain only their
    readable summaries. Tool calls and results keep their causal structure.
    """
    if not isinstance(wire, list):
        return wire
    output = []
    mapping = {}
    for original_index, original in enumerate(wire):
        if not isinstance(original, dict):
            mapping[original_index] = len(output)
            output.append(deepcopy(original))
            continue
        item = deepcopy(original)
        kind = item.get('type')
        if transport == 'responses' and kind == 'reasoning':
            summary = '\n'.join(
                str(part.get('text') or '')
                for part in item.get('summary') or []
                if isinstance(part, dict) and part.get('text')
            ).strip()
            if summary:
                mapping[original_index] = len(output)
                output.append({
                    'role': 'assistant',
                    'content': [{'type': 'output_text',
                                 'text': 'PREVIOUS_MODEL_REASONING (historical, not confirmed observations):\n' + summary}],
                })
            continue
        if transport == 'anthropic_messages' and isinstance(item.get('content'), list):
            blocks = []
            for block in item['content']:
                if not isinstance(block, dict):
                    continue
                block_type = block.get('type')
                if block_type == 'thinking':
                    thinking = str(block.get('thinking') or '').strip()
                    if thinking:
                        blocks.append({'type': 'text',
                                       'text': 'PREVIOUS_MODEL_REASONING (historical, not confirmed observations):\n' + thinking})
                    continue
                if block_type == 'redacted_thinking':
                    continue
                block = deepcopy(block)
                block.pop('signature', None)
                block.pop('encrypted_content', None)
                blocks.append(block)
            item['content'] = blocks
        item.pop('signature', None)
        item.pop('encrypted_content', None)
        if item.get('content') or kind not in {'message', None} or item.get('role') != 'assistant':
            mapping[original_index] = len(output)
            output.append(item)
    return (output, mapping) if return_mapping else output


class RunHeapSession(HeapSession):
    def __init__(self, identity, path, shared_path, run_id):
        super().__init__(identity)
        self.path, self.shared_path, self.run_id = path, shared_path, run_id
        source = None
        if shared_path.exists():
            shared = json.loads(shared_path.read_text(encoding='utf-8'))
            if shared.get('version') != 1 or shared.get('run_id') != run_id:
                raise RuntimeError('Shared HEAP belongs to a different run or unsupported format.')
            source = shared['session']
        else:
            # One-time upgrade: adopt the latest saved profile, including its
            # compacted prefix. Never bootstrap a new model from all raw logs.
            candidates = []
            for file in shared_path.parent.glob('*.heap.json'):
                saved = json.loads(file.read_text(encoding='utf-8'))
                owner = saved.get('identity', {}).get('session_key', '')
                if owner.rsplit(':', 1)[0] == run_id:
                    candidates.append((saved.get('event_cursor', 0), file.stat().st_mtime_ns, saved))
            if candidates:
                source = max(candidates, key=lambda x: x[:2])[2]
        if source is None:
            return
        if source.get('pending'):
            raise RuntimeError('The authoritative run HEAP has unresolved tool calls. Resolve their recorded results; physical actions will not be replayed.')
        for field in FIELDS:
            if field in source:
                setattr(self, field, deepcopy(source[field]))
        if source.get('identity') != identity:
            converted = transcode_entries(self.entries, identity['transport'])
            # Retain the original signed/encrypted provider history off-context.
            atomic_json(shared_path.parent / 'handoffs' / (resource_hash(source) + '.heap.json'), source)
            self.entries = converted
            self.previous_stack = None

    def save(self):
        # Shared state is authoritative and includes pending mutations. Write it
        # first: if the profile copy fails, recovery still sees the current run.
        snapshot = {'identity': deepcopy(self.identity), **{k: deepcopy(getattr(self, k)) for k in FIELDS}}
        atomic_json(self.shared_path, {'version': 1, 'run_id': self.run_id, 'session': snapshot})
        if self.path:
            atomic_json(self.path, snapshot)


def load_heap_session(identity, path, shared_path=None, run_id=None):
    if shared_path is None:
        return HeapSession(identity, path)
    if not path or not run_id:
        raise ValueError('Shared HEAP requires both the profile path and run ID.')
    return RunHeapSession(identity, path, Path(shared_path), run_id)
