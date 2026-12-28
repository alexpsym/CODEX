"""Shared read model for the existing local Bounce Trader session log."""
from datetime import datetime
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
import json
import os
import re
import time

from shared.bounce_particulars import decorate, legacy_settings

_EVENT = "[BOUNCE_STATE] "
ACTIVE = {"starting", "monitoring", "submitting", "armed", "reconciling"}
TERMINAL = {"failed", "uncertain", "filled", "triggered", "cancelled", "stopped"}


def entry_trigger(indicator, offset_ticks, tick, side):
    """Place a bounce on the approaching side and round in trigger direction."""
    level, grid = Decimal(str(indicator)), Decimal(str(tick))
    if not level.is_finite() or not grid.is_finite() or level <= 0 or grid <= 0 or offset_ticks < 0:
        raise ValueError("EMA level or native price grid is invalid.")
    buy = side.lower() == "buy"
    ticks = (level / grid) + (offset_ticks if buy else -offset_ticks)
    price = ticks.to_integral_value(rounding=ROUND_FLOOR if buy else ROUND_CEILING) * grid
    if price <= 0:
        raise ValueError("Entry Offset puts the trigger outside the valid price range.")
    return float(price)


def entry_approach(quote, indicator, trigger, tick, *, rising, source):
    """A valid grid price must be strictly beyond the current executable quote."""
    current, desired = Decimal(str(quote)), Decimal(str(trigger))
    gap = desired - current if rising else current - desired
    return dict(source=source, quote=float(current), indicator=float(indicator), desired=float(desired),
                tick=float(tick), distance=float(gap))


def entry_wait_detail(check, *, armed):
    distance = check["distance"]
    if distance > 0:
        return ""
    if armed:
        return ("Desired trigger has already been crossed. Keeping the confirmed order." if distance < 0 else
                "Selected quote is at the desired trigger. Keeping the confirmed order.")
    return ("Trigger already crossed before arming. Waiting for a fresh approach." if distance < 0 else
            "Selected quote is at the trigger. Waiting for price on the approaching side.")


def _approach_summary(check, confirmed):
    if not check:
        return ""
    summary = (f"{check['source']} {check['quote']:.12g} | Indicator {check['indicator']:.10g} | "
               f"Desired {check['desired']:.10g} | Approach distance {check['distance']:.10g} "
               f"(requires positive distance, grid {check['tick']:.10g})")
    return summary if confirmed is None else f"{summary} | Confirmed {confirmed:.10g}"


class WorkerStatus:
    def __init__(self, session_id):
        self.session_id = session_id
        test = os.getenv("BOUNCE_TEST_TRADE")
        self.fields = {"is_test_trade": test == "yes"} if test in {"yes", "no"} else {}
        self.last = 0

    def publish(self, state, **fields):
        record = dict(self.fields, state=state, **fields)
        now = time.time()
        changed = any(record[key] != self.fields.get(key) for key in fields.keys() | {"state"} if key != "approach")
        if self.session_id and (changed or now - self.last >= 12):
            print(_EVENT + json.dumps(dict(record, session=self.session_id, at=now), allow_nan=False), flush=True)
            self.last = now
        self.fields = record


def _legacy_activity(lines, session):
    """Restore only identities and transitions the old worker actually logged."""
    attempted = False
    for line in reversed(lines):
        if "[ONE_SHOT_TERMINAL]" in line and f"session={session['id']} " in line:
            match = re.search(r" order=([^ ]+) state=([^ ]+)$", line)
            if match:
                order, state = match.groups()
                return dict(submission_attempted=True, order_id=order,
                            status=state if state in {"triggered", "cancelled"} else "uncertain")
        if "[CREATE]" in line or "placed pending order ->" in line or "amended pending order ->" in line:
            attempted = True
    if attempted:
        return dict(status="uncertain", submission_attempted=True,
                    detail="Earlier worker submitted an order. Verify its outcome in the broker before arming again.")
    return {}


