import atexit
import contextlib
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from shared import bounce_control as control
from shared.bounce_sessions import WorkerStatus, publish_rows
from test_bounce_trader_one_shot import ROOT, _load_module

SID = "bb-c75529192f5e"
LINK = "BBBBC75529192F5E_XRPUSDT_ema_1"


def app_at(monkeypatch, tmp_path):
    app = _load_module("bounce_cancel_app", ROOT / "bybit_trigger_bounce_trader/app.py")
    atexit.unregister(app._cleanup_process)
    monkeypatch.setattr(app, "BOUNCE_TRADERS_PATH", tmp_path / "registry.json")
    monkeypatch.setattr(app, "CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(app, "SESSION_LOG_DIR", tmp_path / "logs")
    app.SESSION_LOG_DIR.mkdir(exist_ok=True)
    return app


def session(**values):
    return dict({"id": SID, "broker": "bybit", "account": "demo", "category": "linear", "instrument": "XRPUSDT",
                 "side": "Sell", "strategy": "ema", "status": "starting", "running": False,
                 "started_at": datetime.now(timezone.utc).isoformat(), "poll_seconds": "1",
                 "order_link_id": LINK, "lifecycle_version": 2, "is_test_trade": True}, **values)


def event(app, sid=SID, state="monitoring", **fields):
    with (app.SESSION_LOG_DIR / (sid + ".log")).open("a", encoding="utf-8") as log, contextlib.redirect_stdout(log):
        WorkerStatus(sid).publish(state, **fields)


class BrokerFixture:
    def __init__(self, orders=()):
        self.orders = list(orders)
        self.cancelled = []
        self.unavailable = False
        self.after_cancel = None
        self.error = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def read(self):
        if self.unavailable:
            raise OSError()
        return self.orders.pop(0) if len(self.orders) > 1 else self.orders[0] if self.orders else control.NativeOrder("missing")

    def cancel(self, order_id):
        self.cancelled.append(order_id)
        if self.after_cancel is not None:
            self.orders = [self.after_cancel]
        if self.error:
            raise self.error


def test_bounce_stop_legacy_xrp_after_reload(monkeypatch, tmp_path):
    """The old endpoint redirects without stopping a live worker absent from its process map."""
    app = app_at(monkeypatch, tmp_path)
    row = session(lifecycle_version=1, interval="1")
    app._save_bounce_traders([row])
    artifact = tmp_path / "fixture_worker.py"
    artifact.write_text("import json, time\n"
        "print('[BOUNCE_STATE] '+json.dumps(dict(session='bb-c75529192f5e', state='monitoring', at=time.time())), flush=True)\n"
        "time.sleep(60)\n", encoding="utf-8")
    monkeypatch.setattr(app, "BYBIT_WORKER_PATH", artifact)
    log = app.SESSION_LOG_DIR / (SID + ".log")
    broker = BrokerFixture()
    monkeypatch.setattr(control, "broker_orders", lambda row: broker)
    with log.open("x", encoding="utf-8") as stream:
        proc = subprocess.Popen([sys.executable, "-u", str(artifact)], stdout=stream, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + 15
            while not log.stat().st_size and time.monotonic() < deadline:
                time.sleep(.03)
            assert log.stat().st_size and proc.poll() is None
            assert SID not in app._session_processes
            with app.APP.test_client() as client:
                assert client.get("/status").json["sessions"][0]["status"] == "monitoring"
                if hasattr(app, "legacy_worker"):
                    from shared.bounce_process import log_users
                    print("Fixture legacy PID and exact log handles", proc.pid, log_users(log))
                    print("Fixture verified legacy process", app.legacy_worker(log, row["started_at"], Path(sys.executable), artifact))
                response = client.post(f"/sessions/{SID}/stop")
                assert response.is_json, "legacy endpoint silently redirected without stopping the detached worker"
                assert response.json["status"] == "stopped", response.json
                assert proc.wait(timeout=4) is not None
            event(app)  # Simulate an old or duplicated heartbeat.
            reload = app_at(monkeypatch, tmp_path)
            with reload.APP.test_client() as client:
                assert client.get("/status").json["activity"][0]["status"] == "stopped"
                assert client.post(f"/sessions/{SID}/stop").json["status"] == "stopped"
            assert broker.cancelled == []
            assert publish_rows(reload._session_views(), []) == []
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=5)


def test_bounce_stop_all_fences_managed_start_and_preserves_filled(monkeypatch, tmp_path):
    app = app_at(monkeypatch, tmp_path)
    second, filled, stale = "bb-a1b2c3d4e5f6", "bb-1a2b3c4d5e6f", "bb-f1e2d3c4b5a6"
    app._save_bounce_traders([session(), session(id=second, instrument="DIAUSDT"),
                             session(id=filled, status="filled", instrument="POWERUSDT"),
                             session(id=stale, lifecycle_version=1, instrument="STALEUSDT",
                                     started_at="2025-12-22T10:08:33.576509+00:00")])
    app._session_processes[SID] = SimpleNamespace(poll=lambda: None,
        terminate=lambda: pytest.fail("Managed worker should use the cooperative fence"))
    seen = []
    def connect(row):
        seen.append(row["id"])
        return BrokerFixture()
    monkeypatch.setattr(control, "broker_orders", connect)
    event(app, second)
    with app.APP.test_client() as client:
        first = client.get("/").get_data(as_text=True)
        assert first.index("ARM / START") < first.index("Sessions and history")
        assert 'value="stop-one"' in first and "Stop All" in first
        html = client.post("/", data={"action": "stop"}).get_data(as_text=True)
        assert "Stopped or cancelled 3" in html
        activity = {r["id"]: r for r in client.get("/status").json["activity"]}
    assert activity[filled]["status"] == "filled" and filled not in seen
    assert all(activity[sid]["status"] == "stopped" for sid in (SID, second, stale))
    monkeypatch.setenv("BOUNCE_CONTROL_PATH", str(app.BOUNCE_TRADERS_PATH))
    for sid in (SID, second):
        with pytest.raises(control.StopRequested), control.worker_mutation(sid):
            pytest.fail("Stopped worker was allowed to submit")
    app._session_processes.clear()


def test_bounce_stop_race_fences_submission_and_keeps_uncertainty(monkeypatch, tmp_path):
    app = app_at(monkeypatch, tmp_path)
    app._save_bounce_traders([session()])
    monkeypatch.setenv("BOUNCE_CONTROL_PATH", str(app.BOUNCE_TRADERS_PATH))
    broker = BrokerFixture()
    broker.unavailable = True
    monkeypatch.setattr(control, "broker_orders", lambda row: broker)
    replies = []

    def stop():
        with app.APP.test_client() as client:
            replies.append(client.post(f"/sessions/{SID}/stop").json)

    thread = threading.Thread(target=stop)
    try:
        with control.worker_mutation(SID):
            control.record_submission(SID)
            event(app, state="submitting", submission_attempted=True)
            thread.start()
            deadline = time.monotonic() + 5
            while not app._load_bounce_traders()[0].get("stop_status") and time.monotonic() < deadline:
                time.sleep(.02)
            with pytest.raises(control.StopRequested):
                control.record_submission(SID)
    finally:
        if thread.ident:
            thread.join(10)
    assert replies and replies[0]["pending"] is True and broker.cancelled == []
    broker.unavailable = False
    with app.APP.test_client() as client:
        assert client.post(f"/sessions/{SID}/stop").json["status"] == "stop_pending"
        projected = publish_rows(client.get("/status").json["activity"], [])
        assert len(projected) == 1 and projected[0]["status"] == "Bounce stop awaiting verification"
        assert projected[0]["bounce_can_stop"] and projected[0]["is_test_trade"] == "Yes"
        with pytest.raises(RuntimeError, match="unresolved"):
            app._start_bybit_session(app.DEFAULT_CONFIG, "XRPUSDT")


def test_bounce_stale_unmatched_legacy_holder_stays_unresolved(monkeypatch, tmp_path):
    from shared import bounce_process
    app = app_at(monkeypatch, tmp_path)
    row = session(lifecycle_version=1, started_at="2025-12-22T10:08:33.576509+00:00")
    app._save_bounce_traders([row])
    held = app.SESSION_LOG_DIR / (SID + ".log")
    held.write_text("legacy log", encoding="utf-8")
    monkeypatch.setattr(bounce_process, "log_users", lambda path: [(1000, 130000000000000000)])
    monkeypatch.setattr(bounce_process, "_worker_process", lambda *a, **k: pytest.fail("Unrelated process was touched"))
    monkeypatch.setattr(control, "broker_orders", lambda _: pytest.fail("Broker action without worker fence"))
    with app.APP.test_client() as client:
        answer = client.post(f"/sessions/{SID}/stop").json
        assert answer["status"] == "stop_pending"
        assert not app._load_bounce_traders()[0].get("worker_fenced")
        assert client.get("/status").json["activity"][0]["status"] == "stop_pending"


def test_bounce_pending_stop_once_and_fill_race(monkeypatch, tmp_path):
    app = app_at(monkeypatch, tmp_path)
    other = "bb-aaaaaaaaaaaa"
    app._save_bounce_traders([session(), session(id=other, instrument="POWERUSDT", order_link_id="other")])
    event(app, state="armed", submission_attempted=True, order_id="xrp-native")
    event(app, other, state="armed", submission_attempted=True, order_id="power-native")
    pending = control.NativeOrder("pending", "xrp-native")
    broker = BrokerFixture([pending])
    broker.error = TimeoutError()
    monkeypatch.setattr(control, "broker_orders", lambda row: broker if row["id"] == SID else pytest.fail("Unrelated scope accessed"))
    with app.APP.test_client() as client:
        assert client.post(f"/sessions/{SID}/stop").json["pending"]
        assert client.post(f"/sessions/{SID}/stop").json["pending"]
        assert broker.cancelled == ["xrp-native"]
        broker.orders = [control.NativeOrder("filled", "xrp-native")]
        assert client.post(f"/sessions/{SID}/stop").json["status"] == "filled"
    view = app._session_views()
    native = [dict(broker="Bybit", account="demo", category="linear", instrument="XRPUSDT", side="Sell",
                   type="Position", id="position", raw_refs={"order_ids_complete": True, "order_ids": ["xrp-native"]})]
    assert next(r for r in publish_rows(view, native) if r["instrument"] == "XRPUSDT")["type"] == "Position"
    assert broker.cancelled == ["xrp-native"]


def test_bounce_native_cancel_validates_bybit_and_oanda(monkeypatch, tmp_path):
    import bybit_credentials

    row = session(order_id="native", submission_attempted=True)
    mutations = []
    snapshot = {"orderId": "native", "orderLinkId": LINK, "symbol": "XRPUSDT", "side": "Sell",
                "orderType": "Market", "reduceOnly": False, "closeOnTrigger": False, "createdTime": int(time.time()*1000),
                "orderStatus": "Untriggered", "cumExecQty": "0", "triggerPrice": "0.7400"}
    monkeypatch.setattr(bybit_credentials, "resolve_bybit_credentials_for",
                        lambda mode: (mode, "test-key", "test-secret", "https://fixture.invalid", "DEMO_EXPLICIT"))
    def bybit(self, method, path, params):
        assert params["category"] == "linear" and params["symbol"] == "XRPUSDT" and params["orderId"] == "native"
        if method == "GET":
            return dict(category="linear", list=[dict(snapshot)])
        mutations.append((method, path, params))
        assert path == "/v5/order/cancel"
        snapshot["orderStatus"] = "Cancelled"
        return {}
    monkeypatch.setattr(control.BounceBybitTransport, "_request", bybit)
    assert control.reconcile_stop(row, lambda oid: None)["stop_status"] == "cancelled"
    assert len(mutations) == 1
    row.pop("cancel_attempted")
    row.pop("cancel_order_id")
    snapshot.update(side="Buy", orderStatus="Untriggered")
    assert control.reconcile_stop(row, lambda oid: None)["stop_status"] == "stop_pending"
    assert len(mutations) == 1
    snapshot.update(side="Sell", orderStatus="PartiallyFilled", cumExecQty="1")
    assert control.reconcile_stop(row, lambda oid: None)["stop_status"] == "stop_pending"
    assert len(mutations) == 1

    from shared import oanda_api
    monkeypatch.setattr(oanda_api, "_account_id", lambda _: "practice-1")
    monkeypatch.setattr(oanda_api, "_api_key", lambda _: "test-token")
    fx = session(id="oa-a1b2c3d4e5f6", broker="oanda", account_id="practice-1", instrument="EUR_USD",
                 category="forex", order_link_id="fx-owned", submission_attempted=True, order_id="123")
    base = dict(instrument="EUR_USD", units="-1", type="LIMIT", createTime=datetime.now(timezone.utc).isoformat())
    first = dict(base, id="123", state="CANCELLED", replacedByOrderID="124", clientExtensions={"id": "fx-owned"})
    replacement = dict(base, id="124", state="PENDING", replacesOrderID="123", clientExtensions={"id": "fx-owned-123"})
    cancellations = []
    def oanda(self, method, identity, suffix=""):
        if method == "PUT":
            cancellations.append((identity, suffix))
            replacement.update(state="CANCELLED")
            return {}
        return {"order": first if identity == "123" else replacement}
    monkeypatch.setattr(control.BounceOandaOrders, "_request", oanda)
    assert control.reconcile_stop(fx, lambda oid: None)["stop_status"] == "cancelled"
    assert cancellations == [("124", "/cancel")]
    assert control.reconcile_stop(dict(fx, account_id="practice-2"), lambda oid: None)["stop_status"] == "stop_pending"
    assert len(cancellations) == 1

def test_bounce_dashboard_close_routes_setup_but_position_close_stays_explicit(monkeypatch, tmp_path):
    import ast
    import re
    from test_open_orders_page import master_service as service
    from tools.run_ltt_regressions import NODE

    app = app_at(monkeypatch, tmp_path)
    app._save_bounce_traders([session()])
    event(app)
    with app.APP.test_client() as client:
        initial = publish_rows(client.get("/status").json["activity"], [])
        page = client.get("/").get_data(as_text=True)
    assert page.index("ARM / START") < page.index("Sessions and history")
    assert "running-bounce-traders-panel" not in service.HTML_TEMPLATE
    assert '/merged/open-orders?_dashboard=1' in service.HTML_TEMPLATE
    position = dict(initial[0], type="Position", id="native-position", size=1, status="Filled")
    headers = re.findall(r"<th>(.*?)</th>", service.OPEN_ORDERS_TEMPLATE)
    existing = ast.parse((ROOT / "tests/test_open_orders_page.py").read_text(encoding="utf-8"))
    test = next(node for node in existing.body if isinstance(node, ast.FunctionDef)
                and node.name == "test_pepperstone_local_tracker_rows_render_and_refresh")
    stub = next(node.value.value for node in ast.walk(test) if isinstance(node, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == "harness" for t in node.targets))
    prefix = stub.split("const requests=[];")[0]
    harness = prefix + r"""
const calls=[], confirmed=[];
window.confirm=message=>{confirmed.push(message);return true;};
let stops=0;
global.fetch=async(url, opts={})=>{
  const method=opts.method||'GET';
  calls.push([url,method]);
  let payload=current;
  if(method==='POST'&&url.includes('/sessions/')){
    stops++;
    if(stops===2)current=payloads[1];
    payload={ok:true,pending:stops===1,status:stops===1?'stop_pending':'filled',message:'Broker evidence received.'};
  } else if(method==='POST'&&url==='/api/open-orders/close'){
    assert.equal(JSON.parse(opts.body).type,'Position');
    payload={ok:true};
  }
  return {ok:true,text:async()=>JSON.stringify(payload)};
};
eval(fs.readFileSync(process.argv[1],'utf8'));
const flush=async()=>{for(let i=0;i<8;i++)await new Promise(r=>setImmediate(r));};
const button=()=>tbody.children[0].children.at(-1).children.find(x=>x.tag==='button');
(async()=>{
  await flush();assert.equal(tbody.children.length,1);assert.equal(button().textContent,'Close');
  button().handlers.click();await flush();
  assert.equal(tbody.children.length,1);assert.equal(stops,1);
  button().handlers.click();await flush();
  assert.equal(stops,2);assert.equal(tbody.children.length,1);
  assert.equal(window.__openOrdersItems[0].type,'Position');
  button().handlers.click();await flush();
  assert.equal(confirmed.length,2);
  assert.deepEqual(calls.filter(x=>x[1]==='POST').map(x=>x[0]),[process.argv[2],process.argv[2],'/api/open-orders/close']);
})().catch(e=>{console.error(e);process.exitCode=1;});
"""
    url = f"/apps/bybit_trigger_bounce_trader/sessions/{SID}/stop"
    run = subprocess.run([str(NODE), "-e", harness, str(ROOT / "render/static/open_orders.js"), url],
        input=json.dumps(dict(headers=headers, payloads=[dict(items=initial, version=1, progress_revision=1),
                                          dict(items=[position], version=2, progress_revision=1)])),
        capture_output=True, text=True, timeout=18)
    assert run.returncode == 0, run.stdout + run.stderr

def test_bounce_mounted_edge_stop_controls(monkeypatch, tmp_path):
    import http.server
    from urllib.parse import parse_qs, urlsplit
    from urllib.request import urlopen

    import websocket
    from test_open_orders_page import master_service as service

    app = app_at(monkeypatch, tmp_path)
    monkeypatch.setattr(app, "APP_BASE_PATH", "/bounce")
    other, last = "bb-a1b2c3d4e5f6", "bb-1a2b3c4d5e6f"
    app._save_bounce_traders([session(interval="1", lifecycle_version=3,
                                      launch_settings={"ema_len":20, "risk_mode":"percent", "risk_value":1,
                                                       "sl_ticks":8, "rr_ratio":1}), session(id=other, instrument="DIAUSDT"),
                             session(id=last, instrument="THIRDUSDT")])
    for sid in (SID, other, last):
        event(app, sid)
    monkeypatch.setattr(service, "BOUNCE_TRADERS_PATH", app.BOUNCE_TRADERS_PATH)
    monkeypatch.setattr(service, "APP_PROFILE", "local")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    api = FastAPI()
    api.post("/api/open-orders/classification")(service.save_open_order_classification)
    native_broker = control.broker_orders
    monkeypatch.setattr(control, "broker_orders", lambda _: BrokerFixture())
    received = []
    errors = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.reply()

        def do_POST(self):
            self.reply()

        def log_message(self, *_):
            pass

        def reply(self):
            path = urlsplit(self.path).path
            received.append((self.command, path))
            status, mime = 200, "text/html"
            try:
                if path == "/":
                    body = service.HTML_TEMPLATE
                elif path == "/merged/open-orders":
                    body = service.OPEN_ORDERS_TEMPLATE.replace("{{OPEN_ORDERS_JS_URL}}", "/static/open_orders.js")
                elif path == "/static/open_orders.js":
                    body = (ROOT / "render/static/open_orders.js").read_text(encoding="utf-8")
                    mime = "text/javascript"
                elif path == "/api/open-orders/classification" and self.command == "POST":
                    raw = self.rfile.read(int(self.headers["Content-Length"]))
                    with TestClient(api) as client:
                        result = client.post(path, json=json.loads(raw))
                    status, mime, body = result.status_code, "application/json", result.text
                elif path.startswith("/api/open-orders"):
                    session_rows = app._session_views()
                    items = publish_rows(session_rows, [])
                    body = json.dumps(dict(items=items, version=4-len(items), progress_revision=1, core_complete=True))
                    mime = "application/json"
                elif path.startswith(("/bounce", "/apps/bybit_trigger_bounce_trader/sessions/")):
                    route = path.removeprefix("/bounce") if path.startswith("/bounce") else path.removeprefix("/apps/bybit_trigger_bounce_trader")
                    raw = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode()
                    form = {k:v[-1] for k,v in parse_qs(raw).items()}
                    with app.APP.test_client() as client:
                        reply = client.open(route or "/", method=self.command, data=form)
                    status, mime, body = reply.status_code, reply.content_type, reply.get_data(as_text=True)
                else:
                    body, mime = "{}", "application/json"
                data = body.encode()
                self.send_response(status)
                self.send_header("Content-Type", mime)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception as exc:
                errors.append((path, repr(exc)))
                raise

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    service_thread = threading.Thread(target=server.serve_forever, daemon=True)
    service_thread.start()
    profile = tmp_path / "edge-profile"
    profile.mkdir()
    stop_observing = threading.Event()
    observed = set()

    def observe_profile():
        for folder, directories, files in __import__("os").walk(profile):
            for name in (*directories, *files):
                path = Path(folder) / name
                if path not in observed:
                    observed.add(path)
                    sys.audit("ltt.browser_observed", str(path), name in directories)

    def watch_profile():
        while not stop_observing.wait(.05):
            observe_profile()

    watcher = threading.Thread(target=watch_profile, daemon=True)
    proc = None
    ws = None
    got_browser = False
    started = time.monotonic()
    with (tmp_path / "edge.log").open("wb") as log:
        try:
            watcher.start()
            binary = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
            proc = subprocess.Popen([str(binary), "--headless=new", "--disable-gpu", "--no-first-run",
                 "--no-default-browser-check", "--disable-background-networking", "--disable-component-update",
                 "--disable-extensions", "--disable-sync", "--no-proxy-server",
                 "--host-resolver-rules=MAP * ~NOTFOUND,EXCLUDE localhost,EXCLUDE 127.0.0.1", "--remote-debugging-port=0",
                 "--user-data-dir=" + str(profile), "about:blank"], stdout=log, stderr=subprocess.STDOUT,
                 creationflags=subprocess.CREATE_NO_WINDOW)
            limit = time.monotonic() + 25
            while True:
                try:
                    port = int((profile / "DevToolsActivePort").read_text().splitlines()[0])
                    break
                except (FileNotFoundError, ValueError, PermissionError, IndexError):
                    assert proc.poll() is None and time.monotonic() < limit, "Private Edge DevTools endpoint unavailable"
                    time.sleep(.05)
            with urlopen(f"http://127.0.0.1:{port}/json/list", timeout=5) as response:
                target = next(t for t in json.load(response) if t["type"] == "page")
            ws = websocket.create_connection(target["webSocketDebuggerUrl"], timeout=15, suppress_origin=True)
            seq = 0
            def devtools(method, **params):
                nonlocal seq
                seq += 1
                ws.send(json.dumps(dict(id=seq, method=method, params=params)))
                while True:
                    value = json.loads(ws.recv())
                    if value.get("method") == "Page.javascriptDialogOpening":
                        ws.send(json.dumps(dict(id=-1, method="Page.handleJavaScriptDialog", params={"accept": True})))
                    if value.get("id") == seq:
                        assert "error" not in value, value
                        return value["result"]

            def evaluate(js):
                result = devtools("Runtime.evaluate", expression=js, returnByValue=True)
                assert "exceptionDetails" not in result, result
                return result["result"].get("value")

            def wait_for(js):
                deadline = time.monotonic() + 14
                while not evaluate(js):
                    assert time.monotonic() < deadline, (js, received, errors, evaluate(
                        "({url:location.href,body:document.body?.innerText.slice(0,400)})"))
                    time.sleep(.08)

            devtools("Page.enable")
            origin = f"http://127.0.0.1:{server.server_port}"
            navigation = devtools("Page.navigate", url=origin + "/")
            assert not navigation.get("errorText"), navigation
            wait_for("!!document.getElementById('dashboard-workspace-frame')?.contentDocument?.querySelector('button[title^=\"Stop Bounce Trader\"]')")
            assert evaluate("!document.getElementById('running-bounce-traders-panel')")
            from test_bounce_particulars import check_mounted_edit
            check_mounted_edit(app, origin, devtools, wait_for, evaluate, SID)
            evaluate("""setTimeout(() => {
              const doc = document.getElementById('dashboard-workspace-frame').contentDocument;
              const row = [...doc.querySelectorAll('tbody tr')].find(r => r.textContent.includes('XRPUSDT'));
              row.querySelector('button[title^="Stop Bounce Trader"]').click();
            }, 0)""")
            wait_for("!document.getElementById('dashboard-workspace-frame').contentDocument.querySelector('tbody')?.textContent.includes('XRPUSDT')")
            assert ("POST", f"/apps/bybit_trigger_bounce_trader/sessions/{SID}/stop") in received
            devtools("Page.navigate", url=origin + "/bounce/")
            wait_for("!!document.querySelector('button[value=\"stop-one\"]')")
            assert evaluate("Boolean(document.querySelector('button[value=\"arm\"]').compareDocumentPosition(document.querySelector('#bounce-session-status')) & 4)")
            evaluate("setTimeout(()=>document.querySelector('button[value=\"stop-one\"]').click(),0)")
            wait_for("document.querySelector('h1')?.textContent==='Bounce Trader' && document.querySelectorAll('button[value=\"stop-one\"]').length===1")
            evaluate("setTimeout(()=>document.querySelector('button[value=\"stop\"]').click(),0)")
            wait_for("document.querySelector('.notice.ok')?.textContent.includes('Stopped or cancelled 1')")
            assert ("POST", "/bounce/sessions/stop-all") in received
            assert all(r["status"] == "stopped" for r in app._session_views())
            from test_bounce_terminal_history import check_mounted_history
            # Switch from the managed-worker fixture to terminal legacy entries.
            monkeypatch.setattr(control, "broker_orders", native_broker)
            check_mounted_history(app, monkeypatch, origin, devtools, wait_for, evaluate, received)
            assert not errors
            got_browser = True
            try:
                devtools("Browser.close")
            except websocket.WebSocketConnectionClosedException:
                pass
            assert proc.wait(timeout=12) == 0
        finally:
            if ws is not None:
                ws.close()
            if proc is not None and proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=5)
            stop_observing.set()
            watcher.join(timeout=4)
            observe_profile()
            server.shutdown()
            server.server_close()
            service_thread.join(timeout=4)
            print("Edge process", {"pid": proc.pid if proc else None, "exit": proc.returncode if proc else None,
                                   "elapsed": time.monotonic() - started, "verified": got_browser})

