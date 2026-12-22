"""Follow the installation plan and the detector positions: dev's plan of FD-VD, and a practice item put at a position."""
from explore import positions
from walkthroughs.dev import Dev, copy_rows, items, mirror, tree
from walkthroughs.steps import click, go

TITLE = "Follow the installation plan and the detector positions"
AREA = "Production and installation"
ORDER = 2
SUMMARY = "See what is installed and what comes next, then put an item at its Detector Position."

DET = "Z00100600005"            # FD-VD Complete: it holds the plan and the positions
PART = "Z00100300057"           # PCB Segments Interface, the component of step 7 on dev
ITEM = f"{PART}-90001"
PLACE = "VOX_203NC5"
START = "/hw/dev/installation/"
POSITIONS = f"{START}{DET}/positions/"

STEP = "tr[data-kind=step][data-t='8']"
GROUP = f"tbody[data-group='7-{PART}']"

# a phone's plan moves sideways to what is clicked: a letter that does nothing brings its neighbours into view
STEPS = [
    ("Plan", "Open the plan of a detector",
     "“Installation” in the menu lists the installation plans. This is the test plan on HWDB’s dev. You can look at all of it; to put an item at a position, make your own item of “PCB Segments Interface” first. Open the plan.",
     [], None, ".hc-index td a"),
    ("Plan", "Read the steps",
     "Each numbered row is one step of the installation. “Installed” shows how many items are in place, out of how many. A ⚠ next to a component means that they cannot be counted, because the plan names no checklist for it. Click a step to see more about it.",
     [], ".in-main", f"{STEP} .cl-rowlab"),
    ("Plan", "Read one step",
     "The panel has the components of the step, what must be done before it, and how many Detector Positions are filled. For a picture of the detector, open “3D Map”.",
     [], "#in-panel", ".in-tab:has-text('3D Map')"),
    ("Plan", "Look at the map",
     "In this model of the detector a filled position is green. Only one is filled here, so it is hard to see; “Installed” below the model counts it. Drag to turn the model, and click a part to see its position and item. To see the items of the plan one by one, open “Units”.",
     [], {"laptop": ".im-left", "phone": ".im-legend span"}, ".in-tab:has-text('Units')"),
    ("Units", "Choose a component",
     "Each line is a component of the plan. Open “PCB Segments Interface” to see its items.",
     [], None, f"{GROUP} .un-tog"),
    ("Units", "Read the items",
     "Each row is an item, with its status in HWDB, its location and its position. The marked one is the practice item, and it has no position yet. Open “Detector Positions”.",
     [], f"{GROUP} tr:has-text('{ITEM}') td:first-child", ".in-tab:has-text('Detector Positions')"),
    ("Place", "Choose the kind of position",
     "The detector’s positions are in families. Most families take one component type only. “Voxel” takes any item: it is a block of space in the detector. Choose it.",
     [], None, {"laptop": ".dp-fams [data-fam=VOX]", "phone": "#dp-fam-sel"}, go(f"{POSITIONS}?fam=VOX")),
    ("Place", "Pick the place in the detector",
     "This is the detector, seen from above. Click the square where the item is. You can also type the name of a position in the field “Detector Position or item”.",
     {"laptop": [], "phone": click("#dp-planbox text:text-is('NC')")}, "#dp-planbox", "#dp-planbox .dp-pc[data-r='03'][data-b='NC']"),
    ("Place", "Pick the level",
     "Here is that place from the roof down to the floor. Click the level where the item is.",
     [], "#dp-place", f"#dp-place .dp-pc[data-id='{PLACE}']"),
    ("Place", "Check the name",
     "The full name of the position is built from your choices, with its meaning in words below. If it is right, choose “Add item”.",
     [], "#dp-read", "#dp-install"),
    ("Place", "Say which item",
     "Scan the item’s label or type its PID, as we do. “Install” writes the position to the item in HWDB.",
     [("fill", "#dp-pid", ITEM)], "#dp-pid", "#dp-dlg-ok"),
    ("Place", "The item has its position",
     "The position now lists the item. “Remove” clears a mistake. Click the PID to open the item’s page.",
     [], "#dp-state", f"#dp-state a:has-text('{ITEM}')"),
    ("Place", "See it on the item’s page",
     "“Detector Position” is now in the specifications of the item, in HWDB. Everyone who opens or scans the item sees where it is.",
     [], ".sd-item tr:has(td.k:text-is('Detector Position'))", None),
]


def setup():
    tree()
    items(PART)
    for model in ("InstallationPlan", "DetectorPositions", "InstallationMap"):
        copy_rows(model, "instance = 'dev' and part_type_id = ?", (DET,))
    copy_rows("DetectorPositionItem", "instance = 'dev' and detector = ?", (DET,))
    dev = Dev(me=["type-manager", "tester"])
    dev.own(PART, serial="PRACTICE-{}")
    dev.record(ITEM)["location"] = dev.record(ITEM)["institution"]["name"]     # a listing's row says where the item is
    mirror(dev)
    return dev


def check(test, dev):
    test.assertEqual(positions.position_of(dev.record(ITEM)), PLACE)
