"""Tests for consortium checklist forms (#95): schema listing/normalizing,
the fill-out page, prefill (revive) and the submit flow.

    python manage.py test explore
"""

import json
import math
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
import requests
from django.test import TestCase, override_settings

from explore import checklistforms
from explore.models import PackScan, ChecklistDraft, HwdbComponentEvent, InstitutionPref
from hwdb.fnal.bearer import FnalUnavailable

PART = "Z00100300041-00150"
PTID = "Z00100300041"
NAME = "Reception"
PAGE = f"/hw/dev/part/{PART}/checklist/{NAME}/"

SCHEMA = {
    "name": "PCB Segments Interface",
    "test_type_name": "PCB Segments Interface",
    "sections": [
        {"title": "Identification", "fields": [
            {"type": "qr", "label": "PCB Batch PID"},
            {"type": "datetime", "label": "Reception date"},
            {"type": "select", "label": "Segment type", "options": ["G", "J", "C"]},
        ]},
        {"title": "Measurements", "fields": [
            {"type": "row", "fields": [
                {"type": "number", "label": "Dim 1", "units": "cm"},
                {"type": "number", "label": "Dim 2", "units": "cm"},
            ]},
            {"type": "table", "label": "Thickness", "units": "mm",
             "columns": ["P1", "P2"], "nominal": 1.6, "tol": 0.1},
        ]},
        {"title": "Visual Inspection", "fields": [
            {"type": "check", "label": "Planarity"},
            {"type": "textarea", "label": "Anomaly description"},
            {"type": "photo", "label": "Photo 1"},
            {"type": "steps", "label": "Procedure", "steps": ["Unwrap", "Inspect"]},
            {"type": "static", "label": "Drawing", "url": "https://edms.cern.ch/x"},
            {"type": "wibble", "label": "Bogus"},          # unknown → dropped
            {"type": "select", "label": "No options"},     # malformed → dropped
        ]},
    ],
}

PNG = (b"\x89PNG\r\n\x1a\n" + b"0" * 32)


def _api(schema=SCHEMA, prev=None, test_types=("ES",)):
    api = mock.MagicMock()
    api.get_component_type_images.return_value = {"data": [
        {"image_id": "cl1", "image_name": f"Checklist_{PTID}_{NAME}.json",
         "created": "2026-08-01T00:00:00"}]}
    api.get_image_response.return_value = mock.Mock(
        content=json.dumps(schema).encode())
    api.get_tests.return_value = {
        "data": [{"test_data": prev}] if prev is not None else []}
    api.get_test_types.return_value = {
        "data": [{"id": i, "name": t} for i, t in enumerate(test_types)]}
    api.post_test.return_value = {"status": "OK"}
    api.post_test_type.return_value = {"status": "OK"}
    api.post_component_image.return_value = {"status": "OK", "image_id": "img-77"}
    # #103: the Item card's prefill + option lists
    api.get_component.return_value = {"data": {
        "status": {"id": 120, "name": "QA/QC Tests - Passed All"},
        "is_installed": False, "qaqc_uploaded": True, "certified_qaqc": False,
        "manufacturer": None, "location": None,
        "serial_number": "SN-1", "comments": "c",
        "specifications": [{"DATA": {}}]}}
    api.get_component_type.return_value = {"data": {
        "manufacturers": [{"id": 7, "name": "Hajime Inc"}, {"id": 8, "name": "Acme"}],
        "connectors": {}, "properties": {"specifications": [{"datasheet": {"DATA": {}}}]}}}
    api.get_institutions.return_value = {"data": [
        {"id": 128, "name": "BNL", "country": {"code": "US"}}]}
    api.patch_component.return_value = {"status": "OK"}
    api.post_location.return_value = {"status": "OK"}
    return api


ITEM_POST = {"item-card": "1", "item-manufacturer": "8", "item-status": "130",
             "item-qaqc_uploaded": "on", "item-serial_number": "SN-1",
             "item-item_comments": "c", "item-location": "128",
             "item-arrived": "2026-08-26T10:00", "item-test_comments": "looks fine"}


def _memo_client(api):
    """#172: a REAL ``FnalDbApiClient(memo=True)`` whose session answers
    type / sub-component GETs from the MagicMock ``api`` — so a view's
    repeated reads are counted on the mock only when the memo misses."""
    from hwdb.api_client import FnalDbApiClient
    real = FnalDbApiClient("https://x/api", "b", memo=True)

    def fake(method, url, headers=None, json=None, params=None, timeout=None):
        path = url.split("/api/", 1)[1]
        r = mock.Mock(); r.ok = True
        if method == "GET" and path.startswith("component-types/") and path.count("/") == 1:
            r.json.return_value = api.get_component_type(path.split("/")[1])
        elif method == "GET" and path.endswith("/subcomponents"):
            r.json.return_value = api.get_subcomponents(path.split("/")[1])
        elif method == "PATCH" and path.endswith("/subcomponents"):
            r.json.return_value = api.patch_subcomponents(path.split("/")[1], json)
        else:
            raise AssertionError(f"unexpected {method} {path}")
        return r
    real.session.request = fake
    return real


def _mocked(api):
    return (mock.patch("explore.views.mint_for", return_value="bearer"),
            mock.patch("explore.views.FnalDbApiClient", return_value=api))


class SchemaModuleTest(TestCase):
    """checklistforms unit behavior — no HTTP involved."""

    def test_available_groups_newest_per_name(self):
        rows = [
            {"image_id": "a", "image_name": f"Checklist_{PTID}_Reception.json",
             "created": "2026-07-01T00:00:00"},
            {"image_id": "b", "image_name": f"Checklist_{PTID}_Reception.json",
             "created": "2026-08-01T00:00:00"},      # newer version wins
            {"image_id": "c", "image_name": f"Checklist_{PTID}_Assembly.json",
             "created": "2026-07-15T00:00:00"},
            {"image_id": "d", "image_name": f"ES_{PTID}_test.json"},   # not a checklist
            {"image_id": "e", "image_name": f"Checklist_{PTID}_.json"},  # blank name
            "garbage",
        ]
        out = checklistforms.available(None, PTID, rows=rows)
        self.assertEqual([(r["name"], r["image_id"]) for r in out],
                         [("Assembly", "c"), ("Reception", "b")])

    def test_section_when_resolves_to_the_selects_key(self):
        cfg = json.loads(json.dumps(SCHEMA))
        cfg["sections"][1]["when"] = {"field": "Segment type", "equals": "J"}
        cfg["sections"][1]["collapsed"] = True
        cfg["sections"][2]["when"] = {"field": "Segment type", "equals": "X"}  # no such option
        cfg["sections"].append({"title": "Typo", "when": {"field": "Segmnt", "equals": "G"},
                                "fields": [{"type": "text", "label": "t"}]})
        schema = checklistforms.normalize(cfg, NAME)
        secs = {s["title"]: s for s in schema["sections"]}
        self.assertEqual(secs["Measurements"]["when"],
                         {"field": "Segment type", "key": "f0-2", "equals": "J"})
        self.assertTrue(secs["Measurements"]["collapsed"])
        self.assertNotIn("when", secs["Visual Inspection"])   # unmatched option → dropped
        self.assertNotIn("when", secs["Typo"])                # unmatched field → dropped
        self.assertNotIn("collapsed", secs["Identification"])
        # bind/parse are unaffected — hidden sections just post blanks
        bound = checklistforms.bind(schema, None)
        self.assertEqual(bound["sections"][1]["when"]["key"], "f0-2")

    def test_item_fields_default_to_all_and_accept_a_subset(self):
        # #103: absent = every standard field; a list = that subset
        self.assertEqual(checklistforms.normalize(SCHEMA, NAME)["item_fields"],
                         checklistforms.ITEM_FIELDS)
        cfg = {**SCHEMA, "item_fields": ["status", "bogus", "location"]}
        self.assertEqual(checklistforms.normalize(cfg, NAME)["item_fields"],
                         ["status", "location"])
        self.assertEqual(checklistforms.normalize({**SCHEMA, "item_fields": []}, NAME)["item_fields"], [])

    def test_item_values_diff_against_the_record(self):
        schema = checklistforms.normalize(SCHEMA, NAME)
        item = {"status": {"id": 120}, "is_installed": False, "qaqc_uploaded": True,
                "certified_qaqc": False, "manufacturer": None, "location": {"id": 5, "name": "FNAL"},
                "serial_number": "SN-1", "comments": "c"}
        opts = {"manufacturers": [{"value": 8, "label": "Acme"}],
                "institutions": [{"value": 128, "label": "BNL"}]}
        iv = checklistforms.item_values(schema, ITEM_POST, item, opts)
        self.assertEqual(iv["patch"], {"manufacturer": {"id": 8}, "status": {"id": 130}})
        self.assertEqual(iv["location"], {"id": 128})               # changed from FNAL
        self.assertEqual(iv["test_comments"], "looks fine")
        self.assertEqual(iv["record"]["Manufacturer"], {"id": 8, "name": "Acme"})
        self.assertEqual(iv["record"]["Component status"]["name"], "QA/QC Tests - Non-conforming")
        self.assertEqual(iv["record"]["Location"], {"id": 128, "name": "BNL"})
        self.assertTrue(iv["record"]["QA/QC uploaded"])
        self.assertFalse(iv["record"]["Certified QA/QC"])
        # no card in the POST (older drafts / tests) → nothing at all
        self.assertIsNone(checklistforms.item_values(schema, {"f0-0": "x"}, item, opts))
        # same values as the record → empty patch, no location
        same = {"item-card": "1", "item-status": "120", "item-qaqc_uploaded": "on",
                "item-serial_number": "SN-1", "item-item_comments": "c", "item-location": "5"}
        iv2 = checklistforms.item_values(schema, same, item, opts)
        self.assertEqual(iv2["patch"], {})
        self.assertIsNone(iv2["location"])

    def test_available_swallows_failures(self):
        api = mock.MagicMock()
        api.get_component_type_images.side_effect = RuntimeError("boom")
        self.assertEqual(checklistforms.available(api, PTID), [])
        self.assertEqual(checklistforms.available(None, PTID, rows=object()), [])

    def test_normalize_drops_unknown_and_malformed_keeps_rows(self):
        s = checklistforms.normalize(SCHEMA, NAME)
        self.assertEqual(s["name"], "PCB Segments Interface")
        self.assertEqual(s["test_type_name"], "PCB Segments Interface")
        vi = s["sections"][2]
        labels = [f["label"] for f in vi["fields"]]
        self.assertNotIn("Bogus", labels)
        self.assertNotIn("No options", labels)
        # the row groups its children, each leaf carries a stable key
        row = s["sections"][1]["fields"][0]
        self.assertEqual(row["type"], "row")
        self.assertEqual([k["key"] for k in row["fields"]], ["f1-0-0", "f1-0-1"])
        # nominal ± tol becomes min/max and a display range
        table = s["sections"][1]["fields"][1]
        self.assertEqual((table["min"], table["max"]), (1.5, 1.7))
        self.assertEqual(table["range"], "1.5 – 1.7")

    def test_parse_typed_values(self):
        s = checklistforms.normalize(SCHEMA, NAME)
        data = checklistforms.parse(s, {
            "f0-0": " PCB0001 ",              # qr → stripped string
            "f0-2": "C",                      # select
            "f1-0-0": "1709.5",               # number → float
            "f1-0-1": "about 12",             # unparseable → kept verbatim
            "f1-1-c0": "1.6", "f1-1-c1": "",  # table: blank cell omitted
            "f2-0": "pass",                   # tri-state → True
            "f2-3-s0": "on",                  # step 1 done, step 2 not
        })
        self.assertEqual(data["Identification"],
                         {"PCB Batch PID": "PCB0001", "Segment type": "C"})
        self.assertEqual(data["Measurements"],
                         {"Dim 1": 1709.5, "Dim 2": "about 12",
                          "Thickness": {"P1": 1.6}})
        self.assertEqual(data["Visual Inspection"],
                         {"Planarity": True,
                          "Procedure": {"Unwrap": True, "Inspect": False}})

    def test_parse_omits_blank_and_untouched(self):
        s = checklistforms.normalize(SCHEMA, NAME)
        self.assertEqual(checklistforms.parse(s, {"f2-0": ""}), {
            "Visual Inspection": {   # steps always post (all unchecked)
                "Procedure": {"Unwrap": False, "Inspect": False}}})

    def test_bind_fills_values_from_a_previous_submission(self):
        s = checklistforms.normalize(SCHEMA, NAME)
        b = checklistforms.bind(s, {"DATA": {
            "Identification": {"Segment type": "C"},
            "Measurements": {"Dim 1": 1709.5, "Thickness": {"P2": 1.62}},
            "Visual Inspection": {
                "Planarity": False,
                "Photo 1": {"image_id": "img-1", "image_name": "p.jpg"},
                "Procedure": {"Unwrap": True}},
        }})
        self.assertEqual(b["sections"][0]["fields"][2]["value"], "C")
        row = b["sections"][1]["fields"][0]
        self.assertEqual(row["fields"][0]["value"], "1709.5")
        self.assertEqual(row["fields"][1]["value"], "")
        cells = b["sections"][1]["fields"][1]["cells"]
        self.assertEqual([c["value"] for c in cells], ["", "1.62"])
        self.assertEqual([c["name"] for c in cells], ["f1-1-c0", "f1-1-c1"])
        vi = b["sections"][2]["fields"]
        self.assertEqual(vi[0]["value"], "fail")
        self.assertEqual(vi[2]["existing"]["image_id"], "img-1")
        self.assertEqual([i["done"] for i in vi[3]["items"]], [True, False])


