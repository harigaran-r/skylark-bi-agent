"""
Tools exposed to Claude via the Anthropic Messages API tool-use interface.

Design choice: rather than exposing a raw "run GraphQL query" tool (which
would let the model hallucinate schema), we expose a small number of
purpose-built, typed tools that already do filtering/aggregation server-side
in Python over the cleaned in-memory dataset. This keeps every number the
agent reports traceable to a specific function, and keeps monday.com's rate
limits from being hit on every turn (data is cached and refreshed on an
interval - see DataStore).
"""

from __future__ import annotations

import os
import time
import logging
from collections import defaultdict
from typing import Any

from .monday_client import MondayClient
from .data_normalize import clean_deals, clean_work_orders, CleanedDeal, CleanedWorkOrder

logger = logging.getLogger("tools")

REFRESH_INTERVAL_SECONDS = int(os.environ.get("DATA_REFRESH_SECONDS", "300"))


class DataStore:
    """Caches cleaned board data in memory and refreshes it periodically,
    so a chat session doesn't refetch all of monday.com on every message."""

    def __init__(self):
        self.deals_board_id = os.environ.get("MONDAY_DEALS_BOARD_ID")
        self.wo_board_id = os.environ.get("MONDAY_WORK_ORDERS_BOARD_ID")
        self._deals: list[CleanedDeal] = []
        self._deals_report: dict = {}
        self._work_orders: list[CleanedWorkOrder] = []
        self._wo_report: dict = {}
        self._last_refresh = 0.0
        self._client: MondayClient | None = None

    def _get_client(self) -> MondayClient:
        if self._client is None:
            self._client = MondayClient()
        return self._client

    def refresh(self, force: bool = False):
        now = time.time()
        if not force and (now - self._last_refresh) < REFRESH_INTERVAL_SECONDS and self._deals:
            return
        if not self.deals_board_id or not self.wo_board_id:
            raise RuntimeError(
                "MONDAY_DEALS_BOARD_ID / MONDAY_WORK_ORDERS_BOARD_ID are not configured."
            )
        client = self._get_client()
        logger.info("Refreshing data from monday.com boards...")
        raw_deals = client.get_all_items(self.deals_board_id)
        raw_wo = client.get_all_items(self.wo_board_id)
        self._deals, self._deals_report = clean_deals(raw_deals)
        self._work_orders, self._wo_report = clean_work_orders(raw_wo)
        self._last_refresh = now
        logger.info(
            "Refreshed: %d deals (%d usable), %d work orders",
            len(raw_deals), len(self._deals), len(raw_wo),
        )

    @property
    def deals(self) -> list[CleanedDeal]:
        self.refresh()
        return self._deals

    @property
    def work_orders(self) -> list[CleanedWorkOrder]:
        self.refresh()
        return self._work_orders

    @property
    def data_quality_report(self) -> dict:
        self.refresh()
        return {"deals": self._deals_report, "work_orders": self._wo_report}


store = DataStore()


# ------------------------------------------------------------------ #
# Filtering helpers
# ------------------------------------------------------------------ #

def _matches(value: str | None, filter_value: str | None) -> bool:
    if not filter_value:
        return True
    if value is None:
        return False
    return filter_value.strip().lower() in value.strip().lower()


def _in_quarter(date_str: str | None, quarter: str | None) -> bool:
    """quarter like '2026-Q1'. If quarter is None, always matches."""
    if not quarter:
        return True
    if not date_str or len(date_str) < 7:
        return False
    try:
        year, month = int(date_str[:4]), int(date_str[5:7])
    except ValueError:
        return False
    q = (month - 1) // 3 + 1
    return f"{year}-Q{q}" == quarter


# ------------------------------------------------------------------ #
# Tool implementations
# ------------------------------------------------------------------ #

