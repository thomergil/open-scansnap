"""The scans kept for review: the latest scan, so its pages can be stored
another way and its PDF made again (reviewwindow.py).

Each scan has a folder under the store's root containing:
- the raw sides as lossless PNG, so rebuilding repeats Automatic's
  decisions exactly;
- a thumbnail per side;
- each page made, keyed by its recipe, with a thumbnail and a result file;
- each side's show-through paint, keyed by the two crops it was measured
  from;
- RECORD: the PDF path, the scan's settings, each side's scan recipe and
  current recipe (if different), and the PDF's pages in order.

The store keeps the latest scan and any scans held open for review. keep
prunes the rest; prune also removes folders left half written by a crash.
Folders are private to the current user.
"""

import contextlib
import errno
import json
import logging
import math
import os
import shutil
import tempfile
import threading
import time
from collections.abc import Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import asdict, dataclass, replace
from itertools import repeat
from pathlib import Path

from PIL import Image

from . import config, files, job, logs, pages, sane, sheet, showthrough
from .options import Options, ScanMode

log = logging.getLogger(__name__)

RECORD = "scan.json"
SIDES, PAGES, THUMBS, PAINT = "sides", "pages", "thumbs", "paint"
SIDE_NAME, THUMB_NAME = "{:04d}.png", "{:04d}.png"
NEW_PREFIX = ".new-"  # being written or removed: not a scan in the store
THUMB_PIXELS = 240  # the longer side of a thumbnail
# Lossless and fast enough: 6.6 MB and 0.4 s for a 300 dpi letter side
# (measured on the iX500, 2026-11-23); zlib's level, 0-9
PNG_COMPRESSION = 6
# The most room one side takes in the store (its lossless side, page and
# thumbnail): keep refuses a scan when the disk has less free than this per side
SIDE_BYTES = 10_000_000
WRITERS = 4  # sides written at once
LAYOUT = 2  # store layout version; records without it are layout 1
LEFT_OUT_ERROR = "every page would be left out; the PDF stays as it is"


class OtherLayout(ValueError):
    """The record uses a layout this version cannot read.

    earlier is True for an older layout, which is pruned quietly; a newer
    layout is left alone for the newer version."""

    def __init__(self, message: str, earlier: bool):
        super().__init__(message)
        self.earlier = earlier


# These functions name every file in a scan's folder; nothing globs for them.
def side_image_path(folder: Path, number: int) -> Path:
    return folder / SIDES / SIDE_NAME.format(number)


def side_thumbnail_path(folder: Path, number: int) -> Path:
    return folder / THUMBS / THUMB_NAME.format(number)


def page_result_path(folder: Path, number: int, recipe: job.Recipe) -> Path:
    """Path of the JSON result for a side's page made by recipe.

    It holds the mode, method and page file name (null when blank). It is
    written last, so its existence means the page is complete."""
    return folder / PAGES / f"{number:04d}-{recipe.key}.json"


def page_path(folder: Path, number: int, recipe: job.Recipe, suffix: str) -> Path:
    """Path of a side's page made by recipe; suffix is .tif or .jpg.

    Written once, never overwritten."""
    return folder / PAGES / f"{number:04d}-{recipe.key}{suffix}"


def page_thumbnail_path(folder: Path, number: int, recipe: job.Recipe) -> Path:
    return folder / THUMBS / f"{number:04d}-{recipe.key}.png"


def paint_path(folder: Path, number: int, key: str) -> Path:
    """Path of a side's show-through paint PNG for the crop pair key.

    Written once, never overwritten."""
    return folder / PAINT / f"{number:04d}-{key}.png"


def paint_none_path(folder: Path, number: int, key: str) -> Path:
    """Path of a marker file meaning no show-through was found for key."""
    return folder / PAINT / f"{number:04d}-{key}.none"


def paint_key(crop: sheet.Crop | None, other: sheet.Crop | None) -> str:
    """Cache key for a side's paint, from its crop and its partner's crop."""
    return job.key_of(
        {
            "crop": None if crop is None else crop.record(),
            "other": None if other is None else other.record(),
        }
    )