class ChecklistPageTest(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("c", "c@c.io", "pw")
        self.client.force_login(self.user)

    def test_renders_every_field_type(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn("PCB Segments Interface", html)
        self.assertIn("Identification", html)                 # section cards
        self.assertIn('name="f0-0"', html)                    # qr input
        self.assertIn("cl-scan", html)                        # …with a Scan button
        self.assertIn('type="datetime-local"', html)
        self.assertIn("<option>C</option>", html)             # select options
        self.assertIn('data-min="1.5"', html)                 # tolerance attrs
        self.assertIn('data-max="1.7"', html)
        self.assertIn("allowed 1.5 – 1.7", html)
        self.assertIn('value="pass"', html)                   # tri-state radios
        self.assertIn('type="file" id="f2-2" name="f2-2"', html)   # photo
        self.assertIn('cl-photo-cam" data-target="f2-2"', html)   # camera button
        self.assertIn('<img class="cl-photo-prev cl-photo-new" alt="" data-lightbox', html)   # #127 preview opens the viewer
        self.assertIn('id="cl-cam-modal"', html)                     # #127 desktop camera
        self.assertIn("Unwrap", html)                         # steps
        self.assertIn("https://edms.cern.ch/x", html)         # static link
        self.assertNotIn("Bogus", html)                       # unknown dropped
        self.assertIn("Submit to HWDB", html)
        self.assertIn('"Submit to HWDB for " + CL_PID + "?"', html)  # the submit question names the item (and a move, when it is one)

    def test_sections_fold_and_follow_a_select(self):
        cfg = json.loads(json.dumps(SCHEMA))
        cfg["sections"][1]["when"] = {"field": "Segment type", "equals": "J"}
        cfg["sections"][2]["collapsed"] = True
        api = _api(schema=cfg)
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn('data-when-key="f0-2" data-when-eq="J"', html)
        self.assertIn("shown when Segment type = J", html)
        self.assertIn('class="es-card cl-sec cl-folded"', html)       # opens folded
        self.assertIn('class="cl-fold" aria-expanded="false">Visual Inspection', html)
        self.assertIn('class="cl-fold" aria-expanded="true">Identification', html)
        self.assertIn("clApplyWhen", html)                             # behavior script

    def test_bind_revives_a_record_another_tool_wrote(self):
        # #183: the iPad app's records (dev D05500200001-00003, type 561)
        # are flat, date their fields 2024-02-14-14-16, and write checkers
        # as words — with a placeholder where nothing was tapped.
        s = checklistforms.normalize({**SCHEMA, "sections": SCHEMA["sections"] + [
            {"title": "Grid", "fields": [
                {"type": "table", "label": "Boards", "columns": [
                    {"label": "Flat", "check": True}, {"label": "Visual", "check": True}]}]}]}, NAME)
        b = checklistforms.bind(s, {"DATA": {
            "Reception date": "2024-02-14-14-16",
            "Segment type": "C",
            "Planarity": "Failed",
            "Boards": {"Flat": "PASSED", "Visual": "Tap here"},
        }})
        ident = b["sections"][0]["fields"]
        self.assertEqual(ident[1]["value"], "2024-02-14T14:16")
        self.assertEqual(ident[2]["value"], "C")
        self.assertEqual(b["sections"][2]["fields"][0]["value"], "fail")
        self.assertEqual([c["value"] for c in b["sections"][3]["fields"][0]["cells"]],
                         ["pass", ""])
        # the Dashboard's space form and the Explorer's own T form bind too;
        # a nested section still wins over a same-named flat key
        b = checklistforms.bind(s, {"DATA": {
            "Identification": {"Reception date": "2026-09-24 15:20"},
            "Reception date": "2024-02-14-14-16",
            "Visual Inspection": {"Planarity": True}, "Planarity": "Failed"}})
        self.assertEqual(b["sections"][0]["fields"][1]["value"], "2026-09-24T15:20")
        self.assertEqual(b["sections"][2]["fields"][0]["value"], "pass")
        self.assertEqual(checklistforms._dt("2026-09-24T15:20"), "2026-09-24T15:20")
        self.assertEqual(checklistforms._dt("Feb 14"), "Feb 14")

    def test_item_card_renders_prefilled_from_the_record(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn('name="item-card" value="1"', html)
        self.assertIn("<option value=\"8\">Acme</option>", html)          # type's manufacturers
        self.assertIn('<option value="120" selected>QA/QC Tests - Passed All', html)
        self.assertIn('name="item-qaqc_uploaded" checked', html)
        self.assertIn('name="item-certified_qaqc">', html)                  # unchecked
        self.assertIn('name="item-location"', html)
        self.assertIn(">BNL</option>", html)
        self.assertIn('name="item-serial_number" value="SN-1"', html)
        self.assertIn("Test comments", html)

    def test_no_item_card_when_the_schema_opts_out(self):
        api = _api(schema={**SCHEMA, "item_fields": []})
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
            self.client.post(PAGE, {"f0-0": "x", **ITEM_POST})
        self.assertNotIn("item-card", html)
        api.patch_component.assert_not_called()
        api.post_location.assert_not_called()

    def test_submit_writes_item_fields_then_location_then_record(self):
        api = _api(test_types=("PCB Segments Interface",))
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(PAGE, {"f0-0": "PCB0001", **ITEM_POST})
        self.assertEqual(api.patch_component.call_args.args[1],
                         {"part_id": PART, "manufacturer": {"id": 8}, "status": {"id": 130}})
        loc = api.post_location.call_args.args[1]
        self.assertEqual(loc["location"], {"id": 128})
        self.assertTrue(loc["arrived"].startswith("2026-08-26T10:00"))
        payload = api.post_test.call_args.args[1]
        self.assertEqual(payload["comments"], "looks fine")                 # test comments
        self.assertEqual(payload["test_data"]["DATA"]["Item"]["Manufacturer"], {"id": 8, "name": "Acme"})
        self.assertEqual(payload["test_data"]["DATA"]["Identification"]["PCB Batch PID"], "PCB0001")
        calls = [c[0] for c in api.method_calls]
        self.assertLess(calls.index("patch_component"), calls.index("post_location"))
        self.assertLess(calls.index("post_location"), calls.index("post_test"))

    def test_unchanged_item_fields_skip_the_writes(self):
        api = _api(test_types=("PCB Segments Interface",))
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(PAGE, {"f0-0": "PCB0001", "item-card": "1", "item-status": "120",
                                    "item-qaqc_uploaded": "on", "item-serial_number": "SN-1",
                                    "item-item_comments": "c"})
        api.patch_component.assert_not_called()
        api.post_location.assert_not_called()
        api.post_test.assert_called_once()

    def test_rev_revives_an_older_submission(self):
        # #184: ?rev=N picks the N-th newest record; a picker lists them all
        api = _api()
        api.get_tests.return_value = {"data": [
            {"created": "2026-09-20T10:00:00", "creator": {"username": "chao"},
             "test_data": {"DATA": {"Identification": {"Segment type": "C"}}}},
            {"created": "2024-02-05T12:28:44", "creator": {"username": "muraz"},
             "test_data": {"DATA": {"Identification": {"Segment type": "G"}}}}]}
        m1, m2 = _mocked(api)
        with m1, m2:
            latest = self.client.get(PAGE).content.decode()
            older = self.client.get(PAGE + "?rev=1").content.decode()
            out_of_range = self.client.get(PAGE + "?rev=7").content.decode()
        self.assertIn('<option value="0" selected>2026-09-20 10:00 · chao (latest)</option>', latest)
        self.assertIn('<option value="1">2024-02-05 12:28 · muraz</option>', latest)
        self.assertIn('<option selected>C</option>', latest)
        self.assertNotIn("An older submission is loaded", latest)
        self.assertIn('<option value="1" selected>', older)
        self.assertIn('<option selected>G</option>', older)
        self.assertIn("An older submission is loaded", older)
        self.assertIn('<option selected>C</option>', out_of_range)   # falls back to the latest
        # a single record: no picker
        api.get_tests.return_value = {"data": [{"test_data": {"DATA": {}}}]}
        with m1, m2:
            one = self.client.get(PAGE).content.decode()
        self.assertNotIn('id="cl-rev"', one)

    def test_prefills_from_the_latest_submission(self):
        api = _api(prev={"DATA": {
            "Measurements": {"Dim 1": 1709.5},
            "Visual Inspection": {
                "Planarity": True,
                "Photo 1": {"image_id": "img-1", "image_name": "p.jpg"}}}})
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn('value="1709.5"', html)
        self.assertNotIn("Pre-filled from the latest submission", html)   # Chao 2026-09-23: less text — the values say it
        self.assertIn("p.jpg", html)                          # existing photo shown
        self.assertIn('class="cl-photo-prev" alt="p.jpg" data-lightbox', html)   # #130 thumbnail
        self.assertIn("/hw/dev/shipment-image/img-1/?thumb=1", html)
        # the checked tri-state: pass radio carries checked
        self.assertIn('value="pass"\n      checked', html.replace("\r", ""))

    def test_submit_posts_photos_first_then_the_test_record(self):
        api = _api()   # type list carries only "ES" → checklist type auto-created
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(PAGE, {
                "f0-0": "PCB0001", "f0-2": "C",
                "f1-0-0": "1709.5", "f1-1-c0": "1.6",
                "f2-0": "fail", "f2-3-s0": "on",
                "f2-2": SimpleUploadedFile("shot.png", PNG,
                                           content_type="image/png"),
            })
        # photo posted onto the item, named for part/checklist/slot
        img_name = api.post_component_image.call_args.args[2]
        self.assertTrue(img_name.startswith(f"CLPhoto_{PART}_{NAME}_f2-2_"))
        # missing test type created (TestTypeIn shape)
        tt = api.post_test_type.call_args.args[1]
        self.assertEqual(tt["name"], "PCB Segments Interface")
        # the record carries the parsed DATA incl. the fresh photo reference
        payload = api.post_test.call_args.args[1]
        self.assertEqual(payload["test_type"], "PCB Segments Interface")
        data = payload["test_data"]["DATA"]
        self.assertEqual(data["Identification"]["PCB Batch PID"], "PCB0001")
        self.assertEqual(data["Measurements"]["Thickness"], {"P1": 1.6})
        self.assertEqual(data["Visual Inspection"]["Planarity"], False)
        self.assertEqual(data["Visual Inspection"]["Photo 1"],
                         {"image_id": "img-77", "image_name": img_name})
        # ordering: the photo upload happens right before the record post —
        # after everything that can refuse the submission (Chao 2026-09-20)
        calls = [c[0] for c in api.mock_calls if c[0] in ("post_component_image", "post_test", "patch_component", "patch_subcomponents", "post_test_type")]
        self.assertEqual(calls[-2:], ["post_component_image", "post_test"])

    def test_a_refused_submit_uploads_no_photo(self):
        # Chao 2026-09-20: four orphan photos on -00149 came from refused submits
        api = _api(schema={**SCHEMA, "sections": [
            {"title": "S", "fields": [{"type": "link", "label": "Child", "type_id": "Z00100300042"},
                                      {"type": "photo", "label": "Shot"}]}]},
                   test_types=("ES", "PCB Segments Interface"))
        api.get_component_type.return_value = {"data": {"connectors": {"P1": "Z00100300042"}, "manufacturers": [],
                                                        "properties": {"specifications": [{"datasheet": {"DATA": {}}}]}}}
        api.get_subcomponents.return_value = {"data": [{"functional_position": "P1", "part_id": "Z00100300042-00009"}]}
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.post(PAGE, {"f0-0": "Z00100300042-00001",
                                           "f0-1": SimpleUploadedFile("shot.png", PNG, content_type="image/png")},
                                    follow=True).content.decode()
        self.assertIn("not linked", html)
        api.post_component_image.assert_not_called()
        api.post_test.assert_not_called()
        # the fill page keeps Enter away from the submit button
        self.assertIn('if (e.key === "Enter" && e.target.matches && e.target.matches("#cl-form input") && e.target.type !== "file") e.preventDefault();', html)

    def test_photo_comment_goes_to_hwdb_and_the_record(self):
        api = _api(test_types=("ES", "PCB Segments Interface"))
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(PAGE, {
                "f2-2": SimpleUploadedFile("shot.png", PNG, content_type="image/png"),
                "f2-2-note": " scratch near pin 3 "})
        self.assertEqual(api.post_component_image.call_args.kwargs["comments"],
                         "scratch near pin 3")
        data = api.post_test.call_args.args[1]["test_data"]["DATA"]
        self.assertEqual(data["Visual Inspection"]["Photo 1"]["comment"], "scratch near pin 3")
        # the record-only edit: no new file, new comment
        api.get_tests.return_value = {"data": [{"test_data": {"DATA": data}}]}
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
            self.assertIn('name="f2-2-note" value="scratch near pin 3"', html)
            self.client.post(PAGE, {"f2-2-note": "fixed"})
        api.post_component_image.assert_called_once()
        data = api.post_test.call_args.args[1]["test_data"]["DATA"]
        self.assertEqual(data["Visual Inspection"]["Photo 1"],
                         {"image_id": "img-77", "image_name": data["Visual Inspection"]["Photo 1"]["image_name"], "comment": "fixed"})

    def test_submit_keeps_the_previous_photo_without_a_new_file(self):
        api = _api(prev={"DATA": {"Visual Inspection": {
            "Photo 1": {"image_id": "img-old", "image_name": "old.jpg"}}}},
            test_types=("ES", "PCB Segments Interface"))
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(PAGE, {"f2-0": "pass"})
        api.post_component_image.assert_not_called()
        api.post_test_type.assert_not_called()    # type already defined
        data = api.post_test.call_args.args[1]["test_data"]["DATA"]
        self.assertEqual(data["Visual Inspection"]["Photo 1"],
                         {"image_id": "img-old", "image_name": "old.jpg"})

    def test_submit_rejects_a_non_image_photo(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(PAGE, {
                "f2-2": SimpleUploadedFile("notes.txt", b"hi",
                                           content_type="text/plain")})
        api.post_test.assert_not_called()

    def test_unknown_checklist_404s(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            resp = self.client.get(f"/hw/dev/part/{PART}/checklist/Nope/")
        self.assertEqual(resp.status_code, 404)

    def test_forbidden_off_a_write_instance(self):
        with override_settings(HWDB_WRITE_INSTANCES=["prod"]):
            resp = self.client.get(PAGE)
        self.assertEqual(resp.status_code, 403)

    def test_anonymous_is_redirected_to_login(self):
        self.client.logout()
        resp = self.client.get(PAGE)
        self.assertEqual(resp.status_code, 302)
        self.assertIn("login", resp["Location"])


# ---- #96: item-spec destination + subcomponent links -------------------------

SCHEMA96 = {
    "name": "Panel prep",
    "test_type_name": "Panel prep",
    "sections": [
        {"title": "Facts", "fields": [
            {"type": "text", "label": "Vendor", "to_spec": True},
            {"type": "number", "label": "X dimension", "to_spec": True},
            {"type": "text", "label": "Operator"},                # NOT to_spec
            {"type": "photo", "label": "Shot", "to_spec": True},  # incapable → off
        ]},
        {"title": "Assembly", "fields": [
            {"type": "link", "label": "FEB board", "position": "FEB1"},
            {"type": "link", "label": "Any cable"},               # auto-position
        ]},
    ],
}


class TextFormattingTest(TestCase):
    """#147 font scale control, #148 markdown-lite in schema text."""
    SCHEMA = {"name": "S", "test_type_name": "S",
              "instructions": "Read **carefully**.\nThen start.",
              "sections": [{"title": "T", "fields": [
                  {"type": "static", "note": "*tilt* the board <b>now</b>"},
                  {"type": "steps", "label": "P", "steps": ["Check **torque**", "Done"]},
                  {"type": "number", "label": "Gap *min*", "units": "mm"}]}]}

    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("t", "t@t.io", "pw"))

    def _page(self):
        m1, m2 = _mocked(_api(schema=self.SCHEMA))
        with m1, m2:
            return self.client.get(PAGE).content.decode()

    def test_filter_bold_italic_breaks_and_escaping(self):
        from explore.templatetags.checklist import clmd
        self.assertEqual(clmd("a **b** *c*\nd <i>x</i> 2*3"),
                         "a <strong>b</strong> <em>c</em><br>d &lt;i&gt;x&lt;/i&gt; 2*3")
        self.assertEqual(clmd(None), "")
        # Hajime 2026-09-29: named links, http(s) only
        self.assertEqual(clmd("see [the drawing](https://edms.cern.ch/d?a=1&b=2) now"),
                         'see <a href="https://edms.cern.ch/d?a=1&amp;b=2" target="_blank" rel="noopener">the drawing</a> now')
        self.assertEqual(clmd("[x](javascript:alert(1))"), "[x](javascript:alert(1))")
        # Hajime 2026-10-01: coloured text — a fixed palette, other tags stay escaped
        self.assertEqual(clmd("<red>**stop**</red> <grey>a\nb</grey> <pink>x</pink> <red>open"),
                         '<span class="clmd-red"><strong>stop</strong></span> <span class="clmd-grey">a<br>b</span> '
                         "&lt;pink&gt;x&lt;/pink&gt; &lt;red&gt;open")

    def test_block_filter_renders_full_markdown(self):
        # #193: instructions and a static note take headings, lists, tables;
        # raw HTML and javascript: links stay out, colour tags still work
        from explore.templatetags.checklist import clmd_block
        html = clmd_block("# Prep\n\nline one\nline two <b>x</b>\n\n- a **b** <red>c</red>\n- [j](javascript:alert(1)) [ok](https://x.y/?a=1&b=2)\n\n| A | B |\n|---|---|\n| 1 | ~~2~~ |\n")
        self.assertIn("<h1>Prep</h1>", html)
        self.assertIn("<p>line one<br>\nline two &lt;b&gt;x&lt;/b&gt;</p>", html)
        self.assertIn('<li>a <strong>b</strong> <span class="clmd-red">c</span></li>', html)
        self.assertIn("<li>[j](javascript:alert(1)) ", html)
        self.assertIn('<a href="https://x.y/?a=1&amp;b=2" target="_blank" rel="noopener">ok</a>', html)
        self.assertIn("<td><s>2</s></td>", html)
        self.assertEqual(clmd_block(None), "")
        # a colour tag doesn't reach across blocks
        self.assertNotIn("clmd-", clmd_block("<red>a\n\nb</red>"))

    def test_instructions_notes_and_steps_render_markdown_lite(self):
        html = self._page()
        self.assertIn('<div class="es-sub cl-md"><p>Read <strong>carefully</strong>.<br>\nThen start.</p>', html)
        self.assertIn('<div class="cl-note cl-md"><p><em>tilt</em> the board &lt;b&gt;now&lt;/b&gt;</p>', html)
        self.assertIn("Check <strong>torque</strong>", html)
        self.assertIn(">Gap <em>min</em> <span class=\"cl-units\">", html)   # visible label
        self.assertIn('for="f0-2"', html)                                     # key untouched

    def test_step_keys_keep_the_raw_text(self):
        s = checklistforms.normalize(self.SCHEMA, NAME)
        data = checklistforms.parse(s, {"f0-1-s0": "on"})
        self.assertEqual(data["T"]["P"], {"Check **torque**": True, "Done": False})

    def test_font_scale_control_on_the_page(self):
        html = self._page()
        self.assertIn('class="cl-scale"', html)
        self.assertIn('data-set="1"', html)
        self.assertIn("var(--cl-scale, 1)", html)
        self.assertIn('var KEY = "cl-scale"', html)


class SpecAndLinkTest(TestCase):
    """#96 runtime: ``to_spec`` values fold into the item's specifications;
    ``link`` fields patch the item's subcomponents ahead of the record."""

    def setUp(self):
        self.user = get_user_model().objects.create_user("s", "s@s.io", "pw")
        self.client.force_login(self.user)

    def _api96(self, **kw):
        api = _api(schema=SCHEMA96, **kw)
        api.get_component.return_value = {"data": {
            "serial_number": "SN-1", "comments": "c",
            "manufacturer": {"id": 7},
            "specifications": [{"Old": 1, "DATA": {"Kept": "yes"}}]}}
        api.get_component_type.return_value = {"data": {
            "connectors": {"FEB1": "D05700300001", "CBL1": "D08100100003"},
            "properties": {"specifications": [{"datasheet": {"DATA": {}}}]}}}
        api.get_subcomponents.return_value = {"data": [
            {"functional_position": "CBL1", "part_id": None}]}
        api.patch_component.return_value = {"status": "OK"}
        api.enable_component.return_value = {"status": "OK"}
        api.patch_subcomponents.return_value = {"status": "OK"}
        return api

    def test_spec_write_needs_data_on_the_type(self):
        # #100: HWDB validates item spec keys against the type template —
        # without DATA there, a non-architect gets told, not a cryptic 400
        api = self._api96()
        api.get_component_type.return_value["data"]["properties"] = {}
        m1, m2 = _mocked(api)
        with m1, m2, mock.patch("explore.views._is_architect", return_value=False):
            self.client.post(PAGE, {"f0-0": "Acme"}, follow=True)
        api.patch_component.assert_not_called()
        api.patch_component_type.assert_not_called()
        api.post_test.assert_not_called()

    def test_architect_gets_data_defined_on_the_type_first(self):
        api = self._api96()
        api.get_component_type.return_value["data"]["properties"] = {
            "specifications": [{"datasheet": {"Note": ""}}]}
        api.patch_component_type.return_value = {"status": "OK"}
        m1, m2 = _mocked(api)
        with m1, m2, mock.patch("explore.views._is_architect", return_value=True):
            self.client.post(PAGE, {"f0-0": "Acme"})
        env = api.patch_component_type.call_args.args[1]
        self.assertEqual(env["properties"]["specifications"]["datasheet"],
                         {"Note": "", "DATA": {}})
        calls = [c[0] for c in api.method_calls]
        self.assertLess(calls.index("patch_component_type"), calls.index("patch_component"))
        api.post_test.assert_called_once()

    def test_normalize_flags(self):
        s = checklistforms.normalize(SCHEMA96, NAME)
        facts = s["sections"][0]["fields"]
        self.assertTrue(facts[0]["to_spec"])
        self.assertFalse(facts[2]["to_spec"])
        self.assertFalse(facts[3]["to_spec"])      # photo can't go to spec
        links = s["sections"][1]["fields"]
        self.assertEqual(links[0]["position"], "FEB1")
        self.assertEqual(links[1]["position"], "")

    def test_form_shows_which_fields_go_to_the_item_specs(self):
        # #96 review: the flag must be visible on the rendered form, not just
        # in the schema JSON — the operator should know where a value lands.
        api = _api(schema=SCHEMA96)
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertEqual(html.count("also saved to the item"), 2)

    def test_spec_values_and_link_requests(self):
        s = checklistforms.normalize(SCHEMA96, NAME)
        data = checklistforms.parse(s, {
            "f0-0": "Acme", "f0-1": "3366", "f0-2": "cz",
            "f1-0": "D05700300001-00012"})
        self.assertEqual(checklistforms.spec_values(s, data),
                         {"Facts": {"Vendor": "Acme", "X dimension": 3366.0}})
        self.assertEqual(checklistforms.link_requests(s, data), [
            {"label": "FEB board", "pid": "D05700300001-00012",
             "position": "FEB1"}])

    def test_resubmission_replaces_the_sections_it_owns(self):
        # #98 review: the item's DATA had this checklist's earlier sections
        # (one since renamed, one with a since-removed label) plus a key
        # someone else wrote — only the owned sections get replaced
        api = self._api96(prev={"DATA": {"Old facts": {"Vendor": "Z"}}})
        api.get_component.return_value["data"]["specifications"] = [{"DATA": {
            "Kept": "yes",
            "Old facts": {"Vendor": "Z"},                 # previous section name → dropped
            "Facts": {"Vendor": "Z", "Stale": 1}}}]      # owned → replaced
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(PAGE, {"f0-0": "Acme"})
        spec = api.patch_component.call_args.args[1]["specifications"]
        self.assertEqual(spec["DATA"], {"Kept": "yes", "Facts": {"Vendor": "Acme"}})

    def test_unchanged_specs_skip_the_patch(self):
        api = self._api96(prev={"DATA": {"Facts": {"Vendor": "Acme"}}})
        api.get_component.return_value["data"]["specifications"] = [{"DATA": {
            "Kept": "yes", "Facts": {"Vendor": "Acme"}}}]
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(PAGE, {"f0-0": "Acme"})
        api.patch_component.assert_not_called()
        api.post_test.assert_called_once()

    def test_submit_patches_specs_and_links_before_the_record(self):
        api = self._api96(test_types=("Panel prep",))
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(PAGE, {
                "f0-0": "Acme", "f0-2": "cz",
                "f1-0": "D05700300001-00012",       # named position
                "f1-1": "D08100100003-00226"})      # auto → first free CBL slot
        # the link patch carries the COMPLETE positions dict
        sub_payloads = [c.args[1] for c in api.patch_subcomponents.call_args_list]
        self.assertEqual(sub_payloads[0]["subcomponents"],
                         {"FEB1": "D05700300001-00012", "CBL1": None})
        self.assertEqual(sub_payloads[1]["subcomponents"]["CBL1"],
                         "D08100100003-00226")
        # the spec patch folds to_spec values into the latest entry's DATA
        spec = api.patch_component.call_args.args[1]["specifications"]
        self.assertEqual(spec["DATA"], {"Kept": "yes", "Facts": {"Vendor": "Acme"}})
        self.assertEqual(spec["Old"], 1)            # datasheet keys ride through
        # …and the record still posts, carrying everything incl. the PIDs
        data = api.post_test.call_args.args[1]["test_data"]["DATA"]
        self.assertEqual(data["Facts"]["Operator"], "cz")
        self.assertEqual(data["Assembly"]["FEB board"], "D05700300001-00012")
        calls = [c[0] for c in api.mock_calls]
        self.assertLess(calls.index("patch_subcomponents"), calls.index("post_test"))
        self.assertLess(calls.index("patch_component"), calls.index("post_test"))

    def test_no_spec_patch_when_nothing_is_flagged(self):
        api = self._api96(test_types=("Panel prep",))
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(PAGE, {"f0-2": "cz"})   # only the manual field
        api.patch_component.assert_not_called()
        api.patch_subcomponents.assert_not_called()

    def test_link_failure_aborts_the_submission(self):
        api = self._api96()
        api.get_subcomponents.return_value = {"data": [
            {"functional_position": "FEB1", "part_id": "D05700300001-09999"}]}
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(PAGE, {"f1-0": "D05700300001-00012"})
        api.patch_subcomponents.assert_not_called()   # occupied by another pid
        api.post_test.assert_not_called()

    def test_already_linked_child_is_a_noop_success(self):
        api = self._api96(test_types=("Panel prep",))
        api.get_subcomponents.return_value = {"data": [
            {"functional_position": "FEB1", "part_id": "D05700300001-00012"}]}
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(PAGE, {"f1-0": "D05700300001-00012"})
        api.patch_subcomponents.assert_not_called()
        api.post_test.assert_called_once()


# ---- #96: the structured editor + live preview -------------------------------

CONFIG_PAGE = f"/hw/dev/checklist-config/{PTID}/"


class ChecklistEditorTest(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("e", "e@e.io", "pw")
        self.client.force_login(self.user)

    def test_new_checklist_starts_blank_with_templates(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(CONFIG_PAGE).content.decode()
        self.assertIn("Create a checklist", html)
        self.assertIn("clc-initial", html)                 # skeleton JSON
        self.assertIn("PCB Segments Interface", html)      # repo templates offered
        self.assertIn("PCB Panel Interface", html)
        self.assertIn(f"?name=Reception", html)            # existing listed
        self.assertIn('class="ff-place"', html)            # placement control (#117)
        self.assertIn("&#8595; same cell", html)
        self.assertIn("&#8594; Specs", html)               # to_spec control
        self.assertIn('<a href="/hw/dev/docs/checklist-editor/" target="_blank" rel="noopener">Full guide &#x2197;</a>', html)   # the header opens the guide in a new tab

    def test_editing_an_existing_checklist_loads_its_raw_json(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(f"{CONFIG_PAGE}?name={NAME}").content.decode()
        self.assertIn("Edit a checklist", html)
        self.assertIn(f"Checklist_{PTID}_{NAME}.json", html)
        self.assertIn("PCB Batch PID", html)               # raw schema embedded

    def test_save_posts_the_named_schema_file(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(CONFIG_PAGE, {
                "cl_name": "Assembly",
                "config_json": json.dumps({"name": "A", "test_type_name": "T",
                                           "sections": []})})
        args = api.post_component_type_image.call_args
        self.assertEqual(args.args[0], PTID)
        self.assertEqual(args.args[2], f"Checklist_{PTID}_Assembly.json")

    def test_a_titled_section_renders_before_it_has_a_field(self):   # #192
        api = _api()
        m1, m2 = _mocked(api)
        cfg = {"name": "A", "test_type_name": "T",
               "sections": [{"title": "Later", "fields": []}, {"title": "", "fields": []}]}
        with m1, m2:
            html = self.client.post(f"{CONFIG_PAGE}preview/", {
                "config_json": json.dumps(cfg), "cl_name": NAME}).content.decode()
        self.assertIn('data-title="Later"', html)     # named: a card already
        self.assertNotIn('data-title=""', html)       # unnamed: nothing yet
        self.assertEqual([s["title"] for s in checklistforms.normalize(cfg, NAME)["sections"]], ["Later"])

    def test_workbench_layout_is_the_same_editor(self):   # #192
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            classic = self.client.get(CONFIG_PAGE).content.decode()
            wb = self.client.get(f"{CONFIG_PAGE}?ui=wb").content.decode()
        self.assertIn("Try the new editor", classic)        # each links to the other
        self.assertNotIn('class="pl-tabs', classic)
        self.assertIn("Classic editor", wb)
        self.assertIn('class="pl-tabs clc-tabs"', wb)       # Plots' strip, on the left
        self.assertIn('data-pane="checklist"', wb)          # Setup first: pick or name a checklist
        self.assertIn('id="clc-vsplit"', wb)
        self.assertIn('id="clc-addsec-below"', wb)
        self.assertIn('ex-side ex-side-bare', wb)           # no hierarchy tree beside the workbench
        self.assertNotIn('ex-side ex-side-bare', classic)
        for el in ('id="clc-top"', 'id="clc-sections"', 'id="clc-jsoncard"', 'id="t-fld"', 'id="f-ttn"'):
            self.assertIn(el, classic); self.assertIn(el, wb)   # one editor DOM in both
        self.assertIn('name="ui" value="wb"', wb)           # the save comes back to the workbench
        with m1, m2:
            r = self.client.post(CONFIG_PAGE, {
                "cl_name": "Assembly", "ui": "wb",
                "config_json": json.dumps({"name": "A", "test_type_name": "T", "sections": []})})
        self.assertIn("&ui=wb", r["Location"])

    def test_save_rejects_bad_names_and_bad_json(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(CONFIG_PAGE, {"cl_name": "", "config_json": "{}"})
            self.client.post(CONFIG_PAGE, {"cl_name": "a/b", "config_json": "{}"})
            self.client.post(CONFIG_PAGE, {"cl_name": "ok", "config_json": "{nope"})
        api.post_component_type_image.assert_not_called()

    def test_save_refuses_names_hwdb_takes_no_position_by(self):
        """Hajime 2026-11-03 (#209): a linking map's slot label or a link
        field's position HWDB would refuse never reaches it; the same label
        on a map that doesn't link is just a label. A period is refused;
        parentheses, a slash and a colon pass (2026-11-18)."""
        api = _api()
        m1, m2 = _mocked(api)
        slot = {"label": "H2.1 type", "x": 1, "y": 2}
        linking = {"name": "A", "test_type_name": "T", "sections": [{"title": "S", "fields": [
            {"label": "Map", "type": "imagemap", "link": True, "slots": [slot]}]}]}
        plain = {"name": "A", "test_type_name": "T", "sections": [{"title": "S", "fields": [
            {"label": "Map", "type": "imagemap", "slots": [slot]}]}]}
        link = {"name": "A", "test_type_name": "T", "sections": [{"title": "S", "fields": [
            {"label": "L", "type": "link", "position": "H2.1 type"}]}]}
        fine = {"name": "A", "test_type_name": "T", "sections": [{"title": "S", "fields": [
            {"label": "L", "type": "link", "position": "1/2 (H2 type):a"}]}]}
        with m1, m2:
            resp = self.client.post(CONFIG_PAGE, {"cl_name": "ok", "config_json": json.dumps(linking)}, follow=True)
            self.assertIn("can’t be HWDB positions", resp.content.decode())
            self.assertIn("H2.1 type", resp.content.decode())
            self.client.post(CONFIG_PAGE, {"cl_name": "ok", "config_json": json.dumps(link)})
            api.post_component_type_image.assert_not_called()
            self.client.post(CONFIG_PAGE, {"cl_name": "ok", "config_json": json.dumps(plain)})
            api.post_component_type_image.assert_called_once()
            self.client.post(CONFIG_PAGE, {"cl_name": "ok", "config_json": json.dumps(fine)})
            self.assertEqual(api.post_component_type_image.call_count, 2)
            html = self.client.get(CONFIG_PAGE).content.decode()
        self.assertIn("badPositionNames()", html)
        self.assertIn('class="ec-hint ff-posbad"', html)

    def test_preview_renders_the_runtime_form(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.post(f"{CONFIG_PAGE}preview/", {
                "config_json": json.dumps(SCHEMA), "cl_name": NAME,
            }).content.decode()
        self.assertIn("Identification", html)              # real section cards
        self.assertIn('name="item-card"', html)            # #103 Item card previews too
        self.assertIn('class="cl-row cl-item-row"', html)  # …and its row wraps in the preview
        self.assertIn('data-min="1.5"', html)              # real tolerance attrs
        self.assertIn('value="pass"', html)                # real tri-state
        self.assertNotIn("<form", html)                    # fragment only

    def test_preview_tolerates_garbage(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.post(f"{CONFIG_PAGE}preview/",
                                    {"config_json": "{nope"}).content.decode()
        self.assertIn("isn’t valid JSON", html)

    def test_editor_offers_roles(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(CONFIG_PAGE).content.decode()
        self.assertIn('id="f-roles"', html)
        self.assertIn("ff-imgfile", html)   # reference-image upload control
        self.assertIn("fs-whenf", html)     # #98 show-only-when pickers
        self.assertEqual(html.count('class="f-itemf"'), 9)   # #103 item-field strip
        self.assertIn("fs-collapsed", html)
        self.assertIn("Variant-dependent sections", html)   # the H/J template

    def test_asset_upload_posts_onto_the_type(self):
        api = _api()
        api.post_component_type_image.return_value = {"status": "OK",
                                                      "image_id": "ref-9"}
        m1, m2 = _mocked(api)
        with m1, m2:
            resp = self.client.post(f"{CONFIG_PAGE}asset/", {
                "image": SimpleUploadedFile("p1-p10.png", PNG,
                                            content_type="image/png")})
        self.assertEqual(resp.json()["image_id"], "ref-9")
        args = api.post_component_type_image.call_args
        self.assertEqual(args.args[0], PTID)
        self.assertTrue(args.args[2].startswith(f"ChecklistImage_{PTID}_"))
        self.assertIn("p1-p10.png", args.kwargs["comments"])

    def test_asset_upload_rejects_non_images(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            resp = self.client.post(f"{CONFIG_PAGE}asset/", {
                "image": SimpleUploadedFile("notes.txt", b"hi",
                                            content_type="text/plain")})
        self.assertEqual(resp.status_code, 400)
        api.post_component_type_image.assert_not_called()

    def test_static_image_id_renders_through_the_proxy(self):
        cfg = {**SCHEMA, "sections": [{"title": "Guide", "fields": [
            {"type": "static", "label": "Where to measure",
             "image_id": "ref-9"}]}]}
        s = checklistforms.normalize(cfg, NAME)
        self.assertEqual(s["sections"][0]["fields"][0]["image_id"], "ref-9")
        api = _api(schema=cfg)
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn("/hw/dev/shipment-image/ref-9/", html)

    def test_static_thumbnail_src_and_click_target(self):
        # #121: the inline copy asks the proxy for a thumbnail (a PDF's first
        # page); the click opens the file itself
        cfg = {**SCHEMA, "sections": [{"title": "Guide", "fields": [
            {"type": "static", "label": "DFD-20-A402", "image_id": "pdf-1"}]}]}
        api = _api(schema=cfg)
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn('data-lb-src="/hw/dev/shipment-image/pdf-1/"', html)
        self.assertIn('src="/hw/dev/shipment-image/pdf-1/?thumb=1"', html)

    def test_proxy_thumb_renders_a_pdf_first_page_once(self):
        # #121: ?thumb=1 on a PDF → PNG of page 1, cached; on an image → as is
        import fitz
        from django.core.cache import cache
        cache.clear()
        doc = fitz.open()
        doc.new_page(width=300, height=200)
        pdf = doc.tobytes()
        api = _api()

        def upstream(blob, ctype):
            return mock.Mock(headers={"Content-Type": ctype},
                             iter_content=lambda chunk_size: iter([blob]))
        api.get_image_response.return_value = upstream(pdf, "application/pdf")
        m1, m2 = _mocked(api)
        with m1, m2:
            r = self.client.get("/hw/dev/shipment-image/pdf-1/?thumb=1")
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r["Content-Type"], "image/png")
            self.assertTrue(r.content.startswith(b"\x89PNG"))
            n = api.get_image_response.call_count
            r = self.client.get("/hw/dev/shipment-image/pdf-1/?thumb=1")
            self.assertTrue(r.content.startswith(b"\x89PNG"))
            self.assertEqual(api.get_image_response.call_count, n)   # cached
            api.get_image_response.return_value = upstream(PNG, "image/png")
            r = self.client.get("/hw/dev/shipment-image/png-1/?thumb=1")
            self.assertEqual(b"".join(r.streaming_content), PNG)     # unrenderable → untouched
            # #130: a wide photo shrinks to 800 px in its own format
            big = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 1600, 900), False)
            api.get_image_response.return_value = upstream(big.tobytes("jpeg"), "image/jpeg")
            r = self.client.get("/hw/dev/shipment-image/jpg-1/?thumb=1")
            self.assertEqual(r["Content-Type"], "image/jpeg")
            self.assertEqual(fitz.Pixmap(r.content).width, 800)
            small = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 300, 200), False).tobytes("png")
            api.get_image_response.return_value = upstream(small, "image/png")
            r = self.client.get("/hw/dev/shipment-image/png-2/?thumb=1")
            self.assertEqual(b"".join(r.streaming_content), small)   # narrow → untouched


# ---- #97: drafts, CSV export, roles gate, new-item flow ----------------------

class DraftAndExportTest(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("d", "d@d.io", "pw")
        self.client.force_login(self.user)

    def _actor(self):
        # no FNAL link in the test session — actor_of falls back to the
        # Django username
        return self.user.get_username()

    def test_save_draft_stores_parsed_data_and_posts_nothing(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(PAGE, {"action": "draft",
                                    "f0-0": "PCB0001", "f1-0-0": "1709.5"})
        api.post_test.assert_not_called()
        api.post_component_image.assert_not_called()
        d = ChecklistDraft.objects.get()
        self.assertEqual(d.part_id, PART)
        self.assertEqual(d.name, NAME)
        self.assertEqual(d.data["Identification"]["PCB Batch PID"], "PCB0001")
        self.assertEqual(d.data["Measurements"]["Dim 1"], 1709.5)

    def test_save_draft_uploads_no_photo(self):
        """#151 (reversing #127): an HWDB upload is permanent, a draft isn't —
        the picked file stays on the device (the page caches it) until Submit."""
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            r = self.client.post(PAGE, {"action": "draft", "f0-0": "PCB0001",
                                        "f2-2": SimpleUploadedFile(
                                            "shot.png", PNG, content_type="image/png")}, follow=True)
        api.post_test.assert_not_called()
        api.post_component_image.assert_not_called()
        d = ChecklistDraft.objects.get()
        self.assertNotIn("Photo 1", d.data.get("Visual Inspection", {}))   # no photo reference drafted
        html = r.content.decode()
        self.assertIn("Photos stay on this device until you submit.", html)
        self.assertIn("open it from any device", html)   # the draft banner says where it lives
        self.assertIn('"cl-photos"', html)               # the device photo cache

    def test_draft_prefills_and_wins_over_the_last_submission(self):
        api = _api(prev={"DATA": {
            "Identification": {"PCB Batch PID": "OLD"},
            "Visual Inspection": {
                "Photo 1": {"image_id": "img-1", "image_name": "p.jpg"}}}})
        ChecklistDraft.objects.create(
            instance="dev", part_id=PART, name=NAME, username=self._actor(),
            data={"Identification": {"PCB Batch PID": "DRAFTED"}})
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn('value="DRAFTED"', html)      # draft wins the field
        self.assertNotIn('value="OLD"', html)
        self.assertIn("p.jpg", html)                # photo reference survives
        self.assertIn("Draft from", html)           # banner + discard control
        self.assertIn("discard_draft", html)

    def test_submit_deletes_the_draft(self):
        api = _api(test_types=("ES", "PCB Segments Interface"))
        ChecklistDraft.objects.create(
            instance="dev", part_id=PART, name=NAME, username=self._actor(),
            data={"Identification": {"PCB Batch PID": "DRAFTED"}})
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(PAGE, {"f0-0": "PCB0001"})
        api.post_test.assert_called_once()
        self.assertEqual(ChecklistDraft.objects.count(), 0)

    def test_discard_draft(self):
        api = _api()
        ChecklistDraft.objects.create(
            instance="dev", part_id=PART, name=NAME, username=self._actor(),
            data={})
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(PAGE, {"action": "discard_draft"})
        self.assertEqual(ChecklistDraft.objects.count(), 0)
        api.post_test.assert_not_called()

    def test_email_button_carries_a_mailto_draft(self):
        api = _api(prev={"DATA": {
            "Identification": {"PCB Batch PID": "PCB0001"},
            "Measurements": {"Thickness": {"P1": 1.6}}}})
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn('href="mailto:?subject=Checklist%20PCB%20Segments%20Interface', html)
        self.assertIn("Identification%20/%20PCB%20Batch%20PID%3A%20PCB0001", html)
        self.assertIn(f"http%3A//testserver{PAGE}", html.replace("%2F", "/"))
        self.assertIn("Email</a>", html)

    def test_csv_save_and_load_live_in_the_browser(self):
        # #158: the form as it stands → CSV on the device, and back; no server round trip, so offline too
        m1, m2 = _mocked(_api())
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn('id="cl-csv-save"', html)
        self.assertIn('id="cl-csv-load"', html)
        self.assertIn('<input type="file" id="cl-csv-file" accept=".csv,text/csv,text/plain" hidden>', html)
        self.assertIn('["Key", "Field", "Value"]', html)
        self.assertIn('out.push([], ["", "== " + title + " =="]);', html)   # the file follows the form's sections
        self.assertIn('var ck = k + "-c" + j;', html)                       # table rows load cell by cell
        self.assertIn('return el.value || "__";', html)                     # empty cells carry a fill-me marker
        self.assertIn('if (MARK.test(v)) v = "";', html)                    # ...which Load reads as empty
        self.assertIn('el.hasAttribute("data-formula"))', html)             # formula cells recompute, never load
        self.assertIn('a.download = "Checklist_" + CL_PID + "_" + NAME + ".csv"', html)
        self.assertIn("window.clApply = function (v, n)", html)   # Load fills the form like the autosave restore
        self.assertIn('rows = parse(t, ";")', html)               # a spreadsheet's semicolon CSV loads too
        self.assertNotIn("?export=csv", html)
        with m1, m2:
            self.assertEqual(self.client.get(f"{PAGE}?export=csv").status_code, 200)   # just the page now

    def test_email_button_absent_without_a_submission(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertNotIn("mailto:", html)

    def test_email_body_skips_blanks_and_truncates(self):
        schema = checklistforms.normalize(SCHEMA, NAME)
        body = checklistforms.email_body(schema, PART, {"DATA": {
            "Identification": {"PCB Batch PID": "PCB0001"}}}, "http://x/p", "2026-08-26 10:00")
        self.assertIn("Submitted: 2026-08-26 10:00", body)
        self.assertIn("Identification / PCB Batch PID: PCB0001", body)
        self.assertNotIn("Dim 1", body)                       # blank → skipped
        self.assertNotIn("Drawing", body)                     # static → skipped
        long = checklistforms.email_body(schema, PART, {"DATA": {
            "Visual Inspection": {"Anomaly description": "x" * 5000}}}, "http://x/p")
        self.assertLess(len(long), checklistforms.EMAIL_BODY_MAX + 100)
        self.assertIn("truncated", long)


CFG_GATED = {**SCHEMA, "roles": [41]}


class RolesGateTest(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("r", "r@r.io", "pw")
        self.client.force_login(self.user)

    def _whoami(self, api, role_ids):
        api.whoami.return_value = {"data": {
            "roles": [{"id": r, "name": f"role{r}"} for r in role_ids]}}

    def test_submission_refused_without_the_role(self):
        api = _api(schema=CFG_GATED, test_types=("PCB Segments Interface",))
        self._whoami(api, [7])
        api.get_roles.return_value = {"data": [{"id": 41, "name": "PDS tester"}, {"id": 7, "name": "CE tester"}]}
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.post(PAGE, {"f0-0": "PCB0001"}, follow=True).content.decode()
        api.post_test.assert_not_called()
        self.assertIn("needs one of: PDS tester)", html)      # by name, not "41"

    def test_submission_allowed_with_the_role(self):
        api = _api(schema=CFG_GATED, test_types=("PCB Segments Interface",))
        self._whoami(api, [41, 7])
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(PAGE, {"f0-0": "PCB0001"})
        api.post_test.assert_called_once()

    def test_form_names_the_required_roles(self):
        # Chao 2026-09-23: names, not ids, and whether the account holds one — before filling anything
        api = _api(schema=CFG_GATED)
        api.get_roles.return_value = {"data": [{"id": 41, "name": "PDS tester"}, {"id": 7, "name": "CE tester"}]}
        self._whoami(api, [7])
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn("Submitting this checklist needs one of the HWDB roles <b>PDS tester</b>. Your account holds <b>role7</b>, so the submit will be refused.", html)
        self.client.logout(); self.client.force_login(self.user)   # a fresh session: roles are session-cached
        self._whoami(api, [41])
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn("Submitting needs one of the HWDB roles <b>PDS tester</b> — your account holds one.", html)
        self.assertNotIn("will be refused", html)

    def test_form_falls_back_to_role_ids_when_the_listing_fails(self):
        api = _api(schema=CFG_GATED)      # get_roles / whoami unconfigured: nothing readable
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn("Submitting needs one of the HWDB roles <b>41</b>.", html)

    def test_ungated_schema_never_calls_whoami(self):
        api = _api(test_types=("PCB Segments Interface",))
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(PAGE, {"f0-0": "PCB0001"})
        api.whoami.assert_not_called()
        api.post_test.assert_called_once()


NEW_PAGE = f"/hw/dev/part-new/{PTID}/"
NEW_PID = f"{PTID}-00777"


class ItemCreateTest(TestCase):
    """#97: the separate New-Item page — create first, then land in the
    type's checklist (one continuous motion when there's exactly one)."""

    def setUp(self):
        self.user = get_user_model().objects.create_user("n", "n@n.io", "pw")
        self.client.force_login(self.user)

    def _api_create(self, **kw):
        api = _api(**kw)
        api.get_institutions.return_value = {"data": [
            {"id": 128, "name": "BNL", "country": {"code": "US"}}]}
        api.get_component_type.return_value = {"data": {
            "manufacturers": [{"id": 7}],
            "properties": {"specifications": [{"datasheet": {"Note": ""}}]}}}
        api.create_component.return_value = {"status": "OK", "part_id": NEW_PID}
        return api

    # ---- #167: sub-components minted and linked along with the item ----
    CHILD = "D00900100002"
    CONNECTORS = {"A": CHILD, "B": CHILD, "C": CHILD, "D": CHILD, "X": ""}

    def _api_children(self):
        api = self._api_create()
        api.get_component_type.return_value["data"]["connectors"] = dict(self.CONNECTORS)
        n = iter(range(1, 10))
        api.create_component.side_effect = lambda tid, payload: {
            "status": "OK", "part_id": NEW_PID if tid == PTID else f"{tid}-{next(n):05d}"}
        api.patch_component.return_value = {"status": "OK"}
        api.enable_component.return_value = {"status": "OK"}
        api.patch_subcomponents.return_value = {"status": "OK"}
        return api

    def test_form_offers_the_positions_child_types_and_preticks_the_remembered(self):
        from explore.models import ChildMintSetting
        api = self._api_children()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(NEW_PAGE).content.decode()
        self.assertIn(f'name="mint_child" value="{self.CHILD}">', html)   # offered, not ticked
        self.assertIn(f"4 × {self.CHILD}", html)
        self.assertIn("A, B, C, D", html)
        self.assertIn(f'<option value="110" selected>', html)   # default: Waiting on QA/QC
        ChildMintSetting.objects.create(instance="dev", part_type_id=PTID, children=[
            {"type_id": self.CHILD, "status_id": 120, "qaqc_uploaded": True, "certified_qaqc": True}])
        with m1, m2:
            html = self.client.get(NEW_PAGE).content.decode()
        self.assertIn(f'name="mint_child" value="{self.CHILD}" checked>', html)
        self.assertIn(f'<option value="120" selected>', html)
        self.assertIn(f'name="up_{self.CHILD}" value="1" checked>', html)

    def test_post_mints_children_patches_flags_and_links_once(self):
        from explore.models import ActivityEvent, ChildMintSetting
        api = self._api_children()
        m1, m2 = _mocked(api)
        with m1, m2, mock.patch("explore.views._is_architect", return_value=True):
            resp = self.client.post(NEW_PAGE, {"institution_id": "128", "mint_child": [self.CHILD],
                                               f"status_{self.CHILD}": "120", f"up_{self.CHILD}": "1",
                                               f"cert_{self.CHILD}": "1", "remember_children": "1"}, follow=True)
        creates = api.create_component.call_args_list
        self.assertEqual([c.args[0] for c in creates], [PTID] + [self.CHILD] * 4)
        child = creates[1].args[1]
        self.assertEqual((child["component_type"], child["serial_number"], child["institution"], child["country_code"]),
                         ({"part_type_id": self.CHILD}, f"{NEW_PID}-A", {"id": 128}, "US"))
        self.assertEqual(child["manufacturer"], {"id": 7})
        self.assertIn(f"Sub-component of {NEW_PID}, position A", child["comments"])
        # born linkable: the status + flags ride in the create payload (no enable, no patch)
        self.assertEqual((child["status"], child["qaqc_uploaded"], child["certified_qaqc"]),
                         ({"id": 120}, True, True))
        api.enable_component.assert_not_called()
        api.patch_component.assert_not_called()
        names = [c[0] for c in api.mock_calls if c[0] in ("create_component", "patch_subcomponents")]
        self.assertEqual(names, ["create_component"] * 5 + ["patch_subcomponents"])
        api.patch_subcomponents.assert_called_once_with(NEW_PID, {
            "component": {"part_id": NEW_PID},
            "subcomponents": {"A": f"{self.CHILD}-00001", "B": f"{self.CHILD}-00002",
                              "C": f"{self.CHILD}-00003", "D": f"{self.CHILD}-00004", "X": None}})
        html = resp.content.decode()
        self.assertIn("with 4 sub-components minted and linked", html)
        self.assertIn(f"A: {self.CHILD}-00001", html)
        self.assertEqual(ActivityEvent.objects.filter(kind=ActivityEvent.KIND_MINTED).count(), 5)
        self.assertEqual(ChildMintSetting.objects.get(part_type_id=PTID).children,
                         [{"type_id": self.CHILD, "status_id": 120, "qaqc_uploaded": True, "certified_qaqc": True}])

    def test_a_position_accepting_several_types_offers_the_choice(self):
        """#210: such a position is a row of its own with a type picker; the
        pick mints that type for it, and remembering keeps the pick by
        position."""
        from explore.models import ChildMintSetting
        other = "D00900100003"
        api = self._api_children()
        api.get_component_type.return_value["data"]["connectors"] = {"A": self.CHILD, "M": f"{self.CHILD},{other}"}
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(NEW_PAGE).content.decode()
        self.assertIn('name="mint_child" value="pos:M">', html)
        self.assertIn(f'<select name="type_pos:M"><option value="{self.CHILD}" selected>', html)
        self.assertIn(f'<option value="{other}">', html)
        with m1, m2, mock.patch("explore.views._is_architect", return_value=True):
            self.client.post(NEW_PAGE, {"institution_id": "128", "mint_child": ["pos:M"],
                                        "type_pos:M": other, "status_pos:M": "120", "remember_children": "1"})
        creates = api.create_component.call_args_list
        self.assertEqual([c.args[0] for c in creates], [PTID, other])
        self.assertEqual(creates[1].args[1]["serial_number"], f"{NEW_PID}-M")
        api.patch_subcomponents.assert_called_once_with(NEW_PID, {
            "component": {"part_id": NEW_PID},
            "subcomponents": {"A": None, "M": f"{other}-00001"}})
        self.assertEqual(ChildMintSetting.objects.get(part_type_id=PTID).children,
                         [{"type_id": other, "status_id": 120, "qaqc_uploaded": False,
                           "certified_qaqc": False, "position": "M"}])
        with m1, m2:
            html = self.client.get(NEW_PAGE).content.decode()
        self.assertIn('name="mint_child" value="pos:M" checked>', html)
        self.assertIn(f'<option value="{other}" selected>', html)

    def test_default_birth_is_waiting_on_qaqc_with_flags_off(self):
        api = self._api_children()
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(NEW_PAGE, {"institution_id": "128", "mint_child": [self.CHILD],
                                        f"status_{self.CHILD}": "999"})   # unknown id → default
        child = api.create_component.call_args_list[1].args[1]     # the first child's
        self.assertEqual((child["status"], child["qaqc_uploaded"], child["certified_qaqc"]),
                         ({"id": 110}, False, False))

    def test_unticked_mints_nothing_extra(self):
        api = self._api_children()
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(NEW_PAGE, {"institution_id": "128"})
        self.assertEqual(api.create_component.call_count, 1)
        api.patch_subcomponents.assert_not_called()

    def test_every_new_item_is_born_with_a_status_so_it_can_be_linked(self):
        api = self._api_children()
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(NEW_PAGE, {"institution_id": "128", "serial_number": "SN-1", "comments": "hello"})
        payload = api.create_component.call_args.args[1]
        self.assertEqual((payload["status"], payload["qaqc_uploaded"], payload["certified_qaqc"],
                          payload["serial_number"], payload["comments"]),
                         ({"id": 110}, False, False, "SN-1", "hello"))
        api.enable_component.assert_not_called()

    def test_the_items_own_status_and_flags_are_chosen_on_the_page(self):
        api = self._api_children()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(NEW_PAGE).content.decode()
        self.assertIn('<select id="ic-status" name="status">', html)
        self.assertIn('<option value="110" selected>Waiting on QA/QC Tests</option>', html)
        with m1, m2:
            self.client.post(NEW_PAGE, {"institution_id": "128", "status": "100", "cert": "1"})
        payload = api.create_component.call_args.args[1]
        self.assertEqual((payload["status"], payload["qaqc_uploaded"], payload["certified_qaqc"]),
                         ({"id": 100}, False, True))

    def test_a_failed_child_leaves_its_position_empty_and_is_reported(self):
        import requests
        api = self._api_children()
        n = iter(range(1, 10))

        def create(tid, payload):
            if tid == PTID:
                return {"status": "OK", "part_id": NEW_PID}
            if payload["serial_number"].endswith("-B"):
                raise requests.exceptions.HTTPError("500 boom")
            return {"status": "OK", "part_id": f"{tid}-{next(n):05d}"}
        api.create_component.side_effect = create
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.post(NEW_PAGE, {"institution_id": "128", "mint_child": [self.CHILD]},
                                    follow=True).content.decode()
        self.assertEqual(api.patch_subcomponents.call_args.args[1]["subcomponents"]["B"], None)
        self.assertEqual(api.patch_subcomponents.call_args.args[1]["subcomponents"]["A"], f"{self.CHILD}-00001")
        self.assertIn("with 3 sub-components minted and linked", html)
        self.assertIn("Sub-component — ", html)
        self.assertIn("position “B”: 500 boom", html)

    def test_a_child_type_with_an_empty_datasheet_stops_the_mint_before_the_parent(self):
        # Anselmo, dev 2026-09-19: the supercell type's datasheet was {} — HWDB
        # refuses every create payload for such a type, so the parent stood
        # alone with empty positions. Now nothing is minted, and the user is told.
        api = self._api_children()
        parent = api.get_component_type.return_value
        empty = {"data": {"manufacturers": [{"id": 7}], "connectors": {},
                          "properties": {"specifications": [{"datasheet": {}}]}}}
        api.get_component_type.side_effect = lambda t: parent if t == PTID else empty
        m1, m2 = _mocked(api)
        with m1, m2, mock.patch("explore.views._is_architect", return_value=False):
            html = self.client.post(NEW_PAGE, {"institution_id": "128", "mint_child": [self.CHILD]},
                                    follow=True).content.decode()
        api.create_component.assert_not_called()
        self.assertIn("its Item Specs template is empty, so HWDB can’t create items of it", html)
        self.assertIn("an HWDB administrator must define it first", html)
        self.assertIn("Nothing minted.", html)
        # an architect gets DATA defined on the child type first (#100), then everything mints
        api.patch_component_type.return_value = {"status": "OK"}
        with m1, m2, mock.patch("explore.views._is_architect", return_value=True):
            html = self.client.post(NEW_PAGE, {"institution_id": "128", "mint_child": [self.CHILD]},
                                    follow=True).content.decode()
        env = api.patch_component_type.call_args.args[1]
        self.assertEqual((api.patch_component_type.call_args.args[0], env["properties"]["specifications"]["datasheet"]),
                         (self.CHILD, {"DATA": {}}))
        self.assertNotIn("connectors", env)
        self.assertEqual(api.create_component.call_args_list[1].args[1]["specifications"], {"DATA": {}})
        self.assertIn("with 4 sub-components minted and linked", html)

    def test_a_child_type_whose_roles_the_account_lacks_stops_the_mint_before_the_parent(self):
        # Chao 2026-09-23: the child type's roles (any one) gate its mint too — HWDB would
        # refuse the children after the parent stood, so nothing is minted and the row says why
        api = self._api_children()
        parent = api.get_component_type.return_value
        gated = {"data": {**parent["data"], "connectors": {}, "roles": [{"id": 4, "name": "PDS tester"}]}}
        api.get_component_type.side_effect = lambda t: parent if t == PTID else gated
        api.whoami.return_value = {"data": {"roles": [{"id": 1, "name": "CE tester"}]}}
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(NEW_PAGE).content.decode()
            self.assertIn("minting needs one of the HWDB roles PDS tester — your account holds CE tester", html)
            self.assertNotIn("HWDB will refuse the write", html)     # the parent type itself has no roles
            html = self.client.post(NEW_PAGE, {"institution_id": "128", "mint_child": [self.CHILD]},
                                    follow=True).content.decode()
        api.create_component.assert_not_called()
        self.assertIn("minting its items needs one of the HWDB roles PDS tester — your account holds CE tester", html)
        self.assertIn("Nothing minted.", html)

    def test_an_administrator_without_the_architect_flag_may_define_data(self):
        # Hajime 2026-09-19: patching a type needs admin, not architect
        api = self._api_children()
        parent = api.get_component_type.return_value
        empty = {"data": {"manufacturers": [{"id": 7}], "connectors": {},
                          "properties": {"specifications": [{"datasheet": {}}]}}}
        api.get_component_type.side_effect = lambda t: parent if t == PTID else empty
        api.whoami.return_value = {"data": {"architect": False, "administrator": True, "full_name": "A"}}
        api.patch_component_type.return_value = {"status": "OK"}
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.post(NEW_PAGE, {"institution_id": "128", "mint_child": [self.CHILD]},
                                    follow=True).content.decode()
        self.assertEqual(api.patch_component_type.call_args.args[0], self.CHILD)
        self.assertIn("with 4 sub-components minted and linked", html)
        api.whoami.return_value = {"data": {"architect": False, "administrator": False, "full_name": "B"}}
        self.client.logout(); self.client.force_login(get_user_model().objects.create_user("u2", "u2@t.io", "pw"))
        with m1, m2:
            html = self.client.post(NEW_PAGE, {"institution_id": "128", "mint_child": [self.CHILD]},
                                    follow=True).content.decode()
        self.assertIn("an HWDB administrator must define it first", html)

    def test_a_list_data_template_gets_its_own_hint_and_an_unticked_box(self):
        api = self._api_create()
        api.get_component_type.return_value["data"]["properties"] = {"specifications": [{"datasheet": {"DATA": []}}]}
        m1, m2 = _mocked(api)
        with m1, m2, mock.patch("explore.views._may_patch_type", return_value=True):
            html = self.client.get(NEW_PAGE).content.decode()
        self.assertIn("<code>DATA</code> is a list here", html)
        self.assertIn('<input type="checkbox" name="define_type_data" value="1"> replace it with', html)
        self.assertNotIn("No <code>DATA</code> key", html)
        with m1, m2, mock.patch("explore.views._may_patch_type", return_value=False):
            html = self.client.get(NEW_PAGE).content.decode()
        self.assertIn("An HWDB administrator can change it from this page.", html)
        self.assertNotIn('name="define_type_data"', html)

    def test_the_types_own_empty_datasheet_is_refused_before_minting(self):
        api = self._api_create()
        api.get_component_type.return_value["data"]["properties"] = {"specifications": [{"datasheet": {}}]}
        m1, m2 = _mocked(api)
        with m1, m2, mock.patch("explore.views._is_architect", return_value=False):
            html = self.client.post(NEW_PAGE, {"institution_id": "128"}, follow=True).content.decode()
        api.create_component.assert_not_called()
        self.assertIn(f"Type {PTID}: its Item Specs template is empty", html)
        # an architect who ticks "define DATA" gets past it
        api.patch_component_type.return_value = {"status": "OK"}
        with m1, m2, mock.patch("explore.views._is_architect", return_value=True):
            self.client.post(NEW_PAGE, {"institution_id": "128", "define_type_data": "1"})
        self.assertEqual(api.create_component.call_args.args[1]["specifications"], {"DATA": {}})

    def test_form_renders_with_institutions_and_checklist_hint(self):
        api = self._api_create()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(NEW_PAGE).content.decode()
        self.assertIn('name="institution_id"', html)
        self.assertIn("BNL", html)
        self.assertIn("Create the item", html)
        self.assertIn(NAME, html)      # tells the user which checklist is next

    def test_institution_picker_seeds_from_affiliation_then_remembers(self):
        # #129: first visit — whoami affiliation names BNL → pre-selected,
        # country select + institution select from the shared widget
        api = self._api_create()
        # real HWDB shape: the affiliation is "BNL", the institution carries
        # only its long name → matched on initials; the id-0 In-Transit
        # sentinel stays off the picker altogether (#212), its "--" country too
        api.get_institutions.return_value = {"data": [
            {"id": 128, "name": "Brookhaven National Laboratory",
             "country": {"code": "US", "name": "United States"}},
            {"id": 0, "name": "In-Transit", "country": {"code": "--", "name": "--"}}]}
        api.whoami.return_value = {"data": {"affiliation": "BNL"}}
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(NEW_PAGE).content.decode()
        self.assertIn('class="ip-country"', html)
        self.assertIn('<option value="128" data-cc="US" selected>Brookhaven National Laboratory</option>', html)
        self.assertNotIn('<option value="0" data-cc', html)
        self.assertNotIn('<option value="--">', html)
        pref = InstitutionPref.objects.get()
        self.assertEqual(pref.institution_id, 128)
        # a later create with another institution becomes the new default
        api.get_institutions.return_value["data"].append(
            {"id": 9, "name": "CERN", "country": {"code": "CH", "name": "Switzerland"}})
        with m1, m2:
            self.client.post(NEW_PAGE, {"institution_id": "9"})
            html = self.client.get(NEW_PAGE).content.decode()
        self.assertEqual(InstitutionPref.objects.get().institution_id, 9)
        self.assertIn('<option value="9" data-cc="CH" selected>CERN</option>', html)
        self.assertIn('<option value="CH">Switzerland</option>', html)
        self.assertEqual(InstitutionPref.objects.count(), 1)   # one row per user, updated in place

    def test_affiliation_match_needs_a_unique_hit(self):
        opts = [{"id": 1, "name": "University of Maryland"},
                {"id": 2, "name": "University of Michigan"},
                {"id": 3, "name": "Fermi National Accelerator Laboratory"}]
        from explore.views import _match_affiliation
        self.assertIsNone(_match_affiliation("UM", opts))       # ambiguous initials
        self.assertEqual(_match_affiliation("fnal", opts), 3)
        self.assertEqual(_match_affiliation("University of Michigan", opts), 2)
        self.assertIsNone(_match_affiliation("", opts))

    def test_create_lands_in_the_single_checklist(self):
        api = self._api_create()
        m1, m2 = _mocked(api)
        with m1, m2:
            resp = self.client.post(NEW_PAGE, {
                "institution_id": "128", "serial_number": "SN-9"})
        payload = api.create_component.call_args.args[1]
        self.assertEqual(payload["institution"], {"id": 128})
        self.assertEqual(payload["country_code"], "US")
        self.assertEqual(payload["serial_number"], "SN-9")
        self.assertEqual(payload["manufacturer"], {"id": 7})
        self.assertEqual(resp["Location"],
                         f"/hw/dev/part/{NEW_PID}/checklist/{NAME}/")
        api.post_test.assert_not_called()     # creation posts no record

    def test_create_lands_on_the_part_page_with_several_checklists(self):
        api = self._api_create()
        api.get_component_type_images.return_value = {"data": [
            {"image_id": "a", "created": "2026-08-01T00:00:00",
             "image_name": f"Checklist_{PTID}_Reception.json"},
            {"image_id": "b", "created": "2026-08-01T00:00:00",
             "image_name": f"Checklist_{PTID}_Assembly.json"}]}
        m1, m2 = _mocked(api)
        with m1, m2:
            resp = self.client.post(NEW_PAGE, {"institution_id": "128"})
        self.assertEqual(resp["Location"], f"/hw/dev/part/{NEW_PID}/")

    def test_create_triggers_an_incremental_mirror_sync(self):
        # #97 review: the fresh item must show in the mirror without a
        # manual "sync new" on the type page.
        api = self._api_create()
        m1, m2 = _mocked(api)
        with m1, m2, mock.patch("explore.views.sync_test_events",
                                return_value=iter(["ok\n"])) as sync:
            self.client.post(NEW_PAGE, {"institution_id": "128"})
        self.assertEqual(sync.call_args.args[2], PTID)
        self.assertEqual(sync.call_args.kwargs["mode"], "incremental")

    def test_spec_template_shown_and_non_architect_warned(self):
        # #100: the type's datasheet has no DATA → the page says "→ Specs"
        # can't save yet; the item is created from the template AS IS (HWDB
        # validates item spec keys against the type — no seeding)
        api = self._api_create()
        m1, m2 = _mocked(api)
        with m1, m2, mock.patch("explore.views._is_architect", return_value=False):
            html = self.client.get(NEW_PAGE).content.decode()
            self.client.post(NEW_PAGE, {"institution_id": "128", "define_type_data": "1"})
        self.assertIn("Item Specs template", html)
        self.assertIn("&quot;Note&quot;: &quot;&quot;", html)          # pretty JSON shown
        self.assertIn("can't save on this type until", html)
        self.assertNotIn('name="define_type_data"', html)            # not an architect
        payload = api.create_component.call_args.args[1]
        self.assertEqual(payload["specifications"], {"Note": ""})
        api.patch_component_type.assert_not_called()                 # gate holds on POST too

    def test_architect_can_define_data_on_the_type(self):
        api = self._api_create()
        api.get_component_type.return_value["data"]["connectors"] = {"Slot 1": "Z001"}
        api.get_component_type.return_value["data"]["full_name"] = "A.B.C"
        api.patch_component_type.return_value = {"status": "OK"}
        m1, m2 = _mocked(api)
        with m1, m2, mock.patch("explore.views._is_architect", return_value=True):
            html = self.client.get(NEW_PAGE).content.decode()
            self.client.post(NEW_PAGE, {"institution_id": "128", "define_type_data": "1"})
        self.assertIn('name="define_type_data" value="1" checked', html)
        env = api.patch_component_type.call_args.args[1]
        self.assertEqual(env["properties"]["specifications"]["datasheet"],
                         {"Note": "", "DATA": {}})                   # merged, not replaced
        self.assertNotIn("connectors", env)     # echoing them is refused once positions are in use
        self.assertEqual(env["name"], "A.B.C")
        # the type now defines DATA → the new item carries it from the start
        self.assertEqual(api.create_component.call_args.args[1]["specifications"],
                         {"Note": "", "DATA": {}})

    def test_type_patch_failure_creates_the_item_without_data(self):
        api = self._api_create()
        api.patch_component_type.return_value = {"status": "Error", "data": "nope"}
        m1, m2 = _mocked(api)
        with m1, m2, mock.patch("explore.views._is_architect", return_value=True):
            self.client.post(NEW_PAGE, {"institution_id": "128", "define_type_data": "1"})
        self.assertEqual(api.create_component.call_args.args[1]["specifications"],
                         {"Note": ""})

    def test_existing_data_template_is_left_alone(self):
        api = self._api_create()
        api.get_component_type.return_value["data"]["properties"] = {
            "specifications": [{"datasheet": {"DATA": {"x": 1}}}]}
        m1, m2 = _mocked(api)
        with m1, m2, mock.patch("explore.views._is_architect", return_value=True):
            html = self.client.get(NEW_PAGE).content.decode()
            self.client.post(NEW_PAGE, {"institution_id": "128", "define_type_data": "1"})
        self.assertIn("Defines <code>DATA</code>", html)
        self.assertNotIn('name="define_type_data"', html)
        self.assertEqual(api.create_component.call_args.args[1]["specifications"],
                         {"DATA": {"x": 1}})
        api.patch_component_type.assert_not_called()

    def test_create_without_an_institution_is_refused(self):
        api = self._api_create()
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(NEW_PAGE, {"serial_number": "SN-9"})
        api.create_component.assert_not_called()


class TypeChecklistTest(TestCase):
    """#110: the checklist's PID chooser — scan/pick an item (or mint one)
    and land on its own checklist page; the chooser never submits."""

    TYPE_PAGE = f"/hw/dev/checklist/{PTID}/{NAME}/"

    def setUp(self):
        self.user = get_user_model().objects.create_user("n", "n@n.io", "pw")
        self.client.force_login(self.user)

    def test_chooser_renders_table_with_submitted_column(self):
        from django.utils import timezone as tz
        from explore.models import HwdbComponentEvent, HwdbTestEvent
        HwdbComponentEvent.objects.create(
            instance="dev", part_type_id=PTID, part_id=PART,
            serial_number="SN-1")
        HwdbComponentEvent.objects.create(
            instance="dev", part_type_id=PTID, part_id=f"{PTID}-00151")
        HwdbComponentEvent.objects.create(          # other type — not listed
            instance="dev", part_type_id="X001", part_id="X001-00001")
        HwdbTestEvent.objects.create(               # PART has this checklist
            instance="dev", part_type_id=PTID, part_id=PART,
            test_type_name=SCHEMA["test_type_name"],
            created=tz.make_aware(tz.datetime(2026, 8, 20)), created_by="Hajime M")
        HwdbTestEvent.objects.create(               # an older one by someone else
            instance="dev", part_type_id=PTID, part_id=PART,
            test_type_name=SCHEMA["test_type_name"],
            created=tz.make_aware(tz.datetime(2026, 8, 1)), created_by="Old Hand")
        m1, m2 = _mocked(_api())
        with m1, m2:
            html = self.client.get(self.TYPE_PAGE).content.decode()
        self.assertIn('id="clp-pid"', html)                       # scan box
        self.assertIn(f'data-type-id="{PTID}"', html)  # #112: scan type-guard
        self.assertIn(f"/hw/dev/part/{PART}/checklist/{NAME}/", html)
        self.assertIn(f"/hw/dev/part/{PTID}-00151/checklist/{NAME}/", html)
        self.assertNotIn("X001-00001", html)
        self.assertIn("&#10003; 2026-08-20", html)                # submitted col
        self.assertIn("<td>Hajime M</td>", html)                   # #203: By = the newest record's creator
        self.assertNotIn("Old Hand", html)
        self.assertIn(f"/hw/dev/part-new/{PTID}/?checklist={NAME}", html)

    def test_valid_pid_redirects_to_that_items_checklist(self):
        m1, m2 = _mocked(_api())
        with m1, m2:
            resp = self.client.get(self.TYPE_PAGE, {"pid": PART.lower()})
        self.assertEqual(resp["Location"],
                         f"/hw/dev/part/{PART}/checklist/{NAME}/")

    def test_wrong_type_pid_is_refused(self):
        m1, m2 = _mocked(_api())
        with m1, m2:
            resp = self.client.get(self.TYPE_PAGE,
                                   {"pid": "X99999999999-00001"}, follow=True)
        self.assertIn("not an item of this type", resp.content.decode())

    def test_htmx_pager_returns_just_the_table_pane(self):
        from explore.models import HwdbComponentEvent
        for i in range(60):
            HwdbComponentEvent.objects.create(
                instance="dev", part_type_id=PTID, part_id=f"{PTID}-{i:05d}")
        m1, m2 = _mocked(_api())
        with m1, m2:
            html = self.client.get(self.TYPE_PAGE, {"page": "2"},
                                   HTTP_HX_REQUEST="true",
                                   HTTP_HX_TARGET="clp-pane").content.decode()
        self.assertIn('id="clp-pane"', html)
        self.assertNotIn("<html", html)                # the pane only
        self.assertIn("Page 2 of 2", html)

    def test_table_sorts_by_a_clicked_column_and_shows_status(self):
        """Cathode group via Chao 2026-11-18: a header click sorts the items
        table (?sort=key, again ?sort=-key), the pager keeps the order, and
        the HWDB status has a column; Last checklist sorts by this
        checklist's newest record."""
        from django.utils import timezone as tz
        from explore.models import HwdbComponentEvent, HwdbTestEvent
        a, b, c = (f"{PTID}-0000{i}" for i in (1, 2, 3))
        for pid, status, day in ((a, "Passed", 3), (b, "Failed", 1), (c, "Available", 2)):
            HwdbComponentEvent.objects.create(
                instance="dev", part_type_id=PTID, part_id=pid, status=status,
                updated=tz.make_aware(tz.datetime(2026, 8, day)))
        HwdbTestEvent.objects.create(
            instance="dev", part_type_id=PTID, part_id=b,
            test_type_name=SCHEMA["test_type_name"],
            created=tz.make_aware(tz.datetime(2026, 8, 20)))

        def order(**q):
            m1, m2 = _mocked(_api())
            with m1, m2:
                html = self.client.get(self.TYPE_PAGE, q).content.decode()
            return html, sorted((a, b, c), key=lambda pid: html.index(f'"mono"><a href="/hw/dev/part/{pid}/'))

        html, pids = order()
        self.assertEqual(pids, [a, c, b])                          # newest update first
        self.assertIn("<td>Passed</td>", html)
        self.assertIn('href="?sort=status"', html)
        self.assertIn("Updated &#9660;", html)
        html, pids = order(sort="status")
        self.assertEqual(pids, [c, b, a])
        self.assertIn('href="?sort=-status"', html)                # the next click reverses
        self.assertIn("Status &#9650;", html)
        self.assertEqual(order(sort="-status")[1], [a, b, c])
        self.assertEqual(order(sort="updated")[1], [b, c, a])
        self.assertEqual(order(sort="-filled")[1][0], b)           # the one with a record
        self.assertEqual(order(sort="nonsense")[1], [a, c, b])

    def test_pager_keeps_the_sort(self):
        from explore.models import HwdbComponentEvent
        for i in range(60):
            HwdbComponentEvent.objects.create(
                instance="dev", part_type_id=PTID, part_id=f"{PTID}-{i:05d}")
        m1, m2 = _mocked(_api())
        with m1, m2:
            html = self.client.get(self.TYPE_PAGE, {"sort": "pid"}).content.decode()
        self.assertIn('href="?page=2&amp;sort=pid"', html)
        self.assertLess(html.index(f"{PTID}-00000/"), html.index(f"{PTID}-00049/"))
        self.assertNotIn(f"{PTID}-00050/", html)

    def test_submit_appends_the_test_event_to_the_mirror(self):
        # the "Last checklist" column must see a submission without waiting
        # for a type re-sync
        from explore.models import HwdbTestEvent
        m1, m2 = _mocked(_api())
        with m1, m2:
            self.client.post(PAGE, {"f0-0": "PCB0001"})
        row = HwdbTestEvent.objects.get(instance="dev", part_id=PART)
        self.assertEqual(row.part_type_id, PTID)
        self.assertEqual(row.test_type_name, SCHEMA["test_type_name"])
        self.assertTrue(row.created_by)                       # #203: the submitter

    def test_submit_refreshes_the_items_mirror_row(self):
        # the Item card can change status/flags/serial — the mirrored
        # component row must not stay stale until a type re-sync
        from explore.models import HwdbComponentEvent
        api = _api()
        api._make_request.return_value = {"data": {
            "created": "2026-08-01T00:00:00", "updated": "2026-08-27T09:00:00",
            "serial_number": "SN-2", "creator": {"name": "chao"},
            "status": {"id": 130, "name": "QA/QC Tests - Failed"},
            "manufacturer": {"name": "Acme"}, "institution": {"name": "BNL"},
            "is_installed": False, "qaqc_uploaded": True,
            "certified_qaqc": False}}
        HwdbComponentEvent.objects.create(     # the stale pre-submit row
            instance="dev", part_type_id=PTID, part_id=PART,
            serial_number="SN-1", status="Waiting on QA/QC Tests",
            status_id=110)
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(PAGE, {"f0-0": "PCB0001", **ITEM_POST})
        row = HwdbComponentEvent.objects.get(instance="dev", part_id=PART)
        self.assertEqual(row.serial_number, "SN-2")
        self.assertEqual(row.status_id, 130)
        self.assertEqual(row.institution, "BNL")
        self.assertTrue(row.qaqc_uploaded)

    def test_new_item_continues_into_the_named_checklist(self):
        # several checklists on the type — ?checklist= must win over the
        # part-page fallback
        api = _api()
        api.get_component_type_images.return_value = {"data": [
            {"image_id": "a", "created": "2026-08-01T00:00:00",
             "image_name": f"Checklist_{PTID}_{NAME}.json"},
            {"image_id": "b", "created": "2026-08-01T00:00:00",
             "image_name": f"Checklist_{PTID}_Assembly.json"}]}
        api.get_institutions.return_value = {"data": [
            {"id": 128, "name": "BNL", "country": {"code": "US"}}]}
        api.get_component_type.return_value = {"data": {
            "manufacturers": [{"id": 7}],
            "properties": {"specifications": [{"datasheet": {"DATA": {}}}]}}}
        api.create_component.return_value = {"status": "OK", "part_id": NEW_PID}
        m1, m2 = _mocked(api)
        with m1, m2, mock.patch("explore.views.sync_test_events",
                                return_value=iter(["ok\n"])):
            html = self.client.get(f"{NEW_PAGE}?checklist={NAME}").content.decode()
            resp = self.client.post(NEW_PAGE, {
                "institution_id": "128", "checklist": NAME})
        self.assertIn(f'name="checklist" value="{NAME}"', html)
        self.assertEqual(resp["Location"],
                         f"/hw/dev/part/{NEW_PID}/checklist/{NAME}/")


class ChecklistNamesTest(TestCase):
    """#110: the JSON endpoint behind the type page's lazy Checklists row."""

    URL = f"/hw/dev/checklist-names/{PTID}/"

    def setUp(self):
        self.user = get_user_model().objects.create_user("n", "n@n.io", "pw")
        self.client.force_login(self.user)

    def test_names_are_listed(self):
        m1, m2 = _mocked(_api())
        with m1, m2:
            body = self.client.get(self.URL).json()
        self.assertEqual(body, {"checklists": [NAME]})

    def test_unlinked_user_gets_an_empty_list(self):
        from hwdb.fnal.bearer import FnalLinkRequired
        api = _api()
        with mock.patch("explore.views.mint_for", side_effect=FnalLinkRequired), \
             mock.patch("explore.views.FnalDbApiClient", return_value=api):
            body = self.client.get(self.URL).json()
        self.assertEqual(body, {"checklists": []})

    def test_read_only_instance_gets_an_empty_list(self):
        with override_settings(HWDB_WRITE_INSTANCES=["prod"]):
            body = self.client.get(self.URL).json()
        self.assertEqual(body, {"checklists": []})


class IndentedStepsTest(TestCase):
    """#106: leading spaces in a steps list indent sub-steps; value keys
    stay the stripped text so old submissions keep matching."""

    FIELD = {"type": "steps", "label": "Procedure",
             "steps": ["Unwrap", "  check seal ", "    note lot no", "Inspect"]}

    def _schema(self):
        return checklistforms.normalize(
            {"name": "t", "test_type_name": "T",
             "sections": [{"title": "S", "fields": [dict(self.FIELD)]}]}, "t")

    def test_normalize_keeps_the_indent_and_strips_the_right(self):
        f = self._schema()["sections"][0]["fields"][0]
        self.assertEqual(f["steps"],
                         ["Unwrap", "  check seal", "    note lot no", "Inspect"])

    def test_bind_computes_levels_and_matches_stripped_keys(self):
        schema = checklistforms.bind(
            self._schema(), {"DATA": {"S": {"Procedure": {"check seal": True}}}})
        items = schema["sections"][0]["fields"][0]["items"]
        self.assertEqual([(i["label"], i["level"], i["done"]) for i in items],
                         [("Unwrap", 0, False), ("check seal", 1, True),
                          ("note lot no", 2, False), ("Inspect", 0, False)])

    def test_parse_keys_are_stripped(self):
        schema = self._schema()
        key = schema["sections"][0]["fields"][0]["key"]
        data = checklistforms.parse(schema, {f"{key}-s1": "on"})
        self.assertEqual(data["S"]["Procedure"],
                         {"Unwrap": False, "check seal": True,
                          "note lot no": False, "Inspect": False})


class PrintTest(TestCase):
    """#105: print / save-as-PDF via the browser print dialog."""

    def setUp(self):
        self.user = get_user_model().objects.create_user("n", "n@n.io", "pw")
        self.client.force_login(self.user)

    def test_form_page_has_print_button_and_print_styles(self):
        m1, m2 = _mocked(_api())
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn('onclick="window.print()"', html)
        self.assertIn("@media print", html)
        # folded sections open on paper
        self.assertIn(".cl-folded .cl-sec-body { display: block; }", html)

    def test_form_page_has_the_lightbox(self):
        # #107: reference figures open in a fullscreen viewer; PDFs fall
        # back to the browser's own viewer in an iframe
        m1, m2 = _mocked(_api())
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn("cl-lightbox", html)
        self.assertIn("cl-lb-pdfbtn", html)
        self.assertIn("pointercancel", html)     # #126 pinch handlers ride along
        self.assertIn("cursor: zoom-in", html)


class FormulaCellsTest(TestCase):
    """#109 (Hajime): computed table cells — C<n> arithmetic over one row."""

    def _schema(self, columns):
        return checklistforms.normalize(
            {"name": "t", "test_type_name": "T",
             "sections": [{"title": "S", "fields": [
                 {"type": "table", "label": "M", "columns": columns}]}]}, "t")

    def test_normalize_keeps_labels_and_formulas(self):
        f = self._schema(["A", "B", {"label": "Sum", "formula": "C1 + C2"},
                          {"label": "bad; import os", "formula": "os.x"},
                          {"label": ""}])["sections"][0]["fields"][0]
        self.assertEqual(f["columns"], ["A", "B", "Sum", "bad; import os"])
        self.assertEqual(f["formulas"], {"Sum": "C1 + C2"})  # bad chars dropped

    def test_eval_hajimes_example(self):
        # C11 = C01 + C02 * (C03/C04)
        vals = [2.0, 3.0, 8.0, 4.0] + [None] * 6
        self.assertEqual(checklistforms._eval_formula(
            "C01 + C02 * (C03/C04)", vals), 8.0)

    def test_eval_rejects_bad_input(self):
        ev = checklistforms._eval_formula
        self.assertIsNone(ev("C1 / C2", [1, 0]))          # division by zero
        self.assertIsNone(ev("C1 + C3", [1, 2]))          # ref out of range
        self.assertIsNone(ev("C1 + C2", [1, "x"]))        # non-numeric cell
        self.assertIsNone(ev("C1 +", [1]))                # syntax
        self.assertIsNone(ev("1 2", []))                  # leftover tokens
        self.assertEqual(ev("-C1 + 2", [0.5]), 1.5)       # unary minus ok
        # a "value ± tolerance" cell reads as its value (Chao, 2026-09-03)
        for s in ("3 +- 1", "3.1±0.1", "3 +/- 1", " -3.5 ± .2 "):
            self.assertEqual(ev("C1 - C2", [s, 1]), float(s.split("±")[0].split("+")[0]) - 1, s)
        self.assertIsNone(ev("C1", ["3 mm"]))
        self.assertIsNone(ev("C1", ["3 +- "]))

    def test_eval_functions_and_pi(self):
        # Hajime 2026-10-13 (Minnesota, HD field cages): arc-tangent and pi
        ev = checklistforms._eval_formula
        self.assertAlmostEqual(ev("atan2(C2, C1) * 180 / pi", [1, 1]), 45.0)
        self.assertAlmostEqual(ev("atan(C1) * 180 / PI", [1]), 45.0)
        self.assertAlmostEqual(ev("sin(pi / 2) + cos(0) + tan(0)", []), 2.0)
        self.assertAlmostEqual(ev("sqrt(C1) + abs(-C2)", [16, 3]), 7.0)
        self.assertAlmostEqual(ev("asin(1) + acos(1)", []), math.pi / 2)
        self.assertIsNone(ev("sqrt(-1)", []))            # domain error
        self.assertIsNone(ev("atan2(1)", []))            # wrong arity
        self.assertIsNone(ev("abs(1, 2)", []))
        self.assertIsNone(ev("atan 1", []))              # no parens
        self.assertIsNone(ev("pi(1)", []))               # pi is not a function
        self.assertIsNone(ev("foo(1)", []))              # unknown name
        self.assertIsNone(ev("2pi", []))                 # no implicit multiplication
        self.assertTrue(checklistforms._formula_ok("atan2(C2, C1) * 180 / pi"))
        self.assertFalse(checklistforms._formula_ok("os.x"))
        self.assertFalse(checklistforms._formula_ok("__import__('os')"))

    def test_eval_reads_other_rows(self):
        ev = checklistforms._eval_formula
        grid = [[1.0, 2.0], [10.0, "3 +- 1"], [None, None]]
        self.assertEqual(ev("R1C1 + R2C2", grid[2], grid), 4.0)
        self.assertEqual(ev("C1 - R1C1", grid[1], grid), 9.0)
        self.assertIsNone(ev("R3C1", grid[0], grid))     # empty cell
        self.assertIsNone(ev("R9C1", grid[0], grid))     # no such row
        self.assertIsNone(ev("R1C1", [1.0]))             # no grid at all

    def test_parse_a_formula_may_read_a_computed_cell_to_its_right(self):
        schema = self._schema(["A", {"label": "Twice", "formula": "C3 * 2"},
                               {"label": "Plus", "formula": "C1 + 1"},
                               {"label": "Loop", "formula": "C5"}, {"label": "Back", "formula": "C4"}])
        key = schema["sections"][0]["fields"][0]["key"]
        data = checklistforms.parse(schema, {f"{key}-c0": "1"})
        self.assertEqual(data["S"]["M"], {"A": 1, "Twice": 4.0, "Plus": 2.0})   # the cycle stays empty

    def test_parse_computes_the_cell_and_ignores_posted_overrides(self):
        schema = self._schema(["A", "B", {"label": "Sum", "formula": "C1 + C2"},
                               {"label": "Double", "formula": "C3 * 2"}])
        key = schema["sections"][0]["fields"][0]["key"]
        data = checklistforms.parse(schema, {
            f"{key}-c0": "1.5", f"{key}-c1": "2", f"{key}-c2": "999"})
        self.assertEqual(data["S"]["M"],
                         {"A": 1.5, "B": 2, "Sum": 3.5, "Double": 7.0})

    def test_unresolvable_formula_leaves_the_cell_out(self):
        schema = self._schema(["A", {"label": "Sum", "formula": "C1 + C9"}])
        key = schema["sections"][0]["fields"][0]["key"]
        data = checklistforms.parse(schema, {f"{key}-c0": "1"})
        self.assertEqual(data["S"]["M"], {"A": 1})

    def test_per_column_tolerance_overrides_the_table_range(self):
        schema = self._schema([
            {"label": "A", "min": 1, "max": 2},
            "B",
            {"label": "Total", "formula": "C1 + C2", "nominal": 11, "tol": 1}])
        f = schema["sections"][0]["fields"][0]
        self.assertEqual(f["col_tol"], {
            "A": {"min": 1.0, "max": 2.0, "range": "1 – 2"},
            "Total": {"min": 10.0, "max": 12.0, "range": "10 – 12", "nominal": 11.0}})
        # bind: own tolerance replaces the table-wide one wholesale; plain
        # columns keep the table's
        f["min"], f["max"] = 0.0, 5.0
        bound = checklistforms.bind(schema, {})["sections"][0]["fields"][0]
        cells = {c["column"]: c for c in bound["cells"]}
        self.assertEqual((cells["A"]["min"], cells["A"]["max"]), (1.0, 2.0))
        self.assertEqual((cells["B"]["min"], cells["B"]["max"]), (0.0, 5.0))
        self.assertEqual((cells["Total"]["min"], cells["Total"]["max"]),
                         (10.0, 12.0))
        self.assertEqual(cells["Total"]["range"], "10 – 12")

    def test_nominal_shows_as_the_boxs_placeholder(self):
        # Hajime 2026-10-12: the nominal in grey where nothing is entered yet
        from django.template.loader import render_to_string
        s = checklistforms.normalize({"sections": [{"title": "S", "fields": [
            {"label": "L", "type": "number", "nominal": 1.6, "tol": 0.1},
            {"label": "M", "type": "number", "min": 1, "max": 2},
            {"label": "T", "type": "table", "columns": [
                {"label": "A", "nominal": 3, "tol": 1}, "B",
                {"label": "Sum", "formula": "C1 + C2", "nominal": 5, "tol": 1}]}]}]}, "x")
        b = checklistforms.bind(s, {})["sections"][0]["fields"]
        html = render_to_string("explore/_checklist_field.html", {"f": b[0]})
        self.assertIn('placeholder="1.6"', html)
        self.assertNotIn("placeholder", render_to_string("explore/_checklist_field.html", {"f": b[1]}))
        html = render_to_string("explore/_checklist_field.html", {"f": b[2]})
        self.assertIn('placeholder="3"', html)
        self.assertNotIn('placeholder="5"', html)   # a computed cell is read-only, no hint
        self.assertEqual(html.count("placeholder"), 1)

    def test_strict_limit_excludes_its_value(self):
        # Hajime 2026-10-05: "< 30 mm" — a limit with a leading < or > is
        # open; <= / >= stay closed
        schema = self._schema([
            {"label": "A", "max": "<30"},
            {"label": "B", "min": ">5", "max": "<=30"},
            {"label": "C", "min": "> 5", "max": "< 30"}])
        f = schema["sections"][0]["fields"][0]
        self.assertEqual(f["col_tol"], {
            "A": {"min": None, "max": 30.0, "range": "< 30", "max_open": True},
            "B": {"min": 5.0, "max": 30.0, "range": "5 < … ≤ 30", "min_open": True},
            "C": {"min": 5.0, "max": 30.0, "range": "5 < … < 30",
                  "min_open": True, "max_open": True}})
        bound = checklistforms.bind(schema, {})["sections"][0]["fields"][0]
        cells = {c["column"]: c for c in bound["cells"]}
        self.assertEqual((cells["A"]["min_open"], cells["A"]["max_open"]), (False, True))
        self.assertEqual((cells["B"]["min_open"], cells["B"]["max_open"]), (True, False))
        # a number field: the same keys at the field level
        f = checklistforms.normalize({"sections": [{"title": "S", "fields": [
            {"label": "L", "type": "number", "min": ">0"}]}]}, "x")["sections"][0]["fields"][0]
        self.assertEqual((f["min"], f["max"], f["range"], f.get("min_open")),
                         (0.0, None, "> 0", True))

    def test_form_renders_computed_cells_readonly(self):
        user = get_user_model().objects.create_user("n", "n@n.io", "pw")
        self.client.force_login(user)
        schema = dict(SCHEMA)
        schema["sections"] = [{"title": "Measurements", "fields": [
            {"type": "table", "label": "M", "columns":
             ["A", {"label": "Sum", "formula": "C1 + 1"}]}]}]
        m1, m2 = _mocked(_api(schema=schema))
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn('readonly tabindex="-1" data-formula="C1 + 1"', html)
        self.assertIn('data-ci="0"', html)


class TypeGuardTest(TestCase):
    """#112 (Hajime): a qr/link box may require a Type ID — a wrong-type
    code doesn't register (scanner keeps scanning, typed input paints red,
    parse drops it)."""

    def _schema(self, **extra):
        return checklistforms.normalize(
            {"name": "t", "test_type_name": "T",
             "sections": [{"title": "S", "fields": [
                 {"type": "qr", "label": "Board", **extra}]}]}, "t")

    def test_normalize_keeps_and_uppercases_a_valid_type_id(self):
        f = self._schema(type_id="d00300100002")["sections"][0]["fields"][0]
        self.assertEqual(f["type_id"], "D00300100002")

    def test_normalize_drops_a_malformed_type_id(self):
        for bad in ("D003001", "D00300100002-00014", "hello", ""):
            f = self._schema(type_id=bad)["sections"][0]["fields"][0]
            self.assertNotIn("type_id", f, bad)

    def test_a_guard_of_several_types_takes_any_of_them(self):
        """#210 (Hajime 2026-11-05): a comma-separated Type ID list is kept
        comma-joined; a PID of any listed type stands, another is dropped,
        and a serial is tried on each type in turn."""
        f = self._schema(type_id="d00300100002, D00300100009,d00300100002")["sections"][0]["fields"][0]
        self.assertEqual(f["type_id"], "D00300100002,D00300100009")
        self.assertNotIn("type_id", self._schema(type_id="D00300100002, nope")["sections"][0]["fields"][0])
        schema = self._schema(type_id="D00300100002,D00300100009")
        key = schema["sections"][0]["fields"][0]["key"]
        self.assertEqual(checklistforms.parse(schema, {key: "D00300100009-00014"}), {"S": {"Board": "D00300100009-00014"}})
        self.assertEqual(checklistforms.parse(schema, {key: "D00300100002-00014"}), {"S": {"Board": "D00300100002-00014"}})
        self.assertEqual(checklistforms.parse(schema, {key: "D00300100001-00014"}), {})
        calls = []
        def resolve(tid, sn):
            calls.append(tid); return "D00300100009-00001" if tid == "D00300100009" else None
        self.assertEqual(checklistforms.parse(schema, {key: "SN1"}, resolve), {"S": {"Board": "D00300100009-00001"}})
        self.assertEqual(calls, ["D00300100002", "D00300100009"])

    def test_parse_drops_a_wrong_type_pid_and_keeps_a_matching_one(self):
        schema = self._schema(type_id="D00300100002")
        key = schema["sections"][0]["fields"][0]["key"]
        self.assertEqual(checklistforms.parse(
            schema, {key: "D00300100001-00014"}), {})       # wrong type
        self.assertEqual(checklistforms.parse(
            schema, {key: "d00300100002-00014-UK106"}),     # suffixed ok
            {"S": {"Board": "d00300100002-00014-UK106"}})

    def test_unguarded_box_keeps_anything(self):
        schema = self._schema()
        key = schema["sections"][0]["fields"][0]["key"]
        self.assertEqual(checklistforms.parse(schema, {key: "whatever"}),
                         {"S": {"Board": "whatever"}})

    def test_form_renders_the_guard_attribute_and_hint(self):
        user = get_user_model().objects.create_user("n", "n@n.io", "pw")
        self.client.force_login(user)
        schema = dict(SCHEMA)
        schema["sections"] = [{"title": "S", "fields": [
            {"type": "qr", "label": "Board", "type_id": "D00300100002"}]}]
        m1, m2 = _mocked(_api(schema=schema))
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn('data-type-id="D00300100002"', html)
        self.assertIn("type D00300100002", html)
        self.assertIn("expected type", html)   # the scan modal's refusal



class TextPatternTest(TestCase):
    """#188 (Anselmo/Hajime): a text field's ``pattern`` — the browser
    checks typed input against it and the phone reads the value off the
    item, keeping only reads that match."""

    def _field(self, **field):
        s = checklistforms.normalize(
            {"name": "t", "test_type_name": "T",
             "sections": [{"title": "S", "fields": [field]}]}, "t")
        return s["sections"][0]["fields"][0]

    def test_normalize_keeps_a_compiling_pattern_on_text_fields_only(self):
        self.assertEqual(self._field(type="text", label="Chip", pattern=r"011-\d{5}")["pattern"], r"011-\d{5}")
        self.assertNotIn("pattern", self._field(type="text", label="Chip", pattern="011-("))
        self.assertNotIn("pattern", self._field(type="text", label="Chip", pattern="  "))
        self.assertNotIn("pattern", self._field(type="textarea", label="Chip", pattern=r"\d+"))

    def test_fill_page_checks_the_pattern_and_offers_the_phone_in_text_mode(self):
        user = get_user_model().objects.create_user("n", "n@n.io", "pw")
        self.client.force_login(user)
        schema = dict(SCHEMA)
        schema["sections"] = [{"title": "S", "fields": [
            {"type": "text", "label": "Chip", "pattern": r"011-\d{5}"},
            {"type": "text", "label": "Note"}]}]
        m1, m2 = _mocked(_api(schema=schema))
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn('pattern="011-\\d{5}" title="must match 011-\\d{5}"', html)
        self.assertIn("pattern 011-\\d{5}", html)
        # this device's camera (the Scan modal, in text mode) and the phone button; the phone's
        # scan page opens in text mode from the start, the pattern as the filter, no type
        self.assertIn('class="es-btn quiet cl-scan" data-target="f0-0"', html)
        self.assertIn('id="cl-qr-text"', html)
        self.assertIn('class="es-btn quiet cl-phone" data-target="f0-0"', html)
        self.assertIn(f'href="http://testserver/hw/dev/scan/?target={PART}&amp;free=1&amp;sn=011-%5Cd%7B5%7D&amp;ocr=1&amp;one=1"', html)
        # the plain text field has neither
        self.assertNotIn('data-target="f0-1"', html)
        self.assertEqual(html.count('class="cl-phone-panel"'), 1)


class SerialResolveTest(TestCase):
    """#149 (Hajime, Anselmo's PDS checklist): a serial number typed or
    barcoded into a type-guarded box resolves to the PID of the item of
    that type carrying it — mirror first, then one HWDB call."""
    TID = "Z00100300029"

    def _schema(self, **field):
        return checklistforms.normalize(
            {"name": "t", "test_type_name": "T",
             "sections": [{"title": "S", "fields": [field]}]}, "t")

    def test_normalize_keeps_sn_only_with_a_type_and_a_valid_regex(self):
        f = self._schema(type="qr", label="S", type_id=self.TID, sn=r"HPK\d{5}")["sections"][0]["fields"][0]
        self.assertEqual(f["sn"], r"HPK\d{5}")
        for bad in ({"type_id": self.TID, "sn": "HPK("}, {"type_id": self.TID, "sn": ""}, {"sn": r"HPK\d{5}"}):
            self.assertNotIn("sn", self._schema(type="qr", label="S", **bad)["sections"][0]["fields"][0], bad)

    def test_parse_resolves_a_serial_and_drops_an_unknown_one(self):
        schema = self._schema(type="link", label="Strip", type_id=self.TID, sn=r"HPK\d{5}")
        key = schema["sections"][0]["fields"][0]["key"]
        known = {("Z00100300029", "HPK19877"): "Z00100300029-05316"}
        calls = []
        def resolve(tid, sn):
            calls.append((tid, sn)); return known.get((tid, sn))
        self.assertEqual(checklistforms.parse(schema, {key: "HPK19877"}, resolve),
                         {"S": {"Strip": "Z00100300029-05316"}})
        self.assertEqual(checklistforms.parse(schema, {key: "HPK00000"}, resolve), {})
        # a right-type PID, a wrong-type PID and a string outside the
        # pattern never hit the resolver (the last two are dropped)
        checklistforms.parse(schema, {key: "Z00100300029-00001"}, resolve)
        self.assertEqual(checklistforms.parse(schema, {key: "D00300100002-00001"}, resolve), {})
        self.assertEqual(checklistforms.parse(schema, {key: "ABC19877"}, resolve), {})
        self.assertEqual(checklistforms.parse(schema, {key: "xHPK19877"}, resolve), {})   # full match only
        self.assertEqual(calls, [(self.TID, "HPK19877"), (self.TID, "HPK00000")])
        # without ``sn`` every value that isn't a PID is a serial (Chao 2026-09-18)
        nosn = self._schema(type="link", label="Strip", type_id=self.TID)
        self.assertEqual(checklistforms.parse(nosn, {key: "HPK19877"}, resolve), {"S": {"Strip": "Z00100300029-05316"}})
        self.assertEqual(checklistforms.parse(nosn, {key: "D00300100002-00001"}, resolve), {})   # a PID of another type still isn't
        self.assertEqual(checklistforms.parse(nosn, {key: "ABC19877"}, resolve), {})
        self.assertEqual(calls[2:], [(self.TID, "HPK19877"), (self.TID, "ABC19877")])
        # without a resolver (or a type) parse behaves as before
        self.assertEqual(checklistforms.parse(schema, {key: "HPK19877"}), {})
        plain = self._schema(type="qr", label="Any")
        self.assertEqual(checklistforms.parse(plain, {plain["sections"][0]["fields"][0]["key"]: "HPK19877"}, resolve),
                         {"S": {"Any": "HPK19877"}})

    def test_parse_resolves_imagemap_slots_too(self):
        schema = self._schema(type="imagemap", label="Strips", image_id="i", type_id=self.TID, sn=r"HPK\d+",
                              slots=[{"label": "A", "x": 1, "y": 1}, {"label": "B", "x": 2, "y": 2}])
        key = schema["sections"][0]["fields"][0]["key"]
        resolve = lambda tid, sn: {"HPK1": "Z00100300029-00001"}.get(sn)
        self.assertEqual(checklistforms.parse(schema, {f"{key}-m0": "HPK1", f"{key}-m1": "HPK2"}, resolve),
                         {"S": {"Strips": {"A": "Z00100300029-00001"}}})

    def test_endpoint_mirror_hit_costs_no_hwdb_call(self):
        self.client.force_login(get_user_model().objects.create_user("s", "s@s.io", "pw"))
        HwdbComponentEvent.objects.create(instance="dev", part_type_id=self.TID,
                                          part_id=f"{self.TID}-05316", serial_number="HPK19877")
        HwdbComponentEvent.objects.create(instance="prod", part_type_id=self.TID,
                                          part_id=f"{self.TID}-00001", serial_number="HPK00001")
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            d = self.client.get(f"/hw/dev/serial/{self.TID}/?serial=HPK19877").json()
            self.assertEqual(d, {"pid": "Z00100300029-05316", "pids": ["Z00100300029-05316"]})
            api.find_components_by_serial.assert_not_called()
            # a mirror miss → exactly one HWDB call, scoped to the type
            api.find_components_by_serial.return_value = [{"part_id": f"{self.TID}-00007", "serial_number": "HPK7"}]
            d = self.client.get(f"/hw/dev/serial/{self.TID}/?serial=HPK7").json()
            self.assertEqual(d, {"pid": "Z00100300029-00007", "pids": ["Z00100300029-00007"]})
            api.find_components_by_serial.assert_called_once_with(self.TID, "HPK7")
            api.find_components_by_serial.return_value = []
            self.assertEqual(self.client.get(f"/hw/dev/serial/{self.TID}/?serial=nope").json(), {"pid": None, "pids": []})
            # the other instance's mirror row is not ours
            self.assertEqual(self.client.get(f"/hw/dev/serial/{self.TID}/?serial=HPK00001").json(), {"pid": None, "pids": []})
            self.assertEqual(self.client.get(f"/hw/dev/serial/{self.TID}/").json(), {"pid": None, "pids": []})

    def test_a_shared_serial_never_resolves_silently(self):
        # #168 (Hajime): HWDB doesn't enforce unique serials — the endpoint
        # names every holder and resolves none; a submit with one typed is refused
        self.client.force_login(get_user_model().objects.create_user("s", "s@s.io", "pw"))
        for sfx in ("00011", "00012"):
            HwdbComponentEvent.objects.create(instance="dev", part_type_id=self.TID,
                                              part_id=f"{self.TID}-{sfx}", serial_number="HPK19901")
        schema = {"name": "t", "test_type_name": "T", "sections": [{"title": "S", "fields": [
            {"type": "qr", "label": "Strip", "type_id": self.TID}]}]}
        api = _api(schema=schema)
        m1, m2 = _mocked(api)
        with m1, m2:
            d = self.client.get(f"/hw/dev/serial/{self.TID}/?serial=HPK19901").json()
            self.assertEqual(d, {"pid": None, "pids": [f"{self.TID}-00011", f"{self.TID}-00012"]})
            # HWDB's filter answering with two rows behaves the same (mirror miss)
            api.find_components_by_serial.return_value = [{"part_id": f"{self.TID}-00021"}, {"part_id": f"{self.TID}-00020"}]
            self.assertEqual(self.client.get(f"/hw/dev/serial/{self.TID}/?serial=HPK2").json()["pids"],
                             [f"{self.TID}-00020", f"{self.TID}-00021"])
            html = self.client.post(PAGE, {"f0-0": "HPK19901"}, follow=True).content.decode()
        api.post_test.assert_not_called()
        self.assertIn(f"serial number HPK19901 is on 2 items: {self.TID}-00011, {self.TID}-00012 — enter the PID", html)
        # the fill page carries the wording for the live lookup
        self.assertIn('many ? "serial number " + serial + " is on " + d.pids.length + " items: "', html)

    def test_submit_stores_the_pid_for_a_typed_serial(self):
        self.client.force_login(get_user_model().objects.create_user("s", "s@s.io", "pw"))
        HwdbComponentEvent.objects.create(instance="dev", part_type_id=self.TID,
                                          part_id=f"{self.TID}-05316", serial_number="HPK19877")
        schema = dict(SCHEMA)
        schema["sections"] = [{"title": "S", "fields": [
            {"type": "qr", "label": "Strip", "type_id": self.TID, "sn": r"HPK\d{5}"},
            {"type": "qr", "label": "Other", "type_id": self.TID, "sn": r"HPK\d{5}"},
            {"type": "qr", "label": "Plain", "type_id": self.TID}]}]
        api = _api(schema=schema)
        api.find_components_by_serial.return_value = []
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
            self.assertIn(f'data-type-id="{self.TID}" data-sn="HPK\\d{{5}}" data-serial-url="/hw/dev/serial/{self.TID}/"', html)
            # a box without a pattern still resolves serials — every non-PID value is one (Chao 2026-09-18)
            self.assertIn(f'id="f0-2" name="f0-2" value="" autocomplete="off"\n      autocapitalize="characters" spellcheck="false" data-type-id="{self.TID}" data-serial-url="/hw/dev/serial/{self.TID}/">', html)
            self.assertIn("SN HPK\\d{5}", html)         # the label's hint
            self.assertIn("no item of type", html)   # the fill page's refusal text
            self.client.post(PAGE, {"f0-0": "HPK19877", "f0-1": "HPK00000", "f0-2": "HPK19877"})
        data = api.post_test.call_args.args[1]["test_data"]["DATA"]
        self.assertEqual(data["S"], {"Strip": "Z00100300029-05316", "Plain": "Z00100300029-05316"})   # the unknown serial is dropped
        api.find_components_by_serial.assert_called_once_with(self.TID, "HPK00000")


class ImageMapTest(TestCase):
    """#113 (Top CRP): clickable image map — a drawing with tappable slots,
    each scanning one board's PID; values store {slot label: PID}."""

    SLOTS = [{"label": "Board 1", "x": 3.5, "y": 8.0},
             {"label": "Board 2", "x": 3.5, "y": 24.0}]

    def _schema(self, **extra):
        f = {"type": "imagemap", "label": "Boards", "image_id": "img-1",
             "slots": list(self.SLOTS), **extra}
        return checklistforms.normalize(
            {"name": "t", "test_type_name": "T",
             "sections": [{"title": "S", "fields": [f]}]}, "t")

    def test_normalize_keeps_slots_and_drops_malformed_ones(self):
        f = self._schema(slots=self.SLOTS + [
            {"label": "", "x": 1, "y": 1},          # unnamed
            {"label": "Board 1", "x": 9, "y": 9},   # duplicate label
            {"label": "Off", "x": 101, "y": 1},     # outside the image
            {"label": "NoY", "x": 1},               # missing coord
            "Board 9"])["sections"][0]["fields"][0]
        self.assertEqual(f["slots"], self.SLOTS)

    def test_normalize_drops_a_map_without_image_or_slots(self):
        for extra in ({"image_id": ""}, {"slots": []}):
            schema = self._schema(**extra)
            self.assertEqual(schema["sections"][0]["fields"], [], extra)   # the map is dropped (the titled section stays, #192)

    def test_bind_fills_slot_values(self):
        bound = checklistforms.bind(
            self._schema(),
            {"DATA": {"S": {"Boards": {"Board 2": "D00300100002-00014"}}}})
        items = bound["sections"][0]["fields"][0]["items"]
        self.assertEqual([(i["label"], i["value"]) for i in items],
                         [("Board 1", ""), ("Board 2", "D00300100002-00014")])
        self.assertTrue(all(i["name"].endswith(f"-m{n}")
                            for n, i in enumerate(items)))

    def test_parse_collects_filled_slots_and_applies_the_type_guard(self):
        schema = self._schema(type_id="D00300100002")
        key = schema["sections"][0]["fields"][0]["key"]
        data = checklistforms.parse(schema, {
            f"{key}-m0": "D00300100001-00014",   # wrong type — dropped (#112)
            f"{key}-m1": "D00300100002-00014"})
        self.assertEqual(data["S"]["Boards"],
                         {"Board 2": "D00300100002-00014"})
        self.assertEqual(checklistforms.parse(schema, {}), {})  # empty omitted

    def test_a_slot_may_guard_its_own_type(self):
        """Hajime 2026-09-25: the CRU's 12 adapter-board slots are 7 types."""
        f = self._schema(type_id="D00300100002", slots=[
            {"label": "Board 1", "x": 1, "y": 1, "type_id": "d00300100009"},   # its own, uppercased
            {"label": "Board 2", "x": 2, "y": 2, "type_id": "bad"},            # malformed — the map's
            {"label": "Board 3", "x": 3, "y": 3}])["sections"][0]["fields"][0]
        self.assertEqual([s.get("type_id") for s in f["slots"]], ["D00300100009", None, None])
        schema = {"name": "t", "test_type_name": "T", "sections": [{"title": "S", "fields": [f]}]}
        key = f["key"]
        data = checklistforms.parse(schema, {
            f"{key}-m0": "D00300100002-00014",   # the map's type — wrong for this slot
            f"{key}-m1": "D00300100002-00015",
            f"{key}-m2": "D00300100009-00016"})  # wrong for a slot without its own
        self.assertEqual(data["S"]["Boards"], {"Board 2": "D00300100002-00015"})
        bound = checklistforms.bind(schema, {"DATA": {}})
        self.assertEqual([i["type_id"] for i in bound["sections"][0]["fields"][0]["items"]],
                         ["D00300100009", "D00300100002", "D00300100002"])
        # the form guards each input with its slot's type, and names a slot's own
        user = get_user_model().objects.create_user("n2", "n2@n.io", "pw")
        self.client.force_login(user)
        page = dict(SCHEMA)
        page["sections"] = [{"title": "S", "fields": [{"type": "imagemap", "label": "Boards", "image_id": "img-1",
                             "slots": [{"label": "Board 1", "x": 1, "y": 1, "type_id": "D00300100009"},
                                       {"label": "Board 2", "x": 2, "y": 2}]}]}]
        m1, m2 = _mocked(_api(schema=page))
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn('data-type-id="D00300100009"', html)
        self.assertIn('data-serial-url="/hw/dev/serial/D00300100009/"', html)
        self.assertIn('Board 1</label> <span class="cl-hint cl-map-types">D00300100009</span>', html)
        self.assertEqual(html.count("data-type-id="), 1)   # Board 2 has no guard at all

    def test_a_slot_may_guard_several_types(self):
        """Hajime 2026-11-05 (#210): "Slot 1 @ 31.8, 37.6, D…33, D…34" —
        the slot's own Type ID takes a comma list, kept comma-joined; a PID
        of either stands, and the form guards the input with the list."""
        f = self._schema(slots=[{"label": "Slot 1", "x": 31.8, "y": 37.6, "type_id": "d00300100009, D00300100002"},
                                {"label": "Slot 2", "x": 2, "y": 2, "type_id": "D00300100009, nope"}])["sections"][0]["fields"][0]
        self.assertEqual([s.get("type_id") for s in f["slots"]], ["D00300100009,D00300100002", None])
        schema = {"name": "t", "test_type_name": "T", "sections": [{"title": "S", "fields": [f]}]}
        key = f["key"]
        for pid in ("D00300100009-00001", "D00300100002-00001"):
            self.assertEqual(checklistforms.parse(schema, {f"{key}-m0": pid}), {"S": {"Boards": {"Slot 1": pid}}})
        self.assertEqual(checklistforms.parse(schema, {f"{key}-m0": "D00300100001-00001"}), {})
        user = get_user_model().objects.create_user("n3", "n3@n.io", "pw")
        self.client.force_login(user)
        page = dict(SCHEMA)
        page["sections"] = [{"title": "S", "fields": [{"type": "imagemap", "label": "Boards", "image_id": "img-1",
                             "slots": [{"label": "Slot 1", "x": 1, "y": 1, "type_id": "D00300100009,D00300100002"}]}]}]
        m1, m2 = _mocked(_api(schema=page))
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn('data-type-id="D00300100009,D00300100002"', html)
        self.assertIn('data-serial-url="/hw/dev/serial/D00300100009,D00300100002/"', html)
        self.assertIn('Slot 1</label> <span class="cl-hint cl-map-types">D00300100009, D00300100002</span>', html)   # wrappable

    def test_slot_types_may_be_hidden(self):
        """Hajime 2026-11-05: ``slot_types: off`` drops the type ids beside
        the slot labels; the guard stays."""
        f = self._schema(slot_types="OFF", slots=[{"label": "Slot 1", "x": 1, "y": 1, "type_id": "D00300100009"}])["sections"][0]["fields"][0]
        self.assertEqual(f["slot_types"], "off")
        self.assertNotIn("slot_types", self._schema(slot_types="on")["sections"][0]["fields"][0])
        self.client.force_login(get_user_model().objects.create_user("n4", "n4@n.io", "pw"))
        page = dict(SCHEMA)
        page["sections"] = [{"title": "S", "fields": [{"type": "imagemap", "label": "Boards", "image_id": "img-1", "slot_types": "off",
                             "slots": [{"label": "Slot 1", "x": 1, "y": 1, "type_id": "D00300100009"}]}]}]
        m1, m2 = _mocked(_api(schema=page))
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn('data-type-id="D00300100009"', html)
        self.assertNotIn('<span class="cl-hint cl-map-types">', html)

    def test_form_renders_dots_and_slot_inputs(self):
        user = get_user_model().objects.create_user("n", "n@n.io", "pw")
        self.client.force_login(user)
        schema = dict(SCHEMA)
        schema["sections"] = [{"title": "S", "fields": [
            {"type": "imagemap", "label": "Boards", "image_id": "img-1",
             "slots": self.SLOTS, "type_id": "D00300100002"}]}]
        m1, m2 = _mocked(_api(schema=schema))
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn('class="cl-scan cl-map-dot"', html)          # tappable dot
        self.assertIn("left:3.5%; top:8%;", html)
        self.assertIn('title="Board 2"', html)
        self.assertEqual(html.count('data-type-id="D00300100002"'), 2)
        self.assertIn("/shipment-image/img-1/", html)              # the drawing
        self.assertIn("cl-mapzoom", html)          # tap-to-zoom view with dots


class ImageMapLinkedListTest(TestCase):
    """Hajime 2026-09-25: the linked-positions list beside a linking map is
    shown (default), collapsed, or hidden — schema ``linked``."""

    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("m", "m@m.io", "pw"))

    def _html(self, **extra):
        schema = dict(SCHEMA)
        schema["sections"] = [{"title": "S", "fields": [{"type": "imagemap", "label": "Boards", "image_id": "img-1",
                               "slots": [{"label": "Board 1", "x": 1, "y": 1}], "link": True, **extra}]}]
        m1, m2 = _mocked(_api(schema=schema))
        with m1, m2:
            return self.client.get(PAGE).content.decode()

    def test_normalize_keeps_only_the_four_values_with_link(self):
        def f(**extra):
            return checklistforms.normalize({"name": "t", "test_type_name": "T", "sections": [{"title": "S", "fields": [
                {"type": "imagemap", "label": "B", "image_id": "i", "slots": [{"label": "a", "x": 1, "y": 1}], **extra}]}]},
                "t")["sections"][0]["fields"][0]
        self.assertEqual(f(link=True)["linked"], "open")
        self.assertEqual(f(link=True, linked="Collapsed")["linked"], "collapsed")
        self.assertEqual(f(link=True, linked="off")["linked"], "off")
        self.assertEqual(f(link=True, linked="below")["linked"], "below")   # Hajime 2026-11-05
        self.assertEqual(f(link=True, linked="sideways")["linked"], "open")
        self.assertNotIn("linked", f(linked="off"))   # meaningless without link

    def test_open_collapsed_and_off(self):
        html = self._html()
        self.assertIn('<details class="cl-map-pos" open><summary><h3>Linked', html)
        self.assertIn('class="cl-map-cols"', html)
        html = self._html(linked="collapsed")
        self.assertIn('<details class="cl-map-pos"><summary><h3>Linked', html)
        html = self._html(linked="below")   # under the slots, no columns
        self.assertIn('<details class="cl-map-pos" open><summary><h3>Linked', html)
        self.assertNotIn('class="cl-map-cols"', html)
        html = self._html(linked="off")
        self.assertNotIn('<details class="cl-map-pos"', html)
        self.assertNotIn('class="cl-map-cols"', html)
        self.assertIn(f'data-link-url="/hw/dev/checklist-map/{PART}/"', html)   # the slots still link live

    def test_the_preview_shows_the_box_as_a_placeholder(self):
        """Chao 2026-11-05: the editor's preview has no item, so the box
        stands in its chosen place with a note instead of the table."""
        def preview(**extra):
            schema = {"name": "t", "test_type_name": "T", "sections": [{"title": "S", "fields": [
                {"type": "imagemap", "label": "Boards", "image_id": "img-1", "link": True,
                 "slots": [{"label": "Board 1", "x": 1, "y": 1}], **extra}]}]}
            m1, m2 = _mocked(_api())
            with m1, m2:
                return self.client.post(f"{CONFIG_PAGE}preview/", {"config_json": json.dumps(schema), "cl_name": "t"}).content.decode()
        html = preview()
        self.assertIn('class="cl-map-cols"', html)
        self.assertIn('<details class="cl-map-pos" open><summary><h3>Linked', html)
        self.assertIn("The item’s linked positions, on its page.", html)
        self.assertNotIn("cl-map-tbl", html)
        self.assertNotIn("data-link-url", html)
        html = preview(linked="below")
        self.assertNotIn('class="cl-map-cols"', html)
        self.assertIn('<details class="cl-map-pos" open>', html)
        self.assertNotIn('<details class="cl-map-pos"', preview(linked="off"))


class ImageMapLinkTest(TestCase):
    """#133: an imagemap flagged ``link`` places its boards as subcomponents."""
    SCHEMA = {"name": "CRU", "test_type_name": "CRU", "sections": [{"title": "S", "fields": [
        {"type": "imagemap", "label": "Boards", "image_id": "img-1", "link": True,
         "slots": [{"label": "FEB1", "x": 1, "y": 1},       # named like a position
                   {"label": "Board 2", "x": 2, "y": 2},    # → first free for its type
                   {"label": "Board 3", "x": 3, "y": 3}]}]}]}

    def _api(self):
        api = _api(schema=self.SCHEMA, test_types=("ES", "CRU"))
        api.get_component_type.return_value = {"data": {
            "connectors": {"FEB1": "D05700300001", "FEB2": "D05700300001", "CBL1": "D08100100003"},
            "properties": {"specifications": [{"datasheet": {"DATA": {}}}]}}}
        api.get_subcomponents.return_value = {"data": [
            {"functional_position": "CBL1", "part_id": "D08100100003-00009"}]}
        api.patch_subcomponents.return_value = {"status": "OK"}
        return api

    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("m", "m@m.io", "pw"))

    def test_normalize_keeps_the_flag(self):
        f = checklistforms.normalize(self.SCHEMA, "CRU")["sections"][0]["fields"][0]
        self.assertTrue(f["link"])
        plain = {**self.SCHEMA["sections"][0]["fields"][0]}; plain.pop("link")
        n = checklistforms.normalize({**self.SCHEMA, "sections": [{"title": "S", "fields": [plain]}]}, "CRU")
        self.assertNotIn("link", n["sections"][0]["fields"][0])

    def test_submit_places_every_board_in_one_patch(self):
        api = self._api()
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(PAGE, {"f0-0-m0": "D05700300001-00011",
                                    "f0-0-m1": "D05700300001-00012",
                                    "f0-0-m2": "D08100100003-00009"})   # already linked (CBL1)
        api.patch_subcomponents.assert_called_once()
        self.assertEqual(api.patch_subcomponents.call_args.args[1]["subcomponents"],
                         {"FEB1": "D05700300001-00011", "FEB2": "D05700300001-00012",
                          "CBL1": "D08100100003-00009"})
        calls = [c[0] for c in api.mock_calls]
        self.assertLess(calls.index("patch_subcomponents"), calls.index("post_test"))
        data = api.post_test.call_args.args[1]["test_data"]["DATA"]
        self.assertEqual(data["S"]["Boards"]["Board 2"], "D05700300001-00012")

    def test_named_position_refuses_a_board_of_another_type(self):
        api = self._api()
        m1, m2 = _mocked(api)
        with m1, m2:
            r = self.client.post(PAGE, {"f0-0-m0": "D08100100003-00011"}, follow=True)   # a cable into FEB1
            self.assertIn("slot “FEB1”: expects D05700300001 items, not D08100100003", r.content.decode())
            api.patch_subcomponents.assert_not_called()
            d = self.client.post(f"/hw/dev/checklist-map/{PART}/",
                                 {"action": "link", "slot": "FEB1", "pid": "D08100100003-00011"}).json()
            self.assertEqual(d["error"], "position “FEB1” expects D05700300001 items, not D08100100003.")
            api.patch_subcomponents.assert_not_called()

    def test_link_and_unlink_stamp_the_mirror_parent(self):
        """#134: the pick list reads parents from the mirror, so a link made
        here must show up there right away (and an unlink must clear it)."""
        HwdbComponentEvent.objects.create(instance="dev", part_type_id="D05700300001",
                                          part_id="D05700300001-00011", status_id=120)
        api = self._api()
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(f"/hw/dev/checklist-map/{PART}/",
                             {"action": "link", "slot": "FEB1", "pid": "D05700300001-00011"})
            row = HwdbComponentEvent.objects.get(part_id="D05700300001-00011")
            self.assertEqual(row.parent_part_id, PART)
            d = self.client.get("/hw/dev/pid-list/D05700300001/?free=1").json()
            self.assertEqual(d["rows"], [])
            self.assertEqual(d["parented"], 1)
            api.get_subcomponents.return_value = {"data": [
                {"functional_position": "FEB1", "part_id": "D05700300001-00011"}]}
            self.client.post(f"/hw/dev/checklist-map/{PART}/",
                             {"action": "unlink", "pid": "D05700300001-00011"})
            row.refresh_from_db()
            self.assertEqual(row.parent_part_id, "")

    def test_a_cable_end_already_linked_goes_back_as_read(self):
        """#224: these writes send every position back as HWDB answered it,
        so a cable end keeps its END : connector — a bare PID in its place
        would turn it into a bundle link (dev 2026-11-20)."""
        end, feb = "D08100100003-00009.End A:1", "D05700300001-00011"
        api = self._api()
        api.get_subcomponents.return_value = {"data": [{"functional_position": "CBL1", "part_id": end}]}

        def sent():
            out = api.patch_subcomponents.call_args.args[1]["subcomponents"]
            api.patch_subcomponents.reset_mock()
            return out
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(f"/hw/dev/checklist-map/{PART}/",       # a link field, or one slot linked live
                             {"action": "link", "slot": "FEB1", "pid": feb})
            self.assertEqual(sent(), {"FEB1": feb, "FEB2": None, "CBL1": end})
            self.client.post(PAGE, {"f0-0-m0": feb})                 # the map at submit (a table's link column too)
            self.assertEqual(sent(), {"FEB1": feb, "FEB2": None, "CBL1": end})
            api.get_subcomponents.return_value = {"data": [
                {"functional_position": "CBL1", "part_id": end},
                {"functional_position": "FEB1", "part_id": feb}]}
            self.client.post(f"/hw/dev/checklist-map/{PART}/", {"action": "unlink", "pid": feb})
            self.assertEqual(sent(), {"FEB1": None, "FEB2": None, "CBL1": end})

    def test_link_field_links_live_like_one_slot(self):
        """#135: a link field on an item's page carries the state URL, a
        link/unlink button keyed on its position, and (no type_id) a pick
        button whose type comes from the live state."""
        schema = {"name": "CRU", "test_type_name": "CRU", "sections": [{"title": "S", "fields": [
            {"type": "link", "label": "FEB", "position": "FEB1"},
            {"type": "link", "label": "Any board", "type_id": "D05700300001"}]}]}
        m1, m2 = _mocked(_api(schema=schema, test_types=("ES", "CRU")))
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
            self.assertIn(f'class="cl-lnk" data-link-url="/hw/dev/checklist-map/{PART}/"', html)
            self.assertIn('cl-pick" data-target="f0-0" data-free="1" data-slot="FEB1" hidden', html)
            self.assertIn('cl-map-lnk" data-slot="FEB1" data-for="f0-0" hidden', html)
            self.assertIn('class="cl-hint cl-lnk-in" data-for="f0-0"', html)
            self.assertIn('cl-pick" data-target="f0-1" data-free="1" title=', html)     # typed: no live type
            # #171 (Anselmo): Scan uses this device's camera — a phone button + panel per field,
            # the scan page carrying the field's type when it has one
            self.assertIn('<button type="button" class="es-btn quiet cl-phone" data-target="f0-0" title="Scan with your phone">', html)
            self.assertIn('<button type="button" class="es-btn quiet cl-phone" data-target="f0-1" title="Scan with your phone">', html)
            self.assertIn(f'href="http://testserver/hw/dev/scan/?target={PART}&amp;free=1&amp;one=1"', html)
            self.assertIn(f'href="http://testserver/hw/dev/scan/?target={PART}&amp;free=1&amp;type=D05700300001&amp;one=1"', html)
            self.assertEqual(html.count('<div class="cl-phone-panel" hidden'), 2)
            blank = self.client.get(f"/hw/dev/part/{PTID}-blank/checklist/{NAME}/").content.decode()
            self.assertNotIn('class="es-btn quiet cl-phone"', blank)   # the device's blank form has no item to scan for
            self.assertIn('cl-map-lnk" data-slot="" data-for="f0-1" hidden', html)        # unpositioned: first free
        # no item (type preview) → a plain field, nothing to link into
        from django.template.loader import render_to_string
        n = checklistforms.normalize(schema, "CRU")
        plain = render_to_string("explore/_checklist_field.html",
                                 {"f": n["sections"][0]["fields"][0], "part_id": None})
        self.assertNotIn("cl-lnk", plain)
        self.assertNotIn("cl-map-lnk", plain)

    def test_occupied_named_position_fails_by_slot(self):
        api = self._api()
        api.get_subcomponents.return_value = {"data": [
            {"functional_position": "FEB1", "part_id": "D05700300001-00099"}]}
        m1, m2 = _mocked(api)
        with m1, m2:
            r = self.client.post(PAGE, {"f0-0-m0": "D05700300001-00011"}, follow=True)
        api.patch_subcomponents.assert_not_called()
        api.post_test.assert_not_called()
        self.assertIn("slot “FEB1”: position already holds D05700300001-00099", r.content.decode())

    def test_fill_page_shows_positions_and_links_without_submitting(self):
        api = self._api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
            self.assertIn(f'data-link-url="/hw/dev/checklist-map/{PART}/"', html)
            self.assertIn('class="es-btn quiet cl-map-lnk" data-slot="Board 2"', html)
            # #134: every slot gets a pick button; untyped map → type(s) come from the live state
            self.assertIn('cl-pick" data-target="f0-0-m1" data-free="1" data-slot="Board 2" hidden', html)
            self.assertIn('<div class="cl-map-cols">', html)          # packing-page layout
            self.assertIn(f'<table class="cl-map-tbl" data-part-url="/hw/dev/part/{PART}/">', html)   # occupants link to their item pages
            # live state (type names from the mirror when known)
            d = self.client.get(f"/hw/dev/checklist-map/{PART}/").json()
            self.assertEqual(d["positions"][0], {"position": "CBL1", "child_type_id": "D08100100003",
                                                 "child_type_name": "D08100100003",
                                                 "child_types": [{"id": "D08100100003", "name": "D08100100003"}],
                                                 "part_id": "D08100100003-00009"})
            self.assertIsNone(d["error"])
            # link a board into its named slot → one PATCH, complete dict
            d = self.client.post(f"/hw/dev/checklist-map/{PART}/",
                                 {"action": "link", "slot": "FEB1", "pid": "D05700300001-00011"}).json()
            self.assertIsNone(d["error"])
            self.assertEqual(api.patch_subcomponents.call_args.args[1]["subcomponents"]["FEB1"],
                             "D05700300001-00011")
            # a slot with no position of that name → first free for the type
            d = self.client.post(f"/hw/dev/checklist-map/{PART}/",
                                 {"action": "link", "slot": "Board 2", "pid": "D05700300001-00012"}).json()
            self.assertEqual(api.patch_subcomponents.call_args.args[1]["subcomponents"]["FEB1"],
                             "D05700300001-00012")   # mocked occupants never change, so FEB1 is still free
            # unlink frees the position it sits in
            d = self.client.post(f"/hw/dev/checklist-map/{PART}/",
                                 {"action": "unlink", "pid": "D08100100003-00009"}).json()
            self.assertIsNone(d["error"])
            self.assertIsNone(api.patch_subcomponents.call_args.args[1]["subcomponents"]["CBL1"])
            d = self.client.post(f"/hw/dev/checklist-map/{PART}/",
                                 {"action": "unlink", "pid": "D05700300001-00077"}).json()
            self.assertIn("not linked here", d["error"])
        api.post_test.assert_not_called()

    def test_editor_ships_the_link_checkbox_and_lists_positions(self):
        api = self._api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(CONFIG_PAGE).content.decode()
            self.assertIn('class="ff-maplink"', html)
            self.assertIn('class="ec-hint ff-mappos"', html)
            self.assertIn(f"/hw/dev/type-positions/{PTID}/", html)
            self.assertEqual(self.client.get(f"/hw/dev/type-positions/{PTID}/").json(), {"positions": [
                {"position": "CBL1", "child_type_id": "D08100100003"},
                {"position": "FEB1", "child_type_id": "D05700300001"},
                {"position": "FEB2", "child_type_id": "D05700300001"}]})


class ConstantCellsTest(TestCase):
    """#114 (HVS): fixed-string table cells — the "Expected" column shows a
    constant, is not editable, and formulas can reference numeric ones."""

    def _schema(self, columns):
        return checklistforms.normalize(
            {"name": "t", "test_type_name": "T",
             "sections": [{"title": "S", "fields": [
                 {"type": "table", "label": "M", "columns": columns}]}]}, "t")

    COLS = [{"label": "Expected", "text": "3.1+-0.1"}, "Measurement",
            {"label": "Diff", "formula": "3.1 - C2"}]

    def test_normalize_keeps_texts_and_text_beats_formula(self):
        f = self._schema(self.COLS + [
            {"label": "Both", "text": "x", "formula": "C1"}]
        )["sections"][0]["fields"][0]
        self.assertEqual(f["texts"], {"Expected": "3.1+-0.1", "Both": "x"})
        self.assertEqual(f["formulas"], {"Diff": "3.1 - C2"})

    def test_parse_stores_the_constant_and_ignores_posted_overrides(self):
        schema = self._schema(self.COLS)
        key = schema["sections"][0]["fields"][0]["key"]
        data = checklistforms.parse(schema, {
            f"{key}-c0": "999", f"{key}-c1": "3.0"})
        self.assertEqual(data["S"]["M"],
                         {"Expected": "3.1+-0.1", "Measurement": 3.0,
                          "Diff": 0.1})

    def test_numeric_constant_is_referenceable_by_a_formula(self):
        schema = self._schema([{"label": "Expected", "text": "3.1"},
                               "Measurement",
                               {"label": "Diff", "formula": "C1 - C2"}])
        key = schema["sections"][0]["fields"][0]["key"]
        data = checklistforms.parse(schema, {f"{key}-c1": "3.0"})
        self.assertEqual(data["S"]["M"],
                         {"Expected": 3.1, "Measurement": 3.0, "Diff": 0.1})

    def test_untouched_table_is_omitted_despite_constants(self):
        schema = self._schema(self.COLS)
        self.assertEqual(checklistforms.parse(schema, {}), {})

    def test_bind_shows_the_constant_without_tolerance_paint(self):
        schema = self._schema(self.COLS)
        schema["sections"][0]["fields"][0]["min"] = 0.0
        schema["sections"][0]["fields"][0]["max"] = 5.0
        cells = {c["column"]: c for c in checklistforms.bind(
            schema, {})["sections"][0]["fields"][0]["cells"]}
        self.assertEqual(cells["Expected"]["value"], "3.1+-0.1")
        self.assertIsNone(cells["Expected"]["min"])
        self.assertEqual(cells["Measurement"]["min"], 0.0)

    def test_normalize_maps_named_tints_and_drops_junk(self):
        # #115: table background color — named palette or #rrggbb
        f = self._schema(self.COLS)
        for given, want in (("yellow", "#fff2cc"), ("#AbCdEf", "#abcdef")):
            g = checklistforms.normalize(
                {"name": "t", "test_type_name": "T", "sections": [
                    {"title": "S", "fields": [{"type": "table", "label": "M",
                                               "columns": ["A"], "color": given}]}]},
                "t")["sections"][0]["fields"][0]
            self.assertEqual(g["color"], want, given)
        for bad in ("purpleish", "url(x)", "#abc", ""):
            g = checklistforms.normalize(
                {"name": "t", "test_type_name": "T", "sections": [
                    {"title": "S", "fields": [{"type": "table", "label": "M",
                                               "columns": ["A"], "color": bad}]}]},
                "t")["sections"][0]["fields"][0]
            self.assertNotIn("color", g, bad)

    def test_form_renders_the_tint(self):
        user = get_user_model().objects.create_user("t", "t@t.io", "pw")
        self.client.force_login(user)
        schema = dict(SCHEMA)
        schema["sections"] = [{"title": "S", "fields": [
            {"type": "table", "label": "M", "columns": ["A"],
             "color": "yellow"}]}]
        m1, m2 = _mocked(_api(schema=schema))
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn("cl-tint", html)
        self.assertIn("--cl-tint: #fff2cc;", html)

    def test_column_color_tints_its_cells_only(self):   # #139
        user = get_user_model().objects.create_user("n", "n@n.io", "pw")
        self.client.force_login(user)
        schema = dict(SCHEMA)
        cols = list(self.COLS) + [{"label": "Batch", "color": "yellow"}, {"label": "Bad", "color": "purple"}]
        schema["sections"] = [{"title": "S", "fields": [
            {"type": "table", "label": "M", "columns": cols}]}]
        norm = checklistforms.normalize(schema, NAME)["sections"][0]["fields"][0]
        self.assertEqual(norm["col_color"], {"Batch": "#fff2cc"})   # unknown name dropped
        m1, m2 = _mocked(_api(schema=schema))
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn('<td class="cl-tint" style="--cl-tint: #fff2cc;"><input name="f0-0-c3"', html)
        self.assertNotIn('<th class="cl-tint"', html)              # header stays plain
        self.assertNotIn('<td class="cl-tint" style="--cl-tint: #fff2cc;"><input name="f0-0-c1"', html)

    def test_cell_borders_default_on_and_opt_out(self):   # #139
        user = get_user_model().objects.create_user("n", "n@n.io", "pw")
        self.client.force_login(user)
        schema = dict(SCHEMA)
        schema["sections"] = [{"title": "S", "fields": [
            {"type": "table", "label": "M", "columns": self.COLS}]}]
        norm = checklistforms.normalize(schema, NAME)
        self.assertTrue(norm["sections"][0]["fields"][0]["grid"])
        m1, m2 = _mocked(_api(schema=schema))
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn('<table class="cl-table cl-gridlines"', html)
        schema["sections"][0]["fields"][0]["grid"] = False   # only a real false opts out
        self.assertNotIn("grid", checklistforms.normalize(schema, NAME)["sections"][0]["fields"][0])
        schema["sections"][0]["fields"][0]["grid"] = "no"
        self.assertTrue(checklistforms.normalize(schema, NAME)["sections"][0]["fields"][0]["grid"])

    def test_form_renders_the_constant_readonly(self):
        user = get_user_model().objects.create_user("n", "n@n.io", "pw")
        self.client.force_login(user)
        schema = dict(SCHEMA)
        schema["sections"] = [{"title": "S", "fields": [
            {"type": "table", "label": "M", "columns": self.COLS}]}]
        m1, m2 = _mocked(_api(schema=schema))
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn('<td class="cl-const"><span data-ci="0" data-const>3.1+-0.1</span></td>', html)
        self.assertNotIn('value="3.1+-0.1"', html)   # #139: text, not a boxed input


class StackedCellTest(TestCase):
    """#117 (HVS): a "column" inside a row stacks several fields in one cell
    — one field on the left, three stacked on the right."""

    CFG = {"name": "t", "test_type_name": "T", "sections": [
        {"title": "S", "fields": [
            {"type": "row", "fields": [
                {"type": "textarea", "label": "Step 3"},
                {"type": "column", "fields": [
                    {"type": "check", "label": "20-A405"},
                    {"type": "check", "label": "20-A502"},
                    {"type": "check", "label": "20-G202"}]}]}]}]}

    def test_normalize_keeps_the_column_and_keys_every_leaf(self):
        row = checklistforms.normalize(dict(self.CFG), "t")["sections"][0]["fields"][0]
        self.assertEqual([k.get("type") for k in row["fields"]],
                         ["textarea", "column"])
        keys = [leaf["key"] for _, leaf in checklistforms.leaf_fields(
            checklistforms.normalize(dict(self.CFG), "t"))]
        self.assertEqual(len(keys), len(set(keys)), keys)   # unique
        self.assertEqual(len(keys), 4)

    def test_single_field_column_collapses_to_the_field(self):
        cfg = {"name": "t", "test_type_name": "T", "sections": [
            {"title": "S", "fields": [{"type": "row", "fields": [
                {"type": "text", "label": "A"},
                {"type": "column", "fields": [{"type": "text", "label": "B"}]}]}]}]}
        row = checklistforms.normalize(cfg, "t")["sections"][0]["fields"][0]
        self.assertEqual([k["type"] for k in row["fields"]], ["text", "text"])

    def test_parse_and_bind_reach_stacked_fields(self):
        schema = checklistforms.normalize(dict(self.CFG), "t")
        keys = {leaf["label"]: leaf["key"]
                for _, leaf in checklistforms.leaf_fields(schema)}
        data = checklistforms.parse(schema, {keys["Step 3"]: "done",
                                             keys["20-A502"]: "pass"})
        self.assertEqual(data["S"],
                         {"Step 3": "done", "20-A502": True})
        bound = checklistforms.bind(schema, {"DATA": data})
        vals = {leaf["label"]: leaf.get("value")
                for _, leaf in checklistforms.leaf_fields(bound)}
        self.assertEqual(vals["20-A502"], "pass")

    def test_form_renders_the_stacked_cell(self):
        user = get_user_model().objects.create_user("n", "n@n.io", "pw")
        self.client.force_login(user)
        schema = dict(SCHEMA)
        schema["sections"] = dict(self.CFG)["sections"]
        m1, m2 = _mocked(_api(schema=schema))
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn('class="cl-col"', html)
        self.assertIn("20-G202", html)


class TableLinkTest(TestCase):
    """#153 (Anselmo): a table flagged ``link`` takes PIDs / serials in its
    cells and links them as sub-components — of the item, or of the
    sub-assembly sitting in one of its positions (``into``)."""
    SIPM, SC = "D00400300001", "D00800100003"
    SCHEMA = {"name": "SC", "test_type_name": "SC", "sections": [{"title": "S", "fields": [
        {"type": "table", "label": "Boards", "link": True, "type_id": SIPM, "sn": r"HPK\d{5}",
         "into": "SC1", "columns": ["B1", "B2", "B3", {"label": "OK", "check": True}]}]}]}

    def _api(self, into=True):
        api = _api(schema=self.SCHEMA, test_types=("ES", "SC"))
        # the item (PTID) holds a supercell in SC1; the supercell has 3 SiPM positions, one taken
        api.get_component_type.side_effect = lambda t: {"data": {
            "connectors": ({"P1": self.SIPM, "P2": self.SIPM, "P3": self.SIPM} if t == self.SC
                           else {"SC1": self.SC, "SC2": self.SC}),
            "properties": {"specifications": [{"datasheet": {"DATA": {}}}]}}}
        api.get_subcomponents.side_effect = lambda pid: {"data": (
            [{"functional_position": "SC1", "part_id": f"{self.SC}-00001"}] if pid == PART
            else [{"functional_position": "P3", "part_id": f"{self.SIPM}-00099"}])}
        api.patch_subcomponents.return_value = {"status": "OK"}
        return api

    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("t", "t@t.io", "pw"))

    def test_normalize_keeps_link_into_type_and_sn(self):
        f = checklistforms.normalize(self.SCHEMA, "SC")["sections"][0]["fields"][0]
        self.assertEqual((f["link"], f["into"], f["type_id"], f["sn"]), (True, "SC1", self.SIPM, r"HPK\d{5}"))
        plain = {k: v for k, v in self.SCHEMA["sections"][0]["fields"][0].items() if k not in ("link", "into")}
        n = checklistforms.normalize({**self.SCHEMA, "sections": [{"title": "S", "fields": [plain]}]}, "SC")
        f = n["sections"][0]["fields"][0]
        self.assertNotIn("link", f)
        self.assertNotIn("type_id", f)   # the guard only exists on a linking table

    def test_parse_keeps_pids_resolves_serials_drops_the_rest(self):
        schema = checklistforms.normalize(self.SCHEMA, "SC")
        resolve = lambda tid, sn: f"{tid}-05316" if sn == "HPK19877" else None
        data = checklistforms.parse(schema, {"f0-0-c0": f"{self.SIPM}-00011", "f0-0-c1": "HPK19877",
                                             "f0-0-c2": "D00900000001-00001", "f0-0-c3": "pass"}, resolve)
        self.assertEqual(data["S"]["Boards"], {"B1": f"{self.SIPM}-00011", "B2": f"{self.SIPM}-05316", "OK": True})
        self.assertEqual(checklistforms.table_link_requests(schema, data),
                         [{"label": "Boards", "into": "SC1", "pids": [f"{self.SIPM}-00011", f"{self.SIPM}-05316"]}])
        self.assertEqual(checklistforms.parse(schema, {"f0-0-c0": "HPK00000"}, resolve), {})   # unknown serial = nothing typed

    def test_a_table_without_a_type_takes_the_one_the_positions_accept(self):
        # Chao 2026-09-18: no Type ID on the table = the type at hand — the
        # supercell's positions all take SiPM boards, so serials resolve
        plain = {k: v for k, v in self.SCHEMA["sections"][0]["fields"][0].items() if k not in ("type_id", "sn")}
        api = self._api()
        api.get_image_response.return_value = mock.Mock(content=json.dumps(
            {**self.SCHEMA, "sections": [{"title": "S", "fields": [plain]}]}).encode())
        api.find_components_by_serial.return_value = [{"part_id": f"{self.SIPM}-05316"}]
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
            self.assertIn(f'class="cl-pidcell" data-type-id="{self.SIPM}" data-serial-url="/hw/dev/serial/{self.SIPM}/"', html)
            self.assertIn(f'data-into="SC1" data-type-id="{self.SIPM}"', html)
            self.client.post(PAGE, {"f0-0-c0": "HPK19877"})
        api.find_components_by_serial.assert_called_once_with(self.SIPM, "HPK19877")
        self.assertEqual(api.patch_subcomponents.call_args.args[1]["subcomponents"]["P1"], f"{self.SIPM}-05316")
        # without ``into`` the item's own positions decide — all supercells here
        api.get_image_response.return_value = mock.Mock(content=json.dumps(
            {**self.SCHEMA, "sections": [{"title": "S", "fields": [{k: v for k, v in plain.items() if k != "into"}]}]}).encode())
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn(f'class="cl-pidcell" data-type-id="{self.SC}"', html)
        # positions of several types = no default (PIDs only)
        api.get_component_type.side_effect = lambda t: {"data": {"connectors": {"SC1": self.SC, "X": self.SIPM},
                                                                 "properties": {"specifications": [{"datasheet": {"DATA": {}}}]}}}
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn('class="cl-pidcell">', html)

    def test_submit_links_the_boards_into_the_supercell(self):
        api = self._api()
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(PAGE, {"f0-0-c0": f"{self.SIPM}-00011", "f0-0-c1": f"{self.SIPM}-00012"})
        api.patch_subcomponents.assert_called_once_with(f"{self.SC}-00001", {
            "component": {"part_id": f"{self.SC}-00001"},
            "subcomponents": {"P1": f"{self.SIPM}-00011", "P2": f"{self.SIPM}-00012", "P3": f"{self.SIPM}-00099"}})
        calls = [c[0] for c in api.mock_calls]
        self.assertLess(calls.index("patch_subcomponents"), calls.index("post_test"))

    def test_submit_refuses_when_the_position_is_empty(self):
        api = self._api()
        api.get_subcomponents.side_effect = lambda pid: {"data": []}
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.post(PAGE, {"f0-0-c0": f"{self.SIPM}-00011"}, follow=True).content.decode()
        api.patch_subcomponents.assert_not_called()
        api.post_test.assert_not_called()
        self.assertIn("position “SC1” of", html)
        self.assertIn("is empty", html)

    def test_no_into_links_into_the_item_itself(self):
        schema = {**self.SCHEMA, "sections": [{"title": "S", "fields": [
            {**self.SCHEMA["sections"][0]["fields"][0], "into": "", "type_id": self.SC}]}]}
        api = _api(schema=schema, test_types=("ES", "SC"))
        api.get_component_type.return_value = {"data": {"connectors": {"SC1": self.SC, "SC2": self.SC},
                                                        "properties": {"specifications": [{"datasheet": {"DATA": {}}}]}}}
        api.get_subcomponents.return_value = {"data": []}
        api.patch_subcomponents.return_value = {"status": "OK"}
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(PAGE, {"f0-0-c0": f"{self.SC}-00007"})
        api.patch_subcomponents.assert_called_once_with(PART, {
            "component": {"part_id": PART}, "subcomponents": {"SC1": f"{self.SC}-00007", "SC2": None}})

    def test_live_link_now_answers_with_what_is_linked(self):
        api = self._api()
        linked_after = {"data": [{"functional_position": "P1", "part_id": f"{self.SIPM}-00011"},
                                 {"functional_position": "P3", "part_id": f"{self.SIPM}-00099"}]}
        state = {"n": 0}
        def subs(pid):
            if pid == PART:
                return {"data": [{"functional_position": "SC1", "part_id": f"{self.SC}-00001"}]}
            state["n"] += 1
            return linked_after if state["n"] > 1 else {"data": [{"functional_position": "P3", "part_id": f"{self.SIPM}-00099"}]}
        api.get_subcomponents.side_effect = subs
        m1, m2 = _mocked(api)
        with m1, m2:
            resp = self.client.post(f"/hw/dev/checklist-map/{PART}/", {"action": "link_table", "into": "SC1",
                                                                       "pid": [f"{self.SIPM}-00011"]})
        self.assertEqual(resp.json(), {"target": f"{self.SC}-00001", "linked": [f"{self.SIPM}-00011"], "error": None})
        self.assertEqual(api.patch_subcomponents.call_args.args[1]["subcomponents"]["P1"], f"{self.SIPM}-00011")

    def test_check_table_is_link_now_as_a_dry_run(self):
        api = self._api()
        status = {"data": {"status": {"id": 130, "name": "QA/QC Tests - Failed"}}}
        def detail(pid):
            if pid.endswith("-00404"):
                raise requests.HTTPError("404", response=mock.Mock(status_code=404))
            return status if pid.endswith("-00130") else {"data": {"status": {"id": 110, "name": "Waiting"}}}
        api.get_component.side_effect = detail
        HwdbComponentEvent.objects.create(instance="dev", part_id=f"{self.SIPM}-00012", part_type_id=self.SIPM,
                                          status="Unknown", status_id=3)
        m1, m2 = _mocked(api)
        with m1, m2:
            resp = self.client.post(f"/hw/dev/checklist-map/{PART}/", {"action": "check_table", "into": "SC1", "type_id": self.SIPM, "cell": [
                f"{self.SIPM}-00011", "HPK1", f"{self.SIPM}-00011", f"{self.SIPM}-00099", f"{self.SIPM}-00404",
                f"{self.SIPM}-00012", f"{self.SIPM}-00130", f"{self.SIPM}-00013", f"{self.SIPM}-00014"]})
        d = resp.json()
        self.assertEqual((d["target"], d["error"]), (f"{self.SC}-00001", None))
        self.assertEqual([(r["ok"], r["note"]) for r in d["results"]], [
            (True, "→ P1"), (False, f"no item of type {self.SIPM} has this serial number"), (False, "duplicate"), (True, "already linked"),
            (False, "unknown to HWDB"), (False, "status “Unknown” — HWDB won’t link it"),
            (False, "status “QA/QC Tests - Failed” — HWDB won’t link it"), (True, "→ P2"),
            (False, f"no free position for {self.SIPM} items")])
        api.patch_subcomponents.assert_not_called()   # nothing written
        api.get_subcomponents.side_effect = lambda pid: {"data": []}
        with m1, m2:
            d = self.client.post(f"/hw/dev/checklist-map/{PART}/", {"action": "check_table", "into": "SC1",
                                                                    "cell": [f"{self.SIPM}-00011"]}).json()
        self.assertEqual(d["results"], [])
        self.assertIn("position “SC1” of", d["error"])
        with m1, m2:   # a table without a Type ID never looks a serial up — say so
            d = self.client.post(f"/hw/dev/checklist-map/{PART}/", {"action": "check_table", "cell": ["HPK19901"]}).json()
        self.assertIn("not a PID — the positions take several types", d["results"][0]["note"])

    def test_fill_page_renders_pid_cells_and_the_link_bar(self):
        api = self._api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn(f'class="cl-pidcell" data-type-id="{self.SIPM}" data-sn="HPK\d{{5}}" data-serial-url="/hw/dev/serial/{self.SIPM}/"', html)
        self.assertIn('class="cl-tbl-link" data-link-url="/hw/dev/checklist-map/', html)
        self.assertIn(f'data-into="SC1" data-type-id="{self.SIPM}"', html)
        self.assertIn("of the item in “SC1”", html)
        self.assertIn('class="es-btn quiet cl-tbl-lnk"', html)
        self.assertIn('class="es-btn quiet cl-tbl-chk"', html)
        # Hajime: scan and pick per cell
        self.assertIn('<button type="button" class="cl-scan cl-cell-btn" data-target="f0-0-c0"', html)
        self.assertIn('<button type="button" class="cl-pick cl-cell-btn" data-target="f0-0-c0" data-free="1"', html)

    def test_fill_page_offers_phone_scanning_per_row_and_for_the_table(self):
        # #170 (Anselmo): a row is one physical location — its 📱 fills that
        # row from the phone; the table's button fills in reading order. The
        # panel carries the scan page (target = this item, free text) and
        # the feed scoped to it, polled from the newest scan at load.
        schema = {**self.SCHEMA, "sections": [{"title": "S", "fields": [
            {**self.SCHEMA["sections"][0]["fields"][0], "rows": [{"label": "Left"}, {"label": "Right"}]}]}]}
        api = _api(schema=schema, test_types=("ES", "SC"))
        api.get_component_type.return_value = {"data": {"connectors": {"SC1": self.SC},
                                                        "properties": {"specifications": [{"datasheet": {"DATA": {}}}]}}}
        api.get_subcomponents.return_value = {"data": []}
        old = PackScan.objects.create(instance="dev", username="t", part_id="X")
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn('<th scope="row" class="cl-rowlab">Left <button type="button" class="cl-phone cl-cell-btn"', html)
        self.assertIn('<th scope="row" class="cl-rowlab">Right <button type="button" class="cl-phone cl-cell-btn"', html)
        self.assertIn('class="es-btn quiet cl-tbl-phone"', html)
        self.assertIn(f'<div class="cl-phone-panel" hidden data-feed="/hw/dev/scan/feed/?target={PART}" data-ack="/hw/dev/scan/ack/" data-since="{old.id}">', html)
        # the table's type and serial pattern ride on its scan page, so the phone can refuse a wrong code
        self.assertIn(f'href="http://testserver/hw/dev/scan/?target={PART}&amp;free=1&amp;type={self.SIPM}&amp;sn=HPK%5Cd%7B5%7D"', html)
        self.assertIn('<div class="cl-phone-qr"><svg', html)
        self.assertIn("signed in as <strong>t</strong>", html)
        # the device's blank form has no item to scan for
        with m1, m2:
            html = self.client.get(f"/hw/dev/part/{PTID}-blank/checklist/{NAME}/").content.decode()
        self.assertNotIn('class="cl-phone cl-cell-btn"', html)
        self.assertNotIn('class="es-btn quiet cl-tbl-phone"', html)
        self.assertNotIn('<div class="cl-phone-panel"', html)


class AssemblyFieldTest(TestCase):
    """Hajime 2026-09-20: the item's assembly list inside a checklist — live
    positions, a link to the Link items page, the list stored at submit."""
    SCHEMA = {"name": "SC", "test_type_name": "SC", "sections": [{"title": "S", "fields": [
        {"type": "assembly", "label": "Sensors"}, {"type": "check", "label": "Done"}]}]}

    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("t", "t@t.io", "pw"))

    def test_normalize_keeps_it_and_parse_ignores_it(self):
        schema = checklistforms.normalize(self.SCHEMA, "SC")
        self.assertEqual(schema["sections"][0]["fields"][0], {"type": "assembly", "label": "Sensors", "key": "f0-0"})
        self.assertEqual(checklistforms.parse(schema, {"f0-1": "pass"}), {"S": {"Done": True}})

    def test_every_item_checklist_links_to_the_item_fnal_hwdb_and_link_subcomponents(self):
        api = _api(schema=self.SCHEMA, test_types=("ES", "SC"))
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn(f'<span class="cl-crumb-links"><a href="/hw/dev/part/{PART}/">Item</a> · '
                      f'<a href="https://dbweb2.fnal.gov:8443/cdbdev/edit/component/{PART}" target="_blank"', html)
        self.assertIn(f'<a href="/hw/dev/part/{PART}/pack/" title="Link, unlink and move sub-components">Link subcomponents</a>', html)
        with m1, m2:
            html = self.client.get(f"/hw/dev/part/{PTID}-blank/checklist/{NAME}/").content.decode()
        self.assertNotIn('<span class="cl-crumb-links">', html)

    def test_fill_page_shows_the_live_list_and_the_link_items_link(self):
        api = _api(schema=self.SCHEMA, test_types=("ES", "SC"))
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn(f'class="cl-map-pos cl-asm" data-link-url="/hw/dev/checklist-map/{PART}/"', html)
        self.assertIn(f'href="/hw/dev/part/{PART}/pack/"', html)
        self.assertIn(f'<table class="cl-map-tbl" data-part-url="/hw/dev/part/{PART}/">', html)   # occupants link to their item pages
        with m1, m2:   # the blank (offline) form has no item
            html = self.client.get(f"/hw/dev/part/{PTID}-blank/checklist/{NAME}/").content.decode()
        self.assertIn("linked sub-components show here on its page", html)
        self.assertNotIn('class="cl-map-pos cl-asm"', html)

    SC = "D00800100003"
    INTO = {"name": "SC", "test_type_name": "SC", "sections": [{"title": "S", "fields": [
        {"type": "assembly", "label": "Boards", "into": "SC1"}, {"type": "check", "label": "Done"}]}]}

    def _into_api(self, occupied=True):
        # the item holds a supercell in SC1; the supercell has 3 SiPM positions, one taken
        api = _api(schema=self.INTO, test_types=("ES", "SC"))
        api.get_component_type.side_effect = lambda t: {"data": {"connectors": (
            {"P1": "D00400300001", "P2": "D00400300001", "P3": "D00400300001"} if t == self.SC else {"SC1": self.SC, "SC2": self.SC})}}
        api.get_subcomponents.side_effect = lambda pid: {"data": (
            ([{"functional_position": "SC1", "part_id": f"{self.SC}-00001"}] if occupied else []) if pid == PART
            else [{"functional_position": "P3", "part_id": "D00400300001-00099"}])}
        api.patch_subcomponents.return_value = {"status": "OK"}
        return api

    def test_into_lists_the_sub_assembly_in_that_position(self):
        # Chao 2026-09-21: an assembly field may show the sub-components of
        # the item in one of THIS item's positions (the supercell in SC1)
        schema = checklistforms.normalize(self.INTO, "SC")
        self.assertEqual(schema["sections"][0]["fields"][0], {"type": "assembly", "label": "Boards", "into": "SC1", "key": "f0-0"})
        api = self._into_api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
            body = json.loads(self.client.get(f"/hw/dev/checklist-map/{PART}/?into=SC1").content)
        self.assertIn(f'class="cl-map-pos cl-asm" data-link-url="/hw/dev/checklist-map/{PART}/?into=SC1" data-pack-url="/hw/dev/part/{PART}/pack/"', html)
        self.assertIn('<span class="cl-hint cl-asm-in">in the item in “SC1”</span>', html)
        # the map GET lists the supercell's positions and names it, so the page can point Link items at it
        self.assertEqual(body["target"], f"{self.SC}-00001")
        self.assertEqual([(p["position"], p["part_id"]) for p in body["positions"]],
                         [("P1", None), ("P2", None), ("P3", "D00400300001-00099")])
        # unlinking from that list patches the supercell, not the item
        with m1, m2:
            body = json.loads(self.client.post(f"/hw/dev/checklist-map/{PART}/?into=SC1",
                                               {"action": "unlink", "pid": "D00400300001-00099"}).content)
        self.assertIsNone(body["error"])
        self.assertEqual(api.patch_subcomponents.call_args.args[0], f"{self.SC}-00001")
        self.assertEqual(api.patch_subcomponents.call_args.args[1]["subcomponents"], {"P1": None, "P2": None, "P3": None})
        # the blank form says whose list it is
        with m1, m2:
            html = self.client.get(f"/hw/dev/part/{PTID}-blank/checklist/{NAME}/").content.decode()
        self.assertIn("The sub-components of the item in “SC1” show here on its page.", html)

    def test_one_map_get_answers_every_list_on_the_page(self):
        # #172: the page asks for all its lists at once (into "" = the item
        # itself) and each sub-assembly's reads happen once
        api = self._into_api()
        m1, m2 = _mocked(_memo_client(api))
        with m1, m2:
            body = json.loads(self.client.get(f"/hw/dev/checklist-map/{PART}/?into=&into=SC1&into=SC2").content)
        self.assertEqual([(l["into"], l["target"], l["error"] is None) for l in body["lists"]],
                         [("", PART, True), ("SC1", f"{self.SC}-00001", True), ("SC2", None, False)])
        self.assertEqual([p["position"] for p in body["lists"][0]["positions"]], ["SC1", "SC2"])
        self.assertEqual([(p["position"], p["part_id"]) for p in body["lists"][1]["positions"]],
                         [("P1", None), ("P2", None), ("P3", "D00400300001-00099")])
        self.assertEqual(body["lists"][2]["error"], f"position “SC2” of {PART} is empty — link the sub-assembly there first.")
        # the memo: the item's sub-components and each type once
        self.assertEqual(sorted(c.args[0] for c in api.get_subcomponents.call_args_list), [f"{self.SC}-00001", PART])
        self.assertEqual(sorted(c.args[0] for c in api.get_component_type.call_args_list), [self.SC, PTID])

    def test_into_with_the_position_empty_is_an_error_and_the_submit_snapshots_the_sub_assembly(self):
        api = self._into_api(occupied=False)
        m1, m2 = _mocked(api)
        with m1, m2:
            body = json.loads(self.client.get(f"/hw/dev/checklist-map/{PART}/?into=SC1").content)
        self.assertEqual(body["positions"], [])
        self.assertEqual(body["error"], f"position “SC1” of {PART} is empty — link the sub-assembly there first.")
        with m1, m2:
            resp = self.client.post(PAGE, {"f0-1": "pass"})
        api.post_test.assert_not_called()
        api = self._into_api()
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(PAGE, {"f0-1": "pass"})
        data = api.post_test.call_args.args[1]["test_data"]["DATA"]
        self.assertEqual(data["S"], {"Done": True, "Boards": {"P3": "D00400300001-00099"}})

    def test_submit_stores_the_positions_as_the_value(self):
        api = _api(schema=self.SCHEMA, test_types=("ES", "SC"))
        api.get_subcomponents.return_value = {"data": [
            {"functional_position": "LAr 1", "part_id": "Z00100300042-00593"},
            {"functional_position": "LAr 2", "part_id": None},
            {"functional_position": "LAr 3", "part_id": "Z00100300042-00596"}]}
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(PAGE, {"f0-1": "pass"})
        data = api.post_test.call_args.args[1]["test_data"]["DATA"]
        self.assertEqual(data["S"], {"Done": True, "Sensors": {"LAr 1": "Z00100300042-00593", "LAr 3": "Z00100300042-00596"}})
        rows = list(checklistforms.export_rows(checklistforms.normalize(self.SCHEMA, "SC"), api.post_test.call_args.args[1]["test_data"]))
        self.assertIn(("S", "Sensors · LAr 1", "Z00100300042-00593"), rows)
        self.assertIn(("S", "Sensors · LAr 3", "Z00100300042-00596"), rows)


class ChecklistLinkTest(TestCase):
    """#118 (HVS): a static field can jump to another checklist — this
    item's by name, or another type's PID chooser."""

    def _norm(self, **extra):
        return checklistforms.normalize(
            {"name": "t", "test_type_name": "T", "sections": [
                {"title": "S", "fields": [{"type": "static", **extra}]}]}, "t")

    def test_normalize_keeps_the_link_and_validates_the_type(self):
        f = self._norm(checklist="Frame Dimensional")["sections"][0]["fields"][0]
        self.assertEqual(f["checklist"], "Frame Dimensional")
        self.assertEqual(f["checklist_type"], "")
        f = self._norm(checklist="Frame", part_type_id="d00300100002"
                       )["sections"][0]["fields"][0]
        self.assertEqual(f["checklist_type"], "D00300100002")
        f = self._norm(checklist="Frame", part_type_id="junk"
                       )["sections"][0]["fields"][0]
        self.assertEqual(f["checklist_type"], "")   # malformed → item link

    def test_thumb_false_makes_the_label_the_link(self):
        # #122: no inline picture; the label opens the figure in the lightbox
        f = self._norm(image_id="pdf-1", thumb=False)["sections"][0]["fields"][0]
        self.assertIs(f["thumb"], False)
        self.assertNotIn("thumb", self._norm(note="n", thumb=False)   # no figure → moot
                         ["sections"][0]["fields"][0])
        html = self._render({"type": "static", "label": "DFD-20-A402",
                             "image_id": "pdf-1", "thumb": False})
        self.assertIn('class="cl-static-link" data-lightbox href="/hw/dev/shipment-image/pdf-1/"', html)
        self.assertIn("DFD-20-A402</a>", html)
        self.assertNotIn('<img class="cl-static-img"', html)

    def test_checklist_alone_keeps_the_static_field(self):
        self.assertEqual(
            len(self._norm(checklist="Frame")["sections"][0]["fields"]), 1)
        self.assertEqual(self._norm()["sections"][0]["fields"], [])   # an empty static is still dropped (its titled section stays, #192)

    def _render(self, field):
        user = get_user_model().objects.create_user("n", "n@n.io", "pw")
        self.client.force_login(user)
        schema = dict(SCHEMA)
        schema["sections"] = [{"title": "S", "fields": [field]}]
        m1, m2 = _mocked(_api(schema=schema))
        with m1, m2:
            return self.client.get(PAGE).content.decode()

    def test_fill_page_links_to_this_items_checklist(self):
        html = self._render({"type": "static", "checklist": "Frame Dim"})
        self.assertIn(f"/hw/dev/part/{PART}/checklist/Frame%20Dim/", html)

    def test_with_a_type_id_links_to_that_types_chooser(self):
        html = self._render({"type": "static", "checklist": "Frame Dim",
                             "part_type_id": "D00300100002"})
        self.assertIn("/hw/dev/checklist/D00300100002/Frame%20Dim/", html)


class PlotFieldTest(TestCase):
    """#160 (Anselmo): a Plots page view of the sub-components entered in
    the form — PIDs / serial numbers of the URL's type, collected from the
    named sections, handed to the embedded page in its hash."""

    URL = ("https://x/hw/dev/plot/D00400300001/#%7B%22src%22%3A%22417%22%2C%22series%22%3A"
           "%5B%7B%22item%22%3A%22D00400300001-06080%22%7D%5D%2C%22sp%22%3A%22abc%22%7D")

    def _norm(self, **f):
        secs = checklistforms.normalize(
            {"name": "t", "test_type_name": "T", "sections": [
                {"title": "S", "fields": [{"type": "plot", **f}]}]}, "t")["sections"]
        return secs[0]["fields"] if secs else []      # an emptied section is dropped too

    def test_normalize_takes_type_and_state_off_the_url(self):
        f = self._norm(plot=self.URL, label="Vbd", sections=["SiPM boards up", " SiPM boards down "],
                       fields="SiPM, ", sn=r"HPK\d{5,6}")[0]
        self.assertEqual(f["plot_type"], "D00400300001")
        self.assertEqual(f["fields"], ["SiPM"])
        self.assertTrue(f["plot_hash"].startswith("%7B%22src%22"))
        self.assertEqual(f["sections"], ["SiPM boards up", "SiPM boards down"])
        self.assertEqual(f["sn"], r"HPK\d{5,6}")
        # a comma-separated string works too; a bad regex is dropped; the label is optional
        f = self._norm(plot="/hw/dev/plot/d00400300001/", sections="A, B", sn="HPK(")[0]
        self.assertEqual((f["plot_type"], f["plot_hash"], f["sections"], f["fields"], f["label"]),
                         ("D00400300001", "", ["A", "B"], [], ""))
        self.assertNotIn("sn", f)

    def test_normalize_drops_a_field_without_a_plots_url(self):
        self.assertEqual(self._norm(label="Vbd"), [])
        self.assertEqual(self._norm(label="Vbd", plot="https://x/hw/dev/part/D00400300001-00001/"), [])

    def test_display_only(self):
        schema = checklistforms.normalize(
            {"name": "t", "test_type_name": "T", "sections": [
                {"title": "S", "fields": [{"type": "plot", "plot": self.URL},
                                          {"type": "text", "label": "Note"}]}]}, "t")
        key = schema["sections"][0]["fields"][1]["key"]
        self.assertEqual(checklistforms.parse(schema, {key: "n"}), {"S": {"Note": "n"}})
        self.assertEqual([r[1] for r in checklistforms.export_rows(schema, {"DATA": {"S": {"Note": "n"}}})],
                         ["Note"])
        checklistforms.bind(schema, None)   # no value slot to fill

    def test_fill_page_embeds_the_frame_with_the_collector(self):
        user = get_user_model().objects.create_user("pl", "pl@p.io", "pw")
        self.client.force_login(user)
        schema = dict(SCHEMA)
        schema["sections"] = [
            {"title": "SiPM boards up", "fields": [{"type": "table", "label": "Boards", "columns": ["1", "2"]}]},
            {"title": "Plots", "fields": [{"type": "plot", "label": "Vbd", "plot": self.URL,
                                           "sections": ["SiPM boards up"], "fields": ["Boards"], "sn": r"HPK\d{5,6}"}]}]
        m1, m2 = _mocked(_api(schema=schema))
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn('<div class="es-card cl-sec" data-title="SiPM boards up"', html)
        self.assertIn('<div class="cl-plot-box cl-need-net" data-plot="/hw/dev/plot/D00400300001/" '
                      'data-hash="%7B%22src%22', html)
        self.assertIn('data-type="D00400300001" data-sn="HPK\\d{5,6}"', html)
        self.assertIn('-secs" type="application/json">["SiPM boards up"]</script>', html)
        self.assertIn('-flds" type="application/json">["Boards"]</script>', html)
        self.assertIn('<div class="cl-field cl-table" data-key="f0-0" data-label="Boards"', html)
        self.assertIn("Enter PIDs or serial numbers of D00400300001 in Boards to see the plot.", html)
        self.assertNotIn("</script>-secs", html)
        self.assertIn('<iframe class="cl-plot-frame" hidden title="Vbd"></iframe>', html)
        # Anselmo 2026-09-22: the frame's display rule must not beat its hidden attribute — a removed PID stayed plotted
        self.assertIn(".cl-plot-frame[hidden], .cl-plot-open[hidden] { display: none; }", html)
        # the link is THIS server's Plots page (the URL was copied on twister, the test runs on localhost — Chao)
        self.assertIn('class="cl-plot-open" href="' + self.URL.replace("https://x", "").replace("&", "&amp;") + '"', html)
        self.assertNotIn('href="https://x/', html)
        # the collector: the frame's URL hash carries the entries, `sp` (a saved-plot id) is dropped
        self.assertIn('cfg.ids = ids; delete cfg.sp;', html)
        self.assertIn('var src = base + "?embed=1" + hash;', html)
        self.assertIn('window.clPlots = function ()', html)

    def test_reference_plot_is_the_page_as_pasted(self):
        # Hajime: a distribution over a PID range to compare with — nothing collected
        f = self._norm(plot=self.URL, label="Vbd of all boards", reference=True)[0]
        self.assertIs(f["reference"], True)
        self.assertNotIn("reference", self._norm(plot=self.URL, reference=False)[0])
        self.assertNotIn("reference", self._norm(plot=self.URL)[0])
        user = get_user_model().objects.create_user("pr", "pr@p.io", "pw")
        self.client.force_login(user)
        schema = dict(SCHEMA)
        schema["sections"] = [{"title": "Plots", "fields": [
            {"type": "plot", "label": "Vbd", "plot": self.URL, "reference": True}]}]
        m1, m2 = _mocked(_api(schema=schema))
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn('data-type="D00400300001" data-ref="1">', html)
        # the frame loads at once with the pasted state, the hint is absent, the link shows
        self.assertIn('<iframe class="cl-plot-frame" src="/hw/dev/plot/D00400300001/?embed=1#%7B%22src%22', html)
        self.assertNotIn("to see the plot.", html)
        self.assertIn('<a class="cl-plot-open" href="' + self.URL.replace("https://x", "").replace("&", "&amp;") + '" target="_blank" rel="noopener">Open in Plots', html)
        self.assertIn('if (p.hasAttribute("data-ref")) return;', html)


    def test_a_section_or_field_the_form_lacks_is_named_under_the_empty_box(self):
        # Anselmo 2026-09-21: a misspelt section title left the plot empty
        # without a word — the collector now says which name the form lacks
        # (it never guesses another section: Anselmo called that dangerous)
        schema = {"name": "PDS", "test_type_name": "PDS", "sections": [
            {"title": "SiPMs boards and WLS bar", "fields": [{"type": "table", "label": "Boards", "link": True, "type_id": "D00400300001", "columns": ["1"]}]},
            {"title": "Plots", "fields": [{"type": "plot", "label": "Vbd", "plot": self.URL, "sections": ["SiPM boards"], "fields": ["Boards"]}]}]}
        api = _api(schema=schema, test_types=("ES", "PDS"))
        api.get_component_type.return_value = {"data": {"connectors": {}, "properties": {"specifications": [{"datasheet": {"DATA": {}}}]}}}
        api.get_subcomponents.return_value = {"data": []}
        self.client.force_login(get_user_model().objects.create_user("t", "t@t.io", "pw"))
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn('return "no section named “" + t + "” in this form"', html)
        self.assertIn('p._missing.push("no field named “" + l + "”"', html)
        self.assertIn("check the plot field’s sections and fields.", html)


    def test_fill_page_remembers_folded_sections_on_the_device(self):
        # Chao 2026-09-21: a refresh went back to the schema's collapsed
        # defaults — the fold state is kept in localStorage per checklist type
        api = _api(schema=self.SCHEMA_PLAIN if hasattr(self, "SCHEMA_PLAIN") else {"name": "t", "test_type_name": "T", "sections": [
            {"title": "S", "collapsed": True, "fields": [{"type": "text", "label": "Note"}]}]}, test_types=("ES", "T"))
        self.client.force_login(get_user_model().objects.create_user("t", "t@t.io", "pw"))
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn('var KEY = "cl-fold:dev:" + CL_PID.split("-")[0] + CL_KEY_SUF, saved = {};', html)
        self.assertIn('saved[sec.getAttribute("data-title")] = sec.classList.contains("cl-folded");', html)


class SectionGridTest(TestCase):
    """#120: a section's column grid — col/span/newline per field, placed
    server-side into explicit coordinates."""

    def _norm(self, grid, fields):
        return checklistforms.normalize(
            {"name": "t", "test_type_name": "T", "sections": [
                {"title": "S", "grid": grid, "fields": fields}]}, "t")

    def _g(self, schema):
        return [(f["label"], f["g"]["r"], f["g"]["c"], f["g"]["s"])
                for f in schema["sections"][0]["fields"]]

    def test_auto_flow_wraps_at_the_grid_edge(self):
        s = self._norm(2, [{"type": "text", "label": l} for l in "ABC"])
        self.assertEqual(s["sections"][0]["grid"], 2)
        self.assertEqual(self._g(s), [("A", 1, 1, 1), ("B", 1, 2, 1),
                                      ("C", 2, 1, 1)])

    def test_stacked_cell_in_a_grid(self):
        # #125: a column group is ONE grid item; its leaves keep 3-part keys
        s = self._norm(4, [
            {"type": "textarea", "label": "Step", "span": 2, "align": "top"},
            {"type": "column", "col": 4, "align": "top", "fields": [
                {"type": "static", "note": "A402"}, {"type": "static", "note": "A404"},
                {"type": "check", "label": "OK"}]},
            {"type": "text", "label": "Next"}])
        items = s["sections"][0]["fields"]
        self.assertEqual([i["type"] for i in items], ["textarea", "column", "text"])
        self.assertEqual(items[1]["g"], {"r": 1, "c": 4, "s": 1, "a": "start"})
        self.assertEqual([f["key"] for f in items[1]["fields"]], ["f0-1-0", "f0-1-1", "f0-1-2"])
        self.assertEqual(items[2]["g"], {"r": 2, "c": 1, "s": 1})
        self.assertEqual(checklistforms.parse(s, {"f0-1-2": "pass"}), {"S": {"OK": True}})
        # hints tolerated on the group's first leaf; a 1-field group collapses
        s2 = self._norm(3, [{"type": "column", "fields": [
            {"type": "text", "label": "A", "col": 3}, {"type": "text", "label": "B"}]}])
        self.assertEqual(s2["sections"][0]["fields"][0]["g"]["c"], 3)
        s3 = self._norm(3, [{"type": "column", "fields": [{"type": "text", "label": "A"}]}])
        self.assertEqual(s3["sections"][0]["fields"][0]["type"], "text")

    def test_six_columns_give_unequal_widths(self):
        # #124: Hajime's 3:1:1:1 row; 7 is over the cap → plain flow
        s = self._norm(6, [{"type": "text", "label": "T", "span": 3}] +
                          [{"type": "text", "label": l} for l in "PDC"])
        self.assertEqual(self._g(s), [("T", 1, 1, 3), ("P", 1, 4, 1),
                                      ("D", 1, 5, 1), ("C", 1, 6, 1)])
        self.assertNotIn("grid", self._norm(7, [{"type": "text", "label": "A"}])["sections"][0])

    def test_align_rides_on_the_grid_coordinates(self):
        # #123: top/middle → align-self; bottom (the default) adds nothing
        s = self._norm(2, [{"type": "text", "label": "A", "align": "top"},
                           {"type": "text", "label": "B", "align": "bottom"},
                           {"type": "text", "label": "C", "align": "Middle"}])
        gs = [f["g"].get("a") for f in s["sections"][0]["fields"]]
        self.assertEqual(gs, ["start", None, "center"])
        flow = checklistforms.normalize(
            {"name": "t", "test_type_name": "T", "sections": [
                {"title": "S", "fields": [{"type": "text", "label": "A", "align": "top"}]}]}, "t")
        self.assertNotIn("align", flow["sections"][0]["fields"][0])   # no grid → dropped

    def test_col_span_newline_and_full(self):
        s = self._norm(3, [
            {"type": "text", "label": "A"},
            # Chao's example: two columns starting at column 2
            {"type": "text", "label": "B", "col": 2, "span": 2},
            {"type": "text", "label": "C", "newline": True, "col": 2},
            {"type": "text", "label": "D", "span": "full"},
            {"type": "text", "label": "E", "col": 9, "span": 7}])  # clamped
        self.assertEqual(self._g(s), [
            ("A", 1, 1, 1), ("B", 1, 2, 2),   # fills the line beside A
            ("C", 2, 2, 1),                    # fresh line, column 2 (gap at 1)
            ("D", 3, 1, 3),                    # full width
            ("E", 4, 1, 3)])                   # clamped to the grid

    def test_assembly_field_keeps_its_placement(self):
        # Anselmo 2026-09-22: an assembly field with col 3 / span 2 on a 4-column grid
        # sat in one column — the assembly branch of _norm_field dropped the hints
        s = self._norm(4, [{"type": "text", "label": "A"},
                           {"type": "assembly", "label": "Boards", "into": "SC1", "col": 3, "span": 2}])
        self.assertEqual(self._g(s), [("A", 1, 1, 1), ("Boards", 1, 3, 2)])

    def test_col_already_passed_wraps_to_the_next_line(self):
        s = self._norm(3, [{"type": "text", "label": "A", "col": 2},
                           {"type": "text", "label": "B", "col": 1}])
        self.assertEqual(self._g(s), [("A", 1, 2, 1), ("B", 2, 1, 1)])

    def test_without_grid_the_hints_are_dropped(self):
        s = checklistforms.normalize(
            {"name": "t", "test_type_name": "T", "sections": [
                {"title": "S", "fields": [
                    {"type": "text", "label": "A", "col": 2, "span": 2,
                     "newline": True}]}]}, "t")
        f = s["sections"][0]["fields"][0]
        for k in ("col", "span", "newline", "g"):
            self.assertNotIn(k, f)

    def test_grid_flattens_row_trees_and_parse_still_reaches_leaves(self):
        s = self._norm(2, [{"type": "row", "fields": [
            {"type": "text", "label": "A"}, {"type": "text", "label": "B"}]}])
        self.assertEqual([f["type"] for f in s["sections"][0]["fields"]],
                         ["text", "text"])
        keys = {leaf["label"]: leaf["key"]
                for _, leaf in checklistforms.leaf_fields(s)}
        data = checklistforms.parse(s, {keys["B"]: "x"})
        self.assertEqual(data, {"S": {"B": "x"}})

    def test_form_renders_the_grid_and_areas(self):
        user = get_user_model().objects.create_user("n", "n@n.io", "pw")
        self.client.force_login(user)
        schema = dict(SCHEMA)
        schema["sections"] = [{"title": "S", "grid": 3, "fields": [
            {"type": "text", "label": "A", "align": "top"},
            {"type": "text", "label": "B", "col": 2, "span": 2}]}]
        m1, m2 = _mocked(_api(schema=schema))
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn("repeat(3, minmax(0, 1fr))", html)
        self.assertIn("grid-area: 1 / 2 / auto / span 2;", html)
        self.assertIn("grid-area: 1 / 1 / auto / span 1; align-self: start;", html)

    def test_form_renders_a_stacked_grid_cell(self):
        user = get_user_model().objects.create_user("n", "n@n.io", "pw")
        self.client.force_login(user)
        schema = dict(SCHEMA)
        schema["sections"] = [{"title": "S", "grid": 3, "fields": [
            {"type": "text", "label": "A"},
            {"type": "column", "col": 3, "fields": [
                {"type": "text", "label": "B"}, {"type": "text", "label": "C"}]}]}]
        m1, m2 = _mocked(_api(schema=schema))
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn('<div class="cl-col" style="grid-area: 1 / 3 / auto / span 1;">', html)
        self.assertIn('data-key="f0-1-1"', html)


class StepsRequireAllTest(TestCase):
    """#131: ``require_all`` on a steps field gates Submit to HWDB."""
    SCHEMA = {"name": "S", "test_type_name": "S", "sections": [
        {"title": "Gate", "fields": [{"type": "select", "label": "Mode", "options": ["A", "B"]}]},
        {"title": "Proc", "fields": [{"type": "steps", "label": "Procedure",
                                      "steps": ["Unwrap", "Inspect"], "require_all": True}]},
        {"title": "Only B", "when": {"field": "Mode", "equals": "B"},
         "fields": [{"type": "steps", "label": "Extra", "steps": ["X"], "require_all": True}]}]}

    def test_normalize_keeps_the_flag_and_the_form_marks_boxes_required(self):
        n = checklistforms.normalize(self.SCHEMA, "S")
        f = n["sections"][1]["fields"][0]
        self.assertTrue(f["require_all"])
        user = get_user_model().objects.create_user("r", "r@r.io", "pw")
        self.client.force_login(user)
        m1, m2 = _mocked(_api(schema=self.SCHEMA))
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn('name="f1-0-s0" required data-req>', html)
        self.assertIn("all required", html)
        plain = checklistforms.normalize({**self.SCHEMA, "sections": [{"title": "P", "fields": [
            {"type": "steps", "label": "L", "steps": ["a"]}]}]}, "S")
        self.assertNotIn("require_all", plain["sections"][0]["fields"][0])

    def test_server_side_check_skips_when_hidden_sections(self):
        n = checklistforms.normalize(self.SCHEMA, "S")
        self.assertEqual(checklistforms.unchecked_required(n, {"f0-0": "A", "f1-0-s0": "on"}),
                         ["Procedure"])                       # Inspect unchecked; Extra hidden
        self.assertEqual(checklistforms.unchecked_required(n, {"f0-0": "B", "f1-0-s0": "on", "f1-0-s1": "on"}),
                         ["Extra"])                           # now visible and unchecked
        self.assertEqual(checklistforms.unchecked_required(
            n, {"f0-0": "B", "f1-0-s0": "on", "f1-0-s1": "on", "f2-0-s0": "on"}), [])

    def test_submit_is_refused_until_all_steps_are_checked(self):
        user = get_user_model().objects.create_user("s", "s@s.io", "pw")
        self.client.force_login(user)
        api = _api(schema=self.SCHEMA, test_types=("ES", "S"))
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(PAGE, {"f0-0": "A", "f1-0-s0": "on"}, follow=True)
            api.post_test.assert_not_called()
            self.client.post(PAGE, {"f0-0": "A", "f1-0-s0": "on", "f1-0-s1": "on"})
            api.post_test.assert_called_once()


class DataDrivenWhenTest(TestCase):
    """#132: a section's ``when`` keyed on a scanned item's stored data."""
    SCHEMA = {"name": "S", "test_type_name": "S", "sections": [
        {"title": "Id", "fields": [{"type": "qr", "label": "Plane PID"},
                                   {"type": "link", "label": "Child PID"},
                                   {"type": "select", "label": "Mode", "options": ["A"]}]},
        {"title": "Edge", "when": {"field": "Plane PID", "path": "specifications.DATA.Row", "equals": "Edge"},
         "fields": [{"type": "steps", "label": "Edge steps", "steps": ["E1"], "require_all": True}]},
        {"title": "Bad", "when": {"field": "Mode", "path": "specifications.DATA.Row", "equals": "x"},
         "fields": [{"type": "text", "label": "T"}]},
        {"title": "NoVal", "when": {"field": "Plane PID", "path": "specifications.DATA.Row"},
         "fields": [{"type": "text", "label": "U"}]},
        {"title": "ByChild", "when": {"field": "Child PID", "path": "Warehouse.SKU", "equals": "20305"},
         "fields": [{"type": "text", "label": "V"}]}]}

    def setUp(self):
        self.user = get_user_model().objects.create_user("w", "w@w.io", "pw")
        self.client.force_login(self.user)

    def test_resolve_needs_a_qr_field_a_path_and_a_value(self):
        n = checklistforms.normalize(self.SCHEMA, "S")
        secs = {s["title"]: s for s in n["sections"]}
        self.assertEqual(secs["Edge"]["when"], {"field": "Plane PID", "key": "f0-0",
                                                "path": "specifications.DATA.Row", "equals": "Edge"})
        self.assertEqual(secs["ByChild"]["when"]["key"], "f0-1")   # a link field drives a rule too
        self.assertNotIn("when", secs["Bad"])        # a path on a select → dropped
        self.assertNotIn("when", secs["NoVal"])      # no value → dropped

    def test_form_renders_the_rule_and_a_slot_for_the_resolved_value(self):
        m1, m2 = _mocked(_api(schema=self.SCHEMA))
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn('data-when-key="f0-0" data-when-eq="Edge" data-when-path="specifications.DATA.Row" '
                      'data-when-url="/hw/dev/lookup/PID/"', html)
        self.assertIn('<input type="hidden" name="w1" class="cl-when-val">', html)
        self.assertIn("shown when Plane PID › specifications.DATA.Row = Edge", html)

    def test_lookup_endpoint_walks_the_item_record(self):
        api = _api()
        # real shape: specifications is a history list, newest last
        api.get_component.return_value = {"data": {"specifications": [
            {"DATA": {"Row": "Old"}}, {"DATA": {"Row": "Edge", "Holes": [3, 4]}}]}}
        m1, m2 = _mocked(api)
        with m1, m2:
            self.assertEqual(self.client.get("/hw/dev/lookup/Z00100300005-00001/?path=specifications.DATA.Row").json(),
                             {"value": "Edge"})
            self.assertEqual(self.client.get("/hw/dev/lookup/Z00100300005-00001/?path=specifications.DATA.Holes.1").json(),
                             {"value": "4"})
            self.assertEqual(self.client.get("/hw/dev/lookup/Z00100300005-00001/?path=specifications.DATA.Nope").json(),
                             {"value": None})
            self.assertEqual(self.client.get("/hw/dev/lookup/Z00100300005-00001/?path=specifications.0.DATA.Row").json(),
                             {"value": "Old"})                     # explicit index still works
            for short in ("DATA.Row", "Row"):                      # shorthands into Item Specs
                self.assertEqual(self.client.get(f"/hw/dev/lookup/Z00100300005-00001/?path={short}").json(),
                                 {"value": "Edge"})
        api.get_component.assert_called_with("Z00100300005-00001")

    def test_lookup_finds_a_key_inside_a_list_of_one_key_entries(self):
        """Hajime 2026-09-05: D00599800007-00084's Warehouse block is
        ``[{"Receipt Date": ..}, {"Customer": ..}, {"SKU": ..}, ..]`` — the
        iPad's ordered key/value list — so the key must be searched for, not
        read off the last entry."""
        api = _api()
        api.get_component.return_value = {"data": {"specifications": [{"DATA": {
            "Warehouse": [{"Receipt Date": "2025-12-18"}, {"SKU": "20305.POO.ACC.XXX"},
                          {"On Hand Primary": 3}]}}]}}
        m1, m2 = _mocked(api)
        with m1, m2:
            for path in ("DATA.Warehouse.SKU", "Warehouse.SKU"):
                self.assertEqual(self.client.get(f"/hw/dev/lookup/D00599800007-00084/?path={path}").json(),
                                 {"value": "20305.POO.ACC.XXX"})
            self.assertEqual(self.client.get("/hw/dev/lookup/D00599800007-00084/?path=Warehouse.Nope").json(),
                             {"value": None})

    def test_server_side_require_all_reads_the_posted_resolution(self):
        n = checklistforms.normalize(self.SCHEMA, "S")
        self.assertEqual(checklistforms.unchecked_required(n, {"w1": "Middle"}), [])      # hidden
        self.assertEqual(checklistforms.unchecked_required(n, {"w1": "Edge"}), ["Edge steps"])
        self.assertEqual(checklistforms.unchecked_required(n, {"w1": "Edge", "f1-0-s0": "on"}), [])

    def test_editor_ships_the_path_picker(self):
        m1, m2 = _mocked(_api())
        with m1, m2:
            html = self.client.get(CONFIG_PAGE).content.decode()
        self.assertIn('class="fs-whenp"', html)
        self.assertIn('class="fs-wheneqt"', html)


class LegacyTableGoldenTest(TestCase):
    """#119 back-compat contract: a table WITHOUT rows normalizes, parses,
    binds and renders exactly as before rows existed (snapshot taken on
    2026-09-03, before the change)."""

    CFG = {**SCHEMA, "sections": [SCHEMA["sections"][0], {
        "title": "Measurements", "fields": [
            {"type": "table", "label": "Thickness", "units": "mm", "nominal": 1.6,
             "tol": 0.1, "color": "yellow",
             "columns": ["P1", {"label": "Expected", "text": "1.6"},
                         {"label": "Diff", "formula": "C1 - C2", "min": -0.1, "max": 0.1}]}]},
        SCHEMA["sections"][2]]}
    NORM = {"col_tol": {"Diff": {"max": 0.1, "min": -0.1, "range": "-0.1 – 0.1"}},
            "color": "#fff2cc", "columns": ["P1", "Expected", "Diff"],
            "formulas": {"Diff": "C1 - C2"}, "grid": True, "key": "f1-0", "label": "Thickness",
            "max": 1.7, "min": 1.5, "nominal": 1.6, "range": "1.5 – 1.7", "texts": {"Expected": "1.6"},
            "to_spec": False, "type": "table", "units": "mm"}
    BIND = [{"column": "P1", "formula": "", "max": 1.7, "min": 1.5, "nominal": 1.6, "name": "f1-0-c0",
             "range": "", "text": "", "value": "1.7", "color": "", "min_open": False, "max_open": False},
            {"column": "Expected", "formula": "", "max": None, "min": None, "nominal": None,
             "name": "f1-0-c1", "range": "", "text": "1.6", "value": "1.6", "color": "", "min_open": False, "max_open": False},
            {"column": "Diff", "formula": "C1 - C2", "max": 0.1, "min": -0.1, "nominal": None,
             "name": "f1-0-c2", "range": "-0.1 – 0.1", "text": "", "value": "0.1", "color": "", "min_open": False, "max_open": False}]
    HTML = ('<table class="cl-table cl-gridlines cl-tint" style="--cl-tint: #fff2cc;"> <thead><tr>'
            '<th title="">P1</th><th title="">Expected</th>'
            '<th title="= C1 - C2 · allowed -0.1 – 0.1">Diff <span aria-hidden="true">&fnof;</span> '
            '<span class="cl-hint">-0.1 – 0.1</span></th></tr></thead> <tbody><tr>'
            '<td><input name="f1-0-c0" value="1.7" inputmode="decimal" autocomplete="off" data-ci="0" '
            'placeholder="1.6" data-min="1.5" data-max="1.7"></td>'
            '<td class="cl-const"><span data-ci="1" data-const>1.6</span></td>'
            '<td><input name="f1-0-c2" value="0.1" inputmode="decimal" autocomplete="off" data-ci="2" '
            'readonly tabindex="-1" data-formula="C1 - C2" title="= C1 - C2" data-min="-0.1" data-max="0.1">'
            '</td></tr></tbody> </table>')

    def test_legacy_table_is_byte_for_byte_stable(self):
        import re
        from django.template.loader import render_to_string
        s = checklistforms.normalize(self.CFG, NAME)
        self.assertEqual(s["sections"][1]["fields"][0], self.NORM)
        data = checklistforms.parse(s, {"f1-0-c0": "1.7"})
        self.assertEqual(data["Measurements"], {"Thickness": {"Diff": 0.1, "Expected": 1.6, "P1": 1.7}})
        b = checklistforms.bind(s, {"DATA": {"Measurements": {"Thickness": {"P1": 1.7, "Expected": 1.6, "Diff": 0.1}}}})
        f = b["sections"][1]["fields"][0]
        self.assertEqual(f["cells"], self.BIND)
        self.assertNotIn("trows", f)
        html = render_to_string("explore/_checklist_field.html", {"f": f})
        html = re.sub(r"\s+", " ", re.search(r"<table.*?</table>", html, re.S).group(0))
        self.assertEqual(html.replace(" >", ">"), self.HTML)


class MultiRowTableTest(TestCase):
    """#119: named rows with per-row constants and tints."""

    TABLE = {"type": "table", "label": "Dims", "units": "in",
             "columns": ["Expected", "Measured",
                         {"label": "Diff", "formula": "C2 - C1", "tol": 0.1, "nominal": 0}],
             "color": "gray",
             "rows": [{"label": "Length", "texts": {"Expected": "3.1"}, "color": "yellow"},
                      {"label": "Hole 1", "texts": {"Expected": "0.425", "Junk": "x"}},
                      {"label": "Hole 1"},          # duplicate → dropped
                      "Hole 3",                     # bare label
                      {"texts": {"Expected": "1"}}  # no label → dropped
                      ]}

    def _schema(self):
        return checklistforms.normalize(
            {**SCHEMA, "sections": [{"title": "S", "fields": [self.TABLE]}]}, NAME)

    def test_normalize_rows(self):
        f = self._schema()["sections"][0]["fields"][0]
        self.assertEqual(f["rows"], [
            {"label": "Length", "texts": {"Expected": "3.1"}, "color": "#fff2cc"},
            {"label": "Hole 1", "texts": {"Expected": "0.425"}},
            {"label": "Hole 3"}])

    def test_bind_rows_override_texts_and_tint(self):
        s = self._schema()
        b = checklistforms.bind(s, {"DATA": {"S": {"Dims": {
            "Length": {"Measured": 3.2, "Diff": 0.1},
            "Hole 3": {"Measured": 2}}}}})
        f = b["sections"][0]["fields"][0]
        rows = f["trows"]
        self.assertEqual([r["label"] for r in rows], ["Length", "Hole 1", "Hole 3"])
        self.assertEqual([r["color"] for r in rows], ["#fff2cc", "#efefef", "#efefef"])
        self.assertEqual(rows[0]["cells"][0]["value"], "3.1")      # row constant
        self.assertEqual(rows[0]["cells"][0]["name"], "f0-0-r0-c0")
        self.assertEqual(rows[0]["cells"][1]["value"], "3.2")
        self.assertEqual(rows[2]["cells"][0]["value"], "")         # no constant on Hole 3
        self.assertEqual(rows[2]["cells"][1]["value"], "2")
        # a legacy FLAT record under a rows table pre-fills nothing, no crash
        b2 = checklistforms.bind(s, {"DATA": {"S": {"Dims": {"Measured": 3.2}}}})
        self.assertEqual(b2["sections"][0]["fields"][0]["trows"][0]["cells"][1]["value"], "")

    def test_parse_rows_per_row_formulas_and_omissions(self):
        s = self._schema()
        data = checklistforms.parse(s, {"f0-0-r0-c1": "3.2", "f0-0-r2-c1": "2.5"})
        self.assertEqual(data["S"]["Dims"], {
            "Length": {"Expected": 3.1, "Measured": 3.2, "Diff": 0.1},
            "Hole 3": {"Measured": 2.5}})            # no constant → no Diff
        self.assertEqual(checklistforms.parse(s, {}), {})   # untouched → omitted

    def test_rows_own_formulas(self):
        # Hajime 2026-10-13 (Minnesota): a Total row adds the rows above,
        # a column formula may read another row
        tbl = {"type": "table", "label": "T",
               "columns": ["Expected", "Measured", {"label": "Diff", "formula": "C2 - R1C2"}],
               "rows": [{"label": "Ref"}, {"label": "A"},
                        {"label": "Total", "formulas": {"Measured": "R1C2 + R2C2", "Diff": "atan(1)*4/pi",
                                                        "Expected": "C2", "Nope": "C1"},
                         "texts": {"Expected": "x"}},
                        {"label": "Bad", "formulas": {"Measured": "os.x"}}]}
        s = checklistforms.normalize(
            {**SCHEMA, "sections": [{"title": "S", "fields": [tbl]}]}, NAME)
        f = s["sections"][0]["fields"][0]
        self.assertNotIn("formulas", f["rows"][0])
        self.assertEqual(f["rows"][2]["formulas"], {"Measured": "R1C2 + R2C2", "Diff": "atan(1)*4/pi"})   # text beats, unknown column dropped
        self.assertNotIn("formulas", f["rows"][3])                         # unknown name dropped
        b = checklistforms.bind(s, None)
        tr = b["sections"][0]["fields"][0]["trows"]
        self.assertEqual(tr[1]["cells"][1]["formula"], "")
        self.assertEqual(tr[2]["cells"][1]["formula"], "R1C2 + R2C2")        # the row's own
        self.assertEqual(tr[2]["cells"][2]["formula"], "atan(1)*4/pi")       # beats the column's
        self.assertEqual(tr[2]["cells"][0]["text"], "x")
        key = f["key"]
        data = checklistforms.parse(s, {f"{key}-r0-c1": "2", f"{key}-r1-c1": "3.5", f"{key}-r2-c1": "999"})
        self.assertEqual(data["S"]["T"], {
            "Ref": {"Measured": 2, "Diff": 0.0},
            "A": {"Measured": 3.5, "Diff": 1.5},
            "Total": {"Expected": "x", "Measured": 5.5, "Diff": 1.0}})   # kept: its cross-row formula computed
        # nothing typed anywhere → the Total's formulas don't resolve → nothing stored
        self.assertEqual(checklistforms.parse(s, {}), {})
        # only the Ref row typed → Total's R2C2 is empty → Total left out
        data = checklistforms.parse(s, {f"{key}-r0-c1": "2"})
        self.assertEqual(set(data["S"]["T"]), {"Ref"})

    def test_whole_row_formula(self):
        # Chao 2026-10-13: "R3 = R1 + R2" — one formula for the row, every column
        tbl = {"type": "table", "label": "T",
               "columns": ["Expected", "Measured", {"label": "Diff", "formula": "C2 - C1"},
                           {"label": "OK", "check": True}, {"label": "When", "date": True}],
               "rows": [{"label": "A"}, {"label": "B"},
                        {"label": "Sum", "formula": "R1 + R2", "texts": {"Expected": "n/a"},
                         "formulas": {"Diff": "abs(R1C3)"}},
                        {"label": "Net", "formula": "R1 - R2 + R1C2"},
                        {"label": "Bad", "formula": "R1 + C"}]}
        s = checklistforms.normalize(
            {**SCHEMA, "sections": [{"title": "S", "fields": [tbl]}]}, NAME)
        f = s["sections"][0]["fields"][0]
        self.assertEqual(f["rows"][2]["formula"], "R1 + R2")
        self.assertEqual(f["rows"][3]["formula"], "R1 - R2 + R1C2")
        self.assertNotIn("formula", f["rows"][4])                           # bad token dropped
        self.assertEqual(checklistforms._row_formulas(f, f["rows"][2]), {
            "Measured": "R1C2 + R2C2", "Diff": "abs(R1C3)"})                 # text beats, cell formula beats, check/date skipped
        self.assertEqual(checklistforms._row_formulas(f, f["rows"][0]), {"Diff": "C2 - C1"})
        b = checklistforms.bind(s, None)
        tr = b["sections"][0]["fields"][0]["trows"]
        self.assertEqual(tr[2]["cells"][1]["formula"], "R1C2 + R2C2")
        self.assertEqual(tr[3]["cells"][0]["formula"], "R1C1 - R2C1 + R1C2")
        key = f["key"]
        data = checklistforms.parse(s, {f"{key}-r0-c0": "1", f"{key}-r0-c1": "3",
                                        f"{key}-r1-c0": "2", f"{key}-r1-c1": "5"})
        self.assertEqual(data["S"]["T"], {
            "A": {"Expected": 1, "Measured": 3, "Diff": 2.0},
            "B": {"Expected": 2, "Measured": 5, "Diff": 3.0},
            "Sum": {"Expected": "n/a", "Measured": 8.0, "Diff": 2.0},
            "Net": {"Expected": 2.0, "Measured": 1.0, "Diff": 2.0}})
        # only Expected typed: every Sum / Net formula reads an empty
        # Measured cell → nothing computed → those rows aren't kept
        data = checklistforms.parse(s, {f"{key}-r0-c0": "1", f"{key}-r1-c0": "2"})
        self.assertEqual(set(data["S"]["T"]), {"A", "B"})

    def test_form_renders_rows(self):
        user = get_user_model().objects.create_user("n", "n@n.io", "pw")
        self.client.force_login(user)
        schema = {**SCHEMA, "sections": [{"title": "S", "fields": [self.TABLE]}]}
        m1, m2 = _mocked(_api(schema=schema))
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn('<th scope="row" class="cl-rowlab">Length</th>', html)
        self.assertIn('<tr class="cl-tint" style="--cl-tint: #fff2cc;">', html)
        self.assertIn('name="f0-0-r1-c1"', html)
        self.assertNotIn('<table class="cl-table cl-tint"', html)   # tint is per row now

    def test_row_ranges_beat_the_column_range(self):
        # Hajime (2026-09-03): ±0.1 on Length, ±0.01 on the holes
        tbl = {"type": "table", "label": "T", "nominal": 0, "tol": 1,
               "columns": ["Expected", "Measured",
                           {"label": "Diff", "formula": "C2 - C1", "min": -0.1, "max": 0.1}],
               "rows": [{"label": "Length"},
                        {"label": "Hole 1", "ranges": {"Diff": {"nominal": 0, "tol": 0.01},
                                                       "Measured": {"min": 0.4},
                                                       "Nope": {"tol": 1}, "Expected": "x"}}]}
        s = checklistforms.normalize(
            {**SCHEMA, "sections": [{"title": "S", "fields": [tbl]}]}, NAME)
        rows = s["sections"][0]["fields"][0]["rows"]
        self.assertNotIn("ranges", rows[0])
        self.assertEqual(rows[1]["ranges"], {
            "Diff": {"min": -0.01, "max": 0.01, "range": "-0.01 – 0.01", "nominal": 0.0},
            "Measured": {"min": 0.4, "max": None, "range": "≥ 0.4"}})
        b = checklistforms.bind(s, None)
        tr = b["sections"][0]["fields"][0]["trows"]
        self.assertEqual((tr[0]["cells"][2]["min"], tr[0]["cells"][2]["max"]), (-0.1, 0.1))   # column's
        self.assertEqual((tr[1]["cells"][2]["min"], tr[1]["cells"][2]["max"]), (-0.01, 0.01))  # row's
        self.assertEqual((tr[1]["cells"][1]["min"], tr[1]["cells"][1]["max"]), (0.4, None))
        self.assertEqual((tr[0]["cells"][1]["min"], tr[0]["cells"][1]["max"]), (-1.0, 1.0))    # table's

    def test_check_column(self):
        # #116: a pass/fail column — tri-state cells, bools in the record
        tbl = {"type": "table", "label": "T",
               "columns": ["Measured", {"label": "OK", "check": True, "formula": "C1"}],
               "rows": [{"label": "A", "texts": {"OK": "x"}}, {"label": "B"}]}
        s = checklistforms.normalize(
            {**SCHEMA, "sections": [{"title": "S", "fields": [tbl]}]}, NAME)
        f = s["sections"][0]["fields"][0]
        self.assertEqual(f["checks"], ["OK"])
        self.assertNotIn("formulas", f)                   # check beats formula
        self.assertNotIn("texts", f["rows"][0])           # no constant on a check
        data = checklistforms.parse(s, {"f0-0-r0-c1": "pass", "f0-0-r1-c0": "2",
                                        "f0-0-r1-c1": "fail"})
        self.assertEqual(data["S"]["T"], {"A": {"OK": True}, "B": {"Measured": 2.0, "OK": False}})
        b = checklistforms.bind(s, {"DATA": data})
        cells = b["sections"][0]["fields"][0]["trows"][1]["cells"]
        self.assertEqual((cells[1]["check"], cells[1]["value"]), (True, "fail"))
        user = get_user_model().objects.create_user("n", "n@n.io", "pw")
        self.client.force_login(user)
        m1, m2 = _mocked(_api(schema={**SCHEMA, "sections": [{"title": "S", "fields": [tbl]}]}))
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn('<input type="radio" name="f0-0-r0-c1" value="pass">', html)
        self.assertIn("cl-tri cl-tri-sm", html)

    def test_editor_ships_the_rows_dialog(self):
        user = get_user_model().objects.create_user("e", "e@e.io", "pw")
        self.client.force_login(user)
        m1, m2 = _mocked(_api())
        with m1, m2:
            html = self.client.get(CONFIG_PAGE).content.decode()
        self.assertIn('id="clc-tbl"', html)
        self.assertIn('class="ff-rows"', html)
        self.assertIn('id="clc-lay"', html)          # #125 layout dialog
        self.assertIn('class="ec-del fs-layout"', html)


class ChecklistBookmarkTest(TestCase):
    """#111: bookmark a checklist → quick link under My checklists on the
    profile page, grouped by System › Subsystem."""

    URL = "/hw/dev/checklist-bookmark/"

    def setUp(self):
        self.user = get_user_model().objects.create_user("n", "n@n.io", "pw")
        self.client.force_login(self.user)

    def test_toggle_creates_then_removes(self):
        from explore.models import ChecklistBookmark
        self.client.post(self.URL, {"part_type_id": PTID, "name": NAME})
        row = ChecklistBookmark.objects.get(instance="dev", username="n")
        self.assertEqual((row.part_type_id, row.name), (PTID, NAME))
        self.client.post(self.URL, {"part_type_id": PTID, "name": NAME})
        self.assertFalse(ChecklistBookmark.objects.exists())

    def test_missing_fields_are_refused(self):
        self.assertEqual(
            self.client.post(self.URL, {"part_type_id": PTID}).status_code, 400)

    def test_chooser_shows_the_toggle_state(self):
        from explore.models import ChecklistBookmark
        page = f"/hw/dev/checklist/{PTID}/{NAME}/"
        m1, m2 = _mocked(_api())
        with m1, m2:
            html = self.client.get(page).content.decode()
            self.assertIn("&#9734; Bookmark", html)            # ☆ off
            ChecklistBookmark.objects.create(
                instance="dev", username="n", part_type_id=PTID, name=NAME)
            html = self.client.get(page).content.decode()
        self.assertIn("&#9733; Bookmarked", html)              # ★ on

    def test_profile_lists_bookmarks_grouped_by_system(self):
        from explore.models import ChecklistBookmark, HierarchyNode
        from explore.tests.test_profile import _api as profile_api
        from explore.tests.test_profile import _mocked as profile_mocked
        HierarchyNode.objects.create(
            instance="dev", level=HierarchyNode.LEVEL_TYPE, project="Z",
            system_id=10, system_name="Photon Detector",
            subsystem_id=1, subsystem_name="PCB",
            name="Segments", part_type_id=PTID)
        ChecklistBookmark.objects.create(     # actor "n" == the Django user
            instance="dev", username="n", part_type_id=PTID, name=NAME)
        ChecklistBookmark.objects.create(     # someone else's — not listed
            instance="dev", username="other", part_type_id=PTID, name="X")
        m1, m2 = profile_mocked(profile_api())
        with m1, m2:
            html = self.client.get("/hw/dev/profile/").content.decode()
        self.assertIn("My checklists", html)
        self.assertIn("Photon Detector › PCB", html)
        self.assertIn(f"/hw/dev/checklist/{PTID}/{NAME}/", html)
        self.assertNotIn(">X<", html)


class PidPickTest(TestCase):
    """#134 (Hajime): a Pick button beside PID inputs whose type is known lists
    the type's mirrored items (four linkable statuses by default) and fills
    the input on click."""
    T = "D05700300001"

    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("p", "p@p.io", "pw"))
        mk = HwdbComponentEvent.objects.create
        mk(instance="dev", part_type_id=self.T, part_id=f"{self.T}-00001", status="In Fabrication",
           status_id=100, serial_number="SN-A", institution="BNL", qaqc_uploaded=True)
        mk(instance="dev", part_type_id=self.T, part_id=f"{self.T}-00002", status="All passed",
           status_id=120, parent_part_id="Z00100300041-00150")           # already inside an item
        mk(instance="dev", part_type_id=self.T, part_id=f"{self.T}-00003", status="Rejected",
           status_id=150)                                                # not linkable
        mk(instance="dev", part_type_id=self.T, part_id=f"{self.T}-00004", status="All passed",
           status_id=120, enabled=False)                                 # not approved
        mk(instance="dev", part_type_id="D08100100003", part_id="D08100100003-00001",
           status="All passed", status_id=120)                           # another type
        mk(instance="prod", part_type_id=self.T, part_id=f"{self.T}-00009",
           status="All passed", status_id=120)                           # other instance

    def _pids(self, qs=""):
        d = self.client.get(f"/hw/dev/pid-list/{self.T}/{qs}").json()
        return [r["part_id"] for r in d["rows"]], d

    def test_default_lists_linkable_items_of_the_type(self):
        pids, d = self._pids()
        self.assertEqual(pids, [f"{self.T}-00001", f"{self.T}-00002"])
        self.assertEqual(d["total"], 2)
        self.assertEqual(d["rows"][0], {"part_id": f"{self.T}-00001", "part_type_id": self.T, "status": "In Fabrication",
                                        "linkable": True, "qc_up": True, "qc_cert": False,
                                        "institution": "BNL"})

    def test_free_hides_items_with_a_parent(self):
        pids, _ = self._pids("?free=1")
        self.assertEqual(pids, [f"{self.T}-00001"])

    def test_show_all_adds_display_only_rows(self):
        pids, d = self._pids("?all=1")
        self.assertEqual(pids, [f"{self.T}-00001", f"{self.T}-00002", f"{self.T}-00003"])
        self.assertFalse(d["rows"][2]["linkable"])

    def test_search_narrows_by_pid_or_serial(self):
        self.assertEqual(self._pids("?q=00002")[0], [f"{self.T}-00002"])
        self.assertEqual(self._pids("?q=sn-a")[0], [f"{self.T}-00001"])
        self.assertEqual(self._pids("?q=zzz")[0], [])

    def test_fill_page_shows_pick_only_where_the_type_is_known(self):
        schema = {"name": "P", "test_type_name": "P", "sections": [{"title": "S", "fields": [
            {"type": "qr", "label": "Any"},
            {"type": "qr", "label": "Typed", "type_id": self.T},
            {"type": "link", "label": "Child", "type_id": self.T},
            {"type": "imagemap", "label": "Map", "image_id": "img-1", "type_id": self.T,
             "slots": [{"label": "A", "x": 1, "y": 1}]}]}]}
        m1, m2 = _mocked(_api(schema=schema, test_types=("ES", "P")))
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertNotIn('cl-pick" data-target="f0-0"', html)
        self.assertIn('cl-pick" data-target="f0-1" title=', html)                 # plain PID: parented items too
        self.assertIn('cl-pick" data-target="f0-2" data-free="1"', html)          # link: free items only
        self.assertIn('cl-pick" data-target="f0-3-m0" title=', html)           # typed map: the map's type
        self.assertIn('id="cl-pick-modal"', html)

    def test_pages(self):
        with mock.patch("explore.views._PID_LIST_CAP", 1):
            d = self.client.get(f"/hw/dev/pid-list/{self.T}/?page=2").json()
            self.assertEqual(([r["part_id"] for r in d["rows"]], d["page"], d["pages"], d["total"]),
                             ([f"{self.T}-00002"], 2, 2, 2))
            self.assertEqual(self.client.get(f"/hw/dev/pid-list/{self.T}/?page=9").json()["page"], 2)
        self.assertEqual(self._pids("?page=x")[1]["page"], 1)

    def test_several_types_at_once_and_the_parented_count(self):
        d = self.client.get(f"/hw/dev/pid-list/{self.T},D08100100003/?free=1").json()
        self.assertEqual([r["part_id"] for r in d["rows"]], [f"{self.T}-00001", "D08100100003-00001"])
        self.assertEqual(d["rows"][1]["part_type_id"], "D08100100003")
        self.assertEqual(d["parented"], 1)                                        # -00002 sits inside an item
        self.assertEqual(self._pids()[1]["parented"], 0)


class PendingSubmitTest(TestCase):
    """#151 (Hajime, offline request): a submission HWDB could not take is
    kept as a pending draft with a manual Retry; the page also carries the
    browser-autosave key and the clear flag after a successful submit."""

    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("o", "o@o.io", "pw"))

    def test_outage_at_submit_keeps_a_pending_draft_and_retry_submits_it(self):
        api = _api()
        api.post_test.side_effect = requests.ConnectionError("HWDB down")
        m1, m2 = _mocked(api)
        with m1, m2:
            r = self.client.post(PAGE, {"f0-0": "PCB0001", "f1-0-0": "1709.5"}, follow=True)
            html = r.content.decode()
        self.assertIn("HWDB not reachable", html)
        self.assertIn("Retry submit", html)
        self.assertIn('value="PCB0001"', html)              # the failed values prefill the form
        d = ChecklistDraft.objects.get()
        self.assertEqual(d.pending_post["f0-0"], "PCB0001")
        self.assertIn("HWDB down", d.pending_error)
        self.assertIn('<button class="es-btn" form="cl-form">Retry submit</button>', html)
        # HWDB is back: Retry submits the re-filled form
        api.post_test.side_effect = None
        with m1, m2:
            r = self.client.post(PAGE, {"f0-0": "PCB0001", "f1-0-0": "1709.5"})
        self.assertRedirects(r, PAGE + "?clear=1", fetch_redirect_response=False)
        data = api.post_test.call_args.args[1]["test_data"]["DATA"]
        self.assertEqual(data["Identification"]["PCB Batch PID"], "PCB0001")
        self.assertEqual(data["Measurements"]["Dim 1"], 1709.5)
        self.assertFalse(ChecklistDraft.objects.exists())

    def test_a_refusal_is_not_pending(self):
        api = _api()
        api.post_test.side_effect = requests.HTTPError(
            response=mock.Mock(status_code=400, json=lambda: {"data": "bad value"}))
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.post(PAGE, {"f0-0": "PCB0001"}, follow=True).content.decode()
        self.assertIn("HWDB rejected the checklist — bad value", html)
        self.assertNotIn("Retry submit", html)
        self.assertFalse(ChecklistDraft.objects.exists())
        # a 5xx IS an outage
        api.post_test.side_effect = requests.HTTPError(
            response=mock.Mock(status_code=503, json=lambda: {}))
        with m1, m2:
            self.client.post(PAGE, {"f0-0": "PCB0001"})
        self.assertIsNotNone(ChecklistDraft.objects.get().pending_post)

    def test_fnal_unavailable_at_submit_keeps_the_raw_values(self):
        api = _api()
        m2 = mock.patch("explore.views.FnalDbApiClient", return_value=api)
        with mock.patch("explore.views.mint_for", side_effect=FnalUnavailable("vault")), m2:
            r = self.client.post(PAGE, {"f0-0": "PCB0002"})
        self.assertRedirects(r, PAGE, fetch_redirect_response=False)
        d = ChecklistDraft.objects.get()
        self.assertEqual(d.pending_post["f0-0"], "PCB0002")
        api.post_test.assert_not_called()
        m1, m2 = _mocked(api)                                # FNAL back: the values prefill
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn('value="PCB0002"', html)
        self.assertIn("Retry submit", html)
        # a GET while FNAL is down still just bounces to the part page
        with mock.patch("explore.views.mint_for", side_effect=FnalUnavailable("vault")):
            self.assertEqual(self.client.get(PAGE).status_code, 302)

    def test_save_draft_turns_a_pending_draft_back_into_an_ordinary_one(self):
        ChecklistDraft.objects.create(instance="dev", part_id=PART, name=NAME, username="o",
                                      pending_post={"f0-0": "X"}, pending_error="down")
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(PAGE, {"action": "draft", "f0-0": "PCB0003"})
        d = ChecklistDraft.objects.get()
        self.assertIsNone(d.pending_post)
        self.assertEqual(d.data["Identification"]["PCB Batch PID"], "PCB0003")

    def test_page_carries_the_autosave_key_and_the_clear_flag(self):
        m1, m2 = _mocked(_api())
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
            cleared = self.client.get(PAGE + "?clear=1").content.decode()
        # escapejs writes the PID's hyphen as \u002D — the same string once the browser parses it
        self.assertIn(f'var CL_PID = "{PART.replace("-", "\\u002D")}";', html)
        self.assertIn(f'var CL_KEY_PRE = "cl-auto:dev:", CL_KEY_SUF = ":{NAME}:o";', html)
        self.assertIn("var KEY = CL_KEY_PRE + CL_PID + CL_KEY_SUF;", html)   # #157: the blank copy fills CL_PID from the URL
        self.assertIn('id="cl-form">', html)             # no clear flag on a plain visit
        self.assertIn("var STATE_AT = 0,", html)          # nothing on the server yet → any copy restores
        self.assertIn("if (newer) apply(saved.v, saved.n);", html)
        self.assertIn('data-redo>Redo</button>', html)     # an Undo can be undone
        d = ChecklistDraft.objects.create(instance="dev", part_id=PART, name=NAME, username="o", data={})
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn(f"var STATE_AT = {int(d.updated_at.timestamp() * 1000)},", html)
        self.assertIn('id="cl-form" data-cl-clear="1"', cleared)
        with m1, m2:   # a discard also clears the browser copy
            r = self.client.post(PAGE, {"action": "discard_draft"})
        self.assertRedirects(r, PAGE + "?clear=1", fetch_redirect_response=False)


class OfflineTest(TestCase):
    """#152: the service worker script, its registration from the fill page
    only, and the page's offline banner / paused controls."""

    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("f", "f@f.io", "pw"))

    def test_service_worker_script(self):
        r = self.client.get("/hw/dev/sw.js")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r["Content-Type"], "application/javascript")
        self.assertEqual(r["Cache-Control"], "no-cache")
        js = r.content.decode()
        self.assertIn('addEventListener("fetch"', js)
        # #157: fill pages, each checklist's chooser + blank form, the profile — nothing else
        self.assertIn("var FILL = /\\/part\\/([A-Za-z]\\d{11})-(?:\\d{5}|blank\\d*)\\/checklist\\/([^\\/]+)\\/$/;", js)
        self.assertIn("var PAGES = [FILL, /\\/checklist\\/[A-Za-z]\\d{11}\\/[^\\/]+\\/(?:blank\\/)?$/, /\\/profile\\/$/];", js)
        self.assertIn('req.mode === "navigate"', js)
        self.assertIn("cl-offline-v3", js)
        self.assertIn('"/checklist/" + m[1] + "/" + m[2] + "/blank/"', js)   # a never-opened PID → the blank form
        self.assertIn("var copy = res.clone();", js)   # cloned before the body is handed to the page
        # #161: the image proxy is cache-first for good, whatever asked for it, and checked before the navigate branch
        self.assertIn("var IMG = /\\/shipment-image\\/[^\\/]+\\/$/;", js)
        img_at, nav_at = js.index("if (IMG.test(url.pathname))"), js.index('if (req.mode === "navigate")')
        self.assertLess(img_at, nav_at)
        self.assertIn("return hit || fetch(req).then(function (res) {", js)
        self.assertIn("if (res.ok) c.put(url.href, res.clone());", js)
        # our own scripts and styles: the network first and past the HTTP cache, before the cache-first rule for the rest
        own_at, rest_at = js.index('url.origin === self.location.origin && (d === "script" || d === "style")'), js.index("if (hit) { net.catch(")
        self.assertLess(own_at, rest_at)
        self.assertIn('fetch(req, {cache: "no-cache"})', js)

    def test_fill_page_registers_it_and_carries_the_offline_banner(self):
        m1, m2 = _mocked(_api())
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn('var SW_URL = "/hw/dev/sw.js"', html)
        self.assertIn("serviceWorker.register(SW_URL)", html)
        self.assertIn('id="cl-offline" class="es-flash error" hidden', html)
        self.assertIn('<button class="es-btn cl-need-net">Submit to HWDB</button>', html)
        self.assertIn('if (document.documentElement.classList.contains("cl-offline")) { e.preventDefault(); return; }', html)
        self.assertIn('fetch(SW_URL, { method: "HEAD", cache: "no-store"', html)   # server probe, not just onLine
        # #161: figures behind the thumbnails are fetched ahead, through the lightbox's own URL rule
        self.assertIn('document.querySelectorAll("[data-lightbox]").forEach(function (el) {', html)
        self.assertIn("var u = window.lbUrlOf(el);", html)
        self.assertIn('fetch(u, { credentials: "same-origin" }).then(function (r) { return r.blob(); })', html)
        self.assertIn("window.lbUrlOf = function (el) {", html)
        self.assertIn("Not on this device — open it once while online.", html)
        self.assertIn("caches.match(lbOpen.href).then(function (hit) {", html)
        # other pages leave the browser alone
        other = self.client.get("/hw/dev/docs/").content.decode()
        self.assertNotIn("serviceWorker", other)


ORGANIZER = {
    "name": "CPA work order",
    "organizer": True,
    "sections": [
        {"title": "Which side", "fields": [
            {"type": "select", "label": "Side", "options": ["North", "South"]},
        ]},
        {"title": "North planes", "when": {"field": "Side", "equals": "North"}, "fields": [
            {"type": "static", "label": "Receive", "checklist": "Reception", "part_type_id": "Z00100300041"},
            {"type": "static", "label": "Assemble", "checklist": "Assembly", "part_type_id": "Z00100300042"},
        ]},
        {"title": "South planes", "when": {"field": "Side", "equals": "South"}, "fields": [
            {"type": "static", "label": "Receive", "checklist": "Reception", "part_type_id": "Z00100300043"},
        ]},
    ],
}


class OrganizerTest(TestCase):
    """#189: a checklist of checklists on a consortium's virtual type — the
    chooser URL renders it with no item, no PID box and nothing to submit."""

    URL = f"/hw/dev/checklist/{PTID}/{NAME}/"

    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("o", "o@o.io", "pw"))

    def test_schema_flag_defaults_off(self):
        self.assertFalse(checklistforms.normalize(SCHEMA, NAME)["organizer"])
        self.assertTrue(checklistforms.normalize(ORGANIZER, NAME)["organizer"])

    def test_organizer_renders_links_and_when_rules_without_an_item(self):
        api = _api(schema=ORGANIZER)
        m1, m2 = _mocked(api)
        with m1, m2:
            r = self.client.get(self.URL)
            html = r.content.decode()
        self.assertEqual(r.status_code, 200)
        self.assertTemplateUsed(r, "explore/checklist_organizer.html")
        self.assertIn("<h1>CPA work order", html)
        self.assertIn('href="/hw/dev/checklist/Z00100300041/Reception/"', html)   # the links' targets
        self.assertIn('href="/hw/dev/checklist/Z00100300042/Assembly/"', html)
        self.assertIn('data-when-key="f0-0" data-when-eq="North"', html)         # sections driven by the select
        self.assertIn('data-when-key="f0-0" data-when-eq="South"', html)
        self.assertIn('<select id="f0-0" name="f0-0">', html)
        self.assertIn('var KEY = "cl-org:dev:Z00100300041:Reception"', html)     # selects remembered per organizer
        self.assertNotIn('name="pid"', html)                                     # no PID chooser
        self.assertNotIn("Submit to HWDB", html)
        self.assertNotIn("Blank checklist", html)
        self.assertIn("&#9734; Bookmark", html)
        self.assertIn('id = "cl-lightbox"', html)   # Hajime 2026-10-06: reference drawings open in the viewer, not as a download
        api.get_component.assert_not_called()

    def test_sub_sections_nest_under_the_section_before_them(self):
        # Hajime 2026-10-01: CPA › CPA parts as a sub-section, not a second organizer
        cfg = json.loads(json.dumps(ORGANIZER))
        cfg["sections"][0]["level"] = 3                       # the first section is top level whatever it says
        cfg["sections"][2]["level"] = 2                       # South planes under North planes
        cfg["sections"].append({"title": "Parts", "level": 3, "fields": [   # 3 under a 2
            {"type": "static", "label": "Bars", "checklist": "Bars", "part_type_id": "Z00100300044"}]})
        cfg["sections"].append({"title": "Deep", "level": 9, "fields": [    # capped at 3 → beside Parts
            {"type": "static", "label": "Nuts", "checklist": "Nuts", "part_type_id": "Z00100300045"}]})
        cfg["sections"].append({"title": "Tail", "fields": [{"type": "text", "label": "t"}]})
        schema = checklistforms.normalize(cfg, NAME)
        self.assertEqual([(x["title"], x["level"], x.get("parent")) for x in schema["sections"]],
                         [("Which side", 1, None), ("North planes", 1, None), ("South planes", 2, 1),
                          ("Parts", 3, 2), ("Deep", 3, 2), ("Tail", 1, None)])
        self.assertEqual([x["title"] for x in schema["tree"]], ["Which side", "North planes", "Tail"])
        self.assertEqual([x["title"] for x in schema["tree"][1]["subs"]], ["South planes"])
        self.assertEqual([x["title"] for x in schema["tree"][1]["subs"][0]["subs"]], ["Parts", "Deep"])
        self.assertEqual(schema["sections"][2]["when"]["key"], "f0-0")   # its own rule still resolves
        self.assertEqual(schema["sections"][2]["i"], 2)
        api = _api(schema=cfg)
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(self.URL).content.decode()
        north = html.index('data-title="North planes"'); south = html.index('data-title="South planes"')
        parts = html.index('data-title="Parts"'); tail = html.index('data-title="Tail"')
        self.assertLess(north, south); self.assertLess(south, parts); self.assertLess(parts, tail)
        self.assertEqual(html.count('class="es-card cl-sec cl-sub"'), 3)   # nested cards carry cl-sub
        # the sub-section closes before its parent: North's card holds South, which holds Parts
        self.assertIn('data-title="South planes"', html[north:html.index('data-title="Tail"')])
        self.assertIn("function scopeOf(sec)", html)        # the driving select is found across the nesting

    def test_a_sub_section_hides_with_its_parent_server_side(self):
        cfg = json.loads(json.dumps(ORGANIZER))
        cfg["sections"][2]["level"] = 2
        del cfg["sections"][2]["when"]
        cfg["sections"][2]["fields"].append({"type": "steps", "label": "Do", "require_all": True, "steps": ["a"]})
        schema = checklistforms.normalize(cfg, NAME)
        # South planes (no rule of its own) sits under North planes, shown only for North
        self.assertEqual(checklistforms.unchecked_required(schema, {"f0-0": "South"}), [])
        self.assertEqual(checklistforms.unchecked_required(schema, {"f0-0": "North"}), ["Do"])

    def test_plain_checklist_still_gets_the_chooser(self):
        m1, m2 = _mocked(_api())
        with m1, m2:
            r = self.client.get(self.URL)
        self.assertTemplateUsed(r, "explore/checklist_entry.html")
        self.assertIn('name="pid"', r.content.decode())


class BlankFillPageTest(TestCase):
    """#157: the checklist's form with no item, cached by the service
    worker for any PID of the type; the PID chooser and the profile warm
    the cache and the chooser lists what is filled but unsent."""

    URL = f"/hw/dev/checklist/{PTID}/{NAME}/blank/"
    CHOOSER = f"/hw/dev/checklist/{PTID}/{NAME}/"

    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("o", "o@o.io", "pw"))

    def test_blank_page_has_the_form_but_no_item(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(self.URL).content.decode()
        self.assertIn('id="cl-form"', html)
        self.assertIn('name="f0-0"', html)                         # the schema's fields
        self.assertNotIn('name="item-card"', html)                 # no Item card — nothing of the item is known
        self.assertIn("Item details load when online.", html)
        api.get_component.assert_not_called()
        api.get_tests.assert_not_called()
        self.assertIn('var CL_PID = "";', html)                    # filled from the URL the copy is served at
        self.assertIn("/\\/part\\/([A-Za-z]\\d{11})-(\\d{5}|blank\\d*)\\/checklist\\//i.exec(location.pathname)", html)
        self.assertIn('<span class="mono" data-cl-pid></span>', html)
        self.assertIn(f'href="{self.CHOOSER}">{PTID}</a>', html)   # crumb back to the chooser, not an item
        self.assertIn('id="cl-back" class="es-flash success" hidden', html)
        self.assertIn('textContent = "Checklist for an item not yet in HWDB.";', html)   # opened by its own URL: nothing to submit
        self.assertIn(f'CL_PID = "{PTID}-" + (m ? m[2].toLowerCase() : "blank");', html)   # ...but typed values are kept on the device
        self.assertIn("n: names()", html)                          # the copy records which fields it had
        self.assertIn("if (n && n.indexOf(el.name) < 0) return;", html)

    def test_placeholder_pid_url_is_the_blank_form(self):
        # #159: the device keeps a checklist filled before its item exists under
        # <type>-blank, -blank2, …; that PID's fill URL renders the blank form
        m1, m2 = _mocked(_api())
        with m1, m2:
            r = self.client.get(f"/hw/dev/part/{PTID}-blank2/checklist/{NAME}/")
            html = r.content.decode()
        self.assertEqual(r.status_code, 200)
        self.assertIn('var CL_PID = "";', html)                                 # the page reads it from the URL
        self.assertIn('CL_PID = "{}-" + (m ? m[2].toLowerCase() : "blank");'.format(PTID), html)
        self.assertIn('id="cl-create" hidden', html)                             # shown by the page on a placeholder
        self.assertIn(f'?checklist={NAME}" title="Mint the item in HWDB', html)
        self.assertIn('c.href += "&from=" + encodeURIComponent(CL_PID);', html)

    def test_minted_item_takes_over_the_placeholder_values(self):
        # #159: the create page carries the placeholder through; the new PID's
        # page moves the device's values (autosave, photos) to its own key
        api = _api()
        api.get_institutions.return_value = {"data": [{"id": 128, "name": "BNL", "country": {"code": "US"}}]}
        api.get_component_type.return_value = {"data": {"manufacturers": [{"id": 7}],
            "properties": {"specifications": [{"datasheet": {"Note": ""}}]}}}
        api.create_component.return_value = {"status": "OK", "part_id": NEW_PID}
        m1, m2 = _mocked(api)
        with m1, m2, mock.patch("explore.views.sync_test_events", return_value=iter(())):
            html = self.client.get(f"{NEW_PAGE}?checklist={NAME}&from={PTID}-blank2").content.decode()
            self.assertIn(f'<input type="hidden" name="from" value="{PTID}-blank2">', html)
            self.assertIn("What you filled in without a PID follows onto the new item.", html)
            junk = self.client.get(f"{NEW_PAGE}?checklist={NAME}&from=evil").content.decode()
            self.assertNotIn('name="from"', junk)
            r = self.client.post(NEW_PAGE, {"institution_id": "128", "checklist": NAME, "from": f"{PTID}-blank2"})
            self.assertRedirects(r, f"/hw/dev/part/{NEW_PID}/checklist/{NAME}/?from={PTID}-blank2",
                                 fetch_redirect_response=False)
            page = self.client.get(PAGE).content.decode()
        self.assertIn('var CL_FROM = (/^[A-Za-z]\\d{11}-blank\\d*$/i.exec(new URLSearchParams(location.search).get("from")', page)
        self.assertIn("localStorage.setItem(CL_KEY_PRE + CL_PID + CL_KEY_SUF, fv); localStorage.removeItem(fk);", page)
        self.assertIn("// #159: photos taken under the placeholder become this item's", page)

    def test_blank_page_needs_a_write_instance_and_a_known_checklist(self):
        with override_settings(HWDB_WRITE_INSTANCES=["prod"]):
            self.assertEqual(self.client.get(self.URL).status_code, 403)
        api = _api()
        api.get_component_type_images.return_value = {"data": []}   # no checklist JSON on the type
        m1, m2 = _mocked(api)
        with m1, m2:
            self.assertEqual(self.client.get(self.URL).status_code, 404)

    def test_chooser_warms_the_cache_and_lists_unsent_items(self):
        m1, m2 = _mocked(_api())
        with m1, m2:
            html = self.client.get(self.CHOOSER).content.decode()
        self.assertIn("serviceWorker.register(SW_URL)", html)
        self.assertIn(f'BLANK = "{self.URL}";', html)
        self.assertIn("window.clWarm([BLANK]);", html)
        self.assertIn('id="cl-offline" class="es-flash error" hidden', html)
        self.assertIn('class="es-btn quiet cl-need-net" type="submit"', html)   # bookmark needs the server
        self.assertIn('id="clp-unsent" hidden', html)
        self.assertIn(f'var PRE = "cl-auto:dev:", SUF = ":{NAME}:o";', html)
        self.assertIn(f'FILL = "/hw/dev/part/PID/checklist/{NAME}/"', html)     # a well-formed PID opens in the browser
        self.assertIn(f'id="clp-blank"\n           href="/hw/dev/part/{PTID}-blank/checklist/{NAME}/"', html)   # Blank checklist button
        self.assertIn('for (var k = 2; used.indexOf(free) >= 0; k++) free = TID + "-blank" + k;', html)   # first slot not in use
        self.assertIn('return n ? "Blank checklist" + (n[1] ? " " + n[1] : "") : pid;', html)   # listed among the unsent

    def test_profile_warms_every_bookmark(self):
        from explore.models import ChecklistBookmark
        ChecklistBookmark.objects.create(instance="dev", username="o", part_type_id=PTID, name=NAME)
        api = _api()
        api.whoami.return_value = {"data": {}}
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get("/hw/dev/profile/").content.decode()
        self.assertIn(f'window.clWarm(["{self.CHOOSER}", "{self.URL}"]);', html)


class SumFieldTest(TestCase):
    """#176 (Hajime, CPA batch ledger): the total of a to_spec number over
    every item of the type, read live by the fill page from the type's
    specifications stream; display only."""

    def _norm(self, **f):
        secs = checklistforms.normalize(
            {"name": "t", "test_type_name": "T", "sections": [
                {"title": "S", "fields": [{"type": "sum", **f}]}]}, "t")["sections"]
        return secs[0]["fields"] if secs else []

    def test_normalize_keeps_key_and_statuses(self):
        f = self._norm(label="Total received", sum="Received", status="Received, Checked")
        self.assertEqual((f[0]["type"], f[0]["label"], f[0]["sum"], f[0]["status"]),
                         ("sum", "Total received", "Received", ["Received", "Checked"]))
        self.assertNotIn("to_spec", f[0])
        self.assertNotIn("status", self._norm(label="Total", sum="Received")[0])

    def test_normalize_drops_a_sum_without_key_or_label(self):
        self.assertEqual(self._norm(label="Total"), [])
        self.assertEqual(self._norm(sum="Received"), [])

    def test_display_only(self):
        schema = checklistforms.normalize(
            {"name": "t", "test_type_name": "T", "sections": [
                {"title": "S", "fields": [{"type": "sum", "label": "Total", "sum": "Received"},
                                          {"type": "number", "label": "Received", "to_spec": True}]}]}, "t")
        key = schema["sections"][0]["fields"][1]["key"]
        self.assertEqual(checklistforms.parse(schema, {key: "100"}), {"S": {"Received": 100}})
        self.assertEqual(checklistforms.spec_values(schema, {"S": {"Received": 100}}), {"S": {"Received": 100}})
        self.assertEqual([r[1] for r in checklistforms.export_rows(schema, {"DATA": {"S": {"Received": 100}}})],
                         ["Received"])
        checklistforms.bind(schema, None)

    def test_fill_page_renders_the_box_for_the_sweep(self):
        user = get_user_model().objects.create_user("sm", "sm@s.io", "pw")
        self.client.force_login(user)
        schema = dict(SCHEMA)
        schema["sections"] = [{"title": "Batch", "fields": [
            {"type": "number", "label": "Received", "to_spec": True},
            {"type": "sum", "label": "Total received", "sum": "Received", "status": ["Received", "In stock"]}]}]
        m1, m2 = _mocked(_api(schema=schema))
        with m1, m2:
            html = self.client.get(f"/hw/dev/part/{PART}/checklist/{NAME}/").content.decode()
        self.assertIn(f'<div class="cl-sum-box" data-sum-url="/hw/dev/plot/{PTID}/data/" '
                      'data-sum-key="Received" data-sum-status="Received|In stock">', html)
        # Chao 2026-09-24: a blank form (no item yet) must show the total too — it must not be a cl-need-net element
        self.assertIn('querySelectorAll(".cl-sum-box")', html)
        # Chao 2026-09-24: the device's blank form (no item yet) shows the total too — the page hides
        # every cl-need-net element there, so the box must not be one
        with m1, m2:
            blank = self.client.get(f"/hw/dev/part/{PTID}-blank/checklist/{NAME}/").content.decode()
        self.assertIn(f'<div class="cl-sum-box" data-sum-url="/hw/dev/plot/{PTID}/data/" data-sum-key="Received"', blank)
        self.assertNotIn('cl-sum-box cl-need-net', blank)

    def test_editor_preview_renders_without_an_item(self):
        # Chao 2026-09-24: the preview crashed on the sum field — no item, no PID in its context
        user = get_user_model().objects.create_user("sp", "sp@s.io", "pw")
        self.client.force_login(user)
        schema = dict(SCHEMA)
        schema["sections"] = [{"title": "Batch", "fields": [
            {"type": "number", "label": "Received", "to_spec": True},
            {"type": "sum", "label": "Total received", "sum": "Received"}]}]
        m1, m2 = _mocked(_api(schema=schema))
        with m1, m2:
            html = self.client.post(f"{CONFIG_PAGE}preview/", {
                "config_json": json.dumps(schema), "cl_name": NAME}).content.decode()
        # the editor's preview knows the type, so the total sweeps there too
        self.assertIn(f'<div class="cl-sum-box" data-sum-url="/hw/dev/plot/{PTID}/data/" data-sum-key="Received">', html)

    def test_spec_key_stores_a_descriptive_label_under_a_short_key(self):
        # Chao 2026-09-24: "Number of items received" on the form, "Received" in the Specs and for the sum
        schema = checklistforms.normalize(
            {"name": "t", "test_type_name": "T", "sections": [
                {"title": "Batch", "fields": [
                    {"type": "number", "label": "Number of items received", "to_spec": True, "spec": "Received"},
                    {"type": "text", "label": "Note", "spec": "ignored without to_spec"},
                    {"type": "sum", "label": "Total received", "sum": "Received"}]}]}, "t")
        f_num, f_note = schema["sections"][0]["fields"][:2]
        self.assertEqual(f_num["spec"], "Received")
        self.assertNotIn("spec", f_note)
        data = checklistforms.parse(schema, {f_num["key"]: "100", f_note["key"]: "x"})
        self.assertEqual(data, {"Batch": {"Number of items received": 100, "Note": "x"}})   # the record keeps the label
        self.assertEqual(checklistforms.spec_values(schema, data), {"Received": 100})   # the Specs use the key, at the top of DATA
        bound = checklistforms.bind(schema, {"DATA": data})
        self.assertEqual(bound["sections"][0]["fields"][0]["value"], "100")   # a previous submit reads back by label

    def test_spec_keys_clash_stay_under_their_sections(self):
        # two fields naming the same Specs key, or a key that is a section title, nest as before
        schema = checklistforms.normalize(
            {"name": "t", "test_type_name": "T", "sections": [
                {"title": "A", "fields": [{"type": "number", "label": "Count A", "to_spec": True, "spec": "n"},
                                          {"type": "number", "label": "Count B", "to_spec": True, "spec": "B"}]},
                {"title": "B", "fields": [{"type": "number", "label": "Count C", "to_spec": True, "spec": "n"},
                                          {"type": "number", "label": "Plain", "to_spec": True}]}]}, "t")
        data = {"A": {"Count A": 1, "Count B": 2}, "B": {"Count C": 3, "Plain": 4}}
        self.assertEqual(checklistforms.spec_values(schema, data),
                         {"A": {"n": 1, "B": 2}, "B": {"n": 3, "Plain": 4}})

    def test_dotted_spec_keys_nest_and_merge(self):
        # Chao 2026-09-24: "batch.received" → DATA.batch.received; two fields under batch. share the object
        schema = checklistforms.normalize(
            {"name": "t", "test_type_name": "T", "sections": [
                {"title": "Batch", "fields": [
                    {"type": "number", "label": "Number received", "to_spec": True, "spec": "batch.received"},
                    {"type": "number", "label": "Number ordered", "to_spec": True, "spec": "batch.ordered"},
                    {"type": "text", "label": "Who", "to_spec": True, "spec": "Batch.who"}]}]}, "t")
        data = {"Batch": {"Number received": 100, "Number ordered": 250, "Who": "me"}}
        self.assertEqual(checklistforms.spec_values(schema, data),
                         {"batch": {"received": 100, "ordered": 250},
                          "Batch": {"Batch.who": "me"}})   # first segment = a section title → stays under it



class PreassignedTest(TestCase):
    """#185 (Anselmo): a linking table / image map with ``expect`` verifies
    scans against the pre-assigned items in the link target's specifications
    (``{position: PID}``), and "Save plan" writes them there instead of
    linking — nothing is linked until the assembly is submitted."""
    SIPM, SC = "D00400300001", "D00800100003"
    SCHEMA = {"name": "SC", "test_type_name": "SC", "sections": [{"title": "S", "fields": [
        {"type": "table", "label": "Boards", "link": True, "type_id": SIPM, "into": "SC1",
         "expect": "preassigned", "columns": ["B1", "B2", "B3"]}]}]}
    PLAN = {"P1": f"{SIPM}-00011", "P2": f"{SIPM}-00012"}

    def _api(self, plan=PLAN):
        api = _api(schema=self.SCHEMA, test_types=("ES", "SC"))
        api.get_component_type.side_effect = lambda t: {"data": {
            "connectors": ({"P1": self.SIPM, "P2": self.SIPM, "P3": self.SIPM} if t == self.SC
                           else {"SC1": self.SC, "SC2": self.SC}),
            "properties": {"specifications": [{"datasheet": {"DATA": {}}}]}}}
        api.get_subcomponents.side_effect = lambda pid: {"data": (
            [{"functional_position": "SC1", "part_id": f"{self.SC}-00001"}] if pid == PART else [])}
        api.get_component.side_effect = lambda pid: {"data": {
            "specifications": [{"DATA": ({"preassigned": plan, "other": 1} if pid == f"{self.SC}-00001" and plan else {})}],
            "manufacturer": None, "serial_number": "s", "comments": ""}}
        api.patch_subcomponents.return_value = {"status": "OK"}
        api.patch_component.return_value = {"status": "OK"}
        return api

    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("t", "t@t.io", "pw"))

    def test_normalize_keeps_expect_on_linking_tables_and_maps_only(self):
        f = checklistforms.normalize(self.SCHEMA, "SC")["sections"][0]["fields"][0]
        self.assertEqual(f["expect"], "preassigned")
        plain = {k: v for k, v in self.SCHEMA["sections"][0]["fields"][0].items() if k not in ("link", "into")}
        f = checklistforms.normalize({**self.SCHEMA, "sections": [{"title": "S", "fields": [plain]}]}, "SC")["sections"][0]["fields"][0]
        self.assertNotIn("expect", f)
        m = checklistforms.normalize({**self.SCHEMA, "sections": [{"title": "S", "fields": [
            {"type": "imagemap", "label": "M", "image_id": "i", "link": True, "expect": "preassigned",
             "slots": [{"label": "P1", "x": 1, "y": 1}]}]}]}, "SC")["sections"][0]["fields"][0]
        self.assertEqual(m["expect"], "preassigned")
        m = checklistforms.normalize({**self.SCHEMA, "sections": [{"title": "S", "fields": [
            {"type": "imagemap", "label": "M", "image_id": "i", "expect": "a.b",
             "slots": [{"label": "P1", "x": 1, "y": 1}]}]}]}, "SC")["sections"][0]["fields"][0]
        self.assertNotIn("expect", m)   # no link, and a dotted key
        f = checklistforms.normalize({**self.SCHEMA, "sections": [{"title": "S", "fields": [
            {**self.SCHEMA["sections"][0]["fields"][0], "expect": True}]}]}, "SC")["sections"][0]["fields"][0]
        self.assertEqual(f["expect"], "preassigned")   # the editor's checkbox = the default key

    def test_parse_keeps_only_planned_pids_in_a_table_and_per_slot_on_a_map(self):
        schema = checklistforms.normalize(self.SCHEMA, "SC")
        f = schema["sections"][0]["fields"][0]
        post = {"f0-0-c0": f"{self.SIPM}-00012", "f0-0-c1": f"{self.SIPM}-00077", "f0-0-c2": f"{self.SIPM}-00011"}
        self.assertEqual(checklistforms.parse(schema, post)["S"]["Boards"],
                         {"B1": f"{self.SIPM}-00012", "B2": f"{self.SIPM}-00077", "B3": f"{self.SIPM}-00011"})   # no plan stamped
        f["planned"] = dict(self.PLAN)
        self.assertEqual(checklistforms.parse(schema, post)["S"]["Boards"],
                         {"B1": f"{self.SIPM}-00012", "B3": f"{self.SIPM}-00011"})   # order doesn't matter, membership does
        self.assertEqual(checklistforms.parse(schema, {"f0-0-c1": f"{self.SIPM}-00077"}), {})
        m = checklistforms.normalize({**self.SCHEMA, "sections": [{"title": "S", "fields": [
            {"type": "imagemap", "label": "M", "image_id": "i", "link": True, "expect": "preassigned",
             "slots": [{"label": "P1", "x": 1, "y": 1}, {"label": "P2", "x": 2, "y": 2}, {"label": "X", "x": 3, "y": 3}]}]}]}, "SC")
        m["sections"][0]["fields"][0]["planned"] = dict(self.PLAN)
        data = checklistforms.parse(m, {"f0-0-m0": f"{self.SIPM}-00012",    # P1 wants -00011
                                        "f0-0-m1": f"{self.SIPM}-00012",    # P2: right
                                        "f0-0-m2": f"{self.SIPM}-00011"})   # X isn't a planned position: any planned item
        self.assertEqual(data["S"]["M"], {"P2": f"{self.SIPM}-00012", "X": f"{self.SIPM}-00011"})

    def test_fill_page_carries_the_target_plan_and_the_save_plan_button(self):
        api = self._api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn('data-plan-key="preassigned" data-plan="{&quot;P1&quot;: &quot;' + self.SIPM + '-00011&quot;, &quot;P2&quot;: &quot;' + self.SIPM + '-00012&quot;}"', html)
        self.assertIn("pre-assigned: 2", html)
        self.assertNotIn('data-plan-linked="', html)   # the script names the attribute; only the bar carries it
        self.assertIn('class="es-btn quiet cl-plan"', html)
        api = self._api()   # one planned item already sits in the supercell: the page fills its cell as linked
        api.get_subcomponents.side_effect = lambda pid: {"data": (
            [{"functional_position": "SC1", "part_id": f"{self.SC}-00001"}] if pid == PART
            else [{"functional_position": "P2", "part_id": f"{self.SIPM}-00012"}])}
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn('data-plan-linked="{&quot;' + self.SIPM + '-00012&quot;: &quot;P2&quot;}"', html)
        self.assertIn("pre-assigned: 2 &middot; 1 linked", html)
        api = self._api(plan=None)
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertNotIn("data-plan=", html)
        self.assertIn("no pre-assignment yet", html)
        self.assertIn('class="es-btn quiet cl-plan"', html)

    def test_submit_links_planned_scans_to_their_planned_positions_and_drops_the_other(self):
        api = self._api()
        m1, m2 = _mocked(api)
        with m1, m2:   # scanned in the other order: -00012 first — it still goes to P2, its planned position
            self.client.post(PAGE, {"f0-0-c0": f"{self.SIPM}-00012", "f0-0-c1": f"{self.SIPM}-00077", "f0-0-c2": f"{self.SIPM}-00011"})
        api.patch_subcomponents.assert_called_once_with(f"{self.SC}-00001", {
            "component": {"part_id": f"{self.SC}-00001"},
            "subcomponents": {"P1": f"{self.SIPM}-00011", "P2": f"{self.SIPM}-00012", "P3": None}})
        self.assertEqual(api.post_test.call_args.args[1]["test_data"]["DATA"]["S"]["Boards"],
                         {"B1": f"{self.SIPM}-00012", "B3": f"{self.SIPM}-00011"})

    def test_link_now_and_check_follow_the_plan_when_the_bar_names_its_key(self):
        api = self._api()
        m1, m2 = _mocked(api)
        url = f"/hw/dev/checklist-map/{PART}/"
        with m1, m2:
            self.client.post(url, {"action": "link_table", "into": "SC1", "key": "preassigned", "pid": [f"{self.SIPM}-00012"]})
        self.assertEqual(api.patch_subcomponents.call_args.args[1]["subcomponents"], {"P1": None, "P2": f"{self.SIPM}-00012", "P3": None})
        with m1, m2:   # without the key (a table with no plan) the first free position, as before
            self.client.post(url, {"action": "link_table", "into": "SC1", "pid": [f"{self.SIPM}-00012"]})
        self.assertEqual(api.patch_subcomponents.call_args.args[1]["subcomponents"]["P1"], f"{self.SIPM}-00012")
        api.get_subcomponents.side_effect = lambda pid: {"data": (
            [{"functional_position": "SC1", "part_id": f"{self.SC}-00001"}] if pid == PART
            else [{"functional_position": "P2", "part_id": f"{self.SIPM}-00099"}])}
        with m1, m2:
            d = self.client.post(url, {"action": "check_table", "into": "SC1", "type_id": self.SIPM, "key": "preassigned",
                                       "cell": [f"{self.SIPM}-00012", f"{self.SIPM}-00011", f"{self.SIPM}-00077"]}).json()
        self.assertEqual([(r["ok"], r["note"]) for r in d["results"]],
                         [(False, f"position P2 already holds {self.SIPM}-00099"), (True, "→ P1"), (True, "→ P3")])

    def test_save_plan_writes_the_specs_of_the_target_and_links_nothing(self):
        api = self._api(plan=None)
        m1, m2 = _mocked(api)
        with m1, m2:
            d = self.client.post(f"/hw/dev/checklist-map/{PART}/", {"action": "plan", "into": "SC1", "key": "preassigned",
                                                                    "pid": [f"{self.SIPM}-00031", f"{self.SIPM}-00032"], "slot": ["", ""]}).json()
        api.patch_subcomponents.assert_not_called()
        api.post_test.assert_not_called()
        api.patch_component.assert_called_once()
        pid, body = api.patch_component.call_args.args
        self.assertEqual(pid, f"{self.SC}-00001")
        self.assertEqual(body["specifications"]["DATA"], {"preassigned": {"P1": f"{self.SIPM}-00031", "P2": f"{self.SIPM}-00032"}})
        self.assertEqual(d, {"target": f"{self.SC}-00001", "plan": {"P1": f"{self.SIPM}-00031", "P2": f"{self.SIPM}-00032"}, "error": None})
        # with a plan already there, the new cells REPLACE it; a map's slot named like a position goes there
        api = self._api()
        m1, m2 = _mocked(api)
        with m1, m2:
            d = self.client.post(f"/hw/dev/checklist-map/{PART}/", {"action": "plan", "into": "SC1",
                                                                    "pid": [f"{self.SIPM}-00031"], "slot": ["P3"]}).json()
        self.assertEqual(api.patch_component.call_args.args[1]["specifications"]["DATA"],
                         {"preassigned": {"P3": f"{self.SIPM}-00031"}, "other": 1})   # blank key = the default
        self.assertEqual(d["plan"], {"P3": f"{self.SIPM}-00031"})

    def test_save_plan_refuses_an_occupied_position_empty_cells_and_non_pids(self):
        api = self._api(plan=None)
        api.get_subcomponents.side_effect = lambda pid: {"data": (
            [{"functional_position": "SC1", "part_id": f"{self.SC}-00001"}] if pid == PART
            else [{"functional_position": p, "part_id": f"{self.SIPM}-0009{i}"} for i, p in enumerate(("P1", "P2", "P3"))])}
        m1, m2 = _mocked(api)
        url = f"/hw/dev/checklist-map/{PART}/"
        with m1, m2:
            d = self.client.post(url, {"action": "plan", "into": "SC1", "pid": [f"{self.SIPM}-00031"]}).json()
            self.assertIn("no free position for", d["error"])
            d = self.client.post(url, {"action": "plan", "into": "SC1"}).json()
            self.assertIn("nothing to plan", d["error"])
            d = self.client.post(url, {"action": "plan", "into": "SC1", "pid": ["HPK123"]}).json()
            self.assertEqual(d["error"], "HPK123 is not a PID.")
        api.patch_component.assert_not_called()


class SumColumnTest(TestCase):
    """#186 (Anselmo / Dave Warner): a table column ``sum`` totals another
    column's value in its row over every item of the type — the inventory
    of a type whose items are receiving batches. Display only: the page
    sweeps the type's specs; the record never holds it."""
    COLS = ["Part", {"label": "Per module", "text": "16"}, "Received",
            {"label": "Total", "sum": "C3", "status": "Received | Unknown"},
            {"label": "Buildable", "formula": "C4 / C2"}]
    ROWS = [{"label": "Filter glass"}, {"label": "WLS standoff", "texts": {"Per module": "64"}}]
    SCHEMA = {"name": "Receiving", "test_type_name": "Receiving", "sections": [{"title": "Parts", "fields": [
        {"type": "table", "label": "Inventory", "to_spec": True, "columns": COLS, "rows": ROWS}]}]}

    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("t", "t@t.io", "pw"))

    def test_normalize_resolves_the_reference_and_keeps_the_statuses(self):
        f = checklistforms.normalize(self.SCHEMA, "R")["sections"][0]["fields"][0]
        self.assertEqual(f["columns"], ["Part", "Per module", "Received", "Total", "Buildable"])
        self.assertEqual(f["sums"], {"Total": "Received"})
        self.assertEqual(f["sum_status"], {"Total": ["Received", "Unknown"]})
        self.assertEqual(f["formulas"], {"Buildable": "C4 / C2"})
        by_label = {**self.SCHEMA, "sections": [{"title": "Parts", "fields": [{"type": "table", "label": "I", "columns": [
            "Received", {"label": "Total", "sum": "Received"}, {"label": "Self", "sum": "C3"}, {"label": "Nowhere", "sum": "C9"},
            {"label": "Fixed", "sum": "C1", "text": "x"}]}]}]}
        f = checklistforms.normalize(by_label, "R")["sections"][0]["fields"][0]
        self.assertEqual(f["sums"], {"Total": "Received"})   # a label works; self / out-of-range references become inputs; text beats sum
        self.assertEqual(f["texts"], {"Fixed": "x"})
        self.assertNotIn("sum_status", f)

    def test_parse_never_stores_a_sum_cell_and_a_formula_over_it_is_left_out(self):
        schema = checklistforms.normalize(self.SCHEMA, "R")
        key = schema["sections"][0]["fields"][0]["key"]
        data = checklistforms.parse(schema, {f"{key}-r0-c0": "SPPD-FD-02-019", f"{key}-r0-c2": "48", f"{key}-r0-c3": "999"})
        self.assertEqual(data["Parts"]["Inventory"], {"Filter glass": {"Part": "SPPD-FD-02-019", "Per module": 16, "Received": 48}})

    def test_fill_page_renders_sum_cells_and_the_type_sweep_on_the_table(self):
        api = _api(schema=self.SCHEMA, test_types=("ES", "Receiving"))
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn(f'data-sum-url="/hw/dev/plot/{PTID}/data/" data-sum-label="Inventory"', html)
        self.assertIn('class="cl-sumcell" data-sum-col="Received" data-sum-status="Received|Unknown"', html)
        self.assertEqual(html.count('class="cl-sumcell"'), 2)   # one per row
        self.assertIn("&Sigma;", html)


class CountColumnTest(TestCase):
    """#186 round 2 (Anselmo): a table column ``count`` shows how many items
    the component type named in the row has — from the mirror, as of its
    last sync. Display only; never in the record."""
    SCHEMA = {"name": "Inv", "test_type_name": "Inv", "sections": [{"title": "Parts", "fields": [
        {"type": "table", "label": "Stock", "columns": [
            "Type", {"label": "In HWDB", "count": "C1", "status": ["Received", "Unknown"]},
            {"label": "Per module", "text": "4"}, {"label": "Buildable", "formula": "C2 / C3"}],
         "rows": [{"label": "Sensor", "texts": {"Type": "Z00100300042"}}, {"label": "Other"}]}]}]}

    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("t", "t@t.io", "pw"))

    def test_normalize_parse_and_render(self):
        f = checklistforms.normalize(self.SCHEMA, "I")["sections"][0]["fields"][0]
        self.assertEqual((f["counts"], f["count_status"]), ({"In HWDB": "Type"}, {"In HWDB": ["Received", "Unknown"]}))
        schema = checklistforms.normalize(self.SCHEMA, "I")
        key = f["key"]
        data = checklistforms.parse(schema, {f"{key}-r1-c0": "Z00100300043", f"{key}-r1-c1": "999"})
        self.assertEqual(data["Parts"]["Stock"], {"Other": {"Type": "Z00100300043", "Per module": 4}})   # the count never lands
        api = _api(schema=self.SCHEMA, test_types=("ES", "Inv"))
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn('data-count-url="/hw/dev/count/"', html)
        self.assertIn('class="cl-countcell" data-count-col="Type" data-count-ci="0" data-count-status="Received|Unknown"', html)
        self.assertEqual(html.count('class="cl-countcell"'), 2)
        self.assertIn('data-const><a href="/hw/dev/?node=Z00100300042" target="_blank" rel="noopener" title="the type’s page">Z00100300042</a></span>', html)   # the fixed Type ID links to its page

    def test_a_weighted_count_names_the_row_column_holding_the_batch_size_key(self):
        # #190 (Anselmo): "C1 * C2" — the type in C1, each item weighted by the
        # specification named in this row's C2; the page sweeps that type live
        schema = {"name": "Inv", "test_type_name": "Inv", "sections": [{"title": "Parts", "fields": [
            {"type": "table", "label": "Stock", "columns": [
                "Type", "Batch key", {"label": "Items", "count": "C1 * C2", "status": "Received"},
                {"label": "Per module", "text": "4"}, {"label": "Buildable", "formula": "C3 / C4"}],
             "rows": [{"label": "SiPM", "texts": {"Type": "Z00100300042", "Batch key": "Received"}}, {"label": "Other"}]}]}]}
        f = checklistforms.normalize(schema, "I")["sections"][0]["fields"][0]
        self.assertEqual((f["counts"], f["count_keys"], f["count_status"]),
                         ({"Items": "Type"}, {"Items": "Batch key"}, {"Items": ["Received"]}))
        api = _api(schema=schema, test_types=("ES", "Inv"))
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn('data-count-url="/hw/dev/count/" data-spec-url="/hw/dev/plot/TYPEID/data/"', html)
        self.assertIn('class="cl-countcell" data-count-col="Type" data-count-ci="0" data-count-kci="1" data-count-status="Received"', html)
        self.assertEqual(html.count('data-count-kci="1"'), 2)
        # a key column that is the count itself, the Type ID column, or nowhere drops the weighting, not the count
        for bad in ("C1", "C3", "C9", "Nope"):
            sc = {**schema}; sc["sections"] = [{"title": "Parts", "fields": [{**schema["sections"][0]["fields"][0], "columns": [
                "Type", "Batch key", {"label": "Items", "count": f"C1 * {bad}"}]}]}]
            f = checklistforms.normalize(sc, "I")["sections"][0]["fields"][0]
            self.assertEqual((f["counts"], f.get("count_keys")), ({"Items": "Type"}, None), bad)

    def test_a_count_may_name_the_type_outright(self):
        # Anselmo 2026-10-21 (PDS stock): the modules already built are a
        # count of the module type, the same in every row — count(Z… in …);
        # a formula then takes what they used off the pieces received
        schema = {"name": "Inv", "test_type_name": "Inv", "sections": [{"title": "Parts", "fields": [
            {"type": "table", "label": "Stock", "columns": [
                "Type", {"label": "Items", "count": "C1"}, {"label": "Per module", "text": "4"},
                {"label": "Built", "count": "z10400100001", "status": ["Passed All"]},
                {"label": "In stock", "formula": "C2 - C3 * C4"}],
             "rows": [{"label": "Rail", "texts": {"Type": "Z00100300042"}}]}]}]}
        f = checklistforms.normalize(schema, "I")["sections"][0]["fields"][0]
        self.assertEqual((f["counts"], f["count_status"]), ({"Items": "Type", "Built": "Z10400100001"}, {"Built": ["Passed All"]}))
        self.assertEqual(f["formulas"], {"In stock": "C2 - C3 * C4"})
        api = _api(schema=schema, test_types=("ES", "Inv"))
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn('class="cl-countcell" data-count-col="Type" data-count-ci="0" title="items of the type in “Type”">', html)
        self.assertIn('class="cl-countcell" data-count-col="Z10400100001" data-count-type="Z10400100001" data-count-status="Passed All" title="items of Z10400100001">', html)
        for i, st in enumerate(("QA/QC Tests - Passed All", "QA/QC Tests - Passed All", "In Fabrication")):
            HwdbComponentEvent.objects.create(instance="dev", part_type_id="Z10400100001", part_id=f"Z10400100001-0000{i}", status=st)
        self.assertEqual(self.client.get("/hw/dev/count/", {"types": "Z10400100001", "status": "Passed All"}).json()["counts"]["Z10400100001"]["n"], 2)

    def test_a_presence_count_names_the_key_the_items_must_hold(self):
        # Anselmo 2026-10-21: count(Z… has C3) — the modules whose assembly
        # record holds a batch under the key in this row's column 3
        schema = {"name": "Inv", "test_type_name": "Inv", "sections": [{"title": "Parts", "fields": [
            {"type": "table", "label": "Stock", "columns": [
                "Type", {"label": "Items", "count": "C1"}, "Used key",
                {"label": "Modules", "count": "Z10400100001 has C3", "status": "Passed All"}, {"label": "Per module", "text": "4"},
                {"label": "In stock", "formula": "C2 - C5 * C4"}],
             "rows": [{"label": "Rail", "texts": {"Type": "Z00100300042", "Used key": "eee.4.batch_no"}}]}]}]}
        f = checklistforms.normalize(schema, "I")["sections"][0]["fields"][0]
        self.assertEqual((f["counts"], f["count_has"], f["count_status"], f.get("count_keys")),
                         ({"Items": "Type", "Modules": "Z10400100001"}, {"Modules": "Used key"}, {"Modules": ["Passed All"]}, None))
        api = _api(schema=schema, test_types=("ES", "Inv"))
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn('data-count-url="/hw/dev/count/" data-spec-url="/hw/dev/plot/TYPEID/data/"', html)   # the sweep's stream
        self.assertIn('class="cl-countcell" data-count-col="Z10400100001" data-count-type="Z10400100001" data-count-hci="2" data-count-status="Passed All" title="items of Z10400100001 holding the specification named in “Used key”">', html)
        for bad in ("C3", "C9", "Nope"):   # the key column must be another column (the Type column is allowed: the type is literal here)
            sc = {**schema}; sc["sections"] = [{"title": "Parts", "fields": [{**schema["sections"][0]["fields"][0], "columns": [
                "Type", "Used key", {"label": "Modules", "count": f"Z10400100001 has {bad}"}]}]}]
            f = checklistforms.normalize(sc, "I")["sections"][0]["fields"][0]
            self.assertEqual((f["counts"], f.get("count_has")), ({"Modules": "Z10400100001"}, None), bad)

    def test_count_endpoint_reads_the_mirror_for_every_type_at_once(self):
        for i, st in enumerate(("Received", "Unknown", "Scrapped", "received", "QA/QC Tests - Passed All")):
            HwdbComponentEvent.objects.create(instance="dev", part_type_id="Z00100300042", part_id=f"Z00100300042-0000{i}", status=st)
        HwdbComponentEvent.objects.create(instance="dev", part_type_id="Z00100300043", part_id="Z00100300043-00001", status="Received")
        d = self.client.get("/hw/dev/count/", {"types": "Z00100300042|Z00100300043|Z00100300099"}).json()["counts"]
        self.assertEqual({t: c["n"] for t, c in d.items()}, {"Z00100300042": 5, "Z00100300043": 1, "Z00100300099": 0})
        self.assertEqual((d["Z00100300042"]["synced"], d["Z00100300042"]["name"]), (None, ""))
        d = self.client.get("/hw/dev/count/", {"types": "Z00100300042", "status": "Received|Unknown"}).json()["counts"]
        self.assertEqual(d["Z00100300042"]["n"], 3)   # case-insensitive, Scrapped out
        d = self.client.get("/hw/dev/count/", {"types": "z00100300042", "status": "passed all"}).json()["counts"]
        self.assertEqual(d["Z00100300042"]["n"], 1)   # part of a name
        self.assertEqual(self.client.get("/hw/dev/count/").json(), {"counts": {}})


