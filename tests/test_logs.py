"""Log rotation: a large log is moved aside and the oldest one deleted."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from openscansnap import logs


class RotateTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.path = self.folder / "app.log"

    def contents(self) -> dict[str, str]:
        return {p.name: p.read_text() for p in sorted(self.folder.iterdir())}

    def test_a_large_log_moves_aside_and_the_oldest_goes(self):
        for number in range(1, logs.KEPT + 1):
            logs.older(self.path, number).write_text(f"old {number}")
        self.path.write_text("now")
        with mock.patch.object(logs, "MAX_BYTES", 3):
            logs.rotate(self.path)
        self.assertEqual(
            self.contents(),
            {"app.log.1": "now", "app.log.2": "old 1", "app.log.3": "old 2"},
        )

    def test_a_small_or_missing_log_stays(self):
        logs.rotate(self.path)
        self.path.write_text("now")
        logs.rotate(self.path)
        self.assertEqual(self.contents(), {"app.log": "now"})


if __name__ == "__main__":
    unittest.main()
