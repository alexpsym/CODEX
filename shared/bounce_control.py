"""Durable Bounce stop fences and exact native-order reconciliation."""
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import time

import requests

from shared.bybit_order_expiry import BrokerError, BybitTransport, ScopeMismatch, WorkerLock, credential_scope

SESSION_PATTERN = re.compile(r"(?:bb|oa)-[0-9a-f]{12}")
_NATIVE_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")


class StopRequested(RuntimeError):
    """The worker no longer owns permission to mutate for this session."""


def load_sessions(path):
    try:
        rows = json.loads(Path(path).read_bytes())
    except FileNotFoundError:
        return []
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("Bounce registry is invalid")
    return rows


def save_sessions(path, rows):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     prefix=".bounce-", suffix=".tmp", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(rows, stream, indent=2, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            stream.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def control_lock(path, session_id=None):
    key = str(path) + ("." + session_id if session_id else ".registry")
    lock = WorkerLock(key)
    deadline = time.monotonic() + 12
    while not lock.acquire():
        if time.monotonic() >= deadline:
            raise TimeoutError("Bounce action in progress. Check the session again.")
        time.sleep(.05)
    try:
        yield
    finally:
        lock.close()


def _check_entry(path, session_id):
    if not SESSION_PATTERN.fullmatch(session_id):
        raise StopRequested("Managed Bounce session identity is invalid")
    rows = [row for row in load_sessions(path) if row.get("id") == session_id]
    if len(rows) != 1 or rows[0].get("stop_status"):
        raise StopRequested("Bounce session has been stopped")
    return rows[0]


def worker_checkpoint(session_id):
    path = os.getenv("BOUNCE_CONTROL_PATH")
    if path:
        return _check_entry(path, session_id)
    return {}


@contextmanager
def worker_mutation(session_id):
    """Serialize a broker mutation and its submission marker against stop."""
    path = os.getenv("BOUNCE_CONTROL_PATH")
    if not path:
        yield
        return
    if not SESSION_PATTERN.fullmatch(session_id):
        raise StopRequested("Managed Bounce session identity is invalid")
    with control_lock(path, session_id):
        _check_entry(path, session_id)
        yield


def record_submission(session_id, **scope):
    """Persist the intent before the managed worker can send an entry mutation."""
    path = os.getenv("BOUNCE_CONTROL_PATH")
    if not path:
        return
    with control_lock(path):
        rows = load_sessions(path)
        row = next((r for r in rows if r.get("id") == session_id), None)
        if row is None or row.get("stop_status"):
            raise StopRequested("Bounce session has been stopped")
        if any(row.get(key) and row[key] != value for key, value in scope.items()):
            raise StopRequested("Bounce order account scope changed")
        if not row.get("submission_attempted"):
            row.update(scope, submission_attempted=True)
            save_sessions(path, rows)



def record_entry_plan(session_id, order_id, *, filled=False, **plan):
    """Called under worker_mutation after the exact create/amend acknowledgement."""
    path = os.getenv("BOUNCE_CONTROL_PATH")
    if not path:
        return
    with control_lock(path):
        rows = load_sessions(path)
        row = next(r for r in rows if r.get("id") == session_id)
        if filled:
            if not order_id or row.get("order_id") != order_id:
                raise StopRequested("Fill protection differs from the recorded native order")
            row.setdefault("fill_protection", plan)
        else:
            plan["risk_settings"] = dict(row.get("worker_settings") or {})
            row.setdefault("first_entry_plan", plan)
            row.update(entry_plan=plan, order_id=order_id)
        save_sessions(path, rows)


def execution_identity(mode, base_url, key):
    return hashlib.sha256(json.dumps(["bounce", mode, base_url.rstrip("/"), key]).encode()).hexdigest() if key else ""


@dataclass(frozen=True)
class NativeOrder:
    state: str
    order_id: str = ""
    trade_id: str = ""


class VerificationError(ValueError):
    """Only locally authored, user-safe verification diagnostics."""


def legacy_terminal(row, log_dir):
    """Bind the old launcher's BT alias to the actual CREATE and terminal native ID."""
    if row.get("broker") != "bybit" or row.get("lifecycle_version") or not row.get("worker_fenced"):
        return None
    sid = row["id"]
    if not SESSION_PATTERN.fullmatch(sid) or not sid.startswith("bb-"):
        return None
    symbol, strategy, interval = (row.get(k, "") for k in ("instrument", "strategy", "interval"))
    suffix = f"{sid.replace('-', '').upper()[:6]}_{symbol}_{strategy}_{interval}"
    if row.get("order_link_id") != ("BT" + suffix)[:36]:
        return None
    path = Path(log_dir) / (sid + ".log")
    try:
        with path.open("rb") as stream:
            raw = stream.read(2_000_001)
    except OSError:
        return None
    if len(raw) > 2_000_000:
        return None
    lines = raw.decode("utf-8", errors="replace").splitlines()
    oid = row.get("order_id") or ""
    if not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", oid):
        return None
    link = ("BB" + suffix)[:36]
    base = {"demo": "https://api-demo.bybit.com", "live": "https://api.bybit.com"}.get(row.get("account"))
    header = f"MODE={row['account']} BASE={base} CATEGORY={row.get('category')} INTERVAL={interval} TRIGGER_BY="
    creates = [s for s in lines if s.startswith("[CREATE]")]
    terminals = [s for s in lines if s.startswith("[ONE_SHOT_TERMINAL]")]
    if (not base or not lines or not lines[0].startswith(header)
            or sum(s.startswith("MODE=") for s in lines) != 1
            or not any(s.endswith(f" SIDE={row['side']} SESSION_ID={sid}") for s in lines)
            or len(creates) != 1 or not creates[0].startswith(f"[CREATE] {symbol} {link} side={row['side']} ")
            or terminals != [lines[-1]] or row.get("cancel_order_id", oid) != oid):
        return None
    for state in ("cancelled", "triggered"):
        if terminals[0] == f"[ONE_SHOT_TERMINAL] broker=bybit instrument={symbol} session={sid} order={oid} state={state}":
            return dict(link=link, state=state, base=base)
    return None


class BounceBybitTransport(BybitTransport):
    categories = {"linear", "inverse", "spot"}

    def _operation(self, method, path, params):
        if (method == "GET" and params.get("category") in {"linear", "inverse"}
                and re.fullmatch(r"[A-Z0-9]+", params.get("symbol", ""))):
            if path == "/v5/position/list" and set(params) == {"category", "symbol"}:
                return "reconcile"
            if (path == "/v5/execution/list" and set(params) == {"category", "symbol", "orderId", "startTime", "endTime"}
                    and _NATIVE_ID.fullmatch(params["orderId"])):
                return "history"
        return super()._operation(method, path, params)


class BounceBybitOrders:
    def __init__(self, row):
        from bybit_credentials import resolve_bybit_credentials_for

        try:
            mode, key, secret, base, profile = resolve_bybit_credentials_for(row["account"])
        except (ValueError, RuntimeError):
            raise VerificationError("Bybit credentials conflict or are unavailable for this account mode.") from None
        if (row.get("legacy_terminal") and row["legacy_terminal"]["base"] != base.rstrip("/")) or mode != row["account"] or (row.get("execution_identity") and
                row["execution_identity"] != execution_identity(mode, base, key)):
            raise VerificationError("Configured Bybit account differs from the worker account")
        if row["category"] not in BounceBybitTransport.categories:
            raise VerificationError("Unsupported Bybit category")
        self.row = row
        self.transport = BounceBybitTransport(credential_scope(mode, base, key, secret, profile))

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.transport.close()

    def _parameters(self):
        return {"category": self.row["category"], "symbol": self.row["instrument"]}

    def read(self):
        row = self.row
        params = dict(self._parameters(), orderLinkId=row["order_link_id"])
        expected = str(row.get("cancel_order_id") or row.get("order_id") or "")
        if expected:
            params = dict(self._parameters(), orderId=expected)
        queries = [("realtime", params), ("history", params)]
        if row.get("legacy_terminal"):
            start = int(datetime.fromisoformat(row["started_at"]).timestamp() * 1000) - 5000
            queries.append(("history", dict(params, startTime=start, endTime=min(start + 604799999, int(time.time()*1000)))))
        for kind, query in queries:
            result = self.transport._request("GET", f"/v5/order/{kind}", query)
            orders = result.get("list")
            if (result.get("category") != row["category"] or not isinstance(orders, list)
                    or len(orders) > 1 or (not orders and result.get("nextPageCursor"))):
                raise VerificationError("Bybit exact order evidence is incomplete")
            if not orders:
                continue
            order = orders[0]
            oid = str(order["orderId"])
            if (order.get("symbol") != row["instrument"] or order.get("side") != row["side"]
                    or order.get("orderLinkId") != row["order_link_id"] or not _NATIVE_ID.fullmatch(oid)
                    or (expected and oid != expected) or order.get("orderType") != "Market"
                    or order.get("reduceOnly") is not False or order.get("closeOnTrigger") is not False
                    or int(order["createdTime"]) < int(datetime.fromisoformat(row["started_at"]).timestamp() * 1000) - 5000):
                raise VerificationError("Bybit order ownership could not be verified")
            status = str(order.get("orderStatus") or "").casefold()
            quantity = Decimal(str(order["cumExecQty"]))
            if not quantity.is_finite() or quantity < 0:
                raise VerificationError("Bybit fill evidence unavailable")
            if status == "filled" and quantity <= 0:
                raise VerificationError("Bybit reports Filled with no confirmed execution quantity.")
            if status in {"filled", "partiallyfilledcanceled"} or (
                    status in {"cancelled", "canceled", "deactivated"} and quantity > 0):
                return NativeOrder("filled", oid)
            if quantity > 0 or status in {"triggered", "new", "partiallyfilled"}:
                return NativeOrder("triggered", oid)
            if status in {"cancelled", "canceled", "deactivated", "rejected"}:
                return NativeOrder("cancelled", oid)
            if status in {"untriggered", "pending"} and Decimal(str(order.get("triggerPrice"))) > 0:
                return NativeOrder("pending", oid)
            raise VerificationError("Bybit order state unavailable")
        return NativeOrder("missing")

    def historical_outcome(self, observed):
        row = self.row
        proof = row["legacy_terminal"]
        if observed.state == "cancelled":
            return observed
        if observed.state not in {"missing", "filled"}:
            raise VerificationError("Current native order conflicts with the historical terminal event. Inspect the exact entry.")
        params = self._parameters()
        result = self.transport._request("GET", "/v5/position/list", params)
        positions = result.get("list")
        if not isinstance(positions, list) or result.get("category") != row["category"]:
            raise VerificationError("Bybit position snapshot is incomplete for this account and symbol.")
        slots = {}
        for pos in positions:
            idx = pos.get("positionIdx")
            size = Decimal(str(pos.get("size")))
            if (type(idx) is not int or idx in slots or pos.get("symbol") != row["instrument"]
                    or not size.is_finite() or size < 0 or (size and pos.get("side") not in {"Buy", "Sell"})):
                raise VerificationError("Bybit position identity or size is incomplete.")
            slots[idx] = size
        if set(slots) not in ({0}, {1, 2}):
            raise VerificationError("Bybit did not return every expected position slot for this symbol.")
        flat = not any(slots.values())
        if observed.state == "filled":
            return NativeOrder("filled_flat", observed.order_id) if flat else observed
        if proof["state"] != "cancelled" or not flat:
            raise VerificationError("Historical entry is unavailable. Its terminal outcome or remaining exposure is unverified.")
        # This worker emitted cancelled only after reading a terminal native status.
        # Check for contradictory executions around the original tracked order too.
        start = int(datetime.fromisoformat(row["started_at"]).timestamp()*1000) - 5000
        result = self.transport._request("GET", "/v5/execution/list", dict(params, orderId=row["order_id"],
                    startTime=start, endTime=min(start + 604799999, int(time.time()*1000))))
        if result.get("category") != row["category"] or result.get("list") != [] or result.get("nextPageCursor"):
            raise VerificationError("Historical cancellation has conflicting or incomplete execution evidence.")
        return NativeOrder("archived_cancelled", row["order_id"])

    def cancel(self, order_id):
        self.transport._request("POST", "/v5/order/cancel", dict(self._parameters(), orderId=order_id))


class BounceOandaOrders:
    def __init__(self, row):
        from shared import oanda_api

        mode = row["account"]
        self.account_id = oanda_api._account_id(mode)
        self.base = oanda_api._base_url(mode)
        self.token = oanda_api._api_key(mode)
        if not self.account_id or (row.get("account_id") and row["account_id"] != self.account_id):
            raise VerificationError("Configured OANDA account differs from the worker account")
        self.row = row
        self.client = requests.Session()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.client.close()

    def _request(self, method, identity, suffix=""):
        if not _NATIVE_ID.fullmatch(identity.removeprefix("@")):
            raise VerificationError("Invalid OANDA order identity")
        response = self.client.request(method, f"{self.base}/accounts/{self.account_id}/orders/{identity}{suffix}",
                                       headers={"Authorization": f"Bearer {self.token}"}, timeout=5, allow_redirects=False)
        payload = response.json()
        if method == "GET" and response.status_code == 404 and payload.get("errorCode") == "NO_SUCH_ORDER":
            return {}
        if not response.ok:
            raise VerificationError("OANDA order request was not confirmed")
        return payload

    def read(self):
        row = self.row
        root = row["order_link_id"]
        identity = str(row.get("cancel_order_id") or row.get("order_id") or "@" + root)
        previous = ""
        seen = set()
        for _ in range(12):
            order = self._request("GET", identity).get("order")
            if not order:
                return NativeOrder("missing")
            oid = str(order["id"])
            parent = str(order.get("replacesOrderID") or "")
            link = str((order.get("clientExtensions") or {}).get("id") or "")
            units = Decimal(str(order["units"]))
            if (oid in seen or not oid.isdigit() or (not identity.startswith("@") and oid != identity)
                    or order.get("instrument") != row["instrument"] or not units.is_finite() or units == 0
                    or (units > 0) != (row["side"] == "Buy") or order.get("type") not in {"LIMIT", "STOP"}
                    or link != (f"{root}-{parent}" if parent else root) or (previous and parent != previous)
                    or datetime.fromisoformat(order["createTime"]).timestamp() <
                       datetime.fromisoformat(row["started_at"]).timestamp() - 5):
                raise VerificationError("OANDA entry ownership could not be verified")
            seen.add(oid)
            trade_id = str(order.get("tradeOpenedID") or "")
            if order.get("state") == "FILLED" or order.get("fillingTransactionID") or trade_id:
                return NativeOrder("filled", oid, trade_id)
            if order.get("state") == "PENDING":
                return NativeOrder("pending", oid)
            if order.get("state") == "TRIGGERED":
                return NativeOrder("triggered", oid, trade_id)
            if order.get("state") != "CANCELLED":
                raise VerificationError("OANDA entry state unavailable")
            if not order.get("replacedByOrderID"):
                return NativeOrder("cancelled", oid)
            previous, identity = oid, str(order["replacedByOrderID"])
        raise VerificationError("OANDA replacement chain could not be verified")

    def cancel(self, order_id):
        self._request("PUT", order_id, "/cancel")


def broker_orders(row):
    if row.get("account") not in {"demo", "live"} or row.get("side") not in {"Buy", "Sell"}:
        raise VerificationError("Bounce order is missing its account or side")
    if not _NATIVE_ID.fullmatch(str(row.get("order_link_id") or "")):
        raise VerificationError("Bounce order is missing its exact native reference")
    if row["broker"] == "bybit":
        return BounceBybitOrders(row)
    if row["broker"] == "oanda" and row["category"] == "forex":
        return BounceOandaOrders(row)
    raise VerificationError("Unsupported Bounce order scope")


def reconcile_stop(row, record_attempt, *, historical=None):
    """Cancel at most once; acknowledgement or a missing order cannot prove closure."""
    try:
        if historical:
            row = dict(row, legacy_terminal=historical, order_link_id=historical["link"])
        with broker_orders(row) as broker:
            observed = broker.read()
            if historical:
                observed = broker.historical_outcome(observed)
            elif observed.state == "pending" and not row.get("cancel_attempted"):
                record_attempt(observed.order_id)
                row.update(cancel_attempted=True, cancel_order_id=observed.order_id)
                try:
                    broker.cancel(observed.order_id)
                except (ValueError, RuntimeError, OSError, requests.RequestException):
                    # Regardless of the mutation response, rely on an independent read.
                    pass
                observed = broker.read()
    except (VerificationError, BrokerError) as exc:
        return dict(stop_status="stop_pending", stop_detail=str(exc))
    except ScopeMismatch:
        return dict(stop_status="stop_pending", stop_detail="Configured broker credentials differ from the recorded account.")
    except (ValueError, RuntimeError, OSError, KeyError, TypeError, AttributeError, InvalidOperation, requests.RequestException):
        return dict(stop_status="stop_pending",
                    stop_detail="Broker response is incomplete or unavailable. Verify connectivity and the exact account order.")
    evidence = dict(order_id=observed.order_id) if observed.order_id else {}
    if historical and observed.order_id:
        evidence["verified_order_link_id"] = historical["link"]
    if observed.state == "filled_flat":
        return dict(evidence, stop_status="filled", position_flat=True,
                    stop_detail="Entry fill confirmed. Bybit reports zero remaining position size.")
    if observed.state == "archived_cancelled":
        return dict(evidence, stop_status="cancelled",
                    stop_detail="Worker recorded terminal cancellation. Exact order is absent and Bybit position is flat.")
    if observed.trade_id:
        evidence["trade_id"] = observed.trade_id
    if observed.state == "cancelled":
        return dict(evidence, stop_status="cancelled", stop_detail="Cancellation confirmed by the broker.")
    if observed.state == "filled":
        return dict(evidence, stop_status="filled", stop_detail="Entry filled. Use Close on the position to close it.")
    if (observed.state == "missing" and row.get("broker") == "bybit" and not row.get("lifecycle_version")
            and str(row.get("order_link_id") or "").startswith("BT") and not historical):
        return dict(stop_status="stop_pending", stop_detail="Legacy launcher reference is unverified. The worker's exact entry or terminal record is required.")
    if observed.state == "missing" and not (row.get("submission_attempted") or row.get("order_id") or row.get("cancel_attempted")):
        return dict(stop_status="stopped", stop_detail="Stopped. No session-owned order was found.")
    detail = ("Entry has triggered. Check remaining order and position exposure in the broker."
              if observed.state == "triggered" else
              "Recorded submission has no verified terminal order in broker history." if observed.state == "missing" else
              "Broker has not yet confirmed the cancellation of the recorded order.")
    return dict(evidence, stop_status="stop_pending", stop_detail=detail)
