"""
bybit_trigger_bounce_trader.py

Server-side triggering (Bybit conditional orders) for EMA/VWAP “touch/bounce” entries.

Core idea:
- You compute the current EMA/VWAP level server-side
- You place/keep a CONDITIONAL MARKET order on Bybit with triggerPrice = that level
- Bybit triggers the entry server-side when price reaches triggerPrice

Bybit V5 reference:
- POST /v5/order/create with triggerPrice => becomes a conditional order (server-side trigger)
- triggerDirection: 1=rises to triggerPrice, 2=falls to triggerPrice
Docs: https://bybit-exchange.github.io/docs/v5/order/create-order

Install:
  pip install requests

Run (example):
  set BYBIT_API_KEY1=...
  set BYBIT_API_SECRET1=...
  set BYBIT_ENV=live
  python bybit_trigger_bounce_trader.py
"""

from __future__ import annotations

import json
import math
import os
import sys
import time
import hmac
import hashlib
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from shared.bounce_particulars import positive as positive_decimal
from shared import bybit_linear_exits as exits
from shared.bounce_sessions import WorkerStatus, entry_approach, entry_trigger, entry_wait_detail
from datetime import datetime, timedelta, timezone
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import requests
from shared.bounce_control import StopRequested, execution_identity, record_entry_plan, record_submission, worker_checkpoint, worker_mutation
from bybit_demo_tpsl_cache import cache_bybit_demo_tpsl_request

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from shared.env_bootstrap import load_master_env
from shared.symbol_resolution import resolve_bybit_symbol_from_choices

load_master_env(base_dir=Path(ROOT_DIR))

# Reuse your repo credential resolver if present.
# If you run this inside CODEX, keep this import.
try:
    from bybit_credentials import resolve_bybit_credentials
except Exception:
    resolve_bybit_credentials = None


# -----------------------------
# Config (ENV)
# -----------------------------

BYBIT_RECV_WINDOW = os.getenv("BYBIT_RECV_WINDOW", "5000")
CATEGORY = os.getenv("BYBIT_CATEGORY", "linear").strip().lower()  # linear/inverse/spot/option
TRIGGER_BY = os.getenv("BYBIT_TRIGGER_BY", "LastPrice")  # LastPrice / MarkPrice / IndexPrice (linear/inverse)
INTERVAL = os.getenv("BYBIT_KLINE_INTERVAL", "1")  # "1","3","5","15","30","60","240","D", etc.
POLL_SECONDS = float(os.getenv("BOUNCE_POLL_SECONDS", "2.0"))
KLINE_LIMIT = int(os.getenv("BOUNCE_KLINE_LIMIT", "1000"))  # per-page limit; Bybit allows up to 1000

# Symbols:
# Example: "BTCUSDT,ETHUSDT,SOLUSDT"
SYMBOLS = [s.strip().upper() for s in (os.getenv("BOUNCE_SYMBOLS", "BTCUSDT").split(",")) if s.strip()]

# Strategies to arm (comma-separated):
#  - ema9_long   : enter long when price FALLS to EMA(9) from above
#  - ema9_short  : enter short when price RISES to EMA(9) from below
#  - vwap_long   : enter long when price FALLS to VWAP from above
#  - vwap_short  : enter short when price RISES to VWAP from below
STRATEGIES = [s.strip().lower() for s in (os.getenv("BOUNCE_STRATEGIES", "ema9_long,vwap_long").split(",")) if s.strip()]
BOUNCE_SIDE_RAW = (os.getenv("BOUNCE_SIDE", "Buy") or "Buy").strip().title()
BOUNCE_SIDE = BOUNCE_SIDE_RAW if BOUNCE_SIDE_RAW in {"Buy", "Sell"} else "Buy"
SESSION_ID = (os.getenv("BOUNCE_SESSION_ID", "") or "").strip()

EMA_LEN = int(os.getenv("EMA_LEN", "9"))
# VWAP anchor (UTC): session = UTC day, week = UTC week (Mon 00:00)
VWAP_ANCHOR = (os.getenv("BOUNCE_VWAP_ANCHOR", "session") or "session").strip().lower()

# Per-symbol qty (contracts) map as JSON, fallback default qty:
# Example:
#   BOUNCE_QTY_MAP={"BTCUSDT":"0.01","ETHUSDT":"0.1"}
QTY_MAP_RAW = os.getenv("BOUNCE_QTY_MAP", "{}").strip()
try:
    QTY_MAP = {k.upper(): str(v) for k, v in json.loads(QTY_MAP_RAW).items()}
except Exception:
    QTY_MAP = {}
DEFAULT_QTY = os.getenv("BOUNCE_DEFAULT_QTY", "0.001")

SL_TICKS = int(os.getenv("BOUNCE_SL_TICKS", "0"))  # 0 disables
_RR_RAW = (os.getenv("BOUNCE_RR_RATIO", "") or "").strip()
if _RR_RAW:
    try:
        RR_RATIO = float(_RR_RAW)
    except Exception:
        RR_RATIO = 0.0
else:
    # Legacy fallback: derive RR from fixed TP ticks if present.
    try:
        _tp_legacy = int(os.getenv("BOUNCE_TP_TICKS", "0"))
        RR_RATIO = (_tp_legacy / SL_TICKS) if (SL_TICKS > 0 and _tp_legacy > 0) else 0.0
    except Exception:
        RR_RATIO = 0.0

# Sizing
RISK_MODE = (os.getenv("BOUNCE_RISK_MODE", "fixed_qty") or "fixed_qty").strip().lower()  # fixed_qty|percent
RISK_PCT = float(os.getenv("BOUNCE_RISK_PCT", "0") or 0)
ACCOUNT_BALANCE_RAW = (os.getenv("BOUNCE_ACCOUNT_BALANCE", "auto") or "auto").strip().lower()
ACCOUNT_TYPE = (os.getenv("BOUNCE_ACCOUNT_TYPE", "UNIFIED") or "UNIFIED").strip()
ACCOUNT_ASSET = (os.getenv("BOUNCE_ACCOUNT_ASSET", "USDT") or "USDT").strip().upper()

# Position mode selector for /v5/position/trading-stop
# 0=one-way, 1=hedge buy, 2=hedge sell
POSITION_IDX = int(os.getenv("BOUNCE_POSITION_IDX", "0") or 0)

# Only amend the conditional order if trigger price changed by >= this many ticks
MIN_AMEND_TICKS = int(os.getenv("BOUNCE_MIN_AMEND_TICKS", "1"))

# Safety: do not arm if indicator too close to price (avoid immediate trigger)
ENTRY_OFFSET_TICKS = int(os.getenv("BOUNCE_ENTRY_OFFSET_TICKS", "0"))


# -----------------------------
# HTTP / Signing
# -----------------------------

session = requests.Session()
session.headers.update({"Content-Type": "application/json"})


