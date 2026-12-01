"""Local, offline wake detection for 'Nova' and 'Hey Nova'.

Vosk is optional and loaded only on the detector's worker thread. Microphone
callbacks only copy and enqueue PCM; sleeping audio is never sent to a service.
A full-vocabulary decoder and word confidence avoid forcing unrelated speech
into a tiny wake-only grammar. Stable partial words allow detection before an utterance ends.
"""
from __future__ import annotations

import importlib.util
import json
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path
from typing import Callable

WAKE_PHRASES = ("hey nova", "nova")
SAMPLE_RATE = 16000
DEFAULT_THRESHOLD = 0.60
MODEL_NAME = "vosk-model-small-en-us-0.15"
MODEL_URL = f"https://alphacephei.com/vosk/models/{MODEL_NAME}.zip"
MODELS_DIR = Path(__file__).resolve().parents[1] / "config" / "models"
MODEL_DIR = MODELS_DIR / MODEL_NAME
_MODEL_FILES = ("am/final.mdl", "conf/model.conf", "graph/HCLr.fst", "graph/Gr.fst")
_INSTALL_LOCK = threading.Lock()


def is_installed() -> bool:
    try:
        return importlib.util.find_spec("vosk") is not None
    except Exception:
        return False


def is_ready() -> bool:
    """Cheap filesystem check: never import a model on the Qt thread."""
    try:
        return is_installed() and all(
            (MODEL_DIR / name).is_file() and (MODEL_DIR / name).stat().st_size > 0
            for name in _MODEL_FILES
        )
    except OSError:
        return False


def install_and_download(logger: Callable[[str], None] = print,
                         notify: Callable[[str], None] | None = None) -> tuple[bool, str]:
    """Install the optional recognizer and model; report every failure."""
    tell = notify or (lambda message: None)
    try:
        with _INSTALL_LOCK:
            if not is_installed():
                logger("Nova wake word: installing local speech recognition...")
                tell("Installing Nova wake recognition (one-time)...")
                result = subprocess.run(
                    [sys.executable, "-m", "pip", "install", "vosk>=0.3.45,<0.4"],
                    capture_output=True, text=True, encoding="utf-8",
                    errors="replace", timeout=300,
                )
                if result.returncode:
                    detail = (result.stderr or result.stdout).strip()
                    logger(detail)
                    return False, f"Recognizer install failed: {detail[-200:]}"
            if not is_ready():
                import requests
                logger(f"Nova wake word: downloading {MODEL_NAME}...")
                tell("Downloading the offline Nova speech model (about 40 MB)...")
                MODELS_DIR.mkdir(parents=True, exist_ok=True)
                with tempfile.TemporaryDirectory(prefix="nova-", dir=MODELS_DIR) as temp:
                    staging = Path(temp)
                    archive = staging / "model.zip"
                    with requests.get(MODEL_URL, stream=True, timeout=(15, 120)) as response:
                        response.raise_for_status()
                        with archive.open("wb") as output:
                            for chunk in response.iter_content(1024 * 1024):
                                output.write(chunk)
                    with zipfile.ZipFile(archive) as bundle:
                        for member in bundle.infolist():
                            target = (staging / member.filename).resolve()
                            if not target.is_relative_to(staging.resolve()):
                                raise ValueError("Unsafe path in model archive")
                        bundle.extractall(staging)
                    downloaded = staging / MODEL_NAME
                    if not all((downloaded / name).is_file() for name in _MODEL_FILES):
                        raise ValueError("The downloaded model is incomplete")
                    if MODEL_DIR.exists():
                        MODEL_DIR.rename(MODELS_DIR / f"{MODEL_NAME}-incomplete-{time.time_ns()}")
                    downloaded.rename(MODEL_DIR)
            if not is_ready():
                return False, "The Nova speech model is not ready."
            logger("Nova wake word: model installed.")
            return True, "Ready. Say 'Hey Nova' or 'Nova'."
    except Exception as exc:
        logger(f"Nova wake word setup failed: {exc}")
        return False, f"Nova wake setup failed: {exc}"


