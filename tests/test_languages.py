"""Telling a page's language for OCR, when the language is Automatic."""

import sys
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

from openscansnap import config, languages, options, pages

# the build's reader of packaging/macos/languages.txt
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "packaging" / "macos"))
import languagelist

INSTALLED = {"eng", "nld", "deu", "fra", "rus", "ukr", "osd"}
PAGE = np.zeros((10, 10), dtype=bool)
# Universal Declaration of Human Rights, article 1
DUTCH = "Alle mensen worden vrij en gelijk in waardigheid en rechten geboren."
INDONESIAN = (
    "Semua orang dilahirkan merdeka dan mempunyai martabat dan hak-hak "
    "yang sama. Mereka dikaruniai akal dan hati nurani."
)
ENGLISH = "All human beings are born free and equal in dignity and rights."


RUSSIAN = "Все люди рождаются свободными и равными в своем достоинстве и правах."


def report(script: str) -> str:
    return f"Orientation in degrees: 0\nRotate: 0\nScript: {script}\nScript confidence: 5\n"


def words(*paragraphs: str, confidence: int = 90) -> list[dict[str, str]]:
    """pages.read_words' table of the words of paragraphs."""
    return [
        {"block_num": "1", "par_num": str(n), "conf": str(confidence), "text": word}
        for n, paragraph in enumerate(paragraphs, 1)
        for word in paragraph.split()
    ]


