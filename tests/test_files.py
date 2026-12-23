"""Writing a file whole."""

import os
import shutil
import stat
import subprocess
import tempfile
import unicodedata
import unittest
from pathlib import Path
from unittest import mock

from Foundation import (
    NSURL,
    NSCocoaErrorDomain,
    NSError,
    NSFileManager,
    NSItemReplacementDirectory,
)

from openscansnap import files


class InFolder(unittest.TestCase):
    """A temporary folder to write in."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.path = self.folder / "settings"

    def leftovers(self) -> list[str]:
        return [p.name for p in self.folder.iterdir() if p.name.startswith(".")]


class FilesTest(InFolder):
    def test_replaces_with_the_mode_asked(self):
        self.path.write_text("old")
        self.path.chmod(0o644)
        old_umask = os.umask(0o077)
        try:
            files.replace_file(self.path, b"new", 0o640)
        finally:
            os.umask(old_umask)
        self.assertEqual(self.path.read_bytes(), b"new")
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o640)
        self.assertEqual(self.leftovers(), [])

    def test_a_link_is_replaced_not_followed(self):
        target = self.folder / "target"
        target.write_text("someone else's")
        self.path.symlink_to(target)
        files.replace_file(self.path, b"ours", 0o600)
        self.assertFalse(self.path.is_symlink())
        self.assertEqual(target.read_text(), "someone else's")

    def test_a_failed_write_leaves_the_old_file_and_no_temporary(self):
        self.path.write_text("old")
        with (
            mock.patch.object(files.os, "replace", side_effect=OSError("disk full")),
            self.assertRaises(OSError),
        ):
            files.replace_file(self.path, b"new", 0o600)
        self.assertEqual(self.path.read_text(), "old")
        self.assertEqual(self.leftovers(), [])


class ReplaceWithTest(InFolder):
    def test_the_new_file_keeps_the_old_ones_permissions_and_tags(self):
        pdf = self.folder / "scan.pdf"
        pdf.write_bytes(b"old")
        os.chown(pdf, -1, os.getgid())  # else the group's permissions go
        pdf.chmod(0o640)  # not what a new temporary file gets (0600)
        tagged = shutil.which("xattr") is not None
        if tagged:
            subprocess.run(["xattr", "-w", "user.tag", "red", str(pdf)], check=True)
        files.replace_with(pdf, lambda path: path.write_bytes(b"new"))
        self.assertEqual(pdf.read_bytes(), b"new")
        self.assertEqual(stat.S_IMODE(pdf.stat().st_mode), 0o640)
        if tagged:
            got = subprocess.run(
                ["xattr", "-p", "user.tag", str(pdf)],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(got.stdout.strip(), "red")
        self.assertEqual(self.leftovers(), [])

    def test_the_file_being_made_is_never_in_the_folder(self):
        # where iCloud Drive could take it for a document of its own
        pdf = self.folder / "scan.pdf"
        pdf.write_bytes(b"old")
        seen = []

        def write(path):
            path.write_bytes(b"new")
            seen.extend(found.name for found in self.folder.iterdir())

        files.replace_with(pdf, write)
        self.assertEqual(seen, [pdf.name])

    def test_a_failed_write_leaves_the_old_file_and_no_temporary(self):
        pdf = self.folder / "scan.pdf"
        pdf.write_bytes(b"old")
        given = []

        def fail(path):
            given.append(path)
            path.write_bytes(b"half")
            raise OSError("disk full")

        with self.assertRaises(OSError):
            files.replace_with(pdf, fail)
        self.assertEqual(pdf.read_bytes(), b"old")
        self.assertFalse(given[0].exists())
        self.assertEqual(self.leftovers(), [])

    def test_a_refused_replace_raises_and_leaves_the_old_file(self):
        pdf = self.folder / "scan.pdf"
        pdf.write_bytes(b"old")
        self.folder.chmod(0o500)
        self.addCleanup(self.folder.chmod, 0o700)
        with self.assertRaises(OSError):
            files.replace_with(pdf, lambda path: path.write_bytes(b"new"))
        self.assertEqual(pdf.read_bytes(), b"old")

    def test_a_failed_write_leaves_no_temporary_when_the_old_file_went(self):
        pdf = self.folder / "scan.pdf"
        pdf.write_bytes(b"old")
        given = []

        def fail(path):
            given.append(path)
            pdf.unlink()
            raise OSError("disk full")

        with self.assertRaises(OSError):
            files.replace_with(pdf, fail)
        self.assertFalse(given[0].parent.exists())

    def test_a_refused_replace_leaves_no_temporary(self):
        pdf = self.folder / "scan.pdf"
        pdf.write_bytes(b"old")
        pdf.chmod(0o444)  # read-only: refused
        given = []

        def write(path):
            given.append(path)
            path.write_bytes(b"new")

        with self.assertRaises(OSError) as raised:
            files.replace_with(pdf, write)
        self.assertEqual(pdf.read_bytes(), b"old")
        self.assertFalse(given[0].parent.exists())
        message = str(raised.exception)
        self.assertIn(pdf.name, message)
        self.assertNotIn("may be missing", message)
        self.assertFalse(message.endswith("."))

    def test_a_refusal_in_a_folder_with_an_accent_is_no_lost_file(self):
        # macOS gives the path back decomposed, whichever way it was spelled
        folder = self.folder / unicodedata.normalize("NFC", "é")
        folder.mkdir()
        pdf = folder / "scan.pdf"
        pdf.write_bytes(b"old")
        folder.chmod(0o500)
        self.addCleanup(folder.chmod, 0o700)
        given = []

        def write(path):
            given.append(path)
            path.write_bytes(b"new")

        with self.assertRaises(OSError) as raised:
            files.replace_with(pdf, write)
        self.assertNotIn("may be missing", str(raised.exception))
        self.assertFalse(given[0].parent.exists())

    def test_a_replace_leaves_no_temporary(self):
        pdf = self.folder / "scan.pdf"
        pdf.write_bytes(b"old")
        given = []

        def write(path):
            given.append(path)
            path.write_bytes(b"new")

        files.replace_with(pdf, write)
        self.assertFalse(given[0].parent.exists())

    def test_the_new_file_keeps_the_group(self):
        pdf = self.folder / "scan.pdf"
        pdf.write_bytes(b"old")
        groups = set(os.getgroups()) - {pdf.stat().st_gid}
        if not groups:
            self.skipTest("this user is in one group only")
        os.chown(pdf, -1, min(groups))
        files.replace_with(pdf, lambda path: path.write_bytes(b"new"))
        self.assertEqual(pdf.stat().st_gid, min(groups))

    def test_the_new_file_keeps_the_acl_and_creation_date(self):
        pdf = self.folder / "scan.pdf"
        pdf.write_bytes(b"old")
        # a modification time before the creation date moves that date back
        os.utime(pdf, (1_000_000_000, 1_000_000_000))
        subprocess.run(
            ["/bin/chmod", "+a", "everyone deny execute", str(pdf)], check=True
        )
        files.replace_with(pdf, lambda path: path.write_bytes(b"new"))
        self.assertEqual(pdf.stat().st_birthtime, 1_000_000_000)
        listed = subprocess.run(
            ["/bin/ls", "-le", str(pdf)], capture_output=True, text=True, check=True
        )
        self.assertIn("everyone deny execute", listed.stdout)

    def test_the_new_file_is_made_on_the_volume_of_the_old_one(self):
        # a replace from another volume fails (NSFileManager.h)
        pdf = self.folder / "scan.pdf"
        pdf.write_bytes(b"old")
        manager = mock.Mock(wraps=NSFileManager.defaultManager())
        with mock.patch.object(files, "NSFileManager") as managers:
            managers.defaultManager.return_value = manager
            files.replace_with(pdf, lambda path: path.write_bytes(b"new"))
        asked = manager.URLForDirectory_inDomain_appropriateForURL_create_error_
        directory, _, url, *_ = asked.call_args.args
        self.assertEqual(directory, NSItemReplacementDirectory)
        self.assertEqual(url.path(), str(pdf))

    def test_a_folder_renamed_meanwhile_keeps_and_names_the_new_file(self):
        folder = self.folder / "scans"
        folder.mkdir()
        pdf = folder / "scan.pdf"
        pdf.write_bytes(b"old")
        given = []

        def write(path):
            given.append(path)
            path.write_bytes(b"new")
            folder.rename(self.folder / "renamed")
            self.addCleanup(shutil.rmtree, path.parent, ignore_errors=True)

        with self.assertRaises(OSError) as raised:
            files.replace_with(pdf, write)
        self.assertEqual(given[0].read_bytes(), b"new")
        self.assertIn(str(given[0].parent), str(raised.exception))
        self.assertNotIn(str(pdf), str(raised.exception))  # not there any more

    def test_a_link_at_the_path_is_refused_not_followed(self):
        target = self.folder / "target.pdf"
        target.write_bytes(b"someone else's")
        link = self.folder / "scan.pdf"
        link.symlink_to(target)
        with self.assertRaises(OSError):
            files.replace_with(link, lambda path: path.write_bytes(b"new"))
        self.assertEqual(target.read_bytes(), b"someone else's")


class LostFileTest(InFolder):
    """A replace that fails after moving the old file away, as NSFileManager.h
    allows."""

    def replace(self, *, told=True, swapped=False, error=None, outside=False):
        """Replace scan.pdf with such a failure and return the error raised.
        told: the failure says where the old file is; swapped: the new file
        is at the path already; error: raised in place of the failure;
        outside: the old file is not in the new one's folder."""
        self.pdf = self.folder / "scan.pdf"
        self.pdf.write_bytes(b"old")

        def fail(_, new_url, *__):
            self.new = Path(new_url.path())
            self.addCleanup(shutil.rmtree, self.new.parent, ignore_errors=True)
            place = self.folder if outside else self.new.parent
            self.moved = place / "moved.pdf"
            self.pdf.rename(self.moved)
            if swapped:
                self.new.rename(self.pdf)
            if error is not None:
                raise error
            url = NSURL.fileURLWithPath_(str(self.moved))
            info = {"NSFileOriginalItemLocationKey": url} if told else {}
            return (
                False,
                None,
                NSError.errorWithDomain_code_userInfo_(
                    NSCocoaErrorDomain,
                    512,  # NSFileWriteUnknownError (FoundationErrors.h)
                    info,
                ),
            )

        manager = mock.Mock(wraps=NSFileManager.defaultManager())
        manager.replaceItemAtURL_withItemAtURL_backupItemName_options_resultingItemURL_error_.side_effect = fail
        with (
            mock.patch.object(files, "NSFileManager") as managers,
            self.assertRaises((OSError, KeyboardInterrupt)) as raised,
        ):
            managers.defaultManager.return_value = manager
            files.replace_with(self.pdf, lambda path: path.write_bytes(b"new"))
        return raised.exception

    def test_the_old_file_is_put_back(self):
        for swapped in (False, True):
            with self.subTest(swapped=swapped):
                self.replace(swapped=swapped)
                self.assertEqual(self.pdf.read_bytes(), b"old")
                self.assertFalse(self.new.parent.exists())

    def test_an_old_file_that_cannot_be_put_back_is_kept_and_named(self):
        for swapped in (False, True):
            with (
                self.subTest(swapped=swapped),
                mock.patch.object(files.os, "replace", side_effect=OSError("refused")),
            ):
                error = self.replace(swapped=swapped, outside=True)
                self.assertEqual(self.moved.read_bytes(), b"old")
                self.assertIn(str(self.moved), str(error))
                self.assertIn(str(self.new.parent), str(error))

    def test_an_old_file_moved_untold_is_kept_and_its_folder_named(self):
        for swapped in (False, True):
            with self.subTest(swapped=swapped):
                error = self.replace(told=False, swapped=swapped)
                self.assertEqual(self.moved.read_bytes(), b"old")
                self.assertIn(f"old and new files in {self.moved.parent}", str(error))

    def test_an_interrupt_keeps_both_files(self):
        self.replace(error=KeyboardInterrupt())
        self.assertEqual(self.moved.read_bytes(), b"old")
        self.assertEqual(self.new.read_bytes(), b"new")


