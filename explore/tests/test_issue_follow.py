"""#275 (Chao 2026-12-21): the issues one follows — "group by should also
add Impact, Status; there should also be a way to 'notify' a user if they
are mentioned (like '@ a user'); user can also subscribe to an issue; and
see the issues that they created / be assigned / mentioned": the two more
groupings, a mention and how the page draws it, who follows an issue and
what is unread for them, the list's menu of one's own, and the pages —
Subscribe, the unread mark, the badge.

    python manage.py test explore.tests.test_issue_follow
"""

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from explore import issues
from explore.models import Issue, IssueSubscription
from explore.tests.test_issues import APA, HVS, _consortia, _fields
from explore.tests.test_people import _person


def _people():
    for username, name in (("anselmo", "Anselmo Cervera"), ("bo", "Bo Li"), ("chaoz", "Chao Zhang"), ("d.e-f_g", "Dee <Eff>")):
        _person(username, name)


class GroupsTest(TestCase):
    def setUp(self):
        _consortia()
        self.a = issues.open_issue(_fields(title="A", impacts=["Production", "Design"]), "u")
        self.b = issues.open_issue(_fields(title="B", impacts=[]), "u", status="solution")
        self.c = issues.open_issue(_fields(title="C", impacts=["Design"]), "u", status="completed")
        self.rows = issues.search("all", sort="old")["rows"]

    def _groups(self, by):
        return [(g["name"], [r["issue"].title for r in g["rows"]]) for g in issues.grouped(self.rows, by)]

    def test_by_impact_an_issue_of_two_is_under_both_and_one_of_none_last(self):
        self.assertEqual(self._groups("i"), [("Design", ["A", "C"]), ("Production", ["A"]), ("No impact", ["B"])])

    def test_by_status_in_the_statuses_order(self):
        self.assertEqual(self._groups("s"), [("Needs discussion", ["A"]), ("Solution found", ["B"]), ("Completed", ["C"])])

    def test_the_choices(self):
        self.assertEqual(issues.GROUPS, [("c", "Consortium"), ("i", "Impact"), ("s", "Status")])
        self.assertEqual(self._groups(""), [("", ["A", "B", "C"])])


class MentionsTest(TestCase):
    def setUp(self):
        _people()
        self.names = {"anselmo": "Anselmo Cervera", "bo": "Bo Li", "chaoz": "Chao Zhang", "d.e-f_g": "Dee <Eff>"}

    def test_a_mention_is_at_and_a_known_username(self):
        for text, found in (("@bo please look", {"bo"}), ("cc @bo, @chaoz.", {"bo", "chaoz"}), ("(@bo)", {"bo"}), ("line\n@d.e-f_g\n", {"d.e-f_g"}),
                            ("@nobody and @Bo", set()),                                      # nobody's; a username is as it is written
                            ("mail bo@fnal.gov", set()), ("a@bo", set()), ("see https://x.io/@bo", set()), ("@@bo", set()),
                            ("", set()), (None, set())):
            self.assertEqual(issues.mentions(text), found, text)
        self.assertEqual(issues.mentions("@bo @chaoz", {"bo"}), {"bo"})                     # among those given

    def test_the_page_marks_it_outside_code_and_links(self):
        from explore.templatetags.checklist import clmd_block
        draw = lambda text: issues.mentions_html(clmd_block(text), self.names)
        self.assertEqual(draw("ask @bo"), '<p>ask <span class="gi-mention" title="Bo Li">@bo</span></p>\n')
        self.assertIn('<span class="gi-mention" title="Dee &lt;Eff&gt;">@d.e-f_g</span>.', draw("by @d.e-f_g."))   # a name is text
        self.assertEqual(draw("ask @nobody"), "<p>ask @nobody</p>\n")
        self.assertNotIn("gi-mention", draw("`@bo` and\n\n    @bo in code\n\n[@bo](https://example.org/@bo)"))
        self.assertEqual(draw("**@bo**").count("gi-mention"), 1)
        self.assertNotIn("gi-mention", draw("bo@fnal.gov"))


