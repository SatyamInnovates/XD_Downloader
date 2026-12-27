import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from engine import DownloadTask
from filenames import validate_url
from limiter import SpeedLimiter,parse_speed_limit
from manager import DownloadManager
from probe import probe_filename_info,probe_url
from state import save_state


class TestDownloadManager(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.url = "https://example.com/file"
        self.manager = DownloadManager(default_output=self.folder,storage_path=self.folder / "downloads.json")

    @patch("manager.probe_filename_info")
    def test_reserved_names(self,probe):
        probe.return_value = self.url,None
        for name in (None,"file","file.part","downloads.json"):
            self.manager.add(self.url,filename=name,auto_start=False)
        probe.assert_called_once_with(self.url)
        rows = self.manager.get_all_status()
        self.assertEqual([row["filename"] for row in rows],["file","file (1)","file (2).part","downloads (1).json"])
        restored = DownloadManager(storage_path=self.manager.storage_path)
        self.assertEqual(restored.get_all_status(),rows)

    def test_remove_partial(self):
        task_id = self.manager.add(self.url,filename="file",auto_start=False)
        dest = self.folder / "file"
        dest.write_bytes(b"other")
        part = self.folder / "file.part"
        part.write_bytes(b"partial")
        save_state(str(part),{"url":self.url})
        self.manager.remove(task_id,delete_files=True)
        self.assertEqual(dest.read_bytes(),b"other")
        self.assertFalse(part.exists())
        self.assertFalse((self.folder / "file.part.state.json").exists())

    def test_remove_unrelated_partial(self):
        task_id = self.manager.add(self.url,filename="file",auto_start=False)
        part = self.folder / "file.part"
        part.write_bytes(b"other")
        self.manager.remove(task_id,delete_files=True)
        self.assertEqual(part.read_bytes(),b"other")

    @patch("probe.requests.get")
    @patch("probe.requests.head")
    def test_filename_fallback(self,head,get):
        head.return_value.status_code = 405
        response = get.return_value.__enter__.return_value
        response.url = self.url
        response.headers = {"Content-Disposition":"attachment; filename=test.bin"}
        self.assertEqual(probe_filename_info(self.url),(self.url,response.headers["Content-Disposition"]))

    @patch("probe.time.sleep")
    @patch("probe.requests.get")
    def test_probe_retry(self,get,sleep):
        response = get.return_value.__enter__.return_value
        response.status_code = 503
        response.headers = {"Retry-After":"3"}
        def retry(delay):
            response.status_code = 200
            response.headers = {"Content-Length":"42"}
        sleep.side_effect = retry
        self.assertEqual(probe_url(self.url),(42,False,None))
        sleep.assert_called_once_with(3)

    def test_invalid_resume_data(self):
        task = DownloadTask(self.url,self.folder / "file")
        for ranges in ([(1,4)],[(0,3)],[(0,1),(3,4)],[(0,2),(2,4)]):
            chunks = [{"start":s,"end":e,"current":e+1} for s,e in ranges]
            self.assertFalse(task._has_valid_chunks(chunks,5))

    def test_speed_change(self):
        limiter = SpeedLimiter(1)
        waiting = threading.Event()
        stop = threading.Event()
        wait = limiter.changed.wait
        def signal(timeout):
            waiting.set()
            return wait(timeout)

        with patch.object(limiter.changed,"wait",signal):
            worker = threading.Thread(target=limiter.consume,args=(100,stop))
            worker.start()
            try:
                self.assertTrue(waiting.wait(1))
                limiter.set_rate(None)
                worker.join(1)
                self.assertFalse(worker.is_alive())
            finally:
                stop.set()
                worker.join(1)

    def test_inputs(self):
        for text in ("inf","1e400MB","-1","nan"):
            self.assertRaises(ValueError,parse_speed_limit,text)
        self.assertEqual(parse_speed_limit("1.5MB/s"),1572864)
        for url in ("https://:80","https://bad host","http://example.org:99999"):
            self.assertRaises(ValueError,validate_url,url)
