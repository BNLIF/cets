"""Detector positions (#240) — the catalogue's engine, no views.

A **Detector Position** is the name of the place an item occupies in the
detector (``CEB_203NCB206``), as the naming conventions give it (FD2-VD:
CERN EDMS 3327126). A detector's names are its **catalogue**: the type
image ``Detector_positions_<type>.json`` on the type that carries the
installation plan, kept the way the plan is (``installation.py``) — every
save a version, the newest by name the current one, the image comment
the reason. ``DetectorPositions`` holds the file as last read, so a page
lists names without an HWDB call.

The file holds the rules, not the names. A **family** is the positions
one component goes to, with its ``prefix`` and its fields in order; a
field's ``options`` are a range (``"01-20"``, worded "row 1" after the
label) or ``{code: words}``. A name is the prefix, ``_``, the detector's
digit and the picked codes. Two families may share a prefix: the
document's ``CRP`` is Top CRP (unit ``TP``) and Bottom CRU (``B1``,
``B2``), different components under one prefix (Chao 2026-12-02).

A penetration's name also carries its feedthrough line and bay, which no
formula gives: ``bay`` names a lookup in ``tables`` keyed by the codes of
the fields ``by``, and the field index ``at`` which the value goes in
(``BDEF_203S-A07-1``; at the end when ``at`` is the number of fields).
On the rows a family lists as ``short`` (the short walls) a field's
``alt`` options stand in for its own. ``draw`` is the page's drawing
hints, carried through untouched.

Items (#243). A family lists the component ``types`` whose items go to
its positions — one as a rule, alternatives where a place takes several,
none where no HWDB item stands for the place. An item is at a position
when its Item Specs say so: ``DATA["Detector Position"]`` (``KEY``), the
name alone — HWDB is where it is true, and its Specs versions are the
history. For the pages, ``DetectorPositionItem`` is who is where as the
Explorer last knew: a row written with each Install / Remove / Move made
here (``place`` / ``clear``), the whole of it rebuilt from HWDB on
request (``held`` per linked type → ``rebuild``). One specific position,
one item is the Explorer's rule alone — HWDB does not know it — so
``state`` also says what breaks it: a position two items name, and a
name the catalogue does not have.
"""

from __future__ import annotations

import io
import json
import re
from pathlib import Path

from . import production
from .models import DetectorPositionItem, DetectorPositions

PTID_RX = production.PTID_RX
SEEDS = {"fd2_vd": "FD2-VD (EDMS 3327126 v1.0)"}   # seed file → what the offer calls it
GENERIC = {"2": "fd2_vd_generic"}                   # detector digit → the file of its generic families (#245)
_SEED_DIR = Path(__file__).parent / "documents" / "detector_positions"
MAX_NAMES = 50_000          # names a catalogue may make (FD2-VD: 4,825) — what an edit is held to (``size``)
KEY = "Detector Position"   # in an item's Item Specs DATA — the name is not yet agreed with Hajime
HELD_PAGES = 40             # listing calls (500 items each) a linked type's items are read in, at most
_RANGE_RX = re.compile(r"^(\d+)\s*-\s*(\d+)$")
_HEAD_RX = re.compile(r"^([A-Z]+)(\d)")
_BAY_RX = re.compile(r"^-?([A-Z]\d\d)-?")


def file_name(part_type_id: str) -> str:
    return f"Detector_positions_{part_type_id}.json"


def seed(name: str) -> dict:
    return json.loads((_SEED_DIR / f"{name}.json").read_text())


def with_generic(raw: dict) -> dict:
    """#245: the file with its detector's generic families in it — the
    voxels any item may be put at, many to one (``"many": true``),
    which no convention names: the cryostat cut by the CRPs' rows and
    columns and into levels from the roof down, the middle one the
    cathode's, and a level above the roof — in a group of
    their own at the end; a family the file has already is left as it
    is. The file itself when its detector has none."""
    det = raw.get("detector") if isinstance(raw.get("detector"), dict) else {}
    name = GENERIC.get(str(det.get("digit") or ""))
    if not name:
        return raw
    gen = seed(name)
    add = {k: f for k, f in gen["families"].items() if k not in raw.get("families", {})}
    if not add:
        return raw
    groups = [list(g) for g in raw.get("groups") or []]
    there = next((g for g in groups if g[0] == gen["group"]), None)
    if there is None:
        groups.append(there := [gen["group"], []])
    there[1] = [*there[1], *add]
    return {**raw, "families": {**raw["families"], **add}, "groups": groups}


