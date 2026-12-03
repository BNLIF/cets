"""The FD Logistics documents of the shipping checklists (#239, Hajime
2026-11-30): the packing list (xlsx + csv), the International Shipment
Questionnaire and the Proforma / Commercial Invoice — each the Logistics
team's own template (``documents/shipping_templates/``) filled from what the
pre-shipping checklist holds, the two PDFs with their fields left editable.
"""

from __future__ import annotations

import csv
import io
from copy import copy
from datetime import date, datetime
from pathlib import Path

import fitz
import openpyxl

_TEMPLATES = Path(__file__).parent / "documents" / "shipping_templates"
_PACKING_TEMPLATE = _TEMPLATES / "LBNF_DUNE_Packing_List_Template.xlsx"
_QUESTIONNAIRE_TEMPLATE = _TEMPLATES / "LBNF_DUNE_International_Shipment_Questionnaire_Template_Final.pdf"
_INVOICE_TEMPLATE = _TEMPLATES / "LBNF_DUNE_Proforma_Invoice_Template.pdf"

# The SURF route's delivery address, as the invoice template has it.
SD_WAREHOUSE = ("Fermilab LBNF/DUNE\nDakota Warehouse\n1313 E. Saint Patrick St.\n"
                "Rapid City, South Dakota 57701 USA")

PACKING_KEY = "PackingList"     # the packing-list step's state key
PACKING_COLUMNS = ("pkg", "qty", "unit", "description", "pid", "country", "weight", "dimension")
_PACKING_HEAD = ["Pkg No.", "Qty", "Unit", "Description", "Part / Serial No.",
                 "Country of Origin", "Weight (kg)", "Dimensions L×W×H (cm)"]


def stamp() -> str:
    return f"{datetime.now():%Y%m%d_%H%M%S}"


def filename(stem: str, part_id: str, stamp_: str, ext: str) -> str:
    """``LBNF_DUNE_<stem>_<PID>_<timestamp>.<ext>``."""
    return f"LBNF_DUNE_{stem}_{part_id}_{stamp_}.{ext}"


def _num(v):
    """A typed cell as a number where it is one, so the sheet can add it."""
    s = str(v or "").strip()
    try:
        return int(s)
    except ValueError:
        try:
            return float(s)
        except ValueError:
            return s


# ---- The packing list --------------------------------------------------------

def packing_list(state: dict | None, info: dict, contents: list | None = None) -> dict:
    """The packing list of a pre-shipping run: the rows saved at its
    packing-list step, or — until they are — one row per linked
    sub-component (Pkg No. 1, 2, …; Qty 1; the type's name; the PID; the
    country of Step 4; weight and dimensions for the shipper to fill). A
    shipping order (#252) links nothing: its rows are its typed
    ``contents``, the one set of them. The box's own weight and dimensions
    are the TOTAL line's — the list is one package — and are Step 4's, no
    copy of them kept here (Chao 2026-12-03: a copy went stale when Step 4
    changed)."""
    state = state or {}
    saved, p4a = state.get(PACKING_KEY) or {}, state.get("PreShipping4a") or {}
    rows = saved.get("rows") if contents is None else contents
    if rows is None:
        rows = [{"pkg": str(i), "qty": "1", "unit": "",
                 "description": sc.get("Component Type Name", ""),
                 "pid": sc.get("Sub-component PID", ""),
                 "country": p4a.get("shipment_country", ""), "weight": "", "dimension": ""}
                for i, sc in enumerate(info.get("subcomponents", {}).values(), 1)]
    return {"rows": rows,
            "weight": p4a.get("weight", ""), "dimension": p4a.get("dimension", ""),
            "notes": saved.get("notes", "")}


def packing_totals(rows: list[dict]) -> tuple:
    """(Qty total, Unit total) — the Unit total is the sum of Qty × Unit
    over the rows; a cell that is no number counts as nothing."""
    qty = unit = 0
    for r in rows:
        q, u = _num(r.get("qty")), _num(r.get("unit"))
        if not isinstance(q, str):
            qty += q
            if not isinstance(u, str):
                unit += q * u
    return qty, unit