def partner(number: int, sides: int) -> int | None:
    """Return the number of the other side of the same sheet.

    Sides come in front/back pairs. Returns None for an unpaired last side."""
    first = (number - 1) // job.SIDES_PER_SHEET * job.SIDES_PER_SHEET + 1
    if first + 1 > sides:
        return None
    return first + 1 if number == first else first


def other_crops(crops: list["sheet.Crop | None"]) -> list["sheet.Crop | None"]:
    """Return each side's partner's crop, or None for an unpaired side."""
    return [
        None if (other := partner(number, len(crops))) is None else crops[other - 1]
        for number in range(1, len(crops) + 1)
    ]


@dataclass(frozen=True)
class Scan:
    """One scan in the store."""

    folder: Path
    pdf: Path
    made: float  # when it was stored (time.time())
    options: Options  # the scan's settings
    sides: tuple[job.SideResult, ...]  # current results
    scan_recipes: tuple[job.Recipe, ...]  # recipes from the original scan
    pages: tuple[int, ...]  # side numbers in the PDF, in order

    @property
    def name(self) -> str:
        return self.folder.name

    def side_image(self, number: int) -> Path:
        """The side as the scanner sent it."""
        return side_image_path(self.folder, number)

    def side_thumbnail(self, number: int) -> Path:
        return side_thumbnail_path(self.folder, number)

    def page(self, number: int) -> Path | None:
        """The side's current page, or None when it is not in the PDF."""
        if number not in self.pages:
            return None
        return self.sides[number - 1].page

    def thumbnail(self, number: int) -> Path:
        """The thumbnail of the side's current page, or of the raw side when
        it is not in the PDF."""
        if number in self.pages:
            recipe = self.sides[number - 1].recipe
            return page_thumbnail_path(self.folder, number, recipe)
        return self.side_thumbnail(number)

    def choices(self) -> dict[int, job.Choice]:
        """Each side's choice, as a bridge to the window and make_pdf,
        which still speak choices (step 9 removes this): a side not in
        the PDF whose current result is not blank, LEAVE_OUT; else a side
        whose current recipe differs from its scan recipe, that recipe's
        mode; else no choice."""
        found: dict[int, job.Choice] = {}
        for side, scan_recipe in zip(self.sides, self.scan_recipes):
            if side.number not in self.pages and side.method != job.BLANK:
                found[side.number] = job.LEAVE_OUT
            elif side.recipe != scan_recipe:
                found[side.number] = side.recipe.options.mode
        return found


