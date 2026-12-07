"""The team's pages in nod serve (NOD-21): an item's timeline, assignee, runs with their live status and the way to
talk to each, its spec section; the owner's inbox; a cycle's release from the spec; Hand to team; and every page write
journaled with its actor. Claude Code is a stub on PATH: no test calls the real one."""
import json
import os
import sys
import threading
from types import SimpleNamespace

import pytest

from nod.cli import live
from nod.cli.live import agent_prompt, make_server
from nod.infrastructure.database import create_session_factory
from test_actors_activity import events, nod, show
from test_journal import lines
from test_live import get
from test_live_actions import post, token
from test_llm_pointers import repo
from test_spec_sync import tree

# Claude Code as the pages use it: `agents --json --all` prints agents.json from its folder, and every call is kept in
# calls.jsonl with the folder it ran in and its NOD_ACTOR; a resume exits 3 while a file named fail is there.
STUB = """
import json, os, sys
from pathlib import Path
here = Path(__file__).parent
with open(here / "calls.jsonl", "a") as out:
    out.write(json.dumps({"args": sys.argv[1:], "cwd": os.getcwd(), "actor": os.environ.get("NOD_ACTOR")}) + "\\n")
if sys.argv[1:2] == ["agents"]:
    print((here / "agents.json").read_text())
elif (here / "fail").exists():
    sys.exit(3)
"""


@pytest.fixture
def team(tmp_path, monkeypatch):
    root = repo(tmp_path)
    nod(root, "spec", "sync", str(tree(root)), "--apply")  # NOD-1 KIOSK, NOD-2 KIOSK-1, NOD-3 KIOSK-2, NOD-4 CHECKIN, NOD-5 CHECKIN-1
    nod(root, "task", "add", "Loose end")  # NOD-6
    for args in (
        ("run", "add", "NOD-2", "--role", "backend", "--session", "s-busy", "--name", "NOD-2 backend"),
        ("run", "add", "NOD-2", "--role", "test", "--session", "s-idle", "--name", "NOD-2 test"),
        ("run", "set", "s-idle", "--status", "idle"),
        ("run", "add", "NOD-2", "--role", "docs", "--session", "s-done"),
        ("run", "set", "s-done", "--status", "done", "--summary", "Docs written"),
        ("run", "add", "NOD-2", "--role", "review", "--session", "s-old", "--name", "NOD-2 review"),
        ("run", "set", "s-old", "--status", "done"),
        ("run", "add", "NOD-6", "--role", "tech", "--session", "s-other"),
        ("task", "set", "NOD-2", "--assignee", "NOD-2 backend"),
        ("task", "label", "NOD-2", "--add", "waiting-owner"),
        ("task", "label", "NOD-6", "--add", "waiting-owner"),
        ("task", "label", "NOD-3", "--add", "waiting-tech"),
    ):
        nod(root, *args, "--as", "lead")
    nod(root, "task", "comment", "NOD-2", "--as", "backend", "Started (backend): the PIN screen")
    nod(root, "task", "comment", "NOD-2", "--as", "lead", "Q (owner): First question, answered meanwhile")
    nod(root, "task", "comment", "NOD-2", "--as", "lead", "Q (owner): Ship the PIN screen first? Recommended: yes")
    nod(root, "task", "comment", "NOD-3", "--as", "lead", "Q (tech): Which table?")

    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "claude").write_text(f"#!{sys.executable}\n{STUB}")
    (bin_ / "claude").chmod(0o755)
    (bin_ / "agents.json").write_text(json.dumps([
        {"sessionId": "s-busy", "name": "NOD-2 backend", "kind": "background", "status": "busy", "cwd": str(root)},
        {"sessionId": "s-idle", "name": "NOD-2 test", "kind": "background", "status": "idle", "cwd": str(root)},
        {"sessionId": "s-old", "name": "NOD-2 review", "kind": "background", "status": "completed", "cwd": str(bin_)},
    ]))  # s-busy and s-idle are live; s-old has ended (--all lists finished sessions too), s-done is gone from the list
    monkeypatch.setenv("PATH", f"{bin_}{os.pathsep}{os.environ['PATH']}")
    servers = []

    def start(claude=True, **options):
        options.setdefault("spec_dir", root / "docs" / "spec")
        if claude:
            options["claude"] = live.agent_commands(None, None)[2]  # found on PATH: the stub
            assert options["claude"] == str(bin_ / "claude")
        server = make_server(create_session_factory(root / ".nod" / "nod.db"), port=0, root=root, **options)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return server

    def calls() -> list[dict]:
        path = bin_ / "calls.jsonl"
        return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []

    yield SimpleNamespace(root=root, bin=bin_, start=start, calls=calls)
    for server in servers:
        server.shutdown()
        server.server_close()


