"""Calculator-compatible particulars on the canonical Bounce session."""
from decimal import Decimal, InvalidOperation
import json
import math
import re

ANNOTATIONS = frozenset({"timeframe", "is_test_trade", "setup", "pattern", "ema", "vwap", "aths_atls", "round_number"})
PRICES = {"planned_entry_price", "planned_stop_price", "planned_target_price"}
NUMBERS = PRICES | {"stop_loss_ticks", "take_profit_ticks", "risk_value", "risk_reward"}
DESCRIPTIVE = ANNOTATIONS | NUMBERS | {"risk_mode", "target_mode"}
INTERVALS = {"1": "1MIN", "3": "3MIN", "5": "5MIN", "15": "15MIN", "30": "30MIN", "60": "1H", "240": "4H",
             "D": "1D", "W": "1W", "M": "1MO"}


def launch_settings(config, instrument):
    qty = config.get("default_qty")
    if config.get("market") != "fx":
        try:
            quantities = json.loads(config.get("qty_map") or "{}")
            qty = {key.upper(): str(value) for key, value in quantities.items()}.get(instrument.upper(), qty)
        except (AttributeError, ValueError):
            pass
    mode = config.get("risk_mode")
    value = {"percent": config.get("risk_pct"), "fixed_aud": config.get("risk_aud"), "fixed_qty": qty}.get(mode)
    return dict(ema_len=config.get("ema_len"), vwap_anchor=config.get("vwap_anchor"), risk_mode=mode,
                risk_value=value, sl_ticks=config.get("sl_ticks"), rr_ratio=config.get("rr_ratio"),
                default_qty=qty, trigger_by=config.get("trigger_by"), min_amend_ticks=config.get("min_amend_ticks"))


def positive(value):
    try:
        n = Decimal(str(value))
        return n if n.is_finite() and n > 0 else None
    except (ValueError, InvalidOperation):
        return None


def legacy_settings(session, log_dir):
    """Read the immutable launch header and fill protection only from the exact worker's log."""
    sid = session.get("id", "")
    if session.get("broker") != "bybit" or not re.fullmatch(r"bb-[a-f0-9]{12}", sid):
        return {}
    try:
        with (log_dir / (sid + ".log")).open("rb") as stream:
            header = [stream.readline(1024).decode("ascii", "replace").strip() for _ in range(5)]
            stream.seek(max(0, stream.seek(0, 2) - 16384))
            tail = stream.read(16384).decode("utf-8", "replace").splitlines()
    except OSError:
        return {}
    fields = dict(re.findall(r"(\w+)=(\S+)", " ".join(header)))
    if (fields.get("SESSION_ID") != sid or fields.get("MODE") != session.get("account")
            or fields.get("CATEGORY") != session.get("category") or fields.get("SIDE") != session.get("side")
            or fields.get("INTERVAL") != session.get("interval")
            or header[1] != f"SYMBOLS={[session['instrument']]}" or header[2] != f"STRATEGIES={[session['strategy']]}"):
        return {}
    settings = dict(ema_len=fields.get("EMA_LEN"), sl_ticks=fields.get("SL_TICKS"), rr_ratio=fields.get("RR_RATIO"),
                    risk_mode=fields.get("RISK_MODE"), risk_value=fields.get("RISK_PCT") if fields.get("RISK_MODE")=="percent" else None)
    info = {"launch_settings": settings}
    # The older worker inspected a symbol position. Require the later exact ID/link
    # verification, plus the journal's actual opening price, before using its fill basis.
    from shared.bounce_control import legacy_terminal
    verified = legacy_terminal(session, log_dir) if session.get("verified_order_link_id") else None
    if verified and verified["link"] == session["verified_order_link_id"] and session.get("stop_status") == "filled":
        terminal = f"[ONE_SHOT_TERMINAL] broker=bybit instrument={session['instrument']} session={sid} order={session.get('order_id')} state=triggered"
        fills = [s for s in tail if s.startswith(f"[TP/SL] {session['instrument']} set from fill ")]
        if tail and tail[-1] == terminal and len(fills) == 1:
            m = re.search(r"entry=(\S+) tp=(\S+) sl=(\S+) \(tick=([^()]+)\)$", fills[0])
            if m and all(positive(v) for v in m.groups()):
                basis = dict(zip(("entry","target","stop","tick"), m.groups()))
                create = [line for line in tail if line.startswith(f"[CREATE] {session['instrument']} {verified['link']} ")]
                if len(create) == 1:
                    initial = re.search(r"\btrigger=(\S+)", create[0])
                    if initial and positive(initial[1]):
                        info["first_entry_plan"] = {"entry": initial[1]}
                    qty = re.search(r"\bqty=(\S+)$", create[0])
                    if qty and positive(qty[1]):
                        basis["requested_qty"] = qty[1]
                info["fill_protection"] = basis
    return info


