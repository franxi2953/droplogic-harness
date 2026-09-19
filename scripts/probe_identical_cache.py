"""Billable identical-wire-payload cache control; never dispatches any tools."""
import argparse
import asyncio
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys
import time
import uuid
import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.config import load_config, select_ai_profile


async def run(args):
    if args.output.exists():
        raise ValueError('Fresh output directory required')
    args.output.mkdir(parents=True)
    cfg = load_config().ai
    select_ai_profile(cfg, args.profile)
    source = json.loads(args.source.read_text(encoding='utf-8'))
    payload = {k: deepcopy(source[k]) for k in ('model', 'system', 'tools')}
    payload['model'] = cfg.model
    payload['system'][0]['text'] = 'CACHE CONTROL EXPERIMENT ' + uuid.uuid4().hex + '\n' + payload['system'][0]['text']
    payload.update(max_tokens=32, tool_choice={'type': 'none'}, messages=[{
        'role': 'user', 'content': [{'type': 'text', 'text': 'Read-only cache diagnostic. Reply only OK; do not use tools.',
                                   'cache_control': {'type': 'ephemeral', 'ttl': '1h'}}]}])
    if args.user_id:
        payload['metadata'] = {'user_id': 'cache-probe-' + uuid.uuid4().hex}
    wire = json.dumps(payload, ensure_ascii=True, separators=(',', ':')).encode()
    (args.output/'request.json').write_bytes(wire)
    report = {'model': cfg.model, 'endpoint': cfg.base_url, 'payload_sha256': hashlib.sha256(wire).hexdigest(),
              'payload_bytes': len(wire), 'hardware_calls': 0, 'requests': [],
              'note': ('Stable cacheable prefix with varying uncached suffix.' if args.vary_suffix else
                       'Exactly identical serialized payload.') + ' One initial cold request, no retries, all failures retained.'}
    headers = {'Authorization': f'Bearer {cfg.api_key}', 'Content-Type': 'application/json', 'anthropic-version': '2023-06-01'}
    async with httpx.AsyncClient(timeout=120, limits=httpx.Limits(keepalive_expiry=600)) as persistent:
        for index in range(args.requests):
            if args.vary_suffix:
                request = deepcopy(payload)
                request['messages'][0]['content'].append({'type': 'text', 'text': f'Diagnostic sequence {index}. Reply OK.'})
                wire = json.dumps(request, ensure_ascii=True, separators=(',', ':')).encode()
            mode = 'persistent' if index < 4 or index % 2 == 0 else 'fresh'
            (args.output/f'request-{index:02d}.json').write_bytes(wire)
            started = time.time()
            async def send(client):
                return await client.post(cfg.base_url+'/messages', headers=headers, content=wire)
            if mode == 'persistent':
                response = await send(persistent)
            else:
                async with httpx.AsyncClient(timeout=120) as fresh:
                    response = await send(fresh)
            try:
                data = response.json()
            except ValueError:
                data = {'body_preview': response.text[:1000]}
            (args.output/f'response-{index:02d}.json').write_text(json.dumps(data, indent=2), encoding='utf-8')
            usage = data.get('usage', {})
            total = sum(usage.get(k, 0) for k in ('input_tokens', 'cache_read_input_tokens', 'cache_creation_input_tokens'))
            row = {'index': index, 'connection': mode, 'status': response.status_code, 'elapsed': time.time()-started,
                   'payload_sha256': hashlib.sha256(wire).hexdigest(), 'vary_suffix': args.vary_suffix, 'stable_user_id': args.user_id,
                   'request_id': data.get('id'), 'served_model': data.get('model'), 'usage': usage,
                   'input_total': total, 'cache_fraction': usage.get('cache_read_input_tokens', 0)/total if total else None,
                   'headers': {k:v for k,v in response.headers.items() if k.lower() in
                               {'request-id', 'x-request-id', 'x-new-api-request-id', 'x-oneapi-request-id', 'cf-ray', 'server', 'vary', 'content-type'}}}
            report['requests'].append(row)
            (args.output/'report.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
            print(json.dumps(row), flush=True)
            if response.status_code != 200:
                raise RuntimeError(f'Provider status {response.status_code}; evidence saved')


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--source', type=Path, required=True)
    p.add_argument('--profile', required=True)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--requests', type=int, default=12)
    p.add_argument('--vary-suffix', action='store_true')
    p.add_argument('--user-id', action='store_true')
    asyncio.run(run(p.parse_args()))
