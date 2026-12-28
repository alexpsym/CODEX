"""Web UI wrapper for the unified bounce trader (Bybit + OANDA)."""
from __future__ import annotations

import atexit
import json
import math
import os
import subprocess
import sys
import threading
import time
from decimal import Decimal, InvalidOperation
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional
from uuid import uuid4

import requests
from flask import Flask, jsonify, render_template_string, request

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from shared.bounce_particulars import launch_settings
from shared.bounce_sessions import ACTIVE, TERMINAL, session_view
from shared.bounce_control import SESSION_PATTERN, control_lock, legacy_terminal, load_sessions, reconcile_stop, save_sessions
from shared.bounce_process import legacy_worker
from shared.env_bootstrap import load_master_env
from shared.symbol_resolution import normalize_oanda_symbol_query, resolve_bybit_symbol_from_choices

load_master_env(base_dir=ROOT_DIR)


APP = Flask(__name__)
BASE_DIR = Path(__file__).resolve().parent
RUNTIME_DATA_DIR = ROOT_DIR / "render" / "data"
CONFIG_PATH = RUNTIME_DATA_DIR / "bounce_trader_config.json"
BOUNCE_TRADERS_PATH = RUNTIME_DATA_DIR / "bounce_traders.json"
SESSION_LOG_DIR = RUNTIME_DATA_DIR / "bounce_trader_session_logs"
BYBIT_WORKER_PATH = (BASE_DIR / "bybit_trigger_bounce_trader.py").resolve()
OANDA_WORKER_PATH = (BASE_DIR / "oanda_trigger_bounce_trader.py").resolve()
APP_BASE_PATH = os.getenv("APP_BASE_PATH", "")

DEFAULT_CONFIG: Dict[str, str] = {
    "market": "crypto",  # crypto|fx
    "account_mode": "demo",
    "test_trade": "no",
    "symbols": "BTCUSDT",
    "strategy": "EMA",
    "side": "Buy",
    # Bybit-only
    "category": "linear",
    "trigger_by": "LastPrice",
    # Shared
    "interval": "1",
    "poll_seconds": "2",
    "ema_len": "9",
    "entry_offset_ticks": "0",
    "vwap_anchor": "session",  # session|week (UTC)
    "risk_mode": "fixed_qty",  # fixed_qty|percent|fixed_aud (FX only)
    "risk_pct": "1",
    "risk_aud": "10",
    "rr_ratio": "2",
    "default_qty": "0.001",
    "qty_map": "{}",
    "sl_ticks": "0",
    "min_amend_ticks": "1",
}

_process_lock = threading.Lock()
_session_processes: Dict[str, subprocess.Popen[str]] = {}
_session_logs: Dict[str, object] = {}
_BYBIT_SYMBOL_CACHE: Dict[str, Dict[str, object]] = {
    "linear": {"ts": 0.0, "symbols": []},
    "spot": {"ts": 0.0, "symbols": []},
    "inverse": {"ts": 0.0, "symbols": []},
}
_BYBIT_SYMBOL_CACHE_TTL_SECONDS = float(os.getenv("BYBIT_SYMBOL_CACHE_TTL_SECONDS", "900"))


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _fetch_bybit_symbols(category: str) -> List[str]:
    base_url = os.getenv("BYBIT_BASE_URL") or os.getenv("BYBIT_API_BASE") or "https://api.bybit.com"
    symbols: List[str] = []
    cursor: Optional[str] = None
    for _ in range(10):
        params: Dict[str, object] = {"category": category, "limit": 1000}
        if cursor:
            params["cursor"] = cursor
        resp = requests.get(f"{base_url.rstrip('/')}/v5/market/instruments-info", params=params, timeout=15)
        resp.raise_for_status()
        payload = resp.json() or {}
        result = payload.get("result") or {}
        rows = result.get("list") or []
        if isinstance(rows, list):
            for row in rows:
                if not isinstance(row, dict):
                    continue
                symbol = str(row.get("symbol") or "").strip().upper()
                if symbol:
                    symbols.append(symbol)
        cursor = result.get("nextPageCursor")
        if not cursor:
            break
    return sorted(set(symbols))


def _get_bybit_symbols_cached(category: str) -> List[str]:
    category_key = str(category or "").strip().lower()
    if category_key not in {"linear", "spot", "inverse"}:
        raise ValueError(f"Unsupported Bybit category '{category}'. Expected one of: linear, spot, inverse.")
    now = time.time()
    entry = _BYBIT_SYMBOL_CACHE.get(category_key) or {"ts": 0.0, "symbols": []}
    cached = entry.get("symbols")
    ts = float(entry.get("ts") or 0.0)
    if isinstance(cached, list) and cached and (now - ts) <= _BYBIT_SYMBOL_CACHE_TTL_SECONDS:
        return list(cached)
    symbols = _fetch_bybit_symbols(category_key)
    _BYBIT_SYMBOL_CACHE[category_key] = {"ts": now, "symbols": symbols}
    return symbols


def _resolve_bybit_symbol(raw: str, *, category: str) -> str:
    choices = _get_bybit_symbols_cached(category)
    preferred_quotes = ("USDT", "USDC", "USD") if category != "spot" else ("USDT", "USDC", "USD", "BTC", "ETH")
    resolved = resolve_bybit_symbol_from_choices(
        raw,
        choices,
        preferred_quotes=preferred_quotes,
        exact_first=True,
    )
    symbol = str((resolved or {}).get("resolved_symbol") or "").strip().upper()
    if not symbol:
        raise ValueError(f"Unable to resolve Bybit symbol '{raw.strip()}' in category '{category}'.")
    return symbol


