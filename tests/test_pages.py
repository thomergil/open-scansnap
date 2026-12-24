"""Page decisions on synthetic 300 dpi pages. Needs Tesseract (eng)."""

import shutil
import subprocess
import tempfile
import unittest
import warnings
from dataclasses import replace
from pathlib import Path
from unittest import mock

import numpy as np
import pikepdf
import pypdfium2
from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageOps
from skimage.color import lab2rgb

from openscansnap import bundle, config, leptonica, pages, pdf, sane, sheet
from openscansnap.options import Quality, ScanMode
from openscansnap.pages import Mode

DPI = 300
OPTIONS = replace(
    config.default_options(), language="eng"
)  # one language: pages.prepare
SCALE = OPTIONS.lineart_dpi // DPI  # black and white is stored at this multiple
LETTER = (2550, 3300)  # 8.5 x 11 inches
TEXT = [
    "The quick brown fox jumps over the lazy dog.",
    "Pack my box with five dozen liquor jugs before the sun goes down.",
    "How vexingly quick daft zebras jump over the garden wall.",
    "The five boxing wizards jump quickly past the old stone mill.",
]
WHITE, BLACK = 255, 0
POINTS_PER_INCH = 72


def text_page(ink=BLACK, background=WHITE, size=LETTER) -> Image.Image:
    page = Image.new("L", size, background)
    draw = ImageDraw.Draw(page)
    font = ImageFont.load_default(size=48)
    for i, line in enumerate(TEXT * 3):
        draw.text((300, 400 + i * 120), line, fill=ink, font=font)
    return page.convert("RGB")


def size_on_paper_of(pixels: tuple[int, int], dpi: int = DPI) -> tuple[float, float]:
    """Width and height in inches."""
    return pixels[0] / dpi, pixels[1] / dpi


def size_on_paper(page: pages.Page) -> tuple[float, float]:
    return size_on_paper_of(page.image.size, page.dpi)


def ink_in_band(page: pages.Page) -> int:
    band = pages.edge_band(page.dpi)
    ink = ~np.asarray(page.image)
    inner = ink[band:-band, band:-band]
    return int(ink.sum() - inner.sum())


