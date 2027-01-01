import asyncio
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
SPEC = importlib.util.spec_from_file_location("render_master_service_open_orders", ROOT / "render" / "master_service.py")
master_service = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
sys.modules[SPEC.name] = master_service
SPEC.loader.exec_module(master_service)


def _load_master_service(module_name: str, profile: str):
    old_profile = os.environ.get("APP_PROFILE")
    try:
        os.environ["APP_PROFILE"] = profile
        spec = importlib.util.spec_from_file_location(module_name, ROOT / "render" / "master_service.py")
        module = importlib.util.module_from_spec(spec)
        assert spec and spec.loader
        sys.modules[module_name] = module
        spec.loader.exec_module(module)
        return module
    finally:
        if old_profile is None:
            os.environ.pop("APP_PROFILE", None)
        else:
            os.environ["APP_PROFILE"] = old_profile


def test_scripts_listing_excludes_open_orders_button() -> None:
    payload = json.loads(asyncio.run(master_service.list_scripts()).body.decode("utf-8"))
    row = next((item for item in payload if item.get("name") == "open-orders"), None)
    assert row is None


@pytest.fixture(scope="module")
def _pepperstone_tracker_payloads(tmp_path_factory):
    import threading
    service = master_service
    path = tmp_path_factory.mktemp("pepperstone") / "contexts.json"
    with pytest.MonkeyPatch.context() as patch:
        for name, value in {
            "APP_PROFILE": "local", "TRADE_CONTEXTS_PATH": path,
            "_TRADE_CONTEXTS_CACHE": {}, "_TRADE_CONTEXTS_LOCK": threading.RLock(),
            "_OPEN_ORDERS_CACHE": {"version": 100, "payload": None},
            "_OPEN_ORDERS_SERVICES": {}, "_OPEN_ORDERS_LAST_GOOD_ITEMS": {},
            "_PEPPERSTONE_QUOTE_SNAPSHOTS": {}, "_PRICE_TARGETS": {}, "_PRICE_CONFIRMED": {},
            "_load_pending_webhooks": lambda: [], "_load_bounce_traders": lambda: [],
            "_schedule_dropbox_upload_state_backup": lambda: None,
            "_open_orders_configuration": lambda: ([], "pepperstone-fixture"),
        }.items():
            patch.setattr(service, name, value)
        patch.setattr(service.script_manager, "get", lambda name: type("Stopped", (), {"is_running": False})())
        async def forbidden(*args, **kwargs):
            raise AssertionError("No external access in tracker fixture")
        patch.setattr(service.httpx.AsyncClient, "request", forbidden)
        async def scenario():
            gate = asyncio.Event()
            broker = {"broker": "OANDA", "account": "demo", "category": "forex", "instrument": "EUR_USD",
                      "side": "Buy", "type": "Order", "id": "broker-order", "size": "100",
                      "order_price": "1.1", "status": "Pending"}
            def start(job):
                async def existing():
                    return {"items": [broker], "errors": []}
                async def unavailable():
                    await gate.wait()
                    return {"items": [], "errors": [{"message": "Fixture broker unavailable", "failure_kind": "authentication_or_permission"}],
                            "warnings": [{"message": "Fixture coverage warning"}]}
                job.add("oanda-fixture", {"broker": "OANDA", "account": "demo", "category": "forex", "source_type": "orders"}, existing)
                job.add("bybit-fixture", {"broker": "Bybit", "account": "demo", "category": "linear", "source_type": "orders"}, unavailable)
                job.publish()
            patch.setattr(service._OpenOrdersJob, "start", start)
            async def snapshot():
                return json.loads((await service.list_open_orders()).body)
            try:
                await snapshot()
                await asyncio.sleep(0)
                before = await snapshot()
                base = {"calculation_context_id": "shared-id", "broker": "pepperstone", "account": "demo", "category": "forex",
                        "asset": "fx", "instrument": "GBP_USD", "side": "buy", "order_type": "limit", "status": "QUOTED",
                        "local_tracking": True, "local_tracking_kind": "pepperstone_calculator", "planned_entry_price": "1.2",
                        "planned_stop_price": "1.1", "planned_target_price": "1.4", "quantity": "1000", "planned_quantity_estimate": "1000",
                        "stop_loss_ticks": "100", "take_profit_ticks": "200", "target_mode": "ticks", "risk_mode": "fixed_aud", "risk_value": "10",
                        "calculator_distance_tick_size": "0.001", "chart_tick_size": "0.001", "original_stop_distance": "0.1", "original_target_distance": "0.2",
                        "timeframe": "5m", "is_test_trade": True, "setup": "Pullback", "pattern": "range", "ema": "9", "vwap": "Yes",
                        "aths_atls": "All-Time High", "round_number": "Yes"}
                for ctx in (base, base, dict(base, account="live", order_type="market"),
                            dict(base, calculation_context_id="distinct", order_type="market"),
                            dict(base, calculation_context_id="historical", local_tracking=False)):
                    service._upsert_calculator_trade_context(ctx)
                # The normal version endpoint publishes the new generation, without a manual force refresh.
                version = json.loads((await service.open_orders_version()).body)
                waiting = await snapshot()
                assert version["version"] > before["version"]
                assert waiting["pending"] and len([r for r in waiting["items"] if r.get("local_tracking")]) == 3
                gate.set()
                job = service._OPEN_ORDERS_SERVICES[asyncio.get_running_loop()].job
                await _open_orders_eventually(lambda: all(source["task"] is None for source in job.sources.values()))
                failed = await snapshot()
                persisted = path.read_bytes()
                await service._shutdown_open_orders_jobs()
                service._TRADE_CONTEXTS_CACHE.clear()
                service._PEPPERSTONE_QUOTE_SNAPSHOTS.clear()
                service._OPEN_ORDERS_CACHE.update(payload=None)
                await snapshot()
                job = service._OPEN_ORDERS_SERVICES[asyncio.get_running_loop()].job
                await _open_orders_eventually(lambda: all(source["task"] is None for source in job.sources.values()))
                reloaded = await snapshot()
                assert path.read_bytes() == persisted
                return before, waiting, failed, reloaded
            finally:
                await service._shutdown_open_orders_jobs()
        yield asyncio.run(asyncio.wait_for(scenario(), 15))


def test_pepperstone_local_tracker_rows_survive_reload_without_broker_data(_pepperstone_tracker_payloads):
    before, waiting, failed, reloaded = _pepperstone_tracker_payloads
    identities = None
    for payload in (waiting, failed, reloaded):
        rows = [row for row in payload["items"] if row.get("local_tracking")]
        assert len(rows) == 3
        current = {row["id"] for row in rows}
        assert len(current) == 3
        if identities is not None:
            assert current == identities
        identities = current
        for row in rows:
            assert row["current_price"] is None and row["actual_pnl"] is None
            assert row["execution_verified"] is False and row["quantity_is_estimate"] is True
            assert row["risk_mode_display"] == "Fixed AUD" and row["risk_value_display"] == "AUD 10"
            assert row["timeframe"] == "5MIN" and row["is_test_trade"] == "Yes"
            assert row["setup"] == "Pullback" and row["pattern"] == "Range"
            assert row["original_stop_distance"] == "0.1" and row["chart_tick_size"] == "0.001"
            if row["order_type"] == "Market":
                assert row["status"] == "Awaiting MT5 fill price" and row["execution_price"] is None and row["entry_price"] is None
            else:
                assert row["entry_price"] == "1.2" and "execution unverified" in row["status"]
        assert not payload["core_complete"]
        assert payload["source_counts"]["live_broker_positions"] == 0
        assert payload["source_counts"]["live_broker_orders"] <= 1
    assert failed["errors"] and failed["warnings"] and reloaded["errors"]
    assert reloaded["source_counts"]["live_broker_orders"] == 1
    assert any(row["id"] == "broker-order" for row in reloaded["items"])


def test_pepperstone_local_tracker_rows_never_route_broker_actions(monkeypatch, tmp_path):
    service = master_service
    monkeypatch.setattr(service, "APP_PROFILE", "local")
    monkeypatch.setattr(service, "_PRICE_OPERATIONS_PATH", tmp_path / "operations.json")
    monkeypatch.setattr(service, "_PRICE_LOCKS", {})
    calls = []
    async def forbidden(*args, **kwargs):
        calls.append("broker")
        raise AssertionError("broker route reached")
    for name in ("_cancel_bybit_order", "_close_bybit_position", "_cancel_oanda_order", "_close_oanda_trade", "_fetch_oanda_json", "_bybit_signed_post", "_price_read", "calculator_pepperstone_set"):
        if hasattr(service, name):
            monkeypatch.setattr(service, name, forbidden)
    def forbidden_credentials(*args, **kwargs):
        calls.append("credentials")
        raise AssertionError("credentials route reached")
    monkeypatch.setattr(service, "_get_oanda_config", forbidden_credentials)
    monkeypatch.setattr(service, "resolve_bybit_credentials_for", forbidden_credentials)
    async def scenario():
        for broker in ("pepperstone", "Pepperstone"):
            for kind in ("order", "position", "trade"):
                row = {"broker": broker, "account": "demo", "category": "forex", "type": kind, "id": "x"}
                with pytest.raises(service.HTTPException) as error:
                    await service.close_open_order(row)
                assert error.value.status_code == 400 and "do not support broker actions" in error.value.detail
                with pytest.raises(ValueError, match="do not support broker actions"):
                    await service._verify_open_order_action(row)
        # Even a server target with erroneously advertised editable fields must fail closed.
        monkeypatch.setattr(service, "_PRICE_TARGETS", {"local-target": {"broker": "Pepperstone", "local_tracking": True, "price_edit": {"fields": ["entry"]}}})
        with pytest.raises(service.HTTPException) as error:
            await service.amend_open_order({"operation_id": "pepperstone-test-operation", "target": "local-target", "field": "entry", "mode": "price", "value": "1.2", "base": {}})
        assert error.value.status_code == 400 and "do not support broker actions" in error.value.detail
    asyncio.run(asyncio.wait_for(scenario(), 5))
    assert calls == [] and not service._PRICE_OPERATIONS_PATH.exists()


def test_pepperstone_local_tracker_rows_render_and_refresh(_pepperstone_tracker_payloads):
    node = shutil.which("node")
    assert node
    headers = re.findall(r"<th>(.*?)</th>", master_service.OPEN_ORDERS_TEMPLATE)
    harness = r'''
const fs=require('fs'),assert=require('assert');
class Element {
  constructor(tag=''){this.tag=tag;this.children=[];this.parentNode=null;this.style={};this._text='';this.dataset={};this.handlers={};}
  set textContent(v){this.innerHTML='';this._text=String(v);}
  get textContent(){return this._text+this.children.map(c=>c.textContent).join('');}
  set innerHTML(v){this.children.forEach(c=>c.parentNode=null);this.children=[];this._text=String(v);}
  appendChild(c){this.insertBefore(c,null);return c;}
  insertBefore(c,b){if(c===b)return;if(c.parentNode)c.remove();const i=b?this.children.indexOf(b):this.children.length;this.children.splice(i,0,c);c.parentNode=this;}
  remove(){if(this.parentNode){const p=this.parentNode;p.children.splice(p.children.indexOf(this),1);this.parentNode=null;}}
  addEventListener(e,f){this.handlers[e]=f;} setAttribute(k,v){this[k]=v;} querySelector(){return null;}
}
const {payloads,headers}=JSON.parse(fs.readFileSync(0,'utf8'));let current=payloads[0];
const tbody=new Element('tbody'),table=new Element('table');table.querySelector=()=>tbody;
const elements={'open-orders-table':table};for(const id of ['open-orders-status','open-orders-empty','refresh-btn','open-orders-errors','open-orders-warnings'])elements[id]=new Element();
global.window={__OPEN_ORDERS_TESTING__:true,addEventListener(){}};
global.document={hidden:false,getElementById:id=>elements[id]||null,createElement:t=>new Element(t),addEventListener(){}};
global.BroadcastChannel=undefined;global.setInterval=()=>1;global.clearInterval=()=>{};
const requests=[];global.fetch=async(url,opts={})=>{assert(!opts.method||opts.method==='GET');requests.push(url);return {ok:true,text:async()=>JSON.stringify(url.includes('/version')?{version:current.version,progress_revision:current.progress_revision}:current)};};
eval(fs.readFileSync(process.argv[1],'utf8'));
const walk=e=>[e,...e.children.flatMap(walk)];
const cell=(row,label)=>row.children[headers.indexOf(label)];
const flush=async()=>{for(let i=0;i<5;i++)await new Promise(resolve=>setImmediate(resolve));};
(async()=>{
  await flush();assert(tbody.children.length<=1);
  for(const next of payloads.slice(1)){
    current=next;await window.__openOrdersTestHooks.pollVersion();await flush();
    assert.strictEqual(tbody.children.length,current.items.length);
    for(const row of tbody.children){
      assert.strictEqual(row.children.length,headers.length);
      if(!cell(row,'Broker / Venue').textContent.includes('Pepperstone'))continue;
      assert(cell(row,'Broker / Venue').textContent.includes('local MT5'));
      assert(cell(row,'Size').textContent.includes('(est.)'));
      assert.strictEqual(cell(row,'Planned Entry').textContent,'1.2');
      assert.strictEqual(cell(row,'Risk Value').textContent,'AUD 10');
      assert.strictEqual(cell(row,'Timeframe').textContent,'5MIN');
      assert.strictEqual(cell(row,'Setup').textContent,'Pullback');
      assert.strictEqual(cell(row,'Current / Trigger').textContent,'OANDA price unavailable');
      assert(cell(row,'Current / Trigger')['aria-label'].includes('Approximate OANDA midpoint; Pepperstone prices may differ.'));
      assert(cell(row,'Stop Loss').textContent.includes('(planned)'));
      assert(cell(row,'Take Profit').textContent.includes('(planned)'));
      const market=cell(row,'Order Type').textContent==='Market';
      assert(cell(row,'Entry / Order').textContent.includes(market?'Unknown (awaiting MT5 fill)':'1.2 (planned)'));
      assert.strictEqual(walk(cell(row,'Entry / Order')).some(e=>e.tag==='button'&&e.textContent==='Record MT5 fill'),market);
      if(market)assert.strictEqual(cell(row,'Status').textContent,'Awaiting MT5 fill price');
      assert(!walk(row).some(e=>e.tag==='button'&&['Close','Cancel','Amend','\u270e'].includes(e.textContent)));
    }
  }
  assert(requests.includes('/api/open-orders/version'));assert(!requests.some(url=>url.includes('force=1')));
  assert(tbody.children.some(row=>cell(row,'Broker / Venue').textContent==='OANDA'));
  console.log('Pepperstone rendering, column alignment and automatic version/progress refresh passed');
})().catch(e=>{console.error(e);process.exit(1);});
'''
    result = subprocess.run([node, "-e", harness, str(ROOT / "render/static/open_orders.js")],
        input=json.dumps({"payloads": _pepperstone_tracker_payloads, "headers": headers}),
        capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.fixture
def _pepperstone_removal_state(monkeypatch, tmp_path):
    import threading
    service = master_service
    calls = []
    for name, value in {
        "APP_PROFILE": "local", "TRADE_CONTEXTS_PATH": tmp_path / "contexts.json",
        "_TRADE_CONTEXTS_CACHE": {}, "_TRADE_CONTEXTS_LOCK": threading.RLock(),
        "_OPEN_ORDERS_CACHE": {"version": 300, "payload": None}, "_OPEN_ORDERS_SERVICES": {},
        "_OPEN_ORDERS_LAST_GOOD_ITEMS": {}, "_PEPPERSTONE_QUOTE_SNAPSHOTS": {},
        "_load_pending_webhooks": lambda: [], "_load_bounce_traders": lambda: [],
        "_schedule_dropbox_upload_state_backup": lambda: None,
        "_open_orders_configuration": lambda: ([], "local-removal-fixture"),
    }.items():
        monkeypatch.setattr(service, name, value)
    monkeypatch.setattr(service.script_manager, "get", lambda name: type("Stopped", (), {"is_running": False})())
    def forbidden(*args, **kwargs):
        calls.append("forbidden")
        raise AssertionError("Removal must not contact brokers or execute/export")
    for name in ("_get_oanda_config", "resolve_bybit_credentials_for", "_fetch_oanda_json",
                 "_bybit_signed_get", "_bybit_signed_post", "_cancel_oanda_order", "_close_oanda_trade",
                 "_cancel_bybit_order", "calculator_pepperstone_set", "_schedule_early_trade_folders"):
        monkeypatch.setattr(service, name, forbidden)
    monkeypatch.setattr(service.httpx.AsyncClient, "request", forbidden)
    base = {"broker": "pepperstone", "account": "demo", "calculation_context_id": "shared",
            "category": "forex", "asset": "fx", "instrument": "EUR_USD", "side": "buy", "order_type": "limit",
            "local_tracking": True, "local_tracking_kind": "pepperstone_calculator", "status": "QUOTED",
            "planned_entry_price": "1.1", "planned_stop_price": "1.09", "planned_target_price": "1.12",
            "calculator_distance_tick_size": "0.00001", "original_stop_distance": "0.01", "original_target_distance": "0.02",
            "risk_mode": "fixed_aud", "risk_value": "10", "target_mode": "rr", "risk_reward": "2",
            "setup": "Pullback", "timeframe": "5m", "is_test_trade": True, "raw_refs": {"reference": "retain-me"}}
    contexts = [base, dict(base, calculation_context_id="market", order_type="market"),
                dict(base, account="live", order_type="market"), dict(base, broker="bybit", calculation_context_id="unrelated"),
                dict(base, calculation_context_id="historical", local_tracking=False)]
    for context in contexts:
        service._upsert_calculator_trade_context(context)
    reads = []
    def start(job):
        async def source():
            reads.append("source")
            return {"items": [{"broker": "OANDA", "account": "demo", "category": "forex", "instrument": "GBP_USD",
                               "side": "Buy", "type": "Order", "id": "broker-order", "size": "100", "status": "Pending"}],
                    "errors": [{"message": "Fixture incomplete broker coverage", "failure_kind": "authentication_or_permission"}],
                    "warnings": [{"message": "Fixture source warning"}]}
        job.add("fixture", {"broker": "OANDA", "account": "demo", "category": "forex", "source_type": "orders"}, source)
        job.publish()
    monkeypatch.setattr(service._OpenOrdersJob, "start", start)
    def target(context_id="shared", account="demo"):
        return {"id": f"pepperstone-local:{account}:{context_id}", "account": account, "calculation_context_id": context_id}
    return service, base, target, calls, reads


def test_pepperstone_local_tracking_removal_is_scoped_durable_and_idempotent(_pepperstone_removal_state):
    service, base, target, calls, reads = _pepperstone_removal_state
    async def scenario():
        async def snapshot():
            return json.loads((await service.list_open_orders()).body)
        try:
            await snapshot()
            job = service._OPEN_ORDERS_SERVICES[asyncio.get_running_loop()].job
            await _open_orders_eventually(lambda: all(source["task"] is None for source in job.sources.values()))
            before = await snapshot()
            saved_before = service._load_calculator_trade_contexts()
            result = json.loads((await service.remove_pepperstone_local_tracking(target())).body)
            assert result["removed"] is True and result["already_removed"] is False
            after = await snapshot()
            assert job is service._OPEN_ORDERS_SERVICES[asyncio.get_running_loop()].job
            assert reads == ["source"]  # Removal publishes without restarting broker readers.
            assert after["version"] == before["version"] and after["progress_revision"] > before["progress_revision"]
            assert {r["id"] for r in after["items"]} == {r["id"] for r in before["items"]} - {target()["id"]}
            assert after["errors"] == before["errors"] and after["warnings"] == before["warnings"]
            assert after["source_counts"] == before["source_counts"]
            saved_after = service._load_calculator_trade_contexts()
            removed = next(c for c in saved_after if c["account"] == "demo" and c["calculation_context_id"] == "shared")
            old = next(c for c in saved_before if c["account"] == "demo" and c["calculation_context_id"] == "shared")
            assert removed["local_tracking_removed_at"]
            assert {k: v for k, v in removed.items() if k != "local_tracking_removed_at"} == old
            persisted = service.TRADE_CONTEXTS_PATH.read_bytes()
            again = json.loads((await service.remove_pepperstone_local_tracking(target())).body)
            assert again["already_removed"] is True and service.TRADE_CONTEXTS_PATH.read_bytes() == persisted
            # Ready quote replay cannot reactivate the row, even if stale input tries to clear the marker.
            service._upsert_calculator_trade_context(dict(base, local_tracking_removed_at=False, risk_value="12"))
            replayed = next(c for c in service._load_calculator_trade_contexts() if c.get("local_tracking_removed_at"))
            assert replayed["risk_value"] == "12" and replayed["local_tracking_removed_at"] == removed["local_tracking_removed_at"]
            await service.remove_pepperstone_local_tracking(target("market"))
            service._upsert_calculator_trade_context(dict(base, calculation_context_id="new-context"))
            await service._shutdown_open_orders_jobs()
            service._TRADE_CONTEXTS_CACHE.clear()
            service._PEPPERSTONE_QUOTE_SNAPSHOTS.clear()
            service._OPEN_ORDERS_CACHE["payload"] = None
            loaded = await snapshot()
            ids = {r["id"] for r in loaded["items"] if r.get("local_tracking")}
            assert ids == {target("shared", "live")["id"], target("new-context")["id"]}
            disk = json.loads(service.TRADE_CONTEXTS_PATH.read_text())["items"]
            assert len(disk) == len(saved_before) + 1
            for ctx in disk:
                if ctx.get("local_tracking_removed_at"):
                    assert ctx["status"] == "QUOTED" and ctx["raw_refs"] == base["raw_refs"]
                    assert ctx["original_stop_distance"] == "0.01" and ctx["setup"] == "Pullback"
        finally:
            await service._shutdown_open_orders_jobs()
    asyncio.run(asyncio.wait_for(scenario(), 15))
    assert calls == []


def test_pepperstone_local_tracking_removal_rejects_invalid_targets_and_save_failures(_pepperstone_removal_state, monkeypatch):
    service, base, target, calls, reads = _pepperstone_removal_state
    async def scenario():
        initial = service.TRADE_CONTEXTS_PATH.read_bytes()
        invalid = [({}, 400), (dict(target(), account="live"), 400),
                   (dict(target(), calculation_context_id="market"), 400), (target("missing"), 404),
                   (target("unrelated"), 404), (target("historical"), 404),
                   (dict(target(), local_tracking=True), 400), (dict(target(), account={}), 400)]
        for payload, status in invalid:
            with pytest.raises(service.HTTPException) as error:
                await service.remove_pepperstone_local_tracking(payload)
            assert error.value.status_code == status
            assert service.TRADE_CONTEXTS_PATH.read_bytes() == initial
        contexts = service._load_calculator_trade_contexts()
        service._save_calculator_trade_contexts(contexts + [dict(contexts[0], account_id="ambiguous-account")])
        with pytest.raises(service.HTTPException) as error:
            await service.remove_pepperstone_local_tracking(target())
        assert error.value.status_code == 409
        service._save_calculator_trade_contexts(contexts)
        initial = service.TRADE_CONTEXTS_PATH.read_bytes()
        visible_before = service._pepperstone_local_tracker_rows()
        version = service._OPEN_ORDERS_CACHE["version"]
        def fail(*args, **kwargs):
            raise OSError("fixture save denied")
        with monkeypatch.context() as patch:
            patch.setattr(service, "_save_calculator_trade_contexts", fail)
            with pytest.raises(service.HTTPException) as error:
                await service.remove_pepperstone_local_tracking(target())
            assert error.value.status_code == 500 and "retained" in error.value.detail
        assert service.TRADE_CONTEXTS_PATH.read_bytes() == initial
        assert service._pepperstone_local_tracker_rows() == visible_before
        assert service._OPEN_ORDERS_CACHE["version"] == version
        assert not any(c.get("local_tracking_removed_at") for c in service._load_calculator_trade_contexts())
    asyncio.run(asyncio.wait_for(scenario(), 10))
    assert calls == [] and reads == []


def test_pepperstone_local_tracking_remove_button_updates_and_reports_errors(_pepperstone_removal_state):
    service, base, target, calls, reads = _pepperstone_removal_state
    async def snapshots():
        async def snapshot():
            return json.loads((await service.list_open_orders()).body)
        try:
            await snapshot()
            job = service._OPEN_ORDERS_SERVICES[asyncio.get_running_loop()].job
            await _open_orders_eventually(lambda: all(source["task"] is None for source in job.sources.values()))
            before = await snapshot()
            ack = json.loads((await service.remove_pepperstone_local_tracking(target())).body)
            after_limit = await snapshot()
            await service.remove_pepperstone_local_tracking(target("market"))
            after_market = await snapshot()
            return {"before": before, "after_limit": after_limit, "after_market": after_market, "ack": ack}
        finally:
            await service._shutdown_open_orders_jobs()
    data = asyncio.run(asyncio.wait_for(snapshots(), 15))
    assert calls == []
    node = shutil.which("node")
    assert node
    headers = re.findall(r"<th>(.*?)</th>", service.OPEN_ORDERS_TEMPLATE)
    harness = r'''
const fs=require('fs'),assert=require('assert');
class Element {
  constructor(tag=''){this.tag=tag;this.children=[];this.parentNode=null;this.style={};this._text='';this.dataset={};this.handlers={};}
  set textContent(v){this.innerHTML='';this._text=String(v);} get textContent(){return this._text+this.children.map(c=>c.textContent).join('');}
  set innerHTML(v){this.children.forEach(c=>c.parentNode=null);this.children=[];this._text=String(v);}
  appendChild(c){this.insertBefore(c,null);return c;}
  insertBefore(c,b){if(c===b)return;if(c.parentNode)c.remove();this.children.splice(b?this.children.indexOf(b):this.children.length,0,c);c.parentNode=this;}
  remove(){if(this.parentNode){const p=this.parentNode;p.children.splice(p.children.indexOf(this),1);this.parentNode=null;}}
  addEventListener(e,f){this.handlers[e]=f;} setAttribute(k,v){this[k]=v;} querySelector(){return null;}
  click(){return this.disabled?undefined:this.handlers.click?.();}
}
const {data,headers}=JSON.parse(fs.readFileSync(0,'utf8'));let current=data.before,mode='hold',release;
const tbody=new Element('tbody'),table=new Element('table');table.querySelector=()=>tbody;
const elements={'open-orders-table':table};for(const id of ['open-orders-status','open-orders-empty','refresh-btn','open-orders-errors','open-orders-warnings'])elements[id]=new Element();
global.window={__OPEN_ORDERS_TESTING__:true,addEventListener(){}};
global.document={hidden:false,getElementById:id=>elements[id]||null,createElement:t=>new Element(t),addEventListener(){}};
global.BroadcastChannel=undefined;global.setInterval=()=>1;global.clearInterval=()=>{};
const requests=[],posts=[];const reply=(body,status=200)=>({ok:status===200,status,text:async()=>JSON.stringify(body)});
global.fetch=async(url,opts={})=>{
  requests.push(url);
  if(opts.method==='POST'){
    assert.strictEqual(url,'/api/open-orders/local-tracking/remove');const body=JSON.parse(opts.body);posts.push(body);
    assert.deepStrictEqual(Object.keys(body).sort(),['account','calculation_context_id','id']);
    if(mode==='hold')await new Promise(resolve=>release=resolve);
    if(mode==='fail')return reply({detail:'Fixture save failed; retry.'},500);
    current=data.after_limit;return reply(data.ack);
  }
  return reply(url.includes('/version')?{version:current.version,progress_revision:current.progress_revision}:current);
};
eval(fs.readFileSync(process.argv[1],'utf8'));
const walk=e=>[e,...e.children.flatMap(walk)],cell=(row,label)=>row.children[headers.indexOf(label)];
const button=row=>walk(cell(row,'Action')).find(e=>e.tag==='button');
const plan=(type,account='demo')=>tbody.children.find(row=>cell(row,'Type').textContent===type&&cell(row,'Account').textContent===account);
const flush=async()=>{for(let i=0;i<5;i++)await new Promise(resolve=>setImmediate(resolve));};
(async()=>{
  await flush();const hooks=window.__openOrdersTestHooks,limit=plan('Limit plan'),market=plan('Market plan');
  assert(limit&&market);assert.strictEqual(tbody.children.length,data.before.items.length);
  for(const row of [limit,market,plan('Market plan','live')]){
    assert.strictEqual(row.children.length,headers.length);const btn=button(row);
    assert.strictEqual(btn.textContent,'Remove from LTT');assert(!btn.disabled);
    assert(btn['aria-label'].includes('Removes local tracking only. Manage MT5 orders in MT5.'));
    assert(!walk(row).some(e=>e.tag==='button'&&['Cancel','Close','Amend','\u270e'].includes(e.textContent)));
  }
  const pending=button(limit).click();await flush();assert(button(limit).disabled);assert(plan('Limit plan'));
  await hooks.refresh('progress');assert(button(plan('Limit plan')).disabled);assert.strictEqual(posts.length,1);
  release();await pending;assert(!plan('Limit plan'));assert(plan('Market plan'));assert(plan('Market plan','live'));
  assert.strictEqual(tbody.children.length,data.after_limit.items.length);
  mode='fail';await button(plan('Market plan')).click();
  const retained=plan('Market plan');assert(retained);assert(!button(retained).disabled);
  assert(cell(retained,'Action').textContent.includes('Fixture save failed'));
  assert(walk(cell(retained,'Action')).some(e=>e.role==='alert'));
  assert(elements['open-orders-status'].textContent.includes('Remove from LTT failed'));
  // Another open view learns of the persisted removal through normal revision polling.
  current=data.after_market;await hooks.pollVersion();await flush();
  assert(!plan('Market plan'));assert(plan('Market plan','live'));
  assert.strictEqual(tbody.children.length,data.after_market.items.length);
  assert(requests.includes('/api/open-orders/version'));assert(!requests.some(url=>/close|amend|verify-action|force=1/.test(url)));
  assert.strictEqual(posts.length,2);assert.strictEqual(posts[0].id,data.ack.id);
  console.log('Local removal buttons, persisted success, disabled pending state, failure retention and automatic refresh passed');
})().catch(e=>{console.error(e);process.exit(1);});
'''
    result = subprocess.run([node, "-e", harness, str(ROOT / "render/static/open_orders.js")],
        input=json.dumps({"data": data, "headers": headers}), capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.fixture
def _pepperstone_fill_state(_pepperstone_removal_state):
    service, base, target, calls, reads = _pepperstone_removal_state
    market = dict(base, calculation_context_id="market", order_type="market", planned_entry_price="1.10000",
                  planned_stop_price="1.09900", planned_target_price="1.10200", original_stop_distance="0.00100",
                  original_target_distance="0.00200", chart_tick_size="0.0001", calculator_distance_tick_size="0.0001",
                  stop_loss_ticks="10", target_mode="rr", risk_reward="2", quantity="1000", planned_quantity_estimate="1000")
    service._upsert_calculator_trade_context(market)
    def request(price="1.10234", revision=0, context_id="market", account="demo"):
        return {**target(context_id, account), "fill_price": price, "revision": revision}
    return service, market, target, request, calls, reads


def test_pepperstone_local_market_fill_is_scoped_durable_and_preserves_distances(_pepperstone_fill_state):
    from decimal import Decimal
    service, market, target, request, calls, reads = _pepperstone_fill_state
    async def scenario():
        async def snapshot():
            return json.loads((await service.list_open_orders()).body)
        try:
            await snapshot()
            job = service._OPEN_ORDERS_SERVICES[asyncio.get_running_loop()].job
            await _open_orders_eventually(lambda: all(s["task"] is None for s in job.sources.values()))
            before = await snapshot()
            contexts = service._load_calculator_trade_contexts()
            original = next(c for c in contexts if c["calculation_context_id"] == "market")
            result = json.loads((await service.record_pepperstone_local_fill(request())).body)
            row = result["item"]
            assert result["revision"] == row["manual_fill_revision"] == 1
            assert (row["entry_price"], row["stop_loss"], row["take_profit"]) == ("1.10234", "1.10134", "1.10434")
            assert row["local_mt5_fill"]["provenance"] == "manual_mt5" and row["local_mt5_fill"]["recorded_at"]
            assert row["execution_verified"] is False and row["quantity_is_estimate"] is True
            assert row["current_price"] is None and row["actual_pnl"] is None
            assert "recorded manually" in row["status"] and "local tracking" in row["status"]
            saved = next(c for c in service._load_calculator_trade_contexts() if c["calculation_context_id"] == "market")
            assert {k: v for k, v in saved.items() if k != "local_mt5_fill"} == original
            assert [c for c in contexts if c["calculation_context_id"] != "market"] == [c for c in service._load_calculator_trade_contexts() if c["calculation_context_id"] != "market"]
            after = await snapshot()
            assert job is service._OPEN_ORDERS_SERVICES[asyncio.get_running_loop()].job and reads == ["source"]
            assert after["version"] == before["version"] and after["progress_revision"] > before["progress_revision"]
            assert after["errors"] == before["errors"] and after["source_counts"] == before["source_counts"]
            corrected = json.loads((await service.record_pepperstone_local_fill(request("1.10345", 1))).body)["item"]
            assert (corrected["stop_loss"], corrected["take_profit"]) == ("1.10245", "1.10545")
            assert Decimal(corrected["entry_price"]) - Decimal(corrected["stop_loss"]) == Decimal("0.00100")
            # A stale calculator replay cannot replace the recorded bundle or its original distances.
            service._upsert_calculator_trade_context(dict(market, original_stop_distance="9", original_target_distance="8",
                local_mt5_fill={"revision": 0, "price": "99", "stop_price": "98", "target_price": "100"}))
            replayed = next(c for c in service._load_calculator_trade_contexts() if c["calculation_context_id"] == "market")
            assert replayed["local_mt5_fill"]["revision"] == 2 and replayed["original_stop_distance"] == "0.00100"
            assert replayed["original_target_distance"] == "0.00200"
            # Sell / ticks / JPY: valid fractional prices are not rounded to the chart tick.
            yen = dict(market, calculation_context_id="yen-sell", instrument="USD_JPY", side="sell", target_mode="ticks",
                       planned_entry_price="150.123", planned_stop_price="150.173", planned_target_price="150.023",
                       original_stop_distance="0.050", original_target_distance="0.100", stop_loss_ticks="5", take_profit_ticks="10")
            service._upsert_calculator_trade_context(yen)
            yen_row = json.loads((await service.record_pepperstone_local_fill(request("150.127", 0, "yen-sell"))).body)["item"]
            assert (yen_row["entry_price"], yen_row["stop_loss"], yen_row["take_profit"]) == ("150.127", "150.177", "150.027")
            live = json.loads((await service.record_pepperstone_local_fill(request("1.10555", 0, "shared", "live"))).body)["item"]
            assert live["account"] == "live" and live["manual_fill_revision"] == 1
            assert not next(c for c in service._load_calculator_trade_contexts() if c["calculation_context_id"] == "shared" and c["account"] == "demo").get("local_mt5_fill")
            await service._shutdown_open_orders_jobs()
            service._TRADE_CONTEXTS_CACHE.clear()
            service._PEPPERSTONE_QUOTE_SNAPSHOTS.clear()
            loaded = await snapshot()
            row = next(r for r in loaded["items"] if r["id"] == target("market")["id"])
            assert row["manual_fill_revision"] == 2 and row["entry_price"] == "1.10345" and row["stop_loss"] == "1.10245"
            await service.remove_pepperstone_local_tracking(target("market"))
            service._upsert_calculator_trade_context(market)
            assert not any(r["id"] == target("market")["id"] for r in service._pepperstone_local_tracker_rows())
            with pytest.raises(service.HTTPException) as error:
                await service.record_pepperstone_local_fill(request("1.2", 2))
            assert error.value.status_code == 409
        finally:
            await service._shutdown_open_orders_jobs()
    asyncio.run(asyncio.wait_for(scenario(), 20))
    assert calls == []


def test_pepperstone_local_market_fill_rejects_invalid_stale_and_failed_saves(_pepperstone_fill_state, monkeypatch):
    service, market, target, request, calls, reads = _pepperstone_fill_state
    async def scenario():
        initial = service.TRADE_CONTEXTS_PATH.read_bytes()
        invalid = [request(value) for value in (None, "", "   ", "abc", True, False, "NaN", "Infinity", "-Infinity", "0", "-1", "1_2", [], {})]
        invalid += [dict(request(), stop_price="1"), dict(request(), original_stop_distance="1"), dict(request(), revision=True),
                    dict(request(), revision=-1), dict(request(), revision="0"), dict(request(), account="live"),
                    dict(request(), id="pepperstone-local:demo:shared"), request(context_id="missing"),
                    request(context_id="unrelated"), request(context_id="historical")]
        for payload in invalid:
            with pytest.raises(service.HTTPException):
                await service.record_pepperstone_local_fill(payload)
            assert service.TRADE_CONTEXTS_PATH.read_bytes() == initial
        contexts = service._load_calculator_trade_contexts()
        for changes in ({"original_stop_distance": None}, {"original_target_distance": "0"}, {"original_stop_distance": "0.5"}, {"side": "unknown"}):
            altered = [dict(c, **changes) if c["calculation_context_id"] == "market" else c for c in contexts]
            service._save_calculator_trade_contexts(altered)
            before = service.TRADE_CONTEXTS_PATH.read_bytes()
            with pytest.raises(service.HTTPException) as error:
                await service.record_pepperstone_local_fill(request())
            assert error.value.status_code == 422 and service.TRADE_CONTEXTS_PATH.read_bytes() == before
        service._save_calculator_trade_contexts(contexts)
        with pytest.raises(service.HTTPException) as error:
            await service.record_pepperstone_local_fill(request("0.0001"))
        assert error.value.status_code == 422  # Nonpositive derived buy stop.
        duplicate = next(c for c in contexts if c["calculation_context_id"] == "market")
        service._save_calculator_trade_contexts(contexts + [dict(duplicate, account_id="another")])
        with pytest.raises(service.HTTPException) as error:
            await service.record_pepperstone_local_fill(request())
        assert error.value.status_code == 409
        service._save_calculator_trade_contexts(contexts)
        first = json.loads((await service.record_pepperstone_local_fill(request())).body)
        persisted = service.TRADE_CONTEXTS_PATH.read_bytes()
        with pytest.raises(service.HTTPException) as error:
            await service.record_pepperstone_local_fill(request("1.2", 0))
        assert error.value.status_code == 409 and service.TRADE_CONTEXTS_PATH.read_bytes() == persisted
        cached = service._pepperstone_local_tracker_rows()
        version = service._OPEN_ORDERS_CACHE["version"]
        def fail(*args, **kwargs):
            raise OSError("fixture disk failure")
        with monkeypatch.context() as patch:
            patch.setattr(service, "_save_calculator_trade_contexts", fail)
            with pytest.raises(service.HTTPException) as error:
                await service.record_pepperstone_local_fill(request("1.2", first["revision"]))
            assert error.value.status_code == 500 and "unchanged" in error.value.detail
        assert service.TRADE_CONTEXTS_PATH.read_bytes() == persisted
        assert service._pepperstone_local_tracker_rows() == cached and service._OPEN_ORDERS_CACHE["version"] == version
        # Demo and Live can have the same context ID, with independent fill revisions.
        contexts = service._load_calculator_trade_contexts()
        contexts = [dict(c, order_type="limit") if c["calculation_context_id"] == "shared" else c for c in contexts]
        service._save_calculator_trade_contexts(contexts)
        demo_before = next(c for c in contexts if c["account"] == "demo" and c["calculation_context_id"] == "shared")
        demo = next(r for r in service._pepperstone_local_tracker_rows() if r["id"] == target()["id"])
        assert demo["manual_fill_allowed"] and not demo["manual_fill_price"]
        first_limit = json.loads((await service.record_pepperstone_local_fill(request("1.099", 0, "shared"))).body)["item"]
        assert (first_limit["manual_fill_price"], first_limit["planned_entry_price"], first_limit["stop_loss"], first_limit["take_profit"]) == ("1.099", "1.1", "1.09", "1.12")
        assert not first_limit["execution_verified"]
        await service.save_open_order_classification(dict(target=demo["classification_target"], version=demo["classification_version"], changes={"ema":"20"}))
        corrected = json.loads((await service.record_pepperstone_local_fill(request("1.098", 1, "shared"))).body)["item"]
        assert corrected["classification_values"]["ema"] == "20"
        assert corrected["manual_fill_revision"] == 2 and corrected["classification_version"] == 1
        assert corrected["risk_value"] == demo_before["risk_value"] and corrected["risk_reward"] == demo_before["risk_reward"]
        saved_bytes = service.TRADE_CONTEXTS_PATH.read_bytes()
        with pytest.raises(service.HTTPException) as error:
            await service.record_pepperstone_local_fill(request("1.097", 1, "shared"))
        assert error.value.status_code == 409 and service.TRADE_CONTEXTS_PATH.read_bytes() == saved_bytes
        service._TRADE_CONTEXTS_CACHE.clear()
        live = next(r for r in service._pepperstone_local_tracker_rows() if r["id"] == target("shared","live")["id"])
        assert live["manual_fill_allowed"] and live["manual_fill_revision"] == 0 and not live["manual_fill_price"]
        with monkeypatch.context() as patch:
            patch.setattr(service, "_save_calculator_trade_contexts", fail)
            with pytest.raises(service.HTTPException) as error:
                await service.record_pepperstone_local_fill(request("1.097", 2, "shared"))
            assert error.value.status_code == 500 and service.TRADE_CONTEXTS_PATH.read_bytes() == saved_bytes
        contexts = service._load_calculator_trade_contexts()
        service._save_calculator_trade_contexts(contexts + [dict(demo_before, calculation_context_id=" shared ")])
        assert not next(r for r in service._pepperstone_local_tracker_rows() if r["id"] == demo["id"])["manual_fill_allowed"]
        with pytest.raises(service.HTTPException) as error:
            await service.record_pepperstone_local_fill(request("1.097", 2, "shared"))
        assert error.value.status_code == 409
    _run_scoped_price_mock_io(asyncio.wait_for(scenario(), 15))
    assert calls == [] and reads == []


def test_pepperstone_local_market_fill_editor_saves_and_preserves_local_removal(_pepperstone_fill_state):
    service, market, target, request, calls, reads = _pepperstone_fill_state
    async def snapshots():
        async def snapshot():
            return json.loads((await service.list_open_orders()).body)
        try:
            await snapshot()
            job = service._OPEN_ORDERS_SERVICES[asyncio.get_running_loop()].job
            await _open_orders_eventually(lambda: all(s["task"] is None for s in job.sources.values()))
            data = {"before": await snapshot()}
            for revision, price in enumerate(("1.10234", "1.10345", "1.10456", "1.10567", "1.10678")):
                data[f"ack{revision+1}"] = json.loads((await service.record_pepperstone_local_fill(request(price, revision))).body)
                data[f"snapshot{revision+1}"] = await snapshot()
            data["remove_ack"] = json.loads((await service.remove_pepperstone_local_tracking(target("market"))).body)
            data["removed"] = await snapshot()
            return data
        finally:
            await service._shutdown_open_orders_jobs()
    data = asyncio.run(asyncio.wait_for(snapshots(), 20))
    assert calls == [] and reads == ["source"]
    node = shutil.which("node")
    assert node
    headers = re.findall(r"<th>(.*?)</th>", service.OPEN_ORDERS_TEMPLATE)
    harness = r'''
const fs=require('fs'),assert=require('assert');
class Element {
  constructor(tag=''){this.tag=tag;this.children=[];this.parentNode=null;this.style={};this._text='';this.dataset={};this.handlers={};this.disabled=false;}
  set textContent(v){this.innerHTML='';this._text=String(v);} get textContent(){return this._text+this.children.map(c=>c.textContent).join('');}
  set innerHTML(v){this.children.forEach(c=>c.parentNode=null);this.children=[];this._text=String(v);}
  appendChild(c){this.insertBefore(c,null);return c;}
  insertBefore(c,b){if(c===b)return;if(c.parentNode)c.remove();this.children.splice(b?this.children.indexOf(b):this.children.length,0,c);c.parentNode=this;}
  remove(){if(this.parentNode){const p=this.parentNode;p.children.splice(p.children.indexOf(this),1);this.parentNode=null;}}
  addEventListener(e,f){this.handlers[e]=f;} setAttribute(k,v){this[k]=v;} querySelector(){return null;}
  click(){return this.disabled?undefined:this.handlers.click?.();} focus(){document.activeElement=this;}
}
const {data,headers}=JSON.parse(fs.readFileSync(0,'utf8'));let current=data.before,mode='fail',queuedAck,release;
const tbody=new Element('tbody'),table=new Element('table');table.querySelector=()=>tbody;
const elements={'open-orders-table':table};for(const id of ['open-orders-status','open-orders-empty','refresh-btn','open-orders-errors','open-orders-warnings'])elements[id]=new Element();
global.window={__OPEN_ORDERS_TESTING__:true,addEventListener(){}};
global.document={hidden:false,getElementById:id=>elements[id]||null,createElement:t=>new Element(t),addEventListener(){}};
global.BroadcastChannel=undefined;global.setInterval=()=>1;global.clearInterval=()=>{};
const requests=[],posts=[];const reply=(body,status=200)=>({ok:status===200,status,text:async()=>JSON.stringify(body)});
global.fetch=async(url,opts={})=>{
  requests.push(url);
  if(opts.method==='POST'){
    const body=JSON.parse(opts.body);posts.push({url,body});
    if(url==='/api/open-orders/local-tracking/remove'){current=data.removed;return reply(data.remove_ack);}
    assert.strictEqual(url,'/api/open-orders/local-tracking/fill');
    assert.deepStrictEqual(Object.keys(body).sort(),['account','calculation_context_id','fill_price','id','revision']);
    if(mode==='fail')return reply({detail:'Fixture disk failure; saved tracking values unchanged. Retry.'},500);
    const ack=queuedAck;await new Promise(resolve=>release=resolve);return reply(ack);
  }
  if(url==='/api/calculator/order-expiry/status')return reply({schedules:[]});
  assert(url==='/api/open-orders'||url==='/api/open-orders/version');
  return reply(url.includes('/version')?{version:current.version,progress_revision:current.progress_revision}:current);
};
eval(fs.readFileSync(process.argv[1],'utf8'));
const walk=e=>[e,...e.children.flatMap(walk)],cell=(row,label)=>row.children[headers.indexOf(label)];
const find=(root,text)=>walk(root).find(e=>e.tag==='button'&&e.textContent===text);
const plan=(type,account='demo')=>tbody.children.find(row=>cell(row,'Type').textContent===type&&cell(row,'Account').textContent===account);
const market=()=>plan('MT5 tracked position')||plan('Market plan'),entry=()=>cell(market(),'Entry / Order'),input=()=>walk(entry()).find(e=>e.tag==='input');
const change=value=>{const el=input();el.value=value;el.handlers.input();};
const flush=async()=>{for(let i=0;i<5;i++)await new Promise(resolve=>setImmediate(resolve));};
const checkLocal=price=>{
  assert(entry().textContent.includes(price+' (manual MT5 fill)'));
  assert(cell(market(),'Stop Loss').textContent.includes('(local tracking; not sent to MT5)'));
  assert(cell(market(),'Take Profit').textContent.includes('(local tracking; not sent to MT5)'));
  assert(cell(market(),'Status').textContent.includes('MT5 fill recorded manually'));
  assert(find(cell(market(),'Action'),'Remove from LTT'));
  assert(!walk(cell(market(),'Action')).some(e=>['Close','Cancel','Amend'].includes(e.textContent)));
};
(async()=>{
  await flush();const hooks=window.__openOrdersTestHooks;
  assert(entry().textContent.includes('Unknown (awaiting MT5 fill)'));
  assert(find(cell(plan('Limit plan'),'Entry / Order'),'Record MT5 fill'));
  find(entry(),'Record MT5 fill').click();const originalInput=input();
  assert(originalInput['aria-label'].includes('Actual MT5 fill price'));change('1.10234');
  await hooks.refresh('progress');assert.strictEqual(input(),originalInput);assert.strictEqual(document.activeElement,originalInput);assert.strictEqual(input().value,'1.10234');
  await find(entry(),'Save MT5 fill').click();
  assert.strictEqual(input(),originalInput);assert.strictEqual(input().value,'1.10234');assert(!find(entry(),'Save MT5 fill').disabled);
  assert(entry().textContent.includes('Fixture disk failure'));assert(cell(market(),'Stop Loss').textContent.includes('1.09900 (planned)'));
  mode='hold';queuedAck=data.ack1;const saving=find(entry(),'Save MT5 fill').click();await flush();
  assert(input().disabled&&find(entry(),'Save MT5 fill').disabled);find(entry(),'Save MT5 fill').click();assert.strictEqual(posts.length,2);
  await hooks.refresh('progress');assert.strictEqual(input(),originalInput);assert(input().disabled);
  current=data.snapshot1;release();await saving;checkLocal('1.10234');
  assert.strictEqual(cell(market(),'Type').textContent,'MT5 tracked position');
  assert(cell(market(),'Stop Loss').textContent.includes('1.10134'));assert(cell(market(),'Take Profit').textContent.includes('1.10434'));
  current=data.before;await hooks.refresh('progress');checkLocal('1.10234'); // Stale snapshot cannot undo saved fill.
  find(entry(),'Correct MT5 fill').click();change('1.10345');queuedAck=data.ack2;
  const late=find(entry(),'Save MT5 fill').click();await flush();const heldInput=input();
  current=data.snapshot3;await hooks.pollVersion();assert.strictEqual(input(),heldInput);assert.strictEqual(input().value,'1.10345');
  release();await late;checkLocal('1.10456'); // Delayed revision 2 cannot revert revision 3.
  find(entry(),'Correct MT5 fill').click();change('1.10600');const draft=input();
  current=data.snapshot4;await hooks.pollVersion();
  assert.strictEqual(input(),draft);assert.strictEqual(input().value,'1.10600');assert.strictEqual(document.activeElement,draft);
  assert(find(entry(),'Save MT5 fill').disabled);assert(entry().textContent.includes('changed'));
  await find(entry(),'Reload saved fill').click();assert.strictEqual(input().value,'1.10567');change('1.10678');
  queuedAck=data.ack5;const removedDuringSave=find(entry(),'Save MT5 fill').click();await flush();
  await find(cell(market(),'Action'),'Remove from LTT').click();assert(!market());
  release();await removedDuringSave;assert(!market()); // A late successful fill response cannot resurrect removal.
  await hooks.pollVersion();assert(!market());assert(plan('Limit plan'));assert(plan('Market plan','live'));
  assert.deepStrictEqual(posts.filter(p=>p.url.endsWith('/fill')).map(p=>p.body.revision),[0,0,1,4]);
  assert(!requests.some(url=>/amend|verify-action|\/close|force=1/.test(url)));
  console.log('Manual fill draft/focus, corrections, durable responses, stale protection, errors and local removal passed');
})().catch(e=>{console.error(e);process.exit(1);});
'''
    result = subprocess.run([node, "-e", harness, str(ROOT / "render/static/open_orders.js")],
        input=json.dumps({"data": data, "headers": headers}), capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.fixture
def _pepperstone_reference_state(_pepperstone_fill_state, monkeypatch):
    from datetime import datetime, timezone
    service, market, target, fill_request, forbidden, reads = _pepperstone_fill_state
    clock = {"mono": 100., "wall": datetime(2026, 10, 25, tzinfo=timezone.utc).timestamp()}
    demo = {"mode": "demo", "token": "fixture-demo-secret", "account_id": "fixture-demo-account", "base_url": "https://api-fxpractice.oanda.com/v3"}
    live = {"mode": "live", "token": "fixture-live-secret", "account_id": "fixture-live-account", "base_url": "https://api-fxtrade.oanda.com"}
    feeds = {"demo": dict(demo), "live": None}
    requests, http = [], {}
    monkeypatch.setattr(service, "_open_orders_now", lambda: clock["mono"])
    monkeypatch.setattr(service, "_pepperstone_reference_wall_time", lambda: clock["wall"])
    monkeypatch.setattr(service, "_open_orders_configuration", lambda: (
        [("OANDA", mode, cfg or {"configuration_error": "Fixture credentials missing"}) for mode, cfg in feeds.items()],
        json.dumps(feeds, sort_keys=True)))
    service._upsert_calculator_trade_context(dict(market, calculation_context_id="yen", instrument="USD_JPY",
        planned_entry_price="150.100", planned_stop_price="150.050", planned_target_price="150.200",
        original_stop_distance="0.050", original_target_distance="0.100"))
    def quote(instrument="EUR_USD", bid=None, ask=None, offset=0, tradeable=True):
        return {"instrument": instrument, "time": datetime.fromtimestamp(clock["wall"] + offset, timezone.utc).isoformat().replace("+00:00", "Z"),
                "tradeable": tradeable, "bids": [{"price": bid or ("150.123" if instrument == "USD_JPY" else "1.10234")}],
                "asks": [{"price": ask or ("150.124" if instrument == "USD_JPY" else "1.10235")}]}
    def default(kwargs):
        instruments = kwargs["endpoint"].split("instruments=")[1].split("&")[0].split(",")
        return {"prices": [quote(symbol) for symbol in instruments]}
    http["handler"] = default
    async def fetch(**kwargs):
        assert kwargs["endpoint"].startswith("/accounts/{account_id}/pricing?instruments=")
        assert "/v3/v3" not in service._build_oanda_v3_url(kwargs["base_url"], kwargs["endpoint"], account_id=kwargs["account_id"])
        requests.append(dict(kwargs))
        value = http["handler"](kwargs)
        return await value if hasattr(value, "__await__") else value
    monkeypatch.setattr(service, "_fetch_oanda_json", fetch)
    async def snapshot():
        return json.loads((await service.list_open_orders()).body)
    async def drain():
        job = service._OPEN_ORDERS_SERVICES[asyncio.get_running_loop()].job
        await asyncio.gather(*tuple(job.tasks), *tuple(job.auxiliary.values()))
        return job
    return service, market, target, fill_request, forbidden, reads, clock, feeds, demo, live, requests, http, quote, snapshot, drain


def test_pepperstone_oanda_reference_prices_batch_and_refresh(_pepperstone_reference_state):
    service, market, target, fill_request, forbidden, reads, clock, feeds, demo, live, requests, http, quote, snapshot, drain = _pepperstone_reference_state
    async def scenario():
        original = service.TRADE_CONTEXTS_PATH.read_bytes()
        gate = asyncio.Event()
        async def delayed(kwargs):
            await gate.wait()
            return {"prices": [quote("EUR_USD"), quote("USD_JPY")]}
        http["handler"] = delayed
        try:
            first = await snapshot()
            local = [r for r in first["items"] if r.get("local_tracking")]
            assert len(local) == 4 and all(r["reference_price"]["state"] == "pending" for r in local)
            await asyncio.gather(*(snapshot() for _ in range(12)))
            await asyncio.sleep(0)
            assert len(requests) == 1
            assert requests[0]["endpoint"].split("instruments=")[1].split("&")[0] == "EUR_USD,USD_JPY"
            assert requests[0]["api_key"] == demo["token"] and requests[0]["timeout_s"] == 3.
            gate.set()
            job = await drain()
            ready = await snapshot()
            rows = [r for r in ready["items"] if r.get("local_tracking")]
            assert {r["current_price"] for r in rows if r["instrument"] == "EUR_USD"} == {"1.102345"}
            assert next(r for r in rows if r["instrument"] == "USD_JPY")["current_price"] == "150.1235"
            assert all(r["reference_price"]["environment"] == "demo" and r["reference_price"]["state"] == "fresh" for r in rows)
            live_row = next(r for r in rows if r["account"] == "live")
            assert live_row["broker"] == "Pepperstone" and live_row["account"] == "live"  # Demo reference fallback only.
            assert all(r["execution_verified"] is False and r["actual_pnl"] is None for r in rows)
            assert next(r for r in rows if r["id"] == target("market")["id"])["entry_price"] is None
            assert ready["source_counts"]["live_broker_orders"] == 1 and not ready["core_complete"]
            assert ready["errors"] and ready["warnings"] and ready["progress_revision"] > first["progress_revision"]
            clock["mono"] += 4.99; clock["wall"] += 4.99
            await asyncio.gather(*(snapshot() for _ in range(5)))
            assert len(requests) == 1
            clock["mono"] += .02; clock["wall"] += .02
            await asyncio.gather(*(snapshot() for _ in range(5)))
            await drain()
            assert len(requests) == 2 and reads == ["source"]
            assert job is service._OPEN_ORDERS_SERVICES[asyncio.get_running_loop()].job
            # Adding an already configured preferred live feed creates a separate actual credential scope.
            feeds["live"] = dict(live)
            await snapshot(); await drain()
            preferred = await snapshot()
            assert len(requests) == 3 and requests[-1]["api_key"] == live["token"]
            assert next(r for r in preferred["items"] if r.get("local_tracking") and r["account"] == "live")["reference_price"]["environment"] == "live"
            assert service.TRADE_CONTEXTS_PATH.read_bytes() == original
            text = json.dumps(preferred)
            assert demo["token"] not in text and demo["account_id"] not in text and live["token"] not in text
        finally:
            await service._shutdown_open_orders_jobs()
    asyncio.run(asyncio.wait_for(scenario(), 20))
    assert forbidden == []


def test_pepperstone_oanda_reference_prices_handle_unavailable_stale_and_scope_changes(_pepperstone_reference_state):
    service, market, target, fill_request, forbidden, reads, clock, feeds, demo, live, requests, http, quote, snapshot, drain = _pepperstone_reference_state
    async def scenario():
        original = service.TRADE_CONTEXTS_PATH.read_bytes()
        try:
            feeds["demo"] = None
            missing = await snapshot()
            assert not requests and all(r["reference_price"]["state"] == "unavailable" for r in missing["items"] if r.get("local_tracking"))
            feeds["demo"] = dict(demo)
            old = {"prices": [quote(offset=-45), quote("USD_JPY", tradeable=False)]}
            http["handler"] = lambda kwargs: old
            await snapshot(); await drain()
            stale = await snapshot()
            eur = next(r for r in stale["items"] if r["id"] == target("market")["id"])
            assert eur["reference_price"]["state"] == "stale" and eur["current_price"] == "1.102345"
            original_time = eur["reference_price"]["quote_time"]
            assert next(r for r in stale["items"] if r.get("instrument") == "USD_JPY")["reference_price"]["state"] == "nontradeable"
            clock["mono"] += 5; clock["wall"] += 10
            await snapshot(); await drain()
            repeated = await snapshot()
            eur = next(r for r in repeated["items"] if r["id"] == target("market")["id"])
            assert eur["reference_price"]["state"] == "stale" and eur["reference_price"]["quote_time"] == original_time
            # Older, reversed-pair and malformed evidence cannot replace a different valid quote.
            bad_yen = quote("USD_JPY", bid="160", ask="150")
            http["handler"] = lambda kwargs: {"prices": [quote(bid="9.9", ask="10", offset=-80), quote("USD_EUR"), bad_yen]}
            clock["mono"] += 5
            await snapshot(); await drain()
            kept = await snapshot()
            assert next(r for r in kept["items"] if r["id"] == target("market")["id"])["current_price"] == "1.102345"
            # New valid EUR evidence survives partial availability; missing books/closeout alone are not a midpoint.
            no_books = dict(quote("USD_JPY", tradeable=False), bids=[], asks=[], closeoutBid="999", closeoutAsk="1000")
            http["handler"] = lambda kwargs: {"prices": [quote(bid="1.2", ask="1.20002"), no_books]}
            clock["mono"] += 5; clock["wall"] += 5
            await snapshot(); await drain()
            partial = await snapshot()
            assert next(r for r in partial["items"] if r["id"] == target("market")["id"])["current_price"] == "1.20001"
            yen = next(r for r in partial["items"] if r.get("instrument") == "USD_JPY")
            assert yen["current_price"] == "150.1235" and yen["reference_price"]["state"] == "nontradeable"
            assert yen["reference_price"]["quote_time"] == old["prices"][1]["time"]
            assert service.TRADE_CONTEXTS_PATH.read_bytes() == original
            service._upsert_calculator_trade_context(dict(market, calculation_context_id="unsupported", instrument="AUD_NZD"))
            original = service.TRADE_CONTEXTS_PATH.read_bytes()  # New fixture context is intentional; subsequent pricing must not write.
            clock["mono"] += 5
            await snapshot(); await drain()
            assert next(r for r in (await snapshot())["items"] if r.get("instrument") == "AUD_NZD")["reference_price"]["state"] == "unavailable"
            for malformed in (dict(quote(), bids=[]), dict(quote(), bids=[{"price": "NaN"}]),
                              dict(quote(), asks=[{"price": True}]), dict(quote(), time="bad-time"), quote(offset=90),
                              dict(quote(), status="invalid"), dict(quote(), bids=[], closeoutBid="9", closeoutAsk="10")):
                http["handler"] = lambda kwargs, malformed=malformed: {"prices": [malformed, quote("USD_JPY")]}
                clock["mono"] += 5
                await snapshot(); await drain()
                value = next(r for r in (await snapshot())["items"] if r["id"] == target("market")["id"])
                assert value["current_price"] == "1.20001" and value["reference_price"]["state"] == "stale"
            http["handler"] = lambda kwargs: {"prices": []}
            clock["mono"] += 5
            await snapshot(); await drain()
            assert next(r for r in (await snapshot())["items"] if r["id"] == target("market")["id"])["current_price"] == "1.20001"
            def auth_failure(kwargs):
                error = RuntimeError(demo["token"] + " " + demo["account_id"])
                error.status_code = 401
                raise error
            http["handler"] = auth_failure; clock["mono"] += 5
            await snapshot(); await drain()
            blocked = await snapshot(); count = len(requests)
            assert "HTTP 401" in json.dumps(blocked) and demo["token"] not in json.dumps(blocked) and demo["account_id"] not in json.dumps(blocked)
            clock["mono"] += 100
            await snapshot(); assert len(requests) == count
            # Rotation cannot reuse the old credentials' quotes; timeout recovery is bounded and backs off.
            feeds["demo"] = dict(demo, token="timeout-scope")
            def timed_out(kwargs): raise TimeoutError("fixture timeout")
            http["handler"] = timed_out
            await snapshot(); await drain()
            unavailable = await snapshot()
            assert all(r["current_price"] is None for r in unavailable["items"] if r.get("local_tracking"))
            count = len(requests)
            await snapshot(); assert len(requests) == count
            clock["mono"] += 5; await snapshot(); await drain()
            clock["mono"] += 10; await snapshot(); await drain()
            count = len(requests); clock["mono"] += 100; await snapshot()
            assert len(requests) == count
            # A retired scope's delayed/cancelled response cannot enter the next generation.
            feeds["demo"] = dict(demo, token="retired-scope")
            started, gate = asyncio.Event(), asyncio.Event()
            async def retired(kwargs):
                if kwargs["api_key"] == "retired-scope":
                    started.set()
                    try: await gate.wait()
                    except asyncio.CancelledError: pass
                    return {"prices": [quote(bid="9", ask="10")]}
                return {"prices": [quote(bid="1.7", ask="1.70002"), quote("USD_JPY")]}
            http["handler"] = retired
            await snapshot(); await started.wait()
            feeds["demo"] = dict(demo, token="newest-scope")
            await snapshot(); await drain()
            newest = await snapshot()
            assert next(r for r in newest["items"] if r["id"] == target("market")["id"])["current_price"] == "1.70001"
            assert service.TRADE_CONTEXTS_PATH.read_bytes() == original
            # Removal remains durable while a reference read is in flight.
            clock["mono"] += 5
            started.clear(); gate.clear()
            async def held(kwargs):
                started.set(); await gate.wait()
                return {"prices": [quote(), quote("USD_JPY")]}
            http["handler"] = held
            await snapshot(); await started.wait()
            await service.remove_pepperstone_local_tracking(target("market"))
            gate.set(); await drain()
            service._upsert_calculator_trade_context(market)
            assert not any(r["id"] == target("market")["id"] for r in (await snapshot())["items"])
        finally:
            await service._shutdown_open_orders_jobs()
    asyncio.run(asyncio.wait_for(scenario(), 30))
    assert forbidden == []


def test_pepperstone_oanda_reference_price_rendering_preserves_fill_and_removal(_pepperstone_reference_state):
    service, market, target, fill_request, forbidden, reads, clock, feeds, demo, live, requests, http, quote, snapshot, drain = _pepperstone_reference_state
    # Give the existing broker row an exact accepted context so its mounted classification editor is exercised too.
    service._upsert_calculator_trade_context({"broker": "oanda", "account": "demo", "category": "forex", "instrument": "GBP_USD",
        "side": "buy", "order_id": "broker-order", "status": "ACTIVE", "timeframe": "5m", "setup": "Pullback"})
    async def snapshots():
        data = {"wall": clock["wall"]}
        try:
            data["pending"] = await snapshot(); await drain()
            data["fresh"] = await snapshot()
            persisted = service.TRADE_CONTEXTS_PATH.read_bytes()
            http["handler"] = lambda kwargs: {"prices": [quote(bid="1.20234", ask="1.20235"), quote("USD_JPY")]}
            clock["mono"] += 5; clock["wall"] += 5
            data["updating"] = await snapshot(); await drain()
            data["moved"] = await snapshot()
            assert service.TRADE_CONTEXTS_PATH.read_bytes() == persisted
            data["fill_ack"] = json.loads((await service.record_pepperstone_local_fill(fill_request())).body)
            assert "reference_price" not in data["fill_ack"]["item"]
            data["filled"] = await snapshot()
            persisted = service.TRADE_CONTEXTS_PATH.read_bytes()
            clock["wall"] += 31
            data["stale"] = await snapshot()
            http["handler"] = lambda kwargs: {"prices": [quote(tradeable=False), quote("USD_JPY", tradeable=False)]}
            clock["mono"] += 5; clock["wall"] += 5
            await snapshot(); await drain()
            data["closed"] = await snapshot()
            assert service.TRADE_CONTEXTS_PATH.read_bytes() == persisted
            feeds["demo"] = None
            data["unavailable"] = await snapshot(); await drain()
            feeds["live"] = dict(live)
            await snapshot(); await drain()
            data["live_fallback"] = await snapshot()
            data["remove_ack"] = json.loads((await service.remove_pepperstone_local_tracking(target("market"))).body)
            data["removed"] = await snapshot()
            return data
        finally:
            await service._shutdown_open_orders_jobs()
    data = asyncio.run(asyncio.wait_for(snapshots(), 20))
    assert forbidden == []
    assert next(r for r in data["fresh"]["items"] if r["id"] == "broker-order").get("classification_target")
    node = shutil.which("node")
    assert node
    headers = re.findall(r"<th>(.*?)</th>", service.OPEN_ORDERS_TEMPLATE)
    harness = r'''
const fs=require('fs'),assert=require('assert');
class Element {
  constructor(tag=''){this.tag=tag;this.children=[];this.parentNode=null;this.style={};this._text='';this.dataset={};this.handlers={};this.disabled=false;}
  set textContent(v){this.innerHTML='';this._text=String(v);} get textContent(){return this._text+this.children.map(c=>c.textContent).join('');}
  set innerHTML(v){this.children.forEach(c=>c.parentNode=null);this.children=[];this._text=String(v);}
  appendChild(c){this.insertBefore(c,null);return c;}
  insertBefore(c,b){if(c===b)return;if(c.parentNode)c.remove();this.children.splice(b?this.children.indexOf(b):this.children.length,0,c);c.parentNode=this;}
  remove(){if(this.parentNode){const p=this.parentNode;p.children.splice(p.children.indexOf(this),1);this.parentNode=null;}}
  addEventListener(e,f){this.handlers[e]=f;} setAttribute(k,v){this[k]=v;} querySelector(){return null;}
  click(){return this.disabled?undefined:this.handlers.click?.();} focus(){document.activeElement=this;}
}
const {data,headers}=JSON.parse(fs.readFileSync(0,'utf8'));let current=data.pending,release;
Date.now=()=>data.wall*1000;
const tbody=new Element('tbody'),table=new Element('table');table.querySelector=()=>tbody;
const elements={'open-orders-table':table};for(const id of ['open-orders-status','open-orders-empty','refresh-btn','open-orders-errors','open-orders-warnings'])elements[id]=new Element();
global.window={__OPEN_ORDERS_TESTING__:true,addEventListener(){}};
global.document={hidden:false,getElementById:id=>elements[id]||null,createElement:t=>new Element(t),addEventListener(){}};
global.BroadcastChannel=undefined;global.setInterval=()=>1;global.clearInterval=()=>{};
const requests=[],posts=[];const reply=body=>({ok:true,text:async()=>JSON.stringify(body)});
global.fetch=async(url,opts={})=>{
  requests.push(url);
  if(opts.method==='POST'){
    posts.push(url);
    if(url==='/api/open-orders/local-tracking/fill'){await new Promise(resolve=>release=resolve);return reply(data.fill_ack);}
    assert.strictEqual(url,'/api/open-orders/local-tracking/remove');current=data.removed;return reply(data.remove_ack);
  }
  if(url==='/api/calculator/order-expiry/status')return reply({schedules:[]});
  assert(url==='/api/open-orders'||url==='/api/open-orders/version');
  return reply(url.includes('/version')?{version:current.version,progress_revision:current.progress_revision}:current);
};
eval(fs.readFileSync(process.argv[1],'utf8'));
const walk=e=>[e,...e.children.flatMap(walk)],cell=(row,label)=>row.children[headers.indexOf(label)];
const find=(root,text)=>walk(root).find(e=>e.tag==='button'&&e.textContent===text);
const market=()=>tbody.children.find(row=>['Market plan','MT5 tracked position'].includes(cell(row,'Type').textContent)&&cell(row,'Account').textContent==='demo'&&cell(row,'Instrument').textContent==='EUR_USD');
const broker=()=>tbody.children.find(row=>cell(row,'Broker / Venue').textContent==='OANDA');
const entry=()=>cell(market(),'Entry / Order'),ref=()=>cell(market(),'Current / Trigger');
const flush=async()=>{for(let i=0;i<5;i++)await new Promise(resolve=>setImmediate(resolve));};
const checkSource=()=>{
  assert(ref().textContent.includes('OANDA mid'));assert(ref().textContent.startsWith('\u2248 '));
  assert(ref()['aria-label'].includes('Approximate OANDA midpoint; Pepperstone prices may differ.'));
  assert(ref().title.includes('Quote time: 2026-10-25T'));
  assert(cell(market(),'Broker / Venue').textContent.includes('Pepperstone'));assert.strictEqual(cell(market(),'Account').textContent,'demo');
};
(async()=>{
  await flush();assert(ref().textContent.includes('OANDA price unavailable'));
  current=data.fresh;await window.__openOrdersTestHooks.pollVersion();checkSource();assert(ref().textContent.includes('1.102345'));assert(ref().title.includes('demo (api-fxpractice.oanda.com)'));
  assert.strictEqual(cell(broker(),'Current / Trigger').textContent,'\u2014');
  find(entry(),'Record MT5 fill').click();const input=walk(entry()).find(e=>e.tag==='input');input.value='1.10234';input.handlers.input();
  const classification=walk(cell(broker(),'Timeframe')).find(e=>e.className==='classification-value');classification.click();
  const select=walk(cell(broker(),'Timeframe')).find(e=>e.tag==='select');select.value='15m';select.handlers.change();select.focus();
  for(const next of [data.updating,data.moved]){
    current=next;await window.__openOrdersTestHooks.pollVersion();
    assert.strictEqual(walk(entry()).find(e=>e.tag==='input'),input);assert.strictEqual(input.value,'1.10234');
    assert.strictEqual(walk(cell(broker(),'Timeframe')).find(e=>e.tag==='select'),select);assert.strictEqual(select.value,'15m');assert.strictEqual(document.activeElement,select);
  }
  assert(ref().textContent.includes('1.202345'));
  const saving=find(entry(),'Save MT5 fill').click();await flush();assert(input.disabled);
  release();await saving;
  assert(entry().textContent.includes('1.10234 (manual MT5 fill)'));assert(ref().textContent.includes('1.202345')); // Canonical fill acknowledgement must retain the transient reference.
  assert(cell(market(),'Stop Loss').textContent.includes('1.10134'));assert(cell(market(),'Take Profit').textContent.includes('1.10434'));
  assert(find(entry(),'Correct MT5 fill'));assert(find(cell(market(),'Action'),'Remove from LTT'));
  for(const next of [data.filled,data.stale,data.closed,data.unavailable,data.live_fallback]){
    current=next;await window.__openOrdersTestHooks.pollVersion();
    assert(entry().textContent.includes('1.10234 (manual MT5 fill)'));
    assert.strictEqual(walk(cell(broker(),'Timeframe')).find(e=>e.tag==='select'),select);assert.strictEqual(select.value,'15m');
    if(next===data.stale)assert(ref().textContent.includes('stale / last price'));
    if(next===data.closed)assert(ref().textContent.includes('last price / nontradeable'));
    if(next===data.unavailable)assert.strictEqual(ref().textContent,'OANDA price unavailable');
    if(next===data.live_fallback){checkSource();assert(ref().title.includes('live (api-fxtrade.oanda.com)'));}
  }
  await find(cell(market(),'Action'),'Remove from LTT').click();assert(!market());
  await window.__openOrdersTestHooks.pollVersion();assert(!market());
  assert.deepStrictEqual(posts,['/api/open-orders/local-tracking/fill','/api/open-orders/local-tracking/remove']);
  assert(!requests.some(url=>/amend|verify-action|\/close|force=1/.test(url)),JSON.stringify(requests));
  console.log('OANDA source/time/state labels, local fill/classification drafts and removal preserved');
})().catch(e=>{console.error(e);process.exit(1);});
'''
    result = subprocess.run([node, "-e", harness, str(ROOT / "render/static/open_orders.js")],
        input=json.dumps({"data": data, "headers": headers}), capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr


def test_render_profile_hides_open_orders_and_blocks_routes() -> None:
    render_service = _load_master_service("render_master_service_open_orders_render", "render")
    payload = json.loads(asyncio.run(render_service.list_scripts()).body.decode("utf-8"))
    names = {str(item.get("name")) for item in payload}
    assert "open-orders" not in names
    merged = asyncio.run(render_service.merged_open_orders_page())
    api = asyncio.run(render_service.list_open_orders())
    version = asyncio.run(render_service.open_orders_version())
    assert merged.status_code == 410
    assert api.status_code == 410
    assert version.status_code == 410


def test_merged_open_orders_route_returns_html() -> None:
    response = asyncio.run(master_service.merged_open_orders_page())
    assert response.status_code == 200
    html = response.body.decode("utf-8")
    assert "Open Orders and Positions" in html
    assert 'id="refresh-btn"' in html
    assert 'id="open-orders-status"' in html
    assert 'id="open-orders-errors"' in html
    assert 'id="open-orders-warnings"' in html
    assert 'id="open-orders-empty"' in html
    assert "No open orders or positions." in html
    assert "No open orders, positions, or pending webhooks." not in html
    assert 'id="open-orders-table"' in html
    assert 'id="webhook-attempts-table"' not in html
    assert "<th>Test</th>" in html
    assert "/static/open_orders.js?v=" in html


def test_open_orders_headers_and_rendered_cells_have_exact_alignment() -> None:
    html = asyncio.run(master_service.merged_open_orders_page()).body.decode("utf-8")
    header_row = re.search(r'<table id="open-orders-table">.*?<thead>\s*<tr>(.*?)</tr>', html, re.DOTALL)
    assert header_row
    headers = re.findall(r"<th[^>]*>(.*?)</th>", header_row.group(1), re.DOTALL)
    assert headers == [
        "Broker / Venue",
        "Account",
        "Asset",
        "Category",
        "Side",
        "Order Type",
        "Instrument",
        "Stop-loss Ticks",
        "Target Mode",
        "Take-profit Ticks",
        "Risk Mode",
        "Risk Value",
        "Risk / Reward",
        "Timeframe",
        "Test",
        "Setup",
        "Pattern",
        "EMA",
        "VWAP",
        "ATH / ATL",
        "Round Number",
        "Webhook Mode",
        "Webhook Status",
        "Planned Entry",
        "Planned Stop",
        "Planned Target",
        "Type",
        "Size",
        "Entry / Order",
        "Current / Trigger",
        "Stop Loss",
        "Take Profit",
        "Leverage / Margin",
        "Funding paid",
        "Funding received",
        "Net funding",
        "Opened",
        "Status",
        "Action",
    ]

    js = (ROOT / "render" / "static" / "open_orders.js").read_text(encoding="utf-8")
    rendered_values = re.search(
        r"\[(item\.venue\|\|item\.broker,resolveAccountLabel\(item\).*?,item\.status)\]\.forEach",
        js,
    )
    assert rendered_values
    assert rendered_values.group(1).split(",") == [
        "item.venue||item.broker",
        "resolveAccountLabel(item)",
        "item.asset",
        "item.category",
        "item.side",
        "item.order_type",
        "item.instrument",
        "item.stop_loss_ticks",
        "item.target_mode_display",
        "item.take_profit_ticks",
        "item.risk_mode_display",
        "item.risk_value_display",
        "item.risk_reward",
        "item.timeframe",
        "item.is_test_trade",
        "item.setup",
        "item.pattern",
        "item.ema",
        "item.vwap",
        "item.aths_atls",
        "item.round_number",
        "item.webhook_mode",
        "item.webhook_status",
        "item.planned_entry_price",
        "item.planned_stop_price",
        "item.planned_target_price",
        "item.type",
        "item.size",
        "item.entry_price||item.order_price",
        "item.current_price",
        "item.stop_loss",
        "item.take_profit",
        "item.leverage",
        "item.type==='Position'?item.funding_paid:null",
        "item.type==='Position'?item.funding_received:null",
        "item.type==='Position'?item.net_funding:null",
        "formatTimestamp(item.opened_at)",
        "item.status",
    ]
    assert "renderActionCell(item,actionTd,{allowAction:true}); row.appendChild(actionTd); tbody.appendChild(row);" in js
    assert len(headers) == len(rendered_values.group(1).split(",")) + 1 == 39
    assert headers[-1] == "Action"


def test_bybit_open_position_funding_uses_current_lifecycle_and_reports_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    html = asyncio.run(master_service.merged_open_orders_page()).body.decode("utf-8")
    js = (ROOT / "render" / "static" / "open_orders.js").read_text(encoding="utf-8")
    for heading in ("Funding paid", "Funding received", "Net funding"):
        assert f"<th>{heading}</th>" in html
    assert "item.type==='Position'?item.funding_paid:null" in js
    assert "item.type==='Position'?item.funding_received:null" in js
    assert "item.type==='Position'?item.net_funding:null" in js

    monkeypatch.setattr(master_service.time, "time", lambda: 10.0)
    master_service._BYBIT_OPEN_FUNDING_CACHE.clear()
    executions = [
        {"symbol": "BTCUSDT", "positionIdx": 0, "side": "Buy", "execQty": "1", "execTime": "1100", "execId": "e1"},
        {"symbol": "BTCUSDT", "positionIdx": 0, "side": "Sell", "execQty": "1", "execTime": "1200", "execId": "e2"},
        {"symbol": "BTCUSDT", "positionIdx": 0, "side": "Buy", "execQty": "1", "execTime": "2000", "execId": "e3"},
        {"symbol": "BTCUSDT", "positionIdx": 0, "side": "Buy", "execQty": "1", "execTime": "2100", "execId": "e4"},
        {"symbol": "BTCUSDT", "positionIdx": 0, "side": "Sell", "execQty": ".5", "execTime": "2200", "execId": "e5"},
        {"symbol": "BTCUSDT", "positionIdx": 0, "side": "Buy", "execQty": ".5", "execTime": "2300", "execId": "e6"},
    ]

    async def fake_executions(**_kwargs):
        return executions

    transactions = [
        {"transactionId": "old", "transactionTime": "1900", "symbol": "BTCUSDT", "currency": "USDT", "funding": "9"},
        {"transactionId": "received", "transactionTime": "3000", "symbol": "BTCUSDT", "currency": "USDT", "funding": ".30"},
        {"transactionId": "paid", "transactionTime": "4000", "symbol": "BTCUSDT", "currency": "USDT", "funding": "-.10"},
        {"transactionId": "currency", "transactionTime": "5000", "symbol": "BTCUSDT", "currency": "USDC", "funding": "1"},
    ]

    async def fake_transactions(**_kwargs):
        return {"result": {"list": transactions, "nextPageCursor": ""}}

    monkeypatch.setattr(master_service, "_fetch_bybit_executions_chunked", fake_executions)
    monkeypatch.setattr(master_service, "_fetch_bybit_transaction_log", fake_transactions)
    position = {
        "type": "Position", "account": "demo", "category": "linear", "instrument": "BTCUSDT",
        "position_idx": 0, "side": "Buy", "size": 2, "opened_at": 1000, "settlement_currency": "USDT",
    }
    warnings = asyncio.run(
        master_service._enrich_bybit_open_position_funding(
            [position], base_url="https://api-testnet.bybit.com", api_key="KEY", api_secret="SECRET", account_context="demo"
        )
    )
    assert warnings == []
    assert position["funding_lifecycle_started_at"] == 2000
    assert position["funding_paid"] == pytest.approx(0.10)
    assert position["funding_received"] == pytest.approx(0.30)
    assert position["net_funding"] == pytest.approx(0.20)

    master_service._BYBIT_OPEN_FUNDING_CACHE.clear()

    async def failed_transactions(**_kwargs):
        raise RuntimeError("api_key=KEY api_secret=SECRET upstream unavailable")

    monkeypatch.setattr(master_service, "_fetch_bybit_transaction_log", failed_transactions)
    unknown = dict(position)
    unknown.update({"funding_paid": 0, "funding_received": 0, "net_funding": 0})
    warning_rows = asyncio.run(
        master_service._enrich_bybit_open_position_funding(
            [unknown], base_url="https://api-testnet.bybit.com", api_key="KEY", api_secret="SECRET", account_context="demo"
        )
    )
    assert unknown["funding_paid"] is None
    assert unknown["funding_received"] is None
    assert unknown["net_funding"] is None
    assert warning_rows and "KEY" not in str(warning_rows) and "SECRET" not in str(warning_rows)


def test_oanda_open_item_values_align_with_open_orders_columns(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_fetch_oanda_json(*, endpoint: str, **_kwargs):
        if endpoint.endswith("/openTrades"):
            return {
                "trades": [
                    {
                        "id": "trade-1",
                        "instrument": "EUR_USD",
                        "currentUnits": "1000",
                        "price": "1.0800",
                        "currentPrice": "1.0810",
                        "openTime": "2026-07-25T01:02:03Z",
                        "state": "OPEN",
                    }
                ]
            }
        return {"orders": []}

    monkeypatch.setattr(master_service, "_fetch_oanda_json", fake_fetch_oanda_json)
    monkeypatch.setattr(
        master_service,
        "_lookup_trade_context_for_open_item",
        lambda _item: {"timeframe": "15 minutes", "is_test_trade": True},
    )

    payload = asyncio.run(
        master_service._collect_oanda_open_items(
            base_url="https://api-fxpractice.oanda.test",
            account_id="demo-account",
            api_key="token",
            account_context="demo",
        )
    )

    item = payload["items"][0]
    assert item["category"] == "forex"
    assert item["instrument"] == "EUR_USD"
    assert item["timeframe"] == "15 minutes"
    assert item["is_test_trade"] == "Yes"


@pytest.mark.parametrize(
    ("failed_suffix", "successful_item_type"),
    [
        ("/openTrades", "Order"),
        ("/pendingOrders", "Position"),
    ],
)
def test_collect_oanda_open_items_reports_each_required_endpoint_failure(
    monkeypatch: pytest.MonkeyPatch,
    failed_suffix: str,
    successful_item_type: str,
) -> None:
    async def fake_fetch_oanda_json(*, endpoint: str, **_kwargs):
        if endpoint.endswith(failed_suffix):
            request = master_service.httpx.Request(
                "GET",
                f"https://demo.oanda.test{endpoint}",
            )
            raise master_service.httpx.ReadTimeout("", request=request)
        if endpoint.endswith("/openTrades"):
            return {
                "trades": [
                    {
                        "id": "trade-success",
                        "instrument": "EUR_USD",
                        "currentUnits": "1000",
                        "state": "OPEN",
                    }
                ]
            }
        return {
            "orders": [
                {
                    "id": "order-success",
                    "instrument": "EUR_USD",
                    "units": "1000",
                    "state": "PENDING",
                }
            ]
        }

    monkeypatch.setattr(master_service, "_fetch_oanda_json", fake_fetch_oanda_json)
    monkeypatch.setattr(
        master_service,
        "_lookup_trade_context_for_open_item",
        lambda _item: None,
    )

    payload = asyncio.run(
        master_service._collect_oanda_open_items(
            base_url="https://demo.oanda.test",
            account_id="CFG-DEMO",
            api_key="token",
            account_context="demo",
        )
    )

    assert [item["type"] for item in payload["items"]] == [successful_item_type]
    assert len(payload["errors"]) == 1
    assert payload["errors"][0]["endpoint"].endswith(failed_suffix)
    assert "demo/CFG-DEMO" in payload["errors"][0]["message"]


def _stub_open_orders_sources(
    monkeypatch: pytest.MonkeyPatch,
    *,
    discovery_results: dict[str, object] | None = None,
    collect_override=None,
) -> list[tuple[str, str]]:
    discovery_results = discovery_results or {}
    collected_accounts: list[tuple[str, str]] = []

    def fake_oanda_config(account: str) -> dict[str, str]:
        return {
            "account_id": f"CFG-{account.upper()}",
            "token": f"TOKEN-{account.upper()}",
            "base_url": f"https://{account}.oanda.test",
        }

    async def fake_discovery(*, base_url: str, **_kwargs):
        account = "demo" if "demo." in base_url else "live"
        result = discovery_results.get(account, [])
        if isinstance(result, Exception):
            raise result
        return result

    async def fake_collect(*, account_context: str, account_id: str, **kwargs):
        collected_accounts.append((account_context, account_id))
        if collect_override is not None:
            overridden = await collect_override(
                account_context=account_context,
                account_id=account_id,
                **kwargs,
            )
            if overridden is not None:
                return overridden
        return {
            "items": [
                {
                    "broker": "OANDA",
                    "account": account_context,
                    "category": "forex",
                    "instrument": f"{account_context.upper()}_{account_id}",
                    "type": "Order",
                    "id": f"oanda-{account_context}-{account_id}",
                    "status": "PENDING",
                }
            ],
            "errors": [],
        }

    async def fake_bybit_collect(*, account_context: str, **_kwargs):
        if account_context != "live":
            return {"items": [], "errors": []}
        return {
            "items": [
                {
                    "broker": "Bybit",
                    "account": "live",
                    "category": "linear",
                    "instrument": "BTCUSDT",
                    "type": "Order",
                    "id": "bybit-live-order",
                    "status": "New",
                }
            ],
            "errors": [],
        }

    monkeypatch.setattr(master_service, "_get_oanda_config", fake_oanda_config)
    monkeypatch.setattr(master_service, "_get_cached_oanda_accounts", fake_discovery)
    monkeypatch.setattr(master_service, "_collect_oanda_open_items", fake_collect)
    monkeypatch.setattr(
        master_service,
        "resolve_bybit_credentials_for",
        lambda account: (
            account,
            f"KEY-{account}",
            f"SECRET-{account}",
            f"https://{account}.bybit.test",
            "test",
        ),
    )
    monkeypatch.setattr(master_service, "_collect_bybit_open_items", fake_bybit_collect)
    monkeypatch.setattr(master_service, "_load_pending_webhooks", lambda: [])
    monkeypatch.setattr(master_service, "_load_bounce_traders", lambda: [])
    monkeypatch.setattr(
        master_service.script_manager,
        "get",
        lambda _name: type("S", (), {"is_running": False})(),
    )
    return collected_accounts


def _discovery_timeout() -> Exception:
    return master_service.OandaAccountDiscoveryError(
        failure_kind="timeout",
        attempts=3,
        timeout_s=6.0,
        error_type="ReadTimeout",
    )


def test_discovery_timeout_without_cache_keeps_configured_oanda_and_bybit_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    collected = _stub_open_orders_sources(
        monkeypatch,
        discovery_results={"demo": _discovery_timeout()},
    )

    payload = json.loads(
        asyncio.run(master_service.list_open_orders(force=True)).body.decode("utf-8")
    )

    item_ids = {item["id"] for item in payload["items"]}
    assert "oanda-demo-CFG-DEMO" in item_ids
    assert "bybit-live-order" in item_ids
    assert ("demo", "CFG-DEMO") in collected
    assert payload["stale"] is False
    assert payload["errors"] == []
    assert payload["error_count"] == 0
    assert payload["warning_count"] == 1
    assert payload["source_counts"]["errors"] == 0
    assert payload["source_counts"]["warnings"] == 1
    warning = payload["warnings"][0]
    assert warning["endpoint"] == "/v3/accounts"
    assert "timed out after 3 attempts" in warning["message"]
    assert "only the configured account's current open trades and pending orders were confirmed" in warning["message"]
    assert "TOKEN-DEMO" not in warning["message"]
    assert "https://" not in warning["message"]


def test_discovery_timeout_uses_last_known_good_ids_only_for_current_refresh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stale_discovery = master_service.OandaAccountDiscoveryResult(
        accounts=[{"id": "SECONDARY-DEMO", "tags": ["MT4"]}],
        cache_state="stale",
        fetched_at=master_service.time.time() - 3600,
        discovery_error=_discovery_timeout(),
    )
    collected = _stub_open_orders_sources(
        monkeypatch,
        discovery_results={"demo": stale_discovery},
    )

    payload = json.loads(
        asyncio.run(master_service.list_open_orders(force=True)).body.decode("utf-8")
    )

    assert ("demo", "CFG-DEMO") in collected
    assert ("demo", "SECONDARY-DEMO") in collected
    item_ids = {item["id"] for item in payload["items"]}
    assert "oanda-demo-CFG-DEMO" in item_ids
    assert "oanda-demo-SECONDARY-DEMO" in item_ids
    assert "bybit-live-order" in item_ids
    assert payload["stale"] is False
    assert payload["error_count"] == 0
    assert payload["warning_count"] == 1
    assert "last-known-good owned-account list" in payload["warnings"][0]["message"]
    assert "current open trades and pending orders were requested" in payload["warnings"][0]["message"]


def test_oanda_account_cache_returns_bounded_last_known_good_after_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base_url = "https://demo.oanda.test"
    token = "cache-token-that-must-not-appear"
    cache_key = master_service.hashlib.sha256(
        f"{base_url}|{token}".encode("utf-8")
    ).hexdigest()
    now = master_service.time.time()
    master_service._OANDA_ACCOUNTS_CACHE.clear()
    master_service._OANDA_ACCOUNTS_INFLIGHT.clear()
    master_service._OANDA_ACCOUNTS_CACHE[cache_key] = {
        "fetched_at": now - 120,
        "fresh_until": now - 1,
        "stale_until": now + 60,
        "accounts": [{"id": "SECONDARY-DEMO"}],
    }

    async def fail_discovery(**_kwargs):
        raise _discovery_timeout()

    monkeypatch.setattr(master_service, "_list_oanda_accounts", fail_discovery)
    result = asyncio.run(
        master_service._get_cached_oanda_accounts(
            base_url=base_url,
            api_key=token,
        )
    )

    assert result.cache_state == "stale"
    assert result.accounts == [{"id": "SECONDARY-DEMO"}]
    assert isinstance(result.discovery_error, master_service.OandaAccountDiscoveryError)
    assert token not in str(result.discovery_error)
    master_service._OANDA_ACCOUNTS_CACHE.clear()
    master_service._OANDA_ACCOUNTS_INFLIGHT.clear()


def test_oanda_account_cache_does_not_mask_nontransient_discovery_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base_url = "https://demo.oanda.test"
    token = "cache-token"
    cache_key = master_service.hashlib.sha256(
        f"{base_url}|{token}".encode("utf-8")
    ).hexdigest()
    now = master_service.time.time()
    master_service._OANDA_ACCOUNTS_CACHE.clear()
    master_service._OANDA_ACCOUNTS_INFLIGHT.clear()
    master_service._OANDA_ACCOUNTS_CACHE[cache_key] = {
        "fetched_at": now - 120,
        "fresh_until": now - 1,
        "stale_until": now + 60,
        "accounts": [{"id": "SECONDARY-DEMO"}],
    }
    auth_failure = master_service.OandaAccountDiscoveryError(
        failure_kind="http",
        attempts=1,
        timeout_s=6.0,
        error_type="HTTPStatusError",
        http_status=401,
    )

    async def fail_discovery(**_kwargs):
        raise auth_failure

    monkeypatch.setattr(master_service, "_list_oanda_accounts", fail_discovery)
    with pytest.raises(master_service.OandaAccountDiscoveryError) as exc_info:
        asyncio.run(
            master_service._get_cached_oanda_accounts(
                base_url=base_url,
                api_key=token,
            )
        )

    assert exc_info.value.http_status == 401
    master_service._OANDA_ACCOUNTS_CACHE.clear()
    master_service._OANDA_ACCOUNTS_INFLIGHT.clear()


def test_concurrent_oanda_account_discovery_requests_share_one_refresh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = {"count": 0}
    master_service._OANDA_ACCOUNTS_CACHE.clear()
    master_service._OANDA_ACCOUNTS_INFLIGHT.clear()

    async def successful_discovery(**_kwargs):
        calls["count"] += 1
        await asyncio.sleep(0)
        return [{"id": "CFG-DEMO"}]

    async def run_concurrently():
        return await asyncio.gather(
            master_service._get_cached_oanda_accounts(
                base_url="https://demo.oanda.test",
                api_key="token",
            ),
            master_service._get_cached_oanda_accounts(
                base_url="https://demo.oanda.test",
                api_key="token",
            ),
        )

    monkeypatch.setattr(master_service, "_list_oanda_accounts", successful_discovery)
    results = asyncio.run(run_concurrently())

    assert calls["count"] == 1
    assert [result.accounts for result in results] == [
        [{"id": "CFG-DEMO"}],
        [{"id": "CFG-DEMO"}],
    ]
    master_service._OANDA_ACCOUNTS_CACHE.clear()
    master_service._OANDA_ACCOUNTS_INFLIGHT.clear()


@pytest.mark.parametrize(
    ("failed_endpoint", "successful_type"),
    [
        ("/v3/accounts/{accountID}/openTrades", "Order"),
        ("/v3/accounts/{accountID}/pendingOrders", "Position"),
    ],
)
def test_configured_oanda_endpoint_failure_is_blocking_and_preserves_partial_rows(
    monkeypatch: pytest.MonkeyPatch,
    failed_endpoint: str,
    successful_type: str,
) -> None:
    async def collect_override(*, account_context: str, account_id: str, **_kwargs):
        if account_context != "demo" or account_id != "CFG-DEMO":
            return None
        return {
            "items": [
                {
                    "broker": "OANDA",
                    "account": "demo",
                    "category": "forex",
                    "instrument": "EUR_USD",
                    "type": successful_type,
                    "id": "oanda-partial-success",
                    "status": "OPEN",
                }
            ],
            "errors": [
                {
                    "endpoint": failed_endpoint,
                    "message": (
                        f"OANDA {failed_endpoint} timed out for demo/CFG-DEMO "
                        "after bounded retries"
                    ),
                }
            ],
        }

    _stub_open_orders_sources(monkeypatch, collect_override=collect_override)
    payload = json.loads(
        asyncio.run(master_service.list_open_orders(force=True)).body.decode("utf-8")
    )

    item_ids = {item["id"] for item in payload["items"]}
    assert "oanda-partial-success" in item_ids
    assert "bybit-live-order" in item_ids
    assert payload["stale"] is True
    assert payload["error_count"] == 1
    assert payload["warning_count"] == 0
    assert payload["errors"][0]["account_id"] == "CFG-DEMO"
    assert payload["errors"][0]["endpoint"] == failed_endpoint


def test_discovered_secondary_account_failure_is_blocking_but_preserves_other_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def collect_override(*, account_context: str, account_id: str, **_kwargs):
        if account_context != "demo" or account_id != "SECONDARY-DEMO":
            return None
        return {
            "items": [],
            "errors": [
                {
                    "endpoint": "/v3/accounts/{accountID}/pendingOrders",
                    "message": "OANDA pending-orders refresh failed for demo/SECONDARY-DEMO",
                }
            ],
        }

    _stub_open_orders_sources(
        monkeypatch,
        discovery_results={"demo": [{"id": "SECONDARY-DEMO"}]},
        collect_override=collect_override,
    )
    payload = json.loads(
        asyncio.run(master_service.list_open_orders(force=True)).body.decode("utf-8")
    )

    item_ids = {item["id"] for item in payload["items"]}
    assert "oanda-demo-CFG-DEMO" in item_ids
    assert "bybit-live-order" in item_ids
    assert payload["stale"] is True
    assert payload["error_count"] == 1
    assert payload["warning_count"] == 0
    assert payload["errors"][0]["account_id"] == "SECONDARY-DEMO"
    assert payload["errors"][0]["endpoint"].endswith("/pendingOrders")


def test_oanda_discovery_timeout_retries_are_bounded_and_diagnostics_are_sanitized(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = {"count": 0}
    sleeps: list[float] = []
    token = "oanda-token-that-must-not-appear"
    base_url = "https://demo.oanda.test"

    class TimeoutClient:
        def __init__(self, *_args, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, _exc_type, _exc, _tb):
            return False

        async def get(self, url, **_kwargs):
            calls["count"] += 1
            request = master_service.httpx.Request("GET", url)
            raise master_service.httpx.ReadTimeout(
                f"api_key={token} {base_url}?signature=hidden",
                request=request,
            )

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    monkeypatch.setattr(master_service.httpx, "AsyncClient", TimeoutClient)
    monkeypatch.setattr(master_service.asyncio, "sleep", fake_sleep)

    with pytest.raises(master_service.OandaAccountDiscoveryError) as exc_info:
        asyncio.run(
            master_service._list_oanda_accounts(
                base_url=base_url,
                api_key=token,
            )
        )

    message = str(exc_info.value)
    assert calls["count"] == 3
    assert len(sleeps) == 2
    assert exc_info.value.failure_kind == "timeout"
    assert exc_info.value.attempts == 3
    assert "6.0s timeout per attempt" in message
    assert "after 3 attempts" in message
    assert token not in message
    assert base_url not in message
    assert "signature=hidden" not in message


def test_open_orders_js_uses_version_polling_and_force_query_refresh() -> None:
    js = (ROOT / "render" / "static" / "open_orders.js").read_text(encoding="utf-8")
    assert "setInterval(" in js
    assert "visibilitychange" in js
    assert "POLL_MS" in js
    assert "/api/open-orders/version" in js
    assert "/api/open-orders?force=1" in js
    assert "/api/calculator/webhook-attempts?limit=20" not in js
    assert "Unknown source error" not in js
    assert "const formattedErrors=formatSourceErrors(errors);" in js
    assert "retCode=${retCode}" in js
    assert "retMsg=${retMsg}" in js


def test_bybit_signed_get_retries_empty_message_timeout_with_safe_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = {"count": 0}
    sleeps: list[float] = []
    base_url = "https://api.bybit.test"
    api_key = "test-api-key-that-must-not-appear"
    api_secret = "test-api-secret-that-must-not-appear"
    monkeypatch.setattr(master_service, "BYBIT_SIGNED_REQUEST_MAX_RETRIES", 2)
    monkeypatch.setitem(
        master_service._BYBIT_TIME_OFFSET_CACHE,
        base_url,
        {
            "synced_at": int(master_service.time.time() * 1000),
            "offset_ms": 0,
            "rtt_ms": 0,
        },
    )

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    class TimeoutClient:
        def __init__(self, *_args, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, _exc_type, _exc, _tb):
            return False

        async def get(self, *_args, **_kwargs):
            calls["count"] += 1
            raise master_service.httpx.ReadTimeout("")

    monkeypatch.setattr(master_service.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(master_service.httpx, "AsyncClient", TimeoutClient)

    with pytest.raises(master_service.BybitSignedGETError) as exc_info:
        asyncio.run(
            master_service._bybit_signed_get(
                base_url=base_url,
                api_key=api_key,
                api_secret=api_secret,
                path="/v5/position/list",
                params={"category": "linear", "settleCoin": "USDT"},
                timeout_s=4.0,
            )
        )

    message = str(exc_info.value)
    assert calls["count"] == 2
    assert sleeps
    assert "timeout" in message.lower()
    assert "path=/v5/position/list" in message
    assert "ReadTimeout" in message
    assert api_key not in message
    assert api_secret not in message
    assert base_url not in message


def test_bybit_signed_get_http_error_keeps_safe_status_and_api_diagnostics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base_url = "https://api.bybit.test"
    api_key = "http-test-key"
    api_secret = "http-test-secret"
    monkeypatch.setattr(master_service, "BYBIT_SIGNED_REQUEST_MAX_RETRIES", 1)
    monkeypatch.setitem(
        master_service._BYBIT_TIME_OFFSET_CACHE,
        base_url,
        {
            "synced_at": int(master_service.time.time() * 1000),
            "offset_ms": 0,
            "rtt_ms": 0,
        },
    )

    class ErrorResponse:
        status_code = 503
        content = b"upstream unavailable"

        @property
        def text(self) -> str:
            return json.dumps(self.json())

        def json(self):
            return {
                "retCode": 10000,
                "retMsg": (
                    f"Server unavailable api_key={api_key} secret={api_secret} "
                    "https://api.bybit.test/v5/position/list?signature=hidden"
                ),
            }

    class ErrorClient:
        def __init__(self, *_args, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, _exc_type, _exc, _tb):
            return False

        async def get(self, *_args, **_kwargs):
            return ErrorResponse()

    monkeypatch.setattr(master_service.httpx, "AsyncClient", ErrorClient)

    with pytest.raises(master_service.BybitSignedGETError) as exc_info:
        asyncio.run(
            master_service._bybit_signed_get(
                base_url=base_url,
                api_key=api_key,
                api_secret=api_secret,
                path="/v5/position/list",
                params={"category": "linear", "settleCoin": "USDT"},
            )
        )

    exc = exc_info.value
    message = str(exc)
    assert exc.http_status == 503
    assert exc.ret_code == 10000
    assert "http_status=503" in message
    assert "retCode=10000" in message
    assert "retMsg=Server unavailable" in message
    assert api_key not in message
    assert api_secret not in message
    assert "signature=hidden" not in message
    assert base_url not in message


def test_bybit_diagnostic_sanitizer_redacts_quoted_secret_fields() -> None:
    raw = (
        '{"signature":"quoted-signature", "api_key": "quoted-key", '
        "'api_secret': 'quoted secret value', "
        '"x-bapi-sign":"quoted-header-signature"}'
    )

    sanitized = master_service._safe_bybit_diagnostic_text(raw)

    assert sanitized.count("[redacted]") == 4
    assert "quoted-signature" not in sanitized
    assert "quoted-key" not in sanitized
    assert "quoted secret value" not in sanitized
    assert "quoted-header-signature" not in sanitized


def test_broker_diagnostic_sanitizer_redacts_generic_bearer_and_token_fields() -> None:
    raw = (
        "Authorization: Bearer never-show-this "
        "access_token=also-never-show token='nor-this'"
    )

    sanitized = master_service._safe_bybit_diagnostic_text(raw)

    assert "never-show-this" not in sanitized
    assert "also-never-show" not in sanitized
    assert "nor-this" not in sanitized
    assert sanitized.count("[redacted]") >= 3


def test_bybit_position_and_order_errors_identify_source_and_settlement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def empty_timeout(**_kwargs):
        raise master_service.httpx.ReadTimeout("")

    monkeypatch.setattr(master_service, "_bybit_signed_get", empty_timeout)

    _positions, position_errors = asyncio.run(
        master_service._fetch_bybit_positions_for_category(
            base_url="https://api.bybit.test",
            api_key="key",
            api_secret="secret",
            category="linear",
            account_context="live",
        )
    )
    _orders, order_errors = asyncio.run(
        master_service._fetch_bybit_orders_for_category(
            base_url="https://api.bybit.test",
            api_key="key",
            api_secret="secret",
            category="linear",
            account_context="live",
        )
    )

    assert {entry["settlement_coin"] for entry in position_errors} == {"USDT", "USDC"}
    assert {entry["settlement_coin"] for entry in order_errors} == {"USDT", "USDC"}
    assert all(entry["source_type"] == "positions" for entry in position_errors)
    assert all(entry["endpoint"] == "/v5/position/list" for entry in position_errors)
    assert all(entry["source_type"] == "orders" for entry in order_errors)
    assert all(entry["endpoint"] == "/v5/order/realtime" for entry in order_errors)
    for entry in [*position_errors, *order_errors]:
        assert entry["account"] == "live"
        assert entry["category"] == "linear"
        assert "timeout" in entry["message"].lower()
        assert entry["message"].strip()


def test_collect_bybit_open_items_preserves_partial_position_and_order_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def partial_signed_get(*, path: str, params: dict[str, str], **_kwargs):
        if params.get("category") == "linear" and params.get("settleCoin") == "USDC":
            if path == "/v5/position/list":
                raise master_service.httpx.ReadTimeout("")
            return {
                "result": {
                    "list": [
                        {
                            "symbol": "ETHUSDC",
                            "orderId": "order-usdc",
                            "orderStatus": "New",
                            "side": "Buy",
                            "qty": "2",
                        }
                    ]
                }
            }
        if params.get("category") == "linear" and params.get("settleCoin") == "USDT":
            if path == "/v5/order/realtime":
                raise master_service.httpx.ConnectError("")
            return {
                "result": {
                    "list": [
                        {
                            "symbol": "BTCUSDT",
                            "positionId": "position-usdt",
                            "side": "Buy",
                            "size": "1",
                        }
                    ]
                }
            }
        return {"result": {"list": []}}

    monkeypatch.setattr(master_service, "_bybit_signed_get", partial_signed_get)
    monkeypatch.setattr(master_service, "_lookup_trade_context_for_open_item", lambda _item: None)

    payload = asyncio.run(
        master_service._collect_bybit_open_items(
            base_url="https://api.bybit.test",
            api_key="key",
            api_secret="secret",
            account_context="live",
        )
    )

    assert {(row["type"], row["instrument"]) for row in payload["items"]} == {
        ("Position", "BTCUSDT"),
        ("Order", "ETHUSDC"),
    }
    assert {(entry["source_type"], entry["settlement_coin"]) for entry in payload["errors"]} == {
        ("positions", "USDC"),
        ("orders", "USDT"),
    }


def test_open_orders_browser_renders_meaningful_source_errors_without_secrets() -> None:
    node = shutil.which("node")
    assert node, "node is required for browser rendering regression"
    js_path = ROOT / "render" / "static" / "open_orders.js"
    source_errors = [
        {
            "broker": "Bybit",
            "account": "live",
            "category": "linear",
            "source_type": "positions",
            "settlement_coin": "USDT",
            "endpoint": "https://api.bybit.test/v5/position/list?api_key=should-not-render&signature=hidden",
            "error_type": "ReadTimeout",
            "message": "",
        },
        {
            "broker": "Bybit",
            "account": "demo",
            "category": "inverse",
            "source_type": "orders",
            "settlement_coin": "n/a",
            "endpoint": "/v5/order/realtime",
            "http_status": 403,
            "retCode": 10004,
            "retMsg": "signature error",
            "message": "Bybit API request failed:",
        },
    ]
    harness = f"""
const fs = require('fs');
const errorsList = {{children: [], innerHTML: '', appendChild(node) {{ this.children.push(node); }}}};
const errorsBox = {{style: {{}}, querySelector() {{ return errorsList; }}}};
const tbody = {{innerHTML: '', children: [], appendChild(node) {{ this.children.push(node); }}}};
const table = {{querySelector() {{ return tbody; }}}};
const refreshButton = {{addEventListener() {{}}}};
const statusBadge = {{textContent: ''}};
const emptyState = {{style: {{}}}};
const elements = {{
  'refresh-btn': refreshButton,
  'open-orders-status': statusBadge,
  'open-orders-table': table,
  'open-orders-empty': emptyState,
  'open-orders-errors': errorsBox,
}};
global.window = {{}};
global.document = {{
  hidden: true,
  getElementById(id) {{ return elements[id] || null; }},
  addEventListener() {{}},
  createElement(tag) {{
    return {{
      tagName: tag,
      children: [],
      style: {{}},
      textContent: '',
      appendChild(node) {{ this.children.push(node); }},
      addEventListener() {{}},
    }};
  }},
}};
global.fetch = async () => ({{
  ok: true,
  status: 200,
  statusText: 'OK',
  text: async () => JSON.stringify({{items: [], errors: {json.dumps(source_errors)}}}),
}});
eval(fs.readFileSync({json.dumps(str(js_path))}, 'utf8'));
setTimeout(() => {{
  console.log(JSON.stringify(errorsList.children.map((node) => node.textContent)));
}}, 25);
"""
    result = subprocess.run(
        [node, "-e", harness],
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    )
    rendered = json.loads(result.stdout.strip().splitlines()[-1])

    assert len(rendered) == 2
    assert "Bybit live linear positions settleCoin=USDT /v5/position/list" in rendered[0]
    assert "ReadTimeout reported without diagnostic text" in rendered[0]
    assert "Bybit demo inverse orders settleCoin=n/a /v5/order/realtime" in rendered[1]
    assert "HTTP 403" in rendered[1]
    assert "retCode=10004" in rendered[1]
    assert "retMsg=signature error" in rendered[1]
    assert "should-not-render" not in " ".join(rendered)
    assert "signature=hidden" not in " ".join(rendered)
    assert all(not line.rstrip().endswith(":") for line in rendered)


def test_open_orders_browser_renders_warnings_separately_from_blocking_errors() -> None:
    node = shutil.which("node")
    assert node, "node is required for browser rendering regression"
    js_path = ROOT / "render" / "static" / "open_orders.js"
    harness = f"""
const fs = require('fs');
class Element {{
  constructor() {{
    this.children = [];
    this.handlers = {{}};
    this.style = {{}};
    this.textContent = '';
    this.innerHTML = '';
  }}
  appendChild(node) {{ this.children.push(node); return node; }}
  addEventListener(event, handler) {{ this.handlers[event] = handler; }}
  querySelector() {{ return null; }}
}}
const refreshButton = new Element();
const statusBadge = new Element();
const tbody = new Element();
const table = new Element();
table.querySelector = () => tbody;
const errorsBox = new Element();
const errorsList = new Element();
errorsBox.querySelector = () => errorsList;
const warningsBox = new Element();
const warningsList = new Element();
warningsBox.querySelector = () => warningsList;
const elements = {{
  'refresh-btn': refreshButton,
  'open-orders-status': statusBadge,
  'open-orders-table': table,
  'open-orders-empty': new Element(),
  'open-orders-errors': errorsBox,
  'open-orders-warnings': warningsBox,
}};
global.window = {{}};
global.document = {{
  hidden: true,
  getElementById(id) {{ return elements[id] || null; }},
  addEventListener() {{}},
  createElement() {{ return new Element(); }},
}};
let mode = 'warning';
global.fetch = async () => ({{
  ok: true,
  status: 200,
  statusText: 'OK',
  text: async () => JSON.stringify(mode === 'warning' ? {{
    items: [],
    errors: [],
    warnings: [{{
      broker: 'OANDA',
      account: 'demo',
      category: 'forex',
      source_type: 'account discovery',
      endpoint: '/v3/accounts',
      message: 'Additional owned-account discovery timed out; only the configured account was confirmed.',
    }}],
    stale: false,
  }} : {{
    items: [],
    errors: [{{
      broker: 'OANDA',
      account: 'demo',
      category: 'forex',
      source_type: 'account data',
      endpoint: '/v3/accounts/{{accountID}}/openTrades',
      message: 'Configured account openTrades timed out.',
    }}],
    warnings: [],
    stale: true,
  }}),
}});
eval(fs.readFileSync({json.dumps(str(js_path))}, 'utf8'));
setTimeout(async () => {{
  const warningState = {{
    badge: statusBadge.textContent,
    errorsDisplay: errorsBox.style.display,
    warningsDisplay: warningsBox.style.display,
    warningText: warningsList.children.map((node) => node.textContent),
  }};
  mode = 'error';
  await refreshButton.handlers.click();
  const errorState = {{
    badge: statusBadge.textContent,
    errorsDisplay: errorsBox.style.display,
    warningsDisplay: warningsBox.style.display,
    errorText: errorsList.children.map((node) => node.textContent),
  }};
  console.log(JSON.stringify([warningState, errorState]));
}}, 25);
"""
    result = subprocess.run(
        [node, "-e", harness],
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    )
    warning_state, error_state = json.loads(result.stdout.strip().splitlines()[-1])

    assert warning_state["badge"] == "Updated (1 warning)"
    assert warning_state["errorsDisplay"] == "none"
    assert warning_state["warningsDisplay"] == "block"
    assert len(warning_state["warningText"]) == 1
    assert not warning_state["warningText"][0].rstrip().endswith(":")
    assert error_state["badge"] == "Stale (1 error)"
    assert error_state["errorsDisplay"] == "block"
    assert error_state["warningsDisplay"] == "none"
    assert len(error_state["errorText"]) == 1
    assert not error_state["errorText"][0].rstrip().endswith(":")


def test_open_orders_browser_sanitizes_unstructured_fetch_failures_and_surfaces_reason() -> None:
    node = shutil.which("node")
    assert node, "node is required for browser rendering regression"
    js_path = ROOT / "render" / "static" / "open_orders.js"
    harness = f"""
const fs = require('fs');
let mode = 'body';
const refreshButton = {{
  handler: null,
  addEventListener(event, handler) {{ if (event === 'click') this.handler = handler; }},
}};
const statusBadge = {{textContent: ''}};
const tbody = {{innerHTML: '', appendChild() {{}}}};
const table = {{querySelector() {{ return tbody; }}}};
const errorsList = {{innerHTML: '', appendChild() {{}}}};
const errorsBox = {{style: {{}}, querySelector() {{ return errorsList; }}}};
const elements = {{
  'refresh-btn': refreshButton,
  'open-orders-status': statusBadge,
  'open-orders-table': table,
  'open-orders-empty': {{style: {{}}}},
  'open-orders-errors': errorsBox,
}};
global.window = {{}};
global.document = {{
  hidden: true,
  getElementById(id) {{ return elements[id] || null; }},
  addEventListener() {{}},
  createElement() {{ return {{textContent: '', appendChild() {{}}, addEventListener() {{}}}}; }},
}};
global.fetch = async () => mode === 'body' ? ({{
  ok: false,
  status: 502,
  statusText: 'Bad Gateway',
  text: async () => JSON.stringify({{
    detail: 'upstream api_key=body-secret https://api.bybit.test/v5/position/list?signature=body-signature',
  }}),
}}) : ({{
  ok: false,
  status: 504,
  statusText: 'Gateway Timeout api_secret=status-secret https://api.bybit.test/v5/order/realtime?signature=status-signature',
  text: async () => '',
}});
eval(fs.readFileSync({json.dumps(str(js_path))}, 'utf8'));
setTimeout(async () => {{
  const bodyBadge = statusBadge.textContent;
  mode = 'status';
  await refreshButton.handler();
  console.log(JSON.stringify([bodyBadge, statusBadge.textContent]));
}}, 25);
"""
    result = subprocess.run(
        [node, "-e", harness],
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    )
    body_badge, status_badge = json.loads(result.stdout.strip().splitlines()[-1])

    assert body_badge.startswith(
        "Stale (refresh failed: GET /api/open-orders failed: HTTP 502"
    )
    assert "upstream" in body_badge
    assert status_badge.startswith(
        "Stale (refresh failed: GET /api/open-orders failed: HTTP 504"
    )
    assert "Gateway Timeout" in status_badge
    combined = f"{body_badge} {status_badge}"
    assert "[redacted]" in combined
    assert "[redacted URL]" in combined
    assert "body-secret" not in combined
    assert "body-signature" not in combined
    assert "status-secret" not in combined
    assert "status-signature" not in combined
    assert "force=1" not in combined
    assert body_badge != "Stale (refresh failed)"
    assert status_badge != "Stale (refresh failed)"


def test_open_orders_browser_sanitizes_action_error_details() -> None:
    node = shutil.which("node")
    assert node, "node is required for browser rendering regression"
    js_path = ROOT / "render" / "static" / "open_orders.js"
    harness = f"""
const fs = require('fs');
class Element {{
  constructor() {{
    this.children = [];
    this.handlers = {{}};
    this.style = {{}};
    this.textContent = '';
    this.innerHTML = '';
    this.disabled = false;
  }}
  appendChild(node) {{ this.children.push(node); return node; }}
  addEventListener(event, handler) {{ this.handlers[event] = handler; }}
  querySelector() {{ return null; }}
}}
const tbody = new Element();
const table = new Element();
table.querySelector = () => tbody;
const refreshButton = new Element();
const statusBadge = new Element();
const errorsBox = new Element();
const errorsList = new Element();
errorsBox.querySelector = () => errorsList;
const elements = {{
  'refresh-btn': refreshButton,
  'open-orders-status': statusBadge,
  'open-orders-table': table,
  'open-orders-empty': new Element(),
  'open-orders-errors': errorsBox,
}};
global.window = {{}};
global.document = {{
  hidden: true,
  getElementById(id) {{ return elements[id] || null; }},
  addEventListener() {{}},
  createElement() {{ return new Element(); }},
}};
global.fetch = async (url) => {{
  if (String(url).includes('/api/open-orders/close')) {{
    return {{
      ok: false,
      status: 500,
      statusText: 'Server Error signature=status-signature',
      text: async () => JSON.stringify({{
        detail: 'api_key=action-key api_secret="action secret with spaces" signature=action-signature https://api.bybit.test/v5/order?signature=url-signature',
      }}),
    }};
  }}
  return {{
    ok: true,
    status: 200,
    statusText: 'OK',
    text: async () => JSON.stringify({{
      items: [{{
        broker: 'Bybit',
        account: 'live',
        category: 'linear',
        instrument: 'BTCUSDT',
        id: 'position-1',
        type: 'position',
        side: 'Buy',
        size: '1',
        status: 'Open',
      }}],
      errors: [],
    }}),
  }};
}};
eval(fs.readFileSync({json.dumps(str(js_path))}, 'utf8'));
setTimeout(async () => {{
  const row = tbody.children[0];
  const actionCell = row.children[row.children.length - 1];
  const button = actionCell.children[0];
  await button.handlers.click();
  console.log(JSON.stringify(statusBadge.textContent));
}}, 25);
"""
    result = subprocess.run(
        [node, "-e", harness],
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    )
    badge = json.loads(result.stdout.strip().splitlines()[-1])

    assert "[redacted]" in badge
    assert "[redacted URL]" in badge
    assert "action-key" not in badge
    assert "action secret with spaces" not in badge
    assert "action-signature" not in badge
    assert "url-signature" not in badge
    assert "status-signature" not in badge


def test_open_orders_version_endpoint_returns_cache_version() -> None:
    master_service._OPEN_ORDERS_CACHE["version"] = 7
    response = asyncio.run(master_service.open_orders_version())
    payload = json.loads(response.body.decode("utf-8"))
    assert payload["version"] == 7
    assert "updated_at" in payload


def test_open_orders_js_treats_webhook_as_cancelable() -> None:
    js = (ROOT / "render" / "static" / "open_orders.js").read_text(encoding="utf-8")
    assert ("type === 'webhook'" in js) or ("type==='webhook'" in js)
    assert ("type === 'order' || type === 'webhook'" in js) or ("type==='order'||type==='webhook'" in js)
    assert "item.is_test_trade" in js
    assert ("type==='order'||type==='webhook'" in js) or ("actionLabelFor" in js)
    assert "Failed to load webhook attempts:" not in js


def test_close_open_order_invalidates_cache_for_webhook(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = {"invalidate": 0, "mark": 0, "delete": 0, "backup": 0}

    monkeypatch.setattr(master_service, "_mark_trade_context_closed_or_cancelled", lambda **_kwargs: calls.__setitem__("mark", calls["mark"] + 1))
    monkeypatch.setattr(master_service, "_delete_pending_webhook", lambda _item_id, **_kwargs: calls.__setitem__("delete", calls["delete"] + 1) or True)
    monkeypatch.setattr(master_service, "_invalidate_open_orders_cache", lambda: calls.__setitem__("invalidate", calls["invalidate"] + 1))
    monkeypatch.setattr(master_service, "_schedule_dropbox_upload_state_backup", lambda: calls.__setitem__("backup", calls["backup"] + 1))

    response = asyncio.run(
        master_service.close_open_order(
            {
                "broker": "WEBHOOK",
                "account": "demo",
                "category": "forex",
                "instrument": "EUR_USD",
                "type": "webhook",
                "id": "wh_123",
            }
        )
    )
    payload = json.loads(response.body.decode("utf-8"))
    assert payload["ok"] is True
    assert payload["action"] == "cancel"
    assert payload["action_requested"] is True
    assert calls["mark"] == 1
    assert calls["delete"] == 1
    assert calls["invalidate"] == 1
    assert calls["backup"] == 1


def test_close_open_order_passes_row_account_id_for_oanda(monkeypatch: pytest.MonkeyPatch) -> None:
    captured = {"account_id": None}

    monkeypatch.setattr(master_service, "_get_oanda_config", lambda _account: {"account_id": "PRIMARY", "token": "T", "base_url": "https://example.test"})

    async def fake_cancel_oanda_order(*, cfg, order_id, mode, account_id=None):
        captured["account_id"] = account_id

    monkeypatch.setattr(master_service, "_cancel_oanda_order", fake_cancel_oanda_order)
    monkeypatch.setattr(master_service, "_invalidate_open_orders_cache", lambda: None)
    monkeypatch.setattr(master_service, "_schedule_dropbox_upload_state_backup", lambda: None)

    response = asyncio.run(
        master_service.close_open_order(
            {
                "broker": "oanda",
                "account": "live",
                "category": "forex",
                "instrument": "EUR_USD",
                "type": "order",
                "id": "123",
                "account_id": "ROW_ACCOUNT",
            }
        )
    )
    payload = json.loads(response.body.decode("utf-8"))
    assert payload["ok"] is True
    assert captured["account_id"] == "ROW_ACCOUNT"


def test_list_open_orders_force_bypasses_cache() -> None:
    master_service._OPEN_ORDERS_CACHE["payload"] = {
        "items": [{"id": "cached"}],
        "errors": [],
        "stale": False,
        "updated_at": "cached",
    }
    master_service._OPEN_ORDERS_CACHE["expires_at"] = 32503680000.0
    master_service._OPEN_ORDERS_CACHE["last_success_at"] = "cached-last"

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(master_service, "_get_oanda_config", lambda _account: {"account_id": "A1", "token": "T", "base_url": "https://example.test"})
    async def fake_get_cached_oanda_accounts(**_kwargs):
        return []
    async def fake_collect_oanda_open_items(**_kwargs):
        return {"items": [{"id": "fresh-oanda"}], "errors": []}
    monkeypatch.setattr(master_service, "_get_cached_oanda_accounts", fake_get_cached_oanda_accounts)
    monkeypatch.setattr(master_service, "_collect_oanda_open_items", fake_collect_oanda_open_items)
    monkeypatch.setattr(master_service, "resolve_bybit_credentials_for", lambda _account: ("live", "", "", "", ""))
    monkeypatch.setattr(master_service, "_load_pending_webhooks", lambda: [])
    monkeypatch.setattr(master_service, "_load_bounce_traders", lambda: [])
    monkeypatch.setattr(master_service.script_manager, "get", lambda _name: type("S", (), {"is_running": False})())

    try:
        response = asyncio.run(master_service.list_open_orders(force=True))
        payload = json.loads(response.body.decode("utf-8"))
        assert payload.get("items") is not None
        assert payload["items"] != [{"id": "cached"}]
        assert "errors" in payload
    finally:
        monkeypatch.undo()


def test_open_orders_hides_failed_pending_webhooks_from_open_items() -> None:
    pending_items = [
        {"id": "wh1", "status": "WAITING", "enabled": True},
        {"id": "wh2", "status": "BYBIT_REJECTED", "enabled": True},
        {"id": "wh3", "status": "FAILED_BEFORE_SUBMIT", "enabled": True},
        {"id": "wh4", "status": "CONSUMED", "enabled": True},
    ]
    filtered, changed = master_service._clean_pending_webhooks_for_open_items(pending_items, [])
    statuses = {row["id"]: row["status"] for row in filtered}
    assert changed is True
    assert statuses["wh1"] == "WAITING"
    assert "wh2" not in statuses
    assert "wh3" not in statuses
    assert "wh4" not in statuses


def test_open_orders_prunes_stale_duplicate_pending_webhooks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        master_service,
        "_load_trade_contexts",
        lambda: [{"pending_webhook_id": "stale-context", "status": "CLOSED"}],
    )
    base = {
        "status": "WAITING",
        "enabled": True,
        "account": "demo",
        "category": "linear",
        "instrument": "BTCUSDT",
        "side": "Buy",
        "size": "1",
        "order_type": "Limit",
        "order_price": "100",
    }
    pending_items = [
        {**base, "id": "old-duplicate", "created_at": "2026-01-01T00:00:00Z"},
        {**base, "id": "new-duplicate", "created_at": "2026-01-01T00:01:00Z"},
        {**base, "id": "stale-context", "created_at": "2026-01-01T00:02:00Z"},
        {**base, "id": "orphaned-context", "calculation_context_id": "missing-ctx", "created_at": "2026-01-01T00:03:00Z"},
        {**base, "id": "consumed-waiting", "consumed_at": "2026-01-01T00:04:00Z"},
        {**base, "id": "rejected", "status": "REJECTED"},
        {**base, "created_at": "2026-01-01T00:05:00Z"},
        {**base, "created_at": "2026-01-01T00:06:00Z"},
    ]
    diagnostics: dict[str, int] = {}

    filtered, changed = master_service._clean_pending_webhooks_for_open_items(
        pending_items,
        [],
        diagnostics=diagnostics,
    )

    assert changed is True
    assert [item.get("id") for item in filtered if item.get("id")] == ["old-duplicate", "new-duplicate"]
    idless = [item for item in filtered if not item.get("id")]
    assert len(idless) == 1
    assert idless[0]["created_at"] == "2026-01-01T00:06:00Z"
    assert diagnostics["duplicate_fingerprint_pruned"] == 1
    assert diagnostics["stale_context_pruned"] == 2
    assert diagnostics["consumed_waiting_pruned"] == 1
    assert diagnostics["terminal_pruned"] == 1


def test_open_orders_api_excludes_pending_registry_rows_but_keeps_broker_exposure(monkeypatch: pytest.MonkeyPatch) -> None:
    pending_items = [
        {
            "id": f"pending-{idx}",
            "status": "WAITING",
            "enabled": True,
            "broker": "WEBHOOK",
            "type": "webhook",
            "account": "demo",
            "category": "linear",
            "instrument": "BTCUSDT",
            "side": "Buy",
            "size": "1",
            "order_type": "Limit",
            "order_price": "100",
            "timeframe": "1H",
            "calculation_context_id": f"ctx-{idx}",
            "created_at": f"2026-07-16T00:{idx:02d}:00Z",
        }
        for idx in range(9)
    ]
    contexts = [
        {
            "pending_webhook_id": item["id"],
            "calculation_context_id": item["calculation_context_id"],
            "status": "ACTIVE",
        }
        for item in pending_items
    ]
    saved_pending: list[list[dict[str, object]]] = []
    bybit_items: list[dict[str, object]] = []

    master_service._OPEN_ORDERS_CACHE["payload"] = None
    master_service._OPEN_ORDERS_CACHE["expires_at"] = 0.0
    monkeypatch.setattr(master_service, "_get_oanda_config", lambda account: {"account_id": f"OANDA-{account}", "token": "T", "base_url": "https://example.test"})

    async def fake_get_cached_oanda_accounts(**_kwargs):
        return []

    async def fake_collect_oanda_open_items(**_kwargs):
        return {"items": [], "errors": []}

    async def fake_collect_bybit_open_items(**kwargs):
        return {"items": list(bybit_items) if kwargs.get("account_context") == "live" else [], "errors": []}

    monkeypatch.setattr(master_service, "_get_cached_oanda_accounts", fake_get_cached_oanda_accounts)
    monkeypatch.setattr(master_service, "_collect_oanda_open_items", fake_collect_oanda_open_items)
    monkeypatch.setattr(master_service, "resolve_bybit_credentials_for", lambda _account: ("live", "key", "secret", "https://example.test", "test"))
    monkeypatch.setattr(master_service, "_collect_bybit_open_items", fake_collect_bybit_open_items)
    monkeypatch.setattr(master_service, "_load_pending_webhooks", lambda: list(pending_items))
    monkeypatch.setattr(master_service, "_save_pending_webhooks", lambda items: saved_pending.append(list(items)))
    monkeypatch.setattr(master_service, "_load_trade_contexts", lambda: list(contexts))
    monkeypatch.setattr(master_service, "_load_bounce_traders", lambda: [])
    monkeypatch.setattr(master_service, "_schedule_dropbox_upload_state_backup", lambda: None)
    monkeypatch.setattr(master_service.script_manager, "get", lambda _name: type("S", (), {"is_running": False})())

    payload = json.loads(asyncio.run(master_service.list_open_orders(force=True)).body.decode("utf-8"))
    assert payload["items"] == []
    assert payload["errors"] == []
    assert payload["source_counts"]["active_pending_webhooks"] == 9
    assert payload["source_counts"]["pending_reconciliation"]["active_records"] == 9
    assert saved_pending == []

    bybit_items[:] = [
        {
            "broker": "Bybit",
            "account": "live",
            "category": "linear",
            "instrument": "BTCUSDT",
            "type": "order",
            "side": "Buy",
            "size": "1",
            "id": "broker-order-1",
            "status": "New",
        }
    ]
    payload = json.loads(asyncio.run(master_service.list_open_orders(force=True)).body.decode("utf-8"))
    assert [item["id"] for item in payload["items"]] == ["broker-order-1"]
    assert payload["items"][0]["broker"] == "Bybit"
    assert all(str(item.get("broker")).upper() != "WEBHOOK" for item in payload["items"])


def test_open_orders_api_reports_pending_reconciliation_source_counts() -> None:
    source = (ROOT / "render" / "master_service.py").read_text(encoding="utf-8")
    assert '"source_counts": source_counts' in source
    assert '"duplicates_or_stale_pending_pruned"' in source
    assert '"pending_reconciliation"' in source


def test_open_orders_js_renders_actual_broker_value() -> None:
    js = (ROOT / "render" / "static" / "open_orders.js").read_text(encoding="utf-8")
    assert "[item.venue||item.broker,resolveAccountLabel(item)" in js
    assert "['broker',resolveAccountLabel(item)" not in js


def test_open_orders_attempt_fetch_path_is_removed() -> None:
    js = (ROOT / "render" / "static" / "open_orders.js").read_text(encoding="utf-8")
    assert "Failed to load webhook attempts:" not in js
    assert "renderWebhookAttempts" not in js
    assert "attemptErr" not in js


def test_open_orders_js_parses_with_node() -> None:
    node = shutil.which("node")
    assert node, "node is required for JS syntax check"
    subprocess.run([node, "--check", str(ROOT / "render" / "static" / "open_orders.js")], check=True)


def test_open_orders_js_has_pending_registry_and_verify_polling() -> None:
    js = (ROOT / "render" / "static" / "open_orders.js").read_text(encoding="utf-8")
    assert "pendingManualActions" in js
    assert "/api/open-orders/verify-action" in js
    assert "await refresh()" not in js.split("const postClose", 1)[1].split("const renderActionCell", 1)[0]
    assert "detail.message" in js or "JSON.stringify(detail)" in js


def test_close_open_order_returns_response_summary(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(master_service, "resolve_bybit_credentials_for", lambda _a: ("live", "k", "s", "https://example.test", ""))
    async def fake_close(**_kwargs):
        return {"retCode": 0, "retMsg": "OK", "result": {"orderId": "1", "orderLinkId": "abc"}}
    monkeypatch.setattr(master_service, "_close_bybit_position_market", fake_close)
    monkeypatch.setattr(master_service, "_invalidate_open_orders_cache", lambda: None)
    monkeypatch.setattr(master_service, "_schedule_dropbox_upload_state_backup", lambda: None)
    response = asyncio.run(master_service.close_open_order({"broker":"bybit","account":"live","category":"linear","instrument":"BTCUSDT","type":"position","id":"pos1","side":"Buy","size":"1"}))
    payload = json.loads(response.body.decode("utf-8"))
    assert payload["ok"] is True and payload["action"] == "close" and payload["action_requested"] is True
    assert payload["response_summary"]["retCode"] == 0


def test_verify_action_oanda_trade_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(master_service, "_get_oanda_config", lambda _a: {"account_id":"A","token":"T","base_url":"https://example.test"})
    async def fake_fetch(**kwargs):
        return {"trades": []} if "openTrades" in kwargs["endpoint"] else {"orders": []}
    monkeypatch.setattr(master_service, "_fetch_oanda_json", fake_fetch)
    payload = json.loads(asyncio.run(master_service.verify_open_order_action({"broker":"oanda","account":"live","type":"trade","id":"t1","account_id":"A"})).body.decode("utf-8"))
    assert payload["verified"] is True and payload["still_open"] is False


def test_verify_action_oanda_trade_still_open(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(master_service, "_get_oanda_config", lambda _a: {"account_id":"A","token":"T","base_url":"https://example.test"})
    async def fake_fetch(**kwargs):
        return {"trades": [{"id":"t1"}]}
    monkeypatch.setattr(master_service, "_fetch_oanda_json", fake_fetch)
    payload = json.loads(asyncio.run(master_service.verify_open_order_action({"broker":"oanda","account":"live","type":"trade","id":"t1","account_id":"A"})).body.decode("utf-8"))
    assert payload["verified"] is False and payload["still_open"] is True


def test_verify_action_bybit_position_and_order(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(master_service, "resolve_bybit_credentials_for", lambda _a: ("live", "k", "s", "https://example.test", ""))
    async def closed_positions(**_kwargs): return ([], [])
    monkeypatch.setattr(master_service, "_fetch_bybit_positions_for_category", closed_positions)
    payload = json.loads(asyncio.run(master_service.verify_open_order_action({"broker":"bybit","account":"live","type":"position","id":"p1","instrument":"BTCUSDT","category":"linear"})).body.decode("utf-8"))
    assert payload["verified"] is True
    async def open_positions(**_kwargs): return ([{"symbol":"BTCUSDT","side":"Buy","size":"1"}], [])
    monkeypatch.setattr(master_service, "_fetch_bybit_positions_for_category", open_positions)
    payload2 = json.loads(asyncio.run(master_service.verify_open_order_action({"broker":"bybit","account":"live","type":"position","id":"p1","instrument":"BTCUSDT","category":"linear","side":"Buy"})).body.decode("utf-8"))
    assert payload2["still_open"] is True
    async def fake_get(**_kwargs): return {"result":{"list":[{"orderStatus":"Filled"}]}}
    monkeypatch.setattr(master_service, "_bybit_signed_get", fake_get)
    payload3 = json.loads(asyncio.run(master_service.verify_open_order_action({"broker":"bybit","account":"live","type":"order","id":"o1","instrument":"BTCUSDT","category":"linear"})).body.decode("utf-8"))
    assert payload3["verified"] is True
    async def fake_get_open(**_kwargs): return {"result":{"list":[{"orderStatus":"New"}]}}
    monkeypatch.setattr(master_service, "_bybit_signed_get", fake_get_open)
    payload4 = json.loads(asyncio.run(master_service.verify_open_order_action({"broker":"bybit","account":"live","type":"order","id":"o1","instrument":"BTCUSDT","category":"linear"})).body.decode("utf-8"))
    assert payload4["still_open"] is True


def test_open_orders_page_removes_webhook_diagnostic_ui() -> None:
    html = asyncio.run(master_service.merged_open_orders_page()).body.decode("utf-8")
    assert 'id="pending-webhook-id-input"' not in html
    assert 'id="webhook-diagnostic-card"' not in html


def test_open_orders_js_does_not_fetch_webhook_diagnostic() -> None:
    js = (ROOT / "render" / "static" / "open_orders.js").read_text(encoding="utf-8")
    assert "pending_webhook_id" not in js
    assert "/api/calculator/webhook-diagnostic/" not in js


def test_bybit_auth_preflight_fails_fast_before_category_fanout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = {"preflight": 0, "fanout": 0}

    async def failed_preflight(**_kwargs):
        calls["preflight"] += 1
        raise master_service.BybitAuthPreflightError(
            {
                "message": "Bybit auth failed safely",
                "auth_failure": "true",
                "auth_classification": "invalid_credentials_or_auth_headers",
                "mode": "demo",
            }
        )

    async def forbidden_fanout(**_kwargs):
        calls["fanout"] += 1
        raise AssertionError("category fan-out must not run after failed auth preflight")

    monkeypatch.setattr(master_service, "_bybit_read_only_auth_preflight", failed_preflight)
    monkeypatch.setattr(master_service, "_fetch_bybit_positions_for_category", forbidden_fanout)
    monkeypatch.setattr(master_service, "_fetch_bybit_orders_for_category", forbidden_fanout)

    payload = asyncio.run(
        master_service._collect_bybit_open_items(
            base_url="https://api-demo.bybit.test",
            api_key="configured-key",
            api_secret="configured-secret",
            account_context="demo",
            key_source="KEY2",
        )
    )

    assert calls == {"preflight": 1, "fanout": 0}
    assert payload["auth_failed"] is True
    assert len(payload["errors"]) == 1
    assert payload["errors"][0]["auth_classification"] == "invalid_credentials_or_auth_headers"


def test_bybit_http_401_empty_body_is_not_retried_and_is_classified(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = {"get": 0}

    async def fake_headers(**_kwargs):
        return {"X-BAPI-API-KEY": "header-redacted-by-test"}

    class Response:
        status_code = 401
        content = b""
        text = ""

        def json(self):
            raise ValueError("empty")

    class Client:
        def __init__(self, *_args, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def get(self, *_args, **_kwargs):
            calls["get"] += 1
            return Response()

    monkeypatch.setattr(master_service, "_build_bybit_signed_headers", fake_headers)
    monkeypatch.setattr(master_service.httpx, "AsyncClient", Client)

    with pytest.raises(master_service.BybitSignedGETError) as exc_info:
        asyncio.run(
            master_service._bybit_signed_get(
                base_url="https://api-demo.bybit.test",
                api_key="key",
                api_secret="secret",
                path="/v5/user/query-api",
                params={},
            )
        )

    assert calls["get"] == 1
    assert exc_info.value.http_status == 401
    assert "empty" in exc_info.value.ret_msg.lower()
    assert master_service._bybit_auth_failure_classification(exc_info.value) == "invalid_credentials_or_auth_headers"


def test_bybit_timestamp_window_error_retries_once_with_forced_time_sync(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    force_sync_values: list[bool] = []
    responses = [
        {"retCode": 10002, "retMsg": "request time exceeds recv_window"},
        {"retCode": 0, "retMsg": "OK", "result": {"readOnly": 1}},
    ]

    async def fake_headers(*, force_time_sync: bool, **_kwargs):
        force_sync_values.append(force_time_sync)
        return {"X-BAPI-API-KEY": "safe"}

    class Response:
        status_code = 200
        content = b"{}"

        def __init__(self, payload):
            self.payload = payload
            self.text = json.dumps(payload)

        def json(self):
            return self.payload

    class Client:
        def __init__(self, *_args, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def get(self, *_args, **_kwargs):
            return Response(responses.pop(0))

    monkeypatch.setattr(master_service, "_build_bybit_signed_headers", fake_headers)
    monkeypatch.setattr(master_service.httpx, "AsyncClient", Client)

    payload = asyncio.run(
        master_service._bybit_signed_get(
            base_url="https://api-demo.bybit.test",
            api_key="key",
            api_secret="secret",
            path="/v5/user/query-api",
            params={},
        )
    )

    assert payload["retCode"] == 0
    assert force_sync_values == [False, True]


def test_bybit_preflight_diagnostic_redacts_echoed_credentials(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    api_key = "sensitive-auth-key-ALPHA9876"
    api_secret = "sensitive-auth-secret-OMEGA5432"

    async def failed_signed_get(**_kwargs):
        raise master_service.BybitSignedGETError(
            path="/v5/user/query-api",
            failure_kind="http_error",
            attempts=1,
            http_status=401,
            ret_msg=f"api_key={api_key} secret={api_secret}",
        )

    monkeypatch.setattr(master_service, "_bybit_signed_get", failed_signed_get)
    caplog.set_level("INFO")

    with pytest.raises(master_service.BybitAuthPreflightError) as exc_info:
        asyncio.run(
            master_service._bybit_read_only_auth_preflight(
                base_url="https://api-demo.bybit.com",
                api_key=api_key,
                api_secret=api_secret,
                account_context="demo",
                key_source="KEY2",
            )
        )

    rendered = json.dumps(exc_info.value.diagnostic, sort_keys=True) + " " + caplog.text
    assert api_key not in rendered
    assert api_secret not in rendered
    assert api_key[-4:] not in rendered
    assert api_secret[-4:] not in rendered
    assert "token_last4" not in rendered
    assert "[redacted]" in rendered
    assert master_service._bybit_credential_fingerprint(api_key, api_secret) in rendered


def test_bybit_auth_failure_preserves_last_known_good_rows_as_stale(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cache_snapshot = dict(master_service._OPEN_ORDERS_CACHE)
    last_good_snapshot = {
        key: [dict(row) for row in rows]
        for key, rows in master_service._OPEN_ORDERS_LAST_GOOD_ITEMS.items()
    }
    try:
        master_service._OPEN_ORDERS_CACHE.update({"payload": None, "expires_at": 0.0, "version": 21})
        master_service._OPEN_ORDERS_LAST_GOOD_ITEMS.clear()
        master_service._OPEN_ORDERS_LAST_GOOD_ITEMS["bybit:demo"] = [
            {
                "broker": "Bybit",
                "account": "demo",
                "category": "linear",
                "instrument": "BTCUSDT",
                "type": "Order",
                "id": "last-good-order",
                "status": "New",
            }
        ]

        monkeypatch.setattr(master_service, "_get_oanda_config", lambda _account: (_ for _ in ()).throw(ValueError("not configured")))
        monkeypatch.setattr(master_service, "resolve_bybit_credentials_for", lambda account: (account, "key", "secret", "https://bybit.test", "KEY2"))

        async def fake_bybit_collect(*, account_context: str, **_kwargs):
            if account_context == "demo":
                return {
                    "items": [],
                    "errors": [{"broker": "Bybit", "account": "demo", "message": "sanitized auth failure"}],
                    "auth_failed": True,
                }
            return {"items": [], "errors": []}

        monkeypatch.setattr(master_service, "_collect_bybit_open_items", fake_bybit_collect)
        monkeypatch.setattr(master_service, "_load_pending_webhooks", lambda: [])
        monkeypatch.setattr(master_service, "_load_bounce_traders", lambda: [])
        monkeypatch.setattr(master_service.script_manager, "get", lambda _name: type("S", (), {"is_running": False})())

        payload = json.loads(asyncio.run(master_service.list_open_orders(force=True)).body.decode("utf-8"))

        stale_row = next(row for row in payload["items"] if row.get("id") == "last-good-order")
        assert stale_row["source_stale"] is True
        assert "last-known-good" in stale_row["stale_reason"]
        assert any("auth failure" in str(error.get("message")) for error in payload["errors"])
    finally:
        master_service._OPEN_ORDERS_CACHE.clear()
        master_service._OPEN_ORDERS_CACHE.update(cache_snapshot)
        master_service._OPEN_ORDERS_LAST_GOOD_ITEMS.clear()
        master_service._OPEN_ORDERS_LAST_GOOD_ITEMS.update(last_good_snapshot)


def test_oanda_configured_account_success_retries_transient_discovery_401_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    collected = _stub_open_orders_sources(monkeypatch)
    calls = {"demo": 0, "live": 0}
    auth_401 = master_service.OandaAccountDiscoveryError(
        failure_kind="http",
        attempts=1,
        timeout_s=6.0,
        error_type="HTTPStatusError",
        http_status=401,
    )

    async def discovery(*, base_url: str, **_kwargs):
        account = "demo" if "demo." in base_url else "live"
        calls[account] += 1
        if account == "demo" and calls[account] == 1:
            raise auth_401
        if account == "demo":
            return master_service.OandaAccountDiscoveryResult(
                accounts=[{"id": "SECONDARY-DEMO", "tags": ["MT4"]}],
                cache_state="refreshed",
                fetched_at=master_service.time.time(),
            )
        return []

    monkeypatch.setattr(master_service, "_get_cached_oanda_accounts", discovery)
    monkeypatch.setattr(master_service, "_OANDA_DISCOVERY_AUTH_ANOMALY_RETRY_DELAY_SECONDS", 0.0)

    payload = json.loads(asyncio.run(master_service.list_open_orders(force=True)).body.decode("utf-8"))

    assert calls["demo"] == 2
    assert ("demo", "CFG-DEMO") in collected
    assert ("demo", "SECONDARY-DEMO") in collected
    assert not [warning for warning in payload["warnings"] if warning.get("account") == "demo"]
    assert payload["error_count"] == 0


def test_oanda_token_wide_401_is_blocking_and_not_retried_as_discovery_anomaly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = {"demo": 0}
    auth_401 = master_service.OandaAccountDiscoveryError(
        failure_kind="http",
        attempts=1,
        timeout_s=6.0,
        error_type="HTTPStatusError",
        http_status=401,
    )

    async def collect_override(*, account_context: str, account_id: str, **_kwargs):
        if account_context == "demo" and account_id == "CFG-DEMO":
            return {
                "items": [],
                "errors": [
                    {
                        "endpoint": "/v3/accounts/{accountID}/openTrades",
                        "message": "OANDA HTTP 401 for configured account",
                    }
                ],
            }
        return None

    _stub_open_orders_sources(monkeypatch, collect_override=collect_override)

    async def discovery(*, base_url: str, **_kwargs):
        if "demo." in base_url:
            calls["demo"] += 1
            raise auth_401
        return []

    monkeypatch.setattr(master_service, "_get_cached_oanda_accounts", discovery)
    monkeypatch.setattr(master_service, "_OANDA_DISCOVERY_AUTH_ANOMALY_RETRY_DELAY_SECONDS", 0.0)

    payload = json.loads(asyncio.run(master_service.list_open_orders(force=True)).body.decode("utf-8"))

    assert calls["demo"] == 1
    assert any(error.get("account") == "demo" and "401" in error.get("message", "") for error in payload["errors"])
    assert any(warning.get("account") == "demo" for warning in payload["warnings"])
    assert payload["stale"] is True


def test_oanda_discovery_warning_clears_after_next_successful_refresh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = {"demo": 0}
    _stub_open_orders_sources(monkeypatch)

    async def discovery(*, base_url: str, **_kwargs):
        if "demo." not in base_url:
            return []
        calls["demo"] += 1
        if calls["demo"] == 1:
            raise _discovery_timeout()
        return []

    monkeypatch.setattr(master_service, "_get_cached_oanda_accounts", discovery)

    first = json.loads(asyncio.run(master_service.list_open_orders(force=True)).body.decode("utf-8"))
    second = json.loads(asyncio.run(master_service.list_open_orders(force=True)).body.decode("utf-8"))

    assert any(warning.get("account") == "demo" for warning in first["warnings"])
    assert not [warning for warning in second["warnings"] if warning.get("account") == "demo"]


@pytest.mark.parametrize(
    ("raw_category", "asset", "expected_broker", "expected_category"),
    [
        ("linear", "crypto", "bybit", "linear"),
        ("bybit", "crypto", "bybit", "linear"),
        ("forex", "fx", "oanda", "forex"),
        ("oanda", "fx", "oanda", "forex"),
    ],
)
def test_pending_webhook_context_preserves_broker_and_market_category(
    monkeypatch: pytest.MonkeyPatch,
    raw_category: str,
    asset: str,
    expected_broker: str,
    expected_category: str,
) -> None:
    saved_registry: list[list[dict[str, object]]] = []
    saved_contexts: list[dict[str, object]] = []
    invalidations = {"count": 0}
    monkeypatch.setattr(master_service, "_load_pending_webhooks", lambda: [])
    monkeypatch.setattr(master_service, "_save_pending_webhooks", lambda rows: saved_registry.append([dict(row) for row in rows]))
    monkeypatch.setattr(master_service, "_upsert_trade_context", lambda row: saved_contexts.append(dict(row)) or row)
    monkeypatch.setattr(master_service, "_invalidate_open_orders_cache", lambda: invalidations.__setitem__("count", invalidations["count"] + 1))

    master_service._upsert_pending_webhook(
        {
            "id": "pending-1",
            "asset": asset,
            "category": raw_category,
            "account": "demo",
            "instrument": "BTCUSDT" if asset == "crypto" else "EUR_USD",
            "side": "buy",
            "order_type": "market",
            "calculation_context_id": "ctx-1",
            "timeframe": "15MIN",
            "is_test_trade": False,
            "risk_mode": "fixed_aud",
            "risk_value": "10",
            "stop_loss_ticks": "35",
            "take_profit_ticks": "70",
            "target_mode": "ticks",
            "risk_reward": "2",
            "planned_entry_price": "1.1",
            "planned_stop_price": "1.0",
            "planned_target_price": "1.2",
        }
    )

    assert len(saved_registry) == 1
    assert len(saved_contexts) == 1
    context = saved_contexts[0]
    assert context["broker"] == expected_broker
    assert context["category"] == expected_category
    assert context["calculation_context_id"] == "ctx-1"
    assert context["timeframe"] == "15MIN"
    assert context["is_test_trade"] is False
    assert context["planned_target_price"] == "1.2"
    assert invalidations["count"] == 1


def test_pending_webhook_consume_invalidates_exactly_once_after_durable_changes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    invalidations = {"count": 0}
    deleted_flags: list[bool] = []
    contexts: list[dict[str, object]] = []

    def delete(_webhook_id, *, invalidate_cache=True):
        deleted_flags.append(invalidate_cache)
        return True

    monkeypatch.setattr(master_service, "_delete_pending_webhook", delete)
    monkeypatch.setattr(master_service, "_upsert_trade_context", lambda row: contexts.append(dict(row)) or row)
    monkeypatch.setattr(master_service, "_invalidate_open_orders_cache", lambda: invalidations.__setitem__("count", invalidations["count"] + 1))
    monkeypatch.setattr(master_service, "_schedule_dropbox_upload_state_backup", lambda: None)

    assert master_service._consume_pending_webhook("pending-1", request_id="request-1") is True
    assert deleted_flags == [False]
    assert contexts[0]["status"] == "CONSUMED"
    assert invalidations["count"] == 1


def test_open_orders_collection_version_is_not_advanced_without_rendered_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cache_snapshot = dict(master_service._OPEN_ORDERS_CACHE)
    trigger = {"done": False}

    async def collect_override(*, account_context: str, account_id: str, **_kwargs):
        if not trigger["done"]:
            trigger["done"] = True
            master_service._invalidate_open_orders_cache()
        return {
            "items": [
                {
                    "broker": "OANDA",
                    "account": account_context,
                    "category": "forex",
                    "instrument": "EUR_USD",
                    "type": "Order",
                    "id": f"{account_context}-{account_id}",
                    "status": "PENDING",
                }
            ],
            "errors": [],
        }

    try:
        master_service._OPEN_ORDERS_CACHE.update({"payload": None, "expires_at": 0.0, "version": 40})
        _stub_open_orders_sources(monkeypatch, collect_override=collect_override)

        first = json.loads(asyncio.run(master_service.list_open_orders(force=True)).body.decode("utf-8"))
        assert first["version"] == 40
        assert first["refresh_superseded"] is True
        assert master_service._OPEN_ORDERS_CACHE["version"] == 41
        assert master_service._OPEN_ORDERS_CACHE["payload"] is None

        second = json.loads(asyncio.run(master_service.list_open_orders(force=True)).body.decode("utf-8"))
        assert second["version"] == 41
        assert second["refresh_superseded"] is False
        assert master_service._OPEN_ORDERS_CACHE["payload"]["version"] == 41
    finally:
        master_service._OPEN_ORDERS_CACHE.clear()
        master_service._OPEN_ORDERS_CACHE.update(cache_snapshot)


def test_open_orders_browser_handles_refresh_races_and_pending_submit() -> None:
    node = shutil.which("node")
    assert node, "node is required for Open Orders browser-state regression"
    js_path = ROOT / "render" / "static" / "open_orders.js"
    harness = r"""
const fs = require('fs');
class Element {
  constructor() { this.children=[]; this.handlers={}; this.style={}; this.textContent=''; this._innerHTML=''; this.className=''; this.title=''; }
  set innerHTML(value) { this._innerHTML=value; if(value==='') this.children=[]; }
  get innerHTML() { return this._innerHTML; }
  appendChild(node) { this.children.push(node); return node; }
  addEventListener(event, handler) { this.handlers[event]=handler; }
  querySelector() { return null; }
}
const refreshButton=new Element();
const statusBadge=new Element();
const tbody=new Element();
const table=new Element(); table.querySelector=()=>tbody;
const errorsBox=new Element(); const errorsList=new Element(); errorsBox.querySelector=()=>errorsList;
const warningsBox=new Element(); const warningsList=new Element(); warningsBox.querySelector=()=>warningsList;
const documentHandlers={}; const windowHandlers={};
const elements={
  'refresh-btn':refreshButton,
  'open-orders-status':statusBadge,
  'open-orders-table':table,
  'open-orders-empty':new Element(),
  'open-orders-errors':errorsBox,
  'open-orders-warnings':warningsBox,
};
global.window={__OPEN_ORDERS_TESTING__:true,addEventListener(event,handler){windowHandlers[event]=handler;}};
global.document={
  hidden:false,
  getElementById(id){return elements[id]||null;},
  addEventListener(event,handler){documentHandlers[event]=handler;},
  createElement(){return new Element();},
};
global.localStorage={setItem(){}};
global.BroadcastChannel=undefined;
global.setInterval=()=>1; global.clearInterval=()=>{};
const realSetTimeout=global.setTimeout;
global.setTimeout=(fn,delay)=>{if(delay>=15000)return realSetTimeout(fn,delay);queueMicrotask(fn);return 1;};
const makeResponse=(payload)=>{
  const pending=visibilityMode==='missing';
  const normalized={core_complete:!pending,pending,empty_confirmed:!pending&&payload.items?.length===0,
    progress_revision:payload.version,...payload};
  if(Array.isArray(payload.items))normalized.items=payload.items.map(row=>({...row,source_stale:false,collection_version:payload.version}));
  return {ok:true,status:200,statusText:'OK',text:async()=>JSON.stringify(normalized)};
};
let serverVersion=1;
let openItems=[{broker:'Bybit',account:'demo',category:'linear',instrument:'BTCUSDT',type:'Order',id:'initial',status:'New'}];
let openCalls=0; let versionCalls=0; let resolveInitial=null;
let visibilityMode='off'; let visibilityReads=0;
global.fetch=async(url)=>{
  const value=String(url);
  if(value.includes('/api/open-orders/version')){versionCalls+=1;return makeResponse({version:serverVersion});}
  openCalls+=1;
  if(openCalls===1){return await new Promise((resolve)=>{resolveInitial=()=>resolve(makeResponse({items:[{id:'old'}],errors:[],warnings:[],version:1,stale:false}));});}
  if(visibilityMode==='eventual'){
    visibilityReads+=1;
    if(visibilityReads>=2){openItems=[
      {broker:'Bybit',account:'demo',category:'linear',instrument:'BTCUSDT',type:'Order',id:'a',calculation_context_id:'ctx-a',status:'New'},
      {broker:'Bybit',account:'demo',category:'linear',instrument:'ETHUSDT',type:'Order',id:'b',calculation_context_id:'ctx-b',status:'New'},
    ];}
  }
  return makeResponse({items:openItems,errors:[],warnings:[],version:serverVersion,stale:false});
};
eval(fs.readFileSync(__JS_PATH__,'utf8'));
const hooks=window.__openOrdersTestHooks;
const flush=async(count=40)=>{for(let i=0;i<count;i+=1)await new Promise((resolve)=>setImmediate(resolve));};
(async()=>{
  const queued=hooks.refresh('broadcast');
  serverVersion=2;
  openItems=[{broker:'Bybit',account:'demo',category:'linear',instrument:'BTCUSDT',type:'Order',id:'raced',status:'New'}];
  resolveInitial();
  await queued; await flush();
  const race={state:hooks.getState(),ids:(window.__openOrdersItems||[]).map((row)=>row.id),openCalls};

  const unchangedBefore=openCalls;
  await hooks.pollVersion(); await flush();
  const unchangedAfter=openCalls;

  serverVersion=3;
  openItems=[{broker:'Bybit',account:'demo',category:'linear',instrument:'ETHUSDT',type:'Order',id:'changed',status:'New'}];
  await hooks.pollVersion(); await flush();
  const changed={state:hooks.getState(),ids:(window.__openOrdersItems||[]).map((row)=>row.id)};

  document.hidden=true; documentHandlers.visibilitychange();
  serverVersion=4;
  const hiddenBefore=openCalls;
  await hooks.pollVersion(); await flush();
  const hiddenAfter=openCalls;
  openItems=[{broker:'Bybit',account:'demo',category:'linear',instrument:'SOLUSDT',type:'Order',id:'visible',status:'New'}];
  document.hidden=false; documentHandlers.visibilitychange(); await flush();
  const visible={state:hooks.getState(),ids:(window.__openOrdersItems||[]).map((row)=>row.id)};

  serverVersion=5; openItems=[]; visibilityMode='eventual'; visibilityReads=0;
  hooks.handleStateChange({type:'state-changed',action:'submit',eventId:'event-a',submittedAt:Date.now(),broker:'bybit',account:'demo',symbol:'BTCUSDT',calculationContextId:'ctx-a'});
  hooks.handleStateChange({type:'state-changed',action:'submit',eventId:'event-b',submittedAt:Date.now(),broker:'bybit',account:'demo',symbol:'ETHUSDT',calculationContextId:'ctx-b'});
  await flush(100);
  const rapid={state:hooks.getState(),ids:(window.__openOrdersItems||[]).map((row)=>row.calculation_context_id),visibilityReads};

  visibilityMode='missing'; openItems=[];
  hooks.handleStateChange({type:'state-changed',action:'submit',eventId:'event-missing',submittedAt:Date.now(),broker:'bybit',account:'demo',symbol:'XRPUSDT',calculationContextId:'ctx-missing'});
  await flush(140);
  const bounded={state:hooks.getState(),badge:statusBadge.textContent};

  process.stdout.write(JSON.stringify({race,unchangedBefore,unchangedAfter,changed,hiddenBefore,hiddenAfter,visible,rapid,bounded,versionCalls}));
})().catch((error)=>{console.error(error);process.exit(1);});
""".replace("__JS_PATH__", json.dumps(str(js_path)))

    result = subprocess.run(
        [node, "-e", harness],
        check=True,
        capture_output=True,
        text=True,
        timeout=15,
    )
    state = json.loads(result.stdout)

    assert state["race"]["state"]["knownVersion"] == 2
    assert state["race"]["ids"] == ["raced"]
    assert state["race"]["openCalls"] >= 2
    assert state["unchangedAfter"] == state["unchangedBefore"]
    assert state["changed"]["state"]["knownVersion"] == 3
    assert state["changed"]["ids"] == ["changed"]
    assert state["hiddenAfter"] == state["hiddenBefore"]
    assert state["visible"]["state"]["knownVersion"] == 4
    assert state["visible"]["ids"] == ["visible"]
    assert state["rapid"]["state"]["pendingVisibilityChecks"] == 0
    assert sorted(state["rapid"]["ids"]) == ["ctx-a", "ctx-b"]
    assert state["rapid"]["visibilityReads"] >= 2
    assert state["bounded"]["state"]["pendingVisibilityChecks"] == 1
    assert "Loading broker data" in state["bounded"]["badge"]



def _incremental_open_orders_fixture(monkeypatch, handler):
    service = master_service
    monkeypatch.setattr(service, "APP_PROFILE", "local")
    monkeypatch.setattr(service, "_OPEN_ORDERS_CACHE", {"payload": None, "version": 100, "expires_at": 0})
    monkeypatch.setattr(service, "_OPEN_ORDERS_LAST_GOOD_ITEMS", {})
    monkeypatch.setattr(service, "_OPEN_ORDERS_SERVICES", {})
    monkeypatch.setattr(service, "_OANDA_ACCOUNTS_CACHE", {})
    monkeypatch.setattr(service, "_OANDA_ACCOUNTS_INFLIGHT", {})
    monkeypatch.setattr(service, "_BYBIT_TIME_OFFSET_CACHE", {})
    monkeypatch.setattr(service, "_BYBIT_OPEN_FUNDING_CACHE", {})
    monkeypatch.setattr(service, "_OPEN_ORDERS_SOURCE_REFRESH_SECONDS", 1000.0)
    clock = [0.0]
    monkeypatch.setattr(service, "_open_orders_now", lambda: clock[0])
    monkeypatch.setattr(service, "_lookup_trade_context_for_open_item", lambda _row: None)
    monkeypatch.setattr(service, "_record_outbound_traffic", lambda *args, **kwargs: None)
    monkeypatch.setattr(service, "_get_oanda_config", lambda account: {
        "account_id": "CFG-" + account, "token": "TOKEN-" + account, "base_url": "https://oanda.test"})
    monkeypatch.setattr(service, "resolve_bybit_credentials_for", lambda account:
        (account, "KEY-" + account, "SECRET-" + account, "https://bybit.test", "fixture"))
    monkeypatch.setattr(service, "_load_pending_webhooks", lambda: [{"id": "pending", "status": "WAITING"}])
    reconciled = []
    monkeypatch.setattr(service, "_clean_pending_webhooks_for_open_items",
                        lambda pending, items, **kwargs: reconciled.append(list(items)) or (pending, False))
    monkeypatch.setattr(service, "_load_bounce_traders", lambda: [])
    monkeypatch.setattr(service.script_manager, "get", lambda _name: type("Script", (), {"is_running": False})())
    real_client = service.httpx.AsyncClient
    clients, requests = [], []
    opened = int(service.time.time() * 1000) - 60000

    def client_factory(**kwargs):
        index = len(clients)
        async def transport(request):
            account = str(request.headers.get("X-BAPI-API-KEY", request.headers.get("Authorization", ""))).split("-")[-1]
            record = (index, account, request.url.path, dict(request.url.params))
            requests.append(record)
            override = await handler(request, account, opened)
            if override is not None:
                return override
            path, params = request.url.path, request.url.params
            if path == "/v3/accounts":
                return service.httpx.Response(200, json={"accounts": [{"id": "CFG-" + account, "tags": ["MT4"]}]})
            if path.endswith("openTrades"):
                return service.httpx.Response(200, json={"trades": []})
            if path.endswith("pendingOrders"):
                return service.httpx.Response(200, json={"orders": [{"id": "oanda-" + account,
                    "instrument": "EUR_USD", "units": "1", "type": "LIMIT", "state": "PENDING"}]})
            if path == "/v5/market/time":
                return service.httpx.Response(200, json={"retCode": 0, "result": {"timeSecond": str(service.time.time())}})
            if path == "/v5/user/query-api":
                return service.httpx.Response(200, json={"retCode": 0, "result": {"permissions": {}}})
            position = {"symbol": "BTCUSDT", "size": "1", "side": "Buy", "positionIdx": 0,
                        "createdTime": str(opened), "settleCoin": "USDT"}
            rows = []
            if path == "/v5/position/list" and (params.get("symbol") or params.get("settleCoin") == "USDT"):
                rows = [position]
            if path == "/v5/order/realtime" and params.get("settleCoin") == "USDT":
                rows = [{"symbol": "BTCUSDT", "orderId": "bybit-" + account, "orderStatus": "New", "qty": "1"}]
            if path == "/v5/execution/list":
                rows = [{"symbol": "BTCUSDT", "positionIdx": 0, "side": "Buy", "execQty": "1",
                         "execTime": str(opened), "execId": "opening"}]
            if path == "/v5/account/transaction-log":
                rows = [{"transactionId": "received", "symbol": "BTCUSDT", "currency": "USDT", "funding": ".30", "transactionTime": str(opened + 1000)},
                        {"transactionId": "paid", "symbol": "BTCUSDT", "currency": "USDT", "funding": "-.10", "transactionTime": str(opened + 2000)}]
            return service.httpx.Response(200, json={"retCode": 0, "result": {"list": rows, "nextPageCursor": ""}})
        client = real_client(transport=service.httpx.MockTransport(transport), trust_env=False, **kwargs)
        clients.append(client)
        return client
    monkeypatch.setattr(service.httpx, "AsyncClient", client_factory)
    return clock, clients, requests, reconciled


async def _open_orders_eventually(predicate):
    for _ in range(400):
        if predicate():
            return
        await asyncio.sleep(.005)
    raise AssertionError("Controlled Open Orders outcome did not publish")


def test_open_orders_incremental_collection_accepts_slow_valid_sources_without_restart(monkeypatch: pytest.MonkeyPatch) -> None:
    service = master_service
    async def scenario():
        auth, position, funding, discovery = (asyncio.Event() for _ in range(4))
        phase = [1]
        obsolete_funding = asyncio.Event()
        obsolete_started, obsolete_cancelled = asyncio.Event(), asyncio.Event()
        async def handler(request, account, opened):
            path, params = request.url.path, request.url.params
            if phase[0] == 1:
                if path == "/v5/user/query-api" and account == "demo":
                    await auth.wait()
                if path == "/v5/position/list" and params.get("settleCoin") == "USDC" and account == "live":
                    await position.wait()
                if path == "/v5/account/transaction-log" and account == "live":
                    await funding.wait()
                if path == "/v3/accounts" and account == "live":
                    await discovery.wait()
            elif phase[0] == 2 and path == "/v5/account/transaction-log" and account == "live":
                obsolete_started.set()
                try:
                    await obsolete_funding.wait()
                finally:
                    obsolete_cancelled.set()
            return None
        clock, clients, requests, reconciled = _incremental_open_orders_fixture(monkeypatch, handler)
        duplicate_discovery = []
        try:
            initial = json.loads((await service.list_open_orders(force=True)).body)
            assert initial["pending"] and not initial["empty_confirmed"] and not initial["items"]
            owner = service._OPEN_ORDERS_SERVICES[asyncio.get_running_loop()]
            job = owner.job
            await _open_orders_eventually(lambda: job.payload and any(row.get("id") == "bybit-live" for row in job.payload["items"]))
            healthy = job.payload
            assert {"oanda-live", "oanda-demo", "bybit-live"} <= {row.get("id") for row in healthy["items"]}
            assert not any(account == "demo" and path in {"/v5/position/list", "/v5/order/realtime"}
                           for _, account, path, _ in requests)
            assert not reconciled
            # Duplicate cold discovery waits share the existing owned underlying request.
            async def same_discovery():
                token = service._OPEN_ORDERS_JOB_SCOPE.set(job)
                try:
                    return await service._get_cached_oanda_accounts(base_url="https://oanda.test", api_key="TOKEN-live")
                finally:
                    service._OPEN_ORDERS_JOB_SCOPE.reset(token)
            duplicate_discovery = [asyncio.create_task(same_discovery()) for _ in range(2)]
            await asyncio.sleep(.01)
            assert sum(path == "/v3/accounts" and account == "live" for _, account, path, _ in requests) == 1
            before = len(requests)
            # Cross the former 4/26/28/32/60-second thresholds using the injected source clock.
            clock[0] = 65
            snapshots = await asyncio.gather(*(service.list_open_orders(force=True) for _ in range(12)))
            assert all(json.loads(response.body)["pending"] for response in snapshots)
            assert len(requests) == before and owner.job is job and not job.obsolete
            assert not job.payload["errors"] and not job.payload["empty_confirmed"]
            disconnected = asyncio.Event()
            async def consumer():
                await service.list_open_orders(force=True)
                disconnected.set()
                await asyncio.Event().wait()
            request = asyncio.create_task(consumer())
            await disconnected.wait()
            request.cancel()
            with pytest.raises(asyncio.CancelledError):
                await request
            assert owner.job is job and any(not task.done() for task in job.tasks)

            auth.set(); position.set(); discovery.set()
            await asyncio.gather(*duplicate_discovery)
            duplicate_discovery.clear()
            await _open_orders_eventually(lambda: job.payload["core_complete"])
            assert job.payload["pending"] and not job.payload["empty_confirmed"] and not reconciled
            live_position = next(row for row in job.payload["items"] if row.get("broker") == "Bybit"
                                 and row.get("account") == "live" and row.get("type") == "Position")
            assert all(live_position.get(key) is None for key in ("funding_paid", "funding_received", "net_funding"))
            clock[0] = 130
            await service.list_open_orders(force=True)
            assert job.payload["pending"]
            funding.set()
            await _open_orders_eventually(lambda: not job.payload["pending"])
            loaded = json.loads((await service.list_open_orders()).body)
            assert loaded["core_complete"] and not loaded["errors"]
            live_position = next(row for row in loaded["items"] if row.get("broker") == "Bybit"
                                 and row.get("account") == "live" and row.get("type") == "Position")
            assert live_position["funding_paid"] == pytest.approx(.10)
            assert live_position["funding_received"] == pytest.approx(.30)
            assert live_position["net_funding"] == pytest.approx(.20)
            assert loaded["version"] == 100 and loaded["progress_revision"] > initial["progress_revision"]
            assert job.metrics["client_setups"] == len(clients) == 4
            assert job.metrics["time-sync_setups"] == 1
            assert job.metrics["discovery_setups"] == 2
            assert len(requests) > len(clients) * 3
            assert all(row.get("account_label_suffix") == "MT4" for row in loaded["items"] if row["broker"] == "OANDA")
            first_clients = list(clients)

            # Invalidation owns cancellation/awaiting and cannot let late funding publish.
            phase[0] = 2
            service._BYBIT_OPEN_FUNDING_CACHE.clear()
            service._invalidate_open_orders_cache()
            assert not job.authoritative
            next_generation = json.loads((await service.list_open_orders()).body)
            assert any(row["source_stale"] for row in next_generation["items"])
            assert next_generation["warnings"] and not next_generation["core_complete"]
            await asyncio.wait_for(obsolete_started.wait(), 2)
            old = owner.job
            assert old is not job and all(client.is_closed for client in first_clients)
            assert old.payload["pending"] and not old.payload["empty_confirmed"]
            phase[0] = 3
            service._invalidate_open_orders_cache()
            await service.list_open_orders()
            current = owner.job
            await _open_orders_eventually(lambda: current.payload["core_complete"] and not current.payload["pending"])
            assert obsolete_cancelled.is_set() and not old.tasks and not old.clients and not old.auxiliary
            obsolete_funding.set()
            await asyncio.sleep(0)
            assert service._OPEN_ORDERS_CACHE["payload"]["version"] == 102
            assert current.payload["version"] == 102 and not current.payload["refresh_superseded"]

            # Shutdown cancels genuinely pending service work and closes all pooled clients.
            phase[0] = 2
            obsolete_funding.clear()
            obsolete_started.clear()
            service._BYBIT_OPEN_FUNDING_CACHE.clear()
            service._invalidate_open_orders_cache()
            await service.list_open_orders()
            await asyncio.wait_for(obsolete_started.wait(), 2)
            stopping = owner.job
            await service._shutdown_open_orders_jobs()
            assert not stopping.tasks and not stopping.auxiliary and not stopping.clients
            assert not service._OPEN_ORDERS_SERVICES and all(client.is_closed for client in clients)
        finally:
            await service._shutdown_open_orders_jobs()
            for task in duplicate_discovery:
                task.cancel()
            await asyncio.gather(*duplicate_discovery, return_exceptions=True)
    asyncio.run(asyncio.wait_for(scenario(), 15))


def test_open_orders_recovery_is_source_scoped_and_diagnostics_remain_stable(monkeypatch: pytest.MonkeyPatch) -> None:
    service = master_service
    async def scenario():
        discovery, recovery = asyncio.Event(), asyncio.Event()
        rate_limit = [True]
        recovering = asyncio.Event()
        async def handler(request, account, opened):
            path, params = request.url.path, request.url.params
            if path == "/v3/accounts":
                await discovery.wait()
            if path == "/v5/order/realtime" and account == "live" and params.get("category") == "inverse":
                if rate_limit[0]:
                    return service.httpx.Response(200, json={"retCode": 10006, "retMsg": "rate limit api_key=KEY-live api_secret=SECRET-live"})
                recovering.set()
                await recovery.wait()
            if path == "/v5/order/realtime" and account == "demo" and params.get("category") == "option":
                return service.httpx.Response(200, json={"retCode": 10005, "retMsg": "permission denied"})
            return None
        clock, clients, requests, reconciled = _incremental_open_orders_fixture(monkeypatch, handler)
        failed_key = "Bybit/live/inverse/n/a/orders"
        definitive_key = "Bybit/demo/option/n/a/orders"
        def count(key):
            account, category = ("live", "inverse") if key == failed_key else ("demo", "option")
            return sum(mode == account and path == "/v5/order/realtime" and params.get("category") == category
                       for _, mode, path, params in requests)
        try:
            await service.list_open_orders()
            job = service._OPEN_ORDERS_SERVICES[asyncio.get_running_loop()].job
            await _open_orders_eventually(lambda: job.sources[failed_key]["state"] == "failed" and job.sources[definitive_key]["state"] == "failed")
            first_errors = json.loads(json.dumps(job.payload["errors"]))
            assert {error["source_key"] for error in first_errors} == {failed_key, definitive_key}
            assert "KEY-live" not in str(first_errors) and "SECRET-live" not in str(first_errors)
            assert not job.payload["empty_confirmed"] and not job.payload["core_complete"] and not reconciled
            await _open_orders_eventually(lambda: all(entry["state"] not in {"pending", "blocked"}
                for entry in job.sources.values() if entry["meta"]["source_type"] != "account discovery"))
            healthy_reads = {(index, mode, path, str(params)): requests.count((index, mode, path, params))
                             for index, mode, path, params in requests
                             if not (path == "/v5/order/realtime" and params.get("category") in {"inverse", "option"})}
            before = len(requests)
            for _ in range(12):
                await service.list_open_orders()
                await service.open_orders_version()
            assert len(requests) == before and count(failed_key) == count(definitive_key) == 1
            discovery.set()
            await _open_orders_eventually(lambda: all(entry["state"] != "pending" for entry in job.sources.values()))
            assert job.payload["errors"] == first_errors
            assert any(row.get("id") == "bybit-live" for row in job.payload["items"])

            # Only transient failures get automatic, bounded, exponential recovery.
            for due, expected in ((5, 2), (15, 3)):
                clock[0] = due
                await service.open_orders_version()
                await _open_orders_eventually(lambda: count(failed_key) == expected and job.sources[failed_key]["state"] == "failed")
                assert count(definitive_key) == 1
            clock[0] = 100
            for _ in range(10):
                await service.list_open_orders()
            assert count(failed_key) == 3 and count(definitive_key) == 1
            assert len(job.payload["errors"]) == 2

            rate_limit[0] = False
            await service.list_open_orders(force=True)
            await asyncio.wait_for(recovering.wait(), 2)
            assert job.sources[failed_key]["state"] == "pending"
            assert failed_key in {error["source_key"] for error in job.payload["errors"]}
            assert not reconciled
            recovery.set()
            await _open_orders_eventually(lambda: job.sources[failed_key]["state"] == "complete" and job.sources[definitive_key]["state"] == "failed")
            assert {error["source_key"] for error in job.payload["errors"]} == {definitive_key}
            assert count(failed_key) == 4 and count(definitive_key) == 2
            for index, mode, path, params in requests:
                if (index, mode, path, str(params)) in healthy_reads:
                    assert requests.count((index, mode, path, params)) == healthy_reads[(index, mode, path, str(params))]
            assert not reconciled and not job.payload["empty_confirmed"]

            # Pagination/lifecycle safeguards from the former cutoff regression still hold.
            async def repeated_page(**kwargs):
                return {"result": {"list": [{"orderId": "page-one", "symbol": "ETHUSDC"}], "nextPageCursor": "same"}}
            monkeypatch.setattr(service, "_bybit_signed_get", repeated_page)
            token = service._OPEN_ORDERS_READ_SCOPE.set(True)
            try:
                rows, errors = await service._fetch_bybit_orders_for_category(base_url="https://fixture.test",
                    api_key="KEY", api_secret="SECRET", category="option", account_context="demo")
            finally:
                service._OPEN_ORDERS_READ_SCOPE.reset(token)
            assert [row["orderId"] for row in rows] == ["page-one"] and "did not progress" in str(errors)
            position = {"type": "Position", "account": "demo", "category": "linear", "instrument": "BTCUSDT",
                        "position_idx": 0, "side": "Buy", "size": 1,
                        "opened_at": int(service.time.time() * 1000) - 10000, "settlement_currency": "USDT"}
            service._BYBIT_OPEN_FUNDING_CACHE.clear()
            warnings = await service._enrich_bybit_open_position_funding([position], base_url="https://fixture.test",
                       api_key="KEY", api_secret="SECRET", account_context="demo")
            assert "did not progress" in str(warnings) and position["net_funding"] is None
            assert not service._BYBIT_OPEN_FUNDING_CACHE
            async def executions(**kwargs):
                return [{"symbol": "BTCUSDT", "positionIdx": 0, "side": "Buy", "execQty": "1",
                         "execTime": str(position["opened_at"])}]
            monkeypatch.setattr(service, "_fetch_bybit_executions_chunked", executions)
            monkeypatch.setattr(service, "_fetch_bybit_transaction_log", repeated_page)
            warnings = await service._enrich_bybit_open_position_funding([position], base_url="https://fixture.test",
                       api_key="KEY", api_secret="SECRET", account_context="demo")
            assert "did not progress" in str(warnings) and position["net_funding"] is None
            assert not service._BYBIT_OPEN_FUNDING_CACHE
        finally:
            await service._shutdown_open_orders_jobs()
            assert all(client.is_closed for client in clients)
    asyncio.run(asyncio.wait_for(scenario(), 15))


def test_open_orders_routine_refresh_keeps_recent_rows_and_source_failures_stable(monkeypatch: pytest.MonkeyPatch) -> None:
    service = master_service

    async def scenario():
        clock = [0.0]
        monkeypatch.setattr(service, "_open_orders_now", lambda: clock[0])
        monkeypatch.setattr(service, "_OPEN_ORDERS_CACHE", {"version": 300})
        monkeypatch.setattr(service, "_OPEN_ORDERS_LAST_GOOD_ITEMS", {})
        # Keep this source-lifecycle regression synthetic, with no reconciliation/state writes.
        reconciled = []
        def payload(items, errors, warnings, version, complete):
            reconciled.append(complete)
            return {"items": items, "errors": errors, "warnings": warnings,
                    "version": version, "updated_at": "fixture"}
        monkeypatch.setattr(service, "_open_orders_payload", payload)
        owner = service._OpenOrdersService()
        job = service._OpenOrdersJob(owner, [], "fixture", 300)
        owner.job = job
        gate = asyncio.Event()
        failing = [False]
        healthy_calls = [0]
        row = {"broker": "Bybit", "account": "demo", "category": "linear",
               "instrument": "BTCUSDT", "type": "Order", "id": "accepted"}
        async def healthy():
            healthy_calls[0] += 1
            await gate.wait()
            return {"items": [row]}
        failure = {"message": "System under maintenance, please try again later.",
                   "http_status": "503", "transient": True}
        retry = asyncio.Event()
        async def affected():
            await retry.wait()
            return {"items": [], "errors": [failure]} if failing[0] else {"items": [dict(row, broker="OANDA", account="live", id="retained-oanda")]}
        metadata = {"broker": "Bybit", "account": "demo", "category": "linear",
                    "source_type": "orders", "endpoint": "/v5/order/realtime"}
        good = job.add("healthy", metadata, healthy)
        bad = job.add("affected", dict(metadata, broker="OANDA", account="live",
                      account_id="account-one", endpoint="/v3/accounts/account-one/pendingOrders"), affected)
        try:
            job.publish()
            assert job.payload["pending"] and not job.payload["empty_confirmed"]
            assert not job.payload["core_complete"] and not job.payload["items"]
            gate.set()
            retry.set()
            await _open_orders_eventually(lambda: not job.pending)
            assert job.payload["core_complete"] and not job.payload["warnings"]
            last_success = good["last_success_at"]
            for now in (60.0, 120.0):
                gate.clear()
                clock[0] = now
                job.poll()
                retained = job.payload["items"][0]
                assert retained["source_pending"] and not retained["source_stale"]
                assert retained["source_last_success_at"] == last_success
                assert not job.payload["warnings"] and not job.payload["empty_confirmed"]
                assert not job.payload["core_complete"] and not reconciled[-1]
                gate.set()
                await _open_orders_eventually(lambda: good["state"] == "complete")
                last_success = good["last_success_at"]

            failing[0] = True
            job.launch(bad)
            await _open_orders_eventually(lambda: bad["state"] == "failed")
            errors = job.payload["errors"]
            bad_success = bad["last_success_at"]
            failed_row = next(item for item in job.payload["items"] if item["id"] == "retained-oanda")
            assert failed_row["source_stale"] and failed_row["source_last_success_at"] == bad_success
            warnings = job.payload["warnings"]
            retry.clear()
            clock[0] = bad["next_retry"]
            job.poll()
            assert bad["state"] == "pending" and job.payload["errors"] == errors
            assert bad["last_success_at"] == bad_success
            assert job.payload["warnings"] == warnings
            assert next(item for item in job.payload["items"] if item["id"] == "retained-oanda")["source_stale"]
            # An unrelated successful publication cannot clear this source's failure.
            job.launch(good)
            await _open_orders_eventually(lambda: good["state"] == "complete")
            assert job.payload["errors"] == errors and not job.payload["empty_confirmed"]
            failing[0] = False
            retry.set()
            await _open_orders_eventually(lambda: bad["state"] == "complete")
            assert not job.payload["errors"]

            # Age changes provenance without canceling a legitimate delayed read.
            gate.clear()
            clock[0] = good["last_success"] + service._OPEN_ORDERS_STALE_AFTER_SECONDS + 1
            job.poll()
            aged = job.payload["items"][0]
            assert aged["source_pending"] and aged["source_stale"] and job.payload["warnings"]
            assert aged["source_last_success_at"] == good["last_success_at"]
            assert not job.payload["empty_confirmed"] and good["task"] is not None
            gate.set()
            await _open_orders_eventually(lambda: good["state"] == "complete")
            assert not job.payload["warnings"] and not job.payload["items"][0]["source_stale"]
            assert healthy_calls[0] == 5
        finally:
            await job.close()
        assert not job.tasks and not job.clients

    asyncio.run(asyncio.wait_for(scenario(), 10))


def test_open_orders_browser_preserves_pending_data_and_confirms_matching_submit() -> None:
    node = shutil.which("node")
    assert node, "node is required for the Open Orders browser regression"
    harness = r"""
const fs=require('fs');
class Element{
  constructor(){this.children=[];this.style={};this.textContent='';this.handlers={};this.open=false;this.writes=0;}
  set innerHTML(value){this.children=[];this.writes++;}
  appendChild(value){this.children.push(value);}
  addEventListener(event,handler){this.handlers[event]=handler;}
  querySelector(){return null;}
}
const badge=new Element(),tbody=new Element(),table=new Element();table.querySelector=()=>tbody;
const empty=new Element(),elements={'open-orders-status':badge,'open-orders-table':table,'refresh-btn':new Element(),
'open-orders-empty':empty,'open-orders-errors':new Element(),'open-orders-warnings':new Element()};
for(const id of ['open-orders-errors','open-orders-warnings']){
  const box=elements[id];box.list=new Element();box.summary=new Element();
  box.querySelector=selector=>selector==='ul'?box.list:selector==='summary'?box.summary:null;
}
const handlers={};let virtual=0;
global.performance={now:()=>virtual};
global.window={__OPEN_ORDERS_TESTING__:true,__OPEN_ORDERS_GET_TIMEOUT_MS__:25,addEventListener(){}};
global.document={hidden:false,getElementById:id=>elements[id]||null,createElement:()=>new Element(),
addEventListener:(key,fn)=>{handlers[key]=fn;}};
global.BroadcastChannel=undefined;global.localStorage={setItem(){}};
global.setInterval=()=>1;global.clearInterval=()=>{};
const timers=new Set(),nativeTimeout=setTimeout,nativeClear=clearTimeout;
global.setTimeout=(fn,delay)=>{const timer=nativeTimeout(()=>{timers.delete(timer);fn();},delay);timers.add(timer);return timer;};
global.clearTimeout=timer=>{timers.delete(timer);nativeClear(timer);};
const flush=async()=>{for(let i=0;i<20;i++)await new Promise(resolve=>setImmediate(resolve));};
const reply=payload=>({ok:true,status:200,statusText:'OK',text:async()=>JSON.stringify(payload)});
let revision=1,mode='healthy',aborts=0,mutations=0,active=0,maxActive=0;
const urls=[];
const unrelated={broker:'Bybit',account:'live',category:'inverse',source_key:'live-failed',message:'upstream unavailable'};
const matching={broker:'Bybit',account:'demo',category:'linear',type:'Order',instrument:'BTCUSDT',
id:'submitted',status:'New',collection_version:1,source_key:'demo-healthy',source_stale:false};
let snapshot={version:1,progress_revision:revision,items:[],errors:[],warnings:[],pending:true,core_complete:false,
empty_confirmed:false,sources:[{state:'pending'}]};
global.fetch=async(url,options={})=>{
  urls.push(String(url));if(options.method&&options.method!=='GET')mutations++;
  if(String(url).includes('/version'))return reply({version:1,progress_revision:revision,pending:snapshot.pending});
  if(mode==='body'){
    active++;maxActive=Math.max(maxActive,active);
    return {ok:true,status:200,statusText:'OK',text:()=>new Promise((_,reject)=>options.signal.addEventListener('abort',()=>{
      active--;aborts++;reject(new Error('aborted'));},{once:true}))};
  }
  return reply(snapshot);
};
eval(fs.readFileSync(__JS_PATH__,'utf8'));
(async()=>{
  const hooks=window.__openOrdersTestHooks;await flush();
  const initial={text:empty.textContent,state:hooks.getState(),badge:badge.textContent};
  const event={type:'state-changed',action:'submit',eventId:'one',broker:'bybit',account:'demo',category:'linear',
orderId:'submitted',symbol:'BTCUSDT',submittedAt:Date.now()};
  const freshDifferent={...matching,id:'different',order_link_id:'different-link',
calculation_context_id:'different-context',opened_at:event.submittedAt};
  const identityChecks=['orderId','orderLinkId','calculationContextId'].map(key=>{
    const supplied={...event,orderId:undefined,[key]:'expected'};
    const rowKey={orderId:'id',orderLinkId:'order_link_id',calculationContextId:'calculation_context_id'}[key];
    return {mismatch:hooks.itemMatchesSubmission(freshDifferent,supplied),
match:hooks.itemMatchesSubmission({...freshDifferent,[rowKey]:'expected'},supplied)};
  });
  const fallback=hooks.itemMatchesSubmission(freshDifferent,{...event,orderId:undefined,symbol:'BTCUSDT'});
  const oneOfSeveral=hooks.itemMatchesSubmission(freshDifferent,{...event,orderLinkId:'different-link'});
  hooks.handleStateChange(event);hooks.handleStateChange(event);await flush();
  virtual=65000;
  const reads=urls.filter(url=>!url.includes('/version')).length;
  for(let i=0;i<10;i++)await hooks.pollVersion();
  const pending={text:empty.textContent,state:hooks.getState(),reads:urls.filter(url=>!url.includes('/version')).length-reads};
  revision=2;snapshot={...snapshot,progress_revision:revision,items:[{...matching,source_stale:true},{...matching,account:'live'}],errors:[unrelated]};
  await hooks.pollVersion();await flush();
  const stale={state:hooks.getState(),ids:window.__openOrdersItems.map(row=>row.id),errors:window.__openOrdersErrors,badge:badge.textContent};
  const errorsBox=elements['open-orders-errors'],warningsBox=elements['open-orders-warnings'];
  const maintenance=[1,2].flatMap(account=>['positions','orders'].map(source=>({
    broker:'OANDA',account:'live',account_id:'account-'+account,source_type:source,
    source_key:'oanda-'+account+'-'+source,endpoint:'/v3/accounts/account-'+account+'/'+(source==='positions'?'openTrades':'pendingOrders'),
    http_status:'503',message:'System under maintenance, please try again later.'
  })));
  revision=3;snapshot={...snapshot,progress_revision:revision,items:[{...matching,source_pending:true}],errors:maintenance};
  await hooks.pollVersion();await flush();
  const initiallyCollapsed=!errorsBox.open;
  errorsBox.open=true;
  const detailsWrites=errorsBox.list.writes;
  const routine={state:hooks.getState(),warnings:warningsBox.style.display,rowClass:tbody.children[0]?.className||'',initiallyCollapsed,
summary:errorsBox.summary.textContent,details:errorsBox.list.children.map(li=>li.textContent)};
  revision=4;snapshot={...snapshot,progress_revision:revision};
  await hooks.pollVersion();await flush();
  const stableDetails={open:errorsBox.open,writes:errorsBox.list.writes-detailsWrites};
  revision=5;snapshot={...snapshot,progress_revision:revision,errors:[{...maintenance[0],message:'Service unavailable'}]};
  await hooks.pollVersion();await flush();
  const generic503=errorsBox.summary.textContent;
  virtual=130000;
  revision=6;snapshot={...snapshot,progress_revision:revision,items:[freshDifferent],errors:[unrelated]};
  await hooks.pollVersion();await flush();
  const mismatched={state:hooks.getState(),ids:window.__openOrdersItems.map(row=>row.id),badge:badge.textContent};
  revision=7;snapshot={...snapshot,progress_revision:revision,items:[matching],errors:[unrelated]};
  await hooks.pollVersion();await flush();
  const confirmed={state:hooks.getState(),ids:window.__openOrdersItems.map(row=>row.id),errors:window.__openOrdersErrors,badge:badge.textContent};
  mode='body';await Promise.all([hooks.refresh('manual'),hooks.refresh('manual')]);
  const failed={state:hooks.getState(),ids:window.__openOrdersItems.map(row=>row.id),text:empty.textContent,aborts};
  mode='healthy';await hooks.pollVersion();await flush();
  const recovered={state:hooks.getState(),ids:window.__openOrdersItems.map(row=>row.id)};
  document.hidden=true;
  const beforeHidden=urls.length;
  hooks.handleStateChange({...event,eventId:'two',orderId:'hidden'});
  await hooks.pollVersion();await flush();
  const hiddenCalls=urls.length-beforeHidden;
  document.hidden=false;
  revision=8;snapshot={...snapshot,progress_revision:revision,items:[{...matching,id:'hidden'}]};
  handlers.visibilitychange();await flush();
  const visible={state:hooks.getState(),badge:badge.textContent};
  revision=9;snapshot={version:1,progress_revision:revision,items:[],errors:[],warnings:[],pending:false,
core_complete:true,empty_confirmed:true,sources:[{state:'complete'}]};
  await hooks.refresh('manual');
  process.stdout.write(JSON.stringify({routine,stableDetails,generic503,identityChecks,fallback,oneOfSeveral,initial,pending,stale,mismatched,confirmed,failed,recovered,hiddenCalls,visible,
emptyText:empty.textContent,mutations,active,maxActive,timers:timers.size,forced:urls.filter(url=>url.includes('force=1')).length}));
})().catch(error=>{console.error(error);process.exit(1);});
""".replace("__JS_PATH__", json.dumps(str(ROOT / "render" / "static" / "open_orders.js")))
    result = subprocess.run([node, "-e", harness], check=True, capture_output=True, text=True, encoding="utf-8", timeout=10)
    state = json.loads(result.stdout)
    assert state["routine"]["state"]["pendingVisibilityChecks"] == 1
    assert state["routine"]["warnings"] == "none" and state["routine"]["rowClass"] == ""
    assert state["routine"]["initiallyCollapsed"] is True
    assert state["routine"]["summary"] == "OANDA live reports maintenance \u2014 4 affected sources"
    assert len(state["routine"]["details"]) == 4
    assert all("System under maintenance" in detail for detail in state["routine"]["details"])
    assert any("account-1" in detail and "openTrades" in detail for detail in state["routine"]["details"])
    assert any("account-2" in detail and "pendingOrders" in detail for detail in state["routine"]["details"])
    assert state["stableDetails"] == {"open": True, "writes": 0}
    assert "maintenance" not in state["generic503"]
    assert state["identityChecks"] == [{"mismatch": False, "match": True}] * 3
    assert state["fallback"] is True and state["oneOfSeveral"] is True
    assert state["initial"]["text"] == "Loading broker data"
    assert "No open" not in state["pending"]["text"]
    assert state["pending"]["state"]["pendingVisibilityChecks"] == 1 and state["pending"]["reads"] == 0
    assert state["stale"]["state"]["pendingVisibilityChecks"] == 1
    assert state["stale"]["errors"][0]["source_key"] == "live-failed"
    assert state["mismatched"]["state"]["pendingVisibilityChecks"] == 1
    assert state["mismatched"]["ids"] == ["different"]
    assert "now visible" not in state["mismatched"]["badge"]
    assert state["confirmed"]["state"]["pendingVisibilityChecks"] == 0
    assert state["confirmed"]["ids"] == ["submitted"] and "now visible" in state["confirmed"]["badge"]
    assert state["confirmed"]["errors"][0]["source_key"] == "live-failed"
    assert state["failed"]["aborts"] == 1 and not state["failed"]["state"]["refreshInFlight"]
    assert state["failed"]["ids"] == ["submitted"] and state["recovered"]["ids"] == ["submitted"]
    assert state["hiddenCalls"] == 0 and state["visible"]["state"]["pendingVisibilityChecks"] == 0
    assert "now visible" in state["visible"]["badge"]
    assert state["emptyText"] == "No open orders or positions."
    assert state["mutations"] == 0 and state["active"] == 0 and state["maxActive"] == 1
    assert state["timers"] == 0 and state["forced"] == 2



def test_open_orders_metadata_survives_reload_and_rejects_unrelated_contexts(monkeypatch, tmp_path):
    from test_master_service_calculator_api import _phase3_accepted_context_fixture
    service = master_service
    cases, posts = _phase3_accepted_context_fixture(monkeypatch, tmp_path, service)
    monkeypatch.setattr(service, "_load_pending_webhooks", lambda: [])
    monkeypatch.setattr(service, "_load_bounce_traders", lambda: [])
    monkeypatch.setattr(service.script_manager, "get", lambda name: type("Script", (), {"is_running": False})())
    monkeypatch.setattr(service, "_OPEN_ORDERS_CACHE", {"version": 400, "payload": None})
    monkeypatch.setattr(service, "_OPEN_ORDERS_LAST_GOOD_ITEMS", {})
    clock = [0.0]
    monkeypatch.setattr(service, "_open_orders_now", lambda: clock[0])
    monkeypatch.setattr(service, "_open_orders_configuration", lambda: ([], "metadata-fixture"))

    async def scenario():
        for quote, payload in cases:
            accepted = json.loads((await service.calculator_submit(payload)).body)
            assert accepted["ok"], accepted
        assert len(posts) == 4
        # Force a disk reload, rather than reusing a quote/context object in memory.
        service._TRADE_CONTEXTS_CACHE.clear()
        contexts = service._load_trade_contexts()
        assert len(contexts) == 4 and all(row.get("order_id") for row in contexts)
        now = int(service.time.time() * 1000)
        opened = now - 30000
        async def positions(**kwargs):
            return ([{"symbol": "BTCUSDT", "size": ".01", "side": "Buy", "avgPrice": "100",
                      "positionIdx": 0, "createdTime": str(opened), "settleCoin": "USDT"}], [])
        async def orders(**kwargs):
            return ([{"symbol": "BTCUSDT", "qty": ".01", "side": "Buy", "orderId": "bb-live",
                      "orderLinkId": "link-live", "orderStatus": "New", "orderType": "Limit",
                      "positionIdx": 0, "settleCoin": "USDT", "createdTime": str(opened)}], [])
        monkeypatch.setattr(service, "_fetch_bybit_positions_for_category", positions)
        monkeypatch.setattr(service, "_fetch_bybit_orders_for_category", orders)
        monkeypatch.setattr(service, "_confirm_bybit_position_still_open", lambda **k: asyncio.sleep(0, result=True))
        async def oanda(**kwargs):
            if kwargs["endpoint"].endswith("openTrades"):
                return {"trades": [{"id": "trade-demo", "instrument": "EUR_USD", "currentUnits": "10",
                                    "price": "1.1", "openTime": service._utc_now_iso()}]}
            return {"orders": [{"id": "oa-live", "instrument": "EUR_USD", "units": "10",
                                "price": "1.1", "type": "LIMIT", "state": "PENDING"}]}
        monkeypatch.setattr(service, "_fetch_oanda_json", oanda)
        bybit_position = (await service._collect_bybit_open_items(base_url="https://bybit.test",
            api_key="key-demo", api_secret="secret", account_context="demo", skip_auth=True,
            position_categories=["linear"], order_categories=[], enrich_funding=False))["items"][0]
        assert not bybit_position["context_linked"] and bybit_position["stop_loss_ticks"] is None
        bybit_order = (await service._collect_bybit_open_items(base_url="https://bybit.test",
            api_key="key-live", api_secret="secret", account_context="live", skip_auth=True,
            position_categories=[], order_categories=["linear"], enrich_funding=False))["items"][0]
        oa_position = (await service._collect_oanda_open_items(base_url="https://oanda.test",
            account_id="account-demo", api_key="token", account_context="demo", source_type="positions"))["items"][0]
        oa_order = (await service._collect_oanda_open_items(base_url="https://oanda.test",
            account_id="account-live", api_key="token", account_context="live", source_type="orders"))["items"][0]
        assert oa_position["trade_id"] == "trade-demo" and oa_position["account_id"] == "account-demo"
        for row in (bybit_order, oa_position, oa_order):
            assert row["context_linked"] and row["stop_loss_ticks"] == "35"
            assert row["risk_value"] == "10" and row["is_test_trade"] == "No"
            assert row["pattern"] == "Channel" and row["timeframe"] == "15MIN"
        assert bybit_order["order_type"] == "Limit" and bybit_order["target_mode_display"] == "Ticks"
        assert bybit_order["take_profit_ticks"] == "70" and bybit_order["risk_reward"] is None
        assert bybit_order["risk_value_display"] == "10%" and bybit_order["risk_unit"] == "%"
        assert oa_position["order_type"] == "Market" and oa_position["risk_value_display"] == "AUD 10"
        assert oa_position["risk_unit"] == "AUD" and oa_order["risk_reward"] == "2"
        assert oa_order["target_mode_display"] == "Risk/Reward" and oa_order["take_profit_ticks"] is None
        for changed in (dict(bybit_order, account="demo"), dict(bybit_order, order_link_id="wrong"),
                        dict(oa_position, account_id="another-account"), dict(bybit_order, side="Sell"),
                        dict(bybit_order, category="inverse"), dict(bybit_order, settlement_currency="USDC")):
            changed.pop("calculation_context_id", None)
            assert not service._enrich_open_item_with_trade_context(changed)["context_linked"]
        demo_context = next(row for row in contexts if row.get("calculation_context_id") == "ctx-bybit-demo")
        unrelated = dict(demo_context, calculation_context_id="unrelated-recent", order_id="another-order",
                         order_link_id="another-link", risk_value="1000")
        unrelated.pop("context_id", None)
        service._upsert_trade_context(unrelated)
        unknown = dict(broker="Bybit", account="demo", category="linear", instrument="BTCUSDT",
                       side="Buy", type="Order", id="broker-only", order_type="Limit", opened_at=opened)
        assert not service._enrich_open_item_with_trade_context(unknown)["context_linked"]
        assert unknown["order_type"] == "Limit" and unknown["risk_value"] is None

        execution_rows = [{"symbol": "BTCUSDT", "orderId": "bb-demo", "execId": "fill-bb",
                           "positionIdx": 0, "side": "Buy", "execQty": ".01", "execTime": str(opened)}]
        monkeypatch.setattr(service, "_fetch_bybit_executions_chunked", lambda **k: asyncio.sleep(0, result=list(execution_rows)))
        # Metadata from successful execution reads is independent of unavailable funding.
        async def funding_unavailable(**kwargs):
            raise ValueError("fixture optional funding unavailable")
        monkeypatch.setattr(service, "_fetch_bybit_open_funding_transactions_cached", funding_unavailable)
        enriched_position = dict(bybit_position)
        warnings = await service._enrich_bybit_open_position_funding([enriched_position],
            base_url="https://bybit.test", api_key="key-demo", api_secret="secret", account_context="demo")
        assert warnings and enriched_position["funding_paid"] is None
        assert enriched_position["context_linked"] and enriched_position["order_type"] == "Market"
        assert enriched_position["risk_value_display"] == "AUD 10" and enriched_position["risk_reward"] == "2"
        assert enriched_position["take_profit_ticks"] is None
        hedge = dict(bybit_position, position_idx=1)
        assert not service._enrich_open_item_with_trade_context(dict(hedge, raw_refs=enriched_position["raw_refs"]))["context_linked"]
        # A second contributing order with different calculator intent is not a newest-context choice.
        other = dict(demo_context, calculation_context_id="second-demo", order_id="second-order",
                     order_link_id="second-link", risk_value="20")
        other.pop("context_id", None)
        service._upsert_trade_context(other)
        execution_rows[0]["execQty"] = ".005"
        execution_rows.append(dict(execution_rows[0], orderId="second-order", execId="fill-second"))
        ambiguous = dict(bybit_position)
        await service._enrich_bybit_open_position_funding([ambiguous], base_url="https://bybit.test",
            api_key="key-demo", api_secret="secret", account_context="demo")
        assert not ambiguous["context_linked"] and ambiguous["risk_value"] is None
        assert ambiguous["context_link_reason"] == "Conflicting calculator contexts"

        # Actual incremental payload publication accepts late exact enrichment but retains pending provenance.
        owner = service._OpenOrdersService()
        job = service._OpenOrdersJob(owner, [], "metadata-fixture", 400)
        owner.job = job
        gate = asyncio.Event()
        async def core_read():
            await gate.wait()
            return {"items": [bybit_position, bybit_order, oa_position, oa_order]}
        core = job.add("core", {"broker": "Bybit", "account": "demo", "source_type": "orders"}, core_read, ready=False)
        core.update(state="complete", items=[bybit_position, bybit_order, oa_position, oa_order],
                    previous=[bybit_position, bybit_order, oa_position, oa_order], updated=0.0,
                    last_success=0.0, last_success_at="fixture")
        late = job.add("late", {"broker": "Bybit", "account": "demo", "source_type": "settled funding"},
                       core_read, core=False, ready=False)
        late.update(state="failed", items=[enriched_position], warnings=warnings, updated=0.0)
        try:
            job.publish()
            payload = await owner.snapshot()
            pos = next(row for row in payload["items"] if row.get("type") == "Position" and row["broker"] == "Bybit")
            assert pos["context_linked"] and pos["stop_loss_ticks"] == "35" and not pos["source_stale"]
            assert pos["funding_paid"] is None and not payload["empty_confirmed"]
            assert (await owner.snapshot(deliberate=True))["items"] == payload["items"]
            job.launch(core)
            clock[0] = 1
            pending = await owner.snapshot(deliberate=True)
            retained = next(row for row in pending["items"] if row.get("type") == "Position" and row["broker"] == "Bybit")
            assert retained["source_pending"] and not retained["source_stale"]
            assert retained["stop_loss_ticks"] == "35" and retained["risk_value_display"] == "AUD 10"
            assert pending["pending"] and not pending["core_complete"] and not pending["empty_confirmed"]
            # These flags remain ineligible for the existing strict browser confirmation predicate.
            assert retained["source_pending"] or retained["source_stale"]
        finally:
            await job.close()
        assert len(posts) == 4  # Snapshot/enrichment/Refresh never resubmits a broker order.
    asyncio.run(asyncio.wait_for(scenario(), 15))



def test_open_orders_publishes_accepted_calculator_metadata_through_live_source_pipeline(monkeypatch, tmp_path):
    service = master_service
    monkeypatch.setattr(service, "APP_PROFILE", "local")
    monkeypatch.setattr(service, "TRADE_CONTEXTS_PATH", tmp_path / "accepted-contexts.json")
    monkeypatch.setattr(service, "_TRADE_CONTEXTS_CACHE", {})
    monkeypatch.setattr(service, "_schedule_dropbox_upload_state_backup", lambda: None)
    monkeypatch.setattr(service, "_OPEN_ORDERS_CACHE", {"version": 700, "payload": None})
    monkeypatch.setattr(service, "_OPEN_ORDERS_SERVICES", {})
    monkeypatch.setattr(service, "_OPEN_ORDERS_LAST_GOOD_ITEMS", {})
    monkeypatch.setattr(service, "_load_pending_webhooks", lambda: [])
    monkeypatch.setattr(service, "_load_bounce_traders", lambda: [])
    monkeypatch.setattr(service.script_manager, "get", lambda name: type("Script", (), {"is_running": False})())
    monkeypatch.setattr(service, "_record_outbound_traffic", lambda *a, **k: None)
    clock = [0.0]
    monkeypatch.setattr(service, "_open_orders_now", lambda: clock[0])
    phase = [1]
    config = {"base_url": "https://bybit.fixture", "api_key": "fixture", "api_secret": "fixture", "key_source": "fixture"}
    monkeypatch.setattr(service, "_open_orders_configuration", lambda: ([("Bybit", "demo", config)], "fixture"))
    opened = int(service.time.time() * 1000) - 60000
    context = {
        "broker": "bybit", "asset": "crypto", "account": "demo", "category": "linear",
        "instrument": "BTCUSDT", "side": "Buy", "position_idx": 0, "settlement_currency": "USDT",
        "calculation_context_id": "accepted-quote", "order_id": "accepted-order", "order_link_id": "accepted-link",
        "order_type": "market", "stop_loss_ticks": "5000", "target_mode": "rr", "risk_reward": "2.5",
        "risk_mode": "percent", "risk_value": "1.25", "timeframe": "5MIN", "is_test_trade": 0,
        "setup": "Pullback", "pattern": "channel", "ema": "9", "vwap": "No",
        "aths_atls": "All-Time Low", "round_number": "Yes",
        "webhook_mode": "No", "webhook_status": "Not used",
        "planned_entry_price": "81541.6", "planned_stop_price": "81041.6", "planned_target_price": "82835.6",
        "quantity": ".005", "status": "ACTIVE",
    }
    service._upsert_calculator_trade_context(context, invalidate_cache=False)
    service._TRADE_CONTEXTS_CACHE.clear()  # The scheduled readers must load durable data.
    calls = {"executions": 0, "funding": 0}
    expected = {
        "broker": "Bybit", "account": "demo", "asset": "crypto", "category": "linear",
        "instrument": "BTCUSDT", "side": "Buy", "size": 0.005, "entry_price": "81541.6",
        "stop_loss": "81041.6", "take_profit": "82835.6",
        "order_type": "Market", "stop_loss_ticks": "5000", "target_mode": "rr",
        "target_mode_display": "Risk/Reward", "risk_reward": "2.5", "risk_mode": "percent",
        "risk_mode_display": "Percent", "risk_value": "1.25", "risk_value_display": "1.25%", "risk_unit": "%",
        "timeframe": "5MIN", "is_test_trade": "No", "setup": "Pullback", "pattern": "Channel", "ema": "9",
        "vwap": "No", "aths_atls": "All-Time Low", "round_number": "Yes",
        "webhook_mode": "No", "webhook_status": "Not used",
        "planned_entry_price": "81541.6", "planned_stop_price": "81041.6", "planned_target_price": "82835.6",
    }

    async def scenario():
        executions_ready, execution_gate = asyncio.Event(), asyncio.Event()
        funding_ready, funding_gate = asyncio.Event(), asyncio.Event()
        async def auth(**kwargs): return {}
        async def positions(**kwargs):
            if kwargs["category"] != "linear" or service._OPEN_ORDERS_SETTLEMENT_SCOPE.get() != "USDT":
                return [], []
            return [{"symbol": "BTCUSDT", "side": "Buy", "positionIdx": 0, "size": ".005",
                     "createdTime": str(opened if phase[0] == 1 else opened + 30000),
                     "avgPrice": "81541.6", "markPrice": "81550", "stopLoss": "81041.6", "takeProfit": "82835.6", "settleCoin": "USDT"}], []
        async def orders(**kwargs): return [], []
        async def executions(**kwargs):
            calls["executions"] += 1
            executions_ready.set()
            await execution_gate.wait()
            return [{"symbol": "BTCUSDT", "positionIdx": 0, "side": "Buy", "execQty": ".005",
                     "execTime": str(opened), "execId": "actual-fill", "orderId": "accepted-order"}]
        async def funding(**kwargs):
            calls["funding"] += 1
            funding_ready.set()
            await funding_gate.wait()
            raise ValueError("fixture optional funding unavailable")
        monkeypatch.setattr(service, "_bybit_read_only_auth_preflight", auth)
        monkeypatch.setattr(service, "_fetch_bybit_positions_for_category", positions)
        monkeypatch.setattr(service, "_fetch_bybit_orders_for_category", orders)
        monkeypatch.setattr(service, "_confirm_bybit_position_still_open", lambda **k: asyncio.sleep(0, result=True))
        monkeypatch.setattr(service, "_fetch_bybit_executions_chunked", executions)
        monkeypatch.setattr(service, "_fetch_bybit_open_funding_transactions_cached", funding)
        async def prohibited(*args, **kwargs):
            raise AssertionError("No network, notifications, or broker submissions are permitted")
        monkeypatch.setattr(service, "_bybit_signed_post", prohibited)
        monkeypatch.setattr(service.httpx.AsyncClient, "request", prohibited)

        async def snapshot(force=False):
            return json.loads((await service.list_open_orders(force=force)).body)
        def assert_metadata(payload):
            row = next(item for item in payload["items"] if item.get("broker") == "Bybit" and item.get("type") == "Position")
            for field, value in expected.items():
                assert row.get(field) == value, (field, row.get(field), value)
            assert row["take_profit_ticks"] is None  # Not supplied/applicable in the RR snapshot.
            assert all(row.get(field) is None for field in ("funding_paid", "funding_received", "net_funding"))
            return row
        rendered_payloads = []
        try:
            await snapshot()
            owner = service._OPEN_ORDERS_SERVICES[asyncio.get_running_loop()]
            job = owner.job
            await asyncio.wait_for(executions_ready.wait(), 2)
            initial = await snapshot()
            assert len(initial["items"]) == 1
            assert not initial["items"][0]["context_linked"] and calls == {"executions": 1, "funding": 0}
            execution_gate.set()
            await asyncio.wait_for(funding_ready.wait(), 2)
            pending = await snapshot()
            row = assert_metadata(pending)
            assert pending["pending"] and not pending["empty_confirmed"] and not pending["errors"]
            assert job.sources["Bybit/demo/funding"]["state"] == "pending"
            assert job.sources["Bybit/demo/funding"]["task"] is not None
            assert job.metrics["enrichment_progress_publications"] == 1
            assert pending["progress_revision"] > initial["progress_revision"] and pending["version"] == initial["version"]
            rendered_payloads.append(pending)
            # Ordinary GET and Refresh join owned work; sparse persistence/reload cannot erase selections.
            service._upsert_calculator_trade_context(dict(context, setup="", pattern="", ema=None, risk_value=""), invalidate_cache=False)
            service._TRADE_CONTEXTS_CACHE.clear()
            for deliberate in (False, True, False):
                assert_metadata(await snapshot(deliberate))
            assert calls == {"executions": 1, "funding": 1}
            funding_gate.set()
            await _open_orders_eventually(lambda: job.sources["Bybit/demo/funding"]["state"] == "failed")
            failed = await snapshot()
            assert_metadata(failed)
            assert failed["warnings"] and calls == {"executions": 1, "funding": 1}
            rendered_payloads.append(failed)
            # A normal core reread retains metadata and cannot falsely confirm a Submit.
            core = job.sources["Bybit/demo/linear/USDT/positions"]
            gate = asyncio.Event()
            original_reader = core["reader"]
            async def delayed_core():
                await gate.wait()
                return await original_reader()
            core["reader"] = delayed_core
            job.launch(core)
            retained = await snapshot()
            retained_row = assert_metadata(retained)
            assert retained_row["source_pending"] and not retained_row["source_stale"]
            rendered_payloads.append(retained)
            gate.set()
            await _open_orders_eventually(lambda: core["task"] is None)

            # Same symbol/account/index but a later broker lifecycle cannot reuse the old fill.
            phase[0] = 2
            await service._OPEN_ORDERS_SERVICES[asyncio.get_running_loop()].close()
            service._OPEN_ORDERS_SERVICES.clear()
            service._OPEN_ORDERS_CACHE["version"] += 1
            await snapshot()
            replacement = service._OPEN_ORDERS_SERVICES[asyncio.get_running_loop()].job
            await _open_orders_eventually(lambda: replacement.sources.get("Bybit/demo/funding", {}).get("state") == "failed")
            new = await snapshot()
            new_row = next(item for item in new["items"] if item.get("type") == "Position")
            assert str(new_row["opened_at"]) != str(row["opened_at"])
            assert not new_row["context_linked"] and new_row["setup"] is None and new_row["risk_value"] is None
        finally:
            await service._shutdown_open_orders_jobs()
        return rendered_payloads

    payloads = asyncio.run(asyncio.wait_for(scenario(), 15))
    node = shutil.which("node")
    assert node
    # Execute the unchanged production renderer against actual API snapshots from the scheduled pipeline.
    harness = r"""
const fs=require('fs');
class Element{
  constructor(){this.children=[];this.style={};this.textContent='';}
  set textContent(value){this._text=String(value);}
  get textContent(){return this._text;}
  set innerHTML(value){this.children=[];}
  appendChild(child){this.children.push(child);}
  addEventListener(){}
  querySelector(){return null;}
}
const tbody=new Element(),table=new Element();table.querySelector=()=>tbody;
const elements={'open-orders-table':table};
for(const id of ['open-orders-status','open-orders-empty','refresh-btn','open-orders-errors','open-orders-warnings'])elements[id]=new Element();
global.window={__OPEN_ORDERS_TESTING__:true,addEventListener(){}};
global.document={hidden:true,getElementById:id=>elements[id]||null,createElement:()=>new Element(),addEventListener(){}};
global.BroadcastChannel=undefined;global.setInterval=()=>1;global.clearInterval=()=>{};
const payloads=__PAYLOADS__;let current=payloads[0];
global.fetch=async url=>({ok:true,text:async()=>JSON.stringify(String(url).includes('/version')?{version:current.version,progress_revision:current.progress_revision}:current)});
eval(fs.readFileSync(__JS_PATH__,'utf8'));
(async()=>{
  await new Promise(resolve=>setImmediate(resolve));
  const rows=[];
  for(const payload of payloads){
    current=payload;
    if(payload.items[0].source_pending)window.__openOrdersTestHooks.handleStateChange({
      type:'state-changed',action:'submit',eventId:'retained',broker:'bybit',account:'demo',
      category:'linear',orderId:'accepted-order',calculationContextId:'accepted-quote',submittedAt:Date.now()});
    await window.__openOrdersTestHooks.refresh('progress');
    rows.push(tbody.children[0].children.map(cell=>cell.textContent));
  }
  process.stdout.write(JSON.stringify({rows,pendingConfirmations:window.__openOrdersTestHooks.getState().pendingVisibilityChecks}));
})().catch(error=>{console.error(error);process.exit(1);});
""".replace("__PAYLOADS__", json.dumps(payloads)).replace("__JS_PATH__", json.dumps(str(ROOT / "render/static/open_orders.js")))
    result = subprocess.run([node, "-e", harness], capture_output=True, text=True, encoding="utf-8", check=True, timeout=10)
    headers = re.findall(r"<th>(.*?)</th>", service.OPEN_ORDERS_TEMPLATE)
    cells = {
        "Broker / Venue": "Bybit", "Account": "demo", "Asset": "crypto", "Category": "linear",
        "Instrument": "BTCUSDT", "Side": "Buy", "Size": "0.005", "Entry / Order": "81541.6",
        "Stop Loss": "81041.6", "Take Profit": "82835.6",
        "Order Type": "Market", "Stop-loss Ticks": "5000", "Target Mode": "Risk/Reward",
        "Risk / Reward": "2.5", "Risk Mode": "Percent", "Risk Value": "1.25%", "Timeframe": "5MIN",
        "Test": "No", "Setup": "Pullback", "Pattern": "Channel", "EMA": "9", "VWAP": "No",
        "ATH / ATL": "All-Time Low", "Round Number": "Yes", "Webhook Mode": "No", "Webhook Status": "Not used",
        "Planned Entry": "81541.6", "Planned Stop": "81041.6", "Planned Target": "82835.6",
    }
    rendered_state = json.loads(result.stdout)
    assert rendered_state["pendingConfirmations"] == 1
    for rendered in rendered_state["rows"]:
        row = dict(zip(headers, rendered))
        for column, value in cells.items():
            assert row[column] == value, (column, row[column], value)
        assert row["Take-profit Ticks"] == "\u2014"
        assert row["Funding paid"] == row["Funding received"] == row["Net funding"] == "\u2014"


def test_open_orders_links_realistic_demo_position_to_accepted_calculator_context(monkeypatch, tmp_path):
    service = master_service
    monkeypatch.setattr(service, "APP_PROFILE", "local")
    monkeypatch.setattr(service, "TRADE_CONTEXTS_PATH", tmp_path / "accepted-contexts.json")
    monkeypatch.setattr(service, "_TRADE_CONTEXTS_CACHE", {})
    monkeypatch.setattr(service, "_schedule_dropbox_upload_state_backup", lambda: None)
    monkeypatch.setattr(service, "_OPEN_ORDERS_CACHE", {"version": 700, "payload": None})
    monkeypatch.setattr(service, "_OPEN_ORDERS_SERVICES", {})
    monkeypatch.setattr(service, "_OPEN_ORDERS_LAST_GOOD_ITEMS", {})
    monkeypatch.setattr(service, "_load_pending_webhooks", lambda: [])
    monkeypatch.setattr(service, "_load_bounce_traders", lambda: [])
    monkeypatch.setattr(service.script_manager, "get", lambda name: type("Script", (), {"is_running": False})())
    monkeypatch.setattr(service, "_record_outbound_traffic", lambda *a, **k: None)
    clock = [0.0]
    monkeypatch.setattr(service, "_open_orders_now", lambda: clock[0])
    phase = [1]
    mark = ["81550"]
    config = {"base_url": "https://bybit.fixture", "api_key": "fixture", "api_secret": "fixture", "key_source": "fixture"}
    monkeypatch.setattr(service, "_open_orders_configuration", lambda: ([("Bybit", "demo", config)], "fixture"))
    opened = int(service.time.time() * 1000) - 60000
    context = {
        "broker": "bybit", "asset": "crypto", "account": "demo", "category": "linear",
        "instrument": "BTCUSDT", "side": "Buy", "position_idx": 0, "settlement_currency": "USDT",
        "calculation_context_id": "accepted-quote", "order_id": "accepted-order", "order_link_id": "accepted-link",
        "order_type": "market", "stop_loss_ticks": "5000", "target_mode": "rr", "risk_reward": "2",
        "risk_mode": "percent", "risk_value": "1", "timeframe": "5MIN", "is_test_trade": True,
        "setup": "Pullback", "pattern": "range", "ema": "9", "vwap": "Yes",
        "aths_atls": "All-Time High", "round_number": "Yes",
        "webhook_mode": "No", "webhook_status": "Not used",
        "planned_entry_price": "81541.6", "planned_stop_price": "81041.6", "planned_target_price": "82835.6",
        "quantity": ".005", "status": "ACTIVE",
    }
    service._upsert_calculator_trade_context(context, invalidate_cache=False)
    service._TRADE_CONTEXTS_CACHE.clear()  # The scheduled readers must load durable data.
    calls = {"executions": 0, "funding": 0}
    ranges, clients = [], []
    monkeypatch.setattr(service, "_BYBIT_TIME_OFFSET_CACHE", {})
    monkeypatch.setattr(service, "_BYBIT_OPEN_FUNDING_CACHE", {})
    expected = {
        "broker": "Bybit", "account": "demo", "asset": "crypto", "category": "linear",
        "instrument": "BTCUSDT", "side": "Buy", "size": 0.005, "entry_price": "81541.6",
        "stop_loss": "81041.6", "take_profit": "82835.6",
        "order_type": "Market", "stop_loss_ticks": "5000", "target_mode": "rr",
        "target_mode_display": "Risk/Reward", "risk_reward": "2", "risk_mode": "percent",
        "risk_mode_display": "Percent", "risk_value": "1", "risk_value_display": "1%", "risk_unit": "%",
        "timeframe": "5MIN", "is_test_trade": "Yes", "setup": "Pullback", "pattern": "Range", "ema": "9",
        "vwap": "Yes", "aths_atls": "All-Time High", "round_number": "Yes",
        "webhook_mode": "No", "webhook_status": "Not used",
        "planned_entry_price": "81541.6", "planned_stop_price": "81041.6", "planned_target_price": "82835.6",
    }

    async def scenario():
        executions_ready, execution_gate = asyncio.Event(), asyncio.Event()
        funding_ready, funding_gate = asyncio.Event(), asyncio.Event()
        async def auth(**kwargs): return {}
        real_client = service.httpx.AsyncClient
        async def transport(request):
            assert request.method == "GET", "Broker mutations are prohibited"
            path, params = request.url.path, request.url.params
            rows, cursor = [], ""
            if path == "/v5/market/time":
                return service.httpx.Response(200, json={"retCode": 0, "result": {"timeSecond": str(service.time.time())}})
            elif path == "/v5/position/list":
                if params.get("category") == "linear" and (params.get("symbol") or params.get("settleCoin") == "USDT"):
                    rows = [{"symbol": "BTCUSDT", "side": "Buy", "positionIdx": 0, "size": ".005",
                             "createdTime": "1763377208045", "openTime": 0,
                             "seq": "700" if phase[0] == 1 else "900", "updatedTime": str(opened),
                             "avgPrice": "81541.6", "markPrice": mark[0], "stopLoss": "81041.6",
                             "takeProfit": "82835.6", "settleCoin": "USDT"}]
            elif path == "/v5/execution/list":
                calls["executions"] += 1
                ranges.append(dict(params))
                assert params["symbol"] == "BTCUSDT"
                assert int(params["endTime"]) - int(params["startTime"]) <= service._BYBIT_MAX_WINDOW_MS
                executions_ready.set()
                await execution_gate.wait()
                # Bybit execution rows need not contain positionIdx. createdTime is
                # first-ever symbol creation; old unmatched history is not this cycle.
                if not params.get("cursor"):
                    rows = [{"symbol": "BTCUSDT", "execType": "Funding", "side": "Sell",
                             "execQty": ".005", "execTime": str(opened + 1000), "execId": "funding-not-fill"}]
                    cursor = "page-2"
                else:
                    assert params["cursor"] == "page-2"
                    rows = [
                        {"symbol": "BTCUSDT", "execType": "Trade", "side": "Buy", "execQty": ".005",
                         "closedSize": "0", "seq": "700", "execTime": str(opened),
                         "execId": "actual-fill", "orderId": "accepted-order", "orderLinkId": "accepted-link"},
                        {"symbol": "BTCUSDT", "execType": "Trade", "side": "Sell", "execQty": ".023",
                         "closedSize": ".023", "seq": "100", "execTime": str(opened - 100000),
                         "execId": "prior-cycle-close", "orderId": "unrelated-prior-order"},
                    ]
            elif path == "/v5/account/transaction-log":
                calls["funding"] += 1
                funding_ready.set()
                await funding_gate.wait()
                # A definitive read failure stays unknown, without transport retries.
                return service.httpx.Response(200, json={"retCode": 10005, "retMsg": "fixture funding unavailable"})
            else:
                assert path == "/v5/order/realtime", path
            return service.httpx.Response(200, json={"retCode": 0, "result": {"list": rows, "nextPageCursor": cursor}})
        def client_factory(**kwargs):
            client = real_client(transport=service.httpx.MockTransport(transport), trust_env=False, **kwargs)
            clients.append(client)
            return client
        monkeypatch.setattr(service, "_bybit_read_only_auth_preflight", auth)
        monkeypatch.setattr(service.httpx, "AsyncClient", client_factory)
        async def prohibited(*args, **kwargs):
            raise AssertionError("No network, notifications, or broker submissions are permitted")
        monkeypatch.setattr(service, "_bybit_signed_post", prohibited)

        async def snapshot(force=False):
            return json.loads((await service.list_open_orders(force=force)).body)
        def assert_metadata(payload):
            row = next(item for item in payload["items"] if item.get("broker") == "Bybit" and item.get("type") == "Position")
            for field, value in expected.items():
                assert row.get(field) == value, (field, row.get(field), value)
            assert row["take_profit_ticks"] is None  # Not supplied/applicable in the RR snapshot.
            assert all(row.get(field) is None for field in ("funding_paid", "funding_received", "net_funding"))
            return row
        rendered_payloads = []
        try:
            await snapshot()
            owner = service._OPEN_ORDERS_SERVICES[asyncio.get_running_loop()]
            job = owner.job
            await asyncio.wait_for(executions_ready.wait(), 2)
            initial = await snapshot()
            assert len(initial["items"]) == 1
            assert not initial["items"][0]["context_linked"] and calls == {"executions": 1, "funding": 0}
            execution_gate.set()
            await asyncio.wait_for(funding_ready.wait(), 2)
            pending = await snapshot()
            row = assert_metadata(pending)
            assert row["raw_refs"]["order_ids"] == ["accepted-order"]
            assert row["raw_refs"]["order_ids_complete"] and row["context_linked"]
            assert row["execution_seq"] == "700"
            assert pending["pending"] and not pending["empty_confirmed"] and not pending["errors"]
            assert job.sources["Bybit/demo/funding"]["state"] == "pending"
            assert job.sources["Bybit/demo/funding"]["task"] is not None
            assert job.metrics["enrichment_progress_publications"] == 1
            assert pending["progress_revision"] > initial["progress_revision"] and pending["version"] == initial["version"]
            rendered_payloads.append(pending)
            # Ordinary GET and Refresh join owned work; sparse persistence/reload cannot erase selections.
            service._upsert_calculator_trade_context(dict(context, setup="", pattern="", ema=None, risk_value=""), invalidate_cache=False)
            service._TRADE_CONTEXTS_CACHE.clear()
            for deliberate in (False, True, False):
                assert_metadata(await snapshot(deliberate))
            assert calls == {"executions": 2, "funding": 1}
            # Normal price changes do not replace the source or repeat the scan.
            core = job.sources["Bybit/demo/linear/USDT/positions"]
            enrichment = job.sources["Bybit/demo/funding"]
            mark[0] = "81600"
            gate = asyncio.Event()
            original_reader = core["reader"]
            async def delayed_core():
                await gate.wait()
                return await original_reader()
            core["reader"] = delayed_core
            job.launch(core)
            retained = await snapshot()
            retained_row = assert_metadata(retained)
            assert retained_row["source_pending"] and not retained_row["source_stale"]
            rendered_payloads.append(retained)
            gate.set()
            await _open_orders_eventually(lambda: core["task"] is None)
            fresh = await snapshot()
            assert_metadata(fresh)
            assert fresh["items"][0]["current_price"] == "81600"
            assert job.sources["Bybit/demo/funding"] is enrichment
            assert enrichment["state"] == "pending" and enrichment["task"] is not None
            assert calls == {"executions": 2, "funding": 1}

            funding_gate.set()
            await _open_orders_eventually(lambda: job.sources["Bybit/demo/funding"]["state"] == "failed")
            failed = await snapshot()
            assert_metadata(failed)
            assert failed["warnings"] and calls == {"executions": 2, "funding": 1}
            rendered_payloads.append(failed)

            # Scheduled optional retry reuses proven executions within this source.
            job.launch(enrichment)
            await _open_orders_eventually(lambda: enrichment["task"] is None)
            assert_metadata(await snapshot())
            assert calls == {"executions": 2, "funding": 2}
            assert [item.get("cursor") for item in ranges] == [None, "page-2"]
            assert all(int(item["startTime"]) > 1763377208045 for item in ranges)

            # Same symbol/size/index with a new sequence must not inherit the old
            # cycle, even though Bybit createdTime never changes.
            phase[0] = 2
            await service._OPEN_ORDERS_SERVICES[asyncio.get_running_loop()].close()
            service._OPEN_ORDERS_SERVICES.clear()
            service._OPEN_ORDERS_CACHE["version"] += 1
            service._TRADE_CONTEXTS_CACHE.clear()
            await snapshot()
            replacement = service._OPEN_ORDERS_SERVICES[asyncio.get_running_loop()].job
            await _open_orders_eventually(lambda: replacement.sources.get("Bybit/demo/funding", {}).get("state") == "failed")
            new = await snapshot()
            new_row = next(item for item in new["items"] if item.get("type") == "Position")
            assert new_row["opened_at"] == row["opened_at"]
            assert not new_row["context_linked"] and new_row["setup"] is None and new_row["risk_value"] is None
            assert not new_row["raw_refs"]["order_ids_complete"]
            assert new_row["raw_refs"]["execution_provenance_reason"] == "Position/execution sequence not reconciled"
            assert calls == {"executions": 4, "funding": 2}
            # Durable reload of the original sequence resolves the same exact context.
            phase[0] = 1
            await service._OPEN_ORDERS_SERVICES[asyncio.get_running_loop()].close()
            service._OPEN_ORDERS_SERVICES.clear()
            service._OPEN_ORDERS_CACHE["version"] += 1
            service._TRADE_CONTEXTS_CACHE.clear()
            await snapshot()
            reloaded = service._OPEN_ORDERS_SERVICES[asyncio.get_running_loop()].job
            await _open_orders_eventually(lambda: reloaded.sources.get("Bybit/demo/funding", {}).get("state") == "failed")
            assert_metadata(await snapshot())
            assert calls == {"executions": 6, "funding": 3}
        finally:
            await service._shutdown_open_orders_jobs()
        assert clients and all(client.is_closed for client in clients)
        return rendered_payloads

    payloads = asyncio.run(asyncio.wait_for(scenario(), 15))
    node = shutil.which("node")
    assert node
    # Execute the unchanged production renderer against actual API snapshots from the scheduled pipeline.
    harness = r"""
const fs=require('fs');
class Element{
  constructor(){this.children=[];this.style={};this.textContent='';}
  set textContent(value){this._text=String(value);}
  get textContent(){return this._text;}
  set innerHTML(value){this.children=[];}
  appendChild(child){this.children.push(child);}
  addEventListener(){}
  querySelector(){return null;}
}
const tbody=new Element(),table=new Element();table.querySelector=()=>tbody;
const elements={'open-orders-table':table};
for(const id of ['open-orders-status','open-orders-empty','refresh-btn','open-orders-errors','open-orders-warnings'])elements[id]=new Element();
global.window={__OPEN_ORDERS_TESTING__:true,addEventListener(){}};
global.document={hidden:true,getElementById:id=>elements[id]||null,createElement:()=>new Element(),addEventListener(){}};
global.BroadcastChannel=undefined;global.setInterval=()=>1;global.clearInterval=()=>{};
const payloads=__PAYLOADS__;let current=payloads[0];
global.fetch=async url=>({ok:true,text:async()=>JSON.stringify(String(url).includes('/version')?{version:current.version,progress_revision:current.progress_revision}:current)});
eval(fs.readFileSync(__JS_PATH__,'utf8'));
(async()=>{
  await new Promise(resolve=>setImmediate(resolve));
  const rows=[],confirmations=[];
  for(const payload of payloads){
    current=payload;
    if(payload.items[0].source_pending)window.__openOrdersTestHooks.handleStateChange({
      type:'state-changed',action:'submit',eventId:'retained',broker:'bybit',account:'demo',
      category:'linear',orderId:'accepted-order',calculationContextId:'accepted-quote',submittedAt:Date.now()});
    await window.__openOrdersTestHooks.refresh('progress');
    rows.push(tbody.children[0].children.map(cell=>cell.textContent));
    confirmations.push(window.__openOrdersTestHooks.getState().pendingVisibilityChecks);
  }
  process.stdout.write(JSON.stringify({rows,confirmations}));
})().catch(error=>{console.error(error);process.exit(1);});
""".replace("__PAYLOADS__", json.dumps(payloads)).replace("__JS_PATH__", json.dumps(str(ROOT / "render/static/open_orders.js")))
    result = subprocess.run([node, "-e", harness], capture_output=True, text=True, encoding="utf-8", check=True, timeout=10)
    headers = re.findall(r"<th>(.*?)</th>", service.OPEN_ORDERS_TEMPLATE)
    cells = {
        "Broker / Venue": "Bybit", "Account": "demo", "Asset": "crypto", "Category": "linear",
        "Instrument": "BTCUSDT", "Side": "Buy", "Size": "0.005", "Entry / Order": "81541.6",
        "Stop Loss": "81041.6", "Take Profit": "82835.6",
        "Order Type": "Market", "Stop-loss Ticks": "5000", "Target Mode": "Risk/Reward",
        "Risk / Reward": "2", "Risk Mode": "Percent", "Risk Value": "1%", "Timeframe": "5MIN",
        "Test": "Yes", "Setup": "Pullback", "Pattern": "Range", "EMA": "9", "VWAP": "Yes",
        "ATH / ATL": "All-Time High", "Round Number": "Yes", "Webhook Mode": "No", "Webhook Status": "Not used",
        "Planned Entry": "81541.6", "Planned Stop": "81041.6", "Planned Target": "82835.6",
    }
    rendered_state = json.loads(result.stdout)
    assert rendered_state["confirmations"][1] == 1  # Retained/pending evidence cannot confirm Submit.
    for rendered in rendered_state["rows"]:
        row = dict(zip(headers, rendered))
        for column, value in cells.items():
            assert row[column] == value, (column, row[column], value)
        assert row["Take-profit Ticks"] == "\u2014"
        assert row["Funding paid"] == row["Funding received"] == row["Net funding"] == "\u2014"


def test_open_orders_links_accepted_fill_with_nonzero_position_open_time(monkeypatch, tmp_path):
    import ast
    service = master_service
    real_time = service.time
    class ObservedTime:
        def time(self): return 1792217032.279
        def __getattr__(self, name): return getattr(real_time, name)
    monkeypatch.setattr(service, "time", ObservedTime())
    # Execute only the two named functions from the reviewed failing delivery,
    # in this same test process, against the same observed transport response.
    baseline = subprocess.run(["git", "show", "8c80fee54bf50d58157e19046cada784b593bdcd:render/master_service.py"],
                              capture_output=True, text=True, encoding="utf-8", check=True, timeout=10).stdout
    names = {"_bybit_position_execution_proof", "_fetch_bybit_current_position_executions"}
    definitions = [node for node in ast.parse(baseline).body
                   if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in names]
    assert len(definitions) == 2
    old = dict(vars(service))
    exec(compile(ast.Module(body=definitions, type_ignores=[]), "<reviewed-openTime-boundary>", "exec"), old)
    observed_fill = {
        "orderId": "b2a6134e-3c6e-4255-83c2-0a755c20a0ff", "orderLinkId": "938d9ec7a01e4850a619b04538c972a1",
        "execId": "9b689f43-a493-4253-9935-7e0434b603e2", "symbol": "BTCUSDT", "side": "Buy",
        "execQty": "0.005", "orderQty": "0.005", "leavesQty": "0", "execPrice": "81541.6",
        "execType": "Trade", "execTime": "1792212224049", "seq": 140712176282093, "closedSize": "0",
    }
    observed_position = {
        "broker": "Bybit", "account": "demo", "category": "linear", "instrument": "BTCUSDT",
        "side": "Buy", "position_idx": 0, "size": .005, "settlement_currency": "USDT",
        "opened_at": "1763377208045", "position_open_time": 1792212224051,
        "execution_seq": 140712176282093,
    }
    assert old["_bybit_position_execution_proof"](observed_position, [observed_fill]) == (
        None, [], False, "No scoped trade executions")

    monkeypatch.setattr(service, "APP_PROFILE", "local")
    monkeypatch.setattr(service, "TRADE_CONTEXTS_PATH", tmp_path / "accepted-contexts.json")
    monkeypatch.setattr(service, "_TRADE_CONTEXTS_CACHE", {})
    monkeypatch.setattr(service, "_schedule_dropbox_upload_state_backup", lambda: None)
    monkeypatch.setattr(service, "_OPEN_ORDERS_CACHE", {"version": 700, "payload": None})
    monkeypatch.setattr(service, "_OPEN_ORDERS_SERVICES", {})
    monkeypatch.setattr(service, "_OPEN_ORDERS_LAST_GOOD_ITEMS", {})
    monkeypatch.setattr(service, "_load_pending_webhooks", lambda: [])
    monkeypatch.setattr(service, "_load_bounce_traders", lambda: [])
    monkeypatch.setattr(service.script_manager, "get", lambda name: type("Script", (), {"is_running": False})())
    monkeypatch.setattr(service, "_record_outbound_traffic", lambda *a, **k: None)
    clock = [0.0]
    monkeypatch.setattr(service, "_open_orders_now", lambda: clock[0])
    phase = [1]
    mark = ["81550"]
    config = {"base_url": "https://bybit.fixture", "api_key": "fixture", "api_secret": "fixture", "key_source": "fixture"}
    monkeypatch.setattr(service, "_open_orders_configuration", lambda: ([("Bybit", "demo", config)], "fixture"))
    opened = 1792212224049
    context = {
        "broker": "bybit", "asset": "crypto", "account": "demo", "category": "linear",
        "instrument": "BTCUSDT", "side": "Buy", "position_idx": 0, "settlement_currency": "USDT",
        "calculation_context_id": "calcctx_bybit_demo_133be437ac934f5d9f6c25adcfaec5f8", "order_id": "b2a6134e-3c6e-4255-83c2-0a755c20a0ff", "order_link_id": "938d9ec7a01e4850a619b04538c972a1",
        "order_type": "market", "stop_loss_ticks": "5000", "target_mode": "rr", "risk_reward": "2",
        "risk_mode": "percent", "risk_value": "1", "timeframe": "5MIN", "is_test_trade": True,
        "setup": "Pullback", "pattern": "range", "ema": "9", "vwap": "Yes",
        "aths_atls": "All-Time High", "round_number": "Yes",
        "webhook_mode": "No", "webhook_status": "Not used",
        "planned_entry_price": "81541.6", "planned_stop_price": "81041.6", "planned_target_price": "82835.6",
        "quantity": ".005", "status": "ACTIVE",
    }
    service._upsert_calculator_trade_context(context, invalidate_cache=False)
    service._TRADE_CONTEXTS_CACHE.clear()  # The scheduled readers must load durable data.
    calls = {"executions": 0, "funding": 0}
    ranges, clients = [], []
    monkeypatch.setattr(service, "_BYBIT_TIME_OFFSET_CACHE", {})
    monkeypatch.setattr(service, "_BYBIT_OPEN_FUNDING_CACHE", {})
    expected = {
        "broker": "Bybit", "account": "demo", "asset": "crypto", "category": "linear",
        "instrument": "BTCUSDT", "side": "Buy", "size": 0.005, "entry_price": "81541.6",
        "stop_loss": "81041.6", "take_profit": "82835.6",
        "order_type": "Market", "stop_loss_ticks": "5000", "target_mode": "rr",
        "target_mode_display": "Risk/Reward", "risk_reward": "2", "risk_mode": "percent",
        "risk_mode_display": "Percent", "risk_value": "1", "risk_value_display": "1%", "risk_unit": "%",
        "timeframe": "5MIN", "is_test_trade": "Yes", "setup": "Pullback", "pattern": "Range", "ema": "9",
        "vwap": "Yes", "aths_atls": "All-Time High", "round_number": "Yes",
        "webhook_mode": "No", "webhook_status": "Not used",
        "planned_entry_price": "81541.6", "planned_stop_price": "81041.6", "planned_target_price": "82835.6",
    }

    async def scenario():
        executions_ready, execution_gate = asyncio.Event(), asyncio.Event()
        funding_ready, funding_gate = asyncio.Event(), asyncio.Event()
        legacy = [True]
        async def auth(**kwargs): return {}
        real_client = service.httpx.AsyncClient
        async def transport(request):
            assert request.method == "GET", "Broker mutations are prohibited"
            path, params = request.url.path, request.url.params
            rows, cursor = [], ""
            if path == "/v5/market/time":
                return service.httpx.Response(200, json={"retCode": 0, "result": {"timeSecond": str(service.time.time())}})
            elif path == "/v5/position/list":
                if params.get("category") == "linear" and (params.get("symbol") or params.get("settleCoin") == "USDT"):
                    rows = [{"symbol": "BTCUSDT", "side": "Buy", "positionIdx": 0, "size": ".005",
                             "createdTime": "1763377208045", "openTime": 1792212224051,
                             "seq": 140712176282093 if phase[0] == 1 else 140712176282094, "updatedTime": str(opened),
                             "avgPrice": "81541.6", "markPrice": mark[0], "stopLoss": "81041.6",
                             "takeProfit": "82835.6", "settleCoin": "USDT"}]
            elif path == "/v5/execution/list":
                calls["executions"] += 1
                ranges.append(dict(params))
                assert params["symbol"] == "BTCUSDT"
                assert int(params["endTime"]) - int(params["startTime"]) <= service._BYBIT_MAX_WINDOW_MS
                if not legacy[0]:
                    executions_ready.set()
                    await execution_gate.wait()
                if int(params["startTime"]) <= int(observed_fill["execTime"]) <= int(params["endTime"]):
                    if not params.get("cursor"):
                        rows = [dict(observed_fill)]
                        cursor = "8353478%3A1%2C8353478%3A1"
                    else:
                        assert params["cursor"] == "8353478:1,8353478:1"
                else:
                    assert legacy[0] and int(params["startTime"]) == 1792212224051
                    # The exact live zero-row result: the fill is two ms earlier.
            elif path == "/v5/account/transaction-log":
                calls["funding"] += 1
                funding_ready.set()
                await funding_gate.wait()
                # A definitive read failure stays unknown, without transport retries.
                return service.httpx.Response(200, json={"retCode": 10005, "retMsg": "fixture funding unavailable"})
            else:
                assert path == "/v5/order/realtime", path
            return service.httpx.Response(200, json={"retCode": 0, "result": {"list": rows, "nextPageCursor": cursor}})
        def client_factory(**kwargs):
            client = real_client(transport=service.httpx.MockTransport(transport), trust_env=False, **kwargs)
            clients.append(client)
            return client
        monkeypatch.setattr(service, "_bybit_read_only_auth_preflight", auth)
        monkeypatch.setattr(service.httpx, "AsyncClient", client_factory)
        async def prohibited(*args, **kwargs):
            raise AssertionError("No network, notifications, or broker submissions are permitted")
        monkeypatch.setattr(service, "_bybit_signed_post", prohibited)

        async def snapshot(force=False):
            return json.loads((await service.list_open_orders(force=force)).body)
        def assert_metadata(payload):
            row = next(item for item in payload["items"] if item.get("broker") == "Bybit" and item.get("type") == "Position")
            for field, value in expected.items():
                assert row.get(field) == value, (field, row.get(field), value)
            assert row["take_profit_ticks"] is None  # Not supplied/applicable in the RR snapshot.
            assert all(row.get(field) is None for field in ("funding_paid", "funding_received", "net_funding"))
            return row
        rendered_payloads = []
        try:
            original_rows = await old["_fetch_bybit_current_position_executions"](
                observed_position, base_url=config["base_url"], api_key=config["api_key"],
                api_secret=config["api_secret"], end_time=1792217032279)
            assert original_rows == []
            assert calls == {"executions": 1, "funding": 0}
            assert ranges[0]["startTime"] == "1792212224051"
            legacy[0] = False
            calls.update(executions=0, funding=0)
            ranges.clear()
            await snapshot()
            owner = service._OPEN_ORDERS_SERVICES[asyncio.get_running_loop()]
            job = owner.job
            await asyncio.wait_for(executions_ready.wait(), 2)
            initial = await snapshot()
            assert len(initial["items"]) == 1
            assert not initial["items"][0]["context_linked"] and calls == {"executions": 1, "funding": 0}
            execution_gate.set()
            await asyncio.wait_for(funding_ready.wait(), 2)
            pending = await snapshot()
            row = assert_metadata(pending)
            assert row["raw_refs"]["order_ids"] == ["b2a6134e-3c6e-4255-83c2-0a755c20a0ff"]
            assert row["raw_refs"]["order_ids_complete"] and row["context_linked"]
            assert row["execution_seq"] == 140712176282093
            assert row["position_open_time"] == 1792212224051
            assert pending["pending"] and not pending["empty_confirmed"] and not pending["errors"]
            assert not any("lifecycle start could not" in warning.get("message", "") for warning in pending["warnings"])
            assert job.sources["Bybit/demo/funding"]["state"] == "pending"
            assert job.sources["Bybit/demo/funding"]["task"] is not None
            assert job.metrics["enrichment_progress_publications"] == 1
            assert pending["progress_revision"] > initial["progress_revision"] and pending["version"] == initial["version"]
            rendered_payloads.append(pending)
            # Ordinary GET and Refresh join owned work; sparse persistence/reload cannot erase selections.
            service._upsert_calculator_trade_context(dict(context, setup="", pattern="", ema=None, risk_value=""), invalidate_cache=False)
            service._TRADE_CONTEXTS_CACHE.clear()
            for deliberate in (False, True, False):
                assert_metadata(await snapshot(deliberate))
            assert calls == {"executions": 2, "funding": 1}
            # Normal price changes do not replace the source or repeat the scan.
            core = job.sources["Bybit/demo/linear/USDT/positions"]
            enrichment = job.sources["Bybit/demo/funding"]
            mark[0] = "81600"
            gate = asyncio.Event()
            original_reader = core["reader"]
            async def delayed_core():
                await gate.wait()
                return await original_reader()
            core["reader"] = delayed_core
            job.launch(core)
            retained = await snapshot()
            retained_row = assert_metadata(retained)
            assert retained_row["source_pending"] and not retained_row["source_stale"]
            rendered_payloads.append(retained)
            gate.set()
            await _open_orders_eventually(lambda: core["task"] is None)
            fresh = await snapshot()
            assert_metadata(fresh)
            assert fresh["items"][0]["current_price"] == "81600"
            assert job.sources["Bybit/demo/funding"] is enrichment
            assert enrichment["state"] == "pending" and enrichment["task"] is not None
            assert calls == {"executions": 2, "funding": 1}

            funding_gate.set()
            await _open_orders_eventually(lambda: job.sources["Bybit/demo/funding"]["state"] == "failed")
            failed = await snapshot()
            assert_metadata(failed)
            assert failed["warnings"] and calls == {"executions": 2, "funding": 1}
            assert not any("lifecycle start could not" in warning.get("message", "") for warning in failed["warnings"])
            rendered_payloads.append(failed)

            # Scheduled optional retry reuses proven executions within this source.
            job.launch(enrichment)
            await _open_orders_eventually(lambda: enrichment["task"] is None)
            assert_metadata(await snapshot())
            assert calls == {"executions": 2, "funding": 2}
            assert [item.get("cursor") for item in ranges] == [None, "8353478:1,8353478:1"]
            assert all(1763377208045 < int(item["startTime"]) <= 1792212224049 < 1792212224051
                       for item in ranges)
            assert service._bybit_position_lifecycle_start_ms(observed_position, [observed_fill]) == 1792212224049

            # Same symbol/size/index with a new sequence must not inherit the old
            # cycle, even though Bybit createdTime never changes.
            phase[0] = 2
            await service._OPEN_ORDERS_SERVICES[asyncio.get_running_loop()].close()
            service._OPEN_ORDERS_SERVICES.clear()
            service._OPEN_ORDERS_CACHE["version"] += 1
            service._TRADE_CONTEXTS_CACHE.clear()
            await snapshot()
            replacement = service._OPEN_ORDERS_SERVICES[asyncio.get_running_loop()].job
            await _open_orders_eventually(lambda: replacement.sources.get("Bybit/demo/funding", {}).get("state") == "failed")
            new = await snapshot()
            new_row = next(item for item in new["items"] if item.get("type") == "Position")
            assert new_row["opened_at"] == row["opened_at"]
            assert not new_row["context_linked"] and new_row["setup"] is None and new_row["risk_value"] is None
            assert not new_row["raw_refs"]["order_ids_complete"]
            assert new_row["raw_refs"]["execution_provenance_reason"] == "Position/execution sequence not reconciled"
            assert calls == {"executions": 4, "funding": 2}
            # Durable reload of the original sequence resolves the same exact context.
            phase[0] = 1
            await service._OPEN_ORDERS_SERVICES[asyncio.get_running_loop()].close()
            service._OPEN_ORDERS_SERVICES.clear()
            service._OPEN_ORDERS_CACHE["version"] += 1
            service._TRADE_CONTEXTS_CACHE.clear()
            await snapshot()
            reloaded = service._OPEN_ORDERS_SERVICES[asyncio.get_running_loop()].job
            await _open_orders_eventually(lambda: reloaded.sources.get("Bybit/demo/funding", {}).get("state") == "failed")
            assert_metadata(await snapshot())
            assert calls == {"executions": 6, "funding": 3}
        finally:
            await service._shutdown_open_orders_jobs()
        assert clients and all(client.is_closed for client in clients)
        return rendered_payloads

    payloads = asyncio.run(asyncio.wait_for(scenario(), 15))
    node = shutil.which("node")
    assert node
    # Execute the unchanged production renderer against actual API snapshots from the scheduled pipeline.
    harness = r"""
const fs=require('fs');
class Element{
  constructor(){this.children=[];this.style={};this.textContent='';}
  set textContent(value){this._text=String(value);}
  get textContent(){return this._text;}
  set innerHTML(value){this.children=[];}
  appendChild(child){this.children.push(child);}
  addEventListener(){}
  querySelector(){return null;}
}
const tbody=new Element(),table=new Element();table.querySelector=()=>tbody;
const elements={'open-orders-table':table};
for(const id of ['open-orders-status','open-orders-empty','refresh-btn','open-orders-errors','open-orders-warnings'])elements[id]=new Element();
global.window={__OPEN_ORDERS_TESTING__:true,addEventListener(){}};
global.document={hidden:true,getElementById:id=>elements[id]||null,createElement:()=>new Element(),addEventListener(){}};
global.BroadcastChannel=undefined;global.setInterval=()=>1;global.clearInterval=()=>{};
const payloads=__PAYLOADS__;let current=payloads[0];
global.fetch=async url=>({ok:true,text:async()=>JSON.stringify(String(url).includes('/version')?{version:current.version,progress_revision:current.progress_revision}:current)});
eval(fs.readFileSync(__JS_PATH__,'utf8'));
(async()=>{
  await new Promise(resolve=>setImmediate(resolve));
  const rows=[],confirmations=[];
  for(const payload of payloads){
    current=payload;
    if(payload.items[0].source_pending)window.__openOrdersTestHooks.handleStateChange({
      type:'state-changed',action:'submit',eventId:'retained',broker:'bybit',account:'demo',
      category:'linear',orderId:'b2a6134e-3c6e-4255-83c2-0a755c20a0ff',calculationContextId:'calcctx_bybit_demo_133be437ac934f5d9f6c25adcfaec5f8',submittedAt:Date.now()});
    await window.__openOrdersTestHooks.refresh('progress');
    rows.push(tbody.children[0].children.map(cell=>cell.textContent));
    confirmations.push(window.__openOrdersTestHooks.getState().pendingVisibilityChecks);
  }
  process.stdout.write(JSON.stringify({rows,confirmations}));
})().catch(error=>{console.error(error);process.exit(1);});
""".replace("__PAYLOADS__", json.dumps(payloads)).replace("__JS_PATH__", json.dumps(str(ROOT / "render/static/open_orders.js")))
    result = subprocess.run([node, "-e", harness], capture_output=True, text=True, encoding="utf-8", check=True, timeout=10)
    headers = re.findall(r"<th>(.*?)</th>", service.OPEN_ORDERS_TEMPLATE)
    cells = {
        "Broker / Venue": "Bybit", "Account": "demo", "Asset": "crypto", "Category": "linear",
        "Instrument": "BTCUSDT", "Side": "Buy", "Size": "0.005", "Entry / Order": "81541.6",
        "Stop Loss": "81041.6", "Take Profit": "82835.6",
        "Order Type": "Market", "Stop-loss Ticks": "5000", "Target Mode": "Risk/Reward",
        "Risk / Reward": "2", "Risk Mode": "Percent", "Risk Value": "1%", "Timeframe": "5MIN",
        "Test": "Yes", "Setup": "Pullback", "Pattern": "Range", "EMA": "9", "VWAP": "Yes",
        "ATH / ATL": "All-Time High", "Round Number": "Yes", "Webhook Mode": "No", "Webhook Status": "Not used",
        "Planned Entry": "81541.6", "Planned Stop": "81041.6", "Planned Target": "82835.6",
    }
    rendered_state = json.loads(result.stdout)
    assert rendered_state["confirmations"][1] == 1  # Retained/pending evidence cannot confirm Submit.
    for rendered in rendered_state["rows"]:
        row = dict(zip(headers, rendered))
        for column, value in cells.items():
            assert row[column] == value, (column, row[column], value)
        assert row["Take-profit Ticks"] == "\u2014"
        assert row["Funding paid"] == row["Funding received"] == row["Net funding"] == "\u2014"


def test_open_orders_funding_sequence_preserves_current_trade_metadata(monkeypatch, tmp_path):
    import ast
    service = master_service
    real_time = service.time
    class ObservedTime:
        def time(self): return 1792237659.753
        def __getattr__(self, name): return getattr(real_time, name)
    monkeypatch.setattr(service, "time", ObservedTime())
    # Execute the exact rejection helper from the reviewed failing delivery,
    # in this same test process, against the same observed transport response.
    baseline = subprocess.run(["git", "show", "97f1a3cd7cca39650d3c0697a369a643649dd7a3:render/master_service.py"],
                              capture_output=True, text=True, encoding="utf-8", check=True, timeout=10).stdout
    names = {"_bybit_position_execution_proof"}
    definitions = [node for node in ast.parse(baseline).body
                   if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in names]
    assert len(definitions) == 1
    old = dict(vars(service))
    exec(compile(ast.Module(body=definitions, type_ignores=[]), "<reviewed-openTime-boundary>", "exec"), old)
    observed_executions = [{'symbol': 'BTCUSDT',
      'orderId': 'a58cb616-665f-492e-8343-cf078baad0ac',
      'orderLinkId': '',
      'execId': 'a3d80fc5-0c40-47e7-b69a-a4408952a8c2',
      'execTime': '1792224000000',
      'seq': 140712176966582,
      'side': 'Buy',
      'execQty': '0.005',
      'closedSize': '0',
      'execType': 'Funding',
      'execPrice': '81704.3',
      'execFee': '0.02094899',
      'feeRate': '0.000051'},
     {'symbol': 'BTCUSDT',
      'orderId': 'b2a6134e-3c6e-4255-83c2-0a755c20a0ff',
      'orderLinkId': '938d9ec7a01e4850a619b04538c972a1',
      'execId': '9b689f43-a493-4253-9935-7e0434b603e2',
      'execTime': '1792212224049',
      'seq': 140712176282093,
      'side': 'Buy',
      'execQty': '0.005',
      'closedSize': '0',
      'execType': 'Trade',
      'execPrice': '81541.6',
      'execFee': '0.2242394',
      'feeRate': '0.00055'},
     {'symbol': 'BTCUSDT',
      'orderId': '71b132c2-9792-428e-87d7-43824d57c813',
      'orderLinkId': 'None',
      'execId': '0ff4144c-a429-42fe-88a1-906c98c9062d',
      'execTime': '1792195577346',
      'seq': 140712175282407,
      'side': 'Sell',
      'execQty': '0.005',
      'closedSize': '0.005',
      'execType': 'Trade',
      'execPrice': '81565.5',
      'execFee': '0.22430513',
      'feeRate': '0.00055'},
     {'symbol': 'BTCUSDT',
      'orderId': '62df17b7-1153-4c6a-9a96-070d6bd2a43e',
      'orderLinkId': '5de8745038284938b6c0fafa3711b67d',
      'execId': '27101de5-6a57-415c-9e57-38ea573677a2',
      'execTime': '1792195259425',
      'seq': 140712175263993,
      'side': 'Buy',
      'execQty': '0.005',
      'closedSize': '0',
      'execType': 'Trade',
      'execPrice': '81563.1',
      'execFee': '0.22429853',
      'feeRate': '0.00055'}]
    observed_fill = observed_executions[1]
    observed_position = {
        "broker": "Bybit", "account": "demo", "category": "linear", "instrument": "BTCUSDT",
        "side": "Buy", "position_idx": 0, "size": .005, "settlement_currency": "USDT",
        "opened_at": "1763377208045", "position_open_time": 1792212224051,
        "execution_seq": 140712176966582,
    }
    assert old["_bybit_position_execution_proof"](observed_position, observed_executions) == (
        None, [], False, "Position/execution sequence not reconciled")

    monkeypatch.setattr(service, "APP_PROFILE", "local")
    monkeypatch.setattr(service, "TRADE_CONTEXTS_PATH", tmp_path / "accepted-contexts.json")
    monkeypatch.setattr(service, "_TRADE_CONTEXTS_CACHE", {})
    monkeypatch.setattr(service, "_schedule_dropbox_upload_state_backup", lambda: None)
    monkeypatch.setattr(service, "_OPEN_ORDERS_CACHE", {"version": 700, "payload": None})
    monkeypatch.setattr(service, "_OPEN_ORDERS_SERVICES", {})
    monkeypatch.setattr(service, "_OPEN_ORDERS_LAST_GOOD_ITEMS", {})
    monkeypatch.setattr(service, "_load_pending_webhooks", lambda: [])
    monkeypatch.setattr(service, "_load_bounce_traders", lambda: [])
    monkeypatch.setattr(service.script_manager, "get", lambda name: type("Script", (), {"is_running": False})())
    monkeypatch.setattr(service, "_record_outbound_traffic", lambda *a, **k: None)
    clock = [0.0]
    monkeypatch.setattr(service, "_open_orders_now", lambda: clock[0])
    phase = [1]
    mark = ["81550"]
    config = {"base_url": "https://bybit.fixture", "api_key": "fixture", "api_secret": "fixture", "key_source": "fixture"}
    monkeypatch.setattr(service, "_open_orders_configuration", lambda: ([("Bybit", "demo", config)], "fixture"))
    opened = 1792212224049
    context = {
        "broker": "bybit", "asset": "crypto", "account": "demo", "category": "linear",
        "instrument": "BTCUSDT", "side": "Buy", "position_idx": 0, "settlement_currency": "USDT",
        "calculation_context_id": "calcctx_bybit_demo_133be437ac934f5d9f6c25adcfaec5f8", "order_id": "b2a6134e-3c6e-4255-83c2-0a755c20a0ff", "order_link_id": "938d9ec7a01e4850a619b04538c972a1",
        "order_type": "market", "stop_loss_ticks": "5000", "target_mode": "rr", "risk_reward": "2",
        "risk_mode": "percent", "risk_value": "1", "timeframe": "5MIN", "is_test_trade": True,
        "setup": "Pullback", "pattern": "range", "ema": "9", "vwap": "Yes",
        "aths_atls": "All-Time High", "round_number": "Yes",
        "webhook_mode": "No", "webhook_status": "Not used",
        "planned_entry_price": "81541.6", "planned_stop_price": "81041.6", "planned_target_price": "82835.6",
        "quantity": ".005", "status": "ACTIVE",
    }
    service._upsert_calculator_trade_context(context, invalidate_cache=False)
    service._TRADE_CONTEXTS_CACHE.clear()  # The scheduled readers must load durable data.
    calls = {"executions": 0, "funding": 0}
    ranges, clients = [], []
    monkeypatch.setattr(service, "_BYBIT_TIME_OFFSET_CACHE", {})
    monkeypatch.setattr(service, "_BYBIT_OPEN_FUNDING_CACHE", {})
    expected = {
        "broker": "Bybit", "account": "demo", "asset": "crypto", "category": "linear",
        "instrument": "BTCUSDT", "side": "Buy", "size": 0.005, "entry_price": "81541.6",
        "stop_loss": "81041.6", "take_profit": "82835.6",
        "order_type": "Market", "stop_loss_ticks": "5000", "target_mode": "rr",
        "target_mode_display": "Risk/Reward", "risk_reward": "2", "risk_mode": "percent",
        "risk_mode_display": "Percent", "risk_value": "1", "risk_value_display": "1%", "risk_unit": "%",
        "timeframe": "5MIN", "is_test_trade": "Yes", "setup": "Pullback", "pattern": "Range", "ema": "9",
        "vwap": "Yes", "aths_atls": "All-Time High", "round_number": "Yes",
        "webhook_mode": "No", "webhook_status": "Not used",
        "planned_entry_price": "81541.6", "planned_stop_price": "81041.6", "planned_target_price": "82835.6",
    }

    async def scenario():
        executions_ready, execution_gate = asyncio.Event(), asyncio.Event()
        funding_ready, funding_gate = asyncio.Event(), asyncio.Event()
        async def auth(**kwargs): return {}
        real_client = service.httpx.AsyncClient
        async def transport(request):
            assert request.method == "GET", "Broker mutations are prohibited"
            path, params = request.url.path, request.url.params
            rows, cursor = [], ""
            if path == "/v5/market/time":
                return service.httpx.Response(200, json={"retCode": 0, "result": {"timeSecond": str(service.time.time())}})
            elif path == "/v5/position/list":
                if params.get("category") == "linear" and (params.get("symbol") or params.get("settleCoin") == "USDT"):
                    rows = [{"symbol": "BTCUSDT", "side": "Buy", "positionIdx": 0, "size": ".005",
                             "createdTime": "1763377208045", "openTime": 1792212224051,
                             "seq": 140712176966582 if phase[0] == 1 else 140712176966583, "updatedTime": str(opened),
                             "avgPrice": "81541.6", "markPrice": mark[0], "stopLoss": "81041.6",
                             "takeProfit": "82835.6", "settleCoin": "USDT"}]
            elif path == "/v5/execution/list":
                calls["executions"] += 1
                ranges.append(dict(params))
                assert params["symbol"] == "BTCUSDT"
                assert int(params["endTime"]) - int(params["startTime"]) <= service._BYBIT_MAX_WINDOW_MS
                executions_ready.set()
                await execution_gate.wait()
                assert int(params["startTime"]) <= 1792195259425
                if not params.get("cursor"):
                    rows = [dict(row) for row in observed_executions]
                    cursor = "8365097%3A0%2C8351975%3A1"
                else:
                    assert params["cursor"] == "8365097:0,8351975:1"
            elif path == "/v5/account/transaction-log":
                calls["funding"] += 1
                funding_ready.set()
                await funding_gate.wait()
                # A definitive read failure stays unknown, without transport retries.
                return service.httpx.Response(200, json={"retCode": 10005, "retMsg": "fixture funding unavailable"})
            else:
                assert path == "/v5/order/realtime", path
            return service.httpx.Response(200, json={"retCode": 0, "result": {"list": rows, "nextPageCursor": cursor}})
        def client_factory(**kwargs):
            client = real_client(transport=service.httpx.MockTransport(transport), trust_env=False, **kwargs)
            clients.append(client)
            return client
        monkeypatch.setattr(service, "_bybit_read_only_auth_preflight", auth)
        monkeypatch.setattr(service.httpx, "AsyncClient", client_factory)
        async def prohibited(*args, **kwargs):
            raise AssertionError("No network, notifications, or broker submissions are permitted")
        monkeypatch.setattr(service, "_bybit_signed_post", prohibited)

        async def snapshot(force=False):
            return json.loads((await service.list_open_orders(force=force)).body)
        def assert_metadata(payload):
            row = next(item for item in payload["items"] if item.get("broker") == "Bybit" and item.get("type") == "Position")
            for field, value in expected.items():
                assert row.get(field) == value, (field, row.get(field), value)
            assert row["take_profit_ticks"] is None  # Not supplied/applicable in the RR snapshot.
            assert all(row.get(field) is None for field in ("funding_paid", "funding_received", "net_funding"))
            return row
        rendered_payloads = []
        try:
            await snapshot()
            owner = service._OPEN_ORDERS_SERVICES[asyncio.get_running_loop()]
            job = owner.job
            await asyncio.wait_for(executions_ready.wait(), 2)
            initial = await snapshot()
            assert len(initial["items"]) == 1
            assert not initial["items"][0]["context_linked"] and calls == {"executions": 1, "funding": 0}
            execution_gate.set()
            await asyncio.wait_for(funding_ready.wait(), 2)
            pending = await snapshot()
            row = assert_metadata(pending)
            assert row["raw_refs"]["order_ids"] == ["b2a6134e-3c6e-4255-83c2-0a755c20a0ff"]
            assert row["raw_refs"]["order_ids_complete"] and row["context_linked"]
            assert row["execution_seq"] == 140712176966582
            assert row["position_open_time"] == 1792212224051
            assert pending["pending"] and not pending["empty_confirmed"] and not pending["errors"]
            assert not any("lifecycle start could not" in warning.get("message", "") for warning in pending["warnings"])
            assert job.sources["Bybit/demo/funding"]["state"] == "pending"
            assert job.sources["Bybit/demo/funding"]["task"] is not None
            assert job.metrics["enrichment_progress_publications"] == 1
            assert pending["progress_revision"] > initial["progress_revision"] and pending["version"] == initial["version"]
            rendered_payloads.append(pending)
            # Ordinary GET and Refresh join owned work; sparse persistence/reload cannot erase selections.
            service._upsert_calculator_trade_context(dict(context, setup="", pattern="", ema=None, risk_value=""), invalidate_cache=False)
            service._TRADE_CONTEXTS_CACHE.clear()
            for deliberate in (False, True, False):
                assert_metadata(await snapshot(deliberate))
            assert calls == {"executions": 2, "funding": 1}
            # Normal price changes do not replace the source or repeat the scan.
            core = job.sources["Bybit/demo/linear/USDT/positions"]
            enrichment = job.sources["Bybit/demo/funding"]
            mark[0] = "81600"
            gate = asyncio.Event()
            original_reader = core["reader"]
            async def delayed_core():
                await gate.wait()
                return await original_reader()
            core["reader"] = delayed_core
            job.launch(core)
            retained = await snapshot()
            retained_row = assert_metadata(retained)
            assert retained_row["source_pending"] and not retained_row["source_stale"]
            rendered_payloads.append(retained)
            gate.set()
            await _open_orders_eventually(lambda: core["task"] is None)
            fresh = await snapshot()
            assert_metadata(fresh)
            assert fresh["items"][0]["current_price"] == "81600"
            assert job.sources["Bybit/demo/funding"] is enrichment
            assert enrichment["state"] == "pending" and enrichment["task"] is not None
            assert calls == {"executions": 2, "funding": 1}

            funding_gate.set()
            await _open_orders_eventually(lambda: job.sources["Bybit/demo/funding"]["state"] == "failed")
            failed = await snapshot()
            assert_metadata(failed)
            assert failed["warnings"] and calls == {"executions": 2, "funding": 1}
            assert not any("lifecycle start could not" in warning.get("message", "") for warning in failed["warnings"])
            rendered_payloads.append(failed)

            # Scheduled optional retry reuses proven executions within this source.
            job.launch(enrichment)
            await _open_orders_eventually(lambda: enrichment["task"] is None)
            assert_metadata(await snapshot())
            assert calls == {"executions": 2, "funding": 2}
            assert [item.get("cursor") for item in ranges] == [None, "8365097:0,8351975:1"]
            assert all(1763377208045 < int(item["startTime"]) <= 1792212224049 < 1792212224051
                       for item in ranges)
            assert service._bybit_position_lifecycle_start_ms(observed_position, observed_executions) == 1792212224049
            # Funding is an inventory/sequence witness, never an opening order.
            assert row["raw_refs"]["order_ids"] == [observed_fill["orderId"]]
            assert service._bybit_position_execution_proof(
                observed_position, [entry for entry in observed_executions
                                    if entry["execId"] != observed_fill["execId"]])[0] is None
            wrong_inventory = [dict(entry, execQty=".01") if entry["execType"] == "Funding" else dict(entry)
                               for entry in observed_executions]
            assert service._bybit_position_execution_proof(observed_position, wrong_inventory)[3] == (
                "Funding execution does not reconcile current position")
            wrong_account = dict(observed_position, account="live", type="Position",
                                 raw_refs=dict(row["raw_refs"]))
            service._enrich_open_item_with_trade_context(wrong_account)
            assert not wrong_account["context_linked"] and wrong_account["setup"] is None

            # Same symbol/size/index with a new sequence must not inherit the old
            # cycle, even though Bybit createdTime never changes.
            phase[0] = 2
            await service._OPEN_ORDERS_SERVICES[asyncio.get_running_loop()].close()
            service._OPEN_ORDERS_SERVICES.clear()
            service._OPEN_ORDERS_CACHE["version"] += 1
            service._TRADE_CONTEXTS_CACHE.clear()
            await snapshot()
            replacement = service._OPEN_ORDERS_SERVICES[asyncio.get_running_loop()].job
            await _open_orders_eventually(lambda: replacement.sources.get("Bybit/demo/funding", {}).get("state") == "failed")
            new = await snapshot()
            new_row = next(item for item in new["items"] if item.get("type") == "Position")
            assert new_row["opened_at"] == row["opened_at"]
            assert not new_row["context_linked"] and new_row["setup"] is None and new_row["risk_value"] is None
            assert not new_row["raw_refs"]["order_ids_complete"]
            assert new_row["raw_refs"]["execution_provenance_reason"] == "Position/execution sequence not reconciled"
            assert calls == {"executions": 4, "funding": 2}
            # Durable reload of the original sequence resolves the same exact context.
            phase[0] = 1
            await service._OPEN_ORDERS_SERVICES[asyncio.get_running_loop()].close()
            service._OPEN_ORDERS_SERVICES.clear()
            service._OPEN_ORDERS_CACHE["version"] += 1
            service._TRADE_CONTEXTS_CACHE.clear()
            await snapshot()
            reloaded = service._OPEN_ORDERS_SERVICES[asyncio.get_running_loop()].job
            await _open_orders_eventually(lambda: reloaded.sources.get("Bybit/demo/funding", {}).get("state") == "failed")
            assert_metadata(await snapshot())
            assert calls == {"executions": 6, "funding": 3}
        finally:
            await service._shutdown_open_orders_jobs()
        assert clients and all(client.is_closed for client in clients)
        return rendered_payloads

    payloads = asyncio.run(asyncio.wait_for(scenario(), 15))
    node = shutil.which("node")
    assert node
    # Execute the unchanged production renderer against actual API snapshots from the scheduled pipeline.
    harness = r"""
const fs=require('fs');
class Element{
  constructor(){this.children=[];this.style={};this.textContent='';}
  set textContent(value){this._text=String(value);}
  get textContent(){return this._text;}
  set innerHTML(value){this.children=[];}
  appendChild(child){this.children.push(child);}
  addEventListener(){}
  querySelector(){return null;}
}
const tbody=new Element(),table=new Element();table.querySelector=()=>tbody;
const elements={'open-orders-table':table};
for(const id of ['open-orders-status','open-orders-empty','refresh-btn','open-orders-errors','open-orders-warnings'])elements[id]=new Element();
global.window={__OPEN_ORDERS_TESTING__:true,addEventListener(){}};
global.document={hidden:true,getElementById:id=>elements[id]||null,createElement:()=>new Element(),addEventListener(){}};
global.BroadcastChannel=undefined;global.setInterval=()=>1;global.clearInterval=()=>{};
const payloads=__PAYLOADS__;let current=payloads[0];
global.fetch=async url=>({ok:true,text:async()=>JSON.stringify(String(url).includes('/version')?{version:current.version,progress_revision:current.progress_revision}:current)});
eval(fs.readFileSync(__JS_PATH__,'utf8'));
(async()=>{
  await new Promise(resolve=>setImmediate(resolve));
  const rows=[],confirmations=[];
  for(const payload of payloads){
    current=payload;
    if(payload.items[0].source_pending)window.__openOrdersTestHooks.handleStateChange({
      type:'state-changed',action:'submit',eventId:'retained',broker:'bybit',account:'demo',
      category:'linear',orderId:'b2a6134e-3c6e-4255-83c2-0a755c20a0ff',calculationContextId:'calcctx_bybit_demo_133be437ac934f5d9f6c25adcfaec5f8',submittedAt:Date.now()});
    await window.__openOrdersTestHooks.refresh('progress');
    rows.push(tbody.children[0].children.map(cell=>cell.textContent));
    confirmations.push(window.__openOrdersTestHooks.getState().pendingVisibilityChecks);
  }
  process.stdout.write(JSON.stringify({rows,confirmations}));
})().catch(error=>{console.error(error);process.exit(1);});
""".replace("__PAYLOADS__", json.dumps(payloads)).replace("__JS_PATH__", json.dumps(str(ROOT / "render/static/open_orders.js")))
    result = subprocess.run([node, "-e", harness], capture_output=True, text=True, encoding="utf-8", check=True, timeout=10)
    headers = re.findall(r"<th>(.*?)</th>", service.OPEN_ORDERS_TEMPLATE)
    cells = {
        "Broker / Venue": "Bybit", "Account": "demo", "Asset": "crypto", "Category": "linear",
        "Instrument": "BTCUSDT", "Side": "Buy", "Size": "0.005", "Entry / Order": "81541.6",
        "Stop Loss": "81041.6", "Take Profit": "82835.6",
        "Order Type": "Market", "Stop-loss Ticks": "5000", "Target Mode": "Risk/Reward",
        "Risk / Reward": "2", "Risk Mode": "Percent", "Risk Value": "1%", "Timeframe": "5MIN",
        "Test": "Yes", "Setup": "Pullback", "Pattern": "Range", "EMA": "9", "VWAP": "Yes",
        "ATH / ATL": "All-Time High", "Round Number": "Yes", "Webhook Mode": "No", "Webhook Status": "Not used",
        "Planned Entry": "81541.6", "Planned Stop": "81041.6", "Planned Target": "82835.6",
    }
    rendered_state = json.loads(result.stdout)
    assert rendered_state["confirmations"][1] == 1  # Retained/pending evidence cannot confirm Submit.
    for rendered in rendered_state["rows"]:
        row = dict(zip(headers, rendered))
        for column, value in cells.items():
            assert row[column] == value, (column, row[column], value)
        assert row["Take-profit Ticks"] == "\u2014"
        assert row["Funding paid"] == row["Funding received"] == row["Net funding"] == "\u2014"



def test_open_orders_derives_missing_take_profit_ticks_from_accepted_quote_prices(monkeypatch, tmp_path):
    service = master_service
    monkeypatch.setattr(service, "APP_PROFILE", "local")
    monkeypatch.setattr(service, "TRADE_CONTEXTS_PATH", tmp_path / "accepted.json")
    monkeypatch.setattr(service, "_TRADE_CONTEXTS_CACHE", {})
    monkeypatch.setattr(service, "_calc_context_uses_repo_local", lambda: True)
    monkeypatch.setattr(service, "BYBIT_DEMO_CALC_CONTEXT_LOCAL_PATH", tmp_path / "quotes.json")
    monkeypatch.setattr(service, "BYBIT_DEMO_CALC_CONTEXT_LEGACY_LOCAL_PATH", tmp_path / "absent-legacy.json")
    monkeypatch.setattr(service, "_schedule_dropbox_upload_state_backup", lambda: None)
    monkeypatch.setattr(service, "_load_pending_webhooks", lambda: [])
    monkeypatch.setattr(service, "_load_bounce_traders", lambda: [])
    monkeypatch.setattr(service.script_manager, "get", lambda name: type("Script", (), {"is_running": False})())
    monkeypatch.setattr(service, "_OPEN_ORDERS_CACHE", {"version": 900, "payload": None})
    monkeypatch.setattr(service, "_OPEN_ORDERS_SERVICES", {})
    monkeypatch.setattr(service, "_OPEN_ORDERS_LAST_GOOD_ITEMS", {})
    clock = [0.]
    monkeypatch.setattr(service, "_open_orders_now", lambda: clock[0])
    monkeypatch.setattr(service, "_open_orders_configuration", lambda: ([], "derived-ticks"))
    async def prohibited(*args, **kwargs):
        raise AssertionError("No network, broker mutation or external effect")
    monkeypatch.setattr(service.httpx.AsyncClient, "request", prohibited)
    monkeypatch.setattr(service, "_bybit_signed_post", prohibited)
    accepted = {
        "calculation_context_id": "exact-accepted", "quote_created_at_ms": 1792212222060,
        "broker": "bybit", "account": "demo", "asset": "crypto", "category": "linear",
        "instrument": "BTCUSDT", "side": "Buy", "order_id": "accepted-order", "position_idx": 0,
        "settlement_currency": "USDT", "order_type": "market", "stop_loss_ticks": "5000",
        "target_mode": "rr", "take_profit_ticks": None, "risk_reward": "2", "risk_mode": "percent",
        "risk_value": "1", "planned_entry_price": "81541.6", "planned_target_price": "82835.6",
        "planned_stop_price": "81041.6", "setup": "Pullback", "pattern": "range", "timeframe": "5MIN",
        "is_test_trade": False, "ema": "9", "vwap": "No", "aths_atls": "All-Time High", "round_number": "Yes",
    }
    quote = dict(accepted, status="QUOTED", quote_result={
        "calculation_context_id": "exact-accepted", "quote_created_at_ms": 1792212222060,
        "entry_price": "81541.6", "target_price": "82835.6", "tick_size": "0.1", "quote_tick_size": "0.1",
    })
    service._upsert_bybit_demo_calc_context(quote, invalidate_cache=False)
    service._upsert_calculator_trade_context(accepted, invalidate_cache=False)
    # Existing accepted context lacks the unit; exact legacy quote supplies it read-only.
    assert not service._load_trade_contexts()[0].get("calculator_distance_tick_size")
    future = service._accepted_calculator_intent(
        {"calculation_context_id": "exact-accepted", "action": "buy", "calculator_distance_tick_size": "999"},
        broker="bybit", account="demo", category="linear", instrument="BTCUSDT")
    assert future["calculator_distance_tick_size"] == "0.1" and future["take_profit_ticks"] is None
    fx = dict(accepted, broker="oanda", account="live", asset="fx", category="forex", instrument="EUR_USD",
              side="Sell", order_id=None, position_idx=None, settlement_currency=None,
              calculation_context_id="fx-short", planned_entry_price="1.100000",
              planned_target_price="1.098765", planned_stop_price="1.1005")
    fx["quote_result"] = {
        "calculation_context_id": "fx-short", "quote_created_at_ms": 1792212222060,
        "entry_price": "1.100000", "target_price": "1.098765",
        "chart_tick_size": "0.00001", "tick_size": "0.000001",
    }
    service._upsert_calculator_trade_context(fx, invalidate_cache=False)
    fx_intent = service._accepted_calculator_intent({"calculation_context_id": "fx-short", "action": "sell"},
        broker="oanda", account="live", category="forex", instrument="EUR_USD")
    assert fx_intent["calculator_distance_tick_size"] == "0.00001"
    service._upsert_calculator_trade_context(dict(fx, **fx_intent, order_id="fx-order"), invalidate_cache=False)
    persisted = service.TRADE_CONTEXTS_PATH.read_bytes()
    quote_bytes = service.BYBIT_DEMO_CALC_CONTEXT_LOCAL_PATH.read_bytes()
    service._TRADE_CONTEXTS_CACHE.clear()
    reads = []
    def start(job):
        for broker, account, symbol, order in (("Bybit", "demo", "BTCUSDT", "accepted-order"),
                                                ("OANDA", "live", "EUR_USD", "fx-order")):
            async def reader(broker=broker, account=account, symbol=symbol, order=order):
                reads.append(symbol)
                row = {"broker": broker, "account": account, "instrument": symbol, "order_id": order,
                       "id": order, "type": "Order", "side": "Sell" if broker == "OANDA" else "Buy",
                       "category": "forex" if broker == "OANDA" else "linear", "size": 1, "status": "New",
                       "current_price": "99999", "stop_loss": "1", "take_profit": "2"}
                return {"items": [service._enrich_open_item_with_trade_context(row)], "errors": []}
            job.add(symbol, {"broker": broker, "account": account, "source_type": "orders",
                             "category": "forex" if broker == "OANDA" else "linear", "endpoint": "/fixture"}, reader)
        job.publish()
    monkeypatch.setattr(service._OpenOrdersJob, "start", start)
    async def scenario():
        async def snapshot(force=False):
            return json.loads((await service.list_open_orders(force=force)).body)
        payloads = []
        try:
            await snapshot()
            job = service._OPEN_ORDERS_SERVICES[asyncio.get_running_loop()].job
            await _open_orders_eventually(lambda: all(entry["task"] is None for entry in job.sources.values()))
            for refresh in (False, True):
                if refresh:
                    clock[0] += 10
                    service._TRADE_CONTEXTS_CACHE.clear()
                    await snapshot(True)
                    await _open_orders_eventually(lambda: all(entry["task"] is None for entry in job.sources.values()))
                payload = await snapshot()
                rows = {row["instrument"]: row for row in payload["items"]}
                main = rows["BTCUSDT"]
                assert main["context_linked"] and main["take_profit_ticks"] == "12940"
                assert main["take_profit_ticks"] != "10000"  # Accepted cost-adjusted/snapped endpoint.
                assert main["take_profit_ticks_source"] == "accepted_quote_prices"
                assert main["take_profit_ticks_submitted"] is None and main["take_profit_ticks_tick_size"] == "0.1"
                assert main["target_mode"] == "rr" and main["risk_reward"] == "2"
                assert main["planned_entry_price"] == "81541.6" and main["planned_target_price"] == "82835.6"
                assert main["setup"] == "Pullback" and main["pattern"] == "Range" and main["is_test_trade"] == "No"
                assert rows["EUR_USD"]["take_profit_ticks"] == "123.5"
                assert rows["EUR_USD"]["take_profit_ticks_tick_size"] == "0.00001"
                payloads.append(payload)
            assert reads.count("BTCUSDT") == reads.count("EUR_USD") == 2
        finally:
            await service._shutdown_open_orders_jobs()
        return payloads
    payloads = asyncio.run(asyncio.wait_for(scenario(), 10))
    assert service.TRADE_CONTEXTS_PATH.read_bytes() == persisted
    assert service.BYBIT_DEMO_CALC_CONTEXT_LOCAL_PATH.read_bytes() == quote_bytes
    ctx = service._load_trade_contexts()[0]
    assert ctx.get("take_profit_ticks") is None and ctx["target_mode"] == "rr" and ctx["risk_reward"] == "2"
    for value in ("77.50", 0):
        supplied = service._enrich_open_item_with_trade_context({}, dict(accepted, take_profit_ticks=value))
        assert supplied["take_profit_ticks"] == value and supplied["take_profit_ticks_source"] == "submitted"
    for unit in (None, "0", "-0.1", "NaN", "Infinity"):
        unknown = dict(accepted, calculation_context_id="unavailable", calculator_distance_tick_size=unit)
        row = service._enrich_open_item_with_trade_context({}, unknown)
        assert row["take_profit_ticks"] is None and row["take_profit_ticks_source"] == "unknown"
    for entry, target in (("NaN", "2"), ("1", "Infinity"), ("2", "1"), ("0", "2")):
        invalid = dict(accepted, calculator_distance_tick_size="0.1", planned_entry_price=entry, planned_target_price=target)
        assert service._enrich_open_item_with_trade_context({}, invalid)["take_profit_ticks"] is None
    # Another quote/unit or conflicting exact snapshots cannot silently supply the unit.
    conflict = dict(quote, quote_result=dict(quote["quote_result"], tick_size="0.2", quote_tick_size="0.2"))
    service.BYBIT_DEMO_CALC_CONTEXT_LOCAL_PATH.write_text(json.dumps({"items": [quote, conflict]}), encoding="utf-8")
    assert service._enrich_open_item_with_trade_context({}, accepted)["take_profit_ticks"] is None
    other = dict(quote, calculation_context_id="unrelated")
    service.BYBIT_DEMO_CALC_CONTEXT_LOCAL_PATH.write_text(json.dumps({"items": [other]}), encoding="utf-8")
    assert service._enrich_open_item_with_trade_context({}, accepted)["take_profit_ticks"] is None

    node = shutil.which("node")
    assert node
    harness = r"""
const fs=require('fs');
class Element{
  constructor(){this.children=[];this.style={};this.textContent='';}
  set textContent(value){this._text=String(value);}
  get textContent(){return this._text;}
  set innerHTML(value){this.children=[];}
  appendChild(child){this.children.push(child);}
  addEventListener(){}
  querySelector(){return null;}
}
const tbody=new Element(),table=new Element();table.querySelector=()=>tbody;
const elements={'open-orders-table':table};
for(const id of ['open-orders-status','open-orders-empty','refresh-btn','open-orders-errors','open-orders-warnings'])elements[id]=new Element();
global.window={__OPEN_ORDERS_TESTING__:true,addEventListener(){}};
global.document={hidden:true,getElementById:id=>elements[id]||null,createElement:()=>new Element(),addEventListener(){}};
global.BroadcastChannel=undefined;global.setInterval=()=>1;global.clearInterval=()=>{};
const payloads=__PAYLOADS__;let current=payloads[0];
global.fetch=async url=>({ok:true,text:async()=>JSON.stringify(String(url).includes('/version')?{version:current.version,progress_revision:current.progress_revision}:current)});
eval(fs.readFileSync(__JS_PATH__,'utf8'));
(async()=>{
  await new Promise(resolve=>setImmediate(resolve));
  const rendered=[];
  for(const payload of payloads){
    current=payload;
    await window.__openOrdersTestHooks.refresh('progress');
    rendered.push(tbody.children.map(row=>row.children.map(cell=>cell.textContent)));
  }
  process.stdout.write(JSON.stringify(rendered));
})().catch(error=>{console.error(error);process.exit(1);});
""".replace("__PAYLOADS__", json.dumps(payloads)).replace("__JS_PATH__", json.dumps(str(ROOT / "render/static/open_orders.js")))
    result = subprocess.run([node, "-e", harness], capture_output=True, text=True, encoding="utf-8", check=True, timeout=10)
    headers = re.findall(r"<th>(.*?)</th>", service.OPEN_ORDERS_TEMPLATE)
    for rendered in json.loads(result.stdout):
        rows = {row["Instrument"]: row for cells in rendered for row in [dict(zip(headers, cells))]}
        assert rows["BTCUSDT"]["Take-profit Ticks"] == "12940"
        assert rows["EUR_USD"]["Take-profit Ticks"] == "123.5"
        assert rows["BTCUSDT"]["Target Mode"] == "Risk/Reward" and rows["BTCUSDT"]["Risk / Reward"] == "2"
        assert rows["BTCUSDT"]["Setup"] == "Pullback" and rows["BTCUSDT"]["Pattern"] == "Range"
def test_open_orders_classification_cells_edit_and_save_in_place():
    node = shutil.which("node")
    assert node
    headers = re.findall(r"<th>(.*?)</th>", master_service.OPEN_ORDERS_TEMPLATE)
    harness = r'''
const fs=require('fs'),vm=require('vm'),assert=require('assert');
class Element {
  constructor(tag=''){this.tag=tag;this.children=[];this.parentNode=null;this.style={};this._text='';this.handlers={};this.dataset={};this.disabled=false;this.value='';this.hidden=false;}
  set textContent(value){this.innerHTML='';this._text=String(value);}
  get textContent(){return this._text+this.children.map(child=>child.textContent).join('');}
  set innerHTML(value){for(const child of this.children)child.parentNode=null;this.children=[];this._text=String(value);}
  appendChild(child){this.insertBefore(child,null);return child;}
  insertBefore(child,before){if(child===before)return;if(child.parentNode)child.remove();const i=before?this.children.indexOf(before):this.children.length;assert(i>=0);this.children.splice(i,0,child);child.parentNode=this;}
  remove(){if(this.parentNode){const p=this.parentNode;p.children.splice(p.children.indexOf(this),1);this.parentNode=null;}}
  addEventListener(event,fn){this.handlers[event]=fn;}
  setAttribute(k,v){this[k]=v;}
  querySelector(){return null;}
  click(){return this.disabled?undefined:this.handlers.click?.();}
  focus(){document.activeElement=this;}
}
const tbody=new Element('tbody'),table=new Element('table');table.querySelector=()=>tbody;
const elements={'open-orders-table':table};for(const id of ['open-orders-status','open-orders-empty','refresh-btn','open-orders-errors','open-orders-warnings'])elements[id]=new Element();
const headers=JSON.parse(process.argv[2]);
const walk=node=>[node,...node.children.flatMap(walk)];const find=(root,text)=>walk(root).find(e=>e.tag==='button'&&e.textContent===text);
const select=cell=>walk(cell).find(e=>e.tag==='select');const idle=cell=>walk(cell).find(e=>e.className==='classification-value');
const cell=(tr,label)=>tr.children[headers.indexOf(label)];
const change=(el,value)=>{assert(!el.disabled);assert(el.children.some(option=>option.value===value));el.value=value;el.handlers.change();};
const escape=cell=>cell.handlers.keydown({key:'Escape',preventDefault(){}});
const inside=(child,parent)=>walk(parent).includes(child);
global.window={__OPEN_ORDERS_TESTING__:true,addEventListener(){}};
global.document={hidden:true,getElementById:id=>elements[id]||null,createElement:tag=>new Element(tag),addEventListener(){}};
global.BroadcastChannel=undefined;global.setInterval=()=>1;global.clearInterval=()=>{};
const calls=[];let mode='success',release;
const labels={'1m':'1MIN','5m':'5MIN','15m':'15MIN','30m':'30MIN','1h':'1H','4h':'4H','1d':'1D','1w':'1W','1mo':'1MO'};
let row={broker:'Bybit',account:'demo',category:'linear',instrument:'BTCUSDT',side:'Buy',type:'Order',id:'accepted',classification_target:'exact-accepted-target',classification_version:0,
  classification_values:{timeframe:'1MIN',setup:'Pullback',pattern:'Channel',ema:'9',vwap:'No',aths_atls:'All-Time Low',round_number:'No',is_test_trade:true,webhook_classification:'Yes'},
  timeframe:'1MIN',setup:'Pullback',pattern:'Channel',is_test_trade:'Yes',webhook_mode:'Yes',webhook_status:'Triggered',planned_entry_price:'100',status:'Pending'};
let snapshot={version:1,progress_revision:1,items:[row],errors:[],warnings:[],core_complete:true,empty_confirmed:false};
const publish=changes=>{row={...row,...changes};snapshot={...snapshot,items:[row],progress_revision:snapshot.progress_revision+1};};
const reply=(data,status=200)=>({ok:status===200,status,statusText:'fixture',text:async()=>JSON.stringify(data),json:async()=>data});
global.fetch=async(url,opts={})=>{
  if(opts.method==='POST'){
    assert.strictEqual(url,'/api/open-orders/classification');const body=JSON.parse(opts.body);calls.push({url,body});
    assert.deepStrictEqual(Object.keys(body).sort(),['changes','target','version']);assert.strictEqual(Object.keys(body.changes).length,1);assert.strictEqual(body.target,row.classification_target);
    if(mode==='hold')await new Promise(resolve=>release=resolve);
    if(mode==='fail')return reply({detail:'Save failed; retry explicitly'},500);
    if(mode==='conflict'){
      publish({classification_values:{...row.classification_values,timeframe:'15m'},timeframe:'15MIN',classification_version:row.classification_version+1});
      return reply({detail:'Classification changed. Reload this cell; draft retained.'},409);
    }
    assert.strictEqual(body.version,row.classification_version,'each serialized save must use the latest acknowledged version');
    const values={...row.classification_values,...body.changes};
    publish({classification_values:values,classification_version:row.classification_version+1,timeframe:labels[values.timeframe]||'',pattern:values.pattern?values.pattern[0].toUpperCase()+values.pattern.slice(1):'None',setup:values.setup,is_test_trade:values.is_test_trade===true?'Yes':values.is_test_trade===false?'No':''});
    return reply({ok:true,saved_target:body.target,values,version:mode==='badversion'?undefined:row.classification_version,item:mode==='wrongack'?{...row,calculation_context_id:'wrong'}:row});
  }
  return reply(url.includes('/version')?{version:1,progress_revision:snapshot.progress_revision}:snapshot);
};
vm.runInThisContext(fs.readFileSync(process.argv[1],'utf8'));
const flush=async()=>{for(let i=0;i<5;i++)await new Promise(resolve=>setImmediate(resolve));};
(async()=>{
  await flush();const hooks=window.__openOrdersTestHooks;const main=tbody.children[0];
  assert.strictEqual(headers.length,40);assert.strictEqual(main.children.length,headers.length);
  const mapping={Timeframe:'timeframe',Test:'is_test_trade',Setup:'setup',Pattern:'pattern',EMA:'ema',VWAP:'vwap','ATH / ATL':'aths_atls','Round Number':'round_number','Webhook classification':'webhook_classification'};
  for(const [header,field] of Object.entries(mapping)){assert.strictEqual(cell(main,header).dataset.field,field);assert(idle(cell(main,header)));assert(idle(cell(main,header))['aria-label'].includes(header));}
  assert.deepStrictEqual(headers.slice(21,25),['Webhook Mode','Webhook Status','Webhook classification','Planned Entry']);
  assert.strictEqual(cell(main,'Webhook Mode').textContent,'Yes');assert.strictEqual(cell(main,'Webhook Status').textContent,'Triggered');assert.strictEqual(cell(main,'Planned Entry').textContent,'100');
  const action=cell(main,'Action');assert(find(action,'Cancel'));assert(!select(action));assert(!find(action,'Save'));assert(!find(main,'Edit classification'));
  const timeframe=cell(main,'Timeframe'),pattern=cell(main,'Pattern'),setup=cell(main,'Setup');
  assert.strictEqual(idle(timeframe).textContent,'1MIN');assert.strictEqual(idle(pattern).textContent,'Channel');assert.strictEqual(idle(setup).textContent,'Pullback');
  idle(timeframe).click();idle(pattern).click();const tfSelect=select(timeframe),patternSelect=select(pattern);
  assert.strictEqual(tfSelect.value,'1m');assert.strictEqual(tfSelect.children.filter(e=>e.textContent==='1MIN').length,1);assert(tfSelect.children.some(e=>e.textContent==='None'));
  assert.strictEqual(patternSelect.value,'channel');assert(find(timeframe,'Save').disabled);await find(timeframe,'Save').click();assert.strictEqual(calls.length,0);
  change(tfSelect,'30m');change(patternSelect,'range');patternSelect.focus();
  for(const td of [timeframe,pattern]){assert(inside(select(td),td));assert(inside(find(td,'Save'),td));assert(inside(find(td,'Cancel'),td));}
  publish({current_price:'200'});await hooks.refresh('progress');
  assert.strictEqual(tbody.children[0],main);assert.strictEqual(select(timeframe),tfSelect);assert.strictEqual(select(pattern),patternSelect);assert.strictEqual(document.activeElement,patternSelect);assert.strictEqual(patternSelect.value,'range');assert.strictEqual(calls.length,0);
  mode='hold';const firstSave=find(timeframe,'Save').click();await flush();
  assert(tfSelect.disabled);assert(find(timeframe,'Save').disabled);assert(find(pattern,'Save').disabled);find(pattern,'Save').click();assert.strictEqual(calls.length,1);
  assert(!patternSelect.disabled);assert(!find(pattern,'Cancel').disabled);assert(!find(action,'Cancel').disabled);
  publish({current_price:'201'});await hooks.refresh('progress');assert.strictEqual(select(pattern),patternSelect);
  release();await firstSave;mode='success';
  assert(!select(timeframe));assert.strictEqual(idle(timeframe).textContent,'30MIN');assert(timeframe.textContent.includes('Saved'));
  assert.strictEqual(select(pattern),patternSelect);assert.strictEqual(patternSelect.value,'range');assert(!find(pattern,'Save').disabled);
  await find(pattern,'Save').click();assert.strictEqual(idle(pattern).textContent,'Range');
  idle(setup).click();change(select(setup),'Breakout');await find(setup,'Save').click();assert.strictEqual(idle(setup).textContent,'Breakout');
  assert.deepStrictEqual(calls.slice(0,3).map(c=>c.body),[
    {target:'exact-accepted-target',version:0,changes:{timeframe:'30m'}},
    {target:'exact-accepted-target',version:1,changes:{pattern:'range'}},
    {target:'exact-accepted-target',version:2,changes:{setup:'Breakout'}}]);
  // A failed/conflicting cell save preserves its selection and another cell's draft.
  idle(pattern).click();change(select(pattern),'channel');const otherDraft=select(pattern);
  idle(timeframe).click();change(select(timeframe),'5m');mode='fail';await find(timeframe,'Save').click();
  assert.strictEqual(select(timeframe).value,'5m');assert(timeframe.textContent.includes('Save failed'));const failures=calls.length;
  publish({current_price:'202'});await hooks.refresh('progress');assert.strictEqual(calls.length,failures);
  mode='conflict';await find(timeframe,'Save').click();assert.strictEqual(select(timeframe).value,'5m');assert(timeframe.textContent.includes('draft retained'));assert(find(timeframe,'Save').disabled);assert(!find(timeframe,'Reload').hidden);
  mode='success';await find(timeframe,'Reload').click();assert.strictEqual(select(timeframe).value,'15m');assert.strictEqual(select(pattern),otherDraft);assert.strictEqual(otherDraft.value,'channel');
  escape(timeframe);assert(!select(timeframe));assert.strictEqual(idle(timeframe).textContent,'15MIN');assert.strictEqual(select(pattern),otherDraft);
  find(pattern,'Cancel').click();assert.strictEqual(idle(pattern).textContent,'Range');
  // Polling an external edit to the SAME field must not silently rebase it.
  idle(timeframe).click();change(select(timeframe),'30m');idle(setup).click();change(select(setup),'News Scalp');
  publish({classification_values:{...row.classification_values,timeframe:'1h'},timeframe:'1H',classification_version:5});await hooks.refresh('progress');
  assert.strictEqual(select(timeframe).value,'30m');assert(find(timeframe,'Save').disabled);assert(timeframe.textContent.includes('changed'));
  await find(setup,'Save').click();assert.deepStrictEqual(calls.at(-1).body,{target:'exact-accepted-target',version:5,changes:{setup:'News Scalp'}});assert(select(timeframe));
  await find(timeframe,'Reload').click();assert.strictEqual(select(timeframe).value,'1h');escape(timeframe);
  // False and explicit clears are single-field payloads; operational status stays factual.
  const test=cell(main,'Test');idle(test).click();change(select(test),'No');await find(test,'Save').click();assert.strictEqual(calls.at(-1).body.changes.is_test_trade,false);assert.strictEqual(idle(test).textContent,'No');
  const webhook=cell(main,'Webhook classification');idle(webhook).click();change(select(webhook),'');await find(webhook,'Save').click();assert.deepStrictEqual(calls.at(-1).body.changes,{webhook_classification:''});
  assert.strictEqual(idle(webhook).textContent,'\u2014');assert.strictEqual(cell(main,'Webhook Mode').textContent,'Yes');assert.strictEqual(cell(main,'Webhook Status').textContent,'Triggered');
  for(const header of ['EMA','VWAP','ATH / ATL','Round Number']){const td=cell(main,header);idle(td).click();assert(select(td));assert(inside(find(td,'Save'),td));escape(td);}
  // Replaced/disappeared targets retain disabled drafts, never attach them to a new row.
  idle(timeframe).click();change(select(timeframe),'5m');idle(pattern).click();change(select(pattern),'channel');const orphanSelect=select(timeframe),orphanPattern=select(pattern),count=calls.length;
  snapshot={...snapshot,progress_revision:snapshot.progress_revision+1,items:[{...row,type:'Position',id:'replacement',classification_target:'new-target'}]};await hooks.refresh('progress');
  assert.strictEqual(select(timeframe),orphanSelect);assert(orphanSelect.disabled);assert(find(timeframe,'Save').disabled);assert(timeframe.textContent.includes('no longer available'));assert(!find(action,'Cancel'));
  await find(timeframe,'Save').click();assert.strictEqual(calls.length,count);
  const replacement=tbody.children.find(tr=>tr!==main);assert.strictEqual(replacement.children.length,headers.length);assert(!select(replacement));assert.strictEqual(idle(cell(replacement,'Timeframe')).textContent,'1H');
  snapshot={...snapshot,items:[{...row,id:'unlinked',classification_target:null,classification_unavailable:'No exact calculator linkage'}]};await hooks.refresh('progress');
  const unlinked=tbody.children.find(tr=>idle(cell(tr,'Timeframe'))?.title==='No exact calculator linkage');assert(unlinked);
  for(const header of Object.keys(mapping)){assert(idle(cell(unlinked,header)).disabled);idle(cell(unlinked,header)).click();assert(!select(cell(unlinked,header)));}
  find(timeframe,'Cancel').click();assert.strictEqual(select(pattern),orphanPattern);find(pattern,'Cancel').click();assert(!tbody.children.includes(main));
  for(const account of ['demo','live'])for(const kind of ['market','limit']){
    const cid=account+'-'+kind;
    row={...row,broker:'Pepperstone',account,category:'forex',instrument:'EURUSD',type:kind==='market'?'Market plan':'Limit plan',order_type:kind,
      id:`pepperstone-local:${account}:${cid}`,calculation_context_id:cid,local_tracking:true,status:kind==='limit'?'Pending limit; execution unverified':'Awaiting MT5 fill price',
      classification_target:'pepperstone-local-classification:'+cid,classification_target_kind:'pepperstone_local',classification_version:0,
      classification_capabilities:Object.fromEntries(Object.values(mapping).map(k=>[k,!['is_test_trade','webhook_classification'].includes(k)])),
      classification_values:{timeframe:'1m',setup:'Pullback',pattern:'channel',ema:'9',vwap:'No',aths_atls:'All-Time Low',round_number:'No'}};
    snapshot={...snapshot,items:[row],progress_revision:snapshot.progress_revision+1};await hooks.refresh('progress');
    let tr=tbody.children[0];assert(!find(cell(tr,'Action'),'Close'));assert(!find(cell(tr,'Action'),'Cancel'));
    for(const [header,value] of Object.entries({Timeframe:'5m',Setup:'Breakout',Pattern:'range',EMA:'20',VWAP:'Yes','ATH / ATL':'All-Time High','Round Number':'Yes'})){
      const td=cell(tr,header);assert(!idle(td).disabled);const beforeCancel=calls.length,previous=idle(td).textContent;
      idle(td).click();change(select(td),value);find(td,'Cancel').click();assert.strictEqual(calls.length,beforeCancel);assert.strictEqual(idle(td).textContent,previous);
      idle(td).click();change(select(td),value);mode='hold';const save=find(td,'Save').click();await flush();assert(!td.textContent.includes('Saved'));find(td,'Save').click();assert.strictEqual(calls.length,beforeCancel+1);release();await save;mode='success';assert(td.textContent.includes('Saved'));
      await hooks.refresh('progress');tr=tbody.children[0];assert(!select(cell(tr,header)));
    }
    assert(idle(cell(tr,'Test')).disabled);assert(idle(cell(tr,'Webhook classification')).disabled);
    const tf=cell(tr,'Timeframe');idle(tf).click();change(select(tf),'15m');mode='wrongack';await find(tf,'Save').click();assert(select(tf));assert(tf.textContent.includes('acknowledgement'));assert(!tf.textContent.includes('Saved'));find(tf,'Cancel').click();mode='success';await hooks.refresh('progress');
    idle(tf).click();change(select(tf),'30m');mode='badversion';await find(tf,'Save').click();assert(select(tf));assert(tf.textContent.includes('acknowledgement'));assert(!tf.textContent.includes('Saved'));find(tf,'Cancel').click();mode='success';
    // A full page refresh recreates the renderer from durable server values.
    const persisted=JSON.parse(JSON.stringify(row));hooks.render([],[],[]);hooks.render([persisted],[],[]);assert.strictEqual(idle(cell(tbody.children[0],'Timeframe')).textContent,'30MIN');
  }
  assert(calls.every(call=>call.url==='/api/open-orders/classification'));console.log('classification cell assertions passed');
})().catch(error=>{console.error(error);process.exitCode=1;});
'''
    result = subprocess.run([node, "-e", harness, str(ROOT / "render/static/open_orders.js"), json.dumps(headers)], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert "classification cell assertions passed" in result.stdout



def _price_edit_fixture(monkeypatch, tmp_path, *, position=False, side="Buy", idx=0, tiny=False, native_order=False):
    """All amendment IO is synthetic; reservations are confined to this test."""
    import copy
    service = master_service
    monkeypatch.setattr(service, "APP_PROFILE", "local")
    monkeypatch.setattr(service, "_PRICE_OPERATIONS_PATH", tmp_path / "amendments.json")
    monkeypatch.setattr(service, "_PRICE_TARGETS", {})
    monkeypatch.setattr(service, "_PRICE_CONFIRMED", {})
    monkeypatch.setattr(service, "_PRICE_LOCKS", {})
    monkeypatch.setattr(service, "_BYBIT_INSTRUMENT_CACHE", {})
    monkeypatch.setattr(service, "resolve_bybit_credentials_for", lambda account:
        (account, "mock-key", "mock-secret", "https://bybit.fixture", "fixture"))
    tiny = tiny or native_order
    raw = dict(symbol="QUSDT" if tiny else "BTCUSDT", side=side, positionIdx=idx,
        orderId="exact-order", orderLinkId="accepted-link", createdTime="1000", seq="800",
        price="0.10191" if tiny else "80000", avgPrice="80000", size="2", qty="2",
        takeProfit="0.12111" if tiny else ("81500" if side == "Buy" else "78000"),
        stopLoss="0.0944" if tiny else ("79000" if side == "Buy" else "81000"),
        orderStatus="New", orderType="Limit", reduceOnly=False, closeOnTrigger=False,
        stopOrderType="", triggerPrice="0", tpslMode="Full", tpOrderType="Market", slOrderType="Market",
        tpTriggerBy="MarkPrice", slTriggerBy="IndexPrice", trailingStop="0")
    if native_order:
        # Supplied brief's accepted order facts; timestamp/ticker/cursor are
        # synthetic. Optional order-type keys are absent in the documented schema.
        raw.update(orderId="7cddbc9e-2d62-440e-8acb-284a7d894211",
                   orderLinkId="89bd01519d6a43659bfc6426d7a5fc39",
                   price="0.09243", stopLoss="0.08492", takeProfit="0.10778", qty="400",
                   timeInForce="GTC", tpTriggerBy="LastPrice", slTriggerBy="LastPrice")
        for key in ("tpOrderType", "slOrderType", "seq", "size", "avgPrice", "trailingStop"):
            raw.pop(key, None)
    row = dict(broker="Bybit", account="demo", category="linear", instrument=raw["symbol"], side=side,
        type="Position" if position else "Order", id=idx if position else raw["orderId"], position_idx=idx,
        _price_broker=copy.deepcopy(raw), _price_read_started=1,
        _price_distance_unit="0.00001" if tiny else "0.1",
        order_price=raw["price"], entry_price=raw["avgPrice"] if position else None,
        stop_loss=raw["stopLoss"], take_profit=raw["takeProfit"],
        planned_entry_price=raw["price"], planned_stop_price=raw["stopLoss"], planned_target_price=raw["takeProfit"],
        stop_loss_ticks="751", risk_reward="2.5", calculation_context_id="original-plan")
    service._enrich_price_edit(row)
    state = {"raw": raw, "row": row, "writes": [], "reads": [], "markets": [], "mode": "immediate", "exists": True}

    async def get(**kwargs):
        state["reads"].append(copy.deepcopy(kwargs))
        assert kwargs["base_url"] == "https://bybit.fixture"
        params = kwargs["params"]
        assert params["category"] == state["row"]["category"] and params["symbol"] == raw["symbol"]
        if params.get("orderFilter") == "StopOrder":
            orders = []
            for field, kind, trigger in (("takeProfit", "TakeProfit", "tpTriggerBy"), ("stopLoss", "StopLoss", "slTriggerBy")):
                if raw[field] != "0":
                    orders.append(dict(symbol=raw["symbol"], positionIdx=idx, stopOrderType=kind,
                        orderType=state.get("protection_type", "Market"), qty=raw["size"], triggerPrice=raw[field], triggerBy=raw[trigger]))
            return {"retCode": 0, "result": {"category": params["category"], "list": orders, "nextPageCursor": ""}}
        if not position:
            assert params["orderId"] == state["row"]["id"]
        if "response" in state:
            return copy.deepcopy(state["response"])
        return {"retCode": 0, "retMsg": "OK", "result": {"category": state["row"]["category"],
                "nextPageCursor": "synthetic-nonempty-cursor" if native_order else "",
                "list": [copy.deepcopy(raw)] if state["exists"] else []}}

    async def market(base, path, params, **kwargs):
        state["markets"].append((path, dict(params)))
        assert params == {"category": state["row"]["category"], "symbol": raw["symbol"]}
        if path == "/v5/market/instruments-info":
            return {"result": {"list": [{"symbol": raw["symbol"], "priceFilter": {"tickSize": state.get("increment", "0.00001" if tiny else "0.1")}}]}}
        assert path == "/v5/market/tickers"
        return {"result": {"list": [dict(symbol=raw["symbol"], lastPrice="0.13578" if tiny else "80500", markPrice="80500", indexPrice="80500")]}}

    async def post(**kwargs):
        state["writes"].append(copy.deepcopy(kwargs))
        body = kwargs["body"]
        reserved = list(service._price_operations().values())[-1]
        assert reserved["expected"]  # Intended set is durable before mutation.
        assert kwargs["path"] in {"/v5/order/amend", "/v5/position/trading-stop"}
        if state["mode"] == "reject":
            raise service.BybitSignedAPIError(path=kwargs["path"], ret_code=10001, ret_msg="synthetic rejection", recv_window="5000", http_status=200, response_body={})
        if state["mode"] in {"immediate", "lost"}:
            for field in ("price", "stopLoss", "takeProfit"):
                if field in body:
                    raw[field] = body[field]
        if state["mode"] in {"timeout", "lost"}:
            raise service.httpx.ReadTimeout("synthetic lost response")
        return {"retCode": 0}

    monkeypatch.setattr(service, "_bybit_signed_get", get)
    monkeypatch.setattr(service, "_bybit_signed_post", post)
    monkeypatch.setattr(service, "_bybit_market_get_async", market)
    def request(field, value, mode="price", op=None):
        return dict(operation_id=op or "operation_" + str(len(state["writes"])) + "_" + field + "_test",
            target=state["row"]["price_edit"]["target"], field=field, mode=mode, value=value,
            base={**service._price_levels(raw, position), "unit": state["row"]["price_edit"]["unit"]})
    state["request"] = request
    return service, state


def test_bybit_order_price_edits_amend_only_selected_levels(monkeypatch, tmp_path):
    import copy
    async def exercise():
        service, state = _price_edit_fixture(monkeypatch, tmp_path)
        original = copy.deepcopy(state["row"])
        for field, value, key in (("take_profit", "82000", "takeProfit"), ("stop_loss", "79500", "stopLoss"), ("entry", "79900", "price")):
            before = copy.deepcopy(state["raw"])
            result = await service.amend_open_order(state["request"](field, value))
            assert result["status"] == "confirmed"
            change = {key: value} if field != "entry" else {"price": "79900", "stopLoss": "79400", "takeProfit": "81900"}
            assert state["writes"][-1]["body"] == {"category": "linear", "symbol": "BTCUSDT", "orderId": "exact-order", **change}
            assert state["writes"][-1]["path"] == "/v5/order/amend"
            assert state["raw"] == {**before, **change}
            assert result["item"]["price_edit"]["ticks"]["take_profit"] == "20000"
            for historical in ("planned_entry_price", "planned_stop_price", "planned_target_price", "stop_loss_ticks", "risk_reward", "calculation_context_id"):
                assert result["item"][historical] == original[historical]
        assert all(read["path"] == "/v5/order/realtime" for read in state["reads"])
        # The literal QUSDT pending target stays below today's LastPrice: URGENT 1.
        with monkeypatch.context() as patch:
            small, data = _price_edit_fixture(patch, tmp_path / "tiny", tiny=True)
            data["request"]  # create its private directory before durable writes
            small._PRICE_OPERATIONS_PATH.parent.mkdir()
            result = await small.amend_open_order(data["request"]("take_profit", "1920", "ticks"))
            assert result["status"] == "confirmed"
            assert result["item"]["take_profit"] == "0.12111"
            # Equal value is a read-only no-op, not a broker amendment.
            assert not data["writes"]
            result = await small.amend_open_order(data["request"]("take_profit", "1930", "ticks", "tiny_new_target_001"))
            assert data["writes"][-1]["body"] == {"category": "linear", "symbol": "QUSDT", "orderId": "exact-order", "takeProfit": "0.12121"}
            assert result["status"] == "confirmed" and data["raw"]["stopLoss"] == "0.0944"
        with monkeypatch.context() as patch:
            sell, data = _price_edit_fixture(patch, tmp_path / "sell", side="Sell")
            sell._PRICE_OPERATIONS_PATH.parent.mkdir()
            await sell.amend_open_order(data["request"]("take_profit", "15000", "ticks"))
            assert data["writes"][-1]["body"]["takeProfit"] == "78500"
            await sell.amend_open_order(data["request"]("stop_loss", "5000", "ticks"))
            assert data["writes"][-1]["body"]["stopLoss"] == "80500"
        with monkeypatch.context() as patch:
            service, data = _price_edit_fixture(patch, tmp_path / "native", native_order=True)
            service._PRICE_OPERATIONS_PATH.parent.mkdir()
            original = copy.deepcopy(data["row"])
            raw_before = copy.deepcopy(data["raw"])
            request = data["request"]("entry", "0.09143", op="reported_qusdt_entry_001")
            normal = {"retCode": 0, "retMsg": "OK", "result": {"category": "linear",
                      "list": [raw_before], "nextPageCursor": "synthetic-nonempty-cursor"}}
            invalid = [None, [], {"retCode": 10001}, {"retCode": 0, "result": []}]
            for value in (None, {}, [None], [], [{**raw_before, "orderId": "different-order"}],
                          [raw_before, raw_before], [{**raw_before, "symbol": "BTCUSDT"}],
                          [{**raw_before, "side": "Sell"}], [{**raw_before, "orderStatus": "Filled"}],
                          [{**raw_before, "createdTime": "new-lifecycle"}],
                          [{k: v for k, v in raw_before.items() if k != "price"}],
                          [{**raw_before, "stopLoss": "NaN"}],
                          [{**raw_before, "tpslMode": "Partial"}],
                          [{**raw_before, "tpOrderType": "Limit"}],
                          [{**raw_before, "tpLimitPrice": "0.11"}]):
                invalid.append({**normal, "result": {**normal["result"], "list": value}})
            invalid.append({**normal, "result": {**normal["result"], "category": "inverse"}})
            for response in invalid:
                data["response"] = response
                with pytest.raises(service.HTTPException) as exc:
                    await service.amend_open_order(request)
                assert exc.value.status_code == 409
                assert not data["writes"] and not service._PRICE_OPERATIONS_PATH.exists()
            del data["response"]
            with pytest.raises(service.HTTPException):
                await service.amend_open_order({**request, "base": {**request["base"], "entry": "0.09343"}})
            with patch.context() as account_patch:
                account_patch.setattr(service, "resolve_bybit_credentials_for", lambda account:
                    ("live", "key", "secret", "https://bybit.fixture", "fixture"))
                with pytest.raises(service.HTTPException):
                    await service.amend_open_order(request)
            assert not data["writes"]
            result = await service.amend_open_order(request)
            assert result["status"] == "confirmed"
            assert len(data["writes"]) == 1
            assert data["writes"][0]["path"] == "/v5/order/amend"
            assert data["writes"][0]["body"] == {"category": "linear", "symbol": "QUSDT",
                "orderId": "7cddbc9e-2d62-440e-8acb-284a7d894211", "price": "0.09143",
                "stopLoss": "0.08392", "takeProfit": "0.10678"}
            assert data["raw"] == {**raw_before, "price": "0.09143", "stopLoss": "0.08392", "takeProfit": "0.10678"}
            assert result["item"]["order_price"] == "0.09143"
            for field in ("planned_entry_price", "planned_stop_price", "planned_target_price", "stop_loss_ticks", "risk_reward", "calculation_context_id"):
                assert result["item"][field] == original[field]
            assert all(read["params"]["orderId"] == raw_before["orderId"] for read in data["reads"])
            # Same ID reconciles without replay even with a nonempty cursor.
            assert (await service.amend_open_order(request))["status"] == "confirmed"
            assert len(data["writes"]) == 1
        # Translation uses current manually amended prices on a non-unit grid,
        # without needing a resolved distance unit. Both sides move by SAME delta.
        for side in ("Buy", "Sell"):
            for movement in ("up", "down"):
                tag = side + movement
                with monkeypatch.context() as patch:
                    service, data = _price_edit_fixture(patch, tmp_path / tag, side=side)
                    service._PRICE_OPERATIONS_PATH.parent.mkdir()
                    data["increment"] = "0.25"
                    data["row"]["price_edit"]["unit"] = None
                    raw = data["raw"]
                    raw.update(price="80000" if side == "Buy" else "81000",
                               stopLoss="79325" if side == "Buy" else "82125",
                               takeProfit="82375" if side == "Buy" else "79250")
                    before = copy.deepcopy(raw)
                    delta = service.Decimal("50" if movement == "up" else "-50")
                    entry = service.Decimal(raw["price"]) + delta
                    result = await service.amend_open_order(data["request"]("entry", str(entry)))
                    assert result["status"] == "confirmed" and len(data["writes"]) == 1
                    body = data["writes"][0]["body"]
                    assert set(body) == {"category", "symbol", "orderId", "price", "stopLoss", "takeProfit"}
                    assert body["orderId"] == "exact-order" and body["price"] == str(entry)
                    assert service.Decimal(body["stopLoss"]) == service.Decimal(before["stopLoss"]) + delta
                    assert service.Decimal(body["takeProfit"]) == service.Decimal(before["takeProfit"]) + delta
                    for field in ("stopLoss", "takeProfit"):
                        assert service.Decimal(raw[field]) - entry == service.Decimal(before[field]) - service.Decimal(before["price"])
                    assert raw["qty"] == "2" and raw["tpTriggerBy"] == before["tpTriggerBy"] and raw["slTriggerBy"] == before["slTriggerBy"]
                    assert result["item"]["planned_stop_price"] != raw["stopLoss"]
                    await service.amend_open_order(data["request"]("entry", str(entry), op="unchanged_entry_after_" + tag))
                    assert len(data["writes"]) == 1
        for absent in (("stopLoss",), ("takeProfit",), ("stopLoss", "takeProfit")):
            with monkeypatch.context() as patch:
                service, data = _price_edit_fixture(patch, tmp_path / ("absent_" + "_".join(absent)), native_order=True)
                service._PRICE_OPERATIONS_PATH.parent.mkdir()
                for field in absent:
                    data["raw"][field] = "0"
                request = data["request"]("entry", "0.09143")
                for field in ("entry", "stop_loss", "take_profit"):
                    with pytest.raises(service.HTTPException):
                        await service.amend_open_order({**request, "base": {**request["base"], field: "0.2"}})
                with pytest.raises(service.HTTPException):
                    await service.amend_open_order({**request, "value": "0.091431"})
                if "stopLoss" not in absent:
                    # Positive entry but translated existing stop would be negative.
                    with pytest.raises(service.HTTPException):
                        await service.amend_open_order({**request, "value": "0.001"})
                    data["raw"]["stopLoss"] = "0.084925"
                    with pytest.raises(service.HTTPException):
                        await service.amend_open_order(data["request"]("entry", "0.09143"))
                    data["raw"]["stopLoss"] = "0.08492"
                assert not data["writes"] and not service._PRICE_OPERATIONS_PATH.exists()
                result = await service.amend_open_order(request)
                assert result["status"] == "confirmed" and len(data["writes"]) == 1
                body = data["writes"][0]["body"]
                for field in absent:
                    assert field not in body and data["raw"][field] == "0"
                assert body["price"] == "0.09143" and data["raw"]["qty"] == "400"
    asyncio.run(exercise())


def test_bybit_position_price_edits_preserve_hedge_side_and_protection(monkeypatch, tmp_path):
    async def exercise():
        for idx, side in ((0, "Buy"), (1, "Buy"), (2, "Sell")):
            with monkeypatch.context() as patch:
                service, state = _price_edit_fixture(patch, tmp_path / str(idx), position=True, side=side, idx=idx)
                service._PRICE_OPERATIONS_PATH.parent.mkdir()
                # Long stop in profit is valid below IndexPrice, despite entry 80000.
                value = "80200" if side == "Buy" else "81200"
                result = await service.amend_open_order(state["request"]("stop_loss", value))
                assert result["status"] == "confirmed"
                if side == "Buy":
                    assert state["writes"][-1]["body"] == {"category": "linear", "symbol": "BTCUSDT", "positionIdx": idx,
                        "tpslMode": "Full", "stopLoss": "80200", "slTriggerBy": "IndexPrice"}
                    assert result["item"]["price_edit"]["ticks"]["stop_loss"] == "-2000"
                target = "82000" if side == "Buy" else "77500"
                before = state["raw"]["stopLoss"]
                await service.amend_open_order(state["request"]("take_profit", target))
                assert state["raw"]["stopLoss"] == before
                assert "entry" not in state["row"]["price_edit"]["fields"]
                with pytest.raises(service.HTTPException, match="") as exc:
                    await service.amend_open_order(state["request"]("entry", "79000"))
                assert exc.value.status_code == 400
                # Unsupported protection is rejected on a fresh conditional read.
                state["protection_type"] = "Limit"
                count = len(state["writes"])
                with pytest.raises(service.HTTPException) as exc:
                    await service.amend_open_order(state["request"]("stop_loss", "80100" if side == "Buy" else "81100"))
                assert "read-only" in exc.value.detail and len(state["writes"]) == count
                for config in ({"tpslMode": "Partial"}, {"trailingStop": "10"}, {"tpOrderType": "Limit"}):
                    assert service._price_reason(state["row"], {**state["raw"], **config})
    asyncio.run(exercise())


def test_price_edit_validation_reconciles_unknown_results_without_duplicate_writes(monkeypatch, tmp_path):
    import copy
    async def exercise():
        service, state = _price_edit_fixture(monkeypatch, tmp_path)
        for value in ("", "0", "-1", "NaN", "Infinity", "82000.01"):
            with pytest.raises(service.HTTPException):
                await service.amend_open_order(state["request"]("take_profit", value))
            assert not state["writes"]
        base = state["request"]("take_profit", "82000")
        for change in ({"target": "unknown"}, {"base": {**base["base"], "entry": "79900"}}, {"host": "https://evil"}):
            with pytest.raises(service.HTTPException):
                await service.amend_open_order({**base, **change})
        state["row"]["price_edit"]["unit"] = None
        service._PRICE_TARGETS[base["target"]]["price_edit"]["unit"] = None
        with pytest.raises(service.HTTPException):
            await service.amend_open_order(state["request"]("take_profit", "10", "ticks"))
        state["row"]["price_edit"]["unit"] = "0.1"
        for key, value in (("orderStatus", "Filled"), ("createdTime", "new-cycle"), ("side", "Sell")):
            before = state["raw"][key];state["raw"][key] = value
            with pytest.raises(service.HTTPException):
                await service.amend_open_order(base)
            state["raw"][key] = before
        state["exists"] = False
        with pytest.raises(service.HTTPException):
            await service.amend_open_order(base)
        state["exists"] = True
        with monkeypatch.context() as patch:
            patch.setattr(service, "APP_PROFILE", "render")
            for handler in (service.amend_open_order, service.open_order_amend_status):
                with pytest.raises(service.HTTPException) as exc:
                    await handler(base)
                assert exc.value.status_code == 403
        with monkeypatch.context() as patch:
            patch.setattr(service, "resolve_bybit_credentials_for", lambda account: ("live", "key", "secret", "fixture", "fixture"))
            with pytest.raises(service.HTTPException):
                await service.amend_open_order(base)
        assert not state["writes"]
        state["mode"] = "delay"
        pending = await service.amend_open_order(base)
        assert pending["status"] == "pending" and "Saved" not in pending["message"]
        await service.amend_open_order(base)
        assert len(state["writes"]) == 1
        with pytest.raises(service.HTTPException):
            await service.amend_open_order({**base, "value": "83000"})
        with pytest.raises(service.HTTPException):
            await service.amend_open_order({**base, "operation_id": "another_operation_001"})
        state["raw"]["takeProfit"] = "82000"
        confirmed = await service.open_order_amend_status({"operation_id": base["operation_id"]})
        assert confirmed["status"] == "confirmed" and len(state["writes"]) == 1
        # Old in-flight publications cannot undo confirmed broker evidence.
        old = copy.deepcopy(state["row"])
        service._enrich_price_edit(old)
        assert old["take_profit"] == "82000"
        later = dict(old, _price_read_started=service.time.monotonic()+1,
                     _price_broker={**old["_price_broker"], "takeProfit": "82500"})
        service._enrich_price_edit(later)
        assert later["price_edit"]["levels"]["take_profit"] == "82500"
        # Unknown survives an application restart: journal reload, no replay.
        state["mode"] = "timeout"
        request = state["request"]("stop_loss", "79500")
        unknown = await service.amend_open_order(request)
        assert unknown["status"] == "unknown"
        service._PRICE_TARGETS.clear();service._PRICE_LOCKS.clear()
        again = await service.amend_open_order(request)
        assert again["status"] == "unknown" and len(state["writes"]) == 2
        state["raw"]["stopLoss"] = "79500"
        assert (await service.open_order_amend_status({"operation_id": request["operation_id"]}))["status"] == "confirmed"
        # A lost acknowledgement with already-visible evidence confirms once.
        state["row"] = service._enrich_price_edit({**state["row"], "_price_broker": copy.deepcopy(state["raw"])})
        state["mode"] = "lost"
        lost = await service.amend_open_order(state["request"]("take_profit", "83000", op="lost_acknowledgement_001"))
        assert lost["status"] == "confirmed" and len(state["writes"]) == 3
        state["mode"] = "reject"
        rejected = await service.amend_open_order(state["request"]("stop_loss", "79600", op="explicit_rejection_001"))
        assert rejected["status"] == "rejected" and "synthetic rejection" in rejected["message"]
        for outcome in ("delay", "timeout"):
            with monkeypatch.context() as patch:
                service, data = _price_edit_fixture(patch, tmp_path / outcome, native_order=True)
                service._PRICE_OPERATIONS_PATH.parent.mkdir()
                data["mode"] = outcome
                request = data["request"]("entry", "0.09143")
                result = await service.amend_open_order(request)
                assert result["status"] == ("pending" if outcome == "delay" else "unknown")
                recorded = service._price_operations()[request["operation_id"]]
                assert recorded["expected"] == {"entry": "0.09143", "stop_loss": "0.08392", "take_profit": "0.10678"}
                data["raw"]["price"] = "0.09143"
                service._PRICE_TARGETS.clear();service._PRICE_LOCKS.clear();service._PRICE_CONFIRMED.clear()
                result = await service.amend_open_order(request)  # restart: read-only
                assert result["status"] != "confirmed" and "item" not in result and not service._PRICE_CONFIRMED
                with pytest.raises(service.HTTPException):
                    await service.amend_open_order({**request, "value": "0.09043"})
                # Reissue a valid server identity to prove another ID stays blocked.
                data["row"] = service._enrich_price_edit({**data["row"], "_price_broker": copy.deepcopy(data["raw"])})
                with pytest.raises(service.HTTPException):
                    await service.amend_open_order(data["request"]("entry", "0.09043", op="different_entry_operation_001"))
                data["raw"]["stopLoss"] = "0.08392"
                result = await service.open_order_amend_status({"operation_id": request["operation_id"]})
                assert result["status"] != "confirmed" and "item" not in result and not service._PRICE_CONFIRMED
                data["raw"]["takeProfit"] = "0.10678"
                result = await service.open_order_amend_status({"operation_id": request["operation_id"]})
                assert result["status"] == "confirmed" and len(data["writes"]) == 1
                assert result["item"]["price_edit"]["levels"] == recorded["expected"]
                assert service._price_operations()[request["operation_id"]]["expected"] == recorded["expected"]
                # An older snapshot cannot restore either companion after confirmation.
                old = copy.deepcopy(recorded["row"])
                service._enrich_price_edit(old)
                assert (old["order_price"], old["stop_loss"], old["take_profit"]) == ("0.09143", "0.08392", "0.10678")
        with monkeypatch.context() as patch:
            service, data = _price_edit_fixture(patch, tmp_path / "legacy", native_order=True)
            service._PRICE_OPERATIONS_PATH.parent.mkdir()
            request = data["request"]("entry", "0.09143", op="legacy_entry_only_operation")
            legacy = {"operation_id": request["operation_id"], "request": json.dumps(request, sort_keys=True, separators=(",", ":")),
                      "row": copy.deepcopy(data["row"]), "field": "entry", "price": "0.09143", "status": "unknown", "message": "old operation"}
            service._price_store(legacy)
            data["raw"]["price"] = "0.09143"
            result = await service.amend_open_order(request)
            assert result["status"] == "confirmed" and not data["writes"]
            assert result["item"]["stop_loss"] == "0.08492" and result["item"]["take_profit"] == "0.10778"
            assert "expected" not in service._price_operations()[request["operation_id"]]
    asyncio.run(exercise())



def test_open_orders_price_cells_edit_save_and_preserve_drafts():
    node = shutil.which("node")
    assert node
    headers = re.findall(r"<th>(.*?)</th>", master_service.OPEN_ORDERS_TEMPLATE)
    harness = r"""
const fs=require('fs'),vm=require('vm'),assert=require('assert');
class Element {
  constructor(tag=''){this.tag=tag;this.children=[];this.parentNode=null;this.style={};this._text='';this.handlers={};this.dataset={};this.disabled=false;this.value='';this.hidden=false;}
  set textContent(value){this.innerHTML='';this._text=String(value);}
  get textContent(){return this._text+this.children.map(child=>child.textContent).join('');}
  set innerHTML(value){for(const child of this.children)child.parentNode=null;this.children=[];this._text=String(value);}
  appendChild(child){this.insertBefore(child,null);return child;}
  insertBefore(child,before){if(child===before)return;if(child.parentNode)child.remove();const i=before?this.children.indexOf(before):this.children.length;assert(i>=0);this.children.splice(i,0,child);child.parentNode=this;}
  remove(){if(this.parentNode){const p=this.parentNode;p.children.splice(p.children.indexOf(this),1);this.parentNode=null;}}
  addEventListener(event,fn){this.handlers[event]=fn;}
  setAttribute(k,v){this[k]=v;}
  querySelector(){return null;}
  click(){return this.disabled?undefined:this.handlers.click?.();}
  focus(){document.activeElement=this;}
  setSelectionRange(start,end){if(this.tag!=='input'||this.type!=='text')throw new Error('Selection requires text-backed input');this.selectionStart=start;this.selectionEnd=end;}
  select(){this.setSelectionRange(0,this.value.length);}
}

const tbody=new Element('tbody'),table=new Element('table');table.querySelector=()=>tbody;
const elements={'open-orders-table':table};for(const id of ['open-orders-status','open-orders-empty','refresh-btn','open-orders-errors','open-orders-warnings'])elements[id]=new Element();
const headers=JSON.parse(process.argv[2]);
const walk=node=>[node,...node.children.flatMap(walk)];const find=(root,text)=>walk(root).find(e=>e.tag==='button'&&e.textContent===text);
const select=cell=>walk(cell).find(e=>e.tag==='select');const idle=cell=>walk(cell).find(e=>e.className==='classification-value');
const cell=(tr,label)=>tr.children[headers.indexOf(label)];
const change=(el,value)=>{assert(!el.disabled);assert(el.children.some(option=>option.value===value));el.value=value;el.handlers.change();};
const escape=cell=>cell.handlers.keydown({key:'Escape',preventDefault(){}});
const inside=(child,parent)=>walk(parent).includes(child);
global.window={__OPEN_ORDERS_TESTING__:true,addEventListener(){}};
global.document={hidden:true,getElementById:id=>elements[id]||null,createElement:tag=>new Element(tag),addEventListener(){}};
global.BroadcastChannel=undefined;global.setInterval=()=>1;global.clearInterval=()=>{};

const input=td=>walk(td).find(e=>e.tag==='input');
const edit=td=>walk(td).find(e=>e.className==='price-edit');
const enter=(td,value)=>{input(td).value=value;input(td).handlers.input();};
const storage={};window.localStorage={getItem:k=>storage[k]||null,setItem:(k,v)=>{storage[k]=v;}};
let count=0;window.crypto={randomUUID:()=>('operation_browser_'+String(++count).padStart(4,'0'))};
let row={broker:'Bybit',account:'demo',category:'linear',instrument:'BTCUSDT',side:'Buy',type:'Order',id:'order',order_type:'Limit',position_idx:0,
  order_price:'80000',stop_loss:'79000',take_profit:'81500',_price_read_started:1,
  planned_entry_price:'80000',planned_stop_price:'79000',planned_target_price:'81500',stop_loss_ticks:'10000',
  classification_target:'class-target',classification_version:0,classification_values:{timeframe:'1m'},
  price_edit:{target:'price-order-life',fields:['entry','stop_loss','take_profit'],unit:'0.1',ticks:{stop_loss:'10000',take_profit:'15000'},levels:{entry:'80000',stop_loss:'79000',take_profit:'81500'}}};
let snapshot={version:1,progress_revision:1,items:[row],errors:[],warnings:[],core_complete:true};
const publish=changes=>{row={...row,...changes};snapshot={...snapshot,items:[row],progress_revision:snapshot.progress_revision+1};};
const reply=(data,status=200)=>({ok:status===200,status,statusText:'fixture',text:async()=>JSON.stringify(data),json:async()=>data});
const calls=[];let mode='success',savedOperation;
const confirmation=body=>{
  // Independent literal expected sets for the two entry scenarios.
  let levels={...row.price_edit.levels,[body.field]:body.value};
  if(body.field==='entry'){
    if(row.instrument==='QUSDT'){assert.strictEqual(body.value,'0.09143');levels={entry:'0.09143',stop_loss:'0.08392',take_profit:'0.10678'};}
    else{assert.strictEqual(body.value,'79900');levels={entry:'79900',stop_loss:'79400',take_profit:'81900'};}
  }
  publish({price_edit:{...row.price_edit,levels},order_price:levels.entry,stop_loss:levels.stop_loss,take_profit:levels.take_profit,_price_read_started:row._price_read_started+1});
  return {status:'confirmed',operation_id:body.operation_id,item:JSON.parse(JSON.stringify(row))};
};
global.fetch=async(url,opts={})=>{
  if(opts.method==='POST'){
    const body=JSON.parse(opts.body);calls.push({url,body});
    if(url==='/api/open-orders/classification'){
      assert.deepStrictEqual(body.changes,{timeframe:'5m'});publish({classification_values:{timeframe:'5m'},classification_version:1});
      return reply({version:1,values:row.classification_values,item:row});
    }
    if(url==='/api/open-orders/amend-status'){
      assert(savedOperation);
      if(mode==='confirmed')return reply(confirmation(savedOperation));
      if(mode==='entryOne')publish({stop_loss:'0.08392',price_edit:{...row.price_edit,levels:{...row.price_edit.levels,stop_loss:'0.08392'}},_price_read_started:row._price_read_started+1});
      return reply({status:mode.startsWith('entry')?'pending':'unknown',message:'Outcome unknown; checking broker'});
    }
    assert.strictEqual(url,'/api/open-orders/amend');assert.strictEqual(body.target,'price-order-life');
    assert.strictEqual(typeof body.value,'string');assert.deepStrictEqual(Object.keys(body).sort(),['base','field','mode','operation_id','target','value']);
    if(mode==='entryPartial'){
      savedOperation=body;publish({order_price:'0.09143',price_edit:{...row.price_edit,levels:{...row.price_edit.levels,entry:'0.09143'}},_price_read_started:row._price_read_started+1});
      return reply({status:'pending',message:'Checking broker...',item:JSON.parse(JSON.stringify(row))});
    }
    if(mode==='lost'){savedOperation=body;throw new Error('lost acknowledgement');}
    return reply(confirmation(body));
  }
  if(url==='/api/open-orders/version')return reply({version:1,progress_revision:snapshot.progress_revision});
  return reply(snapshot);
};
vm.runInThisContext(fs.readFileSync(process.argv[1],'utf8'));
(async()=>{
  const template=JSON.parse(process.argv[3]);
  assert(!template.includes('Price edits change current broker levels only'));
  const hooks=window.__openOrdersTestHooks;await hooks.refresh('progress');
  let main=tbody.children[0];assert.strictEqual(main.children.length,headers.length);
  assert.deepStrictEqual(headers.slice(29,33),['Entry / Order','Current / Trigger','Stop Loss','Take Profit']);
  let tp=cell(main,'Take Profit'),sl=cell(main,'Stop Loss'),entry=cell(main,'Entry / Order'),action=cell(main,'Action');
  assert(edit(tp)&&edit(sl)&&edit(entry));assert(!input(action)&&!find(action,'Save'));assert(find(action,'Cancel'));
  for(const td of [tp,sl,entry]){assert.strictEqual(td.children.length,2);assert(!td.textContent.includes('current ticks'));assert(!td.textContent.includes('Entry anchor'));assert(!walk(td).some(e=>e.title?.includes('Original plan')));}
  // User's QUSDT entry interaction in the same production table/editor.
  const btc=JSON.parse(JSON.stringify(row));
  publish({instrument:'QUSDT',order_price:'0.09243',stop_loss:'0.08492',take_profit:'0.10778',
    price_edit:{...row.price_edit,unit:'0.00001',levels:{entry:'0.09243',stop_loss:'0.08492',take_profit:'0.10778'}}});await hooks.refresh('progress');
  const qrow=tbody.children[0],qe=cell(qrow,'Entry / Order');edit(qe).click();
  assert.strictEqual(input(qe).type,'text');assert.strictEqual(input(qe).inputMode,'decimal');
  assert.strictEqual(input(qe).value,'0.09243');assert.strictEqual(document.activeElement,input(qe));
  assert.strictEqual(input(qe).selectionStart,0);assert.strictEqual(input(qe).selectionEnd,'0.09243'.length);
  assert(!select(qe));assert.deepStrictEqual(qe.children.filter(e=>!e.hidden&&e.textContent!=='').map(e=>e.textContent),['Save','Cancel']);
  assert(find(qe,'Reload').hidden);assert.strictEqual(calls.length,0);
  const qi=input(qe);qi.setSelectionRange(1,4);enter(qe,'0.09143');publish({current_price:'0.12'});await hooks.refresh('progress');
  assert.strictEqual(input(qe),qi);assert.strictEqual(document.activeElement,qi);assert.strictEqual(qi.selectionStart,1);assert.strictEqual(qi.selectionEnd,4);
  find(qe,'Cancel').click();assert.strictEqual(calls.length,0);
  edit(qe).click();assert.strictEqual(input(qe).selectionStart,0);assert.strictEqual(input(qe).selectionEnd,7);
  assert(find(qe,'Save').disabled);enter(qe,'0.09143');assert.strictEqual(calls.length,0);mode='entryPartial';await find(qe,'Save').click();
  assert.strictEqual(calls.length,1);assert.deepStrictEqual([calls[0].body.field,calls[0].body.mode,calls[0].body.value],['entry','price','0.09143']);
  assert(input(qe)&&find(qe,'Save').disabled&&!qe.textContent.includes('Saved'));
  assert.strictEqual(cell(qrow,'Stop Loss').children[0].textContent,'0.08492');assert.strictEqual(cell(qrow,'Take Profit').children[0].textContent,'0.10778');
  await hooks.refresh('progress');assert(input(qe)&&!qe.textContent.includes('Saved'));
  document.hidden=false;mode='entryOne';await hooks.pollVersion();
  assert(input(qe)&&!qe.textContent.includes('Saved'));assert.strictEqual(cell(qrow,'Take Profit').children[0].textContent,'0.10778');
  mode='confirmed';await hooks.pollVersion();document.hidden=true;
  assert(qe.textContent.includes('0.09143')&&qe.textContent.includes('Saved'));
  assert.strictEqual(cell(qrow,'Stop Loss').children[0].textContent,'0.08392');assert.strictEqual(cell(qrow,'Take Profit').children[0].textContent,'0.10678');
  assert.strictEqual(calls.filter(call=>call.url==='/api/open-orders/amend').length,1);
  // Both companion changes invalidate an unsent entry draft without replacing it.
  for(const field of ['stop_loss','take_profit']){
    edit(qe).click();enter(qe,'0.09043');const retained=input(qe);retained.setSelectionRange(2,4);
    const changed=field==='stop_loss'?'0.08382':'0.10688';
    publish({[field]:changed,price_edit:{...row.price_edit,levels:{...row.price_edit.levels,[field]:changed}},_price_read_started:row._price_read_started+1});await hooks.refresh('progress');
    assert.strictEqual(input(qe),retained);assert.strictEqual(retained.value,'0.09043');assert.strictEqual(retained.selectionStart,2);assert.strictEqual(retained.selectionEnd,4);
    assert(find(qe,'Save').disabled&&!find(qe,'Reload').hidden);await find(qe,'Reload').click();find(qe,'Cancel').click();
  }
  assert.strictEqual(calls.filter(call=>call.url==='/api/open-orders/amend').length,1);mode='success';
  publish(btc);await hooks.refresh('progress');main=tbody.children[0];
  calls.length=0;tp=cell(main,'Take Profit');sl=cell(main,'Stop Loss');entry=cell(main,'Entry / Order');action=cell(main,'Action');
  edit(tp).click();assert.strictEqual(input(tp).value,'81500');assert(select(tp));assert(find(tp,'Reload').hidden);assert(!tp.textContent.includes('Entry anchor'));assert(!tp.textContent.includes('+stop'));enter(tp,'82000');
  const focused=input(tp);focused.focus();focused.setSelectionRange(2,4);
  edit(sl).click();enter(sl,'79500');focused.focus();
  publish({current_price:'80600',classification_version:1,classification_values:{timeframe:'1m'}});await hooks.refresh('progress');
  assert.strictEqual(input(tp),focused);assert.strictEqual(document.activeElement,focused);assert.strictEqual(focused.selectionStart,2);assert.strictEqual(focused.selectionEnd,4);
  assert.strictEqual(input(sl).value,'79500');assert.strictEqual(calls.length,0);
  await find(tp,'Save').click();assert(tp.textContent.includes('82000')&&tp.textContent.includes('Saved'));
  assert.strictEqual(input(sl).value,'79500');assert.strictEqual(calls[0].body.field,'take_profit');assert.strictEqual(calls[0].body.value,'82000');
  await find(sl,'Save').click();assert(sl.textContent.includes('79500'));assert(tp.textContent.includes('82000'));assert(entry.textContent.includes('80000'));
  edit(sl).click();enter(sl,'79600');const protectiveDraft=input(sl);
  edit(entry).click();enter(entry,'79900');await find(entry,'Save').click();assert.strictEqual(calls.at(-1).body.field,'entry');
  assert(entry.textContent.includes('79900')&&tp.textContent.includes('81900'));assert.strictEqual(input(sl),protectiveDraft);assert.strictEqual(protectiveDraft.value,'79600');
  assert(find(sl,'Save').disabled&&!find(sl,'Reload').hidden);find(sl,'Cancel').click();assert(sl.textContent.includes('79400'));
  edit(tp).click();assert(find(tp,'Save').disabled);await find(tp,'Save').click();assert.strictEqual(calls.length,3);find(tp,'Cancel').click();
  edit(sl).click();change(select(sl),'ticks');enter(sl,'4500');assert.strictEqual(calls.length,3);escape(sl);assert(!input(sl));
  // Classification continues using its own handler and stays inside its cell.
  edit(entry).click();enter(entry,'79850');const classificationDraft=input(entry);classificationDraft.setSelectionRange(1,3);
  const tf=cell(main,'Timeframe');idle(tf).click();change(select(tf),'5m');classificationDraft.focus();await find(tf,'Save').click();
  assert.strictEqual(calls.at(-1).url,'/api/open-orders/classification');assert.strictEqual(input(entry),classificationDraft);assert.strictEqual(document.activeElement,classificationDraft);assert.strictEqual(classificationDraft.selectionStart,1);assert.strictEqual(classificationDraft.selectionEnd,3);find(entry,'Cancel').click();
  // A lost response locks the draft. Polls reconcile; they never submit again.
  edit(tp).click();enter(tp,'83000');mode='lost';await find(tp,'Save').click();
  assert(find(tp,'Save').disabled&&find(tp,'Cancel').disabled);assert(!tp.textContent.includes('Saved'));assert(tp.textContent.includes('unknown'));
  const submissions=calls.filter(c=>c.url==='/api/open-orders/amend').length;
  document.hidden=false;mode='pending';await hooks.pollVersion();
  assert.strictEqual(calls.filter(c=>c.url==='/api/open-orders/amend').length,submissions);assert(input(tp));
  mode='confirmed';await hooks.pollVersion();assert(tp.textContent.includes('83000')&&tp.textContent.includes('Saved'));
  assert.strictEqual(calls.filter(c=>c.url==='/api/open-orders/amend').length,submissions);document.hidden=true;
  // A stale snapshot cannot overwrite a newer confirmation.
  const fresh=JSON.parse(JSON.stringify(row));publish({_price_read_started:1,take_profit:'81500',price_edit:{...row.price_edit,levels:{...row.price_edit.levels,take_profit:'81500'}}});
  await hooks.refresh('progress');assert(tp.textContent.includes('83000'));publish(fresh);await hooks.refresh('progress');
  edit(sl).click();enter(sl,'79600');publish({_price_read_started:100,price_edit:{...row.price_edit,levels:{...row.price_edit.levels,entry:'79800'}}});await hooks.refresh('progress');
  assert(input(sl).value==='79600'&&find(sl,'Save').disabled&&find(sl,'Reload'));await find(sl,'Reload').click();assert.strictEqual(input(sl).value,'79400');
  // Replacement rows retain old drafts but have no authority over the new row.
  publish({type:'Position',id:0,price_edit:{...row.price_edit,target:'position-new-cycle',fields:['stop_loss','take_profit']}});await hooks.refresh('progress');
  const replacement=tbody.children.find(tr=>tr!==main);assert(replacement);assert(!edit(cell(replacement,'Entry / Order')));assert(input(sl)&&find(sl,'Save').disabled);
  assert.strictEqual(cell(replacement,'Planned Target').textContent,'81500');
  console.log('price cell assertions passed');
})().catch(err=>{console.error(err);process.exitCode=1;});
"""
    result = subprocess.run([node, "-e", harness, str(ROOT / "render/static/open_orders.js"), json.dumps(headers), json.dumps(master_service.OPEN_ORDERS_TEMPLATE)], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "price cell assertions passed" in result.stdout


def test_price_edit_reload_retains_intent_and_resolves_row_readiness():
    node = shutil.which("node") or r"C:\Program Files\nodejs\node.exe"
    headers = re.findall(r"<th>(.*?)</th>", master_service.OPEN_ORDERS_TEMPLATE)
    harness = r"""
const fs=require('fs'),vm=require('vm'),assert=require('assert');
class Element {
  constructor(tag=''){this.tag=tag;this.children=[];this.parentNode=null;this.style={};this._text='';this.handlers={};this.dataset={};this.disabled=false;this.value='';this.hidden=false;}
  set textContent(value){this.innerHTML='';this._text=String(value);}
  get textContent(){return this._text+this.children.map(child=>child.textContent).join('');}
  set innerHTML(value){for(const child of this.children)child.parentNode=null;this.children=[];this._text=String(value);}
  appendChild(child){this.insertBefore(child,null);return child;}
  insertBefore(child,before){if(child===before)return;if(child.parentNode)child.remove();const i=before?this.children.indexOf(before):this.children.length;assert(i>=0);this.children.splice(i,0,child);child.parentNode=this;}
  remove(){if(this.parentNode){const p=this.parentNode;p.children.splice(p.children.indexOf(this),1);this.parentNode=null;}}
  addEventListener(event,fn){this.handlers[event]=fn;}
  setAttribute(k,v){this[k]=v;}
  querySelector(){return null;}
  click(){return this.disabled?undefined:this.handlers.click?.();}
  focus(){document.activeElement=this;}
  setSelectionRange(start,end){if(this.tag!=='input'||this.type!=='text')throw new Error('Selection requires text-backed input');this.selectionStart=start;this.selectionEnd=end;}
  select(){this.setSelectionRange(0,this.value.length);}
}

const tbody=new Element('tbody'),table=new Element('table');table.querySelector=()=>tbody;
const elements={'open-orders-table':table};for(const id of ['open-orders-status','open-orders-empty','refresh-btn','open-orders-errors','open-orders-warnings'])elements[id]=new Element();
const headers=JSON.parse(process.argv[2]);
const walk=node=>[node,...node.children.flatMap(walk)];const find=(root,text)=>walk(root).find(e=>e.tag==='button'&&e.textContent===text);
const select=cell=>walk(cell).find(e=>e.tag==='select');const idle=cell=>walk(cell).find(e=>e.className==='classification-value');
const cell=(tr,label)=>tr.children[headers.indexOf(label)];
const change=(el,value)=>{assert(!el.disabled);assert(el.children.some(option=>option.value===value));el.value=value;el.handlers.change();};
const escape=cell=>cell.handlers.keydown({key:'Escape',preventDefault(){}});
const inside=(child,parent)=>walk(parent).includes(child);
global.window={__OPEN_ORDERS_TESTING__:true,addEventListener(){}};
global.document={hidden:true,getElementById:id=>elements[id]||null,createElement:tag=>new Element(tag),addEventListener(){}};
global.BroadcastChannel=undefined;global.setInterval=()=>1;global.clearInterval=()=>{};

const input=td=>walk(td).find(e=>e.tag==='input');
const edit=td=>walk(td).find(e=>e.className==='price-edit');
const enter=(td,value)=>{input(td).value=value;input(td).handlers.input();};
const storage={};window.localStorage={getItem:k=>storage[k]||null,setItem:(k,v)=>{storage[k]=v;}};
let count=0;window.crypto={randomUUID:()=>('operation_browser_'+String(++count).padStart(4,'0'))};

let row={broker:'Bybit',account:'synthetic',category:'linear',instrument:'FIXTUREUSDT',type:'Position',id:'fixture',position_idx:0,side:'Buy',entry_price:'0.04996',current_price:'0.04986',stop_loss:'0.04858',take_profit:'0.05379',leverage:10,_price_read_started:1,source_pending:false,source_stale:false,collection_version:1,price_edit:{target:'fixture-life',fields:['stop_loss','take_profit'],unit:'0.00001',levels:{entry:'0.04996',stop_loss:'0.04858',take_profit:'0.05379'}}};
let snapshot={version:1,progress_revision:1,items:[row],pending:true,core_complete:false,sources:[{state:'pending'}]};
const reply=(data,status=200)=>({ok:status===200,status,json:async()=>data,text:async()=>JSON.stringify(data)});
let reads=0,writes=0,queue=[];
global.fetch=async(url,opts={})=>{
 if(url==='/api/open-orders/price-refresh'){
  reads++;const publication=queue.length?queue.shift()():snapshot;
  return reply({status:'fresh',target:JSON.parse(opts.body).target,item:publication.items[0]});
 }
 if(opts.method==='POST'){
  if(url==='/api/open-orders/amend-status')return reply({status:'unknown',message:'Outcome unknown'});
  assert.strictEqual(url,'/api/open-orders/amend');writes++;const body=JSON.parse(opts.body);assert.strictEqual(body.value,'0.04848');assert.strictEqual(body.mode,'price');assert.strictEqual(body.base.take_profit,'0.05379');assert.strictEqual(body.base.entry,'0.04996');return reply({detail:'Broker data incomplete. Refresh this row.'},409);
 }
 if(url.includes('/version'))return reply({version:1,progress_revision:1});
 reads++;return reply(queue.length?queue.shift()():snapshot);
};
vm.runInThisContext(fs.readFileSync(process.argv[1],'utf8'));
(async()=>{
 const hooks=window.__openOrdersTestHooks;await hooks.refresh('progress');
 let tr=tbody.children[0],sl=cell(tr,'Stop Loss');edit(sl).click();enter(sl,'0.04848');input(sl).setSelectionRange(3,5);input(sl).focus();
 const typed=input(sl),units=select(sl);await find(sl,'Save').click();assert.strictEqual(writes,1);assert(find(sl,'Save').disabled);
 let before=reads;
 queue=[()=>{assert.strictEqual(typed.value,'0.04848');assert(find(sl,'Save').disabled);return {...snapshot,items:[{...row,source_pending:true,source_stale:true}]};},()=>({...snapshot,items:[{...row,_price_read_started:2}]})];
 await find(sl,'Reload').click();assert.strictEqual(reads-before,2);assert.strictEqual(input(sl),typed);assert.strictEqual(typed.value,'0.04848');assert.strictEqual(units.value,'price');assert.strictEqual(document.activeElement,typed);assert.strictEqual(typed.selectionStart,3);assert(!find(sl,'Save').disabled);assert.strictEqual(writes,1);assert(cell(tr,'Take Profit').textContent.includes('0.05379'));
 // A stale publication conflicts; three unchanged snapshots cannot recover it.
 snapshot={...snapshot,items:[{...row,price_edit:{...row.price_edit,levels:{...row.price_edit.levels,stop_loss:'0.04857'}}}]};await hooks.refresh('progress');before=reads;await find(sl,'Reload').click();assert.strictEqual(reads-before,3);assert(find(sl,'Save').disabled);assert.strictEqual(typed.value,'0.04848');
 // Missing and replacement lifecycle never acquire authority from the old draft.
 snapshot={...snapshot,items:[]};await find(sl,'Reload').click();assert(find(sl,'Save').disabled);assert(sl.textContent.includes('missing'));assert.strictEqual(typed.value,'0.04848');
 snapshot={...snapshot,items:[{...row,_price_read_started:3,price_edit:{...row.price_edit,target:'replacement'}}]};await find(sl,'Reload').click();assert(find(sl,'Save').disabled);assert.strictEqual(typed.value,'0.04848');
 // An unresolved persisted operation remains blocked and is only reconciled by reads.
 storage['ltt-open-order-amendments-v1']=JSON.stringify({pending_fixture:{operation_id:'pending_fixture',target:'replacement',field:'stop_loss',mode:'price',value:'0.04848',base:{unit:'0.00001',...row.price_edit.levels}}});
 // Reinitialize the actual page, as after a browser reload with retained operation state.
 tbody.innerHTML='';vm.runInThisContext(fs.readFileSync(process.argv[1],'utf8'));await window.__openOrdersTestHooks.refresh('progress');
 tr=tbody.children[0];sl=cell(tr,'Stop Loss');assert(find(sl,'Save').disabled);assert(find(sl,'Cancel').disabled);document.hidden=false;await window.__openOrdersTestHooks.pollVersion();assert(find(sl,'Save').disabled);assert.strictEqual(writes,1);
 console.log('reload intent/readiness assertions passed');
})().catch(error=>{console.error(error);process.exitCode=1;});

"""
    result = subprocess.run([node, "-e", harness, str(ROOT / "render/static/open_orders.js"), json.dumps(headers)], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr


def _run_scoped_price_mock_io(coro):
    # No sockets or cross-thread work exist in these transport-mocked tests.
    # Keep actual asyncio tasks, deadlines and locks, without Windows socketpair.
    import selectors
    import time
    class MockIOSelector(selectors.SelectSelector):
        def select(self, timeout=None):
            assert not self.get_map(), "Unexpected real IO in isolated price test"
            if timeout:
                time.sleep(timeout)
            return []
    class MockIOLoop(asyncio.SelectorEventLoop):
        def _make_self_pipe(self):
            self._ssock = self._csock = None
        def _close_self_pipe(self):
            pass
        def _write_to_self(self):
            raise AssertionError("Unexpected cross-thread IO")
    with asyncio.Runner(loop_factory=lambda: MockIOLoop(MockIOSelector())) as runner:
        return runner.run(coro)


def _scoped_position_fixture(monkeypatch, tmp_path, observed_empty_slot=False):
    import copy
    service, state = _price_edit_fixture(monkeypatch, tmp_path, position=True, tiny=True, idx=1)
    raw, row = state["raw"], state["row"]
    raw.update(symbol="FIXTUREUSDT", avgPrice="0.04996", size="2058", stopLoss="0.04858", takeProfit="0.05379",
               tpTriggerBy="LastPrice", slTriggerBy="LastPrice")
    row.update(instrument=raw["symbol"], entry_price=raw["avgPrice"], stop_loss=raw["stopLoss"], take_profit=raw["takeProfit"],
               _price_broker=copy.deepcopy(raw), source_pending=True, source_stale=True)
    if observed_empty_slot:
        # Sanitized live capture: populated one-way slot followed by an empty
        # record sharing integer index 0. These are NOT equivalent duplicates.
        raw.update(positionIdx=0, size="2088", avgPrice="0.05415", stopLoss="0.05277", takeProfit="0.05803",
                   createdTime="1793365689500", seq=140712256072945, updatedTime="1793409853238")
        row.update(position_idx=0, id=0, size="2088", entry_price=raw["avgPrice"], stop_loss=raw["stopLoss"],
                   take_profit=raw["takeProfit"], _price_broker=copy.deepcopy(raw))
    service._PRICE_TARGETS.clear()
    service._enrich_price_edit(row)
    state["unrelated"] = {"OANDA demo": "maintenance", "pending": True}
    async def get(**kw):
        state["reads"].append(copy.deepcopy(kw))
        assert kw["api_key"] == "mock-key" and kw["base_url"] == "https://bybit.fixture"
        params = kw["params"]
        assert params["symbol"] == "FIXTUREUSDT" and params["category"] == "linear"
        await asyncio.sleep(0.001)  # Real suspension/scheduling, not immediate driving.
        if "bad" in state:
            return copy.deepcopy(state["bad"])
        if params.get("orderFilter") == "StopOrder":
            items = [dict(symbol=raw["symbol"], positionIdx=row["position_idx"], stopOrderType=kind, orderType="Market",
                          qty=raw["size"], triggerPrice=raw[field], triggerBy="LastPrice")
                     for field, kind in (("stopLoss", "StopLoss"), ("takeProfit", "TakeProfit"))]
            items = ([] if params.get("cursor") else items) if observed_empty_slot else (items[1:] if params.get("cursor") else items[:1])
        else:
            if observed_empty_slot:
                empty = dict(symbol=raw["symbol"], positionIdx=0, side="", size="0", avgPrice="", stopLoss="",
                             takeProfit="", createdTime="", seq=-1, updatedTime="", tpslMode="", trailingStop="")
                items = [empty] if params.get("cursor") else [copy.deepcopy(raw)]
            else:
                items = [copy.deepcopy(raw)] if params.get("cursor") else []
        return {"retCode": 0, "result": {"category": "linear", "list": items,
                "nextPageCursor": "" if params.get("cursor") else "page-two"}}
    async def market(base, path, params, **kw):
        assert base == "https://bybit.fixture" and params == {"category": "linear", "symbol": "FIXTUREUSDT"}
        return {"result": {"list": [{"symbol": "FIXTUREUSDT", **({"priceFilter": {"tickSize": "0.00001"}}
                if path.endswith("instruments-info") else {"lastPrice": "0.055" if observed_empty_slot else "0.0501"})}]}}
    monkeypatch.setattr(service, "_bybit_signed_get", get)
    monkeypatch.setattr(service, "_bybit_market_get_async", market)
    return service, state


def test_position_sl_scoped_refresh_and_amend_confirm_under_partial_coverage(monkeypatch, tmp_path):
    import copy
    async def exercise():
        service, state = _scoped_position_fixture(monkeypatch, tmp_path, observed_empty_slot=True)
        row, raw = state["row"], state["raw"]
        target = row["price_edit"]["target"]
        fresh = await service.refresh_open_order_price({"target": target})
        assert fresh["status"] == "fresh" and fresh["target"] == target
        assert fresh["item"]["_price_read_started"] > 1
        assert fresh["item"]["price_edit"]["levels"] == {"entry": "0.05415", "stop_loss": "0.05277", "take_profit": "0.05803"}
        assert len(state["reads"]) == 4 and state["writes"] == []
        original = copy.deepcopy(raw)
        # Every invalid scoped read must fail before any mutation.
        bads = [None, {"retCode": 1}, {"retCode": 0, "result": {"category": "inverse", "list": []}},
                {"retCode": 0, "result": {"category": "linear", "list": [None]}},
                {"retCode": 0, "result": {"category": "linear", "list": [], "nextPageCursor": 7}},
                {"retCode": 0, "result": {"category": "linear", "list": [], "nextPageCursor": "repeat"}}]
        for changes in ({"symbol": "WRONG"}, {"positionIdx": 2}, {"side": "Sell"}, {"size": "0"},
                        {"stopLoss": ""}, {"seq": "replacement"}):
            bads.append({"retCode": 0, "result": {"category": "linear", "list": [dict(raw, **changes)]}})
        bads.append({"retCode": 0, "result": {"category": "linear", "list": [raw, raw]}})
        # Empty-only is closed/unavailable. Partially populated slot records
        # cannot be silently ignored alongside an active position.
        empty = dict(symbol=raw["symbol"], positionIdx=0, side="", size="0", avgPrice="", stopLoss="",
                     takeProfit="", createdTime="", seq=-1, updatedTime="", tpslMode="", trailingStop="")
        bads.append({"retCode": 0, "result": {"category": "linear", "list": [empty]}})
        bads.append({"retCode": 0, "result": {"category": "linear", "list": []}})
        for conflicting in (dict(raw, stopLoss="0.05276"), dict(raw, side="Sell"), dict(empty, size="1"),
                            dict(empty, stopLoss="0.05277"), dict(empty, seq=raw["seq"]), dict(empty, positionIdx=None)):
            bads.append({"retCode": 0, "result": {"category": "linear", "list": [raw, conflicting]}})
        for bad in bads:
            state["bad"] = bad
            with pytest.raises(service.HTTPException):
                await service.refresh_open_order_price({"target": target})
            assert not state["writes"]
        del state["bad"]
        with pytest.raises(service.HTTPException):
            await service.refresh_open_order_price({"target": "missing-account-target"})
        # Exact existing amend route, real locks and durable reservation, single SL mutation.
        result = await service.amend_open_order(state["request"]("stop_loss", "0.05267"))
        assert result["status"] == "confirmed" and result["item"]["stop_loss"] == "0.05267"
        assert len(state["writes"]) == 1
        write = state["writes"][0]
        assert write["path"] == "/v5/position/trading-stop"
        assert write["body"] == {"category": "linear", "symbol": "FIXTUREUSDT", "positionIdx": 0,
                                  "tpslMode": "Full", "stopLoss": "0.05267", "slTriggerBy": "LastPrice"}
        for key in ("avgPrice", "size", "takeProfit"):
            assert raw[key] == original[key]
        # Retained unknown reservation blocks fresh requests; status only reads, never replays.
        op = next(iter(service._price_operations().values()))
        op.update(operation_id="unknown_fixture_operation", status="unknown", expected={"stop_loss": "0.05266"})
        service._price_store(op)
        with pytest.raises(service.HTTPException):
            await service.refresh_open_order_price({"target": target})
        with pytest.raises(service.HTTPException):
            await service.amend_open_order(state["request"]("stop_loss", "0.05265", op="blocked_fixture_operation"))
        result = await service.open_order_amend_status({"operation_id": op["operation_id"]})
        assert result["status"] == "unknown" and len(state["writes"]) == 1
        assert state["unrelated"]["pending"]
    _run_scoped_price_mock_io(exercise())


def test_price_editor_recovers_and_saves_with_unrelated_broker_failure(monkeypatch, tmp_path):
    import copy
    async def serialize():
        service, state = _scoped_position_fixture(monkeypatch, tmp_path)
        initial = copy.deepcopy(state["row"])
        fresh = await service.refresh_open_order_price({"target": initial["price_edit"]["target"]})
        request = state["request"]("stop_loss", "0.04848", op="operation_browser_0001")
        confirmed = await service.amend_open_order(request)
        assert confirmed["status"] == "confirmed" and len(state["writes"]) == 1
        return dict(initial=initial, fresh=fresh, request=request, confirmed=confirmed)
    fixture = _run_scoped_price_mock_io(serialize())
    _run_recovery_controls(fixture, stop=True)


def _run_recovery_controls(fixture, *, stop):
    node = shutil.which("node") or r"C:\Program Files\nodejs\node.exe"
    headers = re.findall(r"<th>(.*?)</th>", master_service.OPEN_ORDERS_TEMPLATE)
    harness = r"""
const fs=require('fs'),vm=require('vm'),assert=require('assert');
class Element {
  constructor(tag=''){this.tag=tag;this.children=[];this.parentNode=null;this.style={};this._text='';this.handlers={};this.dataset={};this.disabled=false;this.value='';this.hidden=false;}
  set textContent(value){this.innerHTML='';this._text=String(value);}
  get textContent(){return this._text+this.children.map(child=>child.textContent).join('');}
  set innerHTML(value){for(const child of this.children)child.parentNode=null;this.children=[];this._text=String(value);}
  appendChild(child){this.insertBefore(child,null);return child;}
  insertBefore(child,before){if(child===before)return;if(child.parentNode)child.remove();const i=before?this.children.indexOf(before):this.children.length;assert(i>=0);this.children.splice(i,0,child);child.parentNode=this;}
  remove(){if(this.parentNode){const p=this.parentNode;p.children.splice(p.children.indexOf(this),1);this.parentNode=null;}}
  addEventListener(event,fn){this.handlers[event]=fn;}
  setAttribute(k,v){this[k]=v;}
  querySelector(){return null;}
  click(){return this.disabled?undefined:this.handlers.click?.();}
  focus(){document.activeElement=this;}
  setSelectionRange(start,end){if(this.tag!=='input'||this.type!=='text')throw new Error('Selection requires text-backed input');this.selectionStart=start;this.selectionEnd=end;}
  select(){this.setSelectionRange(0,this.value.length);}
}

const tbody=new Element('tbody'),table=new Element('table');table.querySelector=()=>tbody;
const elements={'open-orders-table':table};for(const id of ['open-orders-status','open-orders-empty','refresh-btn','open-orders-errors','open-orders-warnings'])elements[id]=new Element();
const headers=JSON.parse(process.argv[2]);
const walk=node=>[node,...node.children.flatMap(walk)];const find=(root,text)=>walk(root).find(e=>e.tag==='button'&&e.textContent===text);
const select=cell=>walk(cell).find(e=>e.tag==='select');const idle=cell=>walk(cell).find(e=>e.className==='classification-value');
const cell=(tr,label)=>tr.children[headers.indexOf(label)];
const change=(el,value)=>{assert(!el.disabled);assert(el.children.some(option=>option.value===value));el.value=value;el.handlers.change();};
const escape=cell=>cell.handlers.keydown({key:'Escape',preventDefault(){}});
const inside=(child,parent)=>walk(parent).includes(child);
global.window={__OPEN_ORDERS_TESTING__:true,addEventListener(){}};
global.document={hidden:true,getElementById:id=>elements[id]||null,createElement:tag=>new Element(tag),addEventListener(){}};
global.BroadcastChannel=undefined;global.setInterval=()=>1;global.clearInterval=()=>{};

const input=td=>walk(td).find(e=>e.tag==='input');
const edit=td=>walk(td).find(e=>e.className==='price-edit');
const enter=(td,value)=>{input(td).value=value;input(td).handlers.input();};
const storage={};window.localStorage={getItem:k=>storage[k]||null,setItem:(k,v)=>{storage[k]=v;}};
let count=0;window.crypto={randomUUID:()=>('operation_browser_'+String(++count).padStart(4,'0'))};


"""
    if stop:
        harness += r"""const fixture=JSON.parse(process.argv[3]);let row=fixture.initial;
const reply=(data,status=200)=>({ok:status===200,status,json:async()=>data,text:async()=>JSON.stringify(data)});
let snapshot={version:1,progress_revision:1,items:[row],pending:true,core_complete:false,errors:['OANDA demo maintenance'],sources:[{state:'pending'}]};
let reads=0,writes=0,release,refreshMode='delayed';
global.fetch=async(url,opts={})=>{
 if(url==='/api/open-orders/price-refresh'){
  reads++;assert.deepStrictEqual(JSON.parse(opts.body),{target:row.price_edit.target});
  if(refreshMode==='delayed')return new Promise(resolve=>{release=()=>resolve(reply(fixture.fresh));});
  if(refreshMode==='stale')return reply({...fixture.fresh,item:row});
  if(refreshMode==='replaced')return reply({...fixture.fresh,item:{...fixture.fresh.item,price_edit:{...row.price_edit,target:'replacement'}}});
  return reply({detail:'Selected row is unavailable'},409);
 }
 if(url==='/api/open-orders/amend'){writes++;assert.deepStrictEqual(JSON.parse(opts.body),fixture.request);return reply(fixture.confirmed);}
 if(url==='/api/open-orders/amend-status')return reply({status:'unknown',message:'Outcome unresolved'});
 if(url.includes('/version'))return reply({version:1,progress_revision:1});
 return reply(snapshot);
};
vm.runInThisContext(fs.readFileSync(process.argv[1],'utf8'));
(async()=>{
 const hooks=window.__openOrdersTestHooks;await hooks.refresh('progress');
 let tr=tbody.children[0],sl=cell(tr,'Stop Loss');edit(sl).click();enter(sl,'0.04848');const typed=input(sl);typed.focus();typed.setSelectionRange(3,5);
 // An ordinary pending publication does not prove fresh row readiness.
 snapshot={...snapshot,items:[{...row,_price_read_started:2,price_edit:{...row.price_edit,levels:{...row.price_edit.levels,stop_loss:'0.04857'}}}]};await hooks.refresh('progress');
 const recovering=find(sl,'Reload').click();assert(release);assert.strictEqual(typed.value,'0.04848');assert(find(sl,'Save').disabled);assert.strictEqual(writes,0);await hooks.pollVersion();assert.strictEqual(writes,0);
 release();await recovering;assert.strictEqual(input(sl),typed);assert.strictEqual(typed.selectionStart,3);assert.strictEqual(document.activeElement,typed);assert.strictEqual(select(sl).value,'price');assert(!find(sl,'Save').disabled);assert.strictEqual(reads,1);assert.strictEqual(writes,0);
 // Use the production browser request and the real server's serialized confirmed response.
 await find(sl,'Save').click();assert.strictEqual(writes,1);assert(sl.textContent.includes('Saved'));assert(sl.textContent.includes('0.04848'));assert(cell(tr,'Take Profit').textContent.includes('0.05379'));assert(cell(tr,'Entry / Order').textContent.includes('0.04996'));
 // New unsent draft: failed recovery is bounded and cannot carry authority onto a replacement.
 edit(sl).click();enter(sl,'0.04847');snapshot={...snapshot,items:[{...row,_price_read_started:fixture.fresh.item._price_read_started+1,price_edit:{...row.price_edit,levels:{...row.price_edit.levels,stop_loss:'0.04846'}}}]};await hooks.refresh('progress');
 refreshMode='stale';let before=reads;await find(sl,'Reload').click();assert.strictEqual(reads-before,3);assert(find(sl,'Save').disabled);assert.strictEqual(input(sl).value,'0.04847');
 refreshMode='replaced';await find(sl,'Reload').click();assert(find(sl,'Save').disabled);assert(sl.textContent.includes('lifecycle'));assert.strictEqual(input(sl).value,'0.04847');
 refreshMode='missing';await find(sl,'Reload').click();assert(find(sl,'Save').disabled);assert(sl.textContent.includes('retained'));
 storage['ltt-open-order-amendments-v1']=JSON.stringify({pending_fixture:{...fixture.request,operation_id:'pending_fixture'}});
 tbody.innerHTML='';snapshot={...snapshot,items:[row]};vm.runInThisContext(fs.readFileSync(process.argv[1],'utf8'));await window.__openOrdersTestHooks.refresh('progress');sl=cell(tbody.children[0],'Stop Loss');assert(find(sl,'Save').disabled);assert(find(sl,'Cancel').disabled);document.hidden=false;await window.__openOrdersTestHooks.pollVersion();assert.strictEqual(writes,1);assert(find(sl,'Save').disabled);
 console.log('scoped recovery and explicit confirmed Save passed');
})().catch(error=>{console.error(error);process.exitCode=1;});

"""
    else:
        harness += r"""const fixture=JSON.parse(process.argv[3]);let row=fixture.initial;
const reply=(data,status=200)=>({ok:status===200,status,json:async()=>data,text:async()=>JSON.stringify(data)});
let snapshot={version:1,progress_revision:1,items:[row],pending:true,core_complete:false,errors:['OANDA demo maintenance'],sources:[{state:'pending'}]};
let reads=0,writes=0,release,refreshMode='delayed';
global.fetch=async(url,opts={})=>{
 if(url==='/api/open-orders/price-refresh'){
  reads++;assert.deepStrictEqual(JSON.parse(opts.body),{target:row.price_edit.target});
  if(refreshMode==='delayed')return new Promise(resolve=>{release=()=>resolve(reply(fixture.fresh));});
  if(refreshMode==='stale')return reply({...fixture.fresh,item:row});
  if(refreshMode==='replaced')return reply({...fixture.fresh,item:{...fixture.fresh.item,price_edit:{...row.price_edit,target:'replacement'}}});
  return reply({detail:'Selected row is unavailable'},409);
 }
 if(url==='/api/open-orders/amend'){writes++;assert.deepStrictEqual(JSON.parse(opts.body),fixture.request);return reply(fixture.confirmed);}
 if(url==='/api/open-orders/amend-status')return reply({status:'unknown',message:'Outcome unresolved'});
 if(url.includes('/version'))return reply({version:1,progress_revision:1});
 return reply(snapshot);
};
vm.runInThisContext(fs.readFileSync(process.argv[1],'utf8'));
(async()=>{
 const hooks=window.__openOrdersTestHooks;await hooks.refresh('progress');
 let tr=tbody.children[0],sl=cell(tr,'Take Profit');edit(sl).click();enter(sl,'0.769');const typed=input(sl);typed.focus();typed.setSelectionRange(3,5);
 // An ordinary pending publication does not prove fresh row readiness.
 snapshot={...snapshot,items:[{...row,_price_read_started:2,price_edit:{...row.price_edit,levels:{...row.price_edit.levels,take_profit:'0.7691'}}}]};await hooks.refresh('progress');
 const recovering=find(sl,'Reload').click();assert(release);assert.strictEqual(typed.value,'0.769');assert(find(sl,'Save').disabled);assert.strictEqual(writes,0);await hooks.pollVersion();assert.strictEqual(writes,0);
 release();await recovering;assert.strictEqual(input(sl),typed);assert.strictEqual(typed.selectionStart,3);assert.strictEqual(document.activeElement,typed);assert.strictEqual(select(sl).value,'price');assert(!find(sl,'Save').disabled);assert.strictEqual(reads,1);assert.strictEqual(writes,0);
 // Use the production browser request and the real server's serialized confirmed response.
 await find(sl,'Save').click();assert.strictEqual(writes,1);assert(sl.textContent.includes('Saved'));assert(sl.textContent.includes('0.769'));assert(cell(tr,'Stop Loss').textContent.includes('0.7652'));assert(cell(tr,'Entry / Order').textContent.includes('0.7665'));

 assert(fixture.confirmed.item.exit_ready);
})().catch(error=>{console.error(error);process.exitCode=1;});
"""
    result = subprocess.run([node, "-e", harness, str(ROOT / "render/static/open_orders.js"), json.dumps(headers), json.dumps(fixture)], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr


# Job 2: isolated durable plan/dashboard contracts; no market or account IO.
def _dashboard_plan_fixture(tmp_path, *, broker="bybit", test=False):
    from render.trendline_plans import TrendlinePlanStore
    from test_trendline_executor import _payload
    store = TrendlinePlanStore(tmp_path / (broker + "-plans.json"))
    settings = _payload(broker, test_trade=test)
    plan = store.create(settings, display_snapshot={"calculation_context_id": "saved", "quantity": "2", "entry_price": "100", "stop_price": "99", "target_price": "102"}, now_ms=1000)
    executor = type("Monitor", (), {"running": True, "selected": set(), "status": lambda self: {"running": self.running}, "eligible": lambda self, key: key in self.selected})()
    def rows(items=(), contexts=()):
        return master_service._trendline_dashboard_rows(list(items), plans=store.load()["plans"].values(), executor=executor, contexts=contexts)
    return store, plan, executor, rows


def _historical_trendline_simulation(store):
    # Isolated simulation-era persisted shape; the revised executor cannot create this Bybit outcome.
    from test_trendline_executor import _payload
    p=store.arm(store.create({**_payload("bybit",test_trade=True),"instrument":"XRPUSDT"},now_ms=1000)["plan_id"],now_ms=1500)
    store.claim_trigger(p["plan_id"],{"trigger_timestamp_ms":2000,"trigger_price":"100","trigger_kind":"touch"},now_ms=2000)
    registry=store.load();old=registry["plans"][p["plan_id"]]
    old.update(status="submitted",revision=old["revision"]+1,updated_at_ms=2001,execution_policy=None,
               execution_result={"outcome":"simulated","message":"Historical Test simulation; no broker order sent.","recorded_at_ms":2001},
               lifecycle={"last_transition":"claim_submitted","last_transition_at_ms":2001})
    store._write(registry)
    return store.get(p["plan_id"])


def test_trendline_dashboard_durable_lifecycle_and_server_snapshot(tmp_path, monkeypatch):
    from render.trendline_plans import TrendlinePlanError, TrendlinePlanPersistenceError, TrendlinePlanStore
    from test_trendline_executor import _run_fixture_loop, _payload
    store, plan, monitor, rows = _dashboard_plan_fixture(tmp_path, test=True)
    assert rows()==[]
    plan=store.arm(plan["plan_id"],now_ms=1500);monitor.selected.add(plan["plan_id"])
    row=rows()[0];key=row["display_id"]
    assert row["status"]=="Armed" and row["size"]=="2" and row["planned_entry_price"]=="100" and row["is_test_trade"]=="Yes"
    assert row["trendline_local"] and row["id"] is None and not row["dashboard_dismissible"]
    monitor.running=False
    assert rows()[0]["status"]=="Paused" and rows()[0]["display_id"]==key
    monitor.running=True
    store.claim_trigger(plan["plan_id"],{"trigger_timestamp_ms":2000,"trigger_price":"100","trigger_kind":"touch"},now_ms=2000)
    assert rows()[0]["status"]=="Claimed" and not rows()[0]["dashboard_dismissible"]
    store.begin_submission(plan["plan_id"],execution_key=plan["execution_key"],submission_refs={"calculation_context_id":"fresh","order_link_id":plan["execution_key"]},now_ms=2001)
    assert rows()[0]["status"]=="Submitting"
    store.resolve_claim(plan["plan_id"],status="submitted",outcome={"outcome":"executed","order_id":"acknowledged","calculated":{"quantity":"3","stop_loss_price":"98","take_profit_price":"104"}},now_ms=2002)
    final=rows()[0];assert final["display_id"]==key and final["status"]=="Submitted; awaiting broker visibility" and not final["dashboard_dismissible"]
    restored=TrendlinePlanStore(store.path).get(plan["plan_id"])
    assert restored["execution_result"]["calculated"]["stop_price"]=="98"
    ctx=dict(broker="bybit",account="demo",category="linear",instrument="BTCUSDT",side="buy",order_type="market",risk_mode="fixed_aud",risk_value="10",stop_loss_ticks=10,risk_reward="2",timeframe="1H",is_test_trade=True,calculation_context_id="saved",quote_result={"quantity":"2","entry_price":"100","stop_loss_price":"99","take_profit_price":"102"})
    monkeypatch.setattr(master_service,"_load_calculator_trade_contexts",lambda:[ctx]);monkeypatch.setattr(master_service,"_calc_context_uses_repo_local",lambda:False)
    assert master_service._trendline_saved_display({"calculation_context_id":"saved","quantity":"999"},restored)["quantity"]=="2"
    ctx["risk_value"]="11"
    assert master_service._trendline_saved_display({"calculation_context_id":"saved"},restored) is None
    for field in ("display_snapshot","submission_refs","execution_policy","dashboard_dismissal"):
        with pytest.raises(TrendlinePlanError):master_service._trendline_plan_payload({field:{}})
        with pytest.raises(TrendlinePlanError):store.create({**_payload("bybit"),field:{}},now_ms=1000)
    historical=_historical_trendline_simulation(store)
    active=store.arm(store.create({**_payload("bybit",test_trade=True),"instrument":"XRPUSDT","action":"sell"},now_ms=1000)["plan_id"],now_ms=1500)
    hrow=next(r for r in rows() if r["trendline_plan_id"]==historical["plan_id"])
    assert hrow["status"]=="Simulated" and hrow["dashboard_dismissible"] and hrow["trendline_local"]
    args=dict(broker="bybit",account="demo",display_id=hrow["display_id"],expected_revision=historical["revision"])
    for bad in ({**args,"expected_revision":0},{**args,"account":"live"}):
        with pytest.raises(TrendlinePlanError):store.dismiss_dashboard(historical["plan_id"],**bad,now_ms=3000)
    before=store.path.read_bytes()
    with monkeypatch.context() as patch:
        patch.setattr(store,"_write",lambda _:(_ for _ in ()).throw(TrendlinePlanPersistenceError("fixture disk unavailable")))
        with pytest.raises(TrendlinePlanPersistenceError):store.dismiss_dashboard(historical["plan_id"],**args,now_ms=3000)
    assert store.path.read_bytes()==before and any(r["trendline_plan_id"]==historical["plan_id"] for r in rows())
    monkeypatch.setattr(master_service,"APP_PROFILE","local");monkeypatch.setattr(master_service,"TRENDLINE_PLAN_STORE",store);monkeypatch.setattr(master_service,"TRENDLINE_EXECUTOR",monitor)
    monitor.latest_evaluations={};monitor.generation="fixture"
    async def dismiss():
        return json.loads((await master_service.trendline_plan_dismiss_dashboard(historical["plan_id"],{"broker":"bybit","account":"demo","display_id":hrow["display_id"],"revision":historical["revision"]})).body)["plan"]
    dismissed=_run_fixture_loop(dismiss());assert dismissed["dashboard_dismissal"]
    assert store.dismiss_dashboard(historical["plan_id"],**args,now_ms=3001)==store.get(historical["plan_id"])
    rebuilt=TrendlinePlanStore(store.path).get(historical["plan_id"])
    for field in ("execution_result","trigger_claim","execution_key","submission_refs","live_authorization"):
        assert rebuilt[field]==historical[field]
    assert not any(r["trendline_plan_id"]==historical["plan_id"] for r in rows())
    assert any(r["trendline_plan_id"]==active["plan_id"] for r in rows())
    for ineligible in (active,store.get(plan["plan_id"])):
        with pytest.raises(TrendlinePlanError):store.dismiss_dashboard(ineligible["plan_id"],broker="bybit",account="demo",display_id=f"trendline:bybit:demo:{ineligible['plan_id']}",expected_revision=ineligible["revision"],now_ms=4000)


def test_trendline_dashboard_exact_broker_correlation_and_aggregation(tmp_path):
    import copy
    for broker in ("bybit", "oanda"):
        store, plan, monitor, rows = _dashboard_plan_fixture(tmp_path, broker=broker, test=broker=="bybit")
        assert rows() == []
        plan = store.arm(plan["plan_id"], now_ms=1500)
        monitor.selected.add(plan["plan_id"])
        armed = rows()[0]; assert armed["status"] == "Armed" and armed["size"] == "2"
        monitor.running = False
        paused = rows()[0]; assert paused["status"] == "Paused" and paused["display_id"] == armed["display_id"]
        monitor.running = True
        store.claim_trigger(plan["plan_id"], {"trigger_timestamp_ms":2000,"trigger_price":"100","trigger_kind":"touch"}, now_ms=2000)
        store.begin_submission(plan["plan_id"], execution_key=plan["execution_key"], submission_refs={"calculation_context_id":"fresh", "order_link_id":plan["execution_key"], "account_id":"acct", "position_idx":0}, now_ms=2001)
        store.resolve_claim(plan["plan_id"], status="submitted", outcome={"outcome":"executed","order_id":"order-1"}, now_ms=2002)
        native = dict(broker=broker.title(), account="demo", account_id="acct", category="linear" if broker=="bybit" else "forex", instrument=plan["instrument"], side="Buy", type="Order", id="order-1", order_link_id=plan["execution_key"], position_idx=0, size="2", status="Pending", entry_price="100")
        linked = dict(native, broker=broker, side="buy", calculation_context_id="fresh", order_id="order-1", trade_id="trade-1")
        first = rows([native], [linked]); assert len(first)==1 and not first[0]["trendline_local"]
        assert first[0]["is_test_trade"]==("Yes" if broker=="bybit" else "No") and not first[0]["dashboard_dismissible"]
        key=first[0]["display_id"]
        position=dict(native, type="Position", id="position-1" if broker=="bybit" else "trade-1", status="Open", raw_refs={"order_ids_complete":True,"order_ids":["order-1"]}, funding_paid="4")
        second=rows([position], [linked]); assert len(second)==1 and second[0]["display_id"]==key and second[0]["id"]==position["id"]
        assert master_service._open_orders_row_identity(first[0])==master_service._open_orders_row_identity(second[0])
        for changed in ({"account":"live"},{"side":"Sell"},{"account_id":"other"},{"position_idx":1},{"id":"unrelated", "raw_refs":{}}):
            assert len(rows([dict(position,**changed)], [linked]))==2
        if broker=="bybit":
            aggregate=dict(position,raw_refs={"order_ids_complete":True,"order_ids":["order-1","other"]})
            assert len(rows([aggregate],[linked]))==2
            incomplete=dict(position,raw_refs={"order_ids_complete":False,"order_ids":["order-1"]})
            assert len(rows([incomplete],[linked]))==2
        assert len(rows([native,position],[linked]))==3  # ambiguous partial exposure remains explicit
        closed=dict(linked,status="closed")
        assert rows([], [closed])==[]
        # Two plans claiming one object must not suppress/allocate the raw object twice.
        duplicate=copy.deepcopy(store.get(plan["plan_id"]));duplicate["plan_id"]="another"
        result=master_service._trendline_dashboard_rows([position],plans=[store.get(plan["plan_id"]),duplicate],executor=monitor,contexts=[linked])
        assert len(result)==3 and sum(not r.get("trendline_local") for r in result)==1


def test_trendline_dashboard_publication_without_collection_churn(tmp_path, monkeypatch):
    from types import SimpleNamespace
    store, plan, monitor, rows = _dashboard_plan_fixture(tmp_path,test=True)
    service=master_service
    monkeypatch.setattr(service,"APP_PROFILE","local")
    monkeypatch.setattr(service,"TRENDLINE_PLAN_STORE",store);monkeypatch.setattr(service,"TRENDLINE_EXECUTOR",monitor)
    monkeypatch.setattr(service,"_load_calculator_trade_contexts",lambda:[])
    monkeypatch.setattr(service,"_load_trade_contexts",lambda:[])
    monkeypatch.setattr(service,"_load_pending_webhooks",lambda:[])
    monkeypatch.setattr(service,"_pepperstone_local_tracker_rows",lambda:[])
    monkeypatch.setattr(service.script_manager,"get",lambda _:SimpleNamespace(is_running=False))
    monkeypatch.setattr(service,"_OPEN_ORDERS_CACHE",{"version":7,"payload":None})
    owner=SimpleNamespace(loop=None,revision=0,job=None,reference_cache={},closed=False)
    job=service._OpenOrdersJob(owner,[],"fixture",7);owner.job=job
    job.publish(); original=owner.revision
    plan=store.arm(plan["plan_id"],now_ms=1500);monitor.selected.add(plan["plan_id"])
    job.publish(); armed=job.payload
    assert owner.revision>original and armed["items"][0]["status"]=="Armed"
    assert armed["collection_version"]==7 and owner.job is job and not job.tasks
    assert armed["source_counts"]["live_broker_positions"]==0 and armed["source_counts"]["live_broker_orders"]==0
    revision=owner.revision;job.publish();assert owner.revision==revision
    monitor.running=False;job.publish()
    assert job.payload["items"][0]["status"]=="Paused" and owner.revision>revision
    assert job.payload["items"][0]["display_id"]==armed["items"][0]["display_id"] and owner.job is job
    job.sources["pending"]={"core":True,"meta":{"broker":"Bybit","account":"demo","category":"linear","source_type":"orders"},"state":"pending","last_success":None,"last_success_at":None,"attempts":0,"next_retry":0,"errors":[],"warnings":[],"items":[],"previous":[]}
    job.publish();assert job.payload["pending"] and job.payload["items"][0]["status"]=="Paused"
    job.sources["pending"].update(state="failed",errors=[{"broker":"Bybit","message":"Fixture source unavailable"}])
    historical=_historical_trendline_simulation(store)
    job.publish();sim=next(r for r in job.payload["items"] if r["trendline_plan_id"]==historical["plan_id"])
    assert sim["dashboard_dismissible"] and sim["status"]=="Simulated" and job.payload["errors"]
    original_revision=owner.revision;generation=job.version
    store.dismiss_dashboard(historical["plan_id"],broker="bybit",account="demo",display_id=sim["display_id"],expected_revision=historical["revision"],now_ms=3000)
    job.publish();assert owner.revision>original_revision and job.version==generation and owner.job is job and not job.tasks
    assert not any(r["trendline_plan_id"]==historical["plan_id"] for r in job.payload["items"])
    # Broker exposure is counted once even for Test Yes, through the actual publication path.
    claimed=store.claim_trigger(plan["plan_id"],{"trigger_timestamp_ms":3000,"trigger_price":"100","trigger_kind":"touch"},now_ms=3000)
    store.begin_submission(plan["plan_id"],execution_key=plan["execution_key"],now_ms=3001)
    store.resolve_claim(plan["plan_id"],status="submitted",outcome={"outcome":"executed","order_id":"actual-order"},now_ms=3002)
    native=dict(broker="Bybit",account="demo",category="linear",instrument=plan["instrument"],side="Buy",type="Position",id="actual-position",size="2",status="Open",raw_refs={"order_ids_complete":True,"order_ids":["actual-order"]})
    job.sources["pending"].update(state="complete",errors=[],items=[native],last_success=service._open_orders_now(),last_success_at="2026-11-09T00:00:00Z")
    job.publish();assert len(job.payload["items"])==1 and job.payload["source_counts"]["live_broker_positions"]==1
    assert job.payload["items"][0]["display_id"]==armed["items"][0]["display_id"]


def test_trendline_dashboard_browser_preserves_row_and_draft():
    headers = re.findall(r"<th>(.*?)</th>", master_service.OPEN_ORDERS_TEMPLATE)
    harness = r'''
const fs=require('fs'),vm=require('vm'),assert=require('assert');
class Element {
  constructor(tag=''){this.tag=tag;this.children=[];this.parentNode=null;this.style={};this._text='';this.handlers={};this.dataset={};this.disabled=false;this.value='';this.hidden=false;}
  set textContent(value){this.innerHTML='';this._text=String(value);}
  get textContent(){return this._text+this.children.map(child=>child.textContent).join('');}
  set innerHTML(value){for(const child of this.children)child.parentNode=null;this.children=[];this._text=String(value);}
  appendChild(child){this.insertBefore(child,null);return child;}
  insertBefore(child,before){if(child===before)return;if(child.parentNode)child.remove();const i=before?this.children.indexOf(before):this.children.length;assert(i>=0);this.children.splice(i,0,child);child.parentNode=this;}
  remove(){if(this.parentNode){const p=this.parentNode;p.children.splice(p.children.indexOf(this),1);this.parentNode=null;}}
  addEventListener(event,fn){this.handlers[event]=fn;}
  setAttribute(k,v){this[k]=v;}
  querySelector(){return null;}
  click(){return this.disabled?undefined:this.handlers.click?.();}
  focus(){document.activeElement=this;}
}
const tbody=new Element('tbody'),table=new Element('table');table.querySelector=()=>tbody;
const elements={'open-orders-table':table};for(const id of ['open-orders-status','open-orders-empty','refresh-btn','open-orders-errors','open-orders-warnings'])elements[id]=new Element();
const headers=JSON.parse(process.argv[2]);
const walk=node=>[node,...node.children.flatMap(walk)];const find=(root,text)=>walk(root).find(e=>e.tag==='button'&&e.textContent===text);
const select=cell=>walk(cell).find(e=>e.tag==='select');const idle=cell=>walk(cell).find(e=>e.className==='classification-value');
const cell=(tr,label)=>tr.children[headers.indexOf(label)];
const change=(el,value)=>{assert(!el.disabled);assert(el.children.some(option=>option.value===value));el.value=value;el.handlers.change();};
const escape=cell=>cell.handlers.keydown({key:'Escape',preventDefault(){}});
const inside=(child,parent)=>walk(parent).includes(child);
global.window={__OPEN_ORDERS_TESTING__:true,addEventListener(){}};
global.document={hidden:true,getElementById:id=>elements[id]||null,createElement:tag=>new Element(tag),addEventListener(){}};
global.BroadcastChannel=undefined;global.setInterval=()=>1;global.clearInterval=()=>{};
const calls=[];let mode='success',release;
const labels={'1m':'1MIN','5m':'5MIN','15m':'15MIN','30m':'30MIN','1h':'1H','4h':'4H','1d':'1D','1w':'1W','1mo':'1MO'};
let row={broker:'Bybit',account:'demo',category:'linear',instrument:'BTCUSDT',side:'Buy',type:'Order',id:'accepted',classification_target:'exact-accepted-target',classification_version:0,
  classification_values:{timeframe:'1MIN',setup:'Pullback',pattern:'Channel',ema:'9',vwap:'No',aths_atls:'All-Time Low',round_number:'No',is_test_trade:true,webhook_classification:'Yes'},
  timeframe:'1MIN',setup:'Pullback',pattern:'Channel',is_test_trade:'Yes',webhook_mode:'Yes',webhook_status:'Triggered',planned_entry_price:'100',status:'Pending'};
let snapshot={version:1,progress_revision:1,items:[row],errors:[],warnings:[],core_complete:true,empty_confirmed:false};
const publish=changes=>{row={...row,...changes};snapshot={...snapshot,items:[row],progress_revision:snapshot.progress_revision+1};};
const reply=(data,status=200)=>({ok:status===200,status,statusText:'fixture',text:async()=>JSON.stringify(data),json:async()=>data});
global.fetch=async(url,opts={})=>{
  if(opts.method==='POST'){
    assert.strictEqual(url,'/api/open-orders/classification');const body=JSON.parse(opts.body);calls.push({url,body});
    assert.deepStrictEqual(Object.keys(body).sort(),['changes','target','version']);assert.strictEqual(Object.keys(body.changes).length,1);assert.strictEqual(body.target,'exact-accepted-target');
    if(mode==='hold')await new Promise(resolve=>release=resolve);
    if(mode==='fail')return reply({detail:'Save failed; retry explicitly'},500);
    if(mode==='conflict'){
      publish({classification_values:{...row.classification_values,timeframe:'15m'},timeframe:'15MIN',classification_version:row.classification_version+1});
      return reply({detail:'Classification changed. Reload this cell; draft retained.'},409);
    }
    assert.strictEqual(body.version,row.classification_version,'each serialized save must use the latest acknowledged version');
    const values={...row.classification_values,...body.changes};
    publish({classification_values:values,classification_version:row.classification_version+1,timeframe:labels[values.timeframe]||'',pattern:values.pattern?values.pattern[0].toUpperCase()+values.pattern.slice(1):'None',setup:values.setup,is_test_trade:values.is_test_trade===true?'Yes':values.is_test_trade===false?'No':''});
    return reply({ok:true,values,version:row.classification_version,item:row});
  }
  return reply(url.includes('/version')?{version:1,progress_revision:snapshot.progress_revision}:snapshot);
};
vm.runInThisContext(fs.readFileSync(process.argv[1],'utf8'));
const flush=async()=>{for(let i=0;i<5;i++)await new Promise(resolve=>setImmediate(resolve));};
(async()=>{
 await flush();const hooks=window.__openOrdersTestHooks;
 const base={...row,display_id:'trendline:bybit:demo:one',trendline_plan_id:'one',type:'Trendline plan',id:null,status:'Armed',trendline_local:true,classification_target:null};
 hooks.render([base]);const tr=tbody.children[0];assert.strictEqual(tr.children[39].children.length,0);
 hooks.render([{...base,status:'Paused'}]);assert.strictEqual(tbody.children[0],tr);
 hooks.render([{...base,status:'Simulated'}]);assert.strictEqual(tbody.children[0],tr);assert.strictEqual(tr.children[39].children.length,0);
 const order={...base,type:'Order',id:'real-order',status:'Pending',trendline_local:false,classification_target:'exact-accepted-target',classification_version:0};
 hooks.render([order]);assert.strictEqual(tbody.children[0],tr);assert(find(tr.children[39],'Cancel'));
 const timeframe=cell(tr,'Timeframe');idle(timeframe).click();const draft=select(timeframe);change(draft,'5m');draft.focus();
 const position={...order,type:'Position',id:'real-position',status:'Open',classification_target:'position-target'};
 hooks.render([position]);assert.strictEqual(tbody.children.length,1);assert.strictEqual(tbody.children[0],tr);assert.strictEqual(select(timeframe),draft);assert.strictEqual(document.activeElement,draft);assert(find(timeframe,'Save').disabled);assert(find(tr.children[39],'Close'));
 assert.notStrictEqual(hooks.brokerObjectKey(order),hooks.brokerObjectKey(position));assert.strictEqual(hooks.rowKey(order),hooks.rowKey(position));
 hooks.render([{...position,classification_target:'cycle-one',classification_values:{...row.classification_values,ema:null}}]);
 const emaCell=cell(tr,'EMA');idle(emaCell).click();const unset=select(emaCell);assert.strictEqual(unset.value,'');change(unset,'9');unset.focus();
 hooks.render([{...position,classification_target:'cycle-two',classification_values:{...row.classification_values,ema:null}}]);
 assert.strictEqual(select(emaCell),unset);assert.strictEqual(document.activeElement,unset);assert(find(emaCell,'Save').disabled);
 find(emaCell,'Cancel').click();


 const historical={...base,display_id:'trendline:bybit:demo:history',trendline_plan_id:'history',plan_revision:7,status:'Simulated',dashboard_dismissible:true};
 const other={...base,display_id:'trendline:bybit:demo:other',trendline_plan_id:'other',status:'Armed'};
 let removeCalls=0,releaseRemoval,saved=false,failRemoval=true;
 const durable={plan_id:'history',broker:'bybit',account:'demo',revision:8,dashboard_dismissal:{display_id:historical.display_id,plan_revision:8}};
 const oldFetch=global.fetch;
 global.fetch=async(url,opts={})=>{
  if(url.includes('/dismiss-dashboard')){
   removeCalls++;assert.deepStrictEqual(JSON.parse(opts.body),{broker:'bybit',account:'demo',display_id:historical.display_id,revision:7});
   await new Promise(resolve=>releaseRemoval=resolve);
   if(failRemoval)return reply({detail:'fixture disk failure'},500);
   saved=true;throw new Error('ambiguous response after durable save');
  }
  if(url==='/api/trendline-plans')return reply({ok:true,plans:saved?[durable]:[{...durable,revision:7,dashboard_dismissal:null}]});
  if(url==='/api/open-orders')return reply({...snapshot,items:[position,other]});
  return oldFetch(url,opts);
 };
 hooks.render([historical,position,other]);let historyTr=tbody.children.find(tr=>find(tr.children[39],'Remove from dashboard'));
 assert(historyTr,'Historical simulation removal available on first publication');
 const removing=find(historyTr.children[39],'Remove from dashboard');const pending=removing.click();removing.click();
 assert(removing.disabled&&removeCalls===1);hooks.render([historical,position,other]);assert.strictEqual(tbody.children.length,3);
 releaseRemoval();await pending;historyTr=tbody.children.find(tr=>find(tr.children[39],'Remove from dashboard'));
 assert(historyTr&&historyTr.children[39].textContent.includes('failed'));
 const retry=find(historyTr.children[39],'Remove from dashboard');assert(!retry.disabled);failRemoval=false;
 const second=retry.click();releaseRemoval();await second;
 assert.strictEqual(removeCalls,2);assert.strictEqual(tbody.children.length,2);
 hooks.render([historical,position,other]);assert.strictEqual(tbody.children.length,2,'late pre-dismissal publication must be rejected');
 hooks.handleStateChange({type:'state-changed',action:'trendline-dashboard-dismissed',broker:'bybit',account:'demo',plan_id:'other',display_id:other.display_id,revision:9});
 hooks.render([historical,position,{...other,trendline_local:false,type:'Order',id:'actual-other'}]);
 assert.strictEqual(tbody.children.length,2,'local tombstone must never hide actual broker exposure');
 vm.runInThisContext(fs.readFileSync(process.argv[1],'utf8'));await flush();
 assert(!tbody.children.some(tr=>find(tr.children[39],'Remove from dashboard')),'reload uses persisted server omission');
 console.log('trendline stable mounted row assertions passed');
})().catch(error=>{console.error(error);process.exitCode=1;});
'''
    result = subprocess.run([shutil.which("node") or r"C:\Program Files\nodejs\node.exe", "-e", harness, str(ROOT / "render/static/open_orders.js"), json.dumps(headers)], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert "trendline stable mounted row assertions passed" in result.stdout



def test_trendline_exact_full_close_reconciliation(tmp_path, monkeypatch):
    """Captured XRP identity/scope; closing fills and clocks below are synthetic."""
    import copy
    from types import SimpleNamespace
    from render.trendline_plans import TrendlinePlanStore, TrendlinePlanError, TrendlinePlanPersistenceError
    from test_trendline_executor import _payload, _run_fixture_loop
    service=master_service
    monkeypatch.setattr(service,"APP_PROFILE","local")
    monkeypatch.setattr(service,"_load_pending_webhooks",lambda:[])
    monkeypatch.setattr(service,"_load_trade_contexts",lambda:[])
    monkeypatch.setattr(service,"_pepperstone_local_tracker_rows",lambda:[])
    monkeypatch.setattr(service.script_manager,"get",lambda _:SimpleNamespace(is_running=False))
    monkeypatch.setattr(service.time,"time_ns",lambda:10000*1000000)
    async def scenario(account,test):
        store=TrendlinePlanStore(tmp_path/(account+str(test))/"plans.json")
        p=store.create({**_payload("bybit",test_trade=test),"account":account,"instrument":"XRPUSDT"},now_ms=1000)
        p=(store.authorize_live_and_arm if account=="live" else store.arm)(p["plan_id"],now_ms=1500)
        store.claim_trigger(p["plan_id"],{"trigger_timestamp_ms":2000,"trigger_price":"1.0878","trigger_kind":"touch"},now_ms=2000)
        order_id="911a80ce-c8c1-4055-84bf-ca2c92a28f98"
        store.begin_submission(p["plan_id"],execution_key=p["execution_key"],submission_refs={"calculation_context_id":"exact-context","order_link_id":p["execution_key"]},now_ms=2001)
        original=store.resolve_claim(p["plan_id"],status="submitted",outcome={"outcome":"executed","order_id":order_id},now_ms=2002)
        context=dict(broker="bybit",account=account,category="linear",instrument="XRPUSDT",side="Buy",order_id=order_id,order_link_id=p["execution_key"],calculation_context_id="exact-context",status="ACTIVE",position_idx=0,settlement_currency="USDT")
        monkeypatch.setattr(service,"TRENDLINE_PLAN_STORE",store)
        monitor=SimpleNamespace(status=lambda:{"running":False},eligible=lambda _:False)
        monkeypatch.setattr(service,"TRENDLINE_EXECUTOR",monitor)
        monkeypatch.setattr(service,"_load_calculator_trade_contexts",lambda:[context])
        monkeypatch.setattr(service,"_OPEN_ORDERS_CACHE",{"version":7,"payload":None})
        owner=SimpleNamespace(loop=__import__('asyncio').get_running_loop(),revision=0,job=None,closed=False,reference_cache={})
        job=service._OpenOrdersJob(owner,[],"fixture",7);owner.job=job
        config=dict(base_url="fixture-"+account,api_key="fixture",api_secret="fixture")
        for kind in ("orders","positions"):
            key=kind
            job.sources[key]=dict(key=key,core=True,meta=dict(broker="Bybit",account=account,category="linear",settlement_coin="USDT",source_type=kind),state="complete",run=1,last_success=service._open_orders_now(),last_success_at="1970-01-01T00:00:10+00:00",attempts=1,next_retry=0,errors=[],warnings=[],items=[],previous=[],config=config)
        opener=dict(orderId=order_id,orderLinkId=p["execution_key"],symbol="XRPUSDT",side="Buy",positionIdx=0,orderStatus="Filled",cumExecQty="903.2",createdTime="1000")
        closer=dict(orderId="different-stop-close",orderLinkId="broker-stop",symbol="XRPUSDT",positionIdx=0,side="Sell",orderStatus="Filled")
        history={order_id:opener,"different-stop-close":closer}
        fills=[dict(execId="open-fill",orderId=order_id,symbol="XRPUSDT",side="Buy",execType="Trade",execQty="903.2",closedSize="0",execTime="2000",seq=1),dict(execId="stop-fill",orderId=closer["orderId"],symbol="XRPUSDT",side="Sell",execType="Trade",execQty="903.2",closedSize="903.2",execTime="3000",seq=2)]
        calls=[]; mode=["complete"]
        async def broker(**kw):
            assert kw['base_url']=="fixture-"+account
            calls.append(kw['path'])
            params=kw['params'];assert params['symbol']=='XRPUSDT' and params['category']=='linear'
            cursor='captured-continuation-token' if not params.get('cursor') else ''
            if mode[0]=='incomplete':cursor='page-'+str(len(calls))
            if mode[0]=='repeated':cursor='repeated'
            if kw['path']=='/v5/order/history':
                assert params['limit']=='50' and int(params['startTime'])==original['created_at_ms']
                rows=list(history.values()) if not params.get('cursor') else []
                if mode[0]=='conflict':rows=rows+[dict(opener,orderLinkId='conflicting')]
            else:
                assert kw['path']=='/v5/execution/list' and params['limit']=='100'
                rows=list(reversed(fills)) if not params.get('cursor') else []
            return {'retCode':0,'result':{'category':'linear','list':copy.deepcopy(rows),'nextPageCursor':cursor}}
        monkeypatch.setattr(service,"_bybit_signed_get",broker)
        native=dict(broker="Bybit",account=account,category="linear",instrument="XRPUSDT",side="Buy",type="Position",id="native-xrp",position_idx=0,size="903.2",status="Open",raw_refs={"order_ids_complete":True,"order_ids":[order_id]})
        ake=dict(broker="Bybit",account=account,category="linear",instrument="AKEUSDT",side="Buy",type="Position",id="open-ake",position_idx=0,size="100",status="Open")
        try:
            proof=service._trendline_full_close_proof(original,context,history,fills)
            assert proof and proof['closing_order_id']!=order_id
            # Actual provider shape: nonempty cursor on the data page, empty terminal page.
            for invalid_mode in ('incomplete','repeated','conflict'):
                mode[0]=invalid_mode;calls.clear()
                assert await service._trendline_read_close_proof(original,context,config) is None
                assert calls.count('/v5/order/history')<=3 and not calls.count('/v5/execution/list')
            mode[0]='complete';calls.clear()
            assert await service._trendline_read_close_proof(original,context,config)==proof
            assert calls==['/v5/order/history']*2+['/v5/execution/list']*2
            blank_close=copy.deepcopy(fills);blank_close[-1]['closedSize']=''
            assert service._trendline_full_close_proof(original,context,history,blank_close) is None
            calls.clear()
            assert service._trendline_full_close_proof(original,context,{**history,order_id:{**opener,'orderLinkId':'unrelated'}},fills) is None
            partial=copy.deepcopy(fills);partial[-1].update(execQty='400',closedSize='400')
            assert service._trendline_full_close_proof(original,context,history,partial) is None
            wrong=copy.deepcopy(history);wrong[closer['orderId']]['positionIdx']=1
            assert service._trendline_full_close_proof(original,context,wrong,fills) is None
            aggregate=copy.deepcopy(fills);aggregate.insert(1,dict(fills[0],execId='extra',orderId='extra-open',execTime='2500'))
            assert service._trendline_full_close_proof(original,context,{**history,'extra-open':dict(opener,orderId='extra-open')},aggregate) is None
            for state in ('pending','failed','blocked'):
                job.sources['orders']['state']=state
                assert service._trendline_scope_coverage(job.sources,original,context) is None
            job.sources['orders']['state']='complete'
            for key,value in (('account','other'),('category','inverse'),('settlement_coin','USDC')):
                old=job.sources['orders']['meta'][key];job.sources['orders']['meta'][key]=value
                assert service._trendline_scope_coverage(job.sources,original,context) is None
                job.sources['orders']['meta'][key]=old
            job.sources['orders']['warnings']=[{'message':'partial'}]
            assert service._trendline_scope_coverage(job.sources,original,context) is None
            job.sources['orders']['warnings']=[]
            job.sources['orders']['last_success']-=181
            assert service._trendline_scope_coverage(job.sources,original,context) is None
            job.sources['orders']['last_success']=service._open_orders_now()
            assert service._trendline_exposure_conflicts([native],original,context)
            assert not service._trendline_exposure_conflicts([dict(native,position_idx=1)],original,context)
            assert service._trendline_exposure_conflicts([dict(native,type='Order',id=order_id)],original,context)
            if not test:
                job.sources['positions']['items']=[native,ake]
                job.publish();assert len(job.payload['items'])==2
                assert any(r.get('trendline_plan_id')==p['plan_id'] and not r['trendline_local'] for r in job.payload['items'])
                job.schedule_trendline_closures();assert not calls
            # Also covers close before the first dashboard match.
            job.sources['positions']['items']=[ake]
            job.publish();assert any(r.get('status')=='Submitted; awaiting broker visibility' for r in job.payload['items'])
            with monkeypatch.context() as patch:
                patch.setattr(store,'record_broker_closure',lambda *a,**k:(_ for _ in ()).throw(TrendlinePlanPersistenceError('fixture disk failure')))
                job.schedule_trendline_closures();job.schedule_trendline_closures()
                await __import__('asyncio').gather(*job.auxiliary.values())
            assert len(calls)==4 and not store.get(p['plan_id']).get('broker_closure')
            job.sources['orders']['run']+=1
            job.schedule_trendline_closures();await __import__('asyncio').gather(*job.auxiliary.values())
            closed=TrendlinePlanStore(store.path).get(p['plan_id'])
            assert closed['broker_closure']==proof and len(calls)==8
            for field in ('trigger_claim','execution_key','execution_result','submission_refs','test_trade'):
                assert closed[field]==original[field]
            assert [r['instrument'] for r in job.payload['items']]==['AKEUSDT']
            assert job.payload['source_counts']['live_broker_positions']==1 and owner.job is job and job.version==7
            job.publish();assert [r['instrument'] for r in job.payload['items']]==['AKEUSDT']
            before=store.path.read_bytes()
            store.record_broker_closure(p['plan_id'],expected_revision=original['revision'],execution_key=p['execution_key'],order_id=order_id,proof=proof)
            assert before==store.path.read_bytes()
            for changed in ({**proof,'closing_order_id':'competing'},{**proof,'order_id':'other'}):
                with pytest.raises(TrendlinePlanError):store.record_broker_closure(p['plan_id'],expected_revision=original['revision'],execution_key=p['execution_key'],order_id=order_id,proof=changed)
            stale=dict(native,source_last_success_at='1970-01-01T00:00:02.500+00:00')
            projection=lambda rows:service._trendline_dashboard_rows(rows,plans=[closed],executor=monitor,contexts=[context])
            assert projection([stale,ake])==[ake]
            assert len(projection([dict(native,source_last_success_at='1970-01-01T00:00:11+00:00'),ake]))==2
            replacement=dict(native,id='replacement',raw_refs={'order_ids_complete':True,'order_ids':['unrelated-new-order']})
            assert projection([replacement,ake])==[replacement,ake]
        finally:
            await job.close()
    async def run():
        for account in ('demo','live'):
            for test in (False,True):await scenario(account,test)
    _run_fixture_loop(run())



def test_trendline_settings_sequence_handoff_and_classification(tmp_path, monkeypatch):
    """XRP references/size from supplied incident; ALL clocks/fills are synthetic."""
    import copy
    from types import SimpleNamespace
    from test_trendline_executor import _payload, _run_fixture_loop
    from render.trendline_plans import TrendlinePlanStore
    import tools.master_journal_workbook as workbook
    service=master_service
    monkeypatch.setattr(service,'APP_PROFILE','local')
    monkeypatch.setattr(service,'TRADE_CONTEXTS_PATH',tmp_path/'accepted.json')
    monkeypatch.setattr(service,'_TRADE_CONTEXTS_CACHE',{})
    monkeypatch.setattr(service,'_calc_context_uses_repo_local',lambda:False)
    monkeypatch.setattr(service,'_schedule_dropbox_upload_state_backup',lambda:None)
    monkeypatch.setattr(workbook,'_trade_allocation_state_path',lambda:tmp_path/'allocation.json')
    for name in ('_load_pending_webhooks','_load_bounce_traders','_pepperstone_local_tracker_rows'):
        monkeypatch.setattr(service,name,lambda:[])
    monkeypatch.setattr(service.script_manager,'get',lambda _:SimpleNamespace(is_running=False))
    monkeypatch.setattr(service.time,'time',lambda:10.)
    monkeypatch.setattr(service.time,'time_ns',lambda:10000000000)
    monkeypatch.setattr(service,'_OPEN_ORDERS_CACHE',{'version':42,'payload':None})
    monkeypatch.setattr(service,'_OPEN_ORDERS_LAST_GOOD_ITEMS',{})
    monkeypatch.setattr(service,'_OPEN_ORDERS_SERVICES',{})
    def forbidden(*a,**kw):raise AssertionError('No external broker/workbook operation')
    monkeypatch.setattr(service,'_bybit_signed_post',forbidden)
    monkeypatch.setattr(service.httpx.AsyncClient,'request',forbidden)
    store=TrendlinePlanStore(tmp_path/'plans.json')
    order='37a826ad-5539-48d4-afd4-94b57be1fae8'
    p=store.create({**_payload('bybit',test_trade=True),'instrument':'XRPUSDT','action':'sell','stop_loss_ticks':25,'rr_target':'3','target_basis':'price_r'},now_ms=1000)
    p=store.arm(p['plan_id'],now_ms=1500)
    store.claim_trigger(p['plan_id'],{'trigger_timestamp_ms':2000,'trigger_price':'1.1006','trigger_kind':'touch'},now_ms=2000)
    store.begin_submission(p['plan_id'],execution_key=p['execution_key'],submission_refs={'calculation_context_id':'accepted-xrp','order_link_id':p['execution_key'],'position_idx':0},now_ms=2001)
    p=store.resolve_claim(p['plan_id'],status='submitted',outcome={'outcome':'executed','order_id':order},now_ms=2002)
    buy=store.arm(store.create({**_payload('bybit'),'instrument':'XRPUSDT'},now_ms=1000)['plan_id'],now_ms=1500)
    old=store.arm(store.create({**_payload('bybit'),'instrument':'XRPUSDT'},now_ms=1000)['plan_id'],now_ms=1500)
    store.claim_trigger(old['plan_id'],{'trigger_timestamp_ms':2000,'trigger_price':'1','trigger_kind':'touch'},now_ms=2000)
    store.begin_submission(old['plan_id'],execution_key=old['execution_key'],submission_refs={'calculation_context_id':'old-closed'},now_ms=2001)
    store.resolve_claim(old['plan_id'],status='submitted',outcome={'outcome':'executed','order_id':'old-903'},now_ms=2002)
    ctx=dict(broker='bybit',account='demo',category='linear',instrument='XRPUSDT',side='Sell',position_idx=0,settlement_currency='USDT',order_id=order,order_link_id=p['execution_key'],calculation_context_id='accepted-xrp',status='ACTIVE',order_type='market',stop_loss_ticks='25',take_profit_ticks='75',target_mode='rr',target_basis='price_r',risk_reward='3',risk_mode='percent',risk_value='1',timeframe='1m',is_test_trade=True,planned_entry_price='1.1006',planned_stop_price='1.1031',planned_target_price='1.0931',calculator_distance_tick_size='.0001',setup=None,pattern=None,ema=None,vwap=None,aths_atls=None,round_number=None)
    oldctx=dict(ctx,side='Buy',order_id='old-903',order_link_id=old['execution_key'],calculation_context_id='old-closed',status='CLOSED')
    service._save_trade_contexts([ctx,oldctx])
    monitor=SimpleNamespace(status=lambda:{'running':True},eligible=lambda pid:pid==buy['plan_id'])
    monkeypatch.setattr(service,'TRENDLINE_PLAN_STORE',store);monkeypatch.setattr(service,'TRENDLINE_EXECUTOR',monitor)
    position=dict(broker='Bybit',account='demo',category='linear',instrument='XRPUSDT',side='Sell',type='Position',id=0,position_idx=0,settlement_currency='USDT',size='791.5',entry_price='1.1009',current_price='1.1005',stop_loss='1.1031',take_profit='1.0931',status='OPEN',opened_at='1000',position_open_time='4002',position_updated_at='5000',execution_seq='99',timeframe=None,stop_loss_ticks=None,risk_reward=None)
    ake=dict(position,instrument='AKEUSDT',size='100',id='ake',side='Buy')
    fills=[dict(symbol='XRPUSDT',positionIdx=0,execType='Trade',execId='old-open',orderId='old-903',side='Buy',execQty='903.2',closedSize='0',execTime='2000',seq=40),dict(symbol='XRPUSDT',positionIdx=0,execType='Trade',execId='old-close',orderId='old-stop',side='Sell',execQty='903.2',closedSize='903.2',execTime='3000',seq=41)]
    fills += [dict(symbol='XRPUSDT',positionIdx=0,execType='Trade',execId='new-'+str(i),orderId=order,orderLinkId=p['execution_key'],side='Sell',execQty=qty,closedSize='0',execTime=str(4000+i),seq=50+i) for i,qty in enumerate(['395.7','395.8'])]
    mode=['complete'];calls=[]
    async def read(**kw):
        assert kw['path']=='/v5/execution/list' and kw['base_url']=='fixture-demo'
        params=kw['params'];assert params['symbol']=='XRPUSDT' and params['category']=='linear' and 'orderId' not in params and 'orderLinkId' not in params
        assert int(params['startTime'])==1000 and int(params['endTime'])==10000
        calls.append(copy.deepcopy(params));rows=copy.deepcopy(fills)
        if mode[0]=='conflicting':rows.append(dict(rows[-1],execQty='999'))
        if mode[0]=='aggregate':rows[-1]['orderId']='other-entry'
        if mode[0]=='wrong-slot':
            for r in rows:r['positionIdx']=1
        if mode[0]=='missing-close':rows=[r for r in rows if r['execId']!='old-close']
        if mode[0]=='closed-size':rows[-1]['closedSize']='1'
        if mode[0]=='missing-closed':rows[0].pop('closedSize')
        if mode[0]=='unsupported':rows[-1]['execType']='AdlTrade'
        if mode[0]=='future-snapshot':rows[-1]['execTime']='5001'
        if mode[0]=='ambiguous':rows[-1].update(execTime=rows[-2]['execTime'],seq=rows[-2]['seq'],side='Buy')
        if mode[0]=='repeated':return {'retCode':0,'result':{'list':rows,'nextPageCursor':'repeat'}}
        if mode[0]=='missing-list':return {'retCode':0,'result':{'nextPageCursor':''}}
        return {'retCode':0,'result':{'list':rows[2:] if not params.get('cursor') else rows[:2],'nextPageCursor':'older' if not params.get('cursor') else ''}}
    monkeypatch.setattr(service,'_bybit_signed_get',read)
    async def scenario():
        # Real signed-read adapter pagination feeds the canonical proof; no fabricated complete flag.
        token=service._OPEN_ORDERS_READ_SCOPE.set(True)
        try:
            native=copy.deepcopy(position);executions=await service._fetch_bybit_current_position_executions(native,base_url='fixture-demo',api_key='fixture',api_secret='fixture',end_time=10000)
            proof=service._bybit_position_execution_proof(native,executions)
            assert proof[0]==4000 and proof[2] and {r['orderId'] for r in proof[1]}=={order}
            assert len(calls)==2
            for change in ({'_execution_coverage':{}},{'source_stale':True},{'source_pending':True},{'account':'live'},{'position_idx':1},{'position_updated_at':'5001'},{'position_open_time':'3999'},{'size':'800'}):
                assert not service._bybit_position_execution_proof(dict(native,**change),executions)[2],change
            for invalid in ('conflicting','wrong-slot','missing-close','closed-size','missing-closed','unsupported','future-snapshot','ambiguous','repeated','missing-list'):
                mode[0]=invalid;candidate=copy.deepcopy(position)
                try:rows=await service._fetch_bybit_current_position_executions(candidate,base_url='fixture-demo',api_key='fixture',api_secret='fixture',end_time=10000)
                except ValueError:continue
                assert not service._bybit_position_execution_proof(candidate,rows)[2],invalid
            mode[0]='aggregate';candidate=copy.deepcopy(position)
            rows=await service._fetch_bybit_current_position_executions(candidate,base_url='fixture-demo',api_key='fixture',api_secret='fixture',end_time=10000)
            lifecycle=service._bybit_position_execution_proof(candidate,rows)[0]
            candidate['raw_refs']=service._bybit_position_calculator_refs(candidate,rows,lifecycle)
            assert service._lookup_trade_context_for_open_item(candidate) is None
            mode[0]='complete'
        finally:service._OPEN_ORDERS_READ_SCOPE.reset(token)
        owner=SimpleNamespace(loop=asyncio.get_running_loop(),revision=0,job=None,closed=False,reference_cache={})
        job=service._OpenOrdersJob(owner,[],'fixture',42);owner.job=job
        service._OPEN_ORDERS_SERVICES[asyncio.get_running_loop()]=owner
        source=dict(key='positions',core=True,meta=dict(broker='Bybit',account='demo',category='linear',source_type='positions',settlement_coin='USDT'),state='complete',run=1,last_success=service._open_orders_now(),last_success_at='1970-01-01T00:00:10Z',attempts=1,next_retry=0,errors=[],warnings=[],items=[copy.deepcopy(position),ake],previous=[])
        job.sources['positions']=source;job.publish();assert len(job.payload['items'])==4
        initial=next(r for r in job.payload['items'] if r.get('trendline_plan_id')==p['plan_id']);key=initial['display_id']
        release=asyncio.Event();waiting=asyncio.Event()
        async def funding(**kw):waiting.set();await release.wait();return []
        monkeypatch.setattr(service,'_fetch_bybit_open_funding_transactions_cached',funding)
        async def enrich():
            rows=[copy.deepcopy(position)]
            warnings=await service._enrich_bybit_open_position_funding(rows,base_url='fixture-demo',api_key='fixture',api_secret='fixture',account_context='demo')
            return {'items':rows,'errors':[],'warnings':warnings}
        entry=job.add('funding',dict(broker='Bybit',account='demo',category='account',source_type='settled funding'),enrich,core=False)
        try:
            await waiting.wait();assert entry['state']=='pending'
            items=job.payload['items'];assert len(items)==3 and job.version==42 and owner.job is job
            row=next(r for r in items if r.get('trendline_plan_id')==p['plan_id'])
            assert row['display_id']==key and not row['trendline_local'] and row['id']==0 and row['size']=='791.5'
            for k in ('entry_price','current_price','stop_loss','take_profit'):assert row[k]==position[k]
            assert row['stop_loss_ticks']=='25' and row['take_profit_ticks']=='75' and row['risk_reward']=='3' and row['target_mode_display']=='Price R' and row['risk_value_display']=='1%'
            assert row['planned_entry_price']=='1.1006' and row['classification_target'] and row['classification_values']['ema'] is None and row['is_test_trade']=='Yes'
            assert row.get('funding_paid') is None and any(r.get('id')=='ake' for r in items)
            assert any(r.get('trendline_plan_id')==buy['plan_id'] and r['status']=='Armed' for r in items)
            assert not any(r.get('trendline_plan_id')==old['plan_id'] for r in items)
            target=row['classification_target'];before=owner.revision
            saved=await service.save_open_order_classification({'target':target,'version':0,'changes':{'ema':'9'}})
            assert saved['version']==1 and saved['values']['ema']=='9' and owner.revision>before and job.version==42
            service._TRADE_CONTEXTS_CACHE.clear();accepted=next(c for c in service._load_trade_contexts() if c['order_id']==order)
            assert accepted['classification_overrides']['ema']=='9' and accepted['stop_loss_ticks']=='25' and accepted['target_basis']=='price_r'
            with pytest.raises(service.HTTPException) as stale:await service.save_open_order_classification({'target':target,'version':0,'changes':{'ema':'20'}})
            assert stale.value.status_code==409
            # Same native index on a different current cycle must invalidate a cell draft.
            changed=copy.deepcopy(row);changed['raw_refs']['lifecycle_started_at_ms']=6000
            assert service._classification_target(changed,accepted)!=target
            owner.job=None;service._OPEN_ORDERS_CACHE['payload']={'items':[changed]}
            with pytest.raises(service.HTTPException) as moved:await service.save_open_order_classification({'target':target,'version':1,'changes':{'ema':'20'}})
            assert moved.value.status_code==409
            owner.job=job
            revision=owner.revision;entry['run']+=1
            release.set();await entry['task'];assert owner.revision==revision  # superseded run cannot publish
        finally:
            release.set();await job.close()
    _run_fixture_loop(scenario())



def test_placeholder_classification_route_transaction_and_claim(tmp_path,monkeypatch):
    from types import SimpleNamespace
    from test_trendline_executor import _payload,_run_fixture_loop
    from render.trendline_plans import TrendlinePlanStore,TrendlinePlanError,TrendlinePlanPersistenceError
    service=master_service;clock=[10000]
    monkeypatch.setattr(service,'APP_PROFILE','local');monkeypatch.setattr(service.time,'time_ns',lambda:clock[0]*1000000)
    monkeypatch.setattr(service,'_OPEN_ORDERS_SERVICES',{});monkeypatch.setattr(service,'_OPEN_ORDERS_CACHE',{'version':7,'payload':{'items':[],'progress_revision':1}})
    monkeypatch.setattr(service,'_load_calculator_trade_contexts',lambda:[])
    store=TrendlinePlanStore(tmp_path/'plans.json');monkeypatch.setattr(service,'TRENDLINE_PLAN_STORE',store)
    monitor=SimpleNamespace(status=lambda:{'running':False},eligible=lambda _:False);monkeypatch.setattr(service,'TRENDLINE_EXECUTOR',monitor)
    p=store.authorize_live_and_arm(store.create({**_payload('bybit',test_trade=True),'account':'live'},now_ms=1000)['plan_id'],now_ms=2000)
    other=store.arm(store.create(_payload('bybit'),now_ms=1000)['plan_id'],now_ms=2000)
    def row(plan):return service._trendline_dashboard_rows([],plans=[plan],contexts=[])[0]
    async def save(target,version,changes):return await service.save_open_order_classification({'target':target,'version':version,'changes':changes})
    async def run():
        before=store.get(p['plan_id']);r=row(before);assert r['status']=='Paused' and r['classification_target_kind']=='trendline_plan'
        assert r['classification_capabilities']['ema'] and not r['classification_capabilities']['is_test_trade']
        result=await save(r['classification_target'],0,{'timeframe':'5m','ema':'9','pattern':'Channel','webhook_classification':'No'})
        updated=store.get(p['plan_id']);assert updated['classification_version']==1 and updated['classification_overrides']['ema']=='9'
        for key,value in before.items():
            if key not in {'classification_overrides','classification_version','classification_updated_at_ms'}:assert updated[key]==value,key
        assert updated['timeframe']==before['timeframe'] and updated['live_authorization']==before['live_authorization']
        assert store.get(other['plan_id'])==other
        result=await save(r['classification_target'],1,{'ema':'','pattern':None})
        restored=TrendlinePlanStore(store.path).get(p['plan_id']);assert restored['classification_overrides']['ema']=='' and restored['classification_overrides']['pattern']==''
        assert row(restored)['classification_values']['ema']=='' and result['values']['timeframe']=='5m'
        for target,version,changes in [(r['classification_target'],0,{'ema':'20'}),('trendline-plan:forged',2,{'ema':'20'}),(r['classification_target'],2,{'is_test_trade':False}),(r['classification_target'],2,{'stop_loss_ticks':25})]:
            with pytest.raises(service.HTTPException):await save(target,version,changes)
        raw=store.path.read_bytes()
        with monkeypatch.context() as patch:
            patch.setattr(store,'_write',lambda _:(_ for _ in ()).throw(TrendlinePlanPersistenceError('fixture write failure')))
            with pytest.raises(service.HTTPException):await save(r['classification_target'],2,{'ema':'20'})
        assert store.path.read_bytes()==raw
        with pytest.raises(TrendlinePlanError):store.update_classifications(p['plan_id'],{'ema':'20'},version=2,expected_revision=p['revision'],execution_key=p['execution_key'],broker='bybit',account='demo',now_ms=clock[0])
        # Metadata plus a valid risk edit remains a risk-only change; authorization rebinds only for risk.
        revised=store.update_armed_risk(p['plan_id'],{'rr_target':'3'},expected_revision=restored['revision'],confirm_live=True,now_ms=clock[0])
        assert service.TrendlinePlanExecutor._risk_only_change(before,revised)
        with pytest.raises(service.HTTPException):await save(r['classification_target'],2,{'ema':'20'})
        current=row(revised);await save(current['classification_target'],2,{'setup':'Pullback'})
        claim=store.claim_trigger(p['plan_id'],{'trigger_timestamp_ms':10000,'trigger_price':'100','trigger_kind':'touch'},now_ms=10000,expected_revision=revised['revision'],expected_execution_key=p['execution_key'])
        assert claim['plan']['classification_version']==3 and claim['plan']['classification_overrides']['setup']=='Pullback'
        with pytest.raises(service.HTTPException):await save(current['classification_target'],3,{'ema':'20'})
        exp=store.arm(store.create({**_payload('bybit'),'expiry_at_ms':11000},now_ms=1000)['plan_id'],now_ms=2000);target=row(exp)['classification_target'];clock[0]=12000
        with pytest.raises(service.HTTPException):await save(target,0,{'ema':'9'})
        for key in ('classification_overrides','classification_version','classification_updated_at_ms'):
            with pytest.raises(TrendlinePlanError):service._trendline_plan_payload({key:{}})
            with pytest.raises(TrendlinePlanError):store.create({**_payload('bybit'),key:{}},now_ms=1000)
    _run_fixture_loop(run())



def test_placeholder_classifications_mounted_handoff_and_ambiguous_save():
    import ast,inspect
    source=ast.parse(inspect.getsource(test_trendline_dashboard_browser_preserves_row_and_draft))
    harness=next(n.value.value for n in ast.walk(source) if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='harness' for t in n.targets))
    prefix=harness[:harness.index(' await flush();const hooks')].rsplit('(async()=>{',1)[0]
    harness=prefix+r"""
(async()=>{
 await flush();const hooks=window.__openOrdersTestHooks;
 const caps={timeframe:true,setup:true,pattern:true,ema:true,vwap:true,aths_atls:true,round_number:true,webhook_classification:true,is_test_trade:false};
 const base={...row,display_id:'trendline:bybit:demo:editable',trendline_plan_id:'editable',execution_key:'key',plan_revision:2,type:'Trendline plan',id:null,status:'Paused',trendline_local:true,classification_target:'trendline-plan:one',classification_target_kind:'trendline_plan',classification_version:0,classification_values:{timeframe:'1m',ema:null,pattern:null},classification_capabilities:caps};
 let current={...base};snapshot={version:1,progress_revision:2,items:[current],errors:[],warnings:[],pending:true};let phase='hold',releaseSave,posts=0,gets=0;
 const publishCurrent=p=>{current={...current,...p};snapshot={...snapshot,progress_revision:snapshot.progress_revision+1,items:[current]};};
 global.fetch=async(url,opts={})=>{
  if(opts.method!=='POST'){gets++;return reply(url.includes('/version')?{version:1,progress_revision:snapshot.progress_revision}:snapshot);}
  assert.strictEqual(url,'/api/open-orders/classification');posts++;const body=JSON.parse(opts.body);
  if(body.target.startsWith('trendline-plan:')){
   assert(!('is_test_trade' in body.changes));
   const saved={...current,classification_version:body.version+1,classification_values:{...current.classification_values,...body.changes}};
   if(phase==='ambiguous'){publishCurrent(saved);throw Error('Lost acknowledgement');}
   if(phase==='reject')return reply({detail:'Plan claimed; Reload'},409);
   await new Promise(r=>releaseSave=r);
   return reply({ok:true,version:saved.classification_version,values:saved.classification_values,item:saved,saved_target:body.target,publication:{version:1,progress_revision:3}});
  }
  assert.strictEqual(body.target,'broker-one');publishCurrent({classification_version:body.version+1,classification_values:{...current.classification_values,...body.changes}});
  return reply({ok:true,version:current.classification_version,values:current.classification_values,item:current});
 };
 await hooks.refresh('progress');const tr=tbody.children[0];assert(!find(tr.children[39],'Close'));assert(idle(cell(tr,'Test')).disabled);
 const ema=cell(tr,'EMA');idle(ema).click();change(select(ema),'9');find(ema,'Cancel').click();assert.strictEqual(posts,0);
 idle(ema).click();change(select(ema),'9');const input=select(ema);input.focus();const saving=find(ema,'Save').click();find(ema,'Save').click();assert.strictEqual(posts,1);
 publishCurrent({type:'Position',id:'position-one',status:'OPEN',trendline_local:false,classification_target:'broker-one',classification_target_kind:'broker',classification_capabilities:null,classification_version:1,classification_values:{timeframe:'1m',ema:'9',pattern:null},classification_plan_origin:{plan_id:'editable',metadata_version:1},entry_price:'1.1009',size:'791.5'});
 await hooks.refresh('progress');assert.strictEqual(tbody.children[0],tr);assert.strictEqual(select(ema),input);assert.strictEqual(document.activeElement,input);assert(find(ema,'Save').disabled);assert(find(tr.children[39],'Close'));
 releaseSave();await saving;assert.strictEqual(tbody.children[0],tr);assert.strictEqual(hooks.classificationRows.get(base.display_id).item.classification_target,'broker-one');assert.strictEqual(idle(ema).textContent,'9');
 const good=snapshot;snapshot={...snapshot,progress_revision:2,items:[base]};await hooks.refresh('progress');assert.strictEqual(hooks.classificationRows.get(base.display_id).item.type,'Position');snapshot=good;
 idle(ema).click();change(select(ema),'20');await find(ema,'Save').click();await hooks.refresh('progress');assert.strictEqual(idle(ema).textContent,'20');
 idle(ema).click();change(select(ema),'');await find(ema,'Save').click();await hooks.refresh('progress');assert.strictEqual(idle(ema).textContent,'\u2014');
 // An ambiguous plan acknowledgement is read once; no duplicate mutation.
 phase='ambiguous';publishCurrent({...base,display_id:'trendline:bybit:demo:other',trendline_plan_id:'other',classification_target:'trendline-plan:other',classification_version:0});await hooks.refresh('progress');const second=tbody.children[0],pattern=cell(second,'Pattern');idle(pattern).click();change(select(pattern),'channel');const count=posts,reads=gets;await find(pattern,'Save').click();assert.strictEqual(posts,count+1);assert.strictEqual(gets,reads+1);assert.strictEqual(idle(pattern).textContent,'Channel');
 // An unsaved draft cannot silently cross from local authority to a native target.
 idle(pattern).click();change(select(pattern),'range');const draft=select(pattern);draft.focus();publishCurrent({type:'Order',id:'other-order',trendline_local:false,classification_target:'broker-other',classification_target_kind:'broker',classification_capabilities:null});await hooks.refresh('progress');assert.strictEqual(select(pattern),draft);assert.strictEqual(document.activeElement,draft);assert(find(pattern,'Save').disabled);find(pattern,'Cancel').click();console.log('placeholder editor contracts passed');
})().catch(e=>{console.error(e);process.exitCode=1;});
"""
    headers=re.findall(r'<th>(.*?)</th>',master_service.OPEN_ORDERS_TEMPLATE)
    result=subprocess.run([shutil.which('node') or r'C:\Program Files\nodejs\node.exe','-e',harness,str(ROOT/'render/static/open_orders.js'),json.dumps(headers)],capture_output=True,text=True,timeout=30)
    assert result.returncode==0,result.stdout+result.stderr
    assert 'placeholder editor contracts passed' in result.stdout



def test_bybit_opened_current_cycle_in_mounted_brisbane_cell():
    import ast,inspect
    source=ast.parse(inspect.getsource(test_trendline_dashboard_browser_preserves_row_and_draft))
    original=next(n.value.value for n in ast.walk(source) if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='harness' for t in n.targets))
    prefix=original[:original.index(' await flush();const hooks')].rsplit('(async()=>{',1)[0]
    harness=prefix+r"""
(async()=>{
 await flush();assert.strictEqual(Intl.DateTimeFormat().resolvedOptions().timeZone,'America/New_York');
 const hooks=window.__openOrdersTestHooks,opened=tr=>cell(tr,'Opened').textContent;
 const snapshotTime='2026-11-11T00:00:00Z';
 const base={...row,broker:'Bybit',account:'demo',category:'linear',instrument:'AKEUSDT',type:'Position',id:'ake-position',side:'Buy',size:'100',entry_price:'1',current_price:'1.1',status:'OPEN',position_idx:0,opened_at:'1794216947244',position_open_time:'1794267809000',position_updated_at:'1794269000000',source_last_success_at:snapshotTime,raw_refs:{order_ids_complete:true,order_ids:['ake-opener'],lifecycle_started_at_ms:1794267808751}};
 const raw=JSON.stringify(base);hooks.render([base]);let tr=tbody.children[0];assert.strictEqual(opened(tr),'10/11/2026, 09:43:28');assert.strictEqual(JSON.stringify(base),raw);assert(find(tr.children[39],'Close'));
 const ema=cell(tr,'EMA');idle(ema).click();const focused=select(ema);change(focused,'20');focused.focus();hooks.render([{...base,current_price:'1.2'}]);assert.strictEqual(tbody.children[0],tr);assert.strictEqual(select(ema),focused);assert.strictEqual(document.activeElement,focused);find(ema,'Cancel').click();
 // Broker openTime fallback is not represented as a proved first fill.
 const xrp={...base,instrument:'XRPUSDT',id:'xrp-position',opened_at:1794218448504,position_open_time:1794268897625,raw_refs:{order_ids_complete:false}};
 hooks.render([base,xrp]);assert.strictEqual(opened(tbody.children[0]),'10/11/2026, 09:43:28');assert.strictEqual(opened(tbody.children[1]),'10/11/2026, 10:01:37');
 const planned={...xrp,display_id:'trendline:bybit:demo:plan',trendline_plan_id:'plan',trendline_local:true,type:'Trendline plan',id:null,status:'Armed',classification_target:null};
 hooks.render([planned]);tr=tbody.children[0];assert.strictEqual(opened(tr),'\u2014');assert.strictEqual(tr.children[39].children.length,0);
 const promoted={...xrp,display_id:planned.display_id,trendline_plan_id:'plan',trendline_local:false,classification_target:'native-target'};
 hooks.render([promoted]);assert.strictEqual(tbody.children[0],tr);assert.strictEqual(opened(tr),'10/11/2026, 10:01:37');assert(find(tr.children[39],'Close'));
 // Same-slot reopen keeps row identity but cannot retain the earlier opening time.
 const reopened={...promoted,position_open_time:1794269400000,position_updated_at:1794269500000,raw_refs:{},classification_target:'new-cycle-target'};
 hooks.render([reopened]);assert.strictEqual(tbody.children[0],tr);assert.strictEqual(opened(tr),'10/11/2026, 10:10:00');
 hooks.render([{...reopened,position_open_time:null}]);assert.strictEqual(tbody.children[0],tr);assert.strictEqual(opened(tr),'\u2014');
 // Opening proof arrives through normal enrichment, independent of funding.
 hooks.render([{...reopened,position_open_time:1794269400500,raw_refs:{order_ids_complete:true,order_ids:['new-opener'],lifecycle_started_at_ms:1794269399750},funding_paid:null}]);assert.strictEqual(opened(tr),'10/11/2026, 10:09:59');
 const pending={...base,type:'Order',id:'pending-order',opened_at:'1794268897625',position_open_time:1794267808751,raw_refs:base.raw_refs};
 hooks.render([pending]);tr=tbody.children[0];assert.strictEqual(opened(tr),'10/11/2026, 10:01:37');assert(find(tr.children[39],'Cancel'));
 const invalid=[null,undefined,'',0,'0',-1,1.5,'NaN',Infinity,Number.MAX_SAFE_INTEGER,9007199254740992,true,'2026-11-10T00:01:00Z','1794268897',1794269500001];
 for(const value of invalid){hooks.render([{...xrp,position_open_time:value,position_updated_at:1794269500000}]);assert.strictEqual(opened(tbody.children[0]),'\u2014',String(value));}
 hooks.render([{...xrp,position_open_time:1794268897625,position_updated_at:null,source_last_success_at:null}]);assert.strictEqual(opened(tbody.children[0]),'\u2014');
 hooks.render([{...xrp,position_open_time:1794268897625,position_updated_at:1794218448503}]);assert.strictEqual(opened(tbody.children[0]),'\u2014');
 hooks.render([{...xrp,position_open_time:1794268897625,source_last_success_at:'2026-11-08T00:00:00Z'}]);assert.strictEqual(opened(tbody.children[0]),'\u2014');
 // A malformed/future proof cannot replace valid native openTime.
 hooks.render([{...xrp,raw_refs:{order_ids_complete:true,order_ids:['wrong-proof'],lifecycle_started_at_ms:1794269500001}}]);assert.strictEqual(opened(tbody.children[0]),'10/11/2026, 10:01:37');
 // A genuinely old still-open cycle remains old; explicit zone handles midnight/date rollover.
 hooks.render([{...base,opened_at:Date.UTC(2018,0,1),position_open_time:Date.UTC(2019,0,1,0,0,1),raw_refs:{order_ids_complete:true,order_ids:['older'],lifecycle_started_at_ms:Date.UTC(2019,0,1)}}]);assert.strictEqual(opened(tbody.children[0]),'01/01/2019, 10:00:00');
 hooks.render([{...xrp,position_open_time:Date.UTC(2026,10,9,14,0,0)}]);assert.strictEqual(opened(tbody.children[0]),'10/11/2026, 00:00:00');
 // Retained snapshots keep their stale presentation and diagnostic timestamp rules.
 hooks.render([{...base,source_stale:true,stale_reason:'Retained prior broker snapshot'}]);tr=tbody.children[0];assert.strictEqual(tr.className,'stale-row');assert.strictEqual(tr.title,'Retained prior broker snapshot');assert.strictEqual(opened(tr),'10/11/2026, 09:43:28');
 const other={...base,broker:'OANDA',category:'forex',instrument:'EUR_USD',id:'fx',opened_at:'2026-11-10T00:01:37.625Z',raw_refs:{}};
 hooks.render([other]);assert.strictEqual(opened(tbody.children[0]),new Date(other.opened_at).toLocaleString());
 console.log('Bybit Opened mounted cell assertions passed');
})().catch(e=>{console.error(e);process.exitCode=1;});
"""
    # Existing test harness runs only synthetic publications; TZ is child-scoped.
    env=dict(os.environ,TZ='America/New_York')
    headers=re.findall(r'<th>(.*?)</th>',master_service.OPEN_ORDERS_TEMPLATE)
    result=subprocess.run([shutil.which('node') or r'C:\Program Files\nodejs\node.exe','-e',harness,str(ROOT/'render/static/open_orders.js'),json.dumps(headers)],env=env,capture_output=True,text=True,timeout=30)
    assert result.returncode==0,result.stdout+result.stderr
    assert 'Bybit Opened mounted cell assertions passed' in result.stdout


def test_pepperstone_local_classification_identity_and_conflicts(_pepperstone_fill_state, monkeypatch):
    import copy
    service, market, target, fill_request, calls, reads = _pepperstone_fill_state
    # Existing fixture denies broker, HTTP, export and folder transports.
    def rows():
        service._TRADE_CONTEXTS_CACHE.clear()
        return service._pepperstone_local_tracker_rows()
    initial = service.TRADE_CONTEXTS_PATH.read_bytes()
    live = next(row for row in rows() if row['account']=='live')
    demo = next(row for row in rows() if row['calculation_context_id']=='shared' and row['account']=='demo')
    assert demo['classification_target'] != live['classification_target']
    fields={'timeframe':'15m','setup':'Breakout','pattern':'range','ema':'20','vwap':'Yes','aths_atls':'All-Time High','round_number':'Yes'}
    async def save(row, changes, version=None):
        return await service.save_open_order_classification(dict(target=row['classification_target'],version=row['classification_version'] if version is None else version,changes=changes))
    saved=_run_scoped_price_mock_io(save(demo, fields))
    assert saved['ok'] and saved['saved_target']==demo['classification_target']
    assert saved['version']==1 and saved['item']['id']==demo['id']
    assert saved['item']['classification_capabilities']['is_test_trade'] is False
    assert next(row for row in rows() if row['id']==live['id'])['classification_version']==0
    # Fresh disk/cache reload, same ID and saved annotations; original risk/target untouched.
    current=next(row for row in rows() if row['id']==demo['id'])
    assert current['classification_values']['timeframe']=='15m'
    assert current['risk_value_display']=='AUD 10' and current['risk_reward']=='2'
    assert current['planned_target_price']=='1.12'
    with pytest.raises(service.HTTPException) as exc:_run_scoped_price_mock_io(save(demo,{'setup':'Pullback'}))
    assert exc.value.status_code==409
    cleared=_run_scoped_price_mock_io(save(current,{key:'' for key in fields}))
    assert cleared['version']==2
    for key in fields:assert cleared['values'][key] in ('',None)
    assert next(row for row in rows() if row['id']==live['id'])['classification_version']==0
    for bad in ({'is_test_trade':False},{'webhook_classification':'No'},{'risk_value':'1'}):
        with pytest.raises(service.HTTPException) as exc:_run_scoped_price_mock_io(save(cleared['item'],bad))
        assert exc.value.status_code==400
    # Save failure cannot mutate in-memory saved values or durable bytes.
    before=service.TRADE_CONTEXTS_PATH.read_bytes();real_save=service._save_calculator_trade_contexts
    monkeypatch.setattr(service,'_save_calculator_trade_contexts',lambda *a,**k:(_ for _ in ()).throw(OSError('fixture write failure')))
    with pytest.raises(OSError):_run_scoped_price_mock_io(save(cleared['item'],{'setup':'Breakout'}))
    assert service.TRADE_CONTEXTS_PATH.read_bytes()==before
    monkeypatch.setattr(service,'_save_calculator_trade_contexts',real_save)
    records=service._load_calculator_trade_contexts();duplicate=copy.deepcopy(next(c for c in records if c.get('calculation_context_id')=='shared' and c.get('account')=='demo'))
    duplicate['calculation_context_id']=' shared '
    service._save_calculator_trade_contexts(records+[duplicate])
    assert next(row for row in rows() if row['id']==demo['id'])['classification_target'] is None
    with pytest.raises(service.HTTPException) as exc:_run_scoped_price_mock_io(save(cleared['item'],{'setup':'Breakout'}))
    assert exc.value.status_code==409
    service._save_calculator_trade_contexts(records)
    service._remove_pepperstone_local_tracking(target())
    with pytest.raises(service.HTTPException) as exc:_run_scoped_price_mock_io(save(cleared['item'],{'setup':'Breakout'}))
    assert exc.value.status_code==409
    # Market-fill revisions are independent of classification versions.
    market_row=next(row for row in rows() if row['calculation_context_id']=='market')
    market_saved=_run_scoped_price_mock_io(save(market_row,{'pattern':'channel'}))
    assert market_saved['item']['manual_fill_revision']==0
    assert service._record_pepperstone_local_fill(fill_request())['revision']==1
    assert next(row for row in rows() if row['id']==market_row['id'])['classification_version']==1
    assert not calls and not reads


def test_pepperstone_native_lifecycle_evidence_matrix():
    from datetime import datetime
    from render.pepperstone_lifecycle import lifecycle_updates, verified_snapshot

    now = int(datetime.fromisoformat("2026-11-27T18:00:00+10:00").timestamp())
    quote = int(datetime.fromisoformat("2026-11-27T16:42:10+10:00").timestamp())
    recorded = int(datetime.fromisoformat("2026-11-27T16:47:21+10:00").timestamp())
    opened = int(datetime.fromisoformat("2026-11-27T16:43:55+10:00").timestamp())
    closed = int(datetime.fromisoformat("2026-11-27T17:38:34+10:00").timestamp())
    exchange = 7200
    identity = "fixture-pepperstone-account"
    tracker = dict(broker="pepperstone", account="demo", account_identity=identity, category="forex",
                   instrument="USD_JPY", side="sell", order_type="market", local_tracking=True,
                   local_tracking_kind="pepperstone_calculator", quote_created_at_ms=quote * 1000,
                   planned_entry_price="159.341", planned_stop_price="159.391", planned_target_price="159.141",
                   planned_quantity_estimate="22000",
                   local_mt5_fill=dict(price="159.345", stop_price="159.395", target_price="159.145",
                                       recorded_at=recorded, provenance="manual_mt5"))
    entry = dict(id="338143640", position="434676758", order="434676758", symbol="USDJPY.a",
                 time_ms=(opened + exchange) * 1000, side="sell", entry=0, reason=0,
                 price="159.34500000", volume="0.22000000", sl="159.395", tp="159.145")
    exit_deal = dict(entry, id="338143700", order="434676800", side="buy", entry=1, reason=4,
                     price="159.39600000", time_ms=(closed + exchange) * 1000)
    snapshot = dict(schema=1, login=222222, server="Pepperstone-Demo", mode="demo", sampled_at=now,
                    since_ms=(now + exchange - 86400) * 1000, through_ms=(now + exchange) * 1000,
                    complete=True, positions=[], orders=[], deals=[entry, exit_deal])

    def result(rows, **overrides):
        def fingerprint(server, login):
            return identity if login == "222222" else "different-account"
        confirmed = verified_snapshot(dict(snapshot, **overrides), now=now, account_fingerprint=fingerprint)
        return lifecycle_updates(rows, confirmed, broker_ms_to_utc=lambda mt5: mt5 / 1000 - exchange,
                                 context_time=lambda stamp: stamp)

    for side in ("buy", "sell"):
        opposite = "sell" if side == "buy" else "buy"
        stop, target = ("159.295", "159.545") if side == "buy" else ("159.395", "159.145")
        manual = dict(tracker["local_mt5_fill"], stop_price=stop, target_price=target)
        for code, why in ((4, "stop_loss"), (5, "take_profit"), (3, "broker_close")):
            update = result([dict(tracker, side=side, local_mt5_fill=manual)], deals=[
                dict(entry, side=side, sl=stop, tp=target), dict(exit_deal, side=opposite, reason=code)])[0]
            assert update["local_mt5_position"]["order"] == "434676758"
            assert update["local_mt5_closure"]["reason"] == why
            assert update["local_mt5_closure"]["closed_at"] == closed
    for overrides in (
        {"positions": [entry["position"]]},
        {"orders": [entry["order"]]},
        {"deals": [entry]},
        {"deals": [entry, dict(exit_deal, volume="0.1")]},
        {"deals": [entry, dict(exit_deal, entry=2)]},
        {"deals": [entry, dict(exit_deal, side=entry["side"])]},
    ):
        assert "local_mt5_closure" not in result([tracker], **overrides)[0]
    for overrides in (
        {"complete": False}, {"sampled_at": now - 26}, {"positions": None},
        {"login": 333333}, {"mode": "live"}, {"deals": []}, {"deals": [exit_deal]},
        {"deals": [entry, exit_deal, entry]},
        {"deals": [entry, exit_deal, dict(entry, id="100", order="500", position="500")]},
    ):
        assert result([tracker], **overrides) == {}
    assert result([tracker, dict(tracker, calculation_context_id="competing")]) == {}
    limit = dict(tracker, order_type="limit", planned_stop_price="159.395", planned_target_price="159.145")
    assert result([limit])[0]["local_mt5_closure"]["reason"] == "stop_loss"
    for other in (dict(entry, sl="159.396"), dict(entry, tp="0"), dict(entry, volume="0.25")):
        assert result([tracker], deals=[other, exit_deal]) == {}
    # An already trusted broker reference remains sufficient when the broker
    # bracket differs from the calculator plan.
    direct = dict(tracker, order_id=entry["order"])
    assert result([direct], deals=[dict(entry, sl="159.396"), exit_deal])[0]["local_mt5_closure"]
    assert result([dict(tracker, order_type="limit", local_mt5_fill=None)], orders=["434676758"]) == {}
    assert result([dict(tracker, local_mt5_fill=None)]) == {}
    assert result([dict(tracker, account_identity=None)]) == {}
    assert result([dict(tracker, mt5_lifecycle_symbol="USDJPY.b")]) == {}
    assert result([dict(tracker, local_tracking_removed_at=recorded)]) == {}
    assert result([dict(tracker, local_mt5_closure={"existing": True})]) == {}
    binding = result([tracker], positions=[entry["position"]])[0]["local_mt5_position"]
    anchored = dict(tracker, local_mt5_position=binding)
    since_after_open = entry["time_ms"] + 1000
    # A long-held position can outlive the opening history window. A partial
    # close, missing close, or unexplained opening omission remains unresolved.
    assert result([anchored], since_ms=since_after_open, deals=[exit_deal])[0]["local_mt5_closure"]
    assert result([anchored], since_ms=since_after_open, deals=[dict(exit_deal, volume="0.10")]) == {}
    assert result([anchored], since_ms=since_after_open, deals=[]) == {}
    assert result([anchored], deals=[exit_deal]) == {}
    unrelated = dict(entry, id="101", position="501", order="501", price="159.344")
    assert result([tracker], positions=["501"], deals=[entry, exit_deal, unrelated])[0]["local_mt5_closure"]


def test_pepperstone_native_retirement_through_dashboard_and_statement_link(_pepperstone_reference_state, monkeypatch, tmp_path):
    from datetime import datetime, timezone
    service, market, target, _, forbidden, _, clock, _, _, _, _, http, quote, snapshot, drain = _pepperstone_reference_state
    when = lambda value: int(datetime.fromisoformat(value).timestamp())
    quote_at = when("2026-11-27T16:42:10+10:00")
    opened = when("2026-11-27T16:43:55+10:00")
    filled = when("2026-11-27T16:47:21+10:00")
    closed = when("2026-11-27T17:38:34+10:00")
    clock["wall"] = closed + 60
    from types import SimpleNamespace
    monkeypatch.setattr(service, "time", SimpleNamespace(**{**vars(service.time), "time": lambda: clock["wall"]}))
    monkeypatch.setattr(service, "_PEPPERSTONE_PRESETS_FOLDER", tmp_path / "terminal" / "MQL5" / "Presets")
    monkeypatch.setattr(service, "_TRADER_COMMON", tmp_path)
    monkeypatch.setattr(service, "_utc_now_iso", lambda: datetime.fromtimestamp(filled, timezone.utc).isoformat())
    closure_file = tmp_path / "LTT.Trader.terminal.lifecycle.json"
    fingerprint = service._mt5_account_fingerprint("Pepperstone-Demo", "222222")
    ticket = "434676758"
    opening = dict(id="338143640", position=ticket, order=ticket, symbol="USDJPY.a", side="sell", entry=0,
                   reason=0, time_ms=(opened + 7200) * 1000, price="159.345", volume="0.22", sl="159.395", tp="159.145")
    closing = dict(opening, id="338143700", order="434676800", side="buy", entry=1, reason=4,
                   time_ms=(closed + 7200) * 1000, price="159.397")
    def write(*, positions=None, deals=None, **overrides):
        raw = dict(schema=1, login=222222, server="Pepperstone-Demo", mode="demo",
                   sampled_at=clock["wall"], complete=True, positions=positions or [], orders=[],
                   since_ms=(quote_at + 7100) * 1000, through_ms=(clock["wall"]+7200)*1000,
                   deals=deals or [])
        closure_file.write_text(json.dumps(dict(raw, pid=11, created=22, observed_ms=10000,
                                                **overrides)), encoding="utf-8")
        heartbeat = tmp_path / "MT5DesktopAccount.11.22.trader.json"
        heartbeat.write_text(json.dumps({"login": overrides.get("login", 222222),
                                         "server": "Pepperstone-Demo", "observed_ms": 10001}), encoding="utf-8")

    tracker = dict(market, instrument="USD_JPY", symbol="USD_JPY", side="sell",
                   planned_entry_price="159.341", planned_stop_price="159.391", planned_target_price="159.141",
                   original_stop_distance="0.050", original_target_distance="0.200",
                   stop_loss_ticks="50", take_profit_ticks="200", risk_reward="4", risk_value="10",
                   quantity="22000", planned_quantity_estimate="22000", timeframe="5m", setup="Pullback",
                   pattern="range", is_test_trade=False, quote_created_at_ms=quote_at * 1000)
    write(positions=[ticket], deals=[opening])
    tracker.update(service._pepperstone_lifecycle_quote_scope("demo", {"mt5_symbol": "USDJPY.a"}))
    assert tracker["account_identity"] == fingerprint
    service._save_calculator_trade_contexts([tracker])
    recorded = service._record_pepperstone_local_fill(dict(target("market"), fill_price="159.345", revision=0))
    assert recorded["item"]["type"] == "MT5 tracked position"
    http["handler"] = lambda _: {"prices": [quote("USD_JPY", bid="159.567", ask="159.569")]}

    def advance():
        clock["mono"] += 6
        clock["wall"] += 6

    async def current_tracker():
        return next((item for item in (await snapshot())["items"] if item["id"] == target("market")["id"]), None)

    async def scenario():
        try:
            await snapshot()
            await drain()
            current = await snapshot()
            row = next(item for item in current["items"] if item["id"] == target("market")["id"])
            assert row["current_price"] == "159.568"
            assert row["type"] == "MT5 tracked position"
            assert row["stop_loss"] == "159.395"
            assert row["planned_stop_price"] == "159.391"
            before = service._load_calculator_trade_contexts()[0]
            assert before["local_mt5_position"]["position"] == ticket

            for overrides in ({"sampled_at": clock["wall"] - 50}, {"complete": False}, {"login": 333333}):
                advance()
                write(deals=[opening, closing], **overrides)
                assert await current_tracker()
            advance()
            write(deals=[opening, closing])
            prior_revision = (await service.open_orders_version()).body
            assert json.loads(prior_revision)["progress_revision"] > current["progress_revision"]
            assert await current_tracker() is None
            saved = service._load_calculator_trade_contexts()[0]
            assert {k: v for k, v in saved.items() if k != "local_mt5_closure"} == before
            assert saved["local_mt5_closure"]["reason"] == "stop_loss"
            persisted = service.TRADE_CONTEXTS_PATH.read_bytes()
            await service._shutdown_open_orders_jobs()
            service._TRADE_CONTEXTS_CACHE.clear()
            closure_file.unlink()
            assert await current_tracker() is None
            assert service.TRADE_CONTEXTS_PATH.read_bytes() == persisted
            report = dict(account_label="PEPPERSTONE DEMO", symbol="USDJPY", side="SELL", source="pepperstone_mt5_statement",
                          raw_refs={"account_fingerprint": fingerprint, "opening_order_ids": [ticket]})
            # Native closure and dashboard inference do not promote a
            # manually paired opening to authoritative journal linkage.
            assert service._lookup_pepperstone_trade_context(report, require_identity=True) is None
            service._save_calculator_trade_contexts([dict(saved, order_id=ticket)])
            assert service._lookup_pepperstone_trade_context(report, require_identity=True)["calculation_context_id"] == "market"
            report["raw_refs"]["account_fingerprint"] = "unrelated"
            assert service._lookup_pepperstone_trade_context(report, require_identity=True) is None
        finally:
            await service._shutdown_open_orders_jobs()

    asyncio.run(asyncio.wait_for(scenario(), 20))
    assert forbidden == []


def _audusd_closure_case(service, terminal):
    """December 21 wire layout and deal sequence with disposable account and chart IDs."""
    from datetime import datetime, timezone
    import hashlib
    stamp = "2026.12.21 08:17:29"
    now = int(datetime.strptime(stamp, "%Y.%m.%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp())
    server, login, chart = "Pepperstone-Demo", 222222, "3679"
    owner = service._trader_fingerprint(f"{terminal}|{server}|{login}|{chart}")
    instance, attachment = "0123456789ABCDEF", "1234-1"
    command = "11111111-2222-4333-8444-555555555555"
    cid = "test_calculator_audusd"
    plan = "\r\n".join(["1797840256926769200", command, cid, "market", instance, attachment, owner,
                        str(login), server, "demo", chart, "AUDUSD.a", "1728", "134423135380024161",
                        "1797841457", "MagicNumber=91001", ""])
    prefix = f"TraderControl.v1.{instance}."
    files = {prefix + attachment + ".plan": plan,
             prefix + "command.json": json.dumps(dict(command_id=command, plan_hash=hashlib.sha256(plan.encode()).hexdigest(),
                 instance_id=instance, attachment_id=attachment, protocol_version=1, action="market")),
             prefix + "outcome." + command + ".txt": f"TraderDesktopOutcome1|{owner}|{command}|market|accepted|10009|452440412|TDM:{service._trader_fingerprint(command)}"}
    opening = dict(id="350519453", position="452440412", order="452440412", symbol="AUDUSD.a", side="buy",
                   entry=0, time_ms=1797847468051, reason=3, price="0.6476000000", volume="0.20000000",
                   sl="0.6472600000", tp="0.6479400000")
    closing = dict(opening, id="350522836", order="452444918", side="sell", entry=1, time_ms=1797847809678,
                   reason=4, price="0.6472600000", sl="0.0000000000", tp="0.0000000000")
    raw = dict(schema=1, login=login, server=server, mode="demo", sampled_at=now, pid=1728,
               created=134423135380024161, observed_ms=79376812, complete=True, since_ms=1794824249000,
               through_ms=1797848249000, orders=[], positions=[], deals=[opening, closing])
    ctx = dict(calculation_context_id=cid, broker="pepperstone", account="demo", category="forex", instrument="AUD_USD",
               side="buy", order_type="market", is_test_trade=True, status="QUOTED", local_tracking=True,
               local_tracking_kind="pepperstone_calculator", quote_created_at_ms=1797840257284,
               original_stop_distance="0.00034", original_target_distance="0.00034", planned_quantity_estimate="20000", planned_entry_price="0.64756", planned_stop_price="0.64722",
               planned_target_price="0.6479", local_mt5_fill=dict(price="0.6476", stop_price="0.64726",
               target_price="0.64794", recorded_at="2026-12-21T08:05:06.644079+00:00", revision=1, provenance="manual_mt5"))
    return ctx, raw, files, stamp


def test_audusd_controls_stopout_recovery(_pepperstone_reference_state, monkeypatch, tmp_path):
    from types import SimpleNamespace
    service, _, _, _, forbidden, _, clock, _, _, _, _, http, quote, snapshot, drain = _pepperstone_reference_state
    terminal = tmp_path / "terminal"
    ctx, raw, files, stamp = _audusd_closure_case(service, terminal)
    cid = ctx["calculation_context_id"]
    monkeypatch.setattr(service, "_PEPPERSTONE_PRESETS_FOLDER", terminal / "MQL5" / "Presets")
    monkeypatch.setattr(service, "_TRADER_COMMON", tmp_path)
    clock["wall"] = raw["sampled_at"]
    monkeypatch.setattr(service, "time", SimpleNamespace(**{**vars(service.time), "time": lambda: clock["wall"]}))
    source = tmp_path / "LTT.Trader.terminal.lifecycle.json"
    for name, content in files.items():
        (tmp_path / name).write_bytes(content.encode())
    heartbeat = tmp_path / f"MT5DesktopAccount.{raw['pid']}.{raw['created']}.trader.json"
    heartbeat.write_text(json.dumps(dict(login=raw["login"],server=raw["server"],observed_ms=raw["observed_ms"])))
    payload = json.dumps(raw, separators=(",", ":"))
    legacy = payload.replace('"sampled_at":'+str(raw["sampled_at"]), '"sampled_at":'+stamp)
    source.write_text(legacy)
    assert service._read_pepperstone_lifecycle_snapshot() is None
    service._save_calculator_trade_contexts([ctx])
    http["handler"] = lambda _: {"prices": [quote("AUD_USD", bid="0.64800", ask="0.64802")]}

    async def visible():
        clock["mono"] += 6
        return any(r.get("calculation_context_id")==cid for r in (await snapshot())["items"])

    async def scenario():
        try:
            assert await visible()
            await drain()
            for patch in ({"complete": False}, {"login": raw["login"]+1}, {"sampled_at": raw["sampled_at"]-60}):
                source.write_text(json.dumps(dict(raw, **patch)))
                assert await visible()
            opens = [d for d in raw["deals"] if d["id"]=="350519453"]
            source.write_text(json.dumps(dict(raw, deals=opens, positions=["452440412"])))
            assert await visible()
            monkeypatch.setattr(service, "_utc_now_iso", lambda: "2026-12-21T08:08:00+00:00")
            service._record_pepperstone_local_fill(dict(id=f"pepperstone-local:demo:{cid}", account="demo",
                                                        calculation_context_id=cid, fill_price="0.64761", revision=1))
            saved_override = service._load_calculator_trade_contexts()[0]["local_mt5_fill"]
            close = next(d for d in raw["deals"] if d["id"]=="350522836")
            source.write_text(json.dumps(dict(raw, deals=opens+[dict(close, volume="0.10")], positions=["452440412"])))
            assert await visible()
            source.write_text(payload)
            assert not await visible()
            saved = service._load_calculator_trade_contexts()[0]
            assert all(saved[k]==v for k,v in ctx.items() if k != "local_mt5_fill")
            assert saved["local_mt5_fill"] == saved_override and saved_override["revision"] == 2
            assert saved["order_id"]=="452440412" and saved["local_mt5_closure"]["closing_deals"]==["350522836"]
            assert saved["local_mt5_closure"]["reason"]=="stop_loss"
            assert saved["local_mt5_closure"]["closed_at"]==pytest.approx(1797840609.678, abs=.001, rel=0)
            report=dict(account_label="PEPPERSTONE DEMO",symbol="AUDUSD",side="BUY",
                        raw_refs=dict(account_fingerprint=saved["account_identity"],opening_order_ids=["452440412"]))
            assert service._lookup_pepperstone_trade_context(report,require_identity=True)["is_test_trade"]
            durable=service.TRADE_CONTEXTS_PATH.read_bytes()
            await service._shutdown_open_orders_jobs()
            service._TRADE_CONTEXTS_CACHE.clear()
            assert not await visible()
            assert service.TRADE_CONTEXTS_PATH.read_bytes()==durable
        finally:
            await service._shutdown_open_orders_jobs()
    asyncio.run(asyncio.wait_for(scenario(),20))
    assert not forbidden


def test_controls_retirement_authority_boundaries(_pepperstone_reference_state, monkeypatch, tmp_path):
    service = _pepperstone_reference_state[0]
    terminal = tmp_path / "terminal"
    ctx, raw, files, _ = _audusd_closure_case(service, terminal)
    monkeypatch.setattr(service, "_PEPPERSTONE_PRESETS_FOLDER", terminal / "MQL5/Presets")
    monkeypatch.setattr(service, "_TRADER_COMMON", tmp_path)
    for name, data in files.items():
        (tmp_path / name).write_bytes(data.encode())
    from render.pepperstone_lifecycle import verified_snapshot
    snap = verified_snapshot(raw, now=raw["sampled_at"], account_fingerprint=service._mt5_account_fingerprint)
    cid = ctx["calculation_context_id"]
    def commands():
        return service._retained_trader_commands({cid}).get(cid, [])
    scope, = commands()
    plan, = tmp_path.glob("*.plan")
    plan.write_bytes(plan.read_bytes()+b"x")
    assert commands()==[]
    plan.write_bytes(files[plan.name].encode())
    monkeypatch.setattr(service, "_PEPPERSTONE_PRESETS_FOLDER", tmp_path/"foreign/MQL5/Presets")
    assert commands()==[]
    monkeypatch.setattr(service, "_PEPPERSTONE_PRESETS_FOLDER", terminal/"MQL5/Presets")
    outcome, = tmp_path.glob("*.txt")
    for bad in (scope["id"],scope["owner"],"accepted","452440412","TDM:"):
        outcome.write_text(files[outcome.name].replace(bad,"invalid"))
        assert service._trader_opening_reference(ctx,scope,snap) is None
    outcome.write_text(files[outcome.name])
    for field in ("account","mode","symbol","instance","id"):
        assert service._trader_opening_reference(ctx,dict(scope,**{field:"other"}),snap) is None
    assert service._trader_opening_reference(ctx,scope,snap)["order_id"]=="452440412"
    # A prepared but never executed Controls plan does not block a genuine
    # client-side fill on the exact pinned account. Expert trades stay unresolved.
    outcome.unlink()
    scoped = dict(ctx, local_mt5_command=scope, account_identity=scope["account"],
                  mt5_lifecycle_symbol=scope["symbol"])
    monkeypatch.setattr(service, "_read_pepperstone_lifecycle_snapshot", lambda: snap)
    service._save_calculator_trade_contexts([scoped])
    service._reconcile_pepperstone_local_trackers()
    assert not service._load_calculator_trade_contexts()[0].get("local_mt5_closure")
    snap["groups"]["452440412"][0]["reason"] = 0
    service._reconcile_pepperstone_local_trackers()
    manual = service._load_calculator_trade_contexts()[0]
    assert manual["local_mt5_closure"]["reason"] == "stop_loss" and not manual.get("order_id")
    outcome.write_text(files[outcome.name])
    # Two commands for the same unpinned context cannot nominate one position.
    service._save_calculator_trade_contexts([ctx])
    monkeypatch.setattr(service, "_read_pepperstone_lifecycle_snapshot",lambda:snap)
    monkeypatch.setattr(service, "_retained_trader_commands",lambda ids:{cid:[scope,scope]})
    before=service.TRADE_CONTEXTS_PATH.read_bytes()
    service._reconcile_pepperstone_local_trackers()
    assert service.TRADE_CONTEXTS_PATH.read_bytes()==before


def test_trader_lifecycle_publication_uses_numeric_epoch():
    source=(ROOT/"mt5-clone/MQL5/Experts/Trader.mq5").read_text(encoding="utf-8-sig")
    body=source.split("void PublishDesktopLifecycle()",1)[1].split("\n}",1)[0]
    assert "datetime utc=TimeGMT()" in body
    assert r'\"sampled_at\":"+IntegerToString((long)utc)' in body

def _independent_price_fixture(monkeypatch,tmp_path,buy):
    import time,copy
    from shared import bybit_linear_exits as e
    service,state=_price_edit_fixture(monkeypatch,tmp_path,position=True,tiny=True,
                                      idx=0 if buy else 2,side="Buy" if buy else "Sell")
    credentials=("demo","dummy","secret","https://api-demo.bybit.com","DEMO_EXPLICIT")
    import bybit_credentials
    monkeypatch.setattr(bybit_credentials,"resolve_bybit_credentials_for",lambda _:credentials)
    monkeypatch.setattr(service,"resolve_bybit_credentials_for",lambda _:credentials)
    scope=e.scope_for("demo")
    book=e.ExitBook(tmp_path/"protection")
    monkeypatch.setattr(e,"ExitBook",lambda:book)
    monkeypatch.setattr(service,"_exit_jobs",{})
    raw=state["raw"]
    stop,target=("0.7652","0.7692") if buy else ("0.7698","0.7640")
    raw.update(positionStatus="Normal",avgPrice="0.7665",stopLoss=stop,takeProfit="",seq="44",size="743.1")
    row=state["row"]
    row.update(entry_price="0.7665",_price_broker=dict(raw),take_profit="",stop_loss=stop,
               _price_distance_unit="0.0001",source_stale=False,source_pending=False)
    entry=dict(symbol=raw["symbol"],positionIdx=raw["positionIdx"],side=raw["side"],
               qty=raw["size"],orderLinkId="entry",stopLoss=stop,orderStatus="Filled",orderId="opening",cumExecQty=raw["size"])
    key=book.register(scope,entry,target,"0.0001")
    now=time.time()
    book.update(key,oid="opening",target_id="owned",seq="44",status=e.READY,covered=raw["size"],verified=now,
                handover_at=now,terminal=True,opened=raw["size"],sent=now,position_seen=True,out="0",next=now+5)
    record,=book.all()
    monkeypatch.setitem(service._exit_jobs,key,True)
    close="Sell" if buy else "Buy"
    order=dict(symbol=raw["symbol"],side=close,positionIdx=raw["positionIdx"],orderId="owned",
               orderLinkId=record["limit"],orderType="Limit",timeInForce="GTC",orderStatus="New",
               reduceOnly=True,price=target,qty=raw["size"],leavesQty=raw["size"],cumExecQty="0")
    state.update(order=order,book=book,key=key,orders=[order])
    def stops():
        return [dict(symbol=raw["symbol"],positionIdx=raw["positionIdx"],side=close,orderId="independent-stop",
                     orderType="Market",stopOrderType="StopLoss",orderStatus="Untriggered",qty=raw["size"],
                     triggerPrice=raw["stopLoss"],triggerBy="IndexPrice")]
    class Sim:
        def __init__(self,scope):
            self.scope=scope
            self.client=self
        def close(self):
            pass
        def read(self,path,symbol,**kw):
            if path=="position/list":
                rows=[raw]
            elif kw.get("orderLinkId"):
                rows=[entry] if kw["orderLinkId"]=="entry" else state["orders"]
            elif kw.get("orderFilter")=="StopOrder":
                rows=stops()
            else:
                assert path=="order/realtime"
                rows=state["orders"]
            return {"list":copy.deepcopy(rows)}
        def send(self,*args):
            pytest.fail("No secondary create or resize allowed")
    monkeypatch.setattr(e,"ExitTransport",Sim)
    async def get(path,params,**kwargs):
        state["reads"].append((path,dict(params)))
        if path=="/v5/position/list":
            rows=[raw]
        else:
            assert path=="/v5/order/realtime"
            rows=stops() if params["orderFilter"]=="StopOrder" else state["orders"]
        return {"retCode":0,"result":{"category":"linear","list":copy.deepcopy(rows)}}
    async def market(url,path,params,**kwargs):
        item=dict(symbol=raw["symbol"],lastPrice="0.7683" if buy else "0.7655",
                  indexPrice="0.7665",markPrice="0.7665",priceFilter={"tickSize":"0.0001"})
        return {"result":{"list":[item]}}
    async def send(path,body,**kwargs):
        state["writes"].append((path,dict(body)))
        if state["mode"]=="reject":
            raise service.BybitSignedAPIError(path=path,ret_code=10001,ret_msg="rejected",recv_window="5000",
                                             http_status=200,response_body={})
        if path=="/v5/order/amend":
            assert set(body)=={"symbol","orderId","category","price"} and body["orderId"]=="owned"
            order["price"]=body["price"]
        else:
            assert path=="/v5/position/trading-stop" and "takeProfit" not in body
            assert body["positionIdx"]==raw["positionIdx"] and body["tpslMode"]=="Full"
            raw["stopLoss"]=body["stopLoss"]
        return {"retCode":0,"result":{"orderId":"owned"}}
    monkeypatch.setattr(service,"_bybit_signed_get",get)
    monkeypatch.setattr(service,"_bybit_signed_post",send)
    monkeypatch.setattr(service,"_bybit_market_get_async",market)
    service._enrich_price_edit(row)
    assert row["exit_ready"],row.get("exit_status")
    return service,state


def test_limit_price_long_recovery_and_save(monkeypatch,tmp_path):
    _exercise_limit_editor(monkeypatch,tmp_path,True)


def test_limit_price_short_recovery_and_save(monkeypatch,tmp_path):
    _exercise_limit_editor(monkeypatch,tmp_path,False)


def _exercise_limit_editor(monkeypatch,tmp_path,buy):
    import copy
    s,st=_independent_price_fixture(monkeypatch,tmp_path,buy)
    async def scenario():
        row,limit=st["row"],st["order"]
        async def refresh():
            return await s.refresh_open_order_price({"target":row["price_edit"]["target"]})
        # Replay the same position without independent ownership. A blank
        # field still cannot be treated as confirmed absence on legacy trades.
        old=dict(row)
        old.pop("exit_link")
        old.pop("exit_order_id")
        with pytest.raises(s.HTTPException) as conflict:
            await s._price_read(old,s._price_credentials(old))
        assert conflict.value.status_code==409 and "takeProfit" in conflict.value.detail
        fresh=await refresh()
        assert fresh["item"]["take_profit"]==limit["price"]
        assert fresh["item"]["_price_broker"]["takeProfit"]=="0"
        def body(item,field,value,op,mode="price"):
            info=item["price_edit"]
            return dict(target=info["target"],base=dict(info["levels"],unit=info["unit"]),
                        field=field,value=value,mode=mode,operation_id=op)
        new="0.769" if buy else "0.7635"
        request=body(fresh["item"],"take_profit",new,"operation_browser_0001")
        for mismatch in [dict(orderId="wrong"),dict(orderLinkId="other"),dict(reduceOnly=False),
                         dict(leavesQty="2"),dict(price="0.7"),dict(positionIdx=1),dict(side=row["side"])]:
            st["orders"]=[dict(limit,**mismatch)]
            with pytest.raises(s.HTTPException) as err:
                await s.amend_open_order(request)
            assert err.value.status_code==409 and not st["writes"]
        for missing in [[],[limit,dict(limit)]]:
            st["orders"]=missing
            with pytest.raises(s.HTTPException) as err:
                await refresh()
            assert err.value.status_code==409
        st["orders"]=[limit]
        before=dict(st["raw"])
        for change in (dict(size="1"),dict(stopLoss="0"),dict(seq="45"),dict(takeProfit="0.771")):
            st["raw"].update(change)
            with pytest.raises(s.HTTPException) as blocked:
                await s.amend_open_order(request)
            assert blocked.value.status_code==409 and not st["writes"]
            st["raw"].update(before)
        confirmed=await s.amend_open_order(request)
        assert confirmed["status"]=="confirmed",str(confirmed)[:210]
        assert confirmed["item"]["exit_ready"] and confirmed["item"]["take_profit"]==new
        assert (await s.amend_open_order(request))["status"]=="confirmed" and len(st["writes"])==1
        fixture=dict(initial=copy.deepcopy(row),fresh=fresh,request=request,confirmed=confirmed)
        again=await refresh()
        assert again["item"]["price_edit"]["levels"]["take_profit"]==new
        ticks=body(again["item"],"take_profit","35","second_limit_edit_001","ticks")
        updated=await s.amend_open_order(ticks)
        assert updated["status"]=="confirmed",str(updated)[:150]
        assert limit["price"]==("0.77" if buy else "0.763") and not st["raw"]["takeProfit"]
        old=limit["price"]
        sl=body(updated["item"],"stop_loss","0.7651" if buy else "0.7699","separate_stop_edit_01")
        changed=await s.amend_open_order(sl)
        assert changed["status"]=="confirmed" and changed["item"]["exit_ready"]
        assert limit["price"]==old and st["raw"]["stopLoss"]==sl["value"]
        st["mode"]="reject"
        rejected=await s.amend_open_order(body(changed["item"],"take_profit",new if buy else "0.762","rejected_target_001"))
        assert rejected["status"]=="rejected" and limit["price"]==old
        assert len(st["writes"])==4 and st["raw"]["takeProfit"]==""
        return fixture
    fixture=asyncio.run(scenario())
    if buy:
        _run_recovery_controls(fixture,stop=False)

def test_bybit_limit_recovery_mounted_dashboard(monkeypatch,tmp_path):
    """One browser, real routes, private ledger and an exchange with delayed order visibility."""
    import time, json, socket, subprocess, urllib.request, threading, copy
    import uvicorn,websocket, asyncio
    from shared import bybit_linear_exits as e
    s,state=_independent_price_fixture(monkeypatch,tmp_path,False)
    raw,limit,book=state["raw"],state["order"],state["book"]
    monkeypatch.setattr(s,"_OPEN_ORDERS_CACHE",dict(version=1))
    monkeypatch.setattr(s,"_OPEN_ORDERS_SERVICES",{})
    monkeypatch.setattr(s,"_PRICE_LOCKS",{})
    for name in ("_upsert_trade_context","_upsert_calculator_trade_context","_delete_pending_webhook",
                 "_schedule_dropbox_upload_state_backup","cache_bybit_demo_tpsl_request"):
        monkeypatch.setattr(s,name,lambda *args,**kw:None)
    monkeypatch.setenv("BYBIT_POSITION_MODE","one_way")
    monkeypatch.setattr(s,"_exit_jobs",{})
    monkeypatch.setattr(s,"_log_webhook_event",lambda *args,**kw:None)
    monkeypatch.setattr(s,"_PRICE_TARGETS",{})
    monkeypatch.setattr(s,"_PRICE_CONFIRMED",{})
    monkeypatch.setattr(s,"_PRICE_OPERATIONS_PATH",tmp_path/"ops.json")
    writes=[]
    submitted=[]
    delay=[]
    control=dict(mode="ok",empty=True)
    fixture=s._bybit_signed_post
    factory=e.ExitTransport
    scope=e.scope_for("demo")
    initial=book.all()[0]
    book.update(initial["key"],closed=True)
    async def lookup(symbol,*a,**kw):
        sym=symbol
        return dict(symbol=sym,_category="linear",priceFilter={"tickSize":"0.0001"})
    async def quotes(url,path,params,**kw):
        return {"result":{"list":[dict(symbol=params["symbol"],lastPrice="0.7608",bid1Price="0.7607",
                        ask1Price="0.7609",priceFilter={"tickSize":"0.0001"})]}}
    monkeypatch.setattr(s,"_bybit_lookup_symbol",lookup)
    monkeypatch.setattr(s,"_bybit_get_async",quotes)
    monkeypatch.setattr(s,"_bybit_market_get_async",quotes)
    monkeypatch.setattr(s,"credential_scope",lambda *args:scope)
    async def positions(*args,**kwargs):return [raw]
    async def wait(**kwargs):return raw
    monkeypatch.setattr(s,"_fetch_bybit_positions",positions)
    monkeypatch.setattr(s,"_wait_for_position_entry",wait)
    class Broker(factory):
        def read(self,path,symbol,**params):
            if control["empty"]:return {"list":[]}
            if path=="execution/list":
                return {"list":[dict(symbol=symbol,orderId="opening",side="Sell",execId="only-fill",
                                      execQty=raw["size"],execType="Trade",seq=raw["seq"],closedSize="0")]}
            if params.get("orderLinkId")==control["entry"]["orderLinkId"]:
                return {"list":[dict(control["entry"])]}
            if path=="order/realtime" and params.get("orderFilter")=="Order":
                return {"list":copy.deepcopy(state["orders"])}
            return super().read(path,symbol,**params)
        def send(self,action,body):
            assert action=="create" and not state["orders"] and body["reduceOnly"] is True
            assert body["side"]=="Buy" and body["orderType"]=="Limit" and body["timeInForce"]=="GTC"
            limit.update(body,orderId="limit-"+str(len(submitted)),leavesQty=raw["size"])
            state["orders"]=[limit]
            return dict(orderId=limit["orderId"],orderLinkId=body["orderLinkId"])
    monkeypatch.setattr(e,"ExitTransport",Broker)
    async def post(path,body,**kwargs):
        if path=="/v5/order/create":
            assert body["orderType"]=="Market" and body["slOrderType"]=="Market"
            assert "takeProfit" not in body and body["stopLoss"]=="0.7619"
            submitted.append(dict(body))
            control.update(empty=False,entry=dict(body,orderStatus="Filled",orderId="opening",cumExecQty=body["qty"]))
            return dict(retCode=0,result=dict(orderId="opening",orderLinkId=body["orderLinkId"]))
        assert path=="/v5/order/amend" and body["orderId"]==limit["orderId"]
        assert set(body)=={"category","symbol","orderId","price"}
        writes.append(body["price"])
        if control["mode"]=="reject":
            state["mode"]="reject"
            try:return await fixture(path=path,body=body,**kwargs)
            finally:state["mode"]="immediate"
        if control["mode"] in {"late","ambiguous"}:
            delay.append(body["price"])
            raise TimeoutError("ack lost")
        limit["price"]=body["price"]
        raw["seq"]=str(int(raw["seq"])+1)
        if control["mode"]=="lost":
            raise TimeoutError("lost after Bybit accepted")
        return {"retCode":0}
    monkeypatch.setattr(s,"_bybit_signed_post",post)
    def enter():
        control["empty"]=True
        state["orders"]=[]
        raw.update(seq=str(int(raw["seq"])+1),symbol="XRPUSDT",positionIdx=0,avgPrice="0.7605",size="617.4",
                   stopLoss="0.7619",takeProfit="",side="Sell")
        state["row"].update(id=0,position_idx=0,instrument=raw["symbol"],size=raw["size"])
        request=dict(symbol=raw["symbol"],action="sell",account="demo",quantity=raw["size"],order_type="market",
                     planned_entry_price="0.7605",entry_price="0.7605",stop_loss_price="0.7619",take_profit_price="0.7560")
        asyncio.run(s._place_bybit_order(request,request_id="isolated",invalidate_cache=False))
        r,=book.all()
        key=r["key"]
        monkeypatch.setitem(s._exit_jobs,key,True)
        book.update(key,oid="opening")
        book.reconcile(key,observe=False)
        book.update(key)  # The simulator has made the create visible.
        book.reconcile(key,observe=False)
        record,=book.all()
        assert record["status"]==e.READY,record["note"]
        assert record["target_id"]==limit["orderId"] and record["covered"]=="617.4"
        return key

    class Collector:
        async def snapshot(self,**kwargs):
            rows=[]
            if not control["empty"]:
                clean=dict(state["row"],_price_broker=dict(raw),_price_read_started=time.monotonic(),
                           current_price="0.7608",entry_price=raw["avgPrice"],stop_loss=raw["stopLoss"],take_profit="",
                           funding_paid=None,funding_received=None,net_funding=None)
                peer=dict(clean,type="Order",id=limit["orderId"],_price_broker=dict(limit),
                          side=limit["side"],source_key="sim/orders")
                for field in ("exit_link","exit_order_id","price_edit","exit_status","exit_ready"):
                    clean.pop(field,None)
                clean.update(source_key="sim/positions")
                s._pair_exit_evidence([clean,peer])
                rows=[s._enrich_price_edit(clean)]
                assert clean.get("exit_status"),clean["price_edit"]["reason"]
                clean.pop("_exit_peer",None)
            warning=dict(broker="Bybit",account="demo",source_type="settled funding",
                         message="Current position lifecycle start could not be established")
            return dict(items=rows,version=1,progress_revision=1,errors=[],pending=False,core_complete=True,
                        warnings=[warning,warning,dict(message="Check stop immediately",broker="Bybit",account="demo")])
    collector=Collector()
    monkeypatch.setattr(s,"_OpenOrdersService",lambda:collector)
    from fastapi import FastAPI
    from fastapi.responses import HTMLResponse,FileResponse
    app=FastAPI()
    for route in s.app.routes:
        if getattr(route,"path","") in {"/api/open-orders","/api/open-orders/price-refresh",
                    "/api/open-orders/amend","/api/open-orders/amend-status"}:
            app.router.routes.append(route)
    @app.get("/orders")
    def page():
        return HTMLResponse(s.OPEN_ORDERS_TEMPLATE.replace("{{OPEN_ORDERS_JS_URL}}","/static/open_orders.js"))
    @app.get("/static/open_orders.js")
    def asset():
        return FileResponse(ROOT/"render/static/open_orders.js")
    @app.get("/api/open-orders/version")
    def version():
        return dict(version=1,progress_revision=1)
    first=enter()
    sock=socket.socket()
    sock.bind(("127.0.0.1",0))
    origin="http://127.0.0.1:"+str(sock.getsockname()[1])
    http=uvicorn.Server(uvicorn.Config(app,lifespan="off",log_level="error",access_log=False,loop="asyncio"))
    server=threading.Thread(target=http.run,kwargs=dict(sockets=[sock]),daemon=True)
    server.start()
    edge=None
    ws=None
    profile=tmp_path/"isolated-edge"
    profile.mkdir()
    try:
        edge=subprocess.Popen([r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
             "--headless=new","--disable-background-networking","--disable-sync","--no-first-run",
             "--no-default-browser-check","--disable-gpu","--remote-debugging-port=0",
             "--user-data-dir="+str(profile),"about:blank"],stdout=subprocess.DEVNULL,stderr=(tmp_path/"devtools.log").open("wb"),
             creationflags=subprocess.CREATE_NO_WINDOW)
        deadline=time.monotonic()+30
        while time.monotonic()<deadline:
            assert edge.poll() is None, (tmp_path/"devtools.log").read_text(errors="replace")[:240]
            try:
                port=(profile/"DevToolsActivePort").read_text().splitlines()[0]
                if port:break
            except (OSError,IndexError):pass
            time.sleep(.1)
        else:pytest.fail((tmp_path/"devtools.log").read_text(errors="replace")[:270])
        with urllib.request.urlopen("http://127.0.0.1:"+port+"/json/list",timeout=5) as reply:
            page=next(t for t in json.load(reply) if t["type"]=="page")
        ws=websocket.create_connection(page["webSocketDebuggerUrl"],timeout=15,suppress_origin=True)
        serial=0
        def call(method,**params):
            nonlocal serial
            serial+=1
            ws.send(json.dumps(dict(id=serial,method=method,params=params)))
            while True:
                msg=json.loads(ws.recv())
                if msg.get("id")==serial:
                    assert "error" not in msg,msg.get("error")
                    return msg.get("result",{})
        def js(expr):
            res=call("Runtime.evaluate",expression=expr,returnByValue=True,awaitPromise=True)
            assert "exceptionDetails" not in res,str(res)[:330]
            return res["result"].get("value")
        def until(expr):
            end=time.monotonic()+12
            while time.monotonic()<end:
                if js(expr):return
                time.sleep(.12)
            pytest.fail(expr+" "+str(js("document.body.innerText.slice(-340)")))
        def reload():
            call("Page.navigate",url=origin+"/orders?cycle="+str(time.monotonic()))
            time.sleep(.25)
            until("!!document.querySelector('[aria-label=\"Edit Take Profit\"]')")
        def save(price):
            js("""document.querySelector('[aria-label="Edit Take Profit"]').click()""")
            js("""(()=>{const t=document.querySelector('input[aria-label^="Take Profit"]');
                 t.value='%s';t.dispatchEvent(new Event('input',{bubbles:true}));
                 [...t.parentNode.querySelectorAll('button')].find(b=>b.textContent==='Save').click()})()"""%price)
            until("document.body.innerText.includes('Saved') || document.body.innerText.includes('declined') || document.body.innerText.includes('Checking the existing')")
        reload()
        assert js("document.querySelector('[aria-label*=\"Funding unavailable\"]')!==null")
        assert js("document.body.innerText.includes('Check stop immediately')")
        save("0.7542")
        assert limit["price"]=="0.7542" and book.all()[0]["status"]==e.READY
        save("0.7539")
        control["mode"]="reject"
        save("0.7537")
        assert limit["price"]=="0.7539"
        control["mode"]="lost"
        reload()
        save("0.7535")
        assert book.all()[0]["target"]=="0.7535"
        control["mode"]="late"
        save("0.7533")
        assert len(writes)==5
        matches=[r for r in s._price_operations().values() if r["status"] not in {"confirmed","rejected"}]
        reserved,=matches
        ledger=book.all()[0]
        assert ledger["edit"]
        # Discard all volatile editors and locks. Reopen the real durable books.
        monkeypatch.setattr(s,"_PRICE_LOCKS",{})
        monkeypatch.setattr(s,"_PRICE_TARGETS",{})
        monkeypatch.setattr(s,"_PRICE_CONFIRMED",{})
        monkeypatch.setattr(e,"ExitBook",lambda:type(book)(book.path))
        # A matching old price cannot prove rejection, even after the edit window.
        ledger["edit"]["at"]-=40
        book.update(first,edit=ledger["edit"])
        book.reconcile(first,observe=True)
        assert book.all()[0]["status"]==e.HELP
        assert len(writes)==5
        # Exact readback arrives later; first model a conflicting duplicate.
        limit["price"]=delay.pop()
        raw["seq"]="121"
        state["orders"]=[limit,dict(limit,orderId="unowned",orderLinkId="foreign")]
        # Duplicate active orders must prevent read-only promotion.
        async def target_inventory():
            with pytest.raises(s.HTTPException):
                await s._verified_exit_levels(state["row"],raw,s._price_credentials(state["row"]),ledger)
        asyncio.run(target_inventory())
        assert s._price_operations()[reserved["operation_id"]]["status"]!="confirmed"
        state["orders"]=[limit]
        async def recover():
            # Keep the browser closed to prove polling needs no localStorage.
            call("Page.navigate",url="about:blank")
            reserved["retry_at"]=0
            s._price_store(reserved)
            task=asyncio.create_task(s._recover_managed_prices())
            try:
                for _ in range(80):
                    if s._price_operations()[reserved["operation_id"]]["status"]=="confirmed":
                        break
                    await asyncio.sleep(.05)
                assert s._price_operations()[reserved["operation_id"]]["status"]=="confirmed",s._price_operations()[reserved["operation_id"]]["message"]
            finally:
                task.cancel()
                await asyncio.gather(task,return_exceptions=True)
        asyncio.run(recover())
        assert len(writes)==5
        control["mode"]="ok"
        reload()
        save("0.7532")
        assert raw["stopLoss"]=="0.7619" and limit["timeInForce"]=="GTC" and limit["reduceOnly"]
        raw.update(size="0")
        state["orders"]=[]
        control["empty"]=True
        book.reconcile(first,observe=True)
        assert not book.all()
        enter()
        reload()
        save("0.7531")
        assert len(submitted)==2 and len(writes)==7
    finally:
        if ws:
            try:call("Browser.close")
            finally:ws.close()
        if edge and edge.poll() is None:
            if not ws and (profile/"DevToolsActivePort").exists():
                try:
                    with urllib.request.urlopen("http://127.0.0.1:"+port+"/json/version",timeout=3) as f:
                        browser=json.load(f)
                    private=websocket.create_connection(browser["webSocketDebuggerUrl"],timeout=5,suppress_origin=True)
                    private.send(json.dumps(dict(id=1,method="Browser.close")))
                    private.close()
                except OSError:
                    pass
            edge.wait(timeout=20)
        http.should_exit=True
        server.join(10)
        sock.close()


def test_recovery_cannot_run_entry_setup(monkeypatch,tmp_path):
    from shared import bybit_linear_exits as e
    s,st=_independent_price_fixture(monkeypatch,tmp_path,False)
    book,key=st["book"],st["key"]
    book.update(key,handover_at=None,status=e.WAIT,edit=dict(op="detached-test"))
    def no_setup(*args,**kwargs):
        pytest.fail("Recovery must never enter pre-handover setup")
    monkeypatch.setattr(book,"reconcile",no_setup)
    op=dict(status="unknown",row=st["row"],field="take_profit",price="0.7542",exit_key=key,
            operation_id="detached-test")
    for kind in ("Order","Position"):
        op["row"]=dict(st["row"],type=kind)
        assert asyncio.run(s._price_reconcile(op))["status"]=="unknown"
        op.update(retry_at=0)
    assert not st["writes"]
    assert book.all()[0]["edit"]["op"]=="detached-test"
