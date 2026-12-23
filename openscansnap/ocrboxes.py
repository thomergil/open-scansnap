"""An OCRmyPDF plugin that lets Tesseract read the words on shaded boxes.

Tesseract separates a page's print with one threshold, and loses words on
shaded boxes, as black and white does; its other thresholding methods lose as
many (measured, 2026-12-23). It also misses short words in light print, on
black and white pages too. It gets the page with those boxes redrawn, black on
white. The PDF still shows the page itself.
"""

import numpy as np
from ocrmypdf import hookimpl
from PIL import Image

from . import pages, shading, sheet
from .options import LANGUAGE_SEPARATOR

# Pages of twice this resolution or more are measured shrunk to about it: the
# scanner sends no more, and OCRmyPDF reads a page per processor core at once.
MEASURED_DPI = 300


@hookimpl
def filter_ocr_image(page, image: Image.Image) -> Image.Image | None:
    """The image Tesseract reads; None leaves it as it is."""
    page_dpi = image.info["dpi"]
    gray = image.convert("L")
    factor = max(1, round(page_dpi[0]) // MEASURED_DPI)
    small = gray.reduce(factor)
    measured = shading.Shading(np.asarray(small), round(page_dpi[0] / factor))
    language = LANGUAGE_SEPARATOR.join(page.options.languages)
    lost = pages.lost_boxes(
        pages.binarized(small), measured, language, reads_light=False
    )
    if not lost:
        return None
    redrawn = np.array(gray)
    for box, cut in lost:
        area, ink, inside = pages.draw_box(box, cut, measured, factor, redrawn.shape)
        ink = pages.dark_on_light(ink, inside)
        redrawn[area][inside] = np.where(ink, 0, sheet.WHITE)[inside]
    result = Image.fromarray(redrawn)
    result.info["dpi"] = page_dpi
    return result
