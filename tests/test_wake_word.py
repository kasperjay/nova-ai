"""Nova wake phrase and audio pipeline regression checks."""
import os
from pathlib import Path
import threading
import time
import unittest
import wave
from core.wake_word import WakeWordDetector, is_ready, matches_wake_result

def result(text, confidence=1.0):
    return {"text": text, "result": [
        {"word": word, "conf": confidence} for word in text.split()]}

class WakeMatchingTests(unittest.TestCase):
    def test_both_phrases(self):
        for text in ("nova", "hey nova", "nova what time is it", "well hey nova", "okay nova"):
            self.assertTrue(matches_wake_result(result(text)), text)

    def test_unrelated_and_substring_speech(self):
        for text in ("hey jarvis", "supernova", "no thanks", "innovation"):
            self.assertFalse(matches_wake_result(result(text)), text)

    def test_uncertain_or_missing_words(self):
        self.assertFalse(matches_wake_result(result("nova", .5)))
        self.assertFalse(matches_wake_result({"text": "nova"}))
        self.assertFalse(matches_wake_result({}))
        mixed = result("hey nova")
        mixed["result"][1]["conf"] = .2
        self.assertFalse(matches_wake_result(mixed))

@unittest.skipUnless(is_ready(), "Offline model not installed")
class WakeAudioTests(unittest.TestCase):
    def test_audio_queue_reset_stop_and_restart(self):
        import numpy as np
        directory = Path(os.environ["TEMP"]) / "nova-wake-tests"
        if not (directory / "0.wav").exists():
            self.skipTest("Synthesize Nova test recordings first")
        events = []
        changed = threading.Event()
        def detected():
            events.append(time.monotonic())
            changed.set()
        detector = WakeWordDetector(detected)
        self.assertTrue(detector.start())
        try:
            for index, expected in ((0, True), (3, False), (1, True), (5, False)):
                detector.reset()
                changed.clear()
                before = len(events)
                with wave.open(str(directory / f"{index}.wav"), "rb") as stream:
                    self.assertEqual(stream.getframerate(), 16000)
                    audio = stream.readframes(stream.getnframes()) + bytes(64000)
                samples = np.frombuffer(audio, dtype="<i2")
                for pos in range(0, len(samples), 1024):
                    detector.feed(samples[pos:pos + 1024])
                    time.sleep(.025)
                if expected:
                    self.assertTrue(changed.wait(3), f"Expected wake for audio {index}")
                    self.assertEqual(len(events), before + 1)
                else:
                    self.assertFalse(changed.wait(.5), f"Unexpected wake for audio {index}")
            detector.stop()
            self.assertFalse(detector.ready)
            self.assertFalse(detector._thread.is_alive())
            self.assertTrue(detector.start())
            self.assertTrue(detector.ready)
        finally:
            detector.stop()
if __name__ == "__main__":
    unittest.main()
