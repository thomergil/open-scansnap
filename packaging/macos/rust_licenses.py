"""Write the licenses of the Rust crates compiled into the installed wheels,
one file for each wheel, to packaging/macos/licenses/python/; run it when
licenses.py reports a missing crate.

    python packaging/macos/rust_licenses.py
"""

import subprocess
import tarfile
import tempfile
import tomllib
from importlib.metadata import distributions
from pathlib import Path, PurePosixPath

from licenses import CRATES, VENDORED, crates, is_license
from packaging.utils import canonicalize_name

CRATE = "https://static.crates.io/crates/{0}/{0}-{1}.crate"


def download(listed: list[tuple[str, str]], folder: Path) -> None:
    files = [
        word
        for crate in listed
        for word in (CRATE.format(*crate), "-o", str(folder / "-".join(crate)))
    ]
    curl = ["curl", "-fsSL", "--parallel", "--retry", "5", "--connect-timeout", "10"]
    subprocess.run([*curl, *files], check=True)


def texts(file: Path) -> tuple[str, list[str]]:
    """The license a crate declares, and the texts it brings."""
    found, kind = [], ""
    with tarfile.open(file) as archive:
        for member in archive.getmembers():
            path = PurePosixPath(member.name)
            if not member.isfile() or len(path.parts) != 2:
                continue
            if path.name == "Cargo.toml":
                package = tomllib.load(archive.extractfile(member))["package"]
                kind = package.get("license", "see text")
            elif is_license(path):
                text = archive.extractfile(member).read().decode()
                found.append("\n".join(line.rstrip() for line in text.splitlines()))
    return kind, found


def write(name: str, listed: list[tuple[str, str]], folder: Path) -> None:
    download(listed, folder)
    kinds, users = [], {}
    for crate in listed:
        kind, found = texts(folder / "-".join(crate))
        kinds.append(f"{' '.join(crate)}: {kind}")
        for text in found:
            users.setdefault(text.strip(), []).append(" ".join(crate))
        if not found:
            print(f"{name}: {' '.join(crate)} ({kind}) brings no text")
    lines = [f"Rust crates compiled into {name}", "", *kinds]
    for text, by in users.items():
        lines += ["", "=" * 72, ", ".join(by), "=" * 72, "", text]
    out = VENDORED / "python" / name / CRATES
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n")


def main() -> None:
    for dist in distributions():
        if listed := crates(dist):
            with tempfile.TemporaryDirectory() as folder:
                write(canonicalize_name(dist.name), listed, Path(folder))


if __name__ == "__main__":
    main()
