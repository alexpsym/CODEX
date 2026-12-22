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
            reporter.publish("armed", order_id="native-1", indicator=.00762, trigger=.0077, submission_attempted=True,
                             confirmed_trigger=.0077, approach=dict(source="LastPrice", quote=.007701, indicator=.00762,
                                                                   desired=.0077, tick=.000001, distance=.000001))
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
  assert(lines[0].children.some(td=>td.textContent==='armed' && td.children.some(x=>x.textContent.includes('Confirmed 0.0077'))));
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
        equal = worker.entry_approach(expected, expected, expected, .000001, rising=direction == 1, source="LastPrice")
        assert worker.entry_wait_detail(equal, armed=False)
        approach_quote = Decimal(expected) + (Decimal(".000001") if direction == 2 else Decimal("-.000001"))
        gap = worker.entry_approach(approach_quote, expected, expected, .000001, rising=direction == 1, source="LastPrice")
        assert not worker.entry_wait_detail(gap, armed=False)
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
    _oanda_ema_approach(monkeypatch, "Buy", "1.10081", "1.10079", "1.10080")
    _oanda_ema_approach(monkeypatch, "Sell", "1.09920", "1.09922", "1.09921")


def _oanda_ema_approach(monkeypatch, side, eligible, crossed, expected):
    from datetime import datetime, timezone
    monkeypatch.setenv("BOUNCE_ENTRY_OFFSET_TICKS", "80")
    monkeypatch.setenv("BOUNCE_SESSION_ID", "oa-a1b2c3d4e5f6")
    monkeypatch.setenv("BOUNCE_SIDE", side)
    monkeypatch.setenv("BOUNCE_MIN_GAP_TICKS", "40")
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
    quote=[eligible]
    def transport(method, endpoint, **kw):
        if endpoint.endswith("/pricing"):
            return {"prices":[dict(instrument=worker.INSTRUMENT,tradeable=True,time=datetime.now(timezone.utc).isoformat(),
                                   asks=[{"price":quote[0] if side=="Buy" else "1.09945"}],
                                   bids=[{"price":"1.10056" if side=="Buy" else quote[0]}])]}
        if method=="POST":
            actions.append(kw["json_body"]["order"])
            return {"orderCreateTransaction":{"id":"native"}}
        return {"order":{"id":"native","instrument":worker.INSTRUMENT,"state":"FILLED","tradeOpenedID":"position-id"}}
    monkeypatch.setattr(worker,"_request",transport)
    monkeypatch.setattr(worker.time,"sleep",lambda _:None)
    worker.main()
    assert len(actions)==1 and actions[0]["price"]==expected and actions[0]["type"]=="LIMIT"
    quote[0]=crossed
    from shared.bounce_sessions import WorkerStatus
    with pytest.raises(worker.TriggerMoved):
        worker._place_pending_order(worker.INSTRUMENT,float(expected),reporter=WorkerStatus(worker.SESSION_ID))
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


