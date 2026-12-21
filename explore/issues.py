"""Issues (#268, #269, #270 — Anselmo + Chao 2026-12-19): a tracker of
technical issues, GitHub's in shape and in look, in the Explorer's own
tables.

Anselmo asked for the table of outstanding technical issues of his I&I
workshop talk to be monitored in the Explorer. Chao: it lives here and not
in HWDB (many small writes, and a history wanted as rows), anyone with a
login opens an issue, who may do what follows GitHub's issues, and the
pages "closely resemble the Github UI since it's proven to be good" — a
flat list with Open and Closed and filters over it, an issue as a thread
of comments and status changes beside its fields.

An issue's group is a consortium — one of the production page's tables
(Chao 2026-12-19: "group should follow the virtual consortium listed in the
production page"), prod's, the issues being one list on every instance. Its
name and its detector are read off the mirror as that page reads them.

``Issue`` holds an issue and ``IssueEvent`` its thread: every status it
took and every comment. A status may be entered with a past date; the
issue's status is its latest by that date. This module is the rules — the
statuses, who may, what a form may hold — the list's rows and the thread's
lines; the views are thin.

Who may (#268): any login opens an issue and comments. An issue's title,
description, consortium, impacts, links and responsible are its opener's
and a coordinator's to change (GitHub: the author, and Triage and above).
Its status is theirs too, and the responsible's (Chao 2026-12-19, beyond
GitHub, where an assignee has no right of their own). A comment is its
author's to edit and delete, and a coordinator's. A coordinator is a login
holding a ``*-coordinator`` role in HWDB — the views say who is one.
"""

from __future__ import annotations

import csv
import io
import re
from datetime import date

from django.db.models import Count, Max, Min, Q
from django.utils import timezone
from django.utils.html import escape

from . import curation, people, production
from .models import HierarchyNode, Issue, IssueEvent, IssueSubscription

# key, label, open — in the order the select offers them; the talk's words,
# and "Not an issue" for one filed by mistake (nothing is deleted)
STATUSES = [
    ("discussion", "Needs discussion", True),
    ("investigation", "Under investigation", True),
    ("understood", "Almost understood", True),
    ("solution", "Solution found", True),
    ("completed", "Completed", False),
    ("not_issue", "Not an issue", False),
]
STATUS_LABEL = {k: label for k, label, _ in STATUSES}
OPEN = {k for k, _, is_open in STATUSES if is_open}
NEW = "discussion"

IMPACTS = ["Design", "Production", "Shipping", "Installation"]
DETECTORS = [("HD", "FD-HD"), ("VD", "FD-VD"), ("", "FD-HD and FD-VD")]   # the consortium list's headings, as the production page's HD / VD
DETECTOR_LABEL = dict(DETECTORS)
SORTS = [("", "Newest"), ("old", "Oldest"), ("updated", "Recently updated"), ("long", "Longest")]
GROUPS = [("c", "Consortium"), ("i", "Impact"), ("s", "Status")]
MINE = [("assigned", "Assigned to me"), ("created", "Created by me"), ("mentioned", "Mentioning me"), ("subscribed", "Subscribed"), ("unread", "Unread")]   # #275: one's own issues, the list's sidebar — GitHub's, and in its order   # the list's and the Timeline's "Group" (Chao 2026-12-19: "a group by button/list which can also be applied to the list view")


def state_of(status: str) -> str:
    """The icon an issue of this status has, as GitHub's three: ``open``,
    ``done`` (closed as completed), ``not`` (closed as not planned)."""
    return "open" if status in OPEN else "not" if status == "not_issue" else "done"


# #273 (Chao 2026-12-19: "For issues not in the consortium, you can create an 'others' category"): the choice after the
# production page's tables, for an issue that is none of theirs — the talk's DSS one; of no detector
OTHER = {"id": "other", "name": "Others", "detector": None}