def test_the_item_page_shows_the_timeline_the_assignee_the_runs_and_the_spec(team):
    page = get(team.start(), "/item/NOD-2")[1]
    # every change and every comment, oldest first, each under its actor's badge
    for tab in ("#timeline", "#team", "#spec"):
        assert f'href="{tab}"' in page
    timeline = page[page.index('class="body timeline"'):page.index('id="p-related"') if 'id="p-related"' in page else None]
    order = ["created", "Started (backend): the PIN screen", "First question", "Ship the PIN screen first?"]
    assert [timeline.index(x) for x in order] == sorted(timeline.index(x) for x in order)
    assert '<span class="actor a-spec">spec</span><span><b>created</b> Athletes check in with a PIN, task</span>' in timeline
    assert '<span class="actor a-agent">backend</span><div class="prose">Started (backend): the PIN screen</div>' in timeline
    assert '<span class="actor a-lead">lead</span><span><b>assignee</b> → NOD-2 backend</span>' in timeline
    assert 'data-action="reply" data-id="NOD-2"' in timeline, "the reply box closes the timeline"
    assert "<dt>Assignee</dt><dd>NOD-2 backend</dd>" in page and '<span class="badge">waiting-owner</span>' in page

    # each run with Claude Code's word on it: attach to a live one, busy or idle, a message only to an ended one
    runs = page[page.index('id="p-team"'):]
    assert 'class="badge live alive">busy<' in runs and "nod: running" in runs and 'href="#team"' in page
    assert 'class="badge live alive">idle<' in runs and "<small>2 live</small>" in page
    for name in ("NOD-2 backend", "NOD-2 test"):
        assert f'<code>claude attach &#x27;{name}&#x27;</code><button type="button" data-copy="claude attach &#x27;{name}&#x27;">' in runs
    assert 'class="badge live">ended<' in runs and 'class="badge live">completed<' in runs and "Docs written" in runs
    resumable = [x.split('"')[0] for x in runs.split('name="session" value="')[1:]]
    assert resumable == ["s-done", "s-old"], "a message to a live session would start a copy of it"
    assert 'data-action="hand" data-id="NOD-2"' in runs and 'data-action="delegate"' not in runs

    # the spec section the item implements: the ref and the file in the facts, the requirement and its prose in a tab
    assert '<dt>Spec</dt><dd><a href="#spec">KIOSK-1</a> · docs/spec/gym-desk/kiosk.md</dd>' in page
    section = page[page.index('id="p-spec"'):]
    assert "Athletes check in with a PIN" in section and '<a href="/cycle/release-1">release-1</a>' in section
    assert '<div class="line">A wrong PIN says so</div>' in section and "Why it exists and how it behaves." in section
    epic = get(team.start(), "/item/NOD-1")[1]
    assert '<a href="#spec">KIOSK</a>' in epic and 'href="/item/NOD-3">KIOSK-2</a>' in epic, "a capability lists its requirements"
    assert '<dt>Spec</dt><dd>KIOSK-1 <span class="dim">not in the spec tree</span>' in get(team.start(spec_dir=None), "/item/NOD-2")[1]
    assert 'href="#spec"' not in get(team.start(), "/item/NOD-6")[1], "no spec ref, no spec tab"


def test_without_claude_code_the_runs_show_nods_own_status(team):
    page = get(team.start(claude=False), "/item/NOD-2")[1]
    runs = page[page.index('id="p-team"'):]
    assert 'class="badge live alive">running<' in runs and 'class="badge live alive">idle<' in runs
    assert 'class="badge live">done<' in runs
    assert runs.count("<code>claude attach") == 2, "a running or idle one can still be attached from a terminal"
    assert 'name="session"' not in runs, "nothing to resume a run with"
    assert team.calls() == [], "Claude Code is never asked"
    get(team.start(), "/item/NOD-6")
    assert [c["args"] for c in team.calls()] == [["agents", "--json", "--all"]], "asked only about an item with runs"


