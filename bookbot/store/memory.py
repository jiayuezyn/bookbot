import threading
from typing import Optional

from .base import TABLES


class MemoryStore:
    """In-process store for tests and the offline demo."""

    def __init__(self, seed: Optional[dict[str, list[dict]]] = None):
        self._rows: dict[str, list[dict]] = {t: [] for t in TABLES}
        self._lock = threading.RLock()
        for table, rows in (seed or {}).items():
            for row in rows:
                self.insert(table, row)

    def _norm(self, table: str, row: dict) -> dict:
        return {c: "" if row.get(c) is None else str(row.get(c)) for c in TABLES[table]}

    def all(self, table: str, fresh: bool = False) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._rows[table]]

    def insert(self, table: str, row: dict) -> dict:
        with self._lock:
            norm = self._norm(table, row)
            self._rows[table].append(norm)
            return dict(norm)

    def update(self, table: str, key_col: str, key: str, changes: dict) -> Optional[dict]:
        with self._lock:
            for r in self._rows[table]:
                if r[key_col] == key:
                    r.update({k: "" if v is None else str(v) for k, v in changes.items()})
                    return dict(r)
            return None

    def replace(self, table: str, key_col: str, key: str, rows: list[dict]) -> None:
        with self._lock:
            kept = [r for r in self._rows[table] if r[key_col] != key]
            self._rows[table] = kept + [self._norm(table, r) for r in rows]
