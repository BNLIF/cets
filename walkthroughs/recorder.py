"""Record the walkthroughs (#276): each topic's steps run in a headless browser against the real pages, HWDB
replaced by the stand-in. See README.md.

    python manage.py test walkthroughs.recorder                  # every topic
    python manage.py test walkthroughs.recorder -k ship_a_box    # one

Not named test*.py, so ``manage.py test`` leaves it out. Each step fills what it says, takes the whole page as a
picture, notes where the marked fields and the next click are, then clicks. A control that is gone fails the run,
and the topic's last recording stays.
"""
import importlib
import json
import os
import pathlib
import pkgutil
import re
import shutil
import threading
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.staticfiles.handlers import StaticFilesHandler
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings
from django.utils import timezone

from walkthroughs import topics

os.environ.setdefault("DJANGO_ALLOW_ASYNC_UNSAFE", "1")     # Playwright runs its own loop in this thread
SIZES = {"laptop": {"viewport": {"width": 1040, "height": 700}, "device_scale_factor": 1.5},
         "phone": {"viewport": {"width": 390, "height": 780}, "device_scale_factor": 2, "has_touch": True}}
PLACE = ("e => { const r = e.getBoundingClientRect();"
         " return [r.x + scrollX, r.y + scrollY, r.width, r.height].map(Math.round) }")


class _OneAtATime(StaticFilesHandler):
    """The test server's threads share one in-memory database connection; two requests at once kill it."""
    lock = threading.Lock()

    def __call__(self, environ, start_response):
        with self.lock:
            return super().__call__(environ, start_response)


def _no_network(self, method, url, *a, **k):
    raise RuntimeError(f"a recording must not call out: {method} {url}")


