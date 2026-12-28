"""The review store: the latest scan kept, its PDF made again as chosen."""

import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from unittest import mock

import numpy as np
import pypdfium2
import test_sheet
from hypothesis import example, given
from hypothesis import strategies as st
from PIL import Image, ImageDraw

from openscansnap import config, files, job, pages, pdf, review, sane, showthrough
from openscansnap.options import ScanMode

DPI = 300
IX500 = sane.MODELS["ScanSnap iX500"]
SIZE = (850, 1100)  # pixels: small sides keep the store's writes quick


def side(path: Path, tone: int) -> Path:
    Image.new("RGB", SIZE, (tone, tone, tone)).save(path, dpi=(DPI, DPI))
    return path


MARK = (200, 300, 650, 800)  # a black box drawn on one kept side


def mark(scan: review.Scan, number: int) -> Image.Image:
    """Draw MARK on side number of scan, as stored; the side as marked."""
    path = scan.side_image(number)
    with Image.open(path) as image:
        marked = image.convert("RGB")
    ImageDraw.Draw(marked).rectangle(MARK, fill="black")
    marked.save(path, dpi=(DPI, DPI))
    return marked


def keep(store: review.Store, tmp: Path, stem="scan_1", sides=2) -> review.Scan:
    """A scan of sides, made in tmp, the last side left out as blank, kept in
    store."""
    made = tmp / stem
    (made / "sides").mkdir(parents=True)
    (made / "pages").mkdir()
    options = replace(config.default_options(), language="eng")
    recipe = job.Recipe(None, None, None, options, "eng")
    scanned, results = [], []
    for number in range(1, sides + 1):
        scanned.append(side(made / "sides" / f"page{number:04d}.tif", 200))
        if number < sides:
            page = made / "pages" / f"{number:04d}.jpg"
            Image.new("RGB", SIZE, "white").save(page, dpi=(DPI, DPI))
            results.append(
                job.SideResult(number, pages.Mode.COLOR, "colorful", page, recipe)
            )
        else:
            results.append(job.SideResult(number, None, job.BLANK, None, recipe))
    assembled = job.Assembled(results)
    batch = job.Batch(stem, made / "sides", scanned, None, IX500)
    pdf = tmp / f"{stem}.pdf"
    pdf.write_bytes(b"the first PDF")
    return store.keep(pdf, assembled, batch, options)


