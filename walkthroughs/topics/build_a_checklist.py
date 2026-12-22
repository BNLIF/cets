"""Build a checklist: a short practice form on Test Type 001, from an empty editor to its form, and retired again."""
import json

from walkthroughs.dev import Dev, copy_rows, items, mirror, tree
from walkthroughs.steps import click, press

TITLE = "Build a checklist"
AREA = "Checklists"
ORDER = 2
SUMMARY = "Make a form for the items of a component type in the checklist editor, save it, and see where users find it."

TYPE = "D00599800001"          # Test Type 001
ITEM = f"{TYPE}-90001"
NAME, TEST = "Practice", "Practice checklist"
START = f"/hw/dev/FD/FD-HD/5/998/{TYPE}/"


def SEC(n):
    return f"#clc-sections > .clc-sec:nth-of-type({n})"


def FLD(s, n):
    return f"{SEC(s)} .clc-fields > .clc-fld:nth-of-type({n})"


def field(s, n, kind, label, **more):
    """A field's type, label and the rest, by the editor's class names; then wait until the preview has it,
    by a key pressed on the preview's own field."""
    f = FLD(s, n)
    return ([("select", f"{f} .ff-type", kind), ("fill", f"{f} .ff-label", label)]
            + [("fill", f"{f} .ff-{k}", v) for k, v in more.items()]
            + press(f"#clc-preview .cl-field[data-label='{label}']", "Shift"))


def untick(*names):
    return [step for n in names for step in click(f"#f-itemf [value={n}]")]


STEPS = [
    ("Create", "Open the editor",
     "A checklist is a form for all items of one component type. This is practice on HWDB’s dev, on a test type: what you save there is seen by others, so we retire it at the end. On the “Manage” line, choose “Edit checklists”.",
     [], None, "a:has-text('Edit checklists')"),
    ("Create", "Name the checklist",
     "“Name” is the link that users see, “Title” the heading of the form. HWDB keeps each submission as a test of the “Test type”, so it is required. “Start from” offers examples, but here we add our own fields.",
     [("fill", "#f-name", NAME), ("fill", "#f-title", "Practice reception"), ("fill", "#f-ttn", TEST),
      ("fill", "#f-instr", "Practice only. Please do not fill this in.")],
     "#clc-top", f"{SEC(1)} .clc-addf"),
    ("Fields", "The first field",
     "Give the section a title. Then choose the type of the field, here “date/time”, and write its label. “Live preview” shows the form as users will see it.",
     [("fill", f"{SEC(1)} .fs-title", "On arrival")] + field(1, 1, "datetime", "Received on"),
     FLD(1, 1), f"{SEC(1)} .clc-addf"),
    ("Fields", "A check",
     "A field of type “check” is answered with ✓ or ✗. Keep the label short: the line under it takes a longer explanation. Then add a section.",
     field(1, 2, "check", "Packaging intact", desc="no dents, the seal is not broken"), FLD(1, 2), "#clc-addsec"),
    ("Fields", "A second section",
     "Sections divide a long form, and users can fold them. Give this one a title and add a field to it.",
     [("fill", f"{SEC(2)} .fs-title", "Measurements")], f"{SEC(2)} .fs-title", f"{SEC(2)} .clc-addf"),
    ("Fields", "A number with limits",
     "Write the units, the nominal value and the tolerance. A value outside the limits turns red as it is typed. It can still be submitted.",
     field(2, 1, "number", "Length", units="mm", nominal="100", tol="0.5"), FLD(2, 1), f"{SEC(2)} .clc-addf"),
    ("Fields", "A photo, and the whole form",
     "The last field is of type “photo”: users take or choose a picture. The form is now complete in the preview. To change a field, click it here, and the editor goes to it.",
     field(2, 2, "photo", "Photo"), "#clc-preview", "#clc-preview .cl-field[data-label='Packaging intact'] .cl-lab"),
    ("Save", "Choose the item fields",
     "The form can also change HWDB’s own fields of the item. All are ticked at first. Untick what this checklist should not touch.",
     untick("manufacturer", "is_installed", "qaqc_uploaded", "certified_qaqc", "serial_number"),
     "#f-itemf", "#f-itemf label:has([value=test_comments])"),
    ("Save", "Save the checklist",
     "Look at the preview once more, then save. Until now, nothing was written to HWDB.",
     [], None, "#clc-save .ec-save"),
    ("Save", "It is in HWDB",
     "The checklist is saved on the component type. You can change it and save again: the newest version is used, and HWDB keeps the older ones. Go back to the type’s page.",
     [], ".ec-flash.success", ".ec-crumbs a:nth-of-type(2)"),
    ("Use", "Where users find it",
     "The checklist is now on the “Checklists” line of the type’s page. It is also on the page of every item of this type. Open it.",
     [], None, f"#cl-names-dd a:text-is('{NAME}')"),
    ("Use", "Choose an item",
     "Users come to this page first, and scan, type or choose an item. “Bookmark” lists the checklist on their own profile page. Type a PID and open the checklist.",
     [("fill", "#clp-pid", ITEM)], "#clp-pid", ".clp-form button:has-text('Open checklist')"),
    ("Use", "The form is ready",
     "This is what users fill in, on a computer, a tablet or a phone. Try a new checklist yourself before you tell others. “Edit checklist” brings you back to the editor.",
     [], "#cl-form", "a:has-text('Edit checklist')"),
    ("Retire", "Retire the practice checklist",
     "A checklist cannot be deleted, because HWDB keeps every version. It can be hidden: on the “Retired” line, tick “hidden from item pages”.",
     [], None, "label:has(#f-retired)"),
    ("Retire", "Save it again",
     "The change counts only once it is saved. This adds a new version to the ones HWDB keeps.",
     [], None, "#clc-save .ec-save"),
    ("Retire", "It is hidden",
     "In this list the name is crossed out: users no longer see the checklist on the pages of the type and its items. To bring it back, open it here, untick “hidden from item pages” and save.",
     [], ".ec-card:has(.clc-chips)", None),
]


def setup():
    dev = Dev()
    tree()
    dev.own(TYPE, serial="PRACTICE-{}")
    items(TYPE)
    copy_rows("HwdbTestEvent", "instance = 'dev' and part_type_id = ?", (TYPE,))
    mirror(dev)
    return dev


def check(test, dev):
    """Two versions on the type, the same form, the newest retired."""
    first, last = [json.loads(dev.files[r["image_id"]]) for r in dev.type(TYPE)["images"] if r["image_name"] == f"Checklist_{TYPE}_{NAME}.json"]
    test.assertEqual(first["test_type_name"], TEST)
    test.assertEqual([(s["title"], [f["label"] for f in s["fields"]]) for s in first["sections"]],
                     [("On arrival", ["Received on", "Packaging intact"]), ("Measurements", ["Length", "Photo"])])
    test.assertEqual(sorted(first["item_fields"]), ["item_comments", "location", "status"])
    test.assertEqual(last, {**first, "retired": True})
