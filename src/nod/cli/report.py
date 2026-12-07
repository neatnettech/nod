"""Self contained, printable HTML sprint report for one cycle: its figures, then cuttable task cards."""
from datetime import date, timedelta, timezone
from html import escape
from urllib.parse import quote

from nod.application.services import is_overdue, stage_seconds, today
from nod.cli.live_ui import LIVE_SCRIPT, cycle_form, item_bar, nav_bar, reply_form, tabs, team_panel
from nod.domain.enums import INITIAL_STATUSES, Priority, WorkItemStatus

PRIORITY_ORDER = list(Priority)
STATUS_ORDER = list(WorkItemStatus)
# the stages a chart shows, in the order work finishes, so a bar fills from the left like progress
STAGES = (WorkItemStatus.DONE, WorkItemStatus.IN_PROGRESS, WorkItemStatus.HOLD, WorkItemStatus.TODO, WorkItemStatus.BACKLOG)
# sticky note pastels, one per module
NOTE_COLOURS = ("#fbe38a", "#f9c5c0", "#bfe0f2", "#cbe8b5", "#fcd1a4", "#ddd0f0")

CSS = """
:root { --paper: #fff; --ink: #111; --accent: #f0cf5a; --accent-soft: #fdf3d0; --muted: #8a8a85; }
* { box-sizing: border-box; }
body { margin: 0; background: var(--paper); color: var(--ink);
  font: 13px/1.45 "JetBrains Mono", "IBM Plex Mono", ui-monospace, Menlo, monospace; }
.page { max-width: 1180px; margin: 32px auto; padding: 40px 48px; border: 1.5px solid var(--ink); }
h1 { font-size: 28px; margin: 0; text-transform: uppercase; letter-spacing: .02em; }
.chip { display: inline-block; background: var(--accent); padding: 2px 8px; font-weight: 700; }
.meta { color: var(--muted); margin-top: 8px; }
.meta .chip { color: var(--ink); margin-right: 8px; }
h2 { display: inline-flex; gap: 12px; align-items: center; font-size: 18px; text-transform: uppercase;
  margin: 40px 0 20px; padding-bottom: 6px; border-bottom: 2.5px solid var(--ink); }
h2 .chip { font-size: 12px; }
.panel { border: 1.5px solid var(--ink); background: #fff; }
.panel > .head { border-bottom: 1.5px solid var(--ink); padding: 6px 12px; font-weight: 700; text-transform: uppercase; }
.panel > .head small { font-weight: 400; color: var(--muted); text-transform: none; margin-left: 6px; }
.panel > .body { padding: 14px 12px; }
.track { height: 18px; border: 1px solid var(--muted); background: #fff; }
.fill { height: 100%; background: var(--muted); }
.fill.on { background: var(--ink); }
/* a cycle in figures. Every bar uses one colour per stage: done is ink, the work in hand the accent,
   hold the accent struck through, what waits grey */
.summary { display: grid; grid-template-columns: minmax(0, 1.2fr) minmax(0, 1fr); gap: 16px; }
h1 + .summary { margin-top: 24px; }
.hero { display: flex; align-items: baseline; gap: 10px; font-weight: 700; text-transform: uppercase; }
.hero b { font-size: 48px; line-height: 1; }
.figures { color: var(--muted); margin: 8px 0 26px; }
.lane { position: relative; }
.split { display: flex; gap: 2px; height: 28px; }
.split > i, .key i { background: var(--c); }
.st-done { --c: var(--ink); }
.st-in_progress { --c: var(--accent); }
.st-hold { --c: repeating-linear-gradient(135deg, var(--ink) 0 1.5px, var(--accent) 1.5px 6px); }
.st-todo { --c: var(--muted); }
.st-backlog { --c: #d3d2cb; }
.key { display: flex; flex-wrap: wrap; gap: 6px 16px; margin-top: 12px; font-size: 11px; text-transform: uppercase; }
.key span { display: inline-flex; align-items: center; gap: 6px; }
.key i { width: 12px; height: 12px; }
/* today in the cycle's dates: done reaching past the line is ahead of the calendar */
.today { position: absolute; top: -18px; bottom: -4px; width: 2px; margin-left: -1px; background: var(--ink); box-shadow: 0 0 0 1.5px #fff; }
.today::after { content: "today"; position: absolute; top: -3px; left: 6px; font-size: 10px; font-weight: 700; text-transform: uppercase; }
.today.late::after { left: auto; right: 6px; }
.pace { margin: -16px 0 22px; font-weight: 700; text-transform: uppercase; font-size: 11px; }
.pace-behind { background: var(--ink); color: var(--accent); padding: 0 4px; }
.pace-ahead { background: var(--accent); padding: 0 4px; }
.burndown { grid-column: 1 / -1; }
.burn { display: block; width: 100%; max-height: 240px; font: 10px ui-monospace, Menlo, monospace; fill: var(--muted); }
.burn line, .burn polyline { fill: none; vector-effect: non-scaling-stroke; }
.b-axis { stroke: var(--muted); }
.b-ideal { stroke: var(--muted); stroke-dasharray: 4 4; }
.b-today { stroke: var(--ink); stroke-dasharray: 2 3; }
.b-actual { stroke: var(--ink); stroke-width: 2.5; }
.mod { display: grid; grid-template-columns: 130px minmax(0, 1fr) auto; gap: 14px; align-items: center; margin: 10px 0; }
.mod .split { height: 16px; }
.mod .fig { min-width: 72px; text-align: right; }
.label { border: 1.5px solid var(--ink); padding: 6px 4px; text-align: center; font-weight: 700; text-transform: uppercase; font-size: 11px;
  overflow-wrap: anywhere; }
.legend { margin: -6px 0 16px; font-size: 11px; text-transform: uppercase; }
.legend span { display: inline-block; width: 12px; height: 12px; border: 1.5px solid var(--ink); vertical-align: -2px; margin: 0 6px 0 14px; }
.legend span:first-child { margin-left: 0; }
.board { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 16px; }
/* flat, square cards with gaps between them, so a printed sheet cuts cleanly */
.note { border: 1.5px solid var(--ink); padding: 12px 14px 11px; min-height: 190px;
  display: flex; flex-direction: column; gap: 9px; break-inside: avoid; }
.note .id { font-weight: 700; font-size: 13px; align-items: center; display: flex; justify-content: space-between; }
.note .t { font-size: 15px; line-height: 1.4; flex: 1; overflow-wrap: anywhere; }
.note .foot { font-size: 11px; display: flex; flex-wrap: wrap; align-items: center; gap: 4px 5px; text-transform: uppercase; }
.badge { border: 1.5px solid var(--ink); background: #fff; padding: 0 5px; font-weight: 700; font-size: 10.5px; line-height: 17px; }
.badge.type { background: transparent; }
.badge.p-urgent { background: var(--ink); color: var(--accent); border-color: var(--ink); }
.badge.p-high { background: var(--ink); color: #fff; }
.badge.p-low { color: var(--muted); border-color: var(--muted); }
.pill { border: 1.5px solid var(--ink); border-radius: 999px; background: #fff; padding: 0 9px; font-size: 10.5px; line-height: 17px;
  text-transform: none; max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.info { opacity: .75; }
.badge.s-in_progress { background: var(--accent); }
.badge.s-done { border-style: dashed; }
.note.cancelled .t { text-decoration: line-through; }
.overdue { background: var(--ink); color: var(--accent); padding: 0 4px; font-weight: 700; }
.dim { color: var(--muted); }
.empty { color: var(--muted); text-transform: uppercase; }
a { color: inherit; }
/* a whole card or line is the link to its item page */
.note, .line { position: relative; }
.item-link { text-decoration: none; }
.item-link::after { content: ""; position: absolute; inset: 0; }
.note:has(.item-link):hover, .line:has(.item-link):hover { outline: 2.5px solid var(--ink); outline-offset: 1px; cursor: pointer; }
.facts { display: grid; grid-template-columns: 130px 1fr; gap: 8px 14px; align-items: baseline; }
.facts dt { color: var(--muted); text-transform: uppercase; font-size: 11px; }
.facts dd { margin: 0; overflow-wrap: anywhere; position: relative; }  /* keeps a stretched item link inside its row */
.prose { white-space: pre-wrap; overflow-wrap: anywhere; font-size: 14px; line-height: 1.55; }
.two { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1.6fr); gap: 16px; align-items: start; }
.crumbs { margin-bottom: 14px; text-transform: uppercase; font-size: 11px; }
.cycle { display: grid; grid-template-columns: minmax(160px, 1.4fr) 90px 190px 1fr 220px; gap: 14px; align-items: center;
  padding: 8px 12px; border: 1.5px solid var(--ink); margin-top: -1.5px; }
.cycle.on { background: var(--accent-soft); }
.cycle .name { font-weight: 700; text-transform: uppercase; overflow-wrap: anywhere; }
.cols { display: grid; gap: 12px; align-items: start; }
.head.on { background: var(--accent); }
/* kanban: one fixed column per status, so a card always has somewhere to move to */
.page:has(.kanban) { max-width: 1500px; }
.kanban { display: grid; gap: 12px; align-items: stretch; }
.col { display: flex; flex-direction: column; }
.col > .body { display: flex; flex-direction: column; gap: 8px; padding: 8px; min-height: 96px; background: #f6f5f0; flex: 1; }
.kanban .note { min-height: 0; padding: 9px 10px 8px; gap: 6px; }
.kanban .note .t { font-size: 13px; line-height: 1.35; }
.kanban .note .id .badge { display: none; }  /* the column already says it */
.line { padding: 5px 0; border-top: 1px solid #ddd; overflow-wrap: anywhere; }
.line:first-child { border-top: none; padding-top: 0; }
.line .badge, .line .pill { display: inline-block; vertical-align: middle; margin-left: 4px; }
footer { margin-top: 40px; color: var(--muted); font-size: 11px; text-transform: uppercase; }
/* live dashboard only: moves between renders, what just changed, connection state */
::view-transition-group(*) { animation-duration: .5s; animation-timing-function: cubic-bezier(.2, .8, .2, 1); }
.changed { animation: flash 2.4s ease-out; }
@keyframes flash { 0%, 35% { box-shadow: 0 0 0 4px var(--ink), 0 0 0 9px var(--accent); } 100% { box-shadow: 0 0 0 0 transparent; } }
@keyframes pulse { 50% { opacity: .2; } }
.note .badge.s-in_progress::before, #live i { content: ""; display: inline-block; width: 7px; height: 7px; border-radius: 50%;
  background: var(--ink); margin-right: 5px; animation: pulse 1.4s ease-in-out infinite; }
#live { position: fixed; top: 12px; right: 16px; z-index: 2; border: 1.5px solid var(--ink); background: var(--accent);
  padding: 2px 9px; font-weight: 700; font-size: 11px; text-transform: uppercase; }
#live.off { background: var(--ink); color: #fff; }
#live.off i { background: #fff; animation: none; }
#feed a { display: block; padding: 5px 0; border-top: 1px solid #ddd; text-decoration: none; overflow-wrap: anywhere; }
#feed a:first-child { border-top: none; padding-top: 0; font-weight: 700; }
#feed a:hover { background: var(--accent-soft); }
@media (prefers-reduced-motion: reduce) {
  *, ::view-transition-group(*), ::view-transition-old(*), ::view-transition-new(*) { animation: none !important; }
}
@page { size: A4 landscape; margin: 12mm; }
@media print {
  * { print-color-adjust: exact; -webkit-print-color-adjust: exact; }
  .page { margin: 0; border: none; padding: 0; max-width: none; }
  #live { display: none; }
}
"""