class Store:
    """The review folders under root.

    The PDF thread calls keep and make_pdf. The store's own page thread
    makes each requested page once (see page). hold, release and page are
    thread-safe. hold and prune share a lock, so prune never removes a scan
    that hold is opening."""

    def __init__(self, root: Path):
        self.root = root
        self._lock = threading.Lock()
        self._held: set[str] = set()
        # Single thread named "page" in the log, like "scanner" and "pdf".
        # thread_name_prefix would add "_0".
        self._pages = ThreadPoolExecutor(
            1, initializer=_name_thread, initargs=("page",)
        )
        # Pending and running page jobs (FIFO), keyed by (scan name, side
        # number, recipe key). A job is removed when its future is done.
        self._making: dict[tuple[str, int, str], Future] = {}
        self._making_lock = threading.Lock()

    def latest(self) -> Scan | None:
        scans = self.scans()
        return newest(scans)

    def scans(self) -> list[Scan]:
        """Every scan in the store; a folder that cannot be read is skipped."""
        return self._read_all()[0]

    def _read_all(self) -> tuple[list[Scan], set[str]]:
        """Return the readable scans and the names of folders in an older
        layout, which prune removes."""
        found: list[Scan] = []
        earlier: set[str] = set()
        for folder in self._folders():
            if folder.name.startswith(NEW_PREFIX):
                continue
            try:
                found.append(read(folder))
            except OtherLayout as e:
                if e.earlier:
                    earlier.add(folder.name)
                    log.debug("skipping an earlier layout, %s: %s", folder.name, e)
                else:
                    log.warning("cannot read the review of %s: %s", folder.name, e)
            except Exception as e:  # noqa: BLE001 - a damaged record is skipped, not fatal
                log.warning("cannot read the review of %s: %s", folder.name, e)
        return found, earlier

    def hold(self, scan: Scan) -> Scan | None:
        """Keep scan in the store while it is reviewed, even after newer
        scans are kept; return scan as stored now, or None when it is no
        longer in the store."""
        with self._lock:
            try:
                held = read(scan.folder)
            except Exception:  # noqa: BLE001 - gone, or no longer readable
                return None
            self._held.add(scan.name)
            return held

    def release(self, scan: Scan) -> None:
        with self._lock:
            self._held.discard(scan.name)

    def keep(
        self, pdf: Path, assembled: job.Assembled, batch: job.Batch, options: Options
    ) -> Scan:
        """Store a scan just made into pdf (job.finish's keep), then prune.
        Raises OSError when the store cannot take it (no room, or its folder
        is a link or another user's)."""
        files.private_dir(self.root)
        free = shutil.disk_usage(self.root).free
        if free < len(batch.sides) * SIDE_BYTES:
            raise OSError(errno.ENOSPC, "not enough free disk space to keep the scan")
        new = Path(tempfile.mkdtemp(prefix=NEW_PREFIX, dir=self.root))
        folder = None
        try:
            for part in (SIDES, PAGES, THUMBS, PAINT):
                (new / part).mkdir(mode=files.PRIVATE_DIR)
            others = other_crops([side.recipe.crop for side in assembled.sides])
            with ThreadPoolExecutor(WRITERS) as pool:  # map stops at the first failure
                kept = tuple(
                    pool.map(
                        keep_side,
                        repeat(new),
                        batch.sides,
                        assembled.sides,
                        others,
                        repeat(assembled.paints),
                    )
                )
            scan_recipes = tuple(side.recipe for side in kept)
            pages_in = tuple(side.number for side in assembled.pages)
            scan = Scan(
                new,
                pdf,
                time.time(),
                options,
                kept,
                scan_recipes,
                pages_in,
            )
            write(scan)
            folder = claim_folder(self.root, pdf.stem)
            new.rename(folder)  # onto the empty folder claimed
        except BaseException:
            shutil.rmtree(new, ignore_errors=True)
            if folder is not None and folder.is_dir():
                with contextlib.suppress(OSError):
                    folder.rmdir()  # still empty: the rename did not happen
            raise
        self.prune()
        # kept's page paths point under the renamed temporary folder, so
        # read the scan back from its final folder.
        return read(folder)

    def prune(self) -> None:
        """Remove every scan but those held and the latest whose PDF may
        still be there, and what a crash left half written; and the files
        files.replace_with left beside any scan's PDF when interrupted. Only
        the store's own folders go, never through a link, and never one
        whose record cannot be read (a later version of the app may read
        it); what cannot be removed is logged and left. The PDFs are looked
        at outside the lock: a slow drive does not hold up hold."""
        scans, earlier = self._read_all()
        present = {scan.name for scan in scans if pdf_may_exist(scan.pdf)}
        with self._lock:
            kept = [scan for scan in scans if scan.name in present]
            latest = newest(kept)
            keep = self._held | ({latest.name} if latest else set())
            doomed = []
            for folder in self._folders():
                try:
                    if folder.name.startswith(NEW_PREFIX):
                        doomed.append(folder)
                    elif folder.name in earlier or (
                        folder.name not in keep
                        and any(scan.folder == folder for scan in scans)
                    ):  # out of the store at once, under a name of its own
                        trash = Path(tempfile.mkdtemp(prefix=NEW_PREFIX, dir=self.root))
                        folder.rename(trash / folder.name)
                        doomed.append(trash)
                except OSError as e:
                    log.warning("cannot remove the review of %s: %s", folder.name, e)
        for scan in scans:
            if checked_pdf(scan.pdf) is None:
                continue
            try:
                for leftover in files.leftovers(scan.pdf):
                    leftover.unlink()
            except OSError as e:
                log.warning(
                    "cannot clear what was left beside %s: %s", scan.pdf.name, e
                )
        for trash in doomed:
            shutil.rmtree(
                trash,
                onexc=lambda *_, name=trash.name: log.warning("cannot remove %s", name),
            )

    def make_pdf(
        self,
        scan: Scan,
        recipes: Sequence[job.Recipe],
        in_pdf: Sequence[int],
        progress: job.Progress | None = None,
    ) -> Path:
        """Rebuild scan's PDF and atomically replace the old one.

        recipes has one recipe per side, in order. in_pdf lists the side
        numbers to include, in order; sides that come out blank are left
        out. Pages already in the store are reused, pending ones are
        awaited, and only missing ones are made. The record is updated
        afterwards.

        Raises sane.ScanError, leaving the PDF unchanged, when the PDF was
        moved or deleted, no page would remain, or building fails. Raises
        job.PdfSaved when the PDF was updated but the record was not."""
        changed = ", ".join(
            f"side {n}: {recipe.options.mode}"
            for n, (recipe, scan_recipe) in enumerate(
                zip(recipes, scan.scan_recipes), 1
            )
            if recipe != scan_recipe
        )
        with (
            logs.for_scan(scan.pdf.stem),
            logs.timed(
                log,
                f"making the PDF of sides {list(in_pdf)}"
                + (f", stored as chosen ({changed})" if changed else ""),
            ),
        ):
            return self._make_pdf(scan, recipes, in_pdf, progress)

    def _make_pdf(
        self,
        scan: Scan,
        recipes: Sequence[job.Recipe],
        in_pdf: Sequence[int],
        progress: job.Progress | None,
    ) -> Path:
        if not in_pdf:
            raise sane.ScanError(LEFT_OUT_ERROR)
        pdf = checked_pdf(scan.pdf)
        try:
            gone = pdf is None or pdf.is_symlink() or not pdf.is_file()
        except OSError as e:
            raise sane.ScanError(
                f"{scan.pdf.name} cannot be reached: {e.strerror}"
            ) from e
        if gone:
            raise sane.ScanError(
                f"{scan.pdf.name} was moved or deleted from {scan.pdf.parent}"
            )
        made = [
            self.page(scan, number, recipe) for number, recipe in enumerate(recipes, 1)
        ]
        waiting = [future for future in made if not future.done()]
        try:
            for waited, future in enumerate(waiting, 1):
                if progress is not None:
                    progress(waited, len(waiting))
                future.result()
            sides = tuple(future.result() for future in made)
            pages_in = tuple(n for n in in_pdf if sides[n - 1].page is not None)
            if not pages_in:
                raise sane.ScanError(LEFT_OUT_ERROR)
            job.make_pdf([sides[n - 1] for n in pages_in], pdf)
        except sane.ScanError:
            raise
        except Exception as e:
            raise sane.ScanError(job.describe(e)) from e
        try:
            write(replace(scan, sides=sides, pages=pages_in))
        except OSError as e:
            log.exception("the PDF is updated, but not its review")
            raise job.PdfSaved(
                f"Updated {pdf.name}, but its review could not follow ({e.strerror})",
                pdf,
            ) from e
        return pdf

    def page(self, scan: Scan, number: int, recipe: job.Recipe) -> Future:
        """Return a future for the side's page made by recipe.

        The future resolves to a job.SideResult. It is already done when
        the store has the page; otherwise it is the running job for it, or a
        new job on the page thread. Cancelling a job before it starts
        removes it, so a later request starts a new one. Jobs write only
        into the scan's folder, so they fail if the scan is pruned; call it
        only for held scans."""
        key = (scan.name, number, recipe.key)
        with self._making_lock:
            if page_result_path(scan.folder, number, recipe).is_file():
                done: Future = Future()
                done.set_result(read_result(scan.folder, number, recipe))
                return done
            making = self._making.get(key)
            # A cancelled job whose callback has not run yet is replaced.
            if making is not None and not making.cancelled():
                return making
            making = self._pages.submit(self._make_page, scan, number, recipe)
            self._making[key] = making
        # Outside the lock: if the job is already done, the callback runs
        # immediately and takes the lock itself.
        making.add_done_callback(lambda made: self._made(key, made))
        return making

    def _made(self, key: tuple[str, int, str], made: Future) -> None:
        with self._making_lock:
            if self._making.get(key) is made:
                del self._making[key]

    def _make_page(self, scan: Scan, number: int, recipe: job.Recipe) -> job.SideResult:
        """Rebuild the side from the raw scan using recipe's crop, paint and
        tilt, as job.measure_sheet does, then store and record its page."""
        with (
            logs.for_scan(scan.pdf.stem),
            logs.for_side(number),
            logs.timed(log, f"making side {number}'s page as {recipe.options.mode}"),
        ):
            raw = scan.side_image(number)
            dpi = job.resolution(raw)
            side = job.levelled(
                self._rebuilt(scan, number, recipe, raw, dpi),
                recipe.tilt,
                recipe.options,
                dpi,
            )
            with tempfile.TemporaryDirectory(
                prefix=NEW_PREFIX, dir=scan.folder
            ) as work:
                made = job.store_side(side, recipe, dpi, Path(work), number)
                return record_side(scan.folder, made)

    def _rebuilt(
        self, scan: Scan, number: int, recipe: job.Recipe, raw: Path, dpi: int
    ) -> job.SheetSide:
        """Crop the raw side by recipe and, if the recipe removes
        show-through, clean it with its paint."""
        cropped = cropped_side(raw, recipe.crop)
        other = partner(number, len(scan.sides))
        if other is None or not job.removes_show_through(recipe.options, True):
            return job.SheetSide(cropped)
        paint = self._paint(scan, number, recipe.crop, other, cropped, dpi)
        if paint is None:
            return job.SheetSide(cropped, cropped)
        return job.SheetSide(cropped, paint.apply(cropped))

    def _paint(
        self,
        scan: Scan,
        number: int,
        crop: "sheet.Crop | None",
        other: int,
        cropped: Image.Image,
        dpi: int,
    ) -> "showthrough.Paint | None":
        """Return the side's show-through paint against its partner other.

        Reads it from the store, or measures and stores it when the scan
        did not, for example for a Photo side changed to black and white."""
        other_crop = scan.sides[other - 1].recipe.crop
        key = paint_key(crop, other_crop)
        if paint_none_path(scan.folder, number, key).is_file():
            return None
        kept = paint_path(scan.folder, number, key)
        if kept.is_file():
            with Image.open(kept) as image:
                return showthrough.Paint(image.convert("RGBA"))
        with logs.timed(log, f"measuring side {number}'s show-through"):
            found = showthrough.find_paint(
                cropped, cropped_side(scan.side_image(other), other_crop), dpi
            )
        with tempfile.TemporaryDirectory(prefix=NEW_PREFIX, dir=scan.folder) as work:
            saved = None if found is None else job.save_paint(found, Path(work), number)
            keep_paint(scan.folder, number, crop, other_crop, saved)
        return found

    def _folders(self) -> list[Path]:
        """The store's folders: none when the store is a link or cannot be
        read, and never a link inside it."""
        try:
            if self.root.is_symlink() or not self.root.is_dir():
                return []
            return [
                folder
                for folder in self.root.iterdir()
                if folder.is_dir() and not folder.is_symlink()
            ]
        except OSError as e:
            log.warning("cannot read the scans kept for review: %s", e)
            return []