class FollowTest(TestCase):
    def setUp(self):
        _consortia()
        _people()
        self.i = issues.open_issue(_fields(description="for @bo to see", responsible="chaoz"), "anselmo")

    def _subs(self, issue=None):
        return {s.username: s.seen_at is not None for s in (issue or self.i).subscriptions.all()}

    def test_the_opener_follows_and_the_mentioned_and_the_responsible_are_called(self):
        self.assertEqual(self._subs(), {"anselmo": True, "bo": False, "chaoz": False})      # False: unread until opened
        self.assertEqual((issues.unread("anselmo"), issues.unread("bo"), issues.unread("chaoz"), issues.unread("nobody"), issues.unread("")),
                         (set(), {self.i.pk}, {self.i.pk}, set(), set()))

    def test_a_responsible_who_is_no_person_or_the_opener_is_not_called(self):
        a = issues.open_issue(_fields(title="A", responsible="A. Nonymous"), "anselmo")
        b = issues.open_issue(_fields(title="B", responsible="anselmo"), "anselmo")
        self.assertEqual((self._subs(a), self._subs(b)), ({"anselmo": True}, {"anselmo": True}))

    def test_opening_the_page_reads_it_and_what_others_add_after_is_unread(self):
        issues.seen(self.i, "bo")
        self.assertEqual(issues.unread("bo"), set())
        issues.add(self.i, "bo", text="mine")                                               # one's own is not news
        self.assertEqual(issues.unread("bo"), set())
        self.assertEqual(issues.unread("anselmo"), {self.i.pk})                             # but it is the opener's
        issues.set_status(self.i, "solution", "anselmo")
        self.assertEqual((issues.unread("bo"), issues.unread("anselmo")), ({self.i.pk}, set()))
        issues.seen(self.i, "nobody")                                                       # one who does not follow: nothing kept
        self.assertEqual(set(self._subs()), {"anselmo", "bo", "chaoz"})

    def test_a_comment_makes_its_writer_follow_and_calls_whom_it_mentions(self):
        IssueSubscription.objects.all().delete()
        issues.add(self.i, "bo", text="@chaoz and @anselmo, and me @bo")
        self.assertEqual(self._subs(), {"bo": True, "chaoz": False, "anselmo": False})
        issues.seen(self.i, "chaoz")
        issues.add(self.i, "anselmo", text="again @chaoz")                                  # one who follows already: unread again
        self.assertEqual(self._subs()["chaoz"], False)

    def test_subscribe_and_unsubscribe(self):
        i = issues.open_issue(_fields(title="Other"), "anselmo")
        self.assertFalse(issues.subscribed(i, "bo"))
        issues.subscribe(i, "fnal:bo")
        self.assertTrue(issues.subscribed(i, "bo"))
        self.assertEqual(issues.unread("bo"), {self.i.pk})                                  # nothing new on the one just followed
        issues.add(i, "anselmo", text="news")
        self.assertEqual(issues.unread("bo"), {self.i.pk, i.pk})
        issues.subscribe(i, "bo")                                                           # again: what was read stays read
        self.assertEqual(issues.unread("bo"), {self.i.pk, i.pk})
        issues.subscribe(i, "bo", on=False)
        self.assertFalse(issues.subscribed(i, "bo"))
        self.assertEqual(issues.unread("bo"), {self.i.pk})
        issues.add(i, "bo", text="back")                                                    # taking part follows it again
        self.assertTrue(issues.subscribed(i, "bo"))

    def test_a_comment_edited_calls_only_whom_it_newly_mentions(self):
        c = issues.add(self.i, "anselmo", text="@bo")
        issues.seen(self.i, "bo")
        issues.seen(self.i, "chaoz")
        issues.edit_comment(c, "@bo and @chaoz")
        self.assertEqual(self._subs(), {"anselmo": True, "bo": True, "chaoz": False})

    def test_a_status_deleted_or_dated_again_is_no_news(self):
        issues.set_status(self.i, "completed", "anselmo")
        issues.seen(self.i, "bo")
        issues.set_date(self.i.events.last(), timezone.localdate() - timezone.timedelta(days=1))
        issues.delete_status(self.i.events.exclude(status="").last(), "anselmo")
        self.assertEqual(issues.unread("bo"), set())

    def test_the_issues_that_are_one_s_own(self):
        other = issues.open_issue(_fields(title="Other", consortium=APA), "bo")
        issues.add(other, "anselmo", text="see `@chaoz`... no: @chaoz")
        mine = lambda who, how: issues.involving(who, how)
        self.assertEqual((mine("anselmo", "created"), mine("bo", "created")), ({self.i.pk}, {other.pk}))
        self.assertEqual((mine("chaoz", "assigned"), mine("bo", "assigned")), ({self.i.pk}, set()))
        self.assertEqual((mine("bo", "mentioned"), mine("chaoz", "mentioned"), mine("anselmo", "mentioned")), ({self.i.pk}, {other.pk}, set()))
        self.assertEqual(mine("anselmo", "subscribed"), {self.i.pk, other.pk})
        self.assertEqual((mine("anselmo", "unread"), mine("chaoz", "unread")), (set(), {self.i.pk, other.pk}))
        self.assertEqual(mine("", "created"), set())
        found = issues.search("all", me="chaoz", mine="unread", sort="old")
        self.assertEqual([(r["issue"].pk, r["unread"]) for r in found["rows"]], [(self.i.pk, True), (other.pk, True)])
        found = issues.search("all", me="bo", mine="created")
        self.assertEqual(([(r["issue"].pk, r["unread"]) for r in found["rows"]], found["n_open"]), ([(other.pk, True)], 1))
        self.assertEqual([r["unread"] for r in issues.search("all")["rows"]], [False, False])   # nobody looking


