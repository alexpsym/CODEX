import contextlib
from types import SimpleNamespace

from shared.bounce_sessions import WorkerStatus, publish_rows
from test_bounce_cancellation import app_at


def test_arm_persists_particulars_and_projects_owned_rows(monkeypatch, tmp_path):
    app = app_at(monkeypatch, tmp_path)
    monkeypatch.setattr(app, "_normalize_symbols", lambda *args, **kw: ["DIAUSDT"])
    proc = SimpleNamespace(poll=lambda: None)
    monkeypatch.setattr(app.subprocess, "Popen", lambda *args, **kw: proc)
    with app.APP.test_client() as client:
        body = client.post("/", data=dict(action="arm", symbols="DIAUSDT", ema_len="9", interval="5",
                    test_trade="yes", risk_mode="percent", risk_pct="1", rr_ratio="3", sl_ticks="250"))
        assert b"ARM requested" in body.data
    sid, stream = next(iter(app._session_logs.items()))
    try:
        status = WorkerStatus(sid)
        with contextlib.redirect_stdout(stream):
            status.publish("monitoring")
        placeholder, = publish_rows(app._session_views(), [])
        assert str(placeholder.get("ema")) == "9" and placeholder.get("timeframe") == "5MIN"
        assert str(placeholder["stop_loss_ticks"]) == "250" and placeholder["classification_target"]
        with contextlib.redirect_stdout(stream):
            status.publish("armed", order_id="native-d", submission_attempted=True)
        session, = app._session_views()
        order = dict(broker="Bybit", account="demo", category="linear", instrument="DIAUSDT", side="Buy",
                     type="Order", id="native-d", order_link_id=session["order_link_id"])
        owned, = publish_rows([session], [order])
        assert owned["classification_target"] == placeholder["classification_target"]
        assert owned["is_test_trade"] == "Yes" and str(owned["risk_reward"]) == "3"
    finally:
        app._session_processes.clear()
        app._session_logs.pop(sid).close()