class StoredScan(unittest.TestCase):
    """A store in a temporary folder, and scans to keep in it."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.store = review.Store(self.tmp / "review")
        self.options = replace(config.default_options(), language="eng")

    def keep(self, stem="scan_1", sides=2) -> review.Scan:
        return keep(self.store, self.tmp, stem, sides)


class StoreTest(StoredScan):
    def test_a_kept_scan_reads_back_whole(self):
        kept = self.keep()
        self.assertEqual(self.store.latest(), kept)
        self.assertEqual([s.mode for s in kept.sides], [pages.Mode.COLOR, None])
        for number in (1, 2):
            self.assertTrue(kept.side_image(number).is_file())
            self.assertTrue(kept.thumbnail(number).is_file())
        self.assertIsNotNone(kept.page(1))
        self.assertIsNone(kept.page(2))  # left out: no page
        with Image.open(kept.side_image(1)) as image:  # the scanner's, unchanged
            self.assertEqual(image.getpixel((5, 5)), (200, 200, 200))

    def test_a_kept_scan_reads_back_with_its_recipes(self):
        recipe = job.Recipe(None, None, None, self.options, "eng")
        kept = self.keep()
        self.assertEqual(kept.scan_recipes, (recipe, recipe))
        self.assertEqual(kept.pages, (1,))  # Side 2 is blank.
        again = review.read(kept.folder)
        self.assertEqual(again.scan_recipes, kept.scan_recipes)
        self.assertEqual(again.pages, kept.pages)
        self.assertEqual([s.mode for s in again.sides], [s.mode for s in kept.sides])

    def test_a_kept_scans_measured_paint_is_stored(self):
        front, back = self.tmp / "front.tif", self.tmp / "back.tif"
        side(front, 200)
        side(back, 200)
        pixels = Image.new("RGBA", SIZE, (0, 0, 0, 0))
        ImageDraw.Draw(pixels).rectangle((10, 10, 40, 40), fill=(0, 0, 0, 255))
        paint = showthrough.Paint(pixels)
        pages_dir = self.tmp / "made"
        pages_dir.mkdir()
        with mock.patch.object(showthrough, "find_paint", side_effect=[paint, None]):
            assembled = job.assemble(
                {1: front, 2: back}, pages_dir, self.options, model=IX500
            )
        batch = job.Batch("scan_1", self.tmp, [front, back], None, IX500)
        pdf_path = self.tmp / "scan_1.pdf"
        pdf_path.write_bytes(b"pdf")
        kept = self.store.keep(pdf_path, assembled, batch, self.options)
        found = (kept.folder / review.PAINT).iterdir()
        painted = {p.suffix: p for p in found}
        self.assertEqual(set(painted), {".png", ".none"})
        with Image.open(painted[".png"]) as image:
            self.assertEqual(image.getpixel((25, 25)), (0, 0, 0, 255))

    def test_unrecognized_records_survive_pruning(self):
        kept = self.keep()
        record = kept.folder / review.RECORD
        data = json.loads(record.read_text())
        for invalid in (
            {},
            {"version": 999},
            {k: v for k, v in data.items() if k != "layout"},
            dict(data, pages=[2]),
            dict(data, pages=[1, 1]),
            dict(data, pages=[0]),
            dict(data, pages=[3]),
            dict(data, sides=data["sides"][::-1]),
        ):
            with self.subTest(keys=list(invalid), pages=invalid.get("pages")):
                record.write_text(json.dumps(invalid))
                self.assertIsNone(self.store.latest())
                self.store.prune()
                self.assertTrue(kept.side_image(1).is_file())

    def legacy_scan(self, language="eng"):
        kept = self.keep()
        record = kept.folder / review.RECORD
        data = json.loads(record.read_text())
        del data["layout"], data["pages"]
        data["options"]["language"] = language
        data["version"] = 2
        data["sides"] = [
            {"number": s.number, "mode": s.mode, "method": s.method, "choice": None}
            for s in kept.sides
        ]
        data["sides"][0]["choice"] = ScanMode.COLOR
        data["sides"][1].update(choice="leave-out", method="left out")
        kept.page(1).rename(kept.folder / review.PAGES / "0001.jpg")
        shutil.rmtree(kept.folder / review.PAINT)
        record.write_text(json.dumps(data))
        return self.store.latest()

    def test_legacy_automatic_recovers_ocr_language_without_replacing_the_page(self):
        scan = self.legacy_scan("auto")
        with (
            mock.patch.object(job, "language_of", return_value="nld"),
            mock.patch.object(pdf, "write", side_effect=write_pdf) as writer,
        ):
            self.store.make_pdf(scan, [s.recipe for s in scan.sides], [1])
        self.assertEqual(writer.call_args.args[2].language, "nld")
        saved = self.store.latest()
        self.assertEqual(saved.page(1), scan.page(1))
        self.assertEqual(saved.sides[0].recipe.told, "nld")

    def test_legacy_ix500_record_opens_and_remakes(self):
        scan = self.legacy_scan()
        self.assertFalse(scan.sides[1].blank)
        self.assertEqual(scan.scan_pages, ())
        with mock.patch.object(job, "measure_sheet", side_effect=AssertionError):
            self.assertEqual(
                self.store.page(scan, 1, scan.sides[0].recipe).result(10), scan.sides[0]
            )
        with (
            mock.patch.object(pdf, "write", side_effect=write_pdf),
            mock.patch.object(job, "measure_sheet", wraps=job.measure_sheet) as measure,
        ):
            self.store.make_pdf(
                scan,
                [scan.scan_recipes[0].stored_as(ScanMode.GRAY), scan.scan_recipes[1]],
                [1],
            )
        self.assertEqual(measure.call_args.args[-1], IX500)
        self.assertEqual(self.store.latest().sides[0].mode, pages.Mode.GRAY)

    def test_only_the_latest_and_held_scans_stay(self):
        first = self.keep("scan_1")
        self.store.hold(first)
        second = self.keep("scan_2")
        third = self.keep("scan_3")
        self.assertEqual(
            {scan.name for scan in self.store.scans()}, {first.name, third.name}
        )
        self.store.release(first)
        self.store.prune()
        self.assertEqual([scan.name for scan in self.store.scans()], [third.name])
        self.assertFalse(second.folder.exists())

    def test_a_half_written_scan_is_cleared(self):
        self.keep()
        leftover = self.store.root / f"{review.NEW_PREFIX}x"
        leftover.mkdir()
        self.store.prune()
        self.assertFalse(leftover.exists())

    def test_the_store_is_private(self):
        self.store.root.mkdir(mode=0o755)  # made wider before: tightened
        kept = self.keep()
        self.assertEqual(self.store.root.stat().st_mode & 0o777, files.PRIVATE_DIR)
        record = kept.folder / review.RECORD
        self.assertEqual(record.stat().st_mode & 0o777, files.PRIVATE_FILE)

    def test_the_scanners_sides_are_kept_losslessly(self):
        folder = self.tmp / "scan"
        for part in (review.SIDES, review.PAGES, review.THUMBS):
            (folder / part).mkdir(parents=True)
        noise = np.random.default_rng(0).integers(0, 256, (400, 300, 3), dtype=np.uint8)
        scanned = self.tmp / "page0001.tif"
        Image.fromarray(noise).save(scanned, dpi=(DPI, DPI))
        recipe = job.Recipe(None, None, None, self.options, "eng")
        review.keep_side(
            folder, scanned, job.SideResult(1, None, job.BLANK, None, recipe), None, {}
        )
        with Image.open(folder / review.SIDES / "0001.png") as kept:
            self.assertEqual(kept.format, "PNG")
            np.testing.assert_array_equal(np.asarray(kept), noise)
            self.assertEqual(round(kept.info["dpi"][0]), DPI)

    def test_a_scan_is_not_kept_without_room_for_it(self):
        room = mock.Mock(free=review.SIDE_BYTES)  # room for one side of two
        with (
            mock.patch.object(review.shutil, "disk_usage", return_value=room),
            self.assertRaises(OSError),
        ):
            self.keep()
        self.assertEqual(self.store.scans(), [])

    def test_a_scan_whose_pdf_was_deleted_goes(self):
        kept = self.keep()
        kept.pdf.unlink()
        self.store.prune()
        self.assertEqual(self.store.scans(), [])

    def test_a_scan_no_longer_stored_cannot_be_held(self):
        first = self.keep("scan_1")
        self.keep("scan_2")  # first pruned
        self.assertIsNone(self.store.hold(first))

    def test_only_the_stores_own_folders_are_pruned(self):
        self.keep()
        theirs = self.store.root / "notes"
        theirs.mkdir()
        self.store.prune()
        self.assertTrue(theirs.is_dir())

    def test_a_record_that_cannot_be_read_is_logged_once(self):
        (self.keep().folder / review.RECORD).write_text("not json")
        with self.assertLogs("openscansnap.review", "WARNING") as logged:
            for _ in range(3):
                self.assertEqual(self.store.scans(), [])
        self.assertEqual(len(logged.output), 1)

    def test_a_scan_being_stored_is_not_pruned(self):
        write = review.write

        def pruned_meanwhile(scan):
            self.store.prune()  # as the menu does now and then
            write(scan)

        with mock.patch.object(review, "write", pruned_meanwhile):
            scan = self.keep()
        self.assertEqual(self.store.latest().name, scan.name)

    def test_a_store_that_is_a_link_is_left_alone(self):
        elsewhere = self.tmp / "elsewhere"
        (elsewhere / "folder").mkdir(parents=True)
        (elsewhere / "folder" / review.RECORD).write_text("{}")
        self.store.root.symlink_to(elsewhere)
        self.store.prune()
        self.assertTrue((elsewhere / "folder").is_dir())
        with self.assertRaises(PermissionError):
            self.keep()

    def test_prune_keeps_a_pdf_left_under_its_staging_name(self):
        # as 0.1.7 and before could leave it in iCloud Drive: the only copy
        kept = self.keep()
        staged = kept.pdf.with_name(f".{kept.pdf.stem}-k2j3.pdf")
        kept.pdf.rename(staged)
        self.store.prune()
        self.assertTrue(staged.exists())

    def test_prune_keeps_a_staged_pdf_beside_the_pdf(self):
        kept = self.keep()
        staged = kept.pdf.with_name(f".{kept.pdf.stem}-k2j3.pdf")
        staged.write_bytes(b"x")
        self.store.prune()
        self.assertTrue(staged.exists())
        self.assertTrue(kept.pdf.exists())

    def test_a_pdf_on_a_drive_not_mounted_is_not_taken_for_deleted(self):
        kept = self.keep()
        review.write(replace(kept, pdf=Path("/Volumes/not-mounted-oss/scan_1.pdf")))
        self.store.prune()
        self.assertEqual([scan.name for scan in self.store.scans()], [kept.name])

    def test_a_pdf_out_of_reach_is_not_taken_for_deleted(self):
        kept = self.keep()
        stat = os.stat

        def denied(path, *args, **kwargs):
            if Path(path) == kept.pdf:
                raise PermissionError(1, "Operation not permitted")
            return stat(path, *args, **kwargs)

        with mock.patch.object(review.os, "stat", side_effect=denied):
            self.store.prune()
        self.assertEqual([scan.name for scan in self.store.scans()], [kept.name])

    def test_a_side_whose_recipe_has_a_value_no_side_can_have_is_skipped(self):
        kept = self.keep()
        record = kept.folder / review.RECORD
        data = json.loads(record.read_text())
        changed = json.loads(json.dumps(data["sides"][0]["scan_recipe"]))
        changed["options"]["straighten"] = "yes"
        data["sides"][0]["recipe"] = changed
        record.write_text(json.dumps(data))
        with self.assertLogs("openscansnap.review", "WARNING"):
            self.assertEqual(self.store.scans(), [])

    def test_a_record_that_cannot_be_read_is_not_pruned(self):
        kept = self.keep("scan_1")
        (kept.folder / review.RECORD).write_text("{ not a record")
        with self.assertLogs("openscansnap.review", "WARNING"):
            self.keep("scan_2")  # prunes
        self.assertTrue((kept.folder / review.RECORD).is_file())

    def test_a_record_a_later_version_wrote_is_left_to_it(self):
        kept = self.keep("scan_1")
        record = kept.folder / review.RECORD
        data = json.loads(record.read_text())
        # made again here, its PDF would lose that version's settings: it is
        # left for that version, unread, and so never pruned
        data["version"] = config.FORMAT + 1
        data["options"]["setting_of_a_later_version"] = True
        record.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, "later version"):
            review.read(kept.folder)
        with self.assertLogs("openscansnap.review", "WARNING"):
            self.keep("scan_2")  # prunes
        self.assertEqual(json.loads(record.read_text()), data)

    def test_a_record_says_its_format(self):
        kept = self.keep()
        data = json.loads((kept.folder / review.RECORD).read_text())
        self.assertEqual(data["version"], config.FORMAT)

    def test_a_record_that_is_no_record_is_refused(self):
        kept = self.keep()
        record = kept.folder / review.RECORD
        for text in ("[]", '"scan"', "3"):
            record.write_text(text)
            with self.subTest(text=text), self.assertRaises(TypeError):
                review.read(kept.folder)

    def test_a_scan_stored_while_the_clock_ran_ahead_does_not_stay_latest(self):
        # a scan just stored is never pruned in its favor
        ahead = self.keep("scan_1")
        record = ahead.folder / review.RECORD
        data = json.loads(record.read_text())
        data["made"] = time.time() + 3600
        record.write_text(json.dumps(data))
        stored = self.keep("scan_2")
        self.assertEqual(self.store.latest(), stored)
        self.assertEqual([scan.name for scan in self.store.scans()], [stored.name])

    def test_a_record_stored_at_no_time_is_refused(self):
        kept = self.keep()
        record = kept.folder / review.RECORD
        data = json.loads(record.read_text())
        for made in ("NaN", "Infinity"):
            record.write_text(json.dumps(data).replace(str(data["made"]), made))
            with self.subTest(made=made), self.assertRaisesRegex(ValueError, "no time"):
                review.read(kept.folder)

    def test_a_record_whose_version_is_no_number_is_refused(self):
        kept = self.keep()
        record = kept.folder / review.RECORD
        data = json.loads(record.read_text())
        for version in (0, "2", 2.5, True):
            data["version"] = version
            record.write_text(json.dumps(data))
            with (
                self.subTest(version=version),
                self.assertRaisesRegex(config.ConfigError, "version must be"),
            ):
                review.read(kept.folder)

    def test_a_record_of_this_version_with_a_value_none_can_have_is_refused(self):
        kept = self.keep()
        record = kept.folder / review.RECORD
        data = json.loads(record.read_text())
        data["options"]["straighten"] = "yes"
        record.write_text(json.dumps(data))
        with self.assertRaisesRegex(config.ConfigError, "straighten must be a bool"):
            review.read(kept.folder)


class MakePdfTest(StoredScan):
    """Tests for Update PDF, which replaces the old PDF with one built from
    the store's pages."""

    def changed(self, kept: review.Scan, **modes: ScanMode) -> list[job.Recipe]:
        """Return kept's recipes, with side_N set to the given modes."""
        recipes = list(kept.scan_recipes)
        for name, mode in modes.items():
            number = int(name.removeprefix("side_"))
            recipes[number - 1] = recipes[number - 1].stored_as(mode)
        return recipes

    def test_the_pdf_is_made_again_of_the_pages_chosen(self):
        kept = self.keep()  # Side 1 is a color page, side 2 is blank.
        kept.pdf.chmod(0o640)  # the user's own permissions (not a new file's): kept
        recipes = self.changed(kept, side_2=ScanMode.COLOR)  # Restore side 2.
        with mock.patch.object(pdf, "write", side_effect=write_pdf) as written:
            self.assertEqual(self.store.make_pdf(kept, recipes, [2]), kept.pdf)
        self.assertEqual(kept.pdf.read_bytes(), b"one page")
        self.assertEqual(len(written.call_args.args[0]), 1)
        again = self.store.latest()
        self.assertEqual(again.pages, (2,))
        self.assertEqual([s.recipe for s in again.sides], recipes)
        self.assertEqual(again.page(1), None)  # Excluded, but its page is kept.
        self.assertEqual(again.sides[0].page, kept.sides[0].page)
        self.assertEqual(again.sides[1].mode, pages.Mode.COLOR)
        self.assertEqual(
            sorted(p.name for p in kept.pdf.parent.glob(f".{kept.pdf.stem}*")), []
        )  # nothing left beside the PDF
        self.assertEqual(kept.pdf.stat().st_mode & 0o777, 0o640)
        self.assertEqual(
            [p.name for p in kept.folder.iterdir() if p.name.startswith(".")], []
        )  # nor in the store

    def test_a_page_whose_recipe_did_not_change_is_the_same_file(self):
        kept = self.keep()
        page = kept.page(1)
        before = page.stat()
        recipes = self.changed(kept, side_2=ScanMode.GRAY)
        with mock.patch.object(pdf, "write", side_effect=write_pdf) as written:
            self.store.make_pdf(kept, recipes, [1, 2])
        self.assertEqual(written.call_args.args[0][0], page)
        again = self.store.latest()
        self.assertEqual(again.page(1), page)
        after = page.stat()
        self.assertEqual(
            (after.st_ino, after.st_mtime_ns), (before.st_ino, before.st_mtime_ns)
        )

    def test_a_cached_blank_cannot_remove_a_saved_page(self):
        kept = self.keep(sides=3)
        meta = review.page_result_path(kept.folder, 1, kept.scan_recipes[0])
        meta.write_text(json.dumps({"page": None, "mode": None, "method": job.BLANK}))
        with mock.patch.object(pdf, "write", side_effect=write_pdf):
            self.store.make_pdf(kept, kept.scan_recipes, [1, 2])
        self.assertEqual(self.store.latest().pages, (1, 2))

    def test_restoring_a_side_cannot_silently_drop_it_again(self):
        scan = self.keep(sides=3)
        with mock.patch.object(pdf, "write", side_effect=write_pdf):
            self.store.make_pdf(scan, self.changed(scan, side_1=ScanMode.GRAY), [1, 2])
            scan = self.store.latest()
            self.store.make_pdf(scan, [s.recipe for s in scan.sides], [2])
            scan = self.store.latest()
            recipe = scan.recipe_for(1, scan.options.mode)
            self.assertFalse(recipe.options.remove_blank)
            self.store.make_pdf(scan, [recipe, *scan.scan_recipes[1:]], [1, 2])
        self.assertEqual(self.store.latest().pages, (1, 2))

    def test_original_mode_after_an_upgrade_uses_new_processing(self):
        kept = self.keep()
        with mock.patch.object(pdf, "write", side_effect=write_pdf):
            self.store.make_pdf(kept, self.changed(kept, side_1=ScanMode.GRAY), [1])
        again = self.store.latest()
        with mock.patch.object(job, "__version__", "next"):
            original = again.recipe_for(1, kept.options.mode)
            self.assertNotEqual(original.key, kept.scan_recipes[0].key)
            self.assertEqual(again.recipe_for(1, ScanMode.GRAY), again.sides[0].recipe)

    def test_omitted_side_needs_no_cache_or_rebuild(self):
        kept = self.keep(sides=3)
        review.page_result_path(kept.folder, 1, kept.scan_recipes[0]).unlink()
        kept.page(1).unlink()
        with (
            mock.patch.object(job, "store_side", side_effect=AssertionError),
            mock.patch.object(pdf, "write", side_effect=write_pdf),
        ):
            self.store.make_pdf(kept, kept.scan_recipes, [2])
        again = self.store.latest()
        self.assertEqual(again.pages, (2,))
        self.assertEqual(again.sides[0], kept.sides[0])
        restored = again.recipe_for(1, again.options.mode)
        made = self.store.page(again, 1, restored).result(10)
        self.assertTrue(made.page.is_file())

    def test_an_update_makes_no_page_already_made_or_being_made(self):
        kept = self.keep(sides=3)
        recipes = self.changed(kept, side_2=ScanMode.GRAY, side_3=ScanMode.GRAY)
        with (
            mock.patch.object(job, "store_side", wraps=job.store_side) as stored,
            mock.patch.object(pdf, "write", side_effect=write_pdf),
        ):
            self.store.page(kept, 2, recipes[1]).result(10)  # Finished.
            self.store.page(kept, 3, recipes[2])  # Running or queued.
            self.store.make_pdf(kept, recipes, [1, 2, 3])
        self.assertEqual(stored.call_count, 2)  # Sides 2 and 3, once each.

    def test_progress_counts_selected_pages(self):
        kept = self.keep(sides=3)
        recipes = self.changed(kept, side_2=ScanMode.GRAY, side_3=ScanMode.GRAY)
        told = []
        with mock.patch.object(pdf, "write", side_effect=write_pdf):
            self.store.make_pdf(kept, recipes, [1, 2, 3], lambda *n: told.append(n))
        self.assertEqual(told, [(1, 3), (2, 3), (3, 3)])

    def test_every_page_left_out_changes_nothing(self):
        kept = self.keep()
        for in_pdf in ([], [2]):  # No sides, or only a blank one.
            with (
                self.subTest(in_pdf=in_pdf),
                self.assertRaisesRegex(sane.ScanError, "every page would be left out"),
            ):
                self.store.make_pdf(kept, kept.scan_recipes, in_pdf)
            self.assertEqual(kept.pdf.read_bytes(), b"the first PDF")
            self.assertEqual(self.store.latest(), kept)

    def test_a_failed_pdf_leaves_the_first_and_says_why_in_a_line(self):
        kept = self.keep()
        with (
            mock.patch.object(pdf, "write", side_effect=OSError(28, "No space left")),
            self.assertRaisesRegex(sane.ScanError, "^\\[Errno 28\\] No space left$"),
        ):
            self.store.make_pdf(kept, self.changed(kept, side_2=ScanMode.GRAY), [1, 2])
        self.assertEqual(kept.pdf.read_bytes(), b"the first PDF")
        self.assertEqual(self.store.latest().pages, (1,))

    def test_a_page_that_cannot_be_made_leaves_the_first(self):
        kept = self.keep()
        with (
            mock.patch.object(review, "thumbnail", side_effect=OSError("disk full")),
            self.assertRaisesRegex(sane.ScanError, "disk full"),
        ):
            self.store.make_pdf(kept, self.changed(kept, side_2=ScanMode.GRAY), [1, 2])
        self.assertEqual(kept.pdf.read_bytes(), b"the first PDF")
        self.assertEqual(self.store.latest(), kept)

    def test_a_pdf_moved_away_is_not_made_again(self):
        kept = self.keep()
        kept.pdf.rename(self.tmp / "renamed.pdf")
        with self.assertRaisesRegex(sane.ScanError, "moved or deleted"):
            self.store.make_pdf(kept, self.changed(kept, side_2=ScanMode.GRAY), [1, 2])
        self.assertFalse(kept.pdf.exists())  # not made again where it was

    def test_a_pdf_replaced_by_a_link_is_not_made_again(self):
        kept = self.keep()
        moved = self.tmp / "moved.pdf"
        kept.pdf.rename(moved)
        kept.pdf.symlink_to(moved)
        with (
            mock.patch.object(pdf, "write", side_effect=write_pdf),
            self.assertRaisesRegex(sane.ScanError, "moved or deleted"),
        ):
            self.store.make_pdf(kept, self.changed(kept, side_2=ScanMode.GRAY), [1, 2])
        self.assertTrue(kept.pdf.is_symlink())
        self.assertEqual(moved.read_bytes(), b"the first PDF")

    @given(
        st.lists(
            st.sampled_from(["start", "staged", "replaced", "done"]),
            min_size=1,
            max_size=5,
        )
    )
    @example(["replaced", "staged", "done"])
    @example(["replaced", "start", "replaced"])
    def test_restart_recovers_the_choices_in_the_pdf(self, interruptions):
        replace_with = files.replace_with

        def interrupt(path, write):
            if point == "staged":
                write(self.tmp / "next.pdf")
            elif point == "replaced":
                replace_with(path, write)
            raise SystemExit

        with tempfile.TemporaryDirectory(dir=self.tmp) as folder:
            root = Path(folder) / "review"
            store = review.Store(root)
            scan = keep(store, Path(folder), sides=3)
            expected, content = (1, 2), b"the first PDF"
            for point in interruptions:
                selected = [2] if expected == (1, 2) else [1, 2]
                with mock.patch.object(pdf, "write", side_effect=write_pdf):
                    if point == "done":
                        store.make_pdf(scan, scan.scan_recipes, selected)
                    else:
                        with (
                            mock.patch.object(files, "replace_with", interrupt),
                            self.assertRaises(SystemExit),
                        ):
                            store.make_pdf(scan, scan.scan_recipes, selected)
                store = review.Store(root)
                store.prune()
                scan = store.latest()
                if point in ("replaced", "done"):
                    expected = tuple(selected)
                    content = b"one page" if len(selected) == 1 else b"pages"
                self.assertEqual(scan.pdf.read_bytes(), content)
                self.assertEqual(scan.pages, expected)

    def test_a_failed_pending_write_leaves_the_pdf_alone(self):
        kept = self.keep(sides=3)
        with (
            mock.patch.object(pdf, "write", side_effect=write_pdf),
            mock.patch.object(review, "write", side_effect=OSError("disk full")),
            self.assertRaisesRegex(sane.ScanError, "disk full"),
        ):
            self.store.make_pdf(kept, kept.scan_recipes, [2])
        self.assertEqual(kept.pdf.read_bytes(), b"the first PDF")
        self.assertEqual(self.store.latest(), kept)

    def test_the_pending_record_survives_a_failed_rename(self):
        kept = self.keep()
        replace_file = os.replace

        def failing_replace(source, target):
            if Path(target) == kept.folder / review.RECORD:
                raise OSError(28, "No space left")
            return replace_file(source, target)

        with (
            mock.patch.object(pdf, "write", side_effect=write_pdf),
            mock.patch.object(review.os, "replace", failing_replace),
            self.assertLogs("openscansnap.review", "ERROR"),
            self.assertRaises(job.PdfSaved) as raised,
        ):
            self.store.make_pdf(kept, self.changed(kept, side_2=ScanMode.GRAY), [1, 2])
        self.assertEqual(raised.exception.path, kept.pdf)
        self.assertEqual(kept.pdf.read_bytes(), b"pages")
        self.assertTrue(self.store.needs_recovery())
        with mock.patch.object(review, "pdf_digest") as digest:
            self.assertIsNone(self.store.latest())
            self.assertIsNone(self.store.hold(kept))
            digest.assert_not_called()
        self.store.prune()
        recovered = review.read(kept.folder)
        self.assertEqual(recovered.pages, (1, 2))
        self.assertEqual(recovered.sides[1].recipe.options.mode, ScanMode.GRAY)
        self.assertFalse(self.store.needs_recovery())
        kept.pdf.unlink()
        self.store.prune()
        self.assertFalse(kept.folder.exists())