def query_deals(
    sector: str | None = None,
    status: str | None = None,
    deal_stage: str | None = None,
    owner_code: str | None = None,
    tentative_close_quarter: str | None = None,
    limit: int = 50,
) -> dict:
    rows = store.deals
    filtered = [
        d for d in rows
        if _matches(d.sector, sector)
        and _matches(d.status, status)
        and _matches(d.deal_stage, deal_stage)
        and _matches(d.owner_code, owner_code)
        and _in_quarter(d.tentative_close_date, tentative_close_quarter)
    ]
    total_value = sum(d.deal_value for d in filtered if d.deal_value is not None)
    missing_value_count = sum(1 for d in filtered if d.value_is_missing)

    sample = [
        {
            "deal_name": d.deal_name,
            "client_code": d.client_code,
            "owner_code": d.owner_code,
            "status": d.status,
            "deal_stage": d.deal_stage,
            "sector": d.sector,
            "closure_probability": d.closure_probability,
            "deal_value": d.deal_value,
            "tentative_close_date": d.tentative_close_date,
        }
        for d in filtered[:limit]
    ]

    return {
        "filters_applied": {
            "sector": sector, "status": status, "deal_stage": deal_stage,
            "owner_code": owner_code, "tentative_close_quarter": tentative_close_quarter,
        },
        "matching_deal_count": len(filtered),
        "total_deal_value_known": round(total_value, 2),
        "deals_missing_value": missing_value_count,
        "note": (
            f"{missing_value_count} of {len(filtered)} matching deals have no recorded value "
            "and are excluded from total_deal_value_known."
            if missing_value_count else None
        ),
        "sample_rows": sample,
        "truncated": len(filtered) > limit,
    }


def pipeline_summary(sector: str | None = None, quarter: str | None = None) -> dict:
    """Aggregate pipeline by deal stage - the core 'how's our pipeline looking' query."""
    rows = [
        d for d in store.deals
        if _matches(d.sector, sector) and _in_quarter(d.tentative_close_date, quarter)
    ]
    by_stage = defaultdict(lambda: {"count": 0, "value": 0.0, "missing_value": 0})
    by_probability = defaultdict(lambda: {"count": 0, "value": 0.0})
    open_deals = [d for d in rows if d.status and d.status.lower() == "open"]

    for d in open_deals:
        stage = d.deal_stage or "Unknown stage"
        by_stage[stage]["count"] += 1
        if d.deal_value is not None:
            by_stage[stage]["value"] += d.deal_value
        else:
            by_stage[stage]["missing_value"] += 1

        prob = d.closure_probability or "Unrated"
        by_probability[prob]["count"] += 1
        if d.deal_value is not None:
            by_probability[prob]["value"] += d.deal_value

    won = [d for d in rows if d.status and d.status.lower() == "won"]
    dead = [d for d in rows if d.status and d.status.lower() == "dead"]

    return {
        "filters_applied": {"sector": sector, "tentative_close_quarter": quarter},
        "open_deal_count": len(open_deals),
        "open_pipeline_value_known": round(sum(d.deal_value for d in open_deals if d.deal_value is not None), 2),
        "open_deals_missing_value": sum(1 for d in open_deals if d.value_is_missing),
        "won_deal_count": len(won),
        "won_value_known": round(sum(d.deal_value for d in won if d.deal_value is not None), 2),
        "dead_deal_count": len(dead),
        "by_stage": {k: {**v, "value": round(v["value"], 2)} for k, v in by_stage.items()},
        "by_closure_probability": {k: {**v, "value": round(v["value"], 2)} for k, v in by_probability.items()},
    }


def sector_performance() -> dict:
    """Cross-board rollup: pipeline value + delivered/billed value per sector."""
    deals = store.deals
    wos = store.work_orders

    sectors = set(d.sector for d in deals if d.sector) | set(w.sector for w in wos if w.sector)
    out = {}
    for s in sorted(sectors):
        s_deals = [d for d in deals if d.sector == s]
        s_open = [d for d in s_deals if d.status and d.status.lower() == "open"]
        s_won = [d for d in s_deals if d.status and d.status.lower() == "won"]
        s_wo = [w for w in wos if w.sector == s]
        billed = sum(w.billed_incl_gst for w in s_wo if w.billed_incl_gst is not None)
        collected = sum(w.collected_incl_gst for w in s_wo if w.collected_incl_gst is not None)
        receivable = sum(w.amount_receivable for w in s_wo if w.amount_receivable is not None)

        out[s] = {
            "open_deal_count": len(s_open),
            "open_pipeline_value_known": round(sum(d.deal_value for d in s_open if d.deal_value is not None), 2),
            "won_deal_count": len(s_won),
            "won_value_known": round(sum(d.deal_value for d in s_won if d.deal_value is not None), 2),
            "work_order_count": len(s_wo),
            "billed_value_incl_gst_known": round(billed, 2),
            "collected_value_incl_gst_known": round(collected, 2),
            "amount_receivable_known": round(receivable, 2),
        }
    return {"sectors": out}


