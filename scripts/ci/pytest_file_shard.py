"""Run one file-based shard of the test suite selected by pytest."""

from collections import Counter

import pytest


def pytest_addoption(parser):
    parser.addoption("--file-shard", help="One-based pytest file shard, INDEX/TOTAL")


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_collection_modifyitems(config, items):
    # Let pytest apply -k and all other selection hooks first.
    yield
    spec = config.getoption("--file-shard")
    try:
        index, total = map(int, (spec or "").split("/"))
    except ValueError as exc:
        raise pytest.UsageError("--file-shard must be INDEX/TOTAL") from exc
    if not 1 <= index <= total:
        raise pytest.UsageError("--file-shard requires 1 <= INDEX <= TOTAL")

    counts = Counter(item.path.relative_to(config.rootpath).as_posix() for item in items)
    loads = [0] * total
    assignments = {}
    # Spread large files first, using path and shard index as stable tie breakers.
    for path in sorted(counts, key=lambda path: (-counts[path], path)):
        shard = loads.index(min(loads))
        assignments[path] = shard + 1
        loads[shard] += counts[path]

    selected, deselected = [], []
    for item in items:
        path = item.path.relative_to(config.rootpath).as_posix()
        (selected if assignments[path] == index else deselected).append(item)
    if not selected:
        raise pytest.UsageError(f"Empty pytest file shard {spec}")
    items[:] = selected
    config.hook.pytest_deselected(items=deselected)
    reporter = config.pluginmanager.get_plugin("terminalreporter")
    if reporter is not None:
        reporter.write_line(f"PYTEST_FILE_SHARD={spec} selected={len(selected)} suite={sum(loads)}")
