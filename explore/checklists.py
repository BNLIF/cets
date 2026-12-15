"""Pre-shipping checklist engine (issue #65), matching the Python Dashboard.

Scenes, field names, validation rules, the logistics CSV/email, and above
all the final HWDB patch are taken verbatim from the Dashboard's
``shippingworkflow`` module (mapped on #54): the spec keys — typos included
("acknoledgement") — must match byte-for-byte so both tools interoperate on
the same boxes. State lives in ``BoxChecklist.state`` under the Dashboard's
page keys (``PreShipping1``…``PreShipping7``).
"""

from __future__ import annotations

import csv
import io
import logging
from datetime import datetime

from urllib.parse import quote

import PIL.Image
from reportlab.graphics.barcode import code128
from reportlab.lib import units
from reportlab.lib.pagesizes import letter
from reportlab.lib.utils import ImageReader, simpleSplit
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas as rl_canvas

import requests

from . import parts, shipdocs
from .shipments import current_manifest
from .auth import FNAL_USERNAME_PREFIX

logger = logging.getLogger(__name__)


def _doc_username(username: str) -> str:
    """The username stamped into document filenames: FNAL-provisioned
    Django accounts are ``fnal:<credkey>`` (ADR-0011) — the procedure's
    conventions want the bare FNAL username."""
    return (username or "").removeprefix(FNAL_USERNAME_PREFIX) or "user"

# (scene number, state key, title) — the Dashboard's pre-shipping sequence,
# with the packing list of the FD Logistics team as step 6 (#239): the
# steps after it keep their Dashboard state keys under a number one higher.
PRESHIPPING_SCENES = [
    (1, "PreShipping1", "Gate check"),
    (2, "PreShipping2", "QA representative"),
    (3, "PreShipping3", "Point of contact"),
    (4, "PreShipping4a", "Shipment details"),
    (5, "PreShipping4b", "Transportation"),
    (6, shipdocs.PACKING_KEY, "Packing list"),
    (7, "PreShipping5", "Logistics email"),
    (8, "PreShipping6", "Acknowledgement & inspection"),
    (9, "PreShipping7", "Update HWDB"),
]
N_SCENES = len(PRESHIPPING_SCENES)
PACKING_SCENE = 6
# Step 4's HTS code for an International shipment until the shipper types
# another (Hajime 2026-11-30): the procedure's code and its name.
HTS_DEFAULT = "8543.90.8845\n“Parts of Particle Accelerators”"


SHIPPING_SCENES = [
    (1, "Shipping1", "Contents confirm"),
    (2, "Shipping2", "Shipping documents"),
    (3, "Shipping3", "Approval email"),
    (4, "Shipping4", "Final approval"),
    (5, "Shipping5", "Mark in transit"),
    (6, "ShippingBoL", "Bill of Lading"),       # #239: the final BoL / AWB, once shipped
    (7, "Shipping6", "Wrap up"),
]
N_SHIPPING_SCENES = len(SHIPPING_SCENES)


RECEIVING_SCENES = [
    (1, "Receiving1", "Contents confirm"),
    (2, "Receiving2", "Location update"),
    (3, "Receiving3", "Arrival email"),
]
N_RECEIVING_SCENES = len(RECEIVING_SCENES)

# The steps that correspond with the FD Logistics team — pre-shipping's
# email and acknowledgement, shipping's approval email, final approval and
# final Bill of Lading. The SURF route runs them always; the non-SURF and
# transshipping routes run them for an International shipment and leave
# them out for a Domestic one (Hajime 2026-12-01; before, those routes left
# out the QA representative and the packing list too, 2026-09-22 and #239).
# Transshipping also skips receiving's contents check: the box travels on
# sealed (a CRU container inside a larger one to SURF). Step 1 stays on
# every route (Hajime 2026-09-25): off SURF it drops the status / QC-flag /
# executive-summary checks and keeps the shipping-flagged checklist
# confirmations.
_LOGISTICS_STEPS = {"preshipping": {7, 8}, "shipping": {3, 4, 6}}
_TRANSSHIPPING_SKIPS = {"receiving": {1}}
_N_SCENES = {"preshipping": N_SCENES, "shipping": N_SHIPPING_SCENES,
             "receiving": N_RECEIVING_SCENES}


def is_international(preship_state: dict | None) -> bool:
    """Step 4 of a pre-shipping run says International."""
    return ((preship_state or {}).get("PreShipping4a") or {}).get("shipping_service_type") == "International"


def skipped_scenes(workflow: str, route: str, international: bool = False) -> set[int]:
    """The steps of ``workflow`` that ``route`` leaves out, the shipment
    being ``international`` or not."""
    if route not in ("confirm_non_surf", "confirm_transshipping"):
        return set()
    skip = set() if international else set(_LOGISTICS_STEPS.get(workflow, ()))
    if route == "confirm_transshipping":
        skip |= _TRANSSHIPPING_SKIPS.get(workflow, set())
    return skip


def step_from(workflow: str, route: str, scene: int, back: bool = False,
              international: bool = False) -> int:
    """The step the route runs next from ``scene`` — forward, or ``back`` —
    passing over the skipped ones. 0 = before the first (the route
    re-pick); the last step is never skipped."""
    d, skip = (-1 if back else 1), skipped_scenes(workflow, route, international)
    s = scene + d
    while 1 <= s <= _N_SCENES[workflow] and s in skip:
        s += d
    return s


def first_scene(workflow: str, route: str) -> int:
    return step_from(workflow, route, 0)


def scene_key(scene: int) -> str:
    return PRESHIPPING_SCENES[scene - 1][1]


def scene_title(scene: int) -> str:
    return PRESHIPPING_SCENES[scene - 1][2]


def shipping_scene_key(scene: int) -> str:
    return SHIPPING_SCENES[scene - 1][1]


def shipping_scene_title(scene: int) -> str:
    return SHIPPING_SCENES[scene - 1][2]


def receiving_scene_key(scene: int) -> str:
    return RECEIVING_SCENES[scene - 1][1]


def receiving_scene_title(scene: int) -> str:
    return RECEIVING_SCENES[scene - 1][2]


def artifact_filename(stem: str, username: str, original: str) -> str:
    """The procedure's document-upload naming (pp.14-18, #81):
    ``<stem>_<username>_<YYYYmmdd_HHMMSS><ext>`` — the ShippingSheet_
    convention. The extension follows the uploaded file's."""
    ext = ("." + original.rsplit(".", 1)[-1]) if "." in original else ""
    return f"{stem}_{_doc_username(username)}_{datetime.now():%Y%m%d_%H%M%S}{ext}"


# ---- Per-scene validation (the Dashboard's routes.py rules) ---------------

