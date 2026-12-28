"""OANDA bounce trader backend (EMA/VWAP pending-order flow)."""
from __future__ import annotations

import json
import os
import time
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from datetime import datetime, timezone
from typing import Dict, List, Optional

import requests

from shared import oanda_api, oanda_risk
from shared.bounce_control import StopRequested, record_entry_plan, record_submission, worker_checkpoint, worker_mutation
from shared.bounce_sessions import WorkerStatus, entry_approach, entry_trigger, entry_wait_detail

MODE = (os.getenv("OANDA_MODE") or "demo").strip().lower()
INSTRUMENT = (os.getenv("BOUNCE_OANDA_INSTRUMENT") or os.getenv("BOUNCE_SYMBOLS") or "EUR_USD").strip().upper().replace("/", "_")
POLL_SECONDS = float(os.getenv("BOUNCE_POLL_SECONDS", "2"))
STRATEGY = (os.getenv("BOUNCE_STRATEGIES") or "ema").strip().lower()
SIDE = (os.getenv("BOUNCE_SIDE") or "Buy").strip().title()
EMA_LEN = int(float(os.getenv("EMA_LEN", "9")))
VWAP_ANCHOR = (os.getenv("BOUNCE_VWAP_ANCHOR") or "session").strip().lower()
DEFAULT_QTY = float(os.getenv("BOUNCE_DEFAULT_QTY", "1000") or 1000)
RISK_MODE = (os.getenv("BOUNCE_RISK_MODE") or "fixed_qty").strip().lower()
RISK_AUD = Decimal(os.getenv("BOUNCE_RISK_AUD", "0") or "0")
RR_RATIO = float(os.getenv("BOUNCE_RR_RATIO", "0") or 0)
SL_TICKS = float(os.getenv("BOUNCE_SL_TICKS", "0") or 0)
MIN_AMEND_TICKS = float(os.getenv("BOUNCE_MIN_AMEND_TICKS", "1") or 1)
ENTRY_OFFSET_TICKS = int(os.getenv("BOUNCE_ENTRY_OFFSET_TICKS", "0"))
SESSION_ID = (os.getenv("BOUNCE_SESSION_ID") or "").strip()


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _oanda_base_url() -> str:
    return oanda_api._base_url(MODE)  # type: ignore[attr-defined]


def _oanda_token() -> str:
    return oanda_api._api_key(MODE)  # type: ignore[attr-defined]


def _oanda_account_id() -> str:
    return oanda_api._account_id(MODE)  # type: ignore[attr-defined]


def _request(method: str, endpoint: str, *, params: Optional[Dict[str, object]] = None, json_body: Optional[Dict[str, object]] = None) -> Dict[str, object]:
    url = f"{_oanda_base_url()}{endpoint}"
    headers = {"Authorization": f"Bearer {_oanda_token()}", "Content-Type": "application/json"}
    resp = requests.request(method, url, headers=headers, params=params, json=json_body, timeout=20)
    if not resp.ok:
        raise RuntimeError(f"OANDA {method} {endpoint} failed: {resp.status_code} {resp.text[:300]}")
    return resp.json() if resp.text else {}


def _tick_size(instrument: str) -> float:
    meta = _validated_meta(oanda_api.get_instrument_details(instrument, mode=MODE))
    return float(_price_tick(meta["display_precision"]))


def _decimal(value: object, name: str) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise RuntimeError(f"OANDA {name} is invalid.") from exc
    if not result.is_finite():
        raise RuntimeError(f"OANDA {name} is invalid.")
    return result


def _precision(value: object, name: str) -> int:
    result = _decimal(value, name)
    if result < 0 or result != result.to_integral_value():
        raise RuntimeError(f"OANDA {name} is invalid.")
    return int(result)


