"""Find the shaded boxes on a page: areas printed in one shade of gray, such
as a table's heading.

A page's single threshold draws a box darker than it solid black, and the
dark print on it disappears; it draws a lighter box white, and white print on
it disappears. Thresholds of the box's own, halfway between its shade and its
darker or lighter print, show whether that happened: pages.py compares what
Tesseract reads. Drawing with them loses words too, only fewer: on made-up
pages in other fonts and dot patterns 159 of 288 boxes stayed readable,
against 119 by the page's threshold (2026-12-23). So Automatic stores such a
page in gray; black and white, when chosen, and the image Tesseract reads for
the PDF's text (ocrboxes.py) draw the boxes that lose words with them.

The shade under the print is the median of the pixels around it, which print
does not change while it covers less than half of them. Areas of one shade
are separated where the shade changes, by a watershed of its gradient
(scikit-image).
"""

import functools
from dataclasses import dataclass

import numpy as np
from PIL import Image
from scipy import ndimage
from skimage.filters import rank
from skimage.measure import regionprops
from skimage.segmentation import watershed

from . import sheet

# The limits below were varied over 98 scanned sides (2026-12-23). "Holds from a
# to b": in that range, the same sides lose words on a box.

# Printers make gray from dots, 85 to 150 rows to the inch (0.17-0.3 mm).
# Smoothing on this scale evens them out and leaves letters readable. On
# the test sheet, 0.07 to 0.13 mm recovered every box (2026-12-23).
DOT_SMOOTHING_MM = 0.1
# The shade is measured across this much of the page: more than the lines of
# large print are wide, less than a table's row is high.
SHADE_MM = 3.8
# The shade is measured on a copy shrunk to about this resolution: for speed,
# and so that the limits in its pixels hold at every resolution.
SHADE_DPI = 75
# The shade is even where it changes by at most this many gray levels from
# one pixel of the shrunken copy to the next. Holds from 1 to 2.5.
EVEN_LEVELS = 1.5
# A box is at least this share darker than the paper. Measured (2026-12-23,
# iX500): boxes printed 12% gray and darker 0.14 and up; groups of letters,
# whose ink darkens the median a little, mostly 0.11 at most. Holds from 0.1
# to 0.14.
SHADED = 0.12
# The paper is as light as this percentile of the page's shades. Holds from 80
# to 95.
PAPER_PERCENTILE = 90
# A box's soft edge against paper, in pixels of the shrunken copy, is left out.
# Holds from 1; with 3, one side more loses words.
SOFT_EDGE = 2
# A box, with the white fields and other boxes inside it, fills at least this
# share of the rectangle around it. With 0.7, one side
# more loses words; with 0.9, one fewer.
RECTANGULAR = 0.8
# At least this share of a box is darker than the paper, by half of SHADED:
# the shade reaches between the print. Measured (2026-12-23, iX500): boxes
# 0.83 and up; print dense enough to darken the median 0.71 at most. Holds from
# 0.72 to 0.9.
FILLED = 0.77
# Print differs from the shade by more than this many times the shade's own
# noise, on at least this share of the box. PRINT_SIGMAS holds from 3; with 6, one
# side more loses words. PRINT_SHARE holds from 0.001 to 0.004.
PRINT_SIGMAS = 4.0
PRINT_SHARE = 0.002


@dataclass(frozen=True)
class Cut:
    """The gray levels that are print: at or below at_most, or above above."""

    at_most: float
    above: float = np.inf

    def ink(self, smooth: np.ndarray) -> np.ndarray:
        return (smooth <= self.at_most) | (smooth > self.above)


@dataclass(frozen=True, eq=False)
class Box:
    """An area printed in one shade of gray, white fields in it aside."""

    area: tuple[slice, slice]  # the rows and columns around it
    # its pixels in them: not its white fields, nor its soft edge
    inside: np.ndarray
    # The ways to draw its print, by the levels halfway between its shade and
    # its darker print, its lighter print, or both; none without print.
    cuts: tuple[Cut, ...]


