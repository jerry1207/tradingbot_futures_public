#!/usr/bin/env python3
"""단타 ATR 익절 배수 백테스트: 같은 진입·손절로 1.00× / 1.25× / 1.50× ATR1h을 비교.

후보·진입·손절·체결·24시간 만료 규칙은 bt_scalp.py 와 같습니다 (회차 09:00·21:00 KST,
회차당 최대 2개, 동시 보유 최대 4개, 1시간봉, 같은 봉에서 손절·익절이 함께 닿으면 손절).
익절만 다릅니다: 진입 + max(배수×ATR1h, 2%). 손익비 1.5 필터는 쓰지 않습니다.
(1.00×의 손익비는 약 1.33이라 필터를 적용하면 거의 전부 탈락해 비교가 안 됩니다.)
10/26 scalp_365 의 ATR 실행은 1.25×에 손익비>=1.5와 '익절 2% 미만 제외'를 써서
거래 집합이 조금 다를 수 있습니다. 슬롯 점유는 1.25× 청산 시각을 기준으로 해서
세 배수의 거래 집합이 같습니다. 봇 주문·설정은 건드리지 않습니다.

사용:
  python3 bt_scalp_atr_mult.py --days 365
  python3 bt_scalp_atr_mult.py --selftest
  BT_OUT=results/scalp_atr_mult python3 bt_scalp_atr_mult.py --days 365

결과 (기본: results/scalp_atr_mult/):
  scalp_summary.md
  scalp_trades.csv           한 행에 세 배수
  scalp_trades_atr10.csv     scalp_365 과 같은 열
  scalp_trades_atr.csv       1.25×
  scalp_trades_atr15.csv
"""
from __future__ import annotations

import argparse
import os
import sys
import tempfile

from bt_common import *
import bt_scalp as sc

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_OUT = os.path.join(HERE, "results", "scalp_atr_mult")
MULTS = (("1.00", 1.0, "atr10"), ("1.25", 1.25, "atr"), ("1.50", 1.5, "atr15"))
MIN_TP = 0.02


def out_dir(override=None):
    return override or os.environ.get("BT_OUT") or DEFAULT_OUT


def atr_tps(entry, at, tick):
    tps = {}
    for name, mult, _sfx in MULTS:
        raw = entry + max(mult * at, MIN_TP * entry)
        tps[name] = sc.ceil_t(raw, tick)
    return tps


def make_levels(px, at, tick):
    entry = sc.floor_t(px - 0.3 * at, tick)
    stop = max(entry - 0.75 * at, entry * (1 - 0.08))
    stop = sc.floor_t(stop, tick)
    if stop <= 0 or entry <= stop:
        return None
    return entry, stop, atr_tps(entry, at, tick)


def summarize_model(trades, key, per_trade):
    xs = [t for t in trades if key in t["models"]]
    if not xs:
        return None
    p = [t["models"][key]["pnl"] for t in xs]
    cum = peak = mdd = 0.0
    for v in p:
        cum += v
        peak = max(peak, cum)
        mdd = max(mdd, peak - cum)
    return [
        len(xs),
        round(sum(1 for v in p if v > 0) / len(p) * 100, 1),
        round(sum(p), 2),
        round(sum(p) / len(p), 3),
        round(sum(t["models"][key]["fee"] for t in xs), 2),
        round(sum(t["models"][key]["dust"] for t in xs), 2),
        round(sum(t["models"][key].get("funding", 0) for t in xs), 2),
        round(mdd, 2),
        round(sum(p) / len(p) / per_trade * 100, 3),
    ]


def why_counts(trades):
    why = {}
    for t in trades:
        why[t["why"]] = why.get(t["why"], 0) + 1
    return why


