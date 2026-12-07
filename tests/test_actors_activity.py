"""Who did what: every write on an item is logged with the member who made it (--as), and an item carries an
assignee, comments, labels and relations, all returned by task show --json."""
import json
import sqlite3
from uuid import uuid4

from nod.application.services import Services
from nod.domain.models import Project
from nod.infrastructure.database import create_schema, create_session_factory
from nod.infrastructure.models import LabelModel
from nod.infrastructure.repositories import ProjectRepository
from test_llm_pointers import repo, run


def nod(root, *args) -> str:
    result = run(*args, cwd=root)
    assert result.returncode == 0, (args, result.stderr)
    return result.stdout


def show(root, identifier) -> dict:
    return json.loads(nod(root, "task", "show", identifier, "--json"))


def events(data: dict) -> list[tuple]:
    return [(e["event"], e["actor"], e["payload"]) for e in data["activity"]]


def names(root, table: str) -> list[str]:
    con = sqlite3.connect(root / ".nod" / "nod.db")
    try:
        return sorted(r[0] for r in con.execute(f"SELECT name FROM {table}"))
    finally:
        con.close()


def change(old, new) -> dict:
    return {"from": old, "to": new}


def test_an_actor_is_a_member_made_on_first_use(tmp_path):
    root = repo(tmp_path)
    nod(root, "task", "add", "First", "--as", "alice")
    nod(root, "task", "set", "NOD-1", "--title", "First!", "--as", "alice")
    nod(root, "task", "set", "NOD-1", "--priority", "high")
    assert names(root, "members") == ["alice"], "made once, found by name after; no --as, no member"
    data = show(root, "NOD-1")
    assert events(data) == [
        ("created", "alice", {"title": "First", "type": "task"}),
        ("status", "alice", change(None, "todo")),
        ("title", "alice", change("First", "First!")),
        ("priority", None, change("medium", "high")),
    ]
    assert data["activity"][0]["at"].endswith("+00:00")
    # every field show --json had is still there, next to the new ones
    assert set(data) >= {
        "id", "identifier", "title", "description", "type", "status", "priority", "parent_id", "module_id",
        "cycle_id", "assignee_id", "estimate", "branch_name", "from_branch", "to_branch", "due_date", "created_at",
        "started_at", "completed_at", "plan_path", "memory_path", "parent", "children", "history",
    }
    assert [data[k] for k in ("assignee", "labels", "comments", "relations")] == [None, [], [], []]


def test_task_set_logs_one_event_per_changed_field(tmp_path):
    root = repo(tmp_path)
    nod(root, "module", "add", "Vault")
    nod(root, "cycle", "add", "Sprint 1")
    nod(root, "task", "add", "Epic", "--type", "epic")
    nod(root, "task", "add", "Work", "--description", "One.")
    nod(
        root, "task", "set", "NOD-2", "--as", "bob", "--status", "in_progress",
        "--title", "Work!", "--description", "Two.", "--append", "Three.", "--priority", "high",
        "--module", "vault", "--cycle", "sprint-1", "--estimate", "2h", "--branch", "feat/x",
        "--from-branch", "main", "--to-branch", "main", "--due", "2026-12-24",
        "--started-at", "2026-12-01T09:00:00", "--plan", "p.md", "--memory", "m.md",
        "--parent", "NOD-1", "--assignee", "carol",
    )
    nod(root, "task", "set", "NOD-2", "--as", "bob", "--status", "done", "--completed-at", "2026-12-02T10:00:00")
    nod(root, "task", "set", "NOD-2", "--as", "bob", "--title", "Work!", "--priority", "high")  # nothing changes
    nod(root, "task", "set", "NOD-2", "--as", "bob", "--assignee", "", "--no-parent")

    data = show(root, "NOD-2")
    assert events(data)[2:] == [
        ("status", "bob", change("todo", "in_progress")),
        ("title", "bob", change("Work", "Work!")),
        ("description", "bob", change("One.", "Two.")),
        ("priority", "bob", change("medium", "high")),
        ("module", "bob", change(None, "vault")),
        ("cycle", "bob", change(None, "sprint-1")),
        ("estimate", "bob", change(None, 2.0)),
        ("branch", "bob", change(None, "feat/x")),
        ("from_branch", "bob", change(None, "main")),
        ("to_branch", "bob", change(None, "main")),
        ("due", "bob", change(None, "2026-12-24")),
        ("started_at", "bob", change(None, "2026-12-01T09:00:00+00:00")),
        ("plan", "bob", change(None, "p.md")),
        ("memory", "bob", change(None, "m.md")),
        ("parent", "bob", change(None, "NOD-1")),
        ("assignee", "bob", change(None, "carol")),
        ("append", "bob", {"text": "Three."}),
        ("status", "bob", change("in_progress", "done")),
        ("completed_at", "bob", change(None, "2026-12-02T10:00:00+00:00")),
        ("parent", "bob", change("NOD-1", None)),
        ("assignee", "bob", change("carol", None)),
    ]
    assert [(c["from"], c["to"]) for c in data["history"]] == [(None, "todo"), ("todo", "in_progress"), ("in_progress", "done")]
    assert data["description"] == "Two.\n\nThree." and data["assignee"] is None and data["assignee_id"] is None
    assert names(root, "members") == ["bob", "carol"]


