"""Recorded-audio wake checks after preceding speech, long decoding, and reuse."""
import os
from pathlib import Path
import threading
import time
import unittest
import wave
import numpy as np
from core.wake_word import WakeWordDetector, is_ready


@unittest.skipUnless(is_ready(), "Offline model missing")
class WakeContinuityTests(unittest.TestCase):
    def test_wake_after_other_speech_and_long_continuous_audio(self):
        folder = Path(os.environ["TEMP"]) / "nova-wake-tests"
        if not (folder / "continuous.wav").exists():
            self.skipTest("Generate the regression recordings first")
        signal = threading.Event()
        detections = []
        def wake():
            detections.append(time.monotonic())
            signal.set()
        detector = WakeWordDetector(wake)
        self.assertTrue(detector.start())
        try:
            for filename in ("prefix.wav", "continuous.wav", "0.wav", "1.wav"):
                signal.clear()
                detector.reset()
                previous = len(detections)
                with wave.open(str(folder / filename), "rb") as recording:
                    audio = recording.readframes(recording.getnframes())
                samples = np.frombuffer(audio + bytes(32000), dtype="<i2")
                for offset in range(0, len(samples), 1024):
                    while detector._queue.qsize() > 30:
                        time.sleep(.005)
                    detector.feed(samples[offset:offset + 1024])
                    time.sleep(.005)
                self.assertTrue(signal.wait(5), filename)
                # Finish processing this utterance before sleeping again.
                time.sleep(.2)
                self.assertEqual(len(detections), previous + 1, filename)
                print("Verified repeated wake:", filename, detector.diagnostics())
                time.sleep(2.05)
            for index in range(8):
                filename = f"negative-{index}.wav"
                if not (folder / filename).exists():
                    continue
                signal.clear()
                detector.reset()
                with wave.open(str(folder / filename), "rb") as recording:
                    audio = recording.readframes(recording.getnframes())
                samples = np.frombuffer(audio + bytes(64000), dtype="<i2")
                for offset in range(0, len(samples), 1024):
                    while detector._queue.qsize() > 30:
                        time.sleep(.005)
                    detector.feed(samples[offset:offset + 1024])
                    time.sleep(.005)
                deadline = time.monotonic() + 4
                while detector._queue.qsize() and time.monotonic() < deadline:
                    time.sleep(.02)
                self.assertFalse(signal.wait(.25), f"False wake: {filename}")
                print("Rejected lookalike:", filename)
        finally:
            detector.stop()

if __name__ == "__main__":
    unittest.main()
