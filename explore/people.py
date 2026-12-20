"""#274 (Chao 2026-12-19): HWDB's people, kept by the Explorer — "scrape all
user information from HWDB and make a new user table so that we don't need
the HWDB for the users": names for usernames, a list to pick a person from,
and who holds a role without that person being logged in.

The copy is prod's users and the roles each holds, read in two calls
(``GET users``, ``GET roles`` — every role comes with its members), and
each one's flags — active, administrator, architect — a call a person,
so read only when asked for, and put in place of the rows there were. Only the active are listed and offered
(Chao 2026-12-19: "only show active users"); the others stay for their
names, which the pages of what they did still say. It is read with the token of whoever asks
for the refresh: the server has no account of its own in HWDB. It is as old
as its last refresh, so it answers nothing HWDB itself decides — a write to
HWDB is checked there.
"""

import re

from django.db import transaction
from django.db.models import Min
from django.utils import timezone

from .models import HwdbPerson
from .parts import fetch_map

_STEP, _WORKERS, _AGAIN_WORKERS = 200, 20, 4   # the flags: people between two lines of progress, calls at a time, and at the second asking


def _bare(username) -> str:
    return str(username or "").strip().removeprefix("fnal:")


def _flags(record: dict) -> tuple:
    return (record["active"] if isinstance(record.get("active"), bool) else None,
            record.get("administrator") is True, record.get("architect") is True)


def refresh(api, flags=True):
    """Read the people and their roles from HWDB (``api``, a client on
    prod) and replace the copy with them — a generator of the lines of
    progress, the last saying how many were read. The two lists are two
    calls. The flags are a call a person (``GET users/<id>``: the list
    leaves them out), so they are read only when ``flags`` asks (Chao
    2026-12-19: "one for full refresh, and one for the cheap refresh
    without flags"): side by side, some hundreds between two lines, and
    those HWDB did not answer asked once more, a few at a time — it
    resets connections under the first pass's load (74 of 2,082 on prod,
    2026-12-19). A person whose record was not read — none is, without
    ``flags`` — keeps the flags the copy had, or has none known. Anything
    wrong with HWDB's lists raises and leaves the copy as it was — and
    roles that come without their members are wrong: every person would
    read as holding none."""
    users, roles = api.get_users().get("data"), api.get_roles().get("data")
    if not isinstance(users, list) or not users:
        raise ValueError("HWDB gave no list of users.")
    if not isinstance(roles, list) or not any(isinstance(r, dict) and "users" in r for r in roles):
        raise ValueError("HWDB’s roles came without their members.")
    held: dict = {}
    for r in roles:
        for u in (r.get("users") or []) if isinstance(r, dict) and "id" in r else []:
            if isinstance(u, dict):
                held.setdefault(u.get("user_id"), []).append({"id": r["id"], "name": str(r.get("name") or r["id"])})
    users = {u["user_id"]: u for u in users if isinstance(u, dict) and isinstance(u.get("user_id"), int) and u.get("username")}
    yield f"{len(users)} people, {len(roles)} roles" + ("; reading each one’s flags…\n" if flags else ".\n")
    ids, records = list(users), {}

    def read(some, workers):
        records.update(fetch_map(api, lambda client, uid: client.get_user(uid).get("data"), some, workers=workers))

    if flags:
        for i in range(0, len(ids), _STEP):
            read(ids[i:i + _STEP], _WORKERS)
            yield f"{min(i + _STEP, len(ids))} of {len(ids)}\n"
        again = [uid for uid in ids if not isinstance(records.get(uid), dict)]
        if again:
            yield f"{len(again)} not answered; asking once more…\n"
            read(again, _AGAIN_WORKERS)
    before = {p.user_id: (p.active, p.administrator, p.architect) for p in HwdbPerson.objects.all()}
    now, rows, unread = timezone.now(), [], 0
    for uid, u in users.items():
        record = records.get(uid)
        known = _flags(record) if isinstance(record, dict) else before.get(uid, (None, False, False))
        unread += not isinstance(record, dict) and (flags or uid not in before)   # of a full refresh, not read; of the other, new
        rows.append(HwdbPerson(user_id=uid, username=str(u["username"])[:150],
                               full_name=" ".join(str(u.get("full_name") or u["username"]).split())[:200],
                               roles=sorted(held.get(uid, []), key=lambda r: r["name"].lower()),
                               active=known[0], administrator=known[1], architect=known[2], synced_at=now))
    with transaction.atomic():
        HwdbPerson.objects.all().delete()
        HwdbPerson.objects.bulk_create(rows)
    yield (f"{len(rows)} people read from HWDB"
           + (f"; the flags of {unread} could not be read" if flags and unread else f"; {unread} new, their flags not read" if unread else "") + ".\n")


