import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from engine import DownloadTask


class OverwriteTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.output = Path(directory.name) / "file"
        self.part = Path(str(self.output) + ".part")
        self.task = DownloadTask("https://example.com/file", self.output)

    @patch("engine.probe_url")
    def test_existing_file_blocks_probe(self, probe):
        self.output.write_bytes(b"old")
        self.task._run()
        probe.assert_not_called()
        self.assertEqual(self.task.get_status()["status"], "error")
        self.assertEqual(self.output.read_bytes(), b"old")

    def download(self, ranged, data):
        with patch("engine.probe_url", return_value=(3, ranged, "etag")), \
             patch("engine.requests.get") as get:
            response = get.return_value.__enter__.return_value
            response.status_code = 206 if ranged else 200
            response.headers = {"Content-Range": "bytes 0-2/3"} if ranged else {}
            response.iter_content.return_value = data
            self.task._run()

    def test_late_collision_preserves_both_files(self):
        def data():
            self.output.write_bytes(b"other")
            yield b"new"

        for ranged in (False, True):
            with self.subTest(ranged=ranged):
                self.download(ranged, data())
                self.assertEqual(self.task.get_status()["status"], "error")
                self.assertEqual(self.output.read_bytes(), b"other")
                self.assertEqual(self.part.read_bytes(), b"new")
                self.output.unlink()

    def test_explicit_overwrite_replaces_only_after_download(self):
        self.output.write_bytes(b"old")
        self.task = DownloadTask(self.task.url, self.output, overwrite=True)

        def data():
            self.assertEqual(self.output.read_bytes(), b"old")
            yield b"new"

        self.download(True, data())
        self.assertEqual(self.task.get_status()["status"], "completed")
        self.assertEqual(self.output.read_bytes(), b"new")
        self.assertFalse(self.part.exists())

    def test_new_destination(self):
        for ranged in (False, True):
            with self.subTest(ranged=ranged):
                self.download(ranged, [b"new"])
                self.assertEqual(self.task.get_status()["status"], "completed")
                self.assertEqual(self.output.read_bytes(), b"new")
                self.assertFalse(self.part.exists())
                self.output.unlink()