def matches_wake_result(result: dict, threshold: float = DEFAULT_THRESHOLD,
                        phrases: tuple[str, ...] = WAKE_PHRASES) -> bool:
    """Match exact wake words anywhere in a segment, never inside another word."""
    words = result.get("result") or []
    text = re.findall(r"[a-z]+", str(result.get("text", "")).lower())
    for phrase in phrases:
        expected = phrase.split()
        for offset in range(len(text) - len(expected) + 1):
            if text[offset:offset + len(expected)] != expected:
                continue
            if len(words) < offset + len(expected):
                continue
            try:
                if all(
                    words[offset + index].get("word", "").lower() == word
                    and float(words[offset + index].get("conf", 0)) >= threshold
                    for index, word in enumerate(expected)
                ):
                    return True
            except (TypeError, ValueError):
                pass
    return False


class WakeWordDetector:
    """Preserves the app's feed/start/stop/reset interface; no Qt or network."""

    def __init__(self, on_detect: Callable[[], None],
                 threshold: float = DEFAULT_THRESHOLD,
                 logger: Callable[[str], None] = print,
                 notify: Callable[[str], None] | None = None):
        self._on_detect = on_detect
        self._threshold = threshold
        self._logger = logger
        self._notify = notify or (lambda message: None)
        self._queue: queue.Queue = queue.Queue(maxsize=50)
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._reset_pending = threading.Event()
        self._started = threading.Event()
        self._ready = False
        self._last_detection = 0.0
        self._last_feed = 0.0
        self._last_processed = 0.0
        self._frames_fed = 0
        self._frames_processed = 0
        self._detections = 0
        self._last_level = 0.0

    @property
    def ready(self) -> bool:
        return self._ready

    def start(self) -> bool:
        if self._thread and self._thread.is_alive():
            return self._ready
        if not is_ready():
            self._notify("Nova wake model missing. Use WAKE WORD: DOWNLOAD.")
            return False
        self._stop.clear()
        self._started.clear()
        self._reset_pending.clear()
        self._drain()
        self._thread = threading.Thread(
            target=self._loop, daemon=True, name="NovaWakeWord"
        )
        self._thread.start()
        # App callers already run start() off the UI/audio thread.
        self._started.wait(timeout=15)
        if not self._ready:
            self.stop()
        return self._ready

    def stop(self) -> None:
        self._ready = False
        self._stop.set()
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass
        thread = self._thread
        if thread and thread is not threading.current_thread():
            thread.join(timeout=2)

    def reset(self) -> None:
        # Drain before requesting reset, so frames from before sleep cannot wake.
        self._drain()
        self._reset_pending.set()

    def diagnostics(self) -> dict:
        """Aggregate health only; never stores audio or recognized speech."""
        now = time.monotonic()
        return {
            "ready": self.ready, "queue_frames": self._queue.qsize(),
            "frames_fed": self._frames_fed, "frames_processed": self._frames_processed,
            "last_feed_seconds": round(now - self._last_feed, 2) if self._last_feed else None,
            "last_processed_seconds": round(now - self._last_processed, 2) if self._last_processed else None,
            "audio_rms": round(self._last_level, 4), "detections": self._detections,
        }

    def feed(self, frame_int16) -> None:
        if not self._ready or self._stop.is_set():
            return
        try:
            data = frame_int16[:, 0] if getattr(frame_int16, "ndim", 1) > 1 else frame_int16
            now = time.monotonic()
            if self._last_feed and now - self._last_feed > 0.8:
                self._reset_pending.set()
            self._last_feed = now
            self._queue.put_nowait(data.copy())
            self._frames_fed += 1
        except queue.Full:
            # Never join audio from opposite sides of a dropped segment.
            self._reset_pending.set()
        except Exception:
            pass

    def _loop(self) -> None:
        try:
            from collections import deque
            import numpy as np
            from vosk import KaldiRecognizer, Model, SetLogLevel
            SetLogLevel(-1)
            model = Model(str(MODEL_DIR))
            recognizer = KaldiRecognizer(model, SAMPLE_RATE)
            recognizer.SetWords(True)
            recognizer.SetPartialWords(True)
            # The broad decoder protects bare Nova from lookalikes such as
            # November/Lenovo. A second decoder recognizes the explicit Hey
            # Nova phrase without a long conversation biasing it to hangover.
            focused = KaldiRecognizer(model, SAMPLE_RATE, json.dumps(
                ["hey nova", "hey no", "hey over", "hangover", "[unk]"]))
            focused.SetWords(True)
            focused.SetPartialWords(True)
            focus_candidate = None
            focus_stable = 0
            recent = deque(maxlen=16)
            segment_samples = 0
            candidate = None
            stable = 0
            if self._stop.is_set():
                return
            self._ready = True
            self._started.set()
            self._logger("Wake word: listening locally for 'Hey Nova' or 'Nova'.")
            while not self._stop.is_set():
                frame = self._queue.get()
                if frame is None or self._stop.is_set():
                    break
                if self._reset_pending.is_set():
                    self._reset_pending.clear()
                    recognizer.Reset()
                    focused.Reset()
                    recent.clear()
                    segment_samples = 0
                    candidate, stable = None, 0
                    focus_candidate, focus_stable = None, 0
                samples = np.asarray(frame, dtype="<i2")
                pcm = samples.tobytes()
                self._frames_processed += 1
                self._last_processed = time.monotonic()
                self._last_level = float(np.sqrt(np.mean(samples.astype(np.float32) ** 2))) / 32768 if samples.size else 0.0
                recent.append(pcm)
                segment_samples += samples.size
                final = recognizer.AcceptWaveform(pcm)
                detected = False
                if final:
                    detected = matches_wake_result(json.loads(recognizer.Result()), self._threshold)
                    candidate, stable = None, 0
                    segment_samples = 0
                    recent.clear()
                else:
                    partial = json.loads(recognizer.PartialResult())
                    normalized = {"text": partial.get("partial", ""), "result": partial.get("partial_result", [])}
                    if matches_wake_result(normalized, max(.9, self._threshold)):
                        key = tuple((word.get("word"), word.get("start"))
                                    for word in normalized["result"] if word.get("word") == "nova")
                        stable = stable + 1 if key == candidate else 1
                        candidate = key
                        detected = stable >= 3
                    else:
                        candidate, stable = None, 0
                if focused.AcceptWaveform(pcm):
                    focus_result = json.loads(focused.Result())
                    detected = detected or matches_wake_result(
                        focus_result, max(.9, self._threshold), ("hey nova",))
                    focus_candidate, focus_stable = None, 0
                else:
                    focus_partial = json.loads(focused.PartialResult())
                    normalized_focus = {
                        "text": focus_partial.get("partial", ""),
                        "result": focus_partial.get("partial_result", []),
                    }
                    if matches_wake_result(normalized_focus, max(.9, self._threshold), ("hey nova",)):
                        key = tuple((w.get("word"), w.get("start"))
                                    for w in normalized_focus["result"] if w.get("word") in ("hey", "nova"))
                        focus_stable = focus_stable + 1 if key == focus_candidate else 1
                        focus_candidate = key
                        detected = detected or focus_stable >= 3
                    else:
                        focus_candidate, focus_stable = None, 0
                if detected:
                    now = time.monotonic()
                    self._drain()
                    recognizer.Reset()
                    focused.Reset()
                    recent.clear()
                    segment_samples = 0
                    candidate, stable = None, 0
                    focus_candidate, focus_stable = None, 0
                    if now - self._last_detection >= 2:
                        self._last_detection = now
                        self._detections += 1
                        self._logger("Wake word detected locally.")
                        try:
                            self._on_detect()
                        except Exception as exc:
                            self._logger(f"Nova wake callback failed: {exc}")
                elif segment_samples >= SAMPLE_RATE * 12:
                    # Bound decoding during continuous TV/music. Replay the last
                    # second so a wake word across this boundary is retained.
                    recognizer.Reset()
                    focused.Reset()
                    overlap = b"".join(recent)
                    recognizer.AcceptWaveform(overlap)
                    focused.AcceptWaveform(overlap)
                    segment_samples = len(overlap) // 2
                    candidate, stable = None, 0
                    focus_candidate, focus_stable = None, 0
        except Exception as exc:
            self._logger(f"Nova wake detector failed: {exc}")
            self._notify("Nova wake detection unavailable. Use WAKE NOW.")
        finally:
            self._ready = False
            self._started.set()

    def _drain(self) -> None:
        try:
            while True:
                self._queue.get_nowait()
        except queue.Empty:
            pass
