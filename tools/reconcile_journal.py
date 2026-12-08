#!/usr/bin/env python3
"""저널(가상) ↔ 실전 체결(real_trades.csv) 대조 — 박스에서 실행. 주문·서버 접속 없음, 읽기만.

real_trades.csv 는 봇보드 단타F 카드의 'CSV 받기' (GET /api/real_trades.csv) 또는 서버 ~/scalpbot_futures/real_trades.csv.
저널은 피코 박스의 /workspace/crypto-watcher/scalp_journal.csv (가상 결과, 실주문 익절 = B: tp_atr / atr_result).

짝짓기: 같은 코인 + 서버 제안 시각(proposal_kst)이 저널 time_kst 와 --window-min 분(기본 90) 안. 여러 개면 진입가가 가장 가까운 것.
보고: 진입 체결가 차이(%), 결과 불일치(tp/sl/timeout), 가상만 체결(실전 미체결) / 실전만 체결, 손익 차이(%p, 실전은 수수료·펀딩 포함 순손익),
      서버에 없는 저널 제안(피드 미도달 등), 저널에 없는 실전 거래(스크리너 버튼 등).

  python3 tools/reconcile_journal.py --real ~/Downloads/real_trades_20261204_0900.csv
  python3 tools/reconcile_journal.py --real real_trades.csv --since 2026-12-04 --out /workspace/recon/
  python3 tools/reconcile_journal.py --selftest
"""
import argparse, csv, datetime as dt, os, sys

KST = dt.timezone(dt.timedelta(hours=9))
DEFAULT_JOURNAL = "/workspace/crypto-watcher/scalp_journal.csv"
FEE_SPOT, FEE_FUT = 0.3, 0.1             # same as tools/scalp_journal/atr_eval.py
NORM = {"tp": "tp", "sl": "sl", "stop": "sl", "timeout": "timeout", "unfilled": "unfilled", "manual": "manual"}

def parse(s):
    if not s:
        return None
    try:
        t = dt.datetime.fromisoformat(str(s).strip())
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=KST)

def fnum(x):
    try:
        return float(x) if x not in ("", None) else None
    except ValueError:
        return None

def read_csv(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))

def journal_virtual(r):
    """-> (outcome, pnl_pct, basis) for the live rule B (tp_atr / atr_result); rows before B -> A result."""
    ar = (r.get("atr_result") or "").strip()
    fee = FEE_FUT if "선물" in (r.get("reason") or "") else FEE_SPOT
    e, sl, tpb = fnum(r.get("entry")), fnum(r.get("stop")), fnum(r.get("tp_atr"))
    if ar and tpb:
        o = NORM.get(ar, ar)
        if o == "tp" and e:
            return o, (tpb / e - 1) * 100 - fee, "B"
        if o == "sl" and e and sl:
            return o, (sl / e - 1) * 100 - fee, "B"
        if o == "timeout":
            for res, pc in (("result", "pnl_pct"), ("atr15_result", "atr15_pnl"), ("atr10_result", "atr10_pnl")):
                if (r.get(res) or "") == "timeout" and fnum(r.get(pc)) is not None:
                    return o, fnum(r.get(pc)), "B"
            return o, None, "B"
        return o, None, "B"
    o = NORM.get((r.get("result") or "").strip(), (r.get("result") or "").strip())
    return o, fnum(r.get("pnl_pct")), "A"

def virt_filled(o):
    return o in ("tp", "sl", "timeout", "open")

def match(journal, real, window_min=90):
    """-> list of (journal_row or None, real_row or None)."""
    used, pairs = set(), []
    byc = {}
    for i, r in enumerate(real):
        byc.setdefault((r.get("coin") or "").upper(), []).append(i)
    for j in journal:
        t = parse(j.get("time_kst")); coin = (j.get("coin") or "").upper(); e = fnum(j.get("entry"))
        best = None
        for i in byc.get(coin, []):
            if i in used:
                continue
            r = real[i]; tr = parse(r.get("proposal_kst")) or parse(r.get("entry_kst"))
            if not t or not tr or abs((tr - t).total_seconds()) > window_min * 60:
                continue
            pe = fnum(r.get("planned_entry"))
            score = (abs(pe / e - 1) if (pe and e) else 1.0, abs((tr - t).total_seconds()))
            if best is None or score < best[0]:
                best = (score, i)
        if best:
            used.add(best[1]); pairs.append((j, real[best[1]]))
        else:
            pairs.append((j, None))
    pairs += [(None, r) for i, r in enumerate(real) if i not in used]
    return pairs

