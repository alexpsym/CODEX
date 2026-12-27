"""Replay the legacy registry/worker split at the mounted tool's request boundary."""
import json
import os
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx

import bybit_credentials
from shared import bounce_control as control
from shared.bounce_sessions import publish_rows
from test_bounce_cancellation import app_at


def legacy_example(symbol, token, order, terminal):
    sid = "bb-" + token
    suffix = f"BB{token[:4].upper()}_{symbol}_ema_5"
    native = "BB" + suffix
    row = dict(id=sid, instrument=symbol, account="demo", broker="bybit", category="linear", side="Buy",
               interval="5", strategy="ema", status="running", running=True,
               started_at="2026-12-06T11:19:54.498157+00:00", order_link_id="BT" + suffix,
               order_id=order, stop_status="stop_pending", worker_fenced=True, submission_attempted=True)
    lines = ["MODE=demo BASE=https://api-demo.bybit.com CATEGORY=linear INTERVAL=5 TRIGGER_BY=LastPrice",
             f"SYMBOLS=['{symbol}']", "STRATEGIES=['ema']",
             f"POLL_SECONDS=2.0 EMA_LEN=9 VWAP_ANCHOR=session SIDE=Buy SESSION_ID={sid}",
             f"[CREATE] {symbol} {native} side=Buy trigger=0.00762 qty=11095",
             f"[ONE_SHOT_TERMINAL] broker=bybit instrument={symbol} session={sid} order={order} state={terminal}"]
    filled = dict(orderId=order, symbol=symbol, side="Buy", orderLinkId=native, orderStatus="Filled",
                  orderType="Market", reduceOnly=False, closeOnTrigger=False, createdTime="1796555996862",
                  cumExecQty="11095", qty="11095", avgPrice="0.007677")
    def page(rows):
        return dict(category="linear", list=rows, nextPageCursor="cursor" if rows else "")
    return dict(row=row, lines=lines, responses=dict(realtime=page([]), history=page([filled] if terminal=="triggered" else []),
                dated=page([]), position=page([dict(symbol=symbol, side="", size="0", positionIdx=0)]), execution=page([])))


def install_incidents(app, monkeypatch):
    capture = os.environ.get("LTT_ISOLATED_BOUNCE_CAPTURE")
    cases = json.loads(Path(capture).read_bytes())["sessions"] if capture else [
        legacy_example("ESPORTSUSDT", "e0123456789a", "11111111-abcd-abcd-abcd-111111111111", "triggered"),
        legacy_example("ZKCUSDT", "c0123456789a", "22222222-abcd-abcd-abcd-222222222222", "cancelled")]
    by_symbol = {case["row"]["instrument"]: case for case in cases}
    for case in cases:
        row = case["row"]
        path = app.SESSION_LOG_DIR / (row["id"] + ".log")
        path.write_text("\n".join(case["lines"]) + "\n", encoding="utf-8")
        row["log_path"] = str(path)
    app._save_bounce_traders([case["row"] for case in cases])
    calls = []
    def transport(client, method, url, **kwargs):
        assert method == "GET" and urlsplit(url).netloc == "api-demo.bybit.com"
        params = {k:v[0] for k,v in parse_qs(urlsplit(url).query).items()}
        p = urlsplit(url).path
        case = by_symbol[params["symbol"]]
        assert params["category"] == "linear"
        if p.startswith("/v5/order/"):
            assert params["orderId"] == case["row"]["order_id"]
        route = {"/v5/order/realtime":"realtime", "/v5/order/history":"dated" if "startTime" in params else "history",
                 "/v5/position/list":"position", "/v5/execution/list":"execution"}[p]
        calls.append((params["symbol"], route))
        return httpx.Response(200, json=dict(retCode=0, result=case["responses"][route]))
    monkeypatch.setattr(httpx.Client, "request", transport)
    monkeypatch.setattr(bybit_credentials, "resolve_bybit_credentials_for",
                        lambda mode: (mode, "fixture", "fixture-secret", "https://api-demo.bybit.com", "DEMO_EXPLICIT"))
    return by_symbol, calls


def verify_terminal(symbol, expected, monkeypatch, tmp_path):
    app = app_at(monkeypatch, tmp_path)
    cases, calls = install_incidents(app, monkeypatch)
    row = cases[symbol]["row"]
    sid = row["id"]
    with app.APP.test_client() as client:
        assert len(publish_rows(app._session_views(), [])) == 2
        response = client.post(f"/sessions/{sid}/stop").json
        print("Exact stop replay", symbol, response)
        assert response["status"] == expected, response
        assert all(item["instrument"] != symbol for item in publish_rows(app._session_views(), []))
        before = list(calls)
        assert client.post(f"/sessions/{sid}/stop").json["status"] == expected
        page = client.post("/", data=dict(action="dismiss", session_id=sid))
        assert b"Dismissed" in page.data
        assert calls == before
    reload = app_at(monkeypatch, tmp_path)
    with reload.APP.test_client() as client:
        assert sid not in {r["id"] for r in client.get("/status").json["activity"]}
    saved = next(r for r in reload._load_bounce_traders() if r["id"] == sid)
    assert saved["order_id"] == row["order_id"] and saved["order_link_id"] == row["order_link_id"]
    assert saved["submission_attempted"] and saved["worker_fenced"] and saved["stop_status"] == expected
    assert len(reload._load_bounce_traders()) == 2 and len(reload._session_views()) == 1


