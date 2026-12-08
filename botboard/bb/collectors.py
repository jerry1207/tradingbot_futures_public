import csv, hashlib, hmac, http.server, io, json, os, re, secrets, socketserver, subprocess, sys, tempfile, threading, time
import urllib.error, urllib.parse, urllib.request
from datetime import datetime, timezone, timedelta
import bb.runtime as rt
from bb.runtime import KST, DAY_MS, VERSION
from bb.config import *
from bb.util import *
from bb.calc import pnl_rows_scalpf, pnl_rows_s7f
# ---------------------------------------------------------------- shared helpers for c4 / s7 (same state format)
def kill_info(d, cfg):
    stop = os.path.join(d, "STOP")
    if os.path.exists(stop):
        try:
            with open(stop, encoding="utf-8") as f:
                why = redact(f.read().strip()[:200])
        except OSError:
            why = "STOP 파일"
        return {"on": True, "why": why or "STOP 파일"}
    if cfg and cfg.get("enabled") is False:
        return {"on": True, "why": 'config.json "enabled": false'}
    return {"on": False, "why": ""}

def pick_mode(d, cfg, live_name, dry_name):
    if cfg is not None and "dry_run" in cfg:
        dry = bool(cfg["dry_run"])
    else:   # no config: use the newest state file
        a, b = os.path.join(d, live_name), os.path.join(d, dry_name)
        dry = not (os.path.exists(a) and (not os.path.exists(b) or os.path.getmtime(a) >= os.path.getmtime(b)))
    other = live_name if dry else dry_name
    return dry, os.path.join(d, dry_name if dry else live_name), os.path.exists(os.path.join(d, other))

def latest_plans(d, n=1):
    pd = os.path.join(d, "plans")
    try:
        files = sorted(f for f in os.listdir(pd) if f.startswith("plan_") and f.endswith(".json"))
    except OSError:
        return []
    return [read_json(os.path.join(pd, f), None) for f in files[-n:]][::-1]

def plan_summary(p):
    if not p:
        return None
    orders = p.get("orders") or []
    st = [o.get("status") for o in orders]
    if any(s == "error" for s in st):
        status, level = "주문 오류", "bad"
    elif p.get("completed"):
        note = {"deadline": " (마감 지나 주문 안 함)", "stale": " (오래된 신호라 주문 안 함)"}.get(p.get("note"), "")
        status, level = "완료" + note, ("warn" if note else "ok")
    elif p.get("approval_mode") == "telegram" and p.get("approved") is None and any(s == "pending" for s in st):
        status, level = "승인 대기", "warn"
    elif any(s in ("pending", "sending") for s in st):
        status, level = "미완료 (주문 대기)", "warn"
    else:
        status, level = "진행 중", "warn"
    return {"plan_id": p.get("plan_id"), "created": (p.get("created") or "")[:16].replace("T", " "),
            "status": status, "level": level, "lines": [redact(x) for x in (p.get("lines") or [])][:12],
            "orders": [{"coin": o.get("coin"), "side": o.get("side"), "status": o.get("status"),
                        "error": redact(o.get("error", ""))[:200]} for o in orders]}

def plan_line_by_coin(p):
    out = {}
    for line in (p or {}).get("lines") or []:
        m = re.match(r"^([A-Z0-9]{2,12}): (.*)$", line)
        if m:
            out[m.group(1)] = redact(m.group(2))
    return out

def expected_plan_id(run_hhmm_utc):
    """Latest closed daily candle (UTC date) once today's run should have finished."""
    n = datetime.now(timezone.utc)
    if (n.hour, n.minute) < run_hhmm_utc:
        return None
    return (n - timedelta(days=1)).strftime("%Y-%m-%d")

def trend_history(st, cfg):
    """Trades from state['history'] with average entry and realized % (computed per coin, in order)."""
    fee = float(cfg.get("dry_fee", 0.001)) if cfg else 0.001
    hold = {}
    out = []
    for h in st.get("history") or []:
        c = h.get("coin"); q = float(h.get("qty") or 0); px = float(h.get("price") or 0)
        side = h.get("side"); dry = bool(h.get("dry"))
        quote = float(h["quote"]) if h.get("quote") is not None else q * px
        a = hold.setdefault(c, {"q": 0.0, "cost": 0.0})
        row = {"t": (h.get("t") or "")[:16].replace("T", " "), "ms": parse_iso_ms(h.get("t")), "coin": c, "side": side,
               "qty": q, "price": px, "usdt": round(quote, 2), "dry": dry, "pnl_pct": None, "pnl_usdt": None}
        if side == "BUY":
            a["q"] += q; a["cost"] += quote * ((1 + fee) if dry else 1)
        elif side == "SELL" and a["q"] > 0:
            avg = a["cost"] / a["q"]
            got = quote * ((1 - fee) if dry else 1)
            row["pnl_usdt"] = round(got - avg * q, 2)
            row["pnl_pct"] = round((got / (avg * q) - 1) * 100, 2) if avg * q else None
            hold[c] = {"q": 0.0, "cost": 0.0}
        out.append(row)
    entries = {c: (v["cost"] / v["q"] if v["q"] > 0 else None) for c, v in hold.items()}
    return out, entries

