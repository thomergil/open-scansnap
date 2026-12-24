#!/bin/sh
# Build SANE with our Wi-Fi support from the folder SOURCE and install it in
# PREFIX, with libjpeg and libusb from the folder LIBRARIES (default: Homebrew).
#
#   packaging/macos/build-sane.sh SOURCE PREFIX [LIBRARIES]
set -eu
unset CDPATH  # with it, cd prints
prefix=$(mkdir -p "$2" && cd "$2" && pwd)
libraries=${3:-$(brew --prefix)}
# Not added to what a shell profile sets, which is for something else
export CPPFLAGS="-I$libraries/include" \
  LDFLAGS="-L$libraries/lib -Wl,-rpath,$libraries/lib"
cd "$1"
autoreconf -fi
./configure --prefix="$prefix" BACKENDS=fujitsu --disable-locking \
  --without-snmp --without-avahi --disable-nls --without-usb-record-replay
make -j6
make install
# configure leaves out what it does not find: without libjpeg there is no Wi-Fi,
# and without libusb no USB
for library in libjpeg libusb; do
  otool -L "$prefix/lib/sane/libsane-fujitsu.1.so" | grep -q "/$library" ||
    { echo "SANE was built without $library" >&2; exit 1; }
done
