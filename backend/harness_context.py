"""Full permanent Harness inputs, distinct from legacy per-turn projections."""
from __future__ import annotations

from pathlib import Path
import re
from typing import Any


def harness_guide_text(text: str) -> str:
    # Existing hardware guides also document the old host's replacement policy.
    # Preserve all operating rules, replace only that orchestration contract.
    cut = text.find('## Guide Expansion Protocol')
    catalog = text.find('## Guide Shards')
    if cut >= 0:
        mapping = re.search(r'(?ms)^- Select at most five shards.*?(?=^- A failed result)', text[cut:])
        hardware_contract = ('## Required hardware Harness guides\n\n' +
            mapping.group().replace('- Select at most five shards, ranked by relevance. Required mappings are:',
                                    'Before a hardware operation, load the corresponding Harness guides:') + '\n') if mapping else ''
        text = text[:cut] + hardware_contract + (text[catalog:] if catalog >= 0 else '')
    text = re.sub(r'^# .*Agent Guide\s*$', '# Hardware Harness guide', text, flags=re.M)
    text = re.sub(r'^This is the pinned.*$',
        'This is the permanent hardware Harness guide. Detailed Harness guides are loaded when selected and retained in the HEAP until compaction.', text, flags=re.M)
    text = text.replace('visualizers, cockpit behavior', 'visualizers, Harness behavior')
    return text


def load_harness_context(files: list[str], roots: list[tuple[str, Path]], dashboard_root: Path):
    sections, loaded, missing = [], [], []
    for original in files:
        name = original.replace('\\', '/')
        if name == 'cockpit-mode.md':
            name = 'harness-mode.md'
        search_roots = [*roots, ('harness', dashboard_root / 'context/boxmini')]
        found = None
        for source, root in search_roots:
            path = (root / name).resolve()
            if path.is_relative_to(root.resolve()) and path.is_file():
                found = source, path
                break
        if not found:
            missing.append(name)
            continue
        source, path = found
        text = path.read_text(encoding='utf-8')
        label = 'Harness guide' if Path(name).name in {'agent-guide.md', 'harness-guide.md'} else 'Harness mode' if Path(name).name == 'harness-mode.md' else 'Harness configuration'
        if label == 'Harness guide':
            text = harness_guide_text(text)
        sections.append(f'### {label}\n{text.strip()}')
        loaded.append({'path': name, 'source': source, 'chars': len(text), 'sent_chars': len(text), 'compacted': False})
    return '\n\n'.join(sections), {'files': loaded, 'missing': missing, 'total_chars': sum(i['chars'] for i in loaded), 'sent_chars': sum(i['sent_chars'] for i in loaded)}
