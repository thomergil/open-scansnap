"""A sheet's two sides together: cropping, show-through and turning upright,
each only when the scan's options ask."""

import errno
import hashlib
import math
import os
import shutil
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

import numpy as np
import pypdfium2
from PIL import Image, ImageDraw
from test_pages import text_page
from test_sheet import FRAME, LETTER, page, scan

from openscansnap import (
    bundle,
    config,
    job,
    languages,
    leptonica,
    pages,
    pdf,
    sane,
    sheet,
    showthrough,
)
from openscansnap.options import AUTOMATIC_LANGUAGE, ScanMode, ShowThrough

DPI = 300
IX500 = sane.MODELS["ScanSnap iX500"]  # its scans show the backing all round
POINTS_PER_INCH = 72
QUARTER, HALF = 90, 180
TOLERANCE_INCHES = 0.05


class PdfLanguagesTest(unittest.TestCase):
    def test_every_language_told_once_in_the_order_they_came(self):
        self.assertEqual(job.pdf_languages(["nld", "deu+eng", "nld"]), "nld+deu+eng")

    def test_a_page_whose_language_is_not_told_adds_none(self):
        self.assertEqual(job.pdf_languages([None, "nld", None]), "nld")

    def test_fallback_when_no_page_told_a_language(self):
        for told in ([None, None], []):
            with self.subTest(told=told):
                self.assertEqual(job.pdf_languages(told), languages.FALLBACK)


class SheetTurnsTest(unittest.TestCase):
    def turns(self, front: int | None, back: int | None) -> list[int]:
        with mock.patch.object(
            pages, "orientation", side_effect=[front, back]
        ) as orientation:
            turns = job.sheet_turns(["front", "back"], ["nld", "deu"])
        # each side, in its own language
        self.assertEqual(
            [c.args for c in orientation.call_args_list],
            [("front", "nld"), ("back", "deu")],
        )
        return turns

    def test_each_side_with_text_keeps_its_own_turn(self):
        self.assertEqual(self.turns(HALF, 0), [HALF, 0])

    def test_a_side_without_text_turns_with_the_sheet(self):
        self.assertEqual(self.turns(HALF, None), [HALF, HALF])
        # a quarter turn of the sheet shows as the other quarter on the back
        self.assertEqual(self.turns(QUARTER, None), [QUARTER, 3 * QUARTER])
        self.assertEqual(self.turns(None, QUARTER), [3 * QUARTER, QUARTER])

    def test_without_text_on_either_side_nothing_turns(self):
        self.assertEqual(self.turns(None, None), [0, 0])

    @unittest.skipUnless(shutil.which(pages.TESSERACT), "needs Tesseract")
    def test_upside_down_sheet_with_a_blank_back(self):
        sides = [text_page().rotate(HALF), Image.new("RGB", text_page().size, "white")]
        detections = [pages.Detection(side, DPI) for side in sides]
        self.assertEqual(job.sheet_turns(detections, ["eng", "eng"]), [HALF, HALF])


class RecipeRecordTest(unittest.TestCase):
    def test_a_recipe_round_trips_through_its_record(self):
        crop = sheet.Crop(1.5, 240, (10, 20, 500, 700))
        recipe = job.Recipe(crop, 0.01, 90, config.default_options(), "nld+deu")
        again = job.Recipe.from_record(recipe.record(), config.FORMAT, "x")
        self.assertEqual(again, recipe)
        self.assertEqual(again.key, recipe.key)

    def test_stored_as_a_mode_is_what_a_side_given_that_mode_gets(self):
        settings = config.default_options()
        recipe = job.Recipe(None, 0.01, 90, settings, "eng")
        for mode in ScanMode:
            with self.subTest(mode=mode):
                stored = recipe.stored_as(mode)
                self.assertEqual(
                    stored.options, replace(settings, mode=mode, remove_blank=False)
                )
                self.assertEqual(stored.crop, recipe.crop)
                self.assertEqual(stored.tilt, recipe.tilt)
                self.assertEqual(stored.turn, recipe.turn)


