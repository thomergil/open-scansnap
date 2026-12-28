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
import hashlib
import json
import logging
import math
import os
import shutil
import stat
import tempfile
import threading
import time
from collections.abc import Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import asdict, dataclass, replace
from itertools import repeat
from pathlib import Path

from PIL import Image

from . import config, files, job, logs, pages, pdf, sane, sheet, showthrough
from .options import Options, ScanMode

log = logging.getLogger(__name__)

RECORD = "scan.json"
PENDING = "pending.json"
SIDES, PAGES, THUMBS, PAINT = "sides", "pages", "thumbs", "paint"
SIDE_NAME, THUMB_NAME = "{:04d}.png", "{:04d}.png"
NEW_PREFIX = ".new-"  # being written or removed: not a scan in the store
THUMB_PIXELS = 240  # the longer side of a thumbnail
# Lossless and fast enough: 6.6 MB and 0.4 s for a 300 dpi US Letter side
# (measured on the iX500, 2026-11-23); zlib's level, 0-9
PNG_COMPRESSION = 6
# The most room one side takes in the store (its lossless side, page and
# thumbnail): keep refuses a scan when the disk has less free than this per side
SIDE_BYTES = 10_000_000
WRITERS = 4  # sides written at once
LAYOUT = 2  # store layout version; records without it are layout 1
LEFT_OUT_ERROR = "every page would be left out; the PDF stays as it is"


def side_image_path(folder: Path, number: int) -> Path:
    return folder / SIDES / SIDE_NAME.format(number)


def side_thumbnail_path(folder: Path, number: int) -> Path:
    return folder / THUMBS / THUMB_NAME.format(number)


def page_result_path(folder: Path, number: int, recipe: job.Recipe) -> Path:
    """Path of the JSON result for a side's page made by recipe.

    It holds the mode, method and page file name (null when blank). It is
    written after the image and checked on the page thread."""
    return folder / PAGES / f"{number:04d}-{recipe.key}.json"


def page_path(folder: Path, number: int, recipe: job.Recipe, suffix: str) -> Path:
    """Path of a side's page made by recipe; suffix is .tif or .jpg.

    The recipe key includes the processing version."""
    return folder / PAGES / f"{number:04d}-{recipe.key}{suffix}"


def page_thumbnail_path(folder: Path, number: int, recipe: job.Recipe) -> Path:
    return folder / THUMBS / f"{number:04d}-{recipe.key}.png"


def paint_path(folder: Path, number: int, key: str) -> Path:
    """Path of a side's show-through paint PNG for the crop pair key.

    The paint key includes both crops and the processing version."""
    return folder / PAINT / f"{number:04d}-{key}.png"


def paint_none_path(folder: Path, number: int, key: str) -> Path:
    """Path of a marker file meaning no show-through was found for key."""
    return folder / PAINT / f"{number:04d}-{key}.none"


def paint_key(crop: sheet.Crop | None, other: sheet.Crop | None) -> str:
    """Cache key for a side's paint, from its crop and its partner's crop."""
    return job.key_of(
        {
            "processing": job.__version__,
            "crop": None if crop is None else crop.record(),
            "other": None if other is None else other.record(),
        }
    )


def partner(number: int, sides: int) -> int | None:
    """Return the number of the other side of the same sheet, or None for an
    unpaired last side."""
    return next((n for n in job.sheet_of(number, sides) if n != number), None)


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
    scan_pages: tuple[int, ...]  # included in the original scan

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

    def recipe_for(self, number: int, mode: ScanMode) -> job.Recipe:
        """Reuse the saved page for its mode. New previews use current processing."""
        current = self.sides[number - 1]
        if number in self.pages and mode == current.recipe.options.mode:
            return current.recipe
        original = self.scan_recipes[number - 1]
        if (
            mode == original.options.mode
            and number in self.scan_pages
            and number in self.pages
        ):
            return replace(original, processing=job.__version__)
        return original.stored_as(mode)

    def thumbnail(self, number: int) -> Path:
        """The thumbnail of the side's current page, or of the raw side when
        it is not in the PDF."""
        if number in self.pages:
            recipe = self.sides[number - 1].recipe
            if recipe.legacy_backing is None:
                return page_thumbnail_path(self.folder, number, recipe)
        return self.side_thumbnail(number)


