"""The operations journal: .nod/log/YYYY-MM-DD.jsonl beside the database, one JSON line for every write, every refused
or failed command and every migration; nod log reads it back."""
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from nod.infrastructure.database import MIGRATIONS
from test_actors_activity import events, nod, show
from test_llm_pointers import repo, run
from test_runs_spec_export import ANSI, downgraded, error, git_init
from test_spec_sync import KIOSK, tree


def lines(root: Path) -> list[dict]:
    """Every journal line, oldest first; a torn line fails the JSON parse."""
    return [
        json.loads(text) for path in sorted((root / ".nod" / "log").glob("*.jsonl"))
        for text in path.read_text().splitlines()
    ]


def nod_with(env: dict, root: Path, *args) -> subprocess.CompletedProcess:
    return subprocess.run(["nod", *args], cwd=root, text=True, capture_output=True, env=os.environ | env)


def wide(root: Path, *args) -> str:
    """What nod prints on a terminal wide enough that no table cell wraps, without colour codes."""
    result = nod_with({"COLUMNS": "250"}, root, *args)
    assert result.returncode == 0, result.stderr
    return ANSI.sub("", result.stdout)


def today():
    return datetime.now(timezone.utc).date()


def test_a_write_logs_one_line_with_who_what_and_where(tmp_path):
    root = repo(tmp_path)
    nod(root, "task", "add", "Kiosk", "--description", "x" * 300, "--as", "lead")
    init, added = lines(root)
    assert (init["command"], init["result"], init["items"]) == (["nod", "init"], "ok", [])
    branch = subprocess.run(["git", "branch", "--show-current"], cwd=root, capture_output=True, text=True).stdout.strip()
    assert datetime.fromisoformat(added["at"]).utcoffset() == timedelta(0)
    assert added["at"].startswith(today().isoformat()) and (root / ".nod" / "log" / f"{today()}.jsonl").exists()
    assert isinstance(added["pid"], int) and added["pid"] != init["pid"] and added["nod"]
    assert {k: v for k, v in added.items() if k not in ("at", "pid", "nod")} == {
        "actor": "lead", "command": ["nod", "task", "add", "Kiosk", "--description", "x" * 199 + "…", "--as", "lead"],
        "result": "ok", "message": None, "items": ["NOD-1"], "exit": 0, "cwd": str(root.resolve()), "branch": branch,
        "schema": len(MIGRATIONS),
    }
    assert (root / ".nod" / "log" / ".gitignore").read_text() == "*\n", "this machine's journal stays out of git"

    agent = {"NOD_ACTOR": "agent"}
    assert nod_with(agent, root, "task", "comment", "nod-1", "Hello").returncode == 0
    assert nod_with(agent, root, "task", "set", "NOD-1", "--priority", "high", "--as", "lead").returncode == 0
    assert nod_with(agent, root, "module", "add", "Vault").returncode == 0  # no --as: the environment names it
    nod(root, "task", "add", "Second")
    nod(root, "relate", "NOD-2", "nod-1")
    nod(root, "run", "add", "NOD-2", "--role", "backend", "--session", "s-1")
    nod(root, "run", "set", "s-1", "--status", "done")  # names a session: the journal names its item
    nod(root, "export", "--out", str(dump := tmp_path / "backup.json"))
    assert [(x["command"][1:3], x["actor"], x["items"]) for x in lines(root)[2:]] == [
        (["task", "comment"], "agent", ["NOD-1"]),
        (["task", "set"], "lead", ["NOD-1"]),
        (["module", "add"], "agent", []),
        (["task", "add"], None, ["NOD-2"]),
        (["relate", "NOD-2"], None, ["NOD-2", "NOD-1"]),
        (["run", "add"], None, ["NOD-2"]),
        (["run", "set"], None, ["NOD-2"]),
        (["export", "--out"], None, []),
    ]
    assert events(show(root, "NOD-1"))[2:] == [
        ("comment", "agent", {"body": "Hello"}), ("priority", "lead", {"from": "medium", "to": "high"}),
    ], "NOD_ACTOR is the default for --as, and --as still wins"
    other = git_init(tmp_path / "other")
    nod(other, "import", str(dump))
    assert [(x["command"][1], x["result"]) for x in lines(other)] == [("import", "ok")]


