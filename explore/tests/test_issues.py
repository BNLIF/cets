"""#268 / #269 (Anselmo + Chao 2026-12-19): the issues — a tracker of
technical issues in the Explorer's own tables: the rules (the statuses, who
may do what, what a form may hold), the list's rows, and the pages. No
HWDB: a coordinator is told off the session's copy of the login's roles,
and the consortia — the production page's tables — are prod's mirror's.

    python manage.py test explore.tests.test_issues
"""

from django.contrib.auth import get_user_model
from django.http import QueryDict
from django.test import TestCase
from django.utils import timezone

from explore import issues
from explore.models import ConsortiumTypeOverride, Issue, IssueEvent
from explore.tests.test_events import _node

# the production page's tables on prod, in its order (the ids' order): two of FD-HD, one of FD-VD, one of both
HVS, APA, DAQ, PDS = "Z00100200001", "Z00100200002", "Z00100200003", "Z00100200004"
CE = "Z00100200009"   # on no production page


def _consortia():
    for tid, name in ((HVS, "FD-HD HVS"), (APA, "FD-HD APA"), (DAQ, "FD DAQ"), (PDS, "FD-VD PDS")):
        _node(tid, instance="prod", system_id=1, system_name="Test System 1", subsystem_id=2, subsystem_name="Production",
              component_type_name=name, full_name=f"Z.Test System 1.Production.{name}")
        ConsortiumTypeOverride.objects.create(instance="prod", part_type_id=tid)


def _fields(**over) -> dict:
    return {"title": "Varistor cracking in cold", "consortium": HVS, "impacts": ["Production"],
            "responsible": "", "description": "", "links": [], **over}


def _post(**over) -> QueryDict:
    q = QueryDict(mutable=True)
    q.update({"title": "Varistor cracking in cold", "consortium": HVS})
    for k, v in over.items():
        q.setlist(k, v if isinstance(v, list) else [v])
    return q


class RulesTest(TestCase):
    def test_who_may(self):
        i = issues.open_issue(_fields(responsible="Bo"), "anselmo")
        self.assertEqual(issues.may(i, "anselmo", False), {"edit": True, "status": True})
        self.assertEqual(issues.may(i, "fnal:Anselmo", False), {"edit": True, "status": True})
        self.assertEqual(issues.may(i, "chaoz", False), {"edit": False, "status": False})
        self.assertEqual(issues.may(i, "chaoz", True), {"edit": True, "status": True})
        # the responsible sets the status and no more
        self.assertEqual(issues.may(i, "bo", False), {"edit": False, "status": True})
        i.responsible = ""
        self.assertEqual(issues.may(i, "", False), {"edit": False, "status": False})

    def test_an_opened_issue_has_its_first_status_kept(self):
        i = issues.open_issue(_fields(), "anselmo")
        self.assertEqual((i.status, i.opened_by), ("discussion", "anselmo"))
        self.assertEqual([(e.status, e.date, e.by) for e in i.events.all()],
                         [("discussion", timezone.localdate(), "anselmo")])

    def test_every_status_change_is_a_row_and_the_same_status_none(self):
        i = issues.open_issue(_fields(), "anselmo")
        self.assertTrue(issues.set_status(i, "understood", "bo"))
        self.assertFalse(issues.set_status(i, "understood", "bo"))
        self.assertTrue(issues.set_status(i, "completed", "anselmo"))
        self.assertEqual([(e.status, e.by) for e in IssueEvent.objects.filter(issue=i)],
                         [("discussion", "anselmo"), ("understood", "bo"), ("completed", "anselmo")])
        self.assertEqual(Issue.objects.get(pk=i.pk).status, "completed")
        self.assertEqual([h["status"] for h in issues.history(i)], ["Needs discussion", "Almost understood", "Completed"])
        self.assertEqual([h["resolved"] for h in issues.history(i)], [False, False, True])

    def test_the_form(self):
        f, err = issues.clean(_post(title="  Shorts   in APA  ", impacts=["Shipping", "Design", "Cost"], responsible=" bo ",
                                    description="one\r\ntwo\r\n", link_label=["Talk", ""], link_url=["https://indico.example/1", ""]), {HVS})
        self.assertEqual(err, "")
        self.assertEqual(f, {"title": "Shorts in APA", "consortium": HVS, "impacts": ["Design", "Shipping"],
                             "responsible": "bo", "description": "one\ntwo",
                             "links": [{"label": "Talk", "url": "https://indico.example/1"}]})
        self.assertEqual(issues.clean(_post(title=" "), {HVS})[1], "An issue needs a title.")
        self.assertEqual(issues.clean(_post(consortium=""), {HVS})[1], "Pick the consortium from the list.")
        self.assertEqual(issues.clean(_post(consortium=APA), {HVS})[1], "Pick the consortium from the list.")
        self.assertEqual(issues.clean(_post(link_label=["x"], link_url=["javascript:alert(1)"]), {HVS})[1],
                         "A link starts with http:// or https://.")

    def test_the_consortia_are_the_production_page_s_on_prod_in_its_order(self):
        _consortia()
        _node("Z00100600001", instance="dev", system_id=6, component_type_name="FD-HD PDS", full_name="Z.Sandbox.FD-HD PDS")
        ConsortiumTypeOverride.objects.create(instance="dev", part_type_id="Z00100600001")   # dev's tables are not the issues'
        self.assertEqual(issues.consortia(), [{"id": HVS, "name": "FD-HD HVS", "detector": "HD"}, {"id": APA, "name": "FD-HD APA", "detector": "HD"},
                                              {"id": DAQ, "name": "FD DAQ", "detector": ""}, {"id": PDS, "name": "FD-VD PDS", "detector": "VD"}])
        i = issues.open_issue(_fields(consortium=PDS), "u")
        self.assertEqual(issues.consortium_of(i), {"id": PDS, "name": "FD-VD PDS", "detector": "VD"})
        i.consortium = CE
        self.assertEqual(issues.consortium_of(i), {"id": CE, "name": CE, "detector": ""})