def model_table(trades, per_trade):
    names = [("spot", "현물 (지금)"), ("spot_bnb", "현물+BNB 수수료"), ("futures", "선물 1배")]
    H = ["수수료 모델", "거래수", "승률%", "총손익$", "건당평균$", "수수료합$", "먼지$", "펀딩$", "누적손익 최대낙폭$", f"${per_trade:g}당 기대값%"]
    rows = []
    for key, label in names:
        st = summarize_model(trades, key, per_trade)
        if st:
            rows.append([label] + st)
    return H, rows


def trade_row_365(t):
    return [
        kst(t["slot"]), t["sym"], t["entry"], t["stop"], t["tp"], t["fill"], kst(t["fill_t"]),
        round(t["exit"], 8), kst(t["exit_t"]), t["why"], t["vol_x"],
        round(t["models"]["spot"]["pnl"], 4), round(t["models"]["spot"]["dust"], 4),
        round(t["models"]["spot_bnb"]["pnl"], 4),
        round(t["models"]["futures"]["pnl"], 4) if "futures" in t["models"] else "",
    ]


HEADER_365 = [
    "회차(KST)", "심볼", "진입", "손절", "익절", "체결가", "체결(KST)", "청산가", "청산(KST)", "사유", "거래량배수",
    "현물손익$", "현물먼지$", "BNB손익$", "선물손익$",
]


def write_outputs(dest, md, groups, combined):
    os.makedirs(dest, exist_ok=True)
    with open(os.path.join(dest, "scalp_summary.md"), "w", encoding="utf-8") as f:
        f.write(md)
    write_csv(
        os.path.join(dest, "scalp_trades.csv"),
        [
            "회차(KST)", "심볼", "진입", "손절", "거래량배수", "체결가", "체결(KST)",
            "익절1.00", "사유1.00", "청산가1.00", "청산(KST)1.00", "선물손익1.00$",
            "익절1.25", "사유1.25", "청산가1.25", "청산(KST)1.25", "선물손익1.25$",
            "익절1.50", "사유1.50", "청산가1.50", "청산(KST)1.50", "선물손익1.50$",
        ],
        combined,
    )
    for name, _mult, sfx in MULTS:
        write_csv(os.path.join(dest, f"scalp_trades_{sfx}.csv"), HEADER_365, [trade_row_365(t) for t in groups[name]])
    return dest


def build_md(a, data, groups, unfilled, rejects, dest):
    md = f"# 단타 ATR 익절 배수 백테스트 (최근 {a.days}일, 대상 {len(data)}개, 1.00× / 1.25× / 1.50×)\n\n"
    md += (
        "- 같은 진입·손절·체결 경로에서 익절만 바꿉니다. 익절 = 진입 + max(배수×ATR1h, 2%). "
        "손익비 1.5 필터는 사용하지 않습니다.\n"
        "- 슬롯 점유는 1.25× 청산 시각 기준이라 세 배수의 거래 집합이 같습니다.\n"
        f"- 체결 {len(groups['1.25'])}건, 미체결 취소 {unfilled}건.\n"
        "- 펀딩: "
        + ("가정치 0.01%/8h" if (a.assume_funding) else "실제 이력(못 받으면 가정치)")
        + "; 선물 없는 코인은 선물 모델에서 빠짐\n"
        "- 먼지$ 는 현물에서 수수료 때문에 못 판 코인 가치 (손익에 이미 손실로 반영)\n"
        f"- 금액 단위는 거래당 ${a.per_trade:g} (scalp_365 와 동일). "
        "비율은 거래 금액과 무관합니다. $180 으로 환산하면 총손익·건당·낙폭에 9를 곱하면 됩니다.\n"
        "- 과거 자동 규칙 결과일 뿐이며, 피코가 고른 실제 제안(저널)과 거래 집합이 다릅니다. "
        "저널 비교는 같은 폴더의 journal_compare.md 를 보세요.\n\n"
    )
    H = ["배수", "거래수", "승률%", "총손익$", "건당평균$", "수수료합$", "펀딩$", "누적손익 최대낙폭$", f"${a.per_trade:g}당 기대값%", "청산 사유"]
    rows = []
    for name, _m, _s in MULTS:
        st = summarize_model(groups[name], "futures", a.per_trade)
        why = why_counts(groups[name])
        if not st:
            rows.append([f"{name}× 선물 1배", 0, "", "", "", "", "", "", "", str(why)])
        else:
            rows.append([f"{name}× 선물 1배", st[0], st[1], st[2], st[3], st[4], st[6], st[7], st[8], str(why)])
    md += "## 선물 1배 비교 (실주문과 같은 방향)\n\n"
    md += md_table(H, rows) + "\n"
    md += "비교 기준은 승률보다 건당 순익입니다. 배수를 올리면 익절이 멀어져 승률은 보통 낮아집니다.\n"
    for name, _m, _s in MULTS:
        mh, mr = model_table(groups[name], a.per_trade)
        md += f"\n## {name}× 수수료 모델\n\n"
        md += md_table(mh, mr) + "\n"
    md += "\n거절 사유 상위: " + ", ".join(f"{k} {v}" for k, v in sorted(rejects.items(), key=lambda x: -x[1])[:8]) + "\n"
    md += f"\n결과 폴더: {dest}\n"
    return md


