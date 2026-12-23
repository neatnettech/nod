"""nod spec check and nod spec sync: a spec tree of TOML front blocks (docs/spec) becomes nod's cycles, modules, epics
and items. The spec owns structure and intent, nod owns progress, and a second sync changes nothing."""
import json
import sqlite3
from pathlib import Path

import pytest

from test_actors_activity import events, nod, show
from test_llm_pointers import repo, run
from test_runs_spec_export import error, git_init

AREAS = """+++
[[area]]
slug = "gym-desk"
name = "Gym desk"
summary = "Running a gym."

[[area]]
slug = "today"
name = "Today"
summary = "The athlete's day."
+++
# Areas
"""
VISION = """+++
[[goal]]
id = "G1"
title = "Athletes train every week"
metric = "weekly active athletes"
target = "owner to set"
+++
# Vision
"""
RELEASE = """+++
slug = "release-1"
name = "Release 1: First"
status = "active"
start = 2026-12-01
end = 2026-12-31
goal = ["G1"]
+++
The first release.
"""
KIOSK = """+++
id = "KIOSK"
title = "Front desk kiosk"
area = "gym-desk"
status = "building"
goal = ["G1"]
code = ["attendance"]
design = ["docs/design/front-desk-kiosk.md"]

[[requirement]]
id = "KIOSK-1"
title = "Athletes check in with a PIN"
status = "planned"
release = "release-1"
done_when = ["An athlete types the PIN and is checked in", "A wrong PIN says so"]

[[requirement]]
id = "KIOSK-2"
title = "One kiosk per gym"
status = "proposed"
depends = ["KIOSK-1"]
done_when = ["A second device takes the kiosk over"]
+++
# Front desk kiosk

Why it exists and how it behaves.
"""
CHECKIN = """+++
id = "CHECKIN"
title = "Check in"
area = "today"
status = "shipped"

[[requirement]]
id = "CHECKIN-1"
title = "Check in from Today"
status = "shipped"
release = "release-1"
depends = ["KIOSK-1"]
+++
# Check in
"""
PROSE = "# Gallery\n\nThe shipped feature doc, waiting for its front block.\n"


def tree(root: Path, changes: dict | None = None) -> Path:
    """A valid spec in root/docs/spec, with some files replaced: a sync makes NOD-1 KIOSK, NOD-2 KIOSK-1,
    NOD-3 KIOSK-2, NOD-4 CHECKIN and NOD-5 CHECKIN-1 (folders and files in name order)."""
    spec = root / "docs" / "spec"
    files = {
        "areas.md": AREAS, "vision.md": VISION, "releases/release-1.md": RELEASE,
        "gym-desk/kiosk.md": KIOSK, "gym-desk/gallery.md": PROSE, "today/checkin.md": CHECKIN,
    } | (changes or {})
    for name, text in files.items():
        (spec / name).parent.mkdir(parents=True, exist_ok=True)
        (spec / name).write_text(text)
    return spec


def check(root: Path, spec: Path, *args) -> dict:
    result = run("spec", "check", str(spec), "--json", *args, cwd=root)
    data = json.loads(result.stdout)
    assert result.returncode == (1 if data["errors"] else 0), result.stderr
    return data


def sync(root: Path, spec: Path) -> str:
    return nod(root, "spec", "sync", str(spec), "--apply")


def table(root: Path, sql: str) -> list[tuple]:
    con = sqlite3.connect(root / ".nod" / "nod.db")
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def dump(root: Path) -> dict:
    """Every row of the database, the export's own clock left out."""
    return json.loads(nod(root, "export")) | {"exported_at": None}


