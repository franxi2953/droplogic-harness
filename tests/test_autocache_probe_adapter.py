from copy import deepcopy
import unittest
from scripts.autocache_probe_adapter import apply_markers, without_markers


class AutoCacheAdapterTests(unittest.TestCase):
    def payload(self):
        return {'model': 'claude', 'thinking': {'type': 'adaptive'},
                'tool_choice': {'type': 'auto'}, 'metadata': {'user_id': 'test'},
                'tools': [{'name': 'status', 'input_schema': {'properties': {'cache_control': {'type': 'string'}}}}],
                'messages': [{'role': 'assistant', 'content': [
                    {'type': 'thinking', 'thinking': 'retained', 'signature': 'signed'},
                    {'type': 'text', 'text': 'Hello'}]}]}

    def test_preserves_modern_fields_and_nested_schema(self):
        original = self.payload()
        lossy = {'messages': [{'role': 'assistant', 'content': [
            {'type': 'thinking'}, {'type': 'text', 'text': 'Hello',
                'cache_control': {'type': 'ephemeral', 'ttl': '1h'}}]}]}
        result = apply_markers(original, lossy)
        self.assertEqual(without_markers(result), original)
        self.assertEqual(original, self.payload())
        self.assertEqual(result['messages'][0]['content'][1]['cache_control']['ttl'], '1h')

    def test_refuses_changed_content(self):
        original = self.payload()
        changed = deepcopy(original)
        changed['messages'][0]['content'][1].update(text='Changed', cache_control={'type': 'ephemeral', 'ttl': '1h'})
        with self.assertRaisesRegex(ValueError, 'changed cache target'):
            apply_markers(original, changed)

    def test_removes_only_protocol_cache_markers(self):
        original = self.payload()
        original['cache_control'] = {'type': 'ephemeral'}
        original['tools'][0]['cache_control'] = {'type': 'ephemeral'}
        result = without_markers(original)
        self.assertNotIn('cache_control', result)
        self.assertNotIn('cache_control', result['tools'][0])
        self.assertIn('cache_control', result['tools'][0]['input_schema']['properties'])
