"""Consortium checklist forms (issue #95, phase 1) — the iPad app's
checklist scenes as schema-driven web forms (Hajime/Greg, 2026-08-07).

- **Schema** — one JSON per checklist on the component TYPE's images, named
  ``Checklist_{typeid}_{name}.json`` (same convention as the ES config;
  re-uploading a filename appends a version and the newest wins). A type may
  carry several named checklists.
- **Shape** — a vertical flow of sections, each a list of typed fields from
  a CLOSED vocabulary mirroring the iPad widgets: ``check`` (tri-state),
  ``number`` (units + tolerance), ``table`` (point-measurement grid),
  ``text``, ``textarea``, ``datetime``, ``select``, ``photo``, ``qr``,
  ``steps``, ``static``, ``imagemap``, ``plot`` — plus a ``row`` grouping that renders its child
  fields side by side (stacked on phones). Order IS the layout; there are
  no coordinates. A section's ``level`` (2, 3) nests it under the section
  before it; the list stays flat, only the rendering nests.
- **Data** — submissions land in HWDB only: photos post first (for their
  image_ids), then one test record of the schema's ``test_type_name`` whose
  ``test_data.DATA`` is keyed ``{section title: {field label: value}}``.
  Nothing permanent is stored locally.
"""

from __future__ import annotations

import json
import logging
import math
import re

logger = logging.getLogger(__name__)

PTID_LITERAL_RX = re.compile(r"[A-Za-z]\d{11}")   # a component type id written in a column definition

FIELD_TYPES = {"check", "number", "table", "text", "textarea", "datetime",
               "select", "photo", "qr", "steps", "static", "link", "imagemap",
               "plot", "assembly", "sum", "position"}

# Field types whose value may ALSO be folded into the item's latest
# specifications DATA (the ``to_spec`` flag, #96 — "sometimes they do store
# in the Item Specifications as well", Hajime 2026-08-07).
SPEC_CAPABLE = {"check", "number", "table", "text", "textarea", "datetime",
                "select", "qr"}
POSITION_KEY = "Detector Position"   # #248: positions.KEY, spelled here to keep this module free of the models (a test holds the two together)


RETIRED_MARK = "[retired]"   # in the image's HWDB comment, so a listing knows without loading the schema
PROCEDURE_MARK = "[procedure]"   # likewise (#213 round 2): a static information page — procedure, drawings — not a form
TABLE_MARK = "[table]"   # likewise (#231): the file holds a table of links — the columns the type's Resources page adds to its own


def comment_marks(cfg: dict) -> str:
    """The marks a saved schema's HWDB comment ends with, each led by a space."""
    return ((f" {RETIRED_MARK}" if cfg.get("retired") else "") + (f" {PROCEDURE_MARK}" if cfg.get("procedure") else "")
            + (f" {TABLE_MARK}" if clean_table(cfg.get("table")) is not None else ""))

def available(api, part_type_id: str, rows=None) -> list[dict]:
    """``[{name, image_id, image_name, created, retired, procedure, table}]`` — the newest row
    per checklist name among the type's ``Checklist_{typeid}_{name}.json``
    images. ``rows`` lets a caller that already listed the type's images
    (the part page shares the ES config's listing) skip the fetch. Any
    failure is an empty list — the card just doesn't render. ``retired``
    (Chao 2026-10-08): the schema's ``retired`` flag, mirrored into the
    newest version's HWDB comment by the editor — such a checklist is
    left off item pages and choosers (``active``), the editor still
    lists it. ``procedure`` (#213 round 2) the same way: the checklist is a
    static page of procedures / drawings, listed apart from the QA/QC
    checklists on the resources pages. ``table`` (#231) likewise: it
    holds a table of links."""
    try:
        if rows is None:
            rows = api.get_component_type_images(part_type_id).get("data") or []
        prefix = f"Checklist_{part_type_id}_"
        best = {}
        for r in rows:
            n = (r.get("image_name") or "") if isinstance(r, dict) else ""
            if not (n.startswith(prefix) and n.lower().endswith(".json")):
                continue
            name = n[len(prefix):-len(".json")]
            cur = best.get(name)
            if name and (cur is None
                         or (r.get("created") or "") > (cur.get("created") or "")):
                best[name] = r
        return [{"name": k, "image_id": str(v["image_id"]),
                 "image_name": v.get("image_name"), "created": v.get("created"),
                 "retired": RETIRED_MARK in str(v.get("comments") or ""),
                 "procedure": PROCEDURE_MARK in str(v.get("comments") or ""),
                 "table": TABLE_MARK in str(v.get("comments") or "")}
                for k, v in sorted(best.items())]
    except Exception as e:
        logger.warning("checklist listing for %s failed: %s", part_type_id, e)
        return []


def active(api, part_type_id: str, rows=None) -> list[dict]:
    """``available`` without the retired checklists — what item pages and
    choosers list."""
    return [r for r in available(api, part_type_id, rows=rows) if not r["retired"]]


def load(api, part_type_id: str, name: str):
    """``(normalized schema | None, message)`` for one named checklist."""
    row = next((r for r in available(api, part_type_id) if r["name"] == name), None)
    if row is None:
        return None, f"No checklist “{name}” on type {part_type_id}."
    try:
        cfg = json.loads(api.get_image_response(row["image_id"]).content)
    except Exception as e:
        logger.warning("checklist %s/%s failed to load: %s", part_type_id, name, e)
        return None, f"Checklist {row['image_name']} failed to load ({e})."
    if not isinstance(cfg, dict):
        return None, f"Checklist {row['image_name']} is not a JSON object."
    return normalize(cfg, name), f"Schema: {row['image_name']}"


def _type_ids(text) -> str:
    """A Type ID, or several comma/space-separated (#210) — uppercased,
    deduped and comma-joined; "" when empty or any one is malformed."""
    tids = [t for t in re.split(r"[\s,]+", str(text or "").strip().upper()) if t]
    if tids and all(re.fullmatch(r"[A-Z]\d{11}", t) for t in tids):
        return ",".join(dict.fromkeys(tids))
    return ""


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


# a limit with a leading < or > (Hajime 2026-10-05: "< 30 mm" excludes 30);
# <= / >= keep the end closed
_BOUND = re.compile(r"^\s*([<>])\s*(=?)\s*(.*)$")


def _bound(v):
    """A limit as ``(value, open)``: a number, or a string such as ``"<30"``
    / ``">5"`` for a strict (open) end."""
    m = _BOUND.match(v) if isinstance(v, str) else None
    val = _num(m.group(3) if m else v)
    return val, bool(m and not m.group(2) and val is not None)


def _tol_range(f: dict) -> dict:
    """``{min, max, range}`` (+ ``min_open`` / ``max_open`` when an end is
    strict) from a tolerance spec: explicit min/max, or nominal ± tol — the
    field-level vocabulary, reused per table column (#109 review)."""
    nominal, tol = _num(f.get("nominal")), _num(f.get("tol"))
    (lo, lo_open), (hi, hi_open) = _bound(f.get("min")), _bound(f.get("max"))
    if nominal is not None and tol is not None:
        # round: 1.6 + 0.1 must be 1.7, not 1.7000000000000002
        lo = round(nominal - tol, 9) if lo is None else lo
        hi = round(nominal + tol, 9) if hi is None else hi
    if lo is not None and hi is not None:
        rng = (f"{lo:g} – {hi:g}" if not (lo_open or hi_open)
               else f"{lo:g} {'<' if lo_open else '≤'} … {'<' if hi_open else '≤'} {hi:g}")
    elif lo is not None:
        rng = f"{'>' if lo_open else '≥'} {lo:g}"
    elif hi is not None:
        rng = f"{'<' if hi_open else '≤'} {hi:g}"
    else:
        rng = ""
    out = {"min": lo, "max": hi, "range": rng}
    if nominal is not None:
        # Hajime 2026-10-12: the nominal shows grey in the empty box (an
        # HTML placeholder — visible, never a value)
        out["nominal"] = nominal
    if lo_open:
        out["min_open"] = True
    if hi_open:
        out["max_open"] = True
    return out


# #109: computed table cells — only cell refs, numbers, + - * / ( ) and
# the few functions below ever reach the evaluator. Hajime 2026-10-13
# (Minnesota, HD field cages): ``R<n>C<m>`` reads row n's cell (``C<m>``
# stays the cell's own row), and arc-tangent & co. with ``pi`` join the
# arithmetic — radians, like every calculator.
_FORMULA_TOKEN = re.compile(r"[Rr]\d+[Cc]\d+|[Cc]\d+|[A-Za-z_][A-Za-z_0-9]*|\d+\.?\d*|\.\d+|[()+\-*/,]|\S")
_FORMULA_FUNCS = {"sin": math.sin, "cos": math.cos, "tan": math.tan,
                  "asin": math.asin, "acos": math.acos, "atan": math.atan,
                  "atan2": math.atan2, "sqrt": math.sqrt, "abs": abs}
_FORMULA_CONSTS = {"pi": math.pi}
_CROSS_ROW = re.compile(r"[Rr]\d+[Cc]\d+")


def _expand_row_formula(expr: str, m: int) -> str:
    """A row formula (Chao 2026-10-13: ``Total = R1 + R2``, applied to every
    column) for column m: a bare ``R<n>`` becomes ``R<n>C<m>``."""
    return re.sub(r"\b[Rr](\d+)\b", lambda x: f"R{x.group(1)}C{m}", expr)


def _formula_ok(expr: str) -> bool:
    """Whether every token of ``expr`` is one the evaluator knows."""
    for t in _FORMULA_TOKEN.findall(expr):
        if not (re.fullmatch(r"[Rr]\d+[Cc]\d+|[Cc]\d+|\d+\.?\d*|\.\d+|[()+\-*/,]", t)
                or t.lower() in _FORMULA_FUNCS or t.lower() in _FORMULA_CONSTS):
            return False
    return True


# a cell written as "value ± tolerance" ("3 +- 1", "3.1±0.1", "3 +/- 1"):
# formulas read the value, the record keeps the whole string
_TOLERANCED = re.compile(r"^\s*(-?\d+(?:\.\d+)?|-?\.\d+)\s*(?:±|\+-|\+/-)\s*\d*\.?\d+\s*$")


def _cell_num(v):
    """A cell's value as a float for formula use: numbers as they are, a
    "value ± tolerance" string as its value, anything else None."""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    m = _TOLERANCED.match(v) if isinstance(v, str) else None
    return float(m.group(1)) if m else None