@unittest.skipUnless(shutil.which(pages.TESSERACT), "needs Tesseract")
class AssembleTest(unittest.TestCase):
    """One fed sheet (as the scanner sends it: backing around a tilted
    sheet) through job.assemble."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.sides = {}
        for number, image in enumerate(
            (scan(page(False), 1.0), scan(page(False), -1.0, seed=1)), 1
        ):
            path = self.tmp / f"page{number:04d}.tif"
            image.save(path, dpi=(DPI, DPI))
            self.sides[number] = path

    @unittest.skipUnless(shutil.which(pages.TESSERACT), "needs Tesseract")
    def test_a_sheet_in_a_stack_is_made_as_it_is_alone(self):
        # a second sheet, fed upside down and tilted unlike the first
        text = np.asarray(text_page().convert("L"), dtype=np.float64)
        turned = text[::-1, ::-1]
        sheets = ((text, 1.0), (text, -1.0), (turned, -2.0), (turned, 2.0))
        for number, (content, tilt) in enumerate(sheets, 1):
            self.sides[number] = self.tmp / f"page{number:04d}.tif"
            scan(content, tilt, seed=number).save(self.sides[number], dpi=(DPI, DPI))
        options = replace(
            config.default_options(), language="eng", show_through=ShowThrough.KEEP
        )

        def made(*numbers):
            sides = {n: self.sides[n] for n in numbers}
            return [
                (
                    side.recipe,
                    side.mode,
                    # not the bytes, whose difference is slow to print
                    hashlib.sha256(side.page.read_bytes()).hexdigest(),
                )
                for side in job.assemble(sides, self.tmp, options, model=IX500).sides
            ]

        stack = made(1, 2, 3, 4)
        for (recipe, *_), (_, tilt) in zip(stack, sheets, strict=True):
            self.assertAlmostEqual(recipe.crop.angle, tilt, delta=0.1)
        self.assertEqual([recipe.turn for recipe, *_ in stack], [0, 0, HALF, HALF])
        self.assertEqual(stack, made(1, 2) + made(3, 4))

    def test_s1500_keeps_print_below_letter_height(self):
        image = Image.new("RGB", (2550, 3375), "white")
        ImageDraw.Draw(image).rectangle((400, 3304, 2100, 3316), fill="black")
        image.save(self.sides[1], dpi=(DPI, DPI))
        options = replace(
            config.default_options(),
            language="eng",
            remove_blank=False,
            mode=ScanMode.COLOR,
        )
        result = job.assemble(
            {1: self.sides[1]}, self.tmp, options, model=sane.MODELS["ScanSnap S1500"]
        )
        with Image.open(result.pages[0].page) as page:
            self.assertLess(page.convert("L").getextrema()[0], 64)

    def assemble(self, **changes) -> list[tuple[float, float]]:
        """The PDF's page sizes, in inches."""
        pages_dir = self.tmp / "pages"
        pages_dir.mkdir(exist_ok=True)
        options = replace(
            config.default_options(), remove_blank=False, searchable=False, **changes
        )
        assembled = job.assemble(self.sides, pages_dir, options, model=IX500)
        path = self.tmp / "scan.pdf"
        path.touch()
        job.make_pdf(assembled.pages, path)
        document = pypdfium2.PdfDocument(path)
        try:
            return [
                tuple(n / POINTS_PER_INCH for n in document[i].get_size())
                for i in range(len(document))
            ]
        finally:
            document.close()
            path.unlink()

    def assertSizes(self, sizes, expected):
        for size in sizes:
            for got, want in zip(size, expected):
                self.assertAlmostEqual(got, want, delta=TOLERANCE_INCHES)

    def test_sheets_are_cropped_to_their_edges(self):
        self.assertSizes(self.assemble(), [n / DPI for n in LETTER])

    def measured(self, mode=ScanMode.AUTO, show_through=None):
        """The sides pages.text_tilt measured, and the sides show-through
        returned."""
        cleaned = []

        class FakePaint:
            pixels = Image.new("RGBA", (1, 1))

            def apply(self, side):
                out = side.copy()  # A new image, distinct from the input.
                cleaned.append(out)
                return out

        options = replace(
            config.default_options(), mode=mode, remove_blank=False, searchable=False
        )
        if show_through is not None:
            options = replace(options, show_through=show_through)
        pages_dir = self.tmp / "pages"
        pages_dir.mkdir(exist_ok=True)
        with (
            mock.patch.object(showthrough, "find_paint", return_value=FakePaint()),
            mock.patch.object(pages, "text_tilt", return_value=None) as measured,
        ):
            job.assemble(self.sides, pages_dir, options, model=IX500)
        return [c.args[0] for c in measured.call_args_list], cleaned

    def test_text_straightens_each_side_measured_without_show_through(self):
        # the edges found this sheet; the text turns it all the same
        measured, cleaned = self.measured()
        self.assertEqual(len(measured), 2)
        for got, side in zip(measured, cleaned, strict=True):
            self.assertIs(got, side)  # measured as show-through left it

    def test_a_sideways_sheets_text_is_measured_upright(self):
        with mock.patch.object(job, "sheet_turns", return_value=[90, 270]):
            measured, cleaned = self.measured()
        for got, side, turn in zip(measured, cleaned, (90, 270), strict=True):
            np.testing.assert_array_equal(got, pages.turned(side, turn))

    def test_a_photos_tilt_is_measured(self):
        # When the scan crops, every side's tilt is measured regardless of
        # mode. A photo page does not use the tilt, but its recipe keeps it
        # so review can level the side if it is re-stored in another mode.
        measured, _ = self.measured(ScanMode.PHOTO)
        self.assertEqual(len(measured), 2)

    def test_a_photo_is_stored_unlevelled_its_recipe_keeping_the_tilt(self):
        stored = []

        def store_side(side, recipe, dpi, pages_dir, number):
            stored.append((side, recipe))
            return job.SideResult(number, None, job.BLANK, None, recipe)

        options = replace(
            config.default_options(), mode=ScanMode.PHOTO, searchable=False
        )
        with (
            mock.patch.object(pages, "text_tilt", return_value=math.radians(1)),
            mock.patch.object(job, "store_side", side_effect=store_side),
        ):
            job.assemble(self.sides, self.tmp, options, model=IX500)
        (front, front_recipe), _ = stored
        with Image.open(self.sides[1]) as raw:
            cropped = front_recipe.crop.apply(raw.convert("RGB"))
        self.assertEqual(front.scanned.size, cropped.size)  # Not rotated or cut.
        self.assertIsNotNone(front_recipe.tilt)  # Used by review's other modes.

    def test_as_scanned_turns_no_side(self):
        # the whole scan, backing and all: what Leptonica misreads
        measured, _ = self.measured(ScanMode.AS_SCANNED)
        self.assertEqual(measured, [])

    def test_show_through_kept_cleans_nothing(self):
        self.assertEqual(self.measured(show_through=ShowThrough.KEEP)[1], [])

    def test_show_through_is_removed_where_the_setting_says(self):
        # the cleaned side decides, once; a black and white page's threshold
        # drops faint show-through itself, and cleaning can take letters: by
        # default its ink comes from the side as scanned
        plain, clean = Image.new("RGB", (40, 40)), Image.new("RGB", (40, 40))
        default = config.default_options()
        cases = (
            (ShowThrough.GRAY_AND_COLOR, ScanMode.AUTO, clean, clean, plain),
            (ShowThrough.EVERY_PAGE, ScanMode.AUTO, clean, clean, None),
            (ShowThrough.KEEP, ScanMode.AUTO, clean, plain, None),
            (ShowThrough.GRAY_AND_COLOR, ScanMode.AUTO, None, plain, None),
            # a side whose mode keeps show-through: made as scanned
            (ShowThrough.EVERY_PAGE, ScanMode.PHOTO, clean, plain, None),
            (ShowThrough.GRAY_AND_COLOR, ScanMode.AS_SCANNED, clean, plain, None),
        )
        for show_through, mode, cleaned, decides, print_from in cases:
            page = mock.Mock(mode=pages.Mode.LINEART, method="m", readable_words=1)
            with (
                self.subTest(show_through=show_through, mode=mode, cleaned=cleaned),
                mock.patch.object(pages, "prepare", return_value=page) as prepare,
                mock.patch.object(
                    pdf, "save_page", return_value=self.tmp / "p"
                ) as save,
            ):
                options = replace(default, show_through=show_through, mode=mode)
                side = job.SheetSide(plain, cleaned)
                recipe = job.Recipe(None, None, None, options, None)
                job.store_side(side, recipe, DPI, self.tmp, 1)
                prepare.assert_called_once()
                self.assertIs(prepare.call_args.args[0], decides)
                self.assertIs(prepare.call_args.kwargs.get("print_from"), print_from)
                save.assert_called_once_with(page, self.tmp, 1, options)

    def test_a_back_blank_once_cleaned_is_dropped(self):
        # a blank back with the front's print soaked through: blank by
        # default, as it was when every side was decided cleaned
        clean = Image.new("RGB", (1200, 1600), (250,) * 3)
        soaked = clean.copy()
        draw = ImageDraw.Draw(soaked)
        for y in range(200, 1400, 60):
            draw.rectangle((150, y, 1050, y + 18), fill=(60,) * 3)
        options = replace(config.default_options(), language="eng")
        self.assertIsNotNone(pages.prepare(soaked, DPI, options))  # as scanned
        side = job.SheetSide(soaked, clean)
        recipe = job.Recipe(None, None, 0, options, "eng")
        result = job.store_side(side, recipe, DPI, self.tmp, 2)
        self.assertIsNone(result.page)

    @unittest.skipUnless(bundle.leptonica(), "needs Leptonica")
    def test_text_askew_comes_out_level(self):
        # the measure and the turn agree on which way is which
        page = text_page()
        for degrees in (2.5, -2.5):
            with self.subTest(degrees=degrees):
                askew = page.rotate(
                    degrees, resample=Image.Resampling.BICUBIC, fillcolor="white"
                )
                level = sheet.turned_level(askew, job.text_turn(askew), askew.width)
                skew = leptonica.find_skew(pages.binarized(level))
                self.assertLess(abs(skew.degrees), 0.1)

    def test_a_tilt_that_cannot_be_measured_turns_nothing(self):
        side = Image.new("RGB", (400, 600), "white")
        with mock.patch.object(pages, "text_tilt", return_value=None):
            self.assertIsNone(job.text_turn(side))
        with (
            mock.patch.object(
                pages, "text_tilt", side_effect=sane.ScanError("cannot read")
            ),
            self.assertLogs("openscansnap.job", "WARNING"),
        ):
            self.assertIsNone(job.text_turn(side))

    def test_as_scanned_keeps_the_whole_scan(self):
        self.assertSizes(
            self.assemble(mode=ScanMode.AS_SCANNED), [n / DPI for n in FRAME]
        )

    def test_cleaned_sides_and_their_turns_are_what_is_stored(self):
        cleaned = {}

        class FakePaint:
            pixels = Image.new("RGBA", (1, 1))

            def __init__(self, side, other):
                self._side, self._other = side, other

            def apply(self, side):
                out = side.copy()  # A new image, distinct from the input.
                cleaned[id(out)] = (self._side, self._other)
                return out

        def find_paint(side, other, dpi):
            return FakePaint(side, other)

        with (
            mock.patch.object(
                showthrough, "find_paint", side_effect=find_paint
            ) as find_paint_calls,
            mock.patch.object(job, "sheet_turns", return_value=[90, 270]) as turns,
            mock.patch.object(job, "store_side", side_effect=job.store_side) as prepare,
        ):
            self.assemble()
        (front, back, _), (back_again, front_again, _) = (
            c.args for c in find_paint_calls.call_args_list
        )
        # each side is cleaned of the other side as scanned; both, as scanned
        # and cleaned, go to be stored (SheetSide.prepared picks), and the
        # cleaned ones are what is turned upright
        self.assertIs(front, front_again)
        self.assertIs(back, back_again)
        stored = [c.args[0] for c in prepare.call_args_list]
        self.assertEqual([side.scanned for side in stored], [front, back])
        self.assertEqual(
            [cleaned[id(side.cleaned)][0] for side in stored], [front, back]
        )
        self.assertEqual(
            [side.image for side in turns.call_args.args[0]],
            [side.cleaned for side in stored],
        )
        self.assertEqual([c.args[1].turn for c in prepare.call_args_list], [90, 270])

    def test_text_turns_the_side_as_scanned_and_as_cleaned_alike(self):
        # a black and white page's ink comes from the side as scanned, its
        # decisions from the cleaned side: they must line up
        with Image.open(self.sides[1]) as raw:
            rgb = raw.convert("RGB")
            straight = sheet.find_crop(rgb, DPI).apply(rgb).size
        for show_through in ShowThrough:
            got = []

            def store_side(side, recipe, dpi, pages_dir, number, got=got):
                got.append(side)
                page = pages_dir / f"{number}.png"
                return job.SideResult(number, pages.Mode.LINEART, "otsu", page, recipe)

            options = replace(
                config.default_options(),
                remove_blank=False,
                searchable=False,
                language="eng",
                show_through=show_through,
            )
            with (
                self.subTest(show_through=show_through),
                mock.patch.object(pages, "text_tilt", return_value=math.radians(1)),
                mock.patch.object(job, "store_side", side_effect=store_side),
                mock.patch.object(  # cleaned as the side itself: equal pixels
                    showthrough,
                    "find_paint",
                    return_value=mock.Mock(apply=lambda side: side.copy()),
                ),
            ):
                job.assemble(self.sides, self.tmp, options, model=IX500)
                side = got[0]
                self.assertLess(side.scanned.width, straight[0])  # turned and cut
                if show_through == ShowThrough.KEEP:
                    self.assertIsNone(side.cleaned)
                else:  # turned alike, pixel for pixel
                    self.assertTrue(
                        np.array_equal(
                            np.asarray(side.scanned), np.asarray(side.cleaned)
                        )
                    )

    def test_no_language_is_detected_on_a_blank_side(self):
        blank = Image.new("RGB", (2550, 3300), "white")
        options = replace(config.default_options(), language=AUTOMATIC_LANGUAGE)
        with mock.patch.object(languages, "detect") as detect:
            self.assertIsNone(
                job.language_of(pages.Detection(blank, DPI), options, {"eng", "nld"})
            )
        detect.assert_not_called()

    def test_each_side_is_read_in_its_language_and_the_pdf_in_all(self):
        read_in = []

        def store_side(side, recipe, dpi, pages_dir, number):
            read_in.append(recipe.options.language)
            page = pages_dir / f"{number}.png"
            return job.SideResult(number, pages.Mode.LINEART, "otsu", page, recipe)

        with (
            mock.patch.object(job, "language_of", side_effect=["nld", "deu+eng"]),
            mock.patch.object(job, "sheet_turns", return_value=[0, 0]) as turns,
            mock.patch.object(job, "store_side", side_effect=store_side),
            mock.patch.object(
                pdf, "write", side_effect=lambda pages, p, o: p.write_bytes(b"%PDF")
            ) as write,
        ):
            options = config.default_options()
            path = self.tmp / "scan.pdf"
            path.touch()
            job.make_pdf(
                job.assemble(self.sides, self.tmp, options, model=IX500).pages, path
            )
        self.assertEqual(turns.call_args.args[1], ["nld", "deu+eng"])  # turned in them
        self.assertEqual(read_in, ["nld", "deu+eng"])
        # every language read, in the order they came
        self.assertEqual(write.call_args.args[2].language, "nld+deu+eng")

    def test_each_sheet_is_told_as_it_is_begun(self):
        told = []
        with (
            mock.patch.object(
                job,
                "store_side",
                return_value=job.SideResult(
                    1,
                    None,
                    "blank",
                    None,
                    job.Recipe(None, None, None, config.default_options(), None),
                ),
            ),
            mock.patch.object(job, "language_of", return_value="eng"),
            mock.patch.object(job, "sheet_turns", return_value=[0, 0]),
        ):
            job.assemble(
                dict(enumerate([*self.sides.values()] * 2, 1)),  # two sheets
                self.tmp,
                config.default_options(),
                lambda sheet, sheets: told.append((sheet, sheets)),
                model=IX500,
            )
        self.assertEqual(told, [(1, 2), (2, 2)])

    def test_steps_switched_off_are_not_run(self):
        with (
            mock.patch.object(showthrough, "find_paint") as find_paint,
            mock.patch.object(job, "sheet_turns") as turns,
        ):
            self.assemble(show_through=ShowThrough.KEEP, upright=False)
        find_paint.assert_not_called()
        turns.assert_not_called()


