"""The installation check the macOS build runs inside the app."""

import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from openscansnap import bundle, pages, selftest


@unittest.skipUnless(shutil.which(pages.TESSERACT), "needs Tesseract")
class SelfTestTest(unittest.TestCase):
    def test_passes_with_tesseract_installed(self):
        selftest.run()


class LoadTest(unittest.TestCase):
    """What the app opens itself, so that no other check misses it."""

    def in_an_app(self, libsane=None, wifi=True):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for target, name, value in (
            (bundle, "FROZEN", True),
            (bundle, "wifi_capable", lambda: wifi),
            (bundle, "LIBSANE", libsane or folder / "libsane.1.dylib"),
            (sys, "executable", str(folder / "MacOS" / "App")),
        ):
            self.enterContext(mock.patch.object(target, name, value))

    def test_no_libsane(self):
        self.in_an_app()
        with self.assertRaises(OSError):
            selftest.load_everything()

    def test_no_wifi_backend(self):
        self.in_an_app(Path("/usr/lib/libSystem.B.dylib"), wifi=False)
        with self.assertRaises(RuntimeError):
            selftest.load_everything()

    def test_no_sparkle(self):
        self.in_an_app(Path("/usr/lib/libSystem.B.dylib"))
        with self.assertRaises(ImportError):
            selftest.load_everything()


if __name__ == "__main__":
    unittest.main()
