#!/usr/bin/env python3
"""S7봇 선물 (s7bot_futures): daily "volume-surge big green candle breakout" swing on Binance USDT-M perpetual futures.
LONG ONLY, one-way position mode, ISOLATED margin, leverage 1 (default) or 2 (hard cap). Fully automatic like the spot S7.

Rules (identical to the spot S7 / swing2/rules_swing.md, computed on futures daily candles):
  Entry  (daily candle closed at 09:00 KST): green candle, body >= 0.6 x range, quote volume >= 2.0 x avg of previous 20 days,
         close > highest close of the previous 20 days -> buy at the next open (this run).
  Exit   : a daily close below the signal candle's low, or 10 days after the signal candle -> sell at the next open.
  Extra  (futures only): exchange-side disaster STOP_MARKET (reduceOnly) at signal_low - disaster_stop_pct, placed right after
         the fill so the position is protected even if the server dies; entry skipped when funding rate > max_funding_rate.
  Orders : post-only LIMIT (GTX, maker fee) at the best bid/ask, re-quoted maker_attempts times, then MARKET for the rest.

Commands (run from this folder):
  python3 s7bot_futures.py run            cron 09:15 (retry 09:45 KST): plan + trade (dry-run by default)
  python3 s7bot_futures.py tick           cron every 5 min: Telegram /s7fstop /s7fresume /s7fstatus + disaster-stop follow-up
  python3 s7bot_futures.py check          connectivity, key permissions, account mode, positions vs state
  python3 s7bot_futures.py prepare        ONE-TIME: one-way mode, single-asset mode, ISOLATED + leverage for every coin
  python3 s7bot_futures.py signal         build today's plan only (no orders)
  python3 s7bot_futures.py income [days] [--no-sync] [--backfill N]  (1.1) funding + commission + realized P&L, daily/weekly
  python3 s7bot_futures.py status         sleeves / open positions / funding / last plan
  python3 s7bot_futures.py repair-journal [COIN] [--all] [--apply]  (1.2) re-book exits recorded as price 0 / -100% from
                                         userTrades / income records; preview by default, --apply backs up the state first
  python3 s7bot_futures.py close COIN     (1.3) close ONE open position now (봇보드 종료 버튼도 이 명령을 써요): same lock as
                                         run/tick, cancels the disaster stop, MARKET reduceOnly for the bot's own qty only, books
                                         the P&L from fills (closing / income retry like other exits), never changes leverage
  python3 s7bot_futures.py stop | resume  kill switch on/off
  python3 s7bot_futures.py import-c4      copy telegram_token / telegram_chat_id from ~/c4bot/config.json (never printed)
  python3 s7bot_futures.py set-keys       enter the futures-only Binance API key/secret (hidden input, saved to .env)
  python3 s7bot_futures.py tgtest         send one Telegram test message
  python3 s7bot_futures.py selftest       offline tests with a fake futures exchange (no network)
Standard library only. Python 3.8+.
"""
import csv, fcntl, getpass, hashlib, hmac, io, json, math, os, sys, time, urllib.error, urllib.parse, urllib.request
from datetime import datetime, timezone, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
KST = timezone(timedelta(hours=9))
DAY_MS = 86_400_000
HOUR_MS = 3_600_000
VERSION = "1.3-futures-manualclose"
NAME = "S7봇F"
BOT_ID = "s7bot_futures"
ENV_PREFIX = "S7F_"
SECRET_KEYS = ("api_key", "api_secret", "telegram_token", "telegram_chat_id")
ALLOWED_LEVERAGE = (1, 2)            # hard cap 2x: anything else -> refuse to start
SHORTS_ENABLED = False               # code paths take a direction, but only longs are allowed for now
SLEEP = time.sleep                   # patched in selftest

DEFAULT_CFG = {
    "dry_run": True,
    "testnet": False,
    "approval_mode": "auto",
    "enabled": True,
    "leverage": 1,
    "allow_short": False,
    "capital_usdt": 100.0,
    "coins": ["BTC", "ETH", "SOL", "XRP", "BNB", "NEAR"],
    "body_ratio": 0.6,
    "vol_mult": 2.0,
    "lookback_days": 20,
    "hold_days": 10,
    "max_order_usdt": 40.0,
    "budget_cap_usdt": 150.0,
    "buy_buffer": 0.995,
    "execute_deadline_kst": "12:00",
    "max_signal_age_hours": 3,
    "max_funding_rate": 0.0005,
    "disaster_stop_pct": 5.0,
    "stop_working_type": "CONTRACT_PRICE",
    "stop_price_protect": False,
    "maker_attempts": 2,
    "maker_wait_sec": 60,
    "recv_window": 5000,
    "client_order_prefix": "s7f_",
    "telegram_shared_with_c4": True,
    "other_bot_dirs": ["~/c4bot", "~/s7bot", "~/scalpbot", "~/scalpbot_futures"],
    "api_key": "",
    "api_secret": "",
    "telegram_token": "",
    "telegram_chat_id": "",
    "trade_base": "https://fapi.binance.com",
    "dry_fee": 0.0005,
    "dry_slippage": 0.0005,
}

# ---------------------------------------------------------------- utils
def now_kst():
    return datetime.now(KST)

def now_ms():
    return int(now_kst().timestamp() * 1000)

def stop_file():
    return os.path.join(HERE, "STOP")

def kill_switch_on(cfg):
    return (not cfg.get("enabled", True)) or os.path.exists(stop_file())

def log(msg):
    line = f"[{now_kst():%Y-%m-%d %H:%M:%S} KST] {msg}"
    print(line, flush=True)
    os.makedirs(os.path.join(HERE, "logs"), exist_ok=True)
    p = os.path.join(HERE, "logs", "s7bot_futures.log")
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
    """Refuse to start on anything outside the hard limits."""
    lev = cfg.get("leverage", 1)
    if isinstance(lev, bool) or not isinstance(lev, (int, float)) or float(lev) != int(lev) or int(lev) not in ALLOWED_LEVERAGE:
        sys.exit(f'leverage 는 1 또는 2 만 돼요 (지금 값: {lev!r}). 2배를 넘는 설정은 시작 자체를 거부해요.')
    cfg["leverage"] = int(lev)
    if cfg.get("allow_short") or SHORTS_ENABLED:
        sys.exit("숏(공매도)은 아직 꺼져 있어요. allow_short 는 false 로 두세요.")
    if cfg["approval_mode"] != "auto":
        sys.exit('S7봇F는 approval_mode "auto" 만 지원해요.')
    if not 0 < float(cfg["disaster_stop_pct"]) <= 30:
        sys.exit("disaster_stop_pct 는 0~30 사이여야 해요.")
    return cfg

def load_cfg():
    p = os.path.join(HERE, "config.json")
    if not os.path.exists(p):
        sys.exit("config.json 이 없어요. config.example.json 을 복사해서 만드세요: cp config.example.json config.json")
    cfg = dict(DEFAULT_CFG)
    cfg.update(load_json(p, {}))
    load_dotenv()
    for k in SECRET_KEYS:
        v = os.environ.get(ENV_PREFIX + k.upper())
        if v:
            cfg[k] = v
    return validate_cfg(cfg)

def state_path(cfg):
    # dry -> state_dry.json, real orders on testnet -> state_testnet.json, real orders on the live exchange -> state.json
    return os.path.join(HERE, "state_dry.json" if cfg["dry_run"] else "state_testnet.json" if cfg.get("testnet") else "state.json")

def plans_dir():
    d = os.path.join(HERE, "plans")
    os.makedirs(d, exist_ok=True)
    return d

def floor_step(x, step):
    if step <= 0:
        return x
    return round(math.floor(x / step + 1e-9) * step, 12)

def fmt_num(x, step):
    if step <= 0:
        return f"{x:.8f}".rstrip("0").rstrip(".")
    dec = max(0, -int(math.floor(math.log10(step) + 1e-9)))
    return f"{x:.{dec}f}"