def _hours(value: float) -> str:
    return f"{round(value, 1):g}h"


def _stage_text(status, part) -> str:
    """One stage of a group in words: its name, how many items, their estimate."""
    hours = sum(x.estimate or 0 for x in part)
    return f"{status.value.replace('_', ' ')} {len(part)}{f' · {_hours(hours)}' if hours else ''}"


def _split(group, measure, length: float = 100, vt: str = "") -> str:
    """A stacked bar of a group of items, one block per stage, as long as its share by measure. length is
    the bar's share of its lane, so the bars of several groups compare; vt names the blocks on the live
    page, so they slide when an item moves."""
    blocks, said = [], []
    for status in STAGES:
        part = [x for x in group if x.status == status]
        if not part:
            continue
        text = _stage_text(status, part)
        said.append(text)
        if amount := sum(measure(x) for x in part):
            name = f";view-transition-name:{vt}{status.value}" if vt else ""
            blocks.append(f'<i class="st-{status.value}" style="flex:{amount:g}{name}" title="{text}"></i>')
    return f'<div class="split" role="img" aria-label="{", ".join(said)}" style="width:{length:.1f}%">{"".join(blocks)}</div>'


def _calendar(cycle) -> tuple[str, float | None]:
    """Where today falls in a cycle's dates, in words, and while the cycle runs the share of it gone by at
    the end of today. Nothing for a cycle without both dates."""
    try:
        start, end = date.fromisoformat(cycle.start_date or ""), date.fromisoformat(cycle.end_date or "")
    except ValueError:
        return "", None
    days, day = (end - start).days + 1, (date.fromisoformat(today()) - start).days + 1
    if day < 1:
        return f"starts in {1 - day} day{'s' if day < 0 else ''}", None
    if day > days:
        return f"ended {day - days} day{'s' if day - days > 1 else ''} ago", None
    left = days - day
    return f"day {day} of {days} · {left or 'no'} day{'' if left == 1 else 's'} left", 100 * day / days