def consortia() -> list[dict]:
    """The production page's tables — prod's consortium types in that
    page's order, each ``{id, name, detector}`` off the mirror as the page
    reads them (a type the mirror lacks goes by its id, under no
    detector) — and Others after them."""
    ids = curation.consortium_types("prod")
    nodes = {n.part_type_id: n for n in HierarchyNode.for_instance("prod")
             .filter(level=HierarchyNode.LEVEL_TYPE, part_type_id__in=ids)}
    return [{"id": t, "name": (nodes[t].name if t in nodes else "") or t,
             "detector": production.detector_of(nodes[t].full_name) if t in nodes else ""} for t in ids] + [dict(OTHER)]


def consortium_of(issue: Issue, among: list[dict] | None = None) -> dict:
    """The issue's consortium, ``{id, name, detector}`` — one no longer on
    the production page by its id."""
    for c in consortia() if among is None else among:
        if c["id"] == issue.consortium:
            return c
    return {"id": issue.consortium, "name": issue.consortium, "detector": ""}


def _bare(name) -> str:
    return str(name or "").strip().removeprefix("fnal:").lower()


def may(issue: Issue, actor: str, coordinator: bool) -> dict:
    """What ``actor`` may do to ``issue``: ``edit`` its fields, set its
    ``status``."""
    edit = coordinator or _bare(actor) == _bare(issue.opened_by)
    return {"edit": edit,
            "status": edit or bool(_bare(actor)) and _bare(actor) == _bare(issue.responsible)}


def may_change(event: IssueEvent, actor: str, coordinator: bool) -> bool:
    """Whether ``actor`` may edit or delete the comment: its author, a
    coordinator."""
    return coordinator or _bare(actor) == _bare(event.by)


def clean(post, allowed) -> tuple[dict, str]:
    """An issue's fields off the form, and what is wrong with them ("" when
    nothing is). The consortium is one of ``allowed`` (ids); impacts keep
    to the list's, in its order; a link left empty is dropped."""
    f = {
        "title": " ".join((post.get("title") or "").split())[:200],
        "consortium": (post.get("consortium") or "").strip(),
        "impacts": [i for i in IMPACTS if i in post.getlist("impacts")],
        "responsible": " ".join((post.get("responsible") or "").split())[:150],
        "description": (post.get("description") or "").replace("\r\n", "\n").strip(),
    }
    typed = [{"label": lb.strip(), "url": u.strip()} for lb, u in
             zip(post.getlist("link_label"), post.getlist("link_url")) if lb.strip() or u.strip()]
    f["links"] = production.normalize_links(typed)
    if not f["title"]:
        return f, "An issue needs a title."
    if f["consortium"] not in allowed:
        return f, "Pick the consortium from the list."
    if len(f["links"]) != len(typed):
        return f, "A link starts with http:// or https://."
    return f, ""


def add(issue: Issue, actor: str, text: str = "", status: str = "", day=None) -> IssueEvent | None:
    """A line onto the issue's thread: a comment, a status as of ``day``
    (today unless given), or the two in one. A status the issue has
    already as of that day is none; None when nothing is left to add. The
    issue's own status follows: its latest by date, so one dated before
    the latest fills the history in and changes nothing shown."""
    text = (text or "").replace("\r\n", "\n").strip()
    today = timezone.localdate()
    day = day or today
    if status:
        before = issue.events.exclude(status="").filter(date__lte=day).last()
        if before is not None and before.status == status:
            status = ""
    if not status:
        day = today   # a comment alone is of the day it was written
    if not status and not text:
        return None
    event = IssueEvent.objects.create(issue=issue, status=status, text=text, date=day, by=actor)
    issue.status = issue.events.exclude(status="").last().status
    issue.save()   # a comment too: the issue's last change
    follow(issue, actor, text)
    return event


def set_status(issue: Issue, status: str, actor: str, day=None) -> bool:
    """Give the issue a status as of ``day``; False when it has it already."""
    return add(issue, actor, status=status, day=day) is not None


def open_issue(fields: dict, actor: str, status: str = NEW, day=None) -> Issue:
    issue = Issue.objects.create(opened_by=actor, status=status, **fields)
    IssueEvent.objects.create(issue=issue, status=status, date=day or timezone.localdate(), by=actor)
    follow(issue, actor, issue.description, assigned=issue.responsible)
    return issue