@APP.get("/api/preview-symbol")
def preview_symbol() -> tuple[object, int] | object:
    market = (request.args.get("market") or "crypto").strip().lower()
    category = (request.args.get("category") or "linear").strip().lower()
    raw_symbols = request.args.get("symbols") or ""
    tokens = [token.strip() for token in str(raw_symbols).split(",") if token.strip()]
    if not tokens:
        return jsonify({"status": "empty"})
    if len(tokens) > 1:
        return jsonify({"status": "multi", "message": "Multiple symbols entered; preview unavailable."})

    raw = tokens[0]
    try:
        if market == "fx":
            canonical = normalize_oanda_symbol_query(raw)
            return jsonify({"status": "resolved", "raw": raw, "canonical": canonical, "prefer": "oanda"})
        canonical = _resolve_bybit_symbol(raw, category=category)
        return jsonify(
            {
                "status": "resolved",
                "raw": raw,
                "canonical": canonical,
                "category": category,
                "prefer": "bybit",
            }
        )
    except ValueError as exc:
        return jsonify({"status": "unresolved", "error": str(exc)}), 422
    except requests.HTTPError as exc:
        detail = f"Symbol preview lookup failed: {exc}"
        return jsonify({"status": "error", "error": detail}), 404


def _normalize_symbols(raw_symbols: str, *, market: str, category: str = "linear") -> List[str]:
    seen = set()
    symbols: List[str] = []
    for token in str(raw_symbols or "").split(","):
        symbol = token.strip().upper().replace("/", "_")
        if not symbol or symbol in seen:
            continue
        if market == "crypto":
            symbol = _resolve_bybit_symbol(symbol, category=category)
            if symbol in seen:
                continue
        seen.add(symbol)
        symbols.append(symbol)
    return symbols


def _session_token(session_id: str) -> str:
    cleaned = "".join(ch for ch in str(session_id).upper() if ch.isalnum())
    return (cleaned or "GEN")[:14]


def _session_order_link_id(*, session_id: str, symbol: str, strategy: str, interval: str) -> str:
    strategy_token = (strategy or "ema").strip().lower()
    raw = f"BB{_session_token(session_id)}_{symbol}_{strategy_token}_{interval}"
    return raw[:36]


def _load_bounce_traders() -> List[Dict[str, object]]:
    return load_sessions(BOUNCE_TRADERS_PATH)


def _save_bounce_traders(items: List[Dict[str, object]]) -> None:
    save_sessions(BOUNCE_TRADERS_PATH, items)


def _finish_session(session_id):
    with control_lock(BOUNCE_TRADERS_PATH):
        rows = _load_bounce_traders()
        for row in rows:
            if row.get("id") != session_id or row.get("stop_status"):
                continue
            state = session_view(row, SESSION_LOG_DIR)
            if state["status"] not in TERMINAL:
                attempted = state.get("submission_attempted")
                state.update(status="uncertain" if attempted else "failed", running=False, monitoring=False,
                             detail="Worker exited. Check the session log and broker orders.")
            row.update(state, updated_at=_utc_now_iso())
            _save_bounce_traders(rows)
            return


def _load_config() -> Dict[str, str]:
    if not CONFIG_PATH.exists():
        return dict(DEFAULT_CONFIG)
    try:
        payload = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return dict(DEFAULT_CONFIG)
    config = dict(DEFAULT_CONFIG)
    if isinstance(payload, dict):
        config.update({k: str(v) for k, v in payload.items()})
    config.pop("min_gap_ticks", None)
    market = (config.get("market") or "crypto").strip().lower()
    config["market"] = "fx" if market == "fx" else "crypto"
    side = (config.get("side") or "Buy").strip().title()
    config["side"] = side if side in {"Buy", "Sell"} else "Buy"
    return config


def _save_config(config: Dict[str, str]) -> None:
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(config, indent=2, sort_keys=True), encoding="utf-8")


def _worker_environment() -> Dict[str, str]:
    env = os.environ.copy()
    env.pop("BOUNCE_MIN_GAP_TICKS", None)
    existing_entries = [entry for entry in env.get("PYTHONPATH", "").split(os.pathsep) if entry]
    root_text = str(ROOT_DIR)
    normalized_root = os.path.normcase(os.path.abspath(root_text))
    if not any(
        os.path.normcase(os.path.abspath(entry)) == normalized_root
        for entry in existing_entries
    ):
        existing_entries.insert(0, root_text)
    env["PYTHONPATH"] = os.pathsep.join(existing_entries)
    env["BOUNCE_CONTROL_PATH"] = str(BOUNCE_TRADERS_PATH.resolve())
    return env


def _build_bybit_env(config: Dict[str, str], *, symbol: str, session_id: str) -> Dict[str, str]:
    env = _worker_environment()
    env["BYBIT_ENV"] = "demo" if config["account_mode"] == "demo" else "live"
    env["BYBIT_CATEGORY"] = config["category"]
    env["BYBIT_TRIGGER_BY"] = config["trigger_by"]
    env["BYBIT_KLINE_INTERVAL"] = config["interval"]
    env["BOUNCE_POLL_SECONDS"] = config["poll_seconds"]
    env["BOUNCE_SYMBOLS"] = symbol
    env["BOUNCE_SESSION_ID"] = session_id
    env["BOUNCE_TEST_TRADE"] = config.get("test_trade", "no")
    env["BOUNCE_STRATEGIES"] = "ema" if (config.get("strategy") or "EMA").upper() == "EMA" else "vwap"
    env["BOUNCE_SIDE"] = (config.get("side") or "Buy").strip().title()
    env["EMA_LEN"] = config["ema_len"]
    env["BOUNCE_ENTRY_OFFSET_TICKS"] = config.get("entry_offset_ticks", "0") if env["BOUNCE_STRATEGIES"] == "ema" else "0"
    env["BOUNCE_VWAP_ANCHOR"] = config.get("vwap_anchor", "session")
    env["BOUNCE_RISK_MODE"] = config.get("risk_mode", "fixed_qty")
    env["BOUNCE_RISK_PCT"] = config.get("risk_pct", "0")
    env["BOUNCE_ACCOUNT_BALANCE"] = "auto"
    env["BOUNCE_ACCOUNT_TYPE"] = "UNIFIED"
    env["BOUNCE_ACCOUNT_ASSET"] = "USDT"
    env["BOUNCE_DEFAULT_QTY"] = config["default_qty"]
    env["BOUNCE_QTY_MAP"] = config["qty_map"]
    env["BOUNCE_RR_RATIO"] = config.get("rr_ratio", "0")
    env["BOUNCE_SL_TICKS"] = config.get("sl_ticks", "0")
    env["BOUNCE_MIN_AMEND_TICKS"] = config["min_amend_ticks"]
    return env


