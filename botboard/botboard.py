#!/usr/bin/env python3
"""botboard: 웹 대시보드. 구현은 bb/ 패키지(config, util, market, collectors, calc, econ, actions, web).

  python3 botboard.py serve
  python3 botboard.py set-password
  python3 botboard.py snapshot
  python3 botboard.py selftest
  python3 botboard.py withdraw --amount 100 --date 2026-12-01 --kind monthly --memo "11월"
  python3 botboard.py allocation --realty-krw 0 --stock-krw 0 [--usdkrw 1450]
"""
import csv, json, os, sys, tempfile, threading, time
import bb.runtime as rt
from bb.runtime import KST, DAY_MS, VERSION
from datetime import datetime, timedelta
from bb.config import *
from bb.util import *
from bb.market import *
from bb.calc import *
from bb.collectors import *
from bb.econ import *
from bb.actions import *
from bb.web import *

def cmd_selftest():
    import tempfile
    rt.ECON_NET_ENABLED = False                       # selftest never touches the network
    rt.LEDGER_DIR = tempfile.mkdtemp(prefix="bb_ledger_")   # nor the real capital_ledger.json
    assert check_password("correct horse battery", hash_password("correct horse battery", 1000))
    assert not check_password("wrong", hash_password("correct horse battery", 1000))
    assert redact("bot123456789:AAAbbbCCCdddEEEfffGGGhhhIIIjjjKKK0") == "bot<토큰 숨김>"
    assert "<숨김>" in redact("url?a=1&signature=abcdef0123") and "abcdef0123" not in redact("signature=abcdef0123")
    assert "K" * 64 not in redact("key " + "K" * 64)
    with tempfile.TemporaryDirectory() as tmp:
        p = os.path.join(tmp, "config.json")
        with open(p, "w") as f:
            json.dump({"dry_run": False, "api_key": "AAA", "api_secret": "BBB", "telegram_token": "1:x", "telegram_chat_id": "42",
                       "feed_url": "https://ntfy.sh/DROPME_x", "feed_secret": "s", "nested": {"token": "t"}, "coins": ["BTC"]}, f)
        c = read_bot_cfg(tmp)
        assert c == {"dry_run": False, "coins": ["BTC"]}, c
        raw = read_json(p)
        assert "api_key" not in raw and "telegram_chat_id" not in raw and "token" not in raw["nested"]
        # log parsing (multi-line entries)
        os.makedirs(os.path.join(tmp, "logs"))
        with open(os.path.join(tmp, "logs", "x.log"), "w") as f:
            f.write("[2026-10-18 09:05:01 KST] 2026-10-17 계획 생성 (주문 1건)\nBTC: 종가 1 > SMA50 0.9 → 매수 $33\n"
                    "[2026-10-18 09:05:03 KST] 오류 (run): HTTP 500\n")
        e = read_log_entries(os.path.join(tmp, "logs", "x.log"))
        assert len(e) == 2 and "BTC" in e[0]["msg"] and e[1]["msg"].startswith("오류")
        # history: avg entry + realized %
        st = {"history": [{"t": "2026-10-18T09:05:00+09:00", "coin": "BTC", "side": "BUY", "qty": 1.0, "price": 100.0, "dry": True},
                          {"t": "2026-10-20T09:05:00+09:00", "coin": "BTC", "side": "SELL", "qty": 1.0, "price": 110.0, "dry": True}]}
        tr, ent = trend_history(st, {"dry_fee": 0.001})
        assert ent["BTC"] is None and abs(tr[1]["pnl_pct"] - ((110 * 0.999) / (100 * 1.001) - 1) * 100) < 0.01
    # combined curve sums step series
    cc = combined_curve([{"kind": "c4", "equity_curve": [[1, 100], [3, 110]]}, {"kind": "scalp", "real_curve": [[2, 5]]}])
    assert cc == [[1, 0.0], [2, 5.0], [3, 15.0]], cc
    # futures: mode/file choice, ledger undo is the exact inverse of the bot's booking, trade P&L incl. funding
    with tempfile.TemporaryDirectory() as tmp:
        for f in ("state.json", "state_dry.json"):
            open(os.path.join(tmp, f), "w").write("{}")
        assert pick_mode_f(tmp, {"dry_run": False}, "state", ".json")[2:4] == ("실전", os.path.join(tmp, "state.json"))
        assert pick_mode_f(tmp, {"dry_run": False, "testnet": True}, "state", ".json")[3].endswith("state_testnet.json")
        assert pick_mode_f(tmp, {"dry_run": True}, "journal", ".csv")[3].endswith("journal_dry.csv")
        assert pick_mode_f(tmp, {"dry_run": False}, "state", ".json")[4] == ["state_dry.json"]
    cash, qty = {"ETH": 100.0}, {"ETH": 0.0}
    buy = {"coin": "ETH", "side": "BUY", "qty": 0.025, "price": 3000.0, "quote": 75.0, "fee": 0.015}
    sell = {"coin": "ETH", "side": "SELL", "qty": 0.025, "price": 3300.0, "quote": 82.5, "fee": 0.04, "funding": -0.02, "pnl_usdt": 7.425}
    c1 = 100 - 75 - 0.015; c2 = c1 + 82.5 - 0.04 - 0.02          # what live_fill / record_close do to the sleeve
    cash["ETH"] = c2
    s7f_undo(sell, cash, qty, 0.0005); assert abs(cash["ETH"] - c1) < 1e-9 and abs(qty["ETH"] - 0.025) < 1e-12
    s7f_undo(buy, cash, qty, 0.0005); assert abs(cash["ETH"] - 100) < 1e-9 and qty["ETH"] == 0
    tr = s7f_trades({"history": [dict(buy, t="2026-10-27T09:15:00+09:00", lev=1), dict(sell, t="2026-10-30T09:15:00+09:00")]}, {})
    assert abs(tr[1]["pnl_usdt"] - 7.425) < 0.01 and abs(tr[1]["pnl_pct"] - 7.425 / 75.015 * 100) < 0.01
    fc = futures_curve([{"kind": "s7f", "equity_curve": [[1, 300], [3, 310]]}, {"kind": "scalpf", "real_curve": [[2, -1]]}])
    assert fc == [[1, 0.0], [2, -1.0], [3, 9.0]], fc
    # 2.1.0: Binance-style asset card from 단타봇F's account snapshot (P&L = equity change - net transfers, today = 09:00 KST)
    with tempfile.TemporaryDirectory() as tmp:
        jp = os.path.join(tmp, "account_snapshot.json"); hp = os.path.join(tmp, "account_history.csv")
        assert read_account({"account_snapshot": jp}) == {"available": False, "path": jp}
        T0 = utc_day_start(1_793_000_000_000); now = T0 + 3 * 3600_000
        assert datetime.fromtimestamp(T0 / 1000, KST).strftime("%H:%M") == "09:00"
        def write(rows, snap_t, eq, net):
            with open(hp, "w", encoding="utf-8", newline="") as f:
                w = csv.writer(f); w.writerow(["time_ms", "time_kst", "wallet_balance", "unrealized_pnl", "margin_balance", "available_balance", "net_transfers"])
                for t, e, n in rows:
                    w.writerow([t, kst(t), e, 0, e, e, n])
            json.dump({"v": 1, "time_ms": snap_t, "margin_balance": eq, "wallet_balance": eq - 2, "unrealized_pnl": 2, "available_balance": eq - 50,
                       "transfers": {"net": net, "recent": [{"time_ms": T0 + 3600_000, "amount": 100}]}, "history_file": "account_history.csv",
                       "api_key": "DROPME_x"}, open(jp, "w"))
        write([(T0 - 40 * DAY_MS, 400, 0), (T0 - 10 * DAY_MS, 450, 0), (T0 - 60_000, 500, 0), (T0 + 3600_000, 605, 100)], now - 60_000, 610, 100)
        a = read_account({"account_snapshot": jp}, now=now)
        assert a["available"] and a["equity"] == 610 and a["upnl"] == 2 and not a["stale"]
        assert a["today"]["pnl"] == 10 and a["today"]["pct"] == round(10 / 600 * 100, 2) and not a["today"]["partial"]
        assert a["d7"]["pnl"] == 60 and a["d30"]["pnl"] == 110 and a["total"]["pnl"] == 110 and a["net_transfers_total"] == 100
        assert len(a["equity_curve"]) == 4 and a["equity_curve"][-1] == [now - 60_000, 610]    # 30-day window, snapshot appended
        assert a["daily"][-1]["pnl"] == 10 and "DROPME_x" not in json.dumps(a)
        write([(T0 - 2 * DAY_MS, 500, 0)], now - 30 * 60_000, 490, 0)                               # short history + stale
        a = read_account({"account_snapshot": jp}, now=now)
        assert a["stale"] and a["d7"]["partial"] and a["d7"]["pnl"] == -10 and a["total"]["pnl"] == -10
        json.dump({"margin_balance": 1}, open(jp, "w")); assert not read_account({"account_snapshot": jp}, now=now)["available"]
        json.dump({"history_file": "../../etc/passwd", "margin_balance": 1, "time_ms": now}, open(jp, "w"))
        assert read_account({"account_snapshot": jp}, now=now)["total"]["pnl"] == 0              # history path confined to the folder
    # 2.1.1: 단타F 1.2 "auto" column -> auto trades grouped as assistant·auto (journal and state paths)
    with tempfile.TemporaryDirectory() as tmp:
        jp = os.path.join(tmp, "journal.csv")
        with open(jp, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f); w.writerow(["pid", "source", "time_kst", "coin", "decision", "trade_status", "pnl_usdt", "auto"])
            w.writerow(["A1", "assistant", "2026-10-28T03:02+09:00", "RUNE", "buy", "closed", "0.5", "auto"])
            w.writerow(["A2", "assistant", "2026-10-28T03:02+09:00", "TAO", "skipped", "", "", "skipped"])
            w.writerow(["A3", "assistant", "2026-10-28T09:02+09:00", "SUI", "buy", "closed", "-0.4", ""])
        pr = scalpf_from_journal(jp)
        assert [x["auto"] for x in pr] == ["auto", "skipped", ""]
        sm = scalp_summary(pr, 20.0)
        assert sm["assistant·auto"]["n"] == 2 and sm["assistant·auto"]["buy"] == 1 and sm["assistant"]["n"] == 1
        assert sm["assistant·auto"]["real_pnl"] == 0.5 and sm["assistant"]["real_pnl"] == -0.4
    old = {"order": ["A"], "proposals": {"A": {"src": "assistant", "coin": "X", "decision": "buy"}}}   # 1.1.x state: no auto key
    assert scalp_from_state(old)[0]["auto"] == "" and list(scalp_summary(scalp_from_state(old), 20.0)) == ["assistant"]
    # 2.2.3: hypothetical $ uses each proposal's own size (trade cost/usdt -> proposal usdt -> current per_trade), not today's per_trade
    st3 = {"order": ["P1", "P2", "P3", "P4"], "proposals": {
        "P1": {"src": "assistant", "coin": "A", "decision": "pass", "usdt": 20.0, "hypo": {"result": "tp", "pnl_pct": 10.0, "exit_ms": 1000}},
        "P2": {"src": "assistant", "coin": "B", "decision": "buy", "usdt": 20.0, "trade": {"status": "closed", "usdt": 20.0, "cost": 19.9, "pnl_usdt": 1.0, "exit_ms": 2000},
               "hypo": {"result": "stop", "pnl_pct": -5.0, "exit_ms": 2000}},
        "P3": {"src": "assistant", "coin": "C", "decision": "pass", "usdt": 180.0, "hypo": {"result": "tp", "pnl_pct": 1.0, "exit_ms": 3000}},
        "P4": {"src": "assistant", "coin": "D", "decision": "pass", "hypo": {"result": "timeout", "pnl_pct": 2.0, "exit_ms": 4000}}}}
    pr3 = scalp_from_state(st3)
    assert [prop_size(p, 180.0) for p in pr3] == [20.0, 19.9, 180.0, 180.0]
    assert scalp_summary(pr3, 180.0)["assistant"]["hypo_usdt"] == round(2.0 - 0.995 + 1.8 + 3.6, 2)   # old code: 8% x 180 = 14.4
    # 2.2.0: income ledger -> exchange-side P&L per bot (swing coins / scalp trade windows / other), per-trade gross & funding
    class _Mk:
        errors = []
        def price_map(self, syms, futures=False): return {s: 2.0 for s in syms}
        def funding_map(self, syms): return {s: 0.0001 for s in syms}
        def __getattr__(self, name): return lambda *a, **k: []
    with tempfile.TemporaryDirectory() as tmp:
        s7d, scd = os.path.join(tmp, "s7bot_futures"), os.path.join(tmp, "scalpbot_futures")
        os.makedirs(s7d); os.makedirs(scd)
        open(os.path.join(s7d, "s7bot_futures.py"), "w").close(); open(os.path.join(scd, "scalpbot_futures.py"), "w").close()
        json.dump({"coins": ["ETH", "SOL", "XRP"], "dry_run": False, "api_key": "DROPME_k"}, open(os.path.join(s7d, "config.json"), "w"))
        json.dump({"dry_run": False}, open(os.path.join(scd, "config.json"), "w"))
        now = int(time.time() * 1000); H = 3_600_000
        json.dump({"coins": ["ETH", "SOL", "XRP"], "sleeves": {"ETH": {"cash": 0, "qty": 0}}, "history": [
            {"t": "2026-10-20T09:15", "coin": "ETH", "side": "BUY", "qty": 0.025, "price": 3000.0, "quote": 75.0, "fee": 0.015, "lev": 1},
            {"t": "2026-10-25T09:15", "coin": "ETH", "side": "SELL", "qty": 0.025, "price": 3300.0, "quote": 82.5, "fee": 0.04, "funding": -0.02, "pnl_usdt": 7.425},
            {"t": datetime.fromtimestamp((now - 30 * H) / 1000, KST).isoformat(), "coin": "SOL", "side": "BUY", "qty": 0.5, "price": 100.0,   # 1.1 fill-delay bug row
             "quote": 50.0, "fee": 0.025, "lev": 1, "entry_ms": now - 30 * H - 20_000},
            {"t": datetime.fromtimestamp((now - 20 * H) / 1000, KST).isoformat(), "coin": "SOL", "side": "SELL", "qty": 0.0, "price": 0.0, "quote": 0.0,
             "fee": 0.0, "funding": 0.0, "pnl_usdt": -50.025}]},
            open(os.path.join(s7d, "state.json"), "w"))
        json.dump({"order": ["P1", "P2", "P3", "P4"], "proposals": {
            "P4": {"src": "assistant", "coin": "LAB", "symbol": "LABUSDT", "decision": "buy", "created_ms": now - 30 * H,   # 1.3.0 bug row
                   "trade": {"status": "closed", "mode": "live", "placed_ms": now - 30 * H, "filled_ms": now - 30 * H, "exit_ms": now - 6 * H,
                             "exit_px": 0.0, "sold_qty": 0.0, "pnl_usdt": -19.97, "pnl_pct": -100.06, "fees_usdt": 0.004, "funding_usdt": -0.01,
                             "usdt": 20, "fill_px": 0.0462, "exit_reason": "timeout"}},
            "P1": {"src": "assistant", "coin": "SUI", "symbol": "SUIUSDT", "decision": "buy", "created_ms": now - 10 * H,
                   "trade": {"status": "closed", "mode": "live", "placed_ms": now - 10 * H, "filled_ms": now - 10 * H + 60_000, "exit_ms": now - 2 * H,
                             "pnl_usdt": 0.946, "fees_usdt": 0.064, "funding_usdt": 0.01, "usdt": 20, "fill_px": 1.0}},
            "P2": {"src": "assistant", "coin": "TAO", "symbol": "TAOUSDT", "decision": "buy", "created_ms": now - 5 * H,
                   "trade": {"status": "protected", "mode": "live", "placed_ms": now - 5 * H, "filled_ms": now - 5 * H, "fill_px": 1.5,
                             "net_qty": 10, "usdt": 15}},
            "P3": {"src": "screener", "coin": "JUP", "symbol": "JUPUSDT", "decision": "buy", "created_ms": now - 4 * H,
                   "trade": {"status": "closed", "mode": "dry", "placed_ms": now - 4 * H, "exit_ms": now - 3 * H, "pnl_usdt": 0.1, "fees_usdt": 0.01, "funding_usdt": 0}}}},
            open(os.path.join(scd, "state.json"), "w"))
        def wl(d, rows, i0=0):
            with open(os.path.join(d, "income_ledger.csv"), "w", newline="", encoding="utf-8") as f:
                w = csv.writer(f); w.writerow(["time_ms", "time_kst", "symbol", "income_type", "income", "asset", "income_usdt", "tran_id", "trade_id", "info", "key"])
                for i, (t, sym, typ, v) in enumerate(rows, i0):
                    w.writerow([t, "", sym, typ, v, "USDT", v, i, "", "", f"{typ}:{i}:{sym}:{t}:{v}"])
        L = [(now - 10 * H + 60_000, "SUIUSDT", "COMMISSION", -0.004), (now - 9 * H, "SUIUSDT", "FUNDING_FEE", 0.01),
             (now - 2 * H, "SUIUSDT", "REALIZED_PNL", 1.0), (now - 2 * H, "SUIUSDT", "COMMISSION", -0.06),
             (now - 4 * H, "TAOUSDT", "FUNDING_FEE", -0.003), (now - 3 * H, "JUPUSDT", "REALIZED_PNL", 5.0),   # JUP dry -> other
             (now - 26 * H, "ETHUSDT", "FUNDING_FEE", -0.02), (now - 50 * DAY_MS, "ETHUSDT", "REALIZED_PNL", 7.5),
             (now - H, "", "TRANSFER", 100.0), (now - 6 * H, "LABUSDT", "REALIZED_PNL", 0.455), (now - 6 * H, "LABUSDT", "COMMISSION", -0.015)]
        LS = [(now - 30 * H - 10_000, "SOLUSDT", "COMMISSION", -0.025), (now - 20 * H + 5_000, "SOLUSDT", "REALIZED_PNL", 2.0),
              (now - 20 * H + 5_000, "SOLUSDT", "COMMISSION", -0.026)]
        wl(scd, L); wl(s7d, [L[6], L[7]] + LS, 6)                      # swing ledger repeats rows -> deduplicated by key
        conf = dict(DEFAULT_CONF, bots={"s7f": s7d, "scalpf": scd}, account_snapshot=os.path.join(scd, "account_snapshot.json"))
        d = collect(conf, _Mk())
        inc = d["income"]; T = inc["periods"]["total"]
        assert inc["available"] and T["scalpf"]["n"] == 7 and abs(T["scalpf"]["net"] - (0.946 - 0.003 + 0.44)) < 1e-9
        assert abs(T["scalpf"]["commission"] + 0.079) < 1e-9 and T["s7f"]["n"] == 5 and abs(T["s7f"]["net"] - 7.48 - 1.949) < 1e-9
        assert T["other"]["net"] == 5.0 and abs(T["all"]["net"] - (1.383 + 7.48 + 1.949 + 5.0)) < 1e-9 and not inc["overlap"]
        # (2.2.1) journal vs exchange: LAB booked at exit 0 / -100% but income says +0.44 -> flagged; SUI matches -> not flagged
        mm = inc["mismatch"]
        mms = [x for x in mm if x["bot"] == "s7f"]; mm = [x for x in mm if x["bot"] == "scalpf"]
        assert len(mms) == 1 and mms[0]["coin"] == "SOL" and mms[0]["why"] == "종료가 0" and abs(mms[0]["exchange"] - 1.949) < 1e-9, mms
        assert swing_flag({"price": 101.0, "qty": 0.5}, -1.0, 50.0, {"realized": 2.0, "net": 1.949})["why"] == "거래소와 차이"
        assert swing_flag({"price": 104.0, "qty": 0.5}, 1.95, 50.0, {"realized": 2.0, "net": 1.949}) is None
        assert len(mm) == 1 and mm[0]["coin"] == "LAB" and mm[0]["bot"] == "scalpf" and mm[0]["why"] == "종료가 0" and abs(mm[0]["exchange"] - 0.44) < 1e-9, mm
        assert abs(mm[0]["diff"] - (-19.97 - 0.44)) < 1e-9
        assert journal_flag({"status": "closed", "mode": "live", "pnl_usdt": -1.0, "exit_px": 1.0, "usdt": 20, "x": {"realized": 1, "net": 0.8}})["why"] == "거래소와 차이"
        assert journal_flag({"status": "closed", "mode": "live", "pnl_usdt": 0.75, "exit_px": 1.0, "usdt": 20, "x": {"realized": 1, "net": 0.8}}) is None
        assert journal_flag({"status": "closed", "mode": "dry", "pnl_usdt": -20, "exit_px": 0.0}) is None
        assert abs(inc["periods"]["d30"]["s7f"]["net"] - (-0.02 + 1.949)) < 1e-9 and "account" not in T
        sc = [b for b in d["bots"] if b["kind"] == "scalpf"][0]; s7 = [b for b in d["bots"] if b["kind"] == "s7f"][0]
        p1 = [p for p in sc["proposals"] if p["pid"] == "P1"][0]["trade"]
        p4 = [p for p in sc["proposals"] if p["pid"] == "P4"][0]["trade"]
        assert p4["x_flag"]["why"] == "종료가 0" and "x_flag" not in p1 and "_coin" not in p4
        assert p1["gross_usdt"] == 1.0 and abs(p1["x"]["net"] - 0.946) < 1e-9 and sc["positions"][0]["funding_paid"] == -0.003
        tr = next(t for t in s7["trades"] if t["coin"] == "ETH" and t["side"] == "SELL")
        trs = s7["trades"][0]
        assert trs["coin"] == "SOL" and trs["x_flag"]["why"] == "종료가 0" and "x_flag" not in tr and "_strades" not in s7
        assert not any("_win" in t for t in s7["trades"])
        assert tr["fees_trade"] == 0.055 and tr["gross_usdt"] == 7.5 and tr["pnl_usdt"] == 7.42
        blob = json.dumps(d)
        assert '"_trades"' not in blob and '"_coins"' not in blob and "DROPME" not in blob
        assert '"_pnlrows"' not in blob and '"_ms"' not in blob and {"weekly", "periods", "econ", "calendar"} <= set(d) and "error" not in d["weekly"] and "error" not in d["periods"], (d.get("weekly"), d.get("periods"))
        # no ledger yet -> available False, page still renders data
        os.remove(os.path.join(scd, "income_ledger.csv")); os.remove(os.path.join(s7d, "income_ledger.csv"))
        d2 = collect(conf, _Mk())
        assert d2["income"]["available"] is False
        assert d2["calendar"]["source"] == "journal"  # ledger 없으면 단타 일지 실제 체결로 달력
    _selftest_econ_live()
    _selftest_capital()
    _selftest_controls()
    _selftest_order_mgmt()
    _selftest_pnl()
    _selftest_calendar()
    _selftest_real_pwa()
    print("selftest OK (3.1.0 자산 배분 토스 잔고 자동·선물 이체는 월 손익에서 제외(제안은 진짜 누적 손익 이하), 2.9.0 실전 체결 카드(real_trades.csv·승률·순손익·수수료·일별·봇 기록 차이)·/api/real_trades(.csv) 로그인 필요·비밀 열 제거, 홈 화면 앱(manifest·아이콘·서비스 워커 캐시 없음·CSP manifest/worker), 2.8.0 경제 흐름 실시간 지표 자동 갱신(백그라운드·실패 시 화면 유지·Yahoo→Binance/환율 보충)·주간 글 오래됨 표시, 자금·출금 기록(시작 자본·출금·입금 영속 저장·진짜 누적 손익·월별 손익 이월 손실·50% 제안·2배 목표 20%·단타 필요 증거금 안전 한도·출금 보정 곡선·달력/기간별 손익 불변), 2.7.0 단타 총 한도 자동(1회×동시, 하루 한도 건수 유지, 직접 값 우선·상한 검사)·저장 시 보유금 확인(balance-json, 부족 422·조회 실패 503·줄이면 확인 없음)·보유금 표시, 2.6.0 단타 월간 달력(거래소 실현 손익 우선·일지 승률·KST 0시, 호버/탭 툴팁), 2.5.0 주문 관리(/api/order: 미리보기 읽기 전용·수정/취소 봇 CLI·pid/동작/가격 검사·감사 로그·캐시 무효화, 수정된 익절/손절 표시, 불일치 배지는 불일치·최근 확인일 때만), 2.4.0 이번 주 요약·경제 흐름 파일·기간별 손익(주간/월별/연간, 실제·가상 분리), 2.3.0 설정 저장(화이트리스트·비밀값 보존·원자적 쓰기·범위/한도 불일치 거부·단타 배율 거부)·종료(봇 CLI argv·셸 없음·시간 초과 시 중지 안 함·비밀값 가림)·CSRF/로그인/Host/Origin 검사·actions.log·캐시 무효화, 비밀번호 해시, 비밀값 제거·가림, 로그 파싱, 진입가·실현손익, 합계 곡선, 선물 모드·장부·펀딩, 계좌 자산 카드·오늘/7일/30일 손익·이체 제외, 단타F 자동주문 구분, 거래소 기준 손익(income 기록·봇별 귀속·중복 제거·거래별 수수료 전 손익), 2.2.1 일지↔거래소 불일치 표시, 2.2.2 스윙 포함, 2.2.3 가상 손익 제안별 금액)")

