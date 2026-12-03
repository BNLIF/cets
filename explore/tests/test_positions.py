"""Tests for the catalogue of Detector Positions (#241): the FD2-VD seed's
names against the naming convention's own counts and examples, reading a
name back, what keeps a catalogue from being saved, and the page that
starts one on a type and keeps the local copy; and for the items at them
(#243): a family's component types, Install / Remove / Move writing the
item's Specs, the who-is-where table and its rebuild from HWDB, the item
page's row; for the 3D map's names (#247); and for the installation
plan (#248): the positions counted per component, the Units table's
Position column, the checklist field that records a position, Install
handing over to the plan's checklist; and for the labels (#250). HWDB
is mocked.

    python manage.py test explore.tests.test_positions
"""

from __future__ import annotations

import collections
import copy
import json
from unittest import mock

import requests
from django.contrib.auth import get_user_model
from django.test import TestCase

from explore import checklistforms, positions
from explore.models import ActivityEvent, DetectorPositionItem, DetectorPositions, HwdbComponentEvent, InstallationPlan

DET = "Z00100600005"
PAGE = f"/hw/dev/installation/{DET}/positions/"
FILE = f"Detector_positions_{DET}.json"
# per prefix, as the convention's formats give them (EDMS 3327126 v1.0): 4,825 in all
COUNTS = {"CRP": 240, "CEB": 1920, "CPP": 320, "CAT": 80, "PDC": 320, "PDFC": 320, "BCT": 80, "BCB": 320,
          "PDW": 352, "RMB": 88, "RMF": 176, "FCSM": 24, "FCM": 192, "FCP": 48, "TEP": 105, "BPP": 40,
          "BDEF": 80, "PDSF": 40, "TCP": 64, "SST": 16}
# every example name of the document's text and figures
EXAMPLES = ["BCB_217SE2", "BCT_217SE", "BDEF_203S-A07-1", "BPP_203S-A07", "CAT_205NN", "CAT_217NC", "CEB_203NCB206",
            "CPP_203NCB201", "CRP_203NCB2", "CRP_205NNTP", "FCM_203SE2", "FCP_203SE-A10", "FCSM_203S", "PDC_203SCNW",
            "PDFC_203SCNW", "PDSF_203S-A07", "PDW_217S2", "RMB_217SU", "RMF_217SUM", "SST_203N", "TCP_205SC-F11",
            "TEP_203SC-D06"]


def _cat(change=None):
    raw = copy.deepcopy(positions.seed("fd2_vd"))
    if change:
        change(raw)
    return positions.normalize(raw)


