"""Exact saved legacy Forex identities. No broker connection or live storage."""
from copy import deepcopy

import pytest

from render import master_service as service


def test_legacy_forex_collision_batch(monkeypatch):
    cases = [
        ('F1030', 'AUDJPY', 'bybit:demo:closedpnl:BTCUSDT:93cc32ee-fb69-418f-bc39-27ee4716a7b3 | c69cc5d0-74e7-4084-9ecc-cafb273331e1'),
        ('F1031', 'AUDJPY', 'bybit:demo:closedpnl:LABUSDT:e6908708-3d53-4eeb-acd0-e376ad377ad2 | e3aa6447-e8d5-4f49-ab37-a6b178159449'),
        ('F1034', 'AUDUSD', 'bybit:demo:closedpnl:DOLOUSDT:4f254537-4829-4704-aa74-b52ec61daa44 | d29786ac-b5d3-4414-a6a8-6a5d76e60493 | ae44eb54-e38d-42c5-948d-9680e0a2c2bb'),
        ('F1035', 'AUDUSD', 'bybit:demo:closedpnl:HYPEUSDT:b08861f8-09ca-4e3d-95e4-0bee13bf7ad5 | 1e902989-f6a2-4233-938b-d8de5b917b2f'),
    ]
    saved = []
    writes = []
    monkeypatch.setattr(service, "_trading_journal_local_excel_authoritative", lambda: False)
    monkeypatch.setattr(service, "_get_trading_journal_rows", lambda: deepcopy(saved))
    monkeypatch.setattr(service, "_save_trading_journal", lambda rows, **kw: writes.append(rows))
    monkeypatch.setattr(service, "_mark_trade_context_closed_or_cancelled",
                        lambda **kw: pytest.fail("collision changed execution context"))
    for number, symbol, key in cases:
        saved.append(dict(id=key, account="PEPPERSTONE DEMO", symbol=symbol, source="master_journal",
                          trade_number=number, row_type="trade", asset_class="fx",
                          trade_folder="2018/" + number, hyperlink="2018/" + number))
    original = deepcopy(saved)
    for prior in saved:
        _, _, _, coin, order = prior["id"].split(":")
        incoming = service._normalize_bybit_closed_pnl_row(
            dict(symbol=coin, orderId=order, side="Buy", avgEntryPrice="20", avgExitPrice="21",
                 closedSize="1", closedPnl="1", createdTime=1775884246000, updatedTime=1775884266000),
            account_mode="demo", balance_after_trade=1000, resolved_trade_context={})
        assert incoming["id"] == prior["id"]
        for part in order.split(" | "):
            assert service._journal_id_for_bybit_demo_row(coin, part) != prior["id"]
        with pytest.raises(ValueError, match="Row ID conflict"):
            service._upsert_trading_journal_rows([dict(incoming, id="first"), incoming])
        assert not writes and saved == original


def test_trade_scope_replay(monkeypatch):
    base = dict(id="legacy", source="bybit", account="demo", account_label="Bybit Demo",
                symbol="BTCUSDT", asset_class="crypto", row_type="trade", raw_refs={"orderId": "o1"})
    rows = []
    monkeypatch.setattr(service, "_trading_journal_local_excel_authoritative", lambda: False)
    monkeypatch.setattr(service, "_get_trading_journal_rows", lambda: deepcopy(rows))
    monkeypatch.setattr(service, "_save_trading_journal", lambda batch, **kw: rows.__setitem__(slice(None), batch))
    with pytest.raises(ValueError, match="missing broker"):
        service._upsert_trading_journal_rows([{"id": "unscoped"}, {"id": "unscoped", "net_profit": 17}])
    for name in ("account_id", "account_fingerprint", "position_id", "position_ticket",
                 "execId", "tradeId", "transactionId", "opening_order_ids", "exec_ids"):
        first = ["one"] if name.endswith("_ids") else "one"
        other = ["two"] if name.endswith("_ids") else "two"
        with pytest.raises(ValueError, match="Row ID conflict"):
            service._upsert_trading_journal_rows(
                [dict(base, raw_refs={name: first}), dict(base, raw_refs={name: other})])
        assert not rows
    for delta in (dict(account="live"), dict(symbol="ETHUSDT"), dict(asset_class="fx"),
                  dict(raw_refs={"orderId": "o2"}), dict(source="oanda"), dict(symbol="")):
        with pytest.raises(ValueError, match="Row ID conflict"):
            service._upsert_trading_journal_rows([base, dict(base, **delta)])
        assert not rows
    service._upsert_trading_journal_rows([base])
    service._upsert_trading_journal_rows([dict(base, symbol="BTC/USDT", notes="corrected")])
    assert len(rows) == 1 and rows[0]["notes"] == "corrected"


