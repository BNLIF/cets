"""Open and follow a technical issue: the Explorer's own list of issues, nothing of it in HWDB."""
import datetime as dt

from django.utils import timezone

from explore import issues
from explore.models import HwdbPerson, Issue
from walkthroughs.dev import Dev, copy_rows
from walkthroughs.steps import click, day, fill, go, pick

TITLE = "Open and follow a technical issue"
AREA = "Production and installation"
ORDER = 3
SUMMARY = "Find an issue, open a new one, add comments and dated statuses, and see what is new for you."

START = "/hw/issues/"
CRP, CE, PDS = "Z00100200003", "Z00100200006", "Z00100200009"      # prod's production tables: FD-VD CRP, FD CE, FD-VD PDS
NEW = "Example: cable connector loosens during cold cycles"
MINE = "Example: bias voltage drifts in the long test"
OTHERS = "Example: shipping frame touches the edge"
TEXT = ("Some connectors were loose after the third cold cycle.\n\n"
        "- Seen on **FEMB** cables from the first batch\n- The latch looks intact\n\nCan @robin check the second batch?")

MENU = ".gi-menu:has(summary:has-text('Consortium'))"
CRUMB = ".gi-crumbs a:has-text('Issues')"


def ISSUE(title):
    return f".gi-title:has-text('{title}')"


STEPS = [
    ("Find", "Open the list of issues",
     "This page lists the technical problems that people are working on. The issues shown here are only examples. An issue that you open is real and everyone sees it, so do not open one for practice. To filter the list, open “Consortium”.",
     [], ".gi-box", f"{MENU} summary"),
    ("Find", "Filter by consortium",
     "Choose one, and only its issues stay. “Impact”, “Status” and “Responsible” work the same way, and you can combine them.",
     [], f"{MENU} > div", f"{MENU} a:has-text('FD CE')"),
    ("Find", "See the filtered list",
     "The list now shows the issues of FD CE. The colored label is the status. To see how long each one has been open, choose “Timeline”.",
     [], ".gi-box", ".gi-view a:has-text('Timeline')"),
    ("Find", "Read the timeline",
     "Each bar starts on the day the issue was opened. Its color changes when the status changes. If your problem is not in the list, choose “New issue”.",
     {"laptop": [], "phone": click(".gi-tl tbody tr:last-child .gi-took")}, ".gi-tlwrap", ".gi-top a:has-text('New issue')"),
    ("Open", "Describe the problem",
     "Give it a short, clear title. Then say what you saw, on which parts, and what you have tried. Type @ and a name to call a person to the issue. “Preview” shows how the text will look.",
     fill(title=NEW, description=TEXT), ".gi-ed", ".gi-edtabs [data-tab=preview]"),
    ("Open", "Say whose it is",
     "Choose the consortium and what the problem affects. “Responsible” is the person who will follow it up: type a name and pick it from the list. Leave it empty if you do not know. Then choose “Create”.",
     pick("consortium", CE) + [("check", "[name=impacts][value=Production]", None), ("check", "[name=impacts][value=Installation]", None)]
     + fill(responsible="Lee") + click("#gi-people [role=option]"), ".gi-aside", "button:has-text('Create')"),
    ("Open", "Your issue is open",
     "Everyone who can log in can read it and comment. The responsible person and the people you called see it marked as new. Go back to “Issues”.",
     [], ".gi-thread", CRUMB),
    ("Update", "Find the issues assigned to you",
     "The links at the left show your own issues; on a phone they are behind ☰. “Assigned to me” lists those where you are the responsible person.",
     [], {"laptop": ".gi-mine", "phone": None}, {"laptop": ".gi-mine a:has-text('Assigned to me')", "phone": "#side-toggle"},
     go(START + "?me=assigned")),
    ("Update", "Open the issue",
     "Here is one that waits for you. A dot before the title means there is something new since you last opened it.",
     [], None, ISSUE(MINE)),
    ("Update", "Write a comment",
     "Say what you found, then choose “Comment”. As in the description, @ and a name calls a person.",
     fill(text="The drift follows the supply, not the module. @jo can you repeat the test with the spare supply?"), "#gi-newform .gi-ed", "#gi-submit"),
    ("Update", "Change the status",
     "Pick the new status. If it was true some days ago, set the date in “as of”: the timeline uses this date. Then choose “Set status”. Only the person who opened the issue, the responsible person and coordinators can do this.",
     pick("status", "solution") + [("fill", "#gi-newform [name=date]", day(-2)[:10])], "#gi-newform .gi-foot", "#gi-submit"),
    ("Update", "Check the thread",
     "The status is added with its date. Every change stays here, with who made it, so the history of the problem is complete.",
     [], ".gi-ev:has-text('Solution found')", CRUMB),
    ("Follow", "Pick an issue to follow",
     "An issue can interest you even when it is not yours. Open it.",
     [], None, ISSUE(OTHERS)),
    ("Follow", "Subscribe",
     "“Subscribe” is in the last part of the fields. You are subscribed already to issues that you opened, commented on, or were called to.",
     [], None, ".gi-aside button:has-text('Subscribe')"),
    ("Follow", "You follow it now",
     "The Explorer does not send emails. It marks what is new on its own pages. “Unsubscribe” stops it. Go back to “Issues”.",
     [], ".gi-aside section:last-child", CRUMB),
    ("Follow", "See what you follow",
     "“Subscribed” lists the issues you follow. “Unread” lists those with something new, and your initials at the top right carry the number.",
     go(START + "?me=subscribed"), ".gi-box", None),
]