def query_work_orders(
    sector: str | None = None,
    execution_status: str | None = None,
    invoice_status: str | None = None,
    owner_code: str | None = None,
    customer_code: str | None = None,
    limit: int = 50,
) -> dict:
    rows = store.work_orders
    filtered = [
        w for w in rows
        if _matches(w.sector, sector)
        and _matches(w.execution_status, execution_status)
        and _matches(w.invoice_status, invoice_status)
        and _matches(w.owner_code, owner_code)
        and _matches(w.customer_code, customer_code)
    ]
    sample = [
        {
            "deal_name": w.deal_name,
            "customer_code": w.customer_code,
            "serial": w.serial,
            "sector": w.sector,
            "execution_status": w.execution_status,
            "invoice_status": w.invoice_status,
            "billing_status": w.billing_status,
            "invoice_amount_incl_gst": w.invoice_amount_incl_gst,
            "billed_incl_gst": w.billed_incl_gst,
            "collected_incl_gst": w.collected_incl_gst,
            "amount_receivable": w.amount_receivable,
        }
        for w in filtered[:limit]
    ]
    return {
        "filters_applied": {
            "sector": sector, "execution_status": execution_status,
            "invoice_status": invoice_status, "owner_code": owner_code,
            "customer_code": customer_code,
        },
        "matching_work_order_count": len(filtered),
        "sample_rows": sample,
        "truncated": len(filtered) > limit,
    }


def operational_summary() -> dict:
    wos = store.work_orders
    by_exec_status = defaultdict(int)
    by_invoice_status = defaultdict(int)
    for w in wos:
        by_exec_status[w.execution_status or "Unknown"] += 1
        by_invoice_status[w.invoice_status or "Unknown"] += 1

    total_receivable = sum(w.amount_receivable for w in wos if w.amount_receivable is not None)
    total_billed = sum(w.billed_incl_gst for w in wos if w.billed_incl_gst is not None)
    total_collected = sum(w.collected_incl_gst for w in wos if w.collected_incl_gst is not None)

    return {
        "total_work_orders": len(wos),
        "by_execution_status": dict(by_exec_status),
        "by_invoice_status": dict(by_invoice_status),
        "total_billed_incl_gst_known": round(total_billed, 2),
        "total_collected_incl_gst_known": round(total_collected, 2),
        "total_amount_receivable_known": round(total_receivable, 2),
        "note": "Collection status / Collection Date / Expected & Actual Billing Month columns "
                "are empty for every row in this dataset - not tracked, cannot be reported on.",
    }


def get_data_quality_report() -> dict:
    return store.data_quality_report


def leadership_update_data() -> dict:
    """
    Pulls together the numbers a leadership/board update needs in one call, so
    the model doesn't have to chain 4-5 tool calls (and risk inconsistent
    filters) every time someone asks for an exec summary. The model still
    writes the prose narrative and picks what to highlight - this tool only
    guarantees the underlying figures are consistent and complete.
    """
    pipeline = pipeline_summary()
    ops = operational_summary()
    sectors = sector_performance()
    dq = store.data_quality_report

    # Simple "at risk" heuristics a founder would actually care about:
    stuck_wo = [w for w in store.work_orders if (w.invoice_status or "").lower() == "stuck"]
    paused_wo = [w for w in store.work_orders if "pause" in (w.execution_status or "").lower()]
    stale_high_prob_deals = [
        d for d in store.deals
        if d.status and d.status.lower() == "open"
        and (d.closure_probability or "").lower() == "high"
        and d.tentative_close_date and d.tentative_close_date < "2025-01-01"
    ]

    return {
        "pipeline": pipeline,
        "operations": ops,
        "by_sector": sectors["sectors"],
        "data_quality": dq,
        "watch_outs": {
            "stuck_invoice_work_orders": len(stuck_wo),
            "paused_or_struck_work_orders": len(paused_wo),
            "high_probability_deals_with_stale_close_dates": len(stale_high_prob_deals),
        },
    }


