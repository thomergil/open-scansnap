"""One scan: every sheet in the feeder into one PDF. The command line and the
menu bar app both run it.

Every failure arrives as a sane.ScanError whose message says what happened
and, once sheets have gone through the scanner, where their sides are.
"""

import contextlib
import hashlib
import json
import logging
import math
import os
import re
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path

from ocrmypdf.exceptions import ExitCodeException
from PIL import Image

from . import (
    __version__,
    config,
    files,
    languages,
    logs,
    pages,
    pdf,
    sane,
    sheet,
    showthrough,
)
from .options import LANGUAGE_SEPARATOR, Options, ScanMode, ShowThrough

OUTPUT_NAME = "scan_%Y-%m-%d_%H%M%S"
PDF_SUFFIX = ".pdf"
RAW_SCAN = re.compile(r"scan_\d{4}-\d\d-\d\d_\d{6}")  # a folder named by OUTPUT_NAME
RAW_SCANS_KEPT = 20  # in debug mode; chosen: a scan's raw sides can take 100s of MB
OUTPUT_MODE = 0o644
SIDES_PREFIX = "openscansnap-sides-"
SIDES_PER_SHEET = 2  # sane.SCAN_OPTIONS scans both sides of every sheet, front first
FULL_TURN = 360  # degrees
BLANK = "blank"  # SideResult.method for a side dropped as blank
# zlib level (0-9) for paint PNGs, which are mostly transparent. A US Letter
# side with 2% painted saves in 0.05 s at 46 kB. Same tradeoff as review.py.
PNG_COMPRESSION = 6

log = logging.getLogger(__name__)


def key_of(value) -> str:
    """Return a short, stable hash key for JSON-serializable data.

    The key is the first 16 hex digits of the SHA-256 of the canonical JSON
    (sorted keys, no spaces), so equal values get equal keys."""
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()[:16]


@dataclass(frozen=True)
class Recipe:
    """Everything needed to rebuild one side's page from the raw scan.

    Applying the crop, show-through paint and levelling to the raw side, then
    storing it with options, reproduces the page."""

    # None when the scan does not crop (As scanned).
    crop: sheet.Crop | None
    # Text tilt of the cropped side in radians, counterclockwise. None when
    # the scan does not crop or the tilt could not be measured. It is
    # recorded for every mode but applied only when options.level_text.
    tilt: float | None
    # Quarter turn to make the side upright, in degrees clockwise. None means
    # pages.prepare detects it while storing.
    turn: int | None
    # The scan's settings with this side's mode, remove_blank and language.
    options: Options
    # Detected languages for PDF OCR. On failure, page preparation uses
    # languages.FALLBACK and this side adds no language to the PDF.
    told: str | None
    processing: str = field(default_factory=lambda: __version__)
    # Layout 1 lacks crop measurements. The page thread uses iX500
    # geometry for formats before 3.
    legacy_backing: bool | None = None

    def record(self) -> dict:
        """Return the recipe as plain JSON values (read by from_record).

        asdict keeps Options enums as enum objects; the JSON round trip turns
        them into plain strings."""
        return {
            "crop": None if self.crop is None else self.crop.record(),
            "tilt": self.tilt,
            "turn": self.turn,
            "options": json.loads(json.dumps(asdict(self.options))),
            "told": self.told,
            "processing": self.processing,
            "legacy_backing": self.legacy_backing,
        }

    @classmethod
    def from_record(cls, record: dict, written: int, where: str) -> "Recipe":
        """Rebuild a recipe from record().

        Options are parsed with config.scan_options. Raises
        config.ConfigError for an invalid option."""
        crop = record["crop"]
        return cls(
            None if crop is None else sheet.Crop.from_record(crop),
            record["tilt"],
            record["turn"],
            config.scan_options(record["options"], written, where),
            record["told"],
            record["processing"],
            record["legacy_backing"],
        )

    @property
    def key(self) -> str:
        """Hash of the recipe; equal recipes produce the same page and key."""
        return key_of(self.record())

    def stored_as(self, mode: ScanMode) -> "Recipe":
        """Return this recipe stored in mode, with blank removal off.

        A side given a mode in review is never dropped as blank."""
        return replace(
            self,
            processing=__version__,
            options=replace(self.options, mode=mode, remove_blank=False),
        )


