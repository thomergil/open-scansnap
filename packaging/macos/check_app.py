"""Fail if the app has something it should not (a library twice, one that
nothing loads, the name of a folder of the build Mac, a Python package that only
builds the app, readline, more megabytes than expected), if a native file needs
a newer macOS than the app says, if SANE's backend lacks a library that finds
scanners, if a user cannot replace an LGPL module, or if a license is missing:
that of a Python package, or a notice in the source of its Python code. Run it
with the Python that built the app: the source is read from that Python's
folders. Python code is compressed in the app's program and not searched for
folders.

    python check_app.py APP [--image DMG]

--image: the disk image of the app, whose size is checked too.
"""

import argparse
import hashlib
import platform
import plistlib
import re
import sys
from collections import defaultdict
from importlib.metadata import packages_distributions
from pathlib import Path

import nativefiles
import source_notices
from licenses import BUILD_TOOLS, LICENSES, REPLACEABLE_MODULES
from packaging.utils import canonicalize_name
from slim_app import OPENED

ROOT = Path(__file__).resolve().parents[2]
# Raise them only for something the app needs, and say in AGENTS.md what
LARGEST_APP_MB = 292
LARGEST_IMAGE_MB = 112
LARGEST_COPY = 100_000  # bytes; smaller files may repeat
# Folders of the Mac that built the app
PRIVATE_PATHS = (b"/private/tmp/", b"/Volumes/", bytes(ROOT), bytes(Path.home()))
LEFTOVERS = re.compile(
    r"^(\.DS_Store|\.git|__pycache__|samples|tests|.*\.(log|orig|p8|p12|dSYM))$"
)


# GPL-3.0, for a prompt that the app does not have
READLINE = re.compile(r"^(lib)?readline\b")
# SANE's backend, and what it finds scanners with: on Wi-Fi and on USB
BACKEND = "libsane-fujitsu.1.so"
BACKEND_LOADS = ("libjpeg", "libusb")


def problems(app: Path) -> list[str]:
    found = []
    natives = nativefiles.find(app)
    if not natives:
        return ["no native files: is this the app?"]
    names = {native.path: str(native.path.relative_to(app)) for native in natives}
    by_path = {native.path: native for native in natives}

    builds = defaultdict(list)
    for native in natives:
        builds[native.uuid].append(names[native.path])
    found += [f"the same library {len(v)} times: {v}" for v in builds.values() if v[1:]]
    found += [
        f"nothing loads {names[native.path]}"
        for native in nativefiles.unused(app, natives, OPENED)
    ]
    runs_on = oldest_macos(app)
    for native in natives:
        name = names[native.path]
        if READLINE.match(native.path.name):
            found.append(f"{name} is under the GPL")
        if native.architectures != (platform.machine(),):
            found.append(f"{name} is for {', '.join(native.architectures)}")
        if native.macos == (0, 0):
            found.append(f"{name} does not say which macOS it needs")
        elif native.macos > runs_on:
            found.append(f"{name} needs macOS {'.'.join(map(str, native.macos))}")
        for load in native.loads:
            if not load.startswith(nativefiles.MACOS):
                target = nativefiles.loaded_file(app, native, load)
                if not target or not target.is_relative_to(app):
                    found.append(f"{name} loads {load}, which the app does not have")
                elif target.name != Path(load).name:
                    found.append(f"{name} loads {target.name} by another name, {load}")
                elif target in by_path:
                    own = by_path[target].install_name
                    if own and Path(own).name != target.name:
                        found.append(f"{names[target]} calls itself {own}")
        found += [
            f"{name} looks for libraries in {rpath}"
            for rpath in native.rpaths
            if not rpath.startswith("@")
        ]

    contents = defaultdict(list)
    for path in sorted([app, *app.rglob("*")]):
        name = str(path.relative_to(app))
        # others' texts and build recipes can have such names, and repeat
        ours = LICENSES not in Path(name).parents
        if ours and LEFTOVERS.match(path.name):
            found.append(f"left over from the build: {name}")
        if path.is_symlink():
            if not path.exists() or not path.resolve().is_relative_to(app):
                found.append(f"{name} links to nothing in the app")
            continue
        mode = path.stat().st_mode & 0o777
        if mode not in ({0o755} if path.is_dir() else {0o755, 0o644}):
            found.append(f"{name} has permissions {mode:o}")
        if path.is_dir():
            continue
        data = path.read_bytes()
        if ours and len(data) >= LARGEST_COPY and path not in names:
            contents[hashlib.sha256(data).digest()].append(name)
        found += [
            f"{name} names a folder of this Mac, {private.decode()}"
            for private in PRIVATE_PATHS
            if private in data
        ]
    found += [f"the same file {len(v)} times: {v}" for v in contents.values() if v[1:]]
    return found


