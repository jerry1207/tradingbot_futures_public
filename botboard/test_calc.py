"""Calculation tests: withdrawal rule, asset shares, BTC crash-rest guard, economic calendar.

Run: python3 -m unittest test_calc
Also invoked at the end of `python3 botboard.py selftest`.
"""
import os, tempfile, unittest
from datetime import datetime

from bb.runtime import KST
from bb.calc import (capital_view, monthly_guide, month_marks_from_history, allocation_view,
                     classify_toss_snapshot, load_toss_allocation, crash_guard_view, START_CAPITAL_DEFAULT)
from bb.econ import parse_econ_calendar
from bb.collectors import read_s7f, read_stock


def _ms(y, m, d, h=0):
    return int(datetime(y, m, d, h, tzinfo=KST).timestamp() * 1000)


class WithdrawalRuleTest(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 3, 13, tzinfo=KST)
        self.rows = [(_ms(2026, 10, 20), 2338.0), (_ms(2026, 10, 31, 23), 2300.0),
                     (_ms(2026, 11, 1, 1), 2300.0), (_ms(2026, 11, 30, 23), 2500.0),
                     (_ms(2026, 12, 3, 12), 2460.0)]
        # history tuples for month_marks are (time_ms, balance, ...) — the helper only uses [0] and [1]
        self.hist = [(t, b, 0, 0, 0.0) for t, b in self.rows]
        self.marks = month_marks_from_history(self.hist, int(self.now.timestamp() * 1000))
        self.ctl = {"values": {"per_trade_usdt": 250.0, "max_open_trades": 6}, "scalp_open": {"n": 0, "usdt": 0.0}}

    def test_start_and_total_is_balance_plus_withdrawn(self):
        led = {"start_capital": None, "withdrawals": [
            {"id": "a", "time_ms": _ms(2026, 11, 20, 12), "date": "2026-11-20", "amount": 100.0, "kind": "monthly", "memo": ""}],
               "deposits": [], "months": {}}
        acct = {"available": True, "equity": 2460.0, "available_balance": 2000.0}
        v = capital_view({}, led, acct, self.ctl, self.hist, self.now)
        self.assertEqual(v["start"], START_CAPITAL_DEFAULT)
        self.assertEqual(v["start"], 2338.0)
        self.assertEqual(v["total"], 2560.0)          # 2460 + 100
        self.assertEqual(v["pnl"], 222.0)             # 2560 - 2338
        self.assertEqual(v["target"], 4676.0)         # 2338 * 2

    def test_half_of_profit_only_after_losses_are_covered(self):
        led = {"withdrawals": [], "deposits": [], "months": {}}
        rows = monthly_guide(led, self.marks)
        octo, nov = rows[0], rows[1]
        self.assertLess(octo["pnl"], 0)
        self.assertEqual(octo["suggest"], 0)
        self.assertGreater(octo["carry_out"], 0)
        # November profit first fills October's loss, then half of what remains.
        self.assertGreater(nov["pnl"], 0)
        self.assertEqual(nov["eligible"], round(nov["pnl"] - octo["carry_out"], 2))
        self.assertEqual(nov["suggest"], round(nov["eligible"] * 0.5, 2))
        self.assertEqual(nov["carry_out"], 0)

    def test_loss_month_suggests_nothing(self):
        led = {"withdrawals": [], "deposits": [], "months": {}}
        for row in monthly_guide(led, self.marks):
            if row["pnl"] <= 0:
                self.assertEqual(row["suggest"], 0)
                self.assertEqual(row["eligible"], 0)

    def test_target_switches_to_twenty_percent_of_balance_once(self):
        led = {"start_capital": 2338.0, "deposits": [], "months": {}, "withdrawals": [
            {"id": "w", "time_ms": _ms(2026, 11, 20, 12), "amount": 2300.0, "kind": "monthly", "date": "2026-11-20", "memo": ""}]}
        acct = {"available": True, "equity": 2500.0, "available_balance": 2500.0}
        v = capital_view({}, led, acct, self.ctl, self.hist, self.now)
        self.assertGreaterEqual(v["total"], 4676.0)
        self.assertTrue(v["suggest"]["target_reached"])
        self.assertEqual(v["suggest"]["target_amount"], 500.0)   # 20% of the 2500 balance
        led["withdrawals"].append({"id": "t", "time_ms": _ms(2026, 11, 21, 12), "amount": 500.0, "kind": "target", "date": "2026-11-21", "memo": ""})
        v2 = capital_view({}, led, acct, self.ctl, self.hist, self.now)
        self.assertTrue(v2["suggest"]["target_done"])
        self.assertEqual(v2["suggest"]["target_amount"], 0)

    def test_keep_about_1515_in_the_wallet(self):
        led = {"start_capital": 2338.0, "withdrawals": [], "deposits": [], "months": {}}
        acct = {"available": True, "equity": 2460.0, "available_balance": 1900.0}
        v = capital_view({}, led, acct, self.ctl, self.hist, self.now)
        self.assertEqual(v["safe"]["required"], 1515.0)     # 250 * 6 * 1.01
        self.assertEqual(v["safe"]["safe"], 385.0)          # 1900 - 1515
        tight = capital_view({}, led, {"available": True, "equity": 2460.0, "available_balance": 1515.0}, self.ctl, self.hist, self.now)
        self.assertEqual(tight["safe"]["safe"], 0.0)


