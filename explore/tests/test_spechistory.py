"""Tests for a type's Spec history (#260): what turned one version of the
Item Specs template into the next, the rows of the page, the page itself and
its link on the type page. HWDB is mocked.

    python manage.py test explore.tests.test_spechistory
"""

from __future__ import annotations

from unittest import mock

import requests
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from explore import navigation, spechistory
from explore.models import HierarchyNode as H
from explore.tests.test_events import _node

CRATE = "D00100100001"
PAGE = f"/hw/dev/type/{CRATE}/specs/"

# the uTCA crate's log as Hajime sent it, 2026-12-08: version 5 is the coordinator role's PATCH
SPECS = [
    {"version": 0, "created": "2025-01-08 09:45:59-06:00", "creator": "V. Galymov",
     "datasheet": {"CUs": [], "Shipped in": "", "Delivered in": ""}},
    {"version": 2, "created": "2026-12-03 04:45:37-06:00", "creator": "V. Galymov",
     "datasheet": {"CUs": [], "Shipped in": "", "Delivered in": "", "AMC SW Configs": {"SW1": None, "SW2": None}}},
    {"version": 3, "created": "2026-12-03 04:53:04-06:00", "creator": "V. Galymov",
     "datasheet": {"CUs": [], "Shipped in": "", "Delivered in": "", "AMC SW Configs": {"SW1": 1, "SW3": None}}},
    {"version": 4, "created": "2026-12-03 05:33:49-06:00", "creator": {"id": 9, "name": "V. Galymov"},
     "datasheet": {"CUs": [], "AMC SW Config": ""}},
    {"version": 5, "created": "2026-12-07 12:12:32-06:00", "creator": "Chao Zhang",
     "datasheet": {"CUs": [], "AMC SW Config": ""}},
    {"version": 6, "created": "2026-12-08 08:00:00-06:00", "creator": "Chao Zhang",
     "datasheet": {"AMC SW Config": "", "CUs": []}},
]


class ChangesTest(TestCase):
    def test_keys_added_removed_and_changed(self):
        rows = spechistory.changes({"A": 1, "B": {"x": 1, "y": [1, 2]}, "C": None},
                                   {"A": 1, "B": {"x": 2, "y": [1, 2], "z": {}}, "D": "new"})
        self.assertEqual(rows, [
            {"kind": "changed", "path": "B › x", "old": "1", "new": "2"},
            {"kind": "added", "path": "B › z", "old": "", "new": "{}"},
            {"kind": "removed", "path": "C", "old": "null", "new": ""},
            {"kind": "added", "path": "D", "old": "", "new": '"new"'},
        ])
        self.assertEqual(spechistory.changes({"A": {"x": 1}}, {"A": {"x": 1}}), [])
        # an object turned into something else, and a list, are compared whole
        self.assertEqual(spechistory.changes({"A": {"x": 1}, "L": [1]}, {"A": None, "L": [1, 2]}), [
            {"kind": "changed", "path": "A", "old": '{"x": 1}', "new": "null"},
            {"kind": "changed", "path": "L", "old": "[1]", "new": "[1, 2]"}])
        self.assertEqual(spechistory.changes(None, {}), [{"kind": "changed", "path": "", "old": "null", "new": "{}"}])

    def test_versions_newest_first_each_against_the_one_before(self):
        rows = spechistory.versions(list(reversed(SPECS)))       # whatever order HWDB sends
        self.assertEqual([r["version"] for r in rows], [6, 5, 4, 3, 2, 0])
        self.assertEqual([r["what"] for r in rows], ["order", "same", "changed", "changed", "changed", "first"])
        self.assertEqual(rows[1]["creator"], "Chao Zhang")
        self.assertEqual(rows[2]["creator"], "V. Galymov")       # HWDB's creator as an object
        self.assertEqual(rows[1]["changes"], [])
        self.assertEqual([(c["kind"], c["path"]) for c in rows[2]["changes"]], [
            ("removed", "Shipped in"), ("removed", "Delivered in"), ("removed", "AMC SW Configs"), ("added", "AMC SW Config")])
        self.assertEqual([(c["kind"], c["path"], c["old"], c["new"]) for c in rows[3]["changes"]], [
            ("changed", "AMC SW Configs › SW1", "null", "1"), ("removed", "AMC SW Configs › SW2", "null", ""),
            ("added", "AMC SW Configs › SW3", "", "null")])
        self.assertEqual(rows[-1]["template"], '{\n  "CUs": [],\n  "Shipped in": "",\n  "Delivered in": ""\n}')
        self.assertEqual(spechistory.versions(None), [])
        self.assertEqual(spechistory.versions([]), [])


