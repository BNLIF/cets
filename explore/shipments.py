"""Per-shipping-type location sync — pure engine, no views (ADR-0013, #43).

``sync_shipments(api_base_url, bearer, part_type_id)`` walks every item (box) of
a shipping-type component type, reads each box's **latest** location from HWDB
(`components/{pid}/locations`), and mirrors it into ``ShipmentItem``. Read-only
against HWDB; the local rows for the type are rewritten wholesale each run
(disposable cache). Yields plain-text progress lines for a
``StreamingHttpResponse`` to wrap — same shape as ``events.sync_test_events``.

Only the latest location is mirrored; the full timeline + manifest are fetched
live on expand (#44), not here.
"""

from __future__ import annotations

import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from threading import local as _thread_local_cls
from typing import Iterator

from django.utils import timezone

from hwdb.api_client import FnalDbApiClient

from . import activity, curation
from .models import ActivityEvent, HierarchyNode, HwdbComponentEvent, OrderContents, ShipmentItem

logger = logging.getLogger(__name__)

_WORKERS = 20


def _parse_dt(s) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s)
    except (ValueError, TypeError):
        return None


def latest_location(locations: list[dict]) -> dict | None:
    """The most recent location event by ``arrived`` (events are returned
    newest-first, but we don't rely on order — #42)."""
    if not locations:
        return None
    return max(locations, key=lambda e: e.get("arrived") or "")


def shipped_received(locations: list[dict]) -> tuple[datetime | None, datetime | None]:
    """Derive (shipped, received) from a box's full location timeline (#45).

    shipped = the LATEST time it entered transit (``location.id == 0``) —
    each ship action posts one In-Transit event, so the latest one starts the
    box's current/most recent trip (#73: a re-shipped box must not show its
    first-ever ship date); received = the arrival time of the latest event
    *iff* that event is a real location (not in transit) — i.e. null while
    still moving. Guards against a received earlier than shipped (treated as
    no valid receipt yet).
    """
    events = [
        (_parse_dt(e.get("arrived")), (e.get("location") or {}).get("id"))
        for e in locations
    ]
    events = sorted((e for e in events if e[0] is not None), key=lambda e: e[0])
    if not events:
        return None, None
    shipped = next((dt for dt, lid in reversed(events) if lid == 0), None)
    last_dt, last_lid = events[-1]
    received = last_dt if last_lid not in (0, None) else None
    if shipped and received and received < shipped:
        received = None
    return shipped, received


def last_stop(locations: list[dict]) -> tuple[datetime | None, str]:
    """The latest real-location event as ``(arrived, name)`` — unlike
    ``shipped_received``'s ``received``, kept while the box is in transit: it
    is the stop the box left (Chao 2026-11-05, #212). ``(None, "")`` when the
    box was never anywhere real."""
    real = [(_parse_dt(e.get("arrived")), (e.get("location") or {}).get("name") or "")
            for e in locations
            if (e.get("location") or {}).get("id") not in (0, None)]
    real = [r for r in real if r[0] is not None]
    if not real:
        return None, ""
    return max(real, key=lambda r: r[0])


# Hajime's cabling model (#72) suffixes the PID in ``/subcomponents`` rows.
# On the connected component: ``<cable PID>.<END name>:<connector #>``; on the
# cable's own rows the peer shows as ``<peer PID>.<functional position>`` (no
# trailing ``:n``) — a back-reference, not containment. Split only when the
# prefix is PID-shaped so odd future ids pass through untouched.
_SUBCOMP_REF = re.compile(r"^([A-Za-z0-9]{8,}-\w+)\.(.+)$")
_FWD_CONNECTOR = re.compile(r":\d+$")


def split_subcomp_ref(ref: str | None) -> tuple[str | None, str | None]:
    """``(base_pid, connection)`` from a subcomponent ``part_id`` ref —
    connection (``"FCP Flange:1"`` / ``"Cold Bottom FCT"``) is None for a
    plain PID. The suffixed form 404s on every per-part endpoint, so lookups
    and links must use the base."""
    m = _SUBCOMP_REF.match(ref or "")
    return (m.group(1), m.group(2)) if m else (ref, None)