class LookupTest(TestCase):
    """#195 (Hajime, CPA): a read-only text field ``from`` a PID field +
    ``path``, and a table column ``lookup(C1, Side)`` — both show a value
    stored on the scanned item, read live through the #132 lookup, and
    are submitted like text."""
    SCHEMA = {"name": "Asm", "test_type_name": "Asm", "sections": [{"title": "Parts", "fields": [
        {"type": "qr", "label": "Panel"},
        {"type": "text", "label": "Side", "from": "Panel", "path": "Side"},
        {"type": "text", "label": "Orphan", "from": "Nobody", "path": "Side"},        # no such PID field → plain text
        {"type": "text", "label": "Half", "from": "Panel"},                           # no path → plain text
        {"type": "table", "label": "Panels", "link": True, "type_id": "Z00100300042", "columns": [
            "PID", {"label": "Side", "lookup": "C1", "path": "Side"},
            {"label": "Bad", "lookup": "C9", "path": "Side"},                           # points nowhere → an input
            {"label": "Fixed", "lookup": "C1", "path": "Side", "text": "x"}]}]}]}      # text beats it

    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("l", "l@l.io", "pw"))

    def test_normalize_resolves_the_source_field_and_column(self):
        schema = checklistforms.normalize(self.SCHEMA, "A")
        panel, side, orphan, half, tbl = schema["sections"][0]["fields"]
        self.assertEqual((side["from"], side["from_key"], side["path"]), ("Panel", panel["key"], "Side"))
        self.assertNotIn("from", orphan)
        self.assertNotIn("from_key", orphan)
        self.assertNotIn("from", half)
        self.assertEqual(tbl["lookups"], {"Side": "PID"})
        self.assertEqual(tbl["lookup_paths"], {"Side": "Side"})
        self.assertEqual(tbl["columns"], ["PID", "Side", "Bad", "Fixed"])
        self.assertEqual(tbl["texts"], {"Fixed": "x"})

    def test_values_land_in_the_record_like_text(self):
        schema = checklistforms.normalize(self.SCHEMA, "A")
        panel, side, _o, _h, tbl = schema["sections"][0]["fields"]
        data = checklistforms.parse(schema, {panel["key"]: "Z00100300042-00001", side["key"]: "North",
                                             f"{tbl['key']}-c0": "Z00100300042-00002", f"{tbl['key']}-c1": "South"})
        self.assertEqual(data["Parts"]["Side"], "North")
        self.assertEqual(data["Parts"]["Panels"], {"PID": "Z00100300042-00002", "Side": "South", "Fixed": "x"})
        self.assertEqual([r["pids"] for r in checklistforms.table_link_requests(schema, data)],
                         [["Z00100300042-00002"]])                        # the looked-up word is never a PID to link

    def test_form_renders_read_only_boxes_wired_to_the_lookup(self):
        api = _api(schema=self.SCHEMA, test_types=("ES", "Asm"))
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn('readonly tabindex="-1" class="cl-lookup" data-lookup-key="f0-0" data-lookup-path="Side" '
                      'data-lookup-url="/hw/dev/lookup/PID/" title="read from the item in “Panel”"', html)
        self.assertIn('<span class="cl-hint">Panel › Side</span>', html)
        self.assertIn('readonly tabindex="-1" data-ci="1" class="cl-lookup" data-lookup-ci="0" data-lookup-path="Side" '
                      'data-lookup-url="/hw/dev/lookup/PID/" title="“Side” of the item in “PID”"', html)
        self.assertEqual(html.count('class="cl-lookup"'), 2)          # Orphan, Half and Bad are plain inputs
        self.assertIn('<input id="f0-2" name="f0-2" value="" autocomplete="off">', html)


