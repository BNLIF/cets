"""Production status (#199 → #200) — pure engine, no views.

Anselmo's DPC-review table per consortium (Component · Needed · Produced ·
Completed by · Needed by · Float · Comment) is *generated*: each component
type carries its own **production plan** in HWDB — the type image
``Production_plan_<type>.json`` (needed, completed by, needed by, a
comment, who/when) — and a consortium's virtual type carries the ordered
**component list** it reports, ``Production_list_<type>.json``. HWDB never
overwrites a type image, so every save is a kept version: the newest by
name is the current value, the older ones the milestone history. The
counts come from the mirror. ``ProductionPlan`` / ``ProductionList`` cache
what was last read, for the type pages' plan lines (#174) and the
Detector area's overview.

#206 (Anselmo 2026-10-20): a plan may name two P6 activity ids instead
of typing the months — ``p6_completed_id`` (a production activity, its
end date) and ``p6_needed_id`` (an installation activity, its start
date) — resolved against the last uploaded P6 schedule (``p6.py``) by
``apply_p6``; the typed months stay the fallback. A type two consortia
list (HD and VD FEMBs) carries one plan per consortium,
``Production_plan_<type>_<consortium>.json``; the plain name is the
plan of a type on one list.

#211 (Anselmo + Hajime 2026-11-04, the I&I workshop's CRP example): a
list row carries a ``level`` — its depth under the row above it — so a
table reads as a tree (CRP › FEMB › the ASICs) with collapsible rows; a
row may name whose plan it shows (``plan_of``, another consortium's
suffixed plan, for a type that only has those); and a part whose
completed-by comes after its parent's is marked. A table of the project managers lists types across
the consortia the same way — the plans stay where they are.

#232 (Anselmo 2026-11-20): a list row may be a **folder** — a name and a
level, no type (``{"folder": true, "label", "level"}``; ``[Name]`` in the
text form) — to group rows; the table shows on it the totals of the type
rows under it. A subsystem or a system is added from the editor as
folders with their types copied under them.

#251 (Anselmo 2026-12-02): numbers typed by hand per type — the spares
planned, how many are produced and have passed QC whatever HWDB holds
yet, and (Anselmo with Ettore and Eric, 2026-12-03) how many are at the
factory: a part must not only be produced, it must be where the assembly
is built — in a file of their own on the type,
``Production_counts_<type>.json`` (``_<consortium>`` by the plan's rule),
since they change far more often than the plan and would bury its
history; each version's HWDB comment states the numbers and who typed
them, so the history is the listing alone. Of the items in HWDB the
table counts, besides all of them and those that passed, the produced:
a status that says fabrication is over.

Anselmo 2026-12-03: a consortium whose parts are not in HWDB keeps its
numbers in spreadsheets of its own — a table may carry **links**
(``links: [{label, url}]`` beside ``rows`` in the list file), shown
above the table, rows or none.

Chao 2026-12-03: a table downloads as a file, ``.csv`` or ``.xlsx``
(``export_csv``, ``export_xlsx``) — every row and column, off the caches.

#261 (Anselmo 2026-12-11, from HVS): some types' HWDB items are batches,
one PID for many pieces, and the count of PIDs says little beside a
*Needed* in pieces. A plan may name the type's **Batch key** — the Item
Specs key under which each item holds its number of pieces (``batch_key``;
the Stock checklist's "Batch Key", #190) — and the table then has two
more columns, the pieces of the items produced and of those that passed
QC. The mirror keeps no specifications, so ``batch_counts`` reads the
type's items from HWDB (the status page does, when it opens) and
``ProductionBatch`` keeps the sums for the overview and the export.

#265 (Anselmo + Chao 2026-12-17): the tables are laid out by subsystem,
so a part and the assembly it goes into sit side by side and the tree
says nothing of what goes into what. A table has a second arrangement,
**by dependency** (``by_dependency``): the same rows, each under the row
of the type it goes into — by the types' sub-component positions in
HWDB (``made_of``, read by the status page and kept with the cached
list, ``ProductionList.parts``) and by a type row nested under another
by hand (#211).
"""

from __future__ import annotations

import csv
import io
import json
import logging
import re
from collections import Counter
from datetime import date, datetime

from . import p6
from .models import (HwdbComponentEvent, HierarchyNode, ProductionBatch, ProductionCount, ProductionList,
                     ProductionPlan)

logger = logging.getLogger(__name__)

_MONTH_RX = re.compile(r"^(\d{4})-(\d{2})(?:-\d{2})?$")   # a month, or a full date read by its month
PTID_RX = re.compile(r"^[A-Z]\d{11}$")
_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
           "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
PLAN_KEYS = ("needed", "completed_by", "needed_by", "p6_completed_id", "p6_needed_id",
             "first_completed_by", "first_needed_by", "p6_first_completed_id", "p6_first_needed_id", "comment",
             "batch_key")   # the first-batch pair (Anselmo 2026-10-26)
P6_ID_KEYS = (("p6_completed_id", "completed_by", "completed_src", "prod"),
              ("p6_needed_id", "needed_by", "needed_src", "install"),
              ("p6_first_completed_id", "first_completed_by", "first_completed_src", "prod"),
              ("p6_first_needed_id", "first_needed_by", "first_needed_src", "install"))
HISTORY_MAX = 12   # versions the plan page loads (one fetch each)
TYPED_KEYS = (("spares", "Spares"), ("produced", "Produced"), ("passed_qc", "Passed QC"),
              ("at_factory", "At assembly factory"))   # #251: the numbers typed by hand; at the factory (Anselmo 2026-12-03): of a part, those at the factory that builds them in — "At factory" until 2026-12-11, which read as the factory that makes the part (Anselmo: "misleading … until we find a better label")
_DATE_RX = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")


def plan_name(part_type_id: str, consortium: str = "") -> str:
    """``Production_plan_<type>.json``; with a consortium (#206, a type two
    consortia list) ``Production_plan_<type>_<consortium>.json``."""
    return f"Production_plan_{part_type_id}{'_' + consortium if consortium else ''}.json"


def list_name(part_type_id: str) -> str:
    return f"Production_list_{part_type_id}.json"


def typed_name(part_type_id: str, consortium: str = "") -> str:
    """#251: ``Production_counts_<type>.json``, per consortium as the plan is."""
    return f"Production_counts_{part_type_id}{'_' + consortium if consortium else ''}.json"


# ---- HWDB: read / write -----------------------------------------------------

def versions(rows, name: str) -> list[dict]:
    """The type's image rows named ``name``, newest first —
    ``[{image_id, created, comments}]``."""
    out = [{"image_id": str(r.get("image_id")), "created": str(r.get("created") or ""),
            "when": str(r.get("created") or "")[:16].replace("T", " "),
            "comments": str(r.get("comments") or "")}
           for r in (rows or []) if isinstance(r, dict) and r.get("image_name") == name]
    return sorted(out, key=lambda v: v["created"], reverse=True)


def _listing(api, part_type_id: str) -> list:
    try:
        return api.get_component_type_images(part_type_id).get("data") or []
    except Exception as e:  # noqa: BLE001 — HWDB down = nothing on the type
        logger.warning("production: image listing for %s failed: %s", part_type_id, e)
        return []


def _load(api, image_id: str):
    try:
        raw = json.loads(api.get_image_response(image_id).content)
    except Exception as e:  # noqa: BLE001
        logger.warning("production: image %s failed to load: %s", image_id, e)
        return None
    return raw if isinstance(raw, dict) else None


def _month(v) -> str:
    """``YYYY-MM`` out of a month or a full date; "" otherwise."""
    m = _MONTH_RX.match(str(v or "").strip())
    return f"{m.group(1)}-{m.group(2)}" if m and 1 <= int(m.group(2)) <= 12 else ""


def _int(v) -> int | None:
    try:
        n = float(str(v).replace(",", "").strip())
    except (TypeError, ValueError):
        return None
    return int(n) if n.is_integer() and n >= 0 else None