def packing_xlsx(pl: dict) -> bytes:
    """The Logistics template's own sheet with as many item rows as the
    list has, the TOTAL line right under them."""
    wb = openpyxl.load_workbook(_PACKING_TEMPLATE)
    ws = wb["Packing List"]
    first, room = 5, 15                                 # the template's item rows 5-19
    n = max(len(pl["rows"]), 1)
    if n < room:
        ws.delete_rows(first + n, room - n)
    elif n > room:
        ws.insert_rows(first + room, n - room)
        for r in range(first + room, first + n):
            for c in range(1, 9):
                ws.cell(r, c)._style = copy(ws.cell(first, c)._style)
    for i, row in enumerate(pl["rows"]):
        for c, key in enumerate(PACKING_COLUMNS, 1):
            v = row.get(key, "")
            ws.cell(first + i, c).value = (_num(v) if key in ("pkg", "qty", "unit", "weight") else v) or None
    total, last = first + n, first + n - 1
    ws.cell(total, 2).value = f"=SUM(B{first}:B{last})"
    ws.cell(total, 3).value = f"=SUMPRODUCT(B{first}:B{last},C{first}:C{last})"
    ws.cell(total, 4).value = None                      # the template's "n package(s)"
    ws.cell(total, 7).value = _num(pl["weight"]) or None
    ws.cell(total, 8).value = pl["dimension"] or None
    if pl["notes"]:
        ws.cell(total + 2, 2).value = pl["notes"]
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def packing_csv(pl: dict) -> str:
    """The same rows as text — the copy kept on the box in HWDB."""
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(_PACKING_HEAD)
    for row in pl["rows"]:
        w.writerow([row.get(k, "") for k in PACKING_COLUMNS])
    qty, unit = packing_totals(pl["rows"])
    w.writerow(["TOTAL", qty, unit, "", "", "", pl["weight"], pl["dimension"]])
    if pl["notes"]:
        w.writerow([])
        w.writerow(["Notes:", pl["notes"]])
    return buf.getvalue()


# ---- The International Shipment Questionnaire --------------------------------

def questionnaire_pdf(state: dict, is_surf: bool = True) -> bytes:
    """The template's own form fields, filled and left editable — for a
    Domestic shipment too, its Port/Airport empty (Hajime 2026-11-30). A run
    that names no Technical Coordinator gets the QA representative there.
    The ticket number is FD Logistics' to give; the Bill of Lading and the
    invoice come with the shipping checklist, so their boxes stay unticked."""
    p3, p4a = state.get("PreShipping3") or {}, state.get("PreShipping4a") or {}
    p4b = state.get("PreShipping4b") or {}
    tc = (p4a.get("tc_name"), p4a.get("tc_email"))
    if not any(tc):
        p2 = state.get("PreShipping2") or {}
        tc = (p2.get("qa_rep_name"), p2.get("qa_rep_email"))
    values = {
        "Date": date.today().isoformat(),
        "POC_Name": p3.get("approver_name"), "POC_Email": p3.get("approver_email"),
        "Technical_Coordinator_Name": tc[0], "Technical_Coordinator_Email": tc[1],
        "Consortia_Organization": p4a.get("consortium"),
        "Description_of_Items": p4a.get("description"),
        # typed for International; else the SD Warehouse, or off SURF the destination
        "Delivery_Address": (p4a.get("delivery_address")
                             or (SD_WAREHOUSE if is_surf else p4a.get("shipment_destination"))),
        "Materials_for_Vertical_Drift": p4a.get("materials_for") == "VD",
        "Materials_for_Horizontal_Drift": p4a.get("materials_for") == "HD",
        "Materials_for_Both": p4a.get("materials_for") == "Both",
        "Freight_Forwarder": p4b.get("freight_forwarder"),
        "Air_or_Sea_Freight": p4b.get("mode_of_transportation"),
        "Shipment_Origin_Country": p4a.get("shipment_country"),
        "Shipment_Origin_City": p4a.get("shipment_city"),
        "Shipment_Origin_Port_Airport": p4a.get("shipment_port"),
        "Estimated_Time_of_Arrival": p4b.get("expected_arrival_time"),
        "Attach_Packing_List_Excel": True,
    }
    doc = fitz.open(_QUESTIONNAIRE_TEMPLATE)
    for w in doc[0].widgets():
        v = values.get(w.field_name)
        if v:
            w.field_value = v
            w.update()
    return doc.tobytes()


# ---- The Proforma / Commercial Invoice ---------------------------------------

_GREY, _HEAD, _INK = (0.533,) * 3, (0.929,) * 3, (0.2,) * 3
# The template's table less its "PID (if shipping to SD)" column, the
# Description and the HTS code — a code and its name, wrapped — taking the room.
_COLS = (("Qty", "QTY", 36.5, 66), ("Description", "DESCRIPTION", 66, 296),
         ("HTS", "HTS CODE", 296, 381), ("Country", "COUNTRY\nOF ORIGIN", 381, 436),
         ("Value", "VALUE PER\nITEM", 436, 506), ("Total", "TOTAL VALUE", 506, 576.5))
# The template's first Description cell opens with these two bold lines;
# every row has them (Hajime 2026-11-30), its own text under them.
_LEAD = ("Equipment and Materials for the", "LBNF/DUNE Scientific Project.")
_LEAD_H, _ROW_H = 22, 58


