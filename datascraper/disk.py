"""Free-space reserve shared by collection and local exports."""

import errno
import shutil
import sqlite3
from pathlib import Path


class InsufficientStorage(OSError):
    pass


def require_space(root: Path, reserve: int, extra: int = 0) -> None:
    if shutil.disk_usage(root).free < reserve + extra:
        raise InsufficientStorage("Free disk space is below the configured reserve")


def disk_full(error: BaseException) -> bool:
    return (isinstance(error, InsufficientStorage)
            or getattr(error, "errno", None) == errno.ENOSPC
            or getattr(error, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL)
