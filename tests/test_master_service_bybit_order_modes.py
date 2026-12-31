import asyncio
import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
SPEC = importlib.util.spec_from_file_location(
    "render_master_service_bybit_modes", ROOT / "render" / "master_service.py"
)
master_service = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
sys.modules[SPEC.name] = master_service
SPEC.loader.exec_module(master_service)


class _DummyResponse:
    def __init__(self, payload=None):
        self._payload = payload or {
            "retCode": 0,
            "retMsg": "OK",
            "result": {"orderId": "oid-1", "orderLinkId": "link-1"},
        }

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


class _DummyAsyncClient:
    def __init__(self, *_args, **_kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def post(self, *_args, **_kwargs):
        return _DummyResponse()


@pytest.fixture
def bybit_order_mocks(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(master_service, "_log_webhook_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(master_service.httpx, "AsyncClient", _DummyAsyncClient)
    monkeypatch.setattr(
        master_service,
        "resolve_bybit_credentials_for",
        lambda mode: (mode, "k", "s", "https://api.test", "env"),
    )
    monkeypatch.setattr(master_service, "_upsert_trade_context", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(master_service, "_delete_pending_webhook", lambda _pid: False)
    monkeypatch.setattr(master_service, "_schedule_dropbox_upload_state_backup", lambda: None)




@pytest.fixture
def bybit_linear_market_mocks(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        master_service,
        "_bybit_lookup_symbol",
        lambda *_a, **_k: asyncio.sleep(0, result={"symbol": "BTCUSDT", "_category": "linear", "priceFilter": {"tickSize": "0.1"}}),
    )

    async def _fake_get_async(_base_url, path, _params, **_kwargs):
        if path == "/v5/market/tickers":
            return {"result": {"list": [{"symbol": "BTCUSDT", "lastPrice": "120", "bid1Price": "99.9", "ask1Price": "100.1"}]}}
        if path == "/v5/market/instruments-info":
            return {"result": {"list": [{"symbol": "BTCUSDT", "priceFilter": {"tickSize": "0.1"}}]}}
        return {"result": {"list": []}}

    monkeypatch.setattr(master_service, "_bybit_get_async", _fake_get_async)
@pytest.fixture
def isolated_leg(tmp_path,monkeypatch):
    from shared import bybit_linear_exits as exits
    scope=exits.credential_scope("demo","https://api-demo.bybit.com","fake","secret","DEMO_EXPLICIT")
    book=exits.ExitBook(tmp_path/"ledger")
    monkeypatch.setattr(master_service,"credential_scope",lambda *args:scope)
    monkeypatch.setattr(exits,"ExitBook",lambda:book)
    class Flat:
        def __init__(self,scope):
            self.client=self
        def close(self):
            pass
        def read(self,*args,**kwargs):
            return {"list":[]}
    monkeypatch.setattr(exits,"ExitTransport",Flat)
    return book


def test_place_bybit_order_planned_entry_uses_absolute_levels(bybit_order_mocks,bybit_linear_market_mocks,isolated_leg,monkeypatch):
    async def forbidden(**kwargs):
        pytest.fail("A detached TP must never invoke market TP")
    monkeypatch.setattr(master_service,"_set_bybit_trading_stop",forbidden)
    payload=dict(symbol="BTCUSDT",action="buy",quantity=1,account="demo",trade_mode="linear",order_type="market",
                 planned_entry_price=100,planned_stop_price=95,planned_target_price=110,level_anchor_mode="planned_entry")
    result=asyncio.run(master_service._place_bybit_order(payload,request_id="req-1"))
    intent,=isolated_leg.all()
    assert result["tpsl"]["status"]=="native_stop_attached_limit_pending"
    assert float(intent["target"])==110 and float(intent["stop"])==95


def test_place_bybit_order_actual_fill_rebases_offsets(bybit_order_mocks,bybit_linear_market_mocks,isolated_leg):
    payload=dict(symbol="BTCUSDT",action="buy",quantity=1,account="demo",trade_mode="linear",order_type="market",
                 tp_offset=9.0,sl_offset=-4.0,level_anchor_mode="actual_fill",
                 planned_stop_price=95,planned_target_price=110)
    asyncio.run(master_service._place_bybit_order(payload,request_id="req-2"))
    record,=isolated_leg.all()
    assert float(record["offset"])==9 and float(record["stop"])==95
    assert float(record["target"])==110


def test_place_bybit_order_surfaces_tpsl_failure(bybit_order_mocks,bybit_linear_market_mocks,monkeypatch,isolated_leg):
    async def forbidden(**kwargs):
        pytest.fail("No unprotected market entry")
    monkeypatch.setattr(master_service,"_bybit_signed_post",forbidden)
    payload=dict(symbol="BTCUSDT",action="buy",quantity=1,account="demo",trade_mode="linear",order_type="market",
                 tp_offset=10.0,sl_offset=-5.0)
    with pytest.raises(ValueError,match="absolute SL"):
        asyncio.run(master_service._place_bybit_order(payload,request_id="req-3"))
    assert not isolated_leg.all()


def test_place_bybit_market_order_uses_ioc_position_idx_and_tpsl(monkeypatch, isolated_leg):
    captured = {"body": None}

    monkeypatch.setattr(master_service, "_log_webhook_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        master_service,
        "resolve_bybit_credentials_for",
        lambda mode: (mode, "k", "s", "https://api.test", "env"),
    )
    monkeypatch.setattr(master_service, "_upsert_trade_context", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(master_service, "_delete_pending_webhook", lambda _pid: False)
    monkeypatch.setattr(master_service, "_schedule_dropbox_upload_state_backup", lambda: None)
    monkeypatch.setattr(
        master_service,
        "_bybit_lookup_symbol",
        lambda *_a, **_k: asyncio.sleep(0, result={"symbol": "BTCUSDT", "_category": "linear", "priceFilter": {"tickSize": "0.1"}}),
    )
    async def _fake_get_async(base_url, path, params, **_kwargs):
        if path == "/v5/market/tickers":
            return {"result": {"list": [{"symbol": "BTCUSDT", "lastPrice": "77343.8"}]}}
        return {"result": {"list": []}}
    monkeypatch.setattr(master_service, "_bybit_get_async", _fake_get_async)
    monkeypatch.setattr(
        master_service,
        "_wait_for_position_entry",
        lambda **_kwargs: asyncio.sleep(0, result={"size": "0.015", "avgPrice": "77343.8", "entryPrice": "77343.8", "positionIdx": 0}),
    )
    monkeypatch.setattr(
        master_service,
        "_fetch_bybit_positions",
        lambda **_kwargs: asyncio.sleep(0, result=[{"size": "0.015", "takeProfit": "76771", "stopLoss": "77490.9"}]),
    )
    monkeypatch.setattr(
        master_service,
        "_set_bybit_trading_stop",
        lambda **_kwargs: asyncio.sleep(0, result={"status": "ok"}),
    )

    class _Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def post(self, *_args, **kwargs):
            captured["body"] = kwargs.get("content")
            return _DummyResponse()

    monkeypatch.setattr(master_service.httpx, "AsyncClient", lambda *a, **k: _Client())

    asyncio.run(master_service._place_bybit_order(
        {
            "symbol": "BTCUSDT",
            "action": "sell",
            "quantity": "0.015",
            "account": "demo",
            "trade_mode": "linear",
            "order_type": "market",
            "stop_loss_price": "77490.9",
            "take_profit_price": "76771",
        },
        request_id="req-market",
    ))
    sent = master_service.json.loads(captured["body"])
    assert sent["timeInForce"] == "IOC"
    assert sent["positionIdx"] == 0
    assert sent["tpslMode"] == "Full"
    assert "tpOrderType" not in sent and "takeProfit" not in sent
    assert float(isolated_leg.all()[0]["target"])==76771
    assert sent["slOrderType"] == "Market"


@pytest.mark.asyncio
async def test_place_bybit_order_raises_structured_rejection(monkeypatch):
    monkeypatch.setattr(master_service, "_log_webhook_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        master_service,
        "resolve_bybit_credentials_for",
        lambda mode: (mode, "k", "s", "https://api.test", "env"),
    )
    monkeypatch.setattr(master_service, "_bybit_lookup_symbol", lambda *_a, **_k: asyncio.sleep(0, result=None))

    class _RejectResponse(_DummyResponse):
        def __init__(self):
            super().__init__(
                {
                    "retCode": 10001,
                    "retMsg": "request parameter error",
                    "retExtInfo": {"hint": "bad positionIdx"},
                    "result": {},
                }
            )

    class _Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def post(self, *_args, **_kwargs):
            return _RejectResponse()

    monkeypatch.setattr(master_service.httpx, "AsyncClient", lambda *a, **k: _Client())

    with pytest.raises(master_service.BybitOrderRejected) as exc:
        await master_service._place_bybit_order(
            {
                "symbol": "BTCUSDT",
                "action": "sell",
                "quantity": "0.015",
                "account": "demo",
                "trade_mode": "linear",
                "order_type": "market",
            },
            request_id="req-reject",
        )
    assert exc.value.ret_code == 10001
    assert "request parameter error" in exc.value.ret_msg


def test_bybit_linear_single_protected_entry_transport(bybit_order_mocks, bybit_linear_market_mocks, monkeypatch, tmp_path):
    from shared import bybit_linear_exits as exits
    scope = exits.credential_scope("demo","https://api-demo.bybit.com","fake","secret","DEMO_EXPLICIT")
    monkeypatch.setattr(master_service,"credential_scope",lambda *args:scope)
    factory = exits.ExitBook
    monkeypatch.setattr(exits,"ExitBook",lambda:factory(tmp_path/str(len(sent))))
    class Flat:
        def __init__(self, scope):
            self.client = self
        def close(self):
            pass
        def read(self,*args,**kwargs):
            return {"list":[]}
    monkeypatch.setattr(exits,"ExitTransport",Flat)
    sent = []
    market_get = master_service._bybit_get_async

    async def book(base, path, params, **kwargs):
        if path == "/v5/market/tickers":
            last = "101" if direction == "buy" else "99"
            return {"result":{"list":[dict(symbol="BTCUSDT",lastPrice=last,bid1Price=last,ask1Price=last)]}}
        return await market_get(base,path,params,**kwargs)

    monkeypatch.setattr(master_service,"_bybit_get_async",book)

    async def capture(**kwargs):
        assert kwargs["path"] == "/v5/order/create"
        sent.append(dict(kwargs["body"]))
        return {"retCode": 0, "result": {"orderId": "offline", "orderLinkId": sent[-1]["orderLinkId"]}}

    async def unexpected(**kwargs):
        pytest.fail("Attached protection must not start a second exit submission")

    monkeypatch.setattr(master_service, "_bybit_signed_post", capture)
    monkeypatch.setattr(master_service, "_place_bybit_reduce_only_limit", unexpected)
    monkeypatch.setattr(master_service, "_set_bybit_trading_stop", unexpected)
    async def observed_position(**kwargs):
        order = sent[-1]
        return dict(size="0.4", positionIdx=order["positionIdx"], side=order["side"],
                    symbol=order["symbol"], avgPrice="100", takeProfit=order["takeProfit"], stopLoss=order["stopLoss"])

    async def positions(**kwargs):
        return [await observed_position(**kwargs)]

    monkeypatch.setattr(master_service,"_wait_for_position_entry",observed_position)
    monkeypatch.setattr(master_service,"_fetch_bybit_positions",positions)
    monkeypatch.setenv("BYBIT_POSITION_MODE", "one_way")
    for direction, target, stop in (("buy","130","95"), ("sell","90","105")):
        for kind in ("limit", "market"):
            request = dict(symbol="BTCUSDT", action=direction, account="demo", quantity="1",
                           order_type=kind, entry_price="100", planned_entry_price="100",
                           target_basis="price_r", stop_loss_price=stop, take_profit_price=target)
            count = len(sent)
            asyncio.run(master_service._place_bybit_order(request, request_id="offline", invalidate_cache=False))
            assert len(sent) == count + 1
            order = sent[-1]
            assert order["positionIdx"] == 0 and order["side"] == direction.title()
            assert order["orderType"] == kind.title() and order["tpslMode"] == "Full"
            assert order["slOrderType"] == "Market" and "tpOrderType" not in order
            assert "takeProfit" not in order and order["stopLoss"] == stop
            record, = factory(tmp_path/str(count)).all()
            assert record["target"] == target and record["entry"] == order["orderLinkId"]
            assert "tpLimitPrice" not in order
            assert ("price" in order) == (kind == "limit")


def test_bybit_refuses_unbound_exit_before_entry(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("No credential lookup, transport or retry allowed")
    monkeypatch.setattr(master_service, "resolve_bybit_credentials_for", forbidden)
    monkeypatch.setattr(master_service, "_bybit_signed_post", forbidden)
    monkeypatch.setattr(master_service, "_log_webhook_event", forbidden)
    for instruction in [
        {"trade_mode":None, "tpOrderType":"Market"},
        {"trade_mode":"perp", "tpOrderType":"Market"},
        {"trade_mode":" spot ", "tpOrderType":"Market"},
        {"tpOrderType":"Market"}, {"tp_order_type":"Market"}, {"tpLimitPrice":"110"},
        {"take_profit_order_type":"Market"}, {"tpslMode":"Partial"},
        {"tpOrderType":"Market","tp_limit_price":"110"},
    ]:
        for side, target, stop in (("buy","110","95"),("sell","90","105")):
            for kind in ("limit","market"):
                payload = dict(symbol="BTCUSDT",action=side,account="demo",quantity=1,
                               order_type=kind,entry_price="100",stop_loss_price=stop,
                               take_profit_price=target,**instruction)
                for attempt in range(2):
                    state = {}
                    with pytest.raises(ValueError,match="Bybit"):
                        asyncio.run(master_service._place_bybit_order(payload,request_id="isolated",_request_state=state))
                    assert not state


def test_place_bybit_limit_order_with_attached_tpsl_does_not_wait_for_position_entry(bybit_order_mocks, bybit_linear_market_mocks, monkeypatch,isolated_leg):
    async def boom(**_kwargs):
        raise AssertionError("should not wait for position")
    monkeypatch.setattr(master_service, "_wait_for_position_entry", boom)
    payload={"symbol":"BTCUSDT","action":"buy","quantity":1,"account":"demo","trade_mode":"linear","order_type":"limit","entry_price":100,"stop_loss_price":95,"take_profit_price":110}
    result=asyncio.run(master_service._place_bybit_order(payload, request_id="req-limit"))
    assert result["tpsl"]["status"]=="native_stop_attached_limit_pending"
    assert float(isolated_leg.all()[0]["target"])==110
    assert (result.get("order") or {}).get("orderId")

@pytest.mark.asyncio
async def test_place_bybit_limit_order_requested_tpsl_without_absolute_levels_rejects_before_unprotected_create(bybit_order_mocks, bybit_linear_market_mocks, monkeypatch):
    called={"post":False}
    async def fake_post(**_kwargs):
        called["post"]=True
        return {"retCode":0,"result":{"orderId":"1"}}
    monkeypatch.setattr(master_service, "_bybit_signed_post", fake_post)
    payload={"symbol":"BTCUSDT","action":"buy","quantity":1,"account":"demo","trade_mode":"linear","order_type":"limit","entry_price":100,"tp_offset":"x"}
    with pytest.raises(ValueError):
        await master_service._place_bybit_order(payload, request_id="req-limit-2")
    assert called["post"] is False

@pytest.mark.asyncio
async def test_place_bybit_order_blocks_invalid_linear_levels_before_create(monkeypatch):
    called = {'post': 0}
    monkeypatch.setattr(master_service, '_log_webhook_event', lambda *args, **kwargs: None)
    monkeypatch.setattr(master_service, 'resolve_bybit_credentials_for', lambda mode: (mode,'k','s','https://api.test','env'))
    monkeypatch.setattr(master_service, '_bybit_lookup_symbol', lambda *_a, **_k: asyncio.sleep(0, result={'priceFilter': {'tickSize': '0.0001'}}))
    async def fake_get(base, path, params, **_kwargs):
        if path.endswith('tickers'):
            return {'result': {'list': [{'lastPrice': '0.4939'}]}}
        raise AssertionError(path)
    monkeypatch.setattr(master_service, '_bybit_get_async', fake_get)
    async def fake_post(**kwargs):
        called['post'] += 1
        return {'retCode': 0, 'result': {'orderId': 'x'}}
    monkeypatch.setattr(master_service, '_bybit_signed_post', fake_post)

    with pytest.raises(master_service.BybitPreSubmitValidationError):
        await master_service._place_bybit_order({'symbol':'PARTIUSDT','action':'buy','quantity':'1','account':'demo','trade_mode':'linear','order_type':'limit','price':'0.5313','stop_loss_price':'0.5276','take_profit_price':'0.5400'}, request_id='rid')
    assert called['post'] == 0


def test_market_submit_uses_planned_entry_validation_anchor_and_no_price(bybit_linear_market_mocks, monkeypatch, isolated_leg):
    captured = {"body": None}
    monkeypatch.setattr(master_service, "_log_webhook_event", lambda *a, **k: None)
    monkeypatch.setattr(master_service, "resolve_bybit_credentials_for", lambda mode: (mode, "k", "s", "https://api.test", "env"))
    monkeypatch.setattr(master_service, "_upsert_trade_context", lambda *_a, **_k: None)
    monkeypatch.setattr(master_service, "_delete_pending_webhook", lambda _pid: False)
    monkeypatch.setattr(master_service, "_schedule_dropbox_upload_state_backup", lambda: None)
    async def _market_get_async(_base_url, path, _params, **_kwargs):
        if path == "/v5/market/tickers":
            return {"result": {"list": [{"symbol": "BTCUSDT", "lastPrice": "79300", "bid1Price": "79299.9", "ask1Price": "79300.1"}]}}
        if path == "/v5/market/instruments-info":
            return {"result": {"list": [{"symbol": "BTCUSDT", "priceFilter": {"tickSize": "0.1"}}]}}
        return {"result": {"list": []}}
    monkeypatch.setattr(master_service, "_bybit_get_async", _market_get_async)
    monkeypatch.setattr(master_service, "_wait_for_position_entry", lambda **_k: asyncio.sleep(0, result={"size": "0.012", "avgPrice": "79300", "entryPrice": "79300", "positionIdx": 0}))
    monkeypatch.setattr(master_service, "_fetch_bybit_positions", lambda **_k: asyncio.sleep(0, result=[]))
    monkeypatch.setattr(master_service, "_set_bybit_trading_stop", lambda **_k: asyncio.sleep(0, result={"ok": True}))
    async def fake_post(**kwargs):
        captured["body"] = kwargs["body"]
        return {"retCode": 0, "retMsg": "OK", "result": {"orderId": "1", "orderLinkId": "l1"}}
    monkeypatch.setattr(master_service, "_bybit_signed_post", fake_post)
    payload = {"symbol":"BTCUSDT","action":"buy","quantity":"0.012","account":"demo","trade_mode":"linear","order_type":"market","entry_price":"79300","planned_entry_price":"79300","stop_loss_price":"78784.5","take_profit_price":"79669","level_anchor_mode":"actual_fill"}
    result = asyncio.run(master_service._place_bybit_order(payload, request_id="r1"))
    assert captured["body"]["orderType"] == "Market"
    assert captured["body"]["timeInForce"] == "IOC"
    assert "price" not in captured["body"]
    assert captured["body"]["tpslMode"] == "Full"
    assert "tpOrderType" not in captured["body"] and "takeProfit" not in captured["body"]
    assert float(isolated_leg.all()[0]["target"])==79669
    assert captured["body"]["slOrderType"] == "Market"
    assert result["submit_level_adjustments"]["entry_validation_source"] == "planned_entry_price"


@pytest.mark.asyncio
async def test_bybit_tpsl_rejects_when_tick_size_unavailable(monkeypatch):
    called = {"post": 0}
    monkeypatch.setattr(master_service, "_log_webhook_event", lambda *a, **k: None)
    monkeypatch.setattr(master_service, "resolve_bybit_credentials_for", lambda mode: (mode, "k", "s", "https://api.test", "env"))
    monkeypatch.setattr(master_service, "_bybit_lookup_symbol", lambda *_a, **_k: asyncio.sleep(0, result={"priceFilter": {}}))
    async def fake_post(**_kwargs):
        called["post"] += 1
        return {"retCode": 0, "result": {"orderId": "x"}}
    monkeypatch.setattr(master_service, "_bybit_signed_post", fake_post)
    with pytest.raises(master_service.BybitPreSubmitValidationError) as exc:
        await master_service._place_bybit_order({"symbol":"BTCUSDT","action":"buy","quantity":"0.01","account":"demo","trade_mode":"linear","order_type":"market","stop_loss_price":"78000","take_profit_price":"80000"}, request_id="rid-ts")
    assert exc.value.code == "BYBIT_TICK_SIZE_UNAVAILABLE"
    assert called["post"] == 0


def test_independent_limit_lifecycle(tmp_path, monkeypatch):
    from shared import bybit_linear_exits as e
    from time import perf_counter
    scope = e.credential_scope("demo","https://api-demo.bybit.com","dummy","isolated","DEMO_EXPLICIT")
    monkeypatch.setattr(e,"scope_for",lambda mode:scope)
    clock = [100.]
    symbol = "BTCUSDT"

    class Exchange:
        def __init__(self, side):
            self.scope = scope
            self.side = side
            self.inverse = "Sell" if side=="Buy" else "Buy"
            self.stop, self.price = ("90","121") if side=="Buy" else ("110","79")
            self.entry = dict(symbol=symbol,side=side,orderLinkId="owned",positionIdx=0,qty="10",
                              takeProfit=self.price,stopLoss=self.stop,category="linear",tpOrderType="Market")
            e.prepare(self.entry,self.price,self.stop)
            assert "takeProfit" not in self.entry and "tpOrderType" not in self.entry
            assert self.entry["slOrderType"]=="Market" and self.entry["tpslMode"]=="Full"
            self.entry.update(orderId="E",cumExecQty="0",orderStatus="New")
            self.target = self.error = None
            self.calls = []
            self.seq = 0
            self.fill(0)

        def fill(self,n,closed=0):
            self.seq += 1
            self.entry.update(cumExecQty=str(n),orderStatus="Filled" if n==10 else "PartiallyFilled" if n else "New")
            self.pos = dict(symbol=symbol,side=self.side,positionIdx=0,seq=self.seq,avgPrice="100",
                            positionStatus="Normal",size=str(n-closed),stopLoss=self.stop,tpslMode="Full")
            self.sl = dict(positionIdx=0,side=self.inverse,orderType="Market",qty=str(n-closed),
                           orderStatus="Untriggered",stopOrderType="StopLoss",triggerPrice=self.stop)
            if self.target:
                self.target.update(cumExecQty=str(closed),leavesQty=str(int(self.target["qty"])-closed),
                                   orderStatus="PartiallyFilled" if closed else "New")

        def read(self,path,sym,**query):
            assert sym==symbol
            if path=="position/list":
                return {"list":[self.pos]}
            if path=="execution/list":
                return {"list":[dict(symbol=symbol,execId="F",orderId="E",execQty=self.entry["cumExecQty"],
                                     side=self.side,execType="Trade",closedSize="0",seq=self.seq)]}
            assert path in {"order/realtime","order/history"}
            if query.get("orderLinkId")=="owned":
                return {"list":[self.entry]}
            if query.get("orderFilter")=="StopOrder":
                return {"list":[self.sl]}
            return {"list":[self.target] if self.target else []}

        def send(self,action,body):
            self.calls.append((action,body))
            if self.error=="offline":
                raise TimeoutError
            if action=="create":
                assert not self.target
                self.target = dict(body,orderId="T")
            else:
                assert body["orderId"]=="T"
                self.target.update(body)
            self.fill(int(self.entry["cumExecQty"]),int(self.target.get("cumExecQty",0)))
            if self.error=="lost":
                raise TimeoutError
            return dict(orderId="T",orderLinkId=body["orderLinkId"])

    for case,side in (("lost","Buy"),("offline","Sell"),("stale","Buy"),("partial","Sell"),("normal","Buy"),("cancel","Sell"),("stop","Buy"),("no_sl","Buy")):
        api = Exchange(side)
        path = tmp_path/case
        factory = e.ExitBook
        book = factory(path,clock=lambda:clock[0])
        key = book.register(scope,api.entry,api.price,"1")
        def step(observe=False):
            clock[0]+=6
            factory(path,clock=lambda:clock[0]).reconcile(key,api,observe=observe)
            return next(iter(book.all()),{})
        assert step()["status"]==e.PENDING and not api.calls
        api.fill(4 if case=="partial" else 10)
        api.error = case if case in {"offline","lost","stale"} else None
        if case=="stale":
            api.error="offline"
        start=perf_counter()
        if case=="no_sl":
            api.pos.update(stopLoss="0")
            assert step()["status"]==e.RETRY and not api.calls
            api.pos.update(stopLoss=api.stop)
        state=step()
        submitted=perf_counter()
        assert state["status"]!=e.READY
        action,payload=api.calls[0]
        assert action=="create" and payload["price"]==api.price and payload["qty"]==api.pos["size"]
        assert payload["timeInForce"]=="GTC" and payload["reduceOnly"] is True
        assert payload["side"]==api.inverse and payload["positionIdx"]==0 and payload["orderType"]=="Limit"
        assert "triggerPrice" not in payload
        api.error=None
        if case=="cancel":
            api.target.update(orderStatus="Cancelled")
            assert step()["status"]==e.HELP and len(api.calls)==1
            continue
        if case=="stale":
            api.pos["seq"]=1001
            assert step()["status"]==e.RETRY and step()["status"]==e.RETRY
            assert step()["status"]==e.HELP and len(api.calls)==1
            continue
        if case=="offline":
            step()
            assert api.calls[0]==api.calls[1]
        if case=="partial":
            assert step()["status"]==e.WAIT
            api.fill(10)
            assert step()["status"]==e.WAIT
            assert api.calls[-1][0]=="amend" and api.calls[-1][1]["qty"]=="10"
        current=step()
        assert current["status"]==e.READY, current["note"]
        if case=="normal":
            print("offline seconds to create and handover",submitted-start,perf_counter()-start)
        row=dict(type="Position",broker="Bybit",account="demo",category="linear",instrument=symbol,
                 side=side,position_idx=0,_price_broker=api.pos)
        assert e.for_account(book.all(),row)==current
        assert e.display(current,row,clock[0])==e.READY
        if case=="stop":
            api.pos["size"]="0"
            assert step(True)["status"]==e.RETRY
            api.target.update(orderStatus="Cancelled")
            assert not step(True) and not book.all() and len(api.calls)==1
            continue
        assert e.display(current,row,clock[0]+16)!=e.READY
        api.fill(10,3)
        row["_price_broker"]=api.pos
        assert e.display(current,row,clock[0])!=e.READY
        assert step(True)["covered"]=="7"
        assert api.sl["qty"]=="7" and api.target["leavesQty"]=="7"
        assert len(api.calls)==(2 if case in {"offline","partial"} else 1)
        api.pos["size"]="0"
        api.target.update(orderStatus="Cancelled" if case=="partial" else "Filled",cumExecQty="3" if case=="partial" else "10")
        assert not step(True) and not book.all()


def test_native_target_wire_and_entry_edits(tmp_path,monkeypatch):
    from shared import bybit_linear_exits as e
    from types import SimpleNamespace
    import bybit_credentials
    import httpx
    import json
    import time
    creds=("demo","dummy","isolated","https://api-demo.bybit.com","DEMO_EXPLICIT")
    monkeypatch.setattr(bybit_credentials,"resolve_bybit_credentials_for",lambda mode:creds)
    scope=e.scope_for("demo")
    posted=[]
    leg=dict(symbol="ETHUSDT",positionIdx=2,side="Sell",orderId="original",qty="2",cumExecQty="0",
             price="100",orderLinkId="trigger",stopLoss="105",orderStatus="New",takeProfit="0")
    def intercept(client,method,url,**kwargs):
        assert url.startswith(creds[3]+"/v5/")
        if method=="POST":
            assert url.endswith("/v5/order/create")
            posted.append(json.loads(kwargs["content"]))
            return SimpleNamespace(status_code=200,json=lambda:dict(retCode=0,result={"orderId":"T"}))
        assert method=="GET"
        rows=[leg] if "orderLinkId=trigger" in url else []
        return SimpleNamespace(status_code=200,json=lambda:dict(retCode=0,result={"list":rows}))
    monkeypatch.setattr(httpx.Client,"request",intercept)
    api=e.ExitTransport(scope)
    try:
        api.send("create",dict(symbol="ETHUSDT",positionIdx=2,side="Buy",orderType="Limit",timeInForce="GTC",
                               price="90",qty="2",reduceOnly=True,orderLinkId="known"))
    finally:
        api.client.close()
    assert posted==[dict(category="linear",symbol="ETHUSDT",positionIdx=2,side="Buy",orderType="Limit",
                         timeInForce="GTC",price="90",qty="2",reduceOnly=True,orderLinkId="known")]
    book=e.ExitBook(tmp_path/"pending")
    key=book.register(scope,leg,"90","1",owner="Trendline")
    book.reconcile(key)
    current,=book.all()
    assert current["status"]==e.PENDING
    view=e.snapshot(current,leg,False)
    assert view["takeProfit"]=="90" and leg["takeProfit"]=="0"
    op=dict(entry="100",stop_loss="105",take_profit="89")
    e.edit_intent(book,key,leg,"take_profit",op,"edit-a")
    book.reconcile(key,observe=True)
    assert book.all()[0]["target"]=="89" and len(posted)==1
    e.edit_intent(book,key,leg,"stop_loss",dict(op,stop_loss="108"),"edit-b")
    e.rejected_edit(book,key,"wrong-op")
    assert not book.all()[0]["edit"].get("rejected")
    # A rejection can race the supervisor reading the reservation.
    def concurrent_rejection(self,record,client,status,persist,observe):
        e.rejected_edit(book,key,"edit-b")
        status(e.HELP,"Simulated stale lease result",0)
    with monkeypatch.context() as patch:
        patch.setattr(e.ExitBook,"_step",concurrent_rejection)
        book.reconcile(key,observe=True)
    assert book.all()[0]["edit"]["rejected"] and book.all()[0]["status"]==e.WAIT
    book.reconcile(key)
    held,=book.all()
    assert held["status"]==e.PENDING and not held.get("edit") and held["stop"]=="105"
    leg.update(orderStatus="Cancelled")
    book.update(key,oid="original")
    book.reconcile(key)
    assert not book.all()
    leg.update(orderStatus="Untriggered",orderLinkId="bounce",orderId="conditional",triggerPrice="101")
    key=book.register(scope,leg,"89","1",owner="Bounce")
    book.update(key,amending=dict(qty="2",trigger="101",stop="105",target="88",at=time.time()))
    monkeypatch.setattr(e,"lookup",lambda client,symbol,link:dict(leg))
    book.reconcile(key)
    assert book.all()[0]["target"]=="88" and len(posted)==1


def test_linear_row_handover(monkeypatch,tmp_path):
    from shared import bybit_linear_exits as e
    import subprocess
    import shutil
    import json
    import time

    scope=e.credential_scope("demo","https://api-demo.bybit.com","dummy","secret","DEMO_EXPLICIT")
    monkeypatch.setattr(e,"scope_for",lambda _:scope)
    book=e.ExitBook(tmp_path/"exits")
    monkeypatch.setattr(e,"ExitBook",lambda:book)
    entry=dict(symbol="SOLUSDT",orderLinkId="only",positionIdx=1,side="Buy",qty="2",stopLoss="90")
    key=book.register(scope,entry,"119","1")
    raw=dict(symbol="SOLUSDT",positionIdx=1,side="Buy",size="2",avgPrice="100",stopLoss="90",
             takeProfit="0",seq=50,createdTime="900",tpslMode="Full")
    row=dict(type="Position",instrument="SOLUSDT",side="Buy",account="demo",category="linear",
             broker="Bybit",position_idx=1,_price_broker=raw,id="1",size="2",source_stale=False,source_pending=False)
    views=[]
    for state in [e.PENDING,e.WAIT,e.RETRY,e.READY,e.HELP]:
        book.update(key,status=state,seq="50",covered="2",verified=time.time(),target_id="target")
        item=master_service._enrich_price_edit(dict(row))
        assert item["exit_ready"]==(state==e.READY)
        if state==e.READY:
            assert item["take_profit"]=="119" and item["price_edit"]["levels"]["take_profit"]=="119"
            assert raw["takeProfit"]=="0"
            assert not master_service._enrich_price_edit(dict(row,source_stale=True))["exit_ready"]
        views.append(item)
    harness=r"""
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
const tbody=new Element('tbody'),table=new Element('table');table.querySelector=()=>tbody;
const elements={'open-orders-table':table};for(const id of ['open-orders-status','open-orders-empty','refresh-btn','open-orders-errors','open-orders-warnings'])elements[id]=new Element();
global.window={__OPEN_ORDERS_TESTING__:true,addEventListener(){}};
global.document={hidden:false,getElementById:id=>elements[id]||null,createElement:t=>new Element(t),addEventListener(){}};
global.BroadcastChannel=undefined;global.setInterval=()=>1;global.clearInterval=()=>{};
global.fetch=()=>new Promise(()=>{});
let expiry;
global.setTimeout=(cb,ms)=>{if(ms<=15000)expiry=cb;return 1;};
eval(fs.readFileSync(process.argv[1],'utf8'));
for(const item of JSON.parse(fs.readFileSync(0,'utf8'))){
  window.__openOrdersTestHooks.render([item],[],[]);
  assert.strictEqual(tbody.children.length,1);
  assert(tbody.children[0].textContent.includes(item.exit_status));
  if(item.exit_ready){
    assert(tbody.textContent.includes('other trades'));
    expiry();
    assert(!tbody.textContent.includes(item.exit_status));
  }
}
"""
    result=subprocess.run([shutil.which("node") or r"C:\Program Files\nodejs\node.exe","-e",harness,
                           str(ROOT/"render/static/open_orders.js")],input=json.dumps(views),
                           text=True,capture_output=True,timeout=15)
    assert result.returncode==0,result.stderr


def test_bounce_independent_wire(tmp_path,monkeypatch):
    # Load just the order sender without importing the command-line worker or its credentials.
    import ast
    import types
    from shared import bybit_linear_exits as e
    path=ROOT/"bybit_trigger_bounce_trader/bybit_trigger_bounce_trader.py"
    tree=ast.parse(path.read_bytes())
    tree.body=[f for f in tree.body if getattr(f,"name",None)=="_place_or_amend_conditional_market"]
    assert len(tree.body)==1
    scope=e.credential_scope("demo","https://api-demo.bybit.com","fake","secret","DEMO_EXPLICIT")
    book=e.ExitBook(tmp_path/"bounce")
    monkeypatch.setattr(e,"scope_for",lambda mode:scope)
    monkeypatch.setattr(e,"ExitBook",lambda:book)
    class Flat:
        def __init__(self,scope):
            self.client=self
        def close(self):
            pass
        def read(self,*args,**kwargs):
            return {"list":[]}
    monkeypatch.setattr(e,"ExitTransport",Flat)
    sent=[]
    def post(path,body,**kwargs):
        sent.append(body)
        assert path=="/v5/order/create"
        return {"result":{"orderId":"bounce-id","orderLinkId":body["orderLinkId"]}}
    noop=lambda *args,**kwargs:None
    context=dict(exits=e,MODE="demo",BASE_URL=scope.environment,API_KEY="fake",API_SECRET="secret",
                 CATEGORY="linear",POSITION_IDX=0,TRIGGER_BY="LastPrice",SESSION_ID="s",
                 _get_instrument_filters=lambda symbol:types.SimpleNamespace(tick_size=1),
                 _get_last_price=lambda symbol:99,entry_approach=noop,entry_wait_detail=noop,
                 execution_identity=noop,record_submission=noop,record_entry_plan=noop,
                 _signed_post=post,cache_bybit_demo_tpsl_request=noop,_last_order_link_by_symbol={})
    exec(compile(tree,str(path),"exec",flags=__import__("__future__").annotations.compiler_flag),context)
    fn=context[tree.body[0].name]
    fn(symbol="XYZUSDT",side="Buy",qty="2",trigger_price=100,trigger_direction=1,tp=114,sl=93,order_link_id="conditional")
    entry,=sent
    assert entry["orderType"]=="Market" and entry["triggerPrice"]=="100" and entry["stopLoss"]=="93"
    assert entry["slOrderType"]=="Market" and entry["tpslMode"]=="Full" and "takeProfit" not in entry
    record,=book.all()
    assert record["target"]=="114" and record["oid"]=="bounce-id"
    book.update(record["key"],closed=True)
    assert book.owns_entry("demo","XYZUSDT","conditional")



def test_exit_observation_preserves_collection(monkeypatch, tmp_path):
    from shared import bybit_linear_exits as e
    import time
    import json,subprocess,shutil
    service = master_service
    now = [5.]
    monkeypatch.setattr(service, "_open_orders_now", lambda: now[0])
    monkeypatch.setattr(service, "_OPEN_ORDERS_CACHE", {"version": 81})
    monkeypatch.setattr(service, "_OPEN_ORDERS_LAST_GOOD_ITEMS", {})
    monkeypatch.setattr(service, "_exit_jobs", {})
    monkeypatch.setattr(service, "_pepperstone_local_tracker_rows", lambda: [])
    monkeypatch.setattr(service, "_enrich_open_item_with_trade_context", lambda row: None)
    monkeypatch.setattr(service, "_PRICE_TARGETS", {})
    scope = e.credential_scope("demo","https://api-demo.bybit.com","dummy","secret","DEMO_EXPLICIT")
    monkeypatch.setattr(e,"scope_for",lambda _:scope)
    ledger=e.ExitBook(tmp_path/"orders")
    monkeypatch.setattr(e,"ExitBook",lambda:ledger)
    key=ledger.register(scope,dict(symbol="XRPUSDT",orderLinkId="E",positionIdx=0,side="Sell",
                                  qty="674.5",stopLoss="0.7694"),"0.7649","0.0001")
    ledger.update(key,status=e.READY,verified=time.time(),target_id="T",seq="4",covered="674.5")
    base=dict(category="linear",instrument="XRPUSDT",broker="Bybit",account="demo",position_idx=0)
    position=dict(base,type="Position",side="Sell",id="position",size="674.5",_price_broker=dict(
        symbol="XRPUSDT",positionIdx=0,side="Sell",size="674.5",seq=4,stopLoss="0.7694",
        takeProfit="0",avgPrice="0.7670",createdTime="1"))
    target=dict(base,type="Order",side="Buy",id="T",_price_broker=dict(
        orderId="T",orderStatus="New",orderType="Limit",price="0.7649",timeInForce="GTC",
        side="Buy",reduceOnly=True,leavesQty="674.5",symbol="XRPUSDT",positionIdx=0))
    def overlay(items,errors,warnings,version,complete):
        service._pair_exit_evidence(items)
        for row in items:
            service._enrich_price_edit(row)
            row.pop("_exit_peer",None)
        return dict(items=items,errors=errors,warnings=warnings,version=version,updated_at="demo")
    monkeypatch.setattr(service,"_open_orders_payload",overlay)
    reads=[]
    def observe(k,*,observe):
        assert observe is True and k==key
        reads.append(k)
    monkeypatch.setattr(ledger,"reconcile",observe)
    cycles=[]
    async def scenario():
        owner=service._OpenOrdersService()
        job=service._OpenOrdersJob(owner,[],"demo",81)
        owner.job=job
        monkeypatch.setattr(service,"_OPEN_ORDERS_SERVICES",{asyncio.get_running_loop():owner})
        gate=asyncio.Event()
        calls=[]
        async def reader(row):
            calls.append(row["type"])
            await gate.wait()
            return {"items":[row]}
        def add(name,row):
            return job.add(name,dict(broker="Bybit",account="demo",category="linear",source_type=name,
                                     endpoint="/v5/order/realtime"),lambda:reader(row))
        pos=add("positions",position)
        order=add("orders",target)
        def confirmed(expected):
            cycles.append([dict(x) for x in job.payload["items"] if x["type"]=="Position"][0])
            assert len(job.payload["items"])==2
            assert all(row["exit_ready"] is expected for row in job.payload["items"])
        async def settle():
            for _ in range(40):
                if not job.pending:
                    return
                await asyncio.sleep(.01)
            pytest.fail("snapshot did not settle")
        try:
            gate.set()
            await settle()
            confirmed(True)
            for cycle in range(3):
                gate.clear()
                now[0]+=61
                job.poll()
                assert job.pending and not job.payload["warnings"]
                confirmed(True)
                before=job.version
                await service._run_linear_exit(ledger,key,True)
                job.poll()
                assert job.authoritative and job.version==before and not job.obsolete
                confirmed(True)
                gate.set()
                await settle()
                confirmed(True)
            assert len(calls)==8 and reads==[key]*3
            stable=owner.revision
            for _ in range(4):
                await asyncio.sleep(.005)
                job.poll()
                assert owner.revision==stable
            # A contradictory order cannot inherit the healthy position flag.
            for change in ({"price":"0.75"},{"side":"Sell"},{"reduceOnly":False},
                           {"orderId":"other"},{"leavesQty":"0.1"},{"timeInForce":"IOC"}):
                order["items"]=[dict(target,_price_broker=dict(target["_price_broker"],**change))]
                job.publish()
                confirmed(False)
            order["items"]=[target]
            job.publish()
            confirmed(True)
            order["state"]="failed"
            order["errors"]=[dict(message="source timeout")]
            job.publish()
            confirmed(False)
            order["state"]="pending"
            job.publish()
            confirmed(False)
            order.update(state="complete",errors=[])
            job.publish()
            confirmed(True)
            order["items"]=[]
            job.publish()
            assert not job.payload["items"][0]["exit_ready"]
            order["items"]=[target]
            order["state"]="pending"
            now[0]+=181
            job.publish()
            confirmed(False)
            order.update(state="complete",last_success=now[0])
            job.publish()
            confirmed(True)
            ledger.update(key,verified=time.time()-16)
            job.publish()
            confirmed(False)
            ledger.update(key,verified=time.time())
            job.publish()
            confirmed(True)
            owner.job=service._OpenOrdersJob(owner,[],"replacement",81)
            revision=owner.revision
            job.publish()
            assert owner.revision==revision
        finally:
            await job.close()
            await owner.close()
    asyncio.run(scenario())
    harness=r"""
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
const tbody=new Element('tbody'),table=new Element('table');table.querySelector=()=>tbody;
const elements={'open-orders-table':table};for(const id of ['open-orders-status','open-orders-empty','refresh-btn','open-orders-errors','open-orders-warnings'])elements[id]=new Element();
global.window={__OPEN_ORDERS_TESTING__:true,addEventListener(){}};
global.document={hidden:false,getElementById:id=>elements[id]||null,createElement:t=>new Element(t),addEventListener(){}};
global.BroadcastChannel=undefined;global.setInterval=()=>1;global.clearInterval=()=>{};
global.fetch=()=>new Promise(()=>{});
let expiry;
global.setTimeout=(cb,ms)=>{if(ms<=15000)expiry=cb;return 1;};
eval(fs.readFileSync(process.argv[1],'utf8'));
for(const item of JSON.parse(fs.readFileSync(0,'utf8'))){
  window.__openOrdersTestHooks.render([item],[],[]);
  assert.strictEqual(tbody.children.length,1);
  assert(tbody.children[0].textContent.includes(item.exit_status));
  if(item.exit_ready){
    assert(tbody.textContent.includes('other trades'));
    assert(!tbody.textContent.includes('refresh required'));
    const cached={...item,exit_verified_at:Date.now()/1000-16};
    window.__openOrdersTestHooks.render([cached],[],[]);
    assert(!tbody.textContent.includes(item.exit_status));
    window.__openOrdersTestHooks.render([item],[],[]);
    expiry();
    assert(!tbody.textContent.includes(item.exit_status));
  }
}
"""
    result=subprocess.run([shutil.which("node") or r"C:\Program Files\nodejs\node.exe","-e",harness,
                           str(ROOT/"render/static/open_orders.js")],input=json.dumps(cycles),
                           text=True,capture_output=True,timeout=20)
    assert result.returncode==0,result.stderr

def test_same_slot_market_reentry(tmp_path,monkeypatch):
    _check_demo_reentry("XRPUSDT",tmp_path,monkeypatch)


def test_new_symbol_market_reentry(tmp_path,monkeypatch):
    _check_demo_reentry("ETHUSDT",tmp_path,monkeypatch)


def _check_demo_reentry(replacement,tmp_path,monkeypatch):
    import json, subprocess, shutil, time
    from shared import bybit_linear_exits as e
    s=master_service
    monkeypatch.setattr(s,"_OPEN_ORDERS_CACHE",{"version":91})
    monkeypatch.setattr(s,"_OPEN_ORDERS_LAST_GOOD_ITEMS",{})
    monkeypatch.setattr(s,"_PRICE_TARGETS",{})
    monkeypatch.setattr(s,"_exit_jobs",{})
    monkeypatch.setattr(s,"_pepperstone_local_tracker_rows",lambda:[])
    monkeypatch.setattr(s,"_load_pending_webhooks",lambda:[])
    monkeypatch.setattr(s,"_trendline_dashboard_rows",lambda rows:rows)
    monkeypatch.setattr(s,"_load_bounce_traders",lambda:[])
    monkeypatch.setattr(s,"_lookup_trade_context_for_open_item",lambda *_:None)
    monkeypatch.setattr(s,"_enrich_open_item_with_trade_context",lambda *_:None)
    monkeypatch.setattr(s,"_bybit_expiry_for_order",lambda *args,**kwargs:None)
    scope=e.credential_scope("demo","https://api-demo.bybit.com","dummy","secret","DEMO_EXPLICIT")
    ledger=e.ExitBook(tmp_path/"verified")
    monkeypatch.setattr(e,"ExitBook",lambda:ledger)
    monkeypatch.setattr(e,"scope_for",lambda mode:scope)
    def intent(symbol,side,link):
        body=dict(category="linear",symbol=symbol,positionIdx=0,side=side,orderLinkId=link,qty="5",
                  stopLoss="80" if side=="Buy" else "120",orderType="Market",timeInForce="IOC")
        return ledger.register(scope,body,"125" if side=="Buy" else "75","1")
    current=[intent("XRPUSDT","Buy","open-one")]
    ledger.update(current[0],target_id="first",status=e.READY,covered="5",seq="10",verified=time.time())
    history=[]
    async def drive():
        owner=s._OpenOrdersService()
        job=s._OpenOrdersJob(owner,[],"demo",91)
        owner.job=job
        monkeypatch.setattr(s,"_OPEN_ORDERS_SERVICES",{asyncio.get_running_loop():owner})
        phase=["initial"]
        async def positions(**kw):
            if phase[0]=="flat":return [],[]
            if phase[0]=="failure":return [],[dict(message="Temporary timeout",transient=True)]
            old=phase[0]=="initial"
            return [dict(symbol="XRPUSDT" if old else replacement,positionIdx=0,positionId="slot",
                         side="Buy" if old else "Sell",size="5",avgPrice="100",markPrice="100",takeProfit="0",
                         stopLoss="80" if old else "120",createdTime="1",openTime="10" if old else "20",
                         seq="10" if old else "20",updatedTime="21",positionStatus="Normal",tpslMode="Full")],[]
        async def orders(**kw):
            if phase[0] in {"flat","fill"}:return [],[]
            old=phase[0]=="initial"
            return [dict(symbol="XRPUSDT" if old else replacement,positionIdx=0,orderId="first" if old else "second",
                         side="Sell" if old else "Buy",qty="5",leavesQty="5",price="125" if old else "75",
                         timeInForce="GTC",orderStatus="New",orderType="Limit",reduceOnly=True,createdTime="23")],[]
        async def yes(**kwargs):return True
        async def incomplete(*args,**kwargs):return []
        monkeypatch.setattr(s,"_fetch_bybit_positions_for_category",positions)
        monkeypatch.setattr(s,"_fetch_bybit_orders_for_category",orders)
        monkeypatch.setattr(s,"_confirm_bybit_position_still_open",yes)
        monkeypatch.setattr(s,"_fetch_bybit_current_position_executions",incomplete)
        creds=dict(base_url=scope.environment,api_key="dummy",api_secret="secret")
        async def read(kind):
            return await s._collect_bybit_open_items(**creds,account_context="demo",skip_auth=True,enrich_funding=False,
                position_categories=["linear"] if kind=="positions" else [],
                order_categories=["linear"] if kind=="orders" else [])
        def add(kind):
            return job.add(kind,dict(broker="Bybit",account="demo",category="linear",settlement_coin="USDT",
                           source_type=kind,endpoint="/v5/position/list"),lambda:read(kind),config=creds)
        pos=add("positions")
        target=add("orders")
        async def capture(state):
            phase[0]=state
            if state!="initial":
                job.launch(pos)
                job.launch(target)
            for _ in range(100):
                if not job.pending:
                    break
                await asyncio.sleep(.01)
            assert not job.pending, state
            job.publish()
            view=job.payload
            history.append(view["items"])
            if state=="flat":
                assert not view["items"]
                return
            trade,=[r for r in view["items"] if r["type"]=="Position"]
            assert trade["exit_ready"] == (state not in {"fill","failure"}),trade.get("exit_status")
            assert trade["net_funding"] is None
            if state=="new":
                assert trade["exit_link"]=="market-two" and trade["instrument"]==replacement
                assert any("lifecycle" in str(x) for x in view["warnings"])
        try:
            await capture("initial")
            ledger.update(current[0],closed=True)
            await capture("flat")
            key=intent(replacement,"Sell","market-two")
            ledger.update(key,status=e.WAIT,verified=time.time())
            await capture("fill")
            assert not history[-1][0]["exit_ready"]
            # Simulate a newer authoritative source run winning a delayed close result.
            stale_run=pos["run"]
            prior=pos["reader"]
            delay=asyncio.Event()
            async def late_empty():
                await delay.wait()
                return {"items":[]}
            pos["reader"]=late_empty
            lag=asyncio.create_task(job.run_source(pos,stale_run))
            await asyncio.sleep(0)
            pos["reader"]=prior
            ledger.update(key,target_id="second",status=e.READY,seq="20",covered="5",verified=time.time())
            await capture("new")
            delay.set()
            await lag
            job.publish()
            assert any(row["type"]=="Position" and row["exit_ready"] for row in job.payload["items"])
            await capture("new")
            n=pos["run"]
            job.refresh_exit_leg(ledger.all()[0])
            job.refresh_exit_leg(ledger.all()[0])
            assert pos["run"]==n+1 and target["run"]>1
            for _ in range(100):
                if not job.pending:
                    break
                await asyncio.sleep(.01)
            assert not job.pending
            job.poll()
            for _ in range(100):
                if not job.pending:
                    break
                await asyncio.sleep(.01)
            assert not job.pending and pos["run"]==n+2
            await capture("failure")
            await capture("new")
            ledger.update(key,closed=True)
            await capture("flat")
        finally:
            await owner.close()
    asyncio.run(drive())
    harness=r"""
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
const tbody=new Element('tbody'),table=new Element('table');table.querySelector=()=>tbody;
const elements={'open-orders-table':table};for(const id of ['open-orders-status','open-orders-empty','refresh-btn','open-orders-errors','open-orders-warnings'])elements[id]=new Element();
global.window={__OPEN_ORDERS_TESTING__:true,addEventListener(){}};
global.document={hidden:false,getElementById:id=>elements[id]||null,createElement:t=>new Element(t),addEventListener(){}};
global.BroadcastChannel=undefined;global.setInterval=()=>1;global.clearInterval=()=>{};
global.fetch=()=>new Promise(()=>{});
let expiry;
global.setTimeout=(cb,ms)=>{if(ms<=15000)expiry=cb;return 1;};

const code=fs.readFileSync(process.argv[1],'utf8');
eval(code.replace('={render,rowKey,','={postClose,render,rowKey,'));
const hooks=window.__openOrdersTestHooks;
const frames=JSON.parse(fs.readFileSync(0,'utf8'));
const fakeResult=data=>({ok:true,text:async()=>JSON.stringify(data)});
let actions=0,verified=0;
global.fetch=async url=>{
 if(url.endsWith('/close')){actions++;return fakeResult({ok:true});}
 if(url.endsWith('/verify-action')){verified++;return fakeResult({verified:true});}
 return new Promise(()=>{});
};
(async()=>{
 const old=frames[0].find(item=>item.type==='Position');
 hooks.render(frames[0],[],[]);
 assert(tbody.textContent.includes(old.exit_status));
 await hooks.postClose(old,new Element('button'));
 expiry();
 await new Promise(resolve=>setImmediate(resolve));
 for(const items of frames.slice(1)){
   hooks.render(items,[],[]);
   assert.strictEqual(tbody.children.length,items.length);
   const trade=items.find(item=>item.type==='Position');
   if(!trade){assert.strictEqual(tbody.children.length,0);continue;}
   assert(tbody.textContent.includes(trade.instrument));
   assert(tbody.textContent.includes(trade.stop_loss));
   assert(!tbody.textContent.includes('0.7658'));
   assert.strictEqual(tbody.textContent.includes(old.exit_status),trade.exit_ready);
 }
 assert.strictEqual(actions,1);
 assert.strictEqual(verified,1);
 assert(tbody.children.length===0);
})().catch(error=>{console.error(error);process.exitCode=1;});
"""
    result=subprocess.run([shutil.which("node") or r"C:\Program Files\nodejs\node.exe","-e",harness,
                           str(ROOT/"render/static/open_orders.js")],input=json.dumps(history),
                           text=True,capture_output=True,timeout=15)
    assert result.returncode==0,result.stderr
