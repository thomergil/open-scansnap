"""Remove what the app does not need. Run after PyInstaller and before
signing, once every native file is in place.

    python slim_app.py APP [--private-path PATH]...

- One copy of each library. PyInstaller collects a library once and links its
  other names to it. Under the hardened runtime, dyld refuses a library whose
  install name does not end in the name it was asked for, so everything that
  loads it asks for the one real name instead, and the links go.
- No library that nothing loads. PyInstaller's hook for a Conda NumPy collects
  all that NumPy's packages depend on, down to Tcl/Tk.
- Only this Mac's architecture, and no symbols that only a debugger reads.
- No build folder in native files. Libraries keep the path they were built for
  and look for settings there; a path anyone can create (under /private/tmp)
  would let another user of the Mac supply them. Each --private-path becomes a path
  under /var/empty, which only root can write.
- Files every user of the Mac can read, and only the owner can change.
"""

import argparse
import os
import platform
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import nativefiles

from openscansnap import bundle

NOWHERE = b"/var/empty/"
LIBRARY_SUFFIXES = {".dylib", ".so"}
# opened by the app's own code, by pypdfium2 and by PyInstaller's launcher
OPENED = {
    bundle.LEPTONICA_IN_APP.name,
    "libpdfium.dylib",
    f"libpython{sys.version_info.major}.{sys.version_info.minor}.dylib",
}


def run(*command: str | Path) -> None:
    subprocess.run([str(part) for part in command], check=True, capture_output=True)


def keep_one_architecture(app: Path) -> None:
    architecture = platform.machine()
    for native in nativefiles.find(app):
        if len(native.architectures) > 1:
            run(
                *("lipo", native.path, "-thin", architecture),
                *("-output", native.path),
            )


def load_real_names(app: Path) -> None:
    """Make every file ask for a library by its real file name, then remove
    the links that gave it other names."""
    renamed = set()
    for native in nativefiles.find(app):
        changes = []
        for name in native.loads:
            if name.startswith(nativefiles.MACOS):
                continue
            target = nativefiles.loaded_file(app, native, name)
            if target and target.name != Path(name).name:
                changes += ["-change", name, f"{name.rpartition('/')[0]}/{target.name}"]
                renamed.add(target)
        if changes:
            run("install_name_tool", *changes, native.path)
    for library in renamed:
        run("install_name_tool", "-id", f"@rpath/{library.name}", library)
    for link in nativefiles.frameworks(app).rglob("*"):
        if (
            link.is_symlink()
            and link.suffix in LIBRARY_SUFFIXES
            and link.resolve().name != link.name
        ):
            link.unlink()


def link_second_copies(app: Path) -> None:
    """A library collected into two folders under one name (libsane, for
    scanimage and for the app) stays in Frameworks; the other is a link."""
    top = nativefiles.frameworks(app)
    kept = {n.uuid: n.path for n in nativefiles.find(app) if n.path.parent == top}
    for native in nativefiles.find(app):
        first = kept.get(native.uuid)
        if first and native.path != first and native.path.name == first.name:
            native.path.unlink()
            native.path.symlink_to(os.path.relpath(first, native.path.parent))


def remove_unused(app: Path) -> None:
    for native in nativefiles.unused(app, nativefiles.find(app), OPENED):
        native.path.unlink()
    # Resources links to the libraries of Frameworks
    for link in app.rglob("*"):
        if link.is_symlink() and not link.exists():
            link.unlink()


def strip_symbols(app: Path) -> None:
    # not the app's program: PyInstaller appends the Python code to it
    for native in nativefiles.find(app):
        if native.path.parent != app / "Contents" / "MacOS":
            run("strip", "-x", native.path)


def hide(app: Path, private: str) -> None:
    """Replace a build path in every native file. The new one is as long,
    because a native file finds its contents by offset."""
    old = private.encode()
    if len(old) <= len(NOWHERE):
        raise SystemExit(f"{private} is too short to replace; build in a longer path")
    new = NOWHERE + b"x" * (len(old) - len(NOWHERE))
    for native in nativefiles.find(app):
        content = native.path.read_bytes()
        if old in content:
            native.path.write_bytes(content.replace(old, new))


def set_permissions(app: Path) -> None:
    for path in [app, *app.rglob("*")]:
        if not path.is_symlink():
            program = path.is_dir() or path.stat().st_mode & 0o100
            path.chmod(0o755 if program else 0o644)


def main(app: Path, private_paths: list[str]) -> None:
    keep_one_architecture(app)
    load_real_names(app)
    link_second_copies(app)
    remove_unused(app)
    strip_symbols(app)
    for private in private_paths:
        hide(app, private)
    set_permissions(app)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("app", type=Path)
    parser.add_argument("--private-path", action="append", default=[])
    args = parser.parse_args()
    main(args.app.resolve(), args.private_path)
