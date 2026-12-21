"""#268 – #273 (Anselmo + Chao 2026-12-19): the issues — a tracker of
technical issues in the Explorer's own tables, GitHub's in shape and in
look: the rules (the statuses, who may do what, what a form may hold, a
status with a past date), the list's rows, filters and groups, the
Timeline's bars, the export, the import from a file, the thread's lines,
and the pages. No HWDB: a coordinator is told off the session's copy of
the login's roles, and the consortia — the production page's tables — are
prod's mirror's.

    python manage.py test explore.tests.test_issues
"""

import re
from datetime import date, timedelta

from django.contrib.auth import get_user_model
from django.http import QueryDict
from django.test import TestCase
from django.utils import timezone

from explore import issues
from explore.models import ConsortiumTypeOverride, HwdbPerson, Issue, IssueEvent
from explore.tests.test_events import _node

# the production page's tables on prod, in its order (the ids' order): two of FD-HD, one of both, one of FD-VD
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


TODAY = timezone.localdate()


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
        self.assertEqual([(e.status, e.text, e.date, e.by) for e in i.events.all()], [("discussion", "", TODAY, "anselmo")])
        # one opened with a status and a day of its own, as the talk's are (#273)
        j = issues.open_issue(_fields(), "anselmo", status="understood", day=date(2026, 11, 16))
        self.assertEqual((j.status, j.events.get().date), ("understood", date(2026, 11, 16)))

    def test_every_status_change_is_a_row_and_the_same_status_none(self):
        i = issues.open_issue(_fields(), "anselmo")
        self.assertTrue(issues.set_status(i, "understood", "bo"))
        self.assertFalse(issues.set_status(i, "understood", "bo"))
        self.assertTrue(issues.set_status(i, "completed", "anselmo"))
        self.assertEqual([(e.status, e.by) for e in IssueEvent.objects.filter(issue=i)],
                         [("discussion", "anselmo"), ("understood", "bo"), ("completed", "anselmo")])
        self.assertEqual(Issue.objects.get(pk=i.pk).status, "completed")

    def test_a_comment_a_status_or_both_in_one_line(self):
        i = issues.open_issue(_fields(), "anselmo")
        c = issues.add(i, "bo", text="  seen at the mock-up\r\ntoo ")
        self.assertEqual((c.text, c.status, c.date, c.by), ("seen at the mock-up\ntoo", "", TODAY, "bo"))
        self.assertEqual(i.status, "discussion")
        both = issues.add(i, "anselmo", text="fixed", status="completed")
        self.assertEqual((both.text, both.status), ("fixed", "completed"))
        self.assertEqual(i.status, "completed")
        self.assertIsNone(issues.add(i, "bo", text="  ", status="completed"))   # nothing to say, and it has the status
        # the status it has, with words: the words alone
        self.assertEqual(issues.add(i, "bo", text="agreed", status="completed").status, "")
        self.assertEqual(i.events.count(), 4)

    def test_a_status_dated_back_fills_the_history_in(self):
        i = issues.open_issue(_fields(), "anselmo", day=TODAY - timedelta(days=30))
        issues.set_status(i, "solution", "anselmo", day=TODAY - timedelta(days=5))
        # before the latest: kept at its date, the issue's status as it was
        self.assertTrue(issues.set_status(i, "investigation", "bo", day=TODAY - timedelta(days=20)))
        i.refresh_from_db()
        self.assertEqual(i.status, "solution")
        self.assertEqual([e.status for e in i.events.all()], ["discussion", "investigation", "solution"])
        # the status it had on that day already: none
        self.assertFalse(issues.set_status(i, "investigation", "bo", day=TODAY - timedelta(days=10)))
        # after the latest: the issue's status
        self.assertTrue(issues.set_status(i, "completed", "bo", day=TODAY - timedelta(days=1)))
        self.assertEqual(Issue.objects.get(pk=i.pk).status, "completed")
        # a comment that goes with a dated status is of that day; one alone is of today whatever the day given
        e = issues.add(i, "bo", text="reopened then", status="discussion", day=TODAY - timedelta(days=3))
        self.assertEqual(e.date, TODAY - timedelta(days=3))
        self.assertEqual(Issue.objects.get(pk=i.pk).status, "completed")
        self.assertEqual(issues.add(i, "bo", text="a note", day=TODAY - timedelta(days=9)).date, TODAY)

    def test_a_comment_is_edited_and_deleted_its_line_kept(self):
        i = issues.open_issue(_fields(), "anselmo")
        c = issues.add(i, "bo", text="first")
        self.assertTrue(issues.may_change(c, "bo", False))
        self.assertTrue(issues.may_change(c, "fnal:Bo", False))
        self.assertFalse(issues.may_change(c, "anselmo", False))   # the issue's opener has no right over another's comment
        self.assertTrue(issues.may_change(c, "anselmo", True))
        self.assertFalse(issues.edit_comment(c, "first"))
        self.assertFalse(issues.edit_comment(c, "  "))
        self.assertIsNone(c.edited_at)
        self.assertTrue(issues.edit_comment(c, "second"))
        self.assertEqual((c.text, c.edited_at is not None), ("second", True))
        self.assertTrue(issues.delete_comment(c, "anselmo"))
        c.refresh_from_db()
        self.assertEqual((c.text, c.deleted_by, c.deleted_at is not None), ("", "anselmo", True))
        self.assertFalse(issues.delete_comment(c, "anselmo"))
        self.assertFalse(issues.edit_comment(c, "back"))
        self.assertEqual(i.events.count(), 2)

    def test_a_status_line_s_date_is_changed_afterwards_and_the_issue_s_status_follows(self):
        i = issues.open_issue(_fields(), "anselmo", day=TODAY - timedelta(days=30))
        issues.set_status(i, "solution", "anselmo", day=TODAY - timedelta(days=10))
        c = issues.add(i, "bo", text="a word")
        first, second = i.events.all()[:2]
        self.assertFalse(issues.set_date(first, TODAY - timedelta(days=30)))        # its own day
        self.assertFalse(issues.set_date(c, TODAY - timedelta(days=3)))             # a comment alone is of the day it was written
        self.assertTrue(issues.set_date(first, TODAY - timedelta(days=45)))
        self.assertEqual(i.events.first().date, TODAY - timedelta(days=45))
        self.assertEqual(issues.search(state="all")["rows"][0]["issue"].opened_on, TODAY - timedelta(days=45))
        # the opening moved after the later status: the issue's status is the opening's again
        self.assertTrue(issues.set_date(first, TODAY - timedelta(days=2)))
        self.assertEqual(Issue.objects.get(pk=i.pk).status, "discussion")
        self.assertTrue(issues.set_date(second, TODAY))
        self.assertEqual(Issue.objects.get(pk=i.pk).status, "solution")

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
                                              {"id": DAQ, "name": "FD DAQ", "detector": ""}, {"id": PDS, "name": "FD-VD PDS", "detector": "VD"},
                                              {"id": "other", "name": "Others", "detector": None}])     # and Others after them (#273)
        self.assertEqual(issues.consortium_of(issues.open_issue(_fields(consortium="other"), "u"))["name"], "Others")
        i = issues.open_issue(_fields(consortium=PDS), "u")
        self.assertEqual(issues.consortium_of(i), {"id": PDS, "name": "FD-VD PDS", "detector": "VD"})
        i.consortium = CE
        self.assertEqual(issues.consortium_of(i), {"id": CE, "name": CE, "detector": ""})


