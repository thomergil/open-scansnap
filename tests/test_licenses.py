import io
import json
import plistlib
import py_compile
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import unittest
import zipfile
from importlib.metadata import PackageNotFoundError, PathDistribution
from importlib.util import find_spec
from pathlib import Path, PurePosixPath
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "packaging" / "macos"))
import conda_licenses
import licenses
import native_notices
import sane_source
import source_notices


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
        self.conda("c-native", {"LICENSE": "c"}, file="lib/libc.1.dylib")
        for name, value in {
            "NATIVE": self.tmp / "native",
            "wheels": lambda *_: ["wheel"],
            "version": lambda _: "2",
            "native_names": lambda _: {"libc.1.dylib"},
            "sparkle_version": lambda _: "3",
        }.items():
            patch = mock.patch.object(conda_licenses, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        write(self.tmp / "native/c-native-1.txt", "c's notices")
        write(self.tmp / "native/sparkle-3.txt", "Sparkle's notices")
        write(self.tmp / "native/wheel-1.txt", "of an older version")
        with self.assertRaisesRegex(licenses.MissingLicense, "no notices of wheel 2"):
            conda_licenses.main(self.tmp / "conda", app)
        write(self.tmp / "native/wheel-2.txt", "wheel's notices")
        shutil.rmtree(out / "native")
        conda_licenses.main(self.tmp / "conda", app)
        self.assertEqual(
            {file.name: file.read_text() for file in (out / "native").iterdir()},
            {
                "c-native-1.txt": "c's notices",
                "sparkle-3.txt": "Sparkle's notices",
                "wheel-2.txt": "wheel's notices",
            },
        )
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
        shutil.rmtree(out / "native")
        with self.assertRaisesRegex(
            licenses.MissingLicense, "no license for Conda package a-mit"
        ):
            conda_licenses.main(self.tmp / "conda", app)

    def test_the_packages_with_native_code(self):
        app = self.tmp / "A.app"
        for name in ("conda", "wheel", "cryptography"):
            write(app / f"Contents/Frameworks/{name}.so", "")
        plist = app / "Contents/Frameworks/Sparkle.framework/Resources/Info.plist"
        plist.parent.mkdir(parents=True)
        plist.write_bytes(plistlib.dumps({"CFBundleShortVersionString": "2.1"}))
        self.conda("conda", {}, file="lib/conda.so")
        self.conda("not-native", {}, file="lib/other.so")
        found = []
        for name in ("conda", "wheel", "cryptography", "python-only"):
            package = mock.Mock(files=[PurePosixPath(f"{name}.so")])
            package.name = name
            found.append(package)
        with (
            mock.patch.object(conda_licenses, "distributions", lambda: found),
            mock.patch.object(
                conda_licenses.nativefiles,
                "find",
                lambda app: [mock.Mock(path=path) for path in app.rglob("*.so")],
            ),
        ):
            prefix = self.tmp / "conda"
            records = conda_licenses.native_only(conda_licenses.installed(prefix), app)
            self.assertEqual([record["name"] for record in records], ["conda"])
            self.assertEqual(conda_licenses.wheels(prefix, app), ["wheel"])
        self.assertEqual(conda_licenses.sparkle_version(app), "2.1")

    def test_the_headers_in_a_package(self):
        """The notices must be of the headers that the package was built with."""
        info = self.tmp / "pikepdf/info"
        native = self.enterContext(
            mock.patch.object(conda_licenses, "NATIVE", self.tmp / "native")
        )
        record = {
            "name": "pikepdf",
            "version": "1",
            "extracted_package_dir": info.parent,
        }
        self.enterContext(
            mock.patch.multiple(
                conda_licenses,
                carried=lambda *_: [record],
                native_only=lambda records, _: records,
                wheels=lambda *_: [],
                sparkle_version=lambda _: "3",
            )
        )
        built_with = "url: https://x.org/noarch/nanobind-{}-pyh5ded981_0.conda\n"
        recipe = write(info / "recipe/rendered_recipe.yaml", built_with.format("3.1.0"))
        source = "https://github.com/wjakob/nanobind/archive/v3.1.0.tar.gz"
        write(self.tmp / "native/pikepdf-1.txt", f"{source}\n")
        write(self.tmp / "native/sparkle-3.txt", "Sparkle's")
        conda_licenses.copy_native(native, self.tmp, self.tmp / "a")
        recipe.write_text(built_with.format("3.2.0"))
        with self.assertRaisesRegex(licenses.MissingLicense, "v3.2.0.*native_notices"):
            conda_licenses.copy_native(native, self.tmp, self.tmp / "b")
        recipe.write_text("- nanobind")
        with self.assertRaisesRegex(licenses.MissingLicense, r"pikepdf: nanobind \[\]"):
            conda_licenses.copy_native(native, self.tmp, self.tmp / "c")

    def test_only_the_gpl(self):
        for license, only in (
            ("GPL-3.0-only", True),
            ("GPL-2.0-only AND MIT", True),
            ("GPL-2.0-only OR FTL", False),
            ("GPL-3.0-only WITH GCC-exception-3.1", False),
            ("LGPL-2.1-or-later", False),
            ("MIT", False),
        ):
            with self.subTest(license):
                self.assertEqual(licenses.only_gpl(license), only)
        with self.assertRaisesRegex(SystemExit, "pkg is under the GPL"):
            self.python({"pkg": {"pkg/LICENSE": "a"}}, license="GPL-3.0-only")
        app = self.tmp / "A.app"
        self.conda("readline", {"COPYING": "gpl"}, "GPL-3.0-only")
        with (
            mock.patch.multiple(
                conda_licenses,
                native_names=lambda _: set(),
                copy_native=lambda *_: None,
            ),
            self.assertRaisesRegex(SystemExit, "readline is under the GPL"),
        ):
            conda_licenses.main(self.tmp / "conda", app)

    def test_code_under_the_lgpl_can_be_replaced(self):
        # fpdf2 imports the last, which is adapted from Blink's LGPL code
        for module in ("img2pdf", "fpdf", "fontTools.svgLib.path.arc"):
            self.assertIn(module, licenses.REPLACEABLE_MODULES)

    def python(self, installed, *requirements, license="MIT"):
        def distribution(name):
            if name not in installed:
                raise PackageNotFoundError(name)
            site = self.tmp / "site"
            info = site / f"{name}-1.dist-info"
            write(
                info / "METADATA",
                f"Name: {name}\nVersion: 1\nLicense-Expression: {license}\n",
            )
            for relative, text in installed[name].items():
                write(site / relative, text)
            write(info / "RECORD", "".join(f"{r},,\n" for r in installed[name]))
            return PathDistribution(info)

        listed = write(
            self.tmp / "requirements.txt",
            "# made by uv\n" + "\n".join(requirements or ["pkg==1"]),
        )
        with (
            mock.patch.object(licenses, "VENDORED", self.tmp / "vendored"),
            mock.patch.object(licenses, "distribution", distribution),
        ):
            return licenses.copy_python_licenses(self.tmp / "out", listed)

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

    def test_build_tools(self):
        """The app may hold only packaging of what pyproject.toml has to build it."""
        project = licenses.ROOT / "pyproject.toml"
        tools = tomllib.loads(project.read_text())["dependency-groups"]["build"]
        named = {name.lower() for name in licenses.BUILD_TOOLS}
        self.assertEqual(set(tools) - named, {"packaging"})

    def test_installed_packages(self):
        """Every package the app needs, as installed, has its texts."""
        out = self.tmp / "out"
        requirements = self.tmp / "requirements.txt"
        subprocess.run(
            [licenses.VENDORED.with_name("requirements.sh"), "app", requirements],
            check=True,
        )
        listed = dict(licenses.copy_python_licenses(out, requirements))
        self.assertIn("pyinstaller", listed)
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

    def test_python_not_as_pinned(self):
        installed = {"pkg": {"pkg/LICENSE": "a"}}
        with self.assertRaisesRegex(licenses.MissingLicense, "absent is not installed"):
            self.python(installed, "pkg==1", "absent==1")
        with self.assertRaisesRegex(SystemExit, "pkg 1 is installed, not pkg==2"):
            self.python(installed, "pkg==2")
        with self.assertRaisesRegex(SystemExit, "macholib 1 is installed"):
            self.python({"macholib": {}}, "macholib==2")

    def test_python_requirements(self):
        installed = {"pkg": {"pkg/LICENSE": "a"}, "mac": {"mac/LICENSE": "b"}}
        listed = self.python(
            installed | {"macholib": {}},
            "mac==1 ; sys_platform == 'darwin' \\",
            "    --hash=sha256:0a \\",
            "    --hash=sha256:0b",
            "    # via pkg",
            "macholib==1",
            "pkg==1 \\",
            "    --hash=sha256:0c",
            "windows==1 ; sys_platform == 'win32'",
        )
        self.assertEqual([name for name, _ in listed], ["mac", "pkg"])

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
            mock.patch.multiple(sane_source, SANE=sane, BASE=base),
            mock.patch.object(
                licenses, "copy_python_licenses", return_value=[("pkg", "MIT")]
            ),
        ):
            licenses.main(out, [program], {"Other": other}, self.tmp)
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
                f"\n{base}, which",
                "Independent JPEG Group",
                "https://github.com/lxml/lxml/tree/lxml-",
            ):
                self.assertIn(line, notice)
            (prefix / "Cellar/direct/1/LICENSE").unlink()
            with self.assertRaisesRegex(
                licenses.MissingLicense, "no license for Homebrew direct"
            ):
                licenses.main(out, [program], {}, self.tmp)