def _field(page, name: str, rect, value="", multiline=False) -> None:
    w = fitz.Widget()
    w.field_type = fitz.PDF_WIDGET_TYPE_TEXT
    w.field_name, w.rect, w.field_value = name, fitz.Rect(rect), str(value or "")
    w.text_font, w.text_fontsize = "Helv", 9
    if multiline:
        w.field_flags = fitz.PDF_TX_FIELD_IS_MULTILINE
    page.add_widget(w)


def _centred(page, rect, text: str, size=7.5, color=_INK) -> None:
    lines = text.split("\n")
    y = (rect[1] + rect[3]) / 2 - len(lines) * (size + 1.2) / 2 + size
    for line in lines:
        x = (rect[0] + rect[2] - fitz.get_text_length(line, "hebo", size)) / 2
        page.insert_text((x, y), line, fontname="hebo", fontsize=size, color=color)
        y += size + 1.2


def _table_head(page, y: float) -> float:
    for _name, label, x0, x1 in _COLS:
        page.draw_rect((x0, y, x1, y + 33), color=_GREY, fill=_HEAD, width=0.5)
        _centred(page, (x0, y, x1, y + 33), label)
    return y + 33


def invoice_pdf(rows: list[dict], hts: str = "", ship_to: str = "") -> bytes:
    """The invoice template's page with its top half as it is — the black
    text is the template's, not retyped — a field where each of its blue
    [placeholders] was, and the item table drawn again: one row per
    packing-list row (Qty; the type's name and PID; the HTS code, wrapped;
    the country), the value columns, shipper and currency left to the
    shipper. Every cell is a field; a long list runs on to further pages."""
    doc = fitz.open(_INVOICE_TEMPLATE)
    page = doc[0]
    page.add_redact_annot((30, 268, 582, 540))          # the table, the declaration, the signature line
    page.apply_redactions(graphics=2)
    for r in ((439, 63, 500, 75), (40, 96, 300, 129), (40, 144, 300, 198), (355, 234, 440, 246)):
        page.add_redact_annot(r, fill=False)            # the placeholders' text; the frame stays
    page.apply_redactions(graphics=0)
    _field(page, "Date", (440, 62, 520, 75), date.today().isoformat())
    _field(page, "Shipper", (40, 96, 302, 130), multiline=True)
    _field(page, "Ship_To", (40, 145, 302, 199), ship_to, multiline=True)
    _field(page, "Currency", (357, 234, 440, 246))

    y = _table_head(page, 276.5)
    for i, row in enumerate(rows):
        if y + _ROW_H > 740:
            page = doc.new_page(width=612, height=792)
            y = _table_head(page, 50)
        for _name, _label, x0, x1 in _COLS:
            page.draw_rect((x0, y, x1, y + _ROW_H), color=_GREY, width=0.5)
        for k, line in enumerate(_LEAD):
            page.insert_text((70, y + 10.5 + 10.5 * k), line, fontname="hebo", fontsize=9)
        cells = {"Qty": row.get("qty"), "HTS": hts, "Country": row.get("country"),
                 "Description": "\n".join(v for v in (row.get("description"),
                                                      f"PID: {row['pid']}" if row.get("pid") else "") if v)}
        for name, _label, x0, x1 in _COLS:
            top = y + 2 + (_LEAD_H if name == "Description" else 0)
            _field(page, f"Row{i + 1}_{name}", (x0 + 2, top, x1 - 2, y + _ROW_H - 2),
                   cells.get(name), multiline=name in ("Description", "HTS"))
        y += _ROW_H
    if y + 150 > 770:                                   # no room left for the closing block
        page = doc.new_page(width=612, height=792)
        y = 50
    for x0, x1 in ((436, 506), (506, 576.5)):
        page.draw_rect((x0, y, x1, y + 30), color=_GREY, width=0.5)
    _centred(page, (436, y, 506, y + 30), "TOTAL", size=9, color=(0, 0, 0))
    _field(page, "Total", (508, y + 2, 574.5, y + 28))
    y += 58
    page.insert_text((36, y), "I declare that all the information contained in this invoice is true and correct.",
                     fontname="helv", fontsize=9)
    y += 48
    page.draw_line((36, y), (576.5, y), color=(0, 0, 0), width=1)
    for label, x in (("SIGNATURE", 41), ("NAME / TITLE", 257), ("DATE", 473)):
        page.insert_text((x, y + 11), label, fontname="hebo", fontsize=7.5, color=_INK)
    _field(page, "Name_Title", (257, y - 16, 465, y - 2))
    _field(page, "Signature_Date", (473, y - 16, 575, y - 2))
    return doc.tobytes(garbage=3, deflate=True)
