import requests
from concurrent.futures import ThreadPoolExecutor
import hashlib
import time
from probe import probe_url
from ranges import split_ranges
from state import delete_state,load_state,save_state
import os
import threading
from speed import SpeedTracker,format_eta,format_bytes
from limiter import SpeedLimiter,parse_speed_limit


# r = requests.head("https://x.com/SAN_AI_FACTS/status/2135287977529995487",allow_redirects=True)
# print(r.status_code)
# print(r.headers)

# r = requests.get("http://proof.ovh.net/files/100Mb.dat", headers={"Range": "bytes=0-0"}, stream=True)
# print(r.status_code, r.headers.get("Content-Range"))


RETRYABLE_STATUSES = {429, 500, 502, 503, 504}


class RetryableHTTPError(Exception):
    def __init__(self, status_code, retry_after=None):
        super().__init__(f"HTTP {status_code}")
        self.status_code = status_code
        self.retry_after = retry_after



def download_chunk(url, chunk, filepath, state, lock, stop_event, last_save, tracker,limiter = None,max_retries=3):
    for attempt in range(max_retries):
        if stop_event.is_set() or chunk["current"] > chunk["end"]:
            return
        
        start = chunk["current"]
        end = chunk["end"]
        headers = {"Range": f"bytes={start}-{end}"}

        try:
            with requests.get(url, headers=headers, stream=True, timeout=15) as r:
                if r.status_code in RETRYABLE_STATUSES:
                    retry_after = r.headers.get("Retry-After")
                    delay = int(retry_after) if retry_after and retry_after.isdigit() else None
                    raise RetryableHTTPError(r.status_code, delay)

                if r.status_code != 206:
                    raise RuntimeError(f"Fatal HTTP error: expected 206, got {r.status_code}")

                with open(filepath, "r+b") as f:
                    f.seek(start)
                    for data in r.iter_content(chunk_size=65536):
                        if stop_event.is_set():
                            f.flush()
                            return
                        if not data:
                            continue

                        f.write(data)
                        f.flush()
                        tracker.add(len(data))
                        if limiter is not None:
                            limiter.consume(len(data),stop_event)

                        
                        



                        with lock:
                            chunk["current"] += len(data)
                            now = time.time()
                            if now - last_save[0] >= 1.0:
                                save_state(filepath, state)
                                last_save[0] = now

            if chunk["current"] > end:
                return
            raise IOError(f"Connection dropped early at byte {chunk['current']}")

        except (requests.RequestException, IOError, RetryableHTTPError) as err:
            if attempt == max_retries - 1:
                raise RuntimeError(f"Chunk failed after {max_retries} tries: {err}") from err

            wait_seconds = getattr(err, "retry_after", None) or (2 ** attempt)
            print(f"Transient error ({err}). Retrying in {wait_seconds}s...")
            if stop_event.wait(wait_seconds):
                return



def can_resume(state,url,total_size,etag,filepath):
    return (
        state is not None
        and os.path.exists(filepath)
        and os.path.getsize(filepath) == total_size
        and state.get("url") == url
        and state.get("total_size") == total_size
        and state.get("etag") == etag
    )


def download_single(url,filepath):
    with requests.get(url,stream=True,timeout=30) as r:
        r.raise_for_status()
        with open(filepath,"wb") as f:
            for data in r.iter_content(chunk_size=65536):
                if data:
                    f.write(data)




def download_file(url, filepath, workers=4,speed_limit=None):
    total_size, supports_ranges, etag = probe_url(url)


    if not supports_ranges or total_size == 0:
        print("Server does not support ranges. Downloading in single stream...")
        with requests.get(url, stream=True, timeout=30) as r:
            r.raise_for_status()
            with open(filepath, "wb") as f:
                for data in r.iter_content(chunk_size=65536):
                    if data:
                        f.write(data)
        return

    existing_state = load_state(filepath)

    if can_resume(existing_state, url, total_size, etag, filepath):
        state = existing_state
        done = sum(c["current"] - c["start"] for c in state["chunks"])
        print(f"Resuming download: {done:,} / {total_size:,} bytes already saved.")
    else:
        with open(filepath, "wb") as f:
            f.truncate(total_size)

        chunks = split_ranges(total_size, workers)
        state = {
            "url": url,
            "total_size": total_size,
            "etag": etag,
            "chunks": [{"start": s, "end": e, "current": s} for s, e in chunks],
        }
        save_state(filepath, state)
        print(f"Starting fresh download ({total_size:,} bytes across {len(chunks)} threads)...")

    lock = threading.Lock()
    stop_event = threading.Event()
    last_save = [time.time()]
    tracker = SpeedTracker(window_seconds=2.0)
    limiter = SpeedLimiter(speed_limit)

    with ThreadPoolExecutor(max_workers=len(state["chunks"])) as pool:
        futures = [
            pool.submit(download_chunk, url, chunk, filepath, state, lock, stop_event, last_save,tracker,limiter)
            for chunk in state["chunks"]
        ]
        try:
            while not all(f.done() for f in futures):
                with lock:
                    done = sum(c["current"] - c["start"] for c in state["chunks"])

                speed = tracker.get_speed()
                percent = (done / total_size) * 100
                eta = format_eta(total_size - done,speed)
                print(
                    f"\r{percent:5.1f}% | {format_bytes(done)} / {format_bytes(total_size)} "
                    f"| {format_bytes(speed)}/s | ETA: {eta}   ",
                    end="",
                    flush=True,
                )
                time.sleep(0.2)

            
            for future in futures:
                future.result()

            done = sum(c["current"] - c["start"] for c in state["chunks"])
            percent = (done / total_size) * 100
            print(
                f"\r{percent:5.1f}% | {format_bytes(done)} / {format_bytes(total_size)} "
                f"| Done!            "
            )
        except KeyboardInterrupt:
            print("\nPausing... stopping threads cleanly.")
            stop_event.set()
        except Exception:
            stop_event.set()
            save_state(filepath, state)
            raise

    if all(c["current"] > c["end"] for c in state["chunks"]):
        delete_state(filepath)
        print("Download complete!")
    else:
        save_state(filepath, state)
        done = sum(c["current"] - c["start"] for c in state["chunks"])
        print(f"Paused safely at {done:,} / {total_size:,} bytes. Run again to resume.")



def sha256_file(filepath):
    h = hashlib.sha256()
    with open(filepath,"rb") as f:
        while True:
            block = f.read(65536)
            if not block:
                break
            h.update(block)
    return h.hexdigest()




if __name__ == "__main__":
    raw_limit = input("Speed limit (e.g. 500KB, 2MB, or Enter for unlimited): ")
    try:
        speed_limit = parse_speed_limit(raw_limit)
    except ValueError:
        print("Invalid speed format. Running with unlimited speed.")
        speed_limit = None

    download_file(
        "http://proof.ovh.net/files/100Mb.dat",
        "test_100mb.dat",
        workers=4,
        speed_limit=speed_limit,
    )


    