def test_xrp_demo_worker_replays_clock_skew_and_polling(monkeypatch, tmp_path):
    import contextlib
    import json
    import time
    from types import SimpleNamespace

    bounce = _load_module("xrp_followup_bounce_app", ROOT/"bybit_trigger_bounce_trader/app.py")
    import atexit
    atexit.unregister(bounce._cleanup_process)
    config = dict(market="crypto", account_mode="demo", symbols="xrp", side="Buy", strategy="EMA",
                  interval="1", ema_len="9", entry_offset_ticks="3", risk_mode="percent", risk_pct="1", rr_ratio="1",
                  sl_ticks="12", min_gap_ticks="40", min_amend_ticks="1", trigger_by="LastPrice", category="linear")
    for index, poll in enumerate(("1", "2")):
        target = tmp_path/poll
        target.mkdir()
        for name, path in {"BOUNCE_TRADERS_PATH":target/"sessions.json","CONFIG_PATH":target/"config.json",
                           "SESSION_LOG_DIR":target/"logs"}.items():
            monkeypatch.setattr(bounce,name,path)
        monkeypatch.setattr(bounce,"_get_bybit_symbols_cached",lambda *_:["XRPUSDT"],raising=False)
        monkeypatch.setattr(bounce,"_fetch_bybit_symbols",lambda *_:["XRPUSDT"])
        next_proc = {"exit":None}
        def spawn(cmd, *, env, stdout, **kw):
            next_proc.update(env=env, output=stdout)
            return SimpleNamespace(poll=lambda:next_proc["exit"])
        monkeypatch.setattr(bounce,"subprocess",SimpleNamespace(Popen=spawn,STDOUT=-2))
        test_flag = "yes" if index == 0 else "no"
        with bounce.APP.test_client() as client:
            assert 'name="test_trade"' in client.get("/").get_data(as_text=True)
            response = client.post("/",data=dict(config,action="arm",poll_seconds=poll,test_trade=test_flag))
            assert response.status_code==200 and "ARM requested" in response.get_data(as_text=True)
            baseline = client.get("/status").json
            assert baseline["sessions"][0]["instrument"]=="XRPUSDT"
            assert baseline["sessions"][0]["is_test_trade"] is (index==0)
            assert json.loads(bounce.CONFIG_PATH.read_text())["poll_seconds"]==poll
            assert bounce._load_config()["test_trade"]==test_flag
            assert next_proc["env"]["BOUNCE_POLL_SECONDS"]==poll
            assert next_proc["env"]["BOUNCE_TEST_TRADE"]==test_flag
            for key in next_proc["env"]:
                if key.startswith(("BOUNCE_","BYBIT_")) or key=="EMA_LEN":
                    monkeypatch.setenv(key,next_proc["env"][key])
            monkeypatch.setenv("BYBIT_DEMO_API_KEY","fixture-demo")
            monkeypatch.setenv("BYBIT_DEMO_API_SECRET","fixture-secret")
            monkeypatch.setenv("BYBIT_API_KEY","fixture-demo")
            monkeypatch.setenv("BYBIT_API_SECRET","fixture-secret")
            worker = _load_module(f"xrp_followup_{poll}",bounce.BYBIT_WORKER_PATH)
            assert worker.MODE=="demo" and worker.EMA_LEN==9 and "BOUNCE_MIN_GAP_TICKS" not in next_proc["env"]
            clock = [1797931490.0]
            sleeps, requests, reads, quotes = [], [], [], []
            indicator = [.74502]
            def sleep(seconds):
                sleeps.append(seconds)
                clock[0]+=seconds
                indicator[0]=.74522
            monkeypatch.setattr(worker,"time",SimpleNamespace(time=lambda:clock[0],monotonic=lambda:clock[0],sleep=sleep))
            monkeypatch.setattr(worker,"cache_bybit_demo_tpsl_request",lambda **kw:None)
            def response(rows):
                body = dict(retCode=0,time=int((clock[0]+.8)*1000),result={"list":rows})
                return SimpleNamespace(ok=True,status_code=200,headers={},json=lambda:body,raise_for_status=lambda:None)
            from urllib.parse import urlsplit
            def get(url,**kw):
                part=urlsplit(url)
                assert part.netloc=="api-demo.bybit.com"
                clock[0]+=.02  # Deliberately account for processing/transport time.
                if part.path.endswith("instruments-info"):
                    return response([dict(symbol="XRPUSDT",priceFilter={"tickSize":"0.0001"},
                                          lotSizeFilter={"qtyStep":"0.1","minOrderQty":"1"})])
                if part.path.endswith("tickers"):
                    quotes.append(clock[0])
                    return response([dict(symbol="XRPUSDT",lastPrice="0.7505")])
                if part.path.endswith("kline"):
                    stamp = int(clock[0]//60)*60000
                    return response([[str(stamp-60000*i),"0.74","0.76","0.73",str(indicator[0]),"1"] for i in range(18)])
                if part.path.endswith("wallet-balance"):
                    return response([{"coin":[{"coin":"USDT","walletBalance":"1000"}]}])
                if part.path.endswith("/order/realtime"):
                    state = ("Untriggered","Triggered","Filled")[len(reads)]
                    reads.append(state)
                    return response([dict(symbol="XRPUSDT",orderId="xrp-native",orderLinkId=requests[0]["orderLinkId"],
                                          orderStatus=state,triggerPrice=requests[-1]["triggerPrice"])])
                if part.path.endswith("/position/list"):
                    return response([])
                pytest.fail(f"Unexpected read {part.path}")
            def post(url,*,data,**kw):
                part=urlsplit(url)
                assert part.netloc=="api-demo.bybit.com" and part.path in {"/v5/order/create","/v5/order/amend"}
                requests.append(json.loads(data))
                body = {"retCode":0,"result":{"orderId":"xrp-native"}}
                return SimpleNamespace(ok=True,status_code=200,headers={},json=lambda:body,raise_for_status=lambda:None)
            monkeypatch.setattr(worker,"session",SimpleNamespace(get=get,post=post))
            observed = []
            read_quote = worker._get_last_price
            def instrumented_quote(symbol):
                try:
                    return read_quote(symbol)
                except RuntimeError as exc:
                    observed.append(str(exc))
                    raise
            monkeypatch.setattr(worker,"_get_last_price",instrumented_quote)
            with contextlib.redirect_stdout(next_proc["output"]):
                worker.main()
            next_proc["exit"]=0
            activity = client.get("/status").json["activity"][0]
            assert activity["status"]=="filled", (activity,observed)
            assert activity["order_id"]=="xrp-native" and activity["is_test_trade"] is (index==0)
            assert requests[0]["triggerPrice"]=="0.7453" and requests[0]["triggerDirection"]==2
            assert requests[0]["orderType"]=="Market"
            assert requests[1]["triggerPrice"]=="0.7455" and requests[1]["orderId"]=="xrp-native"
            assert requests[0]["orderLinkId"]==requests[1]["orderLinkId"]
            assert len(requests)==2 and set(sleeps)=={float(poll)}
            assert quotes[-2]-quotes[0]>float(poll)


def test_xrp_sell_arms_without_legacy_gap(monkeypatch, tmp_path):
    _xrp_sell_automatic_approach(monkeypatch, tmp_path, fast_fill=False)


def test_xrp_sell_crosses_before_ack_without_duplicate(monkeypatch, tmp_path):
    _xrp_sell_automatic_approach(monkeypatch, tmp_path, fast_fill=True)


def _xrp_sell_automatic_approach(monkeypatch, tmp_path, *, fast_fill):
    import atexit
    import contextlib
    import json
    import time
    from types import SimpleNamespace
    from urllib.parse import urlsplit

    from shared.bounce_sessions import publish_rows

    bounce = _load_module("xrp_automatic_gap_app", ROOT / "bybit_trigger_bounce_trader/app.py")
    atexit.unregister(bounce._cleanup_process)
    monkeypatch.setattr(bounce, "BOUNCE_TRADERS_PATH", tmp_path / "registry.json")
    monkeypatch.setattr(bounce, "CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(bounce, "SESSION_LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(bounce, "_fetch_bybit_symbols", lambda *_: ["XRPUSDT"])
    saved = {
        "market": "crypto", "account_mode": "demo", "category": "linear", "test_trade": "yes",
        "symbols": "xrp", "side": "Sell", "strategy": "EMA", "interval": "1", "poll_seconds": "1",
        "ema_len": "20", "entry_offset_ticks": "2", "risk_mode": "percent", "risk_pct": "1",
        "rr_ratio": "1", "sl_ticks": "8", "min_gap_ticks": "40", "min_amend_ticks": "1",
        "trigger_by": "LastPrice",
    }
    bounce.CONFIG_PATH.write_text(json.dumps(saved), encoding="utf-8")
    monkeypatch.setenv("BOUNCE_MIN_GAP_TICKS", "40")
    process = {"exit": None}

    def spawn(_cmd, *, env, stdout, **_kw):
        process.update(env=env, output=stdout)
        return SimpleNamespace(poll=lambda: process["exit"])

    monkeypatch.setattr(bounce, "subprocess", SimpleNamespace(Popen=spawn, STDOUT=-2))
    with bounce.APP.test_client() as client:
        form = client.get("/").get_data(as_text=True)
        assert "ARM requested" in client.post("/", data=dict(saved, action="arm")).get_data(as_text=True)
        assert client.get("/status").json["sessions"][0]["status"] == "starting"
        for key, value in process["env"].items():
            if key.startswith(("BOUNCE_", "BYBIT_")) or key == "EMA_LEN":
                monkeypatch.setenv(key, value)
        for key, val in (("API_KEY", "fixture-demo"), ("API_SECRET", "fixture-secret")):
            monkeypatch.setenv(f"BYBIT_{key}", val)
            monkeypatch.setenv(f"BYBIT_DEMO_{key}", val)
        worker = _load_module("xrp_automatic_gap_worker", bounce.BYBIT_WORKER_PATH)
        assert (worker.MODE, worker.EMA_LEN, worker.POLL_SECONDS, worker.SL_TICKS) == ("demo", 20, 1, 8)

        # The submitted configuration is captured. These quote/candle sequences
        # are deterministic and stand in for the missing historical samples.
        quotes = [
            ("0.7474",), ("0.7468", "0.7470"), ("0.7468", "0.7468"), (),
            ("0.7468",), ("0.7468", "0.7468"), ("0.7468", "0.7468"), (),
        ]
        levels = {4: "0.74685", 5: "0.74735", 6: "0.74735"}
        cycle, quote_reads, clock = [0], [0], [time.time()]
        mutations, snapshots, waits = [], [], []

        def sleep(seconds):
            snapshot = client.get("/status").json["activity"][0]
            snapshots.append(snapshot)
            waits.append(seconds)
            clock[0] += seconds
            cycle[0] += 1
            quote_reads[0] = 0
            if cycle[0] >= 10:
                raise KeyboardInterrupt

        monkeypatch.setattr(worker, "time", SimpleNamespace(time=lambda: clock[0], monotonic=lambda: clock[0], sleep=sleep))
        monkeypatch.setattr(worker, "cache_bybit_demo_tpsl_request", lambda **_kw: None)

        def response(rows=(), *, code=0, result=None):
            body = dict(retCode=code, time=int((clock[0] + .811) * 1000),
                        result={"list": list(rows)} if result is None else result)
            return SimpleNamespace(ok=True, status_code=200, headers={}, json=lambda: body)

        def get(url, **kw):
            part = urlsplit(url)
            assert part.netloc == "api-demo.bybit.com"
            here = cycle[0]
            if part.path.endswith("instruments-info"):
                return response([dict(symbol="XRPUSDT", priceFilter={"tickSize": "0.0001"},
                                      lotSizeFilter={"qtyStep": "0.1", "minOrderQty": "1"})])
            if part.path.endswith("tickers"):
                samples = quotes[here] if here < len(quotes) else ()
                quote = samples[min(quote_reads[0], len(samples) - 1)] if samples else "0.7474"
                quote_reads[0] += 1
                return response([dict(symbol="XRPUSDT", lastPrice=quote, markPrice="0.749")])
            if part.path.endswith("kline"):
                stamp = int(clock[0] // 60) * 60000
                return response([[str(stamp - i * 60000), "0.74", "0.75", "0.73",
                                  levels.get(here, "0.7470713"), "1"] for i in range(32)])
            if part.path.endswith("wallet-balance"):
                return response([{"coin": [{"coin": "USDT", "walletBalance": "1000"}]}])
            if part.path.endswith(("/order/realtime", "/order/history")):
                if here == 3:
                    return response()
                status = "Filled" if fast_fill or here >= 9 else "Triggered" if here == 8 else "Untriggered"
                native_price = "0.7472" if here >= 8 else "0.7469"
                return response([dict(symbol="XRPUSDT", orderId="owned-xrp", orderLinkId=mutations[0][2]["orderLinkId"],
                                      orderStatus=status, triggerPrice=native_price)])
            if part.path.endswith("/position/list"):
                return response()
            pytest.fail(f"Unexpected broker read {part.path}")

        def post(url, *, data, **kw):
            part = urlsplit(url)
            assert part.netloc == "api-demo.bybit.com"
            mutations.append((cycle[0], part.path, json.loads(data)))
            if cycle[0] == 5:
                return response(code=110092)
            return response(result={"orderId": "owned-xrp"})

        monkeypatch.setattr(worker, "session", SimpleNamespace(get=get, post=post))
        with contextlib.redirect_stdout(process["output"]):
            worker.main()

        assert mutations, [row["detail"] for row in snapshots[:3]]
        assert "min_gap_ticks" not in bounce._load_config() and 'name="min_gap_ticks"' not in form
        assert "BOUNCE_MIN_GAP_TICKS" not in process["env"]
        assert saved["poll_seconds"] == bounce._load_config()["poll_seconds"] == "1"
        assert [c for c, _, _ in mutations] == ([2] if fast_fill else [2, 5, 6])
        create = mutations[0][2]
        assert (create["triggerPrice"], create["triggerDirection"], create["orderType"]) == ("0.7469", 1, "Market")
        assert create["triggerBy"] == "LastPrice" and create["stopLoss"] == "0.7477"
        assert snapshots[0]["status"] == snapshots[1]["status"] == "monitoring"
        assert "crossed before arming" in snapshots[0]["detail"] and "LastPrice 0.7474" in snapshots[0]["detail"]
        assert snapshots[1]["approach"]["quote"] == .7470 and "Final quote check" in snapshots[1]["detail"]
        waiting = publish_rows([snapshots[0]], [])[0]
        assert waiting["status"] == "Bounce waiting for a fresh approach" and waiting["order_price"] is None
        assert waiting["current_price"] == .7474 and waiting["is_test_trade"] == "Yes"
        assert snapshots[2]["status"] == snapshots[3]["status"] == "reconciling"
        assert snapshots[2].get("confirmed_trigger") is None
        if not fast_fill:
            assert snapshots[4]["status"] == "armed"
            assert snapshots[4]["approach"]["desired"] == .7467 and snapshots[4]["confirmed_trigger"] == .7469
            assert "Keeping the confirmed order" in snapshots[4]["detail"]
            assert snapshots[5]["status"] == "reconciling" and "Bybit rejected" in snapshots[5]["detail"]
            assert all(body["orderId"] == "owned-xrp" and body["orderLinkId"] == create["orderLinkId"]
                       for _, path, body in mutations[1:] if path == "/v5/order/amend")
            assert [body["triggerPrice"] for _, _, body in mutations[1:]] == ["0.7472", "0.7472"]
            assert snapshots[7]["confirmed_trigger"] == .7469 and "confirmed trigger price" in snapshots[7]["detail"]
            assert "Triggered" in snapshots[8]["detail"]
        process["exit"] = 0
        final = client.get("/status").json["activity"][0]
        assert final["status"] == "filled" and final["order_id"] == "owned-xrp" and final["is_test_trade"] is True
        assert set(waits) == {1.0}


def test_bybit_read_retry_is_bounded_and_submission_timeout_is_fenced(monkeypatch,capsys):
    from types import SimpleNamespace
    import json
    import time
    monkeypatch.setenv("BYBIT_API_KEY","fixture-key")
    monkeypatch.setenv("BYBIT_API_SECRET","fixture-secret")
    monkeypatch.setenv("BOUNCE_SESSION_ID","bb-a1b2c3d4e5f6")
    worker=_load_module("xrp_retry_worker",ROOT/"bybit_trigger_bounce_trader/bybit_trigger_bounce_trader.py")
    sleeps=[]
    monkeypatch.setattr(worker,"time",SimpleNamespace(time=time.time,monotonic=time.monotonic,sleep=sleeps.append))
    worker.POLL_SECONDS=1
    worker.RISK_MODE="fixed_qty"
    worker.DEFAULT_QTY="2"
    monkeypatch.setattr(worker,"_normalize_runtime_symbols",lambda _:["XRPUSDT"])
    monkeypatch.setattr(worker,"_get_instrument_filters",lambda _:worker.InstrumentFilters(.0001,1,1))
    monkeypatch.setattr(worker,"_desired_trigger_for_strategy",lambda *a:("Buy",2,.745))
    monkeypatch.setattr(worker,"STRATEGIES",["ema"])
    attempt=[]
    limit=SimpleNamespace(status_code=429,ok=False,headers={"Retry-After":"2"},json=lambda:{"retCode":10006})
    def quote(_):
        attempt.append("quote")
        if len(attempt)==1:
            worker._broker_json(limit,"/v5/market/tickers",read=True)
        return .7505
    monkeypatch.setattr(worker,"_get_last_price",quote)
    attempts=[]
    def post(*a,**k):
        attempts.append("POST")
        raise worker.requests.Timeout("sensitive raw request text")
    monkeypatch.setattr(worker,"session",SimpleNamespace(post=post))
    worker.main()
    log=capsys.readouterr().out
    assert sleeps==[2] and attempts==["POST"] and len(attempt)==3
    assert 'Retrying read only' in log and '"state": "uncertain"' in log
    assert "submission outcome unconfirmed" in log and "sensitive raw request text" not in log
    perms=SimpleNamespace(status_code=200,ok=True,headers={},json=lambda:{"retCode":10005,"retMsg":"credential detail"})
    monkeypatch.setattr(worker,"_get_last_price",lambda _:worker._broker_json(perms,"/v5/market/tickers",read=True))
    worker.main()
    log=capsys.readouterr().out
    assert sleeps==[2] and attempts==["POST"]
    assert '"state": "failed"' in log and "10005" in log and "credential detail" not in log
    def unavailable(_):
        raise ValueError("private bootstrap detail")

    monkeypatch.setattr(worker,"_normalize_runtime_symbols",unavailable)
    worker.main()
    log=capsys.readouterr().out
    assert "Startup failed (ValueError)" in log and "state=failed" in log
    assert "private bootstrap detail" not in log and attempts==["POST"]


def test_bounce_concurrent_workers_keep_independent_poll_and_order_scope(monkeypatch, tmp_path):
    import atexit
    from types import SimpleNamespace

    bounce = _load_module("bounce_concurrent_followup", ROOT / "bybit_trigger_bounce_trader/app.py")
    atexit.unregister(bounce._cleanup_process)
    monkeypatch.setattr(bounce, "BOUNCE_TRADERS_PATH", tmp_path / "sessions.json")
    monkeypatch.setattr(bounce, "CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(bounce, "SESSION_LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(bounce, "_fetch_bybit_symbols", lambda *_: ["XRPUSDT", "ADAUSDT"])
    launched = {}

    def spawn(_cmd, *, env, **_kwargs):
        launched[env["BOUNCE_SESSION_ID"]] = env
        return SimpleNamespace(poll=lambda: None)

    monkeypatch.setattr(bounce, "subprocess", SimpleNamespace(Popen=spawn, STDOUT=-2))
    with bounce.APP.test_client() as client:
        for symbol, poll, test in (("xrp", "1", "yes"), ("ada", "2", "no")):
            result = client.post("/", data={"action": "arm", "symbols": symbol, "poll_seconds": poll, "test_trade": test})
            assert "ARM requested" in result.get_data(as_text=True)
        sessions = {item["instrument"]: item for item in client.get("/status").json["sessions"]}
        assert set(sessions) == {"XRPUSDT", "ADAUSDT"}
        assert all(item["status"] == "starting" for item in sessions.values())
        for symbol, poll, test in (("XRPUSDT", "1", True), ("ADAUSDT", "2", False)):
            session = sessions[symbol]
            env = launched[session["id"]]
            assert session["is_test_trade"] is test
            assert env["BOUNCE_SYMBOLS"] == symbol and env["BOUNCE_POLL_SECONDS"] == poll
        assert len({item["order_link_id"] for item in sessions.values()}) == 2
        client.post("/", data={"action": "arm", "symbols": "xrp", "poll_seconds": "1", "test_trade": "no"})
        assert len(launched) == 2


def test_bounce_test_classification_flows_through_statement_and_workbook(monkeypatch,tmp_path):
    import contextlib
    import json
    from datetime import datetime, timezone
    from openpyxl import load_workbook
    from shared.bounce_sessions import WorkerStatus, publish_rows, session_view
    from test_open_orders_page import master_service as service
    from tools import master_journal_workbook as writer

    registry = tmp_path/"bounce-configured-sessions.json"
    logs = tmp_path/"bounce_trader_session_logs"
    logs.mkdir()
    monkeypatch.setattr(service,"APP_PROFILE","local")
    monkeypatch.setattr(service,"BOUNCE_TRADERS_PATH",registry)
    monkeypatch.setattr(service,"_load_trade_contexts",lambda:[])
    sessions=[]
    records=[]
    for i,(symbol,test) in enumerate([("XRPUSDT",True),("ADAUSDT",False),("ETHUSDT",False)]):
        sid=f"bb-{i+1:012x}"
        entry="entry-"+symbol
        session=dict(id=sid,broker="bybit",account="demo",instrument=symbol,category="linear",side="Buy",
                     lifecycle_version=1,status="starting",started_at=datetime.now(timezone.utc).isoformat(),
                     is_test_trade=test,order_link_id=f"bounce-link-{sid}")
        sessions.append(session)
        with (logs/(sid+".log")).open("w",encoding="utf-8") as stream, contextlib.redirect_stdout(stream):
            reporter=WorkerStatus(sid)
            reporter.publish("submitting",submission_attempted=True)
            reporter.publish("armed",order_id=entry)
            reporter.publish("filled")
        for leg,side in enumerate(("Buy","Sell")):
            records.append(dict(symbol=symbol,side=side,orderId=entry if not leg else "close-"+symbol,
                execId=f"{sid}-{leg}",execTime=1797931490000+(i*2+leg)*60000,execQty="5",
                execPrice="0.7505" if not leg else "0.7520",execFee="0",execType="Trade"))
    registry.write_text(json.dumps(sessions),encoding="utf-8")
    def imported():
        rows, blocked, _ = service._group_bybit_execution_history_rows_into_completed_trades(records,"demo","fixture.csv")
        assert not blocked
        return sorted(map(service._backfill_trade_row_context_fields,rows),key=lambda r:r["open_time"])
    rows=imported()
    assert [r["is_test_trade"] for r in rows]==[True,False,False]
    assert rows[0]["raw_refs"]["opening_order_ids"]==["entry-XRPUSDT"]
    assert rows[0]["raw_refs"]["bounce_session_id"]==sessions[0]["id"]
    assert imported()==rows  # Reload/re-import uses persisted session and stable execution IDs.
    for patch in ({"account":"Bybit Live"}, {"side":"Sell"}, {"account_id":"other"},
                  {"symbol":"SOLUSDT"}, {"category":"inverse"}):
        wrong = dict(rows[0], **patch)
        wrong.pop("is_test_trade")
        wrong["metrics"]={}
        assert not service._bounce_test_context_for_journal(wrong)
    assert service._bounce_test_context_for_journal(dict(
        rows[0], raw_refs=dict(rows[0]["raw_refs"], opening_order_ids=[])
    )) is None
    additional_opening = dict(records[0], orderId="different-opening", execId="another-opening")
    combined_close = dict(records[1], execQty="10")
    mixed, blocked, _ = service._group_bybit_execution_history_rows_into_completed_trades(
        [records[0], additional_opening, combined_close], "demo", "mixed.csv"
    )
    assert not blocked and len(mixed) == 1
    assert set(mixed[0]["raw_refs"]["opening_order_ids"]) == {"entry-XRPUSDT", "different-opening"}
    assert service._bounce_test_context_for_journal(mixed[0]) is None
    closed = dict(account_mode="demo", symbol="XRPUSDT", side="Buy", order_id="closing-order",
                  close_time=rows[0]["close_time"])
    linked = service._resolve_bybit_closed_pnl_trade_context(
        **closed, parent_order_link_id=sessions[0]["order_link_id"]
    )
    assert linked["is_test_trade"] is True and linked["bounce_session_id"] == sessions[0]["id"]
    assert service._resolve_bybit_closed_pnl_trade_context(
        **closed, order_link_id=sessions[0]["order_link_id"]
    ) is None
    corrected = dict(rows[0],is_test_trade=False,manual_overrides={"is_test_trade":False},manual_override_fields=["is_test_trade"])
    assert service._backfill_trade_row_context_fields(corrected)["is_test_trade"] is False
    promoted = dict(rows[1], is_test_trade=True, manual_overrides={"is_test_trade":True},
                    manual_override_fields=["is_test_trade"])
    assert service._backfill_trade_row_context_fields(promoted)["is_test_trade"] is True
    view=session_view(sessions[0],logs)
    result=publish_rows([view],[dict(broker="Bybit",account="demo",instrument="XRPUSDT",side="Buy",category="linear",
                   id="position",type="Position",raw_refs={"order_ids_complete":True,"order_ids":["entry-XRPUSDT"]})])
    assert result[0]["is_test_trade"]=="Yes"
    stats=service._compute_journal_stats(rows,[])
    assert stats["totals"]["trades"]==2
    assert stats["totals"]["test_trades"]==1

    fx=tmp_path/"charts"/"FOREX"
    crypto=tmp_path/"charts"/"CRYPTO"
    fx.mkdir(parents=True)
    crypto.mkdir()
    monkeypatch.setenv("TRADING_JOURNAL_FOREX_ROOT",str(fx))
    monkeypatch.setenv("TRADING_JOURNAL_CRYPTO_ROOT",str(crypto))
    monkeypatch.setattr(writer,"_trade_allocation_state_path",lambda:tmp_path/"allocations.json")
    writer._TRADE_FOLDER_INDEX_CACHE.clear()
    snapshot=dict(updated_at="2026-12-22T18:00:00Z",items=rows,balances=[],stats=stats)
    path=tmp_path/"bounce-fixture.xlsx"
    report=writer.assign_trade_numbers_and_create_folders(rows,forex_root=fx,crypto_root=crypto)
    # Render a disposable workbook with the shared journal builder. The separate
    # saved-package migrations require an existing authored workbook.
    assert writer._counter_build(snapshot,path,publish_recommendation_assets=False)["ok"]
    assignments={r["row_id"]:r["trade_number"] for r in report["assignments"]}
    assert assignments=={rows[1]["id"]:"C1",rows[2]["id"]:"C2"}
    folders={Path(assignment["folder"]) for assignment in report["assignments"]}
    assert folders==set((crypto/"2026").iterdir())
    assert all(folder.is_dir() for folder in folders)
    workbook=load_workbook(path)
    try:
        sheet=workbook[writer.TRADE_LOG_SHEET]
        columns=writer._trade_log_header_map(sheet)
        row_index={sheet.cell(i,columns["Row ID"]).value:i for i in range(4,sheet.max_row+1)}
        index=row_index[rows[0]["id"]]
        assert sheet.cell(index,columns["Trade Number"]).value in (None,"")
        assert writer._cell_fill_rgb(sheet.cell(index,1))=="EAF4FF"
        assert sheet.cell(index,columns["Test"]).value=="Yes"
    finally:
        workbook.close()
    reimport=imported()
    writer.apply_early_trade_folder_allocations(reimport)
    assert [r.get("trade_number") for r in reimport]==[None,"C1","C2"]
    replay=writer.assign_trade_numbers_and_create_folders(
        reimport,workbook_path=path,forex_root=fx,crypto_root=crypto,dry_run=True
    )
    assert replay["assigned_count"]==0 and replay["next_numbers"]["C"]==3
