"""위험 한도와 주문 본문. 시그널이 맞아도 여기서 거절할 수 있어요.

롱만, 레버리지 없음, 시장마다 하루 신규 2건, 동시 보유 2건,
손절·익절은 체결 뒤 서버 OCO(둘 다 매도 지정가), USD 매수가능금액 확인,
clientOrderId, 1억 이상 주문 거부, 한국은 반대 미체결이 있으면 매도하지 않음.
"""
import re
import secrets
from datetime import datetime, timedelta

from market_hours import KST, amount_order_allowed, holding_days_inclusive, in_regular_session, in_window

HIGH_VALUE_KRW = 100_000_000
CLIENT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,36}$")


def kr_tick(price):
    p = abs(float(price))
    if p < 2000:
        return 1
    if p < 5000:
        return 5
    if p < 20000:
        return 10
    if p < 50000:
        return 50
    if p < 200000:
        return 100
    if p < 500000:
        return 500
    return 1000


def round_to_tick(price, market, mode="nearest"):
    price = float(price)
    if market == "US":
        tick = 0.0001 if price < 1 else 0.01
    else:
        tick = kr_tick(price)
    n = price / tick
    if mode == "down":
        q = int(n)
    elif mode == "up":
        q = int(n) if abs(n - int(n)) < 1e-9 else int(n) + 1
    else:
        q = int(n + 0.5)
    q = max(q, 1)
    value = q * tick
    if market == "US":
        return round(value, 4 if tick < 0.01 else 2)
    return int(value)


def fmt_price(price, market):
    if market == "KR":
        return str(int(round(float(price))))
    p = float(price)
    if p < 1:
        return f"{p:.4f}".rstrip("0").rstrip(".")
    return f"{p:.2f}"


def new_client_order_id(prefix, purpose, symbol, now=None):
    now = now or datetime.now(KST)
    sym = re.sub(r"[^A-Za-z0-9]", "", symbol)[:8] or "X"
    raw = f"{prefix}{purpose}-{sym}-{now:%m%d%H%M%S}-{secrets.token_hex(2)}"
    raw = re.sub(r"[^A-Za-z0-9_-]", "", raw)[:36]
    if not CLIENT_ID_RE.match(raw):
        raise RuntimeError("clientOrderId")
    return raw


def market_cfg(cfg, market):
    block = (cfg.get("strategy") or {}).get(market) or {}
    base = cfg.get("markets", {}).get(market) or {}
    return {**base, **block}


def open_positions(state, market=None):
    rows = []
    for p in state.get("positions") or []:
        if p.get("status") in ("closed", "cancelled"):
            continue
        if market and p.get("market") != market:
            continue
        rows.append(p)
    return rows


def entries_today(state, market, today):
    slot = (state.get("entries") or {}).get(market) or {}
    if slot.get("date") != today:
        return 0
    return int(slot.get("count") or 0)


def realized_today(state, market, today):
    slot = (state.get("realized") or {}).get(market) or {}
    if slot.get("date") != today:
        return 0.0
    return float(slot.get("pnl_krw") or 0)


def kill_switch_on(cfg, stop_exists):
    return bool(stop_exists) or bool(cfg.get("killed"))