def clean_scene(scene: int, is_surf: bool, post) -> tuple[dict, str | None]:
    """Extract + validate one scene's fields from a POST. Returns
    ``(cleaned_state, error)`` — error None means the scene may advance."""
    g = lambda k: (post.get(k) or "").strip()

    if scene == 1:
        if not post.get("confirm_list"):
            return {}, "Confirm the gate checklist to continue."
        return {"confirm_list": True}, None

    if scene == 2:
        d = {k: g(k) for k in ("qa_rep_name", "qa_rep_email")}
        if not all(d.values()):
            return d, "QA rep name and email are required."
        return d, None

    if scene == 3:
        d = {k: g(k) for k in ("approver_name", "approver_email")}
        if not all(d.values()):
            return d, "POC name and email are required."
        return d, None

    if scene == 4:
        d = {k: g(k) for k in ("shipping_service_type", "hts_code",
                               "shipment_city", "shipment_country", "shipment_destination",
                               "dimension", "weight")}
        # The origin is asked as city and country (#239); the one string the
        # Dashboard's key and the CSV carry is made of the two.
        d["shipment_origin"] = ", ".join(v for v in (d["shipment_city"], d["shipment_country"]) if v)
        d["hts_code"] = d["hts_code"].replace("\r\n", "\n")      # a textarea: code and name on two lines
        international = d["shipping_service_type"] == "International"
        # What the FD Logistics documents ask for (#239), on every route
        # (Hajime 2026-12-01). A textarea posts CRLF line ends; the PDF
        # fields want plain ones.
        d.update({k: g(k).replace("\r\n", "\n") for k in ("consortium", "description", "materials_for",
                                                          "tc_name", "tc_email")})
        # International's two; a Domestic run keeps none from an earlier pick
        d.update({k: g(k).replace("\r\n", "\n") if international else ""
                  for k in ("shipment_port", "delivery_address")})
        if international and not is_surf:
            # Off SURF an International shipment names its destination as
            # city and country too; the one string is made of the two.
            d["shipment_dest_city"], d["shipment_dest_country"] = g("shipment_dest_city"), g("shipment_dest_country")
            d["shipment_destination"] = (f"{d['shipment_dest_city']}, {d['shipment_dest_country']}"
                                         if d["shipment_dest_city"] and d["shipment_dest_country"] else "")
        if not (d["shipment_city"] and d["shipment_country"] and d["shipment_destination"]):
            return d, "Origin (city and country) and destination are required."
        if is_surf and (not d["dimension"] or not d["weight"]):
            return d, "Dimension and weight are required for SURF shipments."
        if international and not d["hts_code"]:
            return d, "International shipments need an HTS code."
        if not international:
            # The field is hidden on Domestic (#76); a lingering code would
            # make shipping_type_of() read the box as International later.
            d["hts_code"] = ""
        if not (d["consortium"] and d["description"]):
            return d, "The consortium / organization and a description of the items are required."
        if d["materials_for"] not in ("HD", "VD", "Both", "Neither"):
            return d, "Say what the materials are for: HD, VD, both or neither."
        if international and not (d["shipment_port"] and d["delivery_address"]):
            return d, "International shipments need the port / airport and the delivery address."
        return d, None

    if scene == 5:
        d = {k: g(k) for k in ("freight_forwarder", "mode_of_transportation",
                               "expected_arrival_time")}
        # The procedure (p.7) wants Date/Time in US Central, so the input is
        # datetime-local — normalize its T-form to the Dashboard's
        # "YYYY-MM-DD HH:MM" like the other datetime fields (#80).
        d["expected_arrival_time"] = d["expected_arrival_time"].replace("T", " ")
        if is_surf and not all(d.values()):
            return d, "Forwarder, transport mode and expected arrival are required for SURF."
        return d, None

    if scene == PACKING_SCENE:
        cols = [post.getlist(k) for k in shipdocs.PACKING_COLUMNS]
        return {"rows": [dict(zip(shipdocs.PACKING_COLUMNS, (v.strip() for v in row)))
                         # a row left blank is no row — its Pkg No., first, is filled in for it
                         for row in zip(*cols) if any(v.strip() for v in row[1:])],
                "notes": g("notes")}, None

    if scene == 7:
        if not post.get("confirm_email_contents"):       # a route that runs the step sends the email
            return {}, "Confirm the email contents to continue."
        return {"confirm_email_contents": bool(post.get("confirm_email_contents"))}, None

    if scene == 8:
        d = {k: g(k) for k in ("acknowledged_by", "acknowledged_time",
                               "damage_status", "damage_description")}
        # datetime-local submits 2026-07-23T18:40 — store the Dashboard's
        # "YYYY-MM-DD HH:MM" so the CSV / HWDB spec strings match its docs.
        d["acknowledged_time"] = d["acknowledged_time"].replace("T", " ")
        d["received_acknowledgement"] = bool(post.get("received_acknowledgement"))
        if not (d["received_acknowledgement"] and d["acknowledged_by"] and d["acknowledged_time"]):
            return d, "The FD Logistics acknowledgement (name + time) is required."
        if d["damage_status"] == "damage" and not d["damage_description"]:
            return d, "Describe the damage found during visual inspection."
        return d, None

    if scene == 9:
        if not post.get("confirm_patch_hwdb"):
            return {}, "Confirm the HWDB update to continue."
        return {"confirm_patch_hwdb": True}, None

    return {}, "Unknown scene."


def clean_shipping_scene(scene: int, logistics: bool, shipping_type: str,
                         post, merged: dict) -> tuple[dict, str | None]:
    """Validate one shipping scene (the Dashboard's rules). ``logistics``:
    the run corresponds with FD Logistics — the SURF route, and an
    International shipment on the others. ``merged`` is the scene's state
    AFTER this request's uploads/fields were folded in — file requirements
    check it, since documents may have arrived on an earlier submit."""
    g = lambda k: (post.get(k) or "").strip()

    if scene == 1:
        if not post.get("confirm_list"):
            return {}, "Please confirm the component list before continuing."
        return {"confirm_list": True}, None

    if scene == 2:
        # The Bill of Lading may wait for step 6 (#239): it is often not
        # there until the box has shipped. The forwarder's final invoice is.
        if (logistics and shipping_type == "International"
                and not (merged.get("proforma_info") or {}).get("image_id")):
            return {}, "Please select a Proforma Invoice image/PDF file for this international shipment."
        return {}, None

    if scene == 3:
        d = {"confirm_email_contents": bool(post.get("confirm_email_contents"))}
        if logistics and not d["confirm_email_contents"]:
            return d, "Please confirm that you have sent the email before continuing."
        return d, None

    if scene == 4:
        d = {
            "received_approval": bool(post.get("received_approval")),
            "approved_by": g("approved_by"),
            # datetime-local's T-form → the Dashboard's "YYYY-MM-DD HH:MM".
            "approved_time": g("approved_time").replace("T", " "),
            "confirm_attached_sheet": bool(post.get("confirm_attached_sheet")),
            "confirm_insured": bool(post.get("confirm_insured")),
        }
        if logistics:
            if not d["received_approval"]:
                return d, "Please wait for and confirm final approval from the FD Logistics team."
            if not d["approved_by"] or not d["approved_time"]:
                return d, "Please provide the final approver name and approval time."
            if not ({**merged, **d}.get("approval_info") or {}).get("image_id"):
                return d, "Please upload the final approval message image or PDF."
            if not d["confirm_attached_sheet"] or not d["confirm_insured"]:
                return d, "Please confirm that the shipping sheet is attached and the cargo is insured."
        return d, None

    if scene == 5:
        # datetime-local's T-form → the Dashboard's "YYYY-MM-DD HH:MM" (the
        # normalization is per-field: a blanket one would eat every capital T
        # in names/comments).
        d = {"shipment_time": g("shipment_time").replace("T", " "),
             "comments": g("comments"),
             "affirm_shipment": bool(post.get("affirm_shipment"))}
        if not d["shipment_time"]:
            return d, "Please provide the shipment date/time before continuing."
        if not d["affirm_shipment"]:
            return d, "Please confirm that you have shipped the cargo."
        return d, None

    if scene == 6:
        # A Bill of Lading posted here goes to FD Logistics too (Hajime
        # 2026-12-01). With step 2's (``earlier_bol``) there is nothing to
        # do: it went with step 3's email (Chao, the same day).
        d = {"confirm_email_contents": bool(post.get("confirm_email_contents"))}
        if logistics and (merged.get("bol_info") or {}).get("image_id"):
            if not d["confirm_email_contents"]:
                return d, "Please confirm that you have sent the email before continuing."
        elif logistics and not (merged.get("earlier_bol") or {}).get("image_id"):
            return d, "Please select the final Bill of Lading / Air Way Bill image/PDF file."
        return d, None

    if scene == 7:
        return {}, None

    return {}, "Unsupported scene."


