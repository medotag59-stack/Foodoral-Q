import fcntl
import hashlib
import json
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path


PROJECT_DIR = Path(__file__).resolve().parent
CATALOG_LOCK_PATH = Path("/tmp") / (
    "foodoralq-catalog-"
    + hashlib.sha256(str(PROJECT_DIR).encode("utf-8")).hexdigest()[:20]
)


@contextmanager
def catalog_write_lock():
    descriptor = os.open(CATALOG_LOCK_PATH, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        with os.fdopen(descriptor, "r+") as lock_file:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
    except Exception:
        try:
            os.close(descriptor)
        except OSError:
            pass
        raise


def _write_json_unlocked(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_path = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            os.fchmod(output.fileno(), 0o600)
            json.dump(data, output, ensure_ascii=False, indent=2)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary_path, path)
    except Exception:
        try:
            os.unlink(temporary_path)
        except OSError:
            pass
        raise


def save_json_atomic(path, data):
    with catalog_write_lock():
        _write_json_unlocked(path, data)


def update_json_file(path, updater):
    path = Path(path)
    with catalog_write_lock():
        with path.open("r", encoding="utf-8") as source:
            data = json.load(source)
        result = updater(data)
        _write_json_unlocked(path, data)
        return result
