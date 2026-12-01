"""Tests for the Pre-Shipping checklist (issue #65): the scene engine's
Dashboard-matching validation, the byte-for-byte spec patch, and the
DB-backed resumable flow. HWDB is mocked.

    python manage.py test explore
"""

from __future__ import annotations

import base64
import re
import zlib
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from explore import checklists
from explore.models import BoxChecklist
from explore.models import HierarchyNode as H

BOX = "D00599800007-00128"
PAGE = f"/hw/dev/part/{BOX}/preship/"


def _pdf_text(pdf: bytes) -> str:
    """Decode a PDF's content streams so text drawn on the page is
    assertable (reportlab emits ASCII85 + Flate by default)."""
    out = []
    for m in re.finditer(rb"stream\r?\n(.*?)endstream", pdf, re.S):
        raw = m.group(1).strip(b"\r\n")
        for decode in (lambda b: zlib.decompress(base64.a85decode(b, adobe=True)),
                       zlib.decompress):
            try:
                out.append(decode(raw).decode("latin-1"))
                break
            except Exception:
                continue
    return "".join(out)


class _Post(dict):
    def get(self, k, d=None):
        return super().get(k, d)

    def getlist(self, k):
        v = super().get(k)
        return v if isinstance(v, list) else ([v] if v else [])


def _leaf():
    return H.objects.create(
        instance="dev", level=H.LEVEL_TYPE, system_id=5, system_name="Z.Sandbox",
        subsystem_id=998, subsystem_name="HWDBUnitTest", name="Test Type 007",
        part_type_id="D00599800007", full_name="x",
        tests_synced_at=timezone.now(), shipments_synced_at=timezone.now())


def _cl(route="confirm_surf", state=None, scene=1):
    return BoxChecklist.objects.create(
        instance="dev", part_id=BOX, workflow="preshipping", route=route,
        current_scene=scene, state=state or {})


def _api():
    api = mock.MagicMock()
    api.get_component.return_value = {"data": {
        "status": {"id": 120, "name": "QA/QC Tests - Passed All"},
        "certified_qaqc": True, "qaqc_uploaded": True,
        "serial_number": "SN-1", "comments": "a box",
        "manufacturer": {"id": 7, "name": "Acme"},
        "specifications": [{"DATA": {"Existing": "kept"}, "_meta": {"v": 1}}],
        "component_type": {"name": "Test Type 007"}}}
    api.get_images.return_value = {"data": [
        {"image_id": "es1", "image_name": f"ExecutiveSummary_{BOX}_x.pdf",
         "created": "2026-07-11T00:00:00", "creator": {"name": "Chao Zhang"}}]}
    api.get_subcomponents.return_value = {"data": [
        {"part_id": "D05700300001-00012", "type_name": "Analog Front End Board",
         "functional_position": "FEB1", "operation": "mount"}]}
    api.get_locations.return_value = {"data": []}
    api.whoami.return_value = {"data": {"full_name": "Chao Zhang", "roles": []}}
    api.get_qrcode_response.side_effect = RuntimeError("no qr in tests")
    api.post_component_image.return_value = {"status": "OK", "image_id": "sheet9"}
    api.patch_component.return_value = {"status": "OK"}
    return api


def _mocked(api):
    return (mock.patch("explore.views.mint_for", return_value="bearer"),
            mock.patch("explore.views.FnalDbApiClient", return_value=api))


SCENE_DATA = {
    2: {"qa_rep_name": "QA Rep", "qa_rep_email": "qa@x.org, qa2@x.org"},
    3: {"approver_name": "POC", "approver_email": "poc@x.org"},
    4: {"shipping_service_type": "International", "hts_code": "8543.70",
        "shipment_city": "Upton", "shipment_country": "USA",
        "shipment_origin": "Upton, USA", "shipment_destination": "SURF",
        "dimension": "1x1x1 m", "weight": "40 kg",
        # #239: what the FD Logistics documents ask for
        "consortium": "TPC Electronics", "description": "Two crates of boards",
        "materials_for": "VD", "tc_name": "", "tc_email": "",
        "shipment_port": "JFK", "delivery_address": "Dakota Warehouse\nRapid City"},
    5: {"freight_forwarder": "FF Inc", "mode_of_transportation": "ground",
        "expected_arrival_time": "2026-08-01T15:00"},
    6: {"pkg": ["1"], "qty": ["2"], "unit": ["10"], "description": ["Analog Front End Board"],
        "pid": ["D05700300001-00012"], "country": ["USA"],
        "weight": ["12.5"], "dimension": ["30x20x10"],        # the row's own (Hajime 2026-11-30)
        "total_weight": "40", "total_dimension": "1x1x1", "notes": "fragile"},
    7: {"confirm_email_contents": "on"},
    8: {"received_acknowledgement": "on", "acknowledged_by": "FD Log",
        "acknowledged_time": "2026-07-12 09:00", "damage_status": "no damage",
        "damage_description": ""},
}