# ---- the file → a catalogue ---------------------------------------------------

def _options(raw, label: str) -> list[list[str]]:
    """``[[code, words]]`` out of a field's options: a range keeps the
    width it is written in, its words the label and the number."""
    if isinstance(raw, str):
        m = _RANGE_RX.match(raw.strip())
        if not m:
            return []
        width = len(m.group(1))
        return [[str(i).zfill(width), f"{label.lower()} {i}"] for i in range(int(m.group(1)), int(m.group(2)) + 1)]
    return [[str(k), str(v)] for k, v in raw.items()] if isinstance(raw, dict) else []


def normalize(raw) -> dict | None:
    """A stored file as the engine and the pages use it — options spelled
    out, families keyed and grouped; None when it is no catalogue."""
    if not isinstance(raw, dict) or not isinstance(raw.get("families"), dict):
        return None
    det, doc = (raw.get(k) if isinstance(raw.get(k), dict) else {} for k in ("detector", "document"))
    fams = {}
    for key, f in raw["families"].items():
        if not isinstance(f, dict):
            continue
        fields = [{"key": str(d.get("key") or ""), "label": str(d.get("label") or d.get("key") or ""),
                   "note": str(d.get("note") or ""),
                   "options": _options(d.get("options"), str(d.get("label") or "")),
                   "alt": _options(d.get("alt"), str(d.get("label") or ""))}
                  for d in f.get("fields") or [] if isinstance(d, dict)]
        bay = f.get("bay") if isinstance(f.get("bay"), dict) else None
        fams[str(key)] = {
            "key": str(key), "name": str(f.get("name") or key), "prefix": str(f.get("prefix") or key),
            "fields": fields, "short": [str(v) for v in f.get("short") or []],
            "bay": bay and {"at": int(bay.get("at") or 0), "by": [str(k) for k in bay.get("by") or []],
                            "table": str(bay.get("table") or "")},
            "types": [t for t in (str(v).strip().upper() for v in f.get("types") or []) if PTID_RX.match(t)],
            "many": bool(f.get("many")),   # #245: any item may be put at its positions, many to one
            "draw": f.get("draw") if isinstance(f.get("draw"), dict) else {},
        }
    groups, seen = [], set()
    for g in raw.get("groups") or []:
        if isinstance(g, list) and len(g) == 2 and isinstance(g[1], list):
            keys = [k for k in g[1] if k in fams and k not in seen]
            seen.update(keys)
            groups.append([str(g[0]), keys])
    rest = [k for k in fams if k not in seen]
    return {
        "detector": {"name": str(det.get("name") or ""), "digit": str(det.get("digit") or "")},
        "document": {"name": str(doc.get("name") or ""), "url": str(doc.get("url") or "")},
        "groups": groups + ([["Other", rest]] if rest else []),
        "tables": {str(n): {str(k): str(v) for k, v in t.items()}
                   for n, t in (raw.get("tables") or {}).items() if isinstance(t, dict)},
        "families": fams,
    }


# ---- names --------------------------------------------------------------------

def _opts(fam: dict, field: dict, picks: dict) -> list[list[str]]:
    on_short = field["alt"] and fam["fields"] and picks.get(fam["fields"][0]["key"]) in fam["short"]
    return field["alt"] if on_short else field["options"]


def picks(fam: dict):
    """Every position of a family as ``{field key: code}``, in the
    fields' order."""
    def rec(i, s):
        if i == len(fam["fields"]):
            yield dict(s)
            return
        field = fam["fields"][i]
        for code, _ in _opts(fam, field, s):
            yield from rec(i + 1, {**s, field["key"]: code})
    yield from rec(0, {})


def bay_of(cat: dict, fam: dict, s: dict) -> str:
    """The feedthrough line and bay of a penetration family's place;
    "" for a family without one, or a place its table lacks."""
    b = fam["bay"]
    return cat["tables"].get(b["table"], {}).get("".join(s.get(k, "") for k in b["by"]), "") if b else ""


def name_of(cat: dict, key: str, s: dict) -> str:
    fam, b = cat["families"][key], cat["families"][key]["bay"]
    out = f'{fam["prefix"]}_{cat["detector"]["digit"]}'
    for i, field in enumerate(fam["fields"]):
        if b and b["at"] == i:
            out += f"-{bay_of(cat, fam, s)}-"
        out += s[field["key"]]
    return out + (f"-{bay_of(cat, fam, s)}" if b and b["at"] >= len(fam["fields"]) else "")