def set_date(event: IssueEvent, day) -> bool:
    """#273 (Chao 2026-12-19: "the creator/responsible person can also edit
    the dates later"): move a status line — the opening's too — to another
    day; False when the line has no status, or the day is its own. A
    comment that came with the status goes with it. The issue's status
    follows: its latest by date."""
    if not event.status or day == event.date:
        return False
    event.date = day
    event.save()
    issue = event.issue
    issue.status = issue.events.exclude(status="").last().status
    issue.save()
    return True


def delete_status(event: IssueEvent, actor: str) -> bool:
    """Take a status off the issue's history (Chao 2026-12-21: one closed
    and reopened, "that completed status will show on the timeline which
    mess up the reports … allow deleting a previous status?"): the line
    keeps what it was and who deleted it, for the thread, and counts no
    more — the issue's status, the Timeline, the days it took and the
    export go by the statuses left. False for a line without a status
    and for the issue's first, which every issue keeps."""
    issue = event.issue
    if not event.status or event.pk == issue.events.order_by("pk").first().pk:
        return False
    event.status_deleted, event.status_deleted_by, event.status_deleted_at, event.status = event.status, actor, timezone.now(), ""
    event.save()
    issue.status = issue.events.exclude(status="").last().status
    issue.save()
    return True


# #275 (Chao 2026-12-21: "a way to 'notify' a user if they are mentioned (like '@ a user'); user can also subscribe to an
# issue; and see the issues that they created/be assigned/mentioned"): @username of a person the Explorer's copy of HWDB's
# people has — not an address' @, nor one inside a word
_MENTION = re.compile(r"(?<![\w@/.:-])@([A-Za-z0-9][A-Za-z0-9_-]*(?:\.[A-Za-z0-9_-]+)*)")


def mentions(text: str, names: dict | None = None) -> set[str]:
    """The usernames the text mentions — of ``names`` (``people.names()``,
    read when not given): a word after @ that is nobody's is no mention."""
    found = set(_MENTION.findall(text or ""))
    return found & set(people.names() if names is None else names) if found else found


def mentions_html(html: str, names: dict) -> str:
    """A text as the page draws it (``clmd_block``), its mentions marked —
    the name said on pointing at one. Not in code, nor in a link."""
    out, deep = [], 0
    for part in re.split(r"(<[^>]+>)", html):
        if part.startswith("<"):
            tag = re.match(r"</?(code|pre|a)\b", part)
            deep += tag is not None and (-1 if part.startswith("</") else 1)
        elif not deep and "@" in part:
            part = _MENTION.sub(lambda m: f'<span class="gi-mention" title="{escape(names[m.group(1)])}">@{m.group(1)}</span>'
                                if m.group(1) in names else m.group(0), part)
        out.append(part)
    return "".join(out)


def subscribed(issue: Issue, username: str) -> bool:
    return bool(_bare(username)) and issue.subscriptions.filter(username=_bare(username)).exists()


def subscribe(issue: Issue, username: str, on: bool = True) -> None:
    """Follow the issue, or with ``on`` false follow it no more. One who
    follows already keeps what they have read."""
    if not on:
        issue.subscriptions.filter(username=_bare(username)).delete()
    elif _bare(username):
        IssueSubscription.objects.get_or_create(issue=issue, username=_bare(username), defaults={"seen_at": timezone.now()})


def call(issue: Issue, usernames, but: str = "") -> None:
    """Bring the issue to these people — mentioned in it, or made its
    responsible: each follows it from now, and it is unread for them until
    they open it. Not ``but``, whose doing it is."""
    for u in {_bare(u) for u in usernames} - {"", _bare(but)}:
        IssueSubscription.objects.update_or_create(issue=issue, username=u, defaults={"seen_at": None})


def follow(issue: Issue, actor: str, text: str = "", assigned: str = "") -> None:
    """What taking part does: ``actor`` follows the issue and has read it
    to now; those ``text`` mentions, and ``assigned`` where that is a
    person, are called to it."""
    if _bare(actor):
        IssueSubscription.objects.update_or_create(issue=issue, username=_bare(actor), defaults={"seen_at": timezone.now()})
    called = mentions(text) if "@" in (text or "") else set()
    if _bare(assigned) and _bare(assigned) != _bare(actor) and _bare(assigned) in people.names():
        called.add(_bare(assigned))
    call(issue, called, but=actor)


