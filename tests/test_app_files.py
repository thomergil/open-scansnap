"""The build's last steps, on a small app compiled here: slim_app.py removes
what the app does not need, and check_app.py finds what should not be there."""

import dataclasses
import json
import platform
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PACKAGING = Path(__file__).resolve().parent.parent / "packaging" / "macos"
sys.path.insert(0, str(PACKAGING))
import check_app
import conda_licenses
import licenses
import nativefiles
import slim_app

from openscansnap import bundle

BUILD_FOLDER = "/private/tmp/some-build-folder"
DATA = b"x" * check_app.LARGEST_COPY


def compile_c(source: str, out: Path, *options: str) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["cc", "-o", str(out), *options, "-x", "c", "-"],
        input=source.encode(),
        check=True,
        capture_output=True,
    )


@unittest.skipUnless(shutil.which("cc"), "needs the Xcode command line tools")
class AppFilesTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.app = Path(folder.name).resolve() / "Some.app"
        self.program = self.app / "Contents" / "MacOS" / "Some"
        self.libraries = nativefiles.frameworks(self.app)
        # libname.1.dylib is the file, libname.dylib another name of it, and
        # the program was linked to the other name, as PyInstaller leaves it
        self.compile_library("name.1", "int f(void) { return 7; }", "name")
        (self.libraries / "libname.dylib").symlink_to("libname.1.dylib")
        self.compile_library("unused", f'const char *p = "{BUILD_FOLDER}/etc";')
        compile_c(
            f'const char *p = "{BUILD_FOLDER}/etc"; int f(void);'
            " int main(void) { return f() - 7; }",
            self.program,
            str(self.libraries / "libname.dylib"),
            "-Wl,-rpath,@executable_path/../Frameworks",
            "-Wl,-headerpad_max_install_names",
        )

    def compile_library(self, name, source, install_name=None, *options):
        path = self.libraries / f"lib{name}.dylib"
        compile_c(
            source,
            path,
            *(
                "-dynamiclib",
                "-install_name",
                f"@rpath/lib{install_name or name}.dylib",
            ),
            *options,
        )
        return path

    def slim(self):
        slim_app.main(self.app, [BUILD_FOLDER])

    def problems(self, **options):
        return check_app.problems(self.app, **options)

    def assertFinds(self, text, **options):
        found = self.problems(**options)
        self.assertTrue(any(text in problem for problem in found), found)

    def test_the_slim_app_runs_and_has_no_problems(self):
        self.assertNotEqual(self.problems(), [])
        self.slim()
        self.assertEqual(self.problems(), [])
        self.assertEqual(
            [path.name for path in self.libraries.iterdir()], ["libname.1.dylib"]
        )
        # Apple silicon runs only signed programs, and slim_app changed it
        subprocess.run(
            ["codesign", "-f", "-s", "-", self.program], check=True, capture_output=True
        )
        subprocess.run([self.program], check=True)

    def test_a_library_opened_by_name_stays(self):
        name = bundle.LEPTONICA_IN_APP.stem.removeprefix("lib")
        opened = self.compile_library(name, "int g;")
        self.slim()
        self.assertTrue(opened.exists())

    def test_a_second_folder_links_to_the_library(self):
        copy = self.libraries / "tool" / "lib" / "libname.1.dylib"
        copy.parent.mkdir(parents=True)
        shutil.copy(self.libraries / "libname.1.dylib", copy)
        self.slim()
        self.assertTrue(copy.is_symlink())
        self.assertEqual(copy.resolve(), self.libraries / "libname.1.dylib")

    def test_one_architecture_stays(self):
        self.compile_library(
            "name.1", "int f(void) { return 7; }", "name",
            *("-arch", "arm64", "-arch", "x86_64"),
        )  # fmt: skip
        self.assertFinds("is for ")
        self.slim()
        library = nativefiles.read(self.libraries / "libname.1.dylib")
        self.assertEqual(library.architectures, (platform.machine(),))

    def test_another_architecture_only(self):
        self.slim()
        other = {"arm64": "x86_64", "x86_64": "arm64"}[platform.machine()]
        self.compile_library("other", "int g;", None, "-arch", other)
        self.assertFinds(f"is for {other}")

    def test_no_debugger_symbols(self):
        source = """static int helper(int a) { return a + 7; }
            int f(void) { int (*volatile p)(int) = helper; return p(0); }"""
        library = self.compile_library("name.1", source, "name")
        tool = self.libraries / "tool" / "bin" / "tool"
        compile_c(source + " int main(void) { return f(); }", tool)
        self.slim()
        symbols = subprocess.run(
            ["nm", library, tool],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        self.assertIn("_f", symbols)
        self.assertNotIn("helper", symbols)

    def test_other_users_can_read_a_file_but_not_run_it(self):
        self.slim()
        file = self.app / "data"
        file.write_bytes(b"x")
        file.chmod(0o600)
        self.assertFinds("permissions 600")
        self.slim()
        self.assertEqual(file.stat().st_mode & 0o777, 0o644)

    def test_a_weakly_loaded_library_stays(self):
        weak = self.compile_library("weak", "int w(void) { return 1; }")
        self.compile_library(
            "name.1",
            "int w(void); int f(void) { return w() + 6; }",
            "name",
            f"-Wl,-weak_library,{weak}",
        )
        self.slim()
        self.assertTrue(weak.exists())
        self.assertEqual(self.problems(), [])

    def test_a_library_in_a_package_folder(self):
        self.slim()
        self.compile_library("../Some/.dylibs/libother", "int h;", "other")
        self.assertFinds("nothing loads")
        self.slim()
        self.assertEqual(self.problems(), [])

    def test_a_library_that_calls_itself_by_another_name(self):
        self.slim()
        library = self.libraries / "libname.1.dylib"
        self.assertEqual(
            nativefiles.read(library).install_name, "@rpath/libname.1.dylib"
        )
        subprocess.run(
            ["install_name_tool", "-id", "@rpath/libname.dylib", library],
            check=True,
            capture_output=True,
        )
        self.assertFinds("calls itself")

    def test_other_users_can_open_the_app(self):
        self.app.chmod(0o700)
        self.assertFinds("permissions 700")
        self.slim()
        self.assertEqual(self.app.stat().st_mode & 0o777, 0o755)

    def test_a_build_path_too_short_to_replace(self):
        with self.assertRaises(SystemExit):
            slim_app.main(self.app, ["/b"])

    def test_the_check_finds_what_comes_back(self):
        self.slim()
        name = self.libraries / "libname.1.dylib"

        def link_outside():
            (self.app / "outside").symlink_to("/usr/bin/true")

        def broken_link():
            (self.app / "broken").symlink_to("nowhere")

        def second_copy():
            shutil.copy(name, self.libraries / "libcopy.dylib")

        def missing_library():
            name.rename(name.with_name("libother.dylib"))

        def library_outside():
            outside = self.app.with_name(name.name)
            shutil.copy(name, outside)
            self.addCleanup(outside.unlink, missing_ok=True)
            subprocess.run(
                ["install_name_tool", "-change", f"@rpath/{name.name}", outside]
                + [self.program],
                check=True,
                capture_output=True,
            )

        def second_name():
            name.rename(name.with_name("libname.2.dylib"))
            name.symlink_to("libname.2.dylib")

        def outside_folder():
            subprocess.run(
                ["install_name_tool", "-add_rpath", "/opt/lib", self.program],
                check=True,
                capture_output=True,
            )

        def same_data():
            for number in "12":
                (self.app / number).write_bytes(DATA)

        for break_it, text in (
            (link_outside, "links to nothing in the app"),
            (broken_link, "links to nothing in the app"),
            (second_copy, "the same library 2 times"),
            (second_copy, "nothing loads"),
            (missing_library, "which the app does not have"),
            (library_outside, "which the app does not have"),
            (second_name, "by another name"),
            (outside_folder, "looks for libraries in /opt/lib"),
            (same_data, "the same file 2 times"),
            (lambda: (self.app / "tests").mkdir(), "left over from the build"),
            (lambda: (self.app / "log").write_bytes(b"/private/tmp/b"), "folder of this Mac"),
            (lambda: (self.app / "log").write_bytes(b"/Volumes/Disk"), "folder of this Mac"),
            (lambda: (self.app / "log").write_bytes(bytes(check_app.ROOT)), "folder of this Mac"),
            (lambda: (self.app / "home").write_text(str(Path.home())), "folder of this Mac"),
        ):  # fmt: skip
            with self.subTest(text):
                kept = self.app.with_name("kept")
                shutil.copytree(self.app, kept, symlinks=True)
                try:
                    break_it()
                    self.assertFinds(text)
                finally:
                    shutil.rmtree(self.app)
                    kept.rename(self.app)

    def test_the_check_finds_a_newer_macos(self):
        self.slim()
        self.assertFinds("needs macOS", runs_on=(10, 9))
        self.assertEqual(self.problems(runs_on=(99, 0)), [])
        unknown = [
            dataclasses.replace(native, macos=(0, 0))
            for native in nativefiles.find(self.app)
        ]
        with mock.patch.object(nativefiles, "find", return_value=unknown):
            self.assertFinds("does not say which macOS", runs_on=(13, 0))

    def test_the_check_finds_a_larger_app_or_image(self):
        image = self.app.with_name("Some.dmg")
        image.write_bytes(DATA)
        self.assertEqual(check_app.too_large(self.app, image), [])
        with mock.patch.object(check_app, "LARGEST_APP_MB", 0):
            self.assertEqual(len(check_app.too_large(self.app, image)), 1)
        with mock.patch.object(check_app, "LARGEST_IMAGE_MB", 0):
            self.assertEqual(len(check_app.too_large(self.app, image)), 1)

    def test_licenses_of_the_conda_packages_the_app_carries(self):
        self.slim()
        folder = self.app.with_name("conda")
        (folder / "conda-meta").mkdir(parents=True)
        folder_in_app = self.app / "Contents" / "Resources" / "Licenses"
        folder_in_app.mkdir(parents=True)
        (folder_in_app / "NOTICE.md").write_text("Notice\n")
        for name, file in (
            ("in-the-app", "lib/libname.1.dylib"),
            ("only-builds", "bin/autoconf"),
            ("libgcc", "lib/libname.1.dylib"),  # its license is ours to add
            ("python-package", "site-packages/package/__init__.py"),
            ("pip", "site-packages/pip/__init__.py"),
        ):
            info = folder / name / "info" / "licenses"
            if name == "libgcc":
                (info.parent / "recipe").mkdir(parents=True)
                (info.parent / "recipe" / "build.sh").touch()
            else:
                info.mkdir(parents=True)
                (info / "LICENSE").write_text(name)
            record = {
                "name": name,
                "version": "1",
                "license": "GPL-3.0" if name == "libgcc" else "MIT",
                "url": "https://example.com",
                "files": [file],
                "extracted_package_dir": str(folder / name),
            }
            (folder / "conda-meta" / f"{name}.json").write_text(json.dumps(record))
        conda_licenses.main(folder, self.app)
        self.assertEqual(
            {path.name for path in (folder_in_app / "conda").iterdir()},
            {"in-the-app", "libgcc", "python-package"},
        )
        self.assertTrue((folder_in_app / "conda/libgcc/gcc-runtime.txt").exists())
        self.assertTrue((folder_in_app / "conda/libgcc/recipe/build.sh").exists())
        notice = (folder_in_app / "NOTICE.md").read_text()
        self.assertIn("- in-the-app 1 (MIT)", notice)
        self.assertNotIn("only-builds", notice)
        for lost in ("libgcc/info/recipe", "in-the-app/info"):
            shutil.rmtree(folder / lost)
            shutil.rmtree(folder_in_app / "conda")
            with self.subTest(lost), self.assertRaises(SystemExit):
                conda_licenses.main(folder, self.app)

    def test_licenses_of_python_packages(self):
        out = self.app.with_name("licenses")
        listed = dict(licenses.copy_python_licenses(out))
        # each has its text; these have none, or not all, in their packages
        for name in listed:
            self.assertTrue(any((out / name).rglob("*")), name)
        for text in (
            "pypdfium2/BUILD_LICENSES/pdfium.txt",
            "uharfbuzz/HarfBuzz.txt",
            "pyobjc-core/LICENSE.txt",
            "lxml/libiconv-LGPL-2.1.txt",
        ):
            self.assertTrue((out / text).is_file(), text)
        with (
            mock.patch.object(licenses, "VENDORED", out / "none"),
            self.assertRaises(licenses.MissingLicense),
        ):
            licenses.copy_python_licenses(out)

    def test_no_app(self):
        shutil.rmtree(self.app)
        self.app.mkdir()
        self.assertNotEqual(self.problems(), [])


if __name__ == "__main__":
    unittest.main()
