"""Resolve one orphaned Responses call without replaying its side effect."""

from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import sys


def write_atomic(path: Path, value: dict) -> None:
    temp = path.with_suffix(path.suffix + '.recovery-tmp')
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    temp.replace(path)


def repair(session: dict, call_id: str) -> dict:
    if session.get('pending') != [call_id]:
        raise ValueError(f'Unexpected pending calls: {session.get("pending")!r}')
    calls = [entry for entry in session['entries'] for item in entry['wire']
             if item.get('type') == 'function_call' and item.get('call_id') == call_id]
    results = [entry for entry in session['entries'] for item in entry['wire']
               if item.get('type') == 'function_call_output' and item.get('call_id') == call_id]
    if len(calls) != 1 or results:
        raise ValueError(f'Expected one call and no result; found {len(calls)} calls, {len(results)} results')
    call = calls[0]
    result = {
        'ok': False,
        'outcome_unknown': True,
        'not_replayed': True,
        'automatic_retry_safe': False,
        'error': 'The prior tool result was lost when the agent request was cancelled. Inspect current state before acting.',
    }
    session['sequence'] += 1
    session['entries'].append({
        'entry_id': f'e{session["sequence"]}',
        'category': 'tool_response',
        'wire': [{'type': 'function_call_output', 'call_id': call_id,
                  'output': json.dumps(result, ensure_ascii=False, separators=(',', ':'))}],
        'group': call['group'],
        'resource': '',
        'label': 'Tool response · interrupted call',
        'defined_resources': [],
    })
    session['pending'] = []
    return result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('directory', type=Path)
    parser.add_argument('call_id')
    parser.add_argument('--profile', default='gpt-6-sol.heap.json')
    args = parser.parse_args()
    shared_path = args.directory / 'run-memory.json'
    profile_path = args.directory / args.profile
    shared = json.loads(shared_path.read_text(encoding='utf-8'))
    profile = json.loads(profile_path.read_text(encoding='utf-8'))
    if shared['session']['identity'] != profile['identity']:
        raise ValueError('The profile and shared HEAP identities differ')
    if shared['session']['entries'] != profile['entries']:
        raise ValueError('The profile and shared HEAP entries differ')
    if shared['session']['pending'] != profile['pending']:
        raise ValueError('The profile and shared HEAP pending calls differ')
    new_session = deepcopy(shared['session'])
    result = repair(new_session, args.call_id)
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    backup = args.directory / f'recovery-{stamp}-{args.call_id}'
    backup.mkdir(exist_ok=False)
    shutil.copy2(shared_path, backup / shared_path.name)
    shutil.copy2(profile_path, backup / profile_path.name)
    shared['session'] = new_session
    write_atomic(shared_path, shared)
    write_atomic(profile_path, new_session)
    print(json.dumps({'backup': str(backup), 'call_id': args.call_id, 'result': result}, ensure_ascii=False))


if __name__ == '__main__':
    main()
