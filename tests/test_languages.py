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
DUTCH = "U krijgt deze brief omdat u vanaf nu uw werkelijk rendement mag doorgeven."
ENGLISH = "Your concealed permit expires soon; renew it online with your phone."


def report(script: str) -> str:
    return f"Orientation in degrees: 0\nRotate: 0\nScript: {script}\nScript confidence: 5\n"


class DetectTest(unittest.TestCase):
    def detect(self, osd, text="", installed=INSTALLED, words=None):
        """detect on a side whose orientation and script report is osd, that
        reads as text, and of which Tesseract reads words[language] words
        (none if not given); and the mock of reading it."""
        side = SimpleNamespace(image=None, ink=PAGE, dpi=300, report=osd)
        words = words or {}
        with (
            mock.patch.object(pages, "read_text", return_value=text) as read,
            mock.patch.object(
                pages,
                "readable_words",
                side_effect=lambda ink, dpi, language: words.get(language, 0.0),
            ),
        ):
            return languages.detect(side, installed), read

    def test_a_script_of_one_installed_language_settles_it(self):
        found, read = self.detect(
            report("Greek"), installed=INSTALLED | {"ell"}, words={"ell": 40}
        )
        self.assertEqual(found, "ell")
        read.assert_not_called()  # nothing to identify

    def test_a_script_of_several_is_read_to_tell(self):
        russian = (
            "Все люди рождаются свободными и равными в своем достоинстве и правах."
        )
        found, read = self.detect(
            report("Cyrillic"), russian, words={"rus+ukr": 40, "eng": 5}
        )
        self.assertEqual(found, "rus")
        self.assertEqual(read.call_args.args[2], "rus+ukr")  # read in its languages

    def test_a_script_that_reads_better_in_english_is_latin(self):
        # Latin capitals look like Cyrillic and Greek ones: OSD named an
        # English tax bill Cyrillic (2026-12-15)
        for script, installed, words in (
            ("Cyrillic", INSTALLED, {"eng": 445, "rus+ukr": 379}),
            ("Greek", INSTALLED | {"ell"}, {"eng": 445, "ell": 300}),
        ):
            with self.subTest(script=script):
                found, read = self.detect(report(script), ENGLISH, installed, words)
                self.assertEqual(found, "eng")
                self.assertEqual(read.call_args.args[2], "eng")

    def test_english_is_read_either_way_up_against_another_script(self):
        # OSD named an upright English bank statement Arabic, and proposed
        # turning it upside down (2026-12-15)
        side = SimpleNamespace(
            image=None,
            ink=np.arange(6).reshape(2, 3) > 2,
            dpi=300,
            report=report("Arabic").replace("Rotate: 0", "Rotate: 180"),
        )

        def words(ink, dpi, language):
            as_scanned = np.array_equal(ink, side.ink)
            return {
                ("eng", True): 900,
                ("eng", False): 328,
                ("ara+fas", True): 364,
                ("ara+fas", False): 366,
            }[language, as_scanned]

        with (
            mock.patch.object(pages, "read_text", return_value=ENGLISH) as read,
            mock.patch.object(pages, "readable_words", side_effect=words),
        ):
            found = languages.detect(side, INSTALLED | {"ara", "fas"})
        self.assertEqual(found, "eng")
        np.testing.assert_array_equal(read.call_args.args[0], side.ink)

    def test_a_side_upside_down_is_read_upright(self):
        side = SimpleNamespace(
            image=None,
            ink=np.arange(6).reshape(2, 3) > 2,
            dpi=300,
            report=report("Latin").replace("Rotate: 0", "Rotate: 180"),
        )
        with mock.patch.object(pages, "read_text", return_value=DUTCH) as read:
            languages.detect(side, INSTALLED)
        np.testing.assert_array_equal(read.call_args.args[0], np.rot90(side.ink, 2))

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
        # OCR noise from a nearly blank page
        noise = "So CU <> 200 200 . 200 919000 €'S96LBLOL 6L8 s"
        for osd in (None, report("Latin")):
            with self.subTest(osd=osd):
                self.assertIsNone(self.detect(osd, noise)[0])

    def test_another_script_too_little_to_tell_reads_all_its_languages(self):
        # the script itself is told, so its languages are
        self.assertEqual(self.detect(report("Cyrillic"), "Ок")[0], "rus+ukr")

    def test_a_language_read_together_is_named_without_its_partner(self):
        # Indonesian and Malay are read together; either may be installed alone
        indonesian = (
            "Semua orang dilahirkan merdeka dan mempunyai martabat dan hak-hak "
            "yang sama. Mereka dikaruniai akal dan hati nurani."
        )
        malay = (
            "Semua manusia dilahirkan bebas dan samarata dari segi kemuliaan "
            "dan hak-hak. Mereka mempunyai pemikiran dan perasaan hati."
        )
        for text, language in ((indonesian, "ind"), (malay, "msa")):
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
