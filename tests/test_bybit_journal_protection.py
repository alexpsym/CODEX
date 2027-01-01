import json
import sqlite3
from datetime import datetime

from openpyxl import load_workbook

from test_master_service_trading_journal_crud import (
    _bybit_csv_sample, _isolate_canonical_master_journal_path,
    _seed_legacy_monthly_workbook, master_service as service, temp_state_paths,
)
from tools import master_journal_workbook as writer


def _setup(monkeypatch, root):
    monkeypatch.setattr(service, "APP_PROFILE", "local")
    monkeypatch.setattr(service, "_trade_context_backup_fallback_enabled", lambda: False)
    monkeypatch.setattr(service, "_PRICE_OPERATIONS_PATH", root / "operations.json")
    monkeypatch.setattr(service.exits, "DATABASE", root / "exit.sqlite")
    monkeypatch.setattr(service, "_journal_transaction_lock_path", lambda _: root / "transaction")
    monkeypatch.setattr(writer, "_trade_allocation_state_path", lambda: root / "allocations.json")
    monkeypatch.setattr(service, "_brisbane_now", lambda: datetime(2026, 6, 6, 12))
    for mod in (writer, service):
        monkeypatch.setattr(mod, "assign_trade_numbers_and_create_folders", lambda *a, **kw: {})
    monkeypatch.setattr(writer, "REPORT_START_YEAR", 2026)
    monkeypatch.setattr(writer, "REPORT_MIN_END_YEAR", 2026)
    monkeypatch.setattr(service, "_arm_trading_journal_derived_refresh_timer_locked", lambda *a, **k: None)
    monkeypatch.setattr(service, "TRADING_JOURNAL_SOURCE", "master_journal")
    monkeypatch.setattr(service.tempfile, "tempdir", str(root))

    def denied(*args, **kwargs):
        raise AssertionError("No external transport")

    import requests
    monkeypatch.setattr(requests.sessions.Session, "request", denied)


def _statement():
    lines = [_bybit_csv_sample().splitlines()[0]]
    for i, oid in enumerate(["old", "second", "unrelated"]):
        for j, (order, side, price) in enumerate([(oid, "Buy", 100), ("close" + oid, "Sell", 109)]):
            kind = "Limit" if i == 1 else "Market"
            lines.append(f"BTCUSDT,{order},{side},{kind},1,{price},{price},Trade,0,0,e{i}{j},17/05/2026 22:{10*i+j:02d},1000")
    return ("\n".join(lines) + "\n").encode()


