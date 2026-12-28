"""SANE's fujitsu backend over Wi-Fi, against the fake iX500 on localhost.
Needs the patched SANE built into sane-prefix/ (see docs/DEVELOPMENT.md)."""

import argparse
import contextlib
import ctypes
import io
import os
import re
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import fake_ix500
import fake_usb
import numpy as np
import pikepdf
from fake_ix500 import FakeIX500, Scanner
from PIL import Image, ImageDraw, ImageFont
from test_pages import LETTER, text_page

from openscansnap import __main__ as cli
from openscansnap import bundle, config, job, monitor, pages, sane, saneapi

SANE_SOURCE = Path(__file__).parent.parent / "sane-backends"
HOSTID = 0x1122334455667788
IX500 = sane.MODELS["ScanSnap iX500"]
DEVICE = sane.DEVICE_PREFIX + fake_ix500.HOST
WIFI = sane.Target(DEVICE, IX500)
KEEP_ALIVE_WITHIN = 12  # seconds: the backend's VENS_KEEPALIVE_SECONDS, and some
# Shorter than the iX500's 40 s, for a test to outlast it, but longer than a
# pause of a busy Mac
SHORT_RESERVATION = 18
IDLE_SECONDS = 21  # more than the backend's VENS_IDLE_MAX
# An iX500's sheet can be this long: 17628 / 1200 inch (VENS_AREA_LENGTH)
LONGEST_SHEET_MM = 373.126
GOOD, DEVICE_BUSY, IO_ERROR = 0, 3, 9  # SANE_Status
BACKING = (232, 232, 232)  # the scanner's gray backing around the sheet
SCAN_AREA = (LETTER[0] + 58, LETTER[1] + 100)
LOCALLY_ADMINISTERED = 0x02  # first byte of a MAC that no vendor assigned
RED, BLUE = (220, 30, 30), (30, 60, 220)
POINTS_PER_INCH = 72


def side(page: Image.Image | None) -> bytes:
    """A side as the scanner sends it: the sheet on the backing, as JPEG."""
    area = Image.new("RGB", SCAN_AREA, BACKING)
    area.paste(page or Image.new("RGB", LETTER, (250, 250, 250)), (29, 40))
    return jpeg(area)


def marked(word: str) -> Image.Image:
    """A text page with word in large type at the top."""
    page = text_page()
    ImageDraw.Draw(page).text(
        (300, 150), word, fill=(0, 0, 0), font=ImageFont.load_default(size=120)
    )
    return page


def jpeg(image: Image.Image) -> bytes:
    out = io.BytesIO()
    image.save(out, "JPEG", quality=90, dpi=(300, 300))
    return out.getvalue()


def color_of(path: Path) -> str:
    with Image.open(path) as image:
        r, _, b = np.asarray(image.convert("RGB")).reshape(-1, 3).mean(0)
    return "red" if r > b else "blue"


@unittest.skipUnless(SANE_SOURCE.exists(), "needs the SANE source, sane-backends/")
class VersionTest(unittest.TestCase):
    def test_every_statement_of_the_backend_version_agrees(self):
        found = {
            path: re.search(pattern, (SANE_SOURCE / path).read_text())[1]
            for path, pattern in {
                "backend/fujitsu.c": r"#define BUILD (\d+)",
                "doc/descriptions/fujitsu.desc": r':version "(\d+)"',
                "doc/sane-fujitsu.man": r"describes backend version (\d+)",
            }.items()
        }
        self.assertEqual(len(set(found.values())), 1, found)


