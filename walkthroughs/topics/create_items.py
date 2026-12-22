"""Create items and print labels: one item by its form, five more from a sheet, labels for all six."""
from explore.models import HwdbTestEvent
from walkthroughs.dev import WAITING, Dev, _local, copy_rows, items, tree
from walkthroughs.steps import click, fill

TITLE = "Create items and print labels"
AREA = "Items"
ORDER = 1
SUMMARY = "One new item, several at once, and the sheet of labels to stick on them."

TYPE = "D00599800001"       # Test Type 001
START = f"/hw/dev/FD/FD-HD/5/998/{TYPE}/"
MANAGE = ".panel-meta a:has-text('{}')"
SERIALS = [f"PRACTICE-{n}" for n in range(1, 7)]
CSV = "Serial Number,Institution,Status,S:DATA.Batch,Comments\n" + "".join(
    f"{sn},Brookhaven National Laboratory,Waiting on QA/QC Tests,practice batch,made for practice\n" for sn in SERIALS[1:])


class Whole(Dev):
    """The snapshot lists a type's first hundred items. The page that makes an item brings the Explorer's copy up to
    date with the listing, so for that one read it gets the others too, as the local copy has them."""
    full = False

    def _answer(self, method, path, data, params):
        body = super()._answer(method, path, data, params)
        if path == f"component-types/{TYPE}/components":
            if method == "POST":
                self.full = len(self.made) == 1
            elif self.full:
                self.full, have = False, {r["part_id"] for r in body["data"]}
                with _local() as db:
                    rows = db.execute("select * from explore_hwdbcomponentevent where instance='dev' and part_type_id=?", (TYPE,)).fetchall()
                body["data"] += [{"part_id": r["part_id"], "serial_number": r["serial_number"]} for r in rows if r["part_id"] not in have]
        return body


STEPS = [
    ("One item", "Open the component type",
     "This is practice on HWDB’s dev. Every item belongs to a component type, and “Test Type 001” is there for tests. When you try it, you make items of your own. To make one, choose “New item”.",
     [], None, MANAGE.format("New item")),
    ("One item", "Fill in the item",
     "Pick the institution where the item belongs. Add the serial number if it has one. “Sub-components” would make its parts too: leave them unticked. The PID is not asked for: HWDB gives it.",
     [("select", "[name=institution_id]", "128")] + fill(serial_number=SERIALS[0], comments="made for practice"),
     ".es-card .cl-field:has([name=serial_number])", "button:has-text('Create the item')"),
    ("One item", "The new item has a PID",
     "The item is now in HWDB, and this is its page. The message at the top gives its PID. Go back to the type.",
     [], ".sd-flash", ".sd-crumbs a:nth-of-type(2)"),
    ("Several items", "Start from a sheet",
     "For several items, prepare a spreadsheet with one row for each item. Then choose “Upload sheet”.",
     [], None, MANAGE.format("Upload sheet")),
    ("Several items", "Choose the file",
     "A CSV or Excel file. A new item needs a serial number and an institution. The file is read as soon as you choose it.",
     [], None, "#su-f", [("file", "#su-f", {"name": "practice-items.csv", "mimeType": "text/csv", "buffer": CSV.encode()})] + click("#su-map h2")),
    ("Several items", "Check the columns",
     "Each column of your sheet is matched to a field of HWDB. The first row is shown to help you compare. Then press “Check”: it writes nothing.",
     [], "#su-map .su-table", "#su-map button:has-text('Check')"),
    ("Several items", "Read the plan, then upload",
     "All five rows say “create”. Nothing is in HWDB yet. This button writes them.",
     [], "#su-rows", "#su-apply"),
    ("Several items", "Five new PIDs",
     "Each row now shows “created” and its PID. Go back to the type.",
     [], "#su-rows", ".es-crumbs a:nth-of-type(2)"),
    ("Labels", "Open the labels page",
     "The new items are in the type’s list, lower on this page. Choose “Labels”.",
     [], None, "a.btn:has-text('Labels')"),
    ("Labels", "Say which items",
     "Write PIDs or serial numbers, here those of the six new items. The line under the box says how many labels you get. Next, choose a layout.",
     fill(items=", ".join(SERIALS)) + click("#lb-items-status:has-text('6')"), "#items", "#lb-pick",
     [("select", "#lb-pick", "p:QR-Letter-3x10-Avery")] + click("#lb-cap:has-text('2.625')")),
    ("Labels", "Choose the layout for your label paper",
     "Take the layout with the name of your label sheets, here Avery with 3 × 10 labels. The preview shows the first item. Then press “Download PDF”.",
     [], ".lb-row:has(#lb-pick)", "#lb-pdf", []),
    ("Labels", "Print and stick",
     "Print page 2 of the PDF on normal paper and compare it with your label sheet. If it does not fit, turn off “fit to page”. Then print page 3 on the labels. The QR code opens the item’s page in HWDB.",
     [], "#lb-prev", None),
]


def setup():
    tree()
    items(TYPE)
    copy_rows(HwdbTestEvent, "instance = 'dev' and part_type_id = ?", (TYPE,))
    dev = Whole()
    dev.me.update(administrator=False, architect=False)      # most readers are neither, and see fewer controls
    return dev


def check(test, hwdb):
    made = [hwdb.items[p]["record"] for p in hwdb.made]
    test.assertEqual(sorted(r["serial_number"] for r in made), SERIALS)
    test.assertEqual({(r["status"]["id"], r["institution"]["id"]) for r in made}, {(WAITING, 128)})
