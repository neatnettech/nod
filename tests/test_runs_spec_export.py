"""Agent runs per item, spec refs, one member per name (migration 7), and export and import of a whole database."""
import json
import os
import re
import shutil
import sqlite3
import subprocess
from pathlib import Path
from uuid import uuid4

import pytest

from nod.application.services import Services
from nod.infrastructure.database import MIGRATIONS, create_schema, create_session_factory
from test_actors_activity import events, names, nod, project, show
from test_llm_pointers import repo, run

REHEARSAL = os.environ.get("NOD_REHEARSAL_DB")
ANSI = re.compile(r"\x1b\[[0-9;]*m")  # rich colours its error box where it sees CI (GITHUB_ACTIONS)


def error(result) -> str:
    """The message of a refused command, out of its box and colours, unwrapped."""
    return " ".join(ANSI.sub("", result.stderr).replace("│", " ").split())


def git_init(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init"], cwd=path, check=True, capture_output=True)
    return path


def test_a_run_added_is_found_by_its_session(tmp_path):
    root = repo(tmp_path)
    nod(root, "task", "add", "Kiosk")
    nod(root, "run", "add", "NOD-1", "--role", "backend", "--session", "s-1", "--name", "NOD-1 backend", "--as", "lead")
    found = json.loads(nod(root, "run", "find", "--session", "s-1", "--json"))
    assert found["started_at"].endswith("+00:00")
    assert {k: v for k, v in found.items() if k != "started_at"} == {
        "item": "NOD-1", "role": "backend", "session": "s-1", "name": "NOD-1 backend", "status": "running",
        "ended_at": None, "summary": None,
    }
    assert nod(root, "run", "find", "--session", "s-1").strip() == "NOD-1 backend: running (session s-1)"
    for cwd in (root, git_init(tmp_path / "no-nod-here")):  # an unknown session, and a repository without nod
        unknown = run("run", "find", "--session", "s-9", cwd=cwd)
        assert (unknown.returncode, unknown.stdout) == (1, ""), "a hook tests the exit code, nothing to parse"


def test_runs_move_stamp_their_end_and_log_on_the_item(tmp_path):
    root = repo(tmp_path)
    nod(root, "task", "add", "Kiosk")
    nod(root, "task", "add", "Other")
    nod(root, "run", "add", "NOD-1", "--role", "backend", "--session", "s-1", "--as", "lead")
    nod(root, "run", "add", "NOD-1", "--role", "backend", "--session", "s-2")  # several runs of one role are normal
    nod(root, "run", "add", "nod-1", "--role", "test", "--session", "s-3", "--name", "NOD-1 test")
    nod(root, "run", "set", "s-1", "--status", "idle", "--as", "builder")
    assert json.loads(nod(root, "run", "find", "--session", "s-1", "--json"))["ended_at"] is None, "idle has not ended"
    nod(root, "run", "set", "s-1", "--status", "done", "--summary", "Built it", "--as", "builder")
    nod(root, "run", "set", "s-1", "--status", "done", "--summary", "Built it")  # nothing changes, nothing logged
    nod(root, "run", "set", "s-3", "--status", "failed")
    for args in (("s-9", "--status", "done"), ("s-2", "--status", "finished")):
        assert run("run", "set", *args, cwd=root).returncode != 0, args

    done = json.loads(nod(root, "run", "find", "--session", "s-1", "--json"))
    assert (done["status"], done["summary"]) == ("done", "Built it")
    assert done["ended_at"].endswith("+00:00") and done["ended_at"] >= done["started_at"]
    assert [r["session"] for r in json.loads(nod(root, "run", "list", "--status", "running", "--json"))] == ["s-2"]

    # a known session reopens its run: running again, the end cleared, the start kept
    nod(root, "run", "add", "NOD-1", "--role", "backend", "--session", "s-1", "--as", "lead")
    reopened = json.loads(nod(root, "run", "find", "--session", "s-1", "--json"))
    assert (reopened["status"], reopened["ended_at"], reopened["started_at"]) == ("running", None, done["started_at"])
    for args in (("NOD-2", "--role", "backend"), ("NOD-1", "--role", "review")):
        refused = run("run", "add", *args, "--session", "s-1", cwd=root)
        assert refused.returncode != 0 and "s-1 is the backend run of NOD-1" in error(refused), args

    data = show(root, "NOD-1")
    assert [(r["session"], r["role"], r["status"]) for r in data["runs"]] == [
        ("s-1", "backend", "running"), ("s-2", "backend", "running"), ("s-3", "test", "failed"),
    ], "oldest first"
    assert events(data)[2:] == [
        ("run_added", "lead", {"role": "backend", "session": "s-1", "name": None}),
        ("run_added", None, {"role": "backend", "session": "s-2", "name": None}),
        ("run_added", None, {"role": "test", "session": "s-3", "name": "NOD-1 test"}),
        ("run_status", "builder", {"session": "s-1", "from": "running", "to": "idle"}),
        ("run_status", "builder", {"session": "s-1", "from": "idle", "to": "done"}),
        ("run_summary", "builder", {"session": "s-1", "summary": "Built it"}),
        ("run_status", None, {"session": "s-3", "from": "running", "to": "failed"}),
        ("run_status", "lead", {"session": "s-1", "from": "done", "to": "running"}),
    ]
    assert show(root, "NOD-2")["runs"] == [] and json.loads(nod(root, "run", "list", "--item", "NOD-2", "--json")) == []
    assert "s-1: done → running" in nod(root, "task", "show", "NOD-1")
    assert "failed" in nod(root, "run", "list")


def test_spec_refs_are_set_filtered_and_unique(tmp_path):
    root = repo(tmp_path)
    assert json.loads(nod(root, "task", "add", "PIN", "--spec", "KIOSK-4", "--json"))["spec_ref"] == "KIOSK-4"
    nod(root, "task", "add", "Other")
    nod(root, "task", "add", "Third", "--spec", "")  # empty is none
    for args in (("task", "add", "Again", "--spec", "KIOSK-4"), ("task", "set", "NOD-2", "--spec", "KIOSK-4")):
        refused = run(*args, cwd=root)
        assert refused.returncode != 0 and "KIOSK-4 is already the spec of NOD-1" in error(refused), args
    nod(root, "task", "set", "NOD-2", "--spec", " KIOSK-5 ", "--as", "lead")
    nod(root, "task", "set", "NOD-1", "--spec", "KIOSK-4")  # its own ref again: no conflict, nothing logged
    nod(root, "task", "set", "NOD-3", "--spec", "")  # none to none: nothing logged

    def listed(*args):
        return [(r["identifier"], r["spec_ref"]) for r in json.loads(nod(root, "task", "list", "--json", *args))]

    assert listed() == [("NOD-1", "KIOSK-4"), ("NOD-2", "KIOSK-5"), ("NOD-3", None)]
    assert listed("--spec", "KIOSK-5") == [("NOD-2", "KIOSK-5")] and listed("--spec", "KIOSK-9") == []
    assert events(show(root, "NOD-2"))[2:] == [("spec", "lead", {"from": None, "to": "KIOSK-5"})]
    assert events(show(root, "NOD-1"))[2:] == [] and events(show(root, "NOD-3"))[2:] == []
    nod(root, "task", "set", "NOD-2", "--spec", "")
    assert show(root, "NOD-2")["spec_ref"] is None
    assert events(show(root, "NOD-2"))[-1] == ("spec", None, {"from": "KIOSK-5", "to": None})
    nod(root, "task", "set", "NOD-3", "--spec", "KIOSK-5")  # a cleared ref is free again
    con = sqlite3.connect(root / ".nod" / "nod.db")
    try:
        with pytest.raises(sqlite3.IntegrityError):  # the database holds the rule, not only the check before a write
            con.execute("UPDATE work_items SET spec_ref = 'KIOSK-4' WHERE identifier = 'NOD-2'")
    finally:
        con.close()


def downgraded(db: Path) -> sqlite3.Connection:
    """A database as nod left it before migration 7: no agent runs, no spec refs, member names not unique."""
    create_schema(db)
    con = sqlite3.connect(db)
    con.executescript(
        "DROP INDEX uq_members_project_name; DROP INDEX uq_work_items_spec_ref; DROP TABLE agent_runs;"
        "ALTER TABLE work_items DROP COLUMN spec_ref; PRAGMA user_version = 6;"
    )
    return con


def shape(db: Path) -> tuple:
    """Every schema object and each table's columns, whatever order the columns were added in."""
    con = sqlite3.connect(db)
    try:
        objects = sorted(con.execute("SELECT type, name, tbl_name FROM sqlite_master").fetchall())
        columns = {
            name: sorted(row[1:] for row in con.execute(f'PRAGMA table_info("{name}")'))
            for kind, name, _ in objects if kind == "table"
        }
        return objects, columns
    finally:
        con.close()


def test_migration_merges_members_of_one_name_into_the_oldest(tmp_path):
    db = tmp_path / "old.db"
    con = downgraded(db)
    at = "2026-12-01 09:00:00.000000"
    con.execute("INSERT INTO projects (id, identifier, name, created_at, updated_at) VALUES ('p', 'NOD', 'demo', ?, ?)", (at, at))
    # first uses that raced: three alices. The oldest has the id that sorts last, so only insertion order finds it
    members = [("z-alice", "alice"), ("a-alice", "alice"), ("bob", "bob"), ("m-alice", "alice")]
    con.executemany("INSERT INTO members (id, project_id, name) VALUES (?, 'p', ?)", members)
    con.execute(
        "INSERT INTO work_items (id, project_id, sequence_id, identifier, title, type, status, priority, assignee_id,"
        " created_at, updated_at) VALUES ('w', 'p', 1, 'NOD-1', 'One', 'task', 'todo', 'medium', 'a-alice', ?, ?)",
        (at, at),
    )
    con.executemany(
        "INSERT INTO activity (id, project_id, work_item_id, actor_id, event_type, payload, created_at)"
        " VALUES (?, 'p', 'w', ?, 'comment', '{}', ?)",
        [(f"e-{member}", member, at) for member, _ in members] + [("e-none", None, at)],
    )
    con.executemany(
        "INSERT INTO comments (id, work_item_id, author_id, body, created_at) VALUES (?, 'w', ?, 'hi', ?)",
        [("c-1", "m-alice", at), ("c-2", "bob", at), ("c-3", None, at)],
    )
    con.commit()
    con.close()

    create_session_factory(db)  # the next command migrates

    con = sqlite3.connect(db)
    try:
        assert con.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)
        assert con.execute("SELECT id, name FROM members ORDER BY rowid").fetchall() == [("z-alice", "alice"), ("bob", "bob")]
        assert [r[0] for r in con.execute("SELECT actor_id FROM activity ORDER BY rowid")] == ["z-alice", "z-alice", "bob", "z-alice", None]
        assert [r[0] for r in con.execute("SELECT author_id FROM comments ORDER BY rowid")] == ["z-alice", "bob", None]
        assert [r[0] for r in con.execute("SELECT assignee_id FROM work_items")] == ["z-alice"]
        assert con.execute("PRAGMA foreign_key_check").fetchall() == []
        with pytest.raises(sqlite3.IntegrityError):
            con.execute("INSERT INTO members (id, project_id, name) VALUES ('again', 'p', 'alice')")
    finally:
        con.close()
    create_schema(fresh := tmp_path / "fresh.db")
    assert shape(db) == shape(fresh), "a migrated database has what a new one gets"


