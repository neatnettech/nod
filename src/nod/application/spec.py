"""A spec tree such as docs/spec, read and checked. The structure of a spec file is a TOML block between two +++ lines
at its top, read with the standard tomllib; the markdown under the block is prose for people. Pure: no database.
Services.sync_spec turns a spec without errors into nod's cycles, modules, epics and items."""
import re
import tomllib
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

import networkx as nx

from nod.domain.enums import WorkItemStatus

STATUSES = ("proposed", "planned", "building", "shipped", "retired")
RELEASED = ("planned", "building", "shipped")  # a requirement in one of these names its release
RELEASE_STATUSES = ("upcoming", "active", "completed", "cancelled")
BUCKET = "feature-bucket"  # the cycle of proposed requirements
CAPABILITY_ID = re.compile(r"[A-Z0-9]{2,16}")
KEYS = {
    "areas": {"area"},
    "vision": {"goal"},
    "area": {"slug", "name", "summary"},
    "goal": {"id", "title", "metric", "target"},
    "release": {"slug", "name", "status", "start", "end", "goal"},
    "capability": {"id", "title", "area", "status", "goal", "code", "design", "nod", "requirement"},
    "requirement": {"id", "title", "status", "release", "depends", "done_when", "nod"},
}

_S = WorkItemStatus
# the status an item made by sync starts in; an item that exists moves only as spec_move says
INITIAL = {"proposed": _S.BACKLOG, "planned": _S.TODO, "building": _S.IN_PROGRESS, "shipped": _S.DONE, "retired": _S.CANCELLED}


def spec_move(status: str, current: WorkItemStatus) -> WorkItemStatus | None:
    """Where sync moves an item whose spec status is status, or None. nod owns the progress: an item in progress,
    on hold or done is never moved back, building and shipped leave the status alone, and a done item stays done."""
    if status == "proposed" and current is _S.TODO:
        return _S.BACKLOG
    if status == "planned" and current is _S.BACKLOG:
        return _S.TODO
    if status == "retired" and current not in (_S.DONE, _S.CANCELLED):
        return _S.CANCELLED
    return None


@dataclass
class Requirement:
    id: str
    title: str
    status: str
    release: str | None
    depends: list[str]
    done_when: list[str]
    nod: str | None

    @property
    def cycle(self) -> str:
        """The cycle slug of its item: the feature bucket while proposed or when it names no release."""
        return self.release if self.release and self.status != "proposed" else BUCKET


@dataclass
class Capability:
    id: str
    title: str
    area: str
    status: str
    nod: str | None
    file: str  # as the Spec line names it: relative to the repository the spec lives in
    requirements: list[Requirement]


@dataclass
class Release:
    slug: str
    name: str
    status: str
    start: str | None
    end: str | None
    goals: list[str] = field(default_factory=list)  # goal ids
    file: str = ""  # as the Spec line names files: relative to the repository the spec lives in


@dataclass
class Area:
    slug: str
    name: str
    summary: str


@dataclass
class Spec:
    areas: list[Area] = field(default_factory=list)
    releases: list[Release] = field(default_factory=list)
    capabilities: list[Capability] = field(default_factory=list)
    goals: dict[str, str] = field(default_factory=dict)  # goal id -> title
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def front_block(text: str) -> dict | None:
    """The TOML block between two +++ lines at the top of a file; None when the file does not start with one."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "+++":
        return None
    for end in range(1, len(lines)):
        if lines[end].strip() == "+++":
            return tomllib.loads("\n".join(lines[1:end]))
    raise ValueError("the front block has no closing +++ line")


def prose(text: str) -> str:
    """The markdown under a file's front block, the part written for people; the whole text when it has no block."""
    lines = text.splitlines()
    if lines and lines[0].strip() == "+++":
        end = next((i for i in range(1, len(lines)) if lines[i].strip() == "+++"), len(lines) - 1)
        lines = lines[end + 1:]
    return "\n".join(lines).strip()


