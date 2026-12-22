"""Fetch the examples of the walkthroughs from HWDB's dev, so the pictures show real types, positions and items (#276).

    python -m walkthroughs.snapshot

Prints a sign-in link, waits for it, reads what ``TYPES`` and ``ITEMS`` name, and writes one file,
``tmp/walkthroughs-hwdb.json`` (not in the repository). Only reads: the client below refuses anything else. The
sign-in is used once and not kept. People's names, usernames and email addresses are replaced before the file is
written. Run it again when a topic needs something new.
"""
import itertools
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import local

FILE = Path("tmp/walkthroughs-hwdb.json")
WAIT = 600          # seconds for the sign-in

# each type: its record, positions, tests, files, and the first page of its items
TYPES = """D00599800001 D00599800002 D00599800003 D00599800004 D00599800006 D00599800007 D00599800008 D00599800012 D00599800020
D00599800025 D00599800027 D00599800033 D00599800034 D08120200001 D08100400001 D08100100001 D08100100004 D08100200001 D08100300001
D08104200001 D08104300001 D08101700001 D00400300001 Z00100100065 Z00100300001 Z00100300029 Z00100300032 Z00100300033 Z00100300037
Z00100300041 Z00100300042 Z00100300057 Z00100300059 Z00100300064 Z00100300065 Z00100300072 Z00100300073 Z00100300082 Z00100300084
Z00100300085 Z00100300088 Z00100300101 Z00100400001 Z00100400005 Z00100400006 Z00100400007 Z00100400008 Z00100600001 Z00100600002
Z00100600003 Z00100600004 Z00100600005""".split()
# items read whole (record, contents, places, files, tests, what holds them), and the records of what is in them
ITEMS = """D08100400001-00021 D08100400001-00022 D08100400001-00141 D08100400001-00142 D08100400001-00163 D00599800007-00128
D00599800007-00152 D00599800007-00155 D00599800007-00159 D08120200001-00001 Z00100300037-00005 Z00100300064-00001
Z00100300072-00001 Z00100300041-00149 Z00100300101-00001 Z00100300085-00001 Z00100400001-00001""".split()
A_FEW = 4           # besides, this many of the newest items of every type
PEOPLE = ("Robin Example", "Jo Example", "Lee Example", "Kim Example", "Alex Example", "Max Example")