def test_a_reply_adds_the_comment_and_the_label_as_the_owner(team):
    server = team.start()
    assert post(server, {"action": "reply", "identifier": "NOD-2", "message": " Yes, ship it"}, token(server)) == (200, {})
    item = show(team.root, "NOD-2")
    assert item["comments"][-1]["author"] == "owner" and item["comments"][-1]["body"] == "A (owner): Yes, ship it", (
        "an item waiting on the owner gets the answer the lead looks for after the last Q"
    )
    assert "from-owner" in item["labels"] and "waiting-owner" in item["labels"], "the lead clears waiting-owner, not the page"
    assert events(item)[-2:] == [
        ("comment", "owner", {"body": "A (owner): Yes, ship it"}), ("label_added", "owner", {"label": "from-owner"}),
    ]
    ok = lines(team.root)[-1]
    assert {k: ok[k] for k in ("actor", "command", "result", "items", "exit")} == {
        "actor": "owner", "command": ["nod", "serve", "reply", "NOD-2", "--message", " Yes, ship it"], "result": "ok",
        "items": ["NOD-2"], "exit": None,
    }, "a page write is in the journal like a command, with what the page sent"

    post(server, {"action": "reply", "identifier": "NOD-2", "message": "A (owner): the takeover later"}, token(server))
    post(server, {"action": "reply", "identifier": "NOD-4", "message": "Thanks, looks good"}, token(server))
    assert show(team.root, "NOD-2")["comments"][-1]["body"] == "A (owner): the takeover later", "never prefixed twice"
    assert show(team.root, "NOD-4")["comments"][-1]["body"] == "Thanks, looks good", "no question waiting: as typed"
    assert "from-owner" in show(team.root, "NOD-4")["labels"]

    status, refused = post(server, {"action": "reply", "identifier": "NOD-2", "message": " "}, token(server))
    assert status == 400 and "cannot be empty" in refused["error"], "no bare A (owner) line"
    assert (lines(team.root)[-1]["result"], lines(team.root)[-1]["message"]) == ("refused", "A comment cannot be empty.")

    # every page write names its actor: the owner by default, or whoever nod serve --as names
    lead = team.start(actor="lead")
    assert post(lead, {"action": "update", "identifier": "NOD-6", "status": "in_progress"}, token(lead))[0] == 200
    assert events(show(team.root, "NOD-6"))[-1] == ("status", "lead", {"from": "todo", "to": "in_progress"})
    assert post(server, {"action": "create", "title": "From the page"}, token(server))[0] == 200
    made = lines(team.root)[-1]
    assert (made["actor"], made["command"][:4], made["items"]) == ("owner", ["nod", "serve", "create", "--title"], ["NOD-7"])
    assert events(show(team.root, "NOD-7"))[0][1] == "owner"


def test_hand_to_team_adds_the_label_and_never_changes_the_status(team):
    server = team.start()
    nod(team.root, "task", "set", "NOD-5", "--status", "in_progress")
    for identifier, note in (("NOD-6", "Take this one next"), ("NOD-4", ""), ("NOD-5", "")):  # todo, done, in progress
        before = show(team.root, identifier)
        assert post(server, {"action": "hand", "identifier": identifier, "note": note}, token(server)) == (200, {})
        after = show(team.root, identifier)
        assert after["status"] == before["status"] and after["history"] == before["history"], "Hand to team moves nothing"
        assert "from-owner" in after["labels"]
        added = events(after)[len(events(before)):]
        said = [("comment", "owner", {"body": note})] if note else []
        assert added == said + [("label_added", "owner", {"label": "from-owner"})], "the note is the owner's comment"
    assert lines(team.root)[-3]["command"] == ["nod", "serve", "hand", "NOD-6", "--note", "Take this one next"]
    assert 'data-action="hand"' in get(team.start(claude=False, spec_dir=None), "/item/NOD-6")[1], "no process: always offered"


