# Release Open ScanSnap for Apple silicon

Publish only with the owner's authorization, on the signing Mac.
`scripts/release-macos.sh` does the work; this file has what a person sets up,
decides and does by hand. The released app has pinned libraries from
Conda-forge, because Homebrew's need the macOS of the Mac they are on.

## Set up the signing Mac

Install Xcode and its command line tools, Homebrew, GitHub CLI and the
[development dependencies](docs/DEVELOPMENT.md#install-macos), with SANE and its
Wi-Fi changes. Put the private samples in `samples/`, which Git ignores: a
release needs their tests. Sign in with `gh auth login`, using an account with
write access to `thomergil/open-scansnap` and `thomergil/homebrew-tap`.

If the checkout is on an external volume and the Mac has other users, run
`diskutil info /Volumes/NAME`. With `Owners: Disabled`, any of them can change
the source and the tools that a release is made with. Turn owners on with
`sudo diskutil enableOwnership /Volumes/NAME`.

Keep all three signing keys outside the repository. Disable shell tracing.
Never paste credentials into logs, release notes or tracked files.

- Install the Developer ID Application certificate and private key in the login
  Keychain. Check `security find-identity -v -p codesigning`. With more than one
  such identity, set `SIGNING_IDENTITY` to that of the notarization team.
- Once per Mac, run `xcrun notarytool store-credentials open-scansnap-notary`.
  Follow its prompts for the same team's App Store Connect API key, key ID
  and issuer. Keep the private .p8 file outside the checkout with mode 0600.
  Releases use only the Keychain profile.
- Restore the original Sparkle EdDSA key to the login Keychain under account
  `open-scansnap`. For a backup file, use Sparkle's
  `bin/generate_keys --account open-scansnap -f /absolute/path/to/backup`.
  Never generate a replacement. Installed apps trust only the public key
  in `packaging/macos/check_release.py`.

micromamba installs the Conda packages. The variables stop Homebrew from
upgrading Tesseract or Python, which the tests use, along the way.

```sh
HOMEBREW_NO_AUTO_UPDATE=1 HOMEBREW_NO_INSTALL_UPGRADE=1 brew install micromamba
```

Tart runs the macOS 13 test machine. Cirrus Labs joined OpenAI in April 2026,
and Tart moved from `cirruslabs/tart` to `openai/tart`. Its Homebrew tap,
`openai/tools`, installs only after `brew trust`. The signed download needs no
such exception. Its signer must still be Cirrus Labs, team `9M2P8L4D89`, as
before the move. The test machine, `macos-13`, is a 33 GB download. It is kept
between releases, in `~/.tart`, so this is needed once per Mac. Never start it:
each test runs on a copy. The last command keeps it out of Time Machine.

```sh
set -eu
tools=build/cache/tart-2.43.0
packaging/macos/fetch.sh \
  https://github.com/openai/tart/releases/download/2.43.0/tart.tar.gz \
  5816bc7d7c292bea1255a0f6a394d3765b07fe776ed899cf8e8de4459a2c1411 "$tools/tart.tar.gz"
tar -xzf "$tools/tart.tar.gz" -C "$tools"
codesign --verify --deep --strict -R '=anchor apple generic and certificate leaf[subject.OU] = "9M2P8L4D89"' "$tools/tart.app"
spctl -a -t exec -vv "$tools/tart.app"
"$tools/tart.app/Contents/MacOS/tart" clone ghcr.io/cirruslabs/macos-ventura-base:latest macos-13
"$tools/tart.app/Contents/MacOS/tart" delete ghcr.io/cirruslabs/macos-ventura-base:latest
tmutil addexclusion ~/.tart
```

## 1. Prepare

1. Update the version in `pyproject.toml` and `openscansnap/__init__.py` and run
   `uv lock`. The tests fail if the three differ.
2. If the changes to SANE are not those of the last release, review them, and
   run `uv run python packaging/macos/sane_source.py stage FOLDER`, with FOLDER a
   new folder. It stops and names the new SHA-256. Put that into `PATCH_SHA256` in
   that file, and the months of the changes into `CHANGED`.
3. Review the diff for private data and commit on main.
4. Write `dist/OpenScanSnap-VERSION-release-notes.md`, with changes and update
   instructions.

## 2. Build

```sh
scripts/release-macos.sh build
```

It exports the commit, builds the libraries, runs every test, builds the app,
signs it with the Developer ID, tests it, and makes the disk image. The Wi-Fi and
USB tests run on the SANE that goes into the app, the sample tests on its
Tesseract. Later steps stop if the disk image is not the one tested here. It names the release's folder, ROOT
below. If it stops, fix the cause, commit, remove the folder and run it again.
Nothing is public yet.

- **A skipped test**: something is missing on this Mac. A release skips none.
- **`Read timed out` from pip**: the build's Python is a new program each time.
  A firewall that asks for each program, such as Little Snitch, can hold its
  connections until someone answers. Stay at the Mac for the build.
- **Tesseract versions**: Homebrew's, which the tests use, is not the one that
  the app gets. Change the app's version and its
  SHA-256 in `packaging/macos/ventura/libraries.sh`.
- **`sane_source.py`**: the changes to SANE are not those that were reviewed. Do
  step 2 of [Prepare](#1-prepare).
- **`licenses.py`**: a wheel has a Rust crate without its license here. Run
  `.venv/bin/python packaging/macos/rust_licenses.py` and commit the new texts.
- **`conda_licenses.py`**: `packaging/macos/licenses/native/` has no notices for
  the version of a native package, or of the headers compiled into it. Run
  `ROOT/prefix/bin/python packaging/macos/native_notices.py ROOT/prefix
  "ROOT/app/dist/Open ScanSnap.app"` and commit the new texts. If the package is
  new and its other licenses cover its native code, add it to `COVERED` in
  `conda_licenses.py` instead.
- **`check_app.py`**: its messages name what is wrong with the app. Never leave
  the check out. Raise a size limit only for something the app needs.

## 3. Notarize and sign the update

```sh
scripts/release-macos.sh notarize ROOT
```

Apple must accept the disk image. Then the script signs the update feed and
checks every file to publish. After an interruption, run it again: it asks Apple
anew only if the image has not been accepted.

## 4. Test on macOS 13

Test on a clean Apple silicon Mac with macOS 13, or in a copy of the Tart machine
from the setup, with `tart` being
`build/cache/tart-2.43.0/tart.app/Contents/MacOS/tart`. Copying takes seconds:
`tart clone macos-13 openscansnap-ventura`. Start it only now, as one started
earlier keeps the image from before notarization:
`tart run openscansnap-ventura --no-graphics --dir="release:ROOT/release:ro"`.
In a second terminal, run `tart exec -it openscansnap-ventura /bin/bash`, and in
it:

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

All must succeed; none needs a scanner. Then `tart stop openscansnap-ventura`
and `tart delete openscansnap-ventura`. Keep `macos-13`.

## 5. Publish

Only the owner decides this. Every installed app offers the update within a day.

```sh
scripts/release-macos.sh publish ROOT
```

It pushes main, uploads the files to a draft release that only maintainers see,
downloads them again, compares them, and only then tags the commit and publishes.
Then it downloads the public files as an installed app would. If GitHub still
serves the previous feed, wait some minutes and run
`scripts/release-macos.sh check-public ROOT`.

If it stops before publishing, look at the draft and the tag on GitHub. Before
running it again, delete the draft (`gh release delete vVERSION`) and a tag that
no public release has (`git push origin :refs/tags/vVERSION`). Never move the tag
of a published release or replace its disk image: make a new version.

## 6. Update Homebrew and clean up

In a clean checkout of `thomergil/homebrew-tap` on main, pull with
`git pull --ff-only origin main`. In `Casks/open-scansnap.rb`, set `version` and
`sha256` to what the last step printed. Run `brew style Casks/open-scansnap.rb`,
review the diff, commit only that file and push main to origin.

Leave the installed app on the owner's Mac alone. The owner updates it with
**Check for updates…**, which tests the update path (owner, 2026-12-23).

Remove ROOT and its line in `~/.conda/environments.txt`. Keep the test machine
`macos-13` for the next release (owner, 2026-12-24).
