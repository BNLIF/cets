"""Tests for the Receiving checklist (issue #67): the arrival-location
fan-out to the box and every subcomponent, the detach patch that opens the
box, and the transshipping branch that keeps contents linked. HWDB is
mocked.

    python manage.py test explore
"""

from __future__ import annotations

from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from explore import checklists
from explore.models import BoxChecklist
from explore.models import HierarchyNode as H

BOX = "D00599800007-00128"
PAGE = f"/hw/dev/part/{BOX}/receiving/"

PRESHIP_SPEC = {"Pre-Shipping Checklist": [
    {"POC name": "POC Person"}, {"POC Email": ["poc@x.org"]}]}

MANIFEST = [
    {"part_id": "D05700300001-00012", "type_name": "FEB",
     "functional_position": "FEB1"},
    {"part_id": "D05700300001-00013", "type_name": "FEB",
     "functional_position": "FEB2"},
]

PAYLOAD = {"location": {"id": 128}, "arrived": "2026-07-14 09:30",
           "comments": "arrived intact"}


def _leaf():
    return H.objects.create(
        instance="dev", level=H.LEVEL_TYPE, system_id=5, system_name="Z.Sandbox",
        subsystem_id=998, subsystem_name="HWDBUnitTest", name="Test Type 007",
        part_type_id="D00599800007", full_name="x",
        tests_synced_at=timezone.now(), shipments_synced_at=timezone.now())


def _api():
    api = mock.MagicMock()
    api.get_component.return_value = {"data": {
        "status": {"id": 120, "name": "QA/QC Tests - Passed All"},
        "serial_number": "SN-1", "comments": "a box",
        "manufacturer": {"id": 7, "name": "Acme"},
        "specifications": [{"DATA": PRESHIP_SPEC}],
        "component_type": {"name": "Test Type 007"}}}
    api.get_subcomponents.return_value = {"data": [
        {"part_id": m["part_id"], "type_name": m["type_name"],
         "functional_position": m["functional_position"], "operation": "mount"}
        for m in MANIFEST]}
    api.get_locations.return_value = {"data": []}
    api.get_institutions.return_value = {"data": [
        {"id": 128, "name": "Brookhaven National Laboratory",
         "country": {"code": "US"}}]}
    api.whoami.return_value = {"data": {"full_name": "Chao Zhang",
                                        "email": "chao@bnl.gov", "roles": []}}
    api.post_location.return_value = {"status": "OK"}
    api.patch_subcomponents.return_value = {"status": "OK"}
    api.patch_component.return_value = {"status": "OK"}
    return api


def _mocked(api):
    return (mock.patch("explore.views.mint_for", return_value="bearer"),
            mock.patch("explore.views.FnalDbApiClient", return_value=api))


def _cl(route="confirm_surf", state=None):
    return BoxChecklist(instance="dev", part_id=BOX, workflow="receiving",
                        route=route, state=state or {
                            "Receiving2": {"location": {"institution_id": 128,
                                                        "institution_name": "BNL"},
                                           "arrived": "2026-07-14 09:30",
                                           "comments": "arrived intact"}})


