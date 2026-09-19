"""Billable isolated real-model/event-dispatch cache probe. Never connects to MCP.

Uses actual CockpitApp subscription, event matching, persistence and wake prompt
construction. Only the event source and queued inference runner are simulated.
Full schemas and pinned context come from a saved real run. Does not test UI or
physical protocol completion. Reports raw usage, including failures, unmodified.
"""
import argparse
import asyncio
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.config import load_config, select_ai_profile
from backend.server import CockpitApp
from scripts.autocache_probe_adapter import transform


class NoHardware:
    running = False
    def command_line(self):
        return 'DISABLED_CACHE_PROBE'

    def __getattr__(self, name):
        raise AssertionError(f"Hardware access forbidden in cache probe: {name}")


async def run(args):
    args.output = args.output.resolve()
    if args.output.exists():
        raise ValueError("Use a fresh output directory; never overwrite prior evidence")
    args.output.mkdir(parents=True)
    captures = sorted((args.run / "artifacts/model_context/rounds").glob("*anthropic_messages*.json"))
    source = next(p for p in reversed([json.loads(f.read_text(encoding="utf-8")) for f in captures]) if p.get("tools"))
    config = load_config()
    select_ai_profile(config.ai, args.profile)
    config.ai.anthropic_cache_ttl = "1h"
    config.ai.anthropic_cache_mode = getattr(args, 'cache_mode', 'explicit')
    config.runs_dir = str(args.output / 'runs')
    config.speech.enabled = False
    config.mcp.command = "DISABLED_CACHE_PROBE"
    config.mcp.args = []
    app = CockpitApp(config)
    app.mcp = NoHardware()
    # No background polling: only explicitly injected simulator events exist.
    app.ensure_state_event_monitoring = lambda: None
    queue = asyncio.Queue()
    async def enqueue(websocket, prompt, **metadata):
        await queue.put((prompt, metadata))
    app.queue_agent_prompt = enqueue
    report = {"profile": args.profile, "source_run": args.run.name,
              "simulation_run": app.recorder.run_id, "hardware_calls": 0,
              "ttl_requested": "1h", "endpoint": config.ai.base_url,
              "model": config.ai.model, "started_at": datetime.now(timezone.utc).isoformat(),
              "requests": [], "calls": [], "wakes": [], "results": [],
              "limitations": ["Synthetic events, real dashboard dispatcher and real inference",
                              "Not a UI/hardware or independent provider billing test",
                              "No control arm: cache benefit cannot be attributed solely to the marker change"]}
    def save():
        (args.output / 'report.json').write_text(json.dumps(report, indent=2, default=str), encoding='utf-8')
    goal = ("Cache-continuity simulator only: preserve token EVENT_CACHE_SENTINEL_73. "
            "Arm execution_wait_finished for operation_id=cache-stage-0, then on its event arm "
            "operation_id=cache-stage-1. After the second event, report both verified synthetic "
            "completions and the sentinel; do not claim a physical experiment or call hardware tools.")
    await app.record('goal_set', objective=goal)
    state = {"PENDING_OBJECTIVE": {"objective": goal, "status": "active"},
             "CURRENT_STATE_ESSENTIAL": {"simulation_only": True, "operation_id": "cache-stage-0", "running": True},
             "COMPLETED_STEPS": {"steps": []}}
    def current():
        value = deepcopy(state)
        waits = app.active_event_wakeup_summaries()
        value['ACTIVE_EVENT_WAITS'] = {"count": len(waits), "waits": waits}
        return value
    namespace = uuid.uuid4().hex
    pinned = ("ISOLATED CACHE TEST " + namespace + ": Hardware is disconnected. The current goal is a "
              "synthetic event-continuity test, not the hardware procedure in historical documentation.\n\n"
              + source['system'][0]['text'].split('\n\n', 1)[-1].split('\n\nClaude context layout:', 1)[0]
              + '\n\n# Next-turn guide declaration\nReturn NEXT_GUIDES: [] alongside normal simulator work.')
    tools = [{"name": t['name'], "description": t.get('description', ''), "inputSchema": t['input_schema']}
             for t in source['tools']]
    # Isolate arms from each other's cache at the earliest static prefix.
    first_tool = min(tools, key=lambda t: t['name'])
    first_tool['description'] = f'Isolated cache experiment {namespace}. ' + first_tool['description']
    helper = getattr(args, 'autocache_helper', None)
    report['cache_policy'] = 'autocache-moderate-marker-only' if helper else f'dashboard-{config.ai.anthropic_cache_mode}-1h'
    if helper:
        original_post = app.ai._post_anthropic_message
        async def autocache_post(payload, **options):
            actual, diagnostic = await asyncio.to_thread(transform, payload, helper)
            sequence = len(report.setdefault('autocache', []))
            path = args.output / f'autocache-wire-{sequence:03d}.json'
            path.write_text(json.dumps(actual, indent=2), encoding='utf-8')
            diagnostic.update(phase=phase, actual_wire_path=str(path))
            report['autocache'].append(diagnostic)
            save()
            return await original_post(actual, **options)
        app.ai._post_anthropic_message = autocache_post
    phase = 'initial'
    request_start = None
    async def capture(payload, metadata):
        nonlocal request_start
        request_start = time.time()
        path = args.output / f"request-{len(report['requests']):03d}-{phase}.json"
        path.write_text(json.dumps(payload, indent=2), encoding='utf-8')
        return {"path": str(path), **metadata}
    async def metrics(row):
        row = deepcopy(row)
        row.update(phase=phase, request_started_at=request_start, response_received_at=time.time())
        report['requests'].append(row)
        save()
        print(json.dumps({"phase": phase, "request": len(report['requests']),
            "input": row.get('total_input_tokens'), "cache_fraction": row.get('cache_read_fraction'),
            "restored_boundary": row.get('anthropic_context', {}).get('restored_cache_boundary'),
            "previous_boundary": row.get('cache_prefix', {}).get('previous_boundary_message_index')}), flush=True)
    async def retry(row):
        report.setdefault('retries', []).append({"phase": phase, **row}); save()
    async def call(name, arguments):
        if name == 'dashboard_list_events':
            result = app.dashboard_event_catalog(arguments)
            report.setdefault('catalog_calls', []).append({'phase': phase, 'arguments': arguments, 'result': result})
            save()
            return result
        if name == 'dashboard_complete_goal':
            if len(state['COMPLETED_STEPS']['steps']) != 2 or app.active_event_wakeup_summaries():
                raise AssertionError('Simulator goal cannot complete before both events')
            report.setdefault('completion_calls', []).append({'phase': phase, 'arguments': arguments})
            result = await app.complete_goal_from_agent(arguments)
            report['completion_calls'][-1]['result'] = result
            if result.get('ok'):
                state['PENDING_OBJECTIVE']['status'] = 'complete'
            save()
            return result
        if name != 'dashboard_wait_for_event' or arguments.get('watch'):
            raise AssertionError(f"Unexpected tool in focused simulation: {name}; no dispatch performed")
        report['calls'].append({"phase": phase, "name": name, "arguments": arguments})
        result = await app.arm_event_wakeup(arguments, None)
        report['calls'][-1]['result'] = result
        save()
        return result
    async def ask(prompt):
        await app.record('agent_started', simulation_only=True)
        result = await asyncio.wait_for(app.ai.ask_with_tools(prompt, [], tools, call,
            pinned_context=pinned, current_state_provider=current,
            response_session_key=f"{app.recorder.run_id}:cache",
            response_session_path=args.output / 'session.json', response_session_profile_id=args.profile,
            max_tool_rounds=4, on_context_capture=capture, on_model_response=metrics, on_retry=retry), 240)
        report['results'].append({"phase": phase, "result": result}); save()
        if result.get('pending_tool_calls'):
            raise AssertionError('Unexpected pending calls; test did not complete this phase')
    try:
        await ask(goal)
        for i in range(3):
            phase = f'warmup-{i}'
            await ask('Status only: confirm the sentinel and existing armed wait. Do not add another wait or tool call; no event has fired.')
        for stage, delay in enumerate((args.short_delay, args.long_delay)):
            waits = app.active_event_wakeup_summaries()
            assert len(waits) == 1 and waits[0]['filter']['operation_id'] == f'cache-stage-{stage}', waits
            idle_start = time.time()
            print(json.dumps({"waiting_seconds": delay, "stage": stage, "live_test": True}), flush=True)
            deadline = time.monotonic() + delay
            while time.monotonic() < deadline:
                await asyncio.sleep(min(30, deadline - time.monotonic()))
                print(json.dumps({"heartbeat": True, "stage": stage, "remaining_seconds": round(max(0, deadline-time.monotonic()), 1)}), flush=True)
            state['COMPLETED_STEPS']['steps'].append({"operation_id": f'cache-stage-{stage}', "ok": True, "simulation_only": True})
            state['CURRENT_STATE_ESSENTIAL'] = {"simulation_only": True, "operation_id": f'cache-stage-{stage+1}', "running": stage == 0}
            event = await app.record('execution_wait_finished', operation_id=f'cache-stage-{stage}',
                                     ok=True, completed=True, simulation_only=True)
            prompt, metadata = await asyncio.wait_for(queue.get(), 5)
            assert metadata['requested_run_id'] == app.recorder.run_id
            assert not app.active_event_wakeup_summaries(), 'Old subscription not consumed'
            report['wakes'].append({"stage": stage, "idle_seconds": time.time()-idle_start, "event": event, "metadata": metadata})
            phase = f'wake-{stage}'
            await ask(prompt)
            for i in range(2):
                phase = f'post-wake-{stage}-{i}'
                await ask('Status only: briefly report the sentinel and verified simulator events. Do not call any tool, duplicate a wait, or claim new events.')
        assert not app.active_event_wakeup_summaries()
        assert len(report['calls']) == 2
        assert all('EVENT_CACHE_SENTINEL_73' in row['result'].get('text', '') for row in report['results'] if row['phase'].startswith('post-wake'))
        report['passed'] = True
    except Exception as exc:
        report.update(passed=False, error=f'{type(exc).__name__}: {exc}')
    finally:
        report['finished_at'] = datetime.now(timezone.utc).isoformat()
        save()
        print(json.dumps({"passed": report['passed'], "error": report.get('error'), "report": str(args.output/'report.json')}), flush=True)
    return report['passed']


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profile', required=True)
    parser.add_argument('--run', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--short-delay', type=float, default=10)
    parser.add_argument('--long-delay', type=float, default=330)
    parser.add_argument('--autocache-helper', type=Path, help='Experimental offline AutoCache marker helper, not its lossy proxy')
    parser.add_argument('--cache-mode', choices=('static_prefix', 'explicit', 'automatic'), default='explicit')
    raise SystemExit(0 if asyncio.run(run(parser.parse_args())) else 2)
