"""The walkthroughs (#276): playable training, recorded from the real pages by the scripts in ``walkthroughs/``.

A recording is a folder of ``settings.WALKTHROUGH_DIR`` named by its topic: ``steps.json`` (title, area, summary,
the steps' words, where each size's clicks are) and a picture a step in ``laptop/`` and ``phone/``. The folder is
the list: a topic shows once it is recorded. Not in the repository, as the pictures change whenever the pages do.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from django.conf import settings

logger = logging.getLogger(__name__)

SIZES = ("laptop", "phone")
# the list's groups, in its order; a topic of another area comes after them
AREAS = ("Getting around", "Items", "Checklists", "Shipping", "Tests and plots", "Production and installation")


def _dir() -> Path:
    return Path(settings.WALKTHROUGH_DIR)


def load(slug: str) -> dict | None:
    """One topic's ``steps.json``, or None: not recorded, or not readable."""
    try:
        return json.loads((_dir() / slug / "steps.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        logger.warning("walkthrough %s: %s", slug, e)
        return None


def picture(slug: str, size: str, step: int) -> Path | None:
    path = _dir() / slug / size / f"{step}.jpg"
    return path if size in SIZES and path.is_file() else None


def listing() -> list[dict]:
    """``[{area, topics: [{slug, order, title, summary, n, chapters: [{name, step}]}]}]``, the areas in their order."""
    groups: dict[str, list] = {a: [] for a in AREAS}
    folders = sorted(_dir().iterdir()) if _dir().is_dir() else []
    for d in folders:
        walk = load(d.name) if d.is_dir() and not d.name.startswith(".") else None     # ".new-…": one being recorded or copied
        if not walk:
            continue
        chapters = {}
        for i, s in enumerate(walk["steps"], 1):
            chapters.setdefault(s["chapter"], i)
        groups.setdefault(walk["area"], []).append({
            "slug": d.name, "order": walk.get("order", 50), "title": walk["title"], "summary": walk["summary"], "n": len(walk["steps"]),
            "chapters": [{"name": c, "step": i} for c, i in chapters.items()] if len(chapters) > 1 else []})
    return [{"area": a, "topics": sorted(t, key=lambda x: x["order"])} for a, t in groups.items() if t]
