"""Sign an executive summary, and set up what a type's summary asks."""
import io

from PIL import Image, ImageDraw

from explore import execsummary
from walkthroughs.dev import WAITING, Dev, mirror, tree
from walkthroughs.steps import go, tick

TITLE = "Sign an executive summary"
AREA = "Tests and plots"
ORDER = 2
SUMMARY = "Confirm the checks of an item, sign, and make its PDF. Then set up the checks for a type."

BOX_T, PLAIN_T = "D00599800007", "D00599800001"         # Test Type 007 has a config, Test Type 001 has none
BOX, PLAIN = f"{BOX_T}-90001", f"{PLAIN_T}-90001"
PARTS = {"My Sub Comp 1": "D00599800003-90001", "My Sub Comp 2": "D00599800002-90001", "My Sub Comp 3": "D00599800003-90002"}
START = f"/hw/dev/part/{BOX}/"
LIAISON, FACTORY, LEAD = "TOP CRP HWDB Liaison", "Grenoble Factory Lead", "Consortium Lead"


def SIGNEE(name):
    return f".es-signee:has([name='sig:{name}'])"


def SIGN(name):
    return f"{SIGNEE(name)} button"


def CHECK(n):
    return f"#ec-todos .ec-row:nth-child({n}) .f-todo"


def ROW(n, field):
    return f"#ec-signees .ec-row:nth-child({n}) .f-{field}"


STEPS = [
    ("Sign", "Open the executive summary",
     "This is practice on HWDB’s dev: make your own item of “Test Type 007” when you try it. An executive summary is a signed PDF that says an item is ready. Not every item needs one: your consortium decides. Choose “Sign / generate summary…”.",
     [], None, "a:has-text('Sign / generate summary…')"),
    ("Sign", "Confirm the QC checks",
     "These are the checks the consortium asks for on this type. Look at the plots too: here they are only practice pictures. Tick a check only after you have really made it. Nobody can sign until all are ticked.",
     [("check", f"[name=todo][value='{n}']", None) for n in range(3)],
     ".es-card:has([name=todo])", "label:has([name=todo][value='3'])"),
    ("Sign", "Set the status and the two flags",
     "Choose the item’s status, and confirm that its QA/QC is certified and uploaded. These are written to the item in HWDB together with your signature.",
     [("select", "[name=status_id]", "120")] + tick("certified"), ".es-card:has([name=certified])", "label:has([name=uploaded])"),
    ("Sign", "Sign",
     "Each line is one signature. “their turn” marks the lines that can be signed now. Type your name on your line, add a comment if you want, then “Sign & post”.",
     [("fill", f"[name='sig:{LIAISON}']", "Sam Trainee"), ("fill", f"[name='com:{LIAISON}']", "Practice")], SIGNEE(LIAISON), SIGN(LIAISON)),
    ("Sign", "The second signature",
     "Your signature is in HWDB. For practice, now sign as the next person. The ticks were saved with the first signature. Look at them again before you sign.",
     [("fill", f"[name='sig:{FACTORY}']", "Jo Example")], SIGNEE(FACTORY), SIGN(FACTORY)),
    ("Sign", "Tell the last person",
     "Now it is the turn of the “Consortium Lead”, who signs last. “Email next signee” opens a draft in your mail program, with the link to this page. Add the address yourself if “To” is empty.",
     [], SIGNEE(LEAD), "a:has-text('Email next signee')", []),
    ("Sign", "The last signature",
     "The lead opens the page, looks at the checks and the plots, and signs.",
     [("fill", f"[name='sig:{LEAD}']", "Robin Example")], SIGNEE(LEAD), SIGN(LEAD)),
    ("Sign", "Make the PDF",
     "Everyone has signed, so the button is active. It makes the PDF from the checks, signatures, plots and contents, and attaches it to the item in HWDB.",
     [], ".es-card:has(#es-generate)", "#es-generate button"),
    ("Sign", "Open the PDF",
     "The summary is listed here and on the item’s page. If you make it again later, the newest is on top. The older ones stay.",
     [], ".es-card:has(#es-sums)", "#es-sums-open", []),
    ("Set up", "A type without its own checks",
     "“Test Type 001” has no config, so its summary has one signature and no checks. If your consortium wants more for a type, choose “Create the type’s ES config…”. This changes the summary of every item of the type, so do it only for your own types.",
     go(f"/hw/dev/part/{PLAIN}/exec-summary/"), ".es-card:has([name=action][value=default_sign])", "a:has-text('the type’s ES config…')"),
    ("Set up", "Say who and what it is for",
     "The consortium and the description are printed on every summary of this type. Then add the first check with “+ add check”.",
     [("fill", "#f-consortium", "Practice consortium"), ("fill", "#f-desc", "Practice: ready for installation")],
     "#ec-card-basics", "[data-add=todo]"),
    ("Set up", "Write the checks",
     "One line for each thing the signer must confirm. Keep them short and clear. Then “+ add signee”.",
     [("fill", CHECK(1), "All sub-components are linked in HWDB"), ("click", "[data-add=todo]", None), ("fill", CHECK(2), "All test results are uploaded")],
     "#ec-card-todos", "[data-add=signee]"),
    ("Set up", "Say who signs, and in which order",
     "Give the position, not a person’s name. Here rank 1 signs first and rank 0 signs last. “Roles” are the numbers of the HWDB roles that may sign, and empty means anyone. “Emails” fill in the draft to the next signee. Then save.",
     [("fill", ROW(1, "name"), "QC lead"), ("fill", ROW(1, "rank"), "1"), ("fill", ROW(1, "emails"), "robin@example.org"),
      ("click", "[data-add=signee]", None), ("fill", ROW(2, "name"), "Technical lead"), ("fill", ROW(2, "emails"), "jo@example.org")],
     "#ec-card-signees", "button.ec-save"),
    ("Set up", "Every item of the type has it",
     "You are back on the item’s summary, now with your checks and signatures. The same holds for every other item of this type. Change it later with “Edit the type’s ES config…”.",
     [], ".es-card:has([name=todo])", None),
]