class NovemberDepositTest(unittest.TestCase):
    """Owner screenshot: November futures-wallet funding was counted as profit.

    2026.10 493.08 -> 498.36 (+5.28), 2026.11 498.36 -> 2347.83 with a ~1849 deposit,
    2026.12 2347.83 -> 2362.83 (+15). True cumulative is balance 2362.83 - start 2338 = +24.83.
    """

    def setUp(self):
        self.now = datetime(2026, 12, 7, 12, tzinfo=KST)
        self.deposit_ms = _ms(2026, 11, 15, 12)
        self.rows = [
            (_ms(2026, 10, 8), 493.08, 0, 0, 0.0),
            (_ms(2026, 10, 31, 23), 498.36, 0, 0, 0.0),
            (self.deposit_ms, 2347.83, 0, 0, 0.0),
            (_ms(2026, 11, 30, 23), 2347.83, 0, 0, 0.0),
            (_ms(2026, 12, 7, 11), 2362.83, 0, 0, 0.0),
        ]
        self.led = {"start_capital": 2338.0, "withdrawals": [], "deposits": [], "months": {}}
        self.acct = {"available": True, "equity": 2362.83, "available_balance": 2362.83}
        self.ctl = {"values": {"per_trade_usdt": 250.0, "max_open_trades": 6}, "scalp_open": {"n": 0, "usdt": 0.0}}
        self.transfer = [{"time_ms": self.deposit_ms, "amount": 1849.47, "source": "income"}]

    def _view(self, rows=None, transfers=None, led=None):
        return capital_view({}, led if led is not None else self.led, self.acct, self.ctl,
                            self.rows if rows is None else rows, self.now, transfers)

    def test_income_transfer_is_not_november_profit(self):
        v = self._view(transfers=self.transfer)
        nov = next(m for m in v["months"] if m["ym"] == "2026-11")
        octo = next(m for m in v["months"] if m["ym"] == "2026-10")
        self.assertAlmostEqual(nov["pnl"], 0.0, places=2)
        self.assertAlmostEqual(nov["deposited"], 1849.47, places=2)
        self.assertEqual(nov["suggest"], 0.0)
        self.assertAlmostEqual(octo["pnl"], 5.28, places=2)
        self.assertAlmostEqual(v["pnl"], 24.83, places=2)
        self.assertEqual(v["target"], 4676.0)
        self.assertAlmostEqual(v["suggest"]["amount"], round(octo["suggest"], 2), places=2)
        self.assertLessEqual(v["suggest"]["amount"], v["pnl"] + 1e-9)
        self.assertLess(v["suggest"]["amount"], 30)
        self.assertEqual(v["safe"]["required"], 1515.0)
        self.assertFalse(v["suggest"]["pnl_capped"])

    def test_history_net_transfers_same_result(self):
        rows = [
            (_ms(2026, 10, 8), 493.08, 0, 0, 0.0),
            (_ms(2026, 10, 31, 23), 498.36, 0, 0, 0.0),
            (self.deposit_ms, 2347.83, 0, 0, 1849.47),
            (_ms(2026, 11, 30, 23), 2347.83, 0, 0, 1849.47),
            (_ms(2026, 12, 7, 11), 2362.83, 0, 0, 1849.47),
        ]
        v = self._view(rows=rows, transfers=None)
        nov = next(m for m in v["months"] if m["ym"] == "2026-11")
        self.assertAlmostEqual(nov["pnl"], 0.0, places=2)
        self.assertAlmostEqual(nov["deposited"], 1849.47, places=2)

    def test_income_and_history_are_not_double_counted(self):
        rows = [
            (_ms(2026, 10, 8), 493.08, 0, 0, 0.0),
            (_ms(2026, 10, 31, 23), 498.36, 0, 0, 0.0),
            (self.deposit_ms, 2347.83, 0, 0, 1849.47),
            (_ms(2026, 11, 30, 23), 2347.83, 0, 0, 1849.47),
            (_ms(2026, 12, 7, 11), 2362.83, 0, 0, 1849.47),
        ]
        v = self._view(rows=rows, transfers=self.transfer)
        nov = next(m for m in v["months"] if m["ym"] == "2026-11")
        self.assertAlmostEqual(nov["deposited"], 1849.47, places=2)
        self.assertAlmostEqual(nov["pnl"], 0.0, places=2)

    def test_manual_entry_overrides_the_same_transfer(self):
        led = {"start_capital": 2338.0, "withdrawals": [], "months": {}, "deposits": [
            {"id": "d", "time_ms": self.deposit_ms, "amount": 1849.47, "kind": "other", "date": "2026-11-15", "memo": ""}]}
        v = self._view(transfers=self.transfer, led=led)
        nov = next(m for m in v["months"] if m["ym"] == "2026-11")
        self.assertAlmostEqual(nov["deposited"], 1849.47, places=2)
        self.assertAlmostEqual(nov["pnl"], 0.0, places=2)

    def test_suggestion_cannot_exceed_true_pnl_when_transfer_is_missing(self):
        v = self._view(transfers=None)
        nov = next(m for m in v["months"] if m["ym"] == "2026-11")
        self.assertGreater(nov["pnl"], 1800)
        self.assertAlmostEqual(v["pnl"], 24.83, places=2)
        self.assertAlmostEqual(v["suggest"]["amount"], 24.83, places=2)
        self.assertTrue(v["suggest"]["pnl_capped"])
        self.assertLess(v["suggest"]["amount"], v["safe"]["safe"])