def current_manifest(subs: list[dict] | None) -> list[dict]:
    """A box's current contents from its raw ``/subcomponents`` rows: those whose
    latest state is mounted (``operation`` of ``unmount`` excluded), each as
    part id / component-type name / functional position. Cable-end refs (#72)
    are split: ``part_id`` is the base PID (usable for lookups/links),
    ``connection`` keeps the ``END:connector`` (or peer-position) suffix and
    ``peer`` marks a back-reference row (no ``:n`` — the other side of a cable
    link, not contents). A cable's own row names its connector in
    ``cable_connector`` and carries no ``functional_position`` (dev
    2026-11-20, #223): that key marks the row a peer whatever its suffix
    looks like, ``via`` keeps the connector and the suffix is the position."""
    out = []
    for s in subs or []:
        if s.get("operation") == "unmount":
            continue
        pid, conn = split_subcomp_ref(s.get("part_id"))
        peer = bool(conn) and ("cable_connector" in s or not _FWD_CONNECTOR.search(conn))
        out.append({"part_id": pid,
                    "connection": conn,
                    "peer": peer,
                    "via": s.get("cable_connector"),
                    "type_name": s.get("type_name"),
                    "functional_position": s.get("functional_position") or (conn if peer else None)})
    return out


def position_ref(m: dict) -> str | None:
    """What sits in a position, as a write must send it back — from a
    ``current_manifest`` row: the plain PID, or for a cable end the whole
    ``<PID>.<END>:<n>``. A bare PID in a cable end's place turns the end
    into a bundle / tray link, HWDB answering OK (dev 2026-11-20, #224)."""
    if m.get("connection") and not m.get("peer"):
        return f"{m['part_id']}.{m['connection']}"
    return m.get("part_id")


# The FD shipping workflow writes these checklists into the box item's
# free-form spec DATA blob (see the Python dashboard); the Receiving one is
# ours (Hajime 2026-11-06). Each is (HWDB key, display title); we render all
# four as a fixed lifecycle, even when empty.
_DETAIL_SECTIONS = (
    ("Pre-Shipping Checklist", "Pre-shipping"),
    ("Shipping Checklist", "Shipping"),
    ("Warehouse", "Info @ Warehouse"),
    ("Receiving Checklist", "Receiving"),
)


def _spec_block(component_body: dict | None) -> dict | None:
    """The LATEST ``specifications`` entry off a full item record, or None.
    The write paths already treat the last entry as current (``patch_shipping``,
    ``_spec_template``), so reads do too — an edit made in the FNAL web UI
    appends a new entry and must win over the original."""
    specs = ((component_body or {}).get("data") or {}).get("specifications") or []
    entry = specs[-1] if specs else None
    return entry if isinstance(entry, dict) else None


def _spec_data(component_body: dict | None) -> dict | None:
    """The free-form ``DATA`` blob off the latest specifications entry."""
    return (_spec_block(component_body) or {}).get("DATA")


def has_shipping_checklist(data_blob: dict | None) -> bool:
    """Whether the box's spec DATA carries a substantive Shipping Checklist —
    at least one field or attachment (a bare ``[{}]`` renders as "Not recorded
    yet", so it doesn't count)."""
    entries = (data_blob or {}).get("Shipping Checklist")
    fields, attachments = fold_entries(entries if isinstance(entries, list) else [])
    return bool(fields or attachments)


def _gate_shipped(client, part_id: str, shipped: datetime | None) -> datetime | None:
    """Drop a timeline-derived SHIPPED date when the box's CURRENT specs no
    longer record a Shipping Checklist (#73): the checklist is append-only in
    principle, so its absence means the shipping info was wiped and the
    lingering In-Transit event shouldn't read as "shipped". Costs one item
    fetch, only for boxes that ever entered transit; a failed fetch keeps the
    timeline date (best-effort — don't blank data over a transient error)."""
    if shipped is None:
        return None
    try:
        blob = _spec_data(client.get_component(part_id))
    except Exception as e:
        logger.warning("shipped gate: %s spec fetch failed: %s", part_id, e)
        return shipped
    return shipped if has_shipping_checklist(blob) else None


_IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp")


def _is_image(name: str | None) -> bool:
    """Whether an attachment filename is a browser-previewable raster image
    (so we can thumbnail it; PDFs/others get a download chip instead)."""
    return bool(name) and name.lower().endswith(_IMAGE_EXTS)


def _is_pdf(name: str | None) -> bool:
    """PDF attachments open in the fullscreen viewer (#107) — the browser's
    own PDF renderer — rather than downloading like other non-image files."""
    return bool(name) and name.lower().endswith(".pdf")


def _image_label(key: str) -> str:
    """A clean button label from an ``Image ID for the/this X`` key."""
    label = key.split("Image ID for", 1)[-1].strip()
    for pre in ("this ", "the "):
        if label.lower().startswith(pre):
            label = label[len(pre):]
    return label or key


def shipment_details(data_blob: dict | None) -> list[dict]:
    """Parse the box's spec DATA into the four lifecycle detail sections.

    The FD shipping workflow stores pre-shipping / shipping / warehouse
    checklists in ``specifications[0].DATA``; each is a *list of single-field
    entries*. We fold all entries of one checklist into **one** section of
    ordered key/value ``fields``, peeling any ``Image ID for …`` key into a
    downloadable ``attachment`` (bill of lading, proforma invoice, approval
    message, label). Field names are taken verbatim from HWDB — no hardcoded
    schema. All four sections are **always** returned in lifecycle order (a
    stage not yet reached has empty ``fields``/``attachments``), so the page
    can show the whole timeline (ADR-0013).
    """
    if not isinstance(data_blob, dict):  # DATA may be a bare string or list
        data_blob = {}
    out = []
    for key, title in _DETAIL_SECTIONS:
        entries = data_blob.get(key)
        fields, attachments = fold_entries(entries if isinstance(entries, list) else [])
        out.append({"title": title, "fields": fields, "attachments": attachments})
    return out


def spec_field(label: str, value) -> dict:
    """One display field. An object/array value additionally carries a pretty
    ``json`` payload — the cell shows a compact preview and the part page opens
    the payload in a modal on click."""
    if isinstance(value, (dict, list)):
        return {"label": label, "value": json.dumps(value, ensure_ascii=False),
                "json": json.dumps(value, indent=2, ensure_ascii=False)}
    return {"label": label, "value": str(value)}


def fold_entries(entries: list) -> tuple[list, list]:
    """Fold a list of single-/multi-field dict entries into ordered key/value
    ``fields`` plus downloadable ``attachments`` (any ``Image ID for …`` key).
    Shared by the shipping checklists and the generic spec renderer (#0014)."""
    fields, attachments = [], []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        for k, v in entry.items():
            if v in (None, "", [], {}):
                continue
            if "Image ID" in k:
                attachments.append({"label": _image_label(k), "image_id": str(v)})
            else:
                fields.append(spec_field(k, v))
    return fields, attachments


def _mirror_box_parent(instance: str, box_pid: str, manifest: list[dict]) -> None:
    """Stamp a box's members' ``parent_part_id`` in the item mirror (#63):
    members point at the box, ex-members are cleared. Child rows only exist
    once their type has had an item sync — missing rows are simply skipped."""
    members = [m["part_id"] for m in manifest if m.get("part_id")]
    (HwdbComponentEvent.for_instance(instance)
     .filter(parent_part_id=box_pid).exclude(part_id__in=members)
     .update(parent_part_id=""))
    if members:
        (HwdbComponentEvent.for_instance(instance)
         .filter(part_id__in=members).update(parent_part_id=box_pid))


