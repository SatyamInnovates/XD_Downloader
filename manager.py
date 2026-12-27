import os
import threading
import uuid
import json

from engine import DownloadTask
from filenames import (extract_filename,resolve_unique_path,good_filename,validate_url,download_paths)
from probe import probe_filename_info
from limiter import SpeedLimiter
from state import load_state
from yt_task import YtDlpTask, detect_extractor, probe_generic_media

ACTIVE_STATUSES = ("probing", "downloading", "pausing")


class DownloadManager:

    def __init__(self,max_concurrent=2,default_workers=4,default_output=".",global_speed_limit=None,storage_path="downloads.json",):
            if max_concurrent < 1:
                raise ValueError("max_concurrent must be at least 1")

            self.max_concurrent = max_concurrent
            self.default_workers = default_workers
            self.default_output = default_output
            self.global_limiter = SpeedLimiter(global_speed_limit)
            self._global_speed_limit = global_speed_limit
            self.storage_path = os.fspath(storage_path) if storage_path else None

            self._lock = threading.Lock()
            self._save_lock = threading.Lock()
            self._save_thread = None
            self._entries = {}
            self._load()



    def add(self,url,output_dir=None,filename=None,workers=None,speed_limit=None,overwrite=False,auto_start=True,):
        clean_url = validate_url(url)
        target_dir = os.fspath(output_dir or self.default_output)

        if workers is not None and workers < 1:
            raise ValueError("Workers must be at least 1")
        os.makedirs(target_dir,exist_ok=True)

        if detect_extractor(clean_url):
            custom_name = good_filename(filename) if filename else None
            filepath = os.path.join(target_dir, custom_name) if custom_name else ""
            display_name = custom_name or clean_url
            with self._lock:
                task_id = uuid.uuid4().hex[:8]
                self._entries[task_id] = {
                    "id": task_id,
                    "url": clean_url,
                    "backend": "ytdlp",
                    "output_dir": target_dir,
                    "custom_filename": custom_name,
                    "filepath": filepath,
                    "filename": display_name,
                    "workers": workers or self.default_workers,
                    "speed_limit": speed_limit,
                    "overwrite": overwrite,
                    "state": "queued" if auto_start else "paused",
                    "task": None,
                }
                self._pump_queue_locked()
            self._save()
            return task_id

        if filename:
            safe_name = good_filename(filename)
        else:
            probed = probe_filename_info(clean_url)
            final_url, content_disposition = probed if probed else (clean_url, None)
            safe_name = extract_filename(final_url, content_disposition)

        with self._lock:
            reserved = {
                os.path.normcase(os.path.abspath(path))
                for entry in self._entries.values()
                if entry["filepath"]
                for path in download_paths(entry["filepath"])
            }
            if self.storage_path:
                storage = os.path.normcase(os.path.abspath(self.storage_path))
                reserved.update((storage, storage + ".tmp"))
            filepath = resolve_unique_path(
                target_dir, safe_name, overwrite=overwrite, url=clean_url, reserved=reserved
            )
            task_id = uuid.uuid4().hex[:8]
            self._entries[task_id] = {
                "id": task_id,
                "url": clean_url,
                "backend": "http",
                "output_dir": target_dir,
                "custom_filename": None,
                "filepath": filepath,
                "filename": os.path.basename(filepath),
                "workers": workers or self.default_workers,
                "speed_limit": speed_limit,
                "overwrite": overwrite,
                "state": "queued" if auto_start else "paused",
                "task": None,
            }
            
            self._pump_queue_locked()
        self._save()
        return task_id


    def pause(self, task_id, wait=False):
            task_to_pause = None
            with self._lock:
                entry = self._get_entry_locked(task_id)
                if entry["state"] == "queued":
                    entry["state"] = "paused"
                elif entry["task"] is not None:
                    task_to_pause = entry["task"]
                    entry["state"] = "paused"

            if task_to_pause is not None:
                task_to_pause.pause(wait=wait)

            with self._lock:
                self._pump_queue_locked()
            self._save()

    def resume(self, task_id):
        with self._lock:
            entry = self._get_entry_locked(task_id)
            status = self._entry_status_locked(entry)
            if status in ACTIVE_STATUSES or status == "completed":
                return
            entry["state"] = "queued"
            self._pump_queue_locked()
        self._save()


    def remove(self,task_id,delete_files=False):
        task_to_stop = None
        filepath = None

        with self._lock:
            entry = self._get_entry_locked(task_id)
            task_to_stop = entry["task"]
            filepath = entry["filepath"]
            entry_url = entry["url"]
            backend = entry.get("backend", "http")
            completed = entry["state"] == "completed"
            if not completed:
                entry["state"] = "paused"

        if task_to_stop is not None:
            task_to_stop.pause(wait=True)
            status = task_to_stop.get_status()
            completed = status["status"] == "completed"
            filepath = status.get("filepath") or filepath

        if delete_files and filepath:
            if completed:
                if os.path.exists(filepath):
                    os.remove(filepath)
            elif backend == "ytdlp":
                for path in (filepath + ".part", filepath + ".ytdl"):
                    if os.path.exists(path):
                        os.remove(path)
            else:
                _, part, state_path, tmp_path = download_paths(filepath)
                state = load_state(part)
                if isinstance(state, dict) and state.get("url") == entry_url:
                    for path in (tmp_path, part, state_path):
                        if os.path.exists(path):
                            os.remove(path)

        with self._lock:
            del self._entries[task_id]
            self._pump_queue_locked()
        self._save()


    def pause_all(self, wait=True):
        with self._lock:
            tasks = []
            for entry in self._entries.values():
                if entry["state"] == "queued":
                    entry["state"] = "paused"
                if entry["task"] is not None:
                    tasks.append(entry["task"])
                    entry["state"] = "paused"

        for task in tasks:
            task.pause(wait=wait)

        self._save()

    def get_status(self, task_id):
            with self._lock:
                self._pump_queue_locked()
                entry = self._get_entry_locked(task_id)
                return self._snapshot_locked(entry)

    def get_all_status(self):
        with self._lock:
            self._pump_queue_locked()
            rows = [self._snapshot_locked(e) for e in self._entries.values()]
            changed = any(
                e.get("last_saved_status") != r["status"]
                for e, r in zip(self._entries.values(), rows)
            )
            # Keep disk writes off the GUI timer, coalescing changes between polls.
            if changed and self.storage_path:
                if self._save_thread is None or not self._save_thread.is_alive():
                    self._save_thread = threading.Thread(target=self._save)
                    self._save_thread.start()
        return rows



    def _get_entry_locked(self, task_id):
            if task_id not in self._entries:
                raise KeyError(f"Unknown download id: {task_id}")
            return self._entries[task_id]

    def _entry_status_locked(self, entry):
        if entry["state"] == "queued":
            return "queued"
        if entry["task"] is not None:
            return entry["task"].get_status()["status"]
        return entry["state"]

    def _active_count_locked(self):
        return sum(
            1
            for entry in self._entries.values()
            if self._entry_status_locked(entry) in ACTIVE_STATUSES
        )


    def _pump_queue_locked(self):
            active = self._active_count_locked()
            for entry in self._entries.values():
                if active >= self.max_concurrent:
                    break
                if entry["state"] == "queued":
                    if entry.get("backend") == "ytdlp":
                        effective_limit = (
                            entry["speed_limit"]
                            if entry["speed_limit"] is not None
                            else self._global_speed_limit
                        )
                        task = YtDlpTask(
                            entry["url"],
                            output_dir=entry.get("output_dir") or self.default_output,
                            filename=entry.get("custom_filename"),
                            speed_limit=effective_limit,
                        )
                    else:
                        task = DownloadTask(
                            entry["url"],
                            entry["filepath"],
                            workers=entry["workers"],
                            speed_limit=entry["speed_limit"],
                            overwrite=entry["overwrite"],
                            limiter=None if entry["speed_limit"] else self.global_limiter,
                        )
                    entry["task"] = task
                    entry["state"] = "active"
                    task.start()
                    active += 1


    def _snapshot_locked(self, entry):
            done = entry.get("saved_done", 0)
            total = entry.get("saved_total", 0)
            percent = (done / total * 100.0) if total > 0 else 0.0

            base = {
                "id": entry["id"],
                "url": entry["url"],
                "filepath": entry["filepath"],
                "filename": entry["filename"],
                "status": self._entry_status_locked(entry),
                "done": done,
                "total": total,
                "percent": percent,
                "speed": 0.0,
                "resumable": True,
                "error": None,
                "last_event": None,
            }
            if entry["task"] is not None and entry["state"] != "queued":
                snap = entry["task"].get_status()
                if not snap.get("filepath"):
                    snap.pop("filepath", None)
                if snap.get("filename") == entry["url"]:
                    snap.pop("filename", None)
                base.update(snap)
                if snap.get("filepath"):
                    entry["filepath"] = snap["filepath"]
                if snap.get("filename"):
                    entry["filename"] = snap["filename"]
            return base

    def set_global_speed_limit(self, bytes_per_sec):
        if bytes_per_sec is not None and bytes_per_sec <= 0:
            raise ValueError("Speed limit must be greater than 0 or None")
        with self._lock:
            self._global_speed_limit = bytes_per_sec
            self.global_limiter.set_rate(bytes_per_sec)
            for entry in self._entries.values():
                if (
                    entry.get("backend") == "ytdlp"
                    and entry["speed_limit"] is None
                    and entry["task"] is not None
                ):
                    entry["task"].set_speed_limit(bytes_per_sec)


    def _save(self):
        if not self.storage_path:
            return
        with self._save_lock:
            # Serialize writers before taking the snapshot so older saves cannot win.
            with self._lock:
                records,statuses = self._records_locked()
            tmp_path = self.storage_path + ".tmp"
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(records, f, indent=2)
            os.replace(tmp_path, self.storage_path)
            with self._lock:
                for entry,status in statuses:
                    entry["last_saved_status"] = status

    def _records_locked(self):
        records = []
        statuses = []
        for entry in self._entries.values():
            snap = self._snapshot_locked(entry)
            status = snap["status"]
            if status in ACTIVE_STATUSES or status == "queued":
                status = "paused"

            records.append({
                "id": entry["id"],
                "url": entry["url"],
                "backend": entry.get("backend", "http"),
                "output_dir": entry.get("output_dir"),
                "custom_filename": entry.get("custom_filename"),
                "filepath": snap["filepath"],
                "filename": snap["filename"],
                "workers": entry["workers"],
                "speed_limit": entry["speed_limit"],
                "overwrite": entry["overwrite"],
                "status": status,
                "state": status,
                "done": snap["done"],
                "total": snap["total"],
            })

            statuses.append((entry,snap["status"]))
        return records,statuses

    def _load(self):
        if not self.storage_path or not os.path.exists(self.storage_path):
            return

        try:
            with open(self.storage_path,"r",encoding="utf-8") as f:
                records = json.load(f)
        except (OSError,json.JSONDecodeError):
            return


        for rec in records:
            state = rec.get("state","paused")
            if state in ACTIVE_STATUSES or state == "queued":
                state = "paused"

            self._entries[rec["id"]] = {
                "id": rec["id"],
                "url": rec["url"],
                "backend": rec.get("backend", "http"),
                "output_dir": rec.get("output_dir"),
                "custom_filename": rec.get("custom_filename"),
                "filepath": rec["filepath"],
                "filename": rec["filename"],
                "workers": rec.get("workers", self.default_workers),
                "speed_limit": rec.get("speed_limit"),
                "overwrite": rec.get("overwrite", False),
                "state": state,
                "task": None,
                "saved_done": rec.get("done", 0),
                "saved_total": rec.get("total", 0),
                "last_saved_status": state,
            }