def _name_thread(name: str) -> None:
    threading.current_thread().name = name


def cropped_side(raw: Path, crop: "sheet.Crop | None") -> Image.Image:
    """Load the raw side as RGB and apply crop, as job.measure_sheet does."""
    with Image.open(raw) as image:
        image = image.convert("RGB")
    return image if crop is None else crop.apply(image)


def checked_pdf(pdf: Path) -> Path | None:
    """pdf when it can be a scan's PDF: an absolute path ending in .pdf."""
    return pdf if pdf.is_absolute() and pdf.suffix == job.PDF_SUFFIX else None


def pdf_may_exist(pdf: Path) -> bool:
    """False only when pdf is surely gone: its folder can be read and does
    not hold it. A folder out of reach (a drive not mounted, access denied)
    is no sign that the PDF was deleted."""
    try:
        os.stat(pdf)
        return True
    except FileNotFoundError:
        pass
    except OSError as e:  # out of reach, or a folder in its path is a file
        return e.errno != errno.ENOTDIR
    try:
        os.stat(pdf.parent)
    except OSError:
        return True  # its folder is out of reach: a drive not mounted
    return False


def keep_side(
    folder: Path,
    raw: Path,
    result: job.SideResult,
    other_crop: "sheet.Crop | None",
    paints: Mapping[int, Path | None],
) -> job.SideResult:
    """Store one side: the raw side as lossless PNG, its thumbnail, its
    page, and its paint if show-through was measured (present in paints).

    Every side gets a thumbnail, whether or not it is in the PDF."""
    kept = side_image_path(folder, result.number)
    with Image.open(raw) as image:
        image.save(kept, compress_level=PNG_COMPRESSION, dpi=image.info.get("dpi"))
    thumbnail(kept, side_thumbnail_path(folder, result.number))
    recorded = record_side(folder, result)
    if result.number in paints:
        paint = paints[result.number]
        keep_paint(folder, result.number, result.recipe.crop, other_crop, paint)
    return recorded