def write_pdf(pages, path, options):
    path.write_bytes(b"one page" if len(pages) == 1 else b"pages")


@unittest.skipUnless(shutil.which(pages.TESSERACT), "needs Tesseract")
class PageTest(StoredScan):
    """Tests that the Store makes each page from its recipe exactly once."""

    def test_cache_damage_is_repaired_on_the_worker(self):
        kept = self.keep()
        recipe = kept.scan_recipes[1].stored_as(ScanMode.GRAY)

        def page():
            return self.store.page(kept, 2, recipe).result(10).page

        expected = page()
        meta = review.page_result_path(kept.folder, 2, recipe)
        other = kept.page(1)
        original = other.read_bytes()
        for kind in (
            "json",
            "missing",
            "redirect",
            "linked image",
            "linked result",
            "corrupt image",
        ):
            with self.subTest(kind=kind):
                if kind == "json":
                    meta.write_text("{")
                elif kind == "missing":
                    expected.unlink()
                elif kind == "redirect":
                    meta.write_text(
                        json.dumps(dict(json.loads(meta.read_text()), page=str(other)))
                    )
                elif kind == "linked image":
                    expected.unlink()
                    expected.symlink_to(other)
                elif kind == "linked result":
                    link = self.tmp / "result.json"
                    meta.rename(link)
                    meta.symlink_to(link)
                else:
                    expected.write_bytes(b"damaged")
                with mock.patch.object(job, "store_side", wraps=job.store_side) as made:
                    self.assertEqual(page(), expected)
                    made.assert_called_once()
                self.assertFalse(meta.is_symlink())
                self.assertFalse(expected.is_symlink())
                self.assertEqual(other.read_bytes(), original)

    def test_a_lost_raw_side_reports_rebuild_failure_through_the_future(self):
        kept = self.keep()
        recipe = kept.scan_recipes[1].stored_as(ScanMode.COLOR)
        review.page_result_path(kept.folder, 2, recipe).write_text("{")
        kept.side_image(2).unlink()
        pending = self.store.page(kept, 2, recipe)
        with self.assertRaises(OSError):
            pending.result(10)

    def test_new_processing_keeps_committed_pages_but_replaces_previews(self):
        kept = self.keep()
        recipe = kept.scan_recipes[0]
        before = recipe.stored_as(ScanMode.GRAY)
        paint = review.paint_key(None, None)
        with mock.patch.object(job, "__version__", "next"):
            again = review.read(kept.folder)
            self.assertEqual(again.page(1), kept.page(1))
            self.assertNotEqual(paint, review.paint_key(None, None))
            self.assertNotEqual(
                before.key, again.scan_recipes[0].stored_as(ScanMode.GRAY).key
            )

    def test_a_page_is_made_once_however_often_it_is_asked_for(self):
        kept = self.keep()  # the second side was left out as blank
        recipe = kept.scan_recipes[1].stored_as(ScanMode.GRAY)
        asking = 8
        ready = threading.Barrier(asking)

        def ask(_):
            ready.wait(10)
            return self.store.page(kept, 2, recipe)

        with (
            mock.patch.object(job, "store_side", wraps=job.store_side) as stored,
            ThreadPoolExecutor(asking) as askers,
        ):
            futures = list(askers.map(ask, range(asking)))
            results = {future.result(10) for future in futures}
            again = self.store.page(kept, 2, recipe)
            results.add(again.result(10))
        self.assertEqual(stored.call_count, 1)
        self.assertEqual(len(results), 1)
        (made,) = results
        self.assertEqual(made.mode, pages.Mode.GRAY)  # Forced mode, even if blank.
        self.assertEqual(made.recipe, recipe)
        with Image.open(made.page) as page:
            self.assertEqual(page.mode, "L")
        self.assertTrue(review.page_thumbnail_path(kept.folder, 2, recipe).is_file())
        self.assertIsNone(self.store.latest().page(2))  # PDF pages untouched.

    def test_a_page_cancelled_before_it_began_is_made_when_asked_again(self):
        kept = self.keep()
        gate = threading.Event()
        store_side = job.store_side

        def held(*args):
            gate.wait(10)
            return store_side(*args)

        with mock.patch.object(job, "store_side", side_effect=held) as stored:
            gray = kept.scan_recipes[0].stored_as(ScanMode.GRAY)
            first = self.store.page(kept, 1, gray)
            recipe = kept.scan_recipes[1].stored_as(ScanMode.GRAY)
            waiting = self.store.page(kept, 2, recipe)
            self.assertTrue(waiting.cancel())
            asked_again = self.store.page(kept, 2, recipe)
            self.assertIsNot(asked_again, waiting)
            gate.set()
            first.result(10)
            self.assertIsNotNone(asked_again.result(10).page)
        self.assertEqual(stored.call_count, 2)

    def test_the_last_sheets_lone_side_is_made_from_itself(self):
        kept = self.keep(sides=3)
        marked = mark(kept, 3)
        recipe = kept.scan_recipes[2].stored_as(ScanMode.BLACK_AND_WHITE)
        with mock.patch.object(showthrough, "find_paint") as measured:
            made = self.store.page(kept, 3, recipe).result(10)
        measured.assert_not_called()  # No other side to show through.
        with Image.open(made.page) as page:
            self.assertEqual(page.mode, "1")
        self.assertMarkIn(made.page, marked)

    def test_a_later_sheets_back_is_made_from_itself(self):
        kept = self.keep(sides=4)
        marked = mark(kept, 4)
        recipe = kept.scan_recipes[3].stored_as(ScanMode.BLACK_AND_WHITE)
        made = self.store.page(kept, 4, recipe).result(10)
        self.assertMarkIn(made.page, marked)

    def assertMarkIn(self, page_path: Path, marked: Image.Image):
        """The page at page_path is the side marked (mark()), not another."""
        with Image.open(page_path) as page:
            ink = np.asarray(page.convert("L")) < 128
            scale = page.width / marked.width  # pages are stored at their own dpi
        left, top, right, bottom = (round(n * scale) for n in MARK)
        self.assertTrue(ink[top + 20 : bottom - 20, left + 20 : right - 20].all())
        self.assertFalse(ink[:, right + 20 :].any())


