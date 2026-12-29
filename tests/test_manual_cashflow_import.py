import hashlib
import os
from pathlib import Path
import shutil
import time

import pytest


def test_incident_import_and_replay(tmp_path, monkeypatch):
    if os.getenv("LTT_CASHFLOW_VERIFY") != "1":
        pytest.skip("Requires registered private workbook and failed statement")
    # Legacy module import ensures existing upload roots with exist_ok=True.
    # Avoid even attempting a write to those production paths in the replay.
    mkdir = Path.mkdir
    def isolated_mkdir(path, mode=0o777, parents=False, exist_ok=False):
        if exist_ok and path.is_dir():
            return
        return mkdir(path, mode, parents, exist_ok)
    monkeypatch.setattr(Path, "mkdir", isolated_mkdir)
    import requests
    from test_master_service_trading_journal_crud import master_service as service
    from tools import master_journal_workbook as writer

    retained = Path(__file__).resolve().parents[1] / ".codex-work/retained/manual-cashflow"
    workbook = tmp_path / "Trading Journal.xlsx"
    shutil.copyfile(retained / "source.xlsx", workbook)
    assert hashlib.sha256(workbook.read_bytes()).hexdigest() == "e0b274f3439e746d90efbe8c18537e194750aca9b02370ae000ea49ff8c000e0"
    monkeypatch.setattr(service, "BASE_DIR", tmp_path)
    monkeypatch.setattr(writer, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(service, "_master_journal_path", lambda: workbook)
    monkeypatch.setattr(service, "TRADING_JOURNAL_LOCAL_DIR", tmp_path)
    monkeypatch.setattr(service, "APP_PROFILE", "local")
    monkeypatch.setattr(service, "_journal_transaction_lock_path", lambda p: tmp_path / "transaction.lock")
    data = tmp_path / "render/data"
    data.mkdir(parents=True)
    for key, old in list(vars(service).items()):
        if isinstance(old, Path) and old.parent.name == "data" and old.parent.parent.name == "render":
            monkeypatch.setattr(service, key, data / old.name)
    for name in ("trading_journal.json","trading_journal_state.json","trade_folder_allocations.json","bounce_traders.json","trade_contexts.json"):
        shutil.copyfile(retained/name, data/name)
    monkeypatch.setenv("TRADING_JOURNAL_FOREX_ROOT", str(tmp_path/"Forex"))
    monkeypatch.setenv("TRADING_JOURNAL_CRYPTO_ROOT", str(tmp_path/"Crypto"))
    monkeypatch.setenv("TRADING_JOURNAL_GITHUB_SYNC_ENABLED","0")
    monkeypatch.setattr(service, "_schedule_dropbox_upload_state_backup", lambda: None)
    monkeypatch.setattr(service, "_schedule_trading_journal_derived_refresh", lambda *a, **kw: None, raising=False)
    monkeypatch.setattr(service, "_sync_journal_excel_files_to_github", lambda *a, **kw: {"github_sync_enabled":False,"github_sync_ok":True,"github_sync_noop":True})
    monkeypatch.setattr(requests.sessions.Session, "request", lambda *a,**kw: pytest.fail("Unexpected external transport"))
    csv = retained / "bybit_history_57fd307f6d2f433a97f3562ad7ea6963.csv"
    payload = csv.read_bytes()
    parsed, unmatched, _ = service._parse_bybit_trade_history_csv_with_diagnostics(csv, account_mode="demo")
    assert len(parsed) == 4 and not unmatched
    ids = {r["id"] for r in parsed}
    original = writer.read_master_journal_source(workbook)
    prior = {r["id"] for r in original["items"]}
    print("Statement", sorted(ids), "previously saved", sorted(prior & ids), flush=True)
    for attempt in range(2):
        start = time.monotonic()
        result = service._import_uploaded_trading_journal_file(csv.name, payload, account_mode="demo")
        print("Import",attempt+1,time.monotonic()-start,{k:result.get(k) for k in ("ok","message","rows_parsed","rows_upserted","rollback_restored","import_timings","errors")},flush=True)
        assert result["ok"], result.get("message")
        assert result["rows_parsed"] == 4
        saved_snapshot = writer.read_master_journal_source(workbook)
        rows = saved_snapshot["items"]
        account, = [b for b in saved_snapshot["balances"] if b.get("account")=="OANDA LIVE"]
        assert account["balance"]==0 and account["currency"]=="AUD", account
        assert len(rows)==len(original["items"])+len(ids-prior)
        assert len(rows)==len({r["id"] for r in rows})
        assert all(sum(r["id"] == i for r in rows)==1 for i in ids)
        cash = [r for r in rows if r["symbol"]=="CASHFLOW" and r.get("notes")=="Withdrawal -1479.31 AUD"]
        assert len(cash)==1 and cash[0]["account"]=="OANDA LIVE" and cash[0]["cashflow_amount"]==-1479.31
        assert cash[0]["cashflow_new_balance"]==0
        if attempt: assert cash[0]["id"]==durable
        durable=cash[0]["id"]
        assert any(r["id"]=="cashflow:PEPPERSTONE DEMO:2020-09-01T00:00:00:47" and r["account"]=="PEPPERSTONE DEMO" for r in rows)
        c396,=[r for r in rows if r.get("trade_number")=="C396"]
        assert (c396["stop_loss"], c396["take_profit"], str(c396["ema"]), c396["timeframe"], c396["is_test_trade"]) == (.007427,.008659,"9","5MIN",False)
        assert c396["r_multiple"]==pytest.approx(3.936)
    resync_start = time.monotonic()
    resync = service._run_trading_journal_resync(force_full=True)
    print("Normal Resync", time.monotonic()-resync_start, resync.get("ok"),resync.get("message"), flush=True)
    assert resync["ok"], str(resync)[:1800]
    snapshot = writer.read_master_journal_source(workbook)
    assert sum(r["id"]==durable for r in snapshot["items"])==1
    account, = [b for b in snapshot["balances"] if b["account"]=="OANDA LIVE"]
    assert account["balance"]==0 and account["currency"]=="AUD"
    print("OANDA balance", account, flush=True)
    print("Verified candidate", workbook, hashlib.sha256(workbook.read_bytes()).hexdigest(), flush=True)

def test_manual_cashflow_identity_edits_moves_and_conflicts():
    from openpyxl import Workbook
    from tools.journal_cashflow_identity import JournalIdentityError, plan_cashflow_identities
    from datetime import datetime

    wb = Workbook()
    ws = wb.active
    ws.title = "Trade Log"
    titles = ["Row ID","Row Type","Account","Symbol","Side","Open Time","Close Time","Currency","Cashflow Amount","Notes"]
    ws.append(titles)
    cols = {k:i for i,k in enumerate(titles,1)}
    day = datetime(2024,1,1)
    original = "cashflow:DEMO A:2024-01-01T00:00:00:1"
    ws.append([original,"cashflow","DEMO A","CASHFLOW","WITHDRAWAL",day,day,"AUD",-30,"Withdrawal -30 AUD"])
    ws.append([original,"cashflow","DEMO B","CASHFLOW","WITHDRAWAL",day,day,"AUD",None,"Withdrawal -20 AUD"])
    def plan():
        return plan_cashflow_identities(ws,cols,2)
    edits=plan()
    assert set(edits)=={3} and edits[3]["Cashflow Amount"]==-20
    durable=edits[3]["Row ID"]
    ws.insert_rows(2)
    assert plan()[4]["Row ID"]==durable
    ws["A4"]=durable
    ws["I4"]=-20
    ws["F4"]=ws["G4"]=datetime(2025,4,4)
    assert not plan()
    ws.append([None,"cashflow","DEMO B","CASHFLOW","DEPOSIT",day,day,"AUD",20,"Deposit 20 AUD"])
    assert plan()[5]["Row ID"]!=durable
    ws.append([None,"cashflow","DEMO B","CASHFLOW","DEPOSIT",day,day,"AUD",20,"Deposit 20 AUD"])
    with pytest.raises(JournalIdentityError, match="same financial identity"):
        plan()
    ws.delete_rows(5,2)
    assert not plan()
    ws["I4"]=-99
    with pytest.raises(JournalIdentityError, match="Cashflow Amount"):
        plan()
    ws["I4"]=-20
    ws["A3"]=ws["A4"]="native-deposit-123"
    with pytest.raises(JournalIdentityError, match="rows 3, 4.*native-deposit-123"):
        plan()
    with pytest.raises(JournalIdentityError, match="required header.*Account"):
        plan_cashflow_identities(ws,{k:v for k,v in cols.items() if k!="Account"},2)
    wb.close()

def test_ambiguous_cashflows_fail_before_import_writes(tmp_path, monkeypatch):
    from datetime import datetime
    from openpyxl import Workbook
    from test_master_service_trading_journal_crud import master_service as service

    path = tmp_path / "Trading Journal.xlsx"
    monkeypatch.setattr(service, "_master_journal_path", lambda: path)
    monkeypatch.setattr(service, "_journal_transaction_lock_path", lambda workbook: tmp_path/"transaction.lock")
    monkeypatch.setattr(service, "_set_trading_journal_rows", lambda *a, **kw: pytest.fail("Unexpected row persistence"))
    monkeypatch.setattr(service, "_sync_master_journal_workbook", lambda *a, **kw: pytest.fail("Unexpected workbook sync"))
    wb = Workbook()
    ws = wb.active
    ws.title = "Trade Log"
    ws.append(["Row ID","Account","Open Time","Close Time","Symbol","Side","Currency","Cashflow Amount"])
    date = datetime(2025, 2, 3)
    row = ["cashflow:Example:2025-02-03T00:00:00:1","Example",date,date,"CASHFLOW","WITHDRAWAL","AUD",-17]
    ws.append(row)
    ws.append(row)
    for expected in ("rows 2, 3", "Row ID contains a formula"):
        wb.save(path)
        before = path.read_bytes()
        start = time.monotonic()
        result = service._import_uploaded_trading_journal_file("example.csv", b"not parsed", account_mode="demo")
        print("Rejected before persistence", result.get("message"), time.monotonic()-start, flush=True)
        assert result["status_code"]==422 and result["blocked_stage"]=="preflight"
        assert expected in result["message"] and result["rows_persisted"] is False
        assert set(result["import_timings"])=={"preflight"} and path.read_bytes()==before
        ws["A3"]='=""'
    wb.close()
