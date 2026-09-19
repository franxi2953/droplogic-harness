"""Experimental marker-only AutoCache integration; never used by production.

AutoCache's typed serializer drops modern Anthropic fields. Only copy its cache
decisions back onto the untouched input, never its reconstructed request.
"""
from copy import deepcopy
import json
from pathlib import Path
import subprocess

UPSTREAM_COMMIT = 'd01556f6a17b124e5b5b96756117684dcb31d33c'


def cache_blocks(payload):
    for field in ('tools', 'system'):
        if isinstance(payload.get(field), list):
            for index, block in enumerate(payload[field]):
                yield (field, index), block
    for index, message in enumerate(payload.get('messages', [])):
        if isinstance(message.get('content'), list):
            for part, block in enumerate(message['content']):
                yield ('messages', index, 'content', part), block


def without_markers(payload):
    result = deepcopy(payload)
    result.pop('cache_control', None)
    for _, block in cache_blocks(result):
        block.pop('cache_control', None)
    return result


def apply_markers(original, transformed):
    result = without_markers(original)
    targets = dict(cache_blocks(result))
    count = 0
    for path, block in cache_blocks(transformed):
        marker = block.get('cache_control')
        if marker is None:
            continue
        target = targets.get(path)
        if target is None or block.get('type') != target.get('type'):
            raise ValueError(f'AutoCache changed cache target: {path}')
        # Text, tool name/schema and tool-result identities must still agree.
        for key in ('text', 'name', 'input_schema', 'tool_use_id'):
            if block.get(key) != target.get(key):
                raise ValueError(f'AutoCache changed cache target {key}: {path}')
        if marker.get('type') != 'ephemeral' or marker.get('ttl') not in ('5m', '1h'):
            raise ValueError(f'Unexpected AutoCache marker: {marker}')
        target['cache_control'] = deepcopy(marker)
        count += 1
    if count > 4:
        raise ValueError('AutoCache exceeded four breakpoints')
    assert without_markers(result) == without_markers(original)
    return result


def transform(payload, executable: Path):
    plain = without_markers(payload)
    process = subprocess.run([str(executable.resolve())], input=json.dumps(plain),
                             text=True, encoding='utf-8', capture_output=True, timeout=45, check=True)
    output = json.loads(process.stdout)
    transformed = output['payload']
    result = apply_markers(plain, transformed)
    return result, {
        'upstream_commit': UPSTREAM_COMMIT,
        'mode': 'marker-only adapter, not transparent upstream proxy',
        'strategy': 'moderate',
        'proxy_roundtrip_preserves_request': without_markers(transformed) == plain,
        'proxy_dropped_top_level_fields': sorted(set(plain) - set(transformed)),
        'estimated_metadata_not_measured_usage': output['estimates'],
        'helper_stderr': process.stderr,
    }