def _picture():
    im = Image.new("RGB", (640, 360), "white")
    ImageDraw.Draw(im).rectangle((8, 8, 631, 351), outline="gray", width=3)
    ImageDraw.Draw(im).text((320, 180), "practice picture", fill="gray", font_size=40, anchor="mm")
    out = io.BytesIO()
    im.save(out, "JPEG")
    return out.getvalue()


def setup():
    dev = Dev()
    tree()
    dev.own("D00599800003", 2, serial="PRACTICE-PART-{}")
    dev.own("D00599800002", serial="PRACTICE-PANEL-{}")
    dev.own(BOX_T, serial="PRACTICE-{}", status=WAITING, contents=PARTS)
    dev.own(PLAIN_T, serial="PRACTICE-{}")
    # the config's plots come from other items' tests, which the snapshot has not: the item's own uploads go before those
    for plot in execsummary.load_config(dev, BOX_T)[0]["plots"]:
        if plot["kind"] == "fields":
            continue
        dev.attach(BOX, f"{execsummary.plot_upload_prefix(BOX, plot)}20261222_090000.jpg", _picture())
    mirror(dev)
    return dev


def check(test, dev):
    signed = dev.item(BOX)["tests"][0]["test_data"]["ES"]
    test.assertEqual({e["name"]: e["signature"] for e in signed}, {LIAISON: "Sam Trainee", FACTORY: "Jo Example", LEAD: "Robin Example"})
    rec = dev.record(BOX)
    test.assertEqual((rec["status"]["id"], rec["certified_qaqc"], rec["qaqc_uploaded"]), (120, True, True))
    test.assertTrue([i for i in dev.item(BOX)["images"] if i["image_name"].startswith(f"ExecutiveSummary_{BOX}_")])
    cfg = execsummary.load_config(dev, PLAIN_T)[0]
    test.assertEqual((len(cfg["todos"]["check_list"]), [s["rank"] for s in cfg["signees"]]), (2, [1, 0]))
