"""What makes a release: downloads, SANE's source, the disk image's window and
the files to publish."""

import base64
import hashlib
import io
import os
import plistlib
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

PACKAGING = Path(__file__).resolve().parent.parent / "packaging" / "macos"
sys.path.insert(0, str(PACKAGING))
import check_release
import dmg_background
import dmg_layout
import sane_source

VERSION = "9.8.7"
IMAGE = f"OpenScanSnap-{VERSION}.dmg"
SOURCE = f"sane-backends-{VERSION}-source.tar.gz"


class Folder(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))


class FetchTest(Folder):
    def fetch(self, source: Path, digest: str, to: Path):
        return subprocess.run(
            [PACKAGING / "fetch.sh", source.as_uri(), digest, to],
            capture_output=True,
            text=True,
            check=False,
            env=os.environ | {"CURL_HOME": str(self.folder)},
        )

    def test_a_curl_that_prints_does_not_change_the_output(self):
        """fetch-languages.sh prints a folder's name, and nothing else."""
        source, to = self.folder / "source", self.folder / "file"
        source.write_text("right")
        (self.folder / ".curlrc").write_text('write-out = "\\n"\n')
        done = self.fetch(source, hashlib.sha256(b"right").hexdigest(), to)
        self.assertEqual((done.returncode, done.stdout), (0, ""))

    def test_fetch(self):
        source, to = self.folder / "source", self.folder / "cache" / "file"
        source.write_text("right")
        digest = hashlib.sha256(b"right").hexdigest()
        self.assertEqual(self.fetch(source, digest, to).returncode, 0)
        self.assertEqual(to.read_text(), "right")

        to.write_text("rig")  # as an interrupted download left it
        self.assertEqual(self.fetch(source, digest, to).returncode, 0)
        self.assertEqual(to.read_text(), "right")

        source.write_text("wrong")
        self.assertEqual(self.fetch(source, digest, to).returncode, 0)  # not needed
        to.unlink()
        failed = self.fetch(source, digest, to)
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("does not have the SHA-256", failed.stderr)
        self.assertEqual(list(to.parent.iterdir()), [])


class SaneSourceTest(Folder):
    def git(self, folder, *words):
        identity = ["-c", "user.name=t", "-c", "user.email=t@t"]
        sane_source.git(folder, *identity, *words)

    def test_the_changes_there_and_back(self):
        upstream, ours = self.folder / "upstream", self.folder / "ours"
        upstream.mkdir()
        (upstream / "a.c").write_text("int a;\n")
        self.git(upstream, "init", "-q")
        self.git(upstream, "add", "-A")
        self.git(upstream, "commit", "-qm", "base")
        base = sane_source.git(upstream, "rev-parse", "HEAD").decode().strip()
        self.enterContext(mock.patch.object(sane_source, "BASE", base))
        self.git(self.folder, "clone", "-q", str(upstream), str(ours))
        (ours / "a.c").write_text("int b;\n")
        (ours / "new.c").write_text("int c;\n")
        changes = sane_source.patch(ours)
        self.git(ours, "config", "diff.noprefix", "true")
        self.git(ours, "config", "diff.mnemonicPrefix", "true")
        self.assertEqual(sane_source.patch(ours), changes)

        with self.assertRaisesRegex(SystemExit, "SHA-256"):
            sane_source.check(changes)
        digest = hashlib.sha256(changes).hexdigest()
        self.enterContext(mock.patch.object(sane_source, "PATCH_SHA256", digest))
        self.enterContext(mock.patch.object(sane_source, "UPSTREAM", str(upstream)))
        self.enterContext(mock.patch.object(sane_source, "SANE", self.folder / "sane"))
        file = self.folder / "patch"
        for content, right in ((changes + b" ", False), (changes, True)):
            file.write_bytes(content)
            command = ["sane_source.py", "restore", str(file)]
            with mock.patch.object(sys, "argv", command):
                if right:
                    sane_source.main()
                else:
                    self.assertRaises(SystemExit, sane_source.main)
                self.assertEqual((self.folder / "sane").exists(), right)
        symbols = self.folder / "sane/backend.dSYM/symbols"  # as a build leaves
        symbols.parent.mkdir()
        symbols.touch()
        self.assertEqual(sane_source.patch(self.folder / "sane"), changes)
        with self.assertRaisesRegex(SystemExit, "exists"):
            sane_source.apply(str(upstream), ours, changes)


class DiskImageTest(unittest.TestCase):
    def test_the_arrow_is_between_the_icons(self):
        """Draws the background as the disk image has it."""
        image = dmg_background.draw(1)
        self.assertEqual(image.size, dmg_layout.WINDOW)
        (app, y), (applications, same) = (
            dmg_layout.APP_SPOT,
            dmg_layout.APPLICATIONS_SPOT,
        )
        self.assertEqual(y, same)
        arrow = [
            x
            for x in range(image.width)
            if image.getpixel((x, y)) == dmg_background.ARROW
        ]
        half = dmg_layout.ICON_SIZE / 2
        self.assertGreater(min(arrow), app + half)
        self.assertLess(max(arrow), applications - half)
        self.assertAlmostEqual(
            (min(arrow) + max(arrow)) / 2, (app + applications) / 2, 0
        )