def index(cat: dict, key: str) -> dict[str, str]:
    """``{"03|NC|B2": "CRP_203NCB2"}`` — a family's names by their picks,
    the codes joined in the fields' order: for a page that draws places
    and knows their codes, not the rule (the 3D map, #247)."""
    fam = cat["families"][key]
    return {"|".join(s[f["key"]] for f in fam["fields"]): name_of(cat, key, s) for s in picks(fam)}


def names(cat: dict, key: str) -> list[str]:
    return [name_of(cat, key, s) for s in picks(cat["families"][key])]


def say(fam: dict, s: dict) -> str:
    """The picks in words — "row 3 · North Center · 2nd half · box 6"."""
    words = [dict(_opts(fam, d, s)).get(s.get(d["key"]), "") for d in fam["fields"]]
    return " · ".join(w for w in words if w)


def _miss(label: str, text: str, codes: list[str]) -> str:
    span = f"{codes[0]} to {codes[-1]}" if codes and codes[0].isdigit() else ", ".join(codes)
    return f"{label} {text[:len(codes[0])] if codes and text else 'missing'} — {span}"


def _read(cat: dict, fam: dict, text: str) -> tuple[dict, str, tuple | None]:
    """What follows the detector digit, read as this family's codes:
    ``(picks, error, miss)``, the picks as far as they were read; for a
    code that is none of a field's, ``miss`` is that field's label, the
    text left and its codes."""
    s, typed, b, n = {}, "", fam["bay"], len(fam["fields"])

    def bay(t):
        m = _BAY_RX.match(t)
        return (t[m.end():], m.group(1)) if m else (t.lstrip("-"), "")
    for i, field in enumerate(fam["fields"]):
        if b and b["at"] == i:
            text, typed = bay(text)
        codes = [c for c, _ in _opts(fam, field, s)]
        got = max((c for c in codes if c and text.startswith(c)), key=len, default="")
        if not got:
            return s, _miss(field["label"], text, codes), (field["label"], text, codes)
        s[field["key"]], text = got, text[len(got):]
    if b and b["at"] >= n:
        text, typed = bay(text)
    if text:
        return s, f"Too long — {text}", None
    if typed and typed != bay_of(cat, fam, s):
        return s, f"That place is at {bay_of(cat, fam, s)}, not {typed}", None
    return s, "", None


def parse(cat: dict, text: str) -> tuple[str, dict, str]:
    """A typed, pasted or scanned name → ``(family key, picks, error)``.
    Case, spaces, ``_`` and the hyphens are read loosely; the prefix
    picks the families, the first whose codes fit is the one. On an
    error the family and picks are those of the nearest reading, and a
    code that fits none of a shared prefix's families is told the codes
    of them all."""
    t = re.sub(r"[\s_.]", "", re.sub(r"[‐-―]", "-", str(text or "").upper()))
    m = _HEAD_RX.match(t)
    if not m:
        return "", {}, "A name starts with a family’s letters and the detector’s digit"
    fams = [f for f in cat["families"].values() if f["prefix"] == m.group(1)]
    if not fams:
        return "", {}, f"No {m.group(1)} family"
    if m.group(2) != cat["detector"]["digit"]:
        return fams[0]["key"], {}, f'Detector {m.group(2)} — this catalogue is detector {cat["detector"]["digit"]}'
    tried = [(fam["key"], *_read(cat, fam, t[m.end():])) for fam in fams]
    for key, s, err, _ in tried:
        if not err:
            return key, s, ""
    near = [r for r in tried if len(r[1]) == max(len(r[1]) for r in tried)]
    key, s, err, miss = near[0]
    if miss and all(r[3] for r in near):
        err = _miss(miss[0], miss[1], list(dict.fromkeys(c for r in near for c in r[3][2])))
    return key, s, err


