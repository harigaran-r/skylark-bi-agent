"""
Sanity-checks the normalization + tools layer directly against the local
sample spreadsheets, without needing a monday.com token. Useful to confirm
your environment is set up correctly before wiring up real board IDs, and
as a lightweight regression check when you change data_normalize.py.

Usage: python -m scripts.offline_smoke_test
"""
from __future__ import annotations

import sys
import json
import time
from pathlib import Path

import openpyxl

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.data_normalize import clean_deals, clean_work_orders  # noqa: E402
import app.tools as tools  # noqa: E402


def cell_to_str(v):
    if v is None:
        return ""
    if hasattr(v, "strftime"):
        return v.strftime("%Y-%m-%d")
    return str(v)


def load_sheet(path: str, header_row: int) -> list[dict]:
    wb = openpyxl.load_workbook(path, data_only=True)
    ws = wb.worksheets[0]
    rows = list(ws.iter_rows(min_row=header_row, values_only=True))
    headers = rows[0]
    return [
        {headers[i]: cell_to_str(r[i]) for i in range(len(headers))}
        for r in rows[1:]
    ]


def main():
    base = Path(__file__).resolve().parent.parent / "sample_data"
    deal_rows = load_sheet(str(base / "Deal_funnel_Data.xlsx"), header_row=1)
    wo_rows = load_sheet(str(base / "Work_Order_Tracker_Data.xlsx"), header_row=2)

    cleaned_deals, deals_report = clean_deals(deal_rows)
    cleaned_wo, wo_report = clean_work_orders(wo_rows)

    print("Deals data-quality report:", json.dumps(deals_report, indent=2))
    print("Work order data-quality report:", json.dumps(wo_report, indent=2))

    assert deals_report["dropped_stray_header_rows"] >= 1, \
        "Expected to detect and drop stray header rows in the deals sheet"

    tools.store._deals = cleaned_deals
    tools.store._deals_report = deals_report
    tools.store._work_orders = cleaned_wo
    tools.store._wo_report = wo_report
    tools.store._last_refresh = time.time()
    tools.store.deals_board_id = "offline-test"
    tools.store.wo_board_id = "offline-test"

    print("\npipeline_summary():")
    print(json.dumps(tools.pipeline_summary(), indent=2))

    print("\noperational_summary():")
    print(json.dumps(tools.operational_summary(), indent=2))

    print("\nAll checks passed.")


if __name__ == "__main__":
    main()
