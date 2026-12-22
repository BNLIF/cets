"""Find an item and read its page: through the tree, by its type's name, by its PID. Read-only, real items of dev."""
import io

from PIL import Image

from explore.models import HwdbTestEvent
from walkthroughs.dev import Dev, copy_rows, items, snapshot, tree

TITLE = "Find an item and read its page"
AREA = "Getting around"
ORDER = 2
SUMMARY = "Through the tree, by the name of its type, or by its PID. Then what its page tells you."

FEMB_T, LARASIC_T = "D08100400001", "D08100100001"
FEMB, CHIP = f"{FEMB_T}-00142", f"{LARASIC_T}-00100"
START = "/hw/dev/"
FOUND = ".eh-find-row:has-text('{}')"


def search(text):
    return [("fill", "#eh-find-q", text), ("click", "#eh-find-q", None)]


STEPS = [
    ("Browse", "Open the tree",
     "This is the first page of dev. The items shown here exist in it, so you can follow every step yourself. All hardware is in this tree: the system, then the subsystem, then the type. Click “FEMB” to open it.",
     [], None, ".tr-row--sub:has-text('(81.4)')"),
    ("Browse", "Choose the type",
     "A type is a kind of hardware, and an item is one piece of it. The number on the right is how many items HWDB has. Click the type to open its page.",
     [], None, f"a.tr-row--type:has-text('{FEMB_T}')"),
    ("Browse", "Choose the item",
     "The type’s page has its facts, its charts and, below them, the list of its items. Each row is one item. The PID opens the item in a new tab.",
     [], ".ship-table", f".ship-table a:has-text('{FEMB}')"),
    ("Read", "The facts",
     "“Item” has the serial number, the status, the QA/QC flags, the institution and the manufacturer. The card “DATA” has what the consortium wrote about the item. A long list is folded: open the rest.",
     [], ".sd-card:has(.sd-item)", ".sd-fold summary"),
    ("Read", "What it is made of",
     "“Assembly” lists the sub-components, each with its position and status. This FEMB has 18 chips. “Trace parts” shows them as a tree.",
     [], ".sd-card:has(.asm-table)", "a:has-text('Trace parts')"),
    ("Read", "The parts as a tree",
     "The item is on top, its parts are below it. An arrow opens what a part is linked to. Go back to the item’s page.",
     [], None, f"a[href$='/part/{FEMB}/']"),
    ("Read", "Where it is",
     "“Location timeline” lists where the item has been, the newest place at the top. This one went from Brookhaven to Louisiana. Next, find an item without the tree: click in “Search…”.",
     [], ".sd-card:has(h2:has-text('Location timeline'))", "#eh-find-q", []),
    ("Search", "Search by name",
     "The search box is on every page. Type a part of the name. The types that fit are under “Component types”, with their system. Click one to open its page.",
     search("LArASIC"), "#eh-find-q", FOUND.format(LARASIC_T)),
    ("Search", "The type’s page",
     "It is the same kind of page as from the tree. To go to one item directly, click in the search box again.",
     [], ".page-title", "#eh-find-q", []),
    ("Search", "Search by PID",
     "Type the PID, which is printed on the item’s label, or the serial number. Click the result.",
     search(CHIP), "#eh-find-q", FOUND.format(CHIP)),
    ("Search", "What it is inside",
     "This is the page of one chip. “Inside” says which item holds it, and at which position. A click there goes up to that item.",
     [], "tr:has(#pd-inside)", None),
]


class Photos(Dev):
    """The snapshot has the names of an item's photos and not the photos: a plain grey one stands for each."""

    def get_image_response(self, image_id):
        if str(image_id) not in self.files and str(image_id) not in snapshot()["files"]:
            grey = io.BytesIO()
            Image.new("RGB", (320, 320), "#b9b6ad").save(grey, "JPEG")
            self.files[str(image_id)] = grey.getvalue()
        return super().get_image_response(image_id)


def setup():
    tree()
    items(FEMB_T, LARASIC_T)
    copy_rows(HwdbTestEvent, "instance = 'dev' and part_type_id in (?, ?)", (FEMB_T, LARASIC_T))
    dev = Photos()
    dev.me.update(administrator=False, architect=False)      # most readers are neither, and see fewer controls
    return dev


def check(test, hwdb):
    """Read-only: the pages did read the item and the chip, and nothing was written."""
    test.assertLessEqual({FEMB, CHIP}, set(hwdb.items))
    test.assertEqual(hwdb.made, [])