def _build_oanda_env(config: Dict[str, str], *, instrument: str, session_id: str) -> Dict[str, str]:
    env = _worker_environment()
    env["OANDA_MODE"] = "demo" if config["account_mode"] == "demo" else "live"
    env["BOUNCE_POLL_SECONDS"] = config["poll_seconds"]
    env["BOUNCE_SYMBOLS"] = instrument
    env["BOUNCE_SESSION_ID"] = session_id
    env["BOUNCE_TEST_TRADE"] = config.get("test_trade", "no")
    env["BOUNCE_STRATEGIES"] = "ema" if (config.get("strategy") or "EMA").upper() == "EMA" else "vwap"
    env["BOUNCE_SIDE"] = (config.get("side") or "Buy").strip().title()
    env["EMA_LEN"] = config["ema_len"]
    env["BOUNCE_ENTRY_OFFSET_TICKS"] = config.get("entry_offset_ticks", "0") if env["BOUNCE_STRATEGIES"] == "ema" else "0"
    env["BOUNCE_VWAP_ANCHOR"] = config.get("vwap_anchor", "session")
    env["BOUNCE_RISK_MODE"] = config.get("risk_mode", "fixed_qty")
    env["BOUNCE_RISK_PCT"] = config.get("risk_pct", "0")
    env["BOUNCE_RISK_AUD"] = config.get("risk_aud", "10")
    env["BOUNCE_DEFAULT_QTY"] = config["default_qty"]
    env["BOUNCE_QTY_MAP"] = config["qty_map"]
    env["BOUNCE_RR_RATIO"] = config.get("rr_ratio", "0")
    env["BOUNCE_SL_TICKS"] = config.get("sl_ticks", "0")
    env["BOUNCE_MIN_AMEND_TICKS"] = config["min_amend_ticks"]
    env["BOUNCE_OANDA_INSTRUMENT"] = instrument
    return env


def _refresh_sessions() -> None:
    with _process_lock:
        for session_id, proc in list(_session_processes.items()):
            if proc.poll() is None:
                continue
            _finish_session(session_id)
            _session_processes.pop(session_id)
            _session_logs.pop(session_id).close()


def _session_views():
    _refresh_sessions()
    views = [session_view(row, SESSION_LOG_DIR) for row in reversed(_load_bounce_traders()) if not row.get("history_dismissed_at")]
    for view in views:
        view["can_dismiss"] = _can_dismiss(view)
    return views


def _can_dismiss(view):
    if view.get("can_stop") or view.get("running"):
        return False
    if view.get("worker_fenced") and view.get("stop_status") in {"stopped", "cancelled", "filled"}:
        return True
    return bool(view.get("lifecycle_version") and view.get("order_id") and
                view.get("submission_attempted") and view.get("status") in {"cancelled", "filled"})


def _dismiss_history(session_id):
    with control_lock(BOUNCE_TRADERS_PATH):
        rows = _load_bounce_traders()
        row = next((r for r in rows if r.get("id") == session_id), None)
        if row is None or not _can_dismiss(session_view(row, SESSION_LOG_DIR)):
            return False
        if not row.get("history_dismissed_at"):
            row["history_dismissed_at"] = _utc_now_iso()
            _save_bounce_traders(rows)
        return True


def _start_bybit_session(config: Dict[str, str], symbol: str) -> str:
    session_id = f"bb-{uuid4().hex[:12]}"
    env = _build_bybit_env(config, symbol=symbol, session_id=session_id)
    cmd = [sys.executable, "-u", str(BYBIT_WORKER_PATH)]
    return _spawn_session(config, symbol, session_id, env, cmd, broker="bybit")


def _start_oanda_session(config: Dict[str, str], instrument: str) -> str:
    session_id = f"oa-{uuid4().hex[:12]}"
    env = _build_oanda_env(config, instrument=instrument, session_id=session_id)
    cmd = [sys.executable, "-u", str(OANDA_WORKER_PATH)]
    return _spawn_session(config, instrument, session_id, env, cmd, broker="oanda")


