"""Watch and reconcile owner-approved roots without following filesystem links."""
import logging
from datetime import datetime, timezone
from fnmatch import fnmatchcase
import json
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys
from threading import Event
import tomllib
import unicodedata

from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

from ave_shared.embedding import Encoder
from ave_shared.knowledge import digest, file_path, path_key
from .outbox import Outbox, QueueFull
from .parsers import RAW_LIMIT, SUPPORTED

log = logging.getLogger(__name__)


def safe_entry(info):
    return not (stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400)


def stable_read(path):
    before = path.lstat()
    if not safe_entry(before) or not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
        raise ValueError("Unsafe file")
    if before.st_size > RAW_LIMIT:
        raise ValueError("Input too large")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
                 | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(fd, "rb") as stream:
        opened = os.fstat(stream.fileno())
        if (not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1 or not os.path.samestat(before, opened)
                or not opened_target(stream.fileno(), path)):
            raise ValueError("Path changed before read")
        data = stream.read(RAW_LIMIT + 1)
        end = os.fstat(stream.fileno())
        if (end.st_mtime_ns, end.st_ctime_ns, end.st_size) != (opened.st_mtime_ns, opened.st_ctime_ns, opened.st_size):
            raise ValueError("File changed during read")
        if (len(data) > RAW_LIMIT or len(data) != end.st_size or end.st_nlink != 1
                or not opened_target(stream.fileno(), path) or path.resolve(strict=True) != path
                or not os.path.samestat(end, path.lstat())):
            raise ValueError("Unstable file")
    return data, datetime.fromtimestamp(end.st_mtime_ns / 1e9, timezone.utc)


def opened_target(fd, path):
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        import msvcrt

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        get_name = kernel.GetFinalPathNameByHandleW
        get_name.argtypes = (wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD)
        get_name.restype = wintypes.DWORD
        target = ctypes.create_unicode_buffer(32768)
        size = get_name(msvcrt.get_osfhandle(fd), target, len(target), 0)
        if not 0 < size < len(target):
            return False
        value = target.value
        if value.startswith("\\\\?\\UNC\\"):
            value = "\\\\" + value[8:]
        elif value.startswith("\\\\?\\"):
            value = value[4:]
        return Path(value) == path
    if sys.platform == "darwin":
        import fcntl

        return Path(os.fsdecode(fcntl.fcntl(fd, 50, bytes(1024)).split(b"\0", 1)[0])) == path
    return Path(os.readlink(f"/proc/self/fd/{fd}")) == path


class Changes(FileSystemEventHandler):
    def __init__(self, changed):
        self.changed = changed

    def on_any_event(self, event):
        if event.event_type in {"created", "deleted", "modified", "moved"} and not (
            event.is_directory and event.event_type == "modified"
        ):
            self.changed.set()