def clean_receiving_scene(scene: int, post) -> tuple[dict, str | None]:
    """Validate one receiving scene (the Dashboard's rules: everything on
    scene 2 must be present before the writes fire)."""
    g = lambda k: (post.get(k) or "").strip()

    if scene == 1:
        if not post.get("confirm_list"):
            return {}, "Please confirm the component list before continuing."
        return {"confirm_list": True}, None

    if scene == 2:
        d = {"location_id": g("location_id"),
             "arrived": g("arrived").replace("T", " "),
             "comments": g("comments"),
             "affirm_update": bool(post.get("affirm_update"))}
        if not d["location_id"]:
            return d, "Please pick the arrival location."
        if not d["arrived"]:
            return d, "Please provide the arrival date/time."
        if not d["affirm_update"]:
            return d, "Please confirm that you wish to update the location now."
        return d, None

    if scene == 3:
        if not post.get("confirm_email_contents"):
            return {}, "Please confirm that you have sent the email before continuing."
        return {"confirm_email_contents": True}, None

    return {}, "Unsupported scene."


def shipping_service_type(spec_data: dict | None) -> str:
    """The Dashboard's rule: an HTS code in the box's Pre-Shipping Checklist
    spec means International, else Domestic."""
    entries = (spec_data or {}).get("Pre-Shipping Checklist")
    if isinstance(entries, list):
        for entry in entries:
            if isinstance(entry, dict) and "HTS code" in entry:
                return "International" if (entry.get("HTS code") or "") else "Domestic"
    return "Domestic"


def service_type_of(preship_state: dict | None, spec_data: dict | None) -> tuple[str, bool]:
    """(Domestic / International, whether anything says so) — Step 4 of the
    Explorer's pre-shipping run when it was filled, written to HWDB yet or
    not, else the box's Pre-Shipping Checklist spec (a Dashboard run). With
    neither, Domestic and False: the shipping page says it is a guess."""
    picked = ((preship_state or {}).get("PreShipping4a") or {}).get("shipping_service_type")
    if picked in ("Domestic", "International"):
        return picked, True
    entries = (spec_data or {}).get("Pre-Shipping Checklist")
    known = isinstance(entries, list) and any(isinstance(e, dict) and "HTS code" in e for e in entries)
    return shipping_service_type(spec_data), known


def poc_from(preship_state: dict | None, spec_data: dict | None) -> tuple[str, str]:
    """(POC name, POC email string) — from the Explorer's pre-shipping run
    when it exists, else off the box's Pre-Shipping Checklist spec (so a
    Dashboard-run pre-shipping still feeds our shipping checklist)."""
    p3 = (preship_state or {}).get("PreShipping3") or {}
    if p3.get("approver_name") or p3.get("approver_email"):
        return p3.get("approver_name", ""), p3.get("approver_email", "")
    name = email = ""
    entries = (spec_data or {}).get("Pre-Shipping Checklist")
    if isinstance(entries, list):
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            if "POC name" in entry:
                name = entry.get("POC name") or ""
            if "POC Email" in entry:
                v = entry.get("POC Email")
                email = ", ".join(v) if isinstance(v, list) else (v or "")
    return name, email


def mailto_url(to: str, subject: str, body: str) -> str:
    """A ``mailto:`` draft that opens the user's own mail client (#78) —
    the dashboard never sends email itself. ``mailto:`` can't attach
    files, so bodies carry an [Attach …] reminder where one is needed."""
    to = ",".join(a.strip() for a in to.split(",") if a.strip())
    return (f"mailto:{quote(to, safe='@,')}"
            f"?subject={quote(subject)}&body={quote(body)}")


def bol_info(state: dict) -> dict:
    """The box's Bill of Lading / Air Way Bill upload: the final one of
    step 6 when there is one, else step 2's (#239)."""
    return ((state.get("ShippingBoL") or {}).get("bol_info")
            or (state.get("Shipping2") or {}).get("bol_info") or {})


def _shipping_attach_names(checklist) -> list[str]:
    """The final-approval email's attachment names — scene 2's uploaded
    filenames: the Bill of Lading and the Proforma Invoice, each when it
    was uploaded (#239: the Bill of Lading may come after the shipment)."""
    s2 = checklist.state.get("Shipping2", {})
    names = []
    if (s2.get("bol_info") or {}).get("image_id"):
        names.append(s2["bol_info"].get("filename") or "the Bill of Lading")
    if (s2.get("proforma_info") or {}).get("image_id"):
        names.append(s2["proforma_info"].get("filename") or "the Proforma Invoice")
    return names


def shipping_email_html(checklist, poc_name: str, poc_email: str,
                        sender_name: str, sender_email: str) -> str:
    """The procedure's final-approval request email (p.17) — the Dashboard's
    own body ("I would like to request a new shipment") deviates from the
    doc, so this follows the doc instead (#80)."""
    attach = _shipping_attach_names(checklist)
    files_lead = ("Please find the two attached files;" if len(attach) == 2
                  else "Please find the attached file;")
    files_html = f"{files_lead}<ul>{''.join(f'<li>{a}</li>' for a in attach)}</ul>" if attach else ""
    from_html = f"{sender_name} &lt;{sender_email}&gt;" if sender_email else sender_name
    return (
        "<table>"
        f"<tr><td width='100'>From:</td><td>{from_html}</td></tr>"
        "<tr><td>To:</td><td>FD Logistics Team &lt;sdshipments@fnal.gov&gt;</td></tr>"
        f"<tr><td>Subject:</td><td>Request for the final approval for shipment PID = {checklist.part_id}</td></tr>"
        "<tr><td colspan='2'>&nbsp;</td></tr>"
        "<tr><td colspan='2'>"
        "Dear FD Logistics team,<br/><br/>"
        f"I, {sender_name}, would like to request your final approval for this shipment.<br/>"
        f"The DUNE PID for this shipment is {checklist.part_id}.<br/><br/>"
        f"{files_html}"
        "Should there be any issue with this shipment, email to;"
        f"<ul><li>{poc_name} &lt;{poc_email}&gt;</li></ul>"
        "Sincerely,<br/><br/>"
        f"{sender_name}<br/>{sender_email}<br/>"
        "</td></tr></table>"
    )


