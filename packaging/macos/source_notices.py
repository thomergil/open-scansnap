"""Copy the copyright and license notices in the source of the app's Python
modules into a text file in the app. Compiled code has no comments, and a
package's own license can leave out other people's code in the package.

Run it after slim_app.py, which sets the permissions of the app's files, with
the Python that built the app; check_app.py stops the build if a notice is
missing. The notices of native code come from native_notices.py.

    python source_notices.py APP
"""

import ast
import io
import re
import sys
import sysconfig
import tokenize
import zipfile
from collections import defaultdict
from collections.abc import Iterator
from pathlib import Path

from licenses import LICENSES, SOURCE_NOTICES, MissingLicense

NOTICE = re.compile(
    r"\bcopyright(ed|s)?\b|© *\w|\(c\) *\d|(?-i:\([cC]\) +(by\b|[A-Z]))"
    r"|\brights reserved|SPDX-FileCopyrightText|\blicen[cs](ed?|es|ing)\b"
    r"|\b[23]-clause\b|permission is hereby|redistribution and use",
    re.IGNORECASE,
)
RULE = "=" * 72
OURS = {"entry", "openscansnap"}
# Where the modules are that PyInstaller starts the app with
STARTERS = (
    "PyInstaller/loader",
    "PyInstaller/hooks/rthooks",
    "_pyinstaller_hooks_contrib/rthooks",
)


def program(app: Path):
    # imported here because the tests of the other functions run without it
    from PyInstaller.archive.readers import CArchiveReader

    return CArchiveReader(str(next((app / "Contents/MacOS").iterdir())))


def modules(app: Path) -> set[str]:
    """The Python modules compiled into the app, except namespace packages
    (folders without __init__.py) and those that start it."""
    from PyInstaller.loader.pyimod01_archive import PYZ_ITEM_NSPKG

    reader = program(app)
    names = {
        name
        for archive in reader.toc
        if archive.endswith(".pyz")
        for name, (kind, *_) in reader.open_embedded_archive(archive).toc.items()
        if kind != PYZ_ITEM_NSPKG
    }
    # what Python needs to start is in a file of its own
    with zipfile.ZipFile(app / "Contents/Resources/base_library.zip") as library:
        return names | {
            name.removesuffix(".pyc").removesuffix("/__init__").replace("/", ".")
            for name in library.namelist()
            if name.endswith(".pyc")
        }


def starters(app: Path) -> set[str]:
    """The Python modules and scripts that PyInstaller starts the app with."""
    return {name for name, (*_, kind) in program(app).toc.items() if kind in "ms"}


def source(module: str, folders: list[Path]) -> Path:
    path = Path(*module.split("."))
    for folder in folders:
        for file in (folder / path / "__init__.py", folder / f"{path}.py"):
            if file.is_file():
                return file
    raise MissingLicense(f"no source of {module}, to look for its license")


def comments(code: str) -> Iterator[str]:
    """Comments with only empty lines between them are one."""
    lines = []
    for token in tokenize.generate_tokens(io.StringIO(code).readline):
        if token.type == tokenize.COMMENT:
            lines.append(token.string)
        elif token.type != tokenize.NL and lines:
            yield "\n".join(lines)
            lines = []


def literals(tree: ast.AST) -> Iterator[tuple[ast.expr, str]]:
    """The string literals and their texts, adjacent ones and f-strings whole."""
    parts = set()
    for node in ast.walk(tree):  # an f-string before its parts
        if isinstance(node, ast.JoinedStr):
            texts = [part for part in node.values if isinstance(part, ast.Constant)]
            parts.update(map(id, texts))
            yield node, "".join(part.value for part in texts)
        elif isinstance(getattr(node, "value", None), str) and id(node) not in parts:
            yield node, node.value


def notices(file: Path) -> list[str]:
    """The comments and string literals of a Python file that match NOTICE."""
    with tokenize.open(file) as opened:
        code = opened.read()
    if not NOTICE.search(code):
        return []
    return [text for text in comments(code) if NOTICE.search(text)] + [
        ast.get_source_segment(code, node)
        for node, text in literals(ast.parse(code))
        if NOTICE.search(text)
    ]


def collect(names: set[str], folders: list[Path]) -> dict[str, list[str]]:
    """Each notice, with the modules that have it."""
    found = defaultdict(list)
    for name in sorted(names):
        if name.split(".")[0] not in OURS:
            for text in dict.fromkeys(notices(source(name, folders))):
                found[text].append(name)
    return found


def in_app(app: Path) -> dict[str, list[str]]:
    paths = sysconfig.get_paths()
    packages = Path(paths["purelib"])
    folders = [Path(paths["stdlib"]), packages, *(packages / s for s in STARTERS)]
    return collect(modules(app) | starters(app), folders)


def missing(app: Path, found: dict[str, list[str]]) -> list[str]:
    file = app / LICENSES / SOURCE_NOTICES
    have = file.read_text() if file.exists() else ""
    return [
        f"no license notice of {', '.join(names)}"
        for text, names in found.items()
        if text not in have
    ]


def write(app: Path, found: dict[str, list[str]]) -> None:
    parts = ["Copyright and license notices in the source of the app's Python modules"]
    for text, names in found.items():
        parts += ["", RULE, ", ".join(names), RULE, "", text]
    (app / LICENSES / SOURCE_NOTICES).write_text("\n".join(parts) + "\n")


def main(app: Path) -> None:
    write(app, in_app(app))


if __name__ == "__main__":
    main(Path(sys.argv[1]))
