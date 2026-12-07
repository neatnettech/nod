"""Local live dashboard behind `nod serve`. Pages: `/` the overview, `/inbox` the items waiting on the owner,
`/cycle/<slug>` one cycle, `/unplanned` the items in no cycle, `/item/<identifier>` one work item,
`/agent/<identifier>` an agent's log, `/chat` the chat transcript, `/items.json` every item for the search box,
`/static/` the stylesheet and script. POST `/api` is the one write endpoint the pages use, and the only way an
agent, a chat turn or a resumed run is started. Every write it makes is in the journal, like a command's.
"""
import hmac
import json
import os
import re
import secrets
import shlex
import shutil
import signal
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit
from uuid import uuid4

from nod.application import spec as spec_tree
from nod.application.services import Services, today, utcnow
from nod.cli.live_ui import ASSETS, STATIC, head_tags
from nod.cli.report import render_cycle, render_dashboard, render_inbox, render_item
from nod.domain.enums import CycleStatus, Priority, RunStatus, WorkItemType
from nod.domain.errors import NodError, NotFoundError, ValidationError
from nod.domain.models import Cycle
from nod.infrastructure import journal
from nod.infrastructure.repositories import ProjectRepository

LOCAL_HOSTS = ("127.0.0.1", "localhost", "[::1]")
MAX_BODY = 64 * 1024
# the labels of the team protocol the pages act on: the owner wrote on the item (the lead routes it at its next
# tick), and a question waits on the owner
FROM_OWNER, WAITING_OWNER = "from-owner", "waiting-owner"
QUESTION, ANSWER = "Q (owner)", "A (owner)"  # how a question to the owner starts, and the owner's answer to it
# A live session: what `claude agents` says of one at work, idle at its prompt or waiting on one, and nod's own run
# statuses that may still be one. A message to a live session would start a copy of it, so the page offers attach;
# only an ended session gets a message.
ALIVE, ALIVE_RUNS = ("busy", "idle", "waiting"), (RunStatus.RUNNING, RunStatus.IDLE)
LIMIT = 600  # characters of a message kept in its line on the item, as the team's history hooks keep them
TEAM_OFF = "Claude Code is off for this server: no claude on PATH, or nod serve --no-agent."


# What `nod serve` runs when no command is given: Claude Code, allowed to drive nod and to read, nothing more.
# Editing files or running other commands takes an explicit --chat or --agent with the flags that grant it.
DEFAULT_AGENT = 'claude --allowedTools "Bash(nod:*)"'


def agent_commands(agent: str | None, chat: str | None, off: bool = False) -> tuple[str | None, str | None, str | None]:
    """The (one shot agent, chat, claude) commands to serve with. The chat defaults to Claude Code when it is
    installed, and claude, the CLI behind the runs' live status and resume, is Claude Code on PATH; the one shot
    agent runs only when given. off (`--no-agent`) wins over everything, an explicit command over the default."""
    if off:
        return None, None, None
    found = shutil.which("claude")
    return agent, chat or (DEFAULT_AGENT if found else None), found


def current_cycle(services, ref: str | None = None):
    """The named cycle, else the active one, else an open one whose dates include today."""
    if ref:
        return services.cycles.get(ref)
    cycles = services.cycles.list()
    now = today()
    open_ = [c for c in cycles if c.status in (CycleStatus.ACTIVE, CycleStatus.UPCOMING)]
    return next(
        (c for c in open_ if c.status == CycleStatus.ACTIVE),
        next((c for c in open_ if c.start_date and c.end_date and c.start_date <= now <= c.end_date), None),
    )


