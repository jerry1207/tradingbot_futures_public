#!/usr/bin/env python3
"""Fill ATR take-profit results in scalp_journal.csv.

Live / official B remains 1.25×ATR1h with a +2% minimum (tp_atr / atr_result).
This script still fills atr_result for rows that are blank/open/pending, and
does not change already-closed B results or any live order.

Shadow variants (journal only, no orders):
  1.0×  → tp_atr10 / atr10_result / atr10_pnl / atr10_src
  1.5×  → tp_atr15 / atr15_result / atr15_pnl / atr15_src
Same stop, same +2% minimum, same 24h timeout, same fee as evaluate.py
(0.1% futures when reason contains '선물', else 0.3% spot).
Tie on the same 5m candle: stop wins. Timeout PnL uses the 5m open at 24h.

  python3 atr_eval.py              # fill + backfill missing shadows, save
  python3 atr_eval.py --dry-run    # evaluate, do not write
  python3 atr_eval.py --selftest   # fixture tests, no network, no journal write
  python3 atr_eval.py --journal PATH

SCALP_JOURNAL overrides the default journal path.
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import os
import shutil
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

KST = dt.timezone(dt.timedelta(hours=9))
HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_JOURNAL = os.path.join(HERE, "..", "scalp_journal.csv")
HOSTS = ["https://www.binance.com/fapi/v1", "https://fapi.binance.com/fapi/v1"]
UA = {"User-Agent": "Mozilla/5.0"}
FEE_SPOT, FEE_FUT = 0.3, 0.1
MAXH = 24
MIN_TP_PCT = 2.0
B_MULT = 1.25
SWITCH = dt.datetime(2026, 11, 20, 16, 0, tzinfo=KST)
NOV2 = dt.datetime(2026, 11, 2, 0, 0, tzinfo=KST)
SIZE_USD = 180.0

NEW_COLS = [
    "tp_atr10", "atr10_result", "atr10_pnl", "atr10_src",
    "tp_atr15", "atr15_result", "atr15_pnl", "atr15_src",
]
SHADOWS = (
    ("10", 1.0, "tp_atr10", "atr10_result", "atr10_pnl", "atr10_src"),
    ("15", 1.5, "tp_atr15", "atr15_result", "atr15_pnl", "atr15_src"),
)
TERMINAL = frozenset({"tp", "sl", "stop", "timeout"})
REOPEN = frozenset({"", "open", "pending"})


def journal_path(override=None):
    return override or os.environ.get("SCALP_JOURNAL") or DEFAULT_JOURNAL


def parse(s):
    return dt.datetime.fromisoformat(s) if s else None


def fee_of(row):
    return FEE_FUT if "선물" in (row.get("reason") or "") else FEE_SPOT


def fmt_px(px, ref):
    s = str(ref or "").strip()
    if s and "." in s:
        nd = len(s.split(".", 1)[1])
        return f"{px:.{nd}f}"
    s = str(ref or "").strip()
    if s and s.replace(".", "", 1).isdigit() and "." not in s:
        return f"{px:.0f}" if abs(px - round(px)) < 1e-12 else f"{px:.8f}".rstrip("0").rstrip(".")
    t = f"{px:.8f}".rstrip("0").rstrip(".")
    return t if t else "0"


def atr_tp(entry, atr1h_pct, mult, min_pct=MIN_TP_PCT):
    return entry * (1.0 + max(mult * float(atr1h_pct) / 100.0, min_pct / 100.0))


def detect_fill(klines, entry, t0, vu):
    for x in klines:
        ts = dt.datetime.fromtimestamp(x[0] / 1000, KST)
        lo, hi = float(x[3]), float(x[2])
        if ts > vu:
            return None
        if lo <= entry <= hi:
            return ts
    return None


def judge_from_fill(klines, entry, stop, tp, filled, fee):
    """After fill, first touch of stop or tp within 24h. Same-candle tie = sl."""
    if filled is None:
        return None, None, None
    for x in klines:
        ts = dt.datetime.fromtimestamp(x[0] / 1000, KST)
        if ts < filled:
            continue
        lo, hi = float(x[3]), float(x[2])
        if ts >= filled + dt.timedelta(hours=MAXH):
            px = float(x[1])
            return "timeout", ts, (px / entry - 1.0) * 100.0 - fee
        if lo <= stop:
            return "sl", ts, (stop / entry - 1.0) * 100.0 - fee
        if hi >= tp:
            return "tp", ts, (tp / entry - 1.0) * 100.0 - fee
    return "open", None, None


def fetch_klines(symbol, start_ms, getter=None):
    get = getter or default_get
    out = []
    t = start_ms
    while True:
        k = get(f"/klines?symbol={symbol}&interval=5m&startTime={t}&limit=1000")
        if not k:
            return out
        out += k
        if len(k) < 1000:
            return out
        t = k[-1][0] + 1


def default_get(path):
    last = None
    for _ in range(4):
        for host in HOSTS:
            try:
                req = urllib.request.Request(host + path, headers=UA)
                return json.load(urllib.request.urlopen(req, timeout=20))
            except Exception as e:
                last = e
        time.sleep(1.5)
    raise last


def ensure_cols(rows, fields=None):
    fields = list(fields or (list(rows[0].keys()) if rows else []))
    for c in NEW_COLS:
        if c not in fields:
            fields.append(c)
    for r in rows:
        for c in NEW_COLS:
            r.setdefault(c, "")
        r.setdefault("tp_atr", "")
        r.setdefault("atr_result", "")
    return rows, fields


def b_pnl(row, klines=None):
    """PnL % for official B (tp_atr / atr_result). Timeout needs klines or A's timeout pnl."""
    ar = row.get("atr_result") or ""
    if not row.get("tp_atr"):
        return None
    if ar not in TERMINAL:
        return None
    e = float(row["entry"])
    sl = float(row["stop"])
    tp = float(row["tp_atr"])
    f = fee_of(row)
    if ar in ("sl", "stop"):
        return (sl / e - 1.0) * 100.0 - f
    if ar == "tp":
        return (tp / e - 1.0) * 100.0 - f
    if ar == "timeout":
        if row.get("result") == "timeout" and row.get("pnl_pct"):
            return float(row["pnl_pct"])
        # 24h-open PnL does not depend on the TP level; reuse a shadow that also timed out.
        for res_col, pnl_col in (("atr15_result", "atr15_pnl"), ("atr10_result", "atr10_pnl")):
            if (row.get(res_col) or "") == "timeout" and row.get(pnl_col):
                try:
                    return float(row[pnl_col])
                except ValueError:
                    pass
        filled = parse(row.get("filled_kst") or "")
        if not filled or not klines:
            return None
        for x in klines:
            ts = dt.datetime.fromtimestamp(x[0] / 1000, KST)
            if ts >= filled + dt.timedelta(hours=MAXH):
                px = float(x[1])
                return (px / e - 1.0) * 100.0 - f
        return None
    return None


