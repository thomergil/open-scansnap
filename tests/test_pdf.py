"""How pages are saved for the PDF."""

import io
import itertools
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from PIL import Image

from openscansnap import config, pdf
from openscansnap.options import ScanMode
from openscansnap.pages import Mode, Page


def jpeg(image: Image.Image, quality: int) -> io.BytesIO:
    """image as a JPEG at this quality, with libjpeg's standard Huffman tables."""
    file = io.BytesIO()
    image.save(file, "JPEG", quality=quality)
    return file


class SavePageTest(unittest.TestCase):
    def test_scan_mode_sets_jpeg_quality_and_huffman_tables_fit_the_page(self):
        noise = Image.effect_noise((64, 64), 50)
        sides = {Mode.GRAY: noise, Mode.COLOR: noise.convert("RGB")}
        for (stored, image), mode in itertools.product(sides.items(), ScanMode):
            page = Page(image=image, dpi=200, mode=stored, method="", readable_words=0)
            quality = 90 if mode in (ScanMode.PHOTO, ScanMode.AS_SCANNED) else 75
            options = replace(config.default_options(), mode=mode)
            standard = jpeg(image, quality)
            with (
                self.subTest(mode=str(mode), page=str(stored)),
                tempfile.TemporaryDirectory() as tmp,
            ):
                path = pdf.save_page(page, Path(tmp), 1, options)
                with Image.open(path) as saved, Image.open(standard) as expected:
                    self.assertEqual(saved.quantization, expected.quantization)
                self.assertLess(path.stat().st_size, len(standard.getvalue()))


if __name__ == "__main__":
    unittest.main()
