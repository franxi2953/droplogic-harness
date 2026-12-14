"""Offline regression tests for the private Telegram transport and matrix view."""
import asyncio
import html
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from PIL import Image

from backend.config import TelegramConfig
from backend.matrix_telegram_image import render_matrix_scene
from backend.telegram_bridge import TelegramBridge


class TelegramBridgeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.on_message = AsyncMock(return_value="Queued")
        self.on_callback = AsyncMock(return_value="Selected")
        self.bridge = TelegramBridge(
            TelegramConfig(enabled=True, bot_token="fixture-token", chat_id="123"),
            Path(self.temp.name), self.on_message, self.on_callback,
        )
        # Default deny: no test may contact the real Telegram API.
        self.client = patch("backend.telegram_bridge.httpx.AsyncClient", autospec=True).start()
        self.addCleanup(patch.stopall)

    def message(self, **fields):
        return {"message": {"chat": {"id": 123, "type": "private"},
                            "from": {"id": 123}, "text": " Continue ", **fields}}

    async def test_only_configured_user_in_private_chat_can_route_messages(self):
        for fields in ({"chat": {"id": 456, "type": "private"}},
                       {"chat": {"id": 123, "type": "group"}},
                       {"from": {"id": 456}}, {"text": " "}):
            self.assertIsNone(await self.bridge._handle_update(self.message(**fields)))
        self.on_message.assert_not_awaited()
        result = await self.bridge._handle_update(self.message(
            reply_to_message={"caption": "DropLogic\nRun: run-fixture\nImage"}))
        self.assertEqual(result, "Queued")
        self.on_message.assert_awaited_once_with("Continue", "run-fixture")

    async def test_callback_checks_sender_and_preserves_run_and_message(self):
        query = {"id": "query-fixture", "data": "m:s:fixture", "from": {"id": 456},
                 "message": {"message_id": 7, "chat": {"id": 123, "type": "private"},
                             "text": "Run: <code>run-fixture</code>"}}
        self.bridge._answer_callback = AsyncMock()
        await self.bridge._handle_update({"callback_query": query})
        self.on_callback.assert_not_awaited()
        query["from"]["id"] = 123
        await self.bridge._handle_update({"callback_query": query})
        self.on_callback.assert_awaited_once_with("m:s:fixture", "run-fixture", 7)
        self.bridge._answer_callback.assert_awaited_once_with("query-fixture", "Selected")

    async def test_formatted_messages_escape_and_chunk_without_losing_text(self):
        self.bridge._send_payload = AsyncMock()
        body = "<&>" * 2000
        await self.bridge.send_formatted("A&B", "run-fixture", body, force_reply=True)
        payloads = [call.args[1] for call in self.bridge._send_payload.await_args_list]
        self.assertGreater(len(payloads), 1)
        restored = []
        for payload in payloads:
            self.assertLessEqual(len(payload["text"]), 3900)
            self.assertTrue(payload["reply_markup"]["force_reply"])
            prefix, chunk = payload["text"].split("\n\n", 1)
            self.assertIn("A&amp;B", prefix)
            self.assertEqual(payload["parse_mode"], "HTML")
            restored.append(html.unescape(chunk))
        self.assertEqual("".join(restored), body)

    async def test_test_connection_sanitizes_transport_errors(self):
        self.bridge._call = AsyncMock(side_effect=httpx.ConnectError("fixture-token in URL"))
        result = await self.bridge.test_connection()
        self.assertFalse(result["ok"])
        self.assertNotIn("fixture-token", str(result))

    async def test_disabled_bridge_and_invalid_photo_do_not_send(self):
        self.bridge.config.enabled = False
        await self.bridge.send_text("ignored")
        await self.bridge.send_photo("run-fixture", b"ignored")
        self.client.assert_not_called()
        self.bridge.config.enabled = True
        for image in (b"", b"x" * 10_000_001):
            with self.assertRaises(ValueError):
                await self.bridge.send_photo("run-fixture", image)
        self.client.assert_not_called()

    def test_offset_is_persisted_without_token_in_filename(self):
        self.assertIsNone(self.bridge._read_offset())
        self.bridge._save_offset(42)
        self.assertEqual(self.bridge._read_offset(), 42)
        self.assertNotIn(self.bridge.config.bot_token, self.bridge.offset_path.name)
        self.bridge.offset_path.write_text("corrupt")
        self.assertIsNone(self.bridge._read_offset())

    async def test_start_is_idempotent_and_close_cancels_polling(self):
        started = asyncio.Event()
        async def poll():
            started.set()
            await asyncio.Event().wait()
        self.bridge._poll = poll
        self.bridge.start()
        task = self.bridge.task
        self.bridge.start()
        self.assertIs(self.bridge.task, task)
        await started.wait()
        await self.bridge.close()
        self.assertTrue(task.cancelled())
        self.assertIsNone(self.bridge.task)

    async def test_poll_skips_old_messages_and_persists_processed_offset(self):
        self.bridge._handle_update = AsyncMock(return_value=None)
        self.bridge._call = AsyncMock(side_effect=[True, [
            {"update_id": 10, "message": {"date": 99}},
            {"update_id": 11, "message": {"date": 100}},
        ], asyncio.CancelledError()])
        with patch("backend.telegram_bridge.time.time", return_value=100):
            with self.assertRaises(asyncio.CancelledError):
                await self.bridge._poll()
        self.bridge._handle_update.assert_awaited_once_with(
            {"update_id": 11, "message": {"date": 100}})
        self.assertEqual(self.bridge._read_offset(), 12)


class MatrixImageTests(unittest.TestCase):
    def test_png_uses_same_row_and_column_orientation_as_dashboard(self):
        data = render_matrix_scene({"available": True, "matrix": {
            "shape": [4, 4], "rows": {"0": [[0, 0]], "3": [[2, 2]]}, "active_count": 2}})
        image = Image.open(BytesIO(data))
        self.assertEqual(image.format, "PNG")
        self.assertEqual(image.size, (1080, 1138))
        # Row 0 is rightmost, column 0 is topmost; cells are 234px wide.
        self.assertEqual(image.getpixel((891, 247)), (61, 159, 192))
        self.assertEqual(image.getpixel((189, 715)), (61, 159, 192))
        self.assertNotEqual(image.getpixel((189, 247)), (61, 159, 192))

    def test_unavailable_and_invalid_scenes_are_rejected(self):
        for scene in ({}, {"available": False}, {"available": True, "matrix": {}},
                      {"available": True, "matrix": {"shape": [513, 4]}}):
            with self.subTest(scene=scene), self.assertRaises(ValueError):
                render_matrix_scene(scene)