def test_refused_and_failed_commands_log_their_message(tmp_path):
    root = repo(tmp_path)
    nod(root, "task", "add", "Kiosk")
    refused = run("task", "set", "NOD-1", "--status", "done", cwd=root)
    unknown = run("task", "show", "NOD-9", cwd=root)  # a read, refused: logged as well
    usage = run("task", "add", cwd=root)  # no title: the parser refuses it
    crash = run("task", "add", "Bad", "--type", "bogus", cwd=root)
    assert [r.returncode for r in (refused, unknown, usage, crash)] == [2, 2, 2, 1]
    got = [(x["command"][1:3], x["result"], x["exit"], x["items"]) for x in lines(root)[2:]]
    assert got == [
        (["task", "set"], "refused", 2, ["NOD-1"]),
        (["task", "show"], "refused", 2, ["NOD-9"]),
        (["task", "add"], "refused", 2, []),
        (["task", "add"], "error", 1, []),
    ]
    messages = [x["message"] for x in lines(root)[2:]]
    assert "NOD-1 cannot go from todo to done" in messages[0] and " ".join(messages[0].split()) in error(refused)
    assert "Work item not found: NOD-9" in messages[1]
    assert "missing argument 'title'" in messages[2].lower()
    assert messages[3] == "ValueError: 'bogus' is not a valid WorkItemType"


def test_a_read_logs_nothing_unless_reads_are_on(tmp_path):
    root = repo(tmp_path)
    nod(root, "task", "add", "Kiosk")
    before = lines(root)
    nod(root, "task", "list")
    nod(root, "board", "--json")
    nod(root, "log")
    nod(root, "spec", "sync", str(tree(root)))  # a dry run reads
    assert run("run", "find", "--session", "s-9", cwd=root).returncode == 1, "an unknown session is an answer"
    run("task", cwd=root)  # a bare group shows its help
    assert lines(root) == before
    assert nod_with({"NOD_LOG_READS": "1"}, root, "task", "list", "--json").returncode == 0
    assert nod_with({"NOD_LOG_READS": "0"}, root, "task", "list").returncode == 0
    read = lines(root)[len(before):]
    assert [(x["command"], x["result"], x["exit"]) for x in read] == [(["nod", "task", "list", "--json"], "ok", 0)]


def test_a_migration_logs_its_from_and_to(tmp_path):
    root = repo(tmp_path)
    assert [x.get("migration") for x in lines(root)] == [None], "a new database is stamped, not migrated"
    downgraded(root / ".nod" / "nod.db").close()
    nod(root, "task", "list")  # a read: only the migration it ran is logged
    nod(root, "task", "list")
    migrated = lines(root)[1:]
    assert len(migrated) == 1, "migrated once"
    assert (migrated[0]["migration"], migrated[0]["schema"]) == ({"from": 6, "to": len(MIGRATIONS)}, len(MIGRATIONS))
    assert (migrated[0]["command"], migrated[0]["result"]) == (["nod", "task", "list"], "ok")
    assert f"migration 6 → {len(MIGRATIONS)}" in wide(root, "log")


def test_writers_at_once_leave_whole_lines(tmp_path):
    root = repo(tmp_path)
    write = (
        "import sys\nfrom pathlib import Path\nfrom nod.infrastructure import journal\n"
        "for n in range(100):\n"
        "    journal.append(Path(sys.argv[1]), items=[sys.argv[2]], n=n, payload=sys.argv[2] * 1500)\n"
    )
    writers = [
        subprocess.Popen([sys.executable, "-c", write, str(root / ".nod" / "nod.db"), f"W{i}"]) for i in range(8)
    ]
    assert [w.wait(timeout=300) for w in writers] == [0] * 8
    written = lines(root)[1:]
    assert all(x["payload"] == x["items"][0] * 1500 for x in written), "no line carries another's bytes"
    assert sorted((x["items"][0], x["n"]) for x in written) == sorted((f"W{i}", n) for i in range(8) for n in range(100))