def _spawn_session(
    config: Dict[str, str],
    symbol: str,
    session_id: str,
    env: Dict[str, str],
    cmd: List[str],
    *,
    broker: str,
) -> str:
    SESSION_LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_path = SESSION_LOG_DIR / f"{session_id}.log"

    strategy_ui = (config.get("strategy") or "EMA").strip().upper()
    strategy_token = "ema" if strategy_ui == "EMA" else "vwap"
    side = (config.get("side") or "Buy").strip().title()
    account = "demo" if config.get("account_mode") == "demo" else "live"
    session_row: Dict[str, object] = {
        "id": session_id,
        "broker": broker,
        "market": "fx" if broker == "oanda" else "crypto",
        "instrument": symbol,
        "side": side,
        "account": account,
        "category": "forex" if broker == "oanda" else config.get("category", "linear"),
        "strategy": strategy_token,
        "interval": config.get("interval", "1"),
        "order_link_id": (_session_order_link_id(session_id=session_id, symbol=symbol,
                                                strategy=strategy_token, interval=config.get("interval", "1"))
                          if broker == "bybit" else f"{session_id}-{symbol}"[:64]),
        "is_test_trade": config.get("test_trade") == "yes",
        "entry_offset_ticks": config.get("entry_offset_ticks", "0") if strategy_token == "ema" else "0",
        "poll_seconds": config["poll_seconds"],
        "lifecycle_version": 3,
        "launch_settings": launch_settings(config, symbol),
        "status": "starting",
        "running": False,
        "log_path": str(log_path),
        "started_at": _utc_now_iso(),
    }
    _refresh_sessions()
    with _process_lock, control_lock(BOUNCE_TRADERS_PATH):
        rows = _load_bounce_traders()
        scope = ("broker", "account", "category", "instrument")
        for row in rows:
            if not all(row.get(key) == session_row[key] for key in scope):
                continue
            state = session_view(row, SESSION_LOG_DIR)
            if (state.get("can_stop") or state["status"] in {"triggered", "uncertain", "stop_pending"}
                    or (state["status"] == "stopped" and state.get("submission_attempted"))
                    or row.get("id") in _session_processes):
                raise RuntimeError(f"{symbol} already has a monitoring or unresolved {account} session. Check its broker order.")
        rows.append(session_row)
        _save_bounce_traders(rows)
        try:
            log_file = log_path.open("x", encoding="utf-8")
            try:
                proc = subprocess.Popen(cmd, cwd=str(BASE_DIR), env=env, stdout=log_file,
                                        stderr=subprocess.STDOUT, text=True)
            except (OSError, ValueError):
                log_file.close()
                raise
        except (OSError, ValueError) as exc:
            rows[-1].update(status="failed", running=False, detail=f"Worker launch failed ({type(exc).__name__}).")
            _save_bounce_traders(rows)
            raise RuntimeError(f"Could not start the worker for {symbol}. See its session status.") from exc
        _session_processes[session_id] = proc
        _session_logs[session_id] = log_file
    return session_id


def _start_session(config: Dict[str, str], symbol: str) -> str:
    market = (config.get("market") or "crypto").strip().lower()
    if market == "fx":
        return _start_oanda_session(config, symbol)
    return _start_bybit_session(config, symbol)


def _update_session(session_id, **updates):
    with control_lock(BOUNCE_TRADERS_PATH):
        rows = _load_bounce_traders()
        row = next((r for r in rows if r["id"] == session_id), None)
        if row is None:
            raise ValueError("Bounce session is missing")
        row.update(updates, updated_at=_utc_now_iso())
        _save_bounce_traders(rows)
        return row


def _stop_legacy_worker(row):
    sid = row["id"]
    with _process_lock:
        proc = _session_processes.get(sid)
        if proc is not None:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=5)
            return
    worker_path = BYBIT_WORKER_PATH if row["broker"] == "bybit" else OANDA_WORKER_PATH
    log = SESSION_LOG_DIR.resolve() / f"{sid}.log"
    verified = legacy_worker(log, row["started_at"], Path(sys.executable), worker_path, stop=True)
    if verified is None and session_view(row, SESSION_LOG_DIR, observe_worker=True)["running"]:
        raise OSError("The legacy heartbeat is active but unequivocal process ownership is unavailable")


def _stop_session(session_id: str):
    if not SESSION_PATTERN.fullmatch(session_id):
        return None
    with control_lock(BOUNCE_TRADERS_PATH):
        rows = _load_bounce_traders()
        saved = next((row for row in rows if row.get("id") == session_id), None)
        if saved is None:
            return None
        view = session_view(saved, SESSION_LOG_DIR)
        if not view.get("can_stop"):
            return view
        if not saved.get("stop_status"):
            saved.update(stop_status="stop_pending", stop_detail="Stopping worker and checking broker state.",
                         stop_requested_at=_utc_now_iso())
            _save_bounce_traders(rows)

    try:
        with control_lock(BOUNCE_TRADERS_PATH, session_id):
            saved = next(row for row in _load_bounce_traders() if row["id"] == session_id)
            if saved["stop_status"] != "stop_pending":
                return session_view(saved, SESSION_LOG_DIR)
            if not saved.get("worker_fenced"):
                if saved.get("lifecycle_version", 0) < 2:
                    _stop_legacy_worker(saved)
                # New workers check the persisted stop under this same lock before any order mutation.
                worker = session_view(saved, SESSION_LOG_DIR, observe_worker=True)
                keys = ("submission_attempted", "order_id", "account_id", "execution_identity", "trade_id")
                evidence = {key: worker[key] for key in keys if worker.get(key)}
                saved = _update_session(session_id, worker_fenced=True, **evidence)

            def record_attempt(order_id):
                _update_session(session_id, cancel_attempted=True, cancel_order_id=order_id, order_id=order_id)

            historical = legacy_terminal(saved, SESSION_LOG_DIR)
            outcome = reconcile_stop(saved, record_attempt, historical=historical)
            if outcome["stop_status"] == "filled" and not historical:
                outcome["transition_until"] = time.time() + 60
            saved = _update_session(session_id, **outcome)
    except TimeoutError:
        saved = dict(saved, stop_detail="Stop is pending an in-flight worker operation. Check again.")
    except (OSError, subprocess.TimeoutExpired):
        saved = _update_session(session_id,
            stop_detail="Legacy worker exit is unverified. Check the session log and broker exposure.")
    return session_view(saved, SESSION_LOG_DIR)


def _stop_all_sessions():
    with control_lock(BOUNCE_TRADERS_PATH):
        rows = _load_bounce_traders()
        ids = [row["id"] for row in rows if session_view(row, SESSION_LOG_DIR).get("can_stop")]
        if ids:
            for row in rows:
                if row["id"] in ids and not row.get("stop_status"):
                    row.update(stop_status="stop_pending", stop_detail="Stopping worker and checking broker state.",
                               stop_requested_at=_utc_now_iso())
            _save_bounce_traders(rows)
    results = []
    for session_id in ids:
        try:
            result = _stop_session(session_id)
        except (OSError, ValueError):
            result = {"status": "stop_pending"}
        if result is not None:
            results.append(result)
    return results