def normalize_plan(raw) -> dict:
    """A plan as the pages use it, whatever the stored JSON holds."""
    raw = raw if isinstance(raw, dict) else {}
    return {"needed": _int(raw.get("needed")),
            "completed_by": _month(raw.get("completed_by")),
            "needed_by": _month(raw.get("needed_by")),
            "p6_completed_id": str(raw.get("p6_completed_id") or "").strip()[:60],
            "p6_needed_id": str(raw.get("p6_needed_id") or "").strip()[:60],
            "first_completed_by": _month(raw.get("first_completed_by")),
            "first_needed_by": _month(raw.get("first_needed_by")),
            "p6_first_completed_id": str(raw.get("p6_first_completed_id") or "").strip()[:60],
            "p6_first_needed_id": str(raw.get("p6_first_needed_id") or "").strip()[:60],
            "comment": str(raw.get("comment") or "").strip(),
            "batch_key": str(raw.get("batch_key") or "").strip()[:120],   # #261
            "updated_by": str(raw.get("updated_by") or "").strip(),
            "updated": str(raw.get("updated") or "").strip()}


def normalize_typed(raw) -> dict:
    """#251: the numbers typed by hand, whatever the stored JSON holds —
    a whole number or None each."""
    raw = raw if isinstance(raw, dict) else {}
    return {**{k: _int(raw.get(k)) for k, _l in TYPED_KEYS},
            "updated_by": str(raw.get("updated_by") or "").strip(),
            "updated": str(raw.get("updated") or "").strip()}


def typed_words(typed: dict) -> str:
    """The typed numbers in words — ``Spares 40 · Produced 1,200`` — the
    ones that are set; "" when none is."""
    return " · ".join(f"{lbl} {typed[k]:,}" for k, lbl in TYPED_KEYS if typed.get(k) is not None)


def normalize_list(raw) -> list[dict]:
    """``[{type, label, level, plan_of}]`` — rows naming a well-formed type
    id, in order. ``level`` (#211) is the row's depth: 0, or at most one
    more than the row above; ``plan_of`` names the consortium type whose
    plan of the type the row shows ("" = this table's own, else the
    plain one). A folder row (#232) has ``folder: True``, its name as
    the label and ``type`` ""."""
    rows = (raw or {}).get("rows") if isinstance(raw, dict) else None
    out = []
    for r in rows or []:
        if isinstance(r, str):
            r = {"type": r}
        if not isinstance(r, dict):
            continue
        if r.get("folder"):
            out.append({"type": "", "label": str(r.get("label") or "").strip() or "Folder",
                        "level": _level(r.get("level"), out[-1]["level"] if out else -1),
                        "plan_of": "", "folder": True})
            continue
        tid = str(r.get("type") or "").strip().upper()
        if not PTID_RX.match(tid):
            continue
        po = str(r.get("plan_of") or "").strip().upper()
        out.append({"type": tid, "label": str(r.get("label") or "").strip(),
                    "level": _level(r.get("level"), out[-1]["level"] if out else -1),
                    "plan_of": po if PTID_RX.match(po) else ""})
    return out


_HTTP_RX = re.compile(r"^https?://\S+$", re.I)


def normalize_link(raw) -> dict | None:
    """One of a table's links (Anselmo 2026-12-03) — ``{label, url}``, or
    None unless the URL is an http(s) one."""
    raw = raw if isinstance(raw, dict) else {}
    url = str(raw.get("url") or "").strip()
    return {"label": str(raw.get("label") or "").strip()[:80], "url": url} if _HTTP_RX.match(url) else None


def normalize_links(raw) -> list[dict]:
    """A table's links, in order — the ones that are links."""
    return [k for k in map(normalize_link, raw if isinstance(raw, list) else []) if k]


def _level(v, prev: int) -> int:
    try:
        n = int(v or 0)
    except (TypeError, ValueError):
        n = 0
    return max(0, min(n, prev + 1))


_LINE_RX = re.compile(r"^(?P<type>[A-Za-z]\d{11})(?:@(?P<plan_of>[A-Za-z]\d{11}))?(?:\s+(?P<label>.*))?$")
_FOLDER_RX = re.compile(r"^\[(?P<label>.*\S.*)\]$")   # #232: a folder line, [Name]