class Store:
    """The review folders under root.

    The PDF thread calls keep and make_pdf. The store's own page thread
    makes each requested page once (see page). hold, release and page are
    thread-safe. hold and prune share a lock, so prune never removes a scan
    that hold is opening."""

    def __init__(self, root: Path):
        self.root = root
        self._lock = threading.Lock()
        self._updating = threading.Lock()  # Only the PDF and prune threads take this.
        self._held: set[str] = set()
        self._new: set[str] = set()  # folders that keep is still writing
        self._unreadable: set[str] = set()  # folders the log names already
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

    def needs_recovery(self) -> bool:
        return any((folder / PENDING).exists() for folder in self._folders())

    def scans(self, *, recover: bool = False) -> list[Scan]:
        """Skip unfinished updates unless a worker can recover them.
        Log unreadable records once because the app checks every minute."""
        found: list[Scan] = []
        for folder in self._folders():
            if folder.name.startswith(NEW_PREFIX):
                continue
            try:
                if (folder / PENDING).exists():
                    if not recover or not self._updating.acquire(blocking=False):
                        continue
                    try:
                        settle(folder)
                    finally:
                        self._updating.release()
                found.append(read(folder))
            except Exception as e:  # noqa: BLE001 - a damaged record is skipped, not fatal
                if folder.name not in self._unreadable:
                    self._unreadable.add(folder.name)
                    log.warning("cannot read the review of %s: %s", folder.name, e)
        return found

    def hold(self, scan: Scan) -> Scan | None:
        """Keep scan in the store while it is reviewed, even after newer
        scans are kept; return scan as stored now, or None when it is no
        longer in the store."""
        with self._lock:
            try:
                held = read(scan.folder)
            except Exception as e:  # noqa: BLE001 - gone, or no longer readable
                log.warning("cannot open %s for review: %s", scan.name, e)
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
        with self._lock:
            new = Path(tempfile.mkdtemp(prefix=NEW_PREFIX, dir=self.root))
            self._new.add(new.name)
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
        finally:
            with self._lock:
                self._new.discard(new.name)
        self.prune()
        # kept's page paths point under the renamed temporary folder, so
        # read the scan back from its final folder.
        return read(folder)

    def prune(self) -> None:
        """Remove every scan but those held and the latest whose PDF may
        still be there, and what a crash left half written. Only the store's
        own folders go, never through a link, and never one whose record
        cannot be read (a later version of the app may read it); what cannot
        be removed is logged and left. The PDFs are looked at outside the
        lock: a slow drive does not hold up hold."""
        scans = self.scans(recover=True)
        present = {scan.name for scan in scans if pdf_may_exist(scan.pdf)}
        with self._lock:
            kept = [scan for scan in scans if scan.name in present]
            latest = newest(kept)
            keep = self._held | ({latest.name} if latest else set())
            doomed = []
            for folder in self._folders():
                try:
                    if folder.name.startswith(NEW_PREFIX):
                        if folder.name not in self._new:
                            doomed.append(folder)
                    elif folder.name not in keep and any(
                        scan.folder == folder for scan in scans
                    ):  # out of the store at once, under a name of its own
                        trash = Path(tempfile.mkdtemp(prefix=NEW_PREFIX, dir=self.root))
                        folder.rename(trash / folder.name)
                        doomed.append(trash)
                except OSError as e:
                    log.warning("cannot remove the review of %s: %s", folder.name, e)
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
        numbers to include, in order. Rebuild damaged entries before
        replacing the PDF. If any selected side comes out blank, keep
        the previous PDF. Write the pending record before replacing the PDF,
        then rename it to scan.json.

        Raises sane.ScanError, leaving the PDF unchanged, when the PDF was
        moved or deleted, no page would remain, or building fails. If the
        replace lost the old PDF and could not put it back, the message
        says where to look for both (files.replace_with). Raises
        job.PdfSaved if the PDF was replaced but the rename failed."""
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
            self._updating,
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
        if len(recipes) != len(scan.sides):
            raise sane.ScanError("The scan has changed. Reopen it for review.")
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
        try:
            pages_in = page_numbers(list(in_pdf), len(scan.sides))
            selected = {n: self.page(scan, n, recipes[n - 1]) for n in pages_in}
            sides = list(scan.sides)
            for count, (number, future) in enumerate(selected.items(), 1):
                if progress is not None:
                    progress(count, len(selected))
                made = future.result()
                if made.page is None:
                    if len(pages_in) == 1:
                        raise sane.ScanError(LEFT_OUT_ERROR)
                    raise sane.ScanError(
                        f"Side {number} came out blank. The PDF is unchanged."
                    )
                sides[number - 1] = made
            updated = replace(scan, sides=tuple(sides), pages=pages_in)
            if (scan.folder / PENDING).exists():
                # A previous update may have replaced the PDF but not the record.
                settle(scan.folder)
            job.make_pdf(
                [sides[n - 1] for n in pages_in],
                pdf,
                before_replace=lambda new: write(updated, staged_pdf=new),
            )
        except sane.ScanError:
            raise
        except Exception as e:
            raise sane.ScanError(job.describe(e)) from e
        try:
            os.replace(scan.folder / PENDING, scan.folder / RECORD)
        except OSError as e:
            log.exception("the PDF is updated, but not its review")
            raise job.PdfSaved(
                f"Updated {pdf.name}, but its review could not follow ({e.strerror})",
                pdf,
            ) from e
        return pdf

    def page(self, scan: Scan, number: int, recipe: job.Recipe) -> Future:
        """Return a future for the side's page made by recipe.

        The page thread checks the files and rebuilds damaged entries.
        Concurrent requests share a future. Call only for held scans."""
        key = (scan.name, number, recipe.key)
        with self._making_lock:
            making = self._making.get(key)
            # A canceled job whose callback has not run yet is replaced.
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
        with logs.for_scan(scan.pdf.stem), logs.for_side(number):
            return self._load_page(scan, number, recipe)

    def _load_page(self, scan: Scan, number: int, recipe: job.Recipe) -> job.SideResult:
        check_files(scan.folder)
        other = partner(number, len(scan.sides))
        if scan.side_image(number).is_symlink() or (
            other and scan.side_image(other).is_symlink()
        ):
            raise ValueError("Linked scanner image")
        saved = scan.sides[number - 1]
        if saved.recipe == recipe and saved.page is not None:
            try:
                check_image(saved.page)
            except (OSError, ValueError) as error:
                log.warning("Cannot read the saved page: %s", error)
            else:
                if (
                    recipe.legacy_backing is not None
                    and recipe.options.automatic_language
                    and recipe.told is None
                ):
                    with Image.open(saved.page) as image:
                        side = pages.Detection(
                            image.convert("RGB"), job.resolution(saved.page)
                        )
                    told = job.language_of(
                        side, recipe.options, set(pages.installed_languages())
                    )
                    return replace(saved, recipe=replace(recipe, told=told))
                return saved
        if recipe.legacy_backing is not None:
            with logs.timed(log, "measuring a legacy scan"):
                recipe = self._measure_legacy(scan, number, recipe)
        recipe = replace(recipe, processing=job.__version__)
        try:
            return read_result(scan.folder, number, recipe)
        except FileNotFoundError:
            pass
        except (ValueError, KeyError, TypeError, OSError, RecursionError) as error:
            log.warning("Rebuilding side %d: %s", number, error)
        with logs.timed(log, f"making side {number}'s page as {recipe.options.mode}"):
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

    def _measure_legacy(
        self, scan: Scan, number: int, recipe: job.Recipe
    ) -> job.Recipe:
        numbers = job.sheet_of(number, len(scan.sides))
        paths = [scan.side_image(n) for n in numbers]
        installed = (
            set(pages.installed_languages())
            if scan.options.automatic_language
            else set()
        )
        model = (
            sane.Model(None, backing_beside=True)
            if recipe.legacy_backing
            else sane.MODELS["ScanSnap iX500"]
        )
        measured = job.measure_sheet(
            paths, numbers[0], job.resolution(paths[0]), scan.options, installed, model
        )
        result = measured[numbers.index(number)].recipe
        return replace(
            result, options=replace(recipe.options, language=result.options.language)
        )

    def _rebuilt(
        self, scan: Scan, number: int, recipe: job.Recipe, raw: Path, dpi: int
    ) -> job.SheetSide:
        """Crop the raw side by recipe and, if the recipe removes
        show-through, clean it with its paint."""
        cropped = cropped_side(raw, recipe.crop)
        other = partner(number, len(scan.sides))
        if other is None or not job.removes_show_through(recipe.options, True):
            return job.SheetSide(cropped)
        return job.cleaned_side(
            cropped, self._paint(scan, number, recipe.crop, other, cropped, dpi)
        )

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
        partner_recipe = scan.sides[other - 1].recipe
        other_crop = partner_recipe.crop
        if (
            partner_recipe.legacy_backing is not None
            and scan.options.in_effect().straighten
        ):
            other_crop = sheet.find_crop(
                cropped_side(scan.side_image(other), None),
                dpi,
                partner_recipe.legacy_backing,
            )
        key = paint_key(crop, other_crop)
        marker = paint_none_path(scan.folder, number, key)
        if not marker.is_symlink() and marker.is_file():
            return None
        kept = paint_path(scan.folder, number, key)
        if not kept.is_symlink() and kept.is_file():
            try:
                with Image.open(kept) as image:
                    if image.size == cropped.size:
                        return showthrough.Paint(image.convert("RGBA"))
            except OSError as error:
                log.warning("Cannot read the correction for side %d: %s", number, error)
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

    The result file is written last, including for blank sides. Whether the side is in
    the PDF is stored in the record, not here."""
    recipe, number = result.recipe, result.number
    target = page_result_path(folder, number, recipe)
    page = None
    if result.page is not None:
        page = page_path(folder, number, recipe, result.page.suffix)
        # Never copy through an existing link, even across volumes.
        with tempfile.TemporaryDirectory(dir=page.parent) as work:
            staged = Path(work) / page.name
            shutil.move(result.page, staged)
            os.replace(staged, page)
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
    """Save the correction or a marker if nothing showed through."""
    key = paint_key(crop, other)
    (folder / PAINT).mkdir(mode=files.PRIVATE_DIR, exist_ok=True)
    marker = paint_none_path(folder, number, key)
    target = paint_path(folder, number, key)
    if paint is None:
        files.replace_file(marker, b"", files.PRIVATE_FILE)
        target.unlink(missing_ok=True)
    else:
        files.replace_file(target, paint.read_bytes(), files.PRIVATE_FILE)
        marker.unlink(missing_ok=True)