def _resolve_creds() -> Tuple[str, str, str, str]:
    """
    Returns (mode, api_key, api_secret, base_url)
    Uses CODEX bybit_credentials.py if available.
    """
    if resolve_bybit_credentials:
        mode, key, secret, base_url, _key_src = resolve_bybit_credentials()
        return mode, key, secret, base_url.rstrip("/")
    # Fallback envs
    mode = os.getenv("BYBIT_ENV", "live").strip().lower()
    key = os.getenv("BYBIT_API_KEY1") or os.getenv("BYBIT_API_KEY") or ""
    secret = os.getenv("BYBIT_API_SECRET1") or os.getenv("BYBIT_API_SECRET") or ""
    base_url = os.getenv("BYBIT_BASE_URL") or os.getenv("BYBIT_API_BASE") or "https://api.bybit.com"
    return mode, key, secret, base_url.rstrip("/")


MODE, API_KEY, API_SECRET, BASE_URL = _resolve_creds()

if not API_KEY or not API_SECRET:
    raise SystemExit("Missing Bybit credentials (BYBIT_API_KEY1/BYBIT_API_SECRET1 or legacy vars).")


def _sign_v5(timestamp_ms: str, api_key: str, api_secret: str, body_or_query: str) -> str:
    """
    Bybit V5 SIGN-TYPE=2:
      sign = HMAC_SHA256(secret, timestamp + api_key + recvWindow + body/query)
    """
    payload = f"{timestamp_ms}{api_key}{BYBIT_RECV_WINDOW}{body_or_query}"
    return hmac.new(api_secret.encode(), payload.encode(), hashlib.sha256).hexdigest()


class BrokerRequestError(RuntimeError):
    def __init__(self, message, *, retry_after=None, rejection_code=None):
        super().__init__(message)
        self.retry_after = retry_after
        self.rejection_code = rejection_code


def _broker_json(response, endpoint, *, read):
    """Report status and numeric codes without logging arbitrary broker payloads."""
    status = response.status_code
    if status == 403 and "access too frequent" in response.text.lower():
        raise BrokerRequestError(f"{endpoint}: Bybit IP rate limit. Wait at least 10 minutes before arming again.")
    try:
        payload = response.json()
        raw = payload.get("retCode") if isinstance(payload, dict) else None
        code = int(raw) if isinstance(raw, (int, str)) and str(raw).lstrip("-").isdigit() else None
    except (ValueError, TypeError):
        payload, code = None, None
    if response.ok and code == 0:
        return payload
    limited = status == 429 or code in {429, 10006}
    recoverable = limited or status in {408, 425, 500, 502, 503, 504} or code in {10000, 10016} or (response.ok and code is None)
    pause = 2 if limited else 1
    if limited:
        try:
            pause = max(pause, float(response.headers.get("Retry-After", 0)),
                        int(response.headers.get("X-Bapi-Limit-Reset-Timestamp", 0)) / 1000 - time.time())
        except (ValueError, OverflowError):
            pass
        if pause > 30:
            raise BrokerRequestError(f"{endpoint}: Bybit rate limit exceeds the worker retry window. Check API usage.")
    guidance = ("Rate limited; check aggregate API use." if limited else
                "Bybit rejected the trigger direction against its current price." if code in {110092, 110093} else
                "Check Demo API credentials, clock and permissions." if status in {401,403} or code in {10002,10003,10004,10005,10007,10010}
                else "Check Bybit connectivity and market/account settings.")
    raise BrokerRequestError(f"{endpoint}: HTTP {status}, Bybit code {code if code is not None else 'unavailable'}. {guidance}",
                             retry_after=pause if read and recoverable else None,
                             rejection_code=code if response.ok else None)


def _read_response(url, path, *, params=None, headers=None, timeout=10):
    try:
        response = session.get(url, params=params, headers=headers, timeout=timeout)
    except (requests.Timeout, requests.ConnectionError):
        raise BrokerRequestError(f"{path}: connection unavailable or timed out.", retry_after=1) from None
    return _broker_json(response, path, read=True)


def _public_get(path: str, params: Optional[dict] = None, timeout: float = 10.0) -> dict:
    return _read_response(f"{BASE_URL}{path}", path, params=params or {}, timeout=timeout)


def _signed_post(path: str, body: dict, timeout: float = 10.0) -> dict:
    url = f"{BASE_URL}{path}"
    body_json = json.dumps(body, separators=(",", ":"))
    ts = str(int(time.time() * 1000))
    sig = _sign_v5(ts, API_KEY, API_SECRET, body_json)
    headers = {
        "X-BAPI-API-KEY": API_KEY,
        "X-BAPI-SIGN": sig,
        "X-BAPI-TIMESTAMP": ts,
        "X-BAPI-RECV-WINDOW": BYBIT_RECV_WINDOW,
        "X-BAPI-SIGN-TYPE": "2",
        "Content-Type": "application/json",
    }
    try:
        response = session.post(url, headers=headers, data=body_json, timeout=timeout)
    except requests.RequestException:
        raise BrokerRequestError(f"{path}: submission outcome unconfirmed. Check the existing order link before rearming.") from None
    return _broker_json(response, path, read=False)


# -----------------------------
# Market data helpers
# -----------------------------

@dataclass
class InstrumentFilters:
    tick_size: float
    qty_step: float
    min_qty: float


_instrument_cache: Dict[str, InstrumentFilters] = {}
_symbol_catalog_cache: Dict[str, Dict[str, object]] = {
    "linear": {"ts": 0.0, "symbols": []},
    "spot": {"ts": 0.0, "symbols": []},
    "inverse": {"ts": 0.0, "symbols": []},
}
_symbol_catalog_ttl_seconds = float(os.getenv("BYBIT_SYMBOL_CACHE_TTL_SECONDS", "900"))


def _fetch_symbols_for_category(category: str) -> List[str]:
    symbols: List[str] = []
    cursor: Optional[str] = None
    for _ in range(10):
        params: Dict[str, object] = {"category": category, "limit": 1000}
        if cursor:
            params["cursor"] = cursor
        payload = _public_get("/v5/market/instruments-info", params=params, timeout=10)
        rows = (payload.get("result") or {}).get("list") or []
        if isinstance(rows, list):
            for row in rows:
                if not isinstance(row, dict):
                    continue
                symbol = str(row.get("symbol") or "").strip().upper()
                if symbol:
                    symbols.append(symbol)
        cursor = (payload.get("result") or {}).get("nextPageCursor")
        if not cursor:
            break
    return sorted(set(symbols))


def _get_symbols_for_category_cached(category: str) -> List[str]:
    category_key = category if category in {"linear", "spot", "inverse"} else "linear"
    now = time.time()
    entry = _symbol_catalog_cache.get(category_key) or {"ts": 0.0, "symbols": []}
    cached = entry.get("symbols")
    ts = float(entry.get("ts") or 0.0)
    if isinstance(cached, list) and cached and (now - ts) <= _symbol_catalog_ttl_seconds:
        return list(cached)
    symbols = _fetch_symbols_for_category(category_key)
    _symbol_catalog_cache[category_key] = {"ts": now, "symbols": symbols}
    return symbols


