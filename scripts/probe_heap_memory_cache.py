"""Billable, hardware-free comparison of HEAP cache endpoints with editable memory.

Four requests per policy: grow the HEAP, then edit memory, then grow again.
Only synthetic text is submitted. No tools or hardware actions are dispatched.
Each policy uses its own cache namespace, unchanged within that policy.
"""
from __future__ import annotations

import argparse
import asyncio
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.ai_provider import AiProvider
from backend.config import load_config, select_ai_profile
from backend.context_stack import build_context_stack, without_cache_controls
from backend.heap_provider import add_cache_boundaries


async def probe(profile, output):
    config = load_config().ai
    select_ai_profile(config, profile)
    if config.wire_api != 'responses':
        raise ValueError('This diagnostic requires a Responses profile.')
    provider = AiProvider(config)
    report = {'timestamp': datetime.now(timezone.utc).isoformat(), 'profile': profile,
              'model': config.model, 'base_url': config.base_url, 'policies': {}}
    output.parent.mkdir(parents=True, exist_ok=True)
    def save():
        output.write_text(json.dumps(report, indent=2), encoding='utf-8')
    for policy in ('memory_endpoint', 'heap_endpoint'):
        key = 'heap-memory-probe:' + uuid.uuid4().hex
        system = (f'CACHE DIAGNOSTIC {key}. Read-only synthetic data; reply only OK.\n'
                  + 'Reference: preserve evidence and coordinates; no physical action is requested.\n' * 280)
        heap = []
        previous = None
        samples = report['policies'][policy] = []
        for index in range(4):
            if index in (0, 1, 3):
                heap.append({'role': 'user', 'content': [{'type': 'input_text', 'text':
                    f'Historical evidence block {index}.\n' + 'Synthetic observation: coordinates are stable and independently measured.\n' * 150}]})
            memory = 'LONG_TERM_MEMORY\n' + ('Keep the reference.' if index < 2 else 'Compare the reference with new evidence.')
            payload = {'model': config.model, 'stream': True, 'store': False,
                       'max_output_tokens': 64, 'reasoning': {'effort': 'low'},
                       'prompt_cache_key': key,
                       'input': [{'role': 'developer', 'content': [{'type': 'input_text', 'text': system}]},
                                 *deepcopy(heap),
                                 {'role': 'user', 'content': [{'type': 'input_text', 'text': memory}]},
                                 {'role': 'user', 'content': [{'type': 'input_text', 'text': f'CURRENT_STATE\nDiagnostic round {index}. Reply only OK.'}]}]}
            clean = deepcopy(payload)
            stack = build_context_stack(payload, previous)
            selection = deepcopy(stack)
            if policy == 'memory_endpoint':
                # Reproduce the previous selector: it treated the editable
                # memory block as another cacheable HEAP endpoint. Metadata
                # changes only; both policies submit identical content shapes.
                for entry in selection['entries']:
                    if entry['category'] == 'memory':
                        entry['category'] = 'user_message'
            add_cache_boundaries(payload, 'responses', selection, config)
            assert without_cache_controls(payload['input']) == clean['input']
            marked = [i for i, item in enumerate(payload['input'])
                      if any('prompt_cache_breakpoint' in block for block in item.get('content', []))]
            result = await asyncio.wait_for(provider._post_response(payload, max_attempts=1), 90)
            sample = {'round': index, 'marked_input_indices': marked,
                      'memory_input_index': len(payload['input']) - 2,
                      'status': result.get('status'), 'usage': result.get('usage') or {}}
            samples.append(sample)
            previous = build_context_stack(payload)
            save()
            usage = sample['usage']
            print(json.dumps({'policy': policy, 'round': index, 'input': usage.get('input_tokens'),
                  'cached': (usage.get('input_tokens_details') or {}).get('cached_tokens'),
                  'write': (usage.get('input_tokens_details') or {}).get('cache_write_tokens')}), flush=True)
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profile', default='openrouter-gpt-6-sol')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    asyncio.run(probe(args.profile, args.output))
