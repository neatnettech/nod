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

## Install

```bash
# released version from PyPI (both nod and nod-mcp on PATH)
pipx install nod-cli

# bleeding edge, straight from main
pipx install git+https://github.com/neatnettech/nod.git
```

After a PyPI release, update with `pipx upgrade nod-cli`. For git installs,
run `pipx reinstall nod-cli` to pick up new commits.

## Quick start

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

mkdir demo && cd demo
git init
nod init
```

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
  `task add`, `task set`, `task comment`, `task label`, `relate` and `depends`. The name is
  a member of the project, added on first use and matched exactly after that. Without
  `--as` the change has no actor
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
    `started_at`, `completed_at`, `plan`, `memory`, `parent` and `assignee`, each
    `{"from", "to"}` with module and cycle by slug, parent by identifier and assignee by
    name. A field set to the value it had logs nothing, and `started_at` and `completed_at`
    are logged only when given by hand: the stamps a move sets belong to its `status` event
  * `append` `{"text"}` for text added with `--append`
  * `comment` `{"body"}`
  * `label_added` and `label_removed` `{"label"}`
  * `relation_added` `{"type", "item"}`, on the item the relation starts from, for `relate`
    and `depends` alike

`nod task show --json` returns the item's fields with `parent`, `children`, `history`,
`assignee`, `labels` (names), `comments` (`[{author, body, created_at}]`, oldest first),
`relations` (`[{type, item, direction}]`, `outgoing` where the item is the source and
`incoming` where it is the target) and `activity` (`[{at, actor, event, payload}]`, oldest
first). `nod task list --json` adds `assignee` and `labels` to every item.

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
taken (say by another project); `--port` pins one. A bar on top of every page links home, to the open
cycles and to the items in no cycle, and finds any item by id or title (`/`).

* `/` shows what is in progress right now, every cycle with its progress and average
  cycle time, the items of the current cycle by status, and the latest recorded moves,
  folded (a folded section stays open once you open it)
* `/cycle/<slug>` opens with the cycle in figures: the share done, a bar of every
  status with a line where today falls in the cycle's dates, and the same bar for each
  module (the printed report shows these too). Under them come the cycle's status,
  dates and description, a filter (every word typed must be on the card; the legend
  chips filter by module) and a kanban board, one column per status with count and
  estimated hours; `/unplanned` is the same for items in no cycle
* `/item/<identifier>` shows one item: its status and the moves allowed from it on top,
  then tabs for the facts and description, the epic's children and the dependencies,
  the status history with the time each finished stage took, and the agent. The
  address names the tab (`/item/NOD-7#history`), so a tab can be linked

The pages also act. Drag a card to another column (columns it may not move to dim
while you drag), move the focused card with Shift+Arrow, or use the move buttons on an
item; the same status rules as the CLI apply and a refused move says why. Edit an
item's title, priority, due date, estimate, module, cycle and description in a dialog
(`E` opens it), create items (`N`, or `+` on a board column to start one there), and
change a cycle's status and dates. The interface is plain files,
`src/nod/cli/static/app.css` and `app.js`, served as they are: no build step and no
dependencies.

**Agent, on by default.** When Claude Code (`claude`) is installed, `nod serve` turns on
two things, and `nod serve --no-agent` turns both off:

* a chat panel on every page (`C` opens it), a proxy to the Claude Code CLI. Each
  message runs the command once in the folder the server runs in; nod adds `-p`, the
  message, `--output-format stream-json` and the session flags (`--session-id` first,
  `--resume` after), so follow ups continue one conversation. The panel shows the
  answers and the tools the agent ran, the board moves as the agent changes things,
  and the item you are looking at is passed along as context. The transcript lives in
  the server's memory: it survives moving between pages, not a restart
* a "Delegate to agent" button in every item's Agent tab. It moves the item to
  `in_progress` and starts the command with the item (title, description, plan, how to
  report back through nod) as its last argument. Its output is kept in `.nod/agents/`
  (ignored by git) and shown live in that tab. While it runs, the item's card, line and
  status wear a moving dashed border: in progress is a status, this says an agent is at it
  right now. The agent keeps running if the server stops

The default command is `claude --allowedTools "Bash(nod:*)"`: the agent may read the
repository and run nod commands, so it can answer questions and move, create and edit
work items, but it cannot edit files or run anything else. To let it do real work, give
your own command with the permissions you want, for chat and for delegating separately:

```bash
nod serve --chat "claude --permission-mode acceptEdits" --agent "claude --permission-mode acceptEdits -p"
```

Nothing can ask you for a tool permission in the page, so what the agent may do is
exactly what the flags in the command, and your own Claude Code settings, allow.

Safety: the server listens on 127.0.0.1 only, refuses requests addressed to any other
host name, and accepts writes only with a token that is new on every start and present
only in the pages it serves. With `--no-agent` it cannot start any process. Otherwise a
page of this server can make the agent do whatever its command allows, which is why
writes need the token; and anyone who can edit an item's text shapes the prompt a
delegated agent receives, so give that command only the permissions you would give
that text.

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

`nod-mcp` exposes the same state as MCP tools: work item create/update/list,
project info, the board, the timeline, and the dependency graph. Work item
create/update take a `parent` epic (an empty value detaches), list filters by it,
and get returns the item's `children`. Point your
MCP client at `nod-mcp` from inside the repository. Writes made through MCP or the
`nod serve` pages are logged without an actor; `--as` on the CLI names one.

## Development

```bash
pip install -e ".[dev]"
pytest
```

To watch the dashboard move, `python scripts/sandbox.py` builds a throwaway project in
`tmp/sandbox` (modules, three cycles, an epic, dependencies), serves it, opens the
browser and plays a scripted sprint: two agents picking up work, a blocked item, the
cycle rolling over. `--step 1` plays faster, `--seed-only` leaves the moves to you or
to an agent started inside `tmp/sandbox`.

Schema changes ship as append only `MIGRATIONS` in
`src/nod/infrastructure/database.py`, tracked by SQLite's `user_version`, so an
existing `.nod/nod.db` upgrades in place on its next command.

Releases: tag a version (`v0.1.0-rc.1`, then `v0.1.0`) and push it. The
`publish` workflow builds the version from the tag and publishes to PyPI via
trusted publishing. Requires Python 3.13+.