class CheckReleaseTest(Folder):
    """With a key made here; the real one never leaves the Keychain."""

    def setUp(self):
        super().setUp()
        self.key = Ed25519PrivateKey.generate()
        public = self.key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        key = base64.b64encode(public).decode()
        self.enterContext(mock.patch.object(check_release, "UPDATE_PUBLIC_KEY", key))
        self.app = self.folder / "A.app"
        self.files = self.folder / "release"
        self.files.mkdir()
        (self.app / "Contents").mkdir(parents=True)
        self.info = {
            "CFBundleVersion": VERSION,
            "CFBundleShortVersionString": VERSION,
            "LSMinimumSystemVersion": "13.0",
            "SUFeedURL": check_release.UPDATE_FEED,
            "SUPublicEDKey": key,
            "SURequireSignedFeed": True,
            "SUVerifyUpdateBeforeExtraction": True,
        }
        self.write_info()
        image = b"disk image"
        digest = hashlib.sha256(image).hexdigest()
        (self.files / IMAGE).write_bytes(image)
        (self.files / f"{IMAGE}.sha256").write_text(f"{digest}  {IMAGE}\n")
        self.write_source("backend/fujitsu-vens.c")
        self.write_feed(self.feed(self.sign(image)))

    def sign(self, data: bytes) -> str:
        return base64.b64encode(self.key.sign(data)).decode()

    def write_info(self, **changes):
        info = plistlib.dumps(self.info | changes)
        (self.app / "Contents/Info.plist").write_bytes(info)

    def write_source(self, name):
        with tarfile.open(self.files / SOURCE, "w:gz") as archive:
            archive.addfile(tarfile.TarInfo(name), io.BytesIO())

    def feed(self, signature, version=VERSION) -> bytes:
        url = f"https://github.com/thomergil/open-scansnap/releases/download/v{version}"
        return f"""<?xml version="1.0"?>
<rss xmlns:sparkle="http://www.andymatuschak.org/xml-namespaces/sparkle" version="2.0">
<channel><item>
<sparkle:version>{version}</sparkle:version>
<sparkle:shortVersionString>{version}</sparkle:shortVersionString>
<sparkle:minimumSystemVersion>13.0</sparkle:minimumSystemVersion>
<enclosure url="{url}/{IMAGE}" length="10" sparkle:edSignature="{signature}"/>
</item></channel></rss>
""".encode()

    def write_feed(self, feed: bytes, signature=None):
        signature = signature or self.sign(feed)
        end = (
            f"<!-- sparkle-signatures:\nedSignature: {signature}\n"
            f"length: {len(feed)}\n-->\n"
        )
        (self.files / "appcast.xml").write_bytes(feed + end.encode())

    def assertStops(self, text):
        with self.assertRaisesRegex(SystemExit, text):
            check_release.main(self.files, self.app)

    def test_right(self):
        check_release.main(self.files, self.app)

    def test_the_feed(self):
        signature = self.sign(b"disk image")
        feed = self.feed(signature)
        (self.files / "appcast.xml").write_bytes(feed)
        self.assertStops("appcast.xml is not signed$")
        self.write_feed(feed, self.sign(b"another feed"))
        self.assertStops("appcast.xml is not signed with the update key")
        self.write_feed(self.feed(self.sign(b"another image")))
        self.assertStops(f"{IMAGE} is not signed with the update key")
        self.write_feed(self.feed(signature, "1.0"))
        self.assertStops("Unexpected version")
        self.write_feed(feed.replace(b">13.0<", b">14.0<"))
        self.assertStops("Unexpected minimumSystemVersion")

    def test_the_feed_leads_to_the_image(self):
        right = self.feed(self.sign(b"disk image"))
        url = f"/download/v{VERSION}/".encode()
        item = right[right.index(b"<item>") : right.index(b"</item>") + 7]
        for feed, told in (
            (right.replace(url, b"/download/v1.0/"), "Unexpected download URL"),
            (right.replace(b'length="10"', b'length="9"'), "Unexpected size"),
            (right.replace(item, item * 2), "Unexpected number of updates"),
        ):
            with self.subTest(told):
                self.assertNotEqual(feed, right)
                self.write_feed(feed)
                self.assertStops(told)
        self.write_feed(right)
        for name in ("SUFeedURL", "CFBundleVersion"):
            self.write_info(**{name: "another"})
            self.assertStops(f"Unexpected {name}")

    def test_the_app(self):
        for name, value in (
            ("SUPublicEDKey", "another"),
            ("SURequireSignedFeed", False),
            ("SUVerifyUpdateBeforeExtraction", None),
        ):
            changed = {**self.info, name: value}
            if value is None:
                del changed[name]
            (self.app / "Contents/Info.plist").write_bytes(plistlib.dumps(changed))
            self.assertStops(f"Unexpected {name}")

    def test_the_files(self):
        self.write_source("README")
        self.assertStops("lacks our changes to SANE")
        (self.files / f"{IMAGE}.sha256").write_text(f"0  {IMAGE}\n")
        self.assertStops("Unexpected checksum")
        (self.files / SOURCE).unlink()
        self.assertStops("Unexpected files")


class NoSkipsTest(Folder):
    def test_a_skipped_test_fails_a_release(self):
        test = self.folder / "test_it.py"
        for body, status in (("pass", 0), ("self.skipTest('no scanner')", 1)):
            test.write_text(
                "import unittest\nclass T(unittest.TestCase):\n"
                f"    def test(self):\n        {body}\n"
            )
            for workers in ("0", "2"):
                with self.subTest(body, workers=workers):
                    run = subprocess.run(
                        [
                            sys.executable,
                            "-m",
                            "pytest",
                            "-p",
                            "no_skips",
                            "-n",
                            workers,
                        ]
                        + ["-p", "no:cacheprovider", str(test)],
                        cwd=self.folder,
                        env={"PYTHONPATH": str(PACKAGING), "PATH": "/usr/bin:/bin"},
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertEqual(run.returncode, status, run.stdout + run.stderr)
                    self.assertEqual(
                        "test_it.py::T::test: Skipped: no scanner\n" in run.stdout,
                        bool(status),
                    )


if __name__ == "__main__":
    unittest.main()