class DuplicateLabelAndDescriptionTest(TestCase):
    """#196 (Chao): a label repeated in a section gets " (2)", " (3)" so the
    record keeps every value and a rule can name the one it means; a
    ``description`` shows under the field."""
    SCHEMA = {"name": "Dup", "test_type_name": "Dup", "sections": [
        {"title": "A", "fields": [
            {"type": "qr", "label": "PID", "description": "the **north** panel"},
            {"type": "row", "fields": [{"type": "qr", "label": "PID"}, {"type": "text", "label": "PID"}]},
            {"type": "static", "label": "PID", "note": "a note"},
            {"type": "static", "label": "PID", "note": "another"},
            {"type": "text", "label": "PID (2)"}]},                       # already taken → (4)
        {"title": "B", "fields": [{"type": "qr", "label": "PID"}]},     # another section: untouched
        {"title": "N", "when": {"field": "PID (2)", "path": "Side", "equals": "North"},
         "fields": [{"type": "text", "label": "Side", "from": "PID (2)", "path": "Side"}]}]}

    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("d", "d@d.io", "pw"))

    def test_labels_are_suffixed_within_a_section_only(self):
        n = checklistforms.normalize(self.SCHEMA, "D")
        a = [(l["type"], l["label"], l.get("relabeled", False)) for _, l in checklistforms.leaf_fields(n) if _ == "A"]
        self.assertEqual(a, [("qr", "PID", False), ("qr", "PID (2)", True), ("text", "PID (3)", True),
                             ("static", "PID", False), ("static", "PID", False), ("text", "PID (2) (2)", True)])
        self.assertEqual([l["label"] for t, l in checklistforms.leaf_fields(n) if t == "B"], ["PID"])
        self.assertEqual(n["sections"][2]["when"]["key"], "f0-1-0")        # the rule names the second PID box
        self.assertEqual(n["sections"][2]["fields"][0]["from_key"], "f0-1-0")
        self.assertEqual(n["sections"][0]["fields"][0]["description"], "the **north** panel")

    def test_every_value_lands_in_the_record(self):
        n = checklistforms.normalize(self.SCHEMA, "D")
        data = checklistforms.parse(n, {"f0-0": "Z00100300042-00001", "f0-1-0": "Z00100300042-00002",
                                        "f0-1-1": "x", "f1-0": "Z00100300042-00003"})
        self.assertEqual(data["A"], {"PID": "Z00100300042-00001", "PID (2)": "Z00100300042-00002", "PID (3)": "x"})
        self.assertEqual(data["B"], {"PID": "Z00100300042-00003"})

    def test_form_shows_the_suffix_and_the_description(self):
        m1, m2 = _mocked(_api(schema=self.SCHEMA, test_types=("ES", "Dup")))
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn('<label class="cl-lab" for="f0-1-0">PID (2)', html)
        self.assertIn('for="f0-0">PID <span class="cl-desc">the <strong>north</strong> panel</span></label>', html)   # on the label's line
        self.assertIn("shown when PID (2) › Side = North", html)


