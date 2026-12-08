import csv, hashlib, hmac, http.server, io, json, os, re, secrets, socketserver, subprocess, sys, tempfile, threading, time
import urllib.error, urllib.parse, urllib.request
from datetime import datetime, timezone, timedelta
import bb.runtime as rt
from bb.runtime import KST, DAY_MS, VERSION
from bb.config import *
from bb.util import *
# ---------------------------------------------------------------- (2.8.0) 자금 · 출금 기록
# 출금·입금은 사람이 봇보드에서 적고(capital_ledger.json, 서버 전용 파일·저장소에 안 올라가고 update.sh 도 안 건드려요),
# 손익 계산에서는 '거래 손실'이 아니라 자금 이동으로만 다뤄요:
#   진짜 누적 손익 = 현재 잔고 + 총 출금 - 시작 자본 - 총 추가 입금
# 달력·기간별 손익은 거래/거래소 실현 손익 기록으로 만들어서 출금과 무관하고, 자산 추이 그래프만 출금을 더한 보정선을 따로 그려요.
# 월별 손익 = (월말 잔고 - 월초 잔고) + 그 달 출금 - 그 달 입금  (잔고 기록 account_history.csv 가 ~60일만 남아서, 끝난 달의 잔고는 한 번 저장해 둬요).
# 출금 안내: 이익이 난 달만, 앞선 손실 이월분을 먼저 메운 뒤 남는 이익의 50% (월 정기 출금).
#           시작 자본(+추가 입금)의 2배를 (잔고 + 총 출금)으로 판단해 넘으면 잔고의 20% (목표 달성 출금, 1회).
# 안전: 단타 1회 금액 x 동시 건수 x 1.01 (필요 증거금)은 항상 지갑에 남겨야 해서 '안전 출금 한도'로 제안액을 깎아요.
START_CAPITAL_DEFAULT = 2338.0
TARGET_MULT = 2.0
MONTHLY_RATIO = 0.5
TARGET_RATIO = 0.2
rt.LEDGER_DIR = rt.HERE
LEDGER_LOCK = threading.Lock()
LEDGER_MAX = 500
AMOUNT_MIN, AMOUNT_MAX = 0.01, 1_000_000.0
W_KINDS = {"monthly": "월 정기", "target": "목표 달성", "other": "기타"}

def ledger_path(conf):
    return os.path.expanduser((conf or {}).get("capital_ledger") or os.path.join(rt.LEDGER_DIR, "capital_ledger.json"))

def _clean_entries(v, kinds):
    out = []
    for e in v if isinstance(v, list) else []:
        if not isinstance(e, dict) or not _num_ok(e.get("amount")) or not _num_ok(e.get("time_ms")):
            continue
        k = e.get("kind") if e.get("kind") in kinds else "other"
        out.append({"id": str(e.get("id") or "")[:24], "time_ms": int(e["time_ms"]), "date": str(e.get("date") or "")[:10],
                    "amount": round(float(e["amount"]), 2), "memo": re.sub(r"[\x00-\x1f\x7f]+", " ", str(e.get("memo") or "")).strip()[:60],
                    "kind": k, "created": str(e.get("created") or "")[:20]})
    return out

def read_ledger(path):
    """-> (ledger dict, error or None). Missing file = empty ledger, no error. Unreadable file = empty ledger + error (never overwritten)."""
    led = {"start_capital": None, "withdrawals": [], "deposits": [], "months": {}}
    if not os.path.exists(path):
        return led, None
    try:
        with open(path, encoding="utf-8") as f:
            raw = json.loads(f.read(2_000_000))
        assert isinstance(raw, dict)
    except Exception as e:
        return led, f"출금 기록 파일을 못 읽었어요 ({type(e).__name__}). 서버에서 {os.path.basename(path)} 를 확인해 주세요 (덮어쓰지 않아요)."
    sc = raw.get("start_capital")
    led["start_capital"] = round(float(sc), 2) if _num_ok(sc) and sc > 0 else None
    led["withdrawals"] = sorted(_clean_entries(raw.get("withdrawals"), W_KINDS), key=lambda e: e["time_ms"])
    led["deposits"] = sorted(_clean_entries(raw.get("deposits"), ("other",)), key=lambda e: e["time_ms"])
    months = {}
    for ym, m in (raw.get("months") or {}).items() if isinstance(raw.get("months"), dict) else []:
        if re.fullmatch(r"\d{4}-\d\d", str(ym)) and isinstance(m, dict) and all(_num_ok(m.get(k)) for k in ("base", "end", "base_ms", "end_ms")):
            months[ym] = {"base": float(m["base"]), "end": float(m["end"]), "base_ms": int(m["base_ms"]), "end_ms": int(m["end_ms"]), "partial": bool(m.get("partial"))}
    led["months"] = months
    return led, None

def write_ledger(path, led):
    d = os.path.dirname(path) or "."
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".capital_ledger.", suffix=".tmp", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "start_capital": led.get("start_capital"), "withdrawals": led["withdrawals"], "deposits": led["deposits"],
                       "months": led["months"]}, f, ensure_ascii=False, indent=1); f.write("\n"); f.flush(); os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise

def update_ledger(path, fn):
    """Read-modify-write under one lock. Refuses to touch a ledger file it cannot parse."""
    with LEDGER_LOCK:
        led, err = read_ledger(path)
        if err:
            raise ActionError(err, 500)
        res = fn(led)
        write_ledger(path, led)
        return res

def start_capital(conf, led):
    sc = (led or {}).get("start_capital")
    if _num_ok(sc) and sc > 0:
        return float(sc)
    c = (conf or {}).get("start_capital")
    return float(c) if _num_ok(c) and c > 0 else START_CAPITAL_DEFAULT

def parse_entry(body, now=None, kinds=W_KINDS):
    """Validate one withdrawal/deposit from the page. -> entry dict. Raises ActionError (Korean)."""
    now = now or now_kst()
    ds = str(body.get("date") or now.strftime("%Y-%m-%d"))[:10]
    try:
        d = datetime.strptime(ds, "%Y-%m-%d").replace(tzinfo=KST)
    except ValueError:
        raise ActionError("날짜는 2026-12-03 처럼 넣어 주세요.")
    if d.date() > now.date():
        raise ActionError("미래 날짜는 기록할 수 없어요. 실제로 한 날짜를 넣어 주세요.")
    if d.year < 2020:
        raise ActionError("날짜가 너무 오래됐어요.")
    amt = _num(body.get("amount"), "금액")
    if not AMOUNT_MIN <= amt <= AMOUNT_MAX:
        raise ActionError(f"금액은 ${AMOUNT_MIN:g} ~ ${AMOUNT_MAX:,.0f} 사이로 넣어 주세요 (달러, 오타 방지).")
    memo = re.sub(r"[\x00-\x1f\x7f]+", " ", str(body.get("memo") or "")).strip()[:60]
    kind = body.get("kind") or ("other")
    if kind not in kinds:
        raise ActionError("구분은 월 정기·목표 달성·기타 중 하나예요.")
    t = int(now.timestamp() * 1000) if d.date() == now.date() else int(d.replace(hour=12).timestamp() * 1000)
    return {"id": secrets.token_hex(5), "time_ms": t, "date": ds, "amount": round(amt, 2), "memo": memo, "kind": kind, "created": now.strftime("%Y-%m-%d %H:%M")}