class Agents:
    """Starts the user's agent command on a work item and keeps what it prints. The command is whatever
    `nod serve --agent` was given; without it nothing can be started."""

    def __init__(self, command: str | None, root: Path, log_dir: Path):
        self.command = shlex.split(command) if command else None
        self.root, self.log_dir = root, log_dir
        self.processes: dict[str, subprocess.Popen] = {}

    def is_running(self, identifier: str) -> bool:
        process = self.processes.get(identifier)
        return process is not None and process.poll() is None

    def running(self) -> set[str]:
        return {identifier for identifier in self.processes if self.is_running(identifier)}

    def check(self) -> None:
        if not self.command:
            raise ValidationError('No agent configured. Start the server with: nod serve --agent "<command>"')
        if not shutil.which(self.command[0]):
            raise ValidationError(f"Agent command not found: {self.command[0]}")

    def _logs(self, identifier: str) -> list[Path]:
        safe = re.sub(r"[^A-Za-z0-9_]", "_", identifier)
        return sorted(self.log_dir.glob(f"{safe}.*.log"))

    def start(self, identifier: str, prompt: str) -> None:
        self.log_dir.mkdir(parents=True, exist_ok=True)
        ignore = self.log_dir / ".gitignore"
        if not ignore.exists():
            ignore.write_text("*\n")  # .nod travels with the repository, agent logs should not
        safe = re.sub(r"[^A-Za-z0-9_]", "_", identifier)
        log = self.log_dir / f"{safe}.{utcnow().strftime('%Y%m%dT%H%M%SZ')}.log"
        with log.open("wb") as out:
            # no shell: the prompt is one argument, so item text can never become a command.
            # Its own session, so it outlives a Ctrl C on the server.
            self.processes[identifier] = subprocess.Popen(
                [*self.command, prompt], cwd=self.root, stdin=subprocess.DEVNULL,
                stdout=out, stderr=subprocess.STDOUT, start_new_session=True,
            )

    def state(self, identifier: str, lines: int = 40) -> dict | None:
        """The latest run on an item: whether it still runs, and the tail of its output."""
        logs = self._logs(identifier)
        if not logs:
            return None
        text = logs[-1].read_bytes()[-8000:].decode(errors="replace")
        return {"running": self.is_running(identifier), "name": logs[-1].name, "log": "\n".join(text.splitlines()[-lines:])}

    def full_log(self, identifier: str) -> str | None:
        logs = self._logs(identifier)
        return logs[-1].read_text(errors="replace") if logs else None


class Team:
    """The Claude Code sessions behind the runs on items (`nod run add`): their live status, and a message that
    resumes one. claude is the Claude Code CLI; without it (not installed, or `--no-agent`) the pages show nod's own
    run status and offer no message box."""

    def __init__(self, claude: str | None, root: Path):
        self.claude, self.root = claude, root

    def live(self) -> dict[str, dict] | None:
        """Every session `claude agents --json --all` lists, finished background ones too, by session id. None when
        there is no CLI or it gives no list: the pages then fall back on nod's own run status."""
        if not self.claude:
            return None
        try:
            out = subprocess.run(
                [self.claude, "agents", "--json", "--all"], cwd=self.root, stdin=subprocess.DEVNULL,
                capture_output=True, text=True, timeout=10,
            )
            listed = json.loads(out.stdout)
        except (OSError, subprocess.SubprocessError, ValueError):
            return None
        if not isinstance(listed, list):
            return None
        return {x["sessionId"]: x for x in listed if isinstance(x, dict) and isinstance(x.get("sessionId"), str)}

    def resume(self, run: dict, text: str, cwd: str | None) -> None:
        """Continue an ended session in the background with a message, in the folder it ran in when
        Claude Code still lists it. NOD_ACTOR names its role, so what it writes to nod is under its own name."""
        folder = cwd if cwd and Path(cwd).is_dir() else self.root
        try:
            # no shell: the message is one argument. No pipes: a background session may hold them open for its life
            code = subprocess.run(
                [self.claude, "--bg", "--resume", run["session"], _operand(text)], cwd=folder,
                env=os.environ | {"NOD_ACTOR": run["role"]},
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60,
            ).returncode
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValidationError(f"Could not resume {run['session']}: {exc}") from None
        if code:
            raise ValidationError(
                f"claude --bg --resume {run['session']} exited with code {code}. Run it in a terminal to see why."
            )


def run_view(run: dict, live: dict | None) -> dict:
    """A run as the pages show it. state: what Claude Code says of the session (busy, idle, waiting and why, or how a
    finished one ended), ended when it no longer lists it, nod's own run status without the CLI. alive: the session
    still runs, so the page offers attach rather than a message. cwd: the folder the session ran in, when listed."""
    entry = None if live is None else live.get(run["session"])
    if live is None:
        state, alive = run["status"], run["status"] in ALIVE_RUNS
    elif entry is None:
        state, alive = "ended", False
    else:
        status = str(entry.get("status") or "unknown")
        state, alive = status + (f": {entry['waitingFor']}" if entry.get("waitingFor") else ""), status in ALIVE
    attach = shlex.join(["claude", "attach", run["name"] or run["session"]])
    return run | {"state": state, "alive": alive, "attach": attach, "cwd": entry and entry.get("cwd")}


