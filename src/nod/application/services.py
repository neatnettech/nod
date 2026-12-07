from pathlib import Path
import json
import re
from datetime import date, datetime, timezone
from itertools import count
from uuid import UUID, uuid4

import networkx as nx
from sqlalchemy import and_, literal_column, or_, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError

from nod.domain.enums import (
    INITIAL_STATUSES,
    RUN_ENDED,
    TRANSITIONS,
    CycleStatus,
    ModuleStatus,
    Priority,
    RelationType,
    RunStatus,
    WorkItemStatus,
    WorkItemType,
)
from nod.domain.errors import DependencyCycleError, NotFoundError, ValidationError
from nod.application.spec import BUCKET, INITIAL, spec_move, with_sections

from nod.domain.models import Cycle, Module, StatusChange, WorkItem
from nod.infrastructure.models import (
    ActivityModel,
    AgentRunModel,
    CommentModel,
    LabelModel,
    MemberModel,
    WorkItemLabelModel,
    WorkItemModel,
    WorkItemRelationModel,
)


def due_date(value: str | None) -> str | None:
    """A due date normalized to YYYY-MM-DD; None leaves it unset, an empty string clears it."""
    if not value:
        return value
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise ValidationError(f"Due date must be YYYY-MM-DD, got {value!r}.") from None


def timestamp(value: str | None, label: str = "Completed at") -> datetime | None:
    """A UTC timestamp parsed from an ISO 8601 string: another zone is converted, no zone is read as UTC.
    An empty string clears it."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise ValidationError(f"{label} must be an ISO 8601 datetime, got {value!r}.") from None
    # SQLite keeps the wall clock and drops the zone, so everything is normalized before it is stored
    return parsed.astimezone(timezone.utc) if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def today() -> str:
    """Today's date in UTC, YYYY-MM-DD. Every clock in nod is UTC, so two machines agree on what is overdue."""
    return utcnow().date().isoformat()


def _names(statuses) -> str:
    return ", ".join(s.value for s in WorkItemStatus if s in statuses)


def work_item_status(value) -> WorkItemStatus:
    try:
        return WorkItemStatus(value)
    except ValueError:
        raise ValidationError(f"Unknown status {value!r}. Use one of: {_names(WorkItemStatus)}.") from None


def run_status(value) -> RunStatus:
    try:
        return RunStatus(value)
    except ValueError:
        raise ValidationError(f"Unknown run status {value!r}. Use one of: {', '.join(RunStatus)}.") from None


def stage_seconds(changes) -> dict[str, float]:
    """Seconds spent in each status, from one item's history in order. Only finished stays count:
    the status the item is in now is still running."""
    total: dict[str, float] = {}
    for entered, left in zip(changes, changes[1:]):
        total[entered.to_status] = total.get(entered.to_status, 0) + (left.at - entered.at).total_seconds()
    return total


def is_overdue(item) -> bool:
    """Past its due date and still open. Derived on read, never stored."""
    open_ = item.status not in (WorkItemStatus.DONE, WorkItemStatus.CANCELLED)
    return bool(item.due_date) and open_ and item.due_date < today()


def missing_placement(item) -> list[str]:
    """What an orphaned item lacks: its module, its cycle, or both. Empty when placed."""
    return [name for name, ref in (("module", item.module_id), ("cycle", item.cycle_id)) if ref is None]


def slugify(value: str) -> str:
    value = value.strip().lower()
    value = re.sub(r"[^a-z0-9]+", "-", value)
    return value.strip("-")


