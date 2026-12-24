#!/bin/bash
# Make and publish a release for macOS 13 or later. RELEASE.md says what to do
# before and between the steps, and who decides.
#
#   scripts/release-macos.sh build          test, build and sign; names ROOT
#   scripts/release-macos.sh notarize ROOT  have Apple check the image; sign the update
#   scripts/release-macos.sh publish ROOT   publish ROOT/release
#   scripts/release-macos.sh check-public ROOT  compare what is public with it
#
# ROOT is the folder of one release. ROOT/release has the files to publish.
set -euo pipefail
umask 022
unset CDPATH  # with it, cd prints
cd "$(dirname "$0")/.."
export MACOSX_DEPLOYMENT_TARGET=13.0  # the oldest macOS the app runs on
PROFILE=open-scansnap-notary   # notarytool's Keychain profile
SPARKLE_ACCOUNT=open-scansnap  # Keychain account of the update-signing key
REPOSITORY=thomergil/open-scansnap
python=$PWD/.venv/bin/python

fail() { echo "$*" >&2; exit 1; }

at_the_commit() {
  [ -z "$(git status --porcelain)" ] || fail "There are uncommitted changes."
  [ "$(git branch --show-current)" = main ] || fail "This is not the branch main."
}

# Set the variables of a release from its folder
release() {
  root=$1
  [ -f "$root/commit" ] || fail "$root is not the folder of a release."
  commit=$(cat "$root/commit")
  version=$(cat "$root/version")
  release=$root/release
  image=OpenScanSnap-$version.dmg
  app="$root/app/dist/Open ScanSnap.app"
  notes=dist/OpenScanSnap-$version-release-notes.md
}

# Only an image that this script made and tested is published. image.sha256 has
# the sums of the one built and of the same one with Apple's ticket
image_made() { shasum -a 256 < "$1" >> "$root/image.sha256"; }
image_unchanged() {
  grep -qxF "$(shasum -a 256 < "$release/$image")" "$root/image.sha256" ||
    fail "$release/$image is not the image that was built and tested."
}

# Add Apple's ticket to the image. On a copy: an interruption leaves an image
# whose sum is known
staple() {
  cp "$release/$image" "$root/stapled.dmg"
  xcrun stapler staple "$root/stapled.dmg" || return
  image_made "$root/stapled.dmg"
  mv "$root/stapled.dmg" "$release/$image"
}

build() {
  at_the_commit
  [ -n "${SIGNING_IDENTITY:-}" ] || security find-identity -v -p codesigning |
    grep -q "Developer ID Application" || fail "There is no Developer ID here."
  xcrun notarytool history --keychain-profile "$PROFILE" >/dev/null
  uv sync -q --locked --no-install-project
  root=$(mktemp -d /private/tmp/open-scansnap-release.XXXXXXXX)
  git rev-parse HEAD > "$root/commit"
  "$python" -c 'import openscansnap; print(openscansnap.__version__)' > "$root/version"
  release "$root"
  [ -s "$notes" ] || fail "$notes is missing."
  echo "Building $version in $root"

  mkdir "$root/project"
  git archive "$commit" | tar -xf - -C "$root/project"
  "$python" packaging/macos/sane_source.py stage "$root/project/sane-backends"

  "$python" -m ruff check .
  "$python" -m ruff format --check .
  # The downloads go to ROOT, which no other user can change: the volume of this
  # checkout may ignore who owns a file
  cache=$root/project/build/cache
  packaging/macos/ventura/libraries.sh "$root" "$cache"
  # The tests run in ROOT/project, on the SANE that goes into the app
  packaging/macos/fetch-languages.sh "$cache" >/dev/null
  (
    cd "$root/project"
    PYTHONPATH=packaging/macos "$python" -m pytest -q -p no_skips \
      --ignore tests/test_samples.py
  )
  PYTHON=$root/prefix/bin/python TESSERACT_PREFIX=$root/tesseract \
    MACOS=$MACOSX_DEPLOYMENT_TARGET BUILD_FOLDER=$root CACHE=$cache \
    "$root/project/packaging/macos/package.sh" "$root/app" "$release/$image"
  "$python" packaging/macos/sane_source.py check \
    "$app/Contents/Resources/Licenses/sane-backends/sane-backends-wifi.patch"

  # On the app's own Tesseract: Homebrew's has fewer languages
  bundled=$app/Contents/Frameworks/tesseract
  PATH="$bundled/bin:$PATH" TESSDATA_PREFIX=$bundled/share/tessdata \
    PYTHONPATH=packaging/macos \
    "$python" -m pytest -q -n 10 -p no_skips tests/test_samples.py
  image_made "$release/$image"
  echo "Built and tested. Next: scripts/release-macos.sh notarize $root"
}