class Shading:
    """The shades of a page (gray levels, 0 to 255), and the shaded boxes on it;
    each is worked out once, when first asked for."""

    def __init__(self, gray: np.ndarray, dpi: int):
        self.gray = gray
        self.dpi = dpi
        self.shrink = max(1, round(dpi / SHADE_DPI))

    @functools.cached_property
    def smooth(self) -> np.ndarray:
        """The page with the dots of printed shades evened out."""
        sigma = DOT_SMOOTHING_MM / sheet.MM_PER_INCH * self.dpi
        return ndimage.gaussian_filter(self.gray.astype(np.float32), sigma)

    @functools.cached_property
    def _shade(self) -> tuple[np.ndarray, np.ndarray]:
        """The shade under the page's print, on a copy shrunk self.shrink times;
        and the areas of one shade, numbered from 1, 0 between them."""
        smooth = Image.fromarray(self.smooth.round().astype(np.uint8))
        window = sheet.pixels(SHADE_MM, self.dpi) // self.shrink
        shade = rank.median(
            np.array(smooth.reduce(self.shrink)),
            np.ones((window, window), dtype=np.uint8),
        )
        even, _ = ndimage.label(_change(shade) <= EVEN_LEVELS)
        sizes = np.bincount(even.ravel())
        return shade, np.where(sizes[even] >= window**2, even, 0)

    @property
    def even(self) -> np.ndarray:
        """Where the page is of one shade, on a copy shrunk shrink times."""
        return self._shade[1] > 0

    @functools.cached_property
    def boxes(self) -> list[Box]:
        """The shaded boxes on the page."""
        shade, even = self._shade
        if shade.min() == shade.max() or not even.any():
            return []
        # the lightest of the page, but for a small part that may be lighter:
        # a box can cover more of the page than its paper
        paper = float(np.percentile(shade, PAPER_PERCENTILE))
        areas = watershed(_change(shade), even)
        shaded = [
            region
            for region in regionprops(areas, intensity_image=shade)
            if region.area_filled >= RECTANGULAR * region.area_bbox
            and region.intensity_median <= (1 - SHADED) * paper
        ]
        # letters too large for the median to even out are holes darker than
        # the box; white fields in it are lighter
        letters = {
            region.label: region.image_filled
            & ~region.image
            & (shade[region.slice] < region.intensity_median)
            for region in shaded
        }
        solid = np.zeros(shade.shape, dtype=bool)
        for region in shaded:
            solid[region.slice] |= region.image | letters[region.label]
        # without the soft edge against paper; there is none at the page's edge or
        # where two boxes touch, and a word can cross there
        solid = ndimage.binary_erosion(solid, iterations=SOFT_EDGE, border_value=1)
        printed = np.zeros(shade.shape, dtype=bool)
        boxes = []
        # a box inside another comes first: its print is not the outer one's
        for region in sorted(shaded, key=lambda region: region.area_bbox):
            own = region.image | letters[region.label] & ~printed[region.slice]
            box = self._box(region.slice, own & solid[region.slice], paper)
            if box is not None:
                boxes.append(box)
                printed[region.slice] |= own & bool(box.cuts)
        return boxes

    def _box(
        self, area: tuple[slice, slice], own: np.ndarray, paper: float
    ) -> Box | None:
        """The box of the pixels own in area, both on the shrunken copy; None
        when print, not shade, makes them darker than paper."""
        shrink = self.shrink
        area = tuple(slice(side.start * shrink, side.stop * shrink) for side in area)
        smooth = self.smooth[area]

        def full_size(mask: np.ndarray) -> np.ndarray:
            # the shrunken copy rounds the page's size up
            mask = mask.repeat(shrink, 0).repeat(shrink, 1)
            return mask[: smooth.shape[0], : smooth.shape[1]]

        inside = full_size(own)
        # the edge of a box that touches it is not print
        values = smooth[full_size(ndimage.binary_erosion(own, iterations=SOFT_EDGE))]
        if not values.size or (values <= (1 - SHADED / 2) * paper).mean() < FILLED:
            return None
        return Box(area, inside, print_cuts(values))


def _change(shade: np.ndarray) -> np.ndarray:
    """How much shade changes from one pixel to the next."""
    return ndimage.gaussian_gradient_magnitude(shade.astype(np.float32), 1)


def print_cuts(values: np.ndarray) -> tuple[Cut, ...]:
    """The cuts between the shade of a box, whose pixels are values, and its
    darker print, its lighter print, and both, as far as it has them."""
    shade, noise = sheet.level_and_noise(values)
    away = values - shade
    levels = []
    for side in (-1, 1):  # darker, lighter
        printed = values[side * away > PRINT_SIGMAS * noise]
        if printed.size > PRINT_SHARE * values.size:
            levels.append((shade + float(np.median(printed))) / 2)
    cuts = tuple(Cut(level) for level in levels)
    return (*cuts, Cut(*levels)) if len(levels) == 2 else cuts
