"""#274 (Chao 2026-12-19): HWDB's people as the Explorer has them — the
copy and its refresh from HWDB's two lists and each person's own record
(the flags), only the active listed and offered, a username's name, the
text of a picker read back as a username, the People page, and what the
issues' pages do with them: names for usernames, the Responsible picked
from the list, a coordinator told by the copy. HWDB is a stand-in giving
the lists and the records in the shape of its API description (v2.27) and
of the sample responses of DUNE's Python client.

    python manage.py test explore.tests.test_people
"""

from unittest.mock import patch

import requests
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from explore import issues, people
from explore.models import HwdbPerson, Issue
from explore.tests.test_issues import HVS, _consortia, _fields


def _user(user_id, username, full_name) -> dict:
    return {"user_id": user_id, "username": username, "full_name": full_name, "email": f"{username}@fnal.gov",
            "link": {"href": f"/cdb/api/v1/users/{user_id}", "rel": "self"}}


ANSELMO, BO, CHAO, DANA = (_user(11, "anselmo", "Anselmo Cervera"), _user(12, "bo", "Bo  Li"),
                           _user(13, "chaoz", "Chao Zhang"), _user(14, "dana", "Dana Smith"))


class Hwdb:
    """HWDB's two lists — every user, and every role with its members —
    and a user's own record, which has the flags: ``flags`` by username
    (active and no more where it says nothing), ``unread`` the usernames
    whose record cannot be read."""

    def __init__(self, users=(ANSELMO, BO, CHAO), roles=None, flags=None, unread=(), once=()):
        self.users = list(users)
        self.flags, self.unread, self.asked = flags or {}, set(unread), []
        self.once = set(once)   # the usernames whose record is not given at the first asking
        self.roles = roles if roles is not None else [
            {"id": 4, "name": "tester", "users": [BO, CHAO], "component_types": []},
            {"id": 40, "name": "fd-hd-hvs-coordinator", "users": [CHAO], "component_types": []},
            {"id": 41, "name": "Builder", "users": [CHAO], "component_types": []},
            {"id": 42, "name": "unused", "users": [], "component_types": []}]

    def get_users(self):
        return {"data": self.users, "status": "OK"}

    def get_roles(self):
        return {"data": self.roles, "status": "OK"}

    def get_user(self, user_id):
        self.asked.append(user_id)
        u = next(u for u in self.users if isinstance(u, dict) and u.get("user_id") == user_id)
        if u["username"] in self.unread or (u["username"] in self.once and self.asked.count(user_id) == 1):
            raise requests.ConnectionError("reset by peer")
        return {"data": {**u, "active": True, "administrator": False, "architect": False, "affiliation": "",
                         "roles": sorted(({"id": r["id"], "name": r["name"]} for r in self.roles if any(m["user_id"] == user_id for m in r.get("users", []))),
                                          key=lambda r: r["id"]),
                         **self.flags.get(u["username"], {})}, "status": "OK"}


def _refresh(hwdb, flags=True) -> list[str]:
    return list(people.refresh(hwdb, flags=flags))


def _person(username, full_name, *roles, user_id=None, **flags) -> HwdbPerson:
    return HwdbPerson.objects.create(user_id=user_id or 100 + HwdbPerson.objects.count(), username=username, full_name=full_name,
                                     roles=[{"id": n, "name": r} for n, r in enumerate(roles)], synced_at=timezone.now(),
                                     **{"active": True, **flags})


