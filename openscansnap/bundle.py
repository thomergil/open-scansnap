"""Where the programs open-scansnap runs are: in this checkout, or inside
the macOS app that scripts/build-macos.sh makes.

The app carries SANE (sane-prefix/, as built from sane-backends/) and
Tesseract (tesseract/, its libraries with the app's others) beside the
Python code, in the same layout.
"""

import ctypes.util
import os
import sys
from pathlib import Path

# PyInstaller unpacks the app's files here; sys._MEIPASS is its documented name
FROZEN = getattr(sys, "frozen", False)
ROOT = Path(sys._MEIPASS) if FROZEN else Path(__file__).resolve().parent.parent
HOMEBREW = Path("/opt/homebrew/opt")
# A checkout without its own SANE build (sane-backends/ is not published)
# uses Homebrew's sane-backends. Its fujitsu backend supports ScanSnaps on
# USB but not Wi-Fi.
HOMEBREW_SANE = HOMEBREW / "sane-backends"
USE_HOMEBREW_SANE = (
    not FROZEN
    and not (ROOT / "sane-prefix").exists()
    and HOMEBREW_SANE.exists()
)
SANE_PREFIX = HOMEBREW_SANE if USE_HOMEBREW_SANE else ROOT / "sane-prefix"
SCANIMAGE = SANE_PREFIX / "bin" / "scanimage"
LIBSANE = (
    SANE_PREFIX
    / "lib"
    / ("libsane.1.dylib" if sys.platform == "darwin" else "libsane.so.1")
)
# SANE looks for backends in its build's library directory and in the
# directories listed in LD_LIBRARY_PATH (sane-dll(5)); the app's copy of the
# fujitsu backend is not where the build put it.
SANE_BACKENDS = SANE_PREFIX / "lib" / "sane"
TESSERACT = ROOT / "tesseract"
# Leptonica, which Tesseract links against. The app bundles it beside its
# other libraries. A checkout finds it with ctypes.util.find_library, or
# else in Homebrew's location, because a non-Homebrew Python does not
# search Homebrew's libraries.
LEPTONICA = "leptonica"
HOMEBREW_LEPTONICA = HOMEBREW / "leptonica" / "lib" / "libleptonica.dylib"
# its file name in the app, as Tesseract links it (major version 6); a
# Leptonica that renames it fails the build's self-test
LEPTONICA_IN_APP = ROOT / "libleptonica.6.dylib"


def leptonica() -> Path | None:
    """Where Leptonica's library is; None when it is not installed."""
    if FROZEN:
        return LEPTONICA_IN_APP if LEPTONICA_IN_APP.exists() else None
    found = ctypes.util.find_library(LEPTONICA)
    if found:
        return Path(found)
    return HOMEBREW_LEPTONICA if HOMEBREW_LEPTONICA.exists() else None


def wifi_capable() -> bool:
    """Whether the fujitsu backend in use can scan over Wi-Fi.

    Placeholder: only this project's own SANE build (sane-prefix/, which the
    app embeds) has the Wi-Fi transport, so the answer is whether that build
    is the one in use."""
    return (
        SANE_PREFIX == ROOT / "sane-prefix"
        and (SANE_BACKENDS / "libsane-fujitsu.1.so").exists()
    )
    # Intended: ask the backend itself. The Wi-Fi build exports its
    # transport functions with a sanei_vens prefix (AGENTS.md, SANE
    # integration); stock SANE exports none. ctypes cannot list exports, so
    # this needs one exported name, confirmed in backend/fujitsu-vens.c:
    #
    # backend = SANE_BACKENDS / "libsane-fujitsu.1.so"
    # return backend.exists() and hasattr(
    #     ctypes.CDLL(str(backend)), "sanei_vens_<name>"
    # )


def sane_environment(config_dir: Path) -> dict[str, str]:
    """What SANE (libsane or scanimage) needs in its environment to use the
    scanners configured in config_dir."""
    return {"SANE_CONFIG_DIR": str(config_dir), "LD_LIBRARY_PATH": str(SANE_BACKENDS)}


def use_bundled_tools() -> None:
    """Inside the app, run its own Tesseract (by pages and OCRmyPDF) with
    its own language data."""
    if FROZEN:
        os.environ["PATH"] = (
            f"{TESSERACT / 'bin'}{os.pathsep}{os.environ.get('PATH', '')}"
        )
        os.environ["TESSDATA_PREFIX"] = str(TESSERACT / "share" / "tessdata")