@dataclass(frozen=True)
class SheetSide:
    """One side of a sheet, cropped to its paper: as scanned, and with the
    other side's show-through removed (cleaned) when the scan removes it.
    Measures and decisions read the cleaned side, where there is one, so
    the other side's print does not read as this side's own."""

    scanned: Image.Image
    cleaned: Image.Image | None = None

    @property
    def deciding(self) -> Image.Image:
        """The image measurements and decisions use: cleaned where there is
        one, else scanned."""
        return self.scanned if self.cleaned is None else self.cleaned

    def turned_level(self, tilt: float, band: int) -> "SheetSide":
        """Both images turned alike (sheet.turned_level), so a page made
        from one matches what was decided on the other."""
        return SheetSide(
            sheet.turned_level(self.scanned, tilt, band),
            None
            if self.cleaned is None
            else sheet.turned_level(self.cleaned, tilt, band),
        )

    def prepared(
        self, dpi: int, options: Options, turn: int | None
    ) -> "pages.Page | None":
        """The side's page (pages.prepare): made and judged from the side as
        scanned when options keep show-through (Photo, As scanned, or Keep),
        else judged on the cleaned side. When show_through is
        gray-and-color, a black and white page takes its ink from the side
        as scanned: its threshold drops faint show-through itself and keeps
        the letters lying on the other side's ink, which removal can
        erase."""
        show_through = options.in_effect().show_through
        if self.cleaned is None or show_through == ShowThrough.KEEP:
            return pages.prepare(self.scanned, dpi, options, turn)
        if show_through == ShowThrough.EVERY_PAGE:
            return pages.prepare(self.cleaned, dpi, options, turn)
        return pages.prepare(self.cleaned, dpi, options, turn, print_from=self.scanned)


@dataclass(frozen=True)
class SideResult:
    """The page a recipe produced for one side, or None when it is blank."""

    number: int  # its place in the scan, from 1
    mode: pages.Mode | None  # None when blank
    method: str  # how the mode was chosen, or BLANK
    page: Path | None  # None when blank
    recipe: Recipe

    @property
    def blank(self) -> bool:
        # Layout 1 also has no image for a side the user omitted.
        return self.page is None and self.method == BLANK


@dataclass(frozen=True)
class Assembled:
    """A batch's pages, ready to become its PDF."""

    sides: list[SideResult]  # one per side, in order
    # Side number -> PNG of its show-through paint in pages_dir. The value is
    # None when nothing showed through. Sides missing from the dict were not
    # measured (show-through kept, or a one-sided sheet).
    paints: dict[int, Path | None] = field(default_factory=dict)

    @property
    def pages(self) -> list[SideResult]:
        """The non-blank sides, in PDF order."""
        return [side for side in self.sides if side.page is not None]


class Cancelled(sane.ScanError):
    """The user stopped the scan (Ctrl-C) after sheets went through."""


class PdfSaved(sane.ScanError):
    """The PDF at path is saved, but what was to follow it failed."""

    def __init__(self, message: str, path: Path):
        super().__init__(message)
        self.path = path


@dataclass(frozen=True)
class Batch:
    """The sides of one scan, waiting to become a PDF. They live in sides_dir,
    outside any automatic cleanup: the sheets have left the feeder, so the
    sides survive any failure until they are in the PDF."""

    stem: str  # the PDF's name, from when the scan started
    sides_dir: Path
    sides: list[Path]
    stopped: sane.ScanStopped | None  # scanning failed after these sides
    model: sane.Model  # the scanner's


def run(
    out_dir: Path,
    options: Options,
    target: sane.Target,
    keep_raw: Path | None = None,
) -> Path:
    """Scan every sheet in the feeder of the scanner target into a new PDF
    in out_dir, as options say; return the PDF. With keep_raw, the raw
    sides are also copied to a folder named after the PDF there, before
    anything else happens to them."""
    return finish(scan(options, target, keep_raw), out_dir, options)