def test_a_member_another_writer_made_meanwhile_is_reread(tmp_path, monkeypatch):
    services, factory = project(tmp_path)
    services.create_task("Talk")
    real, raced = services.session.scalar, []

    def scalar(statement, *args, **kwargs):
        if not raced and "FROM members" in str(statement):  # our read misses: another process makes ivy first
            raced.append(statement)
            with factory() as other:
                Services(other, services.project).comment("NOD-1", "First", actor="ivy")
            return None
        return real(statement, *args, **kwargs)

    monkeypatch.setattr(services.session, "scalar", scalar)
    services.comment("NOD-1", "Second", actor="ivy")
    assert raced and names(tmp_path, "members") == ["ivy"], "their row, reread; no second ivy and no error"
    item = services.items.get(services.project.id, "NOD-1")
    assert sorted((c["author"], c["body"]) for c in services.comments(item)) == [("ivy", "First"), ("ivy", "Second")]
    services.session.close()


def test_export_then_import_into_a_new_repository_gives_the_same_tables(tmp_path):
    (a := tmp_path / "a").mkdir()
    repo(a)
    nod(a, "module", "add", "Vault")
    nod(a, "cycle", "add", "Sprint 1")
    nod(a, "task", "add", "Work", "--module", "vault", "--cycle", "sprint-1", "--estimate", "2h", "--as", "alice")
    nod(a, "task", "add", "Epic", "--type", "epic", "--spec", "KIOSK-1")
    # the child row is written before its epic's, so the import must not check references row by row
    nod(a, "task", "set", "NOD-1", "--parent", "NOD-2", "--status", "in_progress", "--assignee", "bob", "--as", "alice")
    nod(a, "task", "label", "NOD-1", "--add", "api")
    nod(a, "task", "comment", "NOD-1", "Looks good", "--as", "bob")
    nod(a, "relate", "NOD-2", "NOD-1")
    nod(a, "run", "add", "NOD-1", "--role", "backend", "--session", "s-1")
    nod(a, "run", "set", "s-1", "--status", "done", "--summary", "Done")
    dump = tmp_path / "backups" / "nod.json"
    assert "Wrote" in nod(a, "export", "--out", str(dump)), "the folder is made"
    first = json.loads(dump.read_text())
    assert first["schema_version"] == len(MIGRATIONS) and first["exported_at"].endswith("+00:00")
    assert all(first[table] for table in (
        "projects", "members", "modules", "cycles", "labels", "work_items", "work_item_labels",
        "work_item_relations", "comments", "activity", "agent_runs",
    )), "every table has rows, so the round trip covers them all"
    assert first == json.loads(nod(a, "export")) | {"exported_at": first["exported_at"]}, "stdout gives the same"

    b = git_init(tmp_path / "b")
    assert "Imported" in nod(b, "import", str(dump))
    again = json.loads(nod(b, "export"))
    assert again | {"exported_at": None} == first | {"exported_at": None}
    assert show(b, "NOD-1")["runs"][0]["summary"] == "Done" and show(b, "NOD-2")["spec_ref"] == "KIOSK-1"
    assert "already has a project" in error(run("import", str(dump), cwd=b))

    c = git_init(tmp_path / "c")
    for bad, says in (
        (first | {"schema_version": len(MIGRATIONS) + 1}, "upgrade nod"),
        (first | {"sprints": []}, "unknown tables sprints"),
        (first | {"members": [{"id": "m", "nickname": "x"}]}, "not objects of its columns"),
    ):
        (path := tmp_path / "bad.json").write_text(json.dumps(bad))
        assert says in error(run("import", str(path), cwd=c)), says
    assert not (c / ".nod").exists(), "a file refused before loading makes no database"
    (path := tmp_path / "torn.json").write_text(json.dumps(first | {"projects": []}))
    assert "does not load" in error(run("import", str(path), cwd=c)), "its items point at a project it lacks"
    assert "Imported" in nod(c, "import", str(dump)), "nothing of the torn load stayed behind"


