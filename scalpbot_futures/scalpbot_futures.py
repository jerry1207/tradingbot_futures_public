#!/usr/bin/env python3
"""단타봇F (scalpbot_futures): 급등 코인 단타 제안 → 텔레그램 [롱] [패스] 버튼 → 승인하면 Binance USDT-M 선물 1배 롱 지정가(post-only)
→ 체결되면 거래소에 손절(STOP_MARKET reduceOnly)과 익절(LIMIT reduceOnly post-only)을 바로 걸어요. 둘 중 하나가 체결되면 1분 tick 이 다른 하나를 취소해요.

Same proposal logic as the spot scalpbot (assistant feed with HMAC, rule screener fallback, exclusions, caps, 24h time stop).
Futures-only differences:
  Market   : USDT-M perpetual, one-way mode, ISOLATED margin, leverage HARD-CODED 1x (config cannot change it), LONG only.
  Entry    : LIMIT GTX (post-only, maker fee 0.02%); if Binance rejects it because it would trade at once -> normal GTC limit.
  Exit     : exchange-side STOP_MARKET reduceOnly (Algo order API) + LIMIT reduceOnly GTX take-profit, placed right after the fill.
             Futures has no OCO: the every-minute tick cancels the other order. Time stop after max_hold_hours (24h):
             cancel both, MARKET reduceOnly close of own qty.
  Guards   : before every entry the bot sets ISOLATED + 1x and reads both back (refuses on mismatch), refuses if the symbol
             already has a position, and refuses late approvals when price is already within min_stop_distance_pct of the stop.
  Wait     : (1.1, wait_for_entry=true) approval while price is already ABOVE the entry (even above the take-profit) no longer
             skips: a post-only limit buy rests at the proposed entry until the proposal's valid_until (the next run in
             run_hours, default 03/09/16/21 KST), then is cancelled. Price at/below the stop is still refused.
  Auto     : (1.2) a signed feed proposal marked "auto" that arrives in an auto run (auto_hours, default 03:00 KST only) is
             ordered WITHOUT the 롱 button, exactly as if the operator had pressed it (same caps, late-approval guard, wait_for_entry),
             at most auto_max_per_run per run. auto_enabled=false (/autooff) -> normal 롱/패스 buttons.
  P&L      : from the exchange's own fills (USDT fees, no dust) + FUNDING_FEE income -> journal (fees_usdt, funding_usdt,
             gross_usdt = before fees/funding). (1.3) income_ledger.csv: whole-wallet income history for botboard/`income`.

Commands (run from this folder):
  python3 scalpbot_futures.py run [--now]   cron 03/09/16/21:00 (retry :10): expire old proposals, screen, send proposals with buttons
  python3 scalpbot_futures.py tick          cron every minute: buttons + /sfstatus /sfstop /sfresume /autoon /autooff, follow-up (~50 s)
  python3 scalpbot_futures.py watchdog      cron :45 of each run hour: assistant proposal missing -> notify + rule screener fallback
  python3 scalpbot_futures.py auto [on|off] (1.2) show / switch auto-ordering of "auto" feed proposals (saved in config.json)
  python3 scalpbot_futures.py scan          screen now and print candidates only (no Telegram, no orders)
  python3 scalpbot_futures.py shadow-eval [--csv]  (1.3.2) fill tp/stop/timeout results of shadow C (rule screener) rows in
                                     shadow_fallback.csv and print a summary (--csv: also print the CSV). Never orders, no Telegram.
  python3 scalpbot_futures.py status        proposals / open trades / budget / fees / funding
  python3 scalpbot_futures.py journal       rewrite journal CSV from the state file
  python3 scalpbot_futures.py reclassify [COIN [stop|tp]]  re-check trades booked "closed_outside" (1.1.1), cancel leftovers
  python3 scalpbot_futures.py income [days] [--no-sync] [--backfill N]  (1.3) funding + commission + realized P&L per bot, daily/weekly
  python3 scalpbot_futures.py repair-journal [COIN] [--all] [--apply]  (1.3.1) re-book trades whose exit was recorded as 0 / -100%
                                     from userTrades / income records; preview by default, --apply backs up state+journal first
  python3 scalpbot_futures.py snapshot      (1.1.2) write account_snapshot.json now (botboard asset card; tick does it every 5 min)
  python3 scalpbot_futures.py balance-json  (1.6) one JSON line: futures wallet available/margin balance + 단타F open money
                                     (botboard checks 1회 금액 x 동시 건수 against it before saving). Read-only.
  python3 scalpbot_futures.py check         connectivity, key permissions, account mode, token/key separation, open scf_ orders
  python3 scalpbot_futures.py prepare       ONE-TIME: switch the futures account to one-way + single-asset mode
  python3 scalpbot_futures.py close PID|COIN  (1.4) close ONE open trade now (봇보드 종료 버튼도 이 명령을 써요). PID preferred;
                                     COIN only if exactly one trade of it is open. Same lock as tick/run; unfilled entry -> cancelled;
                                     filled -> cancel stop-loss + take-profit, MARKET reduceOnly for the bot's own qty only, P&L booked
                                     from fills (closing / income retry). Never changes leverage. (stop = kill switch, NOT a close)
  python3 scalpbot_futures.py order PID preview|set|cancel-entry|cancel-tp|cancel-sl [--tp X] [--sl Y]
                                     (1.5) 봇보드 '관리' 창이 쓰는 주문 관리. 같은 잠금; 손절 = 새로 건 뒤 옛것 취소, 익절 = 옛것 취소
                                     (일부 체결 반영) 뒤 새 LIMIT reduceOnly post-only. 롱 전용 검사·호가 단위 반올림·1.3R 경고.
                                     제안 원래 값은 그대로(가상 A), 실제 값은 trade sl_live/tp_live + edits(KST) + 일지 manual_edit 열.
  python3 scalpbot_futures.py order-sync  (1.5) 바이낸스 주문 vs 봇 상태 비교를 지금 실행 (tick 이 1분마다 order_sync.json 에 기록)
  python3 scalpbot_futures.py stop | resume kill switch (stop also cancels unfilled scf_ entries; stop-loss/take-profit stay)
  python3 scalpbot_futures.py import-c4     copy telegram_chat_id from ~/c4bot/config.json (never printed)
  python3 scalpbot_futures.py set-token     enter the NEW BotFather bot token (hidden input, verified with getMe, never printed)
  python3 scalpbot_futures.py set-keys      enter the futures-only Binance API key/secret (hidden input, saved to .env)
  python3 scalpbot_futures.py set-feed [--new | --copy-spot]  feed URL + secret (--copy-spot: share ~/scalpbot feed, not printed)
  python3 scalpbot_futures.py tgtest        send one Telegram test message and register the /sf commands
  python3 scalpbot_futures.py guards        (1.7) show the safety guards: today's realized P&L vs daily_loss_limit_usdt, BTC 24h /
                                     worst 1h vs btc_guard_*, 되돌림 대기(저점·반등·양봉), feed-miss streak, fallback buttons. Read-only (public klines only).
  python3 scalpbot_futures.py real-sync [--all]  (1.7) real fill reconciliation now -> real_trades.csv (userTrades + funding,
                                     read-only signed GETs; tick does it every 30 min, max 12 trades per batch; --all re-reads all)
  python3 scalpbot_futures.py selftest      offline tests with a fake futures exchange + fake Telegram (no network)
Standard library only. Python 3.8+.
"""
import csv, fcntl, getpass, hashlib, hmac, io, json, math, os, re, sys, time, urllib.error, urllib.parse, urllib.request
from datetime import datetime, timezone, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
KST = timezone(timedelta(hours=9))
HOUR_MS = 3_600_000
VERSION = "1.7.1-futures-rebound"
NAME = "단타봇F"
BOT_ID = "scalpbot_futures"
ENV_PREFIX = "SF_"
SECRET_KEYS = ("api_key", "api_secret", "telegram_token", "telegram_chat_id", "feed_secret", "feed_url")
SLOTS = (3, 9, 16, 21)               # KST run hours; set from config "run_hours" by validate_cfg (1.2)
OPEN_STATES = ("sending", "buy_open", "unprotected", "protected", "closing")   # closing = sold, waiting for the fill record
LEVERAGE = 1                         # HARD-CODED. config "leverage" must be 1 or absent, anything else -> refuse to start
SHORTS_ENABLED = False               # order helpers take a side, but only LONG proposals are accepted for now

STATIC_MEMES = {"DOGE", "SHIB", "PEPE", "FLOKI", "BONK", "WIF", "BOME", "MEME", "PEOPLE", "TURBO", "NEIRO", "1000SATS",
                "1000CAT", "1000CHEEMS", "1MBABYDOGE", "BABYDOGE", "DOGS", "PNUT", "ACT", "TRUMP", "MUBARAK", "TST",
                "BROCCOLI714", "PENGU", "TUT", "BANANAS31", "GIGGLE", "MARSCOIN", "CHEEMS", "MOODENG", "GOAT", "POPCAT",
                "BRETT", "FARTCOIN", "SPX", "MEW", "BABY", "PUMP", "HIPPO", "CAT", "SATS", "LUNC", "USTC", "ORDI", "AIXBT"}
STABLE = {"USDC", "FDUSD", "TUSD", "USDP", "DAI", "BUSD", "EUR", "EURI", "AEUR", "USDE", "PYUSD", "XUSD", "USD1", "BFUSD",
          "RLUSD", "USDS", "RWUSD", "KGST", "U", "TRY", "BRL", "GBP", "JPY", "MXN", "ARS", "UAH", "ZAR", "PLN", "RON", "COP", "CZK"}
WRAPPED = {"WBTC", "WBETH", "BETH", "STETH", "WSTETH", "BNSOL", "CBETH", "PAXG", "XAUT"}
STOCKISH = {"TSLA", "AAPL", "NVDA", "MSTR", "COIN", "AMZN", "GOOGL", "META", "MSFT", "SPY", "QQQ", "HOOD", "CRCL", "AMD"}

DEFAULT_CFG = {
    "dry_run": True, "enabled": True, "testnet": False,
    "leverage": 1, "allow_short": False,
    "per_trade_usdt": 20.0, "daily_budget_usdt": 80.0, "total_cap_usdt": 80.0, "max_open_trades": 4,
    "max_proposals": 2,
    "min_quote_vol_usdt": 5_000_000, "min_change_24h_pct": 8.0, "max_change_24h_pct": 80.0,
    "vol_mult_min": 2.0, "vol_peak_min": 4.0, "max_rsi_1h": 75, "min_from_high_pct": -15.0, "max_from_high_pct": -1.5,
    "min_atr1h_pct": 1.5, "max_atr1h_pct": 10.0,
    "entry_atr": 0.3, "sl_atr": 0.75, "tp_atr": 1.25, "max_sl_pct": 8.0, "min_tp_pct": 2.0, "min_rr": 1.5,
    "max_hold_hours": 24,
    "min_stop_distance_pct": 1.5,
    "wait_for_entry": True,              # approval above entry/TP -> resting limit at entry until valid_until (false = old skip)
    "run_hours": [3, 9, 16, 21],         # (1.2) KST run hours: proposals / resting entries expire at the next one (cron must match)
    "auto_enabled": True,                # (1.2) "auto" feed proposals in auto_hours are ordered without the 롱 button
    "auto_hours": [3],                   # (1.2) runs whose "auto" proposals may be auto-ordered (the operator approved 03:00 only)
    "auto_max_per_run": 2,               # (1.2) at most this many auto orders per run; the rest are skipped (notice only)
    "exclude_coins": ["BTC", "ETH", "SOL", "XRP", "BNB", "NEAR"],
    "exclude_tags": ["Meme", "Monitoring", "bStocks", "tCommodities", "stablecoin", "fan_token"],
    "use_binance_tags": True, "use_delist_news": True,
    "other_bot_dirs": ["~/c4bot", "~/s7bot", "~/s7bot_futures", "~/scalpbot"],
    "client_order_prefix": "scf_",
    "entry_post_only": True,
    "stop_working_type": "CONTRACT_PRICE", "stop_price_protect": False,
    "maker_fee": 0.0002, "taker_fee": 0.0005,
    "recv_window": 5000,
    "proposal_source": "assistant",
    "auto_fallback": True,
    "shadow_fallback": True,             # (1.3.2) assistant mode: also run the rule screener every run hour -> shadow_fallback.csv only
    "shadow_tp_mult": 1.3,               # (1.3.2) shadow C take-profit = entry + this x stop distance (same rule as the live 피코 orders)
    "shadow_fee_pct": 0.1,               # (1.3.2) round-trip fee % used for shadow C results (same as the box evaluator)
    "feed_url": "",
    "feed_secret": "",
    "max_entry_above_pct": 2.0,
    "max_entry_below_pct": 15.0,
    "max_tp_pct": 50.0,
    # (1.7) 서버 자체 안전장치: 새 진입(자동주문·롱 버튼)만 막고, 이미 잡은 포지션의 손절/익절은 그대로
    "daily_loss_guard": True,            # 오늘(KST) 단타 실현 순손익 <= -daily_loss_limit_usdt 면 그날 남은 시간 새 진입 금지
    "daily_loss_limit_usdt": 40.0,
    "btc_guard": True,                   # BTC 24h <= btc_guard_24h_pct 또는 최근 btc_guard_lookback_h 시간 안 1h 봉 <= btc_guard_1h_pct 면 새 진입 금지
    "btc_guard_24h_pct": -8.0,
    "btc_guard_1h_pct": -5.0,
    "btc_guard_lookback_h": 6,
    "btc_guard_rebound_pct": 3.0,        # (1.7.1) 재개: 저점 대비 이 % 이상 반등
    "btc_guard_nolow_h": 2,              # (1.7.1) 재개: 이 시간 동안 신저점 없음
    "btc_guard_green_n": 2,              # (1.7.1) 재개: 직전 마감 1시간 양봉 개수
    "btc_guard_max_h": 48,               # (1.7.1) 이 시간이 지나도 되돌림이 안 되면 알림 1번(자동 해제는 안 함, 0=알림 없음)
    "fallback_buttons": True,            # (1.7) 피드 미수신 회차에 규칙 스크리너 대체 버튼을 보낼지 (false = 경고만, 버튼 없음)
    "real_fills": True,                  # (1.7) 실전 체결 대조: userTrades·펀딩으로 real_trades.csv 를 30분마다 갱신 (실전만, 읽기 전용 API)
    "api_key": "", "api_secret": "", "telegram_token": "", "telegram_chat_id": "",
    "trade_base": "https://fapi.binance.com",
    "tags_url": "https://www.binance.com/bapi/asset/v2/public/asset-service/product/get-products?includeEtf=true",
    "delist_url": "https://www.binance.com/bapi/composite/v1/public/cms/article/list/query?type=1&catalogId=161&pageNo=1&pageSize=20",
}

def now_kst():
    return datetime.now(KST)

def now_ms():
    return int(now_kst().timestamp() * 1000)

def kst_str(ms):
    return datetime.fromtimestamp(ms / 1000, KST).strftime("%m/%d %H:%M") if ms else ""

def iso(ms):
    return datetime.fromtimestamp(ms / 1000, KST).isoformat(timespec="minutes") if ms else ""

def stop_file():
    return os.path.join(HERE, "STOP")

def kill_switch_on(cfg):
    return (not cfg.get("enabled", True)) or os.path.exists(stop_file())

def log(msg):
    line = f"[{now_kst():%Y-%m-%d %H:%M:%S} KST] {msg}"
    print(line, flush=True)
    os.makedirs(os.path.join(HERE, "logs"), exist_ok=True)
    p = os.path.join(HERE, "logs", "scalpbot_futures.log")
    try:
        if os.path.exists(p) and os.path.getsize(p) > 2_000_000:
            os.replace(p, p + ".1")
        with open(p, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass

def load_json(path, default):
    if not os.path.exists(path):
        return default
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default

def save_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)

def validate_cfg(cfg):
    """Hard limits: leverage is 1x, no shorts. Anything else -> refuse to start."""
    lev = cfg.get("leverage", 1)
    if isinstance(lev, bool) or not isinstance(lev, (int, float)) or float(lev) != 1.0:
        sys.exit(f"단타봇F 레버리지는 1배 고정이에요 (config leverage={lev!r}). 1 이 아닌 값은 시작 자체를 거부해요.")
    cfg["leverage"] = LEVERAGE
    if cfg.get("allow_short") or SHORTS_ENABLED:
        sys.exit("숏(공매도)은 아직 꺼져 있어요. allow_short 는 false 로 두세요.")
    if cfg.get("proposal_source") not in ("assistant", "screener"):
        sys.exit('proposal_source 는 "assistant" 또는 "screener" 예요.')
    global SLOTS
    hs = parse_hours(cfg.get("run_hours", DEFAULT_CFG["run_hours"]), "run_hours")
    gaps = [(hs[(i + 1) % len(hs)] - h) % 24 or 24 for i, h in enumerate(hs)]
    if min(gaps) < 2:
        sys.exit(f"run_hours {list(hs)}: 회차 사이는 2시간 이상 떨어져야 해요.")
    ah = parse_hours(cfg.get("auto_hours", DEFAULT_CFG["auto_hours"]), "auto_hours", allow_empty=True)
    if not set(ah) <= set(hs):
        sys.exit(f"auto_hours {list(ah)} 는 run_hours {list(hs)} 안에 있어야 해요.")
    n = cfg.get("auto_max_per_run", DEFAULT_CFG["auto_max_per_run"])
    if isinstance(n, bool) or not isinstance(n, int) or n < 0:
        sys.exit("auto_max_per_run 은 0 이상 정수예요.")
    if not isinstance(cfg.get("auto_enabled", True), bool):
        sys.exit("auto_enabled 는 true / false 예요.")
    for k in ("daily_loss_guard", "btc_guard", "fallback_buttons", "real_fills"):
        if not isinstance(cfg.get(k, DEFAULT_CFG[k]), bool):
            sys.exit(f"{k} 는 true / false 예요.")
    def _numv(k, lo, hi):
        v = cfg.get(k, DEFAULT_CFG[k])
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not (lo <= float(v) <= hi):
            sys.exit(f"{k} 는 {lo:g} ~ {hi:g} 사이 숫자예요. 지금 값: {v!r}")
        cfg[k] = float(v)
    _numv("daily_loss_limit_usdt", 1, 100000); _numv("btc_guard_24h_pct", -90, -0.5); _numv("btc_guard_1h_pct", -90, -0.5)
    _numv("btc_guard_rebound_pct", 0.1, 50)
    def _intv(k, lo, hi):
        v = cfg.get(k, DEFAULT_CFG[k])
        if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
            sys.exit(f"{k} 는 {lo}~{hi} 정수예요. 지금 값: {v!r}")
        cfg[k] = int(v)
    _intv("btc_guard_lookback_h", 1, 24); _intv("btc_guard_nolow_h", 1, 24)
    _intv("btc_guard_green_n", 1, 12); _intv("btc_guard_max_h", 0, 168)
    cfg["run_hours"], cfg["auto_hours"] = list(hs), list(ah)
    SLOTS = hs
    return cfg

def parse_hours(v, name, allow_empty=False):
    if not isinstance(v, (list, tuple)) or (not v and not allow_empty) or \
            not all(isinstance(h, int) and not isinstance(h, bool) and 0 <= h <= 23 for h in v):
        sys.exit(f"{name} 는 0~23 정수 목록이에요 (예: [3, 9, 16, 21]). 지금 값: {v!r}")
    return tuple(sorted(set(v)))

def load_cfg():
    p = os.path.join(HERE, "config.json")
    if not os.path.exists(p):
        sys.exit("config.json 이 없어요. 먼저 ./setup.sh 를 실행하거나 cp config.example.json config.json 하세요.")
    cfg = dict(DEFAULT_CFG)
    cfg.update(load_json(p, {}))
    load_dotenv()
    for k in SECRET_KEYS:
        v = os.environ.get(ENV_PREFIX + k.upper())
        if v:
            cfg[k] = v
    return validate_cfg(cfg)

def state_path(cfg):
    return os.path.join(HERE, "state_dry.json" if cfg["dry_run"] else "state_testnet.json" if cfg.get("testnet") else "state.json")

def journal_path(cfg):
    return os.path.join(HERE, "journal_dry.csv" if cfg["dry_run"] else "journal_testnet.csv" if cfg.get("testnet") else "journal.csv")

def new_state():
    return {"created": now_kst().isoformat(), "proposals": {}, "order": [], "tg_offset": 0, "slots_done": [],
            "excl": {"t": 0, "tags": [], "delist": []}, "last_hypo_ms": 0,
            "feed_since": "", "feed_seen": [], "feed_log": [], "bad_sig": 0}

def load_state(cfg):
    st = load_json(state_path(cfg), None) or new_state()
    for k, v in new_state().items():
        st.setdefault(k, v)
    return st

def floor_step(x, step):
    if step <= 0:
        return x
    return round(math.floor(x / step + 1e-9) * step, 12)

def ceil_step(x, step):
    if step <= 0:
        return x
    return round(math.ceil(x / step - 1e-9) * step, 12)

def fmt_num(x, step):
    if step <= 0:
        return f"{x:.8f}".rstrip("0").rstrip(".")
    dec = max(0, -int(math.floor(math.log10(step) + 1e-9)))
    return f"{x:.{dec}f}"

def fp(k):
    return hashlib.sha256(str(k).encode()).hexdigest()[:12] if k else ""

class Lock:
    """Exclusive file lock (state file is only written while holding it)."""
    def __init__(self, wait, name=".lock"):
        self.wait, self.name, self.f = wait, name, None
    def __enter__(self):
        self.f = open(os.path.join(HERE, self.name), "w")
        t0 = time.time()
        while True:
            try:
                fcntl.flock(self.f, fcntl.LOCK_EX | fcntl.LOCK_NB); return True
            except BlockingIOError:
                if time.time() - t0 >= self.wait:
                    return False
                time.sleep(0.5)
    def __exit__(self, *a):
        try:
            fcntl.flock(self.f, fcntl.LOCK_UN); self.f.close()
        except Exception:
            pass

# ---------------------------------------------------------------- HTTP






# ---------------------------------------------------------------- market data (patched in selftest)
# ================================================================ Binance USDT-M futures core
# (same code in s7bot_futures.py and scalpbot_futures.py; patched with a fake exchange in selftest)
LIVE_BASE = "https://fapi.binance.com"
TESTNET_BASE = "https://testnet.binancefuture.com"
SPOT_BASE = "https://api.binance.com"          # only for /sapi/v1/account/apiRestrictions (key permission check)
ALLOWED_MODES = ("ISOLATED",)

def fbase(cfg):
    return TESTNET_BASE if cfg.get("testnet") else (cfg.get("trade_base") or LIVE_BASE)

class HttpError(Exception):
    def __init__(self, code, body):
        super().__init__(f"HTTP {code}: {str(body)[:300]}")
        self.code, self.body = code, str(body)
        try:
            self.api_code = int(json.loads(self.body).get("code"))
        except Exception:
            self.api_code = None

class ModeError(RuntimeError):
    """Account / symbol is not one-way + single-asset + ISOLATED + expected leverage -> the bot refuses to trade."""

def http(method, url, headers=None, timeout=20):
    req = urllib.request.Request(url, method=method, headers=headers or {})
    req.add_header("User-Agent", f"{BOT_ID}/{VERSION}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        raise HttpError(e.code, e.read().decode(errors="replace"))

def pub(cfg, path, params=None):
    q = ("?" + urllib.parse.urlencode(params)) if params else ""
    last = None
    for attempt in range(3):
        try:
            return http("GET", fbase(cfg) + path + q)
        except HttpError as e:
            last = e
            if e.code in (451, 403):
                break
            if e.code == 429 or e.code >= 500:
                time.sleep(2 * (attempt + 1)); continue
            raise
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            last = e; time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"Binance 선물 시세 조회 실패: {last}")

def sign(secret, query):
    return hmac.new(secret.encode(), query.encode(), hashlib.sha256).hexdigest()

_time_offset = None
def server_offset(cfg, refresh=False):
    """ms to add to the local clock (Binance futures server time, measured at the midpoint of the request)."""
    global _time_offset
    if _time_offset is None or refresh:
        t0 = time.time() * 1000
        stime = http("GET", fbase(cfg) + "/fapi/v1/time")["serverTime"]
        t1 = time.time() * 1000
        _time_offset = int(stime - (t0 + t1) / 2)
    return _time_offset

def signed(cfg, method, path, params=None, base=None):
    """Signed request. On -1021 (timestamp outside recvWindow) re-sync the clock once and retry (the request was rejected,
    so a retry can never double an order)."""
    if not cfg.get("api_key") or not cfg.get("api_secret"):
        raise RuntimeError("API 키가 없어요 (set-keys 또는 .env 로 넣으세요).")
    for attempt in (0, 1):
        p = dict(params or {})
        p["recvWindow"] = int(cfg.get("recv_window", 5000))
        p["timestamp"] = int(time.time() * 1000) + server_offset(cfg, refresh=attempt > 0)
        q = urllib.parse.urlencode(p)
        q += "&signature=" + sign(cfg["api_secret"], q)
        try:
            return http(method, (base or fbase(cfg)) + path + "?" + q, headers={"X-MBX-APIKEY": cfg["api_key"]})
        except HttpError as e:
            if e.api_code == -1021 and attempt == 0:
                log("서버 시간 차이 오류(-1021) → 바이낸스 시간에 다시 맞추고 한 번 더 시도해요")
                continue
            raise

# ---------------------------------------------------------------- symbol rules (tickSize / stepSize / minNotional)
_xinfo = {}
def exchange_info(cfg):
    if not _xinfo or time.time() - _xinfo["t"] > 3600:
        d = pub(cfg, "/fapi/v1/exchangeInfo")
        _xinfo.clear(); _xinfo.update(t=time.time(), syms={s["symbol"]: s for s in d.get("symbols", [])})
    return _xinfo["syms"]

def parse_ffilters(s):
    f = {x["filterType"]: x for x in s.get("filters", [])}
    lot, mlot = f.get("LOT_SIZE", {}), f.get("MARKET_LOT_SIZE", {})
    step = float(lot.get("stepSize", 0) or 0)
    return {"symbol": s.get("symbol"), "status": s.get("status"), "base": s.get("baseAsset"), "quote": s.get("quoteAsset"),
            "contract": s.get("contractType"), "tick": float(f.get("PRICE_FILTER", {}).get("tickSize", 0) or 0),
            "step": max(step, float(mlot.get("stepSize", 0) or 0)),       # one step valid for LIMIT and MARKET
            "min_qty": max(float(lot.get("minQty", 0) or 0), float(mlot.get("minQty", 0) or 0)),
            "max_mkt_qty": float(mlot.get("maxQty", 0) or 0) or 1e18,
            "min_notional": float(f.get("MIN_NOTIONAL", {}).get("notional", 5) or 5),
            "tags": [t for t in (s.get("underlyingSubType") or []) if t], "types": s.get("orderTypes", [])}

def sym_filters(cfg, sym):
    s = exchange_info(cfg).get(sym)
    if not s:
        raise RuntimeError(f"{sym} 은 바이낸스 USDT-M 선물에 없어요")
    return parse_ffilters(s)

def tradable(f):
    return f["status"] == "TRADING" and f["contract"] == "PERPETUAL" and f["quote"] == "USDT"

# ---------------------------------------------------------------- public market data
def price(cfg, sym):
    return float(pub(cfg, "/fapi/v1/ticker/price", {"symbol": sym})["price"])

def book(cfg, sym):
    r = pub(cfg, "/fapi/v1/ticker/bookTicker", {"symbol": sym})
    return float(r["bidPrice"]), float(r["askPrice"])

def funding_rate(cfg, sym):
    """Current (next settlement) funding rate per 8h, e.g. 0.0001 = 0.01%. Positive: longs pay shorts."""
    return float(pub(cfg, "/fapi/v1/premiumIndex", {"symbol": sym})["lastFundingRate"])

def funding_rates_between(cfg, sym, start_ms, end_ms):
    rows = pub(cfg, "/fapi/v1/fundingRate", {"symbol": sym, "startTime": int(start_ms), "endTime": int(end_ms), "limit": 1000})
    return [float(r["fundingRate"]) for r in rows]

def est_funding(cfg, sym, notional, start_ms, end_ms, direction=1):
    """Dry-run estimate of funding received (+) / paid (-) by a position of `notional` USDT (direction 1 = long)."""
    try:
        return round(-direction * notional * sum(funding_rates_between(cfg, sym, start_ms, end_ms)), 6)
    except Exception as e:
        log(f"펀딩비 추정 실패 {sym}: {type(e).__name__}")
        return 0.0

# ---------------------------------------------------------------- account mode: one-way + single-asset + ISOLATED + leverage
def check_account_mode(cfg):
    """Account-wide settings. Never changed automatically (only by the 'prepare' command)."""
    d = signed(cfg, "GET", "/fapi/v1/positionSide/dual")
    if d.get("dualSidePosition") in (True, "true"):
        raise ModeError("포지션 모드가 헤지(양방향)예요. 단방향(One-way)만 지원해요 → 'prepare' 명령 또는 앱 설정에서 바꿔 주세요.")
    m = signed(cfg, "GET", "/fapi/v1/multiAssetsMargin")
    if m.get("multiAssetsMargin") in (True, "true"):
        raise ModeError("멀티에셋 모드가 켜져 있어요 (격리 마진 불가). 단일자산 모드로 바꿔 주세요.")

def symbol_config(cfg, sym):
    """(marginType 'ISOLATED'/'CROSSED', leverage int) as the exchange reports it."""
    try:
        r = signed(cfg, "GET", "/fapi/v1/symbolConfig", {"symbol": sym})
        r = r[0] if isinstance(r, list) else r
        mt, lev = r.get("marginType"), r.get("leverage")
    except HttpError as e:
        if e.code != 404:
            raise
        r = [x for x in signed(cfg, "GET", "/fapi/v2/positionRisk", {"symbol": sym}) if x.get("symbol") == sym][0]
        mt, lev = r.get("marginType"), r.get("leverage")
    mt = str(mt or "").upper()
    return ("ISOLATED" if mt == "ISOLATED" else ("CROSSED" if mt.startswith("CROSS") else mt)), int(float(lev or 0))

def ensure_trade_mode(cfg, sym, lev):
    """Before EVERY entry: set ISOLATED + leverage for this symbol, then read both back. Any mismatch -> ModeError (no order)."""
    check_account_mode(cfg)
    try:
        signed(cfg, "POST", "/fapi/v1/marginType", {"symbol": sym, "marginType": "ISOLATED"})
    except HttpError as e:
        if e.api_code != -4046:          # -4046 = already ISOLATED
            log(f"{sym} 격리 마진 설정 응답: {e.body[:150]}")
    try:
        r = signed(cfg, "POST", "/fapi/v1/leverage", {"symbol": sym, "leverage": int(lev)})
    except HttpError as e:
        raise ModeError(f"{sym} 레버리지 {lev}배 설정 실패: {e.body[:150]}")
    if int(float(r.get("leverage", 0))) != int(lev):
        raise ModeError(f"{sym} 레버리지가 {r.get('leverage')}배로 응답했어요 ({lev}배 아님)")
    mt, got = symbol_config(cfg, sym)
    if mt != "ISOLATED" or got != int(lev):
        raise ModeError(f"{sym} 확인 결과 {mt} / {got}배 → 격리 {lev}배가 아니라서 주문 안 해요")
    return True

def position_info(cfg, sym):
    """{'amt': signed qty (one-way: + long, - short), 'entry': .., 'liq': .., 'mark': ..} summed for the symbol."""
    rows = None
    for path in ("/fapi/v3/positionRisk", "/fapi/v2/positionRisk"):
        try:
            rows = signed(cfg, "GET", path, {"symbol": sym}); break
        except HttpError as e:
            if e.code == 404 and "v3" in path:
                continue
            raise
    rows = [r for r in rows or [] if r.get("symbol") == sym]
    amt = sum(float(r.get("positionAmt", 0) or 0) for r in rows)
    r0 = rows[0] if rows else {}
    return {"amt": amt, "entry": float(r0.get("entryPrice", 0) or 0), "liq": float(r0.get("liquidationPrice", 0) or 0),
            "mark": float(r0.get("markPrice", 0) or 0)}

def usdt_available(cfg):
    for path in ("/fapi/v3/balance", "/fapi/v2/balance"):
        try:
            rows = signed(cfg, "GET", path); break
        except HttpError as e:
            if e.code == 404 and "v3" in path:
                continue
            raise
    for b in rows:
        if b.get("asset") == "USDT":
            return float(b.get("availableBalance", b.get("balance", 0)) or 0)
    return 0.0

# ---------------------------------------------------------------- account snapshot for botboard (1.1.2)
# The whole USDT-M futures wallet (shared by S7F + 단타F). Botboard never reads API keys, so the bot writes what the
# Binance app shows into account_snapshot.json (every <= 5 min) + account_history.csv (5-min rows, ~60 days).
# Net deposits/transfers (income type TRANSFER, checked hourly or right after a wallet jump) are kept separately so
# P&L = equity change - net transfers. Read-only GETs; any error is logged once and never breaks the tick.
DAY_MS = 86_400_000
SNAP_EVERY_MS = 5 * 60_000
SNAP_TRANSFER_EVERY_MS = 60 * 60_000
SNAP_KEEP_DAYS = 60
SNAP_FILE = "account_snapshot.json"
SNAP_HIST = "account_history.csv"
SNAP_COLS = ["time_ms", "time_kst", "wallet_balance", "unrealized_pnl", "margin_balance", "available_balance", "net_transfers"]

def snap_paths():
    return os.path.join(HERE, SNAP_FILE), os.path.join(HERE, SNAP_HIST)

def account_totals(cfg):
    for path in ("/fapi/v3/account", "/fapi/v2/account"):
        try:
            a = signed(cfg, "GET", path); break
        except HttpError as e:
            if e.code == 404 and "v3" in path:
                continue
            raise
    f = lambda k: round(float(a.get(k, 0) or 0), 8)
    return {"wallet_balance": f("totalWalletBalance"), "unrealized_pnl": f("totalUnrealizedProfit"),
            "margin_balance": f("totalMarginBalance"), "available_balance": f("availableBalance")}

def fetch_transfers(cfg, start_ms, end_ms):
    """TRANSFER income rows (USDT, + into futures / - out) in [start, end], paged in 7-day windows."""
    out, s = [], int(start_ms)
    while s <= end_ms:
        e = min(end_ms, s + 7 * DAY_MS - 1)
        rows = signed(cfg, "GET", "/fapi/v1/income", {"incomeType": "TRANSFER", "startTime": s, "endTime": e, "limit": 1000})
        out += [r for r in rows if r.get("asset", "USDT") == "USDT"]
        s = (max(int(r["time"]) for r in rows) + 1) if len(rows) >= 1000 else e + 1
    return out

def _hist_append(path, row, now, snap):
    new = not os.path.exists(path)
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(SNAP_COLS)
        w.writerow([row[k] for k in SNAP_COLS])
    if now - int(snap.get("hist_trim_ms") or 0) >= DAY_MS:      # trim to ~60 days, once a day
        cut = now - SNAP_KEEP_DAYS * DAY_MS
        with open(path, encoding="utf-8") as f:
            rows = list(csv.reader(f))
        body = [r for r in rows[1:] if r and r[0].isdigit() and int(r[0]) >= cut]
        if len(body) < len(rows) - 1:
            tmp = path + ".tmp"
            with open(tmp, "w", newline="", encoding="utf-8") as f:
                w = csv.writer(f); w.writerow(SNAP_COLS); w.writerows(body)
            os.replace(tmp, path)
        snap["hist_trim_ms"] = now

def account_snapshot(cfg, force=False, now=None):
    """Write account_snapshot.json + one history row if the last one is >= 5 min old. Returns the snapshot or None.
    Never raises (logs the first occurrence of each error, then at most every 6 h)."""
    jp, hp = snap_paths()
    snap = load_json(jp, None) or {}
    now = int(now or now_ms())
    try:
        if cfg.get("testnet") or not cfg.get("api_key") or not cfg.get("api_secret"):
            return None
        if not force and now - int(snap.get("time_ms") or 0) < SNAP_EVERY_MS - 15_000:
            return None
        tot = account_totals(cfg)
        tr = snap.get("transfers") or {}
        tr.setdefault("since_ms", now); tr.setdefault("net", 0.0); tr.setdefault("checked_ms", 0); tr.setdefault("seen", [])
        tr.setdefault("recent", [])
        jump = abs(tot["wallet_balance"] - float(snap.get("wallet_balance") or tot["wallet_balance"])) > max(1.0, 0.02 * tot["wallet_balance"])
        if force or jump or now - int(tr["checked_ms"]) >= SNAP_TRANSFER_EVERY_MS:
            start = max(int(tr["since_ms"]), int(tr["checked_ms"]) - 10 * 60_000)    # small overlap; dedup by id
            for r in fetch_transfers(cfg, start, now):
                rid = f'{r.get("tranId") or ""}:{r.get("time")}:{r.get("income")}'
                if rid in tr["seen"]:
                    continue
                amt = round(float(r.get("income", 0) or 0), 8)
                tr["seen"].append(rid); tr["net"] = round(float(tr["net"]) + amt, 8)
                tr["recent"].append({"time_ms": int(r.get("time") or now), "amount": amt})
            tr["seen"] = tr["seen"][-500:]; tr["recent"] = tr["recent"][-50:]; tr["checked_ms"] = now
        snap.update(tot)
        snap.update({"v": 1, "bot": BOT_ID, "version": VERSION, "time_ms": now, "time_kst": iso(now),
                     "scope": "USDT-M futures wallet (S7F + scalpF share it)", "transfers": tr,
                     "history_file": SNAP_HIST, "error": None})
        _hist_append(hp, dict(tot, time_ms=now, time_kst=iso(now), net_transfers=tr["net"]), now, snap)
        save_json(jp, snap)
        return snap
    except Exception as e:
        msg = f"{type(e).__name__}: {str(e)[:160]}"
        try:
            if msg != snap.get("error") or now - int(snap.get("error_logged_ms") or 0) > 6 * 3600_000:
                log(f"계좌 스냅샷 실패 (거래에는 영향 없음): {msg}")
                snap["error_logged_ms"] = now
            snap["error"] = msg; snap["error_ms"] = now
            save_json(jp, snap)
        except Exception:
            pass
        return None

# ---------------------------------------------------------------- income ledger (funding + commission + realized P&L)
# Binance USDT-M income history (/fapi/v1/income, signed GET, read-only) cached in income_ledger.csv (+ income_sync.json)
# so botboard and the `income` command never hit the API themselves. Synced at most every 15 min from tick (and on
# `income`), in 7-day windows with a 2-hour overlap; rows are deduplicated by (type, tranId, symbol, time, amount).
# Amounts keep Binance's sign: COMMISSION is negative, FUNDING_FEE + received / - paid, REALIZED_PNL is before fees.
# Non-USDT assets (BNB fee discount) are converted at the current futures price; stablecoins at 1.
INCOME_FILE = "income_ledger.csv"
INCOME_STATE = "income_sync.json"
INCOME_COLS = ["time_ms", "time_kst", "symbol", "income_type", "income", "asset", "income_usdt", "tran_id", "trade_id", "info", "key"]
INCOME_EVERY_MS = 15 * 60_000
INCOME_OVERLAP_MS = 2 * 3_600_000
INCOME_BACKFILL_DAYS = 30
INCOME_MAX_DAYS = 90                      # Binance keeps about 3 months of income history
INCOME_STABLE = ("USDT", "USDC", "FDUSD", "BFUSD")
INCOME_NON_PNL = ("TRANSFER", "INTERNAL_TRANSFER", "CROSS_COLLATERAL_TRANSFER", "STRATEGY_UMFUTURES_TRANSFER",
                  "COIN_SWAP_DEPOSIT", "COIN_SWAP_WITHDRAW", "AUTO_EXCHANGE")
INCOME_CAT = {"REALIZED_PNL": "realized", "COMMISSION": "commission", "FUNDING_FEE": "funding"}

def income_paths():
    return os.path.join(HERE, INCOME_FILE), os.path.join(HERE, INCOME_STATE)

def _inc_iso(ms):
    return datetime.fromtimestamp(int(ms) / 1000, KST).strftime("%Y-%m-%dT%H:%M:%S") if ms else ""

def income_key(r):
    """Same key for an API row and for a ledger CSV row."""
    if r.get("key"):
        return r["key"]
    return "{}:{}:{}:{}:{}".format(r.get("incomeType") or r.get("income_type") or "", r.get("tranId") or r.get("tran_id") or "",
                                   r.get("symbol") or "", r.get("time") or r.get("time_ms") or "", r.get("income") or "")

def fetch_income(cfg, start_ms, end_ms, income_type=None):
    """All income rows in [start, end] (every type unless income_type), 7-day windows, 1000 per page."""
    out, s, end_ms = [], int(start_ms), int(end_ms)
    while s <= end_ms:
        e = min(end_ms, s + 7 * 86_400_000 - 1)
        p = {"startTime": s, "endTime": e, "limit": 1000}
        if income_type:
            p["incomeType"] = income_type
        rows = signed(cfg, "GET", "/fapi/v1/income", p) or []
        out += rows
        if len(rows) >= 1000:
            mx = max(int(r["time"]) for r in rows)
            s = mx if mx > s else s + 1          # same-ms rows come again -> dedup by key
        else:
            s = e + 1
    return out

def read_income(path=None):
    """Ledger rows as dicts (time_ms int, income_usdt float). Missing file -> []."""
    path = path or income_paths()[0]
    out = []
    try:
        with open(path, encoding="utf-8", newline="") as f:
            for r in csv.DictReader(f):
                try:
                    r["time_ms"] = int(r["time_ms"]); r["income_usdt"] = float(r.get("income_usdt") or 0)
                except (TypeError, ValueError, KeyError):
                    continue
                out.append(r)
    except OSError:
        pass
    return out

class _IncomeLock:
    def __init__(self, wait=20):
        self.wait = wait; self.f = None
    def __enter__(self):
        self.f = open(os.path.join(HERE, ".income.lock"), "w")
        t_end = time.time() + self.wait
        while True:
            try:
                fcntl.flock(self.f, fcntl.LOCK_EX | fcntl.LOCK_NB); return True
            except OSError:
                if time.time() >= t_end:
                    return False
                time.sleep(0.5)
    def __exit__(self, *a):
        try:
            fcntl.flock(self.f, fcntl.LOCK_UN); self.f.close()
        except Exception:
            pass

def income_sync(cfg, force=False, now=None, backfill_days=None, keep=None, raise_errors=False, fetch=None):
    """Append new income rows to income_ledger.csv. Throttled to INCOME_EVERY_MS unless force. Returns a small summary
    dict, or None when skipped. Never raises unless raise_errors (errors are logged once, then at most every 6 h)."""
    lp, sp = income_paths()
    st = load_json(sp, None) or {}
    now = int(now or now_ms())
    fetch = fetch or fetch_income
    try:
        if cfg.get("testnet") or not cfg.get("api_key") or not cfg.get("api_secret"):
            return None
        if not force and now - int(st.get("checked_ms") or 0) < INCOME_EVERY_MS - 15_000:
            return None
        with _IncomeLock() as ok:
            if not ok:
                return None
            days = min(INCOME_MAX_DAYS, int(backfill_days or INCOME_BACKFILL_DAYS))
            if st.get("cursor_ms") and not backfill_days:
                start = int(st["cursor_ms"]) - INCOME_OVERLAP_MS
            else:
                start = now - days * 86_400_000
            rows = fetch(cfg, start, now)
            if keep:
                rows = [r for r in rows if keep(r.get("symbol") or "")]
            seen = {income_key(r) for r in read_income(lp)}
            new = []
            for r in sorted(rows, key=lambda x: int(x.get("time") or 0)):
                k = income_key(r)
                if k in seen:
                    continue
                seen.add(k); new.append((k, r))
            rate = {a: 1.0 for a in INCOME_STABLE}
            for a in sorted({(r.get("asset") or "USDT") for _, r in new} - set(rate)):
                try:
                    rate[a] = price(cfg, a + "USDT")
                except Exception:
                    rate[a] = None
            if new:
                fresh = not os.path.exists(lp)
                with open(lp, "a", newline="", encoding="utf-8") as f:
                    w = csv.writer(f)
                    if fresh:
                        w.writerow(INCOME_COLS)
                    for k, r in new:
                        a = r.get("asset") or "USDT"; amt = float(r.get("income") or 0)
                        usd = round(amt * rate[a], 8) if rate.get(a) is not None else ""
                        w.writerow([int(r.get("time") or 0), _inc_iso(r.get("time")), r.get("symbol") or "", r.get("incomeType") or "",
                                    r.get("income") or "0", a, usd, r.get("tranId") or "", r.get("tradeId") or "",
                                    str(r.get("info") or "")[:40], k])
            first = min(int(st.get("first_ms") or start), start)
            st.update({"v": 1, "bot": BOT_ID, "version": VERSION, "checked_ms": now, "checked_kst": _inc_iso(now),
                       "cursor_ms": now, "first_ms": first, "first_kst": _inc_iso(first), "added": len(new),
                       "rows": len(seen), "file": INCOME_FILE, "error": None,
                       "unconverted": sorted(a for a, v in rate.items() if v is None)})
            save_json(sp, st)
            return {"added": len(new), "fetched": len(rows), "start_ms": start, "rows": len(seen)}
    except Exception as e:
        if raise_errors:
            raise
        msg = f"{type(e).__name__}: {str(e)[:160]}"
        try:
            if msg != st.get("error") or now - int(st.get("error_logged_ms") or 0) > 6 * 3600_000:
                log(f"수수료·펀딩 기록(income) 동기화 실패 (거래에는 영향 없음): {msg}")
                st["error_logged_ms"] = now
            st["error"] = msg; st["error_ms"] = now; st["checked_ms"] = now
            save_json(sp, st)
        except Exception:
            pass
        return None

def income_bucket():
    return {"realized": 0.0, "commission": 0.0, "funding": 0.0, "etc": 0.0, "net": 0.0, "n": 0}

def income_add(b, r):
    t = r.get("income_type") or ""
    if t in INCOME_NON_PNL:
        return False
    v = float(r.get("income_usdt") or 0)
    b[INCOME_CAT.get(t, "etc")] += v; b["net"] += v; b["n"] += 1
    return True

def income_round(b):
    return {k: (round(v, 4) if isinstance(v, float) else v) for k, v in b.items()}

def income_totals(rows, attr, start_ms=0, end_ms=None):
    """{owner: bucket} for rows in [start, end). attr(row) -> owner ('s7f' / 'scalpf' / 'other' / 'overlap' / 'account')."""
    out = {}
    for r in rows:
        if r["time_ms"] < start_ms or (end_ms is not None and r["time_ms"] >= end_ms):
            continue
        b = out.setdefault(attr(r), income_bucket())
        income_add(b, r)
    return {k: income_round(v) for k, v in out.items() if v["n"]}

def kst_day_start(ms):
    d = datetime.fromtimestamp(int(ms) / 1000, KST)
    return int(d.replace(hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000)

INCOME_LABELS = {"s7f": "스윙", "scalpf": "단타", "other": "기타(수동 등)", "overlap": "겹침(확인)", "account": "계좌"}

def income_report(rows, attr, now=None, days=7, weeks=4, owners=None, sync=None):
    """Text table: daily (KST days) and weekly (Mon-Sun, KST) realized / commission / funding / net per owner."""
    now = int(now or now_ms())
    owners = owners or ["s7f", "scalpf", "other", "overlap"]
    def fm(v):
        return ("+" if v > 0 else "-" if v < 0 else " ") + "$" + f"{abs(v):.4f}"
    def block(title, spans):
        out = [title, f"  {'기간':<11} {'봇':<12} {'실현(수수료 전)':>15} {'수수료':>11} {'펀딩':>11} {'순손익':>11}  건수"]
        for label, a, b in spans:
            tot = income_totals(rows, attr, a, b); allb = income_bucket(); shown = False
            for o in owners:
                x = tot.get(o)
                if not x:
                    continue
                shown = True
                for k in ("realized", "commission", "funding", "etc", "net", "n"):
                    allb[k] += x[k]
                out.append(f"  {label:<11} {INCOME_LABELS.get(o, o):<12} {fm(x['realized']):>15} {fm(x['commission']):>11} "
                           f"{fm(x['funding']):>11} {fm(x['net']):>11}  {x['n']}")
            if not shown:
                out.append(f"  {label:<11} (기록 없음)")
            elif len([o for o in owners if tot.get(o)]) > 1:
                out.append(f"  {label:<11} {'합계':<12} {fm(allb['realized']):>15} {fm(allb['commission']):>11} "
                           f"{fm(allb['funding']):>11} {fm(allb['net']):>11}  {allb['n']}")
        return out
    d0 = kst_day_start(now)
    dspans = [(datetime.fromtimestamp((d0 - i * 86_400_000) / 1000, KST).strftime("%m/%d(") + "월화수목금토일"[datetime.fromtimestamp((d0 - i * 86_400_000) / 1000, KST).weekday()] + ")", d0 - i * 86_400_000,
               d0 - (i - 1) * 86_400_000) for i in range(days - 1, -1, -1)]
    w0 = d0 - datetime.fromtimestamp(d0 / 1000, KST).weekday() * 86_400_000
    wspans = [(datetime.fromtimestamp((w0 - i * 7 * 86_400_000) / 1000, KST).strftime("%m/%d~"), w0 - i * 7 * 86_400_000,
               w0 - (i - 1) * 7 * 86_400_000) for i in range(weeks - 1, -1, -1)]
    lines = ["거래소 기준 손익 (바이낸스 income 기록 · 한국시간 · 순손익 = 실현 + 수수료 + 펀딩 + 기타)"]
    if sync:
        lines.append(f"  기록: {INCOME_FILE} · 마지막 동기화 {str(sync.get('checked_kst') or '-').replace('T', ' ')} KST"
                     f" · 기록 시작 {str(sync.get('first_kst') or '-')[:10]}" + (f" · ⚠️ 최근 오류 {sync['error']}" if sync.get("error") else ""))
    lines += block(f"[일별 최근 {days}일]", dspans) + block(f"[주별 최근 {weeks}주 (월요일 시작)]", wspans)
    tot = income_totals(rows, attr)
    lines.append("[기록 전체]")
    for o in owners:
        x = tot.get(o)
        if x:
            lines.append(f"  {INCOME_LABELS.get(o, o):<12} 실현 {fm(x['realized'])} · 수수료 {fm(x['commission'])} · 펀딩 {fm(x['funding'])}"
                         + (f" · 기타 {fm(x['etc'])}" if x["etc"] else "") + f" → 순손익 {fm(x['net'])} ({x['n']}건)")
    if tot.get("overlap"):
        lines.append("  ⚠️ 겹침: 스윙 코인인데 단타 거래 시간대에도 걸린 기록이 있어요 (원래는 단타가 스윙 코인을 제외해요).")
    return "\n".join(lines)

def swing_coins(cfg):
    """Coins of the swing FUTURES bot (other_bot_dirs ending in _futures): config coins + sleeves in its state files."""
    out = set()
    for d in cfg.get("other_bot_dirs", []):
        d = os.path.expanduser(d)
        if not os.path.basename(d.rstrip("/")).endswith("_futures") or os.path.abspath(d) == HERE:
            continue
        c = load_json(os.path.join(d, "config.json"), {})
        out |= {x for x in c.get("coins", []) if isinstance(x, str) and x.isalnum() and x.lower() != "auto"}
        for sf in ("state.json", "state_dry.json"):
            out |= set(((load_json(os.path.join(d, sf), {}) or {}).get("sleeves") or {}).keys())
    return out

def income_windows(st, now=None, pad_before=60_000, pad_after=15 * 60_000):
    """{symbol: [(start, end), ...]} for every real (non-dry) scalp trade: placed - 1 min .. exit + 15 min (open -> now)."""
    now = int(now or now_ms()); out = {}
    for p in (st.get("proposals") or {}).values():
        t = p.get("trade") or {}
        if not t or t.get("mode") == "dry" or not t.get("placed_ms") or not p.get("symbol"):
            continue
        if t.get("status") == "cancelled" and not t.get("filled_ms"):
            continue
        end = int(t["exit_ms"]) + pad_after if t.get("exit_ms") else now
        out.setdefault(p["symbol"], []).append((int(t["placed_ms"]) - pad_before, end))
    return out

def income_attr(swing, windows):
    """Owner of one income row. Both bots share ONE futures wallet, so: swing coins -> 's7f'; a symbol inside a scalp
    trade window -> 'scalpf'; both -> 'overlap' (flagged, should not happen: scalp excludes swing coins); other symbols
    -> 'other' (manual trades etc.); no symbol -> 'account'."""
    def f(r):
        sym = r.get("symbol") or ""
        if not sym:
            return "account"
        base = sym[:-4] if sym.endswith("USDT") else sym
        sw = base in swing
        sc = any(a <= r["time_ms"] <= b for a, b in windows.get(sym, ()))
        return "overlap" if (sw and sc) else "s7f" if sw else "scalpf" if sc else "other"
    return f

def cmd_income(cfg, args):
    """income [days] [--no-sync] [--backfill N]: sync the ledger (account-wide, this bot's key) and print totals."""
    days, sync, bf = 7, True, None
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--no-sync":
            sync = False
        elif a == "--backfill" and i + 1 < len(args):
            bf = int(args[i + 1]); i += 1
        elif a.isdigit():
            days = max(1, min(90, int(a)))
        i += 1
    if sync:
        try:
            r = income_sync(cfg, force=True, backfill_days=bf, raise_errors=True)
            print("동기화: " + (f"새 기록 {r['added']}건 (조회 {r['fetched']}건, {_inc_iso(r['start_ms'])[:16].replace('T', ' ')} KST 부터)"
                               if r else "건너뜀 (API 키 없음/테스트넷)"))
        except Exception as e:
            print(f"❌ 동기화 실패: {type(e).__name__}: {str(e)[:200]} (저장된 기록으로 계산해요)")
    st = load_state(cfg)
    rows = read_income()
    attr = income_attr(swing_coins(cfg), income_windows(st))
    print(income_report(rows, attr, days=days, weeks=max(4, (days + 6) // 7), sync=load_json(income_paths()[1], None)))
    print("  * 스윙=스윙 코인 기록, 단타=단타 거래 시간대(주문~종료+15분) 기록, 기타=그 밖의 코인(앱에서 직접 한 거래 등).")

# ---------------------------------------------------------------- orders
def qstr(f, q):
    return fmt_num(q, f["step"])

def pstr(f, p):
    return fmt_num(p, f["tick"])

def place_limit(cfg, f, side, qty, px, cid, reduce_only=False, post_only=True, taker_fallback=True):
    """LIMIT. post_only -> GTX (maker fee only). If Binance rejects it because it would trade immediately (-5022 or EXPIRED),
    fall back to a normal GTC limit (may pay taker fee) when taker_fallback, else return (None, 'rejected')."""
    prm = {"symbol": f["symbol"], "side": side, "type": "LIMIT", "timeInForce": "GTX" if post_only else "GTC",
           "quantity": qstr(f, qty), "price": pstr(f, px), "newClientOrderId": cid, "newOrderRespType": "RESULT"}
    if reduce_only:
        prm["reduceOnly"] = "true"
    if post_only:
        try:
            r = signed(cfg, "POST", "/fapi/v1/order", prm)
            if r.get("status") != "EXPIRED":
                return r, "maker"
        except HttpError as e:
            if e.api_code != -5022:
                raise
        if not taker_fallback:
            return None, "rejected"
        prm = dict(prm, timeInForce="GTC", newClientOrderId=(cid + "g")[:36])
    return signed(cfg, "POST", "/fapi/v1/order", prm), "gtc"

def place_market(cfg, f, side, qty, cid, reduce_only=True):
    prm = {"symbol": f["symbol"], "side": side, "type": "MARKET", "quantity": qstr(f, qty),
           "newClientOrderId": cid, "newOrderRespType": "RESULT"}
    if reduce_only:
        prm["reduceOnly"] = "true"
    return signed(cfg, "POST", "/fapi/v1/order", prm)

def get_order(cfg, sym, cid=None, oid=None):
    p = {"symbol": sym}
    p.update({"origClientOrderId": cid} if cid else {"orderId": oid})
    return signed(cfg, "GET", "/fapi/v1/order", p)

def cancel_order(cfg, sym, cid=None, oid=None):
    """Cancel; 'already gone' (-2011 / -2013) is not an error. Returns the final order."""
    p = {"symbol": sym}
    p.update({"origClientOrderId": cid} if cid else {"orderId": oid})
    try:
        signed(cfg, "DELETE", "/fapi/v1/order", p)
    except HttpError as e:
        if e.api_code not in (-2011, -2013):
            raise
    return get_order(cfg, sym, cid, oid)

def place_stop(cfg, f, side, qty, trigger, cid):
    """Exchange-side STOP_MARKET reduceOnly (works even if the server is down).
    Binance moved conditional orders to the Algo service (POST /fapi/v1/algoOrder, 2025-12); the old /fapi/v1/order
    path is used only if the algo endpoint does not exist (404, e.g. an outdated testnet)."""
    prm = {"algoType": "CONDITIONAL", "symbol": f["symbol"], "side": side, "type": "STOP_MARKET", "quantity": qstr(f, qty),
           "triggerPrice": pstr(f, trigger), "reduceOnly": "true", "workingType": cfg.get("stop_working_type", "CONTRACT_PRICE"),
           "priceProtect": "true" if cfg.get("stop_price_protect") else "false", "clientAlgoId": cid}
    try:
        r = signed(cfg, "POST", "/fapi/v1/algoOrder", prm)
        return {"kind": "algo", "id": r.get("algoId"), "cid": cid, "trigger": float(prm["triggerPrice"]), "qty": float(prm["quantity"])}
    except HttpError as e:
        if e.code != 404:
            raise
    old = {"symbol": f["symbol"], "side": side, "type": "STOP_MARKET", "quantity": prm["quantity"], "stopPrice": prm["triggerPrice"],
           "reduceOnly": "true", "workingType": prm["workingType"], "priceProtect": prm["priceProtect"].upper(),
           "newClientOrderId": cid, "newOrderRespType": "RESULT"}
    r = signed(cfg, "POST", "/fapi/v1/order", old)
    return {"kind": "legacy", "id": r.get("orderId"), "cid": cid, "trigger": float(prm["triggerPrice"]), "qty": float(prm["quantity"])}

def stop_state(cfg, sym, stop):
    """('open' | 'triggered' | 'gone', actual market order id or None)."""
    if stop["kind"] == "algo":
        r = signed(cfg, "GET", "/fapi/v1/algoOrder", {"algoId": stop["id"]})
        s = str(r.get("algoStatus", "")).upper()
        aid = r.get("actualOrderId") or None
        stop["last_status"] = s
        if aid or s in ("TRIGGERED", "FINISHED"):         # actualOrderId is "" until the trigger, then the market order id
            return "triggered", aid
        if s in ("NEW", "TRIGGERING", ""):
            return "open", None
        return "gone", aid
    o = get_order(cfg, sym, oid=stop["id"])
    if o["status"] in ("NEW", "PARTIALLY_FILLED"):
        return "open", None
    if o["status"] == "FILLED" or float(o.get("executedQty", 0) or 0) > 0:
        return "triggered", o["orderId"]
    return "gone", None

def cancel_stop(cfg, sym, stop):
    if not stop:
        return
    try:
        if stop["kind"] == "algo":
            signed(cfg, "DELETE", "/fapi/v1/algoOrder", {"algoId": stop["id"]})
        else:
            signed(cfg, "DELETE", "/fapi/v1/order", {"symbol": sym, "orderId": stop["id"]})
    except HttpError as e:
        if e.api_code not in (-2011, -2013) and e.code != 404:
            raise

def fee_usdt(cfg, trades):
    """Commissions converted to USDT (BNB fee discount -> converted at the current BNBUSDT futures price)."""
    tot, px = 0.0, {}
    for x in trades:
        a, c = x.get("commissionAsset", "USDT"), float(x.get("commission", 0) or 0)
        if a in ("USDT", ""):
            tot += c
        else:
            if a not in px:
                try:
                    px[a] = price(cfg, a + "USDT")
                except Exception:
                    px[a] = 0.0
            tot += c * px[a]
    return round(tot, 8)

def user_trades(cfg, sym, start_ms, end_ms=None):
    """All fills of this symbol in [start, end] (paged; Binance allows at most 7 days per request)."""
    out, t, end_ms = [], int(start_ms), int(end_ms or now_ms() + 60_000)
    while t < end_ms:
        e = min(end_ms, t + 7 * 24 * HOUR_MS - 1)
        rows = signed(cfg, "GET", "/fapi/v1/userTrades", {"symbol": sym, "startTime": t, "endTime": e, "limit": 1000})
        out += rows
        t = (max(int(r["time"]) for r in rows) + 1) if len(rows) >= 1000 else e + 1
    return out

def funding_paid(cfg, sym, start_ms, end_ms=None):
    """Sum of FUNDING_FEE income for this symbol (+ received, - paid) in USDT."""
    p = {"symbol": sym, "incomeType": "FUNDING_FEE", "startTime": int(start_ms), "limit": 1000}
    if end_ms:
        p["endTime"] = int(end_ms)
    return round(sum(float(r.get("income", 0) or 0) for r in signed(cfg, "GET", "/fapi/v1/income", p)
                     if r.get("asset", "USDT") == "USDT"), 8)

def fills_summary(cfg, trades, side):
    xs = [x for x in trades if x.get("side") == side]
    q = sum(float(x["qty"]) for x in xs); quote = sum(float(x.get("quoteQty") or float(x["qty"]) * float(x["price"])) for x in xs)
    return {"qty": round(q, 12), "quote": round(quote, 8), "avg": (quote / q if q else 0.0), "fee": fee_usdt(cfg, xs),
            "maker": all(x.get("maker") for x in xs) if xs else None}

def key_permissions(cfg):
    """Key restrictions live on the SPOT api host (same key). Testnet keys have no such endpoint."""
    return signed(cfg, "GET", "/sapi/v1/account/apiRestrictions", base=SPOT_BASE)

def load_dotenv():
    """KEY=VALUE lines from .env next to the script into os.environ (existing env wins). Values are never printed."""
    p = os.path.join(HERE, ".env")
    if not os.path.exists(p):
        return
    with open(p, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))

def tickers24(cfg):
    return pub(cfg, "/fapi/v1/ticker/24hr")

def fut_symbols(cfg):
    """{symbol: info} for USDT-M perpetuals."""
    return {s: i for s, i in exchange_info(cfg).items() if i.get("quoteAsset") == "USDT" and i.get("contractType") == "PERPETUAL"}


def klines(cfg, sym, interval, limit=120, start=None):
    p = {"symbol": sym, "interval": interval, "limit": limit}
    if start is not None:
        p["startTime"] = int(start)
    rows = pub(cfg, "/fapi/v1/klines", p)
    # (open_ms, open, high, low, close, quote_vol, close_ms)
    return [(int(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[7]), int(r[6])) for r in rows]




def fetch_exclusions(cfg):
    """Best effort: Binance product tags (Meme/Monitoring/bStocks...) and coins named in recent delist notices."""
    tags, delist = {}, set()
    if cfg.get("use_binance_tags"):
        try:
            for x in http("GET", cfg["tags_url"], timeout=20).get("data", []):
                if x.get("q") == "USDT":
                    tags[x["b"]] = [t for t in (x.get("tags") or []) if t]
        except Exception as e:
            log(f"Binance 태그 조회 실패 (정적 목록만 사용): {type(e).__name__}")
    if cfg.get("use_delist_news"):
        try:
            d = http("GET", cfg["delist_url"], timeout=20).get("data", {})
            cutoff = now_ms() - 60 * 24 * HOUR_MS
            for cat in d.get("catalogs", []):
                for a in cat.get("articles", []):
                    if a.get("releaseDate", 0) >= cutoff:
                        delist |= delist_coins_from_title(a.get("title", ""))
        except Exception as e:
            log(f"상장폐지 공지 조회 실패: {type(e).__name__}")
    return tags, delist

def delist_coins_from_title(title):
    """'Binance Will Delist EPIC, QUICK on 2026-10-28' -> {EPIC, QUICK}. Ignores Alpha/Futures/Margin notices."""
    if re.search(r"Alpha|Futures|Margin|Perpetual", title, re.I):
        return set()
    m = re.search(r"Will Delist (.+?)(?: on |$)", title)
    if not m:
        return set()
    return {t for t in re.findall(r"[A-Z0-9]{2,12}", m.group(1)) if not t.isdigit()}

# ---------------------------------------------------------------- indicators
def ema(c, n):
    k = 2 / (n + 1); e = sum(c[:n]) / n
    for x in c[n:]:
        e = x * k + e * (1 - k)
    return e

def rsi(c, n=14):
    g = l = 0.0
    for i in range(1, n + 1):
        d = c[i] - c[i - 1]; g += max(d, 0); l += max(-d, 0)
    ag, al = g / n, l / n
    for i in range(n + 1, len(c)):
        d = c[i] - c[i - 1]; ag = (ag * (n - 1) + max(d, 0)) / n; al = (al * (n - 1) + max(-d, 0)) / n
    return 100.0 if al == 0 else 100 - 100 / (1 + ag / al)

def atr(k, n=14):
    tr = [max(k[i][2] - k[i][3], abs(k[i][2] - k[i - 1][4]), abs(k[i][3] - k[i - 1][4])) for i in range(1, len(k))]
    return sum(tr[-n:]) / n

# ---------------------------------------------------------------- exclusions + screener
def other_bot_coins(cfg):
    out = set()
    for d in cfg.get("other_bot_dirs", []):
        d = os.path.expanduser(d)
        c = load_json(os.path.join(d, "config.json"), {})
        out |= {x for x in c.get("coins", []) if isinstance(x, str) and x.isalnum() and x.lower() != "auto"}
        for sf in ("state.json", "state_dry.json"):
            s = load_json(os.path.join(d, sf), {})
            out |= set((s.get("sleeves") or {}).keys())
            out |= set(s.get("coins") or [])
    return out

def excluded_reason(cfg, base, tags, delist, others):
    if base in set(cfg["exclude_coins"]) or base in others:
        return "장기/스윙 봇 코인"
    if not base.isascii() or not base.isalnum():
        return "비ASCII 티커"
    if base in STATIC_MEMES or re.sub(r"^(1000000|10000|1000|1M)", "", base) in STATIC_MEMES:
        return "밈코인"
    if base in STABLE or base in WRAPPED:
        return "스테이블/래핑"
    if re.search(r"(UP|DOWN|BULL|BEAR)$", base) and len(base) > 4:
        return "레버리지 토큰"
    if base in STOCKISH or (base.endswith("B") and base[:-1] in STOCKISH):
        return "주식 토큰"
    bad = [t for t in tags.get(base, []) if t in cfg["exclude_tags"]]
    if bad:
        return "태그 " + "/".join(bad)
    if base in delist:
        return "상장폐지 공지"
    return None

def build_levels(cfg, px, a, tick):
    entry = floor_step(px - cfg["entry_atr"] * a, tick)
    stop = entry - cfg["sl_atr"] * a
    stop = max(stop, entry * (1 - cfg["max_sl_pct"] / 100))
    stop = floor_step(stop, tick)
    tp = ceil_step(entry + cfg["tp_atr"] * a, tick)
    return entry, stop, tp

def evaluate_candidate(cfg, sym, h1, h4, hi24):
    """Pure rule check on closed 1h / 4h candles. Returns (metrics, None) or (metrics, reason_rejected)."""
    if len(h1) < 80 or len(h4) < 55:
        return {}, "데이터 부족"
    vols = [k[5] for k in h1]
    prior = sorted(vols[-76:-4]); base = prior[len(prior) // 2] or 1e-12
    vol_x = (sum(vols[-4:]) / 4) / base
    peak = max(vols[-6:]) / base
    c1 = [k[4] for k in h1]; c4 = [k[4] for k in h4]
    px = c1[-1]
    m = {"price": px, "vol_x": round(vol_x, 2), "peak_x": round(peak, 1), "rsi1h": round(rsi(c1), 1),
         "ema20_4h": ema(c4, 20), "ema50_4h": ema(c4, 50), "ema50_1h": ema(c1, 50), "atr1h": atr(h1),
         "from_hi": round((px / hi24 - 1) * 100, 2) if hi24 else 0.0}
    m["atr1h_pct"] = round(m["atr1h"] / px * 100, 2)
    e20 = ema(c1, 20)          # (1.3.2) grade inputs for shadow C (same definitions as the box scan.py / grade.py)
    m["rsi4h"] = round(rsi(c4), 1)
    m["tr1h"] = "up" if px > e20 > m["ema50_1h"] else ("down" if px < e20 < m["ema50_1h"] else "mixed")
    if vol_x < cfg["vol_mult_min"] and peak < cfg["vol_peak_min"]:
        return m, f"거래량 {vol_x:.1f}배"
    if not (px > m["ema20_4h"] > m["ema50_4h"]):
        return m, "4h 상승추세 아님"
    if px < m["ema50_1h"]:
        return m, "1h EMA50 아래"
    if m["rsi1h"] > cfg["max_rsi_1h"]:
        return m, f"RSI1h {m['rsi1h']} 과열"
    if not (cfg["min_from_high_pct"] <= m["from_hi"] <= cfg["max_from_high_pct"]):
        return m, f"24h 고점 대비 {m['from_hi']}%"
    if not (cfg["min_atr1h_pct"] <= m["atr1h_pct"] <= cfg["max_atr1h_pct"]):
        return m, f"ATR1h {m['atr1h_pct']}%"
    return m, None

def screen(cfg, st, verbose=False):
    """Returns (candidates, stats). Network: 24h tickers, exchangeInfo, klines for shortlisted symbols."""
    if now_ms() - st["excl"].get("t", 0) > 6 * HOUR_MS:
        tags, delist = fetch_exclusions(cfg)
        if tags or delist or not st["excl"].get("tags"):
            st["excl"] = {"t": now_ms(), "tags": tags, "delist": sorted(delist)}
    tags = st["excl"].get("tags") or {}
    delist = set(st["excl"].get("delist") or [])
    if isinstance(tags, list):
        tags = {}
    others = other_bot_coins(cfg)
    busy = {p["coin"] for p in st["proposals"].values() if p.get("trade") and p["trade"]["status"] in OPEN_STATES}
    syms = fut_symbols(cfg)
    stats = {"universe": 0, "excluded": {}, "shortlist": 0, "rejected": {}}
    short = []
    for t in tickers24(cfg):
        s = t["symbol"]; info = syms.get(s)
        if not info or info.get("status") != "TRADING":
            continue
        base = info["baseAsset"]
        if float(t["quoteVolume"]) < cfg["min_quote_vol_usdt"]:
            continue
        stats["universe"] += 1
        why = excluded_reason(cfg, base, tags, delist, others)
        if not why and base in busy:
            why = "이미 단타 보유/주문 중"
        if not why and any(t in cfg["exclude_tags"] for t in (info.get("underlyingSubType") or [])):
            why = "선물 태그 " + "/".join(info.get("underlyingSubType") or [])
        chg = float(t["priceChangePercent"])
        if why:
            if chg >= cfg["min_change_24h_pct"]:
                stats["excluded"][base] = why
            continue
        if not (cfg["min_change_24h_pct"] <= chg <= cfg["max_change_24h_pct"]):
            continue
        short.append((s, base, chg, float(t["quoteVolume"]), float(t["highPrice"]), parse_ffilters(info)))
    stats["shortlist"] = len(short)
    out = []
    for s, base, chg, qv, hi24, f in short:
        try:
            h1 = [k for k in klines(cfg, s, "1h", 121) if k[6] < now_ms()]
            h4 = [k for k in klines(cfg, s, "4h", 121) if k[6] < now_ms()]
        except Exception as e:
            stats["rejected"][base] = f"캔들 조회 실패 {type(e).__name__}"; continue
        m, rej = evaluate_candidate(cfg, s, h1, h4, hi24)
        if rej:
            stats["rejected"][base] = rej; continue
        try:
            px = price(cfg, s)
        except Exception:
            px = m["price"]
        entry, stop, tp = build_levels(cfg, px, m["atr1h"], f["tick"])
        if not (0 < stop < entry < tp):
            stats["rejected"][base] = "가격 단위 문제"; continue
        rr = (tp - entry) / (entry - stop)
        tp_pct = (tp / entry - 1) * 100
        if rr < cfg["min_rr"] or tp_pct < cfg["min_tp_pct"]:
            stats["rejected"][base] = f"손익비 {rr:.2f} / 익절 {tp_pct:.1f}%"; continue
        out.append({"symbol": s, "coin": base, "price": px, "entry": entry, "stop": stop, "tp": tp, "rr": round(rr, 2),
                    "chg24": round(chg, 1), "qv": qv, "vol_x": m["vol_x"], "rsi1h": m["rsi1h"], "atr1h_pct": m["atr1h_pct"],
                    "from_hi": m["from_hi"], "tick": f["tick"], "rsi4h": m.get("rsi4h"), "tr1h": m.get("tr1h")})
    out.sort(key=lambda r: -r["vol_x"])
    return out[:cfg["max_proposals"]], stats

# ---------------------------------------------------------------- telegram (dedicated BotFather bot)
def tg_enabled(cfg):
    return bool(cfg.get("telegram_token")) and bool(str(cfg.get("telegram_chat_id", "")))

def shared_token_owner(cfg):
    """Returns the other bot folder that uses the same Telegram token, or None."""
    if not cfg.get("telegram_token"):
        return None
    for d in cfg.get("other_bot_dirs", []):
        c = load_json(os.path.join(os.path.expanduser(d), "config.json"), {})
        if c.get("telegram_token") and fp(c["telegram_token"]) == fp(cfg["telegram_token"]):
            return d
    return None

def require_own_token(cfg):
    d = shared_token_owner(cfg)
    if d:
        sys.exit(f"단타봇F 텔레그램 토큰이 {d} 와 같아요. 버튼(콜백)은 봇 하나를 공유하면 사라질 수 있어서 "
                 "BotFather 에서 새 봇을 만들고 'python3 scalpbot_futures.py set-token' 으로 새 토큰을 넣어 주세요.")

def tg_call(cfg, method, params, timeout=20):
    url = f"https://api.telegram.org/bot{cfg['telegram_token']}/{method}"
    data = urllib.parse.urlencode({k: (json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v)
                                   for k, v in params.items()}).encode()
    req = urllib.request.Request(url, data=data, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())

def tg_try(cfg, method, params, timeout=20):
    if not tg_enabled(cfg):
        return None
    try:
        return tg_call(cfg, method, params, timeout)
    except Exception as e:
        log(f"텔레그램 {method} 실패: {type(e).__name__}")  # never log the URL (contains the token)
        return None

def tg_send(cfg, text, buttons=None):
    p = {"chat_id": cfg["telegram_chat_id"], "text": text[:4000]}
    if buttons:
        p["reply_markup"] = {"inline_keyboard": buttons}
    r = tg_try(cfg, "sendMessage", p)
    return (r or {}).get("result", {}).get("message_id")

def tg_clear_buttons(cfg, msg_id):
    if msg_id:
        tg_try(cfg, "editMessageReplyMarkup", {"chat_id": cfg["telegram_chat_id"], "message_id": msg_id,
                                               "reply_markup": {"inline_keyboard": []}})

def tg_answer(cfg, cq_id, text):
    tg_try(cfg, "answerCallbackQuery", {"callback_query_id": cq_id, "text": text[:190]})

def tg_updates(cfg, offset, wait):
    r = tg_call(cfg, "getUpdates", {"offset": offset, "timeout": wait,
                                    "allowed_updates": ["message", "callback_query"]}, timeout=wait + 15)
    return r.get("result", [])

# ---------------------------------------------------------------- slots / validity
def slot_of(ms):
    """Nearest scheduled slot (a run hour in SLOTS, KST) within 30 min before .. 60 min after; else None."""
    t = datetime.fromtimestamp(ms / 1000, KST)
    for d in (-1, 0, 1):
        for h in SLOTS:
            s = (t + timedelta(days=d)).replace(hour=h, minute=0, second=0, microsecond=0)
            if -30 * 60 <= (t - s).total_seconds() <= 60 * 60:
                return int(s.timestamp() * 1000)
    return None

def next_slot_after(ms):
    t = datetime.fromtimestamp(ms / 1000, KST)
    for d in (0, 1, 2):
        for h in SLOTS:
            s = (t + timedelta(days=d)).replace(hour=h, minute=0, second=0, microsecond=0)
            if s.timestamp() * 1000 > ms:
                return int(s.timestamp() * 1000)

def validity_end(ms):
    """A proposal made around a slot is valid until the following slot (default 03->09->16->21->next 03)."""
    s = slot_of(ms)
    return next_slot_after(s if s else ms)

# ---------------------------------------------------------------- proposals
def make_pid(src, ms, coin):
    return ("A" if src == "assistant" else "S") + datetime.fromtimestamp(ms / 1000, KST).strftime("%y%m%d%H%M") + coin

def check_levels(cfg, px, entry, stop, tp):
    if not (0 < stop < entry < tp):
        return "가격 순서가 이상해요 (손절 < 진입 < 익절 이어야 함)"
    if px <= stop:
        return f"현재가 {px:g} 가 이미 손절가 {stop:g} 이하"
    if entry > px * (1 + cfg["max_entry_above_pct"] / 100):
        return f"진입가가 현재가보다 {cfg['max_entry_above_pct']}% 넘게 높음"
    if entry < px * (1 - cfg["max_entry_below_pct"] / 100):
        return f"진입가가 현재가보다 {cfg['max_entry_below_pct']}% 넘게 낮음"
    if (entry - stop) / entry * 100 > cfg["max_sl_pct"] + 1e-9:
        return f"손절폭 {(entry - stop) / entry * 100:.1f}% > 한도 {cfg['max_sl_pct']}%"
    if (tp / entry - 1) * 100 > cfg["max_tp_pct"]:
        return f"익절폭이 {cfg['max_tp_pct']}% 초과"
    return None

def gate_coin(cfg, st, coin, info=None):
    """Exclusion rules applied to EVERY proposal, whatever its source."""
    tags = st["excl"].get("tags") or {}
    if isinstance(tags, list):
        tags = {}
    why = excluded_reason(cfg, coin, tags, set(st["excl"].get("delist") or []), other_bot_coins(cfg))
    if why:
        return why
    if len(coin) > 10:
        return "티커가 너무 김"
    if any(p["coin"] == coin and p.get("trade") and p["trade"]["status"] in OPEN_STATES for p in st["proposals"].values()):
        return "이미 단타 보유/주문 중"
    if info is not None:
        if info["status"] != "TRADING":
            return f"거래 상태 {info['status']}"
        if not tradable(info):
            return "USDT 무기한 선물 아님"
    return None

def add_proposal(cfg, st, src, coin, entry, stop, tp, reason, metrics=None, ext_id=None, exp_ms=None, usdt=None, auto=False):
    """Validate + store + send with buttons (or, auto=True in an auto run, order it right away without buttons).
    Returns (pid, None) or (pid_or_None, refusal reason)."""
    t = now_ms(); sym = coin + "USDT"
    pid = make_pid(src, t, coin); n = 2
    while pid in st["proposals"]:
        pid = make_pid(src, t, coin) + str(n); n += 1
    why = gate_coin(cfg, st, coin)
    info = px = None
    if not why:
        try:
            info = sym_filters(cfg, sym); px = price(cfg, sym)
        except Exception as e:
            why = f"{sym} 선물 조회 실패 ({str(e)[:80] if isinstance(e, RuntimeError) else type(e).__name__})"
    if not why:
        why = gate_coin(cfg, st, coin, info)
    if not why:
        entry = floor_step(entry, info["tick"]); stop = floor_step(stop, info["tick"]); tp = ceil_step(tp, info["tick"])
        why = check_levels(cfg, px, entry, stop, tp)
        if not why:   # futures stepSize can be coarse (e.g. 0.1 contract at $200): refuse if $20 cannot be bought reasonably
            q = floor_step(cfg["per_trade_usdt"] * LEVERAGE / entry, info["step"])
            if q < info["min_qty"] or q * entry < max(info["min_notional"], 0.8 * cfg["per_trade_usdt"] * LEVERAGE):
                why = (f"선물 수량 단위({info['step']:g}) 때문에 ${q * entry:.2f} 만 살 수 있어요 "
                       f"(목표 ${cfg['per_trade_usdt']:g}, 최소 ${info['min_notional']:g})")
    valid = validity_end(t)
    if exp_ms:
        valid = min(valid, exp_ms)
    amt = min(float(usdt), cfg["per_trade_usdt"]) if usdt else cfg["per_trade_usdt"]  # cap always wins
    p = {"pid": pid, "src": src, "ext_id": ext_id, "coin": coin, "symbol": sym, "created_ms": t, "price": px,
         "entry": entry, "stop": stop, "tp": tp, "valid_ms": valid, "usdt": round(amt, 2), "reason": (reason or "")[:600],
         "metrics": metrics or {}, "msg_id": None, "decision": None, "decision_ms": None, "trade": None, "hypo": None}
    if why:
        p["decision"] = "refused"; p["decision_ms"] = t; p["refusal"] = why
        st["proposals"][pid] = p; st["order"].append(pid)
        log(f"제안 거부 {pid}: {why}")
        return pid, why
    p["rr"] = round((tp - entry) / (entry - stop), 2)
    try:
        p["funding_rate"] = funding_rate(cfg, sym)
    except Exception:
        p["funding_rate"] = None
    st["proposals"][pid] = p; st["order"].append(pid)
    how, slot, note = auto_decision(cfg, st, t) if auto else ("buttons", None, None)
    if auto:
        p["auto"] = "fallback" if how == "buttons" else how; p["auto_slot"] = slot; p["auto_note"] = note
    log(f"제안 {pid}: {coin} 진입 {entry:g} 손절 {stop:g} 익절 {tp:g} 유효 ~{kst_str(valid)} ({src}"
        + (f", 자동주문 {how}{': ' + note if note else ''})" if auto else ")"))
    if how == "buttons":
        p["msg_id"] = tg_send(cfg, proposal_text(cfg, p), [[{"text": f"✅ 롱 ${p['usdt']:g} (1배)", "callback_data": f"sf:b:{pid}"},
                                                          {"text": "❌ 패스", "callback_data": f"sf:p:{pid}"}]])
        return pid, None
    p["msg_id"] = tg_send(cfg, proposal_text(cfg, p))          # auto run: no buttons, the bot decides right away
    res = on_buy(cfg, st, p) if how == "order" else f"{coin}: 주문 안 함 → {note}"
    if p["decision"] == "buy":
        p["auto"] = "auto"; p["trade"]["auto"] = True
        tg_send(cfg, f"[{NAME}] 🤖 자동주문 ({kst_str(slot)} 회차, 승인 없이): {res}")
    else:
        if p["decision"] is None:
            p["decision"] = "skipped"; p["decision_ms"] = now_ms()
        p["auto"] = "skipped"; p["refusal"] = res.split("→", 1)[-1].strip()[:300]
        tg_send(cfg, f"[{NAME}] 🤖 자동주문 건너뜀 ({kst_str(slot)} 회차): {res}\n(가상 결과는 일지에 계속 기록해요)")
    log(f"자동주문 {pid}: {res.splitlines()[0][:200]}")
    return pid, None

def auto_count(st, slot):
    """Auto orders actually sent in this run (an entry the exchange/guard rejected with an error does not use up the cap)."""
    return sum(1 for p in st["proposals"].values() if p.get("auto") == "auto" and p.get("auto_slot") == slot
               and (p.get("trade") or {}).get("status") != "error")

def auto_decision(cfg, st, t):
    """(1.2) For an "auto" feed proposal: -> (how, slot, note). how = "order" (order now, no buttons), "skipped"
    (auto run but must not order: kill switch / per-run cap; notice only) or "buttons" (auto off or not an auto run)."""
    if not cfg.get("auto_enabled", True):
        return "buttons", None, "자동주문 꺼짐 (/autoon 으로 켜기)"
    slot = slot_of(t)
    if slot is None or datetime.fromtimestamp(slot / 1000, KST).hour not in set(cfg.get("auto_hours") or ()):
        return "buttons", None, f"자동주문 회차({'/'.join(f'{h:02d}' for h in cfg.get('auto_hours') or ())}시)가 아님"
    if kill_switch_on(cfg):
        return "skipped", slot, "킬 스위치 ON"
    n = auto_count(st, slot)
    if n >= int(cfg.get("auto_max_per_run", 2)):
        return "skipped", slot, f"이번 회차 자동주문 한도 {cfg.get('auto_max_per_run', 2)}건 다 씀"
    return "order", slot, None

def pct(a, b):
    return (a / b - 1) * 100

def proposal_text(cfg, p):
    mode = ("모의" if cfg["dry_run"] else "실전") + ("·테스트넷" if cfg.get("testnet") else "")
    src = "피코 분석(뉴스 포함)" if p["src"] == "assistant" else "규칙 스크리너 (뉴스 판단 없음)"
    m = p.get("metrics") or {}
    fr = p.get("funding_rate")
    lines = [f"🔥 [{NAME} {mode}] 단타 제안 (선물 1배 롱): {p['coin']} ({p['symbol']})",
             f"출처: {src}",
             f"현재가 {p['price']:g}" + (f" · 24h {m['chg24']:+.1f}%" if "chg24" in m else "")
             + (f" · 거래량 {m['vol_x']}배" if "vol_x" in m else "") + (f" · RSI1h {m['rsi1h']}" if "rsi1h" in m else "")
             + (f" · 펀딩 {fr * 100:+.4f}%/8h" if isinstance(fr, (int, float)) else ""),
             f"진입(지정가) {p['entry']:g} ({pct(p['entry'], p['price']):+.1f}%)",
             f"손절 {p['stop']:g} ({pct(p['stop'], p['entry']):+.1f}%) · 익절 {p['tp']:g} ({pct(p['tp'], p['entry']):+.1f}%) · 손익비 {p['rr']}",
             f"증거금 ${p['usdt']:g} × 1배 · 유효 ~ {kst_str(p['valid_ms'])} KST (미체결이면 자동 취소)"]
    if p["reason"]:
        lines.append("근거: " + p["reason"])
    if p.get("auto") == "fallback":
        lines.append(f"🤖 자동주문 요청이었지만 {p.get('auto_note')} → 버튼으로 받아요.")
    elif p.get("auto") in ("order", "skipped"):
        lines.append("🤖 자동주문 회차: 버튼 없이 봇이 바로 처리해요 (결과는 다음 메시지).")
    if kill_switch_on(cfg):
        lines.append("⛔ 지금 킬 스위치 ON 이라 롱 버튼은 거부돼요 (/sfresume).")
    return "\n".join(lines)

# ---------------------------------------------------------------- assistant feed (HMAC-signed, via ntfy topic)
def feed_sig(secret, payload):
    return hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()

def verify_envelope(cfg, st, raw):
    """raw = message text. Returns (payload_dict, None) or (None, reason). Never trusts anything unsigned."""
    if not cfg.get("feed_secret") or len(cfg["feed_secret"]) < 32:
        return None, "feed_secret 미설정/짧음"
    try:
        env = json.loads(raw)
        payload, sig = env["p"], env["sig"]
        if not isinstance(payload, str) or not isinstance(sig, str):
            raise ValueError
    except Exception:
        return None, "형식 아님"
    if not hmac.compare_digest(feed_sig(cfg["feed_secret"], payload), sig.lower()):
        return None, "서명 불일치"
    try:
        d = json.loads(payload)
    except ValueError:
        return None, "payload JSON 아님"
    if d.get("v") != 1 or d.get("type") not in ("proposal", "none"):
        return None, "버전/종류 불명"
    t = now_ms() / 1000
    iat, exp = d.get("iat"), d.get("exp")
    if not isinstance(iat, (int, float)) or not isinstance(exp, (int, float)):
        return None, "iat/exp 없음"
    if iat > t + 300:
        return None, "발행 시각이 미래"
    if exp <= t:
        return None, "만료됨"
    if exp - iat > 13 * 3600:
        return None, "유효기간이 13시간 초과"
    if not re.fullmatch(r"[A-Za-z0-9_.:-]{4,48}", str(d.get("id", ""))):
        return None, "id 형식 오류"
    if d["id"] in st["feed_seen"]:
        return None, "재전송(중복 id)"
    return d, None

def handle_feed_payload(cfg, st, d):
    st["feed_seen"] = (st["feed_seen"] + [d["id"]])[-500:]
    st["feed_miss"] = 0                   # (1.7) a signed feed message arrived -> missed-slot streak ends
    ev = {"t": now_ms(), "id": d["id"], "type": d["type"], "iat": int(d["iat"] * 1000)}
    if d["type"] == "none":
        ev["result"] = "none"
        tg_send(cfg, f"[{NAME}] 이번 회차 피코 분석 결과: 단타 후보 없음." + (f"\n사유: {str(d.get('note'))[:300]}" if d.get("note") else ""))
    else:
        try:
            coin = str(d["coin"]).upper().strip()
            entry, stop, tp = float(d["entry"]), float(d["stop"]), float(d["tp"])
        except Exception:
            ev["result"] = "refused: 필드 오류"; st["feed_log"] = (st["feed_log"] + [ev])[-200:]; return
        if not re.fullmatch(r"[A-Z0-9]{2,10}", coin):
            ev["result"] = "refused: 코인 형식"; st["feed_log"] = (st["feed_log"] + [ev])[-200:]; return
        if str(d.get("side", "LONG")).upper() != "LONG":
            ev["result"] = "refused: 숏 비활성"; st["feed_log"] = (st["feed_log"] + [ev])[-200:]
            tg_send(cfg, f"[{NAME}] 피코 제안 {coin} 은 숏이라 거부했어요 (숏은 아직 꺼져 있음)."); return
        pid, why = add_proposal(cfg, st, "assistant", coin, entry, stop, tp, str(d.get("reason", "")),
                                metrics={k: d[k] for k in ("chg24", "vol_x", "rsi1h") if isinstance(d.get(k), (int, float))},
                                ext_id=d["id"], exp_ms=int(d["exp"] * 1000), usdt=d.get("usdt"), auto=d.get("auto") is True)
        ev["result"] = "refused: " + why if why else "accepted"; ev["pid"] = pid
        if d.get("auto") is True:
            ev["auto"] = (st["proposals"].get(pid) or {}).get("auto") or "refused"
        if why:
            tg_send(cfg, f"[{NAME}] 피코 제안 {coin} 을 안전 규칙으로 거부했어요: {why}")
    st["feed_log"] = (st["feed_log"] + [ev])[-200:]

def feed_fetch(cfg, since):
    """ntfy-compatible poll. Returns list of (msg_id, text)."""
    url = cfg["feed_url"].rstrip("/") + "/json?poll=1&since=" + urllib.parse.quote(since or "13h")
    req = urllib.request.Request(url, headers={"User-Agent": f"scalpbot/{VERSION}"})
    with urllib.request.urlopen(req, timeout=20) as r:
        body = r.read().decode()
    out = []
    for line in body.splitlines():
        try:
            m = json.loads(line)
        except ValueError:
            continue
        if m.get("event") == "message":
            out.append((m.get("id", ""), m.get("message", "")))
    return out

def poll_feed(cfg, st):
    if cfg["proposal_source"] != "assistant" or not cfg.get("feed_url"):
        return
    try:
        msgs = feed_fetch(cfg, st.get("feed_since"))
    except Exception as e:
        log(f"피드 확인 실패: {type(e).__name__}"); return
    for mid, text in msgs:
        if mid:
            st["feed_since"] = mid
        d, why = verify_envelope(cfg, st, text)
        if why:
            if why in ("서명 불일치", "형식 아님"):
                st["bad_sig"] = st.get("bad_sig", 0) + 1
            if not why.startswith("재전송"):
                log(f"피드 메시지 무시 ({why})")
            continue
        handle_feed_payload(cfg, st, d)

# ---------------------------------------------------------------- budget
def kst_day(ms):
    return datetime.fromtimestamp(ms / 1000, KST).strftime("%Y-%m-%d")

def committed(t):
    """USDT tied up / spent by a trade (for caps)."""
    if t["status"] in ("sending", "buy_open"):
        return max(t.get("usdt", 0), t.get("cost", 0))
    if t.get("filled_qty", 0) > 0:
        return t.get("cost", t.get("usdt", 0))
    return 0.0

def budget(cfg, st):
    today = kst_day(now_ms())
    day = sum(committed(p["trade"]) for p in st["proposals"].values() if p.get("trade") and kst_day(p["decision_ms"]) == today)
    open_ = [p["trade"] for p in st["proposals"].values() if p.get("trade") and p["trade"]["status"] in OPEN_STATES]
    return {"day_used": round(day, 2), "open_usdt": round(sum(committed(t) for t in open_), 2), "open_n": len(open_)}

def cap_refusal(cfg, st, usdt):
    b = budget(cfg, st)
    if b["day_used"] + usdt > cfg["daily_budget_usdt"] + 1e-9:
        return f"오늘 한도 ${cfg['daily_budget_usdt']:g} 초과 (사용 ${b['day_used']:g})"
    if b["open_usdt"] + usdt > cfg["total_cap_usdt"] + 1e-9:
        return f"전체 한도 ${cfg['total_cap_usdt']:g} 초과 (진행 중 ${b['open_usdt']:g})"
    if b["open_n"] >= cfg["max_open_trades"]:
        return f"동시 진행 {cfg['max_open_trades']}건 한도"
    return None

BAL_BUFFER = 1.01      # same 1% fee margin as live_place_buy

def balance_refusal(cfg, st, usdt, avail_fn=None):
    """(1.6) Order-time wallet guard (live only): open+pending scalp money is already reserved by Binance (isolated 1x margin
    / open-order margin), so 'open+pending + new > 보유금' <=> new x 1.01 > availableBalance. Can't read the balance -> no order."""
    if cfg.get("dry_run"):
        return None
    b = budget(cfg, st)
    try:
        bal = float((avail_fn or usdt_available)(cfg))
    except Exception as e:
        why = f"선물 지갑 잔고 조회 실패 ({type(e).__name__}) → 보유금 확인이 안 돼서 주문 안 함"
        log("보유금 가드: " + why); return why
    if usdt * BAL_BUFFER > bal + 1e-9:
        why = (f"보유금 초과: 사용 가능 ${bal:.2f} < 필요 ${usdt * BAL_BUFFER:.2f} "
               f"(진행 중 단타 {b['open_n']}건 ${b['open_usdt']:g} + 새 주문 ${usdt:g}, 1배)")
        log("보유금 가드: " + why); return why
    return None

def balance_info(cfg, st):
    """(1.6) For botboard's settings check (`balance-json`): whole-wallet numbers + what 단타F can use =
    availableBalance + money 단타F already has in open/pending trades (that money is inside per_trade x max_open)."""
    tot = account_totals(cfg)
    b = budget(cfg, st)
    return {"ok": True, "time_ms": now_ms(), "available_balance": round(tot["available_balance"], 2),
            "margin_balance": round(tot["margin_balance"], 2), "wallet_balance": round(tot["wallet_balance"], 2),
            "scalp_open_usdt": b["open_usdt"], "scalp_open_n": b["open_n"],
            "usable": round(tot["available_balance"] + b["open_usdt"], 2), "buffer": BAL_BUFFER, "leverage": LEVERAGE}

def cmd_balance_json(cfg):
    """One JSON line on stdout (numbers only, never keys). Exit 1 + {"ok": false, "error": ...} when it can't read Binance."""
    try:
        if not cfg.get("api_key") or not cfg.get("api_secret"):
            raise RuntimeError("API 키가 설정돼 있지 않아요")
        out = balance_info(cfg, load_state(cfg))
    except Exception as e:
        print(json.dumps({"ok": False, "error": f"{type(e).__name__}: {str(e)[:160]}"}, ensure_ascii=False)); sys.exit(1)
    print(json.dumps(out, ensure_ascii=False))

# ---------------------------------------------------------------- telegram updates
def handle_update(cfg, st, u):
    cq = u.get("callback_query")
    if cq:
        frm = str(cq.get("from", {}).get("id")); chat = str((cq.get("message") or {}).get("chat", {}).get("id"))
        if frm != str(cfg["telegram_chat_id"]) or chat != str(cfg["telegram_chat_id"]):
            log(f"허용되지 않은 사용자 버튼 무시 (from {frm})")
            tg_answer(cfg, cq["id"], "권한이 없어요."); return
        data = cq.get("data") or ""
        if data == "sf:t:test":
            tg_answer(cfg, cq["id"], "버튼 OK ✅ (서버가 버튼을 받았어요)"); return
        m = re.fullmatch(r"sf:([bp]):([A-Za-z0-9]{1,40})", data)
        if not m:
            tg_answer(cfg, cq["id"], "알 수 없는 버튼"); return
        p = st["proposals"].get(m.group(2))
        if not p:
            tg_answer(cfg, cq["id"], "없는 제안이에요."); return
        text = on_buy(cfg, st, p) if m.group(1) == "b" else on_pass(cfg, st, p)
        tg_answer(cfg, cq["id"], text.split("\n")[0])
        tg_send(cfg, f"[{NAME}] {text}")
        if p["decision"] in ("buy", "pass", "expired"):
            tg_clear_buttons(cfg, p.get("msg_id"))
        return
    msg = u.get("message") or {}
    if str(msg.get("chat", {}).get("id")) != str(cfg["telegram_chat_id"]):
        return
    low = (msg.get("text") or "").strip().lower().split("@")[0]
    if low.startswith(("/autooff", "/sfautooff")):
        tg_send(cfg, f"[{NAME}] " + set_auto(cfg, False, "telegram"))
    elif low.startswith(("/autoon", "/sfautoon")):
        tg_send(cfg, f"[{NAME}] " + set_auto(cfg, True, "telegram"))
    elif low.startswith("/sfstop"):
        tg_send(cfg, f"[{NAME}] " + do_stop(cfg, st, "telegram"))
    elif low.startswith("/sfresume"):
        set_kill(False, "telegram"); tg_send(cfg, f"[{NAME}] 킬 스위치 OFF: 롱 버튼을 다시 받아요.")
    elif low.startswith("/sfstatus"):
        tg_send(cfg, f"[{NAME}] " + status_text(cfg, st))
    elif low.startswith("/sfhelp") or low == "/start":
        tg_send(cfg, f"[{NAME}] /sfstatus 현황(안전장치·피드 미수신 포함) · /sfstop 진입 중지(미체결 진입 취소, 손절/익절은 유지) · /sfresume 재개 · "
                     "/autooff 새벽 자동주문 끄기(버튼으로 받기) · /autoon 켜기")

def on_pass(cfg, st, p):
    if p["decision"]:
        return f"{p['coin']}: 이미 처리된 제안이에요 ({p['decision']})."
    p["decision"] = "pass"; p["decision_ms"] = now_ms()
    return f"{p['coin']} 패스 기록했어요. 결과는 매수 안 했어도 일지에 남아요."

def stale_refusal(cfg, p, px):
    """Late-approval guard (AERO case on spot): if the price already fell so close to the stop that the trade is
    basically a coin flip on the stop, refuse instead of entering. Returns a refusal text or None."""
    return stale_check(cfg, p, px)[0]

def stale_check(cfg, p, px):
    """-> (refusal or None, wait_reason or None).
    wait_for_entry=true: price ABOVE the entry is never refused (a post-only limit buy at the entry rests below the market
    and only fills if price comes back). wait_reason marks the cases the old code skipped: "above_tp" / "near_stop".
    Price at/below the stop is always refused; price between stop and entry behaves exactly as before."""
    wait = bool(cfg.get("wait_for_entry", True))
    if px <= p["stop"]:
        return f"현재가 {px:g} 가 이미 손절가 {p['stop']:g} 이하", None
    if px >= p["tp"]:
        if wait:
            return None, "above_tp"
        return f"현재가 {px:g} 가 이미 익절가 {p['tp']:g} 이상", None
    dist = (px - p["stop"]) / px * 100
    if dist < cfg["min_stop_distance_pct"]:
        if wait and px > p["entry"]:
            return None, "near_stop"
        return (f"현재가 {px:g} 가 손절가 {p['stop']:g} 에 너무 가까워요 ({dist:.2f}% < {cfg['min_stop_distance_pct']:g}%). "
                f"늦은 승인 보호로 주문 안 해요"), None
    return None, None

def wait_text(p, px):
    return f"{p['coin']}: 진입가 {p['entry']:g} 지정가 대기 (현재가 {px:g}, ~{kst_str(p['valid_ms'])} KST까지 미체결 시 취소)"

def on_buy(cfg, st, p):
    if p["decision"]:
        return f"{p['coin']}: 이미 처리된 제안이에요 ({p['decision']})."
    if now_ms() >= p["valid_ms"]:
        p["decision"] = "expired"; p["decision_ms"] = now_ms()
        return f"{p['coin']}: 유효시간이 지나서 주문 안 해요."
    if kill_switch_on(cfg):
        return f"{p['coin']}: ⛔ 킬 스위치 ON 이라 주문 안 해요. /sfresume 후 다시 눌러 주세요."
    gw = guard_refusal(cfg, st)           # (1.7) daily loss limit / BTC crash guard: new entries only
    if gw:
        return f"{p['coin']}: 주문 안 함 → {gw}"
    why = gate_coin(cfg, st, p["coin"])   # re-check: exclusions may have changed since the proposal
    usdt = min(p["usdt"], cfg["per_trade_usdt"])
    why = why or cap_refusal(cfg, st, usdt)      # a resting (unfilled) entry counts toward max_open / caps like any open trade
    why = why or balance_refusal(cfg, st, usdt)  # (1.6) never more than the futures wallet can hold (live only)
    wait = px = None
    if not why:
        try:
            px = price(cfg, p["symbol"])
            why, wait = stale_check(cfg, p, px)
        except Exception as e:
            why = f"현재가 조회 실패 ({type(e).__name__})"
    if why:
        return f"{p['coin']}: 주문 안 함 → {why}"
    p["decision"] = "buy"; p["decision_ms"] = now_ms()
    t = {"status": "sending", "mode": "dry" if cfg["dry_run"] else "live", "usdt": usdt, "leverage": LEVERAGE, "side": "LONG",
         "market": "usdtm" + ("_testnet" if cfg.get("testnet") else ""), "notes": [], "approval_px": px}
    if wait:
        t["wait_reason"] = wait; t["wait_status"] = "waiting"
    p["trade"] = t
    head = (wait_text(p, px) + "\n") if wait else ""
    try:
        if cfg["dry_run"]:
            t["status"] = "buy_open"; t["placed_ms"] = now_ms()
            return head + f"{p['coin']} 모의 지정가 롱 {p['entry']:g} × ${usdt:g} (1배) 걸었어요 (실제 주문 아님). 유효 ~{kst_str(p['valid_ms'])}"
        return head + live_place_buy(cfg, st, p, t)
    except ModeError as e:
        t["status"] = "error"; t["notes"].append(str(e)[:300])
        return f"{p['coin']} ⛔ 마진/레버리지 확인 실패 → 주문 안 함 ({str(e)[:200]})"
    except Exception as e:
        t["status"] = "error"; t["notes"].append(str(e)[:300])
        return f"{p['coin']} 진입 실패 → {str(e)[:200]} (자동 재시도 안 함)"

# ---------------------------------------------------------------- live trading (Binance spot only, sc_ ids only)
def cid(cfg, kind, pid, n=None):
    return f"{cfg['client_order_prefix']}{kind}_{pid}" + (f"_{n}" if n is not None else "")


def live_place_buy(cfg, st, p, t):
    f = sym_filters(cfg, p["symbol"]); sym = p["symbol"]
    if not tradable(f):
        raise RuntimeError(f"거래 상태 {f['status']} / {f['contract']}")
    ensure_trade_mode(cfg, sym, LEVERAGE)                     # ISOLATED + 1x, set and read back
    pi = position_info(cfg, sym)
    if abs(pi["amt"]) > 0:
        raise RuntimeError(f"{sym} 에 이미 선물 포지션 {pi['amt']:g} 이 있어요 (수동/다른 봇?) → 섞이지 않게 진입 안 해요")
    bal = usdt_available(cfg)
    if bal < t["usdt"] * 1.01:
        raise RuntimeError(f"선물 지갑 USDT 부족 (필요 ${t['usdt'] * 1.01:.2f}, 가능 ${bal:.2f})")
    qty = floor_step(t["usdt"] * LEVERAGE / p["entry"], f["step"])
    if qty * p["entry"] < f["min_notional"] or qty < f["min_qty"]:
        raise RuntimeError(f"주문 금액 ${qty * p['entry']:.2f} < 최소 ${f['min_notional']:g}")
    assert qty * p["entry"] <= cfg["per_trade_usdt"] * LEVERAGE + 1e-6 and LEVERAGE == 1
    t["buy_cid"] = cid(cfg, "B", p["pid"])
    t["placed_ms"] = now_ms()
    r, how = place_limit(cfg, f, "BUY", qty, p["entry"], t["buy_cid"], reduce_only=False,
                         post_only=bool(cfg.get("entry_post_only", True)), taker_fallback=True)
    t.update(status="buy_open", buy_order_id=r.get("orderId"), buy_cid=r.get("clientOrderId") or t["buy_cid"], qty_ordered=qty, entry_how=how)
    msg = (f"{p['coin']} 지정가 롱 {fmt_num(qty, f['step'])} @ {p['entry']:g} (≈${qty * p['entry']:.2f}, 1배 격리, "
           f"{'post-only 메이커' if how == 'maker' else '일반 지정가(바로 체결될 가격)'}) 주문했어요. 체결되면 손절/익절을 거래소에 바로 걸어요.")
    if r.get("status") == "FILLED":
        record_fill(cfg, p, t, r)
        msg += "\n" + (live_protect(cfg, p, t) or "")
    return msg


def record_fill(cfg, p, t, o):
    """Entry fill from the exchange's own trades (USDT fees; futures has no coin-fee dust)."""
    exq = float(o.get("executedQty", 0) or 0)
    if exq <= 0:
        return False
    trades = [x for x in user_trades(cfg, p["symbol"], t.get("placed_ms", now_ms()) - 60_000) if x["orderId"] == o["orderId"]]
    fs = fills_summary(cfg, trades, "BUY")
    if fs["qty"] <= 0:          # trade list lagging: use the order itself, fee estimated as taker (conservative)
        quote = float(o.get("cumQuote") or 0) or exq * float(o.get("avgPrice") or p["entry"])
        fs = {"qty": exq, "quote": quote, "avg": quote / exq, "fee": quote * cfg["taker_fee"], "maker": None}
        t["notes"].append("진입 수수료는 추정치 (체결 내역 지연)")
    t.update(filled_qty=fs["qty"], net_qty=fs["qty"], fill_px=fs["avg"], notional=round(fs["quote"], 8),
             cost=round(fs["quote"] / LEVERAGE, 6), entry_fee=fs["fee"], entry_maker=fs["maker"], filled_ms=now_ms())
    if t.get("wait_status") == "waiting":
        t["wait_status"] = "waited_fill"
    return True

def cancel_protection(cfg, p, t):
    sym = p["symbol"]
    if t.get("tp_oid"):
        try:
            cancel_order(cfg, sym, oid=t["tp_oid"])
        except Exception as e:
            t["notes"].append(f"익절 주문 취소 실패: {str(e)[:120]}")
    if t.get("sl"):
        try:
            cancel_stop(cfg, sym, t["sl"])
        except Exception as e:
            t["notes"].append(f"손절 주문 취소 실패: {str(e)[:120]}")

def live_protect(cfg, p, t):
    """Right after the fill: exchange-side STOP_MARKET reduceOnly first (risk), then LIMIT reduceOnly GTX take-profit."""
    f = sym_filters(cfg, p["symbol"]); sym = p["symbol"]
    own = own_left(t)
    have = max(0.0, position_info(cfg, sym)["amt"])
    qty = floor_step(min(own, have), f["step"])
    if qty <= 0:
        return close_detected(cfg, p, t)
    px = price(cfg, sym)
    sl_px, tp_px = cur_sl(p, t), cur_tp(p, t)                 # (1.5) 봇보드에서 바꾼 값 우선, 끈 쪽은 None
    if (sl_px is not None and px <= sl_px) or (tp_px is not None and px >= tp_px):
        return live_market_exit(cfg, p, t, qty, "stop_now" if (sl_px is not None and px <= sl_px) else "tp_now")
    t["prot_try"] = t.get("prot_try", 0) + 1; n = t["prot_try"]
    if not t.get("sl") and sl_px is not None:
        try:
            t["sl"] = place_stop(cfg, f, "SELL", qty, sl_px, cid(cfg, "S", p["pid"], n))
        except HttpError as e:
            if e.api_code == -2021:
                return live_market_exit(cfg, p, t, qty, "stop_now")
            t["notes"].append(f"손절 주문 실패: {e.body[:150]}")
    if not t.get("tp_oid") and tp_px is not None:
        try:
            r, how = place_limit(cfg, f, "SELL", qty, tp_px, cid(cfg, "T", p["pid"], n), reduce_only=True,
                                 post_only=True, taker_fallback=False)
            if r is None:                               # TP would trade right now -> price already at the target
                return live_market_exit(cfg, p, t, qty, "tp_now")
            t["tp_oid"] = r["orderId"]
        except HttpError as e:
            t["notes"].append(f"익절 주문 실패: {e.body[:150]}")
    if (t.get("sl") or sl_px is None) and (t.get("tp_oid") or tp_px is None):
        t.update(status="protected", prot_qty=qty, protected_ms=now_ms(), unprot_warned=False)
        return (f"{p['coin']} 롱 체결 {t['filled_qty']:g} @ {t['fill_px']:g} → 익절 {(f'{tp_px:g}' if tp_px is not None else '꺼짐')} (지정가 reduceOnly) / "
                f"손절 {(f'{sl_px:g}' if sl_px is not None else '꺼짐')} (거래소 STOP_MARKET) 걸었어요.")
    t["status"] = "unprotected"
    if t.get("unprot_warned"):
        return None
    t["unprot_warned"] = True
    return (f"⚠️ {p['coin']}: 보호 주문 일부 실패 (손절 {'OK' if t.get('sl') else '실패'} / 익절 {'OK' if t.get('tp_oid') else '실패'}) "
            f"→ 1분마다 다시 시도해요. {t['notes'][-1][:150] if t['notes'] else ''}")

def live_market_exit(cfg, p, t, qty, why):
    f = sym_filters(cfg, p["symbol"])
    cancel_protection(cfg, p, t)
    n = len([x for x in t["notes"] if x.startswith("market_close")]) + 1
    if qty > 0:
        c = cid(cfg, "X", p["pid"], n)
        r = place_market(cfg, f, "SELL", qty, c, reduce_only=True) or {}
        t.setdefault("exit_orders", []).append({"oid": r.get("orderId"), "cid": c, "qty": qty, "ms": now_ms()})
        t["notes"].append(f"market_close {n}")
    return finish_exit(cfg, p, t, why)

def classify_close(cfg, p, t):
    """Position is flat but the bot did not close it. Decide from the exchange's OWN data what closed it:
    -> ("stop" | "tp" | "closed_outside" | "wait", evidence text).
    1) SELL fill whose orderId == the stop's actualOrderId (algo order query)  -> stop
    2) algo order TRIGGERED / FINISHED                                          -> stop
    3) SELL fill whose orderId == our take-profit order                         -> tp
    4) no SELL fill visible yet (trade list lag)                                -> wait (max 3 ticks)
    5) SELL fills averaging at/below stop +0.5% (STOP_MARKET slippage)          -> stop (estimated)
    6) otherwise                                                                -> closed_outside (really closed by hand)"""
    sym = p["symbol"]
    start = t.get("filled_ms", t.get("placed_ms", now_ms())) - 60_000
    sells = [x for x in user_trades(cfg, sym, start) if str(x.get("side", "")).upper() == "SELL"]
    ids = {str(x["orderId"]) for x in sells}
    s, aid = ("gone", None)
    if t.get("sl"):
        try:
            s, aid = stop_state(cfg, sym, t["sl"])
        except Exception as e:
            t["notes"].append(f"손절 상태 조회 실패 {str(e)[:100]}")
    ev = f"손절주문 상태={t['sl'].get('last_status', s) if t.get('sl') else '없음'}, 체결주문={aid or '-'}, 매도체결 {len(sells)}건"
    if aid and str(aid) in ids:
        return "stop", ev + " (손절 주문 체결과 일치)"
    if s == "triggered":
        return "stop", ev
    if any(str(o) in ids for o in [t.get("tp_oid")] + list(t.get("old_tp_oids") or []) if o):
        return "tp", ev + " (익절 주문 체결과 일치)"
    if not sells:
        t["close_wait"] = t.get("close_wait", 0) + 1
        if t["close_wait"] <= 3:
            return "wait", ev
        return "closed_outside", ev
    fs = fills_summary(cfg, sells, "SELL")
    slx = cur_sl(p, t) if cur_sl(p, t) is not None else p["stop"]
    if fs["qty"] > 0 and fs["avg"] <= slx * 1.005:
        return "stop", ev + f" (평균 매도가 {fs['avg']:g} ≤ 손절가 {slx:g}+0.5% → 손절로 판단)"
    return "closed_outside", ev

def cleanup_leftovers(cfg, p, t):
    """Cancel every still-open scf_ order (limit + algo) that belongs to this proposal. Returns the number cancelled."""
    sym, tag, n = p["symbol"], "_" + p["pid"], 0
    pre = cfg["client_order_prefix"]
    try:
        for o in signed(cfg, "GET", "/fapi/v1/openOrders", {"symbol": sym}):
            c = str(o.get("clientOrderId", ""))
            if o.get("symbol") == sym and c.startswith(pre) and (c.endswith(tag) or (tag + "_") in c):
                cancel_order(cfg, sym, oid=o["orderId"]); n += 1
    except Exception as e:
        t["notes"].append(f"남은 주문 확인 실패 {str(e)[:100]}")
    try:
        for a in signed(cfg, "GET", "/fapi/v1/openAlgoOrders", {"symbol": sym}):
            c = str(a.get("clientAlgoId", ""))
            if a.get("symbol") == sym and c.startswith(pre) and (c.endswith(tag) or (tag + "_") in c):
                cancel_stop(cfg, sym, {"kind": "algo", "id": a["algoId"]}); n += 1
    except HttpError as e:
        if e.code != 404:
            t["notes"].append(f"남은 손절 확인 실패 {str(e)[:100]}")
    except Exception as e:
        t["notes"].append(f"남은 손절 확인 실패 {str(e)[:100]}")
    if n:
        t["notes"].append(f"남은 scf_ 주문 {n}건 취소")
    return n

def close_detected(cfg, p, t):
    """Flat position found while the trade was open: classify (stop/tp/manual), cancel the rest, book from real fills."""
    why, ev = classify_close(cfg, p, t)
    if why == "wait":
        return None
    t["notes"].append("정리 판단: " + ev)
    cancel_protection(cfg, p, t)
    msg = finish_exit(cfg, p, t, why)
    return ("⚠️ " + msg) if why == "closed_outside" else msg

EXIT_LABEL = {"tp": "익절", "stop": "손절", "timeout": "보유시간 초과 정리", "stop_now": "체결 시점에 이미 손절가 아래 → 즉시 정리",
              "tp_now": "체결 시점에 이미 익절가 위 → 즉시 정리", "stopped": "수동 정리", "manual": "봇보드/수동 종료",
              "closed_outside": "봇 밖에서 정리됨(앱 수동?) → 더 이상 관리 안 함"}
EXIT_BOOK_TRIES = 10            # ticks (~10 min) to wait for the SELL fills to show up before using the income ledger
EXIT_RETRY_WAIT = 1.5           # seconds between immediate userTrades retries (selftest sets 0)

def exit_fills(cfg, p, t, start, end=None, tries=3):
    """SELL fills of this trade: userTrades (retried — the list lags the order by a few seconds), then the bot's own market
    close orders (avgPrice/cumQuote from GET order, fee estimated as taker) for any part still missing.
    -> (fills_summary, source 'fills'|'order'|'partial', last fill ms or None)."""
    sym, want = p["symbol"], float(t.get("net_qty") or 0)
    rows = []
    for k in range(max(1, tries)):
        if k and EXIT_RETRY_WAIT:
            time.sleep(EXIT_RETRY_WAIT * k)
        rows = [x for x in user_trades(cfg, sym, start, end) if x.get("side") == "SELL"]
        if want > 0 and sum(float(x["qty"]) for x in rows) >= want * 0.999 - 1e-12:
            break
    src = "fills"
    have = sum(float(x["qty"]) for x in rows)
    if want > 0 and have < want * 0.999 - 1e-12:
        for eo in t.get("exit_orders") or []:
            try:
                o = get_order(cfg, sym, oid=eo["oid"]) if eo.get("oid") else get_order(cfg, sym, cid=eo["cid"])
            except Exception:
                continue
            exq = float(o.get("executedQty") or 0); avg = float(o.get("avgPrice") or 0)
            quote = float(o.get("cumQuote") or 0) or exq * avg
            seen = sum(float(x["qty"]) for x in rows if str(x.get("orderId")) == str(o.get("orderId")))
            miss = exq - seen
            if miss > 1e-12 and quote > 0 and exq > 0:
                px = quote / exq
                rows.append({"side": "SELL", "qty": str(miss), "price": str(px), "quoteQty": str(miss * px),
                             "commission": str(miss * px * cfg["taker_fee"]), "commissionAsset": "USDT", "maker": False,
                             "orderId": o.get("orderId"), "time": int(o.get("updateTime") or eo.get("ms") or now_ms())})
                src = "order"
        if sum(float(x["qty"]) for x in rows) < want * 0.999 - 1e-12:
            src = "partial"
    last = max((int(x.get("time") or 0) for x in rows), default=0) or None
    return fills_summary(cfg, rows, "SELL"), src, last

def income_exit(cfg, sym, start, end=None, rows=None):
    """Exchange-side result of a trade from the income records of this symbol in [start, end]:
    {'realized', 'commission' (<=0), 'funding', 'n', 'last'}  or None when there is no REALIZED_PNL row.
    rows: income-ledger rows (read_income) instead of asking the API."""
    out = {"realized": 0.0, "commission": 0.0, "funding": 0.0, "n": 0, "last": 0}
    end = int(end or now_ms() + 60_000)
    if rows is None:
        rows = []
        for ty in ("REALIZED_PNL", "COMMISSION", "FUNDING_FEE"):
            rows += [dict(r, incomeType=ty) for r in (signed(cfg, "GET", "/fapi/v1/income", {"symbol": sym, "incomeType": ty,
                     "startTime": int(start), "endTime": end, "limit": 1000}) or [])]
    for r in rows:
        if (r.get("symbol") or "") != sym:
            continue
        tm = int(r.get("time") or r.get("time_ms") or 0)
        if not (int(start) <= tm <= end):
            continue
        ty = r.get("incomeType") or r.get("income_type")
        if "income_usdt" in r and r.get("income_usdt") not in ("", None):
            v = float(r["income_usdt"])
        elif (r.get("asset") or "USDT") == "USDT":
            v = float(r.get("income") or 0)
        else:
            continue
        if ty == "REALIZED_PNL":
            out["realized"] += v; out["n"] += 1; out["last"] = max(out["last"], tm)
        elif ty == "COMMISSION":
            out["commission"] += v
        elif ty == "FUNDING_FEE":
            out["funding"] += v
    return out if out["n"] else None

def booking_from_fills(t, fs, funding, src="fills"):
    pnl = fs["quote"] - fs["fee"] - float(t.get("notional") or 0) - float(t.get("entry_fee") or 0) + funding
    b = {"sold_qty": fs["qty"], "proceeds": round(fs["quote"] - fs["fee"], 8), "exit_fee": fs["fee"], "funding_usdt": funding,
         "fees_usdt": round(float(t.get("entry_fee") or 0) + fs["fee"], 8), "exit_px": fs["avg"], "pnl_usdt": round(pnl, 4),
         "exit_src": src}
    b["pnl_pct"] = round(pnl / t["cost"] * 100, 2) if t.get("cost") else 0.0
    return b

def booking_from_income(t, inc):
    """Exit from the exchange's REALIZED_PNL (+ COMMISSION, FUNDING_FEE) when the fills cannot be read. Long only (1x)."""
    qty = float(t.get("net_qty") or 0); fee = -inc["commission"]
    pnl = inc["realized"] - fee + inc["funding"]
    exit_fee = max(0.0, fee - float(t.get("entry_fee") or 0))
    px = float(t.get("fill_px") or 0) + (inc["realized"] / qty if qty else 0)
    b = {"sold_qty": qty, "proceeds": round(float(t.get("notional") or 0) + inc["realized"] - exit_fee, 8), "exit_fee": round(exit_fee, 8),
         "funding_usdt": round(inc["funding"], 8), "fees_usdt": round(fee, 8), "exit_px": round(px, 10) if px > 0 else None,
         "pnl_usdt": round(pnl, 4), "exit_src": "income"}
    b["pnl_pct"] = round(pnl / t["cost"] * 100, 2) if t.get("cost") else 0.0
    return b

def finish_exit(cfg, p, t, why):
    """Book the result from the exchange: SELL fills of this symbol since the entry (retried; the bot's own market close order
    as backup), fees in USDT, FUNDING_FEE income. If the sells are not visible yet the trade waits in 'closing' and is booked
    on a later tick (after EXIT_BOOK_TRIES ticks from the income ledger). An exit price of 0 is never written."""
    sym = p["symbol"]
    start = t.get("placed_ms", t.get("filled_ms", now_ms())) - 60_000
    fs, src, last = exit_fills(cfg, p, t, start, tries=1 if t.get("status") == "closing" else 3)
    want = float(t.get("net_qty") or 0)
    left = None
    if want > 0 and fs["qty"] < want * 0.999 - 1e-12:
        try:
            left = position_info(cfg, sym)["amt"]
        except Exception:
            left = None
        if fs["qty"] <= 0 or not left or left <= 0:       # position gone but its sells are not in the list (yet)
            return exit_pending(cfg, p, t, why, start)
    try:
        funding = funding_paid(cfg, sym, start)
    except Exception as e:
        funding = 0.0; t["notes"].append(f"펀딩 조회 실패 {type(e).__name__}")
    t.update(booking_from_fills(t, fs, funding, src))
    if src == "order":
        t["notes"].append("정리 체결은 주문 기록(avgPrice)으로 계산, 수수료는 추정치 (체결 내역 지연)")
    return exit_done(cfg, p, t, why, last, left)

def exit_done(cfg, p, t, why, last=None, left=None):
    t.update(status="closed", exit_reason=why, exit_ms=int(last or now_ms()))
    for k in ("closing_why", "book_tries"):
        t.pop(k, None)
    left_n = cleanup_leftovers(cfg, p, t)
    extra = ""
    try:
        if left is None:
            left = position_info(cfg, p["symbol"])["amt"]
        if left > 0 and float(t.get("sold_qty") or 0) < t.get("net_qty", 0) - 1e-12:
            extra = f" ⚠️ 거래소에 롱 {left:g} 이 남아 있어요 → 앱에서 확인"
    except Exception:
        pass
    if left_n:
        extra += f" (남아 있던 단타봇 주문 {left_n}건 취소)"
    if t.get("exit_src") == "income":
        extra += " (체결 내역을 못 읽어 거래소 손익 기록으로 계산)"
    px = t.get("exit_px")
    return (f"{p['coin']} {EXIT_LABEL.get(why, why)}: {float(t.get('sold_qty') or 0):g} @ {(f'{px:g}' if px else '?')} → "
            f"손익 ${t['pnl_usdt']:+.2f} ({t['pnl_pct']:+.2f}%, 수수료 ${t['fees_usdt']:.3f}, 펀딩 ${t['funding_usdt']:+.4f}){extra}")

def exit_pending(cfg, p, t, why, start):
    """Sold (or flat) but the fills are not visible: never book exit 0. Retry every tick; after EXIT_BOOK_TRIES use income."""
    first = t.get("status") != "closing"
    t["status"] = "closing"; t["closing_why"] = why; t["book_tries"] = int(t.get("book_tries") or 0) + 1
    t.setdefault("closing_ms", now_ms())
    if t["book_tries"] >= EXIT_BOOK_TRIES:
        try:
            inc = income_exit(cfg, p["symbol"], start)
        except Exception as e:
            inc = None; t["notes"].append(f"income 조회 실패 {type(e).__name__}")
        if inc:
            t.update(booking_from_income(t, inc))
            t["notes"].append("정리 체결 내역이 안 보여 거래소 실현손익(REALIZED_PNL)·수수료·펀딩 기록으로 계산")
            return exit_done(cfg, p, t, why, inc["last"])
    if first:
        t["notes"].append("정리 주문 후 체결 기록 대기")
        return (f"{p['coin']} {EXIT_LABEL.get(why, why)}: 정리했는데 거래소 체결 기록이 아직 안 보여요 → 1분마다 다시 확인해서 "
                f"손익을 적을게요.")
    if t["book_tries"] == EXIT_BOOK_TRIES * 3:
        return (f"⚠️ {p['coin']}: 정리 체결 기록을 {t['book_tries']}분째 못 찾았어요. 손익은 아직 안 적었어요 → "
                f"서버에서 repair-journal 로 확인해 주세요.")
    return None

def live_follow(cfg, st, p):
    t = p["trade"]; sym = p["symbol"]
    if t["status"] == "buy_open":
        o = get_order(cfg, sym, oid=t["buy_order_id"])
        if o["status"] == "FILLED":
            record_fill(cfg, p, t, o); return live_protect(cfg, p, t)
        if o["status"] in ("NEW", "PARTIALLY_FILLED") and now_ms() >= p["valid_ms"]:
            o = cancel_order(cfg, sym, oid=t["buy_order_id"])
        if o["status"] in ("CANCELED", "EXPIRED", "REJECTED", "EXPIRED_IN_MATCH"):
            if record_fill(cfg, p, t, o):
                return f"{p['coin']}: 유효시간 끝, 일부만 체결 → 남은 진입 취소. " + (live_protect(cfg, p, t) or "")
            t.update(status="cancelled", exit_reason="unfilled", exit_ms=now_ms())
            if t.get("wait_status") == "waiting":
                t["wait_status"] = "expired"
                return (f"{p['coin']}: 대기하던 진입가 {p['entry']:g} 지정가가 {kst_str(p['valid_ms'])} KST까지 체결 안 돼서 취소했어요 "
                        f"(승인 때 현재가 {t.get('approval_px')}). 일지에 expired 로 남겨요.")
            return f"{p['coin']}: {kst_str(p['valid_ms'])} 까지 진입가 {p['entry']:g} 에 체결 안 돼서 진입 주문 취소했어요."
        if o["status"] == "FILLED":
            record_fill(cfg, p, t, o); return live_protect(cfg, p, t)
        return None
    if t["status"] == "closing":
        return finish_exit(cfg, p, t, t.get("closing_why") or "closed_outside")
    if t["status"] == "unprotected":
        return live_protect(cfg, p, t)
    if t["status"] == "protected":
        tp = get_order(cfg, sym, oid=t["tp_oid"]) if t.get("tp_oid") else None     # (1.5) None = 익절 꺼둠 (봇보드)
        if tp and tp["status"] == "FILLED":               # take-profit done -> cancel the stop (no OCO on futures)
            cancel_stop(cfg, sym, t.get("sl")); return finish_exit(cfg, p, t, "tp")
        s = stop_state(cfg, sym, t["sl"])[0] if t.get("sl") else ("off" if t.get("sl_off") else "gone")
        amt = position_info(cfg, sym)["amt"]
        if s == "triggered":                              # stop fired -> cancel the take-profit
            try:
                if t.get("tp_oid"):
                    cancel_order(cfg, sym, oid=t["tp_oid"])
            except Exception as e:
                t["notes"].append(f"익절 취소 실패 {str(e)[:100]}")
            if amt > 0 and t.get("trig_wait", 0) < 3:    # market order of the stop not filled yet -> book next tick
                t["trig_wait"] = t.get("trig_wait", 0) + 1
                return None
            return finish_exit(cfg, p, t, "stop")
        if amt <= 0:                                      # flat, but not by the bot: stop (status lag) / TP / really by hand?
            return close_detected(cfg, p, t)
        tp_gone = (tp is not None and tp["status"] in ("CANCELED", "EXPIRED", "REJECTED")) or (tp is None and not t.get("tp_off"))
        if s == "gone" or tp_gone:
            if s == "gone":
                t["sl"] = None
            if tp_gone:
                t["tp_done_qty"] = float(t.get("tp_done_qty") or 0) + float((tp or {}).get("executedQty") or 0)
                if t.get("tp_oid"):
                    t.setdefault("old_tp_oids", []).append(t["tp_oid"])
                t["tp_oid"] = None
            t["status"] = "unprotected"; t["unprot_warned"] = False
            return f"⚠️ {p['coin']}: 손절/익절 주문이 봇 밖에서 취소됐어요 → 다시 걸어요. " + (live_protect(cfg, p, t) or "")
        hold = cfg["max_hold_hours"]
        if hold and now_ms() - t["filled_ms"] >= hold * HOUR_MS:
            f = sym_filters(cfg, sym)
            qty = floor_step(min(own_left(t) - float((tp or {}).get("executedQty", 0) or 0), amt), f["step"])
            return live_market_exit(cfg, p, t, qty, "timeout")
    return None

# ---------------------------------------------------------------- dry-run / hypothetical simulation (5m candles)
def candles_since(cfg, sym, start_ms):
    out, t = [], int(start_ms) - 5 * 60_000
    while True:
        k = klines(cfg, sym, "5m", 1000, t)
        out += k
        if len(k) < 1000:
            return out
        t = k[-1][0] + 1

def simulate(p, start_ms, candles, hold_hours, now):
    """Limit buy at entry valid until p.valid_ms; then first touch of stop/tp (same candle = stop); time stop."""
    fill = None
    for k in candles:
        o_ms, o, h, l, c = k[0], k[1], k[2], k[3], k[4]
        if k[6] < start_ms:
            continue
        if fill is None:
            if o_ms >= p["valid_ms"]:
                break
            if l <= p["entry"]:
                fill = max(o_ms, start_ms)
            else:
                continue
        if hold_hours and o_ms >= fill + hold_hours * HOUR_MS:
            return {"result": "timeout", "fill_ms": fill, "exit_ms": o_ms, "exit_px": o}
        if l <= p["stop"]:
            return {"result": "stop", "fill_ms": fill, "exit_ms": o_ms, "exit_px": p["stop"]}
        if h >= p["tp"]:
            return {"result": "tp", "fill_ms": fill, "exit_ms": o_ms, "exit_px": p["tp"]}
    if fill is None:
        return {"result": "unfilled" if now >= p["valid_ms"] else "pending"}
    return {"result": "open", "fill_ms": fill}

def fee_pct(cfg, result):
    """Round-trip fee % for a simulated trade: maker entry + (maker take-profit | taker stop / time stop)."""
    return (cfg["maker_fee"] + (cfg["maker_fee"] if result == "tp" else cfg["taker_fee"])) * 100

def sim_pnl(cfg, p, r):
    return round(pct(r["exit_px"], p["entry"]) - fee_pct(cfg, r["result"]), 2) if r.get("exit_px") else None

def dry_follow(cfg, st, p):
    t = p["trade"]
    if t["status"] not in ("buy_open", "protected"):
        return None
    sl_px, tp_px = cur_sl(p, t), cur_tp(p, t)               # (1.5) 모의 거래도 봇보드에서 바꾼 값으로
    q = dict(p, stop=sl_px if sl_px is not None else -1.0, tp=tp_px if tp_px is not None else float("inf"))
    r = simulate(q, t["placed_ms"], candles_since(cfg, p["symbol"], t["placed_ms"]), cfg["max_hold_hours"], now_ms())
    msg = None
    if r["result"] == "pending":
        return None
    if r["result"] == "unfilled":
        t.update(status="cancelled", exit_reason="unfilled", exit_ms=now_ms())
        if t.get("wait_status") == "waiting":
            t["wait_status"] = "expired"
            return f"{p['coin']} (모의): 대기하던 진입가 {p['entry']:g} 지정가가 {kst_str(p['valid_ms'])} KST까지 체결 안 돼서 취소."
        return f"{p['coin']} (모의): 유효시간까지 체결 안 돼서 진입 취소."
    if t["status"] == "buy_open":
        qty = t["usdt"] * LEVERAGE / p["entry"]
        t.update(status="protected", filled_ms=r["fill_ms"], fill_px=p["entry"], filled_qty=qty, net_qty=qty, cost=t["usdt"],
                 notional=t["usdt"] * LEVERAGE)
        if t.get("wait_status") == "waiting":
            t["wait_status"] = "waited_fill"
        msg = f"{p['coin']} (모의) 롱 체결 @ {p['entry']:g} → 익절 {(f'{tp_px:g}' if tp_px is not None else '꺼짐')} / 손절 {(f'{sl_px:g}' if sl_px is not None else '꺼짐')} 감시 중"
    if r["result"] in ("tp", "stop", "timeout"):
        pp = sim_pnl(cfg, q, r)
        funding = est_funding(cfg, p["symbol"], t["cost"] * LEVERAGE, r["fill_ms"], r["exit_ms"])
        pnl = t["cost"] * pp / 100 + funding
        t.update(status="closed", exit_reason=r["result"], exit_px=r["exit_px"], exit_ms=r["exit_ms"], sold_qty=t["net_qty"],
                 pnl_usdt=round(pnl, 4), pnl_pct=round(pnl / t["cost"] * 100, 2), funding_usdt=funding,
                 fees_usdt=round(t["cost"] * fee_pct(cfg, r["result"]) / 100, 6))
        label = {"tp": "익절", "stop": "손절", "timeout": "보유시간 초과"}[r["result"]]
        msg = (msg + "\n" if msg else "") + f"{p['coin']} (모의) {label} @ {r['exit_px']:g} → {t['pnl_pct']:+.2f}% (${t['pnl_usdt']:+.2f}, 펀딩 ${funding:+.4f})"
    return msg

def update_hypo(cfg, st):
    """What would have happened if the operator had bought at the proposal time (for every non-refused proposal)."""
    for pid in st["order"]:
        p = st["proposals"][pid]
        if p["decision"] == "refused" or (p.get("hypo") or {}).get("result") in ("unfilled", "tp", "stop", "timeout"):
            continue
        try:
            r = simulate(p, p["created_ms"], candles_since(cfg, p["symbol"], p["created_ms"]), cfg["max_hold_hours"], now_ms())
        except Exception as e:
            log(f"가상 결과 계산 실패 {pid}: {type(e).__name__}"); continue
        r["pnl_pct"] = sim_pnl(cfg, p, r)
        p["hypo"] = r
    st["last_hypo_ms"] = now_ms()

# ---------------------------------------------------------------- follow-up, expiry, journal
def follow_all(cfg, st):
    msgs = []
    for pid in st["order"]:
        p = st["proposals"][pid]
        if p["decision"] is None and now_ms() >= p["valid_ms"]:
            p["decision"] = "expired"; p["decision_ms"] = now_ms(); tg_clear_buttons(cfg, p.get("msg_id"))
            log(f"{pid}: 결정 없이 만료")
        t = p.get("trade")
        if not t or t["status"] not in OPEN_STATES or t["status"] == "sending":
            continue
        try:
            m = (dry_follow if t["mode"] == "dry" else live_follow)(cfg, st, p)
        except Exception as e:
            log(f"{pid} 후속 처리 오류: {e}"); m = None
            if t["status"] == "buy_open" and now_ms() >= p["valid_ms"] + HOUR_MS and t["mode"] == "live":
                m = f"⚠️ {p['coin']}: 매수 주문 정리 중 오류가 계속돼요 → {str(e)[:150]}"
        if m:
            msgs.append(m); log(m)
    for m in msgs:
        tg_send(cfg, f"[{NAME}] {m}")
    if now_ms() - st.get("last_hypo_ms", 0) >= 15 * 60_000:
        update_hypo(cfg, st)
    write_journal(cfg, st)


JCOLS = ["pid", "source", "time_kst", "coin", "price_at_proposal", "entry", "stop", "take_profit", "valid_until_kst", "rr",
         "chg24", "vol_x", "rsi1h", "reason", "decision", "decision_kst", "refusal", "mode", "trade_status", "usdt",
         "filled_kst", "fill_px", "qty", "exit_kst", "exit_px", "exit_reason", "pnl_usdt", "pnl_pct",
         "hypo_result", "hypo_filled_kst", "hypo_closed_kst", "hypo_pnl_pct", "ext_id",
         "market", "side", "leverage", "fees_usdt", "funding_usdt", "entry_maker", "funding_rate_at_proposal",
         "approval_px", "wait_reason", "wait_status", "auto", "gross_usdt",
         "manual_edit", "stop_live", "take_profit_live", "edit_log"]     # (1.5) 봇보드/수동 주문 수정 표시 (3파전 통계에서 구분용)

def journal_rows(st):
    rows = []
    for pid in st["order"]:
        p = st["proposals"][pid]; t = p.get("trade") or {}; h = p.get("hypo") or {}; m = p.get("metrics") or {}
        rows.append({"pid": pid, "source": p["src"], "time_kst": iso(p["created_ms"]), "coin": p["coin"],
                     "price_at_proposal": p.get("price"), "entry": p["entry"], "stop": p["stop"], "take_profit": p["tp"],
                     "valid_until_kst": iso(p["valid_ms"]), "rr": p.get("rr", ""), "chg24": m.get("chg24", ""),
                     "vol_x": m.get("vol_x", ""), "rsi1h": m.get("rsi1h", ""), "reason": p.get("reason", ""),
                     "decision": p["decision"] or "pending", "decision_kst": iso(p["decision_ms"]), "refusal": p.get("refusal", ""),
                     "mode": t.get("mode", ""), "trade_status": t.get("status", ""), "usdt": t.get("usdt", ""),
                     "filled_kst": iso(t.get("filled_ms")), "fill_px": t.get("fill_px", ""), "qty": t.get("filled_qty", ""),
                     "exit_kst": iso(t.get("exit_ms")), "exit_px": t.get("exit_px", ""), "exit_reason": t.get("exit_reason", ""),
                     "pnl_usdt": t.get("pnl_usdt", ""), "pnl_pct": t.get("pnl_pct", ""),
                     "hypo_result": h.get("result", ""), "hypo_filled_kst": iso(h.get("fill_ms")),
                     "hypo_closed_kst": iso(h.get("exit_ms")), "hypo_pnl_pct": h.get("pnl_pct", ""), "ext_id": p.get("ext_id") or "",
                     "market": t.get("market", "usdtm"), "side": t.get("side", "LONG"), "leverage": t.get("leverage", LEVERAGE),
                     "fees_usdt": t.get("fees_usdt", ""), "funding_usdt": t.get("funding_usdt", ""),
                     "entry_maker": t.get("entry_maker", ""), "funding_rate_at_proposal": p.get("funding_rate", ""),
                     "approval_px": t.get("approval_px", ""), "wait_reason": t.get("wait_reason", ""),
                     "wait_status": t.get("wait_status", ""), "auto": p.get("auto") or "", "gross_usdt": trade_gross(t),
                     **edit_cols(p, t)})
    return rows

def trade_gross(t):
    """P&L before fees and funding (= net P&L + fees - funding), '' if the trade is not booked."""
    if not isinstance(t.get("pnl_usdt"), (int, float)):
        return ""
    return round(t["pnl_usdt"] + float(t.get("fees_usdt") or 0) - float(t.get("funding_usdt") or 0), 4)

def write_journal(cfg, st):
    tmp = journal_path(cfg) + ".tmp"
    with open(tmp, "w", newline="", encoding="utf-8-sig") as f:   # utf-8-sig: opens correctly in Korean Excel
        w = csv.DictWriter(f, fieldnames=JCOLS); w.writeheader(); w.writerows(journal_rows(st))
    os.replace(tmp, journal_path(cfg))

# ---------------------------------------------------------------- (1.4) manual close of one trade (CLI / botboard button)
CLOSE_LOCK_WAIT = 45                # seconds to wait for tick/run to release the state lock (botboard waits up to 90 s)

def find_open_trade(st, key):
    """PID (exact) or COIN (only if exactly one open trade of it). -> (proposal, None) | (None, Korean error)."""
    key = (key or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9]{1,40}", key):
        return None, "사용법: python3 scalpbot_futures.py close PID|COIN   (예: close A2611100903NXPC 또는 close NXPC)"
    props = st.get("proposals") or {}
    if key in props:
        p = props[key]; t = p.get("trade") or {}
        if t.get("status") in OPEN_STATES:
            return p, None
        return None, f"{key} ({p.get('coin')}): 진행 중인 거래가 아니에요 (상태: {t.get('status') or '주문 없음'}). 아무것도 안 바꿨어요."
    c = key.upper()
    if c.endswith("USDT") and len(c) > 4:
        c = c[:-4]
    m = [props[pid] for pid in st.get("order") or [] if pid in props and props[pid].get("coin", "").upper() == c
         and (props[pid].get("trade") or {}).get("status") in OPEN_STATES]
    if not m:
        return None, f"{key}: 진행 중인 단타 거래가 없어요 (pid 나 코인을 확인해 주세요). 아무것도 안 바꿨어요."
    if len(m) > 1:
        return None, (f"{c}: 진행 중인 거래가 {len(m)}건이에요 → pid 로 하나를 골라 주세요: "
                      + ", ".join(f"{p['pid']}({p['trade']['status']})" for p in m) + ". 아무것도 안 바꿨어요.")
    return m[0], None

def dry_manual_close(cfg, p, t):
    """Dry trade: unfilled -> cancelled; filled -> closed at the current price (maker entry + taker exit fee, est. funding)."""
    if t["status"] == "buy_open":
        t.update(status="cancelled", exit_reason="manual", exit_ms=now_ms())
        if t.get("wait_status") == "waiting":
            t["wait_status"] = "stopped"
        return f"{p['coin']} (모의) 미체결 진입 취소 (봇보드/수동 종료)."
    px = price(cfg, p["symbol"]); fill = float(t.get("fill_px") or p["entry"]); cost = float(t.get("cost") or t.get("usdt") or 0)
    pp = round(pct(px, fill) - fee_pct(cfg, "manual"), 2)
    funding = est_funding(cfg, p["symbol"], cost * LEVERAGE, t.get("filled_ms") or t.get("placed_ms") or now_ms(), now_ms())
    pnl = cost * pp / 100 + funding
    t.update(status="closed", exit_reason="manual", exit_px=px, exit_ms=now_ms(), sold_qty=t.get("net_qty"), pnl_usdt=round(pnl, 4),
             pnl_pct=round(pnl / cost * 100, 2) if cost else 0.0, funding_usdt=funding, fees_usdt=round(cost * fee_pct(cfg, "manual") / 100, 6))
    return f"{p['coin']} (모의) 봇보드/수동 종료 @ {px:g} → {t['pnl_pct']:+.2f}% (${t['pnl_usdt']:+.2f}, 펀딩 ${funding:+.4f})"

def manual_close_trade(cfg, st, p):
    """Close this trade now. Never calls ensure_trade_mode / prepare (no leverage change on a symbol with a position).
    Only the bot's own quantity is sold (reduceOnly); a trade already in 'closing' gets no second order."""
    t = p["trade"]; sym = p["symbol"]
    if t["mode"] == "dry":
        return dry_manual_close(cfg, p, t)
    if t["status"] == "closing":
        return (finish_exit(cfg, p, t, t.get("closing_why") or "manual")
                or f"{p['coin']}: 이미 정리 주문이 나갔고 거래소 체결 기록을 확인 중이에요 (새 주문 안 냄).")
    if t["status"] == "buy_open":
        o = cancel_order(cfg, sym, oid=t["buy_order_id"])
        if not record_fill(cfg, p, t, o):
            t.update(status="cancelled", exit_reason="manual", exit_ms=now_ms())
            if t.get("wait_status") == "waiting":
                t["wait_status"] = "stopped"
            return f"{p['coin']}: 미체결 진입 주문을 취소했어요 (봇보드/수동 종료, 체결 0)."
        t["notes"].append("봇보드/수동 종료: 진입 취소, 체결분 정리")
    f = sym_filters(cfg, sym)
    if t.get("sl"):
        try:
            s_, _ = stop_state(cfg, sym, t["sl"])
        except Exception:
            s_ = None
        if s_ == "triggered":                             # the stop already fired -> book it as a stop, no new order
            cancel_protection(cfg, p, t)
            return finish_exit(cfg, p, t, "stop") or f"{p['coin']}: 손절이 이미 체결됐어요 → 체결 기록 확인 중 (새 주문 안 냄)."
    cancel_protection(cfg, p, t)                          # stop-loss + take-profit first, then sell
    tp_exec = 0.0
    if t.get("tp_oid"):
        try:
            tp_exec = float(get_order(cfg, sym, oid=t["tp_oid"]).get("executedQty") or 0)
        except Exception:
            tp_exec = 0.0
    have = max(0.0, position_info(cfg, sym)["amt"])
    own = own_left(t) - tp_exec
    qty = floor_step(min(own, have), f["step"])
    t["notes"].append("봇보드/수동 종료 요청")
    if qty <= 0:                                          # nothing of ours left on the exchange -> existing close booking
        return (close_detected(cfg, p, t)
                or f"{p['coin']}: 거래소 포지션이 이미 없어요 → 체결 기록을 확인해서 1분 tick 이 정리해요 (새 주문 안 냄).")
    n = len([x for x in t["notes"] if x.startswith("market_close")]) + 1
    c = cid(cfg, "X", p["pid"], n)
    r = place_market(cfg, f, "SELL", qty, c, reduce_only=True) or {}
    t.setdefault("exit_orders", []).append({"oid": r.get("orderId"), "cid": c, "qty": qty, "ms": now_ms()})
    t["notes"].append(f"market_close {n}")
    return finish_exit(cfg, p, t, "manual")

def cmd_close(cfg, args):
    key = args[0] if args else ""
    if not re.fullmatch(r"[A-Za-z0-9]{1,40}", key.strip()):
        sys.exit("사용법: python3 scalpbot_futures.py close PID|COIN   (예: close A2611100903NXPC 또는 close NXPC)")
    with Lock(CLOSE_LOCK_WAIT) as ok:
        if not ok:
            sys.exit(f"{key}: 다른 실행(tick/run)이 아직 진행 중이라 잠금을 못 잡았어요. 주문은 안 냈어요. 1분 뒤 다시 해 주세요.")
        st = load_state(cfg)
        p, err = find_open_trade(st, key)
        if err:
            sys.exit(err)
        if p["trade"]["status"] == "sending":
            sys.exit(f"{p['coin']}: 진입 주문을 보내는 중이에요. 1분 뒤 다시 해 주세요. 아무것도 안 바꿨어요.")
        try:
            text = manual_close_trade(cfg, st, p)
        finally:
            save_json(state_path(cfg), st)               # also on errors: cancelled protection / a sent order is never forgotten
            try:
                write_journal(cfg, st)
            except Exception as e:
                log(f"일지 저장 실패: {type(e).__name__}")
    msg = f"🖐 {p['pid']} {text}"
    log(msg)
    if tg_enabled(cfg):
        tg_send(cfg, f"[{NAME}] {msg}")
    return msg

# ---------------------------------------------------------------- (1.5) order management (봇보드 '관리' 창 / CLI `order`)
# 진입 주문 취소 · 익절가/손절가 수정 · 익절만/손절만 취소. 모두 이 봇의 잠금·상태·주문 함수로만 처리해서
# 상태 파일 · 바이낸스 주문 · 일지가 같이 바뀌어요. 제안 원래 값(p["stop"]/p["tp"])은 그대로 두고 (가상 A 계산·3파전용)
# 실제 거래 값은 trade 의 sl_live / tp_live 에 적어요. 수정마다 trade["edits"] 에 (KST 시각, 이전 → 새 값) 기록.
ORDER_ACTIONS = ("preview", "set", "cancel-entry", "cancel-tp", "cancel-sl")
EDIT_MIN_R = 1.3                      # 익절이 1.3R 보다 작으면 경고 (규칙 A)
EDIT_PX_BAND = (0.2, 5.0)             # 진입가 대비 0.2배 ~ 5배 밖 가격은 오타로 보고 거부
EDIT_SL_NEAR_PCT = 0.3                # 현재가와 손절가가 0.3% 안이면 경고 (바로 걸릴 수 있음)

def own_left(t):
    """Bot's own quantity still open (net - sold - part of replaced take-profits that already filled)."""
    return float(t.get("net_qty") or 0) - float(t.get("sold_qty") or 0) - float(t.get("tp_done_qty") or 0)

def cur_tp(p, t=None):
    t = p.get("trade") or {} if t is None else t
    if t.get("tp_off"):
        return None
    return float(t["tp_live"]) if t.get("tp_live") else float(p["tp"])

def cur_sl(p, t=None):
    t = p.get("trade") or {} if t is None else t
    if t.get("sl_off"):
        return None
    return float(t["sl_live"]) if t.get("sl_live") else float(p["stop"])

def edit_cols(p, t):
    e = t.get("edits") or []
    if not e:
        return {"manual_edit": "", "stop_live": "", "take_profit_live": "", "edit_log": ""}
    sl, tp = cur_sl(p, t), cur_tp(p, t)
    return {"manual_edit": len(e), "stop_live": "off" if sl is None else sl, "take_profit_live": "off" if tp is None else tp,
            "edit_log": "; ".join(f"{x.get('kst', '')[5:16]} {x.get('what', '')}" for x in e)[:600]}

class OrderErr(Exception):
    pass

def round_tick(x, tick):
    if tick <= 0:
        return float(x)
    return float(fmt_num(round(float(x) / tick) * tick, tick))

def edit_basis(p, t):
    return float(t.get("fill_px") or p["entry"])

def plan_edit(p, t, new_tp, new_sl, mark, tick):
    """Validate + round. new_tp/new_sl: float | None (keep). -> dict (rounded values, %, R, warnings). Raises OrderErr."""
    filled = t["status"] in ("protected", "unprotected")
    if t["status"] not in ("buy_open", "protected", "unprotected"):
        raise OrderErr(f"{p['coin']}: 지금 상태({t['status']})에서는 수정할 수 없어요.")
    if new_tp is None and new_sl is None:
        raise OrderErr("바꿀 익절가나 손절가를 넣어 주세요.")
    e = edit_basis(p, t)
    out = {"pid": p["pid"], "coin": p["coin"], "status": t["status"], "mode": t.get("mode"), "entry": e, "mark": mark,
           "tick": tick, "old_tp": cur_tp(p, t), "old_sl": cur_sl(p, t), "orig_tp": p["tp"], "orig_sl": p["stop"], "warnings": []}
    for k, v in (("tp", new_tp), ("sl", new_sl)):
        if v is None:
            continue
        if not isinstance(v, (int, float)) or v != v or v <= 0 or v in (float("inf"),):
            raise OrderErr(f"{'익절가' if k == 'tp' else '손절가'}: 0 보다 큰 숫자를 넣어 주세요.")
        if not EDIT_PX_BAND[0] * e <= v <= EDIT_PX_BAND[1] * e:
            raise OrderErr(f"{'익절가' if k == 'tp' else '손절가'} {v:g} 가 진입가 {e:g} 와 너무 달라요 (오타?). 아무것도 안 바꿨어요.")
    tp = round_tick(new_tp, tick) if new_tp is not None else out["old_tp"]
    sl = round_tick(new_sl, tick) if new_sl is not None else out["old_sl"]
    if new_tp is not None and abs(tp - new_tp) > 1e-12:
        out["warnings"].append(f"익절가를 호가 단위({fmt_num(tick, tick)})에 맞춰 {tp:g} 로 맞췄어요.")
    if new_sl is not None and abs(sl - new_sl) > 1e-12:
        out["warnings"].append(f"손절가를 호가 단위({fmt_num(tick, tick)})에 맞춰 {sl:g} 로 맞췄어요.")
    ref, ref_name = (mark, "현재가") if filled else (e, "진입가")
    if sl is not None and sl >= ref:
        raise OrderErr(f"롱 전용: 손절가 {sl:g} 는 {ref_name} {ref:g} 보다 낮아야 해요. 아무것도 안 바꿨어요.")
    if tp is not None and tp <= ref:
        raise OrderErr(f"롱 전용: 익절가 {tp:g} 는 {ref_name} {ref:g} 보다 높아야 해요. 아무것도 안 바꿨어요.")
    if not filled and mark and sl is not None and mark <= sl:
        out["warnings"].append(f"현재가 {mark:g} 가 이미 새 손절가 아래예요 → 체결되면 바로 정리될 수 있어요.")
    if filled and sl is not None and (mark - sl) / mark * 100 < EDIT_SL_NEAR_PCT:
        out["warnings"].append(f"손절가가 현재가와 {EDIT_SL_NEAR_PCT}% 안이에요 → 곧 걸릴 수 있어요.")
    out.update(tp=tp, sl=sl, tp_pct=round(pct(tp, e), 2) if tp is not None else None,
               sl_pct=round(pct(sl, e), 2) if sl is not None else None)
    r = (e - sl) if sl is not None else None
    out["r_mult"] = round((tp - e) / r, 2) if (tp is not None and r and r > 0) else None
    if sl is not None and sl >= e:
        out["warnings"].append("손절가가 진입가 이상이에요 (이익 보전 손절) → R 배수는 계산 안 해요.")
    if out["r_mult"] is not None and out["r_mult"] < EDIT_MIN_R:
        out["warnings"].append(f"익절이 {out['r_mult']}R 이에요 (규칙 A 기준 {EDIT_MIN_R}R 미만).")
    if sl is None:
        out["warnings"].append("손절이 꺼져 있어요 → 가격이 내려가도 거래소가 자동으로 정리하지 않아요.")
    out["changes"] = {k: [out["old_" + k], out[k]] for k in ("tp", "sl") if (new_tp if k == "tp" else new_sl) is not None
                      and out["old_" + k] != out[k]}
    return out

def log_edit(t, action, old, new, src, mark=None):
    names = {"tp": "익절", "sl": "손절"}
    what = action if action in ("cancel-entry",) else ", ".join(
        f"{names[k]} {('off' if old.get(k) is None else f'{old[k]:g}')}→{('off' if new.get(k) is None else f'{new[k]:g}')}" for k in new)
    t.setdefault("edits", []).append({"ms": now_ms(), "kst": now_kst().strftime("%Y-%m-%d %H:%M:%S KST"), "action": action,
                                      "old": old, "new": new, "src": src, "mark": mark, "what": what})
    t["manual_edit"] = True
    return what

def _tp_cancel(cfg, p, t):
    """Cancel the bot's take-profit. -> executed qty of it. Raises OrderErr if it already filled completely."""
    oid = t.get("tp_oid")
    if not oid:
        return 0.0
    o = cancel_order(cfg, p["symbol"], oid=oid)
    exq = float(o.get("executedQty") or 0)
    if o.get("status") == "FILLED":
        raise OrderErr(f"{p['coin']}: 익절 주문이 방금 체결됐어요 → 1분 tick 이 익절로 정리해요. 아무것도 안 바꿨어요.")
    if o.get("status") in ("NEW", "PARTIALLY_FILLED"):
        raise OrderErr(f"{p['coin']}: 익절 주문 취소가 확인되지 않아요 (상태 {o.get('status')}). 아무것도 안 바꿨어요.")
    t["tp_done_qty"] = float(t.get("tp_done_qty") or 0) + exq
    t.setdefault("old_tp_oids", []).append(oid); t["tp_oid"] = None
    if exq > 0:
        t["notes"].append(f"익절 일부 체결 {exq:g} 후 주문 교체")
    return exq

def _live_guard(cfg, p, t):
    """Before touching protection: stop not fired, take-profit not filled, position still there. -> position qty."""
    sym = p["symbol"]
    if t.get("sl"):
        s_, _ = stop_state(cfg, sym, dict(t["sl"]))   # copy: a refused request leaves the state file as it was
        if s_ == "triggered":
            raise OrderErr(f"{p['coin']}: 손절이 이미 발동됐어요 → 1분 tick 이 손절로 정리해요. 아무것도 안 바꿨어요.")
    if t.get("tp_oid"):
        o = get_order(cfg, sym, oid=t["tp_oid"])
        if o.get("status") == "FILLED":
            raise OrderErr(f"{p['coin']}: 익절이 이미 체결됐어요 → 1분 tick 이 익절로 정리해요. 아무것도 안 바꿨어요.")
    have = max(0.0, position_info(cfg, sym)["amt"])
    if have <= 0:
        raise OrderErr(f"{p['coin']}: 거래소 포지션이 없어요 (앱에서 정리?) → 1분 tick 이 확인해서 정리 기록해요. 아무것도 안 바꿨어요.")
    return have

def live_apply_levels(cfg, p, t, plan):
    """Filled live trade: stop = place NEW first, then cancel the old one (never unprotected; if the old one cannot be
    cancelled the new one is cancelled again -> no duplicate). Take-profit = cancel old (partial fill counted) -> place new
    LIMIT reduceOnly post-only; if Binance refuses the new one the old price is put back. Quantity = bot's own qty only."""
    sym = p["symbol"]; f = sym_filters(cfg, sym)
    have = _live_guard(cfg, p, t)
    qty = floor_step(min(own_left(t), have), f["step"])
    if qty <= 0:
        raise OrderErr(f"{p['coin']}: 봇 수량이 남아 있지 않아요. 아무것도 안 바꿨어요.")
    done = []
    if "sl" in plan["changes"]:
        t["prot_try"] = t.get("prot_try", 0) + 1
        try:
            new = place_stop(cfg, f, "SELL", qty, plan["sl"], cid(cfg, "S", p["pid"], t["prot_try"]))
        except HttpError as e:
            if e.api_code == -2021:
                raise OrderErr(f"{p['coin']}: 새 손절가 {plan['sl']:g} 가 현재가에서 바로 발동되는 가격이라 거래소가 거절했어요. 아무것도 안 바꿨어요.")
            raise OrderErr(f"{p['coin']}: 새 손절 주문 실패 ({e.body[:150]}). 기존 손절 그대로예요.")
        old = t.get("sl")
        if old:
            try:
                cancel_stop(cfg, sym, old)
                s_, _ = stop_state(cfg, sym, old)
            except Exception as e:
                cancel_stop(cfg, sym, new)
                raise OrderErr(f"{p['coin']}: 기존 손절 취소 실패 ({str(e)[:120]}) → 새 손절도 취소했어요. 기존 손절 그대로예요.")
            if s_ == "triggered":
                cancel_stop(cfg, sym, new)
                raise OrderErr(f"{p['coin']}: 바꾸는 사이 기존 손절이 발동됐어요 → 새 손절은 취소, 1분 tick 이 손절로 정리해요.")
        t["sl"] = new; t["sl_live"] = plan["sl"]; t.pop("sl_off", None)
        done.append("sl")
    if "tp" in plan["changes"]:
        old_px = plan["old_tp"]
        exq = _tp_cancel(cfg, p, t)
        q2 = floor_step(min(own_left(t), max(0.0, position_info(cfg, sym)["amt"])), f["step"]) if exq > 0 else qty
        if q2 <= 0:
            raise OrderErr(f"{p['coin']}: 익절이 체결돼서 남은 수량이 없어요 → 1분 tick 이 정리해요.")
        t["prot_try"] = t.get("prot_try", 0) + 1
        err = None
        try:
            r, _ = place_limit(cfg, f, "SELL", q2, plan["tp"], cid(cfg, "T", p["pid"], t["prot_try"]), reduce_only=True,
                               post_only=True, taker_fallback=False)
            if r is None:
                err = f"새 익절가 {plan['tp']:g} 가 지금 바로 체결되는 가격이라 거래소가 거절했어요 (post-only)."
        except HttpError as e:
            r, err = None, f"새 익절 주문 실패 ({e.body[:150]})."
        if r is None:
            t["status"] = "unprotected"; t["unprot_warned"] = False      # tick 이 cur_tp(이전 값)로 다시 걸어요
            if old_px is None:
                t["tp_off"] = True; t["status"] = "protected" if (t.get("sl") or t.get("sl_off")) else "unprotected"
            raise OrderErr(f"{p['coin']}: {err} 이전 익절가 {(f'{old_px:g}' if old_px is not None else '(꺼짐)')} 로 1분 안에 다시 걸어요."
                           + (" (손절 변경은 적용됨)" if done else ""))
        t["tp_oid"] = r["orderId"]; t["tp_live"] = plan["tp"]; t.pop("tp_off", None)
        done.append("tp")
    if (t.get("sl") or t.get("sl_off")) and (t.get("tp_oid") or t.get("tp_off")):
        t.update(status="protected", prot_qty=qty, unprot_warned=False)
    return done

def order_action(cfg, st, p, action, new_tp=None, new_sl=None, src="cli"):
    """-> (message, info dict). Raises OrderErr (nothing changed, or exactly what the message says)."""
    t = p["trade"]; sym = p["symbol"]; live = t["mode"] != "dry"
    if t["status"] in ("sending", "closing"):
        raise OrderErr(f"{p['coin']}: {'진입 주문을 보내는 중' if t['status'] == 'sending' else '정리 중'}이에요. 1분 뒤 다시 해 주세요.")
    if action == "cancel-entry":
        if t["status"] != "buy_open":
            raise OrderErr(f"{p['coin']}: 이미 체결된 거래예요 → 진입 취소 대신 '종료' 를 써 주세요. 아무것도 안 바꿨어요.")
        log_edit(t, "cancel-entry", {}, {}, src)
        msg = manual_close_trade(cfg, st, p)
        return msg, {"action": action}
    if action in ("cancel-tp", "cancel-sl"):
        k = "tp" if action == "cancel-tp" else "sl"
        old = {"tp": cur_tp(p, t), "sl": cur_sl(p, t)}
        if old[k] is None:
            raise OrderErr(f"{p['coin']}: {'익절' if k == 'tp' else '손절'}이 이미 꺼져 있어요.")
        if t["status"] in ("protected", "unprotected") and live:
            _live_guard(cfg, p, t)
            if k == "tp":
                _tp_cancel(cfg, p, t)
            elif t.get("sl"):
                cancel_stop(cfg, sym, t["sl"])
                s_, _ = stop_state(cfg, sym, t["sl"])
                if s_ == "triggered":
                    raise OrderErr(f"{p['coin']}: 취소하는 사이 손절이 발동됐어요 → 1분 tick 이 손절로 정리해요.")
                t["sl"] = None
        t[k + "_off"] = True
        if t["status"] == "unprotected" and (t.get("sl") or t.get("sl_off")) and (t.get("tp_oid") or t.get("tp_off")):
            t["status"] = "protected"
        what = log_edit(t, action, {k: old[k]}, {k: None}, src)
        warn = " ⚠️ 손절 없음: 가격이 내려가도 거래소가 자동 정리하지 않아요. 다시 걸려면 손절가를 넣어 저장하세요." if k == "sl" else ""
        return f"{p['coin']} {'(모의) ' if not live else ''}{what} (봇보드/수동){warn}", {"action": action}
    # set / preview
    if live and t["status"] in ("protected", "unprotected"):
        _live_guard(cfg, p, t)                            # stop fired / TP filled / flat -> say so first (read-only)
    mark = price(cfg, sym)
    tick = float(sym_filters(cfg, sym)["tick"]) if live else float((sym_filters(cfg, sym) or {}).get("tick") or 0)
    plan = plan_edit(p, t, new_tp, new_sl, mark, tick)
    if action == "preview":
        return "미리보기", plan
    resync = False
    if not plan["changes"]:
        if not (live and t["status"] in ("protected", "unprotected")):
            raise OrderErr(f"{p['coin']}: 지금 값과 같아요. 아무것도 안 바꿨어요.")
        # same value: re-place the exchange order(s) with the bot's value (fixes an edit made in the Binance app)
        plan["changes"] = {k: [plan["old_" + k], plan[k]] for k, v in (("tp", new_tp), ("sl", new_sl)) if v is not None and plan[k] is not None}
        resync = True
    old = {k: v[0] for k, v in plan["changes"].items()}; new = {k: v[1] for k, v in plan["changes"].items()}
    if t["status"] == "buy_open" or not live:
        for k, v in new.items():
            t[("tp" if k == "tp" else "sl") + "_live"] = v; t.pop(k + "_off", None)
        what = log_edit(t, "set", old, new, src, mark)
        when = " (체결되면 이 값으로 걸어요)" if t["status"] == "buy_open" else ""
        return f"{p['coin']} {'(모의) ' if not live else ''}{what}{when}", plan
    try:
        done = live_apply_levels(cfg, p, t, plan)
    except OrderErr:
        raise
    what = log_edit(t, "set", {k: old[k] for k in done}, {k: new[k] for k in done}, src, mark)
    return f"{p['coin']} {what} ({'같은 값으로 거래소 주문을 다시 걸었어요 (앱 수정 되돌림)' if resync else '거래소 주문 교체 완료'}, 봇 수량만 reduceOnly)", plan

def _parse_px(args, flag):
    if flag not in args:
        return None
    i = args.index(flag)
    try:
        v = float(args[i + 1])
    except (IndexError, ValueError):
        raise OrderErr(f"{flag} 뒤에 숫자를 넣어 주세요.")
    return v

def cmd_order(cfg, args):
    """order PID ACTION [--tp X] [--sl Y] [--src botboard]  -> one JSON line {ok, message, plan}. Exit 1 on refusal."""
    def out(ok, msg, plan=None):
        print(json.dumps({"ok": ok, "message": msg, "plan": plan}, ensure_ascii=False, default=str))
        if not ok:
            sys.exit(1)
        return msg
    if len(args) < 2 or args[1] not in ORDER_ACTIONS or not re.fullmatch(r"[A-Za-z0-9]{1,40}", args[0]):
        return out(False, "사용법: order PID preview|set|cancel-entry|cancel-tp|cancel-sl [--tp 가격] [--sl 가격]")
    key, action = args[0], args[1]
    src = "botboard" if "--src" in args and args[args.index("--src") + 1:args.index("--src") + 2] == ["botboard"] else "cli"
    try:
        new_tp, new_sl = _parse_px(args, "--tp"), _parse_px(args, "--sl")
    except OrderErr as e:
        return out(False, str(e))
    if action == "preview":
        st = load_state(cfg)
        p, err = find_open_trade(st, key)
        if err:
            return out(False, err)
        try:
            _, plan = order_action(cfg, st, p, "preview", new_tp, new_sl, src)    # read-only: no lock, no save
        except OrderErr as e:
            return out(False, str(e))
        except Exception as e:
            return out(False, f"확인 중 오류: {type(e).__name__}: {str(e)[:200]} (아무것도 안 바꿨어요)")
        return out(True, "미리보기 (아직 아무것도 안 바꿨어요)", plan)
    with Lock(CLOSE_LOCK_WAIT) as ok:
        if not ok:
            return out(False, f"{key}: 다른 실행(tick/run)이 아직 진행 중이라 잠금을 못 잡았어요. 아무것도 안 바꿨어요. 1분 뒤 다시 해 주세요.")
        st = load_state(cfg)
        p, err = find_open_trade(st, key)
        if err:
            return out(False, err)
        res, plan, okk = None, None, True
        try:
            res, plan = order_action(cfg, st, p, action, new_tp, new_sl, src)
        except OrderErr as e:
            res, okk = str(e), False
        except Exception as e:                           # exchange error mid-way: state (incl. any placed order) is saved below
            res, okk = (f"{p['coin']}: 처리 중 거래소 오류 {type(e).__name__}: {str(e)[:200]} → 상태는 저장했어요. "
                        f"봇보드를 새로고침해서 손절·익절을 확인해 주세요 (1분 tick 이 빠진 보호 주문을 다시 걸어요)."), False
            if p["trade"]["status"] == "protected" and (not p["trade"].get("sl") and not p["trade"].get("sl_off")
                                                         or not p["trade"].get("tp_oid") and not p["trade"].get("tp_off")):
                p["trade"]["status"] = "unprotected"; p["trade"]["unprot_warned"] = False
        finally:
            save_json(state_path(cfg), st)               # also on errors: a placed/cancelled order is never forgotten
            try:
                write_journal(cfg, st)
            except Exception as e:
                log(f"일지 저장 실패: {type(e).__name__}")
    msg = f"✏️ {p['pid']} {res}"
    log(msg)
    if okk and tg_enabled(cfg):
        tg_try(cfg, "sendMessage", {"chat_id": cfg["telegram_chat_id"], "text": f"[{NAME}] {msg}"})
    return out(okk, msg, plan)

# ---- (1.5) 바이낸스 주문 vs 봇 상태 비교 (tick 마다, 결과는 order_sync.json → 봇보드 ⚠️ 표시)
SYNC_FILE = "order_sync.json"
SYNC_EVERY_MS = 60_000

def _same(a, b, tick):
    try:
        return abs(float(a) - float(b)) <= max(tick, 1e-12) * 0.5 + 1e-12
    except (TypeError, ValueError):
        return False

def order_sync_one(cfg, p, t, opens, algos, amt):
    """Issues (Korean) for one live open trade, from the exchange's open orders / algo orders / position."""
    pre = cfg["client_order_prefix"]; tag = "_" + p["pid"]
    try:
        tick = float(sym_filters(cfg, p["symbol"])["tick"])
    except Exception:
        tick = 0.0
    mine = lambda c: str(c or "").startswith(pre) and (str(c).endswith(tag) or (tag + "_") in str(c) or (tag + "g") in str(c))
    issues, ex = [], {"tp": None, "sl": None, "other": []}
    if t["status"] == "buy_open":
        o = next((o for o in opens if str(o.get("orderId")) == str(t.get("buy_order_id"))), None)
        if not o:
            issues.append("진입 주문이 거래소 미체결 목록에 없어요 (체결/앱에서 취소?) → tick 이 확인 중")
        elif not _same(o.get("price"), p["entry"], tick):
            issues.append(f"진입가가 달라요: 거래소 {float(o['price']):g} / 봇 {p['entry']:g} (앱에서 수정?)")
    else:
        tpx, slx = cur_tp(p, t), cur_sl(p, t)
        o = next((o for o in opens if t.get("tp_oid") and str(o.get("orderId")) == str(t["tp_oid"])), None)
        if o:
            ex["tp"] = {"price": float(o.get("price") or 0), "qty": float(o.get("origQty") or 0) - float(o.get("executedQty") or 0)}
            if tpx is not None and not _same(o.get("price"), tpx, tick):
                issues.append(f"익절가가 달라요: 거래소 {float(o['price']):g} / 봇 {tpx:g} (앱에서 수정?)")
        elif tpx is not None:
            issues.append("봇 익절 주문이 거래소에 없어요 (앱에서 취소/체결?)")
        a = next((a for a in algos if t.get("sl") and str(a.get("algoId")) == str(t["sl"].get("id"))), None)
        if not a and t.get("sl") and t["sl"].get("kind") == "legacy":
            a = next((o for o in opens if str(o.get("orderId")) == str(t["sl"].get("id"))), None)
        if a:
            trig = a.get("triggerPrice") or a.get("stopPrice")
            ex["sl"] = {"trigger": float(trig or 0), "qty": float(a.get("quantity") or a.get("origQty") or 0)}
            if slx is not None and not _same(trig, slx, tick):
                issues.append(f"손절가가 달라요: 거래소 {float(trig):g} / 봇 {slx:g} (앱에서 수정?)")
        elif slx is not None:
            issues.append("봇 손절 주문이 거래소에 없어요 (앱에서 취소?)")
        own = own_left(t)
        if amt <= 0:
            issues.append("거래소 포지션이 없어요 (정리됨?) → tick 이 확인 중")
        elif amt > own * 1.001 + 1e-12:
            issues.append(f"거래소 포지션 {amt:g} > 봇 수량 {own:g} (앱에서 추가 매수?)")
        elif amt < own * 0.999 - 1e-12:
            issues.append(f"거래소 포지션 {amt:g} < 봇 수량 {own:g} (앱에서 일부 정리?)")
    for o in opens:
        c = o.get("clientOrderId")
        if not mine(c) and not str(c or "").startswith(pre):
            ex["other"].append({"type": o.get("type"), "side": o.get("side"), "price": o.get("price") or o.get("stopPrice")})
    for a in algos:
        c = a.get("clientAlgoId")
        if not mine(c) and not str(c or "").startswith(pre):
            ex["other"].append({"type": a.get("orderType") or a.get("type"), "side": a.get("side"), "price": a.get("triggerPrice")})
    if ex["other"]:
        issues.append(f"봇이 모르는 주문 {len(ex['other'])}건이 같은 코인에 있어요 (앱에서 건 익절/손절?)")
    return issues, ex

def order_sync(cfg, st, force=False):
    path = os.path.join(HERE, SYNC_FILE)
    old = load_json(path, {}) if os.path.exists(path) else {}
    if not force and now_ms() - int(old.get("checked_ms") or 0) < SYNC_EVERY_MS - 5000:
        return old
    res = {"checked_ms": now_ms(), "checked_kst": now_kst().strftime("%Y-%m-%d %H:%M:%S"), "trades": {}}
    live = [st["proposals"][pid] for pid in st["order"] if (st["proposals"][pid].get("trade") or {}).get("mode") == "live"
            and st["proposals"][pid]["trade"]["status"] in ("buy_open", "protected", "unprotected")]
    by_sym = {}
    for p in live:
        by_sym.setdefault(p["symbol"], []).append(p)
    for sym, ps in by_sym.items():
        try:
            opens = [o for o in signed(cfg, "GET", "/fapi/v1/openOrders", {"symbol": sym}) if o.get("symbol", sym) == sym]
            try:
                algos = [a for a in signed(cfg, "GET", "/fapi/v1/openAlgoOrders", {"symbol": sym}) if a.get("symbol", sym) == sym]
            except HttpError as e:
                if e.code != 404:
                    raise
                algos = []
            amt = position_info(cfg, sym)["amt"]
        except Exception as e:
            for p in ps:
                res["trades"][p["pid"]] = {"coin": p["coin"], "ok": None, "issues": [f"거래소 조회 실패 {type(e).__name__}"]}
            continue
        if len(ps) > 1:      # same coin twice (one pending + one filled): orders of the other trade are not 'unknown'
            pass
        for p in ps:
            others = [q for q in ps if q is not p]
            o2 = [o for o in opens if not any(("_" + q["pid"]) in str(o.get("clientOrderId", "")) for q in others)]
            a2 = [a for a in algos if not any(("_" + q["pid"]) in str(a.get("clientAlgoId", "")) for q in others)]
            iss, ex = order_sync_one(cfg, p, p["trade"], o2, a2, amt if len(ps) == 1 else min(amt, own_left(p["trade"])))
            res["trades"][p["pid"]] = {"coin": p["coin"], "ok": not iss, "issues": iss, "exchange": ex}
    try:
        save_json(path, res)
    except Exception as e:
        log(f"order_sync 저장 실패: {type(e).__name__}")
    return res

def summary_by_source(st):
    out = {}
    for p in st["proposals"].values():
        s = out.setdefault(p["src"] + ("·auto" if p.get("auto") in ("auto", "skipped") else ""), {"n": 0, "refused": 0, "buy": 0, "hypo_closed": 0, "hypo_win": 0, "hypo_sum": 0.0, "real_pnl": 0.0})
        s["n"] += 1
        if p["decision"] == "refused":
            s["refused"] += 1; continue
        if p["decision"] == "buy":
            s["buy"] += 1
            s["real_pnl"] += float((p.get("trade") or {}).get("pnl_usdt") or 0)
        h = p.get("hypo") or {}
        if h.get("pnl_pct") is not None and h.get("result") in ("tp", "stop", "timeout"):
            s["hypo_closed"] += 1; s["hypo_sum"] += h["pnl_pct"]; s["hypo_win"] += h["pnl_pct"] > 0
    return out

# ---------------------------------------------------------------- commands
def set_kill(on, source):
    if on:
        with open(stop_file(), "w") as f:
            f.write(f"stopped by {source} at {now_kst().isoformat()}\n")
    elif os.path.exists(stop_file()):
        os.remove(stop_file())
    log(f"킬 스위치 {'ON' if on else 'OFF'} by {source}")

def set_auto(cfg, on, source):
    """(1.2) /autoon /autooff / CLI 'auto on|off': saved as auto_enabled in config.json (only that key changes)."""
    config_set({"auto_enabled": bool(on)}); cfg["auto_enabled"] = bool(on)
    log(f"자동주문 {'ON' if on else 'OFF'} by {source}")
    return auto_line(cfg) + (" 피코의 auto 제안을 승인 없이 주문해요." if on else " auto 제안도 롱/패스 버튼으로 받아요.")

def auto_line(cfg):
    ah = "/".join(f"{h:02d}" for h in cfg.get("auto_hours") or ()) or "-"
    return (f"자동주문 {'ON' if cfg.get('auto_enabled', True) else 'OFF'} ({ah}시 회차, 회차당 최대 {cfg.get('auto_max_per_run', 2)}건) · "
            f"회차 {'/'.join(f'{h:02d}' for h in SLOTS)}시 KST.")

def do_stop(cfg, st, source):
    """Kill switch ON + cancel unfilled scf_ entries. Exchange-side stop-loss / take-profit of filled positions are KEPT."""
    set_kill(True, source)
    out = []
    for p in st["proposals"].values():
        if p["decision"] is None:
            p["decision"] = "expired"; p["decision_ms"] = now_ms(); tg_clear_buttons(cfg, p.get("msg_id"))
        t = p.get("trade")
        if not t or t["status"] != "buy_open":
            continue
        if t["mode"] == "dry":
            t.update(status="cancelled", exit_reason="stopped", exit_ms=now_ms()); (t.get("wait_status") == "waiting" and t.update(wait_status="stopped")); out.append(f"{p['coin']} 모의 진입 취소")
            continue
        try:
            o = cancel_order(cfg, p["symbol"], oid=t["buy_order_id"])
        except Exception as e:
            out.append(f"{p['coin']} 취소 실패: {str(e)[:100]}"); continue
        if record_fill(cfg, p, t, o):
            out.append(f"{p['coin']} 진입 취소 (일부 체결분은 보호) → " + (live_protect(cfg, p, t) or ""))
        else:
            t.update(status="cancelled", exit_reason="stopped", exit_ms=now_ms()); (t.get("wait_status") == "waiting" and t.update(wait_status="stopped")); out.append(f"{p['coin']} 진입 주문 취소")
    write_journal(cfg, st)
    return "킬 스위치 ON: 새 진입 안 해요. " + ("; ".join(out) if out else "취소할 미체결 진입 없음") + \
        ". 이미 잡은 포지션의 손절/익절 주문은 그대로 둬요. 재개: /sfresume"

def status_text(cfg, st):
    b = budget(cfg, st)
    closed = [p["trade"] for p in st["proposals"].values() if (p.get("trade") or {}).get("status") == "closed"]
    fees = sum(float(t.get("fees_usdt") or 0) for t in closed); fund = sum(float(t.get("funding_usdt") or 0) for t in closed)
    lines = [f"단타F 현황 ({'모의' if cfg['dry_run'] else '실전'}{'·테스트넷' if cfg.get('testnet') else ''}, 선물 1배 격리 롱, "
             f"제안 출처={cfg['proposal_source']}{', ⛔정지' if kill_switch_on(cfg) else ''})",
             f"오늘 사용 ${b['day_used']:g}/${cfg['daily_budget_usdt']:g} · 진행 중 {b['open_n']}건 ${b['open_usdt']:g}/${cfg['total_cap_usdt']:g} · 1회 ${cfg['per_trade_usdt']:g}",
             f"종료 {len(closed)}건 누적 수수료 ${fees:.3f} · 누적 펀딩 ${fund:+.4f}",
             auto_line(cfg)]
    try:
        lines += guard_lines(cfg, st)      # (1.7)
    except Exception as e:
        lines.append(f"🛡 안전장치 상태 확인 실패 ({type(e).__name__})")
    for pid in st["order"][-6:]:
        p = st["proposals"][pid]; t = p.get("trade") or {}
        x = f"  {pid} {p['coin']} {p['decision'] or '대기'}" + (" 🤖" if p.get("auto") in ("auto", "skipped") else "")
        if t:
            x += f" → {t['status']}" + (f" {t.get('pnl_pct'):+.2f}%" if isinstance(t.get("pnl_pct"), (int, float)) else "")
            if t.get("wait_status") == "waiting" and t["status"] == "buy_open":
                x += f" (진입가 {p['entry']:g} 대기, ~{kst_str(p['valid_ms'])})"
        h = p.get("hypo") or {}
        if h.get("result"):
            hp = h.get("pnl_pct")
            x += f" (가상 {h['result']}" + ("" if hp is None else f" {hp:+.2f}%") + ")"
        lines.append(x)
    for src, s in summary_by_source(st).items():
        avg = s["hypo_sum"] / s["hypo_closed"] if s["hypo_closed"] else 0
        lines.append(f"[{src}] 제안 {s['n']} (거부 {s['refused']}, 진입 {s['buy']}) · 가상 종료 {s['hypo_closed']}건 "
                     f"승 {s['hypo_win']} 평균 {avg:+.2f}% · 실제 손익 ${s['real_pnl']:+.2f}")
    if st.get("bad_sig"):
        lines.append(f"⚠️ 서명 불일치 피드 메시지 {st['bad_sig']}건 무시함")
    return "\n".join(lines)

# ---------------------------------------------------------------- (1.7.1) server safety guards: daily loss limit + BTC crash (rebound release)
# Both guards block NEW entries only (auto orders and 롱 buttons both go through on_buy). Filled positions keep their
# exchange-side stop-loss / take-profit, resting entries are left alone (kill switch /sfstop cancels those).
# BTC: latch on 24h / 1h crash; release only after the trigger has cleared AND a rebound is confirmed
# (price >= crash_low * (1+rebound%), no new low for nolow_h hours, last green_n closed 1h candles are green).
GUARD_BTC_TTL_MS = 5 * 60_000         # BTCUSDT 1h klines are re-read at most every 5 min (public API, weight 1-2)
GUARD_BTC_STALE_MS = 30 * 60_000      # a fetch error keeps using the last numbers for up to 30 min, then the BTC guard is unknown

def today_realized(cfg, st, now=None):
    """Sum of booked net P&L (USDT, fees + funding included) of scalp trades CLOSED today (KST) in this mode's state."""
    day = kst_day(now or now_ms()); tot = 0.0
    for p in st["proposals"].values():
        t = p.get("trade") or {}
        if t.get("status") == "closed" and t.get("exit_ms") and isinstance(t.get("pnl_usdt"), (int, float)) and kst_day(t["exit_ms"]) == day:
            tot += t["pnl_usdt"]
    return round(tot, 4)

def btc_guard_params(cfg=None):
    c = cfg or {}
    return {"chg24": float(c.get("btc_guard_24h_pct", -8)), "h1": float(c.get("btc_guard_1h_pct", -5)),
            "lb": int(c.get("btc_guard_lookback_h", 6)), "rebound": float(c.get("btc_guard_rebound_pct", 3)),
            "nolow_h": int(c.get("btc_guard_nolow_h", 2)), "green_n": int(c.get("btc_guard_green_n", 2)),
            "max_h": int(c.get("btc_guard_max_h", 48))}

def btc_parse_klines(ks, now=None):
    """Normalize kline tuples/lists -> dicts. A candle is closed when its close_ms < now (forming otherwise)."""
    now = int(now or now_ms()); out = []
    for r in ks or []:
        if isinstance(r, dict):
            o, h, lo, c = float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"])
            t0, t1 = int(r["open_ms"]), int(r.get("close_ms") or r["open_ms"] + HOUR_MS - 1)
        else:
            t0, o, h, lo, c = int(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4])
            t1 = int(r[6] if len(r) > 6 else t0 + HOUR_MS - 1)
        out.append({"open_ms": t0, "open": o, "high": h, "low": lo, "close": c, "close_ms": t1, "closed": t1 < now})
    return out

def btc_metrics_from_ks(ks, now=None, lookback_h=6):
    """From BTCUSDT 1h klines -> metrics dict, or {} if too short. Includes candle list for rebound checks."""
    now = int(now or now_ms()); rows = btc_parse_klines(ks, now)
    if len(rows) < 26:
        return {}
    c = [r["close"] for r in rows]; lb = int(lookback_h)
    rets = [(c[i] / c[i - 1] - 1) * 100 for i in range(len(c) - lb, len(c)) if c[i - 1] > 0]
    return {"t": now, "px": c[-1], "chg24": round((c[-1] / c[-25] - 1) * 100, 2),
            "worst1h": round(min(rets), 2) if rets else 0.0, "lb": lb, "ks": rows}

def btc_metrics(cfg, st, now=None, force=False):
    """{'t','px','chg24','worst1h','ks'} from BTCUSDT 1h klines (cached in st['guard']['btc']) or {} when unknown."""
    now = now or now_ms(); g = st.setdefault("guard", {}); b = g.get("btc") or {}
    if not force and b.get("t") and now - b["t"] < GUARD_BTC_TTL_MS and b.get("ks"):
        return b
    p = btc_guard_params(cfg)
    try:
        ks = klines(cfg, "BTCUSDT", "1h", limit=max(26, p["lb"] + 2, p["max_h"] + 3, 60))
    except Exception as e:
        log(f"BTC 가드: 시세 조회 실패 ({type(e).__name__})")
        ks = None
    fresh = btc_metrics_from_ks(ks, now, p["lb"]) if ks else {}
    if not fresh:
        return b if b.get("t") and now - b["t"] < GUARD_BTC_STALE_MS else {}
    g["btc"] = fresh
    return fresh

def btc_trigger_reason(cfg, b):
    """Why the 24h / 1h crash trigger is on, or None. Unknown/missing metrics -> None (do not newly trigger)."""
    if not b or b.get("px") is None:
        return None
    p = btc_guard_params(cfg)
    if b["chg24"] <= p["chg24"] + 1e-9:
        return f"BTC 24시간 {b['chg24']:+.2f}% ≤ {p['chg24']:g}%"
    if b["worst1h"] <= p["h1"] + 1e-9:
        return f"BTC 최근 {b.get('lb', p['lb'])}시간 안 1시간 {b['worst1h']:+.2f}% ≤ {p['h1']:g}%"
    return None

def btc_window_low(rows, now, hours, start_ms=0):
    """(min low, open_ms of the latest candle that printed that low) in [max(start_ms, now-hours), now]."""
    lo_cut = (now or 0) - int(hours * HOUR_MS) if hours is not None else 0
    lo_cut = max(int(start_ms or 0), lo_cut)
    best = None
    for r in rows or []:
        if r["close_ms"] < lo_cut and r["open_ms"] + HOUR_MS - 1 < lo_cut:
            continue
        if best is None or r["low"] < best[0] - 1e-12 or (abs(r["low"] - best[0]) <= 1e-12 and r["open_ms"] >= best[1]):
            best = (r["low"], r["open_ms"])
    return best

def btc_update_crash_low(g, rows, now, lookback_h=6):
    """Set or lower crash_low from klines. First latch: min low of the lookback window. Later: any new lower low."""
    if g.get("crash_low") is None:
        hit = btc_window_low(rows, now, lookback_h)
        if hit:
            g["crash_low"], g["crash_low_ms"] = hit[0], hit[1]
        return
    hit = btc_window_low(rows, now, None, start_ms=int(g.get("btc_on_ms") or 0))
    if hit and hit[0] < float(g["crash_low"]) - 1e-12:
        g["crash_low"], g["crash_low_ms"] = hit[0], hit[1]

def btc_rebound_status(cfg, g, b, now=None):
    """Rebound checklist against the latched crash_low. ready=True only covers rebound (not the trigger)."""
    now = int(now or now_ms()); p = btc_guard_params(cfg)
    low = g.get("crash_low"); px = (b or {}).get("px")
    rows = (b or {}).get("ks") or []
    out = {"crash_low": low, "px": px, "rebound_pct": None, "rebound_ok": False, "nolow_ok": False,
           "hours_since_low": None, "green_n": 0, "green_ok": False, "missing": [], "ready": False}
    if not low or not px:
        out["missing"] = ["저점/시세 없음"]; return out
    out["rebound_pct"] = round((px / float(low) - 1) * 100, 2)
    out["rebound_ok"] = px >= float(low) * (1 + p["rebound"] / 100) - 1e-9
    low_ms = int(g.get("crash_low_ms") or 0)
    out["hours_since_low"] = round((now - low_ms) / HOUR_MS, 2) if low_ms else None
    # no new (strictly lower) low for nolow_h hours; an equal low does not reset the clock
    recent = btc_window_low(rows, now, p["nolow_h"])
    out["nolow_ok"] = bool(low_ms and (now - low_ms) >= p["nolow_h"] * HOUR_MS - 1
                           and (not recent or recent[0] >= float(low) - 1e-12))
    closed = [r for r in rows if r["closed"]]
    take = closed[-p["green_n"]:] if p["green_n"] else []
    out["green_n"] = sum(1 for r in take if r["close"] > r["open"] + 1e-12)
    out["green_ok"] = len(take) == p["green_n"] and out["green_n"] == p["green_n"]
    if not out["rebound_ok"]:
        out["missing"].append(f"저점 대비 {out['rebound_pct']:+.2f}% (필요 +{p['rebound']:g}%)")
    if not out["nolow_ok"]:
        have = out["hours_since_low"]
        out["missing"].append(f"신저점 없음 {have if have is not None else 0:g}h/{p['nolow_h']}h")
    if not out["green_ok"]:
        out["missing"].append(f"1시간 양봉 {out['green_n']}/{p['green_n']}개")
    out["ready"] = not out["missing"]
    return out

def btc_latched(st):
    return bool((st.get("guard") or {}).get("btc_on"))

def btc_clear_latch(g, now):
    g["btc_on"] = False; g["btc_off_ms"] = now
    for k in ("crash_low", "crash_low_ms", "btc_max_notice_ms"):
        g.pop(k, None)

def guard_reasons(cfg, st, now=None, fetch=True):
    """-> [(kind, text)] of active guards ('loss' / 'btc'). Empty list = new entries allowed.
    BTC blocks while latched (even after the 24h/1h trigger has cleared, until rebound is confirmed).
    Missing/stale quotes never newly trigger; a latch already on stays on."""
    now = now or now_ms(); out = []
    if cfg.get("daily_loss_guard", True):
        lim = float(cfg.get("daily_loss_limit_usdt", 40)); loss = today_realized(cfg, st, now)
        if loss <= -lim + 1e-9:
            out.append(("loss", f"오늘(KST) 단타 실현 손익 ${loss:+.2f} 이 하루 손실 한도 -${lim:g} 에 닿음"))
    if not cfg.get("btc_guard", True):
        return out
    b = btc_metrics(cfg, st, now) if fetch else ((st.get("guard") or {}).get("btc") or {})
    fresh = bool(b and b.get("t") and now - b["t"] < GUARD_BTC_STALE_MS)
    trig = btc_trigger_reason(cfg, b) if fresh else None
    if btc_latched(st):
        g = st.get("guard") or {}
        rb = btc_rebound_status(cfg, g, b, now) if fresh else {"missing": ["시세 확인 안 됨"], "crash_low": g.get("crash_low"), "rebound_pct": None}
        if trig:
            out.append(("btc", trig + " (되돌림 대기)"))
        else:
            low = rb.get("crash_low"); rp = rb.get("rebound_pct")
            miss = ", ".join(rb.get("missing") or ["되돌림 대기"])
            low_s = f"저점 ${low:g}" + (f" 대비 {rp:+.2f}%" if rp is not None else "")
            out.append(("btc", f"되돌림 대기: {low_s} · 남은 조건: {miss}"))
    elif trig:
        out.append(("btc", trig))
    return out

def guard_refusal(cfg, st):
    try:
        gr = guard_reasons(cfg, st)
    except Exception as e:
        log(f"안전장치 확인 오류: {type(e).__name__}"); return None
    return ("🛡 안전장치: " + "; ".join(x for _, x in gr) + " → 새 진입 안 함") if gr else None

def guard_tick(cfg, st, now=None):
    """Every tick: latch/update crash_low; one Telegram notice on latch, on rebound release, and once if still on after max_h."""
    now = now or now_ms(); g = st.setdefault("guard", {}); p = btc_guard_params(cfg)
    try:
        # daily loss first (uses guard_reasons, which may fetch BTC — that's fine)
        gr_loss = dict(guard_reasons(cfg, st, now))
    except Exception as e:
        log(f"안전장치 확인 오류: {type(e).__name__}"); return
    day = kst_day(now)
    if "loss" in gr_loss and g.get("loss_day") != day:
        g["loss_day"] = day; g["loss_ms"] = now
        tg_send(cfg, f"[{NAME}] 🛡 하루 손실 한도 도달: {gr_loss['loss']}.\n오늘(KST) 남은 시간 동안 새 진입(자동주문·롱 버튼)을 막아요. "
                     f"열린 포지션의 손절/익절은 그대로예요. 내일 0시(KST)에 자동으로 풀려요.")
        log("안전장치 ON: " + gr_loss["loss"])
    if not cfg.get("btc_guard", True):
        if g.get("btc_on"):
            btc_clear_latch(g, now)
        return
    b = g.get("btc") or {}
    fresh = bool(b and b.get("t") and now - b["t"] < GUARD_BTC_STALE_MS)
    if not fresh:
        if g.get("btc_on"):
            log("BTC 가드: 시세가 30분 이상 갱신 안 됨 → 래치는 유지, 새로 발동/해제는 안 함")
        return
    trig = btc_trigger_reason(cfg, b)
    if trig and not g.get("btc_on"):
        g["btc_on"] = True; g["btc_on_ms"] = now; g.pop("btc_max_notice_ms", None)
        g.pop("crash_low", None); g.pop("crash_low_ms", None)
        btc_update_crash_low(g, b.get("ks") or [], now, p["lb"])
        low = g.get("crash_low")
        tg_send(cfg, f"[{NAME}] ⛔ BTC 급락 가드 발동: {trig}.\n"
                     f"저점 ${low:g}부터 되돌림(저점 대비 +{p['rebound']:g}% · {p['nolow_h']}시간 신저점 없음 · "
                     f"1시간 양봉 {p['green_n']}개)이 확인될 때까지 새 진입을 막아요. 열린 포지션의 손절/익절은 그대로예요.")
        log("안전장치 ON: " + trig); return
    if not g.get("btc_on"):
        return
    btc_update_crash_low(g, b.get("ks") or [], now, p["lb"])
    rb = btc_rebound_status(cfg, g, b, now)
    if trig:
        pass          # still in the crash → stay latched even if rebound numbers look good
    elif rb.get("ready"):
        low, rp = rb.get("crash_low"), rb.get("rebound_pct")
        btc_clear_latch(g, now)
        tg_send(cfg, f"[{NAME}] ✅ 되돌림 확인, 진입 재개: 저점 ${low:g} 대비 {rp:+.2f}%")
        log(f"안전장치 OFF: BTC 되돌림 확인 (저점 ${low:g} 대비 {rp:+.2f}%)"); return
    if p["max_h"] > 0 and now - int(g.get("btc_on_ms") or now) >= p["max_h"] * HOUR_MS and not g.get("btc_max_notice_ms"):
        g["btc_max_notice_ms"] = now
        low, rp = rb.get("crash_low"), rb.get("rebound_pct")
        miss = ", ".join(rb.get("missing") or []) or (trig or "급락 조건 유지")
        tg_send(cfg, f"[{NAME}] ⚠️ BTC 급락 가드가 {p['max_h']}시간째 유지 중이에요. 되돌림이 아직 확인되지 않아 자동으로 풀지 않았어요. "
                     f"저점 ${low:g}" + (f" 대비 {rp:+.2f}%" if rp is not None else "") + f" · 남은 조건: {miss}. "
                     f"기다리거나, 수동으로 풀려면 설정에서 btc_guard 를 끄세요.")
        log(f"BTC 가드: {p['max_h']}시간 경과, 래치 유지 (알림 1회)")

def guard_lines(cfg, st):
    lim = float(cfg.get("daily_loss_limit_usdt", 40)); loss = today_realized(cfg, st)
    try:
        b = btc_metrics(cfg, st) if cfg.get("btc_guard", True) else {}
    except Exception:
        b = {}
    now = now_ms(); g = st.get("guard") or {}
    gr = dict(guard_reasons(cfg, st, now, fetch=False))
    l1 = (f"🛡 하루 손실 가드 {'OFF(설정)' if not cfg.get('daily_loss_guard', True) else '⛔발동' if 'loss' in gr else '대기'}: "
          f"오늘 실현 ${loss:+.2f} / 한도 -${lim:g}")
    p = btc_guard_params(cfg)
    if not cfg.get("btc_guard", True):
        l2 = "🛡 BTC 급락 가드 OFF(설정)"
    elif g.get("btc_on"):
        rb = btc_rebound_status(cfg, g, b, now) if b else {"missing": ["시세 확인 안 됨"], "crash_low": g.get("crash_low"),
                                                          "rebound_pct": None, "green_n": 0, "nolow_ok": False}
        low, rp = rb.get("crash_low"), rb.get("rebound_pct")
        miss = ", ".join(rb.get("missing") or []) or "없음(급락 조건 유지)"
        l2 = (f"🛡 BTC 급락 가드 ⛔발동: 24h {b.get('chg24', float('nan')):+.2f}% · 최근 {b.get('lb', p['lb'])}h 최저 1h "
              f"{b.get('worst1h', float('nan')):+.2f}%" if b else "🛡 BTC 급락 가드 ⛔발동: 시세 확인 안 됨(래치 유지)")
        l2 += (f" · 저점 ${low:g}" + (f" 대비 {rp:+.2f}%" if rp is not None else "") +
               f" (필요 +{p['rebound']:g}%) · 양봉 {rb.get('green_n', 0)}/{p['green_n']} · 남은 조건: {miss}")
    elif not b:
        l2 = "🛡 BTC 급락 가드: 시세 확인 안 됨(이번엔 막지 않음)"
    else:
        l2 = (f"🛡 BTC 급락 가드 대기: 24h {b['chg24']:+.2f}% (기준 {p['chg24']:g}%) · "
              f"최근 {b.get('lb', p['lb'])}h 최저 1h {b['worst1h']:+.2f}% (기준 {p['h1']:g}%)")
    l3 = (f"피드 미수신 연속 {int(st.get('feed_miss') or 0)}회차 · 대체 버튼 "
          f"{'ON' if cfg.get('fallback_buttons', True) and cfg.get('auto_fallback', True) else 'OFF'}")
    return [l1, l2, l3]

def cmd_guards(cfg):
    st = load_state(cfg)
    for x in guard_lines(cfg, st):
        print(x)

# ---------------------------------------------------------------- (1.7) real fill reconciliation -> real_trades.csv
# Per live scalp trade: entry/exit fills from /fapi/v1/userTrades (the bot's own scf_ buy order + the SELLs of that
# position), commissions, realizedPnl and FUNDING_FEE income. Read-only signed GETs, incremental (a closed trade is fetched
# once, then cached in real_trades.json), at most REAL_MAX_PER_SYNC trades per sync, every REAL_EVERY_MS from tick.
REAL_COLS = ["pid", "coin", "symbol", "source", "auto", "status", "proposal_kst", "entry_kst", "entry_ms", "planned_entry", "entry_px",
             "entry_slip_pct", "entry_maker", "qty", "notional_usdt", "planned_stop", "planned_tp", "exit_kst", "exit_ms", "exit_px",
             "exit_reason", "exit_reason_raw", "gross_usdt", "fees_usdt", "funding_usdt", "net_usdt", "net_pct", "bot_net_usdt",
             "diff_usdt", "n_buy_fills", "n_sell_fills", "data_src", "checked_kst"]
REAL_EVERY_MS = 30 * 60_000
REAL_MAX_PER_SYNC = 12
REAL_SLEEP = 0.3                       # seconds between trades (selftest sets 0)
REAL_EXIT_MAP = {"tp": "tp", "tp_now": "tp", "stop": "sl", "stop_now": "sl", "timeout": "timeout", "manual": "manual",
                 "stopped": "manual", "closed_outside": "manual"}

def real_paths(cfg):
    suf = "_testnet" if cfg.get("testnet") else ""
    return os.path.join(HERE, f"real_trades{suf}.csv"), os.path.join(HERE, f"real_trades{suf}.json")

def _r(x, n=6):
    return round(float(x), n) if isinstance(x, (int, float)) else ""

def real_base(p, t):
    exit_raw = t.get("exit_reason") or ""
    st_ = t.get("status")
    status = ("closed" if st_ == "closed" else "open" if st_ in OPEN_STATES and float(t.get("filled_qty") or 0) > 0
              else "pending" if st_ in OPEN_STATES else "error" if st_ == "error" else "unfilled")
    return {"pid": p["pid"], "coin": p["coin"], "symbol": p["symbol"], "source": p.get("src", ""), "auto": p.get("auto") or "",
            "status": status, "proposal_kst": iso(p.get("created_ms")), "planned_entry": p.get("entry"), "planned_stop": p.get("stop"),
            "planned_tp": p.get("tp"), "exit_reason_raw": exit_raw, "exit_reason": REAL_EXIT_MAP.get(exit_raw, exit_raw) if status == "closed" else "",
            "bot_net_usdt": _r(t.get("pnl_usdt"), 4), "checked_kst": iso(now_ms())}

def real_from_bot(p, t, rec):
    """Fallback / open trades: the bot's own exchange-based booking (already from fills, but not re-read now)."""
    fill, q = t.get("fill_px"), float(t.get("filled_qty") or 0)
    rec.update(entry_ms=t.get("filled_ms") or "", entry_kst=iso(t.get("filled_ms")), entry_px=_r(fill, 10), qty=_r(q, 12),
               notional_usdt=_r(t.get("notional"), 4), entry_maker=t.get("entry_maker", ""), data_src="bot")
    if rec["status"] == "closed":
        rec.update(exit_ms=t.get("exit_ms") or "", exit_kst=iso(t.get("exit_ms")), exit_px=_r(t.get("exit_px"), 10),
                   gross_usdt=trade_gross(t), fees_usdt=_r(t.get("fees_usdt"), 6), funding_usdt=_r(t.get("funding_usdt"), 6),
                   net_usdt=_r(t.get("pnl_usdt"), 4), net_pct=_r(t.get("pnl_pct"), 2), diff_usdt=0.0)
    return rec

def real_record(cfg, p, t, trades_fn=None, funding_fn=None):
    """One closed live trade -> record from userTrades + funding. Falls back to the bot booking when no fills are visible."""
    rec = real_base(p, t)
    if rec["status"] != "closed" or not t.get("exit_ms"):
        return real_from_bot(p, t, rec)
    sym = p["symbol"]; start = int(t.get("placed_ms") or t.get("filled_ms") or p["created_ms"]) - 60_000
    end = int(t["exit_ms"]) + 15 * 60_000
    rows = sorted((trades_fn or user_trades)(cfg, sym, start, end), key=lambda x: int(x.get("time") or 0))
    boid = t.get("buy_order_id")
    buys = [x for x in rows if x.get("side") == "BUY" and (boid is None or str(x.get("orderId")) == str(boid))]
    if not buys:
        return real_from_bot(p, t, rec)
    bq = sum(float(x["qty"]) for x in buys); t0 = int(buys[0].get("time") or 0)
    sells, sq = [], 0.0
    for x in rows:
        if x.get("side") != "SELL" or int(x.get("time") or 0) < t0 or sq >= bq * 0.999 - 1e-12:
            continue
        sells.append(x); sq += float(x["qty"])
    bs, ss = fills_summary(cfg, buys, "BUY"), fills_summary(cfg, sells, "SELL")
    if any("realizedPnl" in x for x in sells):
        gross = sum(float(x.get("realizedPnl") or 0) for x in sells)
    else:
        gross = ss["quote"] - bs["avg"] * ss["qty"]
    fees = bs["fee"] + ss["fee"]
    last = max((int(x.get("time") or 0) for x in sells), default=0) or int(t["exit_ms"])
    try:
        funding = float((funding_fn or funding_paid)(cfg, sym, t0, last + 60_000))
    except Exception as e:
        funding = float(t.get("funding_usdt") or 0); log(f"실전 대조 펀딩 조회 실패 {sym}: {type(e).__name__}")
    net = gross - fees + funding; cost = bs["quote"] / LEVERAGE
    rec.update(entry_ms=t0, entry_kst=iso(t0), entry_px=_r(bs["avg"], 10), qty=_r(bq, 12), notional_usdt=_r(bs["quote"], 4),
               entry_maker=bs["maker"], entry_slip_pct=_r(pct(bs["avg"], float(p["entry"])) if p.get("entry") else "", 3),
               exit_ms=last, exit_kst=iso(last), exit_px=_r(ss["avg"], 10) if ss["qty"] else "",
               gross_usdt=_r(gross, 4), fees_usdt=_r(fees, 6), funding_usdt=_r(funding, 6), net_usdt=_r(net, 4),
               net_pct=_r(net / cost * 100, 2) if cost else "", n_buy_fills=len(buys), n_sell_fills=len(sells),
               data_src="fills" if ss["qty"] >= bq * 0.999 - 1e-12 else "fills_partial")
    if isinstance(t.get("pnl_usdt"), (int, float)):
        rec["diff_usdt"] = round(net - t["pnl_usdt"], 4)
    return rec

def write_real_csv(path, recs):
    rows = sorted(recs.values(), key=lambda r: (str(r.get("proposal_kst") or ""), r["pid"]))
    tmp = path + ".tmp"
    with open(tmp, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=REAL_COLS, extrasaction="ignore"); w.writeheader(); w.writerows(rows)
    os.replace(tmp, path)

def real_sync(cfg, st=None, force=False, refetch=False, now=None, trades_fn=None, funding_fn=None, limit=None):
    """-> {'fetched','cached','records','pending'} or None when skipped. Never writes the state file."""
    if cfg.get("dry_run") or not cfg.get("real_fills", True) or not cfg.get("api_key") or not cfg.get("api_secret"):
        return None
    now = now or now_ms(); csv_p, js_p = real_paths(cfg)
    db = load_json(js_p, None) or {"v": 1, "records": {}, "last_ms": 0}
    if not force and now - int(db.get("last_ms") or 0) < REAL_EVERY_MS:
        return None
    st = st if st is not None else load_state(cfg)
    recs = db.setdefault("records", {}); fetched = cached = pending = 0
    cap = REAL_MAX_PER_SYNC if limit is None else limit
    for pid in st["order"]:
        p = st["proposals"].get(pid) or {}; t = p.get("trade") or {}
        if not t or t.get("mode") != "live":
            continue
        if t.get("status") != "closed":
            recs[pid] = real_from_bot(p, t, real_base(p, t)); continue
        old = recs.get(pid) or {}
        if not refetch and old.get("status") == "closed" and str(old.get("_exit_ms_bot")) == str(t.get("exit_ms")) \
                and old.get("data_src") in ("fills", "fills_partial"):
            cached += 1; continue
        if cap is not None and fetched >= cap:
            pending += 1
            if not old:
                recs[pid] = real_from_bot(p, t, real_base(p, t))
            continue
        try:
            rec = real_record(cfg, p, t, trades_fn, funding_fn)
        except Exception as e:
            log(f"실전 대조 실패 {pid}: {type(e).__name__}: {str(e)[:120]}")
            rec = real_from_bot(p, t, real_base(p, t))
        rec["_exit_ms_bot"] = t.get("exit_ms"); recs[pid] = rec; fetched += 1
        if REAL_SLEEP:
            time.sleep(REAL_SLEEP)
    db["last_ms"] = now if not pending else now - REAL_EVERY_MS + 2 * 60_000    # backlog -> next batch in ~2 min
    save_json(js_p, db); write_real_csv(csv_p, recs)
    return {"fetched": fetched, "cached": cached, "records": len(recs), "pending": pending}

def cmd_real_sync(cfg, args):
    if cfg.get("dry_run"):
        print("모의(dry_run) 모드라 실제 체결이 없어요."); return
    r = real_sync(cfg, force=True, refetch="--all" in args, limit=None if "--all" in args else REAL_MAX_PER_SYNC)
    if r is None:
        print("건너뜀 (real_fills=false 이거나 API 키 없음)"); return
    print(f"실전 체결 대조: 새로 조회 {r['fetched']}건 · 캐시 {r['cached']}건 · 남은 {r['pending']}건 · 전체 {r['records']}건 → {os.path.basename(real_paths(cfg)[0])}")

# ---------------------------------------------------------------- (1.3.2) shadow C: rule screener every run, NEVER ordered
SHADOW_COLS = ["slot_kst", "time_kst", "created_ms", "valid_until_kst", "valid_ms", "coin", "symbol", "price", "entry", "stop", "tp",
               "tp_native", "rr", "chg24", "vol_x", "rsi1h", "rsi4h", "tr1h", "atr1h_pct", "from_hi", "grade", "score", "also_feed",
               "result", "filled_kst", "closed_kst", "exit_px", "pnl_pct", "result_native", "closed_native_kst", "pnl_pct_native", "note"]
SHADOW_DONE = ("tp", "stop", "timeout", "unfilled")

def shadow_path(cfg):
    return os.path.join(HERE, "shadow_fallback_dry.csv" if cfg["dry_run"] else "shadow_fallback_testnet.csv" if cfg.get("testnet") else "shadow_fallback.csv")

def shadow_grade(vol_x, rsi4h, tr1h):
    """Same rule as the box grade.py: +1 vol_x >= 4, -1 RSI4h > 65, -1 1h trend not up -> 추천(>=1) / 보통(0) / 비추천(<=-1)."""
    sc = (1 if vol_x is not None and vol_x >= 4 else 0) - (1 if rsi4h is not None and rsi4h > 65 else 0) - (1 if tr1h and tr1h != "up" else 0)
    return ("추천" if sc >= 1 else "보통" if sc == 0 else "비추천"), sc

def read_shadow(cfg):
    try:
        with open(shadow_path(cfg), encoding="utf-8-sig", newline="") as f:
            return list(csv.DictReader(f))
    except OSError:
        return []

def write_shadow(cfg, rows):
    p = shadow_path(cfg); tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=SHADOW_COLS, extrasaction="ignore"); w.writeheader(); w.writerows(rows)
    os.replace(tmp, p)

def shadow_slot(cfg, slot):
    """Rule-screener candidates for this run -> shadow_fallback.csv. Reads a COPY of the state (never saved), places no
    orders and sends no Telegram. One record per slot (the :10 retry does nothing); no candidates -> one coin '-' row."""
    rows = read_shadow(cfg); key = iso(slot)
    if any(r.get("slot_kst") == key for r in rows):
        return None
    st = json.loads(json.dumps(load_state(cfg)))      # private copy: screen() may refresh the exclusion cache in it
    cands, stats = screen(cfg, st)
    t = now_ms(); valid = validity_end(t); new = []
    for c in cands:
        e, sl = c["entry"], c["stop"]
        tp = ceil_step(e + float(cfg.get("shadow_tp_mult", 1.3)) * (e - sl), c["tick"])
        g, sc = shadow_grade(c.get("vol_x"), c.get("rsi4h"), c.get("tr1h"))
        new.append({"slot_kst": key, "time_kst": iso(t), "created_ms": t, "valid_until_kst": iso(valid), "valid_ms": valid,
                    "coin": c["coin"], "symbol": c["symbol"], "price": c["price"], "entry": e, "stop": sl, "tp": tp,
                    "tp_native": c["tp"], "rr": round((tp - e) / (e - sl), 2), "chg24": c["chg24"], "vol_x": c["vol_x"],
                    "rsi1h": c["rsi1h"], "rsi4h": c.get("rsi4h", ""), "tr1h": c.get("tr1h", ""), "atr1h_pct": c["atr1h_pct"],
                    "from_hi": c["from_hi"], "grade": g, "score": sc, "result": "pending"})
    if not new:
        new.append({"slot_kst": key, "time_kst": iso(t), "created_ms": t, "coin": "-", "result": "none",
                    "note": f"후보 없음 (거래대금 기준 {stats['universe']}개 중 1차 {stats['shortlist']}개)"})
    write_shadow(cfg, rows + new)
    log(f"그림자 C(규칙 스크리너) {kst_str(slot)}: {[r['coin'] for r in new]} → {os.path.basename(shadow_path(cfg))} (주문·텔레그램 없음)")
    return new

def _fnum(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None

def shadow_eval(cfg, st=None):
    """Fill results like the hypo check: limit fill at entry until valid_until, then first touch of stop / tp
    (same 5m candle = stop), time stop after max_hold_hours; pnl % minus shadow_fee_pct round trip. Public candles only."""
    rows = read_shadow(cfg)
    if not rows:
        return rows
    st = st if st is not None else load_state(cfg)
    feed = {}
    for p in (st.get("proposals") or {}).values():
        if p.get("src") == "assistant" and p.get("created_ms"):
            feed.setdefault(slot_of(p["created_ms"]), set()).add(p.get("coin"))
    fee = float(cfg.get("shadow_fee_pct", 0.1)); changed = False
    for r in rows:
        if r.get("coin") in ("-", "", None):
            continue
        cm = int(_fnum(r.get("created_ms")) or 0)
        af = "Y" if r["coin"] in feed.get(slot_of(cm), set()) else ""
        if r.get("also_feed", "") != af:
            r["also_feed"] = af; changed = True
        if r.get("result") in SHADOW_DONE and r.get("result_native") in SHADOW_DONE:
            continue
        p = {"entry": _fnum(r["entry"]), "stop": _fnum(r["stop"]), "tp": _fnum(r["tp"]), "valid_ms": int(_fnum(r["valid_ms"]))}
        try:
            k = candles_since(cfg, r["symbol"], cm)
        except Exception as e:
            log(f"그림자 C 결과 계산 실패 {r['coin']}: {type(e).__name__}"); continue
        for col, tp_key in (("", "tp"), ("_native", "tp_native")):
            if r.get("result" + col) in SHADOW_DONE:
                continue
            q = dict(p, tp=_fnum(r[tp_key]))
            res = simulate(q, cm, k, cfg["max_hold_hours"], now_ms())
            r["result" + col] = res["result"]
            if col == "":
                r["filled_kst"] = iso(res.get("fill_ms"))
            r[("closed_kst" if col == "" else "closed_native_kst")] = iso(res.get("exit_ms"))
            if col == "":
                r["exit_px"] = res.get("exit_px", "")
            r["pnl_pct" + col] = round(pct(res["exit_px"], q["entry"]) - fee, 2) if res.get("exit_px") else ""
            changed = True
    if changed:
        write_shadow(cfg, rows)
    return rows

def shadow_summary(rows):
    done = [r for r in rows if r.get("result") in ("tp", "stop", "timeout") and _fnum(r.get("pnl_pct")) is not None]
    def line(name, xs):
        if not xs:
            return f"{name}: 종료 0건"
        v = [_fnum(x["pnl_pct"]) for x in xs]
        return (f"{name}: 종료 {len(xs)}건 · 승 {sum(1 for x in v if x > 0)} ({sum(1 for x in v if x > 0) / len(xs) * 100:.0f}%) · "
                f"평균 {sum(v) / len(xs):+.2f}% · 합 {sum(v):+.2f}% · 시간초과 {sum(1 for x in xs if x['result'] == 'timeout')}")
    out = [f"[그림자 C · 규칙 스크리너, 익절 1.3배] 기록 {len([r for r in rows if r.get('coin') not in ('-', '')])}건 · 회차 {len({r.get('slot_kst') for r in rows})}개",
           line("전체", done)]
    for g in ("추천", "보통", "비추천"):
        out.append(line("  " + g, [r for r in done if r.get("grade") == g]))
    nat = [r for r in rows if r.get("result_native") in ("tp", "stop", "timeout") and _fnum(r.get("pnl_pct_native")) is not None]
    out.append(line("참고: 스크리너 원래 익절(1.25 ATR)", [dict(r, pnl_pct=r["pnl_pct_native"], result=r["result_native"]) for r in nat]))
    return "\n".join(out)

def shadow_run(cfg, slot):
    """(1.3.2) called by `run` in assistant mode. Errors are logged only: shadow C can never block or change a live run."""
    if cfg.get("proposal_source") != "assistant" or not cfg.get("shadow_fallback", True):
        return
    with Lock(0, ".shadow.lock") as ok:
        if not ok:
            return
        try:
            shadow_slot(cfg, slot)
        except Exception as e:
            log(f"그림자 C 기록 실패: {type(e).__name__}: {str(e)[:120]}")
        try:
            shadow_eval(cfg)
        except Exception as e:
            log(f"그림자 C 결과 계산 실패: {type(e).__name__}: {str(e)[:120]}")

def cmd_shadow_eval(cfg, args):
    rows = shadow_eval(cfg)
    print(shadow_summary(rows))
    print(f"파일: {shadow_path(cfg)}")
    if "--csv" in args:
        buf = io.StringIO(); w = csv.DictWriter(buf, fieldnames=SHADOW_COLS, extrasaction="ignore"); w.writeheader(); w.writerows(rows)
        print(buf.getvalue(), end="")

def run_screener_slot(cfg, st, slot):
    cands, stats = screen(cfg, st)
    sent = []
    for c in cands:
        pid, why = add_proposal(cfg, st, "screener", c["coin"], c["entry"], c["stop"], c["tp"],
                                f"24h {c['chg24']:+.1f}%, 거래량 {c['vol_x']}배(72h 중앙값 대비), 4h 상승추세, ATR1h {c['atr1h_pct']}%, 24h 고점 대비 {c['from_hi']}%",
                                metrics={k: c[k] for k in ("chg24", "vol_x", "rsi1h", "atr1h_pct")})
        if not why:
            sent.append(c["coin"])
    if not sent:
        ex = ", ".join(f"{k}({v})" for k, v in list(stats["excluded"].items())[:6])
        tg_send(cfg, f"💓 [{NAME}] {kst_str(slot)} 규칙 스크리너: 후보 없음 (거래대금 기준 {stats['universe']}개 중 1차 통과 {stats['shortlist']}개)"
                + (f"\n제외된 급등 코인: {ex}" if ex else ""))
    log(f"스크리너 {kst_str(slot)}: 후보 {sent or '없음'} / 1차 {stats['shortlist']} / 탈락 {stats['rejected']}")
    return sent

def cmd_run(cfg, args):
    """cron at each run hour (+:10 retry). Screener mode: screen + propose. Assistant mode: expiry + follow-up only."""
    require_own_token(cfg)
    slot = slot_of(now_ms()); real_slot = slot is not None
    if slot is None:
        if "--now" not in args:
            log(f"지금은 {'/'.join(f'{h:02d}:00' for h in SLOTS)} 회차 시간이 아니에요. 그래도 돌리려면 run --now"); return
        slot = now_ms()
    with Lock(120) as ok:
        if not ok:
            log("다른 작업이 진행 중이라 건너뛰어요."); return
        st = load_state(cfg)
        follow_all(cfg, st)
        key = f"{slot}"
        if cfg["proposal_source"] == "screener" and key not in st["slots_done"]:
            if kill_switch_on(cfg):
                tg_send(cfg, f"[{NAME}] ⛔ 킬 스위치 ON → 이번 회차 제안 안 해요. 재개: /sfresume")
            else:
                run_screener_slot(cfg, st, slot)
            st["slots_done"] = (st["slots_done"] + [key])[-60:]
        save_json(state_path(cfg), st)
    if real_slot:
        shadow_run(cfg, slot)     # (1.3.2) after the live lock is released; reads only, writes shadow_fallback.csv only

def cmd_watchdog(cfg):
    """cron :45 of each run hour in assistant mode: if no signed feed message arrived for this slot, notify the operator and (auto_fallback) run the screener."""
    require_own_token(cfg)
    if cfg["proposal_source"] != "assistant":
        return
    slot = slot_of(now_ms())
    if slot is None:
        return
    with Lock(120) as ok:
        if not ok:
            return
        st = load_state(cfg)
        poll_feed(cfg, st)
        got = [e for e in st["feed_log"] if e.get("iat", 0) >= slot - 30 * 60_000 and not str(e.get("result", "")).startswith("refused: 필드")]
        key = f"{slot}"
        if got:
            st["feed_miss"] = 0
        if not got and key not in st["slots_done"]:
            n = st["feed_miss"] = int(st.get("feed_miss") or 0) + 1            # (1.7) consecutive missed slots
            gw = guard_refusal(cfg, st)
            if not cfg.get("auto_fallback"):
                why = " auto_fallback=false 라 이번 회차는 쉬어요."
            elif not cfg.get("fallback_buttons", True):
                why = " fallback_buttons=false 라 대체 버튼은 안 보내고 이번 회차는 쉬어요."
            elif kill_switch_on(cfg):
                why = " 킬 스위치 ON 이라 이번 회차는 쉬어요."
            elif gw:
                why = f" {gw} → 대체 버튼도 안 보내요."
            else:
                why = ""
            fb = not why
            tg_send(cfg, f"[{NAME}] ⚠️ 피드 미수신 {n}회차째: {kst_str(slot)} 회차 피코 제안이 안 왔어요 (구독 종료/오류?)."
                    + (" 대신 규칙 스크리너로 후보를 찾아요 (승인 버튼)." if fb else why)
                    + ("\n연속으로 안 와요 → 피코 쪽 피드 설정(SCALP_FEED_URL/SECRET)이나 서버 set-feed 를 확인해 주세요." if n >= 2 else ""))
            if fb:
                run_screener_slot(cfg, st, slot)
            st["slots_done"] = (st["slots_done"] + [key])[-60:]
        write_journal(cfg, st)
        save_json(state_path(cfg), st)

def cmd_tick(cfg, seconds=50):
    """cron every minute. Follow-up orders once, then long-poll Telegram (and the feed) for ~50 s."""
    if not tg_enabled(cfg):
        return
    require_own_token(cfg)
    with Lock(0, ".poll.lock") as single:
        if not single:
            return
        t_end = time.time() + seconds
        account_snapshot(cfg)          # botboard 자산 카드용 (5분에 한 번, 실패해도 tick 계속)
        income_sync(cfg)               # (1.3) 수수료·펀딩·실현손익 기록 (15분에 한 번, 실패해도 tick 계속)
        try:
            real_sync(cfg)             # (1.7) 실전 체결 대조 real_trades.csv (30분에 한 번, 상태 파일은 안 바꿈)
        except Exception as e:
            log(f"실전 체결 대조 실패: {type(e).__name__}")
        with Lock(30) as ok:
            if not ok:
                return
            st = load_state(cfg); poll_feed(cfg, st); follow_all(cfg, st); guard_tick(cfg, st); save_json(state_path(cfg), st)
            offset = st.get("tg_offset", 0)
            try:
                order_sync(cfg, st)    # (1.5) 바이낸스 주문 vs 봇 상태 → order_sync.json (봇보드 ⚠️), 주문은 안 바꿈
            except Exception as e:
                log(f"주문 비교 실패: {type(e).__name__}")
        while time.time() < t_end - 2:
            try:
                ups = tg_updates(cfg, offset, max(1, min(25, int(t_end - time.time()) - 2)))
            except Exception as e:
                log(f"텔레그램 확인 실패: {type(e).__name__}"); return
            if not ups:
                continue
            with Lock(60) as ok:
                if not ok:
                    return
                st = load_state(cfg)
                for u in ups:
                    st["tg_offset"] = max(st.get("tg_offset", 0), u["update_id"] + 1)
                    try:
                        handle_update(cfg, st, u)
                    except Exception as e:
                        log(f"업데이트 처리 오류: {e}")
                    save_json(state_path(cfg), st)   # save after every update: a button press is never handled twice
                write_journal(cfg, st)
                offset = st["tg_offset"]

def cmd_scan(cfg):
    st = load_state(cfg)
    cands, stats = screen(cfg, st)
    print(f"거래대금 기준 {stats['universe']}개, 24h 상승 1차 통과 {stats['shortlist']}개")
    for k, v in stats["excluded"].items():
        print(f"  제외 {k}: {v}")
    for k, v in stats["rejected"].items():
        print(f"  탈락 {k}: {v}")
    for c in cands:
        print(f"✅ {c['coin']}: 현재 {c['price']:g}, 진입 {c['entry']:g}, 손절 {c['stop']:g}, 익절 {c['tp']:g}, RR {c['rr']}, "
              f"24h {c['chg24']:+.1f}%, 거래량 {c['vol_x']}배, RSI1h {c['rsi1h']}, ATR1h {c['atr1h_pct']}%")
    if not cands:
        print("후보 없음")

def cmd_check(cfg):
    base = fbase(cfg)
    print(f"1) Binance 선물 서버 {base} ({'테스트넷' if cfg.get('testnet') else '실서버'})")
    try:
        stime = http("GET", base + "/fapi/v1/time")["serverTime"]
        print(f"   OK. 시간 차이 {stime - int(time.time() * 1000)} ms (봇은 매번 바이낸스 시간으로 보정, -1021 이면 재동기화 후 1회 재시도)")
    except Exception as e:
        print("   실패:", e)
    print(f"2) 모드: dry_run={cfg['dry_run']}, 레버리지 1배 고정, 숏 꺼짐, 제안 출처={cfg['proposal_source']}, "
          f"auto_fallback={cfg['auto_fallback']}, 1회 ${cfg['per_trade_usdt']:g}, 늦은 승인 보호 {cfg['min_stop_distance_pct']}%, "
          f"진입가 대기 wait_for_entry={cfg.get('wait_for_entry', True)}")
    owner = shared_token_owner(cfg)
    print(f"3) 텔레그램: {'설정됨' if tg_enabled(cfg) else '없음'}"
          + (f" ❌ {owner} 와 같은 토큰 → 새 봇이 필요해요 (set-token)" if owner else (" (전용 봇 ✅)" if cfg.get('telegram_token') else "")))
    if cfg.get("telegram_token") and not owner:
        try:
            me = tg_call(cfg, "getMe", {})
            print(f"   봇 이름 @{me['result'].get('username')}")
        except Exception as e:
            print(f"   getMe 실패 ({type(e).__name__}) → 토큰 확인")
    fs = cfg.get("feed_secret") or ""
    print(f"4) 피코 제안 피드: url={'설정됨' if cfg.get('feed_url') else '없음'}, 비밀키={'OK' if len(fs) >= 32 else '없음/짧음'}")
    if cfg.get("feed_url"):
        try:
            n = len(feed_fetch(cfg, "13h")); print(f"   피드 접속 OK (최근 13시간 메시지 {n}개)")
        except Exception as e:
            print(f"   피드 접속 실패 ({type(e).__name__})")
    print(f"5) 제외 코인(다른 봇 포함): {sorted(set(cfg['exclude_coins']) | other_bot_coins(cfg))}")
    if not cfg["api_key"]:
        print("6) API 키 없음 → 생략 (모의는 키 없이 돼요)"); return
    for d in cfg["other_bot_dirs"]:
        dd = os.path.expanduser(d)
        k = load_json(os.path.join(dd, "config.json"), {}).get("api_key")
        envp = os.path.join(dd, ".env")
        if os.path.exists(envp):
            for line in open(envp, encoding="utf-8"):
                if "API_KEY=" in line:
                    k = line.split("=", 1)[1].strip().strip('"').strip("'")
        if k:
            print(f"   API 키: {d} 와 {'같은 키 ❌ (선물 전용 키를 따로 만드세요)' if fp(k) == fp(cfg['api_key']) else '다른 키 ✅'}")
    try:
        print(f"6) API 키 OK. 선물 지갑 USDT 사용 가능 {usdt_available(cfg):.2f}")
        try:
            check_account_mode(cfg); print("   계정 모드: 단방향 + 단일자산 ✅ (코인별 격리 1배는 진입 직전에 맞추고 다시 확인해요)")
        except ModeError as e:
            print("   ⚠️", e)
        oo = signed(cfg, "GET", "/fapi/v1/openOrders")
        mine = [o for o in oo if str(o.get("clientOrderId", "")).startswith(cfg["client_order_prefix"])]
        try:
            ao = signed(cfg, "GET", "/fapi/v1/openAlgoOrders")
            ao = ao.get("orders", ao) if isinstance(ao, dict) else ao
        except Exception:
            ao = []
        mine_a = [a for a in ao if str(a.get("clientAlgoId", "")).startswith(cfg["client_order_prefix"])]
        print(f"   열린 주문: 단타봇F 지정가 {len(mine)}건 / 전체 {len(oo)}건, 손절(algo) {len(mine_a)}건 (scf_ 주문만 건드려요)")
    except Exception as e:
        print("6) 키 확인 실패:", e); return
    if cfg.get("testnet"):
        print("7) 테스트넷 키는 권한 조회가 없어요 → 생략"); return
    try:
        r = key_permissions(cfg)
        print(f"7) 키 권한: 선물={r.get('enableFutures')}, 출금={r.get('enableWithdrawals')}, IP제한={r.get('ipRestrict')}, 현물거래={r.get('enableSpotAndMarginTrading')}")
        if not r.get("enableFutures"): print("   ⚠️ 선물 권한이 꺼져 있어요 (Enable Futures).")
        if r.get("enableWithdrawals"): print("   ⚠️ 출금 권한이 켜져 있어요. 바로 끄세요.")
        if not r.get("ipRestrict"): print("   ⚠️ IP 제한이 꺼져 있어요. <SERVER_IP> 만 허용하세요.")
        if r.get("enableSpotAndMarginTrading"): print("   ⚠️ 현물 거래 권한도 켜져 있어요. 선물 전용 키는 현물을 꺼 두는 게 좋아요.")
    except Exception as e:
        print("7) 키 권한 조회 실패:", e)

def cmd_prepare(cfg):
    """One-time, only when the operator runs it: account-wide one-way + single-asset mode (ISOLATED/1x is set per coin before each entry)."""
    print(f"선물 계정 준비 ({'테스트넷' if cfg.get('testnet') else '실서버'})")
    d = signed(cfg, "GET", "/fapi/v1/positionSide/dual")
    if d.get("dualSidePosition") in (True, "true"):
        signed(cfg, "POST", "/fapi/v1/positionSide/dual", {"dualSidePosition": "false"}); print("  포지션 모드: 헤지 → 단방향 ✅")
    else:
        print("  포지션 모드: 단방향 ✅")
    m = signed(cfg, "GET", "/fapi/v1/multiAssetsMargin")
    if m.get("multiAssetsMargin") in (True, "true"):
        signed(cfg, "POST", "/fapi/v1/multiAssetsMargin", {"multiAssetsMargin": "false"}); print("  멀티에셋 → 단일자산 ✅")
    else:
        print("  단일자산 모드 ✅")

def cmd_reclassify(cfg, args):
    """reclassify [COIN] [stop|tp|closed_outside]: re-check closed_outside trades against the exchange (read-only queries),
    relabel them, cancel leftover scf_ orders of that trade, rewrite the journal. P&L is unchanged (it already came from fills)."""
    coin = args[0].upper() if args else None
    force = args[1].lower() if len(args) > 1 else None
    if force and force not in ("stop", "tp", "closed_outside"):
        sys.exit("라벨은 stop / tp / closed_outside 중 하나예요.")
    with Lock(60) as ok:
        if not ok:
            sys.exit("다른 작업이 실행 중이에요. 1분 뒤 다시 해 주세요.")
        st = load_state(cfg); n = 0
        for pid in st["order"]:
            p = st["proposals"][pid]; t = p.get("trade") or {}
            if t.get("status") != "closed" or t.get("mode") != "live" or (coin and p["coin"] != coin):
                continue
            if t.get("exit_reason") != "closed_outside" and not (force and coin):
                continue
            if force:
                why, ev = force, "수동 지정"
            else:
                t.pop("close_wait", None); t["close_wait"] = 99
                why, ev = classify_close(cfg, p, t)
            left = cleanup_leftovers(cfg, p, t)
            old = t.get("exit_reason")
            if why in ("stop", "tp", "closed_outside") and why != old:
                t["exit_reason"] = why; t["notes"].append(f"재분류 {old} → {why}: {ev}")
            n += 1
            print(f"{pid} {p['coin']}: {old} → {t['exit_reason']} | {ev} | 손익 ${t.get('pnl_usdt', 0):+.2f} | 남은 주문 취소 {left}건")
        save_json(state_path(cfg), st); write_journal(cfg, st)
        print(f"완료: {n}건 확인, 일지 다시 씀 → {journal_path(cfg)}" if n else "대상 거래가 없어요 (closed_outside 로 끝난 실전 거래 없음).")

def trade_broken(t):
    """Booked live trade whose exit could not have come from real fills (exit price 0/empty, nothing sold, or -90% at 1x)."""
    if t.get("mode") != "live":
        return False
    if t.get("status") == "closing":
        return True
    if t.get("status") != "closed" or not t.get("filled_qty"):
        return False
    px = t.get("exit_px")
    if not isinstance(px, (int, float)) or px <= 0:
        return True
    if float(t.get("sold_qty") or 0) <= 0:
        return True
    pct = t.get("pnl_pct")
    return isinstance(pct, (int, float)) and pct <= -90

def cmd_repair_journal(cfg, args):
    """repair-journal [COIN] [--apply] [--all]: re-book live trades whose exit was recorded wrong (exit price 0 / -100%),
    from the exchange's own fills (userTrades), then the income ledger (REALIZED_PNL+COMMISSION+FUNDING_FEE).
    Read-only queries. Dry-run by default; --apply backs up state + journal into backups/ first, then rewrites them.
    --all: also re-check every closed live trade and fix those that differ from the exchange by more than $0.05."""
    apply_ = "--apply" in args; all_ = "--all" in args
    coin = next((a.upper() for a in args if not a.startswith("--")), None)
    with Lock(60) as ok:
        if not ok:
            sys.exit("다른 작업이 실행 중이에요. 1분 뒤 다시 해 주세요.")
        st = load_state(cfg)
        try:
            ledger = read_income()
        except Exception:
            ledger = []
        fixes = []
        trades = [(pid, st["proposals"][pid]) for pid in st["order"]]
        for pid, p in trades:
            t = p.get("trade") or {}
            if t.get("mode") != "live" or (coin and p["coin"] != coin) or not t.get("filled_qty"):
                continue
            broken = trade_broken(t)
            if not broken and not (all_ and t.get("status") == "closed"):
                continue
            start = int(t.get("placed_ms", t.get("filled_ms", 0))) - 60_000
            nxt = [int(q["trade"]["placed_ms"]) for _, q in trades if q is not p and q["symbol"] == p["symbol"] and q.get("trade")
                   and q["trade"].get("mode") == "live" and int(q["trade"].get("placed_ms") or 0) > start + 60_000]
            end = int(t["exit_ms"]) + 30 * 60_000 if t.get("exit_ms") and t.get("status") == "closed" else now_ms() + 60_000
            if nxt:
                end = min(end, min(nxt) - 1)
            b, how = None, ""
            try:
                fs, src, last = exit_fills(cfg, p, t, start, end, tries=1)
                if float(t.get("net_qty") or 0) > 0 and fs["qty"] >= float(t["net_qty"]) * 0.999 - 1e-12 and fs["avg"] > 0:
                    try:
                        fund = funding_paid(cfg, p["symbol"], start, end)
                    except Exception:
                        fund = float(t.get("funding_usdt") or 0)
                    b = booking_from_fills(t, fs, fund, src); how = "체결 내역" if src == "fills" else "주문 기록"
                    b["exit_ms"] = int(last or t.get("exit_ms") or now_ms())
            except Exception as e:
                how = f"체결 조회 실패 {type(e).__name__}"
            if b is None:
                inc = None
                try:
                    inc = income_exit(cfg, p["symbol"], start, end)
                except Exception:
                    inc = None
                if not inc and ledger:
                    inc = income_exit(cfg, p["symbol"], start, end, rows=ledger)
                if inc:
                    b = booking_from_income(t, inc); how = "income 기록"
                    b["exit_ms"] = int(inc["last"] or t.get("exit_ms") or now_ms())
            old = t.get("pnl_usdt")
            if b is None:
                print(f"{pid} {p['coin']} {iso(t.get('exit_ms')) or '-'}: 거래소 기록을 못 찾았어요 ({how or '체결·income 없음'}) → 그대로 둬요")
                continue
            if not broken and isinstance(old, (int, float)) and abs(old - b["pnl_usdt"]) <= 0.05:
                continue
            fixes.append((pid, p, t, b, how))
            print(f"{pid} {p['coin']} 종료 {iso(t.get('exit_ms')) or '-'} [{t.get('exit_reason') or t.get('closing_why')}]: "
                  f"손익 {('$%+.2f' % old) if isinstance(old, (int, float)) else '-'} → ${b['pnl_usdt']:+.2f} ({b['pnl_pct']:+.2f}%), "
                  f"종료가 {t.get('exit_px') or 0:g} → {b['exit_px'] or 0:g}, 수수료 ${b['fees_usdt']:.4f}, 펀딩 ${b['funding_usdt']:+.4f} ← {how}")
        if not fixes:
            print("고칠 거래가 없어요." + ("" if all_ else " (전체 비교는 --all)"))
            return
        if not apply_:
            print(f"\n{len(fixes)}건 고칠 수 있어요. 아직 아무것도 안 바꿨어요 (미리보기). 적용: repair-journal{' ' + coin if coin else ''}"
                  f"{' --all' if all_ else ''} --apply")
            return
        bdir = os.path.join(HERE, "backups", "repair-" + now_kst().strftime("%Y%m%d-%H%M%S"))
        os.makedirs(bdir, exist_ok=True)
        import shutil
        for f in (state_path(cfg), journal_path(cfg)):
            if os.path.exists(f):
                shutil.copy2(f, os.path.join(bdir, os.path.basename(f)))
        for pid, p, t, b, how in fixes:
            old = t.get("pnl_usdt"); oldpx = t.get("exit_px")
            why = t.get("exit_reason") if t.get("status") == "closed" else (t.get("closing_why") or "closed_outside")
            t.update(b); t.update(status="closed", exit_reason=why)
            for k in ("closing_why", "book_tries"):
                t.pop(k, None)
            t.setdefault("notes", []).append(f"repair-journal {now_kst().strftime('%m-%d %H:%M')}: 손익 {old} → {b['pnl_usdt']}, "
                                             f"종료가 {oldpx} → {b['exit_px']} ({how})")
        save_json(state_path(cfg), st); write_journal(cfg, st)
        print(f"\n적용: {len(fixes)}건 고침. 백업 → {bdir}\n일지 다시 씀 → {journal_path(cfg)}")

def cmd_snapshot(cfg):
    snap = account_snapshot(cfg, force=True)
    if not snap:
        e = (load_json(snap_paths()[0], None) or {}).get("error")
        print("계좌 스냅샷 실패: " + (e or "API 키가 없거나 테스트넷이에요")); sys.exit(1)
    t = snap["transfers"]
    print(f"계좌 스냅샷 저장 ({snap['time_kst']}) → {SNAP_FILE}, {SNAP_HIST}")
    print(f"  선물 지갑 총자산(마진 잔고) ${snap['margin_balance']:.2f} · 지갑 잔고 ${snap['wallet_balance']:.2f} · "
          f"미실현 ${snap['unrealized_pnl']:+.2f} · 사용 가능 ${snap['available_balance']:.2f}")
    print(f"  {kst_str(t['since_ms'])} 이후 순입금(이체) ${t['net']:+.2f} ({len(t['recent'])}건)")

def cmd_status(cfg):
    print(status_text(cfg, load_state(cfg)))

def config_set(updates):
    dst = os.path.join(HERE, "config.json")
    base = load_json(dst, None) or load_json(os.path.join(HERE, "config.example.json"), {})
    base.update(updates)
    save_json(dst, base); os.chmod(dst, 0o600)

def cmd_import_c4(args):
    """Copies telegram_chat_id only. The Binance key is NOT copied: the futures bot needs its own futures-only key (set-keys)."""
    src = os.path.expanduser("~/c4bot/config.json")
    if not os.path.exists(src):
        sys.exit(f"{src} 이 없어요.")
    c4 = load_json(src, {})
    done = {k: c4[k] for k in ["telegram_chat_id"] if c4.get(k)}
    config_set(done)
    print("복사 완료 (값은 표시 안 함):", ", ".join(done) or "없음")
    print("텔레그램 토큰과 Binance 키는 복사하지 않아요. 새 BotFather 봇 토큰은 set-token, 선물 전용 키는 set-keys 로 넣으세요.")

def env_set(updates):
    p = os.path.join(HERE, ".env")
    lines = [l.rstrip("\n") for l in open(p, encoding="utf-8")] if os.path.exists(p) else []
    for k, v in updates.items():
        lines = [l for l in lines if not l.startswith(k + "=")] + [f"{k}={v}"]
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    os.chmod(p, 0o600)

def cmd_set_token():
    tok = getpass.getpass("새 단타봇F 텔레그램 토큰 (숫자:영문, 화면에 안 보여요): ").strip()
    if tok.lower().startswith("bot"):
        tok = tok[3:]
    if not re.fullmatch(r"\d{5,}:[A-Za-z0-9_-]{30,}", tok):
        sys.exit("토큰 형식이 아니에요 (숫자:영문). 다시 복사해 주세요.")
    cfg = dict(DEFAULT_CFG, telegram_token=tok)
    if shared_token_owner(cfg):
        sys.exit("c4봇/S7봇/현물 단타봇과 같은 토큰이에요. BotFather 에서 /newbot 으로 새 봇을 만들어 주세요.")
    try:
        me = tg_call(cfg, "getMe", {})["result"]
    except Exception as e:
        sys.exit(f"토큰 확인 실패 ({type(e).__name__}). 다시 복사해 주세요.")
    config_set({"telegram_token": tok})
    print(f"저장 완료: @{me.get('username')} (토큰 값은 표시 안 함). 텔레그램에서 이 봇에게 /start 를 보내 주세요.")

def cmd_set_keys():
    k = getpass.getpass("단타봇F 선물 전용 Binance API Key (화면에 안 보여요): ").strip()
    s = getpass.getpass("API Secret (화면에 안 보여요): ").strip()
    if len(k) < 20 or len(s) < 20:
        sys.exit("키 길이가 이상해요.")
    env_set({ENV_PREFIX + "API_KEY": k, ENV_PREFIX + "API_SECRET": s})
    print(f"저장 완료: .env (권한 600, 지문 {fp(k)[:6]}…, 값은 표시 안 함)")

def cmd_set_feed(args):
    """set-feed: enter feed URL + secret (hidden). set-feed --new: generate both and print ONCE to copy into the assistant's secrets."""
    if "--copy-spot" in args:   # share the spot scalpbot feed: one assistant message -> both bots (values never printed)
        src = load_json(os.path.expanduser("~/scalpbot/config.json"), {}) or {}
        if not (str(src.get("feed_url", "")).startswith("https://") and len(str(src.get("feed_secret", ""))) >= 32):
            sys.exit("~/scalpbot/config.json 에 feed_url / feed_secret 이 없어요.")
        config_set({"feed_url": src["feed_url"], "feed_secret": src["feed_secret"]})
        print("현물 단타봇 피드를 같이 쓰도록 저장했어요 (값은 표시 안 함). 같은 제안이 두 봇에 다 와요.")
        return
    if "--new" in args:
        import secrets as _s
        url = "https://ntfy.sh/DROPME_scf-" + _s.token_hex(12)
        sec = _s.token_hex(32)
        config_set({"feed_url": url, "feed_secret": sec})
        print("저장 완료. 아래 두 값을 Grok Bot 비밀값 설정에 한 번만 넣으세요 (채팅·스크린샷 금지):")
        print("  SCALPF_FEED_URL    =", url)
        print("  SCALPF_FEED_SECRET =", sec)
        print("다 넣었으면 clear 로 화면을 지우세요.")
        return
    url = input("피드 URL (예: https://ntfy.sh/DROPME_example): ").strip()
    sec = getpass.getpass("피드 비밀키 (64자, 화면에 안 보여요): ").strip()
    if not url.startswith("https://") or len(sec) < 32:
        sys.exit("URL 은 https:// 로 시작하고 비밀키는 32자 이상이어야 해요.")
    config_set({"feed_url": url, "feed_secret": sec})
    print("저장 완료 (비밀키는 표시 안 함)")

def cmd_tgtest(cfg):
    require_own_token(cfg)
    if not tg_enabled(cfg):
        sys.exit("텔레그램 설정이 없어요. import-c4 와 set-token 을 먼저 하세요.")
    tg_try(cfg, "setMyCommands", {"commands": [{"command": "sfstatus", "description": "선물 단타 현황"},
                                               {"command": "sfstop", "description": "진입 중지 + 미체결 취소"},
                                               {"command": "sfresume", "description": "재개"},
                                               {"command": "autooff", "description": "새벽 자동주문 끄기 (버튼으로 받기)"},
                                               {"command": "autoon", "description": "새벽 자동주문 켜기"}]})
    r = tg_try(cfg, "sendMessage", {"chat_id": cfg["telegram_chat_id"], "text": f"[{NAME}] 텔레그램 연결 테스트 ✅",
                                    "reply_markup": {"inline_keyboard": [[{"text": "버튼 테스트", "callback_data": "sf:t:test"}]]}})
    print("텔레그램 전송 OK" if r and r.get("ok") else "전송 실패 → 이 봇에게 /start 를 먼저 보냈는지 확인하세요")

# ---------------------------------------------------------------- selftest (fake Binance + fake Telegram, no network)
# ================================================================ selftest: fake Binance USDT-M futures (no network)
class FakeFutures:
    """Tiny one-way USDT-M exchange: LIMIT (GTX/GTC, reduceOnly), MARKET, Algo STOP_MARKET, positions, userTrades, income.
    Maker fee 0.02%, taker 0.05%, fees in USDT."""
    MAKER, TAKER = 0.0002, 0.0005
    def __init__(self, clock):
        self.clock = clock                       # function -> ms
        self.px, self.bal, self.pos, self.ent = {}, 1000.0, {}, {}
        self.mt, self.lev, self.lev_override, self.refuse_isolated = {}, {}, {}, set()
        self.dual = False; self.multi = False; self.algo_404 = False; self.fail_1021 = 0; self.auto_fill_maker = False
        self.trade_lag = 0; self.income_fills = False; self.order_get_fail = False
        self.orders, self.algos, self.trades, self.income, self.calls = {}, {}, [], [], []
        self.nid = 1000
    # -- helpers
    def err(self, code, msg, http=400):
        raise HttpError(http, json.dumps({"code": code, "msg": msg}))
    def _new(self, **o):
        self.nid += 1; o.update(orderId=self.nid, executedQty="0", cumQuote="0", avgPrice="0", status=o.get("status", "NEW"))
        self.orders[self.nid] = o; return o
    def _fill(self, o, qty, px, maker):
        sym = o["symbol"]; amt = self.pos.get(sym, 0.0)
        if o.get("reduceOnly") == "true":
            qty = min(qty, abs(amt))
            if qty <= 0:
                o["status"] = "EXPIRED"; return
        fee = qty * px * (self.MAKER if maker else self.TAKER)
        rp = 0.0
        if o["side"] == "BUY":
            self.ent[sym] = (self.ent.get(sym, 0) * amt + px * qty) / (amt + qty) if amt + qty else 0; self.pos[sym] = amt + qty
        else:
            rp = (px - self.ent.get(sym, px)) * qty; self.pos[sym] = round(amt - qty, 12)
        self.bal += rp - fee
        ex = float(o["executedQty"]) + qty
        o["cumQuote"] = str(float(o["cumQuote"]) + qty * px); o["executedQty"] = str(ex); o["avgPrice"] = str(float(o["cumQuote"]) / ex)
        o["status"] = "FILLED" if ex >= float(o["origQty"]) - 1e-12 else "PARTIALLY_FILLED"
        self.trades.append({"symbol": sym, "orderId": o["orderId"], "side": o["side"], "price": str(px), "qty": str(qty),
                            "quoteQty": str(qty * px), "commission": str(fee), "commissionAsset": "USDT", "realizedPnl": str(rp),
                            "maker": maker, "time": self.clock(), "_lag": self.trade_lag})
        if self.income_fills:
            self.nid += 1
            self.income.append({"symbol": sym, "incomeType": "COMMISSION", "income": str(-fee), "asset": "USDT", "time": self.clock(), "tranId": self.nid})
            if o["side"] == "SELL":
                self.income.append({"symbol": sym, "incomeType": "REALIZED_PNL", "income": str(rp), "asset": "USDT", "time": self.clock(), "tranId": self.nid})
    def find(self, prm):
        if prm.get("origClientOrderId"):
            for o in self.orders.values():
                if o["clientOrderId"] == prm["origClientOrderId"]:
                    return o
            self.err(-2013, "Order does not exist.")
        return self.orders[int(prm["orderId"])]
    def set_price(self, sym, px):
        self.px[sym] = px
        for o in list(self.orders.values()):
            if o["symbol"] != sym or o["status"] not in ("NEW", "PARTIALLY_FILLED") or o["type"] != "LIMIT":
                continue
            p = float(o["price"]); left = float(o["origQty"]) - float(o["executedQty"])
            if (o["side"] == "BUY" and px <= p) or (o["side"] == "SELL" and px >= p):
                self._fill(o, left, p, True)
        for a in list(self.algos.values()):
            if a["symbol"] != sym or a["algoStatus"] != "NEW":
                continue
            t = float(a["triggerPrice"])
            if (a["side"] == "SELL" and px <= t) or (a["side"] == "BUY" and px >= t):
                o = self._new(symbol=sym, side=a["side"], type="MARKET", origQty=a["quantity"], clientOrderId="autoclose_" + str(a["algoId"]),
                              reduceOnly="true")
                self._fill(o, float(a["quantity"]), px, False)
                a.update(algoStatus="FINISHED", actualOrderId=str(o["orderId"]), actualPrice=str(px))
    def funding(self, sym, amount):
        self.income.append({"symbol": sym, "incomeType": "FUNDING_FEE", "income": str(amount), "asset": "USDT", "time": self.clock()})
        self.bal += amount
    # -- API
    def __call__(self, cfg, method, path, params=None, base=None):
        prm = dict(params or {}); self.calls.append((method, path, prm))
        if self.fail_1021:
            self.fail_1021 -= 1; self.err(-1021, "Timestamp for this request is outside of the recvWindow.")
        sym = prm.get("symbol")
        if path == "/fapi/v1/positionSide/dual":
            if method == "POST":
                self.dual = prm["dualSidePosition"] == "true"; return {"code": 200}
            return {"dualSidePosition": self.dual}
        if path == "/fapi/v1/multiAssetsMargin":
            if method == "POST":
                self.multi = prm["multiAssetsMargin"] == "true"; return {"code": 200}
            return {"multiAssetsMargin": self.multi}
        if path == "/fapi/v1/marginType":
            if sym in self.refuse_isolated:
                self.err(-4048, "Margin type cannot be changed if there exists position.")
            if self.mt.get(sym) == "ISOLATED":
                self.err(-4046, "No need to change margin type.")
            self.mt[sym] = prm["marginType"]; return {"code": 200}
        if path == "/fapi/v1/leverage":
            self.lev[sym] = self.lev_override.get(sym, int(prm["leverage"]))
            return {"symbol": sym, "leverage": self.lev[sym], "maxNotionalValue": "1000000"}
        if path == "/fapi/v1/symbolConfig":
            return [{"symbol": sym, "marginType": self.mt.get(sym, "CROSSED"), "leverage": self.lev.get(sym, 20)}]
        if path == "/fapi/v3/positionRisk":
            a = self.pos.get(sym, 0.0); e = self.ent.get(sym, 0.0); lv = self.lev.get(sym, 20)
            return [{"symbol": sym, "positionAmt": str(a), "entryPrice": str(e), "markPrice": str(self.px.get(sym, 0)),
                     "liquidationPrice": str(round(e * (1 - 1 / lv + 0.005), 6) if a > 0 and lv > 1 else 0)}]
        if path == "/fapi/v3/balance":
            return [{"asset": "USDT", "balance": str(self.bal), "availableBalance": str(self.bal)}]
        if path == "/fapi/v3/account":
            return {"totalWalletBalance": str(self.bal), "totalUnrealizedProfit": "0", "totalMarginBalance": str(self.bal), "availableBalance": str(self.bal)}
        if path == "/fapi/v1/order" and method == "POST":
            if prm["type"] not in ("LIMIT", "MARKET"):
                self.err(-4120, "Order type not supported for this endpoint. Please use the Algo Order API endpoints instead.")
            px = self.px[sym]; q = float(prm["quantity"])
            if prm.get("reduceOnly") == "true":
                amt = self.pos.get(sym, 0.0)
                if (prm["side"] == "SELL" and amt <= 0) or (prm["side"] == "BUY" and amt >= 0):
                    self.err(-2022, "ReduceOnly Order is rejected.")
            if prm["type"] == "MARKET":
                o = self._new(symbol=sym, side=prm["side"], type="MARKET", origQty=prm["quantity"], clientOrderId=prm["newClientOrderId"],
                              reduceOnly=prm.get("reduceOnly", "false"))
                self._fill(o, q, px, False); return dict(o)
            p = float(prm["price"]); cross = (prm["side"] == "BUY" and p >= px) or (prm["side"] == "SELL" and p <= px)
            if prm["timeInForce"] == "GTX" and cross:
                self.err(-5022, "Due to the order could not be executed as maker, the Post Only order will be rejected.")
            o = self._new(symbol=sym, side=prm["side"], type="LIMIT", price=prm["price"], origQty=prm["quantity"],
                          clientOrderId=prm["newClientOrderId"], timeInForce=prm["timeInForce"], reduceOnly=prm.get("reduceOnly", "false"))
            if cross:
                self._fill(o, q, px, False)
            elif self.auto_fill_maker:
                self._fill(o, q, p, True)
            return dict(o)
        if path == "/fapi/v1/order" and method == "GET":
            if self.order_get_fail:
                self.err(-1000, "An unknown error occured while processing the request.")
            return dict(self.find(prm))
        if path == "/fapi/v1/order" and method == "DELETE":
            o = self.find(prm)
            if o["status"] not in ("NEW", "PARTIALLY_FILLED"):
                self.err(-2011, "Unknown order sent.")
            o["status"] = "CANCELED"; return dict(o)
        if path == "/fapi/v1/algoOrder":
            if self.algo_404:
                raise HttpError(404, "Not Found")
            if method == "POST":
                t = float(prm["triggerPrice"]); px = self.px[sym]
                if (prm["side"] == "SELL" and px <= t) or (prm["side"] == "BUY" and px >= t):
                    self.err(-2021, "Order would immediately trigger.")
                assert "stopPrice" not in prm and prm["algoType"] == "CONDITIONAL"
                self.nid += 1
                a = dict(prm, algoId=self.nid, algoStatus="NEW", actualOrderId="")
                self.algos[self.nid] = a; return dict(a)
            a = self.algos[int(prm["algoId"])]
            if method == "DELETE":
                if a["algoStatus"] != "NEW":
                    self.err(-2011, "Unknown order sent.")
                a["algoStatus"] = "CANCELED"
            return dict(a)
        if path == "/fapi/v1/userTrades":             # trade_lag: new fills stay invisible for that many userTrades calls
            out = []
            for t in self.trades:
                if t["symbol"] != sym or not (prm["startTime"] <= t["time"] <= prm["endTime"]):
                    continue
                if t.get("_lag", 0) > 0:
                    t["_lag"] -= 1; continue
                out.append({k: v for k, v in t.items() if k != "_lag"})
            return out
        if path == "/fapi/v1/income":
            return [r for r in self.income if r["symbol"] == sym and r["incomeType"] == prm["incomeType"]
                    and r["time"] >= prm["startTime"] and r["time"] <= prm.get("endTime", 10 ** 15)]
        if path == "/fapi/v1/openOrders":
            return [dict(o) for o in self.orders.values() if o["status"] in ("NEW", "PARTIALLY_FILLED")]
        if path == "/fapi/v1/openAlgoOrders":
            return [dict(a) for a in self.algos.values() if a["algoStatus"] == "NEW"]
        if path == "/sapi/v1/account/apiRestrictions":
            return {"enableFutures": True, "enableWithdrawals": False, "ipRestrict": True, "enableSpotAndMarginTrading": False}
        raise AssertionError(f"unexpected call {method} {path}")

def _flt(sym, tick=0.0001, step=0.1):
    return {"symbol": sym, "status": "TRADING", "base": sym[:-4], "quote": "USDT", "contract": "PERPETUAL", "tick": tick, "step": step,
            "min_qty": step, "max_mkt_qty": 1e9, "min_notional": 5.0, "tags": [], "types": ["LIMIT", "MARKET"]}

def cmd_selftest():
    import tempfile, contextlib
    g = globals()
    s = sign("NhqPtmdSJYdKjVHjA7PZj4Mge3R5YNiP1e3UZjInClVN65XAbvqqM6A7H5fATj0j",
             "symbol=LTCBTC&side=BUY&type=LIMIT&timeInForce=GTC&quantity=1&price=0.1&recvWindow=5000&timestamp=1499827319559")
    assert s == "c8db56825ae71d6d79447849e617115f4a920fa2acdcab2b053c4b2838bd6b71"
    assert floor_step(0.12345, 0.001) == 0.123 and ceil_step(0.1231, 0.001) == 0.124 and fmt_num(0.1, 0.0001) == "0.1000"
    assert delist_coins_from_title("Binance Will Delist EPIC, QUICK on 2026-10-28") == {"EPIC", "QUICK"}
    assert delist_coins_from_title("Binance Alpha Will Remove SUP, CUDIS (2026-10-09)") == set()
    # ---- hard limits: leverage must be exactly 1, no shorts
    for bad in (2, 3, 0, 1.5, "1", True, 10):
        try:
            validate_cfg(dict(DEFAULT_CFG, leverage=bad)); raise AssertionError(f"leverage {bad!r} accepted")
        except SystemExit:
            pass
    assert validate_cfg(dict(DEFAULT_CFG, leverage=1))["leverage"] == 1 and validate_cfg(dict(DEFAULT_CFG))["leverage"] == 1
    try:
        validate_cfg(dict(DEFAULT_CFG, allow_short=True)); raise AssertionError("short accepted")
    except SystemExit:
        pass
    assert excluded_reason(DEFAULT_CFG, "1000PEPE", {}, set(), set()) == "밈코인"
    names = ("HERE", "now_kst", "tg_call", "signed", "http", "price", "sym_filters", "klines", "tickers24", "fut_symbols",
             "fetch_exclusions", "feed_fetch", "log", "other_bot_coins", "funding_rate", "est_funding", "SLOTS")
    saved = {k: g[k] for k in names}
    saved_off = g["_time_offset"]
    clock = {"t": datetime(2026, 10, 18, 9, 0, 30, tzinfo=KST)}
    tg = {"sent": [], "answers": [], "edits": [], "updates": [], "mid": 0}
    ex = FakeFutures(lambda: now_ms())
    feed = []
    CHAT = "777"; SECRET = "s" * 64
    def fake_tg(cfg, method, params, timeout=20):
        if method == "sendMessage":
            tg["mid"] += 1; tg["sent"].append(params); return {"ok": True, "result": {"message_id": tg["mid"]}}
        if method == "answerCallbackQuery":
            tg["answers"].append(params["text"]); return {"ok": True}
        if method == "editMessageReplyMarkup":
            tg["edits"].append(params["message_id"]); return {"ok": True}
        if method == "getUpdates":
            ups = [u for u in tg["updates"] if u["update_id"] >= params["offset"]]; tg["updates"] = []; return {"ok": True, "result": ups}
        return {"ok": True, "result": {}}
    def press(data, uid=CHAT, chat=CHAT):
        n = len(tg["updates"]) + int(time.time() * 1000) % 100000
        return {"update_id": n, "callback_query": {"id": f"cq{n}", "from": {"id": int(uid)}, "message": {"chat": {"id": int(chat)}}, "data": data}}
    def deliver(cfg, st, *ups):
        for u in ups:
            handle_update(cfg, st, u)
    def env(payload, secret=SECRET):
        p = json.dumps(payload, separators=(",", ":"))
        return json.dumps({"p": p, "sig": feed_sig(secret, p)})
    def posts(path="/fapi/v1/order"):
        return [c[2] for c in ex.calls if c[1] == path and c[0] == "POST"]
    try:
        # ---- -1021: re-sync the clock once and retry
        urls = []
        def fake_http(method, url, headers=None, timeout=20):
            if "/fapi/v1/time" in url:
                return {"serverTime": int(time.time() * 1000) - 2500}
            urls.append(url)
            if len(urls) == 1:
                raise HttpError(400, '{"code":-1021,"msg":"Timestamp for this request was 1000ms ahead of the server\'s time."}')
            return {"ok": True}
        g["http"] = fake_http; g["log"] = lambda m: None; g["_time_offset"] = 0
        assert signed(dict(DEFAULT_CFG, api_key="K" * 64, api_secret="S" * 64), "GET", "/fapi/v1/x") == {"ok": True}
        assert len(urls) == 2 and -3500 < g["_time_offset"] < -1500
        g["http"] = saved["http"]
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "c4bot")); os.makedirs(os.path.join(tmp, "s7bot")); os.makedirs(os.path.join(tmp, "scalpbot"))
            save_json(os.path.join(tmp, "c4bot", "config.json"), {"telegram_token": "111:AAA_c4_token_xxxxxxxxxxxxxxxxxxxxxxxx", "coins": ["BTC", "auto"]})
            save_json(os.path.join(tmp, "c4bot", "state.json"), {"sleeves": {"BTC": {}, "NEAR": {}}})
            save_json(os.path.join(tmp, "scalpbot", "config.json"), {"telegram_token": "333:CCC_spot_scalp_token_xxxxxxxxxxxxxxxxx"})
            g.update(HERE=tmp, now_kst=lambda: clock["t"], tg_call=fake_tg, signed=ex, log=lambda m: None,
                     price=lambda cfg, sym: ex.px[sym], sym_filters=lambda cfg, sym: _flt(sym),
                     fetch_exclusions=lambda cfg: ({"AVA": ["Monitoring"], "PEPE": ["Meme"], "AAPLB": ["bStocks"]}, {"EPIC"}),
                     feed_fetch=lambda cfg, since: list(feed), klines=lambda cfg, sym, iv, limit=120, start=None: [],
                     tickers24=None, fut_symbols=None, funding_rate=lambda cfg, sym: 0.0001,
                     est_funding=lambda cfg, sym, notional, a, b, direction=1: round(-notional * 0.0001, 6))
            g["other_bot_coins"] = saved["other_bot_coins"]
            g["SLOTS"] = (9, 21)          # sections 0-15 were written for the 1.1 schedule (09/21); 1.2 schedule tested in 17
            base = dict(DEFAULT_CFG, run_hours=[9, 21], auto_hours=[], telegram_token="222:BBB_scalpf_token_xxxxxxxxxxxxxxxxxxxx", telegram_chat_id=CHAT,
                        api_key="K" * 64, api_secret="S" * 64, feed_url="https://example.invalid/t", feed_secret=SECRET,
                        other_bot_dirs=[os.path.join(tmp, d) for d in ("c4bot", "s7bot", "s7bot_futures", "scalpbot")])
            live = dict(base, dry_run=False)
            # ---- 0) slots / validity (unchanged from spot)
            m0 = int(datetime(2026, 10, 18, 8, 50, tzinfo=KST).timestamp() * 1000)
            assert validity_end(m0) == int(datetime(2026, 10, 18, 21, 0, tzinfo=KST).timestamp() * 1000)
            assert validity_end(m0 + 12 * 3600_000 + 20 * 60_000) == int(datetime(2026, 10, 19, 9, 0, tzinfo=KST).timestamp() * 1000)
            # ---- 1) token shared with c4bot or the SPOT scalpbot is refused
            for tok in ("111:AAA_c4_token_xxxxxxxxxxxxxxxxxxxxxxxx", "333:CCC_spot_scalp_token_xxxxxxxxxxxxxxxxx"):
                try:
                    require_own_token(dict(base, telegram_token=tok)); raise AssertionError("shared token allowed")
                except SystemExit:
                    pass
            # ---- 2) feed authentication (unchanged)
            st = load_state(live)
            st["excl"] = {"t": now_ms(), "tags": {"AVA": ["Monitoring"], "PEPE": ["Meme"], "AAPLB": ["bStocks"]}, "delist": ["EPIC"]}
            T = now_ms() / 1000
            good = {"v": 1, "type": "proposal", "id": "t-ARB-1", "iat": T - 60, "exp": T + 6 * 3600, "coin": "ARB",
                    "entry": 0.98, "stop": 0.93, "tp": 1.06, "reason": "news", "usdt": 500}
            assert verify_envelope(live, st, json.dumps({"p": json.dumps(good), "sig": "00"}))[1] == "서명 불일치"
            assert verify_envelope(live, st, env(good, "x" * 64))[1] == "서명 불일치"
            assert verify_envelope(live, st, env(dict(good, exp=T - 1)))[1] == "만료됨"
            assert verify_envelope(live, st, env(dict(good, exp=T + 14 * 3600)))[1] == "유효기간이 13시간 초과"
            # ---- 3) signed proposal accepted; $500 capped to $20; replay ignored; short refused
            ex.px.update({"ARBUSDT": 1.0, "OPUSDT": 2.0, "AVAUSDT": 0.37, "BTCUSDT": 60000.0, "PEPEUSDT": 1e-5, "EPICUSDT": 1.0,
                          "LINKUSDT": 10.0, "INJUSDT": 20.0, "TIAUSDT": 5.0, "AEROUSDT": 0.402, "WLDUSDT": 1.0})
            feed[:] = [("m1", env(good)), ("m2", env(good)), ("m3", "garbage")]
            poll_feed(live, st)
            ps = list(st["proposals"].values())
            assert len(ps) == 1 and ps[0]["src"] == "assistant" and ps[0]["usdt"] == 20.0 and st["bad_sig"] == 1
            assert tg_sent_has(tg, "단타 제안 (선물 1배 롱): ARB") and tg["sent"][-1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"].startswith("sf:b:A")
            assert ps[0]["funding_rate"] == 0.0001
            pa = ps[0]
            handle_feed_payload(live, st, dict(good, id="short1", coin="OP", side="SHORT"))
            assert not any(p["coin"] == "OP" for p in st["proposals"].values()) and st["feed_log"][-1]["result"] == "refused: 숏 비활성"
            for i, c in enumerate(["BTC", "NEAR", "PEPE", "AVA", "EPIC"]):
                handle_feed_payload(live, st, dict(good, id=f"x{i}", coin=c))
            refused = [p for p in st["proposals"].values() if p["decision"] == "refused"]
            assert sorted(p["coin"] for p in refused) == ["AVA", "BTC", "EPIC", "NEAR", "PEPE"]
            # coarse futures step (QNT-like: 0.1 contract at ~$204 -> $20 buys nothing) -> refused at proposal time
            g["sym_filters"] = lambda cfg, sym: _flt(sym, 0.01, 0.1) if sym == "QNTUSDT" else _flt(sym)
            ex.px["QNTUSDT"] = 205.0
            pq, why = add_proposal(live, st, "assistant", "QNT", 204.0, 197.9, 212.0, "t")
            assert why and "수량 단위" in why and st["proposals"][pq]["decision"] == "refused"
            g["sym_filters"] = lambda cfg, sym: _flt(sym)
            # ---- 4) only the operator's chat may press buttons
            deliver(live, st, press(f"sf:b:{pa['pid']}", uid="999", chat="999"))
            assert pa["decision"] is None and not posts() and tg["answers"][-1] == "권한이 없어요."
            # ---- 5) approval -> ISOLATED 1x set + read back -> post-only LIMIT long (scf_, <= $20) -> fill -> stop + TP on exchange
            deliver(live, st, press(f"sf:b:{pa['pid']}"))
            buy = posts()[-1]
            assert buy["type"] == "LIMIT" and buy["side"] == "BUY" and buy["timeInForce"] == "GTX" and buy["newClientOrderId"].startswith("scf_B_")
            assert float(buy["quantity"]) * float(buy["price"]) <= 20.0 and buy["price"] == "0.9800" and "reduceOnly" not in buy
            assert ex.mt["ARBUSDT"] == "ISOLATED" and ex.lev["ARBUSDT"] == 1
            assert [c[1] for c in ex.calls].index("/fapi/v1/symbolConfig") < [c[1] for c in ex.calls].index("/fapi/v1/order")
            assert pa["trade"]["status"] == "buy_open" and pa["decision"] == "buy"
            n_orders = len(ex.orders)
            deliver(live, st, press(f"sf:b:{pa['pid']}"))                       # double press: nothing new
            assert len(ex.orders) == n_orders and "이미 처리된" in tg["answers"][-1]
            clock["t"] += timedelta(minutes=20); ex.set_price("ARBUSDT", 0.979)
            follow_all(live, st)
            t = pa["trade"]; al = list(ex.algos.values())[-1]; tpo = posts()[-1]
            assert t["status"] == "protected" and t["net_qty"] == t["filled_qty"] == float(buy["quantity"])     # no dust on futures
            assert al["type"] == "STOP_MARKET" and al["triggerPrice"] == "0.9300" and al["reduceOnly"] == "true" and float(al["quantity"]) == t["filled_qty"]
            assert al["clientAlgoId"].startswith("scf_S_") and "stopPrice" not in al
            assert tpo["type"] == "LIMIT" and tpo["side"] == "SELL" and tpo["reduceOnly"] == "true" and tpo["timeInForce"] == "GTX" and tpo["price"] == "1.0600"
            assert t["entry_maker"] is True and abs(t["entry_fee"] - t["notional"] * FakeFutures.MAKER) < 1e-9
            bal0 = ex.bal
            clock["t"] += timedelta(hours=2); ex.funding("ARBUSDT", -0.003); ex.set_price("ARBUSDT", 1.07)
            follow_all(live, st)
            assert t["status"] == "closed" and t["exit_reason"] == "tp" and al["algoStatus"] == "CANCELED"   # TP filled -> stop cancelled
            exp = t["filled_qty"] * (1.06 - 0.98) - t["filled_qty"] * (1.06 + 0.98) * FakeFutures.MAKER - 0.003
            assert abs(t["pnl_usdt"] - round(exp, 4)) < 1e-4 and t["funding_usdt"] == -0.003
            assert abs((ex.bal - 1000.0) - exp) < 1e-9                          # journal P&L == exchange balance change
            assert tg_sent_has(tg, "ARB 익절") and ex.pos["ARBUSDT"] == 0
            # ---- 6) expiry: unfilled entry cancelled at valid_until; never-pressed proposal expires
            feed[:] = [("m4", env(dict(good, id="t-LINK", coin="LINK", entry=9.6, stop=9.1, tp=10.5)))]
            poll_feed(live, st)
            pl = [p for p in st["proposals"].values() if p["coin"] == "LINK"][0]
            feed[:] = [("m5", env(dict(good, id="t-INJ", coin="INJ", entry=19.5, stop=18.5, tp=21.0)))]
            poll_feed(live, st)
            pi = [p for p in st["proposals"].values() if p["coin"] == "INJ"][0]
            deliver(live, st, press(f"sf:b:{pl['pid']}"))
            assert pl["trade"]["status"] == "buy_open"
            clock["t"] = datetime.fromtimestamp(pl["valid_ms"] / 1000 + 30, KST)
            follow_all(live, st)
            dels = [c for c in ex.calls if c[0] == "DELETE" and c[1] == "/fapi/v1/order"]
            assert dels and int(dels[-1][2]["orderId"]) == pl["trade"]["buy_order_id"] and pl["trade"]["status"] == "cancelled"
            assert pi["decision"] == "expired" and pi["msg_id"] in tg["edits"]
            deliver(live, st, press(f"sf:b:{pi['pid']}"))
            assert pi.get("trade") is None
            # ---- 7) partial fill then expiry -> cancel rest, protect the filled part; 24h time stop closes only own qty
            clock["t"] = datetime(2026, 10, 19, 21, 5, tzinfo=KST)
            feed[:] = [("m6", env(dict(good, id="t-TIA", iat=now_ms() / 1000 - 60, exp=now_ms() / 1000 + 6 * 3600, coin="TIA",
                                       entry=4.9, stop=4.6, tp=5.4)))]
            poll_feed(live, st)
            pt = [p for p in st["proposals"].values() if p["coin"] == "TIA"][0]
            deliver(live, st, press(f"sf:b:{pt['pid']}"))
            ex._fill(ex.orders[pt["trade"]["buy_order_id"]], 2.0, 4.9, True)
            clock["t"] = datetime.fromtimestamp(pt["valid_ms"] / 1000 + 10, KST)
            follow_all(live, st)
            assert pt["trade"]["status"] == "protected" and abs(pt["trade"]["filled_qty"] - 2.0) < 1e-9
            assert float(list(ex.algos.values())[-1]["quantity"]) == 2.0
            ex.pos["TIAUSDT"] += 100.0                                           # the operator adds 100 TIA by hand later
            clock["t"] += timedelta(hours=23); follow_all(live, st)
            assert pt["trade"]["status"] == "protected"                          # 23h: still held
            clock["t"] += timedelta(hours=1, minutes=1); follow_all(live, st)
            sell = posts()[-1]
            assert pt["trade"]["exit_reason"] == "timeout" and sell["type"] == "MARKET" and sell["reduceOnly"] == "true"
            assert float(sell["quantity"]) <= 2.0 and sell["newClientOrderId"].startswith("scf_X_") and abs(ex.pos["TIAUSDT"] - 100.0) < 1e-9
            assert list(ex.algos.values())[-1]["algoStatus"] == "CANCELED" and ex.orders[pt["trade"]["tp_oid"]]["status"] == "CANCELED"
            ex.pos["TIAUSDT"] = 0.0
            # ---- 8) stop fires on the exchange -> tick cancels the take-profit and books the loss
            clock["t"] = datetime(2026, 10, 20, 9, 3, tzinfo=KST)
            ex.px["LINKUSDT"] = 10.0
            pk, why = add_proposal(live, st, "assistant", "LINK", 9.95, 9.5, 10.6, "t"); assert not why, why
            deliver(live, st, press(f"sf:b:{pk}"))
            tk = st["proposals"][pk]["trade"]
            ex.set_price("LINKUSDT", 9.95); follow_all(live, st)
            assert tk["status"] == "protected"
            ex.set_price("LINKUSDT", 9.45); follow_all(live, st)
            assert tk["status"] == "closed" and tk["exit_reason"] == "stop" and ex.orders[tk["tp_oid"]]["status"] == "CANCELED"
            assert tk["pnl_usdt"] < 0 and ex.pos["LINKUSDT"] == 0
            # ---- 8b) (1.3.1) LAB bug: 24h time-stop MARKET close, userTrades does not show the sell yet -> exit was booked
            #      at price 0 (-100%). Now: retry, then the bot's own close order (avgPrice), then 'closing' + income; never 0.
            g["EXIT_RETRY_WAIT"] = 0
            g["sym_filters"] = lambda cfg, sym: _flt(sym, 0.00001, 1.0) if sym in ("LABUSDT", "MANTAUSDT", "ZROUSDT") else _flt(sym)
            ex.px.update({"LABUSDT": 0.0465, "MANTAUSDT": 0.50, "ZROUSDT": 2.0})
            clock["t"] = datetime(2026, 10, 28, 16, 17, tzinfo=KST)
            plab, why = add_proposal(live, st, "assistant", "LAB", 0.0462, 0.0447, 0.04815, "t"); assert not why, why
            ex.income_fills = True; bal0 = ex.bal; deliver(live, st, press(f"sf:b:{plab}")); tl = st["proposals"][plab]["trade"]
            ex.set_price("LABUSDT", 0.0461); follow_all(live, st)
            assert tl["status"] == "protected"
            ex.trade_lag = 99
            clock["t"] += timedelta(hours=24, minutes=1); ex.px["LABUSDT"] = 0.04693; follow_all(live, st)
            assert tl["status"] == "closed" and tl["exit_reason"] == "timeout" and tl["exit_src"] == "order", tl
            assert abs(tl["exit_px"] - 0.04693) < 1e-12 and tl["sold_qty"] == tl["net_qty"] and tl["pnl_usdt"] > 0
            assert abs(tl["pnl_usdt"] - round(ex.bal - bal0, 4)) < 2e-4, (tl["pnl_usdt"], ex.bal - bal0)   # == exchange
            assert tg_sent_has(tg, "LAB 보유시간 초과 정리") and "-100" not in tg["sent"][-1]["text"]
            #      stop fires, fills invisible, no own close order -> 'closing' (no P&L, no 0) -> after EXIT_BOOK_TRIES: income
            pmt, why = add_proposal(live, st, "assistant", "MANTA", 0.50, 0.47, 0.56, "t"); assert not why, why
            ex.trade_lag = 0
            bal0 = ex.bal; deliver(live, st, press(f"sf:b:{pmt}")); tm_ = st["proposals"][pmt]["trade"]
            ex.set_price("MANTAUSDT", 0.499); follow_all(live, st); assert tm_["status"] == "protected"
            n_msg = len(tg["sent"])
            ex.trade_lag = 999; ex.set_price("MANTAUSDT", 0.468); follow_all(live, st)
            assert tm_["status"] == "closing" and tm_.get("exit_px") is None and tm_.get("pnl_usdt") is None, tm_
            assert tg_sent_has(tg, "체결 기록이 아직 안 보여요") and tm_["closing_why"] == "stop"
            assert budget(live, st)["open_n"] >= 1                                # still counted against the caps
            journal_rows(st)                                                        # journal ok while closing
            for _ in range(EXIT_BOOK_TRIES - 1):
                clock["t"] += timedelta(minutes=1); follow_all(live, st)
            assert tm_["status"] == "closed" and tm_["exit_reason"] == "stop" and tm_["exit_src"] == "income", tm_
            assert tm_["exit_px"] and abs(tm_["exit_px"] - 0.468) < 1e-9 and tm_["pnl_usdt"] < 0
            assert abs(tm_["pnl_usdt"] - round(ex.bal - bal0, 4)) < 2e-4, (tm_["pnl_usdt"], ex.bal - bal0)
            #      lag of 2 calls only -> the immediate retries find the real fills
            pz, why = add_proposal(live, st, "assistant", "ZRO", 2.0, 1.9, 2.2, "t"); assert not why, why
            ex.trade_lag = 0; bal0 = ex.bal; deliver(live, st, press(f"sf:b:{pz}")); tz = st["proposals"][pz]["trade"]
            ex.set_price("ZROUSDT", 1.99); follow_all(live, st); assert tz["status"] == "protected"
            ex.trade_lag = 2
            clock["t"] += timedelta(hours=24, minutes=2); ex.px["ZROUSDT"] = 2.05; follow_all(live, st)
            assert tz["status"] == "closed" and tz["exit_src"] == "fills" and abs(tz["exit_px"] - 2.05) < 1e-12
            assert abs(tz["pnl_usdt"] - round(ex.bal - bal0, 4)) < 2e-4
            ex.trade_lag = 0
            # ---- 8c) repair-journal: rows already broken by the old code (exit 0, -100%) -> preview, then --apply with backup
            good_lab = {k: tl[k] for k in ("pnl_usdt", "exit_px", "fees_usdt", "funding_usdt")}
            good_zro = tz["pnl_usdt"]
            for tb_ in (tl, tz):
                tb_.update(exit_px=0.0, sold_qty=0.0, proceeds=0.0, exit_fee=0.0, pnl_usdt=-round(tb_["notional"] + tb_["entry_fee"], 4),
                           pnl_pct=-100.06, exit_src="fills")
            for t_ in ex.trades:
                if t_["symbol"] == "LABUSDT":
                    t_["_lag"] = 10 ** 6                    # LAB: userTrades still empty -> repaired from the income records
            ex.order_get_fail = True
            save_json(state_path(live), st); write_journal(live, st)
            j0 = open(journal_path(live), encoding="utf-8-sig").read()
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                cmd_repair_journal(live, [])
            out = buf.getvalue()
            assert "LAB" in out and "ZRO" in out and "미리보기" in out and "income 기록" in out and "체결 내역" in out, out
            assert "MANTA" not in out and "ARB" not in out
            assert open(journal_path(live), encoding="utf-8-sig").read() == j0 and not os.path.exists(os.path.join(tmp, "backups"))
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                cmd_repair_journal(live, ["--apply"])
            out = buf.getvalue(); assert "적용: 2건" in out, out
            bk = os.listdir(os.path.join(tmp, "backups")); assert len(bk) == 1 and bk[0].startswith("repair-")
            assert sorted(os.listdir(os.path.join(tmp, "backups", bk[0]))) == sorted(["journal.csv", "state.json"])
            assert open(os.path.join(tmp, "backups", bk[0], "journal.csv"), encoding="utf-8-sig").read() == j0
            st2 = load_state(live); l2 = st2["proposals"][plab]["trade"]; z2 = st2["proposals"][pz]["trade"]
            assert l2["status"] == "closed" and l2["exit_src"] == "income" and abs(l2["pnl_usdt"] - good_lab["pnl_usdt"]) < 2e-4, (l2, good_lab)
            assert abs(l2["exit_px"] - 0.04693) < 1e-9 and l2["exit_reason"] == "timeout" and "repair-journal" in l2["notes"][-1]
            assert abs(z2["pnl_usdt"] - good_zro) < 1e-9 and z2["exit_px"] == 2.05
            jr = {r["coin"]: r for r in csv.DictReader(io.StringIO(open(journal_path(live), encoding="utf-8-sig").read()))}
            assert float(jr["LAB"]["exit_px"]) > 0 and float(jr["LAB"]["pnl_usdt"]) > 0
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                cmd_repair_journal(live, [])
            assert "고칠 거래가 없어요" in buf.getvalue()
            st["proposals"][plab]["trade"] = l2; st["proposals"][pz]["trade"] = z2
            for t_ in ex.trades:
                t_["_lag"] = 0
            ex.order_get_fail = False; ex.income_fills = False
            g["sym_filters"] = lambda cfg, sym: _flt(sym)
            assert not trade_broken(l2) and trade_broken(dict(l2, exit_px=0)) and trade_broken(dict(l2, status="closing"))
            # ---- 9) late approval guard (AERO): price already within 1.5% of the stop -> refused, no order
            pae, _ = add_proposal(live, st, "assistant", "AERO", 0.400, 0.385, 0.42, "t")
            ex.px["AEROUSDT"] = 0.388
            n_orders = len(ex.orders)
            deliver(live, st, press(f"sf:b:{pae}"))
            assert st["proposals"][pae]["decision"] is None and len(ex.orders) == n_orders and "너무 가까워요" in tg["answers"][-1]
            ex.px["AEROUSDT"] = 0.384
            deliver(live, st, press(f"sf:b:{pae}"))
            assert st["proposals"][pae]["decision"] is None and "손절가" in tg["answers"][-1]
            # ---- 9b) wait_for_entry (1.1): approval when price is already ABOVE the take-profit -> resting post-only
            #      limit at the entry (no skip) -> price comes back -> fill -> stop(algo) + TP(reduceOnly); 24h clock from FILL
            clock["t"] = datetime(2026, 10, 20, 9, 5, tzinfo=KST)
            ex.px["SEIUSDT"] = 10.0
            pse, why = add_proposal(live, st, "assistant", "SEI", 9.8, 9.3, 10.6, "t"); assert not why, why
            ex.px["SEIUSDT"] = 10.8                                              # pumped past TP before the operator pressed
            assert stale_refusal(dict(live, wait_for_entry=False), st["proposals"][pse], 10.8).startswith("현재가 10.8 가 이미 익절가")
            n_orders = len(ex.orders); b0 = budget(live, st)
            deliver(live, st, press(f"sf:b:{pse}"))
            ps_ = st["proposals"][pse]; tw9 = ps_["trade"]; buy = posts()[-1]
            assert len(ex.orders) == n_orders + 1 and buy["type"] == "LIMIT" and buy["side"] == "BUY" and buy["timeInForce"] == "GTX"
            assert buy["price"] == "9.8000" and "reduceOnly" not in buy and tw9["entry_how"] == "maker"
            assert ps_["decision"] == "buy" and tw9["status"] == "buy_open" and tw9["wait_reason"] == "above_tp" and tw9["wait_status"] == "waiting"
            assert tw9["approval_px"] == 10.8
            assert "[단타봇F] SEI: 진입가 9.8 지정가 대기 (현재가 10.8, ~10/20 21:00 KST까지 미체결 시 취소)" in tg["sent"][-1]["text"], tg["sent"][-1]["text"]
            b1 = budget(live, st)
            assert b1["open_n"] == b0["open_n"] + 1 and abs(b1["open_usdt"] - b0["open_usdt"] - 20.0) < 1e-9   # resting entry counts toward caps
            assert cap_refusal(dict(live, max_open_trades=b1["open_n"]), st, 20) and cap_refusal(dict(live, total_cap_usdt=b1["open_usdt"] + 10), st, 20)
            # (1.6) order-time wallet guard: new x 1.01 > available -> refuse (logged); balance error -> refuse; dry run -> no check
            assert balance_refusal(live, st, 20, avail_fn=lambda c: 20.3) is None
            why16 = balance_refusal(live, st, 20, avail_fn=lambda c: 20.1)
            assert why16 and "보유금 초과" in why16 and "$20.20" in why16 and f"{b1['open_n']}건" in why16
            def _boom(c): raise HttpError(503, "down")
            assert "잔고 조회 실패" in balance_refusal(live, st, 20, avail_fn=_boom)
            assert balance_refusal(dict(live, dry_run=True), st, 20, avail_fn=_boom) is None
            assert balance_refusal(live, st, 20) is None                                      # fake exchange wallet is big enough
            bi = balance_info(live, st)
            assert bi["ok"] and bi["scalp_open_usdt"] == b1["open_usdt"] and abs(bi["usable"] - (bi["available_balance"] + b1["open_usdt"])) < 0.011
            clock["t"] += timedelta(hours=1); ex.set_price("SEIUSDT", 10.4); follow_all(live, st)
            assert tw9["status"] == "buy_open" and tw9["wait_status"] == "waiting"            # still above entry: keep waiting
            clock["t"] += timedelta(hours=2); ex.set_price("SEIUSDT", 9.79)                   # came back to the entry
            follow_all(live, st)
            al9 = list(ex.algos.values())[-1]; tp9 = posts()[-1]
            assert tw9["status"] == "protected" and tw9["wait_status"] == "waited_fill" and tw9["filled_ms"] == now_ms()
            assert al9["type"] == "STOP_MARKET" and al9["triggerPrice"] == "9.3000" and al9["reduceOnly"] == "true" and float(al9["quantity"]) == tw9["filled_qty"]
            assert tp9["type"] == "LIMIT" and tp9["side"] == "SELL" and tp9["reduceOnly"] == "true" and tp9["price"] == "10.6000"
            assert tg_sent_has(tg, "SEI 롱 체결")
            clock["t"] += timedelta(hours=23); follow_all(live, st)                           # 26h after approval, 23h after fill
            assert tw9["status"] == "protected"
            clock["t"] += timedelta(hours=1, minutes=1); follow_all(live, st)
            assert tw9["status"] == "closed" and tw9["exit_reason"] == "timeout" and ex.pos["SEIUSDT"] == 0
            # ---- 9c) waited entry never comes back -> cancelled at valid_until (existing expiry), wait_status=expired, notified
            clock["t"] = datetime(2026, 10, 21, 9, 4, tzinfo=KST)
            ex.px["APTUSDT"] = 10.0
            pap, why = add_proposal(live, st, "assistant", "APT", 9.8, 9.3, 10.6, "t"); assert not why, why
            ex.px["APTUSDT"] = 11.0
            deliver(live, st, press(f"sf:b:{pap}"))
            ta = st["proposals"][pap]["trade"]
            assert ta["status"] == "buy_open" and ta["wait_status"] == "waiting" and "~10/21 21:00 KST까지" in tg["sent"][-1]["text"]
            clock["t"] = datetime(2026, 10, 21, 20, 59, tzinfo=KST); follow_all(live, st)
            assert ta["status"] == "buy_open"
            clock["t"] = datetime(2026, 10, 21, 21, 0, 30, tzinfo=KST); follow_all(live, st)
            dels = [c for c in ex.calls if c[0] == "DELETE" and c[1] == "/fapi/v1/order"]
            assert int(dels[-1][2]["orderId"]) == ta["buy_order_id"] and ex.orders[ta["buy_order_id"]]["status"] == "CANCELED"
            assert ta["status"] == "cancelled" and ta["exit_reason"] == "unfilled" and ta["wait_status"] == "expired"
            assert "APT: 대기하던 진입가 9.8 지정가가" in tg["sent"][-1]["text"] and budget(live, st)["open_n"] == b0["open_n"]
            # ---- 9d) price at/below the stop -> still refused (no order); between stop and entry -> unchanged
            clock["t"] = datetime(2026, 10, 22, 9, 4, tzinfo=KST)
            ex.px["DOTUSDT"] = 10.0
            pdt, _ = add_proposal(live, st, "assistant", "DOT", 9.8, 9.3, 10.6, "t")
            ex.px["DOTUSDT"] = 9.3; n_orders = len(ex.orders)
            deliver(live, st, press(f"sf:b:{pdt}"))
            assert st["proposals"][pdt]["decision"] is None and len(ex.orders) == n_orders and "손절가 9.3 이하" in tg["answers"][-1]
            assert stale_check(live, st["proposals"][pdt], 9.4)[0] and "너무 가까워요" in stale_check(live, st["proposals"][pdt], 9.4)[0]
            assert stale_check(live, st["proposals"][pdt], 9.6) == (None, None)                 # between stop and entry: as before
            # near the stop but still ABOVE the entry (tight-stop proposal) -> waits instead of the old skip
            ex.px["ATOMUSDT"] = 10.0
            pat, why = add_proposal(live, st, "assistant", "ATOM", 9.95, 9.85, 10.3, "t"); assert not why, why
            ex.px["ATOMUSDT"] = 9.98
            deliver(live, st, press(f"sf:b:{pat}"))
            tt = st["proposals"][pat]["trade"]
            assert tt["status"] == "buy_open" and tt["wait_reason"] == "near_stop" and posts()[-1]["timeInForce"] == "GTX"
            assert "너무 가까워요" in stale_refusal(dict(live, wait_for_entry=False), st["proposals"][pat], 9.98)
            ex.orders[tt["buy_order_id"]]["status"] = "CANCELED"; follow_all(live, st)           # clean up (cancelled in app)
            assert tt["status"] == "cancelled" and tt["wait_status"] == "expired"
            # ---- 9e) wait_for_entry=false -> old behaviour (skip above TP)
            ex.px["FILUSDT"] = 10.0
            pfl, _ = add_proposal(live, st, "assistant", "FIL", 9.8, 9.3, 10.6, "t")
            ex.px["FILUSDT"] = 10.7; n_orders = len(ex.orders)
            deliver(dict(live, wait_for_entry=False), st, press(f"sf:b:{pfl}"))
            assert st["proposals"][pfl]["decision"] is None and len(ex.orders) == n_orders and "이미 익절가 10.6 이상" in tg["answers"][-1]
            # ---- 9f) dry-run: waited entry fills in the 5m-candle simulation -> waited_fill
            dryw = dict(base, dry_run=True)
            stw = load_state(dryw); stw["excl"] = st["excl"]
            ex.px["GRTUSDT"] = 10.0
            pg, _ = add_proposal(dryw, stw, "assistant", "GRT", 9.8, 9.3, 10.6, "t")
            ex.px["GRTUSDT"] = 10.9
            deliver(dryw, stw, press(f"sf:b:{pg}"))
            tg_ = stw["proposals"][pg]["trade"]; st0 = tg_["placed_ms"]
            assert tg_["wait_status"] == "waiting" and "지정가 대기" in tg["sent"][-1]["text"]
            def kk(i, o, h, l, c):
                t0 = st0 - st0 % 300_000 + i * 300_000
                return (t0, o, h, l, c, 1.0, t0 + 299_999)
            ser = [kk(0, 10.9, 11, 10.7, 10.8), kk(1, 9.9, 9.95, 9.75, 9.9)]
            g["klines"] = lambda cfg, sym, iv, limit=120, start=None: [k for k in ser if k[0] >= (start or 0)]
            clock["t"] += timedelta(minutes=12); follow_all(dryw, stw)
            assert tg_["status"] == "protected" and tg_["wait_status"] == "waited_fill" and tg_["filled_ms"] == ser[1][0], (tg_, ser, now_ms())
            g["klines"] = lambda cfg, sym, iv, limit=120, start=None: []
            # ---- 9g) 1.1.1 LIGHT case: exchange STOP_MARKET fired, but the algo query still says NEW / actualOrderId ""
            #      (status lag) while the position is already flat -> must be booked as STOP (not "봇 밖에서 정리"),
            #      the leftover reduceOnly TP cancelled, no scf_ order of this trade left open
            def open_scf(pid):
                lo = [o for o in ex.orders.values() if o["status"] in ("NEW", "PARTIALLY_FILLED") and pid in str(o.get("clientOrderId", ""))]
                la = [a for a in ex.algos.values() if a["algoStatus"] == "NEW" and pid in str(a.get("clientAlgoId", ""))]
                return lo + la
            def light_like(coin):
                ex.px[coin + "USDT"] = 0.28
                pid, why = add_proposal(live, st, "assistant", coin, 0.2785, 0.2670, 0.2935, "t"); assert not why, why
                deliver(live, st, press(f"sf:b:{pid}"))
                ex.set_price(coin + "USDT", 0.2785); follow_all(live, st)
                tt_ = st["proposals"][pid]["trade"]; assert tt_["status"] == "protected", tt_
                return pid, tt_
            clock["t"] = datetime(2026, 10, 23, 9, 4, tzinfo=KST)
            pli, tli = light_like("LIGHT")
            ex.set_price("LIGHTUSDT", 0.2666)                                  # stop triggers on the exchange, market sell fills
            ali = ex.algos[tli["sl"]["id"]]; assert ali["algoStatus"] == "FINISHED" and ex.pos["LIGHTUSDT"] == 0
            ali.update(algoStatus="NEW", actualOrderId="")                     # ...but the algo query lags behind
            assert ex.orders[tli["tp_oid"]]["status"] == "NEW"                 # fake keeps the reduceOnly TP open (worst case)
            n_msg = len(tg["sent"]); follow_all(live, st)
            assert tli["status"] == "closed" and tli["exit_reason"] == "stop", (tli["exit_reason"], tli["notes"])
            assert "LIGHT 손절" in tg["sent"][-1]["text"] and "봇 밖에서" not in tg["sent"][-1]["text"]
            assert ex.orders[tli["tp_oid"]]["status"] == "CANCELED" and not open_scf(pli)
            assert tli["pnl_usdt"] < 0 and abs(tli["exit_px"] - 0.2666) < 1e-9
            # 9h) algo says EXPIRED (not TRIGGERED/FINISHED) but carries actualOrderId -> stop by order-id match
            pzr, tzr = light_like("ZRO")
            ex.set_price("ZROUSDT", 0.2660); ex.algos[tzr["sl"]["id"]]["algoStatus"] = "EXPIRED"
            follow_all(live, st)
            assert tzr["exit_reason"] == "stop" and not open_scf(pzr)
            # 9i) user-trade list lags (no SELL fill visible yet) -> wait, no message; next tick -> stop
            pen, ten = light_like("ENA")
            ex.set_price("ENAUSDT", 0.2665); ex.algos[ten["sl"]["id"]].update(algoStatus="NEW", actualOrderId="")
            hidden = [x for x in ex.trades if x["symbol"] == "ENAUSDT" and x["side"] == "SELL"]
            ex.trades = [x for x in ex.trades if x not in hidden]
            n_msg = len(tg["sent"]); follow_all(live, st)
            assert ten["status"] == "protected" and len(tg["sent"]) == n_msg
            ex.trades += hidden; clock["t"] += timedelta(minutes=1); follow_all(live, st)
            assert ten["exit_reason"] == "stop" and not open_scf(pen)
            # 9j) algo TRIGGERED, its market order not filled yet (position still open) -> wait, then book the real fill
            pkk, tkk = light_like("KAITO")
            mo = ex._new(symbol="KAITOUSDT", side="SELL", type="MARKET", origQty=str(tkk["filled_qty"]), clientOrderId="autoclose_x", reduceOnly="true")
            ex.algos[tkk["sl"]["id"]].update(algoStatus="TRIGGERED", actualOrderId=str(mo["orderId"]))
            follow_all(live, st)
            assert tkk["status"] == "protected" and ex.orders[tkk["tp_oid"]]["status"] == "CANCELED"
            ex.px["KAITOUSDT"] = 0.2664; ex._fill(mo, tkk["filled_qty"], 0.2664, False); follow_all(live, st)
            assert tkk["exit_reason"] == "stop" and abs(tkk["exit_px"] - 0.2664) < 1e-9 and ex.pos["KAITOUSDT"] == 0
            # 9k) reclassify: a trade already booked as closed_outside by v1.1 -> relabelled stop, leftover TP cancelled
            tli["exit_reason"] = "closed_outside"
            ghost = ex._new(symbol="LIGHTUSDT", side="SELL", type="LIMIT", price="0.2935", origQty="71.8",
                            clientOrderId=f"scf_T_{pli}_9", timeInForce="GTX", reduceOnly="true")
            save_json(state_path(live), st)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                cmd_reclassify(live, ["LIGHT"])
            st_disk = load_state(live)
            assert st_disk["proposals"][pli]["trade"]["exit_reason"] == "stop" and "closed_outside → stop" in buf.getvalue(), buf.getvalue()
            assert ex.orders[ghost["orderId"]]["status"] == "CANCELED" and "남은 주문 취소 1건" in buf.getvalue()
            jr = [r for r in csv.DictReader(open(journal_path(live), encoding="utf-8-sig")) if r["pid"] == pli][0]
            assert jr["exit_reason"] == "stop"
            st = st_disk; pa = st["proposals"][pa["pid"]]
            clock["t"] = datetime(2026, 10, 24, 9, 4, tzinfo=KST)              # fresh day budget for the next tests
            # ---- 10) mode guard: leverage read-back mismatch / hedge mode / someone else's position -> no order
            ex.px["OPUSDT"] = 2.0
            pop, _ = add_proposal(live, st, "assistant", "OP", 1.99, 1.9, 2.2, "t")
            ex.lev_override["OPUSDT"] = 3; n_orders = len(ex.orders)
            deliver(live, st, press(f"sf:b:{pop}"))
            assert st["proposals"][pop]["trade"]["status"] == "error" and len(ex.orders) == n_orders and "레버리지" in tg["sent"][-1]["text"]
            ex.lev_override.clear(); ex.dual = True
            pop2, _ = add_proposal(live, st, "assistant", "OP", 1.99, 1.9, 2.2, "t")
            deliver(live, st, press(f"sf:b:{pop2}"))
            assert st["proposals"][pop2]["trade"]["status"] == "error" and len(ex.orders) == n_orders
            ex.dual = False; ex.pos["OPUSDT"] = 5.0
            pop3, _ = add_proposal(live, st, "assistant", "OP", 1.99, 1.9, 2.2, "t")
            deliver(live, st, press(f"sf:b:{pop3}"))
            assert st["proposals"][pop3]["trade"]["status"] == "error" and len(ex.orders) == n_orders and "이미 선물 포지션" in tg["sent"][-1]["text"]
            ex.pos["OPUSDT"] = 0.0
            # ---- 11) caps: per-day, total, max open (dry)
            clock["t"] = datetime(2026, 10, 21, 9, 3, tzinfo=KST)
            st2 = load_state(dict(base, dry_run=True)); st2["excl"] = st["excl"]
            dry = dict(base, dry_run=True, daily_budget_usdt=40.0, total_cap_usdt=60.0)
            pids = []
            for c in ("ARB", "OP", "LINK"):
                ex.px[c + "USDT"] = 10.0
                pid, why = add_proposal(dry, st2, "assistant", c, 9.8, 9.3, 10.6, "t"); assert not why, why; pids.append(pid)
            deliver(dry, st2, press(f"sf:b:{pids[0]}"), press(f"sf:b:{pids[1]}"), press(f"sf:b:{pids[2]}"))
            assert [st2["proposals"][p]["decision"] for p in pids] == ["buy", "buy", None] and "오늘 한도" in tg["answers"][-1]
            assert budget(dry, st2)["day_used"] == 40.0
            assert cap_refusal(dict(dry, daily_budget_usdt=999, total_cap_usdt=50), st2, 20)
            assert cap_refusal(dict(dry, daily_budget_usdt=999, max_open_trades=2), st2, 20)
            # ---- 12) dry-run simulation with futures fees + funding estimate; hypothetical results
            start = st2["proposals"][pids[0]]["trade"]["placed_ms"]
            def k5(i, o, h, l, c):
                t0 = start - start % 300_000 + i * 300_000
                return (t0, o, h, l, c, 1.0, t0 + 299_999)
            series = [k5(0, 10, 10, 9.9, 9.95), k5(1, 9.95, 9.96, 9.79, 9.85), k5(2, 9.85, 10.7, 9.8, 10.6)]
            g["klines"] = lambda cfg, sym, iv, limit=120, start=None: [k for k in series if k[0] >= (start or 0)]
            clock["t"] += timedelta(minutes=30)
            deliver(dry, st2, press(f"sf:p:{pids[2]}"))
            n_orders = len(ex.orders)
            follow_all(dry, st2)
            t0 = st2["proposals"][pids[0]]["trade"]
            pp = pct(10.6, 9.8) - 0.04
            assert t0["status"] == "closed" and t0["exit_reason"] == "tp" and abs(t0["pnl_pct"] - (pp - 0.01)) < 0.011
            assert abs(fee_pct(dry, "tp") - 0.04) < 1e-12 and abs(fee_pct(dry, "stop") - 0.07) < 1e-12 and t0["funding_usdt"] == -0.002
            h2 = st2["proposals"][pids[2]]["hypo"]
            assert st2["proposals"][pids[2]]["decision"] == "pass" and h2["result"] == "tp" and len(ex.orders) == n_orders
            # ---- 13) kill switch: cancels unfilled scf_ entries, keeps stop + TP, refuses buttons; other bots' orders untouched
            c4o = ex._new(symbol="BTCUSDT", side="BUY", type="LIMIT", price="50000", origQty="0.001", clientOrderId="c4_B_BTC_1")
            clock["t"] = datetime(2026, 10, 22, 9, 2, tzinfo=KST)
            st3 = load_state(live); st3["excl"] = st["excl"]
            ex.px.update({"ARBUSDT": 1.0, "OPUSDT": 2.0})
            pa3, _ = add_proposal(live, st3, "assistant", "ARB", 0.95, 0.9, 1.05, "")
            pb3, _ = add_proposal(live, st3, "assistant", "OP", 1.99, 1.9, 2.2, "")
            ex.px["OPUSDT"] = 1.985
            deliver(live, st3, press(f"sf:b:{pa3}"), press(f"sf:b:{pb3}"))       # ARB rests; OP limit crosses -> GTX rejected -> GTC fill
            tb = st3["proposals"][pb3]["trade"]
            assert tb["entry_how"] == "gtc" and tb["status"] == "protected" and tb["entry_maker"] is False
            msg = {"update_id": 1, "message": {"chat": {"id": int(CHAT)}, "text": "/sfstop"}}
            deliver(live, st3, msg)
            assert kill_switch_on(live) and st3["proposals"][pa3]["trade"]["status"] == "cancelled"
            assert tb["status"] == "protected" and ex.algos[tb["sl"]["id"]]["algoStatus"] == "NEW" and ex.orders[tb["tp_oid"]]["status"] == "NEW"
            assert ex.orders[c4o["orderId"]]["status"] == "NEW"
            ours = {o["orderId"] for o in ex.orders.values() if str(o.get("clientOrderId", "")).startswith("scf_")}
            assert all(int(c[2]["orderId"]) in ours for c in ex.calls if c[0] == "DELETE" and c[1] == "/fapi/v1/order")
            pc3, _ = add_proposal(live, st3, "assistant", "LINK", 9.8, 9.3, 10.6, "")
            deliver(live, st3, press(f"sf:b:{pc3}"))
            assert st3["proposals"][pc3]["decision"] is None and "킬 스위치" in tg["answers"][-1]
            deliver(live, st3, {"update_id": 2, "message": {"chat": {"id": 999}, "text": "/sfresume"}})
            assert kill_switch_on(live)
            deliver(live, st3, {"update_id": 3, "message": {"chat": {"id": int(CHAT)}, "text": "/sfresume"}})
            assert not kill_switch_on(live)
            # closed in the app -> bot notices, cancels its orders, books it
            place_market(live, _flt("OPUSDT"), "SELL", ex.pos["OPUSDT"], "manual_1")
            follow_all(live, st3)
            assert tb["status"] == "closed" and tb["exit_reason"] == "closed_outside" and ex.algos[tb["sl"]["id"]]["algoStatus"] == "CANCELED"
            # price already under the stop at fill -> immediate reduceOnly market close
            ex.px["INJUSDT"] = 20.0
            pd3, _ = add_proposal(live, st3, "assistant", "INJ", 19.9, 19.0, 21.5, "")
            deliver(live, st3, press(f"sf:b:{pd3}"))
            ex.set_price("INJUSDT", 18.5); follow_all(live, st3)
            assert st3["proposals"][pd3]["trade"]["exit_reason"] == "stop_now" and ex.pos["INJUSDT"] == 0
            # stop could not be placed (endpoint down) -> unprotected, retried next tick, warned only once
            ex.px["WLDUSDT"] = 1.0
            pw, _ = add_proposal(live, st3, "assistant", "WLD", 0.99, 0.95, 1.05, "")
            ex.algo_404 = True
            deliver(live, st3, press(f"sf:b:{pw}"))
            tw = st3["proposals"][pw]["trade"]
            ex.set_price("WLDUSDT", 0.99); follow_all(live, st3)
            assert tw["status"] == "unprotected" and tw.get("tp_oid") and not tw.get("sl")
            n_msg = len(tg["sent"]); follow_all(live, st3); assert len(tg["sent"]) == n_msg      # no spam
            ex.algo_404 = False; follow_all(live, st3)
            assert tw["status"] == "protected" and tw["sl"]["kind"] == "algo"
            # ---- 14) screener on futures symbols: excluded coins never proposed; futures "Meme" tag excluded
            def mk(sym, surge):
                h1 = []
                for i in range(121):
                    px = 1.0 + i * 0.002 + 0.03 * math.sin(i * 0.9) + (0.15 if i >= 112 else 0) - (0.012 * (i - 116) if i >= 117 else 0)
                    v = 1000.0 * (6 if (surge and i >= 116) else 1)
                    h1.append((i * HOUR_MS, px, px * 1.02, px * 0.98, px, v, i * HOUR_MS + HOUR_MS - 1))
                return h1
            syms = ("BTCUSDT", "PEPEUSDT", "AAPLBUSDT", "OPUSDT", "AVAUSDT", "WLDUSDT", "MOGXUSDT")
            g["tickers24"] = lambda cfg: [{"symbol": s, "quoteVolume": "9e7", "priceChangePercent": "20", "highPrice": "1.45"} for s in syms]
            g["fut_symbols"] = lambda cfg: {s: {"symbol": s, "baseAsset": s[:-4], "quoteAsset": "USDT", "status": "TRADING",
                                                "contractType": "PERPETUAL", "underlyingSubType": ["Meme"] if s == "MOGXUSDT" else ["Layer-1"],
                                                "filters": [{"filterType": "PRICE_FILTER", "tickSize": "0.0001"}]} for s in syms}
            g["klines"] = lambda cfg, sym, iv, limit=120, start=None: mk(sym, sym != "OPUSDT")
            g["now_kst"] = lambda: datetime.fromtimestamp(200 * HOUR_MS / 1000, KST)
            ex.px.update({s: 1.37 for s in syms})
            sc = dict(base, dry_run=True)
            st4 = load_state(sc); st4["excl"] = dict(st["excl"], t=10 ** 15)
            cands, stats = screen(sc, st4)
            assert [c["coin"] for c in cands] == ["WLD"], (cands, stats)
            assert {"BTC", "PEPE", "AAPLB", "AVA", "MOGX"} <= set(stats["excluded"]) and stats["rejected"].get("OP", "").startswith("거래량")
            c = cands[0]; assert c["stop"] < c["entry"] < c["price"] < c["tp"] and (c["entry"] - c["stop"]) / c["entry"] <= 0.08 + 1e-9
            # ---- 15) journal: every proposal, futures columns (fees, funding); secrets never printed
            g["now_kst"] = lambda: clock["t"]
            write_journal(live, st); rows = list(csv.DictReader(open(journal_path(live), encoding="utf-8-sig")))
            assert {r["decision"] for r in rows} >= {"buy", "refused", "expired"} and len(rows) == len(st["order"])
            ra = [r for r in rows if r["pid"] == pa["pid"]][0]
            assert float(ra["funding_usdt"]) == -0.003 and float(ra["fees_usdt"]) > 0 and ra["leverage"] == "1" and ra["side"] == "LONG"
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                print(status_text(live, st)); cmd_status(live)
            out = buf.getvalue() + json.dumps(tg["sent"], ensure_ascii=False) + open(journal_path(live), encoding="utf-8-sig").read()
            for secret in ("K" * 20, "S" * 20, SECRET[:20], "BBB_scalpf_token"):
                assert secret not in out
            assert "[assistant]" in out and "누적 펀딩" in out
            # ---- 17) (1.2) four runs a day (03/09/16/21 KST) + 03:00 auto orders
            g["SLOTS"] = (9, 21)
            cfg5 = validate_cfg(dict(base, dry_run=False, run_hours=DEFAULT_CFG["run_hours"], auto_hours=DEFAULT_CFG["auto_hours"]))
            assert SLOTS == (3, 9, 16, 21) and cfg5["auto_enabled"] is True and cfg5["auto_max_per_run"] == 2
            for bad in ({"run_hours": [3, 4, 16]}, {"run_hours": [25]}, {"run_hours": []}, {"run_hours": "3,9"},
                        {"auto_hours": [5]}, {"auto_max_per_run": -1}, {"auto_enabled": "yes"}):
                try:
                    validate_cfg(dict(dict(base, run_hours=[3, 9, 16, 21], auto_hours=[3]), **bad)); raise AssertionError(f"accepted {bad}")
                except SystemExit:
                    pass
            validate_cfg(dict(cfg5))
            K = lambda *a: int(datetime(*a, tzinfo=KST).timestamp() * 1000)
            # expiry hour computation: an order made in a run expires at the NEXT run in run_hours
            for made, until in (((2026, 10, 25, 3, 2), (2026, 10, 25, 9, 0)), ((2026, 10, 25, 2, 40), (2026, 10, 25, 9, 0)),
                                ((2026, 10, 25, 9, 5), (2026, 10, 25, 16, 0)), ((2026, 10, 25, 16, 1), (2026, 10, 25, 21, 0)),
                                ((2026, 10, 25, 21, 3), (2026, 10, 26, 3, 0)), ((2026, 10, 25, 21, 55), (2026, 10, 26, 3, 0)),
                                ((2026, 10, 25, 12, 0), (2026, 10, 25, 16, 0)), ((2026, 10, 31, 23, 30), (2026, 11, 1, 3, 0))):
                assert validity_end(K(*made)) == K(*until), (made, kst_str(validity_end(K(*made))))
            assert slot_of(K(2026, 10, 25, 16, 45)) == K(2026, 10, 25, 16, 0) and slot_of(K(2026, 10, 25, 5, 0)) is None
            st5 = load_state(cfg5); st5["excl"] = st["excl"]
            for c in ("STX", "RUNE", "SUI", "TAO", "JUP", "PYTH", "ORCA", "ZK", "HBAR", "ALGO", "ICP"):
                ex.px[c + "USDT"] = 10.0
            def autop(coin, entry=9.8, stop=9.3, tp=10.6, auto=True, hours=8):
                T5 = now_ms() / 1000
                d = {"v": 1, "type": "proposal", "id": f"a-{coin}-{int(T5)}", "iat": T5 - 30, "exp": T5 + hours * 3600,
                     "coin": coin, "entry": entry, "stop": stop, "tp": tp, "reason": "auto test"}
                if auto:
                    d["auto"] = True
                return d
            def by_coin(stx, coin):
                return [p for p in stx["proposals"].values() if p["coin"] == coin][-1]
            # tampering: "auto" added after signing -> signature mismatch, ignored
            clock["t"] = datetime(2026, 10, 25, 3, 2, tzinfo=KST)
            raw = json.loads(env(autop("STX", auto=False))); pl_ = json.loads(raw["p"]); pl_["auto"] = True; raw["p"] = json.dumps(pl_)
            assert verify_envelope(cfg5, st5, json.dumps(raw))[1] == "서명 불일치"
            # 03:02: auto ON -> 1) price near the stop (late-approval guard) skipped, 2) price above TP -> resting post-only
            #        limit (wait_for_entry), 3) normal -> ordered, 4) per-run cap (2) -> skipped; no buttons on any of them
            n_orders = len(ex.orders); n_sent = len(tg["sent"])
            ex.px["STXUSDT"] = 9.4
            feed[:] = [("a1", env(autop("STX", entry=9.5, stop=9.3, tp=10.0)))]; poll_feed(cfg5, st5)
            ps1 = by_coin(st5, "STX")
            assert ps1["decision"] == "skipped" and ps1["auto"] == "skipped" and "너무 가까워요" in ps1["refusal"] and len(ex.orders) == n_orders
            assert "🤖 자동주문 건너뜀" in tg["sent"][-1]["text"] and st5["feed_log"][-1]["auto"] == "skipped"
            ex.px["RUNEUSDT"] = 10.0
            feed[:] = [("a2", env(autop("RUNE")))]
            calls_ = []                                                             # proposal sees 10.0, the auto order sees 10.7
            g["price"] = lambda cfg, sym: (calls_.append(sym) or (10.0 if len(calls_) == 1 else 10.7)) if sym == "RUNEUSDT" else ex.px[sym]
            poll_feed(cfg5, st5); g["price"] = lambda cfg, sym: ex.px[sym]
            ps2 = by_coin(st5, "RUNE"); t2 = ps2["trade"]; buy = posts()[-1]
            assert ps2["decision"] == "buy" and ps2["auto"] == "auto" and t2["auto"] is True and t2["status"] == "buy_open"
            assert t2["wait_reason"] == "above_tp" and t2["wait_status"] == "waiting" and t2["approval_px"] == 10.7
            assert buy["timeInForce"] == "GTX" and buy["price"] == "9.8000" and buy["newClientOrderId"].startswith("scf_B_")
            assert float(buy["quantity"]) * 9.8 <= 20.0 and ex.mt["RUNEUSDT"] == "ISOLATED" and ex.lev["RUNEUSDT"] == 1
            assert ps2["valid_ms"] == K(2026, 10, 25, 9, 0) and "🤖 자동주문 (10/25 03:00 회차" in tg["sent"][-1]["text"]
            assert "~10/25 09:00 KST까지" in tg["sent"][-1]["text"]
            feed[:] = [("a3", env(autop("SUI"))), ("a4", env(autop("TAO")))]; poll_feed(cfg5, st5)
            ps3, ps4 = by_coin(st5, "SUI"), by_coin(st5, "TAO")
            assert ps3["auto"] == "auto" and ps3["trade"]["status"] == "buy_open" and ps3["trade"].get("wait_status") is None
            assert ps4["decision"] == "skipped" and ps4["auto"] == "skipped" and "한도 2건" in ps4["refusal"] and ps4.get("trade") is None
            assert len(ex.orders) == n_orders + 2 and auto_count(st5, K(2026, 10, 25, 3, 0)) == 2
            assert all("reply_markup" not in m for m in tg["sent"][n_sent:]), "auto run must not send buttons"
            assert tg_sent_has(tg, "🤖 자동주문 회차: 버튼 없이")
            deliver(cfg5, st5, press(f"sf:b:{ps4['pid']}"))                    # a stale button press cannot revive a skipped one
            assert ps4.get("trade") is None and "이미 처리된" in tg["answers"][-1]
            # expiry: the 03:00 auto order rests until 09:00 (not 21:00), then is cancelled with the usual notice
            clock["t"] = datetime(2026, 10, 25, 8, 59, tzinfo=KST); follow_all(cfg5, st5)
            assert t2["status"] == "buy_open"
            clock["t"] = datetime(2026, 10, 25, 9, 0, 30, tzinfo=KST); follow_all(cfg5, st5)
            assert t2["status"] == "cancelled" and t2["wait_status"] == "expired" and ps3["trade"]["status"] == "cancelled"
            assert tg_sent_has(tg, "RUNE: 대기하던 진입가 9.8 지정가가 10/25 09:00 KST까지 체결 안 돼서 취소")
            # 09:02: not an auto run -> "auto" proposal falls back to the normal 롱/패스 buttons
            clock["t"] = datetime(2026, 10, 25, 9, 2, tzinfo=KST); n_orders = len(ex.orders)
            feed[:] = [("a5", env(autop("JUP")))]; poll_feed(cfg5, st5)
            pj = by_coin(st5, "JUP")
            assert pj["decision"] is None and pj["auto"] == "fallback" and len(ex.orders) == n_orders
            assert tg["sent"][-1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == f"sf:b:{pj['pid']}"
            assert "버튼으로 받아요" in tg["sent"][-1]["text"] and pj["valid_ms"] == K(2026, 10, 25, 16, 0)
            # 21:03 approved by button -> resting entry expires 03:00 next day
            clock["t"] = datetime(2026, 10, 25, 21, 3, tzinfo=KST)
            feed[:] = [("a6", env(autop("PYTH", auto=False)))]; poll_feed(cfg5, st5)
            pp_ = by_coin(st5, "PYTH"); assert pp_.get("auto") is None and pp_["valid_ms"] == K(2026, 10, 26, 3, 0)
            ex.px["PYTHUSDT"] = 11.0; deliver(cfg5, st5, press(f"sf:b:{pp_['pid']}"))
            assert pp_["trade"]["status"] == "buy_open" and "~10/26 03:00 KST까지" in tg["sent"][-1]["text"]
            clock["t"] = datetime(2026, 10, 26, 2, 59, tzinfo=KST); follow_all(cfg5, st5); assert pp_["trade"]["status"] == "buy_open"
            clock["t"] = datetime(2026, 10, 26, 3, 0, 30, tzinfo=KST); follow_all(cfg5, st5)
            assert pp_["trade"]["status"] == "cancelled" and pp_["trade"]["wait_status"] == "expired"
            # /autooff (only from the operator's chat) -> config auto_enabled=false -> 03:00 "auto" proposal gets buttons; /autoon -> back on
            deliver(cfg5, st5, {"update_id": 50, "message": {"chat": {"id": 999}, "text": "/autooff"}})
            assert cfg5["auto_enabled"] is True
            deliver(cfg5, st5, {"update_id": 51, "message": {"chat": {"id": int(CHAT)}, "text": "/autooff"}})
            assert cfg5["auto_enabled"] is False and load_json(os.path.join(tmp, "config.json"), {})["auto_enabled"] is False
            assert "자동주문 OFF" in tg["sent"][-1]["text"]
            clock["t"] = datetime(2026, 10, 26, 3, 3, tzinfo=KST); n_orders = len(ex.orders)
            feed[:] = [("a7", env(autop("ORCA")))]; poll_feed(cfg5, st5)
            po = by_coin(st5, "ORCA")
            assert po["decision"] is None and po["auto"] == "fallback" and "꺼짐" in po["auto_note"] and len(ex.orders) == n_orders
            assert "reply_markup" in tg["sent"][-1]
            deliver(cfg5, st5, {"update_id": 52, "message": {"chat": {"id": int(CHAT)}, "text": "/autoon@scalp_futures_bot"}})
            assert cfg5["auto_enabled"] is True and load_json(os.path.join(tmp, "config.json"), {})["auto_enabled"] is True
            # kill switch ON in an auto run -> skipped, no order
            set_kill(True, "test")
            feed[:] = [("a8", env(autop("ZK")))]; poll_feed(cfg5, st5)
            assert by_coin(st5, "ZK")["decision"] == "skipped" and "킬 스위치" in by_coin(st5, "ZK")["refusal"] and len(ex.orders) == n_orders
            set_kill(False, "test")
            # 4-open cap (+ $80 total cap) still apply to auto orders
            clock["t"] = datetime(2026, 10, 27, 3, 2, tzinfo=KST)
            st6 = load_state(cfg5); st6["excl"] = st["excl"]
            big = dict(cfg5, auto_max_per_run=10, daily_budget_usdt=999.0, total_cap_usdt=999.0)
            coins6 = ["HBAR", "ALGO", "ICP", "STX", "RUNE"]
            for c in coins6:
                ex.px[c + "USDT"] = 10.0
            feed[:] = [(f"b{i}", env(autop(c))) for i, c in enumerate(coins6)]; poll_feed(big, st6)
            d6 = [by_coin(st6, c) for c in coins6]
            assert [p["auto"] for p in d6] == ["auto"] * 4 + ["skipped"] and "동시 진행 4건 한도" in d6[4]["refusal"]
            assert budget(big, st6)["open_n"] == 4
            st7 = load_state(cfg5); st7["excl"] = st["excl"]; clock["t"] = datetime(2026, 10, 28, 3, 2, tzinfo=KST)
            capd = dict(cfg5, auto_max_per_run=10, daily_budget_usdt=999.0)          # total_cap_usdt 80 = 4 x $20
            for c in ("SUI", "TAO", "JUP", "PYTH", "ORCA"):
                ex.pos[c + "USDT"] = 0.0
            feed[:] = [(f"c{i}", env(autop(c))) for i, c in enumerate(("SUI", "TAO", "JUP", "PYTH", "ORCA"))]; poll_feed(capd, st7)
            assert [by_coin(st7, c)["auto"] for c in ("SUI", "TAO", "JUP", "PYTH", "ORCA")] == ["auto"] * 4 + ["skipped"]
            assert "전체 한도 $80" in by_coin(st7, "ORCA")["refusal"]
            # journal "auto" column + status line; older columns unchanged
            write_journal(cfg5, st5); rows5 = list(csv.DictReader(open(journal_path(cfg5), encoding="utf-8-sig")))
            assert list(rows5[0]) == JCOLS and JCOLS[-6:-4] == ["auto", "gross_usdt"] and JCOLS[-4:] == ["manual_edit", "stop_live", "take_profit_live", "edit_log"]
            av = {r["coin"]: r["auto"] for r in rows5}
            assert av["RUNE"] == "auto" and av["TAO"] == "skipped" and av["JUP"] == "fallback" and av["PYTH"] == "" and av["STX"] == "skipped"
            assert {r["decision"] for r in rows5} >= {"buy", "skipped"} and [r for r in rows5 if r["coin"] == "RUNE"][0]["wait_status"] == "expired"
            stt = status_text(cfg5, st5)
            assert "자동주문 ON (03시 회차, 회차당 최대 2건)" in stt and "회차 03/09/16/21시 KST" in stt and "[assistant·auto]" in stt and "🤖" in stt
            # CLI equivalent
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                print(set_auto(cfg5, False, "cli")); print(auto_line(cfg5)); print(set_auto(cfg5, True, "cli"))
            assert "자동주문 OFF" in buf.getvalue() and "자동주문 ON" in buf.getvalue()
    finally:
        g.update(saved); g["_time_offset"] = saved_off
    # ---- 16) (1.1.2) account snapshot for botboard: 5-min throttle, transfers hourly / on wallet jump, dedup,
    #          history CSV + 60-day trim, errors never raise (logged once), no secrets in the files
    saved2 = {k: g[k] for k in ("HERE", "signed", "log")}
    try:
        with tempfile.TemporaryDirectory() as tmp:
            g["HERE"] = tmp
            acct = {"totalWalletBalance": "494.63", "totalUnrealizedProfit": "0", "totalMarginBalance": "494.63", "availableBalance": "494.63"}
            inc = []; calls = []; logs = []
            def fake_signed(cfg, method, path, params=None, base=None):
                calls.append(path)
                if path == "/fapi/v3/account":
                    if acct.get("fail"): raise HttpError(500, '{"code":-1000,"msg":"boom"}')
                    return dict(acct)
                if path == "/fapi/v1/income":
                    assert params["incomeType"] == "TRANSFER" and params["endTime"] - params["startTime"] < 7 * DAY_MS
                    return [r for r in inc if params["startTime"] <= r["time"] <= params["endTime"]]
                raise AssertionError(path)
            g["signed"] = fake_signed; g["log"] = lambda m: logs.append(m)
            cfgs = dict(DEFAULT_CFG, api_key="K" * 64, api_secret="S" * 64, dry_run=False)
            T0 = 1_793_000_000_000
            s1 = account_snapshot(cfgs, now=T0)
            assert s1 and s1["margin_balance"] == 494.63 and s1["transfers"]["net"] == 0 and calls.count("/fapi/v1/income") == 1
            assert account_snapshot(cfgs, now=T0 + 60_000) is None and calls.count("/fapi/v3/account") == 1     # throttled
            acct.update(totalUnrealizedProfit="1.5", totalMarginBalance="496.13")
            s2 = account_snapshot(cfgs, now=T0 + 5 * 60_000)
            assert s2["unrealized_pnl"] == 1.5 and calls.count("/fapi/v1/income") == 1                         # no transfer check yet
            # deposit of $100: wallet jumps -> transfer fetched at once (not waiting an hour), counted once
            inc.append({"time": T0 + 9 * 60_000, "income": "100", "asset": "USDT", "tranId": 77})
            acct.update(totalWalletBalance="594.63", totalMarginBalance="596.13", availableBalance="594.63")
            s3 = account_snapshot(cfgs, now=T0 + 10 * 60_000)
            assert s3["transfers"]["net"] == 100 and calls.count("/fapi/v1/income") == 2
            s4 = account_snapshot(cfgs, now=T0 + 75 * 60_000)                                                    # hourly re-check, dedup
            assert s4["transfers"]["net"] == 100 and calls.count("/fapi/v1/income") == 3
            rows = list(csv.DictReader(open(os.path.join(tmp, SNAP_HIST), encoding="utf-8")))
            assert len(rows) == 4 and list(rows[0]) == SNAP_COLS and rows[-1]["net_transfers"] == "100.0"
            # P&L over the period = equity change - net transfers = 596.13 - 494.63 - 100 = 1.5
            assert abs((float(rows[-1]["margin_balance"]) - float(rows[0]["margin_balance"])) - (float(rows[-1]["net_transfers"]) - float(rows[0]["net_transfers"])) - 1.5) < 1e-9
            # errors: never raise, keep last good values, log once
            acct["fail"] = True
            assert account_snapshot(cfgs, now=T0 + 80 * 60_000) is None and account_snapshot(cfgs, now=T0 + 86 * 60_000) is None
            assert len([m for m in logs if "계좌 스냅샷 실패" in m]) == 1
            sj = load_json(os.path.join(tmp, SNAP_FILE), {})
            assert sj["margin_balance"] == 596.13 and "boom" in sj["error"]
            acct.pop("fail")
            assert account_snapshot(cfgs, now=T0 + 92 * 60_000)["error"] is None
            # 60-day trim (once a day)
            assert account_snapshot(cfgs, now=T0 + 70 * DAY_MS)
            rows = list(csv.DictReader(open(os.path.join(tmp, SNAP_HIST), encoding="utf-8")))
            assert len(rows) == 1 and int(rows[0]["time_ms"]) == T0 + 70 * DAY_MS
            # no keys -> nothing written, testnet -> nothing
            assert account_snapshot(dict(cfgs, api_key=""), force=True) is None and account_snapshot(dict(cfgs, testnet=True), force=True) is None
            blob = open(os.path.join(tmp, SNAP_FILE)).read() + open(os.path.join(tmp, SNAP_HIST)).read()
            assert "K" * 20 not in blob and "S" * 20 not in blob
            assert not re.search(r"key|secret|token|chat|feed|password|signature", " ".join(json.loads(open(os.path.join(tmp, SNAP_FILE)).read())), re.I)
    finally:
        g.update(saved2)
    # ---- 17) (1.3) income ledger: all types, 7-day windows + 1000-row paging, dedup on overlap, 15-min throttle,
    #          BNB fee converted, attribution swing / scalp window / other / overlap, report, errors never raise
    saved3 = {k: g[k] for k in ("HERE", "signed", "log", "price", "now_ms")}
    try:
        with tempfile.TemporaryDirectory() as tmp:
            g["HERE"] = tmp
            T0 = 1_793_000_000_000; clk = {"t": T0}
            g["now_ms"] = lambda: clk["t"]
            inc = []; calls = []; logs = []; fail = {"on": False}
            def fake_signed2(cfg, method, path, params=None, base=None):
                assert path == "/fapi/v1/income" and method == "GET" and "incomeType" not in params
                assert params["endTime"] - params["startTime"] < 7 * DAY_MS and params["limit"] == 1000
                calls.append(dict(params))
                if fail["on"]: raise HttpError(500, '{"code":-1000,"msg":"boom"}')
                return [dict(r) for r in sorted(inc, key=lambda x: x["time"]) if params["startTime"] <= r["time"] <= params["endTime"]][:1000]
            g["signed"] = fake_signed2; g["log"] = lambda m: logs.append(m)
            g["price"] = lambda cfg, sym: {"BNBUSDT": 600.0}[sym]
            H = 3_600_000
            def row(t, sym, typ, amt, tid, asset="USDT"):
                inc.append({"time": t, "symbol": sym, "incomeType": typ, "income": amt, "asset": asset, "tranId": tid, "info": "", "tradeId": ""})
            row(T0 - 3 * DAY_MS, "ETHUSDT", "FUNDING_FEE", "-0.0300", 1)            # swing
            row(T0 - 2 * DAY_MS, "SUIUSDT", "COMMISSION", "-0.0040", 2)             # scalp entry (window)
            row(T0 - 2 * DAY_MS + 8 * H, "SUIUSDT", "FUNDING_FEE", "0.0100", 3)
            row(T0 - 2 * DAY_MS + 9 * H, "SUIUSDT", "REALIZED_PNL", "1.0000", 4)
            row(T0 - 2 * DAY_MS + 9 * H, "SUIUSDT", "COMMISSION", "-0.0001", 5, asset="BNB")   # BNB fee -> -0.06 USDT
            row(T0 - 2 * DAY_MS + 30 * H, "SUIUSDT", "FUNDING_FEE", "-9.0", 6)      # after the window -> other
            row(T0 - 1 * DAY_MS, "DOGEUSDT", "REALIZED_PNL", "-0.5000", 7)         # manual trade -> other
            row(T0 - 1 * DAY_MS, "", "TRANSFER", "100", 8)                        # deposit: not P&L
            for i in range(1500):                                                  # paging inside one 7-day window
                row(T0 - 20 * DAY_MS + i * 1000, "XRPUSDT", "FUNDING_FEE", "-0.0010", 1000 + i)
            cfgi = dict(DEFAULT_CFG, api_key="K" * 64, api_secret="S" * 64, dry_run=False)
            r1 = income_sync(cfgi, now=T0)
            assert r1 and r1["added"] == 1508 and len(calls) >= 5, (r1, len(calls))
            assert income_sync(cfgi, now=T0 + 60_000) is None                       # throttled
            row(T0 + 10 * 60_000, "ETHUSDT", "FUNDING_FEE", "0.0200", 9)
            r2 = income_sync(cfgi, now=T0 + 16 * 60_000)
            assert r2["added"] == 1 and calls[-1]["startTime"] == T0 - INCOME_OVERLAP_MS   # overlap re-read, dedup
            assert income_sync(cfgi, force=True, now=T0 + 17 * 60_000)["added"] == 0
            rows = read_income()
            assert len(rows) == 1509 and len({r["key"] for r in rows}) == 1509
            bnb = [r for r in rows if r["asset"] == "BNB"][0]
            assert abs(bnb["income_usdt"] + 0.06) < 1e-12
            # attribution: swing coins from the futures swing dir only (not spot dirs), scalp windows from real trades
            os.makedirs(os.path.join(tmp, "s7bot_futures")); os.makedirs(os.path.join(tmp, "s7bot"))
            save_json(os.path.join(tmp, "s7bot_futures", "config.json"), {"coins": ["ETH", "SOL", "XRP"]})
            save_json(os.path.join(tmp, "s7bot", "config.json"), {"coins": ["DOGE"]})
            cfga = dict(cfgi, other_bot_dirs=[os.path.join(tmp, "s7bot_futures"), os.path.join(tmp, "s7bot")])
            assert swing_coins(cfga) == {"ETH", "SOL", "XRP"}
            stw = {"proposals": {"a": {"symbol": "SUIUSDT", "trade": {"mode": "live", "status": "closed", "placed_ms": T0 - 2 * DAY_MS - 1000,
                                                                     "filled_ms": T0 - 2 * DAY_MS, "exit_ms": T0 - 2 * DAY_MS + 9 * H}},
                                 "b": {"symbol": "DOGEUSDT", "trade": {"mode": "dry", "status": "closed", "placed_ms": T0 - DAY_MS - 1000, "exit_ms": T0}},
                                 "c": {"symbol": "XRPUSDT", "trade": {"mode": "live", "status": "closed", "placed_ms": T0 - 20 * DAY_MS, "exit_ms": T0 - 20 * DAY_MS + 60_000}}}}
            attr = income_attr(swing_coins(cfga), income_windows(stw, now=T0))
            tot = income_totals(rows, attr)
            assert abs(tot["scalpf"]["realized"] - 1.0) < 1e-9 and abs(tot["scalpf"]["commission"] + 0.064) < 1e-9
            assert abs(tot["scalpf"]["funding"] - 0.01) < 1e-9 and abs(tot["scalpf"]["net"] - 0.946) < 1e-9 and tot["scalpf"]["n"] == 4
            assert abs(tot["other"]["net"] + 9.5) < 1e-9 and "account" not in tot                    # TRANSFER is not P&L
            assert tot["overlap"]["n"] == 961 and tot["s7f"]["n"] == 1500 - 961 + 2                     # XRP rows inside the scalp window -> flagged
            assert abs(tot["s7f"]["funding"] - round(-0.03 + 0.02 - 0.001 * (1500 - 961), 4)) < 1e-9
            rep = income_report(rows, attr, now=T0 + 20 * 60_000, sync=load_json(income_paths()[1], None))
            assert "[일별 최근 7일]" in rep and "[주별 최근 4주" in rep and "단타" in rep and "+$0.9460" in rep and "겹침" in rep, rep
            assert trade_gross({"pnl_usdt": 0.946, "fees_usdt": 0.064, "funding_usdt": 0.01}) == 1.0 and trade_gross({}) == ""
            # CLI (offline: --no-sync) prints the report
            buf = io.StringIO()
            g_save = g["load_state"]; g["load_state"] = lambda cfg: stw
            try:
                with contextlib.redirect_stdout(buf):
                    cmd_income(cfga, ["3", "--no-sync"])
            finally:
                g["load_state"] = g_save
            assert "[일별 최근 3일]" in buf.getvalue() and "동기화" not in buf.getvalue().split("\n")[0]
            # errors: never raise in tick, logged once, raise for the CLI
            fail["on"] = True
            assert income_sync(cfgi, force=True, now=T0 + 40 * 60_000) is None and income_sync(cfgi, force=True, now=T0 + 41 * 60_000) is None
            assert len([m for m in logs if "income" in m]) == 1 and "boom" in load_json(income_paths()[1], {})["error"]
            try:
                income_sync(cfgi, force=True, raise_errors=True); assert False
            except HttpError:
                pass
            fail["on"] = False
            assert income_sync(cfgi, force=True, now=T0 + 50 * 60_000)["added"] == 0 and load_json(income_paths()[1], {})["error"] is None
            assert income_sync(dict(cfgi, api_key=""), force=True) is None and income_sync(dict(cfgi, testnet=True), force=True) is None
            blob = open(income_paths()[0]).read() + open(income_paths()[1]).read()
            assert "K" * 20 not in blob and "S" * 20 not in blob
    finally:
        g.update(saved3)
    _selftest_shadow()
    _selftest_close()
    _selftest_orders()
    _selftest_guards()
    print("selftest OK (1.7.1: BTC 급락 가드 되돌림 확인 후 재개(저점 대비 +3%·2시간 신저점 없음·1시간 양봉 2개·급락 조건이 남아 있으면 유지·48시간 경과 시 알림만)·래치 영속, 1.7.0: 하루 손실 한도(오늘 KST 실현 손익·자동/버튼 둘 다 차단·하루 1번 알림)·BTC 급락 가드(24h·최근 N시간 1h 봉·5분 캐시·조회 실패 시 30분까지 이전 값·래치 유지)·피드 미수신 N회차째 알림·fallback_buttons·실전 체결 대조 real_trades.csv(userTrades·수수료·펀딩·증분·배치 한도·대체 기록), 1.6.0: 주문 직전 보유금 가드(사용 가능 < 새 주문×1.01 → 주문 안 함·잔고 조회 실패 → 주문 안 함·모의 제외)·balance-json, 1.5.0: order 미리보기(읽기 전용)·익절/손절 수정(손절 새로 건 뒤 옛것 취소, 익절 교체·일부 체결 반영, 주문 1개만)·익절만/손절만 취소(tick 이 다시 안 검)·미체결 진입 취소·롱 전용/호가 단위/1.3R 경고·발동 후 거부·잠금·모의, 수정 기록(KST)·일지 manual_edit, order_sync 불일치 표시, 1.4.0: close PID|COIN(모의·실전, 잠금, 손절·익절 취소→시장가 reduceOnly 내 수량만, manual 일지, 배율 변경 없음, 정리 중 재주문 없음, 미체결 진입 취소, 같은 코인 여러 건 → pid 요구, 없는 거래 거부, 이미 정리된 포지션 → closed_outside), 1.3.2: 그림자 C(규칙 스크리너) 기록·회차당 1번·주문/텔레그램 없음·상태 파일 안 바꿈·결과 계산·꺼짐, 1.3.1: 정리 체결 지연 → 재시도·주문 avgPrice·closing 대기·income 계산(종료가 0 금지), repair-journal 미리보기·백업·적용, 서명, -1021 재동기화, 레버리지 1배 고정·숏 차단, 피드 HMAC·만료·재전송, 제외 코인, $20 상한, "
          "승인→격리1배 설정+재확인→post-only 진입→거래소 손절(algo)+익절(reduceOnly)→익절 시 손절 취소, 손절 시 익절 취소, "
          "중복 클릭, 타인 버튼 차단, 만료 취소, 손절 상태 지연 시에도 손절로 판정+남은 익절 취소(LIGHT)·재분류, 진입가 대기(익절가 위 승인→지정가 대기→체결→손절/익절, 체결 기준 24h, 만료 취소, 손절가 이하 거부, 끄기), 부분체결 보호, 24시간 정리(내 수량만), 늦은 승인 보호(AERO), 헤지·레버리지 불일치·남의 포지션 거부, "
          "일/전체/동시 한도, 모의 체결(선물 수수료+펀딩), 가상 결과, 킬 스위치, 앱 수동 정리 감지, 즉시 손절, 보호 주문 재시도, "
          "스크리너(선물 Meme 태그), 일지(수수료·펀딩), 계좌 스냅샷(5분·입출금 분리·60일·오류 무시), income 기록(펀딩·수수료·실현, 페이지·중복·봇별 귀속), 비밀값 비노출, 현물 단타봇 토큰 공유 거부, "
          "1.2: 하루 4회차(03/09/16/21) 만료 시각, 03시 자동주문(대기 진입·늦은 승인 보호·회차당 2건·동시 4건·$80 한도·킬 스위치), "
          "/autooff·/autoon·CLI, 자동 꺼짐/다른 회차 → 버튼, 일지 auto 열)")

def _selftest_shadow():
    """(1.3.2) shadow C: the run-hour screener copy writes shadow_fallback.csv only, never orders / Telegram / state."""
    import tempfile
    g = globals()
    names = ("HERE", "now_kst", "tg_call", "signed", "http", "screen", "candles_since", "log", "SLOTS", "update_hypo")
    saved = {k: g[k] for k in names}
    def boom(*a, **k):
        raise AssertionError("shadow C must not touch orders / Telegram / signed API")
    clock = {"t": datetime(2026, 11, 2, 9, 0, 20, tzinfo=KST)}
    logs = []
    try:
        with tempfile.TemporaryDirectory() as tmp:
            T0 = int(datetime(2026, 11, 2, 9, 0, tzinfo=KST).timestamp() * 1000); M5 = 5 * 60_000
            cand = {"symbol": "ABCUSDT", "coin": "ABC", "price": 1.0, "entry": 0.97, "stop": 0.94, "tp": 1.01, "rr": 1.33, "chg24": 20.0,
                    "qv": 1e7, "vol_x": 4.5, "rsi1h": 66.0, "atr1h_pct": 3.0, "from_hi": -3.0, "tick": 0.001, "rsi4h": 60.0, "tr1h": "up"}
            scr = {"n": 0, "out": [cand]}
            def fake_screen(cfg, st):
                scr["n"] += 1; st["excl"] = {"t": 1, "tags": {"X": ["Meme"]}, "delist": []}
                return list(scr["out"]), {"universe": 300, "shortlist": 5, "excluded": {}, "rejected": {}}
            # 5m candles: fill at 0.97 on the 2nd candle, then tp (0.97 + 1.3 x 0.03 = 1.009) on the 4th; native tp 1.01 on the 5th
            ks = [(T0 + i * M5, *v, 0.0, T0 + (i + 1) * M5 - 1) for i, v in enumerate(
                [(1.0, 1.0, 0.98, 0.99), (0.99, 0.99, 0.969, 0.975), (0.975, 1.0, 0.96, 0.99), (0.99, 1.009, 0.98, 1.0), (1.0, 1.02, 0.99, 1.01)])]
            g.update(HERE=tmp, now_kst=lambda: clock["t"], tg_call=boom, signed=boom, http=boom, screen=fake_screen,
                     candles_since=lambda cfg, sym, start: list(ks), log=lambda m: logs.append(m), SLOTS=(3, 9, 16, 21),
                     update_hypo=lambda cfg, st: None)
            cfg = dict(DEFAULT_CFG, dry_run=False, other_bot_dirs=[], telegram_token="", telegram_chat_id="")
            st0 = new_state(); st0["proposals"]["A1"] = {"src": "assistant", "coin": "ABC", "symbol": "ABCUSDT", "created_ms": T0 + 60_000, "decision": "pass",
                                                         "decision_ms": T0 + 120_000, "entry": 0.97, "stop": 0.95, "tp": 1.0,
                                                         "valid_ms": T0 + 7 * HOUR_MS, "trade": None, "hypo": None}
            st0["order"] = ["A1"]
            save_json(state_path(cfg), st0); before = open(state_path(cfg)).read()
            assert shadow_grade(4.5, 60, "up") == ("추천", 1) and shadow_grade(2.0, 60, "up") == ("보통", 0) and shadow_grade(2.0, 70, "mixed") == ("비추천", -2)
            # run at 09:00 (assistant mode): one record, levels = entry / stop / 1.3x stop distance, no orders, state not rewritten by shadow
            cmd_run(cfg, [])
            rows = read_shadow(cfg)
            assert scr["n"] == 1 and len(rows) == 1 and rows[0]["coin"] == "ABC" and float(rows[0]["tp"]) == 1.009 and float(rows[0]["tp_native"]) == 1.01
            assert rows[0]["grade"] == "추천" and rows[0]["result"] in ("pending", "tp") and os.path.basename(shadow_path(cfg)) == "shadow_fallback.csv"
            st1 = load_json(state_path(cfg), {})
            assert st1["excl"]["t"] != 1 and st1["proposals"]["A1"]["decision"] == "pass"     # screen()'s cache write stayed in the copy
            # :10 retry -> nothing new
            clock["t"] = datetime(2026, 11, 2, 9, 10, 5, tzinfo=KST); cmd_run(cfg, [])
            assert scr["n"] == 1 and len(read_shadow(cfg)) == 1
            # evaluation (after the candles): tp at 1.009 -> +4.02% - 0.1% fee; native tp 1.01 -> +4.12% - 0.1%; 피코 had the same coin
            clock["t"] = datetime(2026, 11, 2, 12, 0, tzinfo=KST)
            r = shadow_eval(cfg)[0]
            assert r["result"] == "tp" and abs(float(r["pnl_pct"]) - round(pct(1.009, 0.97) - 0.1, 2)) < 1e-9, r
            assert r["result_native"] == "tp" and abs(float(r["pnl_pct_native"]) - round(pct(1.01, 0.97) - 0.1, 2)) < 1e-9 and r["also_feed"] == "Y"
            assert "종료 1건" in shadow_summary(read_shadow(cfg)) and "추천: 종료 1건" in shadow_summary(read_shadow(cfg))
            # next slot with no candidates -> one '-' marker row; stop case
            scr["out"] = []; clock["t"] = datetime(2026, 11, 2, 16, 0, 30, tzinfo=KST); cmd_run(cfg, [])
            rows = read_shadow(cfg); assert len(rows) == 2 and rows[1]["coin"] == "-" and rows[1]["result"] == "none"
            # flag off / screener mode -> no shadow; errors never escape a run
            scr["out"] = [cand]; clock["t"] = datetime(2026, 11, 2, 21, 0, 30, tzinfo=KST)
            cmd_run(dict(cfg, shadow_fallback=False), []); assert scr["n"] == 2 and len(read_shadow(cfg)) == 2
            def bad_screen(cfg, st):
                raise RuntimeError("network down")
            g["screen"] = bad_screen; cmd_run(cfg, [])
            assert len(read_shadow(cfg)) == 2 and any("그림자 C 기록 실패" in m for m in logs)
            g["screen"] = fake_screen
            # stop-first: a candle touching both stop and tp -> stop
            ks[:] = [(T0, 0.97, 1.02, 0.93, 0.95, 0.0, T0 + M5 - 1)]
            rows = read_shadow(cfg); rows[0].update(result="pending", result_native="pending"); write_shadow(cfg, rows)
            r = shadow_eval(cfg)[0]
            assert r["result"] == "stop" and abs(float(r["pnl_pct"]) - round(pct(0.94, 0.97) - 0.1, 2)) < 1e-9
            assert open(state_path(cfg)).read() != "" and "telegram" not in open(shadow_path(cfg)).read().lower()
    finally:
        g.update(saved)

def _selftest_close():
    """(1.4) close PID|COIN on a fake exchange: lock, protection cancelled first, MARKET reduceOnly own qty, no leverage calls."""
    import tempfile, contextlib
    g = globals()
    names = ("HERE", "now_kst", "tg_call", "signed", "http", "price", "sym_filters", "log", "est_funding", "EXIT_RETRY_WAIT",
             "CLOSE_LOCK_WAIT", "update_hypo")
    saved = {k: g[k] for k in names}
    def boom(*a, **k):
        raise AssertionError("no network in selftest")
    clock = {"t": datetime(2026, 11, 10, 9, 5, tzinfo=KST)}
    sent = []
    def fake_tg(cfg, method, params, timeout=20):
        if method == "sendMessage":
            sent.append(params["text"])
        return {"ok": True, "result": {"message_id": 1}}
    try:
        with tempfile.TemporaryDirectory() as tmp:
            ex = FakeFutures(lambda: now_ms())
            g.update(HERE=tmp, now_kst=lambda: clock["t"], tg_call=fake_tg, signed=ex, http=boom, price=lambda cfg, sym: ex.px[sym],
                     sym_filters=lambda cfg, sym: _flt(sym), log=lambda m: None, EXIT_RETRY_WAIT=0, update_hypo=lambda cfg, st: None,
                     est_funding=lambda cfg, sym, n, a, b, direction=1: round(-n * 0.0001, 6))
            live = dict(DEFAULT_CFG, dry_run=False, api_key="K" * 64, api_secret="S" * 64, other_bot_dirs=[],
                        telegram_token="222:BBB_scalpf_token_xxxxxxxxxxxxxxxxxxxx", telegram_chat_id="777")
            dry = dict(live, dry_run=True)
            st = new_state()
            def mk(pid, coin, entry, stop, tp, qty, fill=True, mode="live"):
                sym = coin + "USDT"; ex.px.setdefault(sym, entry)
                p = {"pid": pid, "src": "assistant", "coin": coin, "symbol": sym, "entry": entry, "stop": stop, "tp": tp, "price": entry,
                     "created_ms": now_ms() - 120_000, "valid_ms": now_ms() + 6 * HOUR_MS, "decision": "buy", "decision_ms": now_ms() - 120_000,
                     "usdt": 180.0, "reason": "t"}
                t = {"status": "buy_open", "mode": mode, "usdt": round(qty * entry, 4), "leverage": 1, "side": "LONG", "market": "usdtm",
                     "notes": [], "placed_ms": now_ms() - 60_000}
                p["trade"] = t; st["proposals"][pid] = p; st["order"].append(pid)
                if mode == "dry":
                    if fill:
                        t.update(status="protected", filled_ms=now_ms() - 60_000, fill_px=entry, filled_qty=qty, net_qty=qty, cost=qty * entry,
                                 notional=qty * entry)
                    return p
                o = ex._new(symbol=sym, side="BUY", type="LIMIT", price=str(entry), origQty=str(qty), clientOrderId=cid(live, "B", pid),
                            timeInForce="GTX", reduceOnly="false")
                t.update(buy_order_id=o["orderId"], qty_ordered=qty)
                if fill:
                    ex._fill(o, qty, entry, True); record_fill(live, p, t, ex.orders[o["orderId"]]); live_protect(live, p, t)
                    assert t["status"] == "protected", t
                return p
            sp = state_path(live)
            def run(cfg, *args):
                with contextlib.redirect_stdout(io.StringIO()):
                    return cmd_close(cfg, list(args))
            def fails(cfg, *args):
                k = len(ex.calls); before = open(state_path(cfg)).read() if os.path.exists(state_path(cfg)) else None
                try:
                    run(cfg, *args); raise AssertionError(f"close {args} accepted")
                except SystemExit as e:
                    assert e.code not in (None, 0)
                    msg = str(e.code)
                assert len(ex.calls) == k and (open(state_path(cfg)).read() if os.path.exists(state_path(cfg)) else None) == before
                return msg
            def posts(path="/fapi/v1/order"):
                return [c_ for c_ in ex.calls if c_[0] == "POST" and c_[1] == path]
            # (a) protected live trade, closed by pid: stop + TP cancelled BEFORE the sell, MARKET reduceOnly own qty, booked 'manual'
            pa = mk("A2611100903ARB", "ARB", 1.0, 0.95, 1.1, 180.0)
            ex.pos["ARBUSDT"] += 50.0                                       # the operator's own extra ARB in the app: must stay
            save_json(sp, st); k0 = len(ex.calls); n_sent = len(sent); ex.set_price("ARBUSDT", 1.02)
            g["CLOSE_LOCK_WAIT"] = 0
            with Lock(0) as held:
                assert held and "잠금" in fails(live, pa["pid"])
            g["CLOSE_LOCK_WAIT"] = saved["CLOSE_LOCK_WAIT"]
            out = run(live, pa["pid"])
            st = load_state(live); t = st["proposals"][pa["pid"]]["trade"]; new = ex.calls[k0:]; kinds = [(m_, p_) for m_, p_, _ in new]
            assert t["status"] == "closed" and t["exit_reason"] == "manual" and t["exit_px"] > 1.0 and abs(t["sold_qty"] - 180.0) < 1e-9, t
            assert abs(ex.pos["ARBUSDT"] - 50.0) < 1e-9 and ex.algos[t["sl"]["id"]]["algoStatus"] == "CANCELED" and ex.orders[t["tp_oid"]]["status"] == "CANCELED"
            assert not any(p_ in ("/fapi/v1/leverage", "/fapi/v1/marginType", "/fapi/v1/positionSide/dual", "/fapi/v1/multiAssetsMargin") for _, p_ in kinds)
            i_s = kinds.index(("POST", "/fapi/v1/order"))
            assert kinds.index(("DELETE", "/fapi/v1/algoOrder")) < i_s and kinds.index(("DELETE", "/fapi/v1/order")) < i_s
            sell = new[i_s][2]
            assert sell["type"] == "MARKET" and sell["reduceOnly"] == "true" and float(sell["quantity"]) == 180.0 and sell["newClientOrderId"].startswith("scf_X_")
            assert len([1 for k_ in kinds if k_ == ("POST", "/fapi/v1/order")]) == 1 and isinstance(t["pnl_usdt"], float) and t["pnl_usdt"] > 0
            assert "봇보드/수동 종료" in out and len(sent) == n_sent + 1 and "봇보드/수동 종료" in sent[-1]
            jr = list(csv.DictReader(open(journal_path(live), encoding="utf-8-sig")))
            assert [r["exit_reason"] for r in jr if r["pid"] == pa["pid"]] == ["manual"]
            ex.pos["ARBUSDT"] = 0.0
            # (b) two open trades of one coin -> COIN is ambiguous (pid list), pid closes an unfilled entry (cancel only, no sell)
            pb1 = mk("A2611100909OP", "OP", 2.0, 1.9, 2.2, 10.0, fill=False); pb2 = mk("A2611101600OP", "OP", 1.98, 1.88, 2.2, 10.0, fill=False)
            save_json(sp, st)
            m_ = fails(live, "op"); assert pb1["pid"] in m_ and pb2["pid"] in m_
            n_post = len(posts()); run(live, pb2["pid"])
            st = load_state(live); t2 = st["proposals"][pb2["pid"]]["trade"]
            assert t2["status"] == "cancelled" and t2["exit_reason"] == "manual" and len(posts()) == n_post and ex.orders[t2["buy_order_id"]]["status"] == "CANCELED"
            assert st["proposals"][pb1["pid"]]["trade"]["status"] == "buy_open"
            run(live, "OP")                                               # now only one OP trade open -> COIN works
            assert load_state(live)["proposals"][pb1["pid"]]["trade"]["status"] == "cancelled"
            # (c) already closing (sold, fills hidden) -> a second close sends no order; tick books it later as 'manual'
            st = load_state(live); pc = mk("A2611101600SUI", "SUI", 3.0, 2.8, 3.3, 30.0); save_json(sp, st)
            ex.trade_lag = 99; ex.order_get_fail = True
            out = run(live, "SUI")
            st = load_state(live); tc = st["proposals"][pc["pid"]]["trade"]
            assert tc["status"] == "closing" and tc["closing_why"] == "manual" and ex.pos["SUIUSDT"] == 0 and "체결 기록이 아직" in out
            n_post = len(posts()); out = run(live, pc["pid"])
            assert len(posts()) == n_post and "새 주문 안 냄" in out
            for x in ex.trades:
                x["_lag"] = 0
            ex.trade_lag = 0; ex.order_get_fail = False
            st = load_state(live); follow_all(live, st)
            tc = st["proposals"][pc["pid"]]["trade"]
            assert tc["status"] == "closed" and tc["exit_reason"] == "manual" and tc["exit_px"] > 0 and len(posts()) == n_post
            save_json(sp, st)
            # (d) position already gone in the app -> no order, existing closed_outside booking
            pd = mk("A2611102100TIA", "TIA", 5.0, 4.6, 5.6, 4.0); save_json(sp, st)
            place_market(live, _flt("TIAUSDT"), "SELL", 4.0, "manual_app"); n_post = len(posts())
            run(live, "TIA")
            td = load_state(live)["proposals"][pd["pid"]]["trade"]
            assert len(posts()) == n_post and td["status"] == "closed" and td["exit_reason"] == "closed_outside" and td["exit_px"] > 0
            # (e) missing / closed / bad ids -> error, nothing changed
            fails(live, "NOPE"); fails(live, pa["pid"]); fails(live, "a;b"); fails(live)
            # (f) dry: no signed API at all; filled -> closed at the current price, unfilled -> cancelled
            g["signed"] = boom
            sd = new_state(); st = sd
            pf = mk("S2611100900INJ", "INJ", 20.0, 19.0, 22.0, 9.0, mode="dry"); pu = mk("S2611100900LINK", "LINK", 10.0, 9.5, 11.0, 18.0, fill=False, mode="dry")
            save_json(state_path(dry), sd); ex.px["INJUSDT"] = 21.0
            run(dry, pf["pid"]); run(dry, "LINK")
            sd = load_state(dry); tf = sd["proposals"][pf["pid"]]["trade"]; tu = sd["proposals"][pu["pid"]]["trade"]
            assert tf["status"] == "closed" and tf["exit_reason"] == "manual" and tf["exit_px"] == 21.0 and abs(tf["pnl_pct"] - round(5.0 - fee_pct(dry, "manual"), 2)) < 0.02
            assert tu["status"] == "cancelled" and tu["exit_reason"] == "manual"
            blob = "".join(sent) + open(sp).read() + open(journal_path(live), encoding="utf-8-sig").read()
            for sec in ("K" * 20, "S" * 20, "BBB_scalpf_token"):
                assert sec not in blob
    finally:
        g.update(saved)

def _selftest_orders():
    """(1.5) order PID preview|set|cancel-entry|cancel-tp|cancel-sl + order_sync on a fake exchange."""
    import tempfile, contextlib
    g = globals()
    names = ("HERE", "now_kst", "tg_call", "signed", "http", "price", "sym_filters", "log", "est_funding", "EXIT_RETRY_WAIT",
             "CLOSE_LOCK_WAIT", "update_hypo", "candles_since")
    saved = {k: g[k] for k in names}
    def boom(*a, **k):
        raise AssertionError("no network in selftest")
    clock = {"t": datetime(2026, 11, 15, 9, 5, tzinfo=KST)}
    sent = []
    def fake_tg(cfg, method, params, timeout=20):
        if method == "sendMessage":
            sent.append(params["text"])
        return {"ok": True, "result": {"message_id": 1}}
    FL = {"SHELLUSDT": _flt("SHELLUSDT", tick=0.00001, step=1), "ARBUSDT": _flt("ARBUSDT")}
    try:
        with tempfile.TemporaryDirectory() as tmp:
            ex = FakeFutures(lambda: now_ms())
            g.update(HERE=tmp, now_kst=lambda: clock["t"], tg_call=fake_tg, signed=ex, http=boom, price=lambda cfg, sym: ex.px[sym],
                     sym_filters=lambda cfg, sym: FL.get(sym) or _flt(sym), log=lambda m: None, EXIT_RETRY_WAIT=0,
                     update_hypo=lambda cfg, st: None, est_funding=lambda cfg, sym, n, a, b, direction=1: 0.0)
            live = dict(DEFAULT_CFG, dry_run=False, api_key="K" * 64, api_secret="S" * 64, other_bot_dirs=[],
                        telegram_token="222:BBB_scalpf_token_xxxxxxxxxxxxxxxxxxxx", telegram_chat_id="777")
            dry = dict(live, dry_run=True)
            st = new_state()
            def mk(pid, coin, entry, stop, tp, qty, fill=True, mode="live"):
                sym = coin + "USDT"; ex.px.setdefault(sym, entry)
                p = {"pid": pid, "src": "assistant", "coin": coin, "symbol": sym, "entry": entry, "stop": stop, "tp": tp, "price": entry,
                     "created_ms": now_ms() - 120_000, "valid_ms": now_ms() + 6 * HOUR_MS, "decision": "buy", "decision_ms": now_ms() - 120_000,
                     "usdt": 180.0, "reason": "t"}
                t = {"status": "buy_open", "mode": mode, "usdt": round(qty * entry, 4), "leverage": 1, "side": "LONG", "market": "usdtm",
                     "notes": [], "placed_ms": now_ms() - 60_000}
                p["trade"] = t; st["proposals"][pid] = p; st["order"].append(pid)
                if mode == "dry":
                    if fill:
                        t.update(status="protected", filled_ms=now_ms() - 60_000, fill_px=entry, filled_qty=qty, net_qty=qty, cost=qty * entry,
                                 notional=qty * entry)
                    return p
                o = ex._new(symbol=sym, side="BUY", type="LIMIT", price=str(entry), origQty=str(qty), clientOrderId=cid(live, "B", pid),
                            timeInForce="GTX", reduceOnly="false")
                t.update(buy_order_id=o["orderId"], qty_ordered=qty)
                if fill:
                    ex._fill(o, qty, entry, True); record_fill(live, p, t, ex.orders[o["orderId"]]); live_protect(live, p, t)
                    assert t["status"] == "protected", t
                return p
            sp = state_path(live)
            def run(cfg, *args):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    try:
                        cmd_order(cfg, list(args)); code = 0
                    except SystemExit as e:
                        code = e.code
                r = json.loads(buf.getvalue().strip().splitlines()[-1])
                assert (code in (None, 0)) == r["ok"], (code, r)
                return r
            def nochange(cfg, *args):
                k = len(ex.calls); before = open(state_path(cfg)).read()
                r = run(cfg, *args)
                assert not r["ok"], r
                assert not [c_ for c_ in ex.calls[k:] if c_[0] != "GET"] and open(state_path(cfg)).read() == before, args
                return r["message"]
            def open_tp(pid):
                return [o for o in ex.orders.values() if o["status"] in ("NEW", "PARTIALLY_FILLED") and o["clientOrderId"].startswith("scf_T_" + pid)]
            def open_sl(pid):
                return [a for a in ex.algos.values() if a["algoStatus"] == "NEW" and a["clientAlgoId"].startswith("scf_S_" + pid)]
            # (a) SHELL: wrong TP 0.02976 (+1.9%) -> preview 1.3R 0.03076 (read-only), then set: old TP cancelled, ONE new TP
            ps = mk("A2611150903SHELL", "SHELL", 0.0292, 0.0280, 0.02976, 6164)
            save_json(sp, st); ex.set_price("SHELLUSDT", 0.0293)
            k = len(ex.calls); before = open(sp).read()
            r = run(live, ps["pid"], "preview", "--tp", "0.030763")
            pl = r["plan"]
            assert r["ok"] and pl["tp"] == 0.03076 and pl["r_mult"] == 1.3 and abs(pl["tp_pct"] - 5.34) < 0.01 and pl["sl_pct"] == -4.11, pl
            assert any("호가 단위" in w for w in pl["warnings"]) and pl["changes"] == {"tp": [0.02976, 0.03076]}
            assert not [c_ for c_ in ex.calls[k:] if c_[0] != "GET"] and open(sp).read() == before
            old_tp = ps["trade"]["tp_oid"]; n_sent = len(sent)
            r = run(live, ps["pid"], "set", "--tp", "0.03076", "--src", "botboard")
            st = load_state(live); t = st["proposals"][ps["pid"]]["trade"]
            assert r["ok"] and ex.orders[old_tp]["status"] == "CANCELED" and len(open_tp(ps["pid"])) == 1, r
            o = open_tp(ps["pid"])[0]
            assert o["price"] == "0.03076" and o["reduceOnly"] == "true" and o["timeInForce"] == "GTX" and float(o["origQty"]) == 6164
            assert t["tp_live"] == 0.03076 and st["proposals"][ps["pid"]]["tp"] == 0.02976 and t["status"] == "protected"
            assert t["edits"][-1]["src"] == "botboard" and t["edits"][-1]["old"] == {"tp": 0.02976} and "KST" in t["edits"][-1]["kst"]
            assert len(sent) == n_sent + 1 and "익절 0.02976→0.03076" in sent[-1]
            jr = [x for x in csv.DictReader(open(journal_path(live), encoding="utf-8-sig")) if x["pid"] == ps["pid"]][0]
            assert jr["manual_edit"] == "1" and jr["take_profit_live"] == "0.03076" and jr["take_profit"] == "0.02976" and "0.03076" in jr["edit_log"]
            # warning below 1.3R
            assert any("1.3R 미만" in w for w in run(live, ps["pid"], "preview", "--tp", "0.0300")["plan"]["warnings"])
            # (b) stop: NEW placed first, old cancelled -> exactly one stop at the new trigger
            old_sl = t["sl"]["id"]; k = len(ex.calls)
            assert run(live, ps["pid"], "set", "--sl", "0.0285")["ok"]
            kinds = [(m_, p_) for m_, p_, _ in ex.calls[k:]]
            assert kinds.index(("POST", "/fapi/v1/algoOrder")) < kinds.index(("DELETE", "/fapi/v1/algoOrder"))
            assert ex.algos[old_sl]["algoStatus"] == "CANCELED" and len(open_sl(ps["pid"])) == 1 and open_sl(ps["pid"])[0]["triggerPrice"] == "0.02850"
            assert not any(p_ in ("/fapi/v1/leverage", "/fapi/v1/marginType") for _, p_ in kinds)
            # (c) validation: long only, typo band, nothing touched
            assert "손절가" in nochange(live, ps["pid"], "set", "--sl", "0.0294")
            assert "익절가" in nochange(live, ps["pid"], "set", "--tp", "0.0290")
            assert "너무 달라요" in nochange(live, ps["pid"], "set", "--tp", "0.3")
            nochange(live, ps["pid"], "set"); nochange(live, ps["pid"], "cancel-entry"); nochange(live, "NOPE", "set", "--tp", "1")
            nochange(live, ps["pid"], "bogus")
            # (d) order_sync clean -> ok; app edits TP price / adds own order -> flagged
            st = load_state(live); s_ = order_sync(live, st, force=True)
            assert s_["trades"][ps["pid"]]["ok"] is True, s_
            ex.orders[open_tp(ps["pid"])[0]["orderId"]]["price"] = "0.03100"
            ex._new(symbol="SHELLUSDT", side="SELL", type="LIMIT", price="0.0320", origQty="100", clientOrderId="web_abc", timeInForce="GTC", reduceOnly="true")
            s_ = order_sync(live, st, force=True)["trades"][ps["pid"]]
            assert s_["ok"] is False and any("익절가가 달라요" in x for x in s_["issues"]) and any("모르는 주문 1건" in x for x in s_["issues"]), s_
            assert json.load(open(os.path.join(tmp, SYNC_FILE)))["trades"][ps["pid"]]["ok"] is False
            for o in list(ex.orders.values()):
                if o["clientOrderId"] == "web_abc":
                    o["status"] = "CANCELED"
            r = run(live, ps["pid"], "set", "--tp", "0.03076")          # same value -> re-place: undoes the app edit
            assert r["ok"] and "다시 걸었어요" in r["message"] and len(open_tp(ps["pid"])) == 1 and open_tp(ps["pid"])[0]["price"] == "0.03076"
            assert order_sync(live, load_state(live), force=True)["trades"][ps["pid"]]["ok"]
            assert run(live, ps["pid"], "set", "--tp", "0.03080")["ok"] and order_sync(live, load_state(live), force=True)["trades"][ps["pid"]]["ok"]
            # (e) cancel-tp / cancel-sl: gone on the exchange, tick does NOT put them back; set re-enables
            assert run(live, ps["pid"], "cancel-tp")["ok"] and not open_tp(ps["pid"])
            st = load_state(live); n_post = len([1 for c_ in ex.calls if c_[0] == "POST"]); follow_all(live, st); save_json(sp, st)
            assert not open_tp(ps["pid"]) and len([1 for c_ in ex.calls if c_[0] == "POST"]) == n_post and st["proposals"][ps["pid"]]["trade"]["status"] == "protected"
            r = run(live, ps["pid"], "cancel-sl"); assert r["ok"] and "손절 없음" in r["message"] and not open_sl(ps["pid"])
            st = load_state(live); follow_all(live, st); save_json(sp, st); assert not open_sl(ps["pid"]) and not open_tp(ps["pid"])
            assert "꺼져" in nochange(live, ps["pid"], "cancel-tp")
            assert run(live, ps["pid"], "set", "--sl", "0.0281", "--tp", "0.0310")["ok"] and len(open_sl(ps["pid"])) == 1 and len(open_tp(ps["pid"])) == 1
            t = load_state(live)["proposals"][ps["pid"]]["trade"]; assert not t.get("tp_off") and not t.get("sl_off") and len(t["edits"]) == 7
            # (f) stop already fired -> refused, tick books it as stop
            ex.set_price("SHELLUSDT", 0.0280)
            assert "발동" in run(live, ps["pid"], "set", "--tp", "0.0305")["message"]
            st = load_state(live); follow_all(live, st); assert st["proposals"][ps["pid"]]["trade"]["status"] == "closed"
            assert st["proposals"][ps["pid"]]["trade"]["exit_reason"] == "stop" and not open_tp(ps["pid"]); save_json(sp, st)
            # (g) pending entry: new levels stored, used when it fills; cancel-entry cancels (no sell)
            pe = mk("A2611150909ARB", "ARB", 1.0, 0.95, 1.03, 180.0, fill=False); save_json(sp, st); ex.set_price("ARBUSDT", 1.01)
            r = run(live, pe["pid"], "set", "--tp", "1.065", "--sl", "0.955")
            assert r["ok"] and "체결되면" in r["message"] and not [c_ for c_ in ex.calls if c_[0] == "POST" and c_[2].get("price") == "1.0650"]
            assert "진입가" in nochange(live, pe["pid"], "set", "--sl", "1.0") and "같아요" in nochange(live, pe["pid"], "set", "--tp", "1.065")
            st = load_state(live); ex.set_price("ARBUSDT", 1.0); follow_all(live, st); save_json(sp, st)
            assert st["proposals"][pe["pid"]]["trade"]["status"] == "protected" and open_tp(pe["pid"])[0]["price"] == "1.0650"
            assert open_sl(pe["pid"])[0]["triggerPrice"] == "0.9550"
            assert "종료" in nochange(live, pe["pid"], "cancel-entry")
            pc = mk("A2611151600OP", "OP", 2.0, 1.9, 2.2, 10.0, fill=False); save_json(sp, st)
            assert run(live, pc["pid"], "cancel-entry")["ok"]
            tc = load_state(live)["proposals"][pc["pid"]]["trade"]
            assert tc["status"] == "cancelled" and ex.orders[tc["buy_order_id"]]["status"] == "CANCELED" and tc["edits"][0]["action"] == "cancel-entry"
            # (h) TP partially filled before the edit -> only the rest is re-offered
            ex.set_price("ARBUSDT", 1.0); st = load_state(live)
            tpo = ex.orders[st["proposals"][pe["pid"]]["trade"]["tp_oid"]]; ex._fill(tpo, 80.0, 1.065, True)
            assert run(live, pe["pid"], "set", "--tp", "1.07")["ok"]
            assert abs(float(open_tp(pe["pid"])[0]["origQty"]) - 100.0) < 1e-9 and load_state(live)["proposals"][pe["pid"]]["trade"]["tp_done_qty"] == 80.0
            # (h2) exchange error while placing the new TP -> JSON refusal, old TP already cancelled -> unprotected, tick re-places it
            real = g["signed"]
            def flaky(cfg, method, path, params=None, base=None):
                if method == "POST" and path == "/fapi/v1/order" and (params or {}).get("reduceOnly") == "true" and (params or {}).get("type") == "LIMIT":
                    raise RuntimeError("network down")
                return real(cfg, method, path, params, base)
            g["signed"] = flaky
            r = run(live, pe["pid"], "set", "--tp", "1.075")
            g["signed"] = real
            te = load_state(live)["proposals"][pe["pid"]]["trade"]
            assert not r["ok"] and "거래소 오류" in r["message"] and te["status"] == "unprotected" and not open_tp(pe["pid"]) and te.get("tp_live") == 1.07
            st = load_state(live); follow_all(live, st); save_json(sp, st)
            assert len(open_tp(pe["pid"])) == 1 and open_tp(pe["pid"])[0]["price"] == "1.0700" and len(open_sl(pe["pid"])) == 1
            # (i) lock held -> refused, nothing changed
            g["CLOSE_LOCK_WAIT"] = 0
            with Lock(0) as held:
                assert held and "잠금" in nochange(live, pe["pid"], "set", "--tp", "1.08")
            g["CLOSE_LOCK_WAIT"] = saved["CLOSE_LOCK_WAIT"]
            # (j) dry: no signed calls; simulate uses the edited levels
            g["signed"] = boom
            sd = new_state(); st = sd
            pdry = mk("S2611150900INJ", "INJ", 20.0, 19.0, 22.0, 9.0, mode="dry"); save_json(state_path(dry), sd); ex.px["INJUSDT"] = 20.5
            assert run(dry, pdry["pid"], "set", "--tp", "21.0")["ok"] and run(dry, pdry["pid"], "cancel-sl")["ok"]
            sd = load_state(dry); td = sd["proposals"][pdry["pid"]]["trade"]
            assert td["tp_live"] == 21.0 and td["sl_off"] and cur_sl(sd["proposals"][pdry["pid"]]) is None
            H0 = td["placed_ms"]
            g["candles_since"] = lambda cfg, sym, s: [[H0, 20.0, 20.1, 18.0, 20.0, 0, H0 + 299_999], [H0 + 300_000, 20.0, 21.2, 20.0, 21.0, 0, H0 + 599_999]]
            assert "익절" in (dry_follow(dry, sd, sd["proposals"][pdry["pid"]]) or "") and td["exit_px"] == 21.0
            blob = "".join(sent) + open(sp).read() + open(journal_path(live), encoding="utf-8-sig").read()
            for sec in ("K" * 20, "S" * 20, "BBB_scalpf_token"):
                assert sec not in blob
    finally:
        g.update(saved)

def _selftest_guards():
    """(1.7 / 1.7.1) daily loss guard, BTC crash guard (latch + rebound release), feed-miss streak + fallback_buttons, real fill reconciliation."""
    import tempfile
    g = globals()
    names = ("HERE", "now_kst", "tg_call", "signed", "http", "price", "sym_filters", "klines", "log", "run_screener_slot",
             "REAL_SLEEP", "funding_rate")
    saved = {k: g[k] for k in names}
    clock = {"t": datetime(2026, 12, 3, 19, 0, 10, tzinfo=KST)}
    sent, logs, scr = [], [], []
    def fake_tg(cfg, method, params, timeout=20):
        if method == "sendMessage":
            sent.append(params["text"]); return {"ok": True, "result": {"message_id": len(sent)}}
        return {"ok": True, "result": {}}
    def boom(*a, **k):
        raise AssertionError("must not call the signed API / network here")
    H = 3_600_000
    kl = {"closes": [100.0] * 30, "bars": None, "n": 0}
    def _bars():
        if kl.get("bars") is not None:
            return kl["bars"]
        return [(x, x, x, x) for x in (kl.get("closes") or [100.0] * 30)]
    def fake_klines(cfg, sym, iv, limit=120, start=None):
        assert sym == "BTCUSDT" and iv == "1h"
        kl["n"] += 1; rows = _bars()[-limit:]; t0 = now_ms() - len(rows) * H
        out = []
        for i, b in enumerate(rows):
            o, h, lo, c = b if isinstance(b, (tuple, list)) else (b, b, b, b)
            out.append((t0 + i * H, o, h, lo, c, 0.0, t0 + (i + 1) * H - 1))
        return out
    def set_closes(xs):
        kl["closes"] = list(xs); kl["bars"] = None; st.get("guard", {}).pop("btc", None)
    def set_bars(xs):
        kl["bars"] = list(xs); kl["closes"] = None; st.get("guard", {}).pop("btc", None)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            g.update(HERE=tmp, now_kst=lambda: clock["t"], tg_call=fake_tg, signed=boom, http=boom, klines=fake_klines,
                     price=lambda cfg, sym: 1.0, sym_filters=lambda cfg, sym: _flt(sym), log=lambda m: logs.append(m),
                     run_screener_slot=lambda cfg, st, slot: scr.append(slot) or [], REAL_SLEEP=0, funding_rate=lambda cfg, sym: 0.0)
            cfg = validate_cfg(dict(DEFAULT_CFG, other_bot_dirs=[], telegram_token="999:GRD_guard_token_xxxxxxxxxxxxxxxx", telegram_chat_id="1",
                                    per_trade_usdt=250.0, daily_budget_usdt=5000.0, total_cap_usdt=5000.0, max_open_trades=6))
            # config validation
            for bad in ({"daily_loss_limit_usdt": 0}, {"btc_guard_24h_pct": 5}, {"btc_guard_1h_pct": "x"}, {"btc_guard_lookback_h": 0},
                        {"btc_guard": "yes"}, {"fallback_buttons": 1}, {"btc_guard_rebound_pct": 0}, {"btc_guard_green_n": 0},
                        {"btc_guard_nolow_h": 0}, {"btc_guard_max_h": -1}):
                try:
                    validate_cfg(dict(DEFAULT_CFG, **bad)); raise AssertionError(f"accepted {bad}")
                except SystemExit:
                    pass
            assert DEFAULT_CFG["daily_loss_limit_usdt"] == 40.0 and DEFAULT_CFG["btc_guard"] and DEFAULT_CFG["fallback_buttons"]
            assert DEFAULT_CFG["btc_guard_rebound_pct"] == 3.0 and DEFAULT_CFG["btc_guard_nolow_h"] == 2
            assert DEFAULT_CFG["btc_guard_green_n"] == 2 and DEFAULT_CFG["btc_guard_max_h"] == 48
            now = now_ms(); today9 = int(datetime(2026, 12, 3, 9, 0, tzinfo=KST).timestamp() * 1000)
            def prop(pid, coin, created, trade=None):
                return {"pid": pid, "src": "assistant", "coin": coin, "symbol": coin + "USDT", "created_ms": created, "price": 1.0,
                        "entry": 1.0, "stop": 0.96, "tp": 1.05, "valid_ms": created + 7 * H, "usdt": 250.0, "reason": "", "metrics": {},
                        "msg_id": None, "decision": "buy" if trade else None, "decision_ms": created if trade else None, "trade": trade, "hypo": None}
            st = new_state()
            # yesterday's loss does not count; today's -$25 + -$16 = -$41 <= -$40
            for pid, ex_ms, pnl in (("A1", today9 - 20 * H, -30.0), ("A2", today9 + H, -25.0), ("A3", today9 + 2 * H, -16.0)):
                st["proposals"][pid] = prop(pid, "C" + pid, ex_ms - H, {"status": "closed", "mode": "live", "exit_ms": ex_ms, "pnl_usdt": pnl,
                                                                     "filled_qty": 250.0, "fill_px": 1.0})
                st["order"].append(pid)
            assert today_realized(cfg, st) == -41.0
            # BTC flat -> only the loss guard
            gr = dict(guard_reasons(cfg, st)); assert set(gr) == {"loss"} and "-$40" in gr["loss"], gr
            p = prop("B1", "NEW", now); st["proposals"]["B1"] = p; st["order"].append("B1")
            r = on_buy(cfg, st, p); assert "안전장치" in r and p["decision"] is None and p["trade"] is None, r
            assert "주문 안 함 →" in r                 # auto path splits the reason on '→'
            r = on_buy(dict(cfg, daily_loss_guard=False), st, p); assert p["decision"] == "buy" and "모의" in r, r
            p.update(decision=None, decision_ms=None, trade=None)
            assert not guard_reasons(dict(cfg, daily_loss_limit_usdt=50.0), st)
            # guard_tick: one loss notice per KST day
            guard_tick(cfg, st); guard_tick(cfg, st)
            assert sum("하루 손실 한도 도달" in x for x in sent) == 1 and st["guard"]["loss_day"] == "2026-12-03"
            st["proposals"]["A3"]["trade"]["pnl_usdt"] = -1.0          # back above the limit
            # BTC crash trigger: 24h -9% -> latch, crash_low recorded, notice once, entries blocked
            crash = [100.0] * 5 + [100.0 - i * 0.375 for i in range(25)]   # last = 91.0, 24 bars back = 100 -> -9%
            set_closes(crash); n0 = kl["n"]
            gr = dict(guard_reasons(cfg, st)); assert set(gr) == {"btc"} and "24시간" in gr["btc"], gr
            assert on_buy(cfg, st, p).count("안전장치") == 1 and p["decision"] is None
            guard_reasons(cfg, st); assert kl["n"] == n0 + 1                       # cached
            guard_tick(cfg, st); guard_tick(cfg, st)
            assert sum("BTC 급락 가드 발동" in x for x in sent) == 1 and st["guard"]["btc_on"]
            assert abs(st["guard"]["crash_low"] - 91.0) < 1e-9 and st["guard"].get("crash_low_ms")
            # still falling: the newest candle prints a lower low after latch -> crash_low updates
            clock["t"] += timedelta(minutes=6)
            set_bars([(104, 104, 104, 104)] * 29 + [(91, 91, 88, 88)])   # 24h 88/104=-15.4%, last low after latch
            guard_tick(cfg, st)
            assert st["guard"]["btc_on"] and abs(st["guard"]["crash_low"] - 88.0) < 1e-9, st["guard"]
            # a +3% bounce with 2 green 1h candles still stays latched while the 24h trigger is on
            clock["t"] += timedelta(minutes=6)
            set_bars([(104, 104, 104, 104)] * 24 + [(91, 91, 88, 88), (88, 92, 88, 92), (92, 95, 92, 95)])  # 95/104=-8.65%
            n_sent = len(sent); guard_tick(cfg, st)
            assert st["guard"]["btc_on"] and abs(st["guard"]["crash_low"] - 88.0) < 1e-9 and len(sent) == n_sent
            # 1h -6% inside last 6 h (24h only -6%) still counts as trigger
            clock["t"] += timedelta(minutes=6)
            set_closes([100.0] * 27 + [100.0, 94.0, 94.0])  # 24h = 94/100=-6%, last-2 return -6%
            # latch already on; trigger reason should mention 1시간
            gr = dict(guard_reasons(cfg, st)); assert "1시간" in gr.get("btc", ""), gr
            # rebound WITHOUT green: trigger cleared, +3% from low, 2h no new low, but last 2 1h are dojis (not green)
            clock["t"] += timedelta(hours=2, minutes=6)
            rec = [(100, 100, 100, 100)] * 20 + [(88, 88, 88, 88)] * 7 + [(90.8, 90.8, 90.8, 90.8), (93, 93, 93, 93)]
            set_bars(rec); guard_tick(cfg, st)
            assert st["guard"]["btc_on"] and abs(st["guard"]["crash_low"] - 88.0) < 1e-9
            gr = dict(guard_reasons(cfg, st)); assert "되돌림 대기" in gr.get("btc", "") and "양봉" in gr.get("btc", ""), gr
            assert not any("되돌림 확인" in x for x in sent)
            # full rebound: last 2 closed 1h green, +3%, 2h no new low, trigger clear -> release
            clock["t"] += timedelta(minutes=6)
            rel = [(100, 100, 100, 100)] * 20 + [(88, 88, 88, 88)] * 7 + [(88, 91, 88, 91), (91, 94, 91, 94)]
            set_bars(rel); n_sent = len(sent); guard_tick(cfg, st)
            assert any("되돌림 확인, 진입 재개" in x and "저점 $88" in x for x in sent[n_sent:]), sent[n_sent:]
            assert not st["guard"]["btc_on"] and "crash_low" not in st["guard"]
            # restart persistence: latch again, save, reload, same crash_low
            clock["t"] += timedelta(minutes=6); set_closes(crash); guard_tick(cfg, st)
            assert st["guard"]["btc_on"] and abs(st["guard"]["crash_low"] - 91.0) < 1e-9
            save_json(state_path(cfg), st)
            st_r = load_state(cfg)
            assert st_r["guard"]["btc_on"] and abs(st_r["guard"]["crash_low"] - 91.0) < 1e-9 and st_r["guard"].get("crash_low_ms")
            st = st_r
            # 48h still latched (trigger on) -> one ask-user notice, no silent release
            clock["t"] += timedelta(hours=49); set_closes(crash); n_sent = len(sent)
            guard_tick(cfg, st); guard_tick(cfg, st)
            assert st["guard"]["btc_on"] and sum("시간째 유지" in x for x in sent[n_sent:]) == 1, sent[n_sent:]
            # stale quotes: stay latched, keep blocking, never release; 30분 미만은 캐시 사용
            clock["t"] += timedelta(minutes=6); set_closes(crash); guard_tick(cfg, st)
            g["klines"] = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down"))
            clock["t"] += timedelta(minutes=6); assert dict(guard_reasons(cfg, st)).get("btc")        # stale but < 30 min
            clock["t"] += timedelta(minutes=40)
            assert dict(guard_reasons(cfg, st)).get("btc")                                           # latched -> still blocked
            n_sent = len(sent); guard_tick(cfg, st); assert len(sent) == n_sent and st["guard"]["btc_on"]
            assert any("래치는 유지" in m for m in logs) and any("BTC 가드: 시세 조회 실패" in m for m in logs)
            g["klines"] = fake_klines
            assert not guard_reasons(dict(cfg, btc_guard=False), st)
            lines = guard_lines(cfg, st)
            assert len(lines) == 3 and "하루 손실 가드" in lines[0] and "BTC" in lines[1] and "저점" in lines[1] and "피드 미수신" in lines[2]
            assert "🛡" in status_text(cfg, st) and "저점" in status_text(cfg, st)
            # watchdog: feed missing -> '피드 미수신 N회차째', fallback buttons unless disabled / guarded
            st["guard"] = {}; kl["closes"] = [100.0] * 30
            save_json(state_path(cfg), st)
            clock["t"] = datetime(2026, 12, 3, 21, 45, 5, tzinfo=KST); del sent[:]
            cmd_watchdog(cfg)
            assert len(scr) == 1 and any("피드 미수신 1회차째" in x and "승인 버튼" in x for x in sent), sent
            clock["t"] = datetime(2026, 12, 4, 3, 45, 5, tzinfo=KST); del sent[:]
            cmd_watchdog(dict(cfg, fallback_buttons=False))
            assert len(scr) == 1 and any("피드 미수신 2회차째" in x and "fallback_buttons=false" in x and "SCALP_FEED" in x for x in sent), sent
            assert load_state(cfg)["feed_miss"] == 2
            # same slot again -> no second alert / count
            del sent[:]; cmd_watchdog(cfg); assert not sent and load_state(cfg)["feed_miss"] == 2
            # guard active -> no fallback buttons
            st2 = load_state(cfg); st2["proposals"]["A3"]["trade"].update(pnl_usdt=-30.0, exit_ms=int(datetime(2026, 12, 4, 8, 0, tzinfo=KST).timestamp() * 1000))
            st2["proposals"]["A2"]["trade"]["exit_ms"] = st2["proposals"]["A3"]["trade"]["exit_ms"]; save_json(state_path(cfg), st2)
            clock["t"] = datetime(2026, 12, 4, 9, 45, 5, tzinfo=KST); del sent[:]
            cmd_watchdog(cfg)
            assert len(scr) == 1 and any("피드 미수신 3회차째" in x and "안전장치" in x for x in sent), sent
            # a signed feed message resets the streak
            st3 = load_state(cfg); handle_feed_payload(cfg, st3, {"id": "f1", "type": "none", "iat": time.time()}); assert st3["feed_miss"] == 0
            # ---- real fill reconciliation
            live = dict(cfg, dry_run=False, api_key="K" * 64, api_secret="S" * 64)
            assert real_sync(cfg) is None                                    # dry run -> nothing
            T = int(datetime(2026, 12, 2, 10, 0, tzinfo=KST).timestamp() * 1000)
            stl = new_state()
            tr = {"status": "closed", "mode": "live", "placed_ms": T, "filled_ms": T + 60_000, "exit_ms": T + 3 * H, "exit_reason": "tp",
                  "buy_order_id": 501, "filled_qty": 250.0, "net_qty": 250.0, "fill_px": 1.0, "notional": 250.0, "pnl_usdt": 4.80,
                  "fees_usdt": 0.18, "funding_usdt": -0.02, "pnl_pct": 1.92, "entry_maker": True, "exit_px": 1.02}
            stl["proposals"]["R1"] = prop("R1", "AAA", T - 60_000, tr); stl["order"].append("R1")
            stl["proposals"]["R2"] = prop("R2", "BBB", T, {"status": "cancelled", "mode": "live", "exit_reason": "expired"}); stl["order"].append("R2")
            stl["proposals"]["R3"] = prop("R3", "CCC", T, {"status": "protected", "mode": "live", "filled_qty": 100.0, "fill_px": 2.5,
                                                       "filled_ms": T + 5 * 60_000, "notional": 250.0}); stl["order"].append("R3")
            stl["proposals"]["R4"] = prop("R4", "DDD", T, {"status": "closed", "mode": "dry", "exit_ms": T + H, "pnl_usdt": 1.0}); stl["order"].append("R4")
            calls = {"t": 0, "f": 0}
            def fake_trades(cfg, sym, a, b=None):
                calls["t"] += 1; assert sym == "AAAUSDT" and a <= T + 60_000 and b >= T + 3 * H
                return [{"side": "BUY", "orderId": 501, "qty": "150", "price": "1.0", "quoteQty": "150", "commission": "0.03", "commissionAsset": "USDT", "maker": True, "time": T + 60_000},
                        {"side": "BUY", "orderId": 501, "qty": "100", "price": "1.001", "quoteQty": "100.1", "commission": "0.02002", "commissionAsset": "USDT", "maker": True, "time": T + 61_000},
                        {"side": "BUY", "orderId": 999, "qty": "5", "price": "1.0", "quoteQty": "5", "commission": "0", "commissionAsset": "USDT", "maker": True, "time": T + 62_000},
                        {"side": "SELL", "orderId": 777, "qty": "250", "price": "1.02", "quoteQty": "255", "commission": "0.051", "commissionAsset": "USDT",
                         "realizedPnl": "4.9", "maker": True, "time": T + 3 * H}]
            def fake_fund(cfg, sym, a, b=None):
                calls["f"] += 1; return -0.02
            r = real_sync(live, st=stl, force=True, trades_fn=fake_trades, funding_fn=fake_fund)
            assert r == {"fetched": 1, "cached": 0, "records": 3, "pending": 0}, r
            rows = list(csv.DictReader(open(real_paths(live)[0], encoding="utf-8-sig")))
            by = {x["pid"]: x for x in rows}
            assert set(by) == {"R1", "R2", "R3"} and list(rows[0].keys()) == REAL_COLS
            a = by["R1"]
            assert a["status"] == "closed" and a["exit_reason"] == "tp" and a["data_src"] == "fills" and a["n_buy_fills"] == "2" and a["n_sell_fills"] == "1"
            assert abs(float(a["entry_px"]) - 250.1 / 250) < 1e-9 and abs(float(a["entry_slip_pct"]) - 0.04) < 1e-6, a
            assert abs(float(a["fees_usdt"]) - 0.10102) < 1e-9 and abs(float(a["gross_usdt"]) - 4.9) < 1e-9
            assert abs(float(a["net_usdt"]) - round(4.9 - 0.10102 - 0.02, 4)) < 1e-9 and abs(float(a["diff_usdt"]) - round(4.9 - 0.10102 - 0.02 - 4.80, 4)) < 1e-9
            assert abs(float(a["net_pct"]) - round((4.9 - 0.10102 - 0.02) / 250.1 * 100, 2)) < 1e-9
            assert by["R2"]["status"] == "unfilled" and by["R3"]["status"] == "open" and by["R3"]["data_src"] == "bot"
            # incremental: second sync does not re-read the closed trade; not due -> skipped
            assert real_sync(live, st=stl, trades_fn=fake_trades, funding_fn=fake_fund) is None
            r = real_sync(live, st=stl, force=True, trades_fn=fake_trades, funding_fn=fake_fund)
            assert r["fetched"] == 0 and r["cached"] == 1 and calls == {"t": 1, "f": 1}
            r = real_sync(live, st=stl, force=True, refetch=True, trades_fn=fake_trades, funding_fn=fake_fund); assert r["fetched"] == 1
            # per-batch cap -> pending, bot booking until fetched
            r = real_sync(live, st=stl, force=True, refetch=True, limit=0, trades_fn=fake_trades, funding_fn=fake_fund)
            assert r["pending"] == 1 and r["fetched"] == 0
            # no fills visible -> bot booking fallback; fetch errors never escape
            def no_trades(cfg, sym, a, b=None):
                return []
            os.remove(real_paths(live)[1])
            r = real_sync(live, st=stl, force=True, trades_fn=no_trades, funding_fn=fake_fund)
            a = {x["pid"]: x for x in csv.DictReader(open(real_paths(live)[0], encoding="utf-8-sig"))}["R1"]
            assert a["data_src"] == "bot" and float(a["net_usdt"]) == 4.8 and a["exit_reason"] == "tp"
            def bad_trades(cfg, sym, a, b=None):
                raise RuntimeError("HTTP 429")
            r = real_sync(live, st=stl, force=True, refetch=True, trades_fn=bad_trades, funding_fn=fake_fund); assert r["fetched"] == 1
            assert any("실전 대조 실패 R1" in m for m in logs)
            assert real_sync(dict(live, real_fills=False), st=stl, force=True) is None
            assert "K" * 20 not in open(real_paths(live)[0], encoding="utf-8-sig").read()
    finally:
        g.update(saved)

def tg_sent_has(tg, s):
    return any(s in m["text"] for m in tg["sent"])

def main():
    a = sys.argv[1:] or ["help"]
    c = a[0]
    if c == "selftest":
        return cmd_selftest()
    if c in ("help", "-h", "--help"):
        return print(__doc__)
    if c == "import-c4":
        return cmd_import_c4(a[1:])
    if c == "set-token":
        return cmd_set_token()
    if c == "set-keys":
        return cmd_set_keys()
    if c == "set-feed":
        return cmd_set_feed(a[1:])
    cfg = load_cfg()
    try:
        if c == "run": cmd_run(cfg, a[1:])
        elif c == "watchdog": cmd_watchdog(cfg)
        elif c in ("tick", "poll"): cmd_tick(cfg)
        elif c == "scan": cmd_scan(cfg)
        elif c == "shadow-eval": cmd_shadow_eval(cfg, a[1:])
        elif c == "check": cmd_check(cfg)
        elif c == "prepare": cmd_prepare(cfg)
        elif c == "status": cmd_status(cfg)
        elif c == "reclassify": cmd_reclassify(cfg, a[1:])
        elif c == "snapshot": cmd_snapshot(cfg)
        elif c == "balance-json": cmd_balance_json(cfg)
        elif c == "income": cmd_income(cfg, a[1:])
        elif c == "repair-journal": cmd_repair_journal(cfg, a[1:])
        elif c == "guards": cmd_guards(cfg)
        elif c == "real-sync": cmd_real_sync(cfg, a[1:])
        elif c == "journal":
            st = load_state(cfg); write_journal(cfg, st); print("저장:", journal_path(cfg))
        elif c == "close": print(cmd_close(cfg, a[1:]))
        elif c == "order": cmd_order(cfg, a[1:])
        elif c == "order-sync":
            st = load_state(cfg); print(json.dumps(order_sync(cfg, st, force=True), ensure_ascii=False, indent=1, default=str))
        elif c == "stop":
            with Lock(60):
                st = load_state(cfg); print(do_stop(cfg, st, "cli")); save_json(state_path(cfg), st)
        elif c == "resume": set_kill(False, "cli")
        elif c == "auto":
            sub = (a[1].lower() if len(a) > 1 else "")
            if sub in ("on", "off"):
                print(set_auto(cfg, sub == "on", "cli"))
            elif sub in ("", "status"):
                print(auto_line(cfg))
            else:
                print("사용법: auto [on|off]")
        elif c == "tgtest": cmd_tgtest(cfg)
        else: print(__doc__)
    except SystemExit:
        raise
    except Exception as e:
        log(f"오류 ({c}): {e}")
        if c not in ("tick", "poll", "shadow-eval", "order", "order-sync", "guards", "real-sync"):
            tg_try(cfg, "sendMessage", {"chat_id": cfg["telegram_chat_id"], "text": f"[{NAME}] 오류 ({c}): {str(e)[:500]}"})
        sys.exit(1)

if __name__ == "__main__":
    main()