def scan(options: Options, target: sane.Target, keep_raw: Path | None = None) -> Batch:
    """The scanner's part: every sheet in the feeder, as raw sides. Checks
    first that the PDF can be made with options' language, before any paper
    moves."""
    # Automatic falls back to languages.FALLBACK where it cannot tell
    wanted = [languages.FALLBACK] if options.automatic_language else options.languages
    missing = pages.missing_languages(wanted)
    if missing:
        raise sane.MissingLanguages(
            f"Language data missing for text recognition: {', '.join(missing)}"
        )
    stem = time.strftime(OUTPUT_NAME)
    with logs.for_scan(stem):
        sides_dir = Path(tempfile.mkdtemp(prefix=SIDES_PREFIX))
        stopped = None
        try:
            with logs.timed(log, f"scanning on {target.device_name}"):
                sides = sane.scan(sides_dir, target)
        except sane.ScanStopped as e:
            sides, stopped = e.pages, e
        except KeyboardInterrupt:
            # An interrupt can arrive after scanimage exits but before
            # sane.scan returns its list of completed sides.
            sides = sane.completed_sides(sides_dir)
            if not sides:
                shutil.rmtree(sides_dir, ignore_errors=True)
                raise
            stopped = sane.ScanCancelled(sides)
        except BaseException:
            shutil.rmtree(sides_dir, ignore_errors=True)
            raise
        if keep_raw is not None and sides:
            try:
                copy_raw(sides, keep_raw, stem)
            except OSError as e:  # the scan itself is still to be saved
                log.warning("cannot keep the raw sides: %s", e)
    return Batch(stem, sides_dir, sides, stopped, target.model)


def copy_raw(sides: list[Path], keep_raw: Path, stem: str) -> None:
    """Copy the raw sides to a folder named stem in keep_raw, which keeps the
    last RAW_SCANS_KEPT scans. Raises OSError when it cannot."""
    files.private_dir(keep_raw)
    earlier = sorted(
        folder
        for folder in keep_raw.iterdir()
        if RAW_SCAN.fullmatch(folder.name) and not folder.is_symlink()
    )
    for folder in earlier[: 1 - RAW_SCANS_KEPT]:
        try:
            shutil.rmtree(folder)
        except OSError as e:
            log.warning("cannot remove %s: %s", folder, e)
    raw = keep_raw / stem
    raw.mkdir(mode=files.PRIVATE_DIR, exist_ok=True)
    try:
        for side in sides:
            shutil.copy2(side, raw / side.name)
    except OSError:  # a full disk: the PDF needs the space
        shutil.rmtree(raw, ignore_errors=True)
        raise
    log.info("raw sides kept in %s", raw)


# Progress callback: called with the step number (from 1) and the total
# number of steps (sheets in a scan, or pages in a review update).
Progress = Callable[[int, int], None]


def finish(
    batch: Batch,
    out_dir: Path,
    options: Options,
    progress: Progress | None = None,
    keep: Callable[[Path, Assembled, Batch, Options], None] | None = None,
) -> Path:
    """The rest, which needs no scanner: the batch's PDF in out_dir. keep, if
    given, is handed the PDF, its pages, the batch and options once the PDF
    is written, while the sides and pages still exist (review.Store.keep); a
    failure there is logged, the PDF stands. A batch whose scanning stopped
    partway raises PdfSaved: its PDF holds the sides scanned before."""
    with logs.for_scan(batch.stem), logs.timed(log, "making the PDF"):
        return _finish(batch, out_dir, options, progress, keep)


def _finish(
    batch: Batch,
    out_dir: Path,
    options: Options,
    progress: Progress | None,
    keep: Callable[[Path, Assembled, Batch, Options], None] | None,
) -> Path:
    stem, sides_dir, stopped = batch.stem, batch.sides_dir, batch.stopped
    path = None
    try:
        with tempfile.TemporaryDirectory() as pages_dir:
            assembled = assemble(
                dict(enumerate(batch.sides, 1)),
                Path(pages_dir),
                options,
                progress,
                model=batch.model,
            )
            if assembled.pages:
                out_dir.mkdir(parents=True, exist_ok=True)
                path = claim_path(out_dir, stem)
                try:
                    with logs.timed(log, "writing the PDF"):
                        make_pdf(assembled.pages, path)
                except BaseException:
                    with contextlib.suppress(OSError):  # the first error is told
                        path.unlink()
                    raise
                log.info("saved %s: %d pages", path, len(assembled.pages))
                if keep is not None:
                    try:
                        with logs.timed(log, "keeping the scan for review"):
                            keep(path, assembled, batch, options)
                    except Exception:
                        log.exception("cannot keep the scan for review")
    except KeyboardInterrupt:
        kept = keep_sides(sides_dir, out_dir, stem)
        raise Cancelled(f"Canceled. The scanned sides are in {kept}") from None
    except Exception as e:
        kept = keep_sides(sides_dir, out_dir, stem)
        reason = describe(e)
        if stopped:
            reason = f"{stopped}; then {reason}"
        raise sane.ScanError(f"{reason}. The scanned sides are in {kept}") from e
    shutil.rmtree(sides_dir, ignore_errors=True)
    if isinstance(stopped, sane.ScanCancelled):
        if path is None:
            raise Cancelled("Canceled. All scanned sides were blank.")
        raise Cancelled(f"Canceled. Saved the completed sides in {path}")
    if path is None:
        raise stopped or sane.ScanError("Every side was blank; nothing saved")
    if stopped:
        raise PdfSaved(
            f"{stopped}. The sides scanned before that are saved in {path}. "
            "Scan the other sheets again",
            path,
        )
    return path