def problems(cat: dict) -> list[str]:
    """What keeps a catalogue from being saved: a family that names
    nothing, a place its bay table lacks, a name two positions share, a
    name that does not read back as itself."""
    out, seen = [], {}
    if not re.fullmatch(r"\d", cat["detector"]["digit"]):
        return ["The detector has no digit."]   # no name can be formed
    for key, fam in cat["families"].items():
        if not fam["fields"] or any(not d["key"] or not d["options"] for d in fam["fields"]):
            out.append(f"{key}: a family needs fields, each with a key and options.")
            continue
        for s in picks(fam):
            if fam["bay"] and not bay_of(cat, fam, s):
                out.append(f'{key}: no line and bay for {"".join(s.get(k, "") for k in fam["bay"]["by"])} '
                           f'in table {fam["bay"]["table"] or "—"}.')
                break
            name = name_of(cat, key, s)
            if name in seen:
                out.append(f"{name} is named twice ({seen[name]}, {key}).")
                break
            seen[name] = key
            if parse(cat, name)[:2] != (key, s):
                out.append(f"{name} does not read back as itself.")
                break
    return out


# ---- HWDB and the local copy --------------------------------------------------

def read(api, part_type_id: str, known: str = "") -> tuple[dict | None, list[dict]]:
    """``(file, versions)`` off the type: the newest catalogue as stored
    (None when the type has none, or it is the version ``known``
    already), every version newest first."""
    vs = production.versions(production._listing(api, part_type_id), file_name(part_type_id))
    if not vs or vs[0]["image_id"] == known:
        return None, vs
    return production._load(api, vs[0]["image_id"]), vs


def write(api, part_type_id: str, raw: dict, reason: str, who: str = "", when: str = "") -> dict:
    return api.post_component_type_image(
        part_type_id, io.BytesIO(json.dumps({**raw, "updated_by": who, "updated": when}, indent=1).encode()),
        file_name(part_type_id), comments=reason or "Detector positions (Explorer)")


def cache(inst: str, part_type_id: str, raw: dict, image_id: str = "") -> None:
    DetectorPositions.objects.update_or_create(instance=inst, part_type_id=part_type_id,
                                               defaults={"data": raw, "image_id": image_id})


def cached(inst: str, part_type_id: str) -> dict | None:
    """The type's catalogue from the local copy, normalised; None when
    there is none. No HWDB call — what every page but the catalogue's
    own reads."""
    row = DetectorPositions.for_instance(inst).filter(part_type_id=part_type_id).first()
    return normalize(row.data) if row else None


def latest(api, part_type_id: str, have: DetectorPositions | None) -> dict | None:
    """The newest catalogue as stored, for a write that changes it: the
    type's images are read strictly — a listing that fails raises, it
    must not pass for the local copy being current — and the file is
    loaded only when it is not the one the copy holds. None when the
    type has none, or the newest could not be loaded."""
    vs = production.versions(api.get_component_type_images(part_type_id).get("data") or [], file_name(part_type_id))
    if not vs:
        return None
    return have.data if have and have.image_id == vs[0]["image_id"] else production._load(api, vs[0]["image_id"])


# ---- editing (#244) -----------------------------------------------------------
# The editor's forms work on the file as stored (``raw``), never on the
# normalised catalogue: what a form does not reach — a field's ``alt``, a
# family's ``short``, ``bay`` and ``draw`` — stays as it is.

_FAM_RX, _PREFIX_RX = re.compile(r"^[A-Z][A-Z0-9]*$"), re.compile(r"^[A-Z]+$")
_FIELD_RX, _CODE_RX, _LINE_BAY_RX = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$"), re.compile(r"^[A-Z0-9]+$"), re.compile(r"^[A-Z]\d\d$")


def options_text(raw) -> str:
    """A field's options as the form writes them: ``01-20``, or ``NN=North, NC=North Center``."""
    if isinstance(raw, dict):
        return ", ".join(f"{k}={v}" for k, v in raw.items())
    return raw.strip() if isinstance(raw, str) else ""


def parse_options(text: str):
    """The form's options back as the file keeps them — a range as
    written, else ``{code: words}`` (a code without words is its own);
    None when it is neither."""
    t = text.strip()
    if _RANGE_RX.match(t):
        return t
    out = {}
    for part in t.split(","):
        code, _, words = part.partition("=")
        code = code.strip().upper()
        if not _CODE_RX.match(code) or code in out:
            return None
        out[code] = words.strip() or code
    return out


def field_rows(fields) -> list[dict]:
    """A family's fields as the form's rows: ``{key, label, options, note}``, all text."""
    return [{"key": str(d.get("key") or ""), "label": str(d.get("label") or ""), "options": options_text(d.get("options")),
             "note": str(d.get("note") or "")} for d in fields or [] if isinstance(d, dict)]