def test_upload_identity_conflict_precedes_write(tmp_path, monkeypatch):
    from test_master_service_bybit_demo_sync import _job7d_csv_path

    path = _job7d_csv_path(tmp_path)
    parsed = service._parse_bybit_trade_history_csv_with_diagnostics(path, account_mode="demo")[0]
    assert len(parsed) == 1
    rows = [dict(id=parsed[0]["id"], account="PEPPERSTONE DEMO", symbol="AUDJPY",
                 asset_class="fx", trade_number="F1030", row_type="trade", source="master_journal")]
    before = deepcopy(rows)
    book = tmp_path / "isolated.xlsx"
    monkeypatch.setattr(service, "_master_journal_path", lambda: book)
    monkeypatch.setattr(service, "_journal_transaction_lock_path", lambda path: tmp_path / "identity.lock")
    monkeypatch.setattr(service, "_get_trading_journal_rows", lambda: deepcopy(rows))
    monkeypatch.setattr(service, "_reserve_master_journal_workbook_sync", lambda *a, **kw: None)
    monkeypatch.setattr(service, "_release_master_journal_workbook_sync", lambda: None)
    monkeypatch.setattr(service, "_recover_trading_journal_derived_refresh_state_if_needed", lambda: None)
    monkeypatch.setattr(service, "_update_trading_journal_import_status", lambda **kw: None)
    monkeypatch.setattr(service, "TRADING_JOURNAL_DERIVED_REFRESH_STATE", {})
    monkeypatch.setattr(service, "TRADING_JOURNAL_PATH", tmp_path / "isolated.json")
    monkeypatch.setattr(service, "TRADING_JOURNAL_STATE_PATH", tmp_path / "state.json")
    for name in ("_upsert_trading_journal_rows", "_persist_trading_journal_sqlite",
                 "_save_trading_journal", "_set_trading_journal_rows", "_sync_master_journal_workbook"):
        monkeypatch.setattr(service, name, lambda *a, **kw: pytest.fail("unexpected financial write"))
    result = service._import_uploaded_trading_journal_file(path.name, path.read_bytes(), account_mode="demo")
    assert not result["ok"] and result["status_code"] == 409 and not result["rows_persisted"], result
    assert "Row ID conflict" in result["message"]
    assert rows == before and not book.exists() and not service.TRADING_JOURNAL_PATH.exists()


def test_forex_replay_retains_saved_association(tmp_path, monkeypatch):
    import json

    path = tmp_path / "isolated.json"
    prior = dict(id="legacy", source="master_journal", account="PEPPERSTONE DEMO",
                 asset_class="fx", symbol="AUDJPY", trade_number="F1", trade_folder="2018/F1",
                 row_type="trade", hyperlink="2018/F1", notes="user")
    monkeypatch.setattr(service, "TRADING_JOURNAL_PATH", path)
    monkeypatch.setattr(service, "_trading_journal_local_excel_authoritative", lambda: False)
    monkeypatch.setattr(service, "_get_trading_journal_rows",
                        lambda: json.loads(path.read_bytes())["items"] if path.exists() else [prior])
    monkeypatch.setattr(service, "_TRADING_JOURNAL_CACHE", None)
    monkeypatch.setattr(service, "_TRADING_JOURNAL_CACHE_KEY", None)

    def upsert(row):
        return service._upsert_trading_journal_rows(
            [row], schedule_state_backup=False, invalidate_view_snapshot=False)

    assert upsert(dict(prior, symbol="AUD/JPY", entry_price=82.61)) == 1
    checkpoint = path.read_bytes()
    for change in (dict(account="PEPPERSTONE LIVE"), dict(symbol="AUDUSD"),
                   dict(source="bybit", account="demo", asset_class="crypto")):
        with pytest.raises(ValueError, match="Row ID conflict"):
            upsert(dict(prior, **change))
        assert path.read_bytes() == checkpoint
    assert json.loads(checkpoint)["items"][0]["trade_folder"] == "2018/F1"


