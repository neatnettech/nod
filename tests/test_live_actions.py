"""The pages can change the project through POST /api, and with an agent command hand an item over."""
import json
import re
import shlex
import sys
import threading
import time
import urllib.error
import urllib.request

import pytest

from nod.cli.live import make_server
from nod.infrastructure.database import create_session_factory
from test_live import get
from test_llm_pointers import repo, run

# stands in for a real agent: prints the prompt it was given, like `claude -p` prints its answer
ECHO_AGENT = shlex.join([sys.executable, "-c", "import sys; print('PROMPT', sys.argv[1])"])


@pytest.fixture
def live(tmp_path):
    root = repo(tmp_path)
    run("module", "add", "Vault", cwd=root)
    run("cycle", "add", "Sprint 1", cwd=root)
    run("task", "add", "First", "--cycle", "sprint-1", cwd=root)
    servers = []

    def start(**options):
        server = make_server(create_session_factory(root / ".nod" / "nod.db"), port=0, root=root, **options)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return server

    yield root, start
    for server in servers:
        server.shutdown()
        server.server_close()


def token(server) -> str:
    return re.search(r'<meta name="nod-token" content="([^"]+)">', get(server)[1]).group(1)


def post(server, body, secret=None, host=None):
    request = urllib.request.Request(
        f"http://127.0.0.1:{server.server_port}/api", data=json.dumps(body).encode(), method="POST",
        headers={"Content-Type": "application/json", **({"X-Nod-Token": secret} if secret else {}), **({"Host": host} if host else {})},
    )
    try:
        with urllib.request.urlopen(request) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}") if "json" in exc.headers.get("Content-Type", "") else {}


def shown(root, identifier):
    return json.loads(run("task", "show", identifier, "--json", cwd=root).stdout)


def test_writes_need_the_page_token_and_a_local_host(live):
    root, start = live
    server = start()
    move = {"action": "update", "identifier": "NOD-1", "status": "in_progress"}
    assert post(server, move)[0] == 403
    assert post(server, move, secret="guess")[0] == 403
    assert post(server, move, secret=token(server), host="evil.example:8765")[0] == 403, "DNS rebinding"
    request = urllib.request.Request(f"http://127.0.0.1:{server.server_port}/", headers={"Host": "evil.example"})
    with pytest.raises(urllib.error.HTTPError) as refused:
        urllib.request.urlopen(request)
    assert refused.value.code == 403, "a foreign host cannot read the page, so it cannot read the token"
    assert shown(root, "NOD-1")["status"] == "todo"
    assert token(start()) != token(server), "every server run has its own token"


