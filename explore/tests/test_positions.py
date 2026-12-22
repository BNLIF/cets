"""Tests for the catalogue of Detector Positions (#241): the FD2-VD seed's
names against the naming convention's own counts and examples, reading a
name back, what keeps a catalogue from being saved, and the page that
starts one on a type and keeps the local copy; and for the items at them
(#243): a family's component types, Install / Remove / Move writing the
item's Specs, the who-is-where table and its rebuild from HWDB, the item
page's row; for the 3D map's names (#247); and for the installation
plan (#248): the positions counted per component, the Units table's
Position column, the checklist field that records a position, Install
handing over to the plan's checklist; for the labels (#250); for the
positions any item may take, many to one (#245); and for the
catalogue's editor (#244): a family as a form and back, the preview of a
change, what refuses one, a save with its reason, a version restored.
HWDB is mocked.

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
            "held": {P1: BOX1}, "twice": {P1: [BOX1, BOX2]}, "unknown": [{"part_id": BOX3, "position": "CEB_299XX"}], "many": {}})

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
        self.assertEqual(resp.json(), {"ok": True, "moved": "", "held": {P1: BOX1}, "twice": {}, "unknown": [], "many": {}})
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
                                       "unknown": [{"part_id": BOX3, "position": "CEB_299XX"}], "many": {}})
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
        # read-only: the position, or a dash for an item of the family's type that has none — nothing is set from an item's page
        self.assertIn('<td class="k">Detector Position</td>', html2)
        for h in (html, html2):
            self.assertNotIn("?item=", h)
            self.assertNotIn(">Change</a>", h)
            self.assertNotIn(">Set</a>", h)
        self.assertNotIn('<td class="k">Detector Position</td>', html3)                              # a type no family takes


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
        cat = positions.normalize(positions.with_generic(positions.seed("fd2_vd")))   # with the voxels, which no convention names (#245)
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
        self.assertNotIn('name="position_move"', html)                                   # not installed yet: nothing to ask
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
        # again at another position: a move, which the form asks about first — without the answer nothing is written
        html = self._go(api, FORM).content.decode()
        self.assertIn(f'value="{P1}" class="cl-dpos"', html)
        self.assertIn(f'data-at="{P1}"><input type="hidden" name="position_move" value="">', html)
        resp = self._go(api, FORM, {"f0-0": P2})
        self.assertEqual([str(m) for m in resp.wsgi_request._messages][-1],
                         f"“Position”: this item is installed at {P1} — moving it to {P2} has to be confirmed")
        self.assertEqual((api.specs[BOX1][positions.KEY], api.post_test.call_count), (P1, 1))
        # the same position again is no move; left blank: the item stays where it is
        self._go(api, FORM, {"f0-0": P2, "position_move": "1"})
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



# ---- the editor (#244) ----------------------------------------------------------

EDIT = PAGE + "edit/"


def _form(raw, key, **change):
    """Family ``key`` as the editor's form shows it."""
    f = raw["families"][key]
    return {"name": f["name"], "prefix": f.get("prefix", ""), "group": positions.group_of(raw, key),
            "types": " ".join(f.get("types") or []), "many": "1" if f.get("many") else "", "fields": positions.field_rows(f["fields"]),
            "table": positions.table_text((raw.get("tables") or {}).get((f.get("bay") or {}).get("table"))),
            **positions.draw_form(f.get("draw")), **change}


def _rows(*lines):
    """Field rows written as ``key | label | options | note``."""
    return [dict(zip(("key", "label", "options", "note"), ([c.strip() for c in line.split("|")] + ["", "", ""])[:4])) for line in lines]


def _boxes(raw, upto):
    """The CE boxes' rows with the box range ending at ``upto``."""
    rows = positions.field_rows(raw["families"]["CEB"]["fields"])
    rows[3]["options"] = f"01-{upto}"
    return rows


def _post(form):
    """A family form as the page posts it: the field rows as four lists."""
    out = {k: v for k, v in form.items() if k != "fields"}
    for c in ("key", "label", "options", "note"):
        out[f"f_{c}"] = [r[c] for r in form["fields"]]
    return out