@APP.route("/", methods=["GET", "POST"])
@APP.post("/sessions/stop-all")
def index() -> str:
    config = _load_config()
    error = ""
    message = ""
    action = request.form.get("action") if request.method == "POST" else None
    if action == "dismiss":
        try:
            if _dismiss_history(request.form.get("session_id", "")):
                message = "Dismissed from history. The session record is preserved."
            else:
                error = "Only a resolved terminal session can be dismissed."
        except (OSError, ValueError, TimeoutError):
            error = "History dismissal could not be saved."
    elif action in {"stop", "stop-one"}:
        if action == "stop":
            results = _stop_all_sessions()
            stopped = sum(r["status"] in {"stopped", "cancelled"} for r in results)
            pending = sum(r["status"] == "stop_pending" for r in results)
            filled = sum(r["status"] in {"filled", "triggered"} for r in results)
            message = f"Stopped or cancelled {stopped}. Pending verification {pending}. Filled or triggered {filled}."
            if pending:
                error, message = message, ""
        else:
            try:
                result = _stop_session(request.form.get("session_id", ""))
                message = (result.get("detail") or "Session is already finished.") if result else "Bounce session not found."
                if not result or result["status"] == "stop_pending":
                    error, message = message, ""
            except (OSError, ValueError):
                error = "Session stop could not be saved. Check the Bounce status and retry."
    elif request.method == "POST":
        config = {
            "market": request.form.get("market", DEFAULT_CONFIG["market"]).strip().lower(),
            "account_mode": request.form.get("account_mode", "demo"),
            "test_trade": request.form.get("test_trade", "no"),
            "symbols": request.form.get("symbols", DEFAULT_CONFIG["symbols"]).strip(),
            "strategy": request.form.get("strategy", DEFAULT_CONFIG["strategy"]).strip(),
            "side": request.form.get("side", DEFAULT_CONFIG["side"]).strip(),
            "category": request.form.get("category", DEFAULT_CONFIG["category"]).strip(),
            "trigger_by": request.form.get("trigger_by", DEFAULT_CONFIG["trigger_by"]).strip(),
            "interval": request.form.get("interval", DEFAULT_CONFIG["interval"]).strip(),
            "poll_seconds": request.form.get("poll_seconds", DEFAULT_CONFIG["poll_seconds"]).strip(),
            "entry_offset_ticks": request.form.get("entry_offset_ticks", "0").strip(),
            "ema_len": request.form.get("ema_len", DEFAULT_CONFIG["ema_len"]).strip(),
            "vwap_anchor": request.form.get("vwap_anchor", DEFAULT_CONFIG["vwap_anchor"]).strip(),
            "risk_mode": request.form.get("risk_mode", DEFAULT_CONFIG["risk_mode"]).strip(),
            "risk_pct": request.form.get("risk_pct", DEFAULT_CONFIG["risk_pct"]).strip(),
            "risk_aud": request.form.get("risk_aud", DEFAULT_CONFIG["risk_aud"]).strip(),
            "rr_ratio": request.form.get("rr_ratio", DEFAULT_CONFIG["rr_ratio"]).strip(),
            "default_qty": request.form.get("default_qty", DEFAULT_CONFIG["default_qty"]).strip(),
            "qty_map": request.form.get("qty_map", DEFAULT_CONFIG["qty_map"]).strip(),
            "sl_ticks": request.form.get("sl_ticks", DEFAULT_CONFIG["sl_ticks"]).strip(),
            "min_amend_ticks": request.form.get("min_amend_ticks", DEFAULT_CONFIG["min_amend_ticks"]).strip(),
        }
        config["market"] = "fx" if config["market"] == "fx" else "crypto"
        if config.get("risk_mode") not in {"fixed_qty", "percent", "fixed_aud"}:
            config["risk_mode"] = "fixed_qty"
        side = (config.get("side") or "Buy").strip().title()
        config["side"] = side if side in {"Buy", "Sell"} else "Buy"
        _save_config(config)

        if action == "arm":
            try:
                seconds = float(config["poll_seconds"])
                if not math.isfinite(seconds) or seconds < 1:
                    raise ValueError
            except ValueError:
                error = "Poll Seconds must be a finite number of at least 1."
            if config["test_trade"] not in {"yes", "no"}:
                error = "Select Yes or No for Test."
            if not error and config["strategy"].upper() == "EMA" and (not config["entry_offset_ticks"].isascii()
                    or not config["entry_offset_ticks"].isdigit() or len(config["entry_offset_ticks"]) > 9):
                error = "Entry Offset must be a nonnegative whole number of native ticks."
            if not error and config["risk_mode"] == "fixed_aud":
                if config["market"] != "fx":
                    error = "Fixed Risk (AUD) is available for FX Bounce Trader sessions only."
                else:
                    try:
                        if Decimal(config["risk_aud"]) <= 0:
                            error = "Fixed Risk (AUD) must be greater than zero."
                        elif Decimal(config["sl_ticks"]) <= 0:
                            error = "Stop Loss (ticks) must be greater than zero for Fixed Risk (AUD)."
                    except (InvalidOperation, ValueError):
                        error = "Fixed Risk (AUD) and Stop Loss (ticks) must be numeric."
            try:
                symbols = [] if error else _normalize_symbols(config.get("symbols", ""), market=config["market"], category=config.get("category", "linear"))
            except ValueError as exc:
                error = str(exc)
                symbols = []
            if not error and not symbols:
                error = "Please provide at least one valid symbol/instrument."
            if not error:
                submitted = []
                for symbol in symbols:
                    try:
                        submitted.append(_start_session(config, symbol))
                    except RuntimeError as exc:
                        error = str(exc)
                        break
                if submitted:
                    message = f"ARM requested for {len(submitted)} session(s). Check the worker status below."
        else:
            message = "Configuration saved."

    sessions = _session_views()
    return render_template_string(
        FORM_HTML,
        config=config,
        sessions=sessions,
        error=error,
        message=message,
        app_root=APP_BASE_PATH,
    )


