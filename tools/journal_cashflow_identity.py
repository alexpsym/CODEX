"""Plan narrow Trade Log repairs before any row is indexed by its saved ID."""
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
import re


class JournalIdentityError(ValueError):
    pass


def _stamp(value):
    try:
        stamp = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    except ValueError:
        return ""
    if stamp.tzinfo is not None:
        stamp = stamp.astimezone(timezone(timedelta(hours=10))).replace(tzinfo=None)
    return stamp.isoformat()


def _amount(values):
    side, currency = values["Side"], values["Currency"]
    direction = str(side).strip().lower()
    note = re.match(r"^\s*(deposit|withdrawal)\s+([+-]?\d+(?:\.\d+)?)\s+([A-Z]{3,6})(?=\s|\.|$)",
                    str(values["Notes"] or ""), re.I)
    raw = values["Cashflow Amount"]
    try:
        amount = Decimal(str(raw)) if raw not in (None, "") else None
        if note:
            if note[1].lower() != direction or note[3].upper() != currency:
                return None
            stated = Decimal(note[2])
            if amount is not None and amount != stated:
                return None
            amount = stated
        if amount is None or not amount.is_finite() or amount == 0:
            return None
        if (direction == "withdrawal" and amount < 0) or (direction == "deposit" and amount > 0):
            return amount
    except (InvalidOperation, ValueError):
        pass
    return None


def plan_cashflow_identities(ws, columns, first):
    """Return row/cell corrections; original native identifiers are never rewritten."""
    required = {"Row ID", "Open Time", "Close Time", "Account", "Symbol", "Side"}
    missing = required - columns.keys()
    if missing:
        raise JournalIdentityError(f"{ws.title}: restore the required header(s) {', '.join(sorted(missing))} before importing.")
    groups = defaultdict(list)
    cash = {}
    signatures = defaultdict(list)
    values_for = ("Cashflow Amount", "Currency", "Notes", "Row Type", "Trade Number", *sorted(required))
    for number, row in enumerate(ws.iter_rows(min_row=first, values_only=True), first):
        def get(key):
            col = columns.get(key)
            return row[col-1] if col and col <= len(row) else None
        rid = str(get("Row ID") or "").strip()
        if rid.startswith("="):
            raise JournalIdentityError(f"{ws.title}, row {number}: Row ID contains a formula. Restore its literal transaction ID.")
        if rid:
            groups[rid].append(number)
        if str(get("Symbol") or "").strip().upper() != "CASHFLOW":
            continue
        v = {key:get(key) for key in values_for}
        v["Currency"] = str(v["Currency"] or "").strip().upper()
        scope = (str(v["Account"] or "").strip().upper(), _stamp(v["Open Time"]), _stamp(v["Close Time"]),
                 str(v["Side"] or "").strip().upper(), v["Currency"])
        amount = _amount(v)
        signature = (*scope, format(amount.normalize(), "f")) if amount is not None else None
        manual_id = ""
        if signature:
            manual_id = "manual_cashflow:v1:" + hashlib.sha256(json.dumps(signature).encode()).hexdigest()
            signatures[signature].append(number)
        if rid.startswith("manual_cashflow:v1:") and not signature:
            raise JournalIdentityError(f"{ws.title}, row {number}, Row ID {rid}: reconcile the signed Cashflow Amount, Notes, direction and currency.")
        cash[number] = (v, signature, scope, manual_id)
        if not rid:
            groups[""].append(number)

    changes = {}
    for rid, numbers in groups.items():
        if rid and len(numbers) == 1:
            continue
        def invalid(reason):
            label = rid or "(missing)"
            raise JournalIdentityError(f"{ws.title}, rows {', '.join(map(str,numbers))}, Row ID {label}: {reason}. "
                                       "Verify the transactions against their source and correct the copied row before retrying.")
        original = None
        if rid:
            legacy = re.fullmatch(r"cashflow:([^:]+):(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d):\d+", rid)
            if not all(n in cash for n in numbers) or not (legacy or rid.startswith("manual_cashflow:v1:")):
                invalid("duplicate native or unrecognized identity")
            owners = []
            for n in numbers:
                _, _, scope, generated = cash[n]
                if (legacy and (legacy[1].upper(), legacy[2], legacy[2]) == scope[:3]) or rid == generated:
                    owners.append(n)
            if len(owners) != 1:
                invalid("the original transaction cannot be distinguished from the copy")
            original = owners[0]
        for n in numbers:
            if n == original:
                continue
            v, signature, scope, new_id = cash[n]
            if any(isinstance(x,str) and x.startswith("=") for x in v.values()):
                invalid(f"row {n} contains a formula in a cashflow identity field; verify literal transaction particulars")
            if (not signature or not all(scope) or scope[1] != scope[2] or
                    not re.fullmatch(r"[A-Z]{3,6}", scope[4]) or
                    str(v["Row Type"] or "").strip().lower() not in ("", "cashflow") or v["Trade Number"]):
                invalid(f"row {n} requires a consistent cashflow account, date, direction, signed amount and currency")
            if len(signatures[signature]) != 1 or new_id in groups:
                invalid(f"row {n} has the same financial identity as another transaction (rows {signatures[signature]})")
            changes[n] = {"Row ID":new_id}
            if v["Cashflow Amount"] in (None, ""):
                if "Cashflow Amount" not in columns:
                    invalid("restore the Cashflow Amount header")
                changes[n]["Cashflow Amount"] = float(signature[-1])
    return changes


def reconciled_cashflow_balances(rows, saved_balances, projected_balances):
    """Identify a saved trade balance exactly bridged by one subsequent manual cashflow."""
    def label(row):
        return str(row.get("account_label") or row.get("account") or "").strip().upper()

    def decimal(row, field):
        try:
            number = Decimal(str(row.get(field)))
            return number if number.is_finite() else None
        except InvalidOperation:
            return None

    for projected in projected_balances:
        if projected.get("balance_source") != "cashflow_anchor_plus_trades":
            continue
        account = label(projected)
        candidates = [r for r in saved_balances if label(r) == account]
        if len(candidates) != 1 or sum(label(r)==account for r in projected_balances) != 1:
            continue
        previous, = candidates
        if previous.get("balance_source") != "authoritative_trade_balance":
            continue
        same_account = [r for r in rows if label(r)==account and r.get("row_type") in {"trade","cashflow"}]
        prior_time = _stamp(previous.get("timeline_as_of"))
        if not prior_time or not same_account:
            continue
        times = [_stamp(r.get("close_time") or r.get("open_time")) for r in same_account]
        if not all(times):
            continue
        prior = [r for r,t in zip(same_account,times) if t==prior_time]
        later = [r for r,t in zip(same_account,times) if t>prior_time]
        if len(prior)!=1 or prior[0]["row_type"]!="trade" or len(later)!=1:
            continue
        event, = later
        if (event["row_type"]!="cashflow" or not str(event.get("id")).startswith("manual_cashflow:v1:")
                or _stamp(event.get("close_time"))!=_stamp(projected.get("as_of"))
                or not event.get("currency") or not (previous.get("currency")==event["currency"]==projected.get("currency"))):
            continue
        start = decimal(previous,"balance")
        amount = decimal(event,"cashflow_amount")
        end = decimal(event,"cashflow_new_balance")
        if (start is not None and start==decimal(prior[0],"balance_after_trade") and amount is not None
                and start+amount==end==decimal(projected,"balance") and end==decimal(event,"balance_after_trade")):
            yield projected