class PagesTest(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("anselmo", "a@a.io", "pw")
        self.client.force_login(self.user)
        _consortia()
        _people()

    def _html(self, address) -> str:
        return self.client.get(address).content.decode()

    def test_the_group_menu_has_three_and_the_list_and_the_timeline_group_by_each(self):
        issues.open_issue(_fields(title="A", impacts=["Production", "Design"]), "bo")
        issues.open_issue(_fields(title="B", impacts=[]), "bo", status="solution")
        html = self._html("/hw/issues/")
        for key, label in (("c", "Consortium"), ("i", "Impact"), ("s", "Status")):
            self.assertIn(f'<a href="/hw/issues/?g={key}"><span class="ck"></span>{label}</a>', html)
        html = self._html("/hw/issues/?g=i")
        self.assertEqual([html.count(f'<div class="gi-grp">{name} <span class="n">1</span></div>') for name in ("Design", "Production", "No impact")], [1, 1, 1])
        html = self._html("/hw/issues/?g=s")
        self.assertLess(html.index('<div class="gi-grp">Needs discussion <span class="n">1</span></div>'),
                        html.index('<div class="gi-grp">Solution found <span class="n">1</span></div>'))
        html = self._html("/hw/issues/?g=s&v=timeline")
        self.assertIn("Solution found", html)
        self.assertIn('<table class="gi-tl"', html)
        self.assertNotIn('class="gi-grp"', self._html("/hw/issues/?g=x"))

    def test_one_s_own_issues_are_the_list_s_sidebar(self):
        # Chao 2026-12-21: "the Mine part should move to a left side bar like the github"
        mine = issues.open_issue(_fields(title="Mine"), "anselmo")
        issues.open_issue(_fields(title="Theirs", responsible="anselmo"), "bo")
        issues.open_issue(_fields(title="Calls me", description="@anselmo"), "bo")
        issues.open_issue(_fields(title="Nothing to me"), "bo")
        html = self._html("/hw/issues/")
        self.assertIn('<div class="ex-layout" id="ex-layout" data-side-shown>', html)        # shown, whatever is remembered of the folders
        self.assertIn('<aside class="ex-side" id="ex-side"', html)
        self.assertNotIn("extree", html.split('<aside class="ex-side"')[1].split("</aside>")[0])   # the page's own, not the folders
        self.assertIn('<nav class="gi-mine" aria-label="Your issues"><a href="/hw/issues/" aria-current="true">All issues</a>'
                      '<a href="/hw/issues/?me=assigned">Assigned to me</a><a href="/hw/issues/?me=created">Created by me</a>'
                      '<a href="/hw/issues/?me=mentioned">Mentioning me</a><a href="/hw/issues/?me=subscribed">Subscribed</a>'
                      '<a href="/hw/issues/?me=unread">Unread<span class="n">2</span></a></nav>', html)
        self.assertNotIn("<summary>Mine</summary>", html)                                    # no menu of it in the list's head
        titles = lambda address: [t for t in ("Mine", "Theirs", "Calls me", "Nothing to me") if f">{t}</a>" in self._html(address)]
        self.assertEqual(titles("/hw/issues/?me=created"), ["Mine"])
        self.assertEqual(titles("/hw/issues/?me=assigned"), ["Theirs"])
        self.assertEqual(titles("/hw/issues/?me=mentioned"), ["Calls me"])
        self.assertEqual(titles("/hw/issues/?me=subscribed"), ["Mine", "Theirs", "Calls me"])
        self.assertEqual(titles("/hw/issues/?me=unread"), ["Theirs", "Calls me"])
        self.assertEqual(titles("/hw/issues/?me=nonsense"), ["Mine", "Theirs", "Calls me", "Nothing to me"])
        # a link keeps the tab, the filters and the order; the tabs and the menus keep the link picked
        html = self._html("/hw/issues/?me=created&state=all&sort=old")
        self.assertIn('<a href="/hw/issues/?state=all&amp;sort=old">All issues</a>', html)
        self.assertIn('<a href="/hw/issues/?state=all&amp;me=created&amp;sort=old" aria-current="true">Created by me</a>', html)
        self.assertIn('<a href="/hw/issues/?state=all&amp;me=assigned&amp;sort=old">Assigned to me</a>', html)
        self.assertIn('href="/hw/issues/?me=created&amp;sort=old"', html)                    # the Open tab
        self.assertNotIn('class="gi-clear"', html)                                           # it is no filter to clear
        self.assertIn('Open <span class="n">1</span>', self._html("/hw/issues/?me=created"))   # the tabs count what is mine
        self.assertIn("<b>None of these</b>", self._html("/hw/issues/?me=created&state=closed"))
        self.assertIn("Calls me", self.client.get("/hw/issues/export.csv?me=mentioned").content.decode("utf-8-sig"))
        self.assertNotIn("Nothing to me", self.client.get("/hw/issues/export.csv?me=mentioned").content.decode("utf-8-sig"))
        self.assertEqual(mine.subscriptions.count(), 1)

    def test_the_list_has_the_window_s_width_and_an_issue_s_page_its_measure(self):
        i = issues.open_issue(_fields(), "anselmo")
        self.assertIn(".gi-page { max-width: none; }", self._html("/hw/issues/"))
        html = self._html(f"/hw/issues/{i.pk}/")
        self.assertNotIn(".gi-page { max-width: none; }", html)
        self.assertNotIn('id="ex-layout" data-side-shown>', html)                            # and no sidebar of one's own issues there
        self.assertNotIn('class="gi-mine"', html)

    def test_an_unread_issue_is_marked_until_its_page_is_opened(self):
        i = issues.open_issue(_fields(title="News"), "anselmo")
        mark = '<span class="gi-unread" title="New since you last opened it"></span>'
        self.assertNotIn(mark, self._html("/hw/issues/"))
        issues.add(i, "bo", text="a word")
        self.assertIn(mark + f'<a class="gi-title" href="/hw/issues/{i.pk}/">News</a>', self._html("/hw/issues/"))
        self.assertIn(mark, self._html("/hw/issues/?v=timeline"))
        # the avatar's badge and the account menu's item
        html = self._html("/hw/issues/")
        self.assertIn('<span class="eh-avatar-badge">1</span>', html)
        self.assertIn(" · 1 issue(s) with news", html)
        self.assertIn('<a href="/hw/issues/?state=all&amp;me=unread">Issues<span class="eh-acct-new">1 new</span></a>', html)
        self._html(f"/hw/issues/{i.pk}/")                                                    # opened: read
        html = self._html("/hw/issues/")
        for gone in (mark, "eh-avatar-badge\">", "issue(s) with news", "me=unread\">Issues"):
            self.assertNotIn(gone, html)

    def test_subscribe_on_an_issue_s_page(self):
        i = issues.open_issue(_fields(), "bo")
        on = '<button type="submit" class="gi-btn" name="on" value="1">Subscribe</button>'
        off = '<button type="submit" class="gi-btn">Unsubscribe</button>'
        html = self._html(f"/hw/issues/{i.pk}/")
        self.assertIn(f'<section><h3>Notifications</h3><form method="post" action="/hw/issues/{i.pk}/subscribe/">', html)
        self.assertIn(on, html)
        self.assertFalse(issues.subscribed(i, "anselmo"))                                    # looking is not following
        r = self.client.post(f"/hw/issues/{i.pk}/subscribe/", {"on": "1"})
        self.assertEqual(r["Location"], f"/hw/issues/{i.pk}/")
        self.assertIn(off, self._html(f"/hw/issues/{i.pk}/"))
        issues.add(i, "bo", text="news")
        self.assertEqual(issues.unread("anselmo"), {i.pk})
        self.client.post(f"/hw/issues/{i.pk}/subscribe/")
        self.assertIn(on, self._html(f"/hw/issues/{i.pk}/"))
        self.assertEqual(issues.unread("anselmo"), set())
        self.assertEqual(self.client.get(f"/hw/issues/{i.pk}/subscribe/").status_code, 405)
        self.assertEqual(self.client.post("/hw/issues/999/subscribe/", {"on": "1"}).status_code, 404)
        # a comment of one's own follows it
        self.client.post(f"/hw/issues/{i.pk}/comment/", {"text": "mine, @chaoz"})
        self.assertEqual({s.username: s.seen_at is not None for s in i.subscriptions.all()}, {"bo": True, "anselmo": True, "chaoz": False})

    def test_a_mention_is_drawn_on_the_page_and_in_the_preview_and_people_are_there_to_offer(self):
        i = issues.open_issue(_fields(description="for @bo"), "anselmo")
        issues.add(i, "anselmo", text="and @chaoz, not @nobody")
        html = self._html(f"/hw/issues/{i.pk}/")
        self.assertIn('for <span class="gi-mention" title="Bo Li">@bo</span>', html)
        self.assertIn('and <span class="gi-mention" title="Chao Zhang">@chaoz</span>, not @nobody', html)
        self.assertIn('<script id="gi-people-data" type="application/json">[["anselmo", "Anselmo Cervera"], ["bo", "Bo Li"], ["chaoz", "Chao Zhang"]', html)
        r = self.client.post("/hw/issues/preview/", {"text": "ask @bo <b>now</b>"})
        self.assertEqual(r.content.decode(), '<p>ask <span class="gi-mention" title="Bo Li">@bo</span> &lt;b&gt;now&lt;/b&gt;</p>\n')

    def test_an_edit_calls_whom_the_description_newly_mentions_and_a_new_responsible(self):
        i = issues.open_issue(_fields(description="for @bo"), "anselmo")
        issues.seen(i, "bo")
        self.client.post(f"/hw/issues/{i.pk}/edit/", {"title": "T", "consortium": HVS, "description": "for @bo and @chaoz", "responsible": "Dee <Eff> (d.e-f_g)"})
        self.assertEqual({s.username: s.seen_at is not None for s in i.subscriptions.all()}, {"anselmo": True, "bo": True, "chaoz": False, "d.e-f_g": False})
        issues.seen(i, "chaoz")
        issues.seen(i, "d.e-f_g")
        self.client.post(f"/hw/issues/{i.pk}/edit/", {"title": "T2", "consortium": HVS, "description": "for @bo and @chaoz", "responsible": "d.e-f_g"})
        self.assertEqual(issues.unread("chaoz") | issues.unread("d.e-f_g"), set())           # nothing new for them in it
        self.assertEqual(Issue.objects.get(pk=i.pk).title, "T2")

    def test_both_account_pages_list_the_open_issues_assigned_and_the_bookmarked_checklists(self):
        # Chao 2026-12-21: "'My checklist' … should be on both … The my issues (the ones assigned to me) should also be on both pages"; "use the full width"
        from explore.models import ChecklistBookmark
        from explore.tests.test_profile import _api, _mocked
        mine = issues.open_issue(_fields(title="Frame grounding", responsible="anselmo"), "bo", status="solution")
        issues.open_issue(_fields(title="Closed already", responsible="anselmo"), "bo", status="completed")
        issues.open_issue(_fields(title="Of another", responsible="bo"), "anselmo")
        ChecklistBookmark.objects.create(instance="dev", username="anselmo", part_type_id="Z00100300001", name="Receiving")
        m1, m2 = _mocked(_api())
        with m1, m2:
            profile = self._html("/hw/dev/profile/")
        for html in (profile, self._html("/hw/dev/watching/")):
            self.assertIn("<h2>My issues (1)</h2>", html)
            self.assertIn(f'<a class="pf-watch-name" href="/hw/dev/issues/{mine.pk}/">Frame grounding</a>', html)
            self.assertIn(">Solution found</span>", html)
            self.assertIn('<a href="/hw/dev/issues/?me=assigned">in the list</a>', html)
            self.assertNotIn("Closed already", html)
            self.assertNotIn("Of another", html)
            self.assertIn("<h2>My checklists</h2>", html)
            self.assertIn('href="/hw/dev/checklist/Z00100300001/Receiving/"', html)
            self.assertNotIn("max-width: 1100px", html)
        Issue.objects.all().delete()
        self.assertIn("No open issue is assigned to you.", self._html("/hw/dev/watching/"))
