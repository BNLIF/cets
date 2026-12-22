"""Pack, ship and receive a box: the SURF route, a domestic shipment."""
from walkthroughs.dev import Dev, items, mirror, tree
from walkthroughs.steps import attach, day, fill, tick

TITLE = "Pack, ship and receive a box"
AREA = "Shipping"
ORDER = 1
SUMMARY = "From an empty box to its arrival at SURF, with the three checklists."

BOX_T = "D00599800007"          # Test Type 007
BOX = f"{BOX_T}-90001"
GOES_IN = {"My Sub Comp 1": "D00599800003-90001", "My Sub Comp 2": "D00599800002-90001",
           "My Sub Comp 3": "D00599800003-90002", "My Sub Comp 4": "D00599800008-90001"}
SURF = "157"
START = f"/hw/dev/part/{BOX}/"

GO = "button[value=advance]"
BEGIN = "button:has-text('Start checklist')"


def OPEN(checklist):
    return f"tr:has-text('{checklist}') a:has-text('open ›')"


# (chapter, title, what to say, fields done before the picture, what is marked, what is clicked)
STEPS = [
    ("Pack", "Open the box and add items",
     "This is practice on HWDB’s dev, with a box and items made for it. When you try it, make your own box of “Test Type 007”. The page of the box shows its positions, all empty. Choose “Add items…”.",
     [], None, "a:has-text('Add items…')"),
    ("Pack", "Say what goes in the box",
     "Tick items in the lists, or type or scan their PIDs here, as we do. Only an item with a status that allows linking is accepted. Each one goes to a free position that takes its type.",
     [("fill", "#pk-manual-input", ", ".join(GOES_IN.values()))], ".pk-manual", ".pk-group:has(#pk-manual-input) .pk-submit"),
    ("Pack", "Check the contents",
     "Four positions are filled, and HWDB has been updated. A position may stay empty. A wrong item can be taken out with “Unlink”. Go back to the box’s page.",
     [], ".pk-contents", ".pk-crumbs a:nth-of-type(2)"),
    ("Prepare", "Start the pre-shipping checklist",
     "Three checklists follow a box: pre-shipping before it leaves, shipping on the day, receiving on arrival. Open the first.",
     [], None, OPEN("Pre-")),
    ("Prepare", "Choose the route",
     "This box goes to SURF. On this route the FD Logistics team approves the shipment before it leaves. A box going elsewhere takes the non-SURF route.",
     [("check", "[name=route][value=confirm_surf]", None)], "label:has([value=confirm_surf])", BEGIN),
    ("Prepare", "Confirm the box is ready",
     "A box for SURF needs a passing status, both QA/QC flags and a signed executive summary. This type also has a packing checklist of its own, “Shipping_Checklist”, already filled here. Compare the box with its contents in HWDB, then tick both.",
     tick("checklist_done") + tick("confirm_list"), ".ps-gate:has-text('Shipping_Checklist')", GO),
    ("Prepare", "Name the QA representative",
     "Someone who knows the items being shipped and can answer for their test results.",
     fill(qa_rep_name="Robin Example", qa_rep_email="robin@example.org"), ".ps-grid", GO),
    ("Prepare", "Name the point of contact",
     "The person to call if something goes wrong on the way. They also get the arrival email.",
     fill(approver_name="Jo Example", approver_email="jo@example.org"), ".ps-grid", GO),
    ("Prepare", "Describe the shipment",
     "Where it starts, how big and heavy it is, and what is inside. The destination is already filled in. Choosing International would ask for customs details too.",
     fill(shipment_city="Upton, NY", shipment_country="USA", dimension="60 × 40 × 40", weight="18", consortium="Example Consortium", description="Four test components in antistatic bags")
     + [("check", "[name=materials_for][value=VD]", None)], ".ps-grid", GO),
    ("Prepare", "Add the carrier",
     "The freight forwarder, how the box travels, and when it should arrive, in Central Time.",
     fill(freight_forwarder="Example Freight", mode_of_transportation="ground", expected_arrival_time=day(4, "15:00")), ".ps-grid", GO),
    ("Prepare", "Check the packing list",
     "The rows come from what you linked into the box. Correct them here if needed.",
     [], "#ps-pl", GO),
    ("Prepare", "Email FD Logistics",
     "Download the documents, open the email draft, attach them and send. Tick when it is sent.",
     tick("confirm_email_contents"), ".ps-email", GO),
    ("Prepare", "Record their acknowledgement",
     "Wait for FD Logistics to reply, then enter who replied and when. Inspect the box and say whether you found damage.",
     tick("received_acknowledgement") + fill(acknowledged_by="Lee Example", acknowledged_time=day(0, "09:00")), ".ps-grid", GO),
    ("Prepare", "Review and write to HWDB",
     "Nothing from this checklist has been written until now. Read it through, tick, and write.",
     tick("confirm_patch_hwdb"), "label:has([name=confirm_patch_hwdb])", GO),
    ("Prepare", "Print the shipping sheet",
     "Download the sheet, print it and attach it to the box: the receiver identifies the box by it. Then go on to the shipping checklist.",
     [], "a:has-text('Download shipping sheet')", "a:has-text('Continue to the Shipping checklist')"),
    ("Ship", "Start the shipping checklist",
     "Run this one on the day the box leaves. The route is already chosen for you.",
     [], None, BEGIN),
    ("Ship", "Confirm the contents once more",
     "A last look before the box is closed.",
     tick("confirm_list"), "label:has([name=confirm_list])", GO),
    ("Ship", "Attach the Bill of Lading",
     "If the carrier has given you the final one, attach it here. Often it comes only after pickup, as in this example: continue without.",
     [], ".ps-grid", GO),
    ("Ship", "Ask for final approval",
     "A second email to FD Logistics, also drafted for you. The box must not leave before they approve.",
     tick("confirm_email_contents"), ".ps-email", GO),
    ("Ship", "Record the approval",
     "Enter who approved and when, and attach their message. Confirm that the shipping sheet is on the box and the shipment is insured.",
     tick("received_approval") + fill(approved_by="Lee Example", approved_time=day(0, "13:00")) + attach("approval_file", "approval.pdf")
     + tick("confirm_attached_sheet") + tick("confirm_insured"), ".ps-grid", GO),
    ("Ship", "Record the departure",
     "Do this after the carrier has taken the box. It marks the box and every item in it as In Transit.",
     fill(shipment_time=day(0, "14:30")) + tick("affirm_shipment"), ".ps-grid", GO),
    ("Ship", "Send the Bill of Lading",
     "The carrier has now given it to you. Attach it, email it to FD Logistics with the draft, and tick.",
     attach("bol_file", "bill-of-lading.pdf") + tick("confirm_email_contents"), ".ps-grid", GO),
    ("Ship", "Finish the shipping checklist",
     "Everything is recorded: the box and its items are In Transit in HWDB. Finish, and your part is done.",
     [], None, GO),
    ("Ship", "Hand over to the receiver",
     "From here the receiving site takes over. They scan the box’s label, or open its page like this.",
     [], None, ".ps-crumbs a:nth-of-type(2)"),
    ("Receive", "Open the receiving checklist",
     "You are now the receiver, and the box is on your dock.",
     [], None, OPEN("Receiving")),
    ("Receive", "Start receiving",
     "The route follows from the shipping checklist.",
     [], None, BEGIN),
    ("Receive", "Compare the contents",
     "Open the box and compare. Do it before you continue: the next step unlinks everything from the box.",
     tick("confirm_list"), "label:has([name=confirm_list])", GO),
    ("Receive", "Record the arrival",
     "Pick your institution and the time. The box and every item in it get the new location, and the box is emptied in HWDB.",
     [("select", "[name=location_id]", SURF)] + fill(arrived=day(4, "09:15"), comments="Arrived intact") + tick("affirm_update"),
     ".ps-grid", GO),
    ("Receive", "Tell the point of contact",
     "“Open email client” has the message ready. Send it, tick, and finish.",
     tick("confirm_email_contents"), ".ps-email", GO),
    ("Receive", "Done",
     "The checklist is complete, the items are at your institution, and the empty box can be used again.",
     [], ".ps-card", None),
]


def setup():
    dev = Dev()
    tree()
    dev.own(BOX_T, serial="PRACTICE-BOX-{}")
    for t, n in (("D00599800003", 2), ("D00599800002", 1), ("D00599800008", 1)):
        dev.own(t, n, serial="PRACTICE-{}")
        items(t)
    dev.attach(BOX, f"ExecutiveSummary_{BOX}_practice.pdf", b"%PDF-1.4 example", by="Robin Example")      # SURF's gate asks for one
    dev.tested(BOX, "Shipping_Checklist", {"DATA": {}}, when=day(-1))
    mirror(dev)
    return dev


def check(test, dev):
    """The box emptied, its items at SURF."""
    test.assertEqual(dev.item(BOX)["subcomponents"], [])
    for p in [BOX, *GOES_IN.values()]:
        test.assertEqual(str(dev.item(p)["locations"][0]["location"]["id"]), SURF)