def _validated_meta(meta: Dict[str, object]) -> Dict[str, Decimal | int]:
    required = ("displayPrecision", "tradeUnitsPrecision", "minimumTradeSize", "maximumOrderUnits", "maximumPositionSize")
    if not isinstance(meta, dict) or any(key not in meta or meta[key] is None or str(meta[key]).strip() == "" for key in required):
        raise RuntimeError("OANDA instrument metadata is incomplete for order sizing.")
    display_precision = _precision(meta["displayPrecision"], "displayPrecision")
    units_precision = _precision(meta["tradeUnitsPrecision"], "tradeUnitsPrecision")
    minimum = _decimal(meta["minimumTradeSize"], "minimumTradeSize")
    maximum_order = _decimal(meta["maximumOrderUnits"], "maximumOrderUnits")
    maximum_position = _decimal(meta["maximumPositionSize"], "maximumPositionSize")
    if minimum <= 0 or maximum_order < 0 or maximum_position < 0:
        raise RuntimeError("OANDA instrument sizing limits are invalid.")
    return {
        "display_precision": display_precision,
        "units_precision": units_precision,
        "minimum_trade_size": minimum,
        "maximum_order_units": maximum_order,
        "maximum_position_size": maximum_position,
    }


def _price_tick(display_precision: int) -> Decimal:
    return Decimal("1").scaleb(-display_precision)


def _normalize_price(value: object, display_precision: int, name: str) -> Decimal:
    result = _decimal(value, name).quantize(_price_tick(display_precision), rounding=ROUND_HALF_UP)
    if result <= 0:
        raise RuntimeError(f"OANDA {name} is invalid.")
    return result


def _validate_protective_prices(entry: Decimal, stop: Optional[Decimal], target: Optional[Decimal], side: str) -> None:
    if stop is not None and ((side == "buy" and stop >= entry) or (side == "sell" and stop <= entry)):
        raise RuntimeError(f"OANDA rounded stop-loss price is invalid for {side} entry.")
    if target is not None and ((side == "buy" and target <= entry) or (side == "sell" and target >= entry)):
        raise RuntimeError(f"OANDA rounded take-profit price is invalid for {side} entry.")


def _instrument_meta(instrument: str) -> Dict[str, object]:
    account_id = _oanda_account_id()
    data = _request("GET", f"/accounts/{account_id}/instruments", params={"instruments": instrument})
    rows = data.get("instruments") or []
    if not rows or not isinstance(rows[0], dict):
        raise RuntimeError("OANDA instrument metadata unavailable for fixed-AUD sizing.")
    return rows[0]


def _price_midpoints(rows: List[Dict[str, object]]) -> Dict[str, Decimal]:
    result: Dict[str, Decimal] = {}
    for row in rows:
        symbol = str(row.get("instrument") or "").upper()
        bids, asks = row.get("bids") or [], row.get("asks") or []
        try:
            bid = Decimal(str((bids[0] if bids else {}).get("price") or row.get("closeoutBid") or "0"))
            ask = Decimal(str((asks[0] if asks else {}).get("price") or row.get("closeoutAsk") or "0"))
        except Exception:
            continue
        if symbol and bid > 0 and ask > 0:
            result[symbol] = (bid + ask) / Decimal("2")
    return result


def _format_price(value: Decimal, display_precision: int) -> str:
    return f"{value:.{max(0, int(display_precision))}f}"


