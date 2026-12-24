#!/bin/bash
# Build the app for this Mac, to try it: dist/OpenScanSnap-development.dmg. It
# needs this Mac's macOS or later, as Homebrew's libraries do. RELEASE.md
# makes the app that is published.
#
# Needs uv, Python 3.13 and Tesseract from Homebrew, and SANE built into
# sane-prefix/ (docs/DEVELOPMENT.md). Python packages are wheels pinned by hash
# in uv.lock; none is built from source.
set -euo pipefail
umask 022
unset CDPATH  # with it, cd prints
cd "$(dirname "$0")/.."
python=$(brew --prefix python@3.13)/bin/python3.13
tesseract=$(brew --prefix tesseract)
for need in sane-prefix/bin/scanimage "$tesseract/bin/tesseract" "$python"; do
  [ -x "$need" ] || { echo "$need not found; see docs/DEVELOPMENT.md (Install)." >&2; exit 1; }
done

out=build/macos
rm -rf "$out"
"$python" -m venv "$out/venv"
image=dist/OpenScanSnap-development.dmg
PYTHON=$PWD/$out/venv/bin/python TESSERACT_PREFIX=$tesseract BUILD_FOLDER=$PWD \
  MACOS=$(sw_vers -productVersion | cut -d. -f1,2) CACHE=build/cache \
  packaging/macos/package.sh "$out" "$image"

# Leave only the image: macOS mixes up apps with several copies installed
# (TN3179, FB15568200), and LaunchServices registers these build copies.
LSREGISTER=/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister
"$LSREGISTER" -u "$out/dist/Open ScanSnap.app" 2>/dev/null || true
rm -rf "$out/dist"
echo "$image"
