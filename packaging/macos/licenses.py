"""Collect the licenses of what the macOS app bundles, and SANE's source
changes, into one folder; run by scripts/build-macos.sh and RELEASE.md.

    python packaging/macos/licenses.py OUT_DIR --requirements FILE
        [--other NAME=LICENSE_FILE]... BINARY...

BINARY: the native programs and libraries the app carries; the Homebrew
libraries they load are found with otool and each one's license is copied
from its Homebrew keg (or from packaging/macos/licenses/<formula>.txt when
the keg has none, or not all). --requirements is the list of Python packages that
uv exported and the build installed; --other names any other component's license
file (CPython's, Sparkle's). The build stops if any of these has no license,
except the Python packages in NOT_IN_APP, or if a listed Python package is missing
or has another version than the list.
check_app.py also stops it if the app has a Python package whose license was not
copied.
"""

import json
import re
import shutil
import subprocess
from importlib.metadata import Distribution, PackageNotFoundError, distribution
from pathlib import Path

from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parents[2]
VENDORED = Path(__file__).with_name("licenses")
SANE = ROOT / "sane-backends"
SANE_UPSTREAM = "https://gitlab.com/sane-project/backends"
SANE_BASE = "dd28be84d55fa8551f661cbe57d11fb44e4050eb"  # the commit we changed
# In the app: this script's folder, and the file that source_notices.py adds
LICENSES = Path("Contents/Resources/Licenses")
SOURCE_NOTICES = "python-source-notices.txt"
LICENSE_FILE = re.compile(r"^(LICEN[CS]E|COPYING|COPYRIGHT|NOTICE)", re.IGNORECASE)
CODE_SUFFIXES = {".py", ".pyc", ".so", ".dylib"}  # e.g. pyobjc's copying module


# In a wheel's folder here: the licenses of the Rust crates compiled into it
CRATES = "rust-crates.txt"
# These build the app and must not be in it; PyInstaller is under the GPL, with
# an exception for only the bootloader and loader modules it puts in every app
BUILD_TOOLS = ("PyInstaller", "altgraph", "macholib", "setuptools")
# Installed for the build, but nothing of them is in the app: the build tools
# without a part in every app, and what scikit-image uses only for work the app
# never does
NOT_IN_APP = {*BUILD_TOOLS, "imageio", "networkx", "tifffile"} - {"PyInstaller"}


def is_license(path) -> bool:
    return bool(LICENSE_FILE.match(path.name)) and path.suffix not in CODE_SUFFIXES


# LGPL Python modules: the app stores them as plain .py files (not in
# PyInstaller's archive), so a user can replace them as the LGPL requires.
# fpdf is fpdf2's module; arc has code adapted from Blink
REPLACEABLE_MODULES = ("img2pdf", "fpdf", "fontTools.svgLib.path.arc")


MPL_SOURCES = {"ocrmypdf": "ocrmypdf/OCRmyPDF", "pikepdf": "pikepdf/pikepdf"}


class MissingLicense(SystemExit):
    pass


def homebrew_prefix() -> Path:
    return Path(
        subprocess.run(
            ["brew", "--prefix"], capture_output=True, text=True, check=True
        ).stdout.strip()
    )


def linked_libraries(binary: Path) -> list[Path]:
    """The libraries binary loads, as otool lists them."""
    lines = subprocess.run(
        ["otool", "-L", str(binary)], capture_output=True, text=True, check=True
    ).stdout.splitlines()
    return [Path(line.split(" (")[0].strip()) for line in lines[1:]]


def homebrew_formulae(binaries: list[Path], prefix: Path) -> set[str]:
    """The Homebrew formulae the binaries come from or load libraries from,
    directly or through each other."""
    formulae, seen, todo = set(), set(), [b.resolve() for b in binaries]
    while todo:
        binary = todo.pop()
        if binary in seen:
            continue
        seen.add(binary)
        if binary.is_relative_to(prefix / "Cellar"):
            formulae.add(binary.relative_to(prefix / "Cellar").parts[0])
        for library in linked_libraries(binary):
            real = library.resolve() if library.exists() else library
            if real.is_relative_to(prefix):
                todo.append(real)
    return formulae


def copy_formula_license(formula: str, prefix: Path, out: Path) -> None:
    keg = (prefix / "opt" / formula).resolve()
    files = [f for f in keg.iterdir() if is_license(f) and f.stat().st_size]
    vendored = VENDORED / f"{formula}.txt"
    if vendored.exists():
        files.append(vendored)
    if not files:
        raise MissingLicense(f"no license for Homebrew {formula}; add {vendored}")
    target = out / formula
    target.mkdir(parents=True, exist_ok=True)
    for f in files:
        shutil.copy(f, target / f.name)


