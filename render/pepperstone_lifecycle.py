"""Verify Pepperstone MT5 exposure from the existing Trader account snapshot."""

from collections import defaultdict
from decimal import Decimal, InvalidOperation
import re


_ID = re.compile(r"[1-9][0-9]{0,19}", re.ASCII)
_SYMBOL = re.compile(r"([A-Za-z]{3})_?([A-Za-z]{3})(?:[.][A-Za-z0-9]+)?", re.ASCII)


def symbol_key(value):
    match = _SYMBOL.fullmatch(str(value or ""))
    return (match[1] + match[2]).upper() if match else ""


def _number(value, *, allow_zero=False):
    if type(value) is not str or len(value) > 32:
        raise ValueError("Invalid MT5 number")
    number = Decimal(value)
    if not number.is_finite() or number < 0 or (not allow_zero and not number) or abs(number.as_tuple().exponent) > 10:
        raise ValueError("Invalid MT5 number")
    return number


def _ids(values, limit):
    if (type(values) is not list or len(values) > limit
            or any(type(v) is not str or not _ID.fullmatch(v) for v in values)):
        raise ValueError("Invalid MT5 identity sequence")
    identities = set(values)
    if len(identities) != len(values):
        raise ValueError("Repeated MT5 identity")
    return identities


def verified_snapshot(raw, *, now, account_fingerprint):
    """Reject malformed, incomplete, disconnected or expired inventory."""
    if (type(raw) is not dict or type(raw.get("schema")) is not int or raw["schema"] != 1
            or raw.get("complete") is not True or raw.get("mode") not in {"demo", "live"}
            or type(raw.get("login")) is not int or raw["login"] <= 0
            or type(raw.get("server")) is not str
            or not re.fullmatch(r"Pepperstone[A-Za-z0-9 ._-]{0,70}", raw["server"], re.IGNORECASE)
            or any(type(raw.get(key)) is not int for key in ("sampled_at", "since_ms", "through_ms"))
            or not -2 <= now - raw["sampled_at"] <= 25
            or not 0 < raw["since_ms"] < raw["through_ms"]
            or not 3600 <= raw["through_ms"] // 1000 - raw["sampled_at"] <= 14400):
        return None
    try:
        orders = _ids(raw.get("orders"), 1024)
        positions = _ids(raw.get("positions"), 1024)
        deals = raw.get("deals")
        if type(deals) is not list or len(deals) > 2048:
            return None
        _ids([deal.get("id") for deal in deals], 2048)
        groups = defaultdict(list)
        for deal in deals:
            if (not all(type(deal.get(key)) is str and _ID.fullmatch(deal[key]) for key in ("order", "position"))
                    or type(deal.get("symbol")) is not str or not deal["symbol"]
                    or deal.get("side") not in {"buy", "sell"}
                    or type(deal.get("entry")) is not int or deal["entry"] not in {0, 1, 2, 3}
                    or type(deal.get("reason")) is not int or deal["reason"] < 0
                    or type(deal.get("time_ms")) is not int
                    or not raw["since_ms"] <= deal["time_ms"] <= raw["through_ms"] + 999):
                return None
            groups[deal["position"]].append(dict(
                deal, volume=_number(deal["volume"]), price=_number(deal["price"]),
                sl=_number(deal["sl"], allow_zero=True), tp=_number(deal["tp"], allow_zero=True)))
        return dict(account=account_fingerprint(raw["server"], str(raw["login"])), mode=raw["mode"],
                    sampled_at=raw["sampled_at"], since_ms=raw["since_ms"],
                    orders=orders, positions=positions, groups=groups)
    except (AttributeError, KeyError, TypeError, ValueError, InvalidOperation):
        return None


def _position_evidence(position, group, context, snapshot, broker_ms_to_utc, fill_price, opened_after, recorded_at, signature):
    source_side = context.get("side")
    instrument = context.get("mt5_lifecycle_symbol")
    canonical = symbol_key(context.get("instrument"))
    if not canonical or source_side not in {"buy", "sell"}:
        return None
    symbols = {deal["symbol"] for deal in group}
    if len(symbols) != 1:
        return None
    symbol = next(iter(symbols))
    if (instrument and symbol != instrument) or symbol_key(symbol) != canonical:
        return None
    openings = sorted((d for d in group if d["entry"] == 0), key=lambda d: d["time_ms"])
    # POSITION_IDENTIFIER is the order that originally opened the position.
    # A scale-in, reversal, or truncated opening cannot prove this plan's exposure.
    if context.get("_manual_opening_only") and any(d["reason"] not in {0, 1, 2} for d in openings):
        return None
    if not openings or any(d["order"] != position or d["side"] != source_side for d in openings):
        return None
    try:
        opened = broker_ms_to_utc(openings[0]["time_ms"])
        latest_open = broker_ms_to_utc(openings[-1]["time_ms"])
    except (ValueError, OverflowError, OSError):
        return None
    if not opened_after <= opened <= latest_open <= recorded_at or latest_open > snapshot["sampled_at"]:
        return None
    size = sum((deal["volume"] for deal in openings), Decimal(0))
    value = sum((deal["volume"] * deal["price"] for deal in openings), Decimal(0))
    if context.get("local_mt5_command") and str(context.get("order_id")) == position:
        fill_price = (value / size).normalize()
    elif value != fill_price * size:
        return None
    if signature is not None:
        stop, target, lots = signature
        if size != lots or any((deal["sl"], deal["tp"]) != (stop, target) for deal in openings):
            return None
    return dict(position=position, order=position, symbol=symbol, opened_at=opened, fill_price=format(fill_price, "f"),
                last_open_ms=openings[-1]["time_ms"], opening_volume=format(size, "f"),
                opening_deals=sorted(d["id"] for d in openings))


def lifecycle_updates(contexts, snapshot, *, broker_ms_to_utc, context_time):
    """Match a fill once and retire only a positively proved full native close."""
    if snapshot is None:
        return {}
    candidates = {}
    claimed = defaultdict(set)
    scope = snapshot["account"]
    for index, ctx in enumerate(contexts):
        if ctx.get("broker") != "pepperstone" or ctx.get("account_identity") != scope:
            continue
        binding = ctx.get("local_mt5_position") or {}
        for ticket in (binding.get("position"), str(ctx.get("position_id") or ""), str(ctx.get("order_id") or "")):
            if ticket:
                claimed[ticket].add(index)
        fill = ctx.get("local_mt5_fill")
        if (ctx.get("account") != snapshot["mode"] or ctx.get("local_tracking") is not True
                or ctx.get("local_tracking_kind") != "pepperstone_calculator"
                or ctx.get("category") != "forex" or ctx.get("order_type") not in {"market", "limit"}
                or ctx.get("local_tracking_removed_at") or ctx.get("local_mt5_closure")
                or str(ctx.get("status") or "").upper() in {"CLOSED", "CANCELLED", "FAILED", "REJECTED"}
                or type(fill) is not dict or fill.get("provenance") != "manual_mt5"):
            continue
        try:
            price = _number(fill.get("price"))
            quote = ctx["quote_created_at_ms"]
            recorded = context_time(fill.get("recorded_at"))
            if type(quote) is not int or not quote or recorded is None:
                continue
            first = quote / 1000 - 2
            if recorded < first or recorded > snapshot["sampled_at"] + 2:
                continue
        except (ValueError, KeyError, InvalidOperation):
            continue
        refs = {str(ctx[key]) for key in ("position_id", "order_id") if ctx.get(key)}
        if binding:
            refs.add(binding["position"])
        if len(refs) > 1:
            continue
        signature = None
        if binding and not (ctx.get("local_mt5_command") and str(ctx.get("order_id")) == binding["position"]):
            try:
                if _number(binding.get("fill_price")) != price:
                    continue
            except (ValueError, InvalidOperation):
                continue
        if not refs:
            # A same-priced trade is insufficient. The original broker opening
            # must also match the local bracket and the calculator's FX size.
            # Estimates or bracket changes that differ stay unresolved.
            levels = (fill.get("stop_price"), fill.get("target_price")) if ctx["order_type"] == "market" else (
                ctx.get("planned_stop_price"), ctx.get("planned_target_price"))
            try:
                signature = (*(_number(level) for level in levels),
                             _number(str(ctx.get("planned_quantity_estimate") or ctx.get("quantity"))) / 100000)
            except (ValueError, InvalidOperation):
                continue
        matches = {}
        for position, group in snapshot["groups"].items():
            if refs and position not in refs:
                continue
            if (binding and type(binding.get("last_open_ms")) is int
                    and binding["last_open_ms"] < snapshot["since_ms"]
                    and all(deal["symbol"] == binding.get("symbol") and deal["entry"] in {1, 3} for deal in group)):
                # The original native opening can age out while the position
                # is still active. Keep its measured volume for full-close proof.
                proof = binding
            else:
                proof = _position_evidence(position, group, ctx, snapshot, broker_ms_to_utc, price, first, recorded, signature)
            if proof and (not binding or proof == binding):
                matches[position] = proof
                claimed[position].add(index)
        if len(matches) == 1:
            candidates[index] = next(iter(matches.values()))
    result = {}
    for index, proof in candidates.items():
        position = proof["position"]
        if claimed[position] != {index}:
            continue
        group = snapshot["groups"][position]
        current = contexts[index]
        if proof != current.get("local_mt5_position"):
            result[index] = {"local_mt5_position": proof}
        if position in snapshot["positions"] or proof["order"] in snapshot["orders"]:
            continue
        if any(deal["entry"] not in {0, 1, 3} for deal in group):
            continue
        closing = sorted((deal for deal in group if deal["entry"] in {1, 3}),
                         key=lambda deal: (deal["time_ms"], int(deal["id"])))
        try:
            opening_volume = _number(proof.get("opening_volume"))
        except (ValueError, InvalidOperation):
            continue
        if (not closing or any(d["side"] == current["side"] or d["time_ms"] < proof["last_open_ms"]
                               or d["order"] in snapshot["orders"] for d in closing)
                or sum(d["volume"] for d in closing) != opening_volume):
            continue
        try:
            closed_at = broker_ms_to_utc(closing[-1]["time_ms"])
            if not proof["opened_at"] <= closed_at <= snapshot["sampled_at"]:
                continue
        except (ValueError, OverflowError, OSError):
            continue
        reason = {4: "stop_loss", 5: "take_profit"}.get(closing[-1]["reason"], "broker_close")
        result.setdefault(index, {})["local_mt5_closure"] = {
            "source": "pepperstone_mt5_deals", "account_identity": scope, "position": position,
            "closing_deals": [d["id"] for d in closing], "closed_at": closed_at, "reason": reason,
        }
    return result
