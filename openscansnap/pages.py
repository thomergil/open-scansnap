"""Decide how to store each scanned page, from measurements of that page.

Each side arrives already cropped to the sheet and cleaned of the other
side's show-through, as far as the scan's Options ask (job.py). Here it is
turned upright (Tesseract's orientation detection) and stored as its
Options.mode says. In the automatic mode each page gets what suits it:

- dropped when blank: nothing on it is clearly darker than the paper, or it
  has only faint marks that Tesseract reads better mirrored (show-through,
  smudges) or, when they do not read as text, that cover less than
  PICTURE_SHARE of the side (in every mode that removes blank sides); a side
  with colored ink is never blank;
- color, when any ink on it is colored (a pen stroke, a stamp), judged by
  its CIELAB chroma, or when the page as a whole is colorful (Hasler and
  Süsstrunk's metric, for photos); with clean-up, a color or gray page that
  is mostly paper is put on white paper (whitened);
- black and white otherwise: Otsu's global threshold, on the scan as it is
  or, with clean-up, with the paper's unevenness (shading, the broad shadow
  of folds) divided out first, whichever Tesseract reads best; a global
  threshold leaves the faint lines of creases out, where a local one
  (Sauvola's) turned them into black lines. With clean-up, marks at the
  paper edge that fit within the edge band (its shadow, dust) are cleared;
- grayscale when no binarization yields readable text, as for a photo, or
  when that threshold loses words on a shaded box (shading.py) or spoils a
  picture (pictures.py).

Pages are stored at the resolution of the chosen Options.quality.
"""

import csv
import functools
import io
import logging
import os
import re
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from enum import StrEnum

import numpy as np
from PIL import Image
from scipy import ndimage
from skimage.color import rgb2lab
from skimage.filters import threshold_otsu

from . import leptonica, pictures, sane, shading, sheet
from .options import Options, ScanMode

log = logging.getLogger(__name__)

# Ink contrast: how much darker than the paper Otsu's darker class is, as a
# share of the paper's brightness. Measured on one real iX500 sheet: print
# 0.63, show-through 0.19. On synthetic sides: paper
# noise 0.02, a faint pencil line 0.30, a block photo 0.52. NO_INK and INK
# sit between those classes. Below NO_INK a side is blank; from INK up it
# carries ink. In between, it carries ink if Tesseract reads at least
# ONE_WORD and the text does not read better mirrored (show-through is the
# other side's mirror image); when nothing reads as text, it carries ink if
# its marks cover at least PICTURE_SHARE of it. The share classes are 300
# times apart: the show-through covered 0.15% of its side, the photo 46%.
# A photo paler than INK is therefore still kept.
NO_INK = 0.1
INK = 0.5
ONE_WORD = 1.0
# Tesseract's confidence in a word that is surely read: single words on boxes
# read at 0.93 to 0.97 (2026-12-23), and specks taken for words mostly below 0.8.
SURE_WORD = 0.8
PICTURE_SHARE = 0.2
# Hasler and Süsstrunk (2003), "Measuring colourfulness in natural images":
# below 15 an image is "not colourful".
COLORFUL = 15.0
# Marks smaller than the smallest print in normal use do not decide the page.
LEGIBLE_POINTS = 6.0
# Letters read, at least, to tell a side's direction or its language.
LEAST_TEXT = 20
POINTS_PER_INCH = 72
COLOR_STEP = 2  # colors are judged on a side shrunk this many times
# The scanner leaves the paper edge's shadow and dust along the edge of the
# cropped page (measured on the iX500: a bar 0.9 mm wide, touching the edge).
# On black-and-white pages, marks that touch the edge and lie within this
# distance of it are cleared. Print near the edge stays: it does not touch
# the edge, or reaches past the band (a rule running off the page).
EDGE_BAND_MM = 3.0
# A color or gray page is whitened (on white paper) only when paper (paper_tone,
# within NOISE_SIGMAS of its grain) is at least this share of it: halfway
# between the least measured on pages to whiten, 0.67, and the most on one to
# leave, 0.48 (six pages, iX500, 2026-11-23). Tune with more. Wrong either way,
# a page is only left as scanned, or a picture's lightest parts turn white.
# Paper shaded deeply over much of the page (a deep fold) is left as scanned.
PAPER_MAJORITY = 0.58
# Background estimation works on a copy shrunk so that its scale is at
# least this many pixels: the result is smooth on that scale anyway.
BACKGROUND_SAMPLES_PER_SCALE = 4
TESSERACT = "tesseract"
# Tesseract's page segmentation modes (--psm)
AUTOMATIC_LAYOUT = "3"
LEVEL_LINES = "6"  # one block of level lines
TESSERACT_ORIENTATION = "0"  # orientation and script detection only
TESSERACT_TOO_LITTLE_TEXT = "Too few characters"  # its reason for no orientation
# Leptonica's deskew (pixDeskewGeneral) turns a page only when its skew
# measure is this sure and the turn at least this large (MinAllowedConfidence
# and MinDeskewAngle in skew.c, Leptonica 1.87). Measured: sides with text 4-17,
# sides without 1.2 (2026-11-23).
SKEW_CONFIDENCE = 3.0
SKEW_LEAST_DEGREES = 0.1
ORIENTATION_DATA = "osd"
TSV_CONFIDENCE, TSV_TEXT = "conf", "text"
CONFIDENCE_SCALE = 100.0
# Tesseract's orientation report: the clockwise turn that makes text upright
OSD_ROTATE = re.compile(r"^Rotate: (\d+)$", re.MULTILINE)
QUARTER_TURN = 90
EIGHT_NEIGHBORS = np.ones((3, 3), dtype=bool)  # diagonal pixels connect marks


