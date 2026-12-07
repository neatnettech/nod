from collections import Counter
from datetime import date
from functools import wraps
from pathlib import Path
import json
import os
import re
import shlex

import typer
from rich.console import Console
from rich.table import Table
from rich.text import Text
from sqlalchemy.exc import SQLAlchemyError

from nod.application.services import Services, is_overdue, missing_placement
from nod.cli.report import event_detail
from nod.domain.enums import ModuleStatus, Priority, WorkItemStatus, WorkItemType
from nod.domain.errors import NodError
from nod.infrastructure import journal
from nod.infrastructure.database import (
    create_schema, create_session_factory, db_path, export_database, import_database,
)
from nod.infrastructure.repositories import ProjectRepository
from nod.infrastructure.git import GitService

app = typer.Typer(no_args_is_help=True)
module_app = typer.Typer(no_args_is_help=True, help="Manage modules.")
cycle_app = typer.Typer(no_args_is_help=True, help="Manage cycles.")
task_app = typer.Typer(no_args_is_help=True, help="Manage work items.")
run_app = typer.Typer(no_args_is_help=True, help="Track the agent sessions working on items.")
spec_app = typer.Typer(no_args_is_help=True, help="Check a spec tree, such as docs/spec, and sync nod to it.")
app.add_typer(module_app, name="module")
app.add_typer(cycle_app, name="cycle")
app.add_typer(task_app, name="task")
app.add_typer(run_app, name="run")
app.add_typer(spec_app, name="spec")

console = Console(markup=False)  # stored titles and names are data, never Rich markup

_UNITS = {"h": 1, "m": 1 / 60, "d": 8}

AS_HELP = "Who makes this change: a member name, added to the project on first use. Logged with the change."
SPEC_HELP = "The requirement the item implements, such as KIOSK-4; unique in the project."

# The commands the journal logs whatever their result; spec sync only with --apply. A read is logged when it is
# refused or fails, or always with NOD_LOG_READS=1.
WRITES = {
    "init", "export", "import", "depends", "relate", "module add", "module set", "cycle add", "cycle set",
    "task add", "task set", "task comment", "task label", "run add", "run set", "spec sync",
}
_run: dict = {}  # the running command as the journal sees it: path and params, then whatever it noted


def note(**fields) -> None:
    """Tell the journal more about the running command: the items it touched, or what a deliberate exit means
    (result and message)."""
    _run.update(fields)


def as_option(default: str | None = None):
    """The --as option: NOD_ACTOR from the environment, when set, comes before the default."""
    return typer.Option(default, "--as", envvar="NOD_ACTOR", help=AS_HELP)


def require_project():
    db = db_path()
    if not db.exists():
        raise typer.BadParameter("Nod is not initialized. Run `nod init` first.")
    factory = create_session_factory(db)
    session = factory()
    try:
        project = ProjectRepository(session).get()
    except SQLAlchemyError:
        session.close()
        raise typer.BadParameter("Nod is not initialized. Run `nod init` first.")
    if not project:
        session.close()
        raise typer.BadParameter("Nod is not initialized. Run `nod init` first.")
    return session, project


def output(value, as_json: bool):
    if as_json:
        if hasattr(value, "__dict__"):
            data = {k: str(v) if not isinstance(v, (str, int, float, bool, type(None))) else v for k, v in value.__dict__.items()}
        else:
            data = value
        typer.echo(json.dumps(data, default=str, indent=2))
    else:
        console.print(value)


def _parse_hours(value: str | None) -> float | None:
    if value is None:
        return None
    match = re.search(r"(\d+(?:\.\d+)?)\s*([hmd]?)", value.strip())
    if not match:
        raise typer.BadParameter(f"Invalid estimate: {value}")
    return float(match.group(1)) * _UNITS[match.group(2) or "h"]


@app.command()
def init(prefix: str = typer.Option("NOD", "--identifier"), name: str = typer.Option(None, "--name")):
    """Initialize Nod in the current Git repository."""
    git = GitService(Path.cwd())
    if not git.is_repository():
        raise typer.BadParameter("Current directory is not a Git repository.")
    db = db_path()
    create_schema(db)
    factory = create_session_factory(db)
    session = factory()
    if not ProjectRepository(session).get():
        from nod.domain.models import Project
        from uuid import uuid4
        project = Project(uuid4(), prefix.upper(), name or db.parent.parent.name)
        ProjectRepository(session).add(project)
        session.commit()
    session.close()
    console.print("Initialized Nod in", db, style="green")


@app.command("export")
def export(out: Path = typer.Option(None, "--out", help="File to write, its folder made when missing. Default: stdout.")):
    """Every table as JSON, a backup that nod import loads back."""
    session, _ = require_project()
    try:
        text = json.dumps(export_database(session), indent=2)
    finally:
        session.close()
    if out is None:
        typer.echo(text)
        return
    out = out.expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text + "\n", encoding="utf-8")
    console.print("Wrote", out, style="green")