def seen(issue: Issue, username: str) -> None:
    """The issue's page was opened by one who follows it: read to now."""
    issue.subscriptions.filter(username=_bare(username)).update(seen_at=timezone.now())


def unread(username: str) -> set[int]:
    """The issues with news for the person: followed, and not opened since
    they were called to it, or since someone else added to its thread."""
    me, found = _bare(username), set()
    if not me:
        return found
    mine = dict(IssueSubscription.objects.filter(username=me).values_list("issue_id", "seen_at"))
    if not mine:
        return found   # runs for every page's badge: no more to ask for one who follows nothing
    last = dict(IssueEvent.objects.filter(issue_id__in=list(mine)).exclude(by=me).values("issue_id").annotate(last=Max("at")).values_list("issue_id", "last"))
    return {i for i, at in mine.items() if at is None or i in last and last[i] > at}


def involving(username: str, how: str, news: set[int] | None = None) -> set[int]:
    """The issues that are the person's in one way, a key of ``MINE``."""
    me = _bare(username)
    if not me:
        return set()
    if how == "unread":
        return unread(me) if news is None else news
    if how == "subscribed":
        return set(IssueSubscription.objects.filter(username=me).values_list("issue_id", flat=True))
    if how == "mentioned":
        mine = {me}
        return ({i for i, text in Issue.objects.filter(description__contains="@" + me).values_list("pk", "description") if mentions(text, mine)}
                | {i for i, text in IssueEvent.objects.filter(text__contains="@" + me).values_list("issue_id", "text") if mentions(text, mine)})
    return {i.pk for i in Issue.objects.all() if _bare(i.opened_by if how == "created" else i.responsible) == me}


def edit_comment(event: IssueEvent, text: str) -> bool:
    """A comment's new text; False when it is empty, unchanged, or the
    comment is gone."""
    text = (text or "").replace("\r\n", "\n").strip()
    if not text or text == event.text or event.deleted_at or not event.text:
        return False
    was = mentions(event.text)
    event.text, event.edited_at = text, timezone.now()
    event.save()
    call(event.issue, mentions(text) - was, but=event.by)   # those the new text mentions and the old did not
    return True


def delete_comment(event: IssueEvent, actor: str) -> bool:
    """Take a comment's text away, its line staying; False when it has none."""
    if not event.text:
        return False
    event.text, event.deleted_at, event.deleted_by = "", timezone.now(), actor
    event.save()
    return True


def _stat(status: str) -> dict:
    return {"key": status, "label": STATUS_LABEL.get(status, status), "state": state_of(status)}


def took(days: int) -> str:
    """A length of time as the Timeline says it: days under two months,
    months after."""
    return f"{days} d" if days < 60 else f"{round(days / 30.44)} mo"