def day_str(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%d")

def sym_of(coin):
    return coin + "USDT"

def fp(k):
    return hashlib.sha256(str(k).encode()).hexdigest()[:12] if k else ""

class Lock:
    """Exclusive file lock so run/tick never write the state file at the same time."""
    def __init__(self, wait):
        self.wait = wait; self.f = None
    def __enter__(self):
        self.f = open(os.path.join(HERE, ".lock"), "w")
        t0 = time.time()
        while True:
            try:
                fcntl.flock(self.f, fcntl.LOCK_EX | fcntl.LOCK_NB); return True
            except BlockingIOError:
                if time.time() - t0 >= self.wait:
                    return False
                time.sleep(1)
    def __exit__(self, *a):
        try:
            fcntl.flock(self.f, fcntl.LOCK_UN); self.f.close()
        except Exception:
            pass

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
        if s in ("NEW", "TRIGGERING", ""):
            return "open", None
        if s in ("TRIGGERED", "FINISHED"):
            return "triggered", aid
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

def income_keep(cfg):
    syms = {sym_of(c) for c in cfg.get("coins") or []}
    return lambda s: s in syms

def cmd_income(cfg, args):
    """income [days] [--no-sync] [--backfill N]: sync this bot's coins from the income history (own key) and print totals."""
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
            r = income_sync(cfg, force=True, backfill_days=bf, keep=income_keep(cfg), raise_errors=True)
            print("동기화: " + (f"새 기록 {r['added']}건 (스윙 코인만, {_inc_iso(r['start_ms'])[:16].replace('T', ' ')} KST 부터)"
                               if r else "건너뜀 (API 키 없음/테스트넷)"))
        except Exception as e:
            print(f"❌ 동기화 실패: {type(e).__name__}: {str(e)[:200]} (저장된 기록으로 계산해요)")
    keep = income_keep(cfg)
    rows = [r for r in read_income() if keep(r.get("symbol") or "")]
    print(income_report(rows, lambda r: "s7f", days=days, weeks=max(4, (days + 6) // 7), owners=["s7f"],
                        sync=load_json(income_paths()[1], None)))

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

# ================================================================ telegram (same as spot S7: shared c4 bot, no offset)
def tg_enabled(cfg):
    return bool(cfg.get("telegram_token")) and bool(str(cfg.get("telegram_chat_id", "")))

def tg_call(cfg, method, params):
    url = f"https://api.telegram.org/bot{cfg['telegram_token']}/{method}"
    data = urllib.parse.urlencode(params).encode()
    req = urllib.request.Request(url, data=data, method="POST")
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode())

def tg_send(cfg, text):
    if not tg_enabled(cfg):
        return
    try:
        tg_call(cfg, "sendMessage", {"chat_id": cfg["telegram_chat_id"], "text": text[:4000]})
    except Exception as e:
        log(f"텔레그램 전송 실패: {type(e).__name__}")  # never log the URL (it contains the token)

def tg_updates(cfg, last_id):
    params = {"timeout": 0, "allowed_updates": json.dumps(["message"])}
    if not cfg.get("telegram_shared_with_c4", True):
        params["offset"] = last_id + 1
    r = tg_call(cfg, "getUpdates", params)
    return [u for u in r.get("result", []) if u["update_id"] > last_id]

# ================================================================ market logic (futures daily candles)
def daily_closed(cfg, coin, limit=60):
    """Closed daily candles: (open_time, open, high, low, close, quote_volume)."""
    rows = pub(cfg, "/fapi/v1/klines", {"symbol": sym_of(coin), "interval": "1d", "limit": limit})
    n = now_ms()
    rows = [r for r in rows if int(r[6]) < n]
    return [(int(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[7])) for r in rows]

def s7_entry(rows, body=0.6, vm=2.0, look=20):
    """S7 entry on the LAST row. Returns (ok, info) or (None, reason) if not enough data."""
    if len(rows) < look + 1:
        return None, f"데이터 부족 ({len(rows)}개)"
    t, o, h, l, c, qv = rows[-1]
    prev = rows[-1 - look:-1]
    avg_qv = sum(r[5] for r in prev) / look
    hi_close = max(r[4] for r in prev)
    rng = h - l
    green = c > o
    big = rng > 0 and (c - o) >= body * rng
    volok = qv >= vm * avg_qv
    brk = c > hi_close
    info = {"green": green, "body_pct": round((c - o) / rng * 100, 1) if rng > 0 else 0.0,
            "vol_x": round(qv / avg_qv, 2) if avg_qv > 0 else 0.0, "close": c, "hi20": hi_close, "low": l}
    return bool(green and big and volok and brk), info

def s7_exit(rows, pos, hold=10):
    last_t = rows[-1][0]
    after = [r for r in rows if r[0] > pos["signal_t"]]
    broke = [r for r in after if r[4] < pos["signal_low"]]
    days = (last_t - pos["signal_t"]) // DAY_MS
    if broke:
        return True, f"종가 {broke[0][4]:g} < 신호봉 저가 {pos['signal_low']:g}"
    if days >= hold:
        return True, f"보유 {days}일 (최대 {hold}일)"
    return False, f"보유 {days}일째, 신호봉 저가 {pos['signal_low']:g} 유지"

def symbol_filters(cfg, coins):
    return {c: sym_filters(cfg, sym_of(c)) for c in coins}

def liq_estimate(entry, lev, mmr=0.005):
    """Isolated long liquidation price, rough (ignores fees / tiered maintenance): entry x (1 - 1/lev + mmr)."""
    return 0.0 if lev <= 1 else entry * (1 - 1 / lev + mmr)

# ================================================================ state
def init_state(cfg):
    st = load_json(state_path(cfg), None)
    if st:
        st.setdefault("funding_total", 0.0); st.setdefault("fees_total", 0.0)
        return st
    coins = list(cfg["coins"])
    per = cfg["capital_usdt"] / len(coins)
    st = {"created": now_kst().isoformat(), "dry_run": cfg["dry_run"], "testnet": bool(cfg.get("testnet")), "market": "usdtm_futures",
          "coins": coins, "sleeves": {c: {"cash": round(per, 6), "qty": 0.0, "pos": None} for c in coins},
          "tg_last_id": 0, "history": [], "funding_total": 0.0, "fees_total": 0.0}
    save_json(state_path(cfg), st)
    log(f"새 상태 파일 생성: {os.path.basename(state_path(cfg))}, 코인 {coins}, 코인당 ${per:.2f}, 레버리지 {cfg['leverage']}배")
    return st

def plan_path(day):
    return os.path.join(plans_dir(), f"plan_{day}.json")

def margin_in_use(st):
    return (sum(float((sl.get("pos") or {}).get("margin", 0)) for sl in st["sleeves"].values() if sl.get("qty", 0) > 0)
            + sum(float((sl.get("pending_entry") or {}).get("margin", 0)) for sl in st["sleeves"].values()))

def build_plan(cfg, st):
    """Compute today's S7 signals and orders. Places no orders."""
    flt = symbol_filters(cfg, st["coins"])
    lev = cfg["leverage"]
    lines, orders, cday, cms = [], [], None, None
    for c in st["coins"]:
        rows = daily_closed(cfg, c)
        cday = cday or day_str(rows[-1][0]); cms = cms or rows[-1][0]
        sl = st["sleeves"][c]
        if sl.get("pos"):
            ex, why = s7_exit(rows, sl["pos"], cfg["hold_days"])
            if ex:
                orders.append({"coin": c, "side": "SELL", "qty": sl["qty"], "status": "pending", "reason": why})
                lines.append(f"{c}: 청산 신호 ({why}) → 롱 {sl['qty']:g} 전량 정리 (reduceOnly)")
            else:
                lines.append(f"{c}: 보유 중 ({why})")
            continue
        ok, info = s7_entry(rows, cfg["body_ratio"], cfg["vol_mult"], cfg["lookback_days"])
        if ok is None:
            lines.append(f"{c}: {info} → 대기"); continue
        desc = f"양봉={'O' if info['green'] else 'X'}, 몸통 {info['body_pct']}%, 거래대금 {info['vol_x']}배, 종가 {info['close']:g} vs 20일 최고종가 {info['hi20']:g}"
        if ok:
            amt = min(sl["cash"] * cfg["buy_buffer"], cfg["max_order_usdt"])
            if amt * lev >= flt[c]["min_notional"]:
                orders.append({"coin": c, "side": "BUY", "usdt": round(amt, 2), "status": "pending",
                               "signal_t": rows[-1][0], "signal_low": info["low"]})
                lines.append(f"{c}: ✅ 진입 신호 ({desc}) → 롱 증거금 ${amt:.2f} × {lev}배 = 명목 ${amt * lev:.2f}, "
                             f"청산 기준 종가 < {info['low']:g}, 거래소 비상손절 {info['low'] * (1 - cfg['disaster_stop_pct'] / 100):g}")
            else:
                lines.append(f"{c}: 진입 신호지만 명목 ${amt * lev:.2f} < 최소 ${flt[c]['min_notional']}")
        else:
            lines.append(f"{c}: 신호 없음 ({desc})")
    close_ms = (cms or 0) + DAY_MS
    return {"plan_id": cday, "created": now_kst().isoformat(), "created_ts": int(time.time()), "candle_close_ms": close_ms,
            "dry_run": cfg["dry_run"], "leverage": lev, "orders": orders, "completed": False, "lines": lines}

def latest_closed_day(cfg, coin):
    rows = daily_closed(cfg, coin, 3)
    return day_str(rows[-1][0])

def latest_plan():
    files = sorted(f for f in os.listdir(plans_dir()) if f.startswith("plan_") and f.endswith(".json"))
    if not files:
        return None, None
    p = os.path.join(plans_dir(), files[-1])
    return p, load_json(p, None)

def cmd_signal(cfg):
    st = init_state(cfg)
    day = latest_closed_day(cfg, st["coins"][0])
    old = load_json(plan_path(day), None)
    if old:
        log(f"{day} 계획이 이미 있어요 (completed={old.get('completed')}).\n" + "\n".join(old["lines"])); return old
    plan = build_plan(cfg, st)
    save_json(plan_path(plan["plan_id"]), plan)
    log(f"{plan['plan_id']} 계획 생성 (주문 {len(plan['orders'])}건, 아직 실행 안 함)\n" + "\n".join(plan["lines"]))
    return plan

def set_kill(on, source):
    if on:
        with open(stop_file(), "w") as f:
            f.write(f"stopped by {source} at {now_kst().isoformat()}\n")
    elif os.path.exists(stop_file()):
        os.remove(stop_file())
    log(f"킬 스위치 {'ON (새 진입 중지)' if on else 'OFF (재개)'} by {source}")

def poll_telegram(cfg, st):
    """Only /s7fstop, /s7fresume, /s7fstatus (spot S7 uses /s7stop..., c4bot /stop...). Only from the configured chat."""
    if not tg_enabled(cfg):
        return
    try:
        ups = tg_updates(cfg, st.get("tg_last_id", 0))
    except Exception as e:
        log(f"텔레그램 확인 실패: {type(e).__name__}"); return
    for u in ups:
        st["tg_last_id"] = max(st.get("tg_last_id", 0), u["update_id"])
        m = u.get("message") or {}
        if str(m.get("chat", {}).get("id")) != str(cfg["telegram_chat_id"]):
            continue
        low = (m.get("text") or "").strip().lower().split("@")[0]
        if low.startswith("/s7fstop"):
            set_kill(True, "telegram"); tg_send(cfg, f"[{NAME}] 킬 스위치 ON: 새 진입을 멈춰요. 보유 포지션의 비상손절과 청산 규칙은 그대로예요. 재개는 /s7fresume")
        elif low.startswith("/s7fresume"):
            set_kill(False, "telegram"); tg_send(cfg, f"[{NAME}] 킬 스위치 OFF: 다음 실행부터 다시 주문해요.")
        elif low.startswith("/s7fstatus"):
            tg_send(cfg, f"[{NAME}] " + status_text(cfg, st))

def deadline_passed(cfg):
    hh, mm = map(int, cfg["execute_deadline_kst"].split(":"))
    n = now_kst()
    return (n.hour, n.minute) > (hh, mm)

def cmd_run(cfg):
    with Lock(120) as ok:
        if not ok:
            log("다른 실행이 아직 진행 중이라 이번 실행은 건너뛰어요."); return
        _run(cfg)

def mode_tag(cfg):
    return f"{'모의' if cfg['dry_run'] else '실전'}{'·테스트넷' if cfg.get('testnet') else ''}·{cfg['leverage']}배"

def _run(cfg):
    st = init_state(cfg)
    tag = f"[{NAME} {mode_tag(cfg)}·자동]"
    day = latest_closed_day(cfg, st["coins"][0])
    pp = plan_path(day)
    plan = load_json(pp, None)
    if plan and plan.get("completed"):
        poll_telegram(cfg, st); save_json(state_path(cfg), st)
        log(f"{day} 계획은 이미 완료됐어요. 할 일 없음."); return
    if plan is None:
        plan = build_plan(cfg, st)
        save_json(pp, plan)
        log(f"{day} 계획 생성 (주문 {len(plan['orders'])}건)\n" + "\n".join(plan["lines"]))
    elif plan["dry_run"] != cfg["dry_run"]:
        log("계획을 만든 모드(dry_run)와 지금 모드가 달라요. plans 폴더의 오늘 파일을 지우고 다시 실행하세요."); return
    poll_telegram(cfg, st)
    refresh_open_funding(cfg, st)
    save_json(state_path(cfg), st)
    head = f"💓 {tag} 정상 동작 중 · {day} 일봉 마감 기준\n" + "\n".join(plan["lines"])
    sells = [o for o in plan["orders"] if o["status"] == "pending" and o["side"] == "SELL"]
    if kill_switch_on(cfg):
        # kill switch blocks NEW entries only; strategy exits still run so a position is never left without its exit rule
        # (BUY orders stay pending: after /s7fresume the 09:45 retry can still enter, same as the spot S7)
        report = execute_orders(cfg, st, plan, pp, only_side="SELL") if sells else []
        save_json(pp, plan)
        msg = head + "\n\n⛔ 킬 스위치 ON → 새 진입 안 함 (청산은 실행). 재개: /s7fresume" + ("\n" + "\n".join(report) if report else "")
        log(msg); tg_send(cfg, msg); return
    age_h = (now_kst().timestamp() * 1000 - plan.get("candle_close_ms", 0)) / 3_600_000
    if age_h > cfg["max_signal_age_hours"]:
        msg = head + f"\n\n일봉 마감 후 {age_h:.1f}시간이 지난 신호라 주문 안 해요 (백테스트는 마감 직후 체결 기준)."
        plan["completed"] = True; plan["note"] = "stale"; save_json(pp, plan)
        log(msg); tg_send(cfg, msg); return
    if deadline_passed(cfg):
        msg = head + f"\n\n마감 {cfg['execute_deadline_kst']} KST 이 지나서 오늘은 주문 안 해요."
        plan["completed"] = True; plan["note"] = "deadline"; save_json(pp, plan)
        log(msg); tg_send(cfg, msg); return
    todo = [o for o in plan["orders"] if o["status"] == "pending"]
    if not todo:
        plan["completed"] = True; save_json(pp, plan)
        msg = head + "\n\n오늘은 주문 없음.\n\n" + status_text(cfg, st)
        log(msg); tg_send(cfg, msg); return
    report = execute_orders(cfg, st, plan, pp)
    if not any(o["status"] == "pending" for o in plan["orders"]):
        plan["completed"] = True
    save_json(pp, plan)
    msg = head + "\n\n체결 결과\n" + "\n".join(report) + "\n\n" + status_text(cfg, st)
    log(msg); tg_send(cfg, msg)

def execute_orders(cfg, st, plan, pp, only_side=None):
    flt = symbol_filters(cfg, st["coins"])
    report = []
    for o in plan["orders"]:
        if o["status"] != "pending" or (only_side and o["side"] != only_side):
            continue
        c = o["coin"]
        if o["side"] == "BUY":
            cap_left = cfg["budget_cap_usdt"] - margin_in_use(st)
            if o["usdt"] > cap_left:
                o["status"] = "skipped"
                report.append(f"{c} 진입: 증거금 한도 ${cfg['budget_cap_usdt']} 초과 (남은 ${cap_left:.2f}) → 건너뜀"); continue
            try:
                fr = funding_rate(cfg, sym_of(c))
            except Exception as e:
                fr = None; log(f"{c} 펀딩비 조회 실패: {type(e).__name__}")
            o["funding_rate"] = fr
            if fr is not None and fr > cfg["max_funding_rate"]:
                o["status"] = "skipped"
                report.append(f"{c} 진입: 펀딩비 {fr * 100:.4f}%/8h > 한도 {cfg['max_funding_rate'] * 100:.4f}% → 건너뜀 (롱이 비싼 날)"); continue
            sl_ = st["sleeves"][c]
            if sl_.get("pending_entry") or sl_.get("closing") or (sl_.get("qty", 0) > 0 and not cfg["dry_run"]):
                o["status"] = "skipped"
                report.append(f"{c} 진입: 이전 진입/정리 체결을 아직 확인 중이거나 이미 보유 중 → 새 주문 안 냄"); continue
        elif o["side"] == "SELL":
            sl_ = st["sleeves"][c]
            if not sl_.get("closing") and (not sl_.get("pos") or float(sl_.get("qty") or 0) <= 0):
                o["status"] = "skipped"                  # (1.3) already closed (봇보드/수동 종료) -> nothing to sell
                report.append(f"{c} 청산: 이미 정리된 포지션이에요 (봇보드/수동 종료?) → 주문 안 냄"); continue
        o["status"] = "sending"; save_json(pp, plan)  # guard against double execution
        try:
            r = (dry_fill if cfg["dry_run"] else live_fill)(cfg, st, o, flt[c])
            o["status"] = "done"; o["result"] = {k: v for k, v in r.items() if k != "text"}
            report.append(r["text"])
        except EntryPending as e:
            o["status"] = "pending_check"; o["error"] = str(e)[:300]
            report.append(f"⚠️ {c} {o['side']}: {str(e)[:300]}")
        except ModeError as e:
            o["status"] = "error"; o["error"] = str(e)[:300]
            report.append(f"{c} {o['side']}: ⛔ 마진/레버리지 확인 실패 → 주문 안 함 ({str(e)[:200]})")
        except Exception as e:
            o["status"] = "error"; o["error"] = str(e)[:300]
            report.append(f"{c} {o['side']}: 실패 → {str(e)[:200]} (자동 재시도 안 함)")
        save_json(pp, plan); save_json(state_path(cfg), st)
    return report

# ---------------------------------------------------------------- dry run (spot-equivalent accounting, see FUTURES_DESIGN.md)
def dry_fill(cfg, st, o, f):
    c = o["coin"]; sl = st["sleeves"][c]; lev = cfg["leverage"]; fee = cfg["dry_fee"]
    px = price(cfg, sym_of(c))
    if o["side"] == "BUY":
        margin = min(o["usdt"], sl["cash"], cfg["max_order_usdt"])
        fill = px * (1 + cfg["dry_slippage"])
        qty = floor_step(margin * lev * (1 - fee) / fill, f["step"])
        if qty <= 0 or qty * fill < f["min_notional"]:
            raise RuntimeError(f"명목 ${qty * fill:.2f} < 최소 ${f['min_notional']}")
        quote = qty * fill; fee_usdt = quote / (1 - fee) - quote
        sl["cash"] -= quote + fee_usdt; sl["qty"] += qty
        trig = floor_step(o["signal_low"] * (1 - cfg["disaster_stop_pct"] / 100), f["tick"])
        sl["pos"] = {"signal_t": o["signal_t"], "signal_low": o["signal_low"], "entry_px": fill, "entry_at": now_kst().isoformat(),
                     "entry_ms": now_ms(), "cost": round(quote / lev, 4), "margin": round(quote / lev, 4), "notional": round(quote, 4),
                     "leverage": lev, "fees": round(fee_usdt, 6), "funding": 0.0, "stop": {"kind": "dry", "trigger": trig},
                     "liq_px": round(liq_estimate(fill, lev), 8)}
        st["history"].append({"t": now_kst().isoformat(), "coin": c, "side": "BUY", "qty": qty, "price": fill, "dry": True, "lev": lev})
        return {"text": f"{c} 롱 진입(모의) {qty} @ {fill:g} · 증거금 ${quote / lev:.2f} × {lev}배 · 비상손절 {trig:g}",
                "qty": qty, "price": fill, "usdt": round(quote / lev, 2)}
    return dry_close(cfg, st, c, px * (1 - cfg["dry_slippage"]), "signal")

def dry_close(cfg, st, c, fill, why):
    sl = st["sleeves"][c]; pos = sl["pos"] or {}; fee = cfg["dry_fee"]
    qty = sl["qty"]
    funding = est_funding(cfg, sym_of(c), pos.get("notional", qty * fill), pos.get("entry_ms", now_ms()), now_ms())
    got = qty * fill * (1 - fee)
    sl["cash"] += got + funding; sl["qty"] = 0.0
    pnl = got + funding - pos.get("notional", 0) - pos.get("fees", 0)
    st["funding_total"] = round(st.get("funding_total", 0) + funding, 6)
    st["fees_total"] = round(st.get("fees_total", 0) + pos.get("fees", 0) + qty * fill * fee, 6)
    st["history"].append({"t": now_kst().isoformat(), "coin": c, "side": "SELL", "qty": qty, "price": fill, "dry": True,
                          "funding": funding, "pnl_usdt": round(pnl, 4), "reason": why})
    sl["pos"] = None
    label = {"signal": "청산", "disaster_stop": "비상손절", "manual": "봇보드/수동 종료"}.get(why, why)
    return {"text": f"{c} {label}(모의) {qty} @ {fill:g} → 손익 ${pnl:+.2f} (증거금 대비 {pnl / pos['margin'] * 100 if pos.get('margin') else 0:+.2f}%, 펀딩 ${funding:+.3f})",
            "qty": qty, "price": fill, "usdt": round(got, 2)}

# ---------------------------------------------------------------- live (futures)
def work_order(cfg, f, side, qty, cid_base, reduce_only, ids_out=None):
    """Maker first: post-only LIMIT at the best bid (buy) / ask (sell), up to maker_attempts x maker_wait_sec,
    then MARKET for whatever is left. Returns the list of orderIds used (also appended to ids_out as they are created,
    so a later error still leaves them on record)."""
    sym = f["symbol"]; ids = ids_out if ids_out is not None else []; left = qty
    for i in range(int(cfg["maker_attempts"])):
        bid, ask = book(cfg, sym)
        r, how = place_limit(cfg, f, side, left, bid if side == "BUY" else ask, f"{cid_base}m{i}", reduce_only,
                             post_only=True, taker_fallback=False)
        if r is None:
            continue
        ids.append(r["orderId"]); o = r
        end = time.time() + float(cfg["maker_wait_sec"])
        while o["status"] != "FILLED" and time.time() < end:
            SLEEP(min(5.0, max(0.5, end - time.time())))
            o = get_order(cfg, sym, oid=r["orderId"])
        if o["status"] != "FILLED":
            o = cancel_order(cfg, sym, oid=r["orderId"])
        left = floor_step(left - float(o.get("executedQty", 0) or 0), f["step"])
        if left < max(f["min_qty"], f["step"]):
            return ids
    if left >= max(f["min_qty"], f["step"]):
        r = place_market(cfg, f, side, min(left, f["max_mkt_qty"]), f"{cid_base}x", reduce_only)
        ids.append(r["orderId"])
    return ids

def live_fill(cfg, st, o, f):
    c = o["coin"]; sl = st["sleeves"][c]; sym = f["symbol"]; lev = cfg["leverage"]
    if not tradable(f):
        raise RuntimeError(f"{sym} 거래 상태 {f['status']} / {f['contract']}")
    base = f"{cfg['client_order_prefix']}{o['side'][0]}_{c}_{int(time.time())}"
    if o["side"] == "SELL":
        return live_exit(cfg, st, c, f, "signal", base)
    margin = math.floor(min(o["usdt"], sl["cash"] * cfg["buy_buffer"], cfg["max_order_usdt"]) * 100) / 100
    ensure_trade_mode(cfg, sym, lev)                                           # ISOLATED + leverage, read back
    pi = position_info(cfg, sym)
    if abs(pi["amt"]) > 0:
        raise RuntimeError(f"{sym} 에 이미 선물 포지션 {pi['amt']:g} 이 있어요 (수동 거래/다른 봇?) → 섞이지 않게 진입 안 해요")
    avail = usdt_available(cfg)
    if avail < margin * 1.01:
        raise RuntimeError(f"선물 지갑 USDT 부족 (필요 ${margin * 1.01:.2f}, 가능 ${avail:.2f})")
    bid, ask = book(cfg, sym)
    qty = floor_step(margin * lev / ask, f["step"])
    if qty < f["min_qty"] or qty * ask < f["min_notional"]:
        raise RuntimeError(f"명목 ${qty * ask:.2f} < 최소 ${f['min_notional']:g}")
    assert qty * ask <= cfg["max_order_usdt"] * lev * 1.0001 and lev in ALLOWED_LEVERAGE
    t0 = now_ms() - 5000
    pend = {"base": base, "ids": [], "t0": t0, "signal_t": o["signal_t"], "signal_low": o["signal_low"], "lev": lev,
            "margin": margin, "since_ms": now_ms(), "tries": 0}
    sl["pending_entry"] = pend                                   # set BEFORE the order: a crash can never leave it untracked
    save_json(state_path(cfg), st)
    try:
        ids = work_order(cfg, f, "BUY", qty, base, reduce_only=False, ids_out=pend["ids"])
        fs, src = entry_fills(cfg, f, ids, t0)
    except Exception as e:
        pend["err"] = f"{type(e).__name__}: {str(e)[:150]}"
        raise EntryPending(f"주문 뒤 체결 확인이 안 됐어요 ({pend['err']}). 새 주문은 안 내고, 5분마다 거래소 포지션과 맞춰서 "
                           f"체결됐으면 기록+비상손절, 아니면 정리할게요.")
    if fs["qty"] <= 0:
        sl.pop("pending_entry", None)
        raise RuntimeError("체결 없음 (주문·포지션 모두 0 확인)")
    return book_entry(cfg, st, c, f, fs, src, pend, ids)

def book_entry(cfg, st, c, f, fs, src, pend, ids):
    """Record a confirmed long entry + place the exchange-side disaster stop."""
    sl = st["sleeves"][c]; lev = pend["lev"]; sym = f["symbol"]
    sl.pop("pending_entry", None)
    sl["qty"] = round(sl["qty"] + fs["qty"], 12); sl["cash"] -= fs["quote"] + fs["fee"]
    pos = {"signal_t": pend["signal_t"], "signal_low": pend["signal_low"], "entry_px": fs["avg"], "entry_at": now_kst().isoformat(),
           "entry_ms": pend["t0"], "cost": round(fs["quote"] / lev, 4), "margin": round(fs["quote"] / lev, 4), "notional": round(fs["quote"], 4),
           "leverage": lev, "fees": fs["fee"], "funding": 0.0, "order_ids": ids, "maker": fs["maker"], "stop": None,
           "stop_trigger": floor_step(pend["signal_low"] * (1 - cfg["disaster_stop_pct"] / 100), f["tick"])}
    if src != "fills":
        pos["fill_src"] = src
    sl["pos"] = pos
    h = {"t": now_kst().isoformat(), "coin": c, "side": "BUY", "qty": fs["qty"], "price": fs["avg"],
         "quote": fs["quote"], "fee": fs["fee"], "orderIds": ids, "lev": lev, "entry_ms": pend["t0"]}
    if src != "fills":
        h["src"] = src
    st["history"].append(h)
    stop_txt = place_disaster_stop(cfg, st, c, sl, f)
    try:
        pos["liq_px"] = position_info(cfg, sym)["liq"]
    except Exception:
        pos["liq_px"] = round(liq_estimate(fs["avg"], lev), 8)
    return {"text": f"{c} 롱 진입 {fs['qty']:g} @ 평균 {fs['avg']:g} · 증거금 ${pos['margin']:.2f} × {lev}배 "
                    f"({'메이커' if fs['maker'] else '일부 시장가'}, 수수료 ${fs['fee']:.4f}"
                    f"{'' if src == 'fills' else ', 체결 내역 지연 → ' + {'order': '주문 기록', 'position': '포지션'}.get(src, src) + ' 기준·수수료 추정'}) · {stop_txt}"
                    + (f" · 청산가 ≈ {pos['liq_px']:g}" if pos.get("liq_px") else ""),
            "qty": fs["qty"], "price": fs["avg"], "usdt": pos["margin"], "orderIds": ids}

def place_disaster_stop(cfg, st, c, sl, f):
    pos = sl["pos"]; trig = pos["stop_trigger"]
    try:
        pos["stop"] = place_stop(cfg, f, "SELL", sl["qty"], trig, f"{cfg['client_order_prefix']}S_{c}_{int(time.time())}")
        return f"거래소 비상손절 {trig:g} 걸림"
    except HttpError as e:
        if e.api_code == -2021:     # price already below the disaster level
            return "⚠️ 이미 비상손절가 아래 → " + live_exit(cfg, st, c, f, "disaster_stop", f"{cfg['client_order_prefix']}X_{c}_{int(time.time())}")["text"]
        pos["stop"] = None
        return f"⚠️ 비상손절 주문 실패 → 다음 tick 에서 다시 시도 ({e.body[:120]})"

def live_exit(cfg, st, c, f, why, base, market=False):
    """Strategy exit / immediate exit: cancel the disaster stop, close own qty with reduceOnly orders, book P&L from fills.
    market=True (1.3 manual close): MARKET reduceOnly right away instead of the maker-first work_order."""
    sl = st["sleeves"][c]; pos = sl["pos"] or {}; sym = f["symbol"]
    if sl.get("closing"):                                    # already sold, waiting for the fill record -> no new order
        return {"text": record_close(cfg, st, c, f, sl["closing"]["why"]) or f"{c}: 정리 체결 기록 확인 중 (새 주문 안 냄)"}
    stop = pos.get("stop")
    if stop and stop.get("kind") != "dry":
        s, aid = stop_state(cfg, sym, stop)
        if s == "triggered":
            return {"text": record_close(cfg, st, c, f, "disaster_stop", [aid] if aid else None)}
        cancel_stop(cfg, sym, stop)
    have = max(0.0, position_info(cfg, sym)["amt"])
    qty = floor_step(min(sl["qty"], have), f["step"])
    if qty <= 0:
        return {"text": record_close(cfg, st, c, f, "closed_outside")}
    ids = []
    try:
        if market:
            left, n = qty, 0
            while left >= max(f["min_qty"], f["step"]) and n < 5:
                q = floor_step(min(left, f["max_mkt_qty"]), f["step"])
                r = place_market(cfg, f, "SELL", q, f"{base}x{n}", reduce_only=True)
                ids.append(r["orderId"]); left = floor_step(left - q, f["step"]); n += 1
        else:
            work_order(cfg, f, "SELL", qty, base, reduce_only=True, ids_out=ids)
    except Exception as e:
        if not ids:
            raise
        log(f"{c} 청산 주문 중 오류 (주문 {len(ids)}건 나감) → 체결 확인으로 진행: {e}")
    return {"text": record_close(cfg, st, c, f, why, ids)}

EXIT_BOOK_TRIES = 3                 # ticks (5 min each) waiting for the SELL fills before booking from the income records
FILL_RETRY_WAIT = 1.5               # seconds between immediate userTrades retries
FUT_MAKER, FUT_TAKER = 0.0002, 0.0005   # fee estimate when only the order / position is readable (VIP0 USDT-M)

class EntryPending(RuntimeError):
    """The entry order went out but its fill could not be confirmed; reconciled against the position on later ticks."""

def _order_rows(cfg, sym, ids, side, rows):
    """Synthetic fill rows from GET order (executedQty / avgPrice / cumQuote) for the part of each order not in rows.
    -> (extra rows, all orders read ok, total executed)."""
    extra, ok, tot = [], True, 0.0
    for oid in ids or []:
        try:
            o = get_order(cfg, sym, oid=oid)
        except Exception:
            ok = False; continue
        exq = float(o.get("executedQty") or 0); tot += exq
        avg = float(o.get("avgPrice") or 0); quote = float(o.get("cumQuote") or 0) or exq * avg
        seen = sum(float(x["qty"]) for x in rows if str(x.get("orderId")) == str(o.get("orderId")))
        miss = exq - seen
        if miss > 1e-12 and quote > 0 and exq > 0:
            px = quote / exq; rate = FUT_MAKER if str(o.get("type", "")).upper() == "LIMIT" else FUT_TAKER
            extra.append({"side": side, "qty": str(miss), "price": str(px), "quoteQty": str(miss * px),
                          "commission": str(miss * px * rate), "commissionAsset": "USDT", "maker": rate == FUT_MAKER,
                          "orderId": o.get("orderId"), "time": int(o.get("updateTime") or now_ms())})
    return extra, ok, tot

def entry_fills(cfg, f, ids, t0, tries=3):
    """BUY fills of the entry orders: userTrades (retried; the list lags by seconds) -> GET order -> positionRisk.
    -> (fills_summary, 'fills'|'order'|'position'); qty 0 only when orders AND position confirm nothing filled.
    Raises when nothing can be confirmed (caller keeps the entry pending)."""
    sym = f["symbol"]
    _, orders_ok, exec_tot = _order_rows(cfg, sym, ids, "BUY", [])
    rows = []
    for k in range(max(1, tries)):
        if k and FILL_RETRY_WAIT:
            SLEEP(FILL_RETRY_WAIT * k)
        try:
            rows = [x for x in user_trades(cfg, sym, t0) if x["orderId"] in ids and x.get("side", "BUY") == "BUY"]
        except Exception:
            rows = []
        if orders_ok and sum(float(x["qty"]) for x in rows) >= exec_tot * 0.999 - 1e-12:
            break
    have = sum(float(x["qty"]) for x in rows)
    if orders_ok:
        if exec_tot > 0:
            if have >= exec_tot * 0.999 - 1e-12:
                return fills_summary(cfg, rows, "BUY"), "fills"
            extra, _, _ = _order_rows(cfg, sym, ids, "BUY", rows)
            return fills_summary(cfg, rows + extra, "BUY"), "order"
        if have > 0:
            return fills_summary(cfg, rows, "BUY"), "fills"
    pi = position_info(cfg, sym)                       # raises -> caller keeps it pending
    amt, ent = float(pi["amt"]), float(pi.get("entry") or 0)
    if amt > 0:
        if have >= amt * 0.999 - 1e-12:
            return fills_summary(cfg, rows, "BUY"), "fills"
        if ent <= 0:
            raise RuntimeError("포지션은 있는데 진입가를 못 읽음")
        row = {"side": "BUY", "qty": str(amt), "price": str(ent), "quoteQty": str(amt * ent), "commission": str(amt * ent * FUT_TAKER),
               "commissionAsset": "USDT", "maker": False, "orderId": None, "time": now_ms()}
        return fills_summary(cfg, [row], "BUY"), "position"
    return fills_summary(cfg, [], "BUY"), "none"

def reconcile_entry(cfg, st, c, f):
    """Tick: an entry that could not be confirmed. Cancel any still-open order of it, then trust the exchange position."""
    sl = st["sleeves"][c]; pend = sl["pending_entry"]; sym = f["symbol"]
    pend["tries"] = int(pend.get("tries") or 0) + 1
    try:
        for oo in signed(cfg, "GET", "/fapi/v1/openOrders", {"symbol": sym}) or []:
            if str(oo.get("clientOrderId", "")).startswith(pend["base"]):
                cancel_order(cfg, sym, oid=oo["orderId"])
        fs, src = entry_fills(cfg, f, pend.get("ids") or [], pend["t0"], tries=1)
    except Exception as e:
        pend["err"] = f"{type(e).__name__}: {str(e)[:150]}"
        if pend["tries"] % 12 == 0:
            return f"⚠️ {c}: 진입 체결 확인이 {pend['tries'] * 5}분째 안 돼요 ({pend['err']}). 앱에서 {sym} 포지션을 확인해 주세요."
        return None
    if fs["qty"] <= 0:
        sl.pop("pending_entry", None)
        return f"{c}: 확인 중이던 진입은 체결이 없었어요 (포지션 0) → 정리 끝, 새 주문 안 냄."
    r = book_entry(cfg, st, c, f, fs, src, pend, pend.get("ids") or [])
    return "⚠️ 진입 체결을 늦게 확인했어요 → " + r["text"]

def exit_fills(cfg, f, pos, want, ids=None, tries=3):
    """SELL fills since the entry: userTrades (retried), then the bot's exit / stop orders. -> (fills_summary, src, last_ms)."""
    sym = f["symbol"]; rows = []
    for k in range(max(1, tries)):
        if k and FILL_RETRY_WAIT:
            SLEEP(FILL_RETRY_WAIT * k)
        try:
            rows = [x for x in user_trades(cfg, sym, pos["entry_ms"]) if x.get("side") == "SELL"]
        except Exception as e:
            rows = []; log(f"{sym} userTrades 조회 실패: {type(e).__name__}")
        if sum(float(x["qty"]) for x in rows) >= want * 0.999 - 1e-12:
            break
    src = "fills"
    if sum(float(x["qty"]) for x in rows) < want * 0.999 - 1e-12 and ids:
        extra, _, _ = _order_rows(cfg, sym, ids, "SELL", rows)
        if extra:
            rows += extra; src = "order"
    last = max((int(x.get("time") or 0) for x in rows), default=0) or None
    return fills_summary(cfg, rows, "SELL"), src, last

def income_exit(cfg, sym, start, end=None, rows=None):
    """Exchange-side result from income records of this symbol in [start, end]: realized, commission (<=0), funding, n, last.
    None when there is no REALIZED_PNL row. rows: income-ledger rows (read_income) instead of the API."""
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
        tm = int(r.get("time_ms") or r.get("time") or 0)
        if not (int(start) <= tm <= end):
            continue
        ty = r.get("incomeType") or r.get("income_type")
        if r.get("income_usdt") not in ("", None):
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

def record_close(cfg, st, c, f, why, ids=None):
    """Book the exit from the exchange's own fills since entry (all SELL fills of this symbol) + funding income.
    (1.2) The fill list lags a few seconds: retried, then the bot's own orders (avgPrice). If the position is gone but its
    sells are still not visible, the sleeve waits in 'closing' (re-checked every tick, no new orders) and after
    EXIT_BOOK_TRIES ticks is booked from the income records. A sell price of 0 is never written."""
    sl = st["sleeves"][c]; pos = sl["pos"]; sym = f["symbol"]
    cl = sl.get("closing") or {}
    ids = list(ids or []) + [i for i in cl.get("ids") or [] if i not in (ids or [])]
    want = float(sl["qty"])
    fs, src, last = exit_fills(cfg, f, pos, want, ids, tries=1 if cl else 3)
    try:
        left = max(0.0, position_info(cfg, sym)["amt"])
    except Exception:
        left = None
    if fs["qty"] < want * 0.999 - 1e-12:
        if left is None or left < f["step"]:                 # position gone (or unknown) but its sells not visible yet
            return close_pending(cfg, st, c, f, why, ids)
        if fs["qty"] <= 0:
            raise RuntimeError(f"청산 체결이 안 보이고 포지션 {left:g} 이 남아 있어요 → 기록 안 바꿈 (비상손절은 다음 tick 에 다시 걸어요)")
    sl.pop("closing", None)
    if left is None:
        left = 0.0
    funding = funding_paid(cfg, sym, pos["entry_ms"])
    sold = min(fs["qty"], sl["qty"])
    sl["cash"] += fs["quote"] - fs["fee"] + funding
    sl["qty"] = 0.0 if left < f["step"] or sl["qty"] - sold < f["step"] else round(sl["qty"] - sold, 12)
    pnl = fs["quote"] - fs["fee"] + funding - pos["notional"] - pos["fees"]
    st["funding_total"] = round(st.get("funding_total", 0) + funding, 8)
    st["fees_total"] = round(st.get("fees_total", 0) + pos["fees"] + fs["fee"], 8)
    h = {"t": now_kst().isoformat(), "coin": c, "side": "SELL", "qty": fs["qty"], "price": fs["avg"],
         "quote": fs["quote"], "fee": fs["fee"], "funding": funding, "pnl_usdt": round(pnl, 4), "reason": why}
    if src != "fills":
        h["src"] = src
    st["history"].append(h)
    label = EXIT_LABEL.get(why, why) + ("" if src == "fills" else " (체결 내역 지연 → 주문 기록 기준·수수료 추정)")
    if sl["qty"] > 0:
        label += f" ⚠️ 남은 기록 수량 {sl['qty']:g} (거래소 포지션 {left:g}) → 앱에서 확인"
    else:
        sl["pos"] = None
    return (f"{c} {label}: {fs['qty']:g} @ 평균 {fs['avg']:g} → 손익 ${pnl:+.2f} (증거금 대비 {pnl / pos['margin'] * 100:+.2f}%, "
            f"수수료 ${pos['fees'] + fs['fee']:.4f}, 펀딩 ${funding:+.4f})")

EXIT_LABEL = {"signal": "청산", "disaster_stop": "거래소 비상손절 체결", "closed_outside": "봇 밖에서 정리됨(앱 수동?)",
              "manual": "봇보드/수동 종료"}

def close_pending(cfg, st, c, f, why, ids):
    sl = st["sleeves"][c]; pos = sl["pos"]; sym = f["symbol"]
    first = not sl.get("closing")
    cl = sl.setdefault("closing", {"why": why, "since_ms": now_ms(), "tries": 0, "ids": []})
    cl["tries"] = int(cl.get("tries") or 0) + 1
    cl["ids"] = [i for i in ids if i]
    if cl["tries"] > EXIT_BOOK_TRIES:
        try:
            inc = income_exit(cfg, sym, int(pos["entry_ms"]) - 60_000)
        except Exception as e:
            inc = None; log(f"{c} income 조회 실패: {type(e).__name__}")
        if inc:
            return close_from_income(cfg, st, c, f, cl["why"], inc)
    if first:
        return (f"{c} {EXIT_LABEL.get(why, why)}: 포지션은 정리됐는데 거래소 체결 기록이 아직 안 보여요 → 5분마다 다시 확인해서 "
                f"손익을 적을게요 (새 주문 안 냄).")
    if cl["tries"] % 12 == 0:
        return f"⚠️ {c}: 정리 체결 기록을 {cl['tries'] * 5}분째 못 찾았어요. 손익은 아직 안 적었어요 → repair-journal 로 확인해 주세요."
    return ""

def close_from_income(cfg, st, c, f, why, inc):
    """Book the exit from REALIZED_PNL + COMMISSION + FUNDING_FEE of this symbol since the entry (long only)."""
    sl = st["sleeves"][c]; pos = sl["pos"]; qty = float(sl["qty"])
    fee_tot = -inc["commission"]; exit_fee = max(0.0, fee_tot - float(pos.get("fees") or 0))
    quote = float(pos["notional"]) + inc["realized"]; funding = round(inc["funding"], 8)
    pnl = quote - exit_fee + funding - pos["notional"] - pos["fees"]
    sl["cash"] += quote - exit_fee + funding; sl["qty"] = 0.0
    st["funding_total"] = round(st.get("funding_total", 0) + funding, 8)
    st["fees_total"] = round(st.get("fees_total", 0) + pos["fees"] + exit_fee, 8)
    px = quote / qty if qty else None
    st["history"].append({"t": now_kst().isoformat(), "coin": c, "side": "SELL", "qty": qty, "price": px, "quote": round(quote, 8),
                          "fee": round(exit_fee, 8), "funding": funding, "pnl_usdt": round(pnl, 4), "reason": why, "src": "income"})
    sl.pop("closing", None); sl["pos"] = None
    return (f"{c} {EXIT_LABEL.get(why, why)} (체결 내역을 못 읽어 거래소 손익 기록으로 계산): {qty:g} @ 평균 {px or 0:g} → 손익 ${pnl:+.2f} "
            f"(증거금 대비 {pnl / pos['margin'] * 100:+.2f}%, 수수료 ${pos['fees'] + exit_fee:.4f}, 펀딩 ${funding:+.4f})")

def refresh_open_funding(cfg, st):
    for c, sl in st["sleeves"].items():
        pos = sl.get("pos")
        if not pos or sl["qty"] <= 0:
            continue
        try:
            if cfg["dry_run"]:
                pos["funding"] = est_funding(cfg, sym_of(c), pos.get("notional", 0), pos.get("entry_ms", now_ms()), now_ms())
            else:
                pos["funding"] = funding_paid(cfg, sym_of(c), pos["entry_ms"])
        except Exception as e:
            log(f"{c} 펀딩비 조회 실패: {type(e).__name__}")

def follow_stops(cfg, st):
    """Every tick: did the exchange-side disaster stop fire? is it missing (retry)? was the position closed in the app?"""
    msgs = []
    for c, sl in st["sleeves"].items():
        if not cfg["dry_run"] and (sl.get("pending_entry") or sl.get("closing")):
            try:
                f = sym_filters(cfg, sym_of(c))
                m = reconcile_entry(cfg, st, c, f) if sl.get("pending_entry") else record_close(cfg, st, c, f, sl["closing"]["why"])
                if m:
                    msgs.append(m)
            except Exception as e:
                log(f"{c} 체결 확인 오류: {e}")
            continue
        pos = sl.get("pos")
        if not pos or sl["qty"] <= 0:
            continue
        sym = sym_of(c)
        try:
            if cfg["dry_run"]:
                trig = (pos.get("stop") or {}).get("trigger")
                if not trig:
                    continue
                rows = pub(cfg, "/fapi/v1/klines", {"symbol": sym, "interval": "5m", "startTime": int(pos["entry_ms"]), "limit": 1000})
                if any(float(r[3]) <= trig for r in rows if int(r[0]) >= pos["entry_ms"] - 300_000):
                    msgs.append(dry_close(cfg, st, c, trig, "disaster_stop")["text"])
                continue
            f = sym_filters(cfg, sym)
            if not pos.get("stop"):
                msgs.append(f"{c}: " + place_disaster_stop(cfg, st, c, sl, f)); continue
            s, aid = stop_state(cfg, sym, pos["stop"])
            if s == "triggered":
                m = record_close(cfg, st, c, f, "disaster_stop", [aid] if aid else None)
                if m:
                    msgs.append(m)
            elif position_info(cfg, sym)["amt"] <= 0:
                cancel_stop(cfg, sym, pos["stop"])
                m = record_close(cfg, st, c, f, "closed_outside")
                if m:
                    msgs.append("⚠️ " + m)
            elif s == "gone":
                pos["stop"] = None
                msgs.append(f"⚠️ {c}: 비상손절 주문이 사라졌어요 (앱에서 취소?) → " + place_disaster_stop(cfg, st, c, sl, f))
        except Exception as e:
            log(f"{c} 비상손절 확인 오류: {e}")
    return msgs

# ---------------------------------------------------------------- (1.3) manual close of one position (CLI / botboard button)
CLOSE_LOCK_WAIT = 45                # seconds to wait for run/tick to release the lock (botboard waits up to 90 s)

def _coin_arg(args):
    c = (args[0] if args else "").strip().upper()
    if c.endswith("USDT") and len(c) > 4:
        c = c[:-4]
    if not c or len(c) > 20 or not c.isascii() or not c.isalnum():
        sys.exit("사용법: python3 s7bot_futures.py close COIN   (예: close ETH)")
    return c

def manual_close(cfg, st, c):
    """Close the bot's own position in c now. Never calls ensure_trade_mode / prepare (no leverage change on an open symbol)."""
    sl = st["sleeves"][c]
    if cfg["dry_run"]:
        return dry_close(cfg, st, c, price(cfg, sym_of(c)) * (1 - cfg["dry_slippage"]), "manual")["text"]
    f = sym_filters(cfg, sym_of(c))
    if sl.get("closing"):                         # already sold: follow the booking path only, no second order
        return record_close(cfg, st, c, f, sl["closing"]["why"]) or f"{c}: 이미 정리 주문이 나갔고 체결 기록을 확인 중이에요 (새 주문 안 냄)."
    base = f"{cfg['client_order_prefix']}M_{c}_{int(time.time())}"
    return live_exit(cfg, st, c, f, "manual", base, market=True)["text"]

def cmd_close(cfg, args):
    c = _coin_arg(args)
    with Lock(CLOSE_LOCK_WAIT) as ok:
        if not ok:
            sys.exit(f"{c}: 다른 실행(run/tick)이 아직 진행 중이라 잠금을 못 잡았어요. 주문은 안 냈어요. 1~2분 뒤 다시 해 주세요.")
        st = load_json(state_path(cfg), None)
        if not st:
            sys.exit(f"상태 파일({os.path.basename(state_path(cfg))})이 없어요. 종료할 포지션이 없어요.")
        sl = (st.get("sleeves") or {}).get(c)
        if not sl:
            sys.exit(f"{c}: 스윙 봇 코인이 아니에요 (코인: {', '.join(st.get('sleeves') or {})}). 아무것도 안 바꿨어요.")
        if sl.get("pending_entry"):
            sys.exit(f"{c}: 진입 체결을 아직 확인 중이에요. 5분 tick 이 기록한 뒤에 다시 종료해 주세요. 아무것도 안 바꿨어요.")
        if not sl.get("closing") and (not sl.get("pos") or float(sl.get("qty") or 0) <= 0):
            sys.exit(f"{c}: 열린 스윙 포지션이 없어요. 아무것도 안 바꿨어요.")
        try:
            text = manual_close(cfg, st, c)
        finally:
            save_json(state_path(cfg), st)          # also on errors: a cancelled stop / sent order is never forgotten
    msg = f"🖐 {text}"
    log(msg); tg_send(cfg, f"[{NAME} {mode_tag(cfg)}] {msg}")
    return text

def cmd_tick(cfg):
    income_sync(cfg, keep=income_keep(cfg))   # (1.1) 스윙 코인 수수료·펀딩 기록 (15분에 한 번, 실패해도 tick 계속)
    with Lock(0) as ok:
        if not ok:
            return  # run is busy; it polls Telegram itself
        st = load_json(state_path(cfg), None)
        if not st:
            return
        poll_telegram(cfg, st)
        msgs = follow_stops(cfg, st)
        save_json(state_path(cfg), st)
        for m in msgs:
            if m:
                log(m); tg_send(cfg, f"[{NAME} {mode_tag(cfg)}] {m}")

# ---------------------------------------------------------------- status / check / setup commands
def status_text(cfg, st=None):
    st = st or load_json(state_path(cfg), None)
    if not st:
        return "아직 상태 파일이 없어요 (run 을 한 번 실행하면 생겨요)."
    tot, out, open_funding = 0.0, [], 0.0
    for c, sl in st["sleeves"].items():
        try:
            px = price(cfg, sym_of(c)) if sl["qty"] > 0 else 0.0
        except Exception:
            px = 0.0
        v = sl["cash"] + sl["qty"] * px; tot += v           # spot-equivalent: equity = cash + qty x price (exact for futures too)
        pos = sl.get("pos")
        if sl.get("pending_entry"):
            out.append(f"  {c:5s} ⚠️ 진입 체결 확인 중 (새 주문 안 냄)")
        if sl.get("closing"):
            out.append(f"  {c:5s} ⚠️ 정리됨 · 체결 기록 확인 중 ({sl['closing'].get('tries', 0)}회)")
        if pos and sl["qty"] > 0:
            open_funding += pos.get("funding", 0) or 0
            up = sl["qty"] * (px - pos["entry_px"]) if px else 0
            out.append(f"  {c:5s} 롱 {sl['qty']:g} @ {pos['entry_px']:g} → {px:g} (미실현 ${up:+.2f}) · 증거금 ${pos['margin']:.2f}×{pos['leverage']}배"
                       f" · 신호일 {day_str(pos['signal_t'])}, 청산 기준 종가<{pos['signal_low']:g}"
                       f" · 비상손절 {((pos.get('stop') or {}).get('trigger') or pos.get('stop_trigger') or 0):g}"
                       + (f" · 청산가≈{pos['liq_px']:g}" if pos.get("liq_px") else "") + f" · 펀딩 ${pos.get('funding', 0):+.3f} = ${v:.2f}")
        else:
            out.append(f"  {c:5s} 대기 ${sl['cash']:.2f}")
    head = (f"S7F 현황 ({mode_tag(cfg)}{', ⛔정지' if kill_switch_on(cfg) else ''}): "
            f"합계 ≈ ${tot:.2f} (시작 ${cfg['capital_usdt']:.2f}, {(tot / cfg['capital_usdt'] - 1) * 100:+.2f}%) · "
            f"누적 펀딩 ${st.get('funding_total', 0) + open_funding:+.3f} · 누적 수수료 ${st.get('fees_total', 0):.3f}")
    return head + "\n" + "\n".join(out)

def cmd_status(cfg):
    print(status_text(cfg))
    _, plan = latest_plan()
    if plan:
        print(f"최근 계획 {plan['plan_id']}: 완료={plan.get('completed')}")
        for o in plan["orders"]:
            print(f"  {o['coin']} {o['side']} → {o['status']}")

def other_keys(cfg):
    out = {}
    for d in cfg.get("other_bot_dirs", []):
        d = os.path.expanduser(d)
        k = load_json(os.path.join(d, "config.json"), {}).get("api_key")
        envp = os.path.join(d, ".env")
        if os.path.exists(envp):
            for line in open(envp, encoding="utf-8"):
                if "API_KEY=" in line:
                    k = line.split("=", 1)[1].strip().strip('"').strip("'")
        if k:
            out[d] = fp(k)
    return out

def cmd_check(cfg):
    base = fbase(cfg)
    print(f"1) Binance 선물 서버 {base} ({'테스트넷' if cfg.get('testnet') else '실서버'})")
    try:
        stime = http("GET", base + "/fapi/v1/time")["serverTime"]
        print(f"   OK. 서버 시간과 이 컴퓨터 시간 차이 {stime - int(time.time() * 1000)} ms (봇은 매번 자동 보정)")
    except Exception as e:
        print("   실패:", e); return
    print(f"2) 모드: dry_run={cfg['dry_run']}, 레버리지 {cfg['leverage']}배 (허용 1·2), 숏=꺼짐, 펀딩 한도 {cfg['max_funding_rate'] * 100:.3f}%/8h")
    try:
        print(f"3) 공개 시세: BTCUSDT 선물 {price(cfg, 'BTCUSDT')}, 펀딩 {funding_rate(cfg, 'BTCUSDT') * 100:.4f}%")
    except Exception as e:
        print("3) 공개 시세 실패:", e)
    print(f"4) 텔레그램: {'설정됨' if tg_enabled(cfg) else '없음'} (c4봇과 공유={cfg['telegram_shared_with_c4']})")
    if not cfg["api_key"]:
        print("5) API 키 없음 → 키 확인 생략 (모의는 키 없이 돼요)"); return
    for d, k in other_keys(cfg).items():
        print(f"   API 키: {d} 와 {'같은 키 ❌ (선물 전용 키를 따로 만드세요)' if k == fp(cfg['api_key']) else '다른 키 ✅'}")
    try:
        print(f"5) 선물 지갑 USDT 사용 가능 {usdt_available(cfg):.2f}")
        try:
            check_account_mode(cfg); print("   계정 모드: 단방향 + 단일자산 ✅")
        except ModeError as e:
            print("   ⚠️", e)
        st = load_json(state_path(cfg), None)
        for c in cfg["coins"]:
            mt, lv = symbol_config(cfg, sym_of(c)); amt = position_info(cfg, sym_of(c))["amt"]
            rec = (st or {}).get("sleeves", {}).get(c, {}).get("qty", 0) if st else 0
            flag = "" if (mt == "ISOLATED" and lv == cfg["leverage"]) else f" → 진입 때 격리 {cfg['leverage']}배로 맞춰요"
            warn = "" if abs(amt - rec) < 1e-9 else f" ⚠️ 거래소 포지션 {amt:g} ≠ 봇 기록 {rec:g}"
            print(f"   {c}: {mt} {lv}배{flag}{warn}")
        oo = signed(cfg, "GET", "/fapi/v1/openOrders")
        mine = [o for o in oo if str(o.get("clientOrderId", "")).startswith(cfg["client_order_prefix"])]
        try:
            ao = signed(cfg, "GET", "/fapi/v1/openAlgoOrders")
            ao = ao.get("orders", ao) if isinstance(ao, dict) else ao
        except Exception:
            ao = []
        mine_a = [a for a in ao if str(a.get("clientAlgoId", "")).startswith(cfg["client_order_prefix"])]
        print(f"   열린 주문: S7F {len(mine)}건 / 전체 {len(oo)}건, 비상손절(algo) S7F {len(mine_a)}건")
    except Exception as e:
        print("5) API 키 확인 실패:", e); return
    if cfg.get("testnet"):
        print("6) 테스트넷 키는 권한 조회(apiRestrictions)가 없어요 → 생략"); return
    try:
        r = key_permissions(cfg)
        print(f"6) 키 권한: 선물={r.get('enableFutures')}, 출금={r.get('enableWithdrawals')}, IP제한={r.get('ipRestrict')}, "
              f"현물거래={r.get('enableSpotAndMarginTrading')}")
        if not r.get("enableFutures"): print("   ⚠️ 선물 권한이 꺼져 있어요 (Enable Futures).")
        if r.get("enableWithdrawals"): print("   ⚠️ 출금 권한이 켜져 있어요. 바로 끄세요.")
        if not r.get("ipRestrict"): print("   ⚠️ IP 제한이 꺼져 있어요. <SERVER_IP> 만 허용하세요.")
        if r.get("enableSpotAndMarginTrading"): print("   ⚠️ 현물 거래 권한도 켜져 있어요. 선물 전용 키는 현물을 꺼 두는 게 좋아요.")
    except Exception as e:
        print("6) 키 권한 조회 실패:", e)

def cmd_prepare(cfg):
    """One-time account setup, only when the operator runs it: one-way + single-asset (account-wide) and ISOLATED + leverage per coin."""
    print(f"선물 계정 준비 ({'테스트넷' if cfg.get('testnet') else '실서버'}). 계정 전체 설정을 바꿀 수 있어요.")
    d = signed(cfg, "GET", "/fapi/v1/positionSide/dual")
    if d.get("dualSidePosition") in (True, "true"):
        signed(cfg, "POST", "/fapi/v1/positionSide/dual", {"dualSidePosition": "false"}); print("  포지션 모드: 헤지 → 단방향 ✅")
    else:
        print("  포지션 모드: 단방향 ✅")
    m = signed(cfg, "GET", "/fapi/v1/multiAssetsMargin")
    if m.get("multiAssetsMargin") in (True, "true"):
        signed(cfg, "POST", "/fapi/v1/multiAssetsMargin", {"multiAssetsMargin": "false"}); print("  멀티에셋 → 단일자산 ✅")
    for c in cfg["coins"]:
        try:
            ensure_trade_mode(cfg, sym_of(c), cfg["leverage"]); print(f"  {c}: 격리 {cfg['leverage']}배 ✅")
        except Exception as e:
            print(f"  {c}: 실패 → {e}")

def config_set(updates):
    dst = os.path.join(HERE, "config.json")
    base = load_json(dst, None) or load_json(os.path.join(HERE, "config.example.json"), {})
    base.update(updates)
    save_json(dst, base); os.chmod(dst, 0o600)

def env_set(updates):
    p = os.path.join(HERE, ".env")
    lines = [l.rstrip("\n") for l in open(p, encoding="utf-8")] if os.path.exists(p) else []
    for k, v in updates.items():
        lines = [l for l in lines if not l.startswith(k + "=")] + [f"{k}={v}"]
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    os.chmod(p, 0o600)

def cmd_import_c4(args):
    """Copy telegram fields from c4bot's config (same shared Telegram bot as spot S7). Values are never printed.
    The Binance key is NOT copied: the futures bot must use its own futures-only key (set-keys)."""
    src = os.path.expanduser("~/c4bot/config.json")
    if not os.path.exists(src):
        sys.exit(f"{src} 이 없어요.")
    c4 = load_json(src, {})
    done = {k: c4[k] for k in ("telegram_token", "telegram_chat_id") if c4.get(k)}
    config_set(done)
    print("복사 완료 (값은 표시 안 함):", ", ".join(done) or "없음")
    print("Binance 키는 복사하지 않아요. 선물 전용 키를 만들어 set-keys 로 넣으세요.")

def cmd_set_keys():
    k = getpass.getpass("S7봇F 선물 전용 Binance API Key (화면에 안 보여요): ").strip()
    s = getpass.getpass("API Secret (화면에 안 보여요): ").strip()
    if len(k) < 20 or len(s) < 20:
        sys.exit("키 길이가 이상해요.")
    env_set({ENV_PREFIX + "API_KEY": k, ENV_PREFIX + "API_SECRET": s})
    print(f"저장 완료: .env (권한 600, 지문 {fp(k)[:6]}…, 값은 표시 안 함)")

# ---------------------------------------------------------------- (1.2) repair-journal
def _iso_ms(x):
    try:
        return int(datetime.fromisoformat(str(x)).timestamp() * 1000)
    except (TypeError, ValueError):
        return None

def sell_broken(h, buy):
    """Why a SELL history row looks wrong (price 0 / qty 0 / loss >= 90 % of the margin), else None."""
    if h.get("side") != "SELL" or h.get("dry"):
        return None
    px = h.get("price")
    if not isinstance(px, (int, float)) or px <= 0:
        return "종료가 0"
    if float(h.get("qty") or 0) <= 0:
        return "수량 0"
    if buy and h.get("pnl_usdt") is not None:
        m = (float(buy.get("quote") or 0) + float(buy.get("fee") or 0)) / (float(buy.get("lev") or 1) or 1)
        if m and float(h["pnl_usdt"]) <= -0.9 * m:
            return "손익 -90% 이하"
    return None

def cmd_repair_journal(cfg, args):
    """Re-book SELL rows of the state history from the exchange: userTrades first, then income (API, then local ledger).
    Preview by default; --apply backs up the state file to backups/repair-*/ and fixes the row + the sleeve cash."""
    coin = next((a.upper() for a in args if not a.startswith("--")), None)
    allm, apply = "--all" in args, "--apply" in args
    if cfg["dry_run"]:
        print("모의(dry) 모드예요. 거래소 체결이 없어서 고칠 게 없어요."); return
    with Lock(60) as ok:
        if not ok:
            print("다른 실행(run/tick)이 끝나지 않았어요. 잠시 뒤 다시 실행하세요."); return
        sp = state_path(cfg); st = load_json(sp, None)
        if not st:
            print(f"{os.path.basename(sp)} 이 없어요."); return
        hist = st.get("history") or []; last_buy = {}; fixes = []; ledger = None; misses = []
        for i, h in enumerate(hist):
            c = h.get("coin")
            if h.get("side") == "BUY":
                last_buy[c] = h; continue
            buy = last_buy.pop(c, None)
            if h.get("side") != "SELL" or h.get("dry") or (coin and c != coin) or not buy:
                continue
            why = sell_broken(h, buy)
            if not why and not allm:
                continue
            sym = sym_of(c); bq = float(buy.get("qty") or 0); bquote = float(buy.get("quote") or 0); bfee = float(buy.get("fee") or 0)
            a = int(buy.get("entry_ms") or ((_iso_ms(buy.get("t")) or 0) - 30 * 60_000)) - 60_000
            se = _iso_ms(h.get("t")) or now_ms(); b = se + 30 * 60_000
            nxt = next((_iso_ms(x.get("t")) for x in hist[i + 1:] if x.get("coin") == c and x.get("side") == "BUY"), None)
            if nxt:
                b = min(b, nxt - 1000)
            new = None
            try:
                fs = fills_summary(cfg, [x for x in user_trades(cfg, sym, a, b) if x.get("side") == "SELL"], "SELL")
                if bq > 0 and fs["qty"] >= bq * 0.999 - 1e-12:
                    new = {"qty": fs["qty"], "price": fs["avg"], "quote": fs["quote"], "fee": fs["fee"],
                           "funding": funding_paid(cfg, sym, a, b), "src": "fills"}
            except Exception as e:
                log(f"repair {c} userTrades 실패: {type(e).__name__}")
            if not new:
                inc, srcn = None, "income"
                try:
                    inc = income_exit(cfg, sym, a, b)
                except Exception as e:
                    log(f"repair {c} income 실패: {type(e).__name__}")
                if not inc:
                    ledger = read_income() if ledger is None else ledger
                    inc, srcn = income_exit(cfg, sym, a, b, rows=ledger), "ledger"
                if inc and bq > 0:
                    quote = bquote + inc["realized"]
                    new = {"qty": bq, "price": quote / bq, "quote": round(quote, 8), "fee": round(max(0.0, -inc["commission"] - bfee), 8),
                           "funding": round(inc["funding"], 8), "src": srcn}
            if not new:
                misses.append(f"  {c} {str(h.get('t'))[:16]} ({why or '확인'}): 거래소 기록을 못 찾았어요 → 그대로 둬요"); continue
            pnl = new["quote"] - new["fee"] + new["funding"] - bquote - bfee
            if not why and abs(pnl - float(h.get("pnl_usdt") or 0)) < max(0.05, 0.005 * bquote):
                continue
            fixes.append((h, c, why or "거래소와 차이", new, round(pnl, 4)))
        print(f"S7F repair-journal ({os.path.basename(sp)}{', ' + coin if coin else ''}{', 전체 비교' if allm else ''})")
        for h, c, why, new, pnl in fixes:
            delta = (new["quote"] - new["fee"] + new["funding"]) - (float(h.get("quote") or 0) - float(h.get("fee") or 0) + float(h.get("funding") or 0))
            print(f"  {c} {str(h.get('t'))[:16].replace('T', ' ')} {why}: 기록 ${float(h.get('pnl_usdt') or 0):+.2f} (종료가 {h.get('price')}) "
                  f"→ 거래소 ${pnl:+.2f} (종료가 {new['price']:.6g}, {new['src']}) · {c} 슬리브 현금 {delta:+.2f}")
        for m in misses:
            print(m)
        if not fixes:
            print("고칠 기록이 없어요 ✅"); return
        if not apply:
            print(f"{len(fixes)}건 고칠 수 있어요. 아직 아무것도 안 바꿨어요 (미리보기). 고치려면 끝에 --apply 를 붙여 다시 실행하세요."); return
        bdir = os.path.join(HERE, "backups", "repair-" + now_kst().strftime("%Y%m%d-%H%M%S"))
        os.makedirs(bdir, exist_ok=True)
        with open(sp, "rb") as fi, open(os.path.join(bdir, os.path.basename(sp)), "wb") as fo:
            fo.write(fi.read())
        for h, c, why, new, pnl in fixes:
            old_q, old_fee, old_f = float(h.get("quote") or 0), float(h.get("fee") or 0), float(h.get("funding") or 0)
            sl = st["sleeves"].get(c)
            if sl is not None:
                sl["cash"] += (new["quote"] - new["fee"] + new["funding"]) - (old_q - old_fee + old_f)
            st["fees_total"] = round(st.get("fees_total", 0) + new["fee"] - old_fee, 8)
            st["funding_total"] = round(st.get("funding_total", 0) + new["funding"] - old_f, 8)
            h.update(qty=new["qty"], price=new["price"], quote=new["quote"], fee=new["fee"], funding=new["funding"], pnl_usdt=pnl,
                     src=new["src"], repaired=f"{now_kst().isoformat()[:16]} {why}: was pnl {h.get('pnl_usdt')} price {h.get('price')}")
        save_json(sp, st)
        print(f"적용: {len(fixes)}건 고침. 백업 → {bdir}")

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
        self.orders, self.algos, self.trades, self.income, self.calls = {}, {}, [], [], []
        self.nid = 1000
        self.trade_lag = 0; self.income_fills = False; self.order_get_fail = False; self.pos_fail = False; self.post_lost = False
    def unlag(self):
        for t in self.trades:
            t["_lag"] = 0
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
            self.income.append({"symbol": sym, "incomeType": "COMMISSION", "income": str(-fee), "asset": "USDT", "time": self.clock()})
            if o["side"] == "SELL":
                self.income.append({"symbol": sym, "incomeType": "REALIZED_PNL", "income": str(rp), "asset": "USDT", "time": self.clock()})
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
            if self.pos_fail:
                raise HttpError(503, "Service Unavailable")
            a = self.pos.get(sym, 0.0); e = self.ent.get(sym, 0.0); lv = self.lev.get(sym, 20)
            return [{"symbol": sym, "positionAmt": str(a), "entryPrice": str(e), "markPrice": str(self.px.get(sym, 0)),
                     "liquidationPrice": str(round(e * (1 - 1 / lv + 0.005), 6) if a > 0 and lv > 1 else 0)}]
        if path == "/fapi/v3/balance":
            return [{"asset": "USDT", "balance": str(self.bal), "availableBalance": str(self.bal)}]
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
                self._fill(o, q, px, False)
                if self.post_lost:
                    raise HttpError(503, "timeout (order went through)")
                return dict(o)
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
                raise HttpError(503, "Service Unavailable")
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
        if path == "/fapi/v1/userTrades":
            out = []
            for t in self.trades:
                if t["symbol"] == sym and prm["startTime"] <= t["time"] <= prm["endTime"]:
                    if t.get("_lag", 0) > 0:
                        t["_lag"] -= 1; continue
                    out.append({k: v for k, v in t.items() if k != "_lag"})
            return out
        if path == "/fapi/v1/income":
            return [r for r in self.income if r["symbol"] == sym and r["incomeType"] == prm["incomeType"]
                    and r["time"] >= prm["startTime"] and r["time"] <= prm.get("endTime", 10 ** 15)]
        if path == "/fapi/v1/openOrders":
            return [dict(o) for o in self.orders.values() if o["status"] in ("NEW", "PARTIALLY_FILLED") and (not sym or o["symbol"] == sym)]
        if path == "/fapi/v1/openAlgoOrders":
            return [dict(a) for a in self.algos.values() if a["algoStatus"] == "NEW"]
        if path == "/sapi/v1/account/apiRestrictions":
            return {"enableFutures": True, "enableWithdrawals": False, "ipRestrict": True, "enableSpotAndMarginTrading": False}
        raise AssertionError(f"unexpected call {method} {path}")

# ================================================================ selftest
def _flt(sym, tick=0.01, step=0.001):
    return {"symbol": sym, "status": "TRADING", "base": sym[:-4], "quote": "USDT", "contract": "PERPETUAL", "tick": tick, "step": step,
            "min_qty": step, "max_mkt_qty": 1e9, "min_notional": 5.0, "tags": [], "types": ["LIMIT", "MARKET"]}

def cmd_selftest():
    import tempfile, contextlib
    g = globals()
    s = sign("NhqPtmdSJYdKjVHjA7PZj4Mge3R5YNiP1e3UZjInClVN65XAbvqqM6A7H5fATj0j",
             "symbol=LTCBTC&side=BUY&type=LIMIT&timeInForce=GTC&quantity=1&price=0.1&recvWindow=5000&timestamp=1499827319559")
    assert s == "c8db56825ae71d6d79447849e617115f4a920fa2acdcab2b053c4b2838bd6b71", s
    assert floor_step(0.123456, 0.001) == 0.123 and fmt_num(0.123, 0.001) == "0.123"
    # ---- 0) hard limits: leverage 1 or 2 only, no shorts
    for bad in (0, 3, 1.5, "2", True, 10, -1):
        try:
            validate_cfg(dict(DEFAULT_CFG, leverage=bad)); raise AssertionError(f"leverage {bad!r} accepted")
        except SystemExit:
            pass
    assert validate_cfg(dict(DEFAULT_CFG, leverage=2))["leverage"] == 2 and validate_cfg(dict(DEFAULT_CFG, leverage=1.0))["leverage"] == 1
    try:
        validate_cfg(dict(DEFAULT_CFG, allow_short=True)); raise AssertionError("short accepted")
    except SystemExit:
        pass
    # exchangeInfo filters
    fi = parse_ffilters({"symbol": "ARBUSDT", "status": "TRADING", "baseAsset": "ARB", "quoteAsset": "USDT", "contractType": "PERPETUAL",
                         "filters": [{"filterType": "PRICE_FILTER", "tickSize": "0.0001"}, {"filterType": "LOT_SIZE", "stepSize": "0.1", "minQty": "0.1"},
                                     {"filterType": "MARKET_LOT_SIZE", "stepSize": "1", "minQty": "1", "maxQty": "1000000"},
                                     {"filterType": "MIN_NOTIONAL", "notional": "5"}], "underlyingSubType": ["Layer-2"]})
    assert fi["tick"] == 0.0001 and fi["step"] == 1.0 and fi["min_qty"] == 1.0 and fi["min_notional"] == 5.0 and tradable(fi)
    # ---- 1) signal calculation (identical to spot S7)
    base = [(i * DAY_MS, 100.0, 102.0, 98.0, 100.0, 1000.0) for i in range(20)]
    good = base + [(20 * DAY_MS, 100.0, 110.0, 99.0, 109.0, 2500.0)]
    assert s7_entry(good)[0] is True
    assert s7_entry(base + [(20 * DAY_MS, 100.0, 110.0, 99.0, 109.0, 1900.0)])[0] is False
    assert s7_entry(base + [(20 * DAY_MS, 100.0, 110.0, 95.0, 106.0, 2500.0)])[0] is False
    assert s7_entry(base + [(20 * DAY_MS, 109.0, 110.0, 99.0, 100.5, 2500.0)])[0] is False
    hi = [list(r) for r in base]; hi[5][4] = 120.0
    assert s7_entry([tuple(r) for r in hi] + [good[-1]])[0] is False
    assert s7_entry(base)[0] is None
    pos = {"signal_t": 20 * DAY_MS, "signal_low": 99.0}
    up = [(d * DAY_MS, 109.0, 112.0, 105.0, 110.0, 1000.0) for d in range(21, 30)]
    assert s7_exit(good + up, pos)[0] is False
    assert s7_exit(good + up + [(30 * DAY_MS, 110.0, 111.0, 104.0, 108.0, 1000.0)], pos)[0] is True
    assert s7_exit(good + up[:3] + [(24 * DAY_MS, 100.0, 101.0, 97.0, 98.5, 1000.0)], pos)[0] is True
    names = ("HERE", "daily_closed", "symbol_filters", "sym_filters", "price", "book", "funding_rate", "est_funding", "now_kst",
             "tg_send", "log", "signed", "http", "SLEEP", "pub", "funding_paid", "position_info", "FILL_RETRY_WAIT")
    saved = {k: g[k] for k in names}
    saved_off = g["_time_offset"]
    try:
        # ---- 2) -1021: clock re-sync and exactly one retry
        urls = []
        def fake_http(method, url, headers=None, timeout=20):
            if "/fapi/v1/time" in url:
                return {"serverTime": int(time.time() * 1000) + 3000}
            urls.append(url)
            if len(urls) == 1:
                raise HttpError(400, '{"code":-1021,"msg":"Timestamp for this request is outside of the recvWindow."}')
            return {"ok": True}
        g["http"] = fake_http; g["log"] = lambda m: None; g["_time_offset"] = -999_999
        assert signed(dict(DEFAULT_CFG, api_key="K" * 64, api_secret="S" * 64), "GET", "/fapi/v1/x") == {"ok": True}
        assert len(urls) == 2 and 2000 < g["_time_offset"] < 4000 and "recvWindow=5000" in urls[1]
        g["http"] = saved["http"]
        # ---- 3) offline end-to-end dry run (fake market)
        coins = DEFAULT_CFG["coins"]
        clock = {"t": datetime(2026, 10, 18, 9, 15, tzinfo=KST), "day": 20}
        market = {c: "flat" for c in coins}; sent = []
        def candles(c, upto):
            rows = []
            for d in range(upto + 1):
                r = (d * DAY_MS, 100.0, 102.0, 98.0, 100.0, 1000.0)
                if market[c] == "signal" and d == upto: r = (d * DAY_MS, 100.0, 110.0, 99.0, 109.0, 2500.0)
                if market[c] == "hold" and d >= 20: r = (d * DAY_MS, 109.0, 112.0, 105.0, 110.0, 1000.0)
                if market[c] == "break" and d >= 20: r = (d * DAY_MS, 100.0, 101.0, 97.0, 98.0, 1000.0)
                if d == 20 and market[c] in ("hold", "break"): r = (20 * DAY_MS, 100.0, 110.0, 99.0, 109.0, 2500.0)
                rows.append(r)
            return rows
        fr = {"rate": 0.0001}
        with tempfile.TemporaryDirectory() as tmp:
            g["HERE"] = tmp
            g["daily_closed"] = lambda cfg, c, limit=60: candles(c, clock["day"])[-limit:]
            g["symbol_filters"] = lambda cfg, cs: {c: _flt(c + "USDT", 0.01, 0.0001) for c in cs}
            g["price"] = lambda cfg, sym: candles(sym[:-4], clock["day"])[-1][4]
            g["funding_rate"] = lambda cfg, sym: fr["rate"]
            g["est_funding"] = lambda cfg, sym, notional, a, b, direction=1: round(-notional * 0.0001, 6)
            g["now_kst"] = lambda: clock["t"]
            g["tg_send"] = lambda cfg, text: sent.append(text)
            cfg = dict(DEFAULT_CFG, max_signal_age_hours=1e12)
            assert cfg["dry_run"] is True and cfg["leverage"] == 1 and cfg["testnet"] is False
            cmd_run(cfg)
            assert sent and "💓" in sent[-1] and "오늘은 주문 없음" in sent[-1]
            clock["day"] += 1; market["BTC"] = market["SOL"] = "signal"
            cmd_run(cfg)
            _, p = latest_plan()
            buys = [o for o in p["orders"] if o["side"] == "BUY"]
            assert sorted(o["coin"] for o in buys) == ["BTC", "SOL"] and all(o["status"] == "done" for o in buys)
            assert all(abs(o["usdt"] - round(min(100 / 6 * 0.995, 40.0), 2)) < 1e-9 for o in buys)
            st = load_json(state_path(cfg), None); qb = st["sleeves"]["BTC"]["qty"]; assert qb > 0 and st["sleeves"]["BTC"]["pos"]
            assert st["sleeves"]["BTC"]["pos"]["stop"]["trigger"] == floor_step(99.0 * 0.95, 0.01)
            cmd_run(cfg)
            assert load_json(state_path(cfg), None)["sleeves"]["BTC"]["qty"] == qb          # retry: no double buy
            market["BTC"] = "hold"; market["SOL"] = "break"; clock["day"] += 1
            cmd_run(cfg)
            st = load_json(state_path(cfg), None)
            assert st["sleeves"]["SOL"]["qty"] == 0 and st["sleeves"]["SOL"]["pos"] is None and st["funding_total"] < 0
            for _ in range(8):
                clock["day"] += 1; cmd_run(cfg)
            assert load_json(state_path(cfg), None)["sleeves"]["BTC"]["qty"] == qb
            clock["day"] += 1; cmd_run(cfg)
            assert load_json(state_path(cfg), None)["sleeves"]["BTC"]["qty"] == 0             # day 10 -> closed
            # kill switch blocks entries
            market["ETH"] = "signal"; clock["day"] += 1
            set_kill(True, "test"); cmd_run(cfg)
            assert load_json(state_path(cfg), None)["sleeves"]["ETH"]["qty"] == 0
            set_kill(False, "test"); cmd_run(cfg)
            assert load_json(state_path(cfg), None)["sleeves"]["ETH"]["qty"] > 0
            # funding too high -> entry skipped
            market["XRP"] = "signal"; market["ETH"] = "hold"; clock["day"] += 1; fr["rate"] = 0.0012
            cmd_run(cfg)
            assert load_json(state_path(cfg), None)["sleeves"]["XRP"]["qty"] == 0 and "펀딩비" in sent[-1]
            fr["rate"] = 0.0001
            # budget cap (margin)
            market["XRP"] = "signal"; clock["day"] += 1
            cmd_run(dict(cfg, budget_cap_usdt=1.0))
            assert load_json(state_path(cfg), None)["sleeves"]["XRP"]["qty"] == 0
            # 2x dry: notional = 2 x margin; equity stays cash + qty x price
            market["XRP"] = "signal"; clock["day"] += 1
            cmd_run(dict(cfg, leverage=2))
            sx = load_json(state_path(cfg), None)["sleeves"]["XRP"]
            assert abs(sx["pos"]["notional"] - 2 * sx["pos"]["margin"]) < 1e-3 and sx["pos"]["leverage"] == 2
            assert abs((sx["cash"] + sx["qty"] * 109.0) - 100 / 6) < 0.1                       # value right after entry ~ sleeve
            # ---- (1.3) manual close, dry: dry path only (no signed API), booked as 'manual', Telegram note; bad / flat coin -> error, no change
            def no_signed(*a, **k):
                raise AssertionError("dry close must not call the signed API")
            g["signed"] = no_signed; n_sent = len(sent)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                txt = cmd_close(cfg, ["xrp"])
            st = load_json(state_path(cfg), None); sx = st["sleeves"]["XRP"]
            assert sx["qty"] == 0 and sx["pos"] is None and st["history"][-1]["reason"] == "manual" and st["history"][-1]["price"] > 0
            assert "봇보드/수동 종료" in txt and "모의" in txt and len(sent) == n_sent + 1 and "봇보드/수동 종료" in sent[-1]
            before = open(state_path(cfg)).read()
            for bad in (["XRP"], ["DOGE"], [], ["ET H"], ["../x"]):
                try:
                    cmd_close(cfg, bad); raise AssertionError(bad)
                except SystemExit as e:
                    assert e.code not in (None, 0), bad
            assert open(state_path(cfg)).read() == before and len(sent) == n_sent + 1
            # the day's plan still has a SELL for a coin closed by hand -> skipped, nothing sold
            plx = {"plan_id": "x", "orders": [{"coin": "XRP", "side": "SELL", "qty": 1.0, "status": "pending"}]}
            rep_x = execute_orders(cfg, st, plx, os.path.join(tmp, "plan_x.json"))
            assert plx["orders"][0]["status"] == "skipped" and "이미 정리된" in rep_x[0] and len(st["history"]) == len(load_json(state_path(cfg), None)["history"])
            g["signed"] = saved["signed"]
            # ---- 4) LIVE with a fake futures exchange
            ex = FakeFutures(lambda: now_ms())
            g.update(signed=ex, price=lambda cfg, s: ex.px[s], book=lambda cfg, s: (round(ex.px[s] - 0.01, 2), round(ex.px[s] + 0.01, 2)),
                     sym_filters=lambda cfg, s: _flt(s), SLEEP=lambda s: None,
                     funding_rate=lambda cfg, s: fr["rate"])
            live = dict(DEFAULT_CFG, dry_run=False, leverage=2, api_key="K" * 64, api_secret="S" * 64, maker_wait_sec=0,
                        telegram_token="111:AAA_s7f_token_xxxxxxxxxxxxxxxxxxxxxxx", telegram_chat_id="777")
            lst = {"sleeves": {c: {"cash": 100 / 6, "qty": 0.0, "pos": None} for c in ("BTC", "ETH", "SOL")}, "history": [],
                   "funding_total": 0.0, "fees_total": 0.0}
            ex.px.update({"BTCUSDT": 100.0, "ETHUSDT": 50.0, "SOLUSDT": 20.0}); ex.auto_fill_maker = True
            r = live_fill(live, lst, {"coin": "BTC", "side": "BUY", "usdt": 40.0, "signal_t": 0, "signal_low": 95.0}, _flt("BTCUSDT"))
            sl = lst["sleeves"]["BTC"]; ps = sl["pos"]
            assert ex.mt["BTCUSDT"] == "ISOLATED" and ex.lev["BTCUSDT"] == 2                 # set + read back before the order
            ent = [c for c in ex.calls if c[1] == "/fapi/v1/order" and c[0] == "POST"]
            assert ent[0][2]["timeInForce"] == "GTX" and ent[0][2]["newClientOrderId"].startswith("s7f_B_BTC")
            assert ps["margin"] <= 100 / 6 * 0.995 + 1e-9 and abs(ps["notional"] - 2 * ps["margin"]) < 1e-3
            assert abs(ex.pos["BTCUSDT"] - sl["qty"]) < 1e-12 and ps["maker"] is True
            al = list(ex.algos.values())[-1]
            assert al["type"] == "STOP_MARKET" and al["reduceOnly"] == "true" and al["triggerPrice"] == "90.25" and al["side"] == "SELL"
            assert al["clientAlgoId"].startswith("s7f_S_BTC") and "closePosition" not in al and "stopPrice" not in al
            assert abs((sl["cash"] + sl["qty"] * 99.99) - (100 / 6 - ps["fees"])) < 1e-6   # spot-equivalent equity exact at fill
            # signal exit: cancels the disaster stop, reduceOnly maker sell, P&L incl. fees + funding
            clock["t"] += timedelta(hours=30); ex.funding("BTCUSDT", -0.01); ex.set_price("BTCUSDT", 110.0)
            cash0, q0 = sl["cash"], sl["qty"]
            r = live_fill(live, lst, {"coin": "BTC", "side": "SELL", "qty": q0}, _flt("BTCUSDT"))
            assert al["algoStatus"] == "CANCELED" and ex.pos["BTCUSDT"] == 0 and sl["qty"] == 0 and sl["pos"] is None
            ex_sell = [c for c in ex.calls if c[1] == "/fapi/v1/order" and c[0] == "POST"][-1][2]
            assert ex_sell["reduceOnly"] == "true" and ex_sell["side"] == "SELL"
            exp = cash0 + q0 * 110.01 * (1 - FakeFutures.MAKER) - 0.01
            assert abs(sl["cash"] - exp) < 1e-6 and abs(lst["funding_total"] + 0.01) < 1e-9 and "펀딩 $-0.0100" in r["text"]
            assert abs(sl["cash"] - (ex.bal - 1000 + 100 / 6)) < 1e-6                          # bot books exactly what the exchange did
            # maker not filled -> MARKET fallback for the rest
            ex.auto_fill_maker = False
            live_fill(live, lst, {"coin": "BTC", "side": "BUY", "usdt": 40.0, "signal_t": 0, "signal_low": 100.0}, _flt("BTCUSDT"))
            kinds = [c[2]["type"] for c in ex.calls if c[1] == "/fapi/v1/order" and c[0] == "POST"][-3:]
            assert kinds == ["LIMIT", "LIMIT", "MARKET"] and sl["qty"] > 0 and sl["pos"]["maker"] is False
            # disaster stop fires on the exchange -> tick books it
            ex.set_price("BTCUSDT", 94.0)
            msgs = follow_stops(live, lst)
            assert sl["qty"] == 0 and sl["pos"] is None and "비상손절" in msgs[0] and ex.pos["BTCUSDT"] == 0
            # stop placement failure -> retried by the next tick
            ex.algo_404 = True; ex.auto_fill_maker = True
            try:
                live_fill(live, lst, {"coin": "SOL", "side": "BUY", "usdt": 40.0, "signal_t": 0, "signal_low": 19.0}, _flt("SOLUSDT"))
            except Exception:
                pass
            assert lst["sleeves"]["SOL"]["pos"]["stop"] is None
            ex.algo_404 = False
            follow_stops(live, lst)
            assert lst["sleeves"]["SOL"]["pos"]["stop"]["kind"] == "algo"
            # closed in the app -> tick notices, cancels the stop, books the fills
            place_market(live, _flt("SOLUSDT"), "SELL", ex.pos["SOLUSDT"], "manual1")
            msgs = follow_stops(live, lst)
            assert lst["sleeves"]["SOL"]["pos"] is None and "봇 밖에서" in msgs[0]
            # leverage read-back mismatch -> ModeError, no order
            n = len(ex.orders); ex.lev_override["ETHUSDT"] = 5
            try:
                live_fill(live, lst, {"coin": "ETH", "side": "BUY", "usdt": 40.0, "signal_t": 0, "signal_low": 45.0}, _flt("ETHUSDT")); raise AssertionError
            except ModeError:
                pass
            ex.lev_override.clear(); ex.mt["ETHUSDT"] = "CROSSED"; ex.refuse_isolated.add("ETHUSDT")                        # cannot switch to ISOLATED
            try:
                live_fill(live, lst, {"coin": "ETH", "side": "BUY", "usdt": 40.0, "signal_t": 0, "signal_low": 45.0}, _flt("ETHUSDT")); raise AssertionError
            except ModeError:
                pass
            ex.refuse_isolated.clear(); ex.dual = True                                          # hedge mode
            try:
                live_fill(live, lst, {"coin": "ETH", "side": "BUY", "usdt": 40.0, "signal_t": 0, "signal_low": 45.0}, _flt("ETHUSDT")); raise AssertionError
            except ModeError:
                pass
            ex.dual = False; ex.pos["ETHUSDT"] = 0.3                                            # someone else's position
            try:
                live_fill(live, lst, {"coin": "ETH", "side": "BUY", "usdt": 40.0, "signal_t": 0, "signal_low": 45.0}, _flt("ETHUSDT")); raise AssertionError
            except RuntimeError as e:
                assert "이미 선물 포지션" in str(e)
            assert len(ex.orders) == n and lst["sleeves"]["ETH"]["qty"] == 0
            # ---- (1.2) delayed fills: userTrades lags behind the order (the LAB bug in scalp)
            def lf(*a):
                clock["t"] += timedelta(minutes=10); return live_fill(*a)
            ex.pos["ETHUSDT"] = 0.0; ex.income_fills = True; ex.auto_fill_maker = False
            lst["coins"] = ["BTC", "ETH", "SOL"]
            def hist_ok():
                return all(isinstance(h.get("price"), (int, float)) and h["price"] > 0 for h in lst["history"])
            def bal_ok(c, b0, c0, n0):
                return abs((lst["sleeves"][c]["cash"] - c0) - (ex.bal - b0 + n0)) < 1e-6
            # (a) entry fill hidden through all retries -> GET order avgPrice, position + stop recorded
            b0, c0 = ex.bal, lst["sleeves"]["ETH"]["cash"]; ex.trade_lag = 99
            r = lf(live, lst, {"coin": "ETH", "side": "BUY", "usdt": 40.0, "signal_t": 0, "signal_low": 45.0}, _flt("ETHUSDT"))
            se = lst["sleeves"]["ETH"]
            assert se["qty"] > 0 and abs(se["qty"] - ex.pos["ETHUSDT"]) < 1e-12 and se["pos"]["fill_src"] == "order" and "주문 기록" in r["text"]
            assert se["pos"]["stop"]["kind"] == "algo" and lst["history"][-1]["src"] == "order" and not se.get("pending_entry")
            assert abs((b0 - ex.bal) - se["pos"]["fees"]) < 1e-9 and abs((c0 - se["cash"]) - (se["pos"]["notional"] + se["pos"]["fees"])) < 1e-9
            # (b) exit fill hidden 2 calls -> the retry finds it (fills)
            ex.trade_lag = 2; ex.set_price("ETHUSDT", 55.0)
            r = lf(live, lst, {"coin": "ETH", "side": "SELL", "qty": se["qty"]}, _flt("ETHUSDT"))
            assert se["qty"] == 0 and se["pos"] is None and lst["history"][-1].get("src") is None and lst["history"][-1]["price"] > 50
            # (c) exit fill hidden for good -> GET order avgPrice (never price 0)
            ex.trade_lag = 0; lf(live, lst, {"coin": "ETH", "side": "BUY", "usdt": 40.0, "signal_t": 0, "signal_low": 45.0}, _flt("ETHUSDT"))
            ex.trade_lag = 99; b0, c0, n0 = ex.bal, se["cash"], se["pos"]["notional"]
            r = lf(live, lst, {"coin": "ETH", "side": "SELL", "qty": se["qty"]}, _flt("ETHUSDT"))
            assert se["qty"] == 0 and se["pos"] is None and lst["history"][-1]["src"] == "order" and abs(lst["history"][-1]["price"] - 54.99) < 0.02
            assert bal_ok("ETH", b0, c0, n0) and "-100" not in r["text"]
            # (d) exit hidden + GET order failing -> 'closing' (no new order), next tick finds the fills
            ex.trade_lag = 0; ex.order_get_fail = False
            lf(live, lst, {"coin": "ETH", "side": "BUY", "usdt": 40.0, "signal_t": 0, "signal_low": 45.0}, _flt("ETHUSDT"))
            ex.trade_lag = 99; ex.order_get_fail = True; b0, c0, n0 = ex.bal, se["cash"], se["pos"]["notional"]; q0 = se["qty"]
            live_m = dict(live, maker_attempts=0)
            r = lf(live_m, lst, {"coin": "ETH", "side": "SELL", "qty": q0}, _flt("ETHUSDT"))
            assert "체결 기록이 아직" in r["text"] and se["closing"]["why"] == "signal" and se["qty"] == q0 and ex.pos["ETHUSDT"] == 0
            n_post = len([c for c in ex.calls if c[0] == "POST" and c[1] == "/fapi/v1/order"])
            r = lf(live_m, lst, {"coin": "ETH", "side": "SELL", "qty": q0}, _flt("ETHUSDT"))   # 09:45 retry: no second sell
            assert len([c for c in ex.calls if c[0] == "POST" and c[1] == "/fapi/v1/order"]) == n_post and se["closing"]
            assert "ETH" in status_text(live, lst) and "체결 기록 확인 중" in status_text(live, lst)
            ex.unlag(); ex.order_get_fail = False
            msgs = follow_stops(live, lst)
            assert se["qty"] == 0 and se["pos"] is None and not se.get("closing") and lst["history"][-1].get("src") is None and bal_ok("ETH", b0, c0, n0)
            assert msgs and "청산" in msgs[0]
            # (e) disaster stop fires, fills hidden for good -> stop's actual order avgPrice
            ex.trade_lag = 0; lf(live, lst, {"coin": "ETH", "side": "BUY", "usdt": 40.0, "signal_t": 0, "signal_low": 45.0}, _flt("ETHUSDT"))
            ex.trade_lag = 99; b0, c0, n0 = ex.bal, se["cash"], se["pos"]["notional"]; ex.set_price("ETHUSDT", 40.0)
            msgs = follow_stops(live, lst)
            assert se["pos"] is None and lst["history"][-1]["src"] == "order" and lst["history"][-1]["price"] == 40.0 and "비상손절" in msgs[0]
            assert bal_ok("ETH", b0, c0, n0)
            # (f) closed in the app, fills + orders unreadable -> closing, then booked from income after EXIT_BOOK_TRIES ticks
            ex.set_price("ETHUSDT", 50.0); ex.trade_lag = 0
            lf(live, lst, {"coin": "ETH", "side": "BUY", "usdt": 40.0, "signal_t": 0, "signal_low": 45.0}, _flt("ETHUSDT"))
            ex.trade_lag = 99; b0, c0, n0 = ex.bal, se["cash"], se["pos"]["notional"]; ex.set_price("ETHUSDT", 52.0)
            place_market(live, _flt("ETHUSDT"), "SELL", ex.pos["ETHUSDT"], "manual2")
            msgs = follow_stops(live, lst)
            assert se["closing"]["why"] == "closed_outside" and se["pos"] and "체결 기록이 아직" in msgs[0]
            for _ in range(EXIT_BOOK_TRIES - 1):
                assert follow_stops(live, lst) == [] and se.get("closing")
            msgs = follow_stops(live, lst)
            assert se["pos"] is None and not se.get("closing") and lst["history"][-1]["src"] == "income" and "거래소 손익 기록" in msgs[0]
            assert abs(lst["history"][-1]["price"] - 52.0) < 1e-6 and bal_ok("ETH", b0, c0, n0) and hist_ok()
            # (g) entry: the order response is lost (timeout) -> pending, no duplicate order, tick adopts the real position
            ex.trade_lag = 0; ex.post_lost = True; n_ord = len(ex.orders)
            pl = {"plan_id": "t", "orders": [{"coin": "SOL", "side": "BUY", "usdt": 40.0, "signal_t": 0, "signal_low": 19.0, "status": "pending"}]}
            lst["sleeves"]["SOL"].update(qty=0.0, pos=None); ex.pos["SOLUSDT"] = 0.0
            pp = os.path.join(tmp, "plan_t.json"); live_l = live_m
            g["symbol_filters"] = lambda cfg_, cs: {c_: _flt(c_ + "USDT") for c_ in cs}
            rep_ = execute_orders(live_l, lst, pl, pp)
            ss = lst["sleeves"]["SOL"]
            assert pl["orders"][0]["status"] == "pending_check" and ss.get("pending_entry") and ex.pos["SOLUSDT"] > 0 and ss["qty"] == 0
            assert "체결 확인이 안 됐어요" in rep_[0] and margin_in_use(lst) >= ss["pending_entry"]["margin"] > 5
            ex.post_lost = False
            pl["orders"].append({"coin": "SOL", "side": "BUY", "usdt": 40.0, "signal_t": 0, "signal_low": 19.0, "status": "pending"})
            execute_orders(live_l, lst, pl, pp)
            assert pl["orders"][1]["status"] == "skipped" and len(ex.orders) == n_ord + 1                # no second entry order
            msgs = follow_stops(live, lst)
            assert not ss.get("pending_entry") and abs(ss["qty"] - ex.pos["SOLUSDT"]) < 1e-12 and ss["pos"]["fill_src"] in ("order", "fills", "position")
            assert ss["pos"]["stop"]["kind"] == "algo" and "늦게 확인" in msgs[0]
            # (h) entry pending but nothing filled -> cleared, nothing booked
            place_market(live, _flt("SOLUSDT"), "SELL", ex.pos["SOLUSDT"], "manual3"); follow_stops(live, lst)
            assert ss["pos"] is None and ex.pos["SOLUSDT"] == 0
            ss.update(pending_entry={"base": "s7f_B_SOL_x", "ids": [], "t0": now_ms(), "signal_t": 0, "signal_low": 19.0, "lev": 2, "margin": 30})
            msgs = follow_stops(live, lst)
            assert not ss.get("pending_entry") and ss["qty"] == 0 and "체결이 없었어요" in msgs[0]
            # (i) entry: fills hidden + GET order and positionRisk failing -> pending (EntryPending), never '체결 없음'
            ss_c = ss["cash"]; ex.trade_lag = 99; ex.order_get_fail = True; ex.auto_fill_maker = True
            calls0 = len(ex.calls)
            orig_pi = g["position_info"]; cnt = {"n": 0}
            def pi_flaky(cfg_, sym_):
                cnt["n"] += 1
                if cnt["n"] > 1: raise HttpError(503, "down")
                return orig_pi(cfg_, sym_)
            g["position_info"] = pi_flaky
            try:
                lf(live, lst, {"coin": "SOL", "side": "BUY", "usdt": 40.0, "signal_t": 0, "signal_low": 19.0}, _flt("SOLUSDT")); raise AssertionError
            except EntryPending:
                pass
            finally:
                g["position_info"] = orig_pi
            assert ss.get("pending_entry") and ss["qty"] == 0 and ss["cash"] == ss_c
            ex.order_get_fail = False
            follow_stops(live, lst)
            assert not ss.get("pending_entry") and abs(ss["qty"] - ex.pos["SOLUSDT"]) < 1e-12 and ss["pos"]["stop"]
            ex.trade_lag = 0; ex.unlag()
            # (j) repair-journal: a 1.1-style broken row (price 0, -100 %) is re-booked from userTrades
            lf(live, lst, {"coin": "SOL", "side": "SELL", "qty": ss["qty"]}, _flt("SOLUSDT"))
            good = dict(lst["history"][-1]); sp_ = state_path(live)
            bad = dict(good, qty=0.0, price=0.0, quote=0.0, fee=0.0, pnl_usdt=-30.0); bad.pop("src", None)
            lst["history"][-1] = bad
            cash_good = ss["cash"]; ss["cash"] = cash_good - (good["quote"] - good["fee"]) + 0.0
            save_json(sp_, lst)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                cmd_repair_journal(live, ["SOL"])
            o_ = buf.getvalue()
            assert "1건 고칠 수 있어요" in o_ and "미리보기" in o_ and "종료가 0" in o_
            assert load_json(sp_, None)["history"][-1]["price"] == 0.0
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                cmd_repair_journal(live, ["--apply"])
            assert "적용: 1건" in buf.getvalue()
            st2 = load_json(sp_, None); h2 = st2["history"][-1]
            assert abs(h2["pnl_usdt"] - good["pnl_usdt"]) < 1e-3 and h2["src"] == "fills" and "repaired" in h2
            assert abs(st2["sleeves"]["SOL"]["cash"] - cash_good) < 1e-6
            assert os.listdir(os.path.join(tmp, "backups")) and load_json(os.path.join(tmp, "backups", os.listdir(os.path.join(tmp, "backups"))[0],
                                                                                       os.path.basename(sp_)), None)["history"][-1]["price"] == 0.0
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                cmd_repair_journal(live, [])
            assert "고칠 기록이 없어요" in buf.getvalue()
            assert sell_broken({"side": "SELL", "price": 0.0, "qty": 1}, None) and not sell_broken(good, None)
            # ---- (1.3) manual close, live: lock respected, stop cancelled first, MARKET reduceOnly for the bot's own qty only,
            #      booked 'manual' from fills, no leverage / margin / mode call; already closing -> no second order
            ex.trade_lag = 0; ex.order_get_fail = False; ex.auto_fill_maker = True; ex.set_price("ETHUSDT", 50.0)
            lf(live, lst, {"coin": "ETH", "side": "BUY", "usdt": 40.0, "signal_t": 0, "signal_low": 45.0}, _flt("ETHUSDT"))
            se = lst["sleeves"]["ETH"]; q0 = se["qty"]; sid = se["pos"]["stop"]["id"]; assert q0 > 0 and ex.algos[sid]["algoStatus"] == "NEW"
            ex.pos["ETHUSDT"] += 0.5                                         # the operator's own extra ETH (app): must stay open
            sp_ = state_path(live); save_json(sp_, lst); k0 = len(ex.calls); n_sent = len(sent); wait0 = g["CLOSE_LOCK_WAIT"]
            g["CLOSE_LOCK_WAIT"] = 0
            with Lock(0) as held:
                assert held
                try:
                    cmd_close(live, ["ETH"]); raise AssertionError("lock ignored")
                except SystemExit as e:
                    assert "잠금" in str(e.code)
            g["CLOSE_LOCK_WAIT"] = wait0
            assert len(ex.calls) == k0 and load_json(sp_, None)["sleeves"]["ETH"]["qty"] == q0
            ex.set_price("ETHUSDT", 53.0)
            with contextlib.redirect_stdout(io.StringIO()):
                txt = cmd_close(live, ["ETH"])
            st_ = load_json(sp_, None); se_ = st_["sleeves"]["ETH"]; new = ex.calls[k0:]; kinds = [(m_, p_) for m_, p_, _ in new]
            assert se_["qty"] == 0 and se_["pos"] is None and st_["history"][-1]["reason"] == "manual" and st_["history"][-1]["price"] > 50
            assert abs(ex.pos["ETHUSDT"] - 0.5) < 1e-9 and ex.algos[sid]["algoStatus"] == "CANCELED"
            assert not any(p_ in ("/fapi/v1/leverage", "/fapi/v1/marginType", "/fapi/v1/positionSide/dual", "/fapi/v1/multiAssetsMargin") for _, p_ in kinds)
            i_c = kinds.index(("DELETE", "/fapi/v1/algoOrder")); i_s = kinds.index(("POST", "/fapi/v1/order")); assert i_c < i_s
            sell = new[i_s][2]
            assert sell["type"] == "MARKET" and sell["reduceOnly"] == "true" and sell["side"] == "SELL" and abs(float(sell["quantity"]) - q0) < 1e-9
            assert sell["newClientOrderId"].startswith("s7f_M_ETH") and len([1 for k_ in kinds if k_ == ("POST", "/fapi/v1/order")]) == 1
            assert "봇보드/수동 종료" in txt and "봇보드/수동 종료" in sent[-1] and len(sent) == n_sent + 1
            ex.pos["ETHUSDT"] = 0.0; lst.clear(); lst.update(st_); se = lst["sleeves"]["ETH"]
            # already closing (sold, fills not visible yet) -> second close sends nothing, tick books it as 'manual'
            lf(live, lst, {"coin": "ETH", "side": "BUY", "usdt": 40.0, "signal_t": 0, "signal_low": 45.0}, _flt("ETHUSDT"))
            ex.trade_lag = 99; ex.order_get_fail = True; save_json(sp_, lst)
            with contextlib.redirect_stdout(io.StringIO()):
                txt = cmd_close(live, ["ETH"])
            assert load_json(sp_, None)["sleeves"]["ETH"]["closing"]["why"] == "manual" and ex.pos["ETHUSDT"] == 0 and "체결 기록이 아직" in txt
            n_post = len([c_ for c_ in ex.calls if c_[0] == "POST" and c_[1] == "/fapi/v1/order"])
            with contextlib.redirect_stdout(io.StringIO()):
                txt = cmd_close(live, ["ETH"])
            assert len([c_ for c_ in ex.calls if c_[0] == "POST" and c_[1] == "/fapi/v1/order"]) == n_post and "새 주문 안 냄" in txt
            ex.unlag(); ex.trade_lag = 0; ex.order_get_fail = False
            lst.clear(); lst.update(load_json(sp_, None))
            msgs = follow_stops(live, lst)
            assert lst["sleeves"]["ETH"]["pos"] is None and lst["history"][-1]["reason"] == "manual" and lst["history"][-1]["price"] > 0 and "봇보드/수동 종료" in msgs[0]
            save_json(sp_, lst); k1 = len(ex.calls)
            try:
                cmd_close(live, ["ETH"]); raise AssertionError("flat coin accepted")
            except SystemExit:
                pass
            assert len(ex.calls) == k1
            # secrets never printed
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                print(status_text(live, lst))
            out = buf.getvalue() + json.dumps(lst) + "".join(sent)
            for sec in ("K" * 20, "S" * 20, "AAA_s7f_token"):
                assert sec not in out
    finally:
        g.update(saved); g["_time_offset"] = saved_off
    # ---- (1.1) income ledger: only this bot's coins kept, dedup, throttle, report, errors never raise
    saved3 = {k: g[k] for k in ("HERE", "signed", "log", "now_ms")}
    try:
        with tempfile.TemporaryDirectory() as tmp:
            g["HERE"] = tmp
            T0 = 1_793_000_000_000; g["now_ms"] = lambda: T0 + 30 * 60_000
            inc = []; logs = []; fail = {"on": False}
            def fake_signed3(cfg, method, path, params=None, base=None):
                assert path == "/fapi/v1/income" and params["endTime"] - params["startTime"] < 7 * DAY_MS
                if fail["on"]: raise HttpError(500, '{"code":-1000,"msg":"boom"}')
                return [dict(r) for r in inc if params["startTime"] <= r["time"] <= params["endTime"]]
            g["signed"] = fake_signed3; g["log"] = lambda m: logs.append(m)
            for i, (sym, typ, amt) in enumerate([("ETHUSDT", "FUNDING_FEE", "-0.0300"), ("ETHUSDT", "COMMISSION", "-0.0150"),
                                                 ("ETHUSDT", "REALIZED_PNL", "7.5000"), ("SUIUSDT", "REALIZED_PNL", "1.0"), ("", "TRANSFER", "100")]):
                inc.append({"time": T0 - DAY_MS + i * 1000, "symbol": sym, "incomeType": typ, "income": amt, "asset": "USDT", "tranId": i + 1})
            cfgi = dict(DEFAULT_CFG, api_key="K" * 64, api_secret="S" * 64, coins=["ETH", "SOL", "XRP"])
            r = income_sync(cfgi, now=T0, keep=income_keep(cfgi))
            assert r["added"] == 3 and income_sync(cfgi, now=T0 + 60_000, keep=income_keep(cfgi)) is None
            assert income_sync(cfgi, force=True, now=T0 + 120_000, keep=income_keep(cfgi))["added"] == 0
            rows = read_income(); assert {x["symbol"] for x in rows} == {"ETHUSDT"}
            tot = income_totals(rows, lambda x: "s7f")["s7f"]
            assert abs(tot["net"] - 7.455) < 1e-9 and tot["commission"] == -0.015 and tot["funding"] == -0.03
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                cmd_income(cfgi, ["--no-sync"])
            assert "+$7.4550" in buf.getvalue() and "SUI" not in buf.getvalue()
            fail["on"] = True
            assert income_sync(cfgi, force=True, keep=income_keep(cfgi)) is None and len(logs) == 1
            blob = open(income_paths()[0]).read() + open(income_paths()[1]).read()
            assert "K" * 20 not in blob and "S" * 20 not in blob
    finally:
        g.update(saved3)
    print("selftest OK (서명, -1021 시간 재동기화, 선물 필터, 레버리지 1·2배만, 숏 차단, S7 신호·청산, 하트비트, 재시도 무동작, "
          "10일 청산, 킬 스위치, 펀딩비 진입 차단, 증거금 한도, 2배 명목, 격리·레버리지 설정+재확인, 헤지 모드·불일치·남의 포지션 거부, "
          "GTX 메이커 진입, 미체결 시 시장가, 비상손절(algo, reduceOnly) 즉시 설치·재시도·체결 반영, 청산 시 손절 취소, 수수료+펀딩 정산, income 기록(스윙 코인만·중복·오류 무시), "
          "체결 지연(진입: 재시도·주문·포지션·확인대기·중복주문 없음 / 청산·비상손절·수동: 재시도·주문·확인중·income, 종료가 0 없음), repair-journal, 비밀값 비노출, "
          "1.3 close(모의·실전: 잠금, 손절 취소→시장가 reduceOnly 내 수량만, manual 기록, 배율 변경 없음, 정리 중 재주문 없음, 없는 코인 거부, 수동 종료 뒤 계획 청산 건너뜀))")

def main():
    a = sys.argv[1:] or ["help"]
    c = a[0]
    if c == "selftest":
        return cmd_selftest()
    if c in ("help", "-h", "--help"):
        return print(__doc__)
    if c == "import-c4":
        return cmd_import_c4(a[1:])
    if c == "set-keys":
        return cmd_set_keys()
    cfg = load_cfg()
    try:
        if c in ("run", "execute"): cmd_run(cfg)
        elif c in ("tick", "poll"): cmd_tick(cfg)
        elif c == "check": cmd_check(cfg)
        elif c == "prepare": cmd_prepare(cfg)
        elif c == "signal": cmd_signal(cfg)
        elif c == "close": print(cmd_close(cfg, a[1:]))
        elif c == "stop": set_kill(True, "cli")
        elif c == "resume": set_kill(False, "cli")
        elif c == "status": cmd_status(cfg)
        elif c == "income": cmd_income(cfg, a[1:])
        elif c in ("repair-journal", "repair"): cmd_repair_journal(cfg, a[1:])
        elif c == "tgtest":
            if not tg_enabled(cfg): sys.exit("텔레그램 설정이 없어요. 먼저 import-c4 를 실행하세요.")
            r = tg_call(cfg, "sendMessage", {"chat_id": cfg["telegram_chat_id"], "text": f"[{NAME}] 텔레그램 연결 테스트 ✅ (명령: /s7fstatus /s7fstop /s7fresume)"})
            print("텔레그램 전송 OK" if r.get("ok") else "텔레그램 전송 실패")
        else: print(__doc__)
    except SystemExit:
        raise
    except Exception as e:
        log(f"오류 ({c}): {e}")
        if c not in ("tick", "poll"):
            tg_send(cfg, f"[{NAME}] 오류 ({c}): {str(e)[:500]}")
        sys.exit(1)

if __name__ == "__main__":
    main()
