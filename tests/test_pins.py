"""uv.lock alone decides the versions of the Python packages."""

import re
import subprocess
import sysconfig
import tomllib
import unittest
from collections import Counter
from importlib.metadata import distributions
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

from openscansnap import __version__

ROOT = Path(__file__).resolve().parent.parent
CONDA_LOCK = ROOT / "packaging/macos/ventura/conda-osx-arm64.lock"
# The end of a package's address there: /NAME-VERSION-BUILD.conda#SHA256
CONDA_PACKAGE = re.compile(
    r"/([^/]+)-([^/-]+)-([^/-]+)\.(?:conda|tar\.bz2)#[0-9a-f]{64}$"
)
# Conda builds for Python (py313h…, pyhd8…) that the app does not get from PyPI
ONLY_CONDA = {"icu", "munkres", "pip"}
# A package with its version or hash, as pip reads them from a list
PINNED = r"^[A-Za-z0-9._-]+(\[[^]]*\])? *==|--hash[= ]sha256:[0-9a-f]{64}"


def toml(name: str) -> dict:
    return tomllib.loads((ROOT / name).read_text())


# The oldest macOS of the released app, in the script that makes it
OLDEST = re.compile(r"^export MACOSX_DEPLOYMENT_TARGET=(\d+)\.0\b", re.MULTILINE)


class PinsTest(unittest.TestCase):
    def setUp(self):
        self.packages = toml("uv.lock")["package"]
        self.pinned = {p["name"]: p["version"] for p in self.packages}

    def assert_pinned(self, found: dict[str, str], fix: str):
        """uv.lock has each package in found, at its version."""
        self.assertIn("numpy", found)
        wrong = [
            f"{name} {version}, in uv.lock {self.pinned.get(name)}"
            for name, version in found.items()
            if version != self.pinned.get(name)
        ]
        self.assertEqual(wrong, [], fix)

    def test_one_version_of_the_app(self):
        """pyproject.toml needs it for uv, and the app cannot read it there."""
        self.assertEqual(toml("pyproject.toml")["project"]["version"], __version__)
        self.assertEqual(self.pinned["open-scansnap"], __version__)

    def test_the_oldest_macos(self):
        script = (ROOT / "scripts/release-macos.sh").read_text()
        readme = (ROOT / "README.md").read_text()
        self.assertIn(f"macOS {OLDEST.search(script)[1]} or later", readme)

    def test_one_version_each(self):
        names = Counter(package["name"] for package in self.packages)
        self.assertEqual([name for name, times in names.items() if times > 1], [])

    def test_no_versions_in_pyproject(self):
        project = toml("pyproject.toml")
        named = project["project"]["dependencies"] + [
            entry
            for group in project["dependency-groups"].values()
            for entry in group
            if isinstance(entry, str)  # not {include-group = …}
        ]
        versions = [name for name in named if Requirement(name).specifier]
        self.assertEqual(versions, [], "add packages with: uv add --raw")

    def test_the_macos_13_build(self):
        lines = CONDA_LOCK.read_text().split("@EXPLICIT\n")[1].splitlines()
        matches = [CONDA_PACKAGE.search(line) for line in lines]
        self.assertNotIn(None, matches)
        found = {
            canonicalize_name(name): version
            for name, version, build in (match.groups() for match in matches)
            if build.startswith("py") and name not in ONLY_CONDA
        }
        self.assert_pinned(found, f"change {CONDA_LOCK.name}: see docs/DEVELOPMENT.md")

    def test_the_environment_of_the_tests(self):
        installed = distributions(path=[sysconfig.get_path("purelib")])
        found = {canonicalize_name(p.name): p.version for p in installed}
        found.pop("pip", None)  # venv's, not a dependency
        self.assert_pinned(found, "run: uv sync")

    def test_no_other_list(self):
        """No other file lists packages with their versions or hashes. Also run
        on an exported commit, which is no Git repository."""
        found = subprocess.run(
            ["git", "grep", "--no-index", "--exclude-standard", "-lE", "-e", PINNED],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,  # 1: nothing found
        )
        self.assertEqual(found.stdout, "", "get the list from requirements.sh")
        self.assertEqual(found.returncode, 1, found.stderr)
