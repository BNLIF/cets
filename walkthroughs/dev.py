"""HWDB's dev as the topics see it (#276): real types and items out of the snapshot, and the reader's own practice
items beside them. What a page writes is what it reads back; nothing leaves this machine.

Nothing here is invented about what exists: a type, a position or an item the snapshot does not hold raises
``NotInSnapshot``, and the recording fails. Add it to snapshot.py and fetch again. What a topic writes to is a
practice item, made by ``own`` with a PID from 90001 up, which HWDB does not have.
"""
import copy
import functools
import json
import re
import sqlite3
import threading
from types import SimpleNamespace

from django.apps import apps
from django.conf import settings
from django.utils import timezone

from explore.checklistforms import STATUS_OPTIONS
from explore.models import HierarchyNode, HierarchySyncState, HwdbComponentEvent
from hwdb.api_client import FnalDbApiClient
from walkthroughs.snapshot import FILE, PEOPLE
from walkthroughs.steps import day

STATUS = {o["value"]: o["label"] for o in STATUS_OPTIONS}
PASSED, WAITING, UNKNOWN = 120, 110, 0
ME = {"id": 1, "name": "Sam Trainee", "username": "trainee"}
OWN = 90001


class NotInSnapshot(AssertionError):
    pass


@functools.lru_cache
def snapshot():
    path = settings.BASE_DIR / FILE
    if not path.exists():
        raise NotInSnapshot(f"{path} is missing: python -m walkthroughs.snapshot")
    return json.loads(path.read_text(encoding="utf-8"))


def real(key):
    """A real reply of dev, by its path."""
    try:
        return copy.deepcopy(snapshot()["replies"][key])
    except KeyError:
        raise NotInSnapshot(f"{key} is not in the snapshot") from None


def type_of(pid):
    return pid.split(".")[0].rsplit("-", 1)[0]


