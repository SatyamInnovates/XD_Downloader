import os
import shutil
import threading
from urllib.parse import urlparse

_EXTRACTORS = None

DIRECT_EXTENSIONS = (
    ".zip", ".rar", ".7z", ".tar", ".gz", ".xz", ".bz2",
    ".iso", ".img", ".rpm", ".deb", ".appimage", ".exe", ".msi", ".dmg",
    ".bin", ".dat", ".apk", ".pdf", ".csv", ".json", ".txt",
)


def _get_extractors():
    global _EXTRACTORS
    if _EXTRACTORS is None:
        from yt_dlp.extractor import list_extractors
        _EXTRACTORS = [ie for ie in list_extractors() if ie.ie_key() != "Generic"]
    return _EXTRACTORS



def detect_extractor(url):
    path = urlparse(url).path.lower()
    if path.endswith(DIRECT_EXTENSIONS):
        return None

    try:
        for ie in _get_extractors():
            if ie.suitable(url):
                return ie.ie_key()

    except ImportError:
        return None
    return None

def probe_generic_media(url):
    try:
        import yt_dlp
        from yt_dlp.utils import DownloadError
    except ImportError:
        return False

    opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
    }
    if not shutil.which("deno") and shutil.which("node"):
        opts["js_runtimes"] = {"node": {}}

    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
            return bool(info)
    except (DownloadError, Exception):
        return False



class YtDlpTask:
    def __init__(self, url, output_dir=".", filename=None, speed_limit=None):
        self.url = url
        self.output_dir = os.fspath(output_dir) or "."
        self.custom_filename = filename
        self.filepath = os.path.join(self.output_dir, filename) if filename else ""
        self.filename = filename or url

        self._speed_limit = speed_limit
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread = None

        self._status = "idle"
        self._total_size = 0
        self._done = 0
        self._speed = 0.0
        self._eta_seconds = None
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
            return


    def pause(self, wait=True):
            self._stop_event.set()
            with self._lock:
                if self._status in ("probing", "downloading"):
                    self._status = "pausing"
                thread = self._thread

            if wait and thread is not None and thread is not threading.current_thread():
                thread.join()


    def set_speed_limit(self, bytes_per_second):
        with self._lock:
            self._speed_limit = bytes_per_second

    
    def get_status(self):
            with self._lock:
                total = self._total_size
                done = self._done
                status = self._status
                speed = self._speed if status == "downloading" else 0.0
                eta = self._eta_seconds if status == "downloading" else None
                error = self._error
                last_event = self._last_event
                filename = self.filename
                filepath = self.filepath

            percent = (done / total * 100.0) if total > 0 else 0.0
            return {
                "status": status,
                "done": done,
                "total": total,
                "percent": percent,
                "speed": speed,
                "eta_seconds": eta,
                "error": error,
                "last_event": last_event,
                "chunks": [],
                "resumable": True,
                "filename": filename,
                "filepath": filepath,
            }


    def _build_opts(self):
        from yt_dlp.utils import DownloadCancelled

        def progress_hook(d):
            if self._stop_event.is_set():
                raise DownloadCancelled("Paused by user")

            st = d.get("status")
            path = d.get("filename")
            with self._lock:
                if path:
                    self.filepath = path
                    self.filename = os.path.basename(path)
                if st == "downloading":
                    self._status = "downloading"
                    self._done = d.get("downloaded_bytes") or 0
                    self._total_size = (
                        d.get("total_bytes") or d.get("total_bytes_estimate") or self._total_size
                    )
                    self._speed = d.get("speed") or 0.0
                    self._eta_seconds = d.get("eta")
                elif st == "finished":
                    self._last_event = "Stream downloaded, finalizing..."



        def postprocessor_hook(d):
            st = d.get("status")
            info = d.get("info_dict") or {}
            final_path = info.get("filepath")
            with self._lock:
                if st == "started":
                    self._last_event = "Merging video and audio..."
                elif st == "finished" and final_path:
                    self.filepath = final_path
                    self.filename = os.path.basename(final_path)          

        has_ffmpeg = bool(shutil.which("ffmpeg"))
        if self.custom_filename:
            stem = os.path.splitext(self.custom_filename)[0]
            outtmpl = f"{stem}.%(ext)s"
        else:
            outtmpl = "%(title).120s [%(id)s].%(ext)s"

        opts = {
            "paths": {"home": self.output_dir},
            "outtmpl": outtmpl,
            "format": "bv*+ba/b" if has_ffmpeg else "b",
            "continuedl": True,
            "noplaylist": True,
            "quiet": True,
            "noprogress": True,
            "no_warnings": True,
            "progress_hooks": [progress_hook],
            "postprocessor_hooks": [postprocessor_hook],
        }

        if has_ffmpeg:
            opts["merge_output_format"] = "mp4"
        if not shutil.which("deno") and shutil.which("node"):
            opts["js_runtimes"] = {"node":{}}

        with self._lock:
            limit = self._speed_limit
        if limit and limit > 0:
            opts["ratelimit"] = int(limit)

        if not has_ffmpeg:
            with self._lock:
                self._last_event = "ffmpeg not found; using single pre-merged format"

        return opts

    def _run(self):
        try:
            import yt_dlp
            from yt_dlp.utils import DownloadCancelled, DownloadError
        except ImportError:
            with self._lock:
                self._status = "error"
                self._error = 'yt-dlp is not installed. Run: pip install -U "yt-dlp[default,deno]"'
            return

        try:
            os.makedirs(self.output_dir, exist_ok=True)
            opts = self._build_opts()
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(self.url, download=True)
                if info:
                    requested = info.get("requested_downloads") or []
                    final_path = (
                        requested[0].get("filepath")
                        if requested and isinstance(requested[0], dict)
                        else ydl.prepare_filename(info)
                    )
                    if final_path:
                        with self._lock:
                            self.filepath = final_path
                            self.filename = os.path.basename(final_path)

            if self._stop_event.is_set():
                with self._lock:
                    self._status = "paused"
                return

            with self._lock:
                if self.filepath and os.path.exists(self.filepath):
                    final_size = os.path.getsize(self.filepath)
                    self._done = final_size
                    self._total_size = final_size
                self._speed = 0.0
                self._eta_seconds = 0
                self._status = "completed"
                self._last_event = None

        except DownloadCancelled:
            with self._lock:
                self._speed = 0.0
                self._status = "paused"
        except DownloadError as err:
            if self._stop_event.is_set():
                with self._lock:
                    self._speed = 0.0
                    self._status = "paused"
            else:
                with self._lock:
                    self._speed = 0.0
                    self._status = "error"
                    self._error = str(err).splitlines()[-1]
        except Exception as err:
            with self._lock:
                self._speed = 0.0
                self._status = "error"
                self._error = str(err)



                