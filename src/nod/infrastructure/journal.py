"""The operations journal: .nod/log/YYYY-MM-DD.jsonl beside nod.db, one JSON line per event, append only.

Each line is one small O_APPEND write, so lines of processes writing at once never interleave, and a day's file
is never rotated. The first write of a UTC day deletes the files older than KEEP_DAYS. Writing never raises:
the journal must not break the command it records."""
import json
import os
import re
import sqlite3
import sys
from datetime import date, datetime, timedelta, timezone
from importlib import metadata
from pathlib import Path

from nod.domain.errors import GitError
from nod.infrastructure.git import GitService

KEEP_DAYS = 90
DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


def folder(db: Path) -> Path:
    return db.parent / "log"


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 1] + "…"


def append(db: Path, **fields) -> None:
    """Write one line: the process (time, actor, argv, pid, cwd, branch, nod and schema version), then fields; a
    command given in fields (a page of nod serve names its action) replaces argv. A project nod has no database for
    gets no journal."""
    try:
        if not db.exists():
            return
        at = datetime.now(timezone.utc)
        line = {
            "at": at.isoformat(), "actor": os.environ.get("NOD_ACTOR") or None,
            "command": [Path(sys.argv[0]).name, *sys.argv[1:]],
            "result": "ok", "message": None, "items": [], "exit": None, "pid": os.getpid(), "cwd": os.getcwd(),
            "branch": _branch(), "nod": _version(), "schema": None,
        } | fields
        line["command"] = [_cut(str(arg), 200) for arg in line["command"]]
        if line["message"]:
            line["message"] = _cut(line["message"], 1000)
        if line["schema"] is None:
            line["schema"] = _schema(db)
        logs = folder(db)
        logs.mkdir(exist_ok=True)
        if not (ignore := logs / ".gitignore").exists():
            ignore.write_text("*\n")  # .nod may travel with the repository; this machine's journal should not
        path = logs / f"{at.date().isoformat()}.jsonl"
        first = not path.exists()
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
        try:
            os.write(fd, (json.dumps(line, default=str) + "\n").encode())  # one write: one whole line
        finally:
            os.close(fd)
        if first:  # the first write of the day prunes; two first writers racing delete the same files, harmlessly
            cutoff = (at.date() - timedelta(days=KEEP_DAYS)).isoformat()
            for old in logs.glob("*.jsonl"):
                if DAY.fullmatch(old.stem) and old.stem < cutoff:
                    old.unlink(missing_ok=True)
    except Exception:  # disk full, read only, a folder nod cannot make: the command goes on unlogged
        pass


def read(db: Path, since: date | None = None) -> list[dict]:
    """Every line from the since day on, oldest first. A line that is not a JSON object, say cut short by a full
    disk, is skipped."""
    lines = []
    for path in sorted(folder(db).glob("*.jsonl")):
        if not DAY.fullmatch(path.stem) or (since and path.stem < since.isoformat()):
            continue
        for text in path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                line = json.loads(text)
            except ValueError:
                continue
            if isinstance(line, dict):
                lines.append(line)
    return lines


def _branch() -> str | None:
    try:
        return GitService(Path.cwd()).current_branch() or None  # empty when detached
    except (GitError, OSError):
        return None


def _version() -> str:
    try:
        return metadata.version("nod-cli")
    except metadata.PackageNotFoundError:  # run from a source tree that is not installed
        from nod import __version__
        return __version__


def _schema(db: Path) -> int | None:
    try:
        con = sqlite3.connect(db)
        try:
            return con.execute("PRAGMA user_version").fetchone()[0]
        finally:
            con.close()
    except sqlite3.Error:
        return None
