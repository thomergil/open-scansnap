#!/bin/sh
# Download URL to FILE and check it, unless FILE is already there and right.
# An interrupted or wrong download never gets the name FILE.
#
#   packaging/macos/fetch.sh URL SHA256 FILE
set -eu
right() { echo "$2  $1" | shasum -a 256 -c - >/dev/null 2>&1; }
if [ -f "$3" ] && right "$3" "$2"; then exit; fi
mkdir -p "$(dirname "$3")"
part=$(mktemp "$3.XXXXXX")
trap 'rm -f "$part"' EXIT
# Whatever a ~/.curlrc has curl print, this prints nothing
curl -fsSL --retry 3 --connect-timeout 20 -o "$part" "$1" >/dev/null
right "$part" "$2" || { echo "$1 does not have the SHA-256 $2" >&2; exit 1; }
chmod 644 "$part"
mv "$part" "$3"