def _pace(done: int, at: float) -> str:
    """Done against the share of the cycle gone by: ahead, behind or on track, within 5 points."""
    gap = round(done - at)
    if abs(gap) <= 5:
        return f"{done}% done vs {at:.0f}% of time · on track"
    word = "ahead" if gap > 0 else "behind"
    return f'{done}% done vs {at:.0f}% of time · <span class="pace-{word}">{word} {abs(gap)} pts</span>'


def _burndown(cycle, counted, measure) -> str:
    """What is left to do at the end of each day of the cycle so far, against the straight line from
    everything at the start to nothing at the end. Empty for a cycle without both dates or not started."""
    try:
        start, end = date.fromisoformat(cycle.start_date or ""), date.fromisoformat(cycle.end_date or "")
    except ValueError:
        return ""
    now = date.fromisoformat(today())
    if now < start or end < start:
        return ""
    # ponytail: today's scope back cast over every day, items added or dropped mid cycle are not replayed;
    # replay services.history() with created_at if scope change has to show
    total = sum(measure(x) for x in counted) or 1
    finished = [(x.completed_at.astimezone(timezone.utc).date(), measure(x)) for x in counted
                if x.status == WorkItemStatus.DONE and x.completed_at]
    days = (end - start).days + 1  # x runs from the start of the first day to the end of the last
    w, h, left, top, bottom = 640, 180, 44, 12, 24
    span_x, span_y = w - left - 8, h - top - bottom

    def xy(day: int, remaining: float) -> str:
        return f"{left + span_x * day / days:.1f},{top + span_y * (1 - remaining / total):.1f}"

    last = min(now, end)
    points = xy(0, total) + " " + " ".join(
        xy(d + 1, total - sum(m for when, m in finished if when <= start + timedelta(days=d)))
        for d in range((last - start).days + 1)
    )
    unit = "h" if any(x.estimate for x in counted) else " items"
    remaining_now = total - sum(m for when, m in finished if when <= last)
    label = f"Burndown: {remaining_now:g}{unit} of {total:g}{unit} left on {last.isoformat()}"
    today_x = left + span_x * ((now - start).days + 1) / days
    marker = f'<line class="b-today" x1="{today_x:.1f}" y1="{top}" x2="{today_x:.1f}" y2="{top + span_y}"/>' if now <= end else ""
    svg = (
        f'<svg class="burn" viewBox="0 0 {w} {h}" role="img" aria-label="{label}">'
        f'<line class="b-axis" x1="{left}" y1="{top}" x2="{left}" y2="{top + span_y}"/>'
        f'<line class="b-axis" x1="{left}" y1="{top + span_y}" x2="{w - 8}" y2="{top + span_y}"/>'
        f'<line class="b-ideal" x1="{left}" y1="{top}" x2="{w - 8}" y2="{top + span_y}"/>{marker}'
        f'<polyline class="b-actual" points="{points}"/>'
        f'<text x="{left - 6}" y="{top + 4}" text-anchor="end">{total:g}</text>'
        f'<text x="{left - 6}" y="{top + span_y}" text-anchor="end">0</text>'
        f'<text x="{left}" y="{h - 6}">{start.isoformat()}</text>'
        f'<text x="{w - 8}" y="{h - 6}" text-anchor="end">{end.isoformat()}</text></svg>'
    )
    return (
        f'<div class="panel burndown"><div class="head">Burndown<small>{"hours" if unit == "h" else "items"} left · '
        f'dashed is the ideal line</small></div><div class="body">{svg}</div></div>'
    )


