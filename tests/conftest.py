"""How pytest runs these tests: many at once (pyproject.toml), except those of
the fake scanner."""

import pytest
from hypothesis import settings

# Tests write files, so a busy machine can exceed the default deadline.
settings.register_profile(
    "tests", max_examples=50, stateful_step_count=10, deadline=None
)
settings.load_profile("tests")


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Keep the tests of modules that use the fake scanner on one worker: it
    listens on the iX500's own ports, which SANE's backend cannot change."""
    for item in items:
        if hasattr(item.module, "fake_ix500"):
            item.add_marker(pytest.mark.xdist_group("fake_ix500"))
