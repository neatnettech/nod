"""Markup `nod serve` adds to its pages: what loads the interactive layer (static/app.css and
static/app.js), the bar on top of every page, tabs, and the forms the pages offer. Everything a form
sends goes to POST /api, see nod.cli.live."""
import json
from html import escape
from pathlib import Path

from nod.domain.enums import INITIAL_STATUSES, TRANSITIONS, CycleStatus, Priority, WorkItemStatus, WorkItemType

STATIC = Path(__file__).parent / "static"
ASSETS = {"app.css": "text/css", "app.js": "text/javascript"}

# closes every live page: the message area and the script that drives the page
LIVE_SCRIPT = '<div id="toast" role="status" aria-live="polite"></div><script src="/static/app.js" defer></script>'


def head_tags(token: str, chat: bool = False) -> str:
    """What the server puts in <head>: the write token, the status rules for the script, the stylesheet,
    and whether the chat panel is on."""
    rules = {source.value: [s.value for s in WorkItemStatus if s in targets] for source, targets in TRANSITIONS.items()}
    return (
        f'<meta name="nod-token" content="{escape(token)}">'
        f'<meta name="nod-transitions" content="{escape(json.dumps(rules))}">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<link rel="stylesheet" href="/static/app.css">'
        + ('<meta name="nod-chat" content="on">' if chat else "")
    )


def _label(value) -> str:
    return str(value).replace("_", " ")


def _select(name: str, options, current=None) -> str:
    """options: (value, label) pairs, escaped here. app.js draws its own listbox over this select."""
    rows = "".join(
        f'<option value="{escape(str(value))}"{" selected" if value == current else ""}>{escape(str(label))}</option>'
        for value, label in options
    )
    return f'<select name="{name}">{rows}</select>'


def _field(label: str, control: str, wide: bool = False) -> str:
    return f'<label{" class=wide" if wide else ""}>{label}{control}</label>'


def _placement(items, current_id, none_label: str):
    """Select options for a module or a cycle. An item cannot be taken out of one, so 'none' is only
    offered while it is in none."""
    options = [(x.slug, x.name) for x in items]
    current = next((x.slug for x in items if x.id == current_id), "")
    return ([("", none_label)] if not current else []) + options, current


def _modal(dialog_id: str, title: str, action: str, fields: str, submit: str, ref: str = "") -> str:
    target = f' data-id="{escape(ref)}"' if ref else ""
    return (
        f'<dialog id="{dialog_id}" class="modal" aria-labelledby="{dialog_id}-title"><form data-action="{action}"{target}>'
        f'<header><h3 id="{dialog_id}-title">{title}</h3>'
        '<button type="button" class="x" data-close aria-label="Close">×</button></header>'
        f'<div class="fields">{fields}</div>'
        f'<footer><button type="button" data-close>Cancel</button><button class="primary">{submit}</button></footer>'
        "</form></dialog>"
    )


def new_item_form(modules, cycles, cycle=None) -> str:
    """The 'new item' button and its modal. cycle pins the new item to that cycle instead of offering a choice."""
    where = (
        f'<input type="hidden" name="cycle" value="{escape(cycle.slug)}">' if cycle
        else _field("Cycle", _select("cycle", [("", "no cycle")] + [(c.slug, c.name) for c in cycles]))
    )
    fields = (
        _field("Title", '<input name="title" required maxlength="500" autocomplete="off" placeholder="What needs doing?">', wide=True)
        + _field("Type", _select("type", [(t.value, t.value) for t in WorkItemType], WorkItemType.TASK.value))
        + _field("Priority", _select("priority", [(p.value, _label(p.value)) for p in Priority], Priority.MEDIUM.value))
        + _field("Status", _select(
            "status", [(s.value, _label(s.value)) for s in WorkItemStatus if s in INITIAL_STATUSES], WorkItemStatus.TODO.value))
        + _field("Module", _select("module", [("", "no module")] + [(m.slug, m.name) for m in modules]))
        + where
        + _field("Due (UTC day)", '<input type="date" name="due">')
        + _field("Estimate, hours", '<input type="number" name="estimate" min="0" step="0.25" placeholder="0">')
        + _field("Description", '<textarea name="description" rows="3" placeholder="Optional"></textarea>', wide=True)
    )
    title = f"New item in {escape(cycle.name)}" if cycle else "New item"
    return (
        '<button type="button" class="primary" data-open="new-item">+ New item<kbd>N</kbd></button>'
        + _modal("new-item", title, "create", fields, "Create item")
    )


