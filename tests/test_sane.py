"""SANE configuration written for the Wi-Fi scanner, and the scan command's
checks before it scans."""

import errno
import os
import plistlib
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from unittest import mock

from openscansnap import config, files, job, sane

HOST, HOSTID = "192.168.1.20", 0x1122334455667788

# scanimage as far as a cancel goes: one side complete, the next one
# scanning until SIGINT; then cancelling it a while, when a second SIGINT
# would arrive. Each SIGINT is a line in $SIGNALS.
FAKE_SCANIMAGE = """
import os, signal, sys, time
from pathlib import Path

def told(_signum, _frame):
    with open(os.environ["SIGNALS"], "a") as signals:
        print("SIGINT", file=signals)

signal.signal(signal.SIGINT, told)
pattern = sys.argv[-1].removeprefix("--batch=")
Path(pattern % 1).touch()
Path(os.environ["READY"]).touch()
while not Path(os.environ["SIGNALS"]).read_text():
    time.sleep(0.05)
time.sleep(0.5)
sys.exit(1)
"""
# The command line's scan, as far as sane.scan goes: what it keeps
SCANNING = """
import signal, sys
from pathlib import Path
from unittest import mock
from openscansnap import sane
signal.signal(signal.SIGINT, signal.default_int_handler)
sane.CONFIG_DIR=Path(sys.argv[2]) / "sane.d"
with mock.patch.object(sane, "SCANIMAGE", Path(sys.argv[1])):
    try:
        sane.scan(Path(sys.argv[2]), sane.Target("fake",sane.Model(None)))
    except sane.ScanStopped as e:
        print(e, *[page.name for page in e.pages])
"""
START_WAIT = 10  # seconds