def _eval_formula(expr: str, values: list, grid: list | None = None) -> float | None:
    """Hajime's cell arithmetic (#109): ``C1 + C2*(C3/C4)`` over one table
    row, ``C<n>`` = the 1-based column's value; ``R<n>C<m>`` = that column
    in row n of ``grid`` (the table's rows, the same lists). Functions
    ``sin cos tan asin acos atan atan2 sqrt abs`` and the constant ``pi``.
    A tiny recursive-descent parser — deliberately NOT a general
    evaluator. None on any problem: bad syntax, a missing or non-numeric
    referenced cell, division by zero, a domain error."""
    tokens = _FORMULA_TOKEN.findall(expr)
    pos = 0

    def peek():
        return tokens[pos] if pos < len(tokens) else None

    def cell(row: list | None, i: int) -> float:
        n = _cell_num(row[i]) if row is not None and 0 <= i < len(row) else None
        if n is None:
            raise ValueError
        return n

    def factor():
        nonlocal pos
        t = peek()
        if t is None:
            raise ValueError
        if t == "-":
            pos += 1
            return -factor()
        if t == "(":
            pos += 1
            v = exprn()
            if peek() != ")":
                raise ValueError
            pos += 1
            return v
        m = re.fullmatch(r"[Rr](\d+)[Cc](\d+)", t)
        if m:
            pos += 1
            r = int(m.group(1)) - 1
            return cell(grid[r] if grid is not None and 0 <= r < len(grid) else None, int(m.group(2)) - 1)
        if t[0] in "Cc" and t[1:].isdigit():
            pos += 1
            return cell(values, int(t[1:]) - 1)
        if t.lower() in _FORMULA_CONSTS:
            pos += 1
            return _FORMULA_CONSTS[t.lower()]
        if t.lower() in _FORMULA_FUNCS:
            fn = _FORMULA_FUNCS[t.lower()]
            pos += 1
            if peek() != "(":
                raise ValueError
            pos += 1
            args = [exprn()]
            while peek() == ",":
                pos += 1
                args.append(exprn())
            if peek() != ")":
                raise ValueError
            pos += 1
            return float(fn(*args))   # TypeError on the wrong arity
        pos += 1
        return float(t)   # ValueError on anything else

    def term():
        nonlocal pos
        v = factor()
        while peek() in ("*", "/"):
            op = tokens[pos]
            pos += 1
            rhs = factor()
            if op == "/":
                if rhs == 0:
                    raise ValueError
                v /= rhs
            else:
                v *= rhs
        return v

    def exprn():
        nonlocal pos
        v = term()
        while peek() in ("+", "-"):
            op = tokens[pos]
            pos += 1
            v = v + term() if op == "+" else v - term()
        return v

    try:
        result = exprn()
        if pos != len(tokens) or not math.isfinite(result):
            return None
        return result
    except (ValueError, TypeError, ZeroDivisionError, OverflowError, RecursionError):
        return None


# #115: named table tints → light colors, painted as-is on the cells (the
# inputs keep their own ground). Light so the row stays a wash, not a block.
_TINTS = {"yellow": "#fff2cc", "green": "#d9ead3", "blue": "#cfe2f3",
          "red": "#f4cccc", "gray": "#efefef", "grey": "#efefef"}


def _tint(v) -> str:
    """A #115 tint — named palette or #rrggbb (XSS-safe before a style
    attribute); anything else is ''."""
    c = str(v or "").strip().lower()
    c = _TINTS.get(c, c)
    return c if re.fullmatch(r"#[0-9a-f]{6}", c) else ""


# #160: a Plots page URL — ``…/plot/<TYPE>/[?…]#<state>``; the state stays
# percent-encoded as the page wrote it
_PLOT_URL = re.compile(r"/plot/([A-Za-z]\d{11})/[^#\s]*(?:#(\S*))?$")


PLAN_KEY = "preassigned"   # #185: the specs key ``expect: true`` stands for