def _fixed_aud_order_values(instrument: str, trigger_price: float) -> tuple[Decimal, Decimal, Decimal, int]:
    if RISK_AUD <= 0 or SL_TICKS <= 0:
        raise RuntimeError("Fixed Risk (AUD) requires positive risk and stop-loss ticks.")
    account_id = _oanda_account_id()
    meta = _validated_meta(_instrument_meta(instrument))
    display_precision = int(meta["display_precision"])
    tick = _price_tick(display_precision)
    entry = _normalize_price(trigger_price, display_precision, "entry price")
    stop = _normalize_price(
        entry - Decimal(str(SL_TICKS)) * tick if SIDE.lower() == "buy" else entry + Decimal(str(SL_TICKS)) * tick,
        display_precision,
        "stop-loss price",
    )
    _validate_protective_prices(entry, stop, None, SIDE.lower())
    summary = _request("GET", f"/accounts/{account_id}/summary")
    home = str((summary.get("account") or summary).get("currency") or "").upper()
    quote = instrument.split("_", 1)[-1]
    symbols = [instrument]
    if home and home != "AUD":
        symbols.extend([f"AUD_{home}", f"{home}_AUD"])
    prices = _request("GET", f"/accounts/{account_id}/pricing", params={"instruments": ",".join(symbols), "includeHomeConversions": "true"})
    rows = [row for row in (prices.get("prices") or []) if isinstance(row, dict)]
    row = next((item for item in rows if str(item.get("instrument") or "").upper() == instrument), None)
    if row is None:
        raise RuntimeError("OANDA bid/ask unavailable for fixed-AUD sizing.")
    bids, asks = row.get("bids") or [], row.get("asks") or []
    bid = _decimal((bids[0] if bids else {}).get("price") or "0", "bid")
    ask = _decimal((asks[0] if asks else {}).get("price") or "0", "ask")
    if bid <= 0 or ask <= 0:
        raise RuntimeError("OANDA bid/ask unavailable for fixed-AUD sizing.")
    try:
        risk_home = oanda_risk.aud_to_home_currency(RISK_AUD, home, _price_midpoints(rows))
        _gain, loss, _value = oanda_risk.quote_home_factors(prices, row, quote, home)
        sized = oanda_risk.size_fixed_risk_units(
            risk_home=risk_home, entry=entry, stop=stop, bid=bid, ask=ask, loss_factor=loss,
            units_precision=int(meta["units_precision"]), minimum_trade_size=Decimal(meta["minimum_trade_size"]),
            maximum_order_units=Decimal(meta["maximum_order_units"]),
            maximum_position_size=Decimal(meta["maximum_position_size"]),
        )
    except ValueError as exc:
        raise RuntimeError(f"Fixed Risk (AUD) sizing unavailable: {exc}") from exc
    units = sized["units"] if SIDE.lower() == "buy" else -sized["units"]
    return units, stop, entry, display_precision


def _candles(instrument: str, granularity: str = "M1", count: int = 200) -> List[Dict[str, float]]:
    account_id = _oanda_account_id()
    data = _request(
        "GET",
        f"/accounts/{account_id}/instruments/{instrument}/candles",
        params={"price": "M", "granularity": granularity, "count": count},
    )
    rows = []
    for c in data.get("candles", []):
        if not c.get("complete"):
            continue
        mid = c.get("mid") or {}
        try:
            close = float(mid.get("c"))
            vol = float(c.get("volume") or 0)
        except Exception:
            continue
        rows.append({"close": close, "volume": vol, "time": c.get("time")})
    return rows


def _ema(values: List[float], length: int) -> Optional[float]:
    if len(values) < max(2, length):
        return None
    alpha = 2.0 / (length + 1.0)
    acc = values[0]
    for v in values[1:]:
        acc = alpha * v + (1 - alpha) * acc
    return acc


def _vwap(rows: List[Dict[str, float]]) -> Optional[float]:
    if not rows:
        return None
    pv = 0.0
    vv = 0.0
    for r in rows:
        pv += float(r["close"]) * max(1.0, float(r["volume"]))
        vv += max(1.0, float(r["volume"]))
    if vv <= 0:
        return None
    return pv / vv


def _trigger_price(instrument: str) -> float:
    rows = _candles(instrument, granularity="M1", count=300)
    if rows and STRATEGY == "ema":
        stamp = datetime.fromisoformat(str(rows[-1].get("time")).replace("Z", "+00:00"))
        if not 0 <= time.time() - stamp.timestamp() <= 150:
            raise RuntimeError("OANDA EMA candles are stale.")
    closes = [r["close"] for r in rows]
    if "vwap" in STRATEGY:
        anchor_rows = rows[-500:] if VWAP_ANCHOR == "week" else rows[-200:]
        val = _vwap(anchor_rows)
    else:
        val = _ema(closes, EMA_LEN)
    if val is None:
        raise RuntimeError("Not enough OANDA candle data for trigger calculation")
    return float(val)


