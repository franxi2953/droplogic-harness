"""Safety and event lifecycle of the isolated probe; no network inference."""
from argparse import Namespace
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from backend.config import CockpitConfig, AiProfile
from scripts import probe_event_wakeup_cache as probe


class EventCacheProbeTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_event_dispatch_keeps_same_run_and_no_hardware(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            rounds = root / 'source/artifacts/model_context/rounds'
            rounds.mkdir(parents=True)
            (rounds / '000_anthropic_messages.json').write_text(json.dumps({
                'system': [{'text': 'Rules\n\nPinned'}],
                'tools': [{'name': 'dashboard_wait_for_event', 'input_schema': {'type': 'object'}}],
            }))
            config = CockpitConfig()
            config.ai.profiles = [AiProfile(id='test', label='test', model='claude-test', api_key='test', wire_api='anthropic_messages')]
            calls = []
            async def ask(_provider, prompt, events, tools, tool, **options):
                calls.append(prompt)
                if len(calls) == 1:
                    catalog = await tool('dashboard_list_events', {})
                    assert catalog['ok']
                assert options['current_state_provider']()['PENDING_OBJECTIVE']['status'] in {'active', 'complete'}
                if len(calls) == 1 or 'TRIGGER EVENT:' in prompt and 'cache-stage-0' in prompt:
                    stage = 0 if len(calls) == 1 else 1
                    result = await tool('dashboard_wait_for_event', {
                        'event_types': ['execution_wait_finished'],
                        'filter': {'operation_id': f'cache-stage-{stage}'},
                        'instruction': 'Verify synthetic completion and continue the simulator goal.'})
                    assert result['armed']
                elif 'TRIGGER EVENT:' in prompt and 'cache-stage-1' in prompt:
                    result = await tool('dashboard_complete_goal', {
                        'summary': 'Both synthetic events verified.', 'evidence': 'Simulator only.'})
                    assert result['ok']
                return {'text': 'EVENT_CACHE_SENTINEL_73', 'pending_tool_calls': []}
            from backend.ai_provider import AiProvider
            with patch.object(probe, 'load_config', return_value=config), patch.object(AiProvider, 'ask_with_tools', ask):
                passed = await probe.run(Namespace(output=root/'output', run=root/'source', profile='test', short_delay=0, long_delay=0))
            self.assertTrue(passed)
            report = json.loads((root/'output/report.json').read_text())
            self.assertEqual(len(report['wakes']), 2)
            self.assertEqual(len(report['calls']), 2)
            self.assertEqual(report['hardware_calls'], 0)
            self.assertEqual(len(report['catalog_calls']), 1)
            self.assertEqual(len(report['completion_calls']), 1)
            self.assertEqual(report['completion_calls'][0]['result']['status'], 'complete')
            for wake in report['wakes']:
                self.assertEqual(wake['metadata']['requested_run_id'], report['simulation_run'])
                self.assertEqual(wake['metadata']['event_type'], 'agent_event_wakeup')

    def test_hardware_stub_fails_closed(self):
        hardware = probe.NoHardware()
        for name in ('start', 'call_tool', 'stop', 'list_tools'):
            with self.assertRaisesRegex(AssertionError, 'Hardware access forbidden'):
                getattr(hardware, name)
