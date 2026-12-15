"""Tests for the Shipping checklist (issue #66): document uploads with the
Dashboard's comment strings, the SURF-route Shipping Checklist patch, and
the In-Transit location post. HWDB is mocked.

    python manage.py test explore
"""

from __future__ import annotations

from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.utils import timezone

from explore import checklists
from explore.models import BoxChecklist
from explore.models import HierarchyNode as H

BOX = "D00599800007-00128"
PAGE = f"/hw/dev/part/{BOX}/shipping/"

PRESHIP_SPEC = {"Pre-Shipping Checklist": [
    {"POC name": "POC Person"}, {"POC Email": ["poc@x.org"]},
    {"HTS code": "8543.70"}]}


def _leaf():
    return H.objects.create(
        instance="dev", level=H.LEVEL_TYPE, system_id=5, system_name="Z.Sandbox",
        subsystem_id=998, subsystem_name="HWDBUnitTest", name="Test Type 007",
        part_type_id="D00599800007", full_name="x",
        tests_synced_at=timezone.now(), shipments_synced_at=timezone.now())


def _api(spec=PRESHIP_SPEC):
    api = mock.MagicMock()
    api.get_component.return_value = {"data": {
        "status": {"id": 120, "name": "QA/QC Tests - Passed All"},
        "serial_number": "SN-1", "comments": "a box",
        "manufacturer": {"id": 7, "name": "Acme"},
        "specifications": [{"DATA": {**spec, "Existing": "kept"}}],
        "component_type": {"name": "Test Type 007"}}}
    api.get_subcomponents.return_value = {"data": [
        {"part_id": "D05700300001-00012", "type_name": "FEB",
         "functional_position": "FEB1", "operation": "mount"}]}
    api.get_locations.return_value = {"data": []}
    api.whoami.return_value = {"data": {"full_name": "Chao Zhang",
                                        "email": "chao@bnl.gov", "roles": []}}
    api.post_component_image.return_value = {"status": "OK", "image_id": "doc1"}
    api.patch_component.return_value = {"status": "OK"}
    api.post_location.return_value = {"status": "OK"}
    return api


def _mocked(api):
    return (mock.patch("explore.views.mint_for", return_value="bearer"),
            mock.patch("explore.views.FnalDbApiClient", return_value=api))


def _pdf(name):
    return SimpleUploadedFile(name, b"%PDF-1.4", content_type="application/pdf")


