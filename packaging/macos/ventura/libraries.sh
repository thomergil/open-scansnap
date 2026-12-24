#!/bin/bash
# Build what the released app needs from outside this repository, for the macOS
# in MACOSX_DEPLOYMENT_TARGET. Homebrew's libraries need the macOS of this Mac.
#
#   packaging/macos/ventura/libraries.sh ROOT CACHE
#
# ROOT/project    this repository's files, with SANE's source in sane-backends/;
#                 SANE is built into its sane-prefix/
# ROOT/prefix     made here: Python and libraries from Conda-forge
# ROOT/tesseract  made here
# CACHE           folder for downloads
set -euo pipefail
: "${MACOSX_DEPLOYMENT_TARGET:?}"
root=$1
cache=$2
prefix=$root/prefix
tools=$root/project/packaging/macos

tesseract=5.5.6
# The tests run on Homebrew's Tesseract, and versions differ in what they read
tested=$(tesseract --version 2>&1 | sed -n '1s/^tesseract //p')
if [ "$tested" != "$tesseract" ]; then
  echo "The tests use Tesseract $tested, but the app would get $tesseract." >&2
  echo "Change tesseract and its SHA-256 in $0." >&2
  exit 1
fi

# Conda's package cache has the licenses and recipes, which the app needs later
export MAMBA_ROOT_PREFIX=$root/mamba
micromamba create -y -q -p "$prefix" -f "$tools/ventura/conda-osx-arm64.lock"

export PATH="$prefix/bin:$PATH" PKG_CONFIG_LIBDIR="$prefix/lib/pkgconfig"

"$tools/build-sane.sh" "$root/project/sane-backends" "$root/project/sane-prefix" \
  "$prefix" > "$root/sane.log" 2>&1 &
sane=$!

# Conda-forge's Tesseract can download pages and open archives. The app does
# neither, and that code brings 40 MB of libraries, one of them GPL. OpenMP goes
# in as -Wp,-fopenmp because libtool drops -Xpreprocessor.
(
  "$tools/fetch.sh" "https://github.com/tesseract-ocr/tesseract/archive/$tesseract.tar.gz" \
    0344a7f4dee60cb59aa3898537db71e704657e7ed5d1ab3d4abf21f15c8a6cdd \
    "$cache/tesseract-$tesseract.tar.gz"
  mkdir "$root/tesseract-source"
  tar -xzf "$cache/tesseract-$tesseract.tar.gz" -C "$root/tesseract-source" \
    --strip-components 1
  cd "$root/tesseract-source"
  ./autogen.sh
  CPPFLAGS="-I$prefix/include" LDFLAGS="-L$prefix/lib -Wl,-rpath,$prefix/lib" \
    LIBS=-lomp ./configure --prefix="$root/tesseract" --disable-static --disable-graphics \
    --disable-doc --without-archive --without-curl ac_cv_prog_cxx_openmp=-Wp,-fopenmp
  make -j6
  make install
  cp LICENSE "$root/tesseract/"
) > "$root/tesseract.log" 2>&1 &
ocr=$!

failed=
wait "$sane" || { failed=1; tail -20 "$root/sane.log" >&2; }
wait "$ocr" || { failed=1; tail -20 "$root/tesseract.log" >&2; }
[ -z "$failed" ]

built=$("$root/tesseract/bin/tesseract" --version 2>&1)
for part in NEON OpenMP; do
  [[ $built == *$part* ]] || { echo "Tesseract was built without $part" >&2; exit 1; }
done
for part in libarchive libcurl; do
  [[ $built != *$part* ]] || { echo "Tesseract was built with $part" >&2; exit 1; }
done