def test_bybit_csv_real_replay_with_saved_annotations(tmp_path, monkeypatch):
    import json
    from test_master_service_bybit_demo_sync import _job7d_csv_path

    path = _job7d_csv_path(tmp_path)
    journal = tmp_path / "statement.json"
    monkeypatch.setattr(service, "TRADING_JOURNAL_PATH", journal)
    monkeypatch.setattr(service, "_trading_journal_local_excel_authoritative", lambda: False)
    monkeypatch.setattr(service, "_get_trading_journal_rows",
                        lambda: json.loads(journal.read_bytes())["items"] if journal.exists() else [])
    monkeypatch.setattr(service, "_TRADING_JOURNAL_CACHE", None)
    monkeypatch.setattr(service, "_TRADING_JOURNAL_CACHE_KEY", None)
    monkeypatch.setattr(service, "_mark_trade_context_closed_or_cancelled", lambda **kw: None)
    for n in range(2):
        trades, unmatched, _ = service._parse_bybit_trade_history_csv_with_diagnostics(path, account_mode="demo")
        assert len(trades) == 1 and not unmatched
        if not n:
            trades[0].update(trade_number="C1", setup="Breakout", manual_overrides={"setup": "Breakout"},
                             manual_override_fields=["setup"])
        service._upsert_trading_journal_rows(trades, schedule_state_backup=False, invalidate_view_snapshot=False)
        saved = json.loads(journal.read_bytes())["items"]
        assert len(saved) == 1 and saved[0]["id"] == trades[0]["id"]
        assert saved[0]["trade_number"] == "C1" and saved[0]["setup"] == "Breakout"


def test_later_page_conflict_keeps_contexts_untouched(monkeypatch):

    key = service._journal_id_for_bybit_demo_row("BTCUSDT", "foreign")
    saved = dict(id=key, account="PEPPERSTONE DEMO", asset_class="fx", symbol="AUDJPY", trade_number="F1030")
    monkeypatch.setattr(service, "_get_trading_journal_rows", lambda: [saved])
    monkeypatch.setattr(service, "_trading_journal_local_excel_authoritative", lambda: True)
    monkeypatch.setattr(service, "_master_journal_single_file_mode", lambda: True)
    monkeypatch.setattr(service, "_load_trade_contexts", lambda: [])
    monkeypatch.setattr(service, "load_bybit_demo_tpsl_cache", lambda: {})
    monkeypatch.setattr(service, "_lookup_bybit_demo_calc_context_for_row", lambda row: None)
    monkeypatch.setattr(service, "_record_bybit_demo_sync_status", lambda **kw: None)
    pages = []

    async def empty(**kw):
        return {"result": {"list": []}}

    async def executions(**kw):
        return []

    async def history(**kw):
        pages.append(kw.get("cursor"))
        entry = dict(symbol="BTCUSDT", orderId="foreign" if len(pages) == 2 else "valid",
                     side="Buy", createdTime=1775884246000, updatedTime=1775884266000,
                     avgEntryPrice="20", avgExitPrice="21", closedSize="1", closedPnl="1")
        return {"result": {"list": [entry], "nextPageCursor": "next" if len(pages) == 1 else ""}}

    for name in ("_fetch_bybit_order_history", "_fetch_bybit_order_realtime", "_fetch_bybit_transaction_log"):
        monkeypatch.setattr(service, name, empty)
    monkeypatch.setattr(service, "_fetch_bybit_executions_chunked", executions)
    monkeypatch.setattr(service, "_fetch_bybit_closed_pnl", history)
    for name in ("_upsert_trade_context", "_upsert_bybit_demo_calc_context", "_update_unresolved_registry",
                 "_upsert_trading_journal_rows", "_save_trading_journal"):
        monkeypatch.setattr(service, name, lambda *a, **kw: pytest.fail("mutation before scope proof"))
    with pytest.raises(ValueError, match="Row ID conflict"):
        operation = service._sync_bybit_closed_pnl_window(account_mode="demo", base_url="fixture",
                    api_key="fixture", api_secret="fixture", start_time=1775884200000, end_time=1775884300000)
        # Every transport is synchronous and stubbed. No live loop or network.
        try:
            operation.send(None)
            pytest.fail("unexpected suspension")
        finally:
            operation.close()
    assert pages == [None, "next"]