class ShippingEngineTest(TestCase):
    def test_service_type_from_preshipping_spec(self):
        self.assertEqual(checklists.shipping_service_type(PRESHIP_SPEC), "International")
        self.assertEqual(checklists.shipping_service_type(
            {"Pre-Shipping Checklist": [{"HTS code": None}]}), "Domestic")
        self.assertEqual(checklists.shipping_service_type({}), "Domestic")

    def test_poc_falls_back_to_hwdb_spec(self):
        name, email = checklists.poc_from(None, PRESHIP_SPEC)
        self.assertEqual((name, email), ("POC Person", "poc@x.org"))
        name, email = checklists.poc_from(
            {"PreShipping3": {"approver_name": "Local", "approver_email": "l@x.org"}},
            PRESHIP_SPEC)
        self.assertEqual((name, email), ("Local", "l@x.org"))

    def test_surf_checklist_dict_keys_verbatim(self):
        cl = BoxChecklist(instance="dev", part_id=BOX, workflow="shipping",
                          route="confirm_surf", state={
                              "Shipping2": {"bol_info": {"image_id": "b1"},
                                            "proforma_info": {"image_id": "p1"}},
                              "Shipping4": {"approval_info": {"image_id": "a1"},
                                            "approved_by": "FD Log",
                                            "approved_time": "2026-07-12 09:00",
                                            "confirm_attached_sheet": True,
                                            "confirm_insured": True}})
        d = checklists.build_shipping_checklist_dict(
            cl, {"system_name": "S", "system_id": 5, "subsystem_name": "SS",
                 "subsystem_id": 998, "part_type_name": "T",
                 "part_type_id": "D00599800007"}, "POC Person", "poc@x.org", True)
        self.assertEqual(d["Image ID for BoL"], "b1")
        self.assertEqual(d["FD Logistics team final approval (date in CST)"],
                         "2026-07-12 09:00")
        self.assertEqual(d["POC Email"], ["poc@x.org"])
        self.assertTrue(d["This shipment has been adequately insured for transit"])

    def test_wrapup_csv_named_per_procedure(self):
        # #81: ShippingChecklist_<PID>_<username>_<timestamp>.csv
        cl = BoxChecklist(instance="dev", part_id=BOX, workflow="shipping",
                          route="confirm_surf", state={})
        filename, _text = checklists.build_shipping_csv(
            cl, {"subcomponents": {}}, "P", "p@x.org", "hajime")
        self.assertRegex(
            filename,
            rf"^ShippingChecklist_{BOX}_hajime_\d{{4}}-\d{{2}}-\d{{2}}-\d{{2}}-\d{{2}}\.csv$")

    def test_final_approval_mailto_names_uploaded_documents(self):
        # #78: the draft's attach reminder names the actual scene-2 uploads.
        from urllib.parse import quote, unquote
        cl = BoxChecklist(instance="dev", part_id=BOX, workflow="shipping",
                          route="confirm_surf", state={
                              "Shipping2": {
                                  "bol_info": {"image_id": "b1", "filename": "bol.pdf"},
                                  "proforma_info": {"image_id": "p1", "filename": "pi.pdf"}}})
        url = checklists.shipping_mailto(cl, "POC Person", "poc@x.org",
                                         "Chao Zhang", "chao@bnl.gov")
        self.assertTrue(url.startswith("mailto:sdshipments@fnal.gov?"))
        self.assertIn(
            "subject=" + quote(f"Request for the final approval for shipment PID = {BOX}"),
            url)
        body = unquote(url.split("&body=")[1])
        # #80: the doc's template (p.17), not the Dashboard's "request a
        # new shipment" body.
        self.assertIn("I, Chao Zhang, would like to request your final "
                      "approval for this shipment.", body)
        self.assertIn(f"The DUNE PID for this shipment is {BOX}.", body)
        self.assertIn("Please find the two attached files;", body)
        self.assertIn("- bol.pdf", body)
        self.assertIn("- pi.pdf", body)
        self.assertIn("- POC Person <poc@x.org>", body)
        self.assertIn("[Attach bol.pdf and pi.pdf before sending", body)
        # The preview shows the same wording.
        html = checklists.shipping_email_html(cl, "POC Person", "poc@x.org",
                                              "Chao Zhang", "chao@bnl.gov")
        self.assertIn("I, Chao Zhang, would like to request your final "
                      "approval for this shipment.", html)
        self.assertIn("Please find the two attached files;", html)
        self.assertIn("<li>bol.pdf</li>", html)

    def test_domestic_mailto_reminds_bol_only(self):
        from urllib.parse import unquote
        cl = BoxChecklist(instance="dev", part_id=BOX, workflow="shipping",
                          route="confirm_surf",
                          state={"Shipping2": {"bol_info": {"image_id": "b1"}}})
        url = checklists.shipping_mailto(cl, "P", "p@x.org", "S", "s@x.org")
        body = unquote(url.split("&body=")[1])
        self.assertIn("Please find the attached file;", body)
        self.assertIn("[Attach the Bill of Lading before sending", body)
        self.assertNotIn("Proforma", body)


class SceneCleanTest(TestCase):
    """#76: datetime normalization is per-field — a blanket T→space used to
    eat every capital T in names and comments."""

    def test_text_fields_keep_capital_t(self):
        d, err = checklists.clean_shipping_scene(
            5, False, "Domestic",
            {"shipment_time": "2026-07-13T08:00", "comments": "The Truck left",
             "affirm_shipment": "on"}, {})
        self.assertIsNone(err)
        self.assertEqual(d["shipment_time"], "2026-07-13 08:00")
        self.assertEqual(d["comments"], "The Truck left")

    def test_approver_name_keeps_capital_t(self):
        d, _err = checklists.clean_shipping_scene(
            4, False, "Domestic",
            {"approved_by": "Tom T.", "approved_time": "2026-07-12T09:00"}, {})
        self.assertEqual(d["approved_by"], "Tom T.")
        self.assertEqual(d["approved_time"], "2026-07-12 09:00")

    def test_receiving_arrived_normalized_comments_untouched(self):
        d, err = checklists.clean_receiving_scene(
            2, {"location_id": "186", "arrived": "2026-07-23T14:42",
                "comments": "To BNL", "affirm_update": "on"})
        self.assertIsNone(err)
        self.assertEqual(d["arrived"], "2026-07-23 14:42")
        self.assertEqual(d["comments"], "To BNL")