class Dev(FnalDbApiClient):
    """The client the views get. Reads: the snapshot under what this recording wrote. ``me``: the reader's role
    names, all of dev's unless given."""

    def __init__(self, me=None):
        super().__init__("https://dev.example.org/api/v1", "none")
        self.types, self.items, self.files, self.made = {}, {}, {}, []
        self._ids = iter(range(900001, 990000))
        self._lock = threading.RLock()
        roles = [{"id": r["id"], "name": r["name"]} for r in real("roles")["data"]]
        self.me = {**ME, "full_name": ME["name"], "email": "sam@example.org", "active": True, "administrator": True,
                   "architect": True, "affiliation": "Brookhaven National Laboratory",
                   "roles": [r for r in roles if me is None or r["name"] in me]}

    # ---- what the topics use ----
    def own(self, type_id, n=1, first=OWN, serial="", status=PASSED, contents=None, specs=None, at=128, qc=None, **more):
        """``n`` practice items of a real type, made by the reader: their PIDs. ``qc``: both QA/QC flags, by
        default set when the status is passed."""
        pids = [f"{type_id}-{i:05d}" for i in range(first, first + n)]
        for i, pid in enumerate(pids):
            self._new(pid, {"serial_number": serial.format(i + 1), "institution": {"id": at}, "status": {"id": status},
                            "certified_qaqc": (status == PASSED) if qc is None else qc,
                            "qaqc_uploaded": (status == PASSED) if qc is None else qc,
                            "specifications": specs, **more}, created=day(-6), enabled=True)
            if at:
                self.items[pid]["locations"] = [self._place(at, day(-6))]
                self.items[pid]["record"]["location"] = self._institution(at)["name"]
        for position, pid in (contents or {}).items():
            self._link(pids[0], position, pid)
        return pids

    def attach(self, pid, name, content=b"", comments="", by=None, when=None):
        """A file on an item, as if put there before."""
        return self._file(self.item(pid)["images"], name, content, comments, by, when)

    def attach_to_type(self, t, name, content, comments="", by=None, when=None):
        return self._file(self.type(t)["images"], name, content, comments, by, when)

    def tested(self, pid, test, data, comments="", when=None):
        """A test record on a practice item, as if posted before."""
        self._test(pid, {"test_type": test, "test_data": data, "comments": comments})
        if when:
            self.item(pid)["tests"][0]["created"] = when

    def newest(self, t, name):
        """The newest file of that name on a type, read."""
        row = max((r for r in self.type(t)["images"] if r["image_name"] == name), key=lambda r: r["created"])
        return json.loads(self.files[str(row["image_id"])])

    # ---- the store ----
    def type(self, t):
        with self._lock:
            if t not in self.types:
                key = f"component-types/{t}"
                rows = real(f"{key}/components?page=1&size=100")
                self.types[t] = {"record": real(key)["data"], "tests": real(f"{key}/test-types")["data"],
                                 "images": real(f"{key}/images")["data"], "rows": rows["data"],
                                 "total": (rows.get("pagination") or {}).get("total") or len(rows["data"])}
            return self.types[t]

    def item(self, pid):
        """One item with all there is about it. An item the snapshot only lists, or has only the record of, has
        no contents to show: asked for them it raises."""
        with self._lock:
            if pid not in self.items:
                key = f"components/{pid}"
                self.items[pid] = {"record": real(key)["data"], **{
                    e: real(f"{key}/{e}")["data"] for e in ("subcomponents", "locations", "images", "tests", "container")}}
            return self.items[pid]

    def record(self, pid):
        if pid in self.items:
            return self.items[pid]["record"]
        return real(f"components/{pid}")["data"]

    def _new(self, pid, given, created=None, enabled=False):
        t = type_of(pid)
        kind = self.type(t)["record"]
        maker = (given.get("manufacturer") or {}).get("id")
        spec = given.get("specifications")
        if spec is None:
            spec = ((kind.get("properties") or {}).get("specifications") or [{}])[-1].get("datasheet") or {}
        rec = {"part_id": pid, "component_id": next(self._ids), "category": kind.get("category"), "batch": None,
               "component_type": {"name": kind["full_name"].rsplit(".", 1)[-1], "part_type_id": t},
               "serial_number": given.get("serial_number") or "", "comments": given.get("comments") or "",
               "country_code": given.get("country_code") or "US", "institution": self._institution((given.get("institution") or {}).get("id")),
               "manufacturer": next((m for m in kind.get("manufacturers") or [] if m["id"] == maker), None),
               "status": self._status(given.get("status") or {"id": UNKNOWN}), "location": None, "parent_part_id": None,
               "certified_qaqc": bool(given.get("certified_qaqc")), "qaqc_uploaded": bool(given.get("qaqc_uploaded")),
               "is_installed": bool(given.get("is_installed")), "enabled": enabled, "created": created or day(0, "09:00"),
               "updated": created or day(0, "09:00"), "creator": dict(ME),
               "specifications": spec if isinstance(spec, list) else [copy.deepcopy(spec)]}
        self.items[pid] = {"record": rec, "subcomponents": [], "locations": [], "images": [], "tests": [], "container": []}
        self.made.append(pid)
        return rec

    @staticmethod
    def _institution(i):
        if i is None:
            return None
        row = next((r for r in real("institutions")["data"] if r["id"] == i), None)
        if row is None:
            raise NotInSnapshot(f"institution {i}")
        return {"id": row["id"], "name": row["name"]}

    @staticmethod
    def _status(s):
        i = int(s["id"])
        return {"id": i, "name": STATUS.get(i) or s.get("name")}

    def _place(self, institution, arrived, comments=""):
        return {"location": self._institution(institution), "arrived": arrived, "creator": ME["name"], "comments": comments or "",
                "created": arrived}

    def _file(self, rows, name, content, comments="", by=None, when=None):
        iid = str(next(self._ids))
        self.files[iid] = content if isinstance(content, bytes) else json.dumps(content).encode()
        rows.append({"image_id": iid, "image_name": name, "comments": comments, "created": when or timezone.now().isoformat(),
                     "creator": {"id": 2, "name": by, "username": by.split()[0].lower()} if by else dict(ME)})
        return iid

    def _link(self, pid, position, child):
        """``child`` (a PID, a cable's ``PID.END:n``, or None) into a position of ``pid``, both sides."""
        box = self.item(pid)
        accepts = (self.type(type_of(pid))["record"].get("connectors") or {})
        if position not in accepts:
            raise NotInSnapshot(f"{type_of(pid)} has no position “{position}”")
        for old in [s for s in box["subcomponents"] if s.get("functional_position") == position and s.get("operation") != "unmount"]:
            box["subcomponents"].remove(old)
            base = old["part_id"].split(".")[0]
            if base in self.items:
                self.items[base]["container"] = []
                self.items[base]["record"]["parent_part_id"] = None
        if child is None:
            return
        base = child.split(".")[0]
        if accepts[position] and type_of(base) not in str(accepts[position]).split(","):
            raise NotInSnapshot(f"“{position}” of {type_of(pid)} takes {accepts[position]}, not {base}")
        rec = self.record(base)
        box["subcomponents"].append({"part_id": child, "type_name": self.type_name(type_of(base)), "functional_position": position,
                                     "operation": "mount", "created": timezone.now().isoformat(), "creator": ME["name"]})
        inside = self.items.get(base)
        if inside and "." not in child:
            rec["parent_part_id"] = pid
            inside["container"] = [{"part_id": base, "operation": "mount", "functional_position": position, "created": timezone.now().isoformat(),
                                    "container": {"part_id": pid, "component_type": {"name": self.type_name(type_of(pid)), "part_type_id": type_of(pid)}}}]
        elif inside:            # a cable's own rows name its connector
            inside["subcomponents"].append({"part_id": f"{pid}.{position}", "type_name": self.type_name(type_of(pid)),
                                            "cable_connector": child.split(".", 1)[1], "operation": "mount"})

    @staticmethod
    def type_name(t):
        return real(f"component-types/{t}")["data"]["full_name"].rsplit(".", 1)[-1]

    def listing(self, t, params=None):
        """A type's items as its listing gives them: the practice ones, then the real first page."""
        kind = self.type(t)
        own = [self.items[p]["record"] for p in reversed(self.made) if type_of(p) == t]
        rows = own + [self.items[r["part_id"]]["record"] if r["part_id"] in self.items else r for r in kind["rows"]]
        p = params or {}
        if str(p.get("enabled")).lower() == "false":
            rows = [r for r in rows if r.get("enabled") is False]
        if p.get("serial_number") is not None:
            rows = [r for r in rows if r.get("serial_number") == p["serial_number"]]
        return {"status": "OK", "data": copy.deepcopy(rows) if int(p.get("page") or 1) == 1 else [],
                "pagination": {"page": 1, "pages": 1, "total": kind["total"] + len(own)}}

    # ---- the wire ----
    def _make_request(self, method, endpoint, data=None, params=None, v2=False):
        with self._lock:
            return self._answer(method, endpoint.strip("/"), copy.deepcopy(data), params)

    def _answer(self, method, path, data, params):
        ok = {"status": "OK", "data": "Updated"}
        if method == "GET" and path == "users/whoami":
            return {"status": "OK", "data": copy.deepcopy(self.me)}
        if m := re.fullmatch(r"component-types/(\w{12})(?:/(.+))?", path):
            t, what = m[1], m[2]
            kind = self.type(t)
            if method == "GET" and what in (None, "test-types", "images"):
                return {"status": "OK", "data": copy.deepcopy(kind[{None: "record", "test-types": "tests", "images": "images"}[what]])}
            if method == "GET" and what == "components":
                return self.listing(t, params)
            if method == "POST" and what == "components":
                number = 1 + max([kind["total"]] + [int(p[-5:]) for p in self.made if type_of(p) == t and int(p[-5:]) < OWN])
                rec = self._new(f"{t}-{number:05d}", data)
                for position, pid in (data.get("subcomponents") or {}).items():
                    self._link(rec["part_id"], position, pid)
                return {"status": "OK", "part_id": rec["part_id"], "component_id": rec["component_id"], "data": "Created"}
            if method == "PATCH" and what == "bulk-update":
                for row in data["data"]:
                    self._change(row["part_id"], row)
                return ok
            if method == "POST" and what == "test-types":
                kind["tests"].append({"id": next(self._ids), "name": data["name"], "comments": data.get("comments") or "",
                                      "created": day(0), "creator": dict(ME), "specifications": data.get("specifications")})
                return {**ok, "test_type_id": kind["tests"][-1]["id"]}
            if method in ("PATCH", "PUT") and what == "connectors":
                new = {k: ",".join(v) if isinstance(v, list) else v for k, v in data["connectors"].items()}
                kind["record"]["connectors"] = new if method == "PUT" else {**kind["record"]["connectors"], **new}
                return ok
            if method == "PATCH" and what is None:
                if "connectors" in data:
                    kind["record"]["connectors"] = data["connectors"]
                return ok
        if m := re.fullmatch(r"components/([\w-]+)(?:/(.+))?", path):
            pid, what = m[1], m[2]
            if method == "GET" and what is None:
                return {"status": "OK", "data": copy.deepcopy(self.record(pid))}
            if method == "GET" and what in ("subcomponents", "locations", "images", "container"):
                return {"status": "OK", "data": copy.deepcopy(self.item(pid)[what])}
            if method == "GET" and what == "status":
                return {"status": "OK", "data": self.record(pid)["status"]}
            if method == "GET" and what.startswith("tests"):
                rows, test = self.item(pid)["tests"], what.partition("/")[2]
                rows = [r for r in rows if not test or test in (str(r["test_type"]["id"]), r["test_type"]["name"])]
                if not test:            # the listing: the newest of each
                    rows = list({r["test_type"]["name"]: r for r in reversed(rows)}.values())
                return {"status": "OK", "data": copy.deepcopy(rows)}
            if pid not in self.made:
                raise NotInSnapshot(f"a topic writes to {pid}, a real item: use one of the reader's own (Dev.own)")
            if method == "PATCH" and what in (None, "enable"):
                self._change(pid, {**data, "enabled": True} if what else data)
                return ok
            if method == "PATCH" and what == "subcomponents":
                before = {s["functional_position"]: s["part_id"] for s in self.item(pid)["subcomponents"] if s.get("operation") != "unmount"}
                for position, child in data["subcomponents"].items():
                    if before.get(position) != child:
                        self._link(pid, position, child)
                return ok
            if method == "POST" and what == "locations":
                self.item(pid)["locations"].insert(0, self._place(data["location"]["id"], data["arrived"], data.get("comments")))
                self.items[pid]["record"]["location"] = self._institution(data["location"]["id"])["name"]
                return ok
            if method == "POST" and what == "tests":
                return self._test(pid, data)
        if method == "GET":
            return real(path + ("?" + "&".join(f"{k}={v}" for k, v in sorted(params.items())) if params else ""))
        raise NotImplementedError(f"the stand-in has no {method} {path}")

    def _change(self, pid, row):
        if pid not in self.made:
            raise NotInSnapshot(f"a topic writes to {pid}, a real item: use one of the reader's own (Dev.own)")
        rec = self.items[pid]["record"]
        for k in ("serial_number", "comments", "certified_qaqc", "qaqc_uploaded", "is_installed", "enabled"):
            if k in row and row[k] is not None:
                rec[k] = row[k]
        if row.get("status"):
            rec["status"] = self._status(row["status"])
        if row.get("manufacturer"):
            rec["manufacturer"] = next((m for m in self.type(type_of(pid))["record"]["manufacturers"] if m["id"] == row["manufacturer"]["id"]), None)
        if row.get("specifications"):
            spec = row["specifications"]
            rec["specifications"] = spec if isinstance(spec, list) else [spec]

    def _test(self, pid, data):
        t = next((x for x in self.type(type_of(pid))["tests"] if x["name"] == data["test_type"]), None)
        if t is None:
            raise NotInSnapshot(f"{type_of(pid)} has no test “{data['test_type']}”")
        rows = self.item(pid)["tests"]
        rows.insert(0, {"id": next(self._ids), "created": timezone.now().isoformat(), "test_data": data["test_data"],
                        "comments": data.get("comments") or "", "creator": dict(ME), "test_type": {"id": t["id"], "name": t["name"]}})
        return {"status": "OK", "data": "Created", "test_id": rows[0]["id"]}

    # ---- files ----
    def post_component_image(self, pid, fileobj, filename, comments="", content_type=None):
        if pid not in self.made:
            raise NotInSnapshot(f"a topic writes to {pid}, a real item")
        return {"status": "OK", "image_id": self.attach(pid, filename, fileobj.read(), comments)}

    def post_component_type_image(self, t, fileobj, filename, comments="", content_type=None, production=None):
        body = fileobj if isinstance(fileobj, (bytes, dict, list)) else fileobj.read()
        return {"status": "OK", "image_id": self.attach_to_type(t, filename, body if isinstance(body, bytes) else str(body).encode(), comments)}

    def get_image_response(self, image_id):
        body = self.files.get(str(image_id))
        if body is None:
            text = snapshot()["files"].get(str(image_id))
            if text is None:
                raise NotInSnapshot(f"file {image_id} is not in the snapshot")
            body = text.encode()
        kind = "image/jpeg" if body[:2] == b"\xff\xd8" else "application/pdf" if body[:4] == b"%PDF" else "application/json"
        return SimpleNamespace(content=body, text=body.decode("utf-8", "replace"), headers={"Content-Type": kind}, status_code=200,
                               ok=True, json=lambda: json.loads(body), iter_content=lambda *a, **k: iter([body]))

    def get_qrcode_response(self, pid):
        raise RuntimeError("the stand-in draws no QR code")     # the callers do without


