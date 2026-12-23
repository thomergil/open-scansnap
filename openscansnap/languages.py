"""The language of a page's text, for OCR, when the scan's language is
Automatic.

Tesseract's orientation and script detection (its "osd" data, which also
turns pages upright) names the page's script. A script other than Latin is
kept only if more characters read in its languages than in English. One
installed language written in the script then settles it (Greek, Thai); for a
script of several (Latin, Cyrillic, Arabic, Han), py3langid (a language
identifier, BSD licensed) names each paragraph's language among them.
"""

import collections
import functools
import logging
import re
import threading

from py3langid import langid

from . import pages
from .options import LANGUAGE_SEPARATOR

log = logging.getLogger(__name__)

# Held while the identifier is used: the scan's and the review's threads share
# it, and set for one side's languages it is wrong for another's
_IDENTIFYING = threading.Lock()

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
# A page is read in the languages of at least this share of its text: each more
# makes it read slower, and a line or two do not need it.
LEAST_SHARE = 0.1
# Minimum probability for py3langid's best guess. Real text scores close to
# 1.0; OCR noise from a nearly blank page scores around 0.07.
MIN_CONFIDENCE = 0.5


def detect(side: pages.Detection, installed: set[str]) -> str | None:
    """Return the side's Tesseract language(s), joined by LANGUAGE_SEPARATOR,
    most text first, or None when they cannot be told.

    Only installed languages are considered; None for a script none of them
    is written in. Latin-script text is OCRed in English, which is enough for
    identification. Another script is OCRed in all its languages, and kept
    only if more then reads than in English: the orientation report can
    mistake Latin text and pictures for another script. None when fewer than
    pages.LEAST_TEXT characters of it read. Each paragraph names its language,
    or the whole side does when no paragraph can. When that cannot either,
    None for Latin script, and all of the script's languages otherwise.
    """
    script = page_script(side.report) or LATIN  # Little text: assume Latin.
    candidates = _candidates(script, installed)
    if not candidates:
        return None
    words = None
    if script != LATIN:
        words, english = _read(side, candidates), _read(side, [FALLBACK])
        readable = pages.readable_characters(words)
        if readable <= pages.readable_characters(english):
            log.debug("language: reads better as Latin than as %s", script)
            script, candidates, words = LATIN, _candidates(LATIN, installed), english
        elif readable < pages.LEAST_TEXT:
            return None
    if len(candidates) <= 1:
        return candidates[0] if candidates else None
    if words is None:
        words = _read(side, [FALLBACK])
    paragraphs = pages.paragraphs(words)
    found = _identify(paragraphs, candidates) or _identify(
        [" ".join(paragraphs)], candidates
    )
    log.debug("language: %s (%s script)", "+".join(found) or "not told", script)
    if found:
        return LANGUAGE_SEPARATOR.join(found)
    return None if script == LATIN else LANGUAGE_SEPARATOR.join(candidates)


def _read(side: pages.Detection, languages: list[str]) -> list[dict[str, str]]:
    """The side's words read in languages, as scanned or turned as its
    orientation report proposes, whichever reads more: the report can be
    wrong."""
    return max(
        (
            pages.read_words(
                pages.turned_ink(side.ink, turn),
                side.dpi,
                LANGUAGE_SEPARATOR.join(languages),
            )
            for turn in {0, pages.proposed_turn(side.report)}
        ),
        key=pages.readable_characters,
    )


def _candidates(script: str, installed: set[str]) -> list[str]:
    return [c for c in SCRIPT_LANGUAGES.get(script, ()) if c in installed]


def _identify(texts: list[str], candidates: list[str]) -> list[str]:
    """The candidates that texts are written in, most letters first; texts
    too short or too unsure to tell are passed over, and so are languages of
    less than LEAST_SHARE of the letters whose language was told: a page read
    in many reads slowly."""
    counts = {text: sum(char.isalpha() for char in text) for text in texts}
    long_enough = [text for text in texts if counts[text] >= pages.LEAST_TEXT]
    letters: collections.Counter[str] = collections.Counter()
    told = 0
    for text, scores in zip(long_enough, _ranks(long_enough, candidates)):
        count = counts[text]
        iso = max(scores, key=scores.get)
        alike = next((group for group in READ_TOGETHER if iso in group), {iso})
        if sum(scores.get(code, 0.0) for code in alike) > MIN_CONFIDENCE:
            letters.update(dict.fromkeys(alike, count))
            told += count
    ranked = sorted(candidates, key=lambda code: -letters[ISO[code]])
    least = max(1, LEAST_SHARE * told)
    return [code for code in ranked if letters[ISO[code]] >= least]


def _ranks(texts: list[str], candidates: list[str]) -> list[dict[str, float]]:
    """For each of texts, how likely py3langid finds it to be in each of the
    candidates' languages, by its codes."""
    with _IDENTIFYING:
        identifier = language_identifier()
        identifier.set_languages(sorted({ISO[code] for code in candidates}))
        return [dict(identifier.rank(text)) for text in texts]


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