def _normalize_runtime_symbols(raw_symbols: List[str]) -> List[str]:
    normalized: List[str] = []
    seen: set[str] = set()
    choices = _get_symbols_for_category_cached(CATEGORY)
    for raw in raw_symbols:
        resolved = resolve_bybit_symbol_from_choices(
            raw,
            choices,
            preferred_quotes=("USDT", "USDC", "USD"),
            exact_first=True,
        )
        symbol = str((resolved or {}).get("resolved_symbol") or "").strip().upper()
        if not symbol:
            raise BrokerRequestError(f"Unable to resolve Bybit symbol '{raw}' for category '{CATEGORY}'.")
        if symbol in seen:
            continue
        seen.add(symbol)
        normalized.append(symbol)
    return normalized


def _get_instrument_filters(symbol: str) -> InstrumentFilters:
    if symbol in _instrument_cache:
        return _instrument_cache[symbol]

    # /v5/market/instruments-info
    j = _public_get(
        "/v5/market/instruments-info",
        params={"category": CATEGORY, "symbol": symbol},
        timeout=10,
    )
    lst = ((j.get("result") or {}).get("list") or [])
    if not lst:
        raise RuntimeError(f"No instruments-info for {CATEGORY}:{symbol}")

    info = lst[0]
    if info.get("symbol") != symbol:
        raise RuntimeError(f"Mismatched native price grid for {symbol}")
    price_filter = info.get("priceFilter") or {}
    lot_filter = info.get("lotSizeFilter") or {}

    tick = float(price_filter.get("tickSize") or 0)
    step = float(lot_filter.get("qtyStep") or 0)
    min_qty = float(lot_filter.get("minTrdQty") or lot_filter.get("minOrderQty") or 0)

    if not math.isfinite(tick) or not math.isfinite(step) or tick <= 0 or step <= 0:
        raise RuntimeError(f"Bad filters for {symbol}: tick={tick}, step={step}")
    if min_qty <= 0:
        # Some categories use a different field name; keep a sane fallback.
        min_qty = step

    f = InstrumentFilters(tick_size=tick, qty_step=step, min_qty=min_qty)
    _instrument_cache[symbol] = f
    return f


def _get_last_price(symbol: str) -> float:
    j = _public_get("/v5/market/tickers", params={"category": CATEGORY, "symbol": symbol}, timeout=10)
    lst = ((j.get("result") or {}).get("list") or [])
    if not lst:
        raise BrokerRequestError(f"No ticker returned for {CATEGORY}:{symbol}.", retry_after=1)
    field = {"LastPrice": "lastPrice", "MarkPrice": "markPrice", "IndexPrice": "indexPrice"}.get(TRIGGER_BY)
    tick = lst[0]
    if not field:
        raise BrokerRequestError("Invalid trigger source. Select LastPrice, MarkPrice or IndexPrice.")
    if tick.get("symbol") != symbol:
        raise BrokerRequestError(f"Bybit ticker did not match {symbol}.", retry_after=1)
    _fresh_exchange_time(j, f"{TRIGGER_BY} quote for {symbol}")
    try:
        last = float(tick.get(field) or 0.0)
    except (ValueError, TypeError, OverflowError):
        last = 0.0
    if not math.isfinite(last) or last <= 0:
        raise BrokerRequestError(f"Unavailable {TRIGGER_BY} quote for {symbol}.", retry_after=1)
    return last


def _fresh_exchange_time(payload, description):
    try:
        stamp = int(payload.get("time") or 0) / 1000
    except (ValueError, TypeError, OverflowError):
        stamp = 0
    age = time.time() - stamp
    # Admit ordinary exchange/local skew while keeping stale and future data fenced.
    if not -3 <= age <= 15:
        raise BrokerRequestError(f"Stale {description} or clock skew exceeds 3 seconds.", retry_after=1)
    return stamp


def _parse_candles(raw: list) -> List[dict]:
    out: List[dict] = []
    for c in raw:
        if not isinstance(c, list) or len(c) < 6:
            continue
        try:
            out.append(
                {
                    "ts": int(c[0]),
                    "o": float(c[1]),
                    "h": float(c[2]),
                    "l": float(c[3]),
                    "c": float(c[4]),
                    "v": float(c[5]),
                }
            )
        except Exception:
            continue
    return out


def _get_klines(symbol: str, *, end_ms: Optional[int] = None, limit: int = KLINE_LIMIT) -> List[dict]:
    """Fetch up to *limit* klines ending at *end_ms* (ms). Bybit returns reverse-sorted."""
    params = {
        "category": CATEGORY,
        "symbol": symbol,
        "interval": INTERVAL,
        "limit": str(limit),
    }
    if end_ms is not None:
        params["end"] = str(end_ms)
    j = _public_get("/v5/market/kline", params=params, timeout=10)
    candles = ((j.get("result") or {}).get("list") or [])
    out = _parse_candles(candles)
    out.sort(key=lambda x: x["ts"])
    if end_ms is None and out:
        span = int(INTERVAL) * 60 if INTERVAL.isdecimal() else {"D": 86400, "W": 604800, "M": 2678400}[INTERVAL]
        exchange_now = _fresh_exchange_time(j, f"candle response for {symbol}")
        if not 0 <= exchange_now - out[-1]["ts"] / 1000 <= span + 30:
            raise BrokerRequestError(f"Stale indicator candles for {symbol}.", retry_after=1)
    return out


def _anchor_start_ms(anchor: str, now_ms: int) -> int:
    now = datetime.fromtimestamp(now_ms / 1000.0, tz=timezone.utc)
    if anchor == "week":
        # ISO week start (Mon 00:00 UTC)
        day_start = datetime(now.year, now.month, now.day, tzinfo=timezone.utc)
        delta_days = day_start.isoweekday() - 1
        week_start = day_start - timedelta(days=delta_days)
        return int(week_start.timestamp() * 1000)
    day_start = datetime(now.year, now.month, now.day, tzinfo=timezone.utc)
    return int(day_start.timestamp() * 1000)


def _get_klines_since_anchor(symbol: str, anchor: str) -> List[dict]:
    """Fetch klines back until we cover the anchor start (UTC)."""
    now_ms = int(time.time() * 1000)
    start_ms = _anchor_start_ms(anchor, now_ms)

    merged: Dict[int, dict] = {}
    end_ms: Optional[int] = None

    # In the worst case (1m VWAP week) we may need ~11 pages. Keep some headroom.
    for _ in range(20):
        batch = _get_klines(symbol, end_ms=end_ms, limit=KLINE_LIMIT)
        if not batch:
            break
        for c in batch:
            merged[c["ts"]] = c
        earliest = min(c["ts"] for c in batch)
        if earliest <= start_ms:
            break
        end_ms = earliest - 1
        if end_ms <= 0:
            break

    out = [c for ts, c in merged.items() if ts >= start_ms]
    out.sort(key=lambda x: x["ts"])
    return out


# -----------------------------
# Indicator math
# -----------------------------

def _ema(values: List[float], length: int) -> Optional[float]:
    if length <= 0 or len(values) < length:
        return None
    alpha = 2.0 / (length + 1.0)
    e = values[0]
    for v in values[1:]:
        e = alpha * v + (1 - alpha) * e
    return float(e)