# ---- the Explorer's own rows ----
def _local():
    """The local database, read only: the Explorer's copy of dev as last synced here."""
    path = settings.BASE_DIR / "db.sqlite3"
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db


@functools.lru_cache
def _creators():
    """{PID: the made-up name the snapshot gives its creator}, so the lists and the item's page agree."""
    out = {}
    for key, reply in snapshot()["replies"].items():
        rows = reply.get("data")
        for r in rows if isinstance(rows, list) else [rows]:
            if isinstance(r, dict) and r.get("part_id") and isinstance(r.get("creator"), dict) and "/tests" not in key:
                out.setdefault(r["part_id"], r["creator"].get("name"))
    return out


def copy_rows(model, where, args=(), limit=None, change=None):
    """Rows of the local copy into the recording's database, as they are but for people's names."""
    model = apps.get_model("explore", model) if isinstance(model, str) else model
    fields = {f.attname: f for f in model._meta.concrete_fields if f.attname not in ("id", "parent_id")}
    rows = []
    with _local() as db:
        for r in db.execute(f"select * from {model._meta.db_table} where {where}" + (f" limit {limit}" if limit else ""), args):
            v = {n: f.from_db_value(r[f.column], None, _SQLITE) if hasattr(f, "from_db_value") and r[f.column] is not None
                 else f.to_python(r[f.column]) for n, f in fields.items()}
            if "operator" in str(v.get("path") or "").lower():     # test values that are people's names
                continue
            for n in ("created_by", "updated_by", "set_by"):
                if v.get(n):
                    v[n] = (n == "created_by" and _creators().get(v.get("part_id"))) or PEOPLE[sum(map(ord, str(v[n]))) % len(PEOPLE)]
            for n, x in v.items():
                if hasattr(x, "tzinfo") and x.tzinfo is None and x is not None:
                    v[n] = timezone.make_aware(x, timezone.get_default_timezone())
            rows.append(model(**{**v, **(change or {})}))
    return model.objects.bulk_create(rows, batch_size=500)