notarize() {
  release "$1"
  image_unchanged
  # A second run goes on after an interruption, once Apple has accepted the image
  if ! staple >/dev/null 2>&1; then
    result=$root/notarization.json
    xcrun notarytool submit "$release/$image" --keychain-profile "$PROFILE" \
      --wait --output-format json > "$result" || true
    if [ "$(plutil -extract status raw -o - "$result")" != Accepted ]; then
      xcrun notarytool log "$(plutil -extract id raw -o - "$result")" \
        --keychain-profile "$PROFILE"
      exit 1
    fi
    staple
  fi
  xcrun stapler validate "$release/$image"
  spctl -a -t open --context context:primary-signature -v "$release/$image"

  # After stapling, which changes the image
  (cd "$release" && shasum -a 256 "$image" > "$image.sha256")
  rm -f "$release/appcast.xml" "$release"/sane-backends-*
  "$root/app/sparkle/bin/generate_appcast" --account "$SPARKLE_ACCOUNT" \
    --download-url-prefix "https://github.com/$REPOSITORY/releases/download/v$version/" \
    "$release"
  # SANE's source with our changes: the GPL wants it where the app is
  sane=$root/project/sane-backends
  git -C "$sane" add -A -N
  git -C "$sane" ls-files -z | tar -czf \
    "$release/sane-backends-$version-source.tar.gz" -C "$sane" --null -T -
  "$python" packaging/macos/check_release.py "$release" "$app"
  echo "Test $release/$image on macOS 13 (RELEASE.md)."
  echo "Then: scripts/release-macos.sh publish $root"
}

publish() {
  release "$1"
  at_the_commit
  [ "$(git rev-parse HEAD)" = "$commit" ] || fail "main is not at $commit."
  [[ $(git remote get-url origin) == *[:/]$REPOSITORY.git ]] ||
    fail "The remote origin is not $REPOSITORY."
  ! gh release view "v$version" -R "$REPOSITORY" >/dev/null 2>&1 ||
    fail "GitHub has a release or a draft v$version (RELEASE.md, Publish)."
  image_unchanged
  "$python" packaging/macos/check_release.py "$release" "$app"
  git push origin main

  # What GitHub received is checked while only maintainers can see it
  gh release create "v$version" -R "$REPOSITORY" --draft --target "$commit" \
    --title "Open ScanSnap $version" --notes-file "$notes" "$release"/*
  rm -rf "$root/uploaded"
  gh release download "v$version" -R "$REPOSITORY" --dir "$root/uploaded"
  diff -r "$release" "$root/uploaded" ||
    fail "The draft is not what was uploaded. Nothing is public."
  image_unchanged
  "$python" packaging/macos/check_release.py "$root/uploaded" "$app"

  # No tag here, so that a second run after a failure can do the same
  git push origin "$commit:refs/tags/v$version"
  gh release edit "v$version" -R "$REPOSITORY" --draft=false --latest --verify-tag
  check_public "$1"
}

# As an installed app gets them. GitHub can serve the previous feed for a while
check_public() {
  release "$1"
  url=https://github.com/$REPOSITORY/releases
  rm -rf "$root/public"
  mkdir "$root/public"
  for file in "$release"/*; do
    curl -fsSL --retry 3 -o "$root/public/${file##*/}" \
      "$url/download/v$version/${file##*/}"
  done
  curl -fsSL --retry 3 -o "$root/public/appcast.xml" "$url/latest/download/appcast.xml"
  diff -r "$release" "$root/public" ||
    fail "Wait some minutes, then: scripts/release-macos.sh check-public $root"
  echo "Published $version. For Homebrew: version $version, sha256"
  cut -d' ' -f1 "$release/$image.sha256"
}

case ${1:-} in
  build) build ;;
  notarize | publish | check-public) "${1/-/_}" "${2:?name the folder ROOT}" ;;
  *) sed -n '2,10s/^# \{0,1\}//p' "$0" >&2; exit 1 ;;
esac
