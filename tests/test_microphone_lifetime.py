"""Microphone capture survives cloud sessions, device changes and stale queues."""
import asyncio
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
import numpy as np
from main import JarvisLive


class MicrophoneLifetimeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.app = JarvisLive.__new__(JarvisLive)
        a = self.app
        a._mic_task = None
        a._mic_restart = threading.Event()
        a._mic_active = False
        a._mic_last_frame = 0
        a._wake_enabled = True
        a._awake = False
        a._wake_detector = SimpleNamespace(feed=Mock(), reset=Mock(), ready=True)
        a.ui = SimpleNamespace(write_log=Mock(), muted=False)
        a.session = object()
        a.out_queue = asyncio.Queue(maxsize=1)
        self.streams = []
        streams = self.streams

        class Stream:
            def __init__(self, **kw):
                self.callback = kw["callback"]
                self.active = False
                streams.append(self)
            def __enter__(self):
                self.active = True
                return self
            def __exit__(self, *args):
                self.active = False

        self.patches = [
            patch("main.sd.InputStream", Stream),
            patch("main.audio_devices.resolve", return_value=0),
            patch("main.get_input_device", return_value="Test microphone"),
        ]
        for item in self.patches:
            item.start()

    async def asyncTearDown(self):
        task = self.app._mic_task
        if task:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        for item in self.patches:
            item.stop()

    def frame(self):
        self.streams[-1].callback(np.zeros((1024, 1), dtype=np.int16), 1024, None, None)

    async def test_local_frames_continue_across_cloud_reconnects(self):
        a = self.app
        task = a._ensure_microphone_task()
        await asyncio.sleep(.02)
        for _ in range(3):
            a.session = None
            a.out_queue = None
            self.assertIs(a._ensure_microphone_task(), task)
            self.frame()
            a.session = object()
            a.out_queue = asyncio.Queue()
            self.frame()
        self.assertEqual(len(self.streams), 1)
        self.assertEqual(a._wake_detector.feed.call_count, 6)
        self.assertTrue(a._mic_active)

    async def test_device_change_reopens_capture(self):
        a = self.app
        a._ensure_microphone_task()
        await asyncio.sleep(.02)
        original = self.streams[0]
        a._mic_restart.set()
        await asyncio.sleep(.15)
        self.assertFalse(original.active)
        self.assertEqual(len(self.streams), 2)
        self.assertTrue(a._mic_active)
        self.frame()
        a._wake_detector.feed.assert_called_once()

    async def test_stale_audio_is_not_sent_after_reconnection(self):
        a = self.app
        old = a.out_queue
        a.session = None
        a._queue_mic_audio(b"old", old)
        self.assertTrue(old.empty())
        a.session = object()
        a.out_queue = asyncio.Queue(maxsize=1)
        a._queue_mic_audio(b"old", old)
        self.assertTrue(a.out_queue.empty())
        a._queue_mic_audio(b"current", a.out_queue)
        self.assertEqual(a.out_queue.get_nowait()["data"], b"current")
        a._queue_mic_audio(b"first", a.out_queue)
        a._queue_mic_audio(b"overflow", a.out_queue)
        self.assertEqual(a.out_queue.qsize(), 1)


if __name__ == "__main__":
    unittest.main()