class _SQLITE:          # what a JSONField's from_db_value asks of its connection
    vendor = "sqlite"
    features = SimpleNamespace(has_native_json_field=False)


def tree(instance="dev"):
    """The whole hierarchy of the instance as the Explorer has it, with every real name, id and count."""
    now = timezone.now()
    nodes = copy_rows(HierarchyNode, "instance = ?", (instance,), change={
        "tests_synced_at": now, "shipments_synced_at": now, "structure_synced_at": now})
    top = {(n.project, n.system_id): n for n in HierarchyNode.objects.filter(instance=instance, level=HierarchyNode.LEVEL_SYSTEM)}
    sub = {(n.project, n.system_id, n.subsystem_id): n for n in HierarchyNode.objects.filter(instance=instance, level=HierarchyNode.LEVEL_SUBSYSTEM)}
    children = list(HierarchyNode.objects.filter(instance=instance).exclude(level=HierarchyNode.LEVEL_SYSTEM))
    for n in children:
        n.parent = top.get((n.project, n.system_id)) if n.level == HierarchyNode.LEVEL_SUBSYSTEM else sub.get((n.project, n.system_id, n.subsystem_id))
    HierarchyNode.objects.bulk_update(children, ["parent"], batch_size=500)
    HierarchySyncState.objects.update_or_create(instance=instance, defaults={"finished_at": now})
    return nodes


def items(*type_ids, instance="dev", limit=None):
    """The Explorer's rows of the real items of these types."""
    for t in type_ids:
        copy_rows(HwdbComponentEvent, "instance = ? and part_type_id = ? order by part_id desc", (instance, t), limit)


def mirror(dev):
    """The Explorer's rows of the practice items."""
    from django.utils.dateparse import parse_datetime
    for pid in dev.made:
        r = dev.items[pid]["record"]
        when = timezone.make_aware(parse_datetime(r["created"]))
        HwdbComponentEvent.objects.update_or_create(instance="dev", part_id=pid, defaults={
            "part_type_id": type_of(pid), "created": when, "updated": when, "serial_number": r["serial_number"], "created_by": ME["name"],
            "status": r["status"]["name"], "status_id": r["status"]["id"], "institution": (r["institution"] or {}).get("name") or "",
            "manufacturer": (r["manufacturer"] or {}).get("name") or "", "is_installed": r["is_installed"], "enabled": r["enabled"],
            "qaqc_uploaded": r["qaqc_uploaded"], "certified_qaqc": r["certified_qaqc"], "parent_part_id": r["parent_part_id"] or ""})