class ScannerTest(unittest.TestCase):
    def test_rejects_what_the_backend_cannot_use(self):
        for host, hostid, password in [
            (
                "scanner.local\nwifi 10.0.0.1",
                HOSTID,
                None,
            ),  # not an address; would add a line
            ("::1", HOSTID, None),  # the backend speaks IPv4 only
            ("fe80::1%x\noption wifi-password 1", HOSTID, None),
            (HOST, 0, None),
            (HOST, 2**64, None),
            (HOST, HOSTID, "has space"),
            (HOST, HOSTID, "x" * (sane.PASSWORD_MAX + 1)),
        ]:
            with (
                self.subTest(host=host, hostid=hostid, password=password),
                self.assertRaises(sane.ScanError),
            ):
                sane.Scanner(host, hostid, password)

    def test_usb_backend_cannot_read_saved_credentials(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(sane, "CONFIG_DIR", Path(tmp) / "sane.d"),
            mock.patch.object(sane, "WIFI_CAPABLE", False),
        ):
            scanner = sane.Scanner(HOST, HOSTID, "1234")
            sane.write_config(scanner)
            directory = Path(sane.environment()["SANE_CONFIG_DIR"])
            self.assertEqual(
                (directory / "fujitsu.conf").read_text().splitlines(),
                list(sane.USB_LINES),
            )
            self.assertEqual(sane.configured(), scanner)

    def test_config_names_the_scanner(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(sane, "CONFIG_DIR", Path(tmp) / "sane.d"),
        ):
            scanner = sane.Scanner(HOST, HOSTID, "1234", "00:80:92:00:be:ef")
            conf = sane.write_config(scanner)
            self.assertEqual(
                conf.read_text().splitlines(),
                [
                    *sane.USB_LINES,
                    "option wifi-hostid 0x1122334455667788",
                    "option wifi-password 1234",
                    "option wifi-scanner-mac 00:80:92:00:be:ef",
                    f"wifi {HOST}",
                ],
            )
            self.assertEqual(sane.configured(), scanner)
            self.assertEqual(sane.device(scanner), sane.DEVICE_PREFIX + HOST)

    def test_config_of_0_1_10_is_written_anew(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(sane, "CONFIG_DIR", Path(tmp) / "sane.d"),
        ):
            sane.CONFIG_DIR.mkdir()
            conf = sane.CONFIG_DIR / "fujitsu.conf"
            conf.write_text(
                "\n".join(
                    [
                        *sane.USB_LINES,
                        "option wifi-hostid 0x1122334455667788",
                        "option wifi-password 1234",
                        "# scanner 00:80:92:00:be:ef",
                        f"wifi {HOST}\n",
                    ]
                )
            )
            sane.ensure_config()
            self.assertIn("option wifi-scanner-mac 00:80:92:00:be:ef", conf.read_text())
            self.assertNotIn("# scanner", conf.read_text())
            self.assertEqual(
                sane.configured(),
                sane.Scanner(HOST, 0x1122334455667788, "1234", "00:80:92:00:be:ef"),
            )

    def test_usb_ids_are_those_of_sane(self):
        """Every ScanSnap SANE lists, but for the two without a duplex feeder."""
        listed = sane.bundle.ROOT / "sane-backends/backend/fujitsu.conf.in"
        if not listed.exists():
            self.skipTest("needs sane-backends")
        found = dict(
            re.findall(r"^#ScanSnap (\S+)\nusb (.+)$", listed.read_text(), re.MULTILINE)
        )
        for name in ("iX100", "SV600"):
            del found[name]
        self.assertIn(f"usb {sane.USB_IDS['S1500']}\n", listed.read_text())
        # listed by another name
        self.assertEqual(sane.USB_IDS, found | {"S1500": sane.USB_IDS["S1500"]})

    def test_config_without_password_or_address_reads_back(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(sane, "CONFIG_DIR", Path(tmp) / "sane.d"),
        ):
            scanner = sane.Scanner(HOST, HOSTID)
            sane.write_config(scanner)
            self.assertEqual(sane.configured(), scanner)

    def test_a_backend_that_does_not_load_says_why(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(sane.bundle, "SANE_BACKENDS", Path(tmp)),
        ):
            self.assertFalse(sane.bundle.wifi_capable())
            self.assertIn(tmp, sane.bundle.wifi_problem())

    def test_missing_config_is_none(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(sane, "CONFIG_DIR", Path(tmp)),
        ):
            self.assertIsNone(sane.configured())

    def test_damaged_config_is_reported_not_ignored(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(sane, "CONFIG_DIR", Path(tmp)),
        ):
            conf = Path(tmp) / f"{sane.BACKEND}.conf"
            for text in (
                f"wifi {HOST}\n",
                "option wifi-hostid zz\nwifi 10.0.0.1\n",
                "option wifi-hostid 0x1\nwifi scanner.local\n",
                "option wifi-hostid 0x1\noption wifi-password "
                + "x" * 17
                + "\nwifi 10.0.0.1\n",
            ):
                with (
                    self.subTest(text=text),
                    self.assertRaisesRegex(sane.ScanError, str(conf)),
                ):
                    conf.write_text(text)
                    sane.configured()

    def test_scansnap_home_settings_of_any_shape(self):
        info = {"AutoConnectInfo_ScannerInfo": {"HostID": HOSTID}}
        bad = {"AutoConnectInfo_ScannerInfo": {"HostID": "x"}}
        with tempfile.TemporaryDirectory() as tmp:
            plist = Path(tmp) / "settings.plist"
            for settings, hostid in (
                ({"Common": {"Wifi Connected Scanner": [{}, info]}}, HOSTID),
                ({"Common": {"Wifi Connected Scanner": []}}, None),
                ({"Common": "not a dictionary"}, None),
                ({"Common": {"Wifi Connected Scanner": [bad]}}, None),
            ):
                with (
                    self.subTest(settings=settings),
                    mock.patch.object(sane, "SCANSNAP_HOME_SETTINGS", plist),
                ):
                    plist.write_bytes(plistlib.dumps(settings))
                    self.assertEqual(sane.scansnap_home_hostid(), hostid)
            for settings in (
                {"Common": {"Wifi Connected Scanner": [bad, info]}},  # a bad one first
                {
                    "Common": {
                        "Wifi Connected Scanner": [
                            [1],
                            {"AutoConnectInfo_ScannerInfo": []},
                            info,
                        ]
                    }
                },
            ):
                with (
                    self.subTest(settings=settings),
                    mock.patch.object(sane, "SCANSNAP_HOME_SETTINGS", plist),
                ):
                    plist.write_bytes(plistlib.dumps(settings))
                    self.assertEqual(sane.scansnap_home_hostid(), HOSTID)
            for content in (
                b"<?xml version='1.0'?><plist><dict><key>",
                b"\x00\x01junk",
            ):
                with (
                    self.subTest(content=content),
                    mock.patch.object(sane, "SCANSNAP_HOME_SETTINGS", plist),
                ):
                    plist.write_bytes(content)
                    self.assertIsNone(sane.scansnap_home_hostid())
            plist.write_bytes(b"no plist")
            with (
                mock.patch.object(sane, "SCANSNAP_HOME_SETTINGS", plist),
                self.assertLogs("openscansnap.sane", "WARNING"),
            ):
                self.assertIsNone(sane.scansnap_home_hostid())
            with mock.patch.object(sane, "SCANSNAP_HOME_SETTINGS", Path(tmp) / "none"):
                self.assertIsNone(sane.scansnap_home_hostid())

    def test_unreadable_config_is_reported_not_taken_as_missing(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(sane, "CONFIG_DIR", Path(tmp)),
        ):
            conf = Path(tmp) / f"{sane.BACKEND}.conf"
            for name, make in (
                ("not UTF-8", lambda: conf.write_bytes(b"wifi \xff\xfe\n")),
                ("a folder", conf.mkdir),
            ):
                with self.subTest(name):
                    conf.unlink(missing_ok=True)
                    make()
                    with self.assertRaisesRegex(sane.BadConfiguration, str(conf)):
                        sane.configured()

    def test_config_for_usb_only_is_no_wi_fi_scanner(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(sane, "CONFIG_DIR", Path(tmp) / "sane.d"),
        ):
            sane.ensure_config()
            conf = sane.CONFIG_DIR / f"{sane.BACKEND}.conf"
            self.assertEqual(conf.read_text().splitlines(), list(sane.USB_LINES))
            self.assertIsNone(sane.configured())

    def test_usb_lines_are_added_to_a_config_without_them(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(sane, "CONFIG_DIR", Path(tmp) / "sane.d"),
        ):
            scanner = sane.Scanner(HOST, HOSTID, "1234", "00:80:92:00:be:ef")
            with mock.patch.object(sane, "USB_LINES", ()):
                conf = sane.write_config(scanner)  # as written before USB
            sane.ensure_config()
            self.assertTrue(set(sane.USB_LINES) <= set(conf.read_text().splitlines()))
            self.assertEqual(sane.configured(), scanner)  # the rest kept

    def test_a_config_that_cannot_be_written_anew_is_used_as_it_is(self):
        """Its folder is a link, as a dotfile manager makes: 0.1.10 used it."""
        with tempfile.TemporaryDirectory() as tmp:
            scanner = sane.Scanner(HOST, HOSTID, "1234", "00:80:92:00:be:ef")
            with (
                mock.patch.object(sane, "CONFIG_DIR", Path(tmp) / "real" / "sane.d"),
                mock.patch.object(sane, "USB_LINES", ()),
            ):
                conf = sane.write_config(scanner)
            before = conf.read_text()
            (Path(tmp) / "link").symlink_to(Path(tmp) / "real")
            with (
                mock.patch.object(sane, "CONFIG_DIR", Path(tmp) / "link" / "sane.d"),
                self.assertLogs("openscansnap.sane", "WARNING") as logged,
            ):
                for _ in range(3):  # at each attempt to connect
                    sane.ensure_config()
                self.assertEqual(sane.configured(), scanner)
            self.assertEqual(conf.read_text(), before)
            self.assertEqual(len(logged.output), 1)

    def test_a_hardware_address_the_backend_does_not_take_is_none(self):
        """In a file that cannot be written anew: the backend skips comments,
        and options after the wifi line."""
        mac = "00:80:92:00:be:ef"
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(sane, "CONFIG_DIR", Path(tmp) / "sane.d"),
        ):
            conf = sane.write_config(sane.Scanner(HOST, HOSTID))
            text = conf.read_text()
            for line in (f"# scanner {mac}", f"option wifi-scanner-mac {mac}"):
                conf.write_text(f"{text}{line}\n")
                full = OSError(errno.ENOSPC, "No space left on device", tmp)
                sane._warn_not_updated.cache_clear()
                with (
                    self.subTest(line),
                    mock.patch.object(sane, "write_config", side_effect=full),
                    self.assertLogs("openscansnap.sane", "WARNING") as logged,
                ):
                    for n in range(3):
                        full.filename = f"{tmp}/.random{n}"
                        sane.ensure_config()
                    self.assertIsNone(sane.configured().mac)
                self.assertEqual(len(logged.output), 1)
                sane.ensure_config()  # there is room again
                self.assertEqual(sane.configured().mac, mac)

    def test_a_hardware_address_after_its_wifi_line_is_put_before_it(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(sane, "CONFIG_DIR", Path(tmp) / "sane.d"),
        ):
            scanner = sane.Scanner(HOST, HOSTID, None, "00:80:92:00:BE:EF")
            conf = sane.write_config(scanner)
            right = conf.read_text()
            *others, mac, wifi = right.splitlines()
            conf.write_text("\n".join([*others, wifi, mac]) + "\n")
            sane.ensure_config()
            self.assertEqual(conf.read_text(), right)
            self.assertEqual(scanner.mac, "00:80:92:00:be:ef")

    def test_config_is_private_even_if_it_was_not(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(sane, "CONFIG_DIR", Path(tmp) / "sane.d"),
        ):
            sane.CONFIG_DIR.mkdir()
            sane.CONFIG_DIR.chmod(0o755)  # explicitly, whatever the umask
            old = sane.CONFIG_DIR / f"{sane.BACKEND}.conf"
            old.write_text("wifi 10.0.0.1\n")
            old.chmod(0o644)
            conf = sane.write_config(sane.Scanner(HOST, HOSTID))
            self.assertEqual(stat.S_IMODE(conf.stat().st_mode), files.PRIVATE_FILE)
            self.assertEqual(
                stat.S_IMODE(sane.CONFIG_DIR.stat().st_mode), files.PRIVATE_DIR
            )
            self.assertEqual(conf.read_text().splitlines()[-1], f"wifi {HOST}")


