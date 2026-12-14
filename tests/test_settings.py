from __future__ import annotations

import copy
import json
import os
import tempfile
import tomllib
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from backend.config import load_config
from backend.settings import (at_path, effective_document, mask_secrets,
                              restore_unchanged_secrets, toml_document, validate_settings)


class SettingsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.path = self.root / 'config.toml'
        self.raw = {
            'paths': {'root': str(self.root / 'data')},
            'researcher': {'enabled': False},
            'ai': {'active_profile': 'first', 'api_keys': {'shared': 'old-private-key'},
                'profiles': [
                    {'id': 'first', 'label': 'First', 'model': 'model-1', 'base_url': 'https://unit.invalid/v1', 'wire_api': 'responses', 'api_key_id': 'shared'},
                    {'id': 'second', 'label': 'Second', 'model': 'model-2', 'base_url': 'https://unit.invalid/v1', 'wire_api': 'chat_completions', 'api_key': 'second-private-key'}]},
            'protocol_webhook': {'url': 'https://hooks.example.invalid/progress', 'secret': 'hook-private-key'},
        }
        self.path.write_text(toml_document(self.raw))
        from backend.server import CockpitApp
        self.app = CockpitApp(load_config(str(self.path), apply_environment=False))
        self.sent = []
        self.app.safe_send = AsyncMock(side_effect=lambda ws, msg: self.sent.append(msg))
        self.app.broadcast_json = AsyncMock()
        self.app.mcp.start = AsyncMock()
        self.app.mcp.stop = AsyncMock()
        self.app.mcp.call_tool = AsyncMock()

    def tearDown(self):
        self.tmp.cleanup()

    def message(self, kind='settings_save'):
        state = self.app.settings_state()
        return {'type': kind, 'revision': state['revision'], 'config': copy.deepcopy(state['config'])}

    async def test_masked_save_preserves_secrets_and_shared_key_updates_all_profiles(self):
        message = self.message()
        self.assertNotIn('old-private-key', json.dumps(message))
        self.assertNotIn('hook-private-key', json.dumps(message))
        message['config']['ai']['api_keys']['shared'] = 'new-private-key'
        recorder = self.app.recorder
        await self.app.handle_settings_message(None, message)
        self.assertTrue(self.sent[-1]['ok'], self.sent[-1])
        loaded = load_config(str(self.path), apply_environment=False)
        self.assertEqual(loaded.ai.profiles[0].api_key, 'new-private-key')
        self.assertEqual(loaded.ai.profiles[1].api_key, 'second-private-key')
        self.assertEqual(loaded.protocol_webhook.secret, 'hook-private-key')
        self.assertIs(self.app.recorder, recorder)
        self.app.mcp.start.assert_not_awaited()
        self.app.mcp.stop.assert_not_awaited()
        self.app.mcp.call_tool.assert_not_awaited()
        for secret in ('new-private-key', 'second-private-key', 'hook-private-key'):
            self.assertNotIn(secret, json.dumps(self.sent))
            self.assertNotIn(secret, json.dumps(self.app.recorder.events_for_run(recorder.run_id)))
        backup = self.path.with_name(self.path.name + '.settings-backup')
        self.assertEqual(tomllib.loads(backup.read_text())['ai']['api_keys']['shared'], 'old-private-key')
        if os.name != 'nt':
            self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(backup.stat().st_mode & 0o777, 0o600)

    async def test_stale_revision_never_overwrites_config(self):
        message = self.message()
        self.path.write_text(self.path.read_text() + '\n# external edit\n')
        before = self.path.read_bytes()
        await self.app.handle_settings_message(None, message)
        self.assertFalse(self.sent[-1]['ok'])
        self.assertIn('Reload', self.sent[-1]['error'])
        self.assertEqual(self.path.read_bytes(), before)

    async def test_reordering_profiles_cannot_transfer_secrets(self):
        message = self.message()
        message['config']['ai']['profiles'].reverse()
        await self.app.handle_settings_message(None, message)
        self.assertTrue(self.sent[-1]['ok'], self.sent[-1])
        profiles = load_config(str(self.path), apply_environment=False).ai.profiles
        self.assertEqual(profiles[0].id, 'second')
        self.assertEqual(profiles[0].api_key, 'second-private-key')
        self.assertEqual(profiles[1].api_key, 'old-private-key')

    async def test_clear_secret_and_add_profile_without_credential_inheritance(self):
        message = self.message()
        message['config']['ai']['profiles'][1]['api_key'] = ''
        message['config']['ai']['profiles'].append({'id': 'third', 'label': 'Third', 'wire_api': 'responses', 'model': 'third'})
        await self.app.handle_settings_message(None, message)
        self.assertTrue(self.sent[-1]['ok'], self.sent[-1])
        profiles = self.app.config.ai.profiles
        self.assertFalse(profiles[1].api_key)
        self.assertFalse(profiles[2].api_key)

    async def test_changed_folders_preserve_live_run_and_catalog(self):
        from backend.recorder import RunRecorder
        before = self.app.recorder
        before.append('agent_prompt', prompt='Keep this record')
        message = self.message()
        destination = self.root / 'new-runs'
        message['config']['paths']['dashboard']['runs'] = str(destination)
        await self.app.handle_settings_message(None, message)
        self.assertTrue(self.sent[-1]['ok'], self.sent[-1])
        self.assertIs(self.app.recorder, before)
        self.assertEqual(self.app.settings_output_destinations()[0], str(before.run_dir / 'captures'))
        newer = RunRecorder(destination)
        self.app._switch_run(newer)
        self.assertEqual({r['run_id'] for r in newer.list_runs()}, {before.run_id, newer.run_id})
        reopened = newer.open_run(before.run_id, remember_active=False)
        self.assertEqual(reopened.run_dir, before.run_dir)
        self.assertEqual(newer.events_for_run(before.run_id)[0]['prompt'], 'Keep this record')
        with self.assertRaises(ValueError):
            newer.open_run('../outside')

    async def test_live_scene_uses_original_mcp_path_after_save(self):
        from backend.live_snapshot import LiveSnapshotMixin
        message = self.message()
        original = self.app.config.mcp.env['DROPLOGIC_DASHBOARD_SCENE_PATH']
        message['config']['paths']['dashboard']['runtime'] = str(self.root / 'new-runtime')
        self.app.mcp.launch_env = dict(self.app.mcp.env)
        # A real process never launches in these tests.
        with patch.object(type(self.app.mcp), 'running', new=property(lambda _self: True)):
            await self.app.handle_settings_message(None, message)
            self.assertTrue(self.sent[-1]['ok'], self.sent[-1])
            self.assertEqual(LiveSnapshotMixin.scene_environment(self.app)['DROPLOGIC_DASHBOARD_SCENE_PATH'], original)
            self.assertNotEqual(self.app.config.mcp.env['DROPLOGIC_DASHBOARD_SCENE_PATH'], original)
        self.app.mcp.start.assert_not_awaited()

    async def test_reveal_only_requested_secret_and_require_revision(self):
        state = self.app.settings_state()
        await self.app.handle_settings_message(None, {'type': 'settings_reveal', 'revision': state['revision'], 'path': ['ai', 'api_keys', 'shared']})
        self.assertEqual(self.sent[-1]['value'], 'old-private-key')
        self.assertNotIn('second-private-key', json.dumps(self.sent[-1]))
        await self.app.handle_settings_message(None, {'type': 'settings_reveal', 'revision': 'old', 'path': ['ai', 'api_keys', 'shared']})
        self.assertFalse(self.sent[-1]['ok'])

    async def test_api_tests_use_unsaved_key_without_saving_or_leaking_it(self):
        import httpx
        message = self.message('settings_test')
        message.update(target='api', profile_id='first')
        message['config']['ai']['api_keys']['shared'] = 'test-only-key'
        post = AsyncMock(return_value=SimpleNamespace(is_success=True, status_code=200, json=lambda: {'id': 'response-id', 'output': []}))
        client = SimpleNamespace(post=post)
        manager = AsyncMock(); manager.__aenter__.return_value = client
        before = self.path.read_bytes()
        with patch('httpx.AsyncClient', return_value=manager, create=True):
            await self.app.handle_settings_message(None, message)
        self.assertTrue(self.sent[-1]['ok'], self.sent[-1])
        self.assertEqual(post.call_args.kwargs['headers']['Authorization'], 'Bearer test-only-key')
        self.assertEqual(post.call_args.args[0], 'https://unit.invalid/v1/responses')
        self.assertEqual(self.path.read_bytes(), before)
        self.assertNotIn('test-only-key', json.dumps(self.sent[-1]))

    async def test_explicit_cache_probe_uses_unsaved_profile_without_mutating_mode(self):
        message = self.message('settings_test')
        message.update(target='explicit_cache', profile_id='first')
        message['config']['ai']['api_keys']['shared'] = 'test-only-key'
        message['config']['ai']['profiles'][0]['responses_cache_mode'] = 'implicit'
        before = self.path.read_bytes()
        with patch('backend.prompt_cache.test_explicit_cache_support', new=AsyncMock(return_value={
            'ok': False, 'supported': False, 'status': 'unsupported', 'message': 'Rejected.'})) as probe:
            await self.app.handle_settings_message(None, message)
        tested = probe.call_args.args[0]
        self.assertEqual(tested.api_key, 'test-only-key')
        self.assertEqual(tested.responses_cache_mode, 'implicit')
        self.assertEqual(self.sent[-1]['status'], 'unsupported')
        self.assertEqual(self.path.read_bytes(), before)
        self.assertNotIn('test-only-key', json.dumps(self.sent))
        self.app.mcp.call_tool.assert_not_awaited()

    async def test_webhook_test_uses_config_secret_without_saving(self):
        message = self.message('settings_test'); message['target'] = 'webhook'
        message['config']['protocol_webhook']['secret'] = 'test-hook-key'
        with patch('backend.webhook.ProtocolWebhook.send', new=AsyncMock(return_value={'ok': True, 'status_code': 200})) as send:
            await self.app.handle_settings_message(None, message)
        self.assertTrue(self.sent[-1]['ok'], self.sent[-1])
        self.assertEqual(send.call_args.kwargs['run_id'], 'settings-test')
        self.assertEqual(load_config(str(self.path), apply_environment=False).protocol_webhook.secret, 'hook-private-key')

    def test_webhook_destination_is_pinned_to_operator_config(self):
        message = self.message('settings_test')
        message['config']['protocol_webhook']['url'] = 'https://another.example.invalid/progress'
        with self.assertRaisesRegex(ValueError, 'private configuration'):
            self.app.settings_candidate(message)

    async def test_webhook_automatic_forwarding_is_opt_in_and_categories_are_independent(self):
        config = load_config(str(self.path), apply_environment=False)
        self.assertFalse(config.protocol_webhook.automatic_events_enabled)
        self.assertTrue(config.protocol_webhook.notify_start)
        self.assertFalse(self.app._automatic_webhook_category_enabled("start"))

        message = self.message()
        message["config"]["protocol_webhook"]["automatic_events_enabled"] = True
        message["config"]["protocol_webhook"]["notify_start"] = False
        message["config"]["protocol_webhook"]["notify_errors"] = True
        await self.app.handle_settings_message(None, message)
        self.assertTrue(self.sent[-1]["ok"], self.sent[-1])
        self.assertFalse(self.app._automatic_webhook_category_enabled("start"))
        self.assertTrue(self.app._automatic_webhook_category_enabled("errors"))

    async def test_network_exception_does_not_echo_credential(self):
        message = self.message('settings_test'); message.update(target='api', profile_id='first')
        self.app.test_settings_connection = AsyncMock(side_effect=RuntimeError('sensitive-key-in-error'))
        await self.app.handle_settings_message(None, message)
        self.assertFalse(self.sent[-1]['ok'])
        self.assertNotIn('sensitive-key', json.dumps(self.sent[-1]))

    def test_serialization_handles_nested_arrays_and_unicode(self):
        doc = {'arbitrary.key': 'line 1\n¡line 2!', 'table': {'models': [{'id': 'x', 'nested': {'v': True}, 'arr': [1, 0.25]}], 'optional': None}}
        saved = tomllib.loads(toml_document(doc))
        self.assertEqual(saved['arbitrary.key'], doc['arbitrary.key'])
        self.assertEqual(saved['table']['models'], doc['table']['models'])

    def test_legacy_files_and_environment_cannot_replace_primary_config(self):
        legacy = self.root / 'apis.local.json'
        legacy.write_text(json.dumps({'active_profile': 'bad', 'api_key': 'legacy-secret', 'profiles': []}))
        with patch.dict('os.environ', {'DASHBOARD_APIS_FILE': str(legacy), 'DASHBOARD_AI_CONFIG': str(legacy), 'DASHBOARD_AI_AUTH': str(legacy)}):
            cfg = load_config(str(self.path))
        self.assertEqual(cfg.ai.active_profile, 'first')
        self.assertEqual(cfg.ai.api_key, 'old-private-key')

    def test_invalid_settings_reject_before_writing(self):
        for edit in (
            lambda d: d['ai']['profiles'].append(dict(d['ai']['profiles'][0])),
            lambda d: d['protocol_webhook'].update(url='http://invalid.local'),
            lambda d: d.update(port=0),
            lambda d: d['ai'].update(max_context_tokens=10),
        ):
            raw = effective_document(self.app.config); edit(raw)
            with self.assertRaises(ValueError): validate_settings(raw, self.path)


    async def test_telegram_save_masks_token_and_restarts_only_its_adapter(self):
        from backend.telegram_bridge import TelegramBridge
        message = self.message()
        self.assertFalse(message["config"]["telegram"]["enabled"])
        message["config"]["telegram"].update(enabled=True, bot_token="fixture-bot-token", chat_id="123")
        old_bridge = self.app.telegram
        old_bridge.close = AsyncMock()
        self.app._telegram_running = True
        with patch.object(TelegramBridge, "start") as start:
            await self.app.handle_settings_message(None, message)
            self.assertTrue(self.sent[-1]["ok"], self.sent[-1])
            start.assert_called_once()
            old_bridge.close.assert_awaited_once()
            self.assertIsNot(self.app.telegram, old_bridge)
            self.assertIsNone(self.app.settings_state()["config"]["telegram"]["bot_token"])
            self.assertNotIn("fixture-bot-token", json.dumps(self.sent))
            self.assertEqual(load_config(str(self.path), apply_environment=False).telegram.bot_token,
                             "fixture-bot-token")
            bridge = self.app.telegram
            start.reset_mock()
            await self.app.handle_settings_message(None, self.message())
            self.assertIs(self.app.telegram, bridge)
            start.assert_not_called()
        self.app.mcp.start.assert_not_awaited()
        self.app.mcp.stop.assert_not_awaited()

    async def test_telegram_test_uses_unsaved_credentials_without_persisting(self):
        from backend.telegram_bridge import TelegramBridge
        message = self.message("settings_test")
        message["target"] = "telegram"
        message["config"]["telegram"].update(bot_token="unsaved-fixture-token", chat_id="123")
        before = self.path.read_bytes()
        received = []
        async def test_connection(bridge):
            received.append(bridge.config)
            return {"ok": True, "message": "Simulated Telegram response"}
        with patch.object(TelegramBridge, "test_connection", test_connection):
            await self.app.handle_settings_message(None, message)
        self.assertTrue(self.sent[-1]["ok"])
        self.assertEqual(received[0].bot_token, "unsaved-fixture-token")
        self.assertEqual(self.path.read_bytes(), before)
        self.assertFalse(self.app.telegram.enabled)

    def test_enabled_telegram_requires_positive_private_chat_and_token(self):
        for chat_id, token in (("", "fixture"), ("-123", "fixture"),
                               ("0", "fixture"), ("abc", "fixture"), ("123", "")):
            with self.subTest(chat_id=chat_id, token=token):
                raw = effective_document(self.app.config)
                raw["telegram"].update(enabled=True, chat_id=chat_id, bot_token=token)
                with self.assertRaisesRegex(ValueError, "private chat ID"):
                    validate_settings(raw, self.path)


if __name__ == '__main__':
    unittest.main()
