# Open ScanSnap: development

Scan from a Fujitsu ScanSnap iX500 over Wi-Fi or USB into an upright,
searchable PDF without ScanSnap Home. For the menu bar app, see the
[README](../README.md). After [installing](#install-macos) and [setting up](#set-up),
run from the repository root.

```sh
uv run open-scansnap scan     # writes ~/Downloads/scan_<date>_<time>.pdf
```

## How it works

The scan settings control which steps run.

1. **SANE** scans both sides of each sheet in color. The `fujitsu` backend
   supports the iX500 and S1500 series over USB. The `vens` branch of
   `sane-backends/` adds Wi-Fi for the iX500.
2. **`openscansnap.sheet`** samples visible edges every 0.7 mm and fits lines
   with Theil–Sen. It uses the tilt and outline to straighten and crop either
   feed orientation. Colored edges count as paper. On the S1500, only the side
   edges show backing, so the crop keeps the full length. It ignores edges with
   scatter over 6 mm (`sheet.EDGE_SCATTER_MM`), and opposite edges closer together than the
   smallest sheet the scanner feeds (`sheet.SMALLEST_SHEET_MM`).
3. **`openscansnap.showthrough`** removes show-through by mirroring and aligning
   the other side. A mark behind a large dark area stays unless that area shows
   around it too. Leptonica’s `pixFindSkew` through ctypes measures text skew on
   the cleaned side, turned upright. After leveling by text, crop to the largest
   upright rectangle inside the image, up to 3 mm per side. A side without text keeps
   the edge-based rotation. `openscansnap.pages` makes storage decisions from
   the cleaned `job.SheetSide`. By default, black-and-white conversion takes ink
   from the raw side and thresholds out faint show-through. Photo mode skips
   show-through removal and text leveling.
4. **`openscansnap.pages`** decides per side:
   - Drop a side with no marks clearly darker than paper, or with only faint
     marks that read better mirrored in Tesseract or cover less than a fifth
     of the side when unreadable. Keep any side with colored ink or a colored fill.
   - In Automatic language mode, use Tesseract for script and py3langid for
     the language of each paragraph. Treat text as Latin unless more reads in
     the other script’s languages than in English. Apply Tesseract’s proposed
     orientation only if more characters read as level lines after turning.
   - Keep color if ink or a fill has a CIELAB chroma of at least 10
     (`sheet.COLORED_CHROMA`; for example, a pen stroke, a stamp, or a pale
     highlighted area); a fill must also differ from the paper’s own tint. Also keep
     color if the page as a whole is colorful (for example, a photo). For mostly
     paper gray or color pages, divide out the paper’s tint and shading.
   - Otherwise use Otsu’s threshold on the scanned or background-normalized
     image, whichever Tesseract reads best. Clear marks touching the paper edge
     within 3 mm of it, such as shadows and dust. Use grayscale if neither
     yields readable text, as with a photo, if the threshold loses words on
     a shaded box (`openscansnap.shading`), or if a picture sits among the text
     (`openscansnap.pictures`). In Black and white mode, draw such boxes with
     a threshold of their own. Store black and white at twice the color and gray
     resolution to keep letter edges smooth.
5. **OCRmyPDF** adds searchable text. Black-and-white pages use lossless CCITT G4.
   Gray and color pages use JPEG: quality 90 in the Photo and As scanned modes,
   75 (libjpeg’s default) in every other mode, whatever is on the page. The
   OCRmyPDF plugin `openscansnap.ocrboxes` lets Tesseract read the words on
   shaded boxes.

If scanning fails mid-batch, the PDF contains completed sides and the app
reports the interruption. If the PDF cannot be written, the app reports where
it kept the sides. Look beside the intended PDF or, if the destination failed,
in the temporary folder.

In a terminal, Ctrl-C asks the menu bar app to finish active scans and PDFs
before quitting. A second interrupt during shutdown forces it to quit.
During a command-line scan, Ctrl-C stops the feeder and saves completed
sides to a PDF. During PDF creation, it keeps the raw sides and reports
their location.
The command exits with status 130 after cancellation.

## Install (macOS)

```sh
brew install autoconf automake autoconf-archive libtool pkgconf libusb \
    jpeg-turbo tesseract poppler python@3.13
```

Our changes to SANE for Wi-Fi are GPL and not in this repository, which is MIT. Each
release has them. Open the disk image of the
[latest release](https://github.com/thomergil/open-scansnap/releases/latest),
then get SANE's source with the changes into `sane-backends/`, which Git ignores,
and build it into `sane-prefix/`:

```sh
python3 packaging/macos/sane_source.py restore "/Volumes/Open ScanSnap/Open ScanSnap.app/Contents/Resources/Licenses/sane-backends/sane-backends-wifi.patch"
packaging/macos/build-sane.sh sane-backends sane-prefix
```

The first command accepts only the changes that this version of the repository
was made with (`PATCH_SHA256` in `sane_source.py`). If it refuses them, check out
the tag of the release. The second fails if SANE did not find libjpeg, which
Wi-Fi needs, or libusb, which USB needs.

Without `sane-prefix/`, the checkout uses Homebrew's SANE (`brew install
sane-backends`). Stock SANE supports USB only. It reads a separate
`usb.d` directory so its debug logs cannot include Wi-Fi credentials.

Install uv with `brew install uv`. `uv run` uses Python 3.13, downloading it
if needed, and installs the `pyproject.toml` dependencies into `.venv` at the
versions in `uv.lock`.
`uv run open-scansnap` starts the CLI. `uv run open-scansnap-app` starts the
menu bar app. [uv](https://docs.astral.sh/uv/)

`uv.lock` alone decides the versions of the Python packages in the app, its
tests and its builds. Commit it together with `pyproject.toml`, which names the
packages without versions (`--raw` keeps uv from adding them). uv installs
wheels only, and some need macOS 15 or later.

- `uv add --raw NAME`: add a dependency of the app.
- `uv add --raw --dev NAME`: add a test tool. Ruff is one: `uv run ruff check .`
  and `uv run ruff format .`
- `uv add --raw --group build NAME`: add a tool that builds the app.
- `uv lock --upgrade-package NAME`: upgrade a package. The next release build
  stops if its [license notices](../RELEASE.md#2-build) must
  be written again.

The macOS 13 build takes Python and some packages from Conda-forge, pinned in
`packaging/macos/ventura/conda-osx-arm64.lock`. `tests/test_pins.py` fails if a
version there differs from `uv.lock`. To change one, use micromamba, with
`PREFIX` a new folder:

```sh
lock=packaging/macos/ventura/conda-osx-arm64.lock
micromamba create -y -p PREFIX -f "$lock"
CONDA_OVERRIDE_OSX=13.0 micromamba install -y -p PREFIX -c conda-forge NAME=VERSION
sed -i '' '/^@EXPLICIT/q' "$lock"
jq -r '"\(.url)#\(.sha256)"' PREFIX/conda-meta/*.json >> "$lock"
```

## Set up

Wi-Fi scanning requires the scanner on your network and this Mac’s HostID
on its allowed list. ScanSnap Home and Open ScanSnap’s **Set up Wi-Fi…**
configure both over USB.

The app searches like ScanSnap Home, computes the same HostID, and follows IP
changes. If the scanner refuses a changed password, the menu offers **Scanner
password…**. The default is the serial’s last four characters.

```sh
uv run open-scansnap setup
```

`setup` uses the only scanner on the network, or of several the one that is set
up with this Mac. For another, or one the search does not find, give its IP
address with `--host`. `--hostid` takes a
decimal or `0x`-prefixed hexadecimal number, and `--password` asks for the
password.
Only your account can read `~/.config/open-scansnap/sane.d/`.

The protocol sends the password in reversible encoding and the HostID in
cleartext. Open ScanSnap and ScanSnap Home accept replies without authenticating
the scanner. Scan on trusted networks only.

## Scan

Quit ScanSnap Home, including its menu bar item, to release the scanner.
Load the feeder and run the scan.

```sh
uv run open-scansnap -v scan
```

`-v` reports each side’s result. `--out-dir` chooses the output folder.
`--mode`, `--quality`, and `--language` override settings for this scan.

## The app

`scripts/build-macos.sh` builds the app to try it on this Mac:
`dist/OpenScanSnap-development.dmg`. It needs this Mac’s macOS or later, as
Homebrew’s libraries do. It signs with the login Keychain’s Developer ID if
available, or ad-hoc, and never publishes. [RELEASE.md](../RELEASE.md) makes the
app for macOS 13 or later that is published. Both use
`packaging/macos/package.sh`.

Press the scanner’s Scan button or use **Scan** in the menu. PDF creation
runs in the background while the next sheets scan.

The review window opens after PDF creation when enabled. It lists all sides,
including dropped blanks, and their storage modes. **Store as** applies to
selected sides. **Update PDF** reuses saved pages and previews for the
selected modes, rebuilds damaged previews from the raw scan, and replaces
the PDF in place. The app keeps the
latest scan losslessly in `~/Library/Application Support/open-scansnap/review`
until it keeps the next scan. If you delete, move or rename its PDF, the app
removes the scan within about a minute while it is idle, or on the next scan or
app launch (`openscansnap/review.py`).

## USB and Wi-Fi

USB takes priority when connected. The menu bar S shows a plug for USB or a
Wi-Fi mark for an active Wi-Fi scanner.

With USB connected and the scanner’s Wi-Fi switch on, the menu shows the
configured network. **Set up Wi-Fi…** lists visible 2.4 GHz networks.
Select one and enter its password to join it and allow this Mac to scan.
Only allowed computers can scan over Wi-Fi. Phones use the scanner’s
password. You can also join using the WPS buttons on scanner and router.

The model and firmware menu item opens PFU’s ScanSnap downloads. ⚠ indicates
newer firmware. Use ScanSnap Home to update it.

## Settings

The menu writes `~/.config/open-scansnap/config.toml`. Defaults are in
`openscansnap/defaults.toml`.

- **Scan mode** — Automatic chooses black and white, gray, or color per page:
  the smallest that keeps the page's color, words and pictures.
  Fixed modes are Black and white document, Gray document, and Color document.
  Photo keeps color and skips blank-page removal, show-through removal, and
  cleanup. As scanned keeps the original image uncropped and unturned.
- **Quality** — Draft, Standard, and High store gray/color at 150, 200, and
  300 dpi, respectively. Black and white uses twice those resolutions.
- **Processing** — Straighten and crop to the sheet, Turn pages upright,
  Remove blank pages, Clean up creases and shadows, and Make searchable are
  on by default. Show-through removal defaults to gray and color pages.
  You can apply it to all pages or keep show-through. Text language defaults
  to Automatic.
- **Open this window after each scan** — Review window checkbox, on by default.
- The menu also sets the scans folder, **Show window when paper is loaded**,
  and **Debug mode**. Debug keeps raw sides in `~/Library/Logs/open-scansnap/raw`.

The app bundles Tesseract data for common document languages, listed in
`packaging/macos/languages.txt`. For a checkout, install the data of all
languages with `brew install tesseract-lang`. The app reports missing data before scanning moves any paper.

## Limits

Only the iX500 and, over USB, the S1500M have been tested. The iX500 sends 300 dpi color JPEG over Wi-Fi, so
scans use that resolution. Each side must fit in one 16 MB transfer.

## Tests

```sh
uv run pytest                              # everything, about 80 s on 16 cores;
                                           # minutes more with private samples
uv run pytest tests/test_files.py          # one module
uv run pytest -k show_through              # the tests with this in their names
```

pytest-xdist runs the tests in parallel, except those that use the fake scanner:
they run one after another because it needs the iX500's own ports. `uv run`
installs the test tools.

`tests/fake_ix500.py` emulates Wi-Fi firmware on localhost for SANE tests
without hardware. Tests report missing prerequisites and skip. Wi-Fi tests
need SANE built into `sane-prefix/`. Page and PDF tests need Tesseract and
`pdftotext` (poppler).

### Testing event order

Use [Hypothesis](https://hypothesis.readthedocs.io/) to vary the order of
events on the real code. See the feeder tests in `test_monitor.py` and the
restart test in `test_review.py`. Keep a failing sequence as an `@example`
or an ordinary regression test. To repeat the same Hypothesis examples with the same
code and dependencies, run `CI=1 uv run pytest`.

[Alloy](https://alloytools.org/) checks a model of a design or of several
threads up to a chosen number of steps. Keep the model in the issue and
reproduce any failure in Python. To run the models in
[#17](https://github.com/thomergil/open-scansnap/issues/17) and
[#20](https://github.com/thomergil/open-scansnap/issues/20), save each as
a separate `.als` file. With Java 17 or later and the Alloy 6.2.0 distribution
from Maven Central, run this once per model in a fresh output directory.

```sh
java -jar org.alloytools.alloy.dist-6.2.0.jar exec -o out -c '*' -t text MODEL.als
```

A `run` should find an example (SAT). For a `check`, SAT means a counterexample
and UNSAT means none within the bounds.

## Credits

See the protocol and software credits in the [README](../README.md#credits).

## License

Open ScanSnap uses the MIT license. Other components keep their licenses.
SANE is GPL-2.0-or-later with an exception allowing callers under any license.
The Wi-Fi changes in `sane-backends/` are GPL. libusb and img2pdf are LGPL.
OCRmyPDF and pikepdf are MPL-2.0. [LICENSE](../LICENSE)