class RefreshTest(TestCase):
    def test_the_two_lists_become_the_people_with_their_roles(self):
        self.assertIsNone(people.synced_at())
        hwdb = Hwdb()
        self.assertEqual(_refresh(hwdb), ["3 people, 4 roles; reading each one’s flags…\n", "3 of 3\n", "3 people read from HWDB.\n"])
        self.assertEqual(sorted(hwdb.asked), [11, 12, 13])                                  # a call a person, for the flags
        self.assertEqual([(p.user_id, p.username, p.full_name) for p in HwdbPerson.objects.all()],
                         [(11, "anselmo", "Anselmo Cervera"), (12, "bo", "Bo Li"), (13, "chaoz", "Chao Zhang")])   # by name, a name's spaces tidied
        self.assertEqual(HwdbPerson.objects.get(username="anselmo").roles, [])
        self.assertEqual(HwdbPerson.objects.get(username="chaoz").roles,                               # by name, whatever the case
                         [{"id": 41, "name": "Builder"}, {"id": 40, "name": "fd-hd-hvs-coordinator"}, {"id": 4, "name": "tester"}])
        self.assertIsNotNone(people.synced_at())

    def test_the_flags_are_each_person_s_own_record_s(self):
        _refresh(Hwdb(flags={"bo": {"active": False}, "chaoz": {"administrator": True, "architect": True}}))
        self.assertEqual({p.username: (p.active, p.administrator, p.architect) for p in HwdbPerson.objects.all()},
                         {"anselmo": (True, False, False), "bo": (False, False, False), "chaoz": (True, True, True)})

    def test_a_record_that_cannot_be_read_keeps_the_flags_there_were_or_has_none(self):
        _refresh(Hwdb(flags={"bo": {"active": False}, "chaoz": {"administrator": True}}))
        said = _refresh(Hwdb(users=(ANSELMO, BO, CHAO, DANA), unread=("bo", "chaoz", "dana")))
        self.assertEqual(said[-2:], ["3 not answered; asking once more…\n", "4 people read from HWDB; the flags of 3 could not be read.\n"])
        self.assertEqual({p.username: (p.active, p.administrator, p.architect) for p in HwdbPerson.objects.all()},
                         {"anselmo": (True, False, False), "bo": (False, False, False), "chaoz": (True, True, False),
                          "dana": (None, False, False)})                                    # new and unread: not known

    def test_a_record_not_given_at_first_is_asked_for_once_more(self):
        hwdb = Hwdb(flags={"bo": {"active": False}}, once=("bo", "chaoz"))                  # HWDB resets connections under the load
        self.assertEqual(_refresh(hwdb), ["3 people, 4 roles; reading each one’s flags…\n", "3 of 3\n", "2 not answered; asking once more…\n",
                                          "3 people read from HWDB.\n"])
        self.assertEqual(sorted(hwdb.asked), [11, 12, 12, 13, 13])
        self.assertIs(HwdbPerson.objects.get(username="bo").active, False)

    def test_without_the_flags_it_is_the_two_lists_and_the_flags_stay(self):
        _refresh(Hwdb(flags={"bo": {"active": False}, "chaoz": {"administrator": True}}))
        hwdb = Hwdb(users=(ANSELMO, BO, CHAO, DANA), roles=[{"id": 4, "name": "tester", "users": [ANSELMO]}])
        self.assertEqual(_refresh(hwdb, flags=False), ["4 people, 1 roles.\n", "4 people read from HWDB; 1 new, their flags not read.\n"])
        self.assertEqual(hwdb.asked, [])                                                    # no call a person
        self.assertEqual({p.username: (p.active, p.administrator, [r["name"] for r in p.roles]) for p in HwdbPerson.objects.all()},
                         {"anselmo": (True, False, ["tester"]), "bo": (False, False, []), "chaoz": (True, True, []), "dana": (None, False, [])})
        self.assertEqual(_refresh(Hwdb(), flags=False)[-1], "3 people read from HWDB.\n")

    def test_one_person_read_again(self):
        _refresh(Hwdb(unread=("chaoz",)))
        whole = people.synced_at()
        hwdb = Hwdb(users=(ANSELMO, BO, _user(13, "chaoz", "Chao  Zhang Jr")), flags={"chaoz": {"architect": True}, "bo": {"active": False}})
        chao = people.refresh_one(hwdb, 13)
        self.assertEqual(hwdb.asked, [13])                                                  # a call
        self.assertEqual((chao.full_name, chao.active, chao.administrator, chao.architect, chao.roles),
                         ("Chao Zhang Jr", True, False, True,
                          [{"id": 41, "name": "Builder"}, {"id": 40, "name": "fd-hd-hvs-coordinator"}, {"id": 4, "name": "tester"}]))
        self.assertEqual(HwdbPerson.objects.get(user_id=13).full_name, "Chao Zhang Jr")
        self.assertIs(HwdbPerson.objects.get(username="bo").active, True)                   # the others as they were
        self.assertEqual(people.synced_at(), whole)                                         # the whole copy is as old as it was
        self.assertIsNone(people.refresh_one(hwdb, 99))                                     # not in the copy
        with self.assertRaises(requests.ConnectionError):
            people.refresh_one(Hwdb(unread=("chaoz",)), 13)
        hwdb.get_user = lambda uid: {"data": None}
        with self.assertRaisesMessage(ValueError, "HWDB gave no record of this person."):
            people.refresh_one(hwdb, 13)
        self.assertEqual(HwdbPerson.objects.get(user_id=13).full_name, "Chao Zhang Jr")

    def test_progress_is_said_every_some_hundreds(self):
        users = [_user(n, f"u{n}", f"User {n}") for n in range(1, 452)]
        said = _refresh(Hwdb(users=users, roles=[{"id": 4, "name": "tester", "users": users[:2]}]))
        self.assertEqual(said, ["451 people, 1 roles; reading each one’s flags…\n", "200 of 451\n", "400 of 451\n", "451 of 451\n",
                                "451 people read from HWDB.\n"])
        self.assertEqual(HwdbPerson.objects.count(), 451)

    def test_no_email_is_kept(self):
        _refresh(Hwdb())
        self.assertEqual({f.name for f in HwdbPerson._meta.get_fields()},
                         {"id", "user_id", "username", "full_name", "roles", "active", "administrator", "architect", "synced_at"})
        self.assertNotIn("fnal.gov", str(list(HwdbPerson.objects.values())))

    def test_a_second_refresh_adds_nothing_and_a_person_gone_from_hwdb_goes(self):
        _refresh(Hwdb())
        _refresh(Hwdb())
        self.assertEqual(HwdbPerson.objects.count(), 3)
        _refresh(Hwdb(users=(ANSELMO, CHAO, DANA)))
        self.assertEqual(sorted(people.names()), ["anselmo", "chaoz", "dana"])

    def test_a_role_taken_away_is_gone_at_the_next_refresh(self):
        _refresh(Hwdb())
        _refresh(Hwdb(roles=[{"id": 4, "name": "tester", "users": [BO]}]))
        self.assertEqual(people.roles_of("chaoz"), [])
        self.assertEqual(people.roles_of("bo"), ["tester"])

    def test_a_refresh_that_fails_leaves_the_people_as_they_were(self):
        _refresh(Hwdb())
        for hwdb, said in ((Hwdb(users=()), "HWDB gave no list of users."),
                           (Hwdb(roles=[{"id": 4, "name": "tester"}]), "HWDB’s roles came without their members."),
                           (Hwdb(roles=[]), "HWDB’s roles came without their members.")):
            with self.assertRaisesMessage(ValueError, said):
                _refresh(hwdb)
        down = Hwdb()
        down.get_roles = lambda: (_ for _ in ()).throw(requests.ConnectionError("down"))
        with self.assertRaises(requests.ConnectionError):
            _refresh(down)
        self.assertEqual(sorted(people.names()), ["anselmo", "bo", "chaoz"])
        self.assertEqual(people.roles_of("bo"), ["tester"])

    def test_an_odd_row_is_passed_over(self):
        said = _refresh(Hwdb(users=(ANSELMO, "x", {"user_id": "9", "username": "odd"}, {"user_id": 15, "username": "eve"})))
        self.assertEqual(said[-1], "2 people read from HWDB.\n")
        self.assertEqual(people.names(), {"anselmo": "Anselmo Cervera", "eve": "eve"})   # no name: the username


