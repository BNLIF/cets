"""Thin HWDB REST client. One method per endpoint we hit.

Reads and writes both go through here. The upload library (hwdb.upload) layers
the find-or-create / status-patch / location / test-post orchestration on top.

Pattern: every method returns the parsed JSON body. Callers check the body's
``status`` field for HWDB's application-level success/error (HWDB returns
"OK"/"ERROR" even on 200s sometimes; the official DUNE script reads
``upload_result["status"]``). Network errors raise ``requests.RequestException``.
"""

import copy
import logging
import re
import time
from pathlib import Path

import requests
from django.conf import settings

logger = logging.getLogger(__name__)


# HWDB dev, 2026-09-28: the type listing and the serial search started
# answering ``part_id`` in the barcode-label form — PID plus country code
# and 3-digit institution id (``Z00100100065-00010-US001``) — while the
# item detail keeps the plain PID and the tests route refuses the long
# form ("Wrong component ID provided"). Every id HWDB hands back is
# reduced to the plain PID here, at the one place all reads pass through,
# so the mirror, the sync and every page keep one key per item.
# Dev, 2026-11-20 (#223): the codes also sit inside a cable-end ref, before
# its ``.END:n`` / ``.position`` suffix (``Z00100300035-00001-US186.Flange:7``),
# and on the nested ``container`` of a /container row.
_LABEL_ID = re.compile(r"^([A-Za-z]\d{11}-\d{5})-[A-Za-z]{2}\d{3}(\..+)?$")

# Connect / read timeout on every call. Without one, a connection HWDB
# accepted and then lost (twister's route to FNAL dropped mid-sync,
# 2026-09-30) waits forever, and only gunicorn killing the worker ends
# it — the page's stream stops mid-sentence. With it the call raises, and
# a sync counts the item as failed and keeps its rows. The read limit is
# per socket read, not per response: a big listing that keeps sending
# bytes is fine, a server silent for two minutes is not.
_TIMEOUT = (10, 120)


# ---- the production table's two rules (Chao 2026-12-05 / 07, after Slack with Anselmo and Hajime) ----
# Each consortium has an HWDB role named ``<consortium>-coordinator`` for those
# who keep its production table. Setting a type's plan is a type attachment,
# which HWDB gates on the type's roles — so the role sits on every type of the
# table, and to HWDB its holder may then write that type's items as well.
# Some holders are not HWDB users ("they were given the roles only to set the
# plans"), so the client itself applies two rules HWDB does not have:
#   1. a production file (plan, typed numbers, component list, Resources
#      table) is written only by an account holding one of the type's
#      coordinator roles;
#   2. an account named in ``settings.PLANS_ONLY_USERS`` (``CETS_PLANS_ONLY_USERS``
#      in .env, as ``CETS_OPS_USERS`` is kept) writes nothing but production
#      files — no item, test, location, link, type or other file, on any type.
#      First built as "an account whose only roles on a type are coordinator
#      roles"; Chao 2026-12-07: a named list instead, since it is a few people
#      and the experts who hold a coordinator role must not be caught by it.
# Here, on the one path every write takes, so no page and no worker thread can
# go round it. Whose token a client carries is known from the Explorer's own
# login: ``mint_for`` notes it when it mints the bearer (``remember_owner``), so
# rule 2 asks HWDB nothing — only a token minted some other way is looked up
# with ``whoami``. Rule 1 reads what the account and the type hold from HWDB at
# the save. If a read fails the write goes to HWDB, which applies its own rule
# as before.

class WriteRefused(requests.exceptions.HTTPError):
    """The Explorer's own refusal of a write HWDB would take — an
    ``HTTPError`` so every page's handler of a refused write shows it."""


def is_coordinator(name) -> bool:
    return str(name or "").lower().endswith("-coordinator")


def _bare(username) -> str:
    return str(username or "").strip().removeprefix("fnal:")


def plans_only(username) -> bool:
    """Whether the account is one of ``settings.PLANS_ONLY_USERS`` — by its
    FNAL username, with or without the Explorer's ``fnal:`` before it, so the
    list reads as ``CETS_OPS_USERS`` does and matches HWDB's ``whoami`` too."""
    return bool(_bare(username)) and _bare(username) in {_bare(u) for u in getattr(settings, "PLANS_ONLY_USERS", ())}


