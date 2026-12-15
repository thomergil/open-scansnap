"""Assemble prepared pages into one upright, searchable PDF."""

import tempfile
from pathlib import Path

import img2pdf
import ocrmypdf

from .options import Options, ScanMode
from .pages import Mode, Page

# Color and gray pages of documents are stored as JPEG at libjpeg's own
# default quality (the IJG's, also Pillow's).
DOCUMENT_JPEG_QUALITY = 75
# Pages kept as pictures are stored at a higher quality, where JPEG's
# artifacts would show in smooth tones.
PICTURE_JPEG_QUALITY = 90
PICTURE_MODES = {ScanMode.PHOTO, ScanMode.AS_SCANNED}
LINEART_COMPRESSION = "group4"  # CCITT, lossless; img2pdf embeds it as is


def page_suffix(mode: Mode) -> str:
    return ".tif" if mode == Mode.LINEART else ".jpg"


def save_page(page: Page, directory: Path, number: int, scan_mode: ScanMode) -> Path:
    """Save a page in the format the PDF embeds, and return its path.

    The file suffix depends on the page's mode; a JPEG's quality on the scan
    mode it was stored in.
    """
    dpi = (page.dpi, page.dpi)
    path = directory / f"{number:04d}{page_suffix(page.mode)}"
    if page.mode == Mode.LINEART:
        page.image.save(path, compression=LINEART_COMPRESSION, dpi=dpi)
    else:
        quality = (
            PICTURE_JPEG_QUALITY
            if scan_mode in PICTURE_MODES
            else DOCUMENT_JPEG_QUALITY
        )
        # optimize: Huffman tables fitted to the page, smaller and lossless
        page.image.save(path, quality=quality, optimize=True, dpi=dpi)
    return path


def write(pages: list[Path], path: Path, options: Options) -> None:
    """Write the saved pages to path, in order, each sized by its own
    resolution; when options ask, with OCRmyPDF's text layer."""
    images = img2pdf.convert([str(page) for page in pages])
    if not options.searchable:
        path.write_bytes(images)
        return
    with tempfile.TemporaryDirectory() as tmp:
        assembled = Path(tmp) / "assembled.pdf"
        assembled.write_bytes(images)
        ocrmypdf.ocr(
            assembled,
            path,
            language=options.languages,
            output_type="pdf",
            optimize=1,
            progress_bar=False,
        )
