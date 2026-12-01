"""Tests for the subcomponent tree of a component type (Anselmo 2026-12-01):
the grouping of a type's subcomponents by what they accept, the rows to the
bottom with their counts, the leaves that are not followed (a cable type, a
type on its own branch, a failed read), and the page. HWDB is mocked.

    python manage.py test explore.tests.test_type_tree
"""

from __future__ import annotations

from unittest import mock

import requests
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from explore import parts
from explore.models import HierarchyNode as H

CRU, BOX, FEMB, ASIC, ADC, CABLE, ALT, GONE = (
    "D00100100001", "D00100100002", "D00100100003", "D00100100004",
    "D00100100005", "D00100100006", "D00100100007", "D00100100008")
PAGE = f"/hw/dev/type/{CRU}/subcomponents/"

TYPES = {
    CRU: {"full_name": "D.Sys.Sub.CRU", "category": "generic",
          "connectors": {**{f"CE box {n}": BOX for n in range(1, 13)}, "Cable A": CABLE, "Spare": ""}},
    BOX: {"full_name": "D.Sys.Sub.CE box", "connectors": {"FEMB": f"{FEMB},{ALT}", "Lid": GONE}},
    FEMB: {"full_name": "D.Sys.Sub.FEMB", "connectors": {
        **{f"LArASIC {n}": ASIC for n in (10, 2, 1, 3, 4, 5, 6, 7, 8, 9)}, "ColdADC 1": ADC, "ColdADC 2": ADC}},
    ASIC: {"full_name": "D.Sys.Sub.LArASIC", "connectors": {}},
    ADC: {"full_name": "D.Sys.Sub.ColdADC", "connectors": {"Back": FEMB}},        # a loop: its FEMB again
    CABLE: {"full_name": "D.Sys.Sub.Cable", "category": "cable", "connectors": {"END1:1": CRU, "END2:1": BOX}},
    ALT: {"full_name": "D.Sys.Sub.FEMB v2", "connectors": {}},
}


def _api():
    api = mock.MagicMock()

    def get_type(tid):
        if tid not in TYPES:
            raise requests.ConnectionError("down")
        return {"data": TYPES[tid]}
    api.get_component_type.side_effect = get_type
    return api


def _mocked(api):
    return (mock.patch("explore.views.mint_for", return_value="bearer"),
            mock.patch("explore.views.FnalDbApiClient", return_value=api))


class GroupsTest(TestCase):
    def test_groups_by_accepted_types_in_natural_order(self):
        groups = parts.subcomponent_groups(TYPES[FEMB]["connectors"])
        self.assertEqual([g["types"] for g in groups], [[ADC], [ASIC]])
        self.assertEqual(groups[1]["names"][:3] + groups[1]["names"][-1:],
                         ["LArASIC 1", "LArASIC 2", "LArASIC 3", "LArASIC 10"])
        self.assertEqual(parts.subcomponent_groups(None), [])
        self.assertEqual(parts.subcomponent_groups({"A": "", "B": "X,Y"}),
                         [{"types": [], "names": ["A"]}, {"types": ["X", "Y"], "names": ["B"]}])


class TypeTreeViewTest(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("w", "w@w.io", "pw"))
        H.objects.create(instance="dev", level=H.LEVEL_TYPE, system_id=1, system_name="Sys",
                         subsystem_id=1, subsystem_name="Sub", name="Charge readout unit",
                         part_type_id=CRU, full_name="x",
                         tests_synced_at=timezone.now(), shipments_synced_at=timezone.now())

    def _rows(self, api=None):
        api = api or _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            resp = self.client.get(PAGE)
        self.assertEqual(resp.status_code, 200)
        return resp, api

    def test_rows_go_to_the_bottom_with_counts(self):
        resp, api = self._rows()
        rows = {(r["level"], r["tid"]): r for r in resp.context["rows"]}
        self.assertEqual(resp.context["rows"][0]["name"], "Charge readout unit")   # the mirror's name
        box = rows[(1, BOX)]
        self.assertEqual((box["n"], box["total"], box["names"][0], box["names"][-1]), (12, 12, "CE box 1", "CE box 12"))
        self.assertEqual((rows[(2, FEMB)]["n"], rows[(2, FEMB)]["total"]), (1, 12))
        self.assertEqual((rows[(3, ASIC)]["n"], rows[(3, ASIC)]["total"]), (10, 120))
        self.assertEqual(rows[(3, ASIC)]["name"], "LArASIC")                         # the record's name
        self.assertFalse(rows[(3, ASIC)]["has_children"])
        # one read per distinct type, however often it appears
        self.assertEqual(sorted(c.args[0] for c in api.get_component_type.call_args_list),
                         sorted([CRU, BOX, FEMB, ASIC, ADC, CABLE, ALT, GONE]))

    def test_leaves_that_are_not_followed(self):
        resp, _ = self._rows()
        rows = {(r["level"], r["tid"]): r for r in resp.context["rows"]}
        self.assertEqual(rows[(1, CABLE)]["note"], "cable")                # what it plugs into is not what it is made of
        self.assertFalse(rows[(1, CABLE)]["has_children"])
        self.assertEqual(rows[(1, "")]["note"], "no type set")
        self.assertTrue(rows[(2, ALT)]["alt"])                             # the second type the FEMB place takes
        self.assertEqual(rows[(2, GONE)]["note"], "could not be read")
        self.assertEqual(rows[(4, FEMB)]["note"], "this type again")       # ColdADC → FEMB → … stops here
        self.assertFalse(any(r["level"] > 4 for r in resp.context["rows"]))

    def test_page(self):
        resp, _ = self._rows()
        html = resp.content.decode()
        self.assertIn("Subcomponent tree", html)
        self.assertIn("CE box 1 … CE box 12", html)       # a long list of names folds to its ends
        self.assertIn("ColdADC 1 · ColdADC 2", html)
        self.assertIn(f"?node={BOX}", html)

    def test_type_without_subcomponents_and_cable_type(self):
        for tid, text in ((ASIC, "This type has no subcomponents."), (CABLE, "a cable type")):
            m1, m2 = _mocked(_api())
            with m1, m2:
                resp = self.client.get(f"/hw/dev/type/{tid}/subcomponents/")
            self.assertIn(text, resp.content.decode())
            self.assertEqual(len(resp.context["rows"]), 1)

    def test_unreadable_root_goes_home(self):
        m1, m2 = _mocked(_api())
        with m1, m2:
            resp = self.client.get(f"/hw/dev/type/{GONE}/subcomponents/")
        self.assertEqual(resp.status_code, 302)
