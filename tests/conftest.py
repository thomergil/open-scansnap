"""How pytest runs these tests: many at once (pyproject.toml), except those of
the fake scanner."""

import pytest


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Keep the tests of modules that use the fake scanner on one worker: it
    listens on the iX500's own ports, which SANE's backend cannot change."""
    for item in items:
        if hasattr(item.module, "fake_ix500"):
            item.add_marker(pytest.mark.xdist_group("fake_ix500"))
