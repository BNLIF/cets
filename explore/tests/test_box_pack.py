"""Tests for packing a shipping box (issue #63): the box page's contents card
(unlink), the Add-items picker page, and the auto-assigning subcomponents
PATCH. Positions come from the type's connectors — users pick items, the
server picks slots. HWDB is mocked.

    python manage.py test explore
"""

from __future__ import annotations

from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from explore.models import HwdbComponentEvent, ShipmentItem

BOX = "D00599800007-00128"          # dev-curated shipping type
CHILD_TYPE = "D08100100004"         # dev LArASIC
DOC_TYPE = "D08100200001"
IN_BOX = f"{CHILD_TYPE}-00001"
GOOD = f"{CHILD_TYPE}-00002"
BAD_QC = f"{CHILD_TYPE}-00003"
PAGE = f"/hw/dev/part/{BOX}/"
PACK = f"/hw/dev/part/{BOX}/pack/"


def _api():
    api = mock.MagicMock()
    api.get_component.return_value = {"data": {
        "serial_number": "SN", "status": "Passed",
        "component_type": {"name": "Test Type 007"},
        "specifications": [{"DATA": {}}]}}
    api.get_component_type.return_value = {"status": "OK", "data": {
        "part_type_id": "D00599800007",
        "connectors": {"Slot 1": CHILD_TYPE, "Slot 2": CHILD_TYPE,
                       "Doc": DOC_TYPE}}}
    api.get_subcomponents.return_value = {"data": [
        {"part_id": IN_BOX, "type_name": "LArASIC",
         "functional_position": "Slot 1", "operation": "mount"}]}
    api.get_locations.return_value = {"data": []}
    api.get_images.return_value = {"data": []}
    api.get_test_types.return_value = {"data": []}
    api.get_tests.return_value = {"data": []}
    api.get_institutions.return_value = {"data": [
        {"id": 128, "name": "BNL", "country": {"code": "US"}}]}
    api.patch_subcomponents.return_value = {"status": "OK", "data": "Updated"}
    # The picker GET's enabled sweep pages the raw listing; unless a test
    # overrides this, it fails → a no-op (mirror flags untouched).
    api._make_request.side_effect = RuntimeError("no listing in tests")
    return api


def _mocked(api):
    return (mock.patch("explore.views.mint_for", return_value="bearer"),
            mock.patch("explore.views.FnalDbApiClient", return_value=api))


def _mirror_items():
    # Procedure-linkable statuses (120/110) — only those four are selectable
    # in the picker (#84); per-test overrides exercise the rest.
    HwdbComponentEvent.objects.create(
        instance="dev", part_type_id=CHILD_TYPE, part_id=IN_BOX,
        status="All passed", status_id=120,
        qaqc_uploaded=True, certified_qaqc=True)
    HwdbComponentEvent.objects.create(
        instance="dev", part_type_id=CHILD_TYPE, part_id=GOOD,
        status="All passed", status_id=120, institution="BNL",
        qaqc_uploaded=True, certified_qaqc=True)
    HwdbComponentEvent.objects.create(
        instance="dev", part_type_id=CHILD_TYPE, part_id=BAD_QC,
        status="", status_id=110, qaqc_uploaded=False, certified_qaqc=None)