_OWNER: dict = {}   # bearer → the FNAL username it was minted for, as the Explorer's login knows it
_ME: dict = {}   # bearer → (when read, username, role ids): one whoami per bearer, shared by a job's worker clients
_ME_SECONDS = 300   # then asked again — a bearer may outlive a request, and a role granted meanwhile must count


def remember_owner(bearer: str, username: str) -> None:
    """Note whose bearer this is (``mint_for``, at every mint) — rule 2 then
    needs no call to HWDB to know the account."""
    if bearer and username:
        if len(_OWNER) > 2000:
            _OWNER.clear()   # a request whose note goes with it falls back to whoami
        _OWNER[f"Bearer {bearer}"] = _bare(username)


def _plain_ids(body) -> None:
    """Strip the label suffix off ``part_id`` / ``parent_part_id`` on a
    response, at the top level of its ``data`` (a row, or a list of
    rows) and on a row's ``container``, in place. A cable-end ref keeps
    what follows the codes."""
    data = body.get("data") if isinstance(body, dict) else None
    rows = data if isinstance(data, list) else [data] if isinstance(data, dict) else []
    rows = rows + [r["container"] for r in rows
                   if isinstance(r, dict) and isinstance(r.get("container"), dict)]
    for row in [body] + rows:   # a create answers its part_id at the top level
        if not isinstance(row, dict):
            continue
        for k in ("part_id", "parent_part_id"):
            v = row.get(k)
            if isinstance(v, str):
                m = _LABEL_ID.match(v.strip())
                if m:
                    row[k] = m.group(1) + (m.group(2) or "")


def natural_key(text) -> list:
    """Sort key reading runs of digits as numbers: FEMB 2 before FEMB 10."""
    return [int(p) if p.isdecimal() else p for p in re.split(r"(\d+)", str(text))]