class SceneValidationTest(TestCase):
    def test_gate_scene_needs_confirmation(self):
        _d, err = checklists.clean_scene(1, True, _Post())
        self.assertIn("Confirm", err)
        _d, err = checklists.clean_scene(1, True, _Post(confirm_list="on"))
        self.assertIsNone(err)

    def test_surf_requires_dimension_and_weight(self):
        post = _Post({**SCENE_DATA[4], "dimension": "", "weight": ""})
        _d, err = checklists.clean_scene(4, True, post)
        self.assertIn("Dimension and weight", err)
        post = _Post({**SCENE_DATA[4], "dimension": "", "weight": "", "shipment_dest_city": "Geneva", "shipment_dest_country": "Switzerland"})
        d, err = checklists.clean_scene(4, False, post)  # non-SURF: fine
        self.assertIsNone(err)
        # Hajime 2026-12-01: off SURF an International shipment names its
        # destination as city and country; the one string is made of the two.
        self.assertEqual(d["shipment_destination"], "Geneva, Switzerland")
        _d, err = checklists.clean_scene(4, False, _Post({**SCENE_DATA[4], "shipment_dest_city": "Geneva"}))
        self.assertIn("destination", err)
        d, err = checklists.clean_scene(4, False, _Post({**SCENE_DATA[4], "shipping_service_type": "Domestic"}))
        self.assertIsNone(err)                            # Domestic: the one field, as on SURF
        self.assertEqual(d["shipment_destination"], "SURF")
        d, err = checklists.clean_scene(4, True, _Post({**SCENE_DATA[4], "shipment_dest_city": "Geneva", "shipment_dest_country": "Switzerland"}))
        self.assertEqual(d["shipment_destination"], "SURF")

    def test_international_requires_hts(self):
        post = _Post({**SCENE_DATA[4], "hts_code": "", "shipment_dest_city": "Geneva", "shipment_dest_country": "Switzerland"})
        _d, err = checklists.clean_scene(4, False, post)
        self.assertIn("HTS", err)

    def test_a_route_that_runs_the_logistics_steps_answers_them(self):
        # Hajime 2026-12-01: the steps run off SURF too (International), so
        # the tick and the acknowledgement are asked wherever they run.
        for surf in (True, False):
            _d, err = checklists.clean_scene(7, surf, _Post())
            self.assertIn("Confirm the email", err)
            _d, err = checklists.clean_scene(8, surf, _Post(damage_status="no damage"))
            self.assertIn("acknowledgement", err)

    def test_damage_requires_description(self):
        post = _Post({**SCENE_DATA[8], "damage_status": "damage"})
        _d, err = checklists.clean_scene(8, True, post)
        self.assertIn("damage", err)

    def test_transport_optional_for_non_surf(self):
        _d, err = checklists.clean_scene(5, False, _Post())
        self.assertIsNone(err)
        _d, err = checklists.clean_scene(5, True, _Post())
        self.assertIn("required for SURF", err)


