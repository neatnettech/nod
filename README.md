# Nod

[![CI](https://github.com/neatnettech/nod/actions/workflows/ci.yml/badge.svg)](https://github.com/neatnettech/nod/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/nod-cli)](https://pypi.org/project/nod-cli/)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)
[![Buy me a coffee](https://img.shields.io/badge/buy%20me%20a%20coffee-donate-yellow?logo=buymeacoffee)](https://buymeacoffee.com/neatnettech)

Git-native project management for humans and coding agents.

Nod lives in your repository: project state is stored in `.nod/nod.db` at
the root of the main checkout, so the plan travels with the code. Every git
worktree and subdirectory shares that one database; set `NOD_DB` to use a
different file. Humans drive it through a focused CLI, coding agents drive
the same state through an MCP server.

Where that file does not exist, nod says it is not initialized. A file that is
there but cannot be read (locked, corrupt, or a schema this nod cannot read)
is reported with SQLite's reason instead: the CLI exits 2, an MCP tool returns
the error.

## Install

```bash
# released version from PyPI (both nod and nod-mcp on PATH)
pipx install nod-cli

# bleeding edge, straight from main
pipx install git+https://github.com/neatnettech/nod.git
```

After a PyPI release, update with `pipx upgrade nod-cli`. For git installs,
run `pipx reinstall nod-cli` to pick up new commits.

nod needs git on `PATH`: git finds the repository, and `.nod/nod.db` at the root of
its main checkout, from any worktree or subfolder. Without git every command says so
and exits 2. With `NOD_DB` naming the database, every command but `init` and `import`,
which check that they run in a git repository, works without git.

## Quick start

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

mkdir demo && cd demo
git init
nod init
```

`nod init` names the project after the folder of the main checkout, also when it runs in
a worktree or with `NOD_DB` putting the database elsewhere; `--name` gives it another name.

## Concepts

* **Modules** group work by area: `nod module add "Vault"`
* **Cycles** are timeboxed plans: `nod cycle add "Sprint 1" --start 2026-10-01 --end 2026-10-14`
* **Work items** are epics, stories, tasks, and bugs:
  `nod task add "Seed categories" --module vault --cycle sprint-1 --estimate 2h`
* **Epics** group work that ships together: `nod task add "Slice" --parent OSS-110`
  or `nod task set OSS-133 --parent OSS-110` (`--no-parent` detaches). The parent must be
  an epic, never the item itself, never a loop. `nod task list --parent OSS-110` lists the
  children and `nod task show OSS-110` shows them. Closing an epic leaves children alone.
* **Dependencies** order the work: `nod depends OSS-2 OSS-1`
* **Branch flow** says where the work lives and goes: `--branch` plus optional
  `--from-branch` (the branch or tag it is cut from) and `--to-branch` (where it
  merges), for example `nod task set OSS-2 --from-branch chore/ground --to-branch main`
  for a long lived branch that lands on main later
* **Due dates** are optional per item: `--due 2026-10-16` on `task add` and `task set`
  (an empty value clears it); an open item past its date shows as OVERDUE in
  `nod task list` and `nod graph`
* **Statuses** move one step at a time: `backlog` > `todo` > `in_progress` > `done`.
  `hold` is the blocked side step, entered from and left to `in_progress`. Work can be
  handed back (`in_progress` or `hold` to `todo`, `todo` to `backlog`), a `done` item
  reopens to `in_progress` or `todo`, and `cancelled` is reachable from any open status
  and revives to `backlog` or `todo`. A skipped stage is refused with the statuses that
  are allowed next. A new item starts as `backlog`, `todo` or `in_progress`
* **Timestamps** are UTC and follow the moves: `created_at`, `started_at` (the first move
  to `in_progress`; hold, resume and reopen keep it, handing the item back clears it)
  and `completed_at` (set on `done`, cleared on reopen). `--started-at` and
  `--completed-at` on `task set` take ISO 8601 to backdate (another zone is converted
  to UTC, an empty value clears) and must fit the stage: no start before the item has
  started, no completion unless it is done, never a completion before the start. Cycle
  time is completed minus started. Dates such as due and overdue use the UTC day too
* **Status history** records every move (from, to, when) in the same commit as the move.
  `nod task show` lists it, `--json` and the MCP get tool return it as `history`. It
  gives the time each finished stage took, so time on hold is told apart from time in
  progress. Backdating `--started-at` or `--completed-at` does not rewrite the history,
  and items that moved before the history existed have none
* **Agent context** points an item at the plan and memory files an LLM wrote for it:
  `nod task set NOD-3 --plan ~/.claude/plans/x.md --memory .claude/memory/nod.md`
  (an empty value clears it), so a fresh session can pick the work back up
* **Actors** say who made a change, so a team of agents leaves a trail: `--as <name>` on
  `task add`, `task set`, `task comment`, `task label`, `relate`, `depends`, `run add` and
  `run set`. The name is a member of the project, added on first use and matched exactly
  after that. A project has one member per name: two first uses at the same instant make one
  member (a database from before this rule had its duplicates merged into the oldest when it
  upgraded). `NOD_ACTOR` in the environment is the default for `--as` wherever it exists, so an
  agent started with `NOD_ACTOR=backend` is named on every write without remembering `--as`; an
  `--as` given still wins. Without either the change has no actor (`spec sync` acts as `spec`, and the
  `nod serve` pages write as `owner`). The `nod-mcp` write tools take the same name as `actor`, with
  `NOD_ACTOR` as its default too
* **Spec refs** tie an item to the requirement it implements: `--spec KIOSK-4` on `task add`
  and `task set` (an empty value clears it). A ref belongs to at most one item of the project,
  so setting one that another item carries is refused. `nod task list --spec KIOSK-4` finds
  the item, and `task list --json` and `task show --json` carry the ref as `spec_ref`.
  `nod spec sync` sets them from a spec tree (see Spec below)
* **Assignee**: `nod task set NOD-3 --assignee alice` (an empty value clears it).
  `task list` and `task show` name the assignee; the list gets its column once someone is
  assigned
* **Comments**: `nod task comment NOD-3 --as alice "Ready for review"`. `task show` lists
  them oldest first with their author
* **Labels**: `nod task label NOD-3 --add api --add urgent --remove draft` (both
  repeatable) prints the labels the item then carries. A label is made in the project on
  first use; adding a label the item carries, or removing one it lacks, changes nothing.
  `nod task list --label api --label urgent` lists the items carrying every label given and
  combines with the other filters
* **Relations** beside dependencies: `nod relate NOD-3 NOD-5` says they are related
  (`--type related_to`, the default) and `--type duplicates` says NOD-3 duplicates NOD-5.
  A `related_to` relation is one relation whichever way round it is recorded, and recording
  a relation again changes nothing. Dependencies stay on `nod depends`; `nod graph` draws
  dependencies only
* **Activity** logs every write on an item with its actor, in the same commit as the write.
  `nod task show` prints it and `--json` returns it as `activity`, oldest first. The events
  and their payloads:
  * `created` `{"title", "type"}`
  * `status` `{"from", "to"}`, one per move: the status history (`history` keeps the moves alone)
  * one event per field `task set` changed, named after the field: `title`, `description`,
    `priority`, `module`, `cycle`, `estimate`, `branch`, `from_branch`, `to_branch`, `due`,
    `started_at`, `completed_at`, `plan`, `memory`, `parent`, `assignee` and `spec`, each
    `{"from", "to"}` with module and cycle by slug, parent by identifier and assignee by
    name. A field set to the value it had logs nothing, and `started_at` and `completed_at`
    are logged only when given by hand: the stamps a move sets belong to its `status` event
  * `append` `{"text"}` for text added with `--append`
  * `comment` `{"body"}`
  * `label_added` and `label_removed` `{"label"}`
  * `relation_added` `{"type", "item"}`, on the item the relation starts from, for `relate`
    and `depends` alike
  * `run_added` `{"role", "session", "name"}`, `run_status` `{"session", "from", "to"}` (a
    reopened run included) and `run_summary` `{"session", "summary"}` for agent runs

`nod task show --json` returns the item's fields with `parent`, `children`, `history`,
`assignee`, `labels` (names), `comments` (`[{author, body, created_at}]`, oldest first),
`relations` (`[{type, item, direction}]`, `outgoing` where the item is the source and
`incoming` where it is the target), `activity` (`[{at, actor, event, payload}]`, oldest
first) and `runs` (`[{item, role, session, name, status, started_at, ended_at, summary}]`,
oldest first). `nod task list --json` adds `assignee` and `labels` to every item.

## Agent runs

Each agent session working an item is a run: a role (`backend`, `test`, `review`, `lead` or
any other word), the session id (Claude Code's), an optional name, a status (`running`,
`idle`, `done`, `failed` or `stopped`) and a summary. An item may have several runs, several
of one role too.

```bash
nod run add OSS-412 --role backend --session "$SESSION_ID" --name "OSS-412 backend" --as lead
nod run set "$SESSION_ID" --status done --summary "Kiosk class list built" --as lead
nod run list --item OSS-412 --status running --json
nod run find --session "$SESSION_ID" --json
```

* `run add` starts a run as `running` and stamps `started_at`. A session that already has a
  run reopens it instead: `running` again, `ended_at` cleared, the first start kept, logged
  as a status move (a run still running is left as it is). A session runs one item in one
  role, so `run add` naming another item or role for a known session is refused
* `run set` moves a run to any status: `done`, `failed` and `stopped` stamp `ended_at`,
  `running` and `idle` clear it. `--summary` says what the run did (an empty value clears it)
* `run list` shows the runs oldest first, cut by `--item` and `--status`
* `run find` prints the run of one session with its item and role. A session nod does not
  know, or a repository without nod, exits 1 with nothing on stdout, so a hook can test it
  on every prompt; a database it cannot read exits 2 with the reason on stderr
* Every run write is logged on its item with the `--as` actor (see Activity above).
  `run list --json`, `run find --json` and the `runs` of `task show --json` give runs the
  same shape: `{item, role, session, name, status, started_at, ended_at, summary}`

## Spec

A spec tree, such as `docs/spec`, says what the project should be, and nod's cycles, modules, epics and
items can be made from it. The structure of a spec file is a TOML block between two `+++` lines at its top,
read with Python's `tomllib`; the markdown under the block is prose for people. Four kinds of file are read:

* `areas.md`: `[[area]]` tables with `slug`, `name` and `summary`. Each area becomes a module
* `vision.md`: `[[goal]]` tables with `id`, `title`, `metric` and `target`
* `releases/<slug>.md`: `slug`, `name`, `status` (`upcoming`, `active`, `completed` or `cancelled`),
  `start` and `end` as TOML dates (both may be left out) and `goal` ids. Each release becomes a cycle
* `<area>/<capability>.md`: a capability (`id`, `title`, `area`, `status`, `goal`, `code`, `design` and an
  optional `nod`) with its `[[requirement]]` tables (`id`, `title`, `status`, `release`, `depends`,
  `done_when` and an optional `nod`). A capability becomes an epic and each requirement an item. A
  capability file without a front block is prose waiting for one: a warning, skipped by sync

Other files, such as a README or a glossary, are not read.

```bash
nod spec check docs/spec           # validate the files; exits 1 on errors
nod spec check docs/spec --strict  # a capability file without a front block is an error too
nod spec sync docs/spec            # print the plan and the drift, write nothing
nod spec sync docs/spec --apply    # write them, as the actor spec (--as names another)
```

`nod spec check` validates:

* ids: a capability id is 2 to 16 capital letters and digits, a requirement id is its capability's id, a
  dash and a number, and no id, goals included, is used twice
* references: every area, release, goal and depends exists, a capability file sits in its area's folder,
  and the depends form no loop
* statuses: `proposed`, `planned`, `building`, `shipped` or `retired`; a planned, building or shipped
  requirement names its release; a capability is shipped only when every requirement is shipped or retired
* releases: the slug is the file name, and start is not after end
* adoptions: no two entries adopt the same nod item

An unknown key is a warning. Inside a nod repository check also prints the plan a sync would apply and the
drift it would overwrite, and, as information, the modules no area defines, the open cycles no release
defines and the open items with no spec ref.

How sync makes nod match the spec:

* Releases become cycles and areas modules, matched by slug. The spec owns a cycle's name, status, start and
  end, and a module's name and description (the area's summary); a cycle's description stays nod's
* Capabilities become epics. Requirements become items under their epic, in their release's cycle (the
  `feature-bucket` cycle while proposed, or when retired without a release; sync makes that cycle when it is
  missing), in their capability's area module, with `depends` as `depends_on` edges
* Each item carries its spec id as `spec_ref`, which is how the next sync finds it: a second sync changes
  nothing. `nod task list --spec KIOSK-4` finds the item of a requirement
* `nod = "OSS-144"` adopts an existing item instead of making one; a capability adopts an epic
* A new item's description is its title, a `Spec: <file> <id>` line and a `Done when:` list (one `* ` line
  per entry); an epic gets its title and the Spec line. An adopted item keeps its description, and sync adds
  the Spec line and the Done when list under it only when they are missing
* The spec owns structure and intent: title, cycle, module, parent epic, depends and the Done when list.
  nod owns progress: status once the work starts, branch, assignee, labels, comments and runs. A value the
  spec owns that nod holds otherwise, say a cycle renamed by hand, is drift: check reports it and sync
  overwrites it
* Status: a new item starts where the spec says: backlog when proposed, todo when planned, in progress when
  building, done with no start time when shipped, cancelled when retired. An existing item moves only so:
  proposed moves todo back to backlog, planned moves backlog to todo, and retired cancels an open item but
  never a done one. Building and shipped leave the status alone, and nothing is pulled back from in progress,
  hold or done
* Sync never deletes, not an item, a cycle, a module or a dependency
* Every write on an item is logged in its activity as the actor `spec`, or the one `--as` names; nod keeps no
  activity for cycles and modules
* `--apply` writes under one write lock, all or nothing. An error, such as adopting an item nod lacks or
  depends that would close a loop with a dependency recorded by hand, writes nothing and exits 1

The plan and the drift, one line per change:

```
Plan (4):
  create cycle release-1 "Release 1: First" (active 2026-12-01 → 2026-12-31)
  create item KIOSK-2 "One kiosk per gym" (epic OSS-144, cycle feature-bucket, module gym-desk, backlog)
  adopt OSS-319 as KIOSK-4
  item OSS-319 KIOSK-4 depends on OSS-200 ACCESS-2
Drift, the spec wins on sync (1):
  cycle release-1 name: Renamed by hand → Release 1: First
```

With `--json` both print `{errors, warnings, plan, drift}`; check adds `unmapped` (`modules`, `cycles`,
`items`) and sync adds `applied`. A change is an object with an `action` (`create`, `adopt`, `set`, `status`
or `depends`), a `kind` (`cycle`, `module`, `epic` or `item`), a `ref` (the slug or the spec id), an `item`
(its identifier, null while a dry run only plans to make it) and its details: `fields` for a create; `field`,
`from` and `to` for a set, where a description says instead which sections it `added` and `replaced`; `from`
and `to` for a status; `on` and `target` for a depends.

## Backup and restore

`nod export` writes every table as JSON: one key per table holding its rows as objects, in
the order they were written, plus `schema_version` and `exported_at`. It reads a single
snapshot, so a write an agent commits while the export runs is in the file whole or not at
all. `--out FILE` writes a file instead of stdout and makes its folder when missing.

`nod import FILE` loads an export into a new database, keeping every id. Run it where you
would run `nod init`, instead of it: in a git repository with no nod project yet, or with
`NOD_DB` pointing at a new file. A database that already has a project is refused, so is an
export from a newer nod, and a file that does not load leaves the database as it was. An
export loaded with `nod import` and exported again gives the same tables.

A nightly backup, run from inside the repository by whatever scheduler you use (nod installs
none):

```bash
nod export --out ~/nod-backups/nod-$(date +%F).json
```

In a crontab line, write the `%` as `\%`.

## Operations journal

nod keeps a journal beside the database: `.nod/log/YYYY-MM-DD.jsonl` (the UTC day; with `NOD_DB` it
sits beside that file). One JSON line per event says who ran what, where, and how it ended, so the
nightly export plus the journal account for everything since the last backup.

* Logged: every command that writes (`init`; `task add`, `set`, `comment` and `label`; `relate`;
  `depends`; `run add` and `set`; `module add` and `set`; `cycle add` and `set`; `spec sync --apply`;
  `import` and `export`), every refused or failed command of any kind with its message, and every
  migration of the database with its from and to version
* `nod-mcp` tool calls are logged the same way: every call of a tool that writes, every refused or
  failed call, and the reads with `NOD_LOG_READS=1`
* Reads are not logged, since hooks run `nod run find` on every prompt (a session nod does not know is
  an answer there, not a failure). `NOD_LOG_READS=1` logs them too
* Each line is a single append (`O_APPEND`), so lines from processes writing at once never interleave,
  and nothing rotates. The first write of a day deletes the files older than 90 days. The folder has
  its own `.gitignore`: the journal belongs to this machine, not to the repository
* The journal never breaks a command: when it cannot be written (a full disk, a read only folder) the
  command runs as ever, unlogged
* Every `nod-mcp` write is in it too, refused and failed calls included, with the tool and its arguments as the command (see MCP)
* Every write a `nod serve` page makes is in it, refused and failed ones too, under the actor the pages write as.
  Its `command` is `nod serve`, the action, its target and the fields the page sent, for example
  `["nod", "serve", "reply", "NOD-3", "--message", "Yes"]`, and its `exit` is null: no process ended. The chat
  panel's turns write nothing to nod and are not in it

A line, wrapped here:

```json
{"at": "2026-12-07T12:26:43.464750+00:00", "actor": "lead",
 "command": ["nod", "task", "set", "NOD-1", "--status", "done", "--as", "lead"], "result": "refused",
 "message": "Invalid value: NOD-1 cannot go from todo to done. From todo it can go to: backlog, in_progress, cancelled.",
 "items": ["NOD-1"], "exit": 2, "pid": 80187, "cwd": "/home/me/project", "branch": "feat/kiosk",
 "nod": "0.2.0", "schema": 7}
```

* `at`: when, UTC, ISO 8601
* `actor`: `--as`, else `NOD_ACTOR`, else null (`spec` for `spec sync`, which writes as `spec`)
* `command`: the arguments as given, each cut to 200 characters. For an MCP call: `nod-mcp`, the tool,
  then each argument given a value other than its default as `name=value`, such as
  `["nod-mcp", "work_item_update", "identifier=NOD-1", "status=done"]`
* `result`: `ok`; `refused`, when nod said no (a bad option, an unknown item, a status move that is not
  allowed, spec errors); or `error`, when it failed (a crash, a database it cannot read). `message` says
  why, null when ok
* `items`: the items the command named or touched, a new item's identifier included
* `exit`: the exit code, null for an MCP call. `pid`, `cwd` and `branch` (git; null outside a repository or on a detached head)
  say where it ran, `nod` is the version and `schema` the database's schema version
* `migration` `{"from", "to"}` on a migration's line; `sync` `{"plan", "drift"}` on a
  `spec sync --apply` line, the plan's changes counted by action and the drift counted

```bash
nod log                          # the journal, newest last
nod log --since 2026-12-01       # from that UTC day on
nod log --item NOD-3 --json      # the lines that named or touched NOD-3
nod log --actor lead --failed    # what lead ran that was refused or failed
nod log --limit 20               # the last 20
```

## Views

```bash
nod task list                    # tabular work items
nod module list                  # modules
nod cycle list                   # cycles
nod board                        # kanban grouped by status
nod timeline                     # cycles over time with estimates
nod cycle report sprint-1 --open # printable HTML sprint report (--out path)
nod serve --open                 # live dashboard: in progress now, cycles, items per cycle
nod graph                        # ASCII dependency diagram
```

`board`, `graph` and `task list` cut by area or release with `--module <slug>` and
`--cycle <slug>` (an unknown slug is an error). A filtered graph still names the
prerequisites it does not draw (`needs NOD-7 outside this view`). Items not yet
placed in a module or a cycle are flagged ORPHANED, and `--orphaned` shows only them.

On the board each item's ID takes its module's colour and its title ends with its
cycle's letter (`[A]`, `[B]`, in date order); a legend under the board explains the
colours and letters shown. `nod board --json` names each item's module and cycle.

`nod serve` is optional: a dashboard on localhost that reloads itself as
humans and agents move work. It listens on port 8765, or on a free port when 8765 is
taken (say by another project); `--port` pins one. A bar on top of every page links home, to the inbox
(with the count of items waiting on the owner), to the open cycles and to the items in no cycle, and finds
any item by id or title (`/`).

* `/` shows what is in progress right now, every cycle with its progress and average
  cycle time, the items of the current cycle by status, and the latest recorded moves,
  folded (a folded section stays open once you open it)
* `/cycle/<slug>` opens with the cycle in figures: the share done, a bar of every
  status with a line where today falls in the cycle's dates, and the same bar for each
  module (the printed report shows these too). Under them come the cycle's status,
  dates and description, a filter (every word typed must be on the card; the legend
  chips filter by module) and a kanban board, one column per status with count and
  estimated hours; `/unplanned` is the same for items in no cycle. When the spec tree has
  a release of the cycle's slug, a folded Release scope sits above the filter: the goals
  the release names, with their titles, and every requirement whose release it is, with
  its spec status and the item that carries it
* `/item/<identifier>` shows one item: its status and the moves allowed from it on top,
  then tabs. The address names the tab (`/item/NOD-7#history`), so a tab can be linked:
  * Overview: the facts, the assignee, the labels and the spec ref with its file, and the description
  * Timeline: the item's activity, oldest first, each line under its actor's badge (owner, lead, spec,
    a role or a module name); comments are logged with the write that makes them, so they come in
    with the rest. A reply box closes it: your words go on the item as your comment and the item gets
    the `from-owner` label, which the lead routes at its next tick. On an item labelled `waiting-owner`
    the comment starts with `A (owner): `, the answer the lead looks for after the last question
  * Related: the epic's children and the dependencies
  * History: the status moves with the time each finished stage took
  * Team: who has the item and every agent run on it (see Agent runs above), each with its live status
    and the way to talk to it, then Hand to team
  * Spec, when the item has a spec ref the spec tree defines: its requirement (status, release, depends,
    Done when) or its capability, and the prose of the capability file
* `/inbox` lists every item labelled `waiting-owner`, each with its latest `Q (owner):` comment and a
  reply box, whose reply goes on the item as the answer, `A (owner): `

The pages also act. Drag a card to another column (columns it may not move to dim
while you drag), move the focused card with Shift+Arrow, or use the move buttons on an
item; the same status rules as the CLI apply and a refused move says why. Edit an
item's title, priority, due date, estimate, module, cycle and description in a dialog
(`E` opens it), create items (`N`, or `+` on a board column to start one there), and
change a cycle's status and dates. Every write goes through the same services as the CLI,
as the actor `owner` (`nod serve --as lead` names another; `NOD_ACTOR` works as for any
command), and lands in the journal. The interface is plain files,
`src/nod/cli/static/app.css` and `app.js`, served as they are: no build step and no
dependencies.

**Hand to team.** The Team tab's Hand to team labels the item `from-owner`, with an
optional note that goes on the item as your comment, so the lead picks it up at its next
tick. It never changes the item's status: only the lead does.

**The spec tree.** Item pages link their spec ref to its section and cycle pages show
their release from `docs/spec` at the root of the repository; `--spec-dir` names another.
Without that folder the pages simply show no spec. See Spec above for its files.

**Agent, on by default.** When Claude Code (`claude`) is installed, `nod serve` turns on
the chat panel and the agent runs, and `nod serve --no-agent` turns both off:

* a chat panel on every page (`C` opens it), a proxy to the Claude Code CLI. Each
  message runs the command once in the folder the server runs in; nod adds `-p`, the
  message, `--output-format stream-json` and the session flags (`--session-id` first,
  `--resume` after), so follow ups continue one conversation. The panel shows the
  answers and the tools the agent ran, the board moves as the agent changes things,
  and the item you are looking at is passed along as context. The transcript lives in
  the server's memory: it survives moving between pages, not a restart
* the agent runs in each item's Team tab, with the status `claude agents --json --all`
  gives each session: busy, idle, waiting (and on what), or ended when Claude Code no
  longer lists it. A live run, busy, idle or waiting, offers its `claude attach` command,
  copied with one click: a message would start a copy of a live session. Only an ended
  run offers a message box: the message resumes the session in the background,
  `claude --bg --resume <session> "<message>"`, in the folder it ran in and with
  `NOD_ACTOR` set to its role; the line `Sent to <name>: <message>` goes on the item as
  yours, and the run is reopened. Without Claude Code the runs show nod's own run status
  and offer no message box

The chat command defaults to `claude --allowedTools "Bash(nod:*)"`: the agent may read the
repository and run nod commands, so it can answer questions and move, create and edit
work items, but it cannot edit files or run anything else. To let it do real work, give
your own command with the permissions you want:

```bash
nod serve --chat "claude --permission-mode acceptEdits"
```

`--agent "<command>"` adds a one shot agent to the Team tab: it starts the command with
the item (title, description, plan, and how to report back on the item without touching
its status) as its last argument, and never moves the item's status itself. Its output is
kept in `.nod/agents/` (ignored by git) and shown live in that tab, and while it runs the
item's card, line and status wear a moving dashed border: the status says where the work
stands, this says an agent is at it right now. The agent keeps running if the server
stops. Hand to team replaced it as the way to give the team an item, so it is off unless
given.

Nothing can ask you for a tool permission in the page, so what the agent may do is
exactly what the flags in the command, and your own Claude Code settings, allow.

Safety: the server listens on 127.0.0.1 only, refuses requests addressed to any other
host name, and accepts writes only with a token that is new on every start and present
only in the pages it serves. With `--no-agent` it cannot start any process. Otherwise a
page of this server can make the agent do whatever its command allows, and can resume a
run's session with a message, which is why writes need the token; and anyone who can edit
an item's text shapes the prompt a one shot agent receives, so give that command only the
permissions you would give that text.

The current cycle is the active one, else the one whose dates include today;
`nod serve <slug>` picks it by hand.

The dependency graph renders as a tree of prerequisite arrows with status
glyphs and branch names:

```
OSS-1  StateBadge component  ✓ DONE  ⎇ feat/oss-1-statebadge
OSS-3  Seed categories       ○ TODO
├─► OSS-4  Vault home        ◐ IN_PROGRESS  (depends on this)
└─► OSS-6  Note editor       ○ TODO         (depends on this)
```

Every view accepts `--json` for scripting and agents.

## Agents

`nod-mcp` exposes the same state as MCP tools: work item create/update/list/get,
project info, the board, the timeline, and the dependency graph. Work item
create/update take a `parent` epic (an empty value detaches), list filters by it,
and get returns the item whole, the same as `nod task show --json`: its `children`,
`history`, `assignee`, `labels`, `comments`, `relations`, `activity`, `runs` and
`spec_ref`. Point your MCP client at `nod-mcp` from inside the repository. Each tool
describes what it does, when to use it and its arguments, and the server gives its
client instructions on nod's model (items, epics, modules, cycles, spec refs, runs and
actors) and on which tool to use when.

Modules and cycles are listed, made and changed with `module_list`, `module_create`
and `module_update`, and `cycle_list`, `cycle_create` and `cycle_update`;
`dependency_add` and `relation_add` record dependencies and relations. They keep the
rules of `nod module`, `nod cycle`, `nod depends` and `nod relate`: an empty name, an
unknown slug, a start after the end, a dependency that closes a loop and a relation of
an item to itself are refused, and a dependency or relation recorded already comes back
with `added` false.

* Every write tool takes an `actor`, logged with the change as `--as` is, and
  `NOD_ACTOR` in the server's environment is its default: start the server with
  `NOD_ACTOR=backend` and every write it makes is named. A module or a cycle keeps no
  activity, so the actor of its writes is in the operations journal only
* `work_item_update` takes an `assignee`, as `task set --assignee` does (an empty
  value clears it)
* Every write lands in the operations journal with its actor, and so does a refused
  or failed call (see Operations journal). The `nod serve` pages write as `owner`

## Development

```bash
pip install -e ".[dev]"
pytest
```

The CLI tests shell out to `nod`. The test setup puts the scripts folder of the Python
running pytest first on `PATH`, so they test this checkout even when another `nod`, such
as a pipx install, comes first on yours.

To watch the dashboard move, `python scripts/sandbox.py` builds a throwaway project in
`tmp/sandbox` (modules, three cycles, an epic, dependencies), serves it, opens the
browser and plays a scripted sprint: two agents picking up work, a blocked item, the
cycle rolling over. `--step 1` plays faster, `--seed-only` leaves the moves to you or
to an agent started inside `tmp/sandbox`.

Schema changes ship as append only `MIGRATIONS` in
`src/nod/infrastructure/database.py`, tracked by SQLite's `user_version`, so an
existing `.nod/nod.db` upgrades in place on its next command. An entry is one statement
or a tuple of them; every statement must be safe to run again and change nothing on a
new database, which runs every entry after `create_all`. To rehearse a migration on a copy
of a real database, set `NOD_REHEARSAL_DB` to its path and run
`pytest tests/test_runs_spec_export.py`: the copy goes to `tmp/` and is removed afterwards.

Releases: tag a version (`v0.1.0-rc.1`, then `v0.1.0`) and push it. The
`publish` workflow builds the version from the tag and publishes to PyPI via
trusted publishing. Requires Python 3.13+.