def _norm_field(f: dict) -> dict | None:
    """One field off the schema, or None to drop it (unknown type, blank
    label, or a widget missing what defines it)."""
    t = str(f.get("type") or "").strip().lower()
    label = str(f.get("label") or "").strip()
    if t == "static":
        # image_id = a reference image uploaded onto the TYPE's images (#97
        # review — the iPad scenes' P1–P10 measurement diagrams), served
        # through the bearer image proxy; image = an external URL.
        # checklist = a jump link to another checklist (#118): name only →
        # this item's checklist of that name; with a part_type_id → that
        # type's PID chooser (a malformed type id falls back to name-only).
        ctid = str(f.get("part_type_id") or "").strip().upper()
        out = {"type": t, "label": label,
               "image": str(f.get("image") or "").strip(),
               "image_id": str(f.get("image_id") or "").strip(),
               "url": str(f.get("url") or "").strip(),
               "note": str(f.get("note") or "").strip(),
               "checklist": str(f.get("checklist") or "").strip(),
               "checklist_type": ctid if re.fullmatch(r"[A-Z]\d{11}", ctid) else ""}
        for k in ("col", "span", "newline", "align"):   # #120/#123: grid placement hints
            if f.get(k) is not None:
                out[k] = f[k]
        # #122: thumb:false → no inline figure; the label is the link that
        # opens it (a column of drawing numbers instead of thumbnails)
        if f.get("thumb") in (False, "false") and (out["image"] or out["image_id"]):
            out["thumb"] = False
        return out if (out["image"] or out["image_id"] or out["url"]
                       or out["note"] or out["checklist"]) else None
    if t == "assembly":
        # Hajime 2026-09-20: the item's positions and their occupants, live
        # (the imagemap's contents table without a drawing) with a link to
        # the Link items page; the submit stores the list as the value.
        # Chao 2026-09-21: ``into`` = one of the item's positions — the list
        # is then the sub-assembly sitting there (a PDS module's supercell).
        out = {"type": t, "label": label}
        if str(f.get("into") or "").strip():
            out["into"] = str(f["into"]).strip()
        for k in ("col", "span", "newline", "align"):   # grid placement hints (Anselmo 2026-09-22: col 3 span 2 was ignored)
            if f.get(k) is not None:
                out[k] = f[k]
        return out
    if t == "plot":
        # #160 (Anselmo): a Plots page view of the sub-components entered in
        # this form — ``plot`` is a Plots page URL (its type + ``#`` state),
        # the fill page collects PIDs / serial numbers of that type from the
        # form (``sections`` / ``fields`` narrow where from; ``sn`` a regex a
        # value must match in full to count as a serial) and embeds the page.
        # Display only, nothing submitted. A URL without a type is dropped.
        # ``reference: true`` (Hajime): the page as pasted — its own PID
        # range, a distribution to compare with — nothing collected.
        url = str(f.get("plot") or "").strip()
        m = _PLOT_URL.search(url)
        if not m:
            return None
        def names(v):       # a list, or a comma-separated string
            if isinstance(v, str):
                v = v.split(",")
            return [str(x).strip() for x in v if str(x).strip()] if isinstance(v, list) else []
        out = {"type": t, "label": label, "plot": url,
               "plot_type": m.group(1).upper(), "plot_hash": m.group(2) or "",
               "sections": names(f.get("sections") or []),
               # field labels to read from (Anselmo: one of three tables in a
               # section) — within the sections when both are set
               "fields": names(f.get("fields") or [])}
        if f.get("reference") in (True, "true"):
            out["reference"] = True
        sn = str(f.get("sn") or "").strip()
        if sn:
            try:
                re.compile(sn)
                out["sn"] = sn
            except re.error:
                pass
        for k in ("col", "span", "newline", "align"):
            if f.get(k) is not None:
                out[k] = f[k]
        return out
    if t == "sum":
        # #176 (Hajime, CPA batch ledger): the total of ``sum`` — a to_spec
        # number field's label — over every item of the type, read live
        # from the type's specifications sweep when the form opens; display
        # only. ``status``: count only items in one of these statuses.
        # ``sum`` names the field to add up (``key`` is every field's form name)
        total_of = str(f.get("sum") or "").strip()
        if not total_of or not label:
            return None
        out = {"type": t, "label": label, "sum": total_of}
        st = f.get("status")
        if isinstance(st, str):
            st = st.split(",")
        st = [str(x).strip() for x in st if str(x).strip()] if isinstance(st, list) else []
        if st:
            out["status"] = st
        for k in ("col", "span", "newline", "align"):
            if f.get(k) is not None:
                out[k] = f[k]
        return out
    if t not in FIELD_TYPES or not label:
        return None
    out = {"type": t, "label": label, "units": str(f.get("units") or "").strip(),
           "to_spec": bool(f.get("to_spec")) and t in SPEC_CAPABLE}
    # #196 (Chao): a sentence on what the field is for, shown under it —
    # the label stays a short name
    if str(f.get("description") or "").strip():
        out["description"] = str(f["description"]).strip()
    # #176 (Chao): ``spec`` = the key the value is stored under in the item's
    # specifications when it differs from the label — a descriptive label
    # ("Number of items received") with a short key ("Received") for a sum field
    if out["to_spec"] and str(f.get("spec") or "").strip():
        out["spec"] = str(f["spec"]).strip()
    if t == "position":
        # #248: the item's Detector Position — a name of the detector's
        # catalogue, free and of a family taking the item's type (the view
        # checks it); always → Specs, under the key the positions pages read
        out["to_spec"], out["spec"] = True, POSITION_KEY
    # #120: grid placement hints — only consumed in a section that declares
    # ``grid``; popped (or dropped) by normalize either way.
    for k in ("col", "span", "newline", "align"):   # align: #123
        if f.get(k) is not None:
            out[k] = f[k]
    if t == "link":
        # subcomponent link (#96): the scanned child PID is linked into the
        # named functional position — or the first free one matching the
        # child's type when no position is pinned (the scan page's rule).
        out["position"] = str(f.get("position") or "").strip()
    if t == "table" and f.get("link"):
        # #153 (Anselmo): a linking table — every plain cell is a PID (or a
        # serial resolved to one, #149) and the button below the table, or
        # the submit, links them as sub-components: into this item, or with
        # ``into`` = one of the item's positions, into the sub-assembly
        # sitting there (the PDS module's supercell holding 8 SiPM boards)
        out["link"] = True
        out["into"] = str(f.get("into") or "").strip()
    if t in ("qr", "link", "imagemap") or (t == "table" and f.get("link")):
        # #112 (Hajime): the box may require a Type ID — a scan of any other
        # type won't fill it (checked in the scan modal, painted on typed
        # input, and dropped here at parse). Malformed ids are ignored.
        # On an imagemap (#113) the guard applies to every slot; on a
        # linking table (#153) to every plain cell.
        # Several, comma-separated, take any of them (#210: a position may
        # accept several types; Hajime 2026-11-05) — kept comma-joined.
        if tids := _type_ids(f.get("type_id")):
            out["type_id"] = tids
            # #149: ``sn`` — a regex a value must match in full to be looked
            # up as the serial number of an item of that type (and swapped
            # for its PID); anything else is a plain type mismatch. Nothing
            # is resolved without it. Meaningless without a type; a pattern
            # that doesn't compile is dropped.
            sn = str(f.get("sn") or "").strip()
            if sn:
                try:
                    re.compile(sn)
                    out["sn"] = sn
                except re.error:
                    pass
    if t == "imagemap":
        # #113 (Top CRP): a background drawing with tappable slots — tap a
        # slot to scan the board mounted there. Slots are percent coordinates
        # on the image; values store ``{slot label: PID}``. The image is a
        # reference picture on the TYPE's HWDB images (as ``static``'s
        # image_id); slots outside the image or unnamed are dropped. A slot
        # may carry its own ``type_id`` (Hajime 2026-09-25: the CRU's 12
        # adapter boards are 7 types) — it overrides the map's for that slot.
        out["image_id"] = str(f.get("image_id") or "").strip()
        slots, seen = [], set()
        for s in f.get("slots") or []:
            if not isinstance(s, dict):
                continue
            lab = str(s.get("label") or "").strip()
            x, y = _num(s.get("x")), _num(s.get("y"))
            if not lab or lab in seen or x is None or y is None \
                    or not (0 <= x <= 100 and 0 <= y <= 100):
                continue
            seen.add(lab)
            slot = {"label": lab, "x": round(x, 2), "y": round(y, 2)}
            if stid := _type_ids(s.get("type_id")):   # several too (Hajime 2026-11-05)
                slot["type_id"] = stid
            slots.append(slot)
        out["slots"] = slots
        if not out["image_id"] or not slots:
            return None
        # Hajime 2026-11-05: the type ids beside the slot labels crowd the
        # PID boxes — ``slot_types: off`` hides them (the guard still holds)
        if str(f.get("slot_types") or "").strip().lower() == "off":
            out["slot_types"] = "off"
        if f.get("link"):        # #133: scanned boards become subcomponents
            out["link"] = True
            # Hajime 2026-09-25: the linked-positions list beside the map
            # takes room on a tablet — "open" (default), "collapsed", "off";
            # "below" (Hajime 2026-11-05) puts it under the slots instead
            linked = str(f.get("linked") or "").strip().lower()
            out["linked"] = linked if linked in ("collapsed", "off", "below") else "open"
    if out.get("link") and t in ("table", "imagemap"):
        # #185 (Anselmo): ``expect`` names a key in the link target's
        # specifications DATA holding the pre-assigned items ``{position:
        # PID}`` — the view stamps it as ``planned``; a scan must then match
        # the plan, and "Save plan" writes the cells there instead of linking.
        expect = PLAN_KEY if f.get("expect") is True else str(f.get("expect") or "").strip()
        if expect and "." not in expect:
            out["expect"] = expect
    if t in ("number", "table"):
        out.update(_tol_range(f))
    if t == "table":
        # #109 (Hajime): a column may be {"label": …, "formula": "C1 + C2*(C3/C4)"}
        # — computed from the row's other cells, C<n> = 1-based column index —
        # and may carry its OWN tolerance (nominal/tol or min/max), overriding
        # the table-wide one (a computed Total has a different range).
        cols, formulas, texts, col_tol, checks, col_color = [], {}, {}, {}, [], {}
        sums, sum_status = {}, {}
        counts, count_status = {}, {}   # #186 round 2: label → column holding a type ID
        count_keys = {}   # #190: label → column naming the batch-size specification key
        count_has = {}    # Anselmo 2026-10-21: label → column naming a key the counted items must hold
        lookups, lookup_paths = {}, {}   # #195: label → column holding the PID, and the key read off it
        months = []   # #199: month columns (a date picker, stored YYYY-MM)
        dates = []    # Chao 2026-10-08: date columns (a day picker, stored YYYY-MM-DD)
        for c in f.get("columns") or []:
            if isinstance(c, dict):
                label = str(c.get("label") or "").strip()
                # #199: ``month: true`` — a month picker (PRR date, Completed
                # by, Needed by); the value is a plain "YYYY-MM" string, so
                # no formula, range or text applies to it. ``date: true`` is
                # the same with a day (YYYY-MM-DD).
                if label and c.get("month") is True:
                    months.append(label)
                    cols.append(label)
                    continue
                if label and c.get("date") is True:
                    dates.append(label)
                    cols.append(label)
                    continue
                # Anselmo 2026-09-28 ("the received column should be filled
                # by the HWDB"): ``count`` = a column (C<n> or its label)
                # holding a component type ID — the cell shows how many items
                # that type has in the mirror, ``status`` narrowing them.
                # Display only, like ``sum``; text beats it.
                # #190 (Anselmo 2026-09-29, PDS factory): ``count`` may be
                # "C1 * C2" — the type in C1, each item weighted by the number
                # in its specifications under the key named in THIS row's C2
                # (a batch registered as one item counts its pieces); a row
                # with a blank key counts items as before.
                # Anselmo 2026-10-21 (PDS stock, the modules that used a part):
                # ``count(Z10400100001 has C9)`` — the type's items whose
                # latest specifications hold a value under the key named in
                # THIS row's C9 (the assembly checklist's batch cell of that
                # part, written → Specs), so a stock row knows how many
                # modules consumed it
                cn = str(c.get("count") or "").strip()
                ck = ch = ""
                if "*" in cn:
                    cn, ck = (x.strip() for x in cn.split("*", 1))
                elif re.search(r"\s+has\s+", cn):
                    cn, ch = (x.strip() for x in re.split(r"\s+has\s+", cn, maxsplit=1))
                if label and cn and not str(c.get("text") or "").strip() and c.get("check") is not True:
                    counts[label] = cn
                    if ck:
                        count_keys[label] = ck
                    if ch:
                        count_has[label] = ch
                    st = c.get("status")
                    if isinstance(st, str):
                        st = st.split("|")
                    st = [str(x).strip() for x in st if str(x).strip()] if isinstance(st, list) else []
                    if st:
                        count_status[label] = st
                    cols.append(label)
                    continue
                # #195 (Hajime, CPA): ``lookup`` = a column (C<n> or its
                # label) holding a PID in THIS row, ``path`` a key on that
                # item — the cell shows the stored value, read live when the
                # PID is typed or scanned (the #132 lookup). Display only
                # but submitted, like a text. Text beats it.
                lk = str(c.get("lookup") or "").strip()
                lp = str(c.get("path") or "").strip().strip(".")
                if label and lk and lp and not str(c.get("text") or "").strip() and c.get("check") is not True:
                    lookups[label] = lk
                    lookup_paths[label] = lp
                    cols.append(label)
                    continue
                # #186 (Anselmo / Dave Warner, PDS inventory): ``sum`` = a
                # column (C<n> or its label) whose value in THIS row is added
                # up over every item of the type — a receiving batch per
                # item, the table → Specs — read live when the form opens,
                # display only; ``status`` narrows the items counted. Text
                # beats it; it beats a formula.
                sm = str(c.get("sum") or "").strip()
                if label and sm and not str(c.get("text") or "").strip() and c.get("check") is not True:
                    sums[label] = sm
                    st = c.get("status")
                    if isinstance(st, str):
                        st = st.split("|")
                    st = [str(x).strip() for x in st if str(x).strip()] if isinstance(st, list) else []
                    if st:
                        sum_status[label] = st
                    cols.append(label)
                    continue
                # #139: a column tint (the "fill this in" column of a parts
                # list) — its cells, header excluded, beating a row tint
                if label and _tint(c.get("color")):
                    col_color[label] = _tint(c.get("color"))
                # #116: a pass/fail column — a compact tri-state per cell;
                # no text, formula or range applies to it
                if label and c.get("check") is True:
                    checks.append(label)
                    cols.append(label)
                    continue
                fx = str(c.get("formula") or "").strip()
                # #114 (HVS): "text" makes a constant cell (the Expected
                # column) — fixed display, not editable, referenceable by
                # formulas when it's a plain number. Text beats formula.
                tx = str(c.get("text") or "").strip()
                if label and tx:
                    texts[label] = tx
                elif label and fx and _formula_ok(fx):
                    formulas[label] = fx
                tr = _tol_range(c)
                if label and (tr["min"] is not None or tr["max"] is not None):
                    col_tol[label] = tr
            else:
                label = str(c).strip()
            if label:
                cols.append(label)
        out["columns"] = cols
        for refs, statuses, key, skey in ((sums, sum_status, "sums", "sum_status"),
                                          (counts, count_status, "counts", "count_status"),
                                          (lookups, lookup_paths, "lookups", "lookup_paths")):
            # a C<n> reference becomes the column's label; one that points
            # nowhere (or at itself) drops the column back to an input.
            # Anselmo 2026-10-21 (PDS stock, pieces used by the modules
            # built): a count may name a Type ID outright —
            # ``count(Z10400100001 in Passed All)`` — the same for every row
            for label, ref in list(refs.items()):
                if refs is counts and PTID_LITERAL_RX.fullmatch(ref):
                    refs[label] = ref.upper()
                    continue
                m = re.fullmatch(r"[Cc](\d+)", ref)
                target = cols[int(m.group(1)) - 1] if m and 0 < int(m.group(1)) <= len(cols) else ref
                if target in cols and target != label:
                    refs[label] = target
                else:
                    refs.pop(label)
                    statuses.pop(label, None)
            if refs:
                out[key] = refs
            if statuses and refs:
                out[skey] = {k: v for k, v in statuses.items() if k in refs}
        # #190: the key column of a weighted count resolves the same way; it
        # must be a third column (not the count, not the Type ID)
        for label, ref in list(count_keys.items()):
            m = re.fullmatch(r"[Cc](\d+)", ref)
            target = cols[int(m.group(1)) - 1] if m and 0 < int(m.group(1)) <= len(cols) else ref
            if label in counts and target in cols and target not in (label, counts[label]):
                count_keys[label] = target
            else:
                count_keys.pop(label)
        if count_keys:
            out["count_keys"] = count_keys
        for label, ref in list(count_has.items()):   # the key column of a presence count: same rule
            m = re.fullmatch(r"[Cc](\d+)", ref)
            target = cols[int(m.group(1)) - 1] if m and 0 < int(m.group(1)) <= len(cols) else ref
            if label in counts and target in cols and target not in (label, counts[label]):
                count_has[label] = target
            else:
                count_has.pop(label)
        if count_has:
            out["count_has"] = count_has
        # #115 (HVS): a table-wide background tint keyed to the reference
        # drawing (one iPad row = one Dashboard table). Named colors map to
        # light hexes; anything else must be #rrggbb or it's dropped.
        if _tint(f.get("color")):
            out["color"] = _tint(f.get("color"))
        # #139: cell borders like a real table — the default; a schema
        # opts out with "grid": false
        if f.get("grid") is not False:
            out["grid"] = True
        if texts:
            out["texts"] = texts
        if formulas:
            out["formulas"] = formulas
        if col_tol:
            out["col_tol"] = col_tol
        if checks:
            out["checks"] = checks
        if col_color:
            out["col_color"] = col_color
        if months:
            out["months"] = months
        if dates:
            out["dates"] = dates
        # #119: named rows sharing the columns; each may carry its own
        # constants (an Expected column differs per row) and tint, which
        # override the table-wide ones. No rows = the single implicit row,
        # stored and rendered exactly as before.
        rows, seen = [], set()
        for rw in f.get("rows") or []:
            rw = rw if isinstance(rw, dict) else {"label": rw}
            lab = str(rw.get("label") or "").strip()
            if not lab or lab in seen:
                continue
            seen.add(lab)
            row = {"label": lab}
            rtx = rw.get("texts") if isinstance(rw.get("texts"), dict) else {}
            rtx = {str(k).strip(): str(v).strip() for k, v in rtx.items()
                   if str(k).strip() in cols and str(k).strip() not in checks
                   and str(v).strip()}
            if rtx:
                row["texts"] = rtx
            # Hajime 2026-10-13: a row's own formula on a column (a Total
            # row summing the rows above with R<n>C<m>) — beats the column's
            # formula; the row's text beats both. Only on input columns.
            taken = set(rtx) | set(checks) | set(texts) | set(sums) | set(counts) \
                | set(lookups) | set(months) | set(dates)
            rfx = rw.get("formulas") if isinstance(rw.get("formulas"), dict) else {}
            rfx = {str(k).strip(): str(v).strip() for k, v in rfx.items()
                   if str(k).strip() in cols and str(k).strip() not in taken
                   and str(v).strip() and _formula_ok(str(v).strip())}
            if rfx:
                row["formulas"] = rfx
            # Chao 2026-10-13: the row's formula for every column at once —
            # ``R3 = R1 + R2``, ``R<n>`` = row n's cell in the same column.
            # Applied to each column that isn't fixed-kind, a row text or a
            # per-cell row formula beating it (_row_formulas).
            rf = str(rw.get("formula") or "").strip()
            if rf and _formula_ok(_expand_row_formula(rf, 1)):
                row["formula"] = rf
            # per-row accepted range on a column (Hajime: ±0.1 on one row,
            # ±0.01 on the others) — beats the column's own and the table's
            rr = rw.get("ranges") if isinstance(rw.get("ranges"), dict) else {}
            rr = {str(k).strip(): _tol_range(v) for k, v in rr.items()
                  if isinstance(v, dict) and str(k).strip() in cols
                  and str(k).strip() not in checks}
            rr = {k: tr for k, tr in rr.items()
                  if tr["min"] is not None or tr["max"] is not None}
            if rr:
                row["ranges"] = rr
            if _tint(rw.get("color")):
                row["color"] = _tint(rw.get("color"))
            rows.append(row)
        if rows:
            out["rows"] = rows
        if not out["columns"]:
            return None
    if t == "text":
        # #188 (Anselmo/Hajime): ``pattern`` — a regex a value must match in
        # full (the browser checks typed input) and the rule the phone's
        # text reader keeps camera reads by. One that doesn't compile is dropped.
        pat = str(f.get("pattern") or "").strip()
        if pat:
            try:
                re.compile(pat)
                out["pattern"] = pat
            except re.error:
                pass
        # #195 (Hajime, CPA): ``from`` names a qr/link field of the form and
        # ``path`` a key on the item scanned there — the box is read-only
        # and shows that value (the #132 lookup: a bare key reads the Item
        # Specifications, ``serial_number`` the standard field), submitted
        # like any text. Resolved to the field's key by _resolve_lookups.
        src = str(f.get("from") or "").strip()
        path = str(f.get("path") or "").strip().strip(".")
        if src and path:
            out["from"], out["path"] = src, path
            if str(f.get("from_section") or "").strip():   # #196: which section's field, when the label repeats
                out["from_section"] = str(f["from_section"]).strip()
    if t == "select":
        out["options"] = [str(o).strip() for o in f.get("options") or []
                          if str(o).strip()]
        if not out["options"]:
            return None
        # #216 (Hajime): the sections this select shows are variants of one
        # another — a submission records the chosen option's alone, the
        # hidden ones' values (prefilled from the last submission, or typed
        # before switching) are dropped at submit
        if f.get("exclusive"):
            out["exclusive"] = True
    if t == "steps":
        # #106: leading spaces indent a step under the previous one (2 spaces
        # per level, editor convention); the stored value key is the stripped
        # text either way, so indenting later never orphans old submissions.
        out["steps"] = [str(s).rstrip() for s in f.get("steps") or []
                        if str(s).strip()]
        if not out["steps"]:
            return None
        if f.get("require_all"):          # #131: every step before Submit
            out["require_all"] = True
    return out