class RouteSkipsTest(TestCase):
    """Hajime 2026-12-01: the non-SURF and transshipping routes run the SURF
    route's steps — the QA representative and the packing list too — and
    leave out the FD Logistics correspondence (pre-shipping 7, 8; shipping
    3, 4, 6) for a Domestic shipment alone (before: 2026-09-22, and #239);
    the logistics CSV stays downloadable. Step 1 stays on every route
    (Hajime 2026-09-25) but off SURF it is only the shipping-checklist
    confirmations — no status / QC-flag / executive-summary gate."""

    def setUp(self):
        self.user = get_user_model().objects.create_user("u", "u@u.io", "pw")
        self.client.force_login(self.user)
        _leaf()

    def test_skip_table_and_stepping(self):
        self.assertEqual(checklists.skipped_scenes("preshipping", "confirm_surf"), set())
        for route in ("confirm_non_surf", "confirm_transshipping"):
            self.assertEqual(checklists.skipped_scenes("preshipping", route), {7, 8})        # Domestic
            self.assertEqual(checklists.skipped_scenes("shipping", route), {3, 4, 6})
            self.assertEqual(checklists.skipped_scenes("preshipping", route, True), set())   # International
            self.assertEqual(checklists.skipped_scenes("shipping", route, True), set())
        self.assertEqual(checklists.skipped_scenes("preshipping", "confirm_surf", False), set())
        self.assertEqual(checklists.skipped_scenes("receiving", "confirm_non_surf"), set())
        self.assertEqual(checklists.skipped_scenes("receiving", "confirm_transshipping"), {1})
        self.assertEqual(checklists.skipped_scenes("receiving", "confirm_transshipping", True), {1})
        self.assertEqual(checklists.first_scene("preshipping", "confirm_non_surf"), 1)
        self.assertEqual(checklists.first_scene("preshipping", "confirm_surf"), 1)
        self.assertEqual(checklists.step_from("preshipping", "confirm_non_surf", 6), 9)
        self.assertEqual(checklists.step_from("preshipping", "confirm_non_surf", 6, international=True), 7)
        self.assertEqual(checklists.step_from("preshipping", "confirm_surf", 6), 7)
        self.assertEqual(checklists.step_from("preshipping", "confirm_non_surf", 3, back=True), 2)
        self.assertEqual(checklists.step_from("preshipping", "confirm_non_surf", 1, back=True), 0)
        self.assertEqual(checklists.step_from("preshipping", "confirm_non_surf", 9, back=True), 6)
        self.assertEqual(checklists.step_from("preshipping", "confirm_non_surf", 9, back=True, international=True), 8)
        self.assertEqual(checklists.step_from("shipping", "confirm_non_surf", 2), 5)
        self.assertEqual(checklists.step_from("shipping", "confirm_non_surf", 2, international=True), 3)
        self.assertTrue(checklists.is_international({"PreShipping4a": {"shipping_service_type": "International"}}))
        self.assertFalse(checklists.is_international({"PreShipping4a": {"shipping_service_type": "Domestic"}}))
        self.assertFalse(checklists.is_international(None))

    def test_non_surf_run_skips_the_gate_and_a_domestic_ones_logistics(self):
        api = _api()
        api.get_images.return_value = {"data": []}                      # no executive summary
        api.get_component.return_value["data"]["certified_qaqc"] = False
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(PAGE, {"action": "start", "route": "confirm_non_surf"})
            cl = BoxChecklist.for_instance("dev").get(part_id=BOX)
            self.assertEqual(cl.current_scene, 1)                       # step 1 stays, without the gate
            html = self.client.get(PAGE).content.decode()
            self.assertIn("Change route", html)                         # step 1 is this route's first
            self.assertNotIn("Executive summary", html)
            self.assertNotIn("Certified QA/QC", html)
            self.assertIn("No shipping checklists on this type.", html)
            for n in (2, 6):                                            # Hajime 2026-12-01: on this route too
                self.assertNotIn(f'<span class="skip" title="not on this route">Step {n}</span>', html)
            self.assertIn('<span class="skip" title="not on this route">Step 7</span>', html)
            self.client.post(PAGE, {"action": "advance", "confirm_list": "on"})
            cl.refresh_from_db()
            self.assertEqual(cl.current_scene, 2)                       # no ES needed; the QA rep is asked
            self.assertNotIn("summary_name", cl.state["PreShipping1"])
            domestic = {**SCENE_DATA[4], "shipping_service_type": "Domestic"}
            for n in (2, 3):
                self.client.post(PAGE, {"action": "advance", **SCENE_DATA[n]})
            html = self.client.get(PAGE).content.decode()               # step 4: the documents' fields
            for name in ("consortium", "materials_for", "description", "tc_name", "shipment_port",
                         "shipment_dest_city", "shipment_dest_country"):
                self.assertIn(f'name="{name}"', html)
            self.assertIn('class="ps-dom" >Destination <input', html)   # Domestic: the one field
            self.client.post(PAGE, {"action": "advance", **domestic})
            self.client.post(PAGE, {"action": "advance", **SCENE_DATA[5]})
            cl.refresh_from_db()
            self.assertEqual(cl.current_scene, 6)                       # the packing list
            self.client.post(PAGE, {"action": "advance", **SCENE_DATA[6]})
            cl.refresh_from_db()
            self.assertEqual(cl.current_scene, 9)                       # Domestic: 7 and 8 passed over
            html = self.client.get(PAGE).content.decode()
            self.assertIn('href="?csv=1">Download logistics CSV</a>', html)
            self.assertIn('<a href="?doc=questionnaire"', html)         # the documents, on this route too
            resp = self.client.get(PAGE + "?csv=1")
            self.assertEqual(resp["Content-Type"], "text/csv")
            self.assertIn("Notification_", resp["Content-Disposition"])
            self.client.post(PAGE, {"action": "back"})
            cl.refresh_from_db()
            self.assertEqual(cl.current_scene, 6)
        api.get_tests.assert_not_called()                               # no shipping-flagged checklist

    def test_non_surf_international_run_writes_to_fd_logistics(self):
        # Hajime 2026-12-01: off SURF an International shipment runs the
        # email and the acknowledgement too.
        intl = {**SCENE_DATA[4], "shipment_dest_city": "Geneva", "shipment_dest_country": "Switzerland"}
        cl = _cl(route="confirm_transshipping", scene=4,
                 state={"PreShipping2": SCENE_DATA[2], "PreShipping3": SCENE_DATA[3]})
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(PAGE, {"action": "advance", **intl})
            cl.refresh_from_db()
            self.assertEqual(cl.state["PreShipping4a"]["shipment_destination"], "Geneva, Switzerland")
            html = self.client.get(PAGE).content.decode()
            self.assertNotIn('class="skip"', html)                      # nothing left out now
            self.client.post(PAGE, {"action": "advance", **SCENE_DATA[5]})
            self.client.post(PAGE, {"action": "advance", **SCENE_DATA[6]})
            cl.refresh_from_db()
            self.assertEqual(cl.current_scene, 7)
            html = self.client.get(PAGE).content.decode()
            self.assertIn("FD Logistics Team &lt;sdshipments@fnal.gov&gt;", html)
            self.assertIn("Consortium QA Representative, QA Rep", html)
            resp = self.client.post(PAGE, {"action": "advance"}, follow=True)
            self.assertIn("Confirm the email contents", resp.content.decode())
            self.client.post(PAGE, {"action": "advance", **SCENE_DATA[7]})
            resp = self.client.post(PAGE, {"action": "advance", "damage_status": "no damage"}, follow=True)
            self.assertIn("acknowledgement (name + time) is required", resp.content.decode())
            self.client.post(PAGE, {"action": "advance", **SCENE_DATA[8]})
            cl.refresh_from_db()
            self.assertEqual(cl.current_scene, 9)
            self.client.post(PAGE, {"action": "back"})
            cl.refresh_from_db()
            self.assertEqual(cl.current_scene, 8)
            cl.current_scene = 9
            cl.save()
            self.client.post(PAGE, {"action": "advance", "confirm_patch_hwdb": "on"})
        self.assertEqual([c.kwargs["comments"] for c in api.post_component_image.call_args_list],
                         ["shipping sheet", "packing list", "international shipment questionnaire"])
        data = api.patch_component.call_args.args[1]["specifications"]["DATA"]
        cl_map = {k: v for e in data["Pre-Shipping Checklist"] for k, v in e.items()}
        self.assertEqual(cl_map["QA Rep name"], "QA Rep")
        self.assertEqual(cl_map["HTS code"], "8543.70")
        self.assertEqual(cl_map["Destination of this shipment"], "Geneva, Switzerland")
        self.assertEqual(cl_map["FD Logistics team acknoledgement (name)"], "FD Log")
        self.assertEqual(cl_map["Consortia/Organization"], "TPC Electronics")
        self.assertIn("Image ID for the Packing List", cl_map)

    def test_a_run_parked_on_a_skipped_step_moves_on(self):
        _cl(route="confirm_non_surf", scene=7)                          # Domestic until step 4 says otherwise
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn("Step 9 of 9", html)
        self.assertEqual(BoxChecklist.for_instance("dev").get(part_id=BOX).current_scene, 9)

    def test_skipped_inspection_is_neither_yes_nor_no(self):
        cl = _cl(route="confirm_non_surf", state={checklists.scene_key(3): SCENE_DATA[3],
                                                   checklists.scene_key(4): SCENE_DATA[4]})
        d = checklists.build_checklist_dict(cl, {"subcomponents": {}}, "img1")
        self.assertIsNone(d["Visual Inspection (YES = no damage)"])
        # The non-SURF spec carries the shipment keys too (Hajime 2026-11-07).
        cl.state[checklists.scene_key(5)] = SCENE_DATA[5]
        d = checklists.build_checklist_dict(cl, {"subcomponents": {}}, "img1")
        self.assertEqual(d["Dimension of this shipment"], "1x1x1 m")
        self.assertEqual(d["Weight of this shipment"], "40 kg")
        self.assertEqual(d["Freight Forwarder name"], "FF Inc")
        self.assertEqual(d["Mode of Transportation"], "ground")
        self.assertEqual(d["Expected Arrival Date (CT)"], "2026-08-01T15:00")
        # Hajime 2026-12-01: the routes share the SURF route's keys — the
        # QA rep, the HTS code (the Dashboard's International mark) and the
        # documents' answers; a Domestic shipment off SURF asks FD Logistics
        # nothing and so has no acknowledgement keys.
        self.assertEqual(d["HTS code"], "8543.70")
        self.assertEqual(d["Consortia/Organization"], "TPC Electronics")
        self.assertIn("QA Rep name", d)
        self.assertIn("FD Logistics team acknoledgement (name)", d)
        cl.state[checklists.scene_key(4)] = {**SCENE_DATA[4], "shipping_service_type": "Domestic"}
        d = checklists.build_checklist_dict(cl, {"subcomponents": {}}, "img1")
        self.assertIsNone(d["HTS code"])
        self.assertNotIn("FD Logistics team acknoledgement (name)", d)
        self.assertNotIn("FD Logistics team acknoledgement (date in CT)", d)
        cl.state[checklists.scene_key(8)] = {"damage_status": "no damage"}
        self.assertEqual(checklists.build_checklist_dict(cl, {"subcomponents": {}}, "img1")["Visual Inspection (YES = no damage)"], "YES")


