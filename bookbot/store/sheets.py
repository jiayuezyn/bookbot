import threading
import time
from typing import Optional

import gspread

from .base import TABLES


class SheetsStore:
    """Google Sheet as the database.

    One service account reads/writes; share the spreadsheet only with it and the
    owner/admins. Staff and customers never get the link: row-level access is
    enforced by the bot (see policy.py), because Sheets sharing is whole-file.

    Sheets quota is ~60 requests/min for one account, so reads are cached for
    `ttl` seconds and every write invalidates that tab.
    """

    def __init__(self, spreadsheet_id: str, credentials_file: str, ttl: float = 20.0):
        gc = gspread.service_account(
            filename=credentials_file, http_client=gspread.BackOffHTTPClient
        )
        self._sh = gc.open_by_key(spreadsheet_id)
        self._ttl = ttl
        self._lock = threading.RLock()
        self._ws: dict[str, gspread.Worksheet] = {}
        self._cache: dict[str, tuple[float, list[str], list[dict]]] = {}

    def _sheet(self, table: str) -> gspread.Worksheet:
        if table not in self._ws:
            self._ws[table] = self._sh.worksheet(table)
        return self._ws[table]

    def _load(self, table: str, fresh: bool = False) -> tuple[list[str], list[dict]]:
        hit = self._cache.get(table)
        if hit and not fresh and time.monotonic() - hit[0] < self._ttl:
            return hit[1], hit[2]
        try:
            values = self._sheet(table).get_all_values()
        except gspread.WorksheetNotFound:  # sheet made by an older bookbot: init-sheet adds the tab
            return list(TABLES[table]), []
        header = values[0] if values else list(TABLES[table])
        rows = [
            {c: (v[i] if i < len(v) else "") for i, c in enumerate(header)}
            for v in values[1:]
        ]
        self._cache[table] = (time.monotonic(), header, rows)
        return header, rows

    def all(self, table: str, fresh: bool = False) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._load(table, fresh)[1]]

    def insert(self, table: str, row: dict) -> dict:
        with self._lock:
            header, _ = self._load(table)
            values = ["" if row.get(c) is None else str(row.get(c)) for c in header]
            # RAW keeps "10:00" and "2026-12-11" as text instead of Sheets coercing them.
            self._sheet(table).append_row(values, value_input_option="RAW")
            self._cache.pop(table, None)
            return dict(zip(header, values))

    def update(self, table: str, key_col: str, key: str, changes: dict) -> Optional[dict]:
        with self._lock:
            header, rows = self._load(table, fresh=True)  # admin may have edited the sheet
            for i, r in enumerate(rows):
                if r.get(key_col) == key:
                    # Copy, so a failed API call never leaves unsaved values in the cache.
                    r = {**r, **{k: "" if v is None else str(v) for k, v in changes.items()}}
                    self._sheet(table).update(
                        range_name=f"A{i + 2}",
                        values=[[r.get(c, "") for c in header]],
                        value_input_option="RAW",
                    )
                    self._cache.pop(table, None)
                    return r
            return None

    def replace(self, table: str, key_col: str, key: str, rows: list[dict]) -> None:
        with self._lock:
            header, old = self._load(table, fresh=True)
            ws = self._sheet(table)
            try:
                # Add before deleting: if the second step fails there are extra rows, never missing ones.
                if rows:
                    ws.append_rows([["" if r.get(c) is None else str(r.get(c)) for c in header] for r in rows],
                                   value_input_option="RAW")
                for i in reversed([i for i, r in enumerate(old) if r.get(key_col) == key]):
                    ws.delete_rows(i + 2)
            finally:
                self._cache.pop(table, None)
