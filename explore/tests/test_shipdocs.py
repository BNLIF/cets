"""Tests for the FD Logistics documents of the shipping checklists (#239):
the packing list (xlsx + csv), the International Shipment Questionnaire and
the packing-list step of the pre-shipping checklist. HWDB is mocked.

    python manage.py test explore
"""

from __future__ import annotations

from io import BytesIO

import openpyxl
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from pypdf import PdfReader

from explore import checklists, shipdocs
from explore.models import BoxChecklist
from explore.tests.test_preship import BOX, PAGE, SCENE_DATA, _api, _cl, _leaf, _mocked

INFO = {"subcomponents": {
    "0": {"Sub-component PID": "P-1", "Component Type Name": "FEB"},
    "1": {"Sub-component PID": "P-2", "Component Type Name": "Cable"}}}
STATE = {"PreShipping3": SCENE_DATA[3], "PreShipping4a": SCENE_DATA[4],
         "PreShipping4b": {**SCENE_DATA[5], "expected_arrival_time": "2026-08-01 15:00"}}


class PackingListTest(TestCase):
    def test_rows_default_to_the_box_contents(self):
        pl = shipdocs.packing_list(STATE, INFO)
        self.assertEqual(pl["rows"], [
            {"pkg": "1", "qty": "1", "unit": "", "description": "FEB", "pid": "P-1", "country": "USA",
             "weight": "", "dimension": ""},
            {"pkg": "2", "qty": "1", "unit": "", "description": "Cable", "pid": "P-2", "country": "USA",
             "weight": "", "dimension": ""}])
        self.assertEqual((pl["weight"], pl["dimension"]), ("40 kg", "1x1x1 m"))   # Step 4's, for the TOTAL line

    def test_a_shipping_orders_rows_are_its_typed_contents(self):
        # #252: nothing is linked into an order — the rows typed on its packing page are the one set.
        typed = [{"pkg": "1", "qty": "2", "unit": "", "description": "crate of tools", "pid": "",
                  "country": "USA", "weight": "", "dimension": ""}]
        self.assertEqual(shipdocs.packing_list(STATE, INFO, typed)["rows"], typed)   # not the linked items…
        stale = {"rows": [{"pkg": "9"}], "notes": "n"}
        pl = shipdocs.packing_list({**STATE, "PackingList": stale}, {}, typed)
        self.assertEqual((pl["rows"], pl["notes"]), (typed, "n"))                    # …nor a run's copy
        self.assertEqual(shipdocs.packing_list(STATE, {}, [])["rows"], [])           # nothing typed yet
        self.assertEqual(shipdocs.packing_list(STATE, {"subcomponents": {}})["rows"], [])   # a box with nothing linked

    def test_a_row_left_blank_is_dropped(self):
        from explore.tests.test_preship import _Post
        post = _Post({"pkg": ["1", "2", " "], "qty": ["1", "", ""], "unit": ["", "", ""],   # a Pkg No. alone is no row
                      "description": ["a", "", ""], "pid": ["", "", ""], "country": ["", "", ""],
                      "weight": ["", "", ""], "dimension": ["", "", ""]})
        d, err = checklists.clean_scene(checklists.PACKING_SCENE, True, post)
        self.assertIsNone(err)
        self.assertEqual([r["description"] for r in d["rows"]], ["a"])

    def test_saved_rows_win(self):
        saved = {"rows": [{"pkg": "1", "qty": "5", "unit": "", "description": "x", "pid": "P", "country": "CH"}],
                 "weight": "12", "dimension": "", "notes": "n"}
        pl = shipdocs.packing_list({**STATE, "PackingList": saved}, INFO)
        self.assertEqual(pl["rows"], saved["rows"])
        # Chao 2026-12-03: the TOTAL line is the box's own — Step 4's, whatever a run once saved
        self.assertEqual((pl["weight"], pl["dimension"], pl["notes"]), ("40 kg", "1x1x1 m", "n"))

    def test_unit_total_is_the_sum_of_qty_times_unit(self):
        rows = [{"qty": "2", "unit": "10"}, {"qty": "3", "unit": ""}, {"qty": "1", "unit": "pcs"},
                {"qty": "", "unit": "4"}]
        self.assertEqual(shipdocs.packing_totals(rows), (6, 20))

    def test_xlsx_has_one_row_per_item_and_the_total_under_them(self):
        for n in (2, 15, 18):
            rows = [{"pkg": str(i), "qty": "2", "unit": "3", "description": "FEB", "pid": f"P-{i}",
                     "country": "USA", **({"weight": "1.5", "dimension": "3x2x1"} if i == 2 else {})}
                    for i in range(1, n + 1)]
            pl = {"rows": rows, "weight": "85", "dimension": "120 × 80 × 60", "notes": "fragile"}
            ws = openpyxl.load_workbook(BytesIO(shipdocs.packing_xlsx(pl)))["Packing List"]
            last, total = 4 + n, 5 + n
            self.assertEqual([c.value for c in ws[5]][:6], [1, 2, 3, "FEB", "P-1", "USA"])
            self.assertEqual([c.value for c in ws[5]][6:8], [None, None])           # a row's own, when typed
            self.assertEqual([c.value for c in ws[6]][6:8], [1.5, "3x2x1"])
            self.assertEqual(ws.cell(last, 5).value, f"P-{n}")
            self.assertEqual(ws.cell(total, 1).value, "TOTAL")
            self.assertEqual(ws.cell(total, 2).value, f"=SUM(B5:B{last})")
            self.assertEqual(ws.cell(total, 3).value, f"=SUMPRODUCT(B5:B{last},C5:C{last})")
            self.assertIsNone(ws.cell(total, 4).value)                               # no "n package(s)"
            self.assertEqual(ws.cell(total, 7).value, 85)
            self.assertEqual(ws.cell(total, 8).value, "120 × 80 × 60")
            self.assertEqual((ws.cell(total + 2, 1).value, ws.cell(total + 2, 2).value), ("Notes:", "fragile"))
            self.assertEqual(ws.cell(last, 1).border.top.style, "thin")              # an added row is framed too
            self.assertTrue(ws.cell(total, 1).font.b)

    def test_csv_carries_the_same_rows(self):
        pl = {"rows": [{"pkg": "1", "qty": "2", "unit": "10", "description": "FEB", "pid": "P-1", "country": "USA"},
                       {"pkg": "2", "qty": "0", "unit": "", "description": "Cable", "pid": "P-2", "country": "USA",
                        "weight": "1.5", "dimension": "3x2x1"}],
              "weight": "85", "dimension": "1x1x1", "notes": ""}
        lines = shipdocs.packing_csv(pl).splitlines()
        self.assertEqual(lines[0], "Pkg No.,Qty,Unit,Description,Part / Serial No.,Country of Origin,"
                                   "Weight (kg),Dimensions L×W×H (cm)")
        self.assertEqual(lines[1], "1,2,10,FEB,P-1,USA,,")
        self.assertEqual(lines[2], "2,0,,Cable,P-2,USA,1.5,3x2x1")
        self.assertEqual(lines[3], "TOTAL,2,20,,,,85,1x1x1")


