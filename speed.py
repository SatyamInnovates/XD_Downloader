from collections import deque
import threading
import time

class SpeedTracker:
    def __init__(self,window_seconds=2.0):
        self.window_seconds = window_seconds
        self.samples = deque()
        self.lock = threading.Lock()
        self.start_time = time.monotonic()

    def add(self,num_bytes):
        now = time.monotonic()
        with self.lock:
            self.samples.append((now,num_bytes))
            self._prune(now)

    def _prune(self,now):
        cutoff = now - self.window_seconds
        while self.samples and self.samples[0][0] < cutoff:
            self.samples.popleft()

    def get_speed(self):
        now = time.monotonic()
        with self.lock:
            self._prune(now)
            if not self.samples:
                return 0.0

            total_bytes = sum(size for _, size in self.samples)
            elapsed = min(now - self.start_time,self.window_seconds)
            if elapsed <= 0:
                return 0.0
            return total_bytes / elapsed








def format_bytes(num_bytes):
    for unit in ("B", "KB", "MB", "GB"):
        if num_bytes < 1024:
            return f"{num_bytes:.2f} {unit}"
        num_bytes /= 1024
    return f"{num_bytes:.2f} TB"

def format_eta(remaining_bytes, speed_bps):
    if speed_bps <= 0:
        return "--:--"
    seconds = int(remaining_bytes / speed_bps)
    mins, secs = divmod(seconds, 60)
    hours, mins = divmod(mins, 60)
    if hours > 0:
        return f"{hours:02d}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"