def oldest_macos(app: Path) -> tuple[int, int]:
    """The macOS that the app says it needs, such as (13, 0)."""
    info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    major, _, minor = info["LSMinimumSystemVersion"].partition(".")
    return int(major), int(minor or 0)


def missing_scanner_libraries(app: Path) -> list[str]:
    """Configured without one of these libraries, SANE builds a backend that
    works but finds no scanner on Wi-Fi or on USB."""
    backends = [n for n in nativefiles.find(app) if n.path.name == BACKEND]
    if not backends:
        return [f"no {BACKEND}"]
    names = [Path(load).name for native in backends for load in native.loads]
    return [
        f"{BACKEND} does not load {library}"
        for library in BACKEND_LOADS
        if not any(name.startswith(library) for name in names)
    ]


def not_replaceable(app: Path) -> list[str]:
    """The LGPL modules that a user cannot replace: each must be a plain file,
    and no module of it in the archive of Python code."""
    archived = source_notices.modules(app)
    found = []
    for module in REPLACEABLE_MODULES:
        path = app / "Contents/Resources" / Path(*module.split("."))
        if not (path.with_suffix(".py").is_file() or (path / "__init__.py").is_file()):
            found.append(f"{module} is not a plain file in the app")
        if any(f"{name}.".startswith(f"{module}.") for name in archived):
            found.append(f"{module} is in the archive, where no user can replace it")
    return found


def python_modules(app: Path) -> set[str]:
    """The top-level Python modules and packages in the app."""
    modules = {name.split(".")[0] for name in source_notices.modules(app)}
    files = (
        path
        for folder in ("Frameworks", "Resources")
        for path in (app / "Contents" / folder).iterdir()
    )
    return modules | {path.name.split(".")[0] for path in files} & set(
        packages_distributions()
    )


def unlicensed(app: Path, modules: set[str]) -> list[str]:
    """The modules that must not be in the app, or whose license is missing."""
    have = {path.name for path in (app / LICENSES / "python").glob("*")}
    owners = packages_distributions()
    found = [
        f"the build tool {name} is in the app"
        for name in BUILD_TOOLS
        if name in modules
    ]
    ours = {"openscansnap", *sys.stdlib_module_names, *BUILD_TOOLS}
    for module in sorted(modules - ours):
        if module.startswith("_sysconfigdata_"):  # Python's, named for the Mac
            continue
        packages = {canonicalize_name(name) for name in owners.get(module, [])}
        if not packages or not packages <= have:
            found.append(
                f"no license for {module} ({', '.join(packages) or 'unknown'})"
            )
    return found


def too_large(app: Path, image: Path | None = None) -> list[str]:
    files = (p for p in app.rglob("*") if p.is_file() and not p.is_symlink())
    sizes = [(app, sum(p.stat().st_size for p in files), LARGEST_APP_MB)]
    if image:
        sizes.append((image, image.stat().st_size, LARGEST_IMAGE_MB))
    found = []
    for path, size, largest in sizes:
        print(f"{path.name}: {size / 1e6:.0f} MB")
        if size > largest * 1e6:
            found.append(f"{path.name} is larger than {largest} MB")
    return found


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("app", type=Path)
    parser.add_argument("--image", type=Path)
    args = parser.parse_args()
    app = args.app.resolve()
    found = problems(app) + missing_scanner_libraries(app) + not_replaceable(app)
    found += unlicensed(app, python_modules(app))
    found += source_notices.missing(app, source_notices.in_app(app))
    found += too_large(app, args.image)
    if found:
        sys.exit("\n".join(found))


if __name__ == "__main__":
    main()
