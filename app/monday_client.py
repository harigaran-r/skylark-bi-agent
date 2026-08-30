"""
Thin GraphQL client for monday.com.

Only the operations this project needs are implemented:
 - fetching board schema (columns)
 - paginating all items on a board with their column values
 - creating boards/columns/items (used only by scripts/import_to_monday.py)

Read access is what the running agent uses at query time (per the assignment's
"Integration Requirements: Read only"). Write helpers exist solely to get the
sample CSVs into monday.com as boards during setup.
"""

from __future__ import annotations

import os
import time
import json
import logging
from typing import Any

import requests

logger = logging.getLogger("monday_client")

MONDAY_API_URL = "https://api.monday.com/v2"


class MondayAPIError(RuntimeError):
    pass


class MondayClient:
    def __init__(self, api_token: str | None = None, timeout: int = 30):
        self.api_token = api_token or os.environ.get("MONDAY_API_TOKEN")
        if not self.api_token:
            raise MondayAPIError(
                "MONDAY_API_TOKEN is not set. Add it to your environment or .env file."
            )
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update(
            {
                "Authorization": self.api_token,
                "Content-Type": "application/json",
                "API-Version": "2024-10",
            }
        )

    def _post(self, query: str, variables: dict | None = None, retries: int = 3) -> dict:
        payload = {"query": query, "variables": variables or {}}
        last_err = None
        for attempt in range(retries):
            try:
                resp = self.session.post(
                    MONDAY_API_URL, data=json.dumps(payload), timeout=self.timeout
                )
            except requests.RequestException as e:
                last_err = e
                time.sleep(1.5 * (attempt + 1))
                continue

            if resp.status_code == 429:
                # Rate limited - back off and retry
                wait = int(resp.headers.get("Retry-After", 5))
                logger.warning("monday.com rate limit hit, sleeping %ss", wait)
                time.sleep(wait)
                continue

            try:
                data = resp.json()
            except ValueError:
                last_err = MondayAPIError(f"Non-JSON response ({resp.status_code}): {resp.text[:300]}")
                time.sleep(1.5 * (attempt + 1))
                continue

            if "errors" in data:
                msg = json.dumps(data["errors"])[:800]
                # complexity / rate-limit style errors are retryable
                if "ComplexityException" in msg or "rate limit" in msg.lower():
                    logger.warning("monday.com complexity/rate error, retrying: %s", msg)
                    time.sleep(2 * (attempt + 1))
                    last_err = MondayAPIError(msg)
                    continue
                raise MondayAPIError(msg)

            return data.get("data", {})

        raise MondayAPIError(f"monday.com API call failed after {retries} attempts: {last_err}")

    # ---------------------------------------------------------------- #
    # Read operations (used by the live agent)
    # ---------------------------------------------------------------- #

    def get_board_columns(self, board_id: str) -> list[dict]:
        query = """
        query ($boardId: [ID!]) {
          boards(ids: $boardId) {
            id
            name
            columns { id title type settings_str }
          }
        }
        """
        data = self._post(query, {"boardId": [board_id]})
        boards = data.get("boards") or []
        if not boards:
            raise MondayAPIError(f"Board {board_id} not found or not accessible with this token.")
        return boards[0]["columns"]

    def get_all_items(self, board_id: str, page_size: int = 100) -> list[dict]:
        """
        Paginates through every item on a board and returns a flat list of dicts:
        [{ "id": ..., "name": ..., "col_title": "raw_text_value", ... }, ...]

        monday.com column values are returned with both `text` (human readable)
        and `value` (raw JSON) - we keep `text` for most columns since that's what
        a BI agent needs, and fall back to parsing `value` for numeric columns
        where monday sometimes leaves `text` blank.
        """
        items: list[dict] = []
        cursor = None
        query = """
        query ($boardId: ID!, $cursor: String, $limit: Int!) {
          boards(ids: [$boardId]) {
            items_page(limit: $limit, cursor: $cursor) {
              cursor
              items {
                id
                name
                column_values {
                  id
                  title
                  text
                  value
                  type
                }
              }
            }
          }
        }
        """
        while True:
            data = self._post(
                query, {"boardId": board_id, "cursor": cursor, "limit": page_size}
            )
            boards = data.get("boards") or []
            if not boards:
                raise MondayAPIError(f"Board {board_id} not found or not accessible.")
            page = boards[0]["items_page"]
            for item in page["items"]:
                row = {"__id": item["id"], "__name": item["name"]}
                for cv in item["column_values"]:
                    row[cv["title"]] = cv["text"]
                    row[f"__raw__{cv['title']}"] = cv["value"]
                items.append(row)
            cursor = page.get("cursor")
            if not cursor:
                break
        return items

    # ---------------------------------------------------------------- #
    # Write operations (setup / import script only)
    # ---------------------------------------------------------------- #

    def create_board(self, name: str, kind: str = "public") -> str:
        query = """
        mutation ($name: String!, $kind: BoardKind!) {
          create_board(board_name: $name, board_kind: $kind) { id }
        }
        """
        data = self._post(query, {"name": name, "kind": kind})
        return data["create_board"]["id"]

    def create_column(self, board_id: str, title: str, col_type: str) -> str:
        query = """
        mutation ($boardId: ID!, $title: String!, $type: ColumnType!) {
          create_column(board_id: $boardId, title: $title, column_type: $type) { id }
        }
        """
        data = self._post(query, {"boardId": board_id, "title": title, "type": col_type})
        return data["create_column"]["id"]

    def create_item(self, board_id: str, item_name: str, column_values: dict) -> str:
        query = """
        mutation ($boardId: ID!, $itemName: String!, $columnValues: JSON!) {
          create_item(board_id: $boardId, item_name: $itemName, column_values: $columnValues) { id }
        }
        """
        data = self._post(
            query,
            {
                "boardId": board_id,
                "itemName": item_name,
                "columnValues": json.dumps(column_values),
            },
        )
        return data["create_item"]["id"]