def parse_lines(text: str) -> tuple[list[dict], list[str]]:
    """The list page's text form → ``(rows, bad lines)``. One row per line:
    the type id, ``@consortium`` for the plan it shows, then the label;
    the level is the indentation (two spaces, or a tab, per level —
    clamped to one under the row above). ``[Name]`` is a folder (#232)."""
    rows, bad = [], []
    for raw in (text or "").splitlines():
        if not raw.strip():
            continue
        lead = raw[:len(raw) - len(raw.lstrip(" \t"))]
        level = _level(lead.count("\t") + (lead.count(" ") + 1) // 2, rows[-1]["level"] if rows else -1)
        f = _FOLDER_RX.match(raw.strip())
        if f:
            rows.append({"folder": True, "label": f.group("label").strip(), "level": level})
            continue
        m = _LINE_RX.match(raw.strip())
        if not m:
            bad.append(raw.strip())
            continue
        row = {"type": m.group("type").upper(), "label": (m.group("label") or "").strip(), "level": level}
        if m.group("plan_of"):
            row["plan_of"] = m.group("plan_of").upper()
        rows.append(row)
    return rows, bad


def to_lines(rows: list[dict]) -> str:
    """The rows as the text form (the inverse of ``parse_lines``)."""
    return "\n".join(("  " * (r.get("level") or 0)) + (f"[{r.get('label') or 'Folder'}]" if r.get("folder") else
                      r["type"] + (f"@{r['plan_of']}" if r.get("plan_of") else "") + (f"  {r['label']}" if r.get("label") else ""))
                      for r in rows)


def type_ids(rows: list[dict]) -> list[str]:
    """The types a list's rows name, in order — its folder rows (#232) have none."""
    return [r["type"] for r in rows if r.get("type")]


def plan_key(row: dict) -> str:
    """The key a row's plan sits under in a plans dict: the type id, or
    ``type@consortium`` for a row that names whose plan it shows."""
    return f"{row['type']}@{row['plan_of']}" if row.get("plan_of") else row["type"]


def read_plan(api, part_type_id: str, rows=None, consortium: str = "") -> tuple[dict | None, list[dict]]:
    """``(plan, versions)`` off the type: the newest
    ``Production_plan_<type>.json`` normalised (None when the type has
    none), and every version newest first. ``rows`` skips the listing
    when the caller has it; ``consortium`` names that consortium's plan
    of the type (#206)."""
    vs = versions(_listing(api, part_type_id) if rows is None else rows, plan_name(part_type_id, consortium))
    if not vs:
        return None, []
    raw = _load(api, vs[0]["image_id"])
    return (normalize_plan(raw) if raw is not None else None), vs


def plan_history(api, vs: list[dict]) -> list[dict]:
    """The plan page's history: each version (newest first, at most
    ``HISTORY_MAX``) with its values — one fetch per version."""
    out = []
    for v in vs[:HISTORY_MAX]:
        raw = _load(api, v["image_id"])
        out.append({**v, "plan": normalize_plan(raw) if raw is not None else None})
    return out


def read_list(api, part_type_id: str, rows=None) -> tuple[list[dict] | None, list[dict]]:
    """``(rows, versions)`` off the consortium type: the newest
    ``Production_list_<type>.json`` normalised (None when there is none)."""
    rows, _links, vs = read_table(api, part_type_id, rows)
    return rows, vs


def read_table(api, part_type_id: str, rows=None) -> tuple[list[dict] | None, list[dict], list[dict]]:
    """``read_list`` with the table's links: ``(rows, links, versions)``."""
    vs = versions(_listing(api, part_type_id) if rows is None else rows, list_name(part_type_id))
    if not vs:
        return None, [], []
    raw = _load(api, vs[0]["image_id"])
    if raw is None:
        return None, [], vs
    return normalize_list(raw), normalize_links(raw.get("links")), vs


def write_plan(api, part_type_id: str, plan: dict, reason: str, consortium: str = "") -> dict:
    """Post a plan version onto the type; the reason is the image's HWDB
    comment. Raises what the client raises."""
    body = {k: plan.get(k) for k in PLAN_KEYS} | {
        "updated_by": plan.get("updated_by") or "", "updated": plan.get("updated") or ""}
    return api.post_component_type_image(
        part_type_id, io.BytesIO(json.dumps(body, indent=2).encode()),
        plan_name(part_type_id, consortium), comments=reason or "Production plan (Explorer)")


def read_typed(api, part_type_id: str, rows=None, consortium: str = "") -> tuple[dict | None, list[dict]]:
    """#251: ``(typed numbers, versions)`` off the type — the newest
    ``Production_counts_<type>.json`` normalised, None when the type has
    none (and then no fetch)."""
    vs = versions(_listing(api, part_type_id) if rows is None else rows, typed_name(part_type_id, consortium))
    if not vs:
        return None, []
    raw = _load(api, vs[0]["image_id"])
    return (normalize_typed(raw) if raw is not None else None), vs


def write_typed(api, part_type_id: str, typed: dict, consortium: str = "") -> dict:
    """#251: post a version of the typed numbers onto the type. Its HWDB
    comment says the numbers and who typed them: the type's image list
    reads as a log, and the plan page shows the history without loading
    a version."""
    body = {k: typed.get(k) for k, _l in TYPED_KEYS} | {
        "updated_by": typed.get("updated_by") or "", "updated": typed.get("updated") or ""}
    words = (typed_words(typed) or "No numbers") + (f" — by {body['updated_by']}" if body["updated_by"] else "")
    return api.post_component_type_image(
        part_type_id, io.BytesIO(json.dumps(body, indent=2).encode()),
        typed_name(part_type_id, consortium), comments=words)


def write_list(api, part_type_id: str, rows: list[dict], reason: str, links: list[dict] | None = None) -> dict:
    return api.post_component_type_image(
        part_type_id, io.BytesIO(json.dumps({"rows": rows} | ({"links": links} if links else {}), indent=2).encode()),
        list_name(part_type_id), comments=reason or "Component list (Explorer)")


# ---- caches -----------------------------------------------------------------

def cache_plan(inst: str, part_type_id: str, plan: dict | None, consortium: str = "") -> None:
    """One ``ProductionPlan`` row per type (and per consortium, #206):
    rewritten from ``plan``, dropped when the type has none."""
    if plan is None:
        ProductionPlan.objects.filter(instance=inst, part_type_id=part_type_id, consortium=consortium).delete()
        return
    ProductionPlan.objects.update_or_create(
        instance=inst, part_type_id=part_type_id, consortium=consortium,
        defaults={"needed": plan["needed"], "completed_by": plan["completed_by"],
                  "needed_by": plan["needed_by"], "comment": plan["comment"],
                  "p6_completed_id": plan.get("p6_completed_id") or "", "p6_needed_id": plan.get("p6_needed_id") or "",
                  "first_completed_by": plan.get("first_completed_by") or "", "first_needed_by": plan.get("first_needed_by") or "",
                  "p6_first_completed_id": plan.get("p6_first_completed_id") or "", "p6_first_needed_id": plan.get("p6_first_needed_id") or "",
                  "batch_key": plan.get("batch_key") or "",
                  "updated_by": plan["updated_by"][:150], "updated": plan["updated"][:40]})


def cache_list(inst: str, part_type_id: str, rows: list[dict] | None, links: list[dict] | None = None,
               parts: dict | None = None) -> None:
    """The list as last read or saved, normalised — the readers of the
    cache count on every row's keys (a folder row as saved from the text
    form has no ``type``: the overview failed on one, 2026-11-20).
    ``parts`` (#265) is what the listed types are made of, as just read;
    None — a save of the list, which reads no type — leaves what is kept."""
    if rows is None:
        ProductionList.objects.filter(instance=inst, part_type_id=part_type_id).delete()
        return
    rows = normalize_list({"rows": rows})
    ProductionList.objects.update_or_create(instance=inst, part_type_id=part_type_id,
                                            defaults={"rows": rows, "links": links or [],
                                                      **({} if parts is None else {"parts": parts})})


# ---- arranged by dependency (#265) ----------------------------------------------

NO_ASSEMBLY = "In no assembly"


def made_of(record) -> dict[str, int]:
    """What a type is made of, off its HWDB record: ``{part type: how many
    of its sub-component positions take it}``. A position taking several
    types (#210) counts for each; a cable type is made of nothing — its
    connectors name what it plugs into."""
    from .parts import accepted_types   # parts reads positions, which reads this module
    if not isinstance(record, dict) or record.get("category") == "cable":
        return {}
    connectors = record.get("connectors")
    return dict(Counter(t for v in (connectors if isinstance(connectors, dict) else {}).values()
                        for t in dict.fromkeys(accepted_types(v))))


def _dependencies(rows: list[dict], parts: dict | None) -> tuple[dict[str, dict], list[str]]:
    """``(made, home)``: for each listed type the listed types that go into
    it — ``{assembly: {part: positions, or None for a row nested under it
    by hand}}``, a type never its own part — and for each row the folder
    it sits in directly ("" for none, and for a top folder: that one stays
    as the row's section)."""
    listed = {r["type"] for r in rows if r["type"]}
    made = {a: {p: n for p, n in kids.items() if p in listed and p != a}
            for a, kids in (parts or {}).items() if a in listed and isinstance(kids, dict)}
    home, above = [], []   # above: the open rows by level
    for r in rows:
        del above[r["level"]:]
        over = above[-1] if above else None
        home.append(over["label"] if over and over.get("folder") and over["level"] else "")
        if r["type"]:   # the nearest type row over it, any folders between looked through as the ⚠ does
            a = next((o["type"] for o in reversed(above) if o["type"]), "")
            if a and a != r["type"]:
                made.setdefault(a, {}).setdefault(r["type"], None)
        above.append(r)
    return {a: kids for a, kids in made.items() if kids}, home


def has_dependencies(rows: list[dict], parts: dict | None) -> bool:
    """Whether any listed type goes into another — else the table has no
    arrangement by dependency to offer."""
    return bool(_dependencies(rows, parts)[0])


def by_dependency(rows: list[dict], parts: dict | None) -> list[dict]:
    """#265: a list's rows arranged by what goes into what, for ``table``
    (``_arranged``, the rows alone)."""
    return _arranged(rows, parts)[0]


def _arranged(rows: list[dict], parts: dict | None) -> tuple[list[dict], dict[str, list[str]]]:
    """``(rows, over)``: a list's rows arranged by what goes into what
    — every type row under the row of each type it goes into (``parts``:
    the cached ``made_of`` of the listed types; and the row it is nested
    under by hand), wherever in the list that is, to the bottom; a type
    going into two assemblies shows under each, one already on its own
    branch is not followed again. The folders give way, except the top
    ones, which stay as the table's sections: under each, first the rows
    that go into nothing listed and have parts, with their parts; then,
    under a folder ``NO_ASSEMBLY``, the rows that have neither (no such
    folder in a section of nothing else). A row carries ``times``, how
    many positions of the row above take it (None when HWDB names none),
    and ``was``, the folder it came from — which the table names it by,
    its own label after it. ``over`` is the links the walk followed, for
    each part the types it was put under: a ring of types is so cut where
    the arrangement cuts it, and what a part inherits (#266) agrees with
    where it is drawn."""
    made, home = _dependencies(rows, parts)
    over_of: dict[str, list[str]] = {}
    is_part = {p for kids in made.values() for p in kids}
    by_type: dict[str, list[int]] = {}
    for i, r in enumerate(rows):
        if r["type"]:
            by_type.setdefault(r["type"], []).append(i)
    out: list[dict] = []

    def place(i: int, level: int, over: str, branch: frozenset) -> None:
        r = rows[i]
        out.append({**r, "level": level, "times": made[over][r["type"]] if over else None,
                    "was": home[i]})
        if over and over not in over_of.setdefault(r["type"], []):
            over_of[r["type"]].append(over)
        for j in sorted(j for p in made.get(r["type"], {}) if p not in branch for j in by_type[p]):
            place(j, level + 1, r["type"], branch | {rows[j]["type"]})

    def reach(i: int) -> None:
        if i not in reached:
            reached.add(i)
            for p in made.get(rows[i]["type"], {}):
                for j in by_type[p]:
                    reach(j)

    # the rows a branch starts at: those that go into nothing listed — and, of a ring of types each going into
    # the next, the first listed, which nothing else would reach
    tops, reached = set(), set()
    for ring in (False, True):
        for i, r in enumerate(rows):
            if r["type"] and i not in reached and (ring or r["type"] not in is_part):
                tops.add(i)
                reach(i)

    i = 0
    while i < len(rows):   # a section: a top folder and what it holds, or a run of top rows that are no folders
        j, head = i + 1, rows[i] if rows[i].get("folder") else None
        while j < len(rows) and (rows[j]["level"] > 0 or (head is None and not rows[j].get("folder"))):
            j += 1
        mine = [k for k in range(i, j) if k in tops]
        with_parts = [k for k in mine if rows[k]["type"] in made]
        loose = [k for k in mine if rows[k]["type"] not in made]
        base = 1 if head else 0
        if head and mine:
            out.append({**head, "level": 0})
        for k in with_parts:
            place(k, base, "", frozenset({rows[k]["type"]}))
        if loose and with_parts:
            out.append({"type": "", "label": NO_ASSEMBLY, "level": base, "plan_of": "", "folder": True})
        for k in loose:
            place(k, base + (1 if with_parts else 0), "", frozenset({rows[k]["type"]}))
        i = j
    return out, over_of


def _inherit(rows: list[dict], vals: list, parts: dict | None) -> dict[str, dict]:
    """#266 (Anselmo + Marzio + Chao 2026-12-17): what each listed type
    inherits — ``{type: {"done": (date, assembly type), "fdone": …}}``: its
    nearest ancestor's last completed-by, which is the part's last
    needed-by when it has no other, and that ancestor's first completed-by
    likewise. Nearest is the closest assembly up the links that has the
    date — one without it is passed over; of several as near, the earliest
    date. A type listed twice goes by its first row's plan."""
    # table() takes rows as loosely as it always did (a row may lack its level): the walk gets them whole
    over = _arranged([{**r, "type": r.get("type") or "", "label": r.get("label") or "", "level": r.get("level") or 0} for r in rows], parts)[1]
    first: dict[str, dict] = {}
    for r, v in zip(rows, vals):
        if r["type"]:
            first.setdefault(r["type"], v)
    out: dict[str, dict] = {}
    for t in over:
        got = {}
        for k in ("done", "fdone"):
            near, seen = list(over[t]), {t}
            while near and k not in got:
                dated = [(first[a][k], a) for a in near if first[a][k] and _when(first[a][k])]
                if dated:
                    got[k] = min(dated, key=lambda d: (_when(d[0]), d[1]))
                seen.update(near)
                near = [a for n in near for a in over.get(n, []) if a not in seen]
        if got:
            out[t] = got
    return out


def cache_typed(inst: str, part_type_id: str, typed: dict | None, consortium: str = "") -> None:
    """#251: one ``ProductionCount`` row per type and consortium, as ``cache_plan``."""
    if typed is None:
        ProductionCount.objects.filter(instance=inst, part_type_id=part_type_id, consortium=consortium).delete()
        return
    ProductionCount.objects.update_or_create(
        instance=inst, part_type_id=part_type_id, consortium=consortium,
        defaults={**{k: typed.get(k) for k, _l in TYPED_KEYS},
                  "updated_by": (typed.get("updated_by") or "")[:150], "updated": (typed.get("updated") or "")[:40]})


def row_typed(inst: str, rows: list[dict], consortium: str) -> dict[str, dict]:
    """#251: the cached typed numbers a table's rows show, by ``plan_key`` —
    whose they are follows the plan (``row_plans``): this consortium's
    own over the plain ones, a ``plan_of`` row that consortium's."""
    by = {}
    for c in ProductionCount.for_instance(inst).filter(part_type_id__in=type_ids(rows)):
        by[(c.part_type_id, c.consortium)] = {k: getattr(c, k) for k, _l in TYPED_KEYS}
    out = {}
    for r in rows:
        if r.get("type"):
            t = by.get((r["type"], r.get("plan_of") or consortium)) or by.get((r["type"], ""))
            if t is not None:
                out[plan_key(r)] = t
    return out


def _plan_dict(p: ProductionPlan) -> dict:
    return {"needed": p.needed, "completed_by": p.completed_by, "needed_by": p.needed_by,
            "p6_completed_id": p.p6_completed_id, "p6_needed_id": p.p6_needed_id,
            "first_completed_by": p.first_completed_by, "first_needed_by": p.first_needed_by,
            "p6_first_completed_id": p.p6_first_completed_id, "p6_first_needed_id": p.p6_first_needed_id,
            "comment": p.comment, "batch_key": p.batch_key, "updated_by": p.updated_by, "updated": p.updated}


def cached_plans(inst: str, type_ids: list[str], consortium: str = "") -> dict[str, dict]:
    """The cached plans of the types, that consortium's own plan of a type
    over the type's plain one (#206)."""
    out = {}
    for p in (ProductionPlan.for_instance(inst).filter(part_type_id__in=type_ids)
              .filter(consortium__in=["", consortium]).order_by("consortium")):   # "" first, the suffixed one overrides
        out[p.part_type_id] = _plan_dict(p)
    return out


def row_plans(inst: str, rows: list[dict], consortium: str) -> dict[str, dict]:
    """The cached plans a table's rows show, by ``plan_key``: this
    consortium's own plan of each type over the plain one, and for a row
    naming ``plan_of`` that consortium's (else the plain one)."""
    out = cached_plans(inst, type_ids(rows), consortium)
    for r in rows:
        if r.get("plan_of"):
            p = cached_plans(inst, [r["type"]], r["plan_of"]).get(r["type"])
            if p is not None:
                out[plan_key(r)] = p
    return out


def type_plan(inst: str, part_type_id: str) -> dict | None:
    """The type page's plan (its Plan line, the dashboard's plan lines):
    the type's plain plan, else the first consortium's — P6 applied."""
    p = (ProductionPlan.for_instance(inst).filter(part_type_id=part_type_id)
         .order_by("consortium").first())
    return apply_p6({part_type_id: _plan_dict(p)})[part_type_id] if p else None


def type_plans(inst: str, part_type_id: str) -> list[dict]:
    """The type page's Plan rows (Chao 2026-10-22: every status tracker's
    plan, not the first): ``[{consortium, name, plan}]`` — one per
    consortium type listing the type when two or more do, by name, each
    with its own plan else the type's plain one (``plan`` None when
    neither exists); otherwise the single row ``type_plan`` gives."""
    shared = shared_by(inst, part_type_id)
    if len(shared) < 2:
        return [{"consortium": "", "name": "", "plan": type_plan(inst, part_type_id)}]
    by = {p.consortium: p for p in ProductionPlan.for_instance(inst).filter(part_type_id=part_type_id)}
    nm = names(inst, shared)
    out = []
    for c in sorted(shared, key=lambda c: nm.get(c) or c):
        p = by.get(c) or by.get("")
        out.append({"consortium": c, "name": nm.get(c) or c,
                    "plan": apply_p6({part_type_id: _plan_dict(p)})[part_type_id] if p else None})
    return out


_DETECTOR_RX = re.compile(r"(?<![A-Za-z0-9])(?:FD\d?-?)?(HD|VD)(?![A-Za-z0-9])")


def detector_of(full_name: str) -> str:
    """Chao 2026-10-22: the detector a consortium type belongs to, read off
    its hierarchy path — ``HD`` / ``VD`` when the path names exactly one
    (``FD-HD PDS``, ``FDVD CE``, ``FD2-VD …``), else ``""``. The overview
    groups its trackers by it."""
    found = set(_DETECTOR_RX.findall(full_name or ""))
    return found.pop() if len(found) == 1 else ""


def shared_by(inst: str, part_type_id: str) -> list[str]:
    """The consortium types whose cached component list names the type as
    its own — two or more = one plan per consortium (#206). A row that
    shows another table's plan (``plan_of``, #211) does not count: that
    table reuses a plan, it does not hold one."""
    return [lst.part_type_id for lst in ProductionList.for_instance(inst)
            if any(r.get("type") == part_type_id and not r.get("plan_of") for r in lst.rows)]


# ---- P6 (#206) --------------------------------------------------------------

def apply_p6(plans: dict[str, dict]) -> dict[str, dict]:
    """The plans with their P6 dates resolved: where a plan names an
    activity id, ``completed_by`` / ``needed_by`` become that activity's
    date (``YYYY-MM-DD``) and ``completed_src`` / ``needed_src`` say which
    activity; an id the last upload lacks, or one without a date, leaves
    the typed month and is listed in ``p6_missing``. The first-batch pair
    (``first_completed_by`` / ``first_needed_by``, Anselmo 2026-10-26)
    resolves the same way."""
    acts = p6.lookup({p.get(k[0]) for p in plans.values() for k in P6_ID_KEYS})
    out = {}
    for tid, p in plans.items():
        q = {**p, "completed_src": "", "needed_src": "", "first_completed_src": "", "first_needed_src": "", "p6_missing": [],
             "first_completed_by": p.get("first_completed_by") or "", "first_needed_by": p.get("first_needed_by") or ""}
        for k_id, k_date, k_src, kind in P6_ID_KEYS:
            aid = p.get(k_id) or ""
            if not aid:
                continue
            a = acts.get((aid, kind))
            if a is None:
                q["p6_missing"].append(f"{aid} is not in the latest P6 schedule")
            elif a.date is None:
                q["p6_missing"].append(f"{aid} has no date in P6 ({a.source or 'no source'})")
            else:
                q[k_date] = a.date.isoformat()
                q[k_src] = f"P6 {aid}: {a.name}" + (f" ({a.source})" if a.source else "")
        out[tid] = q
    return out


# ---- the mirror -------------------------------------------------------------

PASSED = ("QA/QC Tests - Passed All", "QA/QC Tests - Use As Is")   # the statuses the Passed QC column counts (Anselmo + Hajime 2026-11-20)
NOT_PRODUCED = ("In Fabrication", "Unknown", "no status")   # #251: every other status says fabrication is over (Chao 2026-12-02, Anselmo to confirm)


def counts(inst: str, type_ids: list[str]) -> dict[str, dict]:
    """Per type: its items in the mirror, the breakdown by HWDB status
    (most common first), how many are produced (#251: a status outside
    ``NOT_PRODUCED``) and how many hold a ``PASSED`` status —
    ``{tid: {n, made, ok, by_status: [(status, n)]}}``."""
    c = Counter()
    for tid, st in (HwdbComponentEvent.for_instance(inst).filter(part_type_id__in=type_ids)
                    .values_list("part_type_id", "status")):
        c[(tid, st or "no status")] += 1
    out = {tid: {"n": 0, "made": 0, "ok": 0, "by_status": []} for tid in type_ids}
    for (tid, st), n in c.most_common():
        out[tid]["n"] += n
        out[tid]["made"] += n if st not in NOT_PRODUCED else 0
        out[tid]["ok"] += n if st in PASSED else 0
        out[tid]["by_status"].append((st, n))
    return out


def spec_number(specifications, key: str) -> float | None:
    """The number an item holds under ``key`` in its latest specifications
    ``DATA`` — in any section holding the key, as the literal key or a
    dotted path, as the Stock table's ``count(C1 * C2)`` reads it (#190,
    ``specRaw`` on the fill page); None when there is none."""
    last = specifications[-1] if isinstance(specifications, list) and specifications else specifications
    data = last.get("DATA") if isinstance(last, dict) and isinstance(last.get("DATA"), dict) else last
    path = [p for p in key.split(".") if p]

    def at(o):
        if isinstance(o, dict) and key in o:
            return o[key]
        for p in path:
            if not isinstance(o, dict) or p not in o:
                return None
            o = o[p]
        return o
    v = None
    if isinstance(data, dict):
        v = next((x for x in (at(sec) for sec in data.values() if isinstance(sec, dict)) if x is not None), None)
        if v is None:
            v = at(data)
    if isinstance(v, bool) or v is None:
        return None
    try:
        return float(str(v).replace(",", ""))
    except ValueError:
        return None


def batch_counts(api, part_type_id: str, key: str) -> dict:
    """#261: a batch type's pieces, read from HWDB — every item of the
    type with its status and specifications (the list rows carry both),
    the number under ``key`` summed over all of them, the produced and
    those that passed QC by the rules of ``counts``. An item with no
    number adds nothing and is counted in ``missing``. Raises what the
    client raises."""
    from . import plotting   # its sweep of a type's items; plotting does not import this module
    out = {"items": 0, "missing": 0, "pieces": 0.0, "made": 0.0, "ok": 0.0}
    for _page, _pages, rows in plotting._pages(api, part_type_id):
        for r in rows:
            out["items"] += 1
            n = spec_number(r.get("specifications"), key)
            if n is None:
                out["missing"] += 1
                continue
            st = r.get("status")
            st = (st.get("name") if isinstance(st, dict) else st) or "no status"
            out["pieces"] += n
            out["made"] += n if st not in NOT_PRODUCED else 0
            out["ok"] += n if st in PASSED else 0
    return out


def _number_keys(node: dict, prefix: tuple = ()):
    """The dotted paths under ``node`` that end in something other than an
    object or a list."""
    for k, v in node.items():
        if isinstance(v, dict):
            yield from _number_keys(v, prefix + (str(k),))
        elif not isinstance(v, list):
            yield ".".join(prefix + (str(k),))


KEY_SAMPLE = 100   # the items the Batch key picker looks at


def batch_key_options(api, part_type_id: str) -> dict:
    """The plan page's Batch key picker (Chao 2026-12-11: "a selector to
    choose from spec keys besides typing"): the keys under which the type's
    items hold a number — each as ``spec_number`` reads it back, in a
    section of the latest ``DATA`` or on ``DATA`` itself — with how many
    items hold one, most first. Off the 100 items created last ("we want
    the latest items … reduce to 100 to make it quicker"): the list rows
    carry no update time and no sort is asked of HWDB, so the list's own
    direction is read off its first page — the two small types read on dev
    that day came lowest PID first. Newest first, that page is the sample;
    oldest first, the last page is, with the one before it when it is
    short. One call for a type of up to 100 items, three at most.
    ``{"items": n, "keys": [{"key", "n"}]}``; raises what the client raises."""
    def page(n):
        return list(api._make_request("GET", f"component-types/{part_type_id}/components",
                                      params={"page": n, "size": KEY_SAMPLE}).get("data") or [])

    def when(r):
        try:
            return datetime.fromisoformat(str(r.get("created"))).timestamp()
        except ValueError:
            return 0.0
    first = api._make_request("GET", f"component-types/{part_type_id}/components", params={"page": 1, "size": KEY_SAMPLE})
    rows = list(first.get("data") or [])
    pages = (first.get("pagination") or {}).get("pages") or 1
    if pages > 1 and rows and when(rows[0]) <= when(rows[-1]):   # oldest first: the newest are at the end
        last = page(pages)
        rows = last if len(last) >= KEY_SAMPLE else (rows if pages == 2 else page(pages - 1)) + last
    rows = sorted(rows, key=when, reverse=True)[:KEY_SAMPLE]
    seen = Counter()
    for r in rows:
        specs = r.get("specifications")
        last = specs[-1] if isinstance(specs, list) and specs else specs
        data = last.get("DATA") if isinstance(last, dict) and isinstance(last.get("DATA"), dict) else last
        if not isinstance(data, dict):
            continue
        keys = set(_number_keys({k: v for k, v in data.items() if not isinstance(v, dict)}))
        for sec in data.values():
            if isinstance(sec, dict):
                keys.update(_number_keys(sec))
        seen.update(k for k in keys if spec_number(specs, k) is not None)
    return {"items": len(rows), "keys": [{"key": k, "n": n} for k, n in sorted(seen.items(), key=lambda kn: (-kn[1], kn[0]))]}


def cache_batch(inst: str, part_type_id: str, key: str, c: dict) -> None:
    ProductionBatch.objects.update_or_create(
        instance=inst, part_type_id=part_type_id, key=key,
        defaults={k: c[k] for k in ("items", "missing", "pieces", "made", "ok")})


def cached_batch(inst: str, plans: dict[str, dict]) -> dict[tuple, dict]:
    """The pieces last read for the batch keys the plans name, by
    ``(type, key)`` — the table's ``batch``."""
    keys = {p["batch_key"] for p in plans.values() if p.get("batch_key")}
    return {(b.part_type_id, b.key): {"items": b.items, "missing": b.missing, "pieces": b.pieces, "made": b.made, "ok": b.ok}
            for b in ProductionBatch.for_instance(inst).filter(key__in=keys)} if keys else {}


def names(inst: str, type_ids: list[str]) -> dict[str, str]:
    return dict(HierarchyNode.for_instance(inst)
                .filter(level=HierarchyNode.LEVEL_TYPE, part_type_id__in=type_ids)
                .values_list("part_type_id", "name"))


# ---- the table --------------------------------------------------------------

COLUMNS = ["Type ID", "Needed", "Spares", "Produced", "Passed QC", "At assembly factory", "In HWDB", "Produced", "Passed QC", "First completed by", "First needed by", "Last completed by", "Last needed by",
           "Float (months)", "Comment"]   # Anselmo 2026-10-26: the first batch's two dates before the last batch's


def month_label(v) -> str:
    """``2027-03`` → ``Mar 2027``; a full date (P6) ``2029-03-08`` → ``8 Mar
    2029``; anything else as written."""
    d = _DATE_RX.match(str(v or "").strip())
    if d and 1 <= int(d.group(2)) <= 12:
        return f"{int(d.group(3))} {_MONTHS[int(d.group(2)) - 1]} {d.group(1)}"
    m = _MONTH_RX.match(str(v or "").strip())
    if m and 1 <= int(m.group(2)) <= 12:
        return f"{_MONTHS[int(m.group(2)) - 1]} {m.group(1)}"
    return str(v or "").strip()


def _ym(v) -> tuple[int, int] | None:
    m = _MONTH_RX.match(str(v or "").strip())
    return (int(m.group(1)), int(m.group(2))) if m and 1 <= int(m.group(2)) <= 12 else None


def months_between(a, b) -> int | None:
    """Whole months from month ``a`` to month ``b`` (the slide's Float)."""
    x, y = _ym(a), _ym(b)
    if x is None or y is None:
        return None
    return (y[0] - x[0]) * 12 + (y[1] - x[1])


def _values(r: dict, plans: dict[str, dict], cnt: dict[str, dict], typed: dict[str, dict], batch: dict[tuple, dict]) -> dict:
    """A type row's values before they are formatted: its plan's, its
    numbers typed by hand (#251), its count and, for a batch type (#261),
    its pieces — ``b`` is None when the plan names no key or the pieces
    were never read."""
    p = plans.get(plan_key(r)) or {}
    c = cnt.get(r["type"]) or {"n": 0, "by_status": []}
    t = typed.get(plan_key(r)) or {}
    done, need = p.get("completed_by") or "", p.get("needed_by") or ""
    bkey = p.get("batch_key") or ""
    b = batch.get((r["type"], bkey)) if bkey else None
    return {"p": p, "needed": p.get("needed"), "n": c["n"], "made": c.get("made", 0), "ok": c.get("ok", 0), "by_status": list(c["by_status"]),
            "bkey": bkey, "b": b, "bmade": b["made"] if b else None, "bok": b["ok"] if b else None,
            **{k: t.get(k) for k, _l in TYPED_KEYS},
            "fdone": p.get("first_completed_by") or "", "fneed": p.get("first_needed_by") or "",
            "done": done, "need": need, "float": months_between(done, need)}   # the float: the last batch's pair


def _totals(rows: list[dict], vals: list, i: int) -> dict:
    """#232: a folder's values — the totals of the type rows under it, at
    any depth: needed, the numbers typed by hand (#251) and the counts
    summed, the first batch's dates the earliest, the last batch's the
    latest, the float the smallest. A type listed twice under it counts
    once (a plan and its typed numbers once, by ``plan_key``)."""
    lv = rows[i].get("level") or 0
    types, keys, st, floats, ok, made = set(), set(), Counter(), [], 0, 0
    sums = {k: None for k in ("needed", *(k for k, _l in TYPED_KEYS))}
    batches, bsum = set(), {"bmade": None, "bok": None}   # #261: a type's pieces once per key
    dates = {k: [] for k in ("fdone", "fneed", "done", "need")}
    for j in range(i + 1, len(rows)):
        r, v = rows[j], vals[j]
        if (r.get("level") or 0) <= lv:
            break
        if r.get("folder"):
            continue
        if r["type"] not in types:
            types.add(r["type"])
            st.update(dict(v["by_status"]))
            ok += v["ok"]
            made += v["made"]
        if v["b"] and (r["type"], v["bkey"]) not in batches:
            batches.add((r["type"], v["bkey"]))
            for k in bsum:
                bsum[k] = (bsum[k] or 0) + v[k]
        if plan_key(r) in keys:
            continue
        keys.add(plan_key(r))
        for k in sums:
            if v[k] is not None:
                sums[k] = (sums[k] or 0) + v[k]
        if v["float"] is not None:
            floats.append(v["float"])
        for k in dates:
            if v[k]:
                dates[k].append(v[k])
    return {"p": {}, **sums, **bsum, "bkey": "", "b": None,
            "n": sum(st.values()), "made": made, "ok": ok, "by_status": st.most_common(), "n_types": len(types),
            "fdone": min(dates["fdone"], default=""), "fneed": min(dates["fneed"], default=""),
            "done": max(dates["done"], default=""), "need": max(dates["need"], default=""),
            "float": min(floats, default=None)}


def _pieces(v) -> str:
    """A sum of pieces as the table shows it: whole when it is whole."""
    return "" if v is None else f"{int(v):,}" if float(v).is_integer() else f"{v:,.1f}"


def _batch_note(v: dict) -> str:
    """#261: a batch cell's tooltip — what was summed, and what is missing."""
    if not v["bkey"]:
        return ""
    b = v["b"]
    if b is None:
        return f"“{v['bkey']}” not read from HWDB yet — open this consortium’s table"
    n = f"“{v['bkey']}” summed over {b['items']:,} item{'s' if b['items'] != 1 else ''} in HWDB"
    return n + (f" — {b['missing']:,} hold{'s' if b['missing'] == 1 else ''} no number" if b["missing"] else "")


def table(rows: list[dict], plans: dict[str, dict], cnt: dict[str, dict],
          nm: dict[str, str], today: date | None = None, typed: dict[str, dict] | None = None,
          batch: dict[tuple, dict] | None = None, parts: dict | None = None) -> list[dict]:
    """The consortium's table: per listed type its label (or name), plan
    values and count, shaped for the partial — ``month`` cells carry
    ``past`` for the green tint, the count cell its status breakdown. A
    folder row (#232) carries the totals of the type rows under it.
    ``typed`` (#251) is the rows' numbers typed by hand, by ``plan_key``;
    ``batch`` (#261) the pieces read for the batch types, by ``(type, key)``.
    ``parts`` (#265) is what the listed types are made of: with a row
    nested under a type's row by hand it says what each part goes into,
    and a part inherits its needed-by dates from there (#266, ``_inherit``)
    — shown beside its own; the float is off the inherited one where the
    row has no needed-by of its own (``float_inh``), and the ⚠ of #211
    marks a part completed after the assembly it inherits from."""
    today = today or date.today()
    now = (today.year, today.month)
    vals = [None if r.get("folder") else _values(r, plans, cnt, typed or {}, batch or {}) for r in rows]
    inherited = _inherit(rows, vals, parts)
    for r, v in zip(rows, vals):   # before the folders' totals: a folder's tightest float counts these too
        if v is None:
            continue
        got = inherited.get(r["type"]) or {}
        v.update(inh=got, float_inh=False)
        if not v["need"] and "done" in got:
            v["float"] = months_between(v["done"], got["done"][0])
            v["float_inh"] = v["float"] is not None
    for i, r in enumerate(rows):
        if r.get("folder"):
            vals[i] = _totals(rows, vals, i)

    def named(r) -> tuple[str, str, str]:
        label = r.get("label") or nm.get(r["type"]) or r["type"]
        was = "" if (r.get("was") or "").lower() == label.lower() else r.get("was") or ""
        return label, was, f"{was} {label}" if was else label   # #265, arranged by dependency: the folder it came from, then its label
    names: dict[str, str] = {}   # a type's name, by its first row — what a part's inherited date is said to be of
    for r in rows:
        if r["type"]:
            names.setdefault(r["type"], named(r)[2])
    out = []
    path: list[str] = []              # the open rows' labels — a folder's fold key
    for i, r in enumerate(rows):
        tid, v, folder = r["type"], vals[i], bool(r.get("folder"))
        p = v["p"]
        done, need, fdone, fneed = v["done"], v["need"], v["fdone"], v["fneed"]
        level = r.get("level") or 0
        del path[level:]
        label, was, name = named(r)
        inh = v.get("inh") or {}
        ineed, ifneed = inh.get("done") or ("", ""), inh.get("fdone") or ("", "")   # (the date, the assembly's type)
        out.append({
            "type": tid, "label": label, "name": name,
            "folder": folder, "n_types": v.get("n_types", 0),
            "key": "f:" + "/".join(path + [label]) if folder else tid,   # what the fold is remembered by
            "level": level, "plan_of": r.get("plan_of") or "",
            # #265, arranged by dependency: ×n of the row above, and the folder it came from unless that says its own name again
            "times": r.get("times") or "", "was": was,
            "has_children": i + 1 < len(rows) and (rows[i + 1].get("level") or 0) > level,
            "dep_warn": _after_parent("Last completed by", done, {"label": names.get(ineed[1]), "completed_by": ineed[0]}, "completed_by"),
            "first_dep_warn": _after_parent("First completed by", fdone, {"label": names.get(ifneed[1]), "first_completed_by": ifneed[0]}, "first_completed_by"),
            # #266: the needed-by dates the row inherits, and whose completed-by each is
            "needed_inh": month_label(ineed[0]), "needed_inh_of": names.get(ineed[1]) or "",
            "first_needed_inh": month_label(ifneed[0]), "first_needed_inh_of": names.get(ifneed[1]) or "",
            "float_inh": bool(v.get("float_inh")),
            "has_plan": plan_key(r) in plans,
            "needed": "" if v["needed"] is None else f"{v['needed']:,}",
            **{k: "" if v[k] is None else f"{v[k]:,}" for k, _l in TYPED_KEYS},   # #251: typed by hand
            "n": f"{v['n']:,}", "by_status": ", ".join(f"{n} {st}" for st, n in v["by_status"]),
            "made": f"{v['made']:,}",   # #251: of them, the produced
            "ok": f"{v['ok']:,}",   # of them, Passed All or Use As Is
            # #261: a batch type's pieces — of the items produced, of those that passed QC
            "batch_key": v["bkey"], "bmade": _pieces(v["bmade"]), "bok": _pieces(v["bok"]),
            "batch_note": _batch_note(v), "batch_missing": bool(v["b"] and v["b"]["missing"]),
            "first_completed_by": month_label(fdone), "first_completed_past": bool(_ym(fdone)) and _ym(fdone) <= now,
            "first_completed_src": p.get("first_completed_src") or "",
            "first_needed_by": month_label(fneed), "first_needed_past": bool(_ym(fneed)) and _ym(fneed) <= now,
            "first_needed_src": p.get("first_needed_src") or "",
            "completed_by": month_label(done), "completed_past": bool(_ym(done)) and _ym(done) <= now,
            "completed_src": p.get("completed_src") or "",
            "needed_by": month_label(need), "needed_past": bool(_ym(need)) and _ym(need) <= now,
            "needed_src": p.get("needed_src") or "",
            "p6_missing": "; ".join(p.get("p6_missing") or []),
            "float": "" if v["float"] is None else str(v["float"]),
            "comment": p.get("comment") or "",
            "updated_by": p.get("updated_by") or "", "updated": p.get("updated") or "",
            # #263: the same values unformatted, for the Timeline view (chart)
            "raw": {"needed": v["needed"], **{k: v[k] for k, _l in TYPED_KEYS}, "n": v["n"], "made": v["made"], "ok": v["ok"],
                    "fdone": fdone, "fneed": fneed, "done": done, "need": need, "float": v["float"],
                    "ineed": ineed[0], "ifneed": ifneed[0]},   # #266: the inherited pair
        })
        path.append(label)
    return out


def _after_parent(what: str, mine, parent: dict | None, key: str) -> str:
    """#211: the dependency mark — the part's month comes after the
    assembly's it goes into (both known) → the tooltip; "" otherwise.
    The assembly is the one the part inherits the date from (#266)."""
    theirs = (parent or {}).get(key) or ""
    a, b = _ym(mine), _ym(theirs)
    if a is None or b is None or a <= b:
        return ""
    return f"{what} {month_label(mine)} is after {parent['label']}’s {month_label(theirs)}"


def resources_rows(rows: list[dict], nm: dict[str, str], info: dict[str, dict], counts: dict[str, dict]) -> list[dict]:
    """#213 round 2 (Hajime 2026-11-10): the resources table's rows off a
    component list — each list row with its label (or the mirror's type
    name), ``has_children`` for the fold, the type's QA/QC ``checklists``
    and ``procedures`` (names, from ``info[tid]``), whether it has an ES
    config (``es``) and its item count in the mirror (``n``)."""
    out = []
    path: list[str] = []
    for i, r in enumerate(rows):
        tid, level = r["type"], r.get("level") or 0
        inf = info.get(tid) or {}
        label = r.get("label") or nm.get(tid) or tid
        del path[level:]
        out.append({"type": tid, "label": label, "level": level,
                    "folder": bool(r.get("folder")),   # #232: a heading row, no type behind it
                    "key": "f:" + "/".join(path + [label]) if r.get("folder") else tid,
                    "has_children": i + 1 < len(rows) and (rows[i + 1].get("level") or 0) > level,
                    "checklists": list(inf.get("checklists") or []), "procedures": list(inf.get("procedures") or []),
                    "es": bool(inf.get("es")), "n": (counts.get(tid) or {}).get("n", 0)})
        path.append(label)
    return out


# #263: the numbers the Timeline view can set against Needed — three counted in HWDB, three typed by hand
CHART_NUMS = (("ok", "Passed QC"), ("made", "Produced"), ("n", "In HWDB"),
              ("produced", "Produced (by hand)"), ("passed_qc", "Passed QC (by hand)"), ("at_factory", "At assembly factory"))
_CHART_DATES = ("fneed", "fdone", "need", "done")   # drawn in this order, the last pair on top


def _when(v) -> date | None:
    """A plan's date as a day: a month at its middle, a P6 date as it is."""
    v = str(v or "").strip()
    m, d = _MONTH_RX.match(v), _DATE_RX.match(v)
    try:
        return date(int(m.group(1)), int(m.group(2)), int(d.group(3)) if d else 15) if m else None
    except ValueError:
        return None


def float_words(f) -> str:
    """A float in months as the Timeline view says it."""
    if f is None:
        return ""
    return f"{f} mo float" if f > 0 else f"⚠ {-f} mo late" if f < 0 else "no float"


def chart(table: list[dict], today: date | None = None) -> dict | None:
    """#263 (Chao 2026-12-15): the Timeline view of a table — each row
    gains ``g``, what the view draws in place of its number and date
    cells, every place a percentage written out (``"12.50"``):

    - a type row's ``key``, the day the view's other order sorts by —
      its last needed-by, else the last completed-by, else the first
      batch's two, an inherited needed-by (#266) next after its own ("" with
      no date) — and ``path``, the names it sits
      under, which that order shows since the tree is gone;
    - a type row's ``bar``, scaled to its own needed plus spares (None
      without a number): ``segs`` the HWDB counts end to end — passed
      QC, what Produced adds to it, what In HWDB adds to that —, ``base``
      and ``spare`` the track, ``need`` the line at Needed, ``hand`` /
      ``handq`` / ``af`` the three typed by hand; ``figs`` each of
      CHART_NUMS as the table writes it;
    - its ``marks`` (the four dates), ``conn`` (the last pair's float:
      ``ok``, ``late`` or ``zero``) and ``fl`` (the float in words, to
      the right of the pair or, near the right edge, to its left);
    - its ``asm`` (#265, #266): the last needed-by it inherits, its
      nearest assembly's last completed-by — ``late`` and ``w``, the
      stretch to its own, when it is completed after it (the table's ⚠);
      a row with no needed-by of its own has its float's band and words
      to that date (``conn``, ``fl`` — the words say "inherited");
    - a folder row's ``env``: the earliest to the latest date under it.

    Returns the axis: ``years``, ``today`` and ``grid``, the lines behind
    every row as one CSS background — None for a table of no rows. A
    month is drawn at its middle."""
    if not table:
        return None
    today = today or date.today()

    def days(r):
        return [d for d in (_when(r["raw"][k]) for k in _CHART_DATES) if d]

    every = [d for r in table if not r["folder"] for d in days(r)] + [today]
    t0 = date(min(every).year - 1, 12, 1)   # a month of room before the first year's line
    span = ((max(every) - t0).days or 1) * 1.2   # and room on the right for a float's words

    def x(d) -> float:
        return (d - t0).days / span * 100

    def pc(v: float) -> str:
        return f"{v:.2f}"

    path: list[str] = []
    for i, r in enumerate(table):
        raw, g = r["raw"], {}
        r["g"] = g
        del path[r["level"]:]
        path.append(r["name"])
        if r["folder"]:
            kids = []
            for k in table[i + 1:]:
                if k["level"] <= r["level"]:
                    break
                if not k["folder"]:
                    kids.append(k)
            ds = [d for k in kids for d in days(k)]
            if ds:
                a, b = x(min(ds)), x(max(ds))
                g["env"] = {"x": pc(a), "w": pc(max(b - a, .3))}
                if raw["float"] is not None:
                    g["fl"] = {"text": "tightest: " + float_words(raw["float"]), "x": pc(a if b > 72 else b), "left": b > 72}
            continue
        g["path"] = " › ".join(path[:-1])
        g["key"] = next((d.isoformat() for d in (_when(raw[k]) for k in ("need", "ineed", "done", "fneed", "ifneed", "fdone")) if d), "")
        need, sp = raw["needed"], raw["spares"] or 0
        g["figs"] = [(k, r[k] or "–") for k, _l in CHART_NUMS]
        if need is not None or raw["n"] or any(raw[k] is not None for k in ("produced", "passed_qc", "at_factory")):
            dom = max((need or 0) + sp, raw["n"], raw["produced"] or 0, raw["passed_qc"] or 0, raw["at_factory"] or 0, 1)
            # each piece is what its count adds to the one before: Passed QC, Produced, In HWDB
            parts = [p for p in (("s3", raw["ok"]), ("s2", raw["made"] - raw["ok"]), ("s1", raw["n"] - raw["made"])) if p[1] > 0]
            segs, at = [], 0
            for j, (k, n) in enumerate(parts):
                segs.append({"k": k, "x": pc(at / dom * 100), "w": pc(n / dom * 100), "end": j == len(parts) - 1})
                at += n
            g["bar"] = {"segs": segs,
                        "base": pc(need / dom * 100) if need is not None else "",
                        "spare": {"x": pc(need / dom * 100), "w": pc(sp / dom * 100)} if need is not None and sp else None,
                        "need": pc(need / dom * 100) if need is not None else "",
                        "hand": pc(raw["produced"] / dom * 100) if raw["produced"] else "",
                        "handq": pc(raw["passed_qc"] / dom * 100) if raw["passed_qc"] else "",
                        "af": pc(raw["at_factory"] / dom * 100) if raw["at_factory"] else ""}
        g["marks"] = [{"k": k, "x": pc(x(_when(raw[k])))} for k in _CHART_DATES if _when(raw[k])]
        a, b, over = _when(raw["done"]), _when(raw["need"]), _when(raw["ineed"])
        if over:
            late = bool(r["dep_warn"]) and bool(a)
            g["asm"] = {"x": pc(x(over)), "late": late, "w": pc(x(a) - x(over)) if late else ""}
        if a and over and not b and not late:   # no needed-by of its own: the float is to the inherited one (late: the red stretch says it)
            g["conn"] = {"k": "zero" if raw["float"] == 0 else "ok", "x": pc(x(a)), "w": pc(x(over) - x(a))}
        if over and not b and raw["float"] is not None:
            hi = max(x(d) for d in days(r) + [over])
            g["fl"] = {"text": float_words(raw["float"]) + ", inherited", "x": pc(min(x(d) for d in days(r) + [over]) if hi > 78 else hi), "left": hi > 78}
        if a and b:
            f = raw["float"]
            lo, hi = x(min(a, b)), x(max(a, b))
            g["conn"] = {"k": "late" if (f < 0 if f is not None else a > b) else "zero" if f == 0 else "ok", "x": pc(lo), "w": pc(hi - lo)}
            if f is not None:
                first = min(x(d) for d in days(r))
                g["fl"] = {"text": float_words(f), "x": pc(first if hi > 78 else hi), "left": hi > 78}
    years = [(y, x(date(y, 1, 1))) for y in range(min(every).year, max(every).year + 2)]
    lines = [f"repeating-linear-gradient(to bottom, var(--dim) 0 4px, transparent 4px 7px) {pc(x(today))}% 0 / 1.5px 100% no-repeat"]
    for y, at in years:
        for q in range(4):
            v = x(date(y, 1 + 3 * q, 1))
            if v <= 100:
                lines.append(f"linear-gradient(var(--rule{'-soft' if q else '-hard'}), var(--rule{'-soft' if q else '-hard'})) {pc(v)}% 0 / 1px 100% no-repeat")
    return {"years": [{"y": y, "x": pc(at)} for y, at in years if at <= 100], "today": pc(x(today)), "grid": ", ".join(lines), "nums": CHART_NUMS,
            "asm": any("asm" in r["g"] for r in table)}   # #265: whether the key names the assembly's line


def columns(table: list[dict]) -> dict[str, bool]:
    """#211 (Chao 2026-11-04: the table gets too wide): which optional
    columns have anything in them — the comment, for now — so the partial
    leaves the empty ones out. The first batch's two dates always show
    (Chao, the same day)."""
    comment, batch = any(r["comment"] for r in table), any(r["batch_key"] for r in table)   # #261: the two batch columns only where a row is a batch type
    inh = any(r["needed_inh"] or r["first_needed_inh"] for r in table)   # #266: the two inherited columns only where a row inherits a date
    return {"comment": comment, "batch": batch, "inh": inh,
            "ticks": [t for t in TICKS if (t[0] != "comment" or comment) and (t[0] not in ("bmade", "bok") or batch) and (t[0] not in ("ifneed", "ineed") or inh)]}


TICKS = [("type", "Type ID"), ("needed", "Needed"), ("spares", "Spares"), ("produced", "Produced (by hand)"), ("passed_qc", "Passed QC (by hand)"), ("at_factory", "At assembly factory"),
         ("n", "In HWDB"), ("made", "Produced (HWDB)"), ("ok", "Passed QC (HWDB)"),
         ("bmade", "Batch items produced"), ("bok", "Batch items passed QC"), ("fdone", "First completed"), ("fneed", "First needed"), ("ifneed", "First needed (inherited)"),
         ("done", "Last completed"), ("need", "Last needed"), ("ineed", "Last needed (inherited)"), ("float", "Float"), ("comment", "Comment")]   # a tick per column (Chao 2026-11-04)



# ---- the table as a file ------------------------------------------------------

EXPORT_COLUMNS = ["Component", "Level", "Type ID", "Needed", "Spares", "Produced (by hand)", "Passed QC (by hand)", "At assembly factory", "In HWDB",
                  "Produced (HWDB)", "Passed QC (HWDB)", "Batch items produced", "Batch items passed QC", "First completed by", "First needed by", "Last completed by", "Last needed by",
                  "First needed by (inherited)", "Last needed by (inherited)", "Float (months)", "Comment"]
_EXPORT_KEYS = ("needed", "spares", "produced", "passed_qc", "at_factory", "n", "made", "ok", "bmade", "bok",
                "first_completed_by", "first_needed_by", "completed_by", "needed_by", "first_needed_inh", "needed_inh", "float")
_EXPORT_TEXT = (0, len(EXPORT_COLUMNS) - 1)   # the two columns of typed words


def export_rows(table: list[dict]) -> list[list]:
    """Chao 2026-12-03: a table as the rows of a spreadsheet, one per
    ``EXPORT_COLUMNS`` — every row and every column whatever the page has
    folded or unticked, the counts as numbers, the dates as the page words
    them, a row's depth in a column of its own."""
    def cell(v):
        s = str(v).replace(",", "")
        return int(s) if re.fullmatch(r"-?\d+", s) else float(s) if re.fullmatch(r"-?\d+\.\d+", s) else v
    return [[r["label"], r["level"], r["type"], *(cell(r[k]) for k in _EXPORT_KEYS), r["comment"]] for r in table]


def export_csv(table: list[dict]) -> str:
    """The table as CSV. A label or comment that starts like a formula gets
    an apostrophe before it — a spreadsheet would compute "- delayed"."""
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(EXPORT_COLUMNS)
    for row in export_rows(table):
        for i in _EXPORT_TEXT:
            if row[i][:1] in ("=", "+", "-", "@"):
                row[i] = "'" + row[i]
        w.writerow(row)
    return buf.getvalue()


def export_xlsx(table: list[dict], title: str) -> bytes:
    """The table as a one-sheet workbook: the header bold and frozen with
    the first column, a row's name indented by its level."""
    import openpyxl
    from openpyxl.styles import Alignment, Font
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = re.sub(r"[\[\]:*?/\\]", " ", title)[:31] or "Production status"
    ws.append(EXPORT_COLUMNS)
    for c in ws[1]:
        c.font = Font(bold=True)
    for row in export_rows(table):
        ws.append(row)
        cells = ws[ws.max_row]
        cells[0].alignment = Alignment(indent=row[1])
        for i in _EXPORT_TEXT:
            cells[i].data_type = "s"   # never a formula, whatever it starts with
    ws.freeze_panes = "B2"
    for i, _name in enumerate(EXPORT_COLUMNS):
        ws.column_dimensions[openpyxl.utils.get_column_letter(i + 1)].width = 44 if i in _EXPORT_TEXT else 16
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
