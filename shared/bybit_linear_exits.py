"""Durable intents for new, exclusively owned Bybit linear entries.

Never submit an entry here. The only automatic write after entry is an exact
reduce-only limit create or a quantity amendment against its proven ID.
"""
from contextlib import contextmanager
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
import hashlib
import json
from pathlib import Path
import sqlite3
import time
from uuid import uuid4

from shared.bybit_order_expiry import BybitTransport, ExecutionScope, credential_scope

DATABASE = Path(__file__).resolve().parents[1] / "render/data/linear_exits.sqlite3"
ACTIVE = {"New", "PartiallyFilled"}
DONE = {"Filled", "PartiallyFilledCanceled", "Cancelled", "Rejected", "Deactivated"}
READY = "SL & TP confirmed — LTT can be closed for this trade only"
WAIT = "Establishing target"
PENDING = "Pending entry"
RETRY = "Retrying"
HELP = "Action required"


def number(raw):
    value = Decimal(str(raw))
    if not value.is_finite() or value < 0:
        raise ValueError("Invalid Bybit quantity/price")
    return value


def exact(value):
    return format(value, "f")


class Unsafe(Exception):
    """A contradiction, never a reason to submit again."""


def require(ok, message):
    if not ok:
        raise Unsafe(message)


class ExitTransport(BybitTransport):
    """Reuse scoped credentials and signing, not the expiry worker's cancel API."""

    def _operation(self, method, path, params):
        allowed = {"/v5/order/realtime", "/v5/order/history", "/v5/position/list", "/v5/execution/list"}
        if params.get("category") == "linear" and params.get("symbol"):
            if method == "GET" and path in allowed:
                return "exit_read"
            if method == "POST" and path in {"/v5/order/create", "/v5/order/amend"}:
                return "exit_write"
        raise Unsafe("Unsupported exit operation")

    def read(self, resource, symbol, **params):
        return self._request("GET", "/v5/"+resource, dict(category="linear", symbol=symbol, **params))

    def send(self, action, body):
        return self._request("POST", "/v5/order/"+action, dict(category="linear", **body))


def rows(client, resource, symbol, **kwargs):
    response = client.read(resource, symbol, **kwargs)
    if not isinstance(response.get("list"), list) or (response.get("nextPageCursor") and resource!="execution/list" and not kwargs.get("orderLinkId") and len(response["list"]) >= int(kwargs.get("limit",20))):
        raise RuntimeError("Incomplete read")
    return response["list"]


def lookup(client, symbol, link):
    for path in ("order/realtime", "order/history"):
        found = rows(client, path, symbol, orderLinkId=link)
        if found:
            require(len(found)==1 and found[0].get("orderLinkId")==link and
                    found[0].get("symbol")==symbol and found[0].get("orderId"), "Order identity conflict")
            return found[0]
    return None


def position(client, symbol, idx):
    found = [p for p in rows(client, "position/list", symbol)
             if p["symbol"] == symbol and int(p["positionIdx"]) == idx and number(p["size"])]
    require(len(found)<=1, "Ambiguous position")
    return found[0] if found else None


def exclusive(client, symbol, idx):
    if position(client, symbol, idx):
        raise ValueError("Independent protection requires a flat entry leg; existing positions are untouched.")
    for kind in ("Order", "StopOrder"):
        if any(int(o["positionIdx"]) == idx for o in rows(client, "order/realtime", symbol, orderFilter=kind, limit="50")):
            raise ValueError("Existing orders on this leg; no entry submitted.")


def prepare(body, target, stop):
    """Mutate only a not-yet-submitted linear entry."""
    if not number(stop) or not number(target) or not number(body["qty"]):
        raise ValueError("An exact stop, target and positive quantity are required")
    if body.get("reduceOnly") or body.get("closeOnTrigger") or body["category"] != "linear":
        raise ValueError("Expected a new linear entry")
    body.setdefault("orderLinkId",uuid4().hex)
    body.pop("tpTriggerBy",None)
    body.pop("takeProfit",None)
    body.pop("tpOrderType",None)
    body.update(stopLoss=str(stop), tpslMode="Full", slOrderType="Market")


