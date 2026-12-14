"""Find the sheet in a raw scan, straighten it and crop to it.

The scanner returns more than the sheet: its light gray backing shows on
every side, and the sheet may be slightly turned. The sheet's edges are found
statistically, so nothing depends on its size or on which way it was fed:

1. Measure the backing. The scanner captures backing before and after each
   sheet, so the scan's first and last rows show its level and noise. A
   scanner without overscan (the S1500 with stock SANE) starts and ends the
   scan at the paper, so backing shows only beside a sheet narrower than the
   scan window; then the first and last columns are used instead. Paper is
   brighter than every backing tone. The paper level is the median of the
   pixels above that threshold.
2. From each side, sample lines every SAMPLE_MM inward. On each, the edge is
   where the first rise from the backing to paper brightness crosses half
   way between the two levels, to a fraction of a pixel: the usual position
   of a blurred edge (scanners blur it over a fraction of a millimeter).
3. One straight line per side through those points, by the Theil-Sen
   estimator (SciPy): the median of the slopes between all pairs of points,
   so stray points (a dog-ear) and a slightly wavy edge (a curled leading
   edge) do not pull it.

The sheet's tilt, from its left and right sides (they run along the feed),
straightens the scan; the edges found again on the straightened scan give the
crop. A side where too few sample lines find paper, or whose samples scatter
more than EDGE_SCATTER_MM, is not cropped: the result may keep some backing,
but never loses paper. job.assemble later turns a scan that has text level
by that text (turned_level): paper can feed in at a slant of its own.
"""

import logging
from dataclasses import dataclass

import numpy as np
from PIL import Image
from scipy import ndimage
from scipy.stats import theilslopes

log = logging.getLogger(__name__)

MM_PER_INCH = 25.4
SAMPLE_MM = 0.7  # between sample lines: several hundred per side on a letter
BORDER_MM = 0.35  # the first and last rows, all backing
RUN_MM = 0.25  # paper brightness must last this long (not a speck)
SMOOTHING_PX = 1.0  # Gaussian sigma against sensor noise
# A level differs from a tone with noise when it lies more than NOISE_SIGMAS
# times that noise (its robust spread) away. Here paper is brighter than the
# brightest backing tones (this percentile of the border rows); in
# showthrough.py a mark is darker than its side's paper.
BACKING_PERCENTILE = 99.5
NOISE_SIGMAS = 6.0
# median absolute deviation to standard deviation, for normal noise
MAD_TO_SIGMA = 1.4826
# The least noise an 8-bit image has: its rounding to whole levels (the
# standard deviation of a uniform error of one level). A flat backing, as in
# a JPEG of one color, measures none.
QUANTIZATION_SIGMA = 1 / np.sqrt(12)
# A side is an edge when paper is found on at least this share of its sample
# lines: an edge runs along the sheet; fewer hits are specks, not paper.
FOUND_SHARE = 0.5
# A side is an edge when the median distance of its samples from the line
# fitted through them is at most this. Measured on 736 edges of 27 iX500 scans
# (2026-11-23): real edges at most 3.5 mm, the most on a wavy trailing edge;
# where paper is barely brighter than the backing, samples find paper at
# random depths, 10 mm and more (an off-white letter's left side: 18 mm, its
# fitted line turned 2.3 degrees). The cutoff lies in that gap.
EDGE_SCATTER_MM = 6.0
# The smallest sheet the iX500 and the S1500 feed, in both directions (PFU's
# specifications for both). Opposite edges closer than this are not a
# sheet's: on green card stock, darker than the S1500's backing, a bright
# stripe 1.8 mm wide was all that read as paper (2026-12-15).
SMALLEST_SHEET_MM = 50.8
SIDES = ("top", "bottom", "left", "right")
# With backing only beside the sheet, the scan starts and ends at the paper,
# so these sides have no visible edge.
NO_BACKING_SIDES = ("top", "bottom")
# Standard paper sizes, portrait, in mm: ISO 216 A3-A6, US Letter and Legal.
PAPER_SIZES_MM = {
    "A3": (297.0, 420.0),
    "A4": (210.0, 297.0),
    "A5": (148.0, 210.0),
    "A6": (105.0, 148.0),
    "Letter": (215.9, 279.4),
    "Legal": (215.9, 355.6),
}
# A cropped sheet within this fraction of a standard size in both dimensions
# is snapped to that size (the same cutoff as holgerkrupp/Scan's
# fitToStandardPaper). It covers the S1500's length-detection overrun of
# 3.6 mm (1.3%) on a letter page.
PAPER_SIZE_TOLERANCE = 0.025


