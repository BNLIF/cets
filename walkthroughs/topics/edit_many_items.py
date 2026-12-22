"""Edit many items at once: a status by a list of items, a manufacturer by a rule."""
from explore.models import HwdbTestEvent
from walkthroughs.dev import OWN, UNKNOWN, WAITING, Dev, copy_rows, items, mirror, tree
from walkthroughs.steps import fill, pick

TITLE = "Edit many items at once"
AREA = "Items"
ORDER = 4
SUMMARY = "Set a status, a flag, a manufacturer or a comment on many items in one go."

TYPE = "D00599800001"       # Test Type 001
START = f"/hw/dev/FD/FD-HD/5/998/{TYPE}/"
FIRST, OUT, LAST = (f"{TYPE}-{OWN + n}" for n in (0, 6, 11))
PREVIEW, APPLY = "button:has-text('Preview')", "#ie-apply"

STEPS = [
    ("By list", "Open the edit page",
     "This is practice on HWDB’s dev, with twelve items made for it. Their status is “Unknown”, and the Explorer does not let you link such items. When you try it, edit only items of your own. Choose “Edit items”.",
     [], None, ".panel-meta a:has-text('Edit items')"),
    ("By list", "Say which items",
     f"Paste PIDs or serial numbers, or write a range: {OWN}..{OWN + 11} is our twelve items. A range takes every item in it, also those of other people. Then choose the new status under “Set”.",
     fill(items=f"{OWN}..{OWN + 11}"), "#items", "#ie-status", pick("status", str(WAITING))),
    ("By list", "Preview the change",
     "What you leave blank stays as it is. Press “Preview”: it lists the items and writes nothing.",
     [], ".cl-field:has(#ie-status)", PREVIEW),
    ("By list", "Leave one out",
     f"Read the list before you go on. All twelve are ticked. Say that item {OUT} must keep its status: remove its tick.",
     [], ".ie-summ", f"tr:has-text('{OUT}') .ie-pick"),
    ("By list", "Apply",
     "The row is crossed out and the button now says 11 items. This button writes to HWDB.",
     [], f"tr:has-text('{OUT}')", APPLY),
    ("By list", "Done",
     "“Updated 11 of 11 items” means that HWDB has the new status. Go back for a second change.",
     [], "#ie-prog", "#ie-back"),
    ("By rule", "Select by a rule",
     "Leave “Items” empty and use “Match” to select every item of the type that fits. Here: serial numbers that start with PRACTICE-A (the sign ^ means “starts with”). Then choose what to set.",
     fill(f_sn="^PRACTICE-A"), ".cl-field:has(#ie-fsn)", "#ie-manufacturer", pick("manufacturer", "Hajime Inc")),
    ("By rule", "Preview again",
     "The manufacturer is chosen. You can set several fields at the same time.",
     [], ".cl-field:has(#ie-status)", PREVIEW),
    ("By rule", "Check, then apply",
     "The rule found eight items. The line “Match” repeats your rule. Make sure that no other item is in the list, then apply.",
     [], ".ie-summ", APPLY),
    ("By rule", "Open an item to verify",
     "The page says how many were updated. The table still shows the values from before. A PID opens the item in a new tab.",
     [], "#ie-prog", f".ie-table a:has-text('{FIRST}')"),
    ("By rule", "Both changes are there",
     "The item has its new status and its manufacturer. Everything else is as it was.",
     [], ".sd-card:has(.sd-item)", None),
]


def setup():
    tree()
    items(TYPE)
    copy_rows(HwdbTestEvent, "instance = 'dev' and part_type_id = ?", (TYPE,))
    dev = Dev()
    dev.me.update(administrator=False, architect=False)      # most readers are neither, and see fewer controls
    dev.own(TYPE, 8, serial="PRACTICE-A{}", status=UNKNOWN, comments="made for practice")
    dev.own(TYPE, 4, first=OWN + 8, serial="PRACTICE-B{}", status=UNKNOWN, comments="made for practice")
    mirror(dev)
    return dev


def check(test, hwdb):
    recs = {p: hwdb.items[p]["record"] for p in hwdb.made}
    test.assertEqual((len(recs), max(recs)), (12, LAST))
    test.assertEqual({p for p, r in recs.items() if r["status"]["id"] == UNKNOWN}, {OUT})
    test.assertEqual([(r["manufacturer"] or {}).get("name") for r in recs.values()], ["Hajime Inc"] * 8 + [None] * 4)
    test.assertEqual({r["comments"] for r in recs.values()}, {"made for practice"})