class PrivateDirTest(InFolder):
    def test_made_or_tightened_to_the_owner_only(self):
        made = files.private_dir(self.folder / "new" / "store")
        self.assertEqual(stat.S_IMODE(made.stat().st_mode), files.PRIVATE_DIR)
        wide = self.folder / "wide"
        wide.mkdir(mode=0o755)
        files.private_dir(wide)
        self.assertEqual(stat.S_IMODE(wide.stat().st_mode), files.PRIVATE_DIR)

    def test_a_parent_that_is_a_link_is_refused_and_nothing_is_made(self):
        target = self.folder / "target"
        target.mkdir()
        link = self.folder / "link"
        link.symlink_to(target)
        with self.assertRaises(PermissionError):
            files.private_dir(link / "store")
        self.assertEqual(list(target.iterdir()), [])

    def test_a_folder_of_another_user_is_refused(self):
        theirs = self.folder / "theirs"
        theirs.mkdir()
        with (
            mock.patch.object(files.os, "getuid", return_value=os.getuid() + 1),
            self.assertRaises(PermissionError),
        ):
            files.private_dir(theirs)

    def test_a_link_is_refused(self):
        target = self.folder / "target"
        target.mkdir()
        link = self.folder / "link"
        link.symlink_to(target)
        with self.assertRaises(PermissionError):
            files.private_dir(link)


if __name__ == "__main__":
    unittest.main()