class DetectTest(unittest.TestCase):
    def detect(self, osd, *text, installed=INSTALLED, in_english=()):
        """detect on a side whose orientation and script report is osd, and
        that reads as the paragraphs of text, or in_english when read in
        English and the script is another; and the mock of reading it."""
        side = SimpleNamespace(image=None, ink=PAGE, dpi=300, report=osd)

        def read_words(ink, dpi, language):
            other = "Latin" not in (osd or "Latin")
            return words(*(in_english if other and language == "eng" else text))

        with mock.patch.object(pages, "read_words", side_effect=read_words) as read:
            return languages.detect(side, installed), read

    def test_a_script_of_one_installed_language_settles_it(self):
        greek = "Όλοι οι άνθρωποι γεννιούνται ελεύθεροι και ίσοι."
        found, _ = self.detect(report("Greek"), greek, installed=INSTALLED | {"ell"})
        self.assertEqual(found, "ell")

    def test_latin_text_taken_for_another_script_is_identified(self):
        # Latin text can look like another script; read in that script's
        # languages, less comes out than in English
        for script in ("Cyrillic", "Greek"):
            with self.subTest(script=script):
                found, _ = self.detect(
                    report(script),
                    "Жщ Фбц",
                    installed=INSTALLED | {"ell"},
                    in_english=[ENGLISH],
                )
                self.assertEqual(found, "eng")

    def test_a_drawing_taken_for_another_script_tells_nothing(self):
        self.assertIsNone(self.detect(report("Cyrillic"), "Ок")[0])

    def test_each_paragraph_names_its_language(self):
        found, _ = self.detect(report("Latin"), DUTCH, ENGLISH, DUTCH)
        self.assertEqual(found, "nld+eng")  # most text first

    def test_paragraphs_too_short_to_tell_name_it_together(self):
        found, _ = self.detect(report("Latin"), *DUTCH.split())
        self.assertEqual(found, "nld")

    def test_languages_read_together_count_once(self):
        # beside a language with a partner, another needs no larger share
        found, _ = self.detect(
            report("Latin"),
            *[INDONESIAN] * 4,
            ENGLISH,
            installed=INSTALLED | {"ind", "msa"},
        )
        self.assertEqual(set(found.split("+")), {"ind", "msa", "eng"})

    def test_a_line_in_another_language_does_not_count(self):
        found, _ = self.detect(report("Latin"), *[ENGLISH] * 12, DUTCH)
        self.assertEqual(found, "eng")

    def test_a_script_of_several_is_read_to_tell(self):
        found, read = self.detect(report("Cyrillic"), RUSSIAN)
        self.assertEqual(found, "rus")
        read_in = {call.args[2] for call in read.call_args_list}
        self.assertEqual(read_in, {"rus+ukr", "eng"})

    def test_a_side_is_read_whichever_way_reads_more(self):
        ink = np.arange(6).reshape(2, 3) > 2
        upside_down = np.rot90(ink, 2)
        proposal = report("Latin").replace("Rotate: 0", "Rotate: 180")
        for upright in (ink, upside_down):  # the proposal wrong, and right
            side = SimpleNamespace(image=None, ink=ink, dpi=300, report=proposal)

            def read_words(mask, dpi, language, upright=upright):
                return words(DUTCH if np.array_equal(mask, upright) else "wq zjk")

            with (
                self.subTest(proposal_is_right=upright is upside_down),
                mock.patch.object(pages, "read_words", side_effect=read_words),
            ):
                self.assertEqual(languages.detect(side, INSTALLED), "nld")

    def test_a_wrong_script_with_a_wrong_turn_is_read_as_scanned(self):
        # upside down, English can read less than the other script does
        ink = np.arange(6).reshape(2, 3) > 2
        proposal = report("Arabic").replace("Rotate: 0", "Rotate: 180")
        side = SimpleNamespace(image=None, ink=ink, dpi=300, report=proposal)

        def read_words(mask, dpi, language):
            if language != "eng":
                return words("ابجد هوز حطي كلمن سعفص")
            return words(ENGLISH if np.array_equal(mask, ink) else "wq zjk")

        with mock.patch.object(pages, "read_words", side_effect=read_words):
            found = languages.detect(side, INSTALLED | {"ara", "fas"})
        self.assertEqual(found, "eng")

    def test_latin_text_is_identified(self):
        for text, language in ((DUTCH, "nld"), (ENGLISH, "eng")):
            with self.subTest(language=language):
                self.assertEqual(self.detect(report("Latin"), text)[0], language)

    def test_only_installed_languages_are_named(self):
        found, _ = self.detect(report("Latin"), DUTCH, installed={"eng", "deu", "osd"})
        self.assertIn(found, {"eng", "deu"})

    def test_too_little_to_tell(self):
        for osd in (None, report("Latin")):
            with self.subTest(osd=osd):
                self.assertIsNone(self.detect(osd, "Aan")[0])

    def test_low_confidence_tells_nothing(self):
        # letters of no language, as OCR reads marks that are not text
        noise = "WQZKX 402 VJPQ 7 XZWK 55 QJVX PZ KWQ"
        for osd in (None, report("Latin")):
            with self.subTest(osd=osd):
                self.assertIsNone(self.detect(osd, noise)[0])

    def test_another_script_too_little_to_tell_reads_all_its_languages(self):
        # the script itself is told, so its languages are, on a page of numbers
        text = "Ок " + "2026 1231 " * 5
        self.assertEqual(self.detect(report("Cyrillic"), text)[0], "rus+ukr")

    def test_a_language_read_together_is_named_without_its_partner(self):
        # Indonesian and Malay are read together; either may be installed alone
        malay = (
            "Semua manusia dilahirkan bebas dan samarata dari segi kemuliaan "
            "dan hak-hak. Mereka mempunyai pemikiran dan perasaan hati."
        )
        for text, language in ((INDONESIAN, "ind"), (malay, "msa")):
            with self.subTest(language=language):
                found, _ = self.detect(
                    report("Latin"), text, installed={"eng", language, "osd"}
                )
                self.assertEqual(found, language)

    def test_text_tells_when_the_script_cannot(self):
        # Tesseract names no script on a page with little text; reading it
        # can still tell the language
        self.assertEqual(self.detect(None, DUTCH)[0], "nld")

    def test_a_script_no_installed_language_is_written_in(self):
        self.assertIsNone(self.detect(report("Thai"))[0])
        self.assertIsNone(self.detect(report("Fraktur"))[0])


class BundledTest(unittest.TestCase):
    def test_every_bundled_language_can_be_detected(self):
        bundled = {
            name.removesuffix(languagelist.DATA) for name in languagelist.data_files()
        } | {"eng"}  # with Tesseract itself
        self.assertEqual(set(languages.ISO), bundled)
        self.assertEqual(set().union(*languages.SCRIPT_LANGUAGES.values()), bundled)


class PrepareTest(unittest.TestCase):
    def test_prepare_needs_the_sides_language(self):
        automatic = replace(
            config.default_options(), language=options.AUTOMATIC_LANGUAGE
        )
        with self.assertRaises(ValueError):
            pages.prepare(None, 300, automatic)


if __name__ == "__main__":
    unittest.main()