def test_retained_esports_reconciliation_and_saved_workbook(monkeypatch, tmp_path):
    """Replay only when the operator's private capture and isolated source are available."""
    import hashlib
    import json
    import shutil
    from pathlib import Path
    import os
    import pytest
    from openpyxl import load_workbook
    from test_open_orders_page import master_service as service
    from tools import master_journal_workbook as writer

    if os.getenv("LTT_JOB3_VERIFY") != "1":
        pytest.skip("Requires the private incident capture and isolated journal")
    retained = Path(__file__).resolve().parents[1] / ".codex-work" / "retained"
    before = retained / "bounce-particulars" / "Trading Journal.xlsx"
    assert hashlib.sha256(before.read_bytes()).hexdigest() == "58c9a69941fe1e45cd08bd0f431c51ae7ad5db3baa459ea3deae4b3a5da887ed"
    incident = json.loads((retained / "bounce-terminal/incident.json").read_bytes())["sessions"][0]
    opening, = incident["responses"]["execution"]["list"]
    close, = incident["responses"]["closed"]["list"]
    source = json.loads((retained / "bounce-entry-offset/incident.json").read_bytes())
    sid = source["session"]["id"]
    log_dir = tmp_path / "bounce_trader_session_logs"
    log_dir.mkdir()
    (log_dir / (sid + ".log")).write_text(source["log"], encoding="utf-8")
    registry = tmp_path / "sessions.json"
    saved = dict(incident["row"], worker_fenced=True, position_flat=True, stop_status="filled", submission_attempted=True,
                 verified_order_link_id=opening["orderLinkId"], history_dismissed_at="2026-12-26")
    registry.write_text(json.dumps([saved]), encoding="utf-8")
    monkeypatch.setattr(service, "APP_PROFILE", "local")
    monkeypatch.setattr(service, "BOUNCE_TRADERS_PATH", registry)
    monkeypatch.setattr(service, "_load_trade_contexts", lambda: [])
    rid = "bybit:demo:trade:ESPORTSUSDT:be3a5db4d31b74e1"
    snapshot = writer.read_master_journal_source(before)
    original, = [r for r in snapshot["items"] if r["id"] == rid]
    assert original["side"].upper() == "BUY" and original["trade_number"] == "C396"
    assert original["qty"] == float(opening["execQty"]) == float(close["closedSize"])
    assert original["entry_price"] == float(opening["execPrice"]) and original["exit_price"] == float(close["avgExitPrice"])
    replay = dict(original, source="bybit_execution_history_grouped", timeframe=None, order_type=None, ema=None,
                  r_multiple=None, stop_loss=None, take_profit=None, raw_refs=dict(opening_order_ids=[opening["orderId"]],
                  order_ids=[opening["orderId"], close["orderId"]]), metrics={})
    recovered = service._backfill_trade_row_context_fields(replay)
    assert recovered["raw_refs"]["bounce_session_id"] == sid
    assert str(recovered["ema"]) == "9" and recovered["timeframe"] == "5MIN"
    assert recovered["stop_loss"] == .007427 and recovered["take_profit"] == .008464
    assert recovered["r_multiple"] == pytest.approx(3.936)
    assert service._backfill_trade_row_context_fields(recovered) == recovered
    corrected = dict(replay, stop_loss=.007177, manual_override_fields=["stop_loss"])
    assert service._backfill_trade_row_context_fields(corrected)["r_multiple"] == pytest.approx(1.968)
    authored = dict(replay, stop_loss=original["stop_loss"], take_profit=original["take_profit"],
                    manual_override_fields=["stop_loss", "take_profit"])
    effective = service._backfill_trade_row_context_fields(authored)
    assert effective["take_profit"] == .008659 and effective["stop_loss"] == .007427
    assert effective["r_multiple"] == pytest.approx(original["r_multiple"])
    # Keep the isolated current row's saved particulars and number. Verify package publication
    # through the production writer, with folder effects intercepted at the allocator boundary.
    claim = dict(row_id=rid, scope=["bybit","demo","","linear","ESPORTSUSDT"], status="ready", trade_number="C396",
                 identities=["order:"+opening["orderId"], "order:"+close["orderId"]])
    monkeypatch.setattr(writer, "_load_trade_allocations", lambda:{"record":claim})
    from_saved = service._backfill_trade_row_context_fields(original)
    assert from_saved["raw_refs"]["bounce_session_id"] == sid
    assert from_saved["r_multiple"] == original["r_multiple"] and from_saved["take_profit"] == .008659
    assert service._bounce_context_for_journal(dict(original, qty=original["qty"]+1)) is None
    def existing_number(rows, **kw):
        assert len(rows) == 1 and rows[0]["id"] == rid and rows[0]["trade_number"] == "C396"
        return {"assigned_count": 0}
    monkeypatch.setattr(writer, "assign_trade_numbers_and_create_folders", existing_number)
    monkeypatch.setattr(writer, "_trade_allocation_state_path", lambda: tmp_path / "allocations.json")
    monkeypatch.setenv("TRADING_JOURNAL_FOREX_ROOT", str(tmp_path / "FOREX"))
    monkeypatch.setenv("TRADING_JOURNAL_CRYPTO_ROOT", str(tmp_path / "CRYPTO"))
    path = tmp_path / "Trading Journal.xlsx"
    shutil.copyfile(before, path)
    report = writer.update_master_journal_workbook_incremental(path, [from_saved])
    assert report["ok"] and report["diagnostics"]["preservation_contract_verified"]
    def saved_values(p):
        wb = load_workbook(p, read_only=True, data_only=True)
        try:
            sh = wb["Trade Log"]
            return wb.sheetnames, next(sh.iter_rows(min_row=4,max_row=4,values_only=True))
        finally:
            wb.close()
    assert saved_values(path) == saved_values(before)
    from zipfile import ZipFile
    with ZipFile(path) as after_zip, ZipFile(before) as before_zip:
        assert after_zip.namelist() == before_zip.namelist()
        assert [n for n in after_zip.namelist() if after_zip.read(n) != before_zip.read(n)] == ["xl/workbook.xml"]
    reread, = [r for r in writer.read_master_journal_source(path)["items"] if r["id"]==rid]
    assert reread["raw_refs"]["opening_order_ids"] == [opening["orderId"]]
    assert service._backfill_trade_row_context_fields(reread)["take_profit"] == original["take_profit"]
    # Only an omitted balance permits the binding-only shortcut. An empty
    # supplied mapping must reach the normal balance validator.
    with pytest.raises(writer.IncrementalWorkbookUpdateNotEligible, match="account label and numeric balance"):
        writer.update_master_journal_workbook_incremental(path, [from_saved], account_balance={})
    assert hashlib.sha256(path.read_bytes()).hexdigest() == report["published_sha256"]
    print("Verified saved C396 row and candidate", path, report["published_sha256"])