def _summary(cycle, items, module_name: dict, colour: dict, live: bool = False) -> str:
    """The cycle in figures: the share done over a bar of every stage, with today's place in the cycle's
    dates, then the same bar for each module, longest first on one scale. Measured by estimate when there
    are estimates, else by item count, as _pct is. Empty when nothing but cancelled items."""
    counted = [x for x in items if x.status != WorkItemStatus.CANCELLED]
    if not counted:
        return ""
    total_h = sum(x.estimate or 0 for x in counted)

    def measure(x):
        return (x.estimate or 0) if total_h else 1

    done = [x for x in counted if x.status == WorkItemStatus.DONE]
    figures = [f"{len(done)} of {len(counted)} items done"]
    if total_h:
        figures.append(f"{_hours(sum(x.estimate or 0 for x in done))} of {_hours(total_h)}")
    if cancelled := len(items) - len(counted):
        figures.append(f"{cancelled} cancelled")
    when, at = _calendar(cycle)
    figures += [when] if when else []
    pace = f'<div class="pace">{_pace(_pct(items), at)}</div>' if at is not None else ""
    marker = (
        f'<span class="today{" late" if at > 50 else ""}" style="left:{at:.1f}%" title="Today, {when}"></span>'
    ) if at is not None else ""
    key = "".join(
        f'<span><i class="st-{s.value}"></i>{_stage_text(s, part)}</span>'
        for s in STAGES if (part := [x for x in counted if x.status == s])
    )
    progress = (
        f'<div class="panel"><div class="head">Progress<small>{"by estimate" if total_h else "by item count"}</small></div>'
        f'<div class="body"><div class="hero"><b>{_pct(items)}%</b>complete</div><div class="figures">{" · ".join(figures)}</div>{pace}'
        f'<div class="lane">{_split(counted, measure, vt="g" if live else "")}{marker}</div><div class="key">{key}</div></div></div>'
    )

    groups = {}
    for x in counted:
        groups.setdefault(x.module_id, []).append(x)
    size = {mid: sum(measure(x) for x in group) for mid, group in groups.items()}
    longest = max(size.values()) or 1
    rows = []
    for mid, group in sorted(groups.items(), key=lambda kv: -size[kv[0]]):
        hours = sum(x.estimate or 0 for x in group)
        finished = sum(1 for x in group if x.status == WorkItemStatus.DONE)
        rows.append(
            f'<div class="mod"><span class="label" style="background:{colour[mid]}">{escape(module_name.get(mid, "no module"))}</span>'
            f'<div class="lane">{_split(group, measure, 100 * size[mid] / longest, f"m{mid}".replace("-", "") if live else "")}</div>'
            f'<span class="fig">{finished}/{len(group)}{f" · {_hours(hours)}" if hours else ""}</span></div>'
        )
    modules = (
        '<div class="panel"><div class="head">Modules<small>done of items · estimate</small></div>'
        f'<div class="body">{"".join(rows)}</div></div>'
    )
    return f'<div class="summary">{progress}{modules}{_burndown(cycle, counted, measure)}</div>'


def _pct(items) -> int:
    """Share done, by estimate when there are estimates, else by item count. Cancelled items do not count."""
    live = [x for x in items if x.status != WorkItemStatus.CANCELLED]
    done = [x for x in live if x.status == WorkItemStatus.DONE]
    total_h = sum(x.estimate or 0 for x in live)
    done_h = sum(x.estimate or 0 for x in done)
    return round(100 * (done_h / total_h if total_h else len(done) / len(live) if live else 0))


def _span(seconds: float) -> str:
    """A duration at the coarsest unit that still says something: 40s, 25m, 3.5h, 2.1d."""
    for size, unit in ((86400, "d"), (3600, "h"), (60, "m")):
        if seconds >= size:
            return f"{round(seconds / size, 1):g}{unit}"
    return f"{round(seconds)}s"


def _cycle_time(items, worked=None) -> str:
    """Average time from first start to completion, over the items that recorded both; empty when none did.
    worked (seconds in progress by identifier, from the status history) adds the average without hold time."""
    done = [x for x in items if x.started_at and x.completed_at and x.completed_at >= x.started_at]
    if not done:
        return ""
    spans = [(x.completed_at - x.started_at).total_seconds() for x in done]
    text = f"avg {_span(sum(spans) / len(spans))} over {len(spans)}"
    active = [worked[x.identifier] for x in done if x.identifier in (worked or {})]
    # under a minute says nothing, and is what a backdated item shows: its history was not rewritten
    average = sum(active) / len(active) if active else 0
    return text + (f", worked {_span(average)}" if average >= 60 else "")


def event_detail(payload: dict) -> str:
    """One activity payload in words: its values, then from → to for a change (a run's session first)."""
    rest = ", ".join(str(v) for k, v in payload.items() if k not in ("from", "to") and v is not None)
    if "to" not in payload:
        return rest
    change = " → ".join("" if v is None else str(v) for v in (payload.get("from"), payload["to"]))
    return f"{rest}: {change}" if rest else change


def _move_text(change) -> str:
    return f"{change.from_status or 'new'} → {change.to_status}".replace("_", " ")


def _when(moment) -> str:
    """A UTC timestamp, labelled as such; the day is named only when it is not today."""
    utc = moment.astimezone(timezone.utc)
    return utc.strftime("%H:%M UTC" if utc.date().isoformat() == today() else "%Y-%m-%d %H:%M UTC")


def _note(x, colour: str, cycle_name: str | None = None, vt: str = "", agent: bool = False, drag: bool = False,
          module: str = "") -> str:
    """vt: prefix for a view-transition-name, unique per place an item shows on one page; empty for print.
    module: the module's name, for the board filter to match."""
    foot = [f'<span class="badge type">{x.type.value}</span>']
    if x.priority != Priority.NO_PRIORITY:
        foot.append(f'<span class="badge p-{x.priority.value}">{x.priority.value}</span>')
    if x.estimate:
        foot.append(f'<span class="info">{_hours(x.estimate)}</span>')
    if x.due_date:
        due = f"due {escape(x.due_date)}"
        foot.append(f'<span class="overdue">{due}</span>' if is_overdue(x) else f'<span class="info">{due}</span>')
    if cycle_name:
        foot.append(f'<span class="info">{escape(cycle_name)}</span>')
    # a fixed start time, not a running clock: the page only changes when the work does
    if x.started_at and x.status == WorkItemStatus.IN_PROGRESS:
        foot.append(f'<span class="info">since {_when(x.started_at)}</span>')
    if agent:
        foot.append('<span class="badge s-in_progress">agent</span>')
    if x.plan_path:
        foot.append(f'<span class="badge" title="{escape(x.plan_path)}">plan</span>')
    if x.branch_name:
        foot.append(f'<span class="pill" title="{escape(x.branch_name)}">⎇ {escape(x.branch_name)}</span>')
    attrs = f'data-module="{escape(module)}" ' if module else ""
    return (
        f'<div class="note {x.status.value}{" at-work" if agent else ""}" data-id="{escape(x.identifier)}" data-status="{x.status.value}" '
        f'{"draggable=true " if drag else ""}{attrs}'
        f'style="background:{colour}{f";view-transition-name:{vt}{x.sequence_id}" if vt else ""}">'
        f'<div class="id"><span>{escape(x.identifier)}</span>'
        f'<span class="badge s-{x.status.value}">{x.status.value.replace("_", " ")}</span></div>'
        f'<div class="t">{_link(x, escape(x.title)) if vt else escape(x.title)}</div>'
        f'<div class="foot">{"".join(foot)}</div></div>'
    )