def _needs_klines(r, fill_b=True):
    if fill_b and r.get("tp_atr") and r.get("atr_result") in REOPEN:
        return True
    if not r.get("atr1h_pct") or not r.get("entry") or not r.get("stop"):
        return False
    return any((r.get(res_col) in REOPEN) for _k, _m, _tp, res_col, _pnl, _src in SHADOWS)


def prefetch_klines(rows, kline_fn=None, fill_b=True, workers=6):
    """Fetch unique (symbol, start_ms) for rows that need evaluation."""
    jobs = {}
    for r in rows:
        if not _needs_klines(r, fill_b=fill_b):
            continue
        try:
            t0 = parse(r["time_kst"])
            key = (r["coin"] + "USDT", int(t0.timestamp() * 1000))
            jobs[key] = r
        except Exception:
            continue
    cache = {}
    if not jobs:
        return cache
    keys = list(jobs)
    if kline_fn is None:
        print(f"캔들 조회 {len(keys)}건...", flush=True)

    def one(key):
        sym, start = key
        if kline_fn:
            return key, kline_fn(sym, start)
        return key, fetch_klines(sym, start)

    if kline_fn or len(keys) == 1:
        for i, key in enumerate(keys, 1):
            try:
                cache[key] = one(key)[1]
            except Exception as ex:
                cache[key] = ex
            if not kline_fn and (i == 1 or i % 20 == 0 or i == len(keys)):
                print(f"  캔들 {i}/{len(keys)} {key[0]}", flush=True)
        return cache

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = {pool.submit(one, key): key for key in keys}
        done = 0
        for fut in as_completed(futs):
            key = futs[fut]
            done += 1
            try:
                _k, val = fut.result()
                cache[key] = val
            except Exception as ex:
                cache[key] = ex
            if done == 1 or done % 20 == 0 or done == len(keys):
                print(f"  캔들 {done}/{len(keys)} {key[0]}", flush=True)
    return cache