def parse_fields(rows, old=()) -> tuple[list[dict], list[str]]:
    """The form's rows → ``(fields, errors)``; an empty row is none, and a
    field that keeps its key keeps its ``alt`` options."""
    olds = {d.get("key"): d for d in old or [] if isinstance(d, dict)}
    out, errors = [], []
    for n, row in enumerate(rows or [], 1):
        key, label, opts, note = (str(row.get(k) or "").strip() for k in ("key", "label", "options", "note"))
        if not (key or label or opts or note):
            continue
        options = parse_options(opts)
        if not _FIELD_RX.match(key):
            errors.append(f"Field {n}: a key is letters, digits and _, a letter first.")
        elif options is None:
            errors.append(f"Field {n}: the options are a range, “01-20”, or codes, “NN=North, NC=North Center”.")
        elif any(d["key"] == key for d in out):
            errors.append(f"Field {n}: there is a field {key} already.")
        else:
            d = {"key": key, "label": label or key, "options": options}
            if note:
                d["note"] = note
            if "alt" in olds.get(key, {}):
                d["alt"] = olds[key]["alt"]
            out.append(d)
    return out, errors


def table_text(table) -> str:
    """A line-and-bay table, a row a line: ``01N = A03``."""
    return "\n".join(f"{k} = {v}" for k, v in (table or {}).items())


def parse_table(text: str) -> tuple[dict, list[str]]:
    out, errors = {}, []
    for n, line in enumerate((text or "").splitlines(), 1):
        if not line.strip():
            continue
        k, _, v = (c.strip().upper() for c in line.partition("="))
        if not _CODE_RX.match(k) or not _LINE_BAY_RX.match(v):
            errors.append(f"Line {n}: a row is “codes = line and bay”, as in “01N = A03”.")
        elif k in out:
            errors.append(f"Line {n}: {k} is already there.")
        else:
            out[k] = v
    return out, errors


def group_of(raw: dict, key: str) -> str:
    return next((str(g[0]) for g in raw.get("groups") or [] if isinstance(g, list) and len(g) == 2 and key in (g[1] or [])), "")


# How a family is drawn (the file's ``draw``; detector-positions.js draws it). The plan's cell is the first two
# fields — the first runs east to west; the second north to south on a grid, or names the wall, N or S. The rest
# are the positions of one place: a stack of slots by one field or two, or one of the convention's figures,
# which are drawn for the keys and codes they are named with here.
PLANS = [("grid", "Grid"), ("walls", "Along the walls")]
PLACES = [("", "None"), ("stack", "Stack"), ("crp", "Two halves — unit B1, B2"), ("ceb", "CE boxes — unit B1, B2 · box 01–12"),
          ("cpp", "Patch panels — unit B1, B2 · pp 01, 02"), ("quad", "Quadrants — q NW, NE, SW, SE"),
          ("bundles", "Cable bundles — tray W, E · bun 1–4"), ("cross", "Flanges — fl 1, 2")]
NO_ROWS = "-"   # the form's stack_row for a stack without rows (the file's ``"row": null``); "" is the last field's


def draw_form(draw) -> dict:
    """A family's ``draw`` as the form's five values."""
    d = draw if isinstance(draw, dict) else {}
    st = d.get("stack") if isinstance(d.get("stack"), dict) else {}
    return {"plan": str(d.get("plan") or "grid"), "place": str(d.get("place") or ""), "place_note": str(d.get("placeNote") or ""),
            "stack_row": NO_ROWS if "row" in st and st["row"] is None else str(st.get("row") or ""), "stack_col": str(st.get("col") or "")}


