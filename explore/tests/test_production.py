"""#199/#200: the production status per consortium — a plan on each
component type (``Production_plan_<type>.json``), a component list on the
consortium type (``Production_list_<type>.json``), the table generated
from both plus the mirror's counts; the plan and list pages, the type
page's Plan line and plan feed, the Detector area's pages; the ``month``
/ ``date`` column kinds and the cell text editor that stay from #199.
HWDB mocked — no network.

    python manage.py test explore.tests.test_production
"""

import json
from datetime import date
from unittest import mock

import requests
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from explore import checklistforms, navigation, production
from explore.models import ActivityEvent, ConsortiumTypeOverride, HwdbComponentEvent, HwdbTestEvent, ProductionCount, ProductionList, ProductionPlan
from explore.tests.test_events import _node
from hwdb.api_client import FnalDbApiClient

PTID = "Z00100600001"           # the consortium's virtual type (dev; marked from its type page)
SIPM, PDS = "D00400300001", "Z10400100001"
LIST = {"rows": [{"type": SIPM, "label": "SiPM boards (6 SiPMs)"}, {"type": PDS}]}
PLAN = {"needed": 48000, "completed_by": "2026-12", "needed_by": "2028-05",
        "comment": "<green>**Near completion**</green>\n\n- HPK all tested\n- FBK 90% tested",
        "updated_by": "chaoz", "updated": "2026-10-08"}
TABLE_SCHEMA = {
    "name": "Dates", "test_type_name": "Dates",
    "sections": [{"title": "Table", "fields": [
        {"type": "table", "label": "Components",
         "columns": ["Type IDs", {"label": "PRR date", "month": True}, "Needed",
                     {"label": "Completed by", "month": True}, {"label": "Received", "date": True}],
         "rows": ["Rails and cables"]},
    ]}],
}


def _api(lst=LIST, plans=None, images=None, files=None):
    """A mocked client: the consortium type carries the list, each type in
    ``plans`` its plan (newest of two versions), everything by image id."""
    plans = {SIPM: PLAN} if plans is None else plans
    api = mock.MagicMock(spec=FnalDbApiClient)   # the client's real interface: a helper mistaken for a view (api.user) must fail here
    files = {"l1": lst, "org": {"name": "Organizer", "organizer": True, "sections": []},
             "wf": {"name": "Workflow", "organizer": True, "sections": []}, "plain": {"name": "Plain", "sections": []},
             **(files or {})}
    listing = {PTID: [{"image_id": "l1", "image_name": f"Production_list_{PTID}.json",
                       "created": "2026-10-08T10:00:00", "comments": "first list"},
                      {"image_id": "org", "image_name": f"Checklist_{PTID}_Organizer.json",
                       "created": "2026-10-08T00:00:00"}]}
    for tid, p in plans.items():
        old = {**p, "needed_by": "2028-01", "updated_by": "hajime3", "updated": "2026-10-01"}
        files[f"p-{tid}-new"], files[f"p-{tid}-old"] = p, old
        listing[tid] = [{"image_id": f"p-{tid}-old", "image_name": f"Production_plan_{tid}.json",
                         "created": "2026-10-01T09:00:00", "comments": "initial"},
                        {"image_id": f"p-{tid}-new", "image_name": f"Production_plan_{tid}.json",
                         "created": "2026-10-08T10:00:00", "comments": "schedule moved"}]
    for tid, rows in (images or {}).items():
        listing[tid] = rows
    api.get_component_type_images.side_effect = lambda t: {"data": listing.get(t, [])}
    api.get_images.side_effect = lambda pid: {"data": []}   # an item's attachments: none unless a test says so
    api.get_image_response.side_effect = lambda iid: mock.Mock(content=json.dumps(files[iid]).encode())
    api.post_component_type_image.return_value = {"status": "OK", "image_id": "new"}
    api.whoami.return_value = {"data": {"architect": True, "username": "chaoz"}}
    return api


def _batch_items(api, items, pages=1):
    """#261: ``api`` lists ``items`` — (status, the number under "Batch
    quantity" or None) — as the items of any type, ``pages`` pages of them."""
    rows = [{"part_id": f"X-{i:05d}", "status": {"id": 1, "name": st} if st else None,
             "specifications": [{"DATA": {"old": 1}}, {"DATA": {"General batch information": {"Batch quantity": n}} if n is not None else {"DATA": {}}}]}
            for i, (st, n) in enumerate(items)]
    size = -(-len(rows) // pages) or 1

    def listed(method, endpoint, params=None, **kw):
        page = (params or {}).get("page", 1)
        return {"data": rows[(page - 1) * size:page * size], "pagination": {"pages": pages}}
    api._make_request.side_effect = listed


def _mocked(api):
    return (mock.patch("explore.views.mint_for", return_value="bearer"),
            mock.patch("explore.views.FnalDbApiClient", return_value=api))


def _forget_role(client):
    """Drop the session-cached architect flag so the next request asks whoami again."""
    s = client.session
    for k in [k for k in s.keys() if k.startswith("hwdb_architect_")]:
        del s[k]
    s.save()


class ColumnKindsTest(TestCase):
    """The ``month`` and ``date`` column kinds of #199 stay (Chao)."""

    def test_month_and_date_columns(self):
        s = checklistforms.normalize(TABLE_SCHEMA, "x")
        self.assertNotIn("status", s)   # the status flag is gone (#200)
        f = s["sections"][0]["fields"][0]
        self.assertEqual(f["months"], ["PRR date", "Completed by"])
        self.assertEqual(f["dates"], ["Received"])
        self.assertFalse(f["to_spec"])   # nothing forces → Specs any more
        data = {"Table": {"Components": {"Rails and cables": {"PRR date": "2022-10", "Received": "2026-09-15"}}}}
        b = checklistforms.bind(s, {"DATA": data})["sections"][0]["fields"][0]
        prr, rec = b["trows"][0]["cells"][1], b["trows"][0]["cells"][4]
        self.assertTrue(prr["month"]); self.assertEqual(prr["value"], "2022-10")
        self.assertTrue(rec["date"]); self.assertNotIn("month", rec)
        from django.template.loader import render_to_string
        html = render_to_string("explore/_checklist_cell.html", {"c": rec, "f": b, "forloop": {"counter0": 4}})
        self.assertIn('<input type="date" name="f0-0-r0-c4" value="2026-09-15" placeholder="YYYY-MM-DD"', html)
        parsed = checklistforms.parse(s, {"f0-0-r0-c1": "2027-05", "f0-0-r0-c2": "1500", "f0-0-r0-c4": "2026-09-15"})
        self.assertEqual(parsed["Table"]["Components"]["Rails and cables"],
                         {"PRR date": "2027-05", "Needed": 1500, "Received": "2026-09-15"})

    def test_editor_has_no_status_checkbox(self):
        self.client.force_login(get_user_model().objects.create_user("e", "e@e.io", "pw"))
        m1, m2 = _mocked(_api())
        with m1, m2:
            html = self.client.get(f"/hw/dev/checklist-config/{PTID}/").content.decode()
        self.assertNotIn("f-status", html)
        self.assertIn('return typeof rw === "string" ? { label: rw } : rw;', html)   # bare-string rows still work


class RetiredChecklistTest(TestCase):
    """Chao 2026-10-08: a ``retired`` checklist stays in HWDB (type images are
    never deleted) but is left off item pages and choosers; the editor
    still lists it so it can come back."""

    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("r", "r@r.io", "pw"))

    def test_flag_listing_and_editor(self):
        self.assertTrue(checklistforms.normalize({"name": "x", "retired": True, "sections": []}, "x")["retired"])
        self.assertFalse(checklistforms.normalize({"name": "x", "sections": []}, "x")["retired"])
        api = _api(images={PTID: [
            {"image_id": "a", "image_name": f"Checklist_{PTID}_Old.json", "created": "2026-10-01T00:00:00",
             "comments": "Consortium checklist schema (Explorer editor)"},
            {"image_id": "b", "image_name": f"Checklist_{PTID}_Old.json", "created": "2026-10-08T00:00:00",
             "comments": "Consortium checklist schema (Explorer editor) [retired]"},
            {"image_id": "c", "image_name": f"Checklist_{PTID}_Live.json", "created": "2026-10-08T00:00:00",
             "comments": "Consortium checklist schema (Explorer editor)"}]})
        self.assertEqual([(r["name"], r["retired"]) for r in checklistforms.available(api, PTID)], [("Live", False), ("Old", True)])
        self.assertEqual([r["name"] for r in checklistforms.active(api, PTID)], ["Live"])
        m1, m2 = _mocked(api)
        with m1, m2:
            self.assertEqual(self.client.get(f"/hw/dev/checklist-names/{PTID}/").json(), {"checklists": ["Live"]})
            html = self.client.get(f"/hw/dev/checklist-config/{PTID}/").content.decode()
            self.assertIn('<input type="checkbox" id="f-retired"> hidden from item pages', html)
            self.assertIn('class="ec-retired" title="Retired — not shown on item pages">Old ✎</a>', html)
            self.assertIn(">Live ✎</a>", html)
            # saving a retired schema marks the HWDB comment so listings know without loading it
            self.client.post(f"/hw/dev/checklist-config/{PTID}/", {
                "cl_name": "Old", "config_json": json.dumps({"name": "Old", "test_type_name": "T", "retired": True, "sections": []})})
            self.assertEqual(api.post_component_type_image.call_args.kwargs["comments"], "Consortium checklist schema (Explorer editor) [retired]")
            self.client.post(f"/hw/dev/checklist-config/{PTID}/", {
                "cl_name": "Old", "config_json": json.dumps({"name": "Old", "test_type_name": "T", "sections": []})})
            self.assertEqual(api.post_component_type_image.call_args.kwargs["comments"], "Consortium checklist schema (Explorer editor)")


