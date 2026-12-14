import asyncio
import sys
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend import mcp_client as mcp_client_module
from backend.mcp_client import McpStdioClient, PriorityMcpLock


class PriorityMcpLockTests(unittest.IsolatedAsyncioTestCase):
    async def test_stage_call_runs_before_waiting_normal_calls(self):
        lock = PriorityMcpLock()
        order = []
        async with lock.priority(10):
            async def call(label, priority):
                async with lock.priority(priority):
                    order.append(label)
            normal = asyncio.create_task(call("normal", 10))
            await asyncio.sleep(0)
            stage = asyncio.create_task(call("stage", 0))
            await asyncio.sleep(0)
        await asyncio.gather(normal, stage)
        self.assertEqual(order, ["stage", "normal"])

    async def test_cancelled_waiter_does_not_hold_queue(self):
        lock = PriorityMcpLock()
        async with lock.priority(10):
            waiter = asyncio.create_task(lock.priority(0).__aenter__())
            await asyncio.sleep(0)
            waiter.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await waiter
        async with asyncio.timeout(1):
            async with lock.priority(10):
                pass


class SessionLifetimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_stage_move_does_not_wait_for_output_configuration(self):
        calls = []

        class Session:
            async def call_tool(self, name, arguments, **kwargs):
                calls.append(name)
                return {"ok": True}

        client = McpStdioClient("unused", [])
        client._session = Session()
        client.run_output_provider = lambda: ("captures", "logs")
        await client.call_tool("move_stage", {"position": {"X": 10}})
        self.assertEqual(calls, ["move_stage"])
        await client.call_tool("executor_status")
        self.assertEqual(calls, ["move_stage", "configure_run_output", "executor_status"])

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


class LateResponseTests(unittest.IsolatedAsyncioTestCase):
    async def check_response(self, *, close_sender=False, close_receiver=False):
        import anyio
        from mcp.shared.message import SessionMessage
        from mcp.types import JSONRPCMessage, JSONRPCResponse
        send, receive = anyio.create_memory_object_stream(1)
        self.addAsyncCleanup(send.aclose)
        self.addAsyncCleanup(receive.aclose)
        session = mcp_client_module.ClientSession(None, None)
        session._response_streams[7] = send
        if close_sender:
            await send.aclose()
        if close_receiver:
            await receive.aclose()
        message = SessionMessage(JSONRPCMessage(JSONRPCResponse(jsonrpc="2.0", id=7, result={})))
        await session._handle_response(message)
        return receive

    async def test_response_for_cancelled_receiver_does_not_end_session(self):
        await self.check_response(close_receiver=True)

    async def test_other_closed_transport_errors_are_not_swallowed(self):
        from anyio import ClosedResourceError
        with self.assertRaises(ClosedResourceError):
            await self.check_response(close_sender=True)

    async def test_response_for_open_receiver_is_delivered(self):
        receive = await self.check_response()
        self.assertEqual((await receive.receive()).result, {})