def _vwap(candles: List[dict]) -> Optional[float]:
    if not candles:
        return None
    window = candles
    pv = 0.0
    vv = 0.0
    for c in window:
        # typical price (H+L+C)/3
        tp = (c["h"] + c["l"] + c["c"]) / 3.0
        vol = max(float(c["v"]), 0.0)
        pv += tp * vol
        vv += vol
    if vv <= 0:
        return None
    return pv / vv


# -----------------------------
# Rounding helpers
# -----------------------------

def _floor_to_tick(price: float, tick: float) -> float:
    return math.floor(price / tick) * tick


def _ceil_to_tick(price: float, tick: float) -> float:
    return math.ceil(price / tick) * tick


def _round_qty_step(qty: float, step: float) -> float:
    # round down to step
    return math.floor(qty / step) * step


# -----------------------------
# Trading helpers
# -----------------------------

def _make_order_link_id(symbol: str, strategy: str) -> str:
    # Must be <= 36 chars
    session_token = "".join(ch for ch in SESSION_ID.upper() if ch.isalnum())[:14] or "GEN"
    raw = f"BB{session_token}_{symbol}_{strategy}_{INTERVAL}"
    return raw[:36]


class TriggerMoved(RuntimeError):
    def __init__(self, message, approach, *, broker_rejection=False):
        super().__init__(message)
        self.approach = approach
        self.broker_rejection = broker_rejection


def _place_or_amend_conditional_market(
    *,
    symbol: str,
    side: str,  # "Buy" / "Sell"
    qty: str,
    trigger_price: float,
    trigger_direction: int,  # 1 rise-to, 2 fall-to
    tp: Optional[float],
    sl: Optional[float],
    order_link_id: str,
    tracked_order_id: Optional[str] = None,
    reporter=None,
    indicator=None,
) -> str:
    """
    Amend an already tracked order, or create the first session-owned order.
    An amend failure is ambiguous and must never be treated as permission to create.
    """
    filters = _get_instrument_filters(symbol)
    tick = filters.tick_size

    if trigger_direction not in (1, 2):
        raise ValueError("Invalid Bybit trigger direction.")
    last = _get_last_price(symbol)
    approach = entry_approach(last, indicator if indicator is not None else trigger_price,
                              trigger_price, tick, rising=trigger_direction == 1, source=TRIGGER_BY)
    blocked = entry_wait_detail(approach, armed=bool(tracked_order_id))
    if blocked:
        raise TriggerMoved(f"Final quote check. {blocked}", approach)

    body_amend = {
        "category": CATEGORY,
        "symbol": symbol,
        "orderLinkId": order_link_id,
        "triggerPrice": f"{trigger_price:.12f}".rstrip("0").rstrip("."),
    }

    record_submission(SESSION_ID, execution_identity=execution_identity(MODE, BASE_URL, API_KEY))
    if reporter:
        reporter.publish("submitting", detail="Waiting for broker acknowledgement.", submission_attempted=True,
                         approach=approach)
    book = exits.ExitBook()
    scope = exits.scope_for(MODE)
    if scope.fingerprint != exits.credential_scope(MODE,BASE_URL,API_KEY,API_SECRET,scope.profile).fingerprint:
        raise ValueError("Bounce protection credentials changed; do not submit")
    if not sl or not tp:
        raise ValueError("Bounce needs a target and entry stop")
    if tracked_order_id:
        body_amend["orderId"] = tracked_order_id
        body_amend["qty"] = qty
        protection = next((r for r in book.all() if r["scope"]==vars(scope)
                          and r["entry"]==order_link_id and r["oid"]==tracked_order_id
                          and r["owner"]=="Bounce" and r["instrument"]==symbol),None)
        if not protection or protection["status"]!=exits.PENDING:
            raise ValueError("Pre-upgrade or uncertain Bounce order: automatic conversion disabled")
        if sl is not None:
            body_amend["stopLoss"] = f"{sl:.12f}".rstrip("0").rstrip(".")
        try:
            proposal=dict(trigger=body_amend["triggerPrice"],stop=body_amend["stopLoss"],
                          qty=str(qty),target=f"{tp:.12f}".rstrip("0").rstrip("."),at=time.time())
            book.update(protection["key"],amending=proposal)
            amend_resp = _signed_post("/v5/order/amend", body_amend, timeout=10)
        except BrokerRequestError as exc:
            # These broker codes expressly reject the change for its direction.
            # Reconcile the original ID on the next poll before considering an amend.
            if exc.rejection_code == (110092 if trigger_direction == 1 else 110093):
                book.update(protection["key"],amending=None)
                raise TriggerMoved("Bybit rejected the amendment after price moved. Checking the existing order.",
                                   approach, broker_rejection=True) from None
            raise
        amend_result = amend_resp.get("result") if isinstance(amend_resp, dict) else {}
        cache_bybit_demo_tpsl_request(
            order_id=str((amend_result or {}).get("orderId") or ""),
            order_link_id=order_link_id,
            parent_order_link_id=None,
            symbol=symbol,
            side=side,
            take_profit=tp,
            stop_loss=sl,
            source="bounce_conditional_amend",
        )
        amended_order_id = str((amend_result or {}).get("orderId") or "")
        if amended_order_id != tracked_order_id:
            raise BrokerRequestError("Bybit amend acknowledgement did not confirm the owned order ID. Reconcile the existing order.")
        print(f"[AMEND] {symbol} {order_link_id} trigger={trigger_price}")
        record_entry_plan(SESSION_ID, amended_order_id, entry=trigger_price, stop=sl, target=tp, tick=tick, qty=qty)
        return amended_order_id

    body_create = {
        "category": CATEGORY,
        "symbol": symbol,
        "side": side,
        "orderType": "Market",
        "qty": qty,
        "triggerPrice": f"{trigger_price:.12f}".rstrip("0").rstrip("."),
        "triggerDirection": trigger_direction,
        "triggerBy": TRIGGER_BY,
        "orderLinkId": order_link_id,
    }

    # Optional TP/SL on entry
    if tp is not None:
        body_create["takeProfit"] = f"{tp:.12f}".rstrip("0").rstrip(".")
    if sl is not None:
        body_create["stopLoss"] = f"{sl:.12f}".rstrip("0").rstrip(".")

    body_create.update(positionIdx=POSITION_IDX,slTriggerBy="LastPrice")
    intent=exits.stage_entry(book,scope,body_create,grid=tick,owner="Bounce")
    create_resp = _signed_post("/v5/order/create", body_create, timeout=10)
    create_result = create_resp.get("result") if isinstance(create_resp, dict) else {}
    created_order_id = str((create_result or {}).get("orderId") or "")
    if not created_order_id:
        raise BrokerRequestError("Bybit create acknowledgement lacked an order ID. Reconcile by the existing order link.")
    try:
        book.update(intent,oid=created_order_id)
    except ValueError:
        # Worker may already be reading this exact link.
        print("[EXIT] Checking broker identity via registered entry link")
    cache_bybit_demo_tpsl_request(
        order_id=created_order_id,
        order_link_id=order_link_id,
        parent_order_link_id=None,
        symbol=symbol,
        side=side,
        take_profit=tp,
        stop_loss=sl,
        source="bounce_conditional_create",
    )
    _last_order_link_by_symbol[symbol] = order_link_id
    print(f"[CREATE] {symbol} {order_link_id} side={side} trigger={trigger_price} qty={qty}")
    record_entry_plan(SESSION_ID, created_order_id, entry=trigger_price, stop=sl, target=tp, tick=tick, qty=qty)
    return created_order_id