def test_a_message_resumes_an_ended_run_and_is_logged(team):
    server = team.start()
    secret = token(server)
    message = {"action": "resume", "identifier": "NOD-2", "session": "s-old", "message": "Fix the PIN;\n rm -rf ~"}
    assert post(server, message, secret) == (200, {})
    resumed = [c for c in team.calls() if "--resume" in c["args"]]
    assert [c["args"] for c in resumed] == [["--bg", "--resume", "s-old", "Fix the PIN;\n rm -rf ~"]], "one literal argument"
    assert (resumed[0]["cwd"], resumed[0]["actor"]) == (str(team.bin), "review"), "in its own folder, under its own name"
    item = show(team.root, "NOD-2")
    assert item["comments"][-1] == {**item["comments"][-1], "author": "owner", "body": "Sent to NOD-2 review: Fix the PIN; rm -rf ~"}
    assert next(r for r in item["runs"] if r["session"] == "s-old")["status"] == "running", "the run is reopened"
    assert events(item)[-1] == ("run_status", "owner", {"session": "s-old", "from": "done", "to": "running"})
    assert lines(team.root)[-1]["command"][:5] == ["nod", "serve", "resume", "NOD-2", "--session"]

    assert post(server, message | {"session": "s-done", "message": "x" * 700}, secret)[0] == 200
    ended = [c for c in team.calls() if "--resume" in c["args"]][-1]
    assert ended["cwd"] == str(team.root) and ended["actor"] == "docs", "a session no longer listed runs in the server's folder"
    assert show(team.root, "NOD-2")["comments"][-1]["body"] == "Sent to s-done: " + "x" * 600 + " (cut)"
    assert post(server, message | {"message": "- first\n- second"}, secret)[0] == 200
    assert [c for c in team.calls() if "--resume" in c["args"]][-1]["args"][-1] == " - first\n- second", (
        "Claude Code would read a leading dash as an option"
    )

    before, said = len(team.calls()), len(show(team.root, "NOD-2")["comments"])
    for session, says in (("s-busy", "NOD-2 backend is busy"), ("s-idle", "NOD-2 test is idle")):  # live: a copy would start
        status, live = post(server, message | {"session": session}, secret)
        assert status == 400 and live["error"].startswith(f"{says}: attach to it with claude attach '{says.split(' is ')[0]}'")
    assert post(server, message | {"session": "s-other"}, secret)[0] == 400, "a run of another item"
    assert post(server, message | {"message": " "}, secret)[0] == 400
    (team.bin / "fail").write_text("")
    status, failed = post(server, message, secret)
    assert status == 400 and "exited with code 3" in failed["error"]
    assert not any("--resume" in c["args"] for c in team.calls()[before:-1]), "refused before Claude Code is called"
    assert len(show(team.root, "NOD-2")["comments"]) == said, "nothing logged for what did not reach the agent"
    assert lines(team.root)[-1]["result"] == "refused"

    off = team.start(claude=False)
    status, refused = post(off, message, token(off))
    assert status == 400 and "Claude Code is off" in refused["error"]


def test_the_inbox_lists_only_the_items_waiting_on_the_owner(team):
    server = team.start()
    inbox = get(server, "/inbox")[1]
    assert 'href="/item/NOD-2"' in inbox and 'href="/item/NOD-6"' in inbox and 'href="/item/NOD-3"' not in inbox
    assert "Ship the PIN screen first?" in inbox and "First question" not in inbox, "the latest question only"
    assert "No Q (owner) line on the item yet" in inbox and "Which table?" not in inbox
    assert inbox.count('data-action="reply"') == 2
    assert '<a href="/inbox" class="inbox waiting" aria-current=true>Inbox 2</a>' in inbox
    assert '<a href="/inbox" class="inbox waiting">Inbox 2</a>' in get(server)[1], "every page shows what waits"
    nod(team.root, "task", "label", "NOD-6", "--remove", "waiting-owner", "--as", "lead")
    nod(team.root, "task", "label", "NOD-2", "--remove", "waiting-owner", "--as", "lead")
    empty = get(server, "/inbox")[1]
    assert "Nothing waits on you" in empty and '<a href="/inbox" class="inbox">Inbox</a>' in get(server)[1]


def test_the_release_view_reads_the_spec(team):
    server = team.start()
    page = get(server, "/cycle/release-1")[1]
    scope = page[page.index('id="d-scope"'):page.index('class="kanban"')]
    assert "Release scope<small>1 goal · 2 requirements · docs/spec/releases/release-1.md</small>" in scope
    assert "<b>G1</b> Athletes train every week" in scope
    assert "<b>KIOSK-1</b> Athletes check in with a PIN" in scope and 'href="/item/NOD-2"' in scope
    assert "<b>CHECKIN-1</b> Check in from Today" in scope and 'href="/item/NOD-5"' in scope
    assert "KIOSK-2" not in scope, "a proposed requirement names no release"
    assert 'id="d-scope"' not in get(server, "/cycle/feature-bucket")[1], "no release file, no scope"
    assert 'id="d-scope"' not in get(team.start(spec_dir=None), "/cycle/release-1")[1]


def test_agent_prompt_leaves_the_status_to_whoever_handed_the_item_over(team):
    item = SimpleNamespace(identifier="NOD-6", title="Loose end", description=None, plan_path=None, memory_path=None, branch_name=None)
    prompt = agent_prompt(item, "Keep it small.")
    assert "--status" not in prompt and "done" not in prompt.lower(), "only the lead moves an item"
    assert 'nod task comment NOD-6 "<text>"' in prompt and "Keep it small." in prompt
