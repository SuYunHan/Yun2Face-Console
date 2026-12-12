"""Read-modify-write INI transactions shared by the console and CLI."""
import configparser
import io
import os
import threading
from contextlib import contextmanager
from pathlib import Path

from task_storage import atomic_write


_LOCAL_LOCKS = [threading.Lock() for _ in range(32)]


@contextmanager
def file_lock(path):
    # Lock a stable sibling: the destination inode changes on replacement.
    lock_path = os.path.normcase(os.path.abspath(path)) + ".lock"
    local = _LOCAL_LOCKS[hash(lock_path) % len(_LOCAL_LOCKS)]
    with local, open(lock_path, "a+b") as lock:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            if os.name == "nt":
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lock, fcntl.LOCK_UN)


@contextmanager
def edit_config(path):
    path = Path(path).resolve(strict=True)
    with file_lock(path):
        original = path.read_bytes()
        cp = configparser.ConfigParser()
        cp.optionxform = str
        try:
            cp.read_string(original.decode("utf-8-sig"))
            if not cp.sections():
                raise ValueError("配置文件为空，未覆盖")
            before = {s: dict(cp.items(s, raw=True)) for s in cp.sections()}
            yield cp
            if before == {s: dict(cp.items(s, raw=True)) for s in cp.sections()}:
                return
            buf = io.StringIO()
            cp.write(buf)
            # Readers use case-insensitive keys; reject ambiguous duplicates.
            configparser.ConfigParser().read_string(buf.getvalue())
        except configparser.Error as exc:
            raise ValueError("配置格式无效，未覆盖原文件") from exc
        atomic_write(str(path) + ".bak", original)
        atomic_write(path, buf.getvalue().encode("utf-8"))


def existing_key(cp, section, name):
    return next((k for k in cp[section] if k.lower() == name.lower()), name)


def update_section(path, section, values):
    with edit_config(path) as cp:
        if not cp.has_section(section):
            cp.add_section(section)
        for key, value in values.items():
            cp.set(section, existing_key(cp, section, key), str(value))


def save_identity(path, result):
    keys = ("token", "device_id", "device_name", "uuid", "sys_edition")
    update_section(path, "User", {k: v or "" for k, v in zip(keys, result)})