def _link(x, label: str) -> str:
    # not draggable itself, so a drag that starts on the link picks up the card under it
    return f'<a class="item-link" draggable="false" href="/item/{quote(x.identifier, safe="")}">{label}</a>'


def _line(x, vt: str = "", status: bool = False, working: bool = False) -> str:
    """One linked item on one line. status adds its badge, for lists that mix statuses; working marks an
    item an agent is at right now."""
    extra = ""
    if status:
        extra += f'<span class="badge s-{x.status.value}">{x.status.value.replace("_", " ")}</span>'
    if x.priority in (Priority.URGENT, Priority.HIGH):
        extra += f'<span class="badge p-{x.priority.value}">{x.priority.value}</span>'
    if is_overdue(x):
        extra += f'<span class="overdue">due {escape(x.due_date)}</span>'
    if x.branch_name and x.status == WorkItemStatus.IN_PROGRESS:
        extra += f'<span class="pill">⎇ {escape(x.branch_name)}</span>'
    name = f' style="view-transition-name:{vt}{x.sequence_id}"' if vt else ""
    return (
        f'<div class="line{" at-work" if working else ""}" data-id="{escape(x.identifier)}" data-status="{x.status.value}"{name}>'
        f"{_link(x, f'<b>{escape(x.identifier)}</b> {escape(x.title)}')}{extra}</div>"
    )


def _board_statuses(items) -> list:
    """The columns of a board: every stage, empty or not, and cancelled only when something is."""
    cancelled = any(x.status == WorkItemStatus.CANCELLED for x in items)
    return [s for s in STATUS_ORDER if s != WorkItemStatus.CANCELLED or cancelled]


def _in_status(items, status) -> list:
    return sorted((x for x in items if x.status == status), key=lambda x: (PRIORITY_ORDER.index(x.priority), x.sequence_id))


def _kanban(items, colour: dict, running=(), module_name=None) -> str:
    """A kanban board of cards: one column per status with its item count and estimated hours, and a +
    on the columns a new item may start in. Cards can be dragged to another column; running names the
    items an agent is working on; module_name (module id to name) is what the board filter matches."""
    statuses = _board_statuses(items)
    cols = []
    for status in statuses:
        group = _in_status(items, status)
        hours = sum(x.estimate or 0 for x in group)
        on = " on" if status == WorkItemStatus.IN_PROGRESS else ""
        label = status.value.replace("_", " ")
        add = (
            f'<button type="button" class="add" data-open="new-item" data-new-status="{status.value}" '
            f'aria-label="New item in {label}" title="New item in {label}">+</button>'
        ) if status in INITIAL_STATUSES else ""
        notes = "".join(
            _note(x, colour[x.module_id], vt="b", drag=True, agent=x.identifier in running,
                  module=(module_name or {}).get(x.module_id, "no module"))
            for x in group
        )
        cols.append(
            f'<div class="panel col" data-status="{status.value}"><div class="head{on}">{label}'
            f'<small>{len(group)}{f" · {_hours(hours)}" if hours else ""}</small>{add}</div>'
            f'<div class="body">{notes}</div></div>'
        )
    return f'<div class="kanban" style="--n:{len(statuses)}">{"".join(cols)}</div>'


def _columns(items, running=()) -> str:
    """Items as one column per status, each a list of compact lines. running names the items an agent is
    working on."""
    if not items:
        return '<p class="empty">No items</p>'
    cols = []
    for status in _board_statuses(items):
        group = _in_status(items, status)
        lines = [_line(x, vt="l", working=x.identifier in running) for x in group]
        on = " on" if status == WorkItemStatus.IN_PROGRESS else ""
        cols.append(
            f'<div class="panel"><div class="head{on}">{status.value.replace("_", " ")}<small>{len(group)}</small></div>'
            f'<div class="body">{"".join(lines)}</div></div>'
        )
    return f'<div class="cols" style="--n:{len(cols)}">{"".join(cols)}</div>'


# the actors the team protocol names get a badge of their own; every role and module name shares one
ACTOR_BADGES = {"owner": "a-owner", "lead": "a-lead", "spec": "a-spec"}


def _actor(name: str | None) -> str:
    if not name:
        return '<span class="actor a-none">no actor</span>'
    return f'<span class="actor {ACTOR_BADGES.get(name, "a-agent")}">{escape(name)}</span>'


def _said(at, actor, body: str) -> str:
    """One line someone wrote: when, who, and the words."""
    return f'<div class="event said"><span class="at">{_when(at)}</span>{_actor(actor)}<div class="prose">{escape(body)}</div></div>'


def _timeline(activity) -> str:
    """Everything logged on an item, oldest first, each line with its actor. A comment is logged with the write that
    makes it, so the comments come in with the rest and show as what was said."""
    rows = [
        _said(e["at"], e["actor"], e["payload"].get("body", "")) if e["event"] == "comment" else
        f'<div class="event"><span class="at">{_when(e["at"])}</span>{_actor(e["actor"])}'
        f'<span><b>{escape(e["event"].replace("_", " "))}</b> {escape(event_detail(e["payload"]).strip())}</span></div>'
        for e in activity
    ]
    return "".join(rows) or '<p class="empty">Nothing logged yet</p>'


