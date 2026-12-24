"""Add to a finished app the licenses of the Conda-forge packages it carries
something of, and the notices in the source of its packages with native code;
run by package.sh, for Conda's Python, after slim_app.py, so that a package whose
libraries it removed is not listed. Run it with the Python of PREFIX.

    python conda_licenses.py PREFIX APP
"""

import json
import plistlib
import re
import shutil
import sys
from importlib.metadata import distributions, version
from pathlib import Path

import licenses
import nativefiles
from licenses import LICENSES, VENDORED, MissingLicense

# Python packages of the environment that the app leaves out
NOT_IN_APP = {"pip", "munkres"} | licenses.NOT_IN_APP
# GCC's, whose packages have no license text
RUNTIMES = ("libgcc", "libgfortran5")
# Written by native_notices.py
NATIVE = VENDORED / "native"
# Packages from PyPI whose native code needs no file there: the licenses of the
# Rust crates in cryptography and pydantic_core are in licenses/python/, the
# wheel of pypdfium2 has those of PDFium's parts, and the others' native code is
# all their own, under their own license
COVERED = {"charset-normalizer", "cryptography", "pydantic_core", "pypdfium2"}
COVERED |= {"pyobjc-framework-Cocoa"}

# Packages with the headers of another compiled into them, whose source does not
# have them. The wheel of scikit-image does not say which Pythran built it, so
# its notices are those of SciPy's
HEADERS = {"pikepdf": "nanobind", "scipy": "pythran", "scikit-image": "pythran"}
HEADER_SOURCES = {
    "nanobind": "https://github.com/wjakob/nanobind/archive/v{}.tar.gz",
    "pythran": "https://github.com/serge-sans-paille/pythran/archive/{}.tar.gz",
}


def installed(prefix: Path) -> list[dict]:
    """Conda's records of the packages in prefix."""
    return [
        json.loads(path.read_text())
        for path in sorted((prefix / "conda-meta").glob("*.json"))
    ]


def native_names(app: Path) -> set[str]:
    return {native.path.name for native in nativefiles.find(app)}


def native_only(records: list[dict], app: Path) -> list[dict]:
    """The records that a native file of the app comes from."""
    native = native_names(app)
    return [
        record
        for record in records
        if any(Path(name).name in native for name in record["files"])
    ]


def info(record: dict) -> Path:
    return Path(record["extracted_package_dir"]) / "info"


def recipe(record: dict) -> str:
    """How Conda-forge built a package, with the versions of what it used."""
    folder = info(record) / "recipe"
    file = next(folder.glob("meta.yaml"), folder / "rendered_recipe.yaml")
    return file.read_text()


def header_sources(records: list[dict]) -> dict[str, str]:
    """The source of the headers in each package of HEADERS, at the version that
    the recipes of the Conda packages built them with."""
    versions = {}
    for record in records:
        if tool := HEADERS.get(record["name"]):
            built_with = re.findall(
                rf"/{tool}-(\d[\w.]*)-[^/\s]*\.conda", recipe(record)
            )
            found = set(built_with)
            if len(found) != 1:
                raise MissingLicense(f"{record['name']}: {tool} {sorted(found)}")
            versions[tool] = found.pop()
    return {
        name: HEADER_SOURCES[tool].format(versions[tool])
        for name, tool in HEADERS.items()
        if tool in versions
    }


def native_file(name: str, number: str) -> Path:
    return NATIVE / f"{name}-{number}.txt"


def wheels(prefix: Path, app: Path) -> list[str]:
    """The packages from PyPI in the app with native code, except COVERED."""
    conda = {Path(name).name for r in installed(prefix) for name in r["files"]}
    native = native_names(app) - conda
    return sorted(
        package.name
        for package in distributions()
        if package.name not in COVERED
        and any(Path(file).name in native for file in package.files or ())
    )


def sparkle_version(app: Path) -> str:
    plist = app / "Contents/Frameworks/Sparkle.framework/Resources/Info.plist"
    return plistlib.loads(plist.read_bytes())["CFBundleShortVersionString"]


def copy_native(prefix: Path, app: Path, out: Path) -> None:
    out.mkdir()
    records = native_only(carried(prefix, app), app)
    packages = [(record["name"], record["version"]) for record in records]
    packages += [(name, version(name)) for name in wheels(prefix, app)]
    headers = header_sources(records)
    for name, number in [*packages, ("sparkle", sparkle_version(app))]:
        file = native_file(name, number)
        if not file.exists() or headers.get(name, "") not in file.read_text():
            source = headers.get(name, "")
            raise MissingLicense(
                f"no notices of {name} {number} {source}; run native_notices.py"
            )
        shutil.copyfile(file, out / file.name)


def carried(prefix: Path, app: Path) -> list[dict]:
    """The records of the packages that a native file of the app comes from,
    matched by file name, and of every Python package except NOT_IN_APP."""
    native = native_names(app)
    return [
        record
        for record in installed(prefix)
        if record["name"] not in NOT_IN_APP
        and any(
            "site-packages/" in name or Path(name).name in native
            for name in record["files"]
        )
    ]


def copy_folder(source: Path, target: Path) -> None:
    for path in source.rglob("*"):
        if path.is_file():
            copy = target / path.relative_to(source)
            copy.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, copy)


def main(prefix: Path, app: Path) -> None:
    out = app / LICENSES
    lines = ["", "## Conda-forge packages (conda/)", ""]
    recipes = []
    records = carried(prefix, app)
    copy_native(prefix, app, out / "native")
    for record in records:
        name = record["name"]
        if licenses.only_gpl(record["license"]):
            raise SystemExit(f"{name} is under the GPL; leave it out")
        folder = info(record)
        target = out / "conda" / name
        vendored = VENDORED / f"{'gcc-runtime' if name in RUNTIMES else name}.txt"
        copy_folder(folder / "licenses", target)
        if vendored.exists():
            target.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(vendored, target / vendored.name)
        if not any(p.is_file() and p.stat().st_size for p in target.rglob("*")):
            raise MissingLicense(
                f"no license for Conda package {name} in {folder}; if that folder is"
                " missing, create the environment again and keep Conda's package"
                f" cache, else add {vendored}"
            )
        if "GPL" in record["license"]:  # LGPL too: say where the source is
            if not (folder / "recipe").is_dir():
                raise MissingLicense(
                    f"no recipe for {name}; keep Conda's package cache"
                )
            copy_folder(folder / "recipe", target / "recipe")
            recipes.append(f"- {name}: {record['url']}")
        lines.append(f"- {name} {record['version']} ({record['license']})")
    lines += [
        "",
        "This software includes work by the FreeType Project (https://freetype.org).",
        "",
        "native/ has the copyright and license notices in the source of the packages its",
        "files are named after. They are of the whole source, also of parts, some under",
        "the GPL, that are not in the app.",
        "",
        "The packages below are under the GPL with an exception or the LGPL, or offer it",
        "as a choice. The recipe of each, in conda/PACKAGE/recipe/, names its source;",
        "GCC's is at https://ftp.gnu.org/gnu/gcc/. libgfortran5 includes libquadmath",
        "(LGPL-2.1-or-later). The links are to the built packages.",
        "",
        *recipes,
        "",
    ]
    with (out / "NOTICE.md").open("a") as notice:
        notice.write("\n".join(lines))


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
