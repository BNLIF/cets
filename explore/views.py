import base64
import csv
import io
import itertools
import json
import logging
import mimetypes
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from threading import local
from datetime import timezone as dt_timezone
from urllib.parse import urlencode

import requests
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_not_required
from django.core.cache import cache
from django.core.paginator import Paginator
from django.db.models import Count, F, OuterRef, Q, Subquery
from django.middleware.csrf import get_token
from django.http import (
    FileResponse, Http404, HttpResponse, HttpResponseBadRequest, HttpResponseForbidden,
    JsonResponse,
    StreamingHttpResponse,
)
from django.shortcuts import redirect, render
from django.urls import Resolver404, resolve, reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.decorators.http import require_POST, require_http_methods

from core.queries import chart_config
from hwdb.api_client import FnalDbApiClient, is_coordinator, natural_key, plans_only
from hwdb.fnal import flow
from hwdb.fnal import session as fnal_session
from hwdb.fnal.bearer import FnalLinkRequired, FnalUnavailable, mint_for, verify_link

from . import (activity, cabling, charts, checklistforms, checklists, curation, events, issues, p6, people,
               execsummary, installation, itemsedit, labels, navigation, ops, parts, plotting, positions, production,
               scanning, sheetupload, shipdocs, spechistory, walkthroughs, watches)
from .auth import fnal_login_required, provision_and_login
from .templatetags.checklist import clmd_block
from .events import physics_date_field, refresh_component_row, sync_test_events
from .hierarchy import sync_hierarchy, sync_system
from .instances import instance_of, namespace_of
from .models import (ChildMintSetting, ConsortiumTypeOverride, 
    ActivityEvent, BoxChecklist, ChecklistBookmark, ChecklistDraft, DetectorPositionItem, DetectorPositions, HierarchyNode,
    InstallationMap, InstallationPlan, InstitutionPref, Issue, P6Activity, ProductionList, ProductionPlan, SheetJob, ShippingTypeOverride,
    HierarchySyncState, HwdbComponentEvent, HwdbTestEvent, OrderContents, PackScan, ShipmentItem, TestDateSetting,
)
from .queries import (
    component_breakdowns, component_qc_flags, component_type_progress,
    component_update_filters, component_update_progress,
)
from .parts import ancestors, assembly_children, current_container, part_detail, subtree_rows, test_summary
from .shipments import (_mirror_box_parent, _spec_data, current_manifest, position_ref, refresh_box,
                        shipped_received, sync_shipments, split_subcomp_ref)

logger = logging.getLogger(__name__)
FNAL_UNAVAILABLE = "FNAL authentication service is unavailable. Please try again later."

# How long a started device flow stays valid before the user must reload.
DEVICE_FLOW_LIFETIME = timedelta(minutes=10)


def _safe_next(request, default):
    """Return the next= target (GET or POST) if it's a safe internal URL."""
    nxt = request.POST.get("next") or request.GET.get("next")
    if nxt and url_has_allowed_host_and_scheme(
        nxt, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return nxt
    return default


def _rev(request, viewname, args=None):
    """``reverse()`` pinned to this request's instance namespace, so a dev-page
    view reverses explore URLs back onto /hw/dev/ (#47)."""
    return reverse(viewname, args=args, current_app=namespace_of(instance_of(request)))


@login_not_required
@fnal_login_required
def explore_switch_view(request):
    """The header's prod / dev switch (Chao 2026-11-20): ``?from=`` is the
    page it was clicked on, and the answer is that page on this URL's
    instance where it exists — an item this instance's mirror lacks goes to
    its type's page, a type or a hierarchy path it lacks to the Overview.
    Mirror reads only; decided at the click so no page pays for it."""
    inst = instance_of(request)
    ns = namespace_of(inst)
    home = reverse("explore:home", current_app=ns)
    path, _, query = request.GET.get("from", "").partition("?")
    try:
        rm = resolve(path)
    except Resolver404:
        return redirect(home)
    if rm.app_name != "explore" or rm.url_name in ("login", "login_poll", "switch"):
        return redirect(home)
    kw = rm.kwargs
    if "part_id" in kw:
        ptid = kw["part_id"].rsplit("-", 1)[0]
        if not HwdbComponentEvent.for_instance(inst).filter(
                part_type_id=ptid, part_id=kw["part_id"]).exists():
            return redirect(navigation.leaf_path_for(inst, ptid) or home)
    elif "part_type_id" in kw:
        if not HierarchyNode.for_instance(inst).filter(
                level=HierarchyNode.LEVEL_TYPE, part_type_id=kw["part_type_id"]).exists():
            return redirect(home)
    elif "trail" in kw:
        try:
            navigation.resolve(inst, kw["trail"])
        except Http404:
            return redirect(home)
    url = reverse(f"explore:{rm.url_name}", kwargs=kw, current_app=ns)
    return redirect(f"{url}?{query}" if query else url)


@login_not_required
def login_view(request):
    """Sign in with FNAL — the explore site's only login (ADR-0011).

    Starts a device flow with the ``login_user`` intent set, so completion
    (in ``login_poll_view``) provisions + logs in a Django user keyed on the
    credkey. An already-authenticated visitor skips straight to ``next``.
    """
    next_url = _safe_next(request, _rev(request, "explore:home"))
    if request.user.is_authenticated:
        return redirect(next_url)
    live = fnal_session.resume_flow(request, next_url, login_user=True)
    if live is None:
        try:
            start = flow.start()
        except Exception:
            logger.exception("FNAL device-flow start failed")
            return render(request, "hwdb/error.html", {"error_message": FNAL_UNAVAILABLE})
        fnal_session.set_flow(
            request, start.poll_body, timezone.now() + DEVICE_FLOW_LIFETIME, next_url,
            login_user=True, auth_url=start.auth_url, user_code=start.user_code,
        )
        live = (start.auth_url, start.user_code)
    return render(
        request,
        "explore/login.html",
        {
            "auth_url": live[0],
            "user_code": live[1],
            "poll_url": _rev(request, "explore:login_poll"),
        },
    )


@login_not_required
def login_poll_view(request):
    """One poll tick for the explore login. On completion, store the link and
    provision + log in the Django user. Returns JSON: pending / ok (+next) / error.
    """
    state = fnal_session.get_flow(request)
    if not state:
        return JsonResponse(
            {"status": "error", "detail": "no login in progress; reload to start"},
            status=404,
        )
    if datetime.fromisoformat(state["expires_at"]) <= timezone.now():
        fnal_session.clear_flow(request)
        return JsonResponse(
            {"status": "error", "detail": "login timed out; reload to start again"},
            status=410,
        )

    try:
        result = flow.poll(state["poll_body"])
    except Exception:
        logger.exception("FNAL device-flow poll failed")
        return JsonResponse({"status": "error", "detail": FNAL_UNAVAILABLE}, status=502)

    if result.outcome in ("pending", "slow_down"):
        return JsonResponse({"status": "pending"})

    try:
        login_result = flow.complete(result.auth or {})
    except Exception:
        logger.exception("FNAL device-flow completion failed")
        return JsonResponse({"status": "error", "detail": FNAL_UNAVAILABLE}, status=502)

    refused = verify_link(login_result)
    if refused:
        fnal_session.clear_flow(request)
        return JsonResponse({"status": "error", "detail": refused}, status=403)
    fnal_session.store_link(request, login_result)
    if state.get("login_user"):
        provision_and_login(request, login_result)
    next_url = state.get("next") or _rev(request, "explore:home")
    fnal_session.clear_flow(request)
    return JsonResponse({"status": "ok", "next": next_url})


@login_not_required
@fnal_login_required
def explore_tree_view(request):
    """The hierarchy homepage (#tree): the whole curated Region → Family →
    System → Subsystem → type tree in one expandable view, built from
    ``curation.yaml`` + the ``HierarchyNode`` mirror. Leaf rows link to their
    explorer page. Mirror-only (no live HWDB); session-login gated."""
    inst = instance_of(request)
    legacy = request.GET.get("node")  # old /explore/?node=<ptid> deep links
    if legacy:
        dest = navigation.leaf_path_for(inst, legacy)
        if dest:
            return redirect(dest)
    return render(request, "explore/tree.html", {
        "active_nav": "hierarchy",
        "tree": navigation.curated_tree(inst),
        "sidebar": navigation.sidebar_tree(inst, {}),
        "sync_state": HierarchySyncState.get(inst),
    })


@login_not_required
@fnal_login_required
def explore_view(request, trail=None):
    """Drill-in navigator over the curated DUNE hardware tree (ADR-0012, #40).

    A URL trail resolves to a node; folders render a breadcrumb + a grid of
    child cards, a component-type leaf renders the detail panel + plots. Reads
    the local mirror (no live HWDB on render). The legacy ``?node=<ptid>`` link
    permanently redirects to the node's path URL.
    """
    inst = instance_of(request)
    legacy = request.GET.get("node")
    if legacy:
        dest = navigation.leaf_path_for(inst, legacy)
        if dest:
            return redirect(dest)

    view = navigation.resolve(inst, trail)  # raises Http404 on an unknown path

    charts = []
    phys = date_setting = None       # #146: the Tests chart's date field + its Type View setting
    date_candidates = []
    leaf = view.get("leaf")
    is_shipping = bool(leaf and curation.is_shipping_type(inst, leaf.part_type_id))
    shipments = shipment_synced_at = shipment_summary = empty_boxes_page = None
    # New-box pane (issue #62) on write-enabled instances. The leaf page stays
    # mirror-only on render: the form's institution list lazy-loads via the
    # explore:institutions JSON endpoint when the pane is first opened.
    can_create_box = is_shipping and inst in settings.HWDB_WRITE_INSTANCES
    # ES config editor link (any leaf type, even ones without a config yet —
    # saving a config there is what marks a type as requiring an exec summary).
    can_edit_es = bool(leaf) and inst in settings.HWDB_WRITE_INSTANCES
    # Type-positions editor link (#69 follow-up): architects only. The flag
    # comes from a session-cached whoami, so the mirror-only render costs at
    # most one live call per session.
    can_edit_type = can_edit_es and _is_architect(request, inst)
    # Positions page (type-level change): administrators edit, architects clone (Hajime 2026-09-22)
    can_edit_positions = can_edit_es and _may_patch_type(request, inst)
    # #237: under each END of a cable type's drawing, what it plugs into, off the mirrored connections; a device
    # type opens its Cabling Guide with the positions this END goes to marked, where there is a guide to open (a
    # write instance), its own page otherwise
    end_types = cabling.end_types(inst, leaf) if leaf and leaf.category == "cable" else []
    for e in end_types:
        for t in e["types"]:
            t["url"] = (_rev(request, "explore:cable_map", args=[t["part_type_id"]])
                        + "?" + urlencode({"cable": leaf.part_type_id, "end": e["end"]}) if can_edit_es
                        else navigation.leaf_path_for(inst, t["part_type_id"]) or "")
    # #101: "Add to Shipments" — an override row on top of curation.yaml;
    # yaml-curated types can't be removed from the UI
    shipping_override = bool(leaf) and leaf.part_type_id in curation.shipping_overrides(inst)
    # #199: a consortium type — its production-status table is on the Detector tab
    is_consortium = bool(leaf) and curation.is_consortium_type(inst, leaf.part_type_id)
    consortium_override = bool(leaf) and leaf.part_type_id in curation.consortium_overrides(inst)
    # #200: the type's production plan as last read off HWDB — its Plan line
    # and the dashboard's plan lines (the browser-stored plan of #174 stays
    # the fallback for a type without one). Chao 2026-10-22: one Plan row per
    # status tracker when two list the type; the dashboard draws the first.
    type_plans = production.type_plans(inst, leaf.part_type_id) if leaf else []   # #206: P6 dates applied
    type_plan = type_plans[0]["plan"] if type_plans else None
    show_plans = bool(type_plans) and (can_edit_es or any(r["plan"] for r in type_plans))   # Chao 2026-10-27: one small table
    empty_pids = []
    if is_shipping:
        # Shipping extras — boxes are regular components too (charts/breakdown
        # below render like any other leaf); these panes add the box view.
        ptid = leaf.part_type_id
        rows = list(ShipmentItem.for_instance(inst).filter(part_type_id=ptid, n_contents__gt=0))
        _stamp_ship_status(inst, rows)
        # Empty boxes get their own paginated pane (they're mirrored too, but
        # kept out of the main table, summary cards and the Shipments tab).
        # Paged by ?bpage= — ?page= belongs to the components table.
        empty_boxes_page = Paginator(
            ShipmentItem.for_instance(inst).filter(part_type_id=ptid, n_contents=0),
            50).get_page(request.GET.get("bpage"))
        empty_boxes_page.object_list = _stamp_ship_status(inst, list(empty_boxes_page.object_list))
        if can_create_box:
            # "Use an existing box" picker — newest empty boxes first.
            empty_pids = list(
                ShipmentItem.for_instance(inst)
                .filter(part_type_id=ptid, n_contents=0)
                .order_by("-part_id").values_list("part_id", flat=True)[:200])
        shipments = rows
        # Sync marker on the leaf — NOT inferred from rows, so a synced type with
        # 0 non-empty boxes reads as synced (no auto-sync loop).
        shipment_synced_at = leaf.shipments_synced_at
        in_transit = sum(1 for r in rows if r.ship_bucket == "transit")
        delivered = sum(1 for r in rows if r.ship_bucket == "delivered")
        shipment_summary = {
            "total": len(rows), "in_transit": in_transit, "delivered": delivered,
        }
    # Chao 2026-10-08: a consortium type holds no items of its own any more
    # (its lists and organizer checklists are type images) — no charts,
    # breakdowns or items table for it
    if leaf and leaf.tests_synced_at and not is_consortium:
        ptid = leaf.part_type_id
        comp_chart = chart_config(
            slug=f"{ptid}_comp", name="Items updated", href="",
            ranges=component_update_progress(inst, ptid),
        )
        comp_chart["caption"] = (
            "By HWDB last-updated date (status change / QC upload bumps it), "
            "not the original mint date."
        )
        # Status / QC-flag overlay menu (#52) — mirror-only, precomputed so the
        # selector swaps series client-side without a reload.
        comp_chart["filters"] = component_update_filters(inst, ptid)
        phys = physics_date_field(inst, ptid)
        test_chart = chart_config(
            slug=f"{ptid}_test",
            name="Tests performed" if phys else "Tests recorded",
            href="", ranges=component_type_progress(inst, ptid),
        )
        test_chart["caption"] = (
            f"By physics test date (test_data “{phys}”), faceted by test type."
            if phys else
            "By HWDB record date (upload time, not physics test date), "
            "faceted by test type."
        )
        test_chart["date_field"] = True    # #146: the card carries the test-date-field control
        charts = [comp_chart, test_chart]
        if type_plan and (type_plan["needed"] is not None or type_plan["completed_by"] or type_plan["needed_by"]):
            for c in charts:   # Chao 2026-10-22: the tests chart takes the plan lines too, not the items chart alone
                c["plan"] = {
                    "total": type_plan["needed"] if type_plan["needed"] is not None else "",
                    "done": type_plan["completed_by"][:7], "need": type_plan["needed_by"][:7],   # the plan lines are months
                    "url": _rev(request, "explore:production_plan", args=[ptid])}
        date_setting = TestDateSetting.for_instance(inst).filter(part_type_id=ptid).first()
        if can_edit_type:
            date_candidates = events.test_date_candidates(inst, ptid)

    # Paginated parts table for a synced non-shipping leaf — every component of
    # the type from the mirror (HwdbComponentEvent), each row opening its part
    # page. Mirror-backed like the box table, so no live HWDB on render.
    parts_page = None
    breakdowns, qc_flags = [], []
    if leaf and leaf.tests_synced_at and not is_consortium:
        parts_page = _items_page(request, inst, leaf.part_type_id)
        # Mirror-only categorical breakdowns (status / manufacturer / institution)
        # + binary QC flags (#51).
        breakdowns = component_breakdowns(inst, leaf.part_type_id)
        qc_flags = component_qc_flags(inst, leaf.part_type_id)
    sub_items = None
    if view["kind"] == "subsystem":   # #221: the subsystem's items, all its types in one table
        parts_page, sub_items = _subsystem_items(request, inst, view["ctx"])

    # htmx pager clicks swap just their pane (keyed by hx-target), so the page
    # keeps its scroll position instead of reloading and jumping to the top.
    if getattr(request, "htmx", False):
        fragment = {"parts-pane": "explore/_parts_table.html",
                    "empty-boxes-pane": "explore/_empty_boxes_table.html",
                    "sub-items-pane": "explore/_subsystem_items.html",
                    }.get(request.htmx.target)
        if fragment:
            return render(request, fragment, {
                "parts_page": parts_page, "empty_boxes_page": empty_boxes_page,
                "sub_items": sub_items})

    return render(
        request,
        "explore/explore.html",
        {
            "view": view,
            "sidebar": navigation.sidebar_tree(inst, view["ctx"]),
            "leaf": leaf,
            "leaf_watching": bool(leaf) and watches.is_watched(
                inst, activity.actor_of(request),
                part_type_id=leaf.part_type_id),
            "charts": charts,
            "parts_page": parts_page,
            "sub_items": sub_items,
            "breakdowns": breakdowns,
            "qc_flags": qc_flags,
            "is_shipping": is_shipping,
            "shipments": shipments,
            "shipment_synced_at": shipment_synced_at,
            "shipment_summary": shipment_summary,
            "empty_boxes_page": empty_boxes_page,
            "can_create_box": can_create_box,
            "can_edit_es": can_edit_es,
            "can_edit_type": can_edit_type, "can_edit_positions": can_edit_positions,
            "end_types": end_types,
            "phys_label": phys,                       # #146
            "date_setting": date_setting,
            "date_setting_path": list(date_setting.path) if date_setting else None,
            "date_candidates": date_candidates,
            "date_styles": TestDateSetting.STYLES,
        "shipping_override": shipping_override,
        "is_consortium": is_consortium,
        "consortium_override": consortium_override,
        # the dropdown is read-only when the current class comes from the yaml
        "class_locked": (is_shipping and not shipping_override) or (is_consortium and not consortium_override),
        "status_url": _rev(request, "explore:production_status", args=[leaf.part_type_id]) if is_consortium else "",
        "resources_url": _rev(request, "explore:production_resources", args=[leaf.part_type_id]) if is_consortium else "",   # #213
        "type_items_url": _rev(request, "explore:type_items", args=[leaf.part_type_id]) if leaf and not is_consortium else "",   # #213: the Items page off the "Items in HWDB" count (Chao 2026-11-10)
        "list_url": _rev(request, "explore:production_list", args=[leaf.part_type_id]) if is_consortium else "",
        "type_plans": type_plans,
        "show_plans": show_plans,
        "plan_url": _rev(request, "explore:production_plan", args=[leaf.part_type_id]) if leaf else "",
            "empty_pids": empty_pids,
            # Deep-link the part type to this instance's FNAL web UI.
            "hwdb_ui_base": settings.HWDB_PROFILES[inst]["ui"],
            "sync_state": HierarchySyncState.get(inst),
        },
    )


@login_not_required
@fnal_login_required
def explore_hierarchy_view(request):
    """The detector hierarchy chart (#55): the consortium component-type
    chart, rendered server-side as SVG from its spec in ``chart_specs/``.
    The chart model is instance-independent; the node → part-type mapping
    (#58) and sidebar are per-instance."""
    inst = instance_of(request)
    if request.GET.get("tab") == "status":   # the production status used to be a tab here (2026-10-08)
        return redirect(_rev(request, "explore:production_overview"))
    return render(request, "explore/hierarchy.html", {
        "active_nav": "detector",
        "sidebar": navigation.sidebar_tree(inst, {}),
        "chart": charts.svg_chart("fd-vd-v11"),
        "type_mapping": charts.type_mapping("fd-vd-v11", inst),
    })


@login_not_required
@fnal_login_required
def explore_production_overview_view(request):
    """#199 / Chao 2026-10-08: the Detector area's second page — every
    consortium's production-status table as last read (mirror only),
    one consortium at a time. ``/status/<type>/`` is a
    consortium's own live page."""
    inst = instance_of(request)
    status_types = _production_status_list(request, inst)
    # Chao 2026-10-22: HD and VD sub-tabs when the trackers span more than one
    # detector (an unnamed one lands under "Other"); hidden otherwise
    present = {c["detector"] for c in status_types}
    detectors = [d for d in ("HD", "VD", "") if d in present]
    return render(request, "explore/production_overview.html", {
        "active_nav": "production",
        "sidebar": navigation.sidebar_tree(inst, {}),
        "side_hidden": True,
        "status_types": status_types,
        "detectors": detectors if len(detectors) > 1 else [],
        "can_edit": inst in settings.HWDB_WRITE_INSTANCES,   # Chao 2026-11-04: the ✎ on a row without a plan, as on the live page
        "is_admin": bool(status_types) and inst in settings.HWDB_WRITE_INSTANCES and _is_admin(request, inst),   # Chao 2026-12-04: Roles on a table's heading line
    })


@login_not_required
@fnal_login_required
def explore_production_schedule_view(request):
    """#206 / Chao 2026-10-22: the Detector area's third page — the P6
    schedule as last uploaded, every activity in a filterable table
    (sheet, detector, id, name, date), and the architect's upload form."""
    inst = instance_of(request)
    acts = list(P6Activity.objects.order_by("sheet", "pk"))   # pk = the spreadsheet's order within a sheet
    return render(request, "explore/production_schedule.html", {
        "active_nav": "production",
        "sidebar": navigation.sidebar_tree(inst, {}),
        "side_hidden": True,
        "p6": p6.current(),
        "activities": acts,
        "sheets": sorted({a.sheet for a in acts}),
        "can_upload_p6": _is_architect(request, inst),
        "pending": request.session.get("p6_pending"),   # an upload held back for confirmation
    })


@login_not_required
@fnal_login_required
@require_POST
def explore_production_p6_view(request):
    """#206 (Anselmo 2026-10-20): upload the month's P6 activities
    spreadsheet — parsed into the project-wide P6 table (every row
    replaced), the file not kept. Architects, from the schedule page."""
    inst = instance_of(request)
    back = _rev(request, "explore:production_schedule")
    if not _is_architect(request, inst):
        return HttpResponseForbidden("Uploading the P6 schedule needs the architect flag.")
    # Chao 2026-10-22: a file that drops many current activities, or one a plan
    # names, is held in the session and the page asks before it replaces the table
    if request.POST.get("discard"):
        request.session.pop("p6_pending", None)
        return redirect(back)
    if request.POST.get("confirm"):
        pending = request.session.pop("p6_pending", None)
        if not pending:
            messages.error(request, "Nothing waiting to be confirmed — choose the file again.")
            return redirect(back)
        rows, name = p6.from_json(pending["rows"]), pending["filename"]
    else:
        f = request.FILES.get("file")
        if f is None:
            messages.error(request, "Choose the P6 .xlsx file first.")
            return redirect(back)
        try:
            rows = p6.parse(f.name, f.read())
        except p6.P6Error as e:
            messages.error(request, f"P6 schedule not read — {e}")
            return redirect(back)
        name = f.name
        diff = p6.compare(rows)
        if diff and diff["warn"]:
            request.session["p6_pending"] = {"rows": p6.to_json(rows), "filename": name, "diff": diff}
            return redirect(back)
    actor = activity.actor_of(request)
    up = p6.replace(rows, actor, name)
    activity.log(inst, ActivityEvent.KIND_CURATION,
                 f"P6 schedule uploaded: {name}, {up.n_rows} activities", actor=actor)
    messages.success(request, f"P6 schedule read — {up.n_rows} activities from {name}.")
    return redirect(back)


def _issue_coordinator(request, refresh=False) -> bool:
    """#268 (Chao 2026-12-19): a coordinator of the issues — a login holding
    any ``*-coordinator`` role in HWDB, the roles that keep the production
    tables (#259). Prod's roles whichever instance the page is on (mine):
    the issues are one list, and dev's roles are given out to try things
    with. Off the session's copy of the roles, HWDB asked only when there
    is none, or to ``refresh`` it; an account whose roles cannot be read is
    no coordinator — nothing behind this gate would refuse it. #274: one
    the Explorer's copy of HWDB's people has as a coordinator is one
    without HWDB being asked; the copy is as old as its last refresh, so
    anyone it does not show as one is asked of HWDB as before."""
    if not refresh and any(is_coordinator(r) for r in people.roles_of(activity.actor_of(request)) or []):
        return True
    api = None
    if refresh or not isinstance(request.session.get("hwdb_roles_prod"), list):
        try:
            api = FnalDbApiClient(settings.HWDB_PROFILES["prod"]["api"], mint_for(request))
        except (FnalLinkRequired, FnalUnavailable):
            return False
    return any(is_coordinator(r.get("name")) for r in _my_roles(request, "prod", api, refresh=refresh) or [])


def _issue_may(request, issue, need="") -> dict:
    """What this login may do to the issue (``issues.may``). Its opener
    needs no read of HWDB; a write about to be refused for want of
    ``need`` ("edit", "status") has the roles read again first — the
    session's copy may predate a grant."""
    actor = activity.actor_of(request)
    may = issues.may(issue, actor, False)
    if not may["edit"]:
        may = issues.may(issue, actor, _issue_coordinator(request))
    if need and not may[need]:
        may = issues.may(issue, actor, _issue_coordinator(request, refresh=True))
    return may


def _issue_or_404(number) -> Issue:
    issue = Issue.objects.filter(pk=number).first()
    if issue is None:
        raise Http404("No such issue.")
    return issue


_ISSUE_KEYS = ("state", "c", "impact", "status", "who", "me", "sort", "q", "g", "v")


def _issue_query(request) -> tuple[dict, str]:
    """What the issues' address picks, tidied — the list's and the export's
    alike: ``q``, a value per ``_ISSUE_KEYS`` ("" where the address has
    none or the default), and the state, "open" unless "closed" or "all"."""
    q = {k: (request.GET.get(k) or "").strip() for k in _ISSUE_KEYS}
    state = q["state"] if q["state"] in ("closed", "all") else "open"
    q["state"] = "" if state == "open" else state   # open is the address without it
    q["v"] = "timeline" if q["v"] == "timeline" else ""
    q["g"] = q["g"] if q["g"] in dict(issues.GROUPS) else ""
    q["me"] = q["me"] if q["me"] in dict(issues.MINE) else ""
    if q["status"] and state != "all" and (q["status"] in issues.OPEN) != (state == "open"):
        q["status"] = ""
    return q, state


@login_not_required
@fnal_login_required
def explore_issues_view(request):
    """#269 / #270 (Chao 2026-12-19: the pages "closely resemble the Github
    UI … The list issue page should be like github too, don't group it like
    the production table"): the issues as GitHub lists them — Open, Closed
    and All, a row an issue, and over them a search of the words and a
    menu per filter: consortium, impact, status, responsible, and the
    order. #271: the same issues as a Timeline (``?v=timeline``) — a bar an
    issue on a time axis, cut by the statuses it held — and Group, by
    consortium, for either view (Chao: "a group by button/list which can
    also be applied to the list view"). All of it in the address. The same
    list on every instance."""
    q, state = _issue_query(request)
    base = _rev(request, "explore:issues")

    def url(**over):
        params = {k: v for k in _ISSUE_KEYS if (v := over.get(k, q[k]))}
        return base + ("?" + urlencode(params) if params else "")

    def menu(key, title, options, toggle=True):
        # a menu: its options as links, the picked one ticked — and picking it again takes it off
        return {"title": title, "on": any(v and v == q[key] for v, _ in options),
                "options": [{"label": label, "on": v == q[key], "url": url(**{key: "" if toggle and v == q[key] else v})}
                            for v, label in options]}

    listed = issues.consortia()
    names = people.names()
    found = issues.search(state, q["c"], q["impact"], q["status"], q["who"], q["q"], q["sort"], among=listed,
                          me=activity.actor_of(request), mine=q["me"])
    return render(request, "explore/issues.html", {
        "active_nav": "issues",
        "sidebar": True,       # the page's own: its `side` block, not the folders
        "side_shown": True,
        "state": state,
        "view": q["v"] or "list",
        "q": q["q"],
        "kept": [(k, q[k]) for k in _ISSUE_KEYS if k != "q" and q[k]],   # the search form's hidden fields
        "open_url": url(state="", status=""),
        "closed_url": url(state="closed", status=""),
        "all_url": url(state="all"),
        "list_url": url(v=""),
        "timeline_url": url(v="timeline"),
        "clear_url": url(c="", impact="", status="", who="", q="") if any(q[k] for k in ("c", "impact", "status", "who", "q")) else "",
        "filters": [menu("c", "Consortium", [(c["id"], c["name"]) for c in listed]),
                    menu("impact", "Impact", [(i, i) for i in issues.IMPACTS]),
                    menu("status", "Status", [(k, label) for k, label, is_open in issues.STATUSES
                                              if state == "all" or is_open == (state == "open")]),
                    menu("who", "Responsible", sorted(((r, people.name_of(r, names)) for r in issues.responsibles()),
                                                      key=lambda o: (o[1].lower(), o[1])))],
        # #275: the issues that are this login's, one way or another — the sidebar's links, as GitHub has them at the left (Chao 2026-12-21), "All issues" first
        "me": q["me"],
        "mine": [{"key": k, "label": label, "on": k == q["me"], "url": url(me=k)} for k, label in [("", "All issues")] + issues.MINE],
        "arrange": [menu("g", "Group", issues.GROUPS), menu("sort", "Sort", issues.SORTS, toggle=False)],
        # #272: the list as a file — what the tab, the filters, the search and the order leave, whatever the view or the grouping
        "exports": [(fmt, _rev(request, "explore:issues_export", [fmt]) + url(v="", g="").removeprefix(base)) for fmt in ("csv", "xlsx")],
        "statuses": issues.STATUSES,
        "chart": issues.timeline(found["rows"]) if q["v"] else None,
        "groups": issues.grouped(found["rows"], q["g"], among=listed),
        "n_open": found["n_open"], "n_closed": found["n_closed"],
        "names": names,   # #274: a username's full name
    })


@login_not_required
@fnal_login_required
def explore_issues_export_view(request, fmt):
    """#272: the issues as a file, ``export.csv`` or ``export.xlsx`` — the
    ones the list shows at the same address: the tab's, passed through the
    filters and the search, in its order. The workbook has the threads'
    lines on a second sheet. The Explorer is the only place the issues
    are (#268): this is how they leave it."""
    if fmt not in ("csv", "xlsx"):
        raise Http404
    q, state = _issue_query(request)
    listed = issues.consortia()
    rows = issues.search(state, q["c"], q["impact"], q["status"], q["who"], q["q"], q["sort"], among=listed,
                         me=activity.actor_of(request), mine=q["me"])["rows"]
    names = people.names()
    if fmt == "csv":
        resp = HttpResponse(issues.export_csv(rows, listed, names).encode("utf-8-sig"), content_type="text/csv; charset=utf-8")   # the mark: Excel reads it as UTF-8
    else:
        resp = HttpResponse(issues.export_xlsx(rows, listed, names),
                            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    resp["Content-Disposition"] = f'attachment; filename="Issues_{state}_{timezone.localdate():%Y-%m-%d}.{fmt}"'
    return resp


@login_not_required
@fnal_login_required
def explore_issue_view(request, number):
    """#269 / #270: an issue's page, GitHub's — its title and state, the
    thread (the description, then the comments and the status changes in
    order of date) with the comment box under it, and its fields beside.
    Edit, the status select and a comment's own Edit and Delete for those
    who may."""
    issue = _issue_or_404(number)
    actor = activity.actor_of(request)
    coordinator = _issue_coordinator(request)
    thread = issues.thread(issue)
    for line in thread["lines"]:
        line["mine"] = bool(line["text"]) and issues.may_change(line["event"], actor, coordinator)
    issues.seen(issue, actor)   # #275: one who follows it has read it to now
    return render(request, "explore/issue.html", {
        "active_nav": "issues",
        "sidebar": navigation.sidebar_tree(instance_of(request), {}),
        "side_hidden": True,
        "issue": issue,
        "status": {"key": issue.status, "label": issues.STATUS_LABEL.get(issue.status, issue.status), "state": issues.state_of(issue.status)},
        "consortium": issues.consortium_of(issue),
        "thread": thread,
        "statuses": issues.STATUSES,
        "today": timezone.localdate().isoformat(),
        "actor": actor,
        "may": issues.may(issue, actor, coordinator),
        "names": people.names(),   # #274: a username's full name
        "subscribed": issues.subscribed(issue, actor),
        "people": people.offered(),   # #275: whom typing @ in a text offers
    })


@login_not_required
@fnal_login_required
def explore_issue_edit_view(request, number=None):
    """#269: the form of an issue — a new one, any login's to open, or one
    to edit, its opener's and a coordinator's. A form with something wrong
    comes back as typed. A new one is opened with the status picked on
    the form (Chao 2026-12-21), Needs discussion unless another is."""
    issue = _issue_or_404(number) if number else None
    if issue and not _issue_may(request, issue, "edit" if request.method == "POST" else "")["edit"]:
        return HttpResponseForbidden("Editing an issue is for the login that opened it and for coordinators.")
    # the production page's tables, by detector — and the issue's own, should it be there no longer
    listed = issues.consortia()
    if issue and issue.consortium not in {c["id"] for c in listed}:
        listed.append(issues.consortium_of(issue, listed))
    fields, error = None, ""
    names = people.names()
    # a new issue's status (Chao 2026-12-21), Needs discussion unless picked; one being edited has its own, set on its page
    status = request.POST.get("status") if request.POST.get("status") in issues.STATUS_LABEL else issues.NEW
    if request.method == "POST":
        fields, error = issues.clean(request.POST, {c["id"] for c in listed})
        if not error:
            fields["responsible"] = people.username_of(fields["responsible"], names)   # #274: a person picked is kept as their username
            if issue:
                # #275: an edit calls those its description now mentions and did not, and its responsible when that changes
                called = issues.mentions(fields["description"], names) - issues.mentions(issue.description, names)
                if fields["responsible"] != issue.responsible and fields["responsible"] in names:
                    called.add(fields["responsible"])
                for k, v in fields.items():
                    setattr(issue, k, v)
                issue.save()
                issues.call(issue, called, but=activity.actor_of(request))
            else:
                issue = issues.open_issue(fields, activity.actor_of(request), status=status)
            return redirect(_rev(request, "explore:issue", [issue.pk]))
    return render(request, "explore/issue_edit.html", {
        "active_nav": "issues",
        "sidebar": navigation.sidebar_tree(instance_of(request), {}),
        "side_hidden": True,
        "issue": issue,
        "f": fields or issue or {},
        "error": error,
        "consortia": [(label, [c for c in listed if c["detector"] == det]) for det, label in issues.DETECTORS],
        "other": issues.OTHER,   # #273: for an issue that is no production table's
        "statuses": issues.STATUSES,
        "status": status,
        "impacts": issues.IMPACTS,
        # #274: the responsible is picked from HWDB's active people as the Explorer has them, and one picked before is shown as picking writes it, "Full Name (username)"
        "responsible": people.label(fields["responsible"] if fields else getattr(issue, "responsible", ""), names),
        "people": people.offered(),
    })


@login_not_required
@fnal_login_required
@require_POST
def explore_issue_comment_view(request, number):
    """#270: a line onto an issue's thread from the box under it — a
    comment, any login's; a status, its opener's, its responsible's and a
    coordinator's, as of today or of the past date beside it; or the two
    in one save (GitHub's "Close with comment"). The select comes as the
    page drew it (``was``): a status is asked for only where it differs,
    or a date is given — so a comment written while another login set the
    status does not set it back."""
    issue = _issue_or_404(number)
    back = _rev(request, "explore:issue", [issue.pk])
    status, typed, day = request.POST.get("status") or "", (request.POST.get("date") or "").strip(), None
    if status == (request.POST.get("was") or "") and not typed:
        status = ""
    if status:
        if not _issue_may(request, issue, "status")["status"]:
            return HttpResponseForbidden("An issue’s status is set by the login that opened it, its responsible and coordinators.")
        if status not in issues.STATUS_LABEL:
            messages.error(request, "Pick the status from the list.")
            return redirect(back)
        if typed:
            try:
                day = datetime.strptime(typed, "%Y-%m-%d").date()
            except ValueError:
                day = None
            if day is None or day > timezone.localdate():
                messages.error(request, "A status is dated today or before.")
                return redirect(back)
    event = issues.add(issue, activity.actor_of(request), text=request.POST.get("text") or "", status=status, day=day)
    if event is None:
        messages.error(request, "Nothing to add: write a comment, or pick another status.")
        return redirect(back)
    return redirect(f"{back}#e{event.pk}")


@login_not_required
@fnal_login_required
@require_POST
def explore_issue_comment_edit_view(request, number, event_id):
    """#270: a comment's new text, or its deletion (``delete``) — its
    author's and a coordinator's. A deleted comment keeps its line."""
    issue = _issue_or_404(number)
    event = issue.events.filter(pk=event_id).first()
    if event is None:
        raise Http404("No such comment.")
    actor = activity.actor_of(request)
    if not (issues.may_change(event, actor, False) or _issue_coordinator(request) or _issue_coordinator(request, refresh=True)):
        return HttpResponseForbidden("A comment is edited and deleted by the login that wrote it and by coordinators.")
    if request.POST.get("delete"):
        issues.delete_comment(event, actor)
    else:
        issues.edit_comment(event, request.POST.get("text"))
    return redirect(_rev(request, "explore:issue", [issue.pk]) + f"#e{event.pk}")


@login_not_required
@fnal_login_required
@require_POST
def explore_issue_date_view(request, number, event_id):
    """#273 (Chao 2026-12-19: "the creator/responsible person can also edit
    the dates later"): move a status line of an issue's thread — its
    opening too — to another day, today or before. Theirs who set the
    status: its opener, its responsible, a coordinator. With ``delete``
    the status is taken off the issue's history instead (Chao 2026-12-21:
    a closing before a reopening "will show on the timeline which mess up
    the reports"), by the same people; the opening's stays."""
    issue = _issue_or_404(number)
    event = issue.events.filter(pk=event_id).exclude(status="").first()
    if event is None:
        raise Http404("No such status.")
    back = _rev(request, "explore:issue", [issue.pk])
    if not _issue_may(request, issue, "status")["status"]:
        return HttpResponseForbidden("A status’ date is changed, and a status deleted, by the login that opened the issue, its responsible and coordinators.")
    if request.POST.get("delete"):
        if not issues.delete_status(event, activity.actor_of(request)):
            messages.error(request, "An issue keeps its first status.")
        return redirect(f"{back}#e{event.pk}")
    try:
        day = datetime.strptime((request.POST.get("date") or "").strip(), "%Y-%m-%d").date()
    except ValueError:
        day = None
    if day is None or day > timezone.localdate():
        messages.error(request, "A status is dated today or before.")
        return redirect(back)
    issues.set_date(event, day)
    return redirect(f"{back}#e{event.pk}")


@login_not_required
@fnal_login_required
@require_POST
def explore_issue_preview_view(request):
    """#270: a description or a comment as it will read — the Preview tab
    of the box it is written in. The page's own Markdown (raw HTML stays
    text), a person's @username marked as the page marks it (#275)."""
    return HttpResponse(issues.mentions_html(clmd_block(request.POST.get("text") or ""), people.names()))


@login_not_required
@fnal_login_required
@require_POST
def explore_issue_subscribe_view(request, number):
    """#275 (Chao 2026-12-21: "user can also subscribe to an issue"):
    follow an issue, or with ``on`` empty follow it no more — any login,
    for itself."""
    issue = _issue_or_404(number)
    issues.subscribe(issue, activity.actor_of(request), on=bool(request.POST.get("on")))
    return redirect(_rev(request, "explore:issue", [issue.pk]))


@login_not_required
@fnal_login_required
def explore_people_view(request):
    """#274 (Chao 2026-12-19: "scrape all user information from HWDB and
    make a new user table so that we don't need the HWDB for the users"):
    HWDB's people as the Explorer has them — name, username, roles, flags
    — the active ones (Chao: "only show active users"), with a search of
    the words and a filter by role and by flag (Chao: "search by
    adminstrator / architect"), and when they were last read. A POST
    reads them again from prod with this login's token, by ``what`` (Chao:
    "one for full refresh, and one for the cheap refresh without flags …
    a button on each row that only refresh for that person"): nothing,
    the two lists — names and roles, two calls; ``flags``, each person's
    flags too, a call a person; ``one``, the person ``user_id`` alone, a
    call, answered with the page again. The first two stream their
    progress as lines of text; a line that starts "Not refreshed" says
    why nothing changed. Any login reads the page, from More in the top
    menu; its refreshes are for HWDB's administrators — prod's flag, as
    ``whoami`` gives it — who alone see the buttons, anyone else being
    refused (Chao 2026-12-21: "The people page can be viewed by anyone,
    but the 'refresh' buttons can only be seen by administrators"; two
    days before, the whole page was theirs). The people are prod's — HWDB's dev has a user table of its
    own, with other ids, roles and flags, which is not copied — so on dev
    the page lists no one and reads nothing (Chao 2026-12-19: "if it's dev
    it's not the people on dev (or show an empty table)"), and links
    prod's."""
    if instance_of(request) != "prod":
        # the copy is prod's: dev's page shows no one and reads nothing, and says where the people are
        return render(request, "explore/people.html", {
            "active_nav": "people", "sidebar": navigation.sidebar_tree(instance_of(request), {}), "side_hidden": True,
            "prod_url": reverse("explore:people", current_app=namespace_of("prod")),
        })
    admin = _is_admin(request, "prod")
    if request.method == "POST" and not admin:
        return HttpResponseForbidden("Reading the people again from HWDB needs the HWDB administrator flag.")
    q, role, flag = (" ".join((request.GET.get(k) or "").split()) for k in ("q", "role", "flag"))
    if request.method == "POST":
        what = request.POST.get("what") or ""
        try:
            api = FnalDbApiClient(settings.HWDB_PROFILES["prod"]["api"], mint_for(request))
        except FnalLinkRequired:
            return redirect(f"{reverse('hwdb:link')}?{urlencode({'next': request.get_full_path(), 'reason': 'expired'})}")
        except FnalUnavailable:
            if what != "one":
                return HttpResponse(f"Not refreshed — {FNAL_UNAVAILABLE}\n", content_type="text/plain; charset=utf-8")
            messages.error(request, FNAL_UNAVAILABLE)
            return redirect(request.get_full_path())
        if what == "one":
            uid = request.POST.get("user_id") or ""
            try:
                person = people.refresh_one(api, int(uid)) if uid.isdigit() else None
                if person is None:
                    raise Http404("No such person.")
                messages.success(request, f"{person.full_name} read from HWDB" + (" — inactive, so no longer listed." if person.active is False else "."))
            except requests.RequestException as e:
                messages.error(request, f"Not read from HWDB — {_hwdb_error_detail(e)}")
            except ValueError as e:
                messages.error(request, str(e))
            return redirect(f"{request.get_full_path()}#p{uid}")

        def lines():
            try:
                yield from people.refresh(api, flags=what == "flags")
            except requests.RequestException as e:
                yield f"Not refreshed — HWDB’s people could not be read: {_hwdb_error_detail(e)}\n"
            except ValueError as e:
                yield f"Not refreshed — {e}\n"
            except Exception as e:
                logger.exception("people refresh crashed")
                yield f"Not refreshed — {e}\n"

        return StreamingHttpResponse(lines(), content_type="text/plain; charset=utf-8")
    found = people.listing(q, role, flag)
    return render(request, "explore/people.html", {
        "active_nav": "people",
        "sidebar": navigation.sidebar_tree(instance_of(request), {}),
        "side_hidden": True,
        "admin": admin,
        "q": q,
        "role": role,
        "flag": flag,
        "flags": found["flags"],
        "rows": found["rows"],
        "n": found["n"],
        "n_inactive": found["n_inactive"],
        "roles": found["roles"],
        "synced_at": people.synced_at(),
    })


def _kept_by_dependency(request, inst, tid=None) -> set[str]:
    """#265 (Chao 2026-12-17: "it seems it sometimes remember and sometimes
    not"): the tables this login keeps arranged by dependency, on this
    instance — in the session, so a page comes arranged at its first load
    whatever link led to it. ``?a=dep`` or ``?a=list`` in the address is
    for table ``tid``: it wins over what is kept and becomes it."""
    key = f"ps_dep_{inst}"
    kept = set(request.session.get(key) or [])
    a = request.GET.get("a")
    if tid and a in ("dep", "list") and (a == "dep") != (tid in kept):
        kept ^= {tid}
        request.session[key] = sorted(kept)
    return kept


def _production_cached_table(inst, tid, today=None, by_dependency=False):
    """A consortium type's cached component list and the table drawn off it,
    the cached plans and the mirror's counts — ``(None, None)`` for a list
    never read. No HWDB call. ``by_dependency`` (#265): the rows arranged
    by what goes into what, where the list has such a link."""
    lst = ProductionList.for_instance(inst).filter(part_type_id=tid).first()
    if lst is None:
        return None, None
    rows = production.normalize_list({"rows": lst.rows})   # a row cached before 2026-11-20's fix may lack keys
    # a shipping type is no assembly (Chao 2026-12-17) — also for links kept before that was so
    shipping = curation.shipping_among(inst, lst.parts)
    parts = {a: kids for a, kids in lst.parts.items() if a not in shipping}
    lst.can_arrange = production.has_dependencies(rows, parts)
    if by_dependency and lst.can_arrange:
        rows = production.by_dependency(rows, parts)
    ids = production.type_ids(rows)
    plans = production.apply_p6(production.row_plans(inst, rows, tid))
    return lst, production.table(rows, plans, production.counts(inst, ids), production.names(inst, ids),
                                 today or timezone.localdate(), production.row_typed(inst, rows, tid),
                                 production.cached_batch(inst, plans), parts)   # #266: the links again, for what a part inherits


@login_not_required
@fnal_login_required
def explore_production_export_view(request, part_type_id, fmt):
    """Chao 2026-12-03: a consortium's production table as a file,
    ``export.csv`` or ``export.xlsx`` — every row and column, off the
    caches as the overview draws it (the live page has just rewritten
    them), so no HWDB call."""
    inst = instance_of(request)
    lst, table = _production_cached_table(inst, part_type_id)
    if lst is None or fmt not in ("csv", "xlsx"):
        raise Http404
    node = HierarchyNode.for_instance(inst).filter(
        level=HierarchyNode.LEVEL_TYPE, part_type_id=part_type_id).first()
    name = (node.name if node else "") or part_type_id
    if fmt == "csv":
        resp = HttpResponse(production.export_csv(table).encode("utf-8-sig"), content_type="text/csv; charset=utf-8")   # the mark: Excel reads it as UTF-8
    else:
        resp = HttpResponse(production.export_xlsx(table, name),
                            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    stem = re.sub(r"[^A-Za-z0-9.-]+", "_", name).strip("_") or part_type_id
    resp["Content-Disposition"] = f'attachment; filename="Production_status_{stem}_{timezone.localdate():%Y-%m-%d}.{fmt}"'
    return resp


def _each_type(inst, bearer, tids, work) -> list:
    """``work(api, type id)`` for each type, six at a time, a client per
    worker — the results in the types' order."""
    tls = local()

    def _init():
        tls.client = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)
    with ThreadPoolExecutor(max_workers=6, initializer=_init) as pool:
        return list(pool.map(lambda t: work(tls.client, t), tids))


def _type_record(api, tid):
    """A type's record, or the words of why it could not be read."""
    try:
        data = api.get_component_type(tid).get("data")
    except requests.RequestException as e:
        return str(_hwdb_error_detail(e))
    return data if isinstance(data, dict) else str(data or "no record")


def _add_type_role(api, tid, role_id: int) -> tuple[str, str]:
    """Add a role to a type's roles and leave the rest of the type as it is
    (Hajime 2026-12-04: "we should keep the existing info when patching …
    connectors, specs, manufacturers, and roles") — the type read fresh,
    its envelope echoed with the role appended, the connectors left out as
    for a datasheet change (HWDB refuses their echo once items hold the
    positions), and the Item Specs template too: HWDB stores a new spec
    version for every PATCH that carries it, changed or not, which read to
    the types' owners as a change of their specs (Hajime 2026-12-08), and
    without it keeps the template and stores none (dev 2026-12-08,
    Z00100600001 sent back unchanged). HWDB's "OK" is not taken at its word: the type is read
    again, and a role that is still missing is an error that says what was
    sent. Adding only — the PATCH does not take a role away: one left out of
    the list stays on the type (Chao on dev 2026-12-04, Hajime the same; the
    question is with Vladimir), so a role is removed in HWDB's own pages.
    ``("done" | "same" | "error", HWDB's words)``."""
    record = _type_record(api, tid)
    if not isinstance(record, dict):
        return "error", record
    payload = _type_patch_envelope(record, {})
    del payload["connectors"], payload["properties"]
    if role_id in payload["roles"]:
        return "same", ""
    payload["roles"].append(role_id)
    try:
        body = api.patch_component_type(tid, payload)
    except requests.RequestException as e:
        return "error", str(_hwdb_error_detail(e))
    if body.get("status") != "OK":
        return "error", str(body.get("data") or body)
    after = _type_record(api, tid)
    if not isinstance(after, dict):
        return "error", f"changed, but not read back — {after}"
    if role_id not in _type_patch_envelope(after, {})["roles"]:
        return "error", f"HWDB answered OK but did not add the role (role ids sent: {', '.join(str(r) for r in payload['roles'])})"
    return "done", ""


@login_not_required
@fnal_login_required
def explore_production_roles_view(request, part_type_id):
    """Chao 2026-12-04 (Slack, with Anselmo and Hajime): each consortium has
    a ``<consortium>-coordinator`` role in HWDB for those who keep its
    production table, and setting a type's plan needs a role of that type —
    so the role goes onto the table's own type and onto every type its
    component list names. This page does that for HWDB administrators: pick
    a role, see which of the types lack it, add it to those. Adding only:
    HWDB's API does not take a role off a type, so each Type ID links the
    type's page in HWDB, where one is removed. Rows
    that show another table's plan (``plan_of``) are left out — that plan is
    the other table's coordinators' to set. The select offers the
    ``-coordinator`` roles unless the tick beside it is cleared (``coord=0``).
    A type's other roles are never touched."""
    inst = instance_of(request)
    page_url = _rev(request, "explore:production_roles", args=[part_type_id])
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        link = reverse("hwdb:link")
        return redirect(f"{link}?{urlencode({'next': request.get_full_path(), 'reason': 'expired'})}")
    except FnalUnavailable:
        messages.error(request, FNAL_UNAVAILABLE)
        return redirect(_rev(request, "explore:production_overview"))
    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)
    if inst not in settings.HWDB_WRITE_INSTANCES or not _is_admin(request, inst, api):
        return HttpResponseForbidden("Giving the types of a table a role needs the HWDB administrator flag, on a write instance.")
    rows, _links, _vs = production.read_table(api, part_type_id)
    rows = rows or []
    tids = list(dict.fromkeys([part_type_id] + [r["type"] for r in rows if r["type"] and not r["plan_of"]]))
    left_out = sorted({r["type"] for r in rows if r["type"] and r["plan_of"]} - set(tids))
    try:
        listed = api.get_roles().get("data")
    except requests.RequestException as e:
        messages.error(request, f"HWDB’s roles could not be read — {_hwdb_error_detail(e)}")
        listed = None
    roles = sorted(({"id": r["id"], "name": str(r.get("name") or r["id"])} for r in listed or []
                    if isinstance(r, dict) and isinstance(r.get("id"), int)), key=lambda r: r["name"].lower())
    # the tick: a hidden coord=0 sits before the checkbox's coord=1, so the last value says whether it is
    # ticked and none at all (a first visit) means ticked
    coord_only = (request.POST.getlist("coord") or request.GET.getlist("coord") or ["1"])[-1] != "0"
    shown = [r for r in roles if r["name"].lower().endswith("-coordinator")] if coord_only else roles
    picked = request.POST.get("role") or request.GET.get("role") or ""
    role = next((r for r in shown if str(r["id"]) == picked), None)
    keep = {} if coord_only else {"coord": "0"}

    if request.method == "POST":
        if role is None:
            messages.error(request, "Pick a role first.")
            return redirect(page_url)
        back = f"{page_url}?{urlencode({'role': role['id'], **keep})}"
        # Chao 2026-12-08: a row's own Add sends that type alone (only=<type id>)
        only = request.POST.get("only") or ""
        if only:
            if only not in tids:
                messages.error(request, f"{only} is not one of this table’s types.")
                return redirect(back)
            tids = [only]
        results = _each_type(inst, bearer, tids, lambda a, t: _add_type_role(a, t, role["id"]))
        done = [t for t, (state, _d) in zip(tids, results) if state == "done"]
        refused = [f"{t} — {detail}" for t, (state, detail) in zip(tids, results) if state == "error"]
        if done:
            messages.success(request, f"{role['name']} added to {only}." if only
                             else f"{role['name']} added to {len(done)} type{'s' if len(done) != 1 else ''}.")
            activity.log(inst, ActivityEvent.KIND_CURATION,
                         f"Role {role['name']} added to {len(done)} of the types of production table {part_type_id}: {', '.join(done)}",
                         part_type_id=part_type_id, actor=activity.actor_of(request))
        elif not refused:
            messages.success(request, f"{only} has {role['name']} already." if only else f"Every type has {role['name']} already.")
        if refused:
            more = f" … and {len(refused) - 8} more" if len(refused) > 8 else ""
            messages.error(request, f"Not changed, {len(refused)}: " + "; ".join(refused[:8]) + more)
        return redirect(back)

    node = HierarchyNode.for_instance(inst).filter(
        level=HierarchyNode.LEVEL_TYPE, part_type_id=part_type_id).first()
    nm = production.names(inst, tids)
    table = []
    for tid, rec in zip(tids, _each_type(inst, bearer, tids, _type_record)):
        has = [r for r in (rec.get("roles") or []) if isinstance(r, dict)] if isinstance(rec, dict) else []
        table.append({"type": tid, "name": nm.get(tid) or "", "own": tid == part_type_id,
                      "url": navigation.leaf_path_for(inst, tid) or "",
                      # Chao 2026-12-04: the type's own page in HWDB, to check it there — its address goes by the record's number
                      "hwdb_url": f"{settings.HWDB_PROFILES[inst]['ui']}/edit/ctype/{rec['id']}"
                                  if isinstance(rec, dict) and isinstance(rec.get("id"), int) else "",
                      "roles": sorted(str(r.get("name") or r.get("id")) for r in has),
                      "error": "" if isinstance(rec, dict) else rec,
                      "has": bool(role) and any(r.get("id") == role["id"] for r in has)})
    return render(request, "explore/production_roles.html", {
        "active_nav": "production",
        "sidebar": navigation.sidebar_tree(inst, {}),
        "side_hidden": True,
        "part_type_id": part_type_id,
        "type_name": (node.name if node else "") or part_type_id,
        "status_url": _rev(request, "explore:production_status", args=[part_type_id]),
        "roles": shown, "role": role, "rows": table, "left_out": left_out, "coord_only": coord_only,
        "n_add": sum(1 for r in table if role and not r["has"] and not r["error"]),
    })


def _production_status_list(request, inst) -> list[dict]:
    """#200: every consortium type — name from the mirror, its cached
    component list drawn as a table off the cached plans and the mirror's
    counts — no HWDB call."""
    out = []
    today = timezone.localdate()
    tids = curation.consortium_types(inst)
    c = request.GET.get("c")
    by_dep = _kept_by_dependency(request, inst, c if c in tids else None)   # #265: ?a= is for the table ?c= names; the others as kept
    for tid in tids:
        node = HierarchyNode.for_instance(inst).filter(
            level=HierarchyNode.LEVEL_TYPE, part_type_id=tid).first()
        lst, table = _production_cached_table(inst, tid, today, by_dependency=tid in by_dep)
        out.append({"part_type_id": tid, "name": (node.name if node else "") or tid,
                    "detector": production.detector_of(node.full_name) if node else "",   # HD / VD sub-tabs on the overview
                    "url": _rev(request, "explore:production_status", args=[tid]),
                    "type_url": navigation.leaf_path_for(inst, tid) or "",
                    "list_url": _rev(request, "explore:production_list", args=[tid]),
                    "resources_url": _rev(request, "explore:production_resources", args=[tid]),   # Resources beside Edit table (Chao 2026-11-06)
                    "roles_url": _rev(request, "explore:production_roles", args=[tid]),   # administrators (Chao 2026-12-04)
                    "read_at": lst.read_at if lst else None,
                    "links": production.normalize_links(lst.links) if lst else [],   # Anselmo 2026-12-03: spreadsheets kept elsewhere
                    "rows": table,
                    "tree": any(r["has_children"] for r in table or []),
                    "cols": production.columns(table or []),
                    "chart": production.chart(table or [], timezone.localdate()),
                    "can_arrange": bool(lst) and lst.can_arrange, "dep_asked": tid in by_dep})
    return out


@login_not_required
@fnal_login_required
def explore_production_status_view(request, part_type_id):
    """#200: a consortium's production-status table (Anselmo's DPC-review
    slide), generated live: the component list off the consortium type,
    each listed type's plan off that type, the counts off the mirror.
    Reading it rewrites the list and plan caches the overview and the
    type pages read. Works on any type; the overview lists the marked
    consortium types only."""
    inst = instance_of(request)
    page_url = _rev(request, "explore:production_status", args=[part_type_id])
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        link = reverse("hwdb:link")
        return redirect(f"{link}?{urlencode({'next': page_url, 'reason': 'expired'})}")
    except FnalUnavailable:
        messages.error(request, FNAL_UNAVAILABLE)
        return redirect(_rev(request, "explore:hierarchy"))
    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)
    node = HierarchyNode.for_instance(inst).filter(
        level=HierarchyNode.LEVEL_TYPE, part_type_id=part_type_id).first()
    rows, links, _vs = production.read_table(api, part_type_id)
    has_list = rows is not None
    rows = rows or []
    ids = production.type_ids(rows)
    # Chao 2026-12-11 (a large table's page was slow): the types are read from HWDB six at a time, not one after
    # another — each type's files once: its listing, then this consortium's plan and the plain one, the typed
    # numbers (#251) the same, and for a row showing another consortium's plan (#211) that consortium's pair.
    # The caches are written here afterwards, on the request's own thread.
    others = {}   # type → the consortia whose plan of it a row names
    for r in rows:
        if r["type"]:
            others.setdefault(r["type"], set()).update({r["plan_of"]} - {""})

    def _read(a, tid):
        listing = production._listing(a, tid)
        return {c: (production.read_plan(a, tid, rows=listing, consortium=c)[0],
                    production.read_typed(a, tid, rows=listing, consortium=c)[0])
                for c in ("", part_type_id, *sorted(others[tid]))}
    got = dict(zip(others, _each_type(inst, bearer, list(others), _read))) if others else {}
    plans, typed = {}, {}   # typed (#251): the numbers typed by hand, read and cached as the plans are
    for tid, read in got.items():
        for c, (plan, numbers) in read.items():
            production.cache_plan(inst, tid, plan, consortium=c)
            production.cache_typed(inst, tid, numbers, consortium=c)
        # #206: this consortium's own plan of the type first (a type two consortia list), else the type's plain plan
        for out, i in ((plans, 0), (typed, 1)):
            mine = read[part_type_id][i] if read[part_type_id][i] is not None else read[""][i]
            if mine is not None:
                out[tid] = mine
    for r in rows:
        if r["type"] and r["plan_of"]:
            # #211: the row shows another consortium's plan of the type, else what the type's own row shows
            for out, i in ((plans, 0), (typed, 1)):
                theirs = got[r["type"]][r["plan_of"]][i]
                if theirs is not None:
                    out[production.plan_key(r)] = theirs
                elif r["type"] in out:
                    out[production.plan_key(r)] = out[r["type"]]
    # #265: what each listed type is made of — its sub-component positions, one record read per type — kept with the
    # list for the arrangement by dependency; a type whose record cannot be read keeps what was kept of it. A shipping
    # type is not read (Chao 2026-12-17: "the shipping containers are only for transporting, so they should not be in
    # the dependency tree for production monitoring"): its positions are what it carries, not what it is made of
    kept = ProductionList.for_instance(inst).filter(part_type_id=part_type_id).values_list("parts", flat=True).first() or {}

    def _made_of(a, tid):
        try:
            return production.made_of(a.get_component_type(tid).get("data"))
        except requests.RequestException:
            return kept.get(tid) or {}
    shipping = curation.shipping_among(inst, others)
    built = [t for t in others if t not in shipping]
    made = dict(zip(built, _each_type(inst, bearer, built, _made_of))) if built else {}
    made = {t: {p: n for p, n in kids.items() if p in others} for t, kids in made.items()}
    made = {t: kids for t, kids in made.items() if kids}
    production.cache_list(inst, part_type_id, rows if has_list else None, links, made)
    can_arrange, dep_asked = production.has_dependencies(rows, made), part_type_id in _kept_by_dependency(request, inst, part_type_id)
    if can_arrange and dep_asked:
        rows = production.by_dependency(rows, made)
    plans = production.apply_p6(plans)
    # #261: the batch types' pieces — the mirror keeps no Item Specs, so each type whose plan names a Batch key
    # is read from HWDB here and the sums kept for the overview; a read that fails leaves what was kept
    wanted = sorted({(r["type"], (plans.get(production.plan_key(r)) or {}).get("batch_key") or "") for r in rows if r["type"]})
    wanted = [w for w in wanted if w[1]]

    def _pieces(a, w):
        try:
            return production.batch_counts(a, *w)
        except requests.RequestException as e:
            return str(_hwdb_error_detail(e))
    for (tid, key), got in zip(wanted, _each_type(inst, bearer, wanted, _pieces) if wanted else []):
        if isinstance(got, dict):
            production.cache_batch(inst, tid, key, got)
        else:
            messages.error(request, f"The batch items of {tid} could not be read from HWDB — {got}")
    table = production.table(rows, plans, production.counts(inst, ids),
                             production.names(inst, ids), timezone.localdate(), typed,
                             production.cached_batch(inst, plans), made)   # #266: the links again, for what a part inherits
    return render(request, "explore/production_status.html", {
        "active_nav": "production",
        "sidebar": navigation.sidebar_tree(inst, {}),
        "side_hidden": True,
        "part_type_id": part_type_id,
        "type_name": (node.name if node else "") or part_type_id,
        "type_url": navigation.leaf_path_for(inst, part_type_id) or "",
        "rows": table,
        "links": links,
        "tree": any(r["has_children"] for r in table),
        "cols": production.columns(table),
        "chart": production.chart(table, timezone.localdate()),
        "can_arrange": can_arrange, "dep_asked": dep_asked,   # #265
        "list_url": _rev(request, "explore:production_list", args=[part_type_id]),
        "resources_url": _rev(request, "explore:production_resources", args=[part_type_id]),   # #213
        "roles_url": _rev(request, "explore:production_roles", args=[part_type_id])
                     if inst in settings.HWDB_WRITE_INSTANCES and _is_admin(request, inst, api) else "",   # Chao 2026-12-04: administrators
        "can_edit": inst in settings.HWDB_WRITE_INSTANCES,   # the plan pages apply the type's roles themselves
        "consortium": part_type_id,   # #206: the plan links carry it
    })


@login_not_required
@fnal_login_required
def explore_production_batch_keys_view(request, part_type_id):
    """#261 (Chao 2026-12-11): the plan page's Batch key picker — the keys
    under which the type's items hold a number in their Item Specs, read
    from HWDB when the form asks (the mirror keeps no specifications).
    ``{"items": n, "keys": [{"key", "n"}]}``; nothing to pick when the
    read fails."""
    inst = instance_of(request)
    try:
        api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], mint_for(request))
        return JsonResponse(production.batch_key_options(api, part_type_id))
    except (FnalLinkRequired, FnalUnavailable, requests.RequestException):
        return JsonResponse({"items": 0, "keys": []})


_MONTH_IN_RX = re.compile(r"^\d{4}-\d{2}$")


@login_not_required
@fnal_login_required
def explore_production_plan_view(request, part_type_id):
    """#200 (Anselmo): a component type's production plan — needed,
    completed by, needed by, a comment — read off the type's
    ``Production_plan_<type>.json`` image with its history (every version
    HWDB kept: when, who, the reason, the values). Architects on a write
    instance get the form; a save posts a new version (the reason is its
    HWDB comment), rewrites the cache and logs what changed. #251: the
    page's second form is the type's numbers typed by hand — spares,
    produced, passed QC — kept in ``Production_counts_<type>.json``."""
    inst = instance_of(request)
    page_url = _rev(request, "explore:production_plan", args=[part_type_id])
    nxt = request.POST.get("next") or request.GET.get("next") or ""
    if not url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}):
        nxt = ""
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        link = reverse("hwdb:link")
        return redirect(f"{link}?{urlencode({'next': request.get_full_path(), 'reason': 'expired'})}")
    except FnalUnavailable:
        messages.error(request, FNAL_UNAVAILABLE)
        return redirect(nxt or _rev(request, "explore:home"))
    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)
    # Chao 2026-10-09: HWDB's own gate is one of the type's roles (a type image is
    # refused otherwise, flags or not). Chao 2026-12-05: the Explorer's is narrower —
    # one of the type's coordinator roles; the banner says which when the account
    # holds none, and the forms stay off
    role_gate = _production_gate(request, inst, api, part_type_id) if inst in settings.HWDB_WRITE_INSTANCES else None
    can_edit = inst in settings.HWDB_WRITE_INSTANCES and role_gate is None
    node = HierarchyNode.for_instance(inst).filter(
        level=HierarchyNode.LEVEL_TYPE, part_type_id=part_type_id).first()
    # #206: a type two consortia list has one plan per consortium — ?for=<consortium>
    # (the status table's plan links carry it) names which; ignored otherwise
    shared = production.shared_by(inst, part_type_id)
    consortium = request.POST.get("for") or request.GET.get("for") or ""
    if not (len(shared) > 1 and consortium in shared):
        consortium = ""
    listing = production._listing(api, part_type_id)
    current, vs = production.read_plan(api, part_type_id, rows=listing, consortium=consortium)
    fallback = None   # the type's plain plan, shown when the consortium has none of its own yet
    if consortium and current is None:
        fallback, _v = production.read_plan(api, part_type_id, rows=listing)
    typed, tvs = production.read_typed(api, part_type_id, rows=listing, consortium=consortium)   # #251
    if consortium and typed is None:
        typed, _v = production.read_typed(api, part_type_id, rows=listing)   # the type's own, until the consortium has its numbers

    if request.method == "POST":
        if not can_edit:
            return HttpResponseForbidden("Editing a production plan needs one of the type’s coordinator roles, on a write instance.")
        g = lambda k: (request.POST.get(k) or "").strip()   # noqa: E731
        if g("form") == "counts":   # #251: the numbers typed by hand, a file of their own
            new = {k: production._int(g(k)) if g(k) else None for k, _l in production.TYPED_KEYS}
            bad = [lbl for k, lbl in production.TYPED_KEYS if g(k) and new[k] is None]
            if bad:
                messages.error(request, f"{', '.join(bad)} must be {'a whole number' if len(bad) == 1 else 'whole numbers'}.")
                return redirect(request.get_full_path())
            actor = activity.actor_of(request)
            new |= {"updated_by": actor, "updated": timezone.localdate().isoformat()}
            try:
                body = production.write_typed(api, part_type_id, new, consortium=consortium)
            except requests.RequestException as e:
                messages.error(request, f"HWDB rejected the counts — {_hwdb_error_detail(e)}")
                return redirect(page_url)
            if body.get("status") != "OK":
                messages.error(request, f"HWDB rejected the counts — {body.get('data') or body}")
                return redirect(page_url)
            production.cache_typed(inst, part_type_id, new, consortium=consortium)
            old = typed or {}
            changed = [f"{lbl.lower()} {'—' if old.get(k) is None else old[k]} → {'—' if new[k] is None else new[k]}"
                       for k, lbl in production.TYPED_KEYS if old.get(k) != new[k]]
            activity.log(inst, ActivityEvent.KIND_CURATION,
                         f"Production counts of {part_type_id}{' for ' + consortium if consortium else ''}: " + (", ".join(changed) or "saved unchanged"),
                         part_type_id=part_type_id, actor=actor)
            messages.success(request, f"Counts saved — version {len(tvs) + 1} of {production.typed_name(part_type_id, consortium)}.")
            return redirect(nxt or (page_url + (f"?{urlencode({'for': consortium})}" if consortium else "")))
        errors = []
        needed = None
        if g("needed"):
            needed = production._int(g("needed"))
            if needed is None:
                errors.append("Needed must be a whole number.")
        for k, lbl in (("completed_by", "Last completed by"), ("needed_by", "Last needed by"),
                       ("first_completed_by", "First completed by"), ("first_needed_by", "First needed by")):
            if g(k) and not _MONTH_IN_RX.match(g(k)):
                errors.append(f"{lbl} must be a month (YYYY-MM).")
        if errors:
            for e in errors:
                messages.error(request, e)
            return redirect(page_url + (f"?{urlencode({'next': nxt})}" if nxt else ""))
        actor = activity.actor_of(request)
        plan = {"needed": needed, "completed_by": g("completed_by"), "needed_by": g("needed_by"),
                "p6_completed_id": g("p6_completed_id")[:60], "p6_needed_id": g("p6_needed_id")[:60],
                "first_completed_by": g("first_completed_by"), "first_needed_by": g("first_needed_by"),
                "p6_first_completed_id": g("p6_first_completed_id")[:60], "p6_first_needed_id": g("p6_first_needed_id")[:60],
                "comment": g("comment"), "batch_key": g("batch_key")[:120], "updated_by": actor,
                "updated": timezone.localdate().isoformat()}
        try:
            body = production.write_plan(api, part_type_id, plan, g("reason"), consortium=consortium)
        except requests.RequestException as e:
            messages.error(request, f"HWDB rejected the plan — {_hwdb_error_detail(e)}")
            return redirect(page_url)
        if body.get("status") != "OK":
            messages.error(request, f"HWDB rejected the plan — {body.get('data') or body}")
            return redirect(page_url)
        production.cache_plan(inst, part_type_id, plan, consortium=consortium)
        old = current or fallback or {}   # the change log reads against what the form was filled from
        changed = [f"{k.replace('_', ' ')} {old.get(k) if old.get(k) not in (None, '') else '—'} → {plan[k] if plan[k] not in (None, '') else '—'}"
                   for k in ("needed", "completed_by", "needed_by", "p6_completed_id", "p6_needed_id",
                             "first_completed_by", "first_needed_by", "p6_first_completed_id", "p6_first_needed_id", "batch_key")
                   if (old.get(k) or None) != (plan[k] or None)]
        if (old.get("comment") or "") != plan["comment"]:
            changed.append("comment")
        activity.log(inst, ActivityEvent.KIND_CURATION,
                     f"Production plan of {part_type_id}{' for ' + consortium if consortium else ''}: " + (", ".join(changed) or "saved unchanged")
                     + (f" — {g('reason')}" if g("reason") else ""),
                     part_type_id=part_type_id, actor=actor)
        messages.success(request, f"Plan saved — version {len(vs) + 1} of {production.plan_name(part_type_id, consortium)}.")
        return redirect(nxt or (page_url + (f"?{urlencode({'for': consortium})}" if consortium else "")))

    shown = current if current is not None else fallback
    resolved = production.apply_p6({part_type_id: shown})[part_type_id] if shown else None
    cons_node = HierarchyNode.for_instance(inst).filter(
        level=HierarchyNode.LEVEL_TYPE, part_type_id=consortium).first() if consortium else None

    history = [{**h, "version": len(vs) - i} for i, h in enumerate(production.plan_history(api, vs))]
    return render(request, "explore/production_plan.html", {
        "active_nav": "production",
        "sidebar": navigation.sidebar_tree(inst, {}),
        "side_hidden": True,
        "part_type_id": part_type_id,
        "type_name": (node.name if node else "") or part_type_id,
        "type_url": navigation.leaf_path_for(inst, part_type_id) or "",
        "plan": shown,
        "resolved": resolved,   # #206: the P6 dates behind the ids, what the table shows
        "is_fallback": current is None and fallback is not None,
        "history": history,
        "history_batch": any((h["plan"] or {}).get("batch_key") for h in history),   # #261: the column only where a version names a key
        "n_versions": len(vs),
        "can_edit": can_edit,
        "role_gate": role_gate,
        "next": nxt,
        "file_name": production.plan_name(part_type_id, consortium),
        "typed": typed,   # #251: the numbers typed by hand; their history is the listing's comments, no fetch
        "typed_history": [{**v, "version": len(tvs) - i} for i, v in enumerate(tvs[:production.HISTORY_MAX])],
        "typed_versions": len(tvs),
        "typed_file": production.typed_name(part_type_id, consortium),
        "consortium": consortium,
        "consortium_name": (cons_node.name if cons_node else "") or consortium,
        "p6": p6.current(),
        "p6_options": p6.options(),
    })


@login_not_required
@fnal_login_required
def explore_production_list_view(request, part_type_id):
    """#200: a consortium type's component list — the types its status
    table reports, one per line (``D00400300001  SiPM boards``), kept as
    the type's ``Production_list_<type>.json`` image. Architects edit.
    The consortium mark itself is set on the type page (Chao 2026-10-08:
    the mark shows the list link, not the other way round)."""
    inst = instance_of(request)
    page_url = _rev(request, "explore:production_list", args=[part_type_id])
    nxt = request.POST.get("next") or request.GET.get("next") or ""
    if not url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}):
        nxt = ""
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        link = reverse("hwdb:link")
        return redirect(f"{link}?{urlencode({'next': request.get_full_path(), 'reason': 'expired'})}")
    except FnalUnavailable:
        messages.error(request, FNAL_UNAVAILABLE)
        return redirect(nxt or _rev(request, "explore:home"))
    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)
    role_gate = _production_gate(request, inst, api, part_type_id) if inst in settings.HWDB_WRITE_INSTANCES else None
    can_edit = inst in settings.HWDB_WRITE_INSTANCES and role_gate is None   # one of the type's coordinator roles (Chao 2026-12-05)
    node = HierarchyNode.for_instance(inst).filter(
        level=HierarchyNode.LEVEL_TYPE, part_type_id=part_type_id).first()
    rows, links, vs = production.read_table(api, part_type_id)

    if request.method == "POST":
        if not can_edit:
            return HttpResponseForbidden("Editing a component list needs one of the type’s coordinator roles, on a write instance.")
        new, bad = production.parse_lines(request.POST.get("rows") or "")
        if bad:
            messages.error(request, "Each line starts with a type id (a letter and 11 digits): "
                                    + "; ".join(bad[:5]))
            return redirect(page_url)
        # Anselmo 2026-12-03: the table's links — spreadsheets kept elsewhere, for parts that are not in HWDB;
        # a label and a URL per line of the form, a line left empty dropped
        typed = [{"label": lb.strip(), "url": u.strip()} for lb, u in
                 zip(request.POST.getlist("link_label"), request.POST.getlist("link_url")) if lb.strip() or u.strip()]
        new_links = production.normalize_links(typed)
        if len(new_links) != len(typed):
            messages.error(request, "A link starts with http:// or https://.")
            return redirect(page_url)
        actor = activity.actor_of(request)
        try:
            body = production.write_list(api, part_type_id, new, (request.POST.get("reason") or "").strip(), new_links)
        except requests.RequestException as e:
            messages.error(request, f"HWDB rejected the list — {_hwdb_error_detail(e)}")
            return redirect(page_url)
        if body.get("status") != "OK":
            messages.error(request, f"HWDB rejected the list — {body.get('data') or body}")
            return redirect(page_url)
        production.cache_list(inst, part_type_id, new, new_links)
        activity.log(inst, ActivityEvent.KIND_CURATION,
                     f"Component list of {part_type_id}: {len(new)} types",
                     part_type_id=part_type_id, actor=actor)
        messages.success(request, f"Component list saved — {len(new)} types.")
        if not curation.is_consortium_type(inst, part_type_id):
            messages.info(request, f"{part_type_id} is not a consortium type — set it in the Category "
                                   f"dropdown on its type page to list it on the Production status page.")
        return redirect(nxt or _rev(request, "explore:production_status", args=[part_type_id]))

    ids = production.type_ids(rows or [])
    nm = production.names(inst, ids)
    # #211: the row editor — the other tables (consortium types with a cached
    # list) so a row can pick whose plan it shows, the types' names
    lists = list(ProductionList.for_instance(inst).exclude(part_type_id=part_type_id))
    lnm = production.names(inst, [lst.part_type_id for lst in lists])
    others = [{"id": lst.part_type_id, "name": lnm.get(lst.part_type_id) or lst.part_type_id,
               "types": sorted(set(production.type_ids(lst.rows)))} for lst in lists]
    return render(request, "explore/production_list.html", {
        "active_nav": "production",
        "sidebar": navigation.sidebar_tree(inst, {}),
        "side_hidden": True,
        "part_type_id": part_type_id,
        "type_name": (node.name if node else "") or part_type_id,
        "type_url": navigation.leaf_path_for(inst, part_type_id) or "",
        "rows": [{**r, "name": nm.get(r["type"], "")} for r in rows or []],
        "text": production.to_lines(rows or []),
        "links": links,
        "editor": {"rows": [{**r, "name": nm.get(r["type"], "")} for r in rows or []], "tables": others,
                   "search": _rev(request, "explore:search_api"),
                   "groups": _rev(request, "explore:production_groups"),   # #232: the mirror's subsystems and systems
                   "positions": _rev(request, "explore:type_positions", args=["X00000000000"]),
                   "summary": _rev(request, "explore:type_summary")},
        "n_versions": len(vs),
        "last": vs[0] if vs else None,
        "can_edit": can_edit,
        "role_gate": role_gate,
        "next": nxt,
        "status_url": _rev(request, "explore:production_status", args=[part_type_id]),
        "file_name": production.list_name(part_type_id),
    })


_PTID_RX = re.compile(r"^[A-Z]\d{11}$")


@login_not_required
@fnal_login_required
def explore_production_groups_view(request):
    """#232 (Anselmo 2026-11-20): the component list editor adds a whole
    subsystem or system at once — ``?node=<pk>`` (a hit of the instant
    search's ``groups``) answers that one's component types, a system's
    by subsystem: ``{name, types, subsystems: [{name, types}]}``, each
    type ``{id, name}``. Mirror only."""
    nodes = HierarchyNode.for_instance(instance_of(request))
    types = lambda sub: [{"id": t.part_type_id, "name": t.name}   # noqa: E731
                         for t in nodes.filter(parent=sub, level=HierarchyNode.LEVEL_TYPE).order_by("part_type_id")]
    pk = request.GET.get("node") or ""
    node = nodes.filter(pk=pk if pk.isdigit() else 0).exclude(level=HierarchyNode.LEVEL_TYPE).first()
    if node is None:
        return JsonResponse({"error": "no such system or subsystem"}, status=404)
    if node.level == HierarchyNode.LEVEL_SUBSYSTEM:
        return JsonResponse({"name": node.name, "types": types(node), "subsystems": []})
    subs = nodes.filter(parent=node, level=HierarchyNode.LEVEL_SUBSYSTEM).order_by("subsystem_id")
    return JsonResponse({"name": node.name, "types": [],
                         "subsystems": [{"name": s.name, "types": types(s)} for s in subs]})


def _type_resources(api, inst, tid: str) -> dict:
    """#213 round 2: one type's resources off ONE image listing — its active
    QA/QC ``checklists`` and ``procedures`` (listing rows: name, image_id,
    …) and whether it has an ES config (``es``). Nothing loaded."""
    listing = production._listing(api, tid)
    acts = checklistforms.active(api, tid, rows=listing)
    return {"checklists": [c for c in acts if not c["procedure"]],
            "procedures": [c for c in acts if c["procedure"]],
            "es": execsummary._newest_config_row(listing, tid) is not None}


def _resource_names(res: dict) -> dict:
    return {"checklists": [c["name"] for c in res["checklists"]],
            "procedures": [c["name"] for c in res["procedures"]], "es": res["es"]}


@login_not_required
@fnal_login_required
def explore_production_resources_view(request, part_type_id):
    """#213 (Chao 2026-11-05; round 2 Hajime 2026-11-10): the Resources
    page — a table's nested component list as a tree table (the status
    table's indent and fold) with, per component, the type's QA/QC
    checklists (each to its PID chooser), its procedures (checklists
    ticked Procedure), the consortium's own columns of links, and its item
    count linking the Items page. The rows, the checklists, the procedures
    and the counts are built on each visit from one image listing per
    listed type and the mirror, kept nowhere (Chao 2026-11-10:
    the Markdown export and the organizer-draft hand-off went — a saved
    organizer links this page instead of carrying a copy of it).
    Hajime 2026-11-25 (#231): one table, not this one and a table
    organizer under it — the columns after Procedures are the type's
    saved table (``_resources_table``; its editor is
    ``explore_production_resources_edit_view``), which may also leave
    checklists and procedures out of their columns; until one is saved
    they are the template's, empty. Chao, the same day: Procedures stays a
    column of the page's own, filled from the ticks whatever is saved."""
    inst = instance_of(request)
    page_url = _rev(request, "explore:production_resources", args=[part_type_id])
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        link = reverse("hwdb:link")
        return redirect(f"{link}?{urlencode({'next': page_url, 'reason': 'expired'})}")
    except FnalUnavailable:
        messages.error(request, FNAL_UNAVAILABLE)
        return redirect(_rev(request, "explore:hierarchy"))
    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)
    node = HierarchyNode.for_instance(inst).filter(
        level=HierarchyNode.LEVEL_TYPE, part_type_id=part_type_id).first()
    listing = production._listing(api, part_type_id)
    rows, _vs = production.read_list(api, part_type_id, rows=listing)
    rows = rows or []
    ids = production.type_ids(rows)
    info = {tid: _resource_names(_type_resources(api, inst, tid)) for tid in set(ids)}   # one listing per distinct type
    table = production.resources_rows(rows, production.names(inst, ids), info, production.counts(inst, ids))
    own = (_resources_table(api, part_type_id, listing)[2] if rows else None) or _resources_template()
    for r in table:
        if r["folder"]:
            continue
        hidden = own["hidden"].get(r["type"]) or []
        r["type_url"] = _rev(request, "explore:home") + f"?node={r['type']}"
        r["items_url"] = _rev(request, "explore:type_items", args=[r["type"]])
        for k in ("checklists", "procedures"):
            r[k] = [{"name": c, "url": _rev(request, "explore:type_checklist", args=[r["type"], c])} for c in r[k] if c not in hidden]
        r["cells"] = checklistforms.table_cells(own, r["type"])
    return render(request, "explore/production_resources.html", {
        "active_nav": "production",
        "sidebar": navigation.sidebar_tree(inst, {}),
        "side_hidden": True,
        "part_type_id": part_type_id,
        "type_name": (node.name if node else "") or part_type_id,
        "rows": table,
        "tree": any(r["has_children"] for r in table),
        "n_rows": len(rows),
        "columns": own["columns"],
        "edit_url": _rev(request, "explore:production_resources_edit", args=[part_type_id]),
        "status_url": _rev(request, "explore:production_status", args=[part_type_id]),
        "list_url": _rev(request, "explore:production_list", args=[part_type_id]),
        "can_edit": inst in settings.HWDB_WRITE_INSTANCES,
        "bookmarked": ChecklistBookmark.for_instance(inst).filter(   # a row with no checklist name (Hajime 2026-11-20)
            username=activity.actor_of(request), part_type_id=part_type_id, name="").exists(),
    })


def _installation_resolve(api, inst, steps: list[dict], plan_type: str = "") -> list[dict]:
    """#217: the plan's steps with each part resolved live — ``used`` (the
    checklist the part names, as the type spells it), ``test_type`` (that
    checklist's test type, "" when the type has no such checklist or it
    sets none), ``places`` (#248: that checklist has a detector position
    field), ``own_plan`` (the part's type carries a plan of its own)
    and the type's ``procedures``. One image listing per distinct part
    type and one read per named checklist, in parallel. ``plan_type`` is
    the type the plan sits on: its own-type parts are the plan's own
    steps, not parts with a plan of their own."""
    want: dict[str, set] = {}
    for s in steps:
        for p in s["parts"]:
            want.setdefault(p["type"], set()).update({p["checklist"], p.get("before") or "", p.get("after") or ""})

    def _one(cli, tid):
        listing = production._listing(cli, tid)
        avail = checklistforms.active(cli, tid, rows=listing)
        acts = {c["name"].lower(): c for c in avail if not c["procedure"]}
        out = {}
        for name in want[tid] - {""}:
            c = acts.get(name.lower())
            tt, places = "", False
            if c:
                try:
                    cfg = json.loads(cli.get_image_response(c["image_id"]).content)
                    sch = checklistforms.normalize(cfg, c["name"]) if isinstance(cfg, dict) else None
                    tt = sch["test_type_name"] if sch else ""
                    places = bool(sch and checklistforms.position_field(sch))   # #248
                except Exception:
                    pass
            out[name] = {"test_type": tt, "used": c["name"] if c else name, "places": places}
        return {"by": out, "own_plan": tid != plan_type and bool(production.versions(listing, installation.plan_name(tid))),
                "procedures": [c["name"] for c in avail if c["procedure"]]}

    got = parts.fetch_map(api, _one, list(want))
    def _tt(p, k):
        return (((got.get(p["type"]) or {}).get("by") or {}).get(p.get(k) or "") or {}).get("test_type", "")

    return [{**s, "parts": [{**p, **((got.get(p["type"]) or {}).get("by") or {}).get(p["checklist"], {"test_type": ""}),
                             "before_tt": _tt(p, "before"), "after_tt": _tt(p, "after"),
                             "own_plan": bool((got.get(p["type"]) or {}).get("own_plan")),
                             "procedures": (got.get(p["type"]) or {}).get("procedures") or []} for p in s["parts"]]}
            for s in steps]


def _installation_rows(request, inst, steps: list[dict], plan_type: str = "") -> list[dict]:
    """The steps table of a plan whose parts are resolved, off the mirror.
    #248: on a type with a catalogue of Detector Positions a part whose
    type a family takes carries ``positions`` — the family's places filled
    and in all, off the who-is-where table, no HWDB call — and, when the
    plan names no checklist for it, counts those as installed."""
    ids = [p["type"] for s in steps for p in s["parts"]]
    cat = positions.cached(inst, plan_type) if plan_type and ids else None
    held = set(positions.state(cat, inst, plan_type)["held"]) if cat else set()
    pos_url = _rev(request, "explore:installation_positions", args=[plan_type]) if cat else ""
    fams: dict[str, dict] = {}

    def _family(key):
        if key not in fams:
            nm = positions.names(cat, key)
            fams[key] = {"key": key, "name": cat["families"][key]["name"], "total": len(nm),
                         "filled": len(held.intersection(nm)), "url": pos_url + f"?fam={key}"}
        return fams[key]

    of = {t: [_family(k) for k in positions.families_of(cat, t)] for t in set(ids)} if cat else {}
    rows = installation.table(steps, installation.installed(inst, steps), production.names(inst, ids),
                              {t: sum(f["filled"] for f in fs) for t, fs in of.items() if fs})
    for r in rows:
        if r["kind"] == "part":
            r["positions"] = of.get(r["type"]) or []
            r["type_url"] = _rev(request, "explore:home") + f"?node={r['type']}"
            r["items_url"] = r["positions"][0]["url"] if r["by_position"] else _rev(request, "explore:type_items", args=[r["type"]])
            r["plan_url"] = _rev(request, "explore:installation_plan", args=[r["type"]]) if r["own_plan"] else ""
            r["units_url"] = _rev(request, "explore:installation_units_of", args=[plan_type, r["key"]]) if plan_type else ""
            r["checklist_url"] = _rev(request, "explore:type_checklist", args=[r["type"], r["checklist"]]) if r["checklist"] and r["n"] is not None else ""
            r["procedures"] = [{"name": c, "url": _rev(request, "explore:type_checklist", args=[r["type"], c])} for c in r["procedures"]]
    return rows


@login_not_required
@fnal_login_required
def explore_installation_overview_view(request):
    """#217 (Anselmo + Hajime 2026-11-12): the Installation area's first
    page — every installation plan as last read (mirror only), its steps
    done, a link to its page. ``?open=<type id>`` opens that type's plan
    page, where a first plan is written."""
    inst = instance_of(request)
    go = (request.GET.get("open") or "").strip().upper()
    if go:
        if _PTID_RX.match(go):
            return redirect(_rev(request, "explore:installation_plan", args=[go]))
        messages.error(request, "A type id is a letter and 11 digits.")
        return redirect(_rev(request, "explore:installation_overview"))
    plans = list(InstallationPlan.for_instance(inst))
    nm = production.names(inst, [p.part_type_id for p in plans])
    return render(request, "explore/installation_overview.html", {
        "active_nav": "installation",
        "sidebar": navigation.sidebar_tree(inst, {}),
        "side_hidden": True,   # the tree starts folded here — the table wants the width; ☰ shows it (Chao 2026-11-13)
        "plans": [{"part_type_id": p.part_type_id, "name": nm.get(p.part_type_id) or p.part_type_id,
                   "url": _rev(request, "explore:installation_plan", args=[p.part_type_id]),
                   "read_at": p.read_at, **installation.summary(_installation_rows(request, inst, p.steps, p.part_type_id))}
                  for p in plans],
        "can_edit": inst in settings.HWDB_WRITE_INSTANCES,
    })


@login_not_required
@fnal_login_required
def explore_installation_plan_view(request, part_type_id):
    """#217: a type's installation plan as a steps table — zone › step ›
    parts, each part's installed count the items holding a record of the
    checklist the plan names (mirror), the step's P6 installation start,
    its state. Read live: the plan off the type, each part's checklist
    and own plan off the part's type; the read rewrites the cache the
    overview draws from."""
    inst = instance_of(request)
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        link = reverse("hwdb:link")
        return redirect(f"{link}?{urlencode({'next': request.get_full_path(), 'reason': 'expired'})}")
    except FnalUnavailable:
        messages.error(request, FNAL_UNAVAILABLE)
        return redirect(_rev(request, "explore:installation_overview"))
    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)
    node = HierarchyNode.for_instance(inst).filter(
        level=HierarchyNode.LEVEL_TYPE, part_type_id=part_type_id).first()
    steps, vs = installation.read(api, part_type_id)
    can_edit = inst in settings.HWDB_WRITE_INSTANCES
    if steps is not None:
        steps = _installation_resolve(api, inst, steps, part_type_id)
    installation.cache(inst, part_type_id, steps)
    rows = _installation_rows(request, inst, steps or [], part_type_id)
    return render(request, "explore/installation_plan.html", {
        "active_nav": "installation",
        "sidebar": navigation.sidebar_tree(inst, {}),
        "side_hidden": True,   # the tree starts folded here — the table wants the width; ☰ shows it (Chao 2026-11-13)
        "part_type_id": part_type_id,
        "type_name": (node.name if node else "") or part_type_id,
        "type_url": navigation.leaf_path_for(inst, part_type_id) or "",
        "rows": rows,
        "has_plan": steps is not None,
        "n_versions": len(vs),
        "last": vs[0] if vs else None,
        "edit_url": _rev(request, "explore:installation_edit", args=[part_type_id]),
        "units_url": _rev(request, "explore:installation_units", args=[part_type_id]),
        "map_url": _installation_map_url(request, part_type_id, steps),
        "positions_url": _rev(request, "explore:installation_positions", args=[part_type_id]),
        "can_edit": can_edit,   # the edit page applies the type's roles itself
        "file_name": installation.plan_name(part_type_id),
        **installation.summary(rows),
    })


def _installation_units(request, api, inst, part: dict, cols: list[dict], page: int, plan_type: str = "") -> dict:
    """#218: one page of a component's items for a units table — the
    type's live listing, ``installation.UNITS_PAGE`` items a call (status,
    location, specifications), and the mirror's records of the columns'
    test types for those items. ``{rows, page, pages, total}``; raises
    what the client raises."""
    body = api._make_request("GET", f"component-types/{part['type']}/components",
                             params={"page": page, "size": installation.UNITS_PAGE})
    listing = body.get("data") or []
    pag = body.get("pagination") or {}
    tts = [c["tt"] for c in cols if c["tt"]]
    records = {(pid, tt): (when, by) for pid, tt, when, by in (
        HwdbTestEvent.for_instance(inst)
        .filter(part_id__in=[r.get("part_id") for r in listing], test_type_name__in=tts)
        .order_by("created").values_list("part_id", "test_type_name", "created", "created_by"))} if tts else {}
    rows = installation.units(cols, listing, records)
    # #248: a type a family of the plan's catalogue takes — the position leads to the positions page, an empty cell to its picker for the item
    cat = positions.cached(inst, plan_type) if plan_type else None
    pos_url = _rev(request, "explore:installation_positions", args=[plan_type]) if cat and positions.families_of(cat, part["type"]) else ""
    for r in rows:
        if pos_url and r["position"]:
            r["position_url"] = pos_url + "?" + urlencode({"pos": r["position"]})
            r["placed"] = not part["checklist"]   # no checklist named: the position is what says installed
        elif pos_url and inst in settings.HWDB_WRITE_INSTANCES:
            r["set_url"] = pos_url + "?" + urlencode({"item": r["pid"]})
        r["url"] = _rev(request, "explore:part", args=[r["pid"]])
        r["status"] = parts.normalize_status(r["status"]) or ""
        r["location"] = _location_label(r["location"])
        for c in r["cells"]:
            if c:
                c["url"] = _rev(request, "explore:checklist", args=[r["pid"], c["name"]])
    return {"rows": rows, "page": page, "pages": pag.get("pages") or 1, "total": pag.get("total")}


@login_not_required
@fnal_login_required
def explore_installation_units_view(request, part_type_id, group=""):
    """#218 (Anselmo's units table): a plan's components as groups of
    their items — Unit, HWDB status, location, QC before installation ‖
    installed, position, readout port, QC after installation. The Units
    page reads the plan live (as the Steps page does) and lists the
    groups; a group's first items load when it is opened
    (``?group=<step>-<type>``, a partial). ``units/<step>-<type>/`` is a
    component's own page: all its items a page at a time, and, when the
    type has a plan of its own, one column per step of that plan instead
    of the three stages. A tick links that item's record, an empty cell
    its checklist form."""
    inst = instance_of(request)
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        link = reverse("hwdb:link")
        return redirect(f"{link}?{urlencode({'next': request.get_full_path(), 'reason': 'expired'})}")
    except FnalUnavailable:
        messages.error(request, FNAL_UNAVAILABLE)
        return redirect(_rev(request, "explore:installation_overview"))
    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)
    node = HierarchyNode.for_instance(inst).filter(
        level=HierarchyNode.LEVEL_TYPE, part_type_id=part_type_id).first()
    base = {"active_nav": "installation", "sidebar": navigation.sidebar_tree(inst, {}), "side_hidden": True,
            "part_type_id": part_type_id, "type_name": (node.name if node else "") or part_type_id,
            "plan_url": _rev(request, "explore:installation_plan", args=[part_type_id]),
            "units_url": _rev(request, "explore:installation_units", args=[part_type_id])}
    inline = request.GET.get("group") or ""
    if inline or group:
        # one component: off the cached (resolved) plan when it is there — the Units and Steps pages have just rewritten it
        cached = InstallationPlan.for_instance(inst).filter(part_type_id=part_type_id).first()
        steps = cached.steps if cached else None
        if steps is None and group:
            steps, _vs = installation.read(api, part_type_id)
            steps = _installation_resolve(api, inst, steps, part_type_id) if steps is not None else None
            installation.cache(inst, part_type_id, steps)
        found = next(((s, p) for s in steps or [] for p in s["parts"] if f"{s['n']}-{p['type']}" == (inline or group)), None)
        if found is None:
            raise Http404("No such component in this plan.")
        step, part = found
        own = None
        if group and part.get("own_plan"):   # its own page shows its own plan's steps as the columns
            own, _vs = installation.read(api, part["type"])
            own = _installation_resolve(api, inst, own, part["type"]) if own is not None else None
            installation.cache(inst, part["type"], own)
        cols = installation.unit_columns(part, own)
        try:
            page = max(1, int(request.GET.get("page") or 1))
        except ValueError:
            page = 1
        try:
            data = _installation_units(request, api, inst, part, cols, page, part_type_id)
        except Exception:
            logger.exception("installation units: listing of %s failed", part["type"])
            data = {"failed": True, "rows": [], "page": 1, "pages": 1, "total": None}
        own_url = _rev(request, "explore:installation_units_of", args=[part_type_id, f"{step['n']}-{part['type']}"])
        if inline:
            return render(request, "explore/_installation_units_rows.html", {**data, "own_url": own_url, "inline": True, "standard": True, "n_cols": 8})
        nm = production.names(inst, [part["type"]])
        return render(request, "explore/installation_units_of.html", {
            **base, **data, "cols": cols, "n_cols": len(cols) + 5, "step": step, "part": part,
            "comp_name": nm.get(part["type"]) or part["type"],
            "comp_url": navigation.leaf_path_for(inst, part["type"]) or "",
            "own_plan_url": _rev(request, "explore:installation_plan", args=[part["type"]]) if part.get("own_plan") else "",
            "page_range": range(1, data["pages"] + 1) if data["pages"] <= 12 else None,
        })
    steps, _vs = installation.read(api, part_type_id)
    if steps is not None:
        steps = _installation_resolve(api, inst, steps, part_type_id)
    installation.cache(inst, part_type_id, steps)
    rows = _installation_rows(request, inst, steps or [], part_type_id)
    return render(request, "explore/installation_units.html", {
        **base,
        "type_url": navigation.leaf_path_for(inst, part_type_id) or "",
        "steps": [r for r in rows if r["kind"] == "step" and r["parts"]],
        "has_plan": steps is not None,
        "map_url": _installation_map_url(request, part_type_id, steps),
        "positions_url": _rev(request, "explore:installation_positions", args=[part_type_id]),
    })


_POS_PID_RX = re.compile(r"^[A-Z]\d{11}-\d{5}$")
_POS_ITEMS = 50   # items the Install dialog lists at a time
_POS_REREAD = 300  # items of unlinked types a Refresh from HWDB reads one by one (#245)


def _label_sheets() -> dict:
    """The Print dialogs' sheet list and the sheet picked until the browser remembers another."""
    return {"label_sheets": [(k, v["description"]) for k, v in labels.TEMPLATES.items()], "label_sheet": cabling.LABEL_SHEET}


def _position_labels(request, api, inst, part_type_id, cat) -> HttpResponse:
    """#250 (Hajime 2026-11-30): labels of the items at Detector Positions
    — ``?labels=<name>,<name>…`` one label per position an item holds, in
    the order asked, none for a free one; drawn by the label generator as
    the cable labels are (``cabling.label_job``): the position readable,
    the PID as ``code`` (``qr``, ``bar``) with its text, the type's name
    with ``name``, on ``sheet``. A PDF, or with ``preview`` the first
    label as a PNG. Who holds what is the who-is-where table; ``pid``
    names the item of a single label the asking page has read itself (the
    item page, whose item the table may not know yet).

    The QR is the item's HWDB address and needs no read; the bar code is
    the external ID, read off each item's record — the bare PID where
    that read fails."""
    g = request.GET
    _show, code, sheet = _label_options(g)
    asked = [n for n in (x.strip() for x in (g.get("labels") or "").split(",")) if n][:500]
    st = positions.state(cat, inst, part_type_id)
    own = (g.get("pid") or "").strip().upper()
    if len(asked) == 1 and _POS_PID_RX.match(own) and not positions.parse(cat, asked[0])[2]:
        pairs = [(asked[0], own)]
    else:   # the item at each position; at one any item may take (#245), every item there
        pairs = [(n, pid) for n in asked for pid in ([st["held"][n]] if n in st["held"] else st["many"].get(n, []))]
    nm = production.names(inst, sorted({pid[:12] for _n, pid in pairs}))
    jobs = [cabling.label_job(pid, nm.get(pid[:12]) or "", [n], "both", code, bool(g.get("name")), sheet) for n, pid in pairs]
    if g.get("preview"):
        jobs = jobs[:1]
    if not jobs:
        return HttpResponseBadRequest("Nothing to print.")
    if code == "bar":
        records = parts.fetch_map(api, lambda c, pid: labels.item_data(c.get_component(pid).get("data") or {}),
                                  [data["part_id"] for _, data in jobs])
        for _, data in jobs:
            data["external_id"] = (records.get(data["part_id"]) or {}).get("external_id") or data["part_id"]
    ui = settings.HWDB_PROFILES[inst]["ui"]
    if g.get("preview"):
        return HttpResponse(labels.preview_png(*jobs[0], ui, upright=True), content_type="image/png")
    resp = HttpResponse(labels.build_pdf([], [], ui, intro=False, pairs=jobs), content_type="application/pdf")
    resp["Content-Disposition"] = f'inline; filename="position_labels_{part_type_id}.pdf"'
    return resp


def _positions_checklists(inst, part_type_id) -> dict[str, str]:
    """#248: ``{component type: checklist}`` — for each type the
    detector's installation plan lists, the checklist it names for it when
    that checklist has a detector position field (the first such, in step
    order). Off the plan as last read: no HWDB call, and a checklist that
    gained the field since shows after the plan page is next opened."""
    plan = InstallationPlan.for_instance(inst).filter(part_type_id=part_type_id).first()
    out: dict[str, str] = {}
    for s in (plan.steps if plan else None) or []:
        for p in s.get("parts") or []:
            if p.get("places") and p.get("type"):
                out.setdefault(p["type"], p.get("used") or p.get("checklist") or "")
    return out


def _checklist_position(request, inst, part_id) -> dict | None:
    """#248: what a checklist's detector position field needs for an item
    — ``detector`` (the type whose catalogue takes the item's type),
    ``cat``, the positions it may take (``free``: the families of its
    type, less those another item holds, then the positions any item may
    take, #245), where it is now (``at``) and the positions page's
    ``url``. None when no catalogue takes the type. Off the local copy
    and the who-is-where table."""
    ptid = part_id.rsplit("-", 1)[0]
    detector = positions.detector_of(inst, ptid, generic=True)
    cat = positions.cached(inst, detector) if detector else None
    if not cat:
        return None
    st = positions.state(cat, inst, detector)
    held = st["held"]
    return {"detector": detector, "cat": cat,
            "free": [n for k in positions.families_of(cat, ptid, generic=True) for n in positions.names(cat, k)
                     if cat["families"][k]["many"] or held.get(n, part_id) == part_id],
            "at": next((n for n, pid in held.items() if pid == part_id), "") or next((n for n, pids in st["many"].items() if part_id in pids), ""),
            "url": _rev(request, "explore:installation_positions", args=[detector])}


def _positions_seed(request, api, inst, part_type_id) -> None:
    """``seed=<name>``: the first version of a type's catalogue, from a
    seed file; its outcome flashed."""
    name = request.POST.get("seed") or ""
    try:   # read strictly: a listing that failed must not pass for a type without a catalogue
        images = api.get_component_type_images(part_type_id).get("data") or []
    except requests.RequestException as e:
        messages.error(request, f"HWDB could not be read — {_hwdb_error_detail(e)}")
        return
    if production.versions(images, positions.file_name(part_type_id)):
        messages.error(request, "This type has detector positions already.")
        return
    actor = activity.actor_of(request)
    try:
        body = positions.write(api, part_type_id, positions.seed(name), f"Started from {positions.SEEDS[name]}",
                               actor, timezone.localdate().isoformat())
        ok, why = body.get("status") == "OK", body.get("data") or body
    except requests.RequestException as e:
        ok, why = False, _hwdb_error_detail(e)
    if ok:
        activity.log(inst, ActivityEvent.KIND_CURATION,
                     f"Detector positions of {part_type_id} started from {positions.SEEDS[name]}",
                     part_type_id=part_type_id, actor=actor)
        messages.success(request, f"Saved to HWDB — {positions.file_name(part_type_id)}.")
    else:
        messages.error(request, f"HWDB rejected the file — {why}")


def _positions_link(request, api, inst, part_type_id, row):
    """``action=link``: the family ``family`` takes the component type
    ``type`` (``on=0``: no longer) — a new version of the catalogue, the
    change its reason. The newest file in HWDB is what is changed, read
    strictly, so a version saved elsewhere is not written over."""
    key, tid, on = request.POST.get("family") or "", (request.POST.get("type") or "").strip().upper(), request.POST.get("on") != "0"
    if not _PTID_RX.match(tid):
        return JsonResponse({"error": "A type id is a letter and 11 digits."}, status=400)
    try:
        raw = positions.latest(api, part_type_id, row)
    except requests.RequestException as e:
        return JsonResponse({"error": f"HWDB could not be read — {_hwdb_error_detail(e)}"}, status=502)
    fam = (raw.get("families") or {}).get(key) if isinstance(raw, dict) else None
    if not isinstance(fam, dict):
        return JsonResponse({"error": "The positions in HWDB have changed — reload the page."}, status=409)
    old = [str(t) for t in fam.get("types") or []]
    new = [t for t in old if t != tid] + ([tid] if on else [])
    name = production.names(inst, [tid]).get(tid) or ""
    if new != old:
        raw = {**raw, "families": {**raw["families"], key: {**fam, "types": new}}}
        reason = f"{key} linked to {tid} {name}".strip() if on else f"{key} no longer takes {tid}"
        actor = activity.actor_of(request)
        try:
            body = positions.write(api, part_type_id, raw, reason, actor, timezone.localdate().isoformat())
            ok, why = body.get("status") == "OK", body.get("data") or body
        except requests.RequestException as e:
            ok, why = False, _hwdb_error_detail(e)
        if not ok:
            return JsonResponse({"error": f"HWDB rejected the file — {why}"}, status=502)
        positions.cache(inst, part_type_id, raw, str(body.get("image_id") or ""))
        activity.log(inst, ActivityEvent.KIND_CURATION, f"Detector positions of {part_type_id}: {reason}",
                     part_type_id=part_type_id, actor=actor)
    return JsonResponse({"ok": True, "types": new, "name": name})


def _positions_place(request, api, inst, part_type_id, cat):
    """``action=install`` / ``action=remove``: the item ``part_id`` at the
    position ``position`` — its Item Specs' ``DATA["Detector Position"]``
    written or dropped, the rest as read, and the table told. Gated on the
    item's type's roles, as any write of the item. Install is refused for
    a type the family does not take and for a position another item
    holds — neither for a family any item may be put at, many to a
    position (#245); an item that HWDB has at another position is asked
    about first (``{"at": …}``) and moved with ``move=1``. Every answer
    past the item's read carries ``positions.state``."""
    pid, removing = (request.POST.get("part_id") or "").strip().upper(), request.POST.get("action") == "remove"
    if not _POS_PID_RX.match(pid):
        return JsonResponse({"error": "Not a PID"}, status=400)
    key, picks, err = positions.parse(cat, request.POST.get("position") or "")
    if err:
        return JsonResponse({"error": err}, status=400)
    name, fam, ptid = positions.name_of(cat, key, picks), cat["families"][key], pid.rsplit("-", 1)[0]
    if not removing and not fam["many"] and ptid not in fam["types"]:
        return JsonResponse({"error": f"{pid} is not of a type {fam['name']} takes"}, status=400)
    gate = _type_role_gate(request, inst, api, ptid)
    if gate:
        return JsonResponse({"error": "Writing this item needs one of its type’s HWDB roles: " + ", ".join(gate["required"])}, status=403)
    try:
        now = positions.position_of(api.get_component(pid).get("data") or {})   # where HWDB has the item
    except requests.RequestException as e:
        return JsonResponse({"error": f"{pid} could not be read — {_hwdb_error_detail(e)}"}, status=502)
    actor = activity.actor_of(request)

    def answer(status=200, **kw):   # with who is where as the table has it now: the page redraws from it
        return JsonResponse({**kw, **positions.state(cat, inst, part_type_id)}, status=status)

    if now:   # the table learns what HWDB says of the item, whatever follows
        positions.place(inst, part_type_id, pid, now)
    else:
        positions.clear(inst, part_type_id, pid)
    if removing:
        if now != name:
            return answer(409, error=f"{pid} is at {now}, not {name}" if now else f"{pid} has no position in HWDB")
        err = _patch_spec_data(api, pid, {}, owned={positions.KEY})
        if err:
            return answer(502, error=f"HWDB did not take it — {err}")
        positions.clear(inst, part_type_id, pid)
        activity.log(inst, ActivityEvent.KIND_SPEC, f"{pid} removed from {name}", part_id=pid, part_type_id=ptid, actor=actor)
        return answer(ok=True)
    holder = None if fam["many"] else (DetectorPositionItem.for_instance(inst).filter(detector=part_type_id, position=name)
                                       .exclude(part_id=pid).values_list("part_id", flat=True).first())
    if holder:
        return answer(409, error=f"{name} is held by {holder}")
    if now == name:   # HWDB has it there already: the table was behind
        return answer(ok=True)
    if now and request.POST.get("move") != "1":
        return answer(at=now)
    err = _ensure_spec_data(request, api, ptid) or _patch_spec_data(api, pid, {positions.KEY: name}, owned={positions.KEY})
    if err:
        return answer(502, error=f"HWDB did not take it — {err}")
    positions.place(inst, part_type_id, pid, name, actor)
    activity.log(inst, ActivityEvent.KIND_SPEC,
                 f"{pid} moved from {now} to {name}" if now else f"{pid} installed at {name}",
                 part_id=pid, part_type_id=ptid, actor=actor)
    return answer(ok=True, moved=now)


@login_not_required
@fnal_login_required
def explore_installation_positions_view(request, part_type_id):
    """#241–#243 (Chao + Hajime 2026-12): a detector's Detector Positions
    — the page draws them from the catalogue, the type image
    ``Detector_positions_<type>.json``: families, the plan of the
    detector, the picked place, the name built or typed (``?pos=<name>``
    opens it at that position, ``?fam=<family>`` at that family,
    ``?item=<pid>`` with that item ready to install), each position with
    the item at it. The open looks at the
    type's images and loads the catalogue only when a version newer than
    the local copy (``DetectorPositions``) is there; who is where comes
    from the local table. A type without a catalogue is offered a seed.

    POST: ``seed`` writes the first version; ``action=link`` gives a
    family a component type — both gated on the type's roles;
    ``action=install`` / ``remove`` write an item's position, gated on
    the item's type's roles; ``action=refresh`` rebuilds the table from
    HWDB, one listing per linked type. ``?items=<family>`` is the Install
    dialog's list: the family's types' mirrored items without a position."""
    inst = instance_of(request)
    page_url = _rev(request, "explore:installation_positions", args=[part_type_id])
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        link = reverse("hwdb:link")
        return redirect(f"{link}?{urlencode({'next': page_url, 'reason': 'expired'})}")
    except FnalUnavailable:
        messages.error(request, FNAL_UNAVAILABLE)
        return redirect(_rev(request, "explore:installation_overview"))
    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)
    row = DetectorPositions.for_instance(inst).filter(part_type_id=part_type_id).first()
    cat = positions.normalize(row.data) if row else None
    writable = inst in settings.HWDB_WRITE_INSTANCES

    if cat and request.GET.get("items"):
        fam = cat["families"].get(request.GET["items"])
        if not fam:
            return HttpResponseBadRequest("No such family.")
        q = (request.GET.get("q") or "").strip()
        qs = (HwdbComponentEvent.for_instance(inst).filter(part_type_id__in=fam["types"])
              .exclude(part_id__in=DetectorPositionItem.for_instance(inst).filter(detector=part_type_id).values("part_id")))
        if q:
            qs = qs.filter(Q(part_id__icontains=q) | Q(serial_number__icontains=q))
        items = list(qs.order_by("part_id").values("part_id", "status", "institution", "serial_number")[:_POS_ITEMS + 1])
        return JsonResponse({"items": items[:_POS_ITEMS], "more": len(items) > _POS_ITEMS})

    if cat and request.GET.get("labels"):
        return _position_labels(request, api, inst, part_type_id, cat)

    action = request.POST.get("action") or ""
    if request.method == "POST" and cat and action in ("install", "remove", "refresh"):
        if action == "refresh":   # a read of HWDB into the local table: anyone signed in
            tids = positions.types_of(cat)
            got = parts.fetch_map(api, positions.held, tids)
            # #245: the items of other types at the positions any item may take — no type's listing has them, so each
            # the table knows is read by itself (the first _POS_REREAD; the rest keep their rows as they are)
            rest = list(DetectorPositionItem.for_instance(inst).filter(detector=part_type_id, position__in=positions.generic_names(cat))
                        .exclude(part_type_id__in=tids).order_by("part_id").values_list("part_id", flat=True))
            read = parts.fetch_map(api, lambda c, pid: positions.position_of(c.get_component(pid).get("data") or {}), rest[:_POS_REREAD])
            positions.rebuild(inst, part_type_id, {t: got.get(t) for t in tids}, {pid: read.get(pid) for pid in rest})
            return JsonResponse({"ok": True, **positions.state(cat, inst, part_type_id),
                                 "failed": [t for t in tids if got.get(t) is None]})
        if not writable:
            return JsonResponse({"error": "This HWDB is read-only here."}, status=403)
        return _positions_place(request, api, inst, part_type_id, cat)

    role_gate = _type_role_gate(request, inst, api, part_type_id) if writable else None
    can_edit = writable and role_gate is None
    if request.method == "POST":
        if not can_edit:
            return HttpResponseForbidden("Detector positions are written with one of the type’s HWDB roles, on a write instance.")
        if action == "link" and cat:
            return _positions_link(request, api, inst, part_type_id, row)
        if (request.POST.get("seed") or "") not in positions.SEEDS:
            return HttpResponseBadRequest("No such seed.")
        _positions_seed(request, api, inst, part_type_id)
        return redirect(page_url)   # the open that follows reads the file back into the local copy

    raw, vs = positions.read(api, part_type_id, known=row.image_id if row else "")
    if raw is not None:
        positions.cache(inst, part_type_id, raw, vs[0]["image_id"])
        cat = positions.normalize(raw)
    elif vs and not (row and row.image_id == vs[0]["image_id"]):
        messages.error(request, "The newest version in HWDB could not be read.")
    node = HierarchyNode.for_instance(inst).filter(
        level=HierarchyNode.LEVEL_TYPE, part_type_id=part_type_id).first()
    return render(request, "explore/installation_positions.html", {
        "active_nav": "installation",
        "sidebar": navigation.sidebar_tree(inst, {}),
        "side_hidden": True,
        "part_type_id": part_type_id,
        "type_name": (node.name if node else "") or part_type_id,
        "type_url": navigation.leaf_path_for(inst, part_type_id) or "",
        "plan_url": _rev(request, "explore:installation_plan", args=[part_type_id]),
        "units_url": _rev(request, "explore:installation_units", args=[part_type_id]),
        "map_url": _rev(request, "explore:installation_map", args=[part_type_id]),
        "can_edit": can_edit,
        "edit_url": _rev(request, "explore:installation_positions_edit", args=[part_type_id]) if writable else "",   # the editor applies the type's roles itself
        "role_gate": role_gate,
        "cat": cat,
        "page": cat and {
            "cat": cat, "pos": request.GET.get("pos") or "", "item": (request.GET.get("item") or "").strip().upper(),
            "fam": request.GET.get("fam") or "", "drawn": list(installation.MAP_FAMILIES),
            "map_url": _rev(request, "explore:installation_map", args=[part_type_id]),
            **positions.state(cat, inst, part_type_id),
            "names": production.names(inst, positions.types_of(cat)),
            "can_link": can_edit, "can_place": writable, "csrf": get_token(request),
            "page_url": page_url, "search": _rev(request, "explore:search_api"),
            "type_url": _rev(request, "explore:home") + "?node=",
            "part_url": _rev(request, "explore:part", args=["X00000000000-00000"]),
            # #248: Install hands an item of these types to the checklist the plan names for it, the position filled in
            "checklists": _positions_checklists(inst, part_type_id) if writable else {},
            "checklist_url": _rev(request, "explore:checklist", args=["X00000000000-00000", "NAME"]),
        },
        "n_families": len(cat["families"]) if cat else 0,
        "n_positions": sum(len(positions.names(cat, k)) for k in cat["families"]) if cat else 0,
        "problems": positions.problems(cat) if cat else [],
        "last": vs[0] if vs else None,
        "n_versions": len(vs),
        "file_name": positions.file_name(part_type_id),
        "seeds": sorted(positions.SEEDS.items()),
        "label_url": page_url, **_label_sheets(),   # #250: the Print dialog
    })


_POS_SHOWN = 300   # names a preview lists of those a save adds or removes


def _positions_family_form(post) -> dict:
    """The editor's family form as ``positions.put_family`` takes it: its fields a row each."""
    form = {k: post[k] for k in ("name", "prefix", "group", "types", "many", "table", "plan", "place", "stack_row", "stack_col", "place_note") if k in post}
    cols = ("key", "label", "options", "note")
    form["fields"] = [dict(zip(cols, r)) for r in zip(*(post.getlist(f"f_{k}") for k in cols))]
    return form


def _positions_picture(raw: dict, key: str) -> dict:
    """The editor's picture of family ``key`` of the file ``raw`` — the
    positions page's own drawing (detector-positions.js, told it is a
    ``draft``: no items, no writes) of that one family, so what a form
    makes is seen as the page will draw it."""
    cat = positions.normalize(raw)
    fam = cat["families"].get(key) if cat else None
    if not fam or not fam["fields"]:
        return {"draft": True, "fam": "", "n": 0, "cat": {"detector": {"digit": ""}, "groups": [], "tables": {}, "families": {}}}
    return {"draft": True, "fam": key, "n": len(positions.names(cat, key)),
            "cat": {**cat, "families": {key: fam}, "groups": [["", [key]]]}}


@login_not_required
@fnal_login_required
def explore_installation_positions_edit_view(request, part_type_id):
    """#244: edit a type's catalogue of Detector Positions — its rules,
    not its names: a family as a form (name, prefix, group, component
    types, its fields a line each, a penetration family's line-and-bay
    table), the naming document, and the whole file as JSON for what the
    forms do not reach. Gated on the type's roles.

    Beside a family's form is its picture — the plan, a place and a name
    in its pieces, as the positions page draws them — redrawn from the
    form as it is typed (``action=draw``, which answers the picture's
    data and writes nothing).

    Nothing is written without a look first: every form posts to a
    preview — the names the change adds and removes, the parts of the
    file it touches — and the preview's Save, with a reason (the
    version's HWDB comment), posts the new version. A change is refused
    when the result is no catalogue (``positions.problems``), when it
    takes away a position an item is at (the who-is-where table; the
    items are named and have to be moved first), and when a newer version
    was saved meanwhile. ``restore`` takes an older version through the
    same preview."""
    inst = instance_of(request)
    page_url = _rev(request, "explore:installation_positions_edit", args=[part_type_id])
    back_url = _rev(request, "explore:installation_positions", args=[part_type_id])
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        link = reverse("hwdb:link")
        return redirect(f"{link}?{urlencode({'next': request.get_full_path(), 'reason': 'expired'})}")
    except FnalUnavailable:
        messages.error(request, FNAL_UNAVAILABLE)
        return redirect(_rev(request, "explore:installation_overview"))
    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)
    row = DetectorPositions.for_instance(inst).filter(part_type_id=part_type_id).first()
    try:   # read strictly: an edit starts from the newest version in HWDB, never from a copy that may be behind
        vs = production.versions(api.get_component_type_images(part_type_id).get("data") or [], positions.file_name(part_type_id))
    except requests.RequestException as e:
        messages.error(request, f"HWDB could not be read — {_hwdb_error_detail(e)}")
        return redirect(back_url)
    if not vs:
        return redirect(back_url)   # nothing to edit: the positions page offers the seed
    raw = row.data if row and row.image_id == vs[0]["image_id"] else production._load(api, vs[0]["image_id"])
    if positions.normalize(raw) is None:
        messages.error(request, "The newest version in HWDB could not be read.")
        return redirect(back_url)
    if not (row and row.image_id == vs[0]["image_id"]):
        positions.cache(inst, part_type_id, raw, vs[0]["image_id"])
    raw = positions.body(raw)
    role_gate = _type_role_gate(request, inst, api, part_type_id) if inst in settings.HWDB_WRITE_INSTANCES else None
    can_edit = inst in settings.HWDB_WRITE_INSTANCES and role_gate is None
    node = HierarchyNode.for_instance(inst).filter(level=HierarchyNode.LEVEL_TYPE, part_type_id=part_type_id).first()
    g, post = request.GET, request.POST
    fam_key, errors, form, preview = (g.get("fam") or "").strip().upper(), [], None, None
    adding, as_text = bool(g.get("new")), bool(g.get("text"))
    like = g.get("from") or ""   # a new family started from this one

    def _check(new: dict, reason: str = "") -> dict:
        """The preview of saving ``new``: what it changes and what refuses it."""
        bad = positions.refusals(new)
        ch = positions.change(raw, new) if not bad else {"adds": [], "removes": [], "parts": []}
        gone = set(ch["removes"])
        held = list(DetectorPositionItem.for_instance(inst).filter(detector=part_type_id, position__in=gone)
                    .order_by("position", "part_id").values("part_id", "position")) if gone else []
        for h in held:
            h["url"] = _rev(request, "explore:part", args=[h["part_id"]])
        return {"raw": json.dumps(new), "base": vs[0]["image_id"], "reason": reason, "problems": bad, "held": held,
                "n_adds": len(ch["adds"]), "n_removes": len(ch["removes"]), "adds": ch["adds"][:_POS_SHOWN],
                "removes": ch["removes"][:_POS_SHOWN], "more_adds": max(0, len(ch["adds"]) - _POS_SHOWN),
                "more_removes": max(0, len(ch["removes"]) - _POS_SHOWN), "parts": ch["parts"], "same": new == raw,
                "ok": not bad and not held and new != raw}

    if request.method == "POST":
        if not can_edit:
            return HttpResponseForbidden("Detector positions are edited with one of the type’s HWDB roles, on a write instance.")
        action = post.get("action") or ""
        if action in ("family", "draw"):
            fam_key, adding, like = (post.get("key") or "").strip().upper(), bool(post.get("new")), post.get("like") or ""
            form = _positions_family_form(post)
            new, errors = positions.put_family(raw, fam_key, form, new=adding, like=like)
            if action == "draw":
                errors = errors or positions.refusals(new)
                return JsonResponse({"errors": errors, **({} if errors else _positions_picture(new, fam_key))})
            preview = None if errors else _check(new)
        elif action == "remove" and post.get("key") in raw["families"]:
            preview = _check(positions.drop_family(raw, post["key"]))
        elif action == "generic":   # #245: the detector's generic families, those the file lacks
            preview = _check(positions.with_generic(raw))
        elif action == "document":
            new = {**raw, "document": {"name": (post.get("doc_name") or "").strip(), "url": (post.get("doc_url") or "").strip()}}
            preview = _check(new)
        elif action == "text":
            as_text, form = True, {"text": post.get("text") or ""}
            try:
                new = json.loads(form["text"])
                if not isinstance(new, dict):
                    raise ValueError("the file is one JSON object")
                preview = _check(positions.body(new))
            except ValueError as e:
                errors = [f"Not JSON — {e}"]
        elif action == "restore" and post.get("image") in {v["image_id"] for v in vs[1:]}:
            v = next(v for v in vs if v["image_id"] == post["image"])
            old = production._load(api, v["image_id"])
            if positions.normalize(old) is None:
                errors = ["That version could not be read."]
            else:
                preview = _check(positions.body(old), f"Restored the version of {v['when']}")
        elif action == "save":
            reason = (post.get("reason") or "").strip()
            try:
                new = json.loads(post.get("raw") or "")
            except ValueError:
                new = None
            if not isinstance(new, dict):
                return HttpResponseBadRequest("Nothing to save.")
            preview = _check(new, reason)
            if post.get("base") != vs[0]["image_id"]:
                errors = ["A newer version was saved meanwhile — make the change again on it."]
                preview = None
            elif preview["ok"] and not reason:
                errors = ["Say why: the reason is the version’s comment in HWDB."]
            elif preview["ok"]:
                actor = activity.actor_of(request)
                try:
                    body = positions.write(api, part_type_id, new, f"{reason} — by {actor}", actor, timezone.localdate().isoformat())
                    if body.get("status") != "OK":
                        errors = [f"HWDB rejected it — {body.get('data') or body}"]
                except requests.RequestException as e:
                    errors = [f"HWDB rejected it — {_hwdb_error_detail(e)}"]
                if not errors:
                    positions.cache(inst, part_type_id, {**new, "updated_by": actor, "updated": timezone.localdate().isoformat()},
                                    str(body.get("image_id") or ""))
                    activity.log(inst, ActivityEvent.KIND_CURATION,
                                 f"Detector positions of {part_type_id}: {preview['n_adds']} names added, {preview['n_removes']} removed — {reason}",
                                 part_type_id=part_type_id, actor=actor)
                    messages.success(request, f"Saved — version {len(vs) + 1} of {positions.file_name(part_type_id)}.")
                    return redirect(back_url)
        else:
            return HttpResponseBadRequest("No such action.")
        if action != "save" and preview and (preview["problems"] or preview["same"]):   # back to the form, which says why
            errors, preview = preview["problems"] or ["Nothing changed."], None

    cat = positions.normalize(raw)
    fam = raw["families"].get(fam_key) if fam_key and not adding else None
    like = like if adding and like in raw["families"] else ""
    src = fam if fam is not None else raw["families"].get(like)   # the family the form shows: the one edited, or the one a new family starts from
    bay_table = str(src["bay"].get("table") or "") if src and isinstance(src.get("bay"), dict) else ""
    if (fam is not None or adding) and form is None:
        f = src or {}
        form = {"name": "" if like else f.get("name", ""), "prefix": "" if like else f.get("prefix", ""), "group": positions.group_of(raw, like or fam_key),
                "types": " ".join(f.get("types") or []), "many": "1" if f.get("many") else "", "fields": positions.field_rows(f.get("fields")),
                "table": positions.table_text((raw.get("tables") or {}).get(bay_table)), **positions.draw_form(f.get("draw"))}
    return render(request, "explore/installation_positions_edit.html", {
        "active_nav": "installation",
        "sidebar": navigation.sidebar_tree(inst, {}),
        "side_hidden": True,
        "part_type_id": part_type_id,
        "type_name": (node.name if node else "") or part_type_id,
        "page_url": page_url, "back_url": back_url,
        "can_edit": can_edit, "role_gate": role_gate, "errors": errors, "preview": preview,
        "mode": "preview" if preview else "family" if (fam is not None or adding) else "text" if as_text else "list",
        "fam_key": fam_key, "adding": adding, "form": form, "like": like,
        "plans": positions.PLANS, "places": positions.PLACES, "no_rows": positions.NO_ROWS,
        "generic": [k for k in positions.with_generic(raw)["families"] if k not in raw["families"]],   # #245: what "+ Generic" would add
        "picture": _positions_picture(raw, fam_key if fam is not None else like),   # a new family's: the one it starts from, until it has a code
        "bay_table": bay_table,
        "bay_shared": [k for k, f in raw["families"].items()
                       if (adding or k != fam_key) and isinstance(f.get("bay"), dict) and f["bay"].get("table") == bay_table] if bay_table else [],
        "groups": [gr[0] for gr in cat["groups"]],
        "families": [{"group": gr[0], "key": k, "name": cat["families"][k]["name"], "prefix": cat["families"][k]["prefix"],
                      "types": cat["families"][k]["types"], "many": cat["families"][k]["many"], "n": len(positions.names(cat, k)),
                      "fields": ", ".join(d["label"] for d in cat["families"][k]["fields"])}
                     for gr in cat["groups"] for k in gr[1]],
        "document": cat["document"],
        "text": (form or {}).get("text") or json.dumps(raw, indent=1, ensure_ascii=False),
        "versions": [{**v, "n": len(vs) - i} for i, v in enumerate(vs)], "file_name": positions.file_name(part_type_id),
    })


def _installation_map_url(request, part_type_id, steps) -> str:
    """The Map tab's address — "" for a type without a plan and for a
    component's own plan (its steps list the type itself): the drawing is
    the detector's."""
    if steps is None or any(p["type"] == part_type_id for s in steps for p in s["parts"]):
        return ""
    return _rev(request, "explore:installation_map", args=[part_type_id])


_MAP_KIND_RX = re.compile(r"^[a-z0-9_-]{1,30}$")


@login_not_required
@fnal_login_required
def explore_installation_map_view(request, part_type_id):
    """#219 (Hajime + Anselmo 2026-11-12): the 3D installation map — a
    schematic model whose positions are the drawing's own (HWDB has none
    yet), each kind of position linked to a component type. The links are
    kept locally (``InstallationMap``), restored from the type's newest
    ``Installation_map_<type>.json`` when there is no row; ``action=link``
    changes one, ``action=sync`` posts them to HWDB — both gated on the
    type's roles. ``?status=1`` is the page's status read, JSON: per
    linked type, the items whose Specifications name a position (one live
    listing per type, in parallel). Step names come from the cached plan.

    #247: on a type with a catalogue of Detector Positions, a drawn kind
    that is one of its families (``installation.MAP_FAMILIES``) takes the
    family's names (``dp.families[key].index``, by the codes the drawing
    knows), its component types and the items of the who-is-where table
    (``dp.held``) — off the local copies, no HWDB call; the page changes a
    family's types and refreshes the table through the Detector Positions
    page's own actions (``dp.url``). The kinds that are no family keep
    the links above. ``?pos=<name>`` opens it at that position."""
    inst = instance_of(request)
    page_url = _rev(request, "explore:installation_map", args=[part_type_id])
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        link = reverse("hwdb:link")
        return redirect(f"{link}?{urlencode({'next': page_url, 'reason': 'expired'})}")
    except FnalUnavailable:
        messages.error(request, FNAL_UNAVAILABLE)
        return redirect(_rev(request, "explore:installation_overview"))
    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)
    row = InstallationMap.for_instance(inst).filter(part_type_id=part_type_id).first()

    if request.GET.get("status"):   # ?kinds=: the kinds the page still links itself — a family's kind is not read (#247)
        own = request.GET.get("kinds")
        tids = sorted({t for k, t in (row.links if row else {}).items() if own is None or k in own.split(",")})
        got = parts.fetch_map(api, installation.positions, tids)
        return JsonResponse({"types": {t: got[t] for t in tids if got.get(t) is not None},
                             "failed": [t for t in tids if got.get(t) is None]})

    role_gate = _type_role_gate(request, inst, api, part_type_id) if inst in settings.HWDB_WRITE_INSTANCES else None
    can_edit = inst in settings.HWDB_WRITE_INSTANCES and role_gate is None
    if request.method == "POST":
        if not can_edit:
            return HttpResponseForbidden("Linking a map’s positions needs one of the type’s HWDB roles, on a write instance.")
        actor = activity.actor_of(request)
        if request.POST.get("action") == "link":
            kind, tid = request.POST.get("kind") or "", (request.POST.get("type") or "").strip().upper()
            if not _MAP_KIND_RX.match(kind) or (tid and not _PTID_RX.match(tid)):
                return HttpResponseBadRequest("A kind and a type id (a letter and 11 digits), or no type to remove the link.")
            links = {k: v for k, v in {**(row.links if row else {}), kind: tid}.items() if v}
            InstallationMap.objects.update_or_create(instance=inst, part_type_id=part_type_id,
                                                     defaults={"links": links, "synced": False, "updated_by": actor})
            return JsonResponse({"ok": True})
        links = row.links if row else {}
        try:
            body = installation.map_write(api, part_type_id, links, actor, timezone.localdate().isoformat())
            ok, why = body.get("status") == "OK", body.get("data") or body
        except requests.RequestException as e:
            ok, why = False, _hwdb_error_detail(e)
        if ok:
            InstallationMap.objects.update_or_create(instance=inst, part_type_id=part_type_id,
                                                     defaults={"links": links, "synced": True, "updated_by": actor})
            activity.log(inst, ActivityEvent.KIND_CURATION, f"Installation map of {part_type_id}: {len(links)} kinds linked",
                         part_type_id=part_type_id, actor=actor)
            messages.success(request, f"Links saved to HWDB — {installation.map_name(part_type_id)}.")
        else:
            messages.error(request, f"HWDB rejected the links — {why}")
        return redirect(page_url)

    if row is None:
        stored = installation.map_read(api, part_type_id)
        if stored is not None:
            row = InstallationMap.objects.create(instance=inst, part_type_id=part_type_id, links=stored, synced=True)
    links = row.links if row else {}
    node = HierarchyNode.for_instance(inst).filter(
        level=HierarchyNode.LEVEL_TYPE, part_type_id=part_type_id).first()
    plan = InstallationPlan.for_instance(inst).filter(part_type_id=part_type_id).first()
    plan_url = _rev(request, "explore:installation_plan", args=[part_type_id])
    positions_url = _rev(request, "explore:installation_positions", args=[part_type_id])
    cat, dp = positions.cached(inst, part_type_id), None
    if cat:
        st = positions.state(cat, inst, part_type_id)
        dp = {"url": positions_url, "held": st["held"], "many": st["many"],   # many: who is at the positions any item may take (#245)
              "order": [k for g in cat["groups"] for k in g[1]], "families": {}}
        for key, fam in cat["families"].items():   # every family's names, the undrawn ones' for their counts
            dp["families"][key] = {"name": fam["name"], "types": fam["types"], "many": fam["many"], "index": positions.index(cat, key)}
    types = list(links.values()) + (positions.types_of(cat) if cat else [])
    return render(request, "explore/installation_map.html", {
        "active_nav": "installation",
        "sidebar": navigation.sidebar_tree(inst, {}),
        "side_hidden": True,
        "part_type_id": part_type_id,
        "type_name": (node.name if node else "") or part_type_id,
        "type_url": navigation.leaf_path_for(inst, part_type_id) or "",
        "plan_url": plan_url,
        "units_url": _rev(request, "explore:installation_units", args=[part_type_id]),
        "positions_url": positions_url,
        "can_edit": can_edit,
        "role_gate": role_gate,
        "synced": bool(row and row.synced),
        "has_row": row is not None,
        "file_name": installation.map_name(part_type_id),
        "map": {"links": links, "names": production.names(inst, types),
                "dp": dp, "pos": request.GET.get("pos") or "", "csrf": get_token(request),
                "steps": {str(s["n"]): {"name": s["name"], "note": s["note"]} for s in (plan.steps if plan else [])},
                "plans": sorted(InstallationPlan.for_instance(inst).filter(part_type_id__in=types)
                                .values_list("part_type_id", flat=True)),
                "plan_url": plan_url,
                "plan_of": _rev(request, "explore:installation_plan", args=["X00000000000"]),
                "type_url": _rev(request, "explore:home") + "?node=",
                "part_url": _rev(request, "explore:part", args=["X00000000000-00000"]),
                "search": _rev(request, "explore:search_api"),
                "page_url": page_url, "can_edit": can_edit},
    })


@login_not_required
@fnal_login_required
def explore_installation_edit_view(request, part_type_id):
    """#217: edit a type's installation plan as text — a zone per
    unindented line, its steps under it, each step's parts under the step
    (``installation.parse_text``). A save posts a new version of
    ``Installation_plan_<type>.json`` (the reason is its HWDB comment),
    rewrites the cache and logs it. Gated on the type's roles."""
    inst = instance_of(request)
    page_url = _rev(request, "explore:installation_edit", args=[part_type_id])
    plan_url = _rev(request, "explore:installation_plan", args=[part_type_id])
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        link = reverse("hwdb:link")
        return redirect(f"{link}?{urlencode({'next': request.get_full_path(), 'reason': 'expired'})}")
    except FnalUnavailable:
        messages.error(request, FNAL_UNAVAILABLE)
        return redirect(_rev(request, "explore:installation_overview"))
    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)
    role_gate = _type_role_gate(request, inst, api, part_type_id) if inst in settings.HWDB_WRITE_INSTANCES else None
    can_edit = inst in settings.HWDB_WRITE_INSTANCES and role_gate is None
    node = HierarchyNode.for_instance(inst).filter(
        level=HierarchyNode.LEVEL_TYPE, part_type_id=part_type_id).first()
    steps, vs = installation.read(api, part_type_id)
    text, errors = installation.to_text(steps or []), []
    cached = InstallationPlan.for_instance(inst).filter(part_type_id=part_type_id).first()   # which components have a plan of their own, as last read

    if request.method == "POST":
        if not can_edit:
            return HttpResponseForbidden("Editing an installation plan needs one of the type’s HWDB roles, on a write instance.")
        text = request.POST.get("plan") or ""
        new, errors = installation.parse_text(text)
        if not errors:
            actor, reason = activity.actor_of(request), (request.POST.get("reason") or "").strip()
            try:
                new = installation.stamp(new, steps, actor, timezone.localdate().isoformat())
                body = installation.write(api, part_type_id, new, reason, actor, timezone.localdate().isoformat())
                if body.get("status") != "OK":
                    errors = [f"HWDB rejected the plan — {body.get('data') or body}"]
            except requests.RequestException as e:
                errors = [f"HWDB rejected the plan — {_hwdb_error_detail(e)}"]
        if not errors:
            installation.cache(inst, part_type_id, installation.keep_resolved(inst, part_type_id, new))
            activity.log(inst, ActivityEvent.KIND_CURATION,
                         f"Installation plan of {part_type_id}: {len(new)} steps" + (f" — {reason}" if reason else ""),
                         part_type_id=part_type_id, actor=actor)
            messages.success(request, f"Plan saved — version {len(vs) + 1} of {installation.plan_name(part_type_id)}.")
            return redirect(plan_url)

    return render(request, "explore/installation_edit.html", {
        "active_nav": "installation",
        "sidebar": navigation.sidebar_tree(inst, {}),
        "side_hidden": True,   # the tree starts folded here — the table wants the width; ☰ shows it (Chao 2026-11-13)
        "part_type_id": part_type_id,
        "type_name": (node.name if node else "") or part_type_id,
        "text": text,
        "errors": errors,
        "editor": {"steps": steps or [], "start_text": bool(errors),   # a text that did not parse stays up as text
                   "names": production.names(inst, [p["type"] for s in steps or [] for p in s["parts"]] + [part_type_id]),
                   "p6": [a for a in p6.options() if a["kind"] == P6Activity.KIND_INSTALL],
                   "statuses": list(installation.STATUSES.items()),
                   "search": _rev(request, "explore:search_api"),
                   "summary": _rev(request, "explore:type_summary"),
                   "checklists": _rev(request, "explore:checklist_names", args=["X00000000000"]),
                   "preview": _rev(request, "explore:text_preview"),   # the description's Markdown, as the plan page renders it
                   "plan": _rev(request, "explore:installation_edit", args=["X00000000000"]),   # a component row's "+ plan" / "✎ plan"
                   "plans": sorted(set(InstallationPlan.for_instance(inst).exclude(part_type_id=part_type_id).values_list("part_type_id", flat=True))
                                   | {p["type"] for s in (cached.steps if cached else []) for p in s.get("parts") or [] if p.get("own_plan")})},
        "n_versions": len(vs),
        "last": vs[0] if vs else None,
        "can_edit": can_edit,
        "role_gate": role_gate,
        "plan_url": plan_url,
        "file_name": installation.plan_name(part_type_id),
    })


def _test_types(api, res: dict) -> dict[str, str]:
    """#213 round 2: checklist name → its test type, loading each QA/QC
    checklist of ``_type_resources`` (one image read per checklist of ONE
    type — the items and linked-parts pages, never the overview); "" when
    the schema sets none or fails to load."""
    out = {}
    for c in res["checklists"]:
        try:
            cfg = json.loads(api.get_image_response(c["image_id"]).content)
            out[c["name"]] = checklistforms.normalize(cfg, c["name"])["test_type_name"] if isinstance(cfg, dict) else ""
        except Exception:
            out[c["name"]] = ""
    return out


def _filled_map(inst, pids, test_types) -> dict:
    """``{(pid, test_type_name): newest created}`` off the mirror's test
    events — which checklists have a record on which item."""
    tts = [t for t in set(test_types) if t]
    if not tts or not pids:
        return {}
    return {(pid, ttn): when for pid, ttn, when in (
        HwdbTestEvent.for_instance(inst).filter(part_id__in=list(pids), test_type_name__in=tts)
        .order_by("created").values_list("part_id", "test_type_name", "created"))}


def _es_posted_map(api, pids) -> dict:
    """``{pid: when}`` — the timestamp in the name of the item's newest
    ``ExecutiveSummary_<pid>_<YYYYmmdd_HHMMSS>.pdf`` attachment (the
    summary posted from its ES page), None when none or the fetch failed.
    One images call per item, in parallel — the ES sub-components pane's
    check (``_has_es_map``) with the time (Chao 2026-11-10: the items and
    linked-parts pages say whether a summary is posted, and when; the
    activity feed can't — it is a rolling window)."""
    def _check(cli, pid):
        best, pre = None, f"executivesummary_{pid.lower()}_"
        for i in (cli.get_images(pid).get("data") or []):
            n = str(i.get("image_name") or "")
            if n.lower().startswith(pre):
                try:
                    ts = datetime.strptime(n[len(pre):].rsplit(".", 1)[0], execsummary.FILENAME_TS_FMT)
                except ValueError:
                    continue
                best = ts if best is None or ts > best else best
        return best
    return parts.fetch_map(api, _check, pids) if pids else {}


def _origin(request, inst) -> dict | None:
    """#213 round 2 (Chao 2026-11-10): the Resources table a visitor came
    from — ``?from=<consortium type>`` on the Items and Linked-parts pages,
    carried along so their breadcrumbs lead back to it (a type may sit in
    several tables, so the page can't know otherwise). None when absent
    or malformed."""
    ptid = (request.GET.get("from") or "").strip().upper()
    if not _PTID_RX.match(ptid):
        return None
    node = HierarchyNode.for_instance(inst).filter(level=HierarchyNode.LEVEL_TYPE, part_type_id=ptid).first()
    return {"ptid": ptid, "name": (node.name if node else "") or ptid,
            "url": _rev(request, "explore:production_resources", args=[ptid])}


def _item_resources(request, pid: str, res: dict, tts: dict, filled: dict, es_posted: dict) -> dict:
    """One item's row on the items / linked-parts pages: each QA/QC checklist
    of its type linking THIS item's form, with the date of its record when
    the mirror has one; the type's procedures; its ES page, with when its
    summary was posted (``_es_posted_map``) if it was."""
    tid = pid.rsplit("-", 1)[0]
    return {
        "checklists": [{"name": c["name"], "url": _rev(request, "explore:checklist", args=[pid, c["name"]]),
                        "filled": filled.get((pid, tts.get(c["name"]) or ""))} for c in res["checklists"]],
        "procedures": [{"name": c["name"], "url": _rev(request, "explore:type_checklist", args=[tid, c["name"]])}
                       for c in res["procedures"]],
        "es_url": _rev(request, "explore:exec_summary", args=[pid]),   # every item has one (Hajime's policy), config or not (Chao 2026-11-10)
        "es_when": es_posted.get(pid),
        "part_url": _rev(request, "explore:part", args=[pid]),
        "tree_url": _rev(request, "explore:part_tree", args=[pid]),
    }


@login_not_required
@fnal_login_required
def explore_type_es_view(request, part_type_id):
    """#213: the type's executive summaries — its items from the mirror,
    one line each with a link to the item's ES, as the checklist chooser
    lists them (#110). Mirror-only per item: no ES is read here; one image
    listing says whether the type has an ES config at all."""
    inst = instance_of(request)
    page_url = _rev(request, "explore:type_es", args=[part_type_id])
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        link = reverse("hwdb:link")
        return redirect(f"{link}?{urlencode({'next': page_url, 'reason': 'expired'})}")
    except FnalUnavailable:
        messages.error(request, FNAL_UNAVAILABLE)
        return redirect(_rev(request, "explore:home"))
    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)
    node = HierarchyNode.for_instance(inst).filter(
        level=HierarchyNode.LEVEL_TYPE, part_type_id=part_type_id).first()
    has_config = execsummary._newest_config_row(production._listing(api, part_type_id), part_type_id) is not None
    return render(request, "explore/type_es.html", {
        "active_nav": "hardware",
        "sidebar": navigation.sidebar_tree(inst, {}),
        "part_type_id": part_type_id,
        "type_name": (node.name if node else "") or part_type_id,
        "type_url": navigation.leaf_path_for(inst, part_type_id) or "",
        "has_config": has_config,
        "parts_page": _items_page(request, inst, part_type_id),
    })



# The items tables' sortable columns (Cathode group via Chao, 2026-11-18):
# ?sort=<key> ascending, ?sort=-<key> descending.
_NO_STATUS = "(none)"
_ITEM_SORTS = {"pid": "part_id", "type": "part_type_id", "serial": "serial_number",
               "status": "status", "by": "created_by", "updated": "updated"}


def _items_page(request, inst, part_type_id, annotations=None, type_names=None):
    """One page (50) of a type's mirrored items for the items tables — the
    type page, the checklist chooser, the ES list, the Items page — sorted
    by the column ``?sort=`` names, newest update first without one;
    ``?status=`` keeps the items of one status, ``?type=`` those of one of
    the types, ``?q=`` those whose PID (so the type id), serial number,
    status, creator or type name (``type_names``, id → name) contains the
    text. ``part_type_id`` may be a list of types (#221, a subsystem's).
    ``annotations`` adds sortable columns of the caller's own. The page
    carries ``sort``, ``status``, ``only_type``, ``q``, ``conds`` and what its links
    append: ``sort_qs`` (pager), ``filter_qs`` (headers), ``sort_only``."""
    cols = {**_ITEM_SORTS, **{k: k for k in annotations or {}}}
    sort = request.GET.get("sort") or ""
    if sort.lstrip("-") not in cols:
        sort = "-updated"
    col = F(cols[sort.lstrip("-")])
    types = [part_type_id] if isinstance(part_type_id, str) else list(part_type_id)
    conds = {}   # the filters in force, by name — a list's counts leave its own out
    status = request.GET.get("status") or ""   # _NO_STATUS = the items with none
    if status:
        conds["status"] = Q(status="" if status == _NO_STATUS else status)
    only = request.GET.get("type") or ""
    if only not in types:
        only = ""
    if only:
        conds["type"] = Q(part_type_id=only)
    q = (request.GET.get("q") or "").strip()
    if q:
        named = [t for t, n in (type_names or {}).items() if q.lower() in n.lower()]
        conds["q"] = (Q(part_id__icontains=q) | Q(serial_number__icontains=q)
                      | Q(status__icontains=q) | Q(created_by__icontains=q)
                      | Q(part_type_id__in=named))
    rows = (HwdbComponentEvent.for_instance(inst)
            .filter(part_type_id__in=types, *conds.values())
            .annotate(**(annotations or {}))
            .order_by(col.desc(nulls_last=True) if sort.startswith("-") else col.asc(nulls_last=True),
                      F("created").desc(nulls_last=True), "part_id"))
    page = Paginator(rows, 50).get_page(request.GET.get("page"))
    page.sort, page.status, page.only_type, page.q, page.conds = sort, status, only, q, conds
    page.sort_only = "" if sort == "-updated" else f"&sort={sort}"
    kept = {k: v for k, v in (("type", only), ("status", status), ("q", q)) if v}
    page.filter_qs = "&" + urlencode(kept) if kept else ""
    page.sort_qs = page.sort_only + page.filter_qs
    return page


def _subsystem_items(request, inst, ctx):
    """#221 (Cathode group via Hajime, 2026-11-18): every mirrored item of a
    subsystem's types on the subsystem's page — ``(page, facts)``, or
    ``(None, None)`` for a subsystem whose types hold no items. Mirror only:
    a type never synced has no rows, so the page names those, and a synced
    type the hierarchy counts more items for than the mirror holds
    (``behind`` — as of the last hierarchy refresh). Each row carries
    ``tests``: how many test types are recorded on the item (no "of how
    many" — not every item takes every test, Chao 2026-11-18; the mirror
    keeps no pass / fail). ``refresh`` lists the
    synced types' listing sweeps (``type_locations``, one call per 500
    items), which the page's Refresh status runs to re-stamp the statuses."""
    leaves = [l for l in HierarchyNode.for_instance(inst).filter(
        level=HierarchyNode.LEVEL_TYPE, project=ctx["project"],
        system_id=ctx["system_id"], subsystem_id=ctx["subsystem_id"]).order_by("name")]
    with_items = [l for l in leaves if l.n_components]
    if not with_items:
        return None, None
    urls = {l.part_type_id: navigation.leaf_path_for(inst, l.part_type_id) for l in leaves}
    names = {l.part_type_id: l.name for l in leaves}
    page = _items_page(request, inst, list(names), type_names=names)
    tests = HwdbTestEvent.for_instance(inst).filter(part_type_id__in=list(names))
    recorded = dict(tests.filter(part_id__in=[p.part_id for p in page]).values("part_id")
                    .annotate(n=Count("test_type_name", distinct=True)).values_list("part_id", "n"))
    for p in page:
        p.type_name, p.type_url = names[p.part_type_id], urls[p.part_type_id]
        p.tests = recorded.get(p.part_id, 0)
    synced = [l.tests_synced_at for l in with_items if l.tests_synced_at]
    def under(skip):   # the subsystem's items under every filter in force but one
        return HwdbComponentEvent.for_instance(inst).filter(
            part_type_id__in=list(names), *(c for k, c in page.conds.items() if k != skip))
    statuses = list(under("status").values("status").annotate(n=Count("id")).order_by("status"))
    for s in statuses:
        s["status"] = s["status"] or _NO_STATUS
    if page.status and page.status not in [s["status"] for s in statuses]:
        statuses.append({"status": page.status, "n": 0})   # the one picked stays listed
    of_type = dict(under("type").values("part_type_id").annotate(n=Count("id"))
                   .values_list("part_type_id", "n"))
    mirrored = dict(HwdbComponentEvent.for_instance(inst).filter(part_type_id__in=list(names))
                    .values("part_type_id").annotate(n=Count("id")).values_list("part_type_id", "n"))
    return page, {
        "n_types": len(with_items), "n_synced": len(synced),
        "oldest": min(synced, default=None),
        "unsynced": [{"name": l.name, "url": urls[l.part_type_id]}
                     for l in with_items if not l.tests_synced_at],
        "types": [{"id": l.part_type_id, "name": l.name, "n": of_type.get(l.part_type_id, 0)}
                  for l in with_items],
        "behind": [{"name": l.name, "url": urls[l.part_type_id],
                    "n": l.n_components - mirrored.get(l.part_type_id, 0)}
                   for l in with_items
                   if l.tests_synced_at and l.n_components > mirrored.get(l.part_type_id, 0)],
        "statuses": sorted(statuses, key=lambda s: s["status"] == _NO_STATUS),
        "refresh": [{"name": l.name, "url": _rev(request, "explore:type_locations", args=[l.part_type_id])}
                    for l in with_items if l.tests_synced_at],
    }


@login_not_required
@fnal_login_required
def explore_type_items_view(request, part_type_id):
    """#213 round 2 (Hajime 2026-11-10, his table 2): the Items page — the
    type's items, one line each — PID, serial, status — with every QA/QC
    checklist of the type linking THIS item's form and ticked with the
    date when the mirror holds a record, the type's procedures, the
    item's executive summary when the type has an ES config, and its
    linked parts. Reached from the Resources table's Items column (Chao
    2026-11-10: the Exec summaries links keep the plain per-type ES list,
    ``explore_type_es_view``). One image listing and one read per
    checklist for the type; the items and their records from the mirror."""
    inst = instance_of(request)
    page_url = _rev(request, "explore:type_items", args=[part_type_id])
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        link = reverse("hwdb:link")
        return redirect(f"{link}?{urlencode({'next': page_url, 'reason': 'expired'})}")
    except FnalUnavailable:
        messages.error(request, FNAL_UNAVAILABLE)
        return redirect(_rev(request, "explore:home"))
    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)
    node = HierarchyNode.for_instance(inst).filter(
        level=HierarchyNode.LEVEL_TYPE, part_type_id=part_type_id).first()
    res = _type_resources(api, inst, part_type_id)
    tts = _test_types(api, res)
    parts_page = _items_page(request, inst, part_type_id)
    pids = [p.part_id for p in parts_page]
    filled = _filled_map(inst, pids, tts.values())
    es_posted = _es_posted_map(api, pids)
    origin = _origin(request, inst)
    for p in parts_page:
        p.res = _item_resources(request, p.part_id, res, tts, filled, es_posted)
        if origin:
            p.res["tree_url"] += f"?from={origin['ptid']}"   # the trail goes on to Linked parts
    return render(request, "explore/type_items.html", {
        "active_nav": "hardware",
        "sidebar": navigation.sidebar_tree(inst, {}),
        "part_type_id": part_type_id,
        "type_name": (node.name if node else "") or part_type_id,
        "type_url": navigation.leaf_path_for(inst, part_type_id) or "",
        "has_config": res["es"],
        "origin": origin,
        "parts_page": parts_page,
    })


def _part_tree_links(api, inst, pid: str, path: list[str], via: str) -> tuple[list[dict], str]:
    """#254 (Hajime + Chao 2026-12-04): what a row of the Linked parts tree
    opens to — every item ``pid`` is linked to, each a ``kind``:

    - ``up``: the item it is inside (its ``/container``), first — Chao: "it
      can also trace up to the parents". Not read for a row reached as a
      plain part (``via`` ``part``): that one's container is the row above.
      A cable's is its bundle; one that is among the cable's own connections
      is no parent (the older row shape, ADR-0018) and is left out.
    - ``part``: a sub-component; ``mount``: a cable whose END sits at one of
      the item's positions.
    - ``end``: for a cable, the device at each of its connected ENDs —
      Hajime: "keep tracing when a cable is connected on both ends".

    ``path`` is the branch from the page's item down to ``pid``. The item the
    branch came from is left out; one further up the branch is listed but
    cannot be opened again (``stop``) — his rule, by item, so a trace never
    loops. One ``/subcomponents`` read, and the ``/container`` one. The note
    is for a cable that leads no further."""
    came = path[-2] if len(path) > 1 else ""
    manifest = [m for m in current_manifest(api.get_subcomponents(pid).get("data") or []) if m["part_id"]]
    peers = {m["part_id"] for m in manifest if m["peer"]}
    kids = []
    if via != "part":
        try:
            up = current_container(api.get_container(pid).get("data"))
        except requests.RequestException:
            up = None
        if up and up["part_id"] and up["part_id"] != came and up["part_id"] not in peers:
            at = up.get("functional_position")
            kids.append({"part_id": up["part_id"], "type_name": up.get("type_name"), "kind": "up",
                         "position": f"holds it at {at}" if at else "holds it"})
    for m in manifest:
        if m["part_id"] == came:
            continue
        at = m["functional_position"] or ""
        if m["peer"]:
            kind, position = "end", " → ".join(x for x in (m["via"], at) if x)
        elif m["connection"]:
            kind, position = "mount", " · ".join(x for x in (at, m["connection"]) if x)
        else:
            kind, position = "part", at
        kids.append({"part_id": m["part_id"], "type_name": m["type_name"], "kind": kind, "position": position})
    for k in kids:
        k["stop"] = k["part_id"] in path
    note = ""
    if not any(k["kind"] == "end" for k in kids) and HierarchyNode.for_instance(inst).filter(
            level=HierarchyNode.LEVEL_TYPE, part_type_id=pid.rsplit("-", 1)[0], category="cable").exists():
        note = "No other end connected" if peers else "Not connected"
    return kids, note


def _part_tree_rows(request, api, inst, cache: dict, kids: list[dict], level: int, path=()) -> list[dict]:
    """#213 round 2 (Hajime's table 3): one level of an item's linked parts
    as rows — the manifest's type name and position, and each part's
    resources (``_item_resources``), the type's listing and schemas read
    once per type (``cache``), the records from the mirror in one query,
    the posted summaries one images call per part. #254: a row carries how
    it was reached (``kind``) and its branch (``path``), which its ▸ sends
    back (``_part_tree_links``)."""
    pids = [k["part_id"] for k in kids]
    for k in kids:
        tid = k["part_id"].rsplit("-", 1)[0]
        if tid not in cache:
            res = _type_resources(api, inst, tid)
            cache[tid] = (res, _test_types(api, res))
    filled = _filled_map(inst, pids, [t for res, tts in cache.values() for t in tts.values()])
    es_posted = _es_posted_map(api, pids)
    nm = production.names(inst, [k["part_id"].rsplit("-", 1)[0] for k in kids])
    out = []
    for k in kids:
        tid = k["part_id"].rsplit("-", 1)[0]
        res, tts = cache[tid]
        out.append({"pid": k["part_id"], "level": level, "label": k.get("type_name") or nm.get(tid) or tid,
                    "position": k.get("position") or k.get("functional_position") or "",
                    "kind": k.get("kind") or "", "stop": bool(k.get("stop")), "path": ",".join([*path, k["part_id"]]),
                    **_item_resources(request, k["part_id"], res, tts, filled, es_posted)})
    return out


@login_not_required
@fnal_login_required
def explore_part_tree_view(request, part_id):
    """#213 round 2 (Hajime 2026-11-10, his table 3): one item's linked
    parts as a tree with the items page's columns — the item, then its
    direct sub-components; a row's ▸ loads ITS direct sub-components
    (``?node=<pid>&level=<n>`` renders those rows alone), one level at a
    time like the part page's Assembly card, so a top-level item never
    fans out into the whole detector (Chao). Live: one manifest read per
    expanded node, one listing and the schemas per new type; the
    checklist records from the mirror. #254: a row opens to all the item
    is linked to — its parts, a cable's other ENDs, the item it is inside
    (``_part_tree_links``; ``&path=`` the row's branch, ``&via=`` how the
    row was reached) — still one level a click."""
    inst = instance_of(request)
    page_url = _rev(request, "explore:part_tree", args=[part_id])
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        link = reverse("hwdb:link")
        return redirect(f"{link}?{urlencode({'next': page_url, 'reason': 'expired'})}")
    except FnalUnavailable:
        messages.error(request, FNAL_UNAVAILABLE)
        return redirect(_rev(request, "explore:part", args=[part_id]))
    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)
    cache: dict = {}
    node = (request.GET.get("node") or "").strip().upper()
    if node:
        try:
            level = max(1, min(int(request.GET.get("level") or 1), 30))
        except ValueError:
            level = 1
        path = [p for p in (request.GET.get("path") or "").upper().split(",") if _POS_PID_RX.match(p)][-60:]
        if not path or path[-1] != node:
            path.append(node)
        kids, note = _part_tree_links(api, inst, node, path, request.GET.get("via") or "part")
        return render(request, "explore/_part_tree_rows.html", {
            "rows": _part_tree_rows(request, api, inst, cache, kids, level, path), "note": note, "note_level": level})
    comp = api.get_component(part_id).get("data") or {}
    tid = part_id.rsplit("-", 1)[0]
    kids, note = _part_tree_links(api, inst, part_id, [part_id], "")
    root = _part_tree_rows(request, api, inst, cache, [{"part_id": part_id,
                                                        "type_name": (comp.get("component_type") or {}).get("name"),
                                                        "functional_position": ""}], 0)
    rows = root + _part_tree_rows(request, api, inst, cache, kids, 1, [part_id])
    return render(request, "explore/part_tree.html", {
        "active_nav": "hardware",
        "sidebar": navigation.sidebar_tree(inst, {}),
        "part_id": part_id,
        "part_type_id": tid,
        "type_name": root[0]["label"],
        "type_url": navigation.leaf_path_for(inst, tid) or "",
        "serial": comp.get("serial_number") or "",
        "origin": _origin(request, inst),
        "rows": rows,
        "n_kids": len(kids),
        "note": note, "note_level": 1,
    })


_TYPE_TREE_TYPES, _TYPE_TREE_DEPTH = 200, 12


def _type_tree_rows(request, api, inst, root: str, under: dict | None = None) -> list[dict] | None:
    """The rows of a type's subcomponent tree: the type, then under it one
    row per group of subcomponents taking the same type (``n`` of them, their
    names listed), each followed by that type's own groups, to the bottom.
    ``total`` is how many of a row's type one item of the root type holds —
    the counts multiplied down the branch. A subcomponent taking several
    types (#210) is a row per type, those after the first ``alt``. One type
    record read per distinct type, a level at a time; a cable type is a leaf
    (its connectors name what it plugs into, not what it is made of), and so
    is a type already on its own branch. None when the root cannot be read.

    #255 (Hajime 2026-12-04: "could we not stop tracing at a cable, but stops
    whenever it sees a repeated type?"): a cable row whose type has a
    connection in the mirror ``plugs`` — its ▸ fetches ``_type_tree_plugs``;
    it carries its branch (``path``) for that. ``under`` is the other fetch,
    of a device type's row past a cable — ``{"level", "path", "key"}``: the
    rows below ``root`` alone, from that level, with the branch so far, and
    no ``total``: one item of the page's type does not hold what a cable
    leads to."""
    records: dict = {}
    frontier = [root]
    for _ in range(_TYPE_TREE_DEPTH + 1):
        frontier = [t for t in dict.fromkeys(frontier) if t not in records][:_TYPE_TREE_TYPES - len(records)]
        if not frontier:
            break
        records.update(parts.fetch_map(api, lambda c, t: c.get_component_type(t).get("data") or {}, frontier))
        frontier = [t for f in frontier if (rec := records.get(f)) and rec.get("category") != "cable"
                    for t in sorted(parts.child_types(rec.get("connectors")))]
    if not records.get(root):
        return None
    names = dict(HierarchyNode.for_instance(inst)
                 .filter(level=HierarchyNode.LEVEL_TYPE, part_type_id__in=list(records))
                 .values_list("part_type_id", "name"))
    home = _rev(request, "explore:home")

    def name_of(tid):   # full_name is project.system.subsystem.name; the name may hold periods
        return names.get(tid) or ((records.get(tid) or {}).get("full_name") or "").split(".", 3)[-1] or tid

    def holds(tid):
        rec = records.get(tid) or {}
        return rec.get("category") != "cable" and bool(rec.get("connectors"))

    rows = [] if under else [
        {"level": 0, "key": root, "tid": root, "name": name_of(root), "url": f"{home}?node={root}",
         "has_children": holds(root),
         "note": "a cable type — its connectors are on its own page" if records[root].get("category") == "cable" else ""}]

    def walk(tid, level, total, path, key):
        for g in parts.subcomponent_groups(records[tid].get("connectors")):
            n = len(g["names"])
            for i, t in enumerate(g["types"] or [""]):
                rec = records.get(t)
                note = ("no type set" if not t else
                        "this type again" if t in path else
                        "cable" if rec and rec.get("category") == "cable" else
                        "could not be read" if t in records and not rec else
                        "not followed" if t not in records or (holds(t) and level >= _TYPE_TREE_DEPTH) else "")
                deeper = not note and holds(t)
                rows.append({"level": level, "key": f"{key}/{t}/{g['names'][0]}", "tid": t,
                             "name": name_of(t) if t else "—", "url": f"{home}?node={t}" if t else "",
                             "n": n, "total": "" if total is None else total * n, "names": g["names"], "alt": i > 0,
                             "has_children": deeper, "note": note, "path": ",".join(sorted(path))})
                if deeper:
                    walk(t, level + 1, None if total is None else total * n, path | {t}, rows[-1]["key"])

    if holds(root):
        if under:
            walk(root, under["level"], None, under["path"] | {root}, under["key"])
        else:
            walk(root, 1, 1, {root}, root)
    linked = cabling.connected_types(inst, {r["tid"] for r in rows if r["note"] == "cable"})
    for r in rows:
        r["plugs"] = r["note"] == "cable" and r["tid"] in linked
    return rows


def _type_tree_plugs(request, inst, cable: str, level: int, path: set, key: str) -> list[dict]:
    """#255: the rows under a cable type's row — what its ENDs plug into, off the mirrored connections of its cables
    (``cabling.end_types``; no HWDB read): a row per END, under it a row per device type cables of the type are
    connected to there, those after the first ``alt``, the device's positions used as its names. A device type opens
    to its own subcomponents (``load``) unless it is on the branch already — "this type again", as everywhere in the
    tree, so a cable leads back to the type it came from and no further. Connections: no counts."""
    leaf = HierarchyNode.for_instance(inst).filter(level=HierarchyNode.LEVEL_TYPE, part_type_id=cable).first()
    home, rows = _rev(request, "explore:home"), []
    for e in cabling.end_types(inst, leaf) if leaf else []:
        end_key = f"{key}/end:{e['end']}"
        rows.append({"level": level, "key": end_key, "kind": "end", "tid": "", "name": e["end"] or "No END named", "url": "",
                     "has_children": True, "note": "END · plugs into" + (" one of" if len(e["types"]) > 1 else "")})
        for i, t in enumerate(e["types"]):
            tid = t["part_type_id"]
            rows.append({"level": level + 1, "key": f"{end_key}/{tid}", "kind": "plug", "tid": tid, "name": t["name"],
                         "url": f"{home}?node={tid}", "names": t["positions"], "alt": i > 0,
                         "note": "this type again" if tid in path else "", "load": tid not in path,
                         "path": ",".join(sorted(path | {cable}))})
    return rows


@login_not_required
@fnal_login_required
def explore_type_tree_view(request, part_type_id):
    """Anselmo 2026-12-01: what a component type is made of, to the bottom —
    its subcomponents, theirs, and so on — for any type and for everyone
    (the Subcomponents page lists one level and is the administrators'
    editor; Linked parts is one item's). The types' definitions only, no
    items read: see ``_type_tree_rows``. #255: past a cable a level a click,
    as rows alone — ``?plugs=<cable type>`` what its ENDs plug into (the
    mirror), ``?node=<type>`` a device type's own subcomponents (its
    records read then); with ``level``, ``path`` (the branch's types) and
    ``key`` (the row's)."""
    inst = instance_of(request)
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        link = reverse("hwdb:link")
        page_url = _rev(request, "explore:type_tree", args=[part_type_id])
        return redirect(f"{link}?{urlencode({'next': page_url, 'reason': 'expired'})}")
    except FnalUnavailable:
        messages.error(request, FNAL_UNAVAILABLE)
        return redirect(_rev(request, "explore:home"))
    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)
    more = (request.GET.get("plugs") or request.GET.get("node") or "").strip().upper()
    if more:
        try:
            level = max(1, min(int(request.GET.get("level") or 1), 60))
        except ValueError:
            level = 1
        path = {t for t in (request.GET.get("path") or "").upper().split(",") if _PTID_RX.match(t)}
        key = (request.GET.get("key") or "")[:1500]
        if not _PTID_RX.match(more):
            return HttpResponseBadRequest("not a type id")
        rows = (_type_tree_plugs(request, inst, more, level, path, key) if request.GET.get("plugs")
                else _type_tree_rows(request, api, inst, more, {"level": level, "path": path, "key": key}))
        if rows is None:
            return HttpResponse(status=502)
        return render(request, "explore/_type_tree_rows.html", {"rows": rows})
    rows = _type_tree_rows(request, api, inst, part_type_id)
    if rows is None:
        messages.error(request, f"Couldn’t read {part_type_id} from HWDB.")
        return redirect(_rev(request, "explore:home"))
    return render(request, "explore/type_tree.html", {
        "active_nav": "shipments" if curation.is_shipping_type(inst, part_type_id) else "hardware",
        "sidebar": navigation.sidebar_tree(inst, {}),
        "part_type_id": part_type_id,
        "type_name": rows[0]["name"],
        "type_url": navigation.leaf_path_for(inst, part_type_id) or "",
        "rows": rows,
        "n_types": len({r["tid"] for r in rows[1:] if r["tid"]}),
    })


@login_not_required
@fnal_login_required
def explore_type_specs_view(request, part_type_id):
    """#260 (Hajime 2026-12-08): the versions of a type's Item Specs
    template, each set against the one before — HWDB makes a version for a
    PATCH that changed no spec, and its own log shows each version whole.
    One live read, for everyone: see ``spechistory``."""
    inst = instance_of(request)
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        link = reverse("hwdb:link")
        page_url = _rev(request, "explore:type_specs", args=[part_type_id])
        return redirect(f"{link}?{urlencode({'next': page_url, 'reason': 'expired'})}")
    except FnalUnavailable:
        messages.error(request, FNAL_UNAVAILABLE)
        return redirect(_rev(request, "explore:home"))
    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)
    # a failed read is said on the page, in HWDB's words, and not by a message on the way to another page —
    # Hajime 2026-12-08: dev D00599800007 "took me to the Overview page … I'm wondering what sort of error
    # message the Explorer is seeing": HWDB answers that type's history with 500 "response validation error"
    # (its own ComponentTypeOut model) while the plain read is fine, so the latest version is shown from that
    error = ""
    try:
        record = api.get_component_type(part_type_id, history=True).get("data")
    except requests.RequestException as e:
        error = str(_hwdb_error_detail(e))
        try:
            record = api.get_component_type(part_type_id).get("data")
        except requests.RequestException:
            record = None
    if not isinstance(record, dict):
        error, record = error or str(record or "no record"), {}
    rows = spechistory.versions((record.get("properties") or {}).get("specifications"))
    if error and rows:
        rows = rows[:1]
        rows[0]["what"] = "latest"
    node = HierarchyNode.objects.filter(instance=inst, part_type_id=part_type_id).first()
    return render(request, "explore/type_specs.html", {
        "active_nav": "shipments" if curation.is_shipping_type(inst, part_type_id) else "hardware",
        "sidebar": navigation.sidebar_tree(inst, {}),
        "part_type_id": part_type_id,
        "type_name": (node.name if node else "") or record.get("full_name") or part_type_id,
        "type_url": navigation.leaf_path_for(inst, part_type_id) or "",
        "rows": rows, "error": error,
        "n_changed": sum(r["what"] in ("changed", "order") for r in rows),
    })


def _cable_fit_error(api, inst, connectors, pos, pid) -> str | None:
    """Why the item ``pid`` cannot go at ``pos`` by its type, naming the
    type(s) the position expects — said before any write (#227). The names
    are the mirror's, a type record read for a type it lacks."""
    if pos not in connectors:
        return f"There is no “{pos}” position." if pos else "Pick a position."
    takes, ctid = parts.accepted_types(connectors[pos]), pid.rsplit("-", 1)[0]
    if ctid in takes:
        return None
    names = {t: name for t, (name, _category) in cabling.type_facts(api, inst, [*takes, ctid]).items()}
    return (f"“{pos}” takes {' or '.join(names.get(t) or t for t in takes)}, "
            f"not {names.get(ctid) or ctid}.")


def _cable_choices(api, inst, part_id, typed, pos) -> dict:
    """The Connect dialog's second step (#227): the cable named by ``typed``
    (a PID, an HWDB URL, a label) and its END : connector slots, those in use
    marked — or ``error``. Three reads: the device's type, the cable's type,
    the cable's own rows."""
    pid = scanning.extract_pid((typed or "").upper())
    if not pid:
        return {"error": f"“{typed}” doesn’t look like a PID."}
    try:
        err = _cable_fit_error(api, inst, _box_connectors(api, part_id.rsplit("-", 1)[0]), pos, pid)
        if err:
            return {"error": err}
        slots = _cable_slots(api, pid)
    except requests.RequestException as e:
        return {"error": f"Couldn’t read {pid} — {_hwdb_error_detail(e)}"}
    if slots is None:
        return {"error": f"{pid} is not a cable."}
    return {"pid": pid, "slots": slots}


_CABLE_LIST_PER = 8


def _cable_list(api, inst, types, q, page, show_all=False) -> dict:
    """The Connect dialog's List (#236, Hajime: one pick for the cable and its
    END : connector): the shared pick list's table — the mirrored cables of
    ``types``, the types a position accepts, those of them that are cable
    types; the four linkable statuses, the rest display-only with
    ``show_all``; ``q`` narrows by PID or serial number — a short page at a
    time, each linkable cable shown coming with its END : connector
    ``slots``, those in use marked, so the list offers the free ones. One
    read per cable shown and one per type; never the type's other cables. A
    cable whose rows could not be read, the second try included, comes with
    ``slots`` None; a type that could not be read raises."""
    types = [t for t in dict.fromkeys(types) if _PTID_RX.match(t)][:20]
    # the types one after the other on the page's own connection: a failed read here would empty the whole list
    records = {t: api.get_component_type(t).get("data") or {} for t in types}
    names = {t: list(r.get("connectors") or {}) for t, r in records.items() if r.get("category") == "cable"}
    rows = _type_candidates(inst, list(names), show_all, False, q)
    total = rows.count()
    pages = max(1, -(-total // _CABLE_LIST_PER))
    try:
        page = min(max(1, int(page or 1)), pages)
    except ValueError:
        page = 1
    shown = [{**_candidate_row(r), "serial": r.serial_number or ""}
             for r in rows[(page - 1) * _CABLE_LIST_PER:page * _CABLE_LIST_PER]]

    def in_use(client, pid):
        return {m["via"] for m in current_manifest(client.get_subcomponents(pid).get("data")) if m.get("via")}
    used = parts.fetch_map(api, in_use, [r["part_id"] for r in shown if r["linkable"]])
    # a read that failed is tried once more, alone: on dev one in a few of the parallel reads drops its connection
    for pid in [p for p, u in used.items() if u is None]:
        try:
            used[pid] = in_use(api, pid)
        except requests.RequestException:
            pass
    for r in shown:
        u = used.get(r["part_id"])
        r["slots"] = None if u is None else [{"name": n, "used": n in u} for n in names[r["part_type_id"]]]
    type_names = dict(HierarchyNode.for_instance(inst).filter(level=HierarchyNode.LEVEL_TYPE, part_type_id__in=names)
                      .values_list("part_type_id", "name"))
    return {"rows": shown, "types": {t: type_names.get(t) or t for t in names},
            "total": total, "page": page, "pages": pages, "per": _CABLE_LIST_PER}


def _cables_write(request, api, inst, part_id) -> None:
    """One write of the Cable connections page (#227), its outcome flashed:
    ``connect=<position>`` with ``pid`` and ``end`` links that END : connector
    of the cable there; ``remove=<position>`` empties it; ``remove_all``
    empties every position holding a cable end. The working side only — the
    cable's other connections are other items' positions. Like Link items,
    the PATCH carries the device's complete positions, each as read (#224).

    ``set_location`` (#229) saves the header's device location instead: one
    key of the item's Item Specs DATA, the rest as read; blank removes it."""
    ptid = part_id.rsplit("-", 1)[0]
    if "set_location" in request.POST:
        loc = " ".join((request.POST.get("location") or "").split())[:cabling.LOCATION_MAX]
        err = (_ensure_spec_data(request, api, ptid)
               or _patch_spec_data(api, part_id, {cabling.LOCATION_KEY: loc} if loc else {},
                                   owned={cabling.LOCATION_KEY}))
        if err:
            messages.error(request, f"Couldn’t save the device location — {err}")
            return
        activity.log(inst, ActivityEvent.KIND_SPEC,
                     f"Device location of {part_id} set to “{loc}”" if loc else f"Device location of {part_id} cleared",
                     part_id=part_id, part_type_id=ptid, actor=activity.actor_of(request))
        cabling.mirror_location(inst, part_id, loc)    # the dashboard's copy of it
        messages.success(request, f"Device location saved — {loc}." if loc else "Device location cleared.")
        return
    try:
        connectors = _box_connectors(api, ptid)
        current = {pos: None for pos in connectors}
        for m in current_manifest(api.get_subcomponents(part_id).get("data")):
            if m["functional_position"] in current and not m["peer"]:
                current[m["functional_position"]] = position_ref(m)
    except requests.RequestException as e:
        messages.error(request, f"Couldn’t read {part_id} — {_hwdb_error_detail(e)}")
        return

    pos = (request.POST.get("connect") or "").strip()
    if pos:
        typed = (request.POST.get("pid") or "").strip()
        pid = scanning.extract_pid(typed.upper()) or ""
        end = (request.POST.get("end") or "").strip()
        err = (None if pid else f"“{typed}” doesn’t look like a PID.") \
            or _cable_fit_error(api, inst, connectors, pos, pid) \
            or _placement_error(inst, connectors, current, pos, pid)
        if not err:
            try:
                slots = _cable_slots(api, pid)
            except requests.RequestException as e:
                slots, err = [], f"Couldn’t read {pid} — {_hwdb_error_detail(e)}"
            if slots is None:
                err = f"{pid} is not a cable."
            elif not err and end not in {s["name"] for s in slots}:
                err = f"{pid} has no “{end}”." if end else "Pick the cable’s END : connector."
        if err:
            messages.error(request, err)
            return
        after, done = {**current, pos: f"{pid}.{end}"}, f"Connected {pid} · {end} at “{pos}”."
    elif request.POST.get("remove_all"):
        ends = [p for p, ref in current.items() if split_subcomp_ref(ref)[1]]
        if not ends:
            messages.error(request, "Nothing is connected here.")
            return
        after = {**current, **{p: None for p in ends}}
        done = f"Removed {len(ends)} connection{'s' if len(ends) != 1 else ''} from {part_id}."
    else:
        pos = (request.POST.get("remove") or "").strip()
        if not current.get(pos):
            messages.error(request, f"“{pos}” holds nothing to remove.")
            return
        after, done = {**current, pos: None}, f"Removed {current[pos]} from “{pos}”."

    try:
        body = api.patch_subcomponents(part_id, {"component": {"part_id": part_id}, "subcomponents": after})
        ok, detail = body.get("status") == "OK", body.get("data") or body
    except requests.RequestException as e:
        logger.warning("cables: write to %s failed: %s", part_id, e)
        ok, detail = False, _hwdb_error_detail(e)
    if not ok:
        messages.error(request, f"HWDB refused — {detail}")    # shown as it comes: it names the connector and where it is in use
        return
    _after_subcomponent_write(api, inst, ptid, part_id, after)
    # the dashboard's mirrored connections (#230): the cables this write touched are read again
    cabling.mirror_cables(api, inst, {split_subcomp_ref(ref)[0] for p in after if after[p] != current[p]
                                      for ref in (after[p], current[p]) if ref and split_subcomp_ref(ref)[1]})
    messages.success(request, done)


def _label_options(g) -> tuple[str, str, str]:
    """The Print dialog's ``show``, ``code`` and ``sheet``, each a known value."""
    return (g.get("show") if g.get("show") in ("label", "pid") else "both",
            "bar" if g.get("code") == "bar" else "qr",
            g.get("sheet") if g.get("sheet") in labels.TEMPLATES else cabling.LABEL_SHEET)


def _cable_label_preview(request, api, inst) -> HttpResponse:
    """The Print dialog's preview: one label as a PNG, drawn by the label
    generator as the sheet will draw it, turned to read across where the
    sheet has it sideways. ``?preview=`` with the item as the
    page already shows it — ``pid``, ``type`` (its type's name), ``l1`` and
    ``l2`` (the label's lines) — and the dialog's ``show``, ``code``, ``name``
    and ``sheet``. The page's connections are not read again; a bar code
    reads the item's record for its external ID, as the sheet does."""
    g = request.GET
    show, code, sheet = _label_options(g)
    pid = scanning.extract_pid((g.get("pid") or "").upper())
    lines = [t for t in ((g.get(k) or "").strip()[:80] for k in ("l1", "l2")) if t]
    job = pid and cabling.label_job(pid, (g.get("type") or "")[:120], lines, show, code, bool(g.get("name")), sheet)
    if not job:
        return HttpResponseBadRequest("Nothing to preview.")
    layout, data = job
    if code == "bar" and show != "label":
        record = parts.fetch_map(api, lambda c, p: labels.item_data(c.get_component(p).get("data") or {}), [pid]).get(pid)
        data["external_id"] = (record or {}).get("external_id") or pid
    return HttpResponse(labels.preview_png(layout, data, settings.HWDB_PROFILES[inst]["ui"], upright=True),
                        content_type="image/png")


def _cable_labels_pdf(request, api, inst, device) -> HttpResponse | None:
    """#229: the Print dialog's sheet — ``?print=`` ``all``, a row's number or
    ``b<n>`` (row n's bundle / tray), ``show`` (``both``, ``label``, ``pid``),
    ``code`` (``qr``, ``bar``), ``name`` (the type name too) and ``sheet``, one
    of the label generator's sheets. Drawn by the label generator, the labels
    in row order, no intro pages. None when there is nothing to print.

    The QR is the item's HWDB address and needs no read; the bar code is the
    external ID (``PID-CC###``), read off each item's record — the bare PID
    where that read fails."""
    g = request.GET
    show, code, sheet = _label_options(g)
    jobs = cabling.label_jobs(device, g.get("print") or "", show, code, bool(g.get("name")), sheet)
    if not jobs:
        return None
    if code == "bar" and show != "label":
        records = parts.fetch_map(api, lambda c, pid: labels.item_data(c.get_component(pid).get("data") or {}),
                                  [data["part_id"] for _, data in jobs])
        for _, data in jobs:
            data["external_id"] = (records.get(data["part_id"]) or {}).get("external_id") or data["part_id"]
    pdf = labels.build_pdf([], [], settings.HWDB_PROFILES[inst]["ui"], intro=False, pairs=jobs)
    resp = HttpResponse(pdf, content_type="application/pdf")
    resp["Content-Disposition"] = f'inline; filename="cable_labels_{device["part_id"]}.pdf"'
    return resp


@login_not_required
@fnal_login_required
def explore_cables_view(request, part_id=None):
    """#226 (Hajime's Cable Connections mock-up, the list-under-the-picture
    layout Chao picked on #225): one endpoint device — its positions that
    take a cable, what is connected at each and where that cable goes on
    its other side(s).

    ``cables/`` is the way in: ``?pid=`` (typed, or filled by the scanner —
    a bare PID, an HWDB URL, a label) goes to that item's page. The page
    reads HWDB live and bounded by the device (``cabling.device_connections``).

    #227, on an instance open to writes: a POST connects a cable at a free
    position or removes connections (``_cables_write``), then comes back to
    the page; ``?slots=<cable>&pos=<position>`` answers the Connect dialog
    with the cable's END : connector slots as JSON, ``?cables=<type ids>`` the
    dialog's List (#236: the pick list's table, a page of those types'
    cables each with its free END : connectors); ``?bundle=<PID>`` offers
    that bundle / tray's cables at the free positions. The cable and the
    bundle can also be scanned with a phone (``phone``: the scanner page's
    link and QR for this device, and the feed the page listens to).

    #229: the device location is typed in the header and saved in the item's
    Item Specs (a POST, so only where writes are open; the field only for an
    account holding one of the type's roles); cable and bundle labels are
    worked out from the connections and the saved locations; ``?print=``
    answers the label sheet as a PDF, on any instance, and ``?preview=`` one
    label of it as a PNG for the Print dialog."""
    inst = instance_of(request)
    ctx = {"active_nav": "hardware", "typed": part_id or ""}
    if part_id is None:
        typed = (request.GET.get("pid") or "").strip()
        pid = scanning.extract_pid(typed.upper())   # a PID typed in lower case counts
        if pid:
            return redirect(_rev(request, "explore:cable_connections", args=[pid.upper()]))
        if typed:
            messages.error(request, f"“{typed}” doesn’t look like a PID.")
        return render(request, "explore/cables.html", {**ctx, "typed": typed})
    can_write = inst in settings.HWDB_WRITE_INSTANCES
    typed_bundle = (request.POST.get("bundle") or request.GET.get("bundle") or "").strip()
    bundle_id = scanning.extract_pid(typed_bundle.upper())
    page_url = _rev(request, "explore:cable_connections", args=[part_id])
    if bundle_id:
        page_url += f"?{urlencode({'bundle': bundle_id})}"
    if request.method == "POST" and not can_write:
        return HttpResponseForbidden("Writes are not enabled here.")
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        link = reverse("hwdb:link")
        return redirect(f"{link}?{urlencode({'next': page_url, 'reason': 'expired'})}")
    except FnalUnavailable:
        messages.error(request, FNAL_UNAVAILABLE)
        return redirect(page_url) if request.method == "POST" else render(request, "explore/cables.html", ctx)
    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)
    if request.method == "POST":
        _cables_write(request, api, inst, part_id)
        return redirect(page_url)
    if "preview" in request.GET:
        return _cable_label_preview(request, api, inst)
    if "slots" in request.GET:
        return JsonResponse(_cable_choices(api, inst, part_id, request.GET.get("slots"),
                                           (request.GET.get("pos") or "").strip()))
    if "cables" in request.GET:
        try:
            return JsonResponse(_cable_list(api, inst, request.GET["cables"].split(","),
                                            (request.GET.get("q") or "").strip(), request.GET.get("page"),
                                            request.GET.get("all") == "1"))
        except requests.RequestException as e:
            return JsonResponse({"error": f"Couldn’t read the cable type — {_hwdb_error_detail(e)}"})
    try:
        device = ctx["device"] = cabling.device_connections(api, inst, part_id)
    except requests.RequestException as e:
        messages.error(request, f"Couldn’t read {part_id} — {_hwdb_error_detail(e)}")
        return render(request, "explore/cables.html", ctx)
    if "print" in request.GET:
        pdf = _cable_labels_pdf(request, api, inst, device)
        if pdf is None:
            messages.error(request, "Nothing to print.")
        return pdf or redirect(page_url)
    ctx.update(_label_sheets())
    if can_write and device["rows"]:
        ctx.update(can_write=True, typed_bundle=typed_bundle,
                   role_gate=_type_role_gate(request, inst, api, device["part_type_id"], device["type_record"]))
        # the picture is the type's and the location the item's: the type's roles, as for its checklists and items
        ctx["can_edit_map"] = ctx["can_set_location"] = ctx["role_gate"] is None
        # scanning with a phone (Chao 2026-11-23): the checklists' route — the phone's scanner page sends each
        # code to this user's feed for this device, and the box that is listening on the page takes it
        scan_path = _rev(request, "explore:scan") + "?" + urlencode({"target": part_id, "for": "cables"})
        scan_url = settings.PUBLIC_ORIGIN + scan_path if settings.PUBLIC_ORIGIN else request.build_absolute_uri(scan_path)
        ctx["phone"] = {
            "url": scan_url, "qr": scanning.qr_svg(scan_url),
            "feed": _rev(request, "explore:scan_feed") + f"?target={part_id}", "ack": _rev(request, "explore:scan_ack"),
            "since": (PackScan.for_instance(inst).filter(username=request.user.get_username())   # stale scans stay out
                      .order_by("-id").values_list("id", flat=True).first()) or 0}
        if bundle_id:
            try:
                ctx["bundle"] = cabling.offer_bundle(api, inst, device, bundle_id)
            except requests.RequestException as e:
                messages.error(request, f"Couldn’t read the bundle / tray {bundle_id} — {_hwdb_error_detail(e)}")
        elif typed_bundle:
            messages.error(request, f"“{typed_bundle}” doesn’t look like a PID.")
    return render(request, "explore/cables.html", ctx)


def _cable_sidebar(request, leaves, counts, sel_type):
    """The Cable dashboard's sidebar: the Shipments sidebar's shape with the
    cable types alone — "All cable types" (the overview), then System ›
    Subsystem folders, a type leaf opening its cables (``?type=``). Leaf
    count = mirrored cables (none renders faint); a green count = the type
    has been synced."""
    base = _rev(request, "explore:cable_dashboard")

    def _node(label, title, **kw):
        return {"label": label, "title": title, "url": "", "count": 0, "current": False, "open": True, "dim": False,
                "children": [], "is_leaf": False, "empty": False, "synced": False, **kw}

    total = sum(counts.values())
    nodes = [_node("All cable types", "Every cable type, with how far its cabling is", url=base, count=total,
                   current=not sel_type, is_leaf=True, empty=total == 0)]
    systems, subs = {}, {}
    for leaf in leaves:
        sys_key, n = (leaf.project, leaf.system_id), counts.get(leaf.part_type_id, 0)
        if sys_key not in systems:
            systems[sys_key] = _node(leaf.system_name, f"{leaf.system_name} ({leaf.system_id})")
            nodes.append(systems[sys_key])
        if (sys_key, leaf.subsystem_id) not in subs:
            subs[(sys_key, leaf.subsystem_id)] = _node(
                leaf.subsystem_name, f"{leaf.subsystem_name} ({leaf.system_id}.{leaf.subsystem_id})")
            systems[sys_key]["children"].append(subs[(sys_key, leaf.subsystem_id)])
        subs[(sys_key, leaf.subsystem_id)]["children"].append(_node(
            leaf.name, f"{leaf.name} ({leaf.part_type_id})", url=f"{base}?{urlencode({'type': leaf.part_type_id})}",
            count=n, current=leaf.part_type_id == sel_type, is_leaf=True, empty=n == 0,
            synced=bool(leaf.tests_synced_at)))
        subs[(sys_key, leaf.subsystem_id)]["count"] += n
        systems[sys_key]["count"] += n
    return nodes


@login_not_required
@fnal_login_required
def explore_cable_dashboard_view(request):
    """#230 (Hajime 2026-11-23, cables first; the one-row-per-cable layout Chao
    picked): the cables of one cable type — chosen in a sidebar of the cable
    types alone, or in the overview the page starts with, one row per cable
    type with its cables' tally by state, the types grouped by subsystem and
    narrowed as one types into its filter box (Chao: start with something,
    as Shipments does) — grouped by bundle, each with
    its Component Status, how many of its END : connectors are connected and
    where; a cable opens to every END : connector as View lists them on the
    Cable connections page. Tabs by state (``?state=``), a search (``?q=``:
    PID, serial number, device or location) and a Component Status filter
    (``?status=``). Reads the mirror alone (``cabling.dashboard``); the two
    sync buttons run the type's own sync, which reads a cable's connections."""
    inst = instance_of(request)
    leaves = list(HierarchyNode.for_instance(inst).filter(level=HierarchyNode.LEVEL_TYPE, category="cable")
                  .order_by("project", "system_name", "subsystem_name", "name"))
    counts = dict(HwdbComponentEvent.for_instance(inst)
                  .filter(part_type_id__in=[leaf.part_type_id for leaf in leaves])
                  .values_list("part_type_id").annotate(n=Count("id")))
    sel = request.GET.get("type") or ""
    leaf = next((x for x in leaves if x.part_type_id == sel), None)
    ctx = {"active_nav": "cables", "sidebar_label": "Cable types", "leaf": leaf,
           "sidebar": _cable_sidebar(request, leaves, counts, sel)}
    if leaf:
        state = request.GET.get("state") or ""
        if state not in {k for k, _ in cabling.DASH_STATES}:
            state = ""
        q, status = (request.GET.get("q") or "").strip(), request.GET.get("status") or ""
        dash = cabling.dashboard(inst, leaf, state=state, q=q, status=status, page=request.GET.get("page"))

        def _qs(**kw):
            params = {"type": sel, "state": state, "q": q, "status": status, **kw}
            return "?" + urlencode({k: v for k, v in params.items() if v})

        ctx.update(dash=dash, state=state, q=q, status=status, type_url=navigation.leaf_path_for(inst, sel),
                   tabs=[{"label": label, "count": dash["counts"][k or "all"], "url": _qs(state=k), "on": k == state}
                         for k, label in cabling.DASH_STATES],
                   prev_url=_qs(page=dash["page"].previous_page_number()) if dash["page"].has_previous() else "",
                   next_url=_qs(page=dash["page"].next_page_number()) if dash["page"].has_next() else "")
    else:
        ctx.update(groups=cabling.overview(inst, leaves), n_types=len(leaves), n_cables=sum(counts.values()))
    return render(request, "explore/cable_dashboard.html", ctx)


@login_not_required
@fnal_login_required
def explore_cable_map_view(request, part_type_id):
    """#228: the Cabling Guide's editor (the name: #235) — a picture of an endpoint device's
    type with a marker on each position that takes a cable, prepared once
    for the type; every item's Cable connections page then shows it. The
    picture goes onto the type's HWDB images as a checklist's reference
    picture does (``checklist_asset``); a save posts a version of
    ``Cable_map_<type>.json`` (``cabling.write_map``). On a write instance,
    HWDB arbitrating by the type's roles as for its checklists — the banner
    says so beforehand. ``?item=<PID>`` is the device to go back to; without
    one Cancel and Save go back to the type's page."""
    inst = instance_of(request)
    if inst not in settings.HWDB_WRITE_INSTANCES:
        return HttpResponseForbidden("The cabling guide can only be edited on a write instance.")
    item = scanning.extract_pid((request.POST.get("item") or request.GET.get("item") or "").upper()) or ""
    page_url = _rev(request, "explore:cable_map", args=[part_type_id]) + (f"?{urlencode({'item': item})}" if item else "")
    back_url = (_rev(request, "explore:cable_connections", args=[item]) if item
                else navigation.leaf_path_for(inst, part_type_id) or _rev(request, "explore:home"))
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        link = reverse("hwdb:link")
        return redirect(f"{link}?{urlencode({'next': page_url, 'reason': 'expired'})}")
    except FnalUnavailable:
        messages.error(request, FNAL_UNAVAILABLE)
        return redirect(back_url)
    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)

    if request.method == "POST":
        try:
            cmap = cabling.normalize_map(json.loads(request.POST.get("map") or ""))
        except ValueError:
            cmap = {"image_id": "", "slots": []}
        if not cmap["image_id"]:
            messages.error(request, "Upload a picture first.")
            return redirect(page_url)
        try:
            body = cabling.write_map(api, part_type_id, cmap, activity.actor_of(request),
                                     timezone.localdate().isoformat())
            ok, detail = body.get("status") == "OK", body.get("data") or body
        except requests.RequestException as e:
            ok, detail = False, _hwdb_error_detail(e)
        if not ok:
            messages.error(request, f"HWDB refused the picture’s markers — {detail}")
            return redirect(page_url)
        activity.log(inst, ActivityEvent.KIND_CURATION,
                     f"Cabling guide of {part_type_id}: {len(cmap['slots'])} markers",
                     part_type_id=part_type_id, actor=activity.actor_of(request))
        messages.success(request, f"Saved {len(cmap['slots'])} marker{'s' if len(cmap['slots']) != 1 else ''} "
                                  f"as {cabling.map_name(part_type_id)}.")
        return redirect(back_url)

    try:
        record = api.get_component_type(part_type_id).get("data") or {}
        positions = cabling.cable_positions(api, inst, record.get("connectors") or {})
    except requests.RequestException as e:
        messages.error(request, f"Couldn’t read the type {part_type_id} — {_hwdb_error_detail(e)}")
        return redirect(back_url)
    leaf = HierarchyNode.for_instance(inst).filter(level=HierarchyNode.LEVEL_TYPE, part_type_id=part_type_id).first()
    # #237, opened from a cable type's drawing (?cable=<type>&end=<END>): the positions that END of its cables is
    # plugged into on this type, marked on the picture and in the list — the mirrored connections' word
    cable = HierarchyNode.for_instance(inst).filter(level=HierarchyNode.LEVEL_TYPE, category="cable",
                                                    part_type_id=request.GET.get("cable") or "").first()
    mark = {"end": request.GET.get("end") or "", "cable": cable.name, "positions": [
        p for e in cabling.end_types(inst, cable) if e["end"] == (request.GET.get("end") or "")
        for t in e["types"] if t["part_type_id"] == part_type_id for p in t["positions"]]} if cable else None
    return render(request, "explore/cable_map.html", {
        "active_nav": "hardware",
        "part_type_id": part_type_id,
        "mark": mark if mark and mark["positions"] else None,
        "type_name": (leaf.name if leaf else "") or (record.get("full_name") or "").split(".", 3)[-1] or part_type_id,
        "item": item, "back_url": back_url,
        "role_gate": _type_role_gate(request, inst, api, part_type_id, record),
        "editor": {"positions": positions, "mark": mark["positions"] if mark else [],
                   "map": cabling.read_map(api, part_type_id) or {"image_id": "", "slots": []},
                   "image": _rev(request, "explore:shipment_image", args=["IMGID000"]),
                   "upload": _rev(request, "explore:checklist_asset", args=[part_type_id])},
    })


@login_not_required
@fnal_login_required
def explore_type_summary_view(request):
    """Compact per-type summaries for the chart popup (#58): mirror-only, no
    live HWDB. ``?ids=`` takes comma-separated part type ids (the mapping may
    attach several flavors to one chart box); unknown ids come back with
    ``name: null`` so the popup can say "not in the mirror yet". Counts and
    status breakdowns only — no per-item listing (types can hold thousands;
    the Type View link is the place to browse items)."""
    inst = instance_of(request)
    ids = [i for i in (request.GET.get("ids") or "").split(",") if i]
    if not ids or len(ids) > 20 or not all(_PTID_RX.match(i) for i in ids):
        return JsonResponse({"error": "ids must be 1-20 part type ids"}, status=400)
    types = []
    for ptid in ids:
        leaf = HierarchyNode.for_instance(inst).filter(
            level=HierarchyNode.LEVEL_TYPE, part_type_id=ptid).first()
        if leaf is None:
            types.append({"part_type_id": ptid, "name": None})
            continue
        events = HwdbComponentEvent.for_instance(inst).filter(part_type_id=ptid)
        statuses: dict[str, int] = {}
        for s in events.values_list("status", flat=True):
            key = s or "(no status)"
            statuses[key] = statuses.get(key, 0) + 1
        types.append({
            "part_type_id": ptid,
            "name": leaf.name,
            "subsystem": f"{leaf.system_name} › {leaf.subsystem_name}",
            "n_components": leaf.n_components,
            "statuses": statuses,
            "url": navigation.leaf_path_for(inst, ptid),
        })
    return JsonResponse({"types": types})


def _location_label(loc) -> str:
    """A listing row's ``location`` → chart bucket. HWDB serializes it as a
    ``{id, name}`` ref; id 0 is the "In Transit" sentinel (#42)."""
    if isinstance(loc, dict):
        if loc.get("id") == 0:
            return "In Transit"
        return loc.get("name") or "(no location)"
    return str(loc) if loc else "(no location)"


@login_not_required
@fnal_login_required
@login_not_required
def explore_type_positions_view(request, part_type_id):
    """#133: a type's functional positions ``[{position, child_type_id}]``
    as JSON — the checklist editor lists them under an imagemap flagged
    ``link`` so slot names can be matched to them."""
    try:
        bearer = mint_for(request)
    except (FnalLinkRequired, FnalUnavailable):
        return JsonResponse({"positions": []}, status=401)
    api = FnalDbApiClient(settings.HWDB_PROFILES[instance_of(request)]["api"], bearer)
    try:
        connectors = _box_connectors(api, part_type_id)
    except Exception as e:
        logger.warning("positions for %s failed: %s", part_type_id, e)
        return JsonResponse({"positions": []})
    return JsonResponse({"positions": [{"position": p, "child_type_id": ", ".join(parts.accepted_types(c))}
                                       for p, c in sorted(connectors.items(), key=lambda kv: natural_key(kv[0]))]})


def explore_type_locations_view(request, part_type_id):
    """Live location distribution for one component type (#92, Hajime): a
    paged sweep of the type's component listing — whose rows carry
    ``location`` beyond the OpenAPI schema (2026-07-30 probe) — counted per
    location name. One list call per 500 items, no per-PID fan-out. The
    leaf page's Item-breakdown panel fetches this async so the page itself
    renders without waiting; works for every type, not just shipping.
    #169: the rows also refresh the mirror and count unmirrored items."""
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        return JsonResponse({"error": "fnal_link", "link": reverse("hwdb:link")},
                            status=409)
    except FnalUnavailable:
        return JsonResponse({"error": "unavailable"}, status=502)
    inst = instance_of(request)
    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)
    counts: dict[str, int] = {}
    total = 0
    live: dict[str, dict] = {}
    try:
        for row in events._list_rows(api, part_type_id):
            total += 1
            key = _location_label(row.get("location"))
            counts[key] = counts.get(key, 0) + 1
            if row.get("part_id"):
                live[row["part_id"]] = row
    except Exception:
        logger.exception("explore_type_locations_view(%s) crashed", part_type_id)
        return JsonResponse({"error": "fetch_failed"}, status=502)
    rows = [{"value": v, "n": n}
            for v, n in sorted(counts.items(), key=lambda kv: -kv[1])]
    # #169: the same sweep refreshes the mirror (status, flags, serial, parent,
    # creator) and counts the items HWDB has that the mirror doesn't — the
    # page redraws the Status chart and points at "Sync new" for those.
    refreshed = events.refresh_from_listing(inst, part_type_id, live)
    known = set(HwdbComponentEvent.for_instance(inst).filter(part_type_id=part_type_id)
                .values_list("part_id", flat=True))
    status_rows = next((b["rows"] for b in component_breakdowns(inst, part_type_id)
                        if b["field"] == "status"), [])
    return JsonResponse({"total": total, "rows": rows, "refreshed": refreshed,
                         "new_items": len(set(live) - known), "status_rows": status_rows})


# Shipments dashboard status tabs (#87). In Transit is HWDB location id 0;
# otherwise contents decide the bucket — see ShipmentItem.ship_status.
# Lifecycle order (Hajime 2026-11-05, #212); the default tab stays In transit.
_SHIP_TABS = [
    ("empty", "Empty box",
     "Nothing inside — pick one to start packing. Boxes with no location "
     "event yet show “—”."),
    ("packing", "In packing",
     "Holds at least one item — not fully unpacked, or being packed for the "
     "next shipment."),
    ("transit", "In transit",
     "Location is HWDB's “In Transit” — shipped, not yet arrived."),
    ("delivered", "Delivered",
     "Receiving checklist completed here since the box last shipped. Reset "
     "the box's checklists on its page to use it again."),
]


_SHIP_LABELS = {k: lbl for k, lbl, _c in _SHIP_TABS}


def _receiving_done(inst, part_ids=None) -> dict:
    """``{box pid: completed_at}`` of the receiving checklists finished here —
    what turns a box "delivered" (#212)."""
    qs = BoxChecklist.for_instance(inst).filter(workflow="receiving", completed_at__isnull=False)
    if part_ids is not None:
        qs = qs.filter(part_id__in=part_ids)
    return dict(qs.values_list("part_id", "completed_at"))


def _stamp_ship_status(inst, rows):
    """Give mirror rows the Shipments tab bucket + label (``ship_bucket``,
    ``ship_label``) so every table speaks the one vocabulary (#212)."""
    done = _receiving_done(inst, [r.part_id for r in rows])
    for r in rows:
        r.ship_bucket = r.ship_status_with(done.get(r.part_id))
        r.ship_label = _SHIP_LABELS[r.ship_bucket]
    return rows


def _shipping_sidebar(request, entries, sel_type):
    """The shipping-only sidebar (#87): the Explorer tree's node shape
    (_tree_node.html), pruned to the curated shipping types — System ›
    Subsystem folders with type leaves. A leaf click filters the boxes table
    (?type=); "All shipping boxes" clears the filter. Leaf count = mirrored
    boxes (0 renders faint); a green count = that type's shipments synced."""
    base = _rev(request, "explore:shipments")

    def _node(label, url, count, current, is_leaf, empty=False, synced=False,
              title="", open_=False):
        return {"label": label, "url": url, "count": count, "current": current,
                "open": open_, "dim": False, "children": [], "is_leaf": is_leaf,
                "empty": empty, "synced": synced, "title": title or label}

    total = sum(n for _leaf, n in entries)
    nodes = [_node("All shipping boxes", base, total, not sel_type, True,
                   empty=total == 0,
                   title="Every box across all shipping types")]
    systems, subs = {}, {}
    for leaf, n in entries:
        sys_node = systems.get(leaf.system_id)
        if sys_node is None:
            sys_node = systems[leaf.system_id] = _node(
                leaf.system_name, "", 0, False, False, open_=True,
                title=f"{leaf.system_name} ({leaf.system_id})")
            nodes.append(sys_node)
        sub_node = subs.get((leaf.system_id, leaf.subsystem_id))
        if sub_node is None:
            sub_node = subs[(leaf.system_id, leaf.subsystem_id)] = _node(
                leaf.subsystem_name, "", 0, False, False, open_=True,
                title=f"{leaf.subsystem_name} ({leaf.system_id}.{leaf.subsystem_id})")
            sys_node["children"].append(sub_node)
        sub_node["children"].append(_node(
            leaf.name, f"{base}?{urlencode({'type': leaf.part_type_id})}", n,
            leaf.part_type_id == sel_type, True, empty=n == 0,
            synced=bool(leaf.shipments_synced_at),
            title=f"{leaf.name} ({leaf.part_type_id})"))
        sub_node["count"] += n
        sys_node["count"] += n
    return nodes


def _shipping_ptids(inst):
    """Every curated shipping type: explicit ids + every mirrored type under a
    curated shipping subsystem (the "86.990" selectors)."""
    ptids = set(curation.shipping_types(inst))
    for sid, ssid in curation.shipping_subsystems(inst):
        # Selectors are project-D coordinates (#71) — see curation._ptid_coord.
        ptids.update(HierarchyNode.for_instance(inst).filter(
            level=HierarchyNode.LEVEL_TYPE, project="D",
            system_id=sid, subsystem_id=ssid,
        ).values_list("part_type_id", flat=True))
    return ptids


@login_not_required
@fnal_login_required
def shipments_view(request):
    """Top-level Shipments dashboard (Hajime's ask; redesigned in #87): every
    box across the curated shipping types, split into status tabs — In transit
    / In packing / Empty box — with a shipping-only sidebar (?type= filter),
    search (?q=, matches box PID / type name / type id), and a per-row refresh.
    Reads the mirror only — plus the local receiving-checklist runs, which
    decide "Delivered" (#212)."""
    inst = instance_of(request)
    ptids = _shipping_ptids(inst)
    received = _receiving_done(inst)

    # entries feeds the sidebar; sync_targets the sweep buttons.
    boxes, entries, sync_targets = [], [], []
    for ptid in sorted(ptids):
        leaf = HierarchyNode.for_instance(inst).filter(
            level=HierarchyNode.LEVEL_TYPE, part_type_id=ptid).first()
        if not leaf:  # curated but not yet refreshed into the mirror
            continue
        sync_targets.append({
            "ptid": ptid, "name": leaf.name,
            "url": _rev(request, "explore:shipment_sync", args=[ptid]),
        })
        path = navigation.leaf_path_for(inst, ptid)
        rows = list(ShipmentItem.for_instance(inst).filter(part_type_id=ptid))
        entries.append((leaf, len(rows)))
        for r in rows:
            done = received.get(r.part_id)
            boxes.append({"box": r, "type_name": leaf.name, "ptid": ptid,
                          "path": path, "status": r.ship_status_with(done),
                          "delivered": r.delivered_at(done)})

    sel_type = request.GET.get("type") or ""
    if sel_type and sel_type not in {leaf.part_type_id for leaf, _n in entries}:
        sel_type = ""
    q = (request.GET.get("q") or "").strip()
    tab = request.GET.get("tab") or ""

    def _match(b):
        needle = q.lower()
        return (needle in b["box"].part_id.lower()
                or needle in b["type_name"].lower()
                or needle in b["ptid"].lower())

    hits = [b for b in boxes if _match(b)] if q else boxes
    if q and len(hits) == 1:
        # A query that narrows to exactly ONE box shows that box: jump to its
        # status tab, and drop a type filter that would hide it.
        tab = hits[0]["status"]
        sel_type = ""
    filtered = [b for b in hits if not sel_type or b["ptid"] == sel_type]

    if tab not in {k for k, _l, _c in _SHIP_TABS}:
        tab = "transit"
    counts = {k: 0 for k, _l, _c in _SHIP_TABS}
    for b in filtered:
        counts[b["status"]] += 1

    rows = [b for b in filtered if b["status"] == tab]
    # Most-recently-arrived first (for transit boxes that's the transit event).
    rows.sort(key=lambda x: (
        -(x["box"].last_arrived.timestamp() if x["box"].last_arrived else 0),
        x["box"].part_id,
    ))
    page_obj = Paginator(rows, 50).get_page(request.GET.get("page"))

    def _qs(k, page=None):
        params = {"tab": k}
        if sel_type:
            params["type"] = sel_type
        if q:
            params["q"] = q
        if page is not None:
            params["page"] = page
        return "?" + urlencode(params)

    pane_ctx = {
        "tabs": [{"key": k, "label": lbl, "count": counts[k], "url": _qs(k),
                  "active": k == tab} for k, lbl, _c in _SHIP_TABS],
        "tab": tab,
        "tab_caption": next(c for k, _l, c in _SHIP_TABS if k == tab),
        "page_obj": page_obj,
        "prev_url": _qs(tab, page_obj.previous_page_number()) if page_obj.has_previous() else "",
        "next_url": _qs(tab, page_obj.next_page_number()) if page_obj.has_next() else "",
        "can_pack": inst in settings.HWDB_WRITE_INSTANCES,
        # "+ New box" on the Empty tab needs ONE type picked (#212): the type
        # page's New box pane, opened by its hash.
        "new_box_url": (navigation.leaf_path_for(inst, sel_type) + "#newbox-pane"
                        if sel_type and inst in settings.HWDB_WRITE_INSTANCES else ""),
    }
    # htmx tab/pager clicks swap just the boxes pane in place (no scroll-to-top).
    if getattr(request, "htmx", False) and request.htmx.target == "shipments-pane":
        return render(request, "explore/_shipments_table.html", pane_ctx)
    return render(request, "explore/shipments.html", {
        "active_nav": "shipments",
        "sidebar": _shipping_sidebar(request, entries, sel_type),
        "sidebar_label": "Shipping types",
        "n_types": len(entries),
        "sync_targets": sync_targets,
        "order_url": (_rev(request, "explore:shipment_order")
                      if inst in settings.HWDB_WRITE_INSTANCES and curation.shipping_order_type(inst) else ""),
        "sel_type": sel_type,
        "sel_leaf": next((leaf for leaf, _n in entries
                          if leaf.part_type_id == sel_type), None),
        "q": q,
        **pane_ctx,
    })


@login_not_required
@fnal_login_required
def explore_shipments_search_api_view(request):
    """Live results for the Shipments search box, mirroring the header find
    (#87 follow-up): matching shipping types and boxes from the mirror as
    JSON. A type row applies the ?type= filter; a box row applies ?q=<pid>
    (a single hit, so the page jumps to that box's status tab)."""
    inst = instance_of(request)
    q = (request.GET.get("q") or "").strip()
    if len(q) < 2:
        return JsonResponse({"types": [], "boxes": []})
    ptids = _shipping_ptids(inst)
    needle = q.lower()

    types = []
    for ptid in sorted(ptids):
        leaf = HierarchyNode.for_instance(inst).filter(
            level=HierarchyNode.LEVEL_TYPE, part_type_id=ptid).first()
        if not leaf or (needle not in leaf.name.lower()
                        and needle not in ptid.lower()):
            continue
        types.append({
            "name": leaf.name, "part_type_id": ptid,
            "n": ShipmentItem.for_instance(inst).filter(part_type_id=ptid).count(),
            "url": "?" + urlencode({"type": ptid}),
        })
        if len(types) >= 5:
            break

    labels = {k: lbl for k, lbl, _c in _SHIP_TABS}
    boxes = [{
        "part_id": b.part_id,
        "status": labels[b.ship_status],
        "location": b.location_label,
        "url": "?" + urlencode({"q": b.part_id}),
    } for b in (ShipmentItem.for_instance(inst)
                .filter(part_type_id__in=ptids, part_id__icontains=q)
                .order_by("part_id")[:8])]
    return JsonResponse({"types": types, "boxes": boxes})


@login_not_required
@fnal_login_required
@require_POST
def explore_shipment_refresh_view(request, part_id):
    """Re-mirror ONE box from HWDB — the per-row ⟳ on the Shipments page
    (#87). Same unit of work as the full sync's per-box fetch (2–3 calls),
    via shipments.refresh_box (#61), so users don't need "Re-sync all" to see
    one box move."""
    inst = instance_of(request)
    fallback = _rev(request, "explore:shipments")
    row = ShipmentItem.for_instance(inst).filter(part_id=part_id).first()
    if row is None:
        raise Http404("Unknown box")
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        link = reverse("hwdb:link")
        return redirect(f"{link}?{urlencode({'next': fallback, 'reason': 'expired'})}")
    except FnalUnavailable:
        messages.error(request, FNAL_UNAVAILABLE)
        return redirect(_safe_next(request, fallback))

    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)
    try:
        refresh_box(api, inst, row.part_type_id, part_id)
    except Exception as e:
        logger.warning("shipment refresh %s failed: %s", part_id, e)
        messages.error(request, f"Couldn't refresh {part_id} — {e}")
    else:
        new = ShipmentItem.for_instance(inst).filter(part_id=part_id).first()
        labels = {k: lbl for k, lbl, _c in _SHIP_TABS}
        if new:
            messages.success(
                request,
                f"{part_id} refreshed — {labels[new.ship_status]} · "
                f"{new.location_name or 'no location yet'}.")
            if (new.ship_status, new.location_name) != (row.ship_status,
                                                        row.location_name):
                activity.log(
                    inst, ActivityEvent.KIND_SYNC,
                    f"{part_id} moved — {labels[new.ship_status]} · "
                    f"{new.location_name or 'no location yet'}",
                    part_id=part_id, part_type_id=row.part_type_id,
                    actor=activity.actor_of(request))
        else:
            messages.success(request, f"{part_id} refreshed.")
    return redirect(_safe_next(request, fallback))


@login_not_required
@fnal_login_required
@require_POST
def explore_sync_view(request):
    """Stream a skeleton (hierarchy) refresh into ``HierarchyNode``.

    FNAL-gated; unlinked user is redirected to the link page with a ?next back
    to /explore/. Reads the tree of the URL's instance (#47).
    """
    inst = instance_of(request)
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        link = reverse("hwdb:link")
        return redirect(f"{link}?{urlencode({'next': _rev(request, 'explore:home'), 'reason': 'expired'})}")
    except FnalUnavailable:
        return render(request, "hwdb/error.html", {"error_message": FNAL_UNAVAILABLE})

    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)

    def _iter():
        try:
            yield from sync_hierarchy(api, inst)
        except Exception as e:
            logger.exception("explore_sync_view crashed")
            yield f"hierarchy sync: CRASH · {e}\n"

    return StreamingHttpResponse(_iter(), content_type="text/plain; charset=utf-8")


@login_not_required
@fnal_login_required
@require_POST
def explore_system_sync_view(request, system_id):
    """Stream a one-system structure walk (the overflow section's lazy sync,
    #49). FNAL-gated; reads the URL's instance. Fired automatically on first
    visit to an unwalked uncurated system, and by the retry button after a
    failed walk. ``?project=`` scopes the walk — system ids are per-project
    (#71); absent means project D."""
    inst = instance_of(request)
    project = request.GET.get("project") or "D"
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        link = reverse("hwdb:link")
        return redirect(f"{link}?{urlencode({'next': _rev(request, 'explore:home'), 'reason': 'expired'})}")
    except FnalUnavailable:
        return render(request, "hwdb/error.html", {"error_message": FNAL_UNAVAILABLE})

    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)

    def _iter():
        try:
            yield from sync_system(api, inst, system_id, project=project)
        except Exception as e:
            logger.exception("explore_system_sync_view(%s) crashed", system_id)
            yield f"walk system: CRASH · {e}\n"

    return StreamingHttpResponse(_iter(), content_type="text/plain; charset=utf-8")


@login_not_required
@fnal_login_required
@require_POST
def explore_node_sync_view(request, part_type_id):
    """Stream a test-event sync for one component type (issue #30).

    Lazy per-type sync behind the explorer's plot panel. FNAL-gated; reads the
    URL's instance (#47). The browser fires this automatically on first visit
    to an unsynced leaf, and on the manual sync-mode buttons. With
    ``bundles`` posted (the Cable dashboard, #238) the cable types its
    cables' bundles also take are synced after it, in the same mode.
    """
    inst = instance_of(request)
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        link = reverse("hwdb:link")
        nxt = f"{_rev(request, 'explore:home')}?node={part_type_id}"
        return redirect(f"{link}?{urlencode({'next': nxt, 'reason': 'expired'})}")
    except FnalUnavailable:
        return render(request, "hwdb/error.html", {"error_message": FNAL_UNAVAILABLE})

    base_url = settings.HWDB_PROFILES[inst]["api"]
    mode = request.POST.get("mode", "incremental")
    if mode not in ("incremental", "components", "full"):
        mode = "incremental"

    def _iter():
        try:
            yield from sync_test_events(base_url, bearer, part_type_id,
                                        instance=inst, mode=mode)
            if request.POST.get("bundles"):      # #238, the Cable dashboard: the bundles' other cable types too
                kin, unread = cabling.bundle_cable_types(FnalDbApiClient(base_url, bearer), inst, part_type_id)
                for t in unread:
                    yield f"sync tests: bundle type {t} could not be read — its other cable types are left\n"
                if kin:
                    yield "sync tests: the bundles take %d other cable type(s) — %s\n" % (len(kin), ", ".join(
                        f"{n.part_type_id} {n.name} ({n.n_components or 0} in HWDB)" for n in kin))
                for n in kin:
                    yield from sync_test_events(base_url, bearer, n.part_type_id, instance=inst, mode=mode)
        except Exception as e:
            logger.exception("explore_node_sync_view(%s) crashed", part_type_id)
            yield f"test sync: CRASH · {e}\n"

    return StreamingHttpResponse(_iter(), content_type="text/plain; charset=utf-8")


@login_not_required
@fnal_login_required
def explore_plots_view(request):
    """The Plots tab (#144): every component type on this instance that has
    items, grouped by system › subsystem, each linking to its Plot page.
    Mirror-only; the client filters the list as you type."""
    inst = instance_of(request)
    leaves = (HierarchyNode.for_instance(inst)
              .filter(level=HierarchyNode.LEVEL_TYPE, n_components__gt=0)
              .order_by("system_name", "subsystem_name", "name"))
    groups = [
        {"system": sys_name, "subsystem": sub_name, "types": list(rows)}
        for (sys_name, sub_name), rows in itertools.groupby(
            leaves, key=lambda n: (n.system_name, n.subsystem_name))
    ]
    return render(request, "explore/plots.html", {
        "active_nav": "plots",
        "sidebar": navigation.sidebar_tree(inst, {}),
        "sidebar_label": "Plot a type",
        "groups": groups,
        "n_types": len(leaves),
    })


@login_not_required
@fnal_login_required
@xframe_options_sameorigin   # #160: a checklist's plot field embeds this page
def explore_plot_view(request, part_type_id):
    """Type-wide Plot view (#144): distributions over Item Specifications
    keys for every item of a type. Mirror-only render; the data arrives
    via ``explore_plot_data_view`` when the browser asks for it."""
    inst = instance_of(request)
    leaf = HierarchyNode.for_instance(inst).filter(
        level=HierarchyNode.LEVEL_TYPE, part_type_id=part_type_id).first()
    if leaf is None:
        raise Http404("unknown component type")
    n_items = (HwdbComponentEvent.for_instance(inst)
               .filter(part_type_id=part_type_id).count()) or leaf.n_components
    return render(request, "explore/plot.html", {
        "leaf": leaf,
        "n_items": n_items,
        "type_url": navigation.leaf_path_for(inst, part_type_id) or _rev(request, "explore:home"),
        "data_url": _rev(request, "explore:plot_data", args=[part_type_id]),
        "sources_url": _rev(request, "explore:plot_sources", args=[part_type_id]),
        "tests_sync_url": _rev(request, "explore:plot_test_data_sync", args=[part_type_id]),
        # per-test-type endpoints; the page substitutes the id
        "tests_base_url": _rev(request, "explore:plot_test_keys", args=[part_type_id, 0]).rsplit("/0/", 1)[0],
        "hwdb_instance": inst,
        # #160: inside a checklist's plot field — chart + status line only
        "embed": request.GET.get("embed") == "1",
    })


@login_not_required
@fnal_login_required
def explore_plot_sources_view(request, part_type_id):
    """Test types with mirrored test_data for this type (#143) — the Plot
    page's Source menu. Mirror-only."""
    inst = instance_of(request)
    return JsonResponse({"tests": plotting.test_sources(inst, part_type_id)})


@login_not_required
@fnal_login_required
def explore_plot_test_keys_view(request, part_type_id, test_type_id):
    inst = instance_of(request)
    return JsonResponse(plotting.test_keys(inst, part_type_id, test_type_id))


@login_not_required
@fnal_login_required
def explore_plot_test_items_view(request, part_type_id, test_type_id):
    inst = instance_of(request)
    return JsonResponse({"items": plotting.test_items(inst, part_type_id, test_type_id)})


@login_not_required
@fnal_login_required
def explore_plot_test_values_view(request, part_type_id, test_type_id):
    """``?key=<JSON list of path segments>[&pid=<regex>][&idx=<JSON list>]``
    → ``{"values": {pid: [...]}}``; ``idx`` pins one index per list level
    of an array key (null = all, #154); 413 past ``plotting.MAX_VALUES``."""
    inst = instance_of(request)
    try:
        path = json.loads(request.GET.get("key") or "")
        if not isinstance(path, list) or not path:
            raise ValueError
    except (ValueError, TypeError):
        return JsonResponse({"error": "key must be a non-empty JSON list"}, status=400)
    idx = None
    if request.GET.get("idx"):
        try:
            idx = json.loads(request.GET["idx"])
            if not isinstance(idx, list) or not all(i is None or (isinstance(i, int) and i >= 0) for i in idx):
                raise ValueError
        except (ValueError, TypeError):
            return JsonResponse({"error": "idx must be a JSON list of non-negative ints or nulls"}, status=400)
    try:
        values = plotting.test_values(inst, part_type_id, test_type_id, [str(x) for x in path],
                                      pid_re=request.GET.get("pid") or None, idx=idx)
    except plotting.TooManyValues as e:
        return JsonResponse({"error": str(e), "n": e.n}, status=413)
    return JsonResponse({"values": values})


@login_not_required
@fnal_login_required
@require_POST
def explore_plot_test_data_sync_view(request, part_type_id):
    """Stream the user-triggered test_data sweep (#143): the latest record
    per (item, test type), one detailed HWDB call each. FNAL-gated like the
    type sync; ``mode`` = incremental (default) | full."""
    inst = instance_of(request)
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        link = reverse("hwdb:link")
        nxt = _rev(request, "explore:plot", args=[part_type_id])
        return redirect(f"{link}?{urlencode({'next': nxt, 'reason': 'expired'})}")
    except FnalUnavailable:
        return JsonResponse({"error": FNAL_UNAVAILABLE}, status=503)
    mode = request.POST.get("mode", "incremental")
    if mode not in ("incremental", "full"):
        mode = "incremental"

    def _iter():
        try:
            yield from events.sync_test_data(settings.HWDB_PROFILES[inst]["api"], bearer,
                                             part_type_id, instance=inst, mode=mode)
        except Exception as e:
            logger.exception("explore_plot_test_data_sync_view(%s) crashed", part_type_id)
            yield f"test data: CRASH · {e}\n"

    return StreamingHttpResponse(_iter(), content_type="text/plain; charset=utf-8")


@login_not_required
@fnal_login_required
@require_POST
def explore_plot_data_view(request, part_type_id):
    """Stream the type's Item Specifications as NDJSON (#144) — one live
    paginated sweep (``plotting.stream_specs``), FNAL-gated like the syncs.
    POST so the browser's CSRF-protected ``stream`` helper pattern applies
    and the sweep is never triggered by a prefetch."""
    inst = instance_of(request)
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        link = reverse("hwdb:link")
        nxt = _rev(request, "explore:plot", args=[part_type_id])
        return redirect(f"{link}?{urlencode({'next': nxt, 'reason': 'expired'})}")
    except FnalUnavailable:
        return JsonResponse({"error": FNAL_UNAVAILABLE}, status=503)
    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)
    return StreamingHttpResponse(plotting.stream_specs(api, part_type_id),
                                 content_type="application/x-ndjson")


@login_not_required
@fnal_login_required
@require_POST
def explore_shipment_sync_view(request, part_type_id):
    """Stream a shipment (latest-location) sync for one shipping type (#43).

    Mirrors the latest location of each box into ``ShipmentItem``. FNAL-gated;
    reads the URL's instance (#47). Fired automatically on first visit to an
    unsynced shipping leaf, and by the manual "Sync shipments" button.
    """
    inst = instance_of(request)
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        link = reverse("hwdb:link")
        nxt = f"{_rev(request, 'explore:home')}?node={part_type_id}"
        return redirect(f"{link}?{urlencode({'next': nxt, 'reason': 'expired'})}")
    except FnalUnavailable:
        return render(request, "hwdb/error.html", {"error_message": FNAL_UNAVAILABLE})

    base_url = settings.HWDB_PROFILES[inst]["api"]
    mode = request.POST.get("mode", "full")
    if mode not in ("full", "incremental"):
        mode = "full"

    def _iter():
        try:
            yield from sync_shipments(base_url, bearer, part_type_id, inst, mode=mode)
        except Exception as e:
            logger.exception("explore_shipment_sync_view(%s) crashed", part_type_id)
            yield f"shipment sync: CRASH · {e}\n"

    return StreamingHttpResponse(_iter(), content_type="text/plain; charset=utf-8")


@login_not_required
@fnal_login_required
@xframe_options_sameorigin
def explore_shipment_image_view(request, image_id):
    """Proxy one box attachment — shipping label, bill of lading, proforma
    invoice — straight from HWDB (ADR-0013).

    The bytes are bearer-gated, so we mint and stream them through rather than
    handing the browser a direct FNAL link. ``?name=`` sets the download
    filename (sanitised). ``?thumb=1`` (#121) turns a PDF into a PNG of its
    first page and (#130) shrinks a wide PNG/JPEG/GIF — checklist reference
    and photo thumbnails — passing anything else through unchanged; results
    are cached (HWDB images never change).
    """
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        return JsonResponse(
            {"error": "fnal_link", "link": reverse("hwdb:link")}, status=409
        )
    except FnalUnavailable:
        return JsonResponse({"error": "unavailable"}, status=502)

    thumb = bool(request.GET.get("thumb"))
    if thumb:
        hit = cache.get(f"pdfthumb:{image_id}")
        if hit:
            return HttpResponse(hit[0], content_type=hit[1])
    api = FnalDbApiClient(settings.HWDB_PROFILES[instance_of(request)]["api"], bearer)
    try:
        upstream = api.get_image_response(image_id)
    except Exception:
        logger.exception("explore_shipment_image_view(%s) crashed", image_id)
        return JsonResponse({"error": "fetch_failed"}, status=502)

    chunks = upstream.iter_content(chunk_size=65536)
    if thumb:
        first = next(chunks, b"")
        kind = _image_kind(first)
        if kind:
            out = _thumbnail(first + b"".join(chunks), kind)
            if out:
                cache.set(f"pdfthumb:{image_id}", out, None)
                return HttpResponse(out[0], content_type=out[1])
        chunks = itertools.chain([first], chunks)
    raw = request.GET.get("name") or f"hwdb-{image_id}"
    safe = "".join(c for c in raw if c.isalnum() or c in " ._-").strip() or f"hwdb-{image_id}"
    # ?inline=1 → view in the browser (thumbnail click); default → download.
    disposition = "inline" if request.GET.get("inline") else "attachment"
    resp = StreamingHttpResponse(
        chunks,
        content_type=upstream.headers.get("Content-Type", "application/octet-stream"),
    )
    resp["Content-Disposition"] = f'{disposition}; filename="{safe}"'
    return resp


_MAGIC = ((b"%PDF", "pdf"), (b"\x89PNG", "png"), (b"\xff\xd8", "jpg"), (b"GIF8", "gif"))


def _image_kind(head: bytes) -> str | None:
    return next((k for m, k in _MAGIC if head.startswith(m)), None)


def _thumbnail(data: bytes, kind: str, width: int = 800) -> tuple[bytes, str] | None:
    """``(bytes, content_type)`` of a thumbnail at most ``width`` px wide:
    page 1 of a PDF as PNG (#121), a raster shrunk in its own format (#130;
    a GIF comes back as PNG). None when the file is already narrow enough or
    won't render — the caller then streams the original (the <img> errors
    on a PDF and the form swaps in its "view drawing" button, #107)."""
    try:
        import fitz  # PyMuPDF — optional at runtime (requirements.txt lists it)
        page = fitz.open(stream=data, filetype=kind).load_page(0)
        if kind != "pdf" and page.rect.width <= width:
            return None
        zoom = width / max(page.rect.width, 1)
        pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
        if kind == "jpg":
            return pix.tobytes("jpeg"), "image/jpeg"
        return pix.tobytes("png"), "image/png"
    except Exception:
        logger.warning("thumbnail render failed (%s)", kind, exc_info=True)
        return None


@login_not_required
@fnal_login_required
def explore_test_data_view(request, part_id, test_type_id):
    """Render one test's ``test_data`` payload as pretty JSON, inline as text
    (opened in a new tab) — ADR-0014.

    The structured field the Python dashboard's test-data export serializes;
    here, per part + test type, the latest record's ``test_data`` straight from
    HWDB. FNAL-gated.
    """
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        return JsonResponse({"error": "fnal_link", "link": reverse("hwdb:link")}, status=409)
    except FnalUnavailable:
        return JsonResponse({"error": "unavailable"}, status=502)

    api = FnalDbApiClient(settings.HWDB_PROFILES[instance_of(request)]["api"], bearer)
    try:
        data = api.get_tests(part_id, test_type_id=test_type_id).get("data")
    except Exception:
        logger.exception("explore_test_data_view(%s,%s) crashed", part_id, test_type_id)
        return JsonResponse({"error": "fetch_failed"}, status=502)

    rec = (max(data, key=lambda r: r.get("created") or "")
           if isinstance(data, list) and data else data if isinstance(data, dict) else None)
    test_data = (rec or {}).get("test_data")
    body = json.dumps(test_data if test_data is not None else {}, indent=2)
    return HttpResponse(body, content_type="text/plain; charset=utf-8")


def _positions_at(request, inst, part_ids) -> dict:
    """#256: ``{part id: {"name", "url", "map"}}`` for those of ``part_ids`` at a Detector Position by the who-is-where
    table's word — no HWDB call. ``url`` opens the Detector Positions page at the position; ``map`` the 3D map, for a
    family the map draws ("" otherwise)."""
    out, cats = {}, {}
    for pid, (detector, name) in positions.where(inst, part_ids).items():
        if detector not in cats:
            cats[detector] = positions.cached(inst, detector)
        key, _, err = positions.parse(cats[detector], name) if cats[detector] else ("", {}, "no catalogue")
        q = "?" + urlencode({"pos": name})
        out[pid] = {"name": name, "url": _rev(request, "explore:installation_positions", args=[detector]) + q,
                    "map": _rev(request, "explore:installation_map", args=[detector]) + q
                           if not err and key in installation.MAP_FAMILIES else ""}
    return out


def _position_route(request, inst, detail, parent) -> dict | None:
    """#256: the way from an item to a Detector Position, for its page to draw — Chao 2026-12-22: "the daught items'
    detector position follow their parent". ``lines``, each walking outwards from the item: ``chain`` the items passed
    (nearest first), ``at`` the position reached (``_positions_at``), ``up`` the address that says what is above the
    last of the chain — asked for by the page after it is up, where the table has no position for it. Nothing is read
    here.

    An item without a position of its own has one line, from its ``parent`` (``{"part_id", "type_name"}``); none when
    it has a position, no parent, or the parent is a shipping box, which is no place in the detector. A cable has a
    line per connection, for its Cable ends drawing: ``end`` its END : connector, ``position`` the device's position
    it is at, the chain starting at the device there, ``typed`` the device's typed Device location (#229) — shown
    for a device no position is found for."""
    if detail["is_cable"]:
        ends = [(c["slot"] or "", c["m"]) for c in detail["connections"] if c["m"] and c["m"].get("part_id")]
    elif (detail["detector_position"] or not parent
          or curation.is_shipping_type(inst, parent["part_id"].rsplit("-", 1)[0])):
        return None
    else:
        ends = [("", parent)]
    if not ends:
        return None
    at = _positions_at(request, inst, [m["part_id"] for _, m in ends])
    return {"cable": detail["is_cable"], "lines": [
        {"end": end, "position": m.get("functional_position") or "",
         "at": at.get(m["part_id"]), "typed": m.get("device_location") or "",
         "chain": [{"part_id": m["part_id"], "type_name": m.get("type_name") or "",
                    "url": _rev(request, "explore:part", args=[m["part_id"]])}],
         "up": "" if m["part_id"] in at else _rev(request, "explore:ancestors", args=[m["part_id"]])}
        for end, m in ends]}


@login_not_required
@fnal_login_required
def explore_part_view(request, part_id):
    """Generic per-part detail page (ADR-0014): item facts, a latest-per-type
    test summary, subcomponents, specifications, attachments (with download)
    and a location timeline — live from HWDB. A shipping box additionally shows
    its shipment lifecycle. FNAL-gated; an unlinked user is bounced to link with
    a ?next back here.
    """
    inst = instance_of(request)
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        link = reverse("hwdb:link")
        return redirect(f"{link}?{urlencode({'next': request.get_full_path(), 'reason': 'expired'})}")
    except FnalUnavailable:
        return render(request, "explore/part_detail.html",
                      {"part_id": part_id, "unavailable": True,
                       "sidebar": navigation.sidebar_tree(inst, {})})

    ptid = part_id.rsplit("-", 1)[0]
    is_shipping = curation.is_shipping_type(inst, ptid)
    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)
    try:
        detail = part_detail(api, part_id, is_shipping)
    except Exception as e:
        logger.exception("explore_part_view(%s) crashed", part_id)
        return render(request, "explore/part_detail.html",
                      {"part_id": part_id, "unavailable": True,
                       "error_detail": f"{type(e).__name__}: {e}" if settings.DEBUG else None,
                       "sidebar": navigation.sidebar_tree(inst, {})})

    leaf = HierarchyNode.for_instance(inst).filter(
        level=HierarchyNode.LEVEL_TYPE, part_type_id=ptid).first()
    # Open + highlight this part's component type in the sidebar tree.
    side_ctx = navigation.leaf_sidebar_ctx(inst, leaf) if leaf else {}
    box = (ShipmentItem.for_instance(inst).filter(part_id=part_id).first()
           if is_shipping else None)
    # Mirror fallback for containment (issue #63): used only when the live
    # /container call yields nothing (detail.container is preferred).
    mirror_parent = (HwdbComponentEvent.for_instance(inst)
                     .filter(part_id=part_id).exclude(parent_part_id="")
                     .values_list("parent_part_id", flat=True).first())
    # #104: any FNAL-linked user on a write instance may edit the item's
    # standard HWDB fields; the form (and its type-manufacturers fetch) only
    # renders in ?edit=1 mode so the default render costs nothing extra.
    can_edit_item = inst in settings.HWDB_WRITE_INSTANCES
    editing = can_edit_item and request.GET.get("edit") == "1"
    # #243: the Detector Positions page of the detector whose catalogue takes this item's type. The row is read-only
    # (Chao 2026-12-22: "the item page should be read only for the detector position" — a few parent items get one at
    # installation, nothing is set by hand here). An item of another type has the row only when it is at a position any
    # item may take (#245).
    detector = positions.detector_of(inst, ptid) or (positions.detector_of(inst, ptid, generic=True) if detail.get("detector_position") else "")
    positions_url = _rev(request, "explore:installation_positions", args=[detector]) if detector else ""
    # single-item twins of the sheet uploader (Chao 2026-09-25): ?test=1 posts one
    # test record from a JSON file or pasted JSON, ?attach=1 attaches files
    adding_test = can_edit_item and request.GET.get("test") == "1"
    attaching = can_edit_item and request.GET.get("attach") == "1"
    item_edit = None
    if editing:
        item_edit = checklistforms.item_card(
            {"item_fields": [f for f in checklistforms.ITEM_FIELDS
                             if f not in ("location", "test_comments")]},
            detail["raw"], _checklist_item_opts(api, ptid, {"item_fields": ["manufacturer"]}))
    # First write feature (issue #61): boxes on a write-enabled instance get
    # the Update-location form; its dropdown needs the institution list.
    # This flag also gates the box-only panes (packing, checklists) — so
    # #104's edit-mode location form for non-shipping items has its own.
    can_update_location = is_shipping and inst in settings.HWDB_WRITE_INSTANCES
    show_location_form = can_update_location or editing
    # The type's ES config (consortium, description) for the Executive-summary
    # card. Any type carrying one is "marked" for an ES — the interim mark
    # until the hierarchy-chart one exists. The images listing is fetched
    # once and shared with the consortium-checklist card (#95).
    type_img_rows = None
    if inst in settings.HWDB_WRITE_INSTANCES:
        try:
            type_img_rows = api.get_component_type_images(ptid).get("data") or []
        except Exception as e:
            logger.warning("type images listing for %s failed: %s", ptid, e)
    es_cfg, es_cfg_msg = (execsummary.load_config(api, ptid, rows=type_img_rows)
                          if inst in settings.HWDB_WRITE_INSTANCES else (None, ""))
    part_checklists = (checklistforms.active(api, ptid, rows=type_img_rows)
                       if type_img_rows is not None else [])
    # Status chip per checklist (#97 review): filled = the item has a record
    # of the schema's test type (the summary above already fetched them);
    # draft = THIS user has one saved. Costs one small schema download per
    # checklist, only on types that carry any.
    if part_checklists:
        latest_by_type = {t["test_type"]: (t.get("created") or "")
                          for t in detail["tests"]}
        my_drafts = set(ChecklistDraft.for_instance(inst).filter(
            part_id=part_id, username=activity.actor_of(request)
        ).values_list("name", flat=True))
        my_bookmarks = set(ChecklistBookmark.for_instance(inst).filter(
            part_type_id=ptid, username=activity.actor_of(request)
        ).values_list("name", flat=True))
        for c in part_checklists:
            ttn = ""
            try:
                cfg = json.loads(api.get_image_response(c["image_id"]).content)
                if isinstance(cfg, dict):
                    ttn = str(cfg.get("test_type_name") or "").strip()
            except Exception:
                pass
            c["filled"] = bool(ttn) and ttn in latest_by_type
            c["filled_on"] = latest_by_type.get(ttn, "")[:10] if c["filled"] else ""
            c["draft"] = c["name"] in my_drafts
            c["bookmarked"] = c["name"] in my_bookmarks
    # The ES card shows for EVERY item on a write instance (2026-07-30):
    # configless types run the ES page in DEFAULT mode, so any item can
    # carry a summary.
    can_es = inst in settings.HWDB_WRITE_INSTANCES
    exec_summaries = sorted(
        (a for a in detail["attachments"]
         if (a["image_name"] or "").lower().startswith(
             f"executivesummary_{part_id.lower()}_")),
        key=lambda a: a["image_name"] or "", reverse=True)
    for a in exec_summaries:
        a["label"] = _summary_label(a["image_name"])
    packing = (_packing_context(api, inst, ptid, detail["manifest"])
               if can_update_location else None)
    order_rows = _order_rows(inst, part_id)
    # #136: any other item whose type defines positions links sub-components
    # on the same page — the Assembly card offers it (no second card).
    link_items_url, connectors = None, {}
    # a cable is linked from the item it connects to, never from its own page (#224)
    if not is_shipping and not detail["is_cable"] and inst in settings.HWDB_WRITE_INSTANCES:
        try:
            connectors = _box_connectors(api, ptid)
            if connectors:
                link_items_url = _rev(request, "explore:box_pack", args=[part_id])
        except Exception as e:
            logger.warning("connectors for %s failed: %s", ptid, e)
    # #226: the Cable connections page, for an item a cable plugs into — it
    # holds a cable end, or (where the positions were read anyway) one of them
    # accepts a cable type by the mirror's word. No read of its own.
    cables_url = None
    if not detail["is_cable"] and (
            any(m["connection"] and not m["peer"] for m in detail["manifest"])
            or (connectors and cabling.takes_cables(inst, connectors))):
        cables_url = _rev(request, "explore:cable_connections", args=[part_id])

    # Every shipping sheet on the box (each checklist run appends one, both
    # naming eras) — the Pre-shipping card lists them in a newest-first
    # selector instead of a single chip (#77).
    def _is_sheet(name):
        n = (name or "").lower()
        return n.startswith("shippingsheet_") or n.endswith("-shipping-label.pdf")
    shipping_sheets = sorted(
        (a for a in detail["attachments"] if _is_sheet(a["image_name"])),
        key=lambda a: a.get("created") or "", reverse=True) if is_shipping else []
    for a in shipping_sheets:
        # Short label like the ES pane: the filename's embedded timestamp,
        # or the upload time for legacy names (which carry no timestamp).
        lbl = _summary_label(a["image_name"])
        if lbl == (a["image_name"] or ""):
            lbl = (a.get("created") or "").replace("T", " ")[:16] or a["image_name"]
        a["label"] = lbl
    sheet_ids = {a["image_id"] for a in shipping_sheets}
    if shipping_sheets:
        for sec in detail["sections"]:
            sec["attachments"] = [x for x in sec["attachments"]
                                  if x["image_id"] not in sheet_ids]

    # Catch-all attachments minus the ones shown elsewhere: spec-section
    # chips, the shipping-sheet selector, and the Executive-summary card
    # (only when that card actually renders — same condition as the template).
    shown = {a["image_id"] for sec in detail["sections"] for a in sec["attachments"]}
    shown |= sheet_ids
    if can_es:
        shown |= {a["image_id"] for a in exec_summaries}
    other_attachments = [a for a in detail["attachments"] if a["image_id"] not in shown]

    # Ship/receive checklist runs on this box (issue #65), by workflow.
    box_checklists = ({c.workflow: c for c in
                       BoxChecklist.for_instance(inst).filter(part_id=part_id)}
                      if can_update_location else {})
    ship_bucket = ship_label = ""
    if is_shipping:
        # The status pill speaks the Shipments tabs' vocabulary (#212), from
        # the live timeline + contents and the receiving run on this box.
        tl = detail["timeline"]
        shipped, _received = shipped_received(
            [{"arrived": e["arrived"], "location": {"id": e["location_id"]}} for e in tl])
        probe = ShipmentItem(location_id=tl[0]["location_id"] if tl else None,
                             # a shipping order's contents are its typed rows (#252)
                             n_contents=len(detail["manifest"] if order_rows is None else order_rows),
                             shipped_date=shipped)
        rc = box_checklists.get("receiving")
        ship_bucket = probe.ship_status_with(rc.completed_at if rc else None)
        ship_label = _SHIP_LABELS[ship_bucket]

    return render(request, "explore/part_detail.html", {
        # A box belongs to the Shipments tab; everything else to Hardware.
        "active_nav": "shipments" if is_shipping else "hardware",
        "sidebar": navigation.sidebar_tree(inst, side_ctx),
        "part_id": part_id,
        "ptid": ptid,
        "watching": watches.is_watched(
            inst, activity.actor_of(request),
            part_id=part_id, part_type_id=ptid),
        "detail": detail,
        "positions_url": positions_url,
        "route": _position_route(request, inst, detail, detail["container"]
                                 or ({"part_id": mirror_parent} if mirror_parent else None)),   # #256
        "label_url": positions_url, **_label_sheets(),   # #250: the position's label
        "is_shipping": is_shipping,
        "other_attachments": other_attachments,
        "leaf": leaf,
        "leaf_path": navigation.leaf_path_for(inst, ptid) if leaf else None,
        "box": box,
        "mirror_parent": mirror_parent,
        # #223: a generic item holding a cable by its plain PID stands for the
        # cable's bundle or tray — unless it is a shipping box
        "cable_bundle": bool(detail["is_cable"] and detail["container"]
                             and not curation.is_shipping_type(
                                 inst, detail["container"]["part_id"].rsplit("-", 1)[0])),
        "hwdb_ui_base": settings.HWDB_PROFILES[inst]["ui"],
        "can_update_location": can_update_location,
        "show_location_form": show_location_form,
        "can_edit_item": can_edit_item,
        "editing": editing,
        "item_edit": item_edit,
        "adding_test": adding_test,
        "attaching": attaching,
        "test_names": [t["test_type"] for t in detail["tests"]],
        # the type's roles gate the save (Chao 2026-09-23: no warning on ?edit=1) — read only in edit mode
        "role_gate": _type_role_gate(request, inst, api, ptid) if editing or adding_test or attaching else None,
        "institutions": _institution_options(api) if show_location_form else [],
        "inst_pick": _inst_pick(insts, "location_id", req=True,
                                sel=_default_institution(request, api, inst, insts))
                     if show_location_form and (insts := _institution_options(api)) else None,
        "arrived_default": timezone.localtime().strftime("%Y-%m-%dT%H:%M"),
        # Packing card (issue #63): the box's slot schema + occupants; the
        # item picker is its own page. None when writes are off or the
        # connectors fetch fails (the card just doesn't render).
        "packing": packing,
        # a shipping order's typed contents (#252) stand where a box's linked
        # items do; edited on its packing page until its pre-shipping run is done
        "order_rows": order_rows,
        "order_pack_url": (_rev(request, "explore:box_pack", args=[part_id])
                           if order_rows is not None and inst in settings.HWDB_WRITE_INSTANCES
                           and not getattr(box_checklists.get("preshipping"), "completed_at", None) else ""),
        "link_items_url": link_items_url,
        "cables_url": cables_url,
        "shipping_sheets": shipping_sheets,
        # Executive summaries already on this item (issue #53): attachments
        # matching the Dashboard's gate convention, newest first (the gate
        # filename embeds the timestamp, so name order is chronological).
        "exec_summaries": exec_summaries,
        "es_cfg": es_cfg,
        "es_cfg_msg": es_cfg_msg,
        "can_es": can_es,
        # #102: architects may delete a row from the DATA card (non-shipping
        # items on write instances — HWDB itself offers no key deletion)
        "can_delete_spec": can_es and not is_shipping and _is_architect(request, inst, api),
        # Consortium checklists defined on this type (#95), by name.
        "part_checklists": part_checklists,
        "checklists": box_checklists,
        "ship_bucket": ship_bucket,
        "ship_label": ship_label,
    })


def _summary_label(name: str) -> str:
    """Short label for a summary PDF: the timestamp its gate-convention
    filename embeds (``ExecutiveSummary_{pid}_{YYYYmmdd_HHMMSS}.pdf``)."""
    m = re.search(r"_(\d{8})_(\d{6})\.pdf$", name or "", re.IGNORECASE)
    if not m:
        return name or ""
    d, t = m.groups()
    return f"{d[:4]}-{d[4:6]}-{d[6:]} {t[:2]}:{t[2:4]}"


def _institution_options(api) -> list[dict]:
    """Institution choices for the Update-location form, name-sorted.
    Best-effort: an empty list renders the form disabled rather than
    breaking the part page."""
    try:
        rows = api.get_institutions().get("data") or []
    except Exception as e:
        logger.warning("institutions fetch failed: %s", e)
        return []
    # id 0 is the In-Transit sentinel the ship step posts; it's never a place
    # to pick (#212: HWDB renamed that row to an institution, so it would
    # otherwise list — and receive a box into transit).
    opts = [{"id": r.get("id"), "name": r.get("name") or "",
             "country_code": ((r.get("country") or {}).get("code") or ""),
             "country_name": ((r.get("country") or {}).get("name") or "")}
            for r in rows if isinstance(r, dict) and r.get("id") not in (None, 0)]
    return sorted(opts, key=lambda o: o["name"].lower())


def _countries(opts) -> list[dict]:
    """Distinct countries of an institution list, name-sorted, for the
    country → institution picker (#129)."""
    seen = {}
    for o in opts:
        # "In-Transit" carries the pseudo-country "--": listed under any country
        if o["country_code"] and o["country_code"] != "--" and o["country_code"] not in seen:
            seen[o["country_code"]] = o["country_name"] or o["country_code"]
    return sorted(({"code": c, "name": n} for c, n in seen.items()),
                  key=lambda c: c["name"].lower())


def _inst_pick(opts, field, sel=None, req=False, blank=None) -> dict:
    """Context for the shared country → institution widget
    (``_inst_pick.html``, #129): ``field`` is the submitted select's name,
    ``sel`` the pre-selected institution id, ``blank`` the empty option's
    text."""
    return {"insts": opts, "countries": _countries(opts), "field": field,
            "sel": sel, "req": req, "blank": blank}


_INITIALS_SKIP = {"of", "and", "the", "for", "at", "de", "di", "del", "der", "da",
                  "do", "des", "du", "la", "le", "in", "on", "&", "-"}


def _initials(name: str) -> str:
    """``Brookhaven National Laboratory`` → ``BNL`` (connectives skipped)."""
    return "".join(w[0] for w in name.replace(",", " ").split()
                   if w.lower() not in _INITIALS_SKIP and w[0].isalnum()).upper()


def _match_affiliation(aff: str, opts):
    """The one institution a whoami affiliation names — by full name, else
    by initials (HWDB affiliations read like "BNL"; institutions carry only
    the long name). Ambiguous initials ("UM") match nothing."""
    aff = (aff or "").strip().lower()
    if not aff:
        return None
    exact = [o["id"] for o in opts if o["name"].lower() == aff]
    if exact:
        return exact[0]
    hits = [o["id"] for o in opts if _initials(o["name"]).lower() == aff]
    return hits[0] if len(hits) == 1 else None


def _default_institution(request, api, inst, opts):
    """#129: the institution to pre-select — the user's last pick on this
    instance, seeded once from the HWDB whoami ``affiliation`` (Hajime: "the
    user's home institution"). None when nothing is known or the remembered
    id left the list."""
    actor = activity.actor_of(request)
    row = InstitutionPref.for_instance(inst).filter(username=actor).first()
    if row is None:
        iid = None
        try:
            iid = _match_affiliation(
                (api.whoami().get("data") or {}).get("affiliation"), opts)
        except Exception as e:
            logger.warning("whoami for institution default failed: %s", e)
            return None      # transient — try the seed again next time
        row = InstitutionPref.objects.create(instance=inst, username=actor,
                                             institution_id=iid)
    return row.institution_id if any(o["id"] == row.institution_id for o in opts) else None


def _remember_institution(request, inst, institution_id):
    """#129: a successful HWDB write with this institution makes it the
    user's default."""
    try:
        InstitutionPref.objects.update_or_create(
            instance=inst, username=activity.actor_of(request),
            defaults={"institution_id": int(institution_id)})
    except (TypeError, ValueError):
        pass


@login_not_required
@fnal_login_required
@require_POST
def explore_part_location_view(request, part_id):
    """Post a location update for a shipping box — the explorer's first HWDB
    write (issue #61), mirroring the Dashboard's "Update location" workflow.

    Gated to ``HWDB_WRITE_INSTANCES`` (dev-only for now) on top of the usual
    FNAL gate; the payload matches the Dashboard's exactly. After a successful
    post, the box's mirrored ShipmentItem row is refreshed in place so the
    Shipments dashboard agrees without a whole-type sync.
    """
    inst = instance_of(request)
    part_url = _rev(request, "explore:part", args=[part_id])
    ptid = part_id.rsplit("-", 1)[0]
    if inst not in settings.HWDB_WRITE_INSTANCES:   # any item since #104
        return HttpResponseForbidden("Location updates are not enabled here.")

    try:
        payload = {
            "location": {"id": int(request.POST.get("location_id") or "")},
            "arrived": datetime.fromisoformat(
                (request.POST.get("arrived") or "").strip()).isoformat(),
            "comments": (request.POST.get("comments") or "").strip(),
        }
    except (TypeError, ValueError):
        messages.error(request, "Pick a location and a valid arrival time.")
        return redirect(part_url)

    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        link = reverse("hwdb:link")
        return redirect(f"{link}?{urlencode({'next': part_url, 'reason': 'expired'})}")
    except FnalUnavailable:
        messages.error(request, FNAL_UNAVAILABLE)
        return redirect(part_url)

    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)
    try:
        api.post_location(part_id, payload)
    except requests.RequestException as e:
        logger.warning("post location for %s failed: %s", part_id, e)
        messages.error(request, f"HWDB rejected the location update — {_hwdb_error_detail(e)}")
        return redirect(part_url)

    row = None
    if curation.is_shipping_type(inst, ptid):
        try:  # targeted mirror refresh; the write itself already succeeded
            refresh_box(api, inst, ptid, part_id)
        except Exception as e:
            logger.warning("refresh_box(%s) failed: %s", part_id, e)
        row = ShipmentItem.for_instance(inst).filter(part_id=part_id).first()
    refresh_component_row(api, inst, part_id)   # institution/updated (#110 review)
    _remember_institution(request, inst, request.POST.get("location_id"))
    messages.success(request, "Location update posted to HWDB.")
    activity.log(
        inst, ActivityEvent.KIND_LOCATION,
        f"{part_id} location set to "
        f"{(row.location_name if row else '') or 'a new location'}",
        part_id=part_id, part_type_id=ptid,
        actor=activity.actor_of(request))
    return redirect(part_url)


@login_not_required
@fnal_login_required
def explore_institutions_view(request):
    """Institution options as JSON — lazy-loaded by the write forms' dropdowns
    (issue #62), so mirror-only pages stay live-fetch-free on render."""
    inst = instance_of(request)
    if inst not in settings.HWDB_WRITE_INSTANCES:
        return JsonResponse({"error": "writes disabled"}, status=403)
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        return JsonResponse({"error": "link"}, status=401)
    except FnalUnavailable:
        return JsonResponse({"error": "unavailable"}, status=503)
    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)
    opts = _institution_options(api)
    return JsonResponse({"institutions": opts, "countries": _countries(opts),
                         "default": _default_institution(request, api, inst, opts)})


def _refresh_box_quietly(api, instance, part_type_id, part_id):
    """Best-effort mirror-row refresh after a write that already succeeded."""
    try:
        refresh_box(api, instance, part_type_id, part_id)
    except Exception as e:
        logger.warning("refresh_box(%s) failed: %s", part_id, e)


def _after_subcomponent_write(api, instance, part_type_id, part_id, state: dict):
    """Mirror upkeep after a subcomponent PATCH: a shipping container re-mirrors
    its shipment row + members' parents (``refresh_box``); any other item
    (#136) only stamps the members' parents from the state just written."""
    if curation.is_shipping_type(instance, part_type_id):
        _refresh_box_quietly(api, instance, part_type_id, part_id)
    else:
        _mirror_positions(instance, part_id, state)


class _HwdbDown(str):
    """#151: an error message from a write that failed because HWDB was
    unreachable (connection error, timeout, 5xx) rather than refused —
    the checklist submit keeps such a submission as a pending draft. A
    plain ``str`` everywhere else."""


def _mark(msg: str, cause) -> str:
    """``msg`` as ``_HwdbDown`` when ``cause`` — an exception, or an
    earlier error string being wrapped — says HWDB was down."""
    status = getattr(getattr(cause, "response", None), "status_code", None)
    down = (isinstance(cause, _HwdbDown)
            or isinstance(cause, (requests.ConnectionError, requests.Timeout))
            or (isinstance(status, int) and status >= 500))
    return _HwdbDown(msg) if down else msg


def _hwdb_error_detail(e) -> str:
    """The useful part of an HWDB write error: the JSON body's ``data``
    message when the response carries one (e.g. "The component '…' is
    already in use"), else the exception text. ``_HwdbDown`` when the
    failure was an outage (#151)."""
    resp = getattr(e, "response", None)
    try:
        detail = (resp.json() or {}).get("data") if resp is not None else None
    except ValueError:
        detail = None
    return _mark(str(detail) if detail else str(e), e)


def _mint_linkable(api, part_type_id: str, payload: dict, status_id: int,
                   uploaded: bool = False, certified: bool = False) -> str:
    """Create an item that HWDB will LINK: a status in the create payload is
    what makes a new item "available" (dev probe 2026-09-18 — without one
    the item is born disabled and ``PATCH …/subcomponents`` answers 404
    "not yet available"; a later status PATCH does not cure it, only
    ``PATCH …/enable`` does, and that wipes the comments). The QA/QC flags
    ride in the same payload. Returns the PID; ``ValueError`` carries HWDB's
    message when the create is answered but refused."""
    body = api.create_component(part_type_id, {
        **payload, "status": {"id": status_id},
        "qaqc_uploaded": uploaded, "certified_qaqc": certified})
    pid = body.get("part_id") if body.get("status") == "OK" else None
    if not pid:
        raise ValueError(str(body.get("data") or body))
    return pid


def _spec_template(type_record: dict) -> dict:
    """The type's spec datasheet — the template a create payload must echo
    (the official flow posts ``ct.properties.specifications[-1].datasheet``)."""
    specs = (((type_record.get("data") or {}).get("properties") or {})
             .get("specifications") or [])
    ds = (specs[-1] or {}).get("datasheet") if specs else None
    return ds if isinstance(ds, dict) else {}


@login_not_required
@fnal_login_required
@require_POST
def explore_box_create_view(request, part_type_id, back=None, done="explore:part"):
    """Mint a new shipping box of this type in HWDB — the iPad app's "request
    a new PID" (issue #62), from the shipping type's page. ``back`` (where an
    error returns to) and ``done`` (the new item's page to land on) are the
    shipping-order page's (#252), never the URL's.

    Payload mirrors the official create flow: institution (+ its country
    code), optional serial/comments, the type's spec datasheet echoed
    verbatim, and the manufacturer only when the type defines exactly one.
    On success the box gets a mirror row immediately and the user lands on
    its part page, ready for packing.
    """
    inst = instance_of(request)
    if inst not in settings.HWDB_WRITE_INSTANCES or not curation.is_shipping_type(inst, part_type_id):
        return HttpResponseForbidden("Box creation is not enabled here.")
    back = back or navigation.leaf_path_for(inst, part_type_id) or _rev(request, "explore:browse")

    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        link = reverse("hwdb:link")
        return redirect(f"{link}?{urlencode({'next': back, 'reason': 'expired'})}")
    except FnalUnavailable:
        messages.error(request, FNAL_UNAVAILABLE)
        return redirect(back)

    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)
    institution = next((o for o in _institution_options(api)
                        if str(o["id"]) == (request.POST.get("institution_id") or "")), None)
    if institution is None:
        messages.error(request, "Pick an institution for the new box.")
        return redirect(back)

    try:
        type_record = api.get_component_type(part_type_id)
        manufacturers = (type_record.get("data") or {}).get("manufacturers") or []
        template = _spec_template(type_record)
        if not template:
            # HWDB refuses every create payload for a type with an empty
            # datasheet (dev probe 2026-09-19; the shipping-order type as
            # Hajime made it, #252). The shipping checklists write under DATA,
            # so that is what it gets (#100) — from who may change a type.
            derr = (_define_type_spec_data(api, part_type_id, type_record)
                    if _may_patch_type(request, inst, api) else EMPTY_TEMPLATE_MSG)
            if derr:
                messages.error(request, f"Type {part_type_id}: {derr}. Nothing minted.")
                return redirect(back)
            template = {"DATA": {}}
        payload = {
            "component_type": {"part_type_id": part_type_id},
            "country_code": institution["country_code"],
            "institution": {"id": institution["id"]},
            "serial_number": (request.POST.get("serial_number") or "").strip(),
            "comments": (request.POST.get("comments") or "").strip(),
            "specifications": template,
        }
        if len(manufacturers) == 1 and manufacturers[0].get("id") is not None:
            payload["manufacturer"] = {"id": manufacturers[0]["id"]}
        part_id = _mint_linkable(api, part_type_id, payload, NEW_ITEM_STATUS)
    except requests.RequestException as e:
        logger.warning("box create for %s failed: %s", part_type_id, e)
        messages.error(request, f"HWDB rejected the new box — {_hwdb_error_detail(e)}")
        return redirect(back)
    except ValueError as e:
        messages.error(request, f"HWDB rejected the new box — {e}")
        return redirect(back)

    try:  # the box exists now; give it a mirror row so it lists immediately
        refresh_box(api, inst, part_type_id, part_id)
    except Exception as e:
        logger.warning("refresh_box(%s) failed: %s", part_id, e)
    _remember_institution(request, inst, institution["id"])
    messages.success(request, f"Box {part_id} minted in the {inst} HWDB.")
    activity.log(inst, ActivityEvent.KIND_MINTED, f"Box {part_id} minted",
                 part_id=part_id, part_type_id=part_type_id,
                 actor=activity.actor_of(request))
    return redirect(_rev(request, done, args=[part_id]))


@login_not_required
@fnal_login_required
def explore_shipment_order_view(request):
    """Ship without a PID (#252, Hajime 2026-12-02): mint a shipping order —
    an item of the instance's one order type, its number HWDB's to assign —
    and land on its packing page. Nothing is linked into an order; what is
    shipped is typed there, as the rows of its packing list."""
    inst = instance_of(request)
    ptid = curation.shipping_order_type(inst)
    if inst not in settings.HWDB_WRITE_INSTANCES or not ptid:
        return HttpResponseForbidden("Shipping orders are not enabled here.")
    page_url = _rev(request, "explore:shipment_order")
    if request.method == "POST":
        return explore_box_create_view(request, ptid, back=page_url, done="explore:box_pack")
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        link = reverse("hwdb:link")
        return redirect(f"{link}?{urlencode({'next': page_url, 'reason': 'expired'})}")
    except FnalUnavailable:
        messages.error(request, FNAL_UNAVAILABLE)
        return redirect(_rev(request, "explore:shipments"))
    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)
    opts = _institution_options(api)
    return render(request, "explore/shipment_order.html", {
        "active_nav": "shipments",
        "sidebar": navigation.sidebar_tree(inst, {}),
        "side_hidden": True,
        "part_type_id": ptid,
        "inst_pick": _inst_pick(opts, "institution_id",
                                _default_institution(request, api, inst, opts), req=True),
        "role_gate": _type_role_gate(request, inst, api, ptid),
    })


# Candidate PIDs listed per child type on the packing page. Any PID can still
# be typed/scanned into the add-by-PID box; the cap only bounds the table.
_PACK_CANDIDATE_CAP = 500


def _box_connectors(api, part_type_id) -> dict:
    """The box type's connectors: {functional position: child part_type_id}.
    These named slots are HWDB's own model — an item can only be linked into
    one, and the slot set is fixed by the type's definition. A position may
    accept several types (#210): the value is then HWDB's comma-joined
    string — read it through ``parts.accepted_types``, never as one id."""
    return ((api.get_component_type(part_type_id).get("data") or {})
            .get("connectors") or {})


def _packing_context(api, instance, part_type_id, manifest) -> dict | None:
    """The box page's packing card (issue #63): the box's full slot schema —
    every functional position with the child type it accepts and its current
    occupant — plus free/total counts. The schema is the type's connectors,
    so users see exactly what this box can hold. Candidate picking lives on
    the separate packing page. None if the connectors fetch fails."""
    try:
        connectors = _box_connectors(api, part_type_id)
    except Exception as e:
        logger.warning("packing: connectors for %s failed: %s", part_type_id, e)
        return None
    names = {n.part_type_id: n.name
             for n in HierarchyNode.for_instance(instance).filter(
                 level=HierarchyNode.LEVEL_TYPE,
                 part_type_id__in=parts.child_types(connectors))}
    occupied = {m["functional_position"]: m["part_id"] for m in manifest}
    positions = []
    for pos, v in sorted(connectors.items(), key=lambda kv: natural_key(kv[0])):
        types = parts.accepted_types(v)
        positions.append({"position": pos, "child_type_id": ", ".join(types),
                          "child_type_name": ", ".join(names.get(t, t) for t in types),
                          "current": occupied.get(pos)})
    n_free = sum(1 for p in positions if not p["current"])
    return {"positions": positions, "n_total": len(positions), "n_free": n_free}


def _pack_groups(instance, connectors, manifest, show_all=False) -> list[dict]:
    """The packing page's pickable candidates: one group per child type that
    still has free slots — mirror rows of that type, with status + QC flags
    so un-shippable items are visible up front. Rows with a known parent
    (HWDB rejects those with "already in use") or known-unapproved
    (``enabled=False``) are hidden. Only the Shipping Procedure's four
    linkable statuses (100/110/120/140) are ever selectable; the default
    lists just those, and ``show_all`` also lists the rest — including
    not-yet-captured NULLs — for information only (Hajime 2026-07-29, #84)."""
    occupied = {m["functional_position"] for m in manifest}
    in_box = {m["part_id"] for m in manifest if m["part_id"]}
    free_by_type: dict[str, list[str]] = {}
    for pos, v in connectors.items():
        if pos not in occupied:
            for ctid in parts.accepted_types(v):   # #210: a several-type position joins each group
                free_by_type.setdefault(ctid, []).append(pos)
    groups = []
    for ctid, free_pos in sorted(free_by_type.items()):
        rows = _type_candidates(instance, [ctid], show_all).exclude(part_id__in=in_box)
        leaf = HierarchyNode.for_instance(instance).filter(
            level=HierarchyNode.LEVEL_TYPE, part_type_id=ctid).first()
        groups.append({
            "type_id": ctid, "name": leaf.name if leaf else ctid,
            "is_cable": bool(leaf and leaf.category == "cable"),
            # a cable type's END : connector slots, from the mirrored ends (#72) — no HWDB call
            "ends": [f"{e['name']}:{i}" for e in (leaf.cable_ends if leaf else None) or []
                     for i in range(1, e["connectors"] + 1)],
            # Deep link to the type's leaf page (None when uncurated —
            # the pane header falls back to plain text).
            "type_url": navigation.leaf_path_for(instance, ctid),
            # Shippers reference sub-components by Functional Position name
            # (#74) — show the free ones this group's picks will land in.
            "positions": sorted(free_pos, key=natural_key),
            "n_free": len(free_pos), "total": rows.count(),
            "candidates": [_candidate_row(r) for r in rows[:_PACK_CANDIDATE_CAP]],
        })
    return groups


def _type_candidates(instance, ctids, show_all=False, free=True, q=""):
    """Mirror rows of the given types a user may pick from (packing page,
    checklist pick list): known-unapproved (``enabled=False``) hidden;
    ``free`` also hides rows with a known parent (HWDB rejects linking those,
    "already in use"); only the Shipping Procedure's four linkable statuses
    (#84) unless ``show_all``; ``q`` narrows by PID or serial number."""
    rows = (HwdbComponentEvent.for_instance(instance)
            .filter(part_type_id__in=ctids).exclude(enabled=False).order_by("part_id"))
    if free:
        rows = rows.filter(parent_part_id="")
    if not show_all:
        rows = rows.filter(status_id__in=sorted(parts.PROCEDURE_LINKABLE_STATUS_IDS))
    if q:
        rows = rows.filter(Q(part_id__icontains=q) | Q(serial_number__icontains=q))
    return rows


def _candidate_row(r) -> dict:
    """One pickable row. The two QC flags shown separately (Hajime
    2026-07-28) — a combined mark hid which one was missing. Obsolete status
    ids 1-3 display as Unknown BY ID — id 3 shares its name with the modern
    id 170, so the name-based normalizer can't tell them apart."""
    return {"part_id": r.part_id, "part_type_id": r.part_type_id,
            "status": ("Unknown" if r.status_id in parts.OBSOLETE_STATUS_IDS
                       else r.status or "—"),
            "linkable": r.status_id in parts.PROCEDURE_LINKABLE_STATUS_IDS,
            "qc_up": bool(r.qaqc_uploaded),
            "qc_cert": bool(r.certified_qaqc),
            "institution": r.institution}


_PID_LIST_CAP = 200


@login_not_required
def explore_pid_list_view(request, part_type_id):
    """#134 (Hajime): the checklist's pick-from-list for PID fields whose type
    is known — mirror rows only, as JSON ``{rows, total, parented}``.
    ``part_type_id`` may be a comma list (a linking imagemap's unnamed slot
    takes any type its free positions accept). Default lists the four
    statuses the Shipping Procedure allows to link; ``all=1`` adds the rest
    display-only (the packing page's #84 rule); ``free=1`` (link fields,
    linking imagemaps) hides items with a known parent and reports how many
    it hid as ``parented``; ``q`` narrows by PID/serial. Pages of
    ``_PID_LIST_CAP`` rows (``page``, 1-based)."""
    ctids = [t for t in part_type_id.split(",") if t]
    show_all, free = request.GET.get("all") == "1", request.GET.get("free") == "1"
    q = (request.GET.get("q") or "").strip()
    rows = _type_candidates(instance_of(request), ctids, show_all, free, q)
    total = rows.count()
    parented = (_type_candidates(instance_of(request), ctids, show_all, False, q).count() - total
                if free else 0)
    pages = max(1, -(-total // _PID_LIST_CAP))
    try:
        page = min(max(1, int(request.GET.get("page") or 1)), pages)
    except ValueError:
        page = 1
    start = (page - 1) * _PID_LIST_CAP
    return JsonResponse({"rows": [_candidate_row(r) for r in rows[start:start + _PID_LIST_CAP]],
                         "total": total, "parented": parented,
                         "page": page, "pages": pages, "per": _PID_LIST_CAP})


def _pack_body_context(instance, part_id, ptid, connectors, current,
                       just_added=(), show_all=False, ask=None):
    """Context for the pack page's two-column body (``_pack_body.html``):
    the left column's candidate groups and the right column's contents,
    both derived from ``current`` (position → what HWDB holds there: a
    PID, a cable end's ``PID.END:n``, or None).
    ``just_added`` pids get highlighted in the contents table; ``show_all``
    also lists display-only candidates (#84); ``ask`` is a cable waiting
    for its END : connector (#224) — ``{position, pid, slots}``."""
    is_box = curation.is_shipping_type(instance, ptid)
    held = {pos: split_subcomp_ref(ref) for pos, ref in current.items()}
    # a cable connected here at an END is not inside the item: its position
    # is taken, the cable itself stays among the candidates
    manifest = [{"functional_position": pos, "part_id": None if conn else pid}
                for pos, (pid, conn) in held.items() if pid]
    leaves = {t: (name, category) for t, name, category in
              HierarchyNode.for_instance(instance)
              .filter(level=HierarchyNode.LEVEL_TYPE,
                      part_type_id__in=parts.child_types(connectors))
              .values_list("part_type_id", "name", "category")}
    contents = []
    for pos in sorted(current, key=natural_key):
        types = parts.accepted_types(connectors.get(pos))
        pid, conn = held[pos]
        contents.append({"position": pos, "types": types,
                         "type_name": ", ".join(leaves.get(t, (t,))[0] or t for t in types),
                         "part_id": pid, "connection": conn,
                         # a cable held by its plain PID: the item is its bundle / tray
                         # (in a shipping box it is contents like any other item)
                         "no_end": bool(pid and not conn and not is_box and leaves.get(
                             pid.rsplit("-", 1)[0], ("", ""))[1] == "cable")})
    # #136: where a filled position's occupant could move — the free
    # positions accepting its type (the contents pane's "move to" picker)
    free_of = {}
    for c in contents:
        if not c["part_id"]:
            for t in c["types"]:
                free_of.setdefault(t, []).append(c["position"])
    for c in contents:
        c["move_to"] = free_of.get(c["part_id"].rsplit("-", 1)[0], []) if c["part_id"] else []
    groups = _pack_groups(instance, connectors, manifest, show_all)
    for g in groups:
        # #224: a cable is linked at a position its user names, with the END
        # — one cable picked, the position and END chosen under the list
        g["at_position"] = g.pop("is_cable") and not is_box
    return {
        "part_id": part_id,
        "part_type_id": ptid,
        "is_box": is_box,
        "noun": "box" if is_box else "item",
        "groups": groups,
        "contents": contents,
        "n_filled": sum(1 for c in contents if c["part_id"]),
        "just_added": list(just_added),
        "show_all": show_all,
        "ask": ask,
    }


def _procedure_status_block(instance, pid) -> str | None:
    """Why the Shipping Procedure forbids linking this item, or None if it
    may proceed. HWDB's REST API doesn't enforce the four-allowed-statuses
    rule (2026-07-29 probe; Web UI does, fix requested), so the add paths
    check the mirrored status themselves (#84). Unknown to the mirror
    (no row / NULL status) passes — HWDB arbitrates those."""
    sid = (HwdbComponentEvent.for_instance(instance)
           .filter(part_id=pid).exclude(status_id=None)
           .values_list("status_id", flat=True).first())
    if sid is None or sid in parts.PROCEDURE_LINKABLE_STATUS_IDS:
        return None
    label = execsummary.STATUS_LABEL_BY_ID.get(sid, f"id {sid}")
    return (f"its status “{label}” is not one the Shipping Procedure allows "
            f"to be linked (In Fabrication, Waiting on QA/QC Tests, "
            f"Passed All, Use As Is)")


def _refusal_detail(api, pid, detail) -> str:
    """Enrich an HWDB link refusal with where the item actually is, or its
    live status flags — the mirror can't always see why."""
    try:
        parent = current_container(api.get_container(pid).get("data") or [])
    except Exception:
        parent = None
    if parent:
        return f"{detail} (it is inside {parent['part_id']})"
    try:
        flags = api.get_component_status(pid).get("data") or {}
        shown = ", ".join(
            f"{k}={v.get('name') if isinstance(v, dict) else v}"
            for k, v in flags.items())
        if shown:
            return f"{detail} (HWDB status: {shown})"
    except Exception:
        pass
    return str(detail)


def _placement_error(inst, connectors, current, pos, pid, moving=False) -> str | None:
    """Why ``pid`` can't go into exactly ``pos`` (#136), or None. A move
    skips the status rule — the item is already linked here."""
    if not re.fullmatch(r"[A-Z]\d{11}-\d{5}", pid or ""):
        return "Type a PID first." if not moving else "Nothing to move."
    if pos not in current:
        return f"There is no “{pos}” position." if pos else "Pick a position."
    if current[pos]:
        return f"“{pos}” already holds {current[pos]} — unlink it first."
    ctid = pid.rsplit("-", 1)[0]
    takes = parts.accepted_types(connectors.get(pos))
    if takes and ctid not in takes:
        return f"“{pos}” takes {' or '.join(takes)} items, not {ctid}."
    if not moving:
        if pid in current.values():
            return f"{pid} is already in this item."
        block = _procedure_status_block(inst, pid)
        if block:
            return f"{pid} was not linked — {block}."
    return None


def _scan_link(api, inst, box_pid, pid) -> tuple[bool, str]:
    """Scan-to-cart: link ONE scanned item into the box right away — the
    shopping-cart behavior. Returns (ok, message); the message shows on the
    phone and in the pack page's scan log. Same auto-assign + full-dict
    PATCH + refusal enrichment as the picker's add flow."""
    ptid = box_pid.rsplit("-", 1)[0]
    connectors = _box_connectors(api, ptid)
    manifest = current_manifest(api.get_subcomponents(box_pid).get("data"))
    current = {pos: None for pos in connectors}
    for m in manifest:
        if m["functional_position"] in current:
            current[m["functional_position"]] = position_ref(m)   # a cable end goes back whole (#224)
    noun = "box" if curation.is_shipping_type(inst, ptid) else "item"
    if pid in current.values():
        return False, f"{pid} is already in this {noun}."
    ctid = pid.rsplit("-", 1)[0]
    if ctid not in parts.child_types(connectors):
        return False, f"this {noun} has no positions for {ctid} items."
    free = [pos for pos in sorted(current, key=natural_key)
            if current[pos] is None and ctid in parts.accepted_types(connectors.get(pos))]
    if not free:
        return False, f"no free position left for {ctid} items."
    if noun == "item" and _is_cable_type(api, ctid):
        return False, _CABLE_AT_POSITION
    block = _procedure_status_block(inst, pid)
    if block:
        return False, f"not added — {block}."
    pos = free[0]
    payload = {"component": {"part_id": box_pid},
               "subcomponents": {**current, pos: pid}}
    try:
        body = api.patch_subcomponents(box_pid, payload)
        ok, detail = body.get("status") == "OK", body.get("data")
    except requests.RequestException as e:
        logger.warning("scan-add: patch %s into %s failed: %s", pid, box_pid, e)
        ok, detail = False, _hwdb_error_detail(e)
    if not ok:
        return False, f"not added — {_refusal_detail(api, pid, detail)}"
    _after_subcomponent_write(api, inst, ptid, box_pid, {**current, pos: pid})
    return True, f"added to “{pos}”"


# #224: which END of a cable a position takes is the user's to say, so the
# paths that pick the first free position themselves (ticked candidates, Add
# by PID, a phone scan) do not link a cable. A shipping box just holds it.
_CABLE_AT_POSITION = "a cable is linked at a position — “link to position…” in its list, or “Link here”."


def _is_cable_type(api, part_type_id) -> bool:
    """HWDB's word on the type's category (one read)."""
    return (api.get_component_type(part_type_id).get("data") or {}).get("category") == "cable"


def _cable_slots(api, pid) -> list[dict] | None:
    """A cable's END : connector slots in its type's order, each ``{name,
    used}`` — ``used`` from the cable's own rows (dev names the connector
    on each, #223). None when ``pid``'s type is not a cable type. Two reads."""
    record = api.get_component_type(pid.rsplit("-", 1)[0]).get("data") or {}
    if record.get("category") != "cable":
        return None
    used = {m["via"] for m in current_manifest(api.get_subcomponents(pid).get("data")) if m.get("via")}
    return [{"name": s, "used": s in used} for s in (record.get("connectors") or {})]


def _shipping_checklists(request, api, inst, part_id, ptid) -> list[dict]:
    """#150: the type's consortium checklists flagged ``shipping`` (the
    packing procedure), each with this item's fill-page URL and the date of
    the item's latest submission of it — ``[{name, url, filled_on}]``. Any
    type with positions gets them on its pack page, box or not (Chao
    2026-09-14: people link items into an assembly and want the list too).
    Costs the type's image listing, one small schema download per
    checklist and, when any is flagged, the box's tests listing."""
    out = []
    for c in checklistforms.active(api, ptid):
        try:
            cfg = json.loads(api.get_image_response(c["image_id"]).content)
        except Exception:
            continue
        if not isinstance(cfg, dict) or not cfg.get("shipping"):
            continue
        out.append({"name": c["name"],
                    "test_type_name": str(cfg.get("test_type_name") or "").strip(),
                    "url": _rev(request, "explore:checklist", args=[part_id, c["name"]])})
    if out:
        latest = {t["test_type"]: (t.get("created") or "")[:10]
                  for t in test_summary(_safe_get_data(api.get_tests, part_id))}
        for c in out:
            c["filled_on"] = latest.get(c["test_type_name"], "")
    return out


@login_not_required
@fnal_login_required
def explore_box_pack_view(request, part_id):
    """The packing page + endpoint (issue #63) — the iPad app's packing
    step 2, via ``PATCH components/{pid}/subcomponents``. Since #136 the
    same page links sub-components into ANY item whose type defines
    functional positions (reached from the part page's Assembly card);
    the copy says "box" for shipping containers and "item" otherwise.

    GET renders the item picker: one candidate group per child type with free
    slots (mirror rows with status + QC flags), plus an add-by-PID box for
    typed/scanned entries. POST either unlinks one position (``unlink=<pos>``,
    from the box page or the picker's contents pane) or links the picked
    ``pid`` values — users pick items,
    not slots; the server assigns each item to a free slot of its type.
    Following the official clients, the PATCH always carries the COMPLETE
    positions dict (current state + this request's changes).
    """
    inst = instance_of(request)
    part_url = _rev(request, "explore:part", args=[part_id])
    pack_url = _rev(request, "explore:box_pack", args=[part_id])
    ptid = part_id.rsplit("-", 1)[0]
    if inst not in settings.HWDB_WRITE_INSTANCES:
        return HttpResponseForbidden("Packing is not enabled here.")
    if ptid == curation.shipping_order_type(inst):   # nothing is linked into an order: its contents are typed (#252)
        return _order_pack(request, inst, part_id)
    is_box = curation.is_shipping_type(inst, ptid)
    noun = "box" if is_box else "item"

    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        link = reverse("hwdb:link")
        return redirect(f"{link}?{urlencode({'next': part_url, 'reason': 'expired'})}")
    except FnalUnavailable:
        messages.error(request, FNAL_UNAVAILABLE)
        return redirect(part_url)

    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)
    try:
        record = api.get_component_type(ptid).get("data") or {}
        connectors = record.get("connectors") or {}
        if record.get("category") == "cable":   # its "positions" are its connectors (#224)
            return HttpResponseForbidden("A cable is linked from the item it connects to.")
        if not connectors and not is_box:
            return HttpResponseForbidden("This type defines no functional positions.")
        manifest = current_manifest(api.get_subcomponents(part_id).get("data"))
        current = {pos: None for pos in connectors}
        for m in manifest:
            if m["functional_position"] in current:
                current[m["functional_position"]] = position_ref(m)   # a cable end goes back whole (#224)
    except requests.RequestException as e:
        logger.warning("packing: state fetch for %s failed: %s", part_id, e)
        messages.error(request, f"Couldn’t read the {noun}’s current state — {e}")
        return redirect(part_url)

    # The "show all items" toggle (#84) rides on every request — the checkbox
    # sends it on its own GET, the body's forms carry it as a hidden field —
    # so the state survives htmx swaps.
    show_all = (request.GET.get("show_all")
                or request.POST.get("show_all") or "") == "1"

    if request.method != "POST":
        # htmx GET = the scan poller refreshing the two-column body after a
        # phone scan landed in the box (highlighting what the scans added,
        # via ?added=), or the show-all toggle — re-render, skip sweeps.
        if getattr(request, "htmx", False):
            just = [p for p in (request.GET.get("added") or "").split(",") if p]
            return render(request, "explore/_pack_body.html",
                          _pack_body_context(inst, part_id, ptid, connectors,
                                             current, just_added=just,
                                             show_all=show_all))
        # Live availability check: two listing calls per child type stamp the
        # mirror's parent links + enabled flags, so a stale mirror doesn't
        # offer items HWDB would refuse at write time ("already in use" /
        # "not yet available"). Shipping only (Chao 2026-09-06): a CRU's
        # child types run to 17k items (47 listing pages, ~45 s) — plain
        # linking reads the mirror as is, Re-sync refreshes it, and HWDB
        # still refuses an in-use item at write time.
        if is_box:
            for ctid in sorted(parts.child_types(connectors)):
                events.sweep_parents(api, inst, ctid)
                events.sweep_enabled(api, inst, ctid)
        # Phone-as-scanner hookup (issue #68): the picker polls the scan feed
        # for PIDs this user scans on their phone, starting AFTER the newest
        # row at page load so stale scans don't flood in. The scan URL (and
        # its QR) carries THIS box so scans link straight into it.
        scan_path = _rev(request, "explore:scan") + f"?box={part_id}"
        scan_url = (settings.PUBLIC_ORIGIN + scan_path if settings.PUBLIC_ORIGIN
                    else request.build_absolute_uri(scan_path))
        scan_since = (PackScan.for_instance(inst)
                      .filter(username=request.user.get_username())
                      .order_by("-id").values_list("id", flat=True).first()) or 0
        return render(request, "explore/pack.html", {
            "active_nav": "shipments" if is_box else "hardware",
            "sidebar": navigation.sidebar_tree(inst, {}),
            **_pack_body_context(inst, part_id, ptid, connectors, current,
                                 show_all=show_all),
            "scan_url": scan_url,
            "scan_qr_svg": scanning.qr_svg(scan_url),
            "scan_feed_url": _rev(request, "explore:scan_feed"),
            "scan_since": scan_since,
            "ship_checklists": _shipping_checklists(request, api, inst, part_id, ptid),   # #150
            "role_gate": _type_role_gate(request, inst, api, ptid),
        })

    # POST. htmx requests (the pack page's per-group, add-by-PID and unlink
    # forms) get the two-column body re-rendered in place of a redirect, so
    # the page updates without a reload.
    is_htmx = bool(getattr(request, "htmx", False))

    def _body(state_, just_added=(), ask=None):
        return render(request, "explore/_pack_body.html",
                      _pack_body_context(inst, part_id, ptid, connectors,
                                         state_, just_added=just_added,
                                         show_all=show_all, ask=ask))

    def _mirror(state_):
        _after_subcomponent_write(api, inst, ptid, part_id, state_)

    unlink = (request.POST.get("unlink") or "").strip()
    if unlink:
        removed = current.get(unlink)
        if unlink not in current or not removed:
            messages.error(request, f"Position “{unlink}” has nothing to unlink.")
            return _body(current) if is_htmx else redirect(part_url)
        payload = {"component": {"part_id": part_id},
                   "subcomponents": {**current, unlink: None}}
        try:
            body = api.patch_subcomponents(part_id, payload)
        except requests.RequestException as e:
            logger.warning("packing: unlink patch for %s failed: %s", part_id, e)
            messages.error(request, f"HWDB rejected the packing change — {_hwdb_error_detail(e)}")
            return _body(current) if is_htmx else redirect(part_url)
        if body.get("status") != "OK":
            messages.error(request, f"HWDB rejected the packing change — {body.get('data') or body}")
            return _body(current) if is_htmx else redirect(part_url)
        _mirror({**current, unlink: None})
        messages.success(request, f"Unlinked {removed} from “{unlink}”.")
        return _body({**current, unlink: None}) if is_htmx else redirect(part_url)

    # Explicit placement (#136, Chao: F1/B2 slots of one type aren't
    # interchangeable on some hardware): ``place=<pos>`` links the PID typed
    # in ``pid-<pos>`` into exactly that position; ``move=<pos>`` moves its
    # occupant to ``to-<pos>``. Both PATCH the complete dict.
    place = (request.POST.get("place") or "").strip()
    move = (request.POST.get("move") or "").strip()
    if place or move:
        # ``ref`` is what the position will hold: the PID, or a cable end's
        # ``PID.END:n`` (#224); ``pid`` stays the item, for the checks.
        if place:
            pos, pid = place, (request.POST.get(f"pid-{place}")
                               or request.POST.get("place_pid") or "").strip().upper()
            ref = pid
        else:
            pos, ref = (request.POST.get(f"to-{move}") or "").strip(), current.get(move) or ""
            pid = split_subcomp_ref(ref)[0] or ""
        err = _placement_error(inst, connectors, current, pos, pid, moving=bool(move))
        if place and not err:
            # a cable goes in by one END : connector, or with none (the item
            # is then its bundle / tray): ask before writing
            end = (request.POST.get(f"end-{place}") or request.POST.get("end") or "").strip()
            try:
                slots = _cable_slots(api, pid)
            except requests.RequestException as e:
                slots, err = None, f"Couldn’t read {pid} — {_hwdb_error_detail(e)}"
            if slots is not None and not end:
                if not is_htmx:
                    messages.error(request, f"{pid} is a cable — pick its END : connector.")
                    return redirect(pack_url)
                return _body(current, ask={"position": pos, "pid": pid, "slots": slots})
            if slots is not None and end != "*":
                if end not in {s["name"] for s in slots}:
                    err = f"{pid} has no “{end}”."
                ref = f"{pid}.{end}"
        if place:
            after, what = {**current, pos: ref}, f"Linked {ref} into “{pos}”."
        else:
            after, what = {**current, move: None, pos: ref}, f"Moved {ref} from “{move}” to “{pos}”."
        if not err:
            try:
                body = api.patch_subcomponents(part_id, {"component": {"part_id": part_id},
                                                         "subcomponents": after})
                ok, detail = body.get("status") == "OK", body.get("data")
            except requests.RequestException as e:
                logger.warning("packing: place %s into %s failed: %s", ref, part_id, e)
                ok, detail = False, _hwdb_error_detail(e)
            # a cable end's refusal names the connector and where it is in use: shown as it comes
            err = None if ok else (f"{ref} was not linked — "
                                   f"{detail if ref != pid else _refusal_detail(api, pid, detail)}")
        if err:
            messages.error(request, err)
            return _body(current) if is_htmx else redirect(pack_url)
        _mirror(after)
        messages.success(request, what)
        return _body(after, just_added=[pid]) if is_htmx else redirect(pack_url)

    # Add mode. Checked candidates + the add-by-PID box, deduped, order kept.
    back = pack_url  # keep the user on the picker when an add fails

    def _fail():
        return _body(current) if is_htmx else redirect(back)

    picked = list(dict.fromkeys(
        [p.strip() for p in request.POST.getlist("pid") if p.strip()]
        + re.split(r"[\s,]+", (request.POST.get("manual") or "").strip())))
    picked = [p for p in picked if p]
    if not picked:
        messages.error(request, "Pick at least one item to add.")
        return _fail()
    # Free slots per child type, in stable position order.
    free_by_type: dict[str, list] = {}
    for pos in sorted(current, key=natural_key):
        if current[pos] is None:
            for t in parts.accepted_types(connectors.get(pos)):
                free_by_type.setdefault(t, []).append(pos)
    changes, cable_types = {}, {}
    for pid in picked:
        if not re.fullmatch(r"[A-Z]\d{11}-\d{5}", pid):
            messages.error(request, f"“{pid}” doesn’t look like a PID.")
            return _fail()
        if pid in current.values():
            messages.error(request, f"{pid} is already in this {noun}.")
            return _fail()
        ctid = pid.rsplit("-", 1)[0]
        if ctid not in free_by_type:
            messages.error(request,
                           f"This {noun} has no positions for {ctid} items ({pid}).")
            return _fail()
        if not is_box:
            try:
                if ctid not in cable_types:
                    cable_types[ctid] = _is_cable_type(api, ctid)
            except requests.RequestException as e:
                messages.error(request, f"Couldn’t read the type of {pid} — {_hwdb_error_detail(e)}")
                return _fail()
            if cable_types[ctid]:
                messages.error(request, f"{pid} was not added — {_CABLE_AT_POSITION}")
                return _fail()
        # a position taking several types (#210) is free until any pick takes it
        free = [p for p in free_by_type[ctid] if p not in changes]
        if not free:
            messages.error(request,
                           f"No free positions left for {ctid} items ({pid}).")
            return _fail()
        changes[free[0]] = pid

    # One PATCH per item: HWDB has no "is it free?" lookup, so an item that's
    # secretly inside some other assembly only fails at write time — and it
    # must not sink the rest of the batch. State accumulates across successes.
    added, failed, state = [], [], dict(current)
    for pos, pid in changes.items():
        # The procedure's status rule, enforced here because HWDB's API
        # doesn't (yet) — also covers typed/scanned PIDs the picker never
        # displayed (#84).
        block = _procedure_status_block(inst, pid)
        if block:
            failed.append((pid, block))
            continue
        payload = {"component": {"part_id": part_id},
                   "subcomponents": {**state, pos: pid}}
        try:
            body = api.patch_subcomponents(part_id, payload)
            ok, detail = body.get("status") == "OK", body.get("data")
        except requests.RequestException as e:
            logger.warning("packing: patch %s into %s failed: %s", pid, part_id, e)
            ok, detail = False, _hwdb_error_detail(e)
        if ok:
            state[pos] = pid
            added.append(pid)
        else:
            failed.append((pid, _refusal_detail(api, pid, detail)))

    if added:
        _mirror(state)
        messages.success(request, f"Added {len(added)} item(s): {', '.join(added)}.")
        # Feed (#88): per-item adds would be noisy — record only the moment
        # the box becomes full (every position holds an item).
        if is_box and state and all(state.values()):
            activity.log(inst, ActivityEvent.KIND_PACK,
                         f"{part_id} fully packed — all {len(state)} "
                         f"position(s) filled",
                         part_id=part_id, part_type_id=ptid,
                         actor=activity.actor_of(request))
    for pid, detail in failed:
        messages.error(request, f"{pid} was not added — {detail}")
    if is_htmx:
        return _body(state, just_added=added)
    return redirect(back if failed else part_url)


@login_not_required
@fnal_login_required
def explore_scan_view(request):
    """The phone scanner page (issue #68): camera decoding in the browser
    (vendored html5-qrcode, same as the Dashboard's scanner), each hit POSTed
    to the submit endpoint below. No pairing tokens or scanner-specific auth
    — the phone signs in with the same FNAL session login as any browser.

    Opened from a pack page, the URL carries ``?box=<PID>`` and each scan is
    linked into that box immediately (scan-to-cart); without a box, scans
    just queue for the same username's open packing page (select mode).

    #170: opened from a checklist's linking table, ``?target=<PID>`` names
    the checklist item and ``free=1`` keeps the text as scanned (a serial
    number as well as a PID) — the fill page resolves it in the cell.
    ``for=cables`` with a target is the same route opened from that item's
    Cable connections page: only the wording differs, and a code may be
    scanned again (one cable, several connectors)."""
    inst = instance_of(request)
    if inst not in settings.HWDB_WRITE_INSTANCES:
        return HttpResponseForbidden("Scanning is not enabled here.")
    box = (request.GET.get("box") or "").strip()
    if not re.fullmatch(r"[A-Z]\d{11}-\d{5}", box):
        box = ""
    target = (request.GET.get("target") or "").strip()
    if not re.fullmatch(r"[A-Z]\d{11}-\d{5}", target):
        target = ""
    scan_type = (request.GET.get("type") or "").strip().upper()
    if not target or not re.fullmatch(r"[A-Z]\d{11}", scan_type):
        scan_type = ""
    return render(request, "explore/scan.html", {
        "submit_url": _rev(request, "explore:scan_submit"),
        "box": box,
        "target": target,
        "free": bool(target) and request.GET.get("free") == "1",
        "outcome_url": _rev(request, "explore:scan_outcome"),
        "scan_type": scan_type,   # the table's type: a PID of another type is refused on the phone
        "scan_sn": (request.GET.get("sn") or "")[:200] if target else "",   # its serial pattern
        "ocr": bool(target) and request.GET.get("ocr") == "1",   # #188: opened from a text field — read text from the start
        "one": bool(target) and request.GET.get("one") == "1",   # a single field: the camera stops once its scan is placed
        "cables": bool(target) and request.GET.get("for") == "cables",   # opened from a Cable connections page: its wording
    })


@login_not_required
@fnal_login_required
@require_POST
def explore_scan_submit_view(request):
    """One scanned (or typed) text → a PackScan row. PID extraction handles
    bare PIDs, label suffixes and HWDB URLs (the Dashboard's regexes). The
    user's day-old rows are swept opportunistically.

    With a ``box`` field the item is linked into that box right away
    (scan-to-cart) and the outcome rides on the row + the JSON response —
    the phone shows it and the pack page's poller logs it. Without a box,
    the row just queues for the desktop's selection (ok = NULL)."""
    inst = instance_of(request)
    if inst not in settings.HWDB_WRITE_INSTANCES:
        return JsonResponse({"error": "writes disabled"}, status=403)
    target = (request.POST.get("target") or "").strip()[:50]
    text = (request.POST.get("text") or "").strip()
    pid = scanning.extract_pid(text)
    if target and request.POST.get("free") == "1" and not pid:   # #170: a serial number
        pid = text[:50]
        # with the table's type known, the serial must be on exactly one
        # item of it — the phone hears "no item has it" / "shared" at once
        # (the checklist page resolves it again when the cell fills)
        tid = (request.POST.get("type") or "").strip().upper()
        if re.fullmatch(r"[A-Z]\d{11}", tid):
            try:
                bearer = mint_for(request)
            except (FnalLinkRequired, FnalUnavailable):
                return JsonResponse(
                    {"error": "FNAL sign-in expired — reload the scan page"}, status=403)
            api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)
            pids = _serial_pids(api, inst, tid, pid)
            if not pids:
                return JsonResponse({"error": f"no item of type {tid} has serial number {pid}"}, status=422)
            if len(pids) > 1:
                return JsonResponse({"error": SHARED_SERIAL_MSG.format(
                    sn=pid, n=len(pids), pids=", ".join(pids))}, status=422)
    if not pid:
        return JsonResponse({"error": "no PID in the scanned text"}, status=422)
    user = request.user.get_username()
    PackScan.objects.filter(
        username=user, created_at__lt=timezone.now() - timedelta(days=1)).delete()

    box = (request.POST.get("box") or "").strip()
    ok, result = None, ""
    if box:
        if not re.fullmatch(r"[A-Z]\d{11}-\d{5}", box):
            return JsonResponse({"error": "not a packable box"}, status=422)
        try:
            bearer = mint_for(request)
        except (FnalLinkRequired, FnalUnavailable):
            return JsonResponse(
                {"error": "FNAL sign-in expired — reload the scan page"},
                status=403)
        api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)
        try:
            ok, result = _scan_link(api, inst, box, pid)
        except requests.RequestException as e:
            logger.warning("scan-add: state fetch for %s failed: %s", box, e)
            ok, result = False, f"couldn’t read the box’s state — {_hwdb_error_detail(e)}"
    row = PackScan.objects.create(instance=inst, username=user, part_id=pid,
                                  box_part_id=box, ok=ok, result=result, target=target)
    return JsonResponse({"pid": pid, "id": row.id, "ok": ok, "message": result})


@login_not_required
@fnal_login_required
def explore_scan_feed_view(request):
    """The desktop packing page's poll target: this user's scans newer than
    ``?since=<id>``, oldest first. ``?target=`` picks a checklist's scans
    (#170); without it, the packing pages' (target-less) scans only."""
    inst = instance_of(request)
    if inst not in settings.HWDB_WRITE_INSTANCES:
        return JsonResponse({"error": "writes disabled"}, status=403)
    try:
        since = int(request.GET.get("since") or 0)
    except ValueError:
        since = 0
    rows = (PackScan.for_instance(inst)
            .filter(username=request.user.get_username(), id__gt=since,
                    target=(request.GET.get("target") or "").strip()[:50])
            .order_by("id")[:100])
    scans = [{"id": r.id, "pid": r.part_id, "ok": r.ok, "message": r.result,
              "box": r.box_part_id} for r in rows]
    return JsonResponse({"scans": scans,
                         "last": scans[-1]["id"] if scans else since})


@login_not_required
@fnal_login_required
@require_POST
def explore_scan_ack_view(request):
    """#170: the checklist page's word on one of this user's scans — placed
    (ok) or not (row full, duplicate, nobody listening) — stored on the row
    for the phone's outcome poll."""
    inst = instance_of(request)
    if inst not in settings.HWDB_WRITE_INSTANCES:
        return JsonResponse({"error": "writes disabled"}, status=403)
    try:
        sid = int(request.POST.get("id") or 0)
    except ValueError:
        sid = 0
    n = (PackScan.for_instance(inst)
         .filter(id=sid, username=request.user.get_username())
         .update(ok=request.POST.get("ok") == "1",
                 result=(request.POST.get("message") or "")[:300]))
    return JsonResponse({"ok": bool(n)}, status=200 if n else 404)


@login_not_required
@fnal_login_required
def explore_scan_outcome_view(request):
    """#170: the phone's poll for what became of its scans — ``?ids=1,2``
    (this user's rows only); ``ok`` null = nothing heard yet."""
    inst = instance_of(request)
    if inst not in settings.HWDB_WRITE_INSTANCES:
        return JsonResponse({"error": "writes disabled"}, status=403)
    ids = [int(x) for x in re.findall(r"\d+", request.GET.get("ids") or "")][:50]
    rows = PackScan.for_instance(inst).filter(id__in=ids, username=request.user.get_username())
    return JsonResponse({"scans": [{"id": r.id, "pid": r.part_id, "ok": r.ok, "message": r.result}
                                   for r in rows]})


def _position_name(category: str = "") -> tuple[str, str]:
    """What HWDB takes as a position name on a type of this category, as
    ``(pattern, rule in words)``. Hajime 2026-11-18 (#209), a list of what
    is refused rather than of what is allowed: a period (it parts a PID from
    a position, and the names of a full name), a comma and quotation marks
    (straight or curly — they break the parsing of names) on every type, and
    a colon on a cable type, whose ends are written with it (agreed with
    Vladimir: a generic type may use one). Control characters are refused
    too. The same pattern sits on the pages' name inputs so the browser
    refuses a name before the round trip."""
    if category == "cable":
        return r"""[^.,:"'“”‘’\x00-\x1f]{1,40}""", "no period, comma, quotation mark or colon"
    return r"""[^.,"'“”‘’\x00-\x1f]{1,40}""", "no period, comma or quotation mark"


def _next_position_names(existing, prefix: str, count: int) -> list[str]:
    """``count`` new position names ``{prefix}{n}``, numbering on from the
    highest existing ``{prefix}<number>`` so re-runs never collide."""
    pat = re.compile(rf"^{re.escape(prefix)}(\d+)$")
    start = max((int(m.group(1)) for p in existing if (m := pat.match(p))),
                default=0) + 1
    return [f"{prefix}{n}" for n in range(start, start + count)]


def _type_patch_envelope(type_record: dict, connectors: dict) -> dict:
    """The complete PATCH body for a component type — the official Encoder's
    envelope (everything echoed from a fresh GET, ``name`` carrying the full
    dotted name) with our connectors dict swapped in."""
    specs = ((type_record.get("properties") or {}).get("specifications")) or []
    datasheet = (specs[-1] or {}).get("datasheet") if specs else {}
    return {
        "comments": type_record.get("comments"),
        "connectors": connectors,
        "manufacturers": [m["id"] for m in type_record.get("manufacturers") or []
                          if isinstance(m, dict) and m.get("id") is not None],
        "name": type_record.get("full_name"),
        "part_type_id": type_record.get("part_type_id"),
        "properties": {"specifications": {
            "datasheet": datasheet if isinstance(datasheet, dict) else {}}},
        "roles": [r["id"] for r in type_record.get("roles") or []
                  if isinstance(r, dict) and r.get("id") is not None],
    }


def _is_architect(request, inst, api=None) -> bool:
    """Whether the signed-in user's HWDB account holds the architect flag on
    this instance (``users/whoami``), session-cached so pages can gate links
    without a live call on every render. Failures read as False and are NOT
    cached, so a transient outage doesn't lock the session out."""
    key = f"hwdb_architect_{inst}"
    cached = request.session.get(key)
    if isinstance(cached, bool):
        return cached
    try:
        if api is None:
            api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"],
                                  mint_for(request))
        who = api.whoami().get("data") or {}
        flag = bool(who.get("architect"))
    except Exception as e:
        logger.warning("architect check on %s failed: %s", inst, e)
        return False
    request.session[key] = flag
    # The full name rides along for the header avatar's initials (whoami is
    # the only place it exists — the FNAL link stores just the credkey).
    name = who.get("full_name")
    if isinstance(name, str) and name:
        request.session["fnal_full_name"] = name
    return flag


def _is_admin(request, inst, api=None) -> bool:
    """The account's HWDB ``administrator`` flag (``users/whoami``), cached
    like ``_is_architect``. Hajime 2026-09-19: PATCHing a type needs admin,
    not architect — architect is for CREATING types."""
    key = f"hwdb_admin_{inst}"
    cached = request.session.get(key)
    if isinstance(cached, bool):
        return cached
    try:
        if api is None:
            api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], mint_for(request))
        flag = (api.whoami().get("data") or {}).get("administrator") is True
    except Exception as e:
        logger.warning("admin check on %s failed: %s", inst, e)
        return False
    request.session[key] = flag
    return flag


def _may_patch_type(request, inst, api=None) -> bool:
    """Who may change a type's Item Specs template (define ``DATA``, #100):
    HWDB administrators — architects too, since every architect account
    we've seen is one (both flags unverifiable apart: chaoz and Anselmo
    hold both on dev)."""
    return _is_architect(request, inst, api) or _is_admin(request, inst, api)


def _my_roles(request, inst, api, refresh=False) -> list[dict] | None:
    """The account's HWDB roles on this instance (``users/whoami`` →
    ``roles: [{id, name}]``), session-cached like the architect flag. None =
    unknown (whoami failed or an odd shape); a gate never fires on unknown.
    ``refresh`` re-reads HWDB (Chao 2026-09-29: a role granted mid-session
    stayed invisible until a new login)."""
    key = f"hwdb_roles_{inst}"
    cached = request.session.get(key)
    if isinstance(cached, list) and not refresh:
        return cached
    try:
        roles = (api.whoami().get("data") or {}).get("roles")
    except Exception as e:
        logger.warning("roles check on %s failed: %s", inst, e)
        return None
    if not isinstance(roles, list):
        return None
    roles = [{"id": r["id"], "name": str(r.get("name") or r["id"])}
             for r in roles if isinstance(r, dict) and r.get("id") is not None]
    request.session[key] = roles
    return roles


def _type_role_gate(request, inst, api, ptid, record=None) -> dict | None:
    """Hajime 2026-09-22: a component type's ``roles`` (``component-types/{id}``)
    say who may create, edit, link or test its items — the account needs ONE
    of them (the list is all ORs). Returns ``{"required": [names], "mine":
    [names]}`` when the account holds none, so a page can say so before HWDB
    refuses (Anselmo hit a bare refusal linking a sub-component); None when
    the type has no roles, the account holds one, or either side couldn't be
    read. ``record`` = the type record when the page already fetched it."""
    try:
        if record is None:
            record = api.get_component_type(ptid).get("data") or {}
        need = record.get("roles") if isinstance(record, dict) else None
    except Exception as e:
        logger.warning("type roles for %s failed: %s", ptid, e)
        return None
    if not isinstance(need, list):
        return None
    need = [r for r in need if isinstance(r, dict) and r.get("id") is not None]
    mine = _my_roles(request, inst, api)
    # #259 (Chao 2026-12-07): an account limited to production plans and tables
    # (settings.PLANS_ONLY_USERS) gets the gate whatever it holds — the HWDB client
    # refuses its other writes (FnalDbApiClient._guard); ``plans_only`` is for the banner
    if plans_only(request.user.get_username()):
        return {"required": [str(r.get("name") or r["id"]) for r in need],
                "mine": [r["name"] for r in mine or []], "plans_only": True}
    # Chao 2026-09-29: an EMPTY list is not "anyone" — HWDB refused a
    # specifications PATCH on Anselmo's role-less type with "Not authorized"
    # while the same write went through on types listing a role the account
    # holds. ``required`` is then [] and the pages say the type needs roles.
    if mine is None or (need and {r["id"] for r in mine} & {r["id"] for r in need}):
        return None
    # a miss re-reads whoami once — the cached list may predate a grant;
    # misses are rare, so the extra call costs nothing on the common path
    mine = _my_roles(request, inst, api, refresh=True)
    if mine is None or (need and {r["id"] for r in mine} & {r["id"] for r in need}):
        return None
    return {"required": [str(r.get("name") or r["id"]) for r in need],
            "mine": [r["name"] for r in mine]}


def _production_gate(request, inst, api, ptid) -> dict | None:
    """Chao 2026-12-05: a production table is its coordinators' — the plan
    and the typed numbers of a type, a table's component list and its
    Resources columns are saved only by an account holding one of the
    type's ``-coordinator`` roles (the Roles page puts a table's role on
    every type it lists). ``_type_role_gate``'s answer for those pages:
    ``{"required": [the type's coordinator roles], "mine": [names]}`` when
    the account holds none — ``required`` empty when the type lists none —
    and None when it holds one or either side could not be read."""
    try:
        need = (api.get_component_type(ptid).get("data") or {}).get("roles")
    except Exception as e:
        logger.warning("type roles for %s failed: %s", ptid, e)
        return None
    if not isinstance(need, list):
        return None
    need = [r for r in need if isinstance(r, dict) and r.get("id") is not None and is_coordinator(r.get("name"))]
    mine = _my_roles(request, inst, api)
    if mine is None or {r["id"] for r in mine} & {r["id"] for r in need}:
        return None
    mine = _my_roles(request, inst, api, refresh=True)   # the cached list may predate a grant
    if mine is None or {r["id"] for r in mine} & {r["id"] for r in need}:
        return None
    return {"required": [str(r["name"]) for r in need], "mine": [r["name"] for r in mine]}


def _put_type_positions(request, api, part_type_id, connectors, ok_msg):
    """PUT the type's complete position set ``{position: [type ids]}`` through
    the v2 connectors endpoint (#210 — the v1 envelope PATCH refuses a type
    once a position accepts several types) and flash the outcome — HWDB
    refusals (e.g. touching a position a linked item occupies) surface
    verbatim."""
    try:
        body = api.put_component_type_connectors(part_type_id, connectors)
        ok, detail = body.get("status") == "OK", body.get("data")
    except requests.RequestException as e:
        ok, detail = False, _hwdb_error_detail(e)
    if ok:
        messages.success(request, ok_msg)
    else:
        messages.error(request, f"HWDB rejected the type update — {detail}")


def _child_type_ids(text: str) -> list[str]:
    """The accepting type ids typed into a position form, upper-cased and
    deduped in order — several, comma-separated, make a position that takes
    any of them (#210). Empty when any entry isn't a component-type id."""
    ids = list(dict.fromkeys(t.upper() for t in re.split(r"[\s,]+", (text or "").strip()) if t))
    return ids if ids and all(re.fullmatch(r"[A-Z]\d{11}", t) for t in ids) else []


_CHILD_TYPE_RULE = "isn’t a component-type id (or a comma-separated list of them)."


def _find_part_type_id(body, exclude: str):
    """Dig the new type's part_type_id out of the create response — the
    OpenAPI spec leaves the response shape undocumented, so search any
    nesting for a plausible id that isn't the source type's."""
    if isinstance(body, str):
        m = re.search(r"\b[A-Z]\d{11}\b", body)
        return m.group(0) if m and m.group(0) != exclude else None
    if isinstance(body, dict):
        for key in ("part_type_id", "data"):
            found = _find_part_type_id(body.get(key), exclude)
            if found:
                return found
    return None


def _clone_box_type(request, api, inst, part_type_id, record, connectors, page_url):
    """The clone flow (issue #69): POST a new component type under the SAME
    subsystem with the source's connectors, then (create can't carry them)
    PATCH the source's datasheet / manufacturers / roles onto it, and give
    it a mirror leaf so the tree shows it without a full hierarchy sync.
    A position accepting several types (#210) rides on neither v1 call —
    it is merged in through the v2 connectors endpoint after the spec copy.
    No official client exercises the create endpoint — errors are surfaced
    verbatim so a schema surprise explains itself."""
    new_name = (request.POST.get("new_name") or "").strip()
    comments = (request.POST.get("comments") or "").strip()
    m = re.match(r"^([A-Z])(\d{3})(\d{3})", part_type_id)
    if not 1 <= len(new_name) <= 100:
        messages.error(request, "Give the new type a name (up to 100 characters).")
        return redirect(page_url)
    if not m:
        messages.error(request, f"Can’t decode system/subsystem from {part_type_id}.")
        return redirect(page_url)

    # HWDB lets the caller assign the type's numeric id explicitly;
    # component_type_id is required even on a create (live-probed
    # 2026-07-13). Blank → 0, hopefully "assign one for me".
    try:
        type_number = int(request.POST.get("type_number") or "0")
    except ValueError:
        messages.error(request, "Numeric type id must be a number (or blank).")
        return redirect(page_url)
    multi = {p: parts.accepted_types(v) for p, v in connectors.items()
             if len(parts.accepted_types(v)) > 1}
    payload = {"component_type_id": type_number,
               "name": new_name,
               "category": record.get("category") or "generic",
               "comments": comments,
               "connectors": {p: v for p, v in connectors.items() if p not in multi}}
    try:
        body = api.post_component_type(m.group(1), int(m.group(2)), int(m.group(3)), payload)
        ok, detail = body.get("status") == "OK", body.get("data")
    except requests.RequestException as e:
        ok, detail = False, _hwdb_error_detail(e)
    if not ok:
        messages.error(request, f"HWDB rejected the new type — {detail}")
        return redirect(page_url)

    new_ptid = _find_part_type_id(body, exclude=part_type_id)
    if not new_ptid:
        messages.success(
            request, f"“{new_name}” created, but HWDB didn’t return its id — find it "
                     "via a hierarchy sync; the source spec was NOT copied onto it.")
        return redirect(page_url)

    # Copy what the create endpoint can't carry: datasheet, manufacturers, roles.
    warn = ""
    src = _type_patch_envelope(record, {})
    if src["properties"]["specifications"]["datasheet"] or src["manufacturers"] or src["roles"]:
        try:
            new_record = api.get_component_type(new_ptid).get("data") or {}
            env = _type_patch_envelope(new_record, dict(new_record.get("connectors") or {}))
            env.update({"properties": src["properties"],
                        "manufacturers": src["manufacturers"],
                        "roles": src["roles"]})
            body = api.patch_component_type(new_ptid, env)
            if body.get("status") != "OK":
                warn = f" (spec copy failed: {body.get('data') or body})"
        except requests.RequestException as e:
            warn = f" (spec copy failed: {_hwdb_error_detail(e)})"
    if multi:
        try:
            body = api.patch_component_type_connectors(new_ptid, multi)
            if body.get("status") != "OK":
                warn += f" (subcomponents {', '.join(sorted(multi))} not copied: {body.get('data') or body})"
        except requests.RequestException as e:
            warn += f" (subcomponents {', '.join(sorted(multi))} not copied: {_hwdb_error_detail(e)})"

    leaf = HierarchyNode.for_instance(inst).filter(
        level=HierarchyNode.LEVEL_TYPE, part_type_id=part_type_id).first()
    if leaf:  # a sibling mirror leaf, so the tree shows the type right away
        HierarchyNode.objects.update_or_create(
            instance=inst, level=HierarchyNode.LEVEL_TYPE, part_type_id=new_ptid,
            defaults={"parent": leaf.parent, "project": leaf.project,
                      "system_id": leaf.system_id, "system_name": leaf.system_name,
                      "subsystem_id": leaf.subsystem_id,
                      "subsystem_name": leaf.subsystem_name,
                      "name": new_name,
                      "full_name": (leaf.full_name.rsplit(".", 1)[0] + "." + new_name
                                    if "." in leaf.full_name else new_name)})

    messages.success(request, f"Created “{new_name}” as {new_ptid} with "
                              f"{len(connectors)} position(s).{warn}")
    if curation.is_shipping_type(inst, new_ptid):
        return redirect(_rev(request, "explore:box_type", args=[new_ptid]))
    messages.warning(
        request, f"{new_ptid} isn’t a shipping type yet — use “Add to Shipments” on its "
                 "type page (or curation.yaml’s shipping_types) to enable box workflows on it.")
    return redirect(page_url)


@login_not_required
@fnal_login_required
def explore_box_type_view(request, part_type_id):
    """Edit a type's positions (issue #69; any type, not just boxes): add
    connector slots (one name as typed, or a numbered batch), rename / retarget /
    delete an existing one, or clone the type. Edits go through the v2
    connectors endpoint as the complete ``{position: [type ids]}`` set
    (#210: a position may accept several types, listed comma-separated on
    the page; the v1 envelope PATCH refuses such a type). HWDB forbids
    deleting or renaming a position that a linked item occupies; those
    refusals surface verbatim.
    Architects only (the FNAL UI remains the sanctioned authoring route;
    this page covers touch-ups like fixing a freshly cloned type). The
    packing pages read connectors live, so changes show up immediately.
    """
    inst = instance_of(request)
    if inst not in settings.HWDB_WRITE_INSTANCES:
        return HttpResponseForbidden("Editing subcomponents is not enabled here.")
    page_url = _rev(request, "explore:box_type", args=[part_type_id])
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        link = reverse("hwdb:link")
        return redirect(f"{link}?{urlencode({'next': page_url, 'reason': 'expired'})}")
    except FnalUnavailable:
        messages.error(request, FNAL_UNAVAILABLE)
        return redirect(_rev(request, "explore:home"))
    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)
    # Hajime 2026-09-22: editing a type's positions needs the HWDB
    # administrator flag, creating a type (the clone) the architect flag.
    can_edit, can_clone = _is_admin(request, inst, api), _is_architect(request, inst, api)
    if not (can_edit or can_clone):
        return HttpResponseForbidden(
            "Editing component types needs the HWDB administrator flag (subcomponents) "
            "or the architect flag (cloning).")

    try:
        record = api.get_component_type(part_type_id).get("data") or {}
    except requests.RequestException as e:
        messages.error(request, f"Couldn’t read the type from HWDB — {_hwdb_error_detail(e)}")
        return redirect(_rev(request, "explore:home"))
    connectors = dict(record.get("connectors") or {})
    accepts = {p: parts.accepted_types(v) for p, v in connectors.items()}   # the set a PUT sends
    name_pattern, name_rule = _position_name(record.get("category") or "")
    name_refused = f"Subcomponent names: {name_rule}, up to 40 characters."

    if request.method == "POST" and (request.POST.get("action") or "extend") == "clone":
        if not can_clone:
            return HttpResponseForbidden("Creating a component type needs the HWDB architect flag.")
        return _clone_box_type(request, api, inst, part_type_id, record,
                               connectors, page_url)
    if request.method == "POST" and not can_edit:
        return HttpResponseForbidden("Editing a type's subcomponents needs the HWDB administrator flag.")

    if request.method == "POST" and request.POST.get("action") == "edit":
        pos = request.POST.get("position") or ""
        new_name = (request.POST.get("new_name") or "").strip()
        child = _child_type_ids(request.POST.get("child_type"))
        if pos not in accepts:
            messages.error(request, f"Subcomponent “{pos}” isn’t on the type — reload the page.")
        elif request.POST.get("op") == "delete":
            rest = {k: v for k, v in accepts.items() if k != pos}
            _put_type_positions(request, api, part_type_id, rest, f"Deleted subcomponent {pos}.")
        elif new_name != pos and not re.fullmatch(name_pattern, new_name):
            messages.error(request, name_refused)   # a name already on the type is HWDB's own, kept as it is
        elif not child:
            messages.error(request, f"“{(request.POST.get('child_type') or '').strip()}” {_CHILD_TYPE_RULE}")
        elif new_name != pos and new_name in accepts:
            messages.error(request, f"The type already has a subcomponent named “{new_name}”.")
        elif new_name == pos and child == accepts[pos]:
            messages.success(request, "Nothing to change.")
        else:
            updated = {(new_name if k == pos else k): (child if k == pos else v)
                       for k, v in accepts.items()}
            _put_type_positions(request, api, part_type_id, updated,
                                f"Subcomponent {pos} is now {new_name}, accepting {', '.join(child)}.")
        return redirect(page_url)

    if request.method == "POST":
        # Hajime 2026-11-03 (#209): one position takes the name exactly as
        # typed — "H2 Type" is "H2 Type", not "H2 Type1"; only a batch
        # numbers on. A name the type already has is refused, not renumbered.
        name = (request.POST.get("name") or "").strip()
        child = _child_type_ids(request.POST.get("child_type"))
        try:
            count = int(request.POST.get("count") or "0")
        except ValueError:
            count = 0
        if not re.fullmatch(name_pattern, name):
            messages.error(request, name_refused)
        elif not 1 <= count <= 200:
            messages.error(request, "Count must be between 1 and 200.")
        elif not child:
            messages.error(request, f"“{(request.POST.get('child_type') or '').strip()}” {_CHILD_TYPE_RULE}")
        elif count == 1 and name in accepts:
            messages.error(request, f"The type already has a subcomponent named “{name}”.")
        else:
            new_names = [name] if count == 1 else _next_position_names(accepts, name, count)
            kinds = ", ".join(child)
            _put_type_positions(
                request, api, part_type_id,
                {**accepts, **{n: child for n in new_names}},
                f"Added subcomponent {name} accepting {kinds}." if count == 1 else
                f"Added {count} subcomponents {new_names[0]}…{new_names[-1]} accepting {kinds}.")
        return redirect(page_url)

    # Names for the accepted child types, from the mirror where known.
    child_ids = sorted(parts.child_types(connectors))
    child_names = dict(HierarchyNode.for_instance(inst)
                       .filter(level=HierarchyNode.LEVEL_TYPE, part_type_id__in=child_ids)
                       .values_list("part_type_id", "name"))
    leaf = HierarchyNode.for_instance(inst).filter(
        level=HierarchyNode.LEVEL_TYPE, part_type_id=part_type_id).first()
    return render(request, "explore/box_type.html", {
        "active_nav": "shipments" if curation.is_shipping_type(inst, part_type_id) else "hardware",
        "sidebar": navigation.sidebar_tree(inst, {}),
        "part_type_id": part_type_id,
        "type_name": (leaf.name if leaf else record.get("full_name")) or part_type_id,
        "positions": sorted(
            ({"name": pos, "child": ", ".join(types),
              "kept": not re.fullmatch(name_pattern, pos),   # an older name the rule would refuse: no pattern on its box
              "child_name": ", ".join(n for n in (child_names.get(t, "") for t in types) if n)}
             for pos, types in accepts.items()), key=lambda p: natural_key(p["name"])),
        "child_options": [{"id": c, "name": child_names.get(c, "")} for c in child_ids],
        "position_names": sorted(connectors, key=natural_key),
        "name_pattern": name_pattern, "name_rule": name_rule,
        "leaf_path": navigation.leaf_path_for(inst, part_type_id) if leaf else None,
        "can_edit": can_edit, "can_clone": can_clone,
    })


def _whoami_context(api) -> tuple[str, set, dict]:
    """(full name, role-id set, role-id→name map) for the calling user —
    best-effort; empty values just mean role-gated rows stay locked."""
    full_name, role_ids, role_names = "", set(), {}
    try:
        who = api.whoami().get("data") or {}
        full_name = who.get("full_name") or who.get("username") or ""
        role_ids = {r["id"] for r in who.get("roles") or []
                    if isinstance(r, dict) and r.get("id") is not None}
    except Exception as e:
        logger.warning("whoami failed: %s", e)
    try:
        role_names = {r["id"]: r["name"] for r in (api.get_roles().get("data") or [])
                      if isinstance(r, dict) and r.get("id") is not None}
    except Exception as e:
        logger.warning("roles fetch failed: %s", e)
    return full_name, role_ids, role_names


def _ensure_test_type(api, ptid, name: str, comments: str) -> str | None:
    """The type must define the test type before a record can post — the
    Dashboard has them created by hand per component type; auto-create on
    first use instead (Hajime's ES review, 2026-07-17). A failed listing is
    non-fatal (proceed and let post_test surface the real error); a failed
    creation is returned."""
    try:
        rows = api.get_test_types(ptid).get("data") or []
        if any(isinstance(r, dict) and r.get("name") == name for r in rows):
            return None
    except Exception as e:
        logger.warning("test-type listing for %s failed: %s", ptid, e)
        return None
    try:
        # TestTypeIn per the HWDB OpenAPI spec (v2.27.0RC): name +
        # specifications + component_type echo, nothing else allowed.
        body = api.post_test_type(ptid, {
            "name": name,
            "comments": comments,
            "specifications": {},
            "component_type": {"part_type_id": ptid},
        })
    except requests.RequestException as e:
        return _hwdb_error_detail(e)
    return None if body.get("status") == "OK" else str(body.get("data") or body)


def _ensure_es_test_type(api, ptid) -> str | None:
    """Every ES post funnels through ``_post_es`` → here, once per write."""
    return _ensure_test_type(
        api, ptid, "ES",
        "Executive Summary signatures (auto-created by HWDB Explorer)")


def _post_es(api, part_id, es_list, todos, comments,
             comments_log=None, sub_es=None, plot_fields=None) -> str | None:
    """Post the consolidated ES test record; returns an error string or None."""
    err = _ensure_es_test_type(api, part_id.rsplit("-", 1)[0])
    if err:
        return f"couldn’t create the “ES” test type — {err}"
    try:
        body = api.post_test(part_id, execsummary.es_test_payload(
            es_list, todos, comments, comments_log=comments_log, sub_es=sub_es,
            plot_fields=plot_fields))
    except requests.RequestException as e:
        return _hwdb_error_detail(e)
    return None if body.get("status") == "OK" else str(body.get("data") or body)


def _handle_plot_upload(request, api, part_id, plot) -> None:
    """Validate and post one manually-uploaded plot image (ESPlot_* on the
    item, newest wins the slot); outcome lands in messages — the caller
    redirects."""
    img = request.FILES.get("plot_image")
    ext = img.name.rsplit(".", 1)[-1].lower() if img and "." in img.name else ""
    if plot is None or img is None or ext not in ("png", "jpg", "jpeg", "gif"):
        messages.error(request, "Pick a PNG/JPG/GIF image for a configured plot.")
        return
    if img.size > 10 * 1024 * 1024:
        messages.error(request, "That image is over 10 MB — too large for a plot.")
        return
    name = (execsummary.plot_upload_prefix(part_id, plot)
            + f"{timezone.now():{execsummary.FILENAME_TS_FMT}}.{ext}")
    try:
        body = api.post_component_image(
            part_id, img, name, comments=f"ES plot upload: {plot['title']}")
    except requests.RequestException as e:
        messages.error(request, f"HWDB rejected the plot image — {_hwdb_error_detail(e)}")
        return
    if body.get("status") != "OK":
        messages.error(request, f"HWDB rejected the plot image — {body.get('data') or body}")
        return
    messages.success(request, f"Plot image posted as {name} — it now fills "
                              f"the “{plot['title']}” slot.")


@login_not_required
@fnal_login_required
def explore_es_plot_view(request, part_id, index):
    """One plot slot's entry page (#85): the current image, the upload
    control, the manual fields as inputs, and the auto (data_path/item_path)
    fields read-only with their live values. This is most consortia's
    entry path — scripting a QC test-record upload is the barrier a web
    form doesn't have. Manual values are stored in the ES test record
    (append-only, so every edit is a preserved version)."""
    inst = instance_of(request)
    page_url = _rev(request, "explore:es_plot", args=[part_id, index])
    es_url = _rev(request, "explore:exec_summary", args=[part_id])
    if inst not in settings.HWDB_WRITE_INSTANCES:
        return HttpResponseForbidden("Executive summaries are not enabled here.")
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        link = reverse("hwdb:link")
        return redirect(f"{link}?{urlencode({'next': page_url, 'reason': 'expired'})}")
    except FnalUnavailable:
        messages.error(request, FNAL_UNAVAILABLE)
        return redirect(es_url)
    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)
    cfg, _msg = execsummary.load_config(api, part_id.rsplit("-", 1)[0])
    plot = next((p for p in (cfg["plots"] if cfg else [])
                 if p["index"] == index), None)
    if plot is None:
        raise Http404("No such plot slot.")

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "upload_plot":
            _handle_plot_upload(request, api, part_id, plot)
            return redirect(page_url)
        if action == "save_fields":
            (es_list, saved_todos, comments_log, saved_sub_es,
             plot_fields) = execsummary.fetch_es_state(api, part_id)
            values = {f["label"]: request.POST.get(f"field:{f['label']}") or ""
                      for f in plot["fields"]
                      if not f["data_path"] and not f["item_path"]}
            err = _post_es(api, part_id, es_list, saved_todos,
                           f"ES plot fields updated: {plot['title']}",
                           comments_log=comments_log, sub_es=saved_sub_es,
                           plot_fields=execsummary.set_plot_fields(
                               plot_fields, plot["slug"], values))
            if err:
                messages.error(request, f"HWDB rejected the field values — {err}")
            else:
                messages.success(request, f"Field values saved for “{plot['title']}”.")
            return redirect(page_url)
        messages.error(request, "Unknown action.")
        return redirect(page_url)

    *_rest, plot_fields = execsummary.fetch_es_state(api, part_id)
    blk = execsummary.resolve_plots(
        api, {"plots": [plot]}, part_id, _children_of(api),
        _safe_get_data(api.get_images, part_id), plot_fields=plot_fields)[0]
    return render(request, "explore/es_plot.html", {
        "active_nav": "shipments",
        "sidebar": navigation.sidebar_tree(inst, {}),
        "part_id": part_id,
        "b": blk,
    })


def _checklist_photos(request, api, part_id, name, schema, prev_td, data, skip=()) -> str | None:
    """Upload the form's photos ahead of the test record (the iPad's
    ordering — the record references their image_ids); a slot without a new
    file keeps the previous submission's reference — except in a section
    named in ``skip`` (#216: an unpicked variant's). Returns an error string
    or None; already-posted photos stay on the item either way (HWDB is
    append-only)."""
    prev = (prev_td or {}).get("DATA")
    prev = prev if isinstance(prev, dict) else {}
    for title, f in checklistforms.leaf_fields(schema):
        if f["type"] != "photo" or title in skip:
            continue
        img = request.FILES.get(f["key"])
        note = (request.POST.get(f["key"] + "-note") or "").strip()   # #128
        ref = None
        if img:
            ext = img.name.rsplit(".", 1)[-1].lower() if "." in img.name else ""
            if ext not in ("png", "jpg", "jpeg", "gif"):
                return f"“{f['label']}”: pick a PNG/JPG/GIF image."
            if img.size > 10 * 1024 * 1024:
                return f"“{f['label']}”: that image is over 10 MB."
            fname = (f"CLPhoto_{part_id}_{name}_{f['key']}_"
                     f"{timezone.now():{execsummary.FILENAME_TS_FMT}}.{ext}")
            try:
                body = api.post_component_image(
                    part_id, img, fname,
                    comments=note or f"Checklist “{schema['name']}”: {f['label']}")
            except requests.RequestException as e:
                return _mark(f"HWDB rejected “{f['label']}” — {_hwdb_error_detail(e)}", e)
            if body.get("status") != "OK":
                return f"HWDB rejected “{f['label']}” — {body.get('data') or body}"
            ref = {"image_id": str(body.get("image_id") or ""),
                   "image_name": fname}
        else:
            sec = prev.get(title)
            old = sec.get(f["label"]) if isinstance(sec, dict) else None
            if isinstance(old, dict) and old.get("image_id"):
                ref = dict(old)
        if ref:
            # the comment lives in the record (an edit without a new file
            # can't reach the HWDB image — those are immutable)
            if note:
                ref["comment"] = note
            else:
                ref.pop("comment", None)
            data.setdefault(title, {})[f["label"]] = ref
    return None


def _patch_spec_data(api, part_id, values: dict, owned=()) -> str | None:
    """Write ``{section: {label: value}}`` into the item's latest
    specifications DATA and PATCH — the shipping checklist's envelope (#96).
    DATA keys in ``owned`` are replaced wholesale (stale labels/sections go),
    the rest survive; a no-change outcome skips the PATCH. Error or None."""
    try:
        item = api.get_component(part_id).get("data") or {}
    except requests.RequestException as e:
        return _hwdb_error_detail(e)
    specs_list = item.get("specifications") or [{}]
    specs = specs_list[-1] if isinstance(specs_list[-1], dict) else {}
    old = specs.get("DATA") if isinstance(specs.get("DATA"), dict) else {}
    new = {k: v for k, v in old.items() if k not in owned}
    new.update(values)
    if new == old:
        return None
    specs["DATA"] = new
    manufacturer = item.get("manufacturer")
    try:
        body = api.patch_component(part_id, {
            "part_id": part_id,
            "comments": item.get("comments"),
            "manufacturer": {"id": manufacturer["id"]} if manufacturer else None,
            "serial_number": item.get("serial_number"),
            "specifications": specs,
        })
    except requests.RequestException as e:
        return _hwdb_error_detail(e)
    return None if body.get("status") == "OK" else str(body.get("data") or body)


def _mirror_positions(inst, part_id, current: dict) -> None:
    """After a subcomponent PATCH, stamp the members' parent in the item
    mirror right away (as the packing page does via ``refresh_box``) so the
    pick lists (#134) and the packing page stop offering them."""
    _mirror_box_parent(inst, part_id, [{"part_id": v} for v in current.values() if v])


def _checklist_link(api, inst, part_id, pid: str, position: str) -> str | None:
    """Link a scanned child into this item's subcomponents (#96): the named
    functional position, or the first free one matching the child's type.
    HWDB wants the COMPLETE positions dict. Error or None; a child already
    sitting in the right place is a no-op success."""
    ptid = part_id.rsplit("-", 1)[0]
    try:
        connectors = _box_connectors(api, ptid)
        occupants = {(m.get("functional_position") or ""): m.get("part_id")
                     for m in (api.get_subcomponents(part_id).get("data") or [])
                     if isinstance(m, dict)}
    except requests.RequestException as e:
        return _hwdb_error_detail(e)
    except Exception as e:
        return f"couldn’t read the item’s positions — {e}"
    current = {pos: occupants.get(pos) for pos in connectors}
    if pid in current.values():
        return None                      # already linked — nothing to do
    ctid = pid.rsplit("-", 1)[0]
    if position:
        if position not in current:
            return f"this type has no “{position}” position."
        takes = parts.accepted_types(connectors.get(position))
        if takes and ctid not in takes:
            return f"position “{position}” expects {' or '.join(takes)} items, not {ctid}."
        if current[position] and current[position] != pid:
            return (f"position “{position}” already holds "
                    f"{current[position]} — unlink it first.")
        pos = position
    else:
        free = [p for p in sorted(current, key=natural_key)
                if current[p] is None and ctid in parts.accepted_types(connectors.get(p))]
        if not free:
            return f"no free position for {ctid} items."
        pos = free[0]
    current[pos] = pid
    try:
        body = api.patch_subcomponents(part_id, {
            "component": {"part_id": part_id}, "subcomponents": current})
    except requests.RequestException as e:
        return _hwdb_error_detail(e)
    if body.get("status") != "OK":
        return str(body.get("data") or body)
    _mirror_positions(inst, part_id, current)
    return None


def _checklist_link_map(api, inst, part_id, slots: dict) -> str | None:
    """#133: place an imagemap's scanned items ``{slot label: PID}`` (any
    hardware — boards, cables, sensors) into this item's subcomponents with
    ONE read and ONE PATCH (a CRP drawing has many slots). A slot named like
    one of the type's positions goes there; any other slot takes the first
    free position for the scanned item's type. Items already sitting
    somewhere are left alone. Error or None."""
    ptid = part_id.rsplit("-", 1)[0]
    try:
        connectors = _box_connectors(api, ptid)
        occupants = {(m.get("functional_position") or ""): m.get("part_id")
                     for m in (api.get_subcomponents(part_id).get("data") or [])
                     if isinstance(m, dict)}
    except requests.RequestException as e:
        return _hwdb_error_detail(e)
    except Exception as e:
        return f"couldn’t read the item’s positions — {e}"
    current = {pos: occupants.get(pos) for pos in connectors}
    changed = False
    for label, pid in slots.items():
        if pid in current.values():
            continue                       # already linked
        ctid = pid.rsplit("-", 1)[0]
        if label in current:
            takes = parts.accepted_types(connectors.get(label))
            if takes and ctid not in takes:
                return f"slot “{label}”: expects {' or '.join(takes)} items, not {ctid}."
            if current[label]:
                return (f"slot “{label}”: position already holds "
                        f"{current[label]} — unlink it first.")
            pos = label
        else:
            free = [p for p in sorted(current, key=natural_key)
                    if current[p] is None and ctid in parts.accepted_types(connectors.get(p))]
            if not free:
                return f"slot “{label}”: no free position for {ctid} items."
            pos = free[0]
        current[pos] = pid
        changed = True
    if not changed:
        return None
    try:
        body = api.patch_subcomponents(part_id, {
            "component": {"part_id": part_id}, "subcomponents": current})
    except requests.RequestException as e:
        return _hwdb_error_detail(e)
    if body.get("status") != "OK":
        return str(body.get("data") or body)
    _mirror_positions(inst, part_id, current)
    return None


def _link_target(api, part_id: str, into: str) -> tuple[str | None, str | None]:
    """#153: where a linking table's items go — this item, or with ``into``
    the sub-assembly sitting in that position of it (a PDS module's
    supercell). ``(target pid, error)``."""
    if not into:
        return part_id, None
    try:
        occupants = {(m.get("functional_position") or ""): m.get("part_id")
                     for m in (api.get_subcomponents(part_id).get("data") or [])
                     if isinstance(m, dict)}
    except requests.RequestException as e:
        return None, _hwdb_error_detail(e)
    target = occupants.get(into)
    if not target:
        return None, f"position “{into}” of {part_id} is empty — link the sub-assembly there first."
    return target, None


def _default_table_types(api, ptid: str, schema: dict) -> None:
    """#153: a linking table with no ``type_id`` takes the one type the
    target's positions accept (Chao 2026-09-18: default to the type at
    hand) — the item's own positions, or those of the sub-assembly type
    sitting in ``into``. Several types, or none, leave it blank (PIDs
    only). Stamped on the loaded schema, so rendering, serial lookup and
    submit all see it."""
    tables = [f for _t, f in checklistforms.leaf_fields(schema)
              if f.get("link") and not f.get("type_id")]
    if not tables:
        return
    try:
        connectors = _box_connectors(api, ptid)
        for f in tables:
            into = f.get("into") or ""
            if into:
                child = parts.accepted_types(connectors.get(into))
                accepted = parts.child_types(_box_connectors(api, child[0])) if len(child) == 1 else set()
            else:
                accepted = parts.child_types(connectors)
            if len(accepted) == 1:
                f["type_id"] = accepted.pop()
    except Exception as e:
        logger.info("linking-table default type for %s failed: %s", ptid, e)


def _stamp_plans(api, part_id: str, schema: dict) -> None:
    """#185 (Anselmo): a linking table / image map with ``expect`` takes
    the pre-assigned items ``{position: PID}`` from the link target's
    specifications DATA under that key — the item itself, or the
    sub-assembly in ``into`` — stamped as ``planned`` on the loaded schema
    (parse, rendering and the page's paint all read it). No plan there, an
    empty position, a read failure: nothing stamped, the field links as
    it always did."""
    for _t, f in checklistforms.leaf_fields(schema):
        if not f.get("expect"):
            continue
        target, err = _link_target(api, part_id, f.get("into") or "")
        if err or not target:
            continue
        plan = _read_plan(api, target, f["expect"])
        f["plan_target"] = target
        if not plan:
            continue
        f["planned"] = plan
        f["plan_json"] = json.dumps(plan, sort_keys=True)
        # the planned items already sitting in the target: the page fills
        # their cells as linked, so nobody scans what is in place
        try:
            occ = {str(m.get("part_id") or "").upper(): str(m.get("functional_position") or "")
                   for m in (api.get_subcomponents(target).get("data") or []) if isinstance(m, dict)}
        except Exception as e:
            logger.info("occupants of %s failed: %s", target, e)
            occ = {}
        linked = {pid: occ[pid] for pid in plan.values() if pid in occ}
        if linked:
            f["plan_linked"] = linked
            f["plan_linked_json"] = json.dumps(linked, sort_keys=True)


def _read_plan(api, target: str, key: str) -> dict:
    """#185: the pre-assigned items ``{position: PID}`` under ``key`` of
    ``target``'s specifications DATA — {} when there are none, or the read
    fails."""
    try:
        item = api.get_component(target).get("data") or {}
    except Exception as e:
        logger.info("plan for %s failed: %s", target, e)
        return {}
    specs = item.get("specifications") or [{}]
    specs = specs[-1] if isinstance(specs[-1], dict) else {}
    data = specs.get("DATA") if isinstance(specs.get("DATA"), dict) else {}
    plan = data.get(key)
    if not isinstance(plan, dict):
        return {}
    return {str(k): str(v).strip().upper() for k, v in plan.items()
            if isinstance(v, str) and checklistforms._PID_SHAPE.fullmatch(v.strip())}


def _plan_slots(label: str, pids: list[str], plan: dict | None) -> dict:
    """#185: a linking table's PIDs as link-map slots — a pre-assigned item
    is keyed by its planned position (so it links THERE, whatever the scan
    order), any other by its cell number (first free position)."""
    where = {pid: pos for pos, pid in (plan or {}).items()}
    return {where.get(pid, f"{label} #{i + 1}"): pid for i, pid in enumerate(pids)}


def _plan_positions(api, target: str, slots: dict) -> tuple[dict | None, str | None]:
    """#185: where each pre-assigned item ``{slot label: PID}`` would go on
    ``target`` — the link rule (a slot named like a position goes there,
    any other takes the first free position for its type), nothing
    written. ``({position: PID}, error)``: an occupied position, a type
    the position won't take, no room, or a PID planned twice is an error."""
    try:
        connectors = _box_connectors(api, target.rsplit("-", 1)[0])
        occupants = {(m.get("functional_position") or ""): m.get("part_id")
                     for m in (api.get_subcomponents(target).get("data") or [])
                     if isinstance(m, dict)}
    except requests.RequestException as e:
        return None, _hwdb_error_detail(e)
    except Exception as e:
        return None, f"couldn’t read the item’s positions — {e}"
    current = {pos: occupants.get(pos) for pos in connectors}
    plan = {}
    for label, pid in slots.items():
        ctid = pid.rsplit("-", 1)[0]
        if pid in plan.values():
            return None, f"{pid} is listed twice."
        if label in current:
            takes = parts.accepted_types(connectors.get(label))
            if takes and ctid not in takes:
                return None, f"slot “{label}”: expects {' or '.join(takes)} items, not {ctid}."
            if current[label] and current[label] != pid:
                return None, f"slot “{label}”: position already holds {current[label]}."
            pos = label
        else:
            free = [p for p in sorted(current, key=natural_key)
                    if current[p] is None and p not in plan and ctid in parts.accepted_types(connectors.get(p))]
            if not free:
                return None, f"no free position for {ctid} items."
            pos = free[0]
        plan[pos] = pid
    return plan, None


def _link_block(api, inst, pid: str) -> str:
    """#153: why HWDB would refuse to link ``pid`` — unknown to HWDB, or a
    status outside the four linkable ones — or "" when nothing stands in
    the way. The mirror's status when it has the item, else one HWDB read."""
    row = HwdbComponentEvent.for_instance(inst).filter(part_id=pid).values("status_id", "status").first()
    if row is None:
        try:
            status = (api.get_component(pid).get("data") or {}).get("status")
        except requests.HTTPError as e:
            if getattr(e.response, "status_code", None) == 404:
                return "unknown to HWDB"
            raise
        sid = status.get("id") if isinstance(status, dict) else None
        label = parts.normalize_status(status)
    else:
        sid, label = row["status_id"], row["status"] or f"id {row['status_id']}"
    if sid is not None and sid not in parts.PROCEDURE_LINKABLE_STATUS_IDS:
        return f"status “{label}” — HWDB won’t link it"
    return ""


def _table_link_check(api, inst, target: str, values: list[str], type_id: str = "",
                      plan: dict | None = None) -> list[dict]:
    """#153: what "link now" would do with each filled cell of a linking
    table, nothing written — ``[{value, ok, note}]`` in cell order: the
    position the item would take, "already linked", or why not (not a PID
    — a serial number the page couldn't resolve, or one it never tried
    because the table has no ``type_id`` — a duplicate, no free position,
    unknown to HWDB, an unlinkable status). Chao 2026-09-18: a way to see
    the mis-filled cells before linking."""
    connectors = _box_connectors(api, target.rsplit("-", 1)[0])
    occupants = {(m.get("functional_position") or ""): m.get("part_id")
                 for m in (api.get_subcomponents(target).get("data") or [])
                 if isinstance(m, dict)}
    current = {pos: occupants.get(pos) for pos in connectors}
    out, seen = [], set()
    for v in values:
        pid = v.strip().upper()
        ok, note = False, ""
        if not checklistforms._PID_SHAPE.fullmatch(pid):
            note = (f"no item of type {type_id} has this serial number" if type_id
                    else "not a PID — the positions take several types, so without a Type ID on the table serial numbers aren’t looked up")
        elif pid in seen:
            note = "duplicate"
        elif pid in current.values():
            ok, note = True, "already linked"
        else:
            ctid = pid.rsplit("-", 1)[0]
            where = {p: pos for pos, p in (plan or {}).items()}   # #185: planned → its position
            if pid in where:
                free = [where[pid]] if current.get(where[pid]) is None else []
                if not free:
                    note = (f"position {where[pid]} already holds {current.get(where[pid])}" if where[pid] in current
                            else f"planned for “{where[pid]}”, which this type has no position of")
            else:
                free = [p for p in sorted(current, key=natural_key)
                        if current[p] is None and ctid in parts.accepted_types(connectors.get(p))]
                if not free:
                    note = f"no free position for {ctid} items"
            if free:
                note = _link_block(api, inst, pid)
                if not note:
                    current[free[0]] = pid
                    ok, note = True, f"→ {free[0]}"
        seen.add(pid)
        out.append({"value": v, "ok": ok, "note": note})
    return out


def _map_positions(api, inst, part_id) -> list[dict]:
    """The item's positions with their occupants, ``[{position,
    child_type_id, child_type_name, child_types, part_id}]`` name-sorted —
    the imagemap's live contents table (type names from the mirror, id when
    unknown; ``child_types`` = ``[{id, name}]`` per accepted type, #210)."""
    connectors = _box_connectors(api, part_id.rsplit("-", 1)[0])
    occupants = {(m.get("functional_position") or ""): m.get("part_id")
                 for m in (api.get_subcomponents(part_id).get("data") or [])
                 if isinstance(m, dict)}
    names = {n.part_type_id: n.name
             for n in HierarchyNode.for_instance(inst).filter(
                 level=HierarchyNode.LEVEL_TYPE,
                 part_type_id__in=parts.child_types(connectors))}
    out = []
    for p, v in sorted(connectors.items(), key=lambda kv: natural_key(kv[0])):
        types = parts.accepted_types(v)   # #210: several → comma-joined, the page's pick lists take that
        out.append({"position": p, "child_type_id": ",".join(types),
                    "child_type_name": ", ".join(names.get(t, t) for t in types),
                    "child_types": [{"id": t, "name": names.get(t, t)} for t in types],
                    "part_id": occupants.get(p)})
    return out


@login_not_required
@require_http_methods(["GET", "POST"])
def explore_checklist_map_view(request, part_id):
    """#133: the fill page's live sub-component linking for an imagemap
    flagged ``link``. GET → the item's positions and occupants; POST
    ``action=link&slot=<label>&pid=<PID>`` places one scanned item now
    (slot named like a position → there, else first free for its type —
    the submit rule) and ``action=unlink&pid=<PID>`` frees it. Both answer
    with the new state, plus ``error`` when HWDB refused. #153:
    ``action=link_table&pid=…&pid=…[&into=<position>]`` links a table's
    PIDs at once and answers ``{target, linked, error}``. ``?into=<position>``
    on the URL (an assembly field, Chao 2026-09-21) makes the GET and the
    unlink act on the sub-assembly sitting in that position instead."""
    try:
        bearer = mint_for(request)
    except (FnalLinkRequired, FnalUnavailable):
        return JsonResponse({"positions": [], "error": "sign in to HWDB first"}, status=401)
    inst = instance_of(request)
    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer, memo=True)   # #172
    err = None
    intos = [x.strip() for x in request.GET.getlist("into")]
    if request.method == "GET" and len(intos) > 1:
        # #172: one round trip for every list on the page — the item's own
        # positions (into "") and each sub-assembly's; the memo makes the
        # item's sub-components and a shared child type one read each
        lists = []
        for into in intos:
            shown, lerr = _link_target(api, part_id, into) if into else (part_id, None)
            positions = []
            if not lerr:
                try:
                    positions = _map_positions(api, inst, shown)
                except Exception as e:
                    lerr = f"couldn’t read the item’s positions — {e}"
            lists.append({"into": into, "target": shown if not lerr else None, "positions": positions, "error": lerr})
        return JsonResponse({"lists": lists})
    shown = part_id   # the item whose positions are listed
    into = intos[0] if intos else ""
    if into:
        shown, err = _link_target(api, part_id, into)
        if err:
            return JsonResponse({"positions": [], "target": None, "error": err})
    if request.method == "POST":
        action = request.POST.get("action") or ""
        pid = (request.POST.get("pid") or "").strip().upper()
        slot = (request.POST.get("slot") or "").strip()
        if action == "check_table":
            # #153: a linking table's "check" — link now as a dry run, one verdict per filled cell
            values = [v for v in request.POST.getlist("cell") if v.strip()]
            target, err = _link_target(api, part_id, (request.POST.get("into") or "").strip())
            results = []
            if target:
                try:
                    key = (request.POST.get("key") or "").strip()   # #185: a pre-assigned item goes to its planned position
                    results = _table_link_check(api, inst, target, values,
                                                (request.POST.get("type_id") or "").strip().upper(),
                                                _read_plan(api, target, key) if key else None)
                except requests.RequestException as e:
                    err = _hwdb_error_detail(e)
                except Exception as e:
                    err = f"couldn’t read the item’s positions — {e}"
            return JsonResponse({"target": target, "results": results, "error": err})
        if action == "plan":
            # #185: a linking table's / image map's "save plan" — the cells
            # (``pid``, with a map's ``slot`` labels alongside) go into the
            # target's specifications under ``key`` as ``{position: PID}``,
            # replacing the plan there; nothing is linked, no record is made.
            pids = [p.strip().upper() for p in request.POST.getlist("pid")]
            labels = [x.strip() for x in request.POST.getlist("slot")]
            key = (request.POST.get("key") or "").strip() or checklistforms.PLAN_KEY
            slots = {}
            for i, p in enumerate(pids):
                if not p:
                    continue
                if not checklistforms._PID_SHAPE.fullmatch(p):
                    return JsonResponse({"target": None, "plan": None, "error": f"{p} is not a PID."})
                slots[labels[i] if i < len(labels) and labels[i] else f"#{i + 1}"] = p
            target, err = _link_target(api, part_id, (request.POST.get("into") or "").strip())
            plan = None
            if not err and not slots:
                err = "nothing to plan — the cells are empty."
            if not err:
                plan, err = _plan_positions(api, target, slots)
            if not err:
                err = (_ensure_spec_data(request, api, target.rsplit("-", 1)[0])
                       or _patch_spec_data(api, target, {key: plan}, owned={key}))
            return JsonResponse({"target": target, "plan": plan if not err else None, "error": err})
        if action == "link_table":
            # #153: a linking table's "link now" — every PID at once into the
            # item or the sub-assembly in ``into``; answers with what is
            # linked there now so the cells can paint
            pids = [p.strip().upper() for p in request.POST.getlist("pid") if p.strip()]
            target, err = _link_target(api, part_id, (request.POST.get("into") or "").strip())
            if not err and pids:
                key = (request.POST.get("key") or "").strip()   # #185
                err = _checklist_link_map(api, inst, target,
                                          _plan_slots("", pids, _read_plan(api, target, key) if key else None))
            linked = []
            if target:
                try:
                    have = {m.get("part_id") for m in (api.get_subcomponents(target).get("data") or [])
                            if isinstance(m, dict)}
                    linked = [p for p in pids if p in have]
                except requests.RequestException as e:
                    err = err or _hwdb_error_detail(e)
            return JsonResponse({"target": target, "linked": linked, "error": err})
        if not pid:
            err = "nothing scanned in that slot."
        elif action == "link":
            try:
                connectors = _box_connectors(api, part_id.rsplit("-", 1)[0])
            except Exception as e:
                connectors, err = {}, f"couldn’t read the item’s positions — {e}"
            if not err:
                err = _checklist_link(api, inst, part_id, pid, slot if slot in connectors else "")
        elif action == "unlink":
            try:
                state = _map_positions(api, inst, shown)
                pos = next((p["position"] for p in state if p["part_id"] == pid), None)
                if pos is None:
                    err = f"{pid} is not linked here."
                else:
                    after = {**{p["position"]: p["part_id"] for p in state}, pos: None}
                    body = api.patch_subcomponents(shown, {
                        "component": {"part_id": shown}, "subcomponents": after})
                    if body.get("status") != "OK":
                        err = str(body.get("data") or body)
                    else:
                        _mirror_positions(inst, shown, after)
            except requests.RequestException as e:
                err = _hwdb_error_detail(e)
        else:
            err = "unknown action."
    try:
        positions = _map_positions(api, inst, shown)
    except Exception as e:
        return JsonResponse({"positions": [], "target": shown, "error": err or f"couldn’t read the item’s positions — {e}"})
    return JsonResponse({"positions": positions, "target": shown, "error": err})


def _role_names(request, inst, api) -> dict:
    """HWDB's role id → name (``GET roles``), session-cached; empty when the
    listing can't be read — callers fall back to the bare id."""
    key = f"hwdb_role_names_{inst}"
    cached = request.session.get(key)
    if isinstance(cached, dict):
        return {int(k): v for k, v in cached.items()}
    try:
        rows = api.get_roles().get("data")
    except Exception as e:
        logger.warning("roles listing on %s failed: %s", inst, e)
        return {}
    if not isinstance(rows, list):
        return {}
    names = {r["id"]: str(r.get("name") or r["id"]) for r in rows
             if isinstance(r, dict) and isinstance(r.get("id"), int)}
    request.session[key] = {str(k): v for k, v in names.items()}   # JSON session: string keys
    return names


def _schema_role_gate(request, inst, api, schema) -> dict | None:
    """#97's roles, said up front (Chao 2026-09-23: the page showed bare ids
    and only refused at submit): ``{"required": [names], "mine": [names] |
    None, "ok": True | False | None}`` — None ``mine`` / ``ok`` = the
    account's roles couldn't be read. None when the schema names no roles."""
    if not schema["roles"]:
        return None
    names = _role_names(request, inst, api)
    mine = _my_roles(request, inst, api)
    return {"required": [names.get(r) or str(r) for r in schema["roles"]],
            "mine": None if mine is None else [r["name"] for r in mine],
            "ok": None if mine is None else bool({r["id"] for r in mine} & set(schema["roles"]))}


def _checklist_role_gate(request, inst, api, schema) -> str | None:
    """#97: a schema may pin submission to HWDB role ids (the ES signee
    convention); an empty list means anyone. A live whoami — the submit is
    the moment of truth. Error string (roles by name) or None."""
    if not schema["roles"]:
        return None
    try:
        mine = {r.get("id") for r in
                (api.whoami().get("data") or {}).get("roles") or []
                if isinstance(r, dict)}
    except Exception as e:
        return _mark(f"couldn’t verify your HWDB roles — {e}", e)
    if mine & set(schema["roles"]):
        return None
    names = _role_names(request, inst, api)
    return ("your HWDB account lacks the role required to submit this "
            f"checklist (needs one of: {', '.join(names.get(r) or str(r) for r in schema['roles'])})")


def _checklist_item_opts(api, ptid, schema) -> dict:
    """#103: option lists for the Item card — the type's manufacturers and
    the institution list — fetched only for the fields the schema enables."""
    fields = schema.get("item_fields") or []
    opts = {}
    if "manufacturer" in fields:
        try:
            t = api.get_component_type(ptid).get("data") or {}
            opts["manufacturers"] = [{"value": m["id"], "label": m.get("name") or str(m["id"])}
                                     for m in t.get("manufacturers") or []
                                     if isinstance(m, dict) and m.get("id") is not None]
        except Exception as e:
            logger.warning("manufacturers for %s failed: %s", ptid, e)
    if "location" in fields:
        try:
            opts["institutions"] = [{"value": o["id"], "label": o["name"], **o}
                                    for o in _institution_options(api)]
            opts["countries"] = _countries(opts["institutions"])
        except Exception as e:
            logger.warning("institutions failed: %s", e)
    return opts


def _checklist_item(api, part_id, schema) -> dict:
    """The item's current HWDB record for the Item card's prefill (#103) —
    {} when the schema has no item fields or the read fails."""
    if not schema.get("item_fields"):
        return {}
    try:
        return api.get_component(part_id).get("data") or {}
    except Exception as e:
        logger.warning("item record for %s failed: %s", part_id, e)
        return {}


def _checklist_submit(request, api, part_id, name, schema, prev_td,
                      item=None, opts=None) -> str | None:
    """The whole submit pipeline (#95/#96/#103): subcomponent links → item
    PATCH + location (standard HWDB fields) → to_spec fold → photos → test
    record. Returns an error string or None — a ``_HwdbDown`` string when
    HWDB was unreachable (#151)."""
    missing = checklistforms.unchecked_required(schema, request.POST)   # #131
    if missing:
        return "every step must be checked first: " + ", ".join(f"“{m}”" for m in missing)
    inst = instance_of(request)
    shared: dict[str, list[str]] = {}

    def resolve(tid, sn):                              # #149: serial → PID
        pids = _serial_pids(api, inst, tid, sn)
        if len(pids) > 1:
            shared[sn] = pids                          # #168: never pick one silently
        return pids[0] if len(pids) == 1 else None
    data = checklistforms.parse(schema, request.POST, resolve)
    if shared:
        return _shared_serial_error(shared)
    # #216: the variants an exclusive select didn't pick are not this
    # submission's — their inputs sat hidden in the form, prefilled from
    # the last record (Hajime: a PID is of ONE segment type)
    unpicked = checklistforms.exclusive_hidden(schema, request.POST)
    for title in unpicked:
        data.pop(title, None)
    # #248: a detector position is checked before anything is written — a
    # name of the catalogue, of a family taking this item's type, that no
    # other item holds; a blank one leaves the item where it is
    spot = None
    pf = checklistforms.position_field(schema)
    name_at = (data.get(pf[0]) or {}).get(pf[1]["label"]) if pf else None
    if name_at:
        lab = f"“{pf[1]['label']}”"
        spot = _checklist_position(request, inst, part_id)
        if not spot:
            return f"{lab}: no detector position takes this item’s type"
        fam, at, perr = positions.parse(spot["cat"], str(name_at))   # as tolerant as the positions page: spaces, a missing underscore
        if perr or not fam:
            return f"{lab}: {perr or 'not a detector position'}"
        name_at = positions.name_of(spot["cat"], fam, at)
        if name_at not in spot["free"]:
            who = positions.state(spot["cat"], inst, spot["detector"])["held"].get(name_at)
            return f"{lab}: {name_at} " + (f"is held by {who}" if who else "is not a position of this item’s type")
        # an installed item is not moved without being asked (Chao 2026-12-22): the form's own question sets position_move
        if spot["at"] and name_at != spot["at"] and request.POST.get("position_move") != "1":
            return f"{lab}: this item is installed at {spot['at']} — moving it to {name_at} has to be confirmed"
        data[pf[0]][pf[1]["label"]] = name_at
    # #103: the Item card — one PATCH for the changed standard fields, a
    # location post only when the institution changed (iPad order: item,
    # then location, then the test)
    test_comments = ""
    iv = checklistforms.item_values(schema, request.POST, item, opts)
    if iv:
        if iv["patch"]:
            try:
                body = api.patch_component(part_id, {"part_id": part_id, **iv["patch"]})
                if body.get("status") != "OK":
                    return f"item not updated — {body.get('data') or body}"
            except requests.RequestException as e:
                return _mark(f"item not updated — {_hwdb_error_detail(e)}", e)
        if iv["location"]:
            try:
                arrived = datetime.fromisoformat(iv["arrived"]) if iv["arrived"] else timezone.localtime()
            except ValueError:
                arrived = timezone.localtime()
            try:
                body = api.post_location(part_id, {
                    "location": iv["location"], "arrived": arrived.isoformat(),
                    "comments": f"Checklist “{schema['name']}” via HWDB Explorer"})
                if body.get("status") != "OK":
                    return f"location not updated — {body.get('data') or body}"
            except requests.RequestException as e:
                return _mark(f"location not updated — {_hwdb_error_detail(e)}", e)
            _remember_institution(request, instance_of(request), iv["location"]["id"])
        if iv["record"]:
            data["Item"] = iv["record"]
        test_comments = iv["test_comments"]
    # subcomponent links (#96) — before the record, like the iPad
    for req in checklistforms.link_requests(schema, data):
        lerr = _checklist_link(api, instance_of(request), part_id, req["pid"], req["position"])
        if lerr:
            return _mark(f"“{req['label']}”: {req['pid']} not linked — {lerr}", lerr)
    for req in checklistforms.imagemap_link_requests(schema, data):   # #133
        lerr = _checklist_link_map(api, instance_of(request), part_id, req["slots"])
        if lerr:
            return _mark(f"“{req['label']}”: not linked — {lerr}", lerr)
    plans = {f["label"]: f.get("planned") for _t, f in checklistforms.leaf_fields(schema) if f.get("expect")}
    for req in checklistforms.table_link_requests(schema, data):      # #153
        target, lerr = _link_target(api, part_id, req["into"])
        if not lerr:
            lerr = _checklist_link_map(api, instance_of(request), target,
                                       _plan_slots(req["label"], req["pids"], plans.get(req["label"])))   # #185
        if lerr:
            return _mark(f"“{req['label']}”: not linked — {lerr}", lerr)
    # an assembly field's value is what sits in the item's positions after
    # the links above — the record carries the list (Hajime 2026-09-20)
    # (with ``into``, the sub-assembly in that position — Chao 2026-09-21)
    snaps = {}
    for title, f in checklistforms.leaf_fields(schema):
        if f["type"] != "assembly":
            continue
        into = f.get("into") or ""
        if into not in snaps:
            target, lerr = _link_target(api, part_id, into)
            if lerr:
                return _mark(f"“{f['label']}”: {lerr}", lerr)
            try:
                rows = api.get_subcomponents(target).get("data") or []
            except requests.RequestException as e:
                return _mark(f"couldn’t read the positions of {target} — {_hwdb_error_detail(e)}", e)
            snaps[into] = {str(m.get("functional_position") or ""): m.get("part_id")
                           for m in rows if isinstance(m, dict) and m.get("part_id")}
        data.setdefault(title, {})[f["label"]] = snaps[into]
    # to_spec values (#96) also fold into the item's specifications. A
    # checklist OWNS the DATA sections named after its sections — this
    # submission replaces them, and sections its previous submission wrote
    # that the schema no longer has are dropped (#98 review: renamed or
    # removed fields must not linger). Everything else in DATA is left alone.
    sv = checklistforms.spec_values(schema, data)
    prev_data = (prev_td or {}).get("DATA")
    owned = ({s["title"] for s in schema["sections"]}
             | set(prev_data.keys() if isinstance(prev_data, dict) else ())
             | set(sv.keys()))   # #176: a field's top-level Specs key is this checklist's too
    if sv or prev_data:
        serr = ((_ensure_spec_data(request, api, part_id.rsplit("-", 1)[0]) if sv else None)
                or _patch_spec_data(api, part_id, sv, owned))
        if serr:
            return _mark(f"item specifications not updated — {serr}", serr)
    if spot:   # #248: the key went into the Specs just above with the other → Specs values — the who-is-where table follows it, whatever the record's post does next
        was = spot["at"]
        positions.place(inst, spot["detector"], part_id, name_at, activity.actor_of(request))
        if was != name_at:
            activity.log(inst, ActivityEvent.KIND_SPEC,
                         f"{part_id} moved from {was} to {name_at}" if was else f"{part_id} installed at {name_at}",
                         part_id=part_id, part_type_id=part_id.rsplit("-", 1)[0], actor=activity.actor_of(request))
    err = _ensure_test_type(
        api, part_id.rsplit("-", 1)[0], schema["test_type_name"],
        "Consortium checklist records (auto-created by HWDB Explorer)")
    if err:
        return _mark(f"couldn’t create the “{schema['test_type_name']}” "
                     f"test type — {err}", err)
    # Photos LAST (Chao 2026-09-20): an HWDB image is permanent, and every
    # step above can refuse the submission (unchecked steps, a shared serial,
    # a link HWDB won't take) — four orphan photos on -00149 came from
    # refused submits that had already uploaded. Only the record post itself
    # can now fail after them.
    err = _checklist_photos(request, api, part_id, name, schema, prev_td, data, unpicked)
    if err:
        return err
    try:
        body = api.post_test(part_id, checklistforms.test_payload(
            schema, data,
            test_comments or f"Checklist “{schema['name']}” submitted via HWDB Explorer"))
        if body.get("status") != "OK":
            return f"HWDB rejected the checklist — {body.get('data') or body}"
    except requests.RequestException as e:
        return _mark(f"HWDB rejected the checklist — {_hwdb_error_detail(e)}", e)
    return None


def _checklist_pending(request, inst, part_id, name, page_url, err):
    """#151: HWDB (or FNAL) was down at submit — keep the submission as a
    pending draft: the raw form values (the schema may not even have been
    loadable) so the page re-fills for a Retry, and why it failed."""
    ChecklistDraft.objects.update_or_create(
        instance=inst, part_id=part_id, name=name, username=activity.actor_of(request),
        defaults={"data": {}, "pending_error": str(err)[:500],
                  "pending_post": request.POST.dict()})
    messages.error(request, f"HWDB not reachable — {err}. Your submission is kept "
                            "here as a pending draft: press Retry submit once HWDB is back.")
    return redirect(page_url)


def _checklist_state_at(rec, draft) -> int:
    """#151: when what the page renders was last written — the newer of the
    latest submission and the user's server draft — as epoch ms (0 when
    neither exists). The browser autosave restores its copy automatically
    only when the copy is newer than this; an older one is just offered."""
    times = []
    created = (rec or {}).get("created")
    if created:
        try:
            dt = datetime.fromisoformat(str(created).replace("Z", "+00:00"))
            times.append(dt if dt.tzinfo else dt.replace(tzinfo=dt_timezone.utc))
        except ValueError:
            pass
    if draft:
        times.append(draft.updated_at)
    return int(max(times).timestamp() * 1000) if times else 0


def _checklist_history(api, pid: str, test_type_name: str) -> list[dict]:
    """The item's records of one test type, newest first as HWDB serves
    them (#184) — empty when the schema names no type or the fetch fails."""
    if not test_type_name:
        return []
    try:
        data = api.get_tests(pid, test_type_id=test_type_name, history=True).get("data") or []
    except Exception as e:
        logger.warning("test history for %s / %s failed: %s", pid, test_type_name, e)
        return []
    return [r for r in data if isinstance(r, dict)]


# #159: a PID a device made up for a checklist filled before its item
# exists — <type>-blank, <type>-blank2, … Never sent to HWDB.
_PLACEHOLDER = re.compile(r"([A-Za-z]\d{11})-blank\d*", re.I)


@login_not_required
@fnal_login_required
def explore_checklist_view(request, part_id, name):
    """One consortium checklist's fill-out page (#95): the type's
    ``Checklist_{typeid}_{name}.json`` schema rendered as a mobile-friendly
    form addressing this EXISTING item (creation is phase 3). A previous
    submission pre-fills the form (the iPad's "revive"); submit posts photos
    first, then one test record of the schema's test type. HWDB is the only
    store — nothing lands locally."""
    inst = instance_of(request)
    ph = _PLACEHOLDER.fullmatch(part_id)
    if ph:   # #157/#159: a device placeholder (<type>-blank, -blank2, …) — the blank form at this URL
        return explore_checklist_blank_view(request, ph.group(1).upper(), name)
    page_url = _rev(request, "explore:checklist", args=[part_id, name])
    if inst not in settings.HWDB_WRITE_INSTANCES:
        return HttpResponseForbidden("Checklists are not enabled here.")
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        link = reverse("hwdb:link")
        return redirect(f"{link}?{urlencode({'next': page_url, 'reason': 'expired'})}")
    except FnalUnavailable:
        if request.method == "POST" and (request.POST.get("action") or "submit") == "submit":
            return _checklist_pending(request, inst, part_id, name, page_url, FNAL_UNAVAILABLE)   # #151
        messages.error(request, FNAL_UNAVAILABLE)
        return redirect(_rev(request, "explore:part", args=[part_id]))
    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer, memo=True)   # #172: types / sub-components read once
    ptid = part_id.rsplit("-", 1)[0]
    schema, msg = checklistforms.load(api, ptid, name)
    if schema is None:
        if request.method == "POST" and (request.POST.get("action") or "submit") == "submit":
            return _checklist_pending(request, inst, part_id, name, page_url, msg)   # #151
        raise Http404(msg)
    if schema["procedure"] or schema["organizer"]:
        # #213 round 2: a procedure is a page about the type, not a form on this item
        return redirect(_rev(request, "explore:type_checklist", args=[ptid, name]))
    _default_table_types(api, ptid, schema)   # #153
    _stamp_plans(api, part_id, schema)        # #185
    # This checklist's latest submission on the item pre-fills the form and
    # keeps photo references alive across re-submissions — or, with ?rev=N
    # (#184), the N-th newest: the history is newest first, as HWDB serves it.
    history = _checklist_history(api, part_id, schema["test_type_name"])
    try:
        rev = int(request.GET.get("rev") or 0)
    except ValueError:
        rev = 0
    if not 0 <= rev < len(history):
        rev = 0
    rec = history[rev] if history else None
    prev_td = (rec or {}).get("test_data") or {}

    actor = activity.actor_of(request)
    draft = ChecklistDraft.for_instance(inst).filter(
        part_id=part_id, name=name, username=actor).first()
    # #103: the Item card's prefill + option lists (only what the schema asks for)
    item = _checklist_item(api, part_id, schema)
    item_opts = _checklist_item_opts(api, ptid, schema)
    if draft and draft.pending_post:
        # #151: a pending draft's prefill IS the failed submission, parsed
        # now that the schema is at hand (in memory; Retry submits the form)
        draft.data = checklistforms.parse(schema, draft.pending_post,
                                          lambda tid, sn: _serial_to_pid(api, inst, tid, sn))
        iv = checklistforms.item_values(schema, draft.pending_post, item, item_opts)
        if iv and iv["record"]:
            draft.data["Item"] = iv["record"]

    # what the form showed: draft values win; untouched sections (photo
    # references!) survive — the base both draft-save and submit keep
    # photos from when no new file is picked
    display_td = prev_td
    if draft:
        display_td = {"DATA": checklistforms.merge_data(
            (prev_td or {}).get("DATA"), draft.data)}

    if request.method == "POST":
        action = request.POST.get("action") or "submit"
        if action == "draft":
            # #97: server-side draft — parsed DATA, nothing to HWDB. Photos
            # are NOT uploaded here (#151, reversing #127: an upload is
            # permanent, a draft isn't) — the browser keeps a picked file on
            # the device until Submit; previous photo references survive
            # through the revive merge.
            ddata = checklistforms.parse(schema, request.POST,
                                         lambda tid, sn: _serial_to_pid(api, inst, tid, sn))
            iv = checklistforms.item_values(schema, request.POST, item, item_opts)
            if iv and iv["record"]:
                ddata["Item"] = iv["record"]
            ChecklistDraft.objects.update_or_create(
                instance=inst, part_id=part_id, name=name, username=actor,
                defaults={"data": ddata, "pending_post": None, "pending_error": ""})
            messages.success(request, "Draft saved on the server for you — resume from any "
                                      "device. Photos stay on this device until you submit.")
            return redirect(page_url)
        if action == "discard_draft":
            if draft:
                draft.delete()
            messages.success(request, "Draft discarded.")
            return redirect(page_url + "?clear=1")   # the browser copy goes too (#151)
        if not schema["test_type_name"]:
            messages.error(request, "This checklist schema names no "
                                    "test_type_name — fix the schema JSON.")
            return redirect(page_url)
        err = _checklist_role_gate(request, inst, api, schema)
        if err is None:
            err = _checklist_submit(request, api, part_id, name, schema,
                                    display_td, item=item, opts=item_opts)
        if isinstance(err, _HwdbDown):   # #151: keep it, don't lose it
            return _checklist_pending(request, inst, part_id, name, page_url, err)
        if err:
            messages.error(request, err)
        else:
            if draft:
                draft.delete()   # the submission owns the state now
            try:
                # #110 review: append the fresh test event to the mirror right
                # away so the PID chooser's "Last checklist" column (and the
                # test plots) see it without waiting for a re-sync, which
                # rewrites these rows from HWDB anyway.
                HwdbTestEvent.objects.create(
                    instance=inst, part_type_id=ptid, part_id=part_id,
                    test_type_name=schema["test_type_name"],
                    created=timezone.now(),
                    created_by=actor)   # #203: the next sync replaces it with HWDB's display name
            except Exception as e:
                logger.warning("mirror append for %s failed: %s", part_id, e)
            # the Item card may have changed status/flags/serial/location —
            # pull the item's mirror row current too
            refresh_component_row(api, inst, part_id)
            messages.success(
                request, f"Checklist “{schema['name']}” submitted — every "
                         f"submission is a new version, old ones are preserved.")
            return redirect(page_url + "?clear=1")   # drops the browser autosave copy (#151)
        return redirect(page_url)

    email_href = ""
    if rec:
        # #99: Hajime's EMAIL button — a mailto: draft in the user's own
        # client (never sent by us); the CSV stays a download to attach
        email_href = checklists.mailto_url(
            "", f"Checklist {schema['name']} — {part_id}",
            checklistforms.email_body(
                schema, part_id, prev_td, request.build_absolute_uri(page_url),
                str(rec.get("created") or "")[:16].replace("T", " ")))
    # #170: a linking table's rows take scans from the user's phone — each
    # table's scan page carries this item as its target, keeps serial numbers
    # as scanned, and the table's type / serial pattern so the phone refuses
    # a code of another type (or off the pattern) before it is sent
    bound = checklistforms.bind(schema, display_td)
    pf = checklistforms.position_field(bound)
    if pf:
        # #248: the box lists the free positions of the item's type; it shows
        # the position the positions page sent (?pos=), else where the item
        # is — not the last record's, which a Remove or a Move has outdated
        spot = _checklist_position(request, inst, part_id)
        want = (request.GET.get("pos") or "").replace(" ", "").upper()
        pf[1].update(free=spot["free"] if spot else [], positions_url=spot["url"] if spot else "", no_family=not spot,
                     at=spot["at"] if spot else "",
                     want=want if spot else "", value=(want or spot["at"]) if spot else pf[1].get("value", ""))
    for _t, f in checklistforms.leaf_fields(bound):
        if (f["type"] == "table" and f.get("link")) or f["type"] in ("qr", "link") \
                or (f["type"] == "text" and f.get("pattern")):   # #171: single fields too; #188: a text field with a pattern
            q = {"target": part_id, "free": "1"}
            if f.get("type_id"):
                q["type"] = f["type_id"]
            if f.get("sn"):
                q["sn"] = f["sn"]
            if f.get("pattern"):   # #188: the phone reads text by default, kept by the pattern
                q["sn"], q["ocr"] = f["pattern"], "1"
            if f["type"] != "table":   # one field takes one scan: the phone stops its camera once it is placed
                q["one"] = "1"
            scan_path = _rev(request, "explore:scan") + "?" + urlencode(q)
            f["scan_url"] = (settings.PUBLIC_ORIGIN + scan_path if settings.PUBLIC_ORIGIN
                             else request.build_absolute_uri(scan_path))
            f["scan_qr_svg"] = scanning.qr_svg(f["scan_url"])
    return render(request, "explore/checklist_form.html", {
        "active_nav": "hardware",
        "sidebar": True,   # the aside shows the checklist's outline (the template's side block), not the type tree
        "part_id": part_id,
        "hwdb_ui_base": settings.HWDB_PROFILES[inst]["ui"],
        "scan_feed_url": _rev(request, "explore:scan_feed") + f"?target={part_id}",
        "scan_ack_url": _rev(request, "explore:scan_ack"),
        "scan_since": (PackScan.for_instance(inst)   # newest row at load — stale scans stay out
                       .filter(username=request.user.get_username())
                       .order_by("-id").values_list("id", flat=True).first()) or 0,
        "cl_name": name,
        "schema": bound,
        "item_card": checklistforms.item_card(
            schema, item, item_opts, (display_td or {}).get("DATA", {}).get("Item")
            if isinstance((display_td or {}).get("DATA"), dict) else None),
        "arrived_default": timezone.localtime().strftime("%Y-%m-%dT%H:%M"),
        "schema_msg": msg,
        "prefilled": bool(rec),
        "email_href": email_href,
        "draft": draft,
        "no_test_type": not schema["test_type_name"],
        "clear_local": request.GET.get("clear") == "1",   # #151
        # an older version revived (#184): the browser autosave copy is
        # only offered, never applied over it
        "state_at": (int(timezone.now().timestamp() * 1000) if rev
                     else _checklist_state_at(rec, draft)),
        "rev": rev,
        "revs": [{"i": i, "when": str(r.get("created") or "")[:16].replace("T", " "),
                  "who": (r.get("creator") or {}).get("username") or ""}
                 for i, r in enumerate(history)],
        "role_gate": _type_role_gate(request, inst, api, ptid),
        "schema_roles": _schema_role_gate(request, inst, api, schema),
    })


@login_not_required
def explore_sw_view(request):
    """#152: the checklist offline service worker. Registered from the fill
    page only; scoped to this mount (``/hw/`` or ``/hw/dev/``), it serves
    already-visited fill pages and the assets they load when the network
    is gone and passes every other request straight through. Served
    no-cache so a deploy's changes reach browsers on the next check."""
    resp = render(request, "explore/sw.js", content_type="application/javascript")
    resp["Cache-Control"] = "no-cache"
    return resp


@login_not_required
@fnal_login_required
def explore_checklist_blank_view(request, part_type_id, name):
    """#157: the checklist's form with no item — what the service worker
    serves offline for a PID of this type whose own page was never opened
    on the device. The page reads its PID from the URL it was served at;
    the PID chooser and the profile's bookmarks load this URL in a hidden
    frame so the copy is in the cache before it is needed."""
    inst = instance_of(request)
    if inst not in settings.HWDB_WRITE_INSTANCES:
        return HttpResponseForbidden("Checklists are not enabled here.")
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        link = reverse("hwdb:link")
        nxt = _rev(request, "explore:type_checklist", args=[part_type_id, name])
        return redirect(f"{link}?{urlencode({'next': nxt, 'reason': 'expired'})}")
    except FnalUnavailable:
        return HttpResponse(FNAL_UNAVAILABLE, status=503, content_type="text/plain")
    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)
    schema, msg = checklistforms.load(api, part_type_id, name)
    if schema is None:
        raise Http404(msg)
    return render(request, "explore/checklist_form.html", {
        "active_nav": "hardware",
        "sidebar": True,   # the aside shows the checklist's outline (the template's side block), not the type tree
        "blank": True,
        "part_type_id": part_type_id,
        "part_id": "",
        "cl_name": name,
        "schema": checklistforms.bind(schema, None),
        "item_card": None,
        "arrived_default": timezone.localtime().strftime("%Y-%m-%dT%H:%M"),
        "schema_msg": msg,
        "prefilled": False,
        "email_href": "",
        "draft": None,
        "no_test_type": not schema["test_type_name"],
        "clear_local": False,
        "state_at": 0,
    })


@login_not_required
@fnal_login_required
def explore_type_checklist_view(request, part_type_id, name):
    """#110 (Hajime): the checklist's PID chooser, reached from the type
    page. Scan/type a PID or pick one from the items table (the type view's
    mirror-backed table, plus a column showing when THIS checklist was last
    submitted on each item) and you land on that item's own checklist page —
    the familiar form, pre-filled when a submission exists. "New item" goes
    through the #97 create page and continues straight into this checklist."""
    inst = instance_of(request)
    page_url = _rev(request, "explore:type_checklist", args=[part_type_id, name])
    if inst not in settings.HWDB_WRITE_INSTANCES:
        return HttpResponseForbidden("Checklists are not enabled here.")
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        link = reverse("hwdb:link")
        return redirect(f"{link}?{urlencode({'next': page_url, 'reason': 'expired'})}")
    except FnalUnavailable:
        messages.error(request, FNAL_UNAVAILABLE)
        return redirect(_rev(request, "explore:home"))
    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)
    schema, msg = checklistforms.load(api, part_type_id, name)
    if schema is None:
        raise Http404(msg)
    bookmarked = ChecklistBookmark.for_instance(inst).filter(
        username=activity.actor_of(request), part_type_id=part_type_id,
        name=name).exists()
    if schema["organizer"] or schema["procedure"]:
        # #189: an organizer has no item to choose — its links, selects and
        # sections render right here; the bookmark, the type page's
        # Checklists row and Link-to-checklist fields all land on this URL.
        # #213 round 2: a procedure (static notes and drawings) the same way.
        if schema["table"] and not schema["sections"]:   # #231 (Hajime 2026-11-25): a table of links is the Resources table's columns, shown there
            return redirect(_rev(request, "explore:production_resources", args=[part_type_id]))
        return render(request, "explore/checklist_organizer.html", {
            "kind": "Procedure" if schema["procedure"] and not schema["organizer"] else "Organizer",
            "active_nav": "hardware",
            "sidebar": True,   # the aside shows the organizer's outline (the template's side block), not the type tree
            "part_type_id": part_type_id,
            "type_url": navigation.leaf_path_for(inst, part_type_id) or "",
            "cl_name": name,
            "schema": schema,
            "schema_msg": msg,
            "bookmarked": bookmarked,
        })

    pid = (request.GET.get("pid") or "").strip().upper()
    if pid:
        if re.fullmatch(re.escape(part_type_id) + r"-\d{5}", pid):
            return redirect(_rev(request, "explore:checklist", args=[pid, name]))
        messages.error(
            request, f"\u201c{pid}\u201d is not an item of this type \u2014 its PIDs "
                     f"look like {part_type_id}-00001. Scan again, or pick "
                     f"one from the table.")
        return redirect(page_url)

    # The type view's items table (mirror-backed, same ordering/page size),
    # plus per row the date THIS checklist's test type was last recorded —
    # mirror data, so it reflects the last sync, not this minute.
    last = {}   # sortable by this checklist's newest record on the item
    if schema["test_type_name"]:
        last["filled"] = Subquery(
            HwdbTestEvent.for_instance(inst)
            .filter(part_type_id=part_type_id, test_type_name=schema["test_type_name"],
                    part_id=OuterRef("part_id"))
            .order_by("-created").values("created")[:1])
    parts_page = _items_page(request, inst, part_type_id, last)
    filled = {}   # part_id → (when, by) of this checklist's newest record (#203: by)
    if schema["test_type_name"]:
        for pid, when, by in (
                HwdbTestEvent.for_instance(inst)
                .filter(part_type_id=part_type_id,
                        test_type_name=schema["test_type_name"],
                        part_id__in=[p.part_id for p in parts_page])
                .order_by("created").values_list("part_id", "created", "created_by")):
            filled[pid] = (when, by)
    for p in parts_page:
        p.filled, p.filled_by = filled.get(p.part_id, (None, ""))

    ctx = {
        "active_nav": "hardware",
        "sidebar": navigation.sidebar_tree(inst, {}),
        "part_type_id": part_type_id,
        "type_url": navigation.leaf_path_for(inst, part_type_id) or "",
        "cl_name": name,
        "schema": schema,
        "schema_msg": msg,
        "parts_page": parts_page,
        "bookmarked": bookmarked,
    }
    if getattr(request, "htmx", False) and request.htmx.target == "clp-pane":
        return render(request, "explore/_checklist_pids_table.html", ctx)
    return render(request, "explore/checklist_entry.html", ctx)



@login_not_required
@fnal_login_required
@require_POST
def explore_checklist_bookmark_view(request):
    """#111: bookmark/unbookmark a checklist — a quick link on the profile
    page to its PID chooser. Local-only, like watches. ``resources`` (Hajime
    2026-11-20) bookmarks the type's Resources page instead: a row with no
    checklist name."""
    inst = instance_of(request)
    ptid = (request.POST.get("part_type_id") or "").strip()
    name = "" if request.POST.get("resources") else (request.POST.get("name") or "").strip()
    if not ptid or not (name or request.POST.get("resources")):
        return HttpResponseBadRequest("Nothing to bookmark.")
    actor = activity.actor_of(request)
    row, created = ChecklistBookmark.objects.get_or_create(
        instance=inst, username=actor, part_type_id=ptid, name=name)
    what = f"“{name}”" if name else "Resources"
    if created:
        messages.success(request, f"Bookmarked {what} — it's listed on "
                                  f"your profile page.")
    else:
        row.delete()
        messages.success(request, f"Removed the {what} bookmark.")
    return redirect(_safe_next(request, _rev(request, "explore:profile")))


@login_not_required
def explore_checklist_names_view(request, part_type_id):
    """#110: the type's checklist names as JSON. The type page fills its
    Checklists row lazily from this (the leaf stays mirror-only on render,
    like the institutions endpoint) — unlinked users or any failure get an
    empty list and the row simply doesn't show."""
    inst = instance_of(request)
    if inst not in settings.HWDB_WRITE_INSTANCES:
        return JsonResponse({"checklists": []})
    try:
        bearer = mint_for(request)
    except (FnalLinkRequired, FnalUnavailable):
        return JsonResponse({"checklists": []})
    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)
    out = {"checklists": [r["name"] for r in checklistforms.active(api, part_type_id)]}
    # one read of the type's record serves the two things asked of it:
    # #235, ?cabling=1 — the type page's Cabling Guide link: a position accepts a cable type (the mirror's word)
    # and the account holds one of the type's roles;
    # Hajime 2026-12-04, ?roles=1 — the type page's Roles line: the roles the type lists, HWDB's gate on every
    # write to its items, each marked when the account holds it (the mirror has no roles; the Item View was
    # left out — Chao: "only add to type view. using live read"); left out of the answer when the read fails
    if request.GET.get("cabling") or request.GET.get("roles"):
        try:
            record = api.get_component_type(part_type_id).get("data") or {}
        except requests.RequestException:
            record = None
        if request.GET.get("cabling"):
            try:
                out["cabling_guide"] = record is not None and (cabling.takes_cables(inst, record.get("connectors") or {})
                                                               and _type_role_gate(request, inst, api, part_type_id, record) is None)
            except requests.RequestException:
                out["cabling_guide"] = False
        if request.GET.get("roles") and record is not None:
            mine = {r["id"] for r in _my_roles(request, inst, api) or []}
            out["roles"] = [{"name": str(r.get("name") or r["id"]), "mine": r["id"] in mine}
                            for r in record.get("roles") or [] if isinstance(r, dict) and r.get("id") is not None]
            # Chao 2026-12-08: the type's own page in HWDB, which goes by the record's id — the mirror has none
            if record.get("id"):
                out["hwdb_type_url"] = f"{settings.HWDB_PROFILES[inst]['ui']}/edit/ctype/{record['id']}"
    return JsonResponse(out)


@login_not_required
def explore_lookup_view(request, part_id):
    """#132: one value off an item's HWDB record, by dotted path — the fill
    page asks for it when a PID is scanned into a field that drives a
    ``when`` rule, so a section can show for, say, edge CPA planes only.
    The path is tried against the whole record, then the latest
    ``specifications`` entry, then its ``DATA`` — so ``Side``, ``DATA.Side``
    and ``specifications.DATA.Side`` all name the Item Specs value while
    ``serial_number`` still reads the standard field. A numeric segment
    indexes a list; a named one on a list takes the NEWEST entry holding
    that key — HWDB's ``specifications`` is a history, newest last, and the
    iPad-style blocks (``Warehouse``, shipping checklists) are ordered lists
    of one-key dicts, so ``Warehouse.SKU`` finds ``[.., {"SKU": ..}, ..]``.
    ``{"value": null}`` for anything unresolved."""
    path = (request.GET.get("path") or "").strip().strip(".")
    inst = instance_of(request)
    try:
        bearer = mint_for(request)
    except (FnalLinkRequired, FnalUnavailable):
        return JsonResponse({"value": None}, status=401)
    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)
    try:
        record = api.get_component(part_id).get("data") or {}
    except requests.RequestException as e:
        logger.info("lookup %s failed: %s", part_id, e)
        return JsonResponse({"value": None})
    spec = _walk(record, ["specifications"])
    roots = [record, spec, _walk(spec, ["DATA"])]
    segs = path.split(".") if path else []
    node = next((v for v in (_walk(r, segs) for r in roots if r is not None)
                 if v is not None), None)
    if isinstance(node, (dict, list)):
        node = json.dumps(node, ensure_ascii=False)
    return JsonResponse({"value": None if node is None else str(node)})


def _mirror_serials(inst, type_id: str, serial: str) -> list[str]:
    return sorted(HwdbComponentEvent.for_instance(inst)
                  .filter(part_type_id=type_id, serial_number=serial)
                  .values_list("part_id", flat=True).distinct())


def _hwdb_serials(api, type_id: str, serial: str) -> list[str]:
    try:
        rows = api.find_components_by_serial(type_id, serial)
    except requests.RequestException as e:
        logger.info("serial lookup %s/%s failed: %s", type_id, serial, e)
        return []
    return sorted({r["part_id"] for r in rows if isinstance(r.get("part_id"), str) and r["part_id"]})


def _serial_pids(api, inst, type_id: str, serial: str) -> list[str]:
    """#149/#168: every item of ``type_id`` carrying serial number ``serial``
    (a SiPM strip ID is stored as the item's serial number) — the mirror
    when it knows any, else HWDB's per-type serial filter, one call. HWDB
    doesn't enforce unique serials, so this can be several."""
    return _mirror_serials(inst, type_id, serial) or _hwdb_serials(api, type_id, serial)


def _serial_to_pid(api, inst, type_id: str, serial: str) -> str | None:
    """The PID when exactly one item carries the serial; None when none or
    several do (#168: a shared serial never resolves silently)."""
    pids = _serial_pids(api, inst, type_id, serial)
    return pids[0] if len(pids) == 1 else None


SHARED_SERIAL_MSG = "serial number {sn} is on {n} items: {pids} — enter the PID"


def _shared_serial_error(shared: dict) -> str | None:
    return " · ".join(SHARED_SERIAL_MSG.format(sn=sn, n=len(p), pids=", ".join(p))
                      for sn, p in shared.items()) or None


def explore_type_count_view(request):
    """#186 round 2 (Anselmo): ``?types=T1|T2&status=a|b`` → ``{"counts":
    {T1: {"n", "synced", "name"}, …}}`` — how many items each type has in
    the mirror (in those statuses when given; a status name or part of
    one), and when the type was last synced (null = never). One query
    for every type of a checklist table's ``count`` column, the mirror
    only (no HWDB call), so a long Stock table costs one request."""
    inst = instance_of(request)
    types = sorted({t.strip().upper() for t in (request.GET.get("types") or "").split("|") if t.strip()})[:500]
    want = [x.strip().lower() for x in (request.GET.get("status") or "").split("|") if x.strip()]
    rows = HwdbComponentEvent.for_instance(inst).filter(part_type_id__in=types)
    if want:
        q = Q()
        for w in want:
            q |= Q(status__icontains=w)
        rows = rows.filter(q)
    n_of = {r["part_type_id"]: r["n"] for r in rows.values("part_type_id").annotate(n=Count("id"))}
    nodes = {n.part_type_id: n for n in HierarchyNode.for_instance(inst).filter(
        level=HierarchyNode.LEVEL_TYPE, part_type_id__in=types)}
    out = {}
    for t in types:
        node = nodes.get(t)
        synced = node.tests_synced_at if node else None
        out[t] = {"n": n_of.get(t, 0), "synced": synced.isoformat(timespec="minutes") if synced else None,
                  "name": node.name if node else ""}
    return JsonResponse({"counts": out})


@login_not_required
def explore_serial_view(request, part_type_id):
    """#149: ``?serial=`` → ``{"pid": "<PID>", "pids": [...]}`` for the item
    of this type with that serial number, ``pid`` null when none has it —
    or when several do (#168, ``pids`` names them). The fill
    page asks when a non-PID lands in a type-guarded box (typed, barcoded
    or Scan Text) and swaps the PID in. A mirror hit costs no HWDB call
    (and no bearer)."""
    serial = (request.GET.get("serial") or "").strip()
    inst = instance_of(request)
    types = [t for t in part_type_id.split(",") if t]   # #210: a guard of several types, comma-joined
    pids = [p for t in types for p in _mirror_serials(inst, t, serial)] if serial else []
    if serial and not pids:
        try:
            bearer = mint_for(request)
        except (FnalLinkRequired, FnalUnavailable):
            return JsonResponse({"pid": None, "pids": []}, status=401)
        api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)
        pids = [p for t in types for p in _hwdb_serials(api, t, serial)]
    # #168: ``pids`` lists every item with the serial; ``pid`` only when it is one
    return JsonResponse({"pid": pids[0] if len(pids) == 1 else None, "pids": pids})


def _walk(node, segs):
    """Follow dotted-path segments through dicts and lists (see
    ``explore_lookup_view``); None when the path runs out."""
    for seg in segs:
        if isinstance(node, list) and not seg.isdigit():
            # the newest entry that has the key (history lists; ordered lists of one-key dicts)
            node = next((d[seg] for d in reversed(node) if isinstance(d, dict) and seg in d), None)
        elif isinstance(node, dict):
            node = node.get(seg)
        elif isinstance(node, list) and seg.isdigit() and int(seg) < len(node):
            node = node[int(seg)]
        else:
            return None
        if node is None:
            return None
    return node


CHECKLIST_SKELETON = {
    "name": "",
    "test_type_name": "",
    "instructions": "",
    "sections": [{"title": "Section 1", "fields": []}],
}


def _bad_position_names(cfg: dict, pattern: str) -> list[str]:
    """Hajime 2026-11-03 (#209): the names a checklist would hand HWDB as
    functional positions — a linking image map's slot labels, a link field's
    position — that HWDB would refuse ("H2.1", a colon on a cable type). The editor warns as
    they are typed; this is the backstop for a schema pasted as JSON."""
    bad = []
    for sec in cfg.get("sections") or []:
        for f in (sec.get("fields") or []) if isinstance(sec, dict) else []:
            if not isinstance(f, dict):
                continue
            names = []
            if f.get("type") == "imagemap" and f.get("link"):
                names = [str(sl.get("label") or "") for sl in f.get("slots") or []
                         if isinstance(sl, dict)]
            elif f.get("type") == "link" and f.get("position"):
                names = [str(f["position"])]
            bad += [n for n in names if not re.fullmatch(pattern, n)]
    return bad


@login_not_required
@fnal_login_required
def explore_checklist_config_view(request, part_type_id):
    """Structured editor for a type's consortium checklists (#96): sections
    and typed fields from the closed vocabulary, reordered with buttons —
    order IS the layout. ``?name=X`` edits an existing checklist; without it
    a new one starts blank or from a repo template. Saving uploads
    ``Checklist_{ptid}_{name}.json`` onto the type (same filename every
    time — HWDB keeps the versions, the newest wins)."""
    inst = instance_of(request)
    if inst not in settings.HWDB_WRITE_INSTANCES:
        return HttpResponseForbidden(
            "Checklists can only be edited on a write instance.")
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        link = reverse("hwdb:link")
        here = request.get_full_path()
        return redirect(f"{link}?{urlencode({'next': here, 'reason': 'expired'})}")
    except FnalUnavailable:
        messages.error(request, FNAL_UNAVAILABLE)
        return redirect(_rev(request, "explore:home"))
    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)
    page_url = _rev(request, "explore:checklist_config", args=[part_type_id])
    next_url = request.POST.get("next") or request.GET.get("next") or ""
    # the type's category from the mirror: a cable type's positions take no colon
    leaf = navigation.H.for_instance(inst).filter(
        level=navigation.H.LEVEL_TYPE, part_type_id=part_type_id).first()
    pos_pattern, pos_rule = _position_name(getattr(leaf, "category", ""))

    if request.method == "POST":
        cl_name = (request.POST.get("cl_name") or "").strip()
        if not cl_name or "/" in cl_name:
            messages.error(request, "Give the checklist a name (no slashes) — "
                                    "it becomes the link on the part page.")
            return redirect(page_url)
        back = f"{page_url}?{urlencode({'name': cl_name, 'next': next_url})}"
        if request.POST.get("ui") == "wb":   # #192: come back to the same layout
            back += "&ui=wb"
        try:
            cfg = json.loads(request.POST.get("config_json") or "")
        except ValueError as e:
            messages.error(request, f"The schema isn’t valid JSON — {e}")
            return redirect(back)
        if not isinstance(cfg, dict):
            messages.error(request, "The schema must be a JSON object.")
            return redirect(back)
        bad = _bad_position_names(cfg, pos_pattern)
        if bad:
            messages.error(request, f"These names can’t be HWDB positions ({pos_rule}): "
                                    + ", ".join(bad))
            return redirect(back)
        fname = f"Checklist_{part_type_id}_{cl_name}.json"
        try:
            body = api.post_component_type_image(
                part_type_id, io.BytesIO(json.dumps(cfg, indent=2).encode()),
                fname, comments="Consortium checklist schema (Explorer editor)" + checklistforms.comment_marks(cfg))
        except requests.RequestException as e:
            messages.error(request, f"HWDB rejected the schema — {_hwdb_error_detail(e)}")
            return redirect(back)
        if body.get("status") != "OK":
            messages.error(request, f"HWDB rejected the schema — {body.get('data') or body}")
            return redirect(back)
        messages.success(request, f"Checklist posted as {fname} — it now shows "
                                  f"on every {part_type_id} item.")
        activity.log(inst, ActivityEvent.KIND_ES,
                     f"Checklist “{cl_name}” updated for type {part_type_id}",
                     part_type_id=part_type_id,
                     actor=activity.actor_of(request))
        return redirect(back)

    cl_name = (request.GET.get("name") or "").strip()
    raw, current_name = (checklistforms.raw_load(api, part_type_id, cl_name)
                         if cl_name else (None, None))
    return render(request, "explore/checklist_config.html", {
        "item_field_choices": [(n, checklistforms.ITEM_FIELD_LABELS[n])
                               for n in checklistforms.ITEM_FIELDS],
        # #192: the workbench takes the whole width — no hierarchy tree beside it
        "sidebar": None if request.GET.get("ui") == "wb" else navigation.sidebar_tree(inst, {}),
        "part_type_id": part_type_id,
        "type_url": navigation.leaf_path_for(inst, part_type_id) or next_url,   # the breadcrumb's type link
        "type_name": getattr(leaf, "name", "") or part_type_id,
        "pos_pattern": pos_pattern, "pos_rule": pos_rule,
        "cl_name": cl_name,
        "current_name": current_name,
        "next": next_url,
        "existing": checklistforms.available(api, part_type_id),
        "templates": checklistforms.builtin_templates(),
        "initial": raw if raw is not None else CHECKLIST_SKELETON,
        "wb": request.GET.get("ui") == "wb",   # #192: the workbench layout
    })


RESOURCES_COLUMNS = ["Installation checklists", "Shipping checklists"]   # what a type's table starts with (Hajime 2026-11-25); the consortium renames, moves and removes them
RESOURCES_TABLE = "Resources"   # the checklist name a type's first table is saved under


def _resources_table(api, part_type_id, listing) -> tuple[str, dict | None, dict | None]:
    """#231: the consortium type's own columns of its Resources table —
    ``(name, file, table)`` of the newest active checklist file whose
    comment carries the table mark, found in the type's one listing and
    read once; ``("", None, None)`` when the type has none, the table None
    when the file cannot be read. A table organizer saved before the
    columns moved onto the Resources page (Hajime 2026-11-25) is such a
    file, so it is the type's table as it stands."""
    marked = [c for c in checklistforms.active(api, part_type_id, rows=listing) if c["table"]]
    if not marked:
        return "", None, None
    c = max(marked, key=lambda c: c["created"] or "")
    raw = production._load(api, c["image_id"])
    return c["name"], raw, checklistforms.clean_table((raw or {}).get("table"))


def _resources_template() -> dict:
    """A type with no table saved: the columns it starts with, empty — what the page shows and the editor opens with."""
    return {"columns": list(RESOURCES_COLUMNS), "cells": {}, "hidden": {}}


@login_not_required
@fnal_login_required
def explore_production_resources_edit_view(request, part_type_id):
    """#231 (Hajime 2026-11-20; 2026-11-25: one table, the Resources
    page's): the editor of a consortium's own part of its Resources table
    — the rows the type's component list, each with the type's QA/QC
    checklists and procedures and a tick to leave one out of its column;
    then the columns the consortium adds, renames, moves and removes, a
    cell a list of label + URL. Stored as a checklist file on the type
    (``Checklist_<type>_<name>.json``, ``organizer`` set, the columns,
    links and left-out checklists under ``table``), so the kept versions
    are the checklist's; whatever else the file holds is saved back as it
    was. The rows are not saved: the list's editor changes them. A type
    has one table: the one found is edited, without one the template is
    saved as ``Resources``. The type's roles gate it, as they gate the
    component list."""
    inst = instance_of(request)
    if inst not in settings.HWDB_WRITE_INSTANCES:
        return HttpResponseForbidden("The Resources table can only be edited on a write instance.")
    resources_url = _rev(request, "explore:production_resources", args=[part_type_id])
    page_url = _rev(request, "explore:production_resources_edit", args=[part_type_id])
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        link = reverse("hwdb:link")
        return redirect(f"{link}?{urlencode({'next': page_url, 'reason': 'expired'})}")
    except FnalUnavailable:
        messages.error(request, FNAL_UNAVAILABLE)
        return redirect(_rev(request, "explore:home"))
    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)
    role_gate = _production_gate(request, inst, api, part_type_id)
    listing = production._listing(api, part_type_id)
    name, raw, table = _resources_table(api, part_type_id, listing)
    if name and table is None:   # not the template over a table that is there
        messages.error(request, f"The saved table ({name}) could not be read — try again.")
        return redirect(resources_url)

    if request.method == "POST":
        if role_gate is not None:
            return HttpResponseForbidden("Editing the Resources table needs one of the type’s coordinator roles.")
        if not name and any(c["name"] == RESOURCES_TABLE for c in checklistforms.available(api, part_type_id, rows=listing)):
            messages.error(request, f"“{RESOURCES_TABLE}” is already a checklist on this type, and holds no table.")
            return redirect(page_url)
        try:
            new = checklistforms.clean_table(json.loads(request.POST.get("table_json") or ""))
        except ValueError:
            new = None
        if new is None:
            messages.error(request, "The table could not be read — nothing was saved.")
            return redirect(page_url)
        name = name or RESOURCES_TABLE
        cfg = {**(raw or {"name": name, "test_type_name": "", "item_fields": [], "sections": []}),
               "organizer": True, "table": new}
        fname = f"Checklist_{part_type_id}_{name}.json"
        try:
            body = api.post_component_type_image(
                part_type_id, io.BytesIO(json.dumps(cfg, indent=2).encode()), fname,
                comments=((request.POST.get("reason") or "").strip() or "Resources table (Explorer)")
                         + checklistforms.comment_marks(cfg),
                production=True)   # a production table's file, though saved as a checklist's: its coordinators' to write
        except requests.RequestException as e:
            messages.error(request, f"HWDB rejected the table — {_hwdb_error_detail(e)}")
            return redirect(page_url)
        if body.get("status") != "OK":
            messages.error(request, f"HWDB rejected the table — {body.get('data') or body}")
            return redirect(page_url)
        activity.log(inst, ActivityEvent.KIND_ES, f"Resources table updated for type {part_type_id}",
                     part_type_id=part_type_id, actor=activity.actor_of(request))
        messages.success(request, f"Table saved as {fname}.")
        return redirect(resources_url)

    node = HierarchyNode.for_instance(inst).filter(
        level=HierarchyNode.LEVEL_TYPE, part_type_id=part_type_id).first()
    rows, _vs = production.read_list(api, part_type_id, rows=listing)
    rows = rows or []
    ids = production.type_ids(rows)
    info = {tid: _resource_names(_type_resources(api, inst, tid)) for tid in set(ids)}   # one listing per distinct type, as the page makes
    table = table or _resources_template()
    return render(request, "explore/production_resources_edit.html", {
        "active_nav": "production",
        "sidebar": navigation.sidebar_tree(inst, {}),
        "side_hidden": True,   # the table wants the width, as the component list's editor does
        "part_type_id": part_type_id,
        "type_name": (node.name if node else "") or part_type_id,
        "editor": {"columns": table["columns"], "cells": table["cells"], "hidden": table["hidden"],
                   "rows": [{"type": r["type"], "label": r["label"], "level": r["level"], "folder": r["folder"], "checklists": r["checklists"], "procedures": r["procedures"]}
                            for r in production.resources_rows(rows, production.names(inst, ids), info, {})]},
        "n_rows": len(rows),
        "list_url": _rev(request, "explore:production_list", args=[part_type_id]),
        "status_url": _rev(request, "explore:production_status", args=[part_type_id]),
        "resources_url": resources_url,
        "role_gate": role_gate,
        "file_name": f"Checklist_{part_type_id}_{name}.json" if name else "",
    })


@login_not_required
@fnal_login_required
@require_POST
def explore_text_preview_view(request):
    """Chao 2026-10-08: the cell text editor's preview — POST ``text``, get
    it back rendered by the same filter the status page and the Detector tab
    use (``clmd_block``: full Markdown + the colour tags), so what the
    dialog shows is what the table will show."""
    from .templatetags.checklist import clmd_block
    return HttpResponse(clmd_block(request.POST.get("text") or ""))


@login_not_required
@fnal_login_required
def explore_checklist_preview_view(request, part_type_id):
    """The editor's live preview (#96): POST the schema JSON, get back the
    fill-out form's sections rendered exactly as the runtime renders them
    (same partial, bound empty)."""
    inst = instance_of(request)
    if inst not in settings.HWDB_WRITE_INSTANCES:
        return HttpResponseForbidden("Not a write instance.")
    try:
        cfg = json.loads(request.POST.get("config_json") or "")
    except ValueError:
        cfg = None
    if not isinstance(cfg, dict):
        return HttpResponse('<p class="es-hint">The schema isn’t valid JSON yet.</p>')
    schema = checklistforms.normalize(cfg, request.POST.get("cl_name") or "…")
    return render(request, "explore/_checklist_preview.html",
                  {"schema": checklistforms.bind(schema, None),
                   "item_card": checklistforms.item_card(schema, None, None),
                   # #118: a checklist jump link without an item resolves to
                   # this type's PID chooser in the preview
                   "part_type_id": part_type_id,
                   "preview": True,   # a linking map's Linked box as a placeholder
                   "arrived_default": ""})


@login_not_required
@fnal_login_required
def explore_checklist_asset_view(request, part_type_id):
    """#97 review: upload a reference image (the iPad scenes' measurement
    diagrams — where P1–P10 sit) onto the TYPE's images. The editor embeds
    the returned image_id in a ``static`` field; the fill-out form serves it
    through the bearer image proxy."""
    inst = instance_of(request)
    if inst not in settings.HWDB_WRITE_INSTANCES:
        return HttpResponseForbidden("Not a write instance.")
    try:
        bearer = mint_for(request)
    except (FnalLinkRequired, FnalUnavailable):
        return JsonResponse({"error": "FNAL link expired — reload the page."},
                            status=401)
    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)
    img = request.FILES.get("image")
    ext = img.name.rsplit(".", 1)[-1].lower() if img and "." in img.name else ""
    if img is None or ext not in ("png", "jpg", "jpeg", "gif", "pdf"):
        return JsonResponse({"error": "Pick a PNG/JPG/GIF image or a PDF."}, status=400)
    if img.size > 10 * 1024 * 1024:
        return JsonResponse({"error": "That file is over 10 MB."}, status=400)
    fname = (f"ChecklistImage_{part_type_id}_"
             f"{timezone.now():{execsummary.FILENAME_TS_FMT}}.{ext}")
    ctype = {"pdf": "application/pdf", "png": "image/png", "gif": "image/gif"}.get(ext, "image/jpeg")
    try:
        body = api.post_component_type_image(
            part_type_id, img, fname, content_type=ctype,
            comments=f"Checklist reference image: {img.name}")
    except requests.RequestException as e:
        return JsonResponse({"error": _hwdb_error_detail(e)}, status=502)
    if body.get("status") != "OK" or not body.get("image_id"):
        return JsonResponse({"error": str(body.get("data") or body)}, status=502)
    return JsonResponse({"image_id": str(body["image_id"]), "image_name": fname})


@login_not_required
@fnal_login_required
def explore_item_create_view(request, part_type_id):
    """#97: mint a NEW item of this type — the generic sibling of the
    shipping box-create flow (institution + optional serial/comments, the
    type's spec datasheet echoed, single manufacturer auto-picked). On
    success the user lands straight in the type's checklist when it has
    exactly one — receiving stays one continuous motion — else on the new
    item's part page, whose Checklists card lists the choices."""
    inst = instance_of(request)
    page_url = _rev(request, "explore:item_create", args=[part_type_id])
    if inst not in settings.HWDB_WRITE_INSTANCES:
        return HttpResponseForbidden("Item creation is not enabled here.")
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        link = reverse("hwdb:link")
        return redirect(f"{link}?{urlencode({'next': page_url, 'reason': 'expired'})}")
    except FnalUnavailable:
        messages.error(request, FNAL_UNAVAILABLE)
        return redirect(_rev(request, "explore:home"))
    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)
    checklist_names = [r["name"] for r in
                       checklistforms.active(api, part_type_id)]
    try:
        type_record = api.get_component_type(part_type_id)
    except requests.RequestException as e:
        messages.error(request, f"Couldn’t read the type from HWDB — {_hwdb_error_detail(e)}")
        return redirect(_rev(request, "explore:home"))
    # #100 (Hajime): the type's Item Specs template. Checklists' "→ Specs"
    # fields write into specifications.DATA, so a template without DATA gets
    # it seeded on the new item; architects may also define it on the type.
    template = _spec_template(type_record)
    has_data = isinstance(template.get("DATA"), dict)
    is_arch = _is_architect(request, inst, api)
    may_define = _may_patch_type(request, inst, api)   # DATA on the type: admin or architect
    # #167: the type's positions grouped by the child type they accept — the
    # form offers to mint those along with the item, each with the status and
    # QA/QC flags it is born with; the remembered choice (architects,
    # "remember for this type") comes pre-filled
    connectors = (type_record.get("data") or {}).get("connectors") or {}
    remembered = {(f"pos:{d['position']}" if d.get("position") else d["type_id"]): d for d in (
        ChildMintSetting.for_instance(inst).filter(part_type_id=part_type_id)
        .values_list("children", flat=True).first() or []) if isinstance(d, dict)}
    child_types = _child_types(inst, connectors, remembered)
    if request.method != "POST":   # each child type's own roles gate its mint — said beside the row
        for c in child_types:
            c["role_gate"] = _type_role_gate(request, inst, api, c["type_id"])

    if request.method == "POST":
        institution = next(
            (o for o in _institution_options(api)
             if str(o["id"]) == (request.POST.get("institution_id") or "")),
            None)
        if institution is None:
            messages.error(request, "Pick the institution the new item "
                                    "belongs to.")
            return redirect(page_url)
        mint = [_child_choice(request.POST, c) for c in child_types
                if c["key"] in request.POST.getlist("mint_child")]
        if is_arch and request.POST.get("remember_children"):
            ChildMintSetting.objects.update_or_create(
                instance=inst, part_type_id=part_type_id,
                defaults={"children": [{k: c[k] for k in ("type_id", "status_id", "qaqc_uploaded", "certified_qaqc")}
                                       | ({"position": c["positions"][0]} if c.get("choices") else {})
                                       for c in mint],
                          "updated_by": activity.actor_of(request)})
        if not has_data and may_define and request.POST.get("define_type_data"):
            derr = _define_type_spec_data(api, part_type_id, type_record)
            if derr:
                messages.error(request, f"HWDB rejected the type update — {derr}")
            else:
                messages.success(request, f"Type {part_type_id}: Item Specs "
                                          f"template now defines DATA.")
                has_data = True
        if not template and not has_data:
            # HWDB refuses every create payload for a type with an empty datasheet (dev probe 2026-09-19)
            messages.error(request, f"Type {part_type_id}: {EMPTY_TEMPLATE_MSG}. Nothing minted.")
            return redirect(page_url)
        records, child_errors = _child_type_records(api, request, inst, mint) if mint else ({}, [])
        if child_errors:
            for e in child_errors:
                messages.error(request, f"Sub-component — {e}")
            messages.error(request, "Nothing minted.")
            return redirect(page_url)
        try:
            manufacturers = (type_record.get("data") or {}).get("manufacturers") or []
            payload = {
                "component_type": {"part_type_id": part_type_id},
                "country_code": institution["country_code"],
                "institution": {"id": institution["id"]},
                "serial_number": (request.POST.get("serial_number") or "").strip(),
                "comments": (request.POST.get("comments") or "").strip(),
                # HWDB validates item spec keys against the template — DATA
                # only when the type defines it (#100)
                "specifications": {**template, "DATA": {}} if has_data and
                                  "DATA" not in template else template,
            }
            if len(manufacturers) == 1 and manufacturers[0].get("id") is not None:
                payload["manufacturer"] = {"id": manufacturers[0]["id"]}
            part_id = _mint_linkable(api, part_type_id, payload,
                                     _status_id(request.POST.get("status")),
                                     uploaded=request.POST.get("up") == "1",
                                     certified=request.POST.get("cert") == "1")
        except requests.RequestException as e:
            messages.error(request, f"HWDB rejected the new item — {_hwdb_error_detail(e)}")
            return redirect(page_url)
        except ValueError as e:
            messages.error(request, f"HWDB rejected the new item — {e}")
            return redirect(page_url)
        activity.log(inst, ActivityEvent.KIND_MINTED,
                     f"Item {part_id} minted",
                     part_id=part_id, part_type_id=part_type_id,
                     actor=activity.actor_of(request))
        linked, child_errors = _mint_children(api, inst, request, part_id, connectors,
                                              mint, institution, records) if mint else ({}, [])
        for ptid in [part_type_id] + [c["type_id"] for c in mint]:
            try:
                # Mirror the new item(s) right away (incremental = detail + tests
                # for unknown PIDs only) so the type page lists them without a
                # manual "sync new" (#97 review).
                for _ in sync_test_events(settings.HWDB_PROFILES[inst]["api"],
                                          bearer, ptid, instance=inst,
                                          mode="incremental"):
                    pass
            except Exception as e:
                logger.warning("post-create sync for %s failed: %s", ptid, e)
        _remember_institution(request, inst, institution["id"])
        with_children = (f", with {len(linked)} sub-component{'s' if len(linked) != 1 else ''} "
                         f"minted and linked ({', '.join(f'{p}: {linked[p]}' for p in linked)})"
                         if linked else "")
        messages.success(request, f"Item {part_id} minted in the {inst} HWDB{with_children}.")
        for err in child_errors:
            messages.error(request, f"Sub-component — {err}")
        # #110: arrived via a checklist's PID chooser — continue into THAT
        # checklist; else the #97 rule (single checklist, or the part page).
        via = request.POST.get("checklist") or ""
        if via in checklist_names:
            url = _rev(request, "explore:checklist", args=[part_id, via])
            # #159: filled offline under a placeholder — the new item's page
            # takes over those values (and cached photos) on the device
            frm = request.POST.get("from") or ""
            if _PLACEHOLDER.fullmatch(frm):
                url += "?" + urlencode({"from": frm})
            return redirect(url)
        if len(checklist_names) == 1:
            return redirect(_rev(request, "explore:checklist",
                                 args=[part_id, checklist_names[0]]))
        return redirect(_rev(request, "explore:part", args=[part_id]))

    via = request.GET.get("checklist") or ""
    frm = request.GET.get("from") or ""
    return render(request, "explore/item_create.html", {
        "via_from": frm if _PLACEHOLDER.fullmatch(frm) else "",
        "sidebar": navigation.sidebar_tree(inst, {}),
        "part_type_id": part_type_id,
        "inst_pick": _inst_pick(insts := _institution_options(api), "institution_id",
                                sel=_default_institution(request, api, inst, insts)),
        "checklist_names": checklist_names,
        "via_checklist": via if via in checklist_names else "",
        "spec_template": json.dumps(template, indent=2, ensure_ascii=False),
        "spec_has_data": has_data,
        "spec_data_list": isinstance(template.get("DATA"), list),   # Hajime's 2023 convention
        "can_define_type_data": (not has_data) and may_define,
        "child_types": child_types,
        "status_options": checklistforms.STATUS_OPTIONS,
        "item_status": NEW_ITEM_STATUS,
        "is_arch": is_arch,
        "role_gate": _type_role_gate(request, inst, api, part_type_id, type_record.get("data")),
    })


NEW_ITEM_STATUS = 110   # Waiting on QA/QC Tests — linkable (HWDB links 100/110/120/140 only), awaiting its tests


def _status_id(raw) -> int:
    """A posted status id when it is one HWDB knows, else the new-item default."""
    try:
        sid = int(raw or NEW_ITEM_STATUS)
    except (TypeError, ValueError):
        return NEW_ITEM_STATUS
    return sid if sid in {o["value"] for o in checklistforms.STATUS_OPTIONS} else NEW_ITEM_STATUS


def _child_types(inst, connectors: dict, remembered: dict) -> list[dict]:
    """#167: a type's positions grouped by the child type they accept —
    ``[{key, type_id, name, positions, checked, status_id, qaqc_uploaded,
    certified_qaqc}]`` in position order, pre-filled from the remembered
    choice (else unticked, Waiting on QA/QC, flags off); untyped positions
    are skipped (nothing to mint for them). A position accepting several
    types (#210) is a row of its own, keyed ``pos:<name>``, with ``choices``
    — the form asks which type to mint, the remembered one preselected."""
    names = dict(HierarchyNode.for_instance(inst)
                 .filter(level=HierarchyNode.LEVEL_TYPE, part_type_id__in=parts.child_types(connectors))
                 .values_list("part_type_id", "name"))
    out: dict[str, dict] = {}
    for pos, v in sorted(connectors.items(), key=lambda kv: natural_key(kv[0])):
        types = parts.accepted_types(v)
        if not types:
            continue
        key = types[0] if len(types) == 1 else f"pos:{pos}"
        if key not in out:
            r = remembered.get(key) or {}
            tid = r["type_id"] if r.get("type_id") in types else types[0]
            out[key] = {"key": key, "type_id": tid, "name": names.get(tid) or tid, "positions": [],
                        "checked": key in remembered,
                        "status_id": r.get("status_id", NEW_ITEM_STATUS),
                        "qaqc_uploaded": bool(r.get("qaqc_uploaded")),
                        "certified_qaqc": bool(r.get("certified_qaqc"))}
            if len(types) > 1:
                out[key]["choices"] = [{"id": t, "name": names.get(t) or t} for t in types]
        out[key]["positions"].append(pos)
    return list(out.values())


def _child_choice(post, c: dict) -> dict:
    """The form's choice for one row: status (a known id, else the default),
    the two QA/QC flags and, for a position accepting several types (#210),
    which of them to mint."""
    k = c["key"]
    out = {**c, "status_id": _status_id(post.get(f"status_{k}")),
           "qaqc_uploaded": post.get(f"up_{k}") == "1",
           "certified_qaqc": post.get(f"cert_{k}") == "1"}
    pick = next((o for o in c.get("choices", ()) if o["id"] == (post.get(f"type_{k}") or "").upper()), None)
    if pick:
        out["type_id"], out["name"] = pick["id"], pick["name"]
    return out


EMPTY_TEMPLATE_MSG = ("its Item Specs template is empty, so HWDB can’t create items of it — "
                      "an HWDB administrator must define it first (the type’s New-item page offers this)")


def _child_type_records(api, request, inst, children) -> tuple[dict, list[str]]:
    """#167: the chosen child types' ``(datasheet template, manufacturers)``
    by type id, read BEFORE the parent is minted so a type HWDB can't mint
    stops everything (else the parent stands with empty positions —
    Anselmo's D00800100002-00007, dev 2026-09-19). A type whose datasheet
    is EMPTY is such a type: HWDB refuses every create payload for it
    ({} → "a 'specifications' object matching the ComponentType definition
    is required", {"DATA": {}} → "missing fields", dev probe 2026-09-19).
    Administrators (and architects) get DATA defined on it here (#100);
    others are told."""
    records, errors = {}, []
    for c in children:
        try:
            rec = api.get_component_type(c["type_id"])
        except requests.RequestException as e:
            errors.append(f"{c['name']}: couldn’t read the type — {_hwdb_error_detail(e)}")
            continue
        # Chao 2026-09-23: the child type's own roles gate its mint — a refusal
        # after the parent is minted would leave it standing with empty positions
        gate = _type_role_gate(request, inst, api, c["type_id"], rec.get("data") if isinstance(rec, dict) else None)
        if gate and not gate["required"]:
            errors.append(f"{c['name']}: its type lists no HWDB roles, so HWDB refuses minting its items — "
                          f"an HWDB administrator must add roles to the type first")
            continue
        if gate:
            errors.append(f"{c['name']}: minting its items needs one of the HWDB roles "
                          f"{', '.join(gate['required'])} — your account holds {', '.join(gate['mine']) or 'no roles'}")
            continue
        template = _spec_template(rec)
        if not template:
            if not _may_patch_type(request, inst, api):
                errors.append(f"{c['name']}: {EMPTY_TEMPLATE_MSG}")
                continue
            derr = _define_type_spec_data(api, c["type_id"], rec)
            if derr:
                errors.append(f"{c['name']}: its Item Specs template is empty and HWDB "
                              f"rejected defining it — {derr}")
                continue
            template = {"DATA": {}}
        records[c["type_id"]] = (template, (rec.get("data") or {}).get("manufacturers") or [])
    return records, errors


def _mint_children(api, inst, request, parent_pid, connectors, children, institution, records):
    """#167: mint one item of each chosen child type per position that
    accepts it — same institution as the parent, serial ``<parent>-<position>``,
    the child type's own datasheet and single manufacturer, born with the
    chosen status + QA/QC flags (``_mint_linkable``) (default Waiting on QA/QC; the form's
    "virtual part" preset is Passed All + uploaded + certified, Hajime's
    rule for bureaucratic parts nobody tests; HWDB links only statuses
    100/110/120/140), then ONE subcomponents PATCH linking them all.
    ``records`` = ``_child_type_records``' output. Returns ``({position:
    pid}, [error, …])``; a failed child leaves its position empty, the
    parent stands."""
    minted: dict[str, str] = {}
    errors: list[str] = []
    for c in children:
        template, mans = records[c["type_id"]]   # read up front by _child_type_records
        for pos in c["positions"]:
            comment = f"Sub-component of {parent_pid}, position {pos}"
            payload = {"component_type": {"part_type_id": c["type_id"]},
                       "country_code": institution["country_code"],
                       "institution": {"id": institution["id"]},
                       "serial_number": f"{parent_pid}-{pos}", "comments": comment,
                       "specifications": template}
            if len(mans) == 1 and mans[0].get("id") is not None:
                payload["manufacturer"] = {"id": mans[0]["id"]}
            try:
                pid = _mint_linkable(api, c["type_id"], payload, c["status_id"],
                                     uploaded=c["qaqc_uploaded"], certified=c["certified_qaqc"])
            except requests.RequestException as e:
                errors.append(f"{c['name']} for position “{pos}”: {_hwdb_error_detail(e)}")
                continue
            except ValueError as e:
                errors.append(f"{c['name']} for position “{pos}”: {e}")
                continue
            minted[pos] = pid
            activity.log(inst, ActivityEvent.KIND_MINTED,
                         f"Item {pid} minted as {parent_pid}'s “{pos}”",
                         part_id=pid, part_type_id=c["type_id"], actor=activity.actor_of(request))
    if minted:
        try:
            body = api.patch_subcomponents(parent_pid, {
                "component": {"part_id": parent_pid},
                "subcomponents": {pos: minted.get(pos) for pos in connectors}})
            if body.get("status") != "OK":
                errors.append(f"linking failed — {body.get('data') or body}")
        except requests.RequestException as e:
            errors.append(f"linking failed — {_hwdb_error_detail(e)}")
    return minted, errors


def _define_type_spec_data(api, part_type_id, type_record) -> str | None:
    """#100: add ``"DATA": {}`` to the type's Item Specs template (its
    datasheet) — merged, never replacing existing keys — via the architect
    PATCH envelope. HWDB validates every item's specification keys against
    this template, so DATA must exist HERE before any item can carry it.
    Error string or None."""
    record = type_record.get("data") or {}
    payload = _type_patch_envelope(record, {})
    # HWDB refuses ANY connectors echo once items occupy the positions ("The
    # connectors are already in use! Cannot be modified!", dev 2026-08-26) —
    # a datasheet-only change must leave them out of the body entirely
    del payload["connectors"]
    ds = payload["properties"]["specifications"]["datasheet"]
    payload["properties"]["specifications"]["datasheet"] = {**ds, "DATA": {}}   # copy — the
    # envelope shares the record's dict, which the caller's template also uses
    try:
        body = api.patch_component_type(part_type_id, payload)
    except requests.RequestException as e:
        return _hwdb_error_detail(e)
    return None if body.get("status") == "OK" else str(body.get("data") or body)


def _ensure_spec_data(request, api, part_type_id) -> str | None:
    """#100: the Item-Specs twin of ``_ensure_test_type`` — before a checklist
    writes "→ Specs" values, the type's template must define DATA. Architects
    get it added on first use; anyone else gets told what's missing (HWDB
    would otherwise refuse with "missing fields: {'DATA'}"). Error or None."""
    try:
        type_record = api.get_component_type(part_type_id)
    except requests.RequestException as e:
        return _hwdb_error_detail(e)
    if isinstance(_spec_template(type_record).get("DATA"), dict):
        return None
    if not _may_patch_type(request, instance_of(request), api):
        return (f"the type {part_type_id}'s Item Specs template has no DATA object, "
                f"which “→ Specs” fields need — an HWDB administrator must define it "
                f"first (the type's New-item page offers this)")
    return _define_type_spec_data(api, part_type_id, type_record)


@login_not_required
@fnal_login_required
@require_POST
def explore_test_date_view(request, part_type_id):
    """#146: set (``path`` JSON list, ``style``, ``day_first``) or clear
    (``action=clear``) the type's physics test-date field from the Type
    View — architects on write instances, like the other type-level edits.
    The Tests chart re-bins on the next Full re-sync (the date is stamped
    at sync time); the code registry stays as the fallback."""
    inst = instance_of(request)
    nxt = request.POST.get("next") or ""
    back = nxt if url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}) \
        else _rev(request, "explore:home")
    if inst not in settings.HWDB_WRITE_INSTANCES:
        return HttpResponseForbidden("Type settings are not enabled here.")
    if not _is_architect(request, inst):
        return HttpResponseForbidden("Setting the test-date field needs the HWDB architect role.")
    actor = activity.actor_of(request)
    if request.POST.get("action") == "clear":
        TestDateSetting.for_instance(inst).filter(part_type_id=part_type_id).delete()
        spec = events.test_date_spec(inst, part_type_id)
        activity.log(inst, ActivityEvent.KIND_CURATION,
                     f"{part_type_id}: test-date field cleared",
                     part_type_id=part_type_id, actor=actor)
        messages.success(request, "Test-date field cleared — a Full re-sync re-bins the Tests chart on "
                         + (f"the built-in “{spec['label']}”." if spec else "the HWDB record date."))
        return redirect(back)
    try:
        path = json.loads(request.POST.get("path") or "")
    except ValueError:
        path = None
    style = request.POST.get("style") or ""
    if (not isinstance(path, list) or not path or not all(isinstance(seg, str) and seg for seg in path)
            or style not in dict(TestDateSetting.STYLES)):
        messages.error(request, "Pick a date field and its format.")
        return redirect(back)
    row, _ = TestDateSetting.objects.update_or_create(
        instance=inst, part_type_id=part_type_id,
        defaults={"path": path, "style": style, "day_first": bool(request.POST.get("day_first")),
                  "updated_by": actor})
    activity.log(inst, ActivityEvent.KIND_CURATION,
                 f"{part_type_id}: test-date field set to “{row.label}”",
                 part_type_id=part_type_id, actor=actor)
    messages.success(request, f"Test-date field set to “{row.label}” — run a Full re-sync to "
                              f"re-bin the Tests chart.")
    return redirect(back)


@login_not_required
@fnal_login_required
@require_POST
def explore_type_class_view(request, part_type_id):
    """The type page's classification dropdown (Chao 2026-10-08): ``class`` =
    ``none`` / ``shipping`` (#101) / ``consortium`` (#199) — the override
    rows follow, the yaml baselines are read-only (the dropdown is disabled
    on a yaml-curated type; a stray POST is refused). Architects on write
    instances, like every type-level edit."""
    inst = instance_of(request)
    nxt = request.POST.get("next") or ""
    back = nxt if url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}) \
        else _rev(request, "explore:home")
    want = request.POST.get("class") or "none"
    if want not in ("none", "shipping", "consortium"):
        return HttpResponseBadRequest("class must be none, shipping or consortium")
    if inst not in settings.HWDB_WRITE_INSTANCES:
        return HttpResponseForbidden("Type classification is not enabled here.")
    if not _is_architect(request, inst):
        return HttpResponseForbidden("Classifying types needs the HWDB architect role.")
    ship = ShippingTypeOverride.for_instance(inst).filter(part_type_id=part_type_id)
    cons = ConsortiumTypeOverride.for_instance(inst).filter(part_type_id=part_type_id)
    yaml_locked = ((curation.is_shipping_type(inst, part_type_id) and not ship.exists())
                   or (curation.is_consortium_type(inst, part_type_id) and not cons.exists()))
    if yaml_locked:
        messages.error(request, f"{part_type_id} is curated in curation.yaml — edit the yaml to change it.")
        return redirect(back)
    actor = activity.actor_of(request)
    changed = []
    if want != "shipping" and ship.exists():
        ship.delete()
        changed.append(f"{part_type_id} removed from the shipping types")
    if want != "consortium" and cons.exists():
        cons.delete()
        changed.append(f"{part_type_id} unmarked as a consortium type")
    if want == "shipping" and not curation.is_shipping_type(inst, part_type_id):
        ShippingTypeOverride.objects.create(instance=inst, part_type_id=part_type_id, added_by=actor)
        changed.append(f"{part_type_id} added to the shipping types")
    if want == "consortium" and not curation.is_consortium_type(inst, part_type_id):
        ConsortiumTypeOverride.objects.create(instance=inst, part_type_id=part_type_id, added_by=actor)
        changed.append(f"{part_type_id} marked as a consortium type")
    for line in changed:
        activity.log(inst, ActivityEvent.KIND_CURATION, line, part_type_id=part_type_id, actor=actor)
    if not changed:
        messages.info(request, f"{part_type_id} is unchanged.")
    elif want == "shipping":
        messages.success(request, f"{part_type_id} is now a shipping type — run its sync to "
                                  f"mirror its boxes.")
    elif want == "consortium":
        messages.success(request, f"{part_type_id} is now a consortium type — its production "
                                  f"status shows on the Production page.")
    else:
        messages.success(request, f"{part_type_id} has no classification now.")
    return redirect(back)


@login_not_required
@fnal_login_required
@require_POST
def explore_shipping_type_toggle_view(request, part_type_id):
    """#101: promote a type to a shipping type (or undo that) from its type
    page — an ``ShippingTypeOverride`` row over curation.yaml's baseline.
    Architects on write instances (the same gate as the other type-level
    edits). Yaml-curated types are read-only here."""
    inst = instance_of(request)
    nxt = request.POST.get("next") or ""
    back = nxt if url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}) \
        else _rev(request, "explore:home")
    if inst not in settings.HWDB_WRITE_INSTANCES:
        return HttpResponseForbidden("Shipping-type curation is not enabled here.")
    if not _is_architect(request, inst):
        return HttpResponseForbidden("Curating shipping types needs the HWDB architect role.")
    rows = ShippingTypeOverride.for_instance(inst).filter(part_type_id=part_type_id)
    actor = activity.actor_of(request)
    if request.POST.get("action") == "remove":
        if not rows.exists():
            messages.error(request, f"{part_type_id} is curated in curation.yaml — it can't be "
                                    f"removed from Shipments here.")
            return redirect(back)
        rows.delete()
        activity.log(inst, ActivityEvent.KIND_CURATION,
                     f"{part_type_id} removed from the shipping types",
                     part_type_id=part_type_id, actor=actor)
        messages.success(request, f"{part_type_id} is no longer a shipping type.")
        return redirect(back)
    if curation.is_shipping_type(inst, part_type_id):
        messages.info(request, f"{part_type_id} is already a shipping type.")
        return redirect(back)
    ShippingTypeOverride.objects.create(instance=inst, part_type_id=part_type_id,
                                        added_by=actor)
    activity.log(inst, ActivityEvent.KIND_CURATION,
                 f"{part_type_id} added to the shipping types",
                 part_type_id=part_type_id, actor=actor)
    messages.success(request, f"{part_type_id} is now a shipping type — run its sync to "
                              f"mirror the boxes onto the Shipments tab.")
    return redirect(back)


@login_not_required
@fnal_login_required
@require_POST
def explore_part_edit_view(request, part_id):
    """#104: save the item's standard HWDB fields from the part page — one
    PATCH of exactly the fields that changed (same diff as the checklist's
    Item card, #103). Any FNAL-linked user on a write instance; HWDB
    enforces its own roles."""
    inst = instance_of(request)
    part_url = _rev(request, "explore:part", args=[part_id])
    ptid = part_id.rsplit("-", 1)[0]
    if inst not in settings.HWDB_WRITE_INSTANCES:
        return HttpResponseForbidden("Item edits are not enabled here.")
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        link = reverse("hwdb:link")
        return redirect(f"{link}?{urlencode({'next': part_url, 'reason': 'expired'})}")
    except FnalUnavailable:
        messages.error(request, FNAL_UNAVAILABLE)
        return redirect(part_url)
    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)
    try:
        item = api.get_component(part_id).get("data") or {}
    except requests.RequestException as e:
        messages.error(request, f"Couldn’t read the item — {_hwdb_error_detail(e)}")
        return redirect(part_url)
    fields = [f for f in checklistforms.ITEM_FIELDS if f not in ("location", "test_comments")]
    iv = checklistforms.item_values({"item_fields": fields}, request.POST, item,
                                    _checklist_item_opts(api, ptid, {"item_fields": ["manufacturer"]}))
    if not iv or not iv["patch"]:
        messages.info(request, "Nothing changed.")
        return redirect(part_url)
    try:
        body = api.patch_component(part_id, {"part_id": part_id, **iv["patch"]})
        ok, detail = body.get("status") == "OK", body.get("data")
    except requests.RequestException as e:
        ok, detail = False, _hwdb_error_detail(e)
    if not ok:
        messages.error(request, f"HWDB rejected the update — {detail}")
        return redirect(f"{part_url}?edit=1")
    changed = ", ".join(checklistforms.ITEM_FIELD_LABELS.get(
        {"comments": "item_comments"}.get(k, k), k) for k in iv["patch"])
    activity.log(inst, ActivityEvent.KIND_ITEM, f"{part_id}: {changed} updated",
                 part_id=part_id, part_type_id=ptid, actor=activity.actor_of(request))
    refresh_component_row(api, inst, part_id)   # keep the mirror row current (#110 review)
    messages.success(request, f"Updated {changed}.")
    return redirect(part_url)


def _part_write_api(request, part_id):
    """The client for a single-item write from the part page, or a response
    to return instead (writes off here, link expired, FNAL down)."""
    inst = instance_of(request)
    part_url = _rev(request, "explore:part", args=[part_id])
    if inst not in settings.HWDB_WRITE_INSTANCES:
        return None, HttpResponseForbidden("Item edits are not enabled here.")
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        link = reverse("hwdb:link")
        return None, redirect(f"{link}?{urlencode({'next': part_url, 'reason': 'expired'})}")
    except FnalUnavailable:
        messages.error(request, FNAL_UNAVAILABLE)
        return None, redirect(part_url)
    return FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer), None


def _test_type_lookup(api, ptid, create_comment=None):
    """``name -> test type id`` for the sheet helpers: the type's test types,
    created on first use when ``create_comment`` is given."""
    cache: dict[str, int | None] = {}

    def lookup(name):
        if name not in cache:
            if create_comment:
                err = _ensure_test_type(api, ptid, name, create_comment)
                if err:
                    raise sheetupload.SheetError(f"couldn’t create the “{name}” test type — {err}")
            try:
                rows = api.get_test_types(ptid).get("data") or []
            except requests.RequestException:
                rows = []
            cache[name] = next((r.get("id") for r in rows if isinstance(r, dict) and r.get("name") == name), None)
        return cache[name]
    return lookup


@login_not_required
@fnal_login_required
@require_POST
def explore_part_test_view(request, part_id):
    """Post one test record on this item from the part page: a test name,
    comments, and the data as an uploaded .json file or pasted JSON. The
    data goes under ``test_data.DATA`` (a document that is only ``{"DATA":
    …}`` is unwrapped first); a record of that type with the same DATA is
    left alone, and the test type is created on first use — the sheet
    uploader's rules (#178)."""
    inst = instance_of(request)
    part_url = _rev(request, "explore:part", args=[part_id])
    ptid = part_id.rsplit("-", 1)[0]
    api, resp = _part_write_api(request, part_id)
    if resp is not None:
        return resp
    name = (request.POST.get("test_name") or "").strip()[:200]
    f = request.FILES.get("file")
    raw = f.read().decode("utf-8-sig", errors="replace") if f else (request.POST.get("json") or "")
    if not name or not raw.strip():
        messages.error(request, "A test name and the JSON data are both needed.")
        return redirect(f"{part_url}?test=1")
    try:
        data = json.loads(raw)
    except ValueError as e:
        messages.error(request, f"That is not valid JSON — {e}.")
        return redirect(f"{part_url}?test=1")
    if isinstance(data, dict) and set(data) == {"DATA"}:
        data = data["DATA"]
    row = {"pid": part_id, "rec": {"test_name": name, "comments": (request.POST.get("comments") or "").strip(),
                                   "data": data}}
    try:
        _, done = sheetupload.apply_test_row(
            api, ptid, row, _test_type_lookup(api, ptid, "Created from the part page via HWDB Explorer"))
    except sheetupload.SheetError as e:
        messages.error(request, f"HWDB rejected the test record — {e}")
        return redirect(f"{part_url}?test=1")
    except requests.RequestException as e:
        messages.error(request, f"HWDB rejected the test record — {_hwdb_error_detail(e)}")
        return redirect(f"{part_url}?test=1")
    if done == ["already recorded"]:
        messages.info(request, f"A “{name}” record with exactly this data is already on {part_id}; nothing posted.")
    else:
        activity.log(inst, ActivityEvent.KIND_ITEM, f"{part_id}: “{name}” test record posted",
                     part_id=part_id, part_type_id=ptid, actor=activity.actor_of(request))
        messages.success(request, f"“{name}” test record posted on {part_id}.")
    return redirect(part_url)


@login_not_required
@fnal_login_required
@require_POST
def explore_part_attach_view(request, part_id):
    """Attach files to this item from the part page — or, with a test name,
    to its latest record of that test type — skipping a file whose name is
    already there (the sheet uploader's rules, #179). One line per file."""
    inst = instance_of(request)
    part_url = _rev(request, "explore:part", args=[part_id])
    ptid = part_id.rsplit("-", 1)[0]
    api, resp = _part_write_api(request, part_id)
    if resp is not None:
        return resp
    files = request.FILES.getlist("files")
    if not files:
        messages.error(request, "Pick at least one file.")
        return redirect(f"{part_url}?attach=1")
    name = (request.POST.get("test_name") or "").strip()
    comments = (request.POST.get("comments") or "").strip()
    lookup = _test_type_lookup(api, ptid)
    attached = []
    for f in files:
        row = {"pid": part_id, "rec": {"file": f.name, "save_as": f.name, "comments": comments,
                                       "test_name": name, "hist_order": 0}}
        ctype = mimetypes.guess_type(f.name)[0] or f.content_type or "application/octet-stream"
        try:
            _, done, _ = sheetupload.apply_image_row(api, row, f, ctype, lookup)
        except sheetupload.SheetError as e:
            messages.error(request, f"{f.name}: {e}")
            continue
        except requests.RequestException as e:
            messages.error(request, f"{f.name}: {_hwdb_error_detail(e)}")
            continue
        if done == ["already attached"]:
            messages.info(request, f"{f.name} is already attached; skipped.")
        else:
            attached.append(f.name)
    if attached:
        where = f"the latest “{name}” record of {part_id}" if name else part_id
        activity.log(inst, ActivityEvent.KIND_ITEM, f"{part_id}: {len(attached)} file{'s' if len(attached) != 1 else ''} attached",
                     part_id=part_id, part_type_id=ptid, actor=activity.actor_of(request))
        messages.success(request, f"Attached {', '.join(attached)} to {where}.")
    return redirect(part_url)


@login_not_required
@fnal_login_required
def explore_items_edit_view(request, part_type_id):
    """#166: set status, QA/QC flags, manufacturer or comments on many items
    at once (Hajime/Anselmo 2026-09-18: 13k SiPM boards uploaded as
    "Unknown" cannot be linked). A pasted list — PIDs, serials, PID ranges —
    is resolved against the mirror and previewed — after one sweep of the
    type's HWDB listing, which refreshes the mirror rows (status, flags,
    serial, parent) and gives the current comments and serial every
    bulk-update row must echo (or HWDB skips the row / nulls the serial); Apply is
    driven by the page in slices of ``itemsedit.CHUNK``, one HWDB
    ``bulk-update`` call per request, and the mirror rows follow at once.
    Any FNAL-linked user on a write instance; HWDB enforces its own roles."""
    inst = instance_of(request)
    page_url = _rev(request, "explore:items_edit", args=[part_type_id])
    if inst not in settings.HWDB_WRITE_INSTANCES:
        return HttpResponseForbidden("Item edits are not enabled here.")
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        if request.POST.get("step") == "apply":
            return JsonResponse({"error": "FNAL link expired — reload the page."}, status=401)
        link = reverse("hwdb:link")
        return redirect(f"{link}?{urlencode({'next': page_url, 'reason': 'expired'})}")
    except FnalUnavailable:
        if request.POST.get("step") == "apply":
            return JsonResponse({"error": FNAL_UNAVAILABLE}, status=503)
        messages.error(request, FNAL_UNAVAILABLE)
        return redirect(_rev(request, "explore:home"))
    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)
    manufacturers = _checklist_item_opts(
        api, part_type_id, {"item_fields": ["manufacturer"]}).get("manufacturers") or []
    node = (HierarchyNode.for_instance(inst)
            .filter(level=HierarchyNode.LEVEL_TYPE, part_type_id=part_type_id).first())
    post = request.POST if request.method == "POST" else {}
    rules = {k: (post.get(k) or "").strip() for k in ("f_status", "f_sn", "f_man", "f_creator")}
    step = post.get("step") or ""
    live = None
    if step != "apply":
        # the whole type's listing: refreshes the mirror (status, flags, serial,
        # parent, creator) so the rules and their counts see HWDB's current
        # values, and gives the comments + serial every bulk-update row echoes
        try:
            live = itemsedit.live_rows(
                api, part_type_id,
                make_api=lambda: FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer))
            events.refresh_from_listing(inst, part_type_id, live)
        except requests.RequestException as e:
            messages.error(request, f"Couldn’t read the items from HWDB — {_hwdb_error_detail(e)}")
    ctx = {"part_type_id": part_type_id, "type_name": node.name if node else "",
           "role_gate": _type_role_gate(request, inst, api, part_type_id),
           "status_options": checklistforms.STATUS_OPTIONS, "manufacturers": manufacturers,
           "flags": [(f, checklistforms.ITEM_FIELD_LABELS[f], post.get(f) or "")
                     for f in itemsedit.FLAGS],
           "post": post, "items_text": post.get("items") or "", "rules": rules,
           "rule_text": " · ".join(t for t in (
               rules["f_status"] and f"status {rules['f_status']}",
               rules["f_sn"] and f"serial {rules['f_sn']}",
               rules["f_man"] and f"manufacturer {rules['f_man']}",
               rules["f_creator"] and f"created by {rules['f_creator']}") if t),
           "statuses": itemsedit.facet(inst, part_type_id, "status"),
           "makers": itemsedit.facet(inst, part_type_id, "manufacturer"),
           "creators": itemsedit.facet(inst, part_type_id, "created_by"),
           "chunk": itemsedit.CHUNK}
    if step in ("preview", "apply"):
        patch, mirror, shown = itemsedit.changes(post, manufacturers)
        if not patch:
            if step == "apply":
                return JsonResponse({"error": "Pick at least one field to change."}, status=400)
            messages.error(request, "Pick at least one field to change.")
            return render(request, "explore/items_edit.html", ctx)
        ctx["shown"] = shown
    if step == "preview":
        if not itemsedit.entries(post.get("items")) and not any(rules.values()):
            messages.error(request, "Paste items or pick a match rule.")
            return render(request, "explore/items_edit.html", ctx)
        if live is None:   # the sweep failed — nothing safe to echo
            return render(request, "explore/items_edit.html", ctx)
        res = itemsedit.resolve(inst, part_type_id, post.get("items"), status=rules["f_status"],
                                sn=rules["f_sn"], manufacturer=rules["f_man"],
                                created_by=rules["f_creator"])
        missing = [r.part_id for r in res["rows"] if r.part_id not in live]
        res["rows"] = [r for r in res["rows"] if r.part_id in live]
        items = [(r.part_id, live[r.part_id].get("comments") or "",
                  live[r.part_id].get("serial_number") or "") for r in res["rows"]]
        ctx.update(preview=res, missing=missing, counts=itemsedit.status_counts(res["rows"]),
                   rows_json=json.dumps(items), pickable=len(items) <= itemsedit.PICK_MAX,
                   show_max=itemsedit.SHOW_MAX)
        return render(request, "explore/items_edit.html", ctx)
    if step == "apply":
        try:
            items = [(str(p), str(c), str(sn)) for p, c, sn in json.loads(post.get("rows") or "[]")]
        except (ValueError, TypeError):
            return HttpResponseBadRequest("rows")
        mirror_rows = list(HwdbComponentEvent.for_instance(inst)
                           .filter(part_type_id=part_type_id, part_id__in=[i[0] for i in items]))
        known = {r.part_id for r in mirror_rows}
        items = [i for i in items if i[0] in known][:itemsedit.CHUNK]
        if not items:
            return JsonResponse({"done": 0, "error": "No items to update."})
        rows = itemsedit.rows_for(items, patch, mirror_rows, manufacturers)
        try:
            body = api.bulk_update_components(part_type_id, {"data": rows})
            if body.get("status", "OK") != "OK":
                return JsonResponse({"done": 0, "error": str(body.get("data") or body)})
        except requests.RequestException as e:
            return JsonResponse({"done": 0, "error": _hwdb_error_detail(e)})
        done = [i[0] for i in items]
        if mirror:
            (HwdbComponentEvent.for_instance(inst)
             .filter(part_type_id=part_type_id, part_id__in=done)
             .update(updated=timezone.now(), **mirror))
        if post.get("first") == "1":
            activity.log(inst, ActivityEvent.KIND_ITEM,
                         f"{post.get('total') or len(done)} {part_type_id} items: {'; '.join(shown)}",
                         part_type_id=part_type_id, actor=activity.actor_of(request))
        return JsonResponse({"done": len(done)})
    return render(request, "explore/items_edit.html", ctx)


@login_not_required
@fnal_login_required
def explore_labels_view(request, part_type_id):
    """#175 (Hajime 2026-09-24): QR / bar-code label sheets for a list of the
    type's items — the utility's ``hwdb-labels`` in the Explorer. The list
    is the Edit items paste box (PIDs — of any type, repeated to print again
    (#208) — serials, ranges), an uploaded CSV /
    Excel column (``step=file`` returns it as text for the box) or rows
    ticked in the type's mirror table (``step=rows`` lists them); the layout
    is edited on the page and posted as JSON. ``step=preview`` renders the
    first item's label as a PNG and lists the record's fields for the text
    picker; ``step=pdf`` fetches every item and returns the sheets (the page
    fetches it and saves the blob, so a reload never re-posts). Every step
    answers JSON errors. Reads only, any FNAL-linked user, any instance."""
    inst = instance_of(request)
    page_url = _rev(request, "explore:labels", args=[part_type_id])
    post = request.POST if request.method == "POST" else {}
    step = post.get("step") or ""
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        if step:
            return JsonResponse({"error": "FNAL link expired — reload the page."}, status=401)
        link = reverse("hwdb:link")
        return redirect(f"{link}?{urlencode({'next': page_url, 'reason': 'expired'})}")
    except FnalUnavailable:
        if step:
            return JsonResponse({"error": FNAL_UNAVAILABLE}, status=503)
        messages.error(request, FNAL_UNAVAILABLE)
        return redirect(_rev(request, "explore:home"))
    ui = settings.HWDB_PROFILES[inst]["ui"]
    node = (HierarchyNode.for_instance(inst)
            .filter(level=HierarchyNode.LEVEL_TYPE, part_type_id=part_type_id).first())
    if step == "rows":
        rows = (HwdbComponentEvent.for_instance(inst).filter(part_type_id=part_type_id)
                .order_by("-part_id")
                .values_list("part_id", "serial_number", "status", "manufacturer", "institution"))
        return JsonResponse({"rows": list(rows)})
    if step == "file":
        f = request.FILES.get("file")
        if not f or f.size > labels.UPLOAD_MAX:
            return JsonResponse({"error": "Choose a CSV or Excel file under 5 MB."}, status=400)
        try:
            return JsonResponse({"text": labels.upload_entries(f.name, f.read())})
        except Exception as e:
            logger.warning("labels: upload parse failed: %s", e)
            return JsonResponse({"error": f"Couldn’t read {f.name}."}, status=400)
    ctx = {"part_type_id": part_type_id, "type_name": node.name if node else "",
           "type_url": navigation.leaf_path_for(inst, part_type_id) or "",
           "templates": {k: {"description": v["description"], "label size": v["label size"],
                             "units": labels.PAGE_SIZES[v["page size"]]["units"],
                             "page size": v["page size"], "h": v["horizontal offsets"],
                             "v": v["vertical offsets"]}
                         for k, v in labels.TEMPLATES.items()},
           "presets": labels.LAYOUTS,
           "element_types": labels.ELEMENT_TYPES, "alignments": labels.ALIGNMENTS,
           "fonts": labels.FONTS, "limit": labels.ITEMS_MAX,
           "standard_fields": labels.STANDARD_FIELDS}
    if step not in ("preview", "pdf"):
        return render(request, "explore/labels.html", ctx)
    try:
        layouts = json.loads(post.get("layouts") or "[]")
        assert isinstance(layouts, list) and layouts and all(isinstance(lay, dict) for lay in layouts)
        assert all(lay.get("sheet") is not None or lay.get("label template") in labels.TEMPLATES
                   for lay in layouts)
        shift = tuple(float(post.get(k) or 0) for k in ("shift_x", "shift_y"))
        assert all(abs(s) <= labels.SHIFT_MAX for s in shift)
    except (ValueError, AssertionError):
        return JsonResponse({"error": "Bad layout."}, status=400)
    try:
        for lay in layouts:
            if lay.get("sheet") is not None:
                labels.sheet_template(lay["sheet"])     # a custom sheet — ValueError says what is wrong
    except ValueError as e:
        return JsonResponse({"error": f"Sheet: {e}"}, status=400)
    res = labels.resolve_list(inst, part_type_id, post.get("items"))
    pids = res["pids"]
    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)
    if step == "preview":
        data, fields = None, []
        if pids:
            try:
                data = labels.get_item(api, pids[0])
                fields = labels.field_paths(data)
            except requests.RequestException as e:
                return JsonResponse({"error": f"Couldn’t read {pids[0]} — {_hwdb_error_detail(e)}"},
                                    status=502)
        if data is None:
            data = labels.item_data({"part_id": f"{part_type_id}-00000", "country_code": "US",
                                     "institution": {"id": 0},
                                     "component_type": {"part_type_id": part_type_id,
                                                        "name": ctx["type_name"]}})
        png = labels.preview_png(layouts[0], data, ui)
        return JsonResponse({"png": base64.b64encode(png).decode(), "n": len(pids),
                             "first": pids[0] if pids else "",
                             "fields": fields or labels.STANDARD_FIELDS,
                             "unmatched": res["unmatched"],
                             "shared": [sn for sn, _ in res["shared"]],
                             "repeats": res["repeats"], "types": len(res["types"]),
                             "over": max(0, len(pids) - labels.ITEMS_MAX)})
    if not pids:
        return JsonResponse({"error": "No items matched the list."}, status=400)
    pids = pids[:labels.ITEMS_MAX]
    distinct = list(dict.fromkeys(pids))   # a repeated item is read once, printed each time
    try:
        records = labels.fetch_items(
            distinct, lambda: FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer))
    except requests.RequestException as e:
        return JsonResponse({"error": f"Couldn’t read the items from HWDB — {_hwdb_error_detail(e)}"},
                            status=502)
    by_pid = dict(zip(distinct, records))
    items = [by_pid[pid] for pid in pids]
    pdf = labels.build_pdf(layouts, items, ui, intro=post.get("intro") == "1", shift_mm=shift)
    resp = HttpResponse(pdf, content_type="application/pdf")
    resp["Content-Disposition"] = f'attachment; filename="labels_{part_type_id}.pdf"'
    return resp


@login_not_required
@fnal_login_required
@require_POST
def explore_spec_delete_view(request, part_id):
    """#102: remove one key from the item's latest specifications DATA —
    ``label`` at the top level, or ``section`` + ``label`` for a nested
    checklist row (an emptied section goes too). Architects on write
    instances, non-shipping items only; datasheet-level keys are never
    touched (HWDB validates those against the type template)."""
    inst = instance_of(request)
    part_url = _rev(request, "explore:part", args=[part_id])
    ptid = part_id.rsplit("-", 1)[0]
    if inst not in settings.HWDB_WRITE_INSTANCES or curation.is_shipping_type(inst, ptid):
        return HttpResponseForbidden("Specification edits are not enabled here.")
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        link = reverse("hwdb:link")
        return redirect(f"{link}?{urlencode({'next': part_url, 'reason': 'expired'})}")
    except FnalUnavailable:
        messages.error(request, FNAL_UNAVAILABLE)
        return redirect(part_url)
    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)
    if not _is_architect(request, inst, api):
        return HttpResponseForbidden("Deleting specification rows needs the HWDB architect role.")
    section = (request.POST.get("section") or "").strip()
    label = (request.POST.get("label") or "").strip()
    shown = f"{section} › {label}" if section else label
    try:
        item = api.get_component(part_id).get("data") or {}
    except requests.RequestException as e:
        messages.error(request, f"Couldn’t read the item — {_hwdb_error_detail(e)}")
        return redirect(part_url)
    specs_list = item.get("specifications") or [{}]
    specs = specs_list[-1] if isinstance(specs_list[-1], dict) else {}
    data = specs.get("DATA") if isinstance(specs.get("DATA"), dict) else {}
    holder = data.get(section) if section else data
    if not (label and isinstance(holder, dict) and label in holder):
        messages.error(request, f"“{shown}” is not in this item's specifications DATA.")
        return redirect(part_url)
    del holder[label]
    if section and not holder:
        del data[section]
    specs["DATA"] = data
    manufacturer = item.get("manufacturer")
    try:
        body = api.patch_component(part_id, {
            "part_id": part_id,
            "comments": item.get("comments"),
            "manufacturer": {"id": manufacturer["id"]} if manufacturer else None,
            "serial_number": item.get("serial_number"),
            "specifications": specs,
        })
        ok, detail = body.get("status") == "OK", body.get("data")
    except requests.RequestException as e:
        ok, detail = False, _hwdb_error_detail(e)
    if not ok:
        messages.error(request, f"HWDB rejected the update — {detail}")
        return redirect(part_url)
    activity.log(inst, ActivityEvent.KIND_SPEC,
                 f"Removed “{shown}” from {part_id}'s specifications",
                 part_id=part_id, part_type_id=ptid, actor=activity.actor_of(request))
    messages.success(request, f"Removed “{shown}” from the item's specifications.")
    return redirect(part_url)


def _patch_item_flags(api, part_id, status_id, certified, uploaded, comment) -> None:
    """The Dashboard PATCHes the item's status + QA/QC flags with every
    signature; best-effort (the signature itself already landed)."""
    try:
        api.patch_component(part_id, {
            "part_id": part_id, "status": {"id": status_id},
            "certified_qaqc": certified, "qaqc_uploaded": uploaded,
            "comments": comment})
    except Exception as e:
        logger.warning("exec summary: item patch for %s failed: %s", part_id, e)


@login_not_required
@fnal_login_required
def explore_exec_summary_view(request, part_id):
    """The executive-summary page (issue #64) — the Dashboard's signing flow
    reimplemented: config-driven signees sign in rank order (each signature
    re-posts the consolidated "ES" test record and patches the item's
    status/flags), todos ride along, and once everyone has signed the
    summary PDF is generated (reportlab, DETAIL layout minus plots) and
    uploaded under the pre-shipping gate's naming convention. Without a
    config the page runs DEFAULT mode: one whoami signature, status/flag
    patch, and a minimal PDF. HWDB holds all state.

    POST actions: ``sign`` / ``default_sign`` / ``generate`` (optionally with
    a supplemental-material PDF appended to the summary) / ``reset`` /
    ``comment`` / ``upload_plot``.
    """
    inst = instance_of(request)
    part_url = _rev(request, "explore:part", args=[part_id])
    page_url = _rev(request, "explore:exec_summary", args=[part_id])
    ptid = part_id.rsplit("-", 1)[0]
    if inst not in settings.HWDB_WRITE_INSTANCES:
        return HttpResponseForbidden("Executive summaries are not enabled here.")

    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        link = reverse("hwdb:link")
        return redirect(f"{link}?{urlencode({'next': page_url, 'reason': 'expired'})}")
    except FnalUnavailable:
        messages.error(request, FNAL_UNAVAILABLE)
        return redirect(part_url)

    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)
    cfg, cfg_msg = execsummary.load_config(api, ptid)
    # Every item can carry an executive summary (2026-07-30, to exercise the
    # sub-component ES links): a type's ES_{ptid}_*.json config selects the
    # full DETAIL flow; any type without one just runs DEFAULT mode.

    if request.method == "POST":
        return _exec_summary_action(request, api, part_id, ptid, cfg,
                                    page_url)

    # ---- GET: assemble the signing page, all state live from HWDB ----
    images_rows = _safe_get_data(api.get_images, part_id)
    (es_list, saved_todos, comments_log, _saved_sub_es,
     saved_plot_fields) = execsummary.fetch_es_state(api, part_id)
    plot_blocks = (execsummary.resolve_plots(
        api, cfg, part_id, _children_of(api), images_rows,
        plot_fields=saved_plot_fields)
        if cfg and cfg["plots"] else [])
    full_name, role_ids, role_names = _whoami_context(api)
    signing = (execsummary.compute_status(
        cfg, es_list, role_ids, role_names,
        recorded=execsummary.recorded_signoffs(api, part_id, cfg))
        if cfg else None)
    try:
        comp = api.get_component(part_id).get("data") or {}
    except requests.RequestException:
        comp = {}
    status_name = (comp.get("status") or {}).get("name") if isinstance(comp.get("status"), dict) else comp.get("status")
    summaries = [i for i in images_rows
                 if (i.get("image_name") or "").lower().startswith(
                     f"executivesummary_{part_id.lower()}_")]
    summaries.sort(key=lambda i: i.get("created") or "", reverse=True)
    for s in summaries:
        # Short label for the selection list — the filenames all share the
        # long ExecutiveSummary_{pid}_ prefix, so show the posted time.
        s["label"] = ((s.get("created") or "")[:16].replace("T", " ")
                      or s.get("image_name"))
    return render(request, "explore/exec_summary.html", {
        "active_nav": "shipments",
        "sidebar": navigation.sidebar_tree(inst, {}),
        "part_id": part_id,
        "cfg": cfg, "cfg_msg": cfg_msg,
        "signing": signing,
        "notify": _es_notify(request, signing, part_id, page_url, es_list,
                             full_name),
        # Posting a standalone comment needs one of the configured signee
        # roles (Hajime 2026-07-30) — same competence as signing some row.
        # In DEFAULT mode (#86) anyone FNAL-linked may post, like the
        # default sign-off itself.
        "can_comment": (any(r["role_ok"] for r in signing["rows"])
                        if signing else True),
        "todos_checked": (saved_todos or {}).get("checked") or [],
        "comments_log": comments_log,
        "full_name": full_name,
        "status_options": execsummary.STATUS_OPTIONS,
        "status_current_id": execsummary.STATUS_ID_BY_LABEL.get(status_name),
        "certified": bool(comp.get("certified_qaqc")),
        "uploaded": bool(comp.get("qaqc_uploaded")),
        # #202: the item's and per-test-type comments as the PDF shows them;
        # the sub-components' ride in with the lazily loaded subtree pane
        "item_comments": execsummary.collect_comments(api, part_id, comp, []),
        "summaries": summaries,
        "plot_blocks": plot_blocks,
        "ptid": ptid,
    })


def _children_of(api):
    """Manifest-row lookup for ES plot sub_part_id addressing."""
    return lambda pid: current_manifest(_safe_get_data(api.get_subcomponents, pid))


def _es_notify(request, signing, part_id, page_url, es_list, full_name):
    """The "notify next signee(s)" mailto draft (#91, Hajime) — a prepared
    message to whoever is unsigned and whose turn it is (``rank_allowed``:
    the role gate applies to the caller, not the notify target). Like the
    shipping POC email, the app never sends mail itself. None when nothing
    is pending; with no email on file the draft opens with a blank "To".
    """
    if not signing or signing["all_signed"]:
        return None
    rows = [r for r in signing["rows"] if r["rank_allowed"] and not r["entry"]]
    if not rows:
        return None
    names = [r["name"] for r in rows]
    emails = []
    for r in rows:
        for e in r.get("emails") or []:
            if e not in emails:
                emails.append(e)
    signed = [e for e in es_list or []
              if isinstance(e, dict) and (e.get("signature") or "").strip()]
    last = max(signed, key=lambda e: e.get("timestamp") or "") if signed else None
    body = (
        f"Dear {', '.join(names)},\n\n"
        f"The executive summary for {part_id} is ready for your signature.\n"
        + (f"“{last.get('name')}” signed as {last.get('signature')} at "
           f"{last.get('timestamp')}.\n" if last else "")
        + f"\nSign it here: {request.build_absolute_uri(page_url)}\n\n"
        f"Sincerely,\n\n{full_name}\n"
    )
    subject = f"Executive summary for {part_id} awaits your signature"
    # subject/body ride along raw for the copy-paste block (no mail client).
    return {"names": names, "emails": emails, "subject": subject, "body": body,
            "url": checklists.mailto_url(",".join(emails), subject, body)}


def _has_es_map(api, pids) -> dict:
    """pid → True when the item already has a generated
    ``ExecutiveSummary_*.pdf`` attachment (None = fetch failed), checked in
    parallel."""
    def _check(cli, pid):
        return any((i.get("image_name") or "").lower().startswith(
            f"executivesummary_{pid.lower()}_")
            for i in (cli.get_images(pid).get("data") or []))
    return parts.fetch_map(api, _check, pids)


def _es_link_subtree(request, api, part_id) -> tuple[list[dict], bool]:
    """The direct sub-components for the PDF's Sub-components table, each
    child that already HAS a generated executive summary linking its
    images page in the FNAL HWDB web UI, where the ES PDFs are listed —
    a permanent host, unlike this app's (Chao 2026-07-31: a locally
    generated PDF was baking 127.0.0.1 proxy links into HWDB). No
    login-free direct PDF URL exists (``/img/{id}`` demands a bearer,
    probed 2026-07-31), so the images page is the closest stable target."""
    ui = settings.HWDB_PROFILES[instance_of(request)]["ui"]
    rows, truncated = subtree_rows(api, part_id)
    es = _has_es_map(api, [r["part_id"] for r in rows])
    for r in rows:
        if es.get(r["part_id"]) and r.get("component_id"):
            r["es_url"] = f"{ui}/view/images/component/{r['component_id']}"
    return rows, truncated


@login_not_required
@fnal_login_required
def explore_es_config_view(request, part_type_id):
    """Structured editor for a type's ES config: consortium/description,
    todos, signees, references, plots, plus arbitrary extra fields. Saving
    posts a NEW ``ES_{ptid}_{ts}.json`` onto the type (newest wins — HWDB
    keeps every version). A type with no config starts from the template;
    saving one is what marks the type as carrying an executive summary."""
    inst = instance_of(request)
    page_url = _rev(request, "explore:es_config", args=[part_type_id])
    if inst not in settings.HWDB_WRITE_INSTANCES:
        return HttpResponseForbidden("ES configs can only be edited on the dev instance.")

    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        link = reverse("hwdb:link")
        return redirect(f"{link}?{urlencode({'next': page_url, 'reason': 'expired'})}")
    except FnalUnavailable:
        messages.error(request, FNAL_UNAVAILABLE)
        return redirect(_rev(request, "explore:home"))
    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)

    next_url = request.POST.get("next") or request.GET.get("next") or ""
    back = f"{page_url}?{urlencode({'next': next_url})}" if next_url else page_url
    wb = (request.POST.get("ui") or request.GET.get("ui")) == "wb"   # #205: the workbench layout
    if wb:
        back += ("&" if "?" in back else "?") + "ui=wb"

    if request.method == "POST":
        try:
            cfg = json.loads(request.POST.get("config_json") or "")
        except ValueError as e:
            messages.error(request, f"The config isn’t valid JSON — {e}")
            return redirect(back)
        if not isinstance(cfg, dict):
            messages.error(request, "The config must be a JSON object.")
            return redirect(back)
        # Required field, auto-derivable — fill it in rather than reject.
        cfg.setdefault("component_type_id", part_type_id)
        name = f"ES_{part_type_id}_{timezone.now():{execsummary.FILENAME_TS_FMT}}.json"
        try:
            body = api.post_component_type_image(
                part_type_id, io.BytesIO(json.dumps(cfg, indent=2).encode()), name,
                comments="Executive Summary config (Explorer editor)")
        except requests.RequestException as e:
            messages.error(request, f"HWDB rejected the config — {_hwdb_error_detail(e)}")
            return redirect(back)
        if body.get("status") != "OK":
            messages.error(request, f"HWDB rejected the config — {body.get('data') or body}")
            return redirect(back)
        messages.success(request, f"Config posted as {name} — it now applies to "
                                  f"every {part_type_id} item.")
        activity.log(inst, ActivityEvent.KIND_ES,
                     f"ES config updated for type {part_type_id}",
                     part_type_id=part_type_id,
                     actor=activity.actor_of(request))
        # #86 (Hajime): signatures live in an "ES" test record, so make sure
        # the test type exists as soon as the type carries a config. A
        # failure only warns — the signing path still self-heals.
        err = _ensure_es_test_type(api, part_type_id)
        if err:
            messages.warning(request, f"Heads-up — the “ES” test type isn’t in "
                                      f"place yet ({err}). It will be retried "
                                      f"at the first signature.")
        return redirect(next_url or back)

    raw, current_name = execsummary.load_raw_config(api, part_type_id)
    return render(request, "explore/es_config.html", {
        "sidebar": None if wb else navigation.sidebar_tree(inst, {}),
        "part_type_id": part_type_id,
        "current_name": current_name,
        "initial": (raw if raw is not None else
                    {**execsummary.CONFIG_TEMPLATE, "component_type_id": part_type_id}),
        "is_new": raw is None,
        "next": next_url,
        "wb": wb,
    })


@login_not_required
@fnal_login_required
def explore_es_preview_view(request, part_type_id):
    """The ES config workbench's preview (#205): the ES page's cards drawn
    from the posted config alone — sign-off rows, slots with their field
    labels and a placeholder where each image goes — never touching HWDB.
    With ``pid`` the same cards resolve against that item (recorded
    sign-offs, field values, tables, plots), as the ES page would."""
    inst = instance_of(request)
    if request.method != "POST" or inst not in settings.HWDB_WRITE_INSTANCES:
        return HttpResponseForbidden("Preview is POST-only, on the dev instance.")
    try:
        raw = json.loads(request.POST.get("config_json") or "")
    except ValueError as e:
        return render(request, "explore/_es_preview.html", {"bad_json": str(e)})
    cfg = execsummary._normalize(raw if isinstance(raw, dict) else {})
    pid = (request.POST.get("pid") or "").strip()
    recorded, blocks, item_error = {}, [], None
    if pid:
        try:
            api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], mint_for(request))
            recorded = execsummary.recorded_signoffs(api, pid, cfg)
            saved = execsummary.fetch_es_state(api, pid)[4]
            blocks = execsummary.resolve_plots(api, cfg, pid, _children_of(api),
                                               _safe_get_data(api.get_images, pid),
                                               plot_fields=saved)
        except (FnalLinkRequired, FnalUnavailable) as e:
            item_error = f"HWDB unavailable ({e.__class__.__name__}) — showing the config alone."
    if not blocks:   # config alone: every slot, no values
        blocks = [{**p, "pid": pid, "fields": [{**f, "value": None} for f in p["fields"]]}
                  for p in cfg["plots"]]
    return render(request, "explore/_es_preview.html", {
        "cfg": cfg, "pid": pid, "item_error": item_error,
        "signing": execsummary.compute_status(cfg, [], set(), {}, recorded=recorded),
        "plot_blocks": blocks,
    })


def _exec_summary_action(request, api, part_id, ptid, cfg, page_url):
    """Dispatch one executive-summary POST action; always lands back on the
    page with flash messages."""
    action = request.POST.get("action") or ("sign" if request.POST.get("sign") else "")
    inst = instance_of(request)

    def _form_flags():
        try:
            sid = int(request.POST.get("status_id") or 0)
        except ValueError:
            sid = 0
        return (sid, bool(request.POST.get("certified")),
                bool(request.POST.get("uploaded")))

    if action == "default_sign":  # no-config mode: sign + patch + PDF, one shot
        full_name, _ids, _names = _whoami_context(api)
        sid, certified, uploaded = _form_flags()
        missing = [label for ok, label in ((certified, "“Certified QA/QC”"),
                                           (uploaded, "“All QA/QC Uploaded”")) if not ok]
        if missing:
            messages.error(request, "Both QA/QC flags must be confirmed before "
                                    "signing — still unchecked: " + ", ".join(missing) + ".")
            return redirect(page_url)
        ts = timezone.localtime().strftime(execsummary.TIMESTAMP_FMT)
        comments = (request.POST.get("comments") or "").strip() or f"signed by {full_name}"
        _patch_item_flags(api, part_id, sid, certified, uploaded, comments)
        signinfo = {"signature": full_name, "comments": comments, "timestamp": ts,
                    "status_label": execsummary.STATUS_LABEL_BY_ID.get(sid, "Unknown"),
                    "certified_flag": certified, "uploaded_flag": uploaded,
                    "instance": instance_of(request),
                    # the QR target: the FNAL HWDB record is permanent; this
                    # app's hostname may change (Chao 2026-07-31)
                    "part_url": (f"{settings.HWDB_PROFILES[instance_of(request)]['ui']}"
                                 f"/edit/component/{part_id}")}
        # The comments log rides into the DEFAULT PDF too (#86).
        _es, _td, def_log, _se, _pf = execsummary.fetch_es_state(api, part_id)
        subtree = _es_link_subtree(request, api, part_id)
        try:
            comp = api.get_component(part_id).get("data") or {}
        except requests.RequestException:
            comp = {}
        pdf_bytes = execsummary.build_default_pdf(
            part_id, signinfo, subtree, log=def_log,
            comments=execsummary.collect_comments(api, part_id, comp, subtree[0]),   # #202
            sub_logs=execsummary.collect_sub_logs(api, subtree[0]))
        name = f"ExecutiveSummary_{part_id}_{timezone.now():{execsummary.FILENAME_TS_FMT}}.pdf"
        err = _upload_summary_pdf(api, part_id, io.BytesIO(pdf_bytes), name)
        if err:
            messages.error(request, f"Summary PDF upload failed — {err}")
        else:
            messages.success(request, f"Signed and posted {name}.")
            activity.log(inst, ActivityEvent.KIND_ES,
                         f"{part_id}: Executive Summary (default) signed and posted",
                         part_id=part_id, part_type_id=ptid,
                         actor=activity.actor_of(request))
        return redirect(page_url)

    if action == "comment":
        # Standalone comment (Hajime 2026-07-30): posts at any time,
        # independent of signing — only the log changes. With a config it
        # needs one of the configured signee roles; in DEFAULT mode (#86)
        # any FNAL-linked user may post, the same competence as the
        # default sign-off itself.
        (es_list, saved_todos, comments_log, saved_sub_es,
         saved_plot_fields) = execsummary.fetch_es_state(api, part_id)
        full_name, role_ids, _names = _whoami_context(api)
        if cfg is not None:
            status = execsummary.compute_status(cfg, es_list, role_ids)
            if not any(r["role_ok"] for r in status["rows"]):
                messages.error(request, "Posting a comment needs one of the "
                                        "configured signee roles.")
                return redirect(page_url)
        text = (request.POST.get("comment_text") or "").strip()
        if not text:
            messages.error(request, "Type a comment first.")
            return redirect(page_url)
        try:
            comp = api.get_component(part_id).get("data") or {}
        except requests.RequestException:
            comp = {}
        who = full_name or request.user.get_username()
        new_log = execsummary.append_comment_log(
            comments_log, who,
            parts.normalize_status(comp.get("status")) or "Unknown",
            text, timezone.localtime().strftime(execsummary.TIMESTAMP_FMT))
        err = _post_es(api, part_id, es_list, saved_todos,
                       f"ES comment posted by {who}",
                       comments_log=new_log, sub_es=saved_sub_es,
                       plot_fields=saved_plot_fields)
        if err:
            messages.error(request, f"HWDB rejected the comment — {err}")
        else:
            messages.success(request, "Comment posted.")
            activity.log(inst, ActivityEvent.KIND_ES,
                         f"{part_id}: ES comment posted",
                         part_id=part_id, part_type_id=ptid,
                         actor=activity.actor_of(request))
        return redirect(page_url)

    if cfg is None:
        messages.error(request, "This action needs an ES config on the type.")
        return redirect(page_url)

    if action == "upload_plot":  # an image for one configured plot slot
        try:
            idx = int(request.POST.get("plot_index") or "")
        except ValueError:
            idx = -1
        plot = next((p for p in cfg["plots"] if p["index"] == idx), None)
        _handle_plot_upload(request, api, part_id, plot)
        return redirect(page_url)

    (es_list, saved_todos, comments_log, saved_sub_es,
     saved_plot_fields) = execsummary.fetch_es_state(api, part_id)
    full_name, role_ids, role_names = _whoami_context(api)
    checked = []
    for v in request.POST.getlist("todo"):
        try:
            checked.append(int(v))
        except ValueError:
            pass
    todos = execsummary.todos_payload(cfg, checked)

    if action == "sign":
        name = request.POST.get("sign") or ""
        status = execsummary.compute_status(cfg, es_list, role_ids)
        row = next((r for r in status["rows"] if r["name"] == name), None)
        if row is None:
            messages.error(request, f"“{name}” is not a configured signee.")
            return redirect(page_url)
        if not row["allowed"]:
            why = ("their signing turn hasn’t come yet" if row["role_ok"]
                   else "you don’t hold the required role")
            messages.error(request, f"“{name}” can’t sign now — {why}.")
            return redirect(page_url)
        signature = (request.POST.get(f"sig:{name}") or "").strip()
        if not signature:
            messages.error(request, f"Type the signature text for “{name}”.")
            return redirect(page_url)
        # Nothing gets signed until every QC check and both QA/QC flags are
        # ticked — the confirmations are the point of the summary.
        sid, certified, uploaded = _form_flags()
        missing = []
        n_checks = len(cfg["todos"]["check_list"])
        if len(todos["checked"]) < n_checks:
            missing.append(f"{n_checks - len(todos['checked'])} QC check(s)")
        if not certified:
            missing.append("“Consortium Certified QA/QC”")
        if not uploaded:
            missing.append("“All QA/QC Uploaded”")
        if missing:
            messages.error(request, "Everything must be confirmed before signing — "
                                    "still unchecked: " + ", ".join(missing) + ".")
            return redirect(page_url)
        ts = timezone.localtime().strftime(execsummary.TIMESTAMP_FMT)
        comment_text = request.POST.get(f"com:{name}") or ""
        merged = execsummary.merge_es_entry(
            es_list, name, signature, row["rank"], ts, comment_text)
        # The append-only comments log (#82): the entry keeps the status the
        # signee is setting with this signature, plus the typed signature —
        # ``name`` is the position, not the person (Hajime 2026-07-31).
        new_log = execsummary.append_comment_log(
            comments_log, name, execsummary.STATUS_LABEL_BY_ID.get(sid, "Unknown"),
            comment_text, ts, signature=signature)
        # The sub-ES selection (#83) is gone — the PDF links every direct
        # sub-component's ES page instead; any legacy saved selection just
        # rides through untouched.
        err = _post_es(api, part_id, merged, todos, f"ES signature updated: {name}",
                       comments_log=new_log, sub_es=saved_sub_es,
                       plot_fields=saved_plot_fields)
        if err:
            messages.error(request, f"HWDB rejected the signature — {err}")
            return redirect(page_url)
        _patch_item_flags(
            api, part_id, sid, certified, uploaded,
            f"[ExecSum] signature '{name}' uploaded, also Status, QAQC Certified, "
            f"and Uploaded flags updated.")
        messages.success(request, f"Signature for “{name}” posted.")
        activity.log(inst, ActivityEvent.KIND_ES,
                     f"{part_id}: ES signature “{name}” posted",
                     part_id=part_id, part_type_id=ptid,
                     actor=activity.actor_of(request))
        return redirect(page_url)

    if action == "reset":
        status = execsummary.compute_status(cfg, es_list, role_ids)
        if not status["reset_allowed"]:
            messages.error(request, "RESET needs the final approver’s role.")
            return redirect(page_url)
        # RESET clears the signatures but KEEPS the comments log — it is
        # append-only (Hajime 2026-07-30); a marker entry records the reset
        # in place. The sub-ES selection is kept too.
        new_log = [e for e in comments_log or [] if isinstance(e, dict)]
        new_log.append({
            "name": full_name or request.user.get_username(),
            "timestamp": timezone.localtime().strftime(execsummary.TIMESTAMP_FMT),
            "status": "", "text": "", "event": "reset"})
        err = _post_es(api, part_id, [], saved_todos,
                       "ES RESET requested (cleared signatures)",
                       comments_log=new_log, sub_es=saved_sub_es,
                       plot_fields=saved_plot_fields)
        if err:
            messages.error(request, f"HWDB rejected the reset — {err}")
        else:
            messages.success(request, "Signatures cleared.")
            activity.log(inst, ActivityEvent.KIND_ES,
                         f"{part_id}: ES reset — signatures cleared",
                         part_id=part_id, part_type_id=ptid,
                         actor=activity.actor_of(request))
        return redirect(page_url)

    if action == "generate":
        status = execsummary.compute_status(
            cfg, es_list, role_ids, role_names,
            recorded=execsummary.recorded_signoffs(api, part_id, cfg))
        if not status["all_signed"]:
            messages.error(request, "Every configured signee must sign before generating.")
            return redirect(page_url)
        # Supplemental material (optional): a PDF appended to the generated
        # summary. Lives only inside this request — never posted to HWDB on
        # its own, so it can't bypass the checklist/sign-off.
        supp = request.FILES.get("supplemental_pdf")
        if supp is not None:
            if not supp.name.lower().endswith(".pdf") or supp.size > 25 * 1024 * 1024:
                messages.error(request, "Supplemental material must be a PDF under 25 MB.")
                return redirect(page_url)
            supp = supp.read()
        try:
            comp = api.get_component(part_id).get("data") or {}
        except requests.RequestException:
            comp = {}
        status_name = ((comp.get("status") or {}).get("name")
                       if isinstance(comp.get("status"), dict) else comp.get("status"))
        leaf = HierarchyNode.for_instance(inst).filter(
            level=HierarchyNode.LEVEL_TYPE, part_type_id=ptid).first()
        plot_blocks = []
        if cfg["plots"]:
            plot_blocks = execsummary.resolve_plots(
                api, cfg, part_id, _children_of(api),
                _safe_get_data(api.get_images, part_id),
                plot_fields=saved_plot_fields)
            # The page's per-slot source toggle travels with the POST: the
            # PDF embeds whichever source is showing (a mistaken upload can
            # be overridden by the data_paths plot).
            for b in plot_blocks:
                if (request.POST.get(f"plot_src_{b['index']}") == "data"
                        and b.get("render_bytes")):
                    b.update(bytes=b["render_bytes"], uploaded=False,
                             upload_name=None, image_id=None)
            execsummary.download_plot_images(api, plot_blocks)
        inst = instance_of(request)
        # The type's full parent path for the header ("DUNE / FD1-HD HVS /
        # HWDBUnitTest") — from the mirror leaf, like the type name.
        type_path = (" / ".join(x for x in (
            curation.project_label(inst, leaf.project).rsplit(" (", 1)[0],
            leaf.system_name, leaf.subsystem_name) if x) if leaf else "")
        subtree = _es_link_subtree(request, api, part_id)
        pdf_bytes = execsummary.build_detail_pdf(part_id, {
            "type_name": leaf.name if leaf else "",
            "type_path": type_path,
            "consortium": cfg["consortium_name"],
            "instance": inst,
            # the QR target: the FNAL HWDB record is permanent; this app's
            # hostname may change (Chao 2026-07-31)
            "part_url": (f"{settings.HWDB_PROFILES[inst]['ui']}"
                         f"/edit/component/{part_id}"),
            "description": cfg["test_description"],
            "extras": cfg["extras"],
            "todos": {**cfg["todos"], "checked": ((saved_todos or {}).get("checked") or [])},
            "signee_rows": status["rows"],
            "status_label": status_name or "Unknown",
            "certified_flag": bool(comp.get("certified_qaqc")),
            "uploaded_flag": bool(comp.get("qaqc_uploaded")),
            # The full log (Hajime 2026-07-30): the sign-off table only
            # shows each signee's latest comment.
            "comments_log": comments_log,
            "references": cfg["references"],
            "subtree": subtree,
            "comments": execsummary.collect_comments(api, part_id, comp, subtree[0]),
            # the sub-components' own ES logs (Hajime 2026-10-12)
            "sub_logs": execsummary.collect_sub_logs(api, subtree[0]),
            "plot_blocks": plot_blocks,
        })
        if supp:
            try:
                pdf_bytes = execsummary.append_pdf(pdf_bytes, supp)
            except ValueError as e:
                messages.error(request, f"Summary not posted — {e}")
                return redirect(page_url)
        name = f"ExecutiveSummary_{part_id}_{timezone.now():{execsummary.FILENAME_TS_FMT}}.pdf"
        err = _upload_summary_pdf(api, part_id, io.BytesIO(pdf_bytes), name)
        if err:
            messages.error(request, f"Summary PDF upload failed — {err}")
        else:
            messages.success(request, f"Summary generated and posted as {name}.")
            activity.log(inst, ActivityEvent.KIND_ES,
                         f"{part_id}: Executive Summary generated and posted",
                         part_id=part_id, part_type_id=ptid,
                         actor=activity.actor_of(request))
        return redirect(page_url)

    messages.error(request, "Unknown action.")
    return redirect(page_url)


def _safe_get_data(fn, *args) -> list:
    try:
        return fn(*args).get("data") or []
    except Exception:
        return []


def _form_saved(saved: dict) -> dict:
    """A scene's saved state, with datetime values in the input's T-form:
    checklists store the Dashboard's "YYYY-MM-DD HH:MM" (and older runs
    were typed free-text that way), but a datetime-local input only renders
    "YYYY-MM-DDTHH:MM" (#76). Save re-normalizes back to the space form."""
    out = dict(saved)
    for k in ("acknowledged_time", "approved_time", "expected_arrival_time"):
        if out.get(k):
            out[k] = str(out[k]).strip().replace(" ", "T")
    return out


def _upload_summary_pdf(api, part_id, fileobj, name) -> str | None:
    """Upload a summary PDF under the gate convention; error string or None."""
    ts = timezone.localtime().strftime(execsummary.TIMESTAMP_FMT)
    try:
        body = api.post_component_image(
            part_id, fileobj, name,
            comments=f"Executive Summary PDF uploaded by HWDB Explorer ({ts})")
    except requests.RequestException as e:
        logger.warning("exec summary upload for %s failed: %s", part_id, e)
        return _hwdb_error_detail(e)
    return None if body.get("status") == "OK" else str(body.get("data") or body)


def _preship_gate(api, part_id) -> dict:
    """The Dashboard's pre-shipping gate status: QC flags + status id ∈
    {120, 140} + a gate-named executive summary on the box's images."""
    item = {}
    try:
        item = api.get_component(part_id).get("data") or {}
    except requests.RequestException as e:
        logger.warning("preship gate: item fetch failed: %s", e)
    status = item.get("status") or {}
    status_id = status.get("id") if isinstance(status, dict) else None
    certified = bool(item.get("certified_qaqc"))
    uploaded = bool(item.get("qaqc_uploaded"))
    summary, uploader = "", ""
    try:
        prefix = f"executivesummary_{part_id.lower()}_"
        matches = [i for i in (api.get_images(part_id).get("data") or [])
                   if (i.get("image_name") or "").lower().startswith(prefix)
                   and (i.get("image_name") or "").lower().endswith(".pdf")]
        if matches:
            newest = max(matches, key=lambda i: i.get("created") or "")
            summary = newest.get("image_name") or ""
            creator = newest.get("creator") or {}
            uploader = creator.get("name") if isinstance(creator, dict) else str(creator or "")
    except Exception as e:
        logger.warning("preship gate: images fetch failed: %s", e)
    return {
        "status_id": status_id,
        "status_name": (status.get("name") if isinstance(status, dict) else status) or "",
        "certified": certified, "uploaded": uploaded,
        "qaqc_ready": certified and uploaded and status_id in {120, 140},
        "summary_name": summary, "summary_uploader": uploader or "",
    }


def _preship_sheet(api, inst, ptid, part_id, cl) -> tuple[dict, bytes]:
    """Build the box's DUNE Shipping Sheet from live HWDB data (manifest, QR)
    and the checklist's POC — ``(part_info, pdf_bytes)``. Step 8's preview
    download and the final write render the very same sheet."""
    leaf = HierarchyNode.for_instance(inst).filter(
        level=HierarchyNode.LEVEL_TYPE, part_type_id=ptid).first()
    manifest = current_manifest(_safe_get_data(api.get_subcomponents, part_id))
    info = checklists.part_info(leaf, part_id, manifest)
    qr = None
    try:
        qr = api.get_qrcode_response(part_id).content
    except Exception as e:
        logger.warning("preship: QR fetch failed: %s", e)
    poc = cl.state.get("PreShipping3", {})
    pdf = checklists.build_label_pdf(
        part_id, info,
        "Development HWDB" if inst == "dev" else "Production HWDB", qr,
        poc_name=poc.get("approver_name", ""),
        poc_email=poc.get("approver_email", ""))
    return info, pdf


def _box_info(api, inst, ptid, part_id) -> dict:
    """The box's ``part_info`` — hierarchy names and the linked
    sub-components, read live."""
    leaf = HierarchyNode.for_instance(inst).filter(
        level=HierarchyNode.LEVEL_TYPE, part_type_id=ptid).first()
    manifest = current_manifest(_safe_get_data(api.get_subcomponents, part_id))
    return checklists.part_info(leaf, part_id, manifest)


def _order_rows(inst, part_id) -> list | None:
    """A shipping order's typed contents (#252) — the rows of its packing
    list, the one set of them: the packing page and the pre-shipping run's
    packing-list step read and write these. None for any other item, whose
    rows start from its linked sub-components."""
    if part_id.rsplit("-", 1)[0] != curation.shipping_order_type(inst):
        return None
    return (OrderContents.for_instance(inst).filter(part_id=part_id)
            .values_list("rows", flat=True).first() or [])


def _save_order_rows(request, inst, part_id, rows) -> None:
    """Keep an order's typed contents, and their number in its mirror row —
    the count the dashboard and the type page file it by (shipments.typed_contents)."""
    OrderContents.objects.update_or_create(
        instance=inst, part_id=part_id,
        defaults={"rows": rows, "updated_by": activity.actor_of(request)})
    ShipmentItem.for_instance(inst).filter(part_id=part_id).update(n_contents=len(rows))


def _order_pack(request, inst, part_id):
    """A shipping order's packing page (#252): what it holds, typed as the
    rows of its packing list — an order links no items. Saved here alone,
    no HWDB call; the pre-shipping run's last step uploads them. Once that
    run is completed the rows are the record's and are not edited: a fresh
    run opens them again."""
    part_url = _rev(request, "explore:part", args=[part_id])
    if BoxChecklist.for_instance(inst).filter(
            part_id=part_id, workflow="preshipping", completed_at__isnull=False).exists():
        messages.info(request, "The contents went to HWDB with the pre-shipping checklist. A fresh run opens them again.")
        return redirect(part_url)
    if request.method == "POST":
        rows = checklists.clean_scene(checklists.PACKING_SCENE, True, request.POST)[0]["rows"]
        _save_order_rows(request, inst, part_id, rows)
        if request.POST.get("then") == "preship":
            return redirect(_rev(request, "explore:preship", args=[part_id]))
        messages.success(request, "Contents saved.")
        return redirect(_rev(request, "explore:box_pack", args=[part_id]))
    rows = _order_rows(inst, part_id)
    qty, unit = shipdocs.packing_totals(rows)
    return render(request, "explore/order_pack.html", {
        "active_nav": "shipments",
        "sidebar": navigation.sidebar_tree(inst, {}),
        "side_hidden": True,
        "part_id": part_id,
        "pl": {"rows": rows}, "pl_qty": qty, "pl_unit": unit,
    })


def _preship_documents(cl) -> list[dict]:
    """The FD Logistics documents of a pre-shipping run (#239; every route,
    Hajime 2026-12-01), each {key, label, name, type}: the packing list as
    xlsx and csv, and the questionnaire — Domestic shipments too (Hajime
    2026-11-30). Named with the time the packing list was generated;
    _preship_document builds one."""
    stamp = (cl.state.get(shipdocs.PACKING_KEY) or {}).get("stamp") or shipdocs.stamp()
    return [
        {"key": "xlsx", "label": "Packing list (xlsx)",
         "name": shipdocs.filename("Packing_List", cl.part_id, stamp, "xlsx"),
         "type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"},
        {"key": "csv", "label": "Packing list (csv)",
         "name": shipdocs.filename("Packing_List", cl.part_id, stamp, "csv"), "type": "text/csv"},
        {"key": "questionnaire", "label": "Shipment questionnaire (PDF)",
         "name": shipdocs.filename("International_Shipment_Questionnaire", cl.part_id, stamp, "pdf"),
         "type": "application/pdf"},
    ]


def _preship_document(cl, info, key) -> bytes:
    if key == "questionnaire":
        return shipdocs.questionnaire_pdf(cl.state, cl.is_surf)
    pl = shipdocs.packing_list(cl.state, info, _order_rows(cl.instance, cl.part_id))
    return shipdocs.packing_xlsx(pl) if key == "xlsx" else shipdocs.packing_csv(pl).encode()


def _preship_sheet_url(request, cl) -> str:
    """Download link for the shipping sheet a completed pre-shipping run
    uploaded (its HWDB image, named as it was uploaded), or "" when the run
    predates the recorded image id."""
    final = cl.state.get(checklists.scene_key(checklists.N_SCENES), {})
    if not final.get("image_id"):
        return ""
    name = final.get("image_name") or f"ShippingSheet_{cl.part_id}.pdf"
    return (_rev(request, "explore:shipment_image", args=[final["image_id"]])
            + "?" + urlencode({"name": name}))


@login_not_required
@fnal_login_required
def explore_preship_view(request, part_id):
    """The Pre-Shipping checklist (issue #65) — the Dashboard's workflow,
    scene for scene, with state in the shared DB (``BoxChecklist``) so any
    teammate can resume. Scenes 1–8 collect and validate; scene 9 uploads
    the shipping-label PDF and PATCHes the ``Pre-Shipping Checklist`` +
    ``SubPIDs`` spec keys byte-for-byte like the Dashboard. ``?csv=1``
    downloads the logistics CSV. Step 6 is the FD Logistics packing list
    (#239): ``?doc=xlsx|csv|questionnaire`` downloads a generated document,
    and the last step uploads the csv and the questionnaire with the sheet.
    """
    inst = instance_of(request)
    part_url = _rev(request, "explore:part", args=[part_id])
    page_url = _rev(request, "explore:preship", args=[part_id])
    ptid = part_id.rsplit("-", 1)[0]
    if inst not in settings.HWDB_WRITE_INSTANCES or not curation.is_shipping_type(inst, ptid):
        return HttpResponseForbidden("Checklists are not enabled here.")

    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        link = reverse("hwdb:link")
        return redirect(f"{link}?{urlencode({'next': page_url, 'reason': 'expired'})}")
    except FnalUnavailable:
        messages.error(request, FNAL_UNAVAILABLE)
        return redirect(part_url)
    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)

    cl = BoxChecklist.for_instance(inst).filter(
        part_id=part_id, workflow="preshipping").first()

    if request.method == "POST":
        action = request.POST.get("action") or "advance"
        if action == "start":
            route = request.POST.get("route") or "confirm_surf"
            if route not in dict(BoxChecklist.ROUTES):
                route = "confirm_surf"
            if cl:
                cl.delete()
            BoxChecklist.objects.create(
                instance=inst, part_id=part_id, workflow="preshipping",
                route=route, current_scene=checklists.first_scene("preshipping", route),
                created_by=request.user.get_username())
            messages.success(request, "Pre-shipping checklist started.")
            return redirect(page_url)
        if cl is None:
            messages.error(request, "Start the checklist first.")
            return redirect(page_url)
        if action == "back":
            # Back from the route's first step reaches "step 0" — the route
            # re-pick (#76); steps the route skips are passed over.
            cl.current_scene = checklists.step_from(
                cl.workflow, cl.route, cl.current_scene, back=True,
                international=checklists.is_international(cl.state))
            cl.save(update_fields=["current_scene", "updated_at"])
            return redirect(page_url)
        if action == "set_route":
            # Re-pick the route mid-run; filled scenes are kept (unlike
            # "start", which wipes the checklist for a fresh run).
            route = request.POST.get("route")
            if route in dict(BoxChecklist.ROUTES):
                cl.route = route
            cl.current_scene = checklists.first_scene(cl.workflow, cl.route)
            cl.save(update_fields=["route", "current_scene", "updated_at"])
            return redirect(page_url)

        scene = cl.current_scene
        if scene == checklists.PACKING_SCENE and action == "reset_rows":
            # The rows again from the box's contents and Step 4 (#239).
            cl.state.pop(shipdocs.PACKING_KEY, None)
            cl.save(update_fields=["state", "updated_at"])
            return redirect(page_url)
        cleaned, err = checklists.clean_scene(scene, cl.is_surf, request.POST)
        if scene == checklists.PACKING_SCENE:
            # "Generate your packing list" saves the rows and names the files
            # by the moment; Continue saves them too and keeps the names.
            old = cl.state.get(shipdocs.PACKING_KEY) or {}
            if ptid == curation.shipping_order_type(inst):
                # an order's rows are its contents, kept with it and not in the run (#252)
                _save_order_rows(request, inst, part_id, cleaned.pop("rows"))
            cleaned["stamp"] = (shipdocs.stamp() if action == "generate" or not old.get("stamp")
                                else old["stamp"])
            if action == "generate":
                cl.state[shipdocs.PACKING_KEY] = cleaned
                cl.save(update_fields=["state", "updated_at"])
                return redirect(page_url)
        if err:
            # Keep the submitted fields (like the shipping flow does) so the
            # re-render doesn't revert the form to its last-saved values —
            # e.g. flipping Domestic → International with no HTS code yet
            # must not snap the select back to Domestic (#76).
            cl.state[checklists.scene_key(scene)] = {
                **cl.state.get(checklists.scene_key(scene), {}), **cleaned}
            cl.save(update_fields=["state", "updated_at"])
            messages.error(request, err)
            return redirect(page_url)
        if scene == 1:  # server-side gate re-check, like the Dashboard
            # #150: every shipping-flagged checklist must be confirmed complete
            ship = _shipping_checklists(request, api, inst, part_id, ptid)
            done = set(request.POST.getlist("checklist_done"))
            missing = [c["name"] for c in ship if c["name"] not in done]
            if missing:
                messages.error(request, "Confirm that the " + ", ".join(f"“{m}”" for m in missing)
                               + (" checklists are" if len(missing) > 1 else " checklist is")
                               + " complete.")
                return redirect(page_url)
            cleaned["checklists_done"] = [c["name"] for c in ship]
            # the QC / ES gate is SURF-only (Hajime 2026-09-25), and no
            # shipping order's: it holds no items to test (Hajime 2026-12-02, #252)
            if cl.is_surf and ptid != curation.shipping_order_type(inst):
                gate = _preship_gate(api, part_id)
                if not (gate["qaqc_ready"] and gate["summary_name"]):
                    messages.error(request,
                                   "Gate not passed: the box needs QC flags + passing "
                                   "status and an executive summary.")
                    return redirect(page_url)
                cleaned.update(gate)
        cl.state[checklists.scene_key(scene)] = {
            **cl.state.get(checklists.scene_key(scene), {}), **cleaned}

        if scene == checklists.N_SCENES:  # final writes
            info, label = _preship_sheet(api, inst, ptid, part_id, cl)
            try:
                who = api.whoami().get("data") or {}
            except Exception:
                who = {}
            username = who.get("username") or request.user.get_username()
            filename = checklists.sheet_filename(username)
            # #239: the packing list's csv and the questionnaire, as generated.
            documents = [
                (f"Image ID for the {'Packing List' if d['key'] == 'csv' else 'International Shipment Questionnaire'}",
                 d["name"], _preship_document(cl, info, d["key"]), d["type"],
                 "packing list" if d["key"] == "csv" else "international shipment questionnaire")
                for d in _preship_documents(cl) if d["key"] != "xlsx"]
            try:
                image_id, err = checklists.execute_final_patch(
                    api, cl, info, label, filename, documents)
            except requests.RequestException as e:
                messages.error(request, f"HWDB rejected the update — {_hwdb_error_detail(e)}")
                return redirect(page_url)
            if err:
                messages.error(request, f"HWDB rejected the update — {err}")
                return redirect(page_url)
            cl.state[checklists.scene_key(scene)].update(
                {"image_id": image_id, "image_name": filename, "patched": True})
            cl.completed_at = timezone.now()
            cl.save()
            _refresh_box_quietly(api, inst, ptid, part_id)
            messages.success(request,
                             "Pre-shipping checklist written to HWDB (shipping sheet "
                             + ("and Logistics documents " if documents else "")
                             + "uploaded, checklist patched).")
            activity.log(inst, ActivityEvent.KIND_CHECKLIST,
                         f"{part_id}: pre-shipping checklist written to HWDB",
                         part_id=part_id, part_type_id=ptid,
                         actor=activity.actor_of(request))
            return redirect(page_url)

        cl.current_scene = checklists.step_from(
            cl.workflow, cl.route, scene, international=checklists.is_international(cl.state))
        cl.save()
        return redirect(page_url)

    # ---- GET ----
    if cl and request.GET.get("sheet"):
        # Step 8's preview: the sheet as the final write would upload it.
        _info, pdf = _preship_sheet(api, inst, ptid, part_id, cl)
        resp = HttpResponse(pdf, content_type="application/pdf")
        resp["Content-Disposition"] = (
            f'attachment; filename="{checklists.sheet_filename(request.user.get_username())}"')
        return resp
    if cl and request.GET.get("csv"):
        leaf = HierarchyNode.for_instance(inst).filter(
            level=HierarchyNode.LEVEL_TYPE, part_type_id=ptid).first()
        manifest = current_manifest(_safe_get_data(api.get_subcomponents, part_id))
        filename, text = checklists.build_csv(
            cl, checklists.part_info(leaf, part_id, manifest),
            request.user.get_username())
        resp = HttpResponse(text, content_type="text/csv")
        resp["Content-Disposition"] = f'attachment; filename="{filename}"'
        return resp
    if cl and request.GET.get("doc"):
        doc = next((d for d in _preship_documents(cl) if d["key"] == request.GET["doc"]), None)
        if doc is None:
            raise Http404("No such document.")
        resp = HttpResponse(_preship_document(cl, _box_info(api, inst, ptid, part_id), doc["key"]),
                            content_type=doc["type"])
        resp["Content-Disposition"] = f'attachment; filename="{doc["name"]}"'
        return resp

    ctx = {
        "active_nav": "shipments",
        "sidebar": navigation.sidebar_tree(inst, {}),
        "part_id": part_id,
        "cl": cl,
        "routes": BoxChecklist.ROUTES,
        "n_scenes": checklists.N_SCENES,
    }
    if cl and cl.completed_at:
        ctx["sheet_url"] = _preship_sheet_url(request, cl)
        ctx["documents"] = _preship_documents(cl)
    if cl and not cl.completed_at:
        scene = cl.current_scene
        if scene == 0:                      # the route re-pick screen (#76)
            ctx["scene"] = 0
            return render(request, "explore/preship.html", ctx)
        intl = checklists.is_international(cl.state)
        skipped = checklists.skipped_scenes(cl.workflow, cl.route, intl)
        if scene in skipped:                # a run parked on a step its route skips
            scene = cl.current_scene = checklists.step_from(cl.workflow, cl.route, scene, international=intl)
            cl.save(update_fields=["current_scene", "updated_at"])
        ctx["skipped"] = sorted(skipped)
        ctx["first_scene"] = checklists.first_scene(cl.workflow, cl.route)
        ctx.update({"scene": scene, "scene_title": checklists.scene_title(scene),
                    "saved": _form_saved(cl.state.get(checklists.scene_key(scene), {}))})
        if scene == 1:
            if cl.is_surf and ptid != curation.shipping_order_type(inst):
                ctx["gate"] = _preship_gate(api, part_id)
            ctx["ship_checklists"] = _shipping_checklists(request, api, inst, part_id, ptid)   # #150
        if scene == 4:
            # The procedure's stated default destination for the SURF route.
            ctx["dest_default"] = "SD Warehouse/SURF" if cl.is_surf else ""
        if scene == 2:
            # Prefill the QA rep from the summary's uploader, like the Dashboard.
            ctx["qa_rep_default"] = (ctx.get("saved", {}).get("qa_rep_name")
                                     or cl.state.get("PreShipping1", {}).get("summary_uploader", ""))
        if scene > checklists.PACKING_SCENE:
            # Chao 2026-11-30: the Logistics documents stay within reach on
            # every step after the one that makes them, and on the Done card.
            ctx["documents"] = _preship_documents(cl)
        if scene == 4:
            ctx["delivery_default"] = shipdocs.SD_WAREHOUSE if cl.is_surf else ""
            ctx["hts_default"] = checklists.HTS_DEFAULT
            # a shipping order's typed contents say it already (#252)
            ctx["desc_default"] = "\n".join(r["description"] for r in _order_rows(inst, part_id) or []
                                            if r.get("description"))
            ctx["materials"] = ("HD", "VD", "Both", "Neither")
        if scene == checklists.PACKING_SCENE:
            pl = shipdocs.packing_list(cl.state, _box_info(api, inst, ptid, part_id), _order_rows(inst, part_id))
            ctx["pl"] = pl
            ctx["is_order"] = ptid == curation.shipping_order_type(inst)   # no linked items to fill the rows from again
            ctx["pl_qty"], ctx["pl_unit"] = shipdocs.packing_totals(pl["rows"])
            if (cl.state.get(shipdocs.PACKING_KEY) or {}).get("stamp"):
                ctx["documents"] = _preship_documents(cl)
        if scene == 7:
            try:
                who = api.whoami().get("data") or {}
            except Exception:
                who = {}
            # #239: the email attaches the packing list's xlsx and the
            # questionnaire — the Notification csv no longer (Hajime
            # 2026-12-01), the packing list's csv being HWDB's copy.
            ctx["attach"] = [d for d in ctx["documents"] if d["key"] != "csv"]
            names = [d["name"] for d in ctx["attach"]]
            ctx["email_html"] = checklists.email_html(
                cl, who.get("full_name") or who.get("username") or "",
                who.get("email") or "", names)
            ctx["mailto"] = checklists.logistics_mailto(
                cl, who.get("full_name") or who.get("username") or "",
                who.get("email") or "", names)
        if scene == checklists.N_SCENES:
            ctx["review"] = [(checklists.scene_title(i),
                              cl.state.get(checklists.scene_key(i), {}))
                             for i in range(2, checklists.N_SCENES)
                             if i != checklists.PACKING_SCENE]
    return render(request, "explore/preship.html", ctx)


@login_not_required
@fnal_login_required
def explore_shipping_view(request, part_id):
    """The Shipping checklist (issue #66) — the Dashboard's flow on the
    #65 engine: contents confirm, document uploads (BoL / Proforma /
    approval posted straight onto the box with the Dashboard's comment
    strings), the final-approval email, the ``Shipping Checklist`` spec
    patch (SURF route), and the In-Transit location post. ``?csv=1``
    downloads the wrap-up CSV. #239: ``?invoice=1`` is the Proforma /
    Commercial Invoice template filled from the pre-shipping run, and step 6
    takes the final Bill of Lading once the box has shipped, with the short
    email that sends it to FD Logistics.
    """
    inst = instance_of(request)
    part_url = _rev(request, "explore:part", args=[part_id])
    page_url = _rev(request, "explore:shipping", args=[part_id])
    ptid = part_id.rsplit("-", 1)[0]
    if inst not in settings.HWDB_WRITE_INSTANCES or not curation.is_shipping_type(inst, ptid):
        return HttpResponseForbidden("Checklists are not enabled here.")
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        link = reverse("hwdb:link")
        return redirect(f"{link}?{urlencode({'next': page_url, 'reason': 'expired'})}")
    except FnalUnavailable:
        messages.error(request, FNAL_UNAVAILABLE)
        return redirect(part_url)
    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)

    cl = BoxChecklist.for_instance(inst).filter(
        part_id=part_id, workflow="shipping").first()
    preship = BoxChecklist.for_instance(inst).filter(
        part_id=part_id, workflow="preshipping").first()

    def _info():
        leaf = HierarchyNode.for_instance(inst).filter(
            level=HierarchyNode.LEVEL_TYPE, part_type_id=ptid).first()
        manifest = current_manifest(_safe_get_data(api.get_subcomponents, part_id))
        return checklists.part_info(leaf, part_id, manifest)

    def _poc():
        try:
            spec = _spec_data(api.get_component(part_id))
        except requests.RequestException:
            spec = None
        return checklists.poc_from(preship.state if preship else None, spec)

    def _ship_type():
        """(Domestic / International, whether anything records it): the
        pre-shipping run's Step 4, else — one read — the box's spec."""
        state = preship.state if preship else None
        ship_type, known = checklists.service_type_of(state, None)
        if not known:                       # a Dashboard-run pre-shipping: the box's spec says
            try:
                spec = _spec_data(api.get_component(part_id))
            except requests.RequestException:
                spec = None
            ship_type, known = checklists.service_type_of(state, spec)
        return ship_type, known

    if request.method == "POST":
        action = request.POST.get("action") or "advance"
        if action == "start":
            route = request.POST.get("route") or (preship.route if preship else "confirm_surf")
            if route not in dict(BoxChecklist.ROUTES):
                route = "confirm_surf"
            if cl:
                cl.delete()
            BoxChecklist.objects.create(
                instance=inst, part_id=part_id, workflow="shipping",
                route=route, current_scene=checklists.first_scene("shipping", route),
                created_by=request.user.get_username())
            messages.success(request, "Shipping checklist started.")
            return redirect(page_url)
        if cl is None:
            messages.error(request, "Start the checklist first.")
            return redirect(page_url)
        if action == "back":
            # Back from the route's first step reaches "step 0" — the route
            # re-pick (#76); steps the route skips are passed over.
            cl.current_scene = checklists.step_from(
                cl.workflow, cl.route, cl.current_scene, back=True,
                international=_ship_type()[0] == "International")
            cl.save(update_fields=["current_scene", "updated_at"])
            return redirect(page_url)
        if action == "set_route":
            route = request.POST.get("route")
            if route in dict(BoxChecklist.ROUTES):
                cl.route = route
            cl.current_scene = checklists.first_scene(cl.workflow, cl.route)
            cl.save(update_fields=["route", "current_scene", "updated_at"])
            return redirect(page_url)

        scene = cl.current_scene
        key = checklists.shipping_scene_key(scene)
        merged = dict(cl.state.get(key, {}))
        # Uploaded documents post straight onto the box (the Dashboard holds
        # them locally until scene 4; we have no local disk, and images are
        # append-only either way). Image ids land in the scene state.
        # Stems follow the procedure's file-name conventions (pp.14-18, #81).
        uploads = {2: [("bol_file", "BoL", "shipping_bol", "bol_info"),
                       ("proforma_file", "ProformaInvoice", "shipping_proforma", "proforma_info")],
                   4: [("approval_file", "LogisticsFinalApprovalEmail",
                        "shipping_final_approval", "approval_info")],
                   6: [("bol_file", "BoL", "shipping_bol", "bol_info")]}
        for field, stem, comment, state_key in uploads.get(scene, []):
            f = request.FILES.get(field)
            if f is None:
                continue
            name = checklists.artifact_filename(
                stem, request.user.get_username(), f.name)
            try:
                body = api.post_component_image(part_id, f, name, comments=comment)
            except requests.RequestException as e:
                messages.error(request, f"{field} upload failed — {_hwdb_error_detail(e)}")
                return redirect(page_url)
            if body.get("status") != "OK":
                messages.error(request, f"{field} upload failed — {body.get('data') or body}")
                return redirect(page_url)
            merged[state_key] = {"filename": name, "image_id": body.get("image_id")}
            if scene == 2 and state_key == "bol_info":
                # a run taken back to step 2: this Bill of Lading is the newer
                # one, and step 6 has nothing left to ask
                cl.state.pop("ShippingBoL", None)

        ship_type, _known = _ship_type()
        intl = ship_type == "International"
        # The run corresponds with FD Logistics: the SURF route, and an
        # International shipment on the others (Hajime 2026-12-01).
        logistics = cl.is_surf or intl
        cl.state[key] = merged
        cleaned, err = checklists.clean_shipping_scene(
            scene, logistics, ship_type, request.POST,
            # step 6 is content with the Bill of Lading step 2 already took
            {**merged, "earlier_bol": (cl.state.get("Shipping2") or {}).get("bol_info")} if scene == 6 else merged)
        merged.update(cleaned)
        cl.save()  # keep uploads/fields even when validation fails
        if err:
            messages.error(request, err)
            return redirect(page_url)

        # The Shipping Checklist patch: with the final approval of a run
        # that corresponds with FD Logistics, at the ship step of one that
        # skips steps 3-4 (Hajime 2026-11-06 — before, those wrote none);
        # and again with step 6's Bill of Lading, for its image id (#239) —
        # its own, posted with this submit or one the step turned back.
        if scene == (4 if logistics else 5) or (scene == 6 and merged.get("bol_info")):
            poc_name, poc_email = _poc()
            try:
                perr = checklists.patch_shipping(api, cl, _info(), poc_name, poc_email, logistics)
            except requests.RequestException as e:
                perr = _hwdb_error_detail(e)
            if perr:
                messages.error(request, f"Shipping HWDB update failed — {perr}")
                return redirect(page_url)
            messages.success(request, "Shipping Checklist patched into HWDB.")
        if scene == 5:  # mark In-Transit: the box, then its whole assembly (#262, #264)
            items, unread = checklists.assembly_items(
                api, part_id, current_manifest(_safe_get_data(api.get_subcomponents, part_id)))
            if unread:
                messages.error(request, f"Could not read the contents of {', '.join(unread)}; nothing posted.")
                return redirect(page_url)
            posted, lerr = checklists.ship_box(api, part_id, {
                "location": {"id": 0},
                "arrived": merged.get("shipment_time"),
                "comments": merged.get("comments", "")}, items)
            if lerr:
                messages.error(request, f"Location update failed — {lerr}")
                return redirect(page_url)
            if posted:
                _refresh_box_quietly(api, inst, ptid, part_id)
                n = len(posted) - (part_id in posted)
                what = f"box and {n} item(s)" if part_id in posted else f"{n} item(s)"
                messages.success(request, f"{what.capitalize()} marked In-Transit in HWDB.")
                activity.log(inst, ActivityEvent.KIND_LOCATION,
                             f"{part_id} shipped — {what} marked In-Transit",
                             part_id=part_id, part_type_id=ptid,
                             actor=activity.actor_of(request))
            else:
                messages.info(request, "Already In-Transit at that time in HWDB; nothing posted.")

        if scene == checklists.N_SHIPPING_SCENES:
            cl.completed_at = timezone.now()
            cl.save(update_fields=["completed_at", "updated_at"])
            messages.success(request, "Shipping checklist complete.")
            activity.log(inst, ActivityEvent.KIND_CHECKLIST,
                         f"{part_id}: shipping checklist complete",
                         part_id=part_id, part_type_id=ptid,
                         actor=activity.actor_of(request))
        else:
            cl.current_scene = checklists.step_from(cl.workflow, cl.route, scene, international=intl)
            cl.save(update_fields=["current_scene", "updated_at"])
        return redirect(page_url)

    # ---- GET ----
    if request.GET.get("invoice"):
        # #239: the invoice template, filled from the pre-shipping run's
        # packing list — or the box's contents when it was run elsewhere.
        state = preship.state if preship else {}
        p4a = state.get("PreShipping4a") or {}
        hts = p4a.get("hts_code")
        if not preship:
            try:
                entries = (_spec_data(api.get_component(part_id)) or {}).get("Pre-Shipping Checklist")
            except requests.RequestException:
                entries = None
            hts = next((e["HTS code"] for e in entries or [] if isinstance(e, dict) and e.get("HTS code")), "")
        surf = (cl or preship).is_surf if (cl or preship) else True
        pdf = shipdocs.invoice_pdf(
            shipdocs.packing_list(state, _info(), _order_rows(inst, part_id))["rows"], hts or "",
            p4a.get("delivery_address") or (shipdocs.SD_WAREHOUSE if surf else ""))
        resp = HttpResponse(pdf, content_type="application/pdf")
        resp["Content-Disposition"] = (
            f'attachment; filename="{shipdocs.filename("Proforma_Invoice", part_id, shipdocs.stamp(), "pdf")}"')
        return resp
    if cl and request.GET.get("csv"):
        poc_name, poc_email = _poc()
        filename, text = checklists.build_shipping_csv(
            cl, _info(), poc_name, poc_email, request.user.get_username(),
            logistics=cl.is_surf or _ship_type()[0] == "International")
        resp = HttpResponse(text, content_type="text/csv")
        resp["Content-Disposition"] = f'attachment; filename="{filename}"'
        return resp

    ctx = {
        "active_nav": "shipments",
        "sidebar": navigation.sidebar_tree(inst, {}),
        "part_id": part_id,
        "cl": cl,
        "preship": preship,
        "routes": BoxChecklist.ROUTES,
        "n_scenes": checklists.N_SHIPPING_SCENES,
    }
    if cl and cl.current_scene:
        # The Logistics documents, within reach on every step and on the
        # Done card (Chao 2026-11-30): the pre-shipping run's, once its
        # packing-list step is behind it, and — International, past the step
        # that offers it — the invoice template.
        ship_type, known = _ship_type()
        ctx["ship_type"], ctx["ship_type_known"] = ship_type, known
        ctx["logistics"] = cl.is_surf or ship_type == "International"
        docs = []
        if preship and (preship.completed_at or preship.current_scene > checklists.PACKING_SCENE):
            base = _rev(request, "explore:preship", args=[part_id])
            docs = [{"label": d["label"], "name": d["name"], "url": f"{base}?doc={d['key']}"}
                    for d in _preship_documents(preship)]
        if ship_type == "International" and (cl.completed_at or cl.current_scene > 2):
            docs.append({"label": "Proforma/Commercial Invoice template (PDF)", "name": "", "url": "?invoice=1"})
        ctx["documents"] = docs
    if cl and not cl.completed_at:
        scene = cl.current_scene
        if scene == 0:                      # the route re-pick screen (#76)
            ctx["scene"] = 0
            return render(request, "explore/shipping.html", ctx)
        intl = ctx["ship_type"] == "International"
        skipped = checklists.skipped_scenes(cl.workflow, cl.route, intl)
        if scene in skipped:                # a run parked on a step its route skips
            scene = cl.current_scene = checklists.step_from(cl.workflow, cl.route, scene, international=intl)
            cl.save(update_fields=["current_scene", "updated_at"])
        ctx["skipped"] = sorted(skipped)
        ctx["first_scene"] = checklists.first_scene(cl.workflow, cl.route)
        ctx.update({"scene": scene,
                    "scene_title": checklists.shipping_scene_title(scene),
                    "saved": _form_saved(
                        cl.state.get(checklists.shipping_scene_key(scene), {}))})
        if scene in (3, 6):
            try:
                who = api.whoami().get("data") or {}
            except Exception:
                who = {}
        if scene == 6:
            # the final Bill of Lading goes to FD Logistics too (Hajime 2026-12-01)
            ctx["bol"] = checklists.bol_info(cl.state)
            sender = (who.get("full_name") or who.get("username") or "", who.get("email") or "")
            ctx["email_html"] = checklists.bol_email_html(cl, *sender)
            ctx["mailto"] = checklists.bol_mailto(cl, *sender)
        if scene == 3:
            poc_name, poc_email = _poc()
            ctx["email_html"] = checklists.shipping_email_html(
                cl, poc_name, poc_email,
                who.get("full_name") or who.get("username") or "",
                who.get("email") or "")
            ctx["mailto"] = checklists.shipping_mailto(
                cl, poc_name, poc_email,
                who.get("full_name") or who.get("username") or "",
                who.get("email") or "")
    return render(request, "explore/shipping.html", ctx)


@login_not_required
@fnal_login_required
def explore_receiving_view(request, part_id):
    """The Receiving checklist (issue #67) — the Dashboard's flow on the
    #65 engine: contents confirm, then the arrival-location update that
    posts the location on the box AND every subcomponent and detaches all
    functional positions ("opens the box"; the transshipping route keeps
    contents linked), then the arrival email to the POC. Independent of the
    Explorer's own shipping run so a Dashboard-shipped box is receivable.
    """
    inst = instance_of(request)
    part_url = _rev(request, "explore:part", args=[part_id])
    page_url = _rev(request, "explore:receiving", args=[part_id])
    ptid = part_id.rsplit("-", 1)[0]
    if inst not in settings.HWDB_WRITE_INSTANCES or not curation.is_shipping_type(inst, ptid):
        return HttpResponseForbidden("Checklists are not enabled here.")
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        link = reverse("hwdb:link")
        return redirect(f"{link}?{urlencode({'next': page_url, 'reason': 'expired'})}")
    except FnalUnavailable:
        messages.error(request, FNAL_UNAVAILABLE)
        return redirect(part_url)
    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)

    cl = BoxChecklist.for_instance(inst).filter(
        part_id=part_id, workflow="receiving").first()
    preship = BoxChecklist.for_instance(inst).filter(
        part_id=part_id, workflow="preshipping").first()
    shipping = BoxChecklist.for_instance(inst).filter(
        part_id=part_id, workflow="shipping").first()

    def _manifest():
        return current_manifest(_safe_get_data(api.get_subcomponents, part_id))

    if request.method == "POST":
        action = request.POST.get("action") or "advance"
        if action == "start":
            route = (request.POST.get("route")
                     or (shipping.route if shipping else "")
                     or (preship.route if preship else "confirm_surf"))
            if route not in dict(BoxChecklist.ROUTES):
                route = "confirm_surf"
            if cl:
                cl.delete()
            BoxChecklist.objects.create(
                instance=inst, part_id=part_id, workflow="receiving",
                route=route, current_scene=checklists.first_scene("receiving", route),
                created_by=request.user.get_username())
            messages.success(request, "Receiving checklist started.")
            return redirect(page_url)
        if cl is None:
            messages.error(request, "Start the checklist first.")
            return redirect(page_url)
        if action == "back":
            # Back from the route's first step reaches "step 0" — the route
            # re-pick (#76); steps the route skips are passed over.
            cl.current_scene = checklists.step_from(cl.workflow, cl.route, cl.current_scene, back=True)
            cl.save(update_fields=["current_scene", "updated_at"])
            return redirect(page_url)
        if action == "set_route":
            route = request.POST.get("route")
            if route in dict(BoxChecklist.ROUTES):
                cl.route = route
            cl.current_scene = checklists.first_scene(cl.workflow, cl.route)
            cl.save(update_fields=["route", "current_scene", "updated_at"])
            return redirect(page_url)

        scene = cl.current_scene
        key = checklists.receiving_scene_key(scene)
        cleaned, err = checklists.clean_receiving_scene(scene, request.POST)
        if scene == 2 and not err:
            # Dashboard state shape: the location as institution id + name
            # (the name feeds the scene-3 arrival email).
            names = {str(o["id"]): o["name"] for o in _institution_options(api)}
            cleaned = {"location": {"institution_id": int(cleaned["location_id"]),
                                    "institution_name": names.get(cleaned["location_id"], "")},
                       "arrived": cleaned["arrived"], "comments": cleaned["comments"],
                       "affirm_update": True}
            _remember_institution(request, inst, cleaned["location"]["institution_id"])
        cl.state[key] = {**cl.state.get(key, {}), **cleaned}
        cl.save()
        if err:
            messages.error(request, err)
            return redirect(page_url)

        if scene == 2:  # the writes: Receiving Checklist, locations fan-out + detach
            # Received by = the account's full name (Hajime 2026-11-06);
            # whoami caches it in the session, else one call here.
            received_by = request.session.get("fnal_full_name") or ""
            if not received_by:
                try:
                    who = api.whoami().get("data") or {}
                except Exception:
                    who = {}
                received_by = who.get("full_name") or who.get("username") or activity.actor_of(request)
            manifest = _manifest()
            items = []
            if cl.route != "confirm_transshipping":   # #264: the whole assembly
                items, unread = checklists.assembly_items(api, part_id, manifest)
                if unread:
                    messages.error(request, f"Could not read the contents of {', '.join(unread)}; nothing recorded.")
                    return redirect(page_url)
            try:
                rerr = (checklists.patch_receiving(api, cl, received_by)
                        or checklists.receive_box(api, cl, manifest, items))
            except requests.RequestException as e:
                rerr = _hwdb_error_detail(e)
            if rerr:
                messages.error(request, f"Receiving HWDB update failed — {rerr}")
                return redirect(page_url)
            _refresh_box_quietly(api, inst, ptid, part_id)
            if cl.route == "confirm_transshipping":
                messages.success(
                    request, "Receiving Checklist recorded and arrival location posted; "
                             "contents stay linked (transshipping).")
                detail = "contents stay linked (transshipping)"
            else:
                messages.success(
                    request, f"Receiving Checklist recorded; arrival location posted for the "
                             f"box and {len(items)} item(s); all contents detached.")
                detail = f"location posted on {len(items)} item(s), {len(manifest)} detached"
            activity.log(inst, ActivityEvent.KIND_LOCATION,
                         f"{part_id} arrived — location posted, {detail}",
                         part_id=part_id, part_type_id=ptid,
                         actor=activity.actor_of(request))

        if scene == checklists.N_RECEIVING_SCENES:
            cl.completed_at = timezone.now()
            cl.save(update_fields=["completed_at", "updated_at"])
            messages.success(request, "Receiving checklist complete.")
            activity.log(inst, ActivityEvent.KIND_CHECKLIST,
                         f"{part_id}: receiving checklist complete",
                         part_id=part_id, part_type_id=ptid,
                         actor=activity.actor_of(request))
        else:
            cl.current_scene = checklists.step_from(cl.workflow, cl.route, scene)
            cl.save(update_fields=["current_scene", "updated_at"])
        return redirect(page_url)

    # ---- GET ----
    ctx = {
        "active_nav": "shipments",
        "sidebar": navigation.sidebar_tree(inst, {}),
        "part_id": part_id,
        "cl": cl,
        "shipping": shipping,
        "routes": BoxChecklist.ROUTES,
        "n_scenes": checklists.N_RECEIVING_SCENES,
    }
    if cl and not cl.completed_at:
        scene = cl.current_scene
        if scene == 0:                      # the route re-pick screen (#76)
            ctx["scene"] = 0
            return render(request, "explore/receiving.html", ctx)
        skipped = checklists.skipped_scenes(cl.workflow, cl.route)
        if scene in skipped:                # a run parked on a step its route skips
            scene = cl.current_scene = checklists.step_from(cl.workflow, cl.route, scene)
            cl.save(update_fields=["current_scene", "updated_at"])
        ctx["skipped"] = sorted(skipped)
        ctx["first_scene"] = checklists.first_scene(cl.workflow, cl.route)
        ctx.update({"scene": scene,
                    "scene_title": checklists.receiving_scene_title(scene),
                    "saved": cl.state.get(checklists.receiving_scene_key(scene), {})})
        if scene == 1:
            ctx["n_items"] = len(_manifest())
        if scene == 2:
            insts = _institution_options(api)
            ctx["inst_pick"] = _inst_pick(
                insts, "location_id", req=True,
                sel=(ctx["saved"].get("location") or {}).get("institution_id")
                    or _default_institution(request, api, inst, insts))
            ctx["arrived_default"] = timezone.localtime().strftime("%Y-%m-%dT%H:%M")
        if scene == 3:
            try:
                spec = _spec_data(api.get_component(part_id))
            except requests.RequestException:
                spec = None
            poc_name, poc_email = checklists.poc_from(
                preship.state if preship else None, spec)
            try:
                who = api.whoami().get("data") or {}
            except Exception:
                who = {}
            r2 = cl.state.get("Receiving2", {})
            ctx["email_html"] = checklists.receiving_email_html(
                part_id, poc_name, poc_email,
                who.get("full_name") or who.get("username") or "",
                who.get("email") or "",
                (r2.get("location") or {}).get("institution_name", ""),
                r2.get("arrived") or "")
            ctx["mailto"] = checklists.receiving_mailto(
                part_id, poc_name, poc_email,
                who.get("full_name") or who.get("username") or "",
                who.get("email") or "",
                (r2.get("location") or {}).get("institution_name", ""),
                r2.get("arrived") or "")
    return render(request, "explore/receiving.html", ctx)


@login_not_required
@fnal_login_required
@require_POST
def explore_box_reset_view(request, part_id):
    """Reset on the item page's Shipping Workflows pane (Hajime 2026-11-05,
    #212): drop the box's three CETS checklist runs (pre-shipping, shipping,
    receiving) so the physical container can be packed and shipped again.
    Local only — HWDB keeps the previous trip's checklists and sheets in the
    Item Specifications (append-only, #73); the next pre-shipping run writes
    a new version over them. The page confirms before posting."""
    inst = instance_of(request)
    part_url = _rev(request, "explore:part", args=[part_id])
    ptid = part_id.rsplit("-", 1)[0]
    if inst not in settings.HWDB_WRITE_INSTANCES or not curation.is_shipping_type(inst, ptid):
        return HttpResponseForbidden("Checklists are not enabled here.")
    runs = BoxChecklist.for_instance(inst).filter(part_id=part_id)
    names = sorted(dict(BoxChecklist.WORKFLOWS).get(c.workflow, c.workflow)
                   for c in runs)
    n, _per_model = runs.delete()
    if not n:
        messages.info(request, "No checklist runs to reset.")
        return redirect(part_url)
    messages.success(request, f"Checklists reset — {', '.join(names)} cleared; "
                              "the box can be packed again.")
    activity.log(inst, ActivityEvent.KIND_CHECKLIST,
                 f"{part_id}: shipping checklists reset ({', '.join(names)} cleared)",
                 part_id=part_id, part_type_id=ptid,
                 actor=activity.actor_of(request))
    return redirect(part_url)


@login_not_required
@fnal_login_required
def explore_assembly_view(request, part_id):
    """One level of a part's assembly tree as JSON — a node's direct children
    with their live QC flags (ADR-0015). Lazy-load target for deeper expansion
    on the part page; the first level is rendered server-side. FNAL-gated."""
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        return JsonResponse({"error": "fnal_link", "link": reverse("hwdb:link")}, status=409)
    except FnalUnavailable:
        return JsonResponse({"error": "unavailable"}, status=502)

    api = FnalDbApiClient(settings.HWDB_PROFILES[instance_of(request)]["api"], bearer)
    try:
        children = assembly_children(api, part_id)
    except Exception:
        logger.exception("explore_assembly_view(%s) crashed", part_id)
        return JsonResponse({"error": "fetch_failed"}, status=502)

    for c in children:
        c["url"] = (_rev(request, "explore:part", args=[c["part_id"]])
                    if c.get("part_id") else None)
    return JsonResponse({"children": children})


@login_not_required
@fnal_login_required
def explore_ancestors_view(request, part_id):
    """The containers above ``part_id`` as JSON, nearest first (Anselmo
    2026-12-01) — the part page asks for those above its item's parent after
    it has rendered, so the chain costs the page no time: one ``/container``
    read per level (``parts.ancestors``). A cable type, by the mirror's word,
    ends the chain. Each says the Detector Position it is at (``at``) and
    whether a walk up to a position ends at it (``stop``) — the item page's
    way to a position (#256). FNAL-gated."""
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        return JsonResponse({"error": "fnal_link", "link": reverse("hwdb:link")}, status=409)
    except FnalUnavailable:
        return JsonResponse({"error": "unavailable"}, status=502)
    inst = instance_of(request)
    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)
    cables = set(HierarchyNode.for_instance(inst)
                 .filter(level=HierarchyNode.LEVEL_TYPE, category="cable")
                 .values_list("part_type_id", flat=True))
    try:
        chain = ancestors(api, part_id, stop=lambda pid: pid.rsplit("-", 1)[0] in cables)
    except Exception:
        logger.exception("explore_ancestors_view(%s) crashed", part_id)
        return JsonResponse({"error": "fetch_failed"}, status=502)
    # #256: which of them is at a Detector Position (the who-is-where table's word, no read), and where a walk up to
    # one ends: at a cable, and at a shipping box — neither is a place in the detector
    at = _positions_at(request, inst, [c["part_id"] for c in chain])
    for c in chain:
        ptid = c["part_id"].rsplit("-", 1)[0]
        c["url"] = _rev(request, "explore:part", args=[c["part_id"]])
        c["at"] = at.get(c["part_id"])
        c["stop"] = ptid in cables or curation.is_shipping_type(inst, ptid)
    return JsonResponse({"ancestors": chain})


@login_not_required
@fnal_login_required
def explore_es_subtree_view(request, part_id):
    """The executive summary's sub-component list: the DIRECT children only
    (Hajime 2026-07-30 — the recursive walk ran deep and slow on CRUs) with
    per-item status / uploaded / certified, loaded lazily via htmx so the
    signing page renders fast. Read-only. Errors render as in-page hints at
    200 — htmx 1.x doesn't swap non-2xx responses (the page's error handler
    covers those). no-store: Safari caches XHR GETs aggressively when no
    Cache-Control is sent, and a stale cached fragment survives refreshes."""
    ctx = {"part_id": part_id, "rows": [], "truncated": False, "error": None,
           "show_es": False}
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        ctx["error"] = "link"
    except FnalUnavailable:
        ctx["error"] = "unavailable"
    if ctx["error"] is None:
        api = FnalDbApiClient(settings.HWDB_PROFILES[instance_of(request)]["api"], bearer)
        try:
            ctx["rows"], ctx["truncated"] = subtree_rows(api, part_id)
            # #202: each child's real comments (tool boilerplate dropped, as
            # in the PDF), for the list under the table
            ctx["comments"] = [
                {**r, "comments": c} for r in ctx["rows"]
                if (c := execsummary._real_comment(r.get("comments")))]
            # each child's own ES comments log (Hajime 2026-10-12), swapped
            # out-of-band into the Comments log card below the item's own
            ctx["sub_logs"] = execsummary.collect_sub_logs(api, ctx["rows"])
        except Exception:
            logger.exception("explore_es_subtree_view(%s) crashed", part_id)
            ctx["error"] = "fetch_failed"
    if ctx["error"] is None:
        # The ES column (#83): on a config-carrying type, each child gets its
        # ES-page link (and whether a summary exists yet) merged into the
        # rows. Best-effort — a failure just leaves the list without the
        # column.
        try:
            cfg, _msg = execsummary.load_config(api, part_id.rsplit("-", 1)[0])
            if cfg and ctx["rows"]:
                has = _has_es_map(api, [r["part_id"] for r in ctx["rows"]])
                for row in ctx["rows"]:
                    row["es"] = {"has_es": bool(has.get(row["part_id"])),
                                 "url": _rev(request, "explore:exec_summary",
                                             args=[row["part_id"]])}
                ctx["show_es"] = True
        except Exception:
            logger.warning("es subtree: sub-ES info for %s failed",
                           part_id, exc_info=True)
    resp = render(request, "explore/_es_subtree.html", ctx)
    resp["Cache-Control"] = "no-store"
    return resp


# A full part id, e.g. ``D08100100003-00226`` — type-id segment then a sequence.
_PID_RE = re.compile(r"^[A-Za-z0-9]{8,}-\w+$")


@login_not_required
@fnal_login_required
def explore_search_view(request):
    """Instant search over the local mirror (ADR-0014): jump to a component
    type's leaf page or a part's detail page by name / id. Mirror-only, so no
    FNAL needed; live cross-field 'advanced' search is a later addition."""
    return render(request, "explore/search.html",
                  {"active_nav": "search", "q": request.GET.get("q", ""),
                   "sidebar": navigation.sidebar_tree(instance_of(request), {})})


@login_not_required
@fnal_login_required
def explore_activities_view(request):
    """The Activities feed (#88): latest mirrored changes on this instance —
    sync summaries (one row per run, never per item) and in-app writes.
    Mirror-only; a rolling window pruned to the last month, so the part page
    stays the authoritative history.

    ``?watched=1`` (#90) narrows the feed to events matching the user's
    watches. Unread rows are highlighted; reading is an explicit act — the
    "Mark all read" button (watch_seen) — never a side effect of a visit."""
    inst = instance_of(request)
    activity.prune()
    actor = activity.actor_of(request)
    watched = request.GET.get("watched") == "1"
    n_watches = watches.subs_for(inst, actor).count()
    qs = (watches.watched_events(inst, actor) if watched
          else ActivityEvent.for_instance(inst))
    unread_ids = set(watches.unread_events(inst, actor)
                     .values_list("id", flat=True))
    page_obj = Paginator(qs, 100).get_page(request.GET.get("page"))
    return render(request, "explore/activities.html", {
        "active_nav": "activities",
        "sidebar": navigation.sidebar_tree(inst, {}),
        "page_obj": page_obj,
        "retention_days": activity.RETENTION_DAYS,
        "watched": watched,
        "n_watches": n_watches,
        "unread_ids": unread_ids,
    })


@login_not_required
@fnal_login_required
@require_POST
def explore_watch_toggle_view(request):
    """Watch/unwatch a component type (``part_type_id`` only) or a single
    part — box or item (``part_id`` set) (#90). Local-only, no HWDB; the
    watcher is the FNAL identity, like the feed's actor."""
    inst = instance_of(request)
    part_id = (request.POST.get("part_id") or "").strip()
    ptid = (request.POST.get("part_type_id") or "").strip()
    label = (request.POST.get("label") or "").strip()
    if not part_id and not ptid:
        return HttpResponseBadRequest("Nothing to watch.")
    now_watching = watches.toggle(
        inst, activity.actor_of(request),
        part_id=part_id, part_type_id=ptid, label=label)
    target = part_id or label or ptid
    if now_watching:
        messages.success(request, f"Watching {target} — its events show under "
                                  "Activities › Watching.")
    else:
        messages.success(request, f"Stopped watching {target}.")
    return redirect(_safe_next(request, _rev(request, "explore:activities")))


@login_not_required
@fnal_login_required
@require_POST
def explore_watch_seen_view(request):
    """"Mark all read" (#90): stamp every watch's seen mark to now. The only
    way unread clears — viewing a page never marks anything."""
    inst = instance_of(request)
    watches.mark_seen(inst, activity.actor_of(request))
    return redirect(_safe_next(
        request, _rev(request, "explore:activities") + "?watched=1"))


@login_not_required
@fnal_login_required
def explore_ops_view(request):
    """The ops page (#194): who uses the app, what broke, how the server is
    doing — users and their request counts, the WARNING+ log tail, sync
    health on both instances, the Activities feed by day, sheet uploads,
    machine facts, the access-log tail. Only the usernames in
    ``settings.OPS_USERS`` may open it; everyone else gets a 404 so the page
    doesn't advertise itself. Local database and log files only, never
    HWDB (``ops.collect``)."""
    if not ops.allowed(request.user):
        raise Http404
    return render(request, "explore/ops.html", {"active_nav": "ops", **ops.collect()})


def explore_ops_errors_view(request):
    """The warning log's whole tail (#194) — the ops page shows only the
    newest few from the last days. Same gate."""
    if not ops.allowed(request.user):
        raise Http404
    now = timezone.now()
    return render(request, "explore/ops_errors.html", {
        "active_nav": "ops", "now": now, "errors": ops.errors(now), "limit": ops.ERROR_LINES})


def explore_ops_sync_errors_view(request):
    """Every mirror node with a sync error, in full (#194) — the ops page
    only counts them, since most are HWDB refusing a type. Same gate."""
    if not ops.allowed(request.user):
        raise Http404
    now = timezone.now()
    return render(request, "explore/ops_sync_errors.html", {
        "active_nav": "ops", "now": now, "rows": ops.sync_errors(now)})


@login_not_required
@fnal_login_required
def explore_walkthroughs_view(request):
    """#276 (Chao 2026-12-22): the playable training's topics, by area —
    whatever is recorded in ``settings.WALKTHROUGH_DIR``."""
    return render(request, "explore/walkthroughs.html", {
        "active_nav": "walkthroughs", "groups": walkthroughs.listing()})


@login_not_required
@fnal_login_required
def explore_walkthrough_view(request, slug):
    """One topic's player."""
    walk = walkthroughs.load(slug)
    if walk is None:
        raise Http404("No such walkthrough.")
    walk["base"] = _rev(request, "explore:walkthrough", args=[slug])
    return render(request, "explore/walkthrough.html", {"active_nav": "walkthroughs", "walk": walk})


@login_not_required
@fnal_login_required
def explore_walkthrough_picture_view(request, slug, size, step):
    """A step's picture. A view and not a static file: those are served
    without a login (Chao: "only for legit users"). The player's address
    carries the recording's time, so a browser may keep it."""
    path = walkthroughs.picture(slug, size, step)
    if path is None:
        raise Http404("No such picture.")
    resp = FileResponse(path.open("rb"), content_type="image/jpeg")
    resp["Cache-Control"] = "private, max-age=604800"
    return resp


def explore_docs_view(request):
    """External DUNE HWDB documentation links (training site, API reference,
    the HWDB web UIs, consortium references). Static curated content — the
    link list lives in the template; API-doc links follow the instance."""
    inst = instance_of(request)
    return render(request, "explore/docs.html", {
        "active_nav": "docs",
        "sidebar": navigation.sidebar_tree(inst, {}),
        "instance": inst,
        "hwdb_ui_base": settings.HWDB_PROFILES[inst]["ui"],
        "hwdb_ui_prod": settings.HWDB_PROFILES["prod"]["ui"],
        "hwdb_ui_dev": settings.HWDB_PROFILES["dev"]["ui"],
    })


@login_not_required
@fnal_login_required
def explore_docs_plots_view(request):
    """The Plots page, at length: data sources, cuts, series, the chart and
    sharing, then the Draw syntax — ROOT's TTree::Draw as this explorer
    reads it, each rule with examples. Static prose in the template; reached
    from the "? syntax" popover (at #draw) and the Docs page."""
    inst = instance_of(request)
    return render(request, "explore/docs_plots.html", {
        "active_nav": "docs",
        "sidebar": navigation.sidebar_tree(inst, {}),
    })


@login_not_required
@fnal_login_required
def explore_docs_permissions_view(request):
    """Who may write what in HWDB, as far as this project has verified it
    (Chao 2026-10-09: the training site names the flags but not what gates
    each write). Static prose in the template; each rule says how it was
    established — a probe, Hajime, or the training site — so a reader can
    tell a verified rule from a reported one."""
    inst = instance_of(request)
    return render(request, "explore/docs_permissions.html", {
        "active_nav": "docs",
        "sidebar": navigation.sidebar_tree(inst, {}),
        "hwdb_ui_base": settings.HWDB_PROFILES[inst]["ui"],
    })


def explore_docs_checklist_editor_view(request):
    """The checklist editor, at length: the checklist card, sections and
    rules, placement and the grid, every field type with its controls, the
    table column syntax, the schema JSON. Static prose in the template;
    reached from the editor's header and the Docs page."""
    inst = instance_of(request)
    return render(request, "explore/docs_checklist_editor.html", {
        "active_nav": "docs",
        "sidebar": navigation.sidebar_tree(inst, {}),
    })


def _account_mine(request, inst, actor) -> dict:
    """What both of the account's pages show (Chao 2026-12-21: "it should be
    on both"): the checklists the login bookmarked and the open issues it
    is responsible for. Local tables only."""
    # Bookmarked checklists (#111): quick links to their PID choosers,
    # grouped by the type's System › Subsystem (from the hierarchy mirror).
    bms = list(ChecklistBookmark.for_instance(inst).filter(username=actor))
    nodes = {n.part_type_id: n for n in HierarchyNode.for_instance(inst).filter(
        level=HierarchyNode.LEVEL_TYPE,
        part_type_id__in={b.part_type_id for b in bms})}
    bm_groups: dict[str, list] = {}
    warm = []   # #157: the chooser and blank form of each, cached for offline
    for b in bms:
        n = nodes.get(b.part_type_id)
        if b.name:
            b.label = b.name
            b.url = _rev(request, "explore:type_checklist",
                         args=[b.part_type_id, b.name])
            warm += [b.url, _rev(request, "explore:checklist_blank",
                                 args=[b.part_type_id, b.name])]
        else:   # no checklist name: the type's Resources page (Hajime 2026-11-20) — live, so not cached
            b.label = f"Resources · {n.name}" if n and n.name else "Resources"
            b.url = _rev(request, "explore:production_resources", args=[b.part_type_id])
        key = (f"{n.system_name} › {n.subsystem_name}" if n and n.subsystem_name
               else (n.system_name if n else ""))
        bm_groups.setdefault(key, []).append(b)
    return {"bookmark_groups": sorted(bm_groups.items()), "bookmark_warm": warm,
            "my_issues": issues.search(me=actor, mine="assigned")["rows"],
            "my_issues_url": _rev(request, "explore:issues") + "?me=assigned"}


@login_not_required
@fnal_login_required
def explore_profile_view(request):
    """The signed-in user's HWDB identity for this instance: name, username,
    email, account flags, and the roles their FNAL account holds (``users/
    whoami``), with the checklists they bookmarked; what they watch is
    ``explore_watching_view``. Roles are instance-scoped — the same person has different ids
    and grants on dev vs prod — so the page states which instance it reflects.
    Reachable from the user chip in the top nav. Read-only."""
    inst = instance_of(request)
    home_url = _rev(request, "explore:home")
    page_url = _rev(request, "explore:profile")
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        link = reverse("hwdb:link")
        return redirect(f"{link}?{urlencode({'next': page_url, 'reason': 'expired'})}")
    except FnalUnavailable:
        messages.error(request, FNAL_UNAVAILABLE)
        return redirect(home_url)

    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)
    try:
        who = api.whoami().get("data") or {}
    except requests.RequestException as e:
        messages.error(request, f"HWDB didn’t return your account — {_hwdb_error_detail(e)}")
        return redirect(home_url)

    roles = sorted((r for r in who.get("roles") or [] if isinstance(r, dict)),
                   key=lambda r: r.get("name") or "")
    # "Chao Zhang" → CZ (first + last name), not the first two letters.
    words = (who.get("full_name") or "").split()
    initials = ((words[0][0] + words[-1][0]).upper() if len(words) >= 2
                else (who.get("full_name") or who.get("username") or "?")[:2].upper())
    if who.get("full_name"):  # header avatar initials (see _is_architect)
        request.session["fnal_full_name"] = who["full_name"]
    # The session keeps the flags and roles the pages gate on (_is_architect,
    # _is_admin, _my_roles); this page has just read them, so a visit brings
    # them up to date — a grant made since sign-in shows without signing out
    # (Chao 2026-12-03: an administrator on prod was told No at a mint).
    request.session[f"hwdb_architect_{inst}"] = bool(who.get("architect"))
    request.session[f"hwdb_admin_{inst}"] = who.get("administrator") is True
    request.session[f"hwdb_roles_{inst}"] = [
        {"id": r["id"], "name": str(r.get("name") or r["id"])} for r in roles if r.get("id") is not None]
    return render(request, "explore/profile.html", {   # no folders' sidebar: an account's page has no use for it (Chao 2026-12-21)
        "active_nav": "profile",
        "instance": inst,
        "who": who,
        "roles": roles,
        "initials": initials,
        **_account_mine(request, inst, activity.actor_of(request)),
    })


@login_not_required
@fnal_login_required
def explore_watching_view(request):
    """What the signed-in user watches on this instance (#90) — quick links
    with unwatch — and the recent events on it; the profile page's watch
    sections as a page of their own (Chao 2026-12-21: "move the profile and
    watch list to two separate pages (both in the menu)"). All from the
    local tables, no HWDB. Unread only clears via the explicit "Mark all
    read" button."""
    inst = instance_of(request)
    actor = activity.actor_of(request)
    subs = list(watches.subs_for(inst, actor))
    for s in subs:
        s.url = (_rev(request, "explore:part", args=[s.part_id]) if s.part_id
                 else navigation.leaf_path_for(inst, s.part_type_id))
    unread_ids = set(watches.unread_events(inst, actor)
                     .values_list("id", flat=True))
    return render(request, "explore/watching.html", {
        "active_nav": "watching",
        "instance": inst,
        "watch_subs": subs,
        "watch_events": list(watches.watched_events(inst, actor)[:20]),
        "unread_ids": unread_ids,
        "unread_total": len(unread_ids),
        **_account_mine(request, inst, actor),
    })


@login_not_required
@fnal_login_required
def explore_search_api_view(request):
    """JSON results for the instant search box — component types + mirrored
    parts matching ``q`` (substring, case-insensitive), plus a direct-open hint
    when ``q`` looks like a full part id. Reads only the mirror. ``groups=1``
    (#232, the component list editor) adds the systems and subsystems
    matching by name."""
    q = (request.GET.get("q") or "").strip()
    if len(q) < 2:
        return JsonResponse({"types": [], "parts": [], "direct_part": None})

    inst = instance_of(request)
    types = []
    type_qs = (HierarchyNode.for_instance(inst)
               .filter(level=HierarchyNode.LEVEL_TYPE)
               .filter(Q(name__icontains=q) | Q(part_type_id__icontains=q)
                       | Q(full_name__icontains=q))
               .order_by("system_name", "subsystem_name", "name")[:25])
    for n in type_qs:
        path = navigation.leaf_path_for(inst, n.part_type_id)
        if path:  # only types whose curated family is browsable are reachable
            types.append({
                "name": n.name, "part_type_id": n.part_type_id,
                "sub": f"{n.system_name} › {n.subsystem_name}",
                "n_components": n.n_components, "path": path,
            })

    parts = [
        {"part_id": pid, "part_type_id": ptid, "serial_number": serial,
         "path": _rev(request, "explore:part", args=[pid])}
        for pid, ptid, serial in (HwdbComponentEvent.for_instance(inst)
                                  .filter(Q(part_id__icontains=q)
                                          | Q(serial_number__icontains=q))
                                  .order_by("part_id")
                                  .values_list("part_id", "part_type_id", "serial_number")[:25])
    ]
    direct = q if _PID_RE.match(q) else None
    groups = [
        {"node": n.pk, "name": n.name,
         "sub": (f"system {n.project}.{n.system_id:03d}" if n.level == HierarchyNode.LEVEL_SYSTEM
                 else f"subsystem of {n.system_name} · {n.project}.{n.system_id:03d}.{n.subsystem_id or 0:03d}")}
        for n in (HierarchyNode.for_instance(inst).exclude(level=HierarchyNode.LEVEL_TYPE).filter(name__icontains=q)
                  .order_by("-level", "system_name", "name")[:8])   # systems before subsystems
    ] if request.GET.get("groups") else None
    return JsonResponse({
        "types": types, "parts": parts, "direct_part": direct,
        "direct_part_url": _rev(request, "explore:part", args=[direct]) if direct else None,
        **({"groups": groups} if groups is not None else {}),
    })


def _sheet_jobs(request, inst, part_type_id):
    return SheetJob.for_instance(inst).filter(part_type_id=part_type_id,
                                              username=activity.actor_of(request))


def _test_keys(api, part_type_id, name: str) -> list[str]:
    """The keys of an existing test type's datasheet (best effort, any of
    the shapes HWDB has used) — bare column headers naming one auto-map."""
    if not name:
        return []
    try:
        rows = api.get_test_types(part_type_id).get("data") or []
    except Exception as e:
        logger.warning("test types for %s failed: %s", part_type_id, e)
        return []
    for r in rows:
        if isinstance(r, dict) and r.get("name") == name:
            spec = r.get("specifications")
            if isinstance(spec, dict) and "datasheet" not in spec:
                spec = ((r.get("properties") or {}).get("specifications")) or spec
            if isinstance(spec, list):
                spec = spec[-1] if spec else {}
            if isinstance(spec, dict) and isinstance(spec.get("datasheet"), dict):
                spec = spec["datasheet"]
            return [str(k) for k in spec] if isinstance(spec, dict) else []
    return []


def _sheet_apply(request, api, inst, part_type_id, job, post, make_api, only: str = "") -> JsonResponse:
    """One apply request: the pending plan rows in order for
    ``APPLY_SECONDS`` or ``APPLY_ROWS`` rows, whichever comes first — then
    the page asks again (and moves its progress bar). #197 (Hajime 2026-10-07:
    5000 new items took 21 min, the Python tool 5): item and test rows run
    through ``APPLY_WORKERS`` threads, each with its own client
    (``make_api``), in slices of plan order; HWDB calls happen in the
    workers, the mirror rows and the job are written from this thread, and
    the job is saved once per request rather than per row. A row that hit
    an outage-shaped error (timeout, connection drop, 5xx — the Python
    tool's "timeout on the server side", which its second try always
    cured) waits ``RETRY_WAIT`` and goes once more. A request lost mid-way
    redoes its rows: a create re-checks the serial, a test row checks for
    an identical record, a patch is idempotent. An attachment row (#179)
    is one request carrying its file, as before. ``only`` = one row's
    ``n`` (#198: the per-row Retry)."""
    try:
        type_record = api.get_component_type(part_type_id)
    except requests.RequestException as e:
        return JsonResponse({"error": _hwdb_error_detail(e)}, status=502)
    template = _spec_template(type_record)
    tdata = type_record.get("data") or {}
    connectors = tdata.get("connectors") or {}
    manufacturers = [m for m in tdata.get("manufacturers") or [] if isinstance(m, dict)]
    # #178: the test type, created on first use like the checklists' (#95); attachments only look one up
    test_type_id = _test_type_lookup(api, part_type_id, None if job.kind == SheetJob.KIND_IMAGE
                                     else "Created by a sheet upload via HWDB Explorer")
    rows = job.rows
    pending = [row for row in rows if row.get("state") == "pending" and (not only or str(row["n"]) == only)]
    out: list[dict] = []

    def record(row):
        out.append({"n": row["n"], "pid": row.get("pid") or "", "state": row["state"],
                    "error": row.get("error") or "", "done": row.get("done") or [],
                    "image_id": row.get("image_id") or ""})

    if job.kind == SheetJob.KIND_IMAGE:   # #179: one row per request, the file comes with it
        row = next((r for r in pending if str(r["n"]) == post.get("n")), None)
        if row is not None:
            f = request.FILES.get("file")
            if not f:
                return JsonResponse({"error": "no file"}, status=400)
            try:
                pid, done, image_id = sheetupload.apply_image_row(
                    api, row, f, mimetypes.guess_type(f.name)[0] or f.content_type or "application/octet-stream",
                    test_type_id)
                row.update(pid=pid, state="done", error="", done=done, image_id=image_id)
            except sheetupload.SheetError as e:
                row.update(state="error", error=str(e))
            except requests.RequestException as e:
                row.update(state="error", error=_hwdb_error_detail(e))
            record(row)
    else:
        # the test types once, here, so the workers only read the lookup's cache
        try:
            for name in sorted({r["rec"].get("test_name") or "" for r in pending}):
                if job.kind == SheetJob.KIND_TEST and name:
                    test_type_id(name)
        except sheetupload.SheetError as e:
            return JsonResponse({"error": str(e)}, status=502)
        tls = local()
        arrived = timezone.localtime().isoformat()

        def _init():
            tls.client = make_api()

        def work(row):
            """HWDB only — no database from a worker thread. Returns the row,
            its outcome fields, and the mirror detail to store."""
            w = tls.client
            for attempt in (1, 2):
                try:
                    if job.kind == SheetJob.KIND_TEST:
                        pid, done = sheetupload.apply_test_row(w, part_type_id, row, test_type_id)
                        return row, dict(pid=pid, state="done", error="", done=done), None
                    pid, done = sheetupload.apply_row(
                        w, part_type_id, row, template, connectors, manufacturers,
                        lambda tid, sn: _hwdb_serials(w, tid, sn), arrived)
                    return row, dict(pid=pid, state="done", error="", done=done), events.fetch_component_row(w, pid)
                except sheetupload.SheetError as e:
                    return row, dict(state="error", error=str(e)), None
                except requests.RequestException as e:
                    msg = _hwdb_error_detail(e)
                    if attempt == 1 and isinstance(msg, _HwdbDown):
                        time.sleep(sheetupload.RETRY_WAIT)
                        continue
                    return row, dict(state="error", error=str(msg)), None

        started = time.monotonic()
        slice_ = 2 * sheetupload.APPLY_WORKERS
        with ThreadPoolExecutor(max_workers=sheetupload.APPLY_WORKERS, initializer=_init) as pool:
            for i in range(0, len(pending), slice_):
                if time.monotonic() - started > sheetupload.APPLY_SECONDS or len(out) >= sheetupload.APPLY_ROWS:
                    break
                for row, fields, detail in pool.map(work, pending[i:i + slice_]):
                    row.update(fields)
                    if detail is not None:
                        events.store_component_row(inst, row["pid"], detail)
                    record(row)
    if out:
        job.rows = rows
        job.save(update_fields=["rows", "updated_at"])
    if any("created" in r["done"] for r in out):   # the sidebar / Type View count is the node's, synced rarely (Chao 2026-10-08)
        n = HwdbComponentEvent.for_instance(inst).filter(part_type_id=part_type_id).count()
        (HierarchyNode.for_instance(inst).filter(level=HierarchyNode.LEVEL_TYPE, part_type_id=part_type_id, n_components__lt=n)
         .update(n_components=n))
    left = sum(1 for r in rows if r.get("state") == "pending")
    if (not left or post.get("last") == "1") and out:
        c = job.counts()
        what = (f"{c['posted']} “{job.test_name}” test records posted on {part_type_id} items"
                if job.kind == SheetJob.KIND_TEST else
                f"{c['attached']} files attached to {part_type_id} items" if job.kind == SheetJob.KIND_IMAGE else
                f"{c['created']} {part_type_id} items created, {c['updated']} updated")
        activity.log(inst, ActivityEvent.KIND_ITEM, f"Sheet “{job.name}”: {what}, {c['failed']} failed",
                     part_type_id=part_type_id, actor=activity.actor_of(request))
    return JsonResponse({"rows": out, "left": left})


@login_not_required
@fnal_login_required
def explore_sheet_upload_view(request, part_type_id, job_id=None):
    """#177 / #178 (Hajime 2026-09-24): a spreadsheet → HWDB, the utility's
    ``hwdb-upload`` Item and Test records in the Explorer. Without a job:
    the upload form and the user's jobs for this type (``step=file`` parses
    every tab of the file into a job, the first tab with rows selected, its
    kind read off the sheet). With a job: the tab (``step=tab`` switches),
    the record kind (``step=kind``: items, or one test record per row), the
    columns mapped to fields (``step=map`` saves the mapping and plans
    every row against the type's live listing, writing nothing), the plan,
    and Upload (``step=apply``, short requests until nothing is pending;
    ``step=delete`` removes the job). Jobs untouched for ``RETENTION_DAYS``
    are pruned on every page load. Write instances only; the type's
    roles are said up front (#173), HWDB enforces them."""
    inst = instance_of(request)
    if inst not in settings.HWDB_WRITE_INSTANCES:
        return HttpResponseForbidden("Sheet uploads are not enabled here.")
    post = request.POST if request.method == "POST" else {}
    step = post.get("step") or ""
    page_url = _rev(request, "explore:sheet_upload", args=[part_type_id])
    try:
        bearer = mint_for(request)
    except FnalLinkRequired:
        if step in ("file", "apply"):
            return JsonResponse({"error": "FNAL link expired — reload the page."}, status=401)
        link = reverse("hwdb:link")
        return redirect(f"{link}?{urlencode({'next': request.path, 'reason': 'expired'})}")
    except FnalUnavailable:
        if step in ("file", "apply"):
            return JsonResponse({"error": FNAL_UNAVAILABLE}, status=503)
        messages.error(request, FNAL_UNAVAILABLE)
        return redirect(_rev(request, "explore:home"))
    api = FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer)
    if step != "apply":
        SheetJob.prune(sheetupload.RETENTION_DAYS)
    node = (HierarchyNode.for_instance(inst)
            .filter(level=HierarchyNode.LEVEL_TYPE, part_type_id=part_type_id).first())
    ctx = {"part_type_id": part_type_id, "type_name": node.name if node else "",
           "type_url": navigation.leaf_path_for(inst, part_type_id) or "",
           "role_gate": _type_role_gate(request, inst, api, part_type_id),
           "retention_days": sheetupload.RETENTION_DAYS}
    if job_id is None:
        if step == "file":
            f = request.FILES.get("file")
            if not f or f.size > sheetupload.UPLOAD_MAX:
                return JsonResponse({"error": "Choose a CSV, Excel, JSON or zip file under 20 MB."}, status=400)
            try:
                sheets = sheetupload.read_sheets(f.name, f.read())
            except Exception as e:
                logger.warning("sheet upload: parse failed: %s", e)
                return JsonResponse({"error": f"Couldn’t read {f.name}."}, status=400)
            if not sheets:
                return JsonResponse({"error": "No header row found in the file."}, status=400)
            sheet = next((s for s in sheets if s["rows"]), sheets[0])
            try:
                type_record = api.get_component_type(part_type_id)
            except requests.RequestException as e:
                return JsonResponse({"error": f"Couldn’t read the type from HWDB — {_hwdb_error_detail(e)}"},
                                    status=502)
            kind, test_name = sheetupload.detect_kind(sheet)
            mapping = sheetupload.auto_map(sheet["columns"], _spec_template(type_record),
                                           (type_record.get("data") or {}).get("connectors") or {},
                                           _test_keys(api, part_type_id, test_name), kind)
            job = SheetJob.objects.create(
                instance=inst, part_type_id=part_type_id, username=activity.actor_of(request),
                name=f.name, tabs=sheets, sheet=sheet, mapping=mapping, kind=kind, test_name=test_name)
            return JsonResponse({"url": _rev(request, "explore:sheet_upload", args=[part_type_id, job.pk])})
        ctx["jobs"] = [(j, j.counts()) for j in _sheet_jobs(request, inst, part_type_id)]
        return render(request, "explore/sheet_upload.html", ctx)
    job = _sheet_jobs(request, inst, part_type_id).filter(pk=job_id).first()
    if job is None:
        messages.error(request, "That upload is gone.")
        return redirect(page_url)
    if step == "delete":
        job.delete()
        return redirect(page_url)
    if step == "retry":   # #198: the rows HWDB refused or lost go back to pending; sheet problems need a new sheet
        only = post.get("n") or ""
        for r in job.rows:
            if r.get("state") == "error" and r.get("action") != "error" and (not only or str(r["n"]) == only):
                r.update(state="pending", error="")
        job.save(update_fields=["rows", "updated_at"])
        if job.kind == SheetJob.KIND_IMAGE:   # the files have to be picked again
            return redirect(request.path)
        if only:                               # one row: back to pending and sent in the same request
            return _sheet_apply(request, api, inst, part_type_id, job, post,
                                lambda: FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer), only=only)
        return JsonResponse({"rows": [], "left": sum(1 for r in job.rows if r.get("state") == "pending")})
    if request.method == "GET" and request.GET.get("csv") and job.rows:   # #198: the result list, for the record
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["Row", "Item", "PID", "Action", "Changes", "Result", "Image id"])
        for r in job.rows:
            w.writerow([", ".join(str(x) for x in r.get("rows") or []), r.get("key") or "", r.get("pid") or "",
                        r.get("action") or "", " · ".join(r.get("changes") or []),
                        r.get("error") if r.get("state") == "error" else
                        ", ".join(r.get("done") or []) if r.get("state") == "done" and r.get("action") != "skip"
                        else r.get("state") or "", r.get("image_id") or ""])
        resp = HttpResponse(buf.getvalue(), content_type="text/csv; charset=utf-8")
        stem = "".join(c for c in job.name.rsplit(".", 1)[0] if c.isalnum() or c in " ._-").strip() or "sheet"
        resp["Content-Disposition"] = f'attachment; filename="{stem}-results.csv"'
        return resp
    if step == "apply":
        return _sheet_apply(request, api, inst, part_type_id, job, post,
                            lambda: FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer))
    try:
        type_record = api.get_component_type(part_type_id)
    except requests.RequestException as e:
        messages.error(request, f"Couldn’t read the type from HWDB — {_hwdb_error_detail(e)}")
        type_record = {}
    template = _spec_template(type_record)
    tdata = type_record.get("data") or {}
    connectors = tdata.get("connectors") or {}
    manufacturers = [m for m in tdata.get("manufacturers") or [] if isinstance(m, dict)]
    if step == "tab":   # another tab of the workbook: its own kind and auto-mapping, the plan starts over
        sheet = next((s for s in job.tabs if s["name"] == (post.get("tab") or "")), None)
        if sheet is not None:
            job.sheet, job.rows = sheet, []
            job.kind, job.test_name = sheetupload.detect_kind(sheet)
            job.mapping = sheetupload.auto_map(sheet["columns"], template, connectors,
                                               _test_keys(api, part_type_id, job.test_name), job.kind)
            job.save(update_fields=["sheet", "mapping", "rows", "kind", "test_name", "updated_at"])
        return redirect(request.path)
    if step == "kind":   # #178: items, tests or images — the assignments on offer differ, so re-map
        job.kind = post.get("kind") if post.get("kind") in (SheetJob.KIND_TEST, SheetJob.KIND_IMAGE) else SheetJob.KIND_ITEM
        job.rows = []
        job.mapping = sheetupload.auto_map(job.sheet["columns"], template, connectors,
                                           _test_keys(api, part_type_id, job.test_name), job.kind)
        job.save(update_fields=["kind", "mapping", "rows", "updated_at"])
        return redirect(request.path)
    if step == "map":
        job.mapping = {c: (post.get(f"col{i}") or "") for i, c in enumerate(job.sheet["columns"])}
        job.test_name = (post.get("test_name") or "").strip()[:200]
        try:
            live = itemsedit.live_rows(
                api, part_type_id,
                make_api=lambda: FnalDbApiClient(settings.HWDB_PROFILES[inst]["api"], bearer))
            events.refresh_from_listing(inst, part_type_id, live)
        except requests.RequestException as e:
            messages.error(request, f"Couldn’t read the items from HWDB — {_hwdb_error_detail(e)}")
            job.save(update_fields=["mapping", "test_name", "updated_at"])
            return redirect(request.path)
        if job.kind == SheetJob.KIND_TEST:
            job.rows = sheetupload.plan_tests(sheetupload.records(job.sheet, job.mapping, merge=False),
                                              part_type_id, live, job.test_name)
        elif job.kind == SheetJob.KIND_IMAGE:
            job.rows = sheetupload.plan_images(sheetupload.records(job.sheet, job.mapping, merge=False),
                                               part_type_id, live, job.test_name)
        else:
            makers = dict(HwdbComponentEvent.for_instance(inst).filter(part_type_id=part_type_id)
                          .exclude(manufacturer="").values_list("part_id", "manufacturer"))
            job.rows = sheetupload.plan(sheetupload.records(job.sheet, job.mapping), part_type_id, live,
                                        makers, template, connectors, _institution_options(api), manufacturers)
        job.save(update_fields=["mapping", "test_name", "rows", "updated_at"])
        return redirect(request.path)
    if job.kind == SheetJob.KIND_TEST:
        options = [("", "— not used —")] + list(sheetupload.TEST_FIELD_LABELS)
        options += [(f"test:{k}", f"Test: {k}") for k in _test_keys(api, part_type_id, job.test_name)]
    elif job.kind == SheetJob.KIND_IMAGE:
        options = [("", "— not used —")] + list(sheetupload.IMAGE_FIELD_LABELS)
    else:
        options = [("", "— not used —")] + list(sheetupload.FIELD_LABELS)
        options += [(f"spec:{k}", f"Specs: {k}") for k in template]
        options += [(f"pos:{p}", f"Position {p} ({', '.join(t)})" if t else f"Position {p}")
                    for p, t in sorted(((p, parts.accepted_types(v)) for p, v in connectors.items()),
                                       key=lambda kv: natural_key(kv[0]))]
    known = {o[0] for o in options}
    for a in job.mapping.values():
        if a and a not in known:
            options.append((a, a.replace("spec:", "Specs: ").replace("pos:", "Position ").replace("test:", "Test: ")))
            known.add(a)
    ctx.update(job=job, counts=job.counts(), options=options, is_test=job.kind == SheetJob.KIND_TEST,
               is_image=job.kind == SheetJob.KIND_IMAGE,
               pending_json=[{"n": r["n"], "file": r["rec"].get("file") or ""} for r in job.rows
                             if r.get("state") == "pending"] if job.kind == SheetJob.KIND_IMAGE else [],
               columns=[(i, c, job.mapping.get(c) or "",
                         sheetupload._show(job.sheet["rows"][0][1][i]) if job.sheet["rows"] else "")
                        for i, c in enumerate(job.sheet["columns"])],
               tabs=[(t["name"], len(t["rows"])) for t in job.tabs] if len(job.tabs) > 1 else [],
               values=[(k, v) for k, v in (job.sheet.get("values") or {}).items()],
               n_rows=len(job.sheet["rows"]), over=job.sheet.get("over") or 0)
    return render(request, "explore/sheet_upload.html", ctx)
