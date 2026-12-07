import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import DeclarativeBase, sessionmaker, Session

from nod.domain.errors import ValidationError
from nod.infrastructure import journal


class Base(DeclarativeBase):
    pass


def db_path(cwd: Path | None = None) -> Path:
    """NOD_DB, else <main checkout>/.nod/nod.db (shared by every worktree), else <cwd>/.nod/nod.db."""
    if env := os.environ.get("NOD_DB"):
        return Path(env).expanduser().resolve()
    return repo_root(cwd) / ".nod" / "nod.db"


def repo_root(cwd: Path | None = None) -> Path:
    """The root of the main checkout, shared by every worktree, else cwd: where .nod lives, and what nod init names
    the project after, wherever NOD_DB puts the file."""
    cwd = cwd or Path.cwd()
    out = subprocess.run(
        ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
        cwd=cwd, capture_output=True, text=True,
    )
    common = Path(out.stdout.strip())
    # ponytail: bare repos and submodules (common dir not named .git) fall back to cwd
    return common.parent if out.returncode == 0 and common.name == ".git" else cwd


def database_url(db: Path) -> str:
    return f"sqlite:///{db}"


def create_session_factory(db: Path):
    engine = create_engine(
        database_url(db),
        connect_args={"check_same_thread": False, "timeout": 10},
    )

    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=10000")
        cursor.close()

    if moved := migrate(engine):
        journal.append(db, migration={"from": moved[0], "to": moved[1]}, schema=moved[1])
    return sessionmaker(bind=engine, class_=Session, expire_on_commit=False)


# Schema changes made after databases already exist, in order. Each runs once per
# database, tracked by SQLite's user_version, so an existing .nod/nod.db upgrades in
# place on its next command. Append only: never edit or reorder an applied entry.
# An entry is one statement or a tuple of them, run in order. A fresh create_all schema
# runs every entry too, so each statement must change nothing there.
MIGRATIONS = [
    "ALTER TABLE work_items ADD COLUMN from_branch VARCHAR(255)",
    "ALTER TABLE work_items ADD COLUMN to_branch VARCHAR(255)",
    "ALTER TABLE work_items ADD COLUMN due_date VARCHAR(10)",
    "ALTER TABLE work_items ADD COLUMN plan_path TEXT",
    "ALTER TABLE work_items ADD COLUMN memory_path TEXT",
    "ALTER TABLE work_items ADD COLUMN started_at DATETIME",
    # 7, NOD-19: agent runs, spec refs and one member per name. Every statement can run
    # again, so a migration cut short finishes on the next command.
    (
        # the columns and constraints create_all gives AgentRunModel, so fresh and migrated databases match
        """CREATE TABLE IF NOT EXISTS agent_runs (
            id VARCHAR(36) NOT NULL,
            project_id VARCHAR(36) NOT NULL,
            work_item_id VARCHAR(36) NOT NULL,
            role VARCHAR(64) NOT NULL,
            session_id VARCHAR(200) NOT NULL,
            name VARCHAR(200),
            status VARCHAR(32) NOT NULL,
            started_at DATETIME NOT NULL,
            ended_at DATETIME,
            summary TEXT,
            PRIMARY KEY (id),
            FOREIGN KEY(project_id) REFERENCES projects (id),
            FOREIGN KEY(work_item_id) REFERENCES work_items (id) ON DELETE CASCADE,
            UNIQUE (session_id)
        )""",
        "ALTER TABLE work_items ADD COLUMN spec_ref VARCHAR(100)",
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_work_items_spec_ref ON work_items (project_id, spec_ref)",
        # Members of one name (two first uses at the same instant) merge into one. Members carry no created_at,
        # so the lowest rowid wins: the insert order, unless a VACUUM renumbered it, so which row survives is best
        # effort while no reference is ever lost. Every member foreign key is repointed, then the later rows go and
        # the unique index keeps it that way. An older nod that writes a new member during this step makes the index
        # fail once; nothing is kept half done and the next command runs the migration again.
        """CREATE TEMP TABLE member_merge AS
           SELECT later.id AS old_id, first.id AS new_id
           FROM members AS later JOIN members AS first
             ON first.project_id = later.project_id AND first.name = later.name AND first.rowid != later.rowid
           WHERE first.rowid = (SELECT min(m.rowid) FROM members AS m
                                WHERE m.project_id = later.project_id AND m.name = later.name)""",
        "UPDATE activity SET actor_id = (SELECT new_id FROM member_merge WHERE old_id = activity.actor_id) "
        "WHERE actor_id IN (SELECT old_id FROM member_merge)",
        "UPDATE comments SET author_id = (SELECT new_id FROM member_merge WHERE old_id = comments.author_id) "
        "WHERE author_id IN (SELECT old_id FROM member_merge)",
        "UPDATE work_items SET assignee_id = (SELECT new_id FROM member_merge WHERE old_id = work_items.assignee_id) "
        "WHERE assignee_id IN (SELECT old_id FROM member_merge)",
        "DELETE FROM members WHERE id IN (SELECT old_id FROM member_merge)",
        "DROP TABLE member_merge",
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_members_project_name ON members (project_id, name)",
    ),
]


