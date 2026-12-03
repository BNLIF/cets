"""Tests for shipping without a PID (#252): the shipping order — an item of
the instance's one order type, minted from the Shipments dashboard and taken
straight into its pre-shipping checklist. HWDB is mocked.

    python manage.py test explore
"""

from __future__ import annotations

from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from explore import curation
from explore.models import BoxChecklist, OrderContents, ShipmentItem
from explore.models import HierarchyNode as H
from explore.tests.test_preship import SCENE_DATA

ORDER = "Z00100700001"
NEW_PID = f"{ORDER}-00003"
PAGE = "/hw/dev/shipments/order/"
PACK = f"/hw/dev/part/{NEW_PID}/pack/"
PRESHIP = f"/hw/dev/part/{NEW_PID}/preship/"
ROWS = {"pkg": ["1", "2", "3"], "qty": ["2", "1", ""], "unit": ["", "", ""],
        "description": ["crate of tools", "pallet of cables", ""], "pid": ["", "", ""],
        "country": ["USA", "USA", ""], "weight": ["", "", ""], "dimension": ["", "", ""]}


def _leaf():
    """The order type's chain in the dev mirror: project Z › system 1 › subsystem 7."""
    sys = H.objects.create(instance="dev", level=H.LEVEL_SYSTEM, project="Z", system_id=1,
                           system_name="Z.Generic", name="Z.Generic")
    sub = H.objects.create(instance="dev", level=H.LEVEL_SUBSYSTEM, project="Z", parent=sys, system_id=1,
                           system_name="Z.Generic", subsystem_id=7, subsystem_name="Shipping", name="Shipping")
    return H.objects.create(
        instance="dev", level=H.LEVEL_TYPE, project="Z", parent=sub, system_id=1, system_name="Z.Generic",
        subsystem_id=7, subsystem_name="Shipping", name="Test Generic Shipment 1",
        part_type_id=ORDER, n_components=0)


def _api(roles=None, mine=None):
    api = mock.MagicMock()
    api.get_institutions.return_value = {"data": [
        {"id": 128, "name": "Brookhaven National Laboratory", "country": {"code": "US", "name": "USA"}},
        {"id": 186, "name": "SURF", "country": {"code": "US", "name": "USA"}}]}
    api.get_component_type.return_value = {"status": "OK", "data": {
        "part_type_id": ORDER, "manufacturers": [], "roles": roles or [],
        "properties": {"specifications": [{"datasheet": {"DATA": {}, "_meta": {}}}]}}}
    api.whoami.return_value = {"data": {"full_name": "Chao Zhang", "roles": mine or []}}
    api.create_component.return_value = {"status": "OK", "part_id": NEW_PID}
    api.get_locations.return_value = {"data": []}
    api.get_subcomponents.return_value = {"data": []}
    return api


def _mocked(api):
    return (mock.patch("explore.views.mint_for", return_value="bearer"),
            mock.patch("explore.views.FnalDbApiClient", return_value=api))


