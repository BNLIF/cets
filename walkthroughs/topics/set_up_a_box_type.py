"""Set up a shipping box type: clone the one that is nearly right, add its positions, make the first box."""
import copy
import re

from django.utils import timezone

from explore.models import HierarchyNode
from walkthroughs.dev import ME, Dev, NotInSnapshot, copy_rows, items, tree
from walkthroughs.steps import day

TITLE = "Set up a shipping box type"
AREA = "Shipping"
ORDER = 2
SUMMARY = "Make a type for a new kind of box, say what it can hold, and make the first box."

BOX_T = "D00599800007"          # Test Type 007
NEW_T = "D00599890001"          # HWDB has no such type: a real one would get the next free number
FEB_T, PARTS_T = "D05700300001", "D00599800002, D00599800003"
NEW_BOX = f"{NEW_T}-00001"
NAME = "Practice box (large)"
START = f"/hw/dev/browse/?node={BOX_T}"
ADD = "form:has([name=count])"
CLONE = "form:has([value=clone])"
CLASS = "form.type-class select"

STEPS = [
    ("New type", "Start from a type that is close",
     "This one is to read, not to try, unless you really need a new type: a type cannot be deleted from HWDB, dev included. We want a box like “Test Type 007” that holds more. Choose “Edit” on the “Subcomponents” line, which only HWDB administrators and architects see.",
     [], None, "a[href*='/box-type/']"),
    ("New type", "Clone it into a new type",
     "The new type gets the same positions, specifications, manufacturers and roles. The old type and its boxes stay as they are. Check the name well, then create. This needs the architect flag.",
     [("fill", f"{CLONE} [name=new_name]", NAME), ("fill", f"{CLONE} [name=comments]", "Practice")],
     f"{CLONE} .bt-grid", f"{CLONE} .pk-submit"),
    ("New type", "Open the new type",
     "HWDB made the type and gave it an ID. You are still on the page of the old type. Type the new ID in the search box and choose the type.",
     [("fill", "#eh-find-q", NEW_T)], "#eh-find-menu", "#eh-find-menu a.eh-find-row"),
    ("New type", "Say that it is a box",
     "The Explorer does not know yet that items of this type are boxes. Choose “shipping container”. Then its boxes get the packing page, the shipping checklists and a place under “Shipments”.",
     [], None, CLASS, [("select", CLASS, "shipping")]),
    ("Positions", "Open the positions",
     "The page now has a “Shipments” part. Next, the positions of the new type. Choose “Edit” again.",
     [], None, "a[href*='/box-type/']"),
    ("Positions", "Add several positions",
     "The clone has FEB1 and FEB2. Ask for four more with the name “FEB”, and they are numbered on: FEB3 to FEB6. The accepting type says which items can be linked there. This needs the administrator flag.",
     [("fill", f"{ADD} [name=name]", "FEB"), ("fill", f"{ADD} [name=count]", "4"), ("fill", f"{ADD} [name=child_type]", FEB_T)],
     f"{ADD} .bt-grid", f"{ADD} .pk-submit"),
    ("Positions", "Add one with its own name",
     "One position alone keeps the name exactly as you type it. With several types, separated by commas, it takes an item of any of them.",
     [("fill", f"{ADD} [name=name]", "Spare part"), ("fill", f"{ADD} [name=count]", "1"), ("fill", f"{ADD} [name=child_type]", PARTS_T)],
     f"{ADD} .bt-grid", f"{ADD} .pk-submit"),
    ("Positions", "Check the list",
     "Twelve positions. Correct a mistake now with “Save” or “Delete”: HWDB refuses to rename or delete a position while an item is linked in it. Then go to the type’s page.",
     [], ".pk-group:has(.pk-scroll)", ".pk-crumbs a:nth-of-type(2)"),
    ("First box", "Open “New box”",
     "The new type has no boxes yet. Open “New box”.",
     [], None, "#newbox-pane summary"),
    ("First box", "Make the box in HWDB",
     "Pick the institution where the box is. The serial number and the comments are optional. “Mint in HWDB” asks HWDB for a new PID.",
     [("select", "#newbox-pane [name=institution_id]", "128"), ("fill", "#newbox-pane [name=serial_number]", "PRACTICE-BOX-1")],
     "#newbox-pane .nb-form", "#newbox-pane .nb-form button[type=submit]"),
    ("First box", "The box is ready to pack",
     "The new box has its own PID and twelve empty positions. Next, print its label and pack it. See the walkthrough “Pack, ship and receive a box”.",
     [], ".sd-card:has(a:has-text('Add items…'))", None),
]


class Types(Dev):
    """dev, and one type more once it is made."""

    def type_name(self, t):
        return self.types[t]["record"]["name"] if t == NEW_T else super().type_name(t)

    def _answer(self, method, path, data, params):
        if method == "POST" and (m := re.fullmatch(r"component-types/(\w)/(\d+)/(\d+)", path)):
            old = self.type(BOX_T)["record"]
            self.types[NEW_T] = {"tests": [], "images": [], "rows": [], "total": 0, "record": {
                **copy.deepcopy(old), "part_type_id": NEW_T, "id": 990001, "name": data["name"], "comments": data["comments"],
                "full_name": f"{old['full_name'].rsplit('.', 1)[0]}.{data['name']}", "created": day(0), "creator": dict(ME),
                "connectors": dict(data["connectors"]), "roles": [], "manufacturers": [], "properties": {}}}
            return {"status": "OK", "part_type_id": NEW_T, "data": "Created"}
        if method == "PATCH" and path == f"component-types/{NEW_T}":
            old, new = self.type(BOX_T)["record"], self.types[NEW_T]["record"]
            new["roles"] = [r for r in old["roles"] if r["id"] in data["roles"]]
            new["manufacturers"] = [m for m in old["manufacturers"] if m["id"] in data["manufacturers"]]
            new["properties"] = {"specifications": [data["properties"]["specifications"]]}
        if method == "GET" and path == f"component-types/{BOX_T}" and NEW_T in self.types:
            # as if its page had been opened once: the first time it reads the type from HWDB, and reloads
            HierarchyNode.objects.filter(part_type_id=NEW_T).update(tests_synced_at=timezone.now(), shipments_synced_at=timezone.now())
        return super()._answer(method, path, data, params)


def setup():
    dev = Types()
    tree()
    if HierarchyNode.objects.filter(part_type_id=NEW_T).exists():
        raise NotInSnapshot(f"{NEW_T} is a real type now: take another number")
    items(BOX_T)
    copy_rows("ShipmentItem", "instance = 'dev' and part_type_id = ?", (BOX_T,))
    copy_rows("HwdbTestEvent", "instance = 'dev' and part_type_id = ?", (BOX_T,))
    return dev


def check(test, dev):
    old, new = dev.type(BOX_T)["record"], dev.type(NEW_T)["record"]
    test.assertEqual(new["connectors"], {**old["connectors"], **{f"FEB{n}": FEB_T for n in range(3, 7)}, "Spare part": PARTS_T.replace(" ", "")})
    test.assertEqual((len(old["connectors"]), new["roles"]), (7, old["roles"]))      # the old type kept its shape
    test.assertEqual((dev.made, dev.record(NEW_BOX)["serial_number"]), ([NEW_BOX], "PRACTICE-BOX-1"))