@APP.post("/sessions/<session_id>/stop")
def stop_session(session_id: str):
    try:
        result = _stop_session(session_id)
    except (OSError, ValueError, TimeoutError):
        return jsonify(ok=False, message="Session stop could not be saved. Check the Bounce status and retry."), 503
    if result is None:
        return jsonify(ok=False, message="Bounce session not found."), 404
    state = result["status"]
    return jsonify(ok=True, status=state, pending=state == "stop_pending",
                   message=result.get("detail") or "Session is already finished.")


@APP.route("/status")
def status() -> Dict[str, object]:
    config = _load_config()
    activity = _session_views()
    for row in activity:
        row.pop("execution_identity", None)
    sessions = [row for row in activity if row["running"]]
    current = [row for row in activity if row.get("can_stop")]
    return {
        "running": any(row["monitoring"] for row in sessions),
        "running_count": sum(bool(row["monitoring"]) for row in sessions),
        "activity": current + [row for row in activity if not row.get("can_stop")][:12],
        "sessions": sessions,
        "market": config.get("market", "crypto"),
        "account_mode": config.get("account_mode", "demo"),
        "symbols": config.get("symbols", ""),
        "strategy": config.get("strategy", ""),
        "side": config.get("side", "Buy"),
    }


@atexit.register
def _cleanup_process() -> None:
    # Managed workers can outlive the UI process and keep their inherited logs.
    for stream in _session_logs.values():
        stream.close()


