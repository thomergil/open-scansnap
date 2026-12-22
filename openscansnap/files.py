"""Writing a file whole, so a reader sees the old file or the new one and
never part of either, even after a crash or a power loss; and private
folders, the owner's only."""

import contextlib
import fcntl
import glob
import os
import shutil
import stat
import tempfile
from collections.abc import Callable
from pathlib import Path

from Foundation import (
    NSURL,
    NSError,
    NSFileManager,
    NSItemReplacementDirectory,
    NSUserDomainMask,
)

PRIVATE_DIR, PRIVATE_FILE = 0o700, 0o600  # the owner's only


def replace_file(path: Path, data: bytes, mode: int) -> None:
    """Replace path with data, with permissions mode (also when path is a
    link: the link is replaced, not followed)."""
    temporary = _written(path, data, mode)
    try:
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    _sync_path(path.parent)


def replace_with(path: Path, write: Callable[[Path], None]) -> None:
    """Replace the file path with what write puts in the path it is given,
    keeping path's permissions, ACL, extended attributes (Finder tags,
    comments) and creation date.

    The new file is made in a temporary folder, not in path's own, which
    iCloud Drive may sync. Not with NSFileCoordinator: macOS can kill a
    process for using it (AGENTS.md)."""
    temporary_folder = _make_temporary_folder(path)
    try:
        new = temporary_folder / path.name
        write(new)
        _sync_path(new)
        _swap_in(new, path)
    finally:
        shutil.rmtree(temporary_folder, ignore_errors=True)
    with contextlib.suppress(OSError):  # replaced already; some volumes cannot sync
        _sync_path(path.parent)


def _make_temporary_folder(path: Path) -> Path:
    """Make a temporary folder outside path's folder but on its volume, so
    that a file made there can replace path in one step."""
    manager = NSFileManager.defaultManager()
    folder, error = manager.URLForDirectory_inDomain_appropriateForURL_create_error_(
        NSItemReplacementDirectory,
        NSUserDomainMask,
        NSURL.fileURLWithPath_(str(path)),
        True,
        None,
    )
    if folder is None:
        raise _os_error(error)
    return Path(folder.path())


def _swap_in(new: Path, path: Path) -> None:
    """Put new in the place of path, with path's permissions and metadata."""
    manager = NSFileManager.defaultManager()
    done, _, error = (
        manager.replaceItemAtURL_withItemAtURL_backupItemName_options_resultingItemURL_error_(
            NSURL.fileURLWithPath_(str(path)),
            NSURL.fileURLWithPath_(str(new)),
            None,
            0,
            None,
            None,
        )
    )
    if not done:
        raise _os_error(error)


def _os_error(error: NSError) -> OSError:
    # job adds its own period
    return OSError(error.localizedDescription().removesuffix("."))


def leftovers(path: Path) -> list[Path]:
    """The new files replace_with left beside path when it was interrupted."""
    pattern = f"{glob.escape(_leftover_prefix(path))}*{glob.escape(path.suffix)}"
    return [
        found
        for found in path.parent.glob(pattern)
        if found.is_file() and not found.is_symlink()
    ]


def _leftover_prefix(path: Path) -> str:
    return f".{path.stem}-"


def private_dir(path: Path) -> Path:
    """path as a folder only its owner can use: made if missing (with its
    parents), else tightened to PRIVATE_DIR. Raises PermissionError, before
    anything is made, when path or its parent is a link or another user's:
    what this process then writes or deletes there could land elsewhere."""
    for folder in (path.parent, path):
        _refuse_unsafe(folder)
    path.mkdir(mode=PRIVATE_DIR, parents=True, exist_ok=True)
    for folder in (path.parent, path):
        _refuse_unsafe(folder)
    # a link put in its place since the check is changed, not followed
    os.chmod(path, PRIVATE_DIR, follow_symlinks=False)
    return path


def _refuse_unsafe(folder: Path) -> None:
    """Raise PermissionError when folder is a link or another user's; a
    folder not made yet is neither."""
    try:
        info = os.lstat(folder)
    except FileNotFoundError:
        return
    if stat.S_ISLNK(info.st_mode) or info.st_uid != os.getuid():
        raise PermissionError(f"{folder} is a link or another user's")


def _written(path: Path, data: bytes, mode: int) -> Path:
    """A new file beside path holding data, on the disk."""
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as f:
            os.fchmod(fd, mode)
            f.write(data)
            f.flush()
            _sync(fd)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return temporary


def _sync_path(path: Path) -> None:
    """Put path on the disk: a file's data, or a folder's entries (a rename,
    a new link)."""
    fd = os.open(path, os.O_RDONLY)
    try:
        _sync(fd)
    finally:
        os.close(fd)


def _sync(fd: int) -> None:
    """Put fd's data on the disk itself: on macOS fsync only hands it to the
    drive, which may hold it in its cache (fsync(2)); F_FULLFSYNC flushes
    that too. Some file systems do not support it."""
    try:
        fcntl.fcntl(fd, fcntl.F_FULLFSYNC)
    except OSError:
        os.fsync(fd)