class ShippingOrderTest(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("o", "o@o.io", "pw")
        self.client.force_login(self.user)

    def test_the_order_type_is_a_shipping_type(self):
        for inst in ("dev", "prod"):
            self.assertEqual(curation.shipping_order_type(inst), ORDER)
            self.assertTrue(curation.is_shipping_type(inst, ORDER))

    def test_dashboard_offers_it_on_a_write_instance_only(self):
        _leaf()
        self.assertIn(f'href="{PAGE}"', self.client.get("/hw/dev/shipments/").content.decode())
        with override_settings(HWDB_WRITE_INSTANCES=["dev"]):
            self.assertNotIn("Ship without a PID", self.client.get("/hw/shipments/").content.decode())
            self.assertEqual(self.client.get("/hw/shipments/order/").status_code, 403)

    def test_page_asks_the_institution_and_says_a_missing_role(self):
        role = {"id": 9, "name": "DUNE-Shipping"}
        api = _api(roles=[role])
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn('name="institution_id" required', html)
        self.assertIn("Brookhaven National Laboratory", html)
        self.assertIn("DUNE-Shipping", html)                      # the type's role, which the account lacks
        api = _api(roles=[role], mine=[role])
        m1, m2 = _mocked(api)
        with m1, m2:
            self.assertNotIn("banner-warn", self.client.get(PAGE).content.decode())

    def test_mint_lands_on_the_packing_page(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            resp = self.client.post(PAGE, {"institution_id": "128", "comments": "two crates of tools"})
        self.assertRedirects(resp, PACK, fetch_redirect_response=False)
        ptid, payload = api.create_component.call_args.args
        self.assertEqual(ptid, ORDER)
        self.assertEqual((payload["institution"], payload["comments"], payload["serial_number"]),
                         ({"id": 128}, "two crates of tools", ""))   # the number is HWDB's
        self.assertEqual(ShipmentItem.for_instance("dev").get(part_id=NEW_PID).n_contents, 0)

    def test_an_empty_specs_template_gets_data_defined_first(self):
        # Chao 2026-12-02, the type as Hajime made it on dev: HWDB refuses every
        # create payload for a type whose Item Specs template is empty.
        empty = {"status": "OK", "data": {
            "part_type_id": ORDER, "manufacturers": [], "roles": [], "connectors": {},
            "properties": {"specifications": [{"datasheet": {}}]}}}
        api = _api()
        api.get_component_type.return_value = empty
        m1, m2 = _mocked(api)
        with m1, m2:
            resp = self.client.post(PAGE, {"institution_id": "128"}, follow=True)
        api.patch_component_type.assert_not_called()                # not an administrator's account
        api.create_component.assert_not_called()
        self.assertIn("Item Specs template is empty", resp.content.decode())
        self.assertIn("Nothing minted", resp.content.decode())

        api = _api()
        api.get_component_type.return_value = empty
        api.whoami.return_value = {"data": {"full_name": "Chao Zhang", "roles": [], "architect": True}}
        api.patch_component_type.return_value = {"status": "OK"}
        self.client.logout()
        self.client.force_login(self.user)                          # a session that has not cached the flag
        m1, m2 = _mocked(api)
        with m1, m2:
            resp = self.client.post(PAGE, {"institution_id": "128"})
        self.assertRedirects(resp, PACK, fetch_redirect_response=False)
        ptid, patch = api.patch_component_type.call_args.args
        self.assertEqual((ptid, patch["properties"]["specifications"]["datasheet"]), (ORDER, {"DATA": {}}))
        self.assertEqual(api.create_component.call_args.args[1]["specifications"], {"DATA": {}})

    def test_the_surf_route_has_no_qc_gate_for_an_order(self):
        # Hajime 2026-12-02: do not block the SURF route for this version.
        cl = BoxChecklist.objects.create(instance="dev", part_id=NEW_PID, workflow="preshipping",
                                         route="confirm_surf", current_scene=1)
        api = _api()
        api.get_component.return_value = {"data": {"status": {"id": 110, "name": "Waiting on QA/QC Tests"}}}
        api.get_images.return_value = {"data": []}
        m1, m2 = _mocked(api)
        with m1, m2, mock.patch("explore.views._shipping_checklists", return_value=[]):
            html = self.client.get(f"/hw/dev/part/{NEW_PID}/preship/").content.decode()
            self.assertNotIn("Executive summary:", html)
            self.assertNotIn("Certified QA/QC", html)
            self.client.post(f"/hw/dev/part/{NEW_PID}/preship/", {"confirm_list": "on"})
        cl.refresh_from_db()
        self.assertEqual(cl.current_scene, 2)

    def test_an_error_returns_to_the_page(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            resp = self.client.post(PAGE, {"institution_id": ""}, follow=True)
        api.create_component.assert_not_called()
        self.assertEqual(resp.redirect_chain[0][0], PAGE)
        self.assertIn("Pick an institution", resp.content.decode())

    def test_an_order_is_empty_or_not_by_its_packing_list(self):
        # Hajime 2026-12-03: not every order is an empty box — its typed rows say.
        _leaf()
        empty = ShipmentItem.objects.create(instance="dev", part_type_id=ORDER, part_id=f"{ORDER}-00009")
        self.assertEqual(empty.ship_status, "empty")
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(PAGE, {"institution_id": "128"})       # minted: a mirror row, nothing typed
            self.client.post(PACK, ROWS)
        order = ShipmentItem.for_instance("dev").get(part_id=NEW_PID)
        self.assertEqual((order.n_contents, order.ship_status), (2, "packing"))
        html = self.client.get("/hw/dev/shipments/?tab=packing").content.decode()
        self.assertIn(NEW_PID, html)
        self.assertNotIn(f"{ORDER}-00009", html)
        self.assertIn('<td class="mono">2</td>', html)            # Contents: the rows typed
        html = self.client.get("/hw/dev/shipments/?tab=empty").content.decode()
        self.assertIn(f'href="/hw/dev/part/{ORDER}-00009/pack/"', html)   # Start packing → its packing page
        # a re-read of HWDB keeps the count: nothing is linked there
        from explore.shipments import refresh_box, typed_contents
        refresh_box(api, "dev", ORDER, NEW_PID)
        self.assertEqual(ShipmentItem.for_instance("dev").get(part_id=NEW_PID).n_contents, 2)
        self.assertEqual(typed_contents("dev", ORDER), {NEW_PID: 2})
        self.assertIsNone(typed_contents("dev", "D00599800007"))  # a box counts its linked items

    def test_type_view_files_orders_by_their_packing_list(self):
        from explore import navigation
        leaf = _leaf()
        leaf.shipments_synced_at = leaf.tests_synced_at = timezone.now()
        leaf.save()
        ShipmentItem.objects.create(instance="dev", part_type_id=ORDER, part_id=NEW_PID, n_contents=2)
        ShipmentItem.objects.create(instance="dev", part_type_id=ORDER, part_id=f"{ORDER}-00009")
        html = self.client.get(navigation.leaf_path_for("dev", ORDER)).content.decode()
        shipments, _sep, empties = html.partition('id="empty-boxes-pane"')
        self.assertTrue(_sep)
        row = 'title="Open shipping details for {}"'
        self.assertIn(row.format(NEW_PID), shipments)             # in the type's Shipments table…
        self.assertIn(">In packing</span>", shipments)
        self.assertNotIn(row.format(f"{ORDER}-00009"), shipments)
        self.assertIn(f"{ORDER}-00009", empties)                   # …the one with nothing typed among its empty ones
        self.assertNotIn(NEW_PID, empties)


class OrderContentsTest(TestCase):
    """The order's packing page: what it holds, typed — the one set of rows."""

    def setUp(self):
        self.user = get_user_model().objects.create_user("p", "p@p.io", "pw")
        self.client.force_login(self.user)

    def _rows(self):
        return OrderContents.for_instance("dev").get(part_id=NEW_PID).rows

    def test_packing_page_saves_the_rows_with_no_hwdb_call(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PACK).content.decode()
            self.assertIn('<tr id="ps-pl-none">', html)
            self.assertIn('id="ps-pl-add"', html)
            self.assertNotIn('name="total_weight"', html)          # the box's own: the checklist's
            self.assertRedirects(self.client.post(PACK, ROWS), PACK, fetch_redirect_response=False)
            self.assertEqual([(r["qty"], r["description"]) for r in self._rows()],
                             [("2", "crate of tools"), ("1", "pallet of cables")])   # the blank row dropped
            self.assertIn('name="description" value="pallet of cables"', self.client.get(PACK).content.decode())
            resp = self.client.post(PACK, {**ROWS, "then": "preship"})
            self.assertRedirects(resp, PRESHIP, fetch_redirect_response=False)
        self.assertEqual(api.mock_calls, [])

    def test_the_checklist_reads_and_writes_the_same_rows(self):
        OrderContents.objects.create(instance="dev", part_id=NEW_PID, rows=[
            {"pkg": "1", "qty": "2", "unit": "", "description": "crate of tools", "pid": "",
             "country": "USA", "weight": "", "dimension": ""}])
        cl = BoxChecklist.objects.create(instance="dev", part_id=NEW_PID, workflow="preshipping",
                                         route="confirm_non_surf", current_scene=4)
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PRESHIP).content.decode()
            self.assertIn('<textarea name="description" rows="3">crate of tools</textarea>', html)   # Step 4, filled in
            cl.current_scene, cl.state = 6, {"PreShipping4a": SCENE_DATA[4]}
            cl.save()
            html = self.client.get(PRESHIP).content.decode()
            self.assertIn('name="description" value="crate of tools"', html)
            self.assertNotIn("Resync rows", html)                  # no linked items to fill them from
            self.client.post(PRESHIP, {"action": "generate", **ROWS, "notes": "fragile"})
            cl.refresh_from_db()
            self.assertNotIn("rows", cl.state["PackingList"])      # no copy in the run
            self.assertEqual(cl.state["PackingList"]["notes"], "fragile")
            self.assertEqual([r["description"] for r in self._rows()], ["crate of tools", "pallet of cables"])
            self.assertIn("pallet of cables", self.client.get(PRESHIP + "?doc=csv").content.decode())
            # a fresh run keeps them
            self.client.post(PRESHIP, {"action": "start", "route": "confirm_non_surf"})
            self.assertEqual(len(self._rows()), 2)

    def test_contents_are_the_records_once_the_run_is_done(self):
        OrderContents.objects.create(instance="dev", part_id=NEW_PID, rows=[{"pkg": "1", "description": "x"}])
        cl = BoxChecklist.objects.create(instance="dev", part_id=NEW_PID, workflow="preshipping",
                                         route="confirm_non_surf", current_scene=9, completed_at=timezone.now())
        m1, m2 = _mocked(_api())
        with m1, m2:
            part = f"/hw/dev/part/{NEW_PID}/"
            self.assertRedirects(self.client.get(PACK), part, fetch_redirect_response=False)
            self.assertRedirects(self.client.post(PACK, ROWS), part, fetch_redirect_response=False)
            self.assertEqual(len(self._rows()), 1)
            cl.completed_at = None
            cl.save()
            self.assertEqual(self.client.get(PACK).status_code, 200)

    def test_item_page_lists_them(self):
        OrderContents.objects.create(instance="dev", part_id=NEW_PID, rows=[
            {"pkg": "1", "qty": "2", "unit": "", "description": "crate of tools", "pid": "",
             "country": "USA", "weight": "", "dimension": ""}])
        api = _api()
        api.get_component.return_value = {"data": {
            "serial_number": "", "status": {"id": 110, "name": "Waiting on QA/QC Tests"},
            "component_type": {"name": "Test Generic Shipment 1"}, "specifications": [{"DATA": {}}]}}
        for call in ("get_images", "get_test_types", "get_tests"):
            getattr(api, call).return_value = {"data": []}
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(f"/hw/dev/part/{NEW_PID}/").content.decode()
            self.assertIn("<td>crate of tools</td>", html)
            self.assertIn(f'<a class="sd-edit" href="{PACK}">Edit</a>', html)
            self.assertNotIn("defines no functional positions", html)   # the box's Packing card
            self.assertIn(">In packing</span>", html)                   # the pill: by the typed rows
            self.assertNotIn("the pre-shipping checklist requires one", html)   # no QC gate for an order
            BoxChecklist.objects.create(instance="dev", part_id=NEW_PID, workflow="preshipping",
                                        completed_at="2026-12-03T00:00:00Z")
            html = self.client.get(f"/hw/dev/part/{NEW_PID}/").content.decode()
            self.assertIn("<td>crate of tools</td>", html)
            self.assertNotIn('class="sd-edit" href="' + PACK, html)
