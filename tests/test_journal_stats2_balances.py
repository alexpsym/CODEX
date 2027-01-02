"""Exercise journal operations with the existing isolated trade statement."""
import json

from openpyxl import load_workbook

from test_bybit_journal_protection import (
    _isolate_canonical_master_journal_path, _seed_legacy_monthly_workbook, _setup,
    _statement, service, temp_state_paths, writer,
)
from test_master_journal_workbook import sample_snapshot


def _accounts(monkeypatch):
    calls = []
    amounts = {"demo": "47.125", "live": "29.75", "OANDA DEMO": "501.22", "OANDA LIVE": "0"}

    def credentials(mode):
        return (mode, mode, "fixture", "https://api-demo.bybit.com" if mode == "demo"
                else "https://api.bybit.com", "fixture")

    async def wallet(**kw):
        mode = kw["api_key"]
        calls.append(mode)
        assert kw["path"] == "/v5/account/wallet-balance"
        assert kw["params"] == {"accountType": "UNIFIED", "coin": "USDT"}
        if amounts[mode] is None:
            raise TimeoutError
        coin = dict(coin="USDT", walletBalance=amounts[mode], equity="103", availableToTrade="11")
        row = dict(accountType="UNIFIED", coin=[coin], totalWalletBalance="999", totalEquity="990")
        return {"result": {"list": [row]}}

    def config(mode):
        return dict(mode=mode, account_id=mode, token="fixture",
                    base_url="https://api-fxpractice.oanda.com" if mode == "demo"
                    else "https://api-fxtrade.oanda.com")

    async def summary(**kw):
        label = "OANDA " + kw["mode"].upper()
        calls.append(label)
        assert kw["endpoint"] == "/accounts/{account_id}/summary"
        return dict(account=dict(id=kw["mode"], currency="AUD", NAV="15", balance=amounts[label]))

    monkeypatch.setattr(service, "resolve_bybit_credentials_for", credentials)
    monkeypatch.setattr(service, "_get_oanda_config", config)
    monkeypatch.setattr(service, "_bybit_signed_get", wallet)
    monkeypatch.setattr(service, "_fetch_oanda_json", summary)
    return calls, amounts


