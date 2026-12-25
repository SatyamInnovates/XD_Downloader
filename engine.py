from concurrent.futures import ThreadPoolExecutor
import os
import threading
import time
import requests
from limiter import SpeedLimiter
from probe import probe_url
from ranges import split_ranges
from speed import SpeedTracker
from state import delete_state, load_state, save_state

RETRYABLE_STATUSES = {429, 500, 502, 503, 504}

class RetryableHTTPError(Exception):
    def __init__(self,status_code,retry_after=None):
        super().__init__(f"HTTP {status_code}")
        self.status_code = status_code
        self.retry_after = retry_after



class DownloadTask:
    def __init__(self, url, filepath, workers=4, speed_limit=None):
        self.url = url
        self.filepath = filepath
        self.workers = workers
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread = None
        self._limiter = SpeedLimiter(speed_limit)
        self._tracker = None 

        self._status = "idle"  
        self._total_size = 0
        self._done = 0
        self._chunks = []
        self._error = None
        self._last_event = None


    def start(self):
        with self._lock:
            if (self._thread is not None and self._thread.is_alive()) or self._status == "completed":
                return False
            self._stop_event.clear()
            self._error = None
            self._last_event = None
            self._status = "probing"
            self._thread = threading.Thread(target=self._run,daemon=True)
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

    def set_speed_limit(self,bytes_per_second):
        self._limiter.set_rate(bytes_per_second)

    def get_status(self):
        with self._lock:
            total = self._total_size
            done = self._done
            tracker = self._tracker
            status = self._status
            error = self._error
            last_event = self._last_event
            chunks_copy = [dict(c) for c in self._chunks]

        speed = tracker.get_speed() if (tracker and status == "downloading") else 0.0
        percent = (done / total * 100.0) if total > 0 else 0.0
        remaining = max(0,total - done) if total > 0 else 0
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
                }


    def _can_resume(self, state, total_size, etag):
        return (
            state is not None
            and os.path.exists(self.filepath)
            and os.path.getsize(self.filepath) == total_size
            and state.get("url") == self.url
            and state.get("total_size") == total_size
            and state.get("etag") == etag
            )


    def _run_single(self):
        with self._lock:
            self._done = 0
            self._status = "downloading"
            self._last_event = "Single-stream mode (range requests not supported)"

        with requests.get(self.url,stream=True,timeout=30) as r:
            r.raise_for_status()
            with open(self.filepath,"wb") as f:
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
                    self._limiter.consume(len(data),self._stop_event)
        with self._lock:
            if self._total_size == 0:
                self._total_size = self._done
            self._status = "completed"


    def _run(self):
        try:
            total_size,supports_ranges,etag = probe_url(self.url)
            if self._stop_event.is_set():
                with self._lock:
                    self._status = "paused"
                return

            parent = os.path.dirname(self.filepath)
            if parent:
                os.makedirs(parent,exist_ok=True)

            with self._lock:
                self._total_size = total_size
                self._tracker = SpeedTracker(window_seconds=2.0)

            if not supports_ranges or total_size == 0:
                self._run_single()
                return

            existing_state = load_state(self.filepath)
            if self._can_resume(existing_state,total_size,etag):
                state = existing_state
                event = "Resuming from saved state"
            else:
                with open(self.filepath,"wb") as f:
                    f.truncate(total_size)

                chunks = split_ranges(total_size,self.workers)
                state = {
                    "url":self.url,
                    "total_size":total_size,
                    "etag":etag,
                    "chunks": [{"start": s, "end": e, "current": s} for s, e in chunks],
                }
                save_state(self.filepath, state)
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
                    pool.submit(self._download_chunk,chunk,state,last_save) for chunk in state["chunks"]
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
                save_state(self.filepath,state)
                with self._lock:
                    self._status = "error"
                    self._error = str(first_error)
            elif all_done:
                delete_state(self.filepath)
                with self._lock:
                    self._done = total_size
                    self._status = "completed"
                    self._last_event = None
            else :
                save_state(self.filepath,state)
                with self._lock:
                    self._status = "paused"
        except Exception as err:
            with self._lock:
                self._status = "error"
                self._error = str(err)

    def _download_chunk(self, chunk, state, last_save, max_retries=3):
        for attempt in range(max_retries):
            if self._stop_event.is_set() or chunk["current"] > chunk["end"]:
                return

            start = chunk["current"]
            end = chunk["end"]
            headers = {"Range": f"bytes={start}-{end}"}

            try:
                with requests.get(self.url, headers=headers, stream=True, timeout=15) as r:
                    if r.status_code in RETRYABLE_STATUSES:
                        retry_after = r.headers.get("Retry-After")
                        delay = int(retry_after) if retry_after and retry_after.isdigit() else None
                        raise RetryableHTTPError(r.status_code, delay)

                    if r.status_code != 206:
                        raise RuntimeError(f"Fatal HTTP error: expected 206, got {r.status_code}")

                    with open(self.filepath, "r+b") as f:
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

                            with self._lock:
                                chunk["current"] += len(data)
                                self._done += len(data)
                                now = time.monotonic()
                                if now - last_save[0] >= 1.0:
                                    save_state(self.filepath, state)
                                    last_save[0] = now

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