class FormUxTest(TestCase):
    """#76: HTS hidden/cleared on Domestic, SURF destination default, and
    native date/time pickers with Dashboard-format storage."""

    def setUp(self):
        self.user = get_user_model().objects.create_user("u", "u@u.io", "pw")
        self.client.force_login(self.user)
        _leaf()

    def test_domestic_clears_hts_code(self):
        # The field is hidden on Domestic — a lingering value would make
        # shipping_type_of() read the box as International later.
        post = _Post({**SCENE_DATA[4], "shipping_service_type": "Domestic"})
        d, err = checklists.clean_scene(4, False, post)
        self.assertIsNone(err)
        self.assertEqual(d["hts_code"], "")

    def test_expected_arrival_stored_in_dashboard_format(self):
        # #80: the procedure wants date + time (US Central) — the input is
        # datetime-local, stored in the Dashboard's space form.
        d, err = checklists.clean_scene(5, True, _Post(SCENE_DATA[5]))
        self.assertIsNone(err)
        self.assertEqual(d["expected_arrival_time"], "2026-08-01 15:00")

    def test_acknowledged_time_stored_in_dashboard_format(self):
        post = _Post({**SCENE_DATA[8], "acknowledged_time": "2026-07-12T09:00"})
        d, err = checklists.clean_scene(8, True, post)
        self.assertIsNone(err)
        self.assertEqual(d["acknowledged_time"], "2026-07-12 09:00")

    def test_scene4_hides_hts_and_prefills_surf_destination(self):
        _cl(scene=4)                     # SURF route, nothing saved yet
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn('id="ps-hts-field" hidden', html)     # default = Domestic
        self.assertIn('value="SD Warehouse/SURF"', html)    # procedure default
        self.assertIn("8543.90.8845", html)                 # HTS fallback hint (#81)

    def test_scene4_saved_values_beat_the_defaults(self):
        _cl(scene=4, state={checklists.scene_key(4): SCENE_DATA[4]})
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn('id="ps-hts-field" >', html)          # International → shown
        self.assertIn('value="SURF"', html)                 # saved destination kept
        self.assertNotIn("SD Warehouse/SURF", html)

    def test_back_from_step_1_reaches_route_repick(self):
        # "Step 0" (#76): Back from step 1 lands on the route picker; picking
        # another route keeps the filled scenes and returns to step 1.
        _cl(scene=1, state={checklists.scene_key(2): SCENE_DATA[2]})
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
            self.assertIn("Change route", html)             # step-1 back label
            self.client.post(PAGE, {"action": "back"})
            html = self.client.get(PAGE).content.decode()
            self.assertIn("Select shipping route", html)
            self.assertIn('value="confirm_surf" checked', html)   # current route
            self.client.post(PAGE, {"action": "set_route",
                                    "route": "confirm_non_surf"})
        cl = BoxChecklist.for_instance("dev").get(part_id=BOX)
        self.assertEqual(cl.route, "confirm_non_surf")
        self.assertEqual(cl.current_scene, 1)      # step 1 stays on every route (Hajime 2026-09-25)
        self.assertEqual(cl.state[checklists.scene_key(2)], SCENE_DATA[2])  # kept

    def test_failed_advance_keeps_submitted_values(self):
        # Flipping Domestic → International without an HTS code fails
        # validation — but the re-render must show International (with the
        # HTS field now visible), not snap back to the saved Domestic (#76).
        _cl(scene=4, state={checklists.scene_key(4): {
            **SCENE_DATA[4], "shipping_service_type": "Domestic", "hts_code": ""}})
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(PAGE, {"action": "advance", **SCENE_DATA[4],
                                    "shipping_service_type": "International",
                                    "hts_code": ""})
            html = self.client.get(PAGE).content.decode()
        cl = BoxChecklist.for_instance("dev").get(part_id=BOX)
        self.assertEqual(cl.current_scene, 4)              # advance blocked
        self.assertEqual(cl.state[checklists.scene_key(4)]["shipping_service_type"],
                         "International")                  # pick survived
        self.assertIn("selected>International", html)
        self.assertIn('id="ps-hts-field" >', html)         # HTS now shown

    def test_date_fields_render_native_pickers(self):
        cl = _cl(scene=5, state={
            checklists.scene_key(5): {"expected_arrival_time": "2026-08-01 15:00"},
            checklists.scene_key(8): {"acknowledged_time": "2026-07-12 09:00"}})
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
            self.assertIn('type="datetime-local" name="expected_arrival_time"', html)
            # #80: saved Dashboard-form value round-trips into the T-form.
            self.assertIn('value="2026-08-01T15:00"', html)
            cl.current_scene = 8
            cl.save()
            html = self.client.get(PAGE).content.decode()
        self.assertIn('type="datetime-local" name="acknowledged_time"', html)
        # Dashboard-format saved values round-trip into the input's T-form.
        self.assertIn('value="2026-07-12T09:00"', html)


