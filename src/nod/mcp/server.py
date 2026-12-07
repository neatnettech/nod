import inspect
import os
from contextlib import suppress
from functools import wraps

from mcp.server.fastmcp import FastMCP
from sqlalchemy.exc import SQLAlchemyError

from nod.domain.errors import NodError, NotFoundError
from nod.infrastructure import journal
from nod.infrastructure.database import create_session_factory, db_path
from nod.infrastructure.repositories import ProjectRepository
from nod.application.services import Services

INSTRUCTIONS = """nod tracks the work of the git repository it runs in (.nod/nod.db, one database for every
worktree): start the server inside the repository.

* Work items, such as NOD-12, are tasks, stories, bugs or epics; an epic groups the items that name it as parent.
  An item moves backlog > todo > in_progress > done, with hold when blocked and cancelled as the way out.
* Modules are areas of the product and cycles are releases or sprints, both named by slug; an item missing either
  is orphaned. Dependencies say an item needs another done first; relations say two are related or duplicates.
* A spec ref ties an item to the requirement it implements, such as KIOSK-4. Runs are the agent sessions working
  on an item, each in a role such as backend or review.
* Actors say who made a change: every write tool takes actor, NOD_ACTOR by default, and each write is logged in
  the item's activity and in the operations journal (.nod/log).

Tools: project_get first, to check the repository; work_item_list and board to find work; work_item_get for one
item whole before working on it; work_item_create to file work before starting it; work_item_update to move,
edit, append to and assign it; timeline for the cycles; dependency_graph for what blocks what. module_list,
module_create and module_update keep the modules, cycle_list, cycle_create and cycle_update the cycles;
dependency_add records that an item needs another, relation_add that two are related or duplicates. The nod CLI
does the rest: comments and labels, runs and spec sync."""

mcp = FastMCP("nod", instructions=INSTRUCTIONS)


def service():
    db = db_path()
    if not db.exists():
        raise RuntimeError("Nod is not initialized in this repository.")
    session = None
    try:
        session = create_session_factory(db)()
        project = ProjectRepository(session).get()
    except SQLAlchemyError as exc:  # the file is there: locked, corrupt or a schema this nod cannot read
        if session is not None:
            session.close()
        raise RuntimeError(f"Cannot read {db}: {getattr(exc, 'orig', None) or exc}") from exc
    if not project:
        session.close()
        raise RuntimeError("Nod is not initialized in this repository.")
    return session, Services(session, project)


def tool(write: bool = False):
    """Register a tool that the journal records as it records a nod command: a write always, a read only when it is
    refused or fails, or with NOD_LOG_READS=1. An actor left out is NOD_ACTOR, as for --as."""
    def register(fn):
        signature = inspect.signature(fn)

        @wraps(fn)  # FastMCP reads the parameters and the docstring through it
        def call(*args, **kwargs):
            bound = signature.bind(*args, **kwargs)
            bound.apply_defaults()  # FastMCP passes every parameter; a direct call may not
            given = [f"{k}={v}" for k, v in bound.arguments.items() if v != signature.parameters[k].default]
            if "actor" in bound.arguments and bound.arguments["actor"] is None:
                bound.arguments["actor"] = os.environ.get("NOD_ACTOR")
            result, message, out = "ok", None, None
            try:
                out = fn(*bound.args, **bound.kwargs)
                return out
            except NodError as exc:
                result, message = "refused", str(exc)
                raise
            except Exception as exc:
                result, message = "error", f"{type(exc).__name__}: {exc}"
                raise
            finally:
                if write or result != "ok" or os.environ.get("NOD_LOG_READS", "") not in ("", "0"):
                    with suppress(Exception):  # the journal never breaks the call it records
                        # the items named, as the CLI journals them, and the one a create made
                        named = [bound.arguments[k].strip().upper() for k in ("identifier", "source", "target") if bound.arguments.get(k)]
                        made = [out["identifier"]] if isinstance(out, dict) and "identifier" in out else []
                        journal.append(
                            db_path(), actor=bound.arguments.get("actor", os.environ.get("NOD_ACTOR")) or None,
                            command=["nod-mcp", fn.__name__, *given], result=result, message=message,
                            items=list(dict.fromkeys(named + made)),
                        )

        mcp.tool(description=inspect.getdoc(fn))(call)  # the docstring without its indent
        return call
    return register