def test_bounce_verified_cancel_removes_only_matching_setup(monkeypatch, tmp_path):
    app = app_at(monkeypatch, tmp_path)
    app._save_bounce_traders([session()])
    event(app, state="armed", submission_attempted=True, order_id="xrp-native")
    broker = BrokerFixture([control.NativeOrder("pending", "xrp-native")])
    broker.after_cancel = control.NativeOrder("cancelled", "xrp-native")
    monkeypatch.setattr(control, "broker_orders", lambda _: broker)
    with app.APP.test_client() as client:
        assert client.post(f"/sessions/{SID}/stop").json["status"] == "cancelled"
    event(app, state="armed", order_id="xrp-native", submission_attempted=True)
    clone = app_at(monkeypatch, tmp_path)
    actual = dict(broker="Bybit", account="demo", category="linear", instrument="XRPUSDT", side="Sell",
                  type="Order", id="xrp-native", order_link_id=LINK)
    foreign = dict(actual, account="live")
    with clone.APP.test_client() as client:
        status = client.get("/status").json
        assert status["sessions"] == [] and status["activity"][0]["status"] == "cancelled"
        assert publish_rows(status["activity"], [actual, foreign]) == [foreign]
        assert client.post(f"/sessions/{SID}/stop").json["status"] == "cancelled"
    assert broker.cancelled == ["xrp-native"]