def _compute_tp_sl(entry: float, tick: float, side: str) -> Tuple[Optional[float], Optional[float]]:
    """Compute SL in ticks and TP from net RR (fee-aware)."""
    if SL_TICKS <= 0:
        return None, None
    price, grid = Decimal(str(entry)), Decimal(str(tick))
    distance = Decimal(SL_TICKS) * grid
    buy = side == "Buy"
    stop = price - distance if buy else price + distance
    sl = (stop / grid).to_integral_value(rounding=ROUND_FLOOR if buy else ROUND_CEILING) * grid
    fee = Decimal(str(_fee_rate_for_category(CATEGORY)))
    if RR_RATIO <= 0 or fee >= 1:
        return None, float(sl)
    net_loss = distance + fee * (price + stop)
    if net_loss <= 0:
        return None, float(sl)
    required = (net_loss * Decimal(str(RR_RATIO)) + 2 * price * fee) / (1 - fee)
    move = (required / grid).to_integral_value(rounding=ROUND_CEILING) * grid
    target = price + move if buy else price - move
    tp = (target / grid).to_integral_value(rounding=ROUND_CEILING if buy else ROUND_FLOOR) * grid
    return float(tp), float(sl)


def _fee_rate_for_category(category: str) -> float:
    return 0.001 if category == "spot" else 0.0006


def _signed_get(path: str, params: dict, timeout: float = 10.0) -> dict:
    from urllib.parse import urlencode

    query = urlencode(params)
    ts = str(int(time.time() * 1000))
    sig = _sign_v5(ts, API_KEY, API_SECRET, query)
    headers = {
        "X-BAPI-API-KEY": API_KEY,
        "X-BAPI-SIGN": sig,
        "X-BAPI-TIMESTAMP": ts,
        "X-BAPI-RECV-WINDOW": BYBIT_RECV_WINDOW,
        "X-BAPI-SIGN-TYPE": "2",
    }
    url = f"{BASE_URL}{path}?{query}"
    return _read_response(url, path, headers=headers, timeout=timeout)


_balance_cache: Tuple[float, float] = (0.0, 0.0)
_last_order_link_by_symbol: Dict[str, str] = {}
_constraint_failure: Optional[str] = None


def _tracked_order_state(symbol: str, order_link_id: str, order_id: str) -> Tuple[str, Optional[dict]]:
    """Return terminal lifecycle state for this session's order only."""
    params = {"category": CATEGORY, "symbol": symbol, "orderLinkId": order_link_id}
    for endpoint in ("/v5/order/realtime", "/v5/order/history"):
        payload = _signed_get(endpoint, params, timeout=10)
        rows = ((payload.get("result") or {}).get("list") or []) if isinstance(payload, dict) else []
        for row in rows:
            if (not isinstance(row, dict) or row.get("symbol", symbol) != symbol
                    or str(row.get("orderId") or "") != order_id
                    or str(row.get("orderLinkId") or "") != order_link_id):
                continue
            status = str(row.get("orderStatus") or "").strip().lower()
            if status in {"filled", "partiallyfilledcanceled"} or (
                    status in {"cancelled", "canceled"} and float(row.get("cumExecQty") or 0) > 0):
                return "filled", row
            if status in {"triggered", "partiallyfilled", "new"}:
                return "triggered", row
            if status in {"cancelled", "canceled", "rejected", "deactivated"}:
                return "cancelled", row
            if status in {"untriggered", "pending"}:
                return "armed", row
    return "unknown", None


def _terminal_log(symbol: str, order_link_id: str, order_id: str, state: str) -> None:
    print(
        f"[ONE_SHOT_TERMINAL] broker=bybit instrument={symbol} session={SESSION_ID or 'n/a'} "
        f"order={order_id or order_link_id} state={state}"
    )


def _advance_tracked_entry(symbol: str, tracked: dict, reporter=None) -> str:
    """Wait through delayed broker visibility without submitting a replacement."""
    if tracked.get("terminal"):
        return tracked["terminal"]
    try:
        state, row = _tracked_order_state(symbol, tracked["link"], tracked["id"])
    except BrokerRequestError:
        raise
    except (RuntimeError, ValueError, requests.RequestException):
        state, row = "unknown", None
    if state in {"unknown", "triggered"} or (state == "armed" and tracked.get("was_triggered")):
        if state == "triggered":
            tracked["was_triggered"] = True
        since = tracked.setdefault("waiting_since", time.monotonic())
        if time.monotonic() - since < 60:
            if reporter:
                reporter.publish("reconciling", detail=("Triggered; awaiting execution confirmation." if tracked.get("was_triggered")
                                                        else "Awaiting broker acknowledgement for the existing order."))
            return "wait"
        state = "triggered" if tracked.get("was_triggered") else "uncertain"
    if state == "armed":
        tracked.pop("waiting_since", None)
        # Amend acknowledgement is asynchronous. Wait for the exact price to
        # appear on the untriggered order before allowing another amendment.
        try:
            raw_price = float(row.get("triggerPrice") or 0)
        except (TypeError, ValueError, OverflowError):
            raw_price = 0
        confirmed = raw_price if math.isfinite(raw_price) and raw_price > 0 else None
        if confirmed is not None:
            tracked["confirmed_trigger"] = confirmed
        previous_confirmation = tracked.get("confirmed_trigger")
        requested = tracked.get("requested_trigger")
        expected = tracked.get("requested_protection", {})
        pending_protection = any(positive_decimal(row.get(k)) != positive_decimal(v)
                                 for k, v in expected.items() if v is not None)
        if pending_protection or (requested is not None and (confirmed is None or Decimal(str(confirmed)) != Decimal(str(requested)))):
            since = tracked.setdefault("amend_wait_since", time.monotonic())
            if time.monotonic() - since >= 60:
                tracked["terminal"] = "uncertain"
                if reporter:
                    reporter.publish("uncertain", detail="Broker did not confirm the requested trigger. Check the original order.",
                                     confirmed_trigger=previous_confirmation)
                return "uncertain"
            if reporter:
                reporter.publish("reconciling", detail="Awaiting the broker's confirmed trigger price.",
                                 confirmed_trigger=previous_confirmation)
            return "wait"
        tracked.pop("amend_wait_since", None)
        tracked.pop("requested_protection", None)
        if reporter and (reporter.fields.get("state") != "armed" or reporter.fields.get("confirmed_trigger") != previous_confirmation):
            reporter.publish("armed", confirmed_trigger=previous_confirmation, trigger=previous_confirmation, detail="")
        return state
    tracked["terminal"] = state
    if reporter:
        reporter.publish(state, detail="Triggered; final execution is unconfirmed. Check the existing broker order."
                         if state == "triggered" else "")
    if state == "filled" and not exits.ExitBook().owns_entry(MODE, symbol, tracked["link"]):
        # Legacy sessions alone keep their original attached-market handling.
        # A symbol match alone does not identify a position safe to modify.
        pos = _get_open_position(symbol)
        confirmed_settings = all(positive_decimal(row.get(k)) == positive_decimal(v)
                                 for k, v in tracked.get("requested_protection", {}).items() if v is not None) if row else False
        if pos is not None and confirmed_settings and _owns_filled_position(symbol, pos, row):
            with worker_mutation(SESSION_ID):
                _apply_trading_stop_from_fill(symbol=symbol, tick=_get_instrument_filters(symbol).tick_size, position=pos)
    _terminal_log(symbol, tracked["link"], tracked["id"], state)
    return state


