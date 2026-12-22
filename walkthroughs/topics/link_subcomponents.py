"""Link sub-components into an item that is not a shipping box."""
from walkthroughs.dev import Dev, items, mirror, tree
from walkthroughs.steps import fill

TITLE = "Link sub-components into an item"
AREA = "Items"
ORDER = 2
SUMMARY = "Say in HWDB what an item is made of, each part in its own position."

ITEM_T, PANEL_T, PART_T = "D00599800001", "D00599800002", "D00599800003"      # Test Type 001, 002, 003
ITEM, PANEL = f"{ITEM_T}-90001", f"{PANEL_T}-90001"
PARTS = [f"{PART_T}-{n}" for n in range(90001, 90005)]
START = f"/hw/dev/part/{ITEM}/"
LIST = f".pk-group:has([id='c-{PARTS[0]}'])"


def ROW(position):
    return f".pk-contents tr:has(td:text-is('{position}'))"


STEPS = [
    ("Link", "Open the item to link into",
     "This is practice on HWDB’s dev, with items made for it. When you try it, make your own items of “Test Type 001”, “002” and “003”. The “Assembly” table is empty: nothing is linked yet. Choose “Link items…”.",
     [], None, "a:has-text('Link items…')"),
    ("Link", "Tick the items in the list",
     "Only free items with a status that allows linking are listed, one list for each type. New ones are at the end. Tick two and choose “Add to item”. They go to the first free positions, in order of name.",
     [("check", f"[id='c-{p}']", None) for p in PARTS[:2]], f"{LIST} .pk-scroll", f"{LIST} .pk-submit"),
    ("Link", "Link one at an exact position",
     "The two items are linked. When the position matters, type or scan the PID on the line of that position, then “Link here”.",
     [("fill", "[name='pid-U N EW']", PARTS[2])], ROW("U N EW"), f"{ROW('U N EW')} button:has-text('Link here')"),
    ("Correct", "Move an item to another position",
     "This item is really in “Top S FC”. Pick the right position in “move to…”. The change is written to HWDB as soon as you pick it.",
     [], ROW("U N EW"), "[name='to-U N EW']", [("select", "[name='to-U N EW']", "Top S FC")]),
    ("Correct", "Take out a wrong item",
     "Suppose that the item in “Top N FC” belongs somewhere else. “Unlink” takes it out, and its position is free again. The item itself is not deleted.",
     [], ROW("Top N FC"), f"{ROW('Top N FC')} button:has-text('Unlink')"),
    ("Correct", "Add several by PID",
     "If you have the PIDs, type or scan them here, with a space or a comma between them. They can be of different types. Each item goes to a free position that takes its type.",
     fill(manual=f"{PARTS[3]}, {PANEL}"), ".pk-manual", ".pk-group:has(.pk-manual) .pk-submit"),
    ("Check", "Compare with the real item",
     "Four of the six positions are filled. A position may stay empty. When the table is right, go back to the item’s page.",
     [], ".pk-contents", ".pk-crumbs a:nth-of-type(2)"),
    ("Check", "See the assembly",
     "The item’s page now lists every linked item with its position. Open one of them.",
     [], ".sd-card:has(.asm-table)", f".asm-table a:text-is('{PARTS[0]}')"),
    ("Check", "The link shows on both sides",
     "The page of the sub-component says which item it is inside, and at which position.",
     [], "tr:has(td.k:text-is('Inside'))", None),
]


def setup():
    dev = Dev()
    tree()
    items(PANEL_T, PART_T)
    dev.own(ITEM_T, serial="PRACTICE-{}")
    dev.own(PANEL_T, serial="PRACTICE-PANEL-{}")
    dev.own(PART_T, 4, serial="PRACTICE-PART-{}")
    mirror(dev)
    return dev


def check(test, dev):
    held = {s["functional_position"]: s["part_id"] for s in dev.item(ITEM)["subcomponents"]}
    test.assertEqual(held, {"Test Panel 1": PANEL, "Test Panel 2": PARTS[0], "Top N FC": PARTS[3], "Top S FC": PARTS[2]})
