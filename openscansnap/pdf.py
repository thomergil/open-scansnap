"""Assemble prepared pages into one upright, searchable PDF."""

import tempfile
from pathlib import Path

import img2pdf
import ocrmypdf

from . import ocrboxes
from .options import Options, ScanMode
from .pages import Mode, Page

# For color and gray pages in every scan mode but NON_DOCUMENT_MODES, whatever
# is on the page: the default of libjpeg and Pillow. Tesseract reads as much
# text as at quality 90, from files about 40% smaller.
DOCUMENT_JPEG_QUALITY = 75
# Photo and As scanned pages are not treated as documents, whatever is on them.
# They get a higher quality because JPEG artifacts show most in smooth tones.
NON_DOCUMENT_JPEG_QUALITY = 90
NON_DOCUMENT_MODES = {ScanMode.PHOTO, ScanMode.AS_SCANNED}
LINEART_COMPRESSION = "group4"  # CCITT, lossless; img2pdf embeds it as is


def page_suffix(mode: Mode) -> str:
    return ".tif" if mode == Mode.LINEART else ".jpg"


def save_page(page: Page, directory: Path, number: int, options: Options) -> Path:
    """Save a page in the format the PDF embeds, and return its path.

    The file suffix depends on page.mode, a JPEG's quality on options.mode.
    """
    dpi = (page.dpi, page.dpi)
    path = directory / f"{number:04d}{page_suffix(page.mode)}"
    if page.mode == Mode.LINEART:
        page.image.save(path, compression=LINEART_COMPRESSION, dpi=dpi)
    else:
        quality = (
            NON_DOCUMENT_JPEG_QUALITY
            if options.mode in NON_DOCUMENT_MODES
            else DOCUMENT_JPEG_QUALITY
        )
        # optimize fits the Huffman tables to the page: a smaller file, no loss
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
            plugins=[ocrboxes.__name__],
            output_type="pdf",
            optimize=1,  # lossless; 2 and 3 would compress the JPEGs again
            progress_bar=False,
        )
