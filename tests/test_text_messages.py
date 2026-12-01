"""Deliberate text survives sleep, disconnected sessions and reconnect readiness."""
import asyncio
import queue
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from main import JarvisLive

class TextMessageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.app = JarvisLive.__new__(JarvisLive)
        a = self.app
        a._text_commands = queue.Queue(maxsize=100)
        a._session_ready = asyncio.Event()
        a.session = None
        a._awake = False
        a._wake_enabled = True
        a._last_user_speech = 0
        a.ui = SimpleNamespace(muted=False, write_log=Mock(), set_state=Mock())
        a.request_reconnect = Mock()
        self.task = asyncio.create_task(a._process_text_commands())

    async def asyncTearDown(self):
        self.task.cancel()
        try:
            await self.task
        except asyncio.CancelledError:
            pass

    async def ready(self, session=None):
        a = self.app
        a.session = session or SimpleNamespace(send_client_content=AsyncMock())
        a._session_ready.set()
        await asyncio.sleep(.16)
        return a.session

    async def test_typed_message_wakes_and_waits_for_connection(self):
        a = self.app
        a._on_text_command("Hello Nova")
        self.assertTrue(a._awake)
        await asyncio.sleep(.12)
        self.assertEqual(a._text_commands.qsize(), 1)
        session = await self.ready()
        session.send_client_content.assert_awaited_once_with(
            turns={"role": "user", "parts": [{"text": "Hello Nova"}]},
            turn_complete=True)
        self.assertTrue(a._text_commands.empty())

    async def test_setup_session_is_not_ready_until_explicitly_published(self):
        a = self.app
        session = SimpleNamespace(send_client_content=AsyncMock())
        a.session = session
        a._on_text_command("Wait for startup")
        await asyncio.sleep(.15)
        session.send_client_content.assert_not_awaited()
        await self.ready(session)
        session.send_client_content.assert_awaited_once()

    async def test_order_is_preserved_across_reconnect(self):
        a = self.app
        a._on_text_command("first")
        a._on_text_command("second")
        async def disconnect(**kwargs):
            a._session_ready.clear()
            a.session = None
        first = SimpleNamespace(send_client_content=AsyncMock(side_effect=disconnect))
        await self.ready(first)
        self.assertEqual(a._text_commands.qsize(), 1)
        second = await self.ready()
        first.send_client_content.assert_awaited_once()
        second.send_client_content.assert_awaited_once_with(
            turns={"role": "user", "parts": [{"text": "second"}]},
            turn_complete=True)
        await asyncio.sleep(.15)
        second.send_client_content.assert_awaited_once()

    async def test_ambiguous_send_failure_is_visible_and_not_replayed(self):
        a = self.app
        a._on_text_command("restart something")
        session = SimpleNamespace(send_client_content=AsyncMock(side_effect=RuntimeError("closed")))
        await self.ready(session)
        await asyncio.sleep(.15)
        session.send_client_content.assert_awaited_once()
        a.request_reconnect.assert_called_once()
        self.assertTrue(any("could not be confirmed" in call.args[0]
                            for call in a.ui.write_log.call_args_list))

    async def test_dashboard_message_uses_same_wake_queue(self):
        a = self.app
        a._dashboard = SimpleNamespace(_command_queue=asyncio.Queue())
        relay = asyncio.create_task(a._process_dashboard_commands())
        try:
            await a._dashboard._command_queue.put("from phone")
            await asyncio.sleep(.05)
            self.assertTrue(a._awake)
            self.assertEqual(a._text_commands.qsize(), 1)
            session = await self.ready()
            session.send_client_content.assert_awaited_once_with(
                turns={"role": "user", "parts": [{"text": "from phone"}]},
                turn_complete=True)
        finally:
            relay.cancel()
            try:
                await relay
            except asyncio.CancelledError:
                pass

    async def test_blank_and_full_queue_are_explicit(self):
        a = self.app
        self.assertFalse(a._submit_text_command("  "))
        self.assertFalse(a._awake)
        for index in range(100):
            a._text_commands.put_nowait(("desktop", str(index)))
        self.assertFalse(a._submit_text_command("overflow"))
        self.assertIn("not sent", a.ui.write_log.call_args.args[0])

if __name__ == "__main__":
    unittest.main()