FORM_HTML = """
<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1" />
    <title>Bounce Trader</title>
    <style>
      :root { color-scheme: light dark; }
      body { font-family: 'Inter', system-ui, -apple-system, sans-serif; margin: 0; padding: 2rem; background: #0b1220; color: #e2e8f0; }
      h1 { margin-top: 0; }
      .panel { background: #111827; border: 1px solid #1f2937; border-radius: 14px; padding: 1.5rem; max-width: 1100px; margin: 0 auto; }
      .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 1rem; margin-top: 1rem; }
      label { display: flex; flex-direction: column; gap: 0.35rem; font-weight: 600; }
      input, select, textarea { padding: 0.55rem 0.65rem; border-radius: 10px; border: 1px solid #334155; background: #0f172a; color: #e2e8f0; }
      textarea { min-height: 80px; }
      .actions { display: flex; flex-wrap: wrap; gap: 0.75rem; margin-top: 1.25rem; }
      button { padding: 0.7rem 1.2rem; border-radius: 12px; border: none; cursor: pointer; font-weight: 700; }
      .primary { background: #22c55e; color: #052e16; }
      .secondary { background: #334155; color: #e2e8f0; }
      .danger { background: #ef4444; color: #fff; }
      .notice { margin-top: 1rem; padding: 0.75rem 0.9rem; border-radius: 10px; font-weight: 600; }
      .notice.error { background: rgba(239, 68, 68, 0.2); border: 1px solid rgba(239, 68, 68, 0.4); color: #fecaca; }
      .notice.ok { background: rgba(34, 197, 94, 0.18); border: 1px solid rgba(34, 197, 94, 0.4); color: #bbf7d0; }
      table { width:100%; border-collapse: collapse; margin-top: 0.8rem; }
      th, td { text-align:left; border-bottom:1px solid #1f2937; padding:0.5rem 0.4rem; font-size:0.9rem; }
      .warning { color:#facc15; font-size:0.9rem; margin-top: 0.85rem; }
      .fx-only, .crypto-only { display: none; }
      .muted{color:#94a3b8;font-size:0.9rem}
    </style>
  </head>
  <body>
    <div class="panel">
      <h1>Bounce Trader</h1>
      <div class="muted" id="preview-canonical-symbol"></div>
      {% if error %}<div class="notice error">{{ error }}</div>{% endif %}
      {% if message %}<div class="notice ok">{{ message }}</div>{% endif %}

      <form method="post">
        <div class="grid">
          <label>
            Market
            <select name="market" id="market">
              <option value="crypto" {% if config.market == "crypto" %}selected{% endif %}>Crypto</option>
              <option value="fx" {% if config.market == "fx" %}selected{% endif %}>FX</option>
            </select>
          </label>
          <label>
            Account Mode
            <select name="account_mode">
              <option value="demo" {% if config.account_mode == "demo" %}selected{% endif %}>Demo</option>
              <option value="live" {% if config.account_mode == "live" %}selected{% endif %}>Live</option>
            </select>
          </label>
          <label>
            Test
            <select name="test_trade" id="bounce-test-trade">
              <option value="no" {% if config.test_trade != "yes" %}selected{% endif %}>No</option>
              <option value="yes" {% if config.test_trade == "yes" %}selected{% endif %}>Yes</option>
            </select>
          </label>
          <label>
            Symbols / Instruments (comma separated)
            <input name="symbols" value="{{ config.symbols }}" />
          </label>
          <label>
            Side
            <select name="side">
              <option value="Buy" {% if config.side == "Buy" %}selected{% endif %}>Buy</option>
              <option value="Sell" {% if config.side == "Sell" %}selected{% endif %}>Sell</option>
            </select>
          </label>
          <label>
            Strategy
            <select name="strategy" id="strategy">
              <option value="EMA" {% if config.strategy == "EMA" %}selected{% endif %}>EMA</option>
              <option value="VWAP" {% if config.strategy == "VWAP" %}selected{% endif %}>VWAP</option>
            </select>
          </label>
          <label class="crypto-only">
            Category
            <select name="category">
              <option value="linear" {% if config.category == "linear" %}selected{% endif %}>Linear</option>
              <option value="inverse" {% if config.category == "inverse" %}selected{% endif %}>Inverse</option>
              <option value="spot" {% if config.category == "spot" %}selected{% endif %}>Spot</option>
            </select>
          </label>
          <label class="crypto-only">
            Trigger By
            <select name="trigger_by">
              <option value="LastPrice" {% if config.trigger_by == "LastPrice" %}selected{% endif %}>LastPrice</option>
              <option value="MarkPrice" {% if config.trigger_by == "MarkPrice" %}selected{% endif %}>MarkPrice</option>
              <option value="IndexPrice" {% if config.trigger_by == "IndexPrice" %}selected{% endif %}>IndexPrice</option>
            </select>
          </label>
          <label>
            Interval
            <select name="interval">
              {% for i in ["1","3","5","15","30","60","240","D"] %}
                <option value="{{ i }}" {% if config.interval == i %}selected{% endif %}>{{ i }}</option>
              {% endfor %}
            </select>
          </label>
          <label>
            Poll Seconds
            <input name="poll_seconds" type="number" min="1" step="any" value="{{ config.poll_seconds }}" />
          </label>
          <label id="ema_len_wrap">
            EMA Length
            <input name="ema_len" id="ema_len" value="{{ config.ema_len }}" />
          </label>
          <label id="entry_offset_wrap">
            Entry Offset (native ticks)
            <input name="entry_offset_ticks" type="number" min="0" max="999999999" step="1" value="{{ config.entry_offset_ticks }}" />
            <small>Distance from the EMA on the approaching side. Zero uses the EMA.</small>
          </label>
          <label id="vwap_anchor_wrap">
            VWAP Anchor
            <select name="vwap_anchor" id="vwap_anchor">
              <option value="session" {% if config.vwap_anchor == "session" %}selected{% endif %}>Session (UTC day)</option>
              <option value="week" {% if config.vwap_anchor == "week" %}selected{% endif %}>Week (UTC Mon)</option>
            </select>
          </label>
          <label>
            Risk Mode
            <select name="risk_mode" id="risk_mode">
              <option value="fixed_qty" {% if config.risk_mode == "fixed_qty" %}selected{% endif %}>Fixed Qty</option>
              <option value="percent" {% if config.risk_mode == "percent" %}selected{% endif %}>Risk %</option>
              <option value="fixed_aud" id="fixed_aud_option" {% if config.risk_mode == "fixed_aud" %}selected{% endif %}>Fixed Risk (AUD)</option>
            </select>
          </label>
          <label id="risk_pct_label">
            Risk %
            <input name="risk_pct" id="risk_pct" value="{{ config.risk_pct }}" />
          </label>
          <label id="risk_aud_label">
            Fixed Risk (AUD)
            <input name="risk_aud" id="risk_aud" value="{{ config.risk_aud }}" />
          </label>
          <label id="default_qty_wrap">
            Default Qty / Units
            <input name="default_qty" id="default_qty" value="{{ config.default_qty }}" />
          </label>
          <label>
            Risk Reward (RR)
            <input name="rr_ratio" value="{{ config.rr_ratio }}" />
          </label>
          <label>
            Stop Loss (ticks)
            <input name="sl_ticks" value="{{ config.sl_ticks }}" />
          </label>
        </div>

        <details style="margin-top: 1rem;">
          <summary style="cursor:pointer; font-weight: 700;">Advanced</summary>
          <div class="grid" style="margin-top: 1rem;">
            <label>
              Qty Map (JSON)
              <textarea name="qty_map">{{ config.qty_map }}</textarea>
            </label>
            <label>
              Min Amend Ticks
              <input name="min_amend_ticks" value="{{ config.min_amend_ticks }}" />
              <small>Minimum trigger movement before amending the order.</small>
            </label>
          </div>
        </details>

        <div class="actions">
          <button class="primary" type="submit" name="action" value="arm">ARM / START</button>
          <button class="danger" type="submit" name="action" value="stop" formaction="{{ app_root }}/sessions/stop-all" onclick="return confirm('Stop all Bounce sessions and cancel their pending entries if present?')">Stop All</button>
        </div>
      </form>

      <h2>Sessions and history</h2>
      <table id="bounce-session-status" aria-label="Bounce Trader session status">
        <thead><tr><th>Instrument</th><th>Account</th><th>Status</th><th>Details</th><th>Action</th></tr></thead>
        <tbody>{% for row in sessions %}<tr><td>{{ row.instrument }}</td><td>{{ row.account }}</td>
        <td>{{ row.status }}</td><td>{{ row.detail or '' }}</td><td>
        {% if row.can_stop %}
          <form method="post" onsubmit="return confirm('Stop this Bounce session and cancel its pending entry if present?')">
            <input type="hidden" name="session_id" value="{{ row.id }}" />
            <button type="submit" name="action" value="stop-one" class="danger">{{ 'Check stop' if row.status == 'stop_pending' else 'Stop' }}</button>
          </form>
        {% elif row.can_dismiss %}
          <form method="post">
            <input type="hidden" name="session_id" value="{{ row.id }}" />
            <button type="submit" name="action" value="dismiss">Dismiss from history</button>
          </form>
        {% endif %}
        </td></tr>{% endfor %}</tbody>
      </table>

      <script>
        const APP_ROOT = ({{ app_root|tojson }} || '').replace(/\\/$/, '');
        const previewCanonicalEl = document.getElementById('preview-canonical-symbol');
        const symbolsInput = document.querySelector('input[name="symbols"]');
        const marketSelect = document.getElementById('market');
        const categorySelect = document.querySelector('select[name="category"]');
        let previewTimer = null;
        let previewController = null;
        function clearPreview() {
          previewCanonicalEl.textContent = '';
        }
        async function fetchJson(url, controller) {
          const response = await fetch(url, { signal: controller.signal });
          const payload = await response.json().catch(() => ({}));
          if (!response.ok) {
            throw new Error(payload.error || payload.detail || `Request failed (${response.status})`);
          }
          return payload;
        }
        function appApiPath(path) {
          const normalized = String(path || '').startsWith('/') ? path : `/${path}`;
          return `${APP_ROOT}${normalized}`;
        }
        async function refreshPreview() {
          const symbols = (symbolsInput?.value || '').trim();
          const market = (marketSelect?.value || 'crypto').trim();
          const category = (categorySelect?.value || 'linear').trim();
          if (!symbols) {
            clearPreview();
            return;
          }
          previewController?.abort();
          previewController = new AbortController();
          try {
            const query = new URLSearchParams({ market, category, symbols });
            const preview = await fetchJson(`${appApiPath('/api/preview-symbol')}?${query.toString()}`, previewController);
            if (preview.status === 'empty') {
              clearPreview();
              return;
            }
            if (preview.status === 'multi') {
              previewCanonicalEl.textContent = 'Multiple symbols entered; single-symbol preview disabled.';
              return;
            }
            if (preview.status !== 'resolved') {
              previewCanonicalEl.textContent = preview.error || 'Unresolved symbol/instrument.';
              return;
            }
            const canonical = String(preview.canonical || '').trim();
            previewCanonicalEl.textContent = canonical ? `Canonical: ${canonical}` : '';
            if (!canonical) {
              previewCanonicalEl.textContent = 'Unable to resolve symbol/instrument.';
              return;
            }
          } catch (err) {
            if (err?.name === 'AbortError') return;
            previewCanonicalEl.textContent = err?.message || 'Symbol preview lookup failed.';
          }
        }
        function schedulePreview() {
          clearTimeout(previewTimer);
          previewTimer = setTimeout(refreshPreview, 250);
        }

        function syncVisibility() {
          const strat = (document.getElementById('strategy') || {}).value || 'EMA';
          const market = (document.getElementById('market') || {}).value || 'crypto';
          let riskMode = (document.getElementById('risk_mode') || {}).value || 'fixed_qty';
          const fixedAudOption = document.getElementById('fixed_aud_option');
          if (fixedAudOption) fixedAudOption.hidden = market !== 'fx';
          if (market !== 'fx' && riskMode === 'fixed_aud') {
            document.getElementById('risk_mode').value = 'fixed_qty';
            riskMode = 'fixed_qty';
          }

          document.querySelectorAll('.crypto-only').forEach((el) => el.style.display = market === 'crypto' ? '' : 'none');
          document.querySelectorAll('.fx-only').forEach((el) => el.style.display = market === 'fx' ? '' : 'none');

          const emaLenWrap = document.getElementById('ema_len_wrap');
          const vwapAnchorWrap = document.getElementById('vwap_anchor_wrap');
          const offsetWrap = document.getElementById('entry_offset_wrap');
          if (offsetWrap) offsetWrap.style.display = strat === 'EMA' ? '' : 'none';
          if (emaLenWrap) emaLenWrap.style.display = (strat === 'EMA') ? '' : 'none';
          if (vwapAnchorWrap) vwapAnchorWrap.style.display = (strat === 'VWAP') ? '' : 'none';

          const showRisk = riskMode === 'percent';
          const showFixedAud = market === 'fx' && riskMode === 'fixed_aud';
          const riskPctLabel = document.getElementById('risk_pct_label');
          const riskAudLabel = document.getElementById('risk_aud_label');
          const defaultQtyWrap = document.getElementById('default_qty_wrap');
          if (riskPctLabel) riskPctLabel.style.display = showRisk ? '' : 'none';
          if (riskAudLabel) riskAudLabel.style.display = showFixedAud ? '' : 'none';
          if (defaultQtyWrap) defaultQtyWrap.style.display = riskMode === 'fixed_qty' ? '' : 'none';
        }
        document.getElementById('strategy')?.addEventListener('change', syncVisibility);
        document.getElementById('market')?.addEventListener('change', syncVisibility);
        document.getElementById('risk_mode')?.addEventListener('change', syncVisibility);
        symbolsInput?.addEventListener('input', schedulePreview);
        marketSelect?.addEventListener('change', schedulePreview);
        categorySelect?.addEventListener('change', schedulePreview);
        syncVisibility();
        schedulePreview();
        async function refreshSessions() {
          try {
            const response = await fetch(appApiPath('/status'), {cache: 'no-store'});
            if (!response.ok) return;
            const {activity} = await response.json();
            const body = document.querySelector('#bounce-session-status tbody');
            body.replaceChildren(...activity.map(session => {
              const row = document.createElement('tr');
              for (const key of ['instrument', 'account', 'status', 'detail']) {
                row.insertCell().textContent = session[key] || '';
              }
              const action = row.insertCell();
              if (session.can_stop || session.can_dismiss) {
                const form = document.createElement('form');
                form.method = 'post';
                form.addEventListener('submit', event => {
                  if (session.can_stop && !window.confirm('Stop this Bounce session and cancel its pending entry if present?')) event.preventDefault();
                });
                const id = document.createElement('input');
                id.type = 'hidden';
                id.name = 'session_id';
                id.value = session.id;
                const button = document.createElement('button');
                button.type = 'submit';
                button.name = 'action';
                button.value = session.can_stop ? 'stop-one' : 'dismiss';
                if (session.can_stop) button.className = 'danger';
                button.textContent = session.can_stop ? (session.status === 'stop_pending' ? 'Check stop' : 'Stop') : 'Dismiss from history';
                form.append(id, button);
                action.appendChild(form);
              }
              return row;
            }));
          } catch (err) {
            console.warn('Bounce session status unavailable', err);
          } finally {
            window.setTimeout(refreshSessions, 2500);
          }
        }
        window.setTimeout(refreshSessions, 2500);
      </script>
    </div>
  </body>
</html>
"""


def main() -> None:
    host = os.getenv("HOST", "127.0.0.1")
    port = int(os.getenv("PORT", "5000"))
    try:
        from waitress import serve

        serve(APP, host=host, port=port)
    except Exception:
        APP.run(host=host, port=port)


if __name__ == "__main__":
    main()