class ReceivingEngineTest(TestCase):
    def test_receive_box_fans_out_and_detaches(self):
        api = _api()
        err = checklists.receive_box(api, _cl(), MANIFEST)
        self.assertIsNone(err)
        posted = [c.args for c in api.post_location.call_args_list]
        self.assertEqual(posted[0], (BOX, PAYLOAD))                 # the box first
        self.assertEqual(sorted(posted[1:]), [("D05700300001-00012", PAYLOAD),   # the items across the pool
                                              ("D05700300001-00013", PAYLOAD)])
        api.patch_subcomponents.assert_called_once_with(BOX, {
            "component": {"part_id": BOX},
            "subcomponents": {"FEB1": None, "FEB2": None}})

    def test_receiving_checklist_dict(self):
        # Hajime 2026-11-06: the final location, who received, when.
        self.assertEqual(checklists.build_receiving_checklist_dict(_cl(), "Chao Zhang"), {
            "Final Location": "BNL (128)",
            "Received by": "Chao Zhang",
            "Received (date in CT)": "2026-07-14 09:30"})

    def test_patch_receiving_keeps_the_rest_of_the_spec(self):
        api = _api()
        self.assertIsNone(checklists.patch_receiving(api, _cl(), "Chao Zhang"))
        payload = api.patch_component.call_args.args[1]
        self.assertEqual(payload["part_id"], BOX)
        self.assertEqual(payload["manufacturer"], {"id": 7})
        data = payload["specifications"]["DATA"]
        self.assertEqual(data["Pre-Shipping Checklist"], PRESHIP_SPEC["Pre-Shipping Checklist"])
        self.assertEqual(data["Receiving Checklist"],
                         [{"Final Location": "BNL (128)"}, {"Received by": "Chao Zhang"},
                          {"Received (date in CT)": "2026-07-14 09:30"}])

    def test_transshipping_posts_box_only(self):
        api = _api()
        err = checklists.receive_box(api, _cl(route="confirm_transshipping"), MANIFEST)
        self.assertIsNone(err)
        api.post_location.assert_called_once_with(BOX, PAYLOAD)
        api.patch_subcomponents.assert_not_called()

    def test_empty_box_skips_detach(self):
        api = _api()
        err = checklists.receive_box(api, _cl(), [])
        self.assertIsNone(err)
        api.post_location.assert_called_once_with(BOX, PAYLOAD)
        api.patch_subcomponents.assert_not_called()

    def test_child_failure_reports_its_pid(self):
        api = _api()
        api.post_location.side_effect = lambda pid, payload: (
            {"status": "ERROR", "data": "nope"} if pid == "D05700300001-00012" else {"status": "OK"})
        err = checklists.receive_box(api, _cl(), MANIFEST)
        self.assertIn("D05700300001-00012", err)
        api.patch_subcomponents.assert_not_called()

    def test_receive_box_posts_on_the_whole_assembly_given(self):
        # #264 (Hajime 2026-12-15): the items of the assembly, to the bottom;
        # the detach stays the box's own positions.
        api = _api()
        err = checklists.receive_box(api, _cl(), MANIFEST, ["D05700300001-00012", "D05700300001-00013", "D05700300002-00001"])
        self.assertIsNone(err)
        self.assertEqual(sorted(c.args[0] for c in api.post_location.call_args_list),
                         sorted([BOX, "D05700300001-00012", "D05700300001-00013", "D05700300002-00001"]))
        api.patch_subcomponents.assert_called_once_with(BOX, {
            "component": {"part_id": BOX},
            "subcomponents": {"FEB1": None, "FEB2": None}})

    def test_assembly_items_walks_to_the_bottom_without_looping(self):
        # #264: contents, theirs, and so on; an item linked under its own
        # descendant is read once; a cable's far end is not contents.
        api = _api()
        tree = {
            BOX: ["D05700300001-00012", "D05700300001-00013"],
            "D05700300001-00012": ["D05700300002-00001", BOX],            # linked back to the box
            "D05700300001-00013": [],
            "D05700300002-00001": ["D05700300001-00012", "C00000000001-00001.J1"],   # its own parent, a cable end
        }
        api.get_subcomponents.side_effect = lambda pid: {"data": [
            {"part_id": c, "operation": "mount", "functional_position": f"P{i}",
             **({"cable_connector": "J1"} if "." in c else {})}
            for i, c in enumerate(tree.get(pid, []))]}
        from explore.shipments import current_manifest
        items, unread = checklists.assembly_items(api, BOX, current_manifest(api.get_subcomponents(BOX)["data"]))
        self.assertEqual(items, ["D05700300001-00012", "D05700300001-00013", "D05700300002-00001"])
        self.assertEqual(unread, [])
        read = [c.args[0] for c in api.get_subcomponents.call_args_list]
        self.assertEqual(len(read), len(set(read)))                 # each item read once

    def test_assembly_items_names_an_item_it_could_not_read(self):
        api = _api()
        api.get_subcomponents.side_effect = lambda pid: (
            (_ for _ in ()).throw(RuntimeError("down")) if pid == "D05700300001-00013" else {"data": []})
        items, unread = checklists.assembly_items(api, BOX, MANIFEST)
        self.assertEqual(items, ["D05700300001-00012", "D05700300001-00013"])
        self.assertEqual(unread, ["D05700300001-00013"])

    def test_arrival_email_verbatim(self):
        html = checklists.receiving_email_html(
            BOX, "POC Person", "poc@x.org", "Chao Zhang", "chao@bnl.gov",
            "Brookhaven National Laboratory", "2026-07-14 09:30")
        # #80: spelled "Receiving" per the procedure (p.23), not the
        # Dashboard's "Reciving" typo.
        self.assertIn(f"Final Receiving checklist for shipment {BOX}", html)
        self.assertIn("has arrived at <b>Brookhaven National Laboratory</b>", html)
        self.assertIn("<b>July 14, 2026</b> at <b>09:30 AM</b> (Central Time)", html)

    def test_arrival_mailto_goes_to_poc(self):
        # #78: same wording as the preview, opened in the user's mail client.
        from urllib.parse import unquote
        url = checklists.receiving_mailto(
            BOX, "POC Person", "poc@x.org", "Chao Zhang", "chao@bnl.gov",
            "Brookhaven National Laboratory", "2026-07-14 09:30")
        self.assertTrue(url.startswith("mailto:poc@x.org?"))
        self.assertIn(f"Final%20Receiving%20checklist%20for%20shipment%20{BOX}", url)
        body = unquote(url.split("&body=")[1])
        self.assertIn("has arrived at Brookhaven National Laboratory at "
                      "July 14, 2026 at 09:30 AM (Central Time)", body)
        self.assertNotIn("[Attach", body)