def month_bounds(ym):
    y, m = int(ym[:4]), int(ym[5:7])
    a = datetime(y, m, 1, tzinfo=KST)
    b = datetime(y + (m == 12), m % 12 + 1, 1, tzinfo=KST)
    return int(a.timestamp() * 1000), int(b.timestamp() * 1000)

def month_key(ms):
    return datetime.fromtimestamp(ms / 1000, KST).strftime("%Y-%m")

def month_marks_from_history(rows, now_ms):
    """Account history rows (time_ms, margin_balance, ...) -> {ym: {base, end, base_ms, end_ms, partial, done}} for every KST month the history touches."""
    out = {}
    if not rows:
        return out
    ym = month_key(rows[0][0]); last = month_key(now_ms)
    while ym <= last:
        a, b = month_bounds(ym)
        before = [r for r in rows if r[0] <= a]
        inside = [r for r in rows if a < r[0] <= min(b, now_ms)]
        if before:
            base, partial = before[-1], False
        elif inside:
            base, partial = inside[0], True
        else:
            base = None
        endrows = [r for r in rows if r[0] <= min(b, now_ms)]
        if base is not None and endrows and endrows[-1][0] >= base[0]:
            e = endrows[-1]
            out[ym] = {"base": round(base[1], 2), "end": round(e[1], 2), "base_ms": base[0], "end_ms": e[0], "partial": partial, "done": b <= now_ms}
        ym = month_key(b + DAY_MS)
    return out

def _sum_in(entries, a, b):
    return round(sum(e["amount"] for e in entries if a < e["time_ms"] <= b), 2)

# 선물 지갑으로 들어온 돈(현물↔선물 이체)은 income 의 TRANSFER 계열이다. 월 잔고가 그 금액만큼 뛰어도 거래 손익이 아니다.
_EXCHANGE_FLOW_TYPES = (
    "TRANSFER", "INTERNAL_TRANSFER", "CROSS_COLLATERAL_TRANSFER", "STRATEGY_UMFUTURES_TRANSFER",
    "COIN_SWAP_DEPOSIT", "COIN_SWAP_WITHDRAW",
)

def history_transfer_events(rows):
    """account_history.csv 의 누적 net_transfers 가 변한 만큼을 이체 한 건으로. + 는 선물 지갑으로 들어온 돈."""
    out, prev = [], None
    for r in rows or []:
        if not r or len(r) < 5 or not _num_ok(r[4]):
            continue
        net = float(r[4])
        if prev is not None:
            d = round(net - prev, 2)
            if abs(d) >= 0.01:
                out.append({"time_ms": int(r[0]), "amount": d, "source": "history"})
        prev = net
    return out

def income_transfer_events(rows):
    out, seen = [], set()
    for r in rows or []:
        if not isinstance(r, dict) or r.get("income_type") not in _EXCHANGE_FLOW_TYPES:
            continue
        if not _num_ok(r.get("income_usdt")) or not _num_ok(r.get("time_ms")):
            continue
        amt = round(float(r["income_usdt"]), 2)
        if abs(amt) < 0.01:
            continue
        k = (int(r["time_ms"]), amt)
        if k in seen:
            continue
        seen.add(k)
        out.append({"time_ms": int(r["time_ms"]), "amount": amt, "source": "income"})
    return out

def merge_transfer_events(income_events, hist_events):
    """같은 금액은 한 번만. income 시각을 남기고, income 에 없는 변화만 history 에서 더해요."""
    pool = [dict(t) for t in income_events or []]
    used = set()
    extra = []
    for h in hist_events or []:
        best, best_dt = None, None
        for i, inc in enumerate(pool):
            if i in used or abs(inc["amount"] - h["amount"]) > 0.05:
                continue
            dt = abs(inc["time_ms"] - h["time_ms"])
            if best is None or dt < best_dt:
                best, best_dt = i, dt
        if best is not None:
            used.add(best)
        else:
            extra.append(dict(h))
    return pool + extra

def _consume_matching(pool, time_ms, signed_amount):
    best, best_dt, ym = None, None, month_key(time_ms)
    for i, t in enumerate(pool):
        if abs(t["amount"] - signed_amount) > 0.05 or month_key(t["time_ms"]) != ym:
            continue
        dt = abs(t["time_ms"] - time_ms)
        if best is None or dt < best_dt:
            best, best_dt = i, dt
    if best is not None:
        pool.pop(best)

def unmatched_exchange_flows(flows, led):
    """직접 적은 입금·출금과 같은 달·같은 금액의 거래소 이체는 빼요. 화면에서 적은 값이 그 이체를 대신해요."""
    pool = [dict(t) for t in flows or []]
    for e in (led or {}).get("deposits") or []:
        _consume_matching(pool, e["time_ms"], e["amount"])
    for e in (led or {}).get("withdrawals") or []:
        _consume_matching(pool, e["time_ms"], -e["amount"])
    return pool

def monthly_guide(led, marks, flows=None):
    """Month rows (oldest first) with loss carry-forward.

    A month's profit = end - base + withdrawals - deposits, inside (base_ms, end_ms].
    withdrawals/deposits are the manual ledger plus exchange transfers (futures wallet in/out)
    that the ledger does not already record. A deposit makes the balance jump without being profit.
    Finished months come from the saved marks (ledger) first, then the live history; the current month is in progress.
    """
    flows = flows or []
    months = {}
    for ym, m in (led.get("months") or {}).items():
        months[ym] = dict(m, done=True)
    for ym, m in marks.items():
        if ym not in months or not m["done"]:
            months[ym] = m
    rows, carry = [], 0.0
    for ym in sorted(months):
        m = months[ym]
        a, b = m["base_ms"], m["end_ms"]
        auto_in = round(sum(t["amount"] for t in flows if t["amount"] > 0 and a < t["time_ms"] <= b), 2)
        auto_out = round(sum(-t["amount"] for t in flows if t["amount"] < 0 and a < t["time_ms"] <= b), 2)
        w = round(_sum_in(led["withdrawals"], a, b) + auto_out, 2)
        dp = round(_sum_in(led["deposits"], a, b) + auto_in, 2)
        pnl = round(m["end"] - m["base"] + w - dp, 2)
        carry_in = round(carry, 2); used = 0.0; eligible = 0.0
        if pnl <= 0:
            carry = round(carry - pnl, 2)
        else:
            used = round(min(carry, pnl), 2); carry = round(carry - used, 2); eligible = round(pnl - used, 2)
        rows.append({"ym": ym, "pnl": pnl, "base": m["base"], "end": m["end"], "withdrawn": w, "deposited": dp,
                     "auto_deposited": auto_in, "auto_withdrawn": auto_out, "partial": bool(m.get("partial")),
                     "done": bool(m.get("done")), "carry_in": carry_in, "carry_out": carry, "eligible": eligible,
                     "suggest": round(eligible * MONTHLY_RATIO, 2)})
    return rows

