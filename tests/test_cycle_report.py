from datetime import datetime, timedelta, timezone

from test_views import run, setup


def test_cycle_report_writes_escaped_html(tmp_path):
    root = setup(tmp_path)
    run("module", "add", "Vault", cwd=root)
    run("cycle", "add", "Sprint 1", "--start", "2026-10-01", "--end", "2026-10-14", cwd=root)
    run("task", "add", "Note editor", "--module", "vault", "--cycle", "sprint-1", "--estimate", "3h", "--status", "in_progress", cwd=root)
    run("task", "set", "NOD-1", "--status", "done", cwd=root)
    run("task", "add", "<script>alert(1)</script>", "--module", "vault", "--cycle", "sprint-1", "--estimate", "1h", cwd=root)

    result = run("cycle", "report", "sprint-1", "--out", "r.html", cwd=root)
    assert result.returncode == 0, result.stderr
    page = (root / "r.html").read_text()
    assert "NOD-1" in page and "NOD-2" in page
    assert "&lt;script&gt;" in page and "<script>" not in page
    assert "75%" in page  # 3h done of 4h


def test_cycle_figures_split_every_stage_and_mark_today(tmp_path):
    root = setup(tmp_path)

    def day(offset):  # nod's clock is UTC
        return (datetime.now(timezone.utc).date() + timedelta(days=offset)).isoformat()

    run("module", "add", "Vault", cwd=root)
    run("cycle", "add", "Sprint 1", "--start", day(-2), "--end", day(11), cwd=root)
    run("task", "add", "Shipped", "--module", "vault", "--cycle", "sprint-1", "--estimate", "3h", "--status", "in_progress", cwd=root)
    run("task", "set", "NOD-1", "--status", "done", cwd=root)
    run("task", "add", "Waiting", "--cycle", "sprint-1", "--estimate", "1h", cwd=root)

    run("cycle", "report", "sprint-1", "--out", "r.html", cwd=root)
    page = (root / "r.html").read_text()
    # one bar of every stage, each block as long as its hours, and today's place in the 14 days
    assert 'aria-label="done 1 · 3h, todo 1 · 1h"' in page
    assert '<i class="st-done" style="flex:3"' in page and '<i class="st-todo" style="flex:1"' in page
    assert "day 3 of 14" in page and 'style="left:21.4%"' in page
    # a bar per module, longest first, on one scale
    assert page.index(">Vault<") < page.index(">no module<") and 'style="width:33.3%"' in page


def test_cycle_report_unknown_cycle(tmp_path):
    root = setup(tmp_path)
    result = run("cycle", "report", "nope", cwd=root)
    assert result.returncode != 0
    assert "Cycle not found" in result.stderr