def trend_equity(mk, st, cfg, prices):
    """Daily equity reconstructed backwards from the CURRENT sleeves (exact at 'now'), using daily closes."""
    sleeves = st.get("sleeves") or {}
    fee = float(cfg.get("dry_fee", 0.001)) if cfg else 0.001
    created = parse_iso_ms(st.get("created")) or int(time.time() * 1000)
    cash = {c: float(s.get("cash") or 0) for c, s in sleeves.items()}
    qty = {c: float(s.get("qty") or 0) for c, s in sleeves.items()}
    hist = sorted((dict(h, _ms=parse_iso_ms(h.get("t")) or 0) for h in st.get("history") or []), key=lambda h: h["_ms"])
    now_ms = int(time.time() * 1000)
    now_val = sum(cash.values()) + sum(qty[c] * prices.get(c + "USDT", 0) for c in qty if qty[c] > 0)
    traded = {h.get("coin") for h in hist} | {c for c in qty if qty[c] > 0}
    days = int((now_ms - created) / DAY_MS) + 3
    closes = {}
    for c in traded:
        try:
            closes[c] = {r[0]: r[4] for r in mk.daily(c, min(1000, max(days, 30)))}
        except Exception as e:
            mk.note(f"{c} 일봉 조회 실패: {e}")
            closes[c] = {}
    # daily points at 09:00 KST (= UTC 00:00 daily close) after the state was created
    pts = []
    t = (created // DAY_MS + 1) * DAY_MS
    stamps = []
    while t < now_ms:
        stamps.append(t); t += DAY_MS
    hi = len(hist)
    for t in reversed(stamps):
        while hi > 0 and hist[hi - 1]["_ms"] > t:     # undo trades made after t
            h = hist[hi - 1]; hi -= 1
            c = h.get("coin"); q = float(h.get("qty") or 0); px = float(h.get("price") or 0)
            dry = bool(h.get("dry")); quote = float(h["quote"]) if h.get("quote") is not None else q * px
            if c not in cash:
                continue
            if h.get("side") == "BUY":
                cash[c] += q * px / (1 - fee) if dry else quote; qty[c] = max(0.0, qty[c] - q)
            else:
                cash[c] -= q * px * (1 - fee) if dry else quote; qty[c] += q
        v = sum(cash.values())
        for c, q in qty.items():
            if q > 1e-12:
                day_open = t - DAY_MS                    # candle that closed at t
                v += q * closes.get(c, {}).get(day_open, prices.get(c + "USDT", 0))
        pts.append([t, round(v, 2)])
    pts.reverse()
    while hi > 0:                                      # undo the rest -> value when the state was created
        h = hist[hi - 1]; hi -= 1
        c = h.get("coin"); q = float(h.get("qty") or 0); px = float(h.get("price") or 0)
        dry = bool(h.get("dry")); quote = float(h["quote"]) if h.get("quote") is not None else q * px
        if c not in cash:
            continue
        if h.get("side") == "BUY":
            cash[c] += q * px / (1 - fee) if dry else quote; qty[c] = max(0.0, qty[c] - q)
        else:
            cash[c] -= q * px * (1 - fee) if dry else quote; qty[c] += q
    pts.insert(0, [created, round(sum(cash.values()), 2)])
    pts.append([now_ms, round(now_val, 2)])
    return pts, round(now_val, 2)

def c4_sma_rows(mk, coins, n):
    rows = []
    for c in coins:
        try:
            k = mk.daily(c, max(n + 10, 60))
            closes = [r[4] for r in k]
            if len(closes) < n:
                rows.append({"coin": c, "close": None, "sma": None, "above": None, "dist_pct": None}); continue
            sma = sum(closes[-n:]) / n
            rows.append({"coin": c, "close": closes[-1], "sma": round(sma, 8), "above": closes[-1] > sma,
                         "dist_pct": round((closes[-1] / sma - 1) * 100, 2), "day": datetime.fromtimestamp(k[-1][0] / 1000, timezone.utc).strftime("%Y-%m-%d")})
        except Exception as e:
            rows.append({"coin": c, "error": str(e)[:100]})
    return rows

def s7_metrics(mk, coin, body=0.6, vm=2.0, look=20, futures=False):
    """Same rule as s7bot.s7_entry on the last closed daily candle (for display only)."""
    k = mk.daily(coin, 60, futures=futures)
    if len(k) < look + 1:
        return {"coin": coin, "error": "데이터 부족"}
    t, o, h, l, c, qv = k[-1]
    prev = k[-1 - look:-1]
    avg = sum(r[5] for r in prev) / look; hi = max(r[4] for r in prev); rng = h - l
    green = c > o; bodyp = (c - o) / rng * 100 if rng > 0 else 0.0; vx = qv / avg if avg > 0 else 0.0
    ok = green and rng > 0 and (c - o) >= body * rng and qv >= vm * avg and c > hi
    return {"coin": coin, "day": datetime.fromtimestamp(t / 1000, timezone.utc).strftime("%Y-%m-%d"), "green": green,
            "body_pct": round(bodyp, 1), "vol_x": round(vx, 2), "close": c, "hi20": hi, "breakout": c > hi, "signal": ok,
            "need": {"body_pct": body * 100, "vol_x": vm}}

def read_trend_bot(mk, kind, d):
    name = {"c4": "C4봇 (장기 SMA50)", "s7": "S7봇 (스윙)"}[kind]
    script = os.path.join(d, f"{kind}bot.py")
    out = {"kind": kind, "name": name, "installed": os.path.isdir(d) and os.path.exists(script)}
    if not out["installed"]:
        out["note"] = f"{d} 에 {kind}bot 이 아직 설치되지 않았어요."
        return out
    cfg = read_bot_cfg(d)
    dry, sp, other = pick_mode(d, cfg, "state.json", "state_dry.json")
    st = read_json(sp, None)
    out.update(mode="모의" if dry else "실전", dry=dry, kill=kill_info(d, cfg), config_found=cfg is not None,
               state_file=os.path.basename(sp), other_state_exists=other,
               settings={k: (cfg or {}).get(k) for k in ("capital_usdt", "max_order_usdt", "budget_cap_usdt", "approval_mode",
                                                         "sma_days", "hold_days") if (cfg or {}).get(k) is not None})
    logs = read_log_entries(os.path.join(d, "logs", f"{kind}bot.log"))
    out["last_log"] = ({"t": logs[-1]["t"], "msg": redact(logs[-1]["msg"].split("\n")[0])[:200]} if logs else None)
    errs = [{"t": e["t"], "msg": redact(e["msg"])[:400]} for e in logs if ERR_RE.search(e["msg"].split("\n")[0])]
    out["errors"] = (errs[-6:] + cron_problems(os.path.join(d, "logs", "cron.log")))[::-1]
    plans = latest_plans(d, 1)
    out["plan"] = plan_summary(plans[0] if plans else None)
    exp = expected_plan_id((0, 50) if kind == "c4" else (1, 0))
    out["missed_run"] = bool(exp and (not plans or not plans[0] or (plans[0].get("plan_id") or "") < exp))
    if not st:
        out["note"] = "아직 상태 파일이 없어요 (첫 실행 전)."
        return out
    coins = st.get("coins") or list((st.get("sleeves") or {}).keys())
    prices = mk.price_map([c + "USDT" for c in coins])
    trades, entries = trend_history(st, cfg)
    pos, cash_total = [], 0.0
    for c in coins:
        sl = (st.get("sleeves") or {}).get(c) or {}
        cash = float(sl.get("cash") or 0); q = float(sl.get("qty") or 0); cash_total += cash
        if q <= 1e-12:
            continue
        p = sl.get("pos") or {}
        entry = p.get("entry_px") or entries.get(c)
        px = prices.get(c + "USDT")
        r = {"coin": c, "qty": q, "entry": entry, "price": px, "value": round(q * px, 2) if px else None,
             "upnl": round(q * (px - entry), 2) if (px and entry) else None,
             "upnl_pct": round((px / entry - 1) * 100, 2) if (px and entry) else None}
        if kind == "s7" and p:
            r["stop_line"] = p.get("signal_low")
            if p.get("signal_t"):
                r["signal_day"] = datetime.fromtimestamp(p["signal_t"] / 1000, timezone.utc).strftime("%Y-%m-%d")
                r["days_held"] = int((time.time() * 1000 - p["signal_t"] - DAY_MS) // DAY_MS)
        pos.append(r)
    out["positions"] = pos
    out["cash"] = round(cash_total, 2)
    out["trades"] = trades[::-1][:25]
    eq, now_val = trend_equity(mk, st, cfg, prices)
    out["equity_curve"] = eq
    out["equity"] = now_val
    start = eq[0][1] if eq else None
    out["start_value"] = start
    out["pnl_pct"] = round((now_val / start - 1) * 100, 2) if start else None
    out["created"] = (st.get("created") or "")[:16].replace("T", " ")
    lines = plan_line_by_coin(plans[0] if plans else None)
    if kind == "c4":
        n = int((cfg or {}).get("sma_days", 50))
        rows = c4_sma_rows(mk, coins, n)
        for r in rows:
            r["plan"] = lines.get(r["coin"], "")
        out["sma_days"] = n
        out["sma"] = rows
    else:
        c = cfg or {}
        rows = []
        for coin in coins:
            try:
                r = s7_metrics(mk, coin, float(c.get("body_ratio", 0.6)), float(c.get("vol_mult", 2.0)), int(c.get("lookback_days", 20)))
            except Exception as e:
                r = {"coin": coin, "error": str(e)[:100]}
            r["plan"] = lines.get(coin, "")
            r["holding"] = any(p["coin"] == coin for p in pos)
            rows.append(r)
        out["signals"] = rows
    return out

# ---------------------------------------------------------------- scalpbot
OPEN_STATES = ("sending", "buy_open", "unprotected", "protected")

def scalp_from_journal(path):
    rows = []
    try:
        with open(path, encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                rows.append(r)
    except OSError:
        return None
    def num(x):
        try:
            return float(x)
        except (TypeError, ValueError):
            return None
    props = []
    for r in rows:
        props.append({"pid": r.get("pid"), "src": r.get("source"), "created": r.get("time_kst", "")[:16].replace("T", " "),
                      "coin": r.get("coin"), "price": num(r.get("price_at_proposal")), "entry": num(r.get("entry")),
                      "stop": num(r.get("stop")), "tp": num(r.get("take_profit")), "rr": num(r.get("rr")),
                      "decision": r.get("decision") or "pending", "refusal": r.get("refusal", ""),
                      "trade": ({"status": r.get("trade_status"), "mode": r.get("mode"), "usdt": num(r.get("usdt")),
                                 "fill_px": num(r.get("fill_px")), "net_qty": num(r.get("qty")), "exit_reason": r.get("exit_reason"),
                                 "pnl_usdt": num(r.get("pnl_usdt")), "pnl_pct": num(r.get("pnl_pct")),
                                 "exit_ms": parse_iso_ms(r.get("exit_kst")) if r.get("exit_kst") else None}
                                if r.get("trade_status") else None),
                      "hypo": ({"result": r.get("hypo_result"), "pnl_pct": num(r.get("hypo_pnl_pct")),
                                "exit_ms": parse_iso_ms(r.get("hypo_closed_kst")) if r.get("hypo_closed_kst") else None}
                               if r.get("hypo_result") else None),
                      "reason": r.get("reason", ""), "auto": r.get("auto", "")})
    return props

def scalp_from_state(st):
    props = []
    for pid in st.get("order") or []:
        p = (st.get("proposals") or {}).get(pid)
        if not p:
            continue
        t = p.get("trade"); h = p.get("hypo")
        props.append({"pid": pid, "src": p.get("src"), "created": kst(p.get("created_ms")), "created_ms": p.get("created_ms"),
                      "coin": p.get("coin"), "symbol": p.get("symbol"), "price": p.get("price"), "entry": p.get("entry"),
                      "stop": p.get("stop"), "tp": p.get("tp"), "rr": p.get("rr"), "valid": kst(p.get("valid_ms")),
                      "decision": p.get("decision") or "pending", "refusal": p.get("refusal", ""),
                      "trade": ({k: t.get(k) for k in ("status", "mode", "usdt", "fill_px", "net_qty", "filled_qty", "sold_qty",
                                                       "exit_reason", "exit_px", "pnl_usdt", "pnl_pct", "exit_ms", "filled_ms", "cost")}
                                if t else None),
                      "hypo": ({k: h.get(k) for k in ("result", "pnl_pct", "exit_ms", "fill_ms")} if h else None),
                      "reason": p.get("reason", ""), "auto": p.get("auto") or "", "usdt": p.get("usdt")})
    return props

def prop_size(p, per_trade):
    """(2.2.3) $ size a proposal was (or would have been) traded at, for the hypothetical $ P&L.
    Order: the trade's actual margin (trade.cost, then trade.usdt) -> the proposal's own recorded size
    (state.json proposals[pid].usdt, fixed when the proposal was created) -> current config per_trade_usdt
    (only for journal-only rows of proposals that were never bought). So changing per_trade_usdt no longer
    re-prices old proposals."""
    t = p.get("trade") or {}
    for v in (t.get("cost"), t.get("usdt"), p.get("usdt")):
        try:
            v = float(v)
        except (TypeError, ValueError):
            continue
        if v > 0:
            return v
    return per_trade

def scalp_summary(props, per_trade):
    out = {}
    for p in props:
        # 단타F 1.2+: 자동주문 제안(auto/skipped, 1.3 부터 03/09/16/21시 회차)은 "assistant·auto" 로 따로 묶어 승인 거래와 비교
        s = out.setdefault((p["src"] or "?") + ("·auto" if p.get("auto") in ("auto", "skipped") else ""), {"n": 0, "refused": 0, "buy": 0, "pass": 0, "expired": 0, "pending": 0,
                                              "hypo_closed": 0, "hypo_win": 0, "hypo_sum": 0.0, "hypo_usdt": 0.0,
                                              "real_closed": 0, "real_win": 0, "real_pnl": 0.0, "real_pct_sum": 0.0})
        s["n"] += 1
        d = p["decision"]
        if d in s:
            s[d] += 1
        if d == "refused":
            continue
        t = p.get("trade") or {}
        if t.get("status") == "closed" and isinstance(t.get("pnl_usdt"), (int, float)):
            s["real_closed"] += 1; s["real_pnl"] += t["pnl_usdt"]; s["real_win"] += t["pnl_usdt"] > 0
            s["real_pct_sum"] += t.get("pnl_pct") or 0
        h = p.get("hypo") or {}
        if isinstance(h.get("pnl_pct"), (int, float)) and h.get("result") in ("tp", "stop", "timeout"):
            s["hypo_closed"] += 1; s["hypo_sum"] += h["pnl_pct"]; s["hypo_win"] += h["pnl_pct"] > 0
            s["hypo_usdt"] += h["pnl_pct"] * prop_size(p, per_trade) / 100
    for s in out.values():
        s["hypo_winrate"] = round(s["hypo_win"] / s["hypo_closed"] * 100, 1) if s["hypo_closed"] else None
        s["hypo_avg"] = round(s["hypo_sum"] / s["hypo_closed"], 2) if s["hypo_closed"] else None
        s["real_winrate"] = round(s["real_win"] / s["real_closed"] * 100, 1) if s["real_closed"] else None
        s["real_avg_pct"] = round(s["real_pct_sum"] / s["real_closed"], 2) if s["real_closed"] else None
        s["real_pnl"] = round(s["real_pnl"], 2)
        s["hypo_usdt"] = round(s["hypo_usdt"], 2)  # each proposal at its own size (prop_size), not today's per_trade
    return out

def read_scalp(mk, d):
    out = {"kind": "scalp", "name": "단타봇 (급등 제안)", "installed": os.path.isdir(d) and os.path.exists(os.path.join(d, "scalpbot.py"))}
    if not out["installed"]:
        out["note"] = f"{d} 에 단타봇이 아직 설치되지 않았어요. 설치하면 자동으로 여기에 나와요."
        return out
    cfg = read_bot_cfg(d)
    dry, sp, other = pick_mode(d, cfg, "state.json", "state_dry.json")
    jp = os.path.join(d, "journal_dry.csv" if dry else "journal.csv")
    c = cfg or {}
    out.update(mode="모의" if dry else "실전", dry=dry, kill=kill_info(d, cfg), config_found=cfg is not None,
               state_file=os.path.basename(sp), other_state_exists=other,
               settings={k: c.get(k) for k in ("proposal_source", "auto_fallback", "per_trade_usdt", "daily_budget_usdt",
                                                "total_cap_usdt", "max_open_trades", "max_hold_hours") if c.get(k) is not None})
    logs = read_log_entries(os.path.join(d, "logs", "scalpbot.log"))
    out["last_log"] = ({"t": logs[-1]["t"], "msg": redact(logs[-1]["msg"].split("\n")[0])[:200]} if logs else None)
    errs = [{"t": e["t"], "msg": redact(e["msg"])[:400]} for e in logs if ERR_RE.search(e["msg"].split("\n")[0])]
    out["errors"] = (errs[-6:] + cron_problems(os.path.join(d, "logs", "cron.log")))[::-1]
    st = read_json(sp, None)
    if st:
        props = scalp_from_state(st); out["source_file"] = os.path.basename(sp)
        cms = [p.get("created_ms") for p in (st.get("proposals") or {}).values() if p.get("created_ms")]
        out["last_proposal"] = kst(max(cms)) if cms else ""
        out["bad_sig"] = st.get("bad_sig", 0)
    else:
        props = scalp_from_journal(jp)
        out["source_file"] = os.path.basename(jp) if props is not None else ""
        props = props or []
        out["last_proposal"] = max([p["created"] for p in props] or [""])
    per_trade = float(c.get("per_trade_usdt", 20.0))
    out["summary"] = scalp_summary(props, per_trade)
    # open trades = positions
    syms = [p.get("symbol") or (str(p["coin"]) + "USDT") for p in props if (p.get("trade") or {}).get("status") in OPEN_STATES]
    prices = mk.price_map(syms) if syms else {}
    pos = []
    for p in props:
        t = p.get("trade") or {}
        if t.get("status") not in OPEN_STATES:
            continue
        sym = p.get("symbol") or (str(p["coin"]) + "USDT"); px = prices.get(sym)
        q = (t.get("net_qty") or 0) - (t.get("sold_qty") or 0)
        fill = t.get("fill_px")
        pos.append({"coin": p["coin"], "status": t["status"], "qty": q or None, "entry": fill or p.get("entry"),
                    "price": px, "stop": p.get("stop"), "tp": p.get("tp"), "filled": bool(fill),
                    "upnl": round(q * (px - fill), 2) if (px and fill and q) else None,
                    "upnl_pct": round((px / fill - 1) * 100, 2) if (px and fill) else None})
    out["positions"] = pos
    out["proposals"] = [dict(p, reason=redact(p.get("reason", ""))[:300], refusal=redact(p.get("refusal", ""))[:200])
                        for p in props[::-1][:40]]
    # cumulative P&L curves: real (button buys) and hypothetical (every non-refused proposal at its own size, prop_size)
    real, hypo = [], []
    for p in props:
        t = p.get("trade") or {}
        if t.get("status") == "closed" and isinstance(t.get("pnl_usdt"), (int, float)) and t.get("exit_ms"):
            real.append((t["exit_ms"], t["pnl_usdt"]))
        h = p.get("hypo") or {}
        if p["decision"] != "refused" and isinstance(h.get("pnl_pct"), (int, float)) and h.get("exit_ms"):
            hypo.append((h["exit_ms"], h["pnl_pct"] * prop_size(p, per_trade) / 100))
    t_first = min([p["created_ms"] for p in props if p.get("created_ms")] or [0])
    def cum(xs):
        s, o = 0.0, ([[t_first, 0.0]] if t_first and xs else [])
        for t, v in sorted(xs):
            s += v; o.append([t, round(s, 2)])
        return o
    out["real_curve"] = cum(real); out["hypo_curve"] = cum(hypo)
    out["real_pnl"] = out["real_curve"][-1][1] if out["real_curve"] else 0.0
    return out

# ---------------------------------------------------------------- futures bots (s7bot_futures · scalpbot_futures), v2
FUT_OPEN = ("sending", "buy_open", "unprotected", "protected")

def pick_mode_f(d, cfg, prefix, ext):
    """Same rule as the futures bots: dry -> *_dry, testnet real orders -> *_testnet, live -> plain name."""
    c = cfg or {}
    if "dry_run" in c:
        dry, tn = bool(c["dry_run"]), bool(c.get("testnet"))
    else:   # no config: newest existing state file
        cands = [(n, f) for n, f in (("live", "state.json"), ("testnet", "state_testnet.json"), ("dry", "state_dry.json"))
                 if os.path.exists(os.path.join(d, f))]
        cands.sort(key=lambda x: os.path.getmtime(os.path.join(d, x[1])), reverse=True)
        k = cands[0][0] if cands else "dry"
        dry, tn = k == "dry", k == "testnet"
    suf = "_dry" if dry else "_testnet" if tn else ""
    name = f"{prefix}{suf}{ext}"
    others = [f"{prefix}{s}{ext}" for s in ("", "_testnet", "_dry") if s != suf and os.path.exists(os.path.join(d, f"{prefix}{s}{ext}"))]
    mode = "모의" if dry else ("테스트넷" if tn else "실전")
    return dry, tn, mode, os.path.join(d, name), others

def bot_logs(d, logname):
    logs = read_log_entries(os.path.join(d, "logs", logname))
    last = ({"t": logs[-1]["t"], "msg": redact(logs[-1]["msg"].split("\n")[0])[:200]} if logs else None)
    errs = [{"t": e["t"], "msg": redact(e["msg"])[:400]} for e in logs if ERR_RE.search(e["msg"].split("\n")[0])]
    probs = cron_problems(os.path.join(d, "logs", "cron.log")) + cron_problems(os.path.join(d, "logs", "tick.log"))
    return last, (errs[-6:] + probs)[::-1]

def s7f_undo(h, cash, qty, fee):
    """Undo one history row of s7bot_futures on (cash, qty) dicts (inverse of dry_fill/dry_close/live_fill/record_close)."""
    c = h.get("coin")
    if c not in cash:
        return
    q = _f(h.get("qty")); px = _f(h.get("price")); dry = bool(h.get("dry"))
    quote = _f(h["quote"]) if h.get("quote") is not None else q * px
    if h.get("side") == "BUY":
        cash[c] += (quote / (1 - fee)) if dry else (quote + _f(h.get("fee")))
        qty[c] = max(0.0, qty[c] - q)
    else:
        got = quote * (1 - fee) if dry else quote - _f(h.get("fee"))
        cash[c] -= got + _f(h.get("funding")); qty[c] += q

def s7f_equity(mk, st, cfg, prices):
    """Daily equity (cash + qty x close, the bot's own formula) rebuilt backwards from the current sleeves. Exact at 'now'."""
    sleeves = st.get("sleeves") or {}
    fee = _f((cfg or {}).get("dry_fee", 0.0005), 0.0005)
    created = parse_iso_ms(st.get("created")) or int(time.time() * 1000)
    cash = {c: _f(s.get("cash")) for c, s in sleeves.items()}
    qty = {c: _f(s.get("qty")) for c, s in sleeves.items()}
    hist = sorted((dict(h, _ms=parse_iso_ms(h.get("t")) or 0) for h in st.get("history") or []), key=lambda h: h["_ms"])
    now_ms = int(time.time() * 1000)
    now_val = sum(cash.values()) + sum(qty[c] * prices.get(c + "USDT", 0) for c in qty if qty[c] > 0)
    traded = {h.get("coin") for h in hist} | {c for c in qty if qty[c] > 0}
    days = int((now_ms - created) / DAY_MS) + 3
    closes = {}
    for c in traded:
        try:
            closes[c] = {r[0]: r[4] for r in mk.daily(c, min(1000, max(days, 30)), futures=True)}
        except Exception as e:
            mk.note(f"{c} 일봉 조회 실패: {e}"); closes[c] = {}
    stamps, t = [], (created // DAY_MS + 1) * DAY_MS
    while t < now_ms:
        stamps.append(t); t += DAY_MS
    pts, hi = [], len(hist)
    for t in reversed(stamps):
        while hi > 0 and hist[hi - 1]["_ms"] > t:
            hi -= 1; s7f_undo(hist[hi], cash, qty, fee)
        v = sum(cash.values()) + sum(q * closes.get(c, {}).get(t - DAY_MS, prices.get(c + "USDT", 0)) for c, q in qty.items() if q > 1e-12)
        pts.append([t, round(v, 2)])
    pts.reverse()
    while hi > 0:
        hi -= 1; s7f_undo(hist[hi], cash, qty, fee)
    pts.insert(0, [created, round(sum(cash.values()), 2)])
    pts.append([now_ms, round(now_val, 2)])
    return pts, round(now_val, 2)

def s7f_trades(st, cfg):
    fee = _f((cfg or {}).get("dry_fee", 0.0005), 0.0005)
    margin, efee, out, opened = {}, {}, [], {}
    for h in st.get("history") or []:
        c = h.get("coin"); q = _f(h.get("qty")); px = _f(h.get("price")); dry = bool(h.get("dry"))
        quote = _f(h["quote"]) if h.get("quote") is not None else q * px
        lev = _f(h.get("lev"), 1.0) or 1.0
        row = {"t": (h.get("t") or "")[:16].replace("T", " "), "coin": c, "side": h.get("side"), "qty": q, "price": px,
               "usdt": round(quote, 2), "dry": dry, "fee": round(_f(h.get("fee")), 4) if h.get("fee") is not None else None,
               "funding": round(_f(h.get("funding")), 4) if h.get("funding") is not None else None,
               "reason": h.get("reason", ""), "pnl_usdt": None, "pnl_pct": None}
        if h.get("pnl_usdt") is not None and h.get("side") != "BUY":
            row["_ms"] = parse_iso_ms(h.get("t"))
        if h.get("side") == "BUY":
            margin[c] = (quote / (1 - fee) if dry else quote + _f(h.get("fee"))) / lev
            efee[c] = _f(h.get("fee")) if h.get("fee") is not None else None
            opened[c] = int(h.get("entry_ms") or ((parse_iso_ms(h.get("t")) or 0) - 30 * 60_000))
        elif h.get("pnl_usdt") is not None:
            row["pnl_usdt"] = round(_f(h["pnl_usdt"]), 2)
            ef = efee.pop(c, None)
            if not dry and ef is not None and h.get("fee") is not None:      # (2.2) before fees / funding
                row["fees_trade"] = round(ef + _f(h.get("fee")), 4)
                row["gross_usdt"] = round(_f(h["pnl_usdt"]) + row["fees_trade"] - _f(h.get("funding")), 2)
            m = margin.pop(c, None)
            row["pnl_pct"] = round(_f(h["pnl_usdt"]) / m * 100, 2) if m else None
            a = opened.pop(c, None); se = parse_iso_ms(h.get("t"))
            if not dry and a and se:                         # (2.2.2) income window for the journal-vs-exchange check
                row["_win"] = (str(c) + "USDT", a - 60_000, se + 15 * 60_000, m or 0.0, _f(h["pnl_usdt"]))
            if h.get("src") and h.get("src") != "fills":
                row["src"] = h["src"]
        out.append(row)
    return out

def read_s7f(mk, d):
    from bb.actions import current_settings
    out = {"kind": "s7f", "name": "스윙 선물 (종료)", "retired": True, "installed": os.path.isdir(d) and os.path.exists(os.path.join(d, "s7bot_futures.py"))}
    if not out["installed"]:
        out["note"] = f"{d} 에 s7bot_futures 가 아직 설치되지 않았어요."
        return out
    cfg = read_bot_cfg(d); c = cfg or {}
    dry, tn, mode, sp, others = pick_mode_f(d, cfg, "state", ".json")
    out.update(mode=mode, dry=dry or tn, kill=kill_info(d, cfg), config_found=cfg is not None, state_file=os.path.basename(sp),
               other_state_exists=bool(others), other_states=others, leverage=c.get("leverage", 1),
               settings={k: c.get(k) for k in ("capital_usdt", "coins", "leverage", "max_order_usdt", "budget_cap_usdt", "hold_days",
                                               "max_funding_rate", "disaster_stop_pct") if c.get(k) is not None})
    out["controls"] = {"available": cfg is not None, "values": current_settings("s7f", cfg), "leverage_choices": [1, 2],
                       "usdt_min": USDT_MIN, "usdt_max": USDT_MAX}
    out["last_log"], out["errors"] = bot_logs(d, "s7bot_futures.log")
    plans = latest_plans(d, 1)
    out["plan"] = plan_summary(plans[0] if plans else None)
    st = read_json(sp, None)
    exp = expected_plan_id((1, 0))     # run 09:15 / retry 09:45 KST -> plan must exist by 10:00
    out["missed_run"] = bool(st and exp and (not plans or not plans[0] or (plans[0].get("plan_id") or "") < exp))
    out["_coins"] = list(c.get("coins") or [])
    if not st:
        out["note"] = (f"아직 {os.path.basename(sp)} 이 없어요 (첫 {mode} 실행 전). 다음 09:15 실행 때 생겨요."
                       + (f" 지금 있는 다른 모드 파일: {', '.join(others)}" if others else ""))
        return out
    coins = st.get("coins") or list((st.get("sleeves") or {}).keys())
    out["_coins"] = sorted(set(coins) | set((st.get("sleeves") or {}).keys()) | set(c.get("coins") or []))
    # Retired: read the state file only. No ticker, funding, or daily-kline calls.
    open_n, cash_total = 0, 0.0
    for cn in coins:
        sl = (st.get("sleeves") or {}).get(cn) or {}
        cash_total += _f(sl.get("cash"))
        if _f(sl.get("qty")) > 1e-12:
            open_n += 1
    out["open_n"] = open_n
    out["positions"] = []
    out["cash"] = round(cash_total, 2)
    out["signals"] = []
    out["equity_curve"] = []
    out["equity"] = None
    allt = s7f_trades(st, cfg)
    out["_pnlrows"] = pnl_rows_s7f(allt)
    out["_strades"] = [r.pop("_win") + (r,) for r in allt if "_win" in r]
    out["trades"] = allt[::-1][:25]
    out["pnl"] = round(sum(t["pnl_usdt"] for t in allt if t.get("side") != "BUY" and isinstance(t.get("pnl_usdt"), (int, float))), 2)
    out["funding_total"] = round(_f(st.get("funding_total")), 4)
    out["fees_total"] = round(_f(st.get("fees_total")), 4)
    out["created"] = (st.get("created") or "")[:16].replace("T", " ")
    out["legacy_note"] = "스윙 선물(ETH/SOL)은 종료했어요. 합계에는 기록된 실현 손익만 넣어요. 시세·신호는 더 이상 조회하지 않아요."
    return out

def scalpf_from_journal(path):
    props = scalp_from_journal(path)
    if props is None:
        return None
    try:
        with open(path, encoding="utf-8-sig", newline="") as f:
            extra = [r for r in csv.DictReader(f)]
    except OSError:
        extra = []
    for p, r in zip(props, extra):
        if p.get("trade"):
            p["trade"]["fees_usdt"] = _f(r.get("fees_usdt"), None) if r.get("fees_usdt") not in (None, "") else None
            p["trade"]["funding_usdt"] = _f(r.get("funding_usdt"), None) if r.get("funding_usdt") not in (None, "") else None
        p["funding_rate"] = _f(r.get("funding_rate_at_proposal"), None) if r.get("funding_rate_at_proposal") not in (None, "") else None
        p["created_ms"] = parse_iso_ms(r.get("time_kst"))
    return props

SCALP_OPEN_STATES = ("sending", "buy_open", "unprotected", "protected", "closing")   # = 단타봇F OPEN_STATES

def scalp_open_money(st):
    """(2.7) Money 단타F has in open / resting trades (same rule as the bot's budget(): resting entry = max(usdt, cost),
    filled = cost). Shown next to the size controls; usable = wallet available + this."""
    n, tot = 0, 0.0
    for p in ((st or {}).get("proposals") or {}).values():
        t = (p or {}).get("trade") or {}
        if t.get("status") not in SCALP_OPEN_STATES:
            continue
        n += 1
        if t["status"] in ("sending", "buy_open"):
            tot += max(_f(t.get("usdt")), _f(t.get("cost")))
        elif _f(t.get("filled_qty")) > 0:
            tot += _f(t.get("cost")) or _f(t.get("usdt"))
    return {"n": n, "usdt": round(tot, 2)}

def read_scalpf(mk, d):
    from bb.actions import current_settings, order_mgmt_info, read_order_sync
    out = {"kind": "scalpf", "name": "단타 선물 (단타F)", "installed": os.path.isdir(d) and os.path.exists(os.path.join(d, "scalpbot_futures.py"))}
    if not out["installed"]:
        out["note"] = f"{d} 에 scalpbot_futures 가 아직 설치되지 않았어요."
        return out
    cfg = read_bot_cfg(d); c = cfg or {}
    dry, tn, mode, sp, others = pick_mode_f(d, cfg, "state", ".json")
    jp = pick_mode_f(d, cfg, "journal", ".csv")[3]
    out.update(mode=mode, dry=dry or tn, kill=kill_info(d, cfg), config_found=cfg is not None, state_file=os.path.basename(sp),
               other_state_exists=bool(others), other_states=others, leverage=1,
               settings={k: c.get(k) for k in ("proposal_source", "auto_fallback", "per_trade_usdt", "daily_budget_usdt",
                                                "total_cap_usdt", "max_open_trades", "max_hold_hours", "min_stop_distance_pct",
                                                "auto_enabled", "auto_max_per_run", "run_hours", "daily_loss_guard",
                                                "daily_loss_limit_usdt", "btc_guard", "btc_guard_24h_pct", "btc_guard_1h_pct",
                                                "btc_guard_lookback_h", "fallback_buttons") if c.get(k) is not None})
    out["controls"] = {"available": cfg is not None, "values": current_settings("scalpf", cfg), "leverage_fixed": 1,
                       "usdt_min": USDT_MIN, "usdt_max": USDT_MAX, "max_open_range": [1, 20], "buffer": SIZE_BUFFER}
    out["last_log"], out["errors"] = bot_logs(d, "scalpbot_futures.log")
    st = read_json(sp, None)
    out["controls"]["scalp_open"] = scalp_open_money(st)
    if st:
        props = scalp_from_state(st); out["source_file"] = os.path.basename(sp)
        for p in props:
            raw = (st.get("proposals") or {}).get(p["pid"]) or {}
            t = raw.get("trade") or {}
            p["funding_rate"] = raw.get("funding_rate")
            if p.get("trade") is not None:
                p["trade"].update({k: t.get(k) for k in ("fees_usdt", "funding_usdt", "entry_fee", "leverage", "placed_ms")})
                p["trade"]["symbol"] = raw.get("symbol")
                p["trade"]["sl_trigger"] = (t.get("sl") or {}).get("trigger")
                p["trade"]["sl_on"] = bool(t.get("sl")); p["trade"]["tp_on"] = bool(t.get("tp_oid"))
                # (2.5) 봇보드 '관리' 창: 지금 걸린 값(수정 반영), 끈 쪽, 수정 기록
                p["trade"]["om"] = order_mgmt_info(raw, t)
        cms = [p.get("created_ms") for p in props if p.get("created_ms")]
        out["last_proposal"] = kst(max(cms)) if cms else ""
        out["bad_sig"] = st.get("bad_sig", 0)
    else:
        props = scalpf_from_journal(jp)
        out["source_file"] = os.path.basename(jp) if props is not None else ""
        props = props or []
        out["last_proposal"] = max([p["created"] for p in props] or [""])
        if props is not None and not props:
            out["note"] = f"아직 {os.path.basename(sp)} 이 없어요 (첫 {mode} 제안 전). 다음 09:00/21:00 제안부터 생겨요."
    per_trade = _f(c.get("per_trade_usdt"), 20.0)
    out["summary"] = scalp_summary(props, per_trade)
    out["_pnlrows"] = pnl_rows_scalpf(props, per_trade)
    syms = [p.get("symbol") or (str(p["coin"]) + "USDT") for p in props if (p.get("trade") or {}).get("status") in FUT_OPEN]
    prices = mk.price_map(syms, futures=True) if syms else {}
    fr = mk.funding_map(syms) if syms else {}
    pos, upnl = [], 0.0
    for p in props:
        t = p.get("trade") or {}
        if t.get("status") not in FUT_OPEN:
            continue
        sym = p.get("symbol") or (str(p["coin"]) + "USDT"); px = prices.get(sym)
        q = (t.get("net_qty") or 0) - (t.get("sold_qty") or 0)
        fill = t.get("fill_px")
        u = round(q * (px - fill), 2) if (px and fill and q) else None
        upnl += u or 0
        pos.append({"pid": p.get("pid"), "coin": p["coin"], "status": t["status"], "qty": q or None, "entry": fill or p.get("entry"), "usdt": t.get("usdt"),
                    "price": px, "stop": p.get("stop"), "tp": p.get("tp"), "filled": bool(fill),
                    "sl_on": t.get("sl_on"), "tp_on": t.get("tp_on"), "mode": t.get("mode"),
                    "hold_left_h": (round(_f(c.get("max_hold_hours"), 24) - (time.time() * 1000 - t["filled_ms"]) / 3_600_000, 1)
                                    if t.get("filled_ms") else None),
                    "funding_rate": fr.get(sym), "upnl": u, "upnl_pct": round((px / fill - 1) * 100, 2) if (px and fill) else None,
                    "funding_paid": None})
        t["_pos"] = pos[-1]
    sync = read_order_sync(d)
    for x, p in zip(pos, [p for p in props if (p.get("trade") or {}).get("status") in FUT_OPEN]):
        om = (p.get("trade") or {}).get("om") or {}
        if om:
            x.update(stop=om["sl"], tp=om["tp"], orig_stop=om["orig_sl"], orig_tp=om["orig_tp"], sl_off=om["sl_off"], tp_off=om["tp_off"],
                     edits=om["edits"], fill_px=om["fill_px"], valid=p.get("valid"))
        sy = (sync.get("trades") or {}).get(p.get("pid")) if sync.get("fresh") else None
        if sy and sy.get("ok") is False:
            x["mismatch"] = [redact(i)[:200] for i in (sy.get("issues") or [])][:6]
            x["mismatch_kst"] = sync.get("checked_kst")
    out["positions"] = pos
    # (2.2) gross (before fees / funding) per booked trade + real trade windows for the income ledger
    now_ms_ = int(time.time() * 1000); out["_trades"] = []
    for p in props:
        t = p.get("trade") or {}
        if isinstance(t.get("pnl_usdt"), (int, float)) and isinstance(t.get("fees_usdt"), (int, float)):
            t["gross_usdt"] = round(t["pnl_usdt"] + t["fees_usdt"] - _f(t.get("funding_usdt")), 4)
        start = t.get("placed_ms") or t.get("filled_ms") or p.get("created_ms")
        if not t or t.get("mode") == "dry" or not start or (t.get("status") == "cancelled" and not t.get("fill_px")):
            t.pop("_pos", None); continue
        sym = t.get("symbol") or p.get("symbol") or (str(p["coin"]) + "USDT")
        end = int(t["exit_ms"]) + 15 * 60_000 if t.get("exit_ms") else now_ms_
        t["_coin"] = p.get("coin")
        out["_trades"].append((sym, int(start) - 60_000, end, t, t.pop("_pos", None)))
    out["upnl"] = round(upnl, 2)
    out["in_use"] = round(sum(_f(x.get("usdt")) for x in pos), 2)
    closed = [p["trade"] for p in props if (p.get("trade") or {}).get("status") == "closed"]
    out["fees_total"] = round(sum(_f(t.get("fees_usdt")) for t in closed), 4)
    out["funding_total"] = round(sum(_f(t.get("funding_usdt")) for t in closed), 4)
    out["proposals"] = [dict(p, reason=redact(p.get("reason", ""))[:300], refusal=redact(p.get("refusal", ""))[:200])
                        for p in props[::-1][:40]]
    real, hypo = [], []
    for p in props:
        t = p.get("trade") or {}
        if t.get("status") == "closed" and isinstance(t.get("pnl_usdt"), (int, float)) and t.get("exit_ms"):
            real.append((t["exit_ms"], t["pnl_usdt"]))
        h = p.get("hypo") or {}
        if p["decision"] != "refused" and isinstance(h.get("pnl_pct"), (int, float)) and h.get("exit_ms"):
            hypo.append((h["exit_ms"], h["pnl_pct"] * prop_size(p, per_trade) / 100))
    t_first = min([p["created_ms"] for p in props if p.get("created_ms")] or [0])
    def cum(xs):
        s, o = 0.0, ([[t_first, 0.0]] if t_first and xs else [])
        for tt, v in sorted(xs):
            s += v; o.append([tt, round(s, 2)])
        return o
    out["real_curve"] = cum(real); out["hypo_curve"] = cum(hypo)
    out["real_pnl"] = out["real_curve"][-1][1] if out["real_curve"] else 0.0
    try:
        out["real_fills"] = read_real_fills(d)[0]        # (2.9.0) 실전 체결 대조 (단타봇F real_trades.csv)
    except Exception as e:
        out["real_fills"] = {"available": False, "note": f"읽기 오류: {type(e).__name__}"}
    try:
        from bb.calc import crash_guard_view
        out["btc_guard"] = crash_guard_view(c, st)
    except Exception as e:
        out["btc_guard"] = {"available": False, "enabled": True, "latched": False, "note": f"가드 표시 오류: {type(e).__name__}"}
    return out

# ---------------------------------------------------------------- (2.9.0) 실전 체결 대조: 단타봇F 1.7 real_trades.csv (읽기만)
REAL_NUM = ("entry_ms", "exit_ms", "planned_entry", "entry_px", "entry_slip_pct", "qty", "notional_usdt", "exit_px", "gross_usdt",
            "fees_usdt", "funding_usdt", "net_usdt", "net_pct", "bot_net_usdt", "diff_usdt")

def real_trades_path(d, cfg=None):
    return os.path.join(d, "real_trades_testnet.csv" if (cfg or {}).get("testnet") else "real_trades.csv")

def read_real_rows(path):
    if not os.path.exists(path):
        return None
    out = []
    with open(path, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            x = {k: (v or "") for k, v in r.items() if k and not SECRET_RE.search(k)}
            for k in REAL_NUM:
                try:
                    x[k] = float(x[k]) if x.get(k) not in ("", None) else None
                except ValueError:
                    x[k] = None
            out.append(x)
    return out

def real_fills_view(rows, mtime=None, now=None, days=14):
    """Win rate / net / fees / per KST day from the exchange's own fills (단타봇F real-sync). Never raises on bad rows."""
    now = now or int(time.time() * 1000)
    if rows is None:
        return {"available": False, "note": "real_trades.csv 가 아직 없어요 (단타봇F 1.7 실전 모드 tick 이 30분마다 만들어요, 바로: real-sync)."}
    closed = [r for r in rows if r.get("status") == "closed" and isinstance(r.get("net_usdt"), float)]
    def stats(xs):
        n = len(xs); w = sum(1 for r in xs if r["net_usdt"] > 0)
        return {"n": n, "wins": w, "winrate": round(w / n * 100, 1) if n else None,
                "net": round(sum(r["net_usdt"] for r in xs), 2), "gross": round(sum(r.get("gross_usdt") or 0 for r in xs), 2),
                "fees": round(sum(r.get("fees_usdt") or 0 for r in xs), 4), "funding": round(sum(r.get("funding_usdt") or 0 for r in xs), 4),
                "avg_pct": round(sum(r.get("net_pct") or 0 for r in xs) / n, 2) if n else None}
    by_day = {}
    for r in closed:
        if r.get("exit_ms"):
            by_day.setdefault(kst_day(int(r["exit_ms"])), []).append(r)
    cut = kst_day(now - (days - 1) * DAY_MS)
    per_day = [dict(stats(v), day=k) for k, v in sorted(by_day.items()) if k >= cut][::-1]
    reasons = {}
    for r in closed:
        reasons[r.get("exit_reason") or "?"] = reasons.get(r.get("exit_reason") or "?", 0) + 1
    slips = [r["entry_slip_pct"] for r in closed if isinstance(r.get("entry_slip_pct"), float)]
    diffs = [r for r in closed if isinstance(r.get("diff_usdt"), float) and abs(r["diff_usdt"]) >= 0.05]
    keep = ("pid", "coin", "status", "source", "auto", "entry_kst", "planned_entry", "entry_px", "entry_slip_pct", "qty", "exit_kst", "exit_px",
            "exit_reason", "gross_usdt", "fees_usdt", "funding_usdt", "net_usdt", "net_pct", "bot_net_usdt", "diff_usdt", "data_src")
    recent = sorted(rows, key=lambda r: str(r.get("entry_kst") or r.get("proposal_kst") or ""))[::-1][:30]
    return {"available": True, "updated": kst(mtime * 1000) if mtime else "", "total": stats(closed), "per_day": per_day,
            "reasons": reasons, "open": sum(1 for r in rows if r.get("status") == "open"),
            "unfilled": sum(1 for r in rows if r.get("status") == "unfilled"),
            "from_bot": sum(1 for r in closed if r.get("data_src") == "bot"),
            "avg_slip_pct": round(sum(slips) / len(slips), 3) if slips else None, "diff_n": len(diffs),
            "diff_sum": round(sum(r["diff_usdt"] for r in diffs), 4),
            "recent": [{k: r.get(k) for k in keep} for r in recent]}

def read_real_fills(d):
    cfg = read_bot_cfg(d)
    p = real_trades_path(d, cfg)
    rows = read_real_rows(p)
    v = real_fills_view(rows, os.path.getmtime(p) if rows is not None else None)
    v["file"] = os.path.basename(p)
    return v, rows, p

# ---------------------------------------------------------------- income ledger (2.2.0): funding + commission + realized P&L
# 단타봇F 1.3+ (whole wallet, its own key) and 스윙F 1.1+ (its coins only) write income_ledger.csv from Binance's income
# history. Botboard only reads those files (never keys, never the signed API). Both bots share ONE futures wallet, so rows
# are attributed: swing coins -> 스윙, a symbol inside a real scalp trade window (order - 1 min .. exit + 15 min) -> 단타,
# both -> 겹침 (flagged), anything else -> 기타 (manual trades etc.). TRANSFER-like rows are not P&L.
INCOME_NON_PNL = ("TRANSFER", "INTERNAL_TRANSFER", "CROSS_COLLATERAL_TRANSFER", "STRATEGY_UMFUTURES_TRANSFER",
                  "COIN_SWAP_DEPOSIT", "COIN_SWAP_WITHDRAW", "AUTO_EXCHANGE")
INCOME_CAT = {"REALIZED_PNL": "realized", "COMMISSION": "commission", "FUNDING_FEE": "funding"}
INCOME_OWNERS = ("s7f", "scalpf", "other", "overlap")
_income_cache = {}

def _read_income_file(path):
    try:
        mt = os.path.getmtime(path)
    except OSError:
        return []
    c = _income_cache.get(path)
    if c and c[0] == mt:
        return c[1]
    rows = []
    try:
        with open(path, encoding="utf-8", newline="") as f:
            for r in csv.DictReader(f):
                try:
                    rows.append({"time_ms": int(r["time_ms"]), "symbol": r.get("symbol") or "", "income_type": r.get("income_type") or "",
                                 "income_usdt": float(r.get("income_usdt") or 0), "key": r.get("key") or ""})
                except (TypeError, ValueError, KeyError):
                    continue
    except OSError:
        return []
    _income_cache[path] = (mt, rows)
    return rows

def read_income_rows(paths):
    seen, out = set(), []
    for p in paths:
        for r in _read_income_file(p):
            k = r["key"] or f'{r["income_type"]}:{r["symbol"]}:{r["time_ms"]}:{r["income_usdt"]}'
            if k in seen:
                continue
            seen.add(k); out.append(r)
    out.sort(key=lambda r: r["time_ms"])
    return out

def income_owner_fn(swing, windows):
    def f(r):
        sym = r.get("symbol") or ""
        if not sym:
            return "account"
        base = sym[:-4] if sym.endswith("USDT") else sym
        sw = base in swing
        sc = any(a <= r["time_ms"] <= b for a, b in windows.get(sym, ()))
        return "overlap" if (sw and sc) else "s7f" if sw else "scalpf" if sc else "other"
    return f

def _bucket():
    return {"realized": 0.0, "commission": 0.0, "funding": 0.0, "etc": 0.0, "net": 0.0, "n": 0}

def _badd(b, r):
    if r["income_type"] in INCOME_NON_PNL:
        return
    v = r["income_usdt"]; b[INCOME_CAT.get(r["income_type"], "etc")] += v; b["net"] += v; b["n"] += 1

def _bround(b):
    return {k: (round(v, 4) if isinstance(v, float) else v) for k, v in b.items()}

def income_sum(rows, sym=None, start=0, end=None):
    b = _bucket()
    for r in rows:
        if (sym and r["symbol"] != sym) or r["time_ms"] < start or (end is not None and r["time_ms"] > end):
            continue
        _badd(b, r)
    return _bround(b)

def income_view(rows, owner, now=None):
    """{period: {owner: bucket}} for today (since 09:00 KST = Binance UTC day), 7 days, 30 days, whole record."""
    now = int(now or time.time() * 1000)
    d0 = utc_day_start(now)
    periods = {"today": d0, "d7": d0 - 6 * DAY_MS, "d30": d0 - 29 * DAY_MS, "total": 0}
    out = {k: {o: _bucket() for o in INCOME_OWNERS + ("all",)} for k in periods}
    for r in rows:
        o = owner(r)
        if o == "account":
            continue
        for k, s in periods.items():
            if r["time_ms"] >= s:
                _badd(out[k][o], r); _badd(out[k]["all"], r)
    return {k: {o: _bround(b) for o, b in v.items()} for k, v in out.items()}

def journal_flag(t):
    """(2.2.1) Booked live scalp trade that disagrees with the exchange: exit price 0 / nothing sold (old 1.3.0 time-stop bug),
    or |journal net - income net| >= max($0.10, 2% of the trade). -> {'journal','exchange','diff','why'} or None."""
    if t.get("status") != "closed" or t.get("mode") == "dry" or not isinstance(t.get("pnl_usdt"), (int, float)):
        return None
    j = t["pnl_usdt"]; x = t.get("x")
    xn = x["net"] if x and x.get("realized") else None        # no REALIZED_PNL in the window -> nothing to compare
    px = t.get("exit_px")
    if isinstance(px, (int, float)) and px <= 0:
        return {"journal": j, "exchange": xn, "diff": round(j - xn, 4) if xn is not None else None, "why": "종료가 0"}
    if xn is not None and abs(j - xn) >= max(0.10, 0.02 * _f(t.get("usdt") or t.get("cost"), 20.0)):
        return {"journal": j, "exchange": xn, "diff": round(j - xn, 4), "why": "거래소와 차이"}
    return None

def swing_flag(row, pnl, margin, x):
    """(2.2.2) Closed live swing (S7F) trade vs exchange income over [entry-1min, exit+15min] (entry + exit commission,
    funding, realized): exit price 0 / nothing sold (fill-delay bug before 1.2) or |journal - exchange| >= max($0.10, 2% margin)."""
    xn = x["net"] if x and x.get("realized") else None
    px = row.get("price")
    if not isinstance(px, (int, float)) or px <= 0 or _f(row.get("qty")) <= 0:
        return {"journal": pnl, "exchange": xn, "diff": round(pnl - xn, 4) if xn is not None else None, "why": "종료가 0"}
    if xn is not None and abs(pnl - xn) >= max(0.10, 0.02 * (margin or 20.0)):
        return {"journal": pnl, "exchange": xn, "diff": round(pnl - xn, 4), "why": "거래소와 차이"}
    return None

def read_income(conf, bots, now=None):
    """Ledger view for /api/data + attach exchange numbers to scalp trades / open positions. Never raises."""
    now = int(now or time.time() * 1000)
    dirs = {k: os.path.expanduser(conf["bots"].get(k) or {"s7f": "~/s7bot_futures", "scalpf": "~/scalpbot_futures"}[k]) for k in FUTURE_KINDS}
    paths = [os.path.join(dirs["scalpf"], "income_ledger.csv"), os.path.join(dirs["s7f"], "income_ledger.csv")]
    rows = read_income_rows(paths)
    syncs = {}
    for k in FUTURE_KINDS:
        sj = read_json(os.path.join(dirs[k], "income_sync.json"), None)
        if sj:
            syncs[k] = {"time": str(sj.get("checked_kst") or "").replace("T", " ")[:16], "first": str(sj.get("first_kst") or "")[:10],
                        "error": redact(sj.get("error") or "")[:160] or None, "rows": sj.get("rows")}
    s7 = next((b for b in bots if b.get("kind") == "s7f"), {})
    sc = next((b for b in bots if b.get("kind") == "scalpf"), {})
    swing = set(s7.get("_coins") or [])
    windows = {}
    for sym, a, b, t, pos in sc.get("_trades") or []:
        windows.setdefault(sym, []).append((a, b))
    owner = income_owner_fn(swing, windows)
    bad = []
    for sym, a, b, t, pos in sc.get("_trades") or []:
        x = income_sum(rows, sym, a, b)
        if x["n"]:
            t["x"] = x
            if pos is not None:
                pos["funding_paid"] = x["funding"]
        f = journal_flag(t)
        if f:
            t["x_flag"] = f; bad.append(dict(f, bot="scalpf", coin=t.get("_coin") or sym.replace("USDT", ""), exit_kst=kst(t["exit_ms"]) if t.get("exit_ms") else ""))
        t.pop("_coin", None)
    for sym, a, b, margin, pnl, row in s7.get("_strades") or []:
        x = income_sum(rows, sym, a, b) if rows else None
        f = swing_flag(row, pnl, margin, x if x and x["n"] else None)
        if f:
            row["x_flag"] = f; bad.append(dict(f, bot="s7f", coin=row.get("coin"), exit_kst=row.get("t") or ""))
    out = {"available": bool(rows), "sync": syncs, "first": min([r["time_ms"] for r in rows] or [0]), "mismatch": bad}
    out["first_kst"] = kst(out["first"]) if out["first"] else ""
    if rows:
        out["periods"] = income_view(rows, owner, now)
        out["overlap"] = out["periods"]["total"]["overlap"]["n"] > 0
    real = [r for r in (sc.get("_pnlrows") or []) if r.get("kind") == "real"]
    out["calendar"] = scalpf_calendar(rows, owner, real, datetime.fromtimestamp(now / 1000, KST))
    return out


# ---------------------------------------------------------------- (2.6.0) 단타 월간 달력: 거래소 실현 손익(있으면) + 일지 승률, 한국 시간 0시 기준
# Binance 앱 자산 리포트와 같은 달력. "오늘"은 한국 날짜(0시~24시)이고, 거래소 카드의 오늘(09:00 KST=UTC 0시)과는 다르다.
# Trade PNL = REALIZED_PNL only (수수료·펀딩은 net 에만). 승률 = 그날 실제 종료 건 중 이익 건 (미체결·가상 제외).
CAL_SRC_LABEL = {
    "income": "거래소 실현 손익(단타 귀속, income_ledger) · 날짜는 한국 시간 0시 기준 · 승률은 단타 일지 실제 종료 건",
    "journal": "단타 일지 실제 체결 손익(가상 결과 아님) · 날짜는 한국 시간 0시 기준",
}

def kst_day(ms):
    """Civil date in KST for a unix-ms timestamp, 'YYYY-MM-DD'."""
    return datetime.fromtimestamp(ms / 1000, KST).strftime("%Y-%m-%d") if ms else ""

def _cal_empty():
    return {"pnl": 0.0, "net": 0.0, "closed": 0, "win": 0, "income_n": 0}

def _cal_sum(days, keys):
    pnl = net = closed = win = n = 0
    for k in keys:
        d = days.get(k)
        if not d:
            continue
        n += 1; pnl += d["pnl"]; net += d["net"]; closed += d["closed"]; win += d["win"]
    return {"days_traded": n, "closed": closed, "win": win,
            "winrate": round(win / closed * 100, 1) if closed else None,
            "pnl": round(pnl, 2), "net": round(net, 2)}

def _cal_keys_between(start, end):
    """Inclusive YYYY-MM-DD range in KST civil dates."""
    a = datetime.fromisoformat(start).replace(tzinfo=KST)
    b = datetime.fromisoformat(end).replace(tzinfo=KST)
    out = []
    while a <= b:
        out.append(a.strftime("%Y-%m-%d")); a += timedelta(days=1)
    return out

def scalpf_calendar(income_rows, owner_fn, real_rows, now=None):
    """Monthly calendar payload for the 단타 선물 tab (and a compact copy on 요약).
    Prefer exchange REALIZED_PNL attributed to scalpf for $ PnL; always take win/closed from
    journal real (filled+closed) rows. Day boundary is KST midnight, not Binance 09:00."""
    now = now or now_kst()
    today = now.strftime("%Y-%m-%d")
    days = {}
    has_realized = False
    if income_rows:
        for r in income_rows:
            if r.get("income_type") in INCOME_NON_PNL:
                continue
            o = owner_fn(r) if owner_fn else "scalpf"
            if o != "scalpf":
                continue
            key = kst_day(r.get("time_ms"))
            if not key:
                continue
            b = days.setdefault(key, _cal_empty())
            v = float(r.get("income_usdt") or 0)
            cat = INCOME_CAT.get(r.get("income_type"), "etc")
            if cat == "realized":
                b["pnl"] += v; b["income_n"] += 1; has_realized = True
            b["net"] += v
    source = "income" if has_realized else "journal"
    for r in real_rows or []:
        if r.get("kind") not in (None, "real"):
            continue
        key = kst_day(r.get("ms"))
        if not key:
            continue
        b = days.setdefault(key, _cal_empty())
        b["closed"] += 1
        usd = r.get("usd"); pct = r.get("pct")
        won = (isinstance(usd, (int, float)) and usd > 0) or (usd in (None, 0) and isinstance(pct, (int, float)) and pct > 0)
        if won:
            b["win"] += 1
        if source == "journal":
            if isinstance(usd, (int, float)):
                b["pnl"] += usd; b["net"] += usd
    out_days = {}
    for k, b in days.items():
        if source == "income" and b["income_n"] == 0 and b["closed"] == 0:
            continue
        if source == "journal" and b["closed"] == 0:
            continue
        out_days[k] = {"pnl": round(b["pnl"], 2), "net": round(b["net"], 2),
                       "closed": b["closed"], "win": b["win"],
                       "winrate": round(b["win"] / b["closed"] * 100, 1) if b["closed"] else None}
    d7_start = (now - timedelta(days=6)).strftime("%Y-%m-%d")
    return {"source": source, "source_label": CAL_SRC_LABEL[source],
            "day_boundary": "kst_midnight", "now": today,
            "days": out_days, "d7": _cal_sum(out_days, _cal_keys_between(d7_start, today))}

# ---------------------------------------------------------------- account (Binance-app style asset card, 2.1.0)
# 단타봇F 1.1.2+ writes ~/scalpbot_futures/account_snapshot.json (every 5 min) + account_history.csv. Botboard only reads
# those files (never API keys). P&L = margin-balance change - net transfers (deposits/withdrawals), like the Binance app.
# "Today" resets at 00:00 UTC = 09:00 KST (Binance).
_hist_cache = {}

def _read_account_history(path):
    try:
        st = os.stat(path)
    except OSError:
        return []
    key = (st.st_mtime_ns, st.st_size)
    c = _hist_cache.get(path)
    if c and c[0] == key:
        return c[1]
    rows = []
    with open(path, encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            try:
                rows.append((int(r["time_ms"]), float(r["margin_balance"]), float(r["wallet_balance"]),
                             float(r["unrealized_pnl"]), float(r.get("net_transfers") or 0)))
            except (KeyError, TypeError, ValueError):
                continue
    rows.sort()
    _hist_cache[path] = (key, rows)
    return rows

def utc_day_start(ms):
    return (int(ms) // DAY_MS) * DAY_MS

def _pnl_since(rows, start_ms, now_eq, now_net):
    """P&L from the last history row at/before start_ms (or the first row if history starts later) to now."""
    if not rows:
        return None
    base = None
    for r in rows:
        if r[0] <= start_ms:
            base = r
        else:
            break
    partial = base is None
    if base is None:
        base = rows[0]
    dnet = now_net - base[4]
    pnl = (now_eq - base[1]) - dnet
    denom = base[1] + max(0.0, dnet)
    return {"pnl": round(pnl, 2), "pct": round(pnl / denom * 100, 2) if denom > 0 else None, "from": kst(base[0]),
            "partial": partial, "base": round(base[1], 2), "net_transfers": round(dnet, 2)}

def _downsample(pts, n=360):
    if len(pts) <= n:
        return pts
    step = len(pts) / float(n)
    out = [pts[int(i * step)] for i in range(n)]
    if out[-1] != pts[-1]:
        out.append(pts[-1])
    return out

def read_account(conf, now=None):
    jp = os.path.expanduser(conf.get("account_snapshot") or DEFAULT_CONF["account_snapshot"])
    snap = read_json(jp, None)
    if not isinstance(snap, dict) or "margin_balance" not in snap:
        return {"available": False, "path": jp}
    if not _f(snap.get("time_ms")):
        return {"available": False, "path": jp, "error": "계좌 스냅샷 형식이 이상해요 (time_ms 없음)"}
    now = int(now or time.time() * 1000)
    hist_name = os.path.basename(str(snap.get("history_file") or "account_history.csv"))   # same folder only
    rows = _read_account_history(os.path.join(os.path.dirname(jp), hist_name))
    eq, net = _f(snap.get("margin_balance")), _f((snap.get("transfers") or {}).get("net"))
    t = int(snap.get("time_ms") or 0)
    if not rows or rows[-1][0] < t:
        rows = rows + [(t, eq, _f(snap.get("wallet_balance")), _f(snap.get("unrealized_pnl")), net)]
    today0 = utc_day_start(now)
    out = {"available": True, "time": kst(t), "age_min": round((now - t) / 60000, 1) if t else None,
           "stale": (now - t) > 20 * 60_000, "error": redact(snap.get("error"))[:200] if snap.get("error") else None,
           "equity": round(eq, 2), "wallet": round(_f(snap.get("wallet_balance")), 2), "upnl": round(_f(snap.get("unrealized_pnl")), 2),
           "available_balance": round(_f(snap.get("available_balance")), 2),
           "today": _pnl_since(rows, today0, eq, net), "d7": _pnl_since(rows, today0 - 6 * DAY_MS, eq, net),
           "d30": _pnl_since(rows, today0 - 29 * DAY_MS, eq, net), "total": _pnl_since(rows, rows[0][0], eq, net),
           "since": kst(rows[0][0]), "net_transfers_total": round(net - rows[0][4], 2), "today_reset": "09:00 KST (UTC 00:00)",
           "transfers_recent": [{"t": kst(x.get("time_ms")), "amount": round(_f(x.get("amount")), 2)}
                                for x in ((snap.get("transfers") or {}).get("recent") or [])[-5:]]}
    out["equity_curve"] = _downsample([[r[0], round(r[1], 2)] for r in rows if r[0] >= now - 30 * DAY_MS])
    daily = []                                        # Binance-style daily P&L, last 7 UTC days (09:00 KST boundaries)
    for i in range(6, -1, -1):
        d0 = today0 - i * DAY_MS; d1 = d0 + DAY_MS
        inside = [r for r in rows if r[0] <= min(d1, now)]
        if not inside or inside[-1][0] < d0 and i:
            continue
        e = inside[-1]
        p = _pnl_since(rows, d0, e[1], e[4])
        if p:
            daily.append({"day": datetime.fromtimestamp(d0 / 1000, KST).strftime("%m/%d"), "pnl": p["pnl"], "pct": p["pct"], "partial": p["partial"]})
    out["daily"] = daily
    return out

STOCK_LIMITS = {"entries_per_day": 2, "test_krw": {"kr": 500_000, "us": 300_000},
                "note": "시장마다 하루 2번까지 · 시험 규모 한국 50만 원, 미국 30만 원"}

def read_stock(conf):
    """Toss stock bot (built in another PR). Optional summary.json / state.json. Missing file = not connected."""
    conf = conf or {}
    d = os.path.expanduser((conf.get("bots") or {}).get("stock") or "~/stockbot_toss")
    explicit = str(conf.get("stock_summary") or "").strip()
    cands = ([os.path.expanduser(explicit)] if explicit else []) + [os.path.join(d, "summary.json"), os.path.join(d, "state.json")]
    base = {"connected": False, "note": "아직 연결 안 됨", "limits": STOCK_LIMITS, "dir": d,
            "kr": {"label": "한국"}, "us": {"label": "미국"}}
    path = next((p for p in cands if p and os.path.isfile(p)), None)
    if not path:
        return base
    raw = read_json(path, None)
    if not isinstance(raw, dict):
        base["note"] = "요약 파일은 있지만 내용 형식이 달라요."
        base["file"] = os.path.basename(path)
        return base
    def side(key, label):
        s = raw.get(key) if isinstance(raw.get(key), dict) else {}
        pos = []
        for p in (s.get("positions") or [])[:8]:
            if not isinstance(p, dict):
                continue
            pos.append({"name": str(p.get("name") or p.get("symbol") or "")[:40],
                        "qty": p.get("qty") if _num_ok(p.get("qty")) else None,
                        "pnl_krw": round(float(p["pnl_krw"]), 0) if _num_ok(p.get("pnl_krw")) else None})
        return {"label": label,
                "equity_krw": round(float(s["equity_krw"]), 0) if _num_ok(s.get("equity_krw")) else None,
                "pnl_krw": round(float(s["pnl_krw"]), 0) if _num_ok(s.get("pnl_krw")) else None,
                "entries_today": int(s["entries_today"]) if _num_ok(s.get("entries_today")) else None,
                "positions": pos}
    base.update(connected=True, file=os.path.basename(path), updated=str(raw.get("updated") or "")[:32],
                kr=side("kr", "한국"), us=side("us", "미국"), note=str(raw.get("note") or "연결됨")[:160])
    return base

