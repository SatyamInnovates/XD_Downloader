import threading
import time


class SpeedLimiter:
    def __init__(self,bytes_per_sec=None):
        self.lock = threading.Lock()
        self.rate = None
        self.tokens =0.0
        self.last_refill = time.monotonic()
        self.set_rate(bytes_per_sec)

    def set_rate(self,bytes_per_sec):
        with self._lock:
            self.rate = bytes_per_sec
            if bytes_per_sec:
                self.tokens = min(self.tokens,bytes_per_sec)


    def set_rate(self,bytes_per_sec):
        with self.lock:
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

        if wait_time > 0:
            if stop_event is not None:
                stop_event.wait(wait_time)
            else:
                time.sleep(wait_time)

        if not self.rate:
            return None
        


def parse_speed_limit(user_input):
    text = user_input.strip().upper().removesuffix("/S").strip()
    if not text or text in {"0", "NONE", "UNLIMITED"}:
        return None

    units = {"GB": 1024**3, "MB": 1024**2, "KB": 1024, "B": 1}
    for suffix, multiplier in units.items():
        if text.endswith(suffix):
            value = float(text[:-len(suffix)].strip())
            return int(value * multiplier)

    return int(float(text) * 1024)