@unittest.skipUnless(shutil.which(pages.TESSERACT), "needs Tesseract")
class ReplayTest(unittest.TestCase):
    """Tests on a realistic scan of one sheet (built as in test_sheet), stored
    once per class. Each test works on its own copy."""

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        made = Path(tmp.name)
        sides = []
        for number, image in enumerate(
            (
                test_sheet.scan(test_sheet.page(False), 1.0),
                test_sheet.scan(test_sheet.page(False), -1.0, seed=1),
            ),
            1,
        ):
            path = made / f"page{number:04d}.tif"
            image.save(path, dpi=(DPI, DPI))
            sides.append(path)
        options = replace(config.default_options(), language="eng", searchable=False)
        (made / "pages").mkdir()
        assembled = job.assemble(
            dict(enumerate(sides, 1)), made / "pages", options, model=IX500
        )
        pdf_path = made / "scan_1.pdf"
        pdf_path.write_bytes(b"pdf")
        batch = job.Batch("scan_1", made, sides, None, IX500)
        store = review.Store(made / "review")
        cls.kept = store.keep(pdf_path, assembled, batch, options)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = review.Store(Path(tmp.name))
        folder = Path(tmp.name) / self.kept.name
        shutil.copytree(self.kept.folder, folder)
        self.scan = review.read(folder)

    def test_a_page_made_in_review_is_the_page_the_scan_made(self):
        for number, recipe in enumerate(self.scan.scan_recipes, 1):
            with self.subTest(side=number):
                scanned = self.scan.sides[number - 1].page
                with Image.open(scanned) as image:
                    expected = np.asarray(image).copy()
                review.page_result_path(self.scan.folder, number, recipe).unlink()
                scanned.unlink()
                made = self.store.page(self.scan, number, recipe).result(60)
                self.assertEqual(made.mode, self.scan.sides[number - 1].mode)
                with Image.open(made.page) as image:
                    self.assertTrue(np.array_equal(np.asarray(image), expected))

    def test_a_missing_paint_is_measured_once_and_kept(self):
        shutil.rmtree(self.scan.folder / review.PAINT)
        (self.scan.folder / review.PAINT).mkdir()
        recipe = self.scan.scan_recipes[0]
        find_paint = showthrough.find_paint
        with mock.patch.object(
            showthrough, "find_paint", side_effect=find_paint
        ) as measured:
            for mode in (ScanMode.GRAY, ScanMode.COLOR):  # Both remove show-through.
                self.store.page(self.scan, 1, recipe.stored_as(mode)).result(60)
        self.assertEqual(measured.call_count, 1)
        self.assertEqual(len(list((self.scan.folder / review.PAINT).iterdir())), 1)


class RealPdfTest(StoredScan):
    def test_a_remade_pdf_has_the_pages_chosen(self):
        kept = self.keep()  # Side 2 is blank, an even gray.
        gray = kept.scan_recipes[1].stored_as(ScanMode.GRAY)
        gray = replace(gray, options=replace(gray.options, searchable=False))
        self.store.make_pdf(kept, [kept.scan_recipes[0], gray], [2])
        document = pypdfium2.PdfDocument(kept.pdf)
        try:
            self.assertEqual(len(document), 1)  # the side given a mode, though blank
        finally:
            document.close()
        again = self.store.latest()
        self.assertEqual(again.pages, (2,))
        self.assertEqual(again.sides[1].method, ScanMode.GRAY)


if __name__ == "__main__":
    unittest.main()
