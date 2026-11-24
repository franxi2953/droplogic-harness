"""DGX's fixed guide prefix; no model-side guide selection or domain routing."""
from __future__ import annotations

from copy import deepcopy
import json
import re

from .context_heap import resource_hash


def fixed_guide_instructions(text: str) -> str:
    """Replace host orchestration rules, preserving hardware and goal rules."""
    text = re.sub(
        r'(?ms)(## Tools and Harness guides\n).*?(?=Inspect the actual result)',
        r'\1\nThe complete function catalog is supplied directly. Call its functions with their documented arguments. '
        'Every detailed Harness guide is already supplied in the fixed SYSTEM prefix. Use these complete bodies '
        'for operating procedures and the cartridge configuration for geometry. No guide selection or discovery is required.\n\n',
        text,
    )
    text = re.sub(r'(?ms)^## Required hardware Harness guides\n.*?(?=^## |\Z)', '', text)
    text = re.sub(r'(?ms)^## Stable Context Boundaries\n.*?(?=^## |\Z)', '', text)
    text = re.sub(r'(?m)^- (?:When ending a round after arming a wakeup|`NEXT_GUIDES` belongs|Select all complementary guides).*\n?', '', text)
    text = text.replace(', emit `NEXT_GUIDES`, and end the turn', ', and end the turn')
    text = text.replace('emitting NEXT_GUIDES, ', '').replace(' and `NEXT_GUIDES`', '')
    text = text.replace(
        'Detailed Harness guides are loaded when selected and retained in the HEAP until compaction.',
        'All detailed Harness guides are supplied in the fixed SYSTEM prefix and survive history compaction.',
    )
    return text.replace('NEXT_GUIDES', 'guide selection declarations')


def load_fixed_guides(catalog, roots):
    guides = []
    for name in sorted({item['path'] for item in catalog if item.get('path')}):
        for _source, root in roots:
            path = (root / name).resolve()
            if path.is_relative_to(root.resolve()) and path.is_file():
                text = path.read_text(encoding='utf-8')
                if not text.strip():
                    raise RuntimeError('Empty fixed Harness guide: ' + name)
                guides.append({'path': name, 'text': text, 'version': resource_hash(text)})
                break
        else:
            raise RuntimeError('Missing fixed Harness guide: ' + name)
    if not guides:
        raise RuntimeError('DGX requires the complete Harness guide bundle; no guide files were found.')
    return guides


def snapshot_guides(guides):
    result = []
    for guide in sorted(guides, key=lambda item: item['path']):
        if not guide.get('path') or not str(guide.get('text') or '').strip():
            raise RuntimeError('DGX fixed guide bundle contains an empty guide.')
        if result and result[-1]['path'] == guide['path']:
            raise RuntimeError('Duplicate DGX fixed guide path: ' + guide['path'])
        result.append({'path': guide['path'], 'text': guide['text'], 'version': resource_hash(guide['text'])})
    if not result:
        raise RuntimeError('DGX requires a non-empty fixed Harness guide bundle.')
    return result


def project_guide_history(items, hints, guides):
    """Deduplicate bodies while retaining every native call/result pair."""
    known = {guide['path']: guide for guide in guides}
    projected, remapped = [], {}
    for index, original in enumerate(items):
        item, hint = deepcopy(original), hints.get(str(index), {})
        if hint.get('category') == 'harness_guide':
            content = item.get('content')
            text = content if isinstance(content, str) else item.get('output')
            if isinstance(content, list) and len(content) == 1:
                text = content[0].get('text')
            if isinstance(text, str) and text.startswith('HARNESS_GUIDE:'):
                path = text.split('\n', 1)[0].split(':', 1)[1].strip()
                if path in known and item.get('role') in {'user', 'system', 'developer'}:
                    continue
            if isinstance(text, str) and (item.get('role') == 'tool' or item.get('type') == 'function_call_output'):
                try:
                    body = json.loads(text)
                except ValueError:
                    body = None
                if isinstance(body, dict) and body.get('path') in known:
                    body = {k: v for k, v in body.items() if k not in {'content', 'text'}}
                    body.update(already_loaded=True, content_location='system_prefix', version=known[body['path']]['version'])
                    item['output' if item.get('type') == 'function_call_output' else 'content'] = json.dumps(body, ensure_ascii=False)
        remapped[str(len(projected))] = hint
        projected.append(item)
    return projected, remapped