def shipping_mailto(checklist, poc_name: str, poc_email: str,
                    sender_name: str, sender_email: str) -> str:
    """The final-approval request as a mailto: draft — plain-text twin of
    shipping_email_html, plus the attach reminder."""
    attach = _shipping_attach_names(checklist)
    files_lead = ("Please find the two attached files;" if len(attach) == 2
                  else "Please find the attached file;")
    body = (
        "Dear FD Logistics team,\n\n"
        f"I, {sender_name}, would like to request your final approval for this shipment.\n"
        f"The DUNE PID for this shipment is {checklist.part_id}.\n\n"
        + (f"{files_lead}\n" + "".join(f"  - {a}\n" for a in attach) + "\n" if attach else "") +
        "Should there be any issue with this shipment, email to;\n"
        f"  - {poc_name} <{poc_email}>\n\n"
        "Sincerely,\n\n"
        f"{sender_name}\n{sender_email}\n"
        + (f"\n[Attach {' and '.join(attach)} before sending — "
           "this draft cannot include files automatically.]" if attach else "")
    )
    return mailto_url(
        "sdshipments@fnal.gov",
        f"Request for the final approval for shipment PID = {checklist.part_id}",
        body)


_BOL_SUBJECT = "Final Bill of Lading / Air Way Bill for shipment PID = {}"
_BOL_LINE = "Please find attached the final Bill of Lading / Air Way Bill for the shipment with DUNE PID {}."


def bol_email_html(checklist, sender_name: str, sender_email: str) -> str:
    """Step 6's short email (Hajime 2026-12-01): the final Bill of Lading /
    Air Way Bill, posted to HWDB there, goes to FD Logistics as well."""
    from_html = f"{sender_name} &lt;{sender_email}&gt;" if sender_email else sender_name
    return (
        "<table>"
        f"<tr><td width='100'>From:</td><td>{from_html}</td></tr>"
        "<tr><td>To:</td><td>FD Logistics Team &lt;sdshipments@fnal.gov&gt;</td></tr>"
        f"<tr><td>Subject:</td><td>{_BOL_SUBJECT.format(checklist.part_id)}</td></tr>"
        "<tr><td colspan='2'>&nbsp;</td></tr>"
        "<tr><td colspan='2'>"
        "Dear FD Logistics team,<br/><br/>"
        f"{_BOL_LINE.format(checklist.part_id)}<br/><br/>"
        "Sincerely,<br/><br/>"
        f"{sender_name}<br/>{sender_email}<br/>"
        "</td></tr></table>"
    )


def bol_mailto(checklist, sender_name: str, sender_email: str) -> str:
    """bol_email_html as a mailto: draft, plus the attach reminder."""
    body = (
        "Dear FD Logistics team,\n\n"
        f"{_BOL_LINE.format(checklist.part_id)}\n\n"
        "Sincerely,\n\n"
        f"{sender_name}\n{sender_email}\n\n"
        "[Attach the final Bill of Lading / Air Way Bill before sending — "
        "this draft cannot include files automatically.]"
    )
    return mailto_url("sdshipments@fnal.gov", _BOL_SUBJECT.format(checklist.part_id), body)


def build_shipping_checklist_dict(checklist, info: dict,
                                  poc_name: str, poc_email: str, logistics: bool) -> dict:
    """The ``Shipping Checklist`` spec dict, Dashboard keys verbatim — base
    keys always, artifact/approval extras for a run that corresponds with
    FD Logistics (``logistics``: the SURF route, and an International
    shipment on the others)."""
    ws = checklist.state
    s2, s4 = ws.get("Shipping2", {}), ws.get("Shipping4", {})
    d = {
        "POC name": poc_name,
        "POC Email": _emails(poc_email),
        "System Name (ID)": f"{info.get('system_name')} ({info.get('system_id')})",
        "Subsystem Name (ID)": f"{info.get('subsystem_name')} ({info.get('subsystem_id')})",
        "Component Type Name (ID)": f"{info.get('part_type_name')} ({info.get('part_type_id')})",
        "DUNE PID": checklist.part_id,
    }
    if logistics:
        d.update({
            "Image ID for BoL": bol_info(ws).get("image_id"),
            "Image ID for Proforma Invoice": (s2.get("proforma_info") or {}).get("image_id"),
            "Image ID for the final approval message": (s4.get("approval_info") or {}).get("image_id"),
            "FD Logistics team final approval (name)": s4.get("approved_by"),
            "FD Logistics team final approval (date in CST)": s4.get("approved_time"),
            "DUNE Shipping Sheet has been attached": s4.get("confirm_attached_sheet"),
            "This shipment has been adequately insured for transit": s4.get("confirm_insured"),
        })
    return d


def build_shipping_csv(checklist, info: dict, poc_name: str, poc_email: str,
                       username: str = "", logistics: bool = False) -> tuple[str, str]:
    """(filename, csv text) — the Dashboard's shipping wrap-up CSV, verbatim
    (including its one-cell SubPID rows), named per the procedure (#81):
    ``ShippingChecklist_<PID>_<username>_<timestamp>.csv``."""
    ws = checklist.state
    filename = (f"ShippingChecklist_{checklist.part_id}_{_doc_username(username)}_"
                f"{datetime.now():%Y-%m-%d-%H-%M}.csv")
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=",")
    rows = [
        ["POC name", poc_name],
        ["POC Email", poc_email],
        ["System Name (ID)", f"{info.get('system_name', '')} ({info.get('system_id', '')})"],
        ["Subsystem Name (ID)", f"{info.get('subsystem_name', '')} ({info.get('subsystem_id', '')})"],
        ["Component Type Name (ID)", f"{info.get('part_type_name', '')} ({info.get('part_type_id', '')})"],
        ["DUNE PID", checklist.part_id],
    ]
    if logistics:
        s2, s4 = ws.get("Shipping2", {}), ws.get("Shipping4", {})
        rows.extend([
            ["Image ID for BoL", bol_info(ws).get("image_id", "")],
            ["Image ID for Proforma Invoice", (s2.get("proforma_info") or {}).get("image_id", "")],
            ["Image ID for the final approval message", (s4.get("approval_info") or {}).get("image_id", "")],
            ["FD Logistics team final approval (name)", s4.get("approved_by", "")],
            ["FD Logistics team final approval (date in CT)", s4.get("approved_time", "")],
            ["DUNE Shipping Sheet has been attached", s4.get("confirm_attached_sheet", False)],
            ["This shipment has been adequately insured for transit", s4.get("confirm_insured", False)],
        ])
    rows.append(["SubPIDs:"])
    for sc in info.get("subcomponents", {}).values():
        rows.append([f"{sc.get('Component Type Name', '')} ({sc.get('Functional Position Name', '')}),{sc.get('Sub-component PID', '')}"])
    w.writerows(rows)
    return filename, buf.getvalue()