def session_view(session, log_dir, *, now=None, observe_worker=False):
    session = dict(session)
    sid = session.get("id")
    at = time.time() if now is None else now
    stored = session.get("status", "")
    if not isinstance(sid, str) or not re.fullmatch(r"(bb|oa)-[0-9a-f]{12}", sid):
        return dict(session, status="failed", running=False)
    if not session.get("launch_settings") and session.get("strategy") and session.get("instrument"):
        session.update(legacy_settings(session, log_dir))
    if session.get("stop_status") and not observe_worker:
        state = session["stop_status"]
        return dict(session, status=state, running=False, monitoring=False, detail=session.get("stop_detail", ""),
                    can_stop=state == "stop_pending",
                    transition_pending=state == "filled" and at < session.get("transition_until", 0))
    legacy_row = not session.get("lifecycle_version") and stored in {"running", "stopped"}
    if stored in TERMINAL and not legacy_row:
        return dict(session, running=False, monitoring=False, can_stop=stored in {"uncertain", "triggered"} or
                    (stored == "stopped" and bool(session.get("submission_attempted"))),
                    transition_pending=stored in {"triggered", "filled"} and at < session.get("transition_until", 0))
    event = {}
    legacy = {}
    try:
        with (log_dir / (sid + ".log")).open("rb") as stream:
            size = stream.seek(0, 2)
            stream.seek(max(0, size - 65536))
            lines = stream.read(65536).decode("utf-8", errors="replace").splitlines()
        for line in reversed(lines):
            if line.startswith(_EVENT):
                try:
                    candidate = json.loads(line[len(_EVENT):])
                    if (candidate.get("session") == sid and candidate.get("state") in ACTIVE | TERMINAL
                            and isinstance(candidate.get("at"), (int, float)) and 0 <= at - candidate["at"]):
                        event = candidate
                        break
                except (ValueError, AttributeError):
                    continue
        if not event and legacy_row:
            legacy = _legacy_activity(lines, session)
    except OSError:
        pass
    if legacy:
        return {**session, **legacy, "running": False, "monitoring": False, "can_stop": True}
    if stored == "stopped" and not observe_worker:
        return dict(session, running=False, monitoring=False, can_stop=bool(session.get("submission_attempted")))
    state = event.get("state", "starting")
    for key in ("detail", "account_id", "order_id", "trade_id", "trigger", "indicator", "submission_attempted",
                "approach", "confirmed_trigger", "execution_identity"):
        if key in event:
            session[key] = event[key]
    if state in ACTIVE:
        try:
            expiry = max(90.0, float(session.get("poll_seconds", 2)) * 2 + 45)
            started = datetime.fromisoformat(session["started_at"]).timestamp()
            fresh = 0 <= at - event.get("at", started) <= (expiry if event else 90)
        except (TypeError, KeyError, ValueError, OverflowError):
            fresh = False
        if not fresh or (not event and stored != "starting"):
            state = "uncertain" if session.get("submission_attempted") else "failed"
            session["detail"] = "Worker heartbeat unavailable. Check the worker log and broker orders."
    if event.get("approach") and state in ACTIVE:
        summary = _approach_summary(event["approach"], event.get("confirmed_trigger"))
        session["detail"] = " ".join(filter(None, (session.get("detail"), summary)))
    transition = state in {"triggered", "filled"} and bool(event) and at - event["at"] <= 60
    return dict(session, status=state, running=state in ACTIVE, monitoring=state in {"monitoring", "armed"},
                can_stop=state in ACTIVE | {"uncertain", "triggered"} or (state == "failed" and stored in ACTIVE),
                transition_pending=transition, transition_until=event["at"] + 60 if transition else 0)