def safe_withdrawable(account, controls):
    """Most that can leave the wallet while 단타F can still open per_trade x max_open (x1.01 margin). Same rule as the save-time check
    (usable = available + money already in 단타 trades), and never more than the cash that is actually free (available)."""
    try:
        v = (controls or {}).get("values") or {}
        per, n = float(v.get("per_trade_usdt")), float(v.get("max_open_trades"))
        avail = float((account or {}).get("available_balance"))
        so = float(((controls or {}).get("scalp_open") or {}).get("usdt") or 0)
    except (TypeError, ValueError):
        return None
    if not (account or {}).get("available") or per <= 0 or n <= 0:
        return None
    req = round(per * n * SIZE_BUFFER, 2)
    usable = round(avail + so, 2)
    return {"required": req, "usable": usable, "available": round(avail, 2), "per_trade": per, "max_open": int(n),
            "safe": round(max(0.0, min(avail, usable - req)), 2)}

def capital_view(conf, led, account, controls, hist_rows, now=None, transfers=None):
    """Everything the 자금·출금 card shows. Pure given its inputs.

    transfers: income-ledger rows already narrowed to wallet transfers ({time_ms, amount}, + into futures).
    History net_transfers is merged in. Lifetime P&L stays balance + manual withdrawals - start - manual deposits
    (the declared start capital already is the money put in). Exchange transfers fix the monthly table only,
    and the suggested withdrawal is never larger than that lifetime profit.
    """
    now = now or now_kst(); now_ms = int(now.timestamp() * 1000)
    start = start_capital(conf, led)
    W = round(sum(e["amount"] for e in led["withdrawals"]), 2); D = round(sum(e["amount"] for e in led["deposits"]), 2)
    bal = account.get("equity") if account and account.get("available") else None
    invested = round(start + D, 2)
    flows = unmatched_exchange_flows(merge_transfer_events(transfers or [], history_transfer_events(hist_rows)), led)
    out = {"start": round(start, 2), "deposits_total": D, "invested": invested, "withdrawn_total": W, "balance": bal,
           "withdrawals": led["withdrawals"][::-1][:100], "deposit_list": led["deposits"][::-1][:100], "kinds": W_KINDS,
           "balance_time": account.get("time") if account else None, "today": now.strftime("%Y-%m-%d"),
           "exchange_transfers": account.get("net_transfers_total") if account and account.get("available") else None,
           "exchange_since": (account or {}).get("since"), "exchange_flows": flows}
    if flows:
        inn = round(sum(t["amount"] for t in flows if t["amount"] > 0), 2)
        outn = round(sum(-t["amount"] for t in flows if t["amount"] < 0), 2)
        bits = []
        if inn:
            bits.append(f"입금 ${inn:,.2f}")
        if outn:
            bits.append(f"출금 ${outn:,.2f}")
        out["exchange_note"] = ("바이낸스 선물 이체 " + " · ".join(bits)
                                + " 는 그 달 손익에서 뺐어요 (거래 이익이 아님). 직접 적은 같은 달·같은 금액은 한 번만 계산해요.")
    marks = month_marks_from_history(hist_rows, now_ms)
    out["months"] = monthly_guide(led, marks, flows)
    sw = safe_withdrawable(account, controls)
    out["safe"] = sw
    if bal is None:
        out.update(total=None, pnl=None, pnl_pct=None, target=round(invested * TARGET_MULT, 2), target_reached=False, suggest=None)
        return out
    total = round(bal + W, 2); pnl = round(total - invested, 2)
    target = round(invested * TARGET_MULT, 2)
    out.update(total=total, pnl=pnl, pnl_pct=round(pnl / invested * 100, 2) if invested > 0 else None, target=target,
               target_progress=round(total / target * 100, 1) if target > 0 else None)
    done_rows = [r for r in out["months"] if r["done"]]
    bases = [m["base_ms"] for m in ((led["months"].get(r["ym"]) or marks.get(r["ym"])) for r in done_rows) if m]
    t0 = min(bases) if bases else None
    owed = round(sum(r["suggest"] for r in done_rows), 2)
    got = round(sum(e["amount"] for e in led["withdrawals"] if e["kind"] == "monthly" and t0 is not None and e["time_ms"] > t0), 2)
    monthly_left = round(max(0.0, owed - got), 2) if t0 is not None else 0.0
    reached = total >= target - 1e-9
    target_done = any(e["kind"] == "target" for e in led["withdrawals"])
    target_amt = round(bal * TARGET_RATIO, 2) if reached and not target_done else 0.0
    want = round(monthly_left + target_amt, 2)
    cap = sw["safe"] if sw else None
    sug = round(min(want, cap), 2) if cap is not None else want
    pnl_capped = False
    if pnl is not None and sug > max(0.0, pnl) + 1e-9:
        sug = round(max(0.0, pnl), 2)
        pnl_capped = True
    cur = out["months"][-1] if out["months"] and not out["months"][-1]["done"] else None
    out["suggest"] = {"monthly_owed": owed, "monthly_taken": got, "monthly_left": monthly_left, "target_reached": reached, "target_done": target_done,
                      "target_amount": target_amt, "wanted": want, "amount": sug, "capped": cap is not None and want > cap + 1e-9,
                      "pnl_capped": pnl_capped,
                      "current_month": cur, "history_note": None if done_rows else "끝난 달 기록이 아직 없어서 월 정기 제안은 다음 달부터 계산돼요 (이번 달은 아래 '진행 중'으로 미리 보여요)."}
    return out

def freeze_done_months(path, led, marks):
    """Persist the balances of FINISHED months once (the history file only keeps ~60 days). Failure never breaks the page."""
    new = {ym: {k: m[k] for k in ("base", "end", "base_ms", "end_ms", "partial")} for ym, m in marks.items() if m["done"] and ym not in led["months"]}
    if not new:
        return False
    try:
        update_ledger(path, lambda l: l["months"].update({ym: v for ym, v in new.items() if ym not in l["months"]}))
        led["months"].update(new)
        return True
    except Exception:
        return False

def account_hist_rows(conf):
    from bb.collectors import _read_account_history
    jp = os.path.expanduser(conf.get("account_snapshot") or DEFAULT_CONF["account_snapshot"])
    snap = read_json(jp, None)
    if not isinstance(snap, dict):
        return []
    hist = os.path.join(os.path.dirname(jp), os.path.basename(str(snap.get("history_file") or "account_history.csv")))
    try:
        return list(_read_account_history(hist))
    except Exception:
        return []