class SeedTest(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.cat = _cat()
        cls.names = {k: positions.names(cls.cat, k) for k in cls.cat["families"]}

    def test_counts_are_the_conventions(self):
        by = collections.Counter()
        for key, got in self.names.items():
            by[self.cat["families"][key]["prefix"]] += len(got)
        self.assertEqual(dict(by), COUNTS)
        self.assertEqual(sum(by.values()), 4825)
        self.assertEqual(len({n for got in self.names.values() for n in got}), 4825)   # no name twice

    def test_crp_is_two_families_under_one_prefix(self):
        self.assertEqual((len(self.names["TCRP"]), len(self.names["BCRU"])), (80, 160))
        self.assertEqual({self.cat["families"][k]["prefix"] for k in ("TCRP", "BCRU")}, {"CRP"})
        self.assertEqual(positions.parse(self.cat, "CRP_205NNTP")[0], "TCRP")
        self.assertEqual(positions.parse(self.cat, "CRP_203NCB2")[0], "BCRU")
        self.assertEqual(sum(len(g[1]) for g in self.cat["groups"]), 21)            # every family in a group

    def test_the_documents_examples_are_names(self):
        every = {n for got in self.names.values() for n in got}
        self.assertEqual([n for n in EXAMPLES if n not in every], [])

    def test_seed_has_no_problems(self):
        self.assertEqual(positions.problems(self.cat), [])   # among them: every name reads back as itself

    def test_short_walls_take_their_own_codes(self):
        self.assertIn("FCM_200NN1", self.names["FCM"])       # row 00: the panel is a North / South column
        self.assertNotIn("FCM_200NE1", self.names["FCM"])
        self.assertIn("FCM_203SE2", self.names["FCM"])
        self.assertIn("FCP_200NN-N02", self.names["FCP"])    # and its penetration has its own line and bay


class ParseTest(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.cat = _cat()

    def test_reads_a_name_into_family_and_picks(self):
        key, s, err = positions.parse(self.cat, "CEB_203NCB206")
        self.assertEqual((key, s, err), ("CEB", {"row": "03", "col": "NC", "unit": "B2", "box": "06"}, ""))
        self.assertEqual(positions.name_of(self.cat, key, s), "CEB_203NCB206")
        self.assertEqual(positions.say(self.cat["families"][key], s), "row 3 · North Center · 2nd half · box 6")

    def test_reads_loosely(self):
        for typed, name in (("ceb 203ncb206", "CEB_203NCB206"), ("BDEF_203S1", "BDEF_203S-A07-1"),
                            ("bdef203s-a07-1", "BDEF_203S-A07-1"), ("TEP_203SC", "TEP_203SC-D06"),
                            ("FCP_203SE‑A10", "FCP_203SE-A10")):       # a non-breaking hyphen, as pasted
            key, s, err = positions.parse(self.cat, typed)
            self.assertEqual((err, positions.name_of(self.cat, key, s)), ("", name), typed)

    def test_names_the_part_that_is_wrong(self):
        for typed, says in (("CEB_203NCB213", "Box 13 — 01 to 12"), ("CEB_225NCB201", "Row 25 — 01 to 20"),
                            ("CRP_203NCB3", "Unit B3 — TP, B1, B2"),         # the codes of both CRP families
                            ("FCM_200NE1", "Panel E — N, S"), ("CEB_203NC", "Half missing — B1, B2"),
                            ("CEB_203NCB20601", "Too long — 01"), ("TEP_203SC-D07", "That place is at D06, not D07"),
                            ("XYZ_203", "No XYZ family"), ("CEB_103NCB206", "Detector 1 — this catalogue is detector 2"),
                            ("203", "A name starts with a family’s letters and the detector’s digit")):
            self.assertEqual(positions.parse(self.cat, typed)[2], says, typed)


class CatalogueTest(TestCase):
    def test_options_as_range_or_codes(self):
        cat = positions.normalize({"detector": {"digit": "2"}, "families": {"X": {"fields": [
            {"key": "a", "label": "Row", "options": "08-11"}, {"key": "b", "label": "Module", "options": "1-2"},
            {"key": "c", "options": {"N": "North", "S": "South"}}]}}})
        f = cat["families"]["X"]["fields"]
        self.assertEqual(f[0]["options"], [["08", "row 8"], ["09", "row 9"], ["10", "row 10"], ["11", "row 11"]])
        self.assertEqual(f[1]["options"], [["1", "module 1"], ["2", "module 2"]])
        self.assertEqual(f[2]["options"], [["N", "North"], ["S", "South"]])
        self.assertEqual(positions.names(cat, "X")[:2], ["X_2081N", "X_2081S"])
        self.assertEqual(cat["groups"], [["Other", ["X"]]])                 # a family no group lists is still shown
        self.assertIsNone(positions.normalize({"steps": []}))
        self.assertIsNone(positions.normalize(None))

    def test_problems(self):
        def twice(raw):      # a second family naming what CAT names
            raw["families"]["CAT2"] = {**raw["families"]["CAT"], "prefix": "CAT"}
        self.assertIn("CAT_201NN is named twice (CAT, CAT2).", positions.problems(_cat(twice)))

        def no_bay(raw):
            del raw["tables"]["TEP"]["03SC"]
        self.assertIn("TEP: no line and bay for 03SC in table TEP.", positions.problems(_cat(no_bay)))

        def lower(raw):      # a code a typed name, read in capitals, can never match
            raw["families"]["CAT"]["fields"][1]["options"] = {"nn": "North"}
        self.assertIn("CAT_201nn does not read back as itself.", positions.problems(_cat(lower)))

        def empty(raw):
            raw["families"]["CAT"]["fields"] = []
        self.assertEqual(positions.problems(_cat(empty)), ["CAT: a family needs fields, each with a key and options."])

        def no_digit(raw):
            raw["detector"]["digit"] = ""
        self.assertEqual(positions.problems(_cat(no_digit)), ["The detector has no digit."])


def _api(stored=None):
    """An HWDB whose type ``DET`` carries ``stored`` — ``[(image id, file)]``, oldest first."""
    api = mock.MagicMock()
    stored = stored or []
    api.get_component_type.return_value = {"data": {"roles": None}}
    api.get_component_type_images.side_effect = lambda t: {"data": [
        {"image_id": iid, "image_name": FILE, "created": f"2026-12-0{n + 1}T10:00:00", "comments": "v"}
        for n, (iid, _) in enumerate(stored)]}
    api.get_image_response.side_effect = lambda iid: mock.Mock(content=json.dumps(dict(stored)[iid]).encode())
    api.post_component_type_image.return_value = {"status": "OK", "image_id": "new"}
    return api


def _mocked(api):
    return (mock.patch("explore.views.mint_for", return_value="bearer"),
            mock.patch("explore.views.FnalDbApiClient", return_value=api))


class PageTest(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("w", "w@w.io", "pw"))

    def _go(self, api, post=None):
        m1, m2 = _mocked(api)
        with m1, m2:
            return self.client.post(PAGE, post) if post is not None else self.client.get(PAGE)

    def test_type_without_a_catalogue_is_offered_the_seed(self):
        resp = self._go(_api())
        html = resp.content.decode()
        self.assertIn("No detector positions on this type yet.", html)
        self.assertIn("Start from FD2-VD (EDMS 3327126 v1.0)", html)
        self.assertFalse(DetectorPositions.objects.exists())

    def test_seed_posts_the_first_version_and_the_open_reads_it_back(self):
        api = _api()
        resp = self._go(api, {"seed": "fd2_vd"})
        self.assertEqual(resp.status_code, 302)
        args, kw = api.post_component_type_image.call_args
        self.assertEqual((args[0], args[2]), (DET, FILE))
        self.assertEqual(kw["comments"], "Started from FD2-VD (EDMS 3327126 v1.0)")
        posted = json.loads(args[1].getvalue())
        self.assertEqual(positions.problems(positions.normalize(posted)), [])
        # HWDB now has it: the next open loads it into the local copy and lists it
        resp = self._go(_api([("img1", posted)]))
        row = DetectorPositions.objects.get(instance="dev", part_type_id=DET)
        self.assertEqual(row.image_id, "img1")
        self.assertEqual((resp.context["n_positions"], resp.context["n_families"]), (4825, 21))
        html = resp.content.decode()
        self.assertIn("FD2-VD · 4825 positions in 21 families", html)
        self.assertIn("https://edms.cern.ch/document/3327126", html)
        self.assertNotIn("Start from", html)
        # the page is drawn in the browser from the catalogue it carries
        self.assertIn('id="dp-app"', html)
        self.assertIn("explore/detector-positions.js", html)
        self.assertEqual(resp.context["page"]["cat"], positions.cached("dev", DET))
        self.assertEqual(resp.context["page"]["pos"], "")
        self.assertEqual(len(positions.names(positions.cached("dev", DET), "CEB")), 1920)   # other pages: no HWDB call

    def test_local_copy_is_reloaded_only_for_a_newer_version(self):
        seed = positions.seed("fd2_vd")
        api = _api([("img1", seed)])
        self._go(api)
        self._go(api)
        self.assertEqual(api.get_image_response.call_count, 1)         # the second open: the listing alone
        newer = copy.deepcopy(seed)
        newer["families"]["CAT"]["name"] = "Cathode module, renamed"
        api = _api([("img1", seed), ("img2", newer)])
        resp = self._go(api)
        api.get_image_response.assert_called_once_with("img2")
        self.assertIn("Cathode module, renamed", resp.content.decode())
        self.assertEqual(DetectorPositions.objects.get().image_id, "img2")

    def test_pos_opens_the_page_at_a_position(self):
        api = _api([("img1", positions.seed("fd2_vd"))])
        m1, m2 = _mocked(api)
        with m1, m2:
            resp = self.client.get(PAGE + "?pos=CEB_203NCB206")
        self.assertEqual(resp.context["page"]["pos"], "CEB_203NCB206")
        self.assertIn('"pos": "CEB_203NCB206"', resp.content.decode())

    def test_page_script_follows_the_engine(self):
        """The browser builds and reads names with the rule of positions.py; the script is checked in a headless
        browser (.idea/spike/positions-page) — here, that it reads what normalize gives."""
        from django.contrib.staticfiles import finders
        js = open(finders.find("explore/detector-positions.js")).read()
        for word in ("CAT.families", "CAT.tables", "CAT.groups", "CAT.detector.digit", ".prefix", ".short", ".alt", ".options",
                     ".bay.at", ".bay.by", ".bay.table", ".draw.plan", ".draw.place", "D.pos"):
            self.assertIn(word, js, word)

    def test_seed_is_refused_when_one_exists_or_hwdb_cannot_be_read(self):
        api = _api([("img1", positions.seed("fd2_vd"))])
        self.assertEqual(self._go(api, {"seed": "fd2_vd"}).status_code, 302)
        api.post_component_type_image.assert_not_called()
        api = _api()
        api.get_component_type_images.side_effect = requests.ConnectionError("down")
        self._go(api, {"seed": "fd2_vd"})
        api.post_component_type_image.assert_not_called()
        self.assertEqual(self._go(_api(), {"seed": "nope"}).status_code, 400)

    def test_seed_needs_one_of_the_types_roles(self):
        api = _api()
        api.get_component_type.return_value = {"data": {"roles": [{"id": 9, "name": "tester"}]}}
        m1, m2 = _mocked(api)
        with m1, m2, mock.patch("explore.views._my_roles", return_value=[]):
            self.assertEqual(self.client.post(PAGE, {"seed": "fd2_vd"}).status_code, 403)
            html = self.client.get(PAGE).content.decode()
        api.post_component_type_image.assert_not_called()
        self.assertNotIn("Start from", html)
        self.assertIn("needs one of this type’s HWDB roles", html)

    def test_other_installation_pages_link_the_tab(self):
        resp = self._go(_api())
        for name in ("Steps", "Units", "3D Map", "Detector Positions"):
            self.assertIn(f">{name}</a>", resp.content.decode())


# ---- items (#243) -------------------------------------------------------------

CEB_T, OTHER_T = "D08100100001", "D08100100002"
BOX1, BOX2, BOX3 = f"{CEB_T}-00001", f"{CEB_T}-00002", f"{CEB_T}-00003"
P1, P2 = "CEB_203NCB206", "CEB_203NCB104"


def _linked():
    seed = copy.deepcopy(positions.seed("fd2_vd"))
    seed["families"]["CEB"]["types"] = [CEB_T]
    return seed


def _items_api(specs=None, stored=None):
    """An HWDB with the linked catalogue and items whose Specs DATA are ``specs`` — ``{part id: DATA}``,
    changed by the PATCHes the page makes."""
    api = _api(stored or [("img1", _linked())])
    specs = specs if specs is not None else {}
    api.specs = specs
    api.get_component_type.return_value = {"data": {"roles": None, "properties": {"specifications": [{"datasheet": {"DATA": {}}}]}}}
    api.get_component.side_effect = lambda pid: {"data": {
        "part_id": pid, "serial_number": "s", "comments": "", "manufacturer": None,
        "specifications": [{"DATA": dict(specs.get(pid) or {})}]}}

    def patch(pid, body):
        specs[pid] = body["specifications"]["DATA"]
        return {"status": "OK"}
    api.patch_component.side_effect = patch

    def listing(method, path, params=None):
        tid = path.split("/")[1]
        return {"data": [{"part_id": pid, "specifications": [{"DATA": data}]} for pid, data in sorted(specs.items())
                         if pid.startswith(tid)], "pagination": {"pages": 1}}
    api._make_request.side_effect = listing
    return api


class ItemsEngineTest(TestCase):
    def test_types_and_families(self):
        cat = positions.normalize(_linked())
        self.assertEqual(positions.types_of(cat), [CEB_T])
        self.assertEqual(positions.families_of(cat, CEB_T), ["CEB"])
        self.assertEqual(positions.families_of(cat, OTHER_T), [])

    def test_position_of_reads_the_latest_specs(self):
        self.assertEqual(positions.position_of({"specifications": [{"DATA": {positions.KEY: "old"}}, {"DATA": {positions.KEY: f" {P1} "}}]}), P1)
        self.assertEqual(positions.position_of({"specifications": {"DATA": {positions.KEY: P1}}}), P1)
        for odd in ({}, {"specifications": []}, {"specifications": [{"DATA": None}]}, {"specifications": [{"DATA": {positions.KEY: 7}}]}):
            self.assertEqual(positions.position_of(odd), "")

    def test_held_lists_the_items_with_a_position(self):
        api = _items_api({BOX1: {positions.KEY: P1}, BOX2: {"other": 1}})
        self.assertEqual(positions.held(api, CEB_T), [(BOX1, P1)])

    def test_held_refuses_half_a_type(self):
        api = mock.MagicMock()
        api._make_request.return_value = {"data": [{"part_id": BOX1}], "pagination": {"pages": positions.HELD_PAGES + 1}}
        with self.assertRaises(ValueError):
            positions.held(api, CEB_T)

    def test_rebuild_keeps_the_rows_of_a_type_that_failed(self):
        positions.place("dev", DET, BOX1, P1)
        positions.place("dev", DET, f"{OTHER_T}-00001", "CEB_203NCB105")
        positions.place("dev", DET, "D00000000009-00001", "CEB_203NCB106")       # a type no family takes any more
        positions.rebuild("dev", DET, {CEB_T: [(BOX2, P2)], OTHER_T: None})
        self.assertEqual(sorted(DetectorPositionItem.objects.values_list("part_id", "position")),
                         [(BOX2, P2), (f"{OTHER_T}-00001", "CEB_203NCB105")])

    def test_state_names_what_is_wrong(self):
        cat = positions.normalize(_linked())
        for pid, name in ((BOX1, P1), (BOX2, P1), (BOX3, "CEB_299XX")):
            positions.place("dev", DET, pid, name)
        self.assertEqual(positions.state(cat, "dev", DET), {
            "held": {P1: BOX1}, "twice": {P1: [BOX1, BOX2]}, "unknown": [{"part_id": BOX3, "position": "CEB_299XX"}]})

    def test_detector_of_a_linked_type(self):
        positions.cache("dev", DET, _linked(), "img1")
        self.assertEqual(positions.detector_of("dev", CEB_T), DET)
        self.assertEqual(positions.detector_of("dev", OTHER_T), "")
        self.assertEqual(positions.detector_of("prod", CEB_T), "")


class ItemsPageTest(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("w", "w@w.io", "pw"))
        positions.cache("dev", DET, _linked(), "img1")

    def _go(self, api, post=None, get="", roles=None):
        m1, m2 = _mocked(api)
        with m1, m2, mock.patch("explore.views._my_roles", return_value=roles):
            return self.client.post(PAGE, post) if post is not None else self.client.get(PAGE + get)

    def test_link_writes_a_new_version_with_its_reason(self):
        api = _items_api(stored=[("img1", positions.seed("fd2_vd"))])
        positions.cache("dev", DET, positions.seed("fd2_vd"), "img1")
        resp = self._go(api, {"action": "link", "family": "CEB", "type": CEB_T})
        self.assertEqual(resp.json()["types"], [CEB_T])
        args, kw = api.post_component_type_image.call_args
        self.assertEqual(json.loads(args[1].getvalue())["families"]["CEB"]["types"], [CEB_T])
        self.assertEqual(kw["comments"], f"CEB linked to {CEB_T}")
        row = DetectorPositions.objects.get()
        self.assertEqual((row.image_id, row.data["families"]["CEB"]["types"]), ("new", [CEB_T]))
        # and off again; a second "on" for a type already there writes nothing
        api.post_component_type_image.reset_mock()
        api.get_component_type_images.side_effect = lambda t: {"data": [{"image_id": "new", "image_name": FILE, "created": "2026-12-02T10:00:00"}]}
        self.assertEqual(self._go(api, {"action": "link", "family": "CEB", "type": CEB_T}).json()["types"], [CEB_T])
        api.post_component_type_image.assert_not_called()
        self.assertEqual(self._go(api, {"action": "link", "family": "CEB", "type": CEB_T, "on": "0"}).json()["types"], [])
        self.assertEqual(api.post_component_type_image.call_args[1]["comments"], f"CEB no longer takes {CEB_T}")

    def test_link_changes_the_newest_version_in_hwdb(self):
        newer = _linked()
        newer["families"]["CAT"]["name"] = "Renamed elsewhere"
        api = _items_api(stored=[("img1", _linked()), ("img2", newer)])
        self._go(api, {"action": "link", "family": "CPP", "type": OTHER_T})
        posted = json.loads(api.post_component_type_image.call_args[0][1].getvalue())
        self.assertEqual((posted["families"]["CAT"]["name"], posted["families"]["CPP"]["types"]), ("Renamed elsewhere", [OTHER_T]))

    def test_link_is_refused_without_the_role_a_bad_type_or_an_unread_hwdb(self):
        api = _items_api()
        api.get_component_type.return_value = {"data": {"roles": [{"id": 9, "name": "tester"}]}}
        self.assertEqual(self._go(api, {"action": "link", "family": "CEB", "type": OTHER_T}, roles=[]).status_code, 403)
        api = _items_api()
        self.assertEqual(self._go(api, {"action": "link", "family": "CEB", "type": "nope"}).status_code, 400)
        self.assertEqual(self._go(api, {"action": "link", "family": "NOPE", "type": OTHER_T}).status_code, 409)
        api.get_component_type_images.side_effect = requests.ConnectionError("down")
        self.assertEqual(self._go(api, {"action": "link", "family": "CEB", "type": OTHER_T}).status_code, 502)
        api.post_component_type_image.assert_not_called()

    def test_install_writes_the_specs_key_and_the_table(self):
        api = _items_api({BOX1: {"Serial": "kept"}})
        resp = self._go(api, {"action": "install", "part_id": BOX1, "position": "ceb 203ncb206"})   # read loosely
        self.assertEqual(resp.json(), {"ok": True, "moved": "", "held": {P1: BOX1}, "twice": {}, "unknown": []})
        self.assertEqual(api.specs[BOX1], {"Serial": "kept", positions.KEY: P1})
        row = DetectorPositionItem.objects.get()
        self.assertEqual((row.detector, row.position, row.part_id, row.part_type_id, row.set_by), (DET, P1, BOX1, CEB_T, "w"))

    def test_install_refuses_a_wrong_type_a_held_position_and_a_bad_name(self):
        api = _items_api({BOX1: {positions.KEY: P1}})
        positions.place("dev", DET, BOX1, P1)
        for post, status, word in (
                ({"part_id": f"{OTHER_T}-00001", "position": P2}, 400, "is not of a type"),
                ({"part_id": BOX2, "position": P1}, 409, f"{P1} is held by {BOX1}"),
                ({"part_id": BOX2, "position": "CEB_203NCB299"}, 400, "Box 99"),
                ({"part_id": "nope", "position": P2}, 400, "Not a PID")):
            resp = self._go(api, {"action": "install", **post})
            self.assertEqual(resp.status_code, status, post)
            self.assertIn(word, resp.json()["error"])
        api.patch_component.assert_not_called()

    def test_an_item_with_a_position_is_asked_about_then_moved(self):
        api = _items_api({BOX1: {positions.KEY: P1}})       # HWDB has it at P1; the table does not know yet
        resp = self._go(api, {"action": "install", "part_id": BOX1, "position": P2})
        self.assertEqual((resp.json()["at"], resp.json()["held"]), (P1, {P1: BOX1}))
        api.patch_component.assert_not_called()
        resp = self._go(api, {"action": "install", "part_id": BOX1, "position": P2, "move": "1"})
        self.assertEqual((resp.json()["moved"], resp.json()["held"]), (P1, {P2: BOX1}))
        self.assertEqual(api.specs[BOX1], {positions.KEY: P2})

    def test_remove_clears_the_key_and_the_row(self):
        api = _items_api({BOX1: {positions.KEY: P1, "Serial": "kept"}})
        positions.place("dev", DET, BOX1, P1)
        resp = self._go(api, {"action": "remove", "part_id": BOX1, "position": P1})
        self.assertEqual(resp.json()["held"], {})
        self.assertEqual(api.specs[BOX1], {"Serial": "kept"})
        self.assertFalse(DetectorPositionItem.objects.exists())
        # an item HWDB has elsewhere is not removed from here
        api = _items_api({BOX1: {positions.KEY: P2}})
        resp = self._go(api, {"action": "remove", "part_id": BOX1, "position": P1})
        self.assertEqual((resp.status_code, resp.json()["held"]), (409, {P2: BOX1}))
        api.patch_component.assert_not_called()

    def test_writing_an_item_needs_its_types_role(self):
        api = _items_api({BOX1: {}})
        api.get_component_type.return_value = {"data": {"roles": [{"id": 9, "name": "tester"}]}}
        resp = self._go(api, {"action": "install", "part_id": BOX1, "position": P1}, roles=[])
        self.assertEqual(resp.status_code, 403)
        self.assertIn("tester", resp.json()["error"])
        api.patch_component.assert_not_called()

    def test_refresh_rebuilds_the_table_from_hwdb(self):
        api = _items_api({BOX1: {positions.KEY: P1}, BOX2: {positions.KEY: P1}, BOX3: {positions.KEY: "CEB_299XX"}})
        positions.place("dev", DET, f"{CEB_T}-00009", P2)                        # gone in HWDB since
        resp = self._go(api, {"action": "refresh"})
        self.assertEqual(resp.json(), {"ok": True, "failed": [], "held": {P1: BOX1}, "twice": {P1: [BOX1, BOX2]},
                                       "unknown": [{"part_id": BOX3, "position": "CEB_299XX"}]})
        # a listing that fails keeps the type's rows and says so
        api._make_request.side_effect = requests.ConnectionError("down")
        resp = self._go(api, {"action": "refresh"})
        self.assertEqual((resp.json()["failed"], resp.json()["held"]), ([CEB_T], {P1: BOX1}))

    def test_install_list_is_the_familys_items_without_a_position(self):
        for pid, serial in ((BOX1, "A1"), (BOX2, "B2"), (f"{OTHER_T}-00001", "C3")):
            HwdbComponentEvent.objects.create(instance="dev", part_type_id=pid[:12], part_id=pid, serial_number=serial)
        positions.place("dev", DET, BOX1, P1)
        api = _items_api()
        self.assertEqual([r["part_id"] for r in self._go(api, get="?items=CEB").json()["items"]], [BOX2])
        self.assertEqual(self._go(api, get="?items=CEB&q=a1").json()["items"], [])
        self.assertEqual([r["part_id"] for r in self._go(api, get="?items=CEB&q=b2").json()["items"]], [BOX2])
        self.assertEqual(self._go(api, get="?items=NOPE").status_code, 400)
        api.get_component_type_images.assert_not_called()                          # the mirror alone

    def test_page_carries_who_is_where(self):
        positions.place("dev", DET, BOX1, P1)
        page = self._go(_items_api(), get=f"?item={BOX2.lower()}").context["page"]
        self.assertEqual((page["held"], page["item"], page["can_link"], page["can_place"]), ({P1: BOX1}, BOX2, True, True))

    def test_item_page_shows_the_position_and_links_the_page(self):
        api = _items_api({BOX1: {positions.KEY: P1}})
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(f"/hw/dev/part/{BOX1}/").content.decode()
            html2 = self.client.get(f"/hw/dev/part/{BOX2}/").content.decode()
            html3 = self.client.get(f"/hw/dev/part/{OTHER_T}-00001/").content.decode()
        self.assertIn(f'href="{PAGE}?pos={P1}">{P1}</a>', html)
        self.assertIn(f'href="{PAGE}?item={BOX1}">Change</a>', html)
        self.assertIn(f'href="{PAGE}?item={BOX2}">Set</a>', html2)
        self.assertNotIn("Detector Position", html3)                              # a type no family takes


class MapKeyTest(TestCase):
    def test_the_maps_position_keys_read_the_new_key_first(self):
        from explore import installation
        self.assertEqual(installation.POSITION_KEYS[0], positions.KEY.lower())


# ---- the 3D map (#247) ----------------------------------------------------------

MAP = f"/hw/dev/installation/{DET}/map/"


class MapTest(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("w", "w@w.io", "pw"))

    def _map(self, get=""):
        m1, m2 = _mocked(_items_api())
        with m1, m2:
            return self.client.get(MAP + get)

    def test_index_gives_a_familys_names_by_their_codes(self):
        cat = positions.normalize(_linked())
        self.assertEqual(positions.index(cat, "BCRU")["03|NC|B2"], "CRP_203NCB2")
        self.assertEqual(positions.index(cat, "TEP")["03|SC"], "TEP_203SC-D06")          # the line and bay are the name's, not a code
        self.assertEqual(positions.index(cat, "FCM")["00|N|N|1"], "FCM_200NN1")          # a short wall's own codes
        for key in cat["families"]:
            self.assertEqual(list(positions.index(cat, key).values()), positions.names(cat, key))

    def test_map_without_a_catalogue_is_as_before(self):
        self.assertIsNone(self._map().context["map"]["dp"])

    def test_map_carries_the_catalogues_names_types_and_items(self):
        positions.cache("dev", DET, _linked(), "img1")
        positions.place("dev", DET, BOX1, P1)
        api = _items_api()
        m1, m2 = _mocked(api)
        with m1, m2:
            resp = self.client.get(MAP + "?pos=CRP_205NNTP")
        data = resp.context["map"]
        dp = data["dp"]
        self.assertEqual((data["pos"], dp["url"], dp["held"]), ("CRP_205NNTP", PAGE, {P1: BOX1}))
        self.assertEqual(dp["families"]["CEB"]["types"], [CEB_T])
        self.assertEqual(dp["families"]["TCRP"]["index"]["05|NN|TP"], "CRP_205NNTP")
        self.assertEqual(sum(len(f["index"]) for f in dp["families"].values()), 4825)
        self.assertEqual(dp["order"][:2], ["TCRP", "BCRU"])
        api.get_component_type_images.assert_called_once()          # the map's own links file; nothing read for the positions
        api._make_request.assert_not_called()
        # the map's own status read leaves out a kind that is a family now, whatever link it once had
        from explore.models import InstallationMap
        InstallationMap.objects.update_or_create(instance="dev", part_type_id=DET, defaults={"links": {"tcrp": CEB_T, "hv": OTHER_T}})
        m1, m2 = _mocked(api)
        with m1, m2:
            self.assertEqual(list(self.client.get(MAP + "?status=1&kinds=hv").json()["types"]), [OTHER_T])
        html = resp.content.decode()
        self.assertIn('id="im-refresh"', html)
        self.assertIn('id="im-rest"', html)

    def test_map_script_draws_the_families_the_server_names(self):
        """A kind's family and the codes of its positions are the drawing's, in installation-map.js; the names
        come from the catalogue. The script is checked in a headless browser (.idea/spike/positions-map)."""
        import re
        from django.contrib.staticfiles import finders
        from explore import installation
        js = open(finders.find("explore/installation-map.js")).read()
        self.assertEqual(set(re.findall(r'fam:"([A-Z]+)"', js)), set(installation.MAP_FAMILIES))
        cat = positions.normalize(positions.seed("fd2_vd"))
        self.assertLessEqual(set(installation.MAP_FAMILIES), set(cat["families"]))

    def test_positions_page_knows_the_drawn_families(self):
        positions.cache("dev", DET, _linked(), "img1")
        m1, m2 = _mocked(_items_api())
        with m1, m2:
            page = self.client.get(PAGE + "?fam=CAT").context["page"]
        self.assertEqual((page["fam"], page["map_url"]), ("CAT", MAP))
        self.assertIn("TCRP", page["drawn"])
        self.assertNotIn("CEB", page["drawn"])


# ---- the installation plan (#248) -----------------------------------------------

INSTALL = {"name": "Installation", "test_type_name": "CEB installed", "sections": [{"title": "Where", "fields": [
    {"type": "position", "label": "Position"}, {"type": "text", "label": "Note"}]}]}
PLAN = {"steps": [{"n": 3, "name": "CE boxes", "zone": "Top", "parts": [{"type": CEB_T, "count": 1900, "checklist": "installation"},
                                                                         {"type": OTHER_T, "count": 4, "checklist": ""}]}]}
STEPS_URL, UNITS_URL = f"/hw/dev/installation/{DET}/", f"/hw/dev/installation/{DET}/units/"
FORM = f"/hw/dev/part/{BOX1}/checklist/Installation/"


def _plan_api(specs=None, checklist=INSTALL, plan=PLAN):
    """``_items_api`` whose detector type also carries the plan, the CE box type the installation checklist."""
    api = _items_api(specs)
    files = {"img1": _linked(), "plan": plan, "chk": checklist}
    listing = {DET: [{"image_id": "img1", "image_name": FILE, "created": "2026-12-01T10:00:00", "comments": "v"},
                     {"image_id": "plan", "image_name": f"Installation_plan_{DET}.json", "created": "2026-12-01T11:00:00", "comments": "v"}],
               CEB_T: [{"image_id": "chk", "image_name": f"Checklist_{CEB_T}_Installation.json", "created": "2026-12-01T00:00:00"}]}
    api.get_component_type_images.side_effect = lambda t: {"data": listing.get(t, [])}
    api.get_image_response.side_effect = lambda iid: mock.Mock(content=json.dumps(files[iid]).encode())
    api.get_tests.return_value = {"data": []}
    api.get_test_types.return_value = {"data": [{"id": 1, "name": "CEB installed"}]}
    api.post_test.return_value = {"status": "OK"}
    return api


class PlanTest(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("w", "w@w.io", "pw"))
        positions.cache("dev", DET, _linked(), "img1")

    def _go(self, api, url, post=None):
        m1, m2 = _mocked(api)
        with m1, m2, mock.patch("explore.views._my_roles", return_value=None):
            return self.client.post(url, post) if post is not None else self.client.get(url)

    def test_the_field_is_written_to_the_specs_under_the_key(self):
        self.assertEqual(checklistforms.POSITION_KEY, positions.KEY)
        schema = checklistforms.normalize({**INSTALL, "sections": [{"title": "Where", "fields": [
            {"type": "position", "label": "Position"}, {"type": "position", "label": "Again"}]}]}, "Installation")
        first, second = [f for _t, f in checklistforms.leaf_fields(schema)]
        self.assertEqual((first["type"], first["to_spec"], first["spec"]), ("position", True, positions.KEY))
        self.assertEqual((second["type"], second["to_spec"], "spec" in second), ("text", False, False))   # an item has one position
        self.assertEqual(checklistforms.position_field(schema)[1]["label"], "Position")
        self.assertEqual(checklistforms.spec_values(schema, {"Where": {"Position": P1, "Again": P2}}), {positions.KEY: P1})
        self.assertIsNone(checklistforms.position_field(checklistforms.normalize({"sections": []}, "x")))

    def test_steps_and_units_count_the_familys_positions(self):
        positions.place("dev", DET, BOX1, P1)
        api = _plan_api({BOX1: {positions.KEY: P1}, BOX2: {}})
        html = self._go(api, STEPS_URL).content.decode()
        link = f'<a href="{PAGE}?fam=CEB" title="CE box — Detector Positions filled, of all it has">'
        self.assertIn(f'<br><span class="in-dim">positions {link}1 / 1920</a></span>', html)   # beside "0 of 1900 installed": the plan's count and the catalogue's
        self.assertEqual(html.count('<span class="in-dim">positions '), 1)                      # the type no family takes has none
        part = InstallationPlan.objects.get(part_type_id=DET).steps[0]["parts"][0]
        self.assertEqual((part["used"], part["test_type"], part["places"]), ("Installation", "CEB installed", True))
        html = self._go(api, UNITS_URL).content.decode()
        self.assertIn(f'<a class="un-posn" href="{PAGE}?fam=CEB" title="CE box — Detector Positions filled, of all it has">positions 1 / 1920</a>', html)
        # a group's rows: the position leads to the positions page, an empty cell to its picker for the item
        html = self._go(api, UNITS_URL + f"?group=3-{CEB_T}").content.decode()
        self.assertIn(f'<td><a href="{PAGE}?pos={P1}">{P1}</a></td>', html)
        self.assertIn(f'<td><a href="{PAGE}?item={BOX2}">Set</a></td>', html)
        api.specs[f"{OTHER_T}-00001"] = {}
        html = self._go(api, UNITS_URL + f"?group=3-{OTHER_T}").content.decode()
        self.assertIn('<td class="un-none">—</td>', html)
        self.assertNotIn(">Set</a>", html)

    def test_without_a_checklist_the_positions_filled_are_the_installed(self):
        # Chao 2026-12-02: an item placed on the positions page, no checklist in the plan — "why is it not showing up … as installed?"
        bare = {"steps": [{"n": 3, "name": "CE boxes", "zone": "Top", "parts": [{"type": CEB_T, "count": 2, "checklist": ""},
                                                                                 {"type": OTHER_T, "count": 4, "checklist": ""}]}]}
        positions.place("dev", DET, BOX1, P1)
        api = _plan_api({BOX1: {positions.KEY: P1}, BOX2: {}}, plan=bare)
        resp = self._go(api, STEPS_URL)
        rows = {r["key"]: r for r in resp.context["rows"]}
        box, other = rows[f"3-{CEB_T}"], rows[f"3-{OTHER_T}"]
        self.assertEqual((box["n"], box["state"], box["problem"], box["by_position"]), (1, "prog", "", True))
        self.assertEqual((other["n"], other["problem"], other["by_position"]), (None, "No checklist named for this component", False))
        self.assertEqual((rows["3"]["n"], rows["3"]["state"]), (1, "prog"))
        self.assertIn(f'<a href="{PAGE}?fam=CEB" title="Detector Positions filled — the plan names no checklist">1</a> / 2</span>', resp.content.decode())
        self.assertIn('<td class="num">1</td><td class="num">0</td><td class="num">1</td>', self.client.get("/hw/dev/installation/").content.decode())   # the overview agrees: 1 step, 0 done, 1 in progress
        html = self._go(api, UNITS_URL + f"?group=3-{CEB_T}").content.decode()
        self.assertIn(f'<td class="un-div"><a href="{PAGE}?pos={P1}" title="At {P1}"><span class="un-tick">&#10003;</span></a></td>', html)
        self.assertEqual(html.count("un-tick"), 1)                                  # the box without a position has none
        # both filled: the step is done; a named checklist takes the count back to its records
        positions.place("dev", DET, BOX2, P2)
        self.assertEqual({r["key"]: r for r in self._go(api, STEPS_URL).context["rows"]}[f"3-{CEB_T}"]["state"], "done")
        rows = {r["key"]: r for r in self._go(_plan_api(), STEPS_URL).context["rows"]}
        self.assertEqual((rows[f"3-{CEB_T}"]["n"], rows[f"3-{CEB_T}"]["by_position"]), (0, False))

    def test_a_plan_on_a_type_without_a_catalogue_is_as_before(self):
        DetectorPositions.objects.all().delete()
        api = _plan_api({BOX1: {positions.KEY: P1}})
        self.assertNotIn("positions ", self._go(api, STEPS_URL).content.decode().split("<table")[1])
        html = self._go(api, UNITS_URL + f"?group=3-{CEB_T}").content.decode()
        self.assertIn(f"<td>{P1}</td>", html)

    def test_install_hands_over_to_the_plans_checklist(self):
        api = _plan_api()
        page = self._go(api, PAGE).context["page"]
        self.assertEqual(page["checklists"], {})                                    # the plan was never read here
        self._go(api, STEPS_URL)
        page = self._go(api, PAGE).context["page"]
        self.assertEqual(page["checklists"], {CEB_T: "Installation"})
        self.assertEqual(page["checklist_url"], "/hw/dev/part/X00000000000-00000/checklist/NAME/")
        # a checklist without the field installs nothing: the page writes the key itself, as before
        plain = {**INSTALL, "sections": [{"title": "Where", "fields": [{"type": "text", "label": "Note"}]}]}
        self._go(_plan_api(checklist=plain), STEPS_URL)
        self.assertEqual(self._go(api, PAGE).context["page"]["checklists"], {})

    def test_the_form_lists_the_free_positions_of_the_items_type(self):
        positions.place("dev", DET, BOX2, P2)
        api = _plan_api()
        html = self._go(api, FORM).content.decode()
        self.assertIn(f'<option value="{P1}">', html)
        self.assertNotIn(f'<option value="{P2}">', html)                            # another item holds it
        self.assertEqual(html.count("<option value=\"CEB_"), 1919)
        self.assertNotIn('<option value="CRP_', html)                               # a family of another type
        self.assertIn('name="f0-0" value="" class="cl-dpos"', html)
        self.assertIn(f'href="{PAGE}?item={BOX1}" target="_blank"', html)
        self.assertIn("also saved to the item&#8217;s Specifications as &#8220;Detector Position&#8221;", html)
        # sent by the positions page; and where the item is, whatever its last record said
        html = self._go(api, FORM + "?pos=ceb_203ncb206").content.decode()
        self.assertIn(f'name="f0-0" value="{P1}" class="cl-dpos"', html)
        self.assertIn(f'data-want="{P1}"', html)
        positions.place("dev", DET, BOX1, P1)
        api.get_tests.return_value = {"data": [{"test_data": {"DATA": {"Where": {"Position": "CEB_203NCB101"}}}}]}
        html = self._go(api, FORM).content.decode()
        self.assertIn(f'name="f0-0" value="{P1}" class="cl-dpos"', html)
        self.assertIn(f'href="{PAGE}?pos={P1}" target="_blank"', html)
        # a type no family takes: a plain box that says so, and a submit that is refused
        positions.cache("dev", DET, positions.seed("fd2_vd"), "img0")
        html = self._go(api, FORM).content.decode()
        self.assertIn("No detector position takes this item&#8217;s type.", html)
        self.assertNotIn("<datalist", html)
        resp = self._go(api, FORM, {"f0-0": P1})
        self.assertEqual([str(m) for m in resp.wsgi_request._messages], ["“Position”: no detector position takes this item’s type"])
        api.post_test.assert_not_called()

    def test_submit_writes_the_key_the_table_and_the_record(self):
        api = _plan_api({BOX1: {"Serial": "kept"}})
        resp = self._go(api, FORM, {"f0-0": "ceb 203ncb206", "f0-1": "bolted"})   # read as loosely as the positions page reads
        self.assertRedirects(resp, FORM + "?clear=1", fetch_redirect_response=False)
        self.assertEqual(api.specs[BOX1], {"Serial": "kept", positions.KEY: P1})
        row = DetectorPositionItem.objects.get()
        self.assertEqual((row.detector, row.position, row.part_id, row.set_by), (DET, P1, BOX1, "w"))
        self.assertEqual(api.post_test.call_args[0][1]["test_data"]["DATA"], {"Where": {"Position": P1, "Note": "bolted"}})
        self.assertEqual(ActivityEvent.objects.get(kind=ActivityEvent.KIND_SPEC).summary, f"{BOX1} installed at {P1}")
        # again at another position: a move; left blank: the item stays where it is
        self._go(api, FORM, {"f0-0": P2})
        self.assertEqual((api.specs[BOX1][positions.KEY], DetectorPositionItem.objects.get().position), (P2, P2))
        self.assertTrue(ActivityEvent.objects.filter(summary=f"{BOX1} moved from {P1} to {P2}").exists())
        self._go(api, FORM, {"f0-1": "looked at again"})
        self.assertEqual((api.specs[BOX1][positions.KEY], DetectorPositionItem.objects.get().position), (P2, P2))
        self.assertEqual(api.post_test.call_count, 3)

    def test_submit_refuses_a_held_position_and_one_of_another_type(self):
        positions.place("dev", DET, BOX2, P2)
        api = _plan_api({BOX1: {}})
        for typed, why in ((P2, f"“Position”: {P2} is held by {BOX2}"),
                           ("CRP_203NCTP", "“Position”: CRP_203NCTP is not a position of this item’s type"),
                           ("CEB_203NCB999", "“Position”: ")):
            resp = self._go(api, FORM, {"f0-0": typed, "f0-1": "x"})
            self.assertRedirects(resp, FORM, fetch_redirect_response=False)
            said = [str(m) for m in resp.wsgi_request._messages]
            self.assertTrue(said and said[-1].startswith(why), said)
        api.patch_component.assert_not_called()
        api.post_test.assert_not_called()
        self.assertEqual(DetectorPositionItem.objects.count(), 1)


# ---- labels (#250) ---------------------------------------------------------------

class LabelTest(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("w", "w@w.io", "pw"))
        positions.cache("dev", DET, _linked(), "img1")
        positions.place("dev", DET, BOX1, P1)
        positions.place("dev", DET, BOX2, P2)

    def _go(self, api, url):
        m1, m2 = _mocked(api)
        with m1, m2, mock.patch("explore.views._my_roles", return_value=None):
            return self.client.get(url)

    def _jobs(self, query):
        """The (layout, item) pairs a label request hands the label generator."""
        with mock.patch("explore.views.labels.build_pdf", return_value=b"%PDF") as pdf, \
                mock.patch("explore.views.labels.preview_png", return_value=b"PNG") as png:
            resp = self._go(_items_api(), PAGE + query)
        return resp, (pdf.call_args[1]["pairs"] if pdf.called else [png.call_args[0][:2]] if png.called else [])

    def test_one_label_per_filled_position_in_the_order_asked(self):
        resp, jobs = self._jobs(f"?labels={P2},CEB_203NCB207,{P1}")                # the free one in the middle has none
        self.assertEqual((resp.status_code, resp["Content-Type"]), (200, "application/pdf"))
        self.assertIn(f"position_labels_{DET}.pdf", resp["Content-Disposition"])
        self.assertEqual([(d["part_id"], d["lines"]) for _l, d in jobs], [(BOX2, [P2]), (BOX1, [P1])])
        kinds = [e["element type"] for e in jobs[0][0]["elements"]]
        self.assertEqual(kinds, ["qr", "text", "part id"])                          # the code, the position, the PID readable
        resp, jobs = self._jobs(f"?labels={P1}&code=bar&name=1&sheet=A4-4x11-Generic")
        self.assertEqual([e["element type"] for e in jobs[0][0]["elements"]], ["bar", "text", "external id", "part name"])
        self.assertEqual(jobs[0][0]["label template"], "A4-4x11-Generic")
        self.assertTrue(jobs[0][1]["external_id"].startswith(BOX1))                 # read off the item's record, as the cable labels' is

    def test_preview_is_the_first_label(self):
        resp, jobs = self._jobs(f"?labels={P2},{P1}&preview=1")
        self.assertEqual((resp["Content-Type"], resp.content), ("image/png", b"PNG"))
        self.assertEqual([d["part_id"] for _l, d in jobs], [BOX2])

    def test_nothing_to_print(self):
        for q in ("?labels=CEB_203NCB207", "?labels=nonsense", "?labels=,", f"?labels=CEB_203NCB207&pid={BOX3}x", f"?labels=nonsense&pid={BOX3}"):
            self.assertEqual(self._jobs(q)[0].status_code, 400, q)

    def test_the_item_page_names_its_own_item(self):
        # the item page has read the item's Specs itself; the table may not know the item yet
        resp, jobs = self._jobs(f"?labels=CEB_203NCB207&pid={BOX3.lower()}")
        self.assertEqual([(d["part_id"], d["lines"]) for _l, d in jobs], [(BOX3, ["CEB_203NCB207"])])
        resp, jobs = self._jobs(f"?labels={P1},CEB_203NCB207&pid={BOX3}")          # only for a single label
        self.assertEqual([d["part_id"] for _l, d in jobs], [BOX1])
        api = _items_api({BOX1: {positions.KEY: P1}})
        html = self._go(api, f"/hw/dev/part/{BOX1}/").content.decode()
        self.assertIn(f'<button type="button" class="btn btn-sm" id="pd-pos-print" style="margin-left:8px;" data-pos="{P1}" data-pid="{BOX1}">Print label</button>', html)
        self.assertIn(f'<form method="get" target="_blank" action="{PAGE}">', html)
        html = self._go(api, f"/hw/dev/part/{BOX2}/").content.decode()             # no position: nothing to print
        self.assertNotIn("pd-pos-print", html)
        self.assertNotIn("pl-dlg", html)

    def test_a_real_sheet_is_drawn(self):
        resp = self._go(_items_api(), PAGE + f"?labels={P1},{P2}")
        self.assertEqual(resp.content[:4], b"%PDF")
        resp = self._go(_items_api(), PAGE + f"?labels={P1}&preview=1")
        self.assertEqual(resp.content[:4], b"\x89PNG")