def check_mounted_edit(app, origin, devtools, wait_for, evaluate, sid):
    row = "[...document.getElementById('dashboard-workspace-frame').contentDocument.querySelectorAll('tbody tr')].find(r=>r.textContent.includes('XRPUSDT'))"
    cell = row + ".querySelector('td[data-field=stop_loss_ticks]')"
    assert evaluate(row + ".querySelector('td[data-field=ema] button').textContent") == "20"
    assert evaluate(row + ".querySelector('td[data-field=timeframe] button').textContent") == "1MIN"
    evaluate(cell + ".querySelector('button').click()")
    evaluate("(()=>{const c=" + cell + ";const input=c.querySelector('input');input.value='11';input.dispatchEvent(new Event('input'));[...c.querySelectorAll('button')].find(b=>b.textContent==='Save').click();})()")
    wait_for(cell + ".querySelector('.classification-value')?.textContent==='11'")
    saved, = [r for r in app._load_bounce_traders() if r["id"] == sid]
    assert saved["particular_overrides"] == {"stop_loss_ticks": 11}
    assert "worker_settings" not in saved and "submission_attempted" not in saved
    devtools("Page.navigate", url=origin + "/")
    wait_for("!!document.getElementById('dashboard-workspace-frame')?.contentDocument?.querySelector('td[data-field=stop_loss_ticks] .classification-value')")
    assert evaluate(cell + ".querySelector('button').textContent") == "11"


def test_managed_risk_revision_at_stationary_ema(monkeypatch, tmp_path):
    import json
    from decimal import Decimal
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from test_open_orders_page import master_service as service
    from test_bounce_trader_one_shot import ROOT, _load_module
    from test_bounce_cancellation import session, SID

    path = tmp_path / "registry.json"
    logs = tmp_path / "bounce_trader_session_logs"
    logs.mkdir()
    saved = session(lifecycle_version=3, interval="1", launch_settings=dict(ema_len=20,sl_ticks=8,rr_ratio=1,
                    risk_mode="fixed_qty",risk_value=100))
    path.write_text(json.dumps([saved]), encoding="utf-8")
    monkeypatch.setattr(service,"BOUNCE_TRADERS_PATH",path)
    monkeypatch.setattr(service,"APP_PROFILE","local")
    api = FastAPI()
    api.post("/api/open-orders/bounce-risk")(service.configure_bounce_risk)
    api.post("/api/open-orders/classification")(service.save_open_order_classification)
    for k,v in dict(BYBIT_ENV="demo",BYBIT_DEMO_API_KEY="fixture",BYBIT_API_KEY="fixture",
                    BYBIT_DEMO_API_SECRET="fixture-secret",BYBIT_API_SECRET="fixture-secret",
                    BOUNCE_CONTROL_PATH=str(path), BOUNCE_SESSION_ID=SID, BOUNCE_SL_TICKS="8",
                    BOUNCE_RR_RATIO="1",BOUNCE_STRATEGIES="ema",BOUNCE_SIDE="Sell",BOUNCE_RISK_MODE="fixed_qty",
                    BOUNCE_ENTRY_OFFSET_TICKS="2",BOUNCE_EMA_LEN="20",BOUNCE_DEFAULT_QTY="100").items():
        monkeypatch.setenv(k,v)
    worker = _load_module("job3_managed", ROOT/"bybit_trigger_bounce_trader/bybit_trigger_bounce_trader.py")
    symbol = "XRPUSDT"
    monkeypatch.setattr(worker,"_normalize_runtime_symbols",lambda _: [symbol])
    monkeypatch.setattr(worker,"_get_instrument_filters",lambda _: worker.InstrumentFilters(.0001,1,1))
    monkeypatch.setattr(worker,"_get_last_price",lambda _: .749)
    monkeypatch.setattr(worker,"_get_klines",lambda _: [{"c":.751}]*32)
    monkeypatch.setattr(worker,"_get_open_position",lambda _: None)
    monkeypatch.setattr(worker,"cache_bybit_demo_tpsl_request",lambda **_:None)
    posts=[]
    captured={}
    def submit(endpoint,body,**kw):
        posts.append((endpoint,dict(body)))
        captured.update(body)
        return {"result":{"orderId":"owned-xrp"}}
    monkeypatch.setattr(worker,"_signed_post",submit)
    monkeypatch.setattr(worker,"_signed_get",lambda *a,**kw: {"result":{"list":[{
        **captured,"symbol":symbol,"orderId":"owned-xrp","orderStatus":"Filled" if len(posts)==2 else "Untriggered"}]}})
    target="bounce-session:"+SID
    edits=[]
    with TestClient(api) as client, (logs/(SID+".log")).open("w",encoding="utf-8") as stream, contextlib.redirect_stdout(stream):
        cycles = 0
        def sleep(_):
            nonlocal cycles
            cycles += 1
            assert cycles <= 8, "Worker did not reach the next broker state"
            stream.flush()
            assert len(posts) <= 2
            if not edits:
                from shared.bounce_sessions import session_view
                view=session_view(json.loads(path.read_bytes())[0], logs)
                if view["status"]!="armed":
                    return
                edit=client.post("/api/open-orders/classification",json=dict(target=target,version=0,changes={"setup":"Pullback"}))
                assert edit.status_code==200,edit.text
                payload=dict(target=target,version=1,changes={"stop_loss_ticks":12},order_id="owned-xrp",state="armed",confirmed=True)
                assert client.post("/api/open-orders/bounce-risk",json=dict(payload,order_id="foreign")).status_code==409
                result=client.post("/api/open-orders/bounce-risk",json=payload)
                assert result.status_code==200,result.text
                assert client.post("/api/open-orders/bounce-risk",json=payload).status_code==409
                edits.append(result.json())
        monkeypatch.setattr(worker.time,"sleep",sleep)
        worker.main()
    assert [p for p,_ in posts] == ["/v5/order/create","/v5/order/amend"]
    first,second=(body for _,body in posts)
    assert first["triggerPrice"] == second["triggerPrice"] and second["orderId"]=="owned-xrp"
    assert Decimal(second["stopLoss"])-Decimal(second["triggerPrice"])==Decimal(".0012")
    row,=json.loads(path.read_bytes())
    assert row["first_entry_plan"]["stop"]!=row["entry_plan"]["stop"]
    assert row["particular_overrides"]=={"setup":"Pullback"}