class EngineTest(TestCase):
    def test_normalize_plan_and_list(self):
        self.assertEqual(production.normalize_plan({"needed": "1,500", "completed_by": "2027-03-20", "needed_by": "bad",
                                                    "comment": " x ", "updated_by": "c"}),
                         {"needed": 1500, "completed_by": "2027-03", "needed_by": "", "comment": "x", "batch_key": "",
                          "p6_completed_id": "", "p6_needed_id": "", "first_completed_by": "", "first_needed_by": "",
                          "p6_first_completed_id": "", "p6_first_needed_id": "", "updated_by": "c", "updated": ""})
        self.assertEqual(production.normalize_plan(None)["needed"], None)
        self.assertEqual(production.normalize_list({"rows": [SIPM.lower(), {"type": PDS, "label": " PDS "}, {"type": "nope"}, 3]}),
                         [{"type": SIPM, "label": "", "level": 0, "plan_of": ""}, {"type": PDS, "label": "PDS", "level": 0, "plan_of": ""}])
        self.assertEqual(production.months_between("2026-12", "2028-05"), 17)
        self.assertEqual(production.months_between("2027-03-20", "2029-01"), 22)
        self.assertEqual(production.month_label("2027-03"), "Mar 2027")

    def test_levels_and_lines(self):
        # #211: a level at most one under the row above; plan_of a well-formed type id; the text form both ways
        rows = production.normalize_list({"rows": [{"type": SIPM, "level": 3}, {"type": PDS, "level": "2", "plan_of": PTID.lower()},
                                                   {"type": SIPM, "level": 9}, {"type": PDS, "level": -1, "plan_of": "x"}]})
        self.assertEqual([(r["level"], r["plan_of"]) for r in rows], [(0, ""), (1, PTID), (2, ""), (0, "")])
        rows, bad = production.parse_lines(f"{SIPM}  SiPM boards\n\n    {PDS.lower()}@{PTID}  PDS modules\n\t{SIPM} x\nnope here\n {PDS}")
        self.assertEqual(rows, [{"type": SIPM, "label": "SiPM boards", "level": 0},
                                {"type": PDS, "label": "PDS modules", "level": 1, "plan_of": PTID},   # 4 spaces asks for 2, clamped to 1
                                {"type": SIPM, "label": "x", "level": 1},
                                {"type": PDS, "label": "", "level": 1}])   # one space rounds to a level
        self.assertEqual(bad, ["nope here"])
        self.assertEqual(production.to_lines(rows), f"{SIPM}  SiPM boards\n  {PDS}@{PTID}  PDS modules\n  {SIPM}  x\n  {PDS}")
        self.assertEqual(production.plan_key(rows[1]), f"{PDS}@{PTID}")

    def test_folders(self):
        # #232: a folder row — a name and a level, no type; [Name] in the text form; the totals of the type rows under it
        rows = production.normalize_list({"rows": [{"folder": True, "label": " Frames ", "level": 0}, {"type": SIPM, "level": 1},
                                                   {"folder": True, "level": 5}, {"type": PDS, "level": 2}]})
        self.assertEqual(rows, [{"type": "", "label": "Frames", "level": 0, "plan_of": "", "folder": True},
                                {"type": SIPM, "label": "", "level": 1, "plan_of": ""},
                                {"type": "", "label": "Folder", "level": 2, "plan_of": "", "folder": True},
                                {"type": PDS, "label": "", "level": 2, "plan_of": ""}])
        self.assertEqual(production.type_ids(rows), [SIPM, PDS])
        text = f"[Cathode [north]]\n  {SIPM}\n  [Sub]\n    {PDS}  PDS"
        parsed, bad = production.parse_lines(text + "\n[ ]")
        self.assertEqual(parsed, [{"folder": True, "label": "Cathode [north]", "level": 0}, {"type": SIPM, "label": "", "level": 1},
                                  {"folder": True, "label": "Sub", "level": 1}, {"type": PDS, "label": "PDS", "level": 2}])
        self.assertEqual(bad, ["[ ]"])   # a folder needs a name
        self.assertEqual(production.to_lines(parsed), text)
        self.assertEqual(production.normalize_list({"rows": parsed})[2], {"type": "", "label": "Sub", "level": 1, "plan_of": "", "folder": True})

    def test_folder_totals(self):
        # #232: needed and the count summed, the first dates the earliest, the last dates the latest, the smallest float;
        # a type listed twice under the folder counts once; a folder in a folder is in its totals
        rows = production.normalize_list({"rows": [
            {"folder": True, "label": "HVS", "level": 0},
            {"folder": True, "label": "Cathode", "level": 1}, {"type": SIPM, "level": 2}, {"type": SIPM, "level": 2},
            {"folder": True, "label": "Cathode", "level": 1}, {"type": PDS, "level": 2},
            {"folder": True, "label": "Empty", "level": 0}, {"type": PTID, "level": 0}]})
        plans = {SIPM: {**production.normalize_plan(PLAN), "first_completed_by": "2026-03", "first_needed_by": "2027-01"},
                 PDS: {**production.normalize_plan({"needed": 100, "needed_by": "2028-04", "first_completed_by": "2025-11",
                                                    "first_needed_by": "2027-06"}), "completed_by": "2028-01-15"},   # a P6 date
                 PTID: production.normalize_plan({"needed": 5})}
        cnt = {SIPM: {"n": 3, "ok": 2, "by_status": [("available", 2), ("in QC", 1)]}, PDS: {"n": 4, "ok": 1, "by_status": [("available", 4)]}}
        t = production.table(rows, plans, cnt, {}, date(2026, 10, 8))
        hvs, cathode, sipm, _dup, cathode2, _pds, empty, own = t
        self.assertEqual((hvs["folder"], hvs["type"], hvs["has_children"], hvs["has_plan"], hvs["n_types"]), (True, "", True, False, 2))
        self.assertEqual((hvs["needed"], hvs["n"], hvs["ok"], hvs["by_status"]), ("48,100", "7", "3", "6 available, 1 in QC"))
        self.assertEqual((cathode["ok"], sipm["ok"], empty["ok"]), ("2", "2", "0"))   # Passed QC: summed, the type twice once
        self.assertEqual((hvs["first_completed_by"], hvs["first_needed_by"], hvs["completed_by"], hvs["needed_by"], hvs["float"]),
                         ("Nov 2025", "Jan 2027", "15 Jan 2028", "May 2028", "3"))   # PDS's float of 3 under the SiPM boards' 17
        self.assertTrue(hvs["first_completed_past"])
        self.assertFalse(hvs["completed_past"])
        self.assertEqual((cathode["needed"], cathode["n"], cathode["float"], cathode["n_types"]), ("48,000", "3", "17", 1))   # the type twice: once
        self.assertEqual((hvs["key"], cathode["key"], cathode2["key"], sipm["key"]), ("f:HVS", "f:HVS/Cathode", "f:HVS/Cathode", SIPM))
        self.assertEqual((empty["needed"], empty["n"], empty["completed_by"], empty["float"], empty["has_children"]), ("", "0", "", "", False))
        self.assertEqual((own["folder"], own["needed"]), (False, "5"))
        # a part in a folder under its assembly is still checked against the assembly
        rows = production.normalize_list({"rows": [{"type": PDS}, {"folder": True, "label": "Parts", "level": 1}, {"type": SIPM, "level": 2}]})
        t = production.table(rows, {PDS: production.normalize_plan({"completed_by": "2026-06"}), SIPM: production.normalize_plan(PLAN)}, {}, {PDS: "PDS module"})
        self.assertEqual((t[1]["dep_warn"], t[2]["dep_warn"]), ("", "Last completed by Dec 2026 is after PDS module’s Jun 2026"))

    def test_read_plan_and_list_take_the_newest_version(self):
        api = _api()
        plan, vs = production.read_plan(api, SIPM)
        self.assertEqual(plan["needed_by"], "2028-05")
        self.assertEqual([v["image_id"] for v in vs], [f"p-{SIPM}-new", f"p-{SIPM}-old"])
        self.assertEqual(production.plan_history(api, vs)[1]["plan"]["needed_by"], "2028-01")
        self.assertEqual(production.read_plan(api, PDS), (None, []))
        rows, lvs = production.read_list(api, PTID)
        self.assertEqual(rows, [{"type": SIPM, "label": "SiPM boards (6 SiPMs)", "level": 0, "plan_of": ""},
                                {"type": PDS, "label": "", "level": 0, "plan_of": ""}])
        self.assertEqual(lvs[0]["comments"], "first list")

    def test_table(self):
        _node(SIPM, instance="dev", component_type_name="SiPM board")
        _node(PDS, instance="dev", component_type_name="PDS module")
        for i, st in enumerate(["available", "available", "rejected"]):
            HwdbComponentEvent.objects.create(instance="dev", part_type_id=SIPM, part_id=f"{SIPM}-{i}", status=st)
        rows = production.normalize_list(LIST)
        plans = {SIPM: production.normalize_plan(PLAN)}
        t = production.table(rows, plans, production.counts("dev", [SIPM, PDS]), production.names("dev", [SIPM, PDS]),
                             today=date(2027, 1, 15))
        self.assertEqual(t[0]["label"], "SiPM boards (6 SiPMs)")
        self.assertEqual(t[1]["label"], "PDS module")   # no label: the mirror's name
        self.assertEqual((t[0]["needed"], t[0]["n"], t[0]["by_status"]), ("48,000", "3", "2 available, 1 rejected"))
        self.assertEqual((t[0]["completed_by"], t[0]["completed_past"], t[0]["needed_by"], t[0]["needed_past"], t[0]["float"]),
                         ("Dec 2026", True, "May 2028", False, "17"))
        self.assertEqual((t[1]["has_plan"], t[1]["needed"], t[1]["n"], t[1]["float"]), (False, "", "0", ""))
        self.assertEqual([(r["level"], r["has_children"], r["dep_warn"]) for r in t], [(0, False, ""), (0, False, "")])

    def test_the_timeline_views_drawing(self):
        # #263, redrawn #267: what the Timeline view draws for each row — the count's bar on the time axis, its whole length Needed, from the first to the
        # last completed-by; the two needed-by dates as lines; the float as a figure
        a, b, c = "D08100400001", "D08100500001", "D08100100001"
        rows = production.normalize_list({"rows": [{"folder": True, "label": "Boards", "level": 0}, {"type": a, "level": 1}, {"type": b, "level": 1},
                                                   {"folder": True, "label": "Later", "level": 0}, {"type": c, "level": 1}]})
        plans = {a: production.normalize_plan({"needed": 8, "completed_by": "2027-03", "needed_by": "2027-09", "first_needed_by": "2027-01"}),
                 b: production.normalize_plan({"completed_by": "2028-07", "needed_by": "2028-05"})}
        plans[b]["completed_by"] = "2028-07-11"   # a P6 date, to the day (apply_p6)
        cnt = {a: {"n": 10, "made": 6, "ok": 4, "by_status": [("Available", 10)]}}
        typed = {a: production.normalize_typed({"spares": 2, "produced": 5, "at_factory": 3})}
        t = production.table(rows, plans, cnt, {}, today=date(2027, 1, 15), typed=typed)
        ax = production.chart(t, date(2027, 1, 15))
        # the axis: from the month before the first year to the last date and a twentieth more; a month drawn at its middle
        self.assertEqual(ax["years"], [{"y": 2027, "x": "5.02"}, {"y": 2028, "x": "64.14"}])
        self.assertEqual(ax["today"], "7.29")
        self.assertTrue(ax["grid"].startswith("repeating-linear-gradient(to bottom, var(--dim) 0 4px, transparent 4px 7px) 7.29% 0 / 1.5px 100% no-repeat, "
                                              "linear-gradient(var(--rule-hard), var(--rule-hard)) 5.02% 0 / 1px 100% no-repeat, linear-gradient(var(--rule-soft), var(--rule-soft)) "))
        self.assertEqual([k for k, _l in ax["nums"]], ["ok", "made", "n", "produced", "passed_qc", "at_factory"])
        self.assertNotIn("asm", ax)
        g = t[1]["g"]
        # 10 in HWDB over a needed of 8: the bar's whole length is Needed — 4 passed, 2 more produced, and of the 4 more in HWDB what fills it; the 2
        # spares and the 3 at the factory are not drawn, the 5 produced by hand are
        self.assertEqual(g["bar"]["segs"], [{"k": "s3", "x": "0.00", "w": "50.00", "end": False}, {"k": "s2", "x": "50.00", "w": "25.00", "end": False},
                                            {"k": "s1", "x": "75.00", "w": "25.00", "end": True}])
        # one completed-by date alone: the bar is not placed — the view keeps it at the left and says what is missing — and the date has a tick
        self.assertEqual({k: v for k, v in g["bar"].items() if k != "segs"}, {"base": True, "hand": "62.50", "handq": "", "x": "", "w": "", "note": "no first completed-by"})
        self.assertEqual(g["tick"], "16.84")
        self.assertEqual((g["figs"], g["nums"]), ([("ok", "4"), ("made", "6"), ("n", "10"), ("produced", "5"), ("passed_qc", "–"), ("at_factory", "3")], True))
        self.assertEqual((g["first"], g["last"]), ("7.29", "46.65"))   # the two needed-by lines: Jan and Sep 2027
        self.assertEqual(g["flt"], {"text": "6 mo", "late": False, "inh": False})
        self.assertEqual((g["key"], g["path"]), ("2027-09-15", "Boards"))   # the other order's day: the last needed-by; and the names the row sits under
        self.assertEqual({"marks", "conn", "fl", "asm"} & set(g), set())   # the four marks, the float's band and words, the inherited line: gone
        # done after it is needed: late in the float's column; no number at all: no bar, the one date a tick right of its needed-by line
        g = t[2]["g"]
        self.assertEqual((g["flt"], "bar" in g, g["nums"], g["first"]), ({"text": "⚠ 2 mo late", "late": True, "inh": False}, False, False, ""))
        self.assertGreater(float(g["tick"]), float(g["last"]))   # done, 11 Jul 2028 to the day, right of needed, May 2028
        # a folder: the earliest to the latest date under it, its tightest float; a row with nothing draws nothing and has no day to sort by
        self.assertEqual(t[0]["g"], {"flt": {"text": "⚠ 2 mo late", "late": True, "inh": False}, "env": {"x": "7.29", "w": "87.95"}})   # the folder's float: its tightest
        self.assertEqual(t[0]["g"]["env"]["x"], t[1]["g"]["first"])
        self.assertEqual((t[3]["g"], {k: v for k, v in t[4]["g"].items() if k != "figs"}), ({}, {"path": "Later", "key": "", "nums": False, "first": "", "last": ""}))
        # the two completed-by dates: the bar from the one to the other, no note and no tick; with no number a bar of no pieces
        plans[a] = production.normalize_plan({"needed": 8, "first_completed_by": "2027-01", "completed_by": "2027-03", "needed_by": "2027-09"})
        plans[c] = production.normalize_plan({"first_completed_by": "2027-02", "completed_by": "2027-06"})
        t2 = production.table(rows, plans, cnt, {}, today=date(2027, 1, 15), typed=typed)
        production.chart(t2, date(2027, 1, 15))
        self.assertEqual(({k: t2[1]["g"]["bar"][k] for k in ("x", "w", "note")}, "tick" in t2[1]["g"]), ({"x": "7.29", "w": "9.56", "note": ""}, False))
        self.assertEqual((t2[4]["g"]["bar"], "tick" in t2[4]["g"]), ({"segs": [], "base": False, "hand": "", "handq": "", "x": "12.31", "w": "19.44", "note": ""}, False))
        # a count with no Needed: the pieces scaled to the largest count, nothing to fill; numbers and no date at all: "no dates"
        t3 = production.table(rows, {}, cnt, {}, today=date(2027, 1, 15), typed={a: production.normalize_typed({"produced": 20, "passed_qc": 30})})
        production.chart(t3, date(2027, 1, 15))
        self.assertEqual({k: v for k, v in t3[1]["g"]["bar"].items() if k != "segs"}, {"base": False, "hand": "66.67", "handq": "100.00", "x": "", "w": "", "note": "no dates"})
        self.assertEqual([s["w"] for s in t3[1]["g"]["bar"]["segs"]], ["13.33", "6.67", "13.33"])
        # with no last needed-by the day is the last completed-by, then the first batch's
        self.assertEqual(t2[4]["g"]["key"], "2027-06-15")
        plans[c] = production.normalize_plan({"first_needed_by": "2027-02"})
        t2 = production.table(rows, plans, cnt, {}, today=date(2027, 1, 15), typed=typed)
        production.chart(t2, date(2027, 1, 15))
        self.assertEqual(t2[4]["g"]["key"], "2027-02-15")
        self.assertIsNone(production.chart([]))
        self.assertEqual([production.float_words(f) for f in (None, 3, 0, -1)], ["", "3 mo", "0 mo", "⚠ 1 mo late"])

    def test_arranged_by_dependency(self):
        # #265: the same rows under the type each goes into — HWDB's sub-component positions, and a row nested by hand
        crp, cru, panel, seg, frame, tray, box, femb = ("D05500100001", "D05500200001", "D05500300001", "D05500500001", "D05500800001",
                                                        "D05501200001", "D05505100001", "D08100500001")
        # a type's record: how many positions take each type; a position of several types counts for each; a cable is made of nothing
        rec = {"category": "generic", "connectors": {"Panel 1": panel, "Panel 2": panel, "Frame": f"{frame},{tray}", "Free": None}}
        self.assertEqual(production.made_of(rec), {panel: 2, frame: 1, tray: 1})
        self.assertEqual([production.made_of(r) for r in ({**rec, "category": "cable"}, {"connectors": None}, None, "no record")], [{}, {}, {}, {}])
        f = lambda label, level: {"folder": True, "label": label, "level": level}
        rows = production.normalize_list({"rows": [
            f("Top CRP", 0), f("Instrumented CRP", 1), {"type": crp, "level": 2}, f("CRU", 1), {"type": cru, "label": "CRU", "level": 2},
            f("Anode panel", 2), {"type": panel, "label": "Panel", "level": 3}, f("Anode segment", 2), {"type": seg, "label": "Collection", "level": 3},
            f("Composite frame", 1), {"type": frame, "label": "Composite Frame", "level": 2}, f("Cable tray", 1), {"type": tray, "label": "Tray", "level": 2},
            f("Shipping", 0), {"type": box, "label": "Box", "level": 1},
            f("Electronics", 0), {"type": femb, "label": "FEMB", "level": 1}]})
        parts = {crp: {cru: 2, "D09900100001": 4}, cru: {panel: 2, frame: 1, cru: 1}, panel: {seg: 3}, "D09900100002": {tray: 1}}   # a type not listed is no link, nor a type in itself
        self.assertTrue(production.has_dependencies(rows, parts))
        self.assertFalse(production.has_dependencies(rows, {}) or production.has_dependencies(rows, None))
        out = production.by_dependency(rows, parts)
        self.assertEqual([(r["level"], r["label"] or r["type"], r.get("times"), r.get("was", "")) for r in out], [
            (0, "Top CRP", None, ""),
            (1, crp, None, "Instrumented CRP"), (2, "CRU", 2, "CRU"), (3, "Panel", 2, "Anode panel"), (4, "Collection", 3, "Anode segment"),
            (3, "Composite Frame", 1, "Composite frame"),
            (1, "In no assembly", None, ""), (2, "Tray", None, "Cable tray"),   # neither part nor assembly: last in its section, under a folder of their own
            (0, "Shipping", None, ""), (1, "Box", None, ""),                     # a section of nothing else: no such folder; a top folder is no "came from"
            (0, "Electronics", None, ""), (1, "FEMB", None, "")])
        self.assertEqual([r for r in out if r["type"] == cru], [{"type": cru, "label": "CRU", "level": 2, "plan_of": "", "times": 2, "was": "CRU"}])   # the row's own keys kept
        self.assertEqual(out[6], {"type": "", "label": "In no assembly", "level": 1, "plan_of": "", "folder": True})
        # a part in another section goes under its assembly there, and its own section, left empty, goes; a part of two assemblies shows under each
        both = production.by_dependency(rows, {**parts, cru: {panel: 2, frame: 1, femb: 8}, crp: {cru: 2, frame: 1}})
        self.assertEqual([(r["level"], r["label"] or r["type"], r.get("times")) for r in both], [
            (0, "Top CRP", None), (1, crp, None), (2, "CRU", 2), (3, "Panel", 2), (4, "Collection", 3), (3, "Composite Frame", 1), (3, "FEMB", 8),
            (2, "Composite Frame", 1), (1, "In no assembly", None), (2, "Tray", None), (0, "Shipping", None), (1, "Box", None)])
        # types each going into the next: the first listed starts the branch, and a type already on it is not followed again
        ring = production.by_dependency(rows, {crp: {cru: 1}, cru: {panel: 1}, panel: {crp: 1}})
        self.assertEqual([(r["level"], r["label"] or r["type"]) for r in ring][:4], [(0, "Top CRP"), (1, crp), (2, "CRU"), (3, "Panel")])
        self.assertEqual(sorted(r["type"] for r in ring if r["type"]), sorted(r["type"] for r in rows if r["type"]))   # every type row, once
        # a type row nested under another by hand is a link too, with no count; rows at the top without a folder are a section with no heading
        hand = production.normalize_list({"rows": [{"type": box, "label": "Box"}, {"type": crp, "label": "CRP"}, f("Parts", 1), {"type": cru, "label": "CRU", "level": 2},
                                                   {"type": tray, "label": "Tray"}]})
        self.assertTrue(production.has_dependencies(hand, {}))
        self.assertEqual([(r["level"], r["label"], r.get("times"), r.get("was", "")) for r in production.by_dependency(hand, {})],
                         [(0, "CRP", None, ""), (1, "CRU", None, "Parts"), (0, "In no assembly", None, ""), (1, "Box", None, ""), (1, "Tray", None, "")])
        # the table drawn off the arranged rows: the two words beside a name — not a folder that only says the name again —, the ⚠ against the row
        # above, and in the Timeline each part's last needed-by line at its assembly's last completed-by
        plans = {crp: production.normalize_plan({"completed_by": "2028-07"}), cru: production.normalize_plan({"completed_by": "2028-01", "needed_by": "2028-04"}),
                 panel: production.normalize_plan({"completed_by": "2028-03"}), seg: production.normalize_plan({"completed_by": "2027-04"})}
        t = production.table(out, plans, {}, {cru: "CRU"}, today=date(2027, 1, 15))
        self.assertEqual([(r["label"], r["times"], r["was"], r["has_children"]) for r in t[1:5]],
                         [(crp, "", "Instrumented CRP", True), ("CRU", 2, "", True), ("Panel", 2, "Anode panel", True), ("Collection", 3, "Anode segment", False)])
        self.assertEqual([r["dep_warn"] for r in t[1:5]], ["", "", "Last completed by Mar 2028 is after CRU’s Jan 2028", ""])
        self.assertEqual(t[3]["raw"]["ineed"], "2028-01")
        production.chart(t, date(2027, 1, 15))
        self.assertEqual(t[3]["g"]["last"], t[2]["g"]["tick"])                              # the panel's row: its line at the CRU's date, Jan 2028,
        self.assertGreater(float(t[3]["g"]["tick"]), float(t[3]["g"]["last"]))             # its own later date right of it (the table's ⚠)
        self.assertEqual(t[4]["g"]["last"], t[3]["g"]["tick"])                              # the segment's at the panel's own date
        self.assertNotEqual(t[2]["g"]["last"], t[1]["g"]["tick"])                           # the CRU has a needed-by of its own, Apr 2028: its line is there
        self.assertEqual(t[1]["g"]["last"], "")                                             # under a folder alone: nothing to inherit
        # a row goes by the folder it came from with its label after it (Anselmo 2026-12-17) — in the ⚠'s words and the names a row sits under
        self.assertEqual([r["name"] for r in t[:5]], ["Top CRP", f"Instrumented CRP {crp}", "CRU", "Anode panel Panel", "Anode segment Collection"])
        self.assertEqual(t[4]["g"]["path"], f"Top CRP › Instrumented CRP {crp} › CRU › Anode panel Panel")
        late = production.table(out, {**plans, seg: production.normalize_plan({"completed_by": "2028-05"})}, {}, {cru: "CRU"}, today=date(2027, 1, 15))
        self.assertEqual(late[4]["dep_warn"], "Last completed by May 2028 is after Anode panel Panel’s Mar 2028")
        # as listed and without the links nothing is inherited: a line only where a row has a needed-by of its own
        t0 = production.table(rows, plans, {}, {}, today=date(2027, 1, 15))
        production.chart(t0, date(2027, 1, 15))
        self.assertEqual({r["label"] for r in t0 if r["g"].get("last")}, {"CRU"})
        self.assertEqual({(r["times"], r["was"], r["dep_warn"]) for r in t0}, {("", "", "")})
        self.assertEqual([r["name"] for r in t0], [r["label"] for r in t0])   # as listed a row's name is its label

    def test_inherited_needed_by(self):
        # #266 (Anselmo + Marzio + Chao 2026-12-17): a part's needed-by dates from its nearest assembly's completed-by — shown beside its own,
        # never in its place; the float off the inherited one only where the row has none of its own
        crp, cru, panel, seg, frame, box = "D05500100001", "D05500200001", "D05500300001", "D05500500001", "D05500800001", "D05505100001"
        f = lambda label, level: {"folder": True, "label": label, "level": level}
        rows = production.normalize_list({"rows": [f("Top", 0), {"type": crp, "label": "CRP", "level": 1}, {"type": cru, "label": "CRU", "level": 1},
                                                   {"type": panel, "label": "Panel", "level": 1}, {"type": seg, "label": "Segment", "level": 1},
                                                   {"type": frame, "label": "Frame", "level": 1}, {"type": box, "label": "Box", "level": 1}]})
        parts = {crp: {cru: 2}, cru: {panel: 2, frame: 1}, panel: {seg: 3}}
        plans = {crp: production.normalize_plan({"completed_by": "2028-07", "first_completed_by": "2027-09"}),
                 cru: production.normalize_plan({"completed_by": "2028-01", "needed_by": "2028-04"}),
                 panel: production.normalize_plan({"completed_by": "2028-03"}), seg: production.normalize_plan({"completed_by": "2027-04", "first_completed_by": "2026-11"})}
        t = {r["label"]: r for r in production.table(rows, plans, {}, {}, today=date(2027, 1, 15), parts=parts)}   # as listed: the links say it, not the nesting
        got = lambda k: [(n, t[n][k]) for n in ("CRP", "CRU", "Panel", "Segment", "Frame", "Box") if t[n][k]]
        # the last needed-by: the assembly's last completed-by, and whose; the CRU keeps its own beside it
        self.assertEqual(got("needed_inh"), [("CRU", "Jul 2028"), ("Panel", "Jan 2028"), ("Segment", "Mar 2028"), ("Frame", "Jan 2028")])
        self.assertEqual(got("needed_inh_of"), [("CRU", "CRP"), ("Panel", "CRU"), ("Segment", "Panel"), ("Frame", "CRU")])
        self.assertEqual((t["CRU"]["needed_by"], t["CRU"]["float"], t["CRU"]["float_inh"]), ("Apr 2028", "3", False))   # its own date, its own float
        # no needed-by of its own: the float is to the inherited one, and says so — late where the part is completed after its assembly
        self.assertEqual([(n, t[n]["float"], t[n]["float_inh"]) for n in ("Panel", "Segment", "Frame")], [("Panel", "-2", True), ("Segment", "11", True), ("Frame", "", False)])
        self.assertEqual(got("dep_warn"), [("Panel", "Last completed by Mar 2028 is after CRU’s Jan 2028")])
        self.assertEqual(t["Top"]["float"], "-2")   # a folder's tightest float counts them
        # the first needed-by: the nearest assembly that has a first completed-by — the CRU and the panel have none, so the CRP's, three up for the segment
        self.assertEqual(got("first_needed_inh"), [("CRU", "Sep 2027"), ("Panel", "Sep 2027"), ("Segment", "Sep 2027"), ("Frame", "Sep 2027")])
        self.assertEqual(t["Segment"]["first_needed_inh_of"], "CRP")
        self.assertEqual((t["Segment"]["raw"]["ineed"], t["Segment"]["raw"]["ifneed"], t["Box"]["raw"]["ineed"]), ("2028-03", "2027-09", ""))
        # an assembly with no date is passed over; of two assemblies as near, the earlier date
        del plans[panel]
        t2 = {r["label"]: r for r in production.table(rows, plans, {}, {}, today=date(2027, 1, 15), parts={**parts, crp: {cru: 2, seg: 1}})}
        self.assertEqual((t2["Segment"]["needed_inh"], t2["Segment"]["needed_inh_of"]), ("Jul 2028", "CRP"))   # the panel has none: the CRP's, one up — nearer than the CRU's, two up
        t3 = {r["label"]: r for r in production.table(rows, plans, {}, {}, today=date(2027, 1, 15), parts={**parts, crp: {cru: 2, seg: 1}, cru: {panel: 2, frame: 1, seg: 4}})}
        self.assertEqual((t3["Segment"]["needed_inh"], t3["Segment"]["needed_inh_of"]), ("Jan 2028", "CRU"))   # the CRP and the CRU as near: the earlier
        # a ring is cut where the arrangement cuts it: the CRU goes into the CRP, so the panel's link back up to it gives the CRU nothing
        ring = {r["label"]: r for r in production.table(rows, {**plans, panel: production.normalize_plan({"completed_by": "2026-05"})}, {}, {}, today=date(2027, 1, 15),
                                                        parts={**parts, panel: {seg: 3, cru: 1}})}
        self.assertEqual((ring["CRU"]["needed_inh"], ring["CRU"]["needed_inh_of"]), ("Jul 2028", "CRP"))
        # arranged by dependency the same dates; nothing to inherit without a link
        plans[panel] = production.normalize_plan({"completed_by": "2028-03"})
        arranged = production.table(production.by_dependency(rows, parts), plans, {}, {}, today=date(2027, 1, 15), parts=parts)
        self.assertEqual({r["label"]: (r["needed_inh"], r["float"]) for r in arranged if r["type"]}, {n: (t[n]["needed_inh"], t[n]["float"]) for n in t if t[n]["type"]})
        self.assertEqual({r["needed_inh"] + r["first_needed_inh"] for r in production.table(rows, plans, {}, {}, today=date(2027, 1, 15))}, {""})
        # the Timeline: a row with no needed-by of its own has its lines at the inherited dates, its float to the inherited one marked so, and sorts by it;
        # a row with its own keeps that
        production.chart(arranged, date(2027, 1, 15))
        g = {r["label"]: r["g"] for r in arranged}
        self.assertEqual((g["Segment"]["flt"], g["Segment"]["key"]), ({"text": "11 mo", "late": False, "inh": True}, "2028-03-15"))
        self.assertEqual(g["Segment"]["last"], g["Panel"]["tick"])
        self.assertEqual(g["Panel"]["flt"], {"text": "⚠ 2 mo late", "late": True, "inh": True})
        self.assertEqual((g["CRU"]["flt"], g["CRU"]["key"]), ({"text": "3 mo", "late": False, "inh": False}, "2028-04-15"))   # its own pair
        self.assertNotEqual(g["CRU"]["last"], g["Panel"]["last"])
        self.assertEqual((g["Frame"]["key"], "flt" in g["Frame"], g["Box"]["last"]), ("2028-01-15", False, ""))
        # the export: the inherited pair in columns of their own
        head = production.EXPORT_COLUMNS
        row = dict(zip(head, next(r for r in production.export_rows(arranged) if r[0] == "Segment")))
        self.assertEqual((row["Last needed by"], row["Last needed by (inherited)"], row["First needed by (inherited)"], row["Float (months)"]), ("", "Mar 2028", "Sep 2027", 11))

    def test_tree_rows_plan_of_and_the_dependency_mark(self):
        # #211: CRP › FEMB › ASIC; the FEMB row shows another consortium's plan; a part finishing after its assembly is marked
        crp, femb, asic, other = "D08100400001", "D08100500001", "D08100100001", "Z00100600003"
        rows = [{"type": crp, "label": "Inst. CRP", "level": 0, "plan_of": ""},
                {"type": femb, "label": "", "level": 1, "plan_of": other},
                {"type": asic, "label": "LArASIC", "level": 2, "plan_of": ""},
                {"type": PDS, "label": "CRU", "level": 1, "plan_of": ""}]
        plans = {crp: production.normalize_plan({"needed": 160, "completed_by": "2027-08", "first_completed_by": "2027-01"}),
                 femb: production.normalize_plan({"needed": 1, "completed_by": "2029-01"}),   # the plain plan, not shown
                 f"{femb}@{other}": production.normalize_plan({"needed": 1920, "completed_by": "2027-06", "first_completed_by": "2027-03"}),
                 asic: production.normalize_plan({"needed": 4000, "completed_by": "2027-10-05"})}
        t = production.table(rows, plans, production.counts("dev", [crp, femb, asic, PDS]), {femb: "FEMB"}, today=date(2027, 1, 15))
        self.assertEqual([(r["label"], r["level"], r["has_children"], r["plan_of"]) for r in t],
                         [("Inst. CRP", 0, True, ""), ("FEMB", 1, True, other), ("LArASIC", 2, False, ""), ("CRU", 1, False, "")])
        self.assertEqual((t[1]["needed"], t[1]["completed_by"], t[1]["has_plan"]), ("1,920", "Jun 2027", True))
        self.assertEqual(t[1]["dep_warn"], "")   # Jun 2027 before the CRP's Aug 2027
        self.assertEqual(t[1]["first_dep_warn"], "First completed by Mar 2027 is after Inst. CRP’s Jan 2027")
        self.assertEqual(t[2]["dep_warn"], "Last completed by Oct 2027 is after FEMB’s Jun 2027")   # against its own parent, the FEMB
        self.assertEqual((t[3]["dep_warn"], t[3]["has_plan"]), ("", False))
        # the overview's cached plans by row: the plan_of consortium's over the plain
        production.cache_plan("dev", femb, plans[femb])
        production.cache_plan("dev", femb, plans[f"{femb}@{other}"], consortium=other)
        production.cache_plan("dev", crp, plans[crp])
        rp = production.row_plans("dev", rows, PTID)
        self.assertEqual((rp[femb]["needed"], rp[f"{femb}@{other}"]["needed"], rp[crp]["needed"]), (1, 1920, 160))
        # the optional column: no comment anywhere
        plain = [k for k in production.TICKS[:-1] if k[0] not in ("bmade", "bok")]   # nor a batch type (#261)
        # #266: the rows nested here inherit a date, so the two inherited columns have their ticks; a table where none does has neither
        self.assertEqual(production.columns(t), {"comment": False, "batch": False, "inh": True, "ticks": plain})
        self.assertEqual(production.columns([]), {"comment": False, "batch": False, "inh": False, "ticks": [k for k in plain if k[0] not in ("ifneed", "ineed")]})
        # a table whose row shows another's plan does not share the type (Chao 2026-11-04: the type page keeps its two plans)
        production.cache_list("dev", PTID, rows)
        production.cache_list("dev", other, [{"type": femb, "label": "", "level": 0, "plan_of": ""}])
        production.cache_list("dev", "Z00100600002", [{"type": femb, "label": "", "level": 0, "plan_of": ""}])
        self.assertEqual(production.shared_by("dev", femb), ["Z00100600002", other])
        self.assertEqual(production.shared_by("dev", crp), [PTID])

    def test_caches(self):
        production.cache_plan("dev", SIPM, production.normalize_plan(PLAN))
        production.cache_plan("dev", SIPM, {**production.normalize_plan(PLAN), "needed": 100})
        self.assertEqual(ProductionPlan.objects.get().needed, 100)   # one row per type
        self.assertEqual(production.cached_plans("dev", [SIPM])[SIPM]["updated_by"], "chaoz")
        production.cache_plan("dev", SIPM, None)
        self.assertFalse(ProductionPlan.objects.exists())
        production.cache_list("dev", PTID, production.normalize_list(LIST))
        production.cache_list("dev", PTID, [])
        self.assertEqual(ProductionList.objects.get().rows, [])
        production.cache_list("dev", PTID, None)
        self.assertFalse(ProductionList.objects.exists())

    def test_typed_counts(self):
        # #251: spares, produced and passed QC typed by hand — a file of their own on the type, cached per type and consortium
        t = production.normalize_typed({"spares": "40", "produced": 1200.0, "passed_qc": "many", "updated_by": " chaoz "})
        self.assertEqual(t, {"spares": 40, "produced": 1200, "passed_qc": None, "at_factory": None, "updated_by": "chaoz", "updated": ""})   # a file from before At factory: none
        self.assertEqual((production.typed_words(t), production.typed_words({})), ("Spares 40 · Produced 1,200", ""))
        self.assertEqual((production.typed_name(SIPM), production.typed_name(SIPM, PTID)),
                         (f"Production_counts_{SIPM}.json", f"Production_counts_{SIPM}_{PTID}.json"))
        api = _api(files={"c1": {"produced": 10}, "c2": {"spares": 5, "produced": 20, "passed_qc": 15, "at_factory": 12}},
                   images={SIPM: [{"image_id": "c1", "image_name": f"Production_counts_{SIPM}.json", "created": "2026-12-01T09:00:00", "comments": "Produced 10"},
                                  {"image_id": "c2", "image_name": f"Production_counts_{SIPM}.json", "created": "2026-12-02T09:00:00"}]})
        typed, vs = production.read_typed(api, SIPM)
        self.assertEqual((typed["spares"], typed["produced"], typed["passed_qc"], [v["image_id"] for v in vs]), (5, 20, 15, ["c2", "c1"]))
        self.assertEqual(production.read_typed(api, PDS), (None, []))
        api.get_image_response.reset_mock()
        production.read_typed(api, SIPM, consortium=PTID)
        api.get_image_response.assert_not_called()   # no file of that name: nothing loaded
        # the write: the numbers and who in the HWDB comment
        production.write_typed(api, SIPM, {**typed, "updated_by": "chaoz", "updated": "2026-12-02"}, consortium=PTID)
        a = api.post_component_type_image.call_args
        self.assertEqual((a.args[0], a.args[2], a.kwargs["comments"]),
                         (SIPM, f"Production_counts_{SIPM}_{PTID}.json", "Spares 5 · Produced 20 · Passed QC 15 · At assembly factory 12 — by chaoz"))   # At factory: Anselmo 2026-12-03
        self.assertEqual(json.loads(a.args[1].getvalue()), {"spares": 5, "produced": 20, "passed_qc": 15, "at_factory": 12, "updated_by": "chaoz", "updated": "2026-12-02"})
        production.write_typed(api, SIPM, production.normalize_typed({}))
        self.assertEqual(api.post_component_type_image.call_args.kwargs["comments"], "No numbers")
        # the caches, by row: the table's own over the plain ones, a plan_of row that consortium's
        other = "Z00100600003"
        production.cache_typed("dev", SIPM, typed)
        production.cache_typed("dev", SIPM, {**typed, "produced": 7}, consortium=PTID)
        production.cache_typed("dev", PDS, {"produced": 3})
        production.cache_typed("dev", PDS, {"produced": 9}, consortium=other)
        production.cache_typed("dev", PDS, {"produced": 9}, consortium=other)
        self.assertEqual(ProductionCount.objects.count(), 4)   # one row per type and consortium
        rows = production.normalize_list({"rows": [{"type": SIPM}, {"type": PDS}, {"type": PDS, "plan_of": other}, {"type": PTID}]})
        rt = production.row_typed("dev", rows, PTID)
        self.assertEqual({k: v["produced"] for k, v in rt.items()}, {SIPM: 7, PDS: 3, f"{PDS}@{other}": 9})
        production.cache_typed("dev", SIPM, None, consortium=PTID)
        self.assertEqual(production.row_typed("dev", rows, PTID)[SIPM]["produced"], 20)
        # the table: the three numbers per row, a folder's totals — a type twice under it once
        rows = production.normalize_list({"rows": [{"folder": True, "label": "All"}, {"type": SIPM, "level": 1}, {"type": SIPM, "level": 1},
                                                   {"type": PDS, "level": 1}, {"type": PTID, "level": 1}]})
        t = production.table(rows, {}, {}, {}, typed={SIPM: {"spares": 5, "produced": 1200, "passed_qc": 0, "at_factory": 900}, PDS: {"produced": 3, "at_factory": 2}})
        self.assertEqual([(r["spares"], r["produced"], r["passed_qc"], r["at_factory"]) for r in t],
                         [("5", "1,203", "0", "902"), ("5", "1,200", "0", "900"), ("5", "1,200", "0", "900"), ("", "3", "", "2"), ("", "", "", "")])

    def test_produced_among_the_items_in_hwdb(self):
        # #251: a status that says fabrication is over — every status but In Fabrication, Unknown and none
        for i, st in enumerate(("In Fabrication", "Unknown", "", "Waiting on QA/QC Tests", "QA/QC Tests - Passed All", "QA/QC Tests - Use As Is",
                                "QA/QC Tests - Non-conforming", "In Rework", "In Repair", "Broken or Needs Repair", "Permanently Unavailable")):
            HwdbComponentEvent.objects.create(instance="dev", part_type_id=SIPM, part_id=f"{SIPM}-{i}", status=st)
        c = production.counts("dev", [SIPM, PDS])
        self.assertEqual((c[SIPM]["n"], c[SIPM]["made"], c[SIPM]["ok"], c[PDS]["made"]), (11, 8, 2, 0))
        rows = production.normalize_list({"rows": [{"folder": True, "label": "All"}, {"type": SIPM, "level": 1}, {"type": SIPM, "level": 1}]})
        self.assertEqual([r["made"] for r in production.table(rows, {}, c, {})], ["8", "8", "8"])

    def test_write_plan_posts_the_json_with_the_reason(self):
        api = _api()
        production.write_plan(api, SIPM, {**PLAN, "needed": 100}, "orders placed")
        (tid, fileobj, fname), kw = api.post_component_type_image.call_args.args, api.post_component_type_image.call_args.kwargs
        self.assertEqual((tid, fname, kw["comments"]), (SIPM, f"Production_plan_{SIPM}.json", "orders placed"))
        self.assertEqual(json.loads(fileobj.getvalue())["needed"], 100)
        production.write_list(api, PTID, [{"type": SIPM, "label": "x"}], "")
        a = api.post_component_type_image.call_args
        self.assertEqual((a.args[0], a.args[2], a.kwargs["comments"]), (PTID, f"Production_list_{PTID}.json", "Component list (Explorer)"))
        self.assertEqual(json.loads(a.args[1].getvalue()), {"rows": [{"type": SIPM, "label": "x"}]})