def _draw(old, form: dict, fields: list[dict]) -> tuple[dict, list[str]]:
    """``draw`` with the form's values in it; what the form does not
    reach (``spanW``, ``gapAfter``, a stack's ``both``) stays."""
    draw, errors = (dict(old) if isinstance(old, dict) else {}), []
    was = draw_form(draw)
    f = {k: str(form.get(k, was[k]) or "").strip() for k in was}
    if f["plan"] not in dict(PLANS) or f["place"] not in dict(PLACES):
        return draw, ["That is no way to draw a family."]
    if f["plan"] == "walls" and (len(fields) < 2 or set(fields[1]["options"]) != {"N", "S"}):   # a range is a str: no set of N, S
        errors.append("Along the walls, the second field’s codes are N and S.")
    if f["plan"] != was["plan"] or "plan" in draw:
        draw["plan"] = f["plan"]
    for key, v in (("place", f["place"]), ("placeNote", f["place_note"])):
        draw.pop(key, None)
        if v:
            draw[key] = v
    if f["place"] == "stack":
        sub = [d["key"] for d in fields[2:]]
        st = dict(draw["stack"]) if isinstance(draw.get("stack"), dict) else {}
        for key, v in (("row", f["stack_row"]), ("col", f["stack_col"])):
            st.pop(key, None)
            if v == NO_ROWS and key == "row":
                st[key] = None
            elif v in sub:
                st[key] = v
            elif v:
                errors.append("A stack’s rows and columns are fields after the first two.")
        draw.pop("stack", None)
        if st:
            draw["stack"] = st
    return draw, errors


def put_family(raw: dict, key: str, form: dict, new: bool = False, like: str = "") -> tuple[dict, list[str]]:
    """The file with family ``key`` as the form has it — ``name``,
    ``prefix``, ``group``, ``types`` (type ids, commas or spaces between),
    ``many`` (any item, many to a position: #245),
    ``fields`` (rows, ``parse_fields``), how it is drawn (``plan``,
    ``place``, ``stack_row``, ``stack_col``, ``place_note``: ``_draw``)
    and, for a family with a line-and-bay table, ``table``
    (``parse_table``; the table is every family's that names it).
    A ``new`` family may start as a copy of family ``like``: what the
    form does not reach — its fields' ``alt`` options, its ``short``
    walls, its ``bay`` and the rest of its ``draw`` — comes with it; its
    prefix does not. ``(file, errors)``; with errors the file is unchanged."""
    out, errors = json.loads(json.dumps(raw)), []
    key = (key or "").strip().upper()
    if not _FAM_RX.match(key):
        return raw, ["A family’s code is capital letters and digits, a letter first."]
    if new and key in out["families"]:
        return raw, [f"There is a {key} family already."]
    if not new and key not in out["families"]:
        return raw, [f"There is no {key} family."]
    if new and like and like not in out["families"]:
        return raw, [f"There is no {like} family to start from."]
    fam = out["families"].setdefault(key, json.loads(json.dumps(out["families"][like])) if new and like else {})
    prefix = (form.get("prefix") or "").strip().upper() or key
    if not _PREFIX_RX.match(prefix):
        errors.append("A prefix is capital letters.")
    types = [t for t in re.split(r"[\s,]+", (form.get("types") or "").upper()) if t]
    errors += [f"{t} is no type id — a letter and 11 digits." for t in types if not PTID_RX.match(t)]
    fields, ferr = parse_fields(form.get("fields"), fam.get("fields"))
    errors += ferr
    if not fields and not ferr:
        errors.append("A family needs a field.")
    draw, derr = _draw(fam.get("draw"), form, fields)
    errors += [] if ferr else derr
    bay = fam.get("bay") if isinstance(fam.get("bay"), dict) else None
    if bay and bay.get("table"):
        table, terr = parse_table(form.get("table") or "")
        errors += terr
        out.setdefault("tables", {})[str(bay["table"])] = table
    if errors:
        return raw, errors
    fam.update(name=(form.get("name") or "").strip() or key, types=list(dict.fromkeys(types)), fields=fields)
    fam.pop("many", None)
    if form.get("many"):
        fam["many"] = True
    fam.pop("prefix", None)
    if prefix != key:
        fam["prefix"] = prefix
    if draw or "draw" in fam:
        fam["draw"] = draw
    group = (form.get("group") or "").strip() or group_of(raw, key) or "Other"
    if group != group_of(raw, key):   # moved: off its group, to the end of the other — a group left empty goes
        groups = [[g[0], [k for k in g[1] if k != key]] for g in out.get("groups") or [] if isinstance(g, list) and len(g) == 2]
        there = next((g for g in groups if g[0] == group), None)
        if there is None:
            groups.append(there := [group, []])
        there[1].append(key)
        out["groups"] = [g for g in groups if g[1]]
    return out, []


def drop_family(raw: dict, key: str) -> dict:
    out = json.loads(json.dumps(raw))
    out["families"].pop(key, None)
    out["groups"] = [g for g in ([g[0], [k for k in g[1] if k != key]] for g in out.get("groups") or []
                                 if isinstance(g, list) and len(g) == 2) if g[1]]
    return out