def hidden_sections(schema: dict, post) -> dict[int, bool]:
    """The sections an unmet ``when`` rule hides for this submission, as the
    browser hid them: section index → whether the rule's select is
    ``exclusive`` (#216). A sub-section hides with its parent and inherits
    its flag."""
    hidden: dict[int, bool] = {}
    for si, sec in enumerate(schema["sections"]):
        w = sec.get("when")
        if w and (post.get(f"w{si}" if w.get("path") else w["key"]) or "") != w["equals"]:
            hidden[si] = bool(w.get("exclusive")) or hidden.get(sec.get("parent"), False)
        elif sec.get("parent") in hidden:
            hidden[si] = hidden[sec["parent"]]
    return hidden


def exclusive_hidden(schema: dict, post) -> set[str]:
    """#216: titles of the sections whose values this submission must NOT
    record — hidden by an ``exclusive`` select's rule (a variant the user
    didn't pick, prefilled from the last submission or typed before
    switching)."""
    return {schema["sections"][si]["title"]
            for si, excl in hidden_sections(schema, post).items() if excl}


def unchecked_required(schema: dict, post) -> list[str]:
    """#131: labels of ``require_all`` steps fields with a step still
    unchecked — the server-side twin of the checkboxes' ``required``.
    Sections hidden by an unmet ``when`` rule don't count, exactly as the
    browser skips their controls."""
    out, hidden = [], hidden_sections(schema, post)
    for si, sec in enumerate(schema["sections"]):
        if si in hidden:
            continue
        for f in (leaf for top in sec["fields"] for leaf in _row_leaves(top)):
            if f["type"] == "steps" and f.get("require_all") and not all(
                    post.get(f"{f['key']}-s{i}") for i in range(len(f["steps"]))):
                out.append(f["label"])
    return out


# #103: HWDB's standard item fields a checklist can carry (Hajime's "default
# fields" — the iPad app's fixed header). On by default; a schema lists the
# subset it wants in ``item_fields`` (``[]`` = none).
ITEM_FIELDS = ["manufacturer", "status", "is_installed", "qaqc_uploaded",
               "certified_qaqc", "location", "serial_number", "item_comments",
               "test_comments"]
ITEM_FIELD_LABELS = {
    "manufacturer": "Manufacturer", "status": "Component status",
    "is_installed": "Is installed", "qaqc_uploaded": "QA/QC uploaded",
    "certified_qaqc": "Certified QA/QC", "location": "Location",
    "serial_number": "Serial number", "item_comments": "Item comments",
    "test_comments": "Test comments",
}
# HWDB has no status-vocabulary endpoint (probed 2026-08-26) — the
# Dashboard's list, shared with the exec summary.
STATUS_OPTIONS = [
    {"value": 0, "label": "Unknown"},
    {"value": 100, "label": "In Fabrication"},
    {"value": 110, "label": "Waiting on QA/QC Tests"},
    {"value": 120, "label": "QA/QC Tests - Passed All"},
    {"value": 130, "label": "QA/QC Tests - Non-conforming"},
    {"value": 140, "label": "QA/QC Tests - Use As Is"},
    {"value": 150, "label": "In Rework"},
    {"value": 160, "label": "In Repair"},
    {"value": 170, "label": "Permanently Unavailable"},
    {"value": 180, "label": "Broken or Needs Repair"},
]
_ITEM_FLAGS = ("is_installed", "qaqc_uploaded", "certified_qaqc")


_ALIGNS = {"top": "start", "middle": "center"}   # #123; bottom = the grid default


def _grid_place(leaves: list, n: int) -> list:
    """#120: deterministic cursor placement on an ``n``-column grid. Each
    leaf's optional ``col`` (start column), ``span`` (columns occupied, or
    "full") and ``newline`` are consumed into ``g = {r, c, s}`` (a leaf or a
    stacked ``column`` group alike, #125) — explicit
    coordinates, so gaps are expressible and overlaps impossible. A ``col``
    already passed on the current line wraps to the next line; a span that
    doesn't fit in the remainder wraps too. ``align`` (#123: top/middle,
    default bottom) rides along as ``g["a"]`` = the CSS align-self value."""
    r, c = 1, 1
    for f in leaves:
        span, col, nl = f.pop("span", None), f.pop("col", None), f.pop("newline", None)
        a = _ALIGNS.get(str(f.pop("align", "") or "").lower())
        s = n if span == "full" else max(1, min(int(_num(span) or 1), n))
        if nl and c > 1:
            r, c = r + 1, 1
        tgt = _num(col)
        if tgt is not None:
            tgt = max(1, min(int(tgt), n - s + 1))
            if tgt < c:
                r += 1
            c = tgt
        elif c + s - 1 > n:
            r, c = r + 1, 1
        f["g"] = {"r": r, "c": c, "s": s}
        if a:
            f["g"]["a"] = a
        c += s
        if c > n:
            r, c = r + 1, 1
    return leaves


_HTTP_URL = re.compile(r"https?://\S+$", re.I)
_VIEWER_URL = re.compile(r"/shipment-image/[^/?#]+/?(?:[?#]|$)")   # the Explorer's image proxy: a download unless opened in the viewer


def clean_table(raw) -> dict | None:
    """#231 (Hajime 2026-11-20, 2026-11-25): the columns a consortium adds to
    its Resources table, in the form they are stored —
    ``{"columns": [names], "cells": {type id: [links per column]},
    "hidden": {type id: [checklist names]}}``, a link ``{"label", "url"}``.
    The rows are not kept: they are the component list's, read when the
    table is shown, so the table follows the list. A link is http(s) only,
    as a Markdown link is; a type with no link is left out. ``hidden``:
    the type's checklists and procedures left out of the page's own two
    columns. None when ``raw`` is no table."""
    if not isinstance(raw, dict) or not isinstance(raw.get("columns"), list):
        return None
    cols = [str(c or "").strip() for c in raw["columns"]]
    tid_ok = lambda tid: isinstance(tid, str) and re.fullmatch(r"[A-Z]\d{11}", tid)   # noqa: E731
    cells = {}
    for tid, given in (raw.get("cells") if isinstance(raw.get("cells"), dict) else {}).items():
        if not (tid_ok(tid) and isinstance(given, list)):
            continue
        row = [[{"label": str(k.get("label") or "").strip(), "url": k["url"].strip()}
                for k in (given[i] if i < len(given) and isinstance(given[i], list) else [])
                if isinstance(k, dict) and isinstance(k.get("url"), str) and _HTTP_URL.match(k["url"].strip())]
               for i in range(len(cols))]
        if any(row):
            cells[tid] = row
    hidden = {}
    for tid, given in (raw.get("hidden") if isinstance(raw.get("hidden"), dict) else {}).items():
        names = [n for n in (given if isinstance(given, list) else []) if isinstance(n, str) and n]
        if tid_ok(tid) and names:
            hidden[tid] = names
    return {"columns": cols, "cells": cells, "hidden": hidden}


