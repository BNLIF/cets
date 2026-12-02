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
"""

from __future__ import annotations

import io
import json
import re
from pathlib import Path

from . import production
from .models import DetectorPositions

PTID_RX = production.PTID_RX
SEEDS = {"fd2_vd": "FD2-VD (EDMS 3327126 v1.0)"}   # seed file → what the offer calls it
_SEED_DIR = Path(__file__).parent / "documents" / "detector_positions"
_RANGE_RX = re.compile(r"^(\d+)\s*-\s*(\d+)$")
_HEAD_RX = re.compile(r"^([A-Z]+)(\d)")
_BAY_RX = re.compile(r"^-?([A-Z]\d\d)-?")


def file_name(part_type_id: str) -> str:
    return f"Detector_positions_{part_type_id}.json"


def seed(name: str) -> dict:
    return json.loads((_SEED_DIR / f"{name}.json").read_text())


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


def summary(cat: dict) -> list[dict]:
    """The catalogue for a first look: per group its families with how
    many positions each has and the first of them."""
    out = []
    for label, keys in cat["groups"]:
        rows = []
        for k in keys:
            got = names(cat, k)
            rows.append({"key": k, "name": cat["families"][k]["name"], "prefix": cat["families"][k]["prefix"],
                         "n": len(got), "first": got[0] if got else "", "types": cat["families"][k]["types"]})
        out.append({"label": label, "families": rows})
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
