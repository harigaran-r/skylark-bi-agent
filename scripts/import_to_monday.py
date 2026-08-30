"""
One-time setup script: creates two monday.com boards (Deals, Work Orders) and
imports the rows from the source spreadsheets, exactly as-is (including the
messiness) so the running agent has real messy data to reason over.

We deliberately do NOT clean the data on the way in - cleaning happens at
query time in app/data_normalize.py. That mirrors how a real founder's
monday.com boards would look (raw, human-entered data) and is what proves out
the "data resilience" requirement of the assignment.

Usage:
    python -m scripts.import_to_monday --deals sample_data/Deal_funnel_Data.xlsx \
                                        --work-orders sample_data/Work_Order_Tracker_Data.xlsx

Requires MONDAY_API_TOKEN in the environment. Prints the two board IDs at the
end - put those in your .env as MONDAY_DEALS_BOARD_ID / MONDAY_WORK_ORDERS_BOARD_ID.

Column-type mapping is intentionally simple (text/numbers/date/status) - good
enough for BI querying. Feel free to refine column types in the monday.com UI
afterwards; it won't affect the agent, which reads column *values* by title.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import openpyxl

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.monday_client import MondayClient  # noqa: E402

# monday.com column type per source column. Anything not listed defaults to "text".
DEALS_COLUMN_TYPES = {
    "Close Date (A)": "date",
    "Tentative Close Date": "date",
    "Created Date": "date",
    "Masked Deal value": "numbers",
    "Deal Status": "text",
    "Deal Stage": "text",
}

WO_COLUMN_TYPES = {
    "Data Delivery Date": "date",
    "Date of PO/LOI": "date",
    "Probable Start Date": "date",
    "Probable End Date": "date",
    "Last invoice date": "date",
    "Collection Date": "date",
    "Amount in Rupees (Excl of GST) (Masked)": "text",   # kept as text: source has #VALUE! error strings
    "Amount in Rupees (Incl of GST) (Masked)": "text",
    "Billed Value in Rupees (Excl of GST.) (Masked)": "text",
    "Billed Value in Rupees (Incl of GST.) (Masked)": "text",
    "Collected Amount in Rupees (Incl of GST.) (Masked)": "text",
    "Amount to be billed in Rs. (Exl. of GST) (Masked)": "text",
    "Amount to be billed in Rs. (Incl. of GST) (Masked)": "text",
    "Amount Receivable (Masked)": "text",
    "Execution Status": "text",
    "Invoice Status": "text",
    "Billing Status": "text",
    "WO Status (billed)": "text",
}


def read_sheet_rows(path: str, header_row: int) -> tuple[list[str], list[list]]:
    wb = openpyxl.load_workbook(path, data_only=True)
    ws = wb.worksheets[0]
    rows = list(ws.iter_rows(min_row=header_row, values_only=True))
    headers = [str(h).strip() if h is not None else "" for h in rows[0]]
    data_rows = rows[1:]
    return headers, data_rows


def cell_to_str(v) -> str:
    if v is None:
        return ""
    # openpyxl gives python datetime objects for date cells
    if hasattr(v, "strftime"):
        return v.strftime("%Y-%m-%d")
    return str(v)


def build_column_value(col_type: str, raw: str) -> dict | str | None:
    """Return the fragment for monday.com's column_values JSON, or None to skip."""
    if raw == "":
        return None
    if col_type == "date":
        return {"date": raw} if len(raw) == 10 else None
    if col_type == "status":
        return {"label": raw}
    if col_type == "numbers":
        try:
            float(raw)
            return raw
        except ValueError:
            return None  # e.g. an error string in a numeric column - leave blank, don't crash import
    return raw  # text


def import_board(client: MondayClient, board_name: str, file_path: str,
                  header_row: int, name_column: str, column_types: dict,
                  rate_limit_sleep: float) -> str:
    print(f"\n=== Importing '{board_name}' from {file_path} ===")
    headers, rows = read_sheet_rows(file_path, header_row)
    print(f"{len(headers)} columns, {len(rows)} data rows found")

    board_id = client.create_board(board_name)
    print(f"Created board id={board_id}")

    col_ids: dict[str, str] = {}
    for h in headers:
        if not h or h == name_column:
            continue
        col_type = column_types.get(h, "text")
        try:
            col_id = client.create_column(board_id, h[:75], col_type)
        except Exception as e:  # noqa: BLE001
            print(f"  ! failed to create column '{h}' as {col_type}, retrying as text: {e}")
            col_id = client.create_column(board_id, h[:75], "text")
        col_ids[h] = col_id
        time.sleep(rate_limit_sleep)

    name_idx = headers.index(name_column) if name_column in headers else 0
    created = 0
    for row in rows:
        if all(c is None for c in row):
            continue
        item_name = cell_to_str(row[name_idx]) or "(unnamed)"
        column_values = {}
        for i, h in enumerate(headers):
            if not h or h == name_column or i >= len(row):
                continue
            raw = cell_to_str(row[i])
            col_type = column_types.get(h, "text")
            val = build_column_value(col_type, raw)
            if val is not None:
                column_values[col_ids[h]] = val
        try:
            client.create_item(board_id, item_name, column_values)
            created += 1
        except Exception as e:  # noqa: BLE001
            print(f"  ! failed to create item '{item_name}': {e}")
        time.sleep(rate_limit_sleep)
        if created % 25 == 0:
            print(f"  ...{created} items created")

    print(f"Done. {created}/{len(rows)} items created on board {board_id}.")
    return board_id


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--deals", required=True, help="Path to Deal funnel Data.xlsx")
    ap.add_argument("--work-orders", required=True, help="Path to Work_Order_Tracker Data.xlsx")
    ap.add_argument("--sleep", type=float, default=0.3, help="Seconds between API calls (rate limit safety)")
    args = ap.parse_args()

    client = MondayClient()

    deals_id = import_board(
        client, "Skylark - Deals Pipeline", args.deals,
        header_row=1, name_column="Deal Name",
        column_types=DEALS_COLUMN_TYPES, rate_limit_sleep=args.sleep,
    )
    wo_id = import_board(
        client, "Skylark - Work Orders", args.work_orders,
        header_row=2, name_column="Deal name masked",  # row 1 is blank in the source file
        column_types=WO_COLUMN_TYPES, rate_limit_sleep=args.sleep,
    )

    print("\n=== Setup complete ===")
    print(f"MONDAY_DEALS_BOARD_ID={deals_id}")
    print(f"MONDAY_WORK_ORDERS_BOARD_ID={wo_id}")
    print("Add these two lines to your .env file.")


if __name__ == "__main__":
    main()
