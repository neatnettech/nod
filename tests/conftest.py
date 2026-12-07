import os
import sysconfig

import pytest


@pytest.fixture(autouse=True)
def _no_nod_env(monkeypatch):
    """Every test (and every nod it shells out to) ignores a developer's NOD_DB, NOD_ACTOR and NOD_LOG_READS
    unless the test sets one."""
    for name in ("NOD_DB", "NOD_ACTOR", "NOD_LOG_READS"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _this_checkouts_nod(monkeypatch):
    """The nod the tests shell out to is the one installed with the Python running pytest (this checkout, under
    uv run or pip install -e), never whichever nod comes first on the caller's PATH, such as a pipx install."""
    monkeypatch.setenv("PATH", os.pathsep.join([sysconfig.get_path("scripts"), os.environ.get("PATH", os.defpath)]))
