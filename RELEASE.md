# Release Open ScanSnap for Apple silicon

Publish only with the owner's authorization. Use this procedure on the signing Mac.
Run the host shell blocks in order in one fresh Bash session from the repo root.
Stop on any failure. The Ventura build uses pinned Conda-forge libraries because
Homebrew Python's pyexpat can require symbols missing from macOS 13.

## Set up the signing Mac

Install Xcode and its command line tools, Homebrew, GitHub CLI, micromamba,
Ruff, the [development dependencies](docs/DEVELOPMENT.md#install-macos) and the
[test tools](docs/DEVELOPMENT.md#tests).
Sign in with `gh auth login`. Use a GitHub account with write access to
`thomergil/open-scansnap` and `thomergil/homebrew-tap`.

Keep all three signing keys outside the repository. Disable shell tracing.
Never paste credentials into logs, release notes or tracked files.

- Install the Developer ID Application certificate and private key in the login
  Keychain. Check `security find-identity -v -p codesigning`.
- Once per Mac, run `xcrun notarytool store-credentials open-scansnap-notary`.
  Follow its prompts for the same team's App Store Connect API key, key ID
  and issuer. Keep the private .p8 file outside the checkout with mode 0600.
  Subsequent builds use only the Keychain profile.
- Restore the original Sparkle EdDSA key to the login Keychain under account
  `open-scansnap`. For a backup file, use the extracted Sparkle tool
  `generate_keys --account open-scansnap -f /absolute/path/to/backup`.
  Never generate a replacement. Existing installations trust the public key
  in `packaging/macos/OpenScanSnap.spec`.

### Install the build and test tools

micromamba builds the Ventura libraries. The variables stop Homebrew from
upgrading Tesseract or Python, which the tests use, along the way.

```sh
export HOMEBREW_NO_AUTO_UPDATE=1 HOMEBREW_NO_INSTALL_UPGRADE=1
brew install micromamba
```

Tart runs the Ventura test machine. Cirrus Labs joined OpenAI in April 2026,
and Tart moved from `cirruslabs/tart` to `openai/tart`. Its Homebrew tap,
`openai/tools`, installs only after `brew trust`. The signed download needs no
such exception. Its signer must still be Cirrus Labs, team `9M2P8L4D89`, as
before the move.

```sh
tools=build/cache/tart-2.43.0
mkdir -p "$tools"
curl -fsSL https://github.com/openai/tart/releases/download/2.43.0/tart.tar.gz -o "$tools/tart.tar.gz"
echo "5816bc7d7c292bea1255a0f6a394d3765b07fe776ed899cf8e8de4459a2c1411  $tools/tart.tar.gz" | shasum -a 256 -c -
tar -xzf "$tools/tart.tar.gz" -C "$tools"
codesign --verify --deep --strict -R '=anchor apple generic and certificate leaf[subject.OU] = "9M2P8L4D89"' "$tools/tart.app"
spctl -a -t exec -vv "$tools/tart.app"
"$tools/tart.app/Contents/MacOS/tart" clone ghcr.io/cirruslabs/macos-ventura-base:latest openscansnap-ventura
```

The test machine is a 33 GB download. Start it before the build.

### Restore Wi-Fi support on a fresh checkout

Skip this if the local SANE checkout already has the Wi-Fi changes. Mount the
verified Open ScanSnap 0.1.7 DMG, then run the following from the repo root
before building the development dependencies. The app contains the exact
GPL source patch and records its base revision in the license notice.

```sh
set -eu
git clone https://gitlab.com/sane-project/backends.git sane-backends
git -C sane-backends checkout -b vens dd28be84d55fa8551f661cbe57d11fb44e4050eb
git -C sane-backends apply "/Volumes/Open ScanSnap/Open ScanSnap.app/Contents/Resources/Licenses/sane-backends/sane-backends-wifi.patch"
hdiutil detach "/Volumes/Open ScanSnap"
```

## Prepare the release

Update the version in `pyproject.toml`, `openscansnap/__init__.py` and the
`open-scansnap` entry of `uv.lock`, review the diff for private data and commit
on main. Prepare
`dist/OpenScanSnap-VERSION-release-notes.md` with changes and update instructions.
Keep regression samples in the ignored samples directory. Run the checks with
the development environment and Wi-Fi SANE build installed.

Homebrew's Tesseract has only English. The tests on private samples need every
bundled language, so the block below collects them in `$root/tessdata`.

The blocks share their variables. A shell that loses them between commands, as
an agent's does, must save them with `declare -p NAME... > build/release.env`
after each block, and start the next with `set -eu; source build/release.env`.

```sh
set -eu
set -o pipefail
umask 077
repo=$PWD
version=$(.venv/bin/python -c 'import openscansnap; print(openscansnap.__version__)')
commit=$(git rev-parse HEAD)
test "$(git branch --show-current)" = main
test -z "$(git status --porcelain)"
test -s "dist/OpenScanSnap-$version-release-notes.md"
xcrun notarytool history --keychain-profile open-scansnap-notary >/dev/null
root=$(mktemp -d /private/tmp/open-scansnap-ventura.XXXXXXXX)
project="$root/transfer/project"
prefix="$root/prefix"
pins="$repo/packaging/macos/ventura"
mkdir -p "$project" build/cache dist
git archive "$commit" | tar -xf - -C "$project"
sparkle="$root/sparkle"
mkdir "$sparkle"
archive=build/cache/Sparkle-2.10.1.tar.xz
test -f "$archive" || curl -fsSL https://github.com/sparkle-project/Sparkle/releases/download/2.10.1/Sparkle-2.10.1.tar.xz -o "$archive"
echo "1a856d2a9edb8e628de88121d7be04cf0e2167f8641650b78fca00b14244cf27  $archive" | shasum -a 256 -c -
tar -xJf "$archive" -C "$sparkle"
list="$repo/packaging/macos/languages.txt"
revision=$(sed -n 's/^# commit //p' "$list")
languages="$repo/build/cache/tessdata-$revision"
mkdir -p "$languages"
grep -v '^#' "$list" | while read -r hash name; do
  test -f "$languages/$name" || curl -fsSL "https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/$revision/$name" -o "$languages/$name"
done
(cd "$languages" && grep -v '^#' "$list" | shasum -a 256 -c -)
ruff check .
ruff format --check .
mkdir "$root/tessdata"
ln -s /opt/homebrew/share/tessdata/* "$languages"/*.traineddata "$root/tessdata/"
export TESSDATA_PREFIX="$root/tessdata"
.venv/bin/python -m pytest -n 4 --ignore tests/test_samples.py & general=$!
.venv/bin/python -m pytest -n 7 tests/test_samples.py
wait "$general"
unset TESSDATA_PREFIX
```

## Build for Ventura

Keep the Conda package cache until the app includes the licenses and recipes.
The wheel pins are separate from the host development environment.

```sh
export MAMBA_ROOT_PREFIX="$root/mamba"
micromamba create -y -p "$prefix" -f "$pins/conda-osx-arm64.lock"
py="$prefix/bin/python"
"$py" -m pip install --no-deps --require-hashes --only-binary=:all: -r "$pins/pip-wheels.txt"
"$py" -m pip check
```

SANE needs Git history during configure and when collecting its source patch.
Use a separate clone. Keep the GPL patch out of this project's Git history.
When changing SANE, review the patch, base revision and digest together.

```sh
base=dd28be84d55fa8551f661cbe57d11fb44e4050eb
patch="$root/sane-backends-wifi.patch"
git -C sane-backends diff "$base" > "$patch"
for file in backend/fujitsu-vens.c backend/fujitsu-vens.h; do
  git -C sane-backends diff --no-index /dev/null "$file" >> "$patch" || test $? = 1
done
echo "63bf84d5a1e675e7fb275fd728ebf34ef77a699a28691e726f00496bc8cac460  $patch" | shasum -a 256 -c -
git clone sane-backends "$project/sane-backends"
(
  cd "$project/sane-backends"
  git checkout --detach "$base"
  git apply "$patch"
  printf '\n*.dSYM/\n' >> .git/info/exclude
  export MACOSX_DEPLOYMENT_TARGET=13.0
  export PATH="$prefix/bin:$PATH" PKG_CONFIG_LIBDIR="$prefix/lib/pkgconfig"
  autoreconf -fi
  ./configure --prefix="$project/sane-prefix" BACKENDS=fujitsu \
    --disable-locking --without-snmp --without-avahi --disable-nls \
    --without-usb-record-replay CPPFLAGS="-I$prefix/include" LDFLAGS="-L$prefix/lib"
  make -j6
  make install
)
otool -L "$project/sane-prefix/lib/sane/libsane-fujitsu.1.so"
```

Confirm configure found JPEG and libusb and both appear in the linked libraries.

## Package and check the app

Run PyInstaller from the staged source. Compare the bundled SANE source with
the input to catch generated files and local changes.

```sh
output="$root/experiment"
candidate="$output/dist/Open ScanSnap.app"
mkdir -p "$output"
(
app="$candidate"
cd "$project"
"$py" packaging/macos/licenses.py "$output/Licenses" --python pyinstaller \
  --other "Sparkle=$sparkle/LICENSE" \
  --other "tessdata_fast=$languages/LICENSE" \
  "$project/sane-prefix/bin/scanimage" "$project/sane-prefix/lib/libsane.1.dylib" \
  "$project/sane-prefix/lib/sane/libsane-fujitsu.1.so" "$prefix/bin/tesseract"
"$py" - "$prefix" "$output/Licenses" <<'PY'
import json
from pathlib import Path
import shutil
import sys

prefix = Path(sys.argv[1])
out = Path(sys.argv[2])
notices = []
for record in sorted((prefix / 'conda-meta').glob('*.json')):
    data = json.loads(record.read_text())
    source = Path(data['extracted_package_dir']) / 'info/licenses'
    if source.is_dir():
        shutil.copytree(source, out / 'conda' / data['name'], dirs_exist_ok=True)
        notices.append(f"- {data['name']} {data['version']} ({data.get('license', 'see files')})")
with (out / 'NOTICE.md').open('a') as manifest:
    manifest.write('\n## Conda-forge packages (conda/)\n\n' + '\n'.join(notices) + '\n')
PY
"$py" packaging/macos/icon.py "$output/Open ScanSnap.icns"
CONDA_PREFIX="$prefix" ICON="$output/Open ScanSnap.icns" LICENSES="$output/Licenses" \
  TESSERACT_PREFIX="$prefix" LANGUAGE_DIR="$languages" \
  "$py" -m PyInstaller --noconfirm --clean --log-level WARN \
  --distpath "$output/dist" --workpath "$output/work" packaging/macos/OpenScanSnap.spec
"$py" packaging/macos/fix_links.py "$app"
ditto "$sparkle/Sparkle.framework" "$app/Contents/Frameworks/Sparkle.framework"
codesign --force --deep --sign - "$app"
codesign --verify --deep --strict "$app"
"$app/Contents/Frameworks/sane-prefix/bin/scanimage" -V
"$app/Contents/MacOS/Open ScanSnap" --self-test
)
cmp "$patch" "$output/Licenses/sane-backends/sane-backends-wifi.patch"
```

Check the deployment target of every native binary, including nested frameworks.

```sh
"$py" - "$candidate" <<'PY'
import sys
from pathlib import Path
from macholib.MachO import MachO
from macholib.mach_o import LC_BUILD_VERSION, LC_VERSION_MIN_MACOSX

count = 0
for path in Path(sys.argv[1]).rglob("*"):
    if path.is_symlink() or not path.is_file():
        continue
    with path.open("rb") as stream:
        if stream.read(4).hex() not in {"cffaedfe", "cafebabe", "cafebabf"}:
            continue
    arm = [h for h in MachO(str(path)).headers if h.header.cputype == 0x100000C]
    if not arm:
        sys.exit(f"No ARM64 slice in {path}")
    for header in arm:
        targets = [data.minos if cmd.cmd == LC_BUILD_VERSION else data.version
                   for cmd, data, _ in header.commands
                   if cmd.cmd in (LC_BUILD_VERSION, LC_VERSION_MIN_MACOSX)]
        if not targets or max(targets) > 13 << 16:
            sys.exit(f"Check deployment target of {path}: {targets}")
        count += 1
if not count:
    sys.exit("No native binaries found")
print(f"Verified {count} ARM64 slices")
PY
```

## Sign with Developer ID

Keep the supplemental licenses below in sync with the Conda lock. If multiple
Developer ID Application identities are present, select the one for the
notarization team explicitly.

```sh
final="$root/final-release"
app="$final/Open ScanSnap.app"
dmg="$final/OpenScanSnap-$version.dmg"
mkdir "$final"
ditto "$candidate" "$app"
licenses="$app/Contents/Resources/Licenses"
conda_licenses="$licenses/conda"
mkdir -p "$conda_licenses/libgcc" "$conda_licenses/libgfortran5" "$conda_licenses/libfreetype6" "$conda_licenses/libsqlite"
gcc_source=https://raw.githubusercontent.com/gcc-mirror/gcc/releases/gcc-16.2.0
curl -fsSL --retry 2 "$gcc_source/COPYING3" -o "$conda_licenses/libgcc/COPYING3"
curl -fsSL --retry 2 "$gcc_source/COPYING.RUNTIME" -o "$conda_licenses/libgcc/COPYING.RUNTIME"
cp "$conda_licenses/libgcc/COPYING3" "$conda_licenses/libgcc/COPYING.RUNTIME" "$conda_licenses/libgfortran5/"
curl -fsSL --retry 2 https://raw.githubusercontent.com/freetype/freetype/VER-2-15-0/docs/FTL.TXT -o "$conda_licenses/libfreetype6/FTL.TXT"
printf '%s\n' 'SQLite is dedicated to the public domain.' 'See https://www.sqlite.org/copyright.html for the authors’ dedication.' > "$conda_licenses/libsqlite/NOTICE.txt"
"$prefix/bin/python" - "$prefix" "$licenses" <<'PY'
import json
from pathlib import Path
import shutil
import sys

prefix, licenses = map(Path, sys.argv[1:])
notice = licenses / 'NOTICE.md'
text = notice.read_text().replace(
    '## Tesseract and the libraries the native programs load (homebrew/)\n\n\n', ''
)
text += '\n- libfreetype6 2.15.0 (FreeType Project License)\n'
text += '- libgcc and libgfortran5 16.2.0 (GPL-3.0 with GCC Runtime Library Exception 3.1)\n'
text += '- libsqlite 3.55.0 (public domain)\n'
text += '\nThis software includes work by the FreeType Project (https://freetype.org).\n'
text += '\nGCC runtime source: https://ftp.gnu.org/gnu/gcc/gcc-16.2.0/gcc-16.2.0.tar.gz\n'
text += 'The conda-forge binary packages and their build recipes are linked below.\n'
for name in ('libgcc', 'libgfortran5'):
    record = next((prefix / 'conda-meta').glob(f'{name}-[0-9]*.json'))
    data = json.loads(record.read_text())
    recipe = Path(data['extracted_package_dir']) / 'info/recipe'
    shutil.copytree(recipe, licenses / 'conda' / name / 'recipe')
    text += f'\n- {name}: {data["url"]}\n'
notice.write_text(text)
PY
signer=$(security find-identity -v -p codesigning | awk -F'"' '/Developer ID Application/ { print $2 }')
[ -n "$signer" ] && [ "$(echo "$signer" | wc -l)" -eq 1 ] || exit 1
codesign --force --deep --options runtime --timestamp --entitlements packaging/macos/entitlements.plist --sign "$signer" "$app"
codesign --verify --deep --strict "$app"
"$app/Contents/Frameworks/sane-prefix/bin/scanimage" -V
"$app/Contents/MacOS/Open ScanSnap" --self-test
```

## Build and notarize the disk image

```sh
dmg_env="$root/dmg-venv"
"$py" -m venv "$dmg_env"
"$dmg_env/bin/python" -m pip install -q --require-hashes --only-binary=:all: -r packaging/macos/dmg-requirements.txt
"$py" packaging/macos/dmg_background.py "$root/background.tiff"
PATH="$repo/packaging/macos/dmg-tools:$dmg_env/bin:$PATH" \
  "$dmg_env/bin/dmgbuild" -s packaging/macos/dmg_settings.py -D "app=$app" \
    -D "background=$root/background.tiff" 'Open ScanSnap' "$dmg"
volume="$root/volume"
mkdir "$volume"
(
  hdiutil attach "$dmg" -readonly -nobrowse -noautoopen -mountpoint "$volume" -quiet
  trap 'hdiutil detach "$volume" -quiet' EXIT
  "$dmg_env/bin/python" packaging/macos/check_dmg_layout.py "$volume" 'Open ScanSnap.app'
  codesign --verify --deep --strict "$volume/Open ScanSnap.app"
)
codesign --force --timestamp --sign "$signer" "$dmg"
```

Require Apple's `Accepted` status. If the connection drops, use
`xcrun notarytool history --keychain-profile open-scansnap-notary` to find the
submission ID and `xcrun notarytool info ID --keychain-profile open-scansnap-notary`
to check its status. Resume at stapling only after acceptance.

```sh
result="$root/notarization.json"
xcrun notarytool submit "$dmg" --keychain-profile open-scansnap-notary \
  --wait --output-format json > "$result" || true
if [ "$(plutil -extract status raw -o - "$result")" != Accepted ]; then
  submission=$(plutil -extract id raw -o - "$result")
  xcrun notarytool log "$submission" --keychain-profile open-scansnap-notary
  exit 1
fi
xcrun stapler staple "$dmg"
xcrun stapler validate "$dmg"
spctl -a -t open --context context:primary-signature -v "$dmg"
```

## Sign the update

Stapling changes the DMG. Generate the checksum and appcast after stapling.
Keep only this version's DMG in the input directory.

```sh
name=${dmg##*/}
(cd "$final" && shasum -a 256 "$name" > "$name.sha256")
"$sparkle/bin/generate_appcast" --account open-scansnap \
  --download-url-prefix "https://github.com/thomergil/open-scansnap/releases/download/v$version/" "$final"
cat > "$root/verify.py" <<'PY'
"""Check the release files against the signed app and the pinned update key."""

import base64
import hashlib
import plistlib
import sys
from pathlib import Path
from xml.etree import ElementTree

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

SPARKLE = "{http://www.andymatuschak.org/xml-namespaces/sparkle}"
PUBLIC_KEY = "NfcKGFO/rbE7NQkQpTA1ADi/wZsgp9M2Vlnqa8NlaUA="


def check(actual, expected, field):
    if actual != expected:
        raise SystemExit(f"Unexpected {field}: {actual!r}, expected {expected!r}")


def verify(folder, plist, version):
    info = plistlib.loads(plist.read_bytes())
    check(info["SUPublicEDKey"], PUBLIC_KEY, "Sparkle key")
    item = ElementTree.parse(folder / "appcast.xml").find("./channel/item")
    for key, tag in (
        ("CFBundleVersion", "version"),
        ("CFBundleShortVersionString", "shortVersionString"),
    ):
        check(info[key], version, key)
        check(item.findtext(SPARKLE + tag), version, tag)

    dmg = folder / f"OpenScanSnap-{version}.dmg"
    url = f"https://github.com/thomergil/open-scansnap/releases/download/v{version}/{dmg.name}"
    enclosure = item.find("enclosure")
    check(enclosure.get("url"), url, "download URL")
    check(enclosure.get("length"), str(dmg.stat().st_size), "DMG size")
    data = dmg.read_bytes()
    checksum = f"{hashlib.sha256(data).hexdigest()}  {dmg.name}"
    check(dmg.with_suffix(".dmg.sha256").read_text().strip(), checksum, "checksum")
    signature = base64.b64decode(
        enclosure.attrib[SPARKLE + "edSignature"], validate=True
    )
    Ed25519PublicKey.from_public_bytes(base64.b64decode(PUBLIC_KEY)).verify(
        signature, data
    )
    print(f"Verified {dmg.name} and its Sparkle signature")


if __name__ == "__main__":
    verify(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3])
PY
plist="$app/Contents/Info.plist"
.venv/bin/python "$root/verify.py" "$final" "$plist" "$version"
cp "$dmg" "$dmg.sha256" "$final/appcast.xml" dist/
```

## Test on Ventura

On a clean Apple silicon Mac running macOS 13, mount the signed DMG and run
the commands below. The Tart machine from the setup works, with `tart` being
`build/cache/tart-2.43.0/tart.app/Contents/MacOS/tart`. Run
`tart run openscansnap-ventura --no-graphics --dir="release:$final:ro"`.
In a second terminal, run `tart exec -it openscansnap-ventura /bin/bash`
and run the block below in the guest. Stop the machine after the test with
`tart stop openscansnap-ventura` on the host.

```sh
set -eu
sw_vers -productVersion
hdiutil attach "/Volumes/My Shared Files/release/"OpenScanSnap-*.dmg -readonly -nobrowse
guest_app="/Volumes/Open ScanSnap/Open ScanSnap.app"
codesign --verify --deep --strict "$guest_app"
"$guest_app/Contents/Frameworks/sane-prefix/bin/scanimage" -V
"$guest_app/Contents/MacOS/Open ScanSnap" --self-test
hdiutil detach "/Volumes/Open ScanSnap"
```

Require a working scanner executable and a passing searchable PDF self-test.
These checks need no physical scanner.

## Publish and check the public files

Return to the signing shell. Push only to `origin`. Confirm the remote is
`thomergil/open-scansnap`. The latest release supplies Sparkle's update feed.
If interrupted, inspect the remote tag and release before retrying. Never move
a published tag or replace a published DMG.

```sh
git remote get-url origin
test "$(git rev-parse HEAD)" = "$commit"
git push origin main
git tag "v$version" "$commit"
git push origin "refs/tags/v$version"
gh release create "v$version" -R thomergil/open-scansnap --verify-tag --latest \
  --title "Open ScanSnap $version" --notes-file "dist/OpenScanSnap-$version-release-notes.md" \
  "dist/$name" "dist/$name.sha256" dist/appcast.xml
public="$root/public"
mkdir "$public"
url=https://github.com/thomergil/open-scansnap/releases
for file in "$name" "$name.sha256"; do
  curl -fsSL --retry 3 "$url/download/v$version/$file" -o "$public/$file"
done
curl -fsSL --retry 3 "$url/latest/download/appcast.xml" -o "$public/appcast.xml"
cmp "$public/$name" "$dmg"
cmp "$public/appcast.xml" "$final/appcast.xml"
.venv/bin/python "$root/verify.py" "$public" "$plist" "$version"
```

If GitHub still serves the previous appcast, wait for the cache to refresh
and repeat the download checks before updating Homebrew.

## Update Homebrew and the installed app

In a clean checkout of `thomergil/homebrew-tap` on main, pull with
`git pull --ff-only origin main`. Update `version` and `sha256` in
`Casks/open-scansnap.rb` using the verified public checksum. Run
`brew style Casks/open-scansnap.rb`, review the diff, commit only that file
and push main to origin.

On the owner's Mac, ask the running app to quit with
`osascript -e 'tell application "Open ScanSnap" to quit'`. Wait for natural
exit even if a PDF takes a long time. Never force quit. Mount the verified
public DMG read-only. Use `ditto` to stage a fresh copy in a temporary folder
under Applications. Verify it with `codesign --verify --deep --strict` and
`spctl -a -t exec -vv`. Move the previous app aside, put the new app in
`/Applications/Open ScanSnap.app` and open it. Confirm the installed version
and running process. Restore the previous app if startup fails. Detach the
image and remove temporary build and VM files after verification.