def record_side(folder: Path, result: job.SideResult) -> job.SideResult:
    """Move result's page into PAGES under its recipe key, then write its
    thumbnail and result file.

    The result file is written last, so its existence means the page is
    complete. Blank sides also get a result file. Whether the side is in
    the PDF is stored in the record, not here."""
    recipe, number = result.recipe, result.number
    target = page_result_path(folder, number, recipe)
    page = None
    if result.page is not None:
        page = page_path(folder, number, recipe, result.page.suffix)
        shutil.move(result.page, page)
        thumbnail(page, page_thumbnail_path(folder, number, recipe))
    files.replace_file(
        target,
        json.dumps(
            {
                "mode": result.mode,
                "method": result.method,
                "page": page.name if page is not None else None,
            }
        ).encode(),
        files.PRIVATE_FILE,
    )
    return job.SideResult(number, result.mode, result.method, page, recipe)


def keep_paint(
    folder: Path,
    number: int,
    crop: "sheet.Crop | None",
    other: "sheet.Crop | None",
    paint: Path | None,
) -> None:
    """Store a side's paint under its crop pair key, moving the file in.

    When paint is None, write a marker meaning nothing showed through.
    Existing files are never overwritten."""
    key = paint_key(crop, other)
    if paint is None:
        target = paint_none_path(folder, number, key)
        if not target.is_file():
            temporary = target.with_name(f"{NEW_PREFIX}{target.name}")
            temporary.touch()
            os.replace(temporary, target)
        return
    target = paint_path(folder, number, key)
    if target.is_file():
        paint.unlink()
        return
    temporary = target.with_name(f"{NEW_PREFIX}{target.name}")
    shutil.move(paint, temporary)
    os.replace(temporary, target)


