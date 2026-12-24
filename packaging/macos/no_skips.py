"""A pytest plugin for a release (-p no_skips): a skipped test fails the run,
because it checked nothing."""

skipped = {}  # why, by the name of the test


def pytest_runtest_logreport(report) -> None:
    if report.skipped:
        skipped[report.nodeid] = report.longrepr[2]


def pytest_collectreport(report) -> None:
    if report.skipped:
        skipped[report.nodeid] = report.longrepr[2]


def pytest_sessionfinish(session) -> None:
    if skipped and not hasattr(session.config, "workerinput"):
        session.exitstatus = 1


def pytest_terminal_summary(terminalreporter) -> None:
    if skipped:
        terminalreporter.section("skipped, which a release does not allow")
        for name, reason in sorted(skipped.items()):
            terminalreporter.line(f"{name}: {reason}")