def size(raw: dict) -> int:
    """How many names the file would make, at most, without making them
    — a range is counted by its ends — so that a slip in one ("01-2000000")
    is refused before anything enumerates it."""
    def n(o):
        m = _RANGE_RX.match(o.strip()) if isinstance(o, str) else None
        return max(0, int(m.group(2)) - int(m.group(1)) + 1) if m else len(o) if isinstance(o, dict) else 0
    total = 0
    for f in (raw.get("families") or {}).values():
        k = 1
        for d in (f.get("fields") or []) if isinstance(f, dict) else []:
            k *= max(n(d.get("options")), n(d.get("alt"))) if isinstance(d, dict) else 0
        total += k
    return total


def refusals(raw) -> list[str]:
    """Why the file ``raw`` is no catalogue to save; [] when it is one.
    The editor's Text tab can post anything, so what is not in the file's
    shape is said to be no catalogue, not raised."""
    try:
        if isinstance(raw.get("families"), dict) and size(raw) > MAX_NAMES:
            return [f"This would make {size(raw):,} names — a catalogue holds {MAX_NAMES:,} at most."]
        cat = normalize(raw)
        return problems(cat) if cat else ["This is no catalogue: it needs families."]
    except (AttributeError, KeyError, TypeError, ValueError):
        return ["This is no catalogue: a part of it is not in the file’s shape."]


def generic_names(cat: dict) -> list[str]:
    """Every position any item may take (#245)."""
    return [n for k, f in cat["families"].items() if f["many"] for n in names(cat, k)]


def body(raw: dict) -> dict:
    """The file without the stamp a save adds — what two versions are compared by."""
    return {k: v for k, v in raw.items() if k not in ("updated_by", "updated")}


def change(old: dict, new: dict) -> dict:
    """What a save of the file ``new`` over ``old`` does: the names it
    ``adds`` and ``removes``, in their catalogue's order, and the parts of
    the file that differ (``parts``: family codes, tables, "document",
    "detector", "groups")."""
    a, b = normalize(old), normalize(new)
    was = [n for k in a["families"] for n in names(a, k)]
    now = [n for k in b["families"] for n in names(b, k)]
    was_set, now_set = set(was), set(now)
    parts = [k for k in dict.fromkeys([*old.get("families", {}), *new.get("families", {})])
             if old.get("families", {}).get(k) != new.get("families", {}).get(k)]
    parts += [f"table {k}" for k in dict.fromkeys([*(old.get("tables") or {}), *(new.get("tables") or {})])
              if (old.get("tables") or {}).get(k) != (new.get("tables") or {}).get(k)]
    parts += [k for k in ("document", "detector", "groups") if old.get(k) != new.get(k)]
    return {"adds": [n for n in now if n not in was_set], "removes": [n for n in was if n not in now_set], "parts": parts}


# ---- items (#243) -------------------------------------------------------------

def types_of(cat: dict) -> list[str]:
    """Every component type some family takes, each once."""
    return list(dict.fromkeys(t for f in cat["families"].values() for t in f["types"]))


def families_of(cat: dict, part_type_id: str, generic: bool = False) -> list[str]:
    """The families that take the type; with ``generic``, after them the
    ones any item may be put at (#245)."""
    keys, fams = [k for g in cat["groups"] for k in g[1]], cat["families"]
    own = [k for k in keys if part_type_id in fams[k]["types"]]
    return own + ([k for k in keys if fams[k]["many"] and k not in own] if generic else [])


def detector_of(inst: str, part_type_id: str, generic: bool = False) -> str:
    """The detector type whose catalogue has a family taking this type,
    "" for none — off the local copies, read as stored. With ``generic``,
    failing that, the detector whose catalogue has positions any item may
    take — when one catalogue has them: between two, the type does not
    say which."""
    any_item = []
    for row in DetectorPositions.for_instance(inst).order_by("part_type_id"):
        fams = row.data.get("families") if isinstance(row.data, dict) else None
        fams = [f for f in (fams.values() if isinstance(fams, dict) else []) if isinstance(f, dict)]
        if any(part_type_id in (f.get("types") or []) for f in fams):
            return row.part_type_id
        if any(f.get("many") for f in fams):
            any_item.append(row.part_type_id)
    return any_item[0] if generic and len(any_item) == 1 else ""