class NamesTest(TestCase):
    def setUp(self):
        _person("chaoz", "Chao Zhang", "tester", "fd-hd-hvs-coordinator")
        _person("bo", "Bo Li")
        _person("bli", "Bo Li")
        _person("old", "Olga Old", "fd-vd-pds-coordinator", active=False, administrator=True)
        _person("new", "Nia New", active=None, architect=True)                              # her record could not be read
        self.names = people.names()

    def test_a_username_s_name(self):
        self.assertEqual(people.name_of("chaoz", self.names), "Chao Zhang")
        self.assertEqual(people.name_of("fnal:chaoz", self.names), "Chao Zhang")
        self.assertEqual(people.name_of("anselmo", self.names), "anselmo")              # not in the copy: as it is
        self.assertEqual(people.name_of("A. Cervera", self.names), "A. Cervera")
        self.assertEqual(people.name_of("", self.names), "")
        self.assertEqual(people.name_of("old", self.names), "Olga Old")                   # the inactive too: what she did still says who

    def test_only_the_active_are_offered(self):
        self.assertEqual(people.offered(), [["bli", "Bo Li"], ["bo", "Bo Li"], ["chaoz", "Chao Zhang"], ["new", "Nia New"]])

    def test_initials(self):
        self.assertEqual([people.initials(n) for n in ("Chao Zhang", "Ana María de la Cruz", "anselmo", "x", "")], ["CZ", "AC", "AN", "X", ""])

    def test_the_roles_a_person_holds(self):
        self.assertEqual(people.roles_of("chaoz"), ["tester", "fd-hd-hvs-coordinator"])
        self.assertEqual(people.roles_of("fnal:bo"), [])
        self.assertIsNone(people.roles_of("anselmo"))
        self.assertIsNone(people.roles_of(""))
        self.assertIsNone(people.roles_of("old"))                                         # inactive: no coordinator by the copy

    def test_the_picker_s_text_and_the_username_it_stands_for(self):
        self.assertEqual(people.label("chaoz", self.names), "Chao Zhang (chaoz)")
        self.assertEqual(people.label("A. Cervera", self.names), "A. Cervera")
        for typed, kept in (("Chao Zhang (chaoz)", "chaoz"), ("chaoz", "chaoz"), ("  chao   zhang ", "chaoz"), ("anything (bo)", "bo"),
                            ("Bo Li", "Bo Li"),                                          # two people's: as typed
                            ("A. Cervera", "A. Cervera"), ("Someone (nobody)", "Someone (nobody)"), ("", "")):
            self.assertEqual(people.username_of(typed, self.names), kept, typed)

    def test_the_page_s_list(self):
        found = people.listing()
        self.assertEqual([(p.username, p.flags) for p in found["rows"]],
                         [("bli", []), ("bo", []), ("chaoz", []), ("new", ["architect", "flags not read"])])
        self.assertEqual((found["n"], found["n_inactive"]), (4, 1))
        self.assertEqual(found["roles"], [("fd-hd-hvs-coordinator", 1), ("tester", 1)])    # the roles the active hold
        self.assertEqual([p.username for p in people.listing("architect")["rows"]], ["new"])   # a flag's word
        self.assertEqual(found["flags"], [("architect", 1), ("flags not read", 1)])        # the flags the active have
        self.assertEqual([p.username for p in people.listing(flag="architect")["rows"]], ["new"])
        self.assertEqual(people.listing("chao", flag="architect")["rows"], [])
        self.assertEqual(people.listing(flag="administrator")["rows"], [])                 # the one administrator is inactive
        self.assertEqual(people.listing("olga")["rows"], [])
        self.assertEqual([p.username for p in people.listing("li bo")["rows"]], ["bli", "bo"])
        self.assertEqual([p.username for p in people.listing("BLI")["rows"]], ["bli"])
        self.assertEqual([p.username for p in people.listing("coordinator")["rows"]], ["chaoz"])   # a role's words
        self.assertEqual([p.username for p in people.listing(role="tester")["rows"]], ["chaoz"])
        self.assertEqual(people.listing("bo", "tester")["rows"], [])


