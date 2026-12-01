"""Credit-safe audition tests: fake HTTP only, no live generations."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import requests
from plugins._magic_hour import MagicHour


class Reply:
    ok = True
    status_code = 200
    def __init__(self, payload):
        self.payload = payload
    def json(self):
        return self.payload


class HTTP:
    def __init__(self, states=None, pages=None):
        self.calls = []
        self.states = states or [{"status": "complete", "downloads": [{"url": "https://media.example/audio.wav"}]}]
        self.pages = pages or [{"voices": [{"id": "voice-1", "name": "Cortana"}], "next_cursor": None}]
    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        if url.endswith("/voices"):
            return Reply(self.pages.pop(0) if len(self.pages) > 1 else self.pages[0])
        if method == "POST":
            return Reply({"id": "job-1", "credits_charged": 11})
        return Reply(self.states.pop(0) if len(self.states) > 1 else self.states[0])


class Download:
    def __enter__(self):
        return self
    def __exit__(self, *args):
        pass
    def raise_for_status(self):
        pass
    def iter_content(self, size):
        yield b"RIFF-fake-test-audio"


class MagicHourTests(unittest.TestCase):
    def test_missing_key_does_not_make_a_request(self):
        http = HTTP()
        with patch.dict("os.environ", {}, clear=True):
            client = MagicHour({}, session=http)
            with self.assertRaises(ValueError):
                client.check()
        self.assertEqual(http.calls, [])

    def test_catalog_pagination_and_ambiguous_names(self):
        http = HTTP(pages=[
            {"voices": [], "next_cursor": "page2"},
            {"voices": [{"id": "c", "name": "Cortana"}], "next_cursor": None}])
        client = MagicHour({"api_key": "test"}, session=http)
        self.assertEqual(client.resolve_voice()["id"], "c")
        self.assertEqual(http.calls[1][2]["params"]["cursor"], "page2")
        http = HTTP(pages=[{"voices": [
            {"id": "a", "name": "Cortana"}, {"id": "b", "name": "Cortana"}]}])
        with self.assertRaisesRegex(ValueError, "Multiple voices"):
            MagicHour({"api_key": "test"}, session=http).resolve_voice()

    def test_legacy_name_is_not_reported_as_verified(self):
        client = MagicHour({"api_key": "test"}, session=HTTP(pages=[{"voices": []}]))
        self.assertIn("must verify", client.check()[1])

    def test_pending_job_resumes_and_completed_sample_replays(self):
        states = [{"status": "queued"},
                  {"status": "complete", "downloads": [{"url": "https://media.example/audio.wav"}]}]
        http = HTTP(states=states)
        with TemporaryDirectory() as folder:
            client = MagicHour({"api_key": "test"}, session=http, directory=folder)
            with self.assertRaises(TimeoutError):
                client.audition(wait_seconds=0)
            with patch("plugins._magic_hour.requests.get", return_value=Download()) as download:
                path, elapsed, credits = client.audition(wait_seconds=0)
                self.assertTrue(path.is_file())
                self.assertEqual(credits, 11)
                self.assertNotIn("headers", download.call_args.kwargs)
                client.audition(wait_seconds=0)
                self.assertEqual(download.call_count, 1)
            self.assertEqual(sum(method == "POST" for method, _, _ in http.calls), 1)

    def test_download_failure_does_not_generate_again(self):
        http = HTTP()
        with TemporaryDirectory() as folder:
            client = MagicHour({"api_key": "test"}, session=http, directory=folder)
            with patch("plugins._magic_hour.requests.get", side_effect=requests.ConnectionError):
                with self.assertRaises(requests.ConnectionError):
                    client.audition()
            with patch("plugins._magic_hour.requests.get", return_value=Download()):
                client.audition()
            self.assertEqual(sum(method == "POST" for method, _, _ in http.calls), 1)

    def test_generation_failure_is_not_retried(self):
        http = HTTP(states=[{"status": "error", "error": {"message": "Unavailable voice"}}])
        with TemporaryDirectory() as folder:
            client = MagicHour({"api_key": "test"}, session=http, directory=folder)
            for _ in range(2):
                with self.assertRaisesRegex(RuntimeError, "Unavailable voice"):
                    client.audition()
            self.assertEqual(sum(method == "POST" for method, _, _ in http.calls), 1)

if __name__ == "__main__":
    unittest.main()
