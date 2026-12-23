"""Check scans in each private sample folder under samples/.

List one [[side]] in expected.toml per input TIFF, in scan order.
Set its expected mode. To check OCR, add a reads list of words or phrases
checked by eye. The PDF page for that side must contain the listed text.
Every retained page must also have level text.

Run python -m tests.test_samples --record NAME to refresh the modes
for the same TIFFs and keep their reads lists.
"""

import shutil
import sys
import tempfile
import tomllib
import unicodedata
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import pypdfium2
import tomli_w
from PIL import Image, ImageDraw, ImageFont

from openscansnap import config, files, job, pages, pdf, sane

SAMPLES = Path(__file__).resolve().parent.parent / "samples"
EXPECTED = "expected.toml"
IX500 = sane.MODELS["ScanSnap iX500"]  # the scanner of every sample
LEVEL_DEGREES = 0.5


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
    return expected


def side_mode(side: job.SideResult) -> str:
    return str(side.mode) if side.mode is not None else "blank"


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

    def check_sides(self, sides: dict[int, Path], expected: list[dict]) -> None:
        """Make the pages of sides, by their number in the scan, and compare
        each with its entry in expected."""
        options = config.default_options()
        tilts = {}
        save_page = pdf.save_page

        def save_with_tilt(page, directory, number):
            radians = pages.text_tilt(page.image)
            if radians is not None:
                tilts[number] = float(np.degrees(radians))
            return save_page(page, directory, number)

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
            for number, degrees in tilts.items():
                self.assertLessEqual(
                    abs(degrees), LEVEL_DEGREES, f"side {number}: its text is not level"
                )
            if any(side.get("reads") for side in expected):
                self.check_pdf_text(assembled, expected, directory / "sample.pdf")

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


def sheet_test(sample: Path, first: int):
    """A test of the sheet of sample whose front is side number first."""

    def test(self):
        numbers = range(first, first + job.SIDES_PER_SHEET)
        sides = {
            n: side for n, side in enumerate(scan_sides(sample), 1) if n in numbers
        }
        self.check_sides(sides, read_expected(sample)[first - 1 : numbers.stop - 1])

    return test


# A test per sheet, so that they can run at once: a sheet's pages depend on its
# own two sides alone (job.assemble).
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
        if "reads" in previous:
            side["reads"] = previous["reads"]
    contents = "# Check each side's mode by eye.\n" + tomli_w.dumps({"side": result})
    files.replace_file(path, contents.encode(), files.PRIVATE_FILE)
    print(sample.name, [side["mode"] for side in result])


if __name__ == "__main__":
    if sys.argv[1:2] == ["--record"]:
        for name in sys.argv[2:]:
            record(SAMPLES / name)
    else:
        unittest.main()