class Mode(StrEnum):
    COLOR = "color"
    GRAY = "gray"
    LINEART = "lineart"


# The modes that store every page alike, and how
FIXED_MODES = {
    ScanMode.COLOR: Mode.COLOR,
    ScanMode.PHOTO: Mode.COLOR,
    ScanMode.AS_SCANNED: Mode.COLOR,
    ScanMode.GRAY: Mode.GRAY,
}


@dataclass(frozen=True)
class Page:
    image: Image.Image  # "RGB", "L" or "1", matching mode
    dpi: int
    mode: Mode
    method: str  # how the page was rendered, for the log
    readable_words: float  # Tesseract's expected number of correctly read words


def prepare(
    image: Image.Image,
    dpi: int,
    options: Options,
    turn: int | None = None,
    print_from: Image.Image | None = None,
) -> Page | None:
    """The stored form of one side, already cropped to the sheet; None when
    it is blank and blank sides are left out. turn is the clockwise turn
    that makes it upright, when already known (from the sheet's other side);
    None finds it here. A black and white page takes its ink from print_from,
    when given (the same side, in other pixels), binarized the way image read
    best. Blankness, turn, mode and threshold method are judged on image; what
    black and white would lose, on print_from."""
    if options.automatic_language:
        raise ValueError("pages.prepare needs the side's language (job.language_of)")
    options = options.in_effect()
    contrast, share = side_contrast(image, dpi)
    # paper of any color is blank, but not a colored fill on it
    if options.remove_blank and contrast < NO_INK and not has_colored_fill(image, dpi):
        return None

    if not options.upright:
        turn = 0
    elif turn is None:
        turn = orientation(Detection(image, dpi), options.language) or 0
    image = turned(image, turn)
    print_from = image if print_from is None else turned(print_from, turn)
    auto = options.mode == ScanMode.AUTO
    faint = contrast < INK
    color = auto and (
        colorfulness(np.asarray(image.convert("RGB"))) >= COLORFUL
        or has_colored_ink(image, dpi)
    )
    # stored alike whatever is read: colored, or a mode that stores all alike
    fixed = Mode.COLOR if color else FIXED_MODES.get(options.mode)
    method = "colorful" if color else options.mode
    if fixed is not None and not (options.remove_blank and faint):
        return stored(image, dpi, options, fixed, method, 0.0)

    # Faint sides, and sides that may become black and white, are read:
    # binarized by Otsu's threshold, and with clean-up also with the
    # paper's shading (creases) divided out, whichever reads best.
    binarize = {"otsu": lambda gray: gray}
    if options.clean_up:
        binarize["otsu-flat"] = flatten
    gray = np.asarray(image.convert("L"))
    sources = {name: way(gray) for name, way in binarize.items()}
    limits = {name: threshold_otsu(source) for name, source in sources.items()}
    candidates = {name: sources[name] <= limits[name] for name in sources}
    with ThreadPoolExecutor(max_workers=len(candidates)) as pool:
        scores = dict(
            zip(
                candidates,
                pool.map(
                    lambda ink: readable_words(ink, dpi, options.language),
                    candidates.values(),
                ),
            )
        )
    best = max(scores, key=scores.get)
    readable = scores[best] >= ONE_WORD
    if (
        options.remove_blank
        and faint
        and faint_side_is_blank(candidates[best], scores[best], share, dpi, options)
        # a side with colored ink (C* >= sheet.COLORED_CHROMA) is kept: paper,
        # creases and show-through measure at most C* 8, and colored ink can
        # cover less than PICTURE_SHARE
        and not (color or has_colored_ink(image, dpi))
    ):
        return None
    if fixed is not None:
        return stored(image, dpi, options, fixed, method, scores[best])
    if auto and not readable:
        return stored(image, dpi, options, Mode.GRAY, "no readable text", scores[best])

    source, limit = sources[best], limits[best]
    if print_from is not image:
        source = binarize[best](np.asarray(print_from.convert("L")))
        limit = threshold_otsu(source)
    page = shading.Shading(np.asarray(print_from.convert("L")), dpi)
    lost = lost_boxes(source <= limit, page, options.language, reads_light=True)
    if auto:
        spoiled = "words on a shaded box" if lost else _spoiled_picture(page)
        if spoiled:
            return stored(image, dpi, options, Mode.GRAY, spoiled, scores[best])
    return Page(
        _black_and_white(source, limit, page, lost, options),
        options.lineart_dpi,
        Mode.LINEART,
        best,
        scores[best],
    )