class PagesTest(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("anselmo", "a@a.io", "pw")
        self.client.force_login(self.user)
        _consortia()
        self._administrator(True)

    def _administrator(self, flag):
        """What the session has of whoami on prod: the administrator flag, or nothing (None)."""
        s = self.client.session
        s.pop("hwdb_admin_prod", None)
        if flag is not None:
            s["hwdb_admin_prod"] = flag
        s.save()

    def _refresh(self, hwdb=None, address="/hw/people/", what="flags"):
        """A Refresh pressed: what the server said, a line each, and the stand-in for the client."""
        with patch("explore.views.mint_for", return_value="t"), \
                patch("explore.views.FnalDbApiClient", return_value=hwdb or Hwdb()) as client:
            r = self.client.post(address, {"what": what})
            said = b"".join(r.streaming_content).decode().splitlines()
        return said, client

    def _one(self, user_id, hwdb=None, address="/hw/people/"):
        """A row's Refresh pressed: the page that comes back."""
        with patch("explore.views.mint_for", return_value="t"), patch("explore.views.FnalDbApiClient", return_value=hwdb or Hwdb()):
            return self.client.post(address, {"what": "one", "user_id": user_id}, follow=True)

    # the People page

    def test_people_is_under_more_in_the_top_menu_for_anyone(self):
        # Chao 2026-12-21: "move Activities, Docs, People to a 'More' menu"; "The people page can be viewed by anyone"
        for flag in (True, False, None):
            self._administrator(flag)
            html = self.client.get("/hw/issues/").content.decode()
            self.assertRegex(html, r'<button class="eh-nav-item eh-more-btn" type="button" popovertarget="eh-more">More<i></i></button>\s*'
                                   r'<div class="eh-acct eh-more" id="eh-more" popover>\s*<a href="/hw/activities/">Activities</a>\s*'
                                   r'<a href="/hw/people/">People</a>\s*<hr>\s*<a href="/hw/docs/">Docs</a>\s*'
                                   r'<a href="/hw/walkthroughs/">Walkthroughs</a>\s*</div>')
            self.assertNotIn('class="eh-nav-item" href="/hw/activities/"', html)            # no longer items of their own
            self.assertEqual(html.count('<a href="/hw/people/">People</a>'), 2)             # More's and the small screens' drawer's: not the account menu's
        self.assertIn('<a href="/hw/dev/people/">People</a>', self.client.get("/hw/dev/issues/").content.decode())
        html = self.client.get("/hw/people/").content.decode()
        self.assertIn('<button class="eh-nav-item eh-more-btn active"', html)
        self.assertIn('<a href="/hw/people/" aria-current="page">People</a>', html)
        self.assertIn('<a class="active" href="/hw/people/">People</a>', html)               # the drawer of small screens

    def test_anyone_reads_the_page_and_the_refreshes_are_the_administrators(self):
        _person("chaoz", "Chao Zhang", "tester", administrator=True)
        row = '<button type="submit" form="pp-one" name="user_id"'
        html = self.client.get("/hw/people/").content.decode()                              # an administrator
        for there in ('<form method="post" id="pp-refresh">', row, '<form method="post" id="pp-one">', 'document.getElementById("pp-refresh")',
                      "<thead><tr><th>Name</th><th>Username</th><th>Roles</th><th>Flags</th><th></th></tr></thead>"):
            self.assertIn(there, html)
        self._administrator(False)
        hwdb = Hwdb()
        with patch("explore.views.mint_for", return_value="t"), patch("explore.views.FnalDbApiClient", return_value=hwdb):
            r = self.client.get("/hw/people/?q=chao")
            html = r.content.decode()
            self.assertEqual(r.status_code, 200)
            self.assertIn("<td>Chao Zhang</td>", html)                                     # the people, their roles and flags
            self.assertIn("<td>administrator</td></tr>", html)
            for gone in ('id="pp-refresh"', row, 'id="pp-one"', 'document.getElementById("pp-refresh")', "<th></th>"):
                self.assertNotIn(gone, html)
            for what in ("", "flags", "one"):
                self.assertEqual(self.client.post("/hw/people/", {"what": what, "user_id": 13}).status_code, 403)
        self.assertEqual(hwdb.asked, [])
        self.assertEqual(HwdbPerson.objects.count(), 1)

    def test_the_flag_is_prod_s_as_whoami_gives_it(self):
        self._administrator(None)
        for flag, buttons in ((False, 0), (True, 1)):
            hwdb = Hwdb()
            hwdb.whoami = lambda flag=flag: {"data": {"username": "anselmo", "administrator": flag, "architect": True}}
            with patch("explore.views.mint_for", return_value="t"), patch("explore.views.FnalDbApiClient", return_value=hwdb) as client:
                r = self.client.get("/hw/people/")
                self.assertEqual((r.status_code, r.content.decode().count('id="pp-refresh"')), (200, buttons))
                client.assert_called_once_with("https://dbwebapi2.fnal.gov:8443/cdb/api/v1", "t")
            self._administrator(None)
        # the copy's word is not enough for the buttons, and HWDB not answering leaves the page without them
        _person("anselmo", "Anselmo Cervera", administrator=True)
        with patch("explore.views.mint_for", side_effect=AssertionError("no link here")):
            r = self.client.get("/hw/people/")
        self.assertEqual((r.status_code, r.content.decode().count('id="pp-refresh"')), (200, 0))

    def test_the_page_before_any_refresh(self):
        html = self.client.get("/hw/people/").content.decode()
        self.assertIn("Not read from HWDB yet.", html)
        self.assertIn('<form method="post" id="pp-refresh">', html)
        self.assertIn('<button type="submit" name="what" value="" class="es-btn quiet" title="Names and roles — two calls to HWDB">Refresh</button>'
                      '<button type="submit" name="what" value="flags" class="es-btn quiet" title="Names, roles and each person’s flags — a call to HWDB a person">'
                      'Refresh with flags</button>', html)                                 # neither a write to HWDB: the quiet kind
        self.assertNotIn('<table class="pp-table"', html)

    def test_on_dev_the_page_lists_no_one_and_reads_nothing(self):
        self._refresh()
        html = self.client.get("/hw/dev/people/?q=chao").content.decode()
        self.assertIn('The people kept are prod’s; dev’s are not. <a href="/hw/people/">People on prod</a>', html)
        for gone in ("<table", "Chao Zhang", 'id="pp-refresh"', 'id="pp-one"', "<script>\n(function () {\n  // the two Refresh", "active people of HWDB"):
            self.assertNotIn(gone, html)
        hwdb = Hwdb(users=(ANSELMO,))
        with patch("explore.views.mint_for", return_value="t"), patch("explore.views.FnalDbApiClient", return_value=hwdb):
            for what in ("", "flags", "one"):
                r = self.client.post("/hw/dev/people/", {"what": what, "user_id": 13})
                self.assertIn("The people kept are prod’s", r.content.decode())
        self.assertEqual((hwdb.asked, HwdbPerson.objects.count()), ([], 3))

    def test_refresh_reads_prod_with_the_login_s_token(self):
        said, client = self._refresh(Hwdb(users=(ANSELMO, BO, CHAO, DANA), flags={"bo": {"active": False}, "chaoz": {"administrator": True, "architect": True}},
                                          unread=("dana",)))
        self.assertEqual(said, ["4 people, 4 roles; reading each one’s flags…", "4 of 4", "1 not answered; asking once more…",
                                "4 people read from HWDB; the flags of 1 could not be read."])
        client.assert_called_once_with("https://dbwebapi2.fnal.gov:8443/cdb/api/v1", "t")
        html = self.client.get("/hw/people/").content.decode()
        self.assertIn("3 active people of HWDB · 1 inactive not shown · read ", html)
        self.assertIn('<tr id="p11"><td>Anselmo Cervera</td><td class="mono">anselmo</td><td><span class="pp-dim">none</span></td><td></td>', html)
        self.assertIn('<tr id="p13"><td>Chao Zhang</td><td class="mono">chaoz</td><td>Builder, fd-hd-hvs-coordinator, tester</td><td>administrator, architect</td>', html)
        self.assertIn('<td class="mono">dana</td><td><span class="pp-dim">none</span></td><td>flags not read</td>', html)
        self.assertIn('<button type="submit" form="pp-one" name="user_id" value="13" class="es-btn quiet pp-one" title="Read this person again from HWDB">Refresh</button>', html)
        self.assertNotIn("<td>Bo Li</td>", html)                                           # inactive
        self.assertNotIn("fnal.gov", html)

    def test_the_plain_refresh_reads_no_flags(self):
        self._refresh(Hwdb(flags={"chaoz": {"administrator": True}}))
        hwdb = Hwdb(users=(ANSELMO, BO, CHAO, DANA))
        self.assertEqual(self._refresh(hwdb, what="")[0], ["4 people, 4 roles.", "4 people read from HWDB; 1 new, their flags not read."])
        self.assertEqual(self._refresh(hwdb, what="anything")[0], ["4 people, 4 roles.", "4 people read from HWDB."])
        self.assertEqual(hwdb.asked, [])
        self.assertIs(HwdbPerson.objects.get(username="chaoz").administrator, True)

    def test_a_row_s_refresh_reads_that_person_alone(self):
        self._refresh(Hwdb(unread=("chaoz",)))
        self.assertIn("<td>flags not read</td>", self.client.get("/hw/people/").content.decode())
        hwdb = Hwdb(flags={"chaoz": {"administrator": True}})
        r = self._one(13, hwdb, address="/hw/people/?q=chao")
        self.assertEqual(r.redirect_chain[-1][0], "/hw/people/?q=chao#p13")                 # the page again, at the row
        self.assertEqual(hwdb.asked, [13])
        html = r.content.decode()
        self.assertIn('<div class="es-flash success">Chao Zhang read from HWDB.</div>', html)
        self.assertIn("<td>administrator</td>", html)
        self.assertNotIn("flags not read", html)
        # one found inactive leaves the list
        html = self._one(12, Hwdb(flags={"bo": {"active": False}})).content.decode()
        self.assertIn('<div class="es-flash success">Bo Li read from HWDB — inactive, so no longer listed.</div>', html)
        self.assertNotIn("<td>Bo Li</td>", html)
        # HWDB not answering; a person the copy has not
        html = self._one(13, Hwdb(unread=("chaoz",))).content.decode()
        self.assertIn('<div class="es-flash error">Not read from HWDB — ', html)
        self.assertIn("<td>administrator</td>", html)
        self.assertEqual(self._one(99).status_code, 404)
        self.assertEqual(self._one("x").status_code, 404)

    def test_a_refresh_that_fails_says_so_and_keeps_the_people(self):
        self._refresh()
        self.assertEqual(self._refresh(Hwdb(users=()))[0], ["Not refreshed — HWDB gave no list of users."])
        down = Hwdb()
        down.get_users = lambda: (_ for _ in ()).throw(requests.ConnectionError("down"))
        self.assertTrue(self._refresh(down)[0][0].startswith("Not refreshed — HWDB’s people could not be read: "))
        from hwdb.fnal.bearer import FnalUnavailable
        with patch("explore.views.mint_for", side_effect=FnalUnavailable("vault")):
            self.assertTrue(self.client.post("/hw/people/").content.decode().startswith("Not refreshed — FNAL authentication service"))
            r = self.client.post("/hw/people/", {"what": "one", "user_id": 13}, follow=True)
            self.assertIn('<div class="es-flash error">FNAL authentication service is unavailable.', r.content.decode())
        self.assertEqual(HwdbPerson.objects.count(), 3)

    def test_a_refresh_without_a_fnal_link_goes_to_the_link_page(self):
        from hwdb.fnal.bearer import FnalLinkRequired
        with patch("explore.views.mint_for", side_effect=FnalLinkRequired("no link")):
            r = self.client.post("/hw/people/")
        self.assertEqual(r.status_code, 302)
        self.assertIn("/link/?next=%2Fhw%2Fpeople%2F", r["Location"])

    def test_the_search_and_the_role_filter(self):
        self._refresh()
        html = self.client.get("/hw/people/?q=coordinator").content.decode()
        self.assertIn("<td>Chao Zhang</td>", html)
        self.assertNotIn("<td>Bo Li</td>", html)
        self.assertIn('<a href="/hw/people/">Clear</a>', html)
        html = self.client.get("/hw/people/?role=tester").content.decode()
        self.assertIn('<option value="tester" selected>tester (2)</option>', html)
        self.assertIn("<td>Bo Li</td>", html)
        self.assertNotIn("<td>Anselmo Cervera</td>", html)
        self.assertIn("No one matches.", self.client.get("/hw/people/?q=zzz").content.decode())

    def test_the_flag_filter(self):
        self._refresh(Hwdb(flags={"bo": {"administrator": True}, "chaoz": {"administrator": True, "architect": True}}))
        html = self.client.get("/hw/people/").content.decode()
        self.assertIn('<option value="">Any flag</option>', html)
        self.assertIn('<option value="administrator">administrator (2)</option>', html)
        html = self.client.get("/hw/people/?flag=architect").content.decode()
        self.assertIn('<option value="architect" selected>architect (1)</option>', html)
        self.assertIn("<td>Chao Zhang</td>", html)
        self.assertNotIn("<td>Bo Li</td>", html)
        self.assertIn('<a href="/hw/people/">Clear</a>', html)
        html = self.client.get("/hw/people/?flag=administrator&role=tester&q=bo").content.decode()   # with the role and the words
        self.assertIn("<td>Bo Li</td>", html)
        self.assertNotIn("<td>Chao Zhang</td>", html)

    # the issues' pages

    def test_the_issues_pages_say_names_for_usernames(self):
        _person("anselmo", "Anselmo Cervera")
        _person("chaoz", "Chao Zhang")
        i = issues.open_issue(_fields(responsible="chaoz"), "anselmo")
        issues.add(i, "chaoz", text="one")
        issues.add(i, "bo", status="understood")                                          # not in the copy
        today = timezone.localdate()
        html = self.client.get("/hw/issues/").content.decode()
        self.assertIn(f"#{i.pk} · Anselmo Cervera opened on {today:%b} {today.day}, {today.year}</div>", html)
        self.assertIn('<span class="gi-av" title="Responsible: Chao Zhang">CZ</span>', html)
        self.assertIn('href="/hw/issues/?who=chaoz">', html)                              # the filter keeps the username, and shows the name
        self.assertIn('<span class="gi-av" title="Responsible: Chao Zhang">CZ</span>', self.client.get("/hw/issues/?v=timeline").content.decode())
        html = self.client.get(f"/hw/issues/{i.pk}/").content.decode()
        self.assertIn("<b>Anselmo Cervera</b> opened on", html)
        self.assertIn("<b>Chao Zhang</b> commented on", html)
        self.assertIn("<b>bo</b> set the status to", html)
        self.assertIn('<span class="who"><span class="gi-av">CZ</span>Chao Zhang</span>', html)
        self.assertIn('<span class="gi-av big">AC</span>', html)                           # the thread's marks are the names' too, not the usernames' first letters
        self.assertIn('<span class="gi-av big">CZ</span>', html)
        self.assertNotIn('<span class="gi-av big">CH</span>', html)

    def test_the_responsible_filter_is_by_name(self):
        _person("zed", "Ann Zed")
        issues.open_issue(_fields(responsible="zed"), "anselmo")
        issues.open_issue(_fields(title="Second", responsible="Bo"), "anselmo")
        html = self.client.get("/hw/issues/").content.decode()
        self.assertLess(html.index('href="/hw/issues/?who=zed">'), html.index('href="/hw/issues/?who=Bo">'))   # Ann Zed before Bo

    def test_the_export_says_names(self):
        _person("anselmo", "Anselmo Cervera")
        _person("chaoz", "Chao Zhang")
        i = issues.open_issue(_fields(responsible="chaoz"), "anselmo")
        text = self.client.get("/hw/issues/export.csv").content.decode("utf-8-sig")
        self.assertIn(",Open,Chao Zhang,Anselmo Cervera,", text)
        rows = issues.search("open", "", "", "", "", "", "")["rows"]
        self.assertEqual(issues.thread_rows(rows, people.names())[0][3], "Anselmo Cervera")
        self.assertEqual(issues.thread_rows(rows)[0][3], "anselmo")
        self.assertEqual(issues.export_rows(rows)[0][7:9], ["chaoz", "anselmo"])
        self.assertEqual(i.responsible, "chaoz")

    def test_a_person_picked_as_responsible_is_kept_as_the_username_and_may_set_the_status(self):
        _person("chaoz", "Chao Zhang")
        for typed, kept in (("Chao Zhang (chaoz)", "chaoz"), ("chao zhang", "chaoz"), ("A. Cervera", "A. Cervera")):
            self.client.post("/hw/issues/new/", {"title": typed, "consortium": HVS, "responsible": typed})
            self.assertEqual(Issue.objects.get(title=typed).responsible, kept)
        i = Issue.objects.get(title="chao zhang")
        self.assertEqual(issues.may(i, "chaoz", False), {"edit": False, "status": True})
        html = self.client.get(f"/hw/issues/{i.pk}/edit/").content.decode()
        self.assertIn('name="responsible" maxlength="150" value="Chao Zhang (chaoz)"', html)   # shown as the list offers it
        self.assertIn('<script id="gi-people-data" type="application/json">[["chaoz", "Chao Zhang"]]</script>', html)
        # saved as it is shown: still the username
        self.client.post(f"/hw/issues/{i.pk}/edit/", {"title": "T", "consortium": HVS, "responsible": "Chao Zhang (chaoz)"})
        self.assertEqual(Issue.objects.get(pk=i.pk).responsible, "chaoz")

    def test_a_form_with_something_wrong_keeps_the_responsible_as_typed(self):
        _person("chaoz", "Chao Zhang")
        html = self.client.post("/hw/issues/new/", {"title": "", "consortium": HVS, "responsible": "Chao Zhang (chaoz)"}).content.decode()
        self.assertIn('name="responsible" maxlength="150" value="Chao Zhang (chaoz)"', html)
        self.assertEqual(Issue.objects.count(), 0)

    def test_the_form_offers_the_active_and_shows_one_picked_before_whoever_they_are(self):
        _person("chaoz", "Chao Zhang")
        _person("old", "Olga Old", active=False)
        i = issues.open_issue(_fields(responsible="old"), "anselmo")
        html = self.client.get(f"/hw/issues/{i.pk}/edit/").content.decode()
        self.assertIn('<script id="gi-people-data" type="application/json">[["chaoz", "Chao Zhang"]]</script>', html)
        self.assertIn('value="Olga Old (old)"', html)
        self.assertIn('role="combobox" aria-autocomplete="list" aria-expanded="false" aria-controls="gi-people">'
                      '<div class="gi-pick-list" id="gi-people" role="listbox" aria-label="People" hidden></div>', html)
        self.assertNotIn("<datalist", html)                                                # the page's own list, not the browser's
        self.client.post(f"/hw/issues/{i.pk}/edit/", {"title": "T", "consortium": HVS, "responsible": "Olga Old (old)"})
        self.assertEqual(Issue.objects.get(pk=i.pk).responsible, "old")                    # saved as shown: still her username

    def test_an_inactive_coordinator_of_the_copy_is_asked_of_hwdb(self):
        _person("anselmo", "Anselmo Cervera", "fd-hd-hvs-coordinator", active=False)
        i = issues.open_issue(_fields(), "chaoz")
        self.assertNotIn(f'href="/hw/issues/{i.pk}/edit/"', self.client.get(f"/hw/issues/{i.pk}/").content.decode())

    def test_a_coordinator_in_the_copy_needs_no_call_to_hwdb(self):
        i = issues.open_issue(_fields(), "chaoz")
        with patch("explore.views.mint_for", side_effect=AssertionError("HWDB asked")), \
                patch("explore.views.FnalDbApiClient", side_effect=AssertionError("HWDB asked")):
            _person("anselmo", "Anselmo Cervera", "tester", "fd-hd-hvs-coordinator")
            html = self.client.get(f"/hw/issues/{i.pk}/").content.decode()
            self.assertIn(f'href="/hw/issues/{i.pk}/edit/"', html)
            r = self.client.post(f"/hw/issues/{i.pk}/comment/", {"status": "solution", "was": "discussion"})
            self.assertEqual(r.status_code, 302)
        self.assertEqual(Issue.objects.get(pk=i.pk).status, "solution")

    def test_one_the_copy_does_not_show_as_a_coordinator_is_asked_of_hwdb_as_before(self):
        _person("anselmo", "Anselmo Cervera", "tester")                                    # the copy predates the grant
        i = issues.open_issue(_fields(), "chaoz")
        self.assertNotIn(f'href="/hw/issues/{i.pk}/edit/"', self.client.get(f"/hw/issues/{i.pk}/").content.decode())
        s = self.client.session
        s["hwdb_roles_prod"] = [{"id": 9, "name": "fd-hd-hvs-coordinator"}]                # what whoami gave this login
        s.save()
        self.assertIn(f'href="/hw/issues/{i.pk}/edit/"', self.client.get(f"/hw/issues/{i.pk}/").content.decode())