def table_cells(table: dict, part_type_id: str) -> list[list[dict]]:
    """A component type's cells of a cleaned table, one list of links per
    column (empty where it has none), each link with ``viewer``: it opens
    in the page's viewer."""
    row = table["cells"].get(part_type_id) or [[] for _ in table["columns"]]
    return [[{**k, "viewer": bool(_VIEWER_URL.search(k["url"]))} for k in cell] for cell in row]


def normalize(cfg: dict, name: str) -> dict:
    """A tolerant read of the schema JSON. Unknown field types and malformed
    entries are dropped; a ``row`` groups its (non-row) children side by
    side. Every kept leaf gets a stable ``key`` used as its form-input
    name — labels stay display-only and may repeat across sections."""
    schema = {"name": str(cfg.get("name") or "").strip() or name,
              "test_type_name": str(cfg.get("test_type_name") or "").strip(),
              "instructions": str(cfg.get("instructions") or "").strip(),
              # #97: HWDB role ids allowed to submit; empty = anyone (the ES
              # signee convention).
              "roles": [r for r in (cfg.get("roles") or [])
                        if isinstance(r, int) and not isinstance(r, bool)],
              # #150: a packing/shipping procedure — linked from the box's
              # pack page and the pre-shipping checklist, which asks for a
              # confirmation that it has been completed
              "shipping": bool(cfg.get("shipping")),
              # #189 (Hajime, for the CPA group): an organizer — a checklist
              # of checklists on a consortium's virtual type, opened with no
              # item: sections of Link-to-checklist fields, selects driving
              # ``when`` rules, nothing to submit
              "organizer": bool(cfg.get("organizer")),
              # #213 round 2 (Hajime): a procedure — static notes, links and
              # drawings about the type, nothing to submit; rendered like an
              # organizer, listed under Procedures
              "procedure": bool(cfg.get("procedure")),
              # #231: an organizer's table of links over the component list, None when it has none
              "table": clean_table(cfg.get("table")),
              # Chao 2026-10-08: a retired checklist stays in HWDB (type
              # images are never deleted) but is left off item pages
              "retired": bool(cfg.get("retired")),
              # #103: absent = every standard field; a list = that subset
              "item_fields": ([f for f in cfg["item_fields"] if f in ITEM_FIELDS]
                              if isinstance(cfg.get("item_fields"), list)
                              else list(ITEM_FIELDS)),
              "sections": []}
    for si, s in enumerate(cfg.get("sections") or []):
        if not isinstance(s, dict):
            continue
        title = str(s.get("title") or "").strip()
        fields = []
        for fi, f in enumerate(s.get("fields") or []):
            if not isinstance(f, dict):
                continue
            if str(f.get("type") or "").strip().lower() == "row":
                kids = []
                for ki, k in enumerate(f.get("fields") or []):
                    if not isinstance(k, dict):
                        continue
                    # #117: a "column" inside a row stacks several fields in
                    # ONE cell (one field left, three stacked right). A
                    # single-field column is just that field.
                    if str(k.get("type") or "").strip().lower() == "column":
                        stack = []
                        for ji, kk in enumerate(k.get("fields") or []):
                            nk = _norm_field(kk) if isinstance(kk, dict) else None
                            if nk:
                                nk["key"] = f"f{si}-{fi}-{ki}-{ji}"
                                stack.append(nk)
                        if len(stack) == 1:
                            kids.append(stack[0])
                        elif stack:
                            kids.append({"type": "column", "fields": stack})
                        continue
                    nk = _norm_field(k)
                    if nk:
                        nk["key"] = f"f{si}-{fi}-{ki}"
                        kids.append(nk)
                if kids:
                    fields.append({"type": "row", "fields": kids})
            elif str(f.get("type") or "").strip().lower() == "column":
                # #125: a stack as a top-level item — one cell of a grid
                # section holding several fields (a column of drawing links
                # beside a step's text). The group carries the placement
                # hints; keys are f<si>-<fi>-<ji>.
                stack = []
                for ji, kk in enumerate(f.get("fields") or []):
                    nk = _norm_field(kk) if isinstance(kk, dict) else None
                    if nk:
                        nk["key"] = f"f{si}-{fi}-{ji}"
                        stack.append(nk)
                if len(stack) == 1:
                    fields.append(stack[0])
                elif stack:
                    grp = {"type": "column", "fields": stack}
                    for k in ("col", "span", "newline", "align"):
                        if f.get(k) is not None:
                            grp[k] = f[k]
                    fields.append(grp)
            else:
                nf = _norm_field(f)
                if nf:
                    nf["key"] = f"f{si}-{fi}"
                    fields.append(nf)
        _dedupe_labels(fields)
        if title:   # a titled section renders even before it has a field — the
                    # editor shows a new section as soon as it is named (#192)
            sec = {"title": title, "fields": fields}
            # #120: a section may declare a column grid; rows are then
            # unwrapped (they don't mix with a grid) and every item — a leaf
            # or a stacked ``column`` group (#125), which is ONE grid cell —
            # is placed by the cursor algorithm. Absent/1 = vertical flow.
            g = _num(s.get("grid"))
            if g is not None and 2 <= int(g) <= 6:   # cap 6 (#124): span gives 3:1:1:1 rows
                items = []
                for f in fields:
                    items.extend(f["fields"] if f["type"] == "row" else [f])
                for it in items:
                    if it["type"] == "column":
                        # hints on the group; tolerate them on its first leaf
                        for k in ("col", "span", "newline", "align"):
                            if it.get(k) is None and it["fields"][0].get(k) is not None:
                                it[k] = it["fields"][0][k]
                        for leaf in it["fields"]:
                            for k in ("col", "span", "newline", "align"):
                                leaf.pop(k, None)
                sec["grid"] = int(g)
                sec["fields"] = _grid_place(items, int(g))
            else:
                for f in fields:
                    for leaf in _row_leaves(f):
                        for k in ("col", "span", "newline", "align"):
                            leaf.pop(k, None)
            if s.get("collapsed") is True:
                sec["collapsed"] = True            # #98: opens folded
            if isinstance(s.get("when"), dict):
                sec["when"] = s["when"]            # resolved below
            lv = _num(s.get("level"))
            sec["level"] = max(1, min(3, int(lv))) if lv is not None else 1
            schema["sections"].append(sec)
    _resolve_when(schema)
    _resolve_lookups(schema)
    seen = False   # #248: an item has one Detector Position — a second field of the kind is a plain text
    for _t, leaf in leaf_fields(schema):
        if leaf["type"] == "position":
            if seen:
                leaf.update(type="text", to_spec=False)
                leaf.pop("spec", None)
            seen = True
    _nest(schema)
    return schema


def _dedupe_labels(fields: list) -> None:
    """#196 (Chao): the record is keyed by section title › label, so two
    fields of one section with the same label would silently keep only the
    later value — and a ``when`` / ``from`` rule naming it would bind to
    the last. A repeated label gets `` (2)``, `` (3)``… in form order, so
    every value lands and a rule can name the one it means. Static notes
    and plots show their label only, so they keep it as written."""
    seen = set()
    for f in fields:
        for leaf in _row_leaves(f):
            if leaf["type"] in ("static", "plot") or not leaf.get("label"):
                continue
            base, lab, n = leaf["label"], leaf["label"], 2
            while lab in seen:
                lab, n = f"{base} ({n})", n + 1
            if lab != base:
                leaf["label"], leaf["relabeled"] = lab, True
            seen.add(lab)


def _resolve_lookups(schema: dict) -> None:
    """#195: a text field's ``from`` names a qr/link field by label; the
    runtime reads the PID off that field's input, so store its key. A
    label that names nothing (or not a PID field) drops the pair and the
    box is an ordinary text, as a bad ``when`` shows its section."""
    pids = _by_label(schema, ("qr", "link"))
    for _, leaf in leaf_fields(schema):
        if leaf["type"] != "text" or "from" not in leaf:
            continue
        src, ssec = _pick(pids.get(leaf["from"]), str(leaf.pop("from_section", "") or "").strip())
        if src and src["key"] != leaf["key"]:
            leaf["from_key"] = src["key"]
            if ssec:
                leaf["from_section"] = ssec   # #196: the label sits in several sections — say which
        else:
            leaf.pop("from"), leaf.pop("path")


def _nest(schema: dict) -> None:
    """Sub-sections (Hajime 2026-10-01, for the organizer: CPA › CPA parts):
    a section's ``level`` (2, 3) nests it under the nearest shallower section
    before it — a level deeper than that drops to the next one down, the
    first section is always top level. ``sections`` stays FLAT (data keys,
    when rules, every reader); ``tree`` is the top level with ``subs`` on
    each, for the renderer, and ``i`` the flat index (the ``w<i>`` input)."""
    tree, stack = [], []                 # stack: the open section per level
    for i, sec in enumerate(schema["sections"]):
        lv = min(sec["level"], len(stack) + 1)
        sec["level"], sec["i"] = lv, i
        del stack[lv - 1:]
        if stack:
            sec["parent"] = stack[-1]["i"]
            stack[-1].setdefault("subs", []).append(sec)
        else:
            tree.append(sec)
        stack.append(sec)
    schema["tree"] = tree


def _resolve_when(schema: dict) -> None:
    """#98: a section's ``when: {field, equals}`` names one of the schema's
    ``select`` fields by label and one of its options; resolve it to the
    select's input key (the runtime toggles on that input's value) or drop
    it when nothing matches, so a typo shows the section rather than hiding
    it forever."""
    selects = _by_label(schema, ("select",))
    pids = _by_label(schema, ("qr", "link"))
    for sec in schema["sections"]:
        w = sec.pop("when", None)
        if not w:
            continue
        label = str(w.get("field") or "").strip()
        eq = str(w.get("equals") or "").strip()
        path = str(w.get("path") or "").strip().strip(".")
        where = str(w.get("section") or "").strip()
        if path:
            # #132: ``{field: <qr/link label>, path: "specifications.DATA.Row",
            # equals: "North"}`` — the value is read off the scanned item
            # (any type) at fill time; the page posts what it resolved
            q, qsec = _pick(pids.get(label), where)
            if q and eq:
                sec["when"] = {"field": label, "key": q["key"], "path": path, "equals": eq}
                if qsec:
                    sec["when"]["section"] = qsec
            continue
        sel, ssec = _pick(selects.get(label), where)
        if sel and eq in sel["options"]:
            sec["when"] = {"field": label, "key": sel["key"], "equals": eq}
            if ssec:
                sec["when"]["section"] = ssec
            if sel.get("exclusive"):   # #216
                sec["when"]["exclusive"] = True


def position_field(schema: dict):
    """#248: the checklist's detector position field as ``(section title,
    leaf)``, None when it has none."""
    return next(((t, f) for t, f in leaf_fields(schema) if f["type"] == "position"), None)