def _spec_panel(spec: dict) -> str:
    """The spec section an item implements: its requirement (or capability) from the front block, then the file's prose.
    spec: {"capability", "requirement" (None for a capability), "prose", "items" (spec id to item identifier)}."""
    cap, req = spec["capability"], spec["requirement"]

    def ref(spec_id: str) -> str:
        found = spec["items"].get(spec_id)
        return f'<a href="/item/{quote(found, safe="")}">{escape(spec_id)}</a>' if found else escape(spec_id)

    facts = [("Capability", f"{escape(cap.id)} {escape(cap.title)}"), ("Capability status", escape(cap.status)), ("File", escape(cap.file))]
    if req:
        facts += [("Requirement", f"{escape(req.id)} {escape(req.title)}"), ("Status", escape(req.status)),
                  ("Release", f'<a href="/cycle/{quote(req.release)}">{escape(req.release)}</a>' if req.release else '<span class="dim">none</span>')]
        if req.depends:
            facts.append(("Depends on", ", ".join(ref(d) for d in req.depends)))
        if req.done_when:
            facts.append(("Done when", "".join(f'<div class="line">{escape(d)}</div>' for d in req.done_when)))
    else:
        facts.append(("Requirements", ", ".join(ref(r.id) for r in cap.requirements) or '<span class="dim">none</span>'))
    rows = "".join(f"<dt>{label}</dt><dd>{value}</dd>" for label, value in facts)
    text = f'<div class="prose">{escape(spec["prose"])}</div>' if spec["prose"] else '<p class="empty">No prose under the front block</p>'
    return (
        f'<div class="two"><div class="panel"><div class="head">{escape((req or cap).id)}<small>from the spec</small></div>'
        f'<div class="body"><dl class="facts">{rows}</dl></div></div>'
        f'<div class="panel"><div class="head">{escape(cap.file)}</div><div class="body">{text}</div></div></div>'
    )


def render_item(project, item, module=None, cycle=None, parent=None, children=(), needs=(), unblocks=(), history=(),
                modules=(), cycles=(), activity=(), assignee=None, labels=(), runs=(), can_resume: bool = False,
                spec: dict | None = None, can_delegate: bool = False, agent: dict | None = None, inbox: int = 0) -> str:
    """Live detail page of one work item for `nod serve`. On top its status, the moves allowed and Edit;
    below, one tab at a time: facts and description, the timeline with the reply box, the epic's children and the
    dependencies, the recorded status history, the team (runs and Hand to team), and the spec section.
    runs: the item's runs with their live state; spec: the section of the spec tree its spec ref names, when found."""
    x = item
    facts = [
        ("Type", x.type.value),
        ("Priority", x.priority.value.replace("_", " ")),
        ("Module", escape(module.name) if module else '<span class="dim">none</span>'),
        ("Cycle", f'<a href="/cycle/{cycle.slug}">{escape(cycle.name)}</a>' if cycle else '<a href="/unplanned">none</a>'),
    ]
    if x.estimate:
        facts.append(("Estimate", _hours(x.estimate)))
    if x.due_date:
        facts.append(("Due", f'<span class="overdue">{escape(x.due_date)} overdue</span>' if is_overdue(x) else escape(x.due_date)))
    for label, moment in (("Created", x.created_at), ("Started", x.started_at), ("Completed", x.completed_at)):
        if moment:
            facts.append((label, _when(moment)))
    if x.started_at and x.completed_at and x.completed_at >= x.started_at:
        facts.append(("Cycle time", _span((x.completed_at - x.started_at).total_seconds())))
    if x.created_at and x.completed_at and x.completed_at >= x.created_at:
        facts.append(("Lead time", _span((x.completed_at - x.created_at).total_seconds())))
    if x.branch_name:
        facts.append(("Branch", f'<span class="pill">⎇ {escape(x.branch_name)}</span>'))
    if x.from_branch or x.to_branch:
        facts.append(("Flow", f"{escape(x.from_branch or '?')} → {escape(x.to_branch or '?')}"))
    for status, seconds in stage_seconds(history).items():
        if status in ("in_progress", "hold", "todo"):
            facts.append((f"Time {status.replace('_', ' ')}", _span(seconds)))
    if parent:
        facts.append(("Epic", _link(parent, f"<b>{escape(parent.identifier)}</b> {escape(parent.title)}")))
    if x.plan_path:
        facts.append(("Plan", escape(x.plan_path)))
    if x.memory_path:
        facts.append(("Memory", escape(x.memory_path)))
    if assignee:
        facts.append(("Assignee", escape(assignee)))
    if labels:
        facts.append(("Labels", " ".join(f'<span class="badge">{escape(n)}</span>' for n in labels)))
    if x.spec_ref:
        facts.append(("Spec", f'<a href="#spec">{escape(x.spec_ref)}</a> · {escape(spec["capability"].file)}' if spec
                      else f'{escape(x.spec_ref)} <span class="dim">not in the spec tree</span>'))
    rows = "".join(f"<dt>{label}</dt><dd>{value}</dd>" for label, value in facts)
    description = f'<div class="prose">{escape(x.description)}</div>' if x.description else '<p class="empty">No description</p>'

    def listing(title, group):
        done = sum(1 for g in group if g.status == WorkItemStatus.DONE)
        return (
            f'<div class="panel"><div class="head">{title}<small>{done}/{len(group)} done</small></div>'
            f'<div class="body">{"".join(_line(g, status=True) for g in group)}</div></div>'
        )

    panels = [("overview", "Overview", "", (
        f'<div class="two"><div class="panel"><div class="head">Facts</div><div class="body"><dl class="facts">{rows}</dl></div></div>'
        f'<div class="panel"><div class="head">Description</div><div class="body">{description}</div></div></div>'
    )), ("timeline", "Timeline", str(len(activity)) if activity else "", (
        f'<div class="panel"><div class="head">Timeline<small>UTC, oldest first</small></div>'
        f'<div class="body timeline">{_timeline(activity)}{reply_form(x)}</div></div>'
    ))]
    related = [(t, g) for t, g in (("Children", children), ("Needs first", needs), ("Unblocks", unblocks)) if g]
    if related:
        panels.append(("related", "Related", str(sum(len(g) for _, g in related)),
                       f'<div class="related">{"".join(listing(t, g) for t, g in related)}</div>'))
    if history:
        moves = "".join(
            f'<div class="line"><b>{c.at.strftime("%Y-%m-%d %H:%M:%S")} UTC</b> {_move_text(c)}</div>' for c in reversed(history)
        )
        panels.append(("history", "History", str(len(history)), (
            f'<div class="panel"><div class="head">{len(history)} moves<small>newest first</small></div>'
            f'<div class="body">{moves}</div></div>'
        )))
    alive = sum(1 for r in runs if r["alive"])
    panels.append(("team", "Team", f"{alive} live" if alive else str(len(runs)) if runs else "",
                   team_panel(x, runs, assignee, can_resume, can_delegate, agent)))
    if spec:
        panels.append(("spec", "Spec", escape(x.spec_ref), _spec_panel(spec)))
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<title>{escape(x.identifier)} · {escape(x.title)}</title>
<style>{CSS}</style></head>
<body><div class="page">
{nav_bar(project, cycles, modules, f"/cycle/{cycle.slug}" if cycle else "/unplanned", inbox=inbox)}
<h1 data-id="{escape(x.identifier)}" data-status="{x.status.value}"><span class="chip">{escape(x.identifier)}</span> {escape(x.title)}</h1>
{item_bar(x, modules, cycles, working=bool(agent and agent["running"]))}
{tabs(panels)}
<footer>Source: nod · {escape(project.name)}</footer>
</div>{LIVE_SCRIPT}</body></html>
"""


def _scope(scope: dict) -> str:
    """A cycle's release as the spec has it, folded: the goals it serves and the requirements that name it, each
    with the item that carries it. scope: {"release", "goals" [(id, title)], "requirements" [(requirement, item)]}."""
    goals = "".join(f'<div class="line"><b>{escape(g)}</b> {escape(title)}</div>' for g, title in scope["goals"])
    rows = "".join(
        f'<div class="line"><b>{escape(r.id)}</b> {escape(r.title)}<span class="badge">{escape(r.status)}</span>'
        + (f'<span class="badge s-{item.status.value}">{_link(item, escape(item.identifier))} '
           f'{item.status.value.replace("_", " ")}</span>' if item else '<span class="dim"> no item yet</span>')
        + "</div>"
        for r, item in scope["requirements"]
    )
    goal_count, req_count = len(scope["goals"]), len(scope["requirements"])
    return (
        f'<details id="d-scope" class="fold"><summary><h2>Release scope<small>{goal_count} goal{"" if goal_count == 1 else "s"} · '
        f'{req_count} requirement{"" if req_count == 1 else "s"} · {escape(scope["release"].file)}</small></h2></summary>'
        f'<div class="two"><div class="panel"><div class="head">Goals</div><div class="body">{goals or "<p class=empty>No goals named</p>"}</div></div>'
        f'<div class="panel"><div class="head">Requirements<small>spec status · item</small></div>'
        f'<div class="body">{rows or "<p class=empty>No requirement names this release</p>"}</div></div></div></details>'
    )


def render_inbox(project, cycles, modules, entries) -> str:
    """The owner's inbox for `nod serve`: every item waiting on the owner (labelled `waiting-owner`) with its latest
    Q (owner) line and a reply box. entries: (item, the latest Q (owner) comment or None)."""
    cards = "".join(
        f'<div class="panel ask"><div class="head">{_line(x, status=True)}</div><div class="body">'
        + (_said(q["created_at"], q["author"], q["body"]) if q else '<p class="empty">No Q (owner) line on the item yet</p>')
        + f"{reply_form(x)}</div></div>"
        for x, q in entries
    )
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<title>{escape(project.identifier)} · inbox</title>
<style>{CSS}</style></head>
<body><div class="page">
{nav_bar(project, cycles, modules, "/inbox", inbox=len(entries))}
<h1>{escape(project.identifier)} / Inbox</h1>
<div class="meta"><span class="chip">{len(entries)} waiting</span>items labelled waiting-owner, newest question shown</div>
<div class="asks">{cards or '<p class="empty">Nothing waits on you</p>'}</div>
<footer>Source: nod · {escape(project.name)}</footer>
</div>{LIVE_SCRIPT}</body></html>
"""


