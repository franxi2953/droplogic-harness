"""The HTTP session identity stays stable across retries and growing context."""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

import httpx

from backend.ai_provider import AiProvider
from backend.config import AiConfig
from backend.prompt_cache import responses_session_headers, test_explicit_cache_support as probe


class SessionRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_native_stream_reuses_identity_after_retry_and_appending_history(self):
        received = []

        def handle(request):
            body = json.loads(request.content)
            self.assertEqual(request.headers.get("session_id"), request.headers.get("session-id"))
            received.append((request.headers.get("session-id"), body))
            if len(received) == 1:
                return httpx.Response(503, json={"error": {"message": "Retry test"}})
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=
                'data: {"type":"response.completed","response":{"id":"resp_test","status":"completed","output":[],"usage":{}}}\n\n')

        provider = AiProvider(AiConfig(api_key="unit-test-key", model="gpt-5.6-sol", base_url="https://unit.invalid/v1"))
        payload = {"model": "gpt-5.6-sol", "prompt_cache_key": "run-a:sol", "input": [{"role": "user", "content": "Evidence"}]}
        original = deepcopy(payload)
        real_client = httpx.AsyncClient
        with patch("backend.ai_provider.httpx.AsyncClient", side_effect=lambda **kwargs: real_client(transport=httpx.MockTransport(handle), **kwargs)), \
             patch("backend.ai_provider.provider_retry_delay_seconds", return_value=0):
            await provider._post_response(payload, max_attempts=2)
            self.assertEqual(payload, original)
            appended = deepcopy(payload)
            appended["input"].append({"role": "user", "content": "More evidence"})
            await provider._post_response(appended, max_attempts=1)
            other_run = deepcopy(appended)
            other_run["prompt_cache_key"] = "run-b:sol"
            await provider._post_response(other_run, max_attempts=1)
        self.assertEqual([key for key, _ in received], ["run-a:sol", "run-a:sol", "run-a:sol", "run-b:sol"])
        self.assertEqual(received[0][1], received[1][1])
        self.assertEqual(received[2][1]["input"], appended["input"])
        self.assertNotIn("previous_response_id", received[2][1])
        self.assertNotIn("conversation", received[2][1])

    async def test_settings_probe_sends_same_header_as_real_inference(self):
        requests = []

        def handle(request):
            requests.append(request)
            return httpx.Response(400, json={"error": {"message": "prompt_cache_breakpoint is not supported"}})

        real_client = httpx.AsyncClient
        with patch("backend.prompt_cache.httpx.AsyncClient", side_effect=lambda **kwargs: real_client(transport=httpx.MockTransport(handle), **kwargs)):
            await probe(AiConfig(api_key="unit-test-key", model="gpt-5.6-sol", base_url="https://unit.invalid/v1"))
        body = json.loads(requests[0].content)
        self.assertEqual(requests[0].headers["session-id"], body["prompt_cache_key"])
        self.assertEqual(requests[0].headers["session_id"], body["prompt_cache_key"])

    def test_requests_without_a_cache_identity_do_not_invent_one(self):
        for payload in ({}, {"prompt_cache_key": None}, {"prompt_cache_key": ""}):
            self.assertEqual(responses_session_headers(payload), {})
