from pathlib import Path
import os
import subprocess
import sys


def run(*args, cwd: Path):
    return subprocess.run(["nod", *args], cwd=cwd, text=True, capture_output=True)


def test_basic_workflow(tmp_path):
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
    assert run("init", cwd=tmp_path).returncode == 0
    assert run("module", "add", "Backend", cwd=tmp_path).returncode == 0
    assert run("cycle", "add", "Sprint 1", cwd=tmp_path).returncode == 0
    assert run("task", "add", "Implement authentication", cwd=tmp_path).returncode == 0
    assert run("task", "set", "NOD-1", "--append", "Use JWT.", cwd=tmp_path).returncode == 0
    assert (tmp_path / ".nod" / "nod.db").exists()


def test_the_cli_tests_run_this_checkout_whatever_nod_is_first_on_path(tmp_path):
    """A plain pytest run, with another nod first on PATH (a pipx install, say), still shells out to this
    checkout's nod: the workflow above, run again with an impostor in front, passes."""
    impostor = tmp_path / "bin" / "nod"
    impostor.parent.mkdir()
    impostor.write_text("#!/bin/sh\necho 'not this checkout' >&2\nexit 97\n")
    impostor.chmod(0o755)
    nested = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", f"--basetemp={tmp_path / 'nested'}",
         f"{__file__}::test_basic_workflow"],
        env={**os.environ, "PATH": f"{impostor.parent}{os.pathsep}{os.environ['PATH']}"},
        text=True, capture_output=True,
    )
    assert nested.returncode == 0, nested.stdout + nested.stderr