def search(state: str = "open", consortium: str = "", impact: str = "", status: str = "", who: str = "",
           text: str = "", sort: str = "", among: list[dict] | None = None, today=None, me: str = "", mine: str = "") -> dict:
    """The list: the issues of ``state`` ("open", "closed", "all") that
    pass the filters — a consortium's id, an impact, a status, a
    responsible, words of the title or the description — newest first, or
    ``sort`` "old" / "updated" / "long" (the longest open first: from its
    opening to its closing, or to today). ``n_open`` / ``n_closed`` count
    what passes the filters in each state, the status aside (it belongs to
    one of the two). A row: the issue, its status and consortium (``cid``
    its id), its comments' count, the day it was opened (its first line's)
    and the day of its latest status, and ``days``, how long it has been
    or was open, and ``unread`` — whether it has news for ``me`` (#275).
    ``mine`` keeps the issues that are ``me``'s in one way, a key of
    ``MINE``: opened by them, theirs as responsible, mentioning them,
    followed by them, or unread."""
    today = today or timezone.localdate()
    news = unread(me)
    only = involving(me, mine, news) if mine in dict(MINE) else None
    names = {c["id"]: c["name"] for c in (consortia() if among is None else among)}
    comments = Count("events", filter=~Q(events__text=""))
    found = Issue.objects.annotate(n_comments=comments, opened_on=Min("events__date"),
                                   status_on=Max("events__date", filter=~Q(events__status="")))
    words = text.lower().split()
    rows, n = [], {"open": 0, "closed": 0}
    for i in found:
        if consortium and i.consortium != consortium or impact and impact not in i.impacts \
                or who and _bare(i.responsible) != _bare(who) or only is not None and i.pk not in only:
            continue
        hay = f"{i.title}\n{i.description}".lower()
        if any(w not in hay for w in words):
            continue
        its = "open" if i.status in OPEN else "closed"
        n[its] += 1
        if state in (its, "all") and (not status or i.status == status):
            rows.append({"issue": i, "status": _stat(i.status), "cid": i.consortium, "consortium": names.get(i.consortium, i.consortium),
                         "days": ((today if its == "open" else i.status_on) - i.opened_on).days, "unread": i.pk in news})
    rows.sort(key={"old": lambda r: r["issue"].pk, "updated": lambda r: -r["issue"].updated_at.timestamp(),
                   "long": lambda r: (-r["days"], -r["issue"].pk)}.get(sort, lambda r: -r["issue"].pk))
    return {"rows": rows, "n_open": n["open"], "n_closed": n["closed"]}


def grouped(rows: list[dict], by: str = "", among: list[dict] | None = None) -> list[dict]:
    """The rows under headings — ``by`` "c": a consortium each, in the
    production page's order (one no longer there last); "i": an impact
    each, in the list's order, an issue of two under both and one of none
    under "No impact"; "s": a status each, in the statuses' order (#275).
    The rows keep their order within. Not grouped, one group of no name."""
    if by == "i":
        found = {k: [r for r in rows if (k in r["issue"].impacts if k else not r["issue"].impacts)] for k in IMPACTS + [""]}
        return [{"name": k or "No impact", "rows": found[k]} for k in found if found[k]]
    if by == "s":
        return [{"name": label, "rows": [r for r in rows if r["status"]["key"] == k]}
                for k, label, _open in STATUSES if any(r["status"]["key"] == k for r in rows)]
    if by != "c":
        return [{"name": "", "rows": rows}] if rows else []
    order = [c["id"] for c in (consortia() if among is None else among)]
    found: dict = {}
    for r in rows:
        found.setdefault(r["cid"], []).append(r)
    return [{"name": found[c][0]["consortium"], "rows": found[c]}
            for c in order + sorted(set(found) - set(order)) if c in found]