def make_pdf(
    pages: list[SideResult],
    path: Path,
    *,
    before_replace: Callable[[Path], None] | None = None,
) -> None:
    """Write the PDF, let before_replace inspect it, then replace path."""
    # Pages differ only in mode, remove_blank and language, so the first
    # page's options decide the other PDF settings.
    options = replace(
        pages[0].recipe.options,
        language=pdf_languages([page.recipe.told for page in pages]),
    )

    def write(new: Path) -> None:
        pdf.write([page.page for page in pages], new, options)
        if before_replace is not None:
            before_replace(new)

    files.replace_with(path, write)


def describe(error: Exception) -> str:
    """A failure while making the PDF, in one line."""
    if isinstance(error, sane.ScanError):
        return str(error)
    if isinstance(error, subprocess.CalledProcessError):
        detail = (error.stderr or "").strip().splitlines()[-1:] or [
            f"exit status {error.returncode}"
        ]
        return f"{Path(error.cmd[0]).name} failed: {detail[0]}"
    if isinstance(error, ExitCodeException):
        return f"OCRmyPDF failed: {error}"
    if isinstance(error, OSError):
        return str(error)
    log.exception("making the PDF failed")
    return f"Making the PDF failed: {error!r}"


def assemble(
    sides: Mapping[int, Path],
    pages_dir: Path,
    options: Options,
    progress: Progress | None = None,
    *,
    model: sane.Model,
) -> Assembled:
    """Prepare each side as a page in pages_dir, dropping blank ones.

    sides maps each side's number in the scan to its image; they alternate
    front and back. Both sides of a sheet are processed together for
    cropping, show-through removal and orientation; model is the scanner's,
    which decides how the sheet is found. Each page is written as soon as it
    is ready to keep memory use low."""
    settings, options = options, options.in_effect()
    results, paints = [], {}
    installed = (
        set(pages.installed_languages()) if options.automatic_language else set()
    )
    last = max(sides)
    sheets = sorted({sheet_of(number, last) for number in sides}, key=min)
    for count, numbers in enumerate(sheets, 1):
        started = time.monotonic()
        if progress is not None:
            progress(count, len(sheets))
        sheet_sides = [sides[number] for number in numbers]
        dpi = resolution(sheet_sides[0])
        measured = measure_sheet(
            sheet_sides,
            numbers[0],
            dpi,
            settings,
            installed,
            model,
        )
        attempted = removes_show_through(options, len(numbers) == SIDES_PER_SHEET)
        for number, one in zip(numbers, measured):
            if attempted:
                paints[number] = (
                    None
                    if one.paint is None
                    else save_paint(one.paint, pages_dir, number)
                )
            with logs.for_side(number):
                result = store_side(one.side, one.recipe, dpi, pages_dir, number)
            results.append(result)
        log.info(
            "sheet %d of %d: %.1f s",
            count,
            len(sheets),
            time.monotonic() - started,
        )
    return Assembled(results, paints)


def pdf_languages(told: list[str | None]) -> str:
    """The languages a PDF is read in: every language told on its pages, in
    the order they came, each once. A page whose language could not be told
    (None) adds none; FALLBACK when no page told one."""
    found: dict[str, None] = {}
    for language in told:
        if language is not None:
            found.update(dict.fromkeys(language.split(LANGUAGE_SEPARATOR)))
    return LANGUAGE_SEPARATOR.join(found) or languages.FALLBACK