def metadata_file(path, kind: str) -> bool:
    """Whether path is in the folder of a wheel's metadata for kind."""
    folder, *inside = path.parts
    return folder.endswith(".dist-info") and inside[0] == kind


def crates(dist: Distribution) -> list[tuple[str, str]]:
    """The Rust crates, as (name, version), that a wheel says it contains,
    but for the package's own."""
    return sorted(
        (part["name"], part["version"])
        for f in dist.files or []
        if metadata_file(f, "sboms") and f.suffix == ".json"
        for part in json.loads(f.locate().read_text()).get("components", [])
        if part.get("purl", "").startswith("pkg:cargo/")
        and not part["name"].startswith(f"{dist.name}-")
    )


def package_files(name: str, dist: Distribution) -> dict[Path, Path]:
    """Where each license text of a Python package goes, and where it is."""
    files: dict[Path, Path] = {}
    for f in dist.files or []:
        if metadata_file(f, "licenses"):
            relative = Path(*f.parts[f.parts.index("licenses") + 1 :])
        elif is_license(f) and ".dSYM/" not in str(f):  # a debugger's files
            relative = Path(*f.parts[1:]) if f.parts[1:] else Path(f)
        else:
            continue
        files[relative] = Path(f.locate())
    for f in sorted((VENDORED / "python" / name).glob("*.txt")):
        if Path(f.name) in files:
            raise MissingLicense(f"{name} has its own {f.name}; rename {f}")
        files[Path(f.name)] = f
    return {to: source for to, source in files.items() if source.stat().st_size}


def pinned(requirements: Path) -> list[Requirement]:
    """The packages in a list that uv exported, without those for other platforms."""
    listed = [
        Requirement(line.removesuffix("\\"))
        for line in requirements.read_text().splitlines()
        if line and not line.startswith(("#", " "))  # hashes are indented
    ]
    return [
        requirement
        for requirement in listed
        if not requirement.marker or requirement.marker.evaluate()
    ]


def copy_python_licenses(out: Path, requirements: Path) -> list[tuple[str, str]]:
    """Copy the license of each package in requirements except NOT_IN_APP;
    return (name, license) pairs for the notice. Stops if a package, one in
    NOT_IN_APP too, is not installed at the version listed."""
    listed = []
    for requirement in pinned(requirements):
        name = requirement.name
        try:
            dist = distribution(name)
        except PackageNotFoundError as e:
            raise MissingLicense(f"{name} is not installed") from e
        if dist.version not in requirement.specifier:
            raise SystemExit(f"{name} {dist.version} is installed, not {requirement}")
        if name in NOT_IN_APP:
            continue
        meta = dist.metadata
        kind = meta.get("License-Expression") or next(
            (
                c.split(" :: ")[-1]
                for c in meta.get_all("Classifier") or []
                if c.startswith("License ::")
            ),
            (meta.get("License") or "").splitlines()[0] if meta.get("License") else "",
        )
        files = package_files(name, dist)
        if not files:
            raise MissingLicense(
                f"no license for Python package {name}; add its text as a .txt"
                f" file in {VENDORED / 'python' / name}/"
            )
        texts = files.get(Path(CRATES))
        known = set(texts.read_text().splitlines()) if texts else set()
        for crate in map(" ".join, crates(dist)):
            if not any(line.startswith(f"{crate}: ") for line in known):
                raise MissingLicense(
                    f"no license for {crate} in {name}; run rust_licenses.py"
                )
        for relative, source in files.items():
            dest = out / name / relative
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, dest)
        listed.append((name, kind or "see files"))
    return listed


def lxml_sources() -> list[str]:
    """Where the source of lxml is, and of the libraries compiled into it."""
    from lxml import etree

    gnome = "https://download.gnome.org/sources"
    parts = {
        "libxml2": etree.LIBXML_COMPILED_VERSION,
        "libxslt": etree.LIBXSLT_COMPILED_VERSION,
    }
    return [
        f"https://github.com/lxml/lxml/tree/lxml-{distribution('lxml').version}",
        "https://ftp.gnu.org/gnu/libiconv/libiconv-1.18.tar.gz",  # no version in lxml
        *(
            f"{gnome}/{name}/{major}.{minor}/{name}-{major}.{minor}.{patch}.tar.xz"
            for name, (major, minor, patch) in parts.items()
        ),
    ]