DETAIL_COLS = ["kind", "coin", "journal_time_kst", "server_proposal_kst", "journal_entry", "real_entry_px", "entry_slip_pct",
               "virtual_outcome", "virtual_basis", "virtual_pnl_pct", "real_status", "real_outcome", "real_net_pct", "real_net_usdt",
               "real_fees_usdt", "pnl_diff_pp", "note"]

def compare(journal, real, since=None, until=None, window_min=90):
    def keep_j(j):
        t = parse(j.get("time_kst"))
        return t and (not since or t >= since) and (not until or t < until)
    def keep_r(r):
        t = parse(r.get("proposal_kst")) or parse(r.get("entry_kst"))
        return t and (not since or t >= since) and (not until or t < until)
    J = [j for j in journal if keep_j(j)]; R = [r for r in real if keep_r(r)]
    out = []
    for j, r in match(J, R, window_min):
        d = {k: "" for k in DETAIL_COLS}
        if j:
            vo, vp, basis = journal_virtual(j)
            d.update(coin=j.get("coin"), journal_time_kst=j.get("time_kst"), journal_entry=j.get("entry"), virtual_outcome=vo,
                     virtual_basis=basis, virtual_pnl_pct=round(vp, 2) if vp is not None else "")
        if r:
            ro = NORM.get(r.get("exit_reason") or "", r.get("exit_reason") or "") if r.get("status") == "closed" else ""
            d.update(coin=d["coin"] or r.get("coin"), server_proposal_kst=r.get("proposal_kst"), real_entry_px=r.get("entry_px"),
                     real_status=r.get("status"), real_outcome=ro, real_net_pct=r.get("net_pct"), real_net_usdt=r.get("net_usdt"),
                     real_fees_usdt=r.get("fees_usdt"))
            je, rp = fnum(d["journal_entry"]) or fnum(r.get("planned_entry")), fnum(r.get("entry_px"))
            if je and rp:
                d["entry_slip_pct"] = round((rp / je - 1) * 100, 3)
        if j and not r:
            d["kind"] = "journal_only"; d["note"] = "서버 기록 없음 (피드 미도달·서버 거부·자동주문 아님 등)"
        elif r and not j:
            d["kind"] = "real_only"; d["note"] = "저널에 없는 실전 거래 (스크리너 버튼·수동 등)"
        else:
            vf = virt_filled(d["virtual_outcome"]); rf = d["real_status"] in ("closed", "open")
            if vf and not rf:
                d["kind"] = "missed_fill"; d["note"] = "가상은 체결, 실전은 미체결"
            elif rf and not vf and d["virtual_outcome"] in ("unfilled",):
                d["kind"] = "real_only_fill"; d["note"] = "실전만 체결 (가상은 미체결)"
            elif d["real_outcome"] and d["virtual_outcome"] in ("tp", "sl", "timeout") and d["real_outcome"] != d["virtual_outcome"]:
                d["kind"] = "outcome_mismatch"; d["note"] = f"가상 {d['virtual_outcome']} ↔ 실전 {d['real_outcome']}"
            else:
                d["kind"] = "match"
            vp, rp2 = fnum(d["virtual_pnl_pct"]), fnum(d["real_net_pct"])
            if vp is not None and rp2 is not None:
                d["pnl_diff_pp"] = round(rp2 - vp, 2)
        out.append(d)
    return out