def test_assignee_shows_in_list_and_show(tmp_path):
    root = repo(tmp_path)
    nod(root, "task", "add", "Mine")
    nod(root, "task", "add", "Nobody's")
    assert "Assign" not in nod(root, "task", "list"), "no column of blanks"
    nod(root, "task", "set", "NOD-1", "--assignee", "dana")
    rows = json.loads(nod(root, "task", "list", "--json"))
    assert [(r["identifier"], r["assignee"], r["labels"]) for r in rows] == [("NOD-1", "dana", []), ("NOD-2", None, [])]
    assert "dana" in nod(root, "task", "list")
    assert "Assignee: dana" in nod(root, "task", "show", "NOD-1")
    assert show(root, "NOD-1")["assignee"] == "dana"


def test_comments_keep_their_author_oldest_first(tmp_path):
    root = repo(tmp_path)
    nod(root, "task", "add", "Talk")
    nod(root, "task", "comment", "NOD-1", "--as", "erin", "First look")
    nod(root, "task", "comment", "nod-1", "Second look")
    assert run("task", "comment", "NOD-1", "   ", cwd=root).returncode != 0
    assert run("task", "comment", "NOD-9", "Lost", cwd=root).returncode != 0
    data = show(root, "NOD-1")
    assert [(c["author"], c["body"]) for c in data["comments"]] == [("erin", "First look"), (None, "Second look")]
    assert data["comments"][0]["created_at"].endswith("+00:00")
    assert events(data)[2:] == [("comment", "erin", {"body": "First look"}), ("comment", None, {"body": "Second look"})]
    assert "First look" in nod(root, "task", "show", "NOD-1")


def test_labels_add_remove_and_filter_the_list(tmp_path):
    root = repo(tmp_path)
    for title in ("One", "Two", "Three"):
        nod(root, "task", "add", title)
    assert nod(root, "task", "label", "NOD-1", "--add", "api", "--add", "urgent", "--as", "finn").strip() == "NOD-1: api, urgent"
    nod(root, "task", "label", "NOD-2", "--add", "api")
    nod(root, "task", "set", "NOD-2", "--status", "in_progress")
    nod(root, "task", "label", "NOD-1", "--add", "api", "--remove", "draft")  # carries api, lacks draft: no op
    assert run("task", "label", "NOD-1", "--add", " ", cwd=root).returncode != 0

    def listed(*args):
        return [(r["identifier"], r["labels"]) for r in json.loads(nod(root, "task", "list", "--json", *args))]

    assert listed() == [("NOD-1", ["api", "urgent"]), ("NOD-2", ["api"]), ("NOD-3", [])]
    assert [i for i, _ in listed("--label", "api", "--label", "urgent")] == ["NOD-1"], "every label given"
    assert [i for i, _ in listed("--label", "api", "--status", "in_progress")] == ["NOD-2"]
    assert listed("--label", "draft") == []
    assert names(root, "labels") == ["api", "urgent"], "removing a missing label makes none"
    assert events(show(root, "NOD-1"))[2:] == [
        ("label_added", "finn", {"label": "api"}), ("label_added", "finn", {"label": "urgent"}),
    ]

    nod(root, "task", "label", "NOD-1", "--remove", "urgent", "--as", "finn")
    data = show(root, "NOD-1")
    assert data["labels"] == ["api"] and events(data)[-1] == ("label_removed", "finn", {"label": "urgent"})
    assert listed("--label", "urgent") == []