def _pending_orders(instrument: str) -> List[Dict[str, object]]:
    account_id = _oanda_account_id()
    data = _request("GET", f"/accounts/{account_id}/pendingOrders")
    out = []
    for o in data.get("orders", []):
        if str(o.get("instrument") or "").upper() != instrument.upper():
            continue
        if str(o.get("state") or "").upper() not in {"PENDING"}:
            continue
        out.append(o)
    return out


def _cancel_order(order_id: str) -> Dict[str, object]:
    account_id = _oanda_account_id()
    return _request("PUT", f"/accounts/{account_id}/orders/{order_id}/cancel")


def _client_order_id(instrument: str) -> str:
    return f"{SESSION_ID}-{instrument}"[:64]


def _tracked_order_state(order_id: str) -> tuple[str, Optional[Dict[str, object]]]:
    """Read only the session-owned order; never infer state from pendingOrders."""
    account_id = _oanda_account_id()
    data = _request("GET", f"/accounts/{account_id}/orders/{order_id}")
    order = data.get("order") if isinstance(data, dict) else None
    if not isinstance(order, dict) or str(order.get("id")) != order_id or order.get("instrument") != INSTRUMENT:
        return "uncertain", None
    state = str(order.get("state") or "").upper()
    if state == "FILLED" or order.get("fillingTransactionID") or order.get("tradeOpenedID"):
        return "filled", order
    if state == "TRIGGERED":
        return "triggered", order
    if state in {"CANCELLED", "REJECTED", "DEACTIVATED"}:
        return "cancelled", order
    if state == "PENDING":
        return "armed", order
    return "uncertain", order


def _terminal_log(order_id: str, state: str) -> None:
    print(
        f"[{_iso_now()}] [ONE_SHOT_TERMINAL] broker=oanda instrument={INSTRUMENT} "
        f"session={SESSION_ID or 'n/a'} order={order_id or _client_order_id(INSTRUMENT)} state={state}"
    )


class TriggerMoved(RuntimeError):
    def __init__(self, message, approach):
        super().__init__(message)
        self.approach = approach


def _current_entry_quote(instrument):
    account = _oanda_account_id()
    payload = _request("GET", f"/accounts/{account}/pricing", params={"instruments": instrument})
    for price in payload.get("prices", []):
        if price.get("instrument") != instrument or price.get("tradeable") is not True:
            continue
        stamp = datetime.fromisoformat(str(price.get("time")).replace("Z", "+00:00"))
        if 0 <= time.time() - stamp.timestamp() <= 15:
            book = price["asks"] if SIDE.lower() == "buy" else price["bids"]
            return _decimal(book[0]["price"], "current executable price")
    raise RuntimeError("OANDA executable quote unavailable or stale.")


