import importlib.util
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def test_bybit_worker_stops_after_own_entry_triggers_without_another_entry(monkeypatch) -> None:
    monkeypatch.setenv("BYBIT_API_KEY", "test-key")
    monkeypatch.setenv("BYBIT_API_SECRET", "test-secret")
    worker = _load_module(
        "one_shot_bybit_worker",
        ROOT / "bybit_trigger_bounce_trader" / "bybit_trigger_bounce_trader.py",
    )
    worker._get_instrument_filters = lambda symbol: worker.InstrumentFilters(1.0, 1.0, 0.001)
    worker._get_last_price = lambda symbol: 103.0
    worker.cache_bybit_demo_tpsl_request = lambda **kwargs: None
    worker._get_open_position = lambda symbol: None
    mutations = []
    worker._signed_post = lambda path, body, timeout=10: mutations.append(path) or {"result": {"orderId": "own-order"}}
    order_id = worker._place_or_amend_conditional_market(
        symbol="BTCUSDT", side="Buy", qty="0.001", trigger_price=100.0,
        trigger_direction=2, tp=None, sl=None, order_link_id="own-link",
    )
    tracked = {"id": order_id, "link": "own-link", "strategy": "ema"}
    snapshots = iter([
        {"result": {"list": [{"orderId": order_id, "orderLinkId": "own-link", "orderStatus": "Untriggered", "cumExecQty": "0"}]}},
        {"result": {"list": [{"orderId": order_id, "orderLinkId": "own-link", "orderStatus": "Filled", "cumExecQty": "0.001"}]}},
    ])
    status_calls = []
    worker._signed_get = lambda path, params, timeout=10: status_calls.append(path) or next(snapshots)

    assert worker._advance_tracked_entry("BTCUSDT", tracked) == "armed"
    assert worker._place_or_amend_conditional_market(
        symbol="BTCUSDT", side="Buy", qty="0.001", trigger_price=99.0,
        trigger_direction=2, tp=None, sl=None, order_link_id="own-link", tracked_order_id=order_id,
    ) == order_id
    assert worker._advance_tracked_entry("BTCUSDT", tracked) == "filled"
    assert worker._advance_tracked_entry("BTCUSDT", tracked) == "filled"
    assert mutations == ["/v5/order/create", "/v5/order/amend"]
    assert status_calls == ["/v5/order/realtime", "/v5/order/realtime"]

    worker._signed_post = lambda path, body, timeout=10: mutations.append(path) or (_ for _ in ()).throw(RuntimeError("timeout"))
    with pytest.raises(RuntimeError, match="timeout"):
        worker._place_or_amend_conditional_market(
            symbol="BTCUSDT", side="Buy", qty="1", trigger_price=100.0,
            trigger_direction=2, tp=None, sl=None, order_link_id="own-link", tracked_order_id="own-order",
        )
    assert mutations[-1:] == ["/v5/order/amend"]
    assert mutations.count("/v5/order/create") == 1


def test_oanda_worker_stops_after_tracked_entry_triggers_without_replacement(monkeypatch) -> None:
    worker = _load_module(
        "one_shot_oanda_worker",
        ROOT / "bybit_trigger_bounce_trader" / "oanda_trigger_bounce_trader.py",
    )
    worker.POLL_SECONDS = 0
    worker._oanda_account_id = lambda: "fixture-demo"
    worker._tick_size = lambda instrument: 1.0
    triggers = iter([100.0, 101.0])
    worker._trigger_price = lambda instrument: next(triggers)
    worker.time.sleep = lambda seconds: None
    placed = []
    worker._place_pending_order = lambda instrument, trigger, **kwargs: placed.append((instrument, trigger)) or "own-order"
    worker._pending_orders = lambda instrument: (_ for _ in ()).throw(AssertionError("pendingOrders must not drive rearming"))
    worker._cancel_order = lambda order_id: {"orderCancelTransaction": {"id": "cancel"}}
    states = iter([
        ("armed", {"id": "own-order", "state": "PENDING", "price": "100"}),
        ("filled", {"id": "own-order", "state": "FILLED", "orderFillTransaction": {"id": "fill"}}),
    ])
    worker._tracked_order_state = lambda order_id: next(states)

    worker.main()

    assert placed == [(worker.INSTRUMENT, 100.0)]