class SameLabelAcrossSectionsTest(TestCase):
    """#196: a label in two sections — a rule says which with ``section``
    (``from_section`` on a read-from field); without it the FIRST is meant."""
    SCHEMA = {"name": "X", "test_type_name": "X", "sections": [
        {"title": "A", "fields": [{"type": "qr", "label": "PID"}, {"type": "select", "label": "Mode", "options": ["a"]}]},
        {"title": "B", "fields": [{"type": "qr", "label": "PID"}, {"type": "select", "label": "Mode", "options": ["a", "b"]}]},
        {"title": "Only", "fields": [{"type": "qr", "label": "Other"}]},
        {"title": "ByA", "when": {"field": "PID", "section": "A", "path": "Side", "equals": "N"},
         "fields": [{"type": "text", "label": "s1", "from": "PID", "from_section": "A", "path": "Side"}]},
        {"title": "Last", "when": {"field": "PID", "path": "Side", "equals": "N"},
         "fields": [{"type": "text", "label": "s2", "from": "PID", "path": "Side"},
                    {"type": "text", "label": "s3", "from": "Other", "from_section": "Nope", "path": "Side"}]},
        {"title": "SelB", "when": {"field": "Mode", "section": "B", "equals": "b"}, "fields": [{"type": "text", "label": "t"}]},
        {"title": "SelBad", "when": {"field": "Mode", "section": "Zzz", "equals": "b"}, "fields": [{"type": "text", "label": "u"}]}]}

    def test_section_picks_the_field_else_the_last(self):
        n = checklistforms.normalize(self.SCHEMA, "X")
        secs = {s["title"]: s for s in n["sections"]}
        self.assertEqual(secs["ByA"]["when"], {"field": "PID", "key": "f0-0", "path": "Side", "equals": "N", "section": "A"})
        self.assertEqual(secs["Last"]["when"], {"field": "PID", "key": "f0-0", "path": "Side", "equals": "N", "section": "A"})   # unqualified → first
        s1, s2, s3 = secs["ByA"]["fields"][0], secs["Last"]["fields"][0], secs["Last"]["fields"][1]
        self.assertEqual((s1["from_key"], s1["from_section"]), ("f0-0", "A"))
        self.assertEqual((s2["from_key"], s2["from_section"]), ("f0-0", "A"))
        self.assertEqual(s3["from_key"], "f2-0"); self.assertNotIn("from_section", s3)   # unique label: no qualifier, bad section ignored
        self.assertEqual(secs["SelB"]["when"], {"field": "Mode", "key": "f1-1", "equals": "b", "section": "B"})
        self.assertNotIn("when", secs["SelBad"])   # unknown section → the first Mode, whose options lack "b" → rule dropped, section shows

    def test_hints_name_the_section(self):
        self.client.force_login(get_user_model().objects.create_user("x", "x@x.io", "pw"))
        m1, m2 = _mocked(_api(schema=self.SCHEMA, test_types=("ES", "X")))
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn("shown when A › PID › Side = N", html)
        self.assertIn('<span class="cl-hint">A › PID › Side</span>', html)
        self.assertIn('<span class="cl-hint">Other › Side</span>', html)