def _place_pending_order(instrument: str, trigger_price: float, *, tracked_id="", reporter=None, indicator=None) -> str:
    account_id = _oanda_account_id()
    ema_bounce = reporter is not None and STRATEGY == "ema"
    side = SIDE.lower()
    if RISK_MODE == "fixed_aud":
        units, sl_price, entry, display_precision = _fixed_aud_order_values(instrument, trigger_price)
        tick = _price_tick(display_precision)
    else:
        meta = _validated_meta(oanda_api.get_instrument_details(instrument, mode=MODE))
        display_precision = int(meta["display_precision"])
        tick = _price_tick(display_precision)
        entry = _normalize_price(trigger_price, display_precision, "entry price")
        configured_units = _decimal(DEFAULT_QTY, "configured units")
        units = Decimal(int(round(float(configured_units))))
        units = units if side == "buy" else -units
        if abs(units) < Decimal(meta["minimum_trade_size"]):
            raise RuntimeError("Configured units are below OANDA minimumTradeSize.")
        if Decimal(meta["maximum_order_units"]) > 0 and abs(units) > Decimal(meta["maximum_order_units"]):
            raise RuntimeError("Configured units exceed OANDA maximumOrderUnits.")
        if Decimal(meta["maximum_position_size"]) > 0 and abs(units) > Decimal(meta["maximum_position_size"]):
            raise RuntimeError("Configured units exceed OANDA maximumPositionSize.")
        sl_price = None
    if units == 0:
        raise RuntimeError("OANDA order quantity must be positive.")

    order_type = "LIMIT"
    if not ema_bounce:
        current = _decimal(oanda_api.get_price(instrument, mode=MODE), "current price")
        if (side == "buy" and entry >= current) or (side == "sell" and entry <= current):
            order_type = "STOP"

    tp_price = None
    if SL_TICKS > 0 and RISK_MODE != "fixed_aud":
        if side == "buy":
            sl_price = _normalize_price(entry - Decimal(str(SL_TICKS)) * tick, display_precision, "stop-loss price")
            if RR_RATIO > 0:
                tp_price = _normalize_price(entry + Decimal(str(SL_TICKS * RR_RATIO)) * tick, display_precision, "take-profit price")
        else:
            sl_price = _normalize_price(entry + Decimal(str(SL_TICKS)) * tick, display_precision, "stop-loss price")
            if RR_RATIO > 0:
                tp_price = _normalize_price(entry - Decimal(str(SL_TICKS * RR_RATIO)) * tick, display_precision, "take-profit price")
    elif RISK_MODE == "fixed_aud" and RR_RATIO > 0 and sl_price is not None:
        distance = abs(entry - sl_price) * Decimal(str(RR_RATIO))
        tp_price = _normalize_price(entry + distance if side == "buy" else entry - distance, display_precision, "take-profit price")

    _validate_protective_prices(entry, sl_price, tp_price, side)

    order: Dict[str, object] = {
        "type": order_type,
        "instrument": instrument,
        "units": str(units),
        "timeInForce": "GTC",
        "positionFill": "DEFAULT",
        "price": _format_price(entry, display_precision),
        "clientExtensions": {"id": _client_order_id(instrument), "comment": "bounce-trader"},
    }
    if sl_price is not None:
        order["stopLossOnFill"] = {"price": _format_price(Decimal(str(sl_price)), display_precision)}
    if tp_price is not None:
        order["takeProfitOnFill"] = {"price": _format_price(Decimal(str(tp_price)), display_precision)}

    payload = {"order": order}
    approach = None
    if ema_bounce:
        current = _current_entry_quote(instrument)
        approach = entry_approach(current, indicator if indicator is not None else entry,
                                  entry, tick, rising=side == "sell", source="Ask" if side == "buy" else "Bid")
        approach.update(stop=order.get("stopLossOnFill", {}).get("price"), target=order.get("takeProfitOnFill", {}).get("price"))
        blocked = entry_wait_detail(approach, armed=bool(tracked_id))
        if blocked:
            raise TriggerMoved(blocked, approach)
    record_submission(SESSION_ID, account_id=account_id)
    if reporter:
        reporter.publish("submitting", detail="Waiting for broker acknowledgement.", submission_attempted=True,
                         approach=approach)
    if tracked_id:
        # Use OANDA's single replace request. Never create after a failed
        # cancellation, uncertain replace, or a concurrently filled order.
        order["clientExtensions"]["id"] += f"-{tracked_id}"
        data = _request("PUT", f"/accounts/{account_id}/orders/{tracked_id}", json_body=payload)
        if str((data.get("orderCancelTransaction") or {}).get("orderID")) != tracked_id:
            raise RuntimeError("OANDA did not confirm the replaced order.")
    else:
        data = _request("POST", f"/accounts/{account_id}/orders", json_body=payload)
    created = data.get("orderCreateTransaction") or {}
    order_id = str(created.get("id") or "")
    if not order_id:
        raise RuntimeError("ambiguous OANDA create response: missing order id")
    record_entry_plan(SESSION_ID, order_id, entry=order["price"], tick=str(tick), qty=order["units"],
                      stop=(order.get("stopLossOnFill") or {}).get("price"),
                      target=(order.get("takeProfitOnFill") or {}).get("price"), order_type=order_type.lower())
    return order_id