def sheet_of(number: int, sides: int) -> range:
    """The numbers of the sides on the same sheet as side number, of a scan
    of sides sides: two, or one when scanning stopped before the last back."""
    first = number - (number - 1) % SIDES_PER_SHEET
    return range(first, min(first + SIDES_PER_SHEET, sides + 1))


def cleaned_side(image: Image.Image, paint: showthrough.Paint | None) -> SheetSide:
    """The cropped side whose show-through is removed: paint covers it, None
    when nothing shows through."""
    return SheetSide(image, image if paint is None else paint.apply(image))


def removes_show_through(options: Options, paired: bool) -> bool:
    """Whether show-through removal applies to a side.

    True when options remove show-through and the sheet has both sides
    (paired), since removal is measured from the other side."""
    return paired and options.in_effect().show_through != ShowThrough.KEEP


def text_turn(side: Image.Image) -> float | None:
    """The angle side's text is turned by (radians, counterclockwise) when
    it is measurably askew (pages.text_tilt); None when level, without
    text, or not measurable."""
    try:
        tilt = pages.text_tilt(side)
    except sane.ScanError as e:  # without a measure, the side keeps the edges' turn
        log.warning("text tilt not measured: %s", e)
        return None
    return tilt


def resolution(side: Path) -> int:
    with Image.open(side) as image:
        if "dpi" not in image.info:
            raise sane.ScanError(
                f"{side.name} has no resolution; rebuild SANE (see docs/DEVELOPMENT.md)"
            )
        return round(image.info["dpi"][0])


def language_of(
    side: pages.Detection, options: Options, installed: set[str]
) -> str | None:
    """The Tesseract language(s) a side is read in: detected among installed
    when Automatic (languages.py), else the chosen ones; None when Automatic
    cannot tell."""
    if not options.automatic_language:
        return options.language
    if not pages.has_ink(side.image, side.dpi):  # blank: nothing to tell from
        return None
    found = languages.detect(side, installed)
    log.debug("detected language %s", found)
    return found


def sheet_turns(sides: list[pages.Detection], side_languages: list[str]) -> list[int]:
    """The turn that makes each side of a sheet upright, each read in its
    language. A side without text turns as the sheet does: its other side's
    turn, which the back sees mirrored (a quarter turn one way shows as a
    quarter turn the other)."""
    front, back = (
        pages.orientation(side, language)
        for side, language in zip(sides, side_languages)
    )
    if front is None and back is not None:
        front = -back % FULL_TURN
    elif back is None and front is not None:
        back = -front % FULL_TURN
    return [front or 0, back or 0]


def levelled(
    side: SheetSide, tilt: float | None, options: Options, dpi: int
) -> SheetSide:
    """Undo the text tilt if one was measured and options level text.

    Shared by the scan and review so both level sides identically."""
    if tilt is not None and options.level_text:
        return side.turned_level(tilt, pages.edge_band(dpi))
    return side


@dataclass(frozen=True)
class Measured:
    """A measured side, ready to store, with its paint and recipe."""

    side: SheetSide  # cropped, cleaned and levelled as the scan asks
    paint: showthrough.Paint | None
    recipe: Recipe