def _owns_filled_position(symbol, position, order):
    if (not order or str(position.get("side")) != order.get("side")
            or str(position.get("positionIdx")) != str(POSITION_IDX)
            or Decimal(str(position.get("size") or 0)) != Decimal(str(order.get("cumExecQty") or 0))):
        return False
    if position.get("orderId") == order["orderId"]:
        return True
    seq = str(position.get("seq") or "")
    if not seq or seq == "-1":
        return False
    payload = _signed_get("/v5/execution/list", {"category": CATEGORY, "symbol": symbol, "orderId": order["orderId"]})
    executions = (payload.get("result") or {}).get("list") or []
    return any(e.get("orderId") == order["orderId"] and e.get("symbol") == symbol and
               e.get("side") == order["side"] and str(e.get("seq")) == seq for e in executions)



def _get_account_balance() -> float:
    global _balance_cache
    now = time.time()
    cached_ts, cached_bal = _balance_cache
    if cached_ts and (now - cached_ts) < 15:
        return cached_bal

    if ACCOUNT_BALANCE_RAW != "auto":
        bal = float(ACCOUNT_BALANCE_RAW)
        _balance_cache = (now, bal)
        return bal

    payload = _signed_get(
        "/v5/account/wallet-balance",
        params={"accountType": ACCOUNT_TYPE, "coin": ACCOUNT_ASSET},
        timeout=10,
    )
    lst = ((payload.get("result") or {}).get("list") or [])
    for item in lst:
        for c in item.get("coin", []) or []:
            if (c.get("coin") or "").upper() == ACCOUNT_ASSET:
                raw = c.get("walletBalance") or c.get("equity") or c.get("availableToWithdraw") or "0"
                bal = float(raw)
                _balance_cache = (now, bal)
                return bal
    raise BrokerRequestError(f"No {ACCOUNT_ASSET} balance was returned for {ACCOUNT_TYPE}. Check the selected account and funding.")


def _risk_qty(
    *,
    entry: float,
    side: str,
    tick: float,
    qty_step: float,
    min_qty: float,
    fee_rate: float,
) -> Optional[float]:
    if RISK_MODE != "percent" or RISK_PCT <= 0 or SL_TICKS <= 0:
        return None

    balance = _get_account_balance()
    risk_amount = balance * (RISK_PCT / 100.0)

    stop_distance = SL_TICKS * tick
    stop_price = entry - stop_distance if side == "Buy" else entry + stop_distance

    net_per_unit_loss = stop_distance + fee_rate * (entry + stop_price)
    if net_per_unit_loss <= 0:
        return None

    raw_qty = risk_amount / net_per_unit_loss
    steps = max(1, math.ceil(raw_qty / qty_step))
    qty = steps * qty_step
    if qty < min_qty:
        return None
    return qty


def _evaluate_constraints(
    *,
    balance: float,
    qty: float,
    entry: float,
    tp: Optional[float],
    sl: Optional[float],
    side: str,
    fee_rate: float,
) -> Tuple[Optional[float], Optional[float]]:
    if balance <= 0 or qty <= 0 or sl is None or tp is None:
        return None, None
    stop_move = abs(entry - sl)
    tp_move = abs(tp - entry)
    stop_net_per_unit = stop_move + fee_rate * (entry + sl)
    tp_net_per_unit = tp_move - fee_rate * (entry + tp)
    risk_pct = (qty * stop_net_per_unit / balance) * 100 if stop_net_per_unit > 0 else None
    reward_pct = (qty * tp_net_per_unit / balance) * 100 if tp_net_per_unit > 0 else None
    return risk_pct, reward_pct


def _position_entry_price(pos: dict) -> float:
    for key in ("avgPrice", "avgEntryPrice", "entryPrice", "sessionAvgPrice"):
        raw = pos.get(key)
        if raw is None:
            continue
        try:
            val = float(raw)
        except Exception:
            continue
        if val > 0:
            return val
    return 0.0


def _get_open_position(symbol: str) -> Optional[dict]:
    """Return the first non-zero position payload for symbol (or None)."""
    try:
        payload = _signed_get(
            "/v5/position/list",
            params={"category": CATEGORY, "symbol": symbol},
            timeout=10,
        )
    except Exception:
        return None

    lst = ((payload.get("result") or {}).get("list") or [])
    for pos in lst:
        if (pos.get("symbol") or "").upper() != symbol.upper():
            continue
        raw_size = (
            pos.get("size")
            or pos.get("qty")
            or pos.get("positionQty")
            or pos.get("positionSize")
            or "0"
        )
        try:
            size = float(raw_size)
        except Exception:
            size = 0.0
        if abs(size) > 0:
            return pos
    return None


def _has_open_position(symbol: str) -> bool:
    return _get_open_position(symbol) is not None


def _set_trading_stop(*, symbol: str, tp: Optional[float], sl: Optional[float]) -> None:
    body: dict = {
        "category": CATEGORY,
        "symbol": symbol,
        "tpslMode": "Full",
        "positionIdx": POSITION_IDX,
        "tpTriggerBy": TRIGGER_BY,
        "slTriggerBy": TRIGGER_BY,
    }
    if tp is not None:
        body["takeProfit"] = f"{tp:.12f}".rstrip("0").rstrip(".")
    if sl is not None:
        body["stopLoss"] = f"{sl:.12f}".rstrip("0").rstrip(".")
    _signed_post("/v5/position/trading-stop", body, timeout=10)