def load_income_transfer_events(conf):
    """단타·스윙 income_ledger.csv 의 이체만. 키는 읽지 않아요. 실패하면 빈 목록 (history 의 net_transfers 로 충분할 수 있어요)."""
    try:
        from bb.collectors import read_income_rows
        bots = (conf or {}).get("bots") or {}
        paths = []
        for key, default in (("scalpf", "~/scalpbot_futures"), ("s7f", "~/s7bot_futures")):
            d = os.path.expanduser(bots.get(key) or default)
            paths.append(os.path.join(d, "income_ledger.csv"))
        return income_transfer_events(read_income_rows(paths))
    except Exception:
        return []

def read_capital(conf, account, bots, now=None):
    """collect() part. Never raises. Adds account['equity_curve_adj'] (잔고 + 출금 누계 - 입금 누계: 출금이 손실처럼 안 보이는 선)."""
    path = ledger_path(conf)
    led, err = read_ledger(path)
    rows = account_hist_rows(conf)
    xfers = load_income_transfer_events(conf)
    sc = next((b for b in bots if b.get("kind") == "scalpf"), {})
    view = capital_view(conf, led, account, sc.get("controls"), rows, now, xfers)
    if not err:
        marks = month_marks_from_history(rows, int((now or now_kst()).timestamp() * 1000))
        if freeze_done_months(path, led, marks):
            view = capital_view(conf, led, account, sc.get("controls"), rows, now, xfers)
    view["error"] = err
    flows = view.get("exchange_flows") or []
    if account and account.get("equity_curve") and (led["withdrawals"] or led["deposits"] or flows):
        ev = sorted([(e["time_ms"], e["amount"]) for e in led["withdrawals"]] + [(e["time_ms"], -e["amount"]) for e in led["deposits"]]
                    + [(t["time_ms"], -t["amount"]) for t in flows])
        adj, k, cum = [], 0, 0.0
        for t, v in account["equity_curve"]:
            while k < len(ev) and ev[k][0] <= t:
                cum += ev[k][1]; k += 1
            adj.append([t, round(v + cum, 2)])
        account["equity_curve_adj"] = adj
    return view

def _capital_msg(kind, e, view_total=None):
    return f"{'출금' if kind == 'w' else '입금'} 기록: {e['date']} ${e['amount']:,.2f}" + (f" ({e['memo']})" if e["memo"] else "")

def do_capital(conf, body, now=None):
    from bb.actions import bot_dir, current_settings
    from bb.collectors import read_bot_cfg, pick_mode_f, scalp_open_money, read_account
    """POST /api/capital: add_withdrawal | add_deposit | delete | set_start. Only touches capital_ledger.json (no bot, no exchange)."""
    act = str(body.get("action") or "")
    path = ledger_path(conf)
    now = now or now_kst()
    if act in ("add_withdrawal", "add_deposit"):
        w = act == "add_withdrawal"
        e = parse_entry(body, now, W_KINDS if w else ("other",))
        def f(led):
            lst = led["withdrawals" if w else "deposits"]
            if len(lst) >= LEDGER_MAX:
                raise ActionError(f"기록이 {LEDGER_MAX}건을 넘었어요. 서버의 capital_ledger.json 을 정리해 주세요.")
            lst.append(e); lst.sort(key=lambda x: x["time_ms"])
        update_ledger(path, f)
        msg = _capital_msg("w" if w else "d", e)
        if w:        # does the wallet still cover 단타 1회 x 동시? (경고만; 이미 출금한 걸 적는 거라 막지는 않아요)
            try:
                d = bot_dir(conf, "scalpf"); cfg = read_bot_cfg(d); st = read_json(pick_mode_f(d, cfg, "state", ".json")[3], None)
                ctl = {"values": current_settings("scalpf", cfg), "scalp_open": scalp_open_money(st)}
                sw = safe_withdrawable(read_account(conf), ctl)
                if sw and sw["usable"] < sw["required"] - 1e-9:
                    msg += (f" ⚠️ 지금 보유금 ${sw['usable']:,.2f} 가 단타 필요 증거금 ${sw['required']:,.2f} (1회 ${sw['per_trade']:g} × 동시 {sw['max_open']}건 × 1.01) 보다 적어요. "
                            "스냅샷이 아직 출금 전 값이면 5분 뒤 다시 확인하고, 계속 부족하면 1회 금액·동시 건수를 줄이거나 입금해 주세요.")
            except Exception:
                pass
        return {"ok": True, "message": msg + ". 손익 계산에서는 거래 손실이 아니라 출금으로 빼요."}
    if act == "delete":
        which = str(body.get("kind") or "withdrawal"); eid = str(body.get("id") or "")[:24]
        if which not in ("withdrawal", "deposit") or not re.fullmatch(r"[0-9a-f]{6,24}|[A-Za-z0-9_-]{1,24}", eid):
            raise ActionError("지울 기록을 찾을 수 없어요.")
        def g(led):
            key = "withdrawals" if which == "withdrawal" else "deposits"
            n = len(led[key]); led[key] = [x for x in led[key] if x["id"] != eid]
            if len(led[key]) == n:
                raise ActionError("지울 기록을 찾을 수 없어요 (이미 지웠을 수 있어요).", 404)
        update_ledger(path, g)
        return {"ok": True, "message": "기록을 지웠어요."}
    if act == "set_start":
        x = _num(body.get("start_capital"), "시작 자본")
        if not 1.0 <= x <= AMOUNT_MAX:
            raise ActionError(f"시작 자본은 $1 ~ ${AMOUNT_MAX:,.0f} 사이로 넣어 주세요.")
        update_ledger(path, lambda led: led.__setitem__("start_capital", round(x, 2)))
        return {"ok": True, "message": f"시작 자본을 ${x:,.2f} 로 저장했어요."}
    raise ActionError("알 수 없는 동작이에요.")

# ---------------------------------------------------------------- whole dashboard
def combined_curve(bots):
    """Sum of P&L ($) across bots: c4/s7 equity minus their starting value, plus scalp realized P&L."""
    series = []
    for b in bots:
        if b.get("kind") in ("c4", "s7") and b.get("equity_curve"):
            s0 = b["equity_curve"][0][1]
            series.append([(t, v - s0) for t, v in b["equity_curve"]])
        elif b.get("kind") == "scalp" and b.get("real_curve"):
            series.append([(t, v) for t, v in b["real_curve"]])
    if not series:
        return []
    stamps = sorted({t for s in series for t, _ in s})
    out = []
    for t in stamps:
        tot = 0.0
        for s in series:
            last = 0.0
            for tt, v in s:
                if tt <= t:
                    last = v
                else:
                    break
            tot += last
        out.append([t, round(tot, 2)])
    return out

FUTURE_KINDS = ("s7f", "scalpf")
SPOT_KINDS = ("c4", "s7", "scalp")