@pytest.mark.parametrize("files, says", [
    ({"gym-desk/kiosk-again.md": '+++\nid = "KIOSK"\ntitle = "Again"\narea = "gym-desk"\nstatus = "proposed"\n+++\n'},
     "docs/spec/gym-desk/kiosk.md: id KIOSK is also used in docs/spec/gym-desk/kiosk-again.md"),
    ({"gym-desk/kiosk.md": KIOSK.replace('depends = ["KIOSK-1"]', 'depends = ["KIOSK-9"]')},
     "docs/spec/gym-desk/kiosk.md: KIOSK-2 depends on KIOSK-9, which no capability defines"),
    ({"gym-desk/kiosk.md": KIOSK.replace('release = "release-1"', 'release = "release-9"')},
     "docs/spec/gym-desk/kiosk.md: KIOSK-1: unknown release release-9"),
    ({"today/checkin.md": CHECKIN.replace('area = "today"', 'area = "nowhere"')},
     "docs/spec/today/checkin.md: unknown area nowhere"),
    ({"gym-desk/kiosk.md": KIOSK.replace('goal = ["G1"]', 'goal = ["G9"]')},
     "docs/spec/gym-desk/kiosk.md: unknown goal G9"),
    ({"gym-desk/kiosk.md": KIOSK.replace('status = "planned"', 'status = "doing"')},
     "docs/spec/gym-desk/kiosk.md: KIOSK-1: status doing is not one of proposed, planned, building, shipped, retired"),
    ({"gym-desk/kiosk.md": KIOSK.replace('release = "release-1"\n', "")},
     "docs/spec/gym-desk/kiosk.md: KIOSK-1: planned but names no release"),
    ({"gym-desk/kiosk.md": KIOSK.replace('status = "building"', 'status = "shipped"')},
     "docs/spec/gym-desk/kiosk.md: KIOSK is shipped, but KIOSK-1 is planned"),
    ({"releases/release-1.md": RELEASE.replace('slug = "release-1"', 'slug = "release-one"')},
     "docs/spec/releases/release-1.md: slug release-one does not match the file name release-1"),
    ({"gym-desk/kiosk.md": KIOSK.replace('id = "KIOSK"', 'id = "Kiosk"')},
     "docs/spec/gym-desk/kiosk.md: id Kiosk must be 2 to 16 capital letters and digits"),
    ({"gym-desk/kiosk.md": KIOSK.replace('id = "KIOSK-2"', 'id = "KIOSK-B"')},
     "docs/spec/gym-desk/kiosk.md: KIOSK-B: id KIOSK-B must be KIOSK, a dash and a number"),
    ({"gym-desk/kiosk.md": KIOSK.replace('release = "release-1"\n', 'release = "release-1"\ndepends = ["KIOSK-2"]\n')},
     "the depends form a loop: KIOSK-1, KIOSK-2"),
])
def test_check_fails_a_broken_tree(tmp_path, files, says):
    root = git_init(tmp_path)  # a repository without nod: the files alone are checked
    data = check(root, tree(root, files))
    assert says in data["errors"], data["errors"]
    assert data["plan"] is None, "a broken spec plans nothing"


def test_a_valid_tree_passes_and_prose_is_only_a_warning(tmp_path):
    root = git_init(tmp_path)
    spec = tree(root, {"today/checkin.md": CHECKIN.replace('title = "Check in"', 'title = "Check in"\nowner = "x"')})
    data = check(root, spec)
    assert data == {
        "errors": [],
        "warnings": [
            "docs/spec/gym-desk/gallery.md: no front block yet: prose waiting for the bootstrap, skipped by sync",
            "docs/spec/today/checkin.md: unknown key owner",
        ],
        "plan": None, "drift": None, "unmapped": None,  # no nod here
    }
    strict = check(root, spec, "--strict")
    assert strict["errors"] == ["docs/spec/gym-desk/gallery.md: no front block yet: prose waiting for the bootstrap"]
    refused = run("spec", "sync", str(spec), cwd=root)
    assert refused.returncode != 0 and "not initialized" in error(refused), "sync needs a nod project"


