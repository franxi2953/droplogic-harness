import copy
import json
import runpy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

RUNNER = Path(__file__).resolve().parents[1] / 'docs/dgx-p1-four-profiles-20261026.py'

class P1ValidatorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.validate = staticmethod(runpy.run_path(str(RUNNER))['validate'])

    def fixture(self):
        positions = [[10,10], [11,10], [12,10], [12,11], [12,12], [11,12], [10,12], [10,11], [10,10]]
        cp = {'view': {'streamer_source': 'camera'}, 'executor': {'last_applied_frame_at': 5,
            'last_applied_frame_index': len(positions)-1, 'stage_tracking_mode': 'fixed_stage', 'state': {'is_executing': False}},
            'plan': {'frame_count': len(positions), 'active_droplets_per_frame': [[1]]*len(positions),
                     'droplet_shapes': {'1': [[0,0],[0,1],[1,0],[1,1]]}, 'droplet_trajectories': {'1': positions}}}
        ev = [{'type':'agent_started','t':1}, {'type':'mcp_tool_call','via':'agent','tool':'create_droplet','arguments':{'droplet_id':1}},
              {'type':'mcp_tool_call','via':'agent','tool':'execute_segment_to_breakpoint'},
              {'type':'mcp_tool_call','via':'agent','tool':'stop_plan'}]
        return cp, ev

    def test_single_block_square_passes(self):
        cp, ev = self.fixture()
        self.assertTrue(self.validate(cp, ev)['passed'])

    def test_inherited_or_unapplied_frames_rejected(self):
        for field, value in [('last_applied_frame_at', 0), ('last_applied_frame_index', 3)]:
            cp, ev = self.fixture();cp['executor'][field] = value
            self.assertFalse(self.validate(cp, ev)['passed'])

    def test_partial_path_wrong_shape_and_missing_stop_rejected(self):
        cp, ev = self.fixture();cp['plan']['droplet_trajectories']['1'] = [[10,10],[12,10],[12,12]]
        self.assertFalse(self.validate(cp, ev)['passed'])
        cp, ev = self.fixture();cp['plan']['droplet_shapes']['1'] = [[0,0]]
        self.assertFalse(self.validate(cp, ev)['passed'])
        cp, ev = self.fixture()
        self.assertFalse(self.validate(cp, ev[:-1])['passed'])

    def test_profile_and_rep_are_separate_trial_identities(self):
        cfg = runpy.run_path(str(RUNNER))
        pairs = [(pid, rep) for pid, model in cfg['PROFILES'] for rep in range(1, 4)]
        self.assertEqual(len(set(pairs)), 12)

    def test_super_catalog_batch_has_only_three_super_profiles(self):
        cfg = runpy.run_path(str(RUNNER))
        batch_id, image, profiles = cfg['batch_settings']('super')
        self.assertEqual(batch_id, 'DGX-P1-SUPER-CATALOG-20261026')
        self.assertEqual(image, 'dgx-gateway:release-super-tools-20261026')
        self.assertEqual(profiles, cfg['PROFILES'][:3])
        self.assertEqual([model for _, model in profiles],
                         ['dgx-super-high', 'dgx-super-medium', 'dgx-super-low'])

class P1SupervisionTests(unittest.IsolatedAsyncioTestCase):
    async def test_unloaded_runtime_is_left_for_the_primitive_prompt_to_initialize(self):
        cfg = runpy.run_path(str(RUNNER))
        scope = cfg['start_trial'].__globals__
        calls = []

        async def tool(rid, name, args=None, timeout=90):
            calls.append((name, args or {}))
            if name == 'execution_status_summary':
                return {'system': {'loaded': False}}
            return {'ok': True}

        async def command(rid, kind, event, **kwargs):
            calls.append((kind, kwargs))
            return {}

        with tempfile.TemporaryDirectory() as directory, patch.dict(scope, {
            'ROOT': Path(directory), 'PROMPT': 'Initialize the simulator and execute the primitive.',
            'events': Mock(return_value=[]), 'ensure_idle': AsyncMock(return_value=True),
            'tool': tool, 'command': command, 'log': Mock(),
        }):
            await cfg['start_trial']('owned-run')
            saved = Path(directory) / 'owned-run' / 'artifacts/operator_pretrial_checkpoint.json.unavailable.json'
            self.assertTrue(saved.exists())

        names = [name for name, _ in calls]
        self.assertEqual(names, ['execution_status_summary', 'goal_set'])

    async def test_heartbeat_continues_without_new_model_rounds(self):
        cfg = runpy.run_path(str(RUNNER))
        watch = cfg['watch']
        scope = watch.__globals__
        observations = [
            [{'type': 'agent_started', 't': 1}],
            [{'type': 'agent_started', 't': 1}],
            [{'type': 'agent_started', 't': 1}, {'type': 'agent_finished', 't': 2, 'level': 'error', 'message': 'Transport closed'}],
        ]
        pulses, logs = Mock(), Mock()
        with tempfile.TemporaryDirectory() as directory, patch.dict(scope, {
            'STOP': Path(directory) / 'STOP', 'HEARTBEAT_SECONDS': 0,
            'status': AsyncMock(side_effect=[{'run_id': 'owned', 'agent_busy': True},
                                            {'run_id': 'owned', 'agent_busy': True},
                                            {'run_id': 'owned', 'agent_busy': False}]),
            'events': Mock(side_effect=observations), 'supervisor_state': pulses, 'log': logs,
        }), patch.object(scope['asyncio'], 'sleep', AsyncMock()):
            result = await watch('owned')
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(pulses.call_count, 3)
        self.assertTrue(all(c.kwargs['rounds'] == 0 for c in pulses.call_args_list))
        self.assertEqual(sum(c.args[0] == 'HEARTBEAT' for c in logs.call_args_list), 3)
        self.assertEqual(sum(c.args[0] == 'PROGRESS' for c in logs.call_args_list), 1)

    async def test_supervisor_stop_preserves_trial_evidence(self):
        cfg = runpy.run_path(str(RUNNER))
        update = cfg['supervisor_state']
        with tempfile.TemporaryDirectory() as directory:
            ledger = Path(directory) / 'ledger.json'
            evidence = {'batch_id': cfg['BATCH_ID'], 'trials': [{'run_id': 'old', 'status': 'failed'}],
                        'current': {'run_id': 'current'}, 'status': 'running'}
            ledger.write_text(json.dumps(evidence), encoding='utf8')
            with patch.dict(update.__globals__, {'LEDGER': ledger}):
                update('stopped', error='Archive unavailable')
            saved = json.loads(ledger.read_text('utf8'))
        self.assertEqual(saved['status'], 'stopped')
        self.assertEqual(saved['trials'], evidence['trials'])
        self.assertEqual(saved['current'], evidence['current'])
        self.assertEqual(saved['supervisor']['error'], 'Archive unavailable')


if __name__ == '__main__':unittest.main()
