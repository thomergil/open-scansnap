"""The language of a page's text, for OCR, when the scan's language is
Automatic.

Tesseract's orientation and script detection (its "osd" data, which also
turns pages upright) names the page's script, unless the page reads better
in English: Latin capitals look like Cyrillic and Greek ones. A script that
one installed language is written in settles it (Greek, Thai); for a script
of several (Latin, Cyrillic, Arabic, Han), the page is read and py3langid (a
language identifier, BSD licensed) names the language among them.
"""

import functools
import logging
import re
from concurrent.futures import ThreadPoolExecutor

import numpy as np
from py3langid import langid

from . import pages
from .options import LANGUAGE_SEPARATOR

log = logging.getLogger(__name__)

# A side whose language cannot be told is read in this; so is a PDF none of
# whose pages names a language
FALLBACK = "eng"
LATIN = "Latin"
OSD_SCRIPT = re.compile(r"^Script: (\w+)$", re.MULTILINE)
# The bundled languages (packaging/macos/languages.txt and English) by script,
# as Tesseract names the script
LATIN_LANGUAGES = (
    "eng", "spa", "fra", "deu", "ita", "por", "nld", "swe", "dan", "nor", "fin",
    "pol", "ces", "slk", "hun", "ron", "hrv", "slv", "tur", "vie", "ind", "msa",
)  # fmt: skip
SCRIPT_LANGUAGES = {
    LATIN: LATIN_LANGUAGES,
    "Cyrillic": ("rus", "ukr", "bul"),
    "Greek": ("ell",),
    "Arabic": ("ara", "fas"),
    "Hebrew": ("heb",),
    "Han": ("chi_sim", "chi_tra", "jpn"),  # Japanese written mostly in kanji too
    "Japanese": ("jpn",),
    "Hiragana": ("jpn",),
    "Katakana": ("jpn",),
    "Hangul": ("kor",),
    "Korean": ("kor",),
    "Thai": ("tha",),
    "Devanagari": ("hin",),
    "Bengali": ("ben",),
}
# py3langid's codes (ISO 639-1) for Tesseract's; it does not tell simplified
# from traditional Chinese, so both are read
ISO = {
    "eng": "en", "spa": "es", "fra": "fr", "deu": "de", "ita": "it", "por": "pt",
    "nld": "nl", "swe": "sv", "dan": "da", "nor": "no", "fin": "fi", "pol": "pl",
    "ces": "cs", "slk": "sk", "hun": "hu", "ron": "ro", "hrv": "hr", "slv": "sl",
    "tur": "tr", "vie": "vi", "ind": "id", "msa": "ms", "rus": "ru", "ukr": "uk",
    "bul": "bg", "ell": "el", "ara": "ar", "fas": "fa", "heb": "he", "chi_sim": "zh",
    "chi_tra": "zh", "jpn": "ja", "kor": "ko", "tha": "th", "hin": "hi", "ben": "bn",
}  # fmt: skip
# Languages py3langid does not tell apart reliably, read together: standard
# Indonesian and Malay share most of their words (measured, 2026-11-23)
READ_TOGETHER = ({"id", "ms"},)
LEAST_TEXT = 20  # characters py3langid needs to tell a language
# Minimum probability for py3langid's best guess. Real text scores close to
# 1.0; OCR noise from a nearly blank page scores around 0.07.
MIN_CONFIDENCE = 0.5


def detect(side: pages.Detection, installed: set[str]) -> str | None:
    """Return the side's Tesseract language(s), joined by LANGUAGE_SEPARATOR,
    or None when they cannot be told.

    Only installed languages are considered. The side is turned upright as
    the orientation report proposes before OCR. A side of another script
    that reads better in English is taken for Latin, the way up English
    reads best. Latin-script text is OCRed
    in English, which is enough for identification; other scripts are OCRed
    in all their candidate languages. If there is too little text or the
    guess is not confident, return None for Latin script, or all of the
    script's installed languages otherwise. None too for a script no
    installed language is written in.
    """
    script = page_script(side.report) or LATIN  # Little text: assume Latin.
    candidates = [c for c in SCRIPT_LANGUAGES.get(script, ()) if c in installed]
    turn = pages.proposed_turn(side.report)
    upright = pages.turned_ink(side.ink, turn)
    if script != LATIN and candidates:
        english = _upright_in_english(side.ink, turn, side.dpi, candidates)
        if english is not None:
            log.debug("language: %s script reads better in English", script)
            script = LATIN
            candidates = [c for c in LATIN_LANGUAGES if c in installed]
            upright = english
    if len(candidates) <= 1:
        return candidates[0] if candidates else None
    reading = FALLBACK if script == LATIN else LANGUAGE_SEPARATOR.join(candidates)
    untold = None if script == LATIN else reading
    text = pages.read_text(upright, side.dpi, reading)
    if len(text.strip()) < LEAST_TEXT:
        return untold
    identifier = language_identifier()
    identifier.set_languages(sorted({ISO[code] for code in candidates}))
    scores = dict(identifier.rank(text))
    iso = max(scores, key=scores.get)
    alike = next((group for group in READ_TOGETHER if iso in group), {iso})
    confidence = sum(scores.get(code, 0.0) for code in alike)
    if confidence <= MIN_CONFIDENCE:
        log.debug(
            "language: low confidence (%s script, best guess %s at %.2f)",
            script,
            iso,
            confidence,
        )
        return untold
    found = LANGUAGE_SEPARATOR.join(code for code in candidates if ISO[code] in alike)
    log.debug("language: %s (%s script)", found, script)
    return found


def _upright_in_english(
    ink: np.ndarray, turn: int, dpi: int, candidates: list[str]
) -> np.ndarray | None:
    """ink as scanned or turned clockwise by turn, whichever Tesseract reads
    more of in English, if that is more than it reads in candidates (the
    languages of the script its orientation and script detection named)
    either way; None otherwise.

    Capitals such as A, B, E, H, K, M, O, P, T and X are alike in Latin,
    Cyrillic and Greek: an English tax bill with headings in capitals was
    named Cyrillic, at script confidence 0.5, and read as Ukrainian
    (2026-12-15: 445 words read in English, 379 in Russian, Ukrainian and
    Bulgarian). The turn the report proposes with a wrong script can be
    wrong too: an upright English bank statement was named Arabic, upside
    down (2026-12-15: 900 words read in English as scanned, 328 turned; 364
    and 366 in Arabic and Persian).
    """
    ways = [ink, pages.turned_ink(ink, turn)] if turn else [ink]
    readings = [
        (way, language)
        for language in (FALLBACK, LANGUAGE_SEPARATOR.join(candidates))
        for way in ways
    ]
    with ThreadPoolExecutor(max_workers=len(readings)) as pool:
        words = list(
            pool.map(lambda r: pages.readable_words(r[0], dpi, r[1]), readings)
        )
    english, other = words[: len(ways)], words[len(ways) :]
    if max(english) <= max(other):
        return None
    return ways[english.index(max(english))]


@functools.cache
def language_identifier() -> langid.LanguageIdentifier:
    """Return a cached py3langid identifier with normalized probabilities.

    Loading the model takes about a quarter second. The instance is private
    to this module because set_languages mutates it.
    """
    return langid.LanguageIdentifier.from_model_file(langid.MODEL_FILE, norm_probs=True)


def page_script(report: str | None) -> str | None:
    """Tesseract's name for the script in its orientation and script report;
    None when the side has too little text to tell."""
    found = OSD_SCRIPT.search(report or "")
    return found.group(1) if found else None
