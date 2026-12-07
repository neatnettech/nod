"""The chat panel proxies messages to a Claude Code style CLI, one run per message, one session per chat."""
import json
import sys
import threading
import time

import pytest

from nod.cli.live import make_server
from nod.infrastructure.database import create_session_factory
from test_live import get
from test_live_actions import post, token
from test_llm_pointers import repo, run

# Speaks the headless protocol the way `claude -p --output-format stream-json` does: one JSON event per line.
FAKE = """
import json, sys, time
args = sys.argv[1:]
prompt = args[args.index("-p") + 1]
mode = "resume" if "--resume" in args else "new"
session = args[args.index("--resume" if mode == "resume" else "--session-id") + 1]
def emit(event): print(json.dumps(event), flush=True)
emit({"type": "system", "subtype": "init", "session_id": session})
if "sleep" in prompt: time.sleep(30)
if "crash" in prompt: print("auth failed: please log in", flush=True); sys.exit(3)
emit({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {"command": "nod task list"}}]}})
emit({"type": "user", "message": {"content": [{"type": "tool_result", "content": "..."}]}})
emit({"type": "assistant", "message": {"content": [{"type": "text", "text": mode + " " + session + " | " + prompt}]}})
emit({"type": "result", "subtype": "success", "is_error": False, "result": "done", "session_id": session})
"""


@pytest.fixture
def chat(tmp_path):
    root = repo(tmp_path)
    run("task", "add", "First", cwd=root)
    fake = tmp_path / "fake_claude.py"
    fake.write_text(FAKE)
    servers = []

    def start(command=f"{sys.executable} {fake}"):
        server = make_server(create_session_factory(root / ".nod" / "nod.db"), port=0, root=root, chat=command)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return server

    yield start
    for server in servers:
        post(server, {"action": "chat_stop"}, token(server))
        server.shutdown()
        server.server_close()


def transcript(server, wait=True):
    for _ in range(100):
        state = json.loads(get(server, "/chat")[1])
        if not (wait and state["running"]):
            return state
        time.sleep(0.05)
    raise AssertionError("the chat never finished")


def test_chat_is_off_without_a_command(chat):
    server = chat(command=None)
    assert "nod-chat" not in get(server)[1]
    status, out = post(server, {"action": "chat", "message": "hello"}, token(server))
    assert status == 400 and "Chat is off" in out["error"]


def test_messages_run_the_command_and_follow_ups_resume_the_session(chat):
    server = chat()
    secret = token(server)
    assert '<meta name="nod-chat" content="on">' in get(server)[1]
    assert post(server, {"action": "chat", "message": "hello"})[0] == 403, "chat needs the page token like every write"
    assert post(server, {"action": "chat", "message": "  "}, secret)[0] == 400

    assert post(server, {"action": "chat", "message": "hello; rm -rf ~", "viewing": "/item/NOD-1"}, secret)[0] == 200
    first = transcript(server)["messages"]
    assert [m["role"] for m in first] == ["user", "tool", "assistant"]
    assert first[0]["text"] == "hello; rm -rf ~" and first[1]["text"] == "Bash: nod task list"
    mode, session = first[2]["text"].split(" | ")[0].split()
    assert mode == "new"
    assert "[The user is looking at nod work item NOD-1 (First) in the dashboard.]" in first[2]["text"]
    assert first[2]["text"].endswith("hello; rm -rf ~"), "the message reaches the command as one literal argument"

    post(server, {"action": "chat", "message": "and then?"}, secret)
    later = transcript(server)
    assert later["messages"][-1]["text"] == f"resume {session} | and then?", "a follow up continues the same session"
    assert json.loads(get(server, "/chat?after=3")[1])["messages"] == later["messages"][3:], "the page asks only for what is new"

    assert post(server, {"action": "chat_reset"}, secret)[0] == 200
    assert transcript(server) == {"messages": [], "total": 0, "running": False}
    post(server, {"action": "chat", "message": "again"}, secret)
    fresh = transcript(server)["messages"][-1]["text"]
    assert fresh.startswith("new ") and session not in fresh, "a new chat is a new session"


def test_a_running_answer_can_be_stopped_and_failures_are_shown(chat):
    server = chat()
    secret = token(server)
    post(server, {"action": "chat", "message": "sleep"}, secret)
    assert transcript(server, wait=False)["running"]
    status, out = post(server, {"action": "chat", "message": "impatient"}, secret)
    assert status == 400 and "still answering" in out["error"]
    assert post(server, {"action": "chat_stop"}, secret)[0] == 200
    stopped = transcript(server)
    assert not stopped["running"] and stopped["messages"][-1] == {"role": "error", "text": "Stopped."}

    post(server, {"action": "chat_reset"}, secret)
    post(server, {"action": "chat", "message": "crash"}, secret)
    failed = transcript(server)["messages"]
    assert failed[-1] == {"role": "error", "text": "auth failed: please log in"}, "what the command printed is what the person sees"
    post(server, {"action": "chat", "message": "retry"}, secret)
    assert transcript(server)["messages"][-1]["text"].startswith("new "), "a first turn that failed left no session to resume"

    missing = chat(command="no-such-chat-binary")
    assert "not found" in post(missing, {"action": "chat", "message": "hi"}, token(missing))[1]["error"]


def test_agent_is_on_by_default_and_no_agent_revokes_it(monkeypatch):
    from nod.cli import live
    monkeypatch.setattr(live.shutil, "which", lambda name: f"/usr/bin/{name}")
    agent, talk, claude = live.agent_commands(None, None)
    assert talk == live.DEFAULT_AGENT and claude == "/usr/bin/claude"
    assert agent is None, "Hand to team replaced the one shot agent: it runs only when given"
    assert "Bash(nod:*)" in talk and "acceptEdits" not in talk and "skip-permissions" not in talk, "the default cannot edit files"
    assert live.agent_commands("mine -p", None) == ("mine -p", live.DEFAULT_AGENT, "/usr/bin/claude"), "an explicit command replaces only its default"
    assert live.agent_commands("mine -p", "mine", off=True) == (None, None, None), "--no-agent wins over everything"
    monkeypatch.setattr(live.shutil, "which", lambda name: None)
    assert live.agent_commands(None, None) == (None, None, None), "no Claude Code installed, nothing to turn on"
    assert live.agent_commands(None, "other") == (None, "other", None)