class ListingTest(TestCase):
    def setUp(self):
        _consortia()
        self.a = issues.open_issue(_fields(title="A", consortium=APA), "u")
        self.b = issues.open_issue(_fields(title="B", consortium=HVS), "u")
        self.c = issues.open_issue(_fields(title="C", consortium=APA), "u")
        self.d = issues.open_issue(_fields(title="D", consortium=PDS), "u")
        self.e = issues.open_issue(_fields(title="E", consortium=DAQ), "u")
        issues.set_status(self.c, "completed", "u")
        issues.set_status(self.e, "not_issue", "u")

    def _keys(self, resolved):
        return [r["key"] for r in issues.listing(resolved)["rows"]]

    def test_detectors_in_order_consortia_in_the_production_page_s(self):
        self.assertEqual(self._keys(True),
                         ["d:HD", f"g:{HVS}", f"i:{self.b.pk}", f"g:{APA}", f"i:{self.a.pk}", f"i:{self.c.pk}",
                          "d:VD", f"g:{PDS}", f"i:{self.d.pk}", "d:", f"g:{DAQ}", f"i:{self.e.pk}"])
        self.assertEqual([r["label"] for r in issues.listing(True)["rows"] if r.get("folder")],
                         ["FD-HD", "FD-HD HVS", "FD-HD APA", "FD-VD", "FD-VD PDS", "FD-HD and FD-VD", "FD DAQ"])

    def test_resolved_issues_left_out_and_a_consortium_of_them_alone_with_them(self):
        self.assertEqual(self._keys(False),
                         ["d:HD", f"g:{HVS}", f"i:{self.b.pk}", f"g:{APA}", f"i:{self.a.pk}", "d:VD", f"g:{PDS}", f"i:{self.d.pk}"])

    def test_a_folder_counts_what_is_under_it_shown_or_not(self):
        got = issues.listing(False)
        self.assertEqual((got["n_open"], got["n_done"]), (3, 2))
        by = {r["key"]: r for r in got["rows"]}
        self.assertEqual((by["d:HD"]["open"], by["d:HD"]["done"]), (2, 1))
        self.assertEqual((by[f"g:{APA}"]["open"], by[f"g:{APA}"]["done"]), (1, 1))
        self.assertEqual([r["level"] for r in got["rows"]][:3], [0, 1, 2])

    def test_no_detector_row_when_all_under_it_is_resolved_and_not_shown(self):
        issues.set_status(self.d, "completed", "u")
        self.assertNotIn("d:VD", self._keys(False))
        self.assertIn("d:VD", self._keys(True))

    def test_an_issue_of_a_consortium_no_longer_on_the_production_page_is_still_listed(self):
        f = issues.open_issue(_fields(title="F", consortium=CE), "u")
        self.assertEqual(self._keys(False)[-3:], ["d:", f"g:{CE}", f"i:{f.pk}"])


