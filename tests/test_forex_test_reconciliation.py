"""Disposable coverage of FOREX renumbering publication and replay."""
import ctypes
import hashlib
import json
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import pytest
from openpyxl import load_workbook

import tools.master_journal_workbook as journal
from test_master_journal_workbook import sample_snapshot
from test_master_service_master_journal_sync import _publication_fixture_service


@contextmanager
def _windows_folder_in_use(path):
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32,
                                  ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
    kernel.CreateFileW.restype = ctypes.c_void_p
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel.CloseHandle.restype = ctypes.c_int
    # The read handle grants other readers and writers access but denies
    # deletion/rename of this exact directory.
    handle = kernel.CreateFileW(str(path), 0x80000000, 3, None, 3, 0x02000000, None)
    assert handle != ctypes.c_void_p(-1).value
    try:
        yield
    finally:
        assert kernel.CloseHandle(handle)


@pytest.mark.skipif(os.name != "nt", reason="Checks the native Windows rename/share contract")
def test_forex_test_reconciliation_preflight_restart_and_metadata_replay(tmp_path, monkeypatch):
    ms, workbook = _publication_fixture_service(monkeypatch, tmp_path / "service", delivery=True)
    root = tmp_path / "FOREX"
    year = root / "2026"
    year.mkdir(parents=True)
    allocations = tmp_path / "allocation.json"
    monkeypatch.setattr(journal, "_trade_allocation_state_path", lambda: allocations)
    monkeypatch.setattr(journal, "_select_trade_chart_root", lambda prefix, explicit: (root if prefix == "F" else None, {}))
    monkeypatch.setattr(journal, "_trade_folder_roots", lambda prefix, explicit_root=None: [root] if prefix == "F" else [])
    monkeypatch.setattr(journal, "REPORT_START_YEAR", 2026)
    monkeypatch.setattr(journal, "REPORT_MIN_END_YEAR", 2026)
    monkeypatch.setattr(ms, "TRADE_CONTEXTS_PATH", tmp_path / "contexts.json")
    monkeypatch.setattr(ms, "_fast_verify_trading_journal_workbook", lambda *a, **kw: {"ok": True})
    prototype = sample_snapshot()["items"][0]
    rows = []
    # OANDA exports store a native mode and two ticket IDs. Excel and
    # SQLite project the same execution with a broker-qualified label.
    export_id = "oanda_export:demo:634:648"
    claims = {}
    for i, (rid, trade_number, status, test) in enumerate([
        ("anchor", "F20", "ready", False),
        (export_id, "F21", "ready", False),
        ("saved-test", "F22", "retired_test", True),
        ("genuine", "F23", "ready", False),
        ("next-genuine", "F24", "ready", False),
        ("chain-genuine", "F25", "ready", False),
        ("historical-backfill", "F28", "ready", False),
    ], 1):
        row = dict(prototype, id=rid, asset_class="forex", row_type="trade", account="PEPPERSTONE DEMO",
                   symbol="AUDUSD", open_time=f"2026-02-0{i}T13:00:00Z",
                   close_time=f"2026-02-0{i}T14:00:00Z", is_test_trade=test,
                   trade_number=None if test else trade_number)
        if rid == "historical-backfill":
            row.update(open_time="2026-01-15T13:00:00Z", close_time="2026-01-15T14:00:00Z")
        rows.append(row)
        folder = year / trade_number
        folder.mkdir()
        owner = uuid4().hex
        (folder / ".ltt-trade-owner.json").write_text(json.dumps(owner))
        claims[rid] = dict(row_id=rid, trade_number=trade_number, status=status, owner=owner, root=str(root),
                           folder=str(folder), scope=["pepperstone_mt5_statement", "pepperstone demo", "fixture",
                                                      "linear", "AUDUSD"], identities=["trade:" + rid])
    exported = next(row for row in rows if row["id"] == export_id)
    exported.update(account="OANDA DEMO", symbol="EURUSD", source="master_journal")
    claims[export_id].update(scope=["oanda_transaction_export", "demo", "", "linear", "EURUSD"],
                             identities=[])
    (year / "F22" / "Alex note.txt").write_text("keep this authored text")
    (year / "F23" / "chart.png").write_bytes(b"test chart")
    claims["cancelled"] = dict(claims["anchor"], row_id="cancelled", trade_number="F19",
                               folder=str(year / "F19"), status="retired_cancelled")
    allocations.write_text(json.dumps(claims))
    assert journal._counter_build(dict(items=rows, balances=[], stats={}), workbook,
                                  publish_recommendation_assets=False)["ok"]
    book = load_workbook(workbook)
    ws = book["Trade Log"]
    headers = journal._trade_log_header_map(ws)
    positions = journal._saved_journal_map(book)[1][ws.title]
    for rid in ("anchor", export_id, "genuine", "next-genuine", "chain-genuine", "historical-backfill"):
        ws.cell(positions[rid], headers["Trade Number"]).hyperlink = (year / claims[rid]["trade_number"]).as_uri()
    book.save(workbook)
    book.close()
    journal._saved_journal_seed(workbook)

    # Simulate a real Excel cell edit after generated ownership was recorded.
    book = load_workbook(workbook)
    book["Trade Log"].cell(positions[export_id], headers["Test"]).value = "Yes"
    book.save(workbook)
    book.close()
    original = workbook.read_bytes()

    for index, wrong in ((0, "bybit"), (1, "live"), (3, "spot"), (4, "USDJPY")):
        scope = claims[export_id]["scope"].copy()
        scope[index] = wrong
        allocations.write_text(json.dumps({**claims, export_id: dict(claims[export_id], scope=scope)}))
        with pytest.raises(ValueError, match="claim does not match saved execution"):
            journal._plan_forex_test_reconciliation(workbook)
        assert workbook.read_bytes() == original
    # A reviewed legacy folder has no generated marker. A saved Test edit
    # must leave its contents in place and cannot release its number.
    legacy_key = "history:" + hashlib.sha256(export_id.encode()).hexdigest()
    legacy = dict(claims[export_id], history_legacy=True, history_link=(year / "F21").as_uri(),
                  owner=None, scope=["master_journal", "oanda demo", "", "forex", "EURUSD"])
    legacy_state = {k: v for k, v in claims.items() if k != export_id}
    legacy_state[legacy_key] = legacy
    allocations.write_text(json.dumps(legacy_state))
    with pytest.raises(ValueError, match="historical FOREX reservation"):
        journal._plan_forex_test_reconciliation(workbook)
    marker = year / "F21" / ".ltt-trade-owner.json"
    parked = tmp_path / "parked-marker.json"
    marker.rename(parked)
    try:
        history = journal._plan_forex_test_reconciliation(workbook)
        retired = history["changes"][legacy_key]["after"]
        assert retired["forex_retired_folder"] == str(year / "F21")
        assert retired["status"] == "retired_test" and retired["forex_reconciled"]
        assert history["edits"][export_id]["new_number"] is None
        assert history["edits"]["genuine"]["new_number"] == "F22"
        assert not any(str(year / "F21") in (m["source"], m["target"]) for m in history["moves"])
    finally:
        parked.rename(marker)
    assert not journal._retire_saved_test_claims(legacy_state, {export_id: True})
    assert legacy_state[legacy_key]["status"] == "ready"
    # A generated vacancy below an earlier historical retirement cannot
    # consume the reserved number, even with no visible folder.
    parked_folder = tmp_path / "parked-folder"
    (year / "F22").rename(parked_folder)
    try:
        prior = dict(claims["saved-test"], history_legacy=True, forex_reconciled=True, owner=None,
                     scope=["master_journal", "pepperstone demo", "", "forex", "AUDUSD"],
                     history_link=(year / "F22").as_uri())
        allocations.write_text(json.dumps({**claims, "saved-test": prior}))
        mixed = journal._plan_forex_test_reconciliation(workbook)
        assert mixed["edits"]["genuine"]["new_number"] == "F21"
        assert mixed["edits"]["next-genuine"]["new_number"] == "F23"
    finally:
        parked_folder.rename(year / "F22")
    escaped = dict(claims["saved-test"], folder=str(root / ".." / "unowned" / "F22"))
    allocations.write_text(json.dumps({**claims, "saved-test": escaped}))
    with pytest.raises(ValueError, match="leaves the selected root"):
        journal._plan_forex_test_reconciliation(workbook)
    allocations.write_text(json.dumps(claims))

    reserved = dict(claims["anchor"], row_id="reserved", trade_number="F21", status="reserved")
    allocations.write_text(json.dumps({**claims, "reserved": reserved}))
    with pytest.raises(ValueError, match="F21 is held by reserved"):
        journal._plan_forex_test_reconciliation(workbook)
    allocations.write_text(json.dumps(claims))
    foreign = root / "2025" / "F21"
    foreign.mkdir(parents=True)
    with pytest.raises(ValueError, match="destination is already occupied"):
        journal._plan_forex_test_reconciliation(workbook)
    foreign.rmdir()
    plan = journal._plan_forex_test_reconciliation(workbook)
    assert journal._forex_test_reconciliation_due(workbook)
    assert plan["edits"]["genuine"]["new_number"] == "F21"
    assert plan["edits"][export_id]["new_number"] is None
    assert plan["edits"]["chain-genuine"]["new_number"] == "F23"
    assert len(plan["moves"]) == 5
    candidate = workbook.with_suffix(".update-candidate.tmp.xlsx")
    candidate.write_bytes(original)
    journal._patch_forex_reconciliation_candidate(candidate, plan)
    record = dict(schema=1, canonical=str(workbook), candidate=str(candidate), phase="verified",
                  request_id="forex-fixture-recovery", origin_caller="resync",
                  source=ms._resync_source_fingerprint(workbook),
                  source_sha256=ms._publication_file_hash(workbook),
                  source_identity=list(journal._saved_journal_identity(workbook)),
                  candidate_sha256=ms._publication_file_hash(candidate),
                  candidate_identity=list(journal._saved_journal_identity(candidate)[:2]),
                  candidate_bytes=candidate.stat().st_size, validation={"ok": True},
                  payload={"master_journal_ok": True}, snapshot={"items": [], "balances": []},
                  bundle={"files": {}, "links": []}, forex_reconciliation=plan)
    record["recovery"] = ms._journal_publication_recovery_plan(workbook, record)
    ms._save_pending_publication(workbook, record)
    def publish():
        assert ms._reserve_master_journal_workbook_sync(workbook, "forex-fixture", "resync") is None
        try:
            pending = ms._read_pending_publication(workbook)
            return ms._publish_verified_journal(workbook, pending, sync_id="forex-fixture", resumed=True)
        finally:
            ms._release_master_journal_workbook_sync()

    ms.TRADING_JOURNAL_PATH.write_text(json.dumps({"items": [
        dict(row, trade_number="F999") if row["id"] == "genuine" else row for row in rows]}))
    with pytest.raises(ValueError, match="conflicting trade_number"):
        publish()
    assert workbook.read_bytes() == original
    assert not journal._forex_reconciliation_fence().exists()
    db = ms.TRADING_JOURNAL_SQLITE_PATH
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE journal_trades (id TEXT PRIMARY KEY, payload_json TEXT)")
        conn.execute("INSERT INTO journal_trades VALUES (?, ?)", (export_id, json.dumps(exported)))
    conn.close()
    native = dict(exported, source="oanda_transaction_export", account="demo",
                  raw_refs={"open_ticket": "634", "close_ticket": "648"})
    for conflict in (dict(account="live"), dict(asset_class="crypto"), dict(broker="bybit"),
                     dict(account_mode="live"), dict(category="spot"), dict(instrument="AUDJPY"),
                     dict(account_id="one", raw_refs={"account_id": "two"}),
                     dict(account_label="OANDA LIVE"), dict(raw_refs={"transactionId": "649"}),
                     dict(raw_refs={"original_open_transaction_id": "633"}),
                     dict(metrics={"original_open_transaction_id": "633"}),
                     dict(raw_refs={"open_ticket": "634", "close_ticket": "649"})):
        bad = [dict(native, **conflict) if row["id"] == export_id else row for row in rows]
        ms.TRADING_JOURNAL_PATH.write_text(json.dumps({"items": bad}))
        with pytest.raises(ValueError, match="metadata row conflicts"):
            publish()
        assert workbook.read_bytes() == original
        assert not journal._forex_reconciliation_fence().exists()
    ms.TRADING_JOURNAL_PATH.write_text(json.dumps({"items": [
        native if row["id"] == export_id else row for row in rows]}))

    foreign.mkdir()
    with pytest.raises(ValueError, match="gained a conflicting alias"):
        publish()
    assert workbook.read_bytes() == original
    assert not journal._forex_reconciliation_fence().exists()
    foreign.rmdir()

    with _windows_folder_in_use(year / "F22"):
        with pytest.raises(OSError) as locked:
            publish()
    assert locked.value.winerror in {5, 32}
    assert workbook.read_bytes() == original
    assert all(Path(move["source"]).is_dir() for move in plan["moves"])
    assert not journal._forex_reconciliation_fence().exists()

    rename = Path.rename
    first = plan["moves"][0]["source"]
    def interrupt_after_first_rename(path, destination):
        result = rename(path, destination)
        if str(path) == first:
            raise KeyboardInterrupt("simulated process interruption after directory rename")
        return result

    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", interrupt_after_first_rename)
        with pytest.raises(KeyboardInterrupt, match="directory rename"):
            publish()
    assert journal._forex_reconciliation_fence().is_file()
    assert workbook.read_bytes() == original
    with pytest.raises(RuntimeError, match="FOREX numbering publication is pending"):
        journal.assign_trade_numbers_and_create_folders([], workbook_path=workbook)

    # Interrupt immediately after the workbook is installed. A foreign
    # recommendation file must survive and block completion while it exists.
    with monkeypatch.context() as patch:
        def interrupt_assets(*a, **k):
            raise KeyboardInterrupt("simulated interruption during recommendations")
        patch.setattr(journal, "_publish_recommendation_chart_bundle", interrupt_assets)
        with pytest.raises(KeyboardInterrupt, match="during recommendations"):
            publish()
    assert ms._publication_file_hash(workbook) == record["candidate_sha256"]
    recommendations = workbook.parent / (workbook.stem + ".assets") / "recommendations"
    recommendations.mkdir(parents=True, exist_ok=True)
    note = recommendations / "independent.html"
    note.write_bytes(b"authored fixture output")
    with pytest.raises(RuntimeError, match="recommendation changed independently"):
        publish()
    assert note.read_bytes() == b"authored fixture output"
    assert journal._forex_reconciliation_fence().is_file()
    note.unlink()

    foreign.mkdir()
    with pytest.raises(ValueError, match="gained a conflicting alias"):
        publish()
    assert journal._forex_reconciliation_fence().is_file()
    foreign.rmdir()

    finish = ms._finish_forex_reconciliation
    def interrupt_metadata(plan, *, prepare_only=False):
        if not prepare_only:
            raise KeyboardInterrupt("simulated process interruption before metadata commit")
        return finish(plan, prepare_only=True)
    with monkeypatch.context() as patch:
        patch.setattr(ms, "_finish_forex_reconciliation", interrupt_metadata)
        with pytest.raises(KeyboardInterrupt, match="metadata commit"):
            publish()
    assert ms._publication_file_hash(workbook) == record["candidate_sha256"]
    assert journal._forex_reconciliation_fence().is_file()
    assert publish()["ok"]
    assert ms._read_pending_publication(workbook) is None
    assert not journal._forex_reconciliation_fence().exists()
    next_state = journal._load_trade_allocations()
    assert next_state["cancelled"] == claims["cancelled"]
    assert next_state["saved-test"]["forex_reconciled"]
    assert next_state[export_id]["status"] == "retired_test"
    with sqlite3.connect(db) as conn:
        saved = json.loads(conn.execute("SELECT payload_json FROM journal_trades WHERE id=?", (export_id,)).fetchone()[0])
    conn.close()
    raw = next(row for row in json.loads(ms.TRADING_JOURNAL_PATH.read_bytes())["items"] if row["id"] == export_id)
    assert saved["account"] == "OANDA DEMO" and raw["account"] == "demo"
    for row in (raw, saved):
        assert row["is_test_trade"] and not row["trade_number"] and not row["trade_folder"]
    assert next_state["genuine"]["trade_number"] == "F21"
    assert next_state["anchor"] == claims["anchor"]
    assert next_state["historical-backfill"] == claims["historical-backfill"]
    assert (year / "F28").is_dir()
    for move in plan["moves"]:
        assert journal._forex_folder_inventory(Path(move["target"]), move["owner"]) == move["inventory"]
    assert not (year / "F24").exists() and not (year / "F25").exists()
    installed = load_workbook(workbook)
    try:
        trade_log = installed["Trade Log"]
        for rid, number in (("genuine", "F21"), ("next-genuine", "F22"), ("chain-genuine", "F23")):
            cell = trade_log.cell(positions[rid], headers["Trade Number"])
            assert cell.value == number
            assert cell.hyperlink.target == (year / number).as_uri()
    finally:
        installed.close()
    assert not journal._forex_test_reconciliation_due(workbook)
    assert journal._plan_forex_test_reconciliation(workbook) is None
    assert not ms._fixture_external_attempts
