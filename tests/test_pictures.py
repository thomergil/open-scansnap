"""The pictures found on a page, apart from its solid and patterned areas."""

import unittest

import numpy as np
from PIL import Image
from test_shading import BLACK, PAPER, page_with, strokes

from openscansnap import bundle, pictures, shading

DPI = 300


def tones(size: int) -> np.ndarray:
    """A square of soft blots of every tone."""
    noise = np.random.default_rng(0).integers(0, 255, (size // 70, size // 70))
    small = Image.fromarray(noise.astype(np.uint8))
    return np.asarray(small.resize((size, size), Image.Resampling.BICUBIC))


def dithered(gray: np.ndarray) -> np.ndarray:
    """gray in black and white dots, as a printer makes it."""
    image = Image.fromarray(gray).resize([n // 2 for n in gray.shape[::-1]])
    dots = image.convert("1").resize(gray.shape[::-1], Image.Resampling.NEAREST)
    return np.asarray(dots.convert("L"))


def with_area(area: np.ndarray) -> shading.Shading:
    """A page of print with area on it."""
    gray = page_with(*strokes(400, 100, BLACK)).gray.copy()
    gray[300 : 300 + area.shape[0], 300 : 300 + area.shape[1]] = area
    return shading.Shading(gray, DPI)


@unittest.skipUnless(bundle.leptonica(), "needs Leptonica")
class HasPictureTest(unittest.TestCase):
    def test_a_picture_of_many_tones_is_found(self):
        for name, area in (("smooth", tones(700)), ("dots", dithered(tones(700)))):
            with self.subTest(name):
                self.assertTrue(pictures.has_picture(with_area(area)))

    def test_what_black_and_white_keeps_is_no_picture(self):
        code = np.random.default_rng(0).integers(0, 2, (70, 70)) * (PAPER - BLACK)
        cases = {
            "a solid area": np.full((700, 700), BLACK),
            "a code": np.kron(code + BLACK, np.ones((10, 10))),
            "one shade beside black": np.hstack(
                [
                    np.full((700, w), g)
                    for w, g in ((700, BLACK), (100, PAPER), (400, 130))
                ]
            ),
            "a small picture": tones(280),  # 24 mm square
        }
        for name, area in cases.items():
            with self.subTest(name):
                page = with_area(area.astype(np.uint8))
                self.assertFalse(pictures.has_picture(page))

    def test_an_even_page_has_none(self):
        for level in (0, 255):
            with self.subTest(level=level):
                page = shading.Shading(np.full((1300, 1700), level, np.uint8), DPI)
                self.assertEqual(pictures.middle_shares(page), [])


if __name__ == "__main__":
    unittest.main()