def _same(a: float, b: float, tick: float) -> bool:
    movement = abs(Decimal(str(a)) - Decimal(str(b)))
    return movement <= Decimal(str(tick)) * max(1, MIN_AMEND_TICKS)


def main() -> None:
    global SL_TICKS, RR_RATIO, RISK_AUD
    print(f"[{_iso_now()}] OANDA bounce trader started mode={MODE} instrument={INSTRUMENT} side={SIDE}")
    tracked_order_id = ""
    reporter = WorkerStatus(SESSION_ID)
    reporter.publish("starting", account_id=_oanda_account_id())
    waiting_since = None
    original_risk = SL_TICKS, RR_RATIO, RISK_AUD
    applied_revision = 0
    while True:
        try:
            session = worker_checkpoint(SESSION_ID) or {}
            revision = session.get("worker_revision", 0)
            settings = session.get("worker_settings") or {}
            SL_TICKS = float(settings.get("stop_loss_ticks", original_risk[0]))
            RR_RATIO = float(settings.get("risk_reward", original_risk[1]))
            RISK_AUD = Decimal(str(settings.get("risk_value", original_risk[2])))
            existing = None
            if tracked_order_id:
                try:
                    state, existing = _tracked_order_state(tracked_order_id)
                except (RuntimeError, ValueError, requests.RequestException):
                    state = "uncertain"
                if state in {"triggered", "uncertain"}:
                    if waiting_since is None:
                        waiting_since = time.monotonic()
                    if time.monotonic() - waiting_since < 60:
                        reporter.publish("reconciling", detail="Awaiting broker confirmation for the existing order.")
                        time.sleep(max(1.0, POLL_SECONDS))
                        continue
                if state != "armed":
                    reporter.publish(state, detail="Triggered; final execution is unconfirmed." if state == "triggered" else "", trade_id=str((existing or {}).get("tradeOpenedID") or ""))
                    _terminal_log(tracked_order_id, state)
                    return
                waiting_since = None
                confirmed = float(_decimal(existing["price"], "confirmed entry price"))
                reporter.publish("armed", order_id=tracked_order_id, trigger=confirmed, confirmed_trigger=confirmed,
                                 detail=reporter.fields.get("detail", "") if reporter.fields.get("state") == "armed" else "")

            level = _trigger_price(INSTRUMENT)
            tick = _tick_size(INSTRUMENT)
            trigger = entry_trigger(level, ENTRY_OFFSET_TICKS, tick, SIDE) if STRATEGY == "ema" else level
            if existing is None or revision != applied_revision or not _same(float(existing["price"]), trigger, tick):
                with worker_mutation(SESSION_ID):
                    if (worker_checkpoint(SESSION_ID) or {}).get("worker_revision", 0) != revision:
                        continue
                    tracked_order_id = _place_pending_order(INSTRUMENT, trigger, tracked_id=tracked_order_id,
                                                             reporter=reporter, indicator=level)
                applied_revision = revision
                print(f"[{_iso_now()}] acknowledged pending order {tracked_order_id} requested trigger={trigger:.5f}")
                reporter.publish("reconciling", order_id=tracked_order_id, indicator=level, trigger=None,
                                 confirmed_trigger=None,
                                 detail="Awaiting confirmation of the pending order.")
            else:
                reporter.publish("armed", indicator=level, detail="", approach=None)
        except TriggerMoved as exc:
            reporter.publish("armed" if tracked_order_id else "monitoring", detail=str(exc), approach=exc.approach)
        except StopRequested:
            return
        except Exception as exc:
            state = "uncertain" if reporter.fields.get("submission_attempted") else "failed"
            reporter.publish(state, detail=f"Worker could not continue ({type(exc).__name__}). Check pricing and the session log.")
            _terminal_log(tracked_order_id, f"{state}-{type(exc).__name__}")
            return
        time.sleep(max(1.0, POLL_SECONDS))


if __name__ == "__main__":
    main()