def stored_page(
    folder: Path, number: int, recipe: job.Recipe, mode: pages.Mode | None
) -> Path | None:
    if mode is None:
        return None
    suffix = pdf.page_suffix(mode)
    if recipe.legacy_backing is not None:
        path = folder / PAGES / f"{number:04d}{suffix}"
    else:
        path = page_path(folder, number, recipe, suffix)
    if path.is_symlink():
        raise ValueError(f"Linked page for side {number}")
    return path


def check_image(page: Path) -> None:
    if page.is_symlink() or not page.is_file():
        raise ValueError("Missing or unsafe page")
    with Image.open(page) as image:
        image.load()


def read_result(folder: Path, number: int, recipe: job.Recipe) -> job.SideResult:
    target = page_result_path(folder, number, recipe)
    if target.is_symlink():
        raise ValueError("Linked page result")
    if target.exists() and not target.is_file():
        raise ValueError("Invalid page result")
    result = json.loads(target.read_text())
    mode = pages.Mode(result["mode"]) if result["mode"] is not None else None
    page = stored_page(folder, number, recipe, mode)
    if result["page"] != (page.name if page else None):
        raise ValueError("Unexpected page name")
    if not isinstance(result["method"], str):
        raise TypeError("Invalid page processing method")
    if page:
        check_image(page)
    elif not recipe.options.remove_blank or result["method"] != job.BLANK:
        raise ValueError("Unexpected blank page")
    return job.SideResult(number, mode, result["method"], page, recipe)