class EditEngineTest(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.raw = positions.seed("fd2_vd")

    def test_every_family_goes_through_its_form_unchanged(self):
        for key, fam in self.raw["families"].items():
            self.assertEqual(positions.parse_fields(positions.field_rows(fam["fields"]), fam["fields"]), (fam["fields"], []), key)
            self.assertEqual(positions.put_family(self.raw, key, _form(self.raw, key)), (self.raw, []), key)
        for name, table in self.raw["tables"].items():
            self.assertEqual(positions.parse_table(positions.table_text(table)), (table, []), name)
        self.assertEqual(positions.change(self.raw, self.raw), {"adds": [], "removes": [], "parts": []})

    def test_a_range_made_longer_adds_its_names(self):
        new, errors = positions.put_family(self.raw, "CEB", _form(self.raw, "CEB", fields=_boxes(self.raw, 13)))
        self.assertEqual(errors, [])
        ch = positions.change(self.raw, new)
        self.assertEqual((len(ch["adds"]), ch["adds"][0], ch["removes"], ch["parts"]), (160, "CEB_201NNB113", [], ["CEB"]))
        self.assertEqual(positions.problems(positions.normalize(new)), [])
        self.assertEqual(self.raw["families"]["CEB"]["fields"][3]["options"], "01-12")   # the file given is left as it was
        self.assertEqual(new["families"]["CEB"]["draw"], self.raw["families"]["CEB"]["draw"])   # what the form does not reach, too

    def test_fields_that_are_not_fields(self):
        for rows, said in ((_rows("9row | Row | 01-20"), "Field 1: a key is"), (_rows("row | Row | 1 to 20"), "Field 1: the options are"),
                           (_rows("row | Row | 01-20", "row | Row | 01-02"), "Field 2: there is a field row already."),
                           (_rows("row | Row | N=North, N=South"), "Field 1: the options are"), ([], "A family needs a field."),
                           (_rows(" | | "), "A family needs a field.")):
            new, errors = positions.put_family(self.raw, "CEB", _form(self.raw, "CEB", fields=rows))
            self.assertIs(new, self.raw, rows)
            self.assertTrue(errors[0].startswith(said), (rows, errors))
        fields, errors = positions.parse_fields(_rows("wall | Wall | n = North wall , s", "", "side | | 1-4 | from the TCO"))
        self.assertEqual((fields, errors), ([{"key": "wall", "label": "Wall", "options": {"N": "North wall", "S": "S"}},
                                             {"key": "side", "label": "side", "options": "1-4", "note": "from the TCO"}], []))

    def test_a_kept_field_keeps_its_alt_options(self):
        key, fam = next((k, f) for k, f in self.raw["families"].items() if any("alt" in d for d in f["fields"]))
        d = next(d for d in fam["fields"] if "alt" in d)
        got, _ = positions.parse_fields([{**r, "label": "Renamed"} for r in positions.field_rows(fam["fields"])], fam["fields"])
        self.assertEqual(next(g for g in got if g["key"] == d["key"])["alt"], d["alt"])

    def test_a_family_added_moved_and_dropped(self):
        form = {"name": "Camera", "group": "Cameras", "types": f"{CEB_T}, {OTHER_T.lower()}", "fields": _rows("n | Number | 01-04")}
        new, errors = positions.put_family(self.raw, "cam", form, new=True)
        self.assertEqual(errors, [])
        self.assertEqual(new["families"]["CAM"], {"name": "Camera", "types": [CEB_T, OTHER_T],
                                                  "fields": [{"key": "n", "label": "Number", "options": "01-04"}]})
        self.assertEqual(new["groups"][-1], ["Cameras", ["CAM"]])
        self.assertEqual(positions.change(self.raw, new)["adds"], ["CAM_201", "CAM_202", "CAM_203", "CAM_204"])
        self.assertEqual(positions.put_family(new, "CAM", form, new=True)[1], ["There is a CAM family already."])
        self.assertEqual(positions.put_family(self.raw, "CAM", form)[1], ["There is no CAM family."])
        self.assertEqual(positions.put_family(self.raw, "2X", form, new=True)[1], ["A family’s code is capital letters and digits, a letter first."])
        self.assertEqual(positions.put_family(self.raw, "CAM", {**form, "types": "D081", "prefix": "C4"}, new=True)[1],
                         ["A prefix is capital letters.", "D081 is no type id — a letter and 11 digits."])
        moved, _ = positions.put_family(new, "CAM", {**form, "group": "Roof", "prefix": "CM"})
        self.assertEqual((moved["groups"][-1][0], moved["groups"][-1][1][-1], moved["families"]["CAM"]["prefix"]), ("Roof", "CAM", "CM"))
        self.assertEqual(len(moved["groups"]), len(self.raw["groups"]))   # the group left empty is gone
        self.assertEqual(positions.drop_family(moved, "CAM"), self.raw)

    def test_a_new_family_started_from_another(self):
        # the field cage modules: short walls with their own panel codes, a stack by panel and module
        src = self.raw["families"]["FCM"]
        new, errors = positions.put_family(self.raw, "FCX", _form(self.raw, "FCM", name="Field cage extra", prefix=""), new=True, like="FCM")
        fam = new["families"]["FCX"]
        self.assertEqual(errors, [])
        self.assertEqual({**fam, "name": src["name"]}, src)                      # all of it came along — alt, short, draw — but the name
        self.assertIsNot(fam["fields"], new["families"]["FCM"]["fields"])
        self.assertEqual(new["families"]["FCM"], src)
        self.assertEqual([n.replace("FCX_", "FCM_") for n in positions.names(positions.normalize(new), "FCX")], positions.names(positions.normalize(new), "FCM"))
        self.assertEqual(positions.problems(positions.normalize(new)), [])
        self.assertEqual(positions.group_of(new, "FCX"), "Walls")
        # a family with another's prefix does not carry it over: the Top CRPs' copy is not a second CRP_
        new, _ = positions.put_family(self.raw, "TX", _form(self.raw, "TCRP", prefix=""), new=True, like="TCRP")
        self.assertNotIn("prefix", new["families"]["TX"])
        # a penetration's copy reads the same line-and-bay table
        new, _ = positions.put_family(self.raw, "BPX", _form(self.raw, "BPP"), new=True, like="BPP")
        self.assertEqual((new["families"]["BPX"]["bay"], positions.names(positions.normalize(new), "BPX")[0]), (self.raw["families"]["BPP"]["bay"], "BPX_201N-O03"))
        self.assertEqual(positions.put_family(self.raw, "FCX", _form(self.raw, "FCM"), new=True, like="NOPE")[1], ["There is no NOPE family to start from."])
        self.assertEqual(positions.put_family(self.raw, "CEB", _form(self.raw, "CEB"), like="FCM"), (self.raw, []))   # only a new family's

    def test_a_table_row_changed_is_every_familys_that_names_it(self):
        table = positions.table_text(self.raw["tables"]["BPP"])
        first = table.splitlines()[0]
        code = first.split(" = ")[0]
        new, errors = positions.put_family(self.raw, "BPP", _form(self.raw, "BPP", table=table.replace(first, f"{code} = Z99")))
        self.assertEqual(errors, [])
        ch = positions.change(self.raw, new)
        self.assertEqual(ch["parts"], ["table BPP"])
        self.assertEqual({n.split("_")[0] for n in ch["adds"]}, {"BPP", "BDEF", "PDSF"})
        self.assertEqual(len(ch["adds"]), len(ch["removes"]))
        self.assertTrue(positions.put_family(self.raw, "BPP", _form(self.raw, "BPP", table="01N = A3"))[1][0].startswith("Line 1: a row is"))

    def test_size_counts_without_enumerating(self):
        self.assertLess(positions.size(self.raw), positions.MAX_NAMES)
        raw = copy.deepcopy(self.raw)
        raw["families"]["CEB"]["fields"][3]["options"] = "01-2000000"
        self.assertEqual(positions.size(raw) - positions.size(self.raw), 160 * (2000000 - 12))


class EditPageTest(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("w", "w@w.io", "pw"))
        self.raw = _linked()

    def _go(self, api, post=None, get="", roles=None):
        m1, m2 = _mocked(api)
        with m1, m2, mock.patch("explore.views._my_roles", return_value=roles):
            return self.client.post(EDIT + get, post) if post is not None else self.client.get(EDIT + get)

    def _family(self, key="CEB", **change):
        return {"action": "family", "key": key, **_post(_form(self.raw, key, **change))}

    def _boxes(self, upto):
        return _boxes(self.raw, upto)

    def test_a_type_without_a_catalogue_has_nothing_to_edit(self):
        resp = self._go(_api())
        self.assertRedirects(resp, PAGE, fetch_redirect_response=False)

    def test_the_page_lists_families_and_versions(self):
        api = _api([("img1", positions.seed("fd2_vd")), ("img2", self.raw)])
        resp = self._go(api)
        html = resp.content.decode()
        self.assertEqual(DetectorPositions.objects.get().image_id, "img2")   # read from HWDB, kept
        self.assertEqual(len(resp.context["families"]), 21)
        ceb = next(f for f in resp.context["families"] if f["key"] == "CEB")
        self.assertEqual((ceb["group"], ceb["name"], ceb["types"], ceb["n"], ceb["fields"]), ("CRP", "CE box", [CEB_T], 1920, "Row, Column, Half, Box"))
        self.assertIn(f'<a href="{EDIT}?fam=CEB">Edit</a>', html)
        self.assertIn(f'<a class="btn btn-sm" href="{EDIT}?new=1">+ Family</a>', html)
        self.assertEqual([(v["n"], v["image_id"]) for v in resp.context["versions"]], [(2, "img2"), (1, "img1")])
        self.assertEqual(html.count('name="action" value="restore"'), 1)   # the current version has none
        self.assertNotIn("btn-primary", html)                             # nothing here writes
        # the positions page links here
        m1, m2 = _mocked(api)
        with m1, m2, mock.patch("explore.views._my_roles", return_value=None):
            self.assertIn(f'href="{EDIT}">&#9998; Edit positions</a>', self.client.get(PAGE).content.decode())

    def test_a_family_opens_as_a_form_and_the_file_as_text(self):
        api = _api([("img1", self.raw)])
        resp = self._go(api, get="?fam=ceb")
        self.assertEqual(resp.context["form"], _form(self.raw, "CEB"))
        html = resp.content.decode()
        self.assertIn('name="key" class="mono" value="CEB" readonly', html)
        self.assertIn('<input type="text" name="f_options" class="mono opt" value="01-12"', html)
        self.assertEqual(html.count('<input type="text" name="f_key"'), 5)   # its four fields, and the empty row "+ Field" adds
        self.assertIn('<option value="ceb" selected>CE boxes — unit B1, B2 · box 01–12</option>', html)
        self.assertNotIn('name="table"', html)
        pic = resp.context["picture"]                     # the picture: the positions page's data, this family alone
        self.assertEqual((pic["draft"], pic["fam"], pic["n"], list(pic["cat"]["families"]), pic["cat"]["groups"]), (True, "CEB", 1920, ["CEB"], [["", ["CEB"]]]))
        self.assertIn('<script id="dp-data" type="application/json">', html)
        resp = self._go(api, get="?fam=BDEF")
        self.assertEqual((resp.context["bay_table"], resp.context["bay_shared"]), ("BPP", ["BPP", "PDSF"]))
        self.assertIn('name="table"', resp.content.decode())
        resp = self._go(api, get="?text=1")
        self.assertEqual(json.loads(resp.context["text"]), positions.body(self.raw))
        resp = self._go(api, get="?new=1")
        self.assertEqual((resp.context["mode"], resp.context["adding"], resp.context["form"]["fields"], resp.context["picture"]["fam"]), ("family", True, [], ""))

    def test_a_change_is_previewed_then_saved_with_its_reason(self):
        api = _api([("img1", self.raw)])
        resp = self._go(api, self._family(fields=self._boxes(13)))
        pv = resp.context["preview"]
        self.assertEqual((pv["n_adds"], pv["n_removes"], pv["parts"], pv["held"], pv["ok"], pv["base"]), (160, 0, ["CEB"], [], True, "img1"))
        html = resp.content.decode()
        self.assertIn("Adds 160 names, removes 0.", html)
        self.assertIn("<li>CEB_201NNB113</li>", html)
        self.assertIn('<button type="submit" class="btn btn-primary">Save to HWDB</button>', html)
        api.post_component_type_image.assert_not_called()
        save = {"action": "save", "base": pv["base"], "raw": pv["raw"]}
        resp = self._go(api, save)                                   # no reason: asked for, nothing posted
        self.assertEqual(resp.context["errors"], ["Say why: the reason is the version’s comment in HWDB."])
        self.assertEqual(resp.context["mode"], "preview")
        api.post_component_type_image.assert_not_called()
        resp = self._go(api, {**save, "reason": "a 13th box per half"})
        self.assertRedirects(resp, PAGE, fetch_redirect_response=False)
        args, kw = api.post_component_type_image.call_args
        posted = json.loads(args[1].getvalue())
        self.assertEqual((args[0], args[2], kw["comments"]), (DET, FILE, "a 13th box per half — by w"))
        self.assertEqual((posted["families"]["CEB"]["fields"][3]["options"], posted["updated_by"]), ("01-13", "w"))
        row = DetectorPositions.objects.get()
        self.assertEqual((row.image_id, len(positions.names(positions.normalize(row.data), "CEB"))), ("new", 2080))
        ev = ActivityEvent.objects.get()
        self.assertEqual((ev.kind, ev.part_type_id), (ActivityEvent.KIND_CURATION, DET))
        self.assertIn("160 names added, 0 removed — a 13th box per half", ev.summary)

    def test_a_position_an_item_is_at_cannot_be_taken_away(self):
        api = _api([("img1", self.raw)])
        DetectorPositionItem.objects.create(instance="dev", detector=DET, position="CEB_203NCB212", part_id=BOX1, part_type_id=CEB_T)
        DetectorPositionItem.objects.create(instance="dev", detector=DET, position="CEB_203NCB211", part_id=BOX2, part_type_id=CEB_T)
        resp = self._go(api, self._family(fields=self._boxes(11)))
        pv = resp.context["preview"]
        self.assertEqual((pv["n_removes"], pv["ok"]), (160, False))
        self.assertEqual([(h["position"], h["part_id"]) for h in pv["held"]], [("CEB_203NCB212", BOX1)])
        html = resp.content.decode()
        self.assertIn(f'<a href="/hw/dev/part/{BOX1}/">{BOX1}</a>', html)
        self.assertIn("1 removed position held by an item", html)
        self.assertNotIn("Save to HWDB", html)
        resp = self._go(api, {"action": "save", "base": "img1", "raw": pv["raw"], "reason": "r"})   # the Save posted all the same
        self.assertEqual(resp.context["mode"], "preview")
        resp = self._go(api, {"action": "remove", "key": "CEB"})
        self.assertEqual(len(resp.context["preview"]["held"]), 2)
        api.post_component_type_image.assert_not_called()

    def test_what_is_no_catalogue_stays_in_its_form(self):
        api = _api([("img1", self.raw)])
        resp = self._go(api, self._family(fields=_rows("row | Row | 1 to 20")))
        self.assertEqual((resp.context["mode"], resp.context["form"]["fields"]), ("family", _rows("row | Row | 1 to 20")))
        self.assertTrue(resp.context["errors"][0].startswith("Field 1: the options are"))
        self.assertIn('name="f_options" class="mono opt" value="1 to 20"', resp.content.decode())
        resp = self._go(api, self._family())
        self.assertEqual((resp.context["mode"], resp.context["errors"]), ("family", ["Nothing changed."]))
        resp = self._go(api, self._family("BCRU", fields=positions.field_rows(self.raw["families"]["TCRP"]["fields"]), place=""))   # the Top CRPs' names twice
        self.assertEqual(resp.context["mode"], "family")
        self.assertIn("is named twice (TCRP, BCRU).", resp.context["errors"][0])
        resp = self._go(api, self._family(fields=self._boxes(2000000)))
        self.assertEqual(resp.context["errors"], ["This would make 320,002,905 names — a catalogue holds 50,000 at most."])
        for text, said in (("{nope", "Not JSON — "), ("[1]", "Not JSON — the file is one JSON object"), ('{"families": 3}', "This is no catalogue"),
                           ('{"families": {"A": {"fields": [{"key": "n", "options": "1-2"}], "bay": {"at": "x"}}}, "detector": {"digit": "2"}}',
                            "This is no catalogue: a part of it")):
            resp = self._go(api, {"action": "text", "text": text})
            self.assertEqual((resp.context["mode"], resp.context["text"]), ("text", text))
            self.assertTrue(resp.context["errors"][0].startswith(said), (text, resp.context["errors"]))
        self.assertEqual(self._go(api, {"action": "nope"}).status_code, 400)
        self.assertEqual(self._go(api, {"action": "save", "base": "img1", "raw": "[]", "reason": "r"}).status_code, 400)
        api.post_component_type_image.assert_not_called()

    def test_the_text_and_the_document_go_through_the_same_preview(self):
        api = _api([("img1", self.raw)])
        new = copy.deepcopy(self.raw)
        del new["families"]["SST"]
        new["groups"][3][1].remove("SST")
        pv = self._go(api, {"action": "text", "text": json.dumps(new)}).context["preview"]
        self.assertEqual((pv["n_adds"], pv["n_removes"], pv["parts"], pv["ok"]), (0, 16, ["SST", "groups"], True))
        resp = self._go(api, {"action": "document", "doc_name": "EDMS 3327126 v1.1", "doc_url": "https://edms.cern.ch/document/3327126/1.1"})
        pv = resp.context["preview"]
        self.assertEqual((pv["n_adds"], pv["n_removes"], pv["parts"], pv["ok"]), (0, 0, ["document"], True))
        self.assertIn("No position name changes.", resp.content.decode())
        self.assertEqual(json.loads(pv["raw"])["document"], {"name": "EDMS 3327126 v1.1", "url": "https://edms.cern.ch/document/3327126/1.1"})

    def test_a_save_on_an_older_version_is_refused(self):
        api = _api([("img1", positions.seed("fd2_vd")), ("img2", self.raw)])   # someone linked the CE boxes meanwhile
        new, _ = positions.put_family(positions.seed("fd2_vd"), "CEB", _form(positions.seed("fd2_vd"), "CEB", name="Cold box"))
        resp = self._go(api, {"action": "save", "base": "img1", "raw": json.dumps(new), "reason": "r"})
        self.assertEqual(resp.context["errors"], ["A newer version was saved meanwhile — make the change again on it."])
        self.assertEqual(resp.context["mode"], "list")
        api.post_component_type_image.assert_not_called()

    def test_an_older_version_is_restored_as_a_new_one(self):
        old = positions.seed("fd2_vd")
        api = _api([("img1", {**old, "updated_by": "x", "updated": "2026-12-01"}), ("img2", self.raw)])
        resp = self._go(api, {"action": "restore", "image": "img1"})
        pv = resp.context["preview"]
        self.assertEqual((pv["parts"], pv["n_adds"], pv["ok"], pv["reason"]), (["CEB"], 0, True, "Restored the version of 2026-12-01 10:00"))
        self.assertIn('name="reason" value="Restored the version of 2026-12-01 10:00"', resp.content.decode())
        self._go(api, {"action": "save", "base": pv["base"], "raw": pv["raw"], "reason": pv["reason"]})
        self.assertEqual(positions.body(json.loads(api.post_component_type_image.call_args[0][1].getvalue())), old)
        for image in ("img2", "img9"):   # the current one, one that is not this file's
            self.assertEqual(self._go(api, {"action": "restore", "image": image}).status_code, 400)

    def test_editing_needs_one_of_the_types_roles(self):
        api = _api([("img1", self.raw)])
        api.get_component_type.return_value = {"data": {"roles": [{"id": 9, "name": "tester"}]}}
        resp = self._go(api, get="?fam=CEB", roles=[])
        html = resp.content.decode()
        self.assertIn("so the positions cannot be edited here", html)
        self.assertIn('<fieldset class="pe-form" disabled>', html)
        self.assertNotIn(">Preview</button>", html)
        self.assertNotIn("Remove family", html)
        self.assertNotIn("pe-add", html.split("</style>")[-1].split("<script>")[0])   # no "+ Field", no row buttons
        self.assertEqual(resp.context["picture"]["fam"], "CEB")                         # the picture is there to look at
        self.assertEqual(self._go(api, {**self._family(), "action": "draw"}, roles=[]).status_code, 403)
        self.assertEqual(self._go(api, self._family(fields=self._boxes(13)), roles=[]).status_code, 403)
        self.assertEqual(self._go(api, self._family(fields=self._boxes(13)), roles=[{"id": 9, "name": "tester"}]).context["mode"], "preview")
        api.post_component_type_image.assert_not_called()

    def test_hwdb_refusing_the_save_keeps_the_preview(self):
        api = _api([("img1", self.raw)])
        pv = self._go(api, self._family(name="Cold box")).context["preview"]
        api.post_component_type_image.return_value = {"status": "ERROR", "data": "no"}
        resp = self._go(api, {"action": "save", "base": "img1", "raw": pv["raw"], "reason": "r"})
        self.assertEqual((resp.context["errors"], resp.context["mode"]), (["HWDB rejected it — no"], "preview"))
        self.assertEqual(DetectorPositions.objects.get().image_id, "img1")
        self.assertFalse(ActivityEvent.objects.exists())

    def test_how_a_family_is_drawn_is_the_forms(self):
        raw = self.raw
        for key, fam in raw["families"].items():   # every family's drawing goes through the form unchanged
            self.assertEqual(positions._draw(fam.get("draw"), positions.draw_form(fam.get("draw")), fam["fields"]), (fam["draw"], []), key)
        self.assertEqual(positions.draw_form(raw["families"]["FCP"]["draw"]),
                         {"plan": "walls", "place": "stack", "place_note": "", "stack_row": "-", "stack_col": "side"})
        # the membrane PD modules: a stack by its last field, the gap the form does not reach kept
        new, errors = positions.put_family(raw, "PDW", _form(raw, "PDW", stack_col="mod", stack_row="-", place_note="Seen from inside."))
        self.assertEqual((errors, new["families"]["PDW"]["draw"]),
                         ([], {"plan": "walls", "place": "stack", "gapAfter": 4, "stack": {"row": None, "col": "mod"}, "placeNote": "Seen from inside."}))
        back, _ = positions.put_family(new, "PDW", _form(new, "PDW", stack_col="", stack_row="", place_note=""))
        self.assertEqual(back, raw)
        for change, said in (({"plan": "walls"}, "Along the walls, the second field’s codes are N and S."),
                             ({"plan": "roof"}, "That is no way to draw a family."), ({"place": "moon"}, "That is no way to draw a family."),
                             ({"place": "stack", "stack_row": "row"}, "A stack’s rows and columns are fields after the first two.")):
            self.assertEqual(positions.put_family(raw, "CEB", _form(raw, "CEB", **change))[1], [said], change)
        # a new family has no drawing to say until it is given one
        form = {"name": "Camera", "fields": _rows("row | Row | 01-20", "wall | Wall | N=North wall, S=South wall", "n | Number | 1-3")}
        self.assertNotIn("draw", positions.put_family(raw, "CAM", form, new=True)[0]["families"]["CAM"])
        new, errors = positions.put_family(raw, "CAM", {**form, "plan": "walls", "place": "stack"}, new=True)
        self.assertEqual((errors, new["families"]["CAM"]["draw"]), ([], {"plan": "walls", "place": "stack"}))

    def test_the_picture_is_redrawn_from_the_form_and_writes_nothing(self):
        api = _api([("img1", self.raw)])
        resp = self._go(api, {**self._family(fields=self._boxes(13)), "action": "draw"})
        j = resp.json()
        self.assertEqual((j["errors"], j["draft"], j["fam"], j["n"], list(j["cat"]["families"])), ([], True, "CEB", 2080, ["CEB"]))
        self.assertEqual(j["cat"]["families"]["CEB"]["fields"][3]["options"][-1], ["13", "box 13"])
        self.assertEqual(j["cat"]["families"]["CEB"]["draw"]["place"], "ceb")
        j = self._go(api, {**self._family(fields=_rows("row | Row | 1 to 20")), "action": "draw"}).json()   # what the form has wrong, no picture
        self.assertEqual(list(j), ["errors"])
        self.assertTrue(j["errors"][0].startswith("Field 1: the options are"))
        j = self._go(api, {**self._family("BCRU", fields=positions.field_rows(self.raw["families"]["TCRP"]["fields"]), place=""), "action": "draw"}).json()
        self.assertIn("is named twice (TCRP, BCRU).", j["errors"][0])                                       # and what the catalogue would
        new = {"action": "draw", "new": "1", "key": "cam", "name": "Camera", "plan": "grid", "place": "",
               **{k: v for k, v in _post({"fields": _rows("n | Number | 01-04")}).items()}}
        j = self._go(api, new).json()
        self.assertEqual((j["errors"], j["fam"], j["n"], j["cat"]["groups"]), ([], "CAM", 4, [["", ["CAM"]]]))
        api.post_component_type_image.assert_not_called()
        self.assertEqual(DetectorPositions.objects.get().data, self.raw)

    def test_a_new_family_starts_from_an_existing_one(self):
        api = _api([("img1", self.raw)])
        resp = self._go(api, get="?new=1&from=FCM")
        c, html = resp.context, resp.content.decode()
        self.assertEqual((c["mode"], c["adding"], c["like"], c["fam_key"]), ("family", True, "FCM", ""))
        self.assertEqual(c["form"], _form(self.raw, "FCM", name="", prefix=""))   # its fields, group and drawing; a name and a code of its own
        self.assertEqual((c["picture"]["fam"], c["picture"]["n"]), ("FCM", 192))   # the picture: the one it starts from, until it has a code
        self.assertIn('<option value="FCM" selected>FCM — Field cage module</option>', html)
        self.assertIn(f'action="{EDIT}?new=1&amp;from=FCM"', html)
        self.assertIn('name="key" class="mono" value="" required', html)
        self.assertEqual(self._go(api, get="?new=1&from=NOPE").context["like"], "")
        self.assertEqual(self._go(api, get="?fam=CEB&from=FCM").context["form"], _form(self.raw, "CEB"))   # only a new family's
        post = {"action": "draw", "new": "1", "like": "FCM", "key": "fcx", **_post(_form(self.raw, "FCM", name="Field cage extra", prefix=""))}
        j = self._go(api, post).json()
        self.assertEqual((j["errors"], j["fam"], j["n"], j["cat"]["families"]["FCX"]["short"]), ([], "FCX", 192, ["00", "11"]))
        pv = self._go(api, {**post, "action": "family"}).context["preview"]
        self.assertEqual((pv["n_adds"], pv["n_removes"], pv["parts"], pv["ok"]), (192, 0, ["FCX", "groups"], True))
        self.assertEqual(json.loads(pv["raw"])["families"]["FCX"]["fields"][2]["alt"], self.raw["families"]["FCM"]["fields"][2]["alt"])
        resp = self._go(api, {**post, "action": "family", "key": "FCM"})                # a code that is taken: the form again, still from FCM
        self.assertEqual((resp.context["errors"], resp.context["like"]), (["There is a FCM family already."], "FCM"))

    def test_remove_family_asks_first(self):
        html = self._go(_api([("img1", self.raw)]), get="?fam=CEB").content.decode()
        self.assertIn('id="pe-rm" data-at="CEB" data-what="1920 positions">Remove family</button>', html)
        self.assertIn('<dialog class="rm-dlg" id="rm-dlg"', html)
        self.assertNotIn("rm-dlg", self._go(_api([("img1", self.raw)]), get="?new=1").content.decode())   # a new family has nothing to remove


# ---- positions any item may take (#245) -----------------------------------------

CABLE1, CABLE2 = "D08100500001-00001", "D08100500001-00002"   # a type no family takes
G1, G2 = "VOX_207NN1", "VOX_207NN4"   # two voxels of one column: under the roof, under the cathode


def _generic():
    return positions.with_generic(_linked())


class GenericEngineTest(TestCase):
    def test_the_generic_families_are_added_once_in_a_group_of_their_own(self):
        raw = _linked()
        new = positions.with_generic(raw)
        cat = positions.normalize(new)
        self.assertEqual(new["groups"][-1], ["Generic", ["VOX"]])
        self.assertEqual(new["groups"][:-1], raw["groups"])
        self.assertEqual((cat["families"]["VOX"]["many"], len(positions.names(cat, "VOX"))), (True, 480))   # 20 rows, 4 columns, 6 levels: above the roof, and five in the cryostat
        self.assertEqual((positions.names(cat, "VOX")[0], positions.names(cat, "VOX")[-1]), ("VOX_201NN0", "VOX_220SS5"))
        self.assertEqual(positions.problems(cat), [])
        self.assertEqual(positions.parse(cat, "vox 207 nn 1")[:2], ("VOX", {"row": "07", "col": "NN", "level": "1"}))
        self.assertEqual(positions.index(cat, "VOX")["07|NN|1"], G1)   # what the 3D map finds a voxel by
        self.assertIs(positions.with_generic(new), new)
        self.assertEqual(len(positions.generic_names(cat)), 480)
        self.assertFalse(any(f["many"] for f in positions.normalize(raw)["families"].values()))
        # a file that has one of them keeps its own; a detector without generic families is left alone
        mine = copy.deepcopy(raw)
        mine["families"]["VOX"] = {"name": "Mine", "fields": [{"key": "n", "options": "1-2"}]}
        self.assertIs(positions.with_generic(mine), mine)
        other = {**raw, "detector": {"name": "FD1-HD", "digit": "1"}}
        self.assertIs(positions.with_generic(other), other)

    def test_any_type_goes_to_them_after_its_own_families(self):
        cat = positions.normalize(_generic())
        self.assertEqual(positions.families_of(cat, CEB_T), ["CEB"])                       # the plan's count: its own alone
        self.assertEqual(positions.families_of(cat, CEB_T, generic=True), ["CEB", "VOX"])
        self.assertEqual(positions.families_of(cat, "D08100500001", generic=True), ["VOX"])
        self.assertEqual(positions.families_of(cat, "D08100500001"), [])
        self.assertEqual(positions.types_of(cat), [CEB_T])

    def test_which_detector_an_item_of_any_type_goes_to(self):
        positions.cache("dev", DET, _linked(), "a")
        self.assertEqual((positions.detector_of("dev", CEB_T, generic=True), positions.detector_of("dev", "D08100500001", generic=True)), (DET, ""))
        positions.cache("dev", DET, _generic(), "b")
        self.assertEqual((positions.detector_of("dev", "D08100500001", generic=True), positions.detector_of("dev", "D08100500001")), (DET, ""))
        positions.cache("dev", "Z00100600009", positions.with_generic(positions.seed("fd2_vd")), "c")   # a second detector with them: which is not said
        self.assertEqual((positions.detector_of("dev", "D08100500001", generic=True), positions.detector_of("dev", CEB_T, generic=True)), ("", DET))

    def test_many_items_at_one_position_are_no_problem(self):
        cat = positions.normalize(_generic())
        for pid, name in ((BOX1, P1), (BOX2, P1), (BOX3, G1), (CABLE1, G1), (CABLE2, G2)):
            positions.place("dev", DET, pid, name)
        self.assertEqual(positions.state(cat, "dev", DET), {"held": {P1: BOX1}, "twice": {P1: [BOX1, BOX2]}, "unknown": [],
                                                            "many": {G1: [BOX3, CABLE1], G2: [CABLE2]}})

    def test_the_family_form_says_many(self):
        raw = _generic()
        self.assertEqual(positions.put_family(raw, "VOX", _form(raw, "VOX")), (raw, []))
        one, _ = positions.put_family(raw, "VOX", _form(raw, "VOX", many=""))
        self.assertNotIn("many", one["families"]["VOX"])
        many, _ = positions.put_family(raw, "SST", _form(raw, "SST", many="1"))
        self.assertIs(many["families"]["SST"]["many"], True)
        self.assertEqual(positions.change(raw, many), {"adds": [], "removes": [], "parts": ["SST"]})


class GenericPageTest(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("w", "w@w.io", "pw"))
        positions.cache("dev", DET, _generic(), "img1")

    def _go(self, api, post=None, get="", url=PAGE):
        m1, m2 = _mocked(api)
        with m1, m2, mock.patch("explore.views._my_roles", return_value=None):
            return self.client.post(url, post) if post is not None else self.client.get(url + get)

    def _api(self, specs=None):
        return _items_api(specs if specs is not None else {}, stored=[("img1", _generic())])

    def test_items_of_any_type_share_a_position(self):
        api = self._api()
        for pid in (CABLE1, BOX1, CABLE2):
            resp = self._go(api, {"action": "install", "part_id": pid, "position": "vox 207nn1"})
            self.assertEqual((resp.status_code, resp.json().get("ok")), (200, True), (pid, resp.json()))
        self.assertEqual(resp.json()["many"], {G1: [BOX1, CABLE1, CABLE2]})
        self.assertEqual((resp.json()["held"], resp.json()["twice"]), ({}, {}))
        self.assertEqual({pid: d[positions.KEY] for pid, d in api.specs.items()}, {CABLE1: G1, BOX1: G1, CABLE2: G1})
        self.assertIn(f"{CABLE1} installed at {G1}", [e.summary for e in ActivityEvent.objects.all()])
        # one name an item: to a second segment it is asked about, then moved; a family of its own still refuses another type
        resp = self._go(api, {"action": "install", "part_id": CABLE2, "position": G2})
        self.assertEqual(resp.json()["at"], G1)
        resp = self._go(api, {"action": "install", "part_id": CABLE2, "position": G2, "move": "1"})
        self.assertEqual(resp.json()["many"], {G1: [BOX1, CABLE1], G2: [CABLE2]})
        self.assertEqual(self._go(api, {"action": "install", "part_id": CABLE1, "position": P1}).status_code, 400)
        # Remove names the item
        resp = self._go(api, {"action": "remove", "part_id": CABLE1, "position": G1})
        self.assertEqual((resp.json()["ok"], resp.json()["many"]), (True, {G1: [BOX1], G2: [CABLE2]}))
        self.assertNotIn(positions.KEY, api.specs[CABLE1])

    def test_the_page_carries_who_is_at_them(self):
        positions.place("dev", DET, CABLE1, G1)
        positions.place("dev", DET, BOX1, G1)
        resp = self._go(self._api(), get=f"?pos={G1}")
        page = resp.context["page"]
        self.assertEqual((page["many"], page["held"], page["cat"]["families"]["VOX"]["many"], page["cat"]["families"]["CEB"]["many"]),
                         ({G1: [BOX1, CABLE1]}, {}, True, False))
        self.assertEqual((resp.context["n_families"], resp.context["n_positions"]), (22, 5305))

    def test_refresh_reads_the_items_no_types_listing_has(self):
        # the table: a cable at a roof segment (its type is no family's), one HWDB has moved, one HWDB has taken off, one that cannot be read
        specs = {BOX1: {positions.KEY: G1}, CABLE1: {positions.KEY: G1}, CABLE2: {positions.KEY: G2}, "D08100500001-00003": {}}
        api = self._api(specs)
        for pid, name in ((CABLE1, G1), (CABLE2, G1), ("D08100500001-00003", G1), ("D08100500001-00004", G2), ("D08100600001-00001", P2)):
            positions.place("dev", DET, pid, name)
        was = api.get_component.side_effect

        def get(pid):
            if pid.endswith("-00004"):
                raise requests.ConnectionError("down")
            return was(pid)
        api.get_component.side_effect = get
        resp = self._go(api, {"action": "refresh"})
        self.assertEqual(resp.json()["many"], {G1: [BOX1, CABLE1], G2: [CABLE2, "D08100500001-00004"]})
        self.assertEqual((resp.json()["held"], resp.json()["failed"]), ({}, []))   # the unlinked type's row at a family's own position goes, as before
        self.assertEqual(sorted(c.args[0] for c in api.get_component.call_args_list), [CABLE1, CABLE2, "D08100500001-00003", "D08100500001-00004"])

    def test_labels_of_everyone_at_a_position(self):
        for pid, name in ((BOX1, P1), (CABLE1, G1), (CABLE2, G1)):
            positions.place("dev", DET, pid, name)
        with mock.patch("explore.views.labels.build_pdf", return_value=b"%PDF") as pdf:
            self._go(self._api(), get=f"?labels={G1},{P1},{G2}")
            self.assertEqual([(d["part_id"], d["lines"]) for _l, d in pdf.call_args[1]["pairs"]], [(CABLE1, [G1]), (CABLE2, [G1]), (BOX1, [P1])])
            self._go(self._api(), get=f"?labels={G1}&pid={CABLE2}")   # one of them, named
            self.assertEqual([d["part_id"] for _l, d in pdf.call_args[1]["pairs"]], [CABLE2])

    def test_an_item_of_any_type_has_no_row_on_its_page_and_the_way_in_its_checklist(self):
        # no Detector Position row on the page of an item whose type no family takes — nothing is set by hand there
        api = self._api({CABLE1: {}, CABLE2: {positions.KEY: G1}, BOX1: {}})
        html = self._go(api, url=f"/hw/dev/part/{CABLE1}/").content.decode()
        self.assertNotIn("Detector Position</td>", html)
        self.assertNotIn(f"?item={CABLE1}", html)
        # one that is at a voxel shows it, with the way to it and its label
        html = self._go(api, url=f"/hw/dev/part/{CABLE2}/").content.decode()
        self.assertIn(f'<a class="mono" href="{PAGE}?pos={G1}">{G1}</a>', html)
        self.assertIn('id="pd-pos-print"', html)
        self.assertNotIn(f"?item={CABLE2}", html)
        with self.subTest("checklist field"):
            from explore import views
            req = mock.Mock(resolver_match=None)
            with mock.patch("explore.views._rev", return_value=PAGE):
                positions.place("dev", DET, BOX2, P2)
                positions.place("dev", DET, CABLE2, G1)
                spot = views._checklist_position(req, "dev", CABLE1)
                self.assertEqual((spot["detector"], len(spot["free"]), spot["free"][0], spot["at"]), (DET, 480, "VOX_201NN0", ""))
                self.assertEqual(views._checklist_position(req, "dev", CABLE2)["at"], G1)
                box = views._checklist_position(req, "dev", BOX1)
                self.assertEqual((len(box["free"]), P2 in box["free"], G1 in box["free"]), (1919 + 480, False, True))

    def test_the_map_carries_the_voxels_and_who_is_in_them(self):
        for pid in (CABLE1, BOX1):
            positions.place("dev", DET, pid, G1)
        positions.place("dev", DET, CABLE2, G2)
        dp = self._go(self._api(), url=MAP).context["map"]["dp"]
        self.assertEqual((dp["many"], dp["held"]), ({G1: [BOX1, CABLE1], G2: [CABLE2]}, {}))
        self.assertEqual((dp["families"]["VOX"]["many"], dp["families"]["CEB"]["many"], dp["families"]["VOX"]["index"]["07|NN|4"]), (True, False, G2))
        self.assertEqual(dp["order"][-1], "VOX")
        self.assertIn("VOX", self._go(self._api(), get=f"?pos={G1}").context["page"]["drawn"])   # Show on 3D map, for a voxel

    def test_the_editor_offers_the_generic_families_and_the_flag(self):
        positions.cache("dev", DET, _linked(), "img1")
        api = _api([("img1", _linked())])
        resp = self._go(api, url=EDIT)
        self.assertEqual(resp.context["generic"], ["VOX"])
        self.assertIn('id="pe-generic"', resp.content.decode())
        pv = self._go(api, {"action": "generic"}, url=EDIT).context["preview"]
        self.assertEqual((pv["n_adds"], pv["n_removes"], pv["parts"], pv["ok"]), (480, 0, ["VOX", "groups"], True))
        positions.cache("dev", DET, _generic(), "img1")
        api = _api([("img1", _generic())])
        resp = self._go(api, url=EDIT)
        self.assertEqual((resp.context["generic"], [f["key"] for f in resp.context["families"] if f["many"]]), ([], ["VOX"]))
        self.assertNotIn("pe-generic", resp.content.decode())
        self.assertEqual(self._go(api, {"action": "generic"}, url=EDIT).context["errors"], ["Nothing changed."])
        html = self._go(api, url=EDIT + "?fam=VOX").content.decode()
        self.assertIn('<input type="checkbox" name="many" value="1" checked>', html)
        self.assertIn('<input type="checkbox" name="many" value="1">', self._go(api, url=EDIT + "?fam=CEB").content.decode())
        raw = _generic()
        post = {"action": "family", "key": "SST", **_post(_form(raw, "SST", many="1"))}
        pv = self._go(api, post, url=EDIT).context["preview"]
        self.assertEqual((pv["parts"], json.loads(pv["raw"])["families"]["SST"]["many"]), (["SST"], True))


# ---- the way to a position (#256) -----------------------------------------------

CHILD, MID, SHIP = f"{OTHER_T}-00001", f"{OTHER_T}-00002", "D08100900001-00001"


class RouteTest(TestCase):
    """An item without a Detector Position follows the item it is inside
    (Chao 2026-12-22); a cable's ends are where its devices are. The page
    is given what the who-is-where table knows and the address to ask for
    the rest — its first render reads nothing for it."""

    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("w", "w@w.io", "pw"))
        positions.cache("dev", DET, _generic(), "img1")
        positions.place("dev", DET, BOX1, P1)

    def _get(self, url, up=None, api=None):
        api, up = api or _items_api(), up or {}
        api.get_container.side_effect = lambda p: {"data": [] if p not in up else [
            {"operation": "mount", "created": "2026-07-01", "functional_position": "Slot 1",
             "container": {"part_id": up[p], "component_type": {"name": "A type"}}}]}
        m1, m2 = _mocked(api)
        with m1, m2, mock.patch("explore.views.curation.is_shipping_type", side_effect=lambda inst, t: SHIP.startswith(t)):
            return self.client.get(url), api

    def test_a_child_is_where_its_parent_is(self):
        resp, api = self._get(f"/hw/dev/part/{CHILD}/", {CHILD: BOX1})
        self.assertEqual(resp.context["route"], {"cable": False, "lines": [{
            "end": "", "position": "Slot 1", "typed": "", "up": "", "at": {"name": P1, "url": f"{PAGE}?pos={P1}", "map": ""},
            "chain": [{"part_id": BOX1, "type_name": "A type", "url": f"/hw/dev/part/{BOX1}/"}]}]})
        html = resp.content.decode()
        self.assertIn('id="pd-route-data"', html)
        self.assertIn('<tr hidden><td class="k">Detector Position</td>', html)   # shown by the script, a position being found
        self.assertEqual([c.args[0] for c in api.get_container.call_args_list], [CHILD])   # the page's own read, no other
        # a position the map draws has the way to it
        positions.place("dev", DET, BOX1, G1)
        at = self._get(f"/hw/dev/part/{CHILD}/", {CHILD: BOX1})[0].context["route"]["lines"][0]["at"]
        self.assertEqual(at["map"], f"/hw/dev/installation/{DET}/map/?pos={G1}")

    def test_a_parent_without_one_is_asked_about_after_the_page(self):
        up = {CHILD: MID, MID: BOX1, BOX1: SHIP}
        line = self._get(f"/hw/dev/part/{CHILD}/", up)[0].context["route"]["lines"][0]
        self.assertEqual((line["at"], line["up"]), (None, f"/hw/dev/ancestors/{MID}/"))
        chain = self._get(line["up"], up)[0].json()["ancestors"]
        self.assertEqual([(c["part_id"], c["at"] and c["at"]["name"], c["stop"]) for c in chain],
                         [(BOX1, P1, False), (SHIP, None, True)])   # a shipping box is no place in the detector

    def test_no_way_for_an_item_with_a_position_without_a_parent_or_in_a_box(self):
        resp, _ = self._get(f"/hw/dev/part/{BOX1}/", {BOX1: BOX2}, _items_api({BOX1: {positions.KEY: P1}}))
        self.assertIsNone(resp.context["route"])
        self.assertNotIn('id="pd-route', resp.content.decode())
        resp, _ = self._get(f"/hw/dev/part/{CHILD}/")
        self.assertIsNone(resp.context["route"])
        self.assertNotIn('<td class="k">Detector Position</td>', resp.content.decode())
        self.assertIsNone(self._get(f"/hw/dev/part/{CHILD}/", {CHILD: SHIP})[0].context["route"])
        # an item of a family's type has its row, a dash until a position is found above it
        html = self._get(f"/hw/dev/part/{BOX2}/", {BOX2: MID})[0].content.decode()
        self.assertIn('<tr><td class="k">Detector Position</td>', html)
        self.assertIn('<div id="pd-route">&mdash;</div>', html)

    def test_a_cable_has_a_line_per_connection(self):
        from explore import cabling
        api = _items_api({CHILD: {cabling.LOCATION_KEY: "Rack 3"}})
        records = api.get_component.side_effect
        api.get_component.side_effect = lambda pid: {"data": {**records(pid)["data"], "category": "cable" if pid == CABLE1 else "generic"}}
        api.get_component_type.return_value = {"data": {"connectors": {"A:1": None, "B:1": None, "B:2": None}}}
        api.get_subcomponents.side_effect = lambda pid: {"data": [] if pid != CABLE1 else [
            {"part_id": f"{BOX1}.Flange 1", "operation": "mount", "type_name": "CE box", "cable_connector": "A:1"},
            {"part_id": f"{CHILD}.Port 2", "operation": "mount", "type_name": "A device", "cable_connector": "B:1"}]}
        resp, api = self._get(f"/hw/dev/part/{CABLE1}/", api=api)
        route = resp.context["route"]
        self.assertTrue(route["cable"])
        self.assertEqual([(ln["end"], ln["position"], ln["chain"][0]["part_id"], ln["at"] and ln["at"]["name"], ln["typed"], ln["up"])
                          for ln in route["lines"]],
                         [("A:1", "Flange 1", BOX1, P1, "", ""), ("B:1", "Port 2", CHILD, None, "Rack 3", f"/hw/dev/ancestors/{CHILD}/")])
        # the Cable ends drawing is handed them (Chao 2026-12-22: one pane) — no card of their own, no line of text under it
        html = resp.content.decode()
        self.assertLess(html.index("<h2>Cable ends</h2>"), html.index('id="pd-route-data"'))
        self.assertLess(html.index('id="pd-route-data"'), html.index('id="cable-diagram"'))
        self.assertNotIn("<h2>Detector Positions</h2>", html)
        self.assertNotIn("cbl-hint", html)
        # a cable connected to nothing has none
        api.get_subcomponents.side_effect = lambda pid: {"data": []}
        resp, _ = self._get(f"/hw/dev/part/{CABLE1}/", api=api)
        self.assertIsNone(resp.context["route"])
        self.assertNotIn('id="pd-route-data"', resp.content.decode())
