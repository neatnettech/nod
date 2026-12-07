from pathlib import Path
from uuid import uuid4
import json
import sqlite3
import subprocess

import pytest
import typer
from sqlalchemy.exc import OperationalError

from nod.application.services import Services
from nod.cli.app import require_project
from nod.domain.models import Project
from nod.infrastructure.database import create_schema, create_session_factory, db_path
from nod.infrastructure.repositories import ProjectRepository
from nod.mcp.server import service
from test_runs_spec_export import error


def run(*args, cwd: Path):
    return subprocess.run(["nod", *args], cwd=cwd, text=True, capture_output=True)


def git(*args, cwd: Path):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def test_worktree_and_subdirectory_share_the_main_checkout_db(tmp_path):
    main, wt = tmp_path / "main", tmp_path / "wt"
    main.mkdir()
    git("init", cwd=main)
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "--allow-empty", "-m", "init", cwd=main)
    git("worktree", "add", str(wt), cwd=main)
    sub = main / "sub"
    sub.mkdir()
    db = main / ".nod" / "nod.db"
    assert db_path(wt) == db_path(sub) == db_path(main) == db

    init = run("init", cwd=wt)
    assert init.returncode == 0, init.stderr
    assert str(db) in init.stdout.replace("\n", "")
    assert json.loads(run("export", cwd=wt).stdout)["projects"][0]["name"] == "main", "the main checkout names it"
    assert run("task", "add", "From worktree", cwd=wt).returncode == 0
    assert run("task", "add", "From subdirectory", cwd=sub).returncode == 0
    for cwd in (main, wt, sub):
        board = run("board", "--json", cwd=cwd)
        assert board.returncode == 0, board.stderr
        assert [x["title"] for x in json.loads(board.stdout)["todo"]] == ["From worktree", "From subdirectory"]
    assert db.exists()
    assert not (wt / ".nod").exists()
    assert not (sub / ".nod").exists()


def test_read_before_init_fails_and_creates_nothing(tmp_path, monkeypatch):
    git("init", cwd=tmp_path)
    board = run("board", cwd=tmp_path)
    assert board.returncode != 0
    assert "not initialized" in board.stderr
    monkeypatch.chdir(tmp_path)
    with pytest.raises(RuntimeError, match="not initialized"):
        service()
    assert not (tmp_path / ".nod").exists()


def test_nod_db_redirects_init_and_reads(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    git("init", cwd=repo)
    db = tmp_path / "elsewhere" / "plan.db"
    monkeypatch.setenv("NOD_DB", str(db))
    assert run("init", cwd=repo).returncode == 0
    assert run("task", "add", "Redirected", cwd=repo).returncode == 0
    board = run("board", "--json", cwd=repo)
    assert board.returncode == 0, board.stderr
    assert json.loads(board.stdout)["todo"][0]["title"] == "Redirected"
    assert db.exists()
    assert not (repo / ".nod").exists()


def test_init_under_nod_db_names_the_project_after_the_main_checkout(tmp_path, monkeypatch):
    """Not after the folders around the database file, nor the worktree init runs in; --name still wins."""
    main, wt = tmp_path / "main", tmp_path / "wt"
    main.mkdir()
    git("init", cwd=main)
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "--allow-empty", "-m", "init", cwd=main)
    git("worktree", "add", str(wt), cwd=main)
    for db, args, name in (("a.db", (), "main"), ("b.db", ("--name", "Kiosk"), "Kiosk")):
        monkeypatch.setenv("NOD_DB", str(tmp_path / "plans" / "nod" / db))  # plans: the file's grandparent
        assert run("init", *args, cwd=wt).returncode == 0
        assert json.loads(run("export", cwd=wt).stdout)["projects"][0]["name"] == name


def test_create_task_recovers_from_a_stale_sequence(tmp_path, monkeypatch):
    db = tmp_path / ".nod" / "nod.db"
    create_schema(db)
    session = create_session_factory(db)()
    project = Project(uuid4(), "NOD", "demo")
    ProjectRepository(session).add(project)
    session.commit()
    services = Services(session, project)
    services.create_task("First")

    real = services.items.next_sequence
    calls = []

    def stale_once(project_id):
        calls.append(project_id)
        return 1 if len(calls) == 1 else real(project_id)  # 1 is taken, as if a concurrent writer won the race

    monkeypatch.setattr(services.items, "next_sequence", stale_once)
    assert services.create_task("Second").identifier == "NOD-2"
    assert len(calls) == 2
    assert [x.identifier for x in services.items.list(project.id)] == ["NOD-1", "NOD-2"]
    session.close()


def test_a_corrupt_database_says_why_not_that_nod_is_not_initialized(tmp_path, monkeypatch):
    """Only a missing file is not initialized: one nod cannot read exits 2 with SQLite's reason, logged as an error."""
    git("init", cwd=tmp_path)
    assert run("init", cwd=tmp_path).returncode == 0
    db = db_path(tmp_path)
    db.write_bytes(b"<<<<<<< ours\n" * 400)  # a merge conflict in a committed nod.db, say
    for args in (("board",), ("task", "add", "Lost"), ("run", "find", "--session", "s-1")):
        result = run(*args, cwd=tmp_path)
        assert (result.returncode, result.stdout) == (2, ""), args  # run find: 1 would mean an unknown session
        assert error(result) == f"Cannot read {db}: file is not a database", args
    logged = [json.loads(line) for path in sorted((db.parent / "log").glob("*.jsonl")) for line in path.read_text().splitlines()]
    assert [(x["command"][1], x["result"]) for x in logged[1:]] == [("board", "error"), ("task", "error"), ("run", "error")]
    monkeypatch.chdir(tmp_path)
    with pytest.raises(RuntimeError) as raised:
        service()
    assert str(raised.value) == f"Cannot read {db}: file is not a database"


def test_a_locked_database_says_it_is_locked(tmp_path, monkeypatch, capsys):
    """SQLite gives up on a lock after the busy timeout, 10 s, so the lock is raised where a real one surfaces:
    opening the database."""
    git("init", cwd=tmp_path)
    assert run("init", cwd=tmp_path).returncode == 0
    monkeypatch.chdir(tmp_path)

    def locked(db):
        raise OperationalError("PRAGMA journal_mode=WAL", {}, sqlite3.OperationalError("database is locked"))

    monkeypatch.setattr("nod.cli.app.create_session_factory", locked)
    monkeypatch.setattr("nod.mcp.server.create_session_factory", locked)
    monkeypatch.setattr("nod.cli.app._run", {})  # what this command tells the journal stays with this test
    with pytest.raises(typer.Exit) as exited:
        require_project()
    assert exited.value.exit_code == 2
    assert capsys.readouterr().err == f"Cannot read {db_path()}: database is locked\n"
    with pytest.raises(RuntimeError) as raised:
        service()
    assert str(raised.value) == f"Cannot read {db_path()}: database is locked"