def evaluate_entry(sig, cfg, state, last_price, usd_buying_power, usdkrw, now, stop_exists, pending_buy_symbols):
    """시그널 하나를 주문 계획으로. 거절이면 ok False 와 reason."""
    market = sig.get("market")
    symbol = sig.get("symbol")
    mcfg = market_cfg(cfg, market)
    today = now.astimezone(KST).date().isoformat()
    order_krw = float(mcfg.get("order_krw") or 0)
    max_order = float(cfg.get("max_order_krw") or 1_000_000)
    stop_pct = float(mcfg.get("stop_pct") or cfg.get("stop_pct") or 0.05)
    tp_pct = float(mcfg.get("tp_pct") or cfg.get("tp_pct") or 0.08)
    window = mcfg.get("window")

    def no(reason):
        return {"ok": False, "reason": reason, "market": market, "symbol": symbol, "side": "BUY"}

    if sig.get("side", "BUY") != "BUY":
        return no("long-only")
    if kill_switch_on(cfg, stop_exists):
        return no("kill-switch")
    if not cfg.get("enabled", True):
        return no("disabled")
    if int(cfg.get("leverage", 1)) != 1 or cfg.get("allow_short") or cfg.get("long_only") is False:
        return no("leverage-or-short")
    if market not in ("KR", "US"):
        return no("market")
    if mcfg.get("trade", True) is False:
        return no("market-off")
    if not in_regular_session(market, now):
        return no("session-closed")
    if window and not in_window(window, now):
        return no("outside-window")
    if order_krw <= 0 or order_krw > max_order or order_krw >= HIGH_VALUE_KRW:
        return no("order-size")
    cap_open = int(mcfg.get("max_open", cfg.get("max_open_per_market", 2)))
    cap_day = int(mcfg.get("max_new_per_day", cfg.get("max_new_per_day", 2)))
    if entries_today(state, market, today) >= cap_day:
        return no("daily-entry-cap")
    held = open_positions(state, market)
    if len(held) >= cap_open:
        return no("open-cap")
    if any(p.get("symbol") == symbol for p in open_positions(state)):
        return no("already-held")
    if symbol in (pending_buy_symbols or ()):
        return no("pending-buy")
    loss_lim = float(cfg.get("daily_loss_limit_krw") or 0)
    if loss_lim and realized_today(state, market, today) <= -abs(loss_lim):
        return no("daily-loss")
    if not last_price or float(last_price) <= 0:
        return no("no-price")
    last = float(last_price)
    entry = float(sig["entry"]) if sig.get("entry") else last * (1 + float(cfg.get("entry_limit_buffer_pct") or 0.003))
    entry = round_to_tick(entry, market, "down" if market == "KR" else "nearest")
    if sig.get("stop"):
        stop = round_to_tick(float(sig["stop"]), market, "nearest")
    else:
        stop = round_to_tick(entry * (1 - stop_pct), market, "down")
    if sig.get("tp"):
        tp = round_to_tick(float(sig["tp"]), market, "nearest")
    else:
        tp = round_to_tick(entry * (1 + tp_pct), market, "up")
    if not (stop < entry < tp):
        return no("bad-levels")
    # 체결 직후 OCO 조건: 현재가가 손절과 익절 사이. 이미 손절가 근처면 진입하지 않아요.
    if last <= stop * 1.005:
        return no("too-close-to-stop")

    notional_krw = order_krw
    quantity = None
    order_amount = None
    order_type = "LIMIT"
    if market == "KR":
        qty = int(order_krw // entry)
        if qty < 1:
            return no("share-too-expensive")
        quantity = str(qty)
        notional_krw = qty * entry
    else:
        if not usdkrw or float(usdkrw) <= 0:
            return no("no-fx")
        usd_px_budget = order_krw / float(usdkrw)
        qty = int(usd_px_budget // entry)
        if qty >= 1:
            quantity = str(qty)
            notional_krw = qty * entry * float(usdkrw)
        elif cfg.get("us_fractional_if_needed", True) and amount_order_allowed(now):
            order_type = "MARKET"
            order_amount = f"{usd_px_budget:.2f}"
            quantity = None
            notional_krw = order_krw
        else:
            return no("share-too-expensive")
        need = (qty * entry) if qty >= 1 else float(order_amount)
        buffer = float(cfg.get("usd_buffer") or 1.02)
        if usd_buying_power is None or float(usd_buying_power) < need * buffer:
            return no("insufficient-usd")
    if notional_krw >= HIGH_VALUE_KRW:
        return no("high-value")

    plan = {
        "ok": True,
        "reason": "pass",
        "market": market,
        "symbol": symbol,
        "side": "BUY",
        "order_type": order_type,
        "time_in_force": "DAY",
        "quantity": quantity,
        "order_amount": order_amount,
        "limit_price": None if order_type == "MARKET" else fmt_price(entry, market),
        "stop": fmt_price(stop, market),
        "tp": fmt_price(tp, market),
        "notional_krw": round(notional_krw, 2),
        "client_order_id": new_client_order_id(cfg.get("client_order_prefix") or "st", "b", symbol, now),
        "style": sig.get("style"),
        "source": sig.get("source"),
        "signal_reason": sig.get("reason") or "",
    }
    return plan


def order_body(plan):
    body = {
        "clientOrderId": plan["client_order_id"],
        "symbol": plan["symbol"],
        "side": "BUY",
        "orderType": plan["order_type"],
        "timeInForce": plan.get("time_in_force") or "DAY",
        "confirmHighValueOrder": False,
    }
    if plan.get("order_amount"):
        body["orderAmount"] = plan["order_amount"]
    else:
        body["quantity"] = plan["quantity"]
        if plan["order_type"] == "LIMIT":
            body["price"] = plan["limit_price"]
    return body


def oco_body(symbol, quantity, stop, tp, last, market, client_order_id, expire_date):
    """OCO 는 두 다리 모두 매도 지정가. first 감시가 > 현재가 > second 감시가."""
    stop_n, tp_n, last_n = float(stop), float(tp), float(last)
    if not (tp_n > last_n > stop_n):
        return None, "price-not-between-stop-and-tp"
    first = {"orderSide": "SELL", "triggerPrice": fmt_price(tp_n, market), "orderPrice": fmt_price(tp_n, market)}
    # 손절 지정가는 트리거와 같게. 갭으로 안 체결되면 시간 정리 시장가가 뒷처리예요.
    second = {"orderSide": "SELL", "triggerPrice": fmt_price(stop_n, market), "orderPrice": fmt_price(stop_n, market)}
    body = {
        "symbol": symbol,
        "type": "OCO",
        "quantity": str(quantity),
        "orderType": "LIMIT",
        "clientOrderId": client_order_id,
        "expireDate": expire_date,
        "first": first,
        "second": second,
        "confirmHighValueOrder": False,
    }
    return body, None


def oco_expire_date(now, hold_days):
    # 보유 일수보다 여유 있게, 최대 1년.
    extra = max(int(hold_days) + 5, 10)
    return (now.astimezone(KST).date() + timedelta(days=min(extra, 360))).isoformat()


def opposite_buy_open(open_orders, symbol):
    """한국: 같은 종목 매수 미체결이 있으면 매도는 409."""
    for o in open_orders or []:
        if o.get("symbol") != symbol:
            continue
        if str(o.get("side") or "").upper() == "BUY" and str(o.get("status") or "") in (
            "PENDING", "PARTIAL_FILLED", "PENDING_CANCEL", "PENDING_REPLACE",
        ):
            return True
    return False


def should_time_stop(position, today, hold_days):
    opened = position.get("opened_on")
    if not opened:
        return False
    try:
        y, m, d = [int(x) for x in opened.split("-")]
        from datetime import date
        opened_d = date(y, m, d)
        t = today if not isinstance(today, datetime) else today.date()
    except ValueError:
        return False
    return holding_days_inclusive(opened_d, t) >= int(hold_days)


def note_entry(state, market, today):
    state.setdefault("entries", {})
    slot = state["entries"].get(market) or {"date": today, "count": 0}
    if slot.get("date") != today:
        slot = {"date": today, "count": 0}
    slot["count"] = int(slot.get("count") or 0) + 1
    state["entries"][market] = slot


def window_for(cfg, market):
    return market_cfg(cfg, market).get("window") or ("kr_morning" if market == "KR" else "us_open30")
