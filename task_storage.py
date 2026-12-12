"""Local task file publication. No Flask or account configuration dependencies."""
import json
import os
import re
import stat
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path


# The console runs in one process with multiple request threads. CLI history
# writers do not share this lock; exclusive publication below handles them.
TASK_LOCK = threading.RLock()


@contextmanager
def staged_file(directory, payload: bytes):
    """Finish all potentially large writes before changing a task or its group."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=directory, suffix=".tmp")
    staging = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        yield staging
    finally:
        staging.unlink(missing_ok=True)


def move_exclusive(src, dst):
    """Move within a directory without replacing a concurrently created file."""
    if os.name == "nt":
        os.rename(src, dst)  # Windows rename never replaces a file.
        return
    # POSIX rename would overwrite dst. Publish the existing inode exclusively.
    os.link(src, dst)
    try:
        os.unlink(src)
    except OSError:
        os.unlink(dst)
        raise


def publish(staging, path, *, overwrite: bool):
    if not overwrite:
        move_exclusive(staging, path)
        return
    path = Path(path)
    if os.name != "nt" and path.exists():
        staging.chmod(stat.S_IMODE(path.stat().st_mode))
    os.replace(staging, path)


def atomic_write(path, payload: bytes) -> None:
    with staged_file(Path(path).parent, payload) as staging:
        publish(staging, path, overwrite=True)


def atomic_json(path, record):
    data = json.dumps(record, ensure_ascii=False, indent=2, allow_nan=False)
    atomic_write(path, data.encode("utf-8"))


def next_history_filename(root: str) -> str:
    highest = -1
    if os.path.isdir(root):
        for name in os.listdir(root):
            match = re.fullmatch(r"tasklist_(\d+)\.json", name, re.IGNORECASE)
            if match:
                highest = max(highest, int(match.group(1)))
    return f"tasklist_{highest + 1}.json"


def append_history(root: str, payload: bytes) -> Path:
    root = Path(root).absolute()
    with staged_file(root, payload) as staging:
        while True:
            path = root / next_history_filename(root)
            try:
                move_exclusive(staging, path)
            except FileExistsError:
                continue
            return path
