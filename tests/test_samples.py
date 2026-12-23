"""Check scans in each private sample folder under samples/.

List one [[side]] in expected.toml per input TIFF, in scan order.
Set its expected mode. To check OCR, add a reads list of words or phrases
checked by eye. The PDF page for that side must contain the listed text. An
erased list names those of its texts that show-through removal is known to
damage: gray and color pages need not contain them; reads lists them too. turn is the clockwise turn,
in degrees, that makes the side upright, and size_mm its paper's width and
height then, before its text levels it. Its As scanned page is neither turned
nor cropped, and a side with a turn need not contain its texts there.
Every retained page whose mode levels text must also have level text.

The modes are those of the default scan mode, Automatic. Each sheet is also
made in every other scan mode, which must leave out the same blank sides, if
it leaves out any, and contain the same text.

Run python -m tests.test_samples --record NAME to refresh the modes
for the same TIFFs and keep the rest of each entry.
"""

import hashlib
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unicodedata
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

import numpy as np
import pypdfium2
import tomli_w
from PIL import Image, ImageDraw, ImageFont

from openscansnap import config, files, job, pages, pdf, sane, sheet
from openscansnap.options import ScanMode

SAMPLES = Path(__file__).resolve().parent.parent / "samples"
EXPECTED = "expected.toml"
IX500 = sane.MODELS["ScanSnap iX500"]  # the scanner of every sample
# the scan modes whose gray and color pages have show-through removed
CLEANED = (ScanMode.AUTO, ScanMode.GRAY, ScanMode.COLOR)
LEVEL_DEGREES = 0.5
SIZE_MM = 2.0  # of a page's width and height: each edge is found within half of it


def scan_sides(sample: Path) -> list[Path]:
    return sorted(sample.glob("page*.tif"))


def read_expected(sample: Path) -> list[dict]:
    expected = tomllib.loads((sample / EXPECTED).read_text())["side"]
    for number, side in enumerate(expected, 1):
        reads = side.get("reads", [])
        if not isinstance(reads, list) or not all(
            isinstance(phrase, str) for phrase in reads
        ):
            raise ValueError(
                f"{sample.name}: side {number} reads must be a list of strings"
            )
        if not set(side.get("erased", [])) <= set(reads):
            raise ValueError(f"{sample.name}: side {number} erased must be in reads")
    return expected


def expected_in(scan_mode: ScanMode, expected: list[dict]) -> list[dict]:
    """The entries of sides stored in scan_mode, from those in Automatic."""
    auto = scan_mode == ScanMode.AUTO
    drops = replace(config.default_options(), mode=scan_mode).in_effect().remove_blank
    stored = str(pages.FIXED_MODES.get(scan_mode, pages.Mode.LINEART))

    def readable(side: dict, mode: str, text: str) -> bool:
        if scan_mode == ScanMode.AS_SCANNED and side.get("turn"):
            return False
        cleaned = scan_mode in CLEANED and mode in (pages.Mode.GRAY, pages.Mode.COLOR)
        return not (cleaned and text in side.get("erased", []))

    entries = []
    for side in expected:
        if side["mode"] != "blank" or not drops:
            mode = side["mode"] if auto else stored
            reads = [t for t in side.get("reads", []) if readable(side, mode, t)]
            side = {**side, "mode": mode, "reads": reads}
        entries.append(side)
    return entries


def side_mode(side: job.SideResult) -> str:
    return str(side.mode) if side.mode is not None else "blank"


def paper_left(recipe: job.Recipe, size_mm: list[float]) -> list[float]:
    """The width and height of a sheet of size_mm after its page is turned level
    by recipe and cropped upright again: each edge loses up to the edge band."""
    if recipe.tilt is None or not recipe.options.level_text:
        return size_mm
    slope = abs(np.tan(recipe.tilt))
    return [
        side - min(across * slope, 2 * pages.EDGE_BAND_MM)
        for side, across in zip(size_mm, reversed(size_mm))
    ]


def normalized_text(text: str) -> str:
    """Ignore case and treat punctuation and whitespace as word separators."""
    text = unicodedata.normalize("NFC", text.casefold())
    text = "".join(
        " " if unicodedata.category(char).startswith("P") else char for char in text
    )
    return " ".join(text.split())


def samples() -> list[Path]:
    if not SAMPLES.is_dir():
        return []
    return sorted(p for p in SAMPLES.iterdir() if (p / EXPECTED).is_file())


