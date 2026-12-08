"""A type's Item Specs template, version by version (#260).

HWDB keeps every version of a type's spec template — ``properties.
specifications`` of ``GET component-types/<id>?history=true``, each with
``version``, ``created``, ``creator`` and the ``datasheet`` — and makes one
for every type PATCH that carries ``properties``, changed or not (dev
2026-12-08). Its own SPECS LOG shows each version whole, so a reader has to
compare two by eye to learn whether anything changed (Hajime 2026-12-08, of
the versions the coordinator roles' PATCHes left). Here each version is set
against the one before it.
"""
import json


def _show(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def changes(before, after, path: str = "") -> list[dict]:
    """What turned the template ``before`` into ``after``: a row per key
    added, removed or changed — ``{"kind", "path", "old", "new"}``, the
    values as JSON text. Objects on both sides are gone into, the path
    joined with " › "; anything else, a list too, is compared whole."""
    if not (isinstance(before, dict) and isinstance(after, dict)):
        return [] if before == after else [
            {"kind": "changed", "path": path, "old": _show(before), "new": _show(after)}]
    rows = []
    for key in before:
        at = f"{path} › {key}" if path else str(key)
        if key not in after:
            rows.append({"kind": "removed", "path": at, "old": _show(before[key]), "new": ""})
        else:
            rows += changes(before[key], after[key], at)
    for key in after:
        if key not in before:
            rows.append({"kind": "added", "path": f"{path} › {key}" if path else str(key),
                         "old": "", "new": _show(after[key])})
    return rows


def versions(specs) -> list[dict]:
    """The page's rows, newest first, from the record's list of versions:
    ``what`` is "first", "same" (the template of the version before),
    "order" (the same keys and values in another order) or "changed", with
    its ``changes``; ``template`` is the version's own, as indented JSON."""
    rows, before = [], None
    for i, spec in enumerate(sorted((s for s in specs or [] if isinstance(s, dict)),
                                    key=lambda s: s.get("version") or 0)):
        sheet = spec.get("datasheet")
        diff = changes(before, sheet) if i else []
        what = ("first" if not i else "changed" if diff
                else "same" if _show(before) == _show(sheet) else "order")
        creator = spec.get("creator")
        rows.append({
            "version": spec.get("version"),
            "created": str(spec.get("created") or ""),
            "creator": (creator.get("name") if isinstance(creator, dict) else creator) or "",
            "what": what, "changes": diff,
            "template": json.dumps(sheet, indent=2, ensure_ascii=False),
        })
        before = sheet
    return rows[::-1]
