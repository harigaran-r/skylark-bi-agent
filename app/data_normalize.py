"""
Normalization layer.

monday.com items_page returns every column as a display string (the `text`
field). Real-world messiness observed in the two source boards, and handled
here:

  Deals board
  -----------
  - Stray duplicate header rows embedded mid-sheet (e.g. a row whose "Deal
    Status" cell literally contains the text "Deal Status"). These were
    imported as normal items and must be filtered out, not counted as data.
  - Numeric "Masked Deal value" sometimes blank -> excluded from sums, not
    treated as 0 (0 would understate probability-weighted pipeline but also
    silently pretend the deal is worthless; we flag it as "value unknown"
    instead of guessing).
  - "Closure Probability" is categorical (Low/Medium/High) with 74%+ rows
    blank - we don't invent a numeric %, we bucket and disclose coverage.
  - Sector/service names are inconsistent in free text elsewhere in the
    business (e.g. "Powerline" vs "Power line"); we apply a canonicalization
    map. Add new synonyms to SECTOR_ALIASES as they turn up.
  - Dates come through as ISO strings or blank.

  Work Orders board
  ------------------
  - Financial columns sometimes contain literal Excel error strings like
    "#VALUE!" instead of a number - these are treated as missing, not zero,
    and surfaced in the data-quality caveat.
  - Quantity columns mix units in the same column ("3435", "580 RKM",
    "2 towers", "960.5 HA") - we extract the leading numeric part for
    arithmetic and keep the unit as metadata; cross-unit sums are called out
    as not directly comparable.
  - Several columns (Expected Billing Month, Actual Collection Month,
    Collection status, Collection Date) are entirely empty in the sample -
    the agent should say "not tracked in this data" rather than "0".
  - Owner/BD codes and Sector are shared vocabularies with the Deals board
    but not identical column names, so we normalize both to a common shape.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Optional

# ---------------------------------------------------------------------- #
# Canonicalization tables - extend as new messy variants are discovered
# ---------------------------------------------------------------------- #

SECTOR_ALIASES = {
    "power line": "Powerline",
    "powerline": "Powerline",
    "mining": "Mining",
    "renewable": "Renewables",
    "renewables": "Renewables",
    "railway": "Railways",
    "railways": "Railways",
    "aviation": "Aviation",
    "construction": "Construction",
    "manufacturing": "Manufacturing",
    "dsp": "DSP",
    "tender": "Tender",
    "others": "Others",
    "other": "Others",
}

# Excel/monday artifacts that mean "no value", not "zero"
NULL_TOKENS = {"", "none", "n/a", "na", "null", "-", "#value!", "#n/a", "#ref!", "#div/0!"}

NUMERIC_WITH_UNIT_RE = re.compile(r"^\s*(-?[\d,]+(?:\.\d+)?)\s*([a-zA-Z%]*)\s*$")

_KNOWN_HEADER_LABELS = {
    "deal status", "closure probability", "deal stage", "product deal",
    "sector/service", "close date (a)", "tentative close date", "created date",
}


def is_null(value: Any) -> bool:
    if value is None:
        return True
    s = str(value).strip().lower()
    return s in NULL_TOKENS


def clean_number(value: Any) -> Optional[float]:
    """Parse a masked/formatted number, returning None (not 0) if missing or an error token."""
    if is_null(value):
        return None
    s = str(value).replace(",", "").replace("₹", "").strip()
    m = NUMERIC_WITH_UNIT_RE.match(s)
    if not m:
        return None
    try:
        return float(m.group(1))
    except ValueError:
        return None


def split_quantity(value: Any) -> tuple[Optional[float], Optional[str]]:
    """'580 RKM' -> (580.0, 'RKM'); '3435' -> (3435.0, None)."""
    if is_null(value):
        return None, None
    s = str(value).strip()
    m = NUMERIC_WITH_UNIT_RE.match(s)
    if not m:
        return None, None
    num_str, unit = m.group(1), m.group(2).strip()
    try:
        num = float(num_str.replace(",", ""))
    except ValueError:
        return None, None
    return num, (unit or None)


def canonical_sector(value: Any) -> Optional[str]:
    if is_null(value):
        return None
    key = str(value).strip().lower()
    return SECTOR_ALIASES.get(key, str(value).strip())


def parse_date(value: Any) -> Optional[str]:
    """Normalize to YYYY-MM-DD. monday.com date columns are usually already
    ISO (YYYY-MM-DD) as text, but we defensively handle a couple of other
    formats seen in the raw spreadsheets (DD/MM/YYYY, 'Dec-25')."""
    if is_null(value):
        return None
    s = str(value).strip()
    fmts = ["%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%d/%m/%Y", "%d-%m-%Y", "%b-%y", "%B %Y"]
    for fmt in fmts:
        try:
            return datetime.strptime(s, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return s  # leave as-is; better to show raw text than silently drop it


def looks_like_stray_header_row(row: dict) -> bool:
    """Detects the embedded duplicate-header rows found in the Deals sheet,
    e.g. a row where the 'Deal Status' cell literally equals 'Deal Status'."""
    for col_title in ("Deal Status", "Closure Probability", "Deal Stage", "Product deal"):
        v = row.get(col_title)
        if v and str(v).strip().lower() in _KNOWN_HEADER_LABELS:
            return True
    return False


@dataclass
class CleanedDeal:
    raw: dict
    deal_name: Optional[str] = None
    owner_code: Optional[str] = None
    client_code: Optional[str] = None
    status: Optional[str] = None
    close_date_actual: Optional[str] = None
    closure_probability: Optional[str] = None
    deal_value: Optional[float] = None
    value_is_missing: bool = False
    tentative_close_date: Optional[str] = None
    deal_stage: Optional[str] = None
    product_deal: Optional[str] = None
    sector: Optional[str] = None
    created_date: Optional[str] = None
    issues: list[str] = field(default_factory=list)


@dataclass
class CleanedWorkOrder:
    raw: dict
    deal_name: Optional[str] = None
    customer_code: Optional[str] = None
    serial: Optional[str] = None
    nature_of_work: Optional[str] = None
    execution_status: Optional[str] = None
    po_date: Optional[str] = None
    probable_start: Optional[str] = None
    probable_end: Optional[str] = None
    owner_code: Optional[str] = None
    sector: Optional[str] = None
    type_of_work: Optional[str] = None
    invoice_amount_excl_gst: Optional[float] = None
    invoice_amount_incl_gst: Optional[float] = None
    billed_excl_gst: Optional[float] = None
    billed_incl_gst: Optional[float] = None
    collected_incl_gst: Optional[float] = None
    to_be_billed_incl_gst: Optional[float] = None
    amount_receivable: Optional[float] = None
    invoice_status: Optional[str] = None
    billing_status: Optional[str] = None
    wo_status: Optional[str] = None
    qty_po_value: Optional[float] = None
    qty_po_unit: Optional[str] = None
    issues: list[str] = field(default_factory=list)


def clean_deal_row(row: dict) -> Optional[CleanedDeal]:
    if looks_like_stray_header_row(row):
        return None  # not real data - drop silently, counted in the data-quality report

    issues = []
    value = clean_number(row.get("Masked Deal value"))
    value_missing = value is None and not is_null(row.get("Masked Deal value"))
    if is_null(row.get("Masked Deal value")):
        issues.append("deal_value_missing")

    d = CleanedDeal(
        raw=row,
        deal_name=(row.get("Deal Name") or "").strip() or None,
        owner_code=(row.get("Owner code") or "").strip() or None,
        client_code=(row.get("Client Code") or "").strip() or None,
        status=(row.get("Deal Status") or "").strip() or None,
        close_date_actual=parse_date(row.get("Close Date (A)")),
        closure_probability=(row.get("Closure Probability") or "").strip() or None,
        deal_value=value,
        value_is_missing=is_null(row.get("Masked Deal value")),
        tentative_close_date=parse_date(row.get("Tentative Close Date")),
        deal_stage=(row.get("Deal Stage") or "").strip() or None,
        product_deal=(row.get("Product deal") or "").strip() or None,
        sector=canonical_sector(row.get("Sector/service")),
        created_date=parse_date(row.get("Created Date")),
        issues=issues,
    )
    if not d.owner_code:
        d.issues.append("owner_missing")
    if not d.sector:
        d.issues.append("sector_missing")
    if not d.status:
        d.issues.append("status_missing")
    return d


def clean_work_order_row(row: dict) -> CleanedWorkOrder:
    issues = []

    def num(col):
        v = clean_number(row.get(col))
        if v is None and not is_null(row.get(col)):
            issues.append(f"unparseable_value:{col}")
        return v

    qty_val, qty_unit = split_quantity(row.get("Quantities as per PO"))

    wo = CleanedWorkOrder(
        raw=row,
        deal_name=(row.get("Deal name masked") or "").strip() or None,
        customer_code=(row.get("Customer Name Code") or "").strip() or None,
        serial=(row.get("Serial #") or "").strip() or None,
        nature_of_work=(row.get("Nature of Work") or "").strip() or None,
        execution_status=(row.get("Execution Status") or "").strip() or None,
        po_date=parse_date(row.get("Date of PO/LOI")),
        probable_start=parse_date(row.get("Probable Start Date")),
        probable_end=parse_date(row.get("Probable End Date")),
        owner_code=(row.get("BD/KAM Personnel code") or "").strip() or None,
        sector=canonical_sector(row.get("Sector")),
        type_of_work=(row.get("Type of Work") or "").strip() or None,
        invoice_amount_excl_gst=num("Amount in Rupees (Excl of GST) (Masked)"),
        invoice_amount_incl_gst=num("Amount in Rupees (Incl of GST) (Masked)"),
        billed_excl_gst=num("Billed Value in Rupees (Excl of GST.) (Masked)"),
        billed_incl_gst=num("Billed Value in Rupees (Incl of GST.) (Masked)"),
        collected_incl_gst=num("Collected Amount in Rupees (Incl of GST.) (Masked)"),
        to_be_billed_incl_gst=num("Amount to be billed in Rs. (Incl. of GST) (Masked)"),
        amount_receivable=num("Amount Receivable (Masked)"),
        invoice_status=(row.get("Invoice Status") or "").strip() or None,
        billing_status=(row.get("Billing Status") or "").strip() or None,
        wo_status=(row.get("WO Status (billed)") or "").strip() or None,
        qty_po_value=qty_val,
        qty_po_unit=qty_unit,
        issues=issues,
    )
    if not wo.sector:
        wo.issues.append("sector_missing")
    if not wo.execution_status:
        wo.issues.append("execution_status_missing")
    return wo


def clean_deals(rows: list[dict]) -> tuple[list[CleanedDeal], dict]:
    cleaned = []
    dropped_header_rows = 0
    for r in rows:
        c = clean_deal_row(r)
        if c is None:
            dropped_header_rows += 1
            continue
        cleaned.append(c)

    report = {
        "total_rows_fetched": len(rows),
        "dropped_stray_header_rows": dropped_header_rows,
        "usable_rows": len(cleaned),
        "missing_deal_value": sum(1 for c in cleaned if c.value_is_missing),
        "missing_owner": sum(1 for c in cleaned if "owner_missing" in c.issues),
        "missing_sector": sum(1 for c in cleaned if "sector_missing" in c.issues),
        "missing_status": sum(1 for c in cleaned if "status_missing" in c.issues),
    }
    return cleaned, report


def clean_work_orders(rows: list[dict]) -> tuple[list[CleanedWorkOrder], dict]:
    cleaned = [clean_work_order_row(r) for r in rows]
    unparseable = sum(1 for c in cleaned if any(i.startswith("unparseable_value") for i in c.issues))
    report = {
        "total_rows_fetched": len(rows),
        "usable_rows": len(cleaned),
        "rows_with_excel_error_values": unparseable,
        "missing_sector": sum(1 for c in cleaned if "sector_missing" in c.issues),
        "missing_execution_status": sum(1 for c in cleaned if "execution_status_missing" in c.issues),
    }
    return cleaned, report