@pytest.mark.skipif(not REHEARSAL, reason="NOD_REHEARSAL_DB names a real .nod/nod.db to rehearse the migration on a copy of")
def test_the_migration_keeps_every_row_of_a_real_database():
    scratch = Path(__file__).resolve().parents[1] / "tmp"  # the checkout's scratch folder, ignored by git
    scratch.mkdir(exist_ok=True)
    copy = scratch / f"rehearsal-{uuid4().hex}.db"

    def census() -> tuple[int, dict]:
        con = sqlite3.connect(copy)
        try:
            tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")]
            return con.execute("PRAGMA user_version").fetchone()[0], {
                t: con.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0] for t in tables
            }
        finally:
            con.close()

    try:
        shutil.copyfile(REHEARSAL, copy)  # read byte for byte: the real database is never opened
        if Path(f"{REHEARSAL}-wal").exists():
            shutil.copyfile(f"{REHEARSAL}-wal", f"{copy}-wal")
        con = sqlite3.connect(copy)
        try:
            assert con.execute("PRAGMA integrity_check").fetchone()[0] == "ok", "a torn copy: copy it while nothing writes"
            distinct = con.execute("SELECT count(*) FROM (SELECT DISTINCT project_id, name FROM members)").fetchone()[0]
        finally:
            con.close()
        version, before = census()
        assert version < len(MIGRATIONS), "already migrated: nothing to rehearse"

        create_session_factory(copy)

        after_version, after = census()
        assert after_version == len(MIGRATIONS) > version
        assert after == before | {"members": distinct, "agent_runs": 0}, "every row kept; only duplicate members merge"
    finally:
        for suffix in ("", "-wal", "-shm"):
            Path(f"{copy}{suffix}").unlink(missing_ok=True)


def test_review_fixes_reopen_names_set_needs_a_change_spec_filter_strips(tmp_path):
    root = repo(tmp_path)
    nod(root, "task", "add", "Kiosk", "--spec", "KIOSK-1")
    nod(root, "run", "add", "NOD-1", "--role", "backend", "--session", "s-1")
    nod(root, "run", "set", "s-1", "--status", "done")
    nod(root, "run", "add", "NOD-1", "--role", "backend", "--session", "s-1", "--name", "NOD-1 backend")
    reopened = json.loads(nod(root, "run", "find", "--session", "s-1", "--json"))
    assert (reopened["status"], reopened["name"]) == ("running", "NOD-1 backend"), "a reopen may name the session"
    refused = run("run", "set", "s-1", cwd=root)
    assert refused.returncode != 0 and "Give --status or --summary" in error(refused)
    listed = json.loads(nod(root, "task", "list", "--spec", " KIOSK-1 ", "--json"))
    assert [i["identifier"] for i in listed] == ["NOD-1"], "the filter strips like the write does"