def test_stale_legacy_balance_import_and_resync(temp_state_paths, monkeypatch):
    root = temp_state_paths
    _setup(monkeypatch, root)
    monkeypatch.setattr(service, "TRADING_JOURNAL_RESYNC_CACHE_PATH", root / "resync.json")
    path = root / "Trading Journal.xlsx"
    calls, amounts = _accounts(monkeypatch)
    from test_master_journal_workbook import _job8_stats1_link_snapshot

    snapshot = sample_snapshot()
    # Reuse an older existing fixture record to establish a majority saved grid.
    snapshot["items"].append(_job8_stats1_link_snapshot()["items"][0])
    snapshot["balances"] = [
        dict(account_label=label, label=label, account=label, balance=90 + i, as_of="2025-01-01",
             currency="USDT" if label.startswith(("BYBIT", "BINANCE")) else "AUD")
        for i, label in enumerate([*service._STATS2_BROKERS, "BINANCE", "PEPPERSTONE LIVE", "PEPPERSTONE DEMO"])
    ]
    writer._counter_build(snapshot, path, publish_recommendation_assets=False)
    book = load_workbook(path)
    authored = book.create_sheet("Personal")
    authored["A1"] = "retained"
    authored["B2"] = "=1+2"
    authored["A1"].hyperlink = "https://example.com/"
    book.save(path)
    book.close()
    _seed_legacy_monthly_workbook(writer, path)
    original = path.read_bytes()
    book = load_workbook(path)
    ownership = writer._saved_journal_ownership(book)
    k = json.dumps(["STATS2", "balance:BYBIT DEMO", "balance"])
    ownership["protected"] = {k: ownership["cells"].pop(k)}
    candidate = root / "legacy.xlsx"
    writer._saved_journal_patch(original, candidate, book, {}, ownership)
    book.close()
    candidate.replace(path)
    service._set_trading_journal_rows(snapshot["items"])
    service.TRADING_JOURNAL_STATE_PATH.write_text(json.dumps({"broker_account_balances": [
        dict(b, balance=9999, balance_source="oanda_account_summary") for b in snapshot["balances"]
    ]}))

    def readback():
        book = load_workbook(path)
        try:
            assert book["Personal"]["A1"].hyperlink.target == "https://example.com/"
            assert book["Personal"]["A1"].value == "retained"
            assert book["Personal"]["B2"].value == "=1+2"
            return {row[0]: (row[1], row[2], book["STATS2"].cell(i, 2).style_id)
                    for i, row in enumerate(book["STATS2"].values, 1) if row[0] and i > 2}
        finally:
            book.close()

    before = readback()
    result = service._import_uploaded_trading_journal_file("bybit_demo.csv", _statement(), account_mode="demo")
    assert result["ok"], result
    imported = readback()
    assert calls == ["demo"]
    assert imported["BYBIT DEMO"] == (47.125, *before["BYBIT DEMO"][1:])
    assert imported["BYBIT"] == before["BYBIT"]
    saved = writer.read_master_journal_source(path)["items"]
    assert len(saved) == len(snapshot["items"]) + 3
    amounts["demo"] = "39.00000001"
    calls.clear()
    first = service._run_trading_journal_resync()
    assert first["ok"], first
    assert sorted(calls) == sorted(amounts)
    refreshed = readback()
    assert refreshed["BYBIT DEMO"] == (39.00000001, *before["BYBIT DEMO"][1:])
    assert refreshed["BYBIT"][0] == 29.75
    assert refreshed["OANDA DEMO"][0] == 501.22
    assert refreshed["OANDA LIVE"][0] == 0
    assert {r["id"] for r in saved} == {r["id"] for r in writer.read_master_journal_source(path)["items"]}
    stable = path.read_bytes()
    repeat = service._run_trading_journal_resync()
    assert repeat["ok"] and repeat["skipped_snapshot_build"], repeat
    assert path.read_bytes() == stable
    with monkeypatch.context() as mismatch:
        refresh = service._refresh_stats2_balances

        def wrong_account(labels):
            balances, warnings = refresh(labels)
            balances["OANDA DEMO"].update(account_identity="different", balance=888)
            return balances, warnings

        mismatch.setattr(service, "_refresh_stats2_balances", wrong_account)
        retained = service._run_trading_journal_resync()
        assert retained["ok"] and retained["skipped_snapshot_build"], retained
        assert "OANDA DEMO balance retained" in retained["message"]
        assert path.read_bytes() == stable
    amounts["demo"] = None
    failed = service._run_trading_journal_resync()
    assert failed["ok"] and "BYBIT DEMO current balance unavailable" in failed["message"]
    assert path.read_bytes() == stable
    amounts["demo"] = "0"
    written = []
    update = service.update_master_journal_workbook_data_only

    def capture(*args, **kwargs):
        result = update(*args, **kwargs)
        written.append(result["diagnostics"])
        return result

    monkeypatch.setattr(service, "update_master_journal_workbook_data_only", capture)
    changed = service._run_trading_journal_resync()
    assert changed["ok"] and changed["snapshot_build_ran"], changed
    assert written[-1]["stats2_only"]
    assert len(written[-1]["saved_edits"]["changed_cells"]) == 1
    assert readback() == dict(refreshed, **{"BYBIT DEMO": (0, *before["BYBIT DEMO"][1:])})


def test_wrong_accounts_and_missing_wallet_are_unavailable(monkeypatch):
    calls, amounts = _accounts(monkeypatch)
    amounts["live"] = ""
    amounts["demo"] = "NaN"

    async def wrong(**kw):
        return dict(account=dict(id="live", balance="9", currency="AUD"))

    monkeypatch.setattr(service, "_fetch_oanda_json", wrong)
    balances, warnings = service._refresh_stats2_balances(["BYBIT", "BYBIT DEMO", "OANDA DEMO"])
    assert not balances and len(warnings) == 3
    assert sorted(calls) == ["demo", "live"]


def test_oanda_new_export_keeps_historical_balance_and_publishes_summary(temp_state_paths, monkeypatch):
    from test_master_service_trading_journal_crud import (
        _install_strict_incremental_import_harness, _strict_oanda_balance, _strict_oanda_row,
    )

    root = temp_state_paths
    _setup(monkeypatch, root)
    calls, amounts = _accounts(monkeypatch)
    existing = _strict_oanda_row("oanda_export:demo:1", net_profit=10.0, balance_after_trade=1516.0)
    added = _strict_oanda_row("oanda_export:demo:2", net_profit=3.0, balance_after_trade=1520.42)
    path, state, harness = _install_strict_incremental_import_harness(
        root, monkeypatch, workbook_rows=[existing], incoming_rows=[added],
        incoming_balance=_strict_oanda_balance(1520.42))
    snapshot = dict(items=[existing], balances=[state["balance"]],
                    stats=service._compute_journal_stats_with_period_reports([existing], [state["balance"]]))
    # The incremental harness starts with a sentinel. Build a real package first.
    prepared = root / "prepared.xlsx"
    writer._counter_build(snapshot, prepared, publish_recommendation_assets=False)
    prepared.replace(path)
    _seed_legacy_monthly_workbook(writer, path)
    monkeypatch.setattr(service, "read_master_journal_source", writer.read_master_journal_source)
    monkeypatch.setattr(service, "update_master_journal_workbook_incremental",
                        writer.update_master_journal_workbook_incremental)
    result = service._import_uploaded_trading_journal_file("oanda_demo.csv", b"fixture")
    assert result["ok"] and result["incremental_workbook_update_used"], result
    assert calls == ["OANDA DEMO"]
    saved = writer.read_master_journal_source(path)
    row, = [item for item in saved["items"] if item["id"] == added["id"]]
    assert row["balance_after_trade"] == added["balance_after_trade"]
    balance, = [b for b in saved["balances"] if b["account"] == "OANDA DEMO"]
    assert balance["balance"] == float(amounts["OANDA DEMO"])
    assert balance["balance_source"] == "oanda_current_balance"
    assert harness["sqlite"][0]["balance"]["balance"] == balance["balance"]


