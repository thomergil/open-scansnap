"""The iX500's Wi-Fi setup over USB, by SANE's fujitsu backend, against the
fake scanner of fake_usb.py. Needs the patched SANE built into sane-prefix/
(see docs/DEVELOPMENT.md), a C compiler and libusb's header."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import fake_usb
from fake_ix500 import INQUIRY, VPD_F0
from fake_usb import Network

from openscansnap import bundle, monitor, sane

HOSTID, OTHER = 0x1122334455667788, 0x0123456789ABCDEF
GOOD, DEVICE_BUSY, INVAL, IO_ERROR = 0, 3, 4, 9  # SANE_Status
OPEN = ["open", sane.USB_DEVICE]
START, COMMAND, END = b"SETUP NET START ", b"SETUP NET CMD   ", b"SETUP NET END   "
CLEAR, REGISTER = b"CLR HOSTID ADATA", b"REG HOSTID DATA "
WIFI_OPTIONS = (
    monitor.WIFI_NETWORKS,
    monitor.WIFI_CURRENT,
    monitor.WIFI_JOIN,
    monitor.PAIRED_HOSTIDS,
    monitor.PAIR_HOSTID,
)


def error(status: int) -> dict[str, int]:
    return {"error": status}


@unittest.skipUnless(
    bundle.wifi_capable() and fake_usb.shim(),
    "needs SANE built with Wi-Fi support into sane-prefix/, and a C compiler",
)
class UsbTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.config = Path(folder.name) / "sane.d"
        with mock.patch.object(sane, "CONFIG_DIR", self.config):
            sane.write_config(None)

    def run_steps(self, scanner: fake_usb.Scanner, *steps, debug: int = 0):
        return fake_usb.run(scanner, self.config, [OPEN, *steps], debug)

    def scanner(self, **state) -> fake_usb.Scanner:
        scanner = fake_usb.Scanner(INQUIRY, VPD_F0, **state)
        self.addCleanup(lambda: self.assertEqual(scanner.malformed, []))
        return scanner

    def take(self, scanner: fake_usb.Scanner, *steps) -> list:
        """What steps gave on the open scanner."""
        opened, *values = self.run_steps(scanner, *steps).values
        self.assertIsNone(opened)
        return values

    def test_no_scanner_on_usb_is_invalid(self):
        self.assertEqual(
            self.run_steps(self.scanner(plugged_in=False)).values, [error(INVAL)]
        )

    def test_scanner_held_by_another_program_is_busy(self):
        # macOS reports that as a refused access, Linux as busy
        for claim_error in (fake_usb.ERROR_ACCESS, fake_usb.ERROR_BUSY):
            with self.subTest(claim_error=claim_error):
                scanner = self.scanner(claim_error=claim_error)
                self.assertEqual(self.run_steps(scanner).values, [error(DEVICE_BUSY)])

    def test_a_busy_scanner_that_is_unplugged_is_gone(self):
        # INVAL is what sends the app on to the scanner on Wi-Fi
        scanner = self.scanner(
            claim_error=fake_usb.ERROR_ACCESS, unplugged_once_claimed=True
        )
        self.assertEqual(
            self.run_steps(scanner, OPEN).values, [error(DEVICE_BUSY), error(INVAL)]
        )

    def test_wifi_setup_is_not_offered_for_a_model_without_it(self):
        scanner = fake_usb.Scanner(INQUIRY.replace(b"iX500", b"S1500"), VPD_F0)
        steps = [["has", name] for name in WIFI_OPTIONS]
        self.assertEqual(self.take(scanner, *steps), [False] * len(steps))

    def test_wifi_setup_is_offered(self):
        steps = [["has", name] for name in WIFI_OPTIONS]
        self.assertEqual(self.take(self.scanner(), *steps), [True] * len(steps))

    def test_paired_hostids_are_read(self):
        for hostids in ([], [OTHER], [OTHER + n for n in range(31)]):  # 31 fill it
            with self.subTest(count=len(hostids)):
                (read,) = self.take(
                    self.scanner(hostids=hostids), ["read", monitor.PAIRED_HOSTIDS]
                )
                self.assertEqual(read, ",".join(f"{h:016x}" for h in hostids))

    def test_an_incomplete_list_of_hostids_is_an_error(self):
        whole = bytes([2]) + bytes(7) + bytes.fromhex("11" * 32)
        for table in (b"", whole[:-10], bytes([32]) + whole[1:]):
            with self.subTest(length=len(table)):
                scanner = self.scanner(hostids=[1, 2], hostid_table=table)
                self.assertEqual(
                    self.take(scanner, ["read", monitor.PAIRED_HOSTIDS]),
                    [error(IO_ERROR)],
                )

    def test_pairing_replaces_every_hostid(self):
        for text in (f"{HOSTID:016x}", f"0x{HOSTID:016X}"):
            with self.subTest(text=text):
                scanner = self.scanner(hostids=[OTHER])
                self.assertEqual(
                    self.take(scanner, ["write", monitor.PAIR_HOSTID, text]), [None]
                )
                self.assertEqual(scanner.hostids, [HOSTID])
                self.assertEqual(scanner.setup, [CLEAR, REGISTER])

    def test_only_a_hostid_is_paired(self):
        scanner = self.scanner(hostids=[OTHER])
        for text in ("", f"{HOSTID:015x}"[:15], f"{HOSTID}"[:17], "g" * 16):
            with self.subTest(text=text):
                self.assertEqual(
                    self.take(scanner, ["write", monitor.PAIR_HOSTID, text]),
                    [error(INVAL)],
                )
        self.assertEqual(scanner.hostids, [OTHER])  # nothing was forgotten

    def test_refused_pairing_is_an_error(self):
        scanner = self.scanner(refuses_hostid=True)
        self.assertEqual(
            self.take(scanner, ["write", monitor.PAIR_HOSTID, f"{HOSTID:016x}"]),
            [error(IO_ERROR)],
        )

    def test_networks_are_read(self):
        networks = [
            Network("home", "WPA2", "AES", -40),
            Network("caf\u00e9", "OPEN", "NONE", -71),
            Network("", "WPA2", "AES", -50),  # hidden
            Network("n" * 32, "WPA", "TKIP", -80),
        ]
        for version in (b"01.02", b"01.03", b"02.02"):  # two layouts of commands
            with self.subTest(version=version):
                scanner = self.scanner(networks=networks, version=version)
                (read,) = self.take(scanner, ["read", monitor.WIFI_NETWORKS])
                self.assertEqual(
                    read,
                    "WPA2\tAES\t-40\thome\nOPEN\tNONE\t-71\tcaf\u00e9\n"
                    f"WPA\tTKIP\t-80\t{'n' * 32}\n",
                )
                self.assertEqual(scanner.setup, [START, COMMAND, COMMAND, END])

    def test_current_network_is_read(self):
        for version in (b"01.02", b"02.02"):
            for current, text in (
                ((True, "192.0.2.7", "home"), "1\t192.0.2.7\thome"),
                ((False, "", ""), "0\t\t"),
            ):
                with self.subTest(version=version, current=current):
                    scanner = self.scanner(current=current, version=version)
                    self.assertEqual(
                        self.take(scanner, ["read", monitor.WIFI_CURRENT]), [text]
                    )

    def join(self, scanner: fake_usb.Scanner, *fields: str) -> list:
        return self.take(scanner, ["write", monitor.WIFI_JOIN, "\t".join(fields)])

    def test_joining_sends_the_network_and_its_passphrase(self):
        key = fake_usb.key_of("pass phrase")
        self.assertEqual(key[:12], "220189245227")  # computed by hand
        for version, security, encryption, sent in (
            (b"02.02", "WPA2", "AES", ("WPA2", "AES", key)),
            (b"02.02", "WPA", "AES", ("MIX", "AES", key)),
            (b"02.02", "WPA", "TKIP", ("MIX", "AUTO", key)),
            (b"02.00", "WPA", "TKIP", ("WPA", "TKIP", key)),
            (b"02.02", "OPEN", "NONE", ("OPEN", "NONE", "")),
            (b"02.02", "OPEN", "WEP", ("SHARED", "WEP", key)),
        ):
            with self.subTest(
                version=version, security=security, encryption=encryption
            ):
                scanner = self.scanner(version=version)
                passphrase = "" if encryption == "NONE" else "pass phrase"
                self.assertEqual(
                    self.join(scanner, security, encryption, "home", passphrase), [None]
                )
                self.assertEqual(scanner.joined, [("home", *sent)])
                self.assertEqual(scanner.setup, [START, COMMAND, COMMAND, END])

    def test_the_longest_name_and_passphrase_are_sent_whole(self):
        scanner = self.scanner()
        passphrase = "~" * 64
        self.assertEqual(
            self.join(scanner, "WPA2", "AES", "n" * 32, passphrase), [None]
        )
        self.assertEqual(
            scanner.joined, [("n" * 32, "WPA2", "AES", fake_usb.key_of(passphrase))]
        )

    def test_wep_refused_as_shared_is_joined_as_open(self):
        scanner = self.scanner(refuses_shared=True)
        self.assertEqual(self.join(scanner, "OPEN", "WEP", "home", "abcde"), [None])
        self.assertEqual([sent[1] for sent in scanner.joined], ["SHARED", "OPEN"])

    def test_unknown_version_changes_nothing(self):
        for version in (b"", b"none"):
            with self.subTest(version=version):
                scanner = self.scanner(version=version)
                values = self.take(
                    scanner,
                    ["write", monitor.WIFI_JOIN, "WPA\tTKIP\thome\tpass phrase"],
                    ["read", monitor.WIFI_NETWORKS],
                    ["read", monitor.WIFI_CURRENT],
                )
                self.assertEqual(values, [error(IO_ERROR)] * 3)
                self.assertEqual(scanner.joined, [])
                # nothing after the version, and every session is ended
                self.assertEqual(scanner.setup, [START, COMMAND, END] * 3)

    def test_setup_in_use_is_busy(self):
        scanner = self.scanner(session_busy=True)
        self.assertEqual(
            self.join(scanner, "WPA2", "AES", "home", "pass phrase"),
            [error(DEVICE_BUSY)],
        )
        self.assertEqual(scanner.joined, [])

    def test_a_reply_that_is_not_ready_is_asked_for_again(self):
        scanner = self.scanner(pending=2, current=(True, "192.0.2.7", "home"))
        self.assertEqual(
            self.take(scanner, ["read", monitor.WIFI_CURRENT]), ["1\t192.0.2.7\thome"]
        )
        self.assertEqual(scanner.setup, [START, COMMAND, COMMAND, END])

    def test_a_lost_session_is_started_again(self):
        scanner = self.scanner(lose_session=True, current=(True, "192.0.2.7", "home"))
        self.assertEqual(
            self.take(scanner, ["read", monitor.WIFI_CURRENT]), ["1\t192.0.2.7\thome"]
        )
        self.assertEqual(scanner.setup, [START, COMMAND, START, COMMAND, COMMAND, END])

    def test_the_log_shows_no_passphrase(self):
        scanner = self.scanner()
        step = ["write", monitor.WIFI_JOIN, "WPA2\tAES\thome\tpass phrase"]
        log = self.run_steps(scanner, step, debug=35).log
        (sent,) = scanner.joined
        self.assertIn("not shown", log)
        self.assertNotIn("pass phrase", log)
        # the start of the key, as the log would dump it
        self.assertNotIn(sent[3][:6].encode().hex(" "), log)