def test_statement_publication_and_resync(temp_state_paths, monkeypatch):
    from test_master_journal_workbook import sample_snapshot

    root = temp_state_paths
    _setup(monkeypatch, root)
    path = root / "Trading Journal.xlsx"
    scope = dict(account="demo", instrument="BTCUSDT", side="Buy", broker="bybit", category="linear")
    ctx = dict(scope, order_id="second", order_type="Limit", stop_loss=93, take_profit=116,
               open_time="2026-05-17T22:10:00", status="CLOSED")
    service.TRADE_CONTEXTS_PATH.parent.mkdir(exist_ok=True)
    service.TRADE_CONTEXTS_PATH.write_text(json.dumps(dict(items=[ctx])))
    edit = dict(status="confirmed", confirmed_ns=42, row=dict(scope, type="Order", _price_broker=dict(orderId="second")),
                field="take_profit", price="113", expected={"take_profit": "113"})
    service._PRICE_OPERATIONS_PATH.write_text(json.dumps({"ok": edit, "unknown": dict(edit, status="unknown", price=117)}))
    record = dict(scope={"mode": "demo"}, instrument="BTCUSDT", side="Buy", entry="first",
                  oid="old", target_id="closeold", stop="95", target="112", handover_at=10, closed=True)
    with sqlite3.connect(service.exits.DATABASE) as db:
        db.execute("CREATE TABLE exits (record TEXT, leg TEXT)")
        db.execute("INSERT INTO exits VALUES (?,NULL)", (json.dumps(record),))
        db.execute("INSERT INTO exits VALUES (?, 'active')", (json.dumps(dict(
            record, oid="next", target_id="future", target="130", closed=False)),))
    db.close()
    snapshot = sample_snapshot()
    snapshot["items"].append(dict(snapshot["items"][0], id="ordinary-third", open_time="2026-03-01T00:00:00Z",
                                  close_time="2026-03-01T00:00:00Z"))
    writer._counter_build(snapshot, path, publish_recommendation_assets=False)
    book = load_workbook(path)
    book.create_sheet("Authored")["A1"] = "Personal notes"
    book.save(path)
    book.close()
    _seed_legacy_monthly_workbook(writer, path)
    service._set_trading_journal_rows(snapshot["items"])
    csv = root / "sample.csv"
    csv.write_bytes(_statement())
    parsed = service._parse_bybit_trade_history_csv(csv)
    ids = {r["raw_refs"]["opening_order_ids"][0]: r["id"] for r in parsed}
    assert len(ids) == 3

    def verify(manual):
        book = load_workbook(path, read_only=True)
        assert book["Authored"]["A1"].value == "Personal notes"
        book.close()
        saved = writer.read_master_journal_source(path)["items"]
        for key, prices in [("old", (95, 112)), ("second", (93, 115 if manual else 113)), ("unrelated", (None, None))]:
            row, = [r for r in saved if r["id"] == ids[key]]
            assert (row["stop_loss"], row["take_profit"]) == prices, row
            assert row["exit_price"] == 109
        return {r["id"] for r in saved}

    for manual in (False, True):
        result = service._import_uploaded_trading_journal_file("bybit_demo.csv", csv.read_bytes(), account_mode="demo")
        assert result["ok"], result
        expected = verify(manual)
        if not manual:
            book = load_workbook(path)
            sheet = book["Trade Log"]
            headers = writer._trade_log_header_map(sheet)
            row, = [i for i in range(4, sheet.max_row+1) if sheet.cell(i, headers["Row ID"]).value == ids["second"]]
            sheet.cell(row, headers["Target Price"]).value = 115
            book.save(path)
            book.close()
        print("import verified", len(expected), flush=True)
    result = service._run_trading_journal_resync(force_full=True)
    assert result["ok"], result
    assert verify(True) == expected


def test_exact_live_and_demo_protection(temp_state_paths, monkeypatch):
    from shared.bybit_journal_protection import resolve

    _setup(monkeypatch, temp_state_paths)
    scope = dict(account="live", instrument="BTCUSDT", side="Buy", category="linear", broker="bybit")
    context = dict(scope, order_id="second", stop_loss=92, take_profit=112)
    service.TRADE_CONTEXTS_PATH.parent.mkdir(exist_ok=True)
    service.TRADE_CONTEXTS_PATH.write_text(json.dumps(dict(items=[context, dict(context, account="demo", stop_loss=91)])))
    proof = dict(order_ids=["second"], order_ids_complete=True)
    item = dict(scope, type="Position", id="0", raw_refs=proof)
    edit = dict(status="confirmed", row=item, field="stop_loss", price=97, confirmed_ns=5)
    ops = [edit, dict(edit, confirmed_ns=4, price=96), dict(edit, confirmed_ns=6, status="rejected", price=98),
           dict(edit, confirmed_ns=7, price=99, row=dict(item, raw_refs=dict(proof, order_ids_complete=False)))]
    service._PRICE_OPERATIONS_PATH.write_text(json.dumps(dict(enumerate(ops))))
    path = temp_state_paths / "live.csv"
    path.write_bytes(_statement())
    parsed = service._parse_bybit_trade_history_csv(path, "live")
    trade, = [r for r in parsed if r["raw_refs"]["opening_order_ids"] == ["second"]]
    assert (trade["stop_loss"], trade["take_profit"]) == (97, 112)
    assert all(not r.get("stop_loss") for r in parsed if r != trade)
    for ids in ([], ["second", "third"]):
        mixed = dict(trade, stop_loss=None, take_profit=None, raw_refs=dict(opening_order_ids=ids))
        service._attach_bybit_journal_protection([mixed], "live")
        assert mixed["stop_loss"] is mixed["take_profit"] is None

    owner = dict(scope={"mode": "demo"}, instrument="BTCUSDT", side="Buy", entry="entry",
                 oid="old", target_id="limit", stop_id="stop", stop=95, target=112, handover_at=1, closed=True)
    for order in ("stop", "limit", "new"):
        closed = dict(source="bybit", side="Buy", symbol="BTCUSDT", exit_price=109, raw_refs=dict(orderId=order))
        resolve(closed, "demo", history=[owner], contexts=[], cache={}, amendments=[], bounce=None)
        assert closed.get("take_profit") == (None if order == "new" else 112)
        assert closed.get("stop_loss") == (None if order == "new" else 95)

    levels = service._resolve_bybit_tpsl(
        entry={"symbol": "BTCUSDT", "side": "Buy"}, order_candidates=[], order_match={}, linked_orders=[],
        orders_by_link_id={}, orders_by_parent_link_id={}, cache_entry=None,
        fallback_candidates=[dict(symbol="BTCUSDT", side="Sell", stopOrderType="TakeProfit", triggerPrice=112)])
    assert levels[:2] == (None, None)