class PagesTest(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("anselmo", "a@a.io", "pw")
        self.other = get_user_model().objects.create_user("chaoz", "c@c.io", "pw")
        self.client.force_login(self.user)
        _consortia()

    def _open(self, **over) -> Issue:
        return issues.open_issue(_fields(**over), "anselmo")

    def _as_coordinator(self):
        s = self.client.session
        s["hwdb_roles_prod"] = [{"id": 7, "name": "tester"}, {"id": 9, "name": "fd-hd-hvs-coordinator"}]
        s.save()

    def test_issues_is_in_the_top_menu_after_installation(self):
        html = self.client.get("/hw/issues/").content.decode()
        self.assertIn('<a class="eh-nav-item active" href="/hw/issues/">Issues</a>', html)
        self.assertLess(html.index(">Installation</a>"), html.index(">Issues</a>"))
        self.assertLess(html.index(">Issues</a>"), html.index(">Shipments</a>"))
        self.assertIn("No issues yet.", html)

    def test_any_login_opens_an_issue(self):
        r = self.client.post("/hw/issues/new/", {"title": "Varistor cracking in cold", "consortium": HVS,
                                                 "impacts": ["Production"], "description": "**80%** cracked"})
        i = Issue.objects.get()
        self.assertRedirects(r, f"/hw/issues/{i.pk}/")
        self.assertEqual((i.title, i.consortium, i.impacts, i.status, i.opened_by),
                         ("Varistor cracking in cold", HVS, ["Production"], "discussion", "anselmo"))
        self.assertEqual(i.events.count(), 1)
        html = self.client.get(f"/hw/issues/{i.pk}/").content.decode()
        self.assertIn(f'<span class="is-num">#{i.pk}</span>Varistor cracking in cold', html)
        self.assertIn("<strong>80%</strong> cracked", html)
        self.assertIn('<span class="is-pill">Needs discussion</span>', html)
        self.assertIn('<a href="/hw/issues/">Issues</a><span class="sep">/</span>FD-HD HVS</div>', html)

    def test_a_form_with_something_wrong_comes_back_as_typed(self):
        r = self.client.post("/hw/issues/new/", {"title": "T", "consortium": "Z00100299999", "description": "kept text",
                                                 "impacts": ["Design"]})
        self.assertEqual(r.status_code, 200)
        html = r.content.decode()
        self.assertIn("Pick the consortium from the list.", html)
        self.assertIn(">kept text</textarea>", html)
        self.assertIn('value="Design" checked', html)
        self.assertEqual(Issue.objects.count(), 0)

    def test_the_form_offers_the_production_page_s_consortia_by_detector_and_the_logins(self):
        get_user_model().objects.create_user("fnal:bo", "b@b.io", "pw")
        html = self.client.get("/hw/issues/new/").content.decode()
        self.assertIn('<select id="is-cons" name="consortium" required><option value=""></option>'
                      f'<optgroup label="FD-HD"><option value="{HVS}">FD-HD HVS</option><option value="{APA}">FD-HD APA</option></optgroup>'
                      f'<optgroup label="FD-VD"><option value="{PDS}">FD-VD PDS</option></optgroup>'
                      f'<optgroup label="FD-HD and FD-VD"><option value="{DAQ}">FD DAQ</option></optgroup></select>', html)
        self.assertIn('<datalist id="is-logins"><option value="bo"></datalist>', html)

    def test_an_issue_keeps_a_consortium_no_longer_on_the_production_page_until_it_is_changed(self):
        i = self._open(consortium=CE)
        html = self.client.get(f"/hw/issues/{i.pk}/edit/").content.decode()
        self.assertIn(f'<option value="{CE}" selected>{CE}</option>', html)
        self.assertEqual(self.client.post(f"/hw/issues/{i.pk}/edit/", {"title": "Kept", "consortium": CE}).status_code, 302)
        self.assertEqual(self.client.post("/hw/issues/new/", {"title": "New", "consortium": CE}).status_code, 200)   # not offered to a new one
        self.assertEqual(Issue.objects.count(), 1)

    def test_the_list_folds_by_detector_and_consortium(self):
        a = self._open(responsible="bo")
        html = self.client.get("/hw/issues/").content.decode()
        self.assertIn('<table class="cl-table cl-gridlines ps-table is-table" data-table="issues">', html)
        self.assertIn('<tr data-level="0" data-t="d:HD" class="ps-folder">', html)
        self.assertIn(f'<tr data-level="1" data-t="g:{HVS}" class="ps-folder">', html)
        self.assertIn("<span>FD-HD HVS</span>", html)
        self.assertIn(f'<tr data-level="2" data-t="i:{a.pk}" class="">', html)
        self.assertIn(f'<span class="is-num">#{a.pk}</span><a href="/hw/issues/{a.pk}/">Varistor cracking in cold</a>', html)
        self.assertIn('<td class="cl-const">Needs discussion</td>', html)
        self.assertIn('<td class="cl-const">bo</td>', html)
        self.assertIn('data-fold="close"', html)          # the production table's fold icons
        self.assertIn("window.psTree", html)              # and its script
        self.assertIn("1 open</span>", html)
        self.assertNotIn("Show resolved", html)           # nothing resolved yet

    def test_resolved_issues_only_with_show_resolved(self):
        a, b = self._open(title="Open one"), self._open(title="Done one")
        issues.set_status(b, "completed", "anselmo")
        html = self.client.get("/hw/issues/").content.decode()
        self.assertIn("Open one", html)
        self.assertNotIn("Done one", html)
        self.assertIn("1 open · 1 resolved</span>", html)
        self.assertIn('href="/hw/issues/?all=1">Show resolved</a>', html)
        html = self.client.get("/hw/issues/?all=1").content.decode()
        self.assertIn("Done one", html)
        self.assertIn(f'<tr data-level="2" data-t="i:{b.pk}" class="is-done">', html)
        self.assertIn('href="/hw/issues/">Hide resolved</a>', html)

    def test_the_opener_edits_and_sets_the_status(self):
        i = self._open()
        html = self.client.get(f"/hw/issues/{i.pk}/").content.decode()
        self.assertIn(f'href="/hw/issues/{i.pk}/edit/">Edit</a>', html)
        self.assertIn(f'action="/hw/issues/{i.pk}/status/"', html)
        r = self.client.post(f"/hw/issues/{i.pk}/edit/", {"title": "Varistors", "consortium": DAQ,
                                                         "responsible": "bo", "link_label": ["Talk"],
                                                         "link_url": ["https://indico.example/1"]})
        self.assertRedirects(r, f"/hw/issues/{i.pk}/")
        i.refresh_from_db()
        self.assertEqual((i.title, i.consortium, i.responsible, i.links, i.status, i.opened_by),
                         ("Varistors", DAQ, "bo", [{"label": "Talk", "url": "https://indico.example/1"}], "discussion", "anselmo"))
        self.assertEqual(i.events.count(), 1)             # an edit is no status change
        r = self.client.post(f"/hw/issues/{i.pk}/status/", {"status": "solution"}, follow=True)
        html = r.content.decode()
        self.assertIn("Status set to Solution found.", html)
        self.assertIn('<a href="https://indico.example/1" target="_blank" rel="noopener">Talk</a>', html)
        self.assertEqual([(e.status, e.by) for e in i.events.all()], [("discussion", "anselmo"), ("solution", "anselmo")])
        r = self.client.post(f"/hw/issues/{i.pk}/status/", {"status": "gone"}, follow=True)
        self.assertIn("Pick the status from the list.", r.content.decode())
        self.assertEqual(i.events.count(), 2)

    def test_another_login_sees_no_control_and_is_refused(self):
        i = self._open()
        self.client.force_login(self.other)
        html = self.client.get(f"/hw/issues/{i.pk}/").content.decode()
        self.assertNotIn(">Edit</a>", html)
        self.assertNotIn("Set status", html)
        self.assertEqual(self.client.get(f"/hw/issues/{i.pk}/edit/").status_code, 403)
        self.assertEqual(self.client.post(f"/hw/issues/{i.pk}/edit/", {"title": "x", "consortium": APA}).status_code, 403)
        self.assertEqual(self.client.post(f"/hw/issues/{i.pk}/status/", {"status": "completed"}).status_code, 403)
        i.refresh_from_db()
        self.assertEqual((i.title, i.status, i.events.count()), ("Varistor cracking in cold", "discussion", 1))
        # and it opens issues of its own
        self.assertEqual(self.client.post("/hw/issues/new/", {"title": "Mine", "consortium": PDS}).status_code, 302)
        self.assertEqual(Issue.objects.get(title="Mine").opened_by, "chaoz")

    def test_a_coordinator_edits_and_sets_the_status_of_any(self):
        i = self._open()
        self.client.force_login(self.other)
        self._as_coordinator()
        html = self.client.get(f"/hw/issues/{i.pk}/").content.decode()
        self.assertIn(">Edit</a>", html)
        self.assertIn("Set status", html)
        self.assertEqual(self.client.post(f"/hw/issues/{i.pk}/edit/", {"title": "By a coordinator", "consortium": HVS}).status_code, 302)
        self.assertEqual(self.client.post(f"/hw/issues/{i.pk}/status/", {"status": "not_issue"}).status_code, 302)
        i.refresh_from_db()
        self.assertEqual((i.title, i.status, i.opened_by), ("By a coordinator", "not_issue", "anselmo"))
        self.assertEqual(i.events.last().by, "chaoz")

    def test_roles_that_are_no_coordinator_s_give_nothing(self):
        i = self._open()
        self.client.force_login(self.other)
        s = self.client.session
        s["hwdb_roles_prod"] = [{"id": 7, "name": "tester"}]
        s.save()
        self.assertNotIn(">Edit</a>", self.client.get(f"/hw/issues/{i.pk}/").content.decode())

    def test_the_responsible_sets_the_status_and_does_not_edit(self):
        i = self._open(responsible="chaoz")
        self.client.force_login(self.other)
        html = self.client.get(f"/hw/issues/{i.pk}/").content.decode()
        self.assertNotIn(">Edit</a>", html)
        self.assertIn("Set status", html)
        self.assertEqual(self.client.post(f"/hw/issues/{i.pk}/status/", {"status": "understood"}).status_code, 302)
        self.assertEqual(self.client.get(f"/hw/issues/{i.pk}/edit/").status_code, 403)
        i.refresh_from_db()
        self.assertEqual((i.status, i.events.last().by), ("understood", "chaoz"))

    def test_the_same_list_on_dev_with_its_links_kept_there(self):
        i = self._open()
        html = self.client.get("/hw/dev/issues/").content.decode()
        self.assertIn(f'<a href="/hw/dev/issues/{i.pk}/">Varistor cracking in cold</a>', html)
        r = self.client.post(f"/hw/dev/issues/{i.pk}/status/", {"status": "completed"})
        self.assertRedirects(r, f"/hw/dev/issues/{i.pk}/")

    def test_a_description_s_html_stays_text_and_no_issue_is_a_404(self):
        i = self._open(description="<script>alert(1)</script>\n\n| a | b |\n|---|---|\n| 1 | 2 |")
        html = self.client.get(f"/hw/issues/{i.pk}/").content.decode()
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn("<td>1</td>", html)
        self.assertEqual(self.client.get("/hw/issues/999/").status_code, 404)

    def test_a_visitor_without_a_login_is_sent_to_log_in(self):
        self.client.logout()
        r = self.client.get("/hw/issues/")
        self.assertEqual(r.status_code, 302)
        self.assertIn("login", r["Location"])