def thumbnail(source: Path, target: Path) -> None:
    with Image.open(source) as image:
        image.draft("RGB", (THUMB_PIXELS, THUMB_PIXELS))  # JPEG: decode small
        small = image.convert("L" if image.mode in ("1", "L") else "RGB")
        small.thumbnail((THUMB_PIXELS, THUMB_PIXELS), Image.Resampling.BOX)
        with tempfile.TemporaryDirectory(dir=target.parent) as work:
            staged = Path(work) / target.name
            small.save(staged)
            os.replace(staged, target)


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


def pdf_digest(path: Path) -> str:
    # Avoid blocking on a FIFO before fstat. file_digest needs a blocking stream.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("Not a regular PDF file")
        os.set_blocking(fd, True)
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write(scan: Scan, *, staged_pdf: Path | None = None) -> None:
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
        "scan_pages": list(scan.scan_pages),
    }
    name = RECORD
    if staged_pdf is not None:
        record["pdf_sha256"] = pdf_digest(staged_pdf)
        name = PENDING
    files.replace_file(
        scan.folder / name, json.dumps(record, indent=1).encode(), files.PRIVATE_FILE
    )


def side_record(result: job.SideResult, scan_recipe: job.Recipe) -> dict:
    """Return a side's record entry.

    The current recipe is stored only when it differs from scan_recipe;
    read() falls back to scan_recipe otherwise."""
    entry = {
        "number": result.number,
        "scan_recipe": scan_recipe.record(),
        "mode": result.mode,
        "method": result.method,
    }
    if result.recipe != scan_recipe:
        entry["recipe"] = result.recipe.record()
    return entry


