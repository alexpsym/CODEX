"""Resolve Bybit protection at import time, independently of closing fills."""
import json
import math
import sqlite3
from contextlib import closing


def _price(value):
    try:
        price = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return price if not isinstance(value, bool) and math.isfinite(price) and price > 0 else None


def exit_history(path):
    # ExitBook.all() intentionally excludes closed legs. Never reopen a leg
    # or acquire the supervisor's write lease just to import a statement.
    if not path.is_file():
        return []
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        return [json.loads(r) for r, in db.execute("SELECT record FROM exits")]


def _scope(record, mode, symbol, side):
    return (str(record.get("broker", "bybit")).lower() == "bybit"
            and str(record.get("account")).lower() == mode
            and record.get("category", "linear") == "linear"
            and (record.get("instrument") or record.get("symbol")) == symbol
            and str(record.get("side")).lower() == side)


def exit_owner(history, mode, entry):
    oid = entry.get("orderId")
    owners = [r for r in history if oid and r["scope"]["mode"] == mode
              and r["instrument"] == entry.get("symbol") and r.get("oid")
              and oid in (r.get("stop_id"), r.get("target_id"))]
    return owners[0] if len(owners) == 1 else None


def resolve(row, mode, *, history, contexts, cache, amendments, bounce):
    """Only an opening ID, a linked parent or our exact independent exit can own prices."""
    refs = row.get("raw_refs") or {}
    symbol, side = row["symbol"], row["side"].lower()
    grouped = row["source"] == "bybit_execution_history_grouped"
    openings = refs.get("opening_order_ids") or []
    if grouped and (len(openings) != 1 or not openings[0]):
        return
    parent = refs.get("parentOrderLinkId")
    closing_id = refs.get("orderId")
    oid = openings[0] if grouped else None
    owners = [r for r in history if r["scope"]["mode"] == mode
              and r["instrument"] == symbol and r["side"].lower() == side
              and r.get("oid") and (r["oid"] == oid if grouped else
                  (closing_id and closing_id in (r["oid"], r.get("target_id"), r.get("stop_id")))
                  or (parent and parent == r["entry"]))]
    if len(owners) > 1:
        return
    values, sources = {}, {}

    def collect(record, source, keys=("stop_loss", "take_profit")):
        for name, key in zip(("stop_loss", "take_profit"), keys):
            value = _price(record.get(key))
            if value is not None:
                values[name], sources[name] = value, source

    if owners:
        owner, = owners
        oid = owner["oid"]
        if owner.get("amending") or owner.get("editing"):
            return
        verified = owner.get("handover_at") and owner.get("target_id")
        collect(owner, "independent_readback" if verified else "independent_plan", ("stop", "target"))
        if owner.get("target_id"):
            refs["protection_target_order_id"] = owner["target_id"]
    else:
        matches = [c for c in contexts if _scope(c, mode, symbol, side)
                   and c.get("order_id") and (c["order_id"] == oid if grouped else
                       c["order_id"] == closing_id or (parent and c.get("order_link_id") == parent))]
        if len(matches) > 1:
            return
        if matches:
            ctx, = matches
            oid = ctx["order_id"]
            collect(ctx, "entry_context")
        if bounce and bounce.get("order_id"):
            if oid and oid != bounce["order_id"]:
                return
            oid = bounce["order_id"]
            collect(bounce.get("entry_plan") or {}, "bounce_plan", ("stop", "target"))
        request = cache.get("order_id:" + str(oid), {}) if oid else {}
        if not oid and not grouped and parent:
            request = cache.get("order_link_id:" + parent, {})
            if request.get("order_link_id") == parent and _scope(request, mode, symbol, side):
                oid = request.get("order_id")
        if not oid:
            return
        if request.get("order_id") == oid and _scope(request, mode, symbol, side):
            collect(request, "recorded_request:" + str(request.get("source")))
        if bounce:
            basis = bounce.get("fill_protection") or {}
            if _price(basis.get("entry")) and _price(basis["entry"]) == _price(row.get("entry_price")):
                collect(basis, "bounce_fill", ("stop", "target"))
        # Pending-order edits use the native order. Position slot IDs are
        # reusable and cannot establish ownership of an amendment.
        edits = []
        for op in amendments:
            item = op.get("row") or {}
            raw = item.get("_price_broker") or {}
            if (op.get("status") != "confirmed" or op.get("exit_key")
                    or not _scope(item, mode, symbol, side)):
                continue
            if item.get("type") == "Order":
                if raw.get("orderId") != oid:
                    continue
            else:
                proof = item.get("raw_refs") or {}
                if (item.get("type") != "Position" or proof.get("order_ids_complete") is not True
                        or proof.get("order_ids") != [oid]):
                    continue
            stamp = op.get("confirmed_ns") or (_price(raw.get("updatedTime")) or 0) * 1000000
            edits.append((stamp, op.get("expected") or {op["field"]: op["price"]}))
        for key in ("stop_loss", "take_profit"):
            relevant = [(stamp, change[key]) for stamp, change in edits if key in change]
            if relevant:
                latest = max(stamp for stamp, _ in relevant)
                prices = {_price(v) for stamp, v in relevant if stamp == latest}
                values.pop(key, None)
                if len(prices) == 1:
                    collect({key: prices.pop()}, "confirmed_amendment")

    manual = set(row.get("manual_overrides") or {}) | set(row.get("manual_override_fields") or ())
    for key, value in values.items():
        if key not in manual and row.get(key) in (None, ""):
            row[key] = value
            refs.setdefault("protection_sources", {})[key] = sources[key]
            refs["protection_opening_order_id"] = oid