class QuestionnaireTest(TestCase):
    def _fields(self, state, **kw):
        reader = PdfReader(BytesIO(shipdocs.questionnaire_pdf(state, **kw)))
        return reader.get_fields()

    def test_filled_from_the_checklist_and_still_editable(self):
        f = self._fields(STATE)
        v = {k: x.get("/V") for k, x in f.items()}
        self.assertEqual(v["POC_Name"], "POC")
        self.assertEqual(v["POC_Email"], "poc@x.org")
        self.assertEqual(v["Consortia_Organization"], "TPC Electronics")
        self.assertEqual(v["Description_of_Items"], "Two crates of boards")
        self.assertEqual(v["Delivery_Address"], "Dakota Warehouse\nRapid City")
        self.assertEqual((v["Shipment_Origin_Country"], v["Shipment_Origin_City"],
                          v["Shipment_Origin_Port_Airport"]), ("USA", "Upton", "JFK"))
        self.assertEqual(v["Freight_Forwarder"], "FF Inc")
        self.assertEqual(v["Air_or_Sea_Freight"], "ground")
        self.assertEqual(v["Estimated_Time_of_Arrival"], "2026-08-01 15:00")
        self.assertEqual(v["Materials_for_Vertical_Drift"], "/Yes")
        self.assertEqual(v["Materials_for_Horizontal_Drift"], "/Off")
        self.assertEqual(v["Attach_Packing_List_Excel"], "/Yes")
        self.assertEqual(v["Attach_Bill_of_Lading_Airway_Bill"], "/Off")
        self.assertFalse(v["Ticket_Number"] or v["Technical_Coordinator_Name"])     # left to type in
        self.assertEqual(len(f), 21)
        self.assertFalse(any((x.get("/Ff") or 0) & 1 for x in f.values()))          # none read-only

    def test_neither_ticks_nothing_and_surf_delivers_to_the_warehouse(self):
        p4a = {**SCENE_DATA[4], "materials_for": "Neither", "delivery_address": "",
               "tc_name": "T. Coordinator", "tc_email": "tc@x.org"}
        v = {k: x.get("/V") for k, x in self._fields({**STATE, "PreShipping4a": p4a}).items()}
        self.assertEqual([v[f"Materials_for_{k}"] for k in ("Vertical_Drift", "Horizontal_Drift", "Both")],
                         ["/Off"] * 3)
        self.assertEqual(v["Delivery_Address"], shipdocs.SD_WAREHOUSE)
        self.assertEqual((v["Technical_Coordinator_Name"], v["Technical_Coordinator_Email"]),
                         ("T. Coordinator", "tc@x.org"))

    def test_no_technical_coordinator_names_the_qa_rep_and_domestic_has_no_port(self):
        # Hajime 2026-11-30: the questionnaire for a Domestic shipment too.
        from explore.tests.test_preship import _Post
        p4a, _err = checklists.clean_scene(4, True, _Post({**SCENE_DATA[4], "shipping_service_type": "Domestic"}))
        v = {k: x.get("/V") for k, x in self._fields(
            {**STATE, "PreShipping2": SCENE_DATA[2], "PreShipping4a": p4a}).items()}
        self.assertEqual((v["Technical_Coordinator_Name"], v["Technical_Coordinator_Email"]),
                         ("QA Rep", "qa@x.org, qa2@x.org"))
        self.assertFalse(v["Shipment_Origin_Port_Airport"])                          # a port typed for International
        self.assertEqual(v["Delivery_Address"], shipdocs.SD_WAREHOUSE)
        self.assertEqual(v["Shipment_Origin_City"], "Upton")