class BatchTest(TestCase):
    """#261 (Anselmo 2026-12-11): a type whose HWDB items are batches — the
    pieces behind the items, by the plan's Batch key."""

    def test_the_number_an_item_holds_under_the_key(self):
        n = production.spec_number
        self.assertEqual(n([{"DATA": {"A": {"Batch quantity": 1}}}, {"DATA": {"General batch information": {"Batch quantity": 119.0}}}],
                           "Batch quantity"), 119.0)                                      # the latest specifications, any section
        self.assertEqual(n({"DATA": {"# units in batch": "1,200"}}, "# units in batch"), 1200.0)   # the key itself under DATA, a typed number
        self.assertEqual(n({"DATA": {"eee": {"1": {"batch_no": 3}}}}, "eee.1.batch_no"), 3.0)   # a dotted path
        self.assertEqual(n({"DATA": {"S": {"eee": {"1": {"batch_no": 4}}}}}, "eee.1.batch_no"), 4.0)   # … in a section
        self.assertEqual(n({"DATA": {"v1.2 count": 7}}, "v1.2 count"), 7.0)                # a key with a dot in it, taken whole
        for specs in ([], None, {"DATA": {}}, {"DATA": {"Batch quantity": ""}}, {"DATA": {"Batch quantity": "many"}},
                      {"DATA": {"Batch quantity": True}}, {"DATA": {"Batch quantity": {"n": 1}}}):
            self.assertIsNone(n(specs, "Batch quantity"), specs)

    def test_pieces_summed_over_the_types_items(self):
        api = _api()
        _batch_items(api, [("QA/QC Tests - Passed All", 119), ("Waiting on QA/QC Tests", 150), ("In Fabrication", 40),
                           ("QA/QC Tests - Use As Is", 0.5), ("QA/QC Tests - Passed All", None), (None, 10)], pages=2)
        got = production.batch_counts(api, SIPM, "Batch quantity")
        self.assertEqual(got, {"items": 6, "missing": 1, "pieces": 319.5, "made": 269.5, "ok": 119.5})   # produced: not In Fabrication, not without a status
        self.assertEqual([c.args[1] for c in api._make_request.call_args_list], [f"component-types/{SIPM}/components"] * 2)   # the list alone, page by page
        production.cache_batch("dev", SIPM, "Batch quantity", got)
        production.cache_batch("dev", SIPM, "Batch quantity", {**got, "items": 7})   # read again: the one row
        self.assertEqual(production.cached_batch("dev", {SIPM: {"batch_key": "Batch quantity"}, PDS: {"batch_key": ""}}),
                         {(SIPM, "Batch quantity"): {**got, "items": 7}})
        self.assertEqual(production.cached_batch("dev", {PDS: {}}), {})

    def test_the_keys_the_plan_page_offers(self):
        # Chao 2026-12-11: "a selector to choose from spec keys besides typing" — the keys under which the items hold a number
        api = _api()
        rows = [{"specifications": [{"DATA": {"General batch information": {"Batch quantity": 119.0, "Batch number": 3, "Vendor": "ACME", "Tags": [1, 2]},
                                              "Tracking": {"eee": {"1": {"batch_no": 3.0, "description": "rib"}}}, "Loose": "12"}}]},
                {"specifications": [{"DATA": {"General batch information": {"Batch quantity": "150", "Batch number": None}}}]},
                {"specifications": []}, {"specifications": {"DATA": {}}}]
        api._make_request.side_effect = lambda *a, **kw: {"data": rows, "pagination": {"pages": 1}}
        got = production.batch_key_options(api, SIPM)
        self.assertEqual(got, {"items": 4, "keys": [{"key": "Batch quantity", "n": 2}, {"key": "Batch number", "n": 1},
                                                    {"key": "Loose", "n": 1}, {"key": "eee.1.batch_no", "n": 1}]})
        self.assertEqual([c.kwargs["params"] for c in api._make_request.call_args_list], [{"page": 1, "size": 100}])   # a small type: one call
        # a big type: the 100 items created last ("we want the latest items … reduce to 100")
        def made(day, key, n):
            return [{"created": f"2026-{day}T09:00:00-06:00", "specifications": [{"DATA": {"S": {key: 5}}}]}] * n
        book = {1: made("01-05", "Old key", 99) + made("01-06", "Old key", 1), 399: made("11-20", "Mid key", 100), 400: made("12-11", "New key", 30)}
        api._make_request.reset_mock()
        api._make_request.side_effect = lambda *a, params=None, **kw: {"data": book[params["page"]], "pagination": {"pages": 400}}
        big = production.batch_key_options(api, SIPM)   # the list runs oldest first: its last page, and the one before it since that one is short
        self.assertEqual([c.kwargs["params"]["page"] for c in api._make_request.call_args_list], [1, 400, 399])
        self.assertEqual(big, {"items": 100, "keys": [{"key": "Mid key", "n": 70}, {"key": "New key", "n": 30}]})
        book[400] = made("12-11", "New key", 100)       # a full last page is the sample
        api._make_request.reset_mock()
        self.assertEqual(production.batch_key_options(api, SIPM)["keys"], [{"key": "New key", "n": 100}])
        self.assertEqual([c.kwargs["params"]["page"] for c in api._make_request.call_args_list], [1, 400])
        book[1] = made("12-11", "New key", 60) + made("12-01", "Mid key", 40)   # a list that runs newest first: its first page, nothing more
        api._make_request.reset_mock()
        self.assertEqual(production.batch_key_options(api, SIPM)["keys"], [{"key": "New key", "n": 60}, {"key": "Mid key", "n": 40}])
        self.assertEqual(api._make_request.call_count, 1)
        api._make_request.side_effect = lambda *a, params=None, **kw: {"data": made("01-05", "Old key", 100) if params["page"] == 1 else made("12-11", "New key", 30),
                                                                       "pagination": {"pages": 2}}
        api._make_request.reset_mock()                  # two pages, the second short: the first is not read twice
        self.assertEqual(production.batch_key_options(api, SIPM)["keys"], [{"key": "Old key", "n": 70}, {"key": "New key", "n": 30}])
        self.assertEqual(api._make_request.call_count, 2)
        api._make_request.side_effect = lambda *a, **kw: {"data": rows, "pagination": {"pages": 1}}
        for k in got["keys"]:                                                  # each is read back as the table will read it
            self.assertIsNotNone(production.spec_number(rows[0]["specifications"], k["key"]), k)
        self.client.force_login(get_user_model().objects.create_user("b", "b@b.io", "pw"))
        m1, m2 = _mocked(api)
        with m1, m2:
            self.assertEqual(self.client.get(f"/hw/dev/plan/{SIPM}/batch-keys/").json(), got)
            api._make_request.side_effect = requests.ConnectionError("down")
            self.assertEqual(self.client.get(f"/hw/dev/plan/{SIPM}/batch-keys/").json(), {"items": 0, "keys": []})   # nothing to pick: the box is typed in

    def test_the_table_has_the_pieces_and_a_folder_their_total(self):
        rows = production.normalize_list({"rows": [{"folder": True, "label": "Frame"}, {"type": SIPM, "level": 1}, {"type": PDS, "level": 1},
                                                   {"type": PTID, "level": 1}, {"type": SIPM, "level": 1, "label": "again"}]})
        plans = {SIPM: {**production.normalize_plan(PLAN), "batch_key": "Batch quantity"},
                 PDS: {**production.normalize_plan({}), "batch_key": "Qty"}, PTID: production.normalize_plan({})}
        batch = {(SIPM, "Batch quantity"): {"items": 6, "missing": 1, "pieces": 319.5, "made": 269.5, "ok": 119.0},
                 (PDS, "Other key"): {"items": 1, "missing": 0, "pieces": 9, "made": 9, "ok": 9}}
        t = production.table(rows, plans, production.counts("dev", [SIPM, PDS, PTID]), {}, date(2026, 12, 11), {}, batch)
        self.assertEqual([(r["batch_key"], r["bmade"], r["bok"], r["batch_missing"]) for r in t],
                         [("", "269.5", "119", False),                     # the folder: each batch type's pieces once
                          ("Batch quantity", "269.5", "119", True),
                          ("Qty", "", "", False),                          # a key whose pieces were never read
                          ("", "", "", False),                             # no batch type
                          ("Batch quantity", "269.5", "119", True)])
        self.assertEqual(t[1]["batch_note"], "“Batch quantity” summed over 6 items in HWDB — 1 holds no number")
        self.assertEqual(t[2]["batch_note"], "“Qty” not read from HWDB yet — open this consortium’s table")
        self.assertEqual((t[0]["batch_note"], t[3]["batch_note"]), ("", ""))
        cols = production.columns(t)
        self.assertTrue(cols["batch"])
        self.assertIn(("bmade", "Batch items produced"), cols["ticks"])
        self.assertEqual(production.export_rows(t)[1][11:13], [269.5, 119])   # numbers in the file
        self.assertEqual(production.table(rows[1:2], plans, {}, {}, date(2026, 12, 11))[0]["bmade"], "")   # no pieces given