def publish_rows(sessions, items):
    """Decorate native rows and bridge acknowledgements using the same local display identity."""
    from collections import Counter
    def keys(session):
        scope = tuple(str(session.get(key) or "").casefold() for key in ("broker", "account", "account_id", "category", "instrument", "side"))
        return [(scope, kind, str(value)) for kind, value in (("order", session.get("order_id")),
                ("link", session.get("verified_order_link_id") or session.get("order_link_id")), ("trade", session.get("trade_id"))) if value]
    sessions = list(sessions)
    owners = Counter(key for session in sessions for key in keys(session))
    for session in sessions:
        ambiguous = any(owners[key] != 1 for key in keys(session))
        state = session["status"]
        if state not in ACTIVE | {"uncertain", "filled", "triggered", "stop_pending", "cancelled"} and not session.get("can_stop"):
            continue
        broker, account, category = (str(session.get(k, "")).casefold() for k in ("broker", "account", "category"))
        symbol = str(session.get("instrument", "")).upper()
        side = str(session.get("side", "")).casefold()
        order_id = str(session.get("order_id") or "")
        link = str(session.get("verified_order_link_id") or session.get("order_link_id") or "")
        trade = str(session.get("trade_id") or "")
        ident = f"bounce:{session['id']}"
        orders, positions = [], []
        for row in items:
            if (str(row.get("broker", "")).casefold(), str(row.get("account", "")).casefold(),
                    str(row.get("category", "")).casefold(), str(row.get("instrument", "")).upper()) != (broker, account, category, symbol):
                continue
            if broker == "oanda" and (not session.get("account_id") or str(row.get("account_id")) != session["account_id"]):
                continue
            row_side = {"long": "buy", "short": "sell"}.get(str(row.get("side", "")).casefold(), str(row.get("side", "")).casefold())
            if row_side != side or row.get("bounce_session_id"):
                continue
            if ambiguous or (session.get("account_id") and row.get("account_id") and str(row["account_id"]) != str(session["account_id"])):
                continue
            kind = str(row.get("type", "")).casefold()
            refs = row.get("raw_refs") or {}
            native_id, native_link = str(row.get("id") or ""), str(row.get("order_link_id") or "")
            link_matches = link and (link == native_link or (broker == "oanda" and native_link.startswith(link + "-")))
            if kind == "order" and ((order_id and order_id == native_id and (not native_link or link_matches))
                    or (not order_id and link and link == native_link)):
                orders.append(row)
            proven_link = (refs.get("order_link_ids") or {}).get(order_id)
            if proven_link and link and proven_link != link:
                continue
            if kind in {"position", "trade"} and (
                (broker == "oanda" and trade and trade == str(row.get("id")))
                or (broker == "bybit" and order_id and (
                    order_id == str(row.get("order_id")) or
                    (refs.get("order_ids_complete") is True and order_id in (refs.get("order_ids") or []))))
            ):
                positions.append(row)
        if state == "cancelled":
            if len(orders) == 1:
                items.remove(orders[0])
            continue
        exact = positions if len(positions) == 1 else orders
        if len(exact) == 1:
            exact[0].update(bounce_session_id=session["id"], display_id=ident, bounce_detail=session.get("detail"))
            if exact is orders:
                exact[0]["bounce_can_stop"] = session.get("can_stop", state in ACTIVE | {"uncertain", "stop_pending"})
                if state == "stop_pending":
                    exact[0]["status"] = "Bounce stop awaiting verification"
            test = session.get("is_test_trade")
            row = exact[0]
            refs = row.get("raw_refs") or {}
            safe_position = (exact is orders or broker == "oanda"
                             or (refs.get("order_ids_complete") is True
                                 and set(map(str, refs.get("order_ids") or [])) == {order_id}))
            if safe_position and not row.get("calculation_context_id"):
                decorate(row, session)
            if type(test) is bool and safe_position and row.get("is_test_trade") not in ("Yes", "No", True, False):
                row["is_test_trade"] = "Yes" if test else "No"
            if positions and exact is positions:
                for order in orders:
                    if state == "filled" or order.get("source_stale") or order.get("source_pending"):
                        items.remove(order)
                    else:
                        # A real remaining entry after a partial fill is distinct
                        # from the position. Its cancel still needs the worker fence.
                        order.update(bounce_session_id=session["id"], bounce_detail=session.get("detail"),
                                     bounce_can_stop=session.get("can_stop", state in ACTIVE | {"uncertain", "stop_pending"}))
        elif not exact and (state in ACTIVE | {"uncertain", "stop_pending"} or session.get("can_stop")
                or (state in {"triggered", "filled"} and session.get("transition_pending"))):
            status = {"starting": "Bounce waiting for worker", "monitoring": "Bounce waiting to arm",
                      "stop_pending": "Bounce stop awaiting verification", "failed": "Bounce worker unverified",
                      "stopped": "Bounce order awaiting verification",
                      "submitting": "Bounce waiting for acknowledgement", "armed": "Bounce waiting for broker row",
                      "reconciling": "Bounce waiting for broker status", "uncertain": "Bounce waiting for verification", "triggered": "Triggered; awaiting fill",
                      "filled": "Filled; awaiting broker position"}.get(state, "Bounce awaiting verification")
            approach = session.get("approach") or {}
            if state == "monitoring" and "distance" in approach:
                if approach["distance"] < 0:
                    status = "Bounce waiting for a fresh approach"
                elif approach["distance"] == 0:
                    status = "Bounce waiting for price off trigger"
            items.append(dict(id=ident, display_id=ident, bounce_session_id=session["id"], broker=broker.title(),
                              instrument=symbol, account=account, category=category, side=side.title(),
                              type="Bounce", status=status, current_price=approach.get("quote", session.get("trigger")),
                              order_price=session.get("confirmed_trigger"), bounce_detail=session.get("detail"),
                              bounce_can_stop=session.get("can_stop", state in ACTIVE | {"uncertain", "stop_pending"}),
                              is_test_trade={True: "Yes", False: "No"}.get(session.get("is_test_trade"))))
            decorate(items[-1], session)
    return items