def migrate(engine) -> tuple[int, int] | None:
    """Apply pending MIGRATIONS; returns the versions (from, to) when there were any. A database with no tables
    yet is left to create_all."""
    with engine.begin() as conn:
        exists = conn.exec_driver_sql(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'work_items'"
        ).first()
        if not exists:
            return None
        version = conn.exec_driver_sql("PRAGMA user_version").scalar()
        for number, step in enumerate(MIGRATIONS[version:], start=version + 1):
            for statement in (step,) if isinstance(step, str) else step:
                try:
                    conn.exec_driver_sql(statement)
                except OperationalError as exc:
                    # a fresh create_all schema already has the column, or another nod
                    # process applied it first: either way the change is in place
                    if "duplicate column" not in str(exc):
                        raise
            conn.exec_driver_sql(f"PRAGMA user_version = {number}")
        return (version, len(MIGRATIONS)) if version < len(MIGRATIONS) else None


def create_schema(db: Path) -> None:
    from .models import Base as ModelBase
    db.parent.mkdir(parents=True, exist_ok=True)
    engine = create_session_factory(db).kw["bind"]  # upgrades an existing database, journaled
    ModelBase.metadata.create_all(engine)
    migrate(engine)  # stamps a fresh schema as current: no journal line, nothing was upgraded


def _tables() -> dict[str, set[str]]:
    """Every table nod keeps, parents before children, with its column names."""
    from . import models  # noqa: F401  the tables register on Base as their models load
    return {table.name: {column.name for column in table.columns} for table in Base.metadata.sorted_tables}


def export_database(session) -> dict:
    """Every table's rows as stored, in the order they were written, plus schema_version and exported_at.
    One read snapshot: a write another process commits meanwhile is in the export whole or not at all."""
    conn = session.connection()
    conn.exec_driver_sql("BEGIN")  # pysqlite opens no transaction to read: without one each table is read apart
    data = {
        "schema_version": conn.exec_driver_sql("PRAGMA user_version").scalar(),
        "exported_at": datetime.now(timezone.utc).isoformat(),
    }
    # the tables on disk, not the ones this nod knows: an older nod backing up a newer database keeps them all
    tables = conn.exec_driver_sql(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY rowid"
    ).scalars().all()
    for table in tables:
        data[table] = [dict(row._mapping) for row in conn.exec_driver_sql(f'SELECT * FROM "{table}" ORDER BY rowid')]
    return data


def import_database(db: Path, data) -> int:
    """Load an export into db, made when missing, keeping every id; returns the rows loaded. The database must
    hold no project yet. All or nothing: an export that does not load leaves the database as it was."""
    tables = _tables()
    if not isinstance(data, dict) or not isinstance(data.get("schema_version"), int):
        raise ValidationError("Not a nod export: there is no schema_version.")
    if data["schema_version"] > len(MIGRATIONS):
        raise ValidationError(
            f"The export has schema {data['schema_version']} and this nod knows {len(MIGRATIONS)}: upgrade nod to import it."
        )
    if unknown := sorted(set(data) - set(tables) - {"schema_version", "exported_at"}):
        raise ValidationError(f"Not a nod export: unknown tables {', '.join(unknown)}.")
    for table, columns in tables.items():
        rows = data.get(table, [])
        if not isinstance(rows, list) or not all(
            isinstance(row, dict) and row and set(row) <= columns
            and all(value is None or isinstance(value, (str, int, float)) for value in row.values())
            for row in rows
        ):
            raise ValidationError(f"Not a nod export: the {table} rows are not objects of its columns.")
    create_schema(db)
    session = create_session_factory(db)()
    try:
        conn = session.connection()
        conn.exec_driver_sql("BEGIN IMMEDIATE")  # the write lock before the check: a second import waits, then refuses
        if conn.exec_driver_sql("SELECT 1 FROM projects").first():
            raise ValidationError(
                f"{db} already has a project. nod import loads into a database with none: run it in a new git "
                "repository without nod init, or point NOD_DB at a new file."
            )
        conn.exec_driver_sql("PRAGMA defer_foreign_keys = ON")  # an item may come before its epic: checked at commit
        count = 0
        for table in tables:
            for row in data.get(table, []):
                names = ", ".join(f'"{name}"' for name in row)  # known column names only, checked above
                conn.exec_driver_sql(
                    f'INSERT INTO "{table}" ({names}) VALUES ({", ".join("?" * len(row))})', tuple(row.values())
                )
                count += 1
        session.commit()
        return count
    except IntegrityError as exc:
        raise ValidationError(f"The export does not load: {exc.orig}.") from None
    finally:
        session.close()