def sane_source(out: Path) -> str:
    """SANE's changes as a patch against the upstream commit they are based
    on; return that commit."""
    tracked = subprocess.run(
        ["git", "-C", str(SANE), "diff", SANE_BASE],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    added = subprocess.run(
        ["git", "-C", str(SANE), "ls-files", "-z", "--others", "--exclude-standard"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split("\0")[:-1]
    new = "".join(
        # exits 1 because the files differ, as they always do here
        subprocess.run(
            ["git", "-C", str(SANE), "diff", "--no-index", "/dev/null", name],
            check=False,
            capture_output=True,
            text=True,
        ).stdout
        for name in added
    )
    (out / "sane-backends-wifi.patch").write_text(tracked + new)
    shutil.copy(SANE / "LICENSE", out / "LICENSE")
    shutil.copy(SANE / "COPYING", out / "COPYING")
    return SANE_BASE


def main(
    out: Path,
    binaries: list[Path],
    others: dict[str, Path],
    requirements: Path,
) -> None:
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    shutil.copy(ROOT / "LICENSE", out / "open-scansnap-LICENSE.txt")
    prefix = homebrew_prefix()
    formulae = sorted(homebrew_formulae(binaries, prefix))
    for formula in formulae:
        copy_formula_license(formula, prefix, out / "homebrew")
    python = copy_python_licenses(out / "python", requirements)
    for name, license_file in others.items():
        (out / name).mkdir(exist_ok=True)
        shutil.copy(license_file, out / name / license_file.name)
    sane = out / "sane-backends"
    sane.mkdir()
    base = sane_source(sane)
    # CPython's own license leaves out the code of others in it
    shutil.copytree(VENDORED / "CPython", out / "CPython", dirs_exist_ok=True)
    notice = [
        "# Open ScanSnap: licenses",
        "",
        "Open ScanSnap's own code is under the MIT License (open-scansnap-LICENSE.txt).",
        "The app also carries these programs and libraries, each under its own license;",
        "the license texts are in the folders named below.",
        "",
        "## SANE (sane-backends/)",
        "",
        "libsane and the fujitsu backend: GNU GPL version 2 or later, with the SANE",
        "exception for programs that use the SANE libraries (sane-backends/LICENSE).",
        "scanimage, a separate program that the app starts: GNU GPL version 2 or later.",
        f"Built from {SANE_UPSTREAM} at commit {base}, which Open ScanSnap",
        "changed in November and December 2026 to support ScanSnap over Wi-Fi; the changes",
        "are in sane-backends/sane-backends-wifi.patch. Each release at",
        "https://github.com/thomergil/open-scansnap/releases has the complete source.",
        "",
        *(
            (
                "## Homebrew packages (homebrew/)",
                "",
                *(f"- {formula}" for formula in formulae),
                "",
            )
            if formulae
            else ()
        ),
        *(
            line
            for name in others
            for line in (
                f"## {name} ({name}/)",
                "",
                f"The license of {name} is in {name}/.",
                "",
            )
        ),
        "## Python (CPython/)",
        "",
        "The licenses of the code of others in Python are in CPython/.",
        "",
        "## Python packages (python/)",
        "",
        *[f"- {name}: {kind}" for name, kind in python],
        "",
        "The copyright and license notices in the Python source of these packages and of",
        f"Python itself are in {SOURCE_NOTICES}.",
        "",
        "Of pyinstaller, the app has the bootloader and loader modules, which its license",
        "lets every app carry, and run-time hooks under the Apache License 2.0.",
        "",
        f"The LGPL modules {', '.join(REPLACEABLE_MODULES)} are plain Python files in the",
        "app's Contents/Resources folder, so you can replace them.",
        "",
        "ocrmypdf and pikepdf are under the Mozilla Public License 2.0. Their source:",
        *(
            f"https://github.com/{project}/tree/v{distribution(name).version}"
            for name, project in MPL_SOURCES.items()
        ),
        "",
        "Compiled into these packages, with their licenses in the same folders: GNU",
        "libiconv (LGPL-2.1-or-later), libxml2 and libxslt in lxml, HarfBuzz in uharfbuzz,",
        "PDFium in pypdfium2, OpenSSL (Apache-2.0) in cryptography, and Rust crates in",
        f"cryptography, pydantic-core and rpds-py ({CRATES}). ocrmypdf carries the font",
        "Noto Sans under the SIL Open Font License and the font Occulta under the Apache",
        "License 2.0. Source of the parts of lxml:",
        *lxml_sources(),
        "",
        "This software is based in part on the work of the Independent JPEG Group.",
        "",
    ]
    (out / "NOTICE.md").write_text("\n".join(notice))


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    parser.add_argument("binaries", type=Path, nargs="+")
    parser.add_argument(
        "--other", action="append", default=[], help="NAME=LICENSE_FILE"
    )
    parser.add_argument(
        "--requirements",
        type=Path,
        required=True,
        help="the list of Python packages that uv exported for the build",
    )
    args = parser.parse_args()
    main(
        args.out,
        args.binaries,
        {k: Path(v) for k, v in (o.split("=", 1) for o in args.other)},
        args.requirements,
    )
