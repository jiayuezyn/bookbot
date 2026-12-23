"""SheetsStore against a fake worksheet: no network, no Google account."""

import threading

import gspread
import pytest

from bookbot.store.sheets import SheetsStore


class FakeWorksheet:
    def __init__(self, values):
        self.values, self.broken = values, False

    def get_all_values(self):
        return [list(r) for r in self.values]

    def append_row(self, row, **_):
        self.values.append(row)

    def update(self, range_name, values, **_):
        if self.broken:
            raise ConnectionError("quota")
        self.values[int(range_name[1:]) - 1] = values[0]


@pytest.fixture
def sheet():
    # A sheet made before `hold_until` existed, with columns in the owner's own order.
    ws = FakeWorksheet([["status", "id"], ["confirmed", "B-1"]])
    store = SheetsStore.__new__(SheetsStore)
    store._ttl, store._lock, store._cache, store._ws = 60, threading.RLock(), {}, {"bookings": ws}
    return store, ws


def test_reads_are_cached_but_fresh_sees_the_owners_edits(sheet):
    store, ws = sheet
    store.all("bookings")
    ws.values.append(["confirmed", "B-2"])
    assert len(store.all("bookings")) == 1
    assert len(store.all("bookings", fresh=True)) == 2


def test_update_keeps_column_order_and_skips_unknown_columns(sheet):
    store, ws = sheet
    store.update("bookings", "id", "B-1", {"status": "cancelled", "hold_until": "x"})
    assert ws.values[1] == ["cancelled", "B-1"]


def test_failed_write_does_not_look_saved(sheet):
    store, ws = sheet
    ws.broken = True
    with pytest.raises(ConnectionError):
        store.update("bookings", "id", "B-1", {"status": "cancelled"})
    assert store.all("bookings")[0]["status"] == "confirmed"


def test_replace_only_touches_matching_rows(sheet):
    store, ws = sheet
    ws.values += [["cancelled", "B-2"], ["confirmed", "B-1"]]
    ws.append_rows = lambda rows, **_: ws.values.extend(rows)
    ws.delete_rows = lambda i: ws.values.pop(i - 1)
    store.replace("bookings", "id", "B-1", [{"id": "B-1", "status": "new"}])
    assert ws.values == [["status", "id"], ["cancelled", "B-2"], ["new", "B-1"]]


def test_a_tab_the_sheet_does_not_have_yet_reads_as_empty(sheet):
    store, _ = sheet

    class OldSheet:
        def worksheet(self, name):
            raise gspread.WorksheetNotFound(name)
    store._sh = OldSheet()
    assert store.all("purchases") == []