def load(directory: Path, strict: bool = False) -> Spec:
    """Read and check a spec tree. A problem sync cannot work around is an error, anything else a warning. A capability
    file without a front block is prose waiting for the bootstrap: a warning, skipped by sync; with strict, an error."""
    spec = Spec()
    directory = directory.resolve()
    # every path is named from the repository root: in messages, and in the Spec line of each item
    root = next((p for p in (directory, *directory.parents) if (p / ".git").exists()), directory.parent)
    ids: dict[str, str] = {}  # every goal, capability and requirement id, with the file it is in

    def error(where: str, message: str) -> None:
        spec.errors.append(f"{where}: {message}")

    def read(path: Path):
        """The front block of a file; None when it has none; False when it cannot be read, the error recorded."""
        try:
            return front_block(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:  # tomllib's errors, and a file that is not UTF 8, are ValueErrors
            error(path.relative_to(root).as_posix(), str(exc))
            return False

    def keys(entry: dict, kind: str, where: str) -> None:
        if unknown := sorted(set(entry) - KEYS[kind]):
            spec.warnings.append(f"{where}: unknown key {', '.join(unknown)}")

    def tables(data: dict, key: str, where: str) -> list[dict]:
        value = data.get(key, [])
        if isinstance(value, list) and all(isinstance(t, dict) for t in value):
            for entry in value:
                keys(entry, key, where)
            return value
        error(where, f"{key} must be a list of tables, [[{key}]]")
        return []

    def text(entry: dict, key: str, where: str, required: bool = True) -> str | None:
        value = entry.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if value is not None:
            error(where, f"{key} must be a non empty string")
        elif required:
            error(where, f"{key} is missing")
        return None

    def texts(entry: dict, key: str, where: str) -> list[str]:
        value = entry.get(key, [])
        if isinstance(value, list) and all(isinstance(v, str) for v in value):
            return [v.strip() for v in value]
        error(where, f"{key} must be a list of strings")
        return []

    def status(entry: dict, where: str, allowed) -> str | None:
        value = text(entry, "status", where)
        if value is not None and value not in allowed:
            error(where, f"status {value} is not one of {', '.join(allowed)}")
            return None
        return value

    def day(entry: dict, key: str, where: str) -> str | None:
        value = entry.get(key)
        if value is None or (isinstance(value, date) and not isinstance(value, datetime)):
            return value and value.isoformat()
        error(where, f"{key} must be a TOML date such as 2026-12-10")
        return None

    def claim(id_: str, where: str) -> None:
        if id_ in ids:
            error(where, f"id {id_} is also used in {ids[id_]}")
        else:
            ids[id_] = where

    def goals_known(entry: dict, where: str) -> list[str]:
        named = texts(entry, "goal", where)
        for goal in named:
            if goal not in spec.goals:
                error(where, f"unknown goal {goal}")
        return named

    def block(name: str) -> dict:
        path = directory / name
        where = path.relative_to(root).as_posix()
        if not path.is_file():
            error(where, "missing")
            return {}
        data = read(path)
        if data is None:
            error(where, "no front block: a TOML block between two +++ lines at the top")
        if not isinstance(data, dict):
            return {}
        keys(data, path.stem, where)
        return data

    where = (directory / "areas.md").relative_to(root).as_posix()
    for n, entry in enumerate(tables(block("areas.md"), "area", where), 1):
        slug, name = text(entry, "slug", f"{where}: area {n}"), text(entry, "name", f"{where}: area {n}")
        if slug and any(a.slug == slug for a in spec.areas):
            error(where, f"area {slug} is defined twice")
        elif slug and name:
            spec.areas.append(Area(slug, name, text(entry, "summary", f"{where}: area {n}", required=False) or ""))

    where = (directory / "vision.md").relative_to(root).as_posix()
    for n, entry in enumerate(tables(block("vision.md"), "goal", where), 1):
        goal, title = text(entry, "id", f"{where}: goal {n}"), text(entry, "title", f"{where}: goal {n}")
        if goal:
            claim(goal, where)
            spec.goals[goal] = title or ""

    for path in sorted((directory / "releases").glob("*.md")):
        where = path.relative_to(root).as_posix()
        data = read(path)
        if data is None:
            error(where, "no front block: a TOML block between two +++ lines at the top")
        if not isinstance(data, dict):
            continue
        keys(data, "release", where)
        slug, name, state = text(data, "slug", where), text(data, "name", where), status(data, where, RELEASE_STATUSES)
        start, end = day(data, "start", where), day(data, "end", where)
        goals = goals_known(data, where)
        if slug and slug != path.stem:
            error(where, f"slug {slug} does not match the file name {path.stem}")
        elif start and end and start > end:
            error(where, f"start {start} is after end {end}")
        elif slug and name and state:
            spec.releases.append(Release(slug, name, state, start, end, goals, where))

    areas, releases = {a.slug for a in spec.areas}, {r.slug for r in spec.releases}
    folders = sorted(p for p in directory.iterdir() if p.is_dir() and p.name != "releases" and not p.name.startswith("."))
    for path in (path for folder in folders for path in sorted(folder.glob("*.md"))):
        where = path.relative_to(root).as_posix()
        data = read(path)
        if data is None:
            note = "no front block yet: prose waiting for the bootstrap"
            (spec.errors if strict else spec.warnings).append(f"{where}: {note}" + ("" if strict else ", skipped by sync"))
        if not isinstance(data, dict):
            continue
        keys(data, "capability", where)
        cap_id, title, area = text(data, "id", where), text(data, "title", where), text(data, "area", where)
        state, nod = status(data, where, STATUSES), text(data, "nod", where, required=False)
        goals_known(data, where)
        texts(data, "code", where)
        texts(data, "design", where)
        if area and area not in areas:
            error(where, f"unknown area {area}")
        elif area and area != path.parent.name:
            error(where, f"area {area}, but the file is in {path.parent.name}/")
        if cap_id and not CAPABILITY_ID.fullmatch(cap_id):
            error(where, f"id {cap_id} must be 2 to 16 capital letters and digits")
            continue  # its requirement ids cannot be checked against it
        if cap_id:
            claim(cap_id, where)
        requirements = []
        for n, entry in enumerate(tables(data, "requirement", where), 1):
            req_id = text(entry, "id", f"{where}: requirement {n}")
            at = f"{where}: {req_id or f'requirement {n}'}"
            req_title, req_state = text(entry, "title", at), status(entry, at, STATUSES)
            release = text(entry, "release", at, required=False)
            depends, done_when = texts(entry, "depends", at), texts(entry, "done_when", at)
            if req_id and cap_id and not re.fullmatch(rf"{re.escape(cap_id)}-\d+", req_id):
                error(at, f"id {req_id} must be {cap_id}, a dash and a number")
            elif req_id:
                claim(req_id, where)
            if release and release not in releases:
                error(at, f"unknown release {release}")
            elif req_state in RELEASED and not release:
                error(at, f"{req_state} but names no release")
            if req_id and req_title and req_state:
                requirements.append(Requirement(
                    req_id, req_title, req_state, release, depends, done_when,
                    text(entry, "nod", at, required=False),
                ))
        if state == "shipped":
            for r in requirements:
                if r.status not in ("shipped", "retired"):
                    error(where, f"{cap_id} is shipped, but {r.id} is {r.status}")
        if cap_id and title and area and state:
            spec.capabilities.append(Capability(cap_id, title, area, state, nod, where, requirements))

    known = {r.id: c for c in spec.capabilities for r in c.requirements}
    graph = nx.DiGraph()
    for c in spec.capabilities:
        for r in c.requirements:
            for target in r.depends:
                if target == r.id:
                    error(c.file, f"{r.id} depends on itself")
                elif target not in known:
                    error(c.file, f"{r.id} depends on {target}, which no capability defines")
                else:
                    graph.add_edge(r.id, target)
    for loop in nx.strongly_connected_components(graph):
        if len(loop) > 1:
            spec.errors.append(f"the depends form a loop: {', '.join(sorted(loop))}")

    adopted: dict[str, str] = {}  # nod identifier -> the spec id adopting it
    for c in spec.capabilities:
        for ref, nod, file in ((c.id, c.nod, c.file), *((r.id, r.nod, c.file) for r in c.requirements)):
            if nod and nod.upper() in adopted:
                error(file, f"{ref} adopts {nod}, which {adopted[nod.upper()]} adopts too")
            elif nod:
                adopted[nod.upper()] = ref
    return spec


def spec_line(file: str, ref: str) -> str:
    return f"Spec: {file} {ref}"


def with_sections(description: str | None, file: str, ref: str, done_when: list[str] | None):
    """A description with the sections the spec owns: the Spec line and, for a requirement, the Done when list.
    Returns the text and the sections added (missing) and replaced (saying something else). The rest of the text
    stays as it is. The Spec line is the line 'Spec: <file> <ref>'; the Done when list is the line 'Done when:' and
    the '* ' lines under it."""
    lines = (description or "").splitlines()
    added, replaced = [], []

    def put(name: str, at: int | None, end: int, section: list[str]) -> None:
        if at is None:
            while lines and not lines[-1].strip():
                lines.pop()
            lines.extend(([""] if lines else []) + section)
            added.append(name)
        elif lines[at:end] != section:
            lines[at:end] = section
            replaced.append(name)

    at = next((i for i, line in enumerate(lines) if line.startswith("Spec: ") and line.split()[-1] == ref), None)
    put("Spec line", at, (at or 0) + 1, [spec_line(file, ref)])
    if done_when is not None:
        at = next((i for i, line in enumerate(lines) if line.rstrip() == "Done when:"), None)
        end = (at or 0) + 1
        while at is not None and end < len(lines) and lines[end].startswith("* "):
            end += 1
        put("Done when list", at, end, ["Done when:", *(f"* {' '.join(entry.split())}" for entry in done_when)])
    return ("\n".join(lines) if added or replaced else description), added, replaced