def evaluate_rows(rows, now=None, kline_fn=None, fill_b=True):
    """Fill missing B atr_result (open/pending only) and shadow 1.0/1.5 columns.

    kline_fn(symbol, start_ms) -> klines. Errors are recorded, not raised.
    Returns (rows, fields, stats).
    """
    now = now or dt.datetime.now(KST)
    rows, fields = ensure_cols(rows)
    stats = {
        "b_filled": 0,
        "shadow_filled": 0,
        "backfilled": 0,
        "skipped_no_atr": 0,
        "errors": [],
        "open_pending": 0,
    }
    cache = prefetch_klines(rows, kline_fn=kline_fn, fill_b=fill_b) if any(_needs_klines(r, fill_b) for r in rows) else {}

    def kl(sym, start_ms):
        key = (sym, start_ms)
        if key not in cache:
            cache[key] = kline_fn(sym, start_ms) if kline_fn else fetch_klines(sym, start_ms)
        val = cache[key]
        if isinstance(val, Exception):
            raise val
        return val

    total = len(rows)
    verbose = kline_fn is None and total > 10
    for i, r in enumerate(rows, 1):
        if verbose and (i == 1 or i % 50 == 0 or i == total):
            print(f"... 평가 {i}/{total} {r.get('time_kst','')} {r.get('coin','')}", flush=True)
        b_already_done = (r.get("atr_result") or "") in TERMINAL | {"unfilled"}
        if fill_b and r.get("tp_atr") and r.get("atr_result") in REOPEN:
            try:
                t0 = parse(r["time_kst"])
                vu = parse(r["valid_until_kst"])
                e, sl, tp = float(r["entry"]), float(r["stop"]), float(r["tp_atr"])
                ks = kl(r["coin"] + "USDT", int(t0.timestamp() * 1000))
                filled = detect_fill(ks, e, t0, vu)
                if filled is None:
                    r["atr_result"] = "pending" if now <= vu else "unfilled"
                else:
                    res, _, _ = judge_from_fill(ks, e, sl, tp, filled, fee_of(r))
                    r["atr_result"] = res
                stats["b_filled"] += 1
            except Exception as ex:
                stats["errors"].append(f"B {r.get('time_kst')} {r.get('coin')}: {ex}")

        if not r.get("atr1h_pct") or not r.get("entry") or not r.get("stop"):
            if r.get("atr_result") or r.get("tp_atr"):
                if not r.get("tp_atr10") or not r.get("tp_atr15"):
                    stats["skipped_no_atr"] += 1
            continue

        try:
            e = float(r["entry"])
            atr_pct = float(r["atr1h_pct"])
            sl = float(r["stop"])
        except ValueError:
            stats["skipped_no_atr"] += 1
            continue

        need_eval = False
        for _key, mult, tp_col, res_col, pnl_col, src_col in SHADOWS:
            if not r.get(tp_col):
                r[tp_col] = fmt_px(atr_tp(e, atr_pct, mult), r.get("tp_atr") or r.get("entry"))
            if r.get(res_col) in REOPEN:
                need_eval = True

        if not need_eval:
            continue

        try:
            t0 = parse(r["time_kst"])
            vu = parse(r["valid_until_kst"])
            ks = kl(r["coin"] + "USDT", int(t0.timestamp() * 1000))
        except Exception as ex:
            stats["errors"].append(f"shadow {r.get('time_kst')} {r.get('coin')}: {ex}")
            continue

        filled = detect_fill(ks, e, t0, vu)
        for _key, _mult, tp_col, res_col, pnl_col, src_col in SHADOWS:
            if r.get(res_col) not in REOPEN:
                continue
            was_empty = not (r.get(res_col) or "").strip()
            if filled is None:
                res, ts, pnl = ("pending" if now <= vu else "unfilled"), None, None
            else:
                res, ts, pnl = judge_from_fill(ks, e, sl, float(r[tp_col]), filled, fee_of(r))
            r[res_col] = res
            if pnl is not None:
                r[pnl_col] = f"{pnl:.2f}"
            elif res in ("open", "pending", "unfilled"):
                r[pnl_col] = r.get(pnl_col) or ""
            if res in ("open", "pending"):
                stats["open_pending"] += 1
            if was_empty and not r.get(src_col):
                if res in TERMINAL or res == "unfilled":
                    r[src_col] = "backfill" if b_already_done else "eval"
            stats["shadow_filled"] += 1
            if r.get(src_col) == "backfill":
                stats["backfilled"] += 1

    return rows, fields, stats



