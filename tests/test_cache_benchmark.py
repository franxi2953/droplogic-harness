from copy import deepcopy
import unittest

from scripts.benchmark_context_cache import reconstruct, responses_baseline
from backend.anthropic_cache import cached_messages_payload


class CacheBenchmarkTests(unittest.TestCase):
    def test_replay_preserves_schema_and_goal_and_moves_only_volatile_guides(self):
        captured = {"model": "claude", "max_tokens": 8192, "thinking": {"type": "adaptive"},
                    "system": [{"type": "text", "text": "RULES", "cache_control": {"type": "ephemeral"}},
                               {"type": "text", "text": "CURRENT_OPERATING_GUIDES (current selection):\nGUIDE"}],
                    "tools": [{"name": "act", "input_schema": {"type": "object", "properties": {}}}],
                    "messages": [{"role": "user", "content": [{"type": "text", "text": "GOAL"},
                                   {"type": "text", "text": "CURRENT_STATE: frame=380"}]}]}
        old = deepcopy(captured)
        result = reconstruct(captured, ttl="1h", automatic=False, variant="candidate")
        self.assertEqual(captured, old)
        self.assertEqual(result["tools"][0]["input_schema"], captured["tools"][0]["input_schema"])
        self.assertEqual(result["messages"][0]["content"][0]["text"], "GOAL")
        self.assertNotIn("GUIDE", result["system"][0]["text"])
        self.assertIn("GUIDE", result["system"][1]["text"])
        self.assertNotIn("GUIDE", result["messages"][-1]["content"][-1]["text"])

    def test_responses_baseline_does_not_transplant_anthropic_thinking_signatures(self):
        messages = [{"role": "user", "content": [{"type": "text", "text": "GOAL"}]},
                    {"role": "assistant", "content": [{"type": "thinking", "thinking": "private", "signature": "claude-only"},
                        {"type": "tool_use", "name": "act", "id": "call-1", "input": {}}]},
                    {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "call-1", "content": "ok"}]}]
        source = cached_messages_payload(model="test", system="rules", tools=[], transcript=messages, volatile_text="state")
        result = responses_baseline(source)
        self.assertNotIn("claude-only", str(result))
        self.assertNotIn("private", str(result))
        self.assertEqual([i["call_id"] for i in result["input"] if "call_id" in i], ["call-1", "call-1"])