def test_nod_log_filters(tmp_path):
    root = repo(tmp_path)
    nod(root, "task", "add", "One", "--as", "lead")
    nod(root, "task", "add", "Two", "--as", "builder")
    nod(root, "depends", "NOD-2", "NOD-1", "--as", "builder")
    run("task", "set", "NOD-2", "--status", "done", "--as", "builder", cwd=root)
    old = today() - timedelta(days=10)  # an older day, kept: pruning took only what was over 90 days
    (root / ".nod" / "log" / f"{old}.jsonl").write_text(json.dumps({
        "at": f"{old}T09:00:00+00:00", "actor": "lead", "command": ["nod", "task", "set", "NOD-1"], "result": "ok",
        "message": None, "items": ["NOD-1"], "exit": 0,
    }) + "\nnot json, say a line a full disk cut\n[1, 2]\n")

    def logged(*args) -> list[tuple]:
        return [(x["at"][:10], x["command"][1:3], x["actor"]) for x in json.loads(nod(root, "log", "--json", *args))]

    now = today().isoformat()
    assert logged() == [
        (old.isoformat(), ["task", "set"], "lead"), (now, ["init"], None), (now, ["task", "add"], "lead"),
        (now, ["task", "add"], "builder"), (now, ["depends", "NOD-2"], "builder"), (now, ["task", "set"], "builder"),
    ], "newest last, the lines that are not objects skipped"
    assert logged("--since", now) == logged()[1:]
    assert logged("--item", "nod-1") == [logged()[i] for i in (0, 2, 4)]
    assert logged("--item", "NOD-2", "--actor", "builder") == logged()[3:]
    assert logged("--failed") == [(now, ["task", "set"], "builder")]
    assert logged("--limit", "2") == logged()[-2:]
    assert logged("--actor", "nobody") == []
    shown = wide(root, "log", "--failed")
    assert "refused (exit 2)" in shown and "cannot go from todo to done" in " ".join(shown.split())
    assert "No journal lines." in nod(root, "log", "--actor", "nobody")
    assert "YYYY-MM-DD" in error(run("log", "--since", "yesterday", cwd=root))


def test_the_first_write_of_a_day_prunes_files_older_than_90_days(tmp_path):
    root = repo(tmp_path)
    log = root / ".nod" / "log"
    (log / f"{today()}.jsonl").unlink()  # nothing written today yet
    for days in (200, 91, 90, 1):
        (log / f"{today() - timedelta(days=days)}.jsonl").write_text("")
    (log / "notes.txt").write_text("not the journal's")
    nod(root, "module", "add", "Vault")
    kept = {".gitignore", "notes.txt", *(f"{today() - timedelta(days=d)}.jsonl" for d in (90, 1, 0))}
    assert {p.name for p in log.iterdir()} == kept
    (log / f"{today() - timedelta(days=200)}.jsonl").write_text("")
    nod(root, "module", "add", "Other")  # the second write today prunes nothing
    assert (log / f"{today() - timedelta(days=200)}.jsonl").exists()


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes into any folder")
def test_a_journal_it_cannot_write_does_not_fail_the_command(tmp_path):
    root = repo(tmp_path)
    log = root / ".nod" / "log"
    (log / f"{today()}.jsonl").unlink()
    log.chmod(0o500)  # a read only folder: the day's file cannot be made
    try:
        nod(root, "task", "add", "Still works")
        refused = run("task", "set", "NOD-9", "--title", "x", cwd=root)
        assert refused.returncode == 2 and "Work Item not found: NOD-9" in error(refused), "the refusal as ever"
    finally:
        log.chmod(0o755)
    assert lines(root) == []
    for path in log.iterdir():
        path.unlink()
    log.rmdir()
    log.write_text("a file where the folder goes")  # the folder cannot be made at all
    nod(root, "task", "set", "NOD-1", "--title", "Still")
    assert show(root, "NOD-1")["title"] == "Still"


def test_spec_sync_apply_logs_its_counts_and_drift(tmp_path):
    root = repo(tmp_path)
    spec = tree(root)
    nod(root, "spec", "sync", str(spec), "--apply")
    nod(root, "cycle", "set", "release-1", "--title", "Renamed by hand")
    nod(root, "spec", "sync", str(spec), "--apply", "--as", "lead")
    first, renamed, second = lines(root)[1:]
    assert (first["actor"], first["result"], first["sync"]) == ("spec", "ok", {"plan": {"create": 9, "depends": 2}, "drift": 0})
    assert first["items"] == ["NOD-1", "NOD-2", "NOD-3", "NOD-4", "NOD-5"]
    assert "sync" not in renamed
    assert (second["actor"], second["sync"], second["items"]) == ("lead", {"plan": {}, "drift": 1}, [])

    broken = tree(root, {"gym-desk/kiosk.md": KIOSK.replace('release = "release-1"', 'release = "release-9"')})
    assert run("spec", "check", str(broken), cwd=root).returncode == 1, "a read, refused: logged"
    assert run("spec", "sync", str(broken), "--apply", cwd=root).returncode == 1
    assert [(x["command"][2], x["result"], x["exit"]) for x in lines(root)[4:]] == [("check", "refused", 1), ("sync", "refused", 1)]
    assert all("KIOSK-1: unknown release release-9" in x["message"] for x in lines(root)[4:])