def write_journal(path, rows, fields, backup=True):
    if backup and os.path.exists(path):
        bk = path + ".bak_atr_" + dt.datetime.now(KST).strftime("%m%d_%H%M")
        shutil.copy2(path, bk)
    else:
        bk = None
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, restval="", extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    return bk


def load_journal(path):
    with open(path, encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    fields = list(rows[0].keys()) if rows else []
    return rows, fields


def _bar(t0, o, h, l, c):
    """One 5m kline list in Binance layout (unused slots zero)."""
    return [int(t0.timestamp() * 1000), str(o), str(h), str(l), str(c), "0", 0, "0", 0, "0", "0", "0"]


def selftest():
    t0 = dt.datetime(2026, 11, 10, 9, 0, tzinfo=KST)
    vu = t0 + dt.timedelta(hours=6)
    now = t0 + dt.timedelta(days=3)
    e, sl = 100.0, 96.0  # -4%
    atr = 4.0  # 1.0x=+4%, 1.25x=+5%, 1.5x=+6% (all above 2% floor)
    tp10 = atr_tp(e, atr, 1.0)
    tp12 = atr_tp(e, atr, 1.25)
    tp15 = atr_tp(e, atr, 1.5)
    assert abs(tp10 - 104.0) < 1e-9, tp10
    assert abs(tp12 - 105.0) < 1e-9, tp12
    assert abs(tp15 - 106.0) < 1e-9, tp15
    # 2% floor: atr 1.2% → all three pin at +2%
    assert abs(atr_tp(100.0, 1.2, 1.0) - 102.0) < 1e-9
    assert abs(atr_tp(100.0, 1.2, 1.25) - 102.0) < 1e-9
    assert abs(atr_tp(100.0, 1.2, 1.5) - 102.0) < 1e-9
    # 1.5× can clear the floor while 1.0/1.25 cannot (atr 1.4%)
    assert abs(atr_tp(100.0, 1.4, 1.0) - 102.0) < 1e-9
    assert abs(atr_tp(100.0, 1.4, 1.25) - 102.0) < 1e-9
    assert abs(atr_tp(100.0, 1.4, 1.5) - 102.1) < 1e-9

    def pack(bars):
        return {("AAAUSDT", int(t0.timestamp() * 1000)): bars}

    def kfn(store):
        def _fn(sym, start):
            return store.get((sym, start), [])
        return _fn

    reason = "[선물 1x long][자동] [추천] test"
    base = dict(
        time_kst=t0.isoformat(), coin="AAA", type="limit",
        entry="100.0", stop="96.0", take_profit="105.2",
        valid_until_kst=vu.isoformat(), reason=reason,
        filled_kst="", result="", closed_kst="", pnl_pct="",
        grade="추천", tp_atr=fmt_px(tp12, "100.0"), atr_result="",
        atr1h_pct="4.0", live_tp="atr",
    )

    # 1) SL first (dip then bounce past all TPs later — stop must win)
    bars = [
        _bar(t0 + dt.timedelta(minutes=5), 99, 100.5, 99.5, 100.2),  # fill at 100
        _bar(t0 + dt.timedelta(minutes=10), 100.2, 100.4, 95.5, 97.0),  # sl
        _bar(t0 + dt.timedelta(minutes=15), 97.0, 107.0, 97.0, 106.0),
    ]
    rows = [dict(base)]
    rows, fields, _ = evaluate_rows(rows, now=now, kline_fn=kfn(pack(bars)))
    r = rows[0]
    assert r["atr_result"] == "sl", r["atr_result"]
    assert r["atr10_result"] == "sl" and r["atr15_result"] == "sl"
    assert r["atr10_pnl"] == r["atr15_pnl"] == f"{(96/100-1)*100-0.1:.2f}"  # -4.10
    assert r["atr10_src"] == "eval"  # B was also filled in this same pass (not pre-closed)
    # B was empty going in, so shadows tagged eval. That's correct.

    # 1b) Historical row whose B is already closed → backfill tag
    rows = [dict(base, atr_result="sl", filled_kst=(t0 + dt.timedelta(minutes=5)).isoformat())]
    rows, fields, st = evaluate_rows(rows, now=now, kline_fn=kfn(pack(bars)), fill_b=False)
    r = rows[0]
    assert r["atr_result"] == "sl"  # unchanged
    assert r["atr10_src"] == "backfill" and r["atr15_src"] == "backfill"
    assert st["backfilled"] >= 2

    # 2) 1.0 hits TP, 1.25 and 1.5 later hit TP too (high 104.5 then 107)
    bars = [
        _bar(t0 + dt.timedelta(minutes=5), 100, 100.2, 99.8, 100.1),
        _bar(t0 + dt.timedelta(minutes=10), 100.1, 104.5, 100.0, 104.0),  # 1.0 tp only
        _bar(t0 + dt.timedelta(minutes=15), 104.0, 107.0, 103.5, 106.5),  # 1.25 and 1.5 tp
    ]
    rows = [dict(base, atr_result="tp")]  # pretend B already known
    rows, _, _ = evaluate_rows(rows, now=now, kline_fn=kfn(pack(bars)), fill_b=False)
    r = rows[0]
    assert r["atr10_result"] == "tp" and r["atr15_result"] == "tp"
    assert r["atr10_pnl"] == f"{(104/100-1)*100-0.1:.2f}"  # +3.90
    assert r["atr15_pnl"] == f"{(106/100-1)*100-0.1:.2f}"  # +5.90
    assert r["tp_atr"] == fmt_px(tp12, "100.0")  # B TP untouched

    # 3) Same-candle tie: low touches stop and high touches all TPs → sl
    bars = [
        _bar(t0 + dt.timedelta(minutes=5), 100, 107.0, 95.0, 101.0),
    ]
    rows = [dict(base)]
    rows, _, _ = evaluate_rows(rows, now=now, kline_fn=kfn(pack(bars)))
    r = rows[0]
    assert r["atr_result"] == r["atr10_result"] == r["atr15_result"] == "sl"

    # 4) Timeout at 24h: price never hits sl or tp, pnl from 24h open
    bars = [_bar(t0 + dt.timedelta(minutes=5), 100, 100.5, 99.5, 100.2)]
    t_to = t0 + dt.timedelta(minutes=5) + dt.timedelta(hours=24)
    bars.append(_bar(t_to, 101.5, 101.6, 101.4, 101.5))  # timeout open 101.5
    rows = [dict(base)]
    rows, _, _ = evaluate_rows(rows, now=now, kline_fn=kfn(pack(bars)))
    r = rows[0]
    assert r["atr_result"] == r["atr10_result"] == r["atr15_result"] == "timeout"
    assert r["atr10_pnl"] == f"{(101.5/100-1)*100-0.1:.2f}"  # +1.40

    # 5) Unfilled (no touch before vu)
    bars = [
        _bar(t0 + dt.timedelta(minutes=5), 101, 102.0, 100.5, 101.5),  # never reaches 100
        _bar(vu + dt.timedelta(minutes=5), 100, 100.2, 99.8, 100.0),
    ]
    rows = [dict(base)]
    rows, _, _ = evaluate_rows(rows, now=now, kline_fn=kfn(pack(bars)))
    r = rows[0]
    assert r["atr_result"] == r["atr10_result"] == r["atr15_result"] == "unfilled"
    assert r["atr10_pnl"] == ""

    # 6) Still pending when now <= vu
    bars = [_bar(t0 + dt.timedelta(minutes=5), 101, 102.0, 100.5, 101.5)]
    rows = [dict(base, atr_result="pending")]
    rows, _, _ = evaluate_rows(rows, now=t0 + dt.timedelta(hours=1), kline_fn=kfn(pack(bars)))
    r = rows[0]
    assert r["atr10_result"] == "pending" and r["atr15_result"] == "pending"
    assert r["atr10_src"] == ""  # not tagged until it settles

    # 7) Do not overwrite a closed shadow
    rows = [dict(base, atr_result="sl", tp_atr10="104.0", atr10_result="tp", atr10_pnl="3.90", atr10_src="backfill",
                 tp_atr15="106.0", atr15_result="sl", atr15_pnl="-4.10", atr15_src="backfill")]
    rows, _, _ = evaluate_rows(rows, now=now, kline_fn=kfn(pack(bars)), fill_b=False)
    r = rows[0]
    assert r["atr10_result"] == "tp" and r["atr10_pnl"] == "3.90"

    # 8) Official B pnl helper
    r = dict(base, atr_result="tp", tp_atr="105.0", reason=reason)
    assert abs(b_pnl(r) - ((105/100-1)*100-0.1)) < 1e-9
    r = dict(base, atr_result="sl", tp_atr="105.0", stop="96.0")
    assert abs(b_pnl(r) - ((96/100-1)*100-0.1)) < 1e-9

    # 9) fmt_px follows reference decimals
    assert fmt_px(0.03133625, "0.03134") == "0.03134"
    assert fmt_px(1.252, "1.196") == "1.252" or fmt_px(1.252, "1.252") == "1.252"

    # 10) write/load round-trip on a temp journal
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        p = os.path.join(td, "j.csv")
        rows = [dict(base, atr_result="sl")]
        rows, fields, _ = evaluate_rows(rows, now=now, kline_fn=kfn(pack([
            _bar(t0 + dt.timedelta(minutes=5), 99, 100.5, 99.5, 100.2),
            _bar(t0 + dt.timedelta(minutes=10), 100.2, 100.4, 95.5, 97.0),
        ])), fill_b=False)
        write_journal(p, rows, fields, backup=False)
        loaded, lf = load_journal(p)
        assert "tp_atr10" in lf and "atr15_src" in lf
        assert loaded[0]["atr10_result"] == "sl"
        assert loaded[0]["atr_result"] == "sl"

    print("selftest ok")
    return 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--selftest" in argv or (argv and argv[0] == "selftest"):
        return selftest()
    dry = "--dry-run" in argv
    path = journal_path()
    if "--journal" in argv:
        i = argv.index("--journal")
        path = argv[i + 1]
    if not os.path.exists(path):
        print(f"저널 없음: {path}")
        return 1
    rows, fields = load_journal(path)
    if not rows:
        print("저널이 비어 있어요")
        return 0
    rows, fields, stats = evaluate_rows(rows)
    if not dry:
        bk = write_journal(path, rows, fields, backup=True)
        print(f"저장 {path}" + (f" (백업 {os.path.basename(bk)})" if bk else ""))
    else:
        print("dry-run: 저장하지 않음")
    print(
        f"B 갱신 {stats['b_filled']} | 그림자 채움 {stats['shadow_filled']} "
        f"(백필 태그 {stats['backfilled']}) | ATR 없음 생략 {stats['skipped_no_atr']} "
        f"| 미결 {stats['open_pending']} | 오류 {len(stats['errors'])}"
    )
    for err in stats["errors"]:
        print("ERR", err)
    for r in rows:
        if r.get("tp_atr"):
            print(
                r["time_kst"], r["coin"], r["tp_atr"], r.get("atr_result"),
                "10", r.get("tp_atr10"), r.get("atr10_result"), r.get("atr10_pnl"), r.get("atr10_src"),
                "15", r.get("tp_atr15"), r.get("atr15_result"), r.get("atr15_pnl"), r.get("atr15_src"),
            )
    return 0 if not stats["errors"] else 0  # errors are per-row; still exit 0 if some filled


if __name__ == "__main__":
    sys.exit(main())