@dataclass(frozen=True)
class Edge:
    position: float  # pixels from the scan's top (top, bottom) or left (left, right)
    tilt: float  # radians, counterclockwise


@dataclass(frozen=True)
class Paper:
    """A standard paper size that a cropped sheet is snapped to."""

    size: tuple[int, int]  # width and height in pixels
    color: tuple[int, ...]  # paper color fills the gaps; one value per band
    offset: tuple[int, int]  # where the cropped sheet is pasted


@dataclass(frozen=True)
class Crop:
    """How to straighten and crop a raw scan, as measured by find_crop.

    apply reproduces the result exactly on the same scan.
    """

    angle: float  # sheet tilt in degrees; apply rotates by -angle
    fill: int  # backing level, used for corners uncovered by rotation
    box: tuple[int, int, int, int] | None  # left, top, right, bottom; None: no crop
    paper: Paper | None  # None: not snapped to a standard paper size

    def record(self) -> dict:
        """Return the crop as JSON-compatible values."""
        return {
            "angle": self.angle,
            "fill": self.fill,
            "box": None if self.box is None else list(self.box),
            "paper": None
            if self.paper is None
            else {
                "size": list(self.paper.size),
                "color": list(self.paper.color),
                "offset": list(self.paper.offset),
            },
        }

    @classmethod
    def from_record(cls, record: dict) -> "Crop":
        """Rebuild a crop from the output of record()."""
        paper = record["paper"]
        return cls(
            record["angle"],
            record["fill"],
            None if record["box"] is None else tuple(record["box"]),
            None
            if paper is None
            else Paper(
                tuple(paper["size"]), tuple(paper["color"]), tuple(paper["offset"])
            ),
        )

    def apply(self, image: Image.Image) -> Image.Image:
        if self.angle:
            image = image.rotate(
                -self.angle,  # PIL rotates counterclockwise
                resample=Image.Resampling.BICUBIC,
                fillcolor=(self.fill,) * len(image.getbands()),
            )
        if self.box is not None:
            image = image.crop(self.box)
        if self.paper is not None:
            snapped = Image.new(image.mode, self.paper.size, self.paper.color)
            snapped.paste(image, self.paper.offset)
            image = snapped
        return image


def find_crop(image: Image.Image, dpi: int, backing_beside: bool = False) -> Crop:
    """Measure the rotation and crop that isolate the sheet in a raw scan.

    Set backing_beside when the scanner shows backing only beside the sheet.
    The top and bottom then cannot be cropped by backing, so the cropped
    sheet is snapped to a standard paper size if it is close to one.
    """
    gray = _gray(image)
    edges = find_edges(gray, dpi, backing_beside)
    tilts = _tilts(edges)
    angle, fill, turned = 0.0, 0, image
    if tilts:
        angle = float(np.degrees(np.median(tilts)))
        if angle:
            fill = round(_backing(gray, dpi, backing_beside)[0])
            turned = Crop(angle, fill, None, None).apply(image)
            gray = _gray(turned)
            log.debug("sheet: turned %.2f degrees; its edges again", angle)
            edges = find_edges(gray, dpi, backing_beside)
    expected = NO_BACKING_SIDES if backing_beside else ()
    missing = [s for s in SIDES if edges[s] is None and s not in expected]
    if missing:
        log.info("sheet: no %s edge found, not cropped there", " or ".join(missing))
    height, width = gray.shape
    box = (
        _position(edges["left"], 0.0),
        _position(edges["top"], 0.0),
        _position(edges["right"], float(width)),
        _position(edges["bottom"], float(height)),
    )
    log.debug("sheet: tilt %s, box %s", tilts, box)
    cropped = tuple(round(v) for v in box)
    paper = None
    if backing_beside:  # measure on the rotated, cropped sheet
        paper = _paper(Crop(0.0, fill, cropped, None).apply(turned), dpi)
    return Crop(angle, fill, cropped, paper)