HEADER = """# Copyright 2001 A. Author
#

# Redistribution and use in source and binary forms are permitted."""


class SourceNoticesTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name)
        self.site = self.tmp / "site"

    def notices(self, text):
        return source_notices.notices(write(self.tmp / "module.py", text))

    def collect(self, *names):
        return source_notices.collect(set(names), [self.tmp / "none", self.site])

    def test_a_notice_is_kept_whole(self):
        joined = HEADER.replace("\n\n", "\n")
        self.assertEqual(self.notices(f"{HEADER}\n\nimport os\n"), [joined])
        self.assertEqual(self.notices(f"import os\n{HEADER}"), [joined])
        for text in (
            '"Copyright 2001 A. "\n    "THE SOFTWARE IS PROVIDED AS IS"',
            'f"Copyright 2001 {author}. Rights reserved."',
        ):
            with self.subTest(text):
                self.assertEqual(self.notices(f"x = ({text})\n"), [text])

    def test_what_is_a_notice(self):
        for text in (
            "# (c) 2001 A. Author",
            "# (c) A. Author 2001",
            "# © 2001 A. Author",
            "# copyrighted by A. Author",
            "# Rights reserved.",
            "# SPDX-FileCopyrightText: 2001 A. Author",
            "# Permission is hereby granted, free of charge",
            "# Redistribution and use in source and binary forms",
            "# Licensed under the Apache License",
            "# from B, under the 3-clause BSD",
            '"""Sort.\n\nCopyright A. Author, New BSD License\n"""',
            "def f():\n    # adapted from B, BSD license\n    pass",
        ):
            with self.subTest(text):
                self.assertEqual(len(self.notices(text)), 1)
        self.assertEqual(
            self.notices('# sort (c)\nx = "NSHumanReadableCopyright"  # y'), []
        )

    def test_the_source_encoding(self):
        file = self.tmp / "old.py"
        file.write_bytes(
            "# coding: latin-1\n# Copyright 2001 André\n".encode("latin-1")
        )
        self.assertIn("André", source_notices.notices(file)[0])

    def test_collect(self):
        write(self.site / "pkg/__init__.py", HEADER)
        write(self.site / "pkg/part.py", f"{HEADER}\nimport os\n# Copyright 2002 B\n")
        write(self.site / "other.py", "import os\n")
        found = self.collect("pkg.part", "pkg", "other", "openscansnap.pages", "entry")
        self.assertEqual(
            found,
            {
                HEADER.replace("\n\n", "\n"): ["pkg", "pkg.part"],
                "# Copyright 2002 B": ["pkg.part"],
            },
        )
        with self.assertRaisesRegex(licenses.MissingLicense, "no source of gone"):
            self.collect("gone")

    def test_the_folders_of_the_source(self):
        hooks = self.site / "PyInstaller/hooks/rthooks"
        write(self.tmp / "lib/a.py", "# Copyright 2001 A")
        write(self.site / "b.py", "# Copyright 2002 B")
        write(hooks / "hook.py", "# Copyright 2003 C")
        paths = {"stdlib": self.tmp / "lib", "purelib": self.site}
        with (
            mock.patch.object(source_notices, "modules", lambda _: {"a", "b"}),
            mock.patch.object(source_notices, "starters", lambda _: {"hook"}),
            mock.patch.object(source_notices.sysconfig, "get_paths", lambda: paths),
        ):
            found = source_notices.in_app(self.tmp / "A.app")
        self.assertEqual(sorted(found.values()), [["a"], ["b"], ["hook"]])

    def test_a_missing_notice(self):
        app = self.tmp / "A.app"
        write(self.site / "a.py", HEADER)
        write(self.site / "b.py", "# Copyright 2002 B. Author")
        found = self.collect("a", "b")
        both = ["no license notice of a", "no license notice of b"]
        self.assertEqual(source_notices.missing(app, found), both)
        (app / licenses.LICENSES).mkdir(parents=True)
        source_notices.write(app, self.collect("a"))
        self.assertEqual(source_notices.missing(app, found), both[1:])
        source_notices.write(app, found)
        self.assertEqual(source_notices.missing(app, found), [])

    @unittest.skipUnless(find_spec("PyInstaller"), "needs PyInstaller")
    def test_the_modules_of_an_app(self):
        from PyInstaller.archive.writers import CArchiveWriter, ZlibArchiveWriter

        app = self.tmp / "A.app"
        for folder in ("MacOS", "Resources"):
            (app / "Contents" / folder).mkdir(parents=True)
        code = compile("", "x", "exec")
        sources = {
            "pkg": str(write(self.site / "pkg/__init__.py", "")),
            "pkg.part": str(write(self.site / "pkg/part.py", "")),
            "space": "-",  # PyInstaller's mark of a namespace package
        }
        pyz = self.tmp / "PYZ.pyz"
        ZlibArchiveWriter(
            str(pyz),
            [(name, path, "PYMODULE") for name, path in sources.items()],
            dict.fromkeys(sources, code),
        )
        hook = str(write(self.site / "pyi_rth_x.py", ""))
        CArchiveWriter(
            str(app / "Contents/MacOS/A"),
            [
                ("PYZ.pyz", str(pyz), False, "z"),
                ("pyimod_x", py_compile.compile(hook), True, "m"),
                ("pyi_rth_x", hook, True, "s"),
            ],
            "libpython",
        )
        library = app / "Contents/Resources/base_library.zip"
        with zipfile.ZipFile(library, "w") as archive:
            archive.writestr("re/__init__.pyc", "")
            archive.writestr("re/_parser.pyc", "")
        self.assertEqual(
            source_notices.modules(app), {"pkg", "pkg.part", "re", "re._parser"}
        )
        self.assertEqual(source_notices.starters(app), {"pyimod_x", "pyi_rth_x"})


