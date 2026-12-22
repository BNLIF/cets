"""Tests for the walkthroughs' pages (#276): the list off the recordings' folder, the player, the pictures
behind the login. The recorder is walkthroughs/recorder.py, run on its own.

    python manage.py test explore
"""

import json
import tempfile
from pathlib import Path

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings


def record(root, slug, area="Shipping", chapters=("Pack", "Pack", "Ship"), title="Ship a box", order=50):
    d = Path(root) / slug
    for size in ("laptop", "phone"):
        (d / size).mkdir(parents=True)
        for i in range(1, len(chapters) + 1):
            (d / size / f"{i}.jpg").write_bytes(b"\xff\xd8" + size.encode())
    frames = [{"mark": None, "hot": [1, 2, 3, 4], "w": 10, "h": 10} for _ in chapters]
    (d / "steps.json").write_text(json.dumps({
        "title": title, "area": area, "order": order, "summary": "A box.", "recorded": "2026-12-22T10:00:00+00:00",
        "steps": [{"chapter": c, "title": f"Step of {c}", "say": "</script><b>x</b>"} for c in chapters],
        "laptop": frames, "phone": frames}))


class WalkthroughsTest(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        s = override_settings(WALKTHROUGH_DIR=tmp.name)
        s.enable()
        self.addCleanup(s.disable)
        self.client.force_login(get_user_model().objects.create_user("w", "w@w.io", "pw"))

    def page(self, url):
        return self.client.get(url).content.decode()

    def test_the_list_is_the_folder_grouped_by_area(self):
        record(self.root, "ship-a-box")
        record(self.root, "find-an-item", area="Getting around", chapters=("Find",), title="Find an item")
        record(self.root, "odd", area="Something new", title="Odd one")
        record(self.root, ".new-half", title="Half recorded")
        (Path(self.root) / "broken").mkdir()
        (Path(self.root) / "broken" / "steps.json").write_text("{")
        with self.assertLogs("explore.walkthroughs", "WARNING"):
            html = self.page("/hw/walkthroughs/")
        order = [html.index(t) for t in ("Getting around", "Find an item", "<h2>Shipping</h2>", "Ship a box", "Something new", "Odd one")]
        self.assertEqual(order, sorted(order))
        self.assertIn('href="/hw/walkthroughs/ship-a-box/#step-3">Ship</a>', html)      # a part opens at its first step
        self.assertNotIn("find-an-item/#", html)                                        # one part alone: no parts shown
        self.assertNotIn("Half recorded", html)
        self.assertNotIn("Checklists</h2>", html)                                       # an area with nothing recorded

    def test_an_area_keeps_its_topics_order(self):
        record(self.root, "a", title="Second", order=2)
        record(self.root, "b", title="First", order=1)
        html = self.page("/hw/walkthroughs/")
        self.assertLess(html.index("First"), html.index("Second"))

    def test_nothing_recorded(self):
        self.assertIn("None recorded yet.", self.page("/hw/walkthroughs/"))
        with override_settings(WALKTHROUGH_DIR=self.root + "/none"):
            self.assertIn("None recorded yet.", self.page("/hw/walkthroughs/"))

    def test_player_carries_the_steps_and_where_its_pictures_are(self):
        record(self.root, "ship-a-box")
        html = self.page("/hw/dev/walkthroughs/ship-a-box/")
        self.assertIn('"base": "/hw/dev/walkthroughs/ship-a-box/"', html)
        self.assertNotIn("</script><b>x</b>", html)                                     # the words are data
        self.assertEqual(self.client.get("/hw/walkthroughs/none/").status_code, 404)

    def test_pictures(self):
        record(self.root, "ship-a-box")
        r = self.client.get("/hw/walkthroughs/ship-a-box/phone/2.jpg")
        self.assertEqual((r["Content-Type"], b"".join(r.streaming_content)), ("image/jpeg", b"\xff\xd8phone"))
        self.assertIn("private", r["Cache-Control"])
        for bad in ("ship-a-box/phone/9", "ship-a-box/tablet/1", "none/phone/1"):
            self.assertEqual(self.client.get(f"/hw/walkthroughs/{bad}.jpg").status_code, 404, bad)

    def test_all_of_it_needs_the_login(self):
        record(self.root, "ship-a-box")
        self.client.logout()
        for url in ("/hw/walkthroughs/", "/hw/walkthroughs/ship-a-box/", "/hw/walkthroughs/ship-a-box/phone/1.jpg"):
            r = self.client.get(url)
            self.assertEqual(r.status_code, 302, url)
            self.assertIn("/hw/login/", r["Location"])

    def test_in_the_more_menu_below_docs(self):
        html = self.page("/hw/walkthroughs/")
        menu = html[html.index('id="eh-more"'):]
        self.assertLess(menu.index(">Docs</a>"), menu.index('href="/hw/walkthroughs/" aria-current="page">Walkthroughs</a>'))
        self.assertIn('<a class="active" href="/hw/walkthroughs/">Walkthroughs</a>', html)      # the small screens' drawer


class SnapshotNamesTest(TestCase):
    """The examples fetched from HWDB keep no real person (walkthroughs/snapshot.py)."""

    def test_people_are_replaced_and_the_hardware_is_not(self):
        from walkthroughs.snapshot import PEOPLE, anonymous
        got = {"replies": {
            "components/X-1": {"data": {"creator": {"name": "Pat Realname", "username": "patr"}, "comments": "ask Pat Realname, pat@lab.gov"}},
            "component-types/X": {"data": {"full_name": "D.Sys.Sub.Other Person", "part_type_id": "X", "comments": "by Other  Person"}},
            "components/X-1/images": {"data": [{"image_name": "Sheet_patr_1.pdf", "creator": {"name": "Pat Realname"}}]},
            "roles": {"data": [{"id": 1, "name": "tester", "users": [{"full_name": "Third Human", "username": "third"}]}]},
        }, "files": {"7": '{"signees": [{"name": "Lead (Other Person)"}]}'}}
        out = anonymous(got, [("patr", "Pat Realname"), ("op", "Other Person"), ("third", "Third Human")])
        text = json.dumps({k: v for k, v in out["replies"].items() if k != "component-types/X"}) + json.dumps(out["files"])
        for real in ("Realname", "patr", "lab.gov", "Human", "Other Person"):
            self.assertNotIn(real, text)
        self.assertIn(out["replies"]["components/X-1"]["data"]["creator"]["name"], PEOPLE)
        self.assertEqual(out["replies"]["component-types/X"]["data"]["full_name"], "D.Sys.Sub.Other Person")     # a type's name
        self.assertNotIn("users", out["replies"]["roles"]["data"][0])
