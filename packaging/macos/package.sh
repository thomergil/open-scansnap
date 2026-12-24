#!/bin/bash
# Make Open ScanSnap.app and its disk image from this folder, which has SANE
# built in sane-prefix/ and SANE's source in sane-backends/. Both builds end
# here: scripts/build-macos.sh and scripts/release-macos.sh.
#
#   packaging/macos/package.sh OUT IMAGE
#
# OUT: the folder to build in; the app is OUT/dist/Open ScanSnap.app. IMAGE: the
# disk image to write. Environment variables, all needed but the last:
#   PYTHON            Python environment to install the packages in and build with
#   TESSERACT_PREFIX  Tesseract, with its LICENSE
#   MACOS             the oldest macOS that all of this runs on, such as 13.0
#   BUILD_FOLDER      the folder that has all of this, whose name stays out of
#                     the app
#   CACHE             folder for downloads
#   SIGNING_IDENTITY  codesign identity; default: the login Keychain's Developer
#                     ID Application identity, or - (ad-hoc) without one
set -euo pipefail
umask 022  # any user of the Mac must be able to read the app
unset CDPATH  # with it, cd prints
: "${PYTHON:?}" "${TESSERACT_PREFIX:?}" "${MACOS:?}" "${BUILD_FOLDER:?}" "${CACHE:?}"
mkdir -p "$1" "$CACHE" "$(dirname "$2")"
out=$(cd "$1" && pwd)
image=$(cd "$(dirname "$2")" && pwd)/$(basename "$2")
cache=$(cd "$CACHE" && pwd)
cd "$(dirname "$0")/../.."
tools=packaging/macos
prefix=$("$PYTHON" -c 'import sys; print(sys.prefix)')

identity=${SIGNING_IDENTITY:-$(security find-identity -v -p codesigning |
  awk -F'"' '/Developer ID Application/ { print $2 }')}
identity=${identity:--}
if [ "$(echo "$identity" | wc -l)" -ne 1 ]; then
  printf 'Set SIGNING_IDENTITY to one of these:\n%s\n' "$identity" >&2
  exit 1
fi

# Python packages at the versions in uv.lock; pip keeps those that Conda brought
"$tools/requirements.sh" app "$out/requirements.txt"
"$PYTHON" -m pip install -q --no-deps --require-hashes --only-binary :all: \
  -r "$out/requirements.txt"
"$PYTHON" -m pip check

# Sparkle, for software updates
sparkle=$out/sparkle
"$tools/fetch.sh" https://github.com/sparkle-project/Sparkle/releases/download/2.10.1/Sparkle-2.10.1.tar.xz \
  1a856d2a9edb8e628de88121d7be04cf0e2167f8641650b78fca00b14244cf27 \
  "$cache/Sparkle-2.10.1.tar.xz"
mkdir -p "$sparkle"
tar -xJf "$cache/Sparkle-2.10.1.tar.xz" -C "$sparkle"

# Tesseract's language data
languages=$("$tools/fetch-languages.sh" "$cache")

name=$("$PYTHON" -c 'from openscansnap import APP_NAME; print(APP_NAME)')
app=$out/dist/$name.app
stdlib=$("$PYTHON" -c 'import sysconfig; print(sysconfig.get_path("stdlib"))')
# Python's license goes to CPython/: python/ has the packages, and macOS folder
# names ignore case. Its modules are here for the Homebrew libraries they load
"$PYTHON" "$tools/licenses.py" "$out/Licenses" --requirements "$out/requirements.txt" \
  --other "Sparkle=$sparkle/LICENSE" --other "tessdata_fast=$languages/LICENSE" \
  --other "Tesseract=$TESSERACT_PREFIX/LICENSE" --other "CPython=$stdlib/LICENSE.txt" \
  sane-prefix/bin/scanimage sane-prefix/lib/libsane.1.dylib \
  sane-prefix/lib/sane/libsane-fujitsu.1.so "$TESSERACT_PREFIX/bin/tesseract" \
  "$stdlib"/lib-dynload/_{ssl,decimal,lzma}.*.so
"$PYTHON" "$tools/icon.py" "$out/$name.icns"
conda=
if [ -d "$prefix/conda-meta" ]; then conda=$prefix; fi
CONDA_PREFIX=$conda ICON=$out/$name.icns LICENSES=$out/Licenses LANGUAGE_DIR=$languages \
  MACOS=$MACOS TESSERACT_PREFIX=$TESSERACT_PREFIX \
  "$PYTHON" -m PyInstaller --noconfirm --clean --log-level WARN \
  --distpath "$out/dist" --workpath "$out/work" "$tools/OpenScanSnap.spec"
ditto "$sparkle/Sparkle.framework" "$app/Contents/Frameworks/Sparkle.framework"
"$PYTHON" "$tools/slim_app.py" "$app" --private-path "$BUILD_FOLDER" \
  --private-path "$(dirname "$(sane-prefix/bin/sane-config --prefix)")"
if [ -n "$conda" ]; then "$PYTHON" "$tools/conda_licenses.py" "$conda" "$app"; fi
"$PYTHON" "$tools/source_notices.py" "$app"
"$PYTHON" "$tools/check_app.py" "$app"

if [ "$identity" = - ]; then
  echo "Signing ad-hoc, without a Developer ID." >&2
  codesign --force --deep --sign - "$app"
else
  codesign --force --deep --options runtime --timestamp \
    --entitlements "$tools/entitlements.plist" --sign "$identity" "$app"
fi
codesign --verify --deep --strict "$app"
# The signed app must load its own programs (the hardened runtime checks
# every library) and turn a page into a searchable PDF with them
"$app/Contents/Frameworks/sane-prefix/bin/scanimage" -V
"$app/Contents/MacOS/$name" --self-test

# The disk image, made by dmgbuild in an environment of its own
"$PYTHON" -m venv "$out/dmg-venv"
dmg_python=$out/dmg-venv/bin/python
"$tools/requirements.sh" dmg "$out/dmg-requirements.txt"
"$dmg_python" -m pip install -q --require-hashes --only-binary :all: \
  -r "$out/dmg-requirements.txt"
"$PYTHON" "$tools/dmg_background.py" "$out/background.tiff"
rm -f "$image"
PATH="$PWD/$tools/dmg-tools:$PATH" PYTHONPATH=$tools \
  "$out/dmg-venv/bin/dmgbuild" -s "$tools/dmg_settings.py" -D "app=$app" \
  -D "background=$out/background.tiff" "$name" "$image" >/dev/null
(
  volume=$(mktemp -d)
  hdiutil attach "$image" -readonly -nobrowse -noautoopen -mountpoint "$volume" -quiet
  trap 'hdiutil detach "$volume" -quiet && rmdir "$volume"' EXIT
  "$dmg_python" "$tools/check_dmg_layout.py" "$volume" "$name.app" "$out/background.tiff"
  codesign --verify --deep --strict "$volume/$name.app"
)
if [ "$identity" != - ]; then
  codesign --force --timestamp --sign "$identity" "$image"
fi
"$PYTHON" "$tools/check_app.py" "$app" --image "$image"