class StatusPageTest(TestCase):
    URL = f"/hw/dev/status/{PTID}/"

    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("s", "s@s.io", "pw"))
        _node(PTID, instance="dev", system_id=1, system_name="Sandbox", subsystem_id=6,
              subsystem_name="Test Production Status", component_type_name="Test Production Status",
              full_name="Z.Sandbox.Test Production Status.Test Production Status")
        _node(PDS, instance="dev", component_type_name="PDS module")
        for i in range(3):
            HwdbComponentEvent.objects.create(instance="dev", part_type_id=SIPM, part_id=f"{SIPM}-{i}", status="available")

    def test_a_batch_types_pieces_are_read_shown_and_kept(self):
        # #261: the plan names the key; opening the table reads the type's items from HWDB and keeps the sums
        from explore.models import ProductionBatch
        api = _api(plans={SIPM: {**PLAN, "batch_key": "Batch quantity"}})
        _batch_items(api, [("QA/QC Tests - Passed All", 119), ("Waiting on QA/QC Tests", 150), ("In Fabrication", 40), ("Available", None)])
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(self.URL).content.decode()
        self.assertEqual([c.args[1] for c in api._make_request.call_args_list], [f"component-types/{SIPM}/components"])   # the batch type alone
        self.assertIn('<th data-col="bmade" class="ps-hwdb" title="For a type whose HWDB items are batches: the pieces in the items produced — '
                      'the plan’s Batch key summed over them"><span class="ps-by">batch items</span>Produced</th>'
                      '<th data-col="bok" class="ps-hwdb" title="For a type whose HWDB items are batches: the pieces in the items that passed QC">'
                      '<span class="ps-by">batch items</span>Passed QC</th><th data-col="fdone">', html)
        note = "“Batch quantity” summed over 4 items in HWDB — 1 holds no number"
        self.assertIn(f'<td data-col="bmade" class="cl-const ps-num ps-hwdb" title="{note}">269 <span class="ps-warn">&#9888;</span></td>\n'
                      f'    <td data-col="bok" class="cl-const ps-num ps-hwdb" title="{note}">119</td>', html)
        self.assertIn('<td data-col="bmade" class="cl-const ps-num ps-hwdb ps-none">—</td>', html)   # the row that is no batch type
        self.assertIn('<label><input type="checkbox" data-col="bmade" autocomplete="off" checked> Batch items produced</label>', html)
        b = ProductionBatch.for_instance("dev").get()
        self.assertEqual((b.part_type_id, b.key, b.items, b.missing, b.pieces, b.made, b.ok), (SIPM, "Batch quantity", 4, 1, 309.0, 269.0, 119.0))
        self.assertEqual(ProductionPlan.for_instance("dev").get(part_type_id=SIPM, consortium="").batch_key, "Batch quantity")
        # the overview and the export: off what was kept, no HWDB call
        from explore.models import ConsortiumTypeOverride
        ConsortiumTypeOverride.objects.create(instance="dev", part_type_id=PTID)
        api._make_request.reset_mock()
        overview = self.client.get("/hw/dev/status/").content.decode()
        self.assertIn(f'title="{note}">269 <span class="ps-warn">', overview)
        self.assertIn(",269,119,", self.client.get(f"/hw/dev/status/{PTID}/export.csv").content.decode())
        api._make_request.assert_not_called()
        # a read that fails: said, and what was kept still shows
        api._make_request.side_effect = requests.ConnectionError("down")
        with m1, m2:
            html = self.client.get(self.URL).content.decode()
        self.assertIn(f"The batch items of {SIPM} could not be read from HWDB — down", html)
        self.assertIn(f'title="{note}">269 <span class="ps-warn">', html)
        # no batch type on the table: no such columns, nothing read
        api2 = _api()
        a, b2 = _mocked(api2)
        with a, b2:
            html = self.client.get(self.URL).content.decode()
        self.assertNotIn('data-col="bmade"', html)
        api2._make_request.assert_not_called()

    def test_generates_the_table_and_fills_the_caches(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            r = self.client.get(self.URL)
            html = r.content.decode()
        self.assertEqual(r.status_code, 200)
        self.assertIn("<h1>Test Production Status</h1>", html)
        self.assertIn(f'<table class="cl-table cl-gridlines ps-table" data-table="{PTID}">', html)   # the fill page's table look
        self.assertIn('<th class="ps-ch">Component</th><th data-col="type">Type ID</th><th data-col="needed">Needed</th><th data-col="spares" title="Spares planned">Spares</th><th data-col="produced" title="Produced, whether in HWDB or not — typed on the plan page"><span class="ps-by">by hand</span>Produced</th><th data-col="passed_qc" title="Passed QC, whether in HWDB or not — typed on the plan page"><span class="ps-by">by hand</span>Passed QC</th><th data-col="at_factory" title="At the factory that builds them in — typed on the plan page">At assembly factory</th><th data-col="n" class="ps-hwdb">In HWDB</th><th data-col="made" class="ps-hwdb" title="Of the items in HWDB, those whose status is not In Fabrication, Unknown or none"><span class="ps-by">in HWDB</span>Produced</th><th data-col="ok" class="ps-hwdb" title="Of the items in HWDB, those whose status is Passed All or Use As Is"><span class="ps-by">in HWDB</span>Passed QC</th><th data-col="fdone">First completed by</th><th data-col="fneed">First needed by</th><th data-col="done">Last completed by</th><th data-col="need">Last needed by</th><th data-col="float">Float (months)</th><th data-col="comment">Comment</th><th class="ps-g">', html)
        self.assertNotIn('class="ps-folds"', html)   # a flat list: no fold controls, no toggles
        self.assertNotIn('class="ps-tog', html)
        self.assertIn(f'<tr data-level="0" data-t="{SIPM}">\n    <th scope="row" class="cl-rowlab"><div class="ps-lab"><a href="/hw/dev/?node={SIPM}" title="the type’s page">SiPM boards (6 SiPMs)</a>'
                      f'<a class="ps-plan" href="/hw/dev/plan/{SIPM}/?for={PTID}" title="Edit the plan — set 2026-10-08 by chaoz">&#9998;</a></div></th>', html)   # Chao 2026-10-27: a pencil by the name, the Type ID cell bare
        self.assertIn(f'<td data-col="type" class="cl-const ps-types">{SIPM}</td>', html)
        self.assertIn('<td data-col="needed" class="cl-const ps-num">48,000</td>', html)
        self.assertIn('<td data-col="n" class="cl-const ps-num ps-hwdb" title="3 available">3</td>', html)
        self.assertIn('<td data-col="need" class="cl-const">May 2028</td>', html)
        self.assertIn('<td data-col="float" class="cl-const ps-num">17</td>', html)
        self.assertIn('<span class="clmd-green"><strong>Near completion</strong></span>', html)   # Markdown + colours
        self.assertIn("<li>HPK all tested</li>", html)
        # the type without a plan: its name, dashes, a "set plan" link for the architect
        self.assertIn('title="the type’s page">PDS module</a><a class="ps-plan"', html)
        self.assertIn(f'<a class="ps-plan" href="/hw/dev/plan/{PDS}/?for={PTID}" title="No plan on this type yet — set one">&#9998;</a>', html)
        self.assertIn('<td data-col="needed" class="cl-const ps-num ps-none">—</td>', html)
        self.assertIn('<td data-col="n" class="cl-const ps-num ps-hwdb" title="no items in the mirror">0</td>', html)
        self.assertIn(f'href="/hw/dev/plan-list/{PTID}/?next=', html)   # ✎ Component list
        self.assertIn(f'<a class="es-btn quiet" style="margin-left:auto; text-decoration:none;" href="/hw/dev/status/{PTID}/resources/"', html)   # #213
        self.assertNotIn("ps-rev", html)   # no Submission picker: the history is per plan
        self.assertEqual(ProductionList.for_instance("dev").get(part_type_id=PTID).rows, production.normalize_list(LIST))
        self.assertEqual(ProductionPlan.for_instance("dev").get(part_type_id=SIPM).needed, 48000)
        self.assertFalse(ProductionPlan.for_instance("dev").filter(part_type_id=PDS).exists())
        # one listing per type read, one fetch per newest file
        self.assertEqual(api.get_component_type_images.call_count, 3)
        self.assertEqual(api.get_image_response.call_count, 2)

    def test_tree_and_plan_of(self):
        # #211: nested rows fold, a row reads the named consortium's plan
        other = "Z00100600003"
        lst = {"rows": [{"type": PDS, "label": "PDS modules", "level": 0}, {"type": SIPM, "level": 1, "plan_of": other}]}
        api = _api(lst=lst, plans={SIPM: PLAN})
        api.get_component_type_images.side_effect = None
        files = {"l1": lst, "p-plain": PLAN, "p-other": {**PLAN, "needed": 7, "completed_by": "2029-06"}}
        listing = {PTID: [{"image_id": "l1", "image_name": f"Production_list_{PTID}.json", "created": "2026-10-08T10:00:00"}],
                   SIPM: [{"image_id": "p-plain", "image_name": f"Production_plan_{SIPM}.json", "created": "2026-10-08T10:00:00"},
                          {"image_id": "p-other", "image_name": f"Production_plan_{SIPM}_{other}.json", "created": "2026-10-09T10:00:00"},
                          {"image_id": "c1", "image_name": f"Checklist_{SIPM}_QC.json", "created": "2026-10-01T00:00:00"},
                          {"image_id": "c2", "image_name": f"Checklist_{SIPM}_Old.json", "created": "2026-10-01T00:00:00", "comments": "[retired]"}],
                   PDS: [{"image_id": "c3", "image_name": f"Checklist_{PDS}_Receiving.json", "created": "2026-10-01T00:00:00"}]}
        api.get_component_type_images.side_effect = lambda t: {"data": listing.get(t, [])}
        api.get_image_response.side_effect = lambda iid: mock.Mock(content=json.dumps(files[iid]).encode())
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(self.URL).content.decode()
        self.assertIn('<th class="ps-ch">\n<span class="ps-folds"><button type="button" class="ps-fold" data-fold="close" title="Collapse all" aria-label="Collapse all">', html)   # Chao 2026-12-03: icons in the header, not pills over the table
        self.assertEqual([html.split(f'data-fold="{k}" title="')[1].split('"')[0] for k in ("close", "level-close", "level", "open")],
                         ["Collapse all", "Collapse one level", "Expand one level", "Expand all"])
        self.assertNotIn("ps-fold-btn", html.split("</style>")[-1].split("<script>")[0])   # Chao 2026-12-02: a level at a time, for deep folders
        self.assertIn('<span class="ps-cols" title="Columns to show — remembered in this browser"><label><input type="checkbox" data-col="type" autocomplete="off"> Type ID</label><label><input type="checkbox" data-col="needed" autocomplete="off" checked> Needed</label>', html)
        self.assertIn('<th data-col="float">Float (months)</th><th data-col="comment">Comment</th><th class="ps-g">', html)
        self.assertIn('localStorage.setItem("psCols:" + tableOf(bar).dataset.table', html)
        self.assertIn(f'<tr data-level="0" data-t="{PDS}">\n    <th scope="row" class="cl-rowlab"><div class="ps-lab"><button type="button" class="ps-tog" aria-expanded="true" title="Fold its rows"></button><a href="/hw/dev/?node={PDS}"', html)
        self.assertIn(f'<tr data-level="1" data-t="{SIPM}">\n    <th scope="row" class="cl-rowlab" style="padding-left:18px; --ps-in:18px;"><div class="ps-lab"><span class="ps-tog ps-tog-none"></span><a href="/hw/dev/?node={SIPM}"', html)
        self.assertIn(f'<a class="ps-plan" href="/hw/dev/plan/{SIPM}/?for={other}" title="Edit the plan — set 2026-10-08 by chaoz ({other}’s)">', html)
        self.assertIn('<td data-col="needed" class="cl-const ps-num">7</td>', html)   # the other consortium's plan, not the plain one
        self.assertIn('<td data-col="done" class="cl-const">Jun 2029</td>', html)
        self.assertIn('<th data-col="float">Float (months)</th><th data-col="comment">Comment</th><th class="ps-g">', html)
        self.assertIn('localStorage.setItem("psFold:" + tbl.dataset.table', html)
        cached = ProductionList.for_instance("dev").get(part_type_id=PTID).rows
        self.assertEqual([(r["level"], r["plan_of"]) for r in cached], [(0, ""), (1, other)])
        self.assertEqual(ProductionPlan.for_instance("dev").get(part_type_id=SIPM, consortium=other).needed, 7)
        self.assertEqual(ProductionPlan.for_instance("dev").get(part_type_id=SIPM, consortium="").needed, 48000)
        # the overview draws the same tree from the caches
        ConsortiumTypeOverride.objects.create(instance="dev", part_type_id=PTID)
        html = self.client.get("/hw/dev/status/").content.decode()
        self.assertIn('data-fold="close" title="Collapse all"', html)
        self.assertIn('<td data-col="needed" class="cl-const ps-num">7</td>', html)

    def test_passed_qc_column(self):
        # Anselmo + Hajime 2026-11-20: of the items in HWDB, those whose status is Passed All or Use As Is
        for i, st in enumerate(("QA/QC Tests - Passed All", "QA/QC Tests - Passed All", "QA/QC Tests - Use As Is", "Waiting on QA/QC Tests", "")):
            HwdbComponentEvent.objects.create(instance="dev", part_type_id=PDS, part_id=f"{PDS}-{i}", status=st)
        self.assertEqual({t: (c["n"], c["ok"]) for t, c in production.counts("dev", [SIPM, PDS, PTID]).items()},
                         {SIPM: (3, 0), PDS: (5, 3), PTID: (0, 0)})
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(self.URL).content.decode()
        self.assertIn('<input type="checkbox" data-col="ok" autocomplete="off" checked> Passed QC (HWDB)</label>', html)
        row = html.split(f'<tr data-level="0" data-t="{PDS}">')[1].split("</tr>")[0]
        self.assertIn('">5</td>\n    <td data-col="made" class="cl-const ps-num ps-hwdb">4</td>\n    <td data-col="ok" class="cl-const ps-num ps-hwdb">3</td>', row)

    def test_typed_counts_columns(self):
        # #251: the status page reads each type's counts file as it reads the plan, caches it, and the overview draws the same
        other = "Z00100600003"
        cname = f"Production_counts_{SIPM}.json"
        api = _api(lst={"rows": [{"type": SIPM}, {"type": PDS}, {"type": SIPM, "plan_of": other, "label": "theirs"}]},
                   files={"c-plain": {"spares": 100, "produced": 1200, "passed_qc": 1100}, "c-own": {"produced": 7}, "c-theirs": {"produced": 9}})
        listing = api.get_component_type_images.side_effect(SIPM)["data"]
        listing += [{"image_id": "c-plain", "image_name": cname, "created": "2026-12-01T09:00:00"},
                    {"image_id": "c-theirs", "image_name": f"Production_counts_{SIPM}_{other}.json", "created": "2026-12-01T09:00:00"}]
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(self.URL).content.decode()
        self.assertIn('<input type="checkbox" data-col="produced" autocomplete="off" checked> Produced (by hand)</label>', html)
        cells = lambda key: html.split(f'<tr data-level="0" data-t="{key}">')[1].split('<td data-col="n"')[0]   # noqa: E731
        self.assertIn('<td data-col="spares" class="cl-const ps-num">100</td>\n    <td data-col="produced" class="cl-const ps-num">1,200</td>\n'
                      '    <td data-col="passed_qc" class="cl-const ps-num">1,100</td>', cells(SIPM))
        self.assertIn('<td data-col="produced" class="cl-const ps-num ps-none">—</td>', cells(PDS))
        self.assertIn('<td data-col="produced" class="cl-const ps-num">9</td>', html.split("theirs</a>")[1].split("</tr>")[0])   # the plan_of row: that consortium's
        self.assertEqual({(c.consortium, c.produced) for c in ProductionCount.for_instance("dev").filter(part_type_id=SIPM)}, {("", 1200), (other, 9)})
        # this table's own counts of the type come before the plain ones
        listing.append({"image_id": "c-own", "image_name": f"Production_counts_{SIPM}_{PTID}.json", "created": "2026-12-02T09:00:00"})
        with m1, m2:
            html = self.client.get(self.URL).content.decode()
            self.assertIn('<td data-col="produced" class="cl-const ps-num">7</td>', cells(SIPM))
            ConsortiumTypeOverride.objects.create(instance="dev", part_type_id=PTID)
            html = self.client.get("/hw/dev/status/").content.decode()
        self.assertIn('<td data-col="produced" class="cl-const ps-num">7</td>', cells(SIPM))

    def test_the_timeline_view(self):
        # #263: the table carries a second view, Timeline — the Table view first, the switch on the heading line after the table's name and type id, the cells of the view after each row's own
        m1, m2 = _mocked(_api())
        with m1, m2:
            html = self.client.get(self.URL).content.decode()
        self.assertIn(f'<span class="mono" style="font-size:12px; color:var(--dim);">{PTID}</span>\n    <span class="ps-viewbar" data-for="{PTID}"><span class="ps-view" role="group" aria-label="View"><button type="button" data-view="table" aria-pressed="true">Table</button>'
                      '<button type="button" data-view="timeline" aria-pressed="false" title="Each row’s progress bar on a time axis, with its needed-by dates">Timeline</button></span><label class="ps-arr">Arrange <select class="ps-arrange"', html)
        self.assertIn('<option value="list">As listed</option><option value="dep">By dependency</option></select></label><span class="ps-tlctl" hidden><label>Against needed <select', html)
        self.assertIn('<select class="ps-pick" autocomplete="off" title="The number in the figure — the bar does not change"><option value="ok">Passed QC</option><option value="made">Produced</option>'
                      '<option value="n">In HWDB</option><option value="produced">Produced (by hand)</option><option value="passed_qc">Passed QC (by hand)</option>'
                      '<option value="at_factory">At assembly factory</option></select>', html)
        self.assertIn('<option value="tree">As in the table</option><option value="date">By needed-by date</option></select></label></span></span>\n\n    <a class="es-btn quiet"', html)   # after the type's id, before the page's buttons
        self.assertNotIn("Rows with no plan", html)   # Chao 2026-12-15: every row shows in both views
        self.assertIn('<div class="ps-bar"><span class="ps-cols" title="Columns to show — remembered in this browser">', html)   # the ticks and the key stay above the table
        # the key (#267): the bar's three stages and the two typed by hand in their colours — no line at Needed, no spares, no circle for the factory —
        # then the bar on the axis, a date alone, the two needed-by lines, a folder
        self.assertIn('<div class="ps-keys" hidden><div><b>Progress</b><span><i class="ps-seg s3"></i>Passed QC</span><span><i class="ps-seg s2"></i>Produced</span><span><i class="ps-seg s1"></i>In HWDB</span>'
                      '<span><i class="ps-hand q"></i>By hand: passed QC</span><span><i class="ps-hand"></i>By hand: produced</span></div>\n'
                      '<div><b>Timeline</b><span><i class="ps-kbar"></i>Production: first to last completed by</span><span><i class="ps-tick"></i>One completed-by date</span>'
                      '<span><i class="ps-kl f"></i>First needed by</span><span><i class="ps-kl l"></i>Last needed by</span><span><i class="ps-env"></i>A folder: its earliest to its latest date</span></div></div>', html)
        for gone in ("ps-needline", "ps-spare", "ps-af", "ps-m ", "ps-conn", "ps-asm", "ps-fl "):
            self.assertNotIn(gone, html)
        self.assertIn('<label>Sort <select class="ps-order"', html)
        self.assertIn('<tbody style="--ps-grid: repeating-linear-gradient(to bottom, var(--dim) 0 4px, transparent 4px 7px) ', html)
        self.assertIn('<th class="ps-g"><span class="ps-fig"><b data-n="ok">Passed QC</b><b data-n="made">Produced</b>', html)
        self.assertIn(' <span class="ps-of">/ needed</span></span></th><th class="ps-g ps-flth">Float</th><th class="ps-g ps-tlh"><div class="ps-ax">', html)   # the figure, the float, the axis
        self.assertIn('<span class="now" style="left:', html)
        body = html.split("<tbody")[1]
        sipm, pds = body.split("</tr>")[0], body.split("</tr>")[1]
        # the SiPM row: 3 items in HWDB, all produced, none passed — against a needed of 48,000; its float between Dec 2026 and May 2028, a figure
        self.assertIn('<td class="ps-g ps-pg"><span class="ps-fig"><b data-n="ok">0</b><b data-n="made">3</b><b data-n="n">3</b><b data-n="produced">–</b><b data-n="passed_qc">–</b>'
                      '<b data-n="at_factory">–</b> / 48,000</span></td>\n    <td class="ps-g ps-flt">17 mo</td>\n    <td class="ps-g ps-tl" data-k="2028-05-15" data-path="">', sipm)
        # it has a last completed-by and no first: its bar at the left of the axis, what is missing beside it, a tick at the date; its last needed-by a line
        self.assertIn('<div class="ps-trk"><div class="ps-ptrk ps-gp nodate"><i class="ps-base"></i><i class="ps-seg s2 end" style="left:0.00%; width:0.01%;"></i></div>'
                      '<span class="ps-gnote">no first completed-by</span><i class="ps-tick" style="left:', sipm)
        self.assertIn('%;"></i></div><i class="ps-vl l" style="left:', sipm)
        self.assertNotIn('ps-vl f', sipm)   # no first needed-by, its own or inherited
        self.assertNotIn("title=", sipm.split('<td class="ps-g ps-pg">')[1])   # no hint of the browser's on a type row's drawing: the card says it all
        self.assertIn('card.className = "ps-card"', html)
        self.assertIn('if ((v === "timeline" || v === "table") && (!q.get("c") || q.get("c") === tbl.dataset.table)) { st.view = v;', html)   # the view has an address: ?v=timeline
        self.assertIn('p.set("v", tbl.dataset.view);', html)
        self.assertIn('bar.querySelectorAll(".ps-cols input").forEach(function (c) {', html)   # the card: the row's own cells under the ticks' names
        self.assertTrue(sipm.rstrip().endswith('%;"></i></td>'))   # after the row's own cells
        # the joins of the two lines are the script's, drawn anew after a fold (the fold's script says when)
        self.assertIn('tbl.addEventListener("psfold", join);', html)
        self.assertIn('tbl.dispatchEvent(new CustomEvent("psfold"));', html)
        self.assertIn('if (tbl.dataset.view !== "timeline" || tbl.dataset.order === "date") return;', html)
        self.assertIn('.ps-table, .ps-bar { --ps-s1: #d9a35e; --ps-s2: #b06f25; --ps-s3: #4a9bd4; --ps-todo: #d9d2c3; }', html)
        # the PDS row has no plan and no item: nothing drawn, no day to sort by — and shown all the same
        self.assertIn('<td class="ps-g ps-pg"><span class="ps-fig"></span></td>\n    <td class="ps-g ps-flt"></td>\n    <td class="ps-g ps-tl" data-k="" data-path=""><div class="ps-trk"></div></td>', pds)
        self.assertIn('localStorage.setItem(key, JSON.stringify(st))', html)
        # the overview draws the same table off what was kept
        ConsortiumTypeOverride.objects.create(instance="dev", part_type_id=PTID)
        over = self.client.get("/hw/dev/status/").content.decode()
        self.assertIn(f'{PTID}</a>\n        <span class="ps-viewbar" data-for="{PTID}"><span class="ps-view"', over)   # after the table's name and type id
        self.assertIn('<div class="ps-trk"><div class="ps-ptrk ps-gp nodate"><i class="ps-base"></i>', over)

    def test_arranged_by_dependency(self):
        # #265: opening the table reads what each listed type is made of and keeps it; ?a=dep draws the rows under the type they go into
        api = _api(plans={SIPM: PLAN, PDS: {"needed": 100, "completed_by": "2026-06"}})
        records = {PDS: {"category": "generic", "connectors": {"SiPM 1": SIPM, "SiPM 2": SIPM, "Flange": "D00400300099"}}, SIPM: {"category": "generic", "connectors": {}}}
        api.get_component_type.side_effect = lambda t: {"data": records[t]}
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(self.URL).content.decode()
        self.assertEqual(sorted(c.args[0] for c in api.get_component_type.call_args_list), [SIPM, PDS])   # one record per listed type
        self.assertEqual(ProductionList.for_instance("dev").get(part_type_id=PTID).parts, {PDS: {SIPM: 2}})   # the listed types alone
        # as listed still, the pick beside the view's switch
        self.assertIn('Timeline</button></span><label class="ps-arr">Arrange <select class="ps-arrange" autocomplete="off" title="By dependency: each row under the type it goes into — '
                      'by the types’ sub-component positions in HWDB"><option value="list">As listed</option><option value="dep">By dependency</option></select></label><span class="ps-tlctl" hidden>', html)
        self.assertLess(html.index(f'data-t="{SIPM}"'), html.index(f'data-t="{PDS}"'))
        self.assertNotIn('class="ps-x"', html)
        # #266, in either arrangement: the SiPM boards keep their own needed-by, May 2028, alone in its cell (Anselmo 2026-12-17: two dates made the rows
        # taller; Chao: "never show both dates") — the one they inherit, the module's completed-by, is in a column of its own, unticked until asked for
        self.assertIn('>May 2028</td>\n    <td data-col="ineed" class="cl-const" title="PDS module’s last completed by">Jun 2026</td>\n'
                      '    <td data-col="float" class="cl-const ps-num">17</td>', html)
        self.assertIn('<th data-col="need">Last needed by</th><th data-col="ineed" title="The last needed-by a part inherits: its nearest assembly’s last completed-by">'
                      '<span class="ps-by">inherited</span>Last needed by</th><th data-col="float">', html)
        self.assertIn('<label><input type="checkbox" data-col="need" autocomplete="off" checked> Last needed</label>'
                      '<label><input type="checkbox" data-col="ineed" autocomplete="off" data-opt="1"> Last needed (inherited)</label>', html)
        self.assertIn('<td data-col="ineed" class="cl-const ps-none">—</td>', html)   # the module inherits none
        self.assertNotIn('class="ps-inh"', html)
        self.assertIn('<span class="ps-warn" title="Last completed by Dec 2026 is after PDS module’s Jun 2026">&#9888;</span>', html)
        self.assertEqual(html.count('<i class="ps-vl l" style="left:'), 1)   # the Timeline: the SiPM boards' line at their own needed-by, May 2028 (#267)
        self.assertNotIn('PDS module’s first completed by', html)   # the module has no first completed-by to pass down
        with m1, m2:
            html = self.client.get(self.URL + "?a=dep").content.decode()
        self.assertIn('<option value="dep" selected>By dependency</option>', html)
        self.assertIn(f'<tr data-level="0" data-t="{PDS}">\n    <th scope="row" class="cl-rowlab"><div class="ps-lab"><button type="button" class="ps-tog" aria-expanded="true" title="Fold its rows"></button>', html)
        self.assertIn(f'<tr data-level="1" data-t="{SIPM}">', html)
        self.assertLess(html.index(f'data-t="{PDS}"'), html.index(f'data-t="{SIPM}"'))
        self.assertIn('title="the type’s page">SiPM boards (6 SiPMs)</a><small class="ps-x" title="2 positions of the type above take it">&times;2</small><a class="ps-plan"', html)
        # the SiPM boards are completed in Dec 2026, after the module they go into, Jun 2026: the ⚠ in the table; the Timeline's line stays at their
        # own needed-by (#267: the line of #265, at the inherited date beside the row's own, is gone)
        self.assertIn('<span class="ps-warn" title="Last completed by Dec 2026 is after PDS module’s Jun 2026">&#9888;</span>', html)
        self.assertEqual(html.count('<i class="ps-vl l" style="left:'), 1)
        self.assertNotIn("Inherited last needed by</span>", html)
        self.assertIn('>May 2028</td>\n    <td data-col="ineed" class="cl-const" title="PDS module’s last completed by">Jun 2026</td>', html)
        self.assertIn('p.set("a", arr.value);\n      if (document.querySelector(".hc-cons")) p.set("c", tbl.dataset.table);', html)   # a pick names its choice, ?a=dep or ?a=list
        self.assertEqual(ProductionList.for_instance("dev").get(part_type_id=PTID).rows[0]["type"], SIPM)   # the list is kept as listed
        # the overview, off what was kept: by dependency for the table ?c= names, as listed otherwise — the pick offered either way
        ConsortiumTypeOverride.objects.create(instance="dev", part_type_id=PTID)
        over = self.client.get(f"/hw/dev/status/?c={PTID}&a=dep").content.decode()
        self.assertIn('<option value="dep" selected>By dependency</option>', over)
        self.assertLess(over.index(f'data-t="{PDS}"'), over.index(f'data-t="{SIPM}"'))
        self.assertIn('if (a) p.set("a", a.value);', over)
        # the choice is kept per table for the login (Chao 2026-12-17: "it seems it sometimes remember and sometimes not"): a page reached
        # by a link without ?a= comes as it was left — the overview and the table's own page alike; ?a= without the table it is for changes nothing
        with m1, m2:
            for url in ("/hw/dev/status/", "/hw/dev/status/?a=list", f"/hw/dev/status/?c={SIPM}&a=list", self.URL, self.URL + "?v=timeline"):
                page = self.client.get(url).content.decode()
                self.assertIn('<option value="dep" selected>By dependency</option>', page, url)
                self.assertLess(page.index(f'data-t="{PDS}"'), page.index(f'data-t="{SIPM}"'), url)
            self.assertEqual(self.client.session["ps_dep_dev"], [PTID])
            # ?a=list for the table: as listed, and kept so — from either page
            for back, urls in ((f"/hw/dev/status/?c={PTID}&a=list", ("/hw/dev/status/", self.URL)), (self.URL + "?a=list", (self.URL, "/hw/dev/status/"))):
                for url in (back, *urls):
                    page = self.client.get(url).content.decode()
                    self.assertIn('<option value="dep">By dependency</option>', page, url)
                    self.assertLess(page.index(f'data-t="{SIPM}"'), page.index(f'data-t="{PDS}"'), url)
                self.assertEqual(self.client.session["ps_dep_dev"], [])
                self.client.get(self.URL + "?a=dep")
        # a record that cannot be read keeps what was kept of the type; a save of the list leaves it too
        api.get_component_type.side_effect = requests.ConnectionError("down")
        with m1, m2:
            self.client.get(self.URL)
        self.assertEqual(ProductionList.for_instance("dev").get(part_type_id=PTID).parts, {PDS: {SIPM: 2}})
        production.cache_list("dev", PTID, LIST["rows"])
        self.assertEqual(ProductionList.for_instance("dev").get(part_type_id=PTID).parts, {PDS: {SIPM: 2}})
        # a table no type of which goes into another (Chao 2026-12-17: "we should show the option list in either case"): the pick all the
        # same, and picked it says there is nothing to arrange by — the rows as listed
        api.get_component_type.side_effect = lambda t: {"data": {"category": "generic", "connectors": {}}}
        none = '<span class="ps-nodep">No dependency in HWDB for any type</span>'
        with m1, m2:
            html = self.client.get(self.URL + "?a=dep").content.decode()
            plain = self.client.get(self.URL + "?a=list").content.decode()
        self.assertIn('<option value="dep" selected>By dependency</option></select></label>' + none + '<span class="ps-tlctl" hidden>', html)
        self.assertLess(html.index(f'data-t="{SIPM}"'), html.index(f'data-t="{PDS}"'))
        self.assertEqual(ProductionList.for_instance("dev").get(part_type_id=PTID).parts, {})
        self.assertIn('<option value="dep">By dependency</option></select></label><span class="ps-tlctl" hidden>', plain)
        self.assertNotIn(none, plain)   # the style names the class; the words are not on the page
        over = self.client.get(f"/hw/dev/status/?c={PTID}&a=dep").content.decode()   # the overview, off what was kept, says the same
        self.assertIn('<option value="dep" selected>By dependency</option></select></label>' + none, over)
        self.assertNotIn(none, self.client.get(f"/hw/dev/status/?c={PTID}&a=list").content.decode())

    def test_by_dependency_a_row_is_named_by_its_folder(self):
        # #265 (Anselmo 2026-12-17): arranged by dependency the folders are gone, and the folder's name says more than the label — it comes first, as the link
        lst = {"rows": [{"folder": True, "label": "Photon detectors", "level": 0}, {"folder": True, "label": "SiPM", "level": 1}, {"type": SIPM, "label": "Board", "level": 2},
                        {"folder": True, "label": "Modules", "level": 1}, {"type": PDS, "level": 2}]}
        api = _api(lst=lst)
        api.get_component_type.side_effect = lambda t: {"data": {"category": "generic", "connectors": {"SiPM 1": SIPM, "SiPM 2": SIPM} if t == PDS else {}}}
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(self.URL + "?a=dep").content.decode()
            listed = self.client.get(self.URL + "?a=list").content.decode()
        self.assertIn(f'<small class="ps-was">Modules</small><a href="/hw/dev/?node={PDS}" title="the type’s page">PDS module</a><a class="ps-plan"', html)   # the component's own name stays the link
        self.assertIn(f'<small class="ps-was">SiPM</small><a href="/hw/dev/?node={SIPM}" title="the type’s page">Board</a><small class="ps-x" title="2 positions of the type above take it">&times;2</small><a class="ps-plan"', html)
        self.assertNotIn('class="ps-folder">\n    <th scope="row" class="cl-rowlab" style="padding-left:18px; --ps-in:18px;">', html)   # the folders under the top one gave way
        self.assertIn('add("ps-card-h", (was ? was.textContent + " " : "") + tr.cells[0].querySelector("a").textContent);', html)   # the card's heading: both
        self.assertIn('title="the type’s page">Board</a><a class="ps-plan"', listed)   # as listed: the label, its folder the row above
        self.assertNotIn('<small class="ps-was">', listed)

    def test_by_dependency_a_shipping_type_is_no_assembly(self):
        # Chao 2026-12-17: "the shipping containers are only for transporting, so they should not be in the dependency tree" — a crate's positions
        # are what it carries: the type is not read, and a link of it kept from before is not followed
        from explore.models import ShippingTypeOverride
        api = _api()
        api.get_component_type.side_effect = lambda t: {"data": {"category": "generic", "connectors": {"Slot 1": SIPM} if t == PDS else {}}}
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.get(self.URL)
        self.assertEqual(ProductionList.for_instance("dev").get(part_type_id=PTID).parts, {PDS: {SIPM: 1}})
        ShippingTypeOverride.objects.create(instance="dev", part_type_id=PDS)
        ConsortiumTypeOverride.objects.create(instance="dev", part_type_id=PTID)
        over = self.client.get(f"/hw/dev/status/?c={PTID}&a=dep").content.decode()   # the overview, the link still kept: as listed, and it says so
        self.assertIn('<span class="ps-nodep">No dependency in HWDB for any type</span>', over)
        self.assertLess(over.index(f'data-t="{SIPM}"'), over.index(f'data-t="{PDS}"'))
        api.get_component_type.reset_mock()
        with m1, m2:
            html = self.client.get(self.URL + "?a=dep").content.decode()
        self.assertEqual([c.args[0] for c in api.get_component_type.call_args_list], [SIPM])
        self.assertEqual(ProductionList.for_instance("dev").get(part_type_id=PTID).parts, {})
        self.assertIn('<span class="ps-nodep">No dependency in HWDB for any type</span>', html)

    def test_inherited_needed_by_alone_in_its_cell(self):
        # #266: a row with no needed-by of its own shows the inherited one in its place, with the ↑ — and its float is to that date, and says so
        api = _api(plans={SIPM: {"needed": 10, "completed_by": "2026-03"}, PDS: {"needed": 1, "completed_by": "2026-06"}})
        api.get_component_type.side_effect = lambda t: {"data": {"category": "generic", "connectors": {"SiPM 1": SIPM} if t == PDS else {}}}
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(self.URL).content.decode()
        self.assertIn('<td data-col="need" class="cl-const"><span class="ps-inh" title="Inherited — PDS module’s last completed by">Jun 2026 <span class="ps-it">&uarr;</span></span>'
                      '<span class="ps-dash">—</span></td>\n'
                      '    <td data-col="ineed" class="cl-const" title="PDS module’s last completed by">Jun 2026</td>\n'
                      '    <td data-col="float" class="cl-const ps-num">3 <span class="ps-it" title="To the inherited last needed-by — the row has none of its own">&uarr;</span></td>', html)
        self.assertIn('<td data-col="need" class="cl-const ps-none">—</td>\n    <td data-col="ineed" class="cl-const ps-none">—</td>\n'
                      '    <td data-col="float" class="cl-const ps-num ps-none">—</td>', html)   # the module: nothing to inherit
        # the inherited date's own column, once ticked, takes it out of the cell beside it: the styles go by a class the ticks' script puts on the table
        self.assertIn('.ps-show-ifneed td[data-col=fneed] .ps-inh, .ps-show-ineed td[data-col=need] .ps-inh { display: none; }', html)
        self.assertIn('if (c.dataset.opt) tbl.classList.toggle("ps-show-" + c.dataset.col, c.checked);', html)
        self.assertIn('c.checked = c.dataset.col in off ? !off[c.dataset.col] : !c.dataset.opt;', html)   # off even over a choice stored before the column existed
        # the Timeline (#267): the float's figure with the ↑, and the row's last needed-by line at the inherited date
        self.assertIn('<td class="ps-g ps-flt">3 mo <span class="ps-it" title="To the inherited last needed-by — the row has none of its own">&uarr;</span></td>', html)
        self.assertEqual(html.count('<i class="ps-vl l" style="left:'), 1)
        self.assertIn('|| td.querySelector(".ps-inh")) return;', html)   # the card: such a cell is not the row's own date — the inherited column's row says it

    def test_folder_row(self):
        # #232: a folder draws its name and totals, folds, and costs no HWDB call
        lst = {"rows": [{"folder": True, "label": "Photon <detectors>", "level": 0}, {"type": SIPM, "level": 1}, {"type": PDS, "level": 1}]}
        api = _api(lst=lst)
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(self.URL).content.decode()
        self.assertIn('<tr data-level="0" data-t="f:Photon &lt;detectors&gt;" class="ps-folder">\n    <th scope="row" class="cl-rowlab"><div class="ps-lab"><button type="button" class="ps-tog" aria-expanded="true" title="Fold its rows"></button>'
                      '<span title="Totals of the 2 types under it: needed, spares and the counts summed, the earliest first dates, the latest last dates, the smallest float">Photon &lt;detectors&gt;</span></div></th>\n'
                      '    <td data-col="type" class="cl-const ps-types"></td>\n    <td data-col="needed" class="cl-const ps-num">48,000</td>\n'
                      '    <td data-col="spares" class="cl-const ps-num ps-none">—</td>\n    <td data-col="produced" class="cl-const ps-num ps-none">—</td>\n'
                      '    <td data-col="passed_qc" class="cl-const ps-num ps-none">—</td>\n    <td data-col="at_factory" class="cl-const ps-num ps-none">—</td>\n'
                      '    <td data-col="n" class="cl-const ps-num ps-hwdb" title="3 available">3</td>\n    <td data-col="made" class="cl-const ps-num ps-hwdb">3</td>\n'
                      '    <td data-col="ok" class="cl-const ps-num ps-hwdb">0</td>', html)
        self.assertIn(f'<tr data-level="1" data-t="{SIPM}">', html)
        self.assertEqual(html.count('class="ps-plan"'), 2)   # the two types' pencils; the folder has no plan
        self.assertEqual(ProductionList.for_instance("dev").get(part_type_id=PTID).rows[0],
                         {"type": "", "label": "Photon <detectors>", "level": 0, "plan_of": "", "folder": True})
        self.assertEqual(api.get_component_type_images.call_count, 3)   # the list's type and the two listed types — none for the folder
        with m1, m2:   # the overview, off the caches
            ConsortiumTypeOverride.objects.create(instance="dev", part_type_id=PTID)
            html = self.client.get("/hw/dev/status/").content.decode()
        self.assertIn('data-t="f:Photon &lt;detectors&gt;" class="ps-folder">', html)

    def test_no_list_says_so_and_keeps_the_mark(self):
        ConsortiumTypeOverride.objects.create(instance="prod", part_type_id="D05700200099")
        api = _api(images={PTID: [], "D05700200099": []})
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(self.URL).content.decode()
            self.assertIn("No component list on this type yet — <a href=", html)
            self.assertIn("add the component types</a> it reports.", html)
            self.client.get("/hw/status/D05700200099/")
        self.assertFalse(ProductionList.objects.exists())
        self.assertTrue(ConsortiumTypeOverride.objects.exists())   # Chao: only the type page sets or unsets the mark
        with self.settings(HWDB_WRITE_INSTANCES=["prod"]), m1, m2:
            html = self.client.get(self.URL).content.decode()
        self.assertIn("No component list on this type yet.", html)   # a read-only instance: no link


class PlanPageTest(TestCase):
    URL = f"/hw/dev/plan/{SIPM}/"

    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("p", "p@p.io", "pw"))
        _node(SIPM, instance="dev", component_type_name="SiPM board")

    def test_shows_the_plan_its_history_and_the_form(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(self.URL + "?next=/hw/dev/status/Z00100600001/").content.decode()
        self.assertIn("<h1>Production plan", html)
        self.assertIn('<input type="number" id="pl-needed" name="needed" min="0" step="1" value="48000"', html)
        self.assertIn('<input type="month" id="pl-done" name="completed_by" value="2026-12"', html)
        self.assertIn('<input type="month" id="pl-need" name="needed_by" value="2028-05"', html)
        self.assertIn("&lt;green&gt;**Near completion**&lt;/green&gt;", html)   # the comment, raw in the textarea
        self.assertIn('<input type="hidden" name="next" value="/hw/dev/status/Z00100600001/">', html)
        self.assertIn(f'<span class="mono">Production_plan_{SIPM}.json</span> on the type in HWDB · 2 versions · last set 2026-10-08 by chaoz', html)
        # the history: every version, newest first, with its values and the reason
        self.assertIn('<tr class="cur">\n      <td class="num">2</td>\n      <td style="white-space:nowrap;">2026-10-08 10:00</td>\n      <td>chaoz</td>\n      <td class="num">48000</td>\n      <td>—</td>\n      <td>—</td>\n      <td>2026-12</td>\n      <td>2028-05</td>', html)
        self.assertIn('<td class="num">1</td>\n      <td style="white-space:nowrap;">2026-10-01 09:00</td>\n      <td>hajime3</td>\n      <td class="num">48000</td>\n      <td>—</td>\n      <td>—</td>\n      <td>2026-12</td>\n      <td>2028-01</td>', html)
        self.assertIn('<td class="pl-dim">schedule moved</td>', html)
        self.assertIn('<td class="pl-dim">initial</td>', html)
        self.assertNotIn("banner-warn", html)
        # Chao 2026-12-05: a plan is its coordinators' — one of the type's -coordinator roles opens the forms; another role of the
        # type does not (before: any of the type's roles, as HWDB applies them — dev 2026-10-08, Chao 2026-10-09)
        api.get_component_type.return_value = {"data": {"roles": [{"id": 34, "name": "SiPM_test"}, {"id": 24, "name": "PDS-coordinator"}]}}
        with mock.patch("explore.views._my_roles", return_value=[{"id": 34, "name": "SiPM_test"}]), m1, m2:
            html = self.client.get(self.URL).content.decode()
            self.assertEqual(self.client.post(self.URL, {"needed": "1"}).status_code, 403)
            self.assertEqual(self.client.post(self.URL, {"form": "counts", "produced": "1"}).status_code, 403)   # the typed numbers too
        self.assertIn("The plan is edited by its coordinators: an account with the HWDB role <b>PDS-coordinator</b>. Your account holds <b>SiPM_test</b>.", html)
        self.assertNotIn('<form method="post">', html)
        self.assertIn("<dt>Needed</dt><dd>48000</dd>", html)   # the values and the history stay readable
        api.post_component_type_image.assert_not_called()
        with mock.patch("explore.views._my_roles", return_value=[{"id": 24, "name": "PDS-coordinator"}]), m1, m2:
            html = self.client.get(self.URL).content.decode()
        self.assertIn('<form method="post">', html)
        self.assertNotIn("banner-warn", html)
        api.get_component_type.return_value = {"data": {"roles": [{"id": 34, "name": "SiPM_test"}]}}   # a type no table's role is on yet
        with mock.patch("explore.views._my_roles", return_value=[{"id": 34, "name": "SiPM_test"}]), m1, m2:
            html = self.client.get(self.URL).content.decode()
        self.assertIn("This type lists no coordinator role, so the plan cannot be edited. An HWDB administrator adds one from the production table’s Roles page.", html)
        self.assertNotIn('<form method="post">', html)

    def test_the_batch_key_is_set_with_the_plan(self):
        # #261: "key on the plan page" (Chao 2026-12-11)
        from explore.models import ActivityEvent
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(self.URL).content.decode()
            self.assertIn('<input type="text" id="pl-batch" name="batch_key" value="" maxlength="120"', html)
            self.assertIn(f'data-keys-url="/hw/dev/plan/{SIPM}/batch-keys/"><select id="pl-batch-pick" hidden', html)   # the picker, unseen until the keys are read
            self.assertNotIn("<th>Batch key</th>", html)   # no version names one: no such column in the history
            self.client.post(self.URL, {"needed": "48000", "completed_by": "2026-12", "needed_by": "2028-05",
                                        "comment": PLAN["comment"], "batch_key": " Batch quantity "})
        body = json.loads(api.post_component_type_image.call_args.args[1].getvalue())
        self.assertEqual(body["batch_key"], "Batch quantity")
        self.assertEqual(ProductionPlan.for_instance("dev").get(part_type_id=SIPM).batch_key, "Batch quantity")
        self.assertEqual(ActivityEvent.objects.get(kind="curation").summary, f"Production plan of {SIPM}: batch key — → Batch quantity")
        api = _api(plans={SIPM: {**PLAN, "batch_key": "Batch quantity"}})
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(self.URL).content.decode()
        self.assertIn('name="batch_key" value="Batch quantity"', html)
        self.assertIn("<th>Last needed by</th><th>Batch key</th><th>Comment</th>", html)
        self.assertEqual(html.count("<td>Batch quantity</td>"), 2)   # both versions of the mocked history carry it

    def test_save_posts_a_version_caches_and_logs(self):
        from explore.models import ActivityEvent
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            r = self.client.post(self.URL, {"needed": "50,000", "completed_by": "2027-02", "needed_by": "2028-05",
                                            "comment": "orders placed", "reason": "FBK batch late",
                                            "next": "/hw/dev/status/Z00100600001/"})
            self.assertEqual(r["Location"], "/hw/dev/status/Z00100600001/")
        a = api.post_component_type_image.call_args
        self.assertEqual((a.args[0], a.args[2], a.kwargs["comments"]), (SIPM, f"Production_plan_{SIPM}.json", "FBK batch late"))
        body = json.loads(a.args[1].getvalue())
        self.assertEqual(body, {"needed": 50000, "completed_by": "2027-02", "needed_by": "2028-05", "comment": "orders placed", "batch_key": "",
                                "p6_completed_id": "", "p6_needed_id": "", "first_completed_by": "", "first_needed_by": "",
                                "p6_first_completed_id": "", "p6_first_needed_id": "",
                                "updated_by": body["updated_by"], "updated": timezone.localdate().isoformat()})
        p = ProductionPlan.for_instance("dev").get(part_type_id=SIPM)
        self.assertEqual((p.needed, p.completed_by, p.comment), (50000, "2027-02", "orders placed"))
        ev = ActivityEvent.objects.get(kind="curation")
        self.assertEqual(ev.summary, f"Production plan of {SIPM}: needed 48000 → 50000, completed by 2026-12 → 2027-02, comment — FBK batch late")
        with m1, m2:
            html = self.client.get(self.URL).content.decode()
        self.assertIn("Plan saved — version 3 of", html)

    def test_counts_form_history_and_save(self):
        # #251: the page's second form — spares, produced, passed QC — saves Production_counts_<type>.json and leaves the plan alone
        from explore.models import ActivityEvent
        api = _api(files={"c1": {"spares": 100, "produced": 1200, "passed_qc": 1100}})
        api.get_component_type_images.side_effect(SIPM)["data"].append(
            {"image_id": "c1", "image_name": f"Production_counts_{SIPM}.json", "created": "2026-12-01T09:00:00",
             "comments": "Spares 100 · Produced 1,200 · Passed QC 1,100 — by chaoz"})
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(self.URL).content.decode()
            loads = api.get_image_response.call_count
            self.assertIn('<input type="hidden" name="form" value="counts">', html)
            self.assertIn('<input type="number" id="pc-produced" name="produced" min="0" step="1" value="1200" placeholder="so far">', html)
            self.assertIn('<input type="number" id="pc-factory" name="at_factory" min="0" step="1" value="" placeholder="so far">', html)   # the file predates it
            self.assertIn(f'<span class="mono">Production_counts_{SIPM}.json</span> on the type in HWDB · 1 version</p>', html)
            self.assertIn('<tr class="cur"><td class="num">1</td><td style="white-space:nowrap;">2026-12-01 09:00</td><td>Spares 100 · Produced 1,200 · Passed QC 1,100 — by chaoz</td></tr>', html)
            self.assertEqual(loads, 4)   # the plan, its two history versions, the counts — the counts' history costs none
            r = self.client.post(self.URL, {"form": "counts", "spares": "100", "produced": "1,350", "passed_qc": "", "at_factory": "900",
                                            "next": "/hw/dev/status/Z00100600001/"})
            self.assertEqual(r["Location"], "/hw/dev/status/Z00100600001/")
        a = api.post_component_type_image.call_args
        self.assertEqual((a.args[0], a.args[2]), (SIPM, f"Production_counts_{SIPM}.json"))
        self.assertTrue(a.kwargs["comments"].startswith("Spares 100 · Produced 1,350 · At assembly factory 900 — by "))
        body = json.loads(a.args[1].getvalue())
        self.assertEqual(body, {"spares": 100, "produced": 1350, "passed_qc": None, "at_factory": 900,
                                "updated_by": body["updated_by"], "updated": timezone.localdate().isoformat()})
        c = ProductionCount.for_instance("dev").get(part_type_id=SIPM)
        self.assertEqual((c.spares, c.produced, c.passed_qc, c.at_factory), (100, 1350, None, 900))
        self.assertFalse(ProductionPlan.objects.exists())   # the plan is neither posted nor cached by it
        self.assertEqual(ActivityEvent.objects.get(kind="curation").summary, f"Production counts of {SIPM}: produced 1200 → 1350, passed qc 1100 → —, at assembly factory — → 900")
        with m1, m2:
            html = self.client.get(self.URL).content.decode()
            self.assertIn(f"Counts saved — version 2 of Production_counts_{SIPM}.json.", html)
            # not a number: said, nothing posted
            api.post_component_type_image.reset_mock()
            r = self.client.post(self.URL, {"form": "counts", "spares": "few", "produced": "1.5"})
            self.assertIn("Spares, Produced must be whole numbers.", self.client.get(r["Location"]).content.decode())
            api.post_component_type_image.assert_not_called()
            # a type with neither file: both forms, no history
            html = self.client.get(f"/hw/dev/plan/{PDS}/").content.decode()
            self.assertIn('name="spares" min="0" step="1" value="" placeholder="planned">', html)
            self.assertNotIn("Counts history", html)
        # read-only: the values, no form
        with self.settings(HWDB_WRITE_INSTANCES=["prod"]), m1, m2:
            html = self.client.get(self.URL).content.decode()
        self.assertNotIn('name="form" value="counts"', html)
        self.assertIn("<dt>Produced</dt><dd>1200</dd>", html)

    def test_validation_and_gates(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            r = self.client.post(self.URL, {"needed": "ten", "completed_by": "2027-13-01"})
            html = self.client.get(r["Location"]).content.decode()
            self.assertIn("Needed must be a whole number.", html)
            self.assertIn("Last completed by must be a month (YYYY-MM).", html)
            api.post_component_type_image.assert_not_called()
            # a blank form clears the plan (an empty version, the history keeps the old values)
            r = self.client.post(self.URL, {})
            self.assertEqual(json.loads(api.post_component_type_image.call_args.args[1].getvalue())["needed"], None)
            self.assertIsNone(ProductionPlan.for_instance("dev").get(part_type_id=SIPM).needed)
            # a type without a plan
            html = self.client.get(f"/hw/dev/plan/{PDS}/").content.decode()
            self.assertIn('<form method="post">', html)   # roles unreadable in the mock = no gate; HWDB has the last word
            self.assertIn('name="needed" min="0" step="1" value=""', html)
            self.assertNotIn("History", html.split("</style>")[1])
            self.assertIn(f"Production_plan_{PDS}.json</span> on the type in HWDB</p>", html)   # no versions yet
        # not a write instance: no form, no roles asked
        with self.settings(HWDB_WRITE_INSTANCES=["prod"]), m1, m2:
            html = self.client.get(self.URL).content.decode()
        self.assertNotIn('<form method="post">', html)
        self.assertIn("<dt>Needed</dt>", html)
        self.assertIn("<h2", html)   # History


class ListPageTest(TestCase):
    URL = f"/hw/dev/plan-list/{PTID}/"

    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("l", "l@l.io", "pw"))
        _node(PTID, instance="dev", component_type_name="Test Production Status")
        _node(SIPM, instance="dev", component_type_name="SiPM board")

    def test_shows_and_saves_the_list(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(self.URL).content.decode()
            self.assertIn('<textarea class="pl-rows" name="rows" id="pl-rows" spellcheck="false" hidden placeholder="', html)
            self.assertIn(f">{SIPM}  SiPM boards (6 SiPMs)\n{PDS}</textarea>", html)
            self.assertIn(f"Production_list_{PTID}.json</span> on the type in HWDB · 1 version · last saved 2026-10-08 10:00", html)
            # #211: the row editor's data — the rows with their mirror names, the other tables (for "whose plan"), the endpoints
            self.assertIn('<script id="pl-data" type="application/json">', html)
            data = json.loads(html.split('<script id="pl-data" type="application/json">')[1].split("</script>")[0])
            self.assertEqual(data["rows"][0], {"type": SIPM, "label": "SiPM boards (6 SiPMs)", "level": 0, "plan_of": "", "name": "SiPM board"})
            self.assertEqual((data["tables"], data["search"], data["positions"], data["summary"]),
                             ([], "/hw/dev/search/api/", "/hw/dev/type-positions/X00000000000/", "/hw/dev/hierarchy/summary/"))
            self.assertIn('<button type="button" class="pl-ib pl-mode" id="pl-text">Text</button>', html)
            self.assertIn('data-do="sub" title="Add the types its positions take, under it">+ sub-components</button>', html)
            r = self.client.post(self.URL, {"rows": f"{PDS}  PDS modules\n\n  {SIPM.lower()}@Z00100600003 SiPM boards\n", "reason": "reordered"})
            self.assertEqual(r["Location"], f"/hw/dev/status/{PTID}/")
        a = api.post_component_type_image.call_args
        self.assertEqual((a.args[0], a.args[2], a.kwargs["comments"]), (PTID, f"Production_list_{PTID}.json", "reordered"))
        self.assertEqual(json.loads(a.args[1].getvalue()), {"rows": [{"type": PDS, "label": "PDS modules", "level": 0},
                                                                     {"type": SIPM, "label": "SiPM boards", "level": 1, "plan_of": "Z00100600003"}]})
        self.assertEqual(ProductionList.for_instance("dev").get(part_type_id=PTID).rows[0]["type"], PDS)

    def test_a_table_carries_links(self):
        """Anselmo 2026-12-03: a consortium whose parts are not in HWDB keeps its numbers in spreadsheets — the list
        file carries links beside the rows, typed on the list page and shown above the table, rows or none."""
        sheet, doc = "https://docs.google.com/spreadsheets/d/abc/edit#gid=0", "https://edms.cern.ch/document/1"
        self.assertEqual(production.normalize_links([{"label": " Sheet ", "url": f" {sheet} "}, {"url": "javascript:alert(1)"}, "x",
                                                     {"url": "docs.google.com/x"}, {"label": "x", "url": ""}, {"url": doc}]),
                         [{"label": "Sheet", "url": sheet}, {"label": "", "url": doc}])
        self.assertEqual(production.normalize_links(None), [])
        api = _api(lst={"rows": []})
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(self.URL).content.decode()
            self.assertIn('<span class="pl-links-h">Links above the table</span>', html)
            self.assertIn('<button type="button" class="pl-ib" id="pl-link-add">+ link</button>', html)
            # a line that is no http(s) URL, or a label without one: nothing is saved
            for label, url in (("Sheet", "javascript:alert(1)"), ("Sheet", "")):
                r = self.client.post(self.URL, {"rows": "", "link_label": ["A", label], "link_url": [sheet, url]})
                self.assertEqual(r["Location"], self.URL)
            api.post_component_type_image.assert_not_called()
            r = self.client.post(self.URL, {"rows": "", "link_label": ["CE production numbers", "", ""], "link_url": [sheet, "", doc]})   # the empty line is dropped
            self.assertEqual(r["Location"], f"/hw/dev/status/{PTID}/")
        links = [{"label": "CE production numbers", "url": sheet}, {"label": "", "url": doc}]
        self.assertEqual(json.loads(api.post_component_type_image.call_args.args[1].getvalue()), {"rows": [], "links": links})
        self.assertEqual(ProductionList.for_instance("dev").get(part_type_id=PTID).links, links)
        # the overview, off the cache: the links above a table with no rows — one without a label shows its URL
        ConsortiumTypeOverride.objects.create(instance="dev", part_type_id=PTID)
        want = (f'<p class="ps-link"><a href="{sheet}" target="_blank" rel="noopener">CE production numbers &#x2197;</a>'
                f'<a href="{doc}" target="_blank" rel="noopener">{doc} &#x2197;</a></p>')
        html = self.client.get("/hw/dev/status/").content.decode()
        self.assertIn(want + "\n      <p class=\"ps-empty\">No component list on this type yet", html)
        # the status page reads them off the file, shows them and keeps the cache; the list page fills the form with them
        api = _api(lst={**LIST, "links": links})
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(f"/hw/dev/status/{PTID}/").content.decode()
            self.assertIn(want, html)
            self.assertIn(f'<table class="cl-table cl-gridlines ps-table" data-table="{PTID}">', html)
            self.assertEqual(ProductionList.for_instance("dev").get(part_type_id=PTID).links, links)
            html = self.client.get(self.URL).content.decode()
            self.assertIn(f'<input type="text" name="link_label" value="CE production numbers" maxlength="80"', html)
            self.assertIn(f'<input type="url" name="link_url" value="{doc}" pattern="https?://\\S+"', html)
            # a save with no link lines takes them away: the file has rows alone, as before
            self.client.post(self.URL, {"rows": SIPM})
        self.assertEqual(json.loads(api.post_component_type_image.call_args.args[1].getvalue()), {"rows": [{"type": SIPM, "label": "", "level": 0}]})
        self.assertEqual(ProductionList.for_instance("dev").get(part_type_id=PTID).links, [])

    def test_folders_and_groups(self):
        # #232: a folder line saves as a folder row; the editor gets the folder rows and the groups endpoint
        lst = {"rows": [{"folder": True, "label": "Boards", "level": 0}, {"type": SIPM, "level": 1}]}
        api = _api(lst=lst)
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(self.URL).content.decode()
            data = json.loads(html.split('<script id="pl-data" type="application/json">')[1].split("</script>")[0])
            self.assertEqual(data["rows"][0], {"type": "", "label": "Boards", "level": 0, "plan_of": "", "folder": True, "name": ""})
            self.assertEqual(data["groups"], "/hw/dev/plan-list/groups/")
            self.assertIn(f">[Boards]\n  {SIPM}</textarea>", html)
            self.assertIn('id="pl-folder" title="Add a folder — a name to group rows under, with their totals">+ folder</button>', html)
            self.client.post(self.URL, {"rows": f"[Cathode]\n  [Frames]\n    {SIPM}\n"})
            # 2026-11-20, twister: the overview read the saved rows off the cache and failed on a folder's missing "type"
            self.assertEqual(ProductionList.for_instance("dev").get(part_type_id=PTID).rows[0],
                             {"type": "", "label": "Cathode", "level": 0, "plan_of": "", "folder": True})
            ConsortiumTypeOverride.objects.create(instance="dev", part_type_id=PTID)
            self.assertIn('data-t="f:Cathode/Frames" class="ps-folder">', self.client.get("/hw/dev/status/").content.decode())
            ProductionList.for_instance("dev").filter(part_type_id=PTID).update(rows=[{"folder": True, "label": "Old", "level": 0}, {"type": SIPM, "level": 1}])   # a row cached before the fix
            self.assertIn('data-t="f:Old" class="ps-folder">', self.client.get("/hw/dev/status/").content.decode())
        self.assertEqual(json.loads(api.post_component_type_image.call_args.args[1].getvalue()),
                         {"rows": [{"folder": True, "label": "Cathode", "level": 0}, {"folder": True, "label": "Frames", "level": 1},
                                   {"type": SIPM, "label": "", "level": 2}]})

    def test_groups_endpoint(self):
        # #232: the mirror's systems and subsystems by name, and one's types — a system's by subsystem
        from explore.models import HierarchyNode as H
        kw = {"instance": "dev", "system_id": 80, "system_name": "FD-VD HVS"}
        sys_ = H.objects.create(level=H.LEVEL_SYSTEM, name="FD-VD HVS", **kw)
        subs = [H.objects.create(level=H.LEVEL_SUBSYSTEM, parent=sys_, subsystem_id=i, subsystem_name=n, name=n, **kw)
                for i, n in ((1, "Cathode plane"), (2, "Field cage"), (3, "Nothing yet"))]
        for sub, tid, n in ((subs[0], "D08000100002", "Frame"), (subs[0], "D08000100001", "Mesh"), (subs[1], "D08000200001", "Profile")):
            H.objects.create(level=H.LEVEL_TYPE, parent=sub, subsystem_id=sub.subsystem_id, subsystem_name=sub.name, name=n, part_type_id=tid, **kw)
        H.objects.create(level=H.LEVEL_SYSTEM, name="FD-VD HVS", instance="prod", system_id=80, system_name="FD-VD HVS")   # another instance: not listed
        url, search = "/hw/dev/plan-list/groups/", "/hw/dev/search/api/"
        self.assertNotIn("groups", self.client.get(search, {"q": "hvs"}).json())   # the instant search box asks for none
        self.assertEqual(self.client.get(search, {"q": "hvs", "groups": 1}).json()["groups"],
                         [{"node": sys_.pk, "name": "FD-VD HVS", "sub": "system D.080"}])
        self.assertEqual(self.client.get(search, {"q": "cathode", "groups": 1}).json()["groups"],
                         [{"node": subs[0].pk, "name": "Cathode plane", "sub": "subsystem of FD-VD HVS · D.080.001"}])
        self.assertEqual(self.client.get(url, {"node": subs[0].pk}).json(),
                         {"name": "Cathode plane", "subsystems": [],
                          "types": [{"id": "D08000100001", "name": "Mesh"}, {"id": "D08000100002", "name": "Frame"}]})
        tree = self.client.get(url, {"node": sys_.pk}).json()
        self.assertEqual((tree["name"], tree["types"], [(s["name"], len(s["types"])) for s in tree["subsystems"]]),
                         ("FD-VD HVS", [], [("Cathode plane", 2), ("Field cage", 1), ("Nothing yet", 0)]))
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.get(url, {"node": "x"}).status_code, 404)
        self.assertEqual(self.client.get(url, {"node": H.objects.get(part_type_id="D08000100001").pk}).status_code, 404)   # a type is no group

    def test_editor_lists_the_other_tables(self):
        # #211: a row may show another table's plan of its type — the editor is told which tables list each type
        production.cache_list("dev", "Z00100600003", [{"type": SIPM, "label": "", "level": 0, "plan_of": ""}])
        _node("Z00100600003", instance="dev", component_type_name="FDVD CE")
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(self.URL).content.decode()
        data = json.loads(html.split('<script id="pl-data" type="application/json">')[1].split("</script>")[0])
        self.assertEqual(data["tables"], [{"id": "Z00100600003", "name": "FDVD CE", "types": [SIPM]}])

    def test_bad_line_and_gates(self):
        api = _api()
        m1, m2 = _mocked(api)
        with m1, m2:
            r = self.client.post(self.URL, {"rows": f"{SIPM}\nSiPM boards without an id"})
            html = self.client.get(r["Location"]).content.decode()
            self.assertIn("Each line starts with a type id (a letter and 11 digits): SiPM boards without an id", html)
            api.post_component_type_image.assert_not_called()
            api.get_component_type.return_value = {"data": {"roles": []}}   # a role-less consortium type: nobody may write
            with mock.patch("explore.views._my_roles", return_value=[{"id": 9, "name": "builder"}]):
                html = self.client.get(self.URL).content.decode()
                self.assertEqual(self.client.post(self.URL, {"rows": SIPM}).status_code, 403)
            self.assertIn("This type lists no coordinator role, so the list cannot be edited. An HWDB administrator adds one from the production table’s Roles page.", html)
            self.assertNotIn('<form method="post">', html)
            self.assertIn(f'<tr><td class="mono">{SIPM}</td><td>SiPM boards (6 SiPMs)</td><td class="">SiPM board</td><td class="mono"></td></tr>', html)
            self.assertIn(f'<tr><td class="mono">{PDS}</td><td>—</td><td class="pl-dim">not in the mirror</td><td class="mono"></td></tr>', html)

    def test_saving_a_list_does_not_mark_the_type(self):
        # Chao 2026-10-08: the consortium mark (type page) shows the list link, not the other way round
        other = "D05700200099"
        _node(other, component_type_name="Other consortium")
        api = _api(images={other: [{"image_id": "l1", "image_name": f"Production_list_{other}.json", "created": "2026-10-08T11:00:00"}]})
        m1, m2 = _mocked(api)
        with m1, m2:
            r = self.client.post(f"/hw/plan-list/{other}/", {"rows": SIPM})
            html = self.client.get(r["Location"]).content.decode()   # the status page
        self.assertIn("Component list saved — 1 types.", html)
        self.assertIn("is not a consortium type — set it in the Category dropdown", html)
        self.assertFalse(ConsortiumTypeOverride.objects.exists())


class RolesPageTest(TestCase):
    """Chao 2026-12-04: a consortium's coordinator role onto the table's own
    type and every type its component list names — administrators."""
    URL = f"/hw/dev/status/{PTID}/roles/"
    OTHER = "Z00100600009"   # a row that shows another table's plan

    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("r", "r@r.io", "pw"))
        _node(PTID, instance="dev", component_type_name="FD2-VD PDS")
        _node(SIPM, instance="dev", component_type_name="SiPM board")
        ConsortiumTypeOverride.objects.create(instance="dev", part_type_id=PTID)

    def _api(self, admin=True):
        api = _api(lst={"rows": [{"folder": True, "label": "Boards"}, {"type": SIPM, "level": 1}, {"type": PDS, "level": 1},
                                 {"type": SIPM, "level": 1}, {"type": self.OTHER, "plan_of": "Z00100600003", "level": 1}]})
        api.whoami.return_value = {"data": {"administrator": admin, "username": "chaoz"}}
        api.get_roles.return_value = {"data": [{"id": 24, "name": "PDS-coordinator"}, {"id": 13, "name": "SiPM_test"}, {"id": 22, "name": "APA-coordinator"}]}
        self.records = {
            PTID: {"id": 2242, "part_type_id": PTID, "full_name": "Z.Sandbox.x.FD2-VD PDS", "comments": "virtual", "roles": [], "manufacturers": [{"id": 7, "name": "BNL"}],
                   "connectors": {"Slot": SIPM}, "properties": {"specifications": [{"datasheet": {"A": 1}}]}},
            SIPM: {"part_type_id": SIPM, "full_name": "D.PDS.x.SiPM board", "comments": None, "roles": [{"id": 13, "name": "SiPM_test"}],
                   "manufacturers": [{"id": 7, "name": "BNL"}, {"id": 27, "name": "HPK"}], "properties": {"specifications": []}},
            PDS: {"part_type_id": PDS, "full_name": "Z.PDS.x.PDS module", "roles": [{"id": 24, "name": "PDS-coordinator"}], "manufacturers": []}}

        def get(tid):
            if tid not in self.records:
                raise requests.HTTPError("404 no such type")
            return {"data": self.records[tid]}

        def patch(tid, payload):
            if tid == SIPM and self.refuse:
                return {"status": "ERROR", "data": "Not authorized"}
            if self.deaf:
                return {"status": "OK"}   # HWDB says OK and changes nothing
            self.records[tid]["roles"] = [{"id": i, "name": {24: "PDS-coordinator", 13: "SiPM_test"}[i]} for i in payload["roles"]]
            return {"status": "OK"}
        self.refuse = self.deaf = False
        api.get_component_type.side_effect = get
        api.patch_component_type.side_effect = patch
        return api

    def test_the_link_is_the_administrators(self):
        production.cache_list("dev", PTID, production.normalize_list(LIST))
        for admin in (False, True):
            self.client.session.flush()
            self.client.force_login(get_user_model().objects.get(username="r"))
            api = self._api(admin)
            m1, m2 = _mocked(api)
            with m1, m2, mock.patch("explore.views._is_architect", return_value=False):
                overview = self.client.get("/hw/dev/status/").content.decode()
                status = self.client.get(f"/hw/dev/status/{PTID}/").content.decode()
                page = self.client.get(self.URL)
            link = f'<a class="hc-cons-open" href="{self.URL}" title="Give a role to every type of this table — administrators">Roles</a>'
            button = f'<a class="es-btn quiet" style="text-decoration:none;" href="{self.URL}" title="Give a role to every type of this table — administrators">Roles</a>'
            if admin:
                self.assertIn(link, overview)
                self.assertIn(button, status)
                self.assertEqual(page.status_code, 200)
            else:
                self.assertNotIn(">Roles</a>", overview)
                self.assertNotIn(">Roles</a>", status)
                self.assertEqual(page.status_code, 403)
                with m1, m2:
                    self.assertEqual(self.client.post(self.URL, {"role": "24"}).status_code, 403)
                api.patch_component_type.assert_not_called()

    def test_shows_who_lacks_the_role_and_adds_it(self):
        api = self._api()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(self.URL).content.decode()
            self.assertIn('<option value="22">APA-coordinator</option><option value="24">PDS-coordinator</option>\n', html)   # the coordinator roles, until the tick is cleared
            self.assertIn('<input type="checkbox" name="coord" value="1" autocomplete="off" onchange="this.form.submit()" checked> coordinator roles only', html)
            self.assertNotIn("SiPM_test</option>", html)
            self.assertNotIn('pr-add"', self.client.get(self.URL + "?role=13").content.decode())   # a role the select does not offer is not picked
            html = self.client.get(self.URL + "?role=13&coord=0").content.decode()
            self.assertIn('<option value="24">PDS-coordinator</option><option value="13" selected>SiPM_test</option>', html)
            self.assertIn('onchange="this.form.submit()"> coordinator roles only', html)
            self.assertIn('<input type="hidden" name="coord" value="0">\n    <button type="submit" name="action" value="add"', html)   # the tick's state goes with a save
            html = self.client.get(self.URL + "?role=24&coord=0&coord=1").content.decode()   # ticked again: the hidden 0, then the box's 1
            self.assertNotIn("SiPM_test</option>", html)
            html = self.client.get(self.URL).content.decode()
            self.assertIn("FD2-VD PDS</a> <span class=\"pr-dim\">· the table’s own type</span>", html)   # the table's own type first
            self.assertEqual(html.count(f'<td class="mono">{SIPM}</td>'), 1)   # a type listed twice, once
            self.assertIn(f'<td class="mono"><a href="https://dbweb2.fnal.gov:8443/cdbdev/edit/ctype/2242" target="_blank" rel="noopener" title="This type in HWDB">{PTID} &#x2197;</a></td>', html)   # the type's page in HWDB, by the record's number
            self.assertIn(f'Left out — rows that show another table’s plan: <span class="mono">{self.OTHER}</span>', html)
            self.assertNotIn('<form method="post"', html)   # no role picked: nothing to add
            self.assertEqual(self.client.post(self.URL, {}).status_code, 302)
            api.patch_component_type.assert_not_called()
            html = self.client.get(self.URL + "?role=24").content.decode()
            self.assertIn('<option value="24" selected>PDS-coordinator</option>', html)
            self.assertIn(f'<td>SiPM_test</td>\n      <td><button type="submit" form="pr-form" name="only" value="{SIPM}" class="es-btn primary pr-add" '
                          'title="Add PDS-coordinator to this type alone">Add</button></td>', html)
            self.assertIn('<form method="post" id="pr-form" class="pr-bar"', html)
            self.assertIn('<td>PDS-coordinator</td>\n      <td><span class="pr-dim">has it</span></td>', html)
            self.assertNotIn("Remove", html)   # adding only: HWDB's API does not take a role off a type
            self.assertIn('<button type="submit" name="action" value="add" class="es-btn primary">Add PDS-coordinator to 2 types</button>', html)
            r = self.client.post(self.URL, {"role": "24"})
            self.assertEqual(r["Location"], self.URL + "?role=24")
            sent = {c.args[0]: c.args[1] for c in api.patch_component_type.call_args_list}
            self.assertEqual(sorted(sent), sorted([PTID, SIPM]))   # not the one that has it, not the other table's
            # the type as it is, the role added: the roles and manufacturers kept, the connectors left out,
            # and the Item Specs template — sent, HWDB stores a spec version for a PATCH that changed no spec
            self.assertEqual(sent[SIPM], {"comments": None, "manufacturers": [7, 27], "name": "D.PDS.x.SiPM board", "part_type_id": SIPM,
                                          "roles": [13, 24]})
            self.assertEqual(sent[PTID], {"comments": "virtual", "manufacturers": [7], "name": "Z.Sandbox.x.FD2-VD PDS", "part_type_id": PTID,
                                          "roles": [24]})
            html = self.client.get(r["Location"]).content.decode()
            self.assertIn("PDS-coordinator added to 2 types.", html)
            self.assertIn('<td>PDS-coordinator, SiPM_test</td>\n      <td><span class="pr-dim">has it</span></td>', html)
            self.assertIn('class="es-btn primary" disabled>Add PDS-coordinator to 0 types</button>', html)
            ev = ActivityEvent.objects.get()
            self.assertEqual((ev.actor, ev.part_type_id, ev.summary),
                             ("r", PTID, f"Role PDS-coordinator added to 2 of the types of production table {PTID}: {PTID}, {SIPM}"))
            api.patch_component_type.reset_mock()
            html = self.client.get(self.client.post(self.URL, {"role": "24"})["Location"]).content.decode()
            api.patch_component_type.assert_not_called()   # a second run writes nothing
            self.assertIn("Every type has PDS-coordinator already.", html)

    def test_a_rows_own_add_writes_that_type_alone(self):
        # Chao 2026-12-08: "the 'to add' text can be a button that only add for one row"
        api = self._api()
        m1, m2 = _mocked(api)
        with m1, m2:
            r = self.client.post(self.URL, {"role": "24", "only": SIPM})
            self.assertEqual(r["Location"], self.URL + "?role=24")
            self.assertEqual([c.args[0] for c in api.patch_component_type.call_args_list], [SIPM])
            html = self.client.get(r["Location"]).content.decode()
            self.assertIn(f"PDS-coordinator added to {SIPM}.", html)
            self.assertEqual(html.count('class="es-btn primary pr-add"'), 1)   # the table's own type still lacks it
            self.assertIn('class="es-btn primary">Add PDS-coordinator to 1 type</button>', html)
            self.assertEqual(ActivityEvent.objects.get().summary,
                             f"Role PDS-coordinator added to 1 of the types of production table {PTID}: {SIPM}")
            api.patch_component_type.reset_mock()
            html = self.client.get(self.client.post(self.URL, {"role": "24", "only": SIPM})["Location"]).content.decode()
            self.assertIn(f"{SIPM} has PDS-coordinator already.", html)
            html = self.client.get(self.client.post(self.URL, {"role": "24", "only": self.OTHER})["Location"]).content.decode()
            self.assertIn(f"{self.OTHER} is not one of this table’s types.", html)   # another table's, or anything typed into the form
            api.patch_component_type.assert_not_called()

    def test_a_refusal_and_a_type_not_read_are_said(self):
        api = self._api()
        self.refuse = True
        del self.records[PDS]
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(self.URL + "?role=24").content.decode()
            self.assertIn('<td class="pr-bad" colspan="2">not read — ', html)
            self.assertIn("Add PDS-coordinator to 2 types", html)
            html = self.client.get(self.client.post(self.URL, {"role": "24"})["Location"]).content.decode()
            self.assertIn("PDS-coordinator added to 1 type.", html)
            self.assertIn(f"Not changed, 2: {SIPM} — Not authorized; {PDS} — ", html)
            self.assertEqual(self.records[SIPM]["roles"], [{"id": 13, "name": "SiPM_test"}])
            # HWDB's OK is not taken at its word (Chao on dev 2026-12-04: an OK that changed nothing): the type is read again
            self.refuse, self.deaf = False, True
            ActivityEvent.objects.all().delete()
            html = self.client.get(self.client.post(self.URL, {"role": "22"})["Location"]).content.decode()
            self.assertIn(f"{SIPM} — HWDB answered OK but did not add the role (role ids sent: 13, 22)", html)
            self.assertNotIn("APA-coordinator added", html)
            self.assertFalse(ActivityEvent.objects.exists())