def typed_contents(instance: str, part_type_id: str) -> dict | None:
    """A shipping order links nothing: what it holds is typed on its packing
    page, and those rows are what the mirror counts as its contents (#252,
    Hajime 2026-12-03: an order is empty or not by its packing list).
    ``{part_id: number of rows}`` for the order type, None for any other —
    there the linked sub-components count."""
    if part_type_id != curation.shipping_order_type(instance):
        return None
    return {pid: len(rows) for pid, rows in
            OrderContents.for_instance(instance).values_list("part_id", "rows")}


def refresh_box(api, instance: str, part_type_id: str, part_id: str) -> None:
    """Re-mirror ONE box's ShipmentItem row from HWDB — the targeted re-sync
    after the explorer itself writes to that box (issue #61). Same row shape as
    ``sync_shipments``, without the whole-type walk."""
    locs = api.get_locations(part_id).get("data") or []
    manifest = current_manifest(api.get_subcomponents(part_id).get("data"))
    latest = latest_location(locs)
    loc = (latest or {}).get("location") or {}
    shipped, received = shipped_received(locs)
    shipped = _gate_shipped(api, part_id, shipped)
    stop_date, stop_name = last_stop(locs)
    typed = typed_contents(instance, part_type_id)
    ShipmentItem.for_instance(instance).filter(part_id=part_id).delete()
    ShipmentItem.objects.create(
        instance=instance, part_type_id=part_type_id, part_id=part_id,
        location_name=loc.get("name") or "", location_id=loc.get("id"),
        n_contents=len(manifest) if typed is None else typed.get(part_id, 0),
        last_arrived=_parse_dt((latest or {}).get("arrived")),
        shipped_date=shipped, received_date=received,
        last_stop_name=stop_name, last_stop_date=stop_date,
    )
    _mirror_box_parent(instance, part_id, manifest)


def _list_boxes(api, part_type_id: str) -> list[str]:
    """Every box's part_id across all pages (the listing paginates — the #46
    run showed 100 of 326)."""
    out, page = [], 1
    while True:
        body = api._make_request(
            "GET", f"component-types/{part_type_id}/components",
            params={"page": page, "size": 500},
        )
        rows = body.get("data") or []
        for r in rows:
            pid = r.get("part_id") or r.get("pid")
            if pid:
                out.append(pid)
        pages = (body.get("pagination") or {}).get("pages", 1)
        if page >= pages or not rows:
            return out
        page += 1


