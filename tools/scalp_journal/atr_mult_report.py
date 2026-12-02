#!/usr/bin/env python3
"""Compare ATR take-profit multipliers 1.0× / 1.25× (live B) / 1.5×.

Journal virtual results only. Real fills and account PnL are not confirmed.
Live take-profit stays 1.25×; 1.0 and 1.5 are shadows.

  python3 atr_mult_report.py
  python3 atr_mult_report.py --journal PATH
  python3 atr_mult_report.py --json
  python3 atr_mult_report.py --out ~/backtest_plan/results/scalp_atr_mult
      # writes journal_compare.md, journal_trades.csv
      # and appends a section to scalp_summary.md if that file already exists
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import io
import json
import os
import sys

import atr_eval as ev

KST = ev.KST
NOV2 = ev.NOV2
SWITCH = ev.SWITCH
SIZE = ev.SIZE_USD
TERMINAL = ev.TERMINAL


def usd(pct):
    return None if pct is None else round(pct / 100.0 * SIZE, 1)


def rnd(x, n=2):
    return None if x is None else round(x, n)


def parse(s):
    return ev.parse(s)


def row_time(r):
    return parse(r.get("time_kst") or "")


def shadow_pnl(r, pnl_col, res_col):
    res = r.get(res_col) or ""
    if res not in TERMINAL:
        return None
    raw = r.get(pnl_col) or ""
    if raw:
        try:
            return float(raw)
        except ValueError:
            return None
    return None


def b_row_pnl(r):
    return ev.b_pnl(r)


def stats(xs):
    d = [x for x in xs if x is not None]
    n = len(d)
    w = sum(1 for x in d if x > 0)
    s = sum(d)
    return {
        "n": n,
        "wins": w,
        "win_rate": rnd(w / n * 100.0, 1) if n else None,
        "sum_pct": rnd(s, 2),
        "per_trade_pct": rnd(s / n, 2) if n else None,
        "usd": usd(s) if n else None,
        "missing": len(xs) - n,
    }


def in_period(r, start, end=None):
    t = row_time(r)
    if t is None or t < start:
        return False
    if end is not None and t >= end:
        return False
    return True


def all_closed(r):
    return (
        (r.get("atr_result") or "") in TERMINAL
        and (r.get("atr10_result") or "") in TERMINAL
        and (r.get("atr15_result") or "") in TERMINAL
        and ev.b_pnl(r) is not None
        and shadow_pnl(r, "atr10_pnl", "atr10_result") is not None
        and shadow_pnl(r, "atr15_pnl", "atr15_result") is not None
    )


def period_report(rows, start, end=None):
    cand = [r for r in rows if in_period(r, start, end)]
    closed = [r for r in cand if all_closed(r)]
    backfilled = sum(
        1 for r in closed
        if (r.get("atr10_src") == "backfill" or r.get("atr15_src") == "backfill")
    )
    no_shadow = sum(
        1 for r in cand
        if (r.get("atr_result") or "") in TERMINAL and not all_closed(r)
    )
    variants = {
        "1.00": [shadow_pnl(r, "atr10_pnl", "atr10_result") for r in closed],
        "1.25": [b_row_pnl(r) for r in closed],
        "1.50": [shadow_pnl(r, "atr15_pnl", "atr15_result") for r in closed],
    }
    out = {
        "proposals": len(cand),
        "compared": len(closed),
        "backfilled": backfilled,
        "closed_but_incomplete": no_shadow,
        "variants": {k: stats(v) for k, v in variants.items()},
    }
    return out, closed


def fmt_line(name, st):
    if not st["n"]:
        return f"  {name}  0건"
    return (
        f"  {name}  {st['n']}건  승률 {st['win_rate']:.1f}% ({st['wins']}승)  "
        f"합 {st['sum_pct']:+.2f}%  건당 {st['per_trade_pct']:+.2f}%  "
        f"약 {st['usd']:+.1f}$ (@$180)"
    )


def print_period(title, data, fh):
    fh.write(f"\n{title}\n")
    fh.write(
        f"  세 배수 모두 종료 {data['compared']}건 "
        f"(그중 백필 {data['backfilled']}건, 제안 {data['proposals']}건, "
        f"B는 끝났지만 그림자 미완 {data['closed_but_incomplete']}건)\n"
    )
    for key, label in (("1.00", "1.00×"), ("1.25", "1.25× (실주문 B)"), ("1.50", "1.50×")):
        fh.write(fmt_line(label, data["variants"][key]) + "\n")


def render_text(now, p1, p2):
    buf = io.StringIO()
    buf.write("ATR 익절 배수 비교 (1.00 / 1.25 / 1.50)\n")
    buf.write(
        "저널 기준 가상 결과입니다. 실제 체결 손익은 확인하지 않았습니다. "
        "실주문 익절은 1.25×ATR(B)이며 1.0×·1.5×는 그림자입니다.\n"
    )
    buf.write(f"기준 시각 {now.isoformat()} (Asia/Seoul)\n")
    print_period("11/2 이후", p1, buf)
    print_period("11/20 16시 전환 이후", p2, buf)
    return buf.getvalue()


def render_md(now, p1, p2):
    def table(data):
        lines = [
            "",
            "| 배수 | 거래수 | 승률% | 합% | 건당% | 환산$ (@$180) |",
            "|---|---:|---:|---:|---:|---:|",
        ]
        for key, label in (("1.00", "1.00×"), ("1.25", "1.25× (실주문 B)"), ("1.50", "1.50×")):
            st = data["variants"][key]
            if not st["n"]:
                lines.append(f"| {label} | 0 | | | | |")
                continue
            lines.append(
                f"| {label} | {st['n']} | {st['win_rate']:.1f} | "
                f"{st['sum_pct']:+.2f} | {st['per_trade_pct']:+.2f} | {st['usd']:+.1f} |"
            )
        lines.append("")
        lines.append(
            f"세 배수 모두 종료 {data['compared']}건 "
            f"(백필 {data['backfilled']}건, 제안 {data['proposals']}건, "
            f"그림자 미완 {data['closed_but_incomplete']}건)."
        )
        return "\n".join(lines) + "\n"

    md = []
    md.append("# 단타 저널 ATR 익절 배수 비교 (1.00 / 1.25 / 1.50)")
    md.append("")
    md.append(f"- 기준 시각: {now.isoformat()} (Asia/Seoul)")
    md.append("- 출처: 어시스턴트 박스 `scalp_journal.csv` 가상 결과. 실제 체결 손익은 확인하지 않음.")
    md.append("- 실주문 익절은 1.25×ATR1h(+2% 하한)이며, 1.00×·1.50×는 같은 진입·손절·24시간 만료의 그림자.")
    md.append("- 승리는 수수료 포함 손익이 0보다 큰 거래.")
    md.append("")
    md.append("## 11/2 이후")
    md.append(table(p1))
    md.append("## 11/20 16시 전환 이후")
    md.append(table(p2))
    return "\n".join(md) + "\n"


def trade_rows(rows):
    header = [
        "시간(KST)", "심볼", "진입", "손절",
        "익절1.00", "결과1.00", "손익1.00%",
        "익절1.25", "결과1.25", "손익1.25%",
        "익절1.50", "결과1.50", "손익1.50%",
        "출처", "구간",
    ]
    out = []
    for r in rows:
        if not (r.get("tp_atr10") or r.get("tp_atr") or r.get("tp_atr15")):
            continue
        t = row_time(r)
        period = []
        if t and t >= NOV2:
            period.append("11/2이후")
        if t and t >= SWITCH:
            period.append("전환이후")
        src = r.get("atr10_src") or r.get("atr15_src") or ""
        bp = b_row_pnl(r)
        out.append([
            r.get("time_kst"), r.get("coin"), r.get("entry"), r.get("stop"),
            r.get("tp_atr10"), r.get("atr10_result"), r.get("atr10_pnl"),
            r.get("tp_atr"), r.get("atr_result"), "" if bp is None else f"{bp:.2f}",
            r.get("tp_atr15"), r.get("atr15_result"), r.get("atr15_pnl"),
            src, "+".join(period),
        ])
    return header, out


def save_out(out_dir, now, text, p1, p2, rows):
    os.makedirs(out_dir, exist_ok=True)
    md_path = os.path.join(out_dir, "journal_compare.md")
    csv_path = os.path.join(out_dir, "journal_trades.csv")
    md = render_md(now, p1, p2)
    with open(md_path, "w", encoding="utf-8") as f:
        f.write(md)
    header, body = trade_rows(rows)
    ev_write = True
    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(body)
    summary = os.path.join(out_dir, "scalp_summary.md")
    marker = "<!-- journal-atr-mult-compare -->"
    section = (
        f"\n{marker}\n"
        f"## 저널 그림자 비교 (추가, {now.isoformat()} Asia/Seoul)\n\n"
        f"{md}"
    )
    if os.path.exists(summary):
        prev = open(summary, encoding="utf-8").read()
        if marker in prev:
            head, _sep, _rest = prev.partition(marker)
            open(summary, "w", encoding="utf-8").write(head.rstrip() + "\n" + section)
        else:
            open(summary, "a", encoding="utf-8").write("\n" + section)
    # also drop a plain-text copy next to the md
    with open(os.path.join(out_dir, "journal_compare.txt"), "w", encoding="utf-8") as f:
        f.write(text)
    return md_path, csv_path


def main():
    ap = argparse.ArgumentParser(description="ATR 익절 배수 비교 리포트")
    ap.add_argument("--journal")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--out", help="결과 폴더 (journal_compare.md / journal_trades.csv 저장, scalp_summary.md 가 있으면 섹션 추가)")
    args = ap.parse_args()
    path = ev.journal_path(args.journal)
    if not os.path.exists(path):
        print(f"저널 없음: {path}")
        return 1
    rows = list(csv.DictReader(open(path, encoding="utf-8")))
    now = dt.datetime.now(KST)
    p1, _ = period_report(rows, NOV2)
    p2, _ = period_report(rows, SWITCH)
    payload = {
        "as_of": now.isoformat(),
        "note": "저널 기준 가상 결과입니다. 실제 체결 손익은 확인하지 않았습니다. 실주문 익절은 1.25×ATR(B)이며 1.0×·1.5×는 그림자입니다.",
        "since_1102": p1,
        "since_switch_1120_16": p2,
    }
    text = render_text(now, p1, p2)
    if args.json:
        json.dump(payload, sys.stdout, ensure_ascii=False, indent=2)
        print()
    else:
        sys.stdout.write(text)
        if not text.endswith("\n"):
            print()
    if args.out:
        md_path, csv_path = save_out(args.out, now, text, p1, p2, rows)
        print(f"저장 {md_path}")
        print(f"저장 {csv_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
