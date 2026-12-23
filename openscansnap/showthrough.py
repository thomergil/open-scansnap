"""Remove show-through: print from the other side of the sheet that is
visible through the paper or has soaked through it.

`find_paint` finds where show-through appears and the paper color to paint
over it; `Paint.apply` applies that paint to the side.

The scanner reads both sides of every sheet, so the other side's print is
known. The back is the front mirrored left to right; phase correlation
(scikit-image) lines the two up to a fraction of a pixel. A mark on one side
is the other side's print coming through when

- more of it lies on the other side's ink than off it (a copy sits where its
  original is; real writing that crosses the other side's print covers only
  the crossing), and
- what surrounds its original comes through around it too: where it is dark
  enough to show, at least half of it does. Behind a large dark area this
  side's own marks also lie on the other side's ink; they stay, because the
  dark area does not show around them, and
- it is at most COPY_DARKNESS as dark there as the other side's ink (paper
  stops most of the light; print on both sides of a page, one over the
  other, is about equally dark).

All hold for faint show-through and for dark ink that soaked through.
Such marks, with their soft edges, become paper. So does anything
too faint here to be part of a mark, where the other side has ink.

A copy running into this side's own letters joins them into one mark. Its
print stays: what is darker than any copy can be (more than COPY_DARKNESS
of the other side's darkest ink, and darker than the other side's ink
nearby: paper only takes darkness away), in spots at least a printed
period's size, and what joins them and is still darker than a copy could
be there, with its soft edge.

This is the idea of Sharma, "Show-through cancellation in
scans of duplex printed documents" (IEEE Transactions on Image Processing,
2001).
"""

import logging
from dataclasses import dataclass

import numpy as np
from PIL import Image
from scipy import ndimage
from skimage.filters import apply_hysteresis_threshold, threshold_otsu
from skimage.registration import phase_cross_correlation

from . import pages, sheet

log = logging.getLogger(__name__)

ALIGNMENT_UPSAMPLING = 4  # phase correlation to a quarter pixel
# A copy keeps at most this share of its original's darkness: print is seen
# through paper, which stops most of the light (office paper's opacity, ISO
# 2471, is around 90%). Measured (2026-11-22): copies 0.02-0.24 of the other
# side's darkness, print over the other side's print 0.8-0.96.
COPY_DARKNESS = 0.5
# The two sides' crops agree to within this: each edge is found to about half
# a millimeter (sheet.py, tests/test_sheet.py TOLERANCE_PX), and a sheet
# shifts little between the two sensors
ALIGNMENT_MM = 2.0
# A mark's soft edge: pixels joining it that are darker than the paper by
# more than this many times its noise (2: outside 95% of the paper's tones)
FRINGE_SIGMAS = 2.0
# How far print's soft edge reaches past its dark core: scanners blur an edge
# over a fraction of a millimeter (sheet.py); kept with print a copy touched
PRINT_EDGE_MM = 0.25
# A mark's surroundings: from its soft edge out to this far
AROUND_MM = 1.0
# The other side's darkest ink: this percentile of its ink's darkness, so a
# few dust specks or noise do not set it
DARKEST_INK = 99
# A printed period, across: about 0.3 mm in 10-point type; print smaller
# than its square is a speck
PERIOD_MM = 0.3


@dataclass(frozen=True)
class Paint:
    """Paint that covers show-through on a side.

    pixels is an RGBA image of the side's size: painted pixels are opaque
    in the paint color, all others are transparent.
    """

    pixels: Image.Image

    def apply(self, side: Image.Image) -> Image.Image:
        """Return side as RGB with the painted pixels replaced."""
        rgb = np.array(side.convert("RGB"))
        pixels = np.asarray(self.pixels)
        painted = pixels[:, :, 3] == 255
        rgb[painted] = pixels[:, :, :3][painted]
        return Image.fromarray(rgb, "RGB")