class DetectorPagesTest(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("d", "d@d.io", "pw"))

    def test_detector_pages_link_each_other(self):
        html = self.client.get("/hw/dev/hierarchy/").content.decode()
        self.assertIn('<a class="eh-nav-item active" href="/hw/dev/hierarchy/">Hierarchy</a>', html)   # Anselmo 2026-11-13: Production is a top-level menu, the chart stands alone
        self.assertIn('<a class="eh-nav-item" href="/hw/dev/status/">Production</a>', html)
        self.assertNotIn("hc-tab", html)
        self.assertNotIn(">Browse</a>", html)
        self.assertIn('<a href="/hw/dev/browse/">Browse</a>', self.client.get("/hw/dev/").content.decode())   # Browse moved onto the Overview page
        html2 = self.client.get("/hw/dev/schedule/").content.decode()
        self.assertIn('<a class="eh-nav-item active" href="/hw/dev/status/">Production</a>', html2)
        self.assertIn('<a class="hc-tab" aria-selected="false" href="/hw/dev/status/">Production status</a>', html2)
        self.assertNotIn("Hierarchy chart", html2)
        self.assertNotIn("hc-cons", html)
        r = self.client.get("/hw/dev/hierarchy/?tab=status")   # the old tab link
        self.assertEqual(r["Location"], "/hw/dev/status/")

    def test_overview_draws_the_cached_tables(self):
        _node(PTID, instance="dev", system_id=1, system_name="Sandbox", subsystem_id=6,
              subsystem_name="x", component_type_name="Test Production Status",
              full_name="Z.Sandbox.x.Test Production Status")
        _node(SIPM, instance="dev", component_type_name="SiPM board")
        ConsortiumTypeOverride.objects.create(instance="dev", part_type_id=PTID)
        html = self.client.get("/hw/dev/status/").content.decode()
        self.assertIn('<a class="hc-tab" aria-selected="true" href="/hw/dev/status/">Production status</a>', html)
        self.assertIn(f'<h2>Test Production Status <a class="mono" href="{navigation.leaf_path_for("dev", PTID)}" title="the table’s type page">{PTID}</a>', html)   # Chao 2026-12-03: the type id links the type's page
        self.assertNotIn("hc-index", html)   # and the index table above the pills is gone
        self.assertIn(f'Not read yet — <a href="/hw/dev/status/{PTID}/">open its status page</a>', html)
        production.cache_list("dev", PTID, production.normalize_list(LIST))
        production.cache_plan("dev", SIPM, production.normalize_plan(PLAN))
        html = self.client.get("/hw/dev/status/").content.decode()
        self.assertNotIn("Not read yet", html)
        self.assertIn('<a class="hc-pill" role="tab" href="?c=Z00100600001" data-c="Z00100600001" data-d="other" aria-selected="true">Test Production Status</a>', html)
        self.assertIn('<div class="hc-cons" data-c="Z00100600001">', html)
        self.assertIn('title="the type’s page">SiPM boards (6 SiPMs)</a><a class="ps-plan"', html)   # the cached table, no HWDB call
        self.assertIn('<td data-col="needed" class="cl-const ps-num">48,000</td>', html)
        self.assertIn(f'<a class="ps-plan" href="/hw/dev/plan/{PDS}/?for={PTID}" title="No plan on this type yet — set one">&#9998;</a>', html)   # Chao 2026-11-04: a ✎ on a row without a plan, here too
        self.assertIn(f'</a>\n      \n      <span class="hc-links" data-c="{PTID}">\n        <a class="hc-cons-open" href="/hw/dev/status/{PTID}/resources/"', html)   # the table's links: on the pills' line, after the pills (Chao 2026-12-18)
        self.assertIn(f'<h2>Test Production Status <a class="mono"', html)
        self.assertNotIn('hc-cons-open', html.split("<h2>")[1].split("</h2>")[0])   # none left on the heading line, where they wrapped under the view's options
        self.assertIn(f'<a class="hc-cons-open" href="/hw/dev/plan-list/{PTID}/?next=/hw/dev/status/%3Fc%3D{PTID}" title="The rows of this table — the component types, nested">&#9998; Edit table</a>\n'
                      f'        <span class="hc-read">read ', html)   # when it was read, before Refresh
        self.assertIn(f'</span><a class="hc-cons-open" href="/hw/dev/status/{PTID}/" title="Read it from HWDB now">Refresh from HWDB &rarr;</a></span>\n    </div>', html)   # Chao 2026-12-03: Refresh for everyone, beside Edit table
        self.assertIn(f'<a class="hc-cons-open" href="/hw/dev/status/{PTID}/resources/" title="Each component type’s checklists, procedures and executive summaries, built from the component list">Resources</a>', html)   # Chao 2026-11-06
        self.assertIn('localStorage.setItem("hcCons", id)', html)
        production.cache_list("dev", PTID, [])
        html = self.client.get("/hw/dev/status/").content.decode()
        self.assertIn(f'No component list on this type yet — <a href="/hw/dev/plan-list/{PTID}/">add the component types</a>', html)

    def test_a_table_exports_as_csv_and_xlsx(self):
        # Chao 2026-12-03: Export above the table — the whole table as a file, off the caches
        import io
        import openpyxl
        _node(PTID, instance="dev", component_type_name="Test: Production/Status")
        _node(SIPM, instance="dev", component_type_name="SiPM board")
        ConsortiumTypeOverride.objects.create(instance="dev", part_type_id=PTID)
        self.assertEqual(self.client.get(f"/hw/dev/status/{PTID}/export.csv").status_code, 404)   # never read: no table
        production.cache_list("dev", PTID, production.normalize_list(
            {"rows": [{"folder": True, "label": "Boards"}, {"type": SIPM, "label": "SiPM boards (6 SiPMs)", "level": 1}, {"type": PDS, "level": 1}]}))
        production.cache_plan("dev", SIPM, production.normalize_plan({**PLAN, "comment": "- waits on the vendor"}))
        production.cache_typed("dev", SIPM, production.normalize_typed({"spares": 1200, "produced": 30}))
        HwdbComponentEvent.objects.create(instance="dev", part_type_id=SIPM, part_id=SIPM + "-00001", status="Available")
        html = self.client.get("/hw/dev/status/").content.decode()
        self.assertIn(f'Resources</a>\n        <span class="hc-cons-open">Export <a href="/hw/dev/status/{PTID}/export.csv" title="The whole table as a CSV file — every row and column">.csv</a> '
                      f'<a href="/hw/dev/status/{PTID}/export.xlsx" title="The whole table as an Excel file — every row and column">.xlsx</a></span>', html)   # on the heading's line; one Export, a link per format (Chao 2026-12-15)
        r = self.client.get(f"/hw/dev/status/{PTID}/export.csv")
        self.assertEqual(r["Content-Disposition"],
                         f'attachment; filename="Production_status_Test_Production_Status_{timezone.localdate():%Y-%m-%d}.csv"')
        lines = r.content.decode("utf-8-sig").splitlines()
        self.assertTrue(r.content.startswith(b"\xef\xbb\xbf"))   # Excel reads it as UTF-8
        self.assertEqual(lines[0], ",".join(production.EXPORT_COLUMNS))
        self.assertEqual(lines[1], "Boards,0,,48000,1200,30,,,1,1,0,,,,,Dec 2026,May 2028,,,17,")   # a folder: its totals
        self.assertEqual(lines[2], "SiPM boards (6 SiPMs),1," + SIPM + ",48000,1200,30,,,1,1,0,,,,,Dec 2026,May 2028,,,17,'- waits on the vendor")   # numbers plain, no formula
        self.assertEqual(lines[3], PDS + ",1," + PDS + ",,,,,,0,0,0,,,,,,,,,,")
        r = self.client.get(f"/hw/dev/status/{PTID}/export.xlsx")
        self.assertEqual(r["Content-Type"], "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        ws = openpyxl.load_workbook(io.BytesIO(r.content)).active
        self.assertEqual(ws.title, "Test  Production Status")
        got = [list(row) for row in ws.iter_rows(values_only=True)]
        self.assertEqual(got[0], production.EXPORT_COLUMNS)
        self.assertEqual(got[2][:6], ["SiPM boards (6 SiPMs)", 1, SIPM, 48000, 1200, 30])
        self.assertEqual((ws["U3"].value, ws["U3"].data_type), ("- waits on the vendor", "s"))   # the last column, after #266's inherited pair
        self.assertEqual((ws["A3"].alignment.indent, ws.freeze_panes, ws["A1"].font.bold), (1, "B2", True))
        self.assertEqual(self.client.get(f"/hw/dev/status/{PTID}/export.pdf").status_code, 404)
        a, b = _mocked(_api(lst={"rows": [{"type": SIPM}]}))
        with a, b:
            html = self.client.get(f"/hw/dev/status/{PTID}/").content.decode()
        self.assertIn(f'<a class="es-btn quiet" style="text-decoration:none;" href="/hw/dev/status/{PTID}/export.csv"', html)   # the table's own page: buttons, as its neighbours are
        production.cache_list("dev", PTID, [])
        self.assertNotIn("export.csv", self.client.get("/hw/dev/status/").content.decode())   # no rows: nothing to export

    def test_overview_hd_vd_sub_tabs(self):
        # Chao 2026-10-22: trackers grouped by detector off their hierarchy path, sub-tabs only when they span more than one
        for f, want in (("Z.Sandbox.Test Production Status.FDHD CE", "HD"), ("D.FD-VD PDS.x.VD PDS tracker", "VD"),
                        ("D.FD2-VD Top CRP.x.y", "VD"), ("D.FD1-HD TPC_Elec. and FD2-VD Bottom_Elec..FEMB.z", ""),
                        ("Z.Sandbox.Test Production Status.Test Production Status", ""), ("D.HVD.x", ""), ("", "")):
            self.assertEqual(production.detector_of(f), want, f)
        _node(PTID, instance="dev", component_type_name="FDHD PDS", full_name="Z.Sandbox.Test Production Status.FDHD PDS")
        ConsortiumTypeOverride.objects.create(instance="dev", part_type_id=PTID)
        html = self.client.get("/hw/dev/status/").content.decode()
        self.assertNotIn('<div class="hc-sub"', html)   # one detector: no sub-tabs
        self.assertIn(f'data-c="{PTID}" data-d="HD"', html)
        _node("Z00100600003", instance="dev", component_type_name="FDVD CE", full_name="Z.Sandbox.Test Production Status.FDVD CE")
        ConsortiumTypeOverride.objects.create(instance="dev", part_type_id="Z00100600003")
        _node("Z00100600004", instance="dev", component_type_name="Common", full_name="Z.Sandbox.Test Production Status.Common")
        ConsortiumTypeOverride.objects.create(instance="dev", part_type_id="Z00100600004")
        html = self.client.get("/hw/dev/status/").content.decode()
        self.assertIn('<div class="hc-sub" role="tablist"><a role="tab" href="?d=HD" data-d="HD" aria-selected="true">HD</a>'
                      '<a role="tab" href="?d=VD" data-d="VD" aria-selected="false">VD</a>'
                      '<a role="tab" href="?d=other" data-d="other" aria-selected="false">Other</a></div>', html)
        self.assertIn('href="?c=Z00100600003" data-c="Z00100600003" data-d="VD"', html)
        self.assertIn('href="?c=Z00100600004" data-c="Z00100600004" data-d="other"', html)
        self.assertIn('history.replaceState(null, "", location.pathname + "?" + p.toString())', html)
        self.assertIn('localStorage.setItem("hcDet", d)', html)

    def test_prod_overview_is_empty_for_now(self):
        html = self.client.get("/hw/status/").content.decode()
        self.assertIn("No consortium type yet", html)
        self.assertNotIn("hc-pill", html.split('<div class="hc-tabs">')[1])
        self.assertNotIn("<h1>", html)   # Chao 2026-12-15: the tab names the page, no headline under it


class ProcedureChecklistTest(TestCase):
    """#213 round 2 (Hajime): a checklist flagged Procedure is a static page about the type — listed apart, nothing to submit."""
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("p", "p@p.io", "pw"))
        _node(PTID, instance="dev", component_type_name="FDVD CRP")

    def test_flag_listing_editor_and_pages(self):
        self.assertTrue(checklistforms.normalize({"name": "x", "procedure": True, "sections": []}, "x")["procedure"])
        self.assertFalse(checklistforms.normalize({"name": "x", "sections": []}, "x")["procedure"])
        proc = {"name": "Assembly", "procedure": True, "sections": [{"title": "Steps", "fields": [{"type": "static", "label": "", "note": "Torque **5 Nm**"}]}]}
        api = _api(images={PTID: [
            {"image_id": "pr", "image_name": f"Checklist_{PTID}_Assembly.json", "created": "2026-10-08T00:00:00",
             "comments": "Consortium checklist schema (Explorer editor) [procedure]"},
            {"image_id": "c", "image_name": f"Checklist_{PTID}_QC.json", "created": "2026-10-08T00:00:00",
             "comments": "Consortium checklist schema (Explorer editor)"}]}, files={"pr": proc, "c": {"name": "QC", "test_type_name": "T", "sections": []}})
        self.assertEqual([(r["name"], r["procedure"]) for r in checklistforms.available(api, PTID)], [("Assembly", True), ("QC", False)])
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(f"/hw/dev/checklist-config/{PTID}/").content.decode()
            self.assertIn('<input type="checkbox" id="f-proc"> information only', html)
            # saving marks the HWDB comment so listings know without loading the schema
            self.client.post(f"/hw/dev/checklist-config/{PTID}/", {"cl_name": "Assembly", "config_json": json.dumps(proc)})
            self.assertEqual(api.post_component_type_image.call_args.kwargs["comments"], "Consortium checklist schema (Explorer editor) [procedure]")
            # the chooser URL renders it as a page with no item, like an organizer
            r = self.client.get(f"/hw/dev/checklist/{PTID}/Assembly/")
            self.assertTemplateUsed(r, "explore/checklist_organizer.html")
            html = r.content.decode()
            self.assertIn("<title>Assembly · Procedure · ", html)
            self.assertIn("Torque <strong>5 Nm</strong>", html)
            self.assertNotIn("Submit to HWDB", html)
            # an item's form URL for it goes to that page
            r = self.client.get(f"/hw/dev/part/{PTID}-00001/checklist/Assembly/")
            self.assertEqual((r.status_code, r["Location"]), (302, f"/hw/dev/checklist/{PTID}/Assembly/"))


