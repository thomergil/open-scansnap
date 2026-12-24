"""Check the Finder layout written into a mounted disk image (run by package.sh
with dmgbuild's Python): python check_dmg_layout.py VOLUME APP BACKGROUND.

The app and the Applications link must sit where dmg_layout.py says, and the
background must be the one that dmg_background.py drew for these places.
"""

import sys
from pathlib import Path

from dmg_layout import APP_SPOT, APPLICATIONS_SPOT
from ds_store import DSStore


def problems(volume: Path, app: str, background: Path) -> list[str]:
    found = []
    if not (volume / app).is_dir():
        found.append(f"no {app}")
    link = volume / "Applications"
    if not link.is_symlink() or str(link.readlink()) != "/Applications":
        found.append("no Applications link")
    drawn = background.read_bytes()
    if not any(file.read_bytes() == drawn for file in volume.glob(".background*")):
        found.append(f"the background is not {background}")
    positions = {}
    with DSStore.open(str(volume / ".DS_Store"), "r") as store:
        for entry in store:
            if entry.code == b"Iloc":
                positions[entry.filename] = tuple(entry.value)
    for name, spot in {app: APP_SPOT, "Applications": APPLICATIONS_SPOT}.items():
        if positions.get(name) != spot:
            found.append(f"{name} at {positions.get(name)}, not {spot}")
    return found


def main() -> None:
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    volume, app, background = sys.argv[1:]
    if found := problems(Path(volume), app, Path(background)):
        sys.exit("\n".join(f"disk image layout: {problem}" for problem in found))


if __name__ == "__main__":
    main()
