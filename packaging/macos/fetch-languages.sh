#!/bin/sh
# Download the language data in languages.txt to CACHE, checked, and name its
# folder.
#
#   packaging/macos/fetch-languages.sh CACHE
set -eu
tools=$(dirname "$0")
commit=$(sed -n 's/^# commit //p' "$tools/languages.txt")
folder=$1/tessdata-$commit
grep -v '^#' "$tools/languages.txt" | while read -r hash name; do
  "$tools/fetch.sh" \
    "https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/$commit/$name" \
    "$hash" "$folder/$name"
done
echo "$folder"