def test_mismatched_identity_currency_and_ambiguous_account(monkeypatch):
    _accounts(monkeypatch)
    observations, warnings = service._refresh_stats2_balances(service._STATS2_BROKERS)
    assert not warnings
    saved = [dict(observations["BYBIT"], currency="USD"), observations["BYBIT DEMO"],
             dict(observations["OANDA LIVE"], account_identity="other"),
             observations["OANDA DEMO"], observations["OANDA DEMO"]]
    assert service._match_stats2_accounts(observations, saved, warnings) == {
        "BYBIT DEMO": observations["BYBIT DEMO"]}
    assert len(warnings) == 3

    # Strict publication verification must fail if an accepted row disappears.
    from openpyxl import Workbook
    empty = Workbook()
    assert not writer._stats2_observation_matches(empty, observations)
    empty.close()

    # A rotated key needs a new account binding even for an unchanged amount.
    assert not service._match_stats2_accounts(
        {"BYBIT": observations["BYBIT"]}, [dict(observations["BYBIT"], account_identity="old")], [])


def test_offline_checkpoint_and_formula_guard():
    from openpyxl import Workbook
    import pytest

    book = Workbook()
    sheet = book.active
    sheet.title = "STATS2"
    sheet.append(["Account Balances"])
    sheet.append(["Account", "Balance", "Currency", "Risk of Ruin", "Net P/L Percentage"])
    sheet.append(["BINANCE", 10, "USDT"])
    writer._write_account_balance_source_metadata(book, "BINANCE", "authoritative_trade_balance",
                                                  "2026-08-01T00:00:00")
    key = json.dumps(["STATS2", "balance:BINANCE", "balance"])
    old = {key: sheet["B3"]}
    record = {"cells": {key: writer._saved_journal_value(sheet["B3"])}}
    balance = dict(account_label="BINANCE", currency="USDT", balance=0,
                   balance_source="cashflow_anchor_plus_trades", as_of="2026-08-02T00:00:00")

    def updates(item):
        return writer._stats2_publication_balances(book, {"balances": [item]}, None, old, record)

    assert updates(balance) == {"BINANCE": balance}
    assert not updates(dict(balance, as_of="2026-07-01T00:00:00"))
    assert not updates(dict(balance, currency="AUD"))
    sheet["B3"] = 82
    with pytest.raises(ValueError, match="saved edit"):
        updates(balance)
    sheet["B3"] = "=5+5"
    with pytest.raises(ValueError, match="formula"):
        updates(balance)
    book.close()


def test_later_pepperstone_demo_statement_updates_owned_balance(temp_state_paths, monkeypatch):
    _setup(monkeypatch, temp_state_paths)
    path = temp_state_paths / "Trading Journal.xlsx"
    snapshot = sample_snapshot()
    label = "PEPPERSTONE DEMO"
    first = dict(account=label, label=label, account_label=label, balance=450, currency="AUD",
                 balance_source="pepperstone_mt5_statement_balance", account_identity="demo-fixture",
                 as_of="2026-08-02T00:00:00+10:00")
    snapshot["balances"].append(first)
    writer._counter_build(snapshot, path, publish_recommendation_assets=False)
    _seed_legacy_monthly_workbook(writer, path)
    book = load_workbook(path)
    previous, = [b for b in writer._read_stats2_account_balances(book) if b["label"] == label]
    book.close()
    latest = dict(first, balance=475, as_of="2026-08-03T00:00:00+10:00")
    snapshot["balances"][-1] = latest
    snapshot["_demo_statement_balance"] = dict(expected=latest, previous=previous,
                                               verified_replacement=False)
    result = writer.update_master_journal_workbook_data_only(
        path, snapshot, preserve_existing_layout=True,
        _statistics_builder=service._compute_journal_stats_with_period_reports)
    assert result["ok"] and result["account_balance_updated"]
    book = load_workbook(result["candidate_path"])
    current, = [b for b in writer._read_stats2_account_balances(book) if b["label"] == label]
    book.close()
    assert current["balance"] == 475 and current["account_identity"] == "demo-fixture"