def particulars(session):
    config = session.get("launch_settings") or {}
    step = session.get("entry_plan") or {}
    settings = session.get("worker_settings") or {}
    if step and session.get("status") in {"triggered", "filled"}:
        settings = step.get("risk_settings") or {}
    rr = settings.get("risk_reward", config.get("rr_ratio"))
    ctx = dict(timeframe=INTERVALS.get(str(session.get("interval"))),
               order_type="market" if session.get("broker")=="bybit" else "limit" if session.get("strategy")=="ema" else step.get("order_type"),
               risk_mode=config.get("risk_mode"), risk_value=settings.get("risk_value", config.get("risk_value")),
               stop_loss_ticks=settings.get("stop_loss_ticks", config.get("sl_ticks")), risk_reward=rr, target_mode="rr" if positive(rr) else None,
               is_test_trade=session.get("is_test_trade"), asset="crypto" if session.get("broker")=="bybit" else "fx")
    if session.get("strategy") == "ema":
        ctx["ema"] = config.get("ema_len")
    elif session.get("strategy") == "vwap":
        ctx["vwap"] = "Yes"
    initial_plan = session.get("first_entry_plan") or step
    for key, source in (("planned_entry_price","entry"), ("planned_stop_price","stop"), ("planned_target_price","target")):
        ctx[key] = initial_plan.get(source)
    tick, target, entry = (positive(step.get(k)) for k in ("tick", "target", "entry"))
    if not initial_plan and session.get("status") in {"monitoring", "starting"}:
        approach = session.get("approach") or {}
        ctx["planned_entry_price"] = approach.get("desired")
        ctx["planned_stop_price"] = approach.get("stop")
        ctx["planned_target_price"] = approach.get("target")
        tick, target, entry = (positive(approach.get(k)) for k in ("tick", "target", "desired"))
    if not step and session.get("broker") == "oanda" and positive(rr) and positive(ctx["stop_loss_ticks"]):
        ctx["take_profit_ticks"] = float(positive(rr) * positive(ctx["stop_loss_ticks"]))
    if tick and target and entry:
        ctx["take_profit_ticks"] = float(abs(target-entry)/tick)
    if tick:
        ctx["tick_size"] = str(tick)
    ctx.update(session.get("particular_overrides") or {})
    return ctx


def decorate(row, session):
    ctx = particulars(session)
    previous_test = row.get("is_test_trade")
    row.update({key: value for key, value in ctx.items() if value is not None or key in (session.get("particular_overrides") or {})})
    mode, value = ctx["risk_mode"], ctx["risk_value"]
    row.update(context_linked=True, classification_target="bounce-session:" + session["id"],
               classification_target_kind="bounce", classification_version=session.get("particular_version", 0),
               classification_values={k:ctx.get(k) for k in DESCRIPTIVE},
               classification_capabilities={k:True for k in DESCRIPTIVE},
               risk_mode_display={"fixed_qty":"Fixed quantity", "fixed_aud":"Fixed AUD", "percent":"Percent"}.get(mode),
               risk_value_display=None if value in (None,"") else f"{value}%" if mode=="percent" else f"AUD {value}" if mode=="fixed_aud" else str(value),
               target_mode_display={"rr":"Risk/Reward", "ticks":"Ticks"}.get(ctx["target_mode"]),
               is_test_trade={True:"Yes", False:"No"}.get(ctx.get("is_test_trade"), previous_test),
               bounce_worker_state=session.get("status"), bounce_order_id=str(session.get("order_id") or ""),
               bounce_worker_editable=session.get("lifecycle_version",0) >= 3 and session.get("status") in {"starting","monitoring","armed"}
                   and not session.get("stop_status"),
               worker_revision=session.get("worker_revision",0))
    row.pop("classification_unavailable",None)
    row.pop("context_link_reason",None)
    return row


def normalize_particular(key, value):
    if value in (None, ""):
        return None
    if key in {"risk_mode","target_mode"}:
        allowed = {"percent","fixed_qty","fixed_aud"} if key=="risk_mode" else {"rr","ticks"}
        if value in allowed:
            return value
    elif key in NUMBERS:
        n = positive(value)
        if n is not None and len(str(value)) <= 40 and abs(n.adjusted()) <= 16 and math.isfinite(float(n)):
            return float(n)
    raise ValueError("Invalid Bounce trade particular")