class Indexer:
    def __init__(self, config_path, device, token_file):
        config = tomllib.loads(config_path.read_text(encoding="utf-8"))
        if config["device_id"] != str(device):
            raise ValueError("Wrong index configuration enrollment")
        self.device = device
        self.state_dir = Path(config["state_dir"])
        model_dir = Path(config["model_dir"])
        if not self.state_dir.is_absolute() or not model_dir.is_absolute():
            raise ValueError("Use absolute state and model paths")
        self.state_dir = self.state_dir.resolve()
        self.encoder = Encoder(model_dir.resolve())
        self.ignores = config.get("ignore", [])
        if not isinstance(self.ignores, list) or not all(isinstance(pattern, str) for pattern in self.ignores):
            raise ValueError("ignore must contain only glob strings")
        self.roots = {}
        for alias, value in config["roots"].items():
            path_key(alias)
            root = Path(value)
            if "/" in alias or not root.is_absolute() or root.resolve() != root:
                raise ValueError("Invalid watch root")
            private = [self.state_dir, model_dir.resolve(), token_file.resolve(), config_path.resolve()]
            if any(p.is_relative_to(root) for p in private) or any(
                root.is_relative_to(p) or p.is_relative_to(root) for p in self.roots.values()
            ):
                raise ValueError("Overlapping or private watch root")
            self.roots[alias] = root
        self.changed = Event()

    def scan(self, queue, alias, root):
        info = root.lstat()
        if not stat.S_ISDIR(info.st_mode) or not safe_entry(info) or root.resolve(strict=True) != root:
            return
        identity = f"{info.st_dev}:{info.st_ino}"
        with queue.db:
            queue.db.execute("INSERT OR IGNORE INTO roots VALUES (?,?,?)", (alias, str(root), identity))
        pinned = queue.db.execute("SELECT local_path,fs_identity FROM roots WHERE alias=?", (alias,)).fetchone()
        if tuple(pinned) != (str(root), identity):
            return
        seen = {}
        collisions = set()
        directories = [root]
        while directories:
            directory = directories.pop()
            if directory.resolve(strict=True) != directory or not safe_entry(directory.lstat()):
                raise OSError("Directory changed during traversal")
            with os.scandir(directory) as entries:
                for entry in entries:
                    if entry.name.startswith(".") or entry.name in {"node_modules", "__pycache__"}:
                        continue
                    path = Path(entry.path)
                    key = unicodedata.normalize("NFC", f"{alias}/{path.relative_to(root).as_posix()}")
                    if any(fnmatchcase(key, pattern) for pattern in self.ignores):
                        continue
                    record = entry.stat(follow_symlinks=False)
                    if not safe_entry(record):
                        continue
                    if stat.S_ISDIR(record.st_mode):
                        directories.append(path)
                    elif stat.S_ISREG(record.st_mode) and path.suffix.lower() in SUPPORTED:
                        try:
                            file_path(key)
                        except ValueError:
                            continue
                        if key in seen:
                            collisions.add(key)
                        seen[key] = path
        for key, path in sorted(seen.items()):
            if key in collisions:
                continue
            try:
                data, mtime = stable_read(path)
                sha = digest(data)
                old = queue.db.execute("SELECT raw_sha,mtime,live FROM files WHERE path=?", (key,)).fetchone()
                if old and tuple(old) == (sha, mtime.isoformat(), 1):
                    continue
                result = subprocess.run(
                    [sys.executable, "-I", "-m", "ave_node.parsers", path.suffix.lower()],
                    input=data, capture_output=True, timeout=30, check=True,
                    env={key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR", "TMP", "TEMP") if key in os.environ},
                )
                queue.record(key, sha, mtime, json.loads(result.stdout), self.encoder.encode)
            except QueueFull:
                raise
            except (ValueError, OSError, subprocess.SubprocessError) as error:
                log.warning("Indexing skipped a snapshot (%s)", type(error).__name__)
        if os.path.samestat(info, root.lstat()) and root.resolve(strict=True) == root:
            self.withdraw(queue, alias, seen)

    @staticmethod
    def withdraw(queue, alias, seen):
        rows = queue.db.execute("SELECT path FROM files WHERE live=1 AND substr(path,1,?)=? ORDER BY path",
                                (len(alias) + 1, alias + "/")).fetchall()
        for row in rows:
            if row[0] not in seen:
                queue.record(row[0], None, None, None, None)

    def run(self, stop):
        with Outbox(self.state_dir, self.device) as queue:
            while not stop.is_set():
                observer = Observer()
                handler = Changes(self.changed)
                try:
                    for root in self.roots.values():
                        if root.is_dir():
                            observer.schedule(handler, str(root), recursive=True)
                    self.changed.clear()
                    observer.start()
                    for row in queue.db.execute("SELECT alias FROM roots").fetchall():
                        if row[0] not in self.roots:
                            self.withdraw(queue, row[0], {})
                    for alias, root in self.roots.items():
                        if stop.is_set():
                            break
                        try:
                            self.scan(queue, alias, root)
                        except OSError:
                            log.warning("Watch root unavailable or incomplete")
                    for _ in range(300):
                        if stop.wait(1) or self.changed.is_set() or not observer.is_alive():
                            break
                except (OSError, sqlite3.OperationalError, QueueFull):
                    log.warning("Indexing will retry after a local storage or watcher error")
                finally:
                    observer.stop()
                    if observer.ident is not None:
                        observer.join()
                stop.wait(0.5)
