import asyncio
import sys
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend import mcp_client as mcp_client_module
from backend.mcp_client import McpStdioClient


class SessionLifetimeTests(unittest.IsolatedAsyncioTestCase):
    @unittest.skipIf(
        mcp_client_module.StdioServerParameters is object,
        "The real MCP SDK is not installed in this test environment.",
    )
    async def test_real_stdio_session_survives_agent_cancellation_and_restarts(self):
        fixture = Path(__file__).parent / "fixtures" / "mcp_lifecycle_server.py"
        client = McpStdioClient(sys.executable, [str(fixture)])
        started = asyncio.Event()

        async def agent():
            await client.start()
            started.set()
            await asyncio.Event().wait()

        task = asyncio.create_task(agent())
        try:
            await asyncio.wait_for(started.wait(), timeout=15)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            result = await asyncio.wait_for(client.call_tool("ping"), timeout=10)
            self.assertFalse(result.get("isError", False), result)
            self.assertEqual(result["content"][0]["text"], "pong")
            await asyncio.wait_for(client.stop(), timeout=10)
            self.assertFalse(client.running)
            await asyncio.wait_for(client.start(), timeout=15)
            result = await asyncio.wait_for(client.call_tool("ping"), timeout=10)
            self.assertEqual(result["content"][0]["text"], "pong")
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await asyncio.wait_for(client.stop(), timeout=10)

    async def test_cancelling_starting_agent_does_not_destroy_session(self):
        owners = []
        initialized = asyncio.Event()

        @asynccontextmanager
        async def stdio(*args, **kwargs):
            owner = asyncio.current_task()
            owners.append(owner)
            try:
                yield (object(), object())
            finally:
                self.assertIs(asyncio.current_task(), owner)
                owners.remove(owner)

        class Session:
            async def __aenter__(self):
                self.owner = asyncio.current_task()
                return self
            async def __aexit__(self, *args):
                if asyncio.current_task() is not self.owner:
                    raise AssertionError("session exited from a different task")
            async def initialize(self):
                initialized.set()
            async def call_tool(self, name, arguments, **kwargs):
                return {"ok": True}

        client = McpStdioClient("unused", [])
        with (
            patch('backend.mcp_client.stdio_client', stdio),
            patch('backend.mcp_client.ClientSession', lambda *a, **k: Session()),
            patch(
                'backend.mcp_client.StdioServerParameters',
                lambda **kwargs: SimpleNamespace(**kwargs),
            ),
        ):
            async def agent():
                await client.start()
                await asyncio.Event().wait()
            task = asyncio.create_task(agent())
            await initialized.wait()
            await asyncio.sleep(0)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertTrue(client.running)
            self.assertEqual(await client.call_tool('executor_status'), {"ok": True})
            await client.stop()
            self.assertFalse(client.running)
            self.assertEqual(owners, [])

    async def test_empty_transport_error_has_exception_type(self):
        class Session:
            async def call_tool(self, *args, **kwargs):
                raise AssertionError()
        client = McpStdioClient("unused", [])
        client._session = Session()
        with self.assertRaisesRegex(RuntimeError, r"MCP executor_status failed: AssertionError"):
            await client.call_tool("executor_status")