def timeline(rows: list[dict], today=None) -> dict | None:
    """#271 (Anselmo 2026-12-19: "a timeline indicating the evolution of
    the status. I'm sure reviewers would love seeing how much time it takes
    to resolve particular issues"): the rows drawn on a time axis — each
    gains ``bar``, every place a percentage written out ("12.50"):

    - ``segs``, the stretches it was open in — one per status held, from
      the day it took it to the day of the next, the last to today —
      ``{key, x, w, title}``, ``start`` on the first of a run and ``end``
      on the one a closing or today ends;
    - ``gaps``, the stretches it was closed in before being reopened;
    - ``marks``, its closings — ``{x, state, title}``, the state's icon;

    and ``took``, how long it has been or was open, as the column says
    it. Returns the axis: ``ticks`` (a line a month, ``label`` on those
    that have room for one), ``today`` and ``grid``, the lines behind every
    row as one CSS background; ``median``, the middle time of the closed
    rows, and ``n_closed`` — None for no rows."""
    if not rows:
        return None
    today = today or timezone.localdate()
    t0 = min(r["issue"].opened_on for r in rows).replace(day=1)
    span = max((today - t0).days, 20) * 1.04   # a little room after today

    def x(d) -> float:
        return (d - t0).days / span * 100

    def pc(v: float) -> str:
        return f"{v:.2f}"

    def day(d) -> str:
        return f"{d:%b} {d.day}, {d.year}"

    events: dict = {}
    for e in IssueEvent.objects.filter(issue__in=[r["issue"].pk for r in rows]).exclude(status=""):
        events.setdefault(e.issue_id, []).append(e)
    closed = []
    for r in rows:
        its = []
        for e in events.get(r["issue"].pk, []):
            if not its or e.status != its[-1].status:   # the status it had already is no change: one stretch — as after a closing between two is deleted
                its.append(e)
        bar = {"segs": [], "gaps": [], "marks": []}
        start = True   # the next stretch begins a run: the issue's first, or the first after a closing
        for e, nxt in zip(its, its[1:] + [None]):
            end = nxt.date if nxt else today
            label = STATUS_LABEL.get(e.status, e.status)
            if e.status in OPEN:
                if end > e.date or nxt is None:   # a status held for no day is passed over — but an issue opened today has its bar
                    bar["segs"].append({"key": e.status, "x": pc(x(e.date)), "w": pc(x(end) - x(e.date)),
                                        "start": start, "end": nxt is None or nxt.status not in OPEN,
                                        "title": f"{label} · {day(e.date)} – {'today' if nxt is None else day(end)} · {took((end - e.date).days)}"})
                    start = False
            else:
                start = True
                bar["marks"].append({"x": pc(x(e.date)), "state": state_of(e.status), "title": f"{label} · {day(e.date)}"})
                if nxt is not None and end > e.date:
                    bar["gaps"].append({"x": pc(x(e.date)), "w": pc(x(end) - x(e.date)),
                                        "title": f"{label} · {day(e.date)} – {day(end)} · {took((end - e.date).days)}"})
        is_open = r["issue"].status in OPEN
        if not is_open:
            closed.append(r["days"])
        r["bar"] = bar
        r["took"] = ("open " if is_open else "") + took(r["days"])
    # a line at every month's first day; a label where there is room: every month to a year, then every quarter, then every year
    months, d = [], t0
    while d <= today:
        months.append(d)
        d = date(d.year + d.month // 12, d.month % 12 + 1, 1)
    step = 1 if len(months) <= 13 else 3 if len(months) <= 40 else 12
    ticks = [{"x": pc(x(m)), "label": (f"{m:%b}" + (f" {m.year}" if m.month == 1 or i == 0 else ""))
              if (m.month - 1) % step == 0 or i == 0 and step < 12 else ""} for i, m in enumerate(months)]
    lines = [f"repeating-linear-gradient(to bottom, var(--dim) 0 4px, transparent 4px 7px) {pc(x(today))}% 0 / 1.5px 100% no-repeat"]
    lines += [f"linear-gradient(var(--rule), var(--rule)) {t['x']}% 0 / 1px 100% no-repeat" for t in ticks]
    closed.sort()
    return {"ticks": ticks, "today": pc(x(today)), "grid": ", ".join(lines), "n_closed": len(closed),
            "median": took(closed[len(closed) // 2] if len(closed) % 2 else (closed[len(closed) // 2 - 1] + closed[len(closed) // 2]) // 2) if closed else ""}


IMPORT_COLUMNS = ["consortium", "title", "impacts", "status", "responsible", "description", "links"]


def read_import(rows: list[dict], among: list[dict] | None = None) -> tuple[list[dict], list[str]]:
    """#273: a file's rows (one per ``IMPORT_COLUMNS``, as ``csv.DictReader``
    gives them) as issues to open — each ``{fields, status}`` — and what is
    wrong with the file, a line per fault, the row's number first. The
    consortium is a production table's name as that page has it, or
    Others; the impacts are parted by "/" or ","; the status is its label,
    Needs discussion when left empty; a link is "label | address", one a
    line (or parted by ";"), the label optional."""
    by_name = {c["name"].lower(): c["id"] for c in (consortia() if among is None else among)}
    by_label = {label.lower(): k for k, label, _ in STATUSES} | {k: k for k, _, _ in STATUSES}
    out, errors = [], []
    for n, raw in enumerate(rows, start=2):   # the file's line: the header is the first
        row = {k: (raw.get(k) or "").strip() for k in IMPORT_COLUMNS}
        impacts = [w.strip() for w in row["impacts"].replace("/", ",").split(",") if w.strip()]
        links = []
        for part in row["links"].replace(";", "\n").splitlines():
            if part.strip():
                label, _, url = part.rpartition("|")
                links.append({"label": label.strip(), "url": url.strip()})
        fields = {"title": " ".join(row["title"].split())[:200], "consortium": by_name.get(row["consortium"].lower(), ""),
                  "impacts": [i for i in IMPACTS if i in impacts], "responsible": row["responsible"][:150],
                  "description": row["description"].replace("\r\n", "\n"), "links": production.normalize_links(links)}
        status = by_label.get(row["status"].lower(), "") if row["status"] else NEW
        for wrong, why in ((not fields["title"], "no title"),
                           (not fields["consortium"], f"no consortium named {row['consortium']!r} — one of: {', '.join(sorted(by_name))}"),
                           (len(fields["impacts"]) != len(impacts), f"an impact that is none of {', '.join(IMPACTS)}"),
                           (not status, f"no status {row['status']!r}"),
                           (len(fields["links"]) != len(links), "a link that does not start with http:// or https://")):
            if wrong:
                errors.append(f"line {n}: {why}")
        out.append({"fields": fields, "status": status})
    return out, errors


def import_issues(found: list[dict], actor: str, day) -> tuple[int, int]:
    """#273: open the issues ``read_import`` found, each by ``actor`` as of
    ``day`` with its status — those opened, and those passed over because
    their consortium has an issue of that title already (so a file read
    twice adds nothing)."""
    opened = skipped = 0
    for f in found:
        if Issue.objects.filter(consortium=f["fields"]["consortium"], title__iexact=f["fields"]["title"]).exists():
            skipped += 1
        else:
            open_issue(f["fields"], actor, status=f["status"], day=day)
            opened += 1
    return opened, skipped


EXPORT_COLUMNS = ["Number", "Title", "Consortium", "Detector", "Impacts", "Status", "State", "Responsible", "Opened by", "Opened", "Closed",
                  "Days open", "Comments", "Links", "Description"]
THREAD_COLUMNS = ["Issue", "Date", "Entered", "By", "Status", "Comment"]
_EXPORT_TEXT = (1, 2, 7, 8, 13, 14)   # the columns of typed words: never a formula
_THREAD_TEXT = (3, 5)


def export_rows(rows: list[dict], among: list[dict] | None = None, names: dict | None = None) -> list[list]:
    """#272: the list's rows as the rows of a spreadsheet, one per
    ``EXPORT_COLUMNS`` — an issue's fields in words, its days as dates,
    the days it has been or was open a number, a link a line of its
    label and address. A person is their full name where ``names``
    (``people.names()``, #274) has it."""
    names = names or {}
    detector = {c["id"]: DETECTOR_LABEL.get(c["detector"], "") for c in (consortia() if among is None else among)}
    out = []
    for r in rows:
        i, is_open = r["issue"], r["status"]["state"] == "open"
        out.append([i.pk, i.title, r["consortium"], detector.get(r["cid"], ""), ", ".join(i.impacts), r["status"]["label"],
                    "Open" if is_open else "Closed", people.name_of(i.responsible, names), people.name_of(i.opened_by, names), i.opened_on, None if is_open else i.status_on,
                    r["days"], i.n_comments, "\n".join(f"{k.get('label') or ''} {k['url']}".strip() for k in i.links), i.description])
    return out


def thread_rows(rows: list[dict], names: dict | None = None) -> list[list]:
    """#272: every line of the threads of the list's issues, one per
    ``THREAD_COLUMNS`` — in the rows' order, a thread's lines by date. A
    deleted comment has no text left to give."""
    order = {r["issue"].pk: n for n, r in enumerate(rows)}
    found = sorted(IssueEvent.objects.filter(issue__in=list(order)), key=lambda e: (order[e.issue_id], e.date, e.at, e.pk))
    return [[e.issue_id, e.date, timezone.localtime(e.at).date(), people.name_of(e.by, names or {}), STATUS_LABEL.get(e.status, e.status), e.text]
            for e in found if e.status or e.text or not e.status_deleted]   # a line that was a status since deleted is left out


def _safe(row: list, text: tuple) -> list:
    # a typed cell that starts like a formula gets an apostrophe before it — a spreadsheet would compute "- delayed"
    return [("'" + v if i in text and str(v)[:1] in ("=", "+", "-", "@") else "" if v is None else v) for i, v in enumerate(row)]


def export_csv(rows: list[dict], among: list[dict] | None = None, names: dict | None = None) -> str:
    """The list as CSV: the issues, a row each."""
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(EXPORT_COLUMNS)
    w.writerows(_safe(row, _EXPORT_TEXT) for row in export_rows(rows, among, names))
    return buf.getvalue()


def export_xlsx(rows: list[dict], among: list[dict] | None = None, names: dict | None = None) -> bytes:
    """The list as a workbook of two sheets — Issues, a row each, and
    Thread, every line of their threads — the headers bold and frozen."""
    import openpyxl
    from openpyxl.styles import Alignment, Font
    wb = openpyxl.Workbook()
    for ws, title, columns, text, body in ((wb.active, "Issues", EXPORT_COLUMNS, _EXPORT_TEXT, export_rows(rows, among, names)),
                                           (wb.create_sheet(), "Thread", THREAD_COLUMNS, _THREAD_TEXT, thread_rows(rows, names))):
        ws.title = title
        ws.append(columns)
        for c in ws[1]:
            c.font = Font(bold=True)
        for row in body:
            ws.append(row)
            cells = ws[ws.max_row]
            for i in text:
                cells[i].data_type = "s"   # never a formula, whatever it starts with
                cells[i].alignment = Alignment(wrap_text=True, vertical="top")
        ws.freeze_panes = "B2"
        for i, name in enumerate(columns):
            ws.column_dimensions[openpyxl.utils.get_column_letter(i + 1)].width = 60 if name in ("Description", "Comment") else 34 if name in ("Title", "Links") else 16
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def responsibles() -> list[str]:
    """The responsibles in use, for the list's filter — by name."""
    return sorted({r for r in Issue.objects.values_list("responsible", flat=True) if r}, key=lambda r: (r.lower(), r))


def thread(issue: Issue) -> dict:
    """The issue's thread for its page: ``opened`` — its first line, the
    one its opening wrote (the line, who, the day, its status when not a
    new issue's) — and ``lines``, the rest in order of date. A line has its
    comment (``text``, ``edited_at``) or what is left of one
    (``deleted_by``, ``deleted_at``), and its status with what it did —
    ``verb``: "closed" from an open status to a resolved one, "reopened"
    back, else "set" — and none where it is the status the issue had
    already, which is no change to say. ``gone`` is a status deleted from
    it: what it was, who deleted it and when. ``late`` is the day it was
    entered when that is not its date."""
    events = list(issue.events.all())
    first = min(events, key=lambda e: e.pk)
    lines, was = [], first.status
    for e in sorted(events, key=lambda e: (e.pk != first.pk, e.date, e.at, e.pk)):
        if e.pk == first.pk:
            continue
        line = {"event": e, "text": e.text, "status": None, "late": None,
                "gone": {"status": _stat(e.status_deleted), "by": e.status_deleted_by, "at": e.status_deleted_at} if e.status_deleted else None}
        if e.status and e.status != was:
            line["status"] = _stat(e.status)
            line["verb"] = ("closed" if e.status not in OPEN and was in OPEN
                            else "reopened" if e.status in OPEN and was not in OPEN else "set")
            was = e.status
        if timezone.localtime(e.at).date() != e.date:
            line["late"] = timezone.localtime(e.at).date()
        lines.append(line)
    return {"opened": {"event": first, "by": first.by, "date": first.date, "status": _stat(first.status) if first.status != NEW else None,
                       "late": timezone.localtime(first.at).date() if timezone.localtime(first.at).date() != first.date else None},
            "lines": lines, "n_comments": sum(1 for e in events if e.text)}