def main():
    import django
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "cets.settings")
    django.setup()
    from django.conf import settings
    from hwdb.fnal import flow

    started = flow.start()
    print(f"\nSign in here with your FNAL account:\n\n  {started.auth_url}\n\nWaiting…", flush=True)
    every = int(started.poll_body.get("poll_interval") or 5)
    for _ in range(WAIT // every):
        time.sleep(every)
        result = flow.poll(started.poll_body)
        if result.outcome == "complete":
            break
        if result.outcome == "slow_down":
            time.sleep(every)
    else:
        sys.exit("Nobody signed in. Run it again.")
    login = flow.complete(result.auth)
    if login.refresh_token:
        flow.store_refresh_token(login.vault_token, login.credkey, login.refresh_token)
    bearer = flow.mint_bearer(login.vault_token, login.credkey)
    data = fetch(settings.HWDB_PROFILES["dev"]["api"], bearer)
    write(data)


def fetch(url, bearer):
    from hwdb.api_client import FnalDbApiClient

    got = {"replies": {}, "files": {}}
    failed = []

    class Reader(FnalDbApiClient):
        """Keeps every reply by its path. No writes."""

        def _make_request(self, method, endpoint, data=None, params=None, v2=False):
            if method != "GET":
                raise RuntimeError("the snapshot only reads")
            body = super()._make_request(method, endpoint, params=params, v2=v2)
            key = endpoint + ("?" + "&".join(f"{k}={v}" for k, v in sorted(params.items())) if params else "")
            got["replies"][key] = body
            return body

    mine = local()

    def each(work, things):
        def run(x):
            if not hasattr(mine, "client"):
                mine.client = Reader(url, bearer)
            try:
                return work(mine.client, x)
            except Exception as e:  # noqa: BLE001 — one that HWDB does not answer is told, the rest go on
                failed.append(f"{x}: {type(e).__name__} {str(e)[:120]}")
        with ThreadPoolExecutor(8) as pool:
            return list(pool.map(run, things))

    def files(client, rows):
        for r in rows or []:        # the schemas and tables, not the photos
            if str(r.get("image_name") or "").lower().endswith(".json"):
                got["files"][str(r["image_id"])] = client.get_image_response(r["image_id"]).text

    def read_type(client, t):
        client.get_component_type(t)
        client.get_test_types(t)
        files(client, client.get_component_type_images(t).get("data"))
        rows = client._make_request("GET", f"component-types/{t}/components", params={"page": 1, "size": 100}).get("data") or []
        return sorted((r["part_id"] for r in rows if r.get("part_id")), reverse=True)[:A_FEW]

    def read_item(client, pid):
        client.get_component(pid)
        client.get_locations(pid)
        client.get_images(pid)
        client.get_tests(pid)
        client.get_container(pid)
        return [r["part_id"].split(".")[0] for r in client.get_subcomponents(pid).get("data") or [] if r.get("part_id")]

    newest = each(read_type, TYPES)
    pids = list(dict.fromkeys(ITEMS + [p for few in newest for p in few or []]))
    print(f"{len(TYPES)} types read, {len(pids)} items to read", flush=True)
    inside = {p for few in each(read_item, pids) for p in few or []} - set(pids)
    each(lambda client, p: client.get_component(p), sorted(inside))
    each(lambda client, _: (client.get_institutions(), client.get_roles()), [0])
    print(f"{len(got['replies'])} replies, {len(got['files'])} files, {len(failed)} not answered")
    for f in failed[:20]:
        print("  ", f)
    return got


def write(got):
    from explore.models import HwdbPerson
    text = anonymous(got, HwdbPerson.objects.values_list("username", "full_name"))
    FILE.parent.mkdir(exist_ok=True)
    FILE.write_text(json.dumps(text, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"written to {FILE}")


def anonymous(got, known=()):
    """``got`` with made-up people: whoever a record names as its creator, and any known person's name, username
    or email address in the texts. What the hardware is called stays as it is."""
    for role in got["replies"].get("roles", {}).get("data") or []:
        role.pop("users", None)     # who holds which role is nobody's example
    names = itertools.cycle(PEOPLE)
    made_up = {}
    by_name = {" ".join(full.lower().split()): user.lower() for user, full in known if user and full}

    def alias(full):
        key = " ".join(full.lower().split())
        if full in PEOPLE:          # cleaned before
            return full
        if key not in made_up:
            made_up[key] = next(names)
        return made_up[key]

    creators = set()            # usernames of those the records name: also inside file names, where they stand between "_"

    def people(x):
        if isinstance(x, list):
            for v in x:
                people(v)
        elif isinstance(x, dict):
            for k, v in x.items():
                if k in ("creator", "created_by", "updated_by"):
                    full = v.get("name") if isinstance(v, dict) else v
                    if isinstance(full, str) and full.strip():
                        alias(full)
                        user = (v.get("username") if isinstance(v, dict) else None) or by_name.get(" ".join(full.lower().split()))
                        if user and full not in PEOPLE:
                            creators.add(user.lower())
                            made_up.setdefault(user.lower(), alias(full))
                people(v)
    people(got["replies"])
    for user, full in known:
        if full and " " in full.strip():        # one word alone could be a thing's name
            alias(full)

    def pattern(words, edge):
        words = sorted(words, key=len, reverse=True)
        return re.compile(rf"(?<!{edge})(?:" + "|".join(map(re.escape, words)) + rf")(?!{edge})", re.I) if words else None
    full_name = pattern([k for k in made_up if " " in k], r"[\w]")
    username = pattern([u for u in creators if len(u) > 2], r"[A-Za-z0-9]")
    email = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
    HARDWARE = {"type_name", "functional_position", "component_type", "connectors", "part_id", "part_type_id"}

    def text(x):
        x = email.sub("someone@example.org", x)
        x = full_name.sub(lambda m: made_up[" ".join(m.group(0).lower().split())], x) if full_name else x
        return username.sub(lambda m: made_up[m.group(0).lower()].split()[0].lower(), x) if username else x

    def clean(x):
        if isinstance(x, dict):
            return {k: v if k in HARDWARE or k == "full_name" and "part_type_id" in x else clean(v) for k, v in x.items()}
        if isinstance(x, list):
            return [clean(v) for v in x]
        return text(x) if isinstance(x, str) else x
    return {"replies": clean(got["replies"]), "files": clean(got["files"])}


if __name__ == "__main__":
    main()