class PageTest(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("w", "w@w.io", "pw"))
        H.objects.create(instance="dev", level=H.LEVEL_TYPE, system_id=1, system_name="Sys",
                         subsystem_id=1, subsystem_name="Sub", name="uTCA crate",
                         part_type_id=CRATE, full_name="x",
                         tests_synced_at=timezone.now(), shipments_synced_at=timezone.now())
        self.api = mock.MagicMock()
        self.api.get_component_type.return_value = {"data": {"id": 7, "full_name": "D.Sys.Sub.uTCA crate",
                                                             "properties": {"specifications": SPECS}}}

    def _get(self):
        with mock.patch("explore.views.mint_for", return_value="bearer"), \
             mock.patch("explore.views.FnalDbApiClient", return_value=self.api):
            return self.client.get(PAGE)

    def test_page(self):
        html = self._get().content.decode()
        self.api.get_component_type.assert_called_once_with(CRATE, history=True)       # one read, every version
        self.assertIn("<title>Spec history · D00100100001 · HWDB Explorer</title>", html)
        self.assertIn('<span class="sep">›</span>Spec history', html)
        self.assertIn("uTCA crate · Item Specs template · 6 versions in HWDB, 4 with a change</p>", html)
        # the role's PATCH: a version that changed nothing
        self.assertIn('<tr class="sh-same">\n      <td class="sh-nowrap">5</td>\n      <td class="sh-nowrap">2026-12-07 12:12:32-06:00</td>\n'
                      '      <td class="sh-nowrap">Chao Zhang</td>\n      <td>No change</td>', html)
        self.assertEqual(html.count("No change</td>"), 1)
        self.assertIn('<li><span class="sh-kind">removed</span><code>Shipped in</code> <code class="sh-old">&quot;&quot;</code></li>', html)
        self.assertIn('<li><span class="sh-kind">added</span><code>AMC SW Config</code> <code>&quot;&quot;</code></li>', html)
        self.assertIn('<li><span class="sh-kind">changed</span><code>AMC SW Configs › SW1</code> <code class="sh-old">null</code> → <code>1</code></li>', html)
        self.assertIn("Same keys and values, in another order", html)
        self.assertIn("First version", html)
        self.assertEqual(html.count("<details><summary>Template</summary>"), 5)        # every version but the unchanged one
        self.assertLess(html.index('<td class="sh-nowrap">6</td>'), html.index('<td class="sh-nowrap">0</td>'))   # newest first

    def test_a_type_with_no_version_and_one_that_cannot_be_read(self):
        self.api.get_component_type.return_value = {"data": {"id": 7, "properties": {"specifications": []}}}
        self.assertIn("HWDB holds no version of this type’s template.", self._get().content.decode())
        # Hajime 2026-12-08, dev D00599800007: HWDB fails on the history and gives the plain record —
        # its words on the page, and the latest version from the plain read
        resp = mock.Mock(status_code=500)
        resp.json.return_value = {"status": "ERROR", "message": "response validation error"}
        broken = requests.HTTPError("500 Internal Server Error for …/component-types/X: response validation error", response=resp)

        def read(tid, history=False):
            if history:
                raise broken
            return {"data": {"id": 7, "properties": {"specifications": [SPECS[4]]}}}
        self.api.get_component_type.side_effect = read
        r = self._get()
        self.assertEqual(r.status_code, 200)                                           # no redirect to another page
        html = r.content.decode()
        self.assertIn('<div class="es-flash error">HWDB did not give this type’s versions — 500 Internal Server Error for …/component-types/X: '
                      'response validation error</div>', html)
        self.assertIn('<td class="sh-nowrap">5</td>', html)
        self.assertIn("The latest version — the earlier ones were not read", html)
        self.assertNotIn("First version", html)
        self.assertNotIn("with a change", html)
        self.assertEqual(html.count("<details><summary>Template</summary>"), 1)
        # nothing read at all: the error alone
        self.api.get_component_type.side_effect = requests.ConnectionError("down")
        html = self._get().content.decode()
        self.assertIn("HWDB did not give this type’s versions — down</div>", html)
        self.assertNotIn("<table", html)
        self.assertNotIn("HWDB holds no version", html)
        self.api.get_component_type.side_effect = None
        self.api.get_component_type.return_value = {"data": "no such type"}
        self.assertIn("HWDB did not give this type’s versions — no such type</div>", self._get().content.decode())

    def test_the_type_page_links_it(self):
        from explore.models import ConsortiumTypeOverride
        sipm = "D00400300001"
        _node(sipm)
        url = navigation.leaf_path_for("prod", sipm)
        html = self.client.get(url).content.decode()
        # Chao 2026-12-08: the ID is the link to the type's own page in HWDB — plain text until the lazy request has the record's id
        self.assertIn(f'<dt>Part type ID</dt><dd><a id="ht-link" target="_blank" rel="noopener" title="The type’s own page in the FNAL HWDB: '
                      f'its roles, manufacturers and Item Specs">{sipm}<span aria-hidden="true" hidden> &#x2197;</span></a>'
                      f'<span class="sep">·</span><a href="/hw/type/{sipm}/specs/" title="Every version of the type’s Item Specs template, '
                      'and what each one changed">Spec history</a></dd>', html)
        self.assertIn('if (ht && j.hwdb_type_url) { ht.href = j.hwdb_type_url; ht.querySelector("span").hidden = false; }', html)
        # the type's items in HWDB: from the Items line
        records = (f'<span class="sep">·</span><a href="https://dbweb2.fnal.gov:8443/cdb/view/components?pa={sipm}" target="_blank" rel="noopener" '
                   'title="This type’s items in the FNAL HWDB">Records in HWDB <span aria-hidden="true">&#x2197;</span></a></dd>')
        self.assertIn(records, html)
        self.assertLess(html.index("Items in HWDB</dt>"), html.index(records))
        self.assertEqual(html.count("Records in HWDB"), 1)
        ConsortiumTypeOverride.objects.create(instance="prod", part_type_id=sipm)   # no Items line: beside the ID
        html = self.client.get(url).content.decode()
        self.assertIn('Spec history</a>' + records, html)
        self.assertNotIn("Items in HWDB</dt>", html)