def test_relate_and_depends_are_logged_and_shown_both_ways(tmp_path):
    root = repo(tmp_path)
    for title in ("A", "B", "C"):
        nod(root, "task", "add", title)
    nod(root, "relate", "NOD-1", "NOD-2", "--type", "related_to", "--as", "gus")
    assert "already recorded" in nod(root, "relate", "nod-2", "NOD-1"), "related_to either way round is one relation"
    nod(root, "relate", "NOD-3", "NOD-1", "--type", "duplicates")
    nod(root, "depends", "NOD-2", "NOD-3", "--as", "gus")
    assert "already recorded" in nod(root, "depends", "NOD-2", "NOD-3"), "no second row, no event"
    refused = run("relate", "NOD-1", "NOD-2", "--type", "depends_on", cwd=root)
    assert refused.returncode != 0 and "is a dependency" in refused.stderr.replace("\n", " ")
    for args in (("NOD-1", "NOD-2", "--type", "nope"), ("NOD-1", "NOD-1"), ("NOD-1", "NOD-9")):
        assert run("relate", *args, cwd=root).returncode != 0, args

    one, two = show(root, "NOD-1"), show(root, "NOD-2")
    assert one["relations"] == [
        {"type": "related_to", "item": "NOD-2", "direction": "outgoing"},
        {"type": "duplicates", "item": "NOD-3", "direction": "incoming"},
    ]
    assert two["relations"] == [
        {"type": "related_to", "item": "NOD-1", "direction": "incoming"},
        {"type": "depends_on", "item": "NOD-3", "direction": "outgoing"},
    ]
    assert events(one)[2:] == [("relation_added", "gus", {"type": "related_to", "item": "NOD-2"})]
    assert events(two)[2:] == [("relation_added", "gus", {"type": "depends_on", "item": "NOD-3"})]
    assert "Relation: NOD-3 duplicates NOD-1" in nod(root, "task", "show", "NOD-1")
    edges = json.loads(nod(root, "graph", "--json"))["edges"]
    assert [(e["source"], e["target"], e["relation"]) for e in edges] == [("NOD-2", "NOD-3", "depends_on")], "dependencies only"


def project(tmp_path):
    db = tmp_path / ".nod" / "nod.db"
    create_schema(db)
    factory = create_session_factory(db)
    session = factory()
    ProjectRepository(session).add(Project(uuid4(), "NOD", "demo"))
    session.commit()
    return Services(session, ProjectRepository(session).get()), factory


def test_a_create_retried_after_a_lost_race_keeps_its_actor(tmp_path, monkeypatch):
    services, _ = project(tmp_path)
    services.create_task("First")
    real, calls = services.items.next_sequence, []

    def stale_once(project_id):
        calls.append(project_id)
        return 1 if len(calls) == 1 else real(project_id)  # 1 is taken, as if a concurrent writer won the race

    monkeypatch.setattr(services.items, "next_sequence", stale_once)
    item = services.create_task("Second", actor="hana")
    assert len(calls) == 2, "the first try took a taken number and was rolled back"
    assert [(e["event"], e["actor"]) for e in services.activity(item)] == [("created", "hana"), ("status", "hana")]
    services.session.close()


def test_a_label_another_writer_made_meanwhile_is_reread(tmp_path, monkeypatch):
    services, factory = project(tmp_path)
    services.create_task("Ours")
    services.create_task("Theirs")
    real, raced = services._label_id, []

    def label_id(name):
        if not raced:  # our read missed the label; another process makes and commits it before our write
            raced.append(name)
            with factory() as other:
                Services(other, services.project).label_task("NOD-2", add=[name])
            services.session.add(LabelModel(id=str(uuid4()), project_id=str(services.project.id), name=name))
            services.session.flush()  # the insert our missed read leads to: a duplicate name
        return real(name)

    monkeypatch.setattr(services, "_label_id", label_id)
    assert services.label_task("NOD-1", add=["api"], actor="ivy") == ["api"]
    assert raced == ["api"]
    assert services.label_names() == {services.items.get(services.project.id, n).id: ["api"] for n in ("NOD-1", "NOD-2")}
    services.session.close()


def test_a_label_another_writer_removed_meanwhile_is_left_alone(tmp_path, monkeypatch):
    services, factory = project(tmp_path)
    services.create_task("Ours")
    with factory() as other:
        Services(other, services.project).label_task("NOD-1", add=["api"])
    stale = services.label_names()  # our read: NOD-1 carries api

    def label_names():  # another process removes it between our read and our write
        with factory() as other:
            Services(other, services.project).label_task("NOD-1", remove=["api"], actor="gus")
        return stale

    monkeypatch.setattr(services, "label_names", label_names)
    assert services.label_task("NOD-1", remove=["api"], actor="ivy") == []
    removed = [e["actor"] for e in services.activity(services.items.get(services.project.id, "NOD-1")) if e["event"] == "label_removed"]
    assert removed == ["gus"], "logged once, by the writer that removed it"
    services.session.close()
