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

mcp = FastMCP("nod")


def service():
    db = db_path()
    if not db.exists():
        raise RuntimeError("Nod is not initialized in this repository.")
    session = create_session_factory(db)()
    try:
        project = ProjectRepository(session).get()
    except SQLAlchemyError:
        session.close()
        raise RuntimeError("Nod is not initialized in this repository.")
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

        mcp.tool()(call)
        return call
    return register


@tool()
def project_get() -> dict:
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
    """status: backlog, todo (default) or in_progress. Use in_progress when you start the work right away."""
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
    """parent: epic identifier to attach to; an empty string detaches.
    status moves one step at a time: backlog > todo > in_progress > done. hold (blocked) is entered from and left to
    in_progress; in_progress and hold can go back to todo; done reopens to in_progress or todo; cancelled is
    reachable from any open status. A refused move names the statuses that are allowed next.
    started_at is stamped on the first move to in_progress, completed_at on done; pass ISO 8601 to backdate, an empty string to clear."""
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
    session, svc = service()
    try:
        g = svc.graph(*svc.scope(module, cycle), orphaned=orphaned)
        return {
            "nodes": [{"id": n, **attrs} for n, attrs in g.nodes(data=True)],
            "edges": [{"source": s, "target": t, **attrs} for s, t, attrs in g.edges(data=True)],
        }
    finally:
        session.close()


def main():
    mcp.run()
