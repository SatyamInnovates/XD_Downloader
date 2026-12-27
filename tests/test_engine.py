from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
import re
import tempfile
import threading
import unittest
from unittest.mock import patch
from engine import DownloadTask
from speed import SpeedTracker
from state import save_state

PAYLOAD = bytes(range(256)) * 64


class MockHandler(BaseHTTPRequestHandler):
    mode = "ok"
    etag = '"v1"'

    def log_message(self, format, *args):
        pass

    def _send_common_headers(self, total_size, accept_ranges=True):
        self.send_header("Content-Length", str(total_size))
        if accept_ranges:
            self.send_header("Accept-Ranges", "bytes")
        if self.etag is not None:
            self.send_header("ETag", self.etag)

    def do_HEAD(self):
        if self.mode == "truncated_single":
            self.send_response(200)
            self._send_common_headers(1000, accept_ranges=False)
            self.end_headers()
            return

        self.send_response(200)
        self._send_common_headers(len(PAYLOAD), accept_ranges=True)
        self.end_headers()

    def do_GET(self):
        if self.mode == "truncated_single":
            self.send_response(200)
            self._send_common_headers(1000, accept_ranges=False)
            self.end_headers()
            self.wfile.write(b"x" * 400)
            return

        range_header = self.headers.get("Range")
        if range_header:
            match = re.fullmatch(r"bytes=(\d+)-(\d+)", range_header.strip())
            start, end = map(int, match.groups())
            data = PAYLOAD[start : end + 1]

            self.send_response(206)
            if self.mode == "bad_range":
                self.send_header("Content-Range", f"bytes 0-9/{len(PAYLOAD)}")
            else:
                self.send_header("Content-Range", f"bytes {start}-{end}/{len(PAYLOAD)}")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Accept-Ranges", "bytes")
            if self.etag is not None:
                self.send_header("ETag", self.etag)
            self.end_headers()
            self.wfile.write(data)
            return

        self.send_response(200)
        self._send_common_headers(len(PAYLOAD), accept_ranges=True)
        self.end_headers()
        self.wfile.write(PAYLOAD)


class TestDownloadEngine(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        MockHandler.mode = "ok"
        MockHandler.etag = '"v1"'
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), MockHandler)
        self.port = self.server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/file.bin"
        self.server_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.server_thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmpdir.cleanup()

    def _run_task(self, task):
        task.start()
        task._thread.join(timeout=15)
        return task.get_status()

    def test_multichunk_download_and_cleanup(self):
        dest = os.path.join(self.tmpdir.name, "ok.bin")
        snap = self._run_task(DownloadTask(self.url, dest, workers=4))

        self.assertEqual(snap["status"], "completed")
        self.assertTrue(snap["resumable"])
        self.assertEqual(snap["done"], len(PAYLOAD))
        with open(dest, "rb") as f:
            self.assertEqual(f.read(), PAYLOAD)
        self.assertFalse(os.path.exists(dest + ".part"))
        leftover = [f for f in os.listdir(self.tmpdir.name) if f.endswith(".json")]
        self.assertEqual(leftover, [])

    def test_progress_remains_readable_during_checkpoint(self):
        task = DownloadTask(self.url, os.path.join(self.tmpdir.name, "checkpoint.bin"))
        task._tracker = SpeedTracker()
        mid = len(PAYLOAD) // 2
        task._chunks = [
            {"start": 0, "current": 0, "end": mid - 1},
            {"start": mid, "current": mid, "end": len(PAYLOAD) - 1},
        ]
        state = {"total_size": len(PAYLOAD), "chunks": task._chunks}
        with open(task._part_path, "wb") as part:
            part.truncate(len(PAYLOAD))

        last_save = [float("-inf")]
        writing = threading.Event()
        release = threading.Event()

        def slow_save(path, snapshot):
            writing.set()
            release.wait(timeout=5)

        with patch("engine.save_state", side_effect=slow_save) as save:
            worker = threading.Thread(
                target=task._download_chunk, args=(task._chunks[0], state, last_save)
            )
            worker.start()
            try:
                self.assertTrue(writing.wait(timeout=2))
                self.assertFalse(task._lock.locked())
                self.assertEqual(task.get_status()["done"], mid)
                task._download_chunk(task._chunks[1], state, last_save)
                self.assertEqual(task.get_status()["done"], len(PAYLOAD))
                save.assert_called_once()
                snapshot = save.call_args.args[1]
                self.assertEqual(snapshot["chunks"][1]["current"], mid)
            finally:
                release.set()
                worker.join(timeout=2)

    def test_bad_content_range_rejected(self):
        MockHandler.mode = "bad_range"
        dest = os.path.join(self.tmpdir.name, "bad.bin")
        snap = self._run_task(DownloadTask(self.url, dest, workers=4))

        self.assertEqual(snap["status"], "error")
        self.assertIn("Content-Range", snap["error"])
        self.assertFalse(os.path.exists(dest))

    def test_resume_with_etag_and_reject_without_etag(self):
        dest = os.path.join(self.tmpdir.name, "resume.bin")
        part = dest + ".part"
        mid = len(PAYLOAD) // 2

        with open(part, "wb") as f:
            f.write(PAYLOAD[:mid] + b"\x00" * (len(PAYLOAD) - mid))

        state = {
            "url": self.url,
            "total_size": len(PAYLOAD),
            "etag": '"v1"',
            "chunks": [
                {"start": 0, "end": mid - 1, "current": mid},
                {"start": mid, "end": len(PAYLOAD) - 1, "current": mid},
            ],
        }
        save_state(part, state)

        task = DownloadTask(self.url, dest, workers=2)
        self.assertFalse(task._can_resume({**state, "etag": None}, len(PAYLOAD), None))

        snap = self._run_task(task)
        self.assertEqual(snap["status"], "completed")
        self.assertTrue(snap["resumable"])
        with open(dest, "rb") as f:
            self.assertEqual(f.read(), PAYLOAD)

    def test_overwrite_protection(self):
        dest = os.path.join(self.tmpdir.name, "exists.bin")
        with open(dest, "wb") as f:
            f.write(b"existing")

        snap = self._run_task(DownloadTask(self.url, dest, overwrite=False))
        self.assertEqual(snap["status"], "error")
        self.assertIn("already exists", snap["error"])
        with open(dest, "rb") as f:
            self.assertEqual(f.read(), b"existing")

    def test_single_stream_early_drop_fails(self):
        MockHandler.mode = "truncated_single"
        dest = os.path.join(self.tmpdir.name, "trunc.bin")
        snap = self._run_task(DownloadTask(self.url, dest))

        self.assertEqual(snap["status"], "error")
        self.assertFalse(snap["resumable"])
        self.assertFalse(os.path.exists(dest))


if __name__ == "__main__":
    unittest.main()
