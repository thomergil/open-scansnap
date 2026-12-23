"""The native programs and libraries of a macOS app, and what they load."""

from dataclasses import dataclass
from pathlib import Path

from macholib.mach_o import (
    CPU_TYPE_NAMES,
    LC_BUILD_VERSION,
    LC_ID_DYLIB,
    LC_RPATH,
    LC_UUID,
    LC_VERSION_MIN_MACOSX,
)
from macholib.MachO import MachO

MAGIC = {"cffaedfe", "cafebabe", "cafebabf"}  # 64-bit, universal, 64-bit universal
MACOS = ("/usr/lib/", "/System/")


@dataclass(frozen=True)
class Native:
    """One native file; for a universal one, all its architectures."""

    path: Path
    architectures: tuple[str, ...]
    uuid: str  # the linker's name for this build of the file
    install_name: str | None
    loads: tuple[str, ...]  # as written in the file
    rpaths: tuple[str, ...]
    macos: tuple[int, int]  # the oldest macOS it runs on; (0, 0) if not stated


def read(path: Path) -> Native:
    names, uuids, loads, rpaths, versions = [], [], [], [], [0]
    install_name = None
    for part in MachO(str(path)).headers:
        names.append(CPU_TYPE_NAMES.get(part.header.cputype, "unknown").lower())
        loads += [name for _, _, name in part.walkRelocatables()]
        for command, data, text in part.commands:
            if command.cmd == LC_UUID:
                uuids.append(data.uuid.hex())
            elif command.cmd == LC_BUILD_VERSION:
                versions.append(data.minos)
            elif command.cmd == LC_VERSION_MIN_MACOSX:
                versions.append(data.version)
            elif command.cmd == LC_ID_DYLIB:
                install_name = text.split(b"\0")[0].decode()
            elif command.cmd == LC_RPATH:
                rpaths.append(text.split(b"\0")[0].decode())
    newest = max(versions)
    return Native(
        path,
        tuple(names),
        "".join(uuids),
        install_name,
        tuple(dict.fromkeys(loads)),
        tuple(dict.fromkeys(rpaths)),
        (newest >> 16, newest >> 8 & 0xFF),
    )


def find(app: Path) -> list[Native]:
    """Every native file of the app, links left out."""
    found = []
    for path in sorted(app.rglob("*")):
        if path.is_file() and not path.is_symlink():
            with path.open("rb") as stream:
                magic = stream.read(4).hex()
            if magic in MAGIC:
                found.append(read(path))
    return found


def frameworks(app: Path) -> Path:
    return app / "Contents" / "Frameworks"


def loaded_file(app: Path, native: Native, name: str) -> Path | None:
    """The file of the app that native loads as name; None if there is none."""

    def expand(text: str) -> Path:
        return Path(
            text.replace("@loader_path", str(native.path.parent)).replace(
                "@executable_path", str(app / "Contents" / "MacOS")
            )
        )

    if name.startswith("@rpath/"):
        # a library's own folders, then those of the program that loads it,
        # which PyInstaller points at Frameworks
        folders = [*map(expand, native.rpaths), frameworks(app)]
        candidates = [folder / name.removeprefix("@rpath/") for folder in folders]
    else:
        candidates = [expand(name)]
    return next((c.resolve() for c in candidates if c.is_file()), None)


def unused(app: Path, natives: list[Native], opened: set[str]) -> list[Native]:
    """The libraries that no other used file of the app loads. opened: names
    of those the app opens itself, which no file lists."""
    by_path = {native.path.resolve(): native for native in natives}
    top = frameworks(app).resolve()
    shared = {
        path
        for path in by_path
        if path.is_relative_to(top)
        and path.suffix == ".dylib"
        and path.name not in opened
    }
    used, todo = set(), [path for path in by_path if path not in shared]
    while todo:
        path = todo.pop()
        if path in used:
            continue
        used.add(path)
        native = by_path[path]
        targets = (loaded_file(app, native, name) for name in native.loads)
        todo.extend(target for target in targets if target in by_path)
    return [by_path[path] for path in sorted(shared - used)]