def _spoiled_picture(page: shading.Shading) -> str | None:
    """What black and white would spoil on a page: a picture, or one that
    cannot be ruled out; None when nothing."""
    try:
        return "picture" if pictures.has_picture(page) else None
    except sane.ScanError as e:
        log.warning("pictures not looked for: %s", e)
        return "pictures not looked for"


def _black_and_white(
    source: np.ndarray,
    limit: float,
    page: shading.Shading,
    lost: list[tuple[shading.Box, shading.Cut]],
    options: Options,
) -> Image.Image:
    """source (page, in gray levels) drawn by limit, and the lost boxes of
    page by their own cuts, at the resolution of black and white."""
    factor = options.lineart_dpi / page.dpi
    ink = upscale(source, factor) <= limit
    for box, cut in lost:
        area, drawn, inside = draw_box(box, cut, page, factor, ink.shape)
        ink[area][inside] = drawn[inside]
    if options.clean_up:
        clear_edge_marks(ink, edge_band(options.lineart_dpi))
    return Image.fromarray(~ink).convert("1")


def draw_box(
    box: shading.Box,
    cut: shading.Cut,
    page: shading.Shading,
    factor: float,
    shape: tuple[int, int],
) -> tuple[tuple[slice, slice], np.ndarray, np.ndarray]:
    """A box of page drawn by cut, on a page of shape, factor times as large:
    the rows and columns around it, its ink, and which of them are the box."""
    ink = cut.ink(upscale(page.smooth[box.area], factor))
    inside = upscale(box.inside.astype(np.float32), factor) > 0.5
    starts = [round(side.start * factor) for side in box.area]
    # rounding can put a box at the page's edge one pixel past it
    area = tuple(
        slice(start, min(start + size, length))
        for start, size, length in zip(starts, ink.shape, shape)
    )
    height, width = (side.stop - side.start for side in area)
    return area, ink[:height, :width], inside[:height, :width]


# The threads that read shaded boxes, for all pages together: OCRmyPDF has many
# pages read at once, each of which can hold many boxes. None starts before use.
_BOX_READERS = ThreadPoolExecutor(max_workers=os.cpu_count())