def summary(rows):
    k = {}
    for d in rows:
        k[d["kind"]] = k.get(d["kind"], 0) + 1
    both = [d for d in rows if d["kind"] in ("match", "outcome_mismatch") and fnum(d["virtual_pnl_pct"]) is not None and fnum(d["real_net_pct"]) is not None]
    def wr(xs, key):
        v = [fnum(d[key]) for d in xs]; return (round(sum(1 for x in v if x > 0) / len(v) * 100, 1) if v else None, round(sum(v), 2))
    vw, vs = wr(both, "virtual_pnl_pct"); rw, rs = wr(both, "real_net_pct")
    slips = [fnum(d["entry_slip_pct"]) for d in rows if fnum(d["entry_slip_pct"]) is not None]
    lines = ["# 저널(가상) ↔ 실전 체결 대조", "",
             f"- 짝지어진 거래(둘 다 종료): {len(both)}건 — 가상 B 승률 {vw}% · 합계 {vs:+.2f}%  /  실전 승률 {rw}% · 순손익 합계 {rs:+.2f}% (수수료·펀딩 포함)" if both
             else "- 짝지어진 종료 거래가 아직 없어요.",
             f"- 진입 체결가 차이 평균 {sum(slips) / len(slips):+.3f}% ({len(slips)}건, + = 저널 진입가보다 비싸게 삼)" if slips else "- 진입 체결가 비교 없음",
             f"- 결과 불일치 {k.get('outcome_mismatch', 0)}건 · 가상만 체결(실전 미체결) {k.get('missed_fill', 0)}건 · 실전만 체결 {k.get('real_only_fill', 0)}건",
             f"- 서버 기록 없는 저널 제안 {k.get('journal_only', 0)}건 · 저널에 없는 실전 거래 {k.get('real_only', 0)}건 · 일치 {k.get('match', 0)}건", ""]
    bad = [d for d in rows if d["kind"] in ("outcome_mismatch", "missed_fill", "real_only_fill")]
    if bad:
        lines.append("## 확인할 거래")
        for d in bad:
            lines.append(f"- {d['journal_time_kst'][:16]} {d['coin']}: {d['note']} · 가상 {d['virtual_pnl_pct'] or '-'}% / 실전 {d['real_net_pct'] or '-'}%"
                         + (f" · 진입 차이 {d['entry_slip_pct']}%" if d['entry_slip_pct'] != "" else ""))
    return "\n".join(lines)