def read_result(folder: Path, number: int, recipe: job.Recipe) -> job.SideResult:
    """Read the result written by record_side; raise OSError if missing."""
    result = json.loads(page_result_path(folder, number, recipe).read_text())
    page = None
    if result["page"] is not None:
        page = folder / PAGES / result["page"]
    return job.SideResult(
        number,
        pages.Mode(result["mode"]) if result["mode"] else None,
        str(result["method"]),
        page,
        recipe,
    )


def thumbnail(source: Path, target: Path) -> None:
    with Image.open(source) as image:
        image.draft("RGB", (THUMB_PIXELS, THUMB_PIXELS))  # JPEG: decode small
        small = image.convert("L" if image.mode in ("1", "L") else "RGB")
        small.thumbnail((THUMB_PIXELS, THUMB_PIXELS), Image.Resampling.BOX)
        small.save(target)


def choice_of(value: str | None) -> job.Choice | None:
    """A recorded choice; raises ValueError for one no side can have."""
    if value is None or value == job.LEAVE_OUT:
        return value
    return ScanMode(value)


def claim_folder(root: Path, stem: str) -> Path:
    """A new empty folder in root named after stem that no other scan has
    taken (as job.claim_path names PDFs)."""
    n = 1
    while True:
        folder = root / (stem if n == 1 else f"{stem}_{n}")
        try:
            folder.mkdir(mode=files.PRIVATE_DIR)
            return folder
        except FileExistsError:
            n += 1