def _patch_checklist(api, part_id: str, key: str, checklist: dict) -> str | None:
    """Fold one checklist (``key`` → list of one-key entries, the iPad shape)
    into the item's latest specs block and PATCH — same envelope as
    pre-shipping. Error or None."""
    item = api.get_component(part_id).get("data") or {}
    specs_list = item.get("specifications") or [{}]
    specs = specs_list[-1] if isinstance(specs_list[-1], dict) else {}
    if not isinstance(specs.get("DATA"), dict):
        specs["DATA"] = {}
    specs["DATA"][key] = [{k: v} for k, v in checklist.items()]
    manufacturer = item.get("manufacturer")
    body = api.patch_component(part_id, {
        "part_id": part_id,
        "comments": item.get("comments"),
        "manufacturer": {"id": manufacturer["id"]} if manufacturer else None,
        "serial_number": item.get("serial_number"),
        "specifications": specs,
    })
    return None if body.get("status") == "OK" else str(body.get("data") or body)


def patch_shipping(api, checklist, info: dict, poc_name: str, poc_email: str,
                   logistics: bool) -> str | None:
    """The Shipping Checklist write — at the final-approval step of a run
    that corresponds with FD Logistics, at the ship step of one that does
    not (Hajime 2026-11-06: the Dashboard wrote it on the SURF route alone,
    so non-SURF and transshipping boxes carried none). Error or None."""
    return _patch_checklist(
        api, checklist.part_id, "Shipping Checklist",
        build_shipping_checklist_dict(checklist, info, poc_name, poc_email, logistics))


def build_receiving_checklist_dict(checklist, received_by: str) -> dict:
    """The ``Receiving Checklist`` spec dict (Hajime 2026-11-06): the final
    location, who received the box (the full name of the account that ran
    the checklist) and when — the HWDB keeps no receiving record beyond the
    location timeline, so the item page can show the arrival in one place."""
    r2 = checklist.state.get("Receiving2", {})
    loc = r2.get("location") or {}
    return {
        "Final Location": f"{loc.get('institution_name')} ({loc.get('institution_id')})",
        "Received by": received_by,
        "Received (date in CT)": r2.get("arrived"),
    }


def patch_receiving(api, checklist, received_by: str) -> str | None:
    """Scene 2's record write, before the location posts: re-running the
    step after a failed post rewrites the same entries. Error or None."""
    return _patch_checklist(api, checklist.part_id, "Receiving Checklist",
                            build_receiving_checklist_dict(checklist, received_by))


def receiving_email_html(part_id: str, poc_name: str, poc_email: str,
                         sender_name: str, sender_email: str,
                         location_name: str, arrived: str) -> str:
    """The arrival notification to the POC — the Dashboard's body, but the
    subject spelled "Receiving" like the procedure (p.23) shows it; the
    Dashboard's "Reciving" typo is not kept (#80)."""
    try:
        formatted = datetime.fromisoformat(arrived).strftime(
            "<b>%B %d, %Y</b> at <b>%I:%M %p</b> (Central Time)")
    except ValueError:
        formatted = arrived
    from_html = f"{sender_name} &lt;{sender_email}&gt;" if sender_email else sender_name
    return (
        "<table>"
        f"<tr><td width='100'>From:</td><td>{from_html}</td></tr>"
        f"<tr><td>To:</td><td>{poc_name} &lt;{poc_email}&gt;</td></tr>"
        f"<tr><td>Subject:</td><td>Final Receiving checklist for shipment {part_id}</td></tr>"
        "<tr><td colspan='2'>&nbsp;</td></tr>"
        "<tr><td colspan='2'>"
        f"Dear {poc_name},<br/><br/>"
        f"Your shipment, {part_id}, has arrived at <b>{location_name}</b> at "
        f"{formatted}.<br/><br/>"
        "Sincerely,<br/><br/>"
        f"{sender_name}<br/>{sender_email}<br/>"
        "</td></tr></table>"
    )


def receiving_mailto(part_id: str, poc_name: str, poc_email: str,
                     sender_name: str, sender_email: str,
                     location_name: str, arrived: str) -> str:
    """The arrival note to the POC as a mailto: draft — plain-text twin of
    receiving_email_html. No attachment, so no reminder line."""
    try:
        formatted = datetime.fromisoformat(arrived).strftime(
            "%B %d, %Y at %I:%M %p (Central Time)")
    except ValueError:
        formatted = arrived
    body = (
        f"Dear {poc_name},\n\n"
        f"Your shipment, {part_id}, has arrived at {location_name} at "
        f"{formatted}.\n\n"
        "Sincerely,\n\n"
        f"{sender_name}\n{sender_email}\n"
    )
    return mailto_url(poc_email,
                      f"Final Receiving checklist for shipment {part_id}", body)


def assembly_items(api, part_id: str, manifest: list[dict]) -> tuple[list[str], list[str]]:
    """Every item in the box's assembly below it, to the bottom (#264,
    Hajime 2026-12-15): the box's contents, theirs, and so on, breadth
    first — read a level at a time across the worker pool. An item already
    on the list is not read again (an item linked under one of its own
    descendants would loop), and a cable's far end (a ``peer`` row) is not
    contents. Returns the items and the items whose contents could not be
    read."""
    seen, items, unread = {part_id}, [], []
    frontier = [m["part_id"] for m in manifest if m.get("part_id") and not m.get("peer")]
    while frontier:
        frontier = [pid for pid in dict.fromkeys(frontier) if pid not in seen]
        if not frontier:
            break
        seen.update(frontier)
        items.extend(frontier)
        subs = parts.fetch_map(api, lambda c, pid: current_manifest(c.get_subcomponents(pid).get("data") or []), frontier)
        unread.extend(pid for pid in frontier if subs.get(pid) is None)
        frontier = [m["part_id"] for pid in frontier for m in (subs.get(pid) or [])
                    if m.get("part_id") and not m.get("peer")]
    return items, unread


def _in_transit_already(api, part_id: str, arrived: str) -> bool:
    """Whether ``part_id``'s latest location is In-Transit at ``arrived``
    (to the minute) — a step 5 submitted again with nothing changed (Chao
    2026-12-15: five identical rows on a test box)."""
    rows = api.get_locations(part_id).get("data") or []
    latest = max(rows, key=lambda r: r.get("arrived") or "", default=None)
    if not latest or (latest.get("location") or {}).get("id") != 0:
        return False
    return (latest.get("arrived") or "")[:16].replace("T", " ") == (arrived or "")[:16]


def _post_location(api, pid: str, payload: dict, unless_there: bool) -> str | None:
    """One item's location post: "ok", "skip", or the error."""
    try:
        if unless_there and _in_transit_already(api, pid, payload.get("arrived")):
            return "skip"
        body = api.post_location(pid, payload)
    except requests.RequestException as e:
        return f"location post for {pid} failed: {e}"
    if body.get("status") != "OK":
        return f"location post for {pid} failed: {body.get('data') or body}"
    return "ok"