@unittest.skipUnless(shutil.which(pages.TESSERACT), "needs Tesseract")
class SamplesTest(unittest.TestCase):
    @unittest.skipUnless(samples(), "no samples/ with expected.toml")
    def test_every_side_of_each_sample_has_an_entry(self):
        for sample in samples():
            with self.subTest(sample=sample.name):
                self.assertEqual(len(scan_sides(sample)), len(read_expected(sample)))

    def test_required_text_follows_retained_pages(self):
        dpi = 300
        size = (1500, 1800)
        font = ImageFont.load_default(size=54)
        first, last = "Northbound trains", "Southbound buses"
        phrases = [first, "", last]
        with tempfile.TemporaryDirectory() as tmp:
            sample = Path(tmp)
            for number, phrase in enumerate(phrases, 1):
                image = Image.new("RGB", size, "white")
                if phrase:
                    draw = ImageDraw.Draw(image)
                    for y in range(250, 1350, 125):
                        draw.text((250, y), phrase, fill="black", font=font)
                image.save(sample / f"page{number:04d}.tif", dpi=(dpi, dpi))
            expected = [
                {"mode": "lineart", "reads": [first]},
                {"mode": "blank"},
                {"mode": "lineart", "reads": [last]},
            ]
            sides = dict(enumerate(scan_sides(sample), 1))
            self.check_sides(sides, expected)
            expected[2]["reads"] = [first]
            with self.assertRaisesRegex(
                AssertionError, "side 3: required text 1 missing"
            ):
                self.check_sides(sides, expected)

    def check_sides(
        self,
        sides: dict[int, Path],
        expected: list[dict],
        scan_mode: ScanMode = ScanMode.AUTO,
    ) -> None:
        """Make the pages of sides, by their number in the scan, in scan_mode
        and compare each with its entry in expected."""
        options = replace(config.default_options(), mode=scan_mode)
        tilts = {}
        save_page = pdf.save_page

        def save_with_tilt(page, directory, number, options):
            radians = pages.text_tilt(page.image)
            if radians is not None:
                tilts[number] = float(np.degrees(radians))
            return save_page(page, directory, number, options)

        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            with mock.patch.object(pdf, "save_page", side_effect=save_with_tilt):
                assembled = job.assemble(
                    sides,
                    directory,
                    options,
                    model=IX500,
                )
            self.assertEqual(
                [side_mode(side) for side in assembled.sides],
                [side["mode"] for side in expected],
            )
            if scan_mode != ScanMode.AS_SCANNED:
                self.check_shape(assembled, expected)
            leveled = options.in_effect().level_text
            for number, degrees in tilts.items() if leveled else ():
                self.assertLessEqual(
                    abs(degrees), LEVEL_DEGREES, f"side {number}: its text is not level"
                )
            if any(side.get("reads") for side in expected):
                self.check_pdf_text(assembled, expected, directory / "sample.pdf")

    def check_shape(self, assembled: job.Assembled, expected: list[dict]) -> None:
        for side, reference in zip(assembled.sides, expected, strict=True):
            if side.page is None:
                continue
            if "turn" in reference:
                self.assertEqual(
                    side.recipe.turn, reference["turn"], f"side {side.number}: turn"
                )
            if "size_mm" in reference:
                with Image.open(side.page) as page:
                    size = [
                        pixels / dpi * sheet.MM_PER_INCH
                        for pixels, dpi in zip(page.size, page.info["dpi"])
                    ]
                np.testing.assert_allclose(
                    size,
                    paper_left(side.recipe, reference["size_mm"]),
                    atol=SIZE_MM,
                    err_msg=f"side {side.number}: size",
                )

    def check_pdf_text(
        self,
        assembled: job.Assembled,
        expected: list[dict],
        path: Path,
    ) -> None:
        self.assertTrue(assembled.pages, "sample requires text but has no PDF pages")
        path.touch()
        job.make_pdf(assembled.pages, path)
        indexes = {side.number: index for index, side in enumerate(assembled.pages)}
        with pypdfium2.PdfDocument(path) as document:
            self.assertEqual(len(document), len(assembled.pages))
            for side, reference in zip(assembled.sides, expected, strict=True):
                reads = reference.get("reads", [])
                if not reads:
                    continue
                self.assertIsNotNone(side.page, f"side {side.number}: no PDF page")
                page = document[indexes[side.number]]
                text = normalized_text(page.get_textpage().get_text_bounded())
                for index, phrase in enumerate(reads, 1):
                    phrase = normalized_text(phrase)
                    self.assertTrue(
                        phrase and f" {phrase} " in f" {text} ",
                        f"side {side.number}: required text {index} missing from the PDF",
                    )


