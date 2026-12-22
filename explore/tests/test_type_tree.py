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


class PastACableTest(TestCase):
    """#255 (Hajime 2026-12-04): the tree goes on past a cable — its row
    opens to what its ENDs plug into (the mirrored connections), a device
    type there opens to its own subcomponents, and a type already on the
    branch ends it. A level a click; the first load reads what it did."""

    setUp, _rows = TypeTreeViewTest.setUp, TypeTreeViewTest._rows

    def _connect(self):
        from explore.models import HwdbComponentEvent as C
        H.objects.create(instance="dev", level=H.LEVEL_TYPE, system_id=1, system_name="Sys", subsystem_id=1,
                         subsystem_name="Sub", name="Bias cable", part_type_id=CABLE, category="cable",
                         cable_ends=[{"name": "END1", "connectors": 1}, {"name": "END2", "connectors": 1}])
        for n, far in enumerate((BOX, ALT), 1):
            C.objects.create(instance="dev", part_type_id=CABLE, part_id=f"{CABLE}-0000{n}", cable_links=[
                {"via": "END1:1", "part_id": f"{CRU}-00001", "position": "Cable A", "type_name": "CRU"},
                {"via": "END2:1", "part_id": f"{far}-0000{n}", "position": f"Port {n}", "type_name": "far"}])

    def _more(self, query, api=None):
        api = api or _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            return self.client.get(PAGE, query), api

    def test_a_cable_row_opens_only_with_a_connection_known(self):
        resp, _ = self._rows()
        cable = next(r for r in resp.context["rows"] if r["tid"] == CABLE)
        self.assertFalse(cable["plugs"])
        self.assertIn("cable · no connection known", resp.content.decode())
        self.assertNotIn('data-load="plugs"', resp.content.decode())
        self._connect()
        resp, api = self._rows()
        cable = next(r for r in resp.context["rows"] if r["tid"] == CABLE)
        self.assertEqual((cable["plugs"], cable["path"], cable["has_children"]), (True, CRU, False))
        self.assertIn(f'data-tid="{CABLE}" data-path="{CRU}"', resp.content.decode())
        self.assertIn('data-load="plugs"', resp.content.decode())
        self.assertEqual(len(api.get_component_type.call_args_list), 8)   # the first load reads what it did: a record per type

    def test_its_ends_and_the_device_types_they_plug_into(self):
        self._connect()
        resp, api = self._more({"plugs": CABLE, "level": 2, "path": CRU, "key": "k"})
        api.get_component_type.assert_not_called()                         # the mirror alone
        rows = resp.context["rows"]
        self.assertEqual([(r["level"], r["kind"], r["name"], r["tid"], r["note"], r.get("load"), r.get("alt")) for r in rows], [
            (2, "end", "END1", "", "END · plugs into", None, None),
            (3, "plug", "Charge readout unit", CRU, "this type again", False, False),   # the type the branch came from
            (2, "end", "END2", "", "END · plugs into one of", None, None),
            (3, "plug", "far", BOX, "", True, False),
            (3, "plug", "far", ALT, "", True, True)])
        self.assertEqual((rows[3]["names"], rows[3]["path"], rows[3]["key"]), (["Port 1"], f"{CRU},{CABLE}", f"k/end:END2/{BOX}"))
        html = resp.content.decode()
        self.assertNotIn("<html", html)                                   # rows alone
        self.assertEqual(html.count('data-load="node"'), 2)
        self.assertIn("at Port 1", html)
        self.assertNotIn("×", html)                                       # connections: no counts

    def test_a_device_type_past_the_cable_opens_to_its_own_subcomponents(self):
        resp, api = self._more({"node": BOX, "level": 4, "path": f"{CRU},{CABLE}", "key": "k"})
        rows = {(r["level"], r["tid"]): r for r in resp.context["rows"]}
        self.assertEqual(min(r["level"] for r in resp.context["rows"]), 4)   # the rows below the type alone
        femb = rows[(4, FEMB)]
        self.assertEqual((femb["n"], femb["total"], femb["key"]), (1, "", f"k/{FEMB}/FEMB"))   # how many its parent holds; no total past a cable
        self.assertEqual((rows[(5, ASIC)]["n"], rows[(5, ASIC)]["total"]), (10, ""))
        self.assertEqual(rows[(6, FEMB)]["note"], "this type again")
        self.assertNotIn(CRU, [c.args[0] for c in api.get_component_type.call_args_list])   # only what is under the type
        # the repeat holds across the cable: a type of the branch above it is not followed again
        resp, _ = self._more({"node": BOX, "level": 4, "path": f"{CRU},{CABLE},{FEMB}", "key": "k"})
        self.assertEqual(next(r for r in resp.context["rows"] if r["tid"] == FEMB)["note"], "this type again")

    def test_what_cannot_be_fetched(self):
        self.assertEqual(self._more({"node": "nope"})[0].status_code, 400)
        self.assertEqual(self._more({"node": GONE, "level": 2})[0].status_code, 502)        # its record could not be read
        self.assertEqual(self._more({"plugs": CABLE, "level": 2})[0].context["rows"], [])   # nothing connected
        self.assertEqual(self._more({"node": ASIC, "level": 2})[0].context["rows"], [])     # a type without subcomponents