def cycle_form(cycle) -> str:
    fields = (
        _field("Status", _select("status", [(s.value, s.value) for s in CycleStatus], cycle.status.value), wide=True)
        + _field("Start", f'<input type="date" name="start" value="{escape(cycle.start_date or "")}">')
        + _field("End", f'<input type="date" name="end" value="{escape(cycle.end_date or "")}">')
    )
    return (
        '<button type="button" data-open="edit-cycle">Edit cycle</button>'
        + _modal("edit-cycle", f"Edit {escape(cycle.name)}", "cycle", fields, "Save cycle", ref=cycle.slug)
    )


def nav_bar(project, cycles, modules, here: str = "", pin=None, inbox: int = 0) -> str:
    """The bar on top of every live page: home, the inbox, the open cycles, search, a new item and the live badge.
    here: the path whose link is marked; pin: the cycle a new item goes to, else the form offers a choice; inbox:
    how many items wait on the owner."""
    open_ = sorted(
        (c for c in cycles if c.status in (CycleStatus.ACTIVE, CycleStatus.UPCOMING)),
        key=lambda c: (c.start_date or "9999-99-99", c.name),
    )

    def link(href: str, label: str, extra: str = "") -> str:
        return f'<a href="{href}"{extra}{" aria-current=true" if href == here else ""}>{escape(label)}</a>'

    links = "".join(link(f"/cycle/{c.slug}", c.name) for c in open_) + link("/unplanned", "No cycle")
    return (
        '<nav id="nav" aria-label="Pages">'
        + link("/", project.identifier, ' class="home"')
        + link("/inbox", f"Inbox {inbox}" if inbox else "Inbox", ' class="inbox waiting"' if inbox else ' class="inbox"')
        + f'<span class="links">{links}</span>'
        + '<label class="find"><input type="search" id="find" list="find-items" placeholder="Find item" '
        'aria-label="Find an item by id or title" autocomplete="off"><kbd>/</kbd></label><datalist id="find-items"></datalist>'
        + new_item_form(modules, cycles, pin)
        + '<div id="live"><i></i><span>live</span></div></nav>'
    )


def tabs(panels) -> str:
    """A tab strip over its panels. panels: (name, label, note, html), note and html already escaped. The
    first panel shows until app.js picks the one the address names (#history), so a tab can be linked."""
    strip = "".join(
        f'<a href="#{name}" role="tab" id="t-{name}" aria-controls="p-{name}" aria-selected="{"true" if i == 0 else "false"}"'
        f'{" tabindex=-1" if i else ""}>{label}{f"<small>{note}</small>" if note else ""}</a>'
        for i, (name, label, note, _) in enumerate(panels)
    )
    shown = "".join(
        f'<section id="p-{name}" role="tabpanel" aria-labelledby="t-{name}"{" hidden" if i else ""}>{html}</section>'
        for i, (name, _, _, html) in enumerate(panels)
    )
    return f'<div class="tabs" role="tablist">{strip}</div>{shown}'


def item_bar(item, modules, cycles, working: bool = False) -> str:
    """Under an item's title: its status, the moves allowed from it, and Edit with its modal. working
    marks the status while an agent is at the item."""
    ident = escape(item.identifier)
    moves = "".join(
        f'<button type="button" data-id="{ident}" data-move="{s.value}">→ {_label(s.value)}</button>'
        for s in WorkItemStatus if s in TRANSITIONS[item.status]
    )
    module_options, module_now = _placement(modules, item.module_id, "no module")
    cycle_options, cycle_now = _placement(cycles, item.cycle_id, "no cycle")
    estimate = f"{item.estimate:g}" if item.estimate else ""
    fields = (
        _field("Title", f'<input name="title" required maxlength="500" autocomplete="off" value="{escape(item.title)}">', wide=True)
        + _field("Priority", _select("priority", [(p.value, _label(p.value)) for p in Priority], item.priority.value))
        + _field("Due (UTC day)", f'<input type="date" name="due" value="{escape(item.due_date or "")}">')
        + _field("Estimate, hours", f'<input type="number" name="estimate" min="0" step="0.25" value="{estimate}">')
        + _field("Module", _select("module", module_options, module_now))
        + _field("Cycle", _select("cycle", cycle_options, cycle_now))
        + _field("Description", f'<textarea name="description" rows="8">{escape(item.description or "")}</textarea>', wide=True)
    )
    return (
        f'<div class="item-bar"><span class="badge s-{item.status.value}{" at-work" if working else ""}">{_label(item.status.value)}</span>'
        f'<span class="moves">{moves}</span>'
        '<button type="button" data-open="edit-item">Edit<kbd>E</kbd></button></div>'
        + _modal("edit-item", f"Edit {ident}", "update", fields, "Save changes", ref=item.identifier)
    )


