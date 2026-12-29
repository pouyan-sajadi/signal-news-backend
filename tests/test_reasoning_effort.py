import json
import os
import unittest
from unittest.mock import patch

import httpx
from openai import AsyncOpenAI

os.environ.setdefault("LLM_API_KEY", "test-key")
os.environ.setdefault("LLM_BASE_URL", "https://example.invalid/v1")
os.environ.setdefault("LLM_MODEL", "test-model")

from app.providers.llm_client import AsyncLLMClient


class ReasoningEffortTests(unittest.IsolatedAsyncioTestCase):
    async def test_configured_level_is_sent_and_empty_level_is_omitted(self):
        bodies = []

        async def respond(request):
            bodies.append(json.loads(request.content))
            return httpx.Response(200, json={
                "id": "chatcmpl-test",
                "object": "chat.completion",
                "model": "test-model",
                "created": 0,
                "choices": [{"index": 0, "finish_reason": "stop",
                             "message": {"role": "assistant", "content": '{"ok": true}'}}],
            })

        for value, expected in [(None, None), (" ", None), ("low", "low"), (" XHIGH ", "xhigh")]:
            with self.subTest(value=value):
                async with AsyncOpenAI(
                    api_key="test-key",
                    base_url="https://example.invalid/v1",
                    http_client=httpx.AsyncClient(transport=httpx.MockTransport(respond)),
                ) as sdk:
                    with patch("app.providers.llm_client.AsyncOpenAI", return_value=sdk):
                        client = AsyncLLMClient("test-key", "https://example.invalid/v1", "test-model", value)
                    self.assertEqual(await client.chat("system", "user"), '{"ok": true}')
                if expected is None:
                    self.assertNotIn("reasoning_effort", bodies[-1])
                else:
                    self.assertEqual(bodies[-1]["reasoning_effort"], expected)
