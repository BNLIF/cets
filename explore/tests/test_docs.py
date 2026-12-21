"""Tests for the Docs page: curated external HWDB documentation links.

    python manage.py test explore
"""

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse


class DocsViewTest(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("dc", "d@d.io", "pw")
        self.client.force_login(self.user)

    def test_renders_key_links(self):
        html = self.client.get(reverse("explore:docs")).content.decode()
        self.assertIn("https://dune.github.io/computing-HWDB/index.html", html)
        self.assertIn("/apidoc/redoc", html)
        self.assertIn("https://edms.cern.ch/document/3416341", html)
        # navbar entry present and highlighted; Browse must not be
        self.assertIn(">Docs</a>", html)
        self.assertNotIn('active" href="/hw/browse/"', html)

    def test_api_doc_links_follow_instance(self):
        prod = self.client.get(reverse("explore:docs")).content.decode()
        self.assertIn("/cdb/apidoc/redoc", prod)
        dev = self.client.get("/hw/dev/docs/").content.decode()
        self.assertIn("/cdbdev/apidoc/redoc", dev)

    def test_mobile_drawer_scaffolding_renders(self):
        # #93: the aside doubles as the small-screen drawer — it carries a
        # mobile copy of the main nav and a scrim, and a page WITH a tree
        # must not be marked bare.
        html = self.client.get(reverse("explore:docs")).content.decode()
        self.assertIn('id="ex-scrim"', html)
        self.assertIn('class="ex-side-nav"', html)
        self.assertIn('<aside class="ex-side" id="ex-side"', html)

    def test_a_page_without_a_tree_marks_the_drawer_bare(self):
        # #93 safety net: a view that passes no sidebar still gets the nav
        # drawer on phones — the aside renders bare (hidden on desktop).
        from django.template.loader import render_to_string
        html = render_to_string("explore/base.html", {})
        self.assertIn('<aside class="ex-side ex-side-bare"', html)
        self.assertIn('class="ex-side-nav"', html)

    def test_anonymous_is_redirected_to_login(self):
        self.client.logout()
        resp = self.client.get(reverse("explore:docs"))
        self.assertEqual(resp.status_code, 302)
        self.assertIn("login", resp["Location"])


class PlotsGuideTest(TestCase):
    """The Plots page guide: the page's panes first, the Draw syntax as one
    section; the "? syntax" popover links it at #draw; the Docs page lists it."""
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("dg", "g@g.io", "pw"))

    def test_guide_renders_every_section(self):
        html = self.client.get(reverse("explore:docs_plots")).content.decode()
        for anchor in ("data", "cuts", "series", "chart", "share", "draw"):
            self.assertIn(f'<h2 id="{anchor}">', html)
        for anchor in ("expr", "keys", "index", "values", "ops", "funcs", "lists", "select", "bins", "option", "examples", "root"):
            self.assertIn(f'<h3 id="{anchor}">', html)
        self.assertIn("<code>00120..06000</code>", html)
        self.assertIn("<code>TTree::Draw(expression, selection, option)</code>", html)
        self.assertIn("<code>V[][2]</code> or <code>V[*][2]</code>", html)
        self.assertIn("<code>expr &gt;&gt; hpk(50, 30, 60)</code>", html)
        self.assertIn('<button class="eh-nav-item eh-more-btn active" type="button" popovertarget="eh-more">More<i></i></button>', html)   # Docs is under More (Chao 2026-12-21)
        self.assertIn('<a href="/hw/docs/" aria-current="page">Docs</a>', html)

    def test_docs_page_and_popover_link_the_guide(self):
        url = reverse("explore:docs_plots")
        self.assertEqual(url, "/hw/docs/plots/")
        docs = self.client.get(reverse("explore:docs")).content.decode()
        self.assertIn(f'<a class="dc-row" href="{url}">', docs)
        self.assertIn("Plots page", docs)

    def test_anonymous_is_redirected_to_login(self):
        self.client.logout()
        resp = self.client.get(reverse("explore:docs_plots"))
        self.assertEqual(resp.status_code, 302)
        self.assertIn("login", resp["Location"])


class ChecklistEditorGuideTest(TestCase):
    """The checklist editor's header links a full guide page; the Docs page
    lists it under HWDB Explorer."""
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("cg", "c@c.io", "pw"))

    def test_guide_renders_every_section(self):
        html = self.client.get(reverse("explore:docs_checklist_editor")).content.decode()
        for anchor in ("checklist", "sections", "placing", "types", "number", "table", "steps", "static", "pid", "plot", "assembly", "text", "json", "fill"):
            self.assertIn(f'<h2 id="{anchor}">', html)
        self.assertIn("<code>Total = C1 + C2*(C3/C4)</code>", html)
        self.assertIn("<pre>Board 1 @ 4.5, 8\n", html)
        self.assertIn('<button class="eh-nav-item eh-more-btn active" type="button" popovertarget="eh-more">More<i></i></button>', html)   # Docs is under More (Chao 2026-12-21)
        self.assertIn('<a href="/hw/docs/" aria-current="page">Docs</a>', html)

    def test_docs_page_links_the_guide(self):
        url = reverse("explore:docs_checklist_editor")
        self.assertEqual(url, "/hw/docs/checklist-editor/")
        docs = self.client.get(reverse("explore:docs")).content.decode()
        self.assertIn(f'<a class="dc-row" href="{url}">', docs)
        self.assertIn("Checklist editor", docs)

    def test_anonymous_is_redirected_to_login(self):
        self.client.logout()
        resp = self.client.get(reverse("explore:docs_checklist_editor"))
        self.assertEqual(resp.status_code, 302)
        self.assertIn("login", resp["Location"])


class PermissionsDocTest(TestCase):
    """Chao 2026-10-09: the who-may-write-what page, each rule tagged by how it was established."""

    def test_page_and_index_link(self):
        self.client.force_login(get_user_model().objects.create_user("w", "w@w.io", "pw"))
        html = self.client.get(reverse("explore:docs_permissions")).content.decode()
        self.assertIn("<h1>Who may write what</h1>", html)
        self.assertIn("the flag without the role is refused.", html)
        self.assertNotIn("How we know", html)        # provenance stays in a template comment (Chao 2026-10-09)
        self.assertNotIn("2026-10-08", html)
        self.assertIn("one of the type’s <b>coordinator</b> roles (below)", html)   # Chao 2026-12-05: a production table is its coordinators'
        self.assertIn('<h2 id="coordinators">Coordinator roles</h2>', html)
        self.assertIn("<b>Some accounts are limited to production tables.</b>", html)   # Chao 2026-12-07: a named list, not "a coordinator role alone"
        # Hajime 2026-10-12: linking also needs one of the four statuses; the type-attachment
        # row: a role is enough, no administrator flag (dev 2026-12-05, chaoz without the flag)
        self.assertIn("<td>Link an item as a sub-component</td>", html)
        self.assertIn("<b>QA/QC Tests – Use As Is</b>", html)
        self.assertIn("<b>one of the type’s roles</b>. The administrator flag is not needed, and the flag without the role is refused.", html)
        self.assertIn("Each warning links here.", html)
        self.assertIn("<th>Account</th><th>May</th><th>May not</th>", html)   # the reverse table (Chao 2026-10-09)
        self.assertIn("<td>Holder of a type’s role</td>", html)
        index = self.client.get(reverse("explore:docs")).content.decode()
        self.assertIn('href="/hw/docs/permissions/"', index)
        self.assertIn("Who may write what", index)