def _selftest_econ_live():
    """(2.8.0) live 지표: Yahoo JSON parsing, fallbacks, non-blocking cached feed, stale weekly text."""
    y = {"chart": {"result": [{"meta": {"regularMarketPrice": 5452.98, "regularMarketChangePercent": 1.95, "regularMarketTime": 1796270000},
                               "indicators": {"quote": [{"close": [5300.0, 5349.0, 5452.98]}]}}]}}
    p, prev, mt = parse_yahoo_chart(y)
    assert p == 5452.98 and abs((p / prev - 1) * 100 - 1.95) < 1e-6 and mt == 1796270000000
    y2 = {"chart": {"result": [{"meta": {"regularMarketPrice": 100.0}, "indicators": {"quote": [{"close": [98.0, None, 100.0]}]}}]}}
    p, prev, mt = parse_yahoo_chart(y2); assert p == 100.0 and prev == 98.0 and mt is None
    for bad in (None, {}, {"chart": {"result": None}}, {"chart": {"result": [{"meta": {}}]}}, {"chart": {"result": [{"meta": {"regularMarketPrice": "x"}}]}}):
        assert parse_yahoo_chart(bad) is None
    def http(url, timeout=6):
        if "finance.yahoo.com" in url and ("GC%3DF" in url or "KRW%3DX" in url):
            raise OSError("blocked")                                  # 금·환율은 Yahoo 실패 -> 보충 경로
        if "finance.yahoo.com" in url:
            return {"chart": {"result": [{"meta": {"regularMarketPrice": 1.0 + len(url) % 7, "regularMarketChangePercent": -0.5}, "indicators": {"quote": [{"close": [1.0]}]}}]}}
        if "PAXGUSDT" in url:
            return {"lastPrice": "3660.21", "priceChangePercent": "1.950"}
        if "open.er-api.com" in url:
            return {"rates": {"KRW": 1319.5}}
        if "BTCUSDT" in url:
            return {"lastPrice": "59324.69", "priceChangePercent": "-1.086"}
        raise OSError("?")
    items = fetch_econ_live(http)
    by = {x["k"]: x for x in items}
    assert len(items) == 11 and by["gold"]["src"] == "binance" and by["gold"]["price"] == 3660.21 and by["usdkrw"]["price"] == 1319.5 and by["usdkrw"]["pct"] is None
    assert by["kospi"]["src"] == "yahoo" and by["kospi"]["pct"] == -0.5 and by["btc"]["pct"] == -1.09 and by["us10y"]["kind"] == "yield"
    assert fetch_econ_live(lambda u, timeout=6: (_ for _ in ()).throw(OSError("down"))) == []         # all down -> empty, no raise
    # feed: get() never blocks, caches, survives a failing/raising fetcher
    gate = threading.Event(); calls = []
    def slow():
        calls.append(1); gate.wait(5); return [{"k": "kospi", "name": "코스피", "kind": "idx", "price": 5400.0, "pct": 1.0, "t": None, "src": "yahoo"}]
    feed = EconFeed(fetch=slow, ttl=600)
    g = globals(); old = rt.ECON_NET_ENABLED; rt.ECON_NET_ENABLED = True
    try:
        t0 = time.time(); r = feed.get(True)
        assert time.time() - t0 < 1 and r["available"] is False and "불러오는" in r["note"]
        gate.set()
        for _ in range(100):
            if feed.items:
                break
            time.sleep(0.05)
        r = feed.get(True); assert r["available"] and r["items"][0]["price"] == 5400.0 and r["age_min"] < 1 and not r["stale"]
        n = len(calls); feed.get(True); feed.get(True); time.sleep(0.05); assert len(calls) == n                 # cached within ttl
        assert feed.get(False) == {"available": False, "disabled": True}
        bad = EconFeed(fetch=lambda: 1 / 0); bad.refresh(wait=True); r = bad.get(True)
        assert r["available"] is False and "ZeroDivisionError" in r["note"]
        old_items = EconFeed(fetch=lambda: []); old_items.items = [{"k": "x", "name": "x", "kind": "idx", "price": 1.0, "pct": None, "t": None, "src": "yahoo"}]; old_items.at = time.time() - 3 * 3600
        r = old_items.get(True); assert r["available"] and r["stale"]                                           # old values flagged, still shown
    finally:
        rt.ECON_NET_ENABLED = old
    assert ECON_FEED.get(True) == {"available": False, "disabled": True}                                       # selftest: net off
    # weekly text: age shown
    with tempfile.TemporaryDirectory() as tmp:
        p = os.path.join(tmp, "e.json"); open(p, "w").write(json.dumps({"period": "p", "updated": "2026-11-15", "lines": ["a"]}))
        e = read_econ({"weekly_econ": p}, datetime(2026, 12, 3, 12, tzinfo=KST))
        assert e["stale"] and e["age_days"] == 18, e
        e = read_econ({"weekly_econ": p}, datetime(2026, 11, 17, 12, tzinfo=KST)); assert not e["stale"] and e["age_days"] == 2

