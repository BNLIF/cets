"""Tests for the catalogue of Detector Positions (#241): the FD2-VD seed's
names against the naming convention's own counts and examples, reading a
name back, what keeps a catalogue from being saved, and the page that
starts one on a type and keeps the local copy. HWDB is mocked.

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

from explore import positions
from explore.models import DetectorPositions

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
