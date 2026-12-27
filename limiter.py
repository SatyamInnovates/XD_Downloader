import threading
import time


class SpeedLimiter:
    def __init__(self,bytes_per_sec=None):
        self.lock = threading.Lock()
        self.changed = threading.Event()
        self.rate = None
        self.tokens =0.0
        self.last_refill = time.monotonic()
        self.set_rate(bytes_per_sec)

    def set_rate(self,bytes_per_sec):
        with self.lock:
            self.changed.set()
            self.changed = threading.Event()
            if bytes_per_sec is None or bytes_per_sec <= 0:
                self.rate = None
                self.tokens = 0.0
            else:
                self.rate = float(bytes_per_sec)
                self.tokens = self.rate
            self.last_refill = time.monotonic()

    def consume(self,num_bytes,stop_event=None):
        with self.lock:
            if not self.rate:
                return

            now = time.monotonic()
            elapsed = now - self.last_refill
            self.last_refill = now

            self.tokens = min(self.rate,self.tokens + elapsed * self.rate)
            self.tokens -= num_bytes
            wait_time = (-self.tokens / self.rate) if self.tokens < 0 else 0.0

            changed = self.changed

        deadline = now + wait_time
        while wait_time > 0:
            if stop_event is not None and stop_event.is_set():
                return
            if changed.wait(min(wait_time,0.1)):
                return
            wait_time = deadline - time.monotonic()


def parse_speed_limit(user_input):
    text = user_input.strip().upper().removesuffix("/S").strip()
    if not text or text in {"0", "NONE", "UNLIMITED"}:
        return None

    units = {"GB": 1024**3, "MB": 1024**2, "KB": 1024, "B": 1}
    for suffix, multiplier in units.items():
        if text.endswith(suffix):
            value = float(text[:-len(suffix)].strip())
            break
    else:
        value = float(text)
        multiplier = 1024

    limit = value * multiplier
    if not 1 <= limit < float("inf"):
        raise ValueError("Invalid speed limit")
    return int(limit)