def test_position_provenance_after_dismissal_and_edits(monkeypatch, tmp_path):
    import json
    from test_bounce_cancellation import session, SID, LINK
    from test_open_orders_page import master_service as service
    from shared.bounce_sessions import session_view

    registry = tmp_path / "sessions.json"
    saved = session(lifecycle_version=3, status="filled", stop_status="filled", interval="1", order_id="open-x",
                    history_dismissed_at="2026-12-27", submission_attempted=True,
                    launch_settings={"ema_len":"20","sl_ticks":8,"rr_ratio":1,"risk_value":1,"risk_mode":"percent"},
                    first_entry_plan={"entry":.75, "stop":.7508, "target":.748, "tick":.0001},
                    entry_plan={"entry":.751, "stop":.7518, "target":.749, "tick":.0001, "risk_settings":{}},
                    particular_overrides={"pattern":"range", "is_test_trade":False}, particular_version=2)
    registry.write_text(json.dumps([saved]),encoding="utf-8")
    monkeypatch.setattr(service,"APP_PROFILE","local")
    monkeypatch.setattr(service,"BOUNCE_TRADERS_PATH",registry)
    monkeypatch.setattr(service,"_load_trade_contexts",lambda:[])
    native=dict(type="Position", id="position-x", broker="Bybit",account="demo",category="linear",instrument="XRPUSDT",
                side="Sell",entry_price=.7511,stop_loss=.7519,take_profit=.7492,raw_refs={
                "order_ids_complete":True,"order_ids":["open-x"],"order_link_ids":{"open-x":LINK}})
    view=session_view(saved,tmp_path)
    enriched=service._enrich_open_item_with_trade_context(dict(native))
    assert service._open_item_context_warning(enriched) is None
    one,=publish_rows([view],[enriched])
    assert one["classification_target"]=="bounce-session:"+SID and one["classification_version"]==2
    assert (one["pattern"],one["is_test_trade"],one["ema"])==("range","No","20")
    assert (one["planned_entry_price"],one["entry_price"],one["planned_stop_price"],one["stop_loss"])==(.75,.7511,.7508,.7519)
    for patch in (dict(account="live"),dict(side="Buy"),dict(raw_refs=dict(native["raw_refs"],order_ids=["open-x","foreign"])),
                  dict(raw_refs=dict(native["raw_refs"],order_ids_complete=False)),
                  dict(raw_refs=dict(native["raw_refs"],order_link_ids={"open-x":"foreign"}))):
        row=dict(native,**patch)
        assert service._lookup_trade_context_for_open_item(row) is None
        assert not publish_rows([view],[row])[0].get("classification_target")
    fx = dict(view, id="oa-012345678901",broker="oanda",instrument="EUR_USD",category="forex",account_id="fx-1",
              trade_id="trade-fx")
    fx_row=dict(native, id="trade-fx",broker="OANDA",instrument="EUR_USD",category="forex",account_id="fx-1")
    assert publish_rows([fx],[dict(fx_row)])[0]["classification_target"]=="bounce-session:"+fx["id"]
    assert not publish_rows([fx],[dict(fx_row,account_id="fx-2")])[0].get("classification_target")