class ResourcesPageTest(TestCase):
    """#213 (round 2, Hajime's table 1): the list as a tree table of each type's checklists, procedures, executive summaries and items; the Markdown export; the hand-off to the editor as a draft."""
    URL = f"/hw/dev/status/{PTID}/resources/"
    LIST3 = {"rows": [{"type": SIPM, "label": "SiPM boards", "level": 0}, {"type": PDS, "level": 1},
                      {"type": SIPM, "label": "Deep", "level": 2}, {"type": PDS, "label": "Deeper", "level": 3}]}
    OWN = [{"image_id": "l1", "image_name": f"Production_list_{PTID}.json", "created": "2026-10-08T10:00:00"}]

    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("o", "o@o.io", "pw"))
        _node(PTID, instance="dev", component_type_name="FDVD CRP")
        _node(SIPM, instance="dev", component_type_name="SiPM board")
        _node(PDS, instance="dev", component_type_name="PDS module")
        for i in range(2):
            HwdbComponentEvent.objects.create(instance="dev", part_type_id=SIPM, part_id=f"{SIPM}-0000{i}", status="available")

    def _api(self, lst=LIST3, own=None):
        return _api(lst=lst, plans={}, images={
            **({PTID: own} if own is not None else {}),
            SIPM: [{"image_id": "c1", "image_name": f"Checklist_{SIPM}_QC.json", "created": "2026-10-01T00:00:00"},
                   {"image_id": "c4", "image_name": f"Checklist_{SIPM}_Burn-in.json", "created": "2026-10-01T00:00:00"},
                   {"image_id": "c5", "image_name": f"Checklist_{SIPM}_Assembly.json", "created": "2026-10-01T00:00:00", "comments": "[procedure]"},
                   {"image_id": "c2", "image_name": f"Checklist_{SIPM}_Old.json", "created": "2026-10-01T00:00:00", "comments": "[retired]"},
                   {"image_id": "e1", "image_name": f"ES_{SIPM}_20261001.json", "created": "2026-10-01T00:00:00"}],
            PDS: [{"image_id": "c3", "image_name": f"Checklist_{PDS}_Receiving.json", "created": "2026-10-01T00:00:00"}]})

    def test_rows_and_markdown(self):
        rows = production.resources_rows(production.normalize_list(self.LIST3), {PDS: "PDS module"},
                                         {SIPM: {"checklists": ["QC", "Burn-in"], "procedures": ["Assembly"], "es": True}},
                                         {SIPM: {"n": 2, "by_status": []}})
        self.assertEqual([(r["label"], r["level"], r["has_children"], r["n"], r["es"]) for r in rows],
                         [("SiPM boards", 0, True, 2, True), ("PDS module", 1, True, 0, False), ("Deep", 2, True, 2, True), ("Deeper", 3, False, 0, False)])

    def test_page_renders_the_tree_table(self):
        api = self._api()
        m1, m2 = _mocked(api)
        with m1, m2:
            r = self.client.get(self.URL)
            html = r.content.decode()
        self.assertEqual(r.status_code, 200)
        self.assertTemplateUsed(r, "explore/production_resources.html")
        self.assertIn("<h1>Resources <span", html)
        self.assertNotIn("Copy Markdown", html)   # read-only since Chao 2026-11-10: no export, no organizer hand-off
        self.assertNotIn("Edit as organizer checklist", html)
        self.assertNotIn("Edit Organizer", html)
        # a tree: rows at their level, the parents fold, the status table's script
        self.assertIn(f'<tr data-level="0" data-t="{SIPM}">', html)
        self.assertIn(f'<tr data-level="1" data-t="{PDS}">\n      <th scope="row" class="cl-rowlab" style="padding-left:18px;"><button type="button" class="ps-tog" aria-expanded="true" title="Fold its rows"></button><span class="rs-arrow" aria-hidden="true">&#8627;</span><a href="/hw/dev/?node={PDS}" title="the type’s page">PDS module</a></th>', html)
        self.assertIn('data-fold="close" title="Collapse all"', html)
        self.assertIn("window.psTree", html)
        # the columns: checklists to the chooser, procedures apart, ES only with a config, the live count to the items page
        self.assertIn(f'<a href="/hw/dev/checklist/{SIPM}/Burn-in/" title="Pick the item to fill this checklist on">Burn-in</a><a href="/hw/dev/checklist/{SIPM}/QC/" title="Pick the item to fill this checklist on">QC</a></td>', html)   # the listing's order: by name
        self.assertNotIn("Old", html.split("<tbody>")[1])   # retired: left out
        self.assertIn("<th>QA/QC checklists</th><th>Procedures</th><th>Installation checklists</th><th>Shipping checklists</th><th>Items / Exec summaries</th>", html)   # #231: no table saved — the template's columns after the page's own
        self.assertIn(f'<td class="cl-const rs-list"><a href="/hw/dev/checklist/{SIPM}/Assembly/">Assembly</a></td>', html)
        self.assertNotIn(f'<a href="/hw/dev/checklist/{SIPM}/Assembly/" title="Pick', html)   # not among the QA/QC checklists
        self.assertNotIn(f"/hw/dev/exec-summary/{SIPM}/", html)   # one Items / Exec summaries column: the Items page carries each item's summary (Chao 2026-11-10)
        self.assertIn(f'<a href="/hw/dev/items/{SIPM}/?from={PTID}" title="The type’s items — each one’s checklists, executive summary and linked parts">2 items</a>', html)   # ?from: the Items page's way back here
        self.assertIn(f'<a href="/hw/dev/items/{PDS}/?from={PTID}" title="The type’s items — each one’s checklists, executive summary and linked parts">0 items</a>', html)
        self.assertNotIn("Submit to HWDB", html)
        self.assertEqual(api.get_component_type_images.call_count, 3)   # the type's own listing, one per distinct listed type
        self.assertEqual(api.get_image_response.call_count, 1)   # the list; none of the listed types' checklists

    def test_folder_row(self):
        # #232: a folder is a folding heading row — no type page, no checklists, no listing read for it
        lst = {"rows": [{"folder": True, "label": "Boards", "level": 0}, {"type": SIPM, "level": 1}]}
        api = self._api(lst=lst)
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(self.URL).content.decode()
        self.assertIn('<tr data-level="0" data-t="f:Boards" class="ps-folder">\n      <th scope="row" class="cl-rowlab"><button type="button" class="ps-tog" aria-expanded="true" title="Fold its rows"></button>Boards</th>\n'
                      '      <td class="cl-const" colspan="6"></td>', html)
        self.assertIn(f'<tr data-level="1" data-t="{SIPM}">', html)
        self.assertEqual(api.get_component_type_images.call_count, 2)   # the list's type and the one listed type

    def test_bookmark_lists_the_page_on_the_profile(self):
        """Hajime 2026-11-20: ☆ Bookmark on the Resources page — a bookmark row with no checklist name, listed among My checklists on the profile and not cached for offline."""
        from explore.models import ChecklistBookmark
        from explore.tests.test_profile import _api as profile_api
        from explore.tests.test_profile import _mocked as profile_mocked
        m1, m2 = _mocked(self._api())
        with m1, m2:
            html = self.client.get(self.URL).content.decode()
            self.assertIn('<input type="hidden" name="resources" value="1">', html)
            self.assertIn("&#9734; Bookmark", html)
            self.client.post("/hw/dev/checklist-bookmark/", {"part_type_id": PTID, "resources": "1"})
            self.assertEqual(ChecklistBookmark.objects.get(instance="dev", username="o", part_type_id=PTID).name, "")
            self.assertIn("&#9733; Bookmarked", self.client.get(self.URL).content.decode())
        m1, m2 = profile_mocked(profile_api())
        with m1, m2:
            html = self.client.get("/hw/dev/profile/").content.decode()
        self.assertIn(f'<a class="pf-watch-name" href="{self.URL}">Resources · FDVD CRP</a>', html)
        self.assertNotIn("window.clWarm(", html)   # a live page: nothing to cache
        self.client.post("/hw/dev/checklist-bookmark/", {"part_type_id": PTID, "resources": "1"})
        self.assertFalse(ChecklistBookmark.objects.exists())

    def test_no_list_and_read_only(self):
        api = self._api(lst={"rows": []})
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(self.URL).content.decode()
            self.assertIn("No component list on this type yet — <a href=", html)