def test_sync_makes_cycles_modules_epics_and_items_as_the_spec_says(tmp_path):
    root = repo(tmp_path)
    spec = tree(root)
    planned = check(root, spec)
    assert planned["drift"] == [] and planned["unmapped"] == {"modules": [], "cycles": [], "items": []}
    assert [(c["action"], c["kind"], c["ref"]) for c in planned["plan"]] == [
        ("create", "cycle", "release-1"), ("create", "cycle", "feature-bucket"),
        ("create", "module", "gym-desk"), ("create", "module", "today"),
        ("create", "epic", "KIOSK"), ("create", "item", "KIOSK-1"), ("create", "item", "KIOSK-2"),
        ("create", "epic", "CHECKIN"), ("create", "item", "CHECKIN-1"),
        ("depends", "item", "KIOSK-2"), ("depends", "item", "CHECKIN-1"),
    ]
    assert table(root, "SELECT count(*) FROM work_items") == [(0,)], "check writes nothing"
    assert "Dry run, nothing written" in nod(root, "spec", "sync", str(spec))
    assert table(root, "SELECT count(*) FROM cycles") == [(0,)], "nor does sync without --apply"

    assert "Applied 11 changes as spec." in sync(root, spec)
    cycles = {c["slug"]: (c["name"], c["status"], c["start_date"], c["end_date"]) for c in json.loads(nod(root, "cycle", "list", "--json"))}
    assert cycles == {
        "release-1": ("Release 1: First", "active", "2026-12-01", "2026-12-31"),
        "feature-bucket": ("Feature bucket", "upcoming", None, None),  # made for the proposed KIOSK-2
    }
    modules = {m["slug"]: (m["name"], m["description"]) for m in json.loads(nod(root, "module", "list", "--json"))}
    assert modules == {"gym-desk": ("Gym desk", "Running a gym."), "today": ("Today", "The athlete's day.")}

    rows = table(root, """
        SELECT w.identifier, w.spec_ref, w.type, w.status, p.identifier, m.slug, c.slug, w.title
        FROM work_items w LEFT JOIN work_items p ON p.id = w.parent_id LEFT JOIN modules m ON m.id = w.module_id
        LEFT JOIN cycles c ON c.id = w.cycle_id ORDER BY w.sequence_id""")
    assert rows == [
        ("NOD-1", "KIOSK", "epic", "in_progress", None, "gym-desk", None, "Front desk kiosk"),
        ("NOD-2", "KIOSK-1", "task", "todo", "NOD-1", "gym-desk", "release-1", "Athletes check in with a PIN"),
        ("NOD-3", "KIOSK-2", "task", "backlog", "NOD-1", "gym-desk", "feature-bucket", "One kiosk per gym"),
        ("NOD-4", "CHECKIN", "epic", "done", None, "today", None, "Check in"),
        ("NOD-5", "CHECKIN-1", "task", "done", "NOD-4", "today", "release-1", "Check in from Today"),
    ]
    pin = show(root, "NOD-2")
    assert pin["description"] == (
        "Athletes check in with a PIN\n\nSpec: docs/spec/gym-desk/kiosk.md KIOSK-1\n\n"
        "Done when:\n* An athlete types the PIN and is checked in\n* A wrong PIN says so"
    )
    assert show(root, "NOD-1")["description"] == "Front desk kiosk\n\nSpec: docs/spec/gym-desk/kiosk.md KIOSK"
    assert [(r["type"], r["item"], r["direction"]) for r in pin["relations"]] == [
        ("depends_on", "NOD-3", "incoming"), ("depends_on", "NOD-5", "incoming"),
    ]
    shipped = show(root, "NOD-5")
    assert shipped["started_at"] is None and shipped["completed_at"], "shipped before nod knew it: no start to measure"
    assert events(shipped) == [
        ("created", "spec", {"title": "Check in from Today", "type": "task"}),
        ("status", "spec", {"from": None, "to": "done"}),
        ("relation_added", "spec", {"type": "depends_on", "item": "NOD-2"}),
    ]
    assert table(root, "SELECT DISTINCT m.name FROM activity a LEFT JOIN members m ON m.id = a.actor_id") == [("spec",)]
    listed = json.loads(nod(root, "task", "list", "--spec", "KIOSK-2", "--json"))
    assert [(x["identifier"], x["spec_ref"]) for x in listed] == [("NOD-3", "KIOSK-2")]

    before = dump(root)
    assert "nod matches the spec: nothing to change." in sync(root, spec)
    assert dump(root) == before, "a second sync writes no row and logs no activity"
    assert "The spec is valid and nod matches it." in nod(root, "spec", "check", str(spec))