class NativeNoticesTest(unittest.TestCase):
    def test_comments(self):
        code = 'x = "/* no */ // no"; /* a\n b */\n//**** c\n  // d\ny(); \'"\'; // e\n'
        self.assertEqual(
            list(native_notices.comments(code, ".c")),
            ["/* a\n b */", "//**** c\n  // d", "// e"],
        )
        self.assertEqual(
            list(native_notices.comments("c = 1\n# a\n#\n# b\nx = 2\n", ".pyx")),
            ["# a\n#\n# b\n"],
        )
        self.assertEqual(
            list(native_notices.comments('"""\na\n"""\nx = "b"\n', ".pyx")),
            ['"""\na\n"""'],
        )
        self.assertEqual(
            list(native_notices.comments("# a\nprint 1;\n// b\n", ".pl")),
            ["# a\n", "// b\n"],
        )
        self.assertEqual(
            list(native_notices.comments("*  a\nC  b\n      CALL X\n", ".f")),
            ["*  a\nC  b\n"],
        )

    def test_notices_of_an_archive(self):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / "a.tar.gz"
            repeated = "top/lapack-netlib/LAPACKE"
            with tarfile.open(file, "w:gz") as archive:
                for name, text in {
                    "top/src/a.c": "/* Copyright 2001 A */ int a; /* sum */",
                    "top/src/g.S": "/* Copyright 2001 G */",
                    "top/src/h.pyx.in": "# Copyright 2001 H",
                    "top/src/i.h": "/* Copyright 2001 Í\0 */",
                    f"{repeated}/src/j.c": "/* Copyright 2001 J */",
                    f"{repeated}/LICENSE": "Copyright 2001 K",
                    "top/src/b.c": "/* Copyright 2001 A  */",
                    "top/tests/c.c": "/* Copyright 2001 C */",
                    "top/other/d.c": "/* Copyright 2001 D */",
                    "top/NOTICE.md": "Made by E, licensed to all\n",
                    "top/README": "Copyright 2001 F",
                }.items():
                    member = tarfile.TarInfo(name)
                    data = text.encode("latin-1")
                    member.size = len(data)
                    archive.addfile(member, io.BytesIO(data))
            a, d = "/* Copyright 2001 A */", "/* Copyright 2001 D */"
            notice = "Made by E, licensed to all"
            found = native_notices.notices(file)
            others = {"/* Copyright 2001 G */", "# Copyright 2001 H"}
            others |= {"/* Copyright 2001 Í */", "Copyright 2001 K"}
            self.assertEqual(found, {a, "/* Copyright 2001 A  */", d, notice} | others)
            self.assertEqual(native_notices.notices(file, ("other",)), {d})

    def test_sources(self):
        recipes = {
            "c": "url: https://example.com/c-1.tar.xz",
            "libzlib": "- http://zlib.net/z-1.tar.gz\n- https://example.com/z-1.tar.gz",
            "old": "url: http://example.com/old-1.tar.gz",
            "llvm": "url: https://example.com/tags/llvmorg-1.2.3.zip",
            "scipy": "url: https://example.com/s.tgz\n"
            "url: https://example.com/pythran-0.19.0-pyh_0.conda",
            "pikepdf": "url: https://example.com/p.tgz\n"
            "url: https://example.com/nanobind-3.1.0-pyh_0.conda",
        }
        with tempfile.TemporaryDirectory() as folder:
            records = []
            for name, recipe in recipes.items():
                file = "rendered_recipe.yaml" if name == "c" else "meta.yaml"
                write(Path(folder) / name / "info/recipe" / file, recipe)
                package = str(Path(folder) / name)
                record = {"name": name, "version": "1"}
                records.append(record | {"extracted_package_dir": package})
            with (
                mock.patch.multiple(
                    conda_licenses,
                    carried=lambda *_: records,
                    native_only=lambda records, _: records,
                    wheels=lambda *_: ["lxml", "scikit-image", "wheel"],
                    sparkle_version=lambda _: "3",
                ),
                mock.patch.multiple(
                    native_notices,
                    version=lambda _: "2",
                    read_json=lambda url: {"sha": f"commit-of-{url[-6:]}"},
                    sdist=lambda name, number: f"{name}-{number}",
                    lxml_sources=lambda: [
                        "https://x.org/tree/1",
                        "https://x.org/x.tar.xz",
                    ],
                ),
            ):
                found = {name: urls for name, _, urls in native_notices.sources(1, 2)}
                write(Path(folder) / "c/info/recipe/meta.yaml", "no address")
                with self.assertRaisesRegex(licenses.MissingLicense, "no source"):
                    list(native_notices.sources(1, 2))
        pythran = "https://github.com/serge-sans-paille/pythran/archive/0.19.0.tar.gz"
        self.assertEqual(
            found,
            {
                "c": ["https://example.com/c-1.tar.xz"],
                "libzlib": ["https://example.com/z-1.tar.gz"],
                "old": ["https://example.com/old-1.tar.gz"],
                "llvm": ["https://example.com/tags/llvmorg-1.2.3.tar.gz"],
                "scipy": ["https://example.com/s.tgz", pythran],
                "scikit-image": ["scikit-image-2", pythran],
                "pikepdf": [
                    "https://example.com/p.tgz",
                    "https://github.com/wjakob/nanobind/archive/v3.1.0.tar.gz",
                    "https://github.com/Tessil/robin-map/archive/commit-of-v3.1.0.tar.gz",
                ],
                "lxml": ["lxml-2", "https://x.org/x.tar.xz"],
                "wheel": ["wheel-2"],
                "sparkle": [native_notices.SPARKLE.format("3")],
            },
        )

    def test_write(self):
        def notices(archive, folders):
            return {f"{archive} {folders}"} if folders else set()

        with (
            tempfile.TemporaryDirectory() as folder,
            mock.patch.object(native_notices, "notices", notices),
        ):
            out = Path(folder)
            native_notices.write(out, "libgcc", "1", {"https://x.org/g": "g"})
            text = (out / "libgcc-1.txt").read_text()
            self.assertIn("https://x.org/g\n", text)
            self.assertIn("g ('libgcc',)\n", text)
            with self.assertRaisesRegex(licenses.MissingLicense, "source of a 1"):
                native_notices.write(out, "a", "1", {"https://x.org/a": "a"})
            self.assertEqual([file.name for file in out.iterdir()], ["libgcc-1.txt"])
