import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from importlib.metadata import PackageNotFoundError, PathDistribution
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "packaging" / "macos"))
import conda_licenses
import licenses


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


class LicensesTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name).resolve()

    def conda(self, name, texts, license="MIT", file=None, recipe=False):
        info = self.tmp / "conda" / name / "info"
        for relative, text in texts.items():
            write(info / "licenses" / relative, text)
        if recipe:
            write(info / "recipe" / "build.sh", "make")
        write(
            self.tmp / "conda/conda-meta" / f"{name}.json",
            json.dumps(
                {
                    "name": name,
                    "version": "1",
                    "license": license,
                    "url": f"https://example.com/{name}",
                    "files": [file or f"site-packages/{name}.py"],
                    "extracted_package_dir": str(info.parent),
                }
            ),
        )

    def test_conda(self):
        app = self.tmp / "A.app"
        out = app / "Contents/Resources/Licenses"
        write(out / "NOTICE.md", "Notice\n")
        texts = {"LICENSE": "top", "vendor/LICENSE": "nested"}
        self.conda("a-mit", texts)
        self.conda("b-lgpl", {"COPYING": "lgpl"}, "LGPL-2.1-or-later", recipe=True)
        self.conda(
            "libgfortran5", {}, "GPL-3.0-only WITH GCC-exception-3.1", recipe=True
        )
        conda_licenses.main(self.tmp / "conda", app)
        for relative, text in texts.items():
            self.assertEqual((out / "conda/a-mit" / relative).read_text(), text)
        self.assertEqual(
            (out / "conda/libgfortran5/gcc-runtime.txt").read_bytes(),
            (licenses.VENDORED / "gcc-runtime.txt").read_bytes(),
        )
        self.assertTrue((out / "conda/b-lgpl/recipe/build.sh").is_file())
        notice = (out / "NOTICE.md").read_text()
        self.assertTrue(notice.startswith("Notice\n"))
        self.assertIn("- b-lgpl: https://example.com/b-lgpl", notice)
        shutil.rmtree(self.tmp / "conda/a-mit/info")
        shutil.rmtree(out / "conda")
        with self.assertRaisesRegex(
            licenses.MissingLicense, "no license for Conda package a-mit"
        ):
            conda_licenses.main(self.tmp / "conda", app)

    def python(self, installed, extra=()):
        def distribution(name):
            if name not in installed:
                raise PackageNotFoundError(name)
            site = self.tmp / "site"
            info = site / f"{name}-1.dist-info"
            write(info / "METADATA", f"Name: {name}\nLicense-Expression: MIT\n")
            for relative, text in installed[name].items():
                write(site / relative, text)
            write(info / "RECORD", "".join(f"{r},,\n" for r in installed[name]))
            return PathDistribution(info)

        write(self.tmp / "root/requirements.txt", "pkg==1\n")
        with (
            mock.patch.object(licenses, "ROOT", self.tmp / "root"),
            mock.patch.object(licenses, "VENDORED", self.tmp / "vendored"),
            mock.patch.object(licenses, "distribution", distribution),
        ):
            return licenses.copy_python_licenses(self.tmp / "out", extra)

    def test_python_texts(self):
        files = {
            "pkg/a/LICENSE": "a",
            "pkg/b/LICENSE": "b",
            "pkg-1.dist-info/licenses/x/LICENSE": "x",
            "pkg-1.dist-info/licenses/y/LICENSE": "y",
            "pkg/copying.py": "code",
        }
        write(self.tmp / "vendored/python/pkg/Extra.txt", "extra")
        self.assertEqual(self.python({"pkg": files}), [("pkg", "MIT")])
        out = self.tmp / "out/pkg"
        self.assertEqual(
            {
                p.relative_to(out).as_posix(): p.read_text()
                for p in out.rglob("*")
                if p.is_file()
            },
            {
                "a/LICENSE": "a",
                "b/LICENSE": "b",
                "x/LICENSE": "x",
                "y/LICENSE": "y",
                "Extra.txt": "extra",
            },
        )

    def test_python_own_text_is_not_overwritten(self):
        write(self.tmp / "vendored/python/pkg/LICENSE.txt", "ours")
        with self.assertRaisesRegex(licenses.MissingLicense, "has its own LICENSE.txt"):
            self.python({"pkg": {"pkg-1.dist-info/licenses/LICENSE.txt": "theirs"}})

    def test_python_empty_text_is_no_license(self):
        with self.assertRaisesRegex(licenses.MissingLicense, "no license for Python"):
            self.python({"pkg": {"pkg/LICENSE": ""}})

    def test_python_crates(self):
        parts = [
            {"name": "heck", "version": "0.5.0", "purl": "pkg:cargo/heck@0.5.0"},
            {"name": "pkg-own", "version": "1", "purl": "pkg:cargo/pkg-own@1"},
            {"name": "zlib", "version": "1", "purl": "pkg:generic/zlib@1"},
        ]
        files = {
            "pkg/LICENSE": "a",
            "pkg-1.dist-info/sboms/a.json": json.dumps({"components": parts}),
        }
        texts = self.tmp / "vendored/python/pkg" / licenses.CRATES
        for listed in (None, "heck 0.4.0: MIT\n", "heck 0.5.0\n"):
            if listed:
                write(texts, listed)
            with (
                self.subTest(listed),
                self.assertRaisesRegex(licenses.MissingLicense, "heck 0.5.0 in pkg"),
            ):
                self.python({"pkg": files})
        write(texts, "heck 0.5.0: MIT\n")
        self.assertEqual(self.python({"pkg": files}), [("pkg", "MIT")])

    def test_installed_packages(self):
        """Every package the app needs, as installed, has its texts."""
        out = self.tmp / "out"
        listed = dict(licenses.copy_python_licenses(out))
        self.assertNotIn("networkx", listed)
        for text in (
            "pypdfium2/BUILD_LICENSES/pdfium.txt",
            "uharfbuzz/HarfBuzz.txt",
            "pyobjc-core/LICENSE.txt",
            "lxml/libiconv-LGPL-2.1.txt",
            "scipy/HiGHS.txt",
            "ocrmypdf/NotoSans-OFL-1.1.txt",
            "cryptography/rust-crates.txt",
        ):
            with self.subTest(text):
                self.assertTrue((out / text).is_file())

    def test_python_debugger_files_are_no_license(self):
        with self.assertRaisesRegex(
            licenses.MissingLicense, "no license for Python package pkg"
        ):
            self.python(
                {"pkg": {"pkg/copying.so.dSYM/Contents/copying.so.yml": "debug"}}
            )

    def test_python_extra_not_installed(self):
        with self.assertRaisesRegex(licenses.MissingLicense, "absent is not installed"):
            self.python({"pkg": {"pkg/LICENSE": "a"}}, ["absent"])

    def test_python_extra_listed(self):
        both = {"pkg": {"pkg/LICENSE": "a"}, "boot": {"boot/LICENSE": "b"}}
        self.assertEqual([n for n, _ in self.python(both, ["boot"])], ["pkg", "boot"])

    def test_main(self):
        prefix = self.tmp / "brew"
        for formula in ("direct", "indirect"):
            write(prefix / f"Cellar/{formula}/1/lib/lib.dylib", "")
            write(prefix / f"Cellar/{formula}/1/LICENSE", formula)
            (prefix / "opt").mkdir(exist_ok=True)
            (prefix / "opt" / formula).symlink_to(prefix / f"Cellar/{formula}/1")
        program = write(self.tmp / "program", "")
        loads = {
            program: [prefix / "Cellar/direct/1/lib/lib.dylib"],
            prefix / "Cellar/direct/1/lib/lib.dylib": [
                prefix / "Cellar/indirect/1/lib/lib.dylib"
            ],
        }
        sane = self.tmp / "sane"
        write(sane / "LICENSE", "sane license")
        write(sane / "COPYING", "gpl")

        def git(*words):
            identity = ["-c", "user.name=t", "-c", "user.email=t@t"]
            command = ["git", "-C", sane, *identity, *words]
            return subprocess.run(
                command, check=True, capture_output=True, text=True
            ).stdout

        git("init")
        git("add", "-A")
        git("commit", "-m", "base")
        base = git("rev-parse", "HEAD").strip()
        write(sane / "COPYING", "gpl changed")
        git("commit", "-a", "-m", "ours")  # committed changes count too
        write(sane / "new file.c", "int untracked;\n")
        other = write(self.tmp / "OTHER", "other text")
        out = self.tmp / "Licenses"
        with (
            mock.patch.object(licenses, "homebrew_prefix", lambda: prefix),
            mock.patch.object(licenses, "linked_libraries", lambda b: loads.get(b, [])),
            mock.patch.object(licenses, "SANE", sane),
            mock.patch.object(licenses, "SANE_BASE", base),
            mock.patch.object(
                licenses, "copy_python_licenses", return_value=[("pkg", "MIT")]
            ),
        ):
            licenses.main(out, [program], {"Other": other})
            self.assertEqual((out / "Other/OTHER").read_text(), "other text")
            self.assertEqual((out / "homebrew/direct/LICENSE").read_text(), "direct")
            self.assertEqual(
                (out / "homebrew/indirect/LICENSE").read_text(), "indirect"
            )
            self.assertEqual((out / "sane-backends/COPYING").read_text(), "gpl changed")
            self.assertEqual(
                (out / "sane-backends/LICENSE").read_text(), "sane license"
            )
            patch = (out / "sane-backends/sane-backends-wifi.patch").read_text()
            self.assertIn("int untracked;", patch)
            self.assertIn("+gpl changed", patch)
            self.assertTrue((out / "CPython/HACL.txt").is_file())
            notice = (out / "NOTICE.md").read_text()
            for line in (
                "- direct",
                "- indirect",
                "## Other (Other/)",
                "- pkg: MIT",
                f"at commit {base}",
                "Independent JPEG Group",
                "https://github.com/lxml/lxml/tree/lxml-",
            ):
                self.assertIn(line, notice)
            (prefix / "Cellar/direct/1/LICENSE").unlink()
            with self.assertRaisesRegex(
                licenses.MissingLicense, "no license for Homebrew direct"
            ):
                licenses.main(out, [program], {})
