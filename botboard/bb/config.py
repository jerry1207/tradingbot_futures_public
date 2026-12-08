"""Dashboard defaults and shared constants. No I/O."""
import re

FUTURE_KINDS = ("s7f", "scalpf")
SPOT_KINDS = ("c4", "s7", "scalp")
USDT_MIN, USDT_MAX = 1.0, 50000.0
SIZE_BUFFER = 1.01
ECON_MAX_LINES, ECON_MAX_CHARS = 8, 200
START_CAPITAL_DEFAULT = 2338.0
TARGET_MULT = 2.0
MONTHLY_RATIO = 0.5
TARGET_RATIO = 0.2
MIN_WALLET_USDT = 1515.0

DEFAULT_CONF = {
    "bind": "127.0.0.1",
    "port": 8080,
    "password_hash": "",
    "session_hours": 12,
    "bots": {"s7f": "~/s7bot_futures", "scalpf": "~/scalpbot_futures",
             "c4": "~/c4bot", "s7": "~/s7bot", "scalp": "~/scalpbot",
             "stock": "~/stockbot_toss"},
    "show_spot_archive": False,
    "account_snapshot": "~/scalpbot_futures/account_snapshot.json",
    "futures_wallet_start": None,
    "public_bases": ["https://api.binance.com", "https://data-api.binance.vision"],
    "futures_bases": ["https://fapi.binance.com"],
    "price_cache_sec": 30,
    "kline_cache_sec": 900,
    "allowed_hosts": [],
    "weekly_econ": "",
    "econ_live": True,
    "start_capital": 2338.0,
    "capital_ledger": "",
    "allocation_file": "",
    "toss_balance_snapshot": "",
    "stock_summary": "",
    "usdkrw": None,
    "min_wallet_usdt": 1515.0,
}

SECRET_RE = re.compile(r"(key|secret|token|chat|feed|password|passwd|signature)", re.I)
SAFE_CFG = {"dry_run", "enabled", "approval_mode", "capital_usdt", "coins", "sma_days", "max_order_usdt", "budget_cap_usdt",
            "hold_days", "body_ratio", "vol_mult", "lookback_days", "execute_deadline_kst", "dry_fee", "dry_slippage",
            "proposal_source", "auto_fallback", "per_trade_usdt", "daily_budget_usdt", "total_cap_usdt", "max_open_trades",
            "max_hold_hours", "exclude_coins", "leverage", "testnet", "allow_short", "max_funding_rate", "disaster_stop_pct",
            "min_stop_distance_pct", "auto_enabled", "auto_hours", "auto_max_per_run", "run_hours",
            "daily_loss_guard", "daily_loss_limit_usdt", "btc_guard", "btc_guard_24h_pct", "btc_guard_1h_pct", "btc_guard_lookback_h",
            "btc_guard_rebound_pct", "btc_guard_nolow_h", "btc_guard_green_n", "btc_guard_max_h",
            "fallback_buttons", "real_fills"}

FIELD_KO = {"leverage": "추후 배율", "max_order_usdt": "1회 한도", "capital_usdt": "자본", "budget_cap_usdt": "총 한도",
            "per_trade_usdt": "1회 금액", "daily_budget_usdt": "하루 한도", "total_cap_usdt": "총 한도", "max_open_trades": "동시 건수"}
