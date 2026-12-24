"""The installation check the macOS build runs inside the app."""

import os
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


class OwnTesseractTest(unittest.TestCase):
    """Another Tesseract on the build Mac must not hide that the app's is missing."""

    def test_the_app_uses_its_own(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.object(bundle, "FROZEN", True))
        self.enterContext(mock.patch.object(bundle, "TESSERACT", folder))
        self.enterContext(mock.patch.dict(os.environ))
        program = folder / "bin/tesseract"
        data = [folder / f"share/tessdata/{n}.traineddata" for n in ("eng", "osd")]
        for file in (program, *data):
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text("#!/bin/sh\n")
        bundle.use_bundled_tools()
        with self.assertRaisesRegex(RuntimeError, "bin/tesseract is missing or cannot"):
            selftest.check_tesseract()  # not executable
        program.chmod(0o755)
        selftest.check_tesseract()
        for file in data:
            file.unlink()
            with self.assertRaisesRegex(RuntimeError, f"{file.name} is missing"):
                selftest.check_tesseract()
            file.touch()


class AppSelfTest(unittest.TestCase):
    def test_the_apps_self_test_needs_its_own_tesseract(self):
        empty = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with (
            mock.patch.object(bundle, "FROZEN", True),
            mock.patch.object(bundle, "TESSERACT", empty),
            mock.patch.object(bundle, "use_bundled_tools"),
            mock.patch.object(selftest, "load_everything"),
            self.assertRaisesRegex(RuntimeError, "tesseract is missing"),
        ):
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
