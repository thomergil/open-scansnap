"""Our changes to SANE, which are in no Git history of this project because they
are under the GPL: a patch in every app, against the SANE commit BASE.

    python3 sane_source.py restore PATCH    make sane-backends/ from an app's patch
    python3 sane_source.py stage FOLDER     copy sane-backends/ to FOLDER for a release
    python3 sane_source.py check PATCH      check that a patch is the one below

When the changes change, review them, then set PATCH_SHA256 (`stage` names the
new one) and CHANGED.
"""

import hashlib
import subprocess
import sys
import tempfile
from pathlib import Path

SANE = Path(__file__).resolve().parents[2] / "sane-backends"
UPSTREAM = "https://gitlab.com/sane-project/backends"
BASE = "dd28be84d55fa8551f661cbe57d11fb44e4050eb"
BRANCH = "vens"
PATCH_SHA256 = "873f11f2dff9420c960b1c61d469c848af4a8f04df932d016025fb3341327651"
CHANGED = "in November and December 2026"  # the GPL wants the date in the notice
PATCH_NAME = "sane-backends-wifi.patch"
# The same patch whatever the settings of Git
DIFF = ("diff", "--full-index", "--no-color", "--no-ext-diff")
DIFF += ("--src-prefix=a/", "--dst-prefix=b/")


def git(folder: Path, *arguments: str, right: tuple[int, ...] = (0,)) -> bytes:
    done = subprocess.run(
        ["git", "-C", str(folder), *arguments], capture_output=True, check=False
    )
    if done.returncode not in right:
        raise SystemExit(f"git {arguments[0]}: {done.stderr.decode().strip()}")
    return done.stdout


def patch(sane: Path) -> bytes:
    """Every change in the folder sane against BASE, new files included."""
    new = git(sane, "ls-files", "-z", "--others", "--exclude-standard")
    return git(sane, *DIFF, BASE) + b"".join(
        # 1: the files differ, as they always do here
        git(sane, *DIFF, "--no-index", "/dev/null", name, right=(1,))
        for name in sorted(new.decode().split("\0")[:-1])
    )


def check(changes: bytes) -> bytes:
    digest = hashlib.sha256(changes).hexdigest()
    if digest != PATCH_SHA256:
        raise SystemExit(
            f"SANE's changes have the SHA-256 {digest}, not {PATCH_SHA256}.\n"
            "If the patch is from a release, check out that release's tag first."
        )
    return changes


def apply(origin: str, folder: Path, changes: bytes) -> None:
    """Clone origin to folder, at BASE with the changes."""
    if folder.exists():
        raise SystemExit(f"{folder} exists")
    git(Path.cwd(), "clone", "--quiet", origin, str(folder))
    git(folder, "checkout", "--quiet", "-B", BRANCH, BASE)
    with tempfile.NamedTemporaryFile() as file:
        file.write(changes)
        file.flush()
        git(folder, "apply", file.name)
    with (folder / ".git/info/exclude").open("a") as exclude:
        exclude.write("*.dSYM/\n")  # what the build leaves for a debugger


def main() -> None:
    commands = {
        "restore": lambda path: apply(UPSTREAM, SANE, check(path.read_bytes())),
        "stage": lambda path: apply(str(SANE), path, check(patch(SANE))),
        "check": lambda path: check(path.read_bytes()),
    }
    if len(sys.argv) != 3 or sys.argv[1] not in commands:
        raise SystemExit(__doc__)
    commands[sys.argv[1]](Path(sys.argv[2]))


if __name__ == "__main__":
    main()
