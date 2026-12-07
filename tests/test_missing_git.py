"""nod finds its database through git: without git on PATH it says so, unless NOD_DB names the database."""
import os
import shutil
import subprocess

import pytest

from nod.domain.errors import GitError
from nod.mcp.server import service
from test_llm_pointers import repo
from test_runs_spec_export import error


def test_without_git_every_command_says_nod_needs_git(tmp_path, monkeypatch):
    root = repo(tmp_path)  # made with git
    nod = shutil.which("nod")  # by its path: the PATH below holds nothing, git included
    no_git = {**os.environ, "PATH": str(tmp_path / "empty")}

    def bare(*args, **env):
        return subprocess.run([nod, *args], cwd=root, env=no_git | env, text=True, capture_output=True)

    for args in (("board",), ("task", "add", "Lost"), ("log",), ("init",), ("run", "find", "--session", "s-1")):
        result = bare(*args)
        assert (result.returncode, "Traceback" in result.stderr) == (2, False), (args, result.stderr)
        assert "git is not on PATH" in error(result), args

    db = str(root / ".nod" / "nod.db")
    assert bare("task", "add", "Found by NOD_DB", NOD_DB=db).returncode == 0, "named by NOD_DB, it needs no git"
    assert "git is not on PATH" in error(bare("init", NOD_DB=db)), "init checks the repository with git"

    monkeypatch.setenv("PATH", no_git["PATH"])
    monkeypatch.chdir(root)
    with pytest.raises(GitError, match="git is not on PATH"):
        service()