class AllocationTest(unittest.TestCase):
    def test_shares_use_manual_fx_and_sum_to_100(self):
        view = allocation_view({"realty_krw": 15_000_000, "realty_label": "Realty Income", "stock_krw": 800_000, "usdkrw": 1400},
                               coin_usd=2460.0, live_usdkrw=1300)
        self.assertEqual(view["usdkrw_src"], "manual")
        self.assertEqual(view["parts"][2]["krw"], round(2460 * 1400))
        shares = [p["share"] for p in view["parts"]]
        self.assertAlmostEqual(sum(shares), 100.0, places=1)
        self.assertEqual(view["total_krw"], 15_000_000 + 800_000 + round(2460 * 1400))

    def test_live_fx_when_manual_rate_is_empty(self):
        view = allocation_view({"realty_krw": 0, "stock_krw": 0, "usdkrw": None}, coin_usd=100.0, live_usdkrw=1350)
        self.assertEqual(view["usdkrw_src"], "live")
        self.assertEqual(view["parts"][2]["krw"], 135000)

    def _snap(self, ts):
        return {
            "ts_unix": ts, "usdkrw": 1400,
            "cash": {"KRW": 1000, "USD": 0.5},
            "holdings": [
                {"symbol": "O", "name": "Realty Income", "market": "US", "currency": "USD", "quantity": 86, "valuation": 5000},
                {"symbol": "o", "name": "dup", "market": "US", "currency": "USD", "quantity": 0, "valuation": 0},
                {"symbol": "QYLD", "name": "Global X QYLD", "market": "US", "currency": "USD", "quantity": 10, "valuation": 180.5},
                {"symbol": "EC", "name": "Ecopetrol", "market": "US", "currency": "USD", "quantity": 4, "valuation": 20},
                {"symbol": "005930", "name": "삼성전자", "market": "KR", "currency": "KRW", "quantity": 1, "valuation": 300000},
                {"symbol": "ORCL", "name": "Oracle", "market": "US", "currency": "USD", "quantity": 1, "valuation": 10},
            ],
        }

    def test_fresh_snapshot_splits_realty_and_overrides_manual(self):
        now = 1_700_000_000
        toss = classify_toss_snapshot(self._snap(now - 60), now)
        self.assertEqual(toss["source"], "toss")
        # O 5000*1400. ORCL and the other names are stock, plus cash 1000 + 0.5*1400.
        self.assertEqual(toss["realty_krw"], 7_000_000)
        self.assertEqual(toss["stock_krw"], 252_700 + 28_000 + 300_000 + 14_000 + 1_000 + 700)
        view = allocation_view({"realty_krw": 1, "stock_krw": 2, "realty_label": "백업", "usdkrw": None},
                               coin_usd=10, live_usdkrw=1400, toss=toss)
        self.assertEqual(view["toss_source"], "toss")
        self.assertEqual(view["realty_krw"], 7_000_000)
        self.assertEqual(view["manual_realty_krw"], 1)
        self.assertEqual(view["manual_stock_krw"], 2)
        self.assertEqual(view["parts"][2]["krw"], 14000)
        self.assertTrue(any("Realty Income" in ln["text"] for ln in view["toss"]["lines"]))
        self.assertTrue(view["toss_time"])

    def test_stale_or_missing_snapshot_keeps_manual(self):
        now = 1_700_000_000
        stale = classify_toss_snapshot(self._snap(now - 2 * 86400), now)
        self.assertEqual(stale["source"], "stale")
        view = allocation_view({"realty_krw": 15, "stock_krw": 8, "usdkrw": None}, 0, None, stale)
        self.assertEqual(view["toss_source"], "stale")
        self.assertEqual(view["realty_krw"], 15)
        self.assertEqual(view["stock_krw"], 8)
        self.assertIn("오래됐", view["toss_note"])
        bad = classify_toss_snapshot({"holdings": [], "cash": {"KRW": 0, "USD": 0}, "access_token": "x"}, now)
        self.assertEqual(bad["source"], "manual")
        self.assertIn("무시", bad["note"])
        with tempfile.TemporaryDirectory() as tmp:
            missing = load_toss_allocation({"bots": {"stock": tmp}}, now)
        self.assertEqual(missing["source"], "manual")
        self.assertIsNone(missing["note"])