def measure_sheet(
    sheet_sides: list[Path],
    number: int,
    dpi: int,
    settings: Options,
    installed: set[str],
    model: sane.Model,
) -> list[Measured]:
    """Crop, clean, level and orient the sides of one sheet.

    sheet_sides is front then back. number is the 1-based number of the
    first side. installed lists the Tesseract languages available to
    automatic detection. model is the scanner's."""
    options = settings.in_effect()
    images: list[Image.Image] = []
    crops: list[sheet.Crop | None] = []
    for side_number, side in enumerate(sheet_sides, number):
        with logs.for_side(side_number), Image.open(side) as image:
            image = image.convert("RGB")
            crop = None
            if options.straighten:
                crop = sheet.find_crop(image, dpi, model.backing_beside)
                image = crop.apply(image)
            images.append(image)
            crops.append(crop)
    # Measure show-through from the uncleaned images of both sides.
    paints: list[showthrough.Paint | None] = [None] * len(images)
    if removes_show_through(options, len(images) == SIDES_PER_SHEET):
        front, back = images
        paints = [
            showthrough.find_paint(front, back, dpi),
            showthrough.find_paint(back, front, dpi),
        ]
        both = [cleaned_side(image, paint) for image, paint in zip(images, paints)]
    else:
        both = [SheetSide(image) for image in images]
    detections = [pages.Detection(side.deciding, dpi) for side in both]
    told = [language_of(side, options, installed) for side in detections]
    side_languages = [language or languages.FALLBACK for language in told]
    turns: list[int | None] = [None] * len(both)
    if options.upright and len(both) == SIDES_PER_SHEET:
        turns = sheet_turns(detections, side_languages)
    elif options.upright:  # one-sided sheet
        turns = [pages.orientation(detections[0], side_languages[0]) or 0]
    # Measure text tilt whenever the scan crops. Edge-based straightening is
    # only approximate, because edges can run off the scan or blend into
    # the backing. The tilt is measured in every mode so the recipe has it
    # if review later switches the side to a mode that levels text.
    # levelled() applies it only when the options ask.
    tilts: list[float | None] = [None] * len(both)
    for index, side_number in enumerate(range(number, number + len(both))):
        if not options.straighten:
            continue
        with logs.for_side(side_number):
            # lines of text on a sideways sheet run down the scan
            tilt = text_turn(pages.turned(both[index].deciding, turns[index] or 0))
        if tilt is not None:
            tilts[index] = tilt
            both[index] = levelled(both[index], tilt, settings, dpi)
    return [
        Measured(
            side,
            paint,
            Recipe(
                crop, tilt, turn, replace(settings, language=language), language_told
            ),
        )
        for side, paint, crop, tilt, turn, language, language_told in zip(
            both, paints, crops, tilts, turns, side_languages, told
        )
    ]


def store_side(
    side: SheetSide, recipe: Recipe, dpi: int, pages_dir: Path, number: int
) -> SideResult:
    """Prepare the side's page and save it to pages_dir, unless blank."""
    page = side.prepared(dpi, recipe.options, recipe.turn)
    if page is None:
        log.info("side %d: blank, dropped", number)
        return SideResult(number, None, BLANK, None, recipe)
    log.info(
        "side %d: %s (%s, %.0f words read), read in %s, turned %d°%s",
        number,
        page.mode,
        page.method,
        page.readable_words,
        recipe.options.language,
        recipe.turn or 0,
        ""
        if recipe.tilt is None or not recipe.options.level_text
        else f", text levelled by {math.degrees(recipe.tilt):.2f}°",
    )
    return SideResult(
        number,
        page.mode,
        page.method,
        pdf.save_page(page, pages_dir, number, recipe.options),
        recipe,
    )


def save_paint(paint: showthrough.Paint, pages_dir: Path, number: int) -> Path:
    """Save the paint's pixels as a PNG in pages_dir and return its path."""
    path = pages_dir / f"{number:04d}-paint.png"
    paint.pixels.save(path, compress_level=PNG_COMPRESSION)
    return path


def keep_sides(sides_dir: Path, out_dir: Path, stem: str) -> Path:
    """Move the scanned sides into a new folder in out_dir and return it; if
    out_dir cannot take them all, leave them where they are and return that.
    No side is removed before all are copied."""
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        kept = Path(tempfile.mkdtemp(prefix=f"{stem}_sides_", dir=out_dir))
    except OSError as e:
        log.warning("cannot keep the sides in %s: %s", out_dir, e)
        return sides_dir
    try:
        os.rename(sides_dir, kept)  # onto the empty folder: needs no free space
        return kept
    except OSError:
        pass  # another volume: copy
    try:
        shutil.copytree(sides_dir, kept, dirs_exist_ok=True)
    except OSError as e:
        log.warning("cannot copy the sides to %s: %s", kept, e)
        shutil.rmtree(kept, ignore_errors=True)
        return sides_dir
    shutil.rmtree(sides_dir, ignore_errors=True)
    return kept


def claim_path(directory: Path, stem: str) -> Path:
    """Create an empty file named after stem that no other scan has taken,
    and return it."""
    n = 1
    while True:
        suffix = "" if n == 1 else f"_{n}"
        path = directory / f"{stem}{suffix}{PDF_SUFFIX}"
        try:
            os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, OUTPUT_MODE))
            return path
        except FileExistsError:
            n += 1
