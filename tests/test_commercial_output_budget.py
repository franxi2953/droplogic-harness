"""Main commercial requests leave the output budget to the provider."""
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from backend.ai_provider import AiProvider
from backend.anthropic_cache import cached_messages_payload
from backend.config import AiConfig


CAP_FIELDS = {"max_tokens", "max_output_tokens", "max_completion_tokens"}


class CommercialOutputBudgetTests(unittest.IsolatedAsyncioTestCase):
    def assert_no_cap(self, payload):
        self.assertFalse(CAP_FIELDS.intersection(payload), payload)

    def test_legacy_anthropic_payload_has_no_output_cap(self):
        payload = cached_messages_payload(
            model="anthropic/claude-opus-5.5", system="Rules", tools=[],
            transcript=[{"role": "user", "content": "Hello"}], volatile_text="State",
        )
        self.assert_no_cap(payload)

    async def test_main_requests_have_no_cap_across_transports_and_turns(self):
        for wire_api, model, method, response in (
            ("anthropic_messages", "anthropic/claude-opus-5.5", "_post_anthropic_message",
             {"content": [{"type": "text", "text": "Done."}], "stop_reason": "end_turn", "usage": {}}),
            ("responses", "gpt-6-sol", "_post_response",
             {"output": [{"type": "message", "role": "assistant", "content": [
                 {"type": "output_text", "text": "Done."}]}], "usage": {}}),
        ):
            with self.subTest(wire_api=wire_api):
                provider = AiProvider(AiConfig(
                    context_engine="heap", wire_api=wire_api, model=model,
                    api_key="test", base_url="https://example.invalid/v1",
                ))
                requests = []

                async def post(payload, **kwargs):
                    requests.append(deepcopy(payload))
                    return deepcopy(response)

                async def no_tools(*args):
                    self.fail("No tool execution is needed")

                async def stream_post(_provider, payload, *args, **kwargs):
                    return await post(payload, **kwargs)

                setattr(provider, method, post)
                await provider.ask("Inspect the log", [])
                with tempfile.TemporaryDirectory() as directory, patch(
                    "backend.heap_provider.post_claude_stream", stream_post
                ):
                    options = dict(
                        response_session_path=Path(directory) / "run.json",
                        response_session_key="run", response_session_profile_id="commercial",
                        current_state_provider=lambda: {},
                    )
                    await provider.ask_with_tools("First request", [], [], no_tools, **options)
                    await provider.ask_with_tools("Continue", [], [], no_tools, **options)
                self.assertEqual(len(requests), 3)
                for payload in requests:
                    self.assert_no_cap(payload)
