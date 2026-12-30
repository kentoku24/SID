import os
import sys
import unittest
from unittest.mock import patch

from aiohttp import ClientSession, web

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "sid"))

from agent import Agent, llm_headers


class AgentLlmHeaderTest(unittest.TestCase):
    def test_opencode_session_header_is_provider_specific(self):
        positive = [
            "https://opencode.ai/inference/go/openai/v1",
            "https://OPENCODE.AI/inference/go/openai/v1",
            "https://opencode.ai./inference/go/openai/v1",
            "https://api.opencode.ai/inference/go/openai/v1",
        ]
        for url in positive:
            with self.subTest(url=url), patch("agent.LLM_URL", url), patch("agent.LLM_KEY", "test-key"):
                self.assertEqual(llm_headers("ses_test")["x-opencode-session"], "ses_test")

        negative = [
            "http://127.0.0.1:8101/v1",
            "https://example.com/proxy/opencode.ai/v1",
            "https://evilopencode.ai/inference/go/openai/v1",
            "https://opencode.ai.evil.example/inference/go/openai/v1",
        ]
        for url in negative:
            with self.subTest(url=url), patch("agent.LLM_URL", url), patch("agent.LLM_KEY", "test-key"):
                self.assertNotIn("x-opencode-session", llm_headers("ses_test"))


class AgentLlmTest(unittest.IsolatedAsyncioTestCase):
    async def test_completion_headers_and_streaming(self):
        captured = {}

        async def complete(request):
            captured.update(request.headers)
            body = ('data: {"choices":[{"delta":{"content":"ok"}}]}\n\n'
                    'data: {"choices":[{"delta":{},"finish_reason":"stop"}],"usage":{}}\n\n'
                    'data: [DONE]\n\n')
            return web.Response(text=body, content_type="text/event-stream")

        app = web.Application()
        app.add_routes([web.post("/v1/chat/completions", complete)])
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        try:
            url = f"http://127.0.0.1:{port}/v1"
            with patch("agent.LLM_URL", url), patch("agent.LLM_KEY", "test-key"):
                agent = Agent(None, None)
                session = agent.llm_session
                async with ClientSession() as http:
                    result = await agent._complete(http, [])
                self.assertEqual(result["choices"][0]["message"]["content"], "ok")
                self.assertEqual(captured.get("Authorization"), "Bearer test-key")
                self.assertNotIn("x-opencode-session", captured)
                self.assertEqual(captured.get("User-Agent"), "SID/1.0")
                agent.reset()
                self.assertNotEqual(agent.llm_session, session)
        finally:
            await runner.cleanup()


if __name__ == "__main__":
    unittest.main()