def sync_shipments(api_base_url: str, bearer: str, part_type_id: str,
                   instance: str = "prod", mode: str = "full") -> Iterator[str]:
    """Mirror boxes of one shipping type. Generator yielding progress.

    For each box (in parallel) reads its latest location + current contents.
    Empty boxes (0 contents) are mirrored too (``n_contents=0`` — the leaf
    page lists them in a separate pane). ``HwdbComponentEvent`` is NOT
    touched — boxes are regular components, so the node (test) sync owns
    those rows and the standard charts/breakdown render from them.

    Two modes (cost-tiered like the events sync):
    - ``full`` (default): re-fetch every box and rewrite the type wholesale —
      picks up location changes on known boxes.
    - ``incremental``: fetch only boxes not yet mirrored (1 listing + N-new
      fetches); known rows keep their mirrored location, vanished boxes are
      pruned. The cheap "Sync new" sweep.
    """
    bootstrap = FnalDbApiClient(api_base_url, bearer)

    yield f"sync shipments ({mode}): listing boxes for {part_type_id}\n"
    boxes = _list_boxes(bootstrap, part_type_id)
    known = set(ShipmentItem.for_instance(instance)
                .filter(part_type_id=part_type_id).values_list("part_id", flat=True))
    fetch = [p for p in boxes if p not in known] if mode == "incremental" else boxes
    yield (
        f"sync shipments ({mode}): {len(boxes)} box(es) in HWDB · "
        f"fetching {len(fetch)} (locations + contents)…\n"
    )

    tls = _thread_local_cls()

    def _init():
        tls.client = FnalDbApiClient(api_base_url, bearer)

    def _fetch(pid):
        locs = tls.client.get_locations(pid).get("data") or []
        manifest = current_manifest(tls.client.get_subcomponents(pid).get("data"))
        shipped, received = shipped_received(locs)
        shipped = _gate_shipped(tls.client, pid, shipped)
        return pid, locs, manifest, shipped, received

    results, done = [], 0
    if fetch:
        with ThreadPoolExecutor(max_workers=_WORKERS, initializer=_init) as pool:
            futs = {pool.submit(_fetch, pid): pid for pid in fetch}
            for fut in as_completed(futs):
                try:
                    results.append(fut.result())
                except Exception as e:
                    logger.warning("sync shipments: %s failed: %s", futs[fut], e)
                done += 1
                if done % 50 == 0 or done == len(fetch):
                    yield f"  fetched {done}/{len(fetch)}\n"

    ship_rows = []
    typed = typed_contents(instance, part_type_id)
    for pid, locs, manifest, shipped, received in results:
        latest = latest_location(locs)
        loc = (latest or {}).get("location") or {}
        stop_date, stop_name = last_stop(locs)
        ship_rows.append(ShipmentItem(
            instance=instance, part_type_id=part_type_id, part_id=pid,
            location_name=loc.get("name") or "", location_id=loc.get("id"),
            n_contents=len(manifest) if typed is None else typed.get(pid, 0),
            last_arrived=_parse_dt((latest or {}).get("arrived")),
            shipped_date=shipped, received_date=received,
            last_stop_name=stop_name, last_stop_date=stop_date,
        ))

    if mode == "incremental":
        # Keep known rows; drop boxes that vanished from HWDB, and any stale
        # duplicates of the ones just fetched (retry safety).
        (ShipmentItem.for_instance(instance).filter(part_type_id=part_type_id)
         .exclude(part_id__in=boxes).delete())
        (ShipmentItem.for_instance(instance).filter(
            part_type_id=part_type_id, part_id__in=[r.part_id for r in ship_rows])
         .delete())
    else:
        ShipmentItem.for_instance(instance).filter(part_type_id=part_type_id).delete()
    if ship_rows:
        ShipmentItem.objects.bulk_create(ship_rows, batch_size=1000)
    # The same manifest fetch also keeps items' parent_part_id honest (#63).
    for pid, _locs, manifest, _shipped, _received in results:
        _mirror_box_parent(instance, pid, manifest)

    # Mark the leaf synced even when 0 boxes — so the page stops
    # auto-syncing (NULL would read as "never synced" and re-trigger forever).
    HierarchyNode.for_instance(instance).filter(
        level=HierarchyNode.LEVEL_TYPE, part_type_id=part_type_id
    ).update(shipments_synced_at=timezone.now())

    # Activities feed (#88): one summary row per run, only when new boxes
    # appeared — never a row per box.
    new_pids = [r.part_id for r in ship_rows if r.part_id not in known]
    if new_pids:
        type_name = (HierarchyNode.for_instance(instance)
                     .filter(level=HierarchyNode.LEVEL_TYPE,
                             part_type_id=part_type_id)
                     .values_list("name", flat=True).first())
        activity.log(
            instance, ActivityEvent.KIND_SYNC,
            f"Shipment sync: {len(new_pids)} new box(es) of "
            f"{type_name or part_type_id}",
            part_type_id=part_type_id)

    mirrored = ShipmentItem.for_instance(instance).filter(part_type_id=part_type_id)
    n_full = mirrored.filter(n_contents__gt=0).count()
    in_transit = mirrored.filter(n_contents__gt=0, location_id=0).count()
    kept = f" · {len(boxes) - len(fetch)} known kept" if mode == "incremental" else ""
    yield (
        f"done ({mode}): {len(ship_rows)} box(es) fetched{kept} · "
        f"{mirrored.count()} mirrored ({n_full} with contents) · {in_transit} in transit\n"
    )