def post_locations(api, pids: list[str], payload: dict, *, unless_there: bool = False) -> tuple[list[str], str | None]:
    """Post ``payload`` as a location on each of ``pids`` across the worker
    pool: the PIDs posted, and the first error or None. With
    ``unless_there`` an item already In-Transit at that time is passed
    over."""
    res = parts.fetch_map(api, lambda c, pid: _post_location(c, pid, payload, unless_there), pids)
    posted = [pid for pid in pids if res.get(pid) == "ok"]
    errs = [res.get(pid) or f"location post for {pid} failed" for pid in pids if res.get(pid) not in ("ok", "skip")]
    return posted, (errs[0] if errs else None)


def ship_box(api, part_id: str, payload: dict, items: list[str]) -> tuple[list[str], str | None]:
    """Step 5's writes: post the In-Transit location (id 0) on the box, then
    on every item in its assembly (#262, Hajime 2026-12-15 — before, the box
    alone, as the Dashboard's shipping5 screen; #264: the whole tree). An
    item already In-Transit at that time is passed over. Returns the PIDs
    posted and an error or None."""
    r = _post_location(api, part_id, payload, True)
    if r not in ("ok", "skip"):
        return [], r
    posted, err = post_locations(api, items, payload, unless_there=True)
    return ([part_id] if r == "ok" else []) + posted, err


def receive_box(api, checklist, manifest: list[dict], items: list[str] | None = None) -> str | None:
    """Scene 2's writes — the Dashboard's ``update_locations_and_detach``:
    post the arrival location on the box, then on every item in its
    assembly (``items``, the direct contents when not given; #264), then
    PATCH all occupied functional positions to ``None`` (the structural
    write that "opens the box"). The transshipping route posts the box's
    location only and keeps the contents linked. Error or None."""
    r2 = checklist.state.get("Receiving2", {})
    payload = {
        "location": {"id": (r2.get("location") or {}).get("institution_id")},
        "arrived": r2.get("arrived"),
        "comments": r2.get("comments", ""),
    }
    body = api.post_location(checklist.part_id, payload)
    if body.get("status") != "OK":
        return f"location post for {checklist.part_id} failed: {body.get('data') or body}"
    if checklist.route == "confirm_transshipping":
        return None
    if items is None:
        items = [m["part_id"] for m in manifest if m.get("part_id") and not m.get("peer")]
    _, err = post_locations(api, items, payload)
    if err:
        return err
    if manifest:
        body = api.patch_subcomponents(checklist.part_id, {
            "component": {"part_id": checklist.part_id},
            "subcomponents": {m["functional_position"]: None for m in manifest},
        })
        if body.get("status") != "OK":
            return f"detach patch failed: {body.get('data') or body}"
    return None


# ---- Box context (the Dashboard's part_info shape) -------------------------

def part_info(leaf, part_id: str, manifest) -> dict:
    """The Dashboard's ``part_info`` shape: hierarchy names/ids plus the
    current subcomponents keyed the way its CSV/patch builders expect."""
    subs = {}
    for i, m in enumerate(manifest):
        # Documents keep the full HWDB ref — a cable-end row (#72) reads
        # `<PID>.<END>:<connector>` there, while m["part_id"] is the base.
        conn = m.get("connection")
        pid = m.get("part_id") or ""
        subs[str(i)] = {
            "Sub-component PID": f"{pid}.{conn}" if pid and conn else pid,
            "Component Type Name": m.get("type_name") or "",
            "Functional Position Name": m.get("functional_position") or "",
        }
    return {
        "part_id": part_id,
        "system_name": leaf.system_name if leaf else "",
        "system_id": leaf.system_id if leaf else "",
        "subsystem_name": leaf.subsystem_name if leaf else "",
        "subsystem_id": leaf.subsystem_id if leaf else "",
        "part_type_name": leaf.name if leaf else "",
        "part_type_id": part_id.rsplit("-", 1)[0],
        "subcomponents": subs,
    }


# ---- Logistics CSV + email (scene 6) ---------------------------------------

def build_csv(checklist, info: dict, username: str = "") -> tuple[str, str]:
    """(filename, csv text) — the Dashboard's preshipping CSV, plus the
    QA/QC-info row the procedure's example shows but the Dashboard omits
    (#80). Named per the procedure's example (p.8, #81):
    ``Notification_<PID>_<username>_<timestamp>.csv``."""
    ws = checklist.state
    now = datetime.now().strftime("%Y-%m-%d-%H-%M")
    filename = f"Notification_{checklist.part_id}_{_doc_username(username)}_{now}.csv"
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=",")
    p4a, p4b = ws.get("PreShipping4a", {}), ws.get("PreShipping4b", {})
    # The shipment block on every route, destination included (Hajime
    # 2026-11-07: the Dashboard's CSV had it on SURF alone and never the
    # destination); the HTS code stays a SURF row.
    rows = [
        ["Dimension", p4a.get("dimension", "")],
        ["Weight", p4a.get("weight", "")],
        ["Freight Forwarder name", p4b.get("freight_forwarder", "")],
        ["Mode of Transportation", p4b.get("mode_of_transportation", "")],
        ["Expected Arrival Date (CT)", p4b.get("expected_arrival_time", "")],
        ["Shipment's origin", p4a.get("shipment_origin", "")],
        ["Shipment's destination", p4a.get("shipment_destination", "")],
    ]
    if checklist.is_surf:
        rows.append(["HTS code", p4a.get("hts_code", "")])
    rows.append([])
    rows.extend([
        ["System Name (ID)", f"{info.get('system_name', '')} ({info.get('system_id', '')})"],
        ["Subsystem Name (ID)", f"{info.get('subsystem_name', '')} ({info.get('subsystem_id', '')})"],
        ["Component Type Name (ID)", f"{info.get('part_type_name', '')} ({info.get('part_type_id', '')})"],
        ["DUNE PID", checklist.part_id],
        [],
        ["Sub-component PID", "Component Type Name", "Func. Pos. Name"],
    ])
    for sc in info.get("subcomponents", {}).values():
        rows.append([sc.get("Sub-component PID", ""),
                     sc.get("Component Type Name", ""),
                     sc.get("Functional Position Name", "")])
    w.writerows(rows)
    return filename, buf.getvalue()