class CrashGuardTest(unittest.TestCase):
    def test_missing_state(self):
        g = crash_guard_view({"btc_guard": True}, {})
        self.assertFalse(g["available"])
        self.assertIn("아직", g["note"])

    def test_latched_reports_low_rebound_and_missing(self):
        now = _ms(2026, 12, 6, 15)
        ks = []
        # two closed red hours, low printed recently so the no-new-low clock is short
        for i, (o, c) in enumerate(((100, 90), (90, 88), (88, 89))):
            ks.append({"open_ms": now - (3 - i) * 3_600_000, "open": o, "high": o, "low": c, "close": c,
                       "close_ms": now - (3 - i) * 3_600_000 + 3_600_000 - 1, "closed": True})
        st = {"guard": {"btc_on": True, "btc_on_ms": now - 5 * 3_600_000, "crash_low": 88.0, "crash_low_ms": now - 30 * 60_000,
                        "btc": {"t": now, "px": 89.0, "chg24": -3.0, "worst1h": -10.0, "ks": ks}}}
        g = crash_guard_view({"btc_guard": True, "btc_guard_rebound_pct": 3, "btc_guard_nolow_h": 2, "btc_guard_green_n": 2}, st, now)
        self.assertTrue(g["latched"])
        self.assertEqual(g["crash_low"], 88.0)
        self.assertAlmostEqual(g["rebound_pct"], round((89 / 88 - 1) * 100, 2))
        self.assertFalse(g["ready"])
        names = [c["name"] for c in g["conditions"] if not c["ok"]]
        self.assertIn("저점 대비 반등", names)
        self.assertTrue(g["missing"])

    def test_not_latched(self):
        g = crash_guard_view({}, {"guard": {"btc_on": False, "btc": {"t": _ms(2026, 12, 6, 12), "px": 100, "chg24": -1.0, "worst1h": -0.4}}}, _ms(2026, 12, 6, 12))
        self.assertTrue(g["available"])
        self.assertFalse(g["latched"])
        self.assertEqual(g["conditions"], [])
        self.assertIsNone(g["crash_low"])