def check_files(folder: Path) -> None:
    if any(
        (folder / part).is_symlink()
        for part in ("", SIDES, PAGES, THUMBS, PAINT, RECORD, PENDING)
    ):
        raise ValueError(f"{folder.name} holds a link")


def page_numbers(numbers: list, count: int) -> tuple[int, ...]:
    if (
        not isinstance(numbers, list)
        or any(type(n) is not int or not 1 <= n <= count for n in numbers)
        or len(set(numbers)) != len(numbers)
    ):
        raise ValueError("Invalid PDF page list")
    return tuple(numbers)


def settle(folder: Path) -> None:
    """Resolve an interrupted update on a worker before reusing pending.json."""
    pending = folder / PENDING
    check_files(folder)
    try:
        data = pending.read_text()
    except FileNotFoundError:
        return
    current = read_record(folder, json.loads((folder / RECORD).read_text()))
    proposed = json.loads(data)
    updated = read_record(folder, proposed)
    if updated.pdf != current.pdf or updated.made != current.made:
        raise ValueError("Pending review belongs to another scan")
    try:
        matches = pdf_digest(current.pdf) == proposed["pdf_sha256"]
    except FileNotFoundError:
        if pdf_may_exist(current.pdf):
            raise  # The drive is unavailable. Keep both records for the next try.
        matches = False
    if matches:
        os.replace(pending, folder / RECORD)
    else:
        pending.unlink()


def read(folder: Path) -> Scan:
    """Only complete, recognized records can be opened or pruned."""
    check_files(folder)
    if (folder / PENDING).exists():
        raise ValueError("Review update unfinished")
    return read_record(folder, json.loads((folder / RECORD).read_text()))


def read_record(folder: Path, record: dict) -> Scan:
    where = str(folder / RECORD)
    if not isinstance(record, dict):
        raise TypeError(f"{folder.name}: {RECORD} holds no record")
    written = record.get(config.VERSION_KEY, 1)
    if type(written) is int and written > config.FORMAT:
        raise ValueError(f"{folder.name} was recorded by a later version")
    options = config.scan_options(record["options"], written, where)
    layout = record.get("layout", 1)
    if type(layout) is not int or layout not in (1, LAYOUT):
        raise ValueError("Unknown review layout")
    made = float(record["made"])
    if not math.isfinite(made):
        raise ValueError(f"{folder.name} was stored at no time: {made}")
    path = checked_pdf(Path(record["pdf"]))
    if path is None:
        raise ValueError("Invalid PDF path")
    entries = record["sides"]
    if not isinstance(entries, list) or not entries:
        raise ValueError("Missing scan sides")
    sides = []
    originals = []
    for number, entry in enumerate(entries, 1):
        if type(entry["number"]) is not int or entry["number"] != number:
            raise ValueError("Scan sides must be consecutive")
        raw = side_image_path(folder, number)
        if raw.is_symlink() or not raw.is_file():
            raise ValueError(f"Missing or unsafe scan side {number}")
        if side_thumbnail_path(folder, number).is_symlink():
            raise ValueError("Linked thumbnail")
        if layout == 1:
            backing = False if written < 3 else record["model"]["backing_beside"]
            original = job.Recipe(
                None,
                None,
                None,
                options,
                None if options.automatic_language else options.language,
                legacy_backing=backing,
            )
            choice = entry["choice"]
            recipe = (
                original
                if choice in (None, "leave-out")
                else original.stored_as(ScanMode(choice))
            )
        else:
            original = job.Recipe.from_record(entry["scan_recipe"], written, where)
            recipe = (
                job.Recipe.from_record(entry["recipe"], written, where)
                if "recipe" in entry
                else original
            )
        mode = pages.Mode(entry["mode"]) if entry["mode"] is not None else None
        page = stored_page(folder, number, recipe, mode)
        if page_thumbnail_path(folder, number, recipe).is_symlink():
            raise ValueError("Linked page thumbnail")
        sides.append(job.SideResult(number, mode, entry["method"], page, recipe))
        originals.append(original)
    if layout == 1:
        selected = tuple(s.number for s in sides if s.page)
        initial = tuple(n for n in selected if entries[n - 1]["choice"] is None)
    else:
        selected = page_numbers(record["pages"], len(sides))
        initial = page_numbers(record["scan_pages"], len(sides))
    for number in selected:
        page = sides[number - 1].page
        if page is None or not page.is_file():
            raise ValueError("A PDF page has no image")
    return Scan(
        folder, path, made, options, tuple(sides), tuple(originals), selected, initial
    )
