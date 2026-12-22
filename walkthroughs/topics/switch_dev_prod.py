"""Know dev from production: the switch, the banner, and the same id on both. Read-only; every page here is of the Explorer's copy."""
from explore.models import HierarchyNode as H
from explore.models import HwdbComponentEvent, HwdbTestEvent
from walkthroughs.dev import Dev, copy_rows, items, tree

TITLE = "Know dev from production"
AREA = "Getting around"
ORDER = 1
SUMMARY = "Two databases, one switch. Look first, then write."

ID = "D08100200002"         # a ColdADC on both sides, and not the same one
PRACTICE = "D00599800001"   # Test Type 001
START = "/hw/"

HEADER, DRAWER = ".eh-instance", ".ex-side-instance"
CARD = ".node-card:has-text('{}')"


def page_of(subsystem):
    return f".tr-row--sub:has-text('{subsystem}') .tr-open"


STEPS = [
    ("Two databases", "Production has the real records",
     "The Explorer shows two databases of HWDB. This is production, “prod”: the real hardware of DUNE. Open the page of “ColdADC” with its arrow.",
     [], {"laptop": HEADER, "phone": None}, page_of("ColdADC")),
    ("Two databases", "Remember this id",
     f"On production, {ID} is the type “P2 Prod”. Now click the three lines. They open the tree of all hardware. On a phone, the switch is there too.",
     [], CARD.format(ID), "#side-toggle"),
    ("Two databases", "Switch to dev",
     "The switch says “prod” and “dev”. On a phone it is at the very top of the menu: scroll up to it. Dev is the other database, for tests and practice. Click “dev”.",
     {"laptop": [], "phone": [("click", f"{DRAWER} .is-on", None)]}, {"laptop": HEADER, "phone": DRAWER}, {"laptop": f"{HEADER} a:has-text('dev')", "phone": f"{DRAWER} a:has-text('dev')"}),
    ("Two databases", "The same id is another thing",
     f"You are on the same page, but on dev. Here {ID} is “ColdADC version P2 batch 1”. Never take an id from one database and use it in the other. Click the logo to go to the first page of dev.",
     [], CARD.format(ID), ".eh-brand"),
    ("Practice", "Dev has a banner",
     "Every page of dev has this banner, and its address has “/hw/dev/”. What you write here does not touch the real records. “HWDBUnitTest” has types made for tests. Open its page.",
     [("click", ".tr-row--system:has-text('FD1-HD HVS') .tr-nm", None)], ".eh-devbanner", page_of("HWDBUnitTest")),
    ("Practice", "Types to practise on",
     "The other walkthroughs work on dev, many of them with types from this page. To practise, make items of your own and leave the others alone. Open “Test Type 001”.",
     [], None, CARD.format(PRACTICE)),
    ("Practice", "Go back to production",
     "“Manage” has the links that write to HWDB. They look the same on both sides, so look for the banner before you use them. Then switch back.",
     [], ".panel-meta", ".eh-devbanner a"),
    ("Practice", "On production again",
     "The banner is gone. Production does not have “Test Type 001”, so the first page opens. What you write here is real.",
     [], {"laptop": HEADER, "phone": None}, None),
]


class Copy(Dev):
    """A type the captions name is one of the Explorer's copy: the pages here show no more of it than that."""

    def type(self, t):
        return super().type(t) if t != ID else H.objects.get(instance="dev", part_type_id=t)


def setup():
    for inst in ("prod", "dev"):
        tree(inst)
        for model in (HwdbComponentEvent, HwdbTestEvent):
            copy_rows(model, "instance = ? and part_type_id like 'D08100200%'", (inst,))
    items(PRACTICE)
    copy_rows(HwdbTestEvent, "instance = 'dev' and part_type_id = ?", (PRACTICE,))
    dev = Copy()
    dev.me.update(administrator=False, architect=False)      # most readers are neither, and see fewer controls
    return dev


def check(test, hwdb):
    test.assertEqual({n.instance: n.name for n in H.objects.filter(part_type_id=ID)}, {"prod": "P2 Prod", "dev": "ColdADC version P2 batch 1"})
    test.assertFalse(H.objects.filter(instance="prod", part_type_id=PRACTICE).exists())
    test.assertEqual(hwdb.made, [])