class FinishKeepTest(unittest.TestCase):
    """job.finish hands the scan to keep, whose failure never fails the PDF."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.out = self.tmp / "out"
        self.options = config.default_options()

    def finish(self, keep, stopped=None):
        sides_dir = self.tmp / "sides"
        sides_dir.mkdir()
        side = sides_dir / "page0001.tif"
        side.write_bytes(b"side")
        batch = job.Batch("scan", sides_dir, [side], stopped, IX500)
        page = self.tmp / "0001.jpg"
        recipe = job.Recipe(None, None, None, self.options, "eng")
        result = job.SideResult(1, pages.Mode.COLOR, "colorful", page, recipe)
        assembled = job.Assembled([result])
        with (
            mock.patch.object(job, "assemble", return_value=assembled),
            mock.patch.object(
                pdf, "write", side_effect=lambda pages, p, o: p.write_bytes(b"%PDF")
            ),
        ):
            path = job.finish(batch, self.out, self.options, None, keep)
        return path, assembled, batch

    def test_interrupt_after_scanner_exit_keeps_completed_sides(self):
        def interrupted(folder, target):
            (folder / "page0001.tif").touch()
            (folder / "page0002.tif.part").touch()
            raise KeyboardInterrupt

        with (
            mock.patch.object(sane, "scan", side_effect=interrupted),
            mock.patch.object(pages, "missing_languages", return_value=[]),
        ):
            try:
                batch = job.scan(self.options, sane.Target("fake", IX500))
            except KeyboardInterrupt:
                self.fail("the completed side was discarded")
        self.addCleanup(shutil.rmtree, batch.sides_dir)
        self.assertEqual(batch.sides, [batch.sides_dir / "page0001.tif"])
        self.assertTrue(batch.sides[0].exists())
        self.assertIsInstance(batch.stopped, sane.ScanCancelled)

    def test_cli_exits_130_after_saving_a_canceled_scan(self):
        from openscansnap import __main__ as cli

        with (
            mock.patch("sys.argv", ["openscansnap", "scan"]),
            mock.patch.object(cli.signal, "signal"),
            mock.patch.object(
                cli,
                "scan",
                side_effect=lambda args: self.finish(None, sane.ScanCancelled([])),
            ),
            mock.patch("builtins.print") as report,
            self.assertRaises(SystemExit) as exit,
        ):
            cli.main()
        self.assertEqual(exit.exception.code, 130)
        (path,) = self.out.glob("*.pdf")
        self.assertIn(str(path), str(report.call_args))

    def test_keep_is_handed_the_pdf_and_its_pages(self):
        keep = mock.Mock()
        path, assembled, batch = self.finish(keep)
        keep.assert_called_once_with(path, assembled, batch, self.options)

    def test_a_batch_stopped_partway_is_saved_kept_and_told_saved(self):
        keep = mock.Mock()
        stopped = sane.ScanStopped("Paper jam", [])
        with self.assertRaisesRegex(
            job.PdfSaved, "Paper jam. The sides scanned before that are saved"
        ) as told:
            self.finish(keep, stopped)
        self.assertEqual(told.exception.path.read_bytes(), b"%PDF")
        keep.assert_called_once()

    def test_finish_hands_the_store_a_scan_it_can_keep(self):
        from openscansnap import review

        store = review.Store(self.tmp / "review")
        sides_dir = self.tmp / "sides"
        sides_dir.mkdir()
        side = sides_dir / "page0001.tif"
        Image.new("RGB", (85, 110), "white").save(side, dpi=(DPI, DPI))

        def assemble(sides, pages_dir, options, progress, *, model):
            page = Path(pages_dir) / "0001.jpg"
            Image.new("RGB", (85, 110), "white").save(page)
            recipe = job.Recipe(None, None, None, options, "eng")
            result = job.SideResult(1, pages.Mode.COLOR, "colorful", page, recipe)
            return job.Assembled([result])

        with (
            mock.patch.object(job, "assemble", side_effect=assemble),
            mock.patch.object(
                pdf, "write", side_effect=lambda pages, p, o: p.write_bytes(b"%PDF")
            ),
        ):
            path = job.finish(
                job.Batch("scan", sides_dir, [side], None, IX500),
                self.out,
                self.options,
                None,
                store.keep,
            )
        kept = store.latest()
        self.assertEqual(kept.pdf, path)
        self.assertIsNotNone(kept.page(1))
        self.assertTrue(kept.side_image(1).is_file())

    def failed_finish(self, before=lambda path: None):
        """finish when making the PDF fails with a full disk, after before
        was called with the PDF claimed; the message told."""

        def fail(path, write):
            before(path)
            raise OSError("disk full")

        with (
            mock.patch.object(job.files, "replace_with", side_effect=fail),
            self.assertRaises(sane.ScanError) as raised,
        ):
            self.finish(None)
        return str(raised.exception)

    def test_a_failure_leaves_no_empty_pdf(self):
        self.assertIn("disk full", self.failed_finish())
        self.assertEqual(list(self.out.glob("*.pdf")), [])

    def test_a_failure_is_told_even_when_the_claimed_pdf_is_gone(self):
        self.assertIn("disk full", self.failed_finish(Path.unlink))

    def test_a_failure_is_told_even_when_the_claimed_pdf_cannot_be_removed(self):
        self.addCleanup(self.out.chmod, 0o700)
        told = self.failed_finish(lambda path: self.out.chmod(0o500))
        self.assertIn("disk full", told)

    def sides(self):
        """A folder with two scanned sides, and what they hold."""
        folder = self.tmp / "scanned"
        folder.mkdir()
        content = {"page0001.tif": b"front" * 100, "page0002.tif": b"back" * 100}
        for name, data in content.items():
            (folder / name).write_bytes(data)
        return folder, content

    def held(self, folder):
        return {path.name: path.read_bytes() for path in folder.iterdir()}

    def test_sides_are_moved_to_the_scans_folder(self):
        sides_dir, content = self.sides()
        kept = job.keep_sides(sides_dir, self.out, "scan")
        self.assertEqual((kept.parent, self.held(kept)), (self.out, content))
        self.assertFalse(sides_dir.exists())

    def test_sides_are_moved_though_the_disk_is_full(self):
        """On one volume a move needs no room for a second copy."""
        sides_dir, content = self.sides()
        full = OSError(errno.ENOSPC, "No space left on device")
        with mock.patch.object(shutil, "copyfile", side_effect=full):
            kept = job.keep_sides(sides_dir, self.out, "scan")
        self.assertEqual((kept.parent, self.held(kept)), (self.out, content))

    def on_another_volume(self):
        return mock.patch.object(
            os, "rename", side_effect=OSError(errno.EXDEV, "Cross-device link")
        )

    def test_sides_are_copied_to_another_volume(self):
        sides_dir, content = self.sides()
        with self.on_another_volume():
            kept = job.keep_sides(sides_dir, self.out, "scan")
        self.assertEqual((kept.parent, self.held(kept)), (self.out, content))
        self.assertFalse(sides_dir.exists())

    def test_a_disk_that_fills_up_leaves_every_side_whole(self):
        sides_dir, content = self.sides()
        copy = shutil.copyfile

        def fills_up(source, target, **options):
            if Path(source).name == "page0002.tif":
                Path(target).write_bytes(b"cut")
                raise OSError(errno.ENOSPC, "No space left on device")
            return copy(source, target, **options)

        with (
            self.on_another_volume(),
            mock.patch.object(shutil, "copyfile", fills_up),
        ):
            kept = job.keep_sides(sides_dir, self.out, "scan")
        self.assertEqual((kept, self.held(kept)), (sides_dir, content))
        self.assertEqual(list(self.out.iterdir()), [])

    def raw_scan(self, keep_raw):
        """A scan of one side that keeps its raw sides in keep_raw."""

        def scanned(folder, target):
            (folder / "page0001.tif").write_bytes(b"side")
            return [folder / "page0001.tif"]

        with (
            mock.patch.object(sane, "scan", side_effect=scanned),
            mock.patch.object(pages, "missing_languages", return_value=[]),
        ):
            batch = job.scan(self.options, sane.Target("fake", IX500), keep_raw)
        self.addCleanup(shutil.rmtree, batch.sides_dir)
        return batch

    def test_raw_sides_that_cannot_be_kept_do_not_stop_the_scan(self):
        in_the_way = self.tmp / "raw"
        in_the_way.write_text("a file")
        with self.assertLogs("openscansnap.job", "WARNING"):
            batch = self.raw_scan(in_the_way)
        self.assertEqual(batch.sides[0].read_bytes(), b"side")

    def test_a_raw_copy_that_fails_leaves_its_space_to_the_pdf(self):
        raw = self.tmp / "raw"

        def fills_up(_source, target):
            Path(target).write_bytes(b"cut")
            raise OSError(errno.ENOSPC, "No space left on device")

        with (
            mock.patch.object(shutil, "copy2", fills_up),
            self.assertLogs("openscansnap.job", "WARNING"),
        ):
            self.raw_scan(raw)
        self.assertEqual(list(raw.iterdir()), [])

    def test_an_old_raw_scan_that_stays_does_not_stop_the_next(self):
        raw = self.tmp / "raw"
        for n in range(job.RAW_SCANS_KEPT):
            (raw / f"scan_2026-01-01_{n:06d}").mkdir(parents=True)
        remove = shutil.rmtree

        def stays(folder, **options):
            if Path(folder).parent == raw:
                raise OSError("not permitted")
            remove(folder, **options)

        with (
            mock.patch.object(shutil, "rmtree", stays),
            self.assertLogs("openscansnap.job", "WARNING"),
        ):
            batch = self.raw_scan(raw)
        self.assertEqual((raw / batch.stem / "page0001.tif").read_bytes(), b"side")

    def test_raw_sides_of_the_last_scans_are_kept(self):
        raw = self.tmp / "logs" / "raw"
        names = [f"scan_2026-01-01_{n:06d}" for n in range(22)]
        for name in [*names, "mine"]:
            (raw / name).mkdir(parents=True)
        batch = self.raw_scan(raw)
        kept = {folder.name for folder in raw.iterdir()} - {"mine"}
        self.assertEqual(kept, {*names[3:], batch.stem})
        self.assertEqual(len(kept), 20)  # as README.md says
        self.assertTrue((raw / "mine").exists())
        self.assertEqual((raw / batch.stem / "page0001.tif").read_bytes(), b"side")
        self.assertEqual(raw.stat().st_mode & 0o777, 0o700)

    def test_any_keep_failure_leaves_the_pdf(self):
        for error in (OSError("disk full"), ValueError("bad"), MemoryError()):
            with self.subTest(error=type(error).__name__):
                shutil.rmtree(self.tmp / "sides", ignore_errors=True)
                shutil.rmtree(self.out, ignore_errors=True)
                with self.assertLogs("openscansnap.job", "ERROR"):
                    path, _, _ = self.finish(mock.Mock(side_effect=error))
                self.assertEqual(path.read_bytes(), b"%PDF")
                self.assertEqual([p.name for p in self.out.iterdir()], [path.name])


if __name__ == "__main__":
    unittest.main()
