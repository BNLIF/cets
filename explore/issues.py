"""Issues (#268, #269 — Anselmo + Chao 2026-12-19): a tracker of technical
issues, GitHub's in shape, in the Explorer's own tables.

Anselmo asked for the table of outstanding technical issues of his I&I
workshop talk to be monitored in the Explorer: a folded table, a
responsible, the resolved ones out of sight. Chao: it lives here and not in
HWDB (many small writes, and a history wanted as rows), anyone with a login
opens an issue, and who may do what follows GitHub's issues.

An issue's group is a consortium — one of the production page's tables
(Chao 2026-12-19: "group should follow the virtual consortium listed in the
production page"), prod's, the issues being one list on every instance. Its
name and its detector are read off the mirror as that page reads them.

``Issue`` holds an issue and ``IssueEvent`` every status it took. This
module is the rules — the statuses, who may, what a form may hold — and
the list's rows; the views are thin.

Who may (#268): any login opens an issue. Its title, description, group,
impacts, links and responsible are its opener's and a coordinator's to
change (GitHub: the author, and Triage and above). Its status is theirs
too, and the responsible's (Chao 2026-12-19, beyond GitHub, where an
assignee has no right of their own). A coordinator is a login holding a
``*-coordinator`` role in HWDB — the views say who is one.
"""

from __future__ import annotations

from django.utils import timezone

from . import curation, production
from .models import HierarchyNode, Issue, IssueEvent

# key, label, open — in the order the list's select offers them; the talk's
# words, and "Not an issue" for one filed by mistake (nothing is deleted)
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
DETECTORS = [("HD", "FD-HD"), ("VD", "FD-VD"), ("", "FD-HD and FD-VD")]   # the list's first folders, as the production page's HD / VD
DETECTOR_LABEL = dict(DETECTORS)


def consortia() -> list[dict]:
    """The production page's tables — prod's consortium types in that
    page's order, each ``{id, name, detector}`` off the mirror as the page
    reads them (a type the mirror lacks goes by its id, under no
    detector)."""
    ids = curation.consortium_types("prod")
    nodes = {n.part_type_id: n for n in HierarchyNode.for_instance("prod")
             .filter(level=HierarchyNode.LEVEL_TYPE, part_type_id__in=ids)}
    return [{"id": t, "name": (nodes[t].name if t in nodes else "") or t,
             "detector": production.detector_of(nodes[t].full_name) if t in nodes else ""} for t in ids]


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


def set_status(issue: Issue, status: str, actor: str) -> bool:
    """Give the issue a status as of today; False when it has it already."""
    if status == issue.status:
        return False
    issue.status = status
    issue.save()
    IssueEvent.objects.create(issue=issue, status=status, date=timezone.localdate(), by=actor)
    return True


def open_issue(fields: dict, actor: str) -> Issue:
    issue = Issue(opened_by=actor, **fields)
    set_status(issue, NEW, actor)
    return issue


def listing(resolved: bool = False) -> dict:
    """The list's rows, for the production table's fold: a detector's row
    (level 0), its consortia's (1), their issues' (2) — ``resolved`` says
    whether the resolved issues are among them. Detectors in ``DETECTORS``'
    order, consortia in the production page's (one no longer there last,
    under no detector), issues by number. A folder counts what is under
    it, shown or not: ``open`` and ``done``. ``n_open`` / ``n_done`` are
    the whole list's."""
    by: dict = {}
    for i in Issue.objects.all():
        by.setdefault(i.consortium, []).append(i)
    listed = consortia()
    listed += [{"id": t, "name": t, "detector": ""} for t in sorted(set(by) - {c["id"] for c in listed})]
    rows, n_open, n_done = [], 0, 0
    for det, label in DETECTORS:
        det_row, det_rows = {"level": 0, "folder": True, "key": f"d:{det}", "label": label, "open": 0, "done": 0}, []
        for c in listed:
            found = by.get(c["id"])
            if c["detector"] != det or not found:
                continue
            is_open = [i.status in OPEN for i in found]
            g = {"level": 1, "folder": True, "key": f"g:{c['id']}", "label": c["name"],
                 "open": sum(is_open), "done": len(found) - sum(is_open)}
            det_row["open"] += g["open"]
            det_row["done"] += g["done"]
            shown = [{"level": 2, "key": f"i:{i.pk}", "issue": i, "status": STATUS_LABEL.get(i.status, i.status),
                      "resolved": not o} for i, o in zip(found, is_open) if o or resolved]
            if shown:
                det_rows += [g] + shown
        n_open += det_row["open"]
        n_done += det_row["done"]
        if det_rows:
            rows += [det_row] + det_rows
    return {"rows": rows, "n_open": n_open, "n_done": n_done}


def history(issue: Issue) -> list[dict]:
    """The issue's statuses in order of date, each with its label."""
    return [{"status": STATUS_LABEL.get(e.status, e.status), "date": e.date, "by": e.by, "resolved": e.status not in OPEN}
            for e in issue.events.all()]