class ExitBook:
    def __init__(self, path=DATABASE, *, clock=time.time):
        self.path, self.clock = Path(path), clock

    @contextmanager
    def connection(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        try:
            db.execute("CREATE TABLE IF NOT EXISTS exits (id TEXT PRIMARY KEY, leg TEXT UNIQUE, record TEXT NOT NULL, lease TEXT, until REAL DEFAULT 0)")
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        finally:
            db.close()

    def register(self, scope, entry, target, tick, *, offset=None, owner="Calculator"):
        link = entry["orderLinkId"]
        idx = int(entry["positionIdx"])
        symbol = entry["symbol"]
        grid, price = number(tick), number(target)
        if not grid or not price or price%grid or number(entry["stopLoss"])%grid or not link or len(link)>36:
            raise ValueError("Invalid broker price grid or entry identity")
        key = scope.fingerprint+":"+link
        leg = scope.fingerprint+":"+symbol+":"+str(idx)
        now = self.clock()
        record = dict(key=key, leg=leg, scope=vars(scope), instrument=symbol, idx=idx, side=entry["side"],
                      entry=link, oid="", limit="lt"+hashlib.sha256(key.encode()).hexdigest()[:32],
                      target=exact(price), stop=entry["stopLoss"], grid=exact(grid),
                      offset=str(offset) if offset is not None else None, qty=str(entry["qty"]),
                      status=PENDING, note="Awaiting exact entry confirmation", owner=owner,
                      started=now, next=now, attempts=0, verified=0, terminal=False)
        with self.connection() as db:
            if db.execute("SELECT id FROM exits WHERE id=? OR leg=?", (key,leg)).fetchone():
                raise ValueError("Existing entry or unresolved protected leg; reconcile before submitting")
            db.execute("INSERT INTO exits(id,leg,record) VALUES(?,?,?)",(key,leg,json.dumps(record)))
        return key

    def owns_entry(self, mode, symbol, link):
        # Include terminal records. A very fast close must not revive legacy TP code.
        if not self.path.is_file():
            return False
        with self.connection() as db:
            for row in db.execute("SELECT record FROM exits WHERE substr(id,-length(?)-1)=?",(link,":"+link)):
                record=json.loads(row[0])
                if record["scope"]["mode"]==mode and record["instrument"]==symbol and record["owner"]=="Bounce":
                    return True
            return False

    def all(self):
        if not self.path.is_file():
            return []
        with self.connection() as db:
            return [json.loads(row[0]) for row in db.execute("SELECT record FROM exits WHERE leg IS NOT NULL")]

    def update(self, key, **changes):
        with self.connection() as db:
            raw = db.execute("SELECT record,lease FROM exits WHERE id=? AND leg IS NOT NULL",(key,)).fetchone()
            if not raw or raw[1]:
                raise ValueError("Exit ownership busy or no longer current")
            record=json.loads(raw[0])
            require(not changes.get("amending") or (not record.get("amending") and not record.get("edit")
                    and record["status"]==PENDING), "Another amendment is unresolved")
            if changes.get("oid") and record["oid"] and record["oid"]!=changes["oid"]:
                raise ValueError("Entry ID conflict")
            record.update(changes, next=self.clock())
            db.execute("UPDATE exits SET record=?,leg=? WHERE id=?",
                       (json.dumps(record),None if record.get("closed") else record["leg"],key))

    def reconcile(self, key, broker=None, *, observe=False):
        token = uuid4().hex
        with self.connection() as db:
            now=self.clock()
            row=db.execute("SELECT record FROM exits WHERE id=? AND leg IS NOT NULL AND until<=?",(key,now)).fetchone()
            if not row:
                return
            r=json.loads(row[0])
            # Late exact amendment evidence is recoverable by observation only.
            late = observe and r.get("edit") and r.get("note")=="Amendment ambiguous; no replay"
            if (r["status"]==HELP and not late) or (r["status"]==READY and not observe) or (now<r["next"] and not observe):
                return
            if observe and r.get("edit") and not r.get("handover_at"):
                # A fresh broker read may already contain a fill. Complete setup on that read.
                observe=False
            db.execute("UPDATE exits SET lease=?,until=? WHERE id=?",(token,now+120,key))

        def persist(final=False):
            with self.connection() as db:
                # A definite rejection can arrive during a slow broker read. Never
                # overwrite it with the worker's pre-POST snapshot.
                if r.get("edit") and not r["edit"].get("rejected"):
                    saved=db.execute("SELECT record FROM exits WHERE id=? AND lease=?",(key,token)).fetchone()
                    latest=json.loads(saved[0]).get("edit") if saved else None
                    if latest and latest.get("op")==r["edit"]["op"] and latest.get("rejected"):
                        r.update(edit=latest,status=WAIT,next=self.clock(),note="Confirming unchanged prices")
                        if not final:
                            raise RuntimeError("Rejected edit awaiting original readback")
                remaining = 0 if final else self.clock()+120
                changed=db.execute("UPDATE exits SET record=?,leg=?,lease=?,until=? WHERE id=? AND lease=?",
                    (json.dumps(r), None if r.get("closed") else r["leg"], None if final else token, remaining,key,token))
                require(changed.rowcount==1, "Worker lease lost")

        def status(label, note, delay):
            r.update(status=label,note=note,verified=self.clock(),next=self.clock()+delay)
        client=None
        try:
            client=broker or ExitTransport(ExecutionScope(**r["scope"]))
            require(vars(client.scope)==r["scope"],"Credentials changed")
            self._step(r,client,status,persist,observe or bool(r.get("handover_at")))
        except Unsafe as exc:
            status(HELP,str(exc),0)
        except Exception as exc:
            r["attempts"]+=1
            status(RETRY, "Check Bybit connectivity and SL: "+type(exc).__name__, min(30, 2**min(r["attempts"]-1,5)))
        finally:
            try:
                persist(True)
            finally:
                if broker is None and client:
                    client.client.close()

    def _step(self,r,api,status,persist,observe):
        symbol,idx,side=r["instrument"],r["idx"],r["side"]
        close_side="Sell" if side=="Buy" else "Buy"
        opening=lookup(api,symbol,r["entry"])
        if not opening and r.get("handover_at") and r.get("terminal"):
            # Terminal opening history may age out. Only observe already handed-over exits.
            opening=dict(orderId=r["oid"],side=side,positionIdx=idx,qty=r["qty"],cumExecQty=r["opened"],orderStatus="Filled")
        if not opening:
            if self.clock()-r["started"]>90:
                raise Unsafe("Entry acknowledgment unresolved; check exact entry, do not resubmit")
            raise RuntimeError("Waiting for entry history")
        proposal = r.get("amending")
        if proposal:
            if (number(opening.get("triggerPrice") or 0)==number(proposal["trigger"]) and
                    number(opening.get("qty"))==number(proposal["qty"]) and
                    number(opening.get("stopLoss") or 0)==number(proposal["stop"])):
                r.update(stop=proposal["stop"],target=proposal["target"],qty=proposal["qty"])
                r.pop("amending")
            else:
                require(self.clock()-proposal["at"]<20,"Bounce amendment uncertain; inspect entry and SL")
                raise RuntimeError("Waiting for Bounce amendment readback")
        require((not r["oid"] or opening["orderId"]==r["oid"]) and opening["side"]==side
                and int(opening["positionIdx"])==idx and not opening.get("reduceOnly")
                and number(opening["qty"])==number(r["qty"]), "Entry ownership or size changed")
        r["oid"]=opening["orderId"]
        filled=number(opening["cumExecQty"])
        final=opening["orderStatus"] in DONE
        require(filled>=number(r.get("opened",0)) and filled<=number(r["qty"]),"Inconsistent cumulative entry")
        r["opened"]=exact(filled)
        edit=r.get("edit")
        if edit and edit.get("rejected") and not edit["position"]:
            require(number(opening.get("price") or 0)==number(edit["prior_entry"]) and
                    number(opening.get("stopLoss") or 0)==number(r["stop"]),
                    "Original pending levels changed after rejection")
            r.pop("edit")
        if not filled:
            if r.get("edit"):
                require(not r["edit"]["position"],"Unexpected remaining entry")
                if (number(opening.get("stopLoss") or 0)!=number(r["edit"]["stop"]) or
                    number(opening.get("price") or 0)!=number(r["edit"]["entry"])):
                    require(self.clock()-r["edit"]["at"]<=20,"Entry amendment uncertain")
                    raise RuntimeError("Awaiting entry amendment")
                r.update(stop=r["edit"]["stop"],target=r["edit"]["target"],offset=None)
                r.pop("edit")
            if not final:
                require(opening["orderStatus"] in {"New","Untriggered","Triggered"} and
                        number(opening.get("stopLoss") or 0)==number(r["stop"]) and
                        not number(opening.get("takeProfit") or 0),"Pending entry SL or TP differs")
            r["attempts"]=0
            require(not r.get("fill_at"),"Entry fill ledger changed")
            r["closed"]=final
            status(PENDING,"No entry fills yet",1)
            return
        if r.get("handover_at") and not final:
            raise Unsafe("Original entry no longer terminal")
        if not r.get("fill_at"):
            r["fill_at"]=self.clock()
            persist()
        r["terminal"]=final
        if r.get("edit") and not r["edit"]["position"]:
            if number(opening["stopLoss"])==number(r["edit"]["stop"]) and number(opening["price"])==number(r["edit"]["entry"]):
                r.update(stop=r["edit"]["stop"],target=r["edit"]["target"],offset=None)
                r.pop("edit")
            else:
                raise Unsafe("Entry filled during unconfirmed price edit; inspect exact SL")
        target=lookup(api,symbol,r["limit"]) if r.get("sent") else None
        executed=Decimal(0)
        if target:
            require(target["side"]==close_side and int(target["positionIdx"])==idx and
                    target["orderType"]=="Limit" and target["timeInForce"]=="GTC" and
                    target["reduceOnly"] is True and not number(target.get("triggerPrice") or 0) and
                    (not r.get("target_id") or r["target_id"]==target["orderId"]), "Wrong target identity or exit semantics")
            r["target_id"]=target["orderId"]
            executed=number(target["cumExecQty"])
        net=filled-executed
        pos=position(api,symbol,idx)
        if not pos:
            if r.get("position_seen"):
                r.setdefault("flat_at",self.clock())
            if not final:
                raise Unsafe("Position flat with unfinished entry; check residual entry")
            if target and target["orderStatus"] not in DONE:
                require(self.clock()-r.setdefault("flat_at",self.clock())<30,
                        "Residual target after closure; verify cancellation before re-entry")
                status(RETRY,"Waiting for automatic reduce-only cancellation; do not re-enter",1)
                return
            if r.get("sent") and not target and not r.get("handover_at"):
                require(self.clock()-r.setdefault("unresolved_flat",self.clock())<60,
                        "No exact target outcome after close; inspect before re-entry")
                raise RuntimeError("Unresolved target after close")
            if not r.get("position_seen") and net>0:
                require(self.clock()-r["fill_at"]<30,"No matching exposure after fill; check SL and broker history")
                raise RuntimeError("Awaiting position or close evidence")
            r["closed"]=True
            return
        require(not r.get("flat_at") and pos["side"]==side and net>0, "Original exposure ended or reversed")
        if number(pos["size"])!=net:
            if self.clock()-r.setdefault("mismatch",self.clock())>=10:
                raise Unsafe("Remaining size not explained by owned fills")
            raise RuntimeError("Waiting for matching partial quantity")
        r.pop("mismatch",None)
        if r.get("edit"):
            edit=r["edit"]
            if (edit.get("rejected") and target and number(target["price"])==number(r["target"])
                    and number(pos["stopLoss"])==number(r["stop"])):
                edit.update(stop=r["stop"],target=r["target"])
            if not target or (number(target["price"])!=number(edit["target"]) or number(pos["stopLoss"])!=number(edit["stop"])):
                require(self.clock()-edit["at"]<30,"Amendment ambiguous; no replay")
                raise RuntimeError("Amendment readback pending")
            r.update(stop=edit["stop"],target=edit["target"],offset=None,editing=True)
            r.pop("edit")
        if not number(pos.get("stopLoss") or 0) and not r.get("position_seen"):
            require(self.clock()-r["fill_at"]<10,"No market stop readback; inspect exposure immediately")
            raise RuntimeError("Waiting for the exchange SL")
        require(pos.get("positionStatus")=="Normal" and not number(pos.get("takeProfit") or 0)
                and pos.get("tpslMode")=="Full" and number(pos["stopLoss"])==number(r["stop"]),
                "Full SL missing, changed or conflicting protection")
        r["position_seen"]=True
        if not r.get("sent") and r.get("offset") is not None:
            price=number(pos["avgPrice"])+Decimal(r["offset"])
            step=number(r["grid"])
            r["target"]=exact((price/step).to_integral_value(rounding=ROUND_CEILING if side=="Buy" else ROUND_FLOOR)*step)
        price=number(r["target"])
        require(price>0 and (price-number(pos["avgPrice"]))*(1 if side=="Buy" else -1)>0,
                "Original target is no longer profitable; check the position")
        active=rows(api,"order/realtime",symbol,orderFilter="Order",limit="50")
        leg=[x for x in active if int(x["positionIdx"])==idx and x["orderId"]!=r["oid"]]
        require(all(x.get("orderLinkId")==r["limit"] for x in leg) and len(leg)<=1,"Unrelated or duplicate orders on position leg")
        if target and target["orderStatus"] in DONE:
            raise Unsafe("Target ended with open exposure; no replacement")
        if bool(target)!=bool(leg):
            raise RuntimeError("Awaiting coherent order snapshot")
        if target:
            require(target["orderStatus"] in ACTIVE and leg[0]["orderId"]==target["orderId"] and
                    number(target["price"])==price and number(leg[0]["price"])==price,
                    "Unexpected target state or changed price")
            require(leg[0]["reduceOnly"] is True and leg[0]["side"]==close_side and
                    leg[0]["orderType"]=="Limit" and leg[0]["timeInForce"]=="GTC" and
                    leg[0]["orderStatus"] in ACTIVE and number(leg[0]["cumExecQty"])==executed,
                    "Exit changed during reconciliation")
            if r.get("handover_at") and str(pos["seq"])!=r.get("seq"):
                require(executed>number(r.get("out",0)) or r.get("editing"),
                        "Position sequence changed without a target fill; verify ownership")
            if number(target["leavesQty"])==net and number(leg[0]["leavesQty"])==net:
                # Coverage includes a broker-held Full stop for this exact leg.
                stops=rows(api,"order/realtime",symbol,orderFilter="StopOrder",limit="50")
                native=[o for o in stops if int(o["positionIdx"])==idx and o.get("orderId")!=r["oid"]]
                if not native and self.clock()-r.setdefault("sl_read",self.clock())<15:
                    raise RuntimeError("Waiting for native stop evidence")
                require(len(native)==1 and native[0]["stopOrderType"]=="StopLoss"
                        and native[0]["side"]==close_side and native[0]["orderType"]=="Market"
                        and native[0]["orderStatus"]=="Untriggered" and number(native[0]["triggerPrice"])==number(r["stop"])
                        and number(native[0]["qty"])==net, "Confirm full market SL coverage at Bybit")
                require(str(pos["seq"]) not in ("","None","-1"),"No broker sequence")
                latest=position(api,symbol,idx)
                if not latest or any(latest.get(k)!=pos.get(k) for k in ("side","seq","size","stopLoss","takeProfit","createdTime")):
                    raise RuntimeError("Position changing during handover")
                r.pop("sl_read",None)
                r.pop("readback",None)
                r.pop("editing",None)
                # Preserve this native exit identity for closed-PnL imports.
                r["stop_id"] = native[0].get("orderId")
                r.update(out=exact(executed),writes=0,attempts=0,covered=exact(net),seq=str(pos["seq"]))
                r.setdefault("confirmed_at",self.clock())
                if final:
                    r.setdefault("handover_at",self.clock())
                status(READY if final else WAIT, "Entry still filling" if not final else "Broker SL and reduce-only limit verified",5 if final else .5)
                return
        if r.get("target_id") and not target:
            require(self.clock()-r["sent"]<60,"Target lost; do not recreate")
            raise RuntimeError("Waiting for acknowledged target")
        if observe:
            require(self.clock()-r.setdefault("readback",self.clock())<20,"Unconfirmed target coverage; inspect broker")
            raise RuntimeError("Exit coverage awaiting readback")
        # Fence a same-side re-entry even if its quantity and stop are identical.
        trades=rows(api,"execution/list",symbol,limit="100")
        ids=set()
        total=Decimal(0)
        matched=False
        for fill in trades:
            if fill.get("execType")=="Funding":
                continue
            if fill.get("orderId") not in {r["oid"],r.get("target_id") or "-"}:
                break
            require(fill["symbol"]==symbol and fill["execId"] not in ids and fill["execType"]=="Trade","Ambiguous fill identity")
            ids.add(fill["execId"])
            matched |= str(fill["seq"])==str(pos["seq"]) and str(pos["seq"])!="-1"
            if fill["orderId"]==r["oid"]:
                require(fill["side"]==side and number(fill["closedSize"])==0,"Entry was not opening exposure")
                total+=number(fill["execQty"])
        if total!=filled or not matched:
            require(self.clock()-r.setdefault("unproven",self.clock())<=10,"Execution chain not uniquely owned")
            raise RuntimeError("Execution proof incomplete")
        r.pop("unproven",None)
        fresh=position(api,symbol,idx)
        if not fresh or any(fresh.get(k)!=pos.get(k) for k in ("side","seq","size","stopLoss","avgPrice","createdTime")):
            raise RuntimeError("Recheck changing position before writing")
        body=dict(symbol=symbol,price=r["target"],qty=exact(net+executed),orderLinkId=r["limit"])
        if target:
            body["orderId"]=target["orderId"]
            body.pop("price")  # Additional entry quantity only, preserve the exact resting price.
        else:
            body.update(positionIdx=idx,side=close_side,orderType="Limit",timeInForce="GTC",reduceOnly=True)
        r.setdefault("sent",self.clock())
        status(WAIT,"Checking broker acknowledgement",.25)
        persist()
        if r.get("writes",0)>=8:
            raise Unsafe("Automatic write attempts exhausted; inspect original order and SL at Bybit")
        r["writes"]=r.get("writes",0)+1
        persist()
        result=api.send("amend" if target else "create",body)
        if not result.get("orderId") or result.get("orderLinkId")!=r["limit"]:
            raise RuntimeError("Ambiguous acknowledgement")
        require(not r.get("target_id") or r["target_id"]==result["orderId"],"Unexpected amendment identity")
        r["target_id"]=result["orderId"]
        r["attempts"]+=1


def scope_for(mode):
    from bybit_credentials import resolve_bybit_credentials_for
    account, key, secret, base, profile = resolve_bybit_credentials_for(mode)
    return credential_scope(account, base, key, secret, profile)


def stage_entry(book,scope,body,*,grid,owner,offset=None):
    """Check the account before POST; nothing that was already open is adopted."""
    if not body.get("takeProfit") or not body.get("stopLoss"):
        raise ValueError("Both stop and target are required")
    for old in book.all():
        if (old["scope"]==vars(scope) and old["instrument"]==body["symbol"]
                and old["idx"]==int(body["positionIdx"]) and old["status"]==READY):
            book.reconcile(old["key"], observe=True)
    api=ExitTransport(scope)
    try:
        exclusive(api,body["symbol"],int(body["positionIdx"]))
    finally:
        api.client.close()
    target=body["takeProfit"]
    prepare(body,target,body["stopLoss"])
    return book.register(scope,body,target,grid,owner=owner,offset=offset)


def correlate(book, row):
    if row.get("broker")!="Bybit" or row.get("category")!="linear":
        return None
    raw=row.get("_price_broker") or {}
    for r in book:
        if r["instrument"]!=row.get("instrument") or r["scope"]["mode"]!=row.get("account"):
            continue
        if row.get("type")=="Position":
            if str(row.get("position_idx"))==str(r["idx"]) and row.get("side")==r["side"]:
                return r
        elif (row.get("id") in (r["oid"],r.get("target_id")) and row.get("id")) or raw.get("orderLinkId") in (r["entry"],r["limit"]):
            return r
    return None


def display(record,row,now):
    label, note=record["status"],record["note"]
    stamp=record["verified"] or record["started"]
    if label!=HELP and (now-stamp>max(15,record["next"]-stamp+8) or now<stamp or
            row.get("source_stale") or row.get("exit_source_failed") or
            (row.get("source_pending") and row.get("source_stale") is not False)):
        return HELP+" — stale broker evidence; check Bybit"
    if row.get("type")=="Order" and label==READY and row.get("id")==record.get("target_id"):
        raw=row.get("_price_broker") or {}
        close_side = "Sell" if record["side"] == "Buy" else "Buy"
        if (raw.get("orderId")!=record["target_id"] or raw.get("reduceOnly") is not True or
                raw.get("side")!=close_side or raw.get("orderType")!="Limit" or raw.get("timeInForce")!="GTC" or
                number(raw.get("triggerPrice") or 0) or str(raw.get("positionIdx"))!=str(record["idx"]) or
                raw.get("orderStatus") not in ACTIVE or number(raw.get("price") or 0)!=number(record["target"]) or
                number(raw.get("leavesQty") or 0)!=number(record["covered"])):
            return HELP+" - target changed; verifying"
    if row.get("type")=="Position" and label==READY:
        raw=row.get("_price_broker") or {}
        if (number(raw.get("takeProfit") or 0) or raw.get("side")!=record["side"] or str(raw.get("seq"))!=record.get("seq") or
                number(raw.get("size") or 0)!=number(record["covered"]) or
                number(raw.get("stopLoss") or 0)!=number(record["stop"])):
            return HELP+" — position changed; reconciling"
    if label==READY and row.get("type")=="Order" and row.get("id")!=record.get("target_id"):
        return WAIT+" — entry snapshot pending refresh"
    return label if label==READY else label+" — "+note

def for_account(records,row):
    owned=correlate(records,row)
    if owned and owned["scope"]!=vars(scope_for(row["account"])):
        raise Unsafe("Bybit profile or account changed")
    return owned


def snapshot(record, raw, position, *, verify=True):
    """Expose the separate broker level only after exact ownership checks."""
    if position:
        require(str(raw["seq"])==record["seq"] and number(raw["size"])==number(record["covered"])
                and raw["side"]==record["side"] and not number(raw.get("takeProfit") or 0),
                "Position has changed; reload both exits")
    else:
        require(raw["orderId"]==record["oid"] and raw["orderLinkId"]==record["entry"]
                and not number(raw.get("cumExecQty") or 0) and raw["orderStatus"]=="New"
                and number(raw["qty"])==number(record["qty"]) and not number(raw.get("takeProfit") or 0),
                "Pending entry no longer intact")
    return dict(raw,takeProfit=record["target"])


def check_limit(record, order):
    """The exact independent closing order, including any partial execution."""
    require(order["symbol"] == record["instrument"] and order["orderId"] == record["target_id"]
            and order["orderLinkId"] == record["limit"] and order["reduceOnly"] is True
            and order["side"] == ("Sell" if record["side"]=="Buy" else "Buy")
            and int(order["positionIdx"]) == record["idx"] and order["orderType"] == "Limit"
            and order["timeInForce"] == "GTC" and order["orderStatus"] in ACTIVE
            and not number(order.get("triggerPrice") or 0)
            and number(order["leavesQty"]) == number(record["covered"]) > 0
            and number(order["price"]) == number(record["target"]),
            "Limit identity, price or coverage changed")


def assert_leg(client, r, position_row, raw):
    require(vars(client.scope)==r["scope"],"Wrong execution profile")
    if not position_row:
        entry=lookup(client,r["instrument"],r["entry"])
        require(entry and not number(entry["cumExecQty"]) and entry["orderId"]==r["oid"]
                and entry["orderStatus"]=="New" and not position(client,r["instrument"],r["idx"]),
                "Entry fill or amendment in progress")
        return
    pos=position(client,r["instrument"],r["idx"])
    order=lookup(client,r["instrument"],r["limit"])
    require(order, "Cannot find owned limit")
    check_limit(r, order)
    require(pos and str(pos["seq"])==r["seq"]==str(raw["seq"]) and pos["side"]==r["side"]
            and number(pos["size"])==number(r["covered"]) and number(pos["stopLoss"])==number(r["stop"])
            and pos.get("tpslMode")=="Full" and not number(pos.get("takeProfit") or 0),"Exit ownership or coverage changed")


def rejected_edit(book, key, op):
    # No replay. Release only this reservation after observing the original levels.
    with book.connection() as db:
        row=db.execute("SELECT record,lease FROM exits WHERE id=? AND leg IS NOT NULL",(key,)).fetchone()
        if not row:
            return
        current=json.loads(row[0])
        edit=current.get("edit") or {}
        if edit.get("op")!=op:
            return
        edit["rejected"]=True
        current.update(next=book.clock(),status=WAIT,note="Checking original levels after rejection")
        db.execute("UPDATE exits SET record=? WHERE id=?",(json.dumps(current),key))


def edit_intent(book,key,raw,field,prospective,op):
    current=next((x for x in book.all() if x["key"]==key),None)
    require(current and current["status"] in {PENDING,READY} and not current.get("edit") and not current.get("amending"),
            "Exit setup or another amendment is pending")
    is_pos=current["status"]==READY
    api=ExitTransport(ExecutionScope(**current["scope"]))
    try:
        assert_leg(api,current,is_pos,raw)
    finally:
        api.client.close()
    require(number(prospective["stop_loss"])>0 and number(prospective["take_profit"])>0,"Keep both exits")
    edit=dict(at=book.clock(),op=op,prior_entry=raw.get("price"),stop=prospective["stop_loss"],target=prospective["take_profit"],
              entry=prospective["entry"],position=is_pos)
    with book.connection() as db:
        record,lease=db.execute("SELECT record,lease FROM exits WHERE id=? AND leg IS NOT NULL",(key,)).fetchone()
        require(not lease and json.loads(record)==current,"Exit verification in progress, refresh")
        current.update(edit=edit,status=WAIT,note="Amendment awaiting readback",next=book.clock()+10)
        db.execute("UPDATE exits SET record=? WHERE id=?",(json.dumps(current),key))
    return current
