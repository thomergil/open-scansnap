"""Write the copyright and license notices in the source of the app's packages
with native code, one file for each package and version, to
packaging/macos/licenses/native/, whose old files it replaces. Run it when
conda_licenses.py reports a missing version. It downloads about 500 MB: the
sources that the Conda recipes and PyPI name.

    PREFIX/bin/python native_notices.py PREFIX APP
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from collections.abc import Iterator
from concurrent.futures import ProcessPoolExecutor
from importlib.metadata import version
from pathlib import Path, PurePosixPath

import conda_licenses
from conda_licenses import NATIVE, native_file, recipe
from licenses import MissingLicense, is_license, lxml_sources
from source_notices import NOTICE, RULE

ARCHIVE = re.compile(r"https?://\S+?(?:\.tar\.\w+|\.tgz|(?<=/)llvmorg-[\d.]+\.zip)\b")
# nanobind has robin-map as a submodule, which its own archive leaves out
NANOBIND = re.compile(r"/nanobind/archive/(.+)\.tar\.gz$")
SUBMODULE = "https://api.github.com/repos/wjakob/nanobind/contents/ext/robin_map?ref={}"
ROBIN_MAP = "https://github.com/Tessil/robin-map/archive/{}.tar.gz"
SPARKLE = "https://github.com/sparkle-project/Sparkle/archive/refs/tags/{}.tar.gz"
# The parts of the sources of whole compilers that are in the app
FOLDERS = {
    "libcxx": ("libcxx/include", "libcxx/src"),
    "libgcc": ("libgcc",),
    "libgfortran5": ("libbacktrace", "libgfortran", "libquadmath"),
    "llvm-openmp": ("openmp/runtime/src",),
}
NOT_BUILT = re.compile(
    r"/(tests?|testing|unittests?|testsuite|utest|ctest|docs?|examples?|samples?"
    r"|fuzz\w*|tools?|contrib|benchmarks?|apps?|programs|cmake|m4|man|demos?|java"
    r"|nsis|perl|scripts?|completions)/",
    re.IGNORECASE,
)
# Each of its 2500 files repeats the text of its LICENSE, with another title
REPEATED = "lapack-netlib/LAPACKE/"
C_CODE = {".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".hxx", ".inc", ".ipp"}
C_CODE |= {".m", ".mm", ".s", ".src"}
C_COMMENT = re.compile(
    r"""(/\*.*?\*/|//[^\n]*(?:\n[ \t]*//[^\n]*)*)|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'""",
    re.DOTALL,
)
# What starts a comment in the languages whose comments all end with the line;
# the Perl files write assembler code, with its comments
LINES = {".f": r"[!*cC]", ".f90": r"[ \t]*!", ".pl": r"[ \t]*(?:#|//)"}
CYTHON = {".pxd", ".pxi", ".pyx"}
LINES |= dict.fromkeys(CYTHON, r"[ \t]*#")
DOCSTRING = re.compile(r'''""".*?"""|\'\'\'.*?\'\'\'''', re.DOTALL)
CODE = C_CODE | set(LINES)


def comments(text: str, suffix: str) -> Iterator[str]:
    if suffix in LINES:
        yield from re.findall(rf"^(?:{LINES[suffix]}.*\n?)+", text, re.MULTILINE)
    else:
        yield from filter(None, C_COMMENT.findall(text))
    if suffix in CYTHON:
        yield from DOCSTRING.findall(text)


def language(path: PurePosixPath) -> str:
    """The suffix of the code: .c for a.C and for the template a.c.in."""
    suffix = path.suffix.lower()
    return PurePosixPath(path.stem).suffix.lower() if suffix == ".in" else suffix


def decoded(data: bytes) -> str:
    try:
        text = data.decode()
    except UnicodeDecodeError:
        text = data.decode("latin-1")
    return text.replace("\r\n", "\n").replace("\0", "")


def files(archive: Path) -> Iterator[tuple[PurePosixPath, bytes]]:
    """The code and license files of a source archive, without its top folder."""
    with tarfile.open(archive, "r|*") as members:
        for member in members:
            path = PurePosixPath(*PurePosixPath(member.name).parts[1:])
            wanted = language(path) in CODE or is_license(path)
            if member.isfile() and wanted:
                yield path, members.extractfile(member).read()