class EditChecklistLinkTest(TestCase):
    """Chao 2026-10-07: the chooser, the fill page and the organizer link
    straight to the editor, which comes back here when done."""
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("k", "k@k.io", "pw"))

    def test_three_pages_link_to_the_editor(self):
        edit = f'href="/hw/dev/checklist-config/{PTID}/?name={NAME}&amp;next='
        m1, m2 = _mocked(_api())
        with m1, m2:
            entry = self.client.get(f"/hw/dev/checklist/{PTID}/{NAME}/").content.decode()
            form = self.client.get(PAGE).content.decode()
        self.assertIn(edit + f"/hw/dev/checklist/{PTID}/{NAME}/" + '" title="Open this checklist in the editor">&#9998; Edit checklist</a>', entry)
        self.assertIn(edit + PAGE + '" title="Open this checklist in the editor">&#9998; Edit checklist</a>', form)
        m1, m2 = _mocked(_api(schema=ORGANIZER))
        with m1, m2:
            org = self.client.get(f"/hw/dev/checklist/{PTID}/{NAME}/").content.decode()
        self.assertIn(edit, org)
        self.assertEqual(org.count("Edit checklist"), 1)


class ExclusiveSelectTest(TestCase):
    """#216 (Hajime): a select marked ``exclusive`` records the sections it
    shows one option at a time — the unpicked variants' values (prefilled
    from the last submission, or typed before switching) are dropped at
    submit from the record, the Specs fold and the photo references. A
    plain select (Anomalies: yes / no) keeps a hidden section's values."""
    SCHEMA = {"name": "S", "test_type_name": "S", "sections": [
        {"title": "Id", "fields": [
            {"type": "select", "label": "Type", "options": ["C", "E"], "exclusive": True},
            {"type": "select", "label": "Anomalies", "options": ["no", "yes"]}]},
        {"title": "Type C", "when": {"field": "Type", "equals": "C"}, "fields": [
            {"type": "number", "label": "Width", "to_spec": True},
            {"type": "photo", "label": "Photo"}]},
        {"title": "Type C detail", "level": 2, "fields": [{"type": "text", "label": "Note"}]},
        {"title": "Type E", "when": {"field": "Type", "equals": "E"}, "fields": [
            {"type": "number", "label": "Width", "to_spec": True}]},
        {"title": "Anomaly", "when": {"field": "Anomalies", "equals": "yes"}, "fields": [
            {"type": "text", "label": "What"}]}]}
    PREV = {"DATA": {"Type C": {"Width": 1.5, "Photo": {"image_id": "old", "image_name": "p.png"}},
                     "Type C detail": {"Note": "n"}, "Anomaly": {"What": "scratch"}}}

    def test_normalize_carries_the_flag_onto_the_rules(self):
        n = checklistforms.normalize(self.SCHEMA, "S")
        secs = {s["title"]: s for s in n["sections"]}
        self.assertTrue(secs["Id"]["fields"][0]["exclusive"])
        self.assertNotIn("exclusive", secs["Id"]["fields"][1])
        self.assertTrue(secs["Type C"]["when"]["exclusive"])
        self.assertNotIn("exclusive", secs["Anomaly"]["when"])
        # the hidden set: Type C + its sub-section drop, Anomaly stays recorded
        self.assertEqual(checklistforms.exclusive_hidden(n, {"f0-0": "E", "f0-1": "no"}),
                         {"Type C", "Type C detail"})
        self.assertEqual(checklistforms.exclusive_hidden(n, {"f0-0": "C", "f0-1": "no"}), {"Type E"})
        self.assertEqual(checklistforms.hidden_sections(n, {"f0-0": "C", "f0-1": "no"}),
                         {3: True, 4: False})

    def test_submit_records_the_chosen_variant_alone(self):
        self.client.force_login(get_user_model().objects.create_user("x", "x@x.io", "pw"))
        api = _api(schema=self.SCHEMA, prev=self.PREV, test_types=("ES", "S"))
        api.get_component.return_value["data"]["specifications"] = [{"DATA": {
            "Type C": {"Width": 1.5}, "Other": "kept"}}]
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
            self.assertIn("shown and recorded when Type = C", html)
            self.assertIn("shown when Anomalies = yes", html)
            # the browser posts the hidden Type C inputs (prefilled) with the new E ones
            self.client.post(PAGE, {"f0-0": "E", "f0-1": "no", "f1-0": "1.5", "f2-0": "n",
                                    "f3-0": "2.5", "f4-0": "scratch"})
        data = api.post_test.call_args.args[1]["test_data"]["DATA"]
        self.assertEqual(data, {"Id": {"Type": "E", "Anomalies": "no"},
                                "Type E": {"Width": 2.5},
                                "Anomaly": {"What": "scratch"}})   # not exclusive → kept, hidden or not
        spec = api.patch_component.call_args.args[1]["specifications"]["DATA"]
        self.assertEqual(spec, {"Type E": {"Width": 2.5}, "Other": "kept"})

    def test_editor_round_trips_the_tick(self):
        self.client.force_login(get_user_model().objects.create_user("y", "y@y.io", "pw"))
        m1, m2 = _mocked(_api(schema=self.SCHEMA))
        with m1, m2:
            html = self.client.get(f"/hw/dev/checklist-config/{PTID}/").content.decode()
        self.assertIn('class="ff-excl"', html)
        self.assertIn("f.exclusive = true", html)