def find_paint(side: Image.Image, other: Image.Image, dpi: int) -> Paint | None:
    """Find show-through from other on side and the paint to cover it.

    Both images are cropped to the sheet and scanned at dpi; other is the
    sheet's other side, unmirrored. Return None if nothing shows through.
    """
    gray = np.asarray(side.convert("L"), dtype=np.float64)
    other_gray = np.asarray(other.convert("L"), dtype=np.float64)
    if gray.min() == gray.max() or other_gray.min() == other_gray.max():
        return None  # a uniform image has no marks
    height = min(gray.shape[0], other_gray.shape[0])
    width = min(gray.shape[1], other_gray.shape[1])
    here = gray[:height, :width]
    mirror = other_gray[:height, :width][:, ::-1]  # the other side, from this one
    shift, _, _ = phase_cross_correlation(
        255 - here, 255 - mirror, upsample_factor=ALIGNMENT_UPSAMPLING
    )
    # both sides are cropped to the same sheet, so a copy lies within a few
    # millimeters of its original; a larger shift is a chance match between
    # unrelated prints (both sides printed): trust the crop instead
    reach = np.abs(np.subtract(gray.shape, other_gray.shape)) + sheet.pixels(
        ALIGNMENT_MM, dpi
    )
    if np.any(np.abs(shift) > reach):
        log.debug("show-through: alignment %s beyond the sheet's, ignored", shift)
        shift = np.zeros(2)
    aligned = ndimage.shift(mirror, shift, order=1, mode="nearest")
    paper, noise = _paper(gray)
    other_paper, other_noise = _paper(other_gray)
    # the other side's marks, blurred edges included, as this side sees them
    other_ink = aligned < other_paper - sheet.NOISE_SIGMAS * other_noise
    if not other_ink.any():
        return None

    # this side's marks, each with its soft edge: what joins a mark and still
    # stands out from the paper's noise (hysteresis thresholding)
    own_ink = apply_hysteresis_threshold(
        paper - gray, FRINGE_SIGMAS * noise, sheet.NOISE_SIGMAS * noise
    )
    marks, count = ndimage.label(
        own_ink[:height, :width], structure=pages.EIGHT_NEIGHBORS
    )
    if not count:
        return None
    numbers = np.arange(count + 1)
    size = ndimage.sum_labels(np.ones_like(here), marks, numbers)
    on = ndimage.sum_labels(other_ink, marks, numbers)
    # each mark's darkness, and the other side's, where they coincide
    with np.errstate(invalid="ignore"):  # marks off the other side's ink
        dark_here = paper - ndimage.mean(here, marks * other_ink, numbers)
        dark_there = other_paper - ndimage.mean(aligned, marks * other_ink, numbers)
    coming_through = (on > size - on) & (dark_here <= COPY_DARKNESS * dark_there)
    # Paper lets the same share of ink through around a mark as in it. A mark
    # is this side's own where that would show around it, beyond the paper's
    # noise, and less than half of it does.
    around = _surroundings(marks, dpi)
    with np.errstate(invalid="ignore", divide="ignore"):
        expected = (
            dark_here
            / dark_there
            * (other_paper - ndimage.mean(aligned, around, numbers))
        )
        shown = paper - ndimage.mean(here, around, numbers)
    coming_through &= ~(
        (expected > sheet.NOISE_SIGMAS * noise) & (shown < expected / 2)
    )
    coming_through[0] = False  # the background
    copied = coming_through[marks]
    # A copy touching print joins it into one mark, through its soft edge.
    # Print in such a mark starts where no copy can be: darker than any copy
    # of the other side (COPY_DARKNESS of its darkest ink), and darker than
    # the other side's ink at that point (paper only takes darkness away;
    # ink soaked through measured at most 1.05 of its original, within
    # noise). Spots smaller than a printed period are specks, not print.
    # From there print reaches on through what is darker than a copy could
    # be at each point, and is kept with its own soft edge.
    darkness = paper - here
    other_darkness = other_paper - aligned
    darkest_ink = float(np.percentile(other_darkness[other_ink], DARKEST_INK))
    margin = sheet.NOISE_SIGMAS * noise
    # darker than the other side's ink anywhere within an ink edge of the
    # point (the two sides line up only to within their soft edges), beyond
    # chance: outside 95% of what the two sides' noise alone gives
    darker = FRINGE_SIGMAS * float(np.hypot(noise, other_noise))
    edge = 2 * sheet.pixels(PRINT_EDGE_MM, dpi) + 1
    nearby = ndimage.grey_dilation(other_darkness, size=(edge, edge))
    no_copy = copied & (
        (darkness > COPY_DARKNESS * darkest_ink + margin) & (darkness > nearby + darker)
    )
    spots, count = ndimage.label(no_copy, structure=pages.EIGHT_NEIGHBORS)
    spot_size = ndimage.sum_labels(no_copy, spots, np.arange(count + 1))
    period = sheet.pixels(PERIOD_MM, dpi) ** 2
    printed = ndimage.binary_propagation(
        (spot_size >= period)[spots] & no_copy,
        mask=copied & (darkness > COPY_DARKNESS * other_darkness + margin),
    )
    kept = ndimage.binary_dilation(printed, iterations=sheet.pixels(PRINT_EDGE_MM, dpi))
    through = np.zeros(gray.shape, dtype=bool)
    # the marks coming through, edges and all, but for print they touch; and,
    # where the other side has ink, what is too faint here to be part of a
    # mark: the faintest copies
    through[:height, :width] = (copied & ~kept) | (
        other_ink & ~own_ink[:height, :width]
    )
    if not through.any():
        return None
    log.debug(
        "show-through: %d of %d marks, %.2f%% of the side; shift %s",
        int(coming_through.sum()),
        count,
        through.mean() * 100,
        shift,
    )
    rgb = np.asarray(side.convert("RGB"), dtype=np.float64).copy()
    # the paper's color from paper alone: not from the show-through itself
    rgb[through] = pages.paper_background(rgb, ~own_ink & ~through)[through]
    pixels = np.zeros((*gray.shape, 4), dtype=np.uint8)
    pixels[through, :3] = np.clip(rgb[through], 0, 255).astype(np.uint8)
    pixels[through, 3] = 255
    return Paint(Image.fromarray(pixels, "RGBA"))


def _surroundings(marks: np.ndarray, dpi: int) -> np.ndarray:
    """The number, in marks (0 between them), of the mark each pixel
    surrounds: the nearest, if it is past the mark's soft edge and within
    AROUND_MM of it; 0 elsewhere."""
    distance, nearest = ndimage.distance_transform_edt(marks == 0, return_indices=True)
    surrounds = (distance > sheet.pixels(PRINT_EDGE_MM, dpi)) & (
        distance <= sheet.pixels(AROUND_MM, dpi)
    )
    return np.where(surrounds, marks[tuple(nearest)], 0)


def _paper(gray: np.ndarray) -> tuple[float, float]:
    """The level of a side's paper (Otsu's brighter class) and its noise."""
    return sheet.level_and_noise(gray[gray > threshold_otsu(gray)])