@tool()
def project_get() -> dict:
    """The project this database tracks: its id, identifier (the prefix of every item, such as NOD), name and
    description.

    Use it first, to check the server sees the repository you expect. It takes no arguments."""
    session, svc = service()
    try:
        return {
            "id": str(svc.project.id),
            "identifier": svc.project.identifier,
            "name": svc.project.name,
            "description": svc.project.description,
        }
    finally:
        session.close()


@tool()
def work_item_list(
    status: str | None = None,
    module: str | None = None,
    cycle: str | None = None,
    orphaned: bool = False,
    parent: str | None = None,
) -> list[dict]:
    """The work items in identifier order, each with all its fields.

    Use it to find work: what is open, what a module or a cycle holds, the children of an epic, or what still lacks
    a module or a cycle. work_item_get gives one item whole, with its comments, labels and activity.

    Arguments, all optional, combined:
    * status: only the items in this status: backlog, todo, in_progress, hold, done or cancelled.
    * module, cycle: only the items in the module or the cycle with this slug; an unknown slug is refused.
    * orphaned: true for only the items missing a module or a cycle.
    * parent: only the children of this epic, such as NOD-3."""
    from nod.domain.enums import WorkItemStatus
    session, svc = service()
    try:
        module_obj, cycle_obj = svc.scope(module, cycle)
        rows = svc.items.list(
            svc.project.id,
            status=WorkItemStatus(status) if status else None,
            module=module_obj,
            cycle=cycle_obj,
            orphaned=orphaned,
            parent=svc.parent(parent),
        )
        return [vars(x) for x in rows]
    finally:
        session.close()


@tool()
def work_item_get(identifier: str) -> dict:
    """One work item whole, the same as nod task show --json: its fields, then its parent, children, status
    history, assignee, labels, comments, relations, activity (every change with its actor), agent runs and spec_ref.

    Use it before working on an item, to read what it asks and what happened to it so far.

    Arguments:
    * identifier: the item, such as NOD-12, in any case. An unknown one is refused."""
    session, svc = service()
    try:
        item = svc.items.get(svc.project.id, identifier)
        if not item:
            raise NotFoundError(f"Work Item not found: {identifier}")
        return svc.view(item)
    finally:
        session.close()


@tool(write=True)
def work_item_create(
    title: str,
    type: str = "task",
    priority: str = "medium",
    description: str | None = None,
    module: str | None = None,
    cycle: str | None = None,
    estimate: float | None = None,
    branch: str | None = None,
    from_branch: str | None = None,
    to_branch: str | None = None,
    due: str | None = None,
    plan_path: str | None = None,
    memory_path: str | None = None,
    parent: str | None = None,
    status: str | None = None,
    actor: str | None = None,
) -> dict:
    """Create a work item and return it, with the identifier nod gave it, such as NOD-12.

    Use it to file work before starting it, so every change has an item, and to file the bugs and follow ups found
    on the way.

    Arguments:
    * title: what the work is. Required.
    * type: task (default), story, bug or epic. An epic groups items: give it as their parent.
    * priority: urgent, high, medium (default), low or no_priority.
    * description: the details, what done means included.
    * module, cycle: the slugs of the module and the cycle it belongs in; an unknown slug is refused.
    * estimate: the hours it should take.
    * branch, from_branch, to_branch: the branch the work happens on, the branch or tag it is cut from, and the
      branch it merges into.
    * due: the due date, YYYY-MM-DD.
    * plan_path, memory_path: the plan and memory files an agent wrote for it.
    * parent: the epic it belongs to, such as NOD-3.
    * status: backlog, todo (default) or in_progress. Use in_progress when you start the work right away.
    * actor: who makes the change, a member name added on first use. NOD_ACTOR by default."""
    from nod.domain.enums import WorkItemType, Priority
    session, svc = service()
    try:
        module_obj, cycle_obj = svc.scope(module, cycle)
        item = svc.create_task(
            title, description=description, type_=WorkItemType(type),
            priority=Priority(priority), module=module_obj, cycle=cycle_obj,
            estimate=estimate, branch=branch, from_branch=from_branch, to_branch=to_branch, due=due,
            plan=plan_path, memory=memory_path, parent=svc.parent(parent), status=status, actor=actor,
        )
        return vars(item)
    finally:
        session.close()


