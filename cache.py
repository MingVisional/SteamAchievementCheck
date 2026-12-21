import hashlib
import json
import os
import re
import tempfile
import threading
import time
from pathlib import Path


class MemoryCache:
    def __init__(self):
        self._data = {}
        self._lock = threading.RLock()

    def get(self, key, max_age=None):
        with self._lock:
            entry = self._data.get(key)
        if entry is None:
            return None
        saved_at, data = entry
        if max_age is not None and time.time() - saved_at > max_age:
            return None
        return data

    def set(self, key, data):
        with self._lock:
            self._data[key] = (time.time(), data)

    def delete(self, key):
        with self._lock:
            self._data.pop(key, None)

    def clear(self):
        with self._lock:
            self._data.clear()


class Cache:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    def _path(self, key):
        safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(key)).strip("._") or "entry"
        if len(safe) > 120:
            digest = hashlib.sha1(str(key).encode("utf-8")).hexdigest()[:12]
            safe = f"{safe[:96]}_{digest}"
        return self.directory / f"{safe}.json"

    def get(self, key, max_age=None):
        path = self._path(key)
        try:
            with self._lock:
                with open(path, "r", encoding="utf-8") as fh:
                    payload = json.load(fh)
        except (OSError, ValueError):
            return None
        if not isinstance(payload, dict) or "data" not in payload:
            return None
        if max_age is not None and time.time() - payload.get("saved_at", 0) > max_age:
            return None
        return payload["data"]

    def set(self, key, data):
        path = self._path(key)
        payload = {"saved_at": time.time(), "data": data}
        temp_path = None
        try:
            with self._lock:
                with tempfile.NamedTemporaryFile(
                    "w",
                    encoding="utf-8",
                    dir=self.directory,
                    prefix=".tmp_",
                    suffix=".json",
                    delete=False,
                ) as fh:
                    temp_path = fh.name
                    json.dump(payload, fh, ensure_ascii=False)
                os.replace(temp_path, path)
                temp_path = None
        finally:
            if temp_path and os.path.exists(temp_path):
                try:
                    os.unlink(temp_path)
                except OSError:
                    pass

    def delete(self, key):
        path = self._path(key)
        with self._lock:
            try:
                path.unlink()
            except FileNotFoundError:
                pass

    def clear(self):
        with self._lock:
            for path in self.directory.glob("*.json"):
                try:
                    path.unlink()
                except OSError:
                    pass