def reply_form(item) -> str:
    """The owner's reply on an item: a comment, and the `from-owner` label the lead routes at its next tick."""
    return (
        f'<form class="reply" data-action="reply" data-id="{escape(item.identifier)}"><div class="fields">'
        + _field("Reply", '<textarea name="message" rows="2" required placeholder="Goes on the item as your comment, '
                 'labelled from-owner, for the lead to route at its next tick; on an item waiting on you, as your answer, '
                 'A (owner)."></textarea>', wide=True)
        + '</div><div class="form-foot"><button class="primary">Reply</button></div></form>'
    )


def command(text: str) -> str:
    """A shell command to paste in a terminal, copied with one click."""
    return f'<div class="cmd"><code>{escape(text)}</code><button type="button" data-copy="{escape(text)}">Copy</button></div>'


def _run(item, run: dict, can_resume: bool) -> str:
    """One agent run: who, its live state and nod's, its summary; then the way to talk to it: attach to a live one
    (busy, idle or waiting), send a message to one that has ended."""
    name = run["name"] or run["role"]
    started = run["started_at"].strftime("%Y-%m-%d %H:%M UTC")
    ended = f' · ended {run["ended_at"].strftime("%Y-%m-%d %H:%M UTC")}' if run["ended_at"] else ""
    head = (
        f'<div class="run-head"><b>{escape(name)}</b><span class="badge">{escape(run["role"])}</span>'
        f'<span class="badge live{" alive" if run["alive"] else ""}">{escape(run["state"])}</span>'
        f'<small>nod: {escape(run["status"])} · session {escape(run["session"])} · started {started}{ended}</small></div>'
    )
    summary = f'<p class="prose">{escape(run["summary"])}</p>' if run["summary"] else ""
    if run["alive"]:
        talk = command(run["attach"])
    elif can_resume:
        talk = (
            f'<form data-action="resume" data-id="{escape(item.identifier)}">'
            f'<input type="hidden" name="session" value="{escape(run["session"])}"><div class="fields">'
            + _field(f"Message to {escape(name)}", '<textarea name="message" rows="2" required placeholder="Resumes this '
                     'agent with your message, logged on the item."></textarea>', wide=True)
            + '</div><div class="form-foot"><button class="primary">Send</button></div></form>'
        )
    else:
        talk = ""
    return f'<div class="run">{head}{summary}{talk}</div>'


def team_panel(item, runs, assignee: str | None, can_resume: bool, can_delegate: bool = False, agent: dict | None = None) -> str:
    """The Team tab: who has the item, every agent run on it, and Hand to team.
    runs: the item's runs with their live state (nod.cli.live.run_view); can_resume: a message can resume a run;
    can_delegate and agent: the one shot agent `nod serve --agent` starts, and the latest log of one."""
    ident = escape(item.identifier)
    who = f"<b>{escape(assignee)}</b> has it" if assignee else "Nobody is assigned"
    out = (
        f'<div class="panel"><div class="head">Runs<small>{who} · {len(runs)} run{"" if len(runs) == 1 else "s"}</small></div>'
        f'<div class="body">{"".join(_run(item, r, can_resume) for r in runs) or "<p class=empty>No agent has worked on this item yet</p>"}'
        "</div></div>"
        '<div class="panel"><div class="head">Hand to team<small>labels the item from-owner: the lead picks it up at its '
        f'next tick; the status stays</small></div><div class="body"><form data-action="hand" data-id="{ident}"><div class="fields">'
        + _field("Note for the team", '<textarea name="note" rows="2" placeholder="Optional. Goes on the item as your comment."></textarea>', wide=True)
        + '</div><div class="form-foot"><button class="primary">Hand to team</button></div></form></div></div>'
    )
    running = bool(agent and agent["running"])
    if can_delegate and not running:
        out += (
            f'<div class="panel"><div class="head">One shot agent<small>nod serve --agent</small></div><div class="body">'
            f'<form data-action="delegate" data-id="{ident}"><div class="fields">'
            + _field("Extra instructions for the agent",
                     '<textarea name="note" rows="2" placeholder="Optional. The item itself is always sent."></textarea>', wide=True)
            + '</div><div class="form-foot"><button>Start an agent</button></div></form></div></div>'
        )
    if agent:
        out += (
            f'<div class="panel"><div class="head">Agent log<small>{"running" if running else "finished"} · '
            f'<a href="/agent/{ident}">{escape(agent["name"])}</a></small></div>'
            f'<div class="body"><pre class="log">{escape(agent["log"]) or "No output yet"}</pre></div></div>'
        )
    return out
