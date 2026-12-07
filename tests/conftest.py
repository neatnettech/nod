import pytest


@pytest.fixture(autouse=True)
def _no_nod_env(monkeypatch):
    """Every test (and every nod it shells out to) ignores a developer's NOD_DB, NOD_ACTOR and NOD_LOG_READS
    unless the test sets one."""
    for name in ("NOD_DB", "NOD_ACTOR", "NOD_LOG_READS"):
        monkeypatch.delenv(name, raising=False)