@unittest.skipUnless(
    bundle.wifi_capable() and sane.SCANIMAGE.exists(),
    "needs SANE built with Wi-Fi support into sane-prefix/",
)
class WifiTest(unittest.TestCase):
    def setUp(self):
        # no USB lines: the tests must not find a real scanner on USB
        usb = mock.patch.object(sane, "USB_LINES", ())
        usb.start()
        self.addCleanup(usb.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.config = Path(self.tmp.name) / "sane.d"
        self.configure(HOSTID)

    def tearDown(self):
        self.tmp.cleanup()

    def configure(self, hostid, password=None):
        with mock.patch.object(sane, "CONFIG_DIR", self.config):
            sane.write_config(sane.Scanner(fake_ix500.HOST, hostid, password))

    def write_lines(self, *lines: str) -> None:
        """A configuration as another program's user writes it."""
        (self.config / "fujitsu.conf").write_text("\n".join(lines) + "\n")

    def scanimage(self, *args: str, debug: int = 0) -> subprocess.CompletedProcess:
        return subprocess.run(
            [str(sane.SCANIMAGE), *args],
            check=False,
            capture_output=True,
            text=True,
            env={
                **os.environ,
                "SANE_CONFIG_DIR": str(self.config),
                "SANE_DEBUG_FUJITSU": str(debug),
            },
            timeout=120,
        )

    def scan_sides(
        self, scanner: Scanner, *options: str
    ) -> tuple[subprocess.CompletedProcess, list[Path]]:
        out = Path(self.tmp.name) / "out"
        out.mkdir(exist_ok=True)
        with FakeIX500(scanner):
            result = self.scanimage(
                "-d", DEVICE, *options, f"--batch={out / sane.PAGE_PATTERN}"
            )
        return result, sorted(out.glob("page*.tif"))

    def sane_scan(self, scanner: Scanner) -> list[Path]:
        with (
            FakeIX500(scanner),
            mock.patch.object(sane, "CONFIG_DIR", self.config),
            tempfile.TemporaryDirectory() as work,
        ):
            return sane.scan(Path(work), WIFI)

    def listed(self, scanner: Scanner) -> bool:
        with FakeIX500(scanner):
            return DEVICE in self.scanimage("-L").stdout

    def test_scanner_is_listed(self):
        self.assertTrue(self.listed(Scanner(HOSTID)))

    def test_wrong_hostid_is_reported(self):
        self.configure(HOSTID + 1)
        with self.assertRaisesRegex(
            sane.ScanError, "refused this Mac or the scanner password"
        ):
            self.sane_scan(Scanner(HOSTID, sheets=[(side(None), side(None))]))

    def test_wrong_password_is_reported(self):
        with self.assertRaisesRegex(
            sane.ScanError, "refused this Mac or the scanner password"
        ):
            self.sane_scan(
                Scanner(HOSTID, password="9999", sheets=[(side(None), side(None))])
            )

    def test_scanner_held_by_another_client_is_reported_busy(self):
        with self.assertRaisesRegex(sane.ScanError, "busy: quit ScanSnap Home"):
            self.sane_scan(
                Scanner(HOSTID, holder=b"\x01" * 6, sheets=[(side(None), side(None))])
            )

    def test_empty_feeder_is_reported(self):
        scanner = Scanner(HOSTID)
        with self.assertRaisesRegex(sane.ScanError, "No paper"):
            self.sane_scan(scanner)
        self.assertIsNone(scanner.holder)

    def test_unreachable_scanner_is_an_io_error(self):
        with (
            mock.patch.object(sane, "CONFIG_DIR", self.config),
            tempfile.TemporaryDirectory() as work,
            self.assertRaisesRegex(sane.ScanError, "connection to the scanner"),
        ):
            sane.scan(Path(work), WIFI)  # no scanner answers

    def test_reply_longer_than_asked_is_rejected(self):
        scanner = Scanner(HOSTID, oversize=10)
        with FakeIX500(scanner):
            result = self.scanimage("-L", debug=5)
        self.assertEqual(result.returncode, 0, result.stderr)  # rejected, not crashed
        self.assertNotIn(DEVICE, result.stdout)
        self.assertIn("bad reply (length", result.stderr)

    def own_mac(self) -> bytes:
        scanner = Scanner(HOSTID)
        self.listed(scanner)
        (mac,) = scanner.macs
        return mac

    def test_own_reservation_reported_busy_is_released(self):
        # whether the iX500 answers its own holder BUSY is not known; if it
        # does, a reservation left by a killed program must not lock us out
        scanner = Scanner(HOSTID, holder=self.own_mac(), busy_until_released=True)
        self.assertTrue(self.listed(scanner))
        self.assertEqual(scanner.reservations, 2)  # refused, then granted
        self.assertEqual(scanner.releases, 2)  # of the old one, and at the end

    def test_a_scanner_that_wakes_up_is_waited_for(self):
        scanner = Scanner(HOSTID, asleep=2 * fake_ix500.SEARCH_PACKETS)
        self.assertTrue(self.listed(scanner))

    def test_default_password_of_a_longer_name(self):
        # a model with "-", and more than the 16 characters of an iX500's
        name = b"ScanSnap-iX1600-TEST000001"
        self.assertTrue(self.listed(Scanner(HOSTID, name=name)))

    def test_only_the_scanner_with_the_configured_mac_is_used(self):
        mac = fake_ix500.MAC.hex(":")
        for option, used in (
            (mac, True),
            (mac.upper(), True),
            ("00:00:5e:00:53:01", False),
        ):
            with self.subTest(option=option):
                self.write_lines(
                    f"option wifi-hostid 0x{HOSTID:016x}",
                    f"option wifi-scanner-mac {option}",
                    f"wifi {fake_ix500.HOST}",
                )
                scanner = Scanner(HOSTID)
                with FakeIX500(scanner):
                    result = self.scanimage("-d", DEVICE, "-n", debug=15)
                self.assertGreater(scanner.searches, 0)
                self.assertEqual(scanner.reservations > 0, used)  # it was sent secrets
                self.assertEqual(result.returncode == 0, used, result.stderr)
                self.assertNotIn(option, result.stderr)
                if not used:
                    self.assertIn("Error during device I/O", result.stderr)

    def test_a_line_with_an_unusable_mac_is_not_used(self):
        for option in (
            "",
            " 00:80:92:00:be",
            " 0:80:92:00:be:ef",
            " 00-80-92-00-be-ef",
        ):
            with self.subTest(option=option):
                self.write_lines(
                    f"option wifi-hostid 0x{HOSTID:016x}",
                    f"option wifi-scanner-mac{option}",
                    f"wifi {fake_ix500.HOST}",
                )
                scanner = Scanner(HOSTID)
                with FakeIX500(scanner):
                    result = self.scanimage("-d", DEVICE, "-n")
                self.assertIn("Invalid argument", result.stderr)
                self.assertEqual(scanner.searches, 0)

    def test_the_mac_applies_to_the_lines_after_it(self):
        self.write_lines(
            f"option wifi-hostid 0x{HOSTID:016x}",
            f"wifi {fake_ix500.HOST}",
            "option wifi-scanner-mac none",
            "wifi 127.0.0.2",
        )
        self.assertTrue(self.listed(Scanner(HOSTID)))

    def test_hostids_in_every_format(self):
        small = 1234567890123456  # 16 digits: decimal only after a 0
        for text, hostid in (
            # as wifi-paired-hostids has them
            (f"{HOSTID:016x}", HOSTID),
            ("0123456789abcdef", 0x0123456789ABCDEF),
            (f"0x{HOSTID:X}", HOSTID),
            (f"{HOSTID}", HOSTID),
            (f"0{small}", small),
            ("0x1f", 0x1F),
        ):
            with self.subTest(text=text):
                self.write_lines(
                    f"option wifi-hostid {text}", f"wifi {fake_ix500.HOST}"
                )
                self.assertTrue(self.listed(Scanner(hostid)))

    def test_text_of_a_scanner_is_made_printable(self):
        inquiry = fake_ix500.INQUIRY.replace(b"iX500", b"i\n\x1b[0")
        with FakeIX500(Scanner(HOSTID, inquiry=inquiry)):
            result = self.scanimage("-L", debug=15)
        self.assertIn("ScanSnap i??[0", result.stdout)
        self.assertNotIn("\x1b", result.stdout + result.stderr)

    def test_impossible_sizes_and_resolutions_are_refused(self):
        # bytes 5-8: the basic resolutions; 20-27: the size of the scan area
        for start, value in ((5, bytes(2)), (7, bytes(2)), (20, b"\x7f\xff\xff\xff")):
            vpd = bytearray(fake_ix500.VPD_F0)
            vpd[start : start + len(value)] = value
            with self.subTest(start=start):
                self.assertFalse(self.listed(Scanner(HOSTID, vpd=bytes(vpd))))

    def test_client_without_hardware_address_has_a_stable_host_mac(self):
        # loopback has no MAC, as macOS hides the real one: the backend
        # derives one from the host, the same every time
        mac = self.own_mac()
        self.assertEqual(mac[0], LOCALLY_ADMINISTERED)
        self.assertNotEqual(mac[1:], bytes(5))
        self.assertEqual(self.own_mac(), mac)

    def test_duplex_scan_uses_only_wifi_commands(self):
        scanner = Scanner(
            HOSTID,
            sheets=[
                (side(None), side(text_page())),
                (side(text_page()), side(text_page())),
            ],
        )
        result, sides = self.scan_sides(scanner, *sane.SCAN_OPTIONS)
        self.assertEqual(
            result.returncode, 0, result.stderr
        )  # the batch ends when the feeder empties
        self.assertEqual(len(sides), 4)
        for path in sides:
            with Image.open(path) as image:  # whole: pages.prepare() crops
                self.assertEqual(image.size, SCAN_AREA)
        self.assertEqual(scanner.rejected, [])  # only commands the firmware takes
        self.assertEqual(scanner.unreserved, [])
        job = [op for op in scanner.opcodes if op in (0xD5, 0xD8, 0xE9, 0xD4, 0xE0)]
        self.assertEqual(job[:5], [0xD5, 0xD8, 0xE9, 0xD4, 0xE0])
        windows = [fake_ix500.FRONT_WINDOW, fake_ix500.BACK_WINDOW] * 2
        self.assertEqual(scanner.reads, list(enumerate(windows)))  # sequence 0, 1, 2, 3
        self.assertEqual(scanner.opcodes[-1], fake_ix500.END_JOB)
        self.assertIsNone(scanner.holder)  # released

    def scan_colors(self, source: str) -> list[str]:
        sheet = (
            side(Image.new("RGB", LETTER, RED)),
            side(Image.new("RGB", LETTER, BLUE)),
        )
        scanner = Scanner(HOSTID, sheets=[sheet, sheet])
        options = (
            "--source",
            source,
            "--mode",
            "Color",
            "--format=tiff",
        )
        result, sides = self.scan_sides(scanner, *options)
        self.assertEqual(result.returncode, 0, result.stderr)
        # every side is read, in order, whatever is kept
        windows = [fake_ix500.FRONT_WINDOW, fake_ix500.BACK_WINDOW] * 2
        self.assertEqual(scanner.reads, list(enumerate(windows)))
        self.assertEqual(scanner.opcodes[-1], fake_ix500.END_JOB)
        return [color_of(path) for path in sides]

    def test_duplex_sides_arrive_front_then_back(self):
        self.assertEqual(self.scan_colors("ADF Duplex"), ["red", "blue", "red", "blue"])

    def test_adf_front_keeps_only_fronts(self):
        self.assertEqual(self.scan_colors("ADF Front"), ["red", "red"])

    def test_adf_back_keeps_only_backs(self):
        self.assertEqual(self.scan_colors("ADF Back"), ["blue", "blue"])

    def test_gray_and_lineart_are_made_from_color(self):
        # whatever modes the scanner says it has: over Wi-Fi it sends color
        colorless = bytearray(fake_ix500.VPD_F0)
        colorless[0x1C] &= 0x7F
        for vpd in (fake_ix500.VPD_F0, bytes(colorless)):
            for mode, stored in (("Gray", "L"), ("Lineart", "1")):
                with self.subTest(mode=mode, color=vpd == fake_ix500.VPD_F0):
                    sheet = (side(text_page()), side(None))
                    result, sides = self.scan_sides(
                        Scanner(HOSTID, vpd=vpd, sheets=[sheet]),
                        *("--source", "ADF Duplex", "--mode", mode, "--format=tiff"),
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(len(sides), 2)
                    with Image.open(sides[0]) as image:
                        self.assertEqual(image.mode, stored)
                        self.assertEqual(image.size[1], SCAN_AREA[1])

    def test_a_side_of_more_than_three_mebibytes_arrives_whole(self):
        # ScanSnap Home's READ asks for 3 MiB; a dense side can be larger
        noise = np.random.default_rng(0).integers(
            0, 256, (*SCAN_AREA[::-1], 3), "uint8"
        )
        dense = jpeg(Image.fromarray(noise))
        self.assertGreater(len(dense), 3 * 2**20)
        result, sides = self.scan_sides(
            Scanner(HOSTID, sheets=[(dense, side(None))]), *sane.SCAN_OPTIONS
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(sides), 2)

    def test_only_options_with_an_effect_are_offered(self):
        with FakeIX500(Scanner(HOSTID)):
            listed = self.scanimage("-d", DEVICE, "-A").stdout
        for name in ("rif", "emphasis", "variance"):  # only in SET WINDOW
            self.assertNotIn(f"--{name}", listed)
        height = re.search(r"--page-height 0\.\.([\d.]+)mm", listed)
        self.assertAlmostEqual(float(height[1]), LONGEST_SHEET_MM, delta=0.1)
        self.assertNotIn("Wi-Fi setup", listed)
        self.assertRegex(listed, r"(?s)Scanner:\n.*--scanner-model.*ScanSnap iX500")

    def assert_side_fails_cleanly(self, scanner: Scanner):
        result, sides = self.scan_sides(scanner, *sane.SCAN_OPTIONS)
        self.assertGreater(result.returncode, 0, result.stderr)  # an error, not a crash
        self.assertNotEqual(result.returncode, sane.EXIT_NO_DOCS, result.stderr)
        self.assertEqual(sides, [])
        self.assertEqual(scanner.opcodes[-1], fake_ix500.END_JOB)
        self.assertIsNone(scanner.holder)

    def test_undecodable_side_fails_cleanly(self):
        garbage = b"\xff\xd8garbage\xff\xd9"
        self.assert_side_fails_cleanly(Scanner(HOSTID, sheets=[(garbage, garbage)]))

    def test_only_baseline_color_images_are_accepted(self):
        page = Image.new("RGB", SCAN_AREA, BACKING)
        progressive, gray = io.BytesIO(), io.BytesIO()
        page.save(progressive, "JPEG", progressive=True)
        page.convert("L").save(gray, "JPEG")
        for image in (progressive.getvalue(), gray.getvalue()):
            self.assert_side_fails_cleanly(Scanner(HOSTID, sheets=[(image, image)]))

    def test_a_side_without_its_end_is_told_as_incomplete(self):
        for image in (side(None)[:-2], b""):
            with self.subTest(length=len(image)):
                scanner = Scanner(HOSTID, sheets=[(image, image)])
                with FakeIX500(scanner):
                    result = self.scanimage(
                        *("-d", DEVICE, *sane.SCAN_OPTIONS),
                        f"--batch={Path(self.tmp.name) / sane.PAGE_PATTERN}",
                        debug=5,
                    )
                self.assertGreater(result.returncode, 0)
                self.assertIn("no complete image", result.stderr)

    def test_truncated_side_fails_cleanly(self):
        whole = side(text_page())
        cut = whole[: len(whole) // 2] + b"\xff\xd9"
        self.assert_side_fails_cleanly(Scanner(HOSTID, sheets=[(cut, cut)]))

    def test_side_larger_than_the_scan_area_fails_cleanly(self):
        longest = round(LONGEST_SHEET_MM / 25.4 * 300)
        for size in ((SCAN_AREA[0] + 200, SCAN_AREA[1]), (SCAN_AREA[0], longest + 100)):
            with self.subTest(size=size):
                huge = jpeg(Image.new("RGB", size, BACKING))
                self.assert_side_fails_cleanly(Scanner(HOSTID, sheets=[(huge, huge)]))

    def once(self, command: int, reply):
        """Scanner.respond that gives reply to the first such command."""
        replies = {command: reply}
        return lambda cdb: replies.pop(cdb[0], None)

    def test_busy_during_a_scan_is_told_as_busy(self):
        scanner = Scanner(HOSTID, sheets=[(side(None), side(None))])
        scanner.respond = self.once(fake_ix500.START_PAPER, (fake_ix500.SCSI_BUSY, b""))
        with self.assertRaisesRegex(sane.ScanError, "busy"):
            self.sane_scan(scanner)

    def test_a_scanner_lost_at_the_feeder_check_is_not_an_empty_feeder(self):
        scanner = Scanner(HOSTID, sheets=[(side(None), side(None))])
        scanner.respond = self.once(fake_ix500.HW_STATUS, fake_ix500.LOST)
        with self.assertRaises(sane.ScanError) as raised:
            self.sane_scan(scanner)
        self.assertNotIn("No paper", str(raised.exception))

    @contextlib.contextmanager
    def libsane(self, scanner: Scanner):
        """libsane in this process, with the fake scanner."""
        with (
            FakeIX500(scanner),
            mock.patch.object(sane, "CONFIG_DIR", self.config),
        ):
            library = saneapi.Library()
            lib = library._lib
            lib.sane_start.argtypes = lib.sane_cancel.argtypes = [ctypes.c_void_p]
            lib.sane_cancel.restype = None
            try:
                yield library
            finally:
                library.exit()

    def test_a_search_of_local_scanners_uses_no_network(self):
        scanner = Scanner(HOSTID)
        with self.libsane(scanner) as library:
            self.assertEqual(library.devices(), [])
            self.assertEqual(scanner.searches, 0)
            library.open(DEVICE).close()  # known, though it is not listed
            self.assertEqual(library.devices(), [])

    def test_a_corrected_password_is_used_at_the_next_listing(self):
        scanner = Scanner(HOSTID)
        with self.libsane(scanner) as library:
            library.open(DEVICE).close()
            scanner.password = "secret"
            self.configure(HOSTID, "secret")
            with self.assertRaises(saneapi.SaneError):
                library.open(DEVICE)
            everywhere = 0  # local_only
            devices = ctypes.POINTER(ctypes.POINTER(saneapi._DeviceDescriptor))()
            library._lib.sane_get_devices(ctypes.byref(devices), everywhere)
            library.open(DEVICE).close()

    def test_cancel_ends_the_job(self):
        scanner = Scanner(HOSTID, sheets=[(side(None), side(None))])
        with self.libsane(scanner) as library:
            device = library.open(DEVICE)
            opened = len(scanner.opcodes)
            self.assertEqual(library._lib.sane_start(device._handle), GOOD)
            self.assertNotIn(fake_ix500.END_JOB, scanner.opcodes[opened:])
            library._lib.sane_cancel(device._handle)
            self.assertEqual(scanner.opcodes[-1], fake_ix500.END_JOB)
            device.close()

    def test_the_connection_is_given_up_after_an_error_and_made_anew(self):
        # a bad reply with a good one behind it, which must not be taken for
        # the reply to the next command
        bad = fake_ix500.command_reply(fake_ix500.GOOD, b"")[:16]
        bad = bytes(4) + bad[4:]  # its length
        stale = fake_ix500.command_reply(fake_ix500.GOOD, bytes(12))
        scanner = Scanner(HOSTID, sheets=[(side(None), side(None))])
        with self.libsane(scanner) as library:
            device = library.open(DEVICE)
            scanner.respond = self.once(fake_ix500.HW_STATUS, bad + stale)
            for _ in range(2):
                with self.assertRaises(saneapi.SaneError) as raised:
                    device.read((monitor.PAPER,))
                self.assertEqual(raised.exception.status, IO_ERROR)
            # at once, not after VENS_IDLE_MAX
            self.assertEqual(library._lib.sane_start(device._handle), GOOD)
            device.close()

    def test_a_failed_reconnection_is_tried_again(self):
        scanner = Scanner(HOSTID, sheets=[(side(None), side(None))])
        with self.libsane(scanner) as library:
            device = library.open(DEVICE)
            scanner.respond = self.once(fake_ix500.HW_STATUS, fake_ix500.LOST)
            with self.assertRaises(saneapi.SaneError):
                device.read((monitor.PAPER,))
            scanner.holder = b"\x01" * 6
            start = library._lib.sane_start
            self.assertEqual(start(device._handle), DEVICE_BUSY)
            self.assertEqual(start(device._handle), DEVICE_BUSY)
            scanner.holder = None
            self.assertEqual(start(device._handle), GOOD)
            device.close()

    def test_an_idle_connection_is_made_anew(self):
        # without commands no keep-alives go out, and the reservation ends
        scanner = Scanner(
            HOSTID, sheets=[(side(None), side(None))], reservation_seconds=15
        )
        with self.libsane(scanner) as library:
            device = library.open(DEVICE)
            time.sleep(IDLE_SECONDS)
            self.assertEqual(library._lib.sane_start(device._handle), GOOD)
            device.close()
        self.assertEqual(scanner.unreserved, [])

    @unittest.skipUnless(fake_usb.shim(), "needs a C compiler and libusb's header")
    def test_wifi_scanner_opens_by_name_after_one_on_usb(self):
        usb = fake_usb.Scanner(fake_ix500.INQUIRY, fake_ix500.VPD_F0)
        scanner = Scanner(HOSTID)
        self.write_lines(
            f"usb 0x{fake_usb.VENDOR:04x} 0x{fake_usb.PRODUCT:04x}",
            f"option wifi-hostid 0x{HOSTID:016x}",
            f"wifi {fake_ix500.HOST}",
        )
        with FakeIX500(scanner):
            outcome = fake_usb.run(
                usb,
                self.config,
                [["open", sane.USB_DEVICE], ["close"], ["open", DEVICE], ["close"]],
            )
        self.assertEqual(outcome.values, [None] * 4)
        self.assertEqual(scanner.reservations, 2)  # to attach it, and to open it

    def test_bogus_residual_is_ignored(self):
        # a residual larger than the READ must not turn into a negative length
        scanner = Scanner(
            HOSTID, residual=2**31, sheets=[(side(text_page()), side(text_page()))]
        )
        result, sides = self.scan_sides(scanner, *sane.SCAN_OPTIONS)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(sides), 2)

    @unittest.skipUnless(
        shutil.which(pages.TESSERACT) and shutil.which("pdftotext"),
        "needs Tesseract and pdftotext",
    )
    def test_scan_command_writes_pdf_without_blank_sides(self):
        # the blank side is not first; each page is told apart by its word
        sheets = [
            (side(marked("ALPHA")), side(None)),
            (side(marked("BRAVO")), side(marked("CHARLIE"))),
        ]
        out_dir = Path(self.tmp.name) / "pdfs"
        output = io.StringIO()
        with (
            FakeIX500(Scanner(HOSTID, sheets=sheets)),
            mock.patch.object(sane, "CONFIG_DIR", self.config),
            mock.patch.object(config, "PATH", self.config.parent / "config.toml"),
            contextlib.redirect_stdout(output),
        ):
            cli.scan(
                argparse.Namespace(
                    out_dir=str(out_dir), mode=None, quality=None, language="eng"
                )
            )
        (out,) = out_dir.glob("scan_*.pdf")
        self.assertEqual(output.getvalue(), f"Saved {out}\n")
        with pikepdf.open(out) as doc:
            self.assertEqual(len(doc.pages), 3)
            for page in doc.pages:
                width = float(page.mediabox[2]) - float(page.mediabox[0])
                self.assertAlmostEqual(
                    width, LETTER[0] / 300 * POINTS_PER_INCH, delta=5
                )
                (image,) = page.get_images().values()
                self.assertEqual(int(image.BitsPerComponent), 1)  # black and white
        text = subprocess.run(
            ["pdftotext", str(out), "-"], capture_output=True, text=True, check=True
        ).stdout
        words = [
            next(w for w in ("ALPHA", "BRAVO", "CHARLIE") if w in page)
            for page in text.split("\f")[:3]
        ]
        self.assertEqual(words, ["ALPHA", "BRAVO", "CHARLIE"])

    def run_job(self, scanner: Scanner) -> Path:
        with (
            FakeIX500(scanner),
            mock.patch.object(sane, "CONFIG_DIR", self.config),
        ):
            return job.run(Path(self.tmp.name) / "pdfs", config.default_options(), WIFI)

    @unittest.skipUnless(
        shutil.which(pages.TESSERACT) and shutil.which("pdftotext"),
        "needs Tesseract and pdftotext",
    )
    def test_sides_scanned_before_a_failure_are_saved(self):
        garbage = b"\xff\xd8garbage\xff\xd9"
        scanner = Scanner(
            HOSTID, sheets=[(side(marked("ALPHA")), side(None)), (garbage, garbage)]
        )
        with self.assertRaisesRegex(
            sane.ScanError, "sides scanned before that are saved"
        ):
            self.run_job(scanner)
        (out,) = (Path(self.tmp.name) / "pdfs").glob("scan_*.pdf")
        text = subprocess.run(
            ["pdftotext", str(out), "-"], capture_output=True, text=True, check=True
        ).stdout
        self.assertIn("ALPHA", text)
        self.assertIsNone(scanner.holder)

    def one_page_made(self):
        """Patch job.assemble to return one page without processing the sides,
        for tests of the steps after it."""
        recipe = job.Recipe(None, None, None, config.default_options(), "eng")
        page = job.SideResult(
            1, pages.Mode.LINEART, "otsu", Path(self.tmp.name) / "0001.tif", recipe
        )
        return mock.patch.object(job, "assemble", return_value=job.Assembled([page]))

    @unittest.skipUnless(shutil.which(pages.TESSERACT), "needs Tesseract")
    def test_scanned_sides_are_kept_when_the_pdf_cannot_be_written(self):
        scanner = Scanner(HOSTID, sheets=[(side(marked("ALPHA")), side(None))])
        out_dir = Path(self.tmp.name) / "pdfs"
        with (
            self.one_page_made(),
            mock.patch.object(job.pdf, "write", side_effect=OSError("disk full")),
            self.assertRaisesRegex(sane.ScanError, "disk full") as raised,
        ):
            self.run_job(scanner)
        self.assertEqual(list(out_dir.glob("scan_*.pdf")), [])  # no empty PDF left
        (kept,) = out_dir.glob("scan_*_sides_*")
        self.assertIn(f"The scanned sides are in {kept}", str(raised.exception))
        self.assertEqual(len(list(kept.glob("page*.tif"))), 2)

    @unittest.skipUnless(shutil.which(pages.TESSERACT), "needs Tesseract")
    def test_scanned_sides_survive_an_unwritable_out_dir(self):
        scanner = Scanner(HOSTID, sheets=[(side(marked("ALPHA")), side(None))])
        out_dir = Path(self.tmp.name) / "pdfs"
        out_dir.mkdir()
        out_dir.chmod(0o500)
        try:
            with (
                self.one_page_made(),
                self.assertRaisesRegex(sane.ScanError, "Permission denied") as raised,
            ):
                self.run_job(scanner)
        finally:
            out_dir.chmod(0o700)
        found = re.search(r"The scanned sides are in (.+)", str(raised.exception))
        self.assertIsNotNone(found, str(raised.exception))
        kept = Path(found[1])
        self.addCleanup(shutil.rmtree, kept, True)
        self.assertEqual(len(list(kept.glob("page*.tif"))), 2)

    def wait_for(self, watcher: monitor.Monitor, done, seconds: float = 120):
        deadline = time.monotonic() + seconds
        while not done(watcher.snapshot):
            self.assertLess(time.monotonic(), deadline, watcher.snapshot)
            time.sleep(0.05)
        return watcher.snapshot

    def watch(self, scanner: Scanner, out_dir: Path) -> monitor.Monitor:
        """A monitor of the fake scanner, stopped at the end of the test."""
        patch = mock.patch.object(sane, "CONFIG_DIR", self.config)
        patch.start()
        fake = FakeIX500(scanner).__enter__()
        connect = monitor.Connector()

        def scan(target):
            batch = job.scan(config.default_options(), target)
            return monitor.Scanned(
                lambda progress: job.finish(
                    batch, out_dir, config.default_options(), progress
                ),
                feeder_empty=batch.stopped is None,
            )

        watcher = monitor.Monitor(
            connect,
            scan,
            poll=0.05,
            retry=0.2,
        )
        watcher.start()

        def stop():
            watcher.stop(30)
            connect.exit()
            fake.__exit__(None, None, None)
            patch.stop()

        self.addCleanup(stop)
        return watcher

    def test_restart_reads_the_new_configuration_directory(self):
        with (
            FakeIX500(Scanner(HOSTID)),
            mock.patch.object(sane, "CONFIG_DIR", self.config),
        ):
            with (
                tempfile.TemporaryDirectory() as tmp,
                mock.patch.object(sane, "CONFIG_DIR", Path(tmp) / "sane.d"),
            ):
                sane.write_config(None)
                library = saneapi.Library()
                try:
                    library.devices()
                finally:
                    library.exit()
            library = saneapi.Library()
            try:
                library.open(DEVICE).close()
            finally:
                library.exit()

    def test_sensors_are_read_through_libsane(self):
        scanner = Scanner(HOSTID, sheets=[(side(None), side(None))], presses=1)
        with FakeIX500(scanner), mock.patch.object(sane, "CONFIG_DIR", self.config):
            library = saneapi.Library()
            try:
                device = library.open(DEVICE)
                readings = [device.read(("scan", "page-loaded")) for _ in range(3)]
                device.close()
            finally:
                library.exit()
        self.assertEqual([r["page-loaded"] for r in readings], [1, 1, 1])
        self.assertEqual([r["scan"] for r in readings], [1, 0, 0])  # one press, once
        self.assertIsNone(scanner.holder)  # closing releases the scanner

    @unittest.skipUnless(
        shutil.which(pages.TESSERACT) and shutil.which("pdftotext"),
        "needs Tesseract and pdftotext",
    )
    def test_scan_button_makes_a_pdf(self):
        scanner = Scanner(HOSTID, sheets=[(side(marked("ALPHA")), side(None))])
        out_dir = Path(self.tmp.name) / "pdfs"
        watcher = self.watch(scanner, out_dir)
        self.wait_for(watcher, lambda s: s.state == monitor.State.PAPER)
        with scanner.lock:
            scanner.presses = 1
        done = self.wait_for(watcher, lambda s: s.message.startswith("Saved"))
        (out,) = out_dir.glob("scan_*.pdf")
        self.assertEqual(done.message, f"Saved {out.name}")
        text = subprocess.run(
            ["pdftotext", str(out), "-"], capture_output=True, text=True, check=True
        ).stdout
        self.assertIn("ALPHA", text)

    def test_paper_put_in_the_feeder_is_noticed(self):
        scanner = Scanner(HOSTID)
        watcher = self.watch(scanner, Path(self.tmp.name) / "pdfs")
        self.wait_for(watcher, lambda s: s.state == monitor.State.READY)
        with scanner.lock:
            scanner.sheets.append((side(None), side(None)))
        snapshot = self.wait_for(watcher, lambda s: s.state == monitor.State.PAPER)
        self.assertEqual(snapshot.paper_loads, 1)

    def test_open_scanner_is_kept_alive(self):
        scanner = Scanner(HOSTID, reservation_seconds=SHORT_RESERVATION)
        with (
            FakeIX500(scanner),
            mock.patch.object(sane, "CONFIG_DIR", self.config),
        ):
            library = saneapi.Library()
            try:
                device = library.open(DEVICE)
                deadline = time.monotonic() + KEEP_ALIVE_WITHIN
                deadline += KEEP_ALIVE_WITHIN  # time for a second one
                while len(scanner.keep_alives) < 2 and time.monotonic() < deadline:
                    device.read((monitor.SCAN_BUTTON, monitor.PAPER))
                    time.sleep(0.2)
                holder = scanner.holder
                device.close()
            finally:
                library.exit()
        # again and again, for the reservation held
        self.assertGreaterEqual(len(scanner.keep_alives), 2)
        self.assertEqual(set(scanner.keep_alives), {holder})

    def test_scanner_held_by_another_app_shows_as_busy(self):
        watcher = self.watch(Scanner(HOSTID, holder=b"\x01" * 6), Path(self.tmp.name))
        self.wait_for(watcher, lambda s: s.state == monitor.State.BUSY)

    def test_debug_mode_keeps_the_raw_sides(self):
        scanner = Scanner(HOSTID, sheets=[(side(marked("ALPHA")), side(None))])
        raw = Path(self.tmp.name) / "raw"
        with (
            FakeIX500(scanner),
            mock.patch.object(sane, "CONFIG_DIR", self.config),
            # every side blank: no OCR needed
            mock.patch.object(job, "assemble", return_value=job.Assembled([])),
            self.assertRaisesRegex(sane.ScanError, "blank"),
        ):
            job.run(
                Path(self.tmp.name) / "pdfs",
                config.default_options(),
                WIFI,
                keep_raw=raw,
            )
        (kept,) = raw.iterdir()
        sides = sorted(kept.glob("page*.tif"))
        self.assertEqual(len(sides), 2)
        with Image.open(sides[0]) as image:
            self.assertEqual(image.size, SCAN_AREA)  # as the scanner sent it