@tool(write=True)
def work_item_update(
    identifier: str,
    title: str | None = None,
    description: str | None = None,
    description_append: str | None = None,
    status: str | None = None,
    priority: str | None = None,
    module: str | None = None,
    cycle: str | None = None,
    branch: str | None = None,
    from_branch: str | None = None,
    to_branch: str | None = None,
    due: str | None = None,
    completed_at: str | None = None,
    plan_path: str | None = None,
    memory_path: str | None = None,
    parent: str | None = None,
    started_at: str | None = None,
    assignee: str | None = None,
    actor: str | None = None,
) -> dict:
    """Change a work item and return it. Only the arguments given change, and each change is logged in the item's
    activity with the actor.

    Use it as the work goes: to move the item through its statuses, append notes, assign it, place it in a module
    or a cycle, and record its branch.

    Arguments:
    * identifier: the item, such as NOD-12. Required.
    * title, description: replace them. description_append adds a paragraph to the description instead.
    * status: moves one step at a time: backlog > todo > in_progress > done. hold (blocked) is entered from and left
      to in_progress; in_progress and hold can go back to todo; done reopens to in_progress or todo; cancelled is
      reachable from any open status. A refused move names the statuses that are allowed next.
    * priority: urgent, high, medium, low or no_priority.
    * module, cycle: the slugs of the module and the cycle to place it in.
    * branch, from_branch, to_branch: the branch the work happens on, the branch or tag it is cut from, and the
      branch it merges into.
    * due: the due date, YYYY-MM-DD; an empty string clears it.
    * started_at, completed_at: started_at is stamped on the first move to in_progress, completed_at on done; pass
      ISO 8601 to backdate, an empty string to clear.
    * plan_path, memory_path: the plan and memory files an agent wrote for it; an empty string clears one.
    * parent: the epic to attach it to, such as NOD-3; an empty string detaches it.
    * assignee: the member it is assigned to, added on first use; an empty string clears it.
    * actor: who makes the change, a member name added on first use. NOD_ACTOR by default."""
    session, svc = service()
    try:
        module_obj, cycle_obj = svc.scope(module, cycle)
        item = svc.update_task(
            identifier, title=title, description=description,
            append=description_append, status=status, priority=priority,
            module=module_obj, cycle=cycle_obj, branch=branch,
            from_branch=from_branch, to_branch=to_branch, due=due,
            started=started_at, completed=completed_at, plan=plan_path, memory=memory_path,
            parent=svc.parent(parent), clear_parent=parent == "", assignee=assignee, actor=actor,
        )
        return vars(item)
    finally:
        session.close()


