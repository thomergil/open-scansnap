"""The build's last steps, on a small app compiled here: slim_app.py removes
what the app does not need, and check_app.py finds what should not be there."""

import dataclasses
import platform
import plistlib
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
import nativefiles
import slim_app
import source_notices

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
        self.runs_on("99.0")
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

    def runs_on(self, version):
        info = self.app / "Contents/Info.plist"
        info.write_bytes(plistlib.dumps({"LSMinimumSystemVersion": version}))

    def slim(self):
        slim_app.main(self.app, [BUILD_FOLDER])

    def problems(self):
        return check_app.problems(self.app)

    def assertFinds(self, text):
        found = self.problems()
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
        self.assertEqual(self.problems(), [])
        self.runs_on("10.9")
        self.assertFinds("needs macOS")
        unknown = [
            dataclasses.replace(native, macos=(0, 0))
            for native in nativefiles.find(self.app)
        ]
        with mock.patch.object(nativefiles, "find", return_value=unknown):
            self.assertFinds("does not say which macOS")

    def test_readline_is_under_the_gpl(self):
        for name in ("lib/libreadline.8.dylib", "readline.cpython-313-darwin.so"):
            path = self.libraries / name
            path.parent.mkdir(exist_ok=True)
            compile_c("int r;", path, "-dynamiclib")
            self.assertFinds(f"{name} is under the GPL")

    def test_the_backend_needs_both_libraries(self):
        """SANE configured without one of them builds, and finds no scanner."""
        self.assertEqual(
            check_app.missing_scanner_libraries(self.app), ["no libsane-fujitsu.1.so"]
        )
        backend = self.libraries / "sane/libsane-fujitsu.1.so"
        jpeg = self.compile_library("jpeg.8", "int j;")
        usb = self.compile_library("usb-1.0.0", "int u;")
        for linked, missing in (
            ([jpeg, usb], []),
            ([jpeg], ["libsane-fujitsu.1.so does not load libusb"]),
            ([usb], ["libsane-fujitsu.1.so does not load libjpeg"]),
        ):
            compile_c("int b;", backend, "-dynamiclib", *map(str, linked))
            with self.subTest(missing):
                self.assertEqual(check_app.missing_scanner_libraries(self.app), missing)

    def test_a_user_can_replace_the_lgpl_modules(self):
        resources = self.app / "Contents/Resources"
        for file in ("img2pdf.py", "fpdf/__init__.py", "fontTools/svgLib/path/arc.py"):
            (resources / file).parent.mkdir(parents=True, exist_ok=True)
            (resources / file).touch()
        archived = {"fontTools", "fontTools.svgLib.path", "fpdf2x", "json"}
        with mock.patch.object(source_notices, "modules", lambda _: archived):
            self.assertEqual(check_app.not_replaceable(self.app), [])
            archived.add("fpdf.output")
            self.assertEqual(
                check_app.not_replaceable(self.app),
                ["fpdf is in the archive, where no user can replace it"],
            )
            archived.remove("fpdf.output")
            (resources / "img2pdf.py").unlink()
            self.assertEqual(
                check_app.not_replaceable(self.app),
                ["img2pdf is not a plain file in the app"],
            )

    def test_the_check_finds_a_larger_app_or_image(self):
        image = self.app.with_name("Some.dmg")
        image.write_bytes(DATA)
        self.assertEqual(check_app.too_large(self.app, image), [])
        with mock.patch.object(check_app, "LARGEST_APP_MB", 0):
            self.assertEqual(len(check_app.too_large(self.app, image)), 1)
        with mock.patch.object(check_app, "LARGEST_IMAGE_MB", 0):
            self.assertEqual(len(check_app.too_large(self.app, image)), 1)

    def test_python_modules_need_a_license(self):
        texts = self.app / check_app.LICENSES / "python"
        (texts / "pikepdf").mkdir(parents=True)
        fine = {"pikepdf", "openscansnap", "json", "_sysconfigdata__darwin_darwin"}
        with mock.patch.object(
            check_app,
            "packages_distributions",
            return_value={
                "pikepdf": ["pikepdf"],
                "macholib": ["macholib"],
                "PIL": ["Pillow"],
            },
        ):
            self.assertEqual(check_app.unlicensed(self.app, fine), [])
            for module, message in (
                ("PyInstaller", "the build tool PyInstaller is in the app"),
                ("macholib", "the build tool macholib is in the app"),
                ("PIL", "no license for PIL (pillow)"),
                ("unheard_of", "no license for unheard_of (unknown)"),
            ):
                with self.subTest(module):
                    self.assertEqual(
                        check_app.unlicensed(self.app, fine | {module}), [message]
                    )

    def test_a_missing_notice_stops_the_build(self):
        with (
            mock.patch.multiple(
                check_app,
                problems=lambda _: [],
                missing_scanner_libraries=lambda _: [],
                not_replaceable=lambda _: [],
                python_modules=lambda _: set(),
                too_large=lambda *_: [],
            ),
            mock.patch.object(
                source_notices, "in_app", return_value={"# Copyright 2001 A": ["a"]}
            ),
            mock.patch.object(sys, "argv", ["check_app.py", str(self.app)]),
            self.assertRaisesRegex(SystemExit, "^no license notice of a$"),
        ):
            check_app.main()

    def test_every_check_can_stop_the_build(self):
        checks = (
            "problems",
            "missing_scanner_libraries",
            "not_replaceable",
            "unlicensed",
            "too_large",
        )
        for name in checks:
            found = {
                n: mock.Mock(return_value=[n] if n == name else []) for n in checks
            }
            with (
                self.subTest(name),
                mock.patch.multiple(check_app, **found),
                mock.patch.object(check_app, "python_modules", lambda _: set()),
                mock.patch.object(source_notices, "in_app", return_value={}),
                mock.patch.object(sys, "argv", ["check_app.py", str(self.app)]),
                self.assertRaisesRegex(SystemExit, f"^{name}$"),
            ):
                check_app.main()

    def test_no_app(self):
        shutil.rmtree(self.app)
        self.app.mkdir()
        self.assertNotEqual(self.problems(), [])


if __name__ == "__main__":
    unittest.main()