class Step4Test(TestCase):
    """The answers the Logistics documents need, asked on the SURF route."""

    def test_surf_requires_consortium_description_and_materials(self):
        from explore.tests.test_preship import _Post
        for missing, word in (("consortium", "consortium"), ("description", "description"),
                              ("materials_for", "materials"), ("shipment_port", "port"),
                              ("shipment_country", "country")):
            d, err = checklists.clean_scene(4, True, _Post({**SCENE_DATA[4], missing: ""}))
            self.assertIn(word, err)
        d, err = checklists.clean_scene(4, True, _Post({**SCENE_DATA[4], "tc_name": "", "shipment_origin": "x"}))
        self.assertIsNone(err)                                                        # the TC is optional
        self.assertEqual(d["shipment_origin"], "Upton, USA")                          # made of city and country
        d, _err = checklists.clean_scene(4, True, _Post({**SCENE_DATA[4], "delivery_address": "a\r\nb"}))
        self.assertEqual(d["delivery_address"], "a\nb")                              # a textarea's CRLF
        d, _err = checklists.clean_scene(4, True, _Post({**SCENE_DATA[4], "hts_code": "1\r\n“x”"}))
        self.assertEqual(d["hts_code"], "1\n“x”")                                    # code and name, two lines
        d, err = checklists.clean_scene(4, True, _Post({
            **SCENE_DATA[4], "shipping_service_type": "Domestic", "shipment_port": "", "delivery_address": ""}))
        self.assertIsNone(err)                                                        # port: International only
        d, err = checklists.clean_scene(4, False, _Post({
            **SCENE_DATA[4], "shipping_service_type": "Domestic", "consortium": ""}))
        self.assertIn("consortium", err)                                              # Hajime 2026-12-01: every route