class TypEsPageTest(TestCase):
    """#213: the type's executive summaries — every item linking its own, nothing else (Chao 2026-11-10: kept apart from the Items page)."""
    URL = f"/hw/dev/exec-summary/{SIPM}/"

    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("e2", "e2@e.io", "pw"))
        _node(SIPM, instance="dev", component_type_name="SiPM board")
        for i in range(3):
            HwdbComponentEvent.objects.create(instance="dev", part_type_id=SIPM, part_id=f"{SIPM}-0000{i}", serial_number=f"S{i}", status="available")

    def test_lists_the_items(self):
        api = _api(plans={})
        m1, m2 = _mocked(api)
        with m1, m2:
            r = self.client.get(self.URL)
            html = r.content.decode()
        self.assertEqual(r.status_code, 200)
        self.assertTemplateUsed(r, "explore/type_es.html")
        self.assertIn("<h1>Executive summaries <span", html)
        self.assertIn("no ES config on this type", html)
        self.assertIn(f'<td class="mono"><a href="/hw/dev/part/{SIPM}-00000/exec-summary/" onclick="event.stopPropagation()">{SIPM}-00000</a></td>', html)
        self.assertEqual(html.count('class="ship-row"'), 3)
        self.assertNotIn("checklist/", html)   # the Items page has the checklists, not this one
        api = _api(plans={}, images={SIPM: [{"image_id": "e1", "image_name": f"ES_{SIPM}_20261001.json", "created": "2026-10-01T00:00:00"}]})
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(self.URL).content.decode()
        self.assertNotIn("no ES config on this type", html)
        self.assertEqual(api.get_image_response.call_count, 0)   # nothing loaded: one listing, the mirror for the rest


class ItemsPageTest(TestCase):
    """#213 (round 2, Hajime's table 2): the type's items, each with every checklist of the type linking its own form, ticked where the mirror has a record; the ES column only with a config; its linked parts."""
    URL = f"/hw/dev/items/{SIPM}/"
    CL = [{"image_id": "c1", "image_name": f"Checklist_{SIPM}_QC.json", "created": "2026-10-01T00:00:00"},
          {"image_id": "c5", "image_name": f"Checklist_{SIPM}_Assembly.json", "created": "2026-10-01T00:00:00", "comments": "[procedure]"}]
    FILES = {"c1": {"name": "QC", "test_type_name": "QC test", "sections": []}, "c5": {"name": "Assembly", "procedure": True, "sections": []}}

    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("e", "e@e.io", "pw"))
        _node(SIPM, instance="dev", component_type_name="SiPM board")
        for i in range(3):
            HwdbComponentEvent.objects.create(instance="dev", part_type_id=SIPM, part_id=f"{SIPM}-0000{i}", serial_number=f"S{i}", status="available")
        HwdbTestEvent.objects.create(instance="dev", part_type_id=SIPM, part_id=f"{SIPM}-00000", test_type_name="QC test", created=timezone.make_aware(timezone.datetime(2026, 10, 3, 9, 0)))
        HwdbTestEvent.objects.create(instance="dev", part_type_id=SIPM, part_id=f"{SIPM}-00000", test_type_name="Other", created=timezone.now())

    def test_lists_the_items(self):
        api = _api(plans={}, images={SIPM: self.CL}, files=self.FILES)
        api.get_images.side_effect = lambda pid: {"data": [{"image_name": f"ExecutiveSummary_{SIPM}-00000_20261003_091500.pdf"},
                                                           {"image_name": f"ExecutiveSummary_{SIPM}-00000_20260901_080000.pdf"},
                                                           {"image_name": "photo.jpg"}] if pid == f"{SIPM}-00000" else []}
        m1, m2 = _mocked(api)
        with m1, m2:
            r = self.client.get(self.URL)
            html = r.content.decode()
        self.assertEqual(r.status_code, 200)
        self.assertTemplateUsed(r, "explore/type_items.html")
        self.assertIn("<h1>Items <span", html)
        self.assertIn("no ES config on this type", html)
        self.assertIn(f'<td class="cl-const rs-list"><a href="/hw/dev/checklist/{SIPM}/Assembly/">Assembly</a></td>', html)   # the type's procedures, per row
        self.assertIn(f'<th scope="row" class="cl-rowlab"><a href="/hw/dev/part/{SIPM}-00000/" class="mono" title="The item’s page">{SIPM}-00000</a></th>', html)
        self.assertIn('<td class="cl-const mono">S2</td>', html)
        self.assertEqual(html.count('<th scope="row" class="cl-rowlab">'), 3)
        self.assertIn('class="cl-table cl-gridlines ps-table rs-table"', html)   # the Resources and Linked-parts tables' style (Chao)
        # each checklist of the type links THIS item's form; a tick and date where the mirror holds a record
        self.assertIn(f'<a href="/hw/dev/part/{SIPM}-00000/checklist/QC/" title="Recorded 2026-10-03 — open to see or update it">QC<span class="rs-when">&#10003; 2026-10-03</span></a>', html)
        self.assertIn(f'<a href="/hw/dev/part/{SIPM}-00001/checklist/QC/" class="rs-open" title="No record yet — open to fill it">QC</a>', html)
        self.assertNotIn("checklist/Assembly/\" class=\"rs-open", html)   # a procedure is not per item
        self.assertIn(f'<td class="cl-const"><a href="/hw/dev/part/{SIPM}-00000/parts/" title="The item’s linked sub-components, one level at a time">Trace parts</a></td>', html)
        # every item has a summary page, config or not (Chao 2026-11-10); posted ones carry the newest PDF's date
        self.assertIn(f'<td class="cl-const"><a href="/hw/dev/part/{SIPM}-00000/exec-summary/" title="Summary posted 2026-10-03 — open to see or regenerate it">View summary<span class="rs-when">&#10003; 2026-10-03</span></a></td>', html)
        self.assertIn(f'<td class="cl-const"><a href="/hw/dev/part/{SIPM}-00001/exec-summary/" class="rs-open" title="No summary posted yet — open to generate it">View summary</a></td>', html)
        self.assertEqual(api.get_images.call_count, 3)   # one attachments listing per item on the page
        self.assertEqual(api.get_image_response.call_count, 1)   # the QC schema, for its test type; the mirror for the rest
        api = _api(plans={}, images={SIPM: self.CL + [{"image_id": "e1", "image_name": f"ES_{SIPM}_20261001.json", "created": "2026-10-01T00:00:00"}]}, files=self.FILES)
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(self.URL).content.decode()
        self.assertNotIn("no ES config on this type", html)
        self.assertIn(f'<a href="/hw/dev/part/{SIPM}-00001/exec-summary/" class="rs-open" title="No summary posted yet — open to generate it">View summary</a>', html)
        self.assertNotIn("· Resources</a>", html)   # no origin: no way-back crumb

    def test_way_back_to_the_resources_table(self):
        # ?from=<consortium type> (the Resources table's Items links) adds a crumb back to it and travels on to Linked parts
        _node(PTID, instance="dev", component_type_name="FDVD CRP")
        api = _api(plans={}, images={SIPM: self.CL}, files=self.FILES)
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(f"{self.URL}?from={PTID}").content.decode()
            self.assertIn(f'<a href="/hw/dev/status/{PTID}/resources/" title="The Resources table you came from">FDVD CRP · Resources</a>', html)
            self.assertIn(f'<a href="/hw/dev/part/{SIPM}-00000/parts/?from={PTID}" title="The item’s linked sub-components, one level at a time">Trace parts</a>', html)
            html = self.client.get(f"{self.URL}?from=bogus").content.decode()   # malformed: ignored
            self.assertNotIn("· Resources</a>", html)