def _apply_trading_stop_from_fill(*, symbol: str, tick: float, position: Optional[dict] = None) -> bool:
    global _constraint_failure
    if SL_TICKS <= 0 and RR_RATIO <= 0:
        return True
    if CATEGORY not in {"linear", "inverse"}:
        return True

    pos: Optional[dict] = None
    entry = 0.0
    for _ in range(10):
        pos = position if position is not None else _get_open_position(symbol)
        if not pos:
            return False
        entry = _position_entry_price(pos)
        if entry > 0:
            break
        time.sleep(0.4)

    if not pos or entry <= 0:
        print(f"[WARN] {symbol} position detected but avg entry price unavailable; TP/SL not adjusted.")
        return False

    side = (pos.get("side") or "").strip().title()
    if side not in {"Buy", "Sell"}:
        raw_size = pos.get("size") or pos.get("qty") or "0"
        try:
            size = float(raw_size)
        except Exception:
            size = 0.0
        side = "Buy" if size >= 0 else "Sell"

    tp, sl = _compute_tp_sl(entry, tick, side)
    if tp is None and sl is None:
        return True

    qty_raw = pos.get("size") or pos.get("qty") or "0"
    try:
        qty = abs(float(qty_raw))
    except Exception:
        qty = 0.0

    fee_rate = _fee_rate_for_category(CATEGORY)
    balance = _get_account_balance() if (RISK_MODE == "percent" and RISK_PCT > 0) else 0.0
    risk_pct, reward_pct = _evaluate_constraints(
        balance=balance,
        qty=qty,
        entry=entry,
        tp=tp,
        sl=sl,
        side=side,
        fee_rate=fee_rate,
    )
    min_reward_pct = RISK_PCT * RR_RATIO
    if (
        RISK_MODE == "percent"
        and RISK_PCT > 0
        and RR_RATIO > 0
        and (risk_pct is None or reward_pct is None or risk_pct < RISK_PCT or reward_pct < min_reward_pct)
    ):
        _constraint_failure = (
            f"failed-to-meet-constraints symbol={symbol} risk_pct={risk_pct} reward_pct={reward_pct} "
            f"required_risk_pct>={RISK_PCT} required_reward_pct>={min_reward_pct}"
        )
        print(f"[CONSTRAINT_FAIL] {_constraint_failure}")
        return False

    _set_trading_stop(symbol=symbol, tp=tp, sl=sl)
    saved = worker_checkpoint(SESSION_ID) or {}
    if saved.get("order_id"):
        record_entry_plan(SESSION_ID, saved["order_id"], filled=True, entry=entry, stop=sl, target=tp, tick=tick, qty=qty)
    cache_bybit_demo_tpsl_request(
        order_id="",
        order_link_id=_last_order_link_by_symbol.get(symbol, ""),
        parent_order_link_id=None,
        symbol=symbol,
        side=side,
        take_profit=tp,
        stop_loss=sl,
        source="bounce_fill_recomputed",
    )
    print(f"[TP/SL] {symbol} set from fill entry={entry} tp={tp} sl={sl} (tick={tick})")
    return True


# Track last trigger price we armed per (symbol,strategy) to avoid spam amends
_last_armed_trigger: Dict[str, float] = {}


def _should_amend(key: str, new_trigger: float, tick: float) -> bool:
    prev = _last_armed_trigger.get(key)
    if prev is None:
        return True
    movement = abs(Decimal(str(new_trigger)) - Decimal(str(prev)))
    return movement > 0 and movement >= Decimal(str(tick)) * MIN_AMEND_TICKS


# -----------------------------
# Main loop
# -----------------------------

def _desired_trigger_for_strategy(symbol: str, strategy: str) -> Optional[Tuple[str, int, float]]:
    """
    Returns (side, triggerDirection, indicator_price_raw)
    """
    strategy = (strategy or "").strip().lower()

    if strategy in {"ema", "ema_long", "ema9_long"}:
        candles = _get_klines(symbol)
        if len(candles) < EMA_LEN + 2:
            return None
        closes = [c["c"] for c in candles]
        ema_val = _ema(closes, EMA_LEN)
        if ema_val is None:
            return None
        if strategy in {"ema_long", "ema9_long"}:
            return ("Buy", 2, ema_val)
        return (BOUNCE_SIDE, 2 if BOUNCE_SIDE == "Buy" else 1, ema_val)

    if strategy in {"ema_short", "ema9_short"}:
        candles = _get_klines(symbol)
        if len(candles) < EMA_LEN + 2:
            return None
        closes = [c["c"] for c in candles]
        ema_val = _ema(closes, EMA_LEN)
        if ema_val is None:
            return None
        return ("Sell", 1, ema_val)

    if strategy in {"vwap", "vwap_long"}:
        candles = _get_klines_since_anchor(symbol, VWAP_ANCHOR)
        if len(candles) < 2:
            return None
        vwap_val = _vwap(candles)
        if vwap_val is None:
            return None
        if strategy == "vwap_long":
            return ("Buy", 2, vwap_val)
        return (BOUNCE_SIDE, 2 if BOUNCE_SIDE == "Buy" else 1, vwap_val)

    if strategy == "vwap_short":
        candles = _get_klines_since_anchor(symbol, VWAP_ANCHOR)
        if len(candles) < 2:
            return None
        vwap_val = _vwap(candles)
        if vwap_val is None:
            return None
        return ("Sell", 1, vwap_val)

    return None


