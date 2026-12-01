"""Magic Hour audition client: one create request, resumable polling, no key logging."""
from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
import re
import time
from urllib.parse import urlparse
import requests

API = "https://api.magichour.ai/v1"
ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TEXT = "Hi Kas. I'm Nova. Spectral Soundworks is online, the studio is ready, and I'm keeping an eye on the homelab."
_LOCKED_ID = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")


class MagicHour:
    def __init__(self, config, session=None, directory=None):
        self.key = str(config.get("api_key") or os.environ.get("MAGIC_HOUR_API_KEY") or "").strip()
        self.voice = str(config.get("voice_id") or "Cortana").strip()
        self.http = session or requests.Session()
        self.directory = Path(directory) if directory else ROOT / "logs" / "magic-hour"
        self.receipt = self.directory / "audition.json"

    def _request(self, method, path, **kwargs):
        if not self.key:
            raise ValueError("Enter a Magic Hour API key locally in Plugin Settings > Magic Hour Cortana audition.")
        try:
            response = self.http.request(method, API + path,
                headers={"Authorization": "Bearer " + self.key},
                timeout=(10, 40), **kwargs)
        except requests.RequestException:
            raise RuntimeError("Magic Hour connection failed. No automatic generation retry was made.") from None
        if not response.ok:
            try:
                payload = response.json()
                message = str(payload.get("message") or payload.get("code") or "Request refused")
            except (ValueError, AttributeError):
                message = "Request refused"
            message = message.replace(self.key, "[redacted]")
            raise RuntimeError(f"Magic Hour HTTP {response.status_code}: {message[:240]}")
        return response.json()

    def resolve_voice(self):
        cursor, seen, matches = None, set(), []
        for _ in range(30):
            params = {"limit": 100}
            if cursor:
                params["cursor"] = cursor
            page = self._request("GET", "/voices", params=params)
            for voice in page.get("voices") or []:
                if voice.get("id") == self.voice:
                    return voice
                if str(voice.get("name", "")).casefold() == self.voice.casefold():
                    matches.append(voice)
            cursor = page.get("next_cursor")
            if not cursor:
                break
            if cursor in seen:
                raise RuntimeError("The voice catalog repeated a pagination cursor.")
            seen.add(cursor)
        else:
            raise RuntimeError("Voice catalog is too large; enter an exact voice ID.")
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            choices = ", ".join(str(v.get("id")) for v in matches)
            raise ValueError("Multiple voices have that name. Enter the intended voice ID: " + choices)
        # The API documents backwards compatibility for legacy named values.
        # Actual generation validates this; a catalog miss is never called confirmed.
        if self.voice.casefold() == "cortana":
            return {"id": "Cortana", "name": "Cortana", "legacy": True}
        raise ValueError("Voice not found. Choose a voice returned by Magic Hour's catalog.")

    def check(self):
        voice = self.resolve_voice()
        if voice.get("legacy"):
            return True, "API access works. Cortana is a legacy name; an audition must verify it is still accepted."
        return True, f"API access works. Voice found: {voice.get('name')} ({voice.get('id')})."

    def _save(self, receipt):
        self.directory.mkdir(parents=True, exist_ok=True)
        temporary = self.receipt.with_suffix(".tmp")
        temporary.write_text(json.dumps(receipt, indent=2), encoding="utf-8")
        temporary.replace(self.receipt)

    def _load(self):
        try:
            return json.loads(self.receipt.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def audition(self, text=DEFAULT_TEXT, wait_seconds=90):
        text = str(text or DEFAULT_TEXT).strip()
        if not 1 <= len(text) <= 500:
            raise ValueError("Use 1 to 500 characters for an audition.")
        voice = self.resolve_voice()
        signature = hashlib.sha256((self.key + "\0" + voice["id"] + "\0" + text).encode()).hexdigest()
        receipt = self._load()
        if receipt.get("signature") == signature and receipt.get("status") == "complete":
            cached = Path(receipt.get("file", ""))
            if cached.is_file() and cached.stat().st_size:
                return cached, receipt.get("elapsed_seconds", 0), receipt.get("credits_charged")
        if receipt.get("signature") != signature:
            started = time.time()
            project = self._request("POST", "/ai-voice-generator", json={
                "name": "Nova Cortana audition",
                "style": {"prompt": text, "voice_name": voice["id"], "language": "english", "speed": 1},
            })
            project_id = str(project.get("id") or "")
            if not _LOCKED_ID.fullmatch(project_id):
                raise RuntimeError("Magic Hour accepted the request but returned no usable project ID. Check its dashboard before generating again.")
            receipt = {"id": project_id, "signature": signature, "status": "queued",
                       "started": started, "credits_charged": project.get("credits_charged"),
                       "voice": voice.get("name", voice["id"])}
            # Persist immediately: future calls resume this job instead of charging again.
            self._save(receipt)
        project_id = receipt["id"]
        if not _LOCKED_ID.fullmatch(project_id):
            raise ValueError("Invalid saved project ID.")
        deadline = time.monotonic() + wait_seconds
        delay = .5
        while True:
            project = self._request("GET", "/audio-projects/" + project_id)
            status = project.get("status")
            receipt["status"] = status
            self._save(receipt)
            if status == "complete":
                downloads = project.get("downloads") or []
                if not downloads or not downloads[0].get("url"):
                    raise RuntimeError("The audio job completed without a download URL.")
                url = downloads[0]["url"]
                parsed = urlparse(url)
                if parsed.scheme != "https" or not parsed.hostname:
                    raise RuntimeError("The returned audio download URL is not HTTPS.")
                suffix = Path(parsed.path).suffix.lower()
                if suffix not in (".wav", ".mp3", ".m4a", ".ogg", ".flac", ".webm"):
                    suffix = ".wav"
                destination = self.directory / ("cortana-" + project_id + suffix)
                # A separate unauthenticated download never sends the API key to a media host.
                with requests.get(url, stream=True, timeout=(10, 60)) as response:
                    response.raise_for_status()
                    total = 0
                    temporary = destination.with_suffix(destination.suffix + ".part")
                    with temporary.open("wb") as output:
                        for chunk in response.iter_content(65536):
                            total += len(chunk)
                            if total > 32 * 1024 * 1024:
                                raise RuntimeError("Audition download exceeded 32 MB.")
                            output.write(chunk)
                    if not total:
                        raise RuntimeError("The audio download was empty.")
                    temporary.replace(destination)
                elapsed = max(0, time.time() - receipt["started"])
                receipt.update({"file": str(destination), "elapsed_seconds": round(elapsed, 2)})
                self._save(receipt)
                return destination, elapsed, receipt.get("credits_charged")
            if status in ("error", "canceled"):
                detail = project.get("error") or {}
                detail = detail.get("message", "Generation did not complete.") if isinstance(detail, dict) else str(detail)
                raise RuntimeError(f"Magic Hour job {project_id}: {status}. {detail[:180]}")
            if status not in ("queued", "rendering", "draft"):
                raise RuntimeError(f"Unrecognized job state: {status}. Saved project: {project_id}.")
            if time.monotonic() >= deadline:
                raise TimeoutError(f"Still processing project {project_id}. Ask for the audition again to resume this job without submitting another.")
            time.sleep(min(delay, max(0, deadline - time.monotonic())))
            delay = min(4, delay * 1.5)
