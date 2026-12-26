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

from shared.bybit_order_expiry import BybitTransport, WorkerLock, credential_scope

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


def worker_checkpoint(session_id):
    path = os.getenv("BOUNCE_CONTROL_PATH")
    if path:
        _check_entry(path, session_id)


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



def execution_identity(mode, base_url, key):
    return hashlib.sha256(json.dumps(["bounce", mode, base_url.rstrip("/"), key]).encode()).hexdigest() if key else ""


@dataclass(frozen=True)
class NativeOrder:
    state: str
    order_id: str = ""
    trade_id: str = ""


class BounceBybitTransport(BybitTransport):
    categories = {"linear", "inverse", "spot"}


class BounceBybitOrders:
    def __init__(self, row):
        from bybit_credentials import resolve_bybit_credentials_for

        mode, key, secret, base, profile = resolve_bybit_credentials_for(row["account"])
        if mode != row["account"] or (row.get("execution_identity") and
                row["execution_identity"] != execution_identity(mode, base, key)):
            raise ValueError("Configured Bybit account differs from the worker account")
        if row["category"] not in BounceBybitTransport.categories:
            raise ValueError("Unsupported Bybit category")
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
        for kind in ("realtime", "history"):
            result = self.transport._request("GET", f"/v5/order/{kind}", params)
            orders = result.get("list")
            if (result.get("category") != row["category"] or not isinstance(orders, list)
                    or len(orders) > 1 or (not orders and result.get("nextPageCursor"))):
                raise ValueError("Bybit exact order evidence is incomplete")
            if not orders:
                continue
            order = orders[0]
            oid = str(order["orderId"])
            if (order.get("symbol") != row["instrument"] or order.get("side") != row["side"]
                    or order.get("orderLinkId") != row["order_link_id"] or not _NATIVE_ID.fullmatch(oid)
                    or (expected and oid != expected) or order.get("orderType") != "Market"
                    or order.get("reduceOnly") is not False or order.get("closeOnTrigger") is not False
                    or int(order["createdTime"]) < int(datetime.fromisoformat(row["started_at"]).timestamp() * 1000) - 5000):
                raise ValueError("Bybit order ownership could not be verified")
            status = str(order.get("orderStatus") or "").casefold()
            quantity = Decimal(str(order["cumExecQty"]))
            if not quantity.is_finite() or quantity < 0:
                raise ValueError("Bybit fill evidence unavailable")
            if status in {"filled", "partiallyfilledcanceled"} or (
                    status in {"cancelled", "canceled", "deactivated"} and quantity > 0):
                return NativeOrder("filled", oid)
            if quantity > 0 or status in {"triggered", "new", "partiallyfilled"}:
                return NativeOrder("triggered", oid)
            if status in {"cancelled", "canceled", "deactivated", "rejected"}:
                return NativeOrder("cancelled", oid)
            if status in {"untriggered", "pending"} and Decimal(str(order.get("triggerPrice"))) > 0:
                return NativeOrder("pending", oid)
            raise ValueError("Bybit order state unavailable")
        return NativeOrder("missing")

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
            raise ValueError("Configured OANDA account differs from the worker account")
        self.row = row
        self.client = requests.Session()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.client.close()

    def _request(self, method, identity, suffix=""):
        if not _NATIVE_ID.fullmatch(identity.removeprefix("@")):
            raise ValueError("Invalid OANDA order identity")
        response = self.client.request(method, f"{self.base}/accounts/{self.account_id}/orders/{identity}{suffix}",
                                       headers={"Authorization": f"Bearer {self.token}"}, timeout=5, allow_redirects=False)
        payload = response.json()
        if method == "GET" and response.status_code == 404 and payload.get("errorCode") == "NO_SUCH_ORDER":
            return {}
        if not response.ok:
            raise ValueError("OANDA order request was not confirmed")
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
                raise ValueError("OANDA entry ownership could not be verified")
            seen.add(oid)
            trade_id = str(order.get("tradeOpenedID") or "")
            if order.get("state") == "FILLED" or order.get("fillingTransactionID") or trade_id:
                return NativeOrder("filled", oid, trade_id)
            if order.get("state") == "PENDING":
                return NativeOrder("pending", oid)
            if order.get("state") == "TRIGGERED":
                return NativeOrder("triggered", oid, trade_id)
            if order.get("state") != "CANCELLED":
                raise ValueError("OANDA entry state unavailable")
            if not order.get("replacedByOrderID"):
                return NativeOrder("cancelled", oid)
            previous, identity = oid, str(order["replacedByOrderID"])
        raise ValueError("OANDA replacement chain could not be verified")

    def cancel(self, order_id):
        self._request("PUT", order_id, "/cancel")


def broker_orders(row):
    if row.get("account") not in {"demo", "live"} or row.get("side") not in {"Buy", "Sell"}:
        raise ValueError("Bounce order is missing its account or side")
    if not _NATIVE_ID.fullmatch(str(row.get("order_link_id") or "")):
        raise ValueError("Bounce order is missing its exact native reference")
    if row["broker"] == "bybit":
        return BounceBybitOrders(row)
    if row["broker"] == "oanda" and row["category"] == "forex":
        return BounceOandaOrders(row)
    raise ValueError("Unsupported Bounce order scope")


def reconcile_stop(row, record_attempt):
    """Cancel at most once; acknowledgement or a missing order cannot prove closure."""
    try:
        with broker_orders(row) as broker:
            observed = broker.read()
            if observed.state == "pending" and not row.get("cancel_attempted"):
                record_attempt(observed.order_id)
                row.update(cancel_attempted=True, cancel_order_id=observed.order_id)
                try:
                    broker.cancel(observed.order_id)
                except (ValueError, RuntimeError, OSError, requests.RequestException):
                    # Regardless of the mutation response, rely on an independent read.
                    pass
                observed = broker.read()
    except (ValueError, RuntimeError, OSError, KeyError, TypeError, InvalidOperation, requests.RequestException):
        return dict(stop_status="stop_pending",
                    stop_detail="Broker evidence is unavailable. Check the exact order and retry verification.")
    evidence = dict(order_id=observed.order_id) if observed.order_id else {}
    if observed.trade_id:
        evidence["trade_id"] = observed.trade_id
    if observed.state == "cancelled":
        return dict(evidence, stop_status="cancelled", stop_detail="Cancellation confirmed by the broker.")
    if observed.state == "filled":
        return dict(evidence, stop_status="filled", stop_detail="Entry filled. Use Close on the position to close it.")
    if observed.state == "missing" and not (row.get("submission_attempted") or row.get("order_id") or row.get("cancel_attempted")):
        return dict(stop_status="stopped", stop_detail="Stopped. No session-owned order was found.")
    detail = ("Entry has triggered. Check remaining order and position exposure in the broker."
              if observed.state == "triggered" else
              "Cancellation remains unverified. Check the exact order in the broker before taking further action.")
    return dict(evidence, stop_status="stop_pending", stop_detail=detail)