# ---- #231: the Resources table's own columns of links ---------------------------

CRU, FEMB = "D05600300001", "D08100400001"
TABLE = {"columns": ["Checklists", "Drawings"], "cells": {
    CRU: [[{"label": "Reception", "url": "https://x.io/hw/checklist/D05600300001/Reception/"}, {"label": "", "url": "https://edms.cern.ch/a"}],
          [{"label": "Frame", "url": "https://x.io/hw/shipment-image/abc-1/"}]],
    "D09900000001": [[{"label": "gone", "url": "https://a.io/gone"}], []]},   # a type no longer on the list
    "hidden": {CRU: ["Shipping"]}}
TABLE_ORGANIZER = {"name": "CRP work order", "organizer": True, "instructions": "Read **this** first.", "table": TABLE, "sections": []}
LIST = {"rows": [{"folder": True, "type": "", "label": "Anode", "level": 0}, {"type": CRU, "label": "CRU", "level": 1},
                 {"type": FEMB, "label": "", "level": 0}, {"type": CRU, "label": "CRU again", "level": 1}]}
RESOURCES = f"/hw/dev/status/{PTID}/resources/"
TABLE_PAGE = f"{RESOURCES}edit/"
CRU_FILES = [{"image_id": "q1", "image_name": f"Checklist_{CRU}_QC.json", "created": "2026-08-01T00:00:00"},
             {"image_id": "q2", "image_name": f"Checklist_{CRU}_Shipping.json", "created": "2026-08-01T00:00:00"},
             {"image_id": "q3", "image_name": f"Checklist_{CRU}_Assembly.json", "created": "2026-08-01T00:00:00", "comments": "[procedure]"}]