def test_move_edit_create_and_cycle_from_the_page(live):
    root, start = live
    server = start()
    secret = token(server)

    assert post(server, {"action": "update", "identifier": "NOD-1", "status": "in_progress"}, secret) == (200, {})
    status, refused = post(server, {"action": "update", "identifier": "NOD-1", "status": "backlog"}, secret)
    assert status == 400 and "cannot go from in_progress to backlog" in refused["error"], "the same rules as the CLI"

    edit = {"action": "update", "identifier": "NOD-1", "title": "Renamed", "priority": "urgent", "due": "2026-12-01",
            "estimate": "2.5", "module": "vault", "cycle": "sprint-1", "description": "Now with <b>text</b>"}
    assert post(server, edit, secret)[0] == 200
    item = shown(root, "NOD-1")
    assert (item["title"], item["priority"], item["due_date"], item["estimate"]) == ("Renamed", "urgent", "2026-12-01", 2.5)
    assert item["status"] == "in_progress" and item["module_id"], "an edit leaves the status alone"
    assert post(server, {"action": "update", "identifier": "NOD-1", "title": " "}, secret)[0] == 400
    assert post(server, {"action": "update", "identifier": "NOD-1", "estimate": "lots"}, secret)[0] == 400
    assert post(server, {"action": "update", "identifier": "NOD-9", "title": "x"}, secret)[0] == 400

    status, made = post(server, {"action": "create", "title": "From the page", "type": "bug", "priority": "high",
                                 "status": "backlog", "cycle": "sprint-1", "module": "", "due": "", "estimate": ""}, secret)
    assert status == 200 and shown(root, made["identifier"])["type"] == "bug"
    assert post(server, {"action": "create", "title": "Shortcut", "status": "done"}, secret)[0] == 400
    assert post(server, {"action": "create", "title": ""}, secret)[0] == 400

    assert post(server, {"action": "cycle", "identifier": "sprint-1", "status": "active", "start": "2026-11-01", "end": "2026-11-14"}, secret)[0] == 200
    cycle = json.loads(run("cycle", "show", "sprint-1", "--json", cwd=root).stdout)
    assert (cycle["status"], cycle["start_date"], cycle["end_date"]) == ("active", "2026-11-01", "2026-11-14")
    assert post(server, {"action": "cycle", "identifier": "sprint-1", "start": "2026-12-01"}, secret)[0] == 400, "start after end"
    assert post(server, {"action": "nope", "identifier": "NOD-1"}, secret)[0] == 400

    # the interactive layer is two files served from a fixed list, never from a path in the request
    assert "function enhance" in get(server, "/static/app.js")[1] and "dialog.modal" in get(server, "/static/app.css")[1]
    assert get(server, "/static/live.py")[0] == 404 and get(server, "/static/../live.py")[0] == 404
    home = get(server)[1]
    assert '<link rel="stylesheet" href="/static/app.css">' in home and '<script src="/static/app.js" defer>' in home
    assert '<dialog id="new-item" class="modal"' in home and "nod-transitions" in home

    # the pages carry what the script needs: drop targets, draggable cards, forms
    board = get(server, "/cycle/sprint-1")[1]
    assert 'class="panel col" data-status="in_progress"' in board and "draggable=true" in board
    assert 'data-action="create"' in board and 'name="cycle" value="sprint-1"' in board and 'data-action="cycle"' in board
    # a + on the columns a new item may start in, and a filter that also knows each card's module
    assert 'data-new-status="todo"' in board and 'data-new-status="done"' not in board
    assert 'id="filter"' in board and 'data-module="Vault"' in board and 'data-filter="Vault"' in board
    # the figures on top, then the cycle itself, then the filter and the board
    assert board.index('class="summary"') < board.index('class="release"') < board.index('id="filter"') < board.index('class="kanban"')
    page = get(server, "/item/NOD-1")[1]
    # the moves allowed from in_progress sit on top; editing is a dialog; the rest is tabs
    assert 'data-move="hold"' in page and 'data-move="backlog"' not in page
    assert '<dialog id="edit-item" class="modal"' in page and 'data-action="update"' in page
    assert "Now with &lt;b&gt;text&lt;/b&gt;</textarea>" in page
    assert 'role="tablist"' in page and 'href="#history"' in page and 'id="p-history" role="tabpanel"' in page
    assert 'href="#team"' in page and 'data-action="delegate"' not in page, "Hand to team always, a one shot agent only with --agent"

    # what the search box offers: every item, read only, and only to a local page
    status, body = get(server, "/items.json")
    assert status == 200 and {"id": "NOD-1", "title": "Renamed"} in json.loads(body)["items"]
    request = urllib.request.Request(f"http://127.0.0.1:{server.server_port}/items.json", headers={"Host": "evil.example"})
    with pytest.raises(urllib.error.HTTPError) as refused:
        urllib.request.urlopen(request)
    assert refused.value.code == 403


def test_delegating_starts_the_agent_command_on_the_item(live):
    root, start = live
    off = start()
    status, refused = post(off, {"action": "delegate", "identifier": "NOD-1"}, token(off))
    assert status == 400 and "No agent configured" in refused["error"]
    assert 'data-action="delegate"' not in get(off, "/item/NOD-1")[1]

    run("task", "set", "NOD-1", "--description", "Do the thing; rm -rf $(HOME)", cwd=root)
    server = start(agent=ECHO_AGENT)
    secret = token(server)
    assert 'data-action="delegate"' in get(server, "/item/NOD-1")[1]
    status, out = post(server, {"action": "delegate", "identifier": "NOD-1", "note": "Keep it small."}, secret)
    assert (status, out) == (200, {"goto": "/item/NOD-1"})
    assert shown(root, "NOD-1")["status"] == "in_progress", "handing over starts the item"

    for _ in range(50):  # the agent is its own process
        log = get(server, "/agent/NOD-1")[1]
        if "nod task show NOD-1" in log:
            break
        time.sleep(0.1)
    assert "PROMPT Work on nod work item NOD-1: First" in log
    assert "rm -rf $(HOME)" in log and "Keep it small." in log, "item text reaches the agent as one literal argument"
    assert "Agent log" in get(server, "/item/NOD-1")[1]
    assert (root / ".nod" / "agents" / ".gitignore").read_text() == "*\n"

    run("task", "set", "NOD-1", "--status", "done", cwd=root)
    status, refused = post(server, {"action": "delegate", "identifier": "NOD-1"}, secret)
    assert status == 400 and "reopen it" in refused["error"]
    missing = start(agent="no-such-agent-binary -p")
    assert "not found" in post(missing, {"action": "delegate", "identifier": "NOD-1"}, token(missing))[1]["error"]


def test_an_agent_at_work_marks_its_item_everywhere(live):
    root, start = live
    run("cycle", "set", "sprint-1", "--status", "active", cwd=root)
    server = start(agent=shlex.join([sys.executable, "-c", "import time; time.sleep(5)"]))
    assert post(server, {"action": "delegate", "identifier": "NOD-1"}, token(server))[0] == 200
    # in progress is the status; working says an agent is at it right now: on the card, the line and the badge
    home = get(server)[1]
    assert 'class="note in_progress at-work"' in home and 'class="line at-work"' in home
    assert 'class="note in_progress at-work"' in get(server, "/cycle/sprint-1")[1]
    assert 'class="badge s-in_progress at-work"' in get(server, "/item/NOD-1")[1]