@app.command("import")
def import_(file: Path = typer.Argument(..., help="A file written by nod export.")):
    """Load a nod export into a new database, keeping every id. Run it where nod init would run, instead of it:
    a database that already has a project is refused."""
    if not GitService(Path.cwd()).is_repository():
        raise typer.BadParameter("Current directory is not a Git repository.")
    try:
        data = json.loads(file.expanduser().read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise typer.BadParameter(f"Cannot read {file}: {exc}")
    db = db_path()
    try:
        count = import_database(db, data)
    except NodError as exc:
        raise typer.BadParameter(str(exc))
    console.print(f"Imported {count} rows into", db, style="green")


@app.command("depends")
def depends(source: str, target: str, actor: str = as_option()):
    """Record that a work item depends on another."""
    session, project = require_project()
    try:
        added = Services(session, project).add_dependency(source, target, actor=actor)
        console.print(f"{source} depends on {target}" + ("" if added else " (already recorded)"), style="green")
    except NodError as exc:
        raise typer.BadParameter(str(exc))
    finally:
        session.close()


@app.command("relate")
def relate(
    source: str,
    target: str,
    type_: str = typer.Option("related_to", "--type", help="related_to or duplicates; dependencies go through nod depends."),
    actor: str = as_option(),
):
    """Record that a work item is related to, or duplicates, another."""
    session, project = require_project()
    try:
        added = Services(session, project).relate(source, target, type_, actor=actor)
        console.print(f"{source.upper()} {type_} {target.upper()}" + ("" if added else " (already recorded)"), style="green")
    except NodError as exc:
        raise typer.BadParameter(str(exc))
    finally:
        session.close()


@app.command()
def serve(
    cycle: str = typer.Argument(None, help="Cycle to mark as current; default is the active one, else the one running today."),
    port: int = typer.Option(None, "--port", help="Default 8765, or a free port when 8765 is taken."),
    open_: bool = typer.Option(False, "--open", help="Open the page in the browser."),
    agent: str = typer.Option(
        None, "--agent",
        help="Command for a one shot agent started from an item page. It runs in this folder with the item "
             "as its last argument. Default: none.",
    ),
    chat: str = typer.Option(
        None, "--chat",
        help='Command behind the chat panel, a Claude Code CLI such as "claude" or "claude --permission-mode acceptEdits". '
             "nod adds -p, your message, stream-json output and the session flags. "
             "Default: Claude Code, allowed to run nod commands and read.",
    ),
    no_agent: bool = typer.Option(
        False, "--no-agent", help="No chat panel, no one shot agent, no live run status, no message to a run: the server "
                                  "starts no process.",
    ),
    spec_dir: Path = typer.Option(
        None, "--spec-dir", help="The spec tree item pages link to and cycle pages take their release from. "
                                 "Default: docs/spec at the root of the repository.",
    ),
    actor: str = as_option("owner"),
):
    """Serve a live dashboard on localhost: in progress now, the owner's inbox, cycles with their release, a kanban per
    cycle, and item pages you can edit, with their timeline, their agent runs and Hand to team."""
    from nod.cli.live import agent_commands, make_server
    session, _ = require_project()
    session.close()
    agent, chat, claude = agent_commands(agent, chat, off=no_agent)
    spec_dir = spec_dir or (GitService(Path.cwd()).top_level() or Path.cwd()) / "docs" / "spec"
    def bind(p):
        return make_server(
            create_session_factory(db_path()), p, cycle, agent=agent, log_dir=db_path().parent / "agents", chat=chat,
            claude=claude, actor=actor, spec_dir=spec_dir,
        )

    try:
        server = bind(port or 8765)
    except OSError as exc:
        if port:  # a port asked for by name must be that port
            raise typer.BadParameter(f"Cannot listen on port {port}: {exc}")
        server = bind(0)  # 8765 taken, maybe by another project: let the OS pick
    url = f"http://127.0.0.1:{server.server_port}/"
    console.print("Serving", url, "(Ctrl C to stop)", style="green")
    console.print("Pages write as", actor or "nobody", "· spec tree:", spec_dir if spec_dir.is_dir() else f"none at {spec_dir}")
    if chat or agent or claude:
        console.print("Agent chat:", chat or "off")
        console.print("One shot agent:", agent or "off")
        console.print("Agent runs:", f"{claude} (live status, resume)" if claude else "off")
        console.print("Pages of this server can start these commands. Turn that off with --no-agent.")
    else:
        console.print("Agent: off" + ("" if no_agent else " (claude not found on PATH)"))
    if open_:
        import webbrowser
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


PALETTE = (
    "cyan", "magenta", "green", "yellow", "blue", "red",
    "bright_cyan", "bright_magenta", "bright_green", "bright_yellow", "bright_blue", "bright_red",
)


def cycle_tag(index: int) -> str:
    """A, B, ... Z, AA, AB: a short label that survives no colour terminals and pipes."""
    label = ""
    index += 1
    while index:
        index, rest = divmod(index - 1, 26)
        label = chr(65 + rest) + label
    return label


def placement_keys(services):
    """A stable colour per module (name order) and a letter per cycle (date order, then
    name), shared by the board cells and their legend."""
    modules = services.modules.list()
    cycles = sorted(services.cycles.list(), key=lambda c: (c.start_date or "9999-99-99", c.name))
    colour = {m.id: PALETTE[i % len(PALETTE)] for i, m in enumerate(modules)}
    tag = {c.id: cycle_tag(i) for i, c in enumerate(cycles)}
    return modules, cycles, colour, tag


STATUS_GLYPHS = {
    "backlog": "· BACKLOG",
    "todo": "○ TODO",
    "in_progress": "◐ IN_PROGRESS",
    "hold": "⏸ HOLD",
    "done": "✓ DONE",
    "cancelled": "✗ CANCELLED",
}


def branch_flow(from_branch: str | None, to_branch: str | None) -> str:
    """'main → main' style summary of where a branch was cut from and merges to."""
    if not from_branch and not to_branch:
        return ""
    return f"{from_branch or '?'} → {to_branch or '?'}"


def render_dependency_tree(graph) -> list[str]:
    """ASCII tree of prerequisites. Arrow points to the dependent item."""
    children: dict = {}
    for u, v, data in graph.edges(data=True):
        relation = data.get("relation")
        if relation == "depends_on":
            children.setdefault(v, []).append((u, relation))
        elif relation == "blocks":
            children.setdefault(u, []).append((v, relation))

    needy = {
        u for u, v, d in graph.edges(data=True) if d.get("relation") == "depends_on"
    } | {
        v for u, v, d in graph.edges(data=True) if d.get("relation") == "blocks"
    }
    roots = sorted(n for n in graph.nodes if n not in needy)

    lines: list[str] = []
    seen: set = set()

    def node_text(n: str) -> str:
        attrs = dict(graph.nodes[n])
        text = f"{n}  {attrs.get('title', '')}".rstrip()
        status = attrs.get("status")
        if status:
            text += f"  {STATUS_GLYPHS.get(status, status)}"
        branch = attrs.get("branch")
        if branch:
            text += f"  ⎇ {branch}"
        flow = branch_flow(attrs.get("from_branch"), attrs.get("to_branch"))
        if flow:
            text += f"  ({flow})"
        if attrs.get("missing"):
            text += "  ORPHANED: " + ", ".join(f"no {m}" for m in attrs["missing"])
        if attrs.get("needs_outside"):
            text += f"  (needs {', '.join(attrs['needs_outside'])} outside this view)"
        if attrs.get("due_date"):
            text += f"  due {attrs['due_date']}" + ("  OVERDUE" if attrs.get("overdue") else "")
        return text

    def draw_children(node: str, prefix: str) -> None:
        kids = sorted(children.get(node, []), key=lambda pair: pair[0])
        for i, (child, relation) in enumerate(kids):
            last = i == len(kids) - 1
            connector = "└─► " if last else "├─► "
            if child in seen:
                lines.append(prefix + connector + f"{node_text(child)}  (see above)")
                continue
            seen.add(child)
            suffix = "  (depends on this)" if relation == "depends_on" else "  (blocked by this)"
            lines.append(prefix + connector + node_text(child) + suffix)
            draw_children(child, prefix + ("   " if last else "│  "))

    for root in roots:
        if root in seen:
            continue
        seen.add(root)
        lines.append(node_text(root))
        draw_children(root, "")
    return lines


@app.command()
def graph(
    module: str = typer.Option(None, "--module"),
    cycle: str = typer.Option(None, "--cycle"),
    orphaned: bool = typer.Option(False, "--orphaned", help="Only items missing a module or a cycle."),
    as_json: bool = typer.Option(False, "--json"),
):
    """Graph of work item dependencies, optionally for one module and/or cycle."""
    session, project = require_project()
    try:
        services = Services(session, project)
        try:
            g = services.graph(*services.scope(module, cycle), orphaned=orphaned)
        except NodError as exc:
            raise typer.BadParameter(str(exc))
        if as_json:
            data = {
                "nodes": [{"id": n, **attrs} for n, attrs in g.nodes(data=True)],
                "edges": [{"source": s, "target": t, **attrs} for s, t, attrs in g.edges(data=True)],
            }
            typer.echo(json.dumps(data, indent=2, default=str))
            return
        if not g.nodes:
            console.print("No work items.")
            return
        for line in render_dependency_tree(g):
            console.print(line)
    finally:
        session.close()


@app.command()
def board(
    module: str = typer.Option(None, "--module"),
    cycle: str = typer.Option(None, "--cycle"),
    orphaned: bool = typer.Option(False, "--orphaned", help="Only items missing a module or a cycle."),
    as_json: bool = typer.Option(False, "--json"),
):
    """Kanban board of work items grouped by status."""
    session, project = require_project()
    try:
        services = Services(session, project)
        try:
            module_obj, cycle_obj = services.scope(module, cycle)
        except NodError as exc:
            raise typer.BadParameter(str(exc))
        items = services.items.list(project.id, module=module_obj, cycle=cycle_obj, orphaned=orphaned)
        modules, cycles, colour, tag = placement_keys(services)
        if as_json:
            module_slug = {m.id: m.slug for m in modules}
            cycle_slug = {c.id: c.slug for c in cycles}
            ident = {x.id: x.identifier for x in services.items.list(project.id)}
            data = {
                status.value: [
                    {
                        "identifier": x.identifier, "title": x.title, "priority": x.priority.value,
                        "estimate": x.estimate, "module": module_slug.get(x.module_id),
                        "cycle": cycle_slug.get(x.cycle_id),
                        "parent": ident.get(x.parent_id),
                    }
                    for x in items if x.status == status
                ]
                for status in WorkItemStatus
            }
            typer.echo(json.dumps(data, indent=2))
            return
        columns = {status: [] for status in WorkItemStatus}
        for x in items:
            cell = Text()
            if x.cycle_id:
                cell.append(f"[{tag[x.cycle_id]}] ", style="bold")
            cell.append(x.identifier, style=f"bold {colour.get(x.module_id, 'dim')}")
            cell.append(f"  {x.title}")
            if missing_placement(x):
                cell.append("  [orphaned]", style="dim")
            columns[x.status].append(cell)
        table = Table(show_header=True, header_style="bold", expand=True)
        for status in WorkItemStatus:
            table.add_column(status.value.upper(), overflow="fold")
        height = max(len(v) for v in columns.values()) or 1
        for i in range(height):
            table.add_row(*(columns[status][i] if i < len(columns[status]) else "" for status in WorkItemStatus))
        console.print(table)
        # legend: only what is on the board
        shown_modules = [m for m in modules if any(x.module_id == m.id for x in items)]
        shown_cycles = [c for c in cycles if any(x.cycle_id == c.id for x in items)]
        if shown_modules:
            line = Text("Modules: ")
            for m in shown_modules:
                line.append("■ ", style=colour[m.id]).append(f"{m.slug}   ")
            console.print(line)
        if shown_cycles:
            line = Text("Cycles:  ")
            for c in shown_cycles:
                dates = f" ({c.start_date or '?'} → {c.end_date or '?'})" if (c.start_date or c.end_date) else ""
                line.append(f"[{tag[c.id]}] ", style="bold").append(f"{c.name}{dates}   ")
            console.print(line)
    finally:
        session.close()


@app.command()
def timeline(as_json: bool = typer.Option(False, "--json")):
    """Cycles over time with per-cycle totals."""
    session, project = require_project()
    try:
        services = Services(session, project)
        cycles = sorted(services.cycles.list(), key=lambda c: (c.start_date or "9999", c.end_date or "9999"))
        rows = []
        for c in cycles:
            items = services.items.list(project.id, cycle=c)
            total = sum(i.estimate or 0 for i in items)
            rows.append({
                "slug": c.slug, "name": c.name, "status": c.status.value,
                "start": c.start_date, "end": c.end_date,
                "items": len(items), "estimate_h": round(total, 1),
            })
        if as_json:
            typer.echo(json.dumps(rows, indent=2))
            return
        if not rows:
            console.print("No cycles.")
            return
        dated = [r for r in rows if r["start"] and r["end"]]
        if dated:
            from datetime import date
            t0 = min(date.fromisoformat(r["start"]) for r in dated)
            t1 = max(date.fromisoformat(r["end"]) for r in dated)
            span = max((t1 - t0).days, 1)
            table = Table("Cycle", "Dates", "Timeline", "Items", "Estimate")
            for r in rows:
                if r["start"] and r["end"]:
                    offset = (date.fromisoformat(r["start"]) - t0).days
                    length = max((date.fromisoformat(r["end"]) - date.fromisoformat(r["start"])).days, 1)
                    bar = " " * max(offset, 0) + "█" * max(round(length / span * 30), 1)
                else:
                    bar = Text("no dates", style="dim")
                table.add_row(r["name"], f"{r['start'] or ''} → {r['end'] or ''}", bar, str(r["items"]), f"{r['estimate_h']}h")
            console.print(table)
            return
        table = Table("Cycle", "Status", "Items", "Estimate")
        for r in rows:
            table.add_row(r["name"], r["status"], str(r["items"]), f"{r['estimate_h']}h")
        console.print(table)
        console.print("Set cycle --start/--end dates to get a chronological timeline.", style="dim")
    finally:
        session.close()


@module_app.command("add")
def module_add(
    name: str = typer.Argument(...),
    description: str = typer.Option(None, "--description"),
    as_json: bool = typer.Option(False, "--json"),
):
    session, project = require_project()
    try:
        result = Services(session, project).create_module(name, description=description)
        output(result, as_json)
    except NodError as exc:
        raise typer.BadParameter(str(exc))
    finally:
        session.close()


@module_app.command("set")
def module_set(
    ref: str = typer.Argument(...),
    title: str = typer.Option(None, "--title"),
    description: str = typer.Option(None, "--description"),
    append: str = typer.Option(None, "--append"),
    status: str = typer.Option(None, "--status"),
    as_json: bool = typer.Option(False, "--json"),
):
    session, project = require_project()
    try:
        result = Services(session, project).update_module(ref, title=title, description=description, append=append, status=status)
        output(result, as_json)
    except NodError as exc:
        raise typer.BadParameter(str(exc))
    finally:
        session.close()


@module_app.command("show")
def module_show(ref: str = typer.Argument(...), as_json: bool = typer.Option(False, "--json")):
    session, project = require_project()
    try:
        services = Services(session, project)
        result = services.modules.get(ref)
        if not result:
            raise typer.BadParameter(f"Module not found: {ref}")
        output(result, as_json)
    finally:
        session.close()


@module_app.command("list")
def module_list(as_json: bool = typer.Option(False, "--json")):
    session, project = require_project()
    try:
        services = Services(session, project)
        rows = services.modules.list()
        if as_json:
            typer.echo(json.dumps([vars(x) for x in rows], default=str, indent=2))
            return
        table = Table("Slug", "Name", "Status")
        for x in rows:
            table.add_row(x.slug, x.name, x.status.value)
        console.print(table)
    finally:
        session.close()


@cycle_app.command("add")
def cycle_add(
    name: str = typer.Argument(...),
    description: str = typer.Option(None, "--description"),
    start: str = typer.Option(None, "--start"),
    end: str = typer.Option(None, "--end"),
    as_json: bool = typer.Option(False, "--json"),
):
    session, project = require_project()
    try:
        result = Services(session, project).create_cycle(name, start=start, end=end, description=description)
        output(result, as_json)
    except NodError as exc:
        raise typer.BadParameter(str(exc))
    finally:
        session.close()


@cycle_app.command("set")
def cycle_set(
    ref: str = typer.Argument(...),
    title: str = typer.Option(None, "--title"),
    description: str = typer.Option(None, "--description"),
    append: str = typer.Option(None, "--append"),
    status: str = typer.Option(None, "--status"),
    start: str = typer.Option(None, "--start"),
    end: str = typer.Option(None, "--end"),
    as_json: bool = typer.Option(False, "--json"),
):
    session, project = require_project()
    try:
        result = Services(session, project).update_cycle(
            ref, title=title, description=description, append=append,
            status=status, start=start, end=end,
        )
        output(result, as_json)
    except NodError as exc:
        raise typer.BadParameter(str(exc))
    finally:
        session.close()


@cycle_app.command("show")
def cycle_show(ref: str = typer.Argument(...), as_json: bool = typer.Option(False, "--json")):
    session, project = require_project()
    try:
        services = Services(session, project)
        result = services.cycles.get(ref)
        if not result:
            raise typer.BadParameter(f"Cycle not found: {ref}")
        output(result, as_json)
    finally:
        session.close()


@cycle_app.command("report")
def cycle_report(
    ref: str = typer.Argument(...),
    out: Path = typer.Option(None, "--out", help="Output file, default <cycle-slug>.html."),
    open_: bool = typer.Option(False, "--open", help="Open the report in the browser."),
):
    """Printable HTML sprint report for one cycle."""
    from nod.cli.report import render_cycle
    session, project = require_project()
    try:
        services = Services(session, project)
        cycle = services.cycles.get(ref)
        if not cycle:
            raise typer.BadParameter(f"Cycle not found: {ref}")
        items = services.items.list(project.id, cycle=cycle)
        path = out or Path(f"{cycle.slug}.html")
        path.write_text(render_cycle(project, cycle, items, services.modules.list()), encoding="utf-8")
        console.print("Wrote", path, style="green")
        if open_:
            import webbrowser
            webbrowser.open(path.resolve().as_uri())
    finally:
        session.close()


@cycle_app.command("list")
def cycle_list(as_json: bool = typer.Option(False, "--json")):
    session, project = require_project()
    try:
        services = Services(session, project)
        rows = services.cycles.list()
        if as_json:
            typer.echo(json.dumps([vars(x) for x in rows], default=str, indent=2))
            return
        table = Table("Slug", "Name", "Status", "Start", "End")
        for x in rows:
            table.add_row(x.slug, x.name, x.status.value, x.start_date or "", x.end_date or "")
        console.print(table)
    finally:
        session.close()


@task_app.command("add")
def task_add(
    title: str = typer.Argument(...),
    description: str = typer.Option(None, "--description"),
    type_: str = typer.Option("task", "--type"),
    priority: str = typer.Option("medium", "--priority"),
    status: str = typer.Option(None, "--status"),
    module: str = typer.Option(None, "--module"),
    cycle: str = typer.Option(None, "--cycle"),
    estimate: str = typer.Option(None, "--estimate"),
    branch: str = typer.Option(None, "--branch"),
    from_branch: str = typer.Option(None, "--from-branch", help="Branch or tag the work is cut from."),
    to_branch: str = typer.Option(None, "--to-branch", help="Branch the work merges into."),
    due: str = typer.Option(None, "--due", help="Due date, YYYY-MM-DD."),
    plan: str = typer.Option(None, "--plan", help="Path to an agent's plan file for this item."),
    memory: str = typer.Option(None, "--memory", help="Path to an agent's memory file for this item."),
    parent: str = typer.Option(None, "--parent", help="Epic this item belongs to, e.g. OSS-110."),
    spec: str = typer.Option(None, "--spec", help=SPEC_HELP),
    actor: str = as_option(),
    as_json: bool = typer.Option(False, "--json"),
):
    session, project = require_project()
    try:
        services = Services(session, project)
        module_obj, cycle_obj = services.scope(module, cycle)
        result = services.create_task(
            title, description=description, type_=WorkItemType(type_),
            priority=Priority(priority), module=module_obj, cycle=cycle_obj,
            estimate=_parse_hours(estimate),
            status=status,
            branch=branch, from_branch=from_branch, to_branch=to_branch, due=due,
            plan=plan, memory=memory, parent=services.parent(parent), spec=spec, actor=actor,
        )
        note(items=[result.identifier])
        output(result, as_json)
    except NodError as exc:
        raise typer.BadParameter(str(exc))
    finally:
        session.close()


@task_app.command("set")
def task_set(
    identifier: str = typer.Argument(...),
    title: str = typer.Option(None, "--title"),
    description: str = typer.Option(None, "--description"),
    append: str = typer.Option(None, "--append"),
    status: str = typer.Option(None, "--status"),
    priority: str = typer.Option(None, "--priority"),
    module: str = typer.Option(None, "--module"),
    cycle: str = typer.Option(None, "--cycle"),
    estimate: str = typer.Option(None, "--estimate"),
    branch: str = typer.Option(None, "--branch"),
    from_branch: str = typer.Option(None, "--from-branch", help="Branch or tag the work is cut from."),
    to_branch: str = typer.Option(None, "--to-branch", help="Branch the work merges into."),
    due: str = typer.Option(None, "--due", help="Due date, YYYY-MM-DD; an empty value clears it."),
    started_at: str = typer.Option(None, "--started-at", help="Start timestamp, ISO 8601; an empty value clears it."),
    completed_at: str = typer.Option(None, "--completed-at", help="Completion timestamp, ISO 8601; an empty value clears it."),
    plan: str = typer.Option(None, "--plan", help="Path to an agent's plan file; an empty value clears it."),
    memory: str = typer.Option(None, "--memory", help="Path to an agent's memory file; an empty value clears it."),
    parent: str = typer.Option(None, "--parent", help="Epic this item belongs to, e.g. OSS-110."),
    no_parent: bool = typer.Option(False, "--no-parent", help="Detach the item from its epic."),
    assignee: str = typer.Option(None, "--assignee", help="Member the item is assigned to, added on first use; an empty value clears it."),
    spec: str = typer.Option(None, "--spec", help=SPEC_HELP + " An empty value clears it."),
    actor: str = as_option(),
    as_json: bool = typer.Option(False, "--json"),
):
    session, project = require_project()
    try:
        services = Services(session, project)
        if parent and no_parent:
            raise typer.BadParameter("Use either --parent or --no-parent, not both.")
        module_obj, cycle_obj = services.scope(module, cycle)
        result = services.update_task(
            identifier, title=title, description=description, append=append,
            status=status, priority=priority, module=module_obj, cycle=cycle_obj,
            branch=branch, estimate=_parse_hours(estimate),
            from_branch=from_branch, to_branch=to_branch, due=due,
            started=started_at, completed=completed_at, plan=plan, memory=memory,
            parent=services.parent(parent), clear_parent=no_parent, assignee=assignee, spec=spec, actor=actor,
        )
        output(result, as_json)
    except NodError as exc:
        raise typer.BadParameter(str(exc))
    finally:
        session.close()


@task_app.command("comment")
def task_comment(
    identifier: str = typer.Argument(...),
    body: str = typer.Argument(..., help="The comment."),
    actor: str = as_option(),
):
    """Comment on a work item."""
    session, project = require_project()
    try:
        Services(session, project).comment(identifier, body, actor=actor)
        console.print(f"Commented on {identifier.upper()}", style="green")
    except NodError as exc:
        raise typer.BadParameter(str(exc))
    finally:
        session.close()


@task_app.command("label")
def task_label(
    identifier: str = typer.Argument(...),
    add: list[str] = typer.Option(None, "--add", help="Label to put on the item, made in the project on first use. Repeatable."),
    remove: list[str] = typer.Option(None, "--remove", help="Label to take off the item. Repeatable."),
    actor: str = as_option(),
):
    """Add and remove labels on a work item, then print the labels it carries."""
    session, project = require_project()
    try:
        labels = Services(session, project).label_task(identifier, add or (), remove or (), actor=actor)
        console.print(f"{identifier.upper()}: " + (", ".join(labels) or "no labels"))
    except NodError as exc:
        raise typer.BadParameter(str(exc))
    finally:
        session.close()


@task_app.command("show")
def task_show(identifier: str = typer.Argument(...), as_json: bool = typer.Option(False, "--json")):
    session, project = require_project()
    try:
        services = Services(session, project)
        result = services.items.get(project.id, identifier)
        if not result:
            raise typer.BadParameter(f"Work item not found: {identifier}")
        parent_obj = services.items.get_by_id(result.parent_id) if result.parent_id else None
        kids = services.children(result)
        history = services.history(result)
        assignee = services.member_names().get(result.assignee_id)
        labels = services.label_names().get(result.id, [])
        comments, relations, activity = services.comments(result), services.relations(result), services.activity(result)
        if as_json:
            data = {k: v if isinstance(v, (str, int, float, bool, type(None))) else str(v) for k, v in vars(result).items()}
            data["parent"] = parent_obj.identifier if parent_obj else None
            data["children"] = [
                {"identifier": k.identifier, "title": k.title, "status": k.status.value} for k in kids
            ]
            data["history"] = [{"from": c.from_status, "to": c.to_status, "at": str(c.at)} for c in history]
            data |= {
                "assignee": assignee, "labels": labels, "comments": comments, "relations": relations,
                "activity": activity, "runs": services.runs(item=result),
            }
            typer.echo(json.dumps(data, indent=2, default=str))  # default: the timestamps print like history's
            return
        console.print(result)
        if parent_obj:
            console.print(f"Parent: {parent_obj.identifier}  {parent_obj.title}")
        if assignee:
            console.print(f"Assignee: {assignee}")
        if labels:
            console.print("Labels: " + ", ".join(labels))
        for r in relations:
            ends = (result.identifier, r["item"]) if r["direction"] == "outgoing" else (r["item"], result.identifier)
            console.print(f"Relation: {ends[0]} {r['type']} {ends[1]}")
        if comments:
            table = Table("At (UTC)", "Author", "Comment", title="Comments")
            for c in comments:
                table.add_row(c["created_at"].strftime("%Y-%m-%d %H:%M:%S"), c["author"] or "", c["body"])
            console.print(table)
        if kids:
            table = Table("Child", "Title", "Status", title=f"Children of {result.identifier}")
            for k in kids:
                table.add_row(k.identifier, k.title, k.status.value)
            console.print(table)
        if history:
            table = Table("At (UTC)", "From", "To", title="Status history")
            for c in history:
                table.add_row(c.at.strftime("%Y-%m-%d %H:%M:%S"), c.from_status or "", c.to_status)
            console.print(table)
        if activity:
            table = Table("At (UTC)", "Actor", "Event", "Detail", title="Activity")
            for e in activity:
                table.add_row(e["at"].strftime("%Y-%m-%d %H:%M:%S"), e["actor"] or "", e["event"], event_detail(e["payload"]))
            console.print(table)
    finally:
        session.close()


@task_app.command("list")
def task_list(
    status: str = typer.Option(None, "--status"),
    module: str = typer.Option(None, "--module"),
    cycle: str = typer.Option(None, "--cycle"),
    priority: str = typer.Option(None, "--priority"),
    type_: str = typer.Option(None, "--type"),
    orphaned: bool = typer.Option(False, "--orphaned", help="Only items missing a module or a cycle."),
    parent: str = typer.Option(None, "--parent", help="Only children of this epic, e.g. OSS-110."),
    label: list[str] = typer.Option(None, "--label", help="Only items carrying this label. Repeatable: an item must carry every one."),
    spec: str = typer.Option(None, "--spec", help="Only the item implementing this requirement, such as KIOSK-4."),
    as_json: bool = typer.Option(False, "--json"),
):
    session, project = require_project()
    try:
        services = Services(session, project)
        try:
            module_obj, cycle_obj = services.scope(module, cycle)
            parent_obj = services.parent(parent)
        except NodError as exc:
            raise typer.BadParameter(str(exc))
        rows = services.items.list(
            project.id,
            status=WorkItemStatus(status) if status else None,
            module=module_obj,
            cycle=cycle_obj,
            priority=Priority(priority) if priority else None,
            type_=WorkItemType(type_) if type_ else None,
            orphaned=orphaned,
            parent=parent_obj,
            labels=label or (),
            spec=spec,
        )
        names = services.member_names()
        if as_json:
            labels = services.label_names()
            data = [{**vars(x), "assignee": names.get(x.assignee_id), "labels": labels.get(x.id, [])} for x in rows]
            typer.echo(json.dumps(data, default=str, indent=2))
            return
        assigned = any(x.assignee_id for x in rows)  # the column only when it says something: it narrows the others
        table = Table("ID", "Title", "Module", *(["Assignee"] if assigned else []), "Estimate", "Status", "Priority", "Due", "Branch")
        modules = {m.id: m.slug for m in services.modules.list()}
        for x in rows:
            table.add_row(
                x.identifier,
                x.title + ("\nORPHANED: " + ", ".join(f"no {m}" for m in missing_placement(x)) if missing_placement(x) else ""),
                modules.get(x.module_id) or "",
                *([names.get(x.assignee_id) or ""] if assigned else []),
                f"{x.estimate:g}h" if x.estimate else "",
                x.status.value, x.priority.value,
                (x.due_date or "") + ("\nOVERDUE" if is_overdue(x) else ""),
                "\n".join(filter(None, [x.branch_name, branch_flow(x.from_branch, x.to_branch)])),
            )
        console.print(table)
    finally:
        session.close()


def _run_line(run: dict) -> str:
    return f"{run['item']} {run['role']}: {run['status']} (session {run['session']})"


@run_app.command("add")
def run_add(
    identifier: str = typer.Argument(...),
    role: str = typer.Option(..., "--role", help="What the session does on the item, such as backend, test, review or lead."),
    session_id: str = typer.Option(..., "--session", help="The agent's session id, such as Claude Code's."),
    name: str = typer.Option(None, "--name", help='The session name, such as "OSS-412 backend".'),
    actor: str = as_option(),
):
    """Record that an agent session works on an item, status running. A session that already has a run reopens it."""
    session, project = require_project()
    try:
        console.print(_run_line(Services(session, project).add_run(identifier, role, session_id, name=name, actor=actor)), style="green")
    except NodError as exc:
        raise typer.BadParameter(str(exc))
    finally:
        session.close()


@run_app.command("set")
def run_set(
    session_id: str = typer.Argument(..., help="The run's session id."),
    status: str = typer.Option(None, "--status", help="running, idle, done, failed or stopped; the last three stamp ended_at."),
    summary: str = typer.Option(None, "--summary", help="What the run did; an empty value clears it."),
    actor: str = as_option(),
):
    """Move a run to another status, set its summary, or both."""
    session, project = require_project()
    try:
        run = Services(session, project).set_run(session_id, status=status, summary=summary, actor=actor)
        note(items=[run["item"]])
        console.print(_run_line(run), style="green")
    except NodError as exc:
        raise typer.BadParameter(str(exc))
    finally:
        session.close()


@run_app.command("list")
def run_list(
    item: str = typer.Option(None, "--item", help="Only the runs on this item, e.g. OSS-412."),
    status: str = typer.Option(None, "--status", help="Only runs in this status."),
    as_json: bool = typer.Option(False, "--json"),
):
    """Agent runs, oldest first."""
    session, project = require_project()
    try:
        services = Services(session, project)
        item_obj = services.items.get(project.id, item) if item else None
        if item and not item_obj:
            raise typer.BadParameter(f"Work item not found: {item}")
        try:
            runs = services.runs(item=item_obj, status=status)
        except NodError as exc:
            raise typer.BadParameter(str(exc))
        if as_json:
            typer.echo(json.dumps(runs, indent=2, default=str))
            return
        table = Table("Item", "Role", "Status", "Session", "Name", "Started (UTC)", "Ended (UTC)")
        for r in runs:
            table.add_row(
                r["item"], r["role"], r["status"], r["session"], r["name"] or "",
                r["started_at"].strftime("%Y-%m-%d %H:%M:%S"),
                r["ended_at"].strftime("%Y-%m-%d %H:%M:%S") if r["ended_at"] else "",
            )
        console.print(table)
    finally:
        session.close()


@run_app.command("find")
def run_find(
    session_id: str = typer.Option(..., "--session", help="The session id to look up."),
    as_json: bool = typer.Option(False, "--json"),
):
    """The run of one session, with its item and role. A session nod does not know exits 1 and prints nothing,
    so a hook can test it on every prompt; a database that cannot be read exits 2 with the reason on stderr."""
    try:
        session, project = require_project()
    except typer.BadParameter:  # no nod here: no session of ours either
        note(result="ok")  # an answer, not a failure: hooks ask on every prompt, and reads are not journaled
        raise typer.Exit(1)
    except (NodError, SQLAlchemyError, OSError) as exc:  # locked or broken: not the same as unknown
        _unreadable(exc)
    try:
        run = Services(session, project).find_run(session_id)
    except (NodError, SQLAlchemyError) as exc:
        _unreadable(exc)
    finally:
        session.close()
    if run is None:
        note(result="ok")  # the same answer: a session nod does not know
        raise typer.Exit(1)
    typer.echo(json.dumps(run, indent=2, default=str) if as_json else _run_line(run))


def _unreadable(exc: Exception):
    """run find on a database it cannot read: the reason on stderr and in the journal, exit 2."""
    note(result="error", message=f"nod run find: {exc}")
    typer.echo(f"nod run find: {exc}", err=True)
    raise typer.Exit(2)


SPEC_DIR_HELP = "The spec folder, such as docs/spec."


def _load_spec(directory: Path, strict: bool = False):
    from nod.application.spec import load
    if not directory.is_dir():
        raise typer.BadParameter(f"{directory} is not a folder.")
    return load(directory, strict=strict)


def _shown(value) -> str:
    return "none" if value is None or value == "" else str(value)


def _change(c: dict) -> str:
    """One planned change, or one drift, as a line."""
    who = " ".join(filter(None, [c.get("item"), c["ref"]]))
    if c["action"] == "create":
        f = c["fields"]
        if c["kind"] == "cycle":
            dates = f" {_shown(f['start'])} → {_shown(f['end'])}" if f["start"] or f["end"] else ""
            return f'create cycle {who} "{f["name"]}" ({f["status"]}{dates})'
        if c["kind"] == "module":
            return f'create module {who} "{f["name"]}"'
        place = [f"epic {f['parent']}", f"cycle {f['cycle']}"] if c["kind"] == "item" else []
        place += [f"module {f['module']}", f["status"]]
        return f'create {c["kind"]} {who} "{f["title"]}" ({", ".join(place)})'
    if c["action"] == "adopt":
        return f"adopt {c['item']} as {c['ref']}"
    if c["action"] == "status":
        return f"{c['kind']} {who} status: {c['from']} → {c['to']}"
    if c["action"] == "depends":
        return f"{c['kind']} {who} depends on " + " ".join(filter(None, [c["target"], c["on"]]))
    if c["field"] == "description":
        parts = [f"adds the {s}" for s in c["added"]] + [f"replaces the {s}" for s in c["replaced"]]
        return f"{c['kind']} {who} description: {', '.join(parts)}"
    return f"{c['kind']} {who} {c['field']}: {_shown(c['from'])} → {_shown(c['to'])}"


def _exit_on_errors(result: dict) -> None:
    """Exit 1 on errors, after the report printed them; the journal keeps them as the refusal's message."""
    if result["errors"]:
        note(result="refused", message="; ".join(result["errors"]))
        raise typer.Exit(1)


def _spec_report(result: dict, as_json: bool) -> None:
    if as_json:
        typer.echo(json.dumps(result, indent=2))
        return

    def section(title: str, lines: list, style=None) -> None:
        if lines:
            console.print(f"{title} ({len(lines)}):", style=style)
            for line in lines:
                console.print(f"  {line}", soft_wrap=True)  # one change, one line, however wide

    section("Errors", result["errors"], "red")
    section("Warnings", result["warnings"], "yellow")
    if result["plan"] is None:
        return
    section("Plan", [_change(c) for c in result["plan"]])
    section("Drift, the spec wins on sync", [_change(c) for c in result["drift"]], "yellow")
    if unmapped := result.get("unmapped"):
        console.print("Not in the spec (information):")
        console.print("  modules no area defines: " + (", ".join(unmapped["modules"]) or "none"), soft_wrap=True)
        console.print("  open cycles no release defines: " + (", ".join(unmapped["cycles"]) or "none"), soft_wrap=True)
        section("  open items with no spec ref", [f"  {x['identifier']}  {x['status']}  {x['title']}" for x in unmapped["items"]])


@spec_app.command("check")
def spec_check(
    directory: Path = typer.Argument(..., help=SPEC_DIR_HELP),
    strict: bool = typer.Option(False, "--strict", help="A capability file without a front block is an error, not a warning."),
    as_json: bool = typer.Option(False, "--json"),
):
    """Validate a spec tree; exits 1 on errors. Inside a nod repository it also prints the plan a sync would apply,
    the drift it would overwrite, and the modules, open cycles and open items the spec does not define."""
    spec = _load_spec(directory, strict)
    result = {"errors": spec.errors, "warnings": spec.warnings, "plan": None, "drift": None, "unmapped": None}
    if not spec.errors:
        try:
            session, project = require_project()
        except typer.BadParameter:
            session = None  # no nod here: the files alone are checked
        if session is not None:
            try:
                result |= Services(session, project).sync_spec(spec)
            except NodError as exc:
                raise typer.BadParameter(str(exc))
            finally:
                session.close()
    _spec_report(result, as_json)
    _exit_on_errors(result)
    if not as_json:
        console.print("The spec is valid" + (" and nod matches it." if result["plan"] == result["drift"] == [] else "."), style="green")


@spec_app.command("sync")
def spec_sync(
    directory: Path = typer.Argument(..., help=SPEC_DIR_HELP),
    apply: bool = typer.Option(False, "--apply", help="Write the changes. Without it sync only prints the plan."),
    actor: str = as_option("spec"),
    as_json: bool = typer.Option(False, "--json"),
):
    """Make nod match a spec tree: releases become cycles, areas modules, capabilities epics and requirements items.
    Prints the plan and the drift; --apply writes them, all or nothing. Exits 1 on errors, writing nothing."""
    spec = _load_spec(directory)
    result = {"errors": spec.errors, "warnings": spec.warnings, "plan": None, "drift": None}
    if not spec.errors:
        session, project = require_project()
        try:
            result |= Services(session, project).sync_spec(spec, apply=apply, actor=actor)
        except NodError as exc:  # rolled back already: nothing written
            raise typer.BadParameter(str(exc))
        finally:
            session.close()
        del result["unmapped"]  # check reports it
    if apply and result["plan"] is not None:  # the journal's counts: what --apply wrote, or would have on errors
        note(
            sync={"plan": dict(Counter(c["action"] for c in result["plan"])), "drift": len(result["drift"])},
            items=[c[k] for c in result["plan"] + result["drift"] for k in ("item", "target") if c.get(k)],
        )
    result["applied"] = apply and not result["errors"]
    _spec_report(result, as_json)
    _exit_on_errors(result)
    if as_json:
        return
    changes = len(result["plan"]) + len(result["drift"])
    if not changes:
        console.print("nod matches the spec: nothing to change.", style="green")
    elif apply:
        console.print(f"Applied {changes} changes" + (f" as {actor}." if actor else "."), style="green")
    else:
        console.print(f"Dry run, nothing written: --apply writes these {changes} changes.")


@app.command("log")
def log_(
    since: str = typer.Option(None, "--since", help="Only lines from this UTC day on, YYYY-MM-DD."),
    item: str = typer.Option(None, "--item", help="Only lines that touched this item, e.g. NOD-3."),
    actor: str = typer.Option(None, "--actor", help="Only lines of this actor."),
    failed: bool = typer.Option(False, "--failed", help="Only refused and failed commands."),
    limit: int = typer.Option(None, "--limit", min=1, help="Only the last N lines."),
    as_json: bool = typer.Option(False, "--json"),
):
    """The operations journal in .nod/log, newest last: every write, every refused or failed command and every
    migration, with who ran it, where and how it ended."""
    try:
        day = date.fromisoformat(since) if since else None
    except ValueError:
        raise typer.BadParameter(f"--since must be a date, YYYY-MM-DD, got {since!r}.")
    lines = [
        x for x in journal.read(db_path(), day)
        if (not item or item.strip().upper() in (x.get("items") or []))
        and (not actor or x.get("actor") == actor) and (not failed or x.get("result") != "ok")
    ][-limit if limit else None:]
    if as_json:
        typer.echo(json.dumps(lines, indent=2))
        return
    if not lines:
        console.print("No journal lines.")
        return
    table = Table("At (UTC)", "Actor", "Result", "Command", "Items")
    for x in lines:
        detail = [shlex.join(x.get("command") or [])]
        if moved := x.get("migration"):
            detail.append(f"migration {moved.get('from')} → {moved.get('to')}")
        if sync := x.get("sync"):
            detail.append("sync " + ", ".join(f"{k} {v}" for k, v in {**sync.get("plan", {}), "drift": sync.get("drift")}.items()))
        if x.get("message"):
            detail.append(x["message"])
        result = x.get("result") or ""
        table.add_row(
            str(x.get("at", ""))[:19].replace("T", " "), x.get("actor") or "",
            result + (f" (exit {x['exit']})" if x.get("exit") else ""), "\n".join(detail), ", ".join(x.get("items") or []),
        )
    console.print(table)


def _recorded(path: str, callback):
    """A command as the journal sees it: its path, and its params as resolved (NOD_ACTOR included)."""
    @wraps(callback)  # typer reads the signature through it
    def command(**params):
        _run.update(path=path, params=params)
        return callback(**params)
    return command


def _record_every_command() -> None:
    for group, commands in [("", app), *((g.name, g.typer_instance) for g in app.registered_groups)]:
        for info in commands.registered_commands:
            name = info.name or info.callback.__name__.replace("_", "-")
            info.callback = _recorded(f"{group} {name}".strip(), info.callback)


_record_every_command()


def main() -> None:
    """The nod command: runs the CLI, then writes its journal line."""
    code, failure, crashed = 0, None, False
    try:
        app()
    except SystemExit as exc:
        code, failure = exc.code, exc.__context__  # typer exits from inside its except: the context is the refusal
        raise
    except BaseException as exc:  # a crash: typer's hook prints the traceback once it goes on up
        code, failure, crashed = 1, exc, True
        raise
    finally:
        _journal(code, failure, crashed)


def _journal(code, failure, crashed: bool) -> None:
    """One line for a command that writes, or that was refused or failed; for a read only with NOD_LOG_READS=1.
    Never raises: the command has run and its exit code stands."""
    try:
        code = code if isinstance(code, int) else int(code is not None)  # sys.exit("text") exits 1
        params = _run.get("params", {})
        if crashed:
            result, message = "error", f"{type(failure).__name__}: {failure}"
        elif "result" in _run:  # the command said what its exit means
            result, message = _run["result"], _run.get("message")
        elif not code:
            result, message = "ok", None
        elif hasattr(failure, "format_message"):  # a usage error or a bad parameter, as typer printed it
            message = failure.format_message()
            result = "refused" if message else "ok"  # a bare group shows its help: exit 2, no message
        else:  # an exit nobody explained, say Ctrl C
            result, message = "refused", None
        path = _run.get("path")
        write = path in WRITES and (path != "spec sync" or params.get("apply"))
        if not write and result == "ok" and os.environ.get("NOD_LOG_READS", "") in ("", "0"):
            return
        actor = params["actor"] if "actor" in params else os.environ.get("NOD_ACTOR")
        items = [params[k].strip().upper() for k in ("identifier", "source", "target") if params.get(k)]
        journal.append(
            db_path(), actor=actor or None, result=result, message=message, exit=code,
            items=list(dict.fromkeys(items + _run.get("items", []))), **{k: _run[k] for k in ("sync",) if k in _run},
        )
    except Exception:
        pass