class PackingCardRenderTest(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("k", "k@k.io", "pw")
        self.client.force_login(self.user)
        _mirror_items()

    def test_card_shows_slot_schema_occupants_and_add_items_link(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn("Packing", html)
        self.assertIn('value="Slot 1"', html)             # unlink button
        self.assertIn(f">{IN_BOX}</a>", html)             # occupant link
        self.assertIn("Slot 2", html)                     # empty slot listed too
        self.assertIn("pk-empty-slot", html)
        self.assertIn(CHILD_TYPE, html)                   # accepted type shown
        self.assertIn(DOC_TYPE, html)
        self.assertIn(f'href="{PACK}"', html)             # Add items… page link
        self.assertIn("2 of 3 positions free", html)

    @override_settings(HWDB_WRITE_INSTANCES=["dev"])
    def test_card_absent_on_prod_box_page(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get("/hw/part/D08120200001-00001/").content.decode()
        self.assertNotIn("Packing", html)
        # no packing card, so the box's own type is not read; its contents' types are, for the Assembly pane's dots
        self.assertNotIn(mock.call("D08120200001"), api.get_component_type.call_args_list)

    def test_item_page_shows_which_box_holds_it(self):
        HwdbComponentEvent.objects.filter(part_id=GOOD).update(parent_part_id=BOX)
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(f"/hw/dev/part/{GOOD}/").content.decode()
        self.assertIn("Inside", html)
        self.assertIn(f">{BOX}</a>", html)

    def test_item_page_prefers_live_container_over_mirror(self):
        api = _api()
        api.get_container.return_value = {"status": "OK", "data": [
            {"part_id": GOOD, "operation": "mount", "created": "2026-07-10T00:00:00",
             "functional_position": "My Sub Comp 2",
             "container": {"part_id": BOX,
                           "component_type": {"name": "Test Type 007"}}}]}
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(f"/hw/dev/part/{GOOD}/").content.decode()
        self.assertIn("Inside", html)
        self.assertIn(f">{BOX}</a>", html)
        self.assertIn("My Sub Comp 2", html)

    def test_item_page_offers_link_items_when_its_type_has_positions(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(f"/hw/dev/part/{GOOD}/").content.decode()
        self.assertIn(f'href="/hw/dev/part/{GOOD}/pack/">Link items…</a>', html)
        self.assertNotIn("<h2>Packing</h2>", html)          # no second card
        api.get_component_type.return_value = {"status": "OK", "data": {"connectors": {}}}
        with m1, m2:
            html = self.client.get(f"/hw/dev/part/{GOOD}/").content.decode()
        self.assertNotIn("Link items…", html)

    def test_item_page_without_a_box_shows_nothing(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(f"/hw/dev/part/{GOOD}/").content.decode()
        self.assertNotIn("In shipping box", html)

    def test_type_with_no_connectors_says_so(self):
        api = _api()
        api.get_component_type.return_value = {"status": "OK", "data": {"connectors": {}}}
        api.get_subcomponents.return_value = {"data": []}
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn("defines no functional positions", html)


class PackPageTest(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("k", "k@k.io", "pw")
        self.client.force_login(self.user)
        _mirror_items()

    def test_picker_groups_by_type_with_qc_flags(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PACK).content.decode()
        self.assertIn(f'value="{GOOD}"', html)            # pickable candidate
        self.assertIn(f'value="{BAD_QC}"', html)
        self.assertNotIn(f'value="{IN_BOX}"', html)       # already in the box
        self.assertIn("pk-qc-ok", html)                   # QC marks rendered
        self.assertIn("pk-qc-bad", html)
        # The two QC flags shown as separate columns (Hajime 2026-07-28).
        self.assertIn("<th>Uploaded</th>", html)
        self.assertIn("<th>Certified</th>", html)
        self.assertIn(DOC_TYPE, html)                     # second type group
        self.assertIn('name="manual"', html)              # add-by-PID box
        # per-type sync button targets that type's node sync endpoint
        self.assertIn(f'data-sync-url="/hw/dev/sync-tests/{CHILD_TYPE}/"', html)
        self.assertIn(f'data-sync-url="/hw/dev/sync-tests/{DOC_TYPE}/"', html)
        # both sync tiers offered: new-items only, and the full re-sync that
        # refreshes QC flags/status of already-mirrored items
        self.assertIn('data-mode="incremental"', html)
        self.assertIn('data-mode="components"', html)
        # each candidate links to its part page (new tab, next to the label)
        self.assertIn(f'class="pk-open" href="/hw/dev/part/{GOOD}/"', html)
        # uncurated type → header falls back to plain text, no dead link
        self.assertIn(f'<span class="mono">{CHILD_TYPE}</span>', html)

    def test_picker_groups_show_free_functional_positions(self):
        # Shippers reference sub-components by Functional Position name (#74):
        # each group lists the free positions its picks will land in. Slot 1
        # is occupied, so only Slot 2 (and Doc, in its own group) appear.
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PACK).content.decode()
        self.assertIn("Free positions:", html)
        self.assertIn('<span class="pk-pos">Slot 2</span>', html)
        self.assertIn('<span class="pk-pos">Doc</span>', html)
        self.assertNotIn('<span class="pk-pos">Slot 1</span>', html)  # occupied

    def test_items_inside_another_box_are_hidden(self):
        HwdbComponentEvent.objects.filter(part_id=GOOD).update(
            parent_part_id="D00599800007-00150")
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PACK).content.decode()
        self.assertNotIn(f'value="{GOOD}"', html)   # packed elsewhere → hidden
        self.assertIn(f'value="{BAD_QC}"', html)    # still free → offered

    def test_not_yet_enabled_items_are_hidden(self):
        HwdbComponentEvent.objects.filter(part_id=GOOD).update(enabled=False)
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PACK).content.decode()
        self.assertNotIn(f'value="{GOOD}"', html)   # unapproved → hidden
        self.assertIn(f'value="{BAD_QC}"', html)    # enabled unknown → offered

    def test_get_sweeps_enabled_flags_live(self):
        # A stale mirror offered items HWDB refuses at write time ("not yet
        # available"). The picker GET now runs one enabled=false listing per
        # child type and stamps the mirror's flags before rendering.
        api = _api()
        api._make_request.side_effect = None
        api._make_request.return_value = {
            "data": [{"part_id": BAD_QC}], "pagination": {"pages": 1}}
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PACK).content.decode()
        self.assertNotIn(f'value="{BAD_QC}"', html)  # disabled upstream → hidden
        self.assertIn(f'value="{GOOD}"', html)
        flags = dict(HwdbComponentEvent.objects.filter(
            part_type_id=CHILD_TYPE).values_list("part_id", "enabled"))
        self.assertEqual(flags, {IN_BOX: True, GOOD: True, BAD_QC: False})

    def test_get_sweeps_parents_live(self):
        # HWDB refused D00599800003-00012 ("already in use — inside another
        # box") because the mirror's parent link was stale: the picker GET
        # re-stamps parent_part_id from the type's full listing rows.
        api = _api()

        def listing(method, path, params=None):
            if (params or {}).get("enabled") == "false":
                return {"data": [], "pagination": {"pages": 1}}
            return {"data": [
                {"part_id": GOOD, "parent_part_id": "D00599800001-00010",
                 "status": {"id": 120, "name": "QA/QC Tests - Passed All"}},
                {"part_id": BAD_QC}], "pagination": {"pages": 1}}
        api._make_request.side_effect = listing
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PACK).content.decode()
        self.assertNotIn(f'value="{GOOD}"', html)   # boxed elsewhere → hidden
        self.assertIn(f'value="{BAD_QC}"', html)
        row = HwdbComponentEvent.objects.get(part_id=GOOD)
        self.assertEqual(row.parent_part_id, "D00599800001-00010")
        self.assertEqual(row.status, "QA/QC Tests - Passed All")
        self.assertEqual(row.status_id, 120)
        # A row with no status in the listing keeps its mirrored one.
        self.assertEqual(HwdbComponentEvent.objects.get(part_id=IN_BOX).status,
                         "All passed")

    def test_failed_sweep_keeps_the_mirror_as_is(self):
        api = _api()  # _make_request raises → the sweep is a no-op
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PACK).content.decode()
        self.assertIn(f'value="{BAD_QC}"', html)     # unknown still passes
        self.assertIsNone(
            HwdbComponentEvent.objects.get(part_id=GOOD).enabled)

    def test_default_lists_only_procedure_linkable_statuses(self):
        # #84: the default view keeps the clutter down — just the four
        # statuses the Shipping Procedure allows to be linked (100/110/120/
        # 140); legacy and NULL-status rows hide until "show all items".
        HwdbComponentEvent.objects.filter(part_id=GOOD).update(
            status="Permanently Unavailable", status_id=3)   # obsolete id
        HwdbComponentEvent.objects.create(
            instance="dev", part_type_id=CHILD_TYPE,
            part_id=f"{CHILD_TYPE}-00004", status="")        # status_id NULL
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PACK).content.decode()
        self.assertNotIn(f'href="/hw/dev/part/{GOOD}/"', html)   # hidden
        self.assertNotIn(f"{CHILD_TYPE}-00004", html)            # NULL hidden
        self.assertIn(f'value="{BAD_QC}"', html)                 # 110 stays
        self.assertIn('id="pk-show-all"', html)                  # the toggle
        self.assertNotIn('<input type="hidden" name="show_all"',
                         html)                                   # off = no state field

    def test_show_all_lists_the_rest_display_only(self):
        # #84 (Hajime 2026-07-29): with the toggle on, every free item is
        # shown, but only the procedure's four statuses get a checkbox —
        # legacy/unknown/NULL rows are display-only.
        HwdbComponentEvent.objects.filter(part_id=GOOD).update(
            status="Permanently Unavailable", status_id=3)   # obsolete id
        HwdbComponentEvent.objects.create(
            instance="dev", part_type_id=CHILD_TYPE,
            part_id=f"{CHILD_TYPE}-00004", status="")        # status_id NULL
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(f"{PACK}?show_all=1").content.decode()
        self.assertNotIn(f'value="{GOOD}"', html)             # no checkbox…
        self.assertIn(f'href="/hw/dev/part/{GOOD}/"', html)   # …but listed
        self.assertNotIn(f'value="{CHILD_TYPE}-00004"', html)  # NULL: display-only
        self.assertIn(f"{CHILD_TYPE}-00004", html)
        self.assertIn(f'value="{BAD_QC}"', html)              # 110 pickable
        self.assertIn('class="pk-noadd"', html)
        # Obsolete ids display as Unknown BY ID — id 3 shares its name with
        # the modern id 170, so the raw name must not leak through.
        self.assertNotIn("Permanently Unavailable", html)
        self.assertIn("<td>Unknown</td>", html)
        # State survives htmx swaps: checkbox re-renders checked, and every
        # form carries the hidden field so POST re-renders keep the mode.
        self.assertIn("checked", html)
        self.assertIn('<input type="hidden" name="show_all" value="1">', html)

    def test_add_keeps_show_all_mode(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.post(
                PACK, {"pid": [GOOD], "show_all": "1"},
                HTTP_HX_REQUEST="true").content.decode()
        self.assertIn("Added 1 item(s)", html)
        self.assertIn('<input type="hidden" name="show_all" value="1">', html)

    def test_uncertified_items_stay_listed(self):
        # certified_qaqc does NOT gate packing (an uncertified FEB was found
        # linked in a dev box) — the picker must not hide these.
        HwdbComponentEvent.objects.filter(part_id=GOOD).update(certified_qaqc=False)
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PACK).content.decode()
        self.assertIn(f'value="{GOOD}"', html)

    def test_htmx_get_returns_body_partial(self):
        # The scan poller refreshes the two-column body after a phone scan
        # lands in the box — a cheap partial, no sweeps. Its ?added= pids
        # get the highlight class in the contents table.
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(f"{PACK}?added={IN_BOX}",
                                   HTTP_HX_REQUEST="true").content.decode()
        self.assertIn('id="pk-body"', html)
        self.assertNotIn("<html", html)
        self.assertIn('class="pk-added"', html)
        api._make_request.assert_not_called()  # no listing sweeps

    @override_settings(HWDB_WRITE_INSTANCES=["dev"])
    def test_picker_is_forbidden_on_prod(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            resp = self.client.get("/hw/part/D08120200001-00001/pack/")
        self.assertEqual(resp.status_code, 403)


class PackPostTest(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("k", "k@k.io", "pw")
        self.client.force_login(self.user)
        _mirror_items()

    def test_add_auto_assigns_a_free_slot_and_sends_complete_dict(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            resp = self.client.post(PACK, {"pid": [GOOD]})
        self.assertRedirects(resp, PAGE, fetch_redirect_response=False)
        api.patch_subcomponents.assert_called_once_with(BOX, {
            "component": {"part_id": BOX},
            "subcomponents": {"Slot 1": IN_BOX, "Slot 2": GOOD, "Doc": None}})
        self.assertTrue(ShipmentItem.for_instance("dev").filter(part_id=BOX).exists())
        # refresh_box stamped the member's parent (mocked manifest re-fetch)
        row = HwdbComponentEvent.for_instance("dev").get(part_id=IN_BOX)
        self.assertEqual(row.parent_part_id, BOX)

    def test_positions_fill_in_number_order(self):
        # HWDB sends the names in text order, FEMB 10 before FEMB 2
        api = _api()
        api.get_component_type.return_value["data"]["connectors"] = {
            "FEMB 1": CHILD_TYPE, "FEMB 10": CHILD_TYPE, "FEMB 2": CHILD_TYPE}
        api.get_subcomponents.return_value["data"][0]["functional_position"] = "FEMB 1"
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PACK).content.decode()
            self.client.post(PACK, {"pid": [GOOD]})
        self.assertLess(html.index('<span class="pk-pos">FEMB 2</span>'), html.index('<span class="pk-pos">FEMB 10</span>'))
        self.assertEqual(api.patch_subcomponents.call_args.args[1]["subcomponents"],
                         {"FEMB 1": IN_BOX, "FEMB 2": GOOD, "FEMB 10": None})

    def test_already_in_use_rejection_reads_cleanly(self):
        import requests as _rq
        resp = mock.Mock()
        resp.json.return_value = {
            "data": "The component 'D00599800003-00044' is already in use",
            "status": "ERROR"}
        api = _api()
        api.patch_subcomponents.side_effect = _rq.exceptions.HTTPError(
            "404 NOT FOUND for …/subcomponents: {…}", response=resp)
        api.get_container.return_value = {"status": "OK", "data": [
            {"part_id": GOOD, "operation": "mount", "created": "2026-07-10T00:00:00",
             "container": {"part_id": "D00599800005-00003",
                           "component_type": {"name": "Test Type 005"}}}]}
        m1, m2 = _mocked(api)
        with m1, m2:
            page = self.client.post(PACK, {"pid": [GOOD]}, follow=True)
        html = page.content.decode()
        self.assertIn("was not added", html)
        self.assertIn("is already in use", html)
        self.assertIn("it is inside D00599800005-00003", html)  # from /container
        self.assertNotIn("404 NOT FOUND", html)   # raw dump replaced by detail

    def test_refusal_without_a_parent_reports_hwdb_status_flags(self):
        import requests as _rq
        resp = mock.Mock()
        resp.json.return_value = {
            "data": f"Component '{GOOD}' is not yet available", "status": "ERROR"}
        api = _api()
        api.patch_subcomponents.side_effect = _rq.exceptions.HTTPError(
            "404", response=resp)
        api.get_container.return_value = {"status": "OK", "data": []}
        api.get_component_status.return_value = {"status": "OK", "data": {
            "status": {"id": 1, "name": "Available"}, "enabled": False}}
        m1, m2 = _mocked(api)
        with m1, m2:
            page = self.client.post(PACK, {"pid": [GOOD]}, follow=True)
        html = page.content.decode()
        self.assertIn("is not yet available", html)
        self.assertIn("HWDB status: status=Available, enabled=False", html)

    def test_one_refused_item_does_not_block_the_rest(self):
        import requests as _rq
        DOC = f"{DOC_TYPE}-00009"
        resp = mock.Mock()
        resp.json.return_value = {
            "data": f"The component '{GOOD}' is already in use", "status": "ERROR"}
        api = _api()
        api.patch_subcomponents.side_effect = [
            _rq.exceptions.HTTPError("404", response=resp),   # GOOD refused
            {"status": "OK", "data": "Updated"},              # DOC lands
        ]
        m1, m2 = _mocked(api)
        with m1, m2:
            page = self.client.post(PACK, {"pid": [GOOD], "manual": DOC},
                                    follow=True)
        html = page.content.decode()
        self.assertIn(f"Added 1 item(s): {DOC}", html)
        self.assertIn(f"{GOOD} was not added", html)
        # The second PATCH must not carry the refused item.
        second = api.patch_subcomponents.call_args_list[1].args[1]
        self.assertEqual(second["subcomponents"],
                         {"Slot 1": IN_BOX, "Slot 2": None, "Doc": DOC})

    def test_disallowed_status_is_refused_locally(self):
        # HWDB's REST API doesn't enforce the procedure's four-statuses rule
        # (2026-07-29 probe; Web UI does, fix requested) — the add path
        # checks the mirrored status itself (#84), so tampered checkboxes
        # and typed/scanned PIDs are covered too.
        HwdbComponentEvent.objects.filter(part_id=GOOD).update(
            status="QA/QC Tests - Non-conforming", status_id=130)
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            page = self.client.post(PACK, {"pid": [GOOD]}, follow=True)
        html = page.content.decode()
        api.patch_subcomponents.assert_not_called()
        self.assertIn(f"{GOOD} was not added", html)
        self.assertIn("not one the Shipping Procedure allows", html)

    def test_null_status_add_passes_through_for_hwdb_to_arbitrate(self):
        # The picker shows NULL-status rows display-only (Re-sync fetches
        # the status), but an explicit typed/scanned add still goes to HWDB.
        HwdbComponentEvent.objects.filter(part_id=GOOD).update(status_id=None)
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(PACK, {"manual": GOOD})
        api.patch_subcomponents.assert_called_once()

    def test_manual_pids_work_like_picked_ones(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(PACK, {"manual": f" {GOOD} "})
        payload = api.patch_subcomponents.call_args.args[1]
        self.assertEqual(payload["subcomponents"]["Slot 2"], GOOD)

    def test_position_accepting_several_types_takes_either(self):
        """#210: HWDB's v1 record lists a position's several types joined
        with commas; an item of any of them lands there, and one pick takes
        the position for the batch."""
        api = _api()
        api.get_component_type.return_value["data"]["connectors"] = {
            "Slot 1": CHILD_TYPE, "Any": f"{DOC_TYPE},{CHILD_TYPE}"}
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(PACK, {"pid": [GOOD]})
            api.patch_subcomponents.assert_called_once_with(BOX, {
                "component": {"part_id": BOX},
                "subcomponents": {"Slot 1": IN_BOX, "Any": GOOD}})
            api.patch_subcomponents.reset_mock()
            resp = self.client.post(PACK, {"pid": [GOOD, BAD_QC]}, follow=True)
        api.patch_subcomponents.assert_not_called()
        self.assertIn("No free positions left", resp.content.decode())

    def test_more_items_than_free_slots_is_rejected(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            resp = self.client.post(PACK, {"pid": [GOOD, BAD_QC]}, follow=True)
        api.patch_subcomponents.assert_not_called()
        self.assertIn("No free positions left", resp.content.decode())

    def test_type_without_positions_is_rejected(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            resp = self.client.post(PACK, {"manual": "D05700200099-00007"}, follow=True)
        api.patch_subcomponents.assert_not_called()
        self.assertIn("no positions for", resp.content.decode())

    def test_item_already_in_the_box_is_rejected(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            resp = self.client.post(PACK, {"pid": [IN_BOX]}, follow=True)
        api.patch_subcomponents.assert_not_called()
        self.assertIn("already in this box", resp.content.decode())

    def test_malformed_pid_is_rejected(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            resp = self.client.post(PACK, {"manual": "not-a-pid"}, follow=True)
        api.patch_subcomponents.assert_not_called()
        self.assertIn("doesn’t look like a PID", resp.content.decode())

    def test_nothing_picked_is_rejected(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            resp = self.client.post(PACK, {}, follow=True)
        api.patch_subcomponents.assert_not_called()
        self.assertIn("Pick at least one item", resp.content.decode())

    def test_unlink_empties_only_that_position(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            resp = self.client.post(PACK, {"unlink": "Slot 1"}, follow=True)
        api.patch_subcomponents.assert_called_once_with(BOX, {
            "component": {"part_id": BOX},
            "subcomponents": {"Slot 1": None, "Slot 2": None, "Doc": None}})
        self.assertIn(f"Unlinked {IN_BOX}", resp.content.decode())

    def test_unlink_empty_position_is_rejected(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            resp = self.client.post(PACK, {"unlink": "Slot 2"}, follow=True)
        api.patch_subcomponents.assert_not_called()
        self.assertIn("nothing to unlink", resp.content.decode())

    @override_settings(HWDB_WRITE_INSTANCES=["dev"])
    def test_prod_is_forbidden(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            prod = self.client.post("/hw/part/D08120200001-00001/pack/",
                                    {"pid": [GOOD]})
        self.assertEqual(prod.status_code, 403)
        api.patch_subcomponents.assert_not_called()

    def test_any_item_with_positions_links_on_the_same_page(self):
        """#136: a non-shipping item whose type defines positions gets the
        page with "item" wording and stamps the mirror parent itself."""
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get("/hw/dev/part/D05700200099-00007/pack/").content.decode()
            self.assertIn("Link items into", html)
            self.assertIn("Add to item", html)
            self.assertIn("In the item", html)
            self.assertNotIn("Add to box", html)
            self.assertIn("Re-sync to refresh", html)       # mirror-only availability, no sweep
            api._make_request.assert_not_called()
            r = self.client.post("/hw/dev/part/D05700200099-00007/pack/", {"pid": [GOOD]})
        self.assertEqual(r.status_code, 302)
        api.patch_subcomponents.assert_called_once()
        self.assertEqual(HwdbComponentEvent.objects.get(part_id=GOOD).parent_part_id,
                         "D05700200099-00007")
        api.get_locations.assert_not_called()          # no shipment row to refresh

    def test_place_into_a_specific_position(self):
        """#136 (Chao): F1/B2 of one type aren't interchangeable — the
        contents pane links a typed PID into exactly that position."""
        api = _api()
        m1, m2 = _mocked(api)
        item = "/hw/dev/part/D05700200099-00007/pack/"
        with m1, m2:
            html = self.client.get(item).content.decode()
            self.assertIn('name="pid-Slot 2"', html)                      # empty → Link here
            self.assertIn('name="place" value="Slot 2"', html)
            self.assertIn('name="to-Slot 1"', html)                       # filled → move to…
            self.assertIn("<option>Slot 2</option>", html)
            self.assertNotIn("<option>Doc</option>", html)                # other type
            r = self.client.post(item, {"place": "Slot 2", "pid-Slot 2": GOOD}, follow=True)
        api.patch_subcomponents.assert_called_once_with("D05700200099-00007", {
            "component": {"part_id": "D05700200099-00007"},
            "subcomponents": {"Slot 1": IN_BOX, "Slot 2": GOOD, "Doc": None}})
        self.assertIn(f"Linked {GOOD} into “Slot 2”", r.content.decode())

    def test_place_refuses_wrong_type_and_occupied_positions(self):
        api = _api()
        m1, m2 = _mocked(api)
        item = "/hw/dev/part/D05700200099-00007/pack/"
        with m1, m2:
            r1 = self.client.post(item, {"place": "Doc", "pid-Doc": GOOD}, follow=True)
            r2 = self.client.post(item, {"place": "Slot 1", "pid-Slot 1": GOOD}, follow=True)
            r3 = self.client.post(item, {"place": "Slot 2", "pid-Slot 2": ""}, follow=True)
        self.assertIn(f"“Doc” takes {DOC_TYPE} items", r1.content.decode())
        self.assertIn(f"“Slot 1” already holds {IN_BOX}", r2.content.decode())
        self.assertIn("Type a PID first", r3.content.decode())
        api.patch_subcomponents.assert_not_called()

    def test_move_between_positions(self):
        api = _api()
        m1, m2 = _mocked(api)
        item = "/hw/dev/part/D05700200099-00007/pack/"
        with m1, m2:
            r = self.client.post(item, {"move": "Slot 1", "to-Slot 1": "Slot 2"}, follow=True)
        api.patch_subcomponents.assert_called_once_with("D05700200099-00007", {
            "component": {"part_id": "D05700200099-00007"},
            "subcomponents": {"Slot 1": None, "Slot 2": IN_BOX, "Doc": None}})
        self.assertIn(f"Moved {IN_BOX} from “Slot 1” to “Slot 2”", r.content.decode())
        self.assertEqual(HwdbComponentEvent.objects.get(part_id=IN_BOX).parent_part_id,
                         "D05700200099-00007")

    def test_box_page_keeps_auto_assign_only(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PACK).content.decode()
        self.assertNotIn('name="place"', html)
        self.assertNotIn("move to…", html)

    def test_item_without_positions_is_forbidden(self):
        api = _api()
        api.get_component_type.return_value = {"status": "OK", "data": {"connectors": {}}}
        m1, m2 = _mocked(api)
        with m1, m2:
            r = self.client.get("/hw/dev/part/D05700200099-00007/pack/")
        self.assertEqual(r.status_code, 403)

    def test_picker_shows_box_contents_column(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PACK).content.decode()
        self.assertIn("pk-contents", html)
        self.assertIn("1 of 3 positions filled", html)
        self.assertIn(f">{IN_BOX}</a>", html)             # occupant linked
        self.assertIn("pk-slot-empty", html)              # free slots listed too
        self.assertIn("<th>Type</th>", html)              # type name column
        self.assertIn(f"<td>{CHILD_TYPE}</td>", html)     # uncurated → id fallback

    def test_htmx_add_rerenders_the_body_in_place(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            resp = self.client.post(PACK, {"pid": [GOOD]}, HTTP_HX_REQUEST="true")
        self.assertEqual(resp.status_code, 200)           # partial, not redirect
        html = resp.content.decode()
        self.assertIn('id="pk-body"', html)
        self.assertIn("Added 1 item(s)", html)            # flash inline
        self.assertIn("2 of 3 positions filled", html)
        self.assertIn(f">{GOOD}</a>", html)               # now in the box column
        self.assertIn('class="pk-added"', html)           # …highlighted
        self.assertNotIn(f'value="{GOOD}"', html)         # no longer a candidate

    def test_contents_pane_offers_unlink(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(PACK).content.decode()
        self.assertIn('name="unlink" value="Slot 1"', html)   # occupied slot
        self.assertNotIn('name="unlink" value="Slot 2"', html)  # empty slot

    def test_htmx_unlink_rerenders_the_body_in_place(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            resp = self.client.post(PACK, {"unlink": "Slot 1"},
                                    HTTP_HX_REQUEST="true")
        api.patch_subcomponents.assert_called_once_with(BOX, {
            "component": {"part_id": BOX},
            "subcomponents": {"Slot 1": None, "Slot 2": None, "Doc": None}})
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode()
        self.assertIn('id="pk-body"', html)
        self.assertIn(f"Unlinked {IN_BOX}", html)
        self.assertIn("0 of 3 positions filled", html)

    def test_htmx_rejection_rerenders_with_the_error(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            resp = self.client.post(PACK, {"manual": "not-a-pid"},
                                    HTTP_HX_REQUEST="true")
        api.patch_subcomponents.assert_not_called()
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode()
        self.assertIn('id="pk-body"', html)
        self.assertIn("doesn’t look like a PID", html)
        self.assertIn("1 of 3 positions filled", html)    # state unchanged

    def test_app_level_error_surfaces_on_the_picker(self):
        api = _api()
        api.patch_subcomponents.return_value = {
            "status": "ERROR", "data": "subcomponent already attached elsewhere"}
        m1, m2 = _mocked(api)
        with m1, m2:
            resp = self.client.post(PACK, {"pid": [GOOD]}, follow=True)
        html = resp.content.decode()
        self.assertIn(f"{GOOD} was not added", html)
        self.assertIn("already attached elsewhere", html)


FLANGE = "Z00100300037-00005"
CABLE_TYPE = "Z00100300035"
CABLE = f"{CABLE_TYPE}-00002"
OTHER_CABLE = f"{CABLE_TYPE}-00003"
FLANGE_PACK = f"/hw/dev/part/{FLANGE}/pack/"


def _cable_api():
    """A flange with one cable end linked ("Cold FC Bot" ← CABLE's
    Flange:7), as dev answers since 2026-11-20 once the client has taken
    the country / institution codes off."""
    api = _api()
    types = {
        "Z00100300037": {"category": "generic", "connectors": {
            "Cold FC Bot": CABLE_TYPE, "Cold FC Top": CABLE_TYPE, "Side": CHILD_TYPE}},
        CABLE_TYPE: {"category": "cable", "connectors": {
            "Flange:7": None, "Flange:8": None, "Other:1": None}},
    }
    rows = {
        FLANGE: [{"part_id": f"{CABLE}.Flange:7", "type_name": "Bundle",
                  "functional_position": "Cold FC Bot", "operation": "mount"}],
        CABLE: [{"part_id": f"{FLANGE}.Cold FC Bot", "type_name": "Flange",
                 "cable_connector": "Flange:7", "operation": "mount"}],
    }
    api.get_component_type.side_effect = lambda t: {"status": "OK", "data": types.get(
        t, {"category": "generic", "connectors": {}})}
    api.get_subcomponents.side_effect = lambda p: {"data": rows.get(p, [])}
    return api


class CableLinkTest(TestCase):
    """#224: a cable end is written and kept as ``<PID>.<END>:<n>``; a cable
    linked by its plain PID makes the item its bundle / tray."""

    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("k", "k@k.io", "pw"))
        _mirror_items()
        for pid in (CABLE, OTHER_CABLE):
            HwdbComponentEvent.objects.create(
                instance="dev", part_type_id=CABLE_TYPE, part_id=pid, status_id=120,
                qaqc_uploaded=True, certified_qaqc=True)

    def _post(self, data, api=None, **extra):
        api = api or _cable_api()
        m1, m2 = _mocked(api)
        with m1, m2:
            return api, self.client.post(FLANGE_PACK, data, **extra)

    def _sent(self, api):
        api.patch_subcomponents.assert_called_once()
        return api.patch_subcomponents.call_args.args[1]["subcomponents"]

    def test_adding_another_item_sends_the_cable_end_back_whole(self):
        api, _ = self._post({"pid": [GOOD]})
        self.assertEqual(self._sent(api), {
            "Cold FC Bot": f"{CABLE}.Flange:7", "Cold FC Top": None, "Side": GOOD})

    def test_unlinking_another_item_sends_the_cable_end_back_whole(self):
        api = _cable_api()
        rows = api.get_subcomponents(FLANGE)["data"] + [
            {"part_id": GOOD, "functional_position": "Side", "operation": "mount"}]
        api.get_subcomponents.side_effect = lambda p: {"data": rows if p == FLANGE else []}
        api, _ = self._post({"unlink": "Side"}, api)
        self.assertEqual(self._sent(api), {
            "Cold FC Bot": f"{CABLE}.Flange:7", "Cold FC Top": None, "Side": None})

    def test_a_scan_sends_the_cable_end_back_whole(self):
        api = _cable_api()
        m1, m2 = _mocked(api)
        with m1, m2:
            body = self.client.post("/hw/dev/scan/submit/", {"text": GOOD, "box": FLANGE}).json()
        self.assertTrue(body["ok"], body)
        self.assertEqual(self._sent(api), {
            "Cold FC Bot": f"{CABLE}.Flange:7", "Cold FC Top": None, "Side": GOOD})

    def test_moving_a_cable_end_keeps_the_end(self):
        api, r = self._post({"move": "Cold FC Bot", "to-Cold FC Bot": "Cold FC Top"}, follow=True)
        self.assertEqual(self._sent(api), {
            "Cold FC Bot": None, "Cold FC Top": f"{CABLE}.Flange:7", "Side": None})
        self.assertIn(f"Moved {CABLE}.Flange:7 from “Cold FC Bot” to “Cold FC Top”", r.content.decode())

    def test_a_cable_typed_at_a_position_is_asked_for_its_end(self):
        api, r = self._post({"place": "Cold FC Top", "pid-Cold FC Top": CABLE}, HTTP_HX_REQUEST="true")
        api.patch_subcomponents.assert_not_called()
        html = r.content.decode()
        self.assertIn('name="end-Cold FC Top"', html)
        self.assertIn(f'name="pid-Cold FC Top" value="{CABLE}"', html)
        self.assertIn('<option value="Flange:7" disabled>Flange:7 · in use</option>', html)
        self.assertIn('<option value="Flange:8">Flange:8</option>', html)
        self.assertIn('<option value="*">No END — bundle / tray</option>', html)

    def test_a_cable_picked_in_the_list_is_linked_in_one_step(self):
        """Chao 2026-11-20: the list's cable, the position and the END are
        chosen together under the list — nothing to type at the position."""
        api, r = self._post({"place": "Cold FC Top", "place_pid": CABLE, "end": "Flange:8"},
                            HTTP_HX_REQUEST="true")
        self.assertEqual(self._sent(api), {
            "Cold FC Bot": f"{CABLE}.Flange:7", "Cold FC Top": f"{CABLE}.Flange:8", "Side": None})
        self.assertIn(f"Linked {CABLE}.Flange:8 into “Cold FC Top”", r.content.decode())

    def test_a_cable_picked_in_the_list_without_an_end_is_asked_at_the_position(self):
        api, r = self._post({"place": "Cold FC Top", "place_pid": CABLE}, HTTP_HX_REQUEST="true")
        api.patch_subcomponents.assert_not_called()
        html = r.content.decode()
        self.assertIn('name="end-Cold FC Top"', html)
        self.assertIn(f'name="pid-Cold FC Top" value="{CABLE}"', html)

    def test_a_cable_is_not_given_the_first_free_position(self):
        """Ticked candidates, Add by PID and a phone scan pick the position
        themselves — which END they could not say."""
        api, r = self._post({"manual": CABLE}, follow=True)
        self.assertIn(f"{CABLE} was not added — a cable is linked at a position", r.content.decode())
        m1, m2 = _mocked(api)
        with m1, m2:
            body = self.client.post("/hw/dev/scan/submit/", {"text": CABLE, "box": FLANGE}).json()
        self.assertFalse(body["ok"])
        self.assertIn("a cable is linked at a position", body["message"])
        api.patch_subcomponents.assert_not_called()

    def test_the_chosen_end_is_written_as_a_cable_end_ref(self):
        api, r = self._post({"place": "Cold FC Top", "pid-Cold FC Top": CABLE,
                             "end-Cold FC Top": "Flange:8"}, HTTP_HX_REQUEST="true")
        self.assertEqual(self._sent(api), {
            "Cold FC Bot": f"{CABLE}.Flange:7", "Cold FC Top": f"{CABLE}.Flange:8", "Side": None})
        html = r.content.decode()
        self.assertIn(f"Linked {CABLE}.Flange:8 into “Cold FC Top”", html)
        self.assertIn('<span class="pk-conn" title="Cable end · END name : connector #">.Flange:8</span>', html)
        # connected at an END is not inside: the mirror keeps the cable free
        self.assertEqual(HwdbComponentEvent.objects.get(part_id=CABLE).parent_part_id, "")

    def test_no_end_links_the_plain_pid_and_the_item_is_its_parent(self):
        api, r = self._post({"place": "Cold FC Top", "pid-Cold FC Top": OTHER_CABLE,
                             "end-Cold FC Top": "*"}, follow=True)
        self.assertEqual(self._sent(api), {
            "Cold FC Bot": f"{CABLE}.Flange:7", "Cold FC Top": OTHER_CABLE, "Side": None})
        self.assertEqual(HwdbComponentEvent.objects.get(part_id=OTHER_CABLE).parent_part_id, FLANGE)
        self.assertEqual(HwdbComponentEvent.objects.get(part_id=CABLE).parent_part_id, "")

    def test_an_end_the_cable_does_not_have_is_not_sent(self):
        api, r = self._post({"place": "Cold FC Top", "pid-Cold FC Top": CABLE,
                             "end-Cold FC Top": "Nope:1"}, follow=True)
        api.patch_subcomponents.assert_not_called()
        self.assertIn(f"{CABLE} has no “Nope:1”", r.content.decode())

    def test_hwdbs_refusal_of_an_end_is_shown_as_it_comes(self):
        import requests as _rq
        refusal = (f"The component '{CABLE}-US186.Flange:7' is already in use in "
                   f"'{FLANGE}-US186/Cold FC Bot'")
        resp = mock.Mock()
        resp.json.return_value = {"data": refusal, "status": "ERROR"}
        api = _cable_api()
        api.patch_subcomponents.side_effect = _rq.exceptions.HTTPError("409", response=resp)
        api, r = self._post({"place": "Cold FC Top", "pid-Cold FC Top": CABLE,
                             "end-Cold FC Top": "Flange:8"}, api, follow=True)
        from django.utils.html import escape
        self.assertIn(escape(f"{CABLE}.Flange:8 was not linked — {refusal}"), r.content.decode())
        api.get_container.assert_not_called()

    def test_page_shows_the_end_and_still_offers_the_connected_cable(self):
        from explore.models import HierarchyNode as H
        H.objects.create(instance="dev", level=H.LEVEL_TYPE, system_id=1, system_name="S",
                         subsystem_id=3, subsystem_name="SS", name="Bundle",
                         part_type_id=CABLE_TYPE, category="cable",
                         cable_ends=[{"name": "Flange", "connectors": 2}, {"name": "Other", "connectors": 1}])
        api = _cable_api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(FLANGE_PACK).content.decode()
        self.assertIn(f'{CABLE}</a><span class="pk-conn" title="Cable end · END name : connector #">.Flange:7</span>', html)
        # one END connected: still a candidate — one cable picked, its position and END under the list
        self.assertIn(f'<input type="radio" name="place_pid" required value="{CABLE}"', html)
        self.assertIn('<option value="">position…</option><option>Cold FC Top</option></select>', html)
        self.assertIn('<option>Flange:1</option><option>Flange:2</option><option>Other:1</option>', html)
        self.assertIn('<option value="*">No END — bundle / tray</option>', html)
        self.assertNotIn(f'name="pid" value="{CABLE}"', html)
        self.assertIn(f'<input type="checkbox" name="pid" value="{GOOD}"', html)   # another type keeps its tick boxes
        self.assertEqual(html.count('class="pk-submit">Link</button>'), 1)

    def test_a_cable_has_no_link_items_page(self):
        api = _cable_api()
        m1, m2 = _mocked(api)
        with m1, m2:
            self.assertEqual(self.client.get(f"/hw/dev/part/{CABLE}/pack/").status_code, 403)
            self.assertEqual(self.client.post(f"/hw/dev/part/{CABLE}/pack/", {"pid": [GOOD]}).status_code, 403)
        api.patch_subcomponents.assert_not_called()

    def test_a_cables_own_page_offers_no_link_items(self):
        api = _cable_api()
        api.get_container.return_value = {"data": []}
        m1, m2 = _mocked(api)
        with m1, m2:
            self.assertIn("Link items…", self.client.get(f"/hw/dev/part/{FLANGE}/").content.decode())
            api.get_component.return_value = {"data": {
                "category": "cable", "component_type": {"name": "Bundle"}}}
            self.assertNotIn("Link items…", self.client.get(f"/hw/dev/part/{CABLE}/").content.decode())