class SearchTest(TestCase):
    def setUp(self):
        _consortia()
        self.a = issues.open_issue(_fields(title="Frame grounding", consortium=APA, impacts=["Design"], responsible="bo"), "u")
        self.b = issues.open_issue(_fields(title="Varistor cracking", consortium=HVS, description="seen in the cold test"), "u")
        self.c = issues.open_issue(_fields(title="Frame transport", consortium=APA, impacts=["Shipping", "Design"]), "u",
                                   day=TODAY - timedelta(days=40))
        self.d = issues.open_issue(_fields(title="Fibre plan", consortium=CE, responsible="Bo"), "u")
        issues.set_status(self.b, "investigation", "u")
        issues.set_status(self.c, "completed", "u", day=TODAY - timedelta(days=2))
        issues.set_status(self.d, "not_issue", "u")
        issues.add(self.a, "bo", text="one")
        gone = issues.add(self.a, "bo", text="two")
        issues.add(self.a, "u", text="with it", status="understood")
        issues.delete_comment(gone, "bo")

    def _nums(self, *a, **kw):
        return [r["issue"].pk for r in issues.search(*a, **kw)["rows"]]

    def test_open_and_closed_newest_first_with_the_two_counts(self):
        got = issues.search()
        self.assertEqual([r["issue"].pk for r in got["rows"]], [self.b.pk, self.a.pk])
        self.assertEqual((got["n_open"], got["n_closed"]), (2, 2))
        self.assertEqual(self._nums("closed"), [self.d.pk, self.c.pk])

    def test_a_row_has_its_status_consortium_comments_and_days(self):
        row = {r["issue"].pk: r for r in issues.search()["rows"]}[self.a.pk]
        self.assertEqual(row["status"], {"key": "understood", "label": "Almost understood", "state": "open"})
        self.assertEqual((row["consortium"], row["issue"].n_comments, row["issue"].opened_on), ("FD-HD APA", 2, TODAY))
        closed = {r["issue"].pk: r for r in issues.search("closed")["rows"]}
        self.assertEqual((closed[self.c.pk]["issue"].opened_on, closed[self.c.pk]["issue"].status_on, closed[self.c.pk]["status"]["state"]),
                         (TODAY - timedelta(days=40), TODAY - timedelta(days=2), "done"))
        self.assertEqual((closed[self.d.pk]["status"]["state"], closed[self.d.pk]["consortium"]), ("not", CE))   # off the production page: its id

    def test_the_filters(self):
        self.assertEqual(self._nums(consortium=APA), [self.a.pk])
        self.assertEqual(self._nums("closed", consortium=APA), [self.c.pk])
        self.assertEqual(self._nums("closed", impact="Design"), [self.c.pk])
        self.assertEqual(self._nums(status="investigation"), [self.b.pk])
        self.assertEqual(self._nums(who="BO"), [self.a.pk])
        self.assertEqual(self._nums(text="frame"), [self.a.pk])
        self.assertEqual(self._nums(text="COLD test"), [self.b.pk])   # the description's words too, every one of them
        self.assertEqual(self._nums(text="cold frame"), [])
        # the counts pass the filters, the status aside
        got = issues.search(consortium=APA, status="understood")
        self.assertEqual((got["n_open"], got["n_closed"]), (1, 1))

    def test_all_is_the_open_and_the_closed_and_takes_a_status_of_either(self):
        self.assertEqual(self._nums("all"), [self.d.pk, self.c.pk, self.b.pk, self.a.pk])
        self.assertEqual(self._nums("all", status="completed"), [self.c.pk])
        self.assertEqual(self._nums("all", status="investigation"), [self.b.pk])

    def test_how_long_an_issue_has_been_or_was_open_and_the_longest_first(self):
        by = {r["issue"].pk: r["days"] for r in issues.search("all")["rows"]}
        self.assertEqual((by[self.a.pk], by[self.c.pk]), (0, 38))            # c: opened 40 days ago, closed 2 days ago
        e = self.b.events.first()
        e.date = TODAY - timedelta(days=9)
        e.save()
        self.assertEqual(self._nums("all", sort="long"), [self.c.pk, self.b.pk, self.d.pk, self.a.pk])
        self.assertEqual((issues.took(0), issues.took(59), issues.took(60), issues.took(400)), ("0 d", "59 d", "2 mo", "13 mo"))

    def test_grouped_by_consortium_in_the_production_page_s_order(self):
        rows = issues.search("all")["rows"]
        self.assertEqual(issues.grouped(rows), [{"name": "", "rows": rows}])
        self.assertEqual(issues.grouped([]), [])
        got = issues.grouped(rows, "c")
        self.assertEqual([(g["name"], [r["issue"].pk for r in g["rows"]]) for g in got],
                         [("FD-HD HVS", [self.b.pk]), ("FD-HD APA", [self.c.pk, self.a.pk]), (CE, [self.d.pk])])
        self.assertEqual(issues.grouped(rows, "nonsense"), [{"name": "", "rows": rows}])

    def test_others_is_a_group_after_the_production_page_s_and_of_no_detector(self):
        o = issues.open_issue(_fields(title="DSS material", consortium="other"), "u")
        rows = issues.search("all")["rows"]
        self.assertEqual([g["name"] for g in issues.grouped(rows, "c")], ["FD-HD HVS", "FD-HD APA", "Others", CE])
        self.assertEqual(self._nums(consortium="other"), [o.pk])
        row = [r for r in issues.export_rows(rows) if r[0] == o.pk][0]
        self.assertEqual((row[2], row[3]), ("Others", ""))

    def test_the_order(self):
        self.assertEqual(self._nums(sort="old"), [self.a.pk, self.b.pk])
        issues.add(self.a, "u", text="latest word")
        self.assertEqual(self._nums(sort="updated"), [self.a.pk, self.b.pk])
        issues.add(self.b, "u", text="later still")
        self.assertEqual(self._nums(sort="updated"), [self.b.pk, self.a.pk])
        self.assertEqual(issues.responsibles(), ["Bo", "bo"])   # by name, the same name's spellings in one order always


class ExportTest(TestCase):
    """#272: the list as a file."""

    def setUp(self):
        _consortia()
        self.today = date(2026, 12, 16)
        self.a = issues.open_issue(_fields(title="=Frame grounding", consortium=APA, impacts=["Design", "Shipping"], responsible="bo",
                                           description="- bonded at four points",
                                           links=[{"label": "Talk", "url": "https://indico.example/1"}, {"label": "", "url": "https://edms.example/2"}]),
                                   "anselmo", day=date(2026, 11, 6))
        self.b = issues.open_issue(_fields(title="Fibre plan", consortium=DAQ), "wes", day=date(2026, 12, 1))
        issues.set_status(self.b, "completed", "wes", day=date(2026, 12, 11))
        self.kept = issues.add(self.a, "bo", text="seen twice")
        gone = issues.add(self.a, "bo", text="a slip")
        issues.delete_comment(gone, "bo")

    def _rows(self, state="all"):
        return issues.search(state, sort="old", today=self.today)["rows"]

    def test_a_row_an_issue_with_its_fields_in_words(self):
        got = issues.export_rows(self._rows())
        self.assertEqual(len(issues.EXPORT_COLUMNS), 15)
        self.assertEqual(got[0], [self.a.pk, "=Frame grounding", "FD-HD APA", "FD-HD", "Design, Shipping", "Needs discussion", "Open", "bo", "anselmo",
                                  date(2026, 11, 6), None, 40, 1, "Talk https://indico.example/1\nhttps://edms.example/2", "- bonded at four points"])
        self.assertEqual(got[1], [self.b.pk, "Fibre plan", "FD DAQ", "FD-HD and FD-VD", "Production", "Completed", "Closed", "", "wes",
                                  date(2026, 12, 1), date(2026, 12, 11), 10, 0, "", ""])
        self.assertEqual([r[0] for r in issues.export_rows(self._rows("closed"))], [self.b.pk])

    def test_the_csv_keeps_typed_words_from_being_formulas(self):
        text = issues.export_csv(self._rows())
        lines = text.splitlines()
        self.assertEqual(lines[0], ",".join(issues.EXPORT_COLUMNS))
        self.assertIn(f"{self.a.pk},'=Frame grounding,FD-HD APA,FD-HD,\"Design, Shipping\",Needs discussion,Open,bo,anselmo,2026-11-06,,40,1,", text)
        self.assertIn("'- bonded at four points", text)
        self.assertIn(f"{self.b.pk},Fibre plan,FD DAQ,FD-HD and FD-VD,Production,Completed,Closed,,wes,2026-12-01,2026-12-11,10,0,,", text)

    def test_the_thread_s_lines_in_the_rows_order_a_deleted_comment_s_text_gone(self):
        got = issues.thread_rows(self._rows())
        self.assertEqual([(r[0], r[1], r[3], r[4], r[5]) for r in got],
                         [(self.a.pk, date(2026, 11, 6), "anselmo", "Needs discussion", ""), (self.a.pk, TODAY, "bo", "", "seen twice"),
                          (self.a.pk, TODAY, "bo", "", ""),
                          (self.b.pk, date(2026, 12, 1), "wes", "Needs discussion", ""), (self.b.pk, date(2026, 12, 11), "wes", "Completed", "")])
        self.assertEqual(got[0][2], TODAY)                                                   # entered today, dated back
        self.assertNotIn("a slip", str(got))

    def test_the_workbook_has_the_issues_and_their_threads(self):
        import io

        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(issues.export_xlsx(self._rows())))
        self.assertEqual(wb.sheetnames, ["Issues", "Thread"])
        ws = wb["Issues"]
        self.assertEqual([c.value for c in ws[1]], issues.EXPORT_COLUMNS)
        self.assertEqual((ws.max_row, ws["B2"].value, ws["B2"].data_type, ws["J2"].value.date(), ws["L2"].value, ws.freeze_panes),
                         (3, "=Frame grounding", "s", date(2026, 11, 6), 40, "B2"))
        th = wb["Thread"]
        self.assertEqual([c.value for c in th[1]], issues.THREAD_COLUMNS)
        self.assertEqual((th.max_row, th["F3"].value), (6, "seen twice"))


