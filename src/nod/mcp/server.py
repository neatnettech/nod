from mcp.server.fastmcp import FastMCP
from sqlalchemy.exc import SQLAlchemyError

from nod.infrastructure.database import create_session_factory, db_path
from nod.infrastructure.repositories import ProjectRepository
from nod.application.services import Services

mcp = FastMCP("nod")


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


@mcp.tool()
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


@mcp.tool()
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


@mcp.tool()
def work_item_get(identifier: str) -> dict:
    session, svc = service()
    try:
        item = svc.items.get(svc.project.id, identifier)
        if not item:
            raise ValueError(f"Work Item not found: {identifier}")
        parent = svc.items.get_by_id(item.parent_id) if item.parent_id else None
        return {
            **vars(item),
            "parent": parent.identifier if parent else None,
            "children": [
                {"identifier": c.identifier, "title": c.title, "status": c.status.value}
                for c in svc.children(item)
            ],
            "history": [{"from": c.from_status, "to": c.to_status, "at": str(c.at)} for c in svc.history(item)],
        }
    finally:
        session.close()


@mcp.tool()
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
            plan=plan_path, memory=memory_path, parent=svc.parent(parent), status=status,
        )
        return vars(item)
    finally:
        session.close()


@mcp.tool()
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
            parent=svc.parent(parent), clear_parent=parent == "",
        )
        return vars(item)
    finally:
        session.close()


@mcp.tool()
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


@mcp.tool()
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


@mcp.tool()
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