def run(a):
    dest = out_dir(getattr(a, "out", None))
    print("심볼 목록 조회...")
    sfl = spot_filters()
    try:
        tick = {t["symbol"]: float(t["quoteVolume"]) for t in get("spot", "/api/v3/ticker/24hr")}
    except Exception:
        tick = {}
    syms = [s for s, f in sfl.items() if not sc.excluded(f["base"]) and tick.get(s, 0) >= a.universe_min_qv]
    syms.sort(key=lambda s: -tick.get(s, 0))
    if a.max_symbols:
        syms = syms[:a.max_symbols]
    ff = futures_filters() if not a.no_futures_info else {}
    perp_known = bool(ff)
    print(f"대상 {len(syms)}개, 선물 상장 정보 {'있음' if perp_known else '없음(전부 선물 있다고 가정)'}")
    end = now_ms()
    start = end - a.days * DAY_MS
    load_from = start - 12 * DAY_MS
    data = {}
    for i, s in enumerate(syms):
        try:
            data[s] = klines(a.data_market, s, "1h", load_from, quiet=True)
        except Exception as e:
            print(f"  {s} 실패: {str(e)[:60]}")
        if (i + 1) % 20 == 0:
            print(f"  다운로드 {i + 1}/{len(syms)}", flush=True)
    index = {s: {k[0]: j for j, k in enumerate(rows)} for s, rows in data.items()}
    fund = Funding(use_real=not a.assume_funding)
    slot = (start // (12 * HOUR_MS) + 1) * 12 * HOUR_MS
    open_list = []
    groups = {name: [] for name, _m, _s in MULTS}
    unfilled, rejects = 0, {}
    while slot < end - 13 * HOUR_MS:
        open_list = [(t, s) for t, s in open_list if t > slot]
        busy = {s for _, s in open_list}
        cands = []
        for s, rows in data.items():
            j = index[s].get(slot - HOUR_MS)
            if j is None or j < 220 or s in busy:
                continue
            h1 = rows[max(0, j - 119): j + 1]
            h4 = sc.agg4h(rows[max(0, j - 487): j + 1])[-120:]
            m, why = sc.evaluate(a, h1, h4)
            if why:
                rejects[why] = rejects.get(why, 0) + 1
                continue
            cands.append((m["vol_x"], s, m, j))
        cands.sort(reverse=True)
        for vx, s, m, j in cands[:2]:
            if len(open_list) >= a.max_open:
                break
            lv = make_levels(m["px"], m["atr"], sfl[s]["tick"])
            if not lv:
                rejects["가격"] = rejects.get("가격", 0) + 1
                continue
            e, st, tps = lv
            paths = {}
            for name, _mult, _sfx in MULTS:
                paths[name] = sc.simulate_path(data[s], j + 1, e, st, tps[name], 24, 12)
            if paths["1.25"] is None:
                unfilled += 1
                open_list.append((slot + 12 * HOUR_MS, s))
                continue
            base = sfl[s]["base"]
            has_perp = (base in ff) if perp_known else True
            for name, _mult, _sfx in MULTS:
                r = paths[name]
                if r is None:
                    continue
                r = dict(r)
                r.update({"sym": s, "slot": slot, "entry": e, "stop": st, "tp": tps[name], "vol_x": round(vx, 2), "mult": name})
                r["models"] = sc.pnl_models(r, sfl[s]["step"], a, fund, has_perp)
                groups[name].append(r)
            open_list.append((max(slot + 12 * HOUR_MS, paths["1.25"]["exit_t"]), s))
        slot += 12 * HOUR_MS
    md, combined = finish(a, data, groups, unfilled, rejects, dest)
    print("\n" + md)
    print(f"결과 파일: {dest}/scalp_summary.md, scalp_trades.csv, scalp_trades_atr{{10,,15}}.csv")
    return 0


def finish(a, data, groups, unfilled, rejects, dest):
    combined = []
    n = len(groups["1.25"])
    # Align by (slot, sym) — same universe
    idx = {name: {(t["slot"], t["sym"]): t for t in groups[name]} for name in groups}
    for t12 in groups["1.25"]:
        key = (t12["slot"], t12["sym"])
        row = [kst(t12["slot"]), t12["sym"], t12["entry"], t12["stop"], t12["vol_x"], t12["fill"], kst(t12["fill_t"])]
        for name, _m, _s in MULTS:
            t = idx[name].get(key)
            if not t:
                row += ["", "", "", "", ""]
            else:
                fp = t["models"]["futures"]["pnl"] if "futures" in t["models"] else ""
                row += [t["tp"], t["why"], round(t["exit"], 8), kst(t["exit_t"]), round(fp, 4) if fp != "" else ""]
        combined.append(row)
    md = build_md(a, data, groups, unfilled, rejects, dest)
    write_outputs(dest, md, groups, combined)
    return md, combined


def _bar(ts, o, h, l, c, vol=1.0):
    return [ts, o, h, l, c, vol, ts + HOUR_MS]


def selftest():
    # TP math
    tps = atr_tps(100.0, 4.0, 0.01)
    assert abs(tps["1.00"] - 104.0) < 1e-9, tps
    assert abs(tps["1.25"] - 105.0) < 1e-9, tps
    assert abs(tps["1.50"] - 106.0) < 1e-9, tps
    tps_f = atr_tps(100.0, 1.2, 0.01)
    assert abs(tps_f["1.00"] - 102.0) < 1e-9
    assert abs(tps_f["1.25"] - 102.0) < 1e-9
    assert abs(tps_f["1.50"] - 102.0) < 1e-9
    tps_m = atr_tps(100.0, 1.4, 0.01)
    assert abs(tps_m["1.00"] - 102.0) < 1e-9
    assert abs(tps_m["1.25"] - 102.0) < 1e-9
    assert abs(tps_m["1.50"] - 102.1) < 1e-9

    # Path: fill at first bar, then 1.00 hits, later 1.25/1.50
    t0 = 1_700_000_000_000 // HOUR_MS * HOUR_MS
    h1 = [
        _bar(t0, 100, 100.2, 99.8, 100.1),          # fill (low <= 100)
        _bar(t0 + HOUR_MS, 100.1, 104.5, 100.0, 104.0),  # 1.00 tp
        _bar(t0 + 2 * HOUR_MS, 104.0, 107.0, 103.5, 106.5),
    ]
    r10 = sc.simulate_path(h1, 0, 100.0, 96.0, 104.0, 24, 12)
    r12 = sc.simulate_path(h1, 0, 100.0, 96.0, 105.0, 24, 12)
    r15 = sc.simulate_path(h1, 0, 100.0, 96.0, 106.0, 24, 12)
    assert r10 and r10["why"] == "익절" and abs(r10["exit"] - 104.0) < 1e-9, r10
    assert r12 and r12["why"] == "익절", r12
    assert r15 and r15["why"] == "익절", r15

    # Same-bar tie → stop (low and high both hit after fill bar)
    h2 = [
        _bar(t0, 100, 100.2, 99.8, 100.0),
        _bar(t0 + HOUR_MS, 100, 107.0, 95.0, 101.0),
    ]
    r = sc.simulate_path(h2, 0, 100.0, 96.0, 104.0, 24, 12)
    assert r and r["why"] == "손절", r

    # Timeout uses open of the 24h bar
    h3 = [_bar(t0 + i * HOUR_MS, 100.5, 101.0, 99.5 if i == 0 else 99.7, 100.6) for i in range(26)]
    r = sc.simulate_path(h3, 0, 100.0, 96.0, 110.0, 24, 12)
    assert r and r["why"] == "24h정리", r

    # Write format
    class A:
        days = 1
        per_trade = 20.0
        assume_funding = True

    def fake(why, tp, pnl):
        return {
            "slot": t0, "sym": "AAAUSDT", "entry": 100.0, "stop": 96.0, "tp": tp,
            "fill": 100.0, "fill_t": t0, "exit": tp if why == "익절" else 96.0,
            "exit_t": t0 + HOUR_MS, "why": why, "vol_x": 3.0,
            "models": {
                "spot": {"pnl": pnl, "fee": 0.04, "dust": 0.0},
                "spot_bnb": {"pnl": pnl, "fee": 0.03, "dust": 0.0},
                "futures": {"pnl": pnl, "fee": 0.01, "dust": 0.0, "funding": 0.0},
            },
        }

    groups = {
        "1.00": [fake("익절", 104.0, 0.7)],
        "1.25": [fake("손절", 105.0, -0.8)],
        "1.50": [fake("손절", 106.0, -0.8)],
    }
    with tempfile.TemporaryDirectory() as td:
        md, combined = finish(A(), {"AAAUSDT": h1}, groups, 0, {"거래량": 1}, td)
        assert os.path.exists(os.path.join(td, "scalp_summary.md"))
        assert os.path.exists(os.path.join(td, "scalp_trades.csv"))
        assert os.path.exists(os.path.join(td, "scalp_trades_atr10.csv"))
        assert os.path.exists(os.path.join(td, "scalp_trades_atr.csv"))
        assert os.path.exists(os.path.join(td, "scalp_trades_atr15.csv"))
        raw = open(os.path.join(td, "scalp_trades_atr.csv"), encoding="utf-8-sig").readline().strip().split(",")
        assert raw == HEADER_365, raw
        assert "1.00× 선물 1배" in md and "1.25× 선물 1배" in md
        assert combined and combined[0][2] == 100.0
    print("selftest ok")
    return 0


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--days", type=int, default=365)
    p.add_argument("--per-trade", type=float, default=20.0)
    p.add_argument("--max-open", type=int, default=4)
    p.add_argument("--min-qv", type=float, default=5_000_000)
    p.add_argument("--universe-min-qv", type=float, default=1_000_000)
    p.add_argument("--max-symbols", type=int, default=0)
    p.add_argument("--slippage", type=float, default=0.0005)
    p.add_argument("--data-market", choices=["spot"], default="spot")
    p.add_argument("--assume-funding", action="store_true")
    p.add_argument("--no-funding", dest="funding", action="store_false")
    p.add_argument("--no-futures-info", action="store_true")
    p.add_argument("--out", help="결과 폴더 (기본 results/scalp_atr_mult 또는 BT_OUT)")
    p.add_argument("--selftest", action="store_true")
    a = p.parse_args()
    # bt_scalp.evaluate / pnl_models expect these attributes
    if not hasattr(a, "funding"):
        a.funding = True
    if a.selftest:
        return selftest()
    return run(a)


if __name__ == "__main__":
    sys.exit(main() or 0)
