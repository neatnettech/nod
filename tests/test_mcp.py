"""nod-mcp: the write tools take an actor (NOD_ACTOR by default) and work_item_update an assignee, work_item_get
returns what task show --json prints, every write lands in the operations journal, and every tool says what it does
under server instructions that say when to use it."""
import json

import pytest

from nod.domain.errors import NotFoundError, ValidationError
from nod.mcp import server
from test_actors_activity import change, events, nod, show
from test_journal import lines
from test_llm_pointers import repo


@pytest.fixture
def root(tmp_path, monkeypatch):
    """A nod project, the working directory, as nod-mcp runs inside the repository."""
    monkeypatch.chdir(repo(tmp_path))
    return tmp_path


def test_writes_take_an_actor_nod_actor_by_default(root, monkeypatch):
    server.work_item_create("Kiosk", actor="lead")
    monkeypatch.setenv("NOD_ACTOR", "agent")
    server.work_item_update("NOD-1", priority="high")
    server.work_item_update("nod-1", title="Front desk", actor="lead")
    assert events(show(root, "NOD-1")) == [
        ("created", "lead", {"title": "Kiosk", "type": "task"}),
        ("status", "lead", change(None, "todo")),
        ("priority", "agent", change("medium", "high")),
        ("title", "lead", change("Kiosk", "Front desk")),
    ], "NOD_ACTOR names a write that gives no actor, and an actor given still wins"


def test_update_sets_and_clears_the_assignee(root):
    server.work_item_create("Kiosk")
    server.work_item_update("NOD-1", assignee="alice", actor="lead")
    assert server.work_item_get("NOD-1")["assignee"] == "alice"
    server.work_item_update("NOD-1", assignee="")
    data = show(root, "NOD-1")
    assert (data["assignee"], data["assignee_id"]) == (None, None)
    assert events(data)[2:] == [("assignee", "lead", change(None, "alice")), ("assignee", None, change("alice", None))]


def test_get_returns_what_task_show_json_prints(root):
    nod(root, "task", "add", "Front desk", "--type", "epic")
    nod(root, "task", "add", "Kiosk", "--parent", "NOD-1", "--spec", "KIOSK-4", "--as", "lead")
    nod(root, "task", "add", "Badge")
    nod(root, "task", "set", "NOD-2", "--status", "in_progress", "--assignee", "alice")
    nod(root, "task", "label", "NOD-2", "--add", "api", "--add", "urgent")
    nod(root, "task", "comment", "NOD-2", "Ready for review", "--as", "alice")
    nod(root, "relate", "NOD-2", "NOD-3")
    nod(root, "depends", "NOD-3", "NOD-2")
    nod(root, "run", "add", "NOD-2", "--role", "backend", "--session", "s-1")
    got = server.work_item_get("nod-2")
    assert got == show(root, "NOD-2")
    assert (got["spec_ref"], got["parent"], got["assignee"], got["labels"]) == ("KIOSK-4", "NOD-1", "alice", ["api", "urgent"])
    assert all(got[k] for k in ("history", "comments", "relations", "activity", "runs"))
    assert server.work_item_get("NOD-1") == show(root, "NOD-1")
    with pytest.raises(NotFoundError, match="NOD-9"):
        server.work_item_get("NOD-9")


def test_writes_land_in_the_journal_and_refusals_too(root, monkeypatch):
    server.work_item_create("Kiosk", actor="lead")
    monkeypatch.setenv("NOD_ACTOR", "agent")
    server.work_item_update("nod-1", status="in_progress", description="x" * 300)
    with pytest.raises(ValidationError, match="cannot go from in_progress to backlog"):
        server.work_item_update("NOD-1", status="backlog")
    server.work_item_list()  # a read: not journaled
    with pytest.raises(NotFoundError):
        server.work_item_get("NOD-9")  # a read refused: journaled, as the CLI journals one
    logged = json.loads(nod(root, "log", "--item", "NOD-1", "--json"))
    assert [x["command"][:2] for x in logged] == [["nod-mcp", n] for n in ("work_item_create", *["work_item_update"] * 2)]
    monkeypatch.setenv("NOD_LOG_READS", "1")
    server.board()
    keys = ("actor", "command", "result", "items", "exit")
    got = [{k: x[k] for k in keys} for x in lines(root)[1:]]
    assert got == [
        {"actor": "lead", "command": ["nod-mcp", "work_item_create", "title=Kiosk", "actor=lead"], "result": "ok",
         "items": ["NOD-1"], "exit": None},
        {"actor": "agent", "result": "ok", "items": ["NOD-1"], "exit": None, "command": [
            "nod-mcp", "work_item_update", "identifier=nod-1", "description=" + "x" * 187 + "…", "status=in_progress",
        ]},
        {"actor": "agent", "command": ["nod-mcp", "work_item_update", "identifier=NOD-1", "status=backlog"],
         "result": "refused", "items": ["NOD-1"], "exit": None},
        {"actor": "agent", "command": ["nod-mcp", "work_item_get", "identifier=NOD-9"], "result": "refused",
         "items": ["NOD-9"], "exit": None},
        {"actor": "agent", "command": ["nod-mcp", "board"], "result": "ok", "items": [], "exit": None},
    ]
    messages = [x["message"] for x in lines(root)[1:]]
    assert messages[:2] == [None, None] and messages[3] == "Work Item not found: NOD-9"
    assert "NOD-1 cannot go from in_progress to backlog" in messages[2]
    assert all(x["pid"] and x["nod"] and x["schema"] for x in lines(root)[1:])


async def test_a_call_through_the_protocol_journals_the_arguments_given(root):
    tools = {t.name: t for t in await server.mcp.list_tools()}
    assert {"actor", "assignee"} <= set(tools["work_item_update"].inputSchema["properties"])
    assert "actor" in tools["work_item_create"].inputSchema["properties"]
    await server.mcp.call_tool("work_item_create", {"title": "Kiosk", "actor": "lead"})
    await server.mcp.call_tool("work_item_update", {"identifier": "NOD-1", "assignee": "alice"})
    assert [x["command"] for x in lines(root)[1:]] == [
        ["nod-mcp", "work_item_create", "title=Kiosk", "actor=lead"],
        ["nod-mcp", "work_item_update", "identifier=NOD-1", "assignee=alice"],
    ], "the parameters left at their defaults are not listed"
    assert show(root, "NOD-1")["assignee"] == "alice"


async def test_every_tool_says_what_it_does_and_the_instructions_when_to_use_it():
    tools = await server.mcp.list_tools()
    assert server.mcp.instructions.strip()
    for t in tools:
        assert t.description.strip(), f"{t.name} has no description"
        assert [p for p in t.inputSchema["properties"] if p not in t.description] == [], f"{t.name} leaves arguments out"
        assert t.name in server.mcp.instructions, f"the instructions never say when to use {t.name}"