def lost_boxes(
    ink: np.ndarray, page: shading.Shading, language: str, *, reads_light: bool
) -> list[tuple[shading.Box, shading.Cut]]:
    """The shaded boxes on which ink, the page drawn by one threshold, loses a
    word, each with the cut in which Tesseract reads most. reads_light: whether
    whoever reads ink reads light print on dark as well as dark on light, as
    people do; Tesseract misses short words in it."""

    def lost(box: shading.Box) -> tuple[shading.Box, shading.Cut] | None:
        as_page = ink[box.area] & box.inside
        if reads_light:
            as_page = dark_on_light(as_page, box.inside)
        smooth = page.smooth[box.area]
        cuts = [dark_on_light(cut.ink(smooth), box.inside) for cut in box.cuts]
        on_page, *by_cut = (
            word_confidences(drawn, page.dpi, language) for drawn in (as_page, *cuts)
        )
        best = max(range(len(by_cut)), key=lambda i: sum(by_cut[i]))
        more = sum(by_cut[best]) - sum(on_page)
        if more < SURE_WORD or _sure(by_cut[best]) <= _sure(on_page):
            return None
        return box, box.cuts[best]

    printed = [box for box in page.boxes if box.cuts]
    return [found for found in _BOX_READERS.map(lost, printed) if found is not None]


def _sure(confidences: list[float]) -> int:
    return sum(confidence >= SURE_WORD for confidence in confidences)


def dark_on_light(ink: np.ndarray, inside: np.ndarray) -> np.ndarray:
    """A box's print as ink on nothing: ink, a drawing of the box, whose pixels
    are inside; all of it inverted when it covers more than half of them."""
    return (~ink if ink[inside].mean() > 0.5 else ink) & inside


def side_contrast(image: Image.Image, dpi: int) -> tuple[float, float]:
    """ink_contrast of a side, its edge band aside (the paper's edge)."""
    gray = np.asarray(image.convert("L"))
    band = edge_band(dpi)
    return ink_contrast(gray[band:-band, band:-band])


def has_ink(image: Image.Image, dpi: int) -> bool:
    """Whether anything on a side is clearly darker than its paper."""
    return side_contrast(image, dpi)[0] >= NO_INK


def faint_side_is_blank(
    ink: np.ndarray, words: float, share: float, dpi: int, options: Options
) -> bool:
    """Whether a side with only faint marks (ink, of which Tesseract read
    words) is blank: its marks do not read as text and cover less than
    PICTURE_SHARE of it, or read better mirrored (the other side showing
    through)."""
    if words < ONE_WORD:
        return share < PICTURE_SHARE
    return readable_words(np.fliplr(ink), dpi, options.language) > words


def stored(
    image: Image.Image,
    dpi: int,
    options: Options,
    mode: Mode,
    method: str,
    readable: float,
) -> Page:
    """A color or gray page at the chosen quality's resolution; with clean-up,
    on white paper (whitened)."""
    if options.page_dpi != dpi:
        factor = options.page_dpi / dpi
        image = image.resize(
            (round(image.width * factor), round(image.height * factor)),
            Image.Resampling.LANCZOS,
        )
    if options.clean_up:
        image = whitened(image, options.page_dpi)
    return Page(
        image.convert("RGB" if mode == Mode.COLOR else "L"),
        options.page_dpi,
        mode,
        method,
        readable,
    )


@dataclass(frozen=True, eq=False)
class Detection:
    """A side, and what Tesseract's orientation and script detection tells
    of it (the side's turn, and its script: languages.py); each is worked
    out once, when first asked for."""

    image: Image.Image
    dpi: int

    @functools.cached_property
    def ink(self) -> np.ndarray:
        return binarized(self.image)

    @functools.cached_property
    def report(self) -> str | None:
        """Tesseract's report; None when the side has too little text."""
        return osd(self.ink, self.dpi)


def proposed_turn(report: str | None) -> int:
    """The clockwise turn Tesseract's orientation report proposes; 0 when it
    has none."""
    proposal = OSD_ROTATE.search(report or "")
    return int(proposal.group(1)) if proposal else 0