def _table_api(cfg=TABLE_ORGANIZER, lst=LIST, own=None):
    """The consortium type carries ``cfg`` as the checklist ``Reception``
    (marked as a table when it holds one) and its component list; the CRU
    two checklists and a procedure. ``own`` replaces the type's checklist
    rows."""
    api = _api(schema=cfg)
    if own is None:
        own = [{"image_id": "cl1", "image_name": f"Checklist_{PTID}_{NAME}.json", "created": "2026-08-01T00:00:00",
                "comments": "first" + checklistforms.comment_marks(cfg)}] if cfg else []
    listing = {PTID: own + ([{"image_id": "pl1", "image_name": f"Production_list_{PTID}.json", "created": "2026-08-01T00:00:00"}] if lst else []),
               CRU: CRU_FILES}
    api.get_component_type_images.return_value = None
    api.get_component_type_images.side_effect = lambda t: {"data": listing.get(t, [])}
    api.get_image_response.side_effect = lambda iid: mock.Mock(content=json.dumps(lst if iid == "pl1" else cfg).encode())
    api.post_component_type_image.return_value = {"status": "OK"}
    return api


def _editor_data(html):
    return json.loads(html.split('<script id="ot-data" type="application/json">')[1].split("</script>")[0])


class ResourcesTableTest(TestCase):
    """#231 (Hajime 2026-11-20, 2026-11-25): the Resources table's own
    columns — the component list's rows, columns the consortium names, a
    cell a list of label + URL, and the checklists and procedures left out
    of the page's two columns — stored in a checklist file without the rows, edited on a page
    of its own, shown in the Resources table."""

    URL = f"/hw/dev/checklist/{PTID}/{NAME}/"

    def setUp(self):
        from explore.models import HierarchyNode
        self.client.force_login(get_user_model().objects.create_user("t", "t@t.io", "pw"))
        HierarchyNode.objects.create(instance="dev", level=HierarchyNode.LEVEL_TYPE, project="D", system_id=81, subsystem_id=4,
                                     part_type_id=FEMB, name="FEMB FD1 SAMTEC version")

    def test_the_stored_form_is_cleaned(self):
        self.assertIsNone(checklistforms.clean_table(None))
        self.assertIsNone(checklistforms.clean_table({"cells": {}}))          # no columns: no table
        t = checklistforms.clean_table({"columns": ["A", None, " B "], "rows": ["not kept"], "cells": {
            CRU: [[{"label": " x ", "url": " https://a.io/1 "}]],                                                  # padded to the columns
            FEMB: [[{"url": "javascript:alert(1)"}, {"url": "ftp://a"}, {"label": "ok", "url": "http://b.io"}], "junk", [{"url": 5}]],
            "D00000000002": [[], [{"label": "", "url": "https://c.io/a b"}], []],                                   # a URL with a space is no link: nothing left, dropped
            "f:Anode": [[{"label": "x", "url": "https://a.io"}]],                                                   # not a type id
            "D00000000003": "junk"},
            "hidden": {CRU: ["Shipping", "", 5], FEMB: [], "f:Anode": ["x"], "D00000000003": "junk"}})
        self.assertEqual(t, {"columns": ["A", "", "B"], "cells": {
            CRU: [[{"label": "x", "url": "https://a.io/1"}], [], []],
            FEMB: [[{"label": "ok", "url": "http://b.io"}], [], []]},
            "hidden": {CRU: ["Shipping"]}})                                                                        # a type with nothing left out is not kept
        self.assertEqual(checklistforms.clean_table({"columns": []}), {"columns": [], "cells": {}, "hidden": {}})

    def test_the_schema_carries_the_table_and_a_types_cells(self):
        self.assertIsNone(checklistforms.normalize(ORGANIZER, NAME)["table"])
        t = checklistforms.normalize(TABLE_ORGANIZER, NAME)["table"]
        self.assertEqual(t["columns"], ["Checklists", "Drawings"])
        self.assertEqual([[k["viewer"] for k in c] for c in checklistforms.table_cells(t, CRU)], [[False, False], [True]])
        self.assertEqual(checklistforms.table_cells(t, FEMB), [[], []])     # nothing chosen for it

    def test_a_listing_knows_a_table_by_its_mark(self):
        rows = [{"image_id": "a", "image_name": f"Checklist_{PTID}_A.json", "created": "1", "comments": "why [table]"},
                {"image_id": "b", "image_name": f"Checklist_{PTID}_B.json", "created": "1", "comments": "plain"}]
        self.assertEqual([(r["name"], r["table"]) for r in checklistforms.available(None, PTID, rows=rows)], [("A", True), ("B", False)])

    # ---- the Resources page ----

    def test_the_resources_table_has_the_saved_columns_and_leaves_out_the_unticked_checklists(self):
        api = _table_api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(RESOURCES).content.decode()
        self.assertEqual(html.count('data-table="'), 1)                                            # one table: no table organizer under it
        self.assertIn('<thead><tr><th>Component\n<span class="ps-folds">', html)   # a tree: the fold icons sit in the first header cell (Chao 2026-12-03)
        self.assertIn("</span>\n</th><th>Type ID</th><th>QA/QC checklists</th><th>Procedures</th><th>Checklists</th><th>Drawings</th><th>Items / Exec summaries</th></tr></thead>", html)
        self.assertIn('<td class="cl-const" colspan="6"></td>', html)                              # the list's folder: a heading across them all
        self.assertIn(f'<td class="cl-const rs-list"><a href="/hw/dev/checklist/{CRU}/QC/" title="Pick the item to fill this checklist on">QC</a></td>', html)
        self.assertNotIn(f"/hw/dev/checklist/{CRU}/Shipping/", html)                               # unticked in the editor: not in the QA/QC column
        self.assertIn(f'<td class="cl-const rs-list"><a href="/hw/dev/checklist/{CRU}/Assembly/">Assembly</a></td>', html)   # Procedures: the page's own, whatever is saved (Chao 2026-11-25)
        self.assertIn('<a href="https://x.io/hw/checklist/D05600300001/Reception/" target="_blank" rel="noopener">Reception</a>', html)
        self.assertIn('<a href="https://edms.cern.ch/a" target="_blank" rel="noopener">https://edms.cern.ch/a</a>', html)   # no label: its URL
        self.assertIn('<a href="https://x.io/hw/shipment-image/abc-1/" data-lightbox>Frame</a>', html)                      # the image proxy: in the viewer, not a download
        self.assertEqual(html.count(">Reception</a>"), 2)                                          # the type is listed twice: the same links in both rows
        self.assertEqual(html.count('<td class="cl-const rs-list ps-none">—</td>'), 4)             # FEMB: no checklist, no procedure, nothing chosen
        self.assertNotIn("https://a.io/gone", html)                                                # off the list: not shown
        self.assertIn(f'href="{TABLE_PAGE}" title="Its columns of links, and what is left out of the first two">&#9998; Edit table</a>', html)
        self.assertNotIn("table organizer", html)
        self.assertEqual([c.args[0] for c in api.get_component_type_images.call_args_list].count(PTID), 1)   # the type listed once
        self.assertEqual(sorted(c.args[0] for c in api.get_image_response.call_args_list), ["cl1", "pl1"])   # the list and the table; nothing else opened

    def test_with_no_table_saved_it_shows_the_templates_empty_columns(self):
        api = _table_api(cfg=None)
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(RESOURCES).content.decode()
        self.assertIn("<th>QA/QC checklists</th><th>Procedures</th><th>Installation checklists</th><th>Shipping checklists</th><th>Items / Exec summaries</th>", html)
        self.assertIn(f'<a href="/hw/dev/checklist/{CRU}/QC/" title="Pick the item to fill this checklist on">QC</a>'
                      f'<a href="/hw/dev/checklist/{CRU}/Shipping/" title="Pick the item to fill this checklist on">Shipping</a></td>', html)   # nothing left out
        self.assertIn(f'<td class="cl-const rs-list"><a href="/hw/dev/checklist/{CRU}/Assembly/">Assembly</a></td>', html)   # ticked Procedure
        self.assertEqual(sorted(c.args[0] for c in api.get_image_response.call_args_list), ["pl1"])

    def test_the_newest_table_is_the_types_and_a_retired_one_is_not(self):
        api = _table_api(own=[
            {"image_id": "old", "image_name": f"Checklist_{PTID}_Old.json", "created": "2026-08-01T00:00:00", "comments": "[table]"},
            {"image_id": "new", "image_name": f"Checklist_{PTID}_New.json", "created": "2026-09-01T00:00:00", "comments": "[table]"},
            {"image_id": "gone", "image_name": f"Checklist_{PTID}_Gone.json", "created": "2026-10-01T00:00:00", "comments": "[retired] [table]"},
            {"image_id": "plain", "image_name": f"Checklist_{PTID}_Plain.json", "created": "2026-11-01T00:00:00", "comments": "an organizer of sections"}])
        files = {"pl1": LIST, "new": {**TABLE_ORGANIZER, "table": {"columns": ["Newest"], "cells": {}, "hidden": {CRU: ["Assembly"]}}}}
        api.get_image_response.side_effect = lambda iid: mock.Mock(content=json.dumps(files[iid]).encode())
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(RESOURCES).content.decode()
            edit = self.client.get(TABLE_PAGE).content.decode()
        self.assertIn("<th>QA/QC checklists</th><th>Procedures</th><th>Newest</th><th>Items / Exec summaries</th>", html)
        self.assertIn(f"Checklist_{PTID}_New.json", edit)
        self.assertNotIn(f"/hw/dev/checklist/{CRU}/Assembly/", html)                               # a procedure unticked in the editor: out of Procedures

    def test_the_page_follows_the_component_list(self):
        lst = {"rows": [{"type": FEMB, "label": "Boards", "level": 0}, {"type": CRU, "label": "", "level": 1}, {"type": "D00000000009", "label": "New part", "level": 0}]}
        m1, m2 = _mocked(_table_api(lst=lst))
        with m1, m2:
            html = self.client.get(RESOURCES).content.decode()
        self.assertLess(html.index(">Boards</a>"), html.index(f'data-t="{CRU}"'))                 # the list's new order and nesting
        self.assertIn(f'<tr data-level="1" data-t="{CRU}">', html)
        self.assertEqual(html.count(">Reception</a>"), 1)                                          # the links went with their type
        self.assertIn(">New part</a></th>", html)                                                  # a row added to the list: here, empty

    # ---- the file's own address ----

    def test_a_tables_own_address_opens_the_resources_page(self):
        m1, m2 = _mocked(_table_api())
        with m1, m2:
            r = self.client.get(self.URL)
        self.assertRedirects(r, RESOURCES, fetch_redirect_response=False)

    def test_an_organizer_of_sections_is_as_before(self):
        for cfg in (ORGANIZER, {**ORGANIZER, "table": TABLE}):                                     # a table riding with sections: the sections' page
            api = _api(schema=cfg)
            m1, m2 = _mocked(api)
            with m1, m2:
                html = self.client.get(self.URL).content.decode()
            self.assertIn("&#9998; Edit checklist</a>", html)
            self.assertNotIn("Edit table", html)
            self.assertNotIn("rs-table", html)
            self.assertIn('id="cl-outline"', html)
            self.assertNotIn('id="ex-layout" data-side-hidden', html)
            self.assertEqual(api.get_component_type_images.call_count, 1)                          # the component list is not read for it

    # ---- the editor ----

    def test_a_first_table_opens_with_the_template_and_each_types_checklists(self):
        api = _table_api(cfg=None)
        m1, m2 = _mocked(api)
        with m1, m2:
            r = self.client.get(TABLE_PAGE)
            html = r.content.decode()
        self.assertEqual(r.status_code, 200)
        self.assertTemplateUsed(r, "explore/production_resources_edit.html")
        data = _editor_data(html)
        self.assertEqual((data["columns"], data["cells"], data["hidden"]), (["Installation checklists", "Shipping checklists"], {}, {}))
        self.assertEqual(data["rows"], [
            {"type": "", "label": "Anode", "level": 0, "folder": True, "checklists": [], "procedures": []},
            {"type": CRU, "label": "CRU", "level": 1, "folder": False, "checklists": ["QC", "Shipping"], "procedures": ["Assembly"]},   # what the page fills, to tick
            {"type": FEMB, "label": "FEMB FD1 SAMTEC version", "level": 0, "folder": False, "checklists": [], "procedures": []},
            {"type": CRU, "label": "CRU again", "level": 1, "folder": False, "checklists": ["QC", "Shipping"], "procedures": ["Assembly"]}])
        self.assertNotIn('name="cl_name"', html)                                                   # a type has one table: no name to give
        self.assertIn('<button type="submit" class="es-btn primary">Save to HWDB</button>', html)
        self.assertIn('placeholder="reason — kept with this version"', html)
        self.assertIn(f'<a href="/hw/dev/plan-list/{PTID}/?next=', html)                           # the rows are changed in the list's editor
        self.assertIn(f'<a class="es-btn quiet" href="{RESOURCES}">Cancel</a>', html)
        self.assertNotIn("on the type in HWDB", html)                                              # no file yet

    def test_a_saved_table_opens_with_its_links_and_what_it_leaves_out(self):
        m1, m2 = _mocked(_table_api())
        with m1, m2:
            html = self.client.get(TABLE_PAGE).content.decode()
        data = _editor_data(html)
        self.assertEqual(data["columns"], ["Checklists", "Drawings"])
        self.assertEqual(data["cells"][CRU][1], [{"label": "Frame", "url": "https://x.io/hw/shipment-image/abc-1/"}])   # the stored form: nothing the page worked out
        self.assertEqual(data["hidden"], {CRU: ["Shipping"]})
        self.assertIn(f"Checklist_{PTID}_{NAME}.json", html)

    def test_no_component_list_no_table_to_edit(self):
        m1, m2 = _mocked(_table_api(cfg=None, lst=None))
        with m1, m2:
            html = self.client.get(TABLE_PAGE).content.decode()
            page = self.client.get(RESOURCES).content.decode()
        self.assertIn("No component list on this type yet", html)
        self.assertIn(f'<a href="/hw/dev/plan-list/{PTID}/?next=', html)
        self.assertNotIn('id="ot-form"', html)
        self.assertNotIn("Edit table</a>", page)

    def test_save_posts_a_first_table_as_resources_without_rows(self):
        api = _table_api(cfg=None)
        m1, m2 = _mocked(api)
        raw = {"columns": ["Shipping checklists"], "rows": [{"label": "x"}], "hidden": {CRU: ["Shipping"], FEMB: []},
               "cells": {CRU: [[{"label": "R", "url": "https://a.io/r"}, {"label": "bad", "url": "javascript:x"}]], FEMB: [[]]}}
        with m1, m2:
            r = self.client.post(TABLE_PAGE, {"table_json": json.dumps(raw), "reason": "first"})
        self.assertRedirects(r, RESOURCES, fetch_redirect_response=False)
        args = api.post_component_type_image.call_args
        self.assertEqual((args.args[0], args.args[2]), (PTID, f"Checklist_{PTID}_Resources.json"))
        self.assertEqual(args.kwargs["comments"], "first [table]")            # the reason, and the mark the Resources page finds it by
        self.assertEqual(json.loads(args.args[1].getvalue()), {
            "name": "Resources", "test_type_name": "", "item_fields": [], "sections": [], "organizer": True,
            "table": {"columns": ["Shipping checklists"], "cells": {CRU: [[{"label": "R", "url": "https://a.io/r"}]]}, "hidden": {CRU: ["Shipping"]}}})

    def test_save_goes_into_the_types_table_and_keeps_the_rest_of_the_file(self):
        api = _table_api(cfg={**TABLE_ORGANIZER, "procedure": True})
        m1, m2 = _mocked(api)
        with m1, m2:
            r = self.client.post(TABLE_PAGE, {"table_json": json.dumps({"columns": ["Only"], "cells": {FEMB: [[{"label": "", "url": "https://a.io/f"}]]}})})
        self.assertRedirects(r, RESOURCES, fetch_redirect_response=False)
        args = api.post_component_type_image.call_args
        self.assertEqual(args.args[2], f"Checklist_{PTID}_{NAME}.json")       # a table organizer saved before: the same file
        self.assertEqual(args.kwargs["comments"], "Resources table (Explorer) [procedure] [table]")
        saved = json.loads(args.args[1].getvalue())
        self.assertEqual((saved["name"], saved["instructions"], saved["procedure"]), ("CRP work order", "Read **this** first.", True))
        self.assertEqual(saved["table"], {"columns": ["Only"], "cells": {FEMB: [[{"label": "", "url": "https://a.io/f"}]]}, "hidden": {}})

    def test_save_refuses_a_taken_name_and_an_unreadable_table(self):
        api = _table_api(cfg=ORGANIZER, own=[{"image_id": "cl1", "image_name": f"Checklist_{PTID}_Resources.json", "created": "2026-08-01T00:00:00"}])
        m1, m2 = _mocked(api)
        with m1, m2:
            r = self.client.post(TABLE_PAGE, {"table_json": json.dumps({"columns": [], "cells": {}})}, follow=False)   # a checklist of that name, holding no table
        self.assertRedirects(r, TABLE_PAGE, fetch_redirect_response=False)
        api.post_component_type_image.assert_not_called()
        api = _table_api(cfg=None)
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(TABLE_PAGE, {"table_json": "{not json"})
            r = self.client.post(TABLE_PAGE, {"table_json": json.dumps({"cells": {}})}, follow=False)
        self.assertRedirects(r, TABLE_PAGE, fetch_redirect_response=False)
        api.post_component_type_image.assert_not_called()

    def test_a_saved_table_that_cannot_be_read_is_not_written_over(self):
        api = _table_api()
        api.get_image_response.side_effect = lambda iid: mock.Mock(content=json.dumps(LIST).encode() if iid == "pl1" else b"<html>502")
        m1, m2 = _mocked(api)
        with m1, m2:
            g = self.client.get(TABLE_PAGE)
            r = self.client.post(TABLE_PAGE, {"table_json": json.dumps({"columns": [], "cells": {}})})
        self.assertRedirects(g, RESOURCES, fetch_redirect_response=False)
        self.assertRedirects(r, RESOURCES, fetch_redirect_response=False)
        api.post_component_type_image.assert_not_called()

    def test_the_types_coordinator_roles_gate_it(self):
        # Chao 2026-12-05: a production table is its coordinators' — a role of the type that is no coordinator's does not open it
        api = _table_api()
        api.get_component_type.return_value = {"data": {"roles": [{"id": 34, "name": "FC_test"}, {"id": 23, "name": "HVS-coordinator"}]}}
        m1, m2 = _mocked(api)
        with mock.patch("explore.views._my_roles", return_value=[{"id": 34, "name": "FC_test"}]), m1, m2:
            html = self.client.get(TABLE_PAGE).content.decode()
            r = self.client.post(TABLE_PAGE, {"table_json": json.dumps(TABLE)})
        self.assertIn("The table is edited by its coordinators: an account with the HWDB role <b>HVS-coordinator</b>. Your account holds <b>FC_test</b>.", html)
        self.assertNotIn('id="ot-form"', html)
        self.assertEqual(r.status_code, 403)
        api.post_component_type_image.assert_not_called()
        with mock.patch("explore.views._my_roles", return_value=[{"id": 23, "name": "HVS-coordinator"}]), m1, m2:
            html = self.client.get(TABLE_PAGE).content.decode()
            self.client.post(TABLE_PAGE, {"table_json": json.dumps(TABLE)})
        self.assertIn('id="ot-form"', html)
        self.assertNotIn("banner-warn", html)
        self.assertIs(api.post_component_type_image.call_args.kwargs["production"], True)   # said to the client: the file's name is a checklist's

    def test_the_checklist_editor_keeps_a_table_and_its_mark(self):
        api = _table_api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(f"{CONFIG_PAGE}?name={NAME}").content.decode()
            self.client.post(CONFIG_PAGE, {"cl_name": NAME, "config_json": json.dumps(TABLE_ORGANIZER)})
        self.assertEqual(api.post_component_type_image.call_args.kwargs["comments"], "Consortium checklist schema (Explorer editor) [table]")
        self.assertIn("keptTable = cfg.table || null;", html)                 # what the editor does not edit rides through it
        self.assertIn("if (keptTable) cfg.table = keptTable;", html)
        self.assertIn(f'<a id="f-table" hidden href="{TABLE_PAGE}"', html)