def _operand(text: str) -> str:
    """Text handed to Claude Code as one argument. Its parser reads an argument that starts with a dash as an option
    and takes no `--` to stop that, so such a text, say a message that opens with a list, gets a leading space."""
    return " " + text if text.startswith("-") else text


def _clip(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= LIMIT else text[:LIMIT] + " (cut)"


def spec_section(spec_dir: Path | None, ref: str | None, items) -> dict | None:
    """The part of the spec tree a spec ref names: its capability, its requirement (None for a capability itself), the
    capability file's prose, and the item of each spec id. None without a spec tree or when the ref is not in it."""
    if not ref or not spec_dir or not spec_dir.is_dir():
        return None
    for cap in spec_tree.load(spec_dir).capabilities:
        req = next((r for r in cap.requirements if r.id == ref), None)
        if cap.id == ref or req:
            path = spec_dir.resolve() / Path(*Path(cap.file).parts[-2:])  # <area folder>/<file>, as load found it
            text = path.read_text(encoding="utf-8-sig", errors="replace") if path.is_file() else ""
            return {
                "capability": cap, "requirement": req, "prose": spec_tree.prose(text),
                "items": {x.spec_ref: x.identifier for x in items if x.spec_ref},
            }
    return None


def release_scope(spec_dir: Path | None, slug: str, items) -> dict | None:
    """A cycle's release in the spec tree: the goals it names, with their titles, and the requirements whose release
    it is, each with the item that carries it (None before a sync made one). None without that release file, or when
    the file does not load: nod spec check says why."""
    if not spec_dir or not (spec_dir / "releases" / f"{slug}.md").is_file():
        return None
    spec = spec_tree.load(spec_dir)
    release = next((r for r in spec.releases if r.slug == slug), None)
    if release is None:
        return None
    by_ref = {x.spec_ref: x for x in items if x.spec_ref}
    return {
        "release": release, "goals": [(g, spec.goals.get(g, "")) for g in release.goals],
        "requirements": [(r, by_ref.get(r.id)) for c in spec.capabilities for r in c.requirements if r.release == slug],
    }


CHAT_SYSTEM = (
    "You are talking with the user through the nod dashboard of this repository. Work here is tracked with the nod "
    "CLI: nod task list, nod task show <id>, nod task add, nod task set <id> --status <status>, nod board, nod cycle list. "
    "Statuses move one step at a time (backlog, todo, in_progress, done; hold is the blocked side step) and a refused "
    "move names the statuses allowed next. The dashboard shows changes you make through nod as they happen."
)


class Chat:
    """One conversation between the page and the user's chat command (`nod serve --chat`), which has to speak
    the Claude Code headless protocol: nod adds -p, the message, stream-json output and the session flags.
    Every message is one run of the command; the session id ties the runs into a conversation."""

    def __init__(self, command: str | None, root: Path):
        self.command = shlex.split(command) if command else None
        self.root = root
        self.messages: list[dict] = []  # {"role": user | assistant | tool | error, "text": str}
        self.session: str | None = None
        self.process: subprocess.Popen | None = None
        self.lock = threading.Lock()

    def running(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def state(self, after: int = 0) -> dict:
        with self.lock:
            return {"messages": self.messages[max(after, 0):], "total": len(self.messages), "running": self.running()}

    def send(self, text: str, viewing: str = "") -> None:
        if not self.command:
            raise ValidationError('Chat is off. Start the server with: nod serve --chat "<command>"')
        if not shutil.which(self.command[0]):
            raise ValidationError(f"Chat command not found: {self.command[0]}")
        text = text.strip()
        if not text:
            raise ValidationError("Message cannot be empty.")
        if self.running():
            raise ValidationError("The agent is still answering. Wait for it, or stop it.")
        first = self.session is None
        if first:
            self.session = str(uuid4())
        prompt = f"[The user is looking at {viewing} in the dashboard.]\n\n{text}" if viewing else text
        session = ["--session-id", self.session, "--append-system-prompt", CHAT_SYSTEM] if first else ["--resume", self.session]
        with self.lock:
            self.messages.append({"role": "user", "text": text})
        # no shell: the message is one argument. Its own process group, so stop() reaches what it started.
        self.process = subprocess.Popen(
            [*self.command, "-p", _operand(prompt), "--output-format", "stream-json", "--verbose", *session],
            cwd=self.root, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, errors="replace", start_new_session=True,
        )
        threading.Thread(target=self._read, args=(self.process, first), daemon=True).start()

    def _add(self, role: str, text: str) -> None:
        if text and text.strip():
            with self.lock:
                self.messages.append({"role": role, "text": text.strip()})

    def _read(self, process: subprocess.Popen, first: bool) -> None:
        answered, noise = False, []
        for line in process.stdout:
            try:
                event = json.loads(line)
            except ValueError:
                noise.append(line.rstrip())  # not protocol: most likely the command complaining
                continue
            if not isinstance(event, dict):
                continue
            if event.get("type") == "assistant":
                for block in (event.get("message") or {}).get("content") or []:
                    if block.get("type") == "text":
                        answered = True
                        self._add("assistant", block.get("text", ""))
                    elif block.get("type") == "tool_use":
                        detail = block.get("input") or {}
                        shown = detail.get("command") or detail.get("file_path") or json.dumps(detail)
                        self._add("tool", f"{block.get('name', 'tool')}: {str(shown)[:300]}")
            elif event.get("type") == "result" and event.get("is_error"):
                self._add("error", str(event.get("result") or event.get("subtype") or "The agent reported an error."))
        code = process.wait()
        if code and code != -signal.SIGTERM:
            self._add("error", "\n".join(noise[-8:]) or f"The chat command exited with code {code}.")
        if first and not answered:
            self.session = None  # nothing was started, so there is nothing to resume

    def stop(self) -> None:
        if self.running():
            os.killpg(self.process.pid, signal.SIGTERM)
            self.process.wait(timeout=5)
            self._add("error", "Stopped.")

    def reset(self) -> None:
        self.stop()
        with self.lock:
            self.messages, self.session = [], None


def agent_prompt(item, note: str = "") -> str:
    parts = [
        f"Work on nod work item {item.identifier}: {item.title}",
        item.description or "",
        f"A plan for it is at {item.plan_path}." if item.plan_path else "",
        f"Notes from earlier work are at {item.memory_path}." if item.memory_path else "",
        f"Use branch {item.branch_name}." if item.branch_name else "",
        note.strip(),
        "This repository tracks its work with nod. Leave the item's status alone: whoever handed you the item moves it.\n"
        f'* Write what you did, what you found and what blocks you on the item: nod task comment {item.identifier} "<text>"\n'
        f"* Read the item any time with: nod task show {item.identifier}",
    ]
    return "\n\n".join(p for p in parts if p)


def item_page(services, project, item, modules, agents: Agents, team: Team, spec_dir: Path | None, inbox: int) -> str:
    graph = services.graph()
    items = services.items.list(project.id)
    by_identifier = {x.identifier: x for x in items}
    me = item.identifier

    def linked(relation_out, relation_in):
        """Items reached by an outgoing edge of one relation or an incoming edge of the other."""
        out = [v for v in graph.successors(me) if graph.edges[me, v].get("relation") == relation_out]
        out += [u for u in graph.predecessors(me) if graph.edges[u, me].get("relation") == relation_in]
        return [by_identifier[i] for i in sorted(set(out), key=lambda i: by_identifier[i].sequence_id)]

    cycles = services.cycles.list()
    runs = services.runs(item=item)
    live = team.live() if runs else None  # Claude Code is asked only about an item that has runs
    return render_item(
        project, item,
        module=next((m for m in modules if m.id == item.module_id), None),
        cycle=next((c for c in cycles if c.id == item.cycle_id), None),
        parent=services.items.get_by_id(item.parent_id) if item.parent_id else None,
        children=services.children(item),
        # depends_on points at the prerequisite, blocks points away from it
        needs=linked("depends_on", "blocks"),
        unblocks=linked("blocks", "depends_on"),
        history=services.history(item),
        modules=modules, cycles=cycles,
        activity=services.activity(item), assignee=services.member_names().get(item.assignee_id),
        labels=services.label_names().get(item.id, []),
        runs=[run_view(r, live) for r in runs],
        can_resume=team.claude is not None, spec=spec_section(spec_dir, item.spec_ref, items),
        can_delegate=agents.command is not None, agent=agents.state(item.identifier), inbox=inbox,
    )


def inbox_entries(services) -> list[tuple]:
    """Every item waiting on the owner, with its latest Q (owner) comment, or None when it has none yet."""
    return [
        (x, next((c for c in reversed(services.comments(x)) if c["body"].startswith(QUESTION)), None))
        for x in services.items.list(services.project.id, labels=[WAITING_OWNER])
    ]


def _text(data: dict, key: str) -> str | None:
    """A field the form sent, or None when it is absent: None leaves the stored value alone."""
    value = data.get(key)
    if value is not None and not isinstance(value, str):
        raise ValidationError(f"{key} must be text.")
    return value


def _hours(data: dict) -> float | None:
    value = data.get("estimate")
    if value in (None, ""):
        return None
    try:
        hours = float(value)
    except (TypeError, ValueError):
        raise ValidationError("Estimate must be a number of hours.") from None
    if hours < 0:
        raise ValidationError("Estimate cannot be negative.")
    return hours


def apply(
    services, agents: Agents, data: dict, chat: Chat | None = None, team: Team | None = None, actor: str | None = None,
) -> dict:
    """Run one action a page sent, its writes made through the services as actor. Raises NodError with a message fit
    to show the person."""
    action, ref = data.get("action"), _text(data, "identifier")
    if chat and action == "chat":
        viewing = ""
        if (path := _text(data, "viewing") or "").startswith("/item/"):
            item = services.items.get(services.project.id, unquote(path.removeprefix("/item/")))
            viewing = f"nod work item {item.identifier} ({item.title})" if item else ""
        chat.send(_text(data, "message") or "", viewing)
        return {}
    if chat and action == "chat_stop":
        chat.stop()
        return {}
    if chat and action == "chat_reset":
        chat.reset()
        return {}
    if action == "create":
        module, cycle = services.scope(_text(data, "module") or None, _text(data, "cycle") or None)
        try:
            type_, priority = WorkItemType(data.get("type") or "task"), Priority(data.get("priority") or "medium")
        except ValueError as exc:
            raise ValidationError(str(exc)) from None
        item = services.create_task(
            _text(data, "title") or "", description=_text(data, "description") or None, type_=type_, priority=priority,
            module=module, cycle=cycle, estimate=_hours(data), status=_text(data, "status") or None,
            due=_text(data, "due") or None, actor=actor,
        )
        return {"identifier": item.identifier}
    if not ref:
        raise ValidationError("identifier is required.")
    if action == "cycle":
        try:
            services.update_cycle(ref, status=_text(data, "status") or None, start=_text(data, "start") or None, end=_text(data, "end") or None)
        except ValueError as exc:
            raise ValidationError(str(exc)) from None
        return {}
    if action == "update":
        title = _text(data, "title")
        if title is not None and not title.strip():
            raise ValidationError("Title cannot be empty.")
        module, cycle = services.scope(_text(data, "module") or None, _text(data, "cycle") or None)
        try:
            services.update_task(
                ref, title=title, description=_text(data, "description"), status=_text(data, "status") or None,
                priority=_text(data, "priority") or None, module=module, cycle=cycle, estimate=_hours(data),
                due=_text(data, "due"), actor=actor,
            )
        except ValueError as exc:
            raise ValidationError(str(exc)) from None
        return {}
    if action == "reply":  # the owner's words on the item, for the lead to route; on an item waiting on the owner, the answer
        text = (_text(data, "message") or "").strip()
        item = services.items.get(services.project.id, ref)
        if text and item and WAITING_OWNER in services.label_names().get(item.id, []) and not text.startswith(ANSWER):
            text = f"{ANSWER}: {text}"  # the lead looks for an A line after the last Q
        services.comment(ref, text, actor=actor)
        services.label_task(ref, add=[FROM_OWNER], actor=actor)
        return {}
    if action == "hand":  # Hand to team: the lead picks the item up at its next tick; its status stays
        if note := (_text(data, "note") or "").strip():
            services.comment(ref, note, actor=actor)
        services.label_task(ref, add=[FROM_OWNER], actor=actor)
        return {}
    if action == "resume":  # a message to an ended run: resumes its session and reopens the run
        run = services.find_run(_text(data, "session") or "")
        if run is None or run["item"] != ref.upper():
            raise NotFoundError(f"{ref.upper()} has no run with that session.")
        text = (_text(data, "message") or "").strip()
        if not text:
            raise ValidationError("A message cannot be empty.")
        if team is None or not team.claude:
            raise ValidationError(TEAM_OFF)
        # ponytail: two messages sent at once can both find the run ended and resume it twice (Claude Code then starts a
        # copy and says so); a lock per session if that ever bites
        view = run_view(run, team.live())
        if view["alive"]:
            raise ValidationError(f"{run['name'] or run['session']} is {view['state']}: attach to it with {view['attach']}")
        team.resume(run, text, view["cwd"])
        services.comment(run["item"], f"Sent to {run['name'] or run['session']}: {_clip(text)}", actor=actor)
        services.add_run(run["item"], run["role"], run["session"], actor=actor)
        return {}
    if action == "delegate":  # the one shot agent of nod serve --agent; like every agent, it leaves the status alone
        item = services.items.get(services.project.id, ref)
        if not item:
            raise NotFoundError(f"Work Item not found: {ref}")
        agents.check()
        if agents.is_running(item.identifier):
            raise ValidationError(f"An agent is already working on {item.identifier}.")
        agents.start(item.identifier, agent_prompt(item, _text(data, "note") or ""))
        return {"goto": f"/item/{quote(item.identifier, safe='')}"}
    raise ValidationError(f"Unknown action: {action!r}")


def make_server(
    factory, port: int = 8765, ref: str | None = None, agent: str | None = None,
    root: Path | None = None, log_dir: Path | None = None, chat: str | None = None,
    claude: str | None = None, actor: str | None = "owner", spec_dir: Path | None = None,
) -> ThreadingHTTPServer:
    """agent: the command `nod serve --agent` was given, run in root with the item as its last argument.
    chat: the command `nod serve --chat` was given, run in root once per message of the chat panel.
    claude: the Claude Code CLI behind the runs' live status and the message that resumes a run; None turns both off.
    actor: who the pages write as. spec_dir: the spec tree the item pages and the release view read."""
    root = root or Path.cwd()
    agents = Agents(agent, root, log_dir or root / ".nod" / "agents")
    talk = Chat(chat, root)
    team = Team(claude, root)
    token = secrets.token_urlsafe(24)  # proves a POST comes from a page this server rendered
    db = Path(factory.kw["bind"].url.database)  # where the journal goes: beside the database

    def page(path: str) -> str | None:
        # a fresh session per request, so every load sees what other processes committed
        with factory() as session:
            project = ProjectRepository(session).get()
            services = Services(session, project)
            modules, cycles = services.modules.list(), services.cycles.list()
            if path == "/inbox":
                return render_inbox(project, cycles, modules, inbox_entries(services))
            inbox = len(services.items.list(project.id, labels=[WAITING_OWNER]))
            if path == "/":
                return render_dashboard(
                    project, cycles, services.items.list(project.id), modules,
                    current=current_cycle(services, ref),
                    activity=services.history(limit=8), worked=services.worked(), running=agents.running(), inbox=inbox,
                )
            if path == "/unplanned":
                cycle = Cycle(uuid4(), project.id, "No cycle", "unplanned", status=CycleStatus.UPCOMING)
                items = [x for x in services.items.list(project.id) if x.cycle_id is None]
                return render_cycle(
                    project, cycle, items, modules, live=True, real=False, running=agents.running(), cycles=cycles, inbox=inbox,
                )
            if path.startswith("/cycle/") and (cycle := services.cycles.get(path.removeprefix("/cycle/"))):
                items = services.items.list(project.id, cycle=cycle)
                return render_cycle(
                    project, cycle, items, modules, live=True, running=agents.running(), cycles=cycles, inbox=inbox,
                    scope=release_scope(spec_dir, cycle.slug, services.items.list(project.id)),
                )
            if path.startswith("/item/") and (item := services.items.get(project.id, unquote(path.removeprefix("/item/")))):
                return item_page(services, project, item, modules, agents, team, spec_dir, inbox)
            return None

    def record(data: dict, result: str, message: str | None = None, made: str | None = None) -> None:
        """A page's write in the journal, like a command's: nod serve, the action, its target, then the fields the page
        sent. The chat panel's turns write nothing to nod and are left out."""
        action = str(data.get("action"))
        if action in ("chat", "chat_stop", "chat_reset"):
            return
        target = str(data.get("identifier") or "")
        sent = [arg for k, v in data.items() if k not in ("action", "identifier") and v not in (None, "") for arg in (f"--{k}", v)]
        items = [target.upper()] if target and action != "cycle" else []
        journal.append(
            db, actor=actor or None, command=["nod", "serve", action, *([target] if target else []), *sent], result=result,
            message=message, items=items + ([made] if made else []),
        )

    class Handler(BaseHTTPRequestHandler):
        def _local(self) -> bool:
            # a page on another site can aim a browser at 127.0.0.1 under its own name (DNS rebinding);
            # the Host header gives that away
            if self.headers.get("Host", "").rsplit(":", 1)[0] in LOCAL_HOSTS:
                return True
            self._send(403, "text/plain", "Forbidden")
            return False

        def do_GET(self):
            if not self._local():
                return
            path = self.path.split("?")[0]
            if path == "/chat":
                after = parse_qs(urlsplit(self.path).query).get("after", ["0"])[0]
                return self._json(200, talk.state(int(after) if after.isdigit() else 0))
            if path == "/items.json":
                with factory() as session:
                    project = ProjectRepository(session).get()
                    items = Services(session, project).items.list(project.id)
                    return self._json(200, {"items": [{"id": x.identifier, "title": x.title} for x in items]})
            if path.startswith("/static/"):
                name = path.removeprefix("/static/")
                if name not in ASSETS:  # a fixed list, never a path built from the request
                    return self._send(404, "text/plain", "Not found")
                return self._send(200, ASSETS[name], (STATIC / name).read_text(encoding="utf-8"))
            if path.startswith("/agent/"):
                log = agents.full_log(unquote(path.removeprefix("/agent/")))
                return self._send(200, "text/plain", log) if log is not None else self._send(404, "text/plain", "Not found")
            html = page(path)
            if html is None:
                return self._send(404, "text/plain", "Not found")
            # last in <head>, so app.css comes after the page's own styles and can override them
            self._send(200, "text/html", html.replace("</head>", head_tags(token, chat=talk.command is not None) + "</head>", 1))

        def do_POST(self):
            if not self._local():
                return
            if self.path != "/api":
                return self._send(404, "text/plain", "Not found")
            # a custom header cannot be sent across origins without a preflight this server never grants
            if not hmac.compare_digest(self.headers.get("X-Nod-Token", ""), token):
                return self._json(403, {"error": "Forbidden"})
            try:
                length = int(self.headers.get("Content-Length", ""))
            except ValueError:
                return self._json(400, {"error": "Content-Length is required."})
            if not 0 < length <= MAX_BODY:
                return self._json(413, {"error": "Request too large."})
            try:
                data = json.loads(self.rfile.read(length))
                if not isinstance(data, dict):
                    raise ValueError
            except ValueError:
                return self._json(400, {"error": "Body must be a JSON object."})
            try:
                with factory() as session:
                    result = apply(Services(session, ProjectRepository(session).get()), agents, data, talk, team, actor)
            except NodError as exc:
                record(data, "refused", str(exc))
                return self._json(400, {"error": str(exc)})
            except Exception as exc:
                record(data, "error", f"{type(exc).__name__}: {exc}")
                raise
            record(data, "ok", made=result.get("identifier"))
            self._json(200, result)

        def _json(self, status: int, body: dict):
            self._send(status, "application/json", json.dumps(body))

        def _send(self, status: int, content_type: str, body: str):
            data = body.encode()
            self.send_response(status)
            self.send_header("Content-Type", f"{content_type}; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    # loopback only: the pages can change the project and, with --agent, start a process
    return ThreadingHTTPServer(("127.0.0.1", port), Handler)
