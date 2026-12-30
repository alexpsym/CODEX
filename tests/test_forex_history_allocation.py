"""Post-publication allocation only: no historical relocation or workbook publication."""
from copy import deepcopy

import pytest

from tools import master_journal_workbook as journal


def test_history_empty_shells_are_not_a_high_water_mark(tmp_path, monkeypatch):
    root = tmp_path / "FOREX"
    year = root / "2026"
    year.mkdir(parents=True)
    for n in (1161, 1162):
        (year / f"F{n}").mkdir()
    saved = {f"saved:{n}": f"F{n}" for n in range(1, 1047)}
    state = {"past": dict(row_id="saved:1", trade_number="F1", status="ready", root=str(root),
                          forex_previous_numbers=["F1180"], history_legacy=True),
             "test": dict(trade_number="F1173", status="retired_test", forex_reconciled=True)}
    trade = dict(id="fresh", row_type="trade", account="PEPPERSTONE DEMO", symbol="AUDJPY",
                 open_time="2026-12-30T12:00:00")
    for record in state.values():
        record.update(scope=["master_journal", "pepperstone demo", "", "forex", "AUDJPY"],
                      identities=[])
    original = deepcopy(state)
    monkeypatch.setattr(journal, "_trade_folder_roots", lambda tag, explicit_root=None: [root] if tag == "F" else [])
    monkeypatch.setattr(journal, "_save_trade_allocations", lambda *_: pytest.fail("unexpected save"))
    monkeypatch.setattr(journal, "_materialize_trade_folder", lambda *_: pytest.fail("unexpected folder write"))

    def allocate(*rows, claims=state):
        journal._TRADE_FOLDER_INDEX_CACHE.clear()
        return journal._assign_trade_numbers_locked(
            list(rows), forex_root=root, dry_run=True, state=claims, workbook_numbers=(set(saved.values()), saved))

    assert allocate()["next_numbers"]["F"] == 1047
    result = allocate(dict(trade, id="test", is_test_trade=True), trade)
    assert result["skipped_test"] == 1
    assert [r["trade_number"] for r in result["assignments"]] == ["F1047"]
    assert result["next_numbers"]["F"] == 1048
    assert state == original and not (year / "F1047").exists()
    assert allocate(trade, claims={})["assignments"][0]["trade_number"] == "F1163"
    assert allocate(trade, claims=dict(state, pending=dict(trade_number="F1186", status="reserved", scope=state["past"]["scope"], identities=[])))[
        "assignments"][0]["trade_number"] == "F1187"
    (year / "F1161" / "notes.txt").write_text("owned")
    assert allocate(trade)["assignments"][0]["trade_number"] == "F1163"