def email_html(checklist, sender_name: str, sender_email: str, documents) -> str:
    """The Dashboard's logistics-email preview (recipient included:
    FD Logistics <sdshipments@fnal.gov>), with the procedure's inline
    sender name ("I, <user name>, …", p.8) the Dashboard omits (#81).
    ``documents``: the file names of the generated Logistics documents
    (#239) — the packing list's xlsx and the questionnaire; they are what
    the email attaches, the Notification csv no longer (Hajime 2026-12-01)."""
    ws = checklist.state
    qarep_name = ws.get("PreShipping2", {}).get("qa_rep_name", "")
    qarep_email = ws.get("PreShipping2", {}).get("qa_rep_email", "")
    poc_name = ws.get("PreShipping3", {}).get("approver_name", "")
    poc_email = ws.get("PreShipping3", {}).get("approver_email", "")
    from_html = f"{sender_name} &lt;{sender_email}&gt;" if sender_email else sender_name
    return (
        "<table>"
        f"<tr><td width='100'>From:</td><td>{from_html}</td></tr>"
        "<tr><td>To:</td><td>FD Logistics Team &lt;sdshipments@fnal.gov&gt;</td></tr>"
        "<tr><td>Subject:</td><td>Request an acknowledgement for a new shipment</td></tr>"
        "<tr><td colspan='2'>&nbsp;</td></tr>"
        "<tr><td colspan='2'>"
        "Dear FD Logistics team,<br/><br/>"
        f"I, {sender_name}, would like to request a new shipment.<br/>"
        f"This shipment has been approved by the Consortium QA Representative, {qarep_name} ({qarep_email}).<br/><br/>"
        f"Please find the attached files, {' and '.join(documents)}, that contain the required information for this shipment.<br/><br/>"
        "Should there be any issue with this shipment, email to:"
        f"<ul><li>{poc_name} &lt;{poc_email}&gt;</li></ul>"
        "Sincerely,<br/><br/>"
        f"{sender_name}<br/><br/>"
        f"Attachment: {', '.join(documents)}"
        "</td></tr></table>"
    )


def logistics_mailto(checklist, sender_name: str, sender_email: str, documents) -> str:
    """The logistics notification as a mailto: draft — plain-text twin of
    email_html, plus the attach reminder naming the downloaded files."""
    ws = checklist.state
    qarep_name = ws.get("PreShipping2", {}).get("qa_rep_name", "")
    qarep_email = ws.get("PreShipping2", {}).get("qa_rep_email", "")
    poc_name = ws.get("PreShipping3", {}).get("approver_name", "")
    poc_email = ws.get("PreShipping3", {}).get("approver_email", "")
    body = (
        "Dear FD Logistics team,\n\n"
        f"I, {sender_name}, would like to request a new shipment.\n"
        "This shipment has been approved by the Consortium QA Representative, "
        f"{qarep_name} ({qarep_email}).\n\n"
        f"Please find the attached files, {' and '.join(documents)}, that contain "
        "the required information for this shipment.\n"
        "\nShould there be any issue with this shipment, email to:\n"
        f"  - {poc_name} <{poc_email}>\n\n"
        "Sincerely,\n\n"
        f"{sender_name}\n\n"
        f"Attachment: {', '.join(documents)}\n"
        f"[Attach the downloaded {' and '.join(documents)} before sending — "
        "this draft cannot include files automatically.]"
    )
    return mailto_url("sdshipments@fnal.gov",
                      "Request an acknowledgement for a new shipment", body)


# ---- Shipping label (scene 8's "shipping sheet" PDF) ------------------------

def _wrap(text, font: str, size: float, max_w: float) -> list[str]:
    """Word-wrap ``text`` to ``max_w`` points, hard-breaking any single word
    wider than that (a long unbroken slot name) so nothing overflows."""
    out = []
    for line in simpleSplit(str(text or ""), font, size, max_w) or [""]:
        while len(line) > 1 and stringWidth(line, font, size) > max_w:
            n = len(line)
            while n > 1 and stringWidth(line[:n], font, size) > max_w:
                n -= 1
            out.append(line[:n])
            line = line[n:]
        out.append(line)
    return out


def build_label_pdf(part_id: str, info: dict, instance_label: str,
                    qr_png: bytes | None, poc_name: str = "",
                    poc_email: str = "") -> bytes:
    """The DUNE Shipping Sheet (procedure p.10): title, the item's HWDB QR
    code (left) + a Code128 barcode of the PID (right), centered instance /
    type / PID lines, the POC + System/Subsystem block, and the 3-column
    sub-component table (PID, Type Name, Func. Pos.), paginating with a
    repeated header when a box holds many items (#77)."""
    buf = io.BytesIO()
    cvs = rl_canvas.Canvas(buf, pagesize=letter)
    width, height = letter
    x_left = 0.9 * units.inch
    top = height - 0.75 * units.inch
    cvs.setFont("Helvetica-Bold", 24)
    cvs.drawCentredString(width / 2, top, "DUNE Shipping Sheet")
    top -= 0.6 * units.inch

    qr_size = 2.4 * units.inch
    if qr_png:
        try:
            img = PIL.Image.open(io.BytesIO(qr_png))
            # HWDB's PNG bakes margins + a pixel-font PID caption below the
            # code; the Dashboard's label crops both off (the PID prints
            # cleanly underneath anyway) — same crop box here.
            if img.width >= 410 and img.height >= 410:
                img = img.crop((40, 40, 410, 410))
            img = img.resize((int(qr_size), int(qr_size)), PIL.Image.NEAREST)
            cvs.drawImage(ImageReader(img), x_left, top - qr_size, qr_size, qr_size)
        except Exception as e:
            logger.warning("label: QR draw failed: %s", e)
    barcode = code128.Code128(part_id, barHeight=0.55 * units.inch, barWidth=1.1)
    barcode.drawOn(cvs, x_left + qr_size + 0.5 * units.inch,
                   top - qr_size / 2 - 0.45 * units.inch)

    # Long strings wrap within the page / their column instead of running
    # off the edge or being cut short.
    max_w = width - 2 * x_left

    def centred(lines, font, size, leading, y):
        cvs.setFont(font, size)
        for line in lines:
            for part in _wrap(line, font, size, max_w) if line else ():
                cvs.drawCentredString(width / 2, y, part)
                y -= leading
        return y

    y = centred((instance_label, info.get("part_type_name"), part_id),
                "Helvetica-Bold", 14, 14, top - qr_size - 30)

    # POC + hierarchy block (spec p.10: POC info and the corresponding
    # System and Subsystem names).
    poc = f"{poc_name} <{poc_email}>" if poc_email else poc_name
    y = centred((
        f"POC: {poc}" if poc else None,
        f"System: {info.get('system_name', '')} ({info.get('system_id', '')})",
        f"Subsystem: {info.get('subsystem_name', '')} ({info.get('subsystem_id', '')})",
    ), "Helvetica", 11, 14, y - 12)

    # Sub-component table.
    c1, c2, c3 = x_left, x_left + 2.6 * units.inch, x_left + 5.0 * units.inch

    def table_header(y):
        cvs.setFont("Helvetica-Bold", 10)
        cvs.drawString(c1, y, "Sub-component PID")
        cvs.drawString(c2, y, "Component Type Name")
        cvs.drawString(c3, y, "Func. Pos. Name")
        cvs.line(c1, y - 4, width - x_left, y - 4)
        cvs.setFont("Helvetica", 9.5)
        return y - 16

    y = table_header(y - 14)
    subs = list(info.get("subcomponents", {}).values())
    if not subs:
        cvs.drawString(c1, y, "(no sub-components linked)")
    gap = 8
    columns = (("Sub-component PID", c1, c2 - c1 - gap),
               ("Component Type Name", c2, c3 - c2 - gap),
               ("Functional Position Name", c3, width - x_left - c3))
    leading = 11.5
    for sc in subs:
        cells = [(x, _wrap(sc.get(key, ""), "Helvetica", 9.5, w))
                 for key, x, w in columns]
        n_lines = max(len(lines) for _x, lines in cells)
        if y - (n_lines - 1) * leading < 0.8 * units.inch:
            cvs.showPage()
            y = table_header(height - 0.75 * units.inch)
        for x, lines in cells:
            for i, part in enumerate(lines):
                cvs.drawString(x, y - i * leading, part)
        y -= 13 + (n_lines - 1) * leading
    cvs.showPage()
    cvs.save()
    return buf.getvalue()