class ReceivingFlowTest(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("w", "w@w.io", "pw")
        self.client.force_login(self.user)
        _leaf()

    def _receive_scene2(self):
        return self.client.post(PAGE, {
            "action": "advance", "location_id": "128",
            "arrived": "2026-07-14T09:30", "comments": "arrived intact",
            "affirm_update": "on"})

    def test_full_run_detaches_and_completes(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(PAGE, {"action": "start", "route": "confirm_surf"})
            self.client.post(PAGE, {"action": "advance", "confirm_list": "on"})
            self._receive_scene2()
        posted = [c.args[0] for c in api.post_location.call_args_list]
        self.assertEqual(posted[0], BOX)
        self.assertEqual(sorted(posted[1:]), ["D05700300001-00012", "D05700300001-00013"])
        self.assertEqual(api.post_location.call_args_list[0].args[1], PAYLOAD)
        # The Receiving Checklist goes in first, named after the account
        # (whoami's full name), with the location as "Name (id)".
        calls = [c[0] for c in api.method_calls if c[0] in ("patch_component", "post_location")]
        self.assertEqual(calls[:2], ["patch_component", "post_location"])
        data = api.patch_component.call_args.args[1]["specifications"]["DATA"]
        self.assertEqual(data["Receiving Checklist"], [
            {"Final Location": "Brookhaven National Laboratory (128)"},
            {"Received by": "Chao Zhang"},
            {"Received (date in CT)": "2026-07-14 09:30"}])
        api.patch_subcomponents.assert_called_once_with(BOX, {
            "component": {"part_id": BOX},
            "subcomponents": {"FEB1": None, "FEB2": None}})
        cl = BoxChecklist.for_instance("dev").get(part_id=BOX, workflow="receiving")
        self.assertEqual(cl.current_scene, 3)
        self.assertEqual(cl.state["Receiving2"]["location"],
                         {"institution_id": 128,
                          "institution_name": "Brookhaven National Laboratory"})
        with m1, m2:  # scene 3: POC email (fallback from the HWDB spec)
            resp = self.client.get(PAGE)
            self.assertIn("POC Person", resp.content.decode())
            self.client.post(PAGE, {"action": "advance",
                                    "confirm_email_contents": "on"})
        cl.refresh_from_db()
        self.assertIsNotNone(cl.completed_at)

    def test_missing_affirm_blocks_scene2(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(PAGE, {"action": "start", "route": "confirm_surf"})
            self.client.post(PAGE, {"action": "advance", "confirm_list": "on"})
            self.client.post(PAGE, {"action": "advance", "location_id": "128",
                                    "arrived": "2026-07-14T09:30"})
        api.post_location.assert_not_called()
        cl = BoxChecklist.for_instance("dev").get(part_id=BOX, workflow="receiving")
        self.assertEqual(cl.current_scene, 2)

    def test_write_failure_keeps_scene(self):
        api = _api()
        api.post_location.return_value = {"status": "ERROR", "data": "no such location"}
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(PAGE, {"action": "start", "route": "confirm_surf"})
            self.client.post(PAGE, {"action": "advance", "confirm_list": "on"})
            resp = self.client.post(PAGE, follow=True, data={
                "action": "advance", "location_id": "128",
                "arrived": "2026-07-14T09:30", "affirm_update": "on"})
        self.assertIn("no such location", resp.content.decode())
        cl = BoxChecklist.for_instance("dev").get(part_id=BOX, workflow="receiving")
        self.assertEqual(cl.current_scene, 2)
        api.patch_subcomponents.assert_not_called()

    def test_transshipping_flow_keeps_children(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(PAGE, {"action": "start", "route": "confirm_transshipping"})
            cl = BoxChecklist.for_instance("dev").get(part_id=BOX, workflow="receiving")
            self.assertEqual(cl.current_scene, 2)      # Hajime 2026-09-22: no contents check — the box stays sealed
            html = self.client.get(PAGE).content.decode()
            self.assertIn('<span class="skip" title="not on this route">Step 1</span>', html)
            self.assertIn("Change route", html)        # step 2 is this route's first
            self._receive_scene2()
        api.post_location.assert_called_once_with(BOX, PAYLOAD)
        api.patch_subcomponents.assert_not_called()
        cl.refresh_from_db()
        self.assertEqual(cl.current_scene, 3)

    def test_route_defaults_from_shipping_run(self):
        BoxChecklist.objects.create(instance="dev", part_id=BOX,
                                    workflow="shipping",
                                    route="confirm_non_surf", current_scene=6,
                                    completed_at=timezone.now())
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(PAGE, {"action": "start"})
        cl = BoxChecklist.for_instance("dev").get(part_id=BOX, workflow="receiving")
        self.assertEqual(cl.route, "confirm_non_surf")

    @override_settings(HWDB_WRITE_INSTANCES=["dev"])
    def test_prod_is_forbidden(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            resp = self.client.get("/hw/part/D08120200001-00001/receiving/")
        self.assertEqual(resp.status_code, 403)
