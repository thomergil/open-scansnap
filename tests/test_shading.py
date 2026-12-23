"""The shaded boxes found on a page, and the thresholds of their print."""

import unittest

import numpy as np
from PIL import Image, ImageDraw

from openscansnap import shading

DPI = 300
PAPER, BLACK = 250, 20
# a box's area leaves out its soft edge
EDGE_PX = 4 * DPI // shading.SHADE_DPI


def page_with(*shapes) -> shading.Shading:
    """A noisy sheet with rectangles (box, gray) drawn on it in order."""
    image = Image.new("L", (1700, 1300), PAPER)
    draw = ImageDraw.Draw(image)
    for box, gray in shapes:
        draw.rectangle(box, fill=gray)
    noise = np.random.default_rng(0).normal(0, 6, (image.height, image.width))
    gray = np.clip(np.asarray(image) + noise, 0, 255).astype(np.uint8)
    return shading.Shading(gray, DPI)


def strokes(left: int, top: int, gray: int) -> list:
    """Upright strokes as wide and high as those of 12 point print."""
    return [((x, top, x + 6, top + 40), gray) for x in range(left, left + 400, 25)]


class FindBoxesTest(unittest.TestCase):
    def test_a_box_and_the_level_between_its_shade_and_its_print(self):
        for shade, ink in ((200, BLACK), (120, BLACK), (120, PAPER), (60, PAPER)):
            with self.subTest(shade=shade, ink=ink):
                page = page_with(
                    ((300, 400, 1300, 550), shade), *strokes(400, 450, ink)
                )
                (box,) = page.boxes
                rows, cols = box.area
                for found, drawn in zip(
                    (rows.start, rows.stop, cols.start, cols.stop),
                    (400, 551, 300, 1301),
                    strict=True,
                ):
                    self.assertAlmostEqual(found, drawn, delta=EDGE_PX)
                (cut,) = box.cuts
                level = cut.at_most
                self.assertGreater(level, min(shade, ink) + 10)
                self.assertLess(level, max(shade, ink) - 10)

    def test_adjoining_boxes_of_two_shades_are_two_boxes(self):
        page = page_with(
            ((300, 400, 1300, 500), 120),
            ((300, 500, 1300, 600), 200),
            *strokes(400, 430, PAPER),
            *strokes(400, 530, BLACK),
        )
        self.assertEqual(len(page.boxes), 2)

    def test_a_box_on_most_of_the_page_is_found(self):
        page = page_with(((100, 100, 1600, 1200), 120), *strokes(400, 450, BLACK))
        self.assertEqual(len(page.boxes), 1)

    def test_a_pale_box_larger_than_the_bare_paper_is_found(self):
        # beside enough black that Otsu's threshold is darker than the box
        page = page_with(
            ((100, 100, 1600, 250), BLACK),
            ((100, 400, 1600, 1250), 200),
            *strokes(400, 600, PAPER),
        )
        self.assertEqual(len([box for box in page.boxes if box.cuts]), 1)

    def test_a_box_with_white_fields_in_it_is_found(self):
        fields = [((900, y, 1550, y + 170), PAPER) for y in range(320, 1100, 200)]
        page = page_with(
            ((100, 300, 1600, 1150), 120), *fields, *strokes(200, 400, BLACK)
        )
        (box,) = page.boxes
        self.assertEqual(len(box.cuts), 1)  # the fields are not light print
        self.assertFalse(box.inside[100:150, 900:1300].any())

    def test_letters_too_large_to_be_evened_out_are_print(self):
        page = page_with(
            ((200, 200, 1500, 700), 110),
            *(((x, 300, x + 70, 600), BLACK) for x in range(400, 1300, 150)),
        )
        (box,) = [box for box in page.boxes if box.cuts]
        self.assertTrue(box.inside[150:350, 210:260].all())

    def test_touching_boxes_leave_no_gap_between_them(self):
        page = page_with(
            ((300, 400, 1300, 600), 120),
            ((800, 400, 1300, 600), 190),
            *strokes(600, 450, BLACK),
        )
        inside = np.zeros(page.gray.shape, dtype=bool)
        for box in page.boxes:
            inside[box.area] |= box.inside
        self.assertTrue(inside[450:550, 400:1200].all())

    def test_dark_and_light_print_are_drawn_apart_and_together(self):
        page = page_with(
            ((300, 400, 1300, 600), 150),
            *strokes(400, 430, BLACK),
            *strokes(400, 530, PAPER),
        )
        (box,) = page.boxes
        dark, light, both = box.cuts
        self.assertEqual(both, shading.Cut(dark.at_most, light.at_most))
        ink = both.ink(page.smooth)
        self.assertGreater(ink[440:460, 402:405].mean(), 0.9)  # a dark stroke
        self.assertGreater(ink[540:560, 402:405].mean(), 0.9)  # a light one
        self.assertLess(ink[440:560, 1000:1200].mean(), 0.01)  # the shade

    def test_a_box_without_print_has_no_cuts(self):
        (box,) = page_with(((300, 400, 1300, 550), 120)).boxes
        self.assertEqual(box.cuts, ())

    def test_a_shade_around_a_box_is_no_box_itself(self):
        # it does not fill the rectangle around it, though all of that is shaded
        page = page_with(
            ((300, 200, 1300, 900), 200),
            ((500, 400, 1300, 900), 120),
            *strokes(700, 600, BLACK),
        )
        (box,) = page.boxes
        self.assertAlmostEqual(box.area[1].start, 500, delta=EDGE_PX)

    def test_no_box_without_a_shaded_rectangle(self):
        cases = {
            "plain print": strokes(400, 450, BLACK),
            # its ink darkens the paper's median between the letters a little
            "a group of letters": [((300, 400, 1300, 550), PAPER - 16)]
            + strokes(400, 450, BLACK),
            # lines as dense as small bold print: more ink than paper where
            # they are, paper between them
            "a clump of small print": [
                ((300, y, 700, y + 10), BLACK) for y in range(400, 576, 22)
            ],
        }
        for name, shapes in cases.items():
            with self.subTest(name):
                self.assertEqual(page_with(*shapes).boxes, [])


if __name__ == "__main__":
    unittest.main()