def main(argv=None):
    ap = argparse.ArgumentParser(description="저널(가상) ↔ real_trades.csv(실전) 대조 (읽기 전용)")
    ap.add_argument("--real", help="real_trades.csv (봇보드 'CSV 받기')")
    ap.add_argument("--journal", default=os.environ.get("SCALP_JOURNAL") or DEFAULT_JOURNAL)
    ap.add_argument("--since", help="YYYY-MM-DD (KST, 포함)"); ap.add_argument("--until", help="YYYY-MM-DD (KST, 미포함)")
    ap.add_argument("--window-min", type=int, default=90)
    ap.add_argument("--out", help="폴더: reconcile_detail.csv + reconcile_summary.md 저장")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args(argv)
    if a.selftest:
        return selftest()
    if not a.real:
        ap.error("--real 이 필요해요")
    day = lambda s: dt.datetime.fromisoformat(s).replace(tzinfo=KST) if s else None
    rows = compare(read_csv(a.journal), read_csv(a.real), day(a.since), day(a.until), a.window_min)
    text = summary(rows); print(text)
    if a.out:
        os.makedirs(a.out, exist_ok=True)
        with open(os.path.join(a.out, "reconcile_detail.csv"), "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=DETAIL_COLS); w.writeheader(); w.writerows(rows)
        open(os.path.join(a.out, "reconcile_summary.md"), "w", encoding="utf-8").write(text + "\n")
        print(f"\n저장: {a.out}/reconcile_detail.csv, reconcile_summary.md")
    return 0

def selftest():
    j = [  # B tp, B sl, B unfilled, A-only stop, not on server
        {"time_kst": "2026-12-04T09:05:00+09:00", "coin": "AAA", "entry": "1.000", "stop": "0.970", "tp_atr": "1.025", "atr_result": "tp", "reason": "[선물 1x long]", "result": "stop", "pnl_pct": "-3.1"},
        {"time_kst": "2026-12-04T09:05:00+09:00", "coin": "BBB", "entry": "2.00", "stop": "1.94", "tp_atr": "2.05", "atr_result": "sl", "reason": "[선물 1x long]", "result": "stop", "pnl_pct": "-3.1"},
        {"time_kst": "2026-12-04T16:05:00+09:00", "coin": "CCC", "entry": "3.0", "stop": "2.9", "tp_atr": "3.1", "atr_result": "tp", "reason": "[선물 1x long]", "result": "tp", "pnl_pct": "4"},
        {"time_kst": "2026-12-04T16:05:00+09:00", "coin": "DDD", "entry": "1.0", "stop": "0.9", "tp_atr": "1.1", "atr_result": "sl", "reason": "[선물 1x long]", "result": "stop", "pnl_pct": "-10"},
        {"time_kst": "2026-12-04T21:05:00+09:00", "coin": "EEE", "entry": "1.0", "stop": "0.9", "tp_atr": "1.1", "atr_result": "unfilled", "reason": "[선물 1x long]", "result": "unfilled", "pnl_pct": ""},
    ]
    r = [
        {"pid": "A1", "coin": "AAA", "status": "closed", "proposal_kst": "2026-12-04T09:07+09:00", "planned_entry": "1.0", "entry_px": "1.001", "exit_reason": "tp", "net_pct": "2.3", "net_usdt": "5.75", "fees_usdt": "0.15"},
        {"pid": "A2", "coin": "BBB", "status": "closed", "proposal_kst": "2026-12-04T09:07+09:00", "planned_entry": "2.0", "entry_px": "2.0", "exit_reason": "tp", "net_pct": "2.4", "net_usdt": "6", "fees_usdt": "0.15"},
        {"pid": "A3", "coin": "CCC", "status": "unfilled", "proposal_kst": "2026-12-04T16:06+09:00", "planned_entry": "3.0"},
        {"pid": "A4", "coin": "EEE", "status": "closed", "proposal_kst": "2026-12-04T21:06+09:00", "planned_entry": "1.0", "entry_px": "1.0", "exit_reason": "sl", "net_pct": "-10.1", "net_usdt": "-25", "fees_usdt": "0.1"},
        {"pid": "S1", "coin": "ZZZ", "status": "closed", "proposal_kst": "2026-12-04T09:46+09:00", "planned_entry": "5", "entry_px": "5", "exit_reason": "sl", "net_pct": "-3", "net_usdt": "-7.5", "fees_usdt": "0.1"},
        {"pid": "A9", "coin": "AAA", "status": "closed", "proposal_kst": "2026-12-04T13:30+09:00", "planned_entry": "1.0", "entry_px": "1.0", "exit_reason": "sl", "net_pct": "-3", "net_usdt": "-7.5", "fees_usdt": "0.1"},
    ]
    rows = compare(j, r)
    by = {(d["coin"], d["kind"]) for d in rows}
    assert ("AAA", "match") in by and ("BBB", "outcome_mismatch") in by and ("CCC", "missed_fill") in by
    assert ("DDD", "journal_only") in by and ("EEE", "real_only_fill") in by and ("ZZZ", "real_only") in by and ("AAA", "real_only") in by, by
    a = next(d for d in rows if d["coin"] == "AAA" and d["kind"] == "match")
    assert a["virtual_basis"] == "B" and abs(a["virtual_pnl_pct"] - 2.4) < 1e-9 and a["entry_slip_pct"] == 0.1 and a["pnl_diff_pp"] == -0.1, a
    s = summary(rows)
    assert "결과 불일치 1건" in s and "가상만 체결(실전 미체결) 1건" in s and "실전만 체결 1건" in s and "BBB" in s
    assert journal_virtual({"result": "stop", "pnl_pct": "-3.1", "entry": "1"})[2] == "A"
    rows2 = compare(j, r, since=dt.datetime(2026, 12, 4, 12, tzinfo=KST))
    assert not any(d["coin"] == "BBB" for d in rows2)
    print("reconcile_journal selftest OK")
    return 0

if __name__ == "__main__":
    sys.exit(main())