def setup():
    copy_rows("ConsortiumTypeOverride", "instance = 'prod'")
    copy_rows("HierarchyNode", "instance = 'prod' and part_type_id in (select part_type_id from explore_consortiumtypeoverride where instance = 'prod')")
    for n, (u, name) in enumerate((("trainee", "Sam Trainee"), ("robin", "Robin Example"), ("jo", "Jo Example"), ("lee", "Lee Example"))):
        HwdbPerson.objects.create(user_id=100 + n, username=u, full_name=name, roles=[], active=True, synced_at=timezone.now())
    ago = lambda n: timezone.localdate() - dt.timedelta(days=n)   # noqa: E731
    for title, cons, impacts, resp, by, text, statuses in (
        ("Example: label glue fails at low temperature", CE, ["Production"], "jo", "robin", "Labels fall off after one cold cycle.",
         [("discussion", 150), ("investigation", 120), ("solution", 80), ("completed", 60)]),
        ("Example: light leak at the fiber port", PDS, ["Design"], "lee", "jo", "Seen in two modules.", [("discussion", 95), ("understood", 40)]),
        (OTHERS, CRP, ["Shipping", "Design"], "robin", "jo", "The foam is too thin at one corner.",
         [("discussion", 70), ("investigation", 45)]),
        ("Example: one chip lot fails more often", CE, ["Production"], "robin", "lee", "More chips of this lot fail the cold test.",
         [("discussion", 60), ("investigation", 50), ("understood", 20)]),
        (MINE, CE, ["Production", "Installation"], "trainee", "robin", "The bias voltage moves slowly when the module is cold.",
         [("discussion", 33), ("investigation", 21)]),
        ("Example: cable tray blocks the ladder", CE, ["Installation"], "", "lee", "The tray and the ladder use the same space.", [("discussion", 9)])):
        i = issues.open_issue({"title": title, "consortium": cons, "impacts": impacts, "responsible": resp, "description": text, "links": []},
                              by, status=statuses[0][0], day=ago(statuses[0][1]))
        for st, n in statuses[1:]:
            issues.add(i, resp or by, status=st, day=ago(n))
        if title in (MINE, OTHERS):
            note = "Same result with new cables." if title == MINE else "A thicker foam is ordered."
            issues.add(i, "robin", text=note)
            i.events.filter(text=note).update(date=ago(5))
        i.subscriptions.filter(username="trainee").update(seen_at=timezone.now() - dt.timedelta(days=10))      # Robin's comment is new
        for e in i.events.all():        # entered on the day each is of
            i.events.filter(pk=e.pk).update(at=timezone.make_aware(dt.datetime.combine(e.date, dt.time(12))))
    return Dev(me=["tester"])


def check(test, dev):
    new, mine, others = (Issue.objects.get(title=t) for t in (NEW, MINE, OTHERS))
    test.assertEqual((new.opened_by, new.responsible, new.consortium, new.impacts), ("trainee", "lee", CE, ["Production", "Installation"]))
    test.assertEqual(mine.status, "solution")
    test.assertTrue(issues.subscribed(others, "trainee"))
    test.assertIn(mine.pk, issues.unread("jo"))