def turned_ink(ink: np.ndarray, turn: int) -> np.ndarray:
    """ink turned clockwise by turn degrees."""
    return np.rot90(ink, k=-turn // QUARTER_TURN)


def orientation(side: Detection, language: str) -> int | None:
    """The clockwise turn (0, 90, 180 or 270 degrees) that makes the side's
    text read upright; None when it has too little text to tell. Tesseract
    proposes a turn, kept only if more characters then read in one block of
    level lines. Its automatic layout cannot tell: it reads sideways lines as
    well as level ones (596 and 597 characters, 2026-12-23)."""
    ink, dpi = side.ink, side.dpi
    if side.report is None:
        return None
    turn = proposed_turn(side.report)
    if turn:
        with ThreadPoolExecutor(max_workers=2) as pool:
            as_is, after = pool.map(
                lambda mask: readable_characters(
                    read_words(mask, dpi, language, LEVEL_LINES)
                ),
                (ink, turned_ink(ink, turn)),
            )
        if after <= as_is:
            turn = 0
    # strokes that are not text read as a few letters in some direction
    read = readable_characters(read_words(turned_ink(ink, turn), dpi, language))
    return turn if read >= LEAST_TEXT else None


def turned(image: Image.Image, turn: int) -> Image.Image:
    """image turned clockwise by turn degrees."""
    return (
        image.rotate(-turn, expand=True) if turn else image
    )  # PIL turns counterclockwise


def missing_languages(languages: list[str]) -> list[str]:
    """The Tesseract data this module needs for languages but that is not
    installed. Raises sane.MissingTesseract when Tesseract does not run."""
    installed = set(installed_languages())
    return [name for name in [*languages, ORIENTATION_DATA] if name not in installed]


def installed_languages() -> list[str]:
    """Tesseract's installed data: languages, and the orientation data.
    Raises sane.MissingTesseract when Tesseract does not run."""
    try:
        listing = subprocess.run(
            [TESSERACT, "--list-langs"],
            capture_output=True,
            text=True,
            check=True,
            process_group=0,
        )
    except (OSError, subprocess.CalledProcessError) as e:
        said = (getattr(e, "stderr", None) or "").strip()
        log.error("cannot run Tesseract: %s %s", e, said)
        raise sane.MissingTesseract("Text recognition (Tesseract) does not run") from e
    return [
        line.strip() for line in listing.stdout.splitlines()[1:]
    ]  # after the header


def clear_edge_marks(ink: np.ndarray, band: int) -> None:
    """Clear the marks (connected ink, True) that touch an edge of the page
    and lie within band pixels of that edge."""
    labels, _ = ndimage.label(ink, structure=EIGHT_NEIGHBORS)
    height, width = ink.shape
    border = np.concatenate((labels[0], labels[-1], labels[:, 0], labels[:, -1]))
    boxes = ndimage.find_objects(labels)
    for number in np.unique(border[border > 0]):
        rows, cols = boxes[number - 1]
        touched = {
            edge
            for edge, touches in (
                ("top", rows.start == 0),
                ("bottom", rows.stop == height),
                ("left", cols.start == 0),
                ("right", cols.stop == width),
            )
            if touches
        }
        if touched & band_edges(rows, cols, ink.shape, band):
            ink[rows, cols][labels[rows, cols] == number] = False


def band_edges(rows: slice, cols: slice, shape: tuple[int, ...], band: int) -> set[str]:
    """The edges of a page of shape whose band (band pixels wide) holds the
    whole box (rows, cols): top, bottom, left, right."""
    height, width = shape[:2]
    return {
        edge
        for edge, within in (
            ("top", rows.stop <= band),
            ("bottom", rows.start >= height - band),
            ("left", cols.stop <= band),
            ("right", cols.start >= width - band),
        )
        if within
    }


def edge_band(dpi: int) -> int:
    """Width of the edge band in pixels."""
    return sheet.pixels(EDGE_BAND_MM, dpi)


def ink_contrast(gray: np.ndarray) -> tuple[float, float]:
    """Split the side with Otsu's threshold; return how much darker the
    darker class is than the paper (a share of the paper's brightness) and
    the share of the side the darker class covers."""
    values = gray.astype(np.float64)
    if values.min() == values.max():
        return 0.0, 0.0
    threshold = threshold_otsu(values)
    dark, paper = values[values <= threshold], values[values > threshold]
    return float((paper.mean() - dark.mean()) / paper.mean()), dark.size / values.size


def has_colored_ink(image: Image.Image, dpi: int) -> bool:
    """Whether a side has any colored fill, or any colored mark of ink at least
    LEGIBLE_POINTS tall or wide and not within the edge band. Marks are ink by
    Otsu's threshold; each one's median chroma is measured, so the scanner's
    slight color fringes on black print do not count. The edge band holds no
    content, but can hold a printer's color calibration strips."""
    ink, tints = _ink_and_tints(image)
    if _colored_fill(ink, tints, dpi):
        return True
    labels, _ = ndimage.label(ink, structure=EIGHT_NEIGHBORS)
    chroma = np.hypot(*np.moveaxis(tints, -1, 0))
    smallest = LEGIBLE_POINTS / POINTS_PER_INCH * dpi / COLOR_STEP
    band = edge_band(dpi) // COLOR_STEP
    for number, (rows, cols) in enumerate(ndimage.find_objects(labels), 1):
        if max(rows.stop - rows.start, cols.stop - cols.start) < smallest or band_edges(
            rows, cols, ink.shape, band
        ):
            continue
        mark = labels[rows, cols] == number
        if np.median(chroma[rows, cols][mark]) >= sheet.COLORED_CHROMA:
            return True
    return False


def has_colored_fill(image: Image.Image, dpi: int) -> bool:
    """Whether an area at least LEGIBLE_POINTS wide, not within the edge band,
    has a color throughout that is not the paper's. It can be too light to be
    ink, or part of a black drawing; the scanner's color fringes are thin."""
    return _colored_fill(*_ink_and_tints(image), dpi)


def _ink_and_tints(image: Image.Image) -> tuple[np.ndarray, np.ndarray]:
    """A side's ink by Otsu's threshold, and its CIELAB a* and b*, at half its
    resolution: plenty to tell a mark's color, and fast."""
    small = image.convert("RGB").reduce(COLOR_STEP)
    gray = np.asarray(small.convert("L"), dtype=np.float64)
    return gray <= threshold_otsu(gray), rgb2lab(np.asarray(small))[..., 1:]


def _colored_fill(ink: np.ndarray, tints: np.ndarray, dpi: int) -> bool:
    if ink.all():  # one tone: no paper beside it
        return False
    # averaged over neighbors, grain in the color evens out
    even = [ndimage.gaussian_filter(tints[..., i], 1) for i in range(2)]
    paper = np.median(tints[~ink], axis=0)
    apart = np.hypot(*(channel - level for channel, level in zip(even, paper)))
    fills = np.minimum(np.hypot(*even), apart) >= sheet.COLORED_CHROMA
    band = edge_band(dpi) // COLOR_STEP
    radius = ndimage.distance_transform_edt(fills[band:-band, band:-band])
    smallest = LEGIBLE_POINTS / POINTS_PER_INCH * dpi / COLOR_STEP
    return bool(2 * radius.max(initial=0) >= smallest)


def colorfulness(rgb: np.ndarray) -> float:
    """Hasler and Süsstrunk's colorfulness of an RGB image."""
    r, g, b = (rgb[..., i].astype(np.float64) for i in range(3))
    rg = r - g
    yb = (r + g) / 2 - b
    return float(np.hypot(rg.std(), yb.std()) + 0.3 * np.hypot(rg.mean(), yb.mean()))


def whitened(image: Image.Image, dpi: int) -> Image.Image:
    """image on white paper, as a document: the paper's brightness and tint,
    its folds and shadows included, divided out of each channel (as flatten
    does), and the paper's grain lifted to white; colored marks keep their
    color. Unchanged unless paper is at least PAPER_MAJORITY of the page:
    on a page with less paper than that, a picture's light parts would turn
    white."""
    # single precision: a 300 dpi page's channels take half the memory, and
    # gray levels need far less than float32's precision
    rgb = np.asarray(image.convert("RGB"), dtype=np.float32)
    gray = rgb.mean(axis=2)
    if gray.min() == gray.max():  # one tone: no paper to tell from ink
        return image
    level, noise = paper_tone(gray)
    # a document: paper, within its grain of its level, is most of the page;
    # light parts of a picture are not that close to it
    if (np.abs(gray - level) <= sheet.NOISE_SIGMAS * noise).mean() < PAPER_MAJORITY:
        return image
    # paper, shaded too (folds, shadows): the brighter class, but not what is
    # more colorful than the paper (a highlighter stroke, a pastel fill), nor
    # a pale shaded box
    lab = rgb2lab(rgb / sheet.WHITE)
    tint = np.median(
        lab[..., 1:][np.abs(gray - level) <= sheet.NOISE_SIGMAS * noise], axis=0
    )
    colored = np.hypot(*np.moveaxis(lab[..., 1:] - tint, -1, 0)) >= sheet.COLORED_CHROMA
    paper = (gray > threshold_otsu(gray)) & ~colored
    for box in shading.Shading(gray, dpi).boxes:
        paper[box.area][box.inside] = False
    if not paper.any():
        return image
    # paper: about sheet.WHITE, in gray levels as the noise is measured
    flat = rgb / np.maximum(paper_background(rgb, paper), 1.0) * sheet.WHITE
    level, noise = sheet.level_and_noise(flat.mean(axis=2)[paper])
    white = level - sheet.NOISE_SIGMAS * noise
    out = np.clip(flat / white * sheet.WHITE, 0, sheet.WHITE).astype(np.uint8)
    return Image.fromarray(out, "RGB").convert(image.mode)


def paper_tone(gray: np.ndarray) -> tuple[float, float]:
    """The paper's level, the most common tone of the brighter class by
    Otsu's threshold; and its grain, the noise between neighboring pixels
    there, which a picture's spread of tones does not widen."""
    bright = gray > threshold_otsu(gray)
    counts, _ = np.histogram(
        gray[bright], bins=sheet.WHITE + 1, range=(0, sheet.WHITE + 1)
    )
    level = float(np.argmax(counts)) + 0.5
    pairs = bright[:, 1:] & bright[:, :-1]
    steps = (gray[:, 1:] - gray[:, :-1])[pairs]
    # a difference of two pixels has sqrt(2) times one pixel's noise
    noise = sheet.MAD_TO_SIGMA * float(np.median(np.abs(steps))) / np.sqrt(2)
    return level, max(noise, sheet.QUANTIZATION_SIGMA)


def flatten(gray: np.ndarray) -> np.ndarray:
    """gray with the paper's own unevenness divided out, as background
    normalization does (Leptonica's pixBackgroundNorm): the paper's
    brightness is estimated from paper pixels only and interpolated under
    the ink (normalized convolution). Its scale is the page's: the farthest
    any ink pixel lies from paper, so every patch of ink is bridged."""
    values = gray.astype(np.float64)
    paper = values > threshold_otsu(values)
    if paper.all() or not paper.any():
        return values
    level = float(np.median(values[paper]))
    return values / np.maximum(paper_background(values, paper), 1.0) * level


def paper_background(values: np.ndarray, paper: np.ndarray) -> np.ndarray:
    """The paper's brightness everywhere: measured where paper is True,
    interpolated elsewhere (normalized convolution), at the scale of the
    farthest any other pixel lies from paper. values is H×W, or H×W×C with
    each channel interpolated alike."""
    reach = float(ndimage.distance_transform_edt(~paper).max())
    step = max(1, int(reach // BACKGROUND_SAMPLES_PER_SCALE))
    small_paper = paper[::step, ::step]
    sigma = max(reach / step, 1.0)
    weight = np.maximum(
        ndimage.gaussian_filter(small_paper.astype(np.float64), sigma),
        np.finfo(np.float64).tiny,
    )
    channels = values[..., np.newaxis] if values.ndim == 2 else values
    background = np.empty(channels.shape, dtype=np.float64)
    for channel in range(channels.shape[2]):
        small = channels[::step, ::step, channel]
        total = ndimage.gaussian_filter(np.where(small_paper, small, 0.0), sigma)
        background[..., channel] = np.asarray(
            Image.fromarray((total / weight).astype(np.float32), "F").resize(
                (values.shape[1], values.shape[0]), Image.Resampling.BILINEAR
            ),
            dtype=np.float64,
        )
    return background[..., 0] if values.ndim == 2 else background


def upscale(values: np.ndarray, factor: float) -> np.ndarray:
    """values resampled bicubically to factor times the pixels each way, as
    float32."""
    height, width = values.shape
    image = Image.fromarray(values.astype(np.float32), "F")
    size = (round(width * factor), round(height * factor))
    return np.asarray(image.resize(size, Image.Resampling.BICUBIC))


def binarized(image: Image.Image) -> np.ndarray:
    """image's ink by Otsu's threshold, for Tesseract's detections."""
    gray = np.asarray(image.convert("L"))
    return gray <= threshold_otsu(gray)


def osd(ink: np.ndarray, dpi: int) -> str | None:
    """Tesseract's orientation and script report on ink; None when it has
    too little text to tell."""
    try:
        return tesseract(ink, dpi, "--psm", TESSERACT_ORIENTATION)
    except subprocess.CalledProcessError as e:
        if TESSERACT_TOO_LITTLE_TEXT in (e.stderr or ""):
            return None
        raise


def readable_words(ink: np.ndarray, dpi: int, language: str) -> float:
    """Tesseract's expected number of correctly read words: the sum of its
    word confidences. Rewards both reading more words and reading them
    surely."""
    return sum(word_confidences(ink, dpi, language))


def word_confidences(ink: np.ndarray, dpi: int, language: str) -> list[float]:
    """Tesseract's confidence, up to 1, in each word it reads in ink."""
    return [
        float(word[TSV_CONFIDENCE]) / CONFIDENCE_SCALE
        for word in read_words(ink, dpi, language)
        if float(word[TSV_CONFIDENCE]) > 0
    ]


def read_words(
    ink: np.ndarray, dpi: int, language: str, layout: str = AUTOMATIC_LAYOUT
) -> list[dict[str, str]]:
    """Tesseract's table of the words it reads in ink."""
    tsv = tesseract(ink, dpi, "-l", language, "--psm", layout, "tsv")
    rows = csv.DictReader(io.StringIO(tsv), delimiter="\t", quoting=csv.QUOTE_NONE)
    return [row for row in rows if (row.get(TSV_TEXT) or "").strip()]


def readable_characters(words: list[dict[str, str]]) -> float:
    """Tesseract's expected number of correctly read letters and digits among
    read_words' words. Text read in the wrong direction or script comes out as
    many short words, some of them sure, which a count of words rewards."""
    return sum(
        float(word[TSV_CONFIDENCE])
        / CONFIDENCE_SCALE
        * sum(char.isalnum() for char in word[TSV_TEXT])
        for word in words
        if float(word[TSV_CONFIDENCE]) > 0
    )


def paragraphs(words: list[dict[str, str]]) -> list[str]:
    """The text of read_words' words, by paragraph."""
    found: dict[tuple[str, str], list[str]] = {}
    for word in words:
        found.setdefault((word["block_num"], word["par_num"]), []).append(
            word[TSV_TEXT]
        )
    return [" ".join(texts) for texts in found.values()]


def text_tilt(image: Image.Image) -> float | None:
    """How far the lines of text on image are turned, in radians
    counterclockwise, as Leptonica measures them; None where Leptonica's own
    deskew would leave the page as it is: too unsure (a page without lines of
    text), or already level."""
    skew = leptonica.find_skew(binarized(image))
    if skew.confidence < SKEW_CONFIDENCE or abs(skew.degrees) < SKEW_LEAST_DEGREES:
        return None
    return float(np.radians(skew.degrees))


def tesseract(ink: np.ndarray, dpi: int, *args: str) -> str:
    """Run Tesseract on an ink mask (True = ink) scanned at dpi; return its
    output."""
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "page.png")
        Image.fromarray(~ink).convert("1").save(path, dpi=(dpi, dpi))
        result = subprocess.run(
            [TESSERACT, path, "-", *args],
            capture_output=True,
            text=True,
            check=True,
            env={**os.environ, "OMP_THREAD_LIMIT": "1"},  # callers run several at once
            process_group=0,  # the app finishes its PDFs after a terminal's Ctrl-C
        )
    return result.stdout