class EconCalendarTest(unittest.TestCase):
    def test_drops_past_events_and_keeps_usd_high_in_kst(self):
        now = datetime(2026, 12, 6, 12, tzinfo=KST)
        events = [
            {"title": "Non-Farm Employment Change", "country": "USD", "impact": "High", "date": "2026-12-04T08:30:00-05:00", "forecast": "1", "previous": "0"},
            {"title": "Federal Funds Rate", "country": "USD", "impact": "High", "date": "2026-12-09T14:00:00-05:00", "forecast": "4.25%", "previous": "4.00%"},
            {"title": "CPI m/m", "country": "EUR", "impact": "High", "date": "2026-12-10T08:30:00-05:00", "forecast": "", "previous": ""},
            {"title": "Crude Oil Inventories", "country": "USD", "impact": "Low", "date": "2026-12-10T10:30:00-05:00", "forecast": "", "previous": ""},
        ]
        rows = parse_econ_calendar(events, now)
        self.assertEqual(len(rows), 1)
        self.assertIn("미 기준금리", rows[0]["line"])
        self.assertIn("12/10", rows[0]["line"])   # 14:00 EST = 04:00 next day KST
        self.assertIn("04:00", rows[0]["line"])
        self.assertNotIn("비농업", rows[0]["line"])


class RetiredSwingTest(unittest.TestCase):
    def test_legacy_pnl_without_market_calls(self):
        class Boom:
            def price_map(self, *a, **k):
                raise AssertionError("price polled")
            def funding_map(self, *a, **k):
                raise AssertionError("funding polled")
            def daily(self, *a, **k):
                raise AssertionError("klines polled")
        with tempfile.TemporaryDirectory() as tmp:
            open(os.path.join(tmp, "s7bot_futures.py"), "w").close()
            import json
            with open(os.path.join(tmp, "state.json"), "w", encoding="utf-8") as f:
                json.dump({"coins": ["ETH"], "sleeves": {"ETH": {"cash": 10, "qty": 0}}, "history": [
                    {"t": "2026-10-20T09:15", "coin": "ETH", "side": "BUY", "qty": 1, "price": 10, "quote": 10, "fee": 0, "lev": 1},
                    {"t": "2026-10-25T09:15", "coin": "ETH", "side": "SELL", "qty": 1, "price": 12, "quote": 12, "fee": 0, "funding": 0, "pnl_usdt": 2.0},
                ]}, f)
            b = read_s7f(Boom(), tmp)
            self.assertTrue(b["retired"])
            self.assertEqual(b["pnl"], 2.0)
            self.assertEqual(b["positions"], [])
            self.assertEqual(b["signals"], [])

    def test_stock_panel_when_file_missing(self):
        s = read_stock({"bots": {"stock": "/tmp/does-not-exist-stockbot-toss"}})
        self.assertFalse(s["connected"])
        self.assertIn("연결 안 됨", s["note"])
        self.assertEqual(s["limits"]["entries_per_day"], 2)
        self.assertEqual(s["limits"]["test_krw"], {"kr": 500000, "us": 300000})


if __name__ == "__main__":
    unittest.main()