@tool()
def board(module: str | None = None, cycle: str | None = None, orphaned: bool = False) -> dict:
    """The work items by status, as on a kanban board: for each status, its items with their identifier, title,
    priority, estimate, module, cycle and parent.

    Use it for a quick view of what is in progress, what is blocked (hold) and what is next.

    Arguments, all optional:
    * module, cycle: only the items in the module or the cycle with this slug.
    * orphaned: true for only the items missing a module or a cycle."""
    from nod.domain.enums import WorkItemStatus
    session, svc = service()
    try:
        module_obj, cycle_obj = svc.scope(module, cycle)
        items = svc.items.list(svc.project.id, module=module_obj, cycle=cycle_obj, orphaned=orphaned)
        module_slug = {m.id: m.slug for m in svc.modules.list()}
        cycle_slug = {c.id: c.slug for c in svc.cycles.list()}
        ident = {x.id: x.identifier for x in svc.items.list(svc.project.id)}
        return {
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
    finally:
        session.close()


@tool()
def timeline() -> list[dict]:
    """The cycles with their slug, name, status, start and end dates, how many items each holds and their estimated
    hours.

    Use it to see the releases or sprints and pick the cycle new work belongs in, usually the active one. It takes
    no arguments."""
    session, svc = service()
    try:
        rows = []
        for c in svc.cycles.list():
            items = svc.items.list(svc.project.id, cycle=c)
            total = sum(i.estimate or 0 for i in items)
            rows.append({
                "slug": c.slug, "name": c.name, "status": c.status.value,
                "start": c.start_date, "end": c.end_date,
                "items": len(items), "estimate_h": round(total, 1),
            })
        return rows
    finally:
        session.close()


@tool()
def dependency_graph(module: str | None = None, cycle: str | None = None, orphaned: bool = False) -> dict:
    """The dependency graph. Its nodes are the work items (the identifier as id, then title, status, priority,
    branches, due date, overdue, what placement is missing, module and parent); an edge runs from an item to the
    one it depends on (relation depends_on), or from a blocker to the item it blocks (relation blocks).

    Use it to see what blocks what and what is ready to start. Scoped to a module or a cycle, a prerequisite
    outside the scope is not drawn: its item lists it in needs_outside.

    Arguments, all optional:
    * module, cycle: only the items in the module or the cycle with this slug.
    * orphaned: true for only the items missing a module or a cycle."""
    session, svc = service()
    try:
        g = svc.graph(*svc.scope(module, cycle), orphaned=orphaned)
        return {
            "nodes": [{"id": n, **attrs} for n, attrs in g.nodes(data=True)],
            "edges": [{"source": s, "target": t, **attrs} for s, t, attrs in g.edges(data=True)],
        }
    finally:
        session.close()


@tool()
def module_list() -> list[dict]:
    """Every module in name order, with its id, slug, name, description and status (planned, in_progress,
    completed or cancelled).

    Use it to find the slug that places an item in a module, or to see which areas exist before making one. It
    takes no arguments."""
    session, svc = service()
    try:
        return [vars(m) for m in svc.modules.list()]
    finally:
        session.close()


@tool(write=True)
def module_create(name: str, description: str | None = None, actor: str | None = None) -> dict:
    """Create a module, an area of the product, and return it with the slug made from its name, which the other
    tools take. It starts planned.

    Use it when work belongs to an area nod does not have yet; module_list shows the ones it has.

    Arguments:
    * name: the module's name. Required; an empty one is refused.
    * description: what the area covers.
    * actor: who makes the change, a member name. NOD_ACTOR by default. It is logged in the operations journal,
      as a module keeps no activity of its own."""
    session, svc = service()
    try:
        return vars(svc.create_module(name, description=description))
    finally:
        session.close()


@tool(write=True)
def module_update(
    slug: str,
    title: str | None = None,
    description: str | None = None,
    description_append: str | None = None,
    status: str | None = None,
    actor: str | None = None,
) -> dict:
    """Change a module and return it. Only the arguments given change; the slug stays.

    Use it to rename a module, describe it, or move it on as the work in the area goes.

    Arguments:
    * slug: the module, as module_list names it. Required; an unknown one is refused.
    * title, description: replace its name and its description. description_append adds a paragraph to the
      description instead.
    * status: planned, in_progress, completed or cancelled.
    * actor: who makes the change, a member name. NOD_ACTOR by default. It is logged in the operations journal."""
    session, svc = service()
    try:
        return vars(svc.update_module(slug, title=title, description=description, append=description_append, status=status))
    finally:
        session.close()


@tool()
def cycle_list() -> list[dict]:
    """Every cycle in name order, with its id, slug, name, description, status (upcoming, active, completed or
    cancelled) and its start and end dates.

    Use it to find the slug that places an item in a cycle; timeline gives the cycles with their item counts. It
    takes no arguments."""
    session, svc = service()
    try:
        return [vars(c) for c in svc.cycles.list()]
    finally:
        session.close()


@tool(write=True)
def cycle_create(
    name: str,
    description: str | None = None,
    start: str | None = None,
    end: str | None = None,
    actor: str | None = None,
) -> dict:
    """Create a cycle, a release or a sprint, and return it with the slug made from its name, which the other
    tools take. It starts upcoming.

    Use it to plan the next release or sprint; cycle_update makes it active when it starts.

    Arguments:
    * name: the cycle's name. Required; an empty one is refused.
    * description: what the cycle is for.
    * start, end: its dates, YYYY-MM-DD; a start after the end is refused.
    * actor: who makes the change, a member name. NOD_ACTOR by default. It is logged in the operations journal,
      as a cycle keeps no activity of its own."""
    session, svc = service()
    try:
        return vars(svc.create_cycle(name, start=start, end=end, description=description))
    finally:
        session.close()


@tool(write=True)
def cycle_update(
    slug: str,
    title: str | None = None,
    description: str | None = None,
    description_append: str | None = None,
    status: str | None = None,
    start: str | None = None,
    end: str | None = None,
    actor: str | None = None,
) -> dict:
    """Change a cycle and return it. Only the arguments given change; the slug stays.

    Use it to start a cycle (status active), close it (completed), move its dates or describe it.

    Arguments:
    * slug: the cycle, as cycle_list names it. Required; an unknown one is refused.
    * title, description: replace its name and its description. description_append adds a paragraph to the
      description instead.
    * status: upcoming, active, completed or cancelled.
    * start, end: its dates, YYYY-MM-DD; a start after the end is refused.
    * actor: who makes the change, a member name. NOD_ACTOR by default. It is logged in the operations journal."""
    session, svc = service()
    try:
        return vars(svc.update_cycle(
            slug, title=title, description=description, append=description_append, status=status, start=start, end=end,
        ))
    finally:
        session.close()


@tool(write=True)
def dependency_add(source: str, target: str, actor: str | None = None) -> dict:
    """Record that a work item depends on another: source needs target done first. Returns the two items and
    added, false when that dependency was already recorded.

    Use it when one item cannot start or finish before another; dependency_graph shows them all. A dependency
    that would close a loop is refused.

    Arguments:
    * source: the item that waits, such as NOD-12.
    * target: the item it waits for, such as NOD-9.
    * actor: who makes the change, a member name. NOD_ACTOR by default. It is logged in the source's activity."""
    session, svc = service()
    try:
        added = svc.add_dependency(source, target, actor=actor)
        return {"source": source.upper(), "target": target.upper(), "type": "depends_on", "added": added}
    finally:
        session.close()


@tool(write=True)
def relation_add(source: str, target: str, type: str = "related_to", actor: str | None = None) -> dict:
    """Record that a work item is related to another, or duplicates it. Returns the two items, the type and
    added, false when that relation was already recorded (related_to counts whichever way round).

    Use it to link work that is not a dependency: a related item, or the one an item duplicates before you cancel
    it. Dependencies go through dependency_add.

    Arguments:
    * source, target: the two items, such as NOD-12 and NOD-9. An item cannot relate to itself.
    * type: related_to (default), or duplicates: source duplicates target.
    * actor: who makes the change, a member name. NOD_ACTOR by default. It is logged in the source's activity."""
    session, svc = service()
    try:
        added = svc.relate(source, target, type, actor=actor)
        return {"source": source.upper(), "target": target.upper(), "type": type, "added": added}
    finally:
        session.close()


def main():
    mcp.run()
