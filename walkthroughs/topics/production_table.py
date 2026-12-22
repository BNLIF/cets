"""Keep a production table and its plans: dev's table of FD-HD CE; a coordinator adds a component type and plans another."""
from explore import production
from explore.models import ProductionList
from walkthroughs.dev import Dev, copy_rows, items, tree
from walkthroughs.steps import click, fill, go, pick

TITLE = "Keep a production table and its plans"
AREA = "Production and installation"
ORDER = 1
SUMMARY = "For consortium coordinators: read your table, add a component type and set its dates."

CE = "Z00100600002"             # FD-HD CE's own type: it holds the table
COLDADC, WIB = "D08100200001", "D08104200001"
LISTED = ("D08100100001", COLDADC, "D08100300001", "D08100400001")
INSTALL = "13122.2004.164.442"  # a P6 activity of the uploaded schedule
START = "/hw/dev/status/"

SHOWN = f".hc-cons[data-c='{CE}']"
LINKS = f".hc-links[data-c='{CE}']"
ROW = f"{SHOWN} tr[data-t='{COLDADC}']"


def COLUMNS(*names):
    """The ticks over the table, each pressed once."""
    return [step for n in names for step in click(f"{SHOWN} .ps-cols input[data-col={n}]")]


def SWIPED(cell):
    """A phone's table moved to the left until ``cell`` of its heading shows: a click there does nothing else."""
    return click(f"{SHOWN} thead {cell}")


COUNTS = ("needed", "produced", "passed_qc", "n", "made", "ok")
DATES = ("fdone", "fneed", "done", "need", "float")

STEPS = [
    ("Read", "Open your consortium’s table",
     "Each consortium has one production table, with the component types it makes, their numbers and their dates. These are the test tables on HWDB’s dev; the real ones are on prod. Choose “FD-HD CE”.",
     [], None, f".hc-pill[data-c='{CE}']"),
    ("Read", "Read the counts",
     "“Needed” comes from each type’s plan. The columns “by hand” are typed by a coordinator. The shaded columns are counted from the items in HWDB. Columns you do not need can be unticked, as here. Next, open the “Timeline”.",
     COLUMNS("spares", "at_factory", "comment", *DATES), f"{SHOWN} .ps-frame", f"{SHOWN} [data-view=timeline]"),
    ("Read", "Read the timeline",
     "A bar runs from the first to the last completion date; a type without these dates has its bar at the left. The green and red lines are the first and last dates the parts are needed. On a phone, swipe the table sideways. For the dates in numbers, go back to “Table”.",
     {"laptop": [], "phone": SWIPED(".ps-ax")}, f"{SHOWN} .ps-frame", f"{SHOWN} [data-view=table]"),
    ("Read", "Read the dates",
     "“Float” is the number of months between “Last completed” and “Last needed”. A date marked P6 comes from the project schedule. To see how the list of types is changed, choose “Edit table”.",
     {"laptop": COLUMNS(*COUNTS, *DATES), "phone": COLUMNS(*COUNTS, *DATES) + SWIPED("[data-col=float]")},
     f"{SHOWN} .ps-frame", f"{LINKS} a:has-text('Edit table')"),
    ("Edit", "Open the list of types",
     "This table is shared, on dev too: from here on, read and do not try, unless you are its coordinator. The list has one row for each type. A row can go under another one with “+ under”. To add a type, use the box below the rows.",
     [], "#pl-body", "#pl-q"),
    ("Edit", "Find the component type",
     f"Type a part of its name or its type ID. Two types have the same name here, so compare the type ID. We choose {WIB}.",
     [("fill", "#pl-q", "warm interface board")], "#pl-q", f"#pl-hits [data-t='{WIB}']"),
    ("Edit", "Save the list",
     "The new type is the last row. The arrows move a row or change its level. Give a reason, then save. HWDB keeps every version of the list.",
     fill(reason="Example: add the warm interface board"), "[name=reason]", "button:has-text('Save list to HWDB')"),
    ("Plan", "Open the plan of a type",
     "The new row is in the table. ColdADC has no dates, because it has no plan for this table. The pencil next to a name opens the plan of that type.",
     [], {"laptop": ROW, "phone": f"{ROW} th"}, f"{ROW} .ps-plan"),
    ("Plan", "Fill in the plan",
     "All values here are examples. Enter how many are needed and the dates. For a date, pick an activity of the P6 schedule, or type a month. A P6 date follows the schedule when a new one is uploaded; a typed month stays as it is.",
     fill(needed="1000", first_completed_by="2027-06", first_needed_by="2027-10", completed_by="2028-06", comment="Example", reason="Example plan")
     + pick("p6_needed_id", INSTALL), "form .pl-grid", "button:has-text('Save plan to HWDB')"),
    ("Plan", "Type counts that HWDB does not have",
     "The plan is saved. If some items are not in HWDB yet, type their numbers here. The table shows them in the columns marked “by hand”, beside the counts from HWDB.",
     fill(spares="100", produced="200"), "form:has([name=spares]) .pl-grid", "button:has-text('Save counts to HWDB')"),
    ("Plan", "Look at the history",
     "HWDB keeps every version of the plan, with who changed it and why. When a date moves, change the plan here again. Now go back to “Production” in the menu; on a phone the menu is behind ☰.",
     [], ".pl-hist", {"laptop": ".eh-nav-item:has-text('Production')", "phone": "#side-toggle"}, go(START)),
    ("Plan", "See it in the table",
     "The row now has its dates and its float. Others see the change as soon as they open or reload this page.",
     {"laptop": [], "phone": SWIPED("[data-col=float]")}, {"laptop": ROW, "phone": f"{ROW} [data-col=need]"}, None),
]


def setup():
    tree()
    for model in ("ConsortiumTypeOverride", "ProductionList", "ProductionPlan", "ProductionCount"):
        copy_rows(model, "instance = 'dev'")
    items(*sorted({t for table in ProductionList.objects.all() for t in production.type_ids(table.rows)}))     # for the counts
    copy_rows("P6Activity", "1")
    copy_rows("P6Upload", "1")
    dev = Dev(me=["CE-coordinator", "tester"])
    dev.me.update(administrator=False, architect=False)
    return dev


def check(test, dev):
    rows = dev.newest(CE, production.list_name(CE))["rows"]
    test.assertEqual([r["type"] for r in rows], [*LISTED, WIB])
    plan = dev.newest(COLDADC, production.plan_name(COLDADC, CE))
    test.assertEqual((plan["needed"], plan["p6_needed_id"]), (1000, INSTALL))
    test.assertEqual(dev.newest(COLDADC, production.typed_name(COLDADC, CE))["spares"], 100)