class PatchBuildTest(TestCase):
    def _surf_checklist(self):
        state = {f"PreShipping{k}": v for k, v in
                 [("2", SCENE_DATA[2]), ("3", SCENE_DATA[3]),
                  ("4a", SCENE_DATA[4]), ("4b", SCENE_DATA[5]),
                  ("6", {**SCENE_DATA[8], "received_acknowledgement": True})]}
        return BoxChecklist(instance="dev", part_id=BOX, workflow="preshipping",
                            route="confirm_surf", state=state)

    def test_surf_dict_matches_dashboard_keys_verbatim(self):
        info = {"system_name": "S", "system_id": 5, "subsystem_name": "SS",
                "subsystem_id": 998, "part_type_name": "T", "part_type_id": "D00599800007",
                "subcomponents": {"0": {"Sub-component PID": "P-1",
                                        "Component Type Name": "FEB",
                                        "Functional Position Name": "FEB1"}}}
        d = checklists.build_checklist_dict(self._surf_checklist(), info, "img7")
        self.assertEqual(d["QA Rep Email"], ["qa@x.org", "qa2@x.org"])  # split list
        self.assertEqual(d["FD Logistics team acknoledgement (name)"], "FD Log")  # typo kept
        self.assertEqual(d["Visual Inspection (YES = no damage)"], "YES")
        self.assertEqual(d["HTS code"], "8543.70")       # International keeps it
        self.assertEqual(d["Image ID for this Shipping Sheet"], "img7")
        self.assertEqual(checklists.sub_pids(info), [{"FEB (FEB1)": "P-1"}])

    def test_domestic_hts_is_none(self):
        cl = self._surf_checklist()
        cl.state["PreShipping4a"] = {**SCENE_DATA[4],
                                     "shipping_service_type": "Domestic"}
        d = checklists.build_checklist_dict(cl, {"subcomponents": {}}, "i")
        self.assertIsNone(d["HTS code"])

    def test_fnal_usernames_lose_their_prefix_in_filenames(self):
        # FNAL-provisioned accounts are "fnal:<credkey>" (ADR-0011) — the
        # procedure's filenames carry the bare FNAL username.
        name = checklists.artifact_filename("BoL", "fnal:chaoz", "x.pdf")
        self.assertRegex(name, r"^BoL_chaoz_\d{8}_\d{6}\.pdf$")
        filename, _text = checklists.build_csv(
            self._surf_checklist(), {"subcomponents": {}}, "fnal:chaoz")
        self.assertTrue(filename.startswith(f"Notification_{BOX}_chaoz_"))

    def test_csv_and_label(self):
        cl = self._surf_checklist()
        info = checklists.part_info(None, BOX, [
            {"part_id": "P-1", "type_name": "FEB", "functional_position": "FEB1"}])
        filename, text = checklists.build_csv(cl, info, "hajime")
        # #81: the procedure's naming (p.8 example).
        self.assertRegex(filename,
                         rf"^Notification_{BOX}_hajime_\d{{4}}-\d{{2}}-\d{{2}}-\d{{2}}-\d{{2}}\.csv$")
        self.assertIn("Freight Forwarder name,FF Inc", text)
        self.assertIn("Shipment's destination,SURF", text)   # Hajime 2026-11-07
        self.assertIn("HTS code,8543.70", text)
        self.assertIn("DUNE PID," + BOX, text)
        self.assertIn("P-1,FEB,FEB1", text)
        # Off SURF the shipment block stays, less the HTS row (Hajime 2026-11-07).
        cl = _cl(route="confirm_non_surf", state={checklists.scene_key(4): SCENE_DATA[4],
                                                   checklists.scene_key(5): SCENE_DATA[5]})
        _f, text = checklists.build_csv(cl, info, "hajime")
        for row in ("Dimension,1x1x1 m", "Weight,40 kg", "Freight Forwarder name,FF Inc",
                    "Mode of Transportation,ground", "Expected Arrival Date (CT),2026-08-01T15:00",
                    "Shipment's origin,\"Upton, USA\"", "Shipment's destination,SURF"):
            self.assertIn(row, text)
        self.assertNotIn("HTS code", text)
        pdf = checklists.build_label_pdf(BOX, info, "Development HWDB", None,
                                         poc_name="POC Person",
                                         poc_email="poc@x.org")
        self.assertTrue(pdf.startswith(b"%PDF"))
        text = _pdf_text(pdf)
        self.assertIn("DUNE Shipping Sheet", text)
        # Spec p.10 (#77): POC + System/Subsystem block…
        self.assertIn("POC: POC Person <poc@x.org>", text)
        self.assertIn("System:", text)
        self.assertIn("Subsystem:", text)
        # …and the 3-column sub-component table.
        self.assertIn("Sub-component PID", text)
        self.assertIn("Func. Pos. Name", text)
        self.assertIn("P-1", text)
        self.assertIn("FEB1", text)

    def test_label_crops_hwdb_qr_caption(self):
        # HWDB's QR PNG (~450×470) bakes a pixel-font PID caption below the
        # code — the label crops it off like the Dashboard does. A small
        # (already-clean) image is drawn as-is.
        import io as _io

        import PIL.Image as _img
        for size in ((450, 470), (200, 200)):
            raw = _io.BytesIO()
            _img.new("RGB", size, "white").save(raw, "PNG")
            info = checklists.part_info(None, BOX, [])
            pdf = checklists.build_label_pdf(BOX, info, "Dev", raw.getvalue())
            self.assertTrue(pdf.startswith(b"%PDF"))

    def test_label_wraps_long_strings_instead_of_cutting_them(self):
        # Long type / slot names wrap within their column (and the header
        # lines within the page) — nothing is truncated or drawn off-page.
        long_type = "Cold Electronics Adapter Board With An Unusually Long Descriptive Name"
        long_pos = "FEB_Slot_Left_Upper_Position_Number_Seventeen_Of_Twenty"
        info = checklists.part_info(None, BOX, [
            {"part_id": "P-1", "type_name": long_type, "functional_position": long_pos}])
        info["part_type_name"] = long_type * 2
        text = _pdf_text(checklists.build_label_pdf(BOX, info, "Development HWDB", None))
        self.assertIn("Descriptive Name", text)           # tail of the type name kept…
        self.assertNotIn(long_type, text)                  # …on a further line
        drawn = re.findall(r"\((.*?)\) Tj", text)
        chunks = [p for p in drawn if len(p) > 3 and p in long_pos]
        self.assertGreater(len(chunks), 1)                 # the unbroken slot name was hard-wrapped
        self.assertEqual("".join(chunks), long_pos)        # …with every character kept

    def test_label_paginates_a_full_box(self):
        # A box with many items must not run the table off the page —
        # the header repeats on the next page instead.
        info = checklists.part_info(None, BOX, [
            {"part_id": f"P-{i:03d}", "type_name": "FEB",
             "functional_position": f"Slot {i}"} for i in range(80)])
        pdf = checklists.build_label_pdf(BOX, info, "Development HWDB", None)
        text = _pdf_text(pdf)
        self.assertIn("P-079", text)                          # last row present
        self.assertGreater(text.count("Sub-component PID"), 1)  # header repeated