# ---- The final HWDB patch (scene 8) -----------------------------------------

def _emails(v: str) -> list[str]:
    return [s.strip() for s in (v or "").split(",") if s.strip()]


def build_checklist_dict(checklist, info: dict, image_id, documents: dict | None = None) -> dict:
    """The ``Pre-Shipping Checklist`` spec dict — the Dashboard's keys
    (typos included), the same on every route (Hajime 2026-12-01: the other
    routes run the SURF route's steps), less the acknowledgement of a
    Domestic shipment off SURF. The answers the FD Logistics documents ask
    for follow under keys of our own (#239), and ``documents`` —
    {``Image ID for …`` key: image id} of the uploaded packing list and
    questionnaire."""
    ws = checklist.state
    p2, p3 = ws.get("PreShipping2", {}), ws.get("PreShipping3", {})
    p4a, p4b = ws.get("PreShipping4a", {}), ws.get("PreShipping4b", {})
    p6 = ws.get("PreShipping6", {})
    common_head = {
        "System Name (ID)": f"{info.get('system_name')} ({info.get('system_id')})",
        "Subsystem Name (ID)": f"{info.get('subsystem_name')} ({info.get('subsystem_id')})",
        "Component Type Name (ID)": f"{info.get('part_type_name')} ({info.get('part_type_id')})",
        "DUNE PID": checklist.part_id,
    }
    common_tail = {
        "Visual Inspection (YES = no damage)":
            ("YES" if p6.get("damage_status") == "no damage" else "NO") if p6.get("damage_status") else None,   # None: the route skipped the inspection step
        "Visual Inspection Damage": p6.get("damage_description"),
        "Image ID for this Shipping Sheet": image_id,
    }
    d = {
        "QA Rep name": p2.get("qa_rep_name"),
        "QA Rep Email": _emails(p2.get("qa_rep_email", "")),
        "POC name": p3.get("approver_name"),
        "POC Email": _emails(p3.get("approver_email", "")),
        **common_head,
        "HTS code": (p4a.get("hts_code")
                     if p4a.get("shipping_service_type") != "Domestic" else None),
        "Origin of this shipment": p4a.get("shipment_origin"),
        "Destination of this shipment": p4a.get("shipment_destination"),
        "Dimension of this shipment": p4a.get("dimension"),
        "Weight of this shipment": p4a.get("weight"),
        "Freight Forwarder name": p4b.get("freight_forwarder"),
        "Mode of Transportation": p4b.get("mode_of_transportation"),
        "Expected Arrival Date (CT)": p4b.get("expected_arrival_time"),
        "FD Logistics team acknoledgement (name)": p6.get("acknowledged_by"),
        "FD Logistics team acknoledgement (date in CT)": p6.get("acknowledged_time"),
        **common_tail,
        "Consortia/Organization": p4a.get("consortium"),
        "Description of items in shipment": p4a.get("description"),
        "Materials for": p4a.get("materials_for"),
        "Technical Coordinator name": p4a.get("tc_name"),
        "Technical Coordinator Email": p4a.get("tc_email"),
        "Port/Airport of this shipment": p4a.get("shipment_port"),
        "Delivery address": p4a.get("delivery_address"),
        **(documents or {}),
    }
    if not checklist.is_surf and not is_international(ws):
        # a Domestic shipment off SURF asks FD Logistics nothing: no acknowledgement to record
        del d["FD Logistics team acknoledgement (name)"], d["FD Logistics team acknoledgement (date in CT)"]
    return d


def sub_pids(info: dict) -> list[dict]:
    """The ``SubPIDs`` spec list, Dashboard shape:
    ``[{"<type name> (<position>)": <pid>}, …]``."""
    return [{f"{v.get('Component Type Name')} ({v.get('Functional Position Name')})":
             v.get("Sub-component PID")}
            for v in info.get("subcomponents", {}).values()]


def sheet_filename(username: str = "") -> str:
    """The spec's file-name convention (procedure p.10):
    ShippingSheet_<username>_<time stamp>.pdf (#77)."""
    return (f"ShippingSheet_{_doc_username(username)}_"
            f"{datetime.now():%Y%m%d_%H%M%S}.pdf")


def execute_final_patch(api, checklist, info: dict, label_pdf: bytes,
                        filename: str, documents=()) -> tuple[str | None, str | None]:
    """The last step's writes, in the Dashboard's order: upload the shipping
    sheet (comment "shipping sheet", named ``filename``), then PATCH the item
    with the checklist + SubPIDs folded into its latest specifications block.
    ``documents`` — (spec key, file name, bytes, content type, comment) each —
    are the FD Logistics documents (#239), uploaded after the sheet and
    recorded under their keys. Returns ``(image_id, error)``."""
    body = api.post_component_image(checklist.part_id, io.BytesIO(label_pdf),
                                    filename, comments="shipping sheet")
    if body.get("status") != "OK":
        return None, f"shipping sheet upload failed: {body.get('data') or body}"
    image_id = body.get("image_id")
    doc_ids = {}
    for key, name, data, content_type, comment in documents:
        body = api.post_component_image(checklist.part_id, io.BytesIO(data), name,
                                        comments=comment, content_type=content_type)
        if body.get("status") != "OK":
            return image_id, f"{name} upload failed: {body.get('data') or body}"
        doc_ids[key] = body.get("image_id")

    item = api.get_component(checklist.part_id).get("data") or {}
    specs_list = item.get("specifications") or [{}]
    specs = specs_list[-1] if isinstance(specs_list[-1], dict) else {}
    if not isinstance(specs.get("DATA"), dict):
        specs["DATA"] = {}
    specs["DATA"]["Pre-Shipping Checklist"] = [
        {k: v} for k, v in build_checklist_dict(checklist, info, image_id, doc_ids).items()]
    specs["DATA"]["SubPIDs"] = sub_pids(info)

    manufacturer = item.get("manufacturer")
    update_data = {
        "part_id": checklist.part_id,
        "comments": item.get("comments"),
        "manufacturer": {"id": manufacturer["id"]} if manufacturer else None,
        "serial_number": item.get("serial_number"),
        "specifications": specs,
    }
    body = api.patch_component(checklist.part_id, update_data)
    if body.get("status") != "OK":
        return image_id, f"checklist patch failed: {body.get('data') or body}"
    return image_id, None