def test_current_esports_saved_resync_candidate(monkeypatch, tmp_path):
    import hashlib
    import json
    import os
    import shutil
    from pathlib import Path
    import pytest
    from openpyxl import load_workbook
    from test_open_orders_page import master_service as service
    from tools import master_journal_workbook as writer

    if os.getenv("LTT_JOB3_VERIFY") != "1":
        pytest.skip("Requires the private incident and current saved workbook")
    root = Path(__file__).resolve().parents[1]
    retained = root / ".codex-work/retained"
    source = retained / "bounce-particulars/current-source.xlsx"
    assert hashlib.sha256(source.read_bytes()).hexdigest() == "c1f220962b6cce865aa0bf12a16f52f749c5982415175b34593b77609b8131a7"
    rid = "bybit:demo:trade:ESPORTSUSDT:be3a5db4d31b74e1"
    sid = "bb-b7e08b9e9011"
    registry = tmp_path / "sessions.json"
    captured_binding = json.loads((retained/"bounce-particulars/archive-binding.json").read_bytes())
    saved = captured_binding["session"]
    assert saved["id"] == sid
    registry.write_text(json.dumps([saved]),encoding="utf-8")
    logdir = tmp_path / "bounce_trader_session_logs"
    logdir.mkdir()
    capture = json.loads((retained / "bounce-entry-offset/incident.json").read_bytes())
    (logdir/(sid+".log")).write_text(capture["log"],encoding="utf-8")
    claim = captured_binding["claim"]
    assert claim["row_id"] == rid
    monkeypatch.setattr(writer,"_load_trade_allocations",lambda:{"captured":claim})
    monkeypatch.setattr(writer,"_trade_allocation_state_path",lambda:tmp_path/"allocations.json")
    monkeypatch.setattr(service,"_load_trade_contexts",lambda:[])
    monkeypatch.setattr(service,"BOUNCE_TRADERS_PATH",registry)
    monkeypatch.setattr(service,"APP_PROFILE","local")
    monkeypatch.setenv("TRADING_JOURNAL_FOREX_ROOT",str(tmp_path/"FOREX"))
    monkeypatch.setenv("TRADING_JOURNAL_CRYPTO_ROOT",str(tmp_path/"CRYPTO"))
    path = tmp_path/"current.xlsx"
    shutil.copyfile(source,path)
    snapshot=writer.read_master_journal_source(path)
    original,=[r for r in snapshot["items"] if r["id"]==rid]
    recovered=service._backfill_trade_row_context_fields(original)
    assert recovered["raw_refs"]["bounce_session_id"]==sid
    snapshot["items"]=[recovered if r["id"]==rid else r for r in snapshot["items"]]
    result=writer.update_master_journal_workbook_data_only(path,snapshot,preserve_existing_layout=True,
            publish_recommendation_assets=False,_statistics_builder=service._compute_journal_stats_with_period_reports,
            _new_row_ids=set(),_stop_resync=True)
    assert result["ok"] and result["diagnostics"]["preservation_contract_verified"]
    candidate=Path(result["candidate_path"])
    assert writer.verify_saved_journal_workbook(candidate)["ok"]
    after,=[r for r in writer.read_master_journal_source(candidate)["items"] if r["id"]==rid]
    for key in ("id","trade_number","side","entry_price","exit_price","qty","net_profit","stop_loss","take_profit",
                "stop_loss_distance_pct","target_distance_pct","r_multiple","ema","timeframe","is_test_trade"):
        assert after[key]==original[key],key
    assert after["raw_refs"]["bounce_session_id"]==sid
    print("Verified current Resync candidate", candidate, hashlib.sha256(candidate.read_bytes()).hexdigest())