@unittest.skipUnless(samples(), "no samples/ with expected.toml")
class PrivacyTest(unittest.TestCase):
    """AGENTS.md's standing rule: nothing about the scans is published."""

    def test_no_sample_name_or_text_is_in_the_repository(self):
        names = {sample.name.casefold() for sample in samples()}
        texts = {
            normalized_text(text)
            for sample in samples()
            for side in read_expected(sample)
            for text in side.get("reads", [])
            if len(text.split()) >= 3  # shorter ones are anywhere
        }
        for source, content in self.published():
            for number, line in enumerate(content.splitlines(), 1):
                found = [name for name in names if name in line.casefold()]
                found += [text for text in texts if text in normalized_text(line)]
                self.assertEqual(found, [], f"{source}:{number}")

    def published(self):
        """The name and text of every file git has or would add, but for others'
        licenses, and the messages of the commits not pushed yet."""
        root = SAMPLES.parent

        def git(*args):
            return subprocess.check_output(["git", *args], cwd=root, text=True)

        yield "commit messages", git("log", "--format=%B", "HEAD", "--not", "--remotes")
        files = git("ls-files", "-z", "--cached", "--others", "--exclude-standard")
        for name in filter(None, files.split("\0")):
            if (root / name).is_file() and "licenses" not in Path(name).parts:
                yield name, name + " " + (root / name).read_text(errors="ignore")


def sheet_test(sample: Path, first: int):
    """A test, in every scan mode, of the sheet of sample whose front is side
    number first."""

    def test(self):
        numbers = range(first, first + job.SIDES_PER_SHEET)
        sides = {
            n: side for n, side in enumerate(scan_sides(sample), 1) if n in numbers
        }
        expected = read_expected(sample)[first - 1 : numbers.stop - 1]
        measured = {}
        measure_sheet = job.measure_sheet

        def measure_once(paths, number, dpi, options, *rest):
            """Measuring takes most of the time, and gives the same for the
            modes that take the same document steps."""
            steps = replace(options.in_effect(), mode=ScanMode.AUTO)
            key = (steps, options.level_text)
            if key not in measured:
                measured[key] = measure_sheet(paths, number, dpi, options, *rest)
            return [
                replace(
                    side,
                    recipe=replace(
                        side.recipe,
                        options=replace(side.recipe.options, mode=options.mode),
                    ),
                )
                for side in measured[key]
            ]

        read = {}
        make_pdf = job.make_pdf

        def make_pdf_once(made, path):
            """Reading takes most of the rest, and modes can store the same
            pages: Automatic's are often those of Black and white."""
            key = tuple(
                (side.page.suffix, side.page.read_bytes(), side.recipe.told)
                for side in made
            )
            if key not in read:
                make_pdf(made, path)
                read[key] = path.read_bytes()
            path.write_bytes(read[key])

        texts = {}
        tesseract = pages.tesseract

        def tesseract_once(ink, *args):
            """The modes have many of the same images read."""
            key = (ink.shape, hashlib.sha256(np.ascontiguousarray(ink)).digest(), args)
            if key not in texts:
                texts[key] = tesseract(ink, *args)
            return texts[key]

        with (
            mock.patch.object(job, "measure_sheet", measure_once),
            mock.patch.object(job, "make_pdf", make_pdf_once),
            mock.patch.object(pages, "tesseract", tesseract_once),
        ):
            for mode in ScanMode:
                with self.subTest(mode=str(mode)):
                    self.check_sides(sides, expected_in(mode, expected), mode)

    return test


# A test per sheet, so that they can run at once: a sheet's pages depend on its
# own two sides alone (test_a_sheet_in_a_stack_is_made_as_it_is_alone).
for _sample in samples():
    for _first in range(1, len(scan_sides(_sample)) + 1, job.SIDES_PER_SHEET):
        setattr(
            SamplesTest,
            f"test_{_sample.name.replace('-', '_')}_from_side_{_first:02d}",
            sheet_test(_sample, _first),
        )


def record(sample: Path) -> None:
    sides = scan_sides(sample)
    if not sides:
        raise SystemExit(f"{sample.name}: add the input TIFFs before recording modes.")
    path = sample / EXPECTED
    old = read_expected(sample) if path.is_file() else []
    if any(side.get("reads") for side in old) and len(old) != len(sides):
        raise SystemExit(
            f"{sample.name} has {len(sides)} TIFFs. Update the {len(old)} side entries "
            f"in {EXPECTED} before recording."
        )
    with tempfile.TemporaryDirectory() as tmp:
        assembled = job.assemble(
            dict(enumerate(sides, 1)),
            Path(tmp),
            config.default_options(),
            model=IX500,
        )
    result = [{"mode": side_mode(side)} for side in assembled.sides]
    for side, previous in zip(result, old):
        kept = ("reads", "erased", "turn", "size_mm")
        side.update({key: previous[key] for key in kept if key in previous})
    contents = "# Check each side's mode by eye.\n" + tomli_w.dumps({"side": result})
    files.replace_file(path, contents.encode(), files.PRIVATE_FILE)
    print(sample.name, [side["mode"] for side in result])


if __name__ == "__main__":
    if sys.argv[1:2] == ["--record"]:
        for name in sys.argv[2:]:
            record(SAMPLES / name)
    else:
        unittest.main()