def test_legacy_cancelled_history(monkeypatch, tmp_path):
    verify_terminal("ZKCUSDT", "cancelled", monkeypatch, tmp_path)


def test_legacy_filled_history(monkeypatch, tmp_path):
    verify_terminal("ESPORTSUSDT", "filled", monkeypatch, tmp_path)


def test_legacy_unresolved_and_dismissal_fences(monkeypatch, tmp_path):
    app = app_at(monkeypatch, tmp_path)
    cases, calls = install_incidents(app, monkeypatch)
    zk = cases["ZKCUSDT"]
    sid = zk["row"]["id"]
    positions = zk["responses"]["position"]["list"]
    executions = zk["responses"]["execution"]["list"]
    with app.APP.test_client() as client:
        def check_pending():
            result = client.post("/", data=dict(action="stop-one", session_id=sid))
            assert b'notice error' in result.data and b'class="notice ok"' not in result.data
            seen = len(calls)
            refused = client.post("/", data=dict(action="dismiss", session_id=sid))
            assert b"Only a resolved terminal session" in refused.data and len(calls) == seen
            assert any(r["id"] == sid and r["can_stop"] and not r["can_dismiss"] for r in client.get("/status").json["activity"])
        positions[0].update(size="1", side="Buy")
        check_pending()
        positions[0].update(size="0", side="")
        executions.append({"execQty":"1"})
        check_pending()
        executions.clear()
        native_log = app.SESSION_LOG_DIR / (sid + ".log")
        native_log.write_text(native_log.read_text().replace("MODE=demo", "MODE=live"))
        check_pending()
        # Pre-marker rows may have only the obsolete launcher alias and no usable log.
        with monkeypatch.context() as isolated:
            from test_bounce_cancellation import BrokerFixture
            isolated.setattr(control, "broker_orders", lambda _: BrokerFixture())
            saved = app._load_bounce_traders()
            old = next(r for r in saved if r["id"] == sid)
            old.pop("submission_attempted")
            old.pop("order_id")
            app._save_bounce_traders(saved)
            check_pending()
        esp = cases["ESPORTSUSDT"]
        esp["responses"]["history"]["list"][0]["side"] = "Sell"
        rejected = client.post(f"/sessions/{esp['row']['id']}/stop").json
        assert rejected["pending"] and "ownership" in rejected["message"]


def check_mounted_history(app, monkeypatch, origin, navigate, wait_for, evaluate, received):
    cases, calls = install_incidents(app, monkeypatch)
    navigate("Page.navigate", url=origin + "/")
    frame = "document.getElementById('dashboard-workspace-frame')?.contentDocument"
    def row(doc, symbol):
        return f"[...({doc}?.querySelectorAll('tbody tr') || [])].find(r=>r.textContent.includes('{symbol}'))"
    zkc = row(frame, "ZKCUSDT")
    wait_for(f"""!!{zkc}?.querySelector('button[title^="Stop Bounce Trader"]')""")
    evaluate(f"""setTimeout(()=>{zkc}.querySelector('button[title^="Stop Bounce Trader"]').click(),0)""")
    wait_for(f"!{zkc} && !!{row(frame, 'ESPORTSUSDT')}")
    assert ("POST", "/apps/bybit_trigger_bounce_trader/sessions/" + cases["ZKCUSDT"]["row"]["id"] + "/stop") in received
    navigate("Page.navigate", url=origin + "/bounce/")
    esp = row("document", "ESPORTSUSDT")
    wait_for(f"{esp}?.querySelector('button')?.textContent==='Check stop'")
    evaluate(f"setTimeout(()=>{esp}.querySelector('button').click(),0)")
    wait_for(f"{esp}?.querySelector('button')?.value==='dismiss'")
    assert evaluate("document.querySelector('.notice.ok')?.textContent.includes('zero remaining position size')")
    before = list(calls)
    for symbol in ("ZKCUSDT", "ESPORTSUSDT"):
        target = row("document", symbol)
        wait_for(f"{target}?.querySelector('button')?.value==='dismiss'")
        evaluate(f"setTimeout(()=>{target}.querySelector('button').click(),0)")
        wait_for(f"document.querySelector('.notice.ok')?.textContent.includes('Dismissed') && !{target}")
    navigate("Page.navigate", url=origin + "/bounce/")
    wait_for("document.querySelector('#bounce-session-status') && document.querySelectorAll('#bounce-session-status tbody tr').length === 0")
    assert calls == before
    assert {r["stop_status"] for r in app._load_bounce_traders()} == {"filled", "cancelled"}
