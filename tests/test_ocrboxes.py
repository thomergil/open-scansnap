"""The page OCRmyPDF's plugin hands to Tesseract."""

import shutil
import unittest
from types import SimpleNamespace

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from test_pages import BOX, DPI, page_with_box, text_page

from openscansnap import ocrboxes, pages

PAGE = SimpleNamespace(options=SimpleNamespace(languages=["eng"]))


def redrawn(image: Image.Image) -> Image.Image | None:
    image.info["dpi"] = (DPI, DPI)
    return ocrboxes.filter_ocr_image(PAGE, image)


@unittest.skipUnless(shutil.which(pages.TESSERACT), "needs Tesseract")
class FilterOcrImageTest(unittest.TestCase):
    def test_a_box_that_loses_words_is_redrawn_black_on_white(self):
        image = page_with_box(110)
        result = redrawn(image)
        self.assertEqual(result.size, image.size)
        self.assertEqual(result.info["dpi"], (DPI, DPI))
        self.assertGreater(np.median(np.asarray(result.crop(BOX))), 250)

    def test_short_words_in_light_print_are_redrawn_black_on_white(self):
        page = text_page()
        draw = ImageDraw.Draw(page)
        draw.rectangle((300, 1900, 900, 2000), fill=(60,) * 3)
        font = ImageFont.load_default(size=40)
        draw.text((330, 1925), "Total", fill="white", font=font)
        for mode in ("L", "1"):
            with self.subTest(mode=mode):
                box = redrawn(page.convert(mode)).crop((310, 1910, 890, 1990))
                self.assertGreater(np.median(np.asarray(box)), 250)

    def test_a_box_one_line_high_is_found_at_every_resolution(self):
        page = text_page()
        draw = ImageDraw.Draw(page)
        draw.rectangle((300, 1900, 900, 1960), fill=(110,) * 3)
        font = ImageFont.load_default(size=40)
        draw.text((330, 1905), "Total", fill="black", font=font)
        for dpi in (150, 200, 300, 400, 600):
            with self.subTest(dpi=dpi):
                size = (page.width * dpi // DPI, page.height * dpi // DPI)
                image = page.resize(size)
                image.info["dpi"] = (dpi, dpi)
                result = ocrboxes.filter_ocr_image(PAGE, image)
                self.assertEqual(result.size, size)
                box = [side * dpi // DPI for side in (320, 1915, 880, 1945)]
                self.assertGreater(np.median(np.asarray(result.crop(box))), 250)

    def test_other_pages_are_read_as_they_are(self):
        shaded = Image.new("L", (1700, 1300), 255)
        ImageDraw.Draw(shaded).rectangle((300, 300, 1300, 500), fill=200)
        cases = {
            "print": text_page(),
            "black and white": text_page().convert("1"),
            "one tone": Image.new("L", (1700, 1300), 255),
            "a box without print": shaded,
        }
        for name, image in cases.items():
            with self.subTest(name):
                self.assertIsNone(redrawn(image))


if __name__ == "__main__":
    unittest.main()