class PartTreePageTest(TestCase):
    """#213 (round 2, Hajime's table 3): one item's linked parts with the items page's columns, one level at a time."""
    ROOT = f"{SIPM}-00001"
    URL = f"/hw/dev/part/{SIPM}-00001/parts/"

    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("t", "t@t.io", "pw"))
        _node(SIPM, instance="dev", component_type_name="SiPM board")
        _node(PDS, instance="dev", component_type_name="PDS module")
        HwdbTestEvent.objects.create(instance="dev", part_type_id=PDS, part_id=f"{PDS}-00007", test_type_name="Recv", created=timezone.make_aware(timezone.datetime(2026, 9, 4, 9, 0)))

    def _api(self):
        api = _api(plans={}, images={
            SIPM: [{"image_id": "c1", "image_name": f"Checklist_{SIPM}_QC.json", "created": "2026-10-01T00:00:00"},
                   {"image_id": "e1", "image_name": f"ES_{SIPM}_20261001.json", "created": "2026-10-01T00:00:00"}],
            PDS: [{"image_id": "c3", "image_name": f"Checklist_{PDS}_Receiving.json", "created": "2026-10-01T00:00:00"},
                  {"image_id": "c5", "image_name": f"Checklist_{PDS}_Assembly.json", "created": "2026-10-01T00:00:00", "comments": "[procedure]"}]},
            files={"c1": {"name": "QC", "test_type_name": "QC test", "sections": []}, "c3": {"name": "Receiving", "test_type_name": "Recv", "sections": []},
                   "c5": {"name": "Assembly", "procedure": True, "sections": []}})
        api.get_component.return_value = {"data": {"component_type": {"name": "SiPM board"}, "serial_number": "S1"}}
        tree = {self.ROOT: [{"part_id": f"{PDS}-00007", "type_name": "PDS module", "functional_position": "Slot A"},
                            {"part_id": f"{PDS}-00008", "type_name": "PDS module", "functional_position": "Slot B", "operation": "unmount"}],
                f"{PDS}-00007": [{"part_id": f"{SIPM}-00002", "type_name": "SiPM board", "functional_position": "Sensor"}]}
        api.get_subcomponents.side_effect = lambda pid: {"data": tree.get(pid, [])}
        return api

    def test_page_and_one_more_level(self):
        api = self._api()
        m1, m2 = _mocked(api)
        with m1, m2:
            r = self.client.get(self.URL)
            html = r.content.decode()
        self.assertEqual(r.status_code, 200)
        self.assertTemplateUsed(r, "explore/part_tree.html")
        self.assertIn("<h1>Linked parts <span", html)
        self.assertIn("SiPM board · SN S1 · linked in HWDB, one level per ▸", html)
        # the item itself, then its direct sub-components (the unmounted one left out), each with its type's resources
        self.assertIn(f'<tr data-path="{self.ROOT}" data-level="0" data-pid="{self.ROOT}">', html)
        self.assertIn(f'<a href="/hw/dev/part/{self.ROOT}/checklist/QC/" class="rs-open" title="No record yet — open to fill it">QC</a>', html)
        self.assertIn(f'<td class="cl-const"><a href="/hw/dev/part/{self.ROOT}/exec-summary/" class="rs-open" title="No summary posted yet — open to generate it">View summary</a></td>', html)
        self.assertIn(f'<tr data-via="part" data-path="{self.ROOT},{PDS}-00007" data-level="1" data-pid="{PDS}-00007">\n  <th scope="row" class="cl-rowlab" style="padding-left:18px;"><button type="button" class="ps-tog" aria-expanded="false" data-load="1" title="Its sub-components"></button><span class="rs-arrow" aria-hidden="true">&#8627;</span><a href="/hw/dev/part/{PDS}-00007/" title="The item’s page">PDS module</a><span class="rs-pos">Slot A</span></th>', html)
        self.assertIn(f'<a href="/hw/dev/part/{PDS}-00007/checklist/Receiving/" title="Recorded 2026-09-04 — open to see or update it">Receiving<span class="rs-when">&#10003; 2026-09-04</span></a>', html)
        self.assertIn(f'<a href="/hw/dev/checklist/{PDS}/Assembly/">Assembly</a>', html)   # the type's procedure
        self.assertNotIn(f"{PDS}-00008", html)
        self.assertNotIn(f"{SIPM}-00002", html)   # the grandchild waits for its ▸
        self.assertEqual(api.get_subcomponents.call_count, 1)   # one level
        self.assertNotIn("· Resources</a>", html)
        self.assertIn(f'<a href="/hw/dev/items/{SIPM}/">Items</a>', html)
        # arriving from a Resources table: its crumb, and the Items crumb keeps the way back
        _node(PTID, instance="dev", component_type_name="FDVD CRP")
        with m1, m2:
            html = self.client.get(f"{self.URL}?from={PTID}").content.decode()
        self.assertIn(f'<a href="/hw/dev/status/{PTID}/resources/" title="The Resources table you came from">FDVD CRP · Resources</a>', html)
        self.assertIn(f'<a href="/hw/dev/items/{SIPM}/?from={PTID}">Items</a>', html)
        # the ▸ fetches the next level alone
        with m1, m2:
            r = self.client.get(f"{self.URL}?node={PDS}-00007&level=2")
            frag = r.content.decode()
        self.assertTemplateUsed(r, "explore/_part_tree_rows.html")
        self.assertNotIn("<html", frag)
        self.assertIn(f'<tr data-via="part" data-path="{PDS}-00007,{SIPM}-00002" data-level="2" data-pid="{SIPM}-00002">', frag)   # no branch sent: the node alone
        self.assertIn('style="padding-left:36px;"', frag)
        self.assertIn(f'<a href="/hw/dev/part/{SIPM}-00002/checklist/QC/" class="rs-open"', frag)
        with m1, m2:
            self.assertEqual(self.client.get(f"{self.URL}?node={SIPM}-00002&level=3").content.decode().strip(), "")   # a leaf: no rows
        self.assertEqual(api.get_container.call_count, 2)   # the page's own item, for each of the two page loads; a row reached as a part has the row above for its container

    # #254: a row opens to all its item is linked to — through a cable to its other ENDs, and up to the item it is inside
    CAB = "D08100400009"
    C1, C2, C3 = f"{CAB}-00001", f"{CAB}-00002", f"{CAB}-00003"
    FAR, BOX = f"{PDS}-00009", f"{PDS}-00050"

    def _cabled(self):
        _node(self.CAB, instance="dev", component_type_name="FC cable", category="cable")
        api = self._api()
        subs = {self.ROOT: [{"part_id": f"{PDS}-00007", "type_name": "PDS module", "functional_position": "Slot A"},
                            {"part_id": f"{self.C1}.Near:1", "type_name": "FC cable", "functional_position": "Port 1"}],
                # a cable's own rows are its connections: the device, its position, the cable's END : connector
                self.C1: [{"part_id": f"{self.ROOT}.Port 1", "type_name": "SiPM board", "cable_connector": "Near:1"},
                          {"part_id": f"{self.FAR}.Socket", "type_name": "PDS module", "cable_connector": "Far:1"}],
                self.FAR: [{"part_id": f"{self.C1}.Far:1", "type_name": "FC cable", "functional_position": "Socket"},
                           {"part_id": f"{self.C2}.Near:1", "type_name": "FC cable", "functional_position": "Socket 2"},
                           {"part_id": f"{SIPM}-00003", "type_name": "SiPM board", "functional_position": "Sensor"}],
                self.C2: [{"part_id": f"{self.FAR}.Socket 2", "type_name": "PDS module", "cable_connector": "Near:1"},
                          {"part_id": f"{self.ROOT}.Port 2", "type_name": "SiPM board", "cable_connector": "Far:1"}],
                self.C3: []}
        inside = {self.ROOT: (self.BOX, "Bay 3"), self.FAR: (f"{PDS}-00060", ""), self.BOX: (f"{PDS}-00070", "Rack"),
                  self.C2: (self.FAR, "")}   # the older row shape: a cable's "container" is one of its connections
        api.get_subcomponents.side_effect = lambda pid: {"data": subs.get(pid, [])}
        api.get_container.side_effect = lambda pid: {"data": [{"container": {"part_id": inside[pid][0], "component_type": {"name": "PDS module"}},
                                                               "functional_position": inside[pid][1], "created": "2026-11-01"}] if pid in inside else []}
        return api

    def _open(self, api, node, path, via, level=2):
        m1, m2 = _mocked(api)
        with m1, m2:
            return self.client.get(f"{self.URL}?node={node}&level={level}&path={','.join(path)}&via={via}").content.decode()

    def test_a_row_opens_up_to_its_container_and_through_a_cable(self):
        api = self._cabled()
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(self.URL).content.decode()
        # the item it is inside comes first; a part; a cable at one of its positions, with the cable's END
        up, part, cable = (html.index(f'data-pid="{p}"') for p in (self.BOX, f"{PDS}-00007", self.C1))
        self.assertLess(up, part)
        self.assertLess(part, cable)
        self.assertIn(f'<tr data-via="up" data-path="{self.ROOT},{self.BOX}" data-level="1" data-pid="{self.BOX}">', html)
        self.assertIn('title="What it is linked to"></button><span class="rs-arrow" aria-hidden="true">&#8593;</span>', html)
        self.assertIn('<span class="rs-pos">holds it at Bay 3</span>', html)
        self.assertIn(f'<tr data-via="part" data-path="{self.ROOT},{PDS}-00007" data-level="1" data-pid="{PDS}-00007">', html)
        self.assertIn(f'<tr data-via="mount" data-path="{self.ROOT},{self.C1}" data-level="1" data-pid="{self.C1}">', html)
        self.assertIn('title="Its other ends"></button>', html)
        self.assertIn('<span class="rs-pos">Port 1 · Near:1</span>', html)
        self.assertEqual((api.get_subcomponents.call_count, api.get_container.call_count), (1, 1))
        # the cable: the device at its other END; the one the branch came from is left out
        frag = self._open(api, self.C1, [self.ROOT, self.C1], "mount")
        self.assertIn(f'<tr data-via="end" data-path="{self.ROOT},{self.C1},{self.FAR}" data-level="2" data-pid="{self.FAR}">', frag)
        self.assertIn('aria-hidden="true">&#8596;</span>', frag)
        self.assertIn('<span class="rs-pos">Far:1 → Socket</span>', frag)
        self.assertEqual(frag.count("<tr"), 1)
        self.assertNotIn("rs-note", frag)
        # that device: the item it is inside, its other cable and its part — not the cable the branch came by
        frag = self._open(api, self.FAR, [self.ROOT, self.C1, self.FAR], "end", 3)
        self.assertEqual([p for p in (f"{PDS}-00060", self.C2, f"{SIPM}-00003", self.C1) if f'data-pid="{p}"' in frag], [f"{PDS}-00060", self.C2, f"{SIPM}-00003"])
        self.assertIn('<span class="rs-pos">holds it</span>', frag)
        # its other cable leads back to the page's item, which cannot be opened again; the cable's "container" is a connection, no parent
        frag = self._open(api, self.C2, [self.ROOT, self.C1, self.FAR, self.C2], "mount", 4)
        self.assertEqual(frag.count("<tr"), 1)
        self.assertIn(f'data-level="4" data-pid="{self.ROOT}">', frag)
        self.assertIn('<span class="ps-tog ps-tog-none"></span><span class="rs-arrow" aria-hidden="true">&#8596;</span>', frag)
        self.assertIn('<span class="rs-pos">Far:1 → Port 2 · already above</span>', frag)
        self.assertNotIn("data-load", frag)
        # up again from the item it is inside: that one's own container, and its parts without the one below
        frag = self._open(api, self.BOX, [self.ROOT, self.BOX], "up")
        self.assertIn(f'<tr data-via="up" data-path="{self.ROOT},{self.BOX},{PDS}-00070" data-level="2" data-pid="{PDS}-00070">', frag)
        self.assertIn("holds it at Rack", frag)

    def test_a_cable_that_leads_no_further_says_so(self):
        api = self._cabled()
        calls = api.get_container.call_count
        frag = self._open(api, self.C3, [self.ROOT, self.C3], "part")   # a free cable, in a bundle
        self.assertIn('<tr class="rs-note" data-level="2">', frag)
        self.assertIn("Not connected", frag)
        self.assertEqual(api.get_container.call_count, calls)   # reached as a part: no read of its container
        api.get_subcomponents.side_effect = lambda pid: {"data": [{"part_id": f"{self.ROOT}.Port 1", "type_name": "SiPM board", "cable_connector": "Near:1"}]}
        frag = self._open(api, self.C1, [self.ROOT, self.C1], "mount")
        self.assertIn("No other end connected", frag)
        self.assertEqual(frag.count("<tr"), 1)
        # an item that is no cable and holds nothing: no rows, no line
        api.get_subcomponents.side_effect = lambda pid: {"data": []}
        self.assertEqual(self._open(api, f"{SIPM}-00002", [self.ROOT, f"{PDS}-00007", f"{SIPM}-00002"], "part", 3).strip(), "")
        # the page of a cable itself: its connections, each to follow
        api = self._cabled()
        api.get_component.return_value = {"data": {"component_type": {"name": "FC cable"}}}
        m1, m2 = _mocked(api)
        with m1, m2:
            html = self.client.get(f"/hw/dev/part/{self.C1}/parts/").content.decode()
        self.assertIn(f'<tr data-via="end" data-path="{self.C1},{self.ROOT}" data-level="1" data-pid="{self.ROOT}">', html)
        self.assertIn(f'<tr data-via="end" data-path="{self.C1},{self.FAR}" data-level="1" data-pid="{self.FAR}">', html)
        self.assertNotIn("Nothing linked to this item", html)


class TypePageTest(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("t", "t@t.io", "pw"))
        self.node = _node(SIPM, tests_synced_at=timezone.now(), n_tests=1)
        HwdbTestEvent.objects.create(part_type_id=SIPM, part_id="", test_type_name="t", created=timezone.now())
        HwdbComponentEvent.objects.create(part_type_id=SIPM, part_id="P1", created=timezone.now())
        self.url = navigation.leaf_path_for("prod", SIPM)

    def test_organizer_and_es_links(self):
        # #213: a type's Manage row links its executive-summaries page; a consortium type's Status line its generated organizer
        html = self.client.get(self.url).content.decode()
        self.assertIn(f'<dt>Items in HWDB</dt><dd><a href="/hw/items/{SIPM}/" title="The items — each one’s checklists, executive summary and linked parts">2</a><span class="sep">·</span><a href="', html)   # the count opens the Items page (Chao 2026-11-10)
        self.assertNotIn("Exec summaries", html)
        self.assertNotIn("/resources/", html)
        ConsortiumTypeOverride.objects.create(instance="prod", part_type_id=SIPM)
        html = self.client.get(self.url).content.decode()
        self.assertIn(f'<a href="/hw/status/{SIPM}/resources/" title="Each component type’s checklists, procedures and executive summaries, built on each visit from the component list">Resources</a></dd>', html)
        self.assertNotIn("/hw/items/", html)   # a consortium type's items are its tables, not parts

    def test_plan_line_and_dashboard_feed(self):
        html = self.client.get(self.url).content.decode()
        self.assertNotIn("data-plan-url", html)
        self.assertNotIn('class="chart-plan-use"', html)   # no HWDB plan: the browser-stored plan as before, no box
        self.assertIn(f'<tr><td colspan="5" class="pl-none">no plan</td><td><a href="/hw/plan/{SIPM}/?next=', html)   # no plan yet: anyone on a write instance may set one
        self.assertIn('>Set plan</a></td></tr>', html)
        production.cache_plan("prod", SIPM, production.normalize_plan(PLAN))
        html = self.client.get(self.url).content.decode()
        self.assertIn('data-plan-total="48000" data-plan-done="2026-12" data-plan-need="2028-05" '
                      f'data-plan-url="/hw/plan/{SIPM}/"', html)
        self.assertIn('<input type="checkbox" class="chart-plan-use" checked> production plan</label>', html)   # Hajime: a default, not a lock
        self.assertEqual(html.count('data-plan-total="48000"'), 2)   # Chao 2026-10-22: the tests chart too
        self.assertEqual(html.count('class="chart-plan-use"'), 2)
        self.assertIn("untick “production plan” to set your own", html)
        self.assertIn("from the production plan", html)
        # Chao 2026-10-27: the Plan row is a small table — needed, the first batch's two dates, the last batch's, the link
        self.assertIn('<dt>Plan</dt><dd class="span"><table class="pl-mini">\n          <thead><tr><th>Needed</th><th>First completed</th><th>First needed</th><th>Last completed</th><th>Last needed</th><th></th></tr></thead>', html)
        self.assertIn(f'<tr><td>48000</td><td>—</td><td>—</td><td>2026-12</td><td>2028-05</td><td><a href="/hw/plan/{SIPM}/?next=', html)
        self.assertIn('title="The plan and its history — last set 2026-10-08 by chaoz">Edit</a></td></tr>', html)   # anyone on a write instance; the plan page applies the roles
        production.cache_plan("prod", SIPM, {**production.normalize_plan(PLAN), "first_completed_by": "2026-03", "first_needed_by": "2026-09"})
        self.assertIn('<tr><td>48000</td><td>2026-03</td><td>2026-09</td><td>2026-12</td><td>2028-05</td>', self.client.get(self.url).content.decode())
        production.cache_plan("prod", SIPM, None)
        html = self.client.get(self.url).content.decode()
        self.assertIn(f'<tr><td colspan="5" class="pl-none">no plan</td><td><a href="/hw/plan/{SIPM}/?next=', html)
        self.assertIn('>Set plan</a></td></tr>', html)
        self.assertNotIn("data-plan-url", html)
        with self.settings(HWDB_WRITE_INSTANCES=["dev"]):
            html = self.client.get(self.url).content.decode()
            self.assertNotIn("<dt>Plan</dt>", html)   # read-only instance, no plan: no line
            production.cache_plan("prod", SIPM, production.normalize_plan(PLAN))
            self.assertIn('by chaoz">History</a></td></tr>', self.client.get(self.url).content.decode())


class ConsortiumTypeTest(TestCase):
    """#199 round 3 (Chao): the Detector list comes from the consortium-type
    mark — curation.yaml's ``consortium_types`` plus overrides set from the
    type page or automatically by saving a component list (#200)."""

    OTHER = "D05700200099"

    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("c", "c@c.io", "pw"))
        self.node = _node(self.OTHER, component_type_name="Other consortium")
        self.leaf_url = navigation.leaf_path_for("prod", self.OTHER)

    def test_union_of_yaml_and_overrides(self):
        from explore import curation
        self.assertEqual(curation.consortium_types("dev"), [])   # the yaml lists none (Chao: the dev test type must be unsettable)
        self.assertEqual(curation.consortium_types("prod"), [])
        ConsortiumTypeOverride.objects.create(instance="prod", part_type_id=self.OTHER)
        ConsortiumTypeOverride.objects.create(instance="dev", part_type_id=PTID)
        self.assertEqual(curation.consortium_types("dev"), [PTID])
        self.assertEqual(curation.consortium_types("prod"), [self.OTHER])
        with mock.patch.object(curation, "_block", return_value={"consortium_types": [PTID, "d05700200099"]}):
            self.assertEqual(curation.consortium_types("dev"), [PTID, "D05700200099"])   # yaml first, no duplicate
        html = self.client.get("/hw/status/").content.decode()
        self.assertIn('<h2>Other consortium <a class="mono" href="', html)
        self.assertIn('title="the table’s type page">D05700200099</a>', html)
        self.assertIn("Not read yet — <a href=", html)   # nothing cached for it: said under its heading

    def test_type_page_class_dropdown(self):
        from explore.models import ActivityEvent, ShippingTypeOverride
        url = f"/hw/type-class/{self.OTHER}/"
        with mock.patch("explore.views._is_architect", return_value=True):
            html = self.client.get(self.leaf_url).content.decode()
            self.assertIn('<select name="class" title=', html)
            self.assertIn('<option value="none" selected>no classification</option>', html)
            self.assertNotIn("<dt>Status</dt>", html)
            resp = self.client.post(url, {"next": self.leaf_url, "class": "consortium"})
            self.assertEqual(resp["Location"], self.leaf_url)
            self.assertTrue(ConsortiumTypeOverride.objects.filter(instance="prod", part_type_id=self.OTHER).exists())
            html = self.client.get(self.leaf_url).content.decode()
            self.assertIn('<option value="consortium" selected>consortium type</option>', html)
            self.assertIn('<dt>Status</dt><dd class="span"><a href="/hw/status/D05700200099/"', html)   # its own line
            self.assertIn('<a href="/hw/plan-list/D05700200099/?next=', html)                         # … with the list
            # Chao 2026-10-08: a consortium type holds no items — no sync buttons, counts, item links, charts, plan
            self.assertNotIn('data-mode="incremental"', html)   # the sync buttons (the script that binds them stays)
            self.assertNotIn("<dt>Items in HWDB</dt>", html)
            self.assertNotIn("<dt>Plan</dt>", html)
            self.assertNotIn("ES config", html)
            self.assertNotIn("New item", html)
            self.assertIn("Edit checklists", html)
            self.assertNotIn("table organizer", html)   # #231: the table of links is the Resources page's, edited from there
            self.assertIn('id="cl-names-dd"', html)   # the organizer checklists still open from here
            self.client.post(url, {"next": self.leaf_url, "class": "shipping"})   # switching clears the other mark
            self.assertFalse(ConsortiumTypeOverride.objects.exists())
            self.assertTrue(ShippingTypeOverride.objects.filter(instance="prod", part_type_id=self.OTHER).exists())
            self.client.post(url, {"next": self.leaf_url, "class": "none"})
            self.assertFalse(ShippingTypeOverride.objects.exists())
            self.assertEqual(self.client.post(url, {"next": self.leaf_url, "class": "x"}).status_code, 400)
            # yaml-curated: the dropdown is disabled, a POST is refused
            from explore import curation
            with mock.patch.object(curation, "_block", return_value={"consortium_types": [PTID]}):
                r = self.client.post(f"/hw/dev/type-class/{PTID}/", {"next": self.leaf_url, "class": "none"})
            html = self.client.get(r["Location"]).content.decode()   # (the patched block would hide the curated tree)
            self.assertIn("is curated in curation.yaml", html)
        self.assertEqual(ActivityEvent.objects.filter(kind="curation").count(), 4)   # +cons, −cons +ship, −ship
        with mock.patch("explore.views._is_architect", return_value=False):
            ConsortiumTypeOverride.objects.create(instance="prod", part_type_id=self.OTHER)
            html = self.client.get(self.leaf_url).content.decode()
            self.assertNotIn('<select name="class"', html)
            self.assertIn("<span class=\"sep\">·</span> consortium type</dd>", html)
            self.assertIn("<dt>Status</dt>", html)
            self.assertEqual(self.client.post(url, {"next": self.leaf_url, "class": "none"}).status_code, 403)

    def test_saving_a_checklist_no_longer_marks_the_type(self):
        api = _api(images={self.OTHER: []})
        m1, m2 = _mocked(api)
        with m1, m2:
            self.client.post(f"/hw/checklist-config/{self.OTHER}/", {
                "cl_name": "Plain", "config_json": json.dumps({"name": "P", "test_type_name": "T", "status": True, "sections": []})})
        self.assertFalse(ConsortiumTypeOverride.objects.exists())


class TextEditorTest(TestCase):
    """The cell text editor with its Markdown preview stays from #199 (Chao)."""

    def test_preview_renders_with_the_tables_filter(self):
        self.client.force_login(get_user_model().objects.create_user("t", "t@t.io", "pw"))
        r = self.client.post("/hw/dev/text-preview/", {"text": "**bold** <green>ok</green>\n\n- a"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.content.decode(), '<p><strong>bold</strong> <span class="clmd-green">ok</span></p>\n<ul>\n<li>a</li>\n</ul>\n')
        self.assertEqual(self.client.get("/hw/dev/text-preview/").status_code, 405)
        self.client.logout()
        self.assertEqual(self.client.post("/hw/dev/text-preview/", {"text": "x"}).status_code, 302)

    def test_fill_page_dialog_and_cells(self):
        self.client.force_login(get_user_model().objects.create_user("u", "u@u.io", "pw"))
        from explore.tests.test_checklist_forms import PAGE, _api as _forms_api, _mocked as _forms_mocked
        api = _forms_api(); m1, m2 = _forms_mocked(api)
        with m1, m2:
            html = self.client.get(PAGE).content.decode()
        self.assertIn('<div class="cl-td-panes"><textarea></textarea><div class="cl-td-prev cl-md"></div></div>', html)
        self.assertIn('fetch("/hw/dev/text-preview/", { method: "POST"', html)
        self.assertNotIn(">Production status</a>", html)   # the fill page's status button is gone (#200)
        self.assertIn('closest(".cl-cell-expand")', html)   # the ✎ cell editor