def futures_curve(bots):
    """Sum of P&L ($): S7F equity minus its start + 단타F realized P&L."""
    series = []
    for b in bots:
        if b.get("kind") == "s7f" and b.get("equity_curve"):
            s0 = b["equity_curve"][0][1]
            series.append([(t, v - s0) for t, v in b["equity_curve"]])
        elif b.get("kind") == "scalpf" and b.get("real_curve"):
            series.append([(t, v) for t, v in b["real_curve"]])
    if not series:
        return []
    return combined_curve([{"kind": "scalp", "real_curve": [list(p) for p in s]} for s in series])

# ---------------------------------------------------------------- (2.4.0) 이번 주 요약 · 경제 흐름 · 기간별(주간/월별/연간) 손익
# Rows come only from data the page already reads (단타 journal/state, 스윙 state history). Two kinds, never mixed:
#   real = the bot's own booked trade result (봇 기록 기준, 수수료·펀딩 포함; dry=True when the bot was in 모의 mode)
#   hypo = 단타 가상 결과 (journal hypo_*; every non-refused proposal, each at its own size via prop_size)
PNL_WEEKS, PNL_MONTHS = 26, 24
ECON_MAX_LINES, ECON_MAX_CHARS = 8, 200

def pnl_rows_scalpf(props, per_trade):
    from bb.collectors import prop_size
    rows = []
    for p in props:
        if p.get("decision") == "refused":
            continue
        t = p.get("trade") or {}
        if t.get("status") == "closed" and isinstance(t.get("pnl_usdt"), (int, float)) and t.get("exit_ms"):
            rows.append({"bot": "scalpf", "kind": "real", "dry": t.get("mode") == "dry", "ms": int(t["exit_ms"]),
                         "pct": _f(t.get("pnl_pct"), None), "usd": float(t["pnl_usdt"])})
        h = p.get("hypo") or {}
        if isinstance(h.get("pnl_pct"), (int, float)) and h.get("result") in ("tp", "stop", "timeout") and h.get("exit_ms"):
            rows.append({"bot": "scalpf", "kind": "hypo", "dry": False, "ms": int(h["exit_ms"]), "pct": float(h["pnl_pct"]),
                         "usd": h["pnl_pct"] * prop_size(p, per_trade) / 100})
    return rows

def pnl_rows_s7f(hist_rows):
    rows = []
    for r in hist_rows:
        ms = r.get("_ms")
        if r.get("pnl_usdt") is None or not ms:
            continue
        rows.append({"bot": "s7f", "kind": "real", "dry": bool(r.get("dry")), "ms": int(ms), "pct": r.get("pnl_pct"), "usd": float(r["pnl_usdt"])})
    return rows

def _pstat():
    return {"n": 0, "win": 0, "loss": 0, "pct_sum": 0.0, "usd": 0.0}

def _padd(s, r):
    s["n"] += 1; s["usd"] += r["usd"]
    if isinstance(r.get("pct"), (int, float)):
        s["pct_sum"] += r["pct"]
    if r["usd"] > 0:
        s["win"] += 1
    elif r["usd"] < 0:
        s["loss"] += 1

def _pfin(s):
    return {"n": s["n"], "win": s["win"], "loss": s["loss"], "winrate": round(s["win"] / s["n"] * 100, 1) if s["n"] else None,
            "pct_sum": round(s["pct_sum"], 2), "usd": round(s["usd"], 2)}

PNL_GROUPS = ("scalpf_real", "scalpf_hypo", "s7f_real")

def pnl_group(r):
    return r["bot"] + "_" + r["kind"]

def pnl_stats(rows):
    acc = {}
    for r in rows:
        _padd(acc.setdefault(pnl_group(r), _pstat()), r)
    return {g: _pfin(s) for g, s in acc.items()}