class MailtoTest(TestCase):
    """#78: checklist emails open the user's own mail client via mailto:
    drafts — the dashboard never sends email server-side."""

    def test_mailto_url_encodes_and_normalizes_recipients(self):
        url = checklists.mailto_url("a@x.org, b@y.org", "Sub & ject", "l1\nl2")
        self.assertTrue(url.startswith("mailto:a@x.org,b@y.org?subject="))
        self.assertIn("subject=Sub%20%26%20ject", url)
        self.assertIn("body=l1%0Al2", url)

    def test_logistics_draft_mirrors_preview_and_reminds_csv(self):
        from urllib.parse import quote, unquote
        cl = BoxChecklist(instance="dev", part_id=BOX, workflow="preshipping",
                          route="confirm_surf",
                          state={"PreShipping2": SCENE_DATA[2],
                                 "PreShipping3": SCENE_DATA[3]})
        url = checklists.logistics_mailto(cl, "Chao Zhang", "chao@bnl.gov", ["pl.xlsx", "q.pdf"])
        self.assertTrue(url.startswith("mailto:sdshipments@fnal.gov?"))
        self.assertIn(
            "subject=" + quote("Request an acknowledgement for a new shipment"), url)
        body = unquote(url.split("&body=")[1])
        # #81: the procedure's inline sender name (p.8).
        self.assertIn("I, Chao Zhang, would like to request a new shipment.", body)
        self.assertIn("Consortium QA Representative, QA Rep (qa@x.org, qa2@x.org)", body)
        self.assertIn("- POC <poc@x.org>", body)
        # Hajime 2026-12-01: the packing list and the questionnaire, no csv.
        self.assertIn("Please find the attached files, pl.xlsx and q.pdf, that contain", body)
        self.assertIn("Attachment: pl.xlsx, q.pdf\n", body)
        self.assertIn("[Attach the downloaded pl.xlsx and q.pdf before sending", body)
        self.assertNotIn("csv", body)