class ShippingFlowTest(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("w", "w@w.io", "pw")
        self.client.force_login(self.user)
        _leaf()

    def _run_to_scene(self, api, scene):
        self.client.post(PAGE, {"action": "start", "route": "confirm_surf"})
        if scene >= 2:
            self.client.post(PAGE, {"action": "advance", "confirm_list": "on"})
        if scene >= 3:
            self.client.post(PAGE, {"action": "advance",
                                    "bol_file": _pdf("bol.pdf"),
                                    "proforma_file": _pdf("proforma.pdf")})
        if scene >= 4:
            self.client.post(PAGE, {"action": "advance",
                                    "confirm_email_contents": "on"})

    def test_document_uploads_use_dashboard_comments(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            self._run_to_scene(api, 3)
        comments = [c.kwargs["comments"] for c in api.post_component_image.call_args_list]
        self.assertEqual(comments, ["shipping_bol", "shipping_proforma"])
        # #81: the procedure's upload naming, <stem>_<username>_<ts>.
        names = [c.args[2] for c in api.post_component_image.call_args_list]
        self.assertRegex(names[0], r"^BoL_w_\d{8}_\d{6}\.pdf$")
        self.assertRegex(names[1], r"^ProformaInvoice_w_\d{8}_\d{6}\.pdf$")
        cl = BoxChecklist.for_instance("dev").get(part_id=BOX)
        self.assertEqual(cl.state["Shipping2"]["bol_info"]["image_id"], "doc1")

    def test_procedure_guidance_rendered(self):
        # #81: the carrier instructions on scene 2 and the recipient
        # address on the ship step.
        api = _api()
        m1, m2 = _mocked(api)
        cl = BoxChecklist.objects.create(
            instance="dev", part_id=BOX, workflow="shipping",
            route="confirm_surf", current_scene=2)
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
            self.assertIn("Through Seaway BoL", html)
            self.assertIn("Through BoL with an express release", html)
            cl.current_scene = 5
            cl.save()
            html = self.client.get(PAGE).content.decode()
        self.assertIn("Dakota Warehouse", html)
        self.assertIn("1313 E. Saint Patrick St.", html)

    def test_scene2_needs_the_invoice_not_the_bol(self):
        # #239: the Bill of Lading may wait for step 6; an International
        # shipment's final invoice from the forwarder may not.
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            self._run_to_scene(api, 2)
            html = self.client.get(PAGE).content.decode()
            self.assertIn("Service type: <b>International</b>", html)
            self.assertIn("from Step 4 of the pre-shipping checklist", html)
            self.assertIn("Bill of Lading or Air Way Bill (image/PDF)", html)
            self.assertIn("no need to provide a Bill of Lading at this point", html)
            self.assertIn('href="?invoice=1">Generate your Proforma/Commercial Invoice template</a>', html)
            resp = self.client.post(PAGE, {"action": "advance"}, follow=True)
            self.assertIn("Proforma Invoice", resp.content.decode())
            cl = BoxChecklist.for_instance("dev").get(part_id=BOX)
            self.assertEqual(cl.current_scene, 2)
            self.client.post(PAGE, {"action": "advance", "proforma_file": _pdf("pi.pdf")})
            cl.refresh_from_db()
            self.assertEqual(cl.current_scene, 3)
            html = self.client.get(PAGE).content.decode()
        self.assertIn("Please find the attached file;", html)
        self.assertNotIn("Bill of Lading", html)                     # none uploaded, none listed

    def test_domestic_scene2_asks_for_no_invoice(self):
        api = _api(spec={"Pre-Shipping Checklist": [{"HTS code": None}]})
        m1, m2 = _mocked(api)
        with m1, m2:
            self._run_to_scene(api, 2)
            html = self.client.get(PAGE).content.decode()
            self.assertIn("Service type: <b>Domestic</b>", html)
            self.assertNotIn("Proforma", html)
            self.assertNotIn("?invoice=1", html)
            self.client.post(PAGE, {"action": "advance"})               # nothing to upload
            cl = BoxChecklist.for_instance("dev").get(part_id=BOX)
            self.assertEqual(cl.current_scene, 3)
            html = self.client.get(PAGE).content.decode()
        self.assertNotIn("Please find the attached", html)              # an email with no document

    def test_service_type_is_the_preshipping_runs_before_it_reaches_hwdb(self):
        # Chao 2026-11-30: a pre-shipping run in Explorer that has not written
        # to HWDB yet (or a box whose spec says nothing) still decides whether
        # the invoice is asked — and the page says which it is.
        pre = BoxChecklist.objects.create(
            instance="dev", part_id=BOX, workflow="preshipping", route="confirm_surf", current_scene=5,
            state={"PreShipping4a": {"shipping_service_type": "International", "hts_code": "8543.70"}})
        api = _api(spec={})
        m1, m2 = _mocked(api)
        with m1, m2:
            self._run_to_scene(api, 2)
            html = self.client.get(PAGE).content.decode()
            self.assertIn("Service type: <b>International</b>", html)
            self.assertIn("Proforma Invoice, final version from the FF", html)
            self.client.post(PAGE, {"action": "advance"})
            cl = BoxChecklist.for_instance("dev").get(part_id=BOX, workflow="shipping")
            self.assertEqual(cl.current_scene, 2)                       # the invoice is required
            pre.state["PreShipping4a"]["shipping_service_type"] = "Domestic"
            pre.save()
            self.assertIn("Service type: <b>Domestic</b>", self.client.get(PAGE).content.decode())
            pre.delete()                                                # no run, nothing in HWDB
            html = self.client.get(PAGE).content.decode()
        self.assertIn("Service type: <b>Domestic</b>", html)
        self.assertIn("records none", html)
        self.assertEqual(checklists.service_type_of(None, PRESHIP_SPEC), ("International", True))
        self.assertEqual(checklists.service_type_of(None, {}), ("Domestic", False))

    def test_invoice_template_is_filled_from_the_preshipping_run(self):
        from io import BytesIO

        from pypdf import PdfReader
        BoxChecklist.objects.create(
            instance="dev", part_id=BOX, workflow="preshipping", route="confirm_surf",
            current_scene=9, completed_at=timezone.now(), state={
                "PreShipping4a": {"hts_code": checklists.HTS_DEFAULT, "shipment_country": "Switzerland",
                                  "delivery_address": "Somewhere else"},
                "PackingList": {"rows": [{"pkg": "1", "qty": "3", "unit": "", "description": "FEB batch",
                                          "pid": "D05700300001-00012", "country": "Switzerland"},
                                         {"pkg": "2", "qty": "1", "unit": "", "description": "Cable",
                                          "pid": "", "country": "Switzerland"}]}})
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            resp = self.client.get(PAGE + "?invoice=1")
        # Chao 2026-11-30: the documents stay within reach on the later steps
        # and the Done card — the pre-shipping run's, and the invoice template.
        cl = BoxChecklist.objects.create(instance="dev", part_id=BOX, workflow="shipping",
                                         route="confirm_surf", current_scene=2)
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
            pre = f"/hw/dev/part/{BOX}/preship/?doc="
            for key in ("xlsx", "csv", "questionnaire"):                # the questionnaire: Domestic or not
                self.assertIn(f'<a href="{pre}{key}"', html)
            self.assertNotIn('<a href="?invoice=1" title', html)         # step 2 has its own button
            for scene, done in ((3, None), (6, None), (7, timezone.now())):
                cl.current_scene, cl.completed_at = scene, done
                cl.save()
                html = self.client.get(PAGE).content.decode()
                self.assertIn('<a href="?invoice=1" title="">Proforma/Commercial Invoice template (PDF)</a>', html)
                self.assertIn(f'<a href="{pre}xlsx"', html)
        self.assertEqual(resp["Content-Type"], "application/pdf")
        self.assertRegex(resp["Content-Disposition"],
                         rf'filename="LBNF_DUNE_Proforma_Invoice_{BOX}_\d{{8}}_\d{{6}}\.pdf"')
        reader = PdfReader(BytesIO(resp.content))
        fields = {k: v.get("/V") for k, v in reader.get_fields().items()}
        self.assertEqual(fields["Row1_Qty"], "3")
        self.assertEqual(fields["Row1_Description"], "FEB batch\nPID: D05700300001-00012")
        self.assertEqual(fields["Row1_HTS"], "8543.90.8845\n“Parts of Particle Accelerators”")
        self.assertTrue(reader.get_fields()["Row1_HTS"]["/Ff"] & 4096)  # multi-line: the name wraps under the code
        self.assertEqual(fields["Row2_Description"], "Cable")
        self.assertEqual(fields["Row1_Country"], "Switzerland")
        self.assertEqual(fields["Ship_To"], "Somewhere else")
        self.assertFalse(fields["Row1_Value"] or fields["Total"] or fields["Shipper"])
        self.assertFalse(any((f.get("/Ff") or 0) & 1 for f in reader.get_fields().values()))   # none read-only
        text = reader.pages[0].extract_text()
        self.assertIn("Batavia, IL 60510-5011 USA", text)               # the template's own top half
        self.assertIn("Incoterms:", text)
        self.assertEqual(text.count("LBNF/DUNE Scientific Project."), 2)    # the bold lead, on every row
        self.assertNotIn("[Country]", text)                             # no placeholder left
        self.assertNotIn("shipping to", text)                           # the PID column is gone

    def test_invoice_without_a_preshipping_run_lists_the_box(self):
        from io import BytesIO

        from pypdf import PdfReader
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            resp = self.client.get(PAGE + "?invoice=1")
        fields = {k: v.get("/V") for k, v in PdfReader(BytesIO(resp.content)).get_fields().items()}
        self.assertEqual(fields["Row1_Description"], "FEB\nPID: D05700300001-00012")
        self.assertEqual(fields["Row1_HTS"], "8543.70")                 # off the box's spec
        self.assertIn("Dakota Warehouse", fields["Ship_To"])

    def test_scene4_patches_shipping_checklist(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            self._run_to_scene(api, 4)
            self.client.post(PAGE, {
                "action": "advance", "received_approval": "on",
                "approved_by": "FD Log", "approved_time": "2026-07-12T09:00",
                "confirm_attached_sheet": "on", "confirm_insured": "on",
                "approval_file": _pdf("appr.pdf")})
        # #81: the approval upload follows the procedure's naming (p.18).
        self.assertRegex(api.post_component_image.call_args.args[2],
                         r"^LogisticsFinalApprovalEmail_w_\d{8}_\d{6}\.pdf$")
        payload = api.patch_component.call_args.args[1]
        data = payload["specifications"]["DATA"]
        self.assertEqual(data["Existing"], "kept")
        cl_map = {k: v for e in data["Shipping Checklist"] for k, v in e.items()}
        self.assertEqual(cl_map["POC name"], "POC Person")   # from the HWDB spec
        self.assertEqual(cl_map["Image ID for the final approval message"], "doc1")
        self.assertEqual(cl_map["FD Logistics team final approval (date in CST)"],
                         "2026-07-12 09:00")                 # T normalized to space

    def test_scene5_posts_in_transit_and_refreshes(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            self._run_to_scene(api, 4)
            self.client.post(PAGE, {
                "action": "advance", "received_approval": "on",
                "approved_by": "FD Log", "approved_time": "2026-07-12T09:00",
                "confirm_attached_sheet": "on", "confirm_insured": "on",
                "approval_file": _pdf("appr.pdf")})
            self.client.post(PAGE, {
                "action": "advance", "shipment_time": "2026-07-13T08:00",
                "comments": "off it goes", "affirm_shipment": "on"})
        # #262 (Hajime 2026-12-15): the box, then each item linked to it
        payload = {"location": {"id": 0}, "arrived": "2026-07-13 08:00",
                   "comments": "off it goes"}
        self.assertEqual([c.args for c in api.post_location.call_args_list],
                         [(BOX, payload), ("D05700300001-00012", payload)])
        # scene 6 is content with step 2's Bill of Lading; scene 7 wraps up
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
            self.assertIn("Step 6 of 7", html)
            self.assertRegex(html, r"✓ BoL_w_\d{8}_\d{6}\.pdf")
            # Chao 2026-12-01: it went with step 3's email — no upload, no second email
            self.assertIn("sent with the Step 3 email. Nothing to do here.", html)
            self.assertNotIn('name="bol_file"', html)
            self.assertNotIn("Final%20Bill%20of%20Lading", html)
            self.assertNotIn('name="confirm_email_contents"', html)
            patches = api.patch_component.call_count
            self.client.post(PAGE, {"action": "advance"})
            self.assertEqual(api.patch_component.call_count, patches)   # nothing new to record
            self.client.post(PAGE, {"action": "advance"})
        cl = BoxChecklist.for_instance("dev").get(part_id=BOX)
        self.assertIsNotNone(cl.completed_at)

    def test_scene5_stops_at_a_content_items_failed_post(self):
        # #262: the box went In-Transit, an item's post was refused — the
        # step stays, the error names the item.
        api = _api()
        api.post_location.side_effect = [{"status": "OK"}, {"status": "ERROR", "data": "nope"}]
        m1, m2 = _mocked(api)
        with m1, m2:
            self._run_to_scene(api, 4)
            self.client.post(PAGE, {
                "action": "advance", "received_approval": "on",
                "approved_by": "FD Log", "approved_time": "2026-07-12T09:00",
                "confirm_attached_sheet": "on", "confirm_insured": "on",
                "approval_file": _pdf("appr.pdf")})
            r = self.client.post(PAGE, {
                "action": "advance", "shipment_time": "2026-07-13T08:00",
                "affirm_shipment": "on"}, follow=True)
        self.assertContains(r, "location post for D05700300001-00012 failed: nope")
        self.assertEqual(BoxChecklist.for_instance("dev").get(part_id=BOX, workflow="shipping").current_scene, 5)

    def test_scene5_posts_on_the_whole_assembly(self):
        # #264 (Hajime 2026-12-15): the FEB's own items go In-Transit too;
        # a cable's far end is not contents; the box is posted first.
        api = _api()
        tree = {BOX: [("D05700300001-00012", "FEB1")],
                "D05700300001-00012": [("D05700300002-00001", "ASIC1"), ("C00000000001-00001.J1", "J1")]}
        api.get_subcomponents.side_effect = lambda pid: {"data": [
            {"part_id": c, "operation": "mount", "functional_position": pos,
             **({"cable_connector": "J1"} if "." in c else {})} for c, pos in tree.get(pid, [])]}
        m1, m2 = _mocked(api)
        with m1, m2:
            self._run_to_scene(api, 4)
            self.client.post(PAGE, {
                "action": "advance", "received_approval": "on",
                "approved_by": "FD Log", "approved_time": "2026-07-12T09:00",
                "confirm_attached_sheet": "on", "confirm_insured": "on",
                "approval_file": _pdf("appr.pdf")})
            r = self.client.post(PAGE, {
                "action": "advance", "shipment_time": "2026-07-13T08:00",
                "affirm_shipment": "on"}, follow=True)
        posted = [c.args[0] for c in api.post_location.call_args_list]
        self.assertEqual(posted[0], BOX)
        self.assertEqual(sorted(posted[1:]), ["D05700300001-00012", "D05700300002-00001"])
        self.assertContains(r, "Box and 2 item(s) marked In-Transit in HWDB.")

    def test_scene5_stops_when_an_items_contents_cannot_be_read(self):
        api = _api()
        api.get_subcomponents.side_effect = lambda pid: (
            (_ for _ in ()).throw(RuntimeError("down")) if pid == "D05700300001-00012" else {"data": [
                {"part_id": "D05700300001-00012", "type_name": "FEB", "functional_position": "FEB1", "operation": "mount"}]})
        m1, m2 = _mocked(api)
        with m1, m2:
            self._run_to_scene(api, 4)
            self.client.post(PAGE, {
                "action": "advance", "received_approval": "on",
                "approved_by": "FD Log", "approved_time": "2026-07-12T09:00",
                "confirm_attached_sheet": "on", "confirm_insured": "on",
                "approval_file": _pdf("appr.pdf")})
            r = self.client.post(PAGE, {
                "action": "advance", "shipment_time": "2026-07-13T08:00",
                "affirm_shipment": "on"}, follow=True)
        api.post_location.assert_not_called()
        self.assertContains(r, "Could not read the contents of D05700300001-00012; nothing posted.")

    def test_ship_box_passes_over_an_item_already_in_transit_at_that_time(self):
        # Chao 2026-12-15: a step 5 submitted again with the same shipment
        # time wrote five identical In-Transit rows on a test box.
        api = _api()
        api.get_locations.side_effect = lambda pid: {"data": {
            BOX: [{"arrived": "2026-11-05T15:37:00-06:00", "location": {"id": 128, "name": "BNL"}},
                  {"arrived": "2026-11-30T13:52:00-06:00", "location": {"id": 0, "name": "In-Transit"}}],
            "D05700300001-00012": [{"arrived": "2026-11-05T15:37:00-06:00", "location": {"id": 128, "name": "BNL"}}],
        }.get(pid, [])}
        payload = {"location": {"id": 0}, "arrived": "2026-11-30 13:52", "comments": ""}
        posted, err = checklists.ship_box(api, BOX, payload, ["D05700300001-00012"])
        self.assertIsNone(err)
        self.assertEqual(posted, ["D05700300001-00012"])           # the box is there already
        # a different time is a new ship: both posted
        posted, _ = checklists.ship_box(api, BOX, {**payload, "arrived": "2026-12-01 09:00"},
                                        ["D05700300001-00012"])
        self.assertEqual(posted, [BOX, "D05700300001-00012"])

    def test_scene5_submitted_again_posts_nothing(self):
        api = _api()
        api.get_locations.return_value = {"data": [
            {"arrived": "2026-07-13T08:00:00-05:00", "location": {"id": 0, "name": "In-Transit"}}]}
        m1, m2 = _mocked(api)
        with m1, m2:
            self._run_to_scene(api, 4)
            self.client.post(PAGE, {
                "action": "advance", "received_approval": "on",
                "approved_by": "FD Log", "approved_time": "2026-07-12T09:00",
                "confirm_attached_sheet": "on", "confirm_insured": "on",
                "approval_file": _pdf("appr.pdf")})
            r = self.client.post(PAGE, {
                "action": "advance", "shipment_time": "2026-07-13T08:00",
                "affirm_shipment": "on"}, follow=True)
        api.post_location.assert_not_called()
        self.assertContains(r, "Already In-Transit at that time in HWDB; nothing posted.")
        self.assertEqual(BoxChecklist.for_instance("dev").get(part_id=BOX, workflow="shipping").current_scene, 6)

    def test_final_bol_is_posted_after_the_shipment(self):
        # #239: no Bill of Lading in step 2 — step 6 asks for it, posts it
        # and writes the Shipping Checklist again with its image id.
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(PAGE, {"action": "start", "route": "confirm_surf"})
            self.client.post(PAGE, {"action": "advance", "confirm_list": "on"})
            self.client.post(PAGE, {"action": "advance", "proforma_file": _pdf("pi.pdf")})
            self.client.post(PAGE, {"action": "advance", "confirm_email_contents": "on"})
            self.client.post(PAGE, {
                "action": "advance", "received_approval": "on",
                "approved_by": "FD Log", "approved_time": "2026-07-12T09:00",
                "confirm_attached_sheet": "on", "confirm_insured": "on",
                "approval_file": _pdf("appr.pdf")})
            first = {k: v for e in api.patch_component.call_args.args[1]["specifications"]["DATA"]["Shipping Checklist"]
                     for k, v in e.items()}
            self.assertIsNone(first["Image ID for BoL"])
            self.client.post(PAGE, {
                "action": "advance", "shipment_time": "2026-07-13T08:00", "affirm_shipment": "on"})
            cl = BoxChecklist.for_instance("dev").get(part_id=BOX)
            self.assertEqual(cl.current_scene, 6)
            resp = self.client.post(PAGE, {"action": "advance"}, follow=True)
            self.assertIn("final Bill of Lading", resp.content.decode())
            cl.refresh_from_db()
            self.assertEqual(cl.current_scene, 6)
            # Hajime 2026-12-01: the step also sends it to FD Logistics.
            html = resp.content.decode()
            self.assertIn(f"Subject:</td><td>Final Bill of Lading / Air Way Bill for shipment PID = {BOX}", html)
            self.assertIn(f"Please find attached the final Bill of Lading / Air Way Bill for the shipment "
                          f"with DUNE PID {BOX}.", html)
            self.assertIn('href="mailto:sdshipments@fnal.gov?subject=Final%20Bill%20of%20Lading', html)
            api.post_component_image.return_value = {"status": "OK", "image_id": "awb7"}
            resp = self.client.post(PAGE, {"action": "advance", "bol_file": _pdf("awb.pdf")}, follow=True)
            self.assertIn("confirm that you have sent the email", resp.content.decode())
            cl.refresh_from_db()
            self.assertEqual(cl.current_scene, 6)                       # posted, and kept, but not moved on
            self.assertRegex(resp.content.decode(), r"✓ BoL_w_\d{8}_\d{6}\.pdf")
            self.client.post(PAGE, {"action": "advance", "confirm_email_contents": "on"})
        self.assertEqual(api.post_component_image.call_args.kwargs["comments"], "shipping_bol")
        again = {k: v for e in api.patch_component.call_args.args[1]["specifications"]["DATA"]["Shipping Checklist"]
                 for k, v in e.items()}
        self.assertEqual(again["Image ID for BoL"], "awb7")
        self.assertEqual(again["Image ID for the final approval message"], "doc1")
        cl.refresh_from_db()
        self.assertEqual(cl.current_scene, 7)

    def test_a_bol_posted_in_step_2_later_replaces_step_6s(self):
        # A run taken back to step 2 after step 6 took a Bill of Lading: the
        # one posted now is the newer, and step 6 has nothing left to ask.
        cl = BoxChecklist.objects.create(
            instance="dev", part_id=BOX, workflow="shipping", route="confirm_surf", current_scene=2,
            state={"ShippingBoL": {"bol_info": {"filename": "old.pdf", "image_id": "old"},
                                   "confirm_email_contents": True}})
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(PAGE, {"action": "advance", "bol_file": _pdf("bol.pdf"),
                                    "proforma_file": _pdf("pi.pdf")})
            cl.refresh_from_db()
            self.assertNotIn("ShippingBoL", cl.state)
            self.assertEqual(checklists.bol_info(cl.state), cl.state["Shipping2"]["bol_info"])
            cl.current_scene = 6
            cl.save()
            self.assertIn("Nothing to do here.", self.client.get(PAGE).content.decode())

    def test_route_defaults_from_preshipping_run(self):
        BoxChecklist.objects.create(instance="dev", part_id=BOX,
                                    workflow="preshipping",
                                    route="confirm_non_surf", current_scene=8,
                                    completed_at=timezone.now())
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(PAGE, {"action": "start"})
        cl = BoxChecklist.for_instance("dev").get(part_id=BOX, workflow="shipping")
        self.assertEqual(cl.route, "confirm_non_surf")

    def test_non_surf_patches_base_checklist_at_the_ship_step(self):
        # Hajime 2026-11-06: steps 3-4 are off this route for a Domestic
        # shipment, so the Shipping Checklist (base keys alone) goes in with
        # the ship step, before the In-Transit post.
        api = _api({"Pre-Shipping Checklist": [{"POC name": "POC Person"}, {"POC Email": ["poc@x.org"]},
                                               {"HTS code": None}]})
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(PAGE, {"action": "start", "route": "confirm_non_surf"})
            self.client.post(PAGE, {"action": "advance", "confirm_list": "on"})
            self.client.post(PAGE, {"action": "advance"})                  # 2: no docs needed
            cl = BoxChecklist.for_instance("dev").get(part_id=BOX, workflow="shipping")
            self.assertEqual(cl.current_scene, 5)                          # Domestic: no approval email, no approval (3, 4)
            html = self.client.get(PAGE).content.decode()
            self.assertIn('<span class="skip" title="not on this route">Step 3</span>', html)
            self.client.post(PAGE, {"action": "advance",
                                    "shipment_time": "2026-07-13T08:00",
                                    "affirm_shipment": "on"})              # 5
        data = api.patch_component.call_args.args[1]["specifications"]["DATA"]
        cl_map = {k: v for e in data["Shipping Checklist"] for k, v in e.items()}
        self.assertEqual(cl_map["DUNE PID"], BOX)
        self.assertEqual(cl_map["POC name"], "POC Person")
        self.assertNotIn("Image ID for BoL", cl_map)
        self.assertEqual([c[0] for c in api.method_calls if c[0] in ("patch_component", "post_location")],
                         ["patch_component", "post_location", "post_location"])   # box, then its one item (#262)
        cl.refresh_from_db()
        self.assertEqual(cl.current_scene, 7)                              # Domestic: no final-BoL step either

    def test_non_surf_international_runs_the_logistics_steps(self):
        # Hajime 2026-12-01: off SURF an International shipment asks FD
        # Logistics for the final approval and sends the final BoL, as SURF does.
        api = _api()                                                       # the box's spec holds an HTS code
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(PAGE, {"action": "start", "route": "confirm_non_surf"})
            self.client.post(PAGE, {"action": "advance", "confirm_list": "on"})
            html = self.client.get(PAGE).content.decode()
            self.assertNotIn('class="skip"', html)
            self.assertIn("final version from the FF — required", html)
            resp = self.client.post(PAGE, {"action": "advance"}, follow=True)
            self.assertIn("Please select a Proforma Invoice", resp.content.decode())
            self.client.post(PAGE, {"action": "advance", "proforma_file": _pdf("pi.pdf")})
            cl = BoxChecklist.for_instance("dev").get(part_id=BOX, workflow="shipping")
            self.assertEqual(cl.current_scene, 3)
            self.assertIn('name="confirm_email_contents" required', self.client.get(PAGE).content.decode())
            self.client.post(PAGE, {"action": "advance", "confirm_email_contents": "on"})
            self.client.post(PAGE, {
                "action": "advance", "received_approval": "on",
                "approved_by": "FD Log", "approved_time": "2026-07-12T09:00",
                "confirm_attached_sheet": "on", "confirm_insured": "on",
                "approval_file": _pdf("appr.pdf")})
            cl_map = {k: v for e in api.patch_component.call_args.args[1]["specifications"]["DATA"]["Shipping Checklist"]
                      for k, v in e.items()}
            self.assertEqual(cl_map["FD Logistics team final approval (name)"], "FD Log")   # patched at step 4
            patches = api.patch_component.call_count
            self.client.post(PAGE, {"action": "advance", "shipment_time": "2026-07-13T08:00",
                                    "affirm_shipment": "on"})
            self.assertEqual(api.patch_component.call_count, patches)      # not again at the ship step
            cl.refresh_from_db()
            self.assertEqual(cl.current_scene, 6)                          # the final Bill of Lading
            self.client.post(PAGE, {"action": "back"})
            cl.refresh_from_db()
            self.assertEqual(cl.current_scene, 5)
            text = self.client.get(PAGE + "?csv=1").content.decode()
            self.assertIn("FD Logistics team final approval (name),FD Log", text)

    @override_settings(HWDB_WRITE_INSTANCES=["dev"])
    def test_prod_is_forbidden(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            resp = self.client.get("/hw/part/D08120200001-00001/shipping/")
        self.assertEqual(resp.status_code, 403)
