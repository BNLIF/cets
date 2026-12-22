"""Fill a checklist, scanning with a phone: the checklist of the sandbox type PCB Segments Interface."""
import io

from walkthroughs.dev import Dev, copy_rows, items, mirror, tree
from walkthroughs.steps import click, day, fill, go

TITLE = "Fill a checklist, scanning with a phone"
AREA = "Checklists"
ORDER = 1
SUMMARY = "Open the checklist of an item, scan a PID into it with your phone, add a photo and submit."

SEG_T, BATCH_T = "Z00100300057", "Z00100100065"
SEG, BATCH = f"{SEG_T}-90001", f"{BATCH_T}-90001"
NAME, TEST = "PCB_Segments_Interface", "PCB Segments Interface"
START = f"/hw/dev/Z/1/3/{SEG_T}/"
FORM = f"/hw/dev/part/{SEG}/checklist/{NAME}/"


def FIELD(label):
    return f"#cl-form .cl-field[data-label='{label}']"


def SECTION(title):
    return f"#cl-form .cl-sec[data-title='{title}']"


def PASS(label):
    return click(f"{FIELD(label)} .cl-tri-opt.ok input")


def CELL(n):
    return f"{FIELD('Thickness measurements')} td:nth-of-type({n}) input"


def photo():
    """A drawing of a board, in place of a photo."""
    from PIL import Image, ImageDraw
    im = Image.new("RGB", (900, 560), "#b9b3a4")
    d = ImageDraw.Draw(im)
    d.polygon([(110, 90), (790, 90), (720, 470), (110, 470)], fill="#2f7d4f", outline="#1c5133")
    for y in range(115, 455, 16):
        d.line((135, y, 700, y), fill="#d9b25a", width=5)
    for x, y in ((128, 108), (770, 108), (128, 452), (706, 452)):
        d.ellipse((x - 9, y - 9, x + 9, y + 9), fill="#b9b3a4")
    out = io.BytesIO()
    im.save(out, "JPEG", quality=88)
    return out.getvalue()


PHOTO = [("file", f"{FIELD('Photo 1')} input[type=file]", {"name": "practice.jpg", "mimeType": "image/jpeg", "buffer": photo()})]

STEPS = [
    ("Open", "Start from the type’s page",
     "This is practice on HWDB’s dev, with an item made for it. When you try it, make your own item of this type. A checklist belongs to a component type: choose it on the “Checklists” line.",
     [], None, f"#cl-names-dd a:has-text('{NAME}')"),
    ("Open", "Say which item",
     "Scan or type the item’s PID and choose “Open checklist”, or choose a row below. The table shows which items already have this checklist.",
     fill(pid=SEG), "#clp-pid", ".clp-form button:has-text('Open checklist')"),
    ("Scan", "Ask for the phone",
     "The first field takes the PID of the batch that this item comes from. “Scan” uses the camera of this device. To use your phone instead, choose “Phone”.",
     [], FIELD("PCB Batch PID"), f"{FIELD('PCB Batch PID')} .cl-phone"),
    ("Scan", "Open the scan page on the phone",
     "Point the phone’s camera at this code and open the link. Sign in there with the same account. Keep this page open: it is waiting for the scan.",
     [], ".cl-phone-panel:not([hidden])", ".cl-phone-panel:not([hidden]) .cl-phone-qr",
     go(f"/hw/dev/scan/?target={SEG}&free=1&one=1")),
    ("Scan", "Scan the label",
     "This page is on your phone. Choose “Start camera” and point it at the label. If the label cannot be read, type the PID below and choose “Send”.",
     [], None, "#startBtn", go(FORM)),
    ("Fill", "Fill in the identification",
     "Back on the checklist, the PID is in the field. Some checklists also link the scanned item as a sub-component. This one only records its PID. Add the date, then choose the segment type.",
     [("fill", f"{FIELD('PCB Batch PID')} input", BATCH), ("fill", f"{FIELD('Reception date')} input", day(0, "10:30"))],
     SECTION("Identification"), f"{FIELD('Segment type')} select", [("select", f"{FIELD('Segment type')} select", "G")]),
    ("Fill", "Enter the measurements",
     "The allowed range is written beside the name of the table. A number outside it turns red, like P3 here. Check it: if it was typed wrong, correct it. You can still submit a red number.",
     [("fill", f"{FIELD('Enter dim 1')} input", "170.9"), ("fill", f"{FIELD('Enter dim 2')} input", "49.4"), ("fill", CELL(1), "1.61"), ("fill", CELL(2), "1.58"),
      ("fill", CELL(3), "16.1"), ("fill", CELL(4), "1.62")], FIELD("Thickness measurements"), CELL(3), [("fill", CELL(3), "1.61")]),
    ("Fill", "Answer the checks and add a photo",
     "The red is gone. For each check, choose ✓ or ✗. Then add a photo: “Take photo” uses the camera, “Choose File” takes a picture you already have.",
     PASS("Visual inspection") + PASS("Planarity") + PASS("Surface condition"), SECTION("Visual Inspection"),
     f"{FIELD('Photo 1')} .cl-photo-cam", PHOTO),
    ("Submit", "Read it once more and submit",
     "You can add a comment to the photo. If you cannot finish now, “Save draft” keeps the values, but not the photo, for another device. When all is right, submit.",
     [("fill", f"{FIELD('Photo 1')} .cl-photo-note", "Practice")], FIELD("Photo 1"),
     "#cl-form button:has-text('Submit to HWDB')"),
    ("Submit", "The checklist is in HWDB",
     "The page now shows what was submitted. To correct something, change it and submit again: HWDB keeps the older versions. Then go to the item’s page.",
     [], ".es-flash.success", ".cl-crumb-links a:has-text('Item')"),
    ("Submit", "See it on the item’s page",
     "The checklist is marked “filled”, with the date. The record is listed under “Tests”, and the photo under “Attachments”.",
     [], ".sd-card:has(h2:text-is('Checklists'))", None),
]


def setup():
    dev = Dev()
    tree()
    dev.own(SEG_T, serial="PRACTICE-{}")
    dev.own(BATCH_T, serial="PRACTICE-BATCH-{}")
    items(SEG_T)
    copy_rows("HwdbTestEvent", "instance = 'dev' and part_type_id = ?", (SEG_T,))
    mirror(dev)
    return dev


def check(test, dev):
    """One record with every value, the photo on the item."""
    record, = dev.item(SEG)["tests"]
    test.assertEqual(record["test_type"]["name"], TEST)
    data = record["test_data"]["DATA"]
    test.assertEqual(data["Identification"]["PCB Batch PID"], BATCH)
    test.assertEqual(data["Identification"]["Segment type"], "G")
    test.assertEqual(data["Measurements"]["Thickness measurements"], {"P1": 1.61, "P2": 1.58, "P3": 1.61, "P4": 1.62})
    test.assertIs(data["Visual Inspection"]["Planarity"], True)
    test.assertEqual(data["Visual Inspection"]["Photo 1"]["comment"], "Practice")
    test.assertEqual(len(dev.item(SEG)["images"]), 1)