def _paper(sheet: Image.Image, dpi: int) -> Paper | None:
    """Return the standard paper size within PAPER_SIZE_TOLERANCE of the
    cropped sheet, or None if there is none.

    The sheet is padded or trimmed at the bottom, because the scan starts at
    the paper's leading edge, and evenly at the sides.
    """
    width, height = sheet.size
    best = None
    for name, size_mm in PAPER_SIZES_MM.items():
        w, h = (round(mm / MM_PER_INCH * dpi) for mm in size_mm)
        error = max(abs(width - w) / w, abs(height - h) / h)
        if error <= PAPER_SIZE_TOLERANCE and (best is None or error < best[0]):
            best = (error, name, w, h)
    if best is None:
        return None
    _, name, w, h = best
    log.debug("sheet: %d x %d px snapped to %s", width, height, name)
    sample = np.asarray(sheet.reduce(8)).reshape(-1, len(sheet.getbands()))
    color = tuple(int(v) for v in np.median(sample, axis=0))
    return Paper(size=(w, h), color=color, offset=((w - width) // 2, 0))


def turned_level(sheet: Image.Image, tilt: float, band: int) -> Image.Image:
    """sheet (a side cropped to its paper) with a tilt (radians,
    counterclockwise) undone, cut to the largest upright rectangle inside
    the turned sheet: its edges stay on the image's border, where the page
    decisions look for the scanner's edge shadow and a printer's color
    strips. That costs (half the side) x tan(tilt) off each side: 0.7 mm at
    0.3 degrees on a letter page, but 7 mm at 3 degrees (a crooked copy).
    No more than band pixels (the edge band, pages.edge_band) come off a
    side, so print near the edge stays; the corners left over are filled
    with the sheet's paper."""
    paper = tuple(round(float(np.median(band))) for band in sheet.split())
    turned = sheet.rotate(
        -float(np.degrees(tilt)),  # PIL turns counterclockwise, about the center
        resample=Image.Resampling.BICUBIC,
        fillcolor=paper if len(paper) > 1 else paper[0],
    )
    # the centered upright rectangle whose corners lie on the turned sides:
    # a cos + b sin = W/2 and a sin + b cos = H/2 for half-sides a, b; past
    # 45 degrees none fits, and nothing is cut
    width, height = sheet.size
    cos, sin = float(np.cos(abs(tilt))), float(np.sin(abs(tilt)))
    across = cos * cos - sin * sin
    if across <= 0:
        return turned
    a = (width / 2 * cos - height / 2 * sin) / across
    b = (height / 2 * cos - width / 2 * sin) / across
    across_cut = min(max(int(np.ceil(width / 2 - a)), 0), band)
    down_cut = min(max(int(np.ceil(height / 2 - b)), 0), band)
    if 2 * across_cut >= width or 2 * down_cut >= height:
        return turned
    return turned.crop((across_cut, down_cut, width - across_cut, height - down_cut))


def _tilts(edges: dict[str, "Edge | None"]) -> list[float]:
    """The sheet's tilt as its sides measure it. A sheet is a rectangle, so
    all four share one tilt; the left and right sides run along the feed,
    have the most samples and do not curl like a leading edge, so they
    decide when both are found."""
    long_sides = [edges[s].tilt for s in ("left", "right") if edges[s] is not None]
    if len(long_sides) == 2:
        return long_sides
    return [e.tilt for e in edges.values() if e is not None]


def find_edges(
    gray: np.ndarray, dpi: int, backing_beside: bool = False
) -> dict[str, Edge | None]:
    """Each side's edge in a smoothed grayscale scan; None where the
    samples do not agree, and for two opposite sides that would leave less
    than the smallest sheet between them (a side without an edge is the
    scan's border)."""
    level, threshold = _backing(gray, dpi, backing_beside)
    paper = gray[gray > threshold]
    if not paper.size:
        return dict.fromkeys(SIDES)
    half = (level + float(np.median(paper))) / 2
    edges = {side: _edge(gray, side, half, threshold, dpi) for side in SIDES}
    height, width = gray.shape
    for near, far, across in (("left", "right", width), ("top", "bottom", height)):
        apart = _position(edges[far], float(across)) - _position(edges[near], 0.0)
        if apart < pixels(SMALLEST_SHEET_MM, dpi):
            log.debug(
                "sheet: %s and %s edges %.0f px apart, less than any sheet",
                near,
                far,
                apart,
            )
            edges[near] = edges[far] = None
    return edges


def _gray(image: Image.Image) -> np.ndarray:
    return ndimage.gaussian_filter(
        np.asarray(image.convert("L"), dtype=np.float64), SMOOTHING_PX
    )


def pixels(mm: float, dpi: int) -> int:
    return max(1, round(mm / MM_PER_INCH * dpi))


def level_and_noise(values: np.ndarray) -> tuple[float, float]:
    """The level of values that are one tone with noise (the median), and
    the noise's standard deviation, measured robustly (the median absolute
    deviation) and at least QUANTIZATION_SIGMA."""
    level = float(np.median(values))
    noise = MAD_TO_SIGMA * float(np.median(np.abs(values - level)))
    return level, max(noise, QUANTIZATION_SIGMA)


def _backing(
    gray: np.ndarray, dpi: int, backing_beside: bool = False
) -> tuple[float, float]:
    """Return the backing level and the paper brightness threshold.

    Both are measured on the scan's first and last rows, or on its first
    and last columns when backing_beside is set.
    """
    rows = pixels(BORDER_MM, dpi)
    ends = gray.T if backing_beside else gray
    border = np.concatenate([ends[:rows].ravel(), ends[-rows:].ravel()])
    level, noise = level_and_noise(border)
    return level, float(
        np.percentile(border, BACKING_PERCENTILE)
    ) + NOISE_SIGMAS * noise


def _edge(
    gray: np.ndarray, side: str, half: float, threshold: float, dpi: int
) -> Edge | None:
    # turn the scan so that this side is the top: lines run down the columns
    view = {"top": gray, "bottom": gray[::-1], "left": gray.T, "right": gray.T[::-1]}[
        side
    ]
    run = pixels(RUN_MM, dpi)
    depths, columns = [], []
    for column in range(0, view.shape[1], pixels(SAMPLE_MM, dpi)):
        depth = _depth(view[:, column], half, threshold, run)
        if depth is not None:
            depths.append(depth)
            columns.append(column)
    lines = len(range(0, view.shape[1], pixels(SAMPLE_MM, dpi)))
    if len(depths) < max(2, FOUND_SHARE * lines):
        log.debug(
            "sheet: %s edge not found (paper on %d of %d lines)",
            side,
            len(depths),
            lines,
        )
        return None
    # Theil-Sen: the median of the slopes between all pairs of points, robust
    # to stray points and to an edge that is not quite straight
    slope, intercept, _, _ = theilslopes(depths, columns)
    across = view.shape[1] / 2
    depth = intercept + slope * across
    scatter = float(
        np.median(
            np.abs(np.asarray(depths) - (intercept + slope * np.asarray(columns)))
        )
    )
    log.debug(
        "sheet: %s: paper on %d of %d lines, scatter %.1f px",
        side,
        len(depths),
        lines,
        scatter,
    )
    if scatter > pixels(EDGE_SCATTER_MM, dpi):
        log.debug("sheet: %s edge not found (its samples scatter)", side)
        return None
    # back to the scan's coordinates; the tilt's sign follows the turn above
    position = {
        "top": depth,
        "bottom": gray.shape[0] - 1 - depth,
        "left": depth,
        "right": gray.shape[1] - 1 - depth,
    }[side]
    across_scan = gray.shape[0] if side in ("top", "bottom") else gray.shape[1]
    if not 0 <= position <= across_scan:
        log.debug("sheet: %s edge fitted outside the scan", side)
        return None
    tilt = (
        float(np.arctan(slope)) * {"top": -1, "bottom": 1, "left": 1, "right": -1}[side]
    )
    return Edge(position=float(position), tilt=tilt)


def _depth(line: np.ndarray, half: float, threshold: float, run: int) -> float | None:
    """The position, in pixels from the scan's border inward, at which
    paper starts on line: where the first rise that reaches paper
    brightness crosses half (halfway from the backing's level to the
    paper's). None when the line finds no paper, or
    no backing before it: there the sheet runs past the scan's border, and
    its edge is out of sight (a sheet turned 2.25 degrees is wider than the
    iX500's window: the border, as straight as the scan, read as its edge,
    2026-11-23)."""
    paper = line > threshold
    lasting = np.convolve(paper, np.ones(run, dtype=int), "valid") == run
    if not lasting.any():
        return None
    end = int(np.argmax(lasting))
    below = np.nonzero(line[:end] <= half)[0]
    if not len(below):
        return None
    i = int(below[-1])  # line[i] <= half < line[i + 1]
    return i + (half - line[i]) / (line[i + 1] - line[i])


def _position(edge: Edge | None, border: float) -> float:
    return border if edge is None else edge.position