def week_start(ms):
    """Monday 00:00 KST of the week containing ms (KST calendar week, 월~일)."""
    d = datetime.fromtimestamp(ms / 1000, KST)
    d = (d - timedelta(days=d.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    return d

def pnl_periods(rows, now=None):
    """Buckets for the 주간 / 월별 / 연간 tabs. weeks: Mon~Sun KST, newest first (with KST date range); months: each with its weeks;
    years: each with its months. Empty periods between the first row and now are kept (0건) so the selector has no gaps."""
    now = now or now_kst()
    rows = sorted(rows, key=lambda r: r["ms"])
    first = datetime.fromtimestamp(rows[0]["ms"] / 1000, KST) if rows else now
    wk = {}
    w = week_start(int(now.timestamp() * 1000)); w0 = week_start(int(first.timestamp() * 1000))
    while w >= w0 and len(wk) < PNL_WEEKS:
        wk[w.strftime("%Y-%m-%d")] = (w, [])
        w -= timedelta(days=7)
    mo, yr = {}, {}
    for r in rows:
        d = datetime.fromtimestamp(r["ms"] / 1000, KST)
        k = week_start(r["ms"]).strftime("%Y-%m-%d")
        if k in wk:
            wk[k][1].append(r)
        mo.setdefault(d.strftime("%Y-%m"), []).append(r)
        yr.setdefault(d.strftime("%Y"), []).append(r)
    if now.strftime("%Y-%m") not in mo:
        mo[now.strftime("%Y-%m")] = []
    if now.strftime("%Y") not in yr:
        yr[now.strftime("%Y")] = []
    def wlabel(ws):
        we = ws + timedelta(days=6)
        return f"{ws.month}/{ws.day}(월)~{we.month}/{we.day}(일)"
    weeks = [{"key": k, "label": wlabel(ws), "stats": pnl_stats(rs), "current": i == 0}
             for i, (k, (ws, rs)) in enumerate(sorted(wk.items(), reverse=True))]
    months = []
    for k in sorted(mo, reverse=True)[:PNL_MONTHS]:
        y, m = map(int, k.split("-"))
        sub = {}
        for r in mo[k]:
            ws = week_start(r["ms"]); sub.setdefault(ws.strftime("%Y-%m-%d"), (ws, []))[1].append(r)
        months.append({"key": k, "label": f"{y}년 {m}월", "stats": pnl_stats(mo[k]),
                       "weeks": [{"key": wk_, "label": wlabel(ws), "stats": pnl_stats(rs)} for wk_, (ws, rs) in sorted(sub.items())]})
    years = []
    for k in sorted(yr, reverse=True):
        sub = {}
        for r in yr[k]:
            sub.setdefault(datetime.fromtimestamp(r["ms"] / 1000, KST).strftime("%Y-%m"), []).append(r)
        years.append({"key": k, "label": f"{k}년", "stats": pnl_stats(yr[k]),
                      "months": [{"key": mk_, "label": f"{int(mk_[5:])}월", "stats": pnl_stats(rs)} for mk_, rs in sorted(sub.items())]})
    return {"weeks": weeks, "months": months, "years": years, "groups": list(PNL_GROUPS)}

def btc_regime(mk):
    """BTC 7일 변화와 장세 (일봉 마감 기준): down = 종가 < EMA50 이고 7일 < -3%, up = 종가 > EMA50 이고 7일 > +3%, 그 밖은 횡보."""
    try:
        c = [k[4] for k in (mk.daily("BTC", 200, futures=True) or [])]
    except Exception as e:
        return {"available": False, "error": f"{type(e).__name__}: {redact(e)[:120]}"}
    if len(c) < 51:
        return {"available": False}
    a = 2 / 51; e = sum(c[:50]) / 50
    for x in c[50:]:
        e = x * a + e * (1 - a)
    chg7 = (c[-1] / c[-8] - 1) * 100
    reg = "down" if c[-1] < e and chg7 < -3 else "up" if c[-1] > e and chg7 > 3 else "side"
    return {"available": True, "close": round(c[-1], 1), "chg7": round(chg7, 2), "ema50": round(e, 1), "regime": reg,
            "label": {"down": "하락장", "up": "상승장", "side": "횡보"}[reg]}

def weekly_summary(rows, bots, mk, now=None):
    now = now or now_kst(); end = int(now.timestamp() * 1000); start = end - 7 * DAY_MS
    sc = next((b for b in bots if b.get("kind") == "scalpf"), {})
    s7 = next((b for b in bots if b.get("kind") == "s7f"), {})
    return {"from": kst(start), "to": kst(end), "stats": pnl_stats([r for r in rows if start <= r["ms"] <= end]),
            "open": {"scalpf": len(sc.get("positions") or []), "s7f": int(s7.get("open_n") or 0) if s7.get("retired") else len(s7.get("positions") or [])},
            "mode": {"scalpf": sc.get("mode"), "s7f": s7.get("mode")}, "btc": btc_regime(mk),
            "s7_retired": bool(s7.get("retired"))}


HOUR_MS = 3_600_000

def crash_guard_view(cfg, st, now_ms=None):
    """BTC crash-rest guard for the scalp card. Reads the state file only (no kline fetch).

    latched, crash_low, rebound %, and which release conditions are met or still missing.
    """
    now_ms = int(now_ms or time.time() * 1000)
    cfg = cfg or {}
    st = st if isinstance(st, dict) else {}
    enabled = cfg.get("btc_guard", True) is not False
    g = st.get("guard") if isinstance(st.get("guard"), dict) else None
    if g is None:
        return {"available": False, "enabled": enabled, "latched": False,
                "note": "상태 파일에 BTC 급락 가드 기록이 아직 없어요."}
    def fnum(key, default):
        try:
            return float(cfg.get(key, default))
        except (TypeError, ValueError):
            return float(default)
    def inum(key, default):
        try:
            return int(cfg.get(key, default))
        except (TypeError, ValueError):
            return int(default)
    rebound = fnum("btc_guard_rebound_pct", 3)
    nolow_h = inum("btc_guard_nolow_h", 2)
    green_n = inum("btc_guard_green_n", 2)
    b = g.get("btc") if isinstance(g.get("btc"), dict) else {}
    latched = bool(g.get("btc_on"))
    try:
        low_f = float(g["crash_low"]) if g.get("crash_low") is not None else None
    except (TypeError, ValueError):
        low_f = None
    try:
        px_f = float(b["px"]) if b.get("px") is not None else None
    except (TypeError, ValueError):
        px_f = None
    rp = round((px_f / low_f - 1) * 100, 2) if low_f and px_f else None
    ks = [r for r in (b.get("ks") or []) if isinstance(r, dict) and "close" in r and "open" in r]
    rebound_ok = bool(low_f and px_f and px_f >= low_f * (1 + rebound / 100) - 1e-9)
    low_ms = int(g.get("crash_low_ms") or 0)
    hours = round((now_ms - low_ms) / HOUR_MS, 2) if low_ms else None
    lo_cut = now_ms - nolow_h * HOUR_MS
    recent_low = None
    for r in ks:
        try:
            t1 = int(r.get("close_ms") or 0); t0 = int(r.get("open_ms") or 0); lv = float(r.get("low"))
        except (TypeError, ValueError):
            continue
        if t1 < lo_cut and t0 + HOUR_MS - 1 < lo_cut:
            continue
        if recent_low is None or lv < recent_low:
            recent_low = lv
    nolow_ok = bool(low_ms and low_f and (now_ms - low_ms) >= nolow_h * HOUR_MS - 1
                    and (recent_low is None or recent_low >= low_f - 1e-12))
    closed = [r for r in ks if r.get("closed")]
    take = closed[-green_n:] if green_n else []
    try:
        gn = sum(1 for r in take if float(r["close"]) > float(r["open"]) + 1e-12)
    except (TypeError, ValueError):
        gn = 0
    green_ok = len(take) == green_n and gn == green_n
    conds = []
    if latched:
        conds.append({"name": "저점 대비 반등", "ok": rebound_ok,
                      "detail": (f"{rp:+.2f}% / 필요 +{rebound:g}%" if rp is not None else "시세 또는 저점 없음")})
        conds.append({"name": "신저점 없음", "ok": nolow_ok,
                      "detail": f"{hours if hours is not None else 0:g}시간 / {nolow_h}시간"})
        conds.append({"name": "마감 1시간 양봉", "ok": green_ok, "detail": f"{gn}/{green_n}개"})
    missing = [c["name"] + " (" + c["detail"] + ")" for c in conds if not c["ok"]]
    fresh = bool(b.get("t") and now_ms - int(b.get("t") or 0) < 30 * 60_000)
    return {"available": True, "enabled": enabled, "latched": latched, "crash_low": low_f, "px": px_f,
            "rebound_pct": rp, "rebound_need": rebound, "conditions": conds, "missing": missing,
            "ready": bool(latched and enabled and not missing), "quote_stale": bool(b) and not fresh,
            "chg24": b.get("chg24"), "worst1h": b.get("worst1h"),
            "limits": {"chg24": fnum("btc_guard_24h_pct", -8), "h1": fnum("btc_guard_1h_pct", -5)},
            "note": None if enabled else "설정에서 BTC 급락 가드가 꺼져 있어요."}


def allocation_path(conf):
    return os.path.expanduser((conf or {}).get("allocation_file") or os.path.join(rt.HERE, "allocation.json"))

def read_allocation(conf):
    """Manual KRW values. Missing file = zeros (the page can still show the coin leg)."""
    path = allocation_path(conf)
    base = {"realty_krw": 0.0, "realty_label": "Realty Income", "stock_krw": 0.0, "usdkrw": None}
    conf = conf or {}
    if _num_ok(conf.get("realty_krw")) and conf.get("realty_krw") >= 0:
        base["realty_krw"] = round(float(conf["realty_krw"]), 0)
    if _num_ok(conf.get("stock_krw")) and conf.get("stock_krw") >= 0:
        base["stock_krw"] = round(float(conf["stock_krw"]), 0)
    if isinstance(conf.get("realty_label"), str) and conf["realty_label"].strip():
        base["realty_label"] = conf["realty_label"].strip()[:40]
    if not os.path.exists(path):
        return base, None
    try:
        with open(path, encoding="utf-8") as f:
            raw = json.loads(f.read(20_000))
        assert isinstance(raw, dict)
    except Exception as e:
        return base, f"자산 배분 파일을 못 읽었어요 ({type(e).__name__})."
    if _num_ok(raw.get("realty_krw")) and raw["realty_krw"] >= 0:
        base["realty_krw"] = round(float(raw["realty_krw"]), 0)
    if _num_ok(raw.get("stock_krw")) and raw["stock_krw"] >= 0:
        base["stock_krw"] = round(float(raw["stock_krw"]), 0)
    if isinstance(raw.get("realty_label"), str) and raw["realty_label"].strip():
        base["realty_label"] = re.sub(r"[\x00-\x1f\x7f]+", " ", raw["realty_label"]).strip()[:40]
    if raw.get("usdkrw") in (None, ""):
        base["usdkrw"] = None
    elif _num_ok(raw.get("usdkrw")) and raw["usdkrw"] > 0:
        base["usdkrw"] = round(float(raw["usdkrw"]), 2)
    return base, None

def write_allocation(conf, manual):
    path = allocation_path(conf)
    d = os.path.dirname(path) or "."
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".allocation.", suffix=".tmp", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"realty_krw": manual["realty_krw"], "realty_label": manual["realty_label"],
                       "stock_krw": manual["stock_krw"], "usdkrw": manual["usdkrw"]}, f, ensure_ascii=False, indent=1)
            f.write("\n"); f.flush(); os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise

