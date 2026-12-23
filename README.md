<p align="center"><img src="docs/images/icon.png" width="128" alt=""></p>

# Open ScanSnap

Scan from a ScanSnap on your Mac over Wi-Fi or USB without ScanSnap Home.

<a href="https://www.buymeacoffee.com/thomer"><img src="https://cdn.buymeacoffee.com/buttons/v2/default-yellow.png" alt="Buy me a coffee" width="170"></a>

<p><img src="docs/images/menu-bar.png" width="804" alt="Open ScanSnap menu bar icon and menu, showing Processing and Show-through options"></p>

## Features

- Create one searchable PDF per batch in the background while the next sheets scan.
- Crop and turn pages upright, deskew by text, drop blank sides, and keep color where present. Store text pages in black and white, or in gray where that would lose words or a picture.
- By default, remove show-through from gray and color pages and clean up
  fold shadows. Black-and-white conversion drops faint show-through.
- Detect each page’s language among 36 bundled languages.
- After scanning, store any page in black and white, gray, color, or photo mode, or leave it out. Update the PDF in place.
- Scan over Wi-Fi or USB. Set up the scanner’s Wi-Fi over USB.

## Install

Requires Apple silicon and macOS 13 or later. Only one app can use the scanner at a time. ScanSnap Home holds it while running.

1. **Quit ScanSnap Home** from its menu bar icon and close its window. It
   starts again at login, so quit it again after restarting until you uninstall it.
2. **Install Open ScanSnap** from the
   [latest release](https://github.com/thomergil/open-scansnap/releases/latest)
   or with Homebrew. Homebrew asks before loading a cask from a tap.

   ```sh
   brew tap thomergil/tap
   brew trust --cask thomergil/tap/open-scansnap
   brew install --cask thomergil/tap/open-scansnap
   ```

   The app finds a scanner already on your Wi-Fi network. To connect a new
   one, plug it in by USB and choose **Set up Wi-Fi…**.
3. **Scan** a few batches and check the results.
4. **Uninstall ScanSnap Home** once you’re satisfied, so it stops opening at
   login and reserving the scanner. Move it from Applications to the Trash,
   then run **Applications ▸ ScanSnap Online Update ▸ Sub ▸ AOUUninstaller**.
   Download it again from PFU for firmware updates.

## Supported scanners

| Scanner | Wi-Fi | USB |
|---|---|---|
| ScanSnap iX500 | ✅ confirmed | ✅ confirmed |
| ScanSnap iX1600 | ❓ | ❓ |
| ScanSnap iX1500 | ❓ | ❓ |
| ScanSnap iX1300 | ❓ | ❓ |
| ScanSnap iX100 | ❓ | ❓ |
| ScanSnap S1500 | no Wi-Fi | ❓ |
| ScanSnap S1500M | no Wi-Fi | ✅ tested with Homebrew SANE |

SANE’s fujitsu backend supports all listed models over USB, so they are likely to work. The Wi-Fi protocol is known only for the iX500.

For any unconfirmed model or another ScanSnap, report the model, connection type, and result. [Report a scanner](https://github.com/thomergil/open-scansnap/issues/new?title=Scanner%20report:%20)

## FAQ

**Another app is using the scanner.** Quit ScanSnap Home from its menu bar icon.

**A page looks wrong or is missing.** Choose **Review last scan…**, set **Store as** for the page, then choose **Update PDF**. To open review automatically, enable **Show review after each scan**.

**Where does the app keep the last scan?** `~/Library/Application Support/open-scansnap/review` holds the original sides, about 7 MB each, until the next scan. Only your account can read it.

**Characters or words are missing.** Choose **Processing ▸ Show-through ▸ Keep**. Include the scan in your report if you can share it. [Report a problem](https://github.com/thomergil/open-scansnap/issues/new)

**The app cannot find the scanner.** Open the iX500’s paper chute to turn it on. Allow Open ScanSnap in **System Settings ▸ Privacy & Security ▸ Local Network**.

**How do I update firmware?** Use ScanSnap Home. A failed update can leave the scanner unusable. Open ScanSnap shows ⚠ in the menu when newer firmware exists.

## For developers

Architecture, build instructions, and CLI usage. [Development guide](docs/DEVELOPMENT.md)

## License

Open ScanSnap uses the MIT license. Bundled components keep their own licenses, included in `Open ScanSnap.app/Contents/Resources/Licenses`. [LICENSE](LICENSE)

## Credits

Bram Heerink’s project first reverse-engineered the scanner’s Wi-Fi protocol. [bramheerink/scansnap](https://github.com/bramheerink/scansnap)

The app bundles this free software. Its `Contents/Resources/Licenses/NOTICE.md`
lists every part with its license.

- **Scanning** — [SANE](https://gitlab.com/sane-project/backends)
  (`sane-backends`, GPL-2.0-or-later with the SANE exception) and libusb.
  Open ScanSnap adds ScanSnap Wi-Fi support to SANE’s fujitsu backend.
- **Text recognition** — [Tesseract](https://github.com/tesseract-ocr/tesseract)
  with [tessdata_fast](https://github.com/tesseract-ocr/tessdata_fast),
  [Leptonica](http://www.leptonica.org/) for measuring text skew and finding pictures,
  [OCRmyPDF](https://github.com/ocrmypdf/OCRmyPDF), and
  [py3langid](https://github.com/adbar/py3langid).
- **Images and PDFs** — [Pillow](https://python-pillow.org/),
  [NumPy](https://numpy.org/), [SciPy](https://scipy.org/),
  [scikit-image](https://scikit-image.org/),
  [img2pdf](https://gitlab.mister-muffin.de/josch/img2pdf),
  [pikepdf](https://github.com/pikepdf/pikepdf) with QPDF,
  [pypdfium2](https://github.com/pypdfium2-team/pypdfium2) with PDFium,
  fpdf2, fontTools, uharfbuzz with HarfBuzz, pdfminer.six, imageio, tifffile,
  libjpeg-turbo, libpng, libtiff, giflib, WebP, and OpenJPEG.
- **App** — [Python](https://www.python.org/),
  [PyObjC](https://github.com/ronaldoussoren/pyobjc),
  [Sparkle](https://sparkle-project.org/) for updates,
  [PyInstaller](https://pyinstaller.org/) for bundling, psutil, tomli-w,
  OpenBLAS, OpenSSL, FreeType, Little CMS, the GCC and LLVM runtimes, and the
  compression libraries xz and zstd.
- **Python dependencies** — annotated-types, attrs, cffi, charset-normalizer,
  cryptography, jsonschema, jsonschema-specifications, lazy-loader, lxml
  with libxml2, libxslt and libiconv, markdown-it-py, mdurl, networkx, packaging, pluggy, pycparser, pydantic,
  pydantic-core, Pygments, referencing, rich, rpds-py, typing-extensions,
  and typing-inspection.

ScanSnap and ScanSnap Home are trademarks of PFU Limited, a Ricoh company. Open ScanSnap is not affiliated with or endorsed by PFU or Ricoh. Mac and macOS are trademarks of Apple Inc.

<a href="https://www.buymeacoffee.com/thomer"><img src="https://cdn.buymeacoffee.com/buttons/v2/default-yellow.png" alt="Buy me a coffee" width="170"></a>
