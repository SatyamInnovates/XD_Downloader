from concurrent.futures import ThreadPoolExecutor
import os
import threading
import time
import requests
from limiter import SpeedLimiter
from probe import probe_url,DEFAULT_HEADERS
from ranges import split_ranges
from speed import SpeedTracker
from state import delete_state, load_state, save_state
import re
import shutil

RETRYABLE_STATUSES = {429, 500, 502, 503, 504}

class RetryableHTTPError(Exception):
    def __init__(self, status_code, retry_after=None):
        super().__init__(f"HTTP {status_code}")
        self.status_code = status_code
        self.retry_after = retry_after


class DownloadTask:
    def __init__(self, url, filepath, workers=4, speed_limit=None, overwrite=False,limiter=None):
        self.url = url
        self.filepath = os.fspath(filepath)
        self._part_path = self.filepath + ".part"
        self.overwrite = overwrite
        self.workers = workers
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread = None
        self._limiter = limiter if limiter is not None else SpeedLimiter(speed_limit)
        self._tracker = None
        self._status = "idle"
        self._total_size = 0
        self._done = 0
        self._chunks = []
        self._error = None
        self._last_event = None
        self._resumable = False



    def start(self):
        with self._lock:
            if (self._thread is not None and self._thread.is_alive()) or self._status == "completed":
                return False
            self._stop_event.clear()
            self._error = None
            self._last_event = None
            self._status = "probing"
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()
            return True

    def pause(self, wait=True):
        self._stop_event.set()
        with self._lock:
            if self._status in ("probing", "downloading"):
                self._status = "pausing"
            thread = self._thread

        if wait and thread is not None and thread is not threading.current_thread():
            thread.join()

    def set_speed_limit(self, bytes_per_second):
        self._limiter.set_rate(bytes_per_second)

    def get_status(self):
        with self._lock:
            resumable = self._resumable
            total = self._total_size
            done = self._done
            tracker = self._tracker
            status = self._status
            error = self._error
            last_event = self._last_event
            chunks_copy = [dict(c) for c in self._chunks]

        speed = tracker.get_speed() if (tracker and status == "downloading") else 0.0
        percent = (done / total * 100.0) if total > 0 else 0.0
        remaining = max(0, total - done) if total > 0 else 0
        eta_seconds = (remaining / speed) if (speed > 0 and total > 0) else None

        return {
            "status": status,
            "done": done,
            "total": total,
            "percent": percent,
            "speed": speed,
            "eta_seconds": eta_seconds,
            "error": error,
            "last_event": last_event,
            "chunks": chunks_copy,
            "resumable":resumable
        }

    def _check_destination(self):
        if not self.overwrite and os.path.exists(self.filepath):
            raise FileExistsError(f"Destination already exists: {self.filepath}")

    def _start_fresh(self):
        if os.path.lexists(self._part_path):
            state = load_state(self._part_path)
            if not isinstance(state, dict) or state.get("url") != self.url:
                raise FileExistsError(f"Unrecognized partial file: {self._part_path}")
            os.unlink(self._part_path)
        delete_state(self._part_path)

    def _finalize(self, expected_size=0):
        self._check_destination()
        actual_size = os.path.getsize(self._part_path)
        if expected_size > 0 and actual_size != expected_size:
            raise IOError(
                f"Incomplete download: expected {expected_size} bytes, got {actual_size}"
            )
        if self.overwrite:
            os.replace(self._part_path, self.filepath)
        elif os.name == "nt":
            os.rename(self._part_path, self.filepath)
        else:
            os.link(self._part_path, self.filepath)
            os.unlink(self._part_path)
        delete_state(self._part_path)

    def _check_disk_space(self,required_bytes):
        if required_bytes <= 0:
            return

        target_dir = os.path.dirname(self._part_path) or "."
        free = shutil.disk_usage(target_dir).free
        if free < required_bytes:
            raise OSError(
                f"Insufficient disk space: need {required_bytes} bytes, only {free} bytes available"
            )


    def _has_valid_chunks(self,chunks,total_size):
        if not isinstance(chunks,list) or not chunks:
            return False
        next_start = 0
        for c in chunks:
            if not isinstance(c,dict):
                return False
            start = c.get('start')
            end = c.get("end")
            current = c.get("current")
            if not all(isinstance(v,int) and not isinstance(v,bool) for v in (start,end,current)):
                return False
            if start != next_start or end >= total_size or start > end or current < start or current > end + 1:
                return False
            next_start = end + 1
        return next_start == total_size
            

    def _can_resume(self, state, total_size, etag):
        return (
            isinstance(state, dict)
            and bool(etag)
            and os.path.exists(self._part_path)
            and os.path.getsize(self._part_path) == total_size
            and state.get("url") == self.url
            and state.get("total_size") == total_size
            and state.get("etag") == etag
            and self._has_valid_chunks(state.get("chunks"), total_size)
        )

    def _run_single(self, max_retries=3,target_url=None):
        url = target_url or self.url
        expected_size = 0

        for attempt in range(max_retries):
            if self._stop_event.is_set():
                with self._lock:
                    self._status = "paused"
                return

            with self._lock:
                self._done = 0
                self._status = "downloading"
                if attempt == 0:
                    self._last_event = "Single-stream mode (range requests not supported)"

            try:
                with requests.get(url, headers=DEFAULT_HEADERS, stream=True, timeout=(15, 60)) as r:
                    if r.status_code in RETRYABLE_STATUSES:
                        retry_after = r.headers.get("Retry-After")
                        delay = int(retry_after) if retry_after and retry_after.isdigit() else None
                        raise RetryableHTTPError(r.status_code, delay)

                    if r.status_code != 200:
                        raise RuntimeError(f"Fatal HTTP error: expected 200, got {r.status_code}")

                    content_length = r.headers.get("Content-Length")
                    if self._total_size == 0 and content_length and content_length.isdigit():
                        length = int(content_length)
                        if length > 0:
                            self._check_disk_space(length)
                            with self._lock:
                                self._total_size = length

                    self._start_fresh()
                    with open(self._part_path, "xb") as f:
                        save_state(self._part_path, {"url": self.url})
                        for data in r.iter_content(chunk_size=65536):
                            if self._stop_event.is_set():
                                f.flush()
                                with self._lock:
                                    self._status = "paused"
                                return

                            if not data:
                                continue

                            f.write(data)
                            f.flush()
                            self._tracker.add(len(data))
                            with self._lock:
                                self._done += len(data)
                            self._limiter.consume(len(data), self._stop_event)

                if self._stop_event.is_set():
                    with self._lock:
                        self._status = "paused"
                    return

                with self._lock:
                    expected_size = self._total_size
                    done = self._done

                if expected_size > 0 and done != expected_size:
                    raise IOError(f"Connection dropped early: expected {expected_size} bytes, got {done}")

                break

            except FileExistsError:
                raise
            except (requests.RequestException, IOError, RetryableHTTPError) as err:
                if self._stop_event.is_set():
                    with self._lock:
                        self._status = "paused"
                    return
                if attempt == max_retries - 1:
                    raise RuntimeError(f"Single-stream failed after {max_retries} tries: {err}") from err

                wait_seconds = getattr(err, "retry_after", None) or (2 ** attempt)
                with self._lock:
                    self._last_event = f"Transient error ({err}), retrying in {wait_seconds}s"
                if self._stop_event.wait(wait_seconds):
                    with self._lock:
                        self._status = "paused"
                    return

        self._finalize(expected_size)
        with self._lock:
            if self._total_size == 0:
                self._total_size = self._done
            self._status = "completed"
            self._last_event = None


    def _run(self):
        try:
            self._check_destination()
            total_size, supports_ranges, etag = probe_url(self.url,stop_event=self._stop_event)
            if self._stop_event.is_set():
                with self._lock:
                    self._status = "paused"
                return
            target_url = self.url
            try:
                with requests.head(
                    self.url, headers=DEFAULT_HEADERS, allow_redirects=True, timeout=15
                ) as resp:
                    if resp.url:
                        target_url = resp.url
            except requests.RequestException:
                pass


            parent = os.path.dirname(self._part_path)
            if parent:
                os.makedirs(parent, exist_ok=True)

            with self._lock:
                self._total_size = total_size
                self._resumable = bool(supports_ranges and total_size > 0 and etag)
                self._tracker = SpeedTracker(window_seconds=2.0)

            if not supports_ranges or total_size == 0:
                    if total_size > 0:
                        self._check_disk_space(total_size)
                    self._run_single(target_url=target_url)
                    return

            existing_state = load_state(self._part_path)
            if self._can_resume(existing_state, total_size, etag):
                state = existing_state
                done = sum(c["current"] - c["start"] for c in state["chunks"])
                self._check_disk_space(max(0, total_size - done))
                event = "Resuming from saved state"
            else:
                self._check_disk_space(total_size)
                self._start_fresh()
                with open(self._part_path, "xb") as f:
                    f.truncate(total_size)

                chunks = split_ranges(total_size, self.workers)
                state = {
                    "url": self.url,
                    "total_size": total_size,
                    "etag": etag,
                    "chunks": [{"start": s, "end": e, "current": s} for s, e in chunks],
                }
                save_state(self._part_path, state)
                event = f"Starting fresh download ({len(chunks)} chunks)"

            with self._lock:
                self._chunks = state["chunks"]
                self._done = sum(c["current"] - c["start"] for c in state["chunks"])
                self._status = "downloading"
                self._last_event = event

            last_save = [time.monotonic()]
            first_error = None

            with ThreadPoolExecutor(max_workers=len(state["chunks"])) as pool:
                futures = [
                    pool.submit(self._download_chunk, chunk, state, last_save,target_url=target_url)
                    for chunk in state["chunks"]
                ]

                while not all(f.done() for f in futures):
                    for f in futures:
                        if f.done() and not f.cancelled():
                            exc = f.exception()
                            if exc is not None and first_error is None:
                                first_error = exc
                                self._stop_event.set()
                    time.sleep(0.1)

                for f in futures:
                    if not f.cancelled():
                        exc = f.exception()
                        if exc is not None and first_error is None:
                            first_error = exc

            all_done = all(c["current"] > c["end"] for c in state["chunks"])

            if first_error is not None:
                save_state(self._part_path, state)
                with self._lock:
                    self._status = "error"
                    self._error = str(first_error)
            elif all_done:
                save_state(self._part_path, state)
                self._finalize(total_size)
                with self._lock:
                    self._done = total_size
                    self._status = "completed"
                    self._last_event = None
            else:
                save_state(self._part_path, state)
                with self._lock:
                    self._status = "paused"
        except Exception as err:
            with self._lock:
                self._status = "error"
                self._error = str(err)

    def _validate_content_range(self,content_range,expected_start,expected_end,expected_total):
        if not content_range:
            raise RuntimeError("Missing Content-Range header in 206 response")

        match = re.fullmatch(r"bytes\s+(\d+)-(\d+)/(\d+)", content_range.strip(), re.IGNORECASE)
        if not match:
            raise RuntimeError(f"Invalid Content_Range header: {content_range}")

        resp_start ,resp_end,resp_total = map(int,match.groups())
        if resp_start != expected_start or resp_end != expected_end or resp_total != expected_total:
            raise RuntimeError(
                f"Content-Range mismatch (server-side error): expected bytes {expected_start}-{expected_end}/{expected_total}, got {content_range}"
            )



    def _download_chunk(self, chunk, state, last_save, max_retries=5,target_url=None):
        url = target_url or self.url
        for attempt in range(max_retries):
            if self._stop_event.is_set() or chunk["current"] > chunk["end"]:
                return

            start = chunk["current"]
            end = chunk["end"]
            headers = {**DEFAULT_HEADERS, "Range": f"bytes={start}-{end}"}
            etag = state.get("etag")
            if etag and not etag.startswith("W/"):
                headers["If-Range"] = etag

            try:
                with requests.get(url, headers=headers, stream=True, timeout=(15, 60)) as r:
                    if r.status_code in RETRYABLE_STATUSES:
                        retry_after = r.headers.get("Retry-After")
                        delay = int(retry_after) if retry_after and retry_after.isdigit() else None
                        raise RetryableHTTPError(r.status_code, delay)

                    if r.status_code != 206:
                        raise RuntimeError(f"Fatal HTTP error: expected 206, got {r.status_code}")

                    if r.headers.get("Content-Encoding","identity").lower() != "identity":
                        raise RuntimeError("Unexpected encoding for byte range")
                    validator = r.headers.get("ETag") or r.headers.get("Last-Modified")
                    if etag and validator and validator != etag:
                        raise RuntimeError("File changed during download")

                    self._validate_content_range(
                        r.headers.get("Content-Range"),
                        start,
                        end,
                        state["total_size"]
                    )


                    with open(self._part_path, "r+b") as f:
                        f.seek(start)
                        for data in r.iter_content(chunk_size=65536):
                            if self._stop_event.is_set():
                                f.flush()
                                return
                            if not data:
                                continue

                            remaining = end - chunk["current"] + 1
                            if remaining <= 0:
                                break
                            if len(data) > remaining:
                                data = data[:remaining]

                            f.write(data)
                            f.flush()
                            self._tracker.add(len(data))

                            snapshot = None
                            with self._lock:
                                chunk["current"] += len(data)
                                self._done += len(data)
                                now = time.monotonic()
                                if last_save[0] is not None and now - last_save[0] >= 1.0:
                                    snapshot = dict(state, chunks=[c.copy() for c in state["chunks"]])
                                    # Only one worker may write the shared temporary file.
                                    last_save[0] = None

                            if snapshot is not None:
                                try:
                                    save_state(self._part_path, snapshot)
                                finally:
                                    with self._lock:
                                        last_save[0] = time.monotonic()

                            self._limiter.consume(len(data), self._stop_event)

                if chunk["current"] > end or self._stop_event.is_set():
                    return
                raise IOError(f"Connection dropped early at byte {chunk['current']}")

            except (requests.RequestException, IOError, RetryableHTTPError) as err:
                if self._stop_event.is_set():
                    return
                if attempt == max_retries - 1:
                    raise RuntimeError(f"Chunk failed after {max_retries} tries: {err}") from err

                wait_seconds = getattr(err, "retry_after", None) or (2 ** attempt)
                with self._lock:
                    self._last_event = f"Transient error ({err}), retrying in {wait_seconds}s"
                if self._stop_event.wait(wait_seconds):
                    return

                