TOSS_STALE_SEC = 24 * 60 * 60
_TOSS_SECRET_KEY = re.compile(r"(token|secret|password|account_?no|client_id|client_secret)", re.I)

def toss_snapshot_path(conf):
    conf = conf or {}
    explicit = str(conf.get("toss_balance_snapshot") or "").strip()
    if explicit:
        return os.path.expanduser(explicit)
    d = os.path.expanduser(((conf.get("bots") or {}).get("stock")) or "~/stockbot_toss")
    return os.path.join(d, "balance_snapshot.json")

def _toss_won(x):
    return int(round(float(x)))

def _toss_realty(symbol, market=""):
    if str(symbol or "").strip().upper() != "O":
        return False
    return str(market or "").strip().upper() in ("", "US")

def _toss_qty(q):
    q = float(q)
    if abs(q - round(q)) < 1e-4:
        return str(int(round(q)))
    return f"{q:.4f}".rstrip("0").rstrip(".")

def _toss_ts(raw):
    if _num_ok(raw.get("ts_unix")):
        return float(raw["ts_unix"])
    s = raw.get("ts")
    if isinstance(s, str) and s.strip():
        try:
            d = datetime.fromisoformat(s.strip())
            if d.tzinfo is None:
                d = d.replace(tzinfo=KST)
            return d.timestamp()
        except ValueError:
            return None
    return None