def position_of(comp: dict) -> str:
    """The Detector Position an item record's latest Item Specs name; ""
    for none. A listing row carries the same specifications."""
    specs = comp.get("specifications")
    specs = specs[-1] if isinstance(specs, list) and specs else specs
    data = specs.get("DATA") if isinstance(specs, dict) else None
    value = data.get(KEY) if isinstance(data, dict) else None
    return value.strip() if isinstance(value, str) else ""


def where(inst: str, part_ids) -> dict[str, tuple[str, str]]:
    """``{part id: (detector, position)}`` for those of ``part_ids`` the
    who-is-where table has (#256) — the table's word, no HWDB call: what
    was placed in the Explorer or read by a refresh."""
    return {pid: (detector, name) for pid, detector, name in
            DetectorPositionItem.for_instance(inst).filter(part_id__in=list(part_ids))
            .order_by("-detector").values_list("part_id", "detector", "position")}


def held(api, part_type_id: str) -> list[tuple[str, str]]:
    """``[(part id, position)]`` — the type's items whose Specs name a
    position, off its live listing, a page of 500 a call. Raises what the
    client raises, and on a type with more than ``HELD_PAGES`` pages: half
    a type must not pass for the whole."""
    out = []
    for page in range(1, HELD_PAGES + 1):
        body = api._make_request("GET", f"component-types/{part_type_id}/components", params={"page": page, "size": 500})
        rows = body.get("data") or []
        out += [(r["part_id"], position_of(r)) for r in rows if isinstance(r, dict) and r.get("part_id") and position_of(r)]
        if not rows or page >= ((body.get("pagination") or {}).get("pages") or 1):
            return out
    raise ValueError(f"{part_type_id} has more than {HELD_PAGES * 500} items")


def place(inst: str, detector: str, part_id: str, name: str, who: str = "") -> None:
    """The item is at ``name`` now — and nowhere else in this detector."""
    DetectorPositionItem.objects.update_or_create(
        instance=inst, detector=detector, part_id=part_id,
        defaults={"position": name, "part_type_id": part_id.rsplit("-", 1)[0], "set_by": who})


def clear(inst: str, detector: str, part_id: str) -> None:
    DetectorPositionItem.objects.filter(instance=inst, detector=detector, part_id=part_id).delete()


def rebuild(inst: str, detector: str, found: dict, items: dict | None = None) -> None:
    """The table as HWDB has it: ``found`` is ``{type id: held(...)}``; a
    type that could not be read (None) keeps its rows. Rows of types no
    family takes any more go — but for ``items`` (#245), ``{part id:
    position}`` of items of such types (none of ``found``'s) read one by
    one, which sit at positions any item may take: one that names a
    position has its row, one that could not be read (None) keeps the
    row it had."""
    items = items or {}
    rows = DetectorPositionItem.objects.filter(instance=inst, detector=detector)
    (rows.exclude(part_type_id__in=[t for t, got in found.items() if got is None])
         .exclude(part_id__in=[pid for pid, name in items.items() if name is None]).delete())
    DetectorPositionItem.objects.bulk_create(
        [DetectorPositionItem(instance=inst, detector=detector, part_id=pid, position=name, part_type_id=t)
         for t, got in found.items() if got is not None for pid, name in dict(got).items()]
        + [DetectorPositionItem(instance=inst, detector=detector, part_id=pid, position=name, part_type_id=pid.rsplit("-", 1)[0])
           for pid, name in items.items() if name])


def state(cat: dict, inst: str, detector: str) -> dict:
    """Who is where, for the pages: ``held`` ``{position: part id}`` of
    the catalogue's names; ``twice`` the positions more than one item
    names (the first by part id holds it), ``unknown`` the items naming
    what the catalogue does not have; ``many`` ``{position: [part ids]}``
    of the positions any item may take (#245), which are in neither of
    the first two."""
    known = {n: f["many"] for k, f in cat["families"].items() for n in names(cat, k)}
    out = {"held": {}, "twice": {}, "unknown": [], "many": {}}
    for pid, name in (DetectorPositionItem.for_instance(inst).filter(detector=detector)
                      .order_by("part_id").values_list("part_id", "position")):
        if name not in known:
            out["unknown"].append({"part_id": pid, "position": name})
        elif known[name]:
            out["many"].setdefault(name, []).append(pid)
        elif name in out["held"]:
            out["twice"].setdefault(name, [out["held"][name]]).append(pid)
        else:
            out["held"][name] = pid
    return out
