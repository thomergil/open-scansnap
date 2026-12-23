"""packaging/macos/languages.txt: the language data in the app, and
the tessdata_fast commit it comes from. Lines: SHA-256, two spaces,
file name; "# commit <hash>" names the commit."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from openscansnap import pages

LIST = Path(__file__).with_name("languages.txt")
DATA = ".traineddata"
COMMIT = "# commit "


def data_files() -> list[str]:
    """The listed data files: ara.traineddata, ..."""
    return [
        line.split()[-1]
        for line in LIST.read_text().splitlines()
        if line.rstrip().endswith(DATA) and not line.startswith("#")
    ]


def languages() -> set[str]:
    return {name.removesuffix(DATA) for name in data_files()} - {pages.ORIENTATION_DATA}


def commit() -> str:
    return next(
        line.removeprefix(COMMIT).strip()
        for line in LIST.read_text().splitlines()
        if line.startswith(COMMIT)
    )