def notices(archive: Path, folders: tuple[str, ...] = ()) -> set[str]:
    found = set()
    for path, data in files(archive):
        if NOT_BUILT.search(f"/{path}") or not str(path).startswith(folders or ""):
            continue
        if str(path).startswith(REPEATED) and not is_license(path):
            continue
        text, suffix = decoded(data), language(path)
        parts = comments(text, suffix) if suffix in CODE else [text]
        found |= {
            "\n".join(line.rstrip() for line in part.strip().splitlines())
            for part in parts
            if NOTICE.search(part)
        }
    return found


def download(urls: list[str], folder: Path) -> dict[str, Path]:
    archives = {url: folder / str(i) for i, url in enumerate(dict.fromkeys(urls))}
    files = [word for url, to in archives.items() for word in (url, "-o", str(to))]
    curl = ["curl", "-fsSL", "--parallel", "--retry", "5", "--connect-timeout", "10"]
    subprocess.run([*curl, *files], check=True)
    return archives


def read_json(url: str):
    with urllib.request.urlopen(url) as page:
        return json.load(page)


def with_submodule(url: str) -> list[str]:
    nanobind = NANOBIND.search(url)
    if not nanobind:
        return [url]
    return [url, ROBIN_MAP.format(read_json(SUBMODULE.format(nanobind[1]))["sha"])]


def sdist(name: str, number: str) -> str:
    urls = read_json(f"https://pypi.org/pypi/{name}/{number}/json")["urls"]
    return next(file["url"] for file in urls if file["packagetype"] == "sdist")


def sources(prefix: Path, app: Path) -> Iterator[tuple[str, str, list[str]]]:
    """Each package with native code in the app: name, version and archives."""
    records = conda_licenses.native_only(conda_licenses.carried(prefix, app), app)
    headers = conda_licenses.header_sources(records)
    parts = {name: with_submodule(url) for name, url in headers.items()}
    parts["lxml"] = [url for url in lxml_sources() if ARCHIVE.match(url)]
    for record in records:
        name = record["name"]
        found = ARCHIVE.findall(recipe(record))
        if not found:
            raise MissingLicense(f"no source archive in the recipe of {name}")
        # zlib.net, which a recipe names with http, removes old versions
        url = next((url for url in found if url.startswith("https")), found[0])
        # GitHub has a .tar.gz of each .zip, and zlib.net has https too
        url = url.replace(".zip", ".tar.gz").replace("http://", "https://")
        yield name, record["version"], [url, *parts.get(name, ())]
    for name in conda_licenses.wheels(prefix, app):
        number = version(name)
        yield name, number, [sdist(name, number), *parts.get(name, ())]
    number = conda_licenses.sparkle_version(app)
    yield "sparkle", number, [SPARKLE.format(number)]


def write(out: Path, name: str, number: str, archives: dict[str, Path]) -> str:
    folders = FOLDERS.get(name, ())
    texts = set().union(*(notices(file, folders) for file in archives.values()))
    if not texts:
        raise MissingLicense(f"no notices in the source of {name} {number}")
    file = out / native_file(name, number).name
    parts = [f"Notices in the source of {name} {number}", "", *archives]
    parts += [part for text in sorted(texts) for part in ("", RULE, "", text)]
    file.write_text("\n".join(parts) + "\n")
    return f"{file.name}: {len(texts)} notices, {file.stat().st_size / 1000:.0f} KB"


def main(prefix: Path, app: Path) -> None:
    listed = list(sources(prefix, app))
    with (
        tempfile.TemporaryDirectory() as folder,
        ProcessPoolExecutor(os.cpu_count() // 2) as pool,
    ):
        archives = download([url for *_, urls in listed for url in urls], Path(folder))
        out = Path(folder) / "native"
        out.mkdir()
        jobs = [
            pool.submit(write, out, name, number, {url: archives[url] for url in urls})
            for name, number, urls in listed
        ]
        for job in jobs:
            print(job.result(), flush=True)
        shutil.rmtree(NATIVE, ignore_errors=True)
        shutil.copytree(out, NATIVE)


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