class PackingStepTest(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("w", "w@w.io", "pw")
        self.client.force_login(self.user)
        _leaf()

    def test_step_lists_the_box_and_generates_the_documents(self):
        cl = _cl(scene=6, state=dict(STATE))
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
            self.assertIn("Step 6 of 9", html)
            self.assertIn('name="description" value="Analog Front End Board"', html)
            self.assertIn('name="pid" value="D05700300001-00012"', html)
            self.assertIn('name="country" value="USA"', html)
            self.assertIn('<td title="The box’s weight, from Step 4">40 kg</td>', html)   # shown, typed in Step 4
            self.assertNotIn('name="total_weight"', html)
            self.assertIn('name="weight" value=""', html)                       # a row's own, to type
            self.assertIn('name="dimension" value=""', html)
            self.assertNotIn("?doc=", html)                                # nothing generated yet
            self.client.post(PAGE, {"action": "generate", **SCENE_DATA[6]})
            cl.refresh_from_db()
            self.assertEqual(cl.current_scene, 6)                          # Generate stays on the step
            saved = cl.state["PackingList"]
            self.assertEqual(saved["rows"], [{"pkg": "1", "qty": "2", "unit": "10",
                                              "description": "Analog Front End Board",
                                              "pid": "D05700300001-00012", "country": "USA",
                                              "weight": "12.5", "dimension": "30x20x10"}])
            self.assertNotIn("weight", saved)                              # no copy of Step 4's
            self.assertRegex(saved["stamp"], r"^\d{8}_\d{6}$")
            html = self.client.get(PAGE).content.decode()
            for key in ("xlsx", "csv", "questionnaire"):
                self.assertIn(f'href="?doc={key}"', html)
            self.assertIn(f"LBNF_DUNE_Packing_List_{BOX}_{saved['stamp']}.xlsx", html)
            self.assertIn('<td id="ps-pl-unit">20</td>', html)
            xlsx = self.client.get(PAGE + "?doc=xlsx")
            self.assertEqual(xlsx["Content-Disposition"],
                             f'attachment; filename="LBNF_DUNE_Packing_List_{BOX}_{saved["stamp"]}.xlsx"')
            ws = openpyxl.load_workbook(BytesIO(xlsx.content))["Packing List"]
            self.assertEqual([c.value for c in ws[5]][:6],
                             [1, 2, 10, "Analog Front End Board", "D05700300001-00012", "USA"])
            self.assertEqual((ws["G5"].value, ws["H5"].value), (12.5, "30x20x10"))
            self.assertEqual(ws["G6"].value, "40 kg")
            self.assertIn("TOTAL,2,20,,,,40 kg,1x1x1 m", self.client.get(PAGE + "?doc=csv").content.decode())
            pdf = self.client.get(PAGE + "?doc=questionnaire")
            self.assertEqual(pdf["Content-Type"], "application/pdf")
            self.assertEqual(PdfReader(BytesIO(pdf.content)).get_fields()["POC_Name"]["/V"], "POC")
            self.assertEqual(self.client.get(PAGE + "?doc=nope").status_code, 404)
            # Continue keeps the names; the email step lists the documents with the csv.
            self.client.post(PAGE, {"action": "advance", **SCENE_DATA[6]})
            cl.refresh_from_db()
            self.assertEqual((cl.current_scene, cl.state["PackingList"]["stamp"]), (7, saved["stamp"]))
            html = self.client.get(PAGE).content.decode()
            self.assertIn(f"Please find the attached files, LBNF_DUNE_Packing_List_{BOX}_{saved['stamp']}.xlsx and "
                          f"LBNF_DUNE_International_Shipment_Questionnaire_{BOX}_{saved['stamp']}.pdf, that", html)
            self.assertNotIn("Notification_", html)                        # Hajime 2026-12-01: not sent any more
            self.assertNotIn("?csv=1", html)
            self.assertIn('class="ps-btn quiet" href="?doc=xlsx"', html)   # what to attach…
            self.assertNotIn('class="ps-btn quiet" href="?doc=csv"', html)  # …the csv being HWDB's copy
            # Chao 2026-11-30: every step after the packing list keeps the
            # documents within reach, and so does the Done card.
            for scene in (7, 8, 9):
                cl.current_scene = scene
                cl.save()
                html = self.client.get(PAGE).content.decode()
                self.assertIn('<p class="ps-docs">Documents: <a href="?doc=xlsx"', html)
                for key in ("csv", "questionnaire"):
                    self.assertIn(f'<a href="?doc={key}"', html)
            cl.current_scene = 5
            cl.save()
            self.assertNotIn("ps-docs\">", self.client.get(PAGE).content.decode())   # not before it
            cl.current_scene, cl.completed_at = 9, timezone.now()
            cl.save()
            html = self.client.get(PAGE).content.decode()
            self.assertIn('<p class="ps-docs">Documents: <a href="?doc=xlsx"', html)
            self.assertEqual(self.client.get(PAGE + "?doc=csv").status_code, 200)

    def test_reset_rows_and_domestic(self):
        state = {**STATE, "PreShipping4a": {**SCENE_DATA[4], "shipping_service_type": "Domestic"},
                 "PackingList": {"rows": [], "stamp": "20261130_120000"}}
        cl = _cl(scene=6, state=state)
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
            self.assertIn('<tr id="ps-pl-none">', html)                    # the saved (empty) rows
            self.assertIn('<template id="ps-pl-row">', html)               # #252: a row is added by hand…
            self.assertIn('id="ps-pl-add"', html)
            self.assertIn('class="ps-pl-del"', html)                       # …and removed
            self.assertIn('href="?doc=questionnaire"', html)               # Domestic has the questionnaire too
            self.assertNotIn("no International Shipment Questionnaire", html)
            self.assertEqual(self.client.get(PAGE + "?doc=questionnaire")["Content-Type"], "application/pdf")
            self.assertIn(">Resync rows</button>", html)
            self.client.post(PAGE, {"action": "reset_rows"})
            cl.refresh_from_db()
            self.assertNotIn("PackingList", cl.state)
            self.assertIn('name="pid" value="D05700300001-00012"', self.client.get(PAGE).content.decode())

    def test_other_routes_have_the_documents_too(self):
        # Hajime 2026-12-01: the packing list and the questionnaire on every route.
        state = {**STATE, "PreShipping4a": {**SCENE_DATA[4], "shipping_service_type": "Domestic",
                                            "shipment_port": "", "delivery_address": ""}}
        _cl(route="confirm_non_surf", scene=9, state=state)
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
            for key in ("xlsx", "csv", "questionnaire"):
                self.assertIn(f'<a href="?doc={key}"', html)
            self.assertEqual(self.client.get(PAGE + "?doc=xlsx").status_code, 200)
            pdf = self.client.get(PAGE + "?doc=questionnaire")
            v = {k: x.get("/V") for k, x in PdfReader(BytesIO(pdf.content)).get_fields().items()}
            self.assertEqual(v["Delivery_Address"], "SURF")                # off SURF: the destination, no warehouse
            self.client.post(PAGE, {"action": "advance", "confirm_patch_hwdb": "on"})
        self.assertEqual([c.kwargs["comments"] for c in api.post_component_image.call_args_list],
                         ["shipping sheet", "packing list", "international shipment questionnaire"])
        self.assertTrue(BoxChecklist.for_instance("dev").get(part_id=BOX).completed_at)