@unittest.skipUnless(shutil.which(pages.TESSERACT), "needs Tesseract")
class PrepareTest(unittest.TestCase):
    def test_text_page_becomes_black_and_white(self):
        page = pages.prepare(text_page(), DPI, OPTIONS)
        self.assertEqual(page.mode, Mode.LINEART)
        self.assertEqual(page.image.mode, "1")
        # at twice the resolution, the same size on paper
        self.assertEqual(page.dpi, DPI * SCALE)
        self.assertEqual(page.image.size, tuple(n * SCALE for n in LETTER))
        self.assertGreater(
            page.readable_words, 0.8 * sum(len(t.split()) for t in TEXT * 3)
        )

    def test_a_black_and_white_page_takes_its_ink_from_print_from(self):
        # the cleaned side decides; the ink is the side as scanned, so a
        # letter the cleaning took is still there
        cleaned = text_page()
        scanned = cleaned.copy()
        mark = (1800, 3000, 1900, 3060)  # well clear of the text
        ImageDraw.Draw(scanned).rectangle(mark, fill=(0, 0, 0))
        page = pages.prepare(cleaned, DPI, OPTIONS, 0, print_from=scanned)
        self.assertEqual(page.mode, Mode.LINEART)
        x0, y0, x1, y1 = (n * SCALE for n in mark)
        ink = ~np.asarray(page.image)
        self.assertGreater(ink[y0:y1, x0:x1].mean(), 0.9)
        alone = ~np.asarray(pages.prepare(cleaned, DPI, OPTIONS, 0).image)
        self.assertLess(alone[y0:y1, x0:x1].mean(), 0.1)
        # fed upside down: print_from is turned upright with image
        page = pages.prepare(
            cleaned.rotate(180), DPI, OPTIONS, 180, print_from=scanned.rotate(180)
        )
        ink = ~np.asarray(page.image)
        self.assertGreater(ink[y0:y1, x0:x1].mean(), 0.9)

    def test_upside_down_page_is_turned_upright(self):
        page = pages.prepare(text_page().rotate(180), DPI, OPTIONS)
        self.assertEqual(size_on_paper(page), size_on_paper_of(LETTER))
        self.assertGreater(
            page.readable_words, 0.8 * sum(len(t.split()) for t in TEXT * 3)
        )

    def test_sideways_page_is_turned_upright(self):
        page = pages.prepare(text_page().rotate(90, expand=True), DPI, OPTIONS)
        self.assertEqual(size_on_paper(page), size_on_paper_of(LETTER))
        self.assertGreater(
            page.readable_words, 0.8 * sum(len(t.split()) for t in TEXT * 3)
        )

    def test_faint_text_on_uneven_paper_stays_readable(self):
        # gray text on paper that darkens from left to right
        page = text_page(ink=150)
        gradient = np.linspace(250, 170, page.width)[None, :, None]
        page = Image.fromarray((np.asarray(page) * (gradient / 255)).astype(np.uint8))
        prepared = pages.prepare(page, DPI, OPTIONS)
        self.assertEqual(prepared.mode, Mode.LINEART)
        self.assertGreater(
            prepared.readable_words, 0.5 * sum(len(t.split()) for t in TEXT * 3)
        )

    def test_words_on_shaded_boxes_are_searchable(self):
        for mode in (ScanMode.GRAY, ScanMode.BLACK_AND_WHITE):
            for shade, ink in ((110, 0), (170, 250)):
                with self.subTest(mode=str(mode), shade=shade):
                    page = self.shaded(shade, ink, mode=mode)
                    with tempfile.TemporaryDirectory() as tmp:
                        path = Path(tmp) / "page.pdf"
                        saved = pdf.save_page(page, Path(tmp), 1, OPTIONS)
                        pdf.write([saved], path, OPTIONS)
                        with pypdfium2.PdfDocument(path) as document:
                            text = document[0].get_textpage().get_text_bounded()
                    # each line three times in plain print, and once on the box
                    found = sum(text.count(line.split(".")[0]) for line in TEXT)
                    self.assertGreaterEqual(found, 4 * len(TEXT) - 1)

    def test_black_and_white_draws_a_boxs_print_apart_from_its_shade(self):
        for shade, ink, dark in ((110, 0, False), (170, 250, True)):
            with self.subTest(shade=shade):
                page = self.shaded(shade, ink, mode=ScanMode.BLACK_AND_WHITE)
                scale = page.dpi // DPI
                box = np.asarray(page.image)[
                    1950 * scale : 2450 * scale, 300 * scale : 1200 * scale
                ]
                black = 1 - box.mean()
                self.assertGreater(black if dark else 1 - black, 0.7)
                self.assertGreater(1 - black if dark else black, 0.05)

    def shaded(self, shade: int, ink: int, **options) -> pages.Page:
        """page_with_box, as prepared."""
        return pages.prepare(
            page_with_box(shade, ink), DPI, replace(OPTIONS, **options), 0
        )

    def test_automatic_keeps_gray_when_black_and_white_loses_a_boxs_words(self):
        for shade, ink in ((140, 0), (80, 0), (200, 250)):  # all black, all white
            for clean_up in (True, False):
                with self.subTest(shade=shade, clean_up=clean_up):
                    page = self.shaded(shade, ink, clean_up=clean_up)
                    self.assertEqual(page.mode, Mode.GRAY)

    def test_a_box_at_the_page_edge_is_drawn_at_every_quality(self):
        page = page_with_box(110).crop((0, 0, 2550, 3298))
        draw = ImageDraw.Draw(page)
        draw.rectangle((0, 2000, 2550, 3298), fill=(110,) * 3)
        draw.text(
            (330, 2500), "Total", fill="black", font=ImageFont.load_default(size=40)
        )
        for quality in Quality:
            with self.subTest(quality=quality):
                options = replace(
                    OPTIONS, mode=ScanMode.BLACK_AND_WHITE, quality=quality
                )
                made = pages.prepare(page, DPI, options, 0)
                self.assertEqual(made.mode, Mode.LINEART)

    def test_a_pale_colored_fill_is_no_blank_side(self):
        noise = np.random.default_rng(0).normal(0, 3, (3300, 2550, 1))
        for paper in ((250, 250, 250), (250, 240, 190)):  # white and tinted
            for fill in (None, (200, 235, 255)):
                with self.subTest(paper=paper, fill=fill):
                    side = Image.new("RGB", (2550, 3300), paper)
                    if fill:
                        ImageDraw.Draw(side).rectangle((400, 400, 2100, 1100), fill)
                    noisy = np.clip(np.asarray(side) + noise, 0, 255)
                    side = Image.fromarray(noisy.astype(np.uint8))
                    page = pages.prepare(side, DPI, OPTIONS, 0)
                    self.assertEqual(page and page.mode, fill and Mode.COLOR)

    def test_a_side_of_one_tone_stays_as_scanned(self):
        side = Image.new("L", (850, 1100), 240)
        with np.errstate(all="raise"), warnings.catch_warnings(action="error"):
            self.assertIs(pages.whitened(side, DPI), side)

    def test_a_shaded_frame_leaves_the_paper_white(self):
        page = Image.new("L", (1700, 1300), 110)
        draw = ImageDraw.Draw(page)
        draw.rectangle((100, 100, 1600, 1200), fill=245)
        for y in range(200, 1100, 60):
            draw.text((200, y), "Plain words", fill=20)
        white = np.asarray(pages.whitened(page, DPI))
        self.assertGreater(np.median(white[200:1100, 200:1500]), 250)
        self.assertLess(np.median(white[:, 20:80]), 200)

    def test_automatic_keeps_gray_for_large_print_on_a_box(self):
        page = text_page()
        draw = ImageDraw.Draw(page)
        draw.rectangle((150, 2000, 2400, 2700), fill=(110,) * 3)
        font = ImageFont.load_default(size=400)
        draw.text((250, 2100), "SALE", fill="black", font=font)
        self.assertEqual(pages.prepare(page, DPI, OPTIONS, 0).mode, Mode.GRAY)

    def test_automatic_keeps_gray_when_a_box_loses_its_only_word(self):
        page = text_page()
        draw = ImageDraw.Draw(page)
        draw.rectangle((300, 1900, 900, 2000), fill=(110,) * 3)
        draw.text(
            (330, 1925), "Total", fill="black", font=ImageFont.load_default(size=40)
        )
        self.assertEqual(pages.prepare(page, DPI, OPTIONS, 0).mode, Mode.GRAY)

    def test_automatic_keeps_gray_when_small_boxes_lose_their_words(self):
        # with much white between them, and little
        font = ImageFont.load_default(size=34)
        for shade, ink, gap in ((200, "white", 45), (130, "black", 20)):
            with self.subTest(shade=shade, gap=gap):
                page = text_page()
                draw = ImageDraw.Draw(page)
                draw.rectangle((0, 1800, 2550, 3300), fill="white")
                for y in range(1850, 3100, 65 + gap):
                    for x in range(200, 2000, 215 + gap):
                        draw.rectangle((x, y, x + 215, y + 65), fill=(shade,) * 3)
                        draw.text((x + 15, y + 12), "Total 42", fill=ink, font=font)
                self.assertEqual(pages.prepare(page, DPI, OPTIONS, 0).mode, Mode.GRAY)

    def test_automatic_stays_black_and_white_when_a_box_keeps_its_words(self):
        for shade, ink in ((225, 0), (60, 250)):
            with self.subTest(shade=shade):
                self.assertEqual(self.shaded(shade, ink).mode, Mode.LINEART)

    def test_a_shaded_box_does_not_change_a_chosen_mode(self):
        page = self.shaded(110, 0, mode=ScanMode.BLACK_AND_WHITE)
        self.assertEqual(page.mode, Mode.LINEART)

    def test_automatic_keeps_gray_for_a_picture_among_text(self):
        page = text_page()
        across = np.linspace(0, 6 * np.pi, 800)
        tones = 128 + 60 * np.sin(across)[None] * np.cos(across)[:, None] + 40
        picture = Image.fromarray(np.clip(tones, 0, 255).astype("u1"))
        page.paste(picture.convert("1").resize((700, 700)), (1200, 2300))
        prepared = pages.prepare(page, DPI, OPTIONS, 0)
        self.assertEqual((prepared.mode, prepared.method), (Mode.GRAY, "picture"))

    def test_automatic_keeps_color_for_a_small_colored_fill(self):
        # a pale fill in a black line drawing, too light to be ink
        page = text_page()
        draw = ImageDraw.Draw(page)
        for i in range(12):
            draw.rounded_rectangle(
                (400 + i * 40, 2300, 436 + i * 40, 2336),
                6,
                fill=(233, 150, 122) if i == 5 else None,
                outline="black",
                width=3,
            )
        self.assertEqual(pages.prepare(page, DPI, OPTIONS, 0).mode, Mode.COLOR)

    def test_colorful_page_stays_color(self):
        page = text_page()
        draw = ImageDraw.Draw(page)
        draw.rectangle((300, 2000, 1200, 2900), fill=(220, 30, 30))
        draw.rectangle((1300, 2000, 2200, 2900), fill=(30, 60, 220))
        prepared = pages.prepare(page, DPI, OPTIONS)
        self.assertEqual(prepared.mode, Mode.COLOR)
        self.assertEqual(prepared.image.mode, "RGB")

    def test_a_black_bar_on_cream_paper_is_not_color(self):
        # black differs from the paper's tint, but has none of its own
        page = text_page()
        ImageDraw.Draw(page).rectangle((300, 2300, 2300, 2360), fill="black")
        page = ImageChops.multiply(page, Image.new("RGB", LETTER, (248, 240, 220)))
        self.assertFalse(pages.has_colored_ink(page, DPI))

    def test_automatic_keeps_gray_for_a_box_on_most_of_the_page(self):
        page = text_page()
        draw = ImageDraw.Draw(page)
        draw.rectangle((150, 1100, 2400, 3150), fill=(110,) * 3)
        font = ImageFont.load_default(size=48)
        for number in range(10):
            text = TEXT[number % len(TEXT)]
            draw.text((250, 1250 + 180 * number), text, fill="black", font=font)
        self.assertEqual(pages.prepare(page, DPI, OPTIONS, 0).mode, Mode.GRAY)

    def test_dark_and_light_print_on_one_box_both_stay(self):
        page = text_page()
        draw = ImageDraw.Draw(page)
        draw.rectangle((250, 1900, 2300, 2300), fill=(200,) * 3)
        font = ImageFont.load_default(size=48)
        for y, line, ink in (
            (1940, 1, "black"),
            (2040, 3, "black"),
            (2170, 0, "white"),
        ):
            draw.text((300, y), TEXT[line], fill=ink, font=font)
        self.assertEqual(pages.prepare(page, DPI, OPTIONS, 0).mode, Mode.GRAY)
        drawn = pages.prepare(
            page, DPI, replace(OPTIONS, mode=ScanMode.BLACK_AND_WHITE), 0
        )
        box = np.s_[1910 * SCALE : 2290 * SCALE, 260 * SCALE : 2290 * SCALE]
        read = pages.read_words(~np.asarray(drawn.image)[box], drawn.dpi, "eng")
        text = " ".join(word[pages.TSV_TEXT] for word in read)
        for line in (0, 1, 3):
            self.assertIn(TEXT[line], text)

    def test_a_page_whose_pictures_cannot_be_measured_is_kept_gray(self):
        failure = sane.ScanError("Leptonica not found")
        with (
            mock.patch.object(leptonica, "halftone_mask", side_effect=failure),
            self.assertLogs(pages.log, "WARNING"),
        ):
            prepared = pages.prepare(text_page(), DPI, OPTIONS, 0)
        self.assertEqual(prepared.mode, Mode.GRAY)

    def test_a_pale_bar_without_print_stays_shaded(self):
        page = text_page()
        ImageDraw.Draw(page).rectangle((250, 2300, 2300, 2420), fill=(212, 214, 218))
        noise = np.random.default_rng(0).normal(0, 1.2, (page.height, page.width, 1))
        page = Image.fromarray(np.clip(np.asarray(page) + noise, 0, 255).astype("u1"))
        white = np.asarray(pages.whitened(page, DPI))
        self.assertLess(white[2305:2415, 400:2200].mean(), 235)

    def test_black_print_is_not_color(self):
        self.assertFalse(pages.has_colored_ink(text_page(), DPI))

    def test_a_faint_colored_line_is_not_blank(self):
        # no text, far under PICTURE_SHARE
        page = paper()
        ImageDraw.Draw(page).line(
            (1300, 400, 1300, 2600), fill=(110, 130, 210), width=5
        )  # contrast 0.47
        contrast, share = pages.side_contrast(page, DPI)
        self.assertLess(contrast, pages.INK)  # faint: decided by the faint rule
        self.assertLess(share, pages.PICTURE_SHARE)
        kept = pages.prepare(page, DPI, OPTIONS)
        self.assertIsNotNone(kept)
        self.assertEqual(kept.mode, Mode.COLOR)

    def test_a_pen_stroke_makes_the_page_color(self):
        page = text_page()
        ImageDraw.Draw(page).line((300, 2900, 1500, 2950), fill=(40, 70, 200), width=8)
        self.assertTrue(pages.has_colored_ink(page, DPI))
        self.assertEqual(pages.prepare(page, DPI, OPTIONS).mode, Mode.COLOR)

    def test_ink_is_color_from_the_least_chroma_measured(self):
        # measured: black print at most 7.9, colored ink 12.5 and up
        for chroma, colored in ((7.9, False), (12.5, True)):
            with self.subTest(chroma=chroma):
                page = text_page()
                ink = tuple(
                    round(v * 255) for v in lab2rgb([[[30.0, 0.0, -chroma]]])[0][0]
                )
                ImageDraw.Draw(page).rectangle((300, 2700, 900, 2900), fill=ink)
                self.assertEqual(pages.has_colored_ink(page, DPI), colored)

    def test_color_strips_at_the_paper_edge_are_not_color(self):
        # a printer's calibration strips: 0.5 mm wide, 4.5 mm long, at the edge
        page = text_page()
        draw = ImageDraw.Draw(page)
        right = page.width - 3
        for top, ink in ((1600, (230, 200, 40)), (1700, (216, 102, 102))):
            draw.rectangle((right - 6, top, right, top + 54), fill=ink)
        self.assertFalse(pages.has_colored_ink(page, DPI))

    def test_a_color_page_is_put_on_white_paper(self):
        # cream paper with the iX500's grain (measured 1-1.5 gray levels),
        # darker toward one side (a shadow), with print and a green logo
        rng = np.random.default_rng(0)
        cream = np.array([238.0, 232.0, 214.0])
        shade = np.linspace(1.0, 0.96, LETTER[0])[np.newaxis, :, np.newaxis]
        grain = rng.normal(0, 1.2, (LETTER[1], LETTER[0], 1))
        page = Image.fromarray(np.clip(cream * shade + grain, 0, 255).astype(np.uint8))
        draw = ImageDraw.Draw(page)
        draw.rectangle((300, 300, 700, 600), fill=(40, 110, 70))
        draw.rectangle((300, 2850, 1500, 2950), fill=(250, 240, 120))  # highlighter
        for line in range(20):
            draw.rectangle(
                (300, 900 + line * 90, 2200, 930 + line * 90), fill=(20, 20, 20)
            )
        white = np.asarray(pages.whitened(page, DPI))
        self.assertGreaterEqual(white[150, 1200].min(), 250)  # paper, either side
        self.assertGreaterEqual(white[150, 2400].min(), 250)
        self.assertGreater(np.ptp(white[450, 500]), 30)  # the logo still green
        self.assertGreater(np.ptp(white[2900, 600]), 30)  # the highlighter kept
        self.assertLess(white[915, 1200].max(), 60)  # the print still black

    def test_clean_up_puts_a_stored_color_page_on_white(self):
        rng = np.random.default_rng(0)
        cream = np.array([238.0, 232.0, 214.0])
        grain = rng.normal(0, 1.2, (LETTER[1], LETTER[0], 1))
        page = Image.fromarray(np.clip(cream + grain, 0, 255).astype(np.uint8))
        draw = ImageDraw.Draw(page)
        draw.rectangle((300, 300, 700, 600), fill=(40, 110, 70))
        for line in range(20):
            draw.rectangle(
                (300, 900 + line * 90, 2200, 930 + line * 90), fill=(20, 20, 20)
            )
        for clean_up in (True, False):
            with self.subTest(clean_up=clean_up):
                kept = pages.prepare(page, DPI, replace(OPTIONS, clean_up=clean_up), 0)
                self.assertEqual(kept.mode, Mode.COLOR)
                out = np.asarray(kept.image.convert("RGB"))
                paper = out[
                    out.shape[0] * 150 // LETTER[1], out.shape[1] * 1200 // LETTER[0]
                ]
                self.assertEqual(paper.min() >= 250, clean_up, paper)

    def test_a_pale_shaded_bar_stays_shaded_on_white_paper(self):
        page = text_page()
        draw = ImageDraw.Draw(page)
        draw.rectangle((250, 2300, 2300, 2420), fill=(212, 214, 218))
        font = ImageFont.load_default(size=48)
        draw.text((300, 2330), TEXT[0], fill="black", font=font)
        noise = np.random.default_rng(0).normal(0, 1.2, (page.height, page.width, 1))
        page = Image.fromarray(np.clip(np.asarray(page) + noise, 0, 255).astype("u1"))
        white = np.asarray(pages.whitened(page, DPI))
        self.assertLess(white[2305:2325, 400:2200].mean(), 235)
        self.assertGreaterEqual(white[2250, 1200].min(), 250)

    def test_print_on_cream_paper_is_not_color(self):
        cream = (246, 236, 206)  # C* 15
        page = ImageChops.multiply(text_page(), Image.new("RGB", LETTER, cream))
        self.assertFalse(pages.has_colored_ink(page, DPI))

    def test_a_page_mostly_picture_is_not_whitened(self):
        rng = np.random.default_rng(0)
        picture = np.kron(rng.integers(150, 250, (33, 26, 3)), np.ones((100, 100, 1)))
        page = Image.fromarray(picture[: LETTER[1], : LETTER[0]].astype(np.uint8))
        self.assertIs(pages.whitened(page, DPI), page)

    def test_photo_without_text_stays_grayscale(self):
        rng = np.random.default_rng(0)
        smooth = np.kron(rng.integers(40, 220, (33, 26)), np.ones((100, 100)))[
            : LETTER[1], : LETTER[0]
        ]
        prepared = pages.prepare(
            Image.fromarray(smooth.astype(np.uint8)).convert("RGB"), DPI, OPTIONS
        )
        self.assertEqual(prepared.mode, Mode.GRAY)

    def test_rule_from_the_edge_survives_beyond_the_band(self):
        # a table rule that starts at the paper edge
        page = text_page()
        y = LETTER[1] - 300
        ImageDraw.Draw(page).rectangle((0, y, LETTER[0] // 2, y + 6), fill=0)
        prepared = pages.prepare(page, DPI, OPTIONS)
        ink = ~np.asarray(prepared.image.convert("1"), dtype=bool)
        rule = ink[y * SCALE : (y + 7) * SCALE]
        self.assertTrue(rule[:, 0].any())  # kept to the edge: it reaches past the band

    def test_print_near_the_edge_is_kept(self):
        # a mark whose top is 2 mm below the paper's top edge
        page = text_page()
        top = round(2 / sheet.MM_PER_INCH * DPI)
        ImageDraw.Draw(page).ellipse((200, top, 500, top + 300), outline=0, width=8)
        prepared = pages.prepare(page, DPI, OPTIONS)
        ink = ~np.asarray(prepared.image.convert("1"), dtype=bool)
        band = pages.edge_band(prepared.dpi)
        self.assertTrue(ink[:band, 200 * SCALE : 500 * SCALE].any())

    def test_edge_shadow_is_cleared_and_text_kept(self):
        page = text_page()
        # as measured on the iX500: a bar 0.9 mm tall along the bottom edge
        shadow = round(0.9 / sheet.MM_PER_INCH * DPI)
        ImageDraw.Draw(page).rectangle(
            (0, LETTER[1] - shadow, LETTER[0], LETTER[1]), fill=(40, 40, 40)
        )
        prepared = pages.prepare(page, DPI, OPTIONS)
        self.assertEqual(ink_in_band(prepared), 0)
        self.assertGreater(
            prepared.readable_words, 0.8 * sum(len(t.split()) for t in TEXT * 3)
        )


# where page_with_box has its box: left, top, right, bottom
BOX = (250, 1900, 2300, 2500)


def page_with_box(shade: int, ink: int = BLACK) -> Image.Image:
    """The page of text with TEXT once more, in ink on a box of shade; noisy."""
    page = text_page()
    draw = ImageDraw.Draw(page)
    draw.rectangle(BOX, fill=(shade,) * 3)
    font = ImageFont.load_default(size=48)
    for number, line in enumerate(TEXT):
        draw.text((300, 1950 + 120 * number), line, fill=(ink,) * 3, font=font)
    noise = np.random.default_rng(0).normal(0, 6, (page.height, page.width, 1))
    return Image.fromarray(np.clip(np.asarray(page) + noise, 0, 255).astype("u1"))


def paper(tone=250, noise=2.0, seed=0) -> Image.Image:
    rng = np.random.default_rng(seed)
    sheet = np.clip(tone + rng.normal(0, noise, LETTER[::-1]), 0, 255).astype(np.uint8)
    return Image.fromarray(sheet).convert("RGB")


def note(page: Image.Image, text: str, ink, size=48) -> Image.Image:
    ImageDraw.Draw(page).text(
        (300, 1600), text, fill=ink, font=ImageFont.load_default(size=size)
    )
    return page


@unittest.skipUnless(shutil.which(pages.TESSERACT), "needs Tesseract")
class BlankTest(unittest.TestCase):
    def test_plain_paper_is_blank(self):
        self.assertIsNone(pages.prepare(paper(), DPI, OPTIONS))

    def test_tinted_paper_is_blank(self):
        self.assertIsNone(pages.prepare(paper(tone=225, noise=3), DPI, OPTIONS))

    def test_show_through_is_blank(self):
        # the other side's text, mirrored and faint
        faint = ImageOps.mirror(text_page(ink=215, background=250))
        self.assertIsNone(pages.prepare(faint, DPI, OPTIONS))

    def test_edge_shadow_alone_is_blank(self):
        sheet = paper()
        ImageDraw.Draw(sheet).rectangle(
            (0, LETTER[1] - 20, LETTER[0], LETTER[1] - 8), fill=(40, 40, 40)
        )
        self.assertIsNone(pages.prepare(sheet, DPI, OPTIONS))

    def test_faint_pencil_note_is_kept(self):
        prepared = pages.prepare(
            note(paper(), "faint pencil note here", (170, 170, 170)), DPI, OPTIONS
        )
        self.assertIsNotNone(prepared)
        self.assertEqual(prepared.mode, Mode.LINEART)

    def test_lone_signature_on_tinted_paper_is_kept(self):
        prepared = pages.prepare(
            note(paper(tone=235), "Signature: J. Smith", (0, 0, 0)), DPI, OPTIONS
        )
        self.assertIsNotNone(prepared)
        self.assertEqual(prepared.mode, Mode.LINEART)

    def test_pale_photo_is_kept(self):
        rng = np.random.default_rng(0)
        pale = np.kron(rng.integers(150, 230, (33, 26)), np.ones((100, 100)))[
            : LETTER[1], : LETTER[0]
        ]
        prepared = pages.prepare(
            Image.fromarray(pale.astype(np.uint8)).convert("RGB"), DPI, OPTIONS
        )
        self.assertIsNotNone(prepared)
        self.assertEqual(prepared.mode, Mode.GRAY)


@unittest.skipUnless(shutil.which(pages.TESSERACT), "needs Tesseract")
class OrientationTest(unittest.TestCase):
    def orientation(self, image: Image.Image, report: str) -> int | None:
        """The turn of image, with report as Tesseract's proposal."""
        side = pages.Detection(image, DPI)
        with mock.patch.object(pages, "osd", return_value=report):
            return pages.orientation(side, "eng")

    def test_a_sideways_page_is_turned_upright(self):
        for turn in (90, 180, 270):
            with self.subTest(turn=turn):
                page = pages.turned(text_page(), 360 - turn)
                self.assertEqual(self.orientation(page, f"Rotate: {turn}"), turn)

    def test_a_wrong_proposal_is_not_followed(self):
        for turn in (90, 180, 270):
            with self.subTest(turn=turn):
                self.assertEqual(self.orientation(text_page(), f"Rotate: {turn}"), 0)

    def test_a_side_without_text_tells_no_direction(self):
        # a few strokes, one of them read as a letter once turned
        page = paper()
        draw = ImageDraw.Draw(page)
        draw.ellipse((900, 900, 1500, 1500), outline="black", width=12)
        draw.text((1100, 1900), "V", fill="black", font=ImageFont.load_default(300))
        page = pages.turned(page, 180)
        for turn in (0, 90, 180, 270):
            with self.subTest(turn=turn):
                self.assertIsNone(self.orientation(page, f"Rotate: {turn}"))


@unittest.skipUnless(bundle.leptonica(), "needs Leptonica")
class TextTiltTest(unittest.TestCase):
    @staticmethod
    def turned(degrees: float) -> Image.Image:
        return text_page().rotate(
            degrees, resample=Image.Resampling.BICUBIC, fillcolor="white"
        )

    def test_text_lines_give_their_tilt(self):
        for degrees in (1.0, -0.5, 5.0):
            with self.subTest(degrees=degrees):
                tilt = pages.text_tilt(self.turned(degrees))
                self.assertAlmostEqual(np.degrees(tilt), degrees, delta=0.05)

    def test_level_text_and_a_side_without_text_have_none(self):
        self.assertIsNone(pages.text_tilt(self.turned(0.05)))
        self.assertIsNone(pages.text_tilt(Image.new("RGB", LETTER, "white")))


@unittest.skipUnless(
    shutil.which(pages.TESSERACT) and shutil.which("pdftotext"),
    "needs Tesseract and pdftotext",
)
class PdfTest(unittest.TestCase):
    def test_pdf_has_one_upright_searchable_page_per_prepared_page(self):
        prepared = [
            pages.prepare(text_page(), DPI, OPTIONS),
            pages.prepare(text_page().rotate(180), DPI, OPTIONS),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            saved = [
                pdf.save_page(page, Path(tmp), n, OPTIONS)
                for n, page in enumerate(prepared)
            ]
            out = Path(tmp) / "scan.pdf"
            out.touch()  # the scan command claims the name first
            pdf.write(saved, out, OPTIONS)
            with pikepdf.open(out) as doc:
                self.assertEqual(len(doc.pages), 2)
                for page in doc.pages:
                    x0, y0, x1, y1 = (float(v) for v in page.mediabox)
                    self.assertAlmostEqual(
                        x1 - x0, LETTER[0] / DPI * POINTS_PER_INCH, delta=1
                    )
                    self.assertAlmostEqual(
                        y1 - y0, LETTER[1] / DPI * POINTS_PER_INCH, delta=1
                    )
            text = subprocess.run(
                ["pdftotext", str(out), "-"], capture_output=True, text=True, check=True
            ).stdout
        self.assertGreaterEqual(
            text.count("quick brown fox"), 6
        )  # three times per page, both pages


class LanguagesTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which(pages.TESSERACT), "needs Tesseract")
    def test_missing_language_data_is_named(self):
        self.assertEqual(pages.missing_languages(["eng"]), [])
        self.assertEqual(pages.missing_languages(["eng", "zzz"]), ["zzz"])

    def test_no_tesseract_is_told_apart_from_a_missing_language(self):
        for name in ("no-such-tesseract", "/usr/bin/false"):
            with (
                self.subTest(name),
                mock.patch.object(pages, "TESSERACT", name),
                self.assertLogs("openscansnap.pages", "ERROR"),
                self.assertRaises(sane.MissingTesseract),
            ):
                pages.missing_languages(["eng"])


class ColorfulnessTest(unittest.TestCase):
    def test_gray_is_not_colorful(self):
        self.assertLess(pages.colorfulness(np.full((10, 10, 3), 128, np.uint8)), 1)

    def test_saturated_colors_are_colorful(self):
        rgb = np.zeros((10, 10, 3), np.uint8)
        rgb[:5, :, 0] = 255
        rgb[5:, :, 2] = 255
        self.assertGreater(pages.colorfulness(rgb), pages.COLORFUL)


if __name__ == "__main__":
    unittest.main()