def _toss_forbidden(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if _TOSS_SECRET_KEY.search(str(k)) or _toss_forbidden(v):
                return True
    elif isinstance(obj, list):
        return any(_toss_forbidden(v) for v in obj)
    return False

def classify_toss_snapshot(raw, now=None):
    """Snapshot dict -> {source: toss|stale|manual, realty_krw, stock_krw, lines, time, note, usdkrw}.

    realty = Realty Income (symbol O) in KRW. stock = every other holding plus KRW and USD cash, in KRW.
    A file older than a day (or without a timestamp) does not override the manual numbers.
    """
    now = time.time() if now is None else float(now)
    empty = {"source": "manual", "note": "토스 잔고 파일 형식이 달라 직접 입력 값을 보여요.", "time": None,
             "lines": [], "usdkrw": None, "realty_krw": None, "stock_krw": None, "realty_name": None}
    if not isinstance(raw, dict) or _toss_forbidden(raw):
        if isinstance(raw, dict) and _toss_forbidden(raw):
            empty["note"] = "토스 잔고 파일에 쓰면 안 되는 항목이 있어 무시했어요."
        return empty
    ts = _toss_ts(raw)
    when = datetime.fromtimestamp(ts, KST).strftime("%Y-%m-%d %H:%M") if ts else None
    holdings = raw.get("holdings")
    cash = raw.get("cash") if isinstance(raw.get("cash"), dict) else None
    if not isinstance(holdings, list) or cash is None:
        empty["time"] = when
        return empty
    usdkrw = raw.get("usdkrw")
    usdkrw = float(usdkrw) if _num_ok(usdkrw) and usdkrw > 0 else None
    cash_krw = cash.get("KRW")
    cash_usd = cash.get("USD")
    if not _num_ok(cash_krw) or cash_krw < 0 or not _num_ok(cash_usd) or cash_usd < 0:
        empty["time"] = when
        return empty
    rows = []
    try:
        for it in holdings:
            if not isinstance(it, dict):
                raise ValueError("row")
            symbol = re.sub(r"[\x00-\x1f\x7f]+", " ", str(it.get("symbol") or "")).strip()[:32]
            name = re.sub(r"[\x00-\x1f\x7f]+", " ", str(it.get("name") or "")).strip()[:40]
            market = str(it.get("market") or "").strip().upper()
            currency = str(it.get("currency") or "").strip().upper()
            qty = it.get("quantity")
            val = it.get("valuation")
            if not _num_ok(qty) or not _num_ok(val) or qty < 0 or val < 0 or currency not in ("KRW", "USD"):
                raise ValueError("field")
            if qty == 0 and val == 0:
                continue
            rows.append({"symbol": symbol, "name": name, "market": market, "currency": currency,
                         "quantity": float(qty), "valuation": float(val)})
        need_fx = float(cash_usd) > 1e-8 or any(r["currency"] == "USD" and r["valuation"] > 0 for r in rows)
        if need_fx and not usdkrw:
            raise ValueError("fx")

        def to_krw(amount, currency):
            if currency == "KRW":
                return _toss_won(amount)
            return _toss_won(float(amount) * usdkrw)

        realty_rows, other_rows = [], []
        for r in rows:
            r["krw"] = to_krw(r["valuation"], r["currency"])
            (realty_rows if _toss_realty(r["symbol"], r["market"]) else other_rows).append(r)
        realty = sum(r["krw"] for r in realty_rows)
        stock = sum(r["krw"] for r in other_rows) + to_krw(cash_krw, "KRW") + (to_krw(cash_usd, "USD") if cash_usd else 0)
    except ValueError:
        empty["time"] = when
        empty["note"] = "토스 잔고를 원화로 바꾸지 못했어요. 직접 입력 값을 보여요."
        return empty
    lines = []
    if realty_rows:
        qty = sum(r["quantity"] for r in realty_rows)
        name = next((r["name"] for r in realty_rows if r["name"]), "Realty Income")
        lines.append({"text": f"{name} (O) {_toss_qty(qty)}주", "krw": realty})
    shown = other_rows[:6]
    for r in shown:
        label = r["name"] or r["symbol"] or "종목"
        if r["symbol"] and r["name"]:
            label = f"{r['symbol']} {r['name']}"
        elif r["symbol"]:
            label = r["symbol"]
        lines.append({"text": f"{label} {_toss_qty(r['quantity'])}주", "krw": r["krw"]})
    if len(other_rows) > len(shown):
        rest = sum(r["krw"] for r in other_rows[len(shown):])
        lines.append({"text": f"그 외 {len(other_rows) - len(shown)}종목", "krw": rest})
    cash_bits = []
    if cash_krw:
        cash_bits.append(f"{_toss_won(cash_krw):,}원")
    if cash_usd:
        cash_bits.append(f"${float(cash_usd):,.2f}")
    lines.append({"text": "현금 " + (" + ".join(cash_bits) if cash_bits else "0원"),
                  "krw": to_krw(cash_krw, "KRW") + (to_krw(cash_usd, "USD") if cash_usd else 0)})
    # 하루보다 오래됐거나, 시각이 없거나, 10분 넘게 미래면 직접 입력으로 돌아가요.
    if ts is None or ts > now + 600 or (now - ts) > TOSS_STALE_SEC:
        if ts is None or ts > now + 600:
            note = "토스 잔고 시각이 이상해요. 직접 입력 값을 보여요."
        else:
            note = f"토스 잔고가 오래됐어요 ({when}). 직접 입력 값을 보여요."
        return {"source": "stale", "note": note, "time": when, "lines": lines, "usdkrw": round(usdkrw, 2) if usdkrw else None,
                "realty_krw": realty, "stock_krw": stock, "realty_name": (realty_rows[0]["name"] if realty_rows and realty_rows[0]["name"] else None)}
    return {"source": "toss", "note": None, "time": when, "lines": lines, "usdkrw": round(usdkrw, 2) if usdkrw else None,
            "realty_krw": realty, "stock_krw": stock,
            "realty_name": (realty_rows[0]["name"] if realty_rows and realty_rows[0]["name"] else None)}

def load_toss_allocation(conf, now=None):
    """Read the stock bot's balance file. Missing file -> manual (no error). Never raises."""
    now = time.time() if now is None else float(now)
    path = toss_snapshot_path(conf)
    if not os.path.isfile(path):
        return {"source": "manual", "note": None, "time": None, "lines": [], "usdkrw": None,
                "realty_krw": None, "stock_krw": None, "realty_name": None}
    try:
        with open(path, encoding="utf-8") as f:
            raw = json.loads(f.read(200_000))
    except Exception:
        return {"source": "manual", "note": "토스 잔고 파일을 못 읽었어요. 직접 입력 값을 보여요.", "time": None,
                "lines": [], "usdkrw": None, "realty_krw": None, "stock_krw": None, "realty_name": None}
    return classify_toss_snapshot(raw, now)

def allocation_view(manual, coin_usd, live_usdkrw, toss=None):
    """KRW shares. coin_usd is the futures margin balance. Rate: manual override, else the live FX print.

    A fresh Toss snapshot overrides realty_krw and stock_krw. The manual numbers stay on the card as the backup.
    """
    manual = manual or {}
    rate = manual.get("usdkrw") if _num_ok(manual.get("usdkrw")) and manual.get("usdkrw") > 0 else None
    src = "manual" if rate else None
    if rate is None and _num_ok(live_usdkrw) and live_usdkrw > 0:
        rate, src = float(live_usdkrw), "live"
    manual_realty = round(float(manual.get("realty_krw") or 0))
    manual_stock = round(float(manual.get("stock_krw") or 0))
    label = manual.get("realty_label") or "Realty Income"
    toss = toss or {}
    toss_source = toss.get("source") if toss.get("source") in ("toss", "stale", "manual") else "manual"
    realty, stock = float(manual_realty), float(manual_stock)
    stock_name = "주식봇 (토스)"
    if toss_source == "toss" and _num_ok(toss.get("realty_krw")) and _num_ok(toss.get("stock_krw")):
        realty, stock = float(toss["realty_krw"]), float(toss["stock_krw"])
        if toss.get("realty_name"):
            label = toss["realty_name"]
        stock_name = "주식·현금 (토스)"
    coin_krw = round(float(coin_usd) * rate) if _num_ok(coin_usd) and rate else None
    parts = [
        {"k": "realty", "name": label, "krw": round(realty)},
        {"k": "stock", "name": stock_name, "krw": round(stock)},
        {"k": "coin", "name": "코인 단타", "krw": coin_krw, "usd": coin_usd if _num_ok(coin_usd) else None},
    ]
    known = [p["krw"] for p in parts if p["krw"] is not None]
    total = round(sum(known)) if known else None
    for p in parts:
        p["share"] = round(p["krw"] / total * 100, 1) if total and p["krw"] is not None else None
    return {"parts": parts, "total_krw": total, "usdkrw": round(rate, 2) if rate else None, "usdkrw_src": src,
            "realty_label": manual.get("realty_label") or "Realty Income",
            "realty_krw": round(realty), "stock_krw": round(stock),
            "manual_realty_krw": manual_realty, "manual_stock_krw": manual_stock,
            "toss_source": toss_source, "toss_time": toss.get("time"), "toss_note": toss.get("note"),
            "toss": {"lines": toss.get("lines") or [], "usdkrw": toss.get("usdkrw")} if toss_source == "toss" else None,
            "missing_rate": coin_krw is None and _num_ok(coin_usd)}

def do_allocation(conf, body):
    """Save manual KRW values. Does not touch bots or the exchange."""
    realty = _num(body.get("realty_krw"), "부동산")
    stock = _num(body.get("stock_krw"), "주식봇")
    if realty < 0 or stock < 0 or realty > 1e13 or stock > 1e13:
        raise ActionError("금액은 0원 이상, 10조 원 이하로 넣어 주세요.")
    label = re.sub(r"[\x00-\x1f\x7f]+", " ", str(body.get("realty_label") or "Realty Income")).strip()[:40] or "Realty Income"
    raw_fx = body.get("usdkrw")
    if raw_fx in (None, "", "auto"):
        fx = None
    else:
        fx = _num(raw_fx, "원/달러")
        if not 500 <= fx <= 5000:
            raise ActionError("원/달러는 500~5000 사이로 넣거나, 비워 두면 시세를 써요.")
        fx = round(fx, 2)
    manual = {"realty_krw": round(realty), "realty_label": label, "stock_krw": round(stock), "usdkrw": fx}
    write_allocation(conf, manual)
    how = "시세 자동" if fx is None else f"{fx:,.2f}원"
    return {"ok": True, "message": f"백업 금액을 저장했어요. 부동산 {manual['realty_krw']:,.0f}원 · 주식 {manual['stock_krw']:,.0f}원 · 환율 {how}. 토스 잔고가 하루 안이면 화면은 계좌 값을 써요."}