TOOL_SPECS: list[dict] = [
    {
        "name": "query_deals",
        "description": (
            "Search/filter individual deals in the sales pipeline board. Use for "
            "specific-deal or narrow-slice questions. Returns matching count, total "
            "known value (missing values excluded and flagged), and a sample of rows."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "sector": {"type": "string", "description": "e.g. Mining, Powerline, Renewables, Railways, Aviation, Construction, Manufacturing, DSP, Tender, Others"},
                "status": {"type": "string", "description": "Open, Won, Dead, On Hold"},
                "deal_stage": {"type": "string", "description": "Partial match, e.g. 'Proposal', 'Lead Generated', 'Invoice sent'"},
                "owner_code": {"type": "string", "description": "e.g. OWNER_003"},
                "tentative_close_quarter": {"type": "string", "description": "Format YYYY-Q#, e.g. 2026-Q1"},
                "limit": {"type": "integer", "description": "Max sample rows to return, default 50"},
            },
        },
    },
    {
        "name": "pipeline_summary",
        "description": (
            "Aggregate the sales pipeline: open/won/dead deal counts and known value, "
            "broken down by deal stage and by closure probability. This is the tool for "
            "'how's the pipeline looking' style questions, optionally scoped to a sector "
            "and/or a tentative-close quarter."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "sector": {"type": "string"},
                "quarter": {"type": "string", "description": "Format YYYY-Q#, filters on Tentative Close Date"},
            },
        },
    },
    {
        "name": "sector_performance",
        "description": (
            "Cross-board rollup by sector: open/won pipeline value from the Deals board "
            "plus billed/collected/receivable value from the Work Orders board. Use this "
            "for 'how is sector X doing overall' or sector comparison questions."
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "query_work_orders",
        "description": (
            "Search/filter individual work orders (project execution + billing). Use for "
            "specific-project or narrow-slice operational questions."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "sector": {"type": "string"},
                "execution_status": {"type": "string", "description": "e.g. Completed, Not Started, Executed until current month, Partial Completed, Pause / struck"},
                "invoice_status": {"type": "string", "description": "e.g. Not billed yet, Fully Billed, Partially Billed, Stuck"},
                "owner_code": {"type": "string"},
                "customer_code": {"type": "string"},
                "limit": {"type": "integer"},
            },
        },
    },
    {
        "name": "operational_summary",
        "description": (
            "Overall work-order execution and billing health: counts by execution status "
            "and invoice status, total billed/collected/receivable across all projects."
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_data_quality_report",
        "description": (
            "Returns counts of missing/unparseable/dropped data in both boards (e.g. how "
            "many deals have no value, how many rows were malformed header rows, how many "
            "work-order amounts were Excel error strings). Call this whenever the user asks "
            "about data quality/completeness, or proactively when a caveat is warranted."
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "leadership_update_data",
        "description": (
            "Call this ONCE when the user asks for a leadership update, executive "
            "summary, board update, or 'how's the business doing overall'. Returns "
            "pipeline, operations, per-sector, data-quality, and risk/watch-out figures "
            "together so the narrative you write is internally consistent. After calling "
            "this, write the actual update yourself in the structured format described "
            "in your instructions - do not just dump this JSON."
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
]

TOOL_IMPL = {
    "query_deals": query_deals,
    "pipeline_summary": pipeline_summary,
    "sector_performance": sector_performance,
    "query_work_orders": query_work_orders,
    "operational_summary": operational_summary,
    "get_data_quality_report": get_data_quality_report,
    "leadership_update_data": leadership_update_data,
}