def test_adoption_keeps_progress_and_adds_the_spec_sections_once(tmp_path):
    root = repo(tmp_path)
    nod(root, "task", "add", "Kiosk", "--type", "epic", "--description", "Why we build a kiosk.")
    nod(root, "task", "add", "PIN pad", "--description", "Notes by hand.\nDone when: the pad works.", "--branch", "feat/pin")
    nod(root, "task", "set", "NOD-2", "--status", "in_progress", "--assignee", "bob")
    kiosk = KIOSK.replace('status = "building"\n', 'status = "building"\nnod = "NOD-1"\n', 1)
    spec = tree(root, {"gym-desk/kiosk.md": kiosk.replace('release = "release-1"\n', 'release = "release-1"\nnod = "nod-2"\n', 1)})

    planned = check(root, spec)
    assert [(c["action"], c.get("item"), c["ref"]) for c in planned["plan"] if c["action"] != "create"][:2] == [
        ("adopt", "NOD-1", "KIOSK"), ("set", "NOD-1", "KIOSK"),
    ]
    assert ("item", "KIOSK-1", "title", "PIN pad", "Athletes check in with a PIN") in [
        (d["kind"], d["ref"], d["field"], d["from"], d["to"]) for d in planned["drift"]
    ], "the spec owns the title"
    sync(root, spec)

    pin = show(root, "NOD-2")
    assert (pin["status"], pin["branch_name"], pin["assignee"]) == ("in_progress", "feat/pin", "bob"), "nod owns progress"
    assert (pin["spec_ref"], pin["parent"], pin["title"]) == ("KIOSK-1", "NOD-1", "Athletes check in with a PIN")
    assert pin["description"] == (
        "Notes by hand.\nDone when: the pad works.\n\nSpec: docs/spec/gym-desk/kiosk.md KIOSK-1\n\n"
        "Done when:\n* An athlete types the PIN and is checked in\n* A wrong PIN says so"
    ), "its words stay; the sections are added under them"
    epic = show(root, "NOD-1")
    assert (epic["spec_ref"], epic["status"]) == ("KIOSK", "todo"), "building leaves the status alone"
    assert epic["description"] == "Why we build a kiosk.\n\nSpec: docs/spec/gym-desk/kiosk.md KIOSK"
    assert ("spec", "spec", {"from": None, "to": "KIOSK-1"}) in events(pin)

    before = dump(root)
    assert "nothing to change" in sync(root, spec)
    assert dump(root) == before, "the sections are added once"


def test_a_hand_edit_is_drift_in_check_and_the_spec_wins_on_sync(tmp_path):
    root = repo(tmp_path)
    spec = tree(root)
    sync(root, spec)
    nod(root, "cycle", "set", "release-1", "--title", "Renamed by hand", "--end", "2027-01-31")
    nod(root, "cycle", "add", "Elsewhere")
    nod(root, "task", "set", "NOD-2", "--cycle", "elsewhere", "--description", "Rewritten.\n\nDone when:\n* Something else", "--as", "alice")

    checked = check(root, spec)
    assert [(d["kind"], d.get("item"), d["field"], d.get("from"), d.get("to")) for d in checked["drift"]] == [
        ("cycle", None, "name", "Renamed by hand", "Release 1: First"),
        ("cycle", None, "end", "2027-01-31", "2026-12-31"),
        ("item", "NOD-2", "cycle", "elsewhere", "release-1"),
        ("item", "NOD-2", "description", None, None),
    ]
    assert checked["drift"][-1]["added"] == ["Spec line"] and checked["drift"][-1]["replaced"] == ["Done when list"]
    assert checked["unmapped"]["cycles"] == ["elsewhere"], "an open cycle no release defines"
    assert "cycle release-1 name: Renamed by hand → Release 1: First" in nod(root, "spec", "check", str(spec))

    sync(root, spec)
    cycle = json.loads(nod(root, "cycle", "show", "release-1", "--json"))
    assert (cycle["name"], cycle["end_date"]) == ("Release 1: First", "2026-12-31")
    pin = show(root, "NOD-2")
    assert pin["description"] == (
        "Rewritten.\n\nDone when:\n* An athlete types the PIN and is checked in\n* A wrong PIN says so\n\n"
        "Spec: docs/spec/gym-desk/kiosk.md KIOSK-1"
    )
    assert events(pin)[-2][:2] == ("cycle", "spec") and events(pin)[-2][2] == {"from": "elsewhere", "to": "release-1"}
    assert check(root, spec)["drift"] == []


