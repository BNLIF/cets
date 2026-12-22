"""Upload a spreadsheet: items from a sheet, then their test records from another."""
from explore.models import HwdbTestEvent
from walkthroughs.dev import OWN, PASSED, WAITING, Dev, copy_rows, items, mirror, tree
from walkthroughs.steps import click

TITLE = "Upload a spreadsheet"
AREA = "Items"
ORDER = 3
SUMMARY = "Create and update many items from a CSV or Excel file, then add their test results."

TYPE = "D00599800001"       # Test Type 001: manufacturers Hajime Inc and CERN, a test QC_001
TEST = "QC_001"
FIRST = f"{TYPE}-{OWN}"
START = f"/hw/dev/FD/FD-HD/5/998/{TYPE}/"

ITEMS = ("Serial Number,Institution,Vendor,Status,S:DATA.Tray,Comments\n"
         "PRACTICE-4,Brookhaven National Laboratory,Hajime Inc,QA/QC Tests - Passed All,1,checked again\n"
         + "".join(f"PRACTICE-{n},Brookhaven National Laboratory,{m},Waiting on QA/QC Tests,2,made for practice\n" for n, m in (
             (7, "Hajime Inc"), (8, "Hajime Inc"), (9, "Hajme Inc"), (10, "CERN"), (11, "CERN"))))
TESTS = ("Serial Number,T:Length (mm),T:Surface,T:Result,Comments\n"
         + "".join(f"PRACTICE-{n},{v},clean,Passed,practice record\n" for n, v in enumerate((120.1, 119.9, 120.0, 120.2), 1)))


def sheet(name, text):
    """The upload page reads a file as soon as it is chosen, and opens the sheet's page."""
    return [("file", "#su-f", {"name": name, "mimeType": "text/csv", "buffer": text.encode()})] + click("#su-map h2")


STEPS = [
    ("Items", "Open the upload page",
     "This is practice on HWDB’s dev, with items made for it. When you try it, use serial numbers of your own. Start on the page of the component type: all rows of a sheet must be of this type. Choose “Upload sheet”.",
     [], None, ".panel-meta a:has-text('Upload sheet')"),
    ("Items", "Choose your file",
     "A CSV or Excel file, one row for each item, column names in the first row. “File formats and schemas” below describes the columns. The file is read as soon as you choose it.",
     [], "details.su-doc", "#su-f", sheet("practice-tray-2.csv", ITEMS)),
    ("Items", "Match the columns",
     "Known column names are matched for you. “Vendor” was not known: it says “— not used —”, so it would be left out. Choose its field.",
     [], "#su-map .su-table", "[data-col='Vendor']", [("select", "[data-col='Vendor']", "manufacturer")]),
    ("Items", "Check before you write",
     "Now every column has a field. Press “Check”. It compares each row with HWDB and writes nothing.",
     [], "tr:has([data-col='Vendor'])", "#su-map button:has-text('Check')"),
    ("Items", "Read the plan",
     "A serial number that HWDB does not have becomes a new item. One that it has is updated, and “Changes” says how. One row has a problem: the manufacturer’s name is misspelled. It is skipped. Upload the others.",
     [], "#su-rows", "#su-apply"),
    ("Items", "See the result",
     "Each row shows what was done and its PID. Correct the problem row in your sheet and upload the file again later: rows already in HWDB are not created twice. Now go on to test results.",
     [], "#su-rows", "a:has-text('Other uploads')"),
    ("Tests", "Choose a sheet of tests",
     "Test results go through the same page. Your earlier uploads are listed here for 3 days. Choose the second file.",
     [], ".su-jobs", "#su-f", sheet("practice-tests-tray-1.csv", TESTS)),
    ("Tests", "Name the test",
     "Columns that start with “T:” are test values, so the page has chosen “test records”. Type the name of the test. Each row becomes one record on an item that is already in HWDB. Then press “Check”.",
     [("fill", "#su-test-name", TEST)], ".cl-field:has(#su-test-name)", "#su-map button:has-text('Check')"),
    ("Tests", "Upload the records",
     "Four records are ready. Look at the values under “Changes”, then upload.",
     [], "#su-rows", "#su-apply"),
    ("Tests", "Open an item to verify",
     "All four are posted. A PID opens the item in a new tab.",
     [], "#su-rows", f"#su-rows a:has-text('{FIRST}')"),
    ("Tests", "The test is on the item",
     "“Tests” now has the new record, with today’s date. “JSON” shows its values.",
     [], ".sd-card:has(h2:has-text('Tests'))", None),
]


def setup():
    tree()
    items(TYPE)
    copy_rows(HwdbTestEvent, "instance = 'dev' and part_type_id = ?", (TYPE,))
    dev = Dev()
    dev.me.update(administrator=False, architect=False)      # most readers are neither, and see fewer controls
    maker = next(m for m in dev.type(TYPE)["record"]["manufacturers"] if m["name"] == "Hajime Inc")
    dev.own(TYPE, 6, serial="PRACTICE-{}", status=WAITING, specs={"DATA": {"Tray": 1}}, manufacturer=maker, comments="made for practice")
    mirror(dev)
    return dev


def check(test, hwdb):
    made = {hwdb.items[p]["record"]["serial_number"]: hwdb.items[p] for p in hwdb.made}
    test.assertEqual(sorted(made), sorted(f"PRACTICE-{n}" for n in (1, 2, 3, 4, 5, 6, 7, 8, 10, 11)))
    test.assertEqual(made["PRACTICE-4"]["record"]["status"]["id"], PASSED)
    test.assertEqual(made["PRACTICE-10"]["record"]["manufacturer"]["name"], "CERN")
    test.assertEqual(hwdb.items[FIRST]["tests"][0]["test_data"], {"DATA": {"Length (mm)": 120.1, "Surface": "clean", "Result": "Passed"}})
    test.assertEqual(sum(len(x["tests"]) for x in made.values()), 4)