def newest(scans: list[Scan]) -> Scan | None:
    """The scan stored last. One stored with a time still to come was
    stored while the clock ran ahead: it counts as the oldest, so a scan
    just stored is never pruned in its favor."""
    now = time.time()
    return max(
        scans,
        key=lambda scan: scan.made if scan.made <= now else -math.inf,
        default=None,
    )


def write(scan: Scan) -> None:
    record = {
        "layout": LAYOUT,
        config.VERSION_KEY: config.FORMAT,  # of the options; none before 0.1.2
        "pdf": str(scan.pdf),
        "made": scan.made,
        "options": asdict(scan.options),
        "sides": [
            side_record(result, scan_recipe)
            for result, scan_recipe in zip(scan.sides, scan.scan_recipes)
        ],
        "pages": list(scan.pages),
    }
    files.replace_file(
        scan.folder / RECORD, json.dumps(record, indent=1).encode(), files.PRIVATE_FILE
    )


def side_record(result: job.SideResult, scan_recipe: job.Recipe) -> dict:
    """Return a side's record entry.

    The current recipe is stored only when it differs from scan_recipe;
    read() falls back to scan_recipe otherwise."""
    entry = {"number": result.number, "scan_recipe": scan_recipe.record()}
    if result.recipe != scan_recipe:
        entry["recipe"] = result.recipe.record()
    return entry


def read(folder: Path) -> Scan:
    """Read the scan stored in folder.

    Raises OSError, ValueError, KeyError, TypeError, RecursionError or
    config.ConfigError when it cannot be read. ValueError includes
    OtherLayout for an older layout or settings format, and records written
    by a newer version."""
    parts = ("", SIDES, PAGES, THUMBS, PAINT, RECORD)
    if any((folder / part).is_symlink() for part in parts):
        raise ValueError(f"{folder.name} holds a link")
    record = json.loads((folder / RECORD).read_text())
    if not isinstance(record, dict):
        raise TypeError(f"{folder.name}: {RECORD} holds no record")
    layout = record.get("layout", 1)
    if layout != LAYOUT:
        raise OtherLayout(
            f"{folder.name} was recorded in layout {layout}", layout < LAYOUT
        )
    made = float(record["made"])
    if not math.isfinite(made):
        raise ValueError(f"{folder.name} was stored at no time: {made}")
    written = record.get(config.VERSION_KEY, 1)
    if type(written) is int and written > config.FORMAT:
        # made again here, its PDF would lose that version's settings: left
        # for it (a record that cannot be read is never pruned)
        raise ValueError(f"{folder.name} was recorded by a later version")
    where = str(folder / RECORD)
    options = config.scan_options(record["options"], written, where)
    if written < config.FORMAT:
        # Pages are keyed by recipes in the old options format, so upgraded
        # recipes would not find them. Prune it like an older layout.
        raise OtherLayout(
            f"{folder.name} was recorded in settings format {written}", True
        )
    sides: list[job.SideResult] = []
    scan_recipes: list[job.Recipe] = []
    for entry in record["sides"]:
        number = int(entry["number"])
        scan_recipe = job.Recipe.from_record(entry["scan_recipe"], written, where)
        recipe = (
            job.Recipe.from_record(entry["recipe"], written, where)
            if "recipe" in entry
            else scan_recipe
        )
        sides.append(read_result(folder, number, recipe))
        scan_recipes.append(scan_recipe)
    return Scan(
        folder,
        Path(record["pdf"]),
        made,
        options,
        tuple(sides),
        tuple(scan_recipes),
        tuple(int(n) for n in record["pages"]),
    )