class ChecklistFlowTest(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("w", "w@w.io", "pw")
        self.client.force_login(self.user)
        _leaf()

    def _advance(self, data):
        return self.client.post(PAGE, {"action": "advance", **data})

    def test_full_surf_run_writes_dashboard_compatible_patch(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(PAGE, {"action": "start", "route": "confirm_surf"})
            self._advance({"confirm_list": "on"})                       # 1 gate
            for scene in (2, 3, 4, 5, 6, 7, 8):
                self._advance(SCENE_DATA[scene])
            # Step 9 previews the very sheet the write will upload.
            html = self.client.get(PAGE).content.decode()
            self.assertIn('href="?sheet=1"', html)
            preview = self.client.get(PAGE + "?sheet=1")
            self.assertEqual(preview["Content-Type"], "application/pdf")
            self.assertRegex(preview["Content-Disposition"],
                             r'filename="ShippingSheet_w_\d{8}_\d{6}\.pdf"')
            self.assertIn("DUNE Shipping Sheet", _pdf_text(preview.content))
            self.assertIn("D05700300001-00012", _pdf_text(preview.content))
            resp = self._advance({"confirm_patch_hwdb": "on"})          # 9 write

        # Shipping sheet uploaded with the Dashboard's comment string, named
        # per the spec: ShippingSheet_<username>_<time stamp>.pdf (#77).
        (pid, fileobj, name), kwargs = api.post_component_image.call_args_list[0]
        self.assertRegex(name, r"^ShippingSheet_w_\d{8}_\d{6}\.pdf$")
        self.assertEqual(kwargs["comments"], "shipping sheet")
        self.assertTrue(fileobj.read().startswith(b"%PDF"))
        # The PATCH folds the checklist into the item's latest specs block.
        payload = api.patch_component.call_args.args[1]
        self.assertEqual(payload["part_id"], BOX)
        self.assertEqual(payload["manufacturer"], {"id": 7})
        data = payload["specifications"]["DATA"]
        self.assertEqual(data["Existing"], "kept")                      # preserved
        cl_map = {k: v for entry in data["Pre-Shipping Checklist"]
                  for k, v in entry.items()}
        self.assertEqual(cl_map["DUNE PID"], BOX)
        self.assertEqual(cl_map["QA Rep name"], "QA Rep")
        self.assertEqual(cl_map["Image ID for this Shipping Sheet"], "sheet9")
        self.assertIn("FD Logistics team acknoledgement (name)", cl_map)
        # #239: the packing list (csv) and the questionnaire go up after the
        # sheet, and the checklist records them and the new Step 4 answers.
        docs = api.post_component_image.call_args_list[1:]
        self.assertEqual([c.kwargs["comments"] for c in docs],
                         ["packing list", "international shipment questionnaire"])
        self.assertRegex(docs[0].args[2], rf"^LBNF_DUNE_Packing_List_{BOX}_\d{{8}}_\d{{6}}\.csv$")
        self.assertEqual(docs[0].kwargs["content_type"], "text/csv")
        self.assertIn("1,2,10,Analog Front End Board,D05700300001-00012,USA", docs[0].args[1].read().decode())
        self.assertRegex(docs[1].args[2],
                         rf"^LBNF_DUNE_International_Shipment_Questionnaire_{BOX}_\d{{8}}_\d{{6}}\.pdf$")
        self.assertEqual(cl_map["Image ID for the Packing List"], "sheet9")
        self.assertEqual(cl_map["Image ID for the International Shipment Questionnaire"], "sheet9")
        self.assertEqual(cl_map["Origin of this shipment"], "Upton, USA")
        self.assertEqual(cl_map["Consortia/Organization"], "TPC Electronics")
        self.assertEqual(cl_map["Materials for"], "VD")
        self.assertEqual(cl_map["Port/Airport of this shipment"], "JFK")
        self.assertEqual(data["SubPIDs"],
                         [{"Analog Front End Board (FEB1)": "D05700300001-00012"}])
        self.assertEqual(payload["specifications"]["_meta"], {"v": 1})  # block kept

        cl = BoxChecklist.for_instance("dev").get(part_id=BOX)
        self.assertIsNotNone(cl.completed_at)
        self.assertRedirects(resp, PAGE, fetch_redirect_response=False)
        # The Done card offers the uploaded sheet for download, by its HWDB
        # image id and the name it was uploaded under.
        self.assertEqual(cl.state["PreShipping7"]["image_name"], name)
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn("Download shipping sheet", html)
        self.assertIn("/hw/dev/shipment-image/sheet9/?name=" + name, html)

    def test_gate_blocks_without_summary(self):
        api = _api()
        api.get_images.return_value = {"data": []}   # no exec summary
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(PAGE, {"action": "start", "route": "confirm_surf"})
            resp = self._advance({"confirm_list": "on"})
        cl = BoxChecklist.for_instance("dev").get(part_id=BOX)
        self.assertEqual(cl.current_scene, 1)        # did not advance
        with m1, m2:
            page = self.client.get(PAGE).content.decode()
        self.assertIn("create one", page)            # link to the summary page

    def test_resume_shows_saved_scene_and_back_works(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(PAGE, {"action": "start", "route": "confirm_surf"})
            self._advance({"confirm_list": "on"})
            self._advance(SCENE_DATA[2])
            html = self.client.get(PAGE).content.decode()
            self.assertIn("Step 3", html)
            self.client.post(PAGE, {"action": "back"})
            html = self.client.get(PAGE).content.decode()
        self.assertIn("Step 2", html)
        self.assertIn("QA Rep", html)                # saved value re-rendered

    def test_csv_download(self):
        api = _api()
        _cl(state={"PreShipping4a": SCENE_DATA[4], "PreShipping4b": SCENE_DATA[5]},
            scene=7)
        m1, m2 = _mocked(api)
        with m1, m2:
            resp = self.client.get(PAGE, {"csv": "1"})
        self.assertEqual(resp["Content-Type"], "text/csv")
        self.assertIn("DUNE PID," + BOX, resp.content.decode())

    @override_settings(HWDB_WRITE_INSTANCES=["dev"])
    def test_prod_and_non_shipping_forbidden(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            prod = self.client.get("/hw/part/D08120200001-00001/preship/")
            nonship = self.client.get("/hw/dev/part/D05700200099-00007/preship/")
        self.assertEqual(prod.status_code, 403)
        self.assertEqual(nonship.status_code, 403)