def test_closed_history_exit_direction_and_confirmed_amendment(temp_state_paths, monkeypatch):
    from unittest.mock import AsyncMock

    root = temp_state_paths
    _setup(monkeypatch, root)
    monkeypatch.setattr(service, "_trading_journal_local_excel_authoritative", lambda: True)
    monkeypatch.setattr(service, "_master_journal_single_file_mode", lambda: True)
    stamp = 1798542763000
    common = dict(symbol="BTCUSDT", avgEntryPrice="100", avgExitPrice="109", closedSize="1",
                  closedPnl="9", createdTime=str(stamp), updatedTime=str(stamp + 60000))
    closing = dict(common, orderId="exit1", side="Sell")
    legacy = dict(common, orderId="entry2", side="Buy", orderLinkId="linked")
    for name, rows in [
        ("order_history", [dict(closing, reduceOnly=True), legacy]),
        ("order_realtime", []), ("transaction_log", []), ("closed_pnl", [closing, legacy]),
    ]:
        monkeypatch.setattr(service, "_fetch_bybit_" + name, AsyncMock(return_value={"result": {"list": rows}}))
    monkeypatch.setattr(service, "_fetch_bybit_executions_chunked", AsyncMock(return_value=[]))
    owner = dict(scope={"mode": "live"}, instrument="BTCUSDT", side="Buy", oid="entry1", entry="first",
                 target_id="exit1", stop_id="stop", stop=92, target=112, handover_at=1, closed=True)
    ctx = dict(broker="bybit", category="linear", account="live", instrument="BTCUSDT", side="Buy",
               order_id="entry2", order_link_id="linked", stop_loss="91", take_profit="110")
    service.TRADE_CONTEXTS_PATH.parent.mkdir(exist_ok=True)
    service.TRADE_CONTEXTS_PATH.write_text(json.dumps(dict(items=[ctx])))
    amendment = dict(status="confirmed", confirmed_ns=10, row=dict(ctx, type="Order", _price_broker=dict(orderId="entry2")),
                     field="take_profit", price="117")
    monkeypatch.setattr(service, "_bybit_journal_evidence", lambda _: dict(
        contexts=[ctx], history=[owner], cache={}, amendments=[amendment]))
    persisted = []
    monkeypatch.setattr(service, "_upsert_trade_context", lambda payload: persisted.append(payload))
    # All five network coroutines are immediate mocks. There is no async I/O or lock.
    sync = service._sync_bybit_closed_pnl_window(account_mode="live", base_url="offline", api_key="", api_secret="",
                                                 start_time=stamp-1, end_time=stamp+61000,
                                                 allow_broker_rows_in_single_file=True)
    try:
        sync.send(None)
    except StopIteration as done:
        result = done.value
    else:
        raise AssertionError("Unexpected async work")
    first, second = result["captured_rows"]
    assert (first["side"], first["stop_loss"], first["take_profit"]) == ("Buy", 92, 112)
    assert first["raw_refs"]["side_source"] == "independent_exit"
    assert (second["stop_loss"], second["take_profit"]) == (91, 117)
    assert persisted[-1]["take_profit"] == 117