def refresh_one(api, user_id: int) -> HwdbPerson | None:
    """Read one person again (Chao 2026-12-19: "a button on each row that
    only refresh for that person") — their own record, a call: the name,
    the roles and the flags. None for one the copy has not; a record HWDB
    does not give raises, and the row stays."""
    person = HwdbPerson.objects.filter(user_id=user_id).first()
    if person is None:
        return None
    record = api.get_user(user_id).get("data")
    if not isinstance(record, dict) or record.get("user_id") != user_id:
        raise ValueError("HWDB gave no record of this person.")
    person.username = str(record.get("username") or person.username)[:150]
    person.full_name = " ".join(str(record.get("full_name") or person.username).split())[:200]
    person.roles = sorted(({"id": r["id"], "name": str(r.get("name") or r["id"])} for r in record.get("roles") or []
                           if isinstance(r, dict) and "id" in r), key=lambda r: r["name"].lower())
    person.active, person.administrator, person.architect = _flags(record)
    person.synced_at = timezone.now()
    person.save()
    return person


def synced_at():
    """When the copy was last refreshed whole — its oldest row's time, a
    person read again alone being newer; None when it never was."""
    return HwdbPerson.objects.aggregate(at=Min("synced_at"))["at"]


def _active():
    return HwdbPerson.objects.exclude(active=False)   # all but the known inactive


def names() -> dict:
    """Username → full name, for everyone in the copy — the inactive too:
    what one of them did still says who."""
    return dict(HwdbPerson.objects.values_list("username", "full_name"))


def offered() -> list[list[str]]:
    """The people to pick one from: ``[username, full name]`` of the
    active, by name."""
    return [list(p) for p in _active().values_list("username", "full_name")]


def name_of(username, among: dict) -> str:
    """The person's full name; the username as it is for one not in the
    copy — a name typed as an issue's responsible, a login HWDB has not."""
    return among.get(_bare(username)) or str(username or "")


def initials(name) -> str:
    """Two letters for a person's mark: of the first and the last word of
    a name, of the start of a single word."""
    words = str(name or "").split()
    return (words[0][0] + words[-1][0] if len(words) > 1 else "".join(words)[:2]).upper()


def roles_of(username) -> list[str] | None:
    """The names of the roles the person holds, as of the last refresh;
    None for one not in the copy, or inactive in it."""
    person = _active().filter(username=_bare(username)).first() if _bare(username) else None
    return None if person is None else [r["name"] for r in person.roles]


def administrator(username) -> bool:
    """Whether the copy has the person as an active HWDB administrator."""
    return bool(_bare(username)) and _active().filter(username=_bare(username), administrator=True).exists()


def label(username, among: dict) -> str:
    """What the list to pick from offers and shows for a person: "Full
    Name (username)"."""
    u = _bare(username)
    return f"{among[u]} ({u})" if u in among else str(username or "")


def username_of(text, among: dict) -> str:
    """The username the typed or picked text stands for: a username, a
    ``label``, or a full name that is one person's alone. Anything else —
    a name that is nobody's, or two people's — is returned as typed."""
    text = " ".join(str(text or "").split())
    if text in among:
        return text
    picked = re.fullmatch(r".*\(([^()\s]+)\)", text)
    if picked and picked.group(1) in among:
        return picked.group(1)
    same = [u for u, name in among.items() if name.lower() == text.lower()]
    return same[0] if len(same) == 1 and text else text


def flags_of(person: HwdbPerson) -> list[str]:
    return [word for word, on in (("administrator", person.administrator), ("architect", person.architect),
                                  ("flags not read", person.active is None)) if on]


def listing(text="", role="", flag="") -> dict:
    """The People page: the active people whose name, username, roles or
    flags have every word of ``text`` — so "coordinator" finds the
    coordinators — who hold ``role`` (a role's name) and have ``flag``
    (one of ``flags_of``'s words), by name, each with its ``flags`` in
    words; every role they hold and every flag they have, with how many;
    and how many inactive are left out."""
    people = list(_active())
    count, flagged = {}, {}
    for p in people:
        p.flags = flags_of(p)
        for r in p.roles:
            count[r["name"]] = count.get(r["name"], 0) + 1
        for f in p.flags:
            flagged[f] = flagged.get(f, 0) + 1
    words = text.lower().split()
    rows = [p for p in people
            if all(w in " ".join([p.full_name, p.username, *(r["name"] for r in p.roles), *p.flags]).lower() for w in words)
            and (not role or any(r["name"] == role for r in p.roles)) and (not flag or flag in p.flags)]
    return {"rows": rows, "n": len(people), "n_inactive": HwdbPerson.objects.filter(active=False).count(),
            "roles": sorted(count.items(), key=lambda kv: kv[0].lower()), "flags": sorted(flagged.items())}
