"""Application logging.

Each line carries its local time (ISO 8601 with milliseconds and UTC
offset), its thread, and the scan and side it belongs to, so lines from
concurrent scans can be told apart. timed() logs when a step starts and how
long it took.

Lines logged within for_scan() carry the scan's PDF name; within
for_side() they also carry the side number, e.g. scan_<date>_<time>#2.
Lines logged outside a scan, or on threads started by libraries such as
OCRmyPDF, carry NO_SCAN.
"""

import contextlib
import logging
import os
import time
from collections.abc import Iterator
from contextvars import ContextVar
from datetime import datetime
from pathlib import Path
from typing import TextIO

from .files import PRIVATE_FILE

FORMAT = "%(asctime)s %(threadName)s %(scan)s %(name)s %(levelname)s %(message)s"
NO_SCAN = "-"
# The log is rotated only at startup, never while the app runs: the process's
# stderr is the log file (menubar.main), so a renamed file would keep
# receiving output. KEPT older logs are kept beside it; .1 is the newest.
MAX_BYTES = 5 * 1024 * 1024
KEPT = 3

_scan: ContextVar[str] = ContextVar("scan", default=NO_SCAN)

log = logging.getLogger(__name__)
# User actions: the app's controls (activity.py) and the scanner's button.
USER = logging.getLogger("openscansnap.user")


class Formatter(logging.Formatter):
    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None) -> str:
        return (
            datetime.fromtimestamp(record.created)
            .astimezone()
            .isoformat(timespec="milliseconds")
        )


class ScanFilter(logging.Filter):
    """Set record.scan to the current scan and side."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.scan = _scan.get()
        return True


@contextlib.contextmanager
def for_scan(name: str) -> Iterator[None]:
    """Tag this thread's log lines in the block with the scan's PDF name."""
    token = _scan.set(name)
    try:
        yield
    finally:
        _scan.reset(token)


@contextlib.contextmanager
def for_side(number: int) -> Iterator[None]:
    """Tag this thread's log lines in the block with the 1-based side
    number, within the current for_scan() block."""
    token = _scan.set(f"{_scan.get()}#{number}")
    try:
        yield
    finally:
        _scan.reset(token)


@contextlib.contextmanager
def timed(logger: logging.Logger, what: str) -> Iterator[None]:
    """Log the start of a step and how long it took.

    If the block raises, log the elapsed time and exception type and
    re-raise; the caller reports the failure.
    """
    logger.info("%s: started", what)
    start = time.monotonic()
    try:
        yield
    except BaseException as e:
        logger.info(
            "%s: stopped after %.1f s (%s)",
            what,
            time.monotonic() - start,
            type(e).__name__,
        )
        raise
    logger.info("%s: done in %.1f s", what, time.monotonic() - start)


def to_file(path: Path) -> TextIO:
    """Log INFO and above to path, rotating it first if it exceeds MAX_BYTES.
    A new log is the owner's only (it names the PDFs and what the user
    chose); rotation renames it, so older logs stay so.

    Return the open stream, to be used as the process's stderr.
    """
    try:
        rotate(path)
        moved = None
    except OSError as e:  # start anyway and append to the existing log
        moved = e
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, PRIVATE_FILE)
    stream = open(fd, "a", buffering=1)  # noqa: SIM115 - the app's life
    handler = logging.StreamHandler(stream)
    handler.setFormatter(Formatter(FORMAT))
    handler.addFilter(ScanFilter())
    root = logging.getLogger()
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    if moved is not None:
        log.warning("cannot move the old log aside: %s", moved)
    return stream


def rotate(path: Path) -> None:
    """If path is at least MAX_BYTES, shift path to path.1, path.1 to
    path.2, and so on, dropping logs beyond KEPT."""
    try:
        if path.stat().st_size < MAX_BYTES:
            return
    except FileNotFoundError:
        return
    for number in range(KEPT - 1, 0, -1):
        with contextlib.suppress(FileNotFoundError):
            older(path, number).replace(older(path, number + 1))
    path.replace(older(path, 1))


def older(path: Path, number: int) -> Path:
    return path.with_name(f"{path.name}.{number}")