class Services:
    def __init__(self, session, project):
        from nod.infrastructure.repositories import (
            CycleRepository,
            ModuleRepository,
            WorkItemRepository,
        )
        self.session = session
        self.project = project
        self.modules = ModuleRepository(session)
        self.cycles = CycleRepository(session)
        self.items = WorkItemRepository(session)

    def create_module(self, name: str, description=None) -> Module:
        if not name.strip():
            raise ValidationError("Module name cannot be empty.")
        module = Module(uuid4(), self.project.id, name.strip(), slugify(name), description=description)
        self.modules.add(module)
        self.session.commit()
        return module

    def update_module(self, ref: str, title=None, description=None, append=None, status=None, start=None, target=None):
        module = self.modules.get(ref)
        if not module:
            raise NotFoundError(f"Module not found: {ref}")
        if title is not None:
            module.name = title.strip()
        if description is not None:
            module.description = description
        if append is not None:
            module.description = ((module.description or "").rstrip() + "\n\n" + append.strip()).strip()
        if status is not None:
            module.status = ModuleStatus(status)
        self.modules.update(module)
        self.session.commit()
        return module

    def create_cycle(self, name: str, start=None, end=None, description=None) -> Cycle:
        if not name.strip():
            raise ValidationError("Cycle name cannot be empty.")
        if start and end and start > end:
            raise ValidationError("Cycle start date cannot be after end date.")
        cycle = Cycle(uuid4(), self.project.id, name.strip(), slugify(name), description=description, start_date=start, end_date=end)
        self.cycles.add(cycle)
        self.session.commit()
        return cycle

    def update_cycle(self, ref: str, title=None, description=None, append=None, status=None, start=None, end=None):
        cycle = self.cycles.get(ref)
        if not cycle:
            raise NotFoundError(f"Cycle not found: {ref}")
        new_start = start if start is not None else cycle.start_date
        new_end = end if end is not None else cycle.end_date
        if new_start and new_end and new_start > new_end:
            raise ValidationError("Cycle start date cannot be after end date.")
        if title is not None:
            cycle.name = title.strip()
        if description is not None:
            cycle.description = description
        if append is not None:
            cycle.description = ((cycle.description or "").rstrip() + "\n\n" + append.strip()).strip()
        if status is not None:
            cycle.status = CycleStatus(status)
        cycle.start_date, cycle.end_date = new_start, new_end
        self.cycles.update(cycle)
        self.session.commit()
        return cycle

    def create_task(self, title: str, description=None, type_=WorkItemType.TASK, priority=Priority.MEDIUM, module=None, cycle=None, estimate=None, status=None, branch=None, from_branch=None, to_branch=None, due=None, plan=None, memory=None, parent=None, spec=None, actor=None):
        if not title.strip():
            raise ValidationError("Task title cannot be empty.")
        status = work_item_status(status) if status else WorkItemStatus.TODO
        if status not in INITIAL_STATUSES:
            raise ValidationError(
                f"A new item cannot start as {status.value}. Create it as {_names(INITIAL_STATUSES)} and move it from there."
            )
        now = utcnow()
        for attempt in range(5):  # ponytail: SQLite serializes writers (busy_timeout); the loser rereads max(seq)
            sequence = self.items.next_sequence(self.project.id)
            item = WorkItem(
                uuid4(), self.project.id, sequence,
                f"{self.project.identifier}-{sequence}", title.strip(),
                description=description, type=type_, priority=priority,
                module_id=module.id if module else None,
                cycle_id=cycle.id if cycle else None,
                parent_id=parent.id if parent else None,
                estimate=estimate,
                status=status,
                branch_name=branch,
                from_branch=from_branch,
                to_branch=to_branch,
                due_date=due_date(due) or None,
                started_at=now if status is WorkItemStatus.IN_PROGRESS else None,
                plan_path=plan or None,
                memory_path=memory or None,
                spec_ref=self._spec(spec or ""),  # checked on every try: a lost race rereads the winner
            )
            self.items.add(item)
            try:
                self.session.flush()  # the item row first: the log entries point at it
                self._log(item, "created", {"title": item.title, "type": item.type.value}, actor, now)
                self._log(item, "status", {"from": None, "to": status.value}, actor, now)
                self.session.commit()
                return item
            except IntegrityError:
                self.session.rollback()
                if attempt == 4:
                    raise

    def update_task(
        self, identifier: str, title=None, description=None, append=None,
        status=None, priority=None, module=None, cycle=None, branch=None, estimate=None,
        from_branch=None, to_branch=None, due=None, completed=None, plan=None, memory=None,
        parent=None, clear_parent: bool = False, started=None, assignee=None, spec=None, actor=None,
    ):
        item = self._item(identifier)
        before = self._shown(item)
        if title is not None:
            item.title = title.strip()
        if description is not None:
            item.description = description
        if append is not None:
            item.description = ((item.description or "").rstrip() + "\n\n" + append.strip()).strip()
        if status is not None:
            self._move(item, work_item_status(status), actor)
        if priority is not None:
            item.priority = Priority(priority)
        if module is not None:
            item.module_id = module.id
        if cycle is not None:
            item.cycle_id = cycle.id
        if parent is not None:
            self._check_parent(item, parent)
            item.parent_id = parent.id
        elif clear_parent:
            item.parent_id = None
        if branch is not None:
            item.branch_name = branch
        if from_branch is not None:
            item.from_branch = from_branch
        if to_branch is not None:
            item.to_branch = to_branch
        if due is not None:
            item.due_date = due_date(due) or None
        if started is not None:
            item.started_at = timestamp(started, "Started at")
        if completed is not None:
            item.completed_at = timestamp(completed)
        if started is not None or completed is not None:  # a hand set stamp has to fit the stage the item is in
            if item.started_at and item.status in (WorkItemStatus.BACKLOG, WorkItemStatus.TODO):
                raise ValidationError(f"{item.identifier} is {item.status.value}: it has not started, so it cannot have a start time.")
            if item.completed_at and item.status is not WorkItemStatus.DONE:
                raise ValidationError(f"{item.identifier} is {item.status.value}: only a done item can have a completion time.")
            if item.started_at and item.completed_at and item.completed_at < item.started_at:
                raise ValidationError("Completed at cannot be before started at.")
        if plan is not None:
            item.plan_path = plan or None
        if memory is not None:
            item.memory_path = memory or None
        if spec is not None:
            # ponytail: another writer setting the same ref meanwhile fails our commit on the unique index (an
            # IntegrityError, nothing stored); wrap the commit if that race ever needs a kinder message
            item.spec_ref = self._spec(spec, item)
        if estimate is not None:
            item.estimate = estimate
        if assignee is not None:
            member = self._member(assignee)
            item.assignee_id = UUID(member) if member else None
        self.items.update(item)
        after = self._shown(item)
        asked = {
            "title": title, "description": description, "priority": priority, "module": module, "cycle": cycle,
            "estimate": estimate, "branch": branch, "from_branch": from_branch, "to_branch": to_branch, "due": due,
            # only stamps given by hand: the ones a move sets belong to its status event
            "started_at": started, "completed_at": completed, "plan": plan, "memory": memory,
            "parent": parent or clear_parent or None, "assignee": assignee, "spec": spec,
        }
        for field, value in asked.items():
            # a description event says what was set; text appended after it is an event of its own
            new = (description or None) if field == "description" else after[field]
            if value is not None and before[field] != new:
                self._log(item, field, {"from": before[field], "to": new}, actor)
        if append and append.strip():
            self._log(item, "append", {"text": append.strip()}, actor)
        self.session.commit()
        return item

    def _item(self, identifier: str):
        item = self.items.get(self.project.id, identifier)
        if not item:
            raise NotFoundError(f"Work Item not found: {identifier}")
        return item

    def _spec(self, value: str, item=None) -> str | None:
        """A spec ref as stored: stripped, None when empty. One that another item of the project carries is refused."""
        value = value.strip() or None
        if value:
            stmt = select(WorkItemModel.identifier).where(
                WorkItemModel.project_id == str(self.project.id), WorkItemModel.spec_ref == value
            )
            if item is not None:
                stmt = stmt.where(WorkItemModel.id != str(item.id))
            if other := self.session.scalar(stmt):
                raise ValidationError(f"{value} is already the spec of {other}.")
        return value

    def _shown(self, item) -> dict:
        """The fields task set changes, as the activity log names them: slugs, identifiers and names, never ids.
        An empty text is the same as none."""
        modules = {m.id: m.slug for m in self.modules.list()}
        cycles = {c.id: c.slug for c in self.cycles.list()}
        parent = self.items.get_by_id(item.parent_id) if item.parent_id else None
        return {
            "title": item.title, "description": item.description or None, "priority": item.priority.value,
            "module": modules.get(item.module_id), "cycle": cycles.get(item.cycle_id), "estimate": item.estimate,
            "branch": item.branch_name or None, "from_branch": item.from_branch or None,
            "to_branch": item.to_branch or None, "due": item.due_date,
            "started_at": item.started_at and item.started_at.isoformat(),
            "completed_at": item.completed_at and item.completed_at.isoformat(),
            "plan": item.plan_path, "memory": item.memory_path, "parent": parent and parent.identifier,
            "assignee": self.member_names().get(item.assignee_id), "spec": item.spec_ref,
        }

    def _member(self, name: str | None) -> str | None:
        """The id of the project member with this name, added on first use. No name, no member."""
        name = (name or "").strip()
        if not name:
            return None
        find = select(MemberModel.id).where(MemberModel.project_id == str(self.project.id), MemberModel.name == name)
        if found := self.session.scalar(find):
            return found
        # Another process may make this member between our read and our insert. The unique (project_id, name) turns
        # its row into a conflict our insert skips, then we reread theirs. Catching the IntegrityError instead would
        # roll back the caller's whole write: pysqlite gives no working savepoint. The insert runs here, ahead of the
        # rows that point at the member, as a flush orders inserts by class, not by foreign key.
        self.session.execute(
            sqlite_insert(MemberModel).values(id=str(uuid4()), project_id=str(self.project.id), name=name)
            .on_conflict_do_nothing()
        )
        return self.session.scalar(find)

    def member_names(self) -> dict[UUID, str]:
        rows = self.session.execute(
            select(MemberModel.id, MemberModel.name).where(MemberModel.project_id == str(self.project.id))
        ).all()
        return {UUID(id_): name for id_, name in rows}

    def _log(self, item, event: str, payload: dict, actor: str | None = None, at=None) -> None:
        """Append one event to the item's activity log, in the same commit as the write it records.
        actor is a member name, added on first use; without it the event has no actor."""
        self.session.add(ActivityModel(
            project_id=str(self.project.id), work_item_id=str(item.id), actor_id=self._member(actor),
            event_type=event, payload=json.dumps(payload), created_at=at or utcnow(),
        ))

    def activity(self, item) -> list[dict]:
        """Every event logged on one item, oldest first; one write's events keep the order they were made in."""
        rows = self.session.execute(
            select(ActivityModel, MemberModel.name)
            .outerjoin(MemberModel, MemberModel.id == ActivityModel.actor_id)
            .where(ActivityModel.work_item_id == str(item.id))
            .order_by(ActivityModel.created_at, literal_column("activity.rowid"))
        ).all()
        return [
            # SQLite hands DateTime(timezone=True) back naive; it was written as UTC
            {"at": row.created_at.replace(tzinfo=timezone.utc), "actor": name, "event": row.event_type,
             "payload": json.loads(row.payload)}
            for row, name in rows
        ]

    def comment(self, identifier: str, body: str, actor=None) -> None:
        body = body.strip()
        if not body:
            raise ValidationError("A comment cannot be empty.")
        item = self._item(identifier)
        now = utcnow()
        self.session.add(CommentModel(work_item_id=str(item.id), author_id=self._member(actor), body=body, created_at=now))
        self._log(item, "comment", {"body": body}, actor, now)
        self.session.commit()

    def comments(self, item) -> list[dict]:
        rows = self.session.execute(
            select(CommentModel, MemberModel.name)
            .outerjoin(MemberModel, MemberModel.id == CommentModel.author_id)
            .where(CommentModel.work_item_id == str(item.id))
            .order_by(CommentModel.created_at, literal_column("comments.rowid"))
        ).all()
        return [
            {"author": name, "body": row.body, "created_at": row.created_at.replace(tzinfo=timezone.utc)}
            for row, name in rows
        ]

    def label_names(self) -> dict[UUID, list[str]]:
        """The labels on each labelled item of the project, by item id, in name order."""
        rows = self.session.execute(
            select(WorkItemLabelModel.work_item_id, LabelModel.name)
            .join(LabelModel, LabelModel.id == WorkItemLabelModel.label_id)
            .where(LabelModel.project_id == str(self.project.id))
            .order_by(LabelModel.name)
        ).all()
        names: dict[UUID, list[str]] = {}
        for item_id, name in rows:
            names.setdefault(UUID(item_id), []).append(name)
        return names

    def label_task(self, identifier: str, add=(), remove=(), actor=None) -> list[str]:
        """Add and remove labels on one item; returns the labels it then carries. A label is made in the project on
        first use. Adding a label the item carries, or removing one it lacks, changes and logs nothing."""
        add, remove = [n.strip() for n in add], [n.strip() for n in remove]
        if "" in add + remove:
            raise ValidationError("A label name cannot be empty.")
        item = self._item(identifier)
        for attempt in range(2):  # another process made the same label between our read and our write: reread once
            try:
                carried = self.label_names().get(item.id, [])
                for name in add:
                    if name not in carried:
                        self.session.add(WorkItemLabelModel(work_item_id=str(item.id), label_id=self._label_id(name)))
                        self._log(item, "label_added", {"label": name}, actor)
                        carried.append(name)
                for name in remove:
                    if name in carried:
                        # another process may have removed the same link since label_names(): then nothing to log
                        if link := self.session.get(WorkItemLabelModel, (str(item.id), self._label_id(name))):
                            self.session.delete(link)
                            self._log(item, "label_removed", {"label": name}, actor)
                        carried.remove(name)
                self.session.commit()
                return sorted(carried)
            except IntegrityError:
                self.session.rollback()
                if attempt:
                    raise

    def _label_id(self, name: str) -> str:
        row = self.session.scalar(
            select(LabelModel).where(LabelModel.project_id == str(self.project.id), LabelModel.name == name)
        )
        if row is None:
            row = LabelModel(id=str(uuid4()), project_id=str(self.project.id), name=name)
            self.session.add(row)
            self.session.flush()  # the label before the link that points at it
        return row.id

    def relate(self, source: str, target: str, type_: str, actor=None) -> bool:
        """Record that one item is related to, or duplicates, another. False when that was already recorded."""
        try:
            kind = RelationType(type_)
        except ValueError:
            raise ValidationError(f"Unknown relation type {type_!r}. Use related_to or duplicates.") from None
        if kind not in (RelationType.RELATED_TO, RelationType.DUPLICATES):
            raise ValidationError(f"{kind.value} is a dependency: record it with nod depends.")
        source_item, target_item = self._item(source), self._item(target)
        if source_item.id == target_item.id:
            raise ValidationError(f"{source_item.identifier} cannot relate to itself.")
        added = self._relate(source_item, target_item, kind, actor)
        self.session.commit()
        return added

    def _relate(self, source, target, kind: RelationType, actor) -> bool:
        """Add one relation and log it on the source item. One already recorded is left alone; related_to counts
        whichever way round it was recorded."""
        r = WorkItemRelationModel
        ends = [(source.id, target.id)] + ([(target.id, source.id)] if kind is RelationType.RELATED_TO else [])
        if self.session.scalar(select(r.id).where(r.relation_type == kind.value, or_(*(
            and_(r.source_work_item_id == str(a), r.target_work_item_id == str(b)) for a, b in ends
        ))).limit(1)):
            return False
        self.session.add(r(source_work_item_id=str(source.id), target_work_item_id=str(target.id), relation_type=kind.value))
        self._log(source, "relation_added", {"type": kind.value, "item": target.identifier}, actor)
        return True

    def relations(self, item) -> list[dict]:
        """Every relation the item is in, oldest first: outgoing where it is the source, incoming where the target."""
        r, me = WorkItemRelationModel, str(item.id)
        rows = self.session.scalars(
            select(r).where(or_(r.source_work_item_id == me, r.target_work_item_id == me))
            .order_by(r.created_at, literal_column("work_item_relations.rowid"))
        ).all()
        ident = {str(x.id): x.identifier for x in self.items.list(self.project.id)}
        return [
            {"type": row.relation_type, "item": ident.get(row.target_work_item_id), "direction": "outgoing"}
            if row.source_work_item_id == me else
            {"type": row.relation_type, "item": ident.get(row.source_work_item_id), "direction": "incoming"}
            for row in rows
        ]

    def add_run(self, identifier: str, role: str, session: str, name=None, actor=None) -> dict:
        """Record that an agent session works on an item in a role, status running. A session that already has a
        run reopens it: running again, ended_at cleared. It cannot take another item or role."""
        role, session, name = role.strip(), session.strip(), (name or "").strip() or None
        if not role or not session:
            raise ValidationError("A run needs a role, such as backend, test, review or lead, and a session id.")
        item = self._item(identifier)
        for attempt in range(2):  # another process added the same session between our read and our write: reread once
            run = self._run(session)
            try:
                if run is None:
                    now = utcnow()
                    run = AgentRunModel(
                        project_id=str(self.project.id), work_item_id=str(item.id), role=role, session_id=session,
                        name=name, status=RunStatus.RUNNING.value, started_at=now,
                    )
                    self.session.add(run)
                    self._log(item, "run_added", {"role": role, "session": session, "name": name}, actor, now)
                elif (run.work_item_id, run.role) != (str(item.id), role):
                    taken = self.items.get_by_id(UUID(run.work_item_id))
                    raise ValidationError(
                        f"Session {session} is the {run.role} run of {taken.identifier}: a session runs one item in one role."
                    )
                else:
                    if name and name != run.name:  # a reopen may name the session anew
                        run.name = name
                    self._move_run(run, item, RunStatus.RUNNING, actor)
                self.session.commit()
                return self._run_view(run, item.identifier)
            except IntegrityError:
                self.session.rollback()
                if attempt:
                    raise

    def set_run(self, session: str, status=None, summary=None, actor=None) -> dict:
        """Move a run to another status, set its summary (an empty one clears it), or both."""
        if status is None and summary is None:
            raise ValidationError("Give --status or --summary.")
        run = self._run(session)
        if run is None:
            raise NotFoundError(f"No run has session {session}.")
        item = self.items.get_by_id(UUID(run.work_item_id))
        if status is not None:
            self._move_run(run, item, run_status(status), actor)
        if summary is not None and (summary.strip() or None) != run.summary:
            run.summary = summary.strip() or None
            self._log(item, "run_summary", {"session": run.session_id, "summary": run.summary}, actor)
        self.session.commit()
        return self._run_view(run, item.identifier)

    def find_run(self, session: str) -> dict | None:
        run = self._run(session)
        return run and self._run_view(run, self.items.get_by_id(UUID(run.work_item_id)).identifier)

    def runs(self, item=None, status=None) -> list[dict]:
        """Agent runs, oldest first: of one item or of the whole project, in one status or in any."""
        stmt = (
            select(AgentRunModel, WorkItemModel.identifier)
            .join(WorkItemModel, WorkItemModel.id == AgentRunModel.work_item_id)
            .where(AgentRunModel.project_id == str(self.project.id))
            .order_by(AgentRunModel.started_at, literal_column("agent_runs.rowid"))
        )
        if item is not None:
            stmt = stmt.where(AgentRunModel.work_item_id == str(item.id))
        if status is not None:
            stmt = stmt.where(AgentRunModel.status == run_status(status).value)
        return [self._run_view(run, identifier) for run, identifier in self.session.execute(stmt).all()]

    def _run(self, session: str):
        return self.session.scalar(select(AgentRunModel).where(
            AgentRunModel.project_id == str(self.project.id), AgentRunModel.session_id == session.strip()
        ))

    def _move_run(self, run, item, new: RunStatus, actor) -> None:
        """One status move of a run, logged on its item. ended_at is stamped on done, failed and stopped and cleared
        on the others. The same status is a no op."""
        if run.status == new.value:
            return
        now = utcnow()
        self._log(item, "run_status", {"session": run.session_id, "from": run.status, "to": new.value}, actor, now)
        run.status = new.value
        run.ended_at = now if new in RUN_ENDED else None

    @staticmethod
    def _run_view(run, identifier: str) -> dict:
        # SQLite hands DateTime(timezone=True) back naive; it was written as UTC
        return {
            "item": identifier, "role": run.role, "session": run.session_id, "name": run.name, "status": run.status,
            "started_at": run.started_at.replace(tzinfo=timezone.utc),
            "ended_at": run.ended_at and run.ended_at.replace(tzinfo=timezone.utc), "summary": run.summary,
        }

    def _move(self, item, new: WorkItemStatus, actor=None) -> None:
        """Apply one allowed status change and the timestamps that follow from it. The same status is a no op."""
        if new is item.status:
            return
        if new not in TRANSITIONS[item.status]:
            raise ValidationError(
                f"{item.identifier} cannot go from {item.status.value} to {new.value}. "
                f"From {item.status.value} it can go to: {_names(TRANSITIONS[item.status])}."
            )
        now = utcnow()
        self._log(item, "status", {"from": item.status.value, "to": new.value}, actor, now)
        item.status = new
        if new is WorkItemStatus.IN_PROGRESS:
            item.started_at = item.started_at or now  # hold, resume and reopen keep the first start
        elif new in (WorkItemStatus.TODO, WorkItemStatus.BACKLOG):
            item.started_at = None  # handed back: it is not started any more
        item.completed_at = now if new is WorkItemStatus.DONE else None

    def history(self, item=None, limit: int | None = None) -> list[StatusChange]:
        """Recorded status changes, oldest first: of one item, or of the whole project.
        limit keeps the most recent ones. Items that moved before the log existed have no entries."""
        stmt = (
            select(ActivityModel, WorkItemModel.identifier)
            .join(WorkItemModel, WorkItemModel.id == ActivityModel.work_item_id)
            .where(ActivityModel.project_id == str(self.project.id), ActivityModel.event_type == "status")
            .order_by(ActivityModel.created_at.desc(), ActivityModel.id)
        )
        if item is not None:
            stmt = stmt.where(ActivityModel.work_item_id == str(item.id))
        if limit:
            stmt = stmt.limit(limit)
        changes = []
        for row, identifier in self.session.execute(stmt).all():
            payload = json.loads(row.payload)
            # SQLite hands DateTime(timezone=True) back naive; it was written as UTC
            changes.append(StatusChange(row.id, identifier, payload["from"], payload["to"], row.created_at.replace(tzinfo=timezone.utc)))
        return changes[::-1]

    def worked(self) -> dict[str, float]:
        """Seconds each item spent in progress, by identifier: hold and waiting time left out."""
        by_item: dict[str, list[StatusChange]] = {}
        for change in self.history():
            by_item.setdefault(change.identifier, []).append(change)
        return {
            identifier: seconds
            for identifier, changes in by_item.items()
            if (seconds := stage_seconds(changes).get(WorkItemStatus.IN_PROGRESS.value))
        }

    def add_dependency(self, source: str, target: str, actor=None) -> bool:
        """False when that dependency was already recorded."""
        source_item = self.items.get(self.project.id, source)
        target_item = self.items.get(self.project.id, target)
        if not source_item or not target_item:
            raise NotFoundError("Both Work Items must exist.")

        graph = self._dependency_graph()
        graph.add_edge(source_item.identifier, target_item.identifier)
        if not nx.is_directed_acyclic_graph(graph):
            raise DependencyCycleError("Dependency would create a cycle.")

        added = self._relate(source_item, target_item, RelationType.DEPENDS_ON, actor)
        self.session.commit()
        return added

    def sync_spec(self, spec, apply: bool = False, actor: str | None = None) -> dict:
        """What it takes to make nod match a spec without errors (nod.application.spec.load):
        * plan: what to create or adopt, Spec sections to add to descriptions, status moves and depends;
        * drift: each field the spec owns that nod holds otherwise; the sync overwrites it;
        * errors: what nod cannot take, such as adopting an item it lacks, or depends that close a loop;
        * unmapped: the modules, open cycles and open items the spec does not define.
        With apply it writes the plan and the drift as actor, under one write lock, all or none: errors write nothing."""
        if spec.errors:
            raise ValidationError("The spec has errors; nod spec check lists them.")
        if not apply:
            return self._reconcile(spec, False, actor)
        self.session.connection().exec_driver_sql("BEGIN IMMEDIATE")  # no writer between the plan and its writes
        try:
            result = self._reconcile(spec, False, actor)
            if not result["errors"]:
                result = self._reconcile(spec, True, actor)  # the same snapshot: the same changes, now written
            if result["errors"]:
                self.session.rollback()
            else:
                self.session.commit()
            return result
        except BaseException:
            self.session.rollback()
            raise

    def _reconcile(self, spec, apply: bool, actor) -> dict:
        """One pass over the spec: every difference is noted, and written too when apply."""
        out = {"plan": [], "drift": [], "errors": [], "unmapped": {}}
        pid, now = self.project.id, utcnow()

        def note(drift: bool = False, **entry) -> None:
            out["drift" if drift else "plan"].append(entry)

        def fail(message: str) -> None:
            out["errors"].append(message)

        # releases become cycles and areas modules, matched by slug: names, dates and statuses come from the spec
        cycles = {c.slug: c for c in self.cycles.list()}
        for release in spec.releases:
            want = {"name": release.name, "status": release.status, "start": release.start, "end": release.end}
            cycle = cycles.get(release.slug)
            if cycle is None:
                cycles[release.slug] = cycle = Cycle(
                    uuid4(), pid, release.name, release.slug, status=CycleStatus(release.status),
                    start_date=release.start, end_date=release.end,
                )
                note(action="create", kind="cycle", ref=release.slug, fields=want)
                if apply:
                    self.cycles.add(cycle)
                continue
            have = {"name": cycle.name, "status": cycle.status.value, "start": cycle.start_date, "end": cycle.end_date}
            for key in want:
                if have[key] != want[key]:
                    note(True, action="set", kind="cycle", ref=release.slug, field=key, **{"from": have[key], "to": want[key]})
            if apply and have != want:
                cycle.name, cycle.status = release.name, CycleStatus(release.status)
                cycle.start_date, cycle.end_date = release.start, release.end
                self.cycles.update(cycle)
        if BUCKET not in cycles and any(r.cycle == BUCKET for c in spec.capabilities for r in c.requirements):
            cycles[BUCKET] = Cycle(uuid4(), pid, "Feature bucket", BUCKET)  # no release defines it: made, never owned
            note(action="create", kind="cycle", ref=BUCKET, fields={"name": "Feature bucket", "status": "upcoming", "start": None, "end": None})
            if apply:
                self.cycles.add(cycles[BUCKET])
        modules = {m.slug: m for m in self.modules.list()}
        for area in spec.areas:
            want = {"name": area.name, "description": area.summary or None}
            module = modules.get(area.slug)
            if module is None:
                modules[area.slug] = module = Module(uuid4(), pid, area.name, area.slug, description=want["description"])
                note(action="create", kind="module", ref=area.slug, fields=want)
                if apply:
                    self.modules.add(module)
                continue
            have = {"name": module.name, "description": module.description or None}
            for key in want:
                if have[key] != want[key]:
                    note(True, action="set", kind="module", ref=area.slug, field=key, **{"from": have[key], "to": want[key]})
            if apply and have != want:
                module.name, module.description = area.name, want["description"]
                self.modules.update(module)
        if apply:
            self.session.flush()  # cycles and modules before the items that point at them: a flush orders by class

        # capabilities become epics and requirements items, each found by its spec_ref, else adopted, else made
        items = self.items.list(pid)
        by_ref = {x.spec_ref: x for x in items if x.spec_ref}
        by_ident = {x.identifier: x for x in items}
        by_id = {x.id: x for x in items}
        module_slug = {m.id: m.slug for m in modules.values()}
        cycle_slug = {c.id: c.slug for c in cycles.values()}
        sequence = count(self.items.next_sequence(pid))  # under the write lock when apply: nobody takes a number meanwhile
        fresh: set[UUID] = set()  # the items this pass makes
        placed: dict[str, WorkItem] = {}  # spec id -> its item

        def ident(item) -> str | None:
            """An item's identifier; None while a dry run only plans to make it."""
            return None if item.id in fresh and not apply else item.identifier

        def label(item) -> str | None:
            return item and (ident(item) or item.spec_ref)

        def make(ref, epic, title, state, file, module, cycle, parent, done_when) -> WorkItem:
            status, seq = INITIAL[state], next(sequence)
            item = WorkItem(
                uuid4(), pid, seq, f"{self.project.identifier}-{seq}", title,
                description=with_sections(title, file, ref, done_when)[0],
                type=WorkItemType.EPIC if epic else WorkItemType.TASK, status=status,
                parent_id=parent and parent.id, module_id=module.id, cycle_id=cycle and cycle.id,
                # sync makes an item in the stage the spec says, a done one with no start: it shipped before nod knew it
                started_at=now if status is WorkItemStatus.IN_PROGRESS else None,
                completed_at=now if status is WorkItemStatus.DONE else None, spec_ref=ref,
            )
            fresh.add(item.id)
            by_id[item.id] = item
            if apply:
                self.items.add(item)
                self.session.flush()  # the item row first: the log entries point at it
                self._log(item, "created", {"title": title, "type": item.type.value}, actor, now)
                self._log(item, "status", {"from": None, "to": status.value}, actor, now)
            fields = {"title": title, "status": status.value, "module": module.slug}
            if not epic:
                fields |= {"cycle": cycle.slug, "parent": label(parent)}
            note(action="create", kind="epic" if epic else "item", ref=ref, item=ident(item), fields=fields)
            return item

        def place(ref, nod, epic, title, state, file, module, cycle=None, parent=None, done_when=None):
            kind = "epic" if epic else "item"
            item, target = by_ref.get(ref), by_ident.get(nod.upper()) if nod else None
            if nod and target is None:
                return fail(f"{file}: {ref} adopts {nod}, which nod does not have")
            if item is not None and target is not None and item.id != target.id:
                return fail(f"{file}: {ref} adopts {target.identifier}, but {item.identifier} carries {ref}")
            if item is None and target is not None and target.spec_ref:
                return fail(f"{file}: {ref} adopts {target.identifier}, which carries {target.spec_ref}")
            adopt, item = item is None and target is not None, item or target
            if item is None:
                placed[ref] = make(ref, epic, title, state, file, module, cycle, parent, done_when)
                return placed[ref]
            if epic and item.type is not WorkItemType.EPIC:
                return fail(f"{file}: {ref} is a capability, so {item.identifier} must be an epic, not a {item.type.value}")
            if not epic and parent.id not in fresh and parent.id != item.parent_id:
                try:
                    self._check_parent(item, parent)
                except ValidationError as exc:
                    return fail(f"{file}: {ref}: {exc}")
            changed = False
            if adopt:
                note(action="adopt", kind=kind, ref=ref, item=item.identifier)
                if apply:
                    item.spec_ref, changed = ref, True
                    self._log(item, "spec", {"from": None, "to": ref}, actor)
            # the spec owns these: a value nod holds otherwise is drift, overwritten
            want = {"title": ("title", title, title), "module": ("module_id", module.id, module.slug)}
            have = {"title": item.title, "module": module_slug.get(item.module_id)}
            if not epic:
                want |= {"cycle": ("cycle_id", cycle.id, cycle.slug), "parent": ("parent_id", parent.id, label(parent))}
                have |= {"cycle": cycle_slug.get(item.cycle_id), "parent": label(by_id.get(item.parent_id))}
            for key, (attr, value, shown) in want.items():
                if have[key] != shown:
                    note(True, action="set", kind=kind, ref=ref, item=item.identifier, field=key, **{"from": have[key], "to": shown})
                    if apply:
                        setattr(item, attr, value)
                        self._log(item, key, {"from": have[key], "to": shown}, actor)
                        changed = True
            text, added, replaced = with_sections(item.description, file, ref, done_when)
            if added or replaced:
                note(bool(replaced), action="set", kind=kind, ref=ref, item=item.identifier, field="description", added=added, replaced=replaced)
                if apply:
                    self._log(item, "description", {"from": item.description or None, "to": text}, actor)
                    item.description, changed = text, True
            if (move := spec_move(state, item.status)) is not None:
                note(action="status", kind=kind, ref=ref, item=item.identifier, **{"from": item.status.value, "to": move.value})
                if apply:
                    self._move(item, move, actor)
                    changed = True
            if changed:  # an unchanged row is not written: its updated_at stays
                self.items.update(item)
            placed[ref] = item
            return item

        for cap in spec.capabilities:
            module = modules[cap.area]
            if epic := place(cap.id, cap.nod, True, cap.title, cap.status, cap.file, module):
                for req in cap.requirements:
                    place(req.id, req.nod, False, req.title, req.status, cap.file, module, cycles[req.cycle], epic, req.done_when)

        # depends become depends_on edges; sync adds the missing ones and never removes one
        rel = WorkItemRelationModel
        edges = set(self.session.execute(
            select(rel.source_work_item_id, rel.target_work_item_id).where(rel.relation_type == RelationType.DEPENDS_ON.value)
        ).tuples())
        graph = nx.DiGraph((UUID(s), UUID(t)) for s, t in sorted(edges))  # sorted: the same loop found on every run
        for cap in spec.capabilities:
            for req in cap.requirements:
                for on in req.depends:
                    source, target = placed.get(req.id), placed.get(on)
                    if source is None or target is None or (str(source.id), str(target.id)) in edges:
                        continue  # an item in error is reported already
                    graph.add_edge(source.id, target.id)
                    note(action="depends", kind="item", ref=req.id, item=ident(source), on=on, target=ident(target))
                    if apply:
                        self._relate(source, target, RelationType.DEPENDS_ON, actor)
        if not nx.is_directed_acyclic_graph(graph):
            loop = [label(by_id[u]) for u, _ in nx.find_cycle(graph)]
            loop = loop[loop.index(min(loop)):] + loop[:loop.index(min(loop))]
            fail(f"the depends would close a loop in nod: {' → '.join(loop + loop[:1])}")

        areas, releases = {a.slug for a in spec.areas}, {r.slug for r in spec.releases} | {BUCKET}
        mapped = {x.id for x in placed.values()}
        out["unmapped"] = {
            "modules": sorted(slug for slug in modules if slug not in areas),
            "cycles": sorted(
                slug for slug, c in cycles.items()
                if slug not in releases and c.status in (CycleStatus.UPCOMING, CycleStatus.ACTIVE)
            ),
            "items": [
                {"identifier": x.identifier, "status": x.status.value, "title": x.title} for x in items
                if x.status not in (WorkItemStatus.DONE, WorkItemStatus.CANCELLED) and not x.spec_ref and x.id not in mapped
            ],
        }
        return out

    def _dependency_graph(self):
        graph = nx.DiGraph()
        rows = self.session.scalars(
            select(WorkItemRelationModel).where(
                WorkItemRelationModel.relation_type == RelationType.DEPENDS_ON.value
            )
        ).all()
        for row in rows:
            source = self.session.get(__import__("nod.infrastructure.models", fromlist=["WorkItemModel"]).WorkItemModel, row.source_work_item_id)
            target = self.session.get(__import__("nod.infrastructure.models", fromlist=["WorkItemModel"]).WorkItemModel, row.target_work_item_id)
            if source and target:
                graph.add_edge(source.identifier, target.identifier)
        return graph

    def scope(self, module: str | None = None, cycle: str | None = None):
        """Resolve optional module and cycle slugs. An unknown slug is an error, never a
        silently unfiltered (or unassigned) result."""
        module_obj = self.modules.get(module) if module else None
        if module and module_obj is None:
            raise NotFoundError(f"Module not found: {module}")
        cycle_obj = self.cycles.get(cycle) if cycle else None
        if cycle and cycle_obj is None:
            raise NotFoundError(f"Cycle not found: {cycle}")
        return module_obj, cycle_obj

    def parent(self, ref: str | None):
        """Resolve a parent identifier (an epic). Unknown or non-epic is an error."""
        if not ref:
            return None
        obj = self.items.get(self.project.id, ref)
        if obj is None:
            raise NotFoundError(f"Parent not found: {ref}")
        if obj.type is not WorkItemType.EPIC:
            raise ValidationError(f"Parent {obj.identifier} is a {obj.type.value}, not an epic.")
        return obj

    def _check_parent(self, item, parent) -> None:
        node = parent
        while node is not None:  # self parent and loops: item must not be on the parent's ancestor chain
            if node.id == item.id:
                raise ValidationError(f"{item.identifier} cannot be its own ancestor.")
            node = self.items.get_by_id(node.parent_id) if node.parent_id else None

    def children(self, item):
        return self.items.list(self.project.id, parent=item)

    def view(self, item) -> dict:
        """One item whole, as task show --json prints it and the MCP get tool returns it: its fields, then its
        parent, children, status history, assignee, labels, comments, relations, activity and runs. JSON ready:
        ids, enums and times are text."""
        parent = self.items.get_by_id(item.parent_id) if item.parent_id else None
        data = vars(item) | {
            "parent": parent and parent.identifier,
            "children": [{"identifier": k.identifier, "title": k.title, "status": k.status.value} for k in self.children(item)],
            "history": [{"from": c.from_status, "to": c.to_status, "at": c.at} for c in self.history(item)],
            "assignee": self.member_names().get(item.assignee_id), "labels": self.label_names().get(item.id, []),
            "comments": self.comments(item), "relations": self.relations(item), "activity": self.activity(item),
            "runs": self.runs(item=item),
        }
        return json.loads(json.dumps(data, default=str))

    def graph(self, module=None, cycle=None, orphaned: bool = False):
        """Dependency graph of the items in scope (a resolved module and/or cycle). A
        prerequisite outside the scope is not drawn; the item lists it under
        ``needs_outside`` so a blocker in another release or area stays visible."""
        from nod.infrastructure.models import WorkItemRelationModel, WorkItemModel
        graph = nx.DiGraph()
        items = self.items.list(self.project.id)
        modules = {m.id: m.slug for m in self.modules.list()}
        idents = {i.id: i.identifier for i in items}
        for item in items:
            graph.add_node(
                item.identifier,
                title=item.title,
                status=item.status.value,
                priority=item.priority.value,
                description=item.description or "",
                branch=item.branch_name,
                from_branch=item.from_branch,
                to_branch=item.to_branch,
                due_date=item.due_date,
                overdue=is_overdue(item),
                missing=missing_placement(item),
                module=modules.get(item.module_id),
                parent=idents.get(item.parent_id),
            )
        # dependencies only: a DiGraph keeps one edge per pair, so a related_to row would overwrite a depends_on edge
        rows = self.session.scalars(select(WorkItemRelationModel).where(
            WorkItemRelationModel.relation_type.in_((RelationType.DEPENDS_ON.value, RelationType.BLOCKS.value))
        )).all()
        for row in rows:
            source = self.session.get(WorkItemModel, row.source_work_item_id)
            target = self.session.get(WorkItemModel, row.target_work_item_id)
            if source and target:
                graph.add_edge(source.identifier, target.identifier, relation=row.relation_type)
        if module is None and cycle is None and not orphaned:
            return graph
        keep = {i.identifier for i in self.items.list(self.project.id, module=module, cycle=cycle, orphaned=orphaned)}
        for n in keep:
            # depends_on points at the prerequisite, blocks points away from it
            needs = [v for v in graph.successors(n) if graph.edges[n, v].get("relation") == "depends_on"]
            needs += [u for u in graph.predecessors(n) if graph.edges[u, n].get("relation") == "blocks"]
            graph.nodes[n]["needs_outside"] = sorted(x for x in needs if x not in keep)
        return graph.subgraph(keep).copy()