class ImportTest(TestCase):
    """#273: issues opened from a file, as of a day."""

    ROWS = [{"consortium": "FD-HD APA", "title": "APA  grounding", "impacts": "Design", "status": "Almost understood", "responsible": "",
             "description": "Large floating metal pieces.", "links": "Tie bar | https://edms.example/1\nhttps://edms.example/2"},
            {"consortium": "fd daq", "title": "Fibre planning", "impacts": "Design / Production", "status": "", "links": ""},
            {"consortium": "Others", "title": "Several, including material", "impacts": "Design", "status": "completed", "description": ""}]

    def setUp(self):
        _consortia()

    def test_a_file_s_rows_as_issues(self):
        found, errors = issues.read_import(self.ROWS)
        self.assertEqual(errors, [])
        self.assertEqual(found[0], {"status": "understood", "fields": {
            "title": "APA grounding", "consortium": APA, "impacts": ["Design"], "responsible": "", "description": "Large floating metal pieces.",
            "links": [{"label": "Tie bar", "url": "https://edms.example/1"}, {"label": "", "url": "https://edms.example/2"}]}})
        self.assertEqual((found[1]["status"], found[1]["fields"]["consortium"], found[1]["fields"]["impacts"]), ("discussion", DAQ, ["Design", "Production"]))
        self.assertEqual((found[2]["status"], found[2]["fields"]["consortium"]), ("completed", "other"))

    def test_every_fault_is_listed_with_its_line(self):
        _, errors = issues.read_import([{"consortium": "DSS", "title": "x", "status": "Almost completed", "impacts": "Cost"},
                                        {"consortium": "FD DAQ", "title": " ", "links": "ftp://x"}])
        self.assertEqual(len(errors), 5)
        self.assertTrue(errors[0].startswith("line 2: no consortium named 'DSS' — one of: fd daq, fd-hd apa, fd-hd hvs, fd-vd pds, others"))
        self.assertEqual(errors[1:], ["line 2: an impact that is none of Design, Production, Shipping, Installation", "line 2: no status 'Almost completed'",
                                      "line 3: no title", "line 3: a link that does not start with http:// or https://"])

    def test_opened_as_of_the_day_and_a_second_reading_adds_nothing(self):
        found, _ = issues.read_import(self.ROWS)
        day = date(2026, 11, 16)
        self.assertEqual(issues.import_issues(found, "anselmo", day), (3, 0))
        a = Issue.objects.get(title="APA grounding")
        self.assertEqual((a.status, a.opened_by, a.consortium, [(e.status, e.date, e.by) for e in a.events.all()]),
                         ("understood", "anselmo", APA, [("understood", day, "anselmo")]))
        self.assertEqual(issues.thread(a)["opened"]["status"]["label"], "Almost understood")
        self.assertEqual(Issue.objects.get(title="Several, including material").status, "completed")
        self.assertEqual(issues.import_issues(found, "anselmo", day), (0, 3))
        self.assertEqual(Issue.objects.count(), 3)
        # the same title in another consortium is another issue
        self.assertEqual(issues.import_issues([{"fields": {**found[0]["fields"], "consortium": HVS}, "status": "discussion"}], "anselmo", day), (1, 0))

    def test_the_command_reads_a_csv_and_opens_nothing_from_a_file_with_a_fault(self):
        import csv
        import io
        import tempfile

        from django.core.management import call_command
        from django.core.management.base import CommandError

        def run(rows, *args):
            with tempfile.NamedTemporaryFile("w", suffix=".csv", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=issues.IMPORT_COLUMNS)
                w.writeheader()
                w.writerows(rows)
                f.flush()
                out = io.StringIO()
                call_command("import_issues", f.name, *args, stdout=out)
                return out.getvalue()

        self.assertIn("3 issues read, none opened (--dry-run).", run(self.ROWS, "--by", "anselmo", "--date", "2026-11-16", "--dry-run"))
        self.assertEqual(Issue.objects.count(), 0)
        with self.assertRaisesMessage(CommandError, "Nothing opened:\nline 3: no consortium named 'DSS'"):
            run(self.ROWS[:1] + [{"consortium": "DSS", "title": "x"}], "--by", "anselmo", "--date", "2026-11-16")
        self.assertEqual(Issue.objects.count(), 0)
        self.assertIn("3 issues opened as of 2026-11-16, 0 already there.", run(self.ROWS, "--by", "fnal:anselmo", "--date", "2026-11-16"))
        self.assertEqual(set(Issue.objects.values_list("opened_by", flat=True)), {"anselmo"})
        self.assertIn("0 issues opened as of 2026-11-16, 3 already there.", run(self.ROWS, "--by", "anselmo", "--date", "2026-11-16"))
        with self.assertRaisesMessage(CommandError, "--date is today or before."):
            run(self.ROWS, "--by", "anselmo", "--date", (TODAY + timedelta(days=1)).isoformat())
        with self.assertRaisesMessage(CommandError, "--date is a day, YYYY-MM-DD."):
            run(self.ROWS, "--by", "anselmo", "--date", "16/11/2026")


class TimelineTest(TestCase):
    """#271: the bars. Today is the 16th of a month, so the axis starts 60 days back at a month's first day."""

    def setUp(self):
        _consortia()
        self.today = date(2026, 12, 16)
        self.t0 = date(2026, 10, 1)
        self.span = (self.today - self.t0).days * 1.04

    def _x(self, d) -> str:
        return f"{(d - self.t0).days / self.span * 100:.2f}"

    def _rows(self, state="all"):
        rows = issues.search(state, sort="old", today=self.today)["rows"]
        return rows, issues.timeline(rows, self.today)

    def test_a_stretch_per_open_status_the_last_to_today(self):
        i = issues.open_issue(_fields(), "u", day=date(2026, 10, 17))
        issues.set_status(i, "investigation", "u", day=date(2026, 11, 6))
        issues.set_status(i, "solution", "u", day=date(2026, 12, 1))
        rows, chart = self._rows()
        segs = rows[0]["bar"]["segs"]
        self.assertEqual([(s["key"], s["x"], s["start"], s["end"]) for s in segs],
                         [("discussion", self._x(date(2026, 10, 17)), True, False), ("investigation", self._x(date(2026, 11, 6)), False, False),
                          ("solution", self._x(date(2026, 12, 1)), False, True)])
        self.assertEqual(segs[0]["title"], "Needs discussion · Oct 17, 2026 – Nov 6, 2026 · 20 d")
        self.assertEqual(segs[2]["title"], "Solution found · Dec 1, 2026 – today · 15 d")
        # the stretches meet, and the last ends at today
        self.assertAlmostEqual(float(segs[0]["x"]) + float(segs[0]["w"]), float(segs[1]["x"]), places=1)
        self.assertAlmostEqual(float(segs[2]["x"]) + float(segs[2]["w"]), float(chart["today"]), places=1)
        self.assertEqual((rows[0]["bar"]["marks"], rows[0]["bar"]["gaps"], rows[0]["took"]), ([], [], "open 2 mo"))
        self.assertEqual((chart["median"], chart["n_closed"]), ("", 0))

    def test_a_closing_is_a_mark_and_a_reopened_issue_goes_on_after_a_gap(self):
        i = issues.open_issue(_fields(), "u", day=date(2026, 10, 5))
        issues.set_status(i, "completed", "u", day=date(2026, 10, 25))
        issues.set_status(i, "understood", "u", day=date(2026, 11, 14))
        issues.set_status(i, "not_issue", "u", day=date(2026, 12, 4))
        rows, chart = self._rows()
        bar = rows[0]["bar"]
        self.assertEqual([(s["key"], s["start"], s["end"]) for s in bar["segs"]], [("discussion", True, True), ("understood", True, True)])
        self.assertEqual([(m["x"], m["state"], m["title"]) for m in bar["marks"]],
                         [(self._x(date(2026, 10, 25)), "done", "Completed · Oct 25, 2026"), (self._x(date(2026, 12, 4)), "not", "Not an issue · Dec 4, 2026")])
        self.assertEqual([(g["x"], g["title"]) for g in bar["gaps"]],
                         [(self._x(date(2026, 10, 25)), "Completed · Oct 25, 2026 – Nov 14, 2026 · 20 d")])
        # closed: from its opening to its last closing
        self.assertEqual((rows[0]["took"], chart["median"], chart["n_closed"]), ("2 mo", "2 mo", 1))

    def test_an_issue_opened_today_has_a_bar_and_a_status_held_for_no_day_none(self):
        i = issues.open_issue(_fields(), "u", day=self.today)
        j = issues.open_issue(_fields(), "u", day=date(2026, 11, 1))
        issues.set_status(j, "investigation", "u", day=date(2026, 11, 1))                  # the same day as its opening
        rows, _ = self._rows()
        by = {r["issue"].pk: r for r in rows}
        self.assertEqual([(s["key"], s["w"]) for s in by[i.pk]["bar"]["segs"]], [("discussion", "0.00")])
        self.assertEqual([s["key"] for s in by[j.pk]["bar"]["segs"]], ["investigation"])
        self.assertEqual(by[i.pk]["took"], "open 0 d")

    def test_the_axis_a_line_a_month_from_the_first_issue_s_month_and_today_s(self):
        issues.open_issue(_fields(), "u", day=date(2026, 10, 17))
        _, chart = self._rows()
        self.assertEqual(chart["ticks"], [{"x": "0.00", "label": "Oct 2026"}, {"x": self._x(date(2026, 11, 1)), "label": "Nov"},
                                          {"x": self._x(date(2026, 12, 1)), "label": "Dec"}])
        self.assertEqual(chart["today"], self._x(self.today))
        self.assertEqual(chart["grid"].count("no-repeat"), 4)                               # today's line and the three months'
        self.assertIsNone(issues.timeline([], self.today))
        # over a long time the months keep their lines and the labels thin out: a quarter, then a year
        issues.open_issue(_fields(), "u", day=date(2025, 2, 10))
        _, chart = self._rows()
        self.assertEqual([t["label"] for t in chart["ticks"] if t["label"]],
                         ["Feb 2025", "Apr", "Jul", "Oct", "Jan 2026", "Apr", "Jul", "Oct"])
        self.assertEqual(len(chart["ticks"]), 23)

    def test_the_median_of_the_closed_rows(self):
        for n in (10, 30, 100):
            i = issues.open_issue(_fields(), "u", day=self.today - timedelta(days=n + 5))
            issues.set_status(i, "completed", "u", day=self.today - timedelta(days=5))
        issues.open_issue(_fields(), "u", day=self.today - timedelta(days=50))
        _, chart = self._rows()
        self.assertEqual((chart["median"], chart["n_closed"]), ("30 d", 3))
        i = issues.open_issue(_fields(), "u", day=self.today - timedelta(days=75))
        issues.set_status(i, "completed", "u", day=self.today - timedelta(days=5))
        _, chart = self._rows()
        self.assertEqual((chart["median"], chart["n_closed"]), ("50 d", 4))                # of 30 and 70