class FnalDbApiClient:
    # #172: with ``memo=True`` these GETs are answered once per client —
    # a checklist page with four supercell tables and lists asked for the
    # same type and the same sub-components again and again. A client
    # lives for one request, so the memo can't go stale across requests;
    # any write through the client drops it.
    MEMO_ENDPOINTS = ("component-types/", "/subcomponents")

    def __init__(self, base_url, bearer, memo=False):
        self.base_url = base_url
        # One Session per client = one keep-alive TCP/TLS pool. Halves
        # per-call latency vs. fresh ``requests.request`` (no handshake).
        # Sessions aren't fully thread-safe, so the parallel orchestrator
        # constructs one client per worker thread.
        self.session = requests.Session()
        self.session.headers["Authorization"] = f"Bearer {bearer}"
        self._memo = {} if memo else None
        self._type_roles = {}   # the guard's: a type's roles, read once per client

    def _guard(self, part_type_id=None, production=False):
        """Raise ``WriteRefused`` when the two rules (above) forbid this
        account a write — ``production`` a production file onto
        ``part_type_id``, else anything."""
        if not production and not getattr(settings, "PLANS_ONLY_USERS", ()):
            return
        try:
            key = self.session.headers["Authorization"]
            if not production and key in _OWNER:   # rule 2 off the Explorer's own login: nothing to ask
                if plans_only(_OWNER[key]):
                    raise WriteRefused(f"The account {_OWNER[key]} is limited to production plans and tables: "
                                       "the Explorer sends no other write to HWDB for it.")
                return
            if key not in _ME or time.monotonic() - _ME[key][0] > _ME_SECONDS:
                if len(_ME) > 500:
                    _ME.clear()
                who = self._make_request("GET", "users/whoami").get("data") or {}
                _ME[key] = (time.monotonic(), str(who.get("username") or ""), {r["id"] for r in who["roles"]})
            _when, username, mine = _ME[key]
            if production:
                if part_type_id not in self._type_roles:
                    record = self._make_request("GET", f"component-types/{part_type_id}").get("data") or {}
                    self._type_roles[part_type_id] = [(r["id"], str(r.get("name") or "")) for r in record["roles"]]
                coordinator = any(rid in mine and is_coordinator(name) for rid, name in self._type_roles[part_type_id])
        except WriteRefused:
            raise
        except Exception as e:  # noqa: BLE001 — unknown: HWDB decides, as before
            logger.warning("production-table guard skipped (%s): %s", part_type_id, e)
            return
        if production and not coordinator:
            raise WriteRefused("A production plan or table is set by its coordinators: "
                               "this needs one of the type’s -coordinator roles.")
        if not production and plans_only(username):
            raise WriteRefused(f"The account {username} is limited to production plans and tables: "
                               "the Explorer sends no other write to HWDB for it.")

    def _memo_key(self, method, endpoint, params):
        if self._memo is None or method != "GET" or params:
            return None
        if not any(m in endpoint for m in self.MEMO_ENDPOINTS):
            return None
        return endpoint

    def _make_request(self, method, endpoint, data=None, params=None, v2=False):
        key = self._memo_key(method, endpoint, params)
        if key is not None and key in self._memo:
            return copy.deepcopy(self._memo[key])
        if method != "GET":
            self._guard()   # rule 2: an account limited to production files sends no other write
        if self._memo is not None and method != "GET":
            self._memo.clear()   # a write may have changed what the memo holds
        # v2 exists for one endpoint only (connectors, 2026-11-04): same host
        # and instance, the version segment swapped
        base = re.sub(r"/v1$", "/v2", self.base_url.rstrip("/")) if v2 else self.base_url
        url = f"{base}/{endpoint}"
        headers = {}
        if method in ("POST", "PATCH", "PUT"):
            headers["Content-Type"] = "application/json"
        try:
            response = self.session.request(
                method, url, headers=headers, json=data, params=params,
                timeout=_TIMEOUT,
            )
        except requests.exceptions.RequestException:
            logger.exception("API request to %s failed", url)
            raise
        if not response.ok:
            # Surface HWDB's pydantic validation detail — ``raise_for_status``
            # discards the response body, which is exactly where the useful
            # error message lives ("extra fields not permitted", etc.).
            body = (response.text or "")[:600]
            logger.warning(
                "HWDB %s %s -> %d: %s", method, url, response.status_code, body
            )
            raise requests.exceptions.HTTPError(
                f"{response.status_code} {response.reason} for {url}: {body}",
                response=response,
            )
        out = response.json()
        _plain_ids(out)
        if key is not None:
            self._memo[key] = copy.deepcopy(out)
        return out

    # ---- Reads ----------------------------------------------------------

    def get_component_types(self, component_type_id):
        endpoint = f"component-types/{component_type_id}/components"
        return self._make_request("GET", endpoint)

    def get_systems(self, part1="D"):
        """List the systems under a project (part1), e.g. ``GET systems/D``.

        Each entry has ``id`` (the system segment of the PID) and ``name``
        (e.g. ``FD-VD TDE``). Used to walk the FD-VD hierarchy (ADR-0010).
        """
        return self._make_request("GET", f"systems/{part1}")

    def get_subsystems(self, part1, part2):
        return self._make_request("GET", f"subsystems/{part1}/{part2}")

    def get_part_types_for_subsystem(self, part1, part2, subsystem_id):
        endpoint = f"component-types/{part1}/{part2}/{subsystem_id}"
        return self._make_request("GET", endpoint)

    def find_components_by_serial(self, part_type_id, serial_number):
        """Every component of the type carrying this serial number — HWDB
        does not enforce unique serials (#168: 38 shared ones on one type),
        so a resolver must see them all."""
        body = self._make_request(
            "GET", f"component-types/{part_type_id}/components",
            params={"serial_number": serial_number})
        return [r for r in (body.get("data") or []) if isinstance(r, dict)]

    def find_component_by_serial(self, part_type_id, serial_number):
        """Returns the first matching component dict, or None.

        Karla's ``isPartInHWDB`` flow — used by upload to decide create-vs-skip.
        """
        data = self.find_components_by_serial(part_type_id, serial_number)
        return data[0] if data else None

    def get_test_types(self, part_type_id):
        """List the test types defined for this component type.

        Used to resolve test-type names ("RoomT QC Test") to ids per instance
        (dev/prod ids differ).
        """
        return self._make_request("GET", f"component-types/{part_type_id}/test-types")

    def get_tests(self, part_id, test_type_id=None, history=False):
        """Tests for a component. With ``test_type_id`` set, narrows to that
        type; with ``history=True``, includes prior revisions.
        """
        if test_type_id is None:
            endpoint = f"components/{part_id}/tests"
            params = None
        else:
            endpoint = f"components/{part_id}/tests/{test_type_id}"
            params = {"history": "True"} if history else None
        return self._make_request("GET", endpoint, params=params)

    def get_locations(self, part_id):
        """Location history for a component (the shipment journey).

        Each entry: ``arrived`` (ISO datetime), ``location`` (name), ``creator``,
        ``comments``, ``id``. The latest ``arrived`` is where the item is now.
        Used by the shipment tracker (ADR-0013).
        """
        return self._make_request("GET", f"components/{part_id}/locations")

    def get_subcomponents(self, part_id):
        """Subcomponents attached to a component (its manifest / contents).

        Maps functional position to the contained part. Used to show what a
        shipping box holds (ADR-0013). In ``natural_key`` order of position.
        """
        body = self._make_request("GET", f"components/{part_id}/subcomponents")
        rows = body.get("data") if isinstance(body, dict) else None
        if isinstance(rows, list) and all(r.get("functional_position") for r in rows):   # a cable's own rows have none: left as sent
            body["data"] = sorted(rows, key=lambda r: natural_key(r["functional_position"]))
        return body

    def get_component_status(self, part_id):
        """Per-item status flags (``GET components/{pid}/status``): a dict
        mixing named status refs and booleans — HWDB's own word on why an
        item is/isn't "available" for packing. In the OpenAPI spec, not in
        the official Python client (issue #63).
        """
        return self._make_request("GET", f"components/{part_id}/status")

    def get_container(self, part_id):
        """The item's parent(s) (``GET components/{pid}/container``) — the
        reverse of ``get_subcomponents``: mount/unmount rows whose
        ``container`` ref names the box/assembly holding this item. Present
        in the HWDB OpenAPI spec but never wrapped by the official Python
        client (found via the live spec, 2026-07-11; also unwrapped there:
        PATCH pack-in / unpack).
        """
        return self._make_request("GET", f"components/{part_id}/container")

    def get_component(self, part_id):
        """Full item record, including the free-form ``specifications`` blob.

        The FD shipping workflow writes its pre-shipping / shipping / warehouse
        checklists into ``data.specifications[0].DATA`` — read back by the
        shipment detail panel (ADR-0013). Read-only.
        """
        return self._make_request("GET", f"components/{part_id}")

    def get_images(self, part_id):
        """List images/attachments on a component: ``{image_id, image_name}``.

        The shipping label, bill of lading and proforma invoice land here
        (ADR-0013). Download each via ``get_image_response``.
        """
        return self._make_request("GET", f"components/{part_id}/images")

    def get_component_type(self, part_type_id, history=False):
        """The component-type record itself (``GET component-types/{id}``):
        name, category, manufacturers, and ``properties.specifications`` —
        whose last entry's ``datasheet`` is the spec template a create
        payload must echo (issue #62). Distinct from ``get_component_types``
        (a legacy misnomer that lists the type's components). The list holds
        the latest version alone; with ``history=True`` every version, oldest
        first, each with its ``version``, ``created`` and ``creator`` (#260,
        dev 2026-12-08). ``connectors`` comes in ``natural_key`` order:
        HWDB sends text order, FEMB 10 before FEMB 2.
        """
        body = self._make_request("GET", f"component-types/{part_type_id}",
                                  params={"history": "true"} if history else None)
        data = body.get("data") if isinstance(body, dict) else None
        if isinstance(data, dict) and isinstance(data.get("connectors"), dict):
            data["connectors"] = dict(sorted(data["connectors"].items(), key=lambda kv: natural_key(kv[0])))
        return body

    def patch_component_type(self, part_type_id, payload):
        """Update a component-type definition (issue #69). Following the
        official Encoder, the payload always carries the COMPLETE envelope —
        comments, connectors, manufacturer ids, name (the type's full dotted
        name), part_type_id, properties.specifications.datasheet, role ids —
        echoed from a fresh GET with only the intended change applied.
        """
        return self._make_request(
            "PATCH", f"component-types/{part_type_id}", data=payload
        )

    def put_component_type_connectors(self, part_type_id, connectors):
        """Replace a type's positions (#210): ``PUT v2 component-types/{id}/
        connectors`` with ``{position: [accepted type ids]}`` — the only
        write HWDB takes once a position accepts several types (the v1
        envelope PATCH then refuses the whole type, "Bad type IDs used", dev
        2026-11-04). PUT replaces the set, so what is sent is complete.
        """
        return self._make_request(
            "PUT", f"component-types/{part_type_id}/connectors",
            data={"part_type_id": part_type_id, "connectors": connectors}, v2=True)

    def patch_component_type_connectors(self, part_type_id, connectors):
        """Merge positions into a type (#210): the v2 endpoint's PATCH adds or
        retargets the positions given and leaves the rest alone."""
        return self._make_request(
            "PATCH", f"component-types/{part_type_id}/connectors",
            data={"part_type_id": part_type_id, "connectors": connectors}, v2=True)

    def post_component_type(self, project_id, system_id, subsystem_id, payload):
        """Create a component type under a subsystem (issue #69):
        ``POST component-types/{project}/{system}/{subsystem}`` with the
        spec's ComponentTypeStub fields (name, category, comments,
        connectors). No official client exercises this endpoint; the spec's
        stub schema is our only guide.
        """
        return self._make_request(
            "POST", f"component-types/{project_id}/{system_id}/{subsystem_id}",
            data=payload,
        )

    def whoami(self):
        """The calling user's HWDB record (``GET users/whoami``): full_name
        and roles — the executive-summary signing gate matches signee roles
        against these (issue #64).
        """
        return self._make_request("GET", "users/whoami")

    def get_roles(self):
        """All defined HWDB roles ``{id, name}`` — for displaying which role
        a summary signee requires (issue #64)."""
        return self._make_request("GET", "roles")

    def get_users(self):
        """Every HWDB user ``{user_id, username, full_name, email}`` — for the
        Explorer's copy of the people (#274); who holds which role is in
        ``get_roles``, each role with its ``users``."""
        return self._make_request("GET", "users")

    def get_user(self, user_id):
        """One user's record, as ``whoami`` gives the caller's: the
        ``active``, ``administrator`` and ``architect`` flags, which the
        list of users leaves out (#274)."""
        return self._make_request("GET", f"users/{int(user_id)}")

    def get_institutions(self):
        """All registered institutions: ``{id, name, country: {code, name}}``.

        Options for the location dropdown of the explorer's Update-location
        form (issue #61) — the same list the official Dashboard offers.
        """
        return self._make_request("GET", "institutions")

    def get_component_type_images(self, part_type_id):
        """Attachments on the component TYPE (not an item): the executive
        summary's per-type config lives here as ``ES_{typeid}_*.json``
        (issue #64), discovered newest-first like the Dashboard does.
        """
        return self._make_request("GET", f"component-types/{part_type_id}/images")

    def get_qrcode_response(self, part_id):
        """The item's HWDB-issued QR code PNG (``GET get-qrcode/{pid}``) as a
        streaming response — drawn onto the shipping label (issue #65)."""
        url = f"{self.base_url}/get-qrcode/{part_id}"
        try:
            response = self.session.get(url, stream=True, timeout=_TIMEOUT)
            response.raise_for_status()
            return response
        except requests.exceptions.RequestException:
            logger.exception("get_qrcode_response from %s failed", url)
            raise

    def get_image_response(self, image_id):
        """Raw attachment bytes by id (``GET img/{id}``) as a streaming
        ``requests.Response`` for the caller to proxy. The bytes are bearer-
        gated, so we can't hand the browser a direct FNAL link (ADR-0013).
        """
        url = f"{self.base_url}/img/{image_id}"
        try:
            response = self.session.get(url, stream=True, timeout=_TIMEOUT)
            response.raise_for_status()
            return response
        except requests.exceptions.RequestException:
            logger.exception("get_image_response from %s failed", url)
            raise

    # ---- Writes ---------------------------------------------------------

    def create_component(self, part_type_id, payload):
        endpoint = f"component-types/{part_type_id}/components"
        return self._make_request("POST", endpoint, data=payload)

    def patch_component(self, part_id, payload):
        return self._make_request("PATCH", f"components/{part_id}", data=payload)

    def bulk_update_components(self, part_type_id, payload):
        """#166: PATCH many items of one type in one call — ``{"data":
        [{"part_id": …, "status": {"id": …}, "certified_qaqc": …,
        "qaqc_uploaded": …, "comments": …}, …]}`` (Hajime's curl,
        2026-09-18). Each row names its own PID."""
        return self._make_request(
            "PATCH", f"component-types/{part_type_id}/bulk-update", data=payload
        )

    def patch_subcomponents(self, part_id, payload):
        """Set a component's functional positions (issue #63). The payload is
        ``{"component": {"part_id": …}, "subcomponents": {pos: pid|None, …}}``;
        the official clients always send the COMPLETE positions dict, with
        ``None`` for a position to be (or stay) empty.

        HWDB walks the dict IN ORDER and refuses a PID that still sits in
        a position it hasn't reached yet ("The component 'X' is already in
        use" — Hajime, dev 2026-09-20: moving a sensor from position 13
        back to 12 failed because "12" sorts before "13"). Vacated
        positions go first, so a move within the item is one PATCH.
        """
        subs = payload.get("subcomponents")
        if isinstance(subs, dict):
            payload = {**payload, "subcomponents": {
                **{k: v for k, v in subs.items() if v is None},
                **{k: v for k, v in subs.items() if v is not None}}}
        return self._make_request(
            "PATCH", f"components/{part_id}/subcomponents", data=payload
        )

    def enable_component(self, part_id):
        """``PATCH components/{pid}/enable`` — HWDB requires an item to be
        enabled before it can be attached as a sub-component, and a freshly
        created item is not. Enabling also resets status and WIPES comments
        (Karla, confirmed empirically), so call it only on items created
        moments ago (issue #137).
        """
        return self._make_request(
            "PATCH", f"components/{part_id}/enable",
            data={"component": {"part_id": part_id}},
        )

    def post_location(self, part_id, payload):
        return self._make_request(
            "POST", f"components/{part_id}/locations", data=payload
        )

    def post_test(self, part_id, payload):
        return self._make_request("POST", f"components/{part_id}/tests", data=payload)

    def post_test_type(self, part_type_id, payload):
        """Define a new test type on a component type
        (``POST component-types/{part_type_id}/test-types``) — the executive
        summary auto-creates its "ES" test type on first signature when the
        type lacks one. Payload is the spec's TestTypeIn: ``name``,
        ``specifications`` and a ``component_type.part_type_id`` echo, plus
        optional ``comments`` (additionalProperties: false). Path and schema
        from the saved OpenAPI spec (.idea/ref/hwdb-openapi-v2.27.0RC.json);
        verified live on dev 2026-07-17 (created "ES" test_type_id=918 on
        D00599800025). No official Python client wraps it.
        """
        return self._make_request(
            "POST", f"component-types/{part_type_id}/test-types", data=payload
        )

    def post_component_image(self, part_id, fileobj, filename, comments="",
                             content_type="application/pdf"):
        """Multipart upload of an attachment onto an item
        (``POST components/{pid}/images``). ``filename`` becomes the HWDB
        ``image_name`` — the executive-summary gate matches on it (issue
        #53). Mirrors the official ``post_hwitem_image`` shape: data fields
        as form parts plus the file under ``image``. ``content_type``
        defaults to PDF (executive summaries); FEMB photos pass ``image/png``.
        """
        self._guard()
        url = f"{self.base_url}/components/{part_id}/images"
        files = {"comments": (None, comments),
                 "image": (filename, fileobj, content_type)}
        try:
            response = self.session.post(url, files=files, timeout=_TIMEOUT)
        except requests.exceptions.RequestException:
            logger.exception("post_component_image to %s failed", url)
            raise
        if not response.ok:
            body = (response.text or "")[:600]
            logger.warning("HWDB POST %s -> %d: %s", url, response.status_code, body)
            raise requests.exceptions.HTTPError(
                f"{response.status_code} {response.reason} for {url}: {body}",
                response=response,
            )
        return response.json()

    def post_component_type_image(self, part_type_id, fileobj, filename, comments="",
                                  content_type="application/json", production=None):
        """Multipart upload of an attachment onto a component TYPE — the
        executive-summary config (``ES_{typeid}_*.json``) lives there
        (issue #64). Same multipart shape as ``post_component_image``.
        ``content_type`` matters for files the browser must render itself
        (a PDF drawing in an <iframe>, #121). ``production`` says the file
        is a production table's, the coordinators' to write — by its name
        (``Production_…``) unless given: the Resources table is saved as a
        checklist file and says so itself.
        """
        if filename.startswith("Production_") if production is None else production:
            self._guard(part_type_id, production=True)
        else:
            self._guard()
        url = f"{self.base_url}/component-types/{part_type_id}/images"
        files = {"comments": (None, comments),
                 "image": (filename, fileobj, content_type)}
        try:
            response = self.session.post(url, files=files, timeout=_TIMEOUT)
        except requests.exceptions.RequestException:
            logger.exception("post_component_type_image to %s failed", url)
            raise
        if not response.ok:
            body = (response.text or "")[:600]
            logger.warning("HWDB POST %s -> %d: %s", url, response.status_code, body)
            raise requests.exceptions.HTTPError(
                f"{response.status_code} {response.reason} for {url}: {body}",
                response=response,
            )
        return response.json()

    def get_test_images(self, part_id, test_type_id):
        """Attachments on an item's tests of one type
        (``GET components/{pid}/tests/{ttid}/images``, the utility's
        ``get_test_image_list``): ``{image_id, image_name, …}`` rows."""
        return self._make_request("GET", f"components/{part_id}/tests/{test_type_id}/images")

    def post_test_image(self, test_id, fileobj, filename, comments="",
                        content_type="application/octet-stream"):
        """Multipart upload of an attachment onto one test record
        (``POST component-tests/{id}/images``) — the utility's
        ``post_test_image`` shape: ``comments`` as a form part, the file
        under ``image``. #179: the sheet uploader's Test Image rows."""
        self._guard()
        url = f"{self.base_url}/component-tests/{test_id}/images"
        files = {"comments": (None, comments),
                 "image": (filename, fileobj, content_type)}
        try:
            response = self.session.post(url, files=files, timeout=_TIMEOUT)
        except requests.exceptions.RequestException:
            logger.exception("post_test_image to %s failed", url)
            raise
        if not response.ok:
            body = (response.text or "")[:600]
            logger.warning("HWDB POST %s -> %d: %s", url, response.status_code, body)
            raise requests.exceptions.HTTPError(
                f"{response.status_code} {response.reason} for {url}: {body}",
                response=response,
            )
        return response.json()

    def attach_test_image(self, test_id, file_path):
        """Multipart POST. ``file_path`` is a filesystem path; the filename
        becomes the HWDB image_name. Routes through ``self.session`` so the
        Authorization header (set on session.headers) applies and the
        keep-alive pool is reused; passing explicit ``headers=`` would
        override session headers and drop auth.
        """
        self._guard()
        url = f"{self.base_url}/component-tests/{test_id}/images"
        path = Path(file_path)
        with path.open("rb") as fp:
            files = {"image": (path.name, fp, "text/csv")}
            try:
                response = self.session.post(url, files=files, timeout=_TIMEOUT)
                response.raise_for_status()
                return response.json()
            except requests.exceptions.RequestException:
                logger.exception("attach_test_image to %s failed", url)
                raise

    # ---- Legacy alias (used by older views; keep until they migrate) ----

    def post_component(self, component_data):
        # Old shape: assumes /components endpoint without the component-type
        # path. Retained so existing callers don't break; new code should use
        # ``create_component(part_type_id, payload)``.
        return self._make_request("POST", "components", data=component_data)
