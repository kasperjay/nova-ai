"""Audition Magic Hour's Cortana voice without changing Nova's active voice."""
from __future__ import annotations
import threading
from memory.config_manager import get_plugin_config
from plugins._magic_hour import MagicHour, DEFAULT_TEXT

_AUDITION_LOCK = threading.Lock()

PLUGIN = {
    "name": "magic_hour_voice",
    "description": (
        "Check Magic Hour access or audition its Cortana voice with a short "
        "sample inside Nova. This is a paid API generation when action=audition; "
        "only call it when the user asks to try or audition that voice. "
        "It does not change the assistant's normal speaking voice. "
        "Repeating the same sample resumes/replays its saved job."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "enum": ["check", "audition"]},
            "text": {"type": "STRING", "description": "Optional audition script, at most 500 characters."},
        },
        "required": ["action"],
    },
}


def _check(config):
    try:
        return MagicHour(config).check()
    except Exception as exc:
        return False, str(exc)


PLUGIN_SETTINGS = {
    "namespace": "magic_hour",
    "title": "Magic Hour Cortana audition",
    "fields": [
        {"key": "api_key", "label": "Magic Hour API key (enter here, not in chat)", "type": "password"},
        {"key": "voice_id", "label": "Voice name or exact voice ID", "type": "text", "default": "Cortana"},
    ],
    "action": {"label": "CHECK CORTANA ACCESS", "run": _check},
}


def run(parameters: dict, player=None, session_memory=None) -> str:
    config = get_plugin_config("magic_hour")
    if parameters.get("action") == "check":
        ok, message = _check(config)
        return message
    if parameters.get("action") != "audition":
        return "Choose check or audition."
    if not config.get("api_key"):
        # Environment keys are supported by the client but never shown here.
        import os
        if not os.environ.get("MAGIC_HOUR_API_KEY"):
            return "Enter a Magic Hour API key locally in Plugin Settings, under Magic Hour Cortana audition."
    if player is None:
        return "Open Nova's desktop interface to play a Cortana audition."
    text = str(parameters.get("text") or DEFAULT_TEXT)
    if not 1 <= len(text.strip()) <= 500:
        return "Please keep the audition script between 1 and 500 characters."

    if not _AUDITION_LOCK.acquire(blocking=False):
        return "A Cortana audition is already running. Wait for its result before trying again."

    def work():
        try:
            path, elapsed, credits = MagicHour(config).audition(text)
            player.show_video(str(path), title="Magic Hour - Cortana audition", muted=False)
            message = f"Cortana sample ready: {elapsed:.2f} seconds from submission to downloaded audio."
            if credits is not None:
                message += f" Credits charged: {credits}."
            player.write_log("SYS: " + message)
            player.show_content("Cortana audition timing", message +
                "\nPlayback has been requested in the media panel. Your normal Nova voice is unchanged.")
        except Exception as exc:
            player.write_log("ERR: Cortana audition: " + str(exc))
            player.show_content("Cortana audition", str(exc))
        finally:
            _AUDITION_LOCK.release()

    threading.Thread(target=work, daemon=True, name="NovaCortanaAudition").start()
    return "Generating the requested Cortana audition. It will play in the media panel when ready."