def _by_label(schema: dict, types: tuple) -> dict:
    """label → [(section title, leaf), …] in form order, for the leaf types given."""
    out: dict = {}
    for title, leaf in leaf_fields(schema):
        if leaf["type"] in types:
            out.setdefault(leaf["label"], []).append((title, leaf))
    return out


def _pick(cands, section: str):
    """#196: the field a rule means when its label sits in several sections
    — the one in the named ``section``, else the FIRST in form order (Chao
    2026-10-07: a field added later must not take over an existing rule).
    Returns (leaf, section title) — the title only when the label is
    ambiguous, for the page's hint."""
    if not cands:
        return None, ""
    hit = next((c for c in cands if section and c[0] == section), cands[0])
    return hit[1], (hit[0] if len(cands) > 1 else "")


def _row_leaves(f: dict) -> list[dict]:
    """Flat leaves of one top-level field — a row's cells, with any stacked
    ``column`` cells (#117) unwrapped."""
    if f["type"] == "column":          # #125: a top-level stack
        return list(f["fields"])
    if f["type"] != "row":
        return [f]
    out = []
    for k in f["fields"]:
        out.extend(k["fields"] if k.get("type") == "column" else [k])
    return out


def leaf_fields(schema: dict):
    """Yield ``(section title, field)`` for every leaf (rows flattened)."""
    for sec in schema["sections"]:
        for f in sec["fields"]:
            for leaf in _row_leaves(f):
                yield sec["title"], leaf


def _row_formulas(f: dict, rw: dict) -> dict:
    """The formulas that apply to one named row, by column: the column's,
    beaten by the row's formula on every column it can take, beaten by the
    row's per-cell formulas; a text (the table's or the row's) takes none."""
    out = dict(f.get("formulas") or {})
    if rw.get("formula"):
        fixed = set(f.get("checks") or []) | set(f.get("sums") or {}) | set(f.get("counts") or {}) \
            | set(f.get("lookups") or {}) | set(f.get("months") or []) | set(f.get("dates") or [])
        for i, c in enumerate(f["columns"]):
            if c not in fixed:
                out[c] = _expand_row_formula(rw["formula"], i + 1)
    out.update(rw.get("formulas") or {})
    tx = {**(f.get("texts") or {}), **(rw.get("texts") or {})}
    return {c: fx for c, fx in out.items() if c not in tx}


def _table_cells(f: dict, cells: dict, tx: dict, prefix: str, rr: dict | None = None,
                 rfx: dict | None = None) -> list:
    """The display cells of one table row. A row's range (#119 review) beats
    the column's own, which replaces the table-wide one wholesale; a constant
    cell (#114) always shows its fixed text, never paints, and beats a
    formula on the same column; a row's formula beats the column's."""
    ct = {**(f.get("col_tol") or {}), **(rr or {})}
    fx = {**(f.get("formulas") or {}), **(rfx or {})}
    checks = f.get("checks") or []
    cc = f.get("col_color") or {}
    sums = f.get("sums") or {}
    counts = f.get("counts") or {}
    lookups = f.get("lookups") or {}
    out = []
    for i, c in enumerate(f["columns"]):
        v = cells.get(c)
        if c in lookups:   # #195: a value read off the PID in this row's column — filled by the page
            out.append({"column": c, "name": f"{prefix}-c{i}", "lookup": lookups[c],
                        "lookup_ci": f["columns"].index(lookups[c]),
                        "lookup_path": (f.get("lookup_paths") or {}).get(c, ""),
                        "value": _fmt("" if isinstance(v, dict) else v),
                        "formula": "", "text": "", "min": None, "max": None, "range": "",
                        "color": cc.get(c, "")})
            continue
        if c in counts:   # #186: how many items the row's type has — filled by the page
            literal = bool(PTID_LITERAL_RX.fullmatch(counts[c]))   # a Type ID named outright, not a column
            out.append({"column": c, "name": f"{prefix}-c{i}", "count": counts[c],
                        "count_type": counts[c] if literal else "",
                        "count_ci": None if literal else f["columns"].index(counts[c]),   # the row's cell holding the Type ID
                        "count_key": (f.get("count_keys") or {}).get(c, ""),   # #190: the row's cell naming the batch-size key
                        "count_kci": f["columns"].index((f.get("count_keys") or {})[c]) if c in (f.get("count_keys") or {}) else None,
                        "count_has": (f.get("count_has") or {}).get(c, ""),   # the row's cell naming the key the items must hold
                        "count_hci": f["columns"].index((f.get("count_has") or {})[c]) if c in (f.get("count_has") or {}) else None,
                        "count_status": (f.get("count_status") or {}).get(c, []),
                        "value": "", "formula": "", "text": "", "min": None, "max": None, "range": "",
                        "color": cc.get(c, "")})
            continue
        if c in sums:   # #186: a total over the type's items — filled by the page
            out.append({"column": c, "name": f"{prefix}-c{i}", "sum": sums[c],
                        "sum_status": (f.get("sum_status") or {}).get(c, []),
                        "value": "", "formula": "", "text": "", "min": None, "max": None, "range": "",
                        "color": cc.get(c, "")})
            continue
        if c in (f.get("months") or []) or c in (f.get("dates") or []):   # #199: a month / day picker
            out.append({"column": c, "name": f"{prefix}-c{i}",
                        **({"month": True} if c in (f.get("months") or []) else {"date": True}),
                        "value": _fmt("" if isinstance(v, dict) else v),
                        "formula": "", "text": "", "min": None, "max": None, "range": "",
                        "color": cc.get(c, "")})
            continue
        if c in checks:   # #116: tri-state cell
            out.append({"column": c, "name": f"{prefix}-c{i}", "check": True,
                        "value": _tri(v),
                        "formula": "", "text": "", "min": None, "max": None, "range": "",
                        "color": cc.get(c, "")})
            continue
        tr = {} if c in tx else (ct[c] if c in ct else f)
        out.append({"column": c, "name": f"{prefix}-c{i}", "color": cc.get(c, ""),
                    "value": tx[c] if c in tx else _fmt("" if isinstance(v, dict) else v),
                    # Chao 2026-10-08: a multi-line comment keeps its lines in a textarea (an input can't)
                    **({"multiline": True} if c not in tx and isinstance(v, str) and "\n" in v else {}),
                    "formula": "" if c in tx else fx.get(c, ""),
                    "text": tx.get(c, ""),
                    "min": tr.get("min"), "max": tr.get("max"), "nominal": tr.get("nominal"),
                    "min_open": tr.get("min_open", False), "max_open": tr.get("max_open", False),
                    "range": ct[c]["range"] if c in ct and c not in tx else ""})
        # Chao 2026-09-28: a fixed Type ID a count column reads links to the type's page
        if c in counts.values() and re.fullmatch(r"[A-Za-z]\d{11}", tx.get(c, "").strip()):
            out[-1]["type_link"] = True
    return out


_PASS = {"pass", "passed", "true"}
_FAIL = {"fail", "failed", "false"}


def _tri(v) -> str:
    """A stored checker value as the tri-state's ``pass`` / ``fail`` / ``""``.
    The Explorer writes JSON booleans; the iPad app and hand-rolled upload
    scripts wrote words (#183: ``Passed``, ``Failed``, any case). Anything
    else — blank, the iPad's ``Tap here`` placeholder — is not inspected."""
    if v is True:
        return "pass"
    if v is False:
        return "fail"
    w = v.strip().lower() if isinstance(v, str) else ""
    return "pass" if w in _PASS else ("fail" if w in _FAIL else "")


def _dt(v) -> str:
    """A stored datetime as the ``YYYY-MM-DDTHH:MM`` a datetime-local input
    accepts: the Explorer's own form, the Dashboard's space form, and the
    iPad app's all-dashes ``2024-02-14-14-16`` (#183). Anything else passes
    through (the input then shows blank, as before)."""
    s = _fmt(v).strip()
    m = re.fullmatch(r"(\d{4}-\d{2}-\d{2})[-T ](\d{2})[-:](\d{2})", s)
    return f"{m[1]}T{m[2]}:{m[3]}" if m else s


def _fmt(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float):
        return f"{v:g}"
    return str(v)


def bind(schema: dict, test_data: dict | None) -> dict:
    """A deep copy of the schema with each leaf's display value filled from
    a previous submission's ``DATA`` (the iPad's "revive" — blank when the
    item has none). Tables get ``cells`` and steps get ``items`` rows so the
    template never has to zip lists."""
    import copy
    bound = copy.deepcopy(schema)
    data = (test_data or {}).get("DATA")
    data = data if isinstance(data, dict) else {}
    for sec in bound["sections"]:
        sdata = data.get(sec["title"])
        # #183: a record another tool wrote (the iPad app) is flat,
        # {label: value} with no sections — a missing section falls back
        # to the top level.
        sdata = sdata if isinstance(sdata, dict) else data
        for f in sec["fields"]:
            for leaf in _row_leaves(f):
                _bind_leaf(leaf, sdata.get(leaf["label"]))
    return bound