def test_bounce_dashboard_mounted_shows_managed_worker(monkeypatch, tmp_path):
    from tools.run_ltt_regressions import NODE
    from shared.bounce_sessions import WorkerStatus

    bounce = _load_module("job2_bounce_dashboard_app", ROOT / "bybit_trigger_bounce_trader/app.py")
    import asyncio
    import contextlib
    import json
    import subprocess
    from types import SimpleNamespace
    from test_open_orders_page import master_service as service

    for name, path in {"BOUNCE_TRADERS_PATH": tmp_path / "registry.json", "CONFIG_PATH": tmp_path / "config.json",
                       "SESSION_LOG_DIR": tmp_path / "bounce_trader_session_logs"}.items():
        monkeypatch.setattr(bounce, name, path)
    launcher = {"exit": None}
    def spawn(cmd, *, stdout, env, **kwargs):
        assert cmd[-1] == str(bounce.BYBIT_WORKER_PATH)
        assert env["BYBIT_ENV"] == "demo" and env["BOUNCE_ENTRY_OFFSET_TICKS"] == "80"
        launcher.update(stdout=stdout, sid=env["BOUNCE_SESSION_ID"])
        return SimpleNamespace(poll=lambda: launcher["exit"], terminate=lambda: launcher.update(exit=0))
    monkeypatch.setattr(bounce, "subprocess", SimpleNamespace(Popen=spawn, STDOUT=subprocess.STDOUT))
    monkeypatch.setattr(bounce, "_normalize_symbols", lambda *_a, **_k: ["ESPORTSUSDT"])

    with bounce.APP.test_client() as client:
        form = client.get("/").get_data(as_text=True)
        assert 'name="entry_offset_ticks"' in form
        response = client.post("/", data={"action": "arm", "symbols": "ESPORTSUSDT", "entry_offset_ticks": "80"})
        assert "ARM requested" in response.get_data(as_text=True)
        assert client.get("/status").json["sessions"][0]["status"] == "starting"
        assert client.get("/status").json["running"] is False
        assert "already has" in client.post("/", data={"action":"arm","symbols":"ESPORTSUSDT","entry_offset_ticks":"80"}).get_data(as_text=True)
        reporter = WorkerStatus(launcher["sid"])
        with contextlib.redirect_stdout(launcher["stdout"]):
            reporter.publish("armed", order_id="native-1", indicator=.00762, trigger=.0077, submission_attempted=True)
        snapshot = client.get("/status").json
        assert snapshot["running"] and snapshot["running_count"] == 1
        monkeypatch.setattr(service, "APP_PROFILE", "local")
        monkeypatch.setattr(service.script_manager, "list_scripts", lambda: [{"name":"bybit_trigger_bounce_trader","running":True}])
        monkeypatch.setattr(service, "_compute_autostart_scripts", lambda: [])
        scripts = json.loads(asyncio.run(service.list_scripts()).body)
        assert any(x["name"]=="bounce-trader" and x["running"] for x in scripts)
        assert not any(x["name"]=="bybit_trigger_bounce_trader" for x in scripts)
        # Run the entire mounted dashboard script with the real /scripts and
        # ARM /status results, and a lightweight DOM/transport boundary.
        javascript = r"""
const assert=require('node:assert/strict'), fs=require('fs'),vm=require('vm');
const data=JSON.parse(fs.readFileSync(0,'utf8'));
function el(){return {style:{},dataset:{},children:[],appendChild(child){this.children.push(child);},
  addEventListener(){},querySelectorAll(){return [];}};}
const ids={}; for(const n of ['panel','status','body','empty'])ids['running-bounce-traders-'+n]=el();
const body=el();body.dataset.dashboardProfile='local';const requests=[];
const context={console, URL, Date, setInterval(){return 1;},clearInterval(){},
  document:{body,getElementById:n=>ids[n]||null,querySelectorAll:()=>[],createElement:el,addEventListener(){}},
  window:{addEventListener(){}}, fetch:async url=>{
    requests.push(url);
    const value=url==='/scripts'?data.scripts:data.snapshot;
    return {ok:true,text:async()=>JSON.stringify(value)};
  }};
vm.runInNewContext(data.script,context);
setImmediate(()=>{
  assert(requests.includes('/apps/bybit_trigger_bounce_trader/status'));
  const lines=ids['running-bounce-traders-body'].children;
  assert.equal(lines.length,1);
  assert(lines[0].children.some(td=>td.textContent==='ESPORTSUSDT'));
  assert(lines[0].children.some(td=>td.textContent==='armed'));
});
"""
        import os
        script = (ROOT / "render/static/dashboard.js").read_text(encoding="utf-8")
        if os.environ.get("BOUNCE_BASELINE_DASHBOARD") == "1":
            script = subprocess.check_output([r"C:\Program Files\Git\cmd\git.exe", "show",
                                               "1230bed:render/static/dashboard.js"], text=True)
        result = subprocess.run([str(NODE), "-e", javascript], input=json.dumps(dict(script=script, scripts=scripts, snapshot=snapshot)),
                                text=True, capture_output=True, timeout=15)
        # Close the simulated worker before reporting the browser assertion.
        launcher["exit"] = 0
        with contextlib.redirect_stdout(launcher["stdout"]):
            reporter.publish("filled")
        activity = client.get("/status").json
        assert activity["sessions"] == [] and activity["activity"][0]["status"] == "filled"
        assert result.returncode == 0, result.stderr