def main() -> None:
    global SL_TICKS, RR_RATIO, RISK_PCT
    reporter = WorkerStatus(SESSION_ID)
    if not API_KEY or not API_SECRET:
        reporter.publish("failed", detail="Bybit credentials are unavailable for the selected account.")
        return
    if not math.isfinite(POLL_SECONDS) or POLL_SECONDS < 1:
        reporter.publish("failed", detail="Poll Seconds must be a finite number of at least one second.")
        return
    print(f"MODE={MODE} BASE={BASE_URL} CATEGORY={CATEGORY} INTERVAL={INTERVAL} TRIGGER_BY={TRIGGER_BY}")
    print(f"SYMBOLS={SYMBOLS}")
    print(f"STRATEGIES={STRATEGIES}")
    print(f"POLL_SECONDS={POLL_SECONDS} EMA_LEN={EMA_LEN} VWAP_ANCHOR={VWAP_ANCHOR} SIDE={BOUNCE_SIDE} SESSION_ID={SESSION_ID or 'n/a'}")
    print(f"RR_RATIO={RR_RATIO} SL_TICKS={SL_TICKS} RISK_MODE={RISK_MODE} RISK_PCT={RISK_PCT}")

    active_symbols = None
    tracked_orders: Dict[str, dict] = {}
    consecutive_read_errors = 0
    stage = "startup"
    reporter.publish("starting", execution_identity=execution_identity(MODE, BASE_URL, API_KEY))
    original_risk = SL_TICKS, RR_RATIO, RISK_PCT
    accepted_risk = original_risk
    applied_revision = 0
    while True:
        try:
            session = worker_checkpoint(SESSION_ID) or {}
            revision = session.get("worker_revision", 0)
            settings = session.get("worker_settings") or {}
            # Any fill is handled with the last acknowledged order's risk settings.
            SL_TICKS, RR_RATIO, RISK_PCT = accepted_risk
            if active_symbols is None:
                active_symbols = _normalize_runtime_symbols(SYMBOLS)
            for sym in list(active_symbols):
                tracked = tracked_orders.get(sym)
                if tracked:
                    stage = "order reconciliation"
                    state = _advance_tracked_entry(sym, tracked, reporter)
                    if state == "wait":
                        continue
                    if state != "armed":
                        return

                SL_TICKS = int(settings.get("stop_loss_ticks", original_risk[0]))
                RR_RATIO = float(settings.get("risk_reward", original_risk[1]))
                RISK_PCT = float(settings.get("risk_value", original_risk[2]))
                stage = "instrument price grid"
                filters = _get_instrument_filters(sym)
                tick = filters.tick_size

                stage = "selected market quote"
                last = _get_last_price(sym)

                for strat in STRATEGIES:
                    if tracked and strat != tracked["strategy"]:
                        continue
                    key = f"{sym}:{strat}"
                    stage = "indicator candles"
                    desired = _desired_trigger_for_strategy(sym, strat)
                    if not desired:
                        reporter.publish("armed" if tracked else "monitoring", detail="Waiting for sufficient indicator candles.", approach=None)
                        continue

                    side, trig_dir, raw_level = desired

                    offset = ENTRY_OFFSET_TICKS if strat.startswith("ema") else 0
                    trigger = entry_trigger(raw_level, offset, tick, side)
                    approach = entry_approach(last, raw_level, trigger, tick, rising=trig_dir == 1, source=TRIGGER_BY)
                    tp, sl = _compute_tp_sl(trigger, tick, side)
                    approach.update(stop=sl, target=tp)
                    detail = entry_wait_detail(approach, armed=bool(tracked))
                    if detail:
                        reporter.publish("armed" if tracked else "monitoring", detail=detail, approach=approach)
                        continue
                    if revision == applied_revision and not _should_amend(key, trigger, tick):
                        reporter.publish("armed", detail="", approach=approach)
                        continue

                    fee_rate = _fee_rate_for_category(CATEGORY)
                    stage = "risk sizing"
                    risk_qty = _risk_qty(
                        entry=trigger,
                        side=side,
                        tick=tick,
                        qty_step=filters.qty_step,
                        min_qty=filters.min_qty,
                        fee_rate=fee_rate,
                    )

                    if risk_qty is None:
                        qty_s = QTY_MAP.get(sym, DEFAULT_QTY)
                        try:
                            qty_f = float(qty_s)
                        except Exception:
                            qty_f = float(DEFAULT_QTY)
                        qty_f = _round_qty_step(qty_f, filters.qty_step)
                    else:
                        qty_f = max(filters.min_qty, risk_qty)

                    if qty_f < filters.min_qty:
                        reporter.publish("armed" if tracked else "monitoring", detail="Quantity is below the broker minimum.")
                        continue

                    qty = f"{qty_f:.12f}".rstrip("0").rstrip(".")

                    if RISK_MODE == "percent" and RISK_PCT > 0 and RR_RATIO > 0:
                        balance = _get_account_balance()
                        risk_pct, reward_pct = _evaluate_constraints(
                            balance=balance,
                            qty=qty_f,
                            entry=trigger,
                            tp=tp,
                            sl=sl,
                            side=side,
                            fee_rate=fee_rate,
                        )
                        min_reward_pct = RISK_PCT * RR_RATIO
                        if (
                            risk_pct is None
                            or reward_pct is None
                            or risk_pct < RISK_PCT
                            or reward_pct < min_reward_pct
                        ):
                            print(
                                "[CONSTRAINT_REJECT] symbol=%s strategy=%s risk_pct=%s reward_pct=%s required_risk_pct>=%s required_reward_pct>=%s"
                                % (sym, strat, risk_pct, reward_pct, RISK_PCT, min_reward_pct)
                            )
                            reporter.publish("armed" if tracked else "monitoring", detail="Broker sizing does not meet the configured risk/reward limits.")
                            continue

                    order_link_id = tracked["link"] if tracked else _make_order_link_id(sym, strat)
                    _last_order_link_by_symbol[sym] = order_link_id

                    try:
                        stage = "conditional order"
                        with worker_mutation(SESSION_ID):
                            if (worker_checkpoint(SESSION_ID) or {}).get("worker_revision", 0) != revision:
                                continue
                            order_id = _place_or_amend_conditional_market(
                                symbol=sym, side=side, qty=qty, trigger_price=trigger, trigger_direction=trig_dir,
                                tp=tp, sl=sl, order_link_id=order_link_id, tracked_order_id=tracked["id"] if tracked else None,
                                reporter=reporter, indicator=raw_level,
                            )
                    except TriggerMoved as exc:
                        state = "reconciling" if exc.broker_rejection else "armed" if tracked else "monitoring"
                        reporter.publish(state, detail=str(exc), approach=exc.approach)
                        continue

                    if not order_id:
                        _terminal_log(sym, order_link_id, tracked["id"] if tracked else "", "uncertain")
                        return
                    if not tracked:
                        tracked_orders[sym] = {"id": order_id, "link": order_link_id, "strategy": strat}
                        tracked = tracked_orders[sym]

                    if revision != applied_revision:
                        tracked["requested_protection"] = {"stopLoss": sl, "qty": qty}
                    applied_revision = revision
                    accepted_risk = SL_TICKS, RR_RATIO, RISK_PCT
                    tracked["requested_trigger"] = trigger
                    reporter.publish("reconciling", order_id=order_id, indicator=raw_level,
                                     detail="Awaiting confirmation of the conditional order.")
                    _last_armed_trigger[key] = trigger
                    break

            if not active_symbols:
                print("No active instruments remaining (all triggered). Exiting.")
                return

            consecutive_read_errors = 0
            time.sleep(POLL_SECONDS)

        except BrokerRequestError as exc:
            submitted = bool(reporter.fields.get("submission_attempted"))
            consecutive_read_errors += 1
            if reporter.fields.get("state") == "filled":
                reporter.publish("filled", detail=f"Post-fill verification: {exc}")
                return
            if exc.retry_after is None or consecutive_read_errors > 5:
                reporter.publish("uncertain" if submitted else "failed",
                                 detail=f"{exc}" + (" Read retry window exhausted." if exc.retry_after is not None else ""),
                                 approach=None)
                return
            reporter.publish("reconciling" if submitted else "monitoring",
                             detail=f"{exc} Retrying read only ({consecutive_read_errors}/5).", approach=None)
            time.sleep(max(POLL_SECONDS, exc.retry_after, min(16, 2 ** (consecutive_read_errors - 1))))
        except (StopRequested, KeyboardInterrupt):
            print("Stopped.")
            return
        except Exception as exc:
            if reporter.fields.get("state") == "filled":
                reporter.publish("filled", detail="Filled; post-fill protection update could not be verified.")
            else:
                reporter.publish("uncertain" if reporter.fields.get("submission_attempted") else "failed",
                                 detail=f"{stage.capitalize()} failed ({type(exc).__name__}). Check that stage in the session log.")
            state = reporter.fields.get("state", "failed")
            print(f"[ONE_SHOT_TERMINAL] broker=bybit instrument={','.join(active_symbols or SYMBOLS)} "
                  f"session={SESSION_ID or 'n/a'} order={reporter.fields.get('order_id') or 'unknown'} "
                  f"state={state} error={type(exc).__name__}")
            return


if __name__ == "__main__":
    main()