def test_a_module_description_edited_by_hand_reads_as_from_and_to_in_the_text_report(tmp_path):
    root = repo(tmp_path)
    spec = tree(root)
    sync(root, spec)
    nod(root, "module", "set", "gym-desk", "--description", "Edited by hand.")

    assert [(d["kind"], d["field"], d["from"], d["to"]) for d in check(root, spec)["drift"]] == [
        ("module", "description", "Edited by hand.", "Running a gym."),
    ]
    assert "module gym-desk description: Edited by hand. → Running a gym." in nod(root, "spec", "check", str(spec))


def test_retired_cancels_an_open_item_but_leaves_a_done_one(tmp_path):
    root = repo(tmp_path)
    spec = tree(root)
    sync(root, spec)
    nod(root, "task", "set", "NOD-2", "--status", "in_progress")
    nod(root, "task", "set", "NOD-2", "--status", "done")
    tree(root, {"gym-desk/kiosk.md": KIOSK.replace('status = "planned"', 'status = "retired"').replace('status = "proposed"', 'status = "retired"')})
    sync(root, spec)
    assert show(root, "NOD-2")["status"] == "done"
    retired = show(root, "NOD-3")
    assert retired["status"] == "cancelled" and events(retired)[-1] == ("status", "spec", {"from": "backlog", "to": "cancelled"})


def test_planned_moves_backlog_to_todo_and_never_pulls_started_work_back(tmp_path):
    root = repo(tmp_path)
    third = '[[requirement]]\nid = "KIOSK-3"\ntitle = "Kiosk sound"\nstatus = "proposed"\n'
    spec = tree(root, {"gym-desk/kiosk.md": KIOSK.replace("+++\n# Front", third + "+++\n# Front")})
    sync(root, spec)  # NOD-3 KIOSK-2 and NOD-4 KIOSK-3 in the backlog of the feature bucket
    nod(root, "task", "set", "NOD-3", "--status", "todo")
    nod(root, "task", "set", "NOD-3", "--status", "in_progress")
    planned = KIOSK.replace("+++\n# Front", third + "+++\n# Front").replace(
        'status = "proposed"', 'status = "planned"\nrelease = "release-1"')
    tree(root, {"gym-desk/kiosk.md": planned})
    sync(root, spec)
    started, waiting = show(root, "NOD-3"), show(root, "NOD-4")
    assert started["status"] == "in_progress" and waiting["status"] == "todo"
    assert started["cycle_id"] == waiting["cycle_id"] == show(root, "NOD-2")["cycle_id"], "both moved to release-1"


def test_errors_write_nothing(tmp_path):
    root = repo(tmp_path)
    spec = tree(root, {"today/checkin.md": CHECKIN.replace('depends = ["KIOSK-1"]', "depends = []")})
    sync(root, spec)
    nod(root, "depends", "NOD-2", "NOD-5")  # by hand: KIOSK-1 waits for CHECKIN-1
    tree(root, {"releases/release-2.md": RELEASE.replace("release-1", "release-2").replace("Release 1", "Release 2"),
                "gym-desk/kiosk.md": KIOSK.replace('status = "building"\n', 'status = "building"\nnod = "NOD-9"\n', 1)})
    before = dump(root)
    refused = run("spec", "sync", str(spec), "--apply", cwd=root)
    assert refused.returncode == 1
    assert "docs/spec/gym-desk/kiosk.md: KIOSK adopts NOD-9, which nod does not have" in refused.stdout
    tree(root, {"gym-desk/kiosk.md": KIOSK})  # the adoption fixed; now CHECKIN-1 on KIOSK-1 closes the hand loop
    refused = run("spec", "sync", str(spec), "--apply", cwd=root)
    assert refused.returncode == 1 and "the depends would close a loop in nod: NOD-2 → NOD-5 → NOD-2" in refused.stdout
    assert dump(root) == before, "not even release-2's cycle: all or nothing"