def render_dashboard(project, cycles, items, modules, current=None, activity=(), worked=None, running=(), inbox: int = 0) -> str:
    """Live overview for `nod serve`: what is in progress now, every cycle with its progress, the items
    of the current cycle by status, and the latest moves folded away."""
    colour = {m.id: NOTE_COLOURS[i % len(NOTE_COLOURS)] for i, m in enumerate(modules)}
    cycles = sorted(cycles, key=lambda c: (c.start_date or "9999-99-99", c.name))
    cycle_name = {c.id: c.name for c in cycles}
    of = {c.id: [x for x in items if x.cycle_id == c.id] for c in cycles}
    unplanned = [x for x in items if x.cycle_id is None]

    doing = "".join(
        _note(x, colour.get(x.module_id, "#fff"), cycle_name.get(x.cycle_id, "no cycle"), vt="n", agent=x.identifier in running)
        for x in items if x.status == WorkItemStatus.IN_PROGRESS
    )
    now = f'<div class="board">{doing}</div>' if doing else '<p class="empty">Nothing in progress</p>'

    def row(name, href, status, dates, group, on=False):
        live = [x for x in group if x.status != WorkItemStatus.CANCELLED]
        done = sum(1 for x in live if x.status == WorkItemStatus.DONE)
        active = sum(1 for x in live if x.status == WorkItemStatus.IN_PROGRESS)
        pct = _pct(group)
        mark = ' <span class="chip">current</span>' if on else ""
        return (
            f'<div class="cycle{" on" if on else ""}"><div class="name"><a href="{href}">{escape(name)}</a>{mark}</div>'
            f"<div>{status}</div><div>{escape(dates)}</div>"
            f'<div class="track"><div class="fill on" style="width:{pct}%;view-transition-name:{href.strip("/").replace("/", "-")}"></div></div>'
            f"<div>{pct}% · {done}/{len(live)} done · {active} doing"
            f"{f'<br><span class=dim>cycle time {average}</span>' if (average := _cycle_time(group, worked)) else ''}</div></div>"
        )

    rows = [
        row(c.name, f"/cycle/{c.slug}", c.status.value, f"{c.start_date or '?'} to {c.end_date or '?'}", of[c.id],
            on=bool(current and c.id == current.id))
        for c in cycles
    ]
    if unplanned:
        rows.append(row("No cycle", "/unplanned", "", "", unplanned))
    if not cycles:
        rows.append('<p class="empty">No cycles yet: nod cycle add "Sprint 1" --start 2026-10-01 --end 2026-10-14</p>')

    # items by status for the current cycle only: every other cycle is a click away, in its row or in the bar
    board = (
        f'<h2><span class="chip">02</span><a href="/cycle/{current.slug}">{escape(current.name)}</a></h2>'
        f"{_columns(of.get(current.id, []), running)}"
    ) if current else ""

    # newest first; each row keeps its own transition name, so a new move pushes the older ones down
    feed = "".join(
        f'<a href="/item/{quote(c.identifier, safe="")}" style="view-transition-name:e{c.id.replace("-", "")}">'
        f"{c.at.strftime('%H:%M:%S')} UTC · {escape(c.identifier)} · {_move_text(c)}</a>"
        for c in reversed(activity)
    )
    newest = f"{activity[-1].at.strftime('%H:%M')} UTC · {escape(activity[-1].identifier)} · {_move_text(activity[-1])}" if activity else ""

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<title>{escape(project.identifier)} · live</title>
<style>{CSS}</style></head>
<body><div class="page">
{nav_bar(project, cycles, modules, "/", inbox=inbox)}
<h1>{escape(project.identifier)} / Live</h1>
<div class="meta"><span class="chip">{len(items)} items</span>{escape(project.name)} · {today()} UTC{f" · cycle time {average}" if (average := _cycle_time(items, worked)) else ""}</div>
<h2><span class="chip">00</span>Now</h2>
{now}
<h2><span class="chip">01</span>Cycles</h2>
{"".join(rows)}
{board}
<details id="d-activity" class="fold"><summary><h2><span class="chip">{3 if current else 2:02d}</span>Activity<small>{newest}</small></h2></summary>
<div class="panel"><div class="head">Latest moves<small>UTC, newest first</small></div><div class="body" id="feed">{feed or '<span class="empty">No moves recorded yet</span>'}</div></div>
</details>
<footer>Source: nod · {escape(project.name)}</footer>
</div>{LIVE_SCRIPT}</body></html>
"""


def render_cycle(project, cycle, items, modules, live: bool = False, real: bool = True, running=(), cycles=(),
                 scope: dict | None = None, inbox: int = 0) -> str:
    """The printable report of one cycle: its figures, then its cards to cut out. live makes it the
    cycle's page in `nod serve` instead: the bar on top, the figures, the cycle's status, dates and
    description, the release scope from the spec, then a filterable kanban board (one column per status), and
    self reload. real is False for the stand in that holds the items in no cycle; running names the items an
    agent is working on; cycles feed the bar's links; scope is the cycle's release in the spec (nod.cli.live)."""
    module_name = {m.id: m.name for m in modules}
    items = sorted(items, key=lambda x: (STATUS_ORDER.index(x.status), PRIORITY_ORDER.index(x.priority), x.sequence_id))
    module_ids = list(dict.fromkeys(x.module_id for x in items))
    # one sticky note colour per module, in the order modules first appear
    note_colour = {mid: NOTE_COLOURS[i % len(NOTE_COLOURS)] for i, mid in enumerate(module_ids)}
    summary = _summary(cycle, items, module_name, note_colour, live)
    dates = f"{cycle.start_date or '?'} to {cycle.end_date or '?'}"
    description = f'<p class="dim">{escape(cycle.description)}</p>' if cycle.description else ""

    if live:
        # the legend doubles as module filters
        chips = "".join(
            f'<button type="button" data-filter="{escape(module_name.get(mid, "no module"))}">'
            f'<span style="background:{note_colour[mid]}"></span>{escape(module_name.get(mid, "no module"))}</button>'
            for mid in module_ids
        )
        tools = (
            '<label class="filter"><input type="search" id="filter" placeholder="Filter cards" '
            f'aria-label="Filter cards by text, module or priority" autocomplete="off"></label><div class="legend">{chips}</div>'
        ) if items else ""
        board = _kanban(items, note_colour, running, module_name) if items else '<p class="empty">No items in this cycle</p>'
        release = (
            f'<div class="release"><span class="badge c-{cycle.status.value}">{cycle.status.value}</span>'
            f"<b>{escape(dates)}</b>{description}{cycle_form(cycle)}</div>"
        ) if real else ""
        return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<title>{escape(project.identifier)} · {escape(cycle.name)}</title>
<style>{CSS}</style></head>
<body><div class="page">
{nav_bar(project, cycles, modules, f"/cycle/{cycle.slug}" if real else "/unplanned", pin=cycle if real else None, inbox=inbox)}
<h1>{escape(project.identifier)} / {escape(cycle.name)}</h1>
{summary}
{release}
{_scope(scope) if scope else ""}
{f'<div class="tools">{tools}</div>' if tools else ""}
{board}
<footer>Source: nod · {escape(project.name)}</footer>
</div>{LIVE_SCRIPT}</body></html>
"""

    legend = "".join(
        f'<span style="background:{note_colour[mid]}"></span>{escape(module_name.get(mid, "no module"))}'
        for mid in module_ids
    )
    board = f'<div class="legend">{legend}</div><div class="board">{"".join(_note(x, note_colour[x.module_id]) for x in items)}</div>'
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<title>{escape(project.identifier)} · {escape(cycle.name)}</title>
<style>{CSS}</style></head>
<body><div class="page">
<h1>{escape(project.identifier)} / {escape(cycle.name)}</h1>
<div class="meta"><span class="chip">{escape(dates)}</span>{cycle.status.value} · generated {today()}</div>
{description}

<h2><span class="chip">01</span>Summary</h2>
{summary or '<p class="empty">No items</p>'}
<h2><span class="chip">02</span>Cards</h2>
{board}
<footer>Source: nod · {escape(project.name)}</footer>
</div></body></html>
"""