def test_bounce_arm_worker_exit_reports_failed(monkeypatch, tmp_path):
    from types import SimpleNamespace
    bounce = _load_module("job2_bounce_failed_app", ROOT / "bybit_trigger_bounce_trader/app.py")
    monkeypatch.setattr(bounce, "BOUNCE_TRADERS_PATH", tmp_path / "registry.json")
    monkeypatch.setattr(bounce, "CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(bounce, "SESSION_LOG_DIR", tmp_path)
    monkeypatch.setattr(bounce, "_normalize_symbols", lambda *_a, **_k: ["ESPORTSUSDT"])
    monkeypatch.setattr(bounce.subprocess, "Popen", lambda *_a, **_k: SimpleNamespace(poll=lambda: 1))
    with bounce.APP.test_client() as client:
        result = client.post("/", data={"action":"arm", "symbols":"ESPORTSUSDT"})
        assert "Started" not in result.get_data(as_text=True)
        payload = client.get("/status").json
        assert not payload["running"] and not payload["sessions"]
        assert payload["activity"][0]["status"] == "failed"


def test_bounce_ema_offset_reaches_conditional_request_and_survives_amend(monkeypatch):
    from decimal import Decimal
    import json

    monkeypatch.setenv("BYBIT_API_KEY", "test-key")
    monkeypatch.setenv("BYBIT_API_SECRET", "test-secret")
    for side, offset, expected, amended, compare, direction in [
        ("Buy", 80, "0.0077", "0.007702", .00785, 2),
        ("Sell", 80, "0.007541", "0.007543", .00735, 1),
        ("Buy", 0, "0.00762", "0.007622", .00785, 2),
    ]:
        monkeypatch.setenv("BYBIT_ENV", "demo")
        monkeypatch.setenv("BYBIT_DEMO_API_KEY", "test-key")
        monkeypatch.setenv("BYBIT_DEMO_API_SECRET", "test-secret")
        monkeypatch.setenv("BOUNCE_SESSION_ID", "bb-a1b2c3d4e5f6")
        monkeypatch.setenv("BOUNCE_ENTRY_OFFSET_TICKS", str(offset))
        monkeypatch.setenv("BOUNCE_SIDE", side)
        monkeypatch.setenv("BOUNCE_STRATEGIES", "ema")
        monkeypatch.setenv("BOUNCE_SL_TICKS", "250")
        monkeypatch.setenv("BOUNCE_RR_RATIO", "3")
        monkeypatch.setenv("BOUNCE_RISK_MODE", "fixed_qty")
        monkeypatch.setenv("BOUNCE_MIN_GAP_TICKS", "80")
        worker = _load_module(f"job2_ema_{side}{offset}", ROOT / "bybit_trigger_bounce_trader/bybit_trigger_bounce_trader.py")
        original_sleep = worker.time.sleep
        symbol = "ESPORTSUSDT"
        monkeypatch.setattr(worker, "_normalize_runtime_symbols", lambda _: [symbol])
        monkeypatch.setattr(worker, "_get_instrument_filters", lambda _: worker.InstrumentFilters(.000001, 1, 1))
        monkeypatch.setattr(worker, "DEFAULT_QTY", "11095")
        monkeypatch.setattr(worker, "_get_last_price", lambda _: compare)
        monkeypatch.setattr(worker, "_get_open_position", lambda _: None)
        monkeypatch.setattr(worker, "cache_bybit_demo_tpsl_request", lambda **_: None)
        levels = iter([.0076202, .0076224])
        monkeypatch.setattr(worker, "_get_klines", lambda _: [{"c": next_level}] * 15)
        requests = []
        active_trigger = [expected]
        def signed_post(path, body, **kwargs):
            requests.append((path, dict(body)))
            active_trigger[0] = body["triggerPrice"]
            return {"result": {"orderId":"owned"}}
        monkeypatch.setattr(worker, "_signed_post", signed_post)
        reads = iter(["Untriggered","Triggered","Filled"])
        def signed_get(path, params, **kwargs):
            return {"result":{"list":[dict(symbol=symbol,orderId="owned",orderLinkId=requests[0][1]["orderLinkId"],
                                           orderStatus=next(reads),triggerPrice=active_trigger[0])]}}
        monkeypatch.setattr(worker,"_signed_get",signed_get)
        steps = iter([.0076224, .0076224, .0076224])
        def sleep(_):
            nonlocal next_level
            next_level = next(steps)
        monkeypatch.setattr(worker.time,"sleep",sleep)
        next_level = next(levels)
        worker.main()
        monkeypatch.setattr(worker.time,"sleep",original_sleep)
        assert [path for path, _ in requests] == ["/v5/order/create","/v5/order/amend"]
        create, amend = (req for _, req in requests)
        assert (create["orderType"],create["triggerDirection"],create["triggerPrice"]) == ("Market",direction,expected)
        assert amend["triggerPrice"] == amended and amend["orderId"]=="owned"
        assert amend["orderLinkId"]==create["orderLinkId"]
        assert (create["qty"],amend["qty"]) == ("11095","11095")
        expected_sl = Decimal(expected) + (Decimal("-.000250") if side=="Buy" else Decimal(".000250"))
        assert Decimal(create["stopLoss"]) == expected_sl
        assert Decimal(amend["stopLoss"])-Decimal(create["stopLoss"]) == Decimal(amended)-Decimal(expected)
        assert not worker._gap_ok(float(expected),float(expected),.000001,direction)
        assert not worker._gap_ok(float(expected) + (.000079 if direction==2 else -.000079),float(expected),.000001,direction)
        worker.MIN_AMEND_TICKS=3
        assert not worker._should_amend(f"{symbol}:ema",float(amended)+.000002,.000001)


def test_bounce_open_orders_keeps_native_identity_across_fill(monkeypatch, tmp_path):
    from test_open_orders_page import master_service as service
    from shared.bounce_sessions import WorkerStatus
    from datetime import datetime, timezone
    import contextlib
    import json

    sid = "bb-a1b2c3d4e5f6"
    logs = tmp_path/"bounce_trader_session_logs"
    logs.mkdir()
    registry = tmp_path/"registry.json"
    registry.write_text(json.dumps([dict(id=sid, broker="bybit", account="demo", category="linear", instrument="ESPORTSUSDT",
                                         side="Buy", status="starting", order_link_id="owned-link",
                                         started_at=datetime.now(timezone.utc).isoformat())]))
    monkeypatch.setattr(service,"APP_PROFILE","local")
    monkeypatch.setattr(service,"BOUNCE_TRADERS_PATH",registry)
    monkeypatch.setattr(service,"_trendline_dashboard_rows",lambda rows:rows)
    monkeypatch.setattr(service,"_enrich_price_edit",lambda row:None)
    monkeypatch.setattr(service,"_load_pending_webhooks",lambda:[])
    base = dict(broker="Bybit", account="demo", category="linear", instrument="ESPORTSUSDT", side="Buy")
    unrelated = dict(base,id="other-live",account="live",type="Order",status="Untriggered",order_link_id="owned-link")
    own = dict(base,id="native-1",type="Order",status="Untriggered",order_link_id="owned-link")
    position = dict(base,id="current-position",type="Position",status="OPEN",
                    raw_refs={"order_ids_complete":True,"order_ids":["native-1"]})
    def publish(*rows):
        return service._open_orders_payload([dict(r) for r in rows],[],[],0)["items"]
    def tracker(rows):
        found = [r for r in rows if r.get("bounce_session_id")==sid]
        assert len(found)==1
        return found[0]
    initial=tracker(publish(unrelated))
    assert initial["type"]=="Bounce"
    reporter=WorkerStatus(sid)
    with (logs/(sid+".log")).open("w") as stream, contextlib.redirect_stdout(stream):
        reporter.publish("armed",order_id="native-1",trigger=.0077,submission_attempted=True)
        rows=publish(unrelated,own)
        broker=tracker(rows)
        assert len(rows)==2 and broker["id"]=="native-1" and broker["display_id"]==initial["display_id"]
        assert broker["status"]=="Untriggered"
        reporter.publish("filled")
        rows=publish(unrelated,own,position)
        filled=tracker(rows)
        assert len(rows)==2 and filled["id"]=="current-position" and filled["display_id"]==initial["display_id"]


def test_bounce_oanda_uses_native_ema_points_without_chasing(monkeypatch):
    from datetime import datetime, timezone
    monkeypatch.setenv("BOUNCE_ENTRY_OFFSET_TICKS", "80")
    monkeypatch.setenv("BOUNCE_SESSION_ID", "oa-a1b2c3d4e5f6")
    monkeypatch.setenv("BOUNCE_SIDE", "Buy")
    monkeypatch.setenv("BOUNCE_STRATEGIES", "ema")
    worker = _load_module("job2_fx_offset", ROOT/"bybit_trigger_bounce_trader/oanda_trigger_bounce_trader.py")
    monkeypatch.setattr(worker,"_oanda_account_id",lambda:"demo")
    monkeypatch.setattr(worker,"_tick_size",lambda _: .00001)
    monkeypatch.setattr(worker,"_trigger_price",lambda _: 1.100004)
    monkeypatch.setattr(worker,"STRATEGY","ema")
    monkeypatch.setattr(worker,"DEFAULT_QTY",1000)
    monkeypatch.setattr(worker,"RISK_MODE","fixed_qty")
    monkeypatch.setattr(worker.oanda_api,"get_instrument_details",lambda *a,**k:dict(displayPrecision=5,tradeUnitsPrecision=0,
        minimumTradeSize="1",maximumOrderUnits="100000",maximumPositionSize="100000"))
    actions=[]
    quote=["1.10200"]
    def transport(method, endpoint, **kw):
        if endpoint.endswith("/pricing"):
            return {"prices":[dict(instrument=worker.INSTRUMENT,tradeable=True,time=datetime.now(timezone.utc).isoformat(),
                                   asks=[{"price":quote[0]}],bids=[{"price":"1.1019"}])]}
        if method=="POST":
            actions.append(kw["json_body"]["order"])
            return {"orderCreateTransaction":{"id":"native"}}
        return {"order":{"id":"native","instrument":worker.INSTRUMENT,"state":"FILLED","tradeOpenedID":"position-id"}}
    monkeypatch.setattr(worker,"_request",transport)
    monkeypatch.setattr(worker.time,"sleep",lambda _:None)
    worker.main()
    assert len(actions)==1 and actions[0]["price"]=="1.10080" and actions[0]["type"]=="LIMIT"
    quote[0]="1.10079"
    from shared.bounce_sessions import WorkerStatus
    with pytest.raises(worker.TriggerMoved):
        worker._place_pending_order(worker.INSTRUMENT,1.1008,reporter=WorkerStatus(worker.SESSION_ID))
    assert len(actions)==1


def test_bounce_uses_trigger_source_and_reconciles_delayed_order(monkeypatch):
    import time
    monkeypatch.setenv("BYBIT_API_KEY", "test-key")
    monkeypatch.setenv("BYBIT_API_SECRET", "test-secret")
    worker = _load_module("job2_bybit_selected_source", ROOT/"bybit_trigger_bounce_trader/bybit_trigger_bounce_trader.py")
    worker.TRIGGER_BY="MarkPrice"
    symbol="ESPORTSUSDT"
    quote=dict(time=int(time.time()*1000),result={"list":[dict(symbol=symbol,lastPrice="0.00768",markPrice="0.00788")]})
    monkeypatch.setattr(worker,"_public_get",lambda *a,**k:quote)
    assert worker._get_last_price(symbol)==.00788
    quote["time"]-=60000
    with pytest.raises(RuntimeError,match="Stale MarkPrice"):
        worker._get_last_price(symbol)
    monkeypatch.setattr(worker,"_get_open_position",lambda _:None)
    seen=[]
    snapshots=iter([[],[],[dict(symbol=symbol,orderId="foreign",orderLinkId="same",orderStatus="Filled")],[],
                    [dict(symbol=symbol,orderId="owned",orderLinkId="same",orderStatus="Untriggered")],
                    [dict(symbol=symbol,orderId="owned",orderLinkId="same",orderStatus="Triggered")],
                    [dict(symbol=symbol,orderId="owned",orderLinkId="same",orderStatus="Filled")]])
    def get(endpoint,*a,**k):
        seen.append(endpoint)
        return {"result":{"list":next(snapshots)}}
    monkeypatch.setattr(worker,"_signed_get",get)
    monkeypatch.setattr(worker,"_signed_post",lambda *a,**k:pytest.fail("Reconciliation cannot submit"))
    record={"id":"owned","link":"same"}
    assert [worker._advance_tracked_entry(symbol,record) for _ in range(6)]==["wait","wait","armed","wait","filled","filled"]
    assert seen.count("/v5/order/history")==2


def test_bounce_legacy_and_stale_workers_never_claim_a_new_order(tmp_path):
    import time
    from datetime import datetime, timezone
    from shared.bounce_sessions import session_view
    sid="bb-a1b2c3d4e5f6"
    session=dict(id=sid, status="running", running=True, started_at=datetime.now(timezone.utc).isoformat())
    path=tmp_path/(sid+".log")
    path.write_text("[CREATE] ESPORTSUSDT legacy-link side=Buy trigger=0.00762 qty=11095\n")
    unresolved=session_view(session,tmp_path)
    assert unresolved["status"]=="uncertain" and not unresolved["running"] and unresolved["submission_attempted"]
    with path.open("a") as stream:
        stream.write(f"[ONE_SHOT_TERMINAL] broker=bybit instrument=ESPORTSUSDT session={sid} order=actual state=triggered\n")
    ended=session_view(session,tmp_path)
    assert ended["status"]=="triggered" and ended["order_id"]=="actual"
    import json
    now=time.time()
    path.write_text("[BOUNCE_STATE] "+json.dumps(dict(session=sid, at=now-200,state="armed",order_id="actual",
                                                         submission_attempted=True))+"\n")
    assert session_view(dict(session,status="starting"),tmp_path,now=now)["status"]=="uncertain"


def test_triggered_without_fill_keeps_arm_fenced_after_worker_exit(monkeypatch,tmp_path):
    from types import SimpleNamespace
    import contextlib
    from shared.bounce_sessions import WorkerStatus
    bounce = _load_module("job2_triggered_fence", ROOT/"bybit_trigger_bounce_trader/app.py")
    monkeypatch.setattr(bounce,"BOUNCE_TRADERS_PATH",tmp_path/"registry.json")
    monkeypatch.setattr(bounce,"SESSION_LOG_DIR",tmp_path)
    launched=[]
    child=SimpleNamespace(returncode=None)
    child.poll=lambda:child.returncode
    def launch(*args,**kwargs):
        launched.append(kwargs)
        return child
    monkeypatch.setattr(bounce,"subprocess",SimpleNamespace(Popen=launch,STDOUT=-2))
    config=dict(bounce.DEFAULT_CONFIG,symbols="ESPORTSUSDT")
    sid=bounce._start_bybit_session(config,"ESPORTSUSDT")
    with contextlib.redirect_stdout(launched[0]["stdout"]):
        WorkerStatus(sid).publish("triggered",submission_attempted=True,order_id="owned")
    child.returncode=0
    with pytest.raises(RuntimeError,match="unresolved"):
        bounce._start_bybit_session(config,"ESPORTSUSDT")
    assert len(launched)==1

    # Old app stamped a plain stopped row on exit, without durable ownership fields.
    import json
    rows = json.loads(bounce.BOUNCE_TRADERS_PATH.read_text())
    row = rows[0]
    for field in ("lifecycle_version", "submission_attempted", "order_id"):
        row.pop(field, None)
    row.update(status="stopped", running=False)
    bounce.BOUNCE_TRADERS_PATH.write_text(json.dumps(rows))
    (tmp_path/(sid+".log")).write_text(
        f"[CREATE] ESPORTSUSDT legacy-link side=Buy trigger=0.007620 qty=11095\n"
        f"[ONE_SHOT_TERMINAL] broker=bybit instrument=ESPORTSUSDT session={sid} order=owned state=triggered\n")
    with pytest.raises(RuntimeError,match="unresolved"):
        bounce._start_bybit_session(config,"ESPORTSUSDT")
    assert len(launched)==1