class _Recording:
    """One topic at both sizes; the class below each topic's name is this one with its module."""

    static_handler = _OneAtATime

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.slug = cls.topic.__name__.rsplit(".", 1)[-1].replace("_", "-")
        cls.root = pathlib.Path(settings.WALKTHROUGH_DIR)
        cls.new = cls.root / f".new-{cls.slug}"
        shutil.rmtree(cls.new, ignore_errors=True)
        cls.frames = {}

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        if set(cls.frames) == set(SIZES):       # both sizes came through: replace the topic whole
            t = cls.topic
            (cls.new / "steps.json").write_text(json.dumps({
                "title": t.TITLE, "area": t.AREA, "summary": t.SUMMARY,
                "order": getattr(t, "ORDER", 50), "recorded": timezone.now().isoformat(timespec="seconds"),
                "steps": [{"chapter": c, "title": n, "say": s} for c, n, s, *_ in t.STEPS], **cls.frames},
                ensure_ascii=False, indent=1))
            shutil.rmtree(cls.root / cls.slug, ignore_errors=True)
            cls.new.rename(cls.root / cls.slug)
            print(f"\nrecorded {cls.root / cls.slug}")
        else:                                   # one size alone, or a failure: to look at, and gone at the next run
            print(f"\nnot complete, left in {cls.new}")

    def test_laptop(self):
        self.record("laptop")

    def test_phone(self):
        self.record("phone")

    @override_settings(PUBLIC_ORIGIN="https://explorer.example.org")     # what the pages print as their own address
    def record(self, size):
        from playwright.sync_api import sync_playwright
        out = self.new / size
        out.mkdir(parents=True)
        self.client.force_login(get_user_model().objects.create_user("trainee", "sam@example.org", "pw"))
        hwdb = self.topic.setup()
        api = getattr(hwdb, "api", hwdb)
        self.names(hwdb)
        frames, errors = [], []
        with mock.patch("explore.views.mint_for", return_value="b"), \
             mock.patch("explore.views.FnalDbApiClient", return_value=api), \
             mock.patch("explore.events.FnalDbApiClient", return_value=api), \
             mock.patch("explore.hierarchy.FnalDbApiClient", return_value=api), \
             mock.patch("explore.shipments.FnalDbApiClient", return_value=api), \
             mock.patch("requests.sessions.Session.request", _no_network), sync_playwright() as pw:
            browser = pw.chromium.launch()
            ctx = browser.new_context(reduced_motion="reduce", **SIZES[size])
            ctx.add_cookies([{"name": "sessionid", "value": self.client.cookies["sessionid"].value, "url": self.live_server_url}])
            ctx.add_init_script("try { localStorage.setItem('exSideCollapsed', '1') } catch (e) {}")     # the folders stay shut
            page = ctx.new_page()
            page.set_default_timeout(8000)
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("dialog", lambda d: d.accept())                 # "are you sure": yes
            page.route("**/scan/feed/**", lambda r: r.abort())      # a poller; the test server has one database connection
            page.goto(self.live_server_url + self.topic.START, wait_until="networkidle")
            for i, (_chapter, title, _say, do, mark, hot, *instead) in enumerate(self.topic.STEPS, 1):
                do, mark, hot = (v[size] if isinstance(v, dict) else v for v in (do, mark, hot))
                with self.subTest(step=i, title=title):
                    self.act(page, do)
                    page.evaluate("document.activeElement && document.activeElement.blur(); scrollTo(0, 0)")
                    frame = {"mark": self.place(page, mark), "hot": self.place(page, hot)}
                    # over an open dialog's backdrop only the window: the backdrop is no taller than that
                    dialog = page.locator("dialog[open]").count() > 0
                    page.screenshot(path=str(out / f"{i}.jpg"), full_page=not dialog, type="jpeg", quality=80)
                    # wider than the window where the page overflows it
                    frame["w"], frame["h"] = page.evaluate(
                        "d => d ? [innerWidth, innerHeight] : [document.documentElement.scrollWidth, document.documentElement.scrollHeight]", dialog)
                    frames.append(frame)
                    if instead:
                        self.act(page, instead[0])
                    elif hot:
                        el = page.locator(hot).first
                        el.evaluate("e => { const a = e.closest('a[target]'); if (a) a.removeAttribute('target') }")     # stay in this tab
                        el.click()
                    if hot:
                        page.wait_for_load_state("networkidle")
                        page.wait_for_timeout(250)
                    continue
                break       # a failed step: the ones after it would only fail too
            browser.close()
        self.assertEqual(errors, [])
        self.assertEqual(len(frames), len(self.topic.STEPS))
        self.topic.check(self, hwdb)
        self.frames[size] = frames

    def names(self, hwdb):
        """Every PID and type id a caption names is real, or one of the reader's own."""
        if not hasattr(hwdb, "made"):
            return
        for _c, title, say, *_ in self.topic.STEPS:
            for word in re.findall(r"\b[A-Z]\d{11}(?:-\d{5})?\b", f"{title} {say}"):
                if word not in hwdb.made:
                    hwdb.record(word) if "-" in word else hwdb.type(word)

    def act(self, page, do):
        for kind, selector, value in do:
            if kind == "go":
                page.goto(self.live_server_url + value, wait_until="networkidle")
                continue
            el = page.locator(selector).first
            if kind == "fill":
                el.fill(value)
            elif kind == "click":
                el.click()
            elif kind == "press":
                el.press(value)
            elif kind == "check":
                el.check()
            elif kind == "select":
                el.select_option(value)
            elif kind == "file":
                el.set_input_files(value)

    @staticmethod
    def place(page, selector):
        if not selector:
            return None
        el = page.locator(selector).first
        el.wait_for(state="visible")
        return el.evaluate(PLACE)


for _m in pkgutil.iter_modules(topics.__path__):
    globals()[_m.name] = type(_m.name, (_Recording, StaticLiveServerTestCase), {
        "topic": importlib.import_module(f"walkthroughs.topics.{_m.name}"), "__module__": __name__})