def _selftest_real_pwa():
    """(2.9.0) 실전 체결 카드 (real_trades.csv 읽기·승률·순손익·수수료·일별), /api/real_trades(.csv) 게이트, PWA 파일(로그인 없이·캐시 없음)."""
    import http.client
    now = int(datetime(2026, 12, 3, 20, 0, tzinfo=KST).timestamp() * 1000)
    def ms(d, h): return int(datetime(2026, 12, d, h, tzinfo=KST).timestamp() * 1000)
    assert real_fills_view(None)["available"] is False
    with tempfile.TemporaryDirectory() as tmp:
        scd = os.path.join(tmp, "scalpbot_futures"); os.makedirs(scd)
        open(os.path.join(scd, "scalpbot_futures.py"), "w").write("VERSION = 'x'\n")
        cols = ["pid", "coin", "status", "entry_kst", "entry_ms", "planned_entry", "entry_px", "entry_slip_pct", "exit_ms", "exit_reason",
                "gross_usdt", "fees_usdt", "funding_usdt", "net_usdt", "net_pct", "bot_net_usdt", "diff_usdt", "data_src", "feed_secret"]
        rows = [["A1", "AAA", "closed", "2026-12-02T10:00+09:00", ms(2, 10), 1.0, 1.001, 0.1, ms(2, 12), "tp", 5.0, 0.15, -0.01, 4.84, 1.94, 4.84, 0, "fills", "LEAK"],
                ["A2", "BBB", "closed", "2026-12-03T09:10+09:00", ms(3, 9), 2.0, 2.0, 0.0, ms(3, 11), "sl", -8.0, 0.2, 0.0, -8.2, -3.28, -8.0, -0.2, "fills", "LEAK"],
                ["A3", "CCC", "closed", "2026-12-03T10:10+09:00", ms(3, 10), 3.0, 3.0, 0.0, ms(3, 13), "tp", 6.0, 0.15, 0.0, 5.85, 2.34, 5.85, 0, "bot", ""],
                ["A4", "DDD", "unfilled", "", "", 1.0, "", "", "", "", "", "", "", "", "", "", "", "bot", ""],
                ["A5", "EEE", "open", "2026-12-03T16:05+09:00", ms(3, 16), 1.0, 1.0, "", "", "", "", "", "", "", "", "", "", "bot", ""],
                ["bad", "ZZZ", "closed", "", "", "", "", "", "x", "", "", "", "", "oops", "", "", "", "", ""]]
        with open(os.path.join(scd, "real_trades.csv"), "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f); w.writerow(cols); w.writerows(rows)
        v, rr, p = read_real_fills(scd)
        assert v["available"] and v["file"] == "real_trades.csv" and len(rr) == 6 and "feed_secret" not in rr[0]
        t = v["total"]
        assert t["n"] == 3 and t["wins"] == 2 and t["winrate"] == 66.7 and t["net"] == round(4.84 - 8.2 + 5.85, 2) and t["fees"] == 0.5, t
        assert v["open"] == 1 and v["unfilled"] == 1 and v["from_bot"] == 1 and v["diff_n"] == 1 and v["diff_sum"] == -0.2
        assert v["reasons"] == {"tp": 2, "sl": 1}
        pdays = real_fills_view(rr, now=now)["per_day"]
        assert [d["day"] for d in pdays] == ["2026-12-03", "2026-12-02"] and pdays[0]["n"] == 2 and pdays[0]["net"] == round(-8.2 + 5.85, 2)
        assert "LEAK" not in json.dumps(v)
        class _Mk:
            errors = []
            def price_map(self, syms, futures=False): return {s_: 2.0 for s_ in syms}
            def funding_map(self, syms): return {s_: 0.0001 for s_ in syms}
            def __getattr__(self, name): return lambda *a, **k: []
        conf = dict(DEFAULT_CONF, capital_ledger=os.path.join(tmp, "l.json"), account_snapshot=os.path.join(tmp, "none.json"),
                    bots={"s7f": os.path.join(tmp, "x1"), "scalpf": scd})
        app = make_app(conf, _Mk()); srv = Server(("127.0.0.1", 0), Handler); srv.app = app
        threading.Thread(target=srv.serve_forever, daemon=True).start(); port = srv.server_address[1]
        def req(method, path_, headers=None):
            h = {"Host": f"127.0.0.1:{port}"}; h.update(headers or {})
            c_ = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
            c_.request(method, path_, None, h); r_ = c_.getresponse(); b_ = r_.read(); hd = dict(r_.getheaders()); c_.close(); return r_.status, b_, hd
        try:
            st_, b_, hd = req("GET", "/api/real_trades"); d_ = json.loads(b_)
            assert st_ == 200 and d_["ok"] and d_["view"]["total"]["n"] == 3 and len(d_["rows"]) == 6 and b"LEAK" not in b_
            st_, b_, hd = req("GET", "/api/real_trades.csv")
            assert st_ == 200 and hd["Content-Type"].startswith("text/csv") and "attachment" in hd["Content-Disposition"] and b"LEAK" not in b_
            assert b_.decode("utf-8-sig").splitlines()[0].startswith("pid,coin,status") and len(b_.decode("utf-8-sig").splitlines()) == 7
            dd = json.loads(req("GET", "/api/data")[1]); sc = next(b for b in dd["bots"] if b["kind"] == "scalpf")
            assert sc["real_fills"]["total"]["n"] == 3
            # PWA: manifest / icons / service worker are public static files, no live data, CSP allows them
            st_, b_, hd = req("GET", "/manifest.webmanifest"); m_ = json.loads(b_)
            assert st_ == 200 and hd["Content-Type"].startswith("application/manifest+json") and m_["name"] == "봇보드" and m_["display"] == "standalone"
            assert {i["sizes"] for i in m_["icons"]} >= {"192x192", "512x512"} and m_["start_url"] == "/" and m_["theme_color"]
            for ic in m_["icons"]:
                st_, b_, hd = req("GET", ic["src"]); assert st_ == 200 and hd["Content-Type"] == "image/png" and b_[:8] == b"\x89PNG\r\n\x1a\n"
            st_, b_, hd = req("GET", "/sw.js")
            assert st_ == 200 and hd["Content-Type"].startswith("application/javascript") and b"caches.open" not in b_ and b"navigate" in b_
            assert "manifest-src 'self'" in hd["Content-Security-Policy"] and "worker-src 'self'" in hd["Content-Security-Policy"]
            ih = req("GET", "/")[1].decode(); assert 'rel="manifest"' in ih and 'name="theme-color"' in ih
            assert b"serviceWorker" in req("GET", "/app.js")[1]
            # without a session (password set): data endpoints need login, PWA files do not
            app["auth"].required = True
            assert req("GET", "/api/real_trades")[0] == 401 and req("GET", "/api/real_trades.csv")[0] in (303, 401)
            assert req("GET", "/manifest.webmanifest")[0] == 200 and req("GET", "/sw.js")[0] == 200 and req("GET", "/icon-192.png")[0] == 200
        finally:
            srv.shutdown(); srv.server_close()
        os.remove(os.path.join(scd, "real_trades.csv"))
        app = make_app(conf, _Mk()); srv = Server(("127.0.0.1", 0), Handler); srv.app = app
        threading.Thread(target=srv.serve_forever, daemon=True).start(); port = srv.server_address[1]
        try:
            assert req("GET", "/api/real_trades.csv")[0] == 404 and json.loads(req("GET", "/api/real_trades")[1])["view"]["available"] is False
        finally:
            srv.shutdown(); srv.server_close()

def _selftest_capital():
    """(2.8.0) 자금·출금: validation, persistence, true cumulative PnL, monthly guide (loss carry, 50%), 2x target 20%, safety cap, charts/calendar untouched."""
    import http.client
    g = globals(); saved_here = rt.HERE
    now = datetime(2026, 12, 3, 13, 0, tzinfo=KST)
    def ms(y, m, d, h=0): return int(datetime(y, m, d, h, tzinfo=KST).timestamp() * 1000)
    # ---- entry validation
    for bad in ({"amount": 0}, {"amount": -5}, {"amount": "x"}, {"amount": 2e6}, {"amount": True}, {"amount": 10, "date": "2026-12-04"}, {"amount": 10, "date": "12/03"},
                {"amount": 10, "date": "2019-01-01"}, {"amount": 10, "kind": "gift"}, {"amount": float("nan")}):
        try:
            parse_entry(bad, now); raise AssertionError(bad)
        except ActionError:
            pass
    e = parse_entry({"amount": "100.126", "date": "2026-12-01", "memo": "11월분\n반\t[x]", "kind": "monthly"}, now)
    assert e["amount"] == 100.13 and e["time_ms"] == ms(2026, 12, 1, 12) and "\n" not in e["memo"] and e["kind"] == "monthly"
    assert parse_entry({"amount": 5}, now)["time_ms"] == int(now.timestamp() * 1000) and parse_entry({"amount": 5}, now, ("other",))["kind"] == "other"
    # ---- ledger persistence / safety
    with tempfile.TemporaryDirectory() as tmp:
        rt.HERE = tmp
        try:
            path = os.path.join(tmp, "capital_ledger.json"); conf = {"capital_ledger": path}
            led, err = read_ledger(path); assert err is None and led["withdrawals"] == [] and start_capital({}, led) == 2338.0 and start_capital({"start_capital": 3000}, led) == 3000
            r = do_capital(conf, {"action": "add_withdrawal", "date": "2026-11-20", "amount": 100, "memo": "11월분", "kind": "monthly"}, now); assert r["ok"] and "출금 기록" in r["message"]
            do_capital(conf, {"action": "add_deposit", "date": "2026-11-25", "amount": 50}, now)
            assert (os.stat(path).st_mode & 0o777) == 0o600
            led, err = read_ledger(path)
            assert err is None and [x["amount"] for x in led["withdrawals"]] == [100.0] and [x["amount"] for x in led["deposits"]] == [50.0]
            do_capital(conf, {"action": "set_start", "start_capital": 2500}, now); assert start_capital({}, read_ledger(path)[0]) == 2500
            do_capital(conf, {"action": "set_start", "start_capital": 2338}, now)
            wid = led["withdrawals"][0]["id"]
            for bad in ({"action": "delete", "kind": "withdrawal", "id": "nope"}, {"action": "delete", "kind": "x", "id": wid}, {"action": "set_start", "start_capital": 0},
                        {"action": "boom"}, {"action": "add_deposit", "amount": 5, "kind": "monthly"}):
                try:
                    do_capital(conf, bad, now); raise AssertionError(bad)
                except ActionError:
                    pass
            do_capital(conf, {"action": "delete", "kind": "withdrawal", "id": wid}, now); assert read_ledger(path)[0]["withdrawals"] == []
            open(path, "w").write("{broken")                                       # corrupt: refuse to write, never overwrite
            led, err = read_ledger(path); assert err and "못 읽었어요" in err
            try:
                do_capital(conf, {"action": "add_withdrawal", "amount": 5}, now); raise AssertionError("overwrote")
            except ActionError as e_:
                assert e_.code == 500
            assert open(path).read() == "{broken"
            os.remove(path)
            # ---- history: Oct (starts 10/20) -38, Nov +200 (after a $100 withdrawal), Dec in progress
            rows = [(ms(2026, 10, 20), 2338.0, 0, 0, 0.0), (ms(2026, 10, 31, 23), 2300.0, 0, 0, 0.0), (ms(2026, 11, 1, 1), 2300.0, 0, 0, 0.0),
                    (ms(2026, 11, 20, 11), 2480.0, 0, 0, 0.0), (ms(2026, 11, 20, 14), 2380.0, 0, 0, 0.0), (ms(2026, 11, 30, 23), 2400.0, 0, 0, 0.0),
                    (ms(2026, 12, 1, 1), 2400.0, 0, 0, 0.0), (ms(2026, 12, 3, 12, ), 2460.0, 0, 0, 0.0)]
            marks = month_marks_from_history(rows, int(now.timestamp() * 1000))
            assert sorted(marks) == ["2026-10", "2026-11", "2026-12"] and marks["2026-10"]["partial"] and marks["2026-10"]["done"] and not marks["2026-12"]["done"]
            assert marks["2026-11"]["base"] == 2300.0 and marks["2026-11"]["end"] == 2400.0 and marks["2026-12"]["end"] == 2460.0
            do_capital(conf, {"action": "add_withdrawal", "date": "2026-11-20", "amount": 100, "memo": "11월분", "kind": "monthly"}, now)
            led, _ = read_ledger(path)
            gm = monthly_guide(led, marks)
            o, n, d = gm
            assert o["pnl"] == -38.0 and o["carry_out"] == 38.0 and o["eligible"] == 0 and o["suggest"] == 0                                   # loss month: nothing, carried
            assert n["pnl"] == 200.0 and n["withdrawn"] == 100.0 and n["carry_in"] == 38.0 and n["eligible"] == 162.0 and n["suggest"] == 81.0 and n["carry_out"] == 0
            assert d["pnl"] == 60.0 and not d["done"] and d["suggest"] == 30.0
            acct = {"available": True, "equity": 2460.0, "available_balance": 700.0, "time": "2026-12-03 12:55"}
            ctl = {"values": {"per_trade_usdt": 250.0, "max_open_trades": 6}, "scalp_open": {"n": 3, "usdt": 750.0}}
            sw = safe_withdrawable(acct, ctl)
            assert sw == {"required": 1515.0, "usable": 1450.0, "available": 700.0, "per_trade": 250.0, "max_open": 6, "safe": 0.0}, sw      # 보유금이 이미 필요 증거금 아래: 0
            v = capital_view(conf, led, acct, ctl, rows, now)
            assert v["start"] == 2338.0 and v["invested"] == 2338.0 and v["withdrawn_total"] == 100.0 and v["balance"] == 2460.0 and v["total"] == 2560.0
            assert v["pnl"] == 222.0 and v["target"] == 4676.0 and abs(v["pnl_pct"] - 9.5) < 0.01                                                 # 2460 + 100 - 2338
            vd = capital_view(conf, dict(led, deposits=[dict(led["withdrawals"][0], amount=50.0, kind="other")]), acct, ctl, rows, now)           # + a $50 deposit
            assert vd["invested"] == 2388.0 and vd["pnl"] == 172.0 and vd["target"] == 4776.0
            sg = v["suggest"]; assert sg["monthly_owed"] == 81.0 and sg["monthly_taken"] == 100.0 and sg["monthly_left"] == 0 and sg["amount"] == 0 and not sg["target_reached"]
            acct2 = dict(acct, available_balance=1900.0)                                                                                          # 여유 있으면
            ctl2 = {"values": {"per_trade_usdt": 250.0, "max_open_trades": 6}, "scalp_open": {"n": 0, "usdt": 0.0}}
            sw2 = safe_withdrawable(acct2, ctl2); assert sw2["safe"] == round(1900 - 1515.0, 2) == 385.0
            led2 = dict(led, withdrawals=[])                                                                                                       # 출금 기록 없는 경우
            v2 = capital_view(conf, led2, acct2, ctl2, rows, now); assert v2["suggest"]["amount"] == 31.0 and not v2["suggest"]["capped"]            # (출금 기록을 빼면 11월 손익이 100 → 제안 31)
            v2 = capital_view(conf, led2, dict(acct2, available_balance=1530.0), ctl2, rows, now)                                                 # 안전 한도 15 로 깎임
            assert v2["safe"]["safe"] == 15.0 and v2["suggest"]["amount"] == 15.0 and v2["suggest"]["capped"] and v2["suggest"]["wanted"] == 31.0
            # target: balance + withdrawn >= 2 x (start + deposits) -> 20% of balance (once); no balance -> no pnl
            richw = [dict(led["withdrawals"][0], amount=2300.0)]
            v3 = capital_view(conf, dict(led, withdrawals=richw), dict(acct2, equity=2500.0, available_balance=2000.0), ctl2, rows, now)
            assert v3["total"] == 4800.0 and v3["suggest"]["target_reached"] and v3["suggest"]["target_amount"] == 500.0 and v3["target"] == 4676.0
            v3b = capital_view(conf, dict(led, withdrawals=richw + [dict(richw[0], kind="target", id="t1")]), dict(acct2, equity=2500.0), ctl2, rows, now)
            assert v3b["suggest"]["target_done"] and v3b["suggest"]["target_amount"] == 0
            v4 = capital_view(conf, led, {"available": False}, None, rows, now); assert v4["pnl"] is None and v4["safe"] is None and v4["balance"] is None
            # without any deposit the target is exactly $4,676
            assert capital_view({}, {"start_capital": None, "withdrawals": [], "deposits": [], "months": {}}, acct, ctl, [], now)["target"] == 4676.0
            # ---- freeze finished months once (history keeps only ~60 days), then they survive without history
            assert freeze_done_months(path, led, marks) and sorted(read_ledger(path)[0]["months"]) == ["2026-10", "2026-11"]
            assert not freeze_done_months(path, read_ledger(path)[0], marks)
            led3, _ = read_ledger(path)
            gm3 = monthly_guide(led3, month_marks_from_history([rows[-1]], int(now.timestamp() * 1000)))
            assert [x["ym"] for x in gm3][:2] == ["2026-10", "2026-11"] and gm3[1]["suggest"] == 81.0
            # ---- read_capital(): files -> view + withdrawal-adjusted curve (withdrawal is not a trading loss)
            scd = os.path.join(tmp, "scalpbot_futures"); os.makedirs(scd)
            with open(os.path.join(scd, "account_history.csv"), "w") as f:
                f.write("time_ms,margin_balance,wallet_balance,unrealized_pnl,net_transfers\n")
                for r_ in rows:
                    f.write(f"{r_[0]},{r_[1]},{r_[1]},0,0\n")
            snap = {"time_ms": rows[-1][0], "margin_balance": 2460.0, "wallet_balance": 2460.0, "unrealized_pnl": 0.0, "available_balance": 1900.0, "transfers": {"net": 0.0}}
            json.dump(snap, open(os.path.join(scd, "account_snapshot.json"), "w"))
            conf2 = dict(DEFAULT_CONF, capital_ledger=os.path.join(tmp, "l2.json"), account_snapshot=os.path.join(scd, "account_snapshot.json"),
                         bots=dict(DEFAULT_CONF.get("bots") or {}, scalpf=scd, s7f=os.path.join(tmp, "no_s7")))   # 서버의 실제 income_ledger.csv 를 읽지 않게
            read_ledger(conf2["capital_ledger"]); do_capital(conf2, {"action": "add_withdrawal", "date": "2026-11-20", "amount": 100}, now)
            acc = read_account(conf2, rows[-1][0] + 60_000)
            sc_bot = {"kind": "scalpf", "controls": ctl2}
            cv = read_capital(conf2, acc, [sc_bot], now)
            assert cv["balance"] == 2460.0 and cv["withdrawn_total"] == 100.0 and cv["pnl"] == 222.0 and cv["error"] is None and cv["safe"]["safe"] == 385.0
            adj = dict((t, v) for t, v in acc["equity_curve_adj"]); assert adj[rows[3][0]] == 2480.0 and adj[rows[4][0]] == 2480.0                        # the $100 drop (2480 -> 2380) is flat on the adjusted line
            assert adj[rows[-1][0]] == 2560.0 and acc["equity_curve"][-1][1] == 2460.0                                                           # after: +100, raw line untouched
            assert sorted(read_ledger(conf2["capital_ledger"])[0]["months"]) == ["2026-10", "2026-11"]                                           # finished months saved
            # ---- calendar / period P&L are built from trades & exchange income only -> identical with and without withdrawals
            c0 = scalpf_calendar([], None, [{"ms": ms(2026, 12, 2, 10), "pnl_usd": 5.0, "kind": "real", "bot": "scalpf", "pct": 2.0, "win": True}])
            do_capital(conf2, {"action": "add_withdrawal", "date": "2026-12-02", "amount": 900}, now)
            c1 = scalpf_calendar([], None, [{"ms": ms(2026, 12, 2, 10), "pnl_usd": 5.0, "kind": "real", "bot": "scalpf", "pct": 2.0, "win": True}])
            assert c0 == c1 and "capital" not in json.dumps(c1)
            # ---- HTTP: /api/capital behind the same gates; persisted; shows up in /api/data
            class _Mk:
                errors = []
                def price_map(self, syms, futures=False): return {s_: 2.0 for s_ in syms}
                def funding_map(self, syms): return {s_: 0.0001 for s_ in syms}
                def __getattr__(self, name): return lambda *a, **k: []
            conf3 = dict(DEFAULT_CONF, capital_ledger=os.path.join(tmp, "l3.json"), account_snapshot=os.path.join(tmp, "none.json"),
                         bots={"s7f": os.path.join(tmp, "x1"), "scalpf": os.path.join(tmp, "x2")})
            app = make_app(conf3, _Mk()); srv = Server(("127.0.0.1", 0), Handler); srv.app = app
            threading.Thread(target=srv.serve_forever, daemon=True).start(); port = srv.server_address[1]
            def req(method, path_, body=None, headers=None):
                h = {"Host": f"127.0.0.1:{port}"}; h.update(headers or {})
                c_ = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
                data = body if isinstance(body, (bytes, type(None))) else json.dumps(body).encode()
                c_.request(method, path_, data, h); r_ = c_.getresponse(); b_ = r_.read().decode("utf-8", "replace"); c_.close(); return r_.status, b_
            try:
                st_, b_ = req("GET", "/api/data"); dd = json.loads(b_); tok = dd["csrf"]
                assert st_ == 200 and dd["capital"]["start"] == 2338.0 and dd["capital"]["withdrawn_total"] == 0 and dd["econ"]["markets"] == {"available": False, "disabled": True}
                J = {"Content-Type": "application/json"}; body = {"action": "add_withdrawal", "date": "2026-12-01", "amount": 120, "memo": "테스트", "kind": "monthly"}
                assert req("POST", "/api/capital", body, J)[0] == 403
                assert req("POST", "/api/capital", dict(body, csrf="0" * 64), J)[0] == 403
                assert req("POST", "/api/capital", dict(body, csrf=tok), dict(J, Origin="https://evil.example"))[0] == 403
                assert req("POST", "/api/capital", dict(body, csrf=tok), {"Content-Type": "text/plain"})[0] == 415
                st_, b_ = req("POST", "/api/capital", dict(body, csrf=tok), J); assert st_ == 200 and json.loads(b_)["ok"], b_
                assert req("POST", "/api/capital", dict(body, csrf=tok, amount=-1), J)[0] == 400
                dd = json.loads(req("GET", "/api/data")[1])                                                                                       # cache was dropped
                assert dd["capital"]["withdrawn_total"] == 120.0 and dd["capital"]["withdrawals"][0]["memo"] == "테스트"
                assert json.load(open(conf3["capital_ledger"]))["withdrawals"][0]["amount"] == 120.0
                log_ = open(os.path.join(tmp, "actions.log"), encoding="utf-8").read()
                assert "capital\t" in log_ and "add_withdrawal" in log_ and "\tOK\t" in log_
            finally:
                srv.shutdown(); srv.server_close()
        finally:
            rt.HERE = saved_here


def _selftest_calendar():
    """(2.6.0) KST midnight day boundary, income $ preferred, journal win rate, unfilled excluded, transfers ignored."""
    t1 = int(datetime(2026, 11, 24, 23, 30, tzinfo=KST).timestamp() * 1000)
    t2 = int(datetime(2026, 11, 25, 0, 30, tzinfo=KST).timestamp() * 1000)
    t3 = int(datetime(2026, 11, 25, 15, 0, tzinfo=KST).timestamp() * 1000)
    now = datetime(2026, 11, 25, 16, 0, tzinfo=KST)
    assert kst_day(t1) == "2026-11-24" and kst_day(t2) == "2026-11-25"
    real = [{"bot": "scalpf", "kind": "real", "ms": t1, "usd": -4.08, "pct": -4.08},
            {"bot": "scalpf", "kind": "real", "ms": t2, "usd": 4.22, "pct": 4.22},
            {"bot": "scalpf", "kind": "real", "ms": t3, "usd": -3.86, "pct": -3.86}]
    c = scalpf_calendar([], None, real, now=now)
    assert c["source"] == "journal" and "가상" in c["source_label"]
    assert c["day_boundary"] == "kst_midnight" and c["now"] == "2026-11-25"
    assert c["days"]["2026-11-24"]["pnl"] == -4.08 and c["days"]["2026-11-24"]["closed"] == 1 and c["days"]["2026-11-24"]["win"] == 0
    d25 = c["days"]["2026-11-25"]
    assert d25["closed"] == 2 and d25["win"] == 1 and d25["winrate"] == 50.0
    assert d25["pnl"] == round(4.22 - 3.86, 2)
    # hypo / missing ms must not count (미체결은 real_rows 에 안 들어옴)
    c0 = scalpf_calendar([], None, real + [{"kind": "hypo", "ms": t3, "usd": 9.99, "pct": 5.0},
                                           {"kind": "real", "ms": None, "usd": 1.0, "pct": 1.0}], now=now)
    assert c0["days"]["2026-11-25"]["closed"] == 2 and c0["days"]["2026-11-25"]["pnl"] == d25["pnl"]
    inc = [{"time_ms": t1, "symbol": "CARVUSDT", "income_type": "REALIZED_PNL", "income_usdt": -7.34, "key": "a"},
           {"time_ms": t1, "symbol": "CARVUSDT", "income_type": "COMMISSION", "income_usdt": -0.10, "key": "b"},
           {"time_ms": t2, "symbol": "BULLAUSDT", "income_type": "REALIZED_PNL", "income_usdt": 7.60, "key": "c"},
           {"time_ms": t3, "symbol": "PARTIUSDT", "income_type": "REALIZED_PNL", "income_usdt": -6.95, "key": "d"},
           {"time_ms": t3, "symbol": "ETHUSDT", "income_type": "REALIZED_PNL", "income_usdt": 99.0, "key": "e"},
           {"time_ms": t3, "symbol": "", "income_type": "TRANSFER", "income_usdt": 100.0, "key": "f"}]
    def owner(r):
        return "s7f" if r.get("symbol") == "ETHUSDT" else "account" if not r.get("symbol") else "scalpf"
    c2 = scalpf_calendar(inc, owner, real, now=now)
    assert c2["source"] == "income"
    assert c2["days"]["2026-11-24"]["pnl"] == -7.34  # realized only
    assert c2["days"]["2026-11-24"]["net"] == round(-7.34 - 0.10, 2)
    assert c2["days"]["2026-11-24"]["closed"] == 1 and c2["days"]["2026-11-24"]["winrate"] == 0.0
    assert c2["days"]["2026-11-25"]["pnl"] == round(7.60 - 6.95, 2)
    assert c2["days"]["2026-11-25"]["winrate"] == 50.0  # still from journal
    assert c2["d7"]["closed"] == 3 and abs(c2["d7"]["pnl"] - (-7.34 + 7.60 - 6.95)) < 1e-9
    # income on a day with no journal close: pnl shown, winrate None
    t4 = int(datetime(2026, 11, 23, 12, 0, tzinfo=KST).timestamp() * 1000)
    inc3 = inc + [{"time_ms": t4, "symbol": "XPLUSDT", "income_type": "REALIZED_PNL", "income_usdt": 1.90, "key": "g"}]
    c3 = scalpf_calendar(inc3, owner, real, now=now)
    assert c3["days"]["2026-11-23"]["pnl"] == 1.90 and c3["days"]["2026-11-23"]["closed"] == 0 and c3["days"]["2026-11-23"]["winrate"] is None


def _selftest_pnl():
    """(2.4.0) weekly summary, period buckets (KST Mon weeks / months / years), real vs hypo kept apart, econ file, BTC regime."""
    now = datetime(2026, 11, 15, 7, 0, tzinfo=KST); H = 3_600_000
    ms = lambda y, m, d, h=12: int(datetime(y, m, d, h, tzinfo=KST).timestamp() * 1000)
    props = [
        {"decision": "buy", "trade": {"status": "closed", "pnl_usdt": 8.0, "pnl_pct": 4.4, "exit_ms": ms(2026, 11, 14), "usdt": 180, "mode": "live"},
         "hypo": {"result": "tp", "pnl_pct": 2.0, "exit_ms": ms(2026, 11, 13)}},
        {"decision": "buy", "trade": {"status": "closed", "pnl_usdt": -6.0, "pnl_pct": -3.4, "exit_ms": ms(2026, 11, 9, 23), "usdt": 180, "mode": "live"},
         "hypo": {"result": "stop", "pnl_pct": -3.4, "exit_ms": ms(2026, 11, 9, 23)}},
        {"decision": "refused", "trade": None, "hypo": {"result": "tp", "pnl_pct": 9.0, "exit_ms": ms(2026, 11, 14)}},
        {"decision": "pass", "usdt": 20, "trade": None, "hypo": {"result": "timeout", "pnl_pct": 1.0, "exit_ms": ms(2026, 10, 20)}},
        {"decision": "buy", "trade": {"status": "protected"}, "hypo": {"result": "open", "pnl_pct": 1.0}}]
    rows = pnl_rows_scalpf(props, 180.0)
    assert len(rows) == 5 and sum(r["kind"] == "real" for r in rows) == 2, rows
    rows += pnl_rows_s7f([{"pnl_usdt": 3.0, "pnl_pct": 1.5, "_ms": ms(2025, 12, 30), "dry": False}, {"pnl_usdt": None, "_ms": 1}])
    st = pnl_stats(rows)
    assert st["scalpf_real"] == {"n": 2, "win": 1, "loss": 1, "winrate": 50.0, "pct_sum": 1.0, "usd": 2.0}, st
    assert st["scalpf_hypo"]["n"] == 3 and st["scalpf_hypo"]["usd"] == round(2.0 * 1.8 - 3.4 * 1.8 + 0.2, 2), st   # pass row at its own $20
    assert st["s7f_real"]["n"] == 1
    P = pnl_periods(rows, now)
    w0 = P["weeks"][0]
    assert w0["key"] == "2026-11-09" and w0["current"] and w0["label"] == "11/9(월)~11/15(일)" and w0["stats"]["scalpf_real"]["n"] == 2   # Sun 23:00 / Mon 11-09 23:00
    assert len(P["weeks"]) == PNL_WEEKS     # rows back to 2025-12 -> capped, gaps kept as empty weeks
    assert [m["key"] for m in P["months"]][:2] == ["2026-11", "2026-10"] and P["months"][0]["stats"]["scalpf_hypo"]["n"] == 2
    assert [y["key"] for y in P["years"]] == ["2026", "2025"] and [m["label"] for m in P["years"][0]["months"]] == ["10월", "11월"]
    assert week_start(ms(2026, 11, 9, 0) - 1).strftime("%Y-%m-%d") == "2026-11-02"     # Sun 23:59:59 KST belongs to the previous week
    class _M:
        def __init__(self, c): self.c = c
        def daily(self, coin, limit=0, futures=False): return [(0, 0, 0, 0, x, 0) for x in self.c]
    b = btc_regime(_M([100.0] * 60 + [95, 94, 93, 92, 91, 90, 89, 88]))
    assert b["available"] and b["regime"] == "down" and b["label"] == "하락장" and b["chg7"] == round((88 / 95 - 1) * 100, 2), b
    assert btc_regime(_M([100.0] * 60))["regime"] == "side" and btc_regime(_M([1.0] * 10))["available"] is False
    class _Bad:
        def daily(self, *a, **k): raise RuntimeError("net down")
    assert btc_regime(_Bad())["available"] is False
    w = weekly_summary(rows, [{"kind": "scalpf", "positions": [1, 2], "mode": "실전"}, {"kind": "s7f", "positions": [], "mode": "실전"}], _M([]), now)
    assert w["stats"]["scalpf_real"]["n"] == 2 and w["from"] == "2026-11-08 07:00" and "scalpf_hypo" in w["stats"] and w["open"] == {"scalpf": 2, "s7f": 0} and not w["btc"]["available"], w
    with tempfile.TemporaryDirectory() as tmp:
        p = os.path.join(tmp, "e.json")
        assert read_econ({"weekly_econ": p}, now)["available"] is False
        json.dump({"period": "11/9~11/14", "updated": "2026-11-15", "lines": ["<b>x</b>", "y" * 500, {"bad": 1}] + ["z"] * 20, "next": "notalist"}, open(p, "w"))
        e = read_econ({"weekly_econ": p}, now)
        assert e["available"] and e["lines"][0] == "<b>x</b>" and len(e["lines"][1]) == ECON_MAX_CHARS and len(e["lines"]) == ECON_MAX_LINES and e["next"] == [] and not e["stale"], e
        assert read_econ({"weekly_econ": p}, now + timedelta(days=11))["stale"]
        open(p, "w").write("[1,2]"); assert read_econ({"weekly_econ": p}, now)["available"] is False
        open(p, "w").write("{bad"); assert read_econ({"weekly_econ": p}, now)["available"] is False
    e = read_econ({}, now)      # the seeded repo file must parse
    assert e["available"] and e["lines"], e

def _selftest_order_mgmt():
    """(2.5.0) '관리' 창: positions show edited levels + mismatch badge data, /api/order argv/validation/preview/audit."""
    import http.client
    g = globals(); saved_here = rt.HERE
    class _Mk:
        errors = []
        def price_map(self, syms, futures=False): return {s_: 0.0293 for s_ in syms}
        def funding_map(self, syms): return {s_: 0.0001 for s_ in syms}
        def __getattr__(self, name): return lambda *a, **k: []
    srv = None
    try:
        with tempfile.TemporaryDirectory() as tmp:
            rt.HERE = tmp
            scd = os.path.join(tmp, "scalpbot_futures"); os.makedirs(scd)
            fake = ("import json, sys\n"
                    "a = sys.argv[1:]\n"
                    "if a[2] == 'set' and '--tp' in a and float(a[a.index('--tp') + 1]) < 0.03:\n"
                    "    print(json.dumps({'ok': False, 'message': 'refused api_secret=' + 'Z' * 40, 'plan': None})); sys.exit(1)\n"
                    "print('log line')\n"
                    "print(json.dumps({'ok': True, 'message': 'ARGV ' + ' '.join(a), 'plan': {'tp': 0.03076, 'sl': 0.028, 'r_mult': 1.3,"
                    " 'tp_pct': 5.34, 'sl_pct': -4.11, 'warnings': ['w1'], 'changes': {'tp': [0.02976, 0.03076]}, 'secret_extra': 'x'}}))\n")
            open(os.path.join(scd, "scalpbot_futures.py"), "w").write(fake)
            json.dump({"dry_run": False, "api_key": "DROPME_k"}, open(os.path.join(scd, "config.json"), "w"))
            now = int(time.time() * 1000)
            json.dump({"order": ["P1"], "proposals": {"P1": {
                "src": "assistant", "coin": "SHELL", "symbol": "SHELLUSDT", "decision": "buy", "created_ms": now - 600_000, "valid_ms": now + 3_600_000,
                "entry": 0.0292, "stop": 0.028, "tp": 0.02976,
                "trade": {"status": "protected", "mode": "live", "placed_ms": now - 600_000, "filled_ms": now - 500_000, "fill_px": 0.0292,
                          "net_qty": 6164, "usdt": 180, "sl": {"kind": "algo", "id": 5, "trigger": 0.028}, "tp_oid": 9, "tp_live": 0.03076,
                          "edits": [{"kst": "2026-11-15 09:40:00 KST", "what": "익절 0.02976→0.03076", "src": "botboard"}]}}}},
                      open(os.path.join(scd, "state.json"), "w"))
            sync = {"checked_ms": now - 30_000, "checked_kst": "2026-11-15 09:41:00", "trades": {"P1": {"ok": False, "issues": ["익절가가 달라요: 거래소 0.031 / 봇 0.03076 (앱에서 수정?)"]}}}
            json.dump(sync, open(os.path.join(scd, "order_sync.json"), "w"))
            b = read_scalpf(_Mk(), scd); x = b["positions"][0]
            assert x["tp"] == 0.03076 and x["orig_tp"] == 0.02976 and x["stop"] == 0.028 and not x["tp_off"] and x["edits"][0]["src"] == "botboard"
            assert x["mismatch"] and "익절가가 달라요" in x["mismatch"][0] and x["fill_px"] == 0.0292
            sync["checked_ms"] = now - SYNC_FRESH_MS - 60_000; json.dump(sync, open(os.path.join(scd, "order_sync.json"), "w"))
            assert "mismatch" not in read_scalpf(_Mk(), scd)["positions"][0]                     # stale check -> no badge
            sync["checked_ms"] = now; sync["trades"]["P1"] = {"ok": True, "issues": []}; json.dump(sync, open(os.path.join(scd, "order_sync.json"), "w"))
            assert "mismatch" not in read_scalpf(_Mk(), scd)["positions"][0]                     # in sync -> hidden
            os.unlink(os.path.join(scd, "order_sync.json")); assert "mismatch" not in read_scalpf(_Mk(), scd)["positions"][0]
            # ---- argv: scalpf only, strict pid / action / numeric prices, never a shell
            conf = dict(DEFAULT_CONF, bots={"s7f": os.path.join(tmp, "nope"), "scalpf": scd}, account_snapshot=os.path.join(tmp, "none.json"))
            argv, cwd, det = order_argv(conf, {"bot": "scalpf", "pid": "P1", "action": "set", "tp": "0.03076", "sl": 0.0285})
            assert argv[1:] == ["scalpbot_futures.py", "order", "P1", "set", "--tp", "0.03076", "--sl", "0.0285", "--src", "botboard"] and cwd == scd
            assert order_argv(conf, {"bot": "scalpf", "pid": "P1", "action": "cancel-tp", "tp": 5})[0][3:] == ["P1", "cancel-tp", "--src", "botboard"]
            for bad in ({"bot": "s7f", "pid": "P1", "action": "set", "tp": 1}, {"bot": "scalpf", "pid": "P1;rm", "action": "set", "tp": 1},
                        {"bot": "scalpf", "pid": "P1", "action": "rm", "tp": 1}, {"bot": "scalpf", "pid": "P1", "action": "set"},
                        {"bot": "scalpf", "pid": "P1", "action": "set", "tp": "1e400"}, {"bot": "scalpf", "pid": "P1", "action": "set", "tp": "abc"},
                        {"bot": "scalpf", "pid": "P1", "action": "set", "sl": -1}, {"bot": "scalpf", "pid": "P1", "action": "set", "tp": True},
                        {"bot": "scalpf", "pid": "-h", "action": "preview", "tp": 1}, {"bot": "scalpf", "pid": "P1", "action": "set", "tp": "--sl"}):
                try:
                    order_argv(conf, bad); raise AssertionError(bad)
                except ActionError:
                    pass
            assert parse_order_out('x\n{"ok": true, "message": "m"}\n') == {"ok": True, "message": "m"} and parse_order_out("Traceback") is None
            # ---- HTTP: preview (read-only, no audit), set (audit, cache dropped), refusal (422/502 + scrubbed), CSRF / Origin gates
            app = make_app(conf, _Mk())
            srv = Server(("127.0.0.1", 0), Handler); srv.app = app
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            port = srv.server_address[1]
            def req(method, path, body=None, headers=None):
                h = {"Host": f"127.0.0.1:{port}"}; h.update(headers or {})
                c_ = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
                c_.request(method, path, None if body is None else json.dumps(body).encode(), h); r_ = c_.getresponse()
                b_ = r_.read().decode("utf-8", "replace"); c_.close(); return r_.status, b_
            st_, b_ = req("GET", "/api/data"); tok = json.loads(b_)["csrf"]
            J = {"Content-Type": "application/json"}
            st_, b_ = req("GET", "/healthz"); assert st_ == 200 and b_ == f"ok {VERSION}" and VERSION == "3.1.0-futures"
            body = {"bot": "scalpf", "pid": "P1", "action": "preview", "tp": 0.030763}
            assert req("POST", "/api/order", body, J)[0] == 403                                             # no CSRF
            assert req("POST", "/api/order", dict(body, csrf=tok), dict(J, Origin="https://evil.example"))[0] == 403
            st_, b_ = req("POST", "/api/order", dict(body, csrf=tok), J); r_ = json.loads(b_)
            assert st_ == 200 and r_["ok"] and r_["plan"]["r_mult"] == 1.3 and "secret_extra" not in r_["plan"] and "preview" in r_["message"]
            assert not os.path.exists(os.path.join(tmp, "actions.log"))                                      # preview: no audit line
            app["cache"] = ("{}", time.time())
            st_, b_ = req("POST", "/api/order", dict(body, action="set", tp=0.03076, csrf=tok), J); r_ = json.loads(b_)
            assert st_ == 200 and r_["ok"] and "set --tp 0.03076 --src botboard" in r_["message"] and app["cache"][1] == 0.0
            st_, b_ = req("POST", "/api/order", dict(body, action="set", tp=0.0291, csrf=tok), J); r_ = json.loads(b_)
            assert st_ == 502 and not r_["ok"] and "refused" in r_["message"] and "Z" * 40 not in r_["message"]
            assert req("POST", "/api/order", dict(body, action="drop", csrf=tok), J)[0] == 400
            log_ = open(os.path.join(tmp, "actions.log"), encoding="utf-8").read().splitlines()
            assert len(log_) == 3 and "\torder\tscalpf\tP1 set tp=0.03076\tOK\t" in log_[0] and "KST" in log_[0] and "\tFAIL\t" in log_[1]
            assert "Z" * 40 not in "".join(log_)
            srv.shutdown(); srv.server_close(); srv = None
    finally:
        rt.HERE = saved_here
        if srv:
            srv.shutdown(); srv.server_close()

def _selftest_controls():
    """(2.3.0) settings write + close API: whitelist, secret-preserving atomic write, bounds/caps, CSRF/auth/Host/Origin, CLI argv."""
    import http.client
    g = globals(); saved_here = rt.HERE
    class _Mk:
        errors = []
        def price_map(self, syms, futures=False): return {s_: 2.0 for s_ in syms}
        def funding_map(self, syms): return {s_: 0.0001 for s_ in syms}
        def __getattr__(self, name): return lambda *a, **k: []
    SECRETS = {"api_key": "DROPME_key_" + "K" * 30, "api_secret": "DROPME_sec_" + "S" * 30, "telegram_token": "111:AAA_dropme_token_xxx",
               "telegram_chat_id": "DROPME_777", "feed_url": "https://ntfy.sh/DROPME_feed", "feed_secret": "DROPME_fs"}
    srv = None
    try:
        with tempfile.TemporaryDirectory() as tmp:
            rt.HERE = tmp
            s7d, scd = os.path.join(tmp, "s7bot_futures"), os.path.join(tmp, "scalpbot_futures")
            os.makedirs(s7d); os.makedirs(scd)
            fake = ("import os, sys, json\n"
                    "if sys.argv[1:2] == ['balance-json']:\n"
                    "    u = float(open('usable.txt').read()) if os.path.exists('usable.txt') else 2000.0\n"
                    "    if u < 0: print('log line'); print(json.dumps({'ok': False, 'error': 'HttpError: HTTP 401 api_secret=' + 'Q' * 40})); sys.exit(1)\n"
                    "    print('[log] x'); print(json.dumps({'ok': True, 'usable': u, 'available_balance': u - 100, 'scalp_open_usdt': 100, 'margin_balance': u + 5})); sys.exit(0)\n"
                    "print('ARGV', ' '.join(sys.argv[1:]), 'CWD', os.path.basename(os.getcwd()), 'ENVKEY', 'S7F_API_KEY' in os.environ)\n"
                    "if len(sys.argv) > 2 and sys.argv[2] == 'BAD':\n"
                    "    print('signature=' + 'a' * 50); sys.exit(1)\n")
            for d_, n_ in ((s7d, "s7bot_futures.py"), (scd, "scalpbot_futures.py")):
                open(os.path.join(d_, n_), "w").write(fake)
            c7 = dict(SECRETS, dry_run=False, coins=["ETH", "SOL"], leverage=1, capital_usdt=700, max_order_usdt=350, budget_cap_usdt=700,
                      nested={"token": "DROPME_nested"}, other_bot_dirs=["~/c4bot"])
            cs = dict(SECRETS, dry_run=False, per_trade_usdt=180, daily_budget_usdt=1440, total_cap_usdt=1080, max_open_trades=6, run_hours=[3, 9, 16, 21])
            p7, ps = os.path.join(s7d, "config.json"), os.path.join(scd, "config.json")
            json.dump(c7, open(p7, "w"), indent=2); json.dump(cs, open(ps, "w"), indent=2); os.chmod(p7, 0o600); os.chmod(ps, 0o640)
            # ---- validation: whitelist, bounds, caps, scalp leverage
            assert validate_settings("s7f", {"leverage": 2}, c7) == {"leverage": 2} and validate_settings("s7f", {"leverage": "1"}, c7) == {"leverage": 1}
            bad = [("s7f", {"leverage": 3}), ("s7f", {"leverage": 1.5}), ("s7f", {"leverage": True}), ("s7f", {"max_order_usdt": 0}),
                   ("s7f", {"max_order_usdt": 60000}), ("s7f", {"max_order_usdt": "abc"}), ("s7f", {"max_order_usdt": float("nan")}),
                   ("s7f", {"max_order_usdt": 800}), ("s7f", {"budget_cap_usdt": 300}), ("s7f", {"api_key": "x"}), ("s7f", {"dry_run": True}),
                   ("s7f", {}), ("scalpf", {"leverage": 2}), ("scalpf", {"leverage": 1}), ("scalpf", {"per_trade_usdt": 1200}),
                   ("scalpf", {"daily_budget_usdt": 100}), ("scalpf", {"max_open_trades": 0}), ("scalpf", {"max_open_trades": 21}),
                   ("scalpf", {"max_open_trades": 2.5}), ("scalpf", {"per_trade_usdt": -5}), ("c4", {"x": 1}), ("scalpf", ["per_trade_usdt"])]
            for b_, f_ in bad:
                try:
                    validate_settings(b_, f_, c7 if b_ == "s7f" else cs); raise AssertionError((b_, f_))
                except ActionError:
                    pass
            B2k = lambda: {"usable": 2000.0, "available_balance": 1900.0, "scalp_open_usdt": 100.0}
            assert validate_settings("scalpf", {"per_trade_usdt": 200, "total_cap_usdt": 1200}, cs, balance_fn=B2k) == {"per_trade_usdt": 200.0, "total_cap_usdt": 1200.0, "daily_budget_usdt": 1600}
            # ---- (2.7) auto 총 한도 = 1회 x 동시, 하루 한도 keeps trades/day (1440/180 = 8), 보유금 check only when exposure rises
            inf = {}
            assert validate_settings("scalpf", {"per_trade_usdt": 220}, cs, balance_fn=B2k, info=inf) == {"per_trade_usdt": 220, "total_cap_usdt": 1320, "daily_budget_usdt": 1760}
            assert inf["auto"] == ["total_cap_usdt", "daily_budget_usdt"] and inf["sizing"] == {"total_calc": 1320, "required": 1333.2, "buffer": 1.01}
            assert validate_settings("scalpf", {"max_open_trades": 7}, cs, balance_fn=B2k) == {"max_open_trades": 7, "total_cap_usdt": 1260}
            assert validate_settings("scalpf", {"per_trade_usdt": 220, "daily_budget_usdt": 1000}, cs, balance_fn=B2k)["daily_budget_usdt"] == 1000
            assert validate_settings("scalpf", {"daily_budget_usdt": 2000}, cs) == {"daily_budget_usdt": 2000}          # no size change: no balance needed
            assert validate_settings("scalpf", {"per_trade_usdt": 150}, cs) == {"per_trade_usdt": 150, "total_cap_usdt": 900, "daily_budget_usdt": 1200}   # lowering: no balance needed
            assert validate_settings("scalpf", {"total_cap_usdt": 900}, cs) == {"total_cap_usdt": 900}                  # explicit lower override kept
            for f_, frag in (({"per_trade_usdt": 220}, "보유금 초과"), ({"total_cap_usdt": 1200}, "이하로"), ({"per_trade_usdt": 333.34}, "보유금 초과")):
                try:
                    validate_settings("scalpf", f_, cs, balance_fn=lambda: {"usable": 1333.19, "available_balance": 1000, "scalp_open_usdt": 333.19}); raise AssertionError(f_)
                except ActionError as e:
                    assert frag in str(e), str(e)
            assert validate_settings("scalpf", {"per_trade_usdt": 220}, cs, balance_fn=lambda: {"usable": 1333.2})["total_cap_usdt"] == 1320
            try:
                validate_settings("scalpf", {"per_trade_usdt": 220}, cs); raise AssertionError("no balance fn")
            except ActionError as e:
                assert e.code == 503
            def _down():
                raise ActionError("선물 지갑 잔고를 바이낸스에서 확인하지 못해서 저장을 막았어요 (x).", 503)
            try:
                validate_settings("scalpf", {"max_open_trades": 8}, cs, balance_fn=_down); raise AssertionError("down")
            except ActionError as e:
                assert e.code == 503 and "확인하지 못해서" in str(e)
            assert scalp_open_money({"proposals": {"a": {"trade": {"status": "buy_open", "usdt": 220}}, "b": {"trade": {"status": "protected", "filled_qty": 5, "cost": 219.5}},
                                                   "c": {"trade": {"status": "closed", "cost": 200}}, "d": {"trade": None}}}) == {"n": 2, "usdt": 439.5}
            # ---- secret-preserving atomic write: only the whitelisted keys change, mode kept, no temp files left
            raw0 = open(ps, encoding="utf-8").read()
            for f_ in ({"leverage": 2}, {"per_trade_usdt": 2000}, {"telegram_token": "x"}):
                try:
                    write_bot_settings(scd, "scalpf", f_); raise AssertionError(f_)
                except ActionError:
                    pass
            assert open(ps, encoding="utf-8").read() == raw0
            # (2.7) save-time balance comes from the bot CLI `balance-json` (fake script): too small / error -> blocked, file untouched
            assert fetch_scalp_balance(scd)["usable"] == 2000.0
            open(os.path.join(scd, "usable.txt"), "w").write("1000")
            try:
                write_bot_settings(scd, "scalpf", {"per_trade_usdt": 200}); raise AssertionError("over balance")
            except ActionError as e:
                assert e.code == 422 and "보유금 초과" in str(e) and "$1,000.00" in str(e)
            open(os.path.join(scd, "usable.txt"), "w").write("-1")
            try:
                write_bot_settings(scd, "scalpf", {"per_trade_usdt": 200}); raise AssertionError("balance error")
            except ActionError as e:
                assert e.code == 503 and "HTTP 401" in str(e) and "Q" * 40 not in str(e)
            assert open(ps, encoding="utf-8").read() == raw0
            os.unlink(os.path.join(scd, "usable.txt"))
            ch = write_bot_settings(scd, "scalpf", {"per_trade_usdt": 200, "total_cap_usdt": 1200, "daily_budget_usdt": 1440})
            assert ch == {"per_trade_usdt": (180, 200.0), "total_cap_usdt": (1080, 1200.0)}, ch
            new = json.load(open(ps, encoding="utf-8"))
            assert {k: new[k] for k in SECRETS} == SECRETS and new["run_hours"] == [3, 9, 16, 21] and new["max_open_trades"] == 6
            assert set(new) == set(cs) and new["per_trade_usdt"] == 200.0 and (os.stat(ps).st_mode & 0o777) == 0o640
            assert sorted(os.listdir(scd)) == ["config.json", "scalpbot_futures.py"], os.listdir(scd)
            assert write_bot_settings(scd, "scalpf", {"per_trade_usdt": 200}) == {}
            ch = write_bot_settings(s7d, "s7f", {"leverage": 2, "max_order_usdt": 300})
            n7 = json.load(open(p7, encoding="utf-8"))
            assert n7["leverage"] == 2 and n7["max_order_usdt"] == 300.0 and n7["nested"] == {"token": "DROPME_nested"} and n7["api_secret"] == SECRETS["api_secret"]
            assert (os.stat(p7).st_mode & 0o777) == 0o600
            # ---- close: argv list (no shell), strict ids, cwd = bot folder, timeout never kills the bot
            conf = dict(DEFAULT_CONF, bots={"s7f": s7d, "scalpf": scd}, account_snapshot=os.path.join(tmp, "none.json"),
                       allowed_hosts=["botboard.example.ts.net"])
            calls = []
            class FakeP:
                def __init__(self, argv, **kw):
                    calls.append((argv, kw)); self.returncode = 0; self.n = 0; self.killed = False
                def communicate(self, timeout=None):
                    return (b"S7BotF ETH closed signature=" + b"b" * 50, None)
                def kill(self):
                    self.killed = True
            ok, msg = run_close(conf, "s7f", " eth ", popen=FakeP)
            argv, kw = calls[-1]
            assert ok and argv[1:] == ["s7bot_futures.py", "close", "ETH"] and kw["cwd"] == s7d and "shell" not in kw and "b" * 50 not in msg
            assert argv[0] in (sys.executable, "python3")
            os.makedirs(os.path.join(scd, ".venv", "bin")); vpy = os.path.join(scd, ".venv", "bin", "python")
            os.symlink(sys.executable, vpy)
            run_close(conf, "scalpf", "A2611100903NXPC", popen=FakeP)
            assert calls[-1][0] == [vpy, "scalpbot_futures.py", "close", "A2611100903NXPC"]
            n_calls = len(calls)
            for b_, i_ in (("s7f", "ETH;rm -rf ~"), ("s7f", "-h"), ("s7f", ""), ("scalpf", "../x"), ("c4", "BTC"), ("s7f", "E" * 21), ("scalpf", None)):
                try:
                    run_close(conf, b_, i_, popen=FakeP); raise AssertionError((b_, i_))
                except ActionError:
                    pass
            assert len(calls) == n_calls
            late = []; ev = threading.Event()
            class SlowP(FakeP):
                def communicate(self, timeout=None):
                    self.n += 1
                    if self.n == 1:
                        raise subprocess.TimeoutExpired("x", timeout)
                    return (b"done", None)
            ok, msg = run_close(conf, "s7f", "ETH", popen=SlowP, timeout=1, on_late=lambda o, m: (late.append((o, m)), ev.set()))
            assert not ok and "중지하지 않았어요" in msg and ev.wait(5) and late == [(True, "done")]
            # ---- HTTP: Host / auth / Origin / JSON / CSRF gates, cache dropped after a write, audit log, /api/data still secret-free
            os.environ["S7F_API_KEY"] = "DROPME_env"
            app = make_app(conf, _Mk())
            srv = Server(("127.0.0.1", 0), Handler); srv.app = app
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            port = srv.server_address[1]
            def req(method, path, body=None, headers=None):
                h = {"Host": f"127.0.0.1:{port}"}; h.update(headers or {})
                c_ = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
                data = body if isinstance(body, (bytes, type(None))) else json.dumps(body).encode()
                c_.request(method, path, data, h); r_ = c_.getresponse(); b_ = r_.read().decode("utf-8", "replace")
                c_.close(); return r_.status, b_, r_
            st_, b_, _ = req("GET", "/api/data"); d_ = json.loads(b_)
            tok = d_["csrf"]; assert st_ == 200 and len(tok) == 64 and "DROPME" not in b_
            sc_ = [x for x in d_["bots"] if x["kind"] == "scalpf"][0]; s7_ = [x for x in d_["bots"] if x["kind"] == "s7f"][0]
            assert sc_["controls"]["values"] == {"per_trade_usdt": 200.0, "daily_budget_usdt": 1440, "total_cap_usdt": 1200.0, "max_open_trades": 6, "leverage": 1}
            assert s7_["controls"]["values"]["leverage"] == 2
            J = {"Content-Type": "application/json"}
            body = {"bot": "scalpf", "fields": {"max_open_trades": 8}}
            assert req("POST", "/api/settings", body, J)[0] == 403                                          # no CSRF
            assert req("POST", "/api/settings", dict(body, csrf="0" * 64), J)[0] == 403                    # wrong CSRF
            assert req("POST", "/api/settings", dict(body, csrf=tok), {"Content-Type": "text/plain"})[0] == 415
            assert req("POST", "/api/settings", dict(body, csrf=tok), dict(J, Origin="https://evil.example"))[0] == 403
            assert req("POST", "/api/settings", dict(body, csrf=tok), dict(J, Host="evil.example"))[0] == 421
            assert req("POST", "/api/settings", b"{bad", dict(J, **{"X-CSRF-Token": tok}))[0] == 400
            assert json.load(open(ps))["max_open_trades"] == 6
            st_, b_, _ = req("POST", "/api/settings", {"bot": "scalpf", "fields": {"leverage": 2}, "csrf": tok}, J)
            assert st_ == 400 and "1배 고정" in json.loads(b_)["message"]
            req("GET", "/api/data")                                                                          # fills the 20 s cache
            st_, b_, _ = req("POST", "/api/settings", dict(body, csrf=tok), dict(J, Origin=f"http://127.0.0.1:{port}"))
            assert st_ == 200 and json.loads(b_)["ok"] and json.load(open(ps))["max_open_trades"] == 8
            m8 = json.loads(b_)["message"]; assert json.load(open(ps))["total_cap_usdt"] == 1600 and "총 한도(자동) 1200 → 1600" in m8 and "보유금 확인" in m8, m8
            d_ = json.loads(req("GET", "/api/data")[1])
            assert [x for x in d_["bots"] if x["kind"] == "scalpf"][0]["controls"]["values"]["max_open_trades"] == 8          # cache dropped
            # close through the (fake) bot CLI: argv, cwd, secret-looking env dropped, output scrubbed
            st_, b_, _ = req("POST", "/api/close", {"bot": "s7f", "coin": "eth", "csrf": tok}, J); r_ = json.loads(b_)
            assert st_ == 200 and r_["ok"] and "ARGV close ETH CWD s7bot_futures ENVKEY False" in r_["message"], r_
            st_, b_, _ = req("POST", "/api/close", {"bot": "scalpf", "pid": "BAD", "coin": "ETH", "csrf": tok}, J); r_ = json.loads(b_)
            assert st_ == 502 and not r_["ok"] and "close BAD" in r_["message"] and "a" * 50 not in r_["message"], r_
            assert req("POST", "/api/close", {"bot": "s7f", "coin": "ETH\n2026 x\tOK", "csrf": tok}, J)[0] == 400
            assert req("POST", "/api/close", {"bot": "c4", "coin": "BTC", "csrf": tok}, J)[0] == 400
            assert req("POST", "/api/other", {"csrf": tok}, J)[0] == 404
            log_ = open(os.path.join(tmp, "actions.log"), encoding="utf-8").read().splitlines()
            assert len(log_) == 6 and "settings\tscalpf" in log_[0] and "\tFAIL\t" in log_[0] and "\tOK\t" in log_[1] and any("close\ts7f\teth\tOK" in x for x in log_)
            assert "DROPME" not in "".join(log_) and "a" * 50 not in "".join(log_) and (os.stat(os.path.join(tmp, "actions.log")).st_mode & 0o777) == 0o600
            # Tailscale serve: Origin is the https name in allowed_hosts; Host may stay that name, or be rewritten to 127.0.0.1:port
            st_, b_, _ = req("POST", "/api/close", {"bot": "s7f", "coin": "SOL", "csrf": tok}, dict(J, Origin="https://botboard.example.ts.net"))
            assert st_ == 200 and json.loads(b_)["ok"], b_
            st_, b_, _ = req("POST", "/api/close", {"bot": "s7f", "coin": "SOL", "csrf": tok}, dict(J, Origin="https://botboard.example.ts.net:443"))
            assert st_ == 200 and json.loads(b_)["ok"], b_
            st_, b_, _ = req("POST", "/api/close", {"bot": "s7f", "coin": "SOL", "csrf": tok},
                             dict(J, Host="botboard.example.ts.net", Origin="https://botboard.example.ts.net"))
            assert st_ == 200 and json.loads(b_)["ok"], b_
            assert req("POST", "/api/close", {"bot": "s7f", "coin": "SOL", "csrf": tok}, dict(J, Origin="https://evil.example"))[0] == 403
            srv.shutdown(); srv.server_close(); srv = None
            # password mode: no session -> 401; CSRF is bound to the session
            conf2 = dict(conf, bind="0.0.0.0", password_hash=hash_password("correct horse battery", 1000))
            app2 = make_app(conf2, _Mk())
            srv = Server(("127.0.0.1", 0), Handler); srv.app = app2
            threading.Thread(target=srv.serve_forever, daemon=True).start(); port = srv.server_address[1]
            st_, b_, _ = req("POST", "/api/settings", dict(body, csrf=tok), J); assert st_ == 401 and json.loads(b_)["error"] == "login"
            assert req("POST", "/api/close", {"bot": "s7f", "coin": "ETH", "csrf": tok}, J)[0] == 401
            assert req("GET", "/api/data")[0] == 401
            def login():
                r_ = req("POST", "/login", b"pw=correct+horse+battery", {"Content-Type": "application/x-www-form-urlencoded"})[2]
                ck = r_.getheader("Set-Cookie"); assert ck and "SameSite=Strict" in ck and "HttpOnly" in ck
                return ck.split(";")[0]
            ck1, ck2 = login(), login()
            t1 = json.loads(req("GET", "/api/data", headers={"Cookie": ck1})[1])["csrf"]
            t2 = json.loads(req("GET", "/api/data", headers={"Cookie": ck2})[1])["csrf"]
            assert t1 != t2 and t1 != tok
            assert req("POST", "/api/settings", dict(body, csrf=t2), dict(J, Cookie=ck1))[0] == 403          # other session's token
            st_, b_, _ = req("POST", "/api/settings", {"bot": "scalpf", "fields": {"max_open_trades": 7}}, dict(J, Cookie=ck1, **{"X-CSRF-Token": t1}))
            assert st_ == 200 and json.load(open(ps))["max_open_trades"] == 7
            blob = json.dumps(json.loads(req("GET", "/api/data", headers={"Cookie": ck1})[1]))
            assert "DROPME" not in blob and "api_key" not in blob
            n7 = json.load(open(p7, encoding="utf-8")); ns = json.load(open(ps, encoding="utf-8"))
            assert {k: n7[k] for k in SECRETS} == SECRETS and {k: ns[k] for k in SECRETS} == SECRETS
    finally:
        os.environ.pop("S7F_API_KEY", None)
        if srv:
            srv.shutdown(); srv.server_close()
        rt.HERE = saved_here
    import unittest
    result = unittest.TextTestRunner(verbosity=1).run(unittest.defaultTestLoader.loadTestsFromName("test_calc"))
    if not result.wasSuccessful():
        raise SystemExit(1)

def _opt(argv, key):
    if key not in argv:
        return None
    i = argv.index(key)
    if i + 1 >= len(argv):
        sys.exit(f"{key} 뒤에 값을 넣어 주세요.")
    return argv[i + 1]

def cmd_withdraw(argv):
    """python3 botboard.py withdraw --amount 100 [--date 2026-12-01] [--kind monthly] [--memo 11월]"""
    amt = _opt(argv, "--amount")
    if amt is None:
        sys.exit("사용법: python3 botboard.py withdraw --amount 100 [--date YYYY-MM-DD] [--kind monthly|target|other] [--memo 메모]")
    body = {"action": "add_withdrawal", "amount": amt, "date": _opt(argv, "--date") or "",
            "kind": _opt(argv, "--kind") or "monthly", "memo": _opt(argv, "--memo") or ""}
    try:
        res = do_capital(load_conf(), body)
    except ActionError as e:
        sys.exit(str(e))
    print(res.get("message") or "기록했어요.")

def cmd_allocation(argv):
    """python3 botboard.py allocation --realty-krw 15000000 --stock-krw 800000 [--usdkrw 1450] [--label Realty Income]"""
    if _opt(argv, "--realty-krw") is None or _opt(argv, "--stock-krw") is None:
        sys.exit("사용법: python3 botboard.py allocation --realty-krw 15000000 --stock-krw 800000 [--usdkrw 1450] [--label 이름]\n"
                 "환율을 비우면(--usdkrw 를 안 주면) 화면의 원/달러 시세를 써요.")
    body = {"realty_krw": _opt(argv, "--realty-krw"), "stock_krw": _opt(argv, "--stock-krw"),
            "realty_label": _opt(argv, "--label") or "Realty Income",
            "usdkrw": _opt(argv, "--usdkrw") if "--usdkrw" in argv else None}
    try:
        res = do_allocation(load_conf(), body)
    except ActionError as e:
        sys.exit(str(e))
    print(res.get("message") or "저장했어요.")

def main():
    a = sys.argv[1:] or ["serve"]
    c = a[0]
    if c == "serve": cmd_serve()
    elif c == "set-password": cmd_set_password()
    elif c == "selftest": cmd_selftest()
    elif c == "snapshot":
        conf = load_conf(); print(json.dumps(collect(conf, Market(conf)), ensure_ascii=False, indent=1, default=str))
    elif c == "withdraw": cmd_withdraw(a[1:])
    elif c == "allocation": cmd_allocation(a[1:])
    else: print(__doc__)

if __name__ == "__main__":
    main()