class ModelTest(unittest.TestCase):
    def test_a_model_not_known_uses_auto_length_detection_where_it_has_it(self):
        for name in ("ScanSnap iX1600", None):
            with self.subTest(name=name):
                offered = sane.model_named(name, has_auto_length=True)
                not_offered = sane.model_named(name, has_auto_length=False)

                self.assertEqual(offered.name, name)
                self.assertIn("--ald=yes", offered.options)
                self.assertNotIn("--ald=yes", not_offered.options)

    def test_what_each_model_needs(self):
        # as seen on these models (AGENTS.md); a model not known: as the S1500
        for name, has_auto_length, options, backing_beside in (
            ("ScanSnap S1500", True, ("--ald=yes",), True),
            ("ScanSnap S1500", False, (), True),
            ("ScanSnap iX500", True, (), False),
            ("ScanSnap iX500", False, (), False),
            ("ScanSnap iX1600", True, ("--ald=yes",), True),
            ("ScanSnap iX1600", False, (), True),
        ):
            with self.subTest(name=name, has_auto_length=has_auto_length):
                model = sane.model_named(name, has_auto_length)
                self.assertEqual(
                    (model.name, model.options, model.backing_beside),
                    (name, options, backing_beside),
                )


class ScanCommandTest(unittest.TestCase):
    def scanimage(self, script):
        """sane.scan with script as scanimage, and the model's own option."""
        with tempfile.TemporaryDirectory() as tmp:
            program = Path(tmp) / "scanimage"
            program.write_text(f"#!/bin/sh\n{script}\n")
            program.chmod(0o755)
            out = Path(tmp) / "out"
            out.mkdir()
            with (
                mock.patch.object(sane, "CONFIG_DIR", Path(tmp) / "sane.d"),
                mock.patch.object(sane, "SCANIMAGE", program),
            ):
                sane.scan(out, sane.Target("dev", sane.Model("M", ("--own=yes",))))

    def test_scanimage_is_given_the_models_options(self):
        with self.assertRaisesRegex(sane.ScanError, "dev.*--resolution 300.*--own=yes"):
            self.scanimage('echo "$*" >&2; exit 1')

    def test_what_stopped_a_scan_is_told(self):
        for said, told in (
            ("sane_start: Document feeder jammed", "Paper jam"),
            ("sane_read: Scanner cover is open", "cover is open"),
            ("sane_read: Error during device I/O", "Lost the connection"),
            ("sane_start: Out of memory", "Out of memory"),
        ):
            script = (
                f"echo 'scanimage: {said}' >&2;"
                "echo 'Batch terminated, 0 pages scanned' >&2; exit 9"
            )
            with (
                self.subTest(said),
                self.assertRaisesRegex(sane.ScanError, told),
                self.assertLogs("openscansnap.sane", "WARNING"),
            ):
                self.scanimage(script)

    def test_an_empty_feeder_is_told_apart(self):
        with self.assertRaises(sane.NoPaper):
            self.scanimage("exit 7")

    def test_interrupt_during_launch_cancels_the_new_child(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            side = folder / "page0001.tif"
            process = mock.Mock()
            # a shell starts background jobs with SIGINT ignored, and scan
            # leaves it so
            self.addCleanup(
                signal.signal, signal.SIGINT, signal.getsignal(signal.SIGINT)
            )
            signal.signal(signal.SIGINT, signal.default_int_handler)

            def start(*args, **kwargs):
                side.touch()
                signal.raise_signal(signal.SIGINT)
                return process

            with (
                mock.patch.object(sane, "CONFIG_DIR", folder / "sane.d"),
                mock.patch.object(sane, "SCANIMAGE", Path(sys.executable)),
                mock.patch.object(subprocess, "Popen", side_effect=start),
                self.assertRaises(sane.ScanStopped) as stopped,
            ):
                try:
                    sane.scan(folder, sane.Target("fake", sane.Model(None)))
                except KeyboardInterrupt:
                    self.fail("lost the child during launch")
            process.send_signal.assert_called_once_with(signal.SIGINT)
            process.communicate.assert_called_once_with(timeout=sane.CANCEL_WAIT)
            self.assertEqual(stopped.exception.pages, [side])

    def test_a_second_interrupt_during_cancellation_reaps_the_child(self):
        child = mock.Mock()
        child.send_signal.side_effect = KeyboardInterrupt
        try:
            sane.cancel(child)
        except KeyboardInterrupt:
            self.fail("the scanner process escaped cancellation")
        child.kill.assert_called_once()
        child.wait.assert_called_once()

    def cancel(self, send: Callable[[int, int], None]) -> tuple[list[str], list[str]]:
        """Scan with FAKE_SCANIMAGE, send the scan Ctrl-C once its first side
        is complete: the SIGINTs scanimage got, and what the scan said."""
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        scanimage, signals, ready = tmp / "scanimage", tmp / "signals", tmp / "ready"
        scanimage.write_text(f"#!{sys.executable}\n{FAKE_SCANIMAGE}")
        scanimage.chmod(0o755)
        signals.touch()
        scanning = subprocess.Popen(
            [sys.executable, "-c", SCANNING, str(scanimage), str(tmp)],
            env={**os.environ, "SIGNALS": str(signals), "READY": str(ready)},
            stdout=subprocess.PIPE,
            text=True,
            process_group=0,  # its own, as a terminal gives it
        )
        started = time.monotonic()
        while not ready.exists():
            self.assertLess(time.monotonic() - started, START_WAIT)
            time.sleep(0.05)
        send(scanning.pid, signal.SIGINT)
        said, _ = scanning.communicate(timeout=sane.CANCEL_WAIT + START_WAIT)
        return signals.read_text().split(), said.split()

    def test_ctrl_c_cancels_scanimage_once_and_keeps_the_complete_sides(self):
        for sent, send in (
            ("to the command line alone", os.kill),
            ("to its terminal's process group", os.killpg),
        ):
            with self.subTest(sent):
                told, said = self.cancel(send)
                self.assertEqual(told, ["SIGINT"])
                self.assertEqual(said, [sane.CANCELLED, "page0001.tif"])

    def test_missing_language_is_reported_before_any_paper_moves(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(
                sane, "scan", side_effect=AssertionError("scanned")
            ) as scan,
            self.assertRaisesRegex(sane.ScanError, "zzz"),
        ):
            job.run(
                Path(tmp),
                replace(config.default_options(), language="eng+zzz"),
                sane.Target(sane.USB_DEVICE, sane.Model(None)),
            )
        scan.assert_not_called()


if __name__ == "__main__":
    unittest.main()