def _bind_leaf(f: dict, v) -> None:
    t = f["type"]
    if t == "check":
        f["value"] = _tri(v)
    elif t == "table":
        vals = v if isinstance(v, dict) else {}
        tx = f.get("texts") or {}
        f["cells"] = _table_cells(f, vals, tx, f["key"])
        if f.get("rows"):
            # #119: one cell row per named row, keyed f<..>-r<i>-c<j>; the
            # header still comes from f["cells"]. A row's texts/tint
            # override the table's. A legacy flat record under a table
            # that gained rows (or vice versa) simply pre-fills nothing.
            f["trows"] = []
            for i, rw in enumerate(f["rows"]):
                rv = vals.get(rw["label"])
                f["trows"].append({
                    "label": rw["label"],
                    "color": rw.get("color") or f.get("color", ""),
                    "cells": _table_cells(f, rv if isinstance(rv, dict) else {},
                                          {**tx, **rw.get("texts", {})},
                                          f"{f['key']}-r{i}", rw.get("ranges"), _row_formulas(f, rw))})
    elif t == "steps":
        done = v if isinstance(v, dict) else {}
        f["items"] = [{"label": s.strip(), "name": f"{f['key']}-s{i}",
                       "level": min((len(s) - len(s.lstrip(" "))) // 2, 4),
                       "done": bool(done.get(s.strip()))}
                      for i, s in enumerate(f["steps"])]
    elif t == "imagemap":
        vals = v if isinstance(v, dict) else {}
        f["items"] = [{"label": s["label"], "x": s["x"], "y": s["y"],
                       "name": f"{f['key']}-m{i}",
                       "type_id": s.get("type_id") or f.get("type_id"),
                       "types": (s.get("type_id") or "").replace(",", ", "),   # the slot's own, shown wrappable
                       "value": _fmt(vals.get(s["label"]))}
                      for i, s in enumerate(f["slots"])]
    elif t == "photo":
        f["existing"] = v if isinstance(v, dict) and v.get("image_id") else None
    elif t == "datetime":
        f["value"] = _dt(v)
    elif t not in ("static", "plot", "assembly", "sum"):   # number, text, textarea, select, qr
        f["value"] = _fmt(v)


def _num_or_str(raw: str):
    n = _num(raw)
    return n if n is not None else raw


def _parse_table_row(f: dict, post, prefix: str, texts: dict, resolve=None):
    """One table row's posted cells as ``({column: value}, typed)`` — the
    constants and what was typed, formulas not yet computed (that takes the
    whole table, ``_compute_formulas``). ``typed`` is False when nothing was
    (constants alone, and what they'd compute, aren't a submission). On a
    linking table (#153) a plain cell keeps only a PID of the required type —
    a serial number is resolved to one (#149), anything else is dropped like
    a type-guarded box's mismatch."""
    formulas = f.get("formulas") or {}
    checks = f.get("checks") or []
    sums = {**(f.get("sums") or {}), **(f.get("counts") or {})}
    lookups = f.get("lookups") or {}
    link = bool(f.get("link"))
    # #114: constant cells first, so formulas can reference a numeric one;
    # posted overrides for them are ignored like formulas'.
    cells = {c: _num_or_str(tx) for c, tx in texts.items()}
    typed = False
    for i, c in enumerate(f["columns"]):
        if c in formulas or c in texts or c in sums:
            continue   # computed/fixed below, whatever was posted (#186: a sum cell is the page's, never the record's)
        raw = (post.get(f"{prefix}-c{i}") or "").strip()
        if c in checks:   # #116: pass/fail → bool; blank = not inspected
            if raw in ("pass", "fail"):
                cells[c] = raw == "pass"
                typed = True
            continue
        if raw and c in lookups:   # #195: the page's read of the item — kept as text, never a PID, not a submission on its own
            cells[c] = _num_or_str(raw)
        elif raw and link:
            pid = _guarded(f.get("type_id"), raw, resolve, f.get("sn"))
            if pid and not _planned_ok(f.get("planned"), None, pid):
                pid = None   # #185: not one of the pre-assigned items — dropped like a mismatch
            if pid:
                cells[c] = pid.upper()
                typed = True
        elif raw:
            cells[c] = _num_or_str(raw)
            typed = True
    return cells, typed


def _compute_formulas(f: dict, grid: list[dict], row_fx: list[dict]) -> list[set]:
    """#109: the computed cells of a whole table, in place. ``grid`` is one
    ``{column: value}`` per row (constants and typed cells), ``row_fx`` the
    formulas that apply to each (the column's, a row's own beating it; a
    constant beats both). A formula may reference any cell of the table —
    passes repeat until nothing new resolves, so order doesn't matter and
    a circular reference just stays empty. Returns, per row, the columns a
    cross-row (``R<n>C<m>``) formula resolved on — those make an untyped
    row (a Total) worth keeping."""
    cols = f["columns"]
    todo = [(ri, cols.index(c), c, fx) for ri, fxs in enumerate(row_fx) for c, fx in fxs.items()]
    cross = [set() for _ in grid]
    rows = [[r.get(col) for col in cols] for r in grid]
    for _ in range(len(todo) + 1):
        changed = False
        for ri, ci, c, fx in todo:
            v = _eval_formula(fx, rows[ri], rows)
            if v is None:
                continue
            v = round(v, 9)
            if grid[ri].get(c) != v:
                grid[ri][c] = rows[ri][ci] = v
                changed = True
            if _CROSS_ROW.search(fx):
                cross[ri].add(c)
        if not changed:
            break
    return cross


def _parse_table(f: dict, post, key: str, resolve=None):
    """A table field's posted value: ``{column: value}``, or with named rows
    (#119) ``{row: {column: value}}`` — untouched rows omitted, an
    all-untouched table None."""
    texts = f.get("texts") or {}
    formulas = f.get("formulas") or {}
    if not f.get("rows"):
        cells, typed = _parse_table_row(f, post, key, texts, resolve)
        if not typed:
            return None
        _compute_formulas(f, [cells], [{c: fx for c, fx in formulas.items() if c not in texts}])
        return cells
    grid, typed, row_fx = [], [], []
    for i, rw in enumerate(f["rows"]):
        tx = {**texts, **rw.get("texts", {})}
        cells, t = _parse_table_row(f, post, f"{key}-r{i}", tx, resolve)
        grid.append(cells)
        typed.append(t)
        row_fx.append(_row_formulas(f, rw))
    cross = _compute_formulas(f, grid, row_fx)
    value = {rw["label"]: cells for rw, cells, t, x in zip(f["rows"], grid, typed, cross) if t or x}
    return value or None


_PID_SHAPE = re.compile(r"[A-Za-z]\d{11}-\d{5}")


def _planned_ok(planned: dict | None, position: str | None, pid: str) -> bool:
    """#185: whether ``pid`` may stand where a plan exists — a slot named
    like a planned position wants exactly that position's item, anywhere
    else any pre-assigned item will do. No plan: anything goes."""
    if not planned:
        return True
    pid = pid.upper()
    if position and position in planned:
        return planned[position] == pid
    return pid in planned.values()


def _guarded(tid: str | None, raw: str, resolve, sn: str | None = None):
    """#112/#149: the value a type-guarded box keeps. A PID of the required
    type (or any value with no guard) stands; a PID of another type is
    dropped (None); anything else is a serial number the view's
    ``resolve(type_id, serial)`` turns into the PID of the item of that
    type carrying it — every non-PID value with no ``sn`` pattern, only a
    full match with one (Chao 2026-09-18: blank = PID or serial). A serial
    no item has is dropped too. ``tid`` may name several types,
    comma-joined (#210): a PID of any stands, a serial is tried on each."""
    tids = tid.split(",") if tid else []
    if not tids or any(raw.upper().startswith(t + "-") for t in tids):
        return raw
    if resolve is None or _PID_SHAPE.fullmatch(raw) or (sn and not re.fullmatch(sn, raw)):
        return None
    return next((pid for pid in (resolve(t, raw) for t in tids) if pid), None)


def parse(schema: dict, post, resolve=None) -> dict:
    """The submitted form as the test record's ``DATA``
    (``{section: {label: value}}``). Blank inputs are omitted; an untouched
    tri-state check is omitted too (blank = "not inspected", the iPad
    convention). Photos are merged in by the view after uploading.
    ``resolve`` (#149) maps a serial number typed into a type-guarded box
    to its PID — see ``_guarded``."""
    data = {}
    for title, f in leaf_fields(schema):
        t, key = f["type"], f["key"]
        if t in ("static", "photo", "plot", "assembly", "sum"):   # an assembly's value is the view's snapshot
            continue
        if t == "check":
            raw = post.get(key) or ""
            if raw in ("pass", "fail"):
                value = raw == "pass"
            else:
                continue
        elif t == "number":
            raw = (post.get(key) or "").strip()
            if not raw:
                continue
            value = _num_or_str(raw)
        elif t == "table":
            value = _parse_table(f, post, key, resolve)
            if value is None:
                continue
        elif t == "steps":
            value = {s.strip(): bool(post.get(f"{key}-s{i}"))
                     for i, s in enumerate(f["steps"])}
        elif t == "imagemap":
            # #113: one PID per filled slot; the #112 type guard applies to
            # every slot — a slot's own type_id first. Empty maps are omitted
            # like any blank field.
            vals = {}
            for i, s in enumerate(f["slots"]):
                tid = s.get("type_id") or f.get("type_id")
                raw = (post.get(f"{key}-m{i}") or "").strip()
                raw = _guarded(tid, raw, resolve, f.get("sn")) if raw else None
                if raw and _planned_ok(f.get("planned"), s["label"], raw):   # #185
                    vals[s["label"]] = raw
            if not vals:
                continue
            value = vals
        else:   # text, textarea, datetime, select, qr, link
            raw = (post.get(key) or "").strip()
            if not raw:
                continue
            # #112: a type-guarded qr/link box drops a wrong-type PID —
            # the server backstop behind the scan modal's refusal (#149:
            # and resolves a serial number to its PID).
            value = _guarded(f.get("type_id"), raw, resolve, f.get("sn"))
            if value is None:
                continue
        data.setdefault(title, {})[f["label"]] = value
    return data


def _opt(options, value):
    return next((o for o in options if o["value"] == value), None)


def item_card(schema: dict, item: dict | None, opts: dict | None,
              saved: dict | None = None) -> list[dict]:
    """#103: the "Item" card's widgets — one per enabled standard field,
    pre-filled from the item's current HWDB record (or a draft's saved
    values, which win). ``opts``: ``manufacturers`` [{value,label}] from the
    type record, ``institutions`` [{value,label}] for Location."""
    item = item or {}
    opts = opts or {}
    saved = saved or {}
    def cur(name, default=None):
        s = saved.get(ITEM_FIELD_LABELS[name])
        if isinstance(s, dict) and "id" in s:
            return s["id"]
        return s if s is not None else default
    out = []
    for name in schema.get("item_fields") or []:
        w = {"name": name, "key": f"item-{name}", "label": ITEM_FIELD_LABELS[name]}
        if name == "manufacturer":
            m = item.get("manufacturer")
            w.update(kind="select", options=opts.get("manufacturers") or [],
                     value=cur(name, m.get("id") if isinstance(m, dict) else None),
                     hint="from the type definition")
        elif name == "status":
            st = item.get("status")
            w.update(kind="select", options=STATUS_OPTIONS,
                     value=cur(name, st.get("id") if isinstance(st, dict) else None))
        elif name in _ITEM_FLAGS:
            w.update(kind="check", value=bool(cur(name, item.get(name))))
        elif name == "location":
            loc = item.get("location")
            w.update(kind="location", options=opts.get("institutions") or [],
                     value=cur(name, loc.get("id") if isinstance(loc, dict) else None),
                     current=(loc.get("name") if isinstance(loc, dict) else "") or "",
                     hint="posts a location update only when changed")
            # #129 country → institution widget; blank = unchanged, so no default
            w["pick"] = {"insts": w["options"], "countries": opts.get("countries") or [],
                         "field": w["key"], "sel": w["value"], "req": False,
                         "blank": f"— (now: {w['current']})" if w["current"] else "—"}
        elif name == "serial_number":
            w.update(kind="text", value=cur(name, item.get("serial_number") or ""))
        elif name == "item_comments":
            w.update(kind="textarea", value=cur(name, item.get("comments") or ""))
        else:  # test_comments — per submission, never from the item
            w.update(kind="textarea", value=saved.get(ITEM_FIELD_LABELS[name]) or "",
                     hint="goes on the test record")
        out.append(w)
    return out


def item_values(schema: dict, post, item: dict | None, opts: dict | None) -> dict | None:
    """#103: what the Item card asks HWDB to change. None when the card
    wasn't in the POST (older drafts, schemas without item fields).
    Returns ``patch`` (only fields that differ from the item's record —
    empty = skip the PATCH), ``location`` ({id} when changed, else None),
    ``arrived`` (ISO string), ``test_comments`` and ``record`` — the
    label→value dict stored in the test record's DATA["Item"]."""
    if post.get("item-card") != "1":
        return None
    item = item or {}
    opts = opts or {}
    fields = schema.get("item_fields") or []
    patch, record = {}, {}
    def _int(v):
        try:
            return int(v)
        except (TypeError, ValueError):
            return None
    if "manufacturer" in fields:
        mid = _int(post.get("item-manufacturer"))
        cur = (item.get("manufacturer") or {}).get("id") if isinstance(item.get("manufacturer"), dict) else None
        if mid is not None:
            if mid != cur:
                patch["manufacturer"] = {"id": mid}
            o = _opt(opts.get("manufacturers") or [], mid)
            record["Manufacturer"] = {"id": mid, "name": o["label"] if o else ""}
    if "status" in fields:
        sid = _int(post.get("item-status"))
        cur = (item.get("status") or {}).get("id") if isinstance(item.get("status"), dict) else None
        if sid is not None:
            if sid != cur:
                patch["status"] = {"id": sid}
            o = _opt(STATUS_OPTIONS, sid)
            record["Component status"] = {"id": sid, "name": o["label"] if o else ""}
    for flag in _ITEM_FLAGS:
        if flag in fields:
            v = post.get(f"item-{flag}") == "on"
            if v != bool(item.get(flag)):
                patch[flag] = v
            record[ITEM_FIELD_LABELS[flag]] = v
    if "serial_number" in fields:
        v = (post.get("item-serial_number") or "").strip()
        if v != (item.get("serial_number") or ""):
            patch["serial_number"] = v
        record["Serial number"] = v
    if "item_comments" in fields:
        v = (post.get("item-item_comments") or "").strip()
        if v != (item.get("comments") or ""):
            patch["comments"] = v
        record["Item comments"] = v
    location = None
    if "location" in fields:
        lid = _int(post.get("item-location"))
        cur = (item.get("location") or {}).get("id") if isinstance(item.get("location"), dict) else None
        if lid is not None:
            o = _opt(opts.get("institutions") or [], lid)
            record["Location"] = {"id": lid, "name": o["label"] if o else ""}
            if lid != cur:
                location = {"id": lid}
    test_comments = (post.get("item-test_comments") or "").strip() if "test_comments" in fields else ""
    if "test_comments" in fields:
        record["Test comments"] = test_comments
    return {"patch": patch, "location": location,
            "arrived": (post.get("item-arrived") or "").strip(),
            "test_comments": test_comments, "record": record}


def test_payload(schema: dict, data: dict, comments: str) -> dict:
    return {"comments": comments, "test_type": schema["test_type_name"],
            "test_data": {"DATA": data}}


def spec_values(schema: dict, data: dict) -> dict:
    """The submitted values whose fields carry ``to_spec`` (#96), nested
    ``{section: {label: value}}`` exactly like the test record's DATA — so
    same-labelled fields in different sections (variant H's and J's
    "Thickness", #98 review) don't overwrite each other. These ALSO fold into
    the item's latest specifications DATA (the test record keeps the full
    set regardless)."""
    out = {}
    # #176 (Chao): a field's Specs key goes to the top of DATA (``DATA.received``),
    # not under its section; dots nest (``batch.received`` → DATA.batch.received,
    # two fields under ``batch.`` share the one object) — unless two fields claim
    # the same path, or the first segment names a section: those stay nested
    # under their sections, by the key as written
    titles = {t for t, _ in leaf_fields(schema)}
    counts = {}
    for _, f in leaf_fields(schema):
        if f.get("to_spec") and f.get("spec"):
            counts[f["spec"]] = counts.get(f["spec"], 0) + 1
    for title, f in leaf_fields(schema):
        if not f.get("to_spec"):
            continue
        sec = data.get(title)
        if not (isinstance(sec, dict) and f["label"] in sec):
            continue
        key = f.get("spec")
        path = [p for p in key.split(".") if p] if key else []
        if path and counts[key] == 1 and path[0] not in titles:
            node = out
            for p in path[:-1]:
                if not isinstance(node.get(p), dict):
                    node[p] = {}
                node = node[p]
            node[path[-1]] = sec[f["label"]]
        else:
            out.setdefault(title, {})[key or f["label"]] = sec[f["label"]]
    return out


def link_requests(schema: dict, data: dict) -> list[dict]:
    """The submitted ``link`` fields with a PID:
    ``[{label, pid, position}]`` — the view patches each into the item's
    subcomponents ahead of the test record."""
    out = []
    for title, f in leaf_fields(schema):
        if f["type"] != "link":
            continue
        sec = data.get(title)
        pid = sec.get(f["label"]) if isinstance(sec, dict) else None
        if isinstance(pid, str) and pid.strip():
            out.append({"label": f["label"], "pid": pid.strip(),
                        "position": f["position"]})
    return out


def table_link_requests(schema: dict, data: dict) -> list[dict]:
    """#153: the submitted linking tables, each with its PIDs in cell order
    ``[{label, into, pids}]`` — the view links every one into the item's
    sub-components (``into`` = the position whose occupant is the real
    parent, e.g. the supercell) in one PATCH per table."""
    out = []
    for title, f in leaf_fields(schema):
        if f["type"] != "table" or not f.get("link"):
            continue
        sec = data.get(title)
        vals = sec.get(f["label"]) if isinstance(sec, dict) else None
        if not isinstance(vals, dict):
            continue
        rows = list(vals.values()) if f.get("rows") else [vals]
        skip = (set(f.get("checks") or []) | set(f.get("texts") or {}) | set(f.get("formulas") or {})
                | set(f.get("sums") or {}) | set(f.get("counts") or {}) | set(f.get("lookups") or {}))
        pids = []
        for row in rows:
            for c in f["columns"]:
                v = row.get(c) if isinstance(row, dict) else None
                if c not in skip and isinstance(v, str) and v and v not in pids:
                    pids.append(v)
        if pids:
            out.append({"label": f["label"], "into": f.get("into") or "", "pids": pids})
    return out


def imagemap_link_requests(schema: dict, data: dict) -> list[dict]:
    """#133: the submitted ``imagemap`` fields flagged ``link``, each with
    its filled slots ``[{label, slots: {slot label: PID}}]`` — the view
    places every board into the item's subcomponents in one PATCH."""
    out = []
    for title, f in leaf_fields(schema):
        if f["type"] != "imagemap" or not f.get("link"):
            continue
        sec = data.get(title)
        vals = sec.get(f["label"]) if isinstance(sec, dict) else None
        if isinstance(vals, dict) and vals:
            out.append({"label": f["label"], "slots": vals})
    return out


def raw_load(api, part_type_id: str, name: str):
    """``(raw cfg dict | None, image_name | None)`` — unnormalized, unknown
    keys preserved, for the editor page (#96)."""
    row = next((r for r in available(api, part_type_id) if r["name"] == name),
               None)
    if row is None:
        return None, None
    try:
        raw = json.loads(api.get_image_response(row["image_id"]).content)
        return (raw if isinstance(raw, dict) else None), row["image_name"]
    except Exception as e:
        logger.warning("raw checklist %s/%s failed: %s", part_type_id, name, e)
        return None, row["image_name"]


def export_rows(schema: dict, test_data: dict | None):
    """Yield ``(section, label, value)`` for every value-bearing leaf in
    schema order — the CSV's and the email's shared row walk. Photos
    flatten to their HWDB image name/id; dict/list values to JSON; missing
    values to ""."""
    data = (test_data or {}).get("DATA")
    data = data if isinstance(data, dict) else {}
    item = data.get("Item")
    for label, v in (item.items() if isinstance(item, dict) else []):   # #103 card first
        if isinstance(v, dict) and "name" in v:
            v = f"{v.get('name', '')} (id={v.get('id', '')})"
        yield "Item", label, _fmt(v)
    for title, f in leaf_fields(schema):
        if f["type"] in ("static", "plot", "sum"):
            continue
        sec = data.get(title)
        v = sec.get(f["label"]) if isinstance(sec, dict) else None
        if f["type"] == "assembly":          # one row per linked position
            for pos, pid in (v.items() if isinstance(v, dict) else ()):
                yield title, f"{f['label']} · {pos}", str(pid)
            continue
        if f["type"] == "photo" and isinstance(v, dict):
            note = v.get("comment")
            v = f"{v.get('image_name', '')} (image_id={v.get('image_id', '')})"
            if note:
                v = f"{v} — {note}"
        elif isinstance(v, (dict, list)):
            v = json.dumps(v, ensure_ascii=False)
        yield title, f["label"], "" if v is None else _fmt(v)


EMAIL_BODY_MAX = 1800   # mailto: bodies past ~2 kB get truncated by clients


def email_body(schema: dict, part_id: str, test_data: dict | None,
               page_url: str, submitted_on: str = "") -> str:
    """The plain-text twin of the CSV for a ``mailto:`` draft (#99): a link
    back to the checklist, then ``Section / Field: value`` lines for filled
    fields only, cut off with a pointer to the CSV when the body would
    exceed what mail clients accept in a URL."""
    head = [f"Checklist: {schema['name']}", f"Part ID: {part_id}"]
    if submitted_on:
        head.append(f"Submitted: {submitted_on}")
    head += [page_url, ""]
    lines, n, cut = [], sum(len(h) + 1 for h in head), False
    for title, label, v in export_rows(schema, test_data):
        if v == "":
            continue
        line = f"{title} / {label}: {v}"
        if n + len(line) + 1 > EMAIL_BODY_MAX:
            cut = True
            break
        lines.append(line)
        n += len(line) + 1
    if cut:
        lines.append("… (truncated — attach the CSV for the full data)")
    else:
        lines.append("")
        lines.append("(mail can't be attached automatically — download the CSV and attach it if needed)")
    return "\n".join(head + lines)


def merge_data(base: dict | None, over: dict) -> dict:
    """``base`` DATA with ``over`` DATA folded in, section-wise (#97: a
    draft's values win over the last submission's, but untouched sections —
    photo references especially — survive)."""
    out = {k: (dict(v) if isinstance(v, dict) else v)
           for k, v in (base or {}).items()}
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k].update(v)
        else:
            out[k] = v
    return out


def builtin_templates() -> list[dict]:
    """``[{key, title, cfg}]`` — the repo's example schemas
    (``docs/checklists/*.example.json``), offered by the editor as starting
    points (#96 — Hajime: "we could even provide a few templates")."""
    from django.conf import settings
    out = []
    root = settings.BASE_DIR / "docs" / "checklists"
    try:
        paths = sorted(root.glob("*.example.json"))
    except OSError:
        return []
    for p in paths:
        try:
            cfg = json.loads(p.read_text())
        except (OSError, ValueError) as e:
            logger.warning("template %s unreadable: %s", p.name, e)
            continue
        if isinstance(cfg, dict):
            key = p.name[:-len(".example.json")]
            out.append({"key": key,
                        "title": str(cfg.get("name") or key), "cfg": cfg})
    return out
