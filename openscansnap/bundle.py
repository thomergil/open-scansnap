"""Where the programs open-scansnap runs are: in this checkout, or inside
the macOS app that packaging/macos/package.sh makes.

The app carries SANE (sane-prefix/, as built from sane-backends/) and
Tesseract (tesseract/, its libraries with the app's others) beside the
Python code, in the same layout.
"""

import _ctypes
import ctypes.util
import os
import sys
from pathlib import Path

# PyInstaller unpacks the app's files here; sys._MEIPASS is its documented name
FROZEN = getattr(sys, "frozen", False)
ROOT = Path(sys._MEIPASS) if FROZEN else Path(__file__).resolve().parent.parent
HOMEBREW = Path("/opt/homebrew/opt")
# A checkout without its own SANE build (docs/DEVELOPMENT.md)
# uses Homebrew's sane-backends. Its fujitsu backend supports ScanSnaps on
# USB but not Wi-Fi.
HOMEBREW_SANE = HOMEBREW / "sane-backends"
USE_HOMEBREW_SANE = (
    not FROZEN and not (ROOT / "sane-prefix").exists() and HOMEBREW_SANE.exists()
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
    return not wifi_problem()


def wifi_problem() -> str:
    """Why SANE cannot scan over Wi-Fi, for the log: its backend does not load,
    or is stock SANE's. Only the patched backend exports the Wi-Fi transport.
    "" when it can."""
    name = (
        "libsane-fujitsu.1.so" if sys.platform == "darwin" else "libsane-fujitsu.so.1"
    )
    # A CDLL reference keeps the backend loaded across sane_exit. It then
    # reuses the first configuration directory when libsane starts again.
    try:
        handle = _ctypes.dlopen(str(SANE_BACKENDS / name))
        try:
            _ctypes.dlsym(handle, "sanei_fujitsu_vens_open")
        finally:
            _ctypes.dlclose(handle)
    except OSError as e:
        return str(e)
    return ""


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
