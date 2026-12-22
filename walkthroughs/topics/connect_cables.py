"""Connect a cable: one END at a flange, the other at the next."""
from types import SimpleNamespace

from django.conf import settings

from walkthroughs.dev import Dev, items, mirror, tree

TITLE = "Connect cables"
AREA = "Items"
ORDER = 5
SUMMARY = "Record both ends of a cable: which item each one plugs into, and where."

FLANGE_T, CABLE_T = "Z00100300037", "Z00100300033"      # HVS Test Flange 9 connx B, Camera cable (DB25)
ONE, TWO = f"{FLANGE_T}-90001", f"{FLANGE_T}-90002"
CABLE = f"{CABLE_T}-90001"
A, B = "CameraDB25-A:1", "CameraDB25-B:1"
AT = "Cold Camera"
START = f"/hw/dev/part/{ONE}/"


def ROW(position):
    return f".cc-table tr:has(.cc-pos:text-is('{position}'))"


def NAME(end):
    return [("fill", "#cc-c-pid", CABLE), ("press", "#cc-c-pid", "Tab"), ("check", f"#cc-c-ends input[value='{end}']", None)]


STEPS = [
    ("First end", "Open the item the cable plugs into",
     "This is practice on HWDB’s dev, with two flanges and a cable made for it: make your own when you try it. A cable is connected from the item it plugs into, not from its own page. Choose “Cable connections”.",
     [], None, "a.pk-link:has-text('Cable connections')"),
    ("First end", "Find the position",
     "There is one line for each position that takes a cable. This type also has a picture with the same numbers. Choose “Connect” at “Cold Camera”, on the line or by its number.",
     [], ROW(AT), f"[data-connect='{AT}']"),
    ("First end", "Name the cable and its end",
     "Scan the cable’s label, type its PID, or choose it from “List”. Then choose the connector that is plugged in here, written END : connector. “Connect” writes it to HWDB.",
     NAME(A), "#cc-connect .cc-db", "#cc-c-go"),
    ("Other end", "Go to the item at the other end",
     "The line says “Connected”, but the other side is “not connected yet”. Scan or type the PID of the item at the other end, then “Open”.",
     [("fill", "#cc-pid", TWO)], ROW(AT), "#cc-form button[type=submit]"),
    ("Other end", "Connect there too",
     "The page now works from the second flange. Nothing is connected here yet. Choose “Connect” at its “Cold Camera”.",
     [], ROW(AT), f"[data-connect='{AT}']"),
    ("Other end", "Give the same cable",
     "Enter the same cable PID. The first connector is in use, so only the other one can be chosen. Then “Connect”.",
     NAME(B), "#cc-connect .cc-db", "#cc-c-go"),
    ("Label", "Save where the item is",
     "The cable is now “Installed”: all its connectors are connected. Type the place of this item in “Device location” and “Save”. The label of the cable is made from the location and position at each end.",
     [("fill", "#cc-loc", "PRACTICE-2")], "form:has(#cc-loc) .cc-in", "[name=set_location]"),
    ("Label", "Look at the connection",
     "The label is complete. “Print” makes a sticker of it for the cable. Choose “View” to see the whole connection.",
     [], ROW(AT), f"{ROW(AT)} button:has-text('View')"),
    ("Label", "Both sides are recorded",
     "The label, this side and the other side, each with its item, position and connector. The page of the first flange shows the same cable.",
     [], "dialog[open] .cc-db", None),
]


class Pictured(Dev):
    """The snapshot leaves pictures out. This type's is the file that was uploaded to it, kept beside the spike that did."""

    def get_image_response(self, image_id):
        row = next(r for r in self.type(FLANGE_T)["images"] if r["image_name"].startswith("ChecklistImage_"))
        if str(image_id) != str(row["image_id"]):
            return super().get_image_response(image_id)
        body = (settings.BASE_DIR / ".idea/spike/cabling-mock/flange37-mock.png").read_bytes()
        return SimpleNamespace(content=body, headers={"Content-Type": "image/png"}, status_code=200, ok=True,
                               iter_content=lambda *a, **k: iter([body]))


def setup():
    dev = Pictured()
    tree()
    items(CABLE_T, FLANGE_T)
    dev.own(FLANGE_T, serial="PRACTICE-FLANGE-1", specs={"DATA": {"Device location": "PRACTICE-1"}})
    dev.own(FLANGE_T, first=90002, serial="PRACTICE-FLANGE-2")
    dev.own(CABLE_T, serial="PRACTICE-CABLE-{}")
    mirror(dev)
    return dev


def check(test, dev):
    for flange, end in ((ONE, A), (TWO, B)):
        test.assertEqual([(s["functional_position"], s["part_id"]) for s in dev.item(flange)["subcomponents"]], [(AT, f"{CABLE}.{end}")])
    test.assertEqual(dev.record(TWO)["specifications"][-1]["DATA"]["Device location"], "PRACTICE-2")
