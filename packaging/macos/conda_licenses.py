"""Add to a finished app the licenses of the Conda-forge packages it carries
something of; run by the Ventura build (RELEASE.md) after slim_app.py, so
that a package whose libraries it removed is not listed.

    python conda_licenses.py PREFIX APP
"""

import json
import shutil
import sys
from pathlib import Path

import licenses
import nativefiles
from licenses import VENDORED, MissingLicense

# Python packages of the environment that the app leaves out
NOT_IN_APP = {"pip", "munkres"} | licenses.NOT_IN_APP
# GCC's, whose packages have no license text
RUNTIMES = ("libgcc", "libgfortran5")


def carried(prefix: Path, app: Path) -> list[dict]:
    """The records of the packages that a native file of the app comes from,
    matched by file name, and of every Python package except NOT_IN_APP."""
    native = {native.path.name for native in nativefiles.find(app)}
    records = [
        json.loads(path.read_text())
        for path in sorted((prefix / "conda-meta").glob("*.json"))
    ]
    return [
        record
        for record in records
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
    out = app / "Contents" / "Resources" / "Licenses"
    lines = ["", "## Conda-forge packages (conda/)", ""]
    recipes = []
    for record in carried(prefix, app):
        name = record["name"]
        info = Path(record["extracted_package_dir"]) / "info"
        target = out / "conda" / name
        vendored = VENDORED / f"{'gcc-runtime' if name in RUNTIMES else name}.txt"
        copy_folder(info / "licenses", target)
        if vendored.exists():
            target.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(vendored, target / vendored.name)
        if not any(p.is_file() and p.stat().st_size for p in target.rglob("*")):
            raise MissingLicense(
                f"no license for Conda package {name} in {info}; if that folder is"
                " missing, create the environment again and keep Conda's package"
                f" cache, else add {vendored}"
            )
        if "GPL" in record["license"]:  # LGPL too: say where the source is
            if not (info / "recipe").is_dir():
                raise MissingLicense(
                    f"no recipe for {name}; keep Conda's package cache"
                )
            copy_folder(info / "recipe", target / "recipe")
            recipes.append(f"- {name}: {record['url']}")
        lines.append(f"- {name} {record['version']} ({record['license']})")
    lines += [
        "",
        "This software includes work by the FreeType Project (https://freetype.org).",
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