class StatusDeletedTest(TestCase):
    """Chao 2026-12-21: an issue closed and then reopened — the closing "will show on the timeline which mess up the reports …
    allow deleting a previous status?" A status deleted counts no more; its line stays to say so."""

    def setUp(self):
        _consortia()
        self.d = lambda n: TODAY - timedelta(days=n)
        self.i = issues.open_issue(_fields(), "anselmo", day=self.d(30))
        issues.set_status(self.i, "solution", "anselmo", day=self.d(20))
        self.closing = issues.add(self.i, "bo", text="done, I think", status="completed", day=self.d(10))
        self.reopening = issues.add(self.i, "anselmo", status="solution", day=self.d(5))
        self.first = self.i.events.order_by("pk").first()

    def test_the_status_goes_and_the_line_keeps_what_it_was(self):
        self.assertTrue(issues.delete_status(self.closing, "chaoz"))
        self.closing.refresh_from_db()
        self.assertEqual((self.closing.status, self.closing.status_deleted, self.closing.status_deleted_by, self.closing.text),
                         ("", "completed", "chaoz", "done, I think"))                       # the comment that came with it stays
        self.assertIsNotNone(self.closing.status_deleted_at)
        self.assertFalse(issues.delete_status(self.closing, "chaoz"))                      # no status left on it
        self.assertFalse(issues.delete_status(self.first, "chaoz"))                        # an issue keeps its first
        self.assertEqual(Issue.objects.get(pk=self.i.pk).status, "solution")

    def test_the_issue_s_status_is_the_latest_left(self):
        issues.set_status(self.i, "completed", "anselmo")
        last = self.i.events.exclude(status="").last()
        self.assertEqual(Issue.objects.get(pk=self.i.pk).status, "completed")
        issues.delete_status(last, "anselmo")
        self.assertEqual(Issue.objects.get(pk=self.i.pk).status, "solution")
        issues.delete_status(self.reopening, "anselmo")                                    # back to the closing before it
        self.assertEqual(Issue.objects.get(pk=self.i.pk).status, "completed")

    def test_the_timeline_has_one_stretch_and_no_closing(self):
        def bar():
            rows = issues.search("all", "", "", "", "", "", "", today=TODAY)["rows"]
            issues.timeline(rows, today=TODAY)
            return rows[0]["bar"], rows[0]["took"]
        before, _ = bar()
        self.assertEqual((len(before["marks"]), len(before["gaps"]), [g["key"] for g in before["segs"]]), (1, 1, ["discussion", "solution", "solution"]))
        issues.delete_status(self.closing, "chaoz")
        after, took = bar()
        self.assertEqual((after["marks"], after["gaps"]), ([], []))
        self.assertEqual([(g["key"], g["start"], g["end"]) for g in after["segs"]], [("discussion", True, False), ("solution", False, True)])
        self.assertIn(" – today · ", after["segs"][1]["title"])                             # Solution found from its first day to today
        self.assertEqual(took, "open 30 d")

    def test_the_thread_says_it_and_passes_over_the_status_it_had_already(self):
        issues.delete_status(self.closing, "chaoz")
        lines = issues.thread(self.i)["lines"]
        self.assertEqual([(l["status"] and l["status"]["key"], l.get("verb"), l["gone"] and (l["gone"]["status"]["key"], l["gone"]["by"]), l["text"])
                          for l in lines],
                         [("solution", "set", None, ""), (None, None, ("completed", "chaoz"), "done, I think"), (None, None, None, "")])   # the reopening: no change to say

    def test_the_export_s_thread_leaves_the_line_out_unless_it_has_a_comment(self):
        rows = issues.search("all", "", "", "", "", "", "")["rows"]
        self.assertEqual(len(issues.thread_rows(rows)), 4)
        issues.delete_status(self.reopening, "chaoz")
        self.assertEqual([r[4:] for r in issues.thread_rows(rows)], [["Needs discussion", ""], ["Solution found", ""], ["Completed", "done, I think"]])
        issues.delete_status(self.closing, "chaoz")
        self.assertEqual([r[4:] for r in issues.thread_rows(rows)], [["Needs discussion", ""], ["Solution found", ""], ["", "done, I think"]])


class ThreadTest(TestCase):
    def test_the_lines_in_order_of_date_with_what_each_status_did(self):
        i = issues.open_issue(_fields(), "anselmo", day=TODAY - timedelta(days=30))
        issues.add(i, "bo", text="a word")
        issues.set_status(i, "completed", "anselmo")
        issues.set_status(i, "solution", "bo", day=TODAY - timedelta(days=10))      # entered last, dated before the two of today
        t = issues.thread(i)
        self.assertEqual((t["opened"]["by"], t["opened"]["date"], t["opened"]["status"], t["opened"]["late"], t["n_comments"]),
                         ("anselmo", TODAY - timedelta(days=30), None, TODAY, 1))
        self.assertEqual([(ln["text"], ln["status"] and ln["status"]["key"], ln.get("verb"), ln["late"]) for ln in t["lines"]],
                         [("", "solution", "set", TODAY), ("a word", None, None, None), ("", "completed", "closed", None)])
        issues.add(i, "bo", text="not yet", status="investigation")
        last = issues.thread(i)["lines"][-1]
        self.assertEqual((last["text"], last["status"]["label"], last["verb"]), ("not yet", "Under investigation", "reopened"))

    def test_an_issue_opened_with_a_status_of_its_own_says_so(self):
        i = issues.open_issue(_fields(), "anselmo", status="understood")
        self.assertEqual(issues.thread(i)["opened"]["status"]["label"], "Almost understood")
        self.assertEqual(issues.thread(i)["lines"], [])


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

    def _page(self, i) -> str:
        return self.client.get(f"/hw/issues/{i.pk}/").content.decode()

    # the list

    def test_issues_is_in_the_top_menu_after_installation(self):
        html = self.client.get("/hw/issues/").content.decode()
        self.assertIn('<a class="eh-nav-item active" href="/hw/issues/">Issues</a>', html)
        self.assertLess(html.index(">Installation</a>"), html.index(">Issues</a>"))
        self.assertLess(html.index(">Issues</a>"), html.index(">Shipments</a>"))
        self.assertIn("<b>No issues yet</b>", html)

    def test_the_list_is_github_s_a_row_an_issue_not_a_folded_table(self):
        a = self._open(responsible="bo", impacts=["Production", "Design"])
        issues.add(a, "bo", text="one")
        html = self.client.get("/hw/issues/").content.decode()
        self.assertNotIn("ps-table", html)
        self.assertNotIn("psTree", html)
        self.assertIn('<a href="/hw/issues/" aria-current="true">', html)                    # Open, picked
        self.assertIn('Open <span class="n">1</span>', html)
        self.assertIn('Closed <span class="n">0</span>', html)
        self.assertIn(f'<a class="gi-title" href="/hw/issues/{a.pk}/">Varistor cracking in cold</a> '
                      '<span class="gi-chip st-discussion">Needs discussion</span> <span class="gi-chip cons">FD-HD HVS</span>'
                      ' <span class="gi-chip">Production</span> <span class="gi-chip">Design</span>', html)
        self.assertIn(f"#{a.pk} · anselmo opened on {TODAY:%b} {TODAY.day}, {TODAY.year}</div>", html)
        self.assertIn('<span class="gi-av" title="Responsible: bo">BO</span>', html)
        self.assertIn('title="1 comment"', html)
        self.assertIn('<svg class="gi-ico open"', html)
        self.assertIn('href="/hw/issues/new/">New issue</a>', html)

    def test_closed_issues_are_under_closed(self):
        a, b = self._open(title="Open one"), self._open(title="Done one")
        issues.set_status(b, "completed", "anselmo")
        html = self.client.get("/hw/issues/").content.decode()
        self.assertIn("Open one", html)
        self.assertNotIn("Done one", html)
        self.assertIn('<a href="/hw/issues/?state=closed">', html)
        html = self.client.get("/hw/issues/?state=closed").content.decode()
        self.assertIn("Done one", html)
        self.assertNotIn("Open one", html)
        self.assertIn('<a href="/hw/issues/?state=closed" aria-current="true">', html)
        self.assertIn('<span class="gi-chip st-completed">Completed</span>', html)
        self.assertIn(f" · closed on {TODAY:%b} {TODAY.day}, {TODAY.year}</div>", html)
        self.assertIn('<svg class="gi-ico done"', html)

    def test_the_menus_filter_through_the_address(self):
        a = self._open(title="Of HVS", responsible="bo")
        b = self._open(title="Of APA", consortium=APA, impacts=["Design"])
        html = self.client.get("/hw/issues/").content.decode()
        for title in ("Consortium", "Impact", "Status", "Responsible", "Group", "Sort", "Export"):
            self.assertIn(f"<summary>{title}</summary>", html)
        self.assertIn(f'<a href="/hw/issues/?c={APA}"><span class="ck"></span>FD-HD APA</a>', html)
        self.assertIn('<a href="/hw/issues/?status=investigation"><span class="ck"></span>Under investigation</a>', html)
        self.assertNotIn(">Completed</a>", html)                                             # a closed status is the Closed tab's
        self.assertIn('<a href="/hw/issues/?who=bo"><span class="ck"></span>bo</a>', html)
        self.assertNotIn("Clear the search", html)
        html = self.client.get(f"/hw/issues/?c={APA}&sort=old").content.decode()
        self.assertIn("Of APA", html)
        self.assertNotIn("Of HVS", html)
        self.assertIn('<details class="gi-menu on"><summary>Consortium</summary>', html)
        # the picked one ticked, and picking it again takes it off — the other choices kept
        self.assertIn('<a href="/hw/issues/?sort=old" aria-current="true"><span class="ck">&#10003;</span>FD-HD APA</a>', html)
        self.assertIn(f'<a href="/hw/issues/?c={APA}&amp;impact=Design&amp;sort=old"><span class="ck"></span>Design</a>', html)
        self.assertIn(f'<a href="/hw/issues/?state=closed&amp;c={APA}&amp;sort=old">', html)  # the Closed tab keeps the filters
        self.assertIn('<a class="gi-clear" href="/hw/issues/?sort=old">', html)             # clearing keeps the order, the tab, the view
        self.assertIn('Open <span class="n">1</span>', html)
        self.assertIn(f'<input type="hidden" name="c" value="{APA}">', html)                 # the search keeps them too
        # a status of the other tab is dropped
        self.assertIn("Of HVS", self.client.get("/hw/issues/?status=completed").content.decode())

    def test_all_lists_the_open_and_the_closed(self):
        a, b = self._open(title="Open one"), self._open(title="Done one")
        issues.set_status(b, "completed", "anselmo")
        html = self.client.get("/hw/issues/").content.decode()
        self.assertIn('<a href="/hw/issues/?state=all">All</a>', html)
        html = self.client.get("/hw/issues/?state=all").content.decode()
        self.assertIn("Open one", html)
        self.assertIn("Done one", html)
        self.assertIn('<a href="/hw/issues/?state=all" aria-current="true">All</a>', html)
        self.assertEqual(html.count(" · closed on "), 1)                                     # the closed one's row alone
        self.assertIn(">Completed</a>", html)                                                # every status in the menu
        self.assertIn(">Under investigation</a>", html)

    def test_group_by_consortium_puts_a_heading_over_each_in_the_list(self):
        self._open(title="Of APA", consortium=APA)
        self._open(title="Of HVS one")
        self._open(title="Of HVS two")
        html = self.client.get("/hw/issues/").content.decode()
        self.assertIn('<a href="/hw/issues/?g=c"><span class="ck"></span>Consortium</a>', html)
        self.assertNotIn('<div class="gi-grp">', html)
        html = self.client.get("/hw/issues/?g=c").content.decode()
        self.assertIn('<div class="gi-grp">FD-HD HVS <span class="n">2</span></div>', html)
        self.assertIn('<div class="gi-grp">FD-HD APA <span class="n">1</span></div>', html)
        self.assertLess(html.index("FD-HD HVS <span"), html.index("Of HVS two"))            # the production page's order, newest first within
        self.assertLess(html.index("Of HVS two"), html.index("Of HVS one"))
        self.assertLess(html.index("Of HVS one"), html.index("FD-HD APA <span"))
        self.assertIn('<details class="gi-menu on"><summary>Group</summary>', html)
        self.assertIn('<a href="/hw/issues/" aria-current="true"><span class="ck">&#10003;</span>Consortium</a>', html)   # picked again: off
        self.assertNotIn('class="gi-clear"', html)                                           # a grouping is no filter

    def test_the_timeline_draws_the_list_s_issues_as_bars(self):
        a = self._open(title="Of HVS", responsible="bo")
        b = self._open(title="Of APA", consortium=APA)
        issues.set_status(a, "investigation", "anselmo")
        issues.set_status(b, "completed", "anselmo")
        html = self.client.get("/hw/issues/").content.decode()
        self.assertIn('<span class="gi-view"><a href="/hw/issues/" aria-current="true">List</a><a href="/hw/issues/?v=timeline">Timeline</a></span>', html)
        self.assertNotIn('<table class="gi-tl"', html)
        html = self.client.get("/hw/issues/?v=timeline").content.decode()
        self.assertIn('<a href="/hw/issues/?v=timeline" aria-current="true">Timeline</a>', html)
        self.assertNotIn('class="gi-row"', html)
        self.assertIn('<table class="gi-tl" style="--gi-grid: repeating-linear-gradient(', html)
        self.assertIn(f'<span class="num">#{a.pk}</span><a href="/hw/issues/{a.pk}/" title="Of HVS">Of HVS</a>'
                      '<span class="gi-av" title="Responsible: bo">BO</span>', html)
        self.assertIn('<i class="gi-seg st-investigation start end" style="left:', html)
        self.assertIn('<td class="gi-took">open 0 d</td>', html)
        self.assertNotIn("Of APA", html)                                                     # the Open tab's issues
        self.assertNotIn("Median time to close", html)
        self.assertIn('<span><i class="gi-seg st-discussion"></i>Needs discussion</span>', html)   # the key
        # the tabs, the menus and the search keep the view
        self.assertIn('<a href="/hw/issues/?state=closed&amp;v=timeline">', html)
        self.assertIn(f'<a href="/hw/issues/?c={APA}&amp;v=timeline">', html)
        self.assertIn('<input type="hidden" name="v" value="timeline">', html)
        html = self.client.get("/hw/issues/?state=all&v=timeline&g=c").content.decode()
        self.assertIn('<tr class="gi-grp"><th colspan="3">FD-HD APA <span class="n">1</span></th></tr>', html)
        self.assertIn('<span class="gi-mark" style="left:', html)
        self.assertIn(f'title="Completed · {TODAY:%b} {TODAY.day}, {TODAY.year}"', html)
        self.assertIn("Median time to close: <b>0 d</b> · 1 closed issue shown", html)
        html = self.client.get(f"/hw/issues/?v=timeline&c={DAQ}&state=all").content.decode()   # nothing to draw
        self.assertIn("<b>No results</b>", html)
        self.assertNotIn('<table class="gi-tl"', html)

    def test_the_export_is_the_list_as_filtered(self):
        import io

        import openpyxl
        a = self._open(title="Of HVS", description="in the cold test")
        b = self._open(title="Of APA", consortium=APA)
        issues.set_status(b, "completed", "anselmo")
        issues.add(a, "bo", text="a word")
        html = self.client.get(f"/hw/issues/?state=all&c={HVS}&v=timeline&g=c&sort=old").content.decode()
        # the menu's files take the tab, the filters and the order — not the view or the grouping
        self.assertIn(f'<a href="/hw/issues/export.csv?state=all&amp;c={HVS}&amp;sort=old"><span class="ck"></span>.csv</a>', html)
        self.assertIn(f'<a href="/hw/issues/export.xlsx?state=all&amp;c={HVS}&amp;sort=old"><span class="ck"></span>.xlsx</a>', html)
        self.assertIn('<a href="/hw/issues/export.csv"><span class="ck"></span>.csv</a>', self.client.get("/hw/issues/").content.decode())
        r = self.client.get("/hw/issues/export.csv")
        self.assertEqual(r["Content-Type"], "text/csv; charset=utf-8")
        self.assertEqual(r["Content-Disposition"], f'attachment; filename="Issues_open_{TODAY:%Y-%m-%d}.csv"')
        text = r.content.decode("utf-8-sig")
        self.assertIn("Of HVS", text)
        self.assertNotIn("Of APA", text)                                                     # the Open tab's
        text = self.client.get(f"/hw/issues/export.csv?state=all&c={APA}").content.decode("utf-8-sig")
        self.assertEqual(len(text.splitlines()), 2)
        self.assertIn(f"{b.pk},Of APA,FD-HD APA,FD-HD,Production,Completed,Closed,", text)
        self.assertEqual(len(self.client.get("/hw/issues/export.csv?q=cold").content.decode("utf-8-sig").splitlines()), 2)
        r = self.client.get("/hw/issues/export.xlsx?state=all")
        self.assertEqual(r["Content-Disposition"], f'attachment; filename="Issues_all_{TODAY:%Y-%m-%d}.xlsx"')
        wb = openpyxl.load_workbook(io.BytesIO(r.content))
        self.assertEqual((wb["Issues"].max_row, wb["Thread"].max_row), (3, 5))               # two issues; two openings, a closing, a comment
        self.assertEqual(self.client.get("/hw/issues/export.pdf").status_code, 404)
        self.assertEqual(self.client.get("/hw/dev/issues/export.csv").status_code, 200)

    def test_the_footer_does_not_name_the_repository(self):
        html = self.client.get("/hw/issues/").content.decode()
        self.assertNotIn("github.com/BNLIF", html)
        self.assertNotIn("Report an issue", html)

    def test_the_search_finds_words_and_says_when_nothing_matches(self):
        self._open(title="Varistor cracking", description="in the cold test")
        self.assertIn("Varistor cracking", self.client.get("/hw/issues/?q=cold").content.decode())
        html = self.client.get("/hw/issues/?q=warm").content.decode()
        self.assertIn("<b>No results</b>", html)
        self.assertIn('name="q" value="warm"', html)

    # the form

    def test_any_login_opens_an_issue(self):
        r = self.client.post("/hw/issues/new/", {"title": "Varistor cracking in cold", "consortium": HVS,
                                                 "impacts": ["Production"], "description": "**80%** cracked"})
        i = Issue.objects.get()
        self.assertRedirects(r, f"/hw/issues/{i.pk}/")
        self.assertEqual((i.title, i.consortium, i.impacts, i.status, i.opened_by),
                         ("Varistor cracking in cold", HVS, ["Production"], "discussion", "anselmo"))
        self.assertEqual(i.events.count(), 1)

    def test_a_form_with_something_wrong_comes_back_as_typed(self):
        r = self.client.post("/hw/issues/new/", {"title": "T", "consortium": "Z00100299999", "description": "kept text",
                                                 "impacts": ["Design"]})
        self.assertEqual(r.status_code, 200)
        html = r.content.decode()
        self.assertIn("Pick the consortium from the list.", html)
        self.assertIn(">kept text</textarea>", html)
        self.assertIn('value="Design" checked', html)
        self.assertEqual(Issue.objects.count(), 0)

    def test_the_form_offers_the_production_page_s_consortia_by_detector_and_the_people(self):
        HwdbPerson.objects.create(user_id=7, username="bo", full_name="Bo Li", roles=[], active=True, synced_at=timezone.now())
        html = self.client.get("/hw/issues/new/").content.decode()
        self.assertIn('<select id="gi-cons" name="consortium" required><option value=""></option>'
                      f'<optgroup label="FD-HD"><option value="{HVS}">FD-HD HVS</option><option value="{APA}">FD-HD APA</option></optgroup>'
                      f'<optgroup label="FD-VD"><option value="{PDS}">FD-VD PDS</option></optgroup>'
                      f'<optgroup label="FD-HD and FD-VD"><option value="{DAQ}">FD DAQ</option></optgroup>'
                      '<option value="other">Others</option></select>', html)
        self.assertIn('<script id="gi-people-data" type="application/json">[["bo", "Bo Li"]]</script>', html)   # #274: HWDB's active people, as the Explorer has them
        self.assertIn('data-tab="preview"', html)                                            # the description's Write / Preview box
        self.assertIn('<textarea name="description"', html)

    def test_a_new_issue_s_status_is_picked_on_the_form(self):
        html = self.client.get("/hw/issues/new/").content.decode()
        self.assertIn('<select id="gi-status" name="status"><option value="discussion" selected>Needs discussion</option><option value="investigation">', html)
        self.assertIn('<option value="not_issue">Not an issue</option></select>', html)
        for picked, opened in (("understood", "understood"), ("completed", "completed"), ("", "discussion"), ("nonsense", "discussion")):
            self.client.post("/hw/issues/new/", {"title": f"as {picked or 'none'}", "consortium": HVS, "status": picked})
            i = Issue.objects.get(title=f"as {picked or 'none'}")
            self.assertEqual((i.status, [e.status for e in i.events.all()]), (opened, [opened]))
        self.assertIn(' as <span class="gi-chip st-understood">Almost understood</span>', self._page(Issue.objects.get(title="as understood")))
        # a form with something wrong keeps what was picked; an issue being edited has no status on its form
        html = self.client.post("/hw/issues/new/", {"title": "", "consortium": HVS, "status": "solution"}).content.decode()
        self.assertIn('<option value="solution" selected>Solution found</option>', html)
        i = self._open()
        self.assertNotIn('id="gi-status"', self.client.get(f"/hw/issues/{i.pk}/edit/").content.decode())
        self.client.post(f"/hw/issues/{i.pk}/edit/", {"title": "T", "consortium": HVS, "status": "completed"})
        self.assertEqual(Issue.objects.get(pk=i.pk).status, "discussion")

    def test_a_status_is_deleted_from_its_line(self):
        i = self._open(responsible="chaoz")
        issues.set_status(i, "completed", "anselmo", day=TODAY - timedelta(days=3))
        issues.set_status(i, "investigation", "anselmo")
        first, closing, reopening = i.events.order_by("pk")
        delete = lambda e: f'<form method="post" action="/hw/issues/{i.pk}/date/{e.pk}/" data-confirm="Delete this status from the issue’s history?">'
        html = self._page(i)
        self.assertIn(delete(closing), html)
        self.assertIn(delete(reopening), html)
        self.assertNotIn(delete(first), html)                                                # an issue keeps its first
        r = self.client.post(f"/hw/issues/{i.pk}/date/{first.pk}/", {"delete": "1"}, follow=True)
        self.assertIn("An issue keeps its first status.", r.content.decode())
        r = self.client.post(f"/hw/issues/{i.pk}/date/{closing.pk}/", {"delete": "1"})
        self.assertEqual(r["Location"], f"/hw/issues/{i.pk}/#e{closing.pk}")
        html = self._page(i)
        day = TODAY - timedelta(days=3)
        self.assertIn(f'<span>The status <span class="gi-chip st-completed">Completed</span> of {day:%b} {day.day}, {day.year}, set by <b>anselmo</b>, '
                      f'was deleted by <b>anselmo</b> on {TODAY:%b} {TODAY.day}, {TODAY.year}</span>', html)
        self.assertNotIn("closed this as", html)
        self.assertNotIn("reopened this as", html)
        self.assertIn('set the status to <span class="gi-chip st-investigation">Under investigation</span>', html)
        self.assertNotIn(delete(closing), html)
        self.assertEqual(self.client.post(f"/hw/issues/{i.pk}/date/{closing.pk}/", {"delete": "1"}).status_code, 404)   # no status there now
        # the responsible may; a login that is neither may not, and sees no control
        self.client.force_login(self.other)
        self.assertIn(delete(reopening), self._page(i))
        i.responsible = ""
        i.save()
        self.assertNotIn(delete(reopening), self._page(i))
        self.assertEqual(self.client.post(f"/hw/issues/{i.pk}/date/{reopening.pk}/", {"delete": "1"}).status_code, 403)
        self.assertEqual(Issue.objects.get(pk=i.pk).status, "investigation")

    def test_the_first_box_has_edit_before_its_edit_date(self):
        # Chao 2026-12-21: where one used to GitHub looks for it; the one at the top of the page stays
        i = self._open(responsible="chaoz")
        edit, top = f'<a class="gi-link" href="/hw/issues/{i.pk}/edit/">Edit</a>', f'<a class="gi-btn" href="/hw/issues/{i.pk}/edit/">Edit</a>'
        html = self._page(i)
        self.assertIn(top, html)
        self.assertRegex(html, re.escape(f'<span class="tag">Author</span><span class="gi-cact">{edit}') + r'\s*<details class="gi-redate"><summary class="gi-link">Edit date</summary>')
        self.assertEqual(html.count(edit), 1)                                                # the first box alone
        self.client.force_login(self.other)                                                  # the responsible: the date, not the fields
        html = self._page(i)
        self.assertRegex(html, r'<span class="tag">Author</span><span class="gi-cact">\s*<details class="gi-redate">')
        self.assertNotIn(edit, html)
        i.responsible = ""
        i.save()
        self.assertIn('<span class="tag">Author</span></div>', self._page(i))                # neither: no control

    def test_a_text_has_the_buttons_that_write_its_markdown(self):
        # Chao 2026-12-21: GitHub's buttons over the text; what they write is the browser's work (a spike outside the suite)
        i = self._open(description="First.")
        issues.add(i, "anselmo", text="mine")
        kinds = ["heading", "bold", "italic", "quote", "code", "link", "bullets", "numbers"]
        for address, boxes in (("/hw/issues/new/", 1), (f"/hw/issues/{i.pk}/", 2)):           # the description; the comment box and my comment's own
            html = self.client.get(address).content.decode()
            self.assertEqual(html.count('<div class="gi-tools" role="toolbar" aria-label="Formatting">'), boxes)
            for kind in kinds:
                self.assertEqual(html.count(f'<button type="button" data-md="{kind}" title="'), boxes, kind)
            self.assertEqual(html.count('<button type="button" data-md="'), boxes * len(kinds))   # and no other: no task list, which the page would not draw
            self.assertIn(".gi-ed textarea[hidden] { display: none; }", html)                  # Preview only shows
            self.assertIn('ed.querySelector(".gi-tools").hidden = on;', html)

    def test_an_issue_keeps_a_consortium_no_longer_on_the_production_page_until_it_is_changed(self):
        i = self._open(consortium=CE)
        html = self.client.get(f"/hw/issues/{i.pk}/edit/").content.decode()
        self.assertIn(f'<option value="{CE}" selected>{CE}</option>', html)
        self.assertEqual(self.client.post(f"/hw/issues/{i.pk}/edit/", {"title": "Kept", "consortium": CE}).status_code, 302)
        self.assertEqual(self.client.post("/hw/issues/new/", {"title": "New", "consortium": CE}).status_code, 200)   # not offered to a new one
        self.assertEqual(Issue.objects.count(), 1)

    def test_the_preview_is_the_page_s_own_markdown(self):
        r = self.client.post("/hw/issues/preview/", {"text": "**bold** <script>x</script>"})
        self.assertEqual(r.status_code, 200)
        self.assertIn("<strong>bold</strong> &lt;script&gt;", r.content.decode())
        self.assertEqual(self.client.get("/hw/issues/preview/").status_code, 405)

    # an issue's page

    def test_the_page_has_the_title_the_state_the_description_and_the_fields_beside(self):
        i = self._open(description="**80%** cracked", responsible="bo", links=[{"label": "Talk", "url": "https://indico.example/1"}])
        html = self._page(i)
        self.assertIn(f'<h1>Varistor cracking in cold <span class="num">#{i.pk}</span></h1>', html)
        self.assertIn('<span class="gi-state open">', html)
        self.assertIn(f"<b>anselmo</b> opened on {TODAY:%b} {TODAY.day}, {TODAY.year} · 0 comments</span>", html)
        self.assertIn("<strong>80%</strong> cracked", html)
        self.assertIn('<section><h3>Status</h3><span class="gi-chip st-discussion">Needs discussion</span></section>', html)
        self.assertIn('<span class="gi-av">BO</span>bo</span>', html)
        self.assertIn('<section><h3>Consortium</h3><span class="gi-chip cons">FD-HD HVS</span></section>', html)
        self.assertIn('<span class="gi-chip">Production</span>', html)
        self.assertIn('<a href="https://indico.example/1" target="_blank" rel="noopener">Talk</a>', html)
        self.assertNotIn("set the status to", html)                                          # the opening is the first box, not a line
        self.assertIn("No description provided.", self._page(self._open()))

    def test_the_opener_edits_and_sets_the_status_from_the_comment_box(self):
        i = self._open()
        html = self._page(i)
        self.assertIn(f'href="/hw/issues/{i.pk}/edit/">Edit</a>', html)
        self.assertIn(f'<form method="post" action="/hw/issues/{i.pk}/comment/" id="gi-newform">', html)
        self.assertIn('<input type="hidden" name="was" value="discussion">', html)
        self.assertIn(f'<input type="date" name="date" max="{TODAY.isoformat()}">', html)
        r = self.client.post(f"/hw/issues/{i.pk}/edit/", {"title": "Varistors", "consortium": DAQ, "responsible": "bo",
                                                         "link_label": ["Talk"], "link_url": ["https://indico.example/1"]})
        self.assertRedirects(r, f"/hw/issues/{i.pk}/")
        i.refresh_from_db()
        self.assertEqual((i.title, i.consortium, i.responsible, i.links, i.status, i.opened_by),
                         ("Varistors", DAQ, "bo", [{"label": "Talk", "url": "https://indico.example/1"}], "discussion", "anselmo"))
        self.assertEqual(i.events.count(), 1)             # an edit is no status change
        r = self.client.post(f"/hw/issues/{i.pk}/comment/", {"status": "solution", "was": "discussion", "text": ""})
        e = i.events.last()
        self.assertRedirects(r, f"/hw/issues/{i.pk}/#e{e.pk}", fetch_redirect_response=False)
        self.assertEqual((e.status, e.text, e.by), ("solution", "", "anselmo"))
        html = self._page(i)
        self.assertIn('<b>anselmo</b> set the status to <span class="gi-chip st-solution">Solution found</span> '
                      f"on {TODAY:%b} {TODAY.day}, {TODAY.year}</span>", html)
        r = self.client.post(f"/hw/issues/{i.pk}/comment/", {"status": "gone", "was": "solution"}, follow=True)
        self.assertIn("Pick the status from the list.", r.content.decode())
        self.assertEqual(i.events.count(), 2)

    def test_any_login_comments_and_the_thread_has_it(self):
        i = self._open()
        self.client.force_login(self.other)
        html = self._page(i)
        self.assertIn("Add a comment", html)
        self.assertNotIn('name="status"', html)                                              # no status select for a login that may not
        r = self.client.post(f"/hw/issues/{i.pk}/comment/", {"text": "seen at **CERN** too"})
        e = i.events.last()
        self.assertRedirects(r, f"/hw/issues/{i.pk}/#e{e.pk}", fetch_redirect_response=False)
        self.assertEqual((e.text, e.status, e.by), ("seen at **CERN** too", "", "chaoz"))
        html = self._page(i)
        self.assertIn(f'<div class="gi-line" id="e{e.pk}">', html)
        self.assertIn(f"<b>chaoz</b> commented on {TODAY:%b} {TODAY.day}, {TODAY.year}", html)
        self.assertIn("seen at <strong>CERN</strong> too", html)
        self.assertIn("· 1 comment</span>", html)
        # an empty one adds nothing
        r = self.client.post(f"/hw/issues/{i.pk}/comment/", {"text": "  "}, follow=True)
        self.assertIn("Nothing to add", r.content.decode())
        self.assertEqual(i.events.count(), 2)

    def test_a_comment_with_a_status_closes_and_reopens_as_github_s(self):
        i = self._open()
        self.client.post(f"/hw/issues/{i.pk}/comment/", {"text": "fixed by the vendor", "status": "completed", "was": "discussion"})
        html = self._page(i)
        self.assertIn('<span class="gi-state done">', html)
        self.assertIn("fixed by the vendor", html)
        self.assertIn('<span class="gi-dot done">', html)
        self.assertIn('<b>anselmo</b> closed this as <span class="gi-chip st-completed">Completed</span>', html)
        self.assertEqual(i.events.count(), 2)                                                # the two in one line
        self.client.post(f"/hw/issues/{i.pk}/comment/", {"status": "investigation", "was": "completed"})
        html = self._page(i)
        self.assertIn('<b>anselmo</b> reopened this as <span class="gi-chip st-investigation">Under investigation</span>', html)
        self.assertIn('<span class="gi-dot open">', html)

    def test_a_comment_does_not_set_back_a_status_another_login_set_meanwhile(self):
        i = self._open()
        issues.set_status(i, "solution", "bo")            # after this login's page was drawn with "discussion"
        self.client.post(f"/hw/issues/{i.pk}/comment/", {"text": "a word", "status": "discussion", "was": "discussion"})
        i.refresh_from_db()
        self.assertEqual((i.status, i.events.last().status), ("solution", ""))

    def test_a_status_with_a_past_date_sits_at_its_date_and_a_later_one_is_refused(self):
        i = self._open()
        past = TODAY - timedelta(days=12)
        self.client.post(f"/hw/issues/{i.pk}/comment/", {"status": "understood", "was": "discussion", "date": past.isoformat()})
        e = i.events.first()
        self.assertEqual((e.status, e.date), ("understood", past))
        i.refresh_from_db()
        self.assertEqual(i.status, "discussion")                                             # the opening, of today, is the later one
        html = self._page(i)
        self.assertIn(f"as of {past:%b} {past.day}, {past.year} · entered {TODAY:%b} {TODAY.day}, {TODAY.year}</span>", html)
        # the same status as now, with a date: asked for, and kept where the issue did not have it then
        self.client.post(f"/hw/issues/{i.pk}/comment/", {"status": "discussion", "was": "discussion", "date": (past - timedelta(days=3)).isoformat()})
        self.assertEqual(i.events.count(), 3)
        for bad in ((TODAY + timedelta(days=1)).isoformat(), "next week"):
            r = self.client.post(f"/hw/issues/{i.pk}/comment/", {"status": "solution", "was": "discussion", "date": bad}, follow=True)
            self.assertIn("A status is dated today or before.", r.content.decode())
        self.assertEqual(i.events.count(), 3)

    def test_those_who_set_the_status_change_a_status_date_afterwards(self):
        i = issues.open_issue(_fields(responsible="chaoz"), "anselmo", status="understood", day=TODAY - timedelta(days=20))
        issues.set_status(i, "solution", "anselmo", day=TODAY - timedelta(days=5))
        first, second = i.events.all()
        html = self._page(i)
        self.assertEqual(html.count("<summary class=\"gi-link\">Edit date</summary>"), 2)      # the opening's and the status line's
        self.assertIn(f'action="/hw/issues/{i.pk}/date/{first.pk}/"', html)
        self.assertIn(f'<input type="date" name="date" value="{first.date.isoformat()}" max="{TODAY.isoformat()}"', html)
        past = TODAY - timedelta(days=33)
        r = self.client.post(f"/hw/issues/{i.pk}/date/{first.pk}/", {"date": past.isoformat()})
        self.assertRedirects(r, f"/hw/issues/{i.pk}/#e{first.pk}", fetch_redirect_response=False)
        first.refresh_from_db()
        self.assertEqual(first.date, past)
        self.assertIn(f"<b>anselmo</b> opened on {past:%b} {past.day}, {past.year} ·", self._page(i))
        for bad in ((TODAY + timedelta(days=1)).isoformat(), ""):
            r = self.client.post(f"/hw/issues/{i.pk}/date/{second.pk}/", {"date": bad}, follow=True)
            self.assertIn("A status is dated today or before.", r.content.decode())
        second.refresh_from_db()
        self.assertEqual(second.date, TODAY - timedelta(days=5))
        # a comment's line has no date to change; nor has another issue's line
        c = issues.add(i, "bo", text="a word")
        self.assertEqual(self.client.post(f"/hw/issues/{i.pk}/date/{c.pk}/", {"date": past.isoformat()}).status_code, 404)
        other = self._open()
        self.assertEqual(self.client.post(f"/hw/issues/{other.pk}/date/{first.pk}/", {"date": past.isoformat()}).status_code, 404)
        # the responsible may; a login that is neither may not, and sees no control
        self.client.force_login(self.other)
        self.assertEqual(self.client.post(f"/hw/issues/{i.pk}/date/{second.pk}/", {"date": (TODAY - timedelta(days=7)).isoformat()}).status_code, 302)
        i.responsible = ""
        i.save()
        self.assertEqual(self.client.post(f"/hw/issues/{i.pk}/date/{second.pk}/", {"date": past.isoformat()}).status_code, 403)
        self.assertNotIn("Edit date</summary>", self._page(i))
        second.refresh_from_db()
        self.assertEqual(second.date, TODAY - timedelta(days=7))

    def test_others_is_offered_in_the_filter_and_shown_as_the_issue_s_consortium(self):
        i = self._open(title="DSS material", consortium="other")
        html = self.client.get("/hw/issues/").content.decode()
        self.assertIn('<a href="/hw/issues/?c=other"><span class="ck"></span>Others</a>', html)
        self.assertIn('<span class="gi-chip cons">Others</span>', html)
        self.assertIn('<section><h3>Consortium</h3><span class="gi-chip cons">Others</span></section>', self._page(i))
        self.assertIn('<option value="other" selected>Others</option>', self.client.get(f"/hw/issues/{i.pk}/edit/").content.decode())
        self.assertEqual(self.client.post("/hw/issues/new/", {"title": "Another", "consortium": "other"}).status_code, 302)

    def test_a_login_edits_and_deletes_its_own_comment_and_not_another_s(self):
        i = self._open()
        mine, theirs = issues.add(i, "anselmo", text="mine"), issues.add(i, "chaoz", text="theirs")
        html = self._page(i)
        self.assertIn(f'action="/hw/issues/{i.pk}/comment/{mine.pk}/"', html)
        self.assertNotIn(f'action="/hw/issues/{i.pk}/comment/{theirs.pk}/"', html)            # the opener of the issue is not the comment's author
        self.assertEqual(self.client.post(f"/hw/issues/{i.pk}/comment/{theirs.pk}/", {"text": "x"}).status_code, 403)
        self.assertEqual(self.client.post(f"/hw/issues/{i.pk}/comment/{theirs.pk}/", {"delete": "1"}).status_code, 403)
        r = self.client.post(f"/hw/issues/{i.pk}/comment/{mine.pk}/", {"text": "mine, **better**"})
        self.assertRedirects(r, f"/hw/issues/{i.pk}/#e{mine.pk}", fetch_redirect_response=False)
        html = self._page(i)
        self.assertIn("mine, <strong>better</strong>", html)
        self.assertIn(">edited</span>", html)
        self.client.post(f"/hw/issues/{i.pk}/comment/{mine.pk}/", {"delete": "1"})
        html = self._page(i)
        self.assertNotIn("better", html)
        self.assertIn("A comment by <b>anselmo</b> was deleted by <b>anselmo</b> on", html)
        self.assertIn("· 1 comment</span>", html)
        theirs.refresh_from_db()
        self.assertEqual(theirs.text, "theirs")
        self.assertEqual(self.client.post(f"/hw/issues/{i.pk}/comment/99999/", {"text": "x"}).status_code, 404)

    def test_a_coordinator_edits_and_deletes_anyone_s_comment(self):
        i = self._open()
        c = issues.add(i, "anselmo", text="his")
        self.client.force_login(self.other)
        self._as_coordinator()
        self.assertIn(f'action="/hw/issues/{i.pk}/comment/{c.pk}/"', self._page(i))
        self.assertEqual(self.client.post(f"/hw/issues/{i.pk}/comment/{c.pk}/", {"text": "tidied"}).status_code, 302)
        self.assertEqual(self.client.post(f"/hw/issues/{i.pk}/comment/{c.pk}/", {"delete": "1"}).status_code, 302)
        c.refresh_from_db()
        self.assertEqual((c.text, c.deleted_by), ("", "chaoz"))

    def test_another_login_sees_no_control_and_is_refused(self):
        i = self._open()
        self.client.force_login(self.other)
        html = self._page(i)
        self.assertNotIn(">Edit</a>", html)
        self.assertNotIn('name="status"', html)
        self.assertEqual(self.client.get(f"/hw/issues/{i.pk}/edit/").status_code, 403)
        self.assertEqual(self.client.post(f"/hw/issues/{i.pk}/edit/", {"title": "x", "consortium": APA}).status_code, 403)
        self.assertEqual(self.client.post(f"/hw/issues/{i.pk}/comment/", {"status": "completed", "was": "discussion"}).status_code, 403)
        self.assertEqual(self.client.post(f"/hw/issues/{i.pk}/comment/", {"status": "completed", "text": "closing"}).status_code, 403)
        i.refresh_from_db()
        self.assertEqual((i.title, i.status, i.events.count()), ("Varistor cracking in cold", "discussion", 1))
        # and it opens issues of its own
        self.assertEqual(self.client.post("/hw/issues/new/", {"title": "Mine", "consortium": PDS}).status_code, 302)
        self.assertEqual(Issue.objects.get(title="Mine").opened_by, "chaoz")

    def test_a_coordinator_edits_and_sets_the_status_of_any(self):
        i = self._open()
        self.client.force_login(self.other)
        self._as_coordinator()
        html = self._page(i)
        self.assertIn(">Edit</a>", html)
        self.assertIn('name="status"', html)
        self.assertEqual(self.client.post(f"/hw/issues/{i.pk}/edit/", {"title": "By a coordinator", "consortium": HVS}).status_code, 302)
        self.assertEqual(self.client.post(f"/hw/issues/{i.pk}/comment/", {"status": "not_issue", "was": "discussion"}).status_code, 302)
        i.refresh_from_db()
        self.assertEqual((i.title, i.status, i.opened_by), ("By a coordinator", "not_issue", "anselmo"))
        self.assertEqual(i.events.last().by, "chaoz")
        self.assertIn('<span class="gi-state not">', self._page(i))

    def test_roles_that_are_no_coordinator_s_give_nothing(self):
        i = self._open()
        self.client.force_login(self.other)
        s = self.client.session
        s["hwdb_roles_prod"] = [{"id": 7, "name": "tester"}]
        s.save()
        self.assertNotIn(">Edit</a>", self._page(i))

    def test_the_responsible_sets_the_status_and_does_not_edit(self):
        i = self._open(responsible="chaoz")
        self.client.force_login(self.other)
        html = self._page(i)
        self.assertNotIn(">Edit</a>", html)
        self.assertIn('name="status"', html)
        self.assertEqual(self.client.post(f"/hw/issues/{i.pk}/comment/", {"status": "understood", "was": "discussion"}).status_code, 302)
        self.assertEqual(self.client.get(f"/hw/issues/{i.pk}/edit/").status_code, 403)
        i.refresh_from_db()
        self.assertEqual((i.status, i.events.last().by), ("understood", "chaoz"))

    def test_the_same_list_on_dev_with_its_links_kept_there(self):
        i = self._open()
        html = self.client.get("/hw/dev/issues/").content.decode()
        self.assertIn(f'<a class="gi-title" href="/hw/dev/issues/{i.pk}/">Varistor cracking in cold</a>', html)
        self.assertIn('<a href="/hw/dev/issues/?state=closed">', html)
        r = self.client.post(f"/hw/dev/issues/{i.pk}/comment/", {"text": "from dev"})
        self.assertRedirects(r, f"/hw/dev/issues/{i.pk}/#e{i.events.last().pk}", fetch_redirect_response=False)

    def test_html_in_a_description_or_a_comment_stays_text_and_no_issue_is_a_404(self):
        i = self._open(description="<script>alert(1)</script>\n\n| a | b |\n|---|---|\n| 1 | 2 |")
        issues.add(i, "bo", text="<img src=x onerror=alert(2)>")
        html = self._page(i)
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertNotIn("<img src=x", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn("<td>1</td>", html)
        self.assertEqual(self.client.get("/hw/issues/999/").status_code, 404)

    def test_a_visitor_without_a_login_is_sent_to_log_in(self):
        self.client.logout()
        r = self.client.get("/hw/issues/")
        self.assertEqual(r.status_code, 302)
        self.assertIn("login", r["Location"])
