#!/usr/bin/env python3
"""botboard: 웹 대시보드 (선물 봇: s7bot_futures · scalpbot_futures, 옛 현물 봇은 보관함). Python 표준 라이브러리만 사용.

Commands (run from this folder):
  python3 botboard.py serve          start the web server (default 127.0.0.1:8080, use an SSH tunnel)
  python3 botboard.py set-password   set the password for phone mode (hidden input, stores only a PBKDF2 hash)
  python3 botboard.py snapshot       print the dashboard data as JSON once (debug; secrets are never read into it)
  python3 botboard.py selftest       offline tests (no network)

(2.3.0) Not purely read-only any more, but still never talks to Binance's signed API and never reads API keys:
  - 설정 저장 (POST /api/settings): changes ONLY a whitelist of non-secret size/leverage fields in a futures bot's config.json
    (atomic write, every other key incl. secrets kept byte-for-byte as JSON values, validated first). Bots read config.json at
    every cron run / command, so nothing is restarted and no exchange call is made (open positions keep size and leverage).
  - 종료 (POST /api/close): runs the bot's own CLI `close COIN` / `close PID|COIN` in the bot folder (argv list, no shell);
    the bot itself cancels its stop orders and closes its own quantity with a reduceOnly market order.
  Both need the same session as /api/data + a CSRF token (from /api/data) + JSON body; every action goes to actions.log.
Secrets (api keys, tokens, chat ids, feed url/secret) are dropped while config.json is parsed for the page and are never shown.
"""
import csv, getpass, hashlib, hmac, http.server, io, json, os, re, secrets, socketserver, subprocess, sys, tempfile, threading, time
import urllib.error, urllib.parse, urllib.request
from datetime import datetime, timezone, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
KST = timezone(timedelta(hours=9))
DAY_MS = 86_400_000
VERSION = "2.7.0-futures"

DEFAULT_CONF = {
    "bind": "127.0.0.1",
    "port": 8080,
    "password_hash": "",
    "session_hours": 12,
    "bots": {"s7f": "~/s7bot_futures", "scalpf": "~/scalpbot_futures",
             "c4": "~/c4bot", "s7": "~/s7bot", "scalp": "~/scalpbot"},
    "show_spot_archive": False,          # true: old spot bots (c4/s7/scalp) shown in a collapsed '보관함' at the bottom
    "account_snapshot": "~/scalpbot_futures/account_snapshot.json",   # written by 단타봇F 1.1.2+ tick (no keys here)
    "futures_wallet_start": None,        # optional: futures wallet USDT when the futures bots started (e.g. 494.63) -> ledger estimate
    "public_bases": ["https://api.binance.com", "https://data-api.binance.vision"],
    "futures_bases": ["https://fapi.binance.com"],
    "price_cache_sec": 30,
    "kline_cache_sec": 900,
    "allowed_hosts": [],
    "weekly_econ": "",                   # (2.4.0) optional path to the 경제 흐름 JSON; empty = weekly_econ.json next to botboard.py
}

# keys whose values we never keep (dropped while parsing, at any depth)
SECRET_RE = re.compile(r"(key|secret|token|chat|feed|password|passwd|signature)", re.I)
# only these bot-config fields are ever used
SAFE_CFG = {"dry_run", "enabled", "approval_mode", "capital_usdt", "coins", "sma_days", "max_order_usdt", "budget_cap_usdt",
            "hold_days", "body_ratio", "vol_mult", "lookback_days", "execute_deadline_kst", "dry_fee", "dry_slippage",
            "proposal_source", "auto_fallback", "per_trade_usdt", "daily_budget_usdt", "total_cap_usdt", "max_open_trades",
            "max_hold_hours", "exclude_coins", "leverage", "testnet", "allow_short", "max_funding_rate", "disaster_stop_pct",
            "min_stop_distance_pct", "auto_enabled", "auto_hours", "auto_max_per_run", "run_hours"}

def now_kst():
    return datetime.now(KST)

def kst(ms):
    return datetime.fromtimestamp(ms / 1000, KST).strftime("%Y-%m-%d %H:%M") if ms else ""

def parse_iso_ms(s):
    try:
        d = datetime.fromisoformat(str(s))
        if d.tzinfo is None:
            d = d.replace(tzinfo=KST)
        return int(d.timestamp() * 1000)
    except Exception:
        return None

# ---------------------------------------------------------------- safe file reading
def _drop_secrets(pairs):
    return {k: v for k, v in pairs if not SECRET_RE.search(str(k))}

def read_json(path, default=None, drop_secrets=True):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f, object_pairs_hook=_drop_secrets if drop_secrets else None)
    except (OSError, ValueError):
        return default

def read_bot_cfg(d):
    """Bot config.json with secrets removed during parsing; only whitelisted fields kept."""
    c = read_json(os.path.join(d, "config.json"), None)
    if c is None:
        return None
    return {k: v for k, v in c.items() if k in SAFE_CFG}

_REDACT = [
    (re.compile(r"bot\d{5,}:[A-Za-z0-9_-]{20,}"), "bot<토큰 숨김>"),
    (re.compile(r"\b\d{5,}:[A-Za-z0-9_-]{30,}\b"), "<토큰 숨김>"),
    (re.compile(r"(signature|apiKey|api_key|api_secret|secret|token|X-MBX-APIKEY)([=:\s\"']+)[^\s&\"',}]+", re.I), r"\1\2<숨김>"),
    (re.compile(r"https?://ntfy" + r"\.sh/[^\s\"']+"), "<피드 주소 숨김>"),
    (re.compile(r"\b[A-Za-z0-9]{40,}\b"), "<긴 문자열 숨김>"),
]

def redact(s):
    s = str(s)
    for rx, rep in _REDACT:
        s = rx.sub(rep, s)
    return s

LOG_HEAD = re.compile(r"^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) KST\] ?(.*)$")
ERR_RE = re.compile(r"오류|실패|⚠️|Traceback|Error|error|예외|거부|불일치")

def tail_bytes(path, n=200_000):
    try:
        with open(path, "rb") as f:
            f.seek(0, 2); size = f.tell()
            f.seek(max(0, size - n))
            data = f.read().decode("utf-8", errors="replace")
        if size > n:
            data = data.split("\n", 1)[-1]
        return data
    except OSError:
        return ""

def read_log_entries(path, n=200_000):
    """Bot log format: '[YYYY-mm-dd HH:MM:SS KST] message' (message may continue on following lines)."""
    out = []
    for line in tail_bytes(path, n).splitlines():
        m = LOG_HEAD.match(line)
        if m:
            out.append({"t": m.group(1), "msg": m.group(2)})
        elif out:
            out[-1]["msg"] += "\n" + line
    return out

def cron_problems(path):
    """Tracebacks / errors printed to cron.log that never reached the bot log (e.g. crash before logging)."""
    txt = tail_bytes(path, 60_000)
    if not txt:
        return []
    probs, lines = [], txt.splitlines()
    for i, line in enumerate(lines):
        if line.startswith("Traceback"):
            j = i + 1
            while j < len(lines) and (lines[j].startswith(" ") or not lines[j].strip()):
                j += 1
            probs.append(lines[j] if j < len(lines) else line)
    try:
        mt = kst(os.path.getmtime(path) * 1000)
    except OSError:
        mt = ""
    return [{"t": f"cron.log (수정 {mt})", "msg": redact(p)} for p in probs[-3:]]

# ---------------------------------------------------------------- market data (public Binance API, cached)
class Market:
    def __init__(self, conf):
        self.bases = list(conf["public_bases"]); self.pttl = conf["price_cache_sec"]; self.kttl = conf["kline_cache_sec"]
        self.fbases = list(conf.get("futures_bases") or ["https://fapi.binance.com"])
        self.lock = threading.Lock(); self.prices = {}; self.kl = {}; self.errors = []
        self.fprices = ({}, 0.0); self.ffund = ({}, 0.0)

    def _get(self, path, params, futures=False):
        q = "?" + urllib.parse.urlencode(params)
        last = None
        for b in list(self.fbases if futures else self.bases):
            try:
                req = urllib.request.Request(b + path + q, headers={"User-Agent": f"botboard/{VERSION}"})
                with urllib.request.urlopen(req, timeout=10) as r:
                    data = json.loads(r.read().decode())
                if not futures and b != self.bases[0]:   # remember the base that works (e.g. region-blocked api.binance.com)
                    with self.lock:
                        self.bases = [b] + [x for x in self.bases if x != b]
                return data
            except urllib.error.HTTPError as e:
                last = f"HTTP {e.code}"
                if e.code == 400:
                    raise RuntimeError(last)
            except Exception as e:
                last = type(e).__name__
        raise RuntimeError(f"Binance {'선물 ' if futures else ''}공개 시세 조회 실패 ({last})")

    def _fut_all(self, which):
        """All USDT-M last prices (/fapi/v1/ticker/price) or funding rates (/fapi/v1/premiumIndex): one public call, cached."""
        now = time.time()
        with self.lock:
            cache = self.fprices if which == "price" else self.ffund
            if cache[0] and now - cache[1] <= self.pttl:
                return cache[0]
        if which == "price":
            rows = self._get("/fapi/v1/ticker/price", {}, futures=True)
            m = {r["symbol"]: float(r["price"]) for r in rows}
        else:
            rows = self._get("/fapi/v1/premiumIndex", {}, futures=True)
            m = {r["symbol"]: float(r.get("lastFundingRate") or 0) for r in rows}
        with self.lock:
            if which == "price":
                self.fprices = (m, now)
            else:
                self.ffund = (m, now)
        return m

    def funding_map(self, symbols):
        try:
            m = self._fut_all("funding")
        except Exception as e:
            self.note(f"펀딩비 조회 실패: {e}"); return {}
        return {s: m[s] for s in symbols if s in m}

    def price_map(self, symbols, futures=False):
        if futures:     # futures last price (what the bots use); falls back to spot if fapi is unreachable
            try:
                m = self._fut_all("price")
                got = {s: m[s] for s in symbols if s in m}
                if len(got) == len(set(symbols)):
                    return got
            except Exception as e:
                self.note(f"선물 가격 조회 실패 → 현물 가격 사용: {e}")
                got = {}
            rest = self.price_map([s for s in symbols if s not in got])
            return dict(rest, **got)
        symbols = sorted({s for s in symbols if re.fullmatch(r"[A-Z0-9]{2,20}USDT", s)})
        now = time.time()
        with self.lock:
            need = [s for s in symbols if s not in self.prices or now - self.prices[s][1] > self.pttl]
        if need:
            got = {}
            try:
                rows = self._get("/api/v3/ticker/price", {"symbols": json.dumps(need, separators=(",", ":"))})
                got = {r["symbol"]: float(r["price"]) for r in rows}
            except Exception:
                for s in need:            # one bad symbol makes the batch call fail -> one by one
                    try:
                        got[s] = float(self._get("/api/v3/ticker/price", {"symbol": s})["price"])
                    except Exception as e:
                        self.note(f"{s} 가격 조회 실패: {e}")
            with self.lock:
                for s, p in got.items():
                    self.prices[s] = (p, now)
        with self.lock:
            return {s: self.prices[s][0] for s in symbols if s in self.prices}

    def daily(self, coin, limit=120, futures=False):
        """Closed daily candles [(open_ms, open, high, low, close, quote_vol)], same filter as the bots."""
        limit = max(200, min(1000, int(limit)))   # one fetch per coin covers SMA, S7 and equity needs
        now = time.time()
        key = ("F:" if futures else "") + coin
        with self.lock:
            c = self.kl.get(key)
            if c and now - c[1] < self.kttl and c[2] >= limit:
                return c[0]
        if futures:
            try:
                rows = self._get("/fapi/v1/klines", {"symbol": coin + "USDT", "interval": "1d", "limit": limit}, futures=True)
            except Exception as e:
                self.note(f"{coin} 선물 일봉 실패 → 현물 일봉 사용: {e}")
                return self.daily(coin, limit)
        else:
            rows = self._get("/api/v3/klines", {"symbol": coin + "USDT", "interval": "1d", "limit": limit})
        now_ms = int(time.time() * 1000)
        out = [(int(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[7])) for r in rows if int(r[6]) < now_ms]
        with self.lock:
            self.kl[key] = (out, now, limit)
        return out

    def note(self, msg):
        with self.lock:
            self.errors = (self.errors + [f"{now_kst():%H:%M} {msg}"])[-5:]

# ---------------------------------------------------------------- shared helpers for c4 / s7 (same state format)
def kill_info(d, cfg):
    stop = os.path.join(d, "STOP")
    if os.path.exists(stop):
        try:
            with open(stop, encoding="utf-8") as f:
                why = redact(f.read().strip()[:200])
        except OSError:
            why = "STOP 파일"
        return {"on": True, "why": why or "STOP 파일"}
    if cfg and cfg.get("enabled") is False:
        return {"on": True, "why": 'config.json "enabled": false'}
    return {"on": False, "why": ""}

def pick_mode(d, cfg, live_name, dry_name):
    if cfg is not None and "dry_run" in cfg:
        dry = bool(cfg["dry_run"])
    else:   # no config: use the newest state file
        a, b = os.path.join(d, live_name), os.path.join(d, dry_name)
        dry = not (os.path.exists(a) and (not os.path.exists(b) or os.path.getmtime(a) >= os.path.getmtime(b)))
    other = live_name if dry else dry_name
    return dry, os.path.join(d, dry_name if dry else live_name), os.path.exists(os.path.join(d, other))

def latest_plans(d, n=1):
    pd = os.path.join(d, "plans")
    try:
        files = sorted(f for f in os.listdir(pd) if f.startswith("plan_") and f.endswith(".json"))
    except OSError:
        return []
    return [read_json(os.path.join(pd, f), None) for f in files[-n:]][::-1]

def plan_summary(p):
    if not p:
        return None
    orders = p.get("orders") or []
    st = [o.get("status") for o in orders]
    if any(s == "error" for s in st):
        status, level = "주문 오류", "bad"
    elif p.get("completed"):
        note = {"deadline": " (마감 지나 주문 안 함)", "stale": " (오래된 신호라 주문 안 함)"}.get(p.get("note"), "")
        status, level = "완료" + note, ("warn" if note else "ok")
    elif p.get("approval_mode") == "telegram" and p.get("approved") is None and any(s == "pending" for s in st):
        status, level = "승인 대기", "warn"
    elif any(s in ("pending", "sending") for s in st):
        status, level = "미완료 (주문 대기)", "warn"
    else:
        status, level = "진행 중", "warn"
    return {"plan_id": p.get("plan_id"), "created": (p.get("created") or "")[:16].replace("T", " "),
            "status": status, "level": level, "lines": [redact(x) for x in (p.get("lines") or [])][:12],
            "orders": [{"coin": o.get("coin"), "side": o.get("side"), "status": o.get("status"),
                        "error": redact(o.get("error", ""))[:200]} for o in orders]}

def plan_line_by_coin(p):
    out = {}
    for line in (p or {}).get("lines") or []:
        m = re.match(r"^([A-Z0-9]{2,12}): (.*)$", line)
        if m:
            out[m.group(1)] = redact(m.group(2))
    return out

def expected_plan_id(run_hhmm_utc):
    """Latest closed daily candle (UTC date) once today's run should have finished."""
    n = datetime.now(timezone.utc)
    if (n.hour, n.minute) < run_hhmm_utc:
        return None
    return (n - timedelta(days=1)).strftime("%Y-%m-%d")

def trend_history(st, cfg):
    """Trades from state['history'] with average entry and realized % (computed per coin, in order)."""
    fee = float(cfg.get("dry_fee", 0.001)) if cfg else 0.001
    hold = {}
    out = []
    for h in st.get("history") or []:
        c = h.get("coin"); q = float(h.get("qty") or 0); px = float(h.get("price") or 0)
        side = h.get("side"); dry = bool(h.get("dry"))
        quote = float(h["quote"]) if h.get("quote") is not None else q * px
        a = hold.setdefault(c, {"q": 0.0, "cost": 0.0})
        row = {"t": (h.get("t") or "")[:16].replace("T", " "), "ms": parse_iso_ms(h.get("t")), "coin": c, "side": side,
               "qty": q, "price": px, "usdt": round(quote, 2), "dry": dry, "pnl_pct": None, "pnl_usdt": None}
        if side == "BUY":
            a["q"] += q; a["cost"] += quote * ((1 + fee) if dry else 1)
        elif side == "SELL" and a["q"] > 0:
            avg = a["cost"] / a["q"]
            got = quote * ((1 - fee) if dry else 1)
            row["pnl_usdt"] = round(got - avg * q, 2)
            row["pnl_pct"] = round((got / (avg * q) - 1) * 100, 2) if avg * q else None
            hold[c] = {"q": 0.0, "cost": 0.0}
        out.append(row)
    entries = {c: (v["cost"] / v["q"] if v["q"] > 0 else None) for c, v in hold.items()}
    return out, entries

def trend_equity(mk, st, cfg, prices):
    """Daily equity reconstructed backwards from the CURRENT sleeves (exact at 'now'), using daily closes."""
    sleeves = st.get("sleeves") or {}
    fee = float(cfg.get("dry_fee", 0.001)) if cfg else 0.001
    created = parse_iso_ms(st.get("created")) or int(time.time() * 1000)
    cash = {c: float(s.get("cash") or 0) for c, s in sleeves.items()}
    qty = {c: float(s.get("qty") or 0) for c, s in sleeves.items()}
    hist = sorted((dict(h, _ms=parse_iso_ms(h.get("t")) or 0) for h in st.get("history") or []), key=lambda h: h["_ms"])
    now_ms = int(time.time() * 1000)
    now_val = sum(cash.values()) + sum(qty[c] * prices.get(c + "USDT", 0) for c in qty if qty[c] > 0)
    traded = {h.get("coin") for h in hist} | {c for c in qty if qty[c] > 0}
    days = int((now_ms - created) / DAY_MS) + 3
    closes = {}
    for c in traded:
        try:
            closes[c] = {r[0]: r[4] for r in mk.daily(c, min(1000, max(days, 30)))}
        except Exception as e:
            mk.note(f"{c} 일봉 조회 실패: {e}")
            closes[c] = {}
    # daily points at 09:00 KST (= UTC 00:00 daily close) after the state was created
    pts = []
    t = (created // DAY_MS + 1) * DAY_MS
    stamps = []
    while t < now_ms:
        stamps.append(t); t += DAY_MS
    hi = len(hist)
    for t in reversed(stamps):
        while hi > 0 and hist[hi - 1]["_ms"] > t:     # undo trades made after t
            h = hist[hi - 1]; hi -= 1
            c = h.get("coin"); q = float(h.get("qty") or 0); px = float(h.get("price") or 0)
            dry = bool(h.get("dry")); quote = float(h["quote"]) if h.get("quote") is not None else q * px
            if c not in cash:
                continue
            if h.get("side") == "BUY":
                cash[c] += q * px / (1 - fee) if dry else quote; qty[c] = max(0.0, qty[c] - q)
            else:
                cash[c] -= q * px * (1 - fee) if dry else quote; qty[c] += q
        v = sum(cash.values())
        for c, q in qty.items():
            if q > 1e-12:
                day_open = t - DAY_MS                    # candle that closed at t
                v += q * closes.get(c, {}).get(day_open, prices.get(c + "USDT", 0))
        pts.append([t, round(v, 2)])
    pts.reverse()
    while hi > 0:                                      # undo the rest -> value when the state was created
        h = hist[hi - 1]; hi -= 1
        c = h.get("coin"); q = float(h.get("qty") or 0); px = float(h.get("price") or 0)
        dry = bool(h.get("dry")); quote = float(h["quote"]) if h.get("quote") is not None else q * px
        if c not in cash:
            continue
        if h.get("side") == "BUY":
            cash[c] += q * px / (1 - fee) if dry else quote; qty[c] = max(0.0, qty[c] - q)
        else:
            cash[c] -= q * px * (1 - fee) if dry else quote; qty[c] += q
    pts.insert(0, [created, round(sum(cash.values()), 2)])
    pts.append([now_ms, round(now_val, 2)])
    return pts, round(now_val, 2)

def c4_sma_rows(mk, coins, n):
    rows = []
    for c in coins:
        try:
            k = mk.daily(c, max(n + 10, 60))
            closes = [r[4] for r in k]
            if len(closes) < n:
                rows.append({"coin": c, "close": None, "sma": None, "above": None, "dist_pct": None}); continue
            sma = sum(closes[-n:]) / n
            rows.append({"coin": c, "close": closes[-1], "sma": round(sma, 8), "above": closes[-1] > sma,
                         "dist_pct": round((closes[-1] / sma - 1) * 100, 2), "day": datetime.fromtimestamp(k[-1][0] / 1000, timezone.utc).strftime("%Y-%m-%d")})
        except Exception as e:
            rows.append({"coin": c, "error": str(e)[:100]})
    return rows

def s7_metrics(mk, coin, body=0.6, vm=2.0, look=20, futures=False):
    """Same rule as s7bot.s7_entry on the last closed daily candle (for display only)."""
    k = mk.daily(coin, 60, futures=futures)
    if len(k) < look + 1:
        return {"coin": coin, "error": "데이터 부족"}
    t, o, h, l, c, qv = k[-1]
    prev = k[-1 - look:-1]
    avg = sum(r[5] for r in prev) / look; hi = max(r[4] for r in prev); rng = h - l
    green = c > o; bodyp = (c - o) / rng * 100 if rng > 0 else 0.0; vx = qv / avg if avg > 0 else 0.0
    ok = green and rng > 0 and (c - o) >= body * rng and qv >= vm * avg and c > hi
    return {"coin": coin, "day": datetime.fromtimestamp(t / 1000, timezone.utc).strftime("%Y-%m-%d"), "green": green,
            "body_pct": round(bodyp, 1), "vol_x": round(vx, 2), "close": c, "hi20": hi, "breakout": c > hi, "signal": ok,
            "need": {"body_pct": body * 100, "vol_x": vm}}

def read_trend_bot(mk, kind, d):
    name = {"c4": "C4봇 (장기 SMA50)", "s7": "S7봇 (스윙)"}[kind]
    script = os.path.join(d, f"{kind}bot.py")
    out = {"kind": kind, "name": name, "installed": os.path.isdir(d) and os.path.exists(script)}
    if not out["installed"]:
        out["note"] = f"{d} 에 {kind}bot 이 아직 설치되지 않았어요."
        return out
    cfg = read_bot_cfg(d)
    dry, sp, other = pick_mode(d, cfg, "state.json", "state_dry.json")
    st = read_json(sp, None)
    out.update(mode="모의" if dry else "실전", dry=dry, kill=kill_info(d, cfg), config_found=cfg is not None,
               state_file=os.path.basename(sp), other_state_exists=other,
               settings={k: (cfg or {}).get(k) for k in ("capital_usdt", "max_order_usdt", "budget_cap_usdt", "approval_mode",
                                                         "sma_days", "hold_days") if (cfg or {}).get(k) is not None})
    logs = read_log_entries(os.path.join(d, "logs", f"{kind}bot.log"))
    out["last_log"] = ({"t": logs[-1]["t"], "msg": redact(logs[-1]["msg"].split("\n")[0])[:200]} if logs else None)
    errs = [{"t": e["t"], "msg": redact(e["msg"])[:400]} for e in logs if ERR_RE.search(e["msg"].split("\n")[0])]
    out["errors"] = (errs[-6:] + cron_problems(os.path.join(d, "logs", "cron.log")))[::-1]
    plans = latest_plans(d, 1)
    out["plan"] = plan_summary(plans[0] if plans else None)
    exp = expected_plan_id((0, 50) if kind == "c4" else (1, 0))
    out["missed_run"] = bool(exp and (not plans or not plans[0] or (plans[0].get("plan_id") or "") < exp))
    if not st:
        out["note"] = "아직 상태 파일이 없어요 (첫 실행 전)."
        return out
    coins = st.get("coins") or list((st.get("sleeves") or {}).keys())
    prices = mk.price_map([c + "USDT" for c in coins])
    trades, entries = trend_history(st, cfg)
    pos, cash_total = [], 0.0
    for c in coins:
        sl = (st.get("sleeves") or {}).get(c) or {}
        cash = float(sl.get("cash") or 0); q = float(sl.get("qty") or 0); cash_total += cash
        if q <= 1e-12:
            continue
        p = sl.get("pos") or {}
        entry = p.get("entry_px") or entries.get(c)
        px = prices.get(c + "USDT")
        r = {"coin": c, "qty": q, "entry": entry, "price": px, "value": round(q * px, 2) if px else None,
             "upnl": round(q * (px - entry), 2) if (px and entry) else None,
             "upnl_pct": round((px / entry - 1) * 100, 2) if (px and entry) else None}
        if kind == "s7" and p:
            r["stop_line"] = p.get("signal_low")
            if p.get("signal_t"):
                r["signal_day"] = datetime.fromtimestamp(p["signal_t"] / 1000, timezone.utc).strftime("%Y-%m-%d")
                r["days_held"] = int((time.time() * 1000 - p["signal_t"] - DAY_MS) // DAY_MS)
        pos.append(r)
    out["positions"] = pos
    out["cash"] = round(cash_total, 2)
    out["trades"] = trades[::-1][:25]
    eq, now_val = trend_equity(mk, st, cfg, prices)
    out["equity_curve"] = eq
    out["equity"] = now_val
    start = eq[0][1] if eq else None
    out["start_value"] = start
    out["pnl_pct"] = round((now_val / start - 1) * 100, 2) if start else None
    out["created"] = (st.get("created") or "")[:16].replace("T", " ")
    lines = plan_line_by_coin(plans[0] if plans else None)
    if kind == "c4":
        n = int((cfg or {}).get("sma_days", 50))
        rows = c4_sma_rows(mk, coins, n)
        for r in rows:
            r["plan"] = lines.get(r["coin"], "")
        out["sma_days"] = n
        out["sma"] = rows
    else:
        c = cfg or {}
        rows = []
        for coin in coins:
            try:
                r = s7_metrics(mk, coin, float(c.get("body_ratio", 0.6)), float(c.get("vol_mult", 2.0)), int(c.get("lookback_days", 20)))
            except Exception as e:
                r = {"coin": coin, "error": str(e)[:100]}
            r["plan"] = lines.get(coin, "")
            r["holding"] = any(p["coin"] == coin for p in pos)
            rows.append(r)
        out["signals"] = rows
    return out

# ---------------------------------------------------------------- scalpbot
OPEN_STATES = ("sending", "buy_open", "unprotected", "protected")

def scalp_from_journal(path):
    rows = []
    try:
        with open(path, encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                rows.append(r)
    except OSError:
        return None
    def num(x):
        try:
            return float(x)
        except (TypeError, ValueError):
            return None
    props = []
    for r in rows:
        props.append({"pid": r.get("pid"), "src": r.get("source"), "created": r.get("time_kst", "")[:16].replace("T", " "),
                      "coin": r.get("coin"), "price": num(r.get("price_at_proposal")), "entry": num(r.get("entry")),
                      "stop": num(r.get("stop")), "tp": num(r.get("take_profit")), "rr": num(r.get("rr")),
                      "decision": r.get("decision") or "pending", "refusal": r.get("refusal", ""),
                      "trade": ({"status": r.get("trade_status"), "mode": r.get("mode"), "usdt": num(r.get("usdt")),
                                 "fill_px": num(r.get("fill_px")), "net_qty": num(r.get("qty")), "exit_reason": r.get("exit_reason"),
                                 "pnl_usdt": num(r.get("pnl_usdt")), "pnl_pct": num(r.get("pnl_pct")),
                                 "exit_ms": parse_iso_ms(r.get("exit_kst")) if r.get("exit_kst") else None}
                                if r.get("trade_status") else None),
                      "hypo": ({"result": r.get("hypo_result"), "pnl_pct": num(r.get("hypo_pnl_pct")),
                                "exit_ms": parse_iso_ms(r.get("hypo_closed_kst")) if r.get("hypo_closed_kst") else None}
                               if r.get("hypo_result") else None),
                      "reason": r.get("reason", ""), "auto": r.get("auto", "")})
    return props

def scalp_from_state(st):
    props = []
    for pid in st.get("order") or []:
        p = (st.get("proposals") or {}).get(pid)
        if not p:
            continue
        t = p.get("trade"); h = p.get("hypo")
        props.append({"pid": pid, "src": p.get("src"), "created": kst(p.get("created_ms")), "created_ms": p.get("created_ms"),
                      "coin": p.get("coin"), "symbol": p.get("symbol"), "price": p.get("price"), "entry": p.get("entry"),
                      "stop": p.get("stop"), "tp": p.get("tp"), "rr": p.get("rr"), "valid": kst(p.get("valid_ms")),
                      "decision": p.get("decision") or "pending", "refusal": p.get("refusal", ""),
                      "trade": ({k: t.get(k) for k in ("status", "mode", "usdt", "fill_px", "net_qty", "filled_qty", "sold_qty",
                                                       "exit_reason", "exit_px", "pnl_usdt", "pnl_pct", "exit_ms", "filled_ms", "cost")}
                                if t else None),
                      "hypo": ({k: h.get(k) for k in ("result", "pnl_pct", "exit_ms", "fill_ms")} if h else None),
                      "reason": p.get("reason", ""), "auto": p.get("auto") or "", "usdt": p.get("usdt")})
    return props

def prop_size(p, per_trade):
    """(2.2.3) $ size a proposal was (or would have been) traded at, for the hypothetical $ P&L.
    Order: the trade's actual margin (trade.cost, then trade.usdt) -> the proposal's own recorded size
    (state.json proposals[pid].usdt, fixed when the proposal was created) -> current config per_trade_usdt
    (only for journal-only rows of proposals that were never bought). So changing per_trade_usdt no longer
    re-prices old proposals."""
    t = p.get("trade") or {}
    for v in (t.get("cost"), t.get("usdt"), p.get("usdt")):
        try:
            v = float(v)
        except (TypeError, ValueError):
            continue
        if v > 0:
            return v
    return per_trade

def scalp_summary(props, per_trade):
    out = {}
    for p in props:
        # 단타F 1.2+: 자동주문 제안(auto/skipped, 1.3 부터 03/09/16/21시 회차)은 "assistant·auto" 로 따로 묶어 승인 거래와 비교
        s = out.setdefault((p["src"] or "?") + ("·auto" if p.get("auto") in ("auto", "skipped") else ""), {"n": 0, "refused": 0, "buy": 0, "pass": 0, "expired": 0, "pending": 0,
                                              "hypo_closed": 0, "hypo_win": 0, "hypo_sum": 0.0, "hypo_usdt": 0.0,
                                              "real_closed": 0, "real_win": 0, "real_pnl": 0.0, "real_pct_sum": 0.0})
        s["n"] += 1
        d = p["decision"]
        if d in s:
            s[d] += 1
        if d == "refused":
            continue
        t = p.get("trade") or {}
        if t.get("status") == "closed" and isinstance(t.get("pnl_usdt"), (int, float)):
            s["real_closed"] += 1; s["real_pnl"] += t["pnl_usdt"]; s["real_win"] += t["pnl_usdt"] > 0
            s["real_pct_sum"] += t.get("pnl_pct") or 0
        h = p.get("hypo") or {}
        if isinstance(h.get("pnl_pct"), (int, float)) and h.get("result") in ("tp", "stop", "timeout"):
            s["hypo_closed"] += 1; s["hypo_sum"] += h["pnl_pct"]; s["hypo_win"] += h["pnl_pct"] > 0
            s["hypo_usdt"] += h["pnl_pct"] * prop_size(p, per_trade) / 100
    for s in out.values():
        s["hypo_winrate"] = round(s["hypo_win"] / s["hypo_closed"] * 100, 1) if s["hypo_closed"] else None
        s["hypo_avg"] = round(s["hypo_sum"] / s["hypo_closed"], 2) if s["hypo_closed"] else None
        s["real_winrate"] = round(s["real_win"] / s["real_closed"] * 100, 1) if s["real_closed"] else None
        s["real_avg_pct"] = round(s["real_pct_sum"] / s["real_closed"], 2) if s["real_closed"] else None
        s["real_pnl"] = round(s["real_pnl"], 2)
        s["hypo_usdt"] = round(s["hypo_usdt"], 2)  # each proposal at its own size (prop_size), not today's per_trade
    return out

def read_scalp(mk, d):
    out = {"kind": "scalp", "name": "단타봇 (급등 제안)", "installed": os.path.isdir(d) and os.path.exists(os.path.join(d, "scalpbot.py"))}
    if not out["installed"]:
        out["note"] = f"{d} 에 단타봇이 아직 설치되지 않았어요. 설치하면 자동으로 여기에 나와요."
        return out
    cfg = read_bot_cfg(d)
    dry, sp, other = pick_mode(d, cfg, "state.json", "state_dry.json")
    jp = os.path.join(d, "journal_dry.csv" if dry else "journal.csv")
    c = cfg or {}
    out.update(mode="모의" if dry else "실전", dry=dry, kill=kill_info(d, cfg), config_found=cfg is not None,
               state_file=os.path.basename(sp), other_state_exists=other,
               settings={k: c.get(k) for k in ("proposal_source", "auto_fallback", "per_trade_usdt", "daily_budget_usdt",
                                                "total_cap_usdt", "max_open_trades", "max_hold_hours") if c.get(k) is not None})
    logs = read_log_entries(os.path.join(d, "logs", "scalpbot.log"))
    out["last_log"] = ({"t": logs[-1]["t"], "msg": redact(logs[-1]["msg"].split("\n")[0])[:200]} if logs else None)
    errs = [{"t": e["t"], "msg": redact(e["msg"])[:400]} for e in logs if ERR_RE.search(e["msg"].split("\n")[0])]
    out["errors"] = (errs[-6:] + cron_problems(os.path.join(d, "logs", "cron.log")))[::-1]
    st = read_json(sp, None)
    if st:
        props = scalp_from_state(st); out["source_file"] = os.path.basename(sp)
        cms = [p.get("created_ms") for p in (st.get("proposals") or {}).values() if p.get("created_ms")]
        out["last_proposal"] = kst(max(cms)) if cms else ""
        out["bad_sig"] = st.get("bad_sig", 0)
    else:
        props = scalp_from_journal(jp)
        out["source_file"] = os.path.basename(jp) if props is not None else ""
        props = props or []
        out["last_proposal"] = max([p["created"] for p in props] or [""])
    per_trade = float(c.get("per_trade_usdt", 20.0))
    out["summary"] = scalp_summary(props, per_trade)
    # open trades = positions
    syms = [p.get("symbol") or (str(p["coin"]) + "USDT") for p in props if (p.get("trade") or {}).get("status") in OPEN_STATES]
    prices = mk.price_map(syms) if syms else {}
    pos = []
    for p in props:
        t = p.get("trade") or {}
        if t.get("status") not in OPEN_STATES:
            continue
        sym = p.get("symbol") or (str(p["coin"]) + "USDT"); px = prices.get(sym)
        q = (t.get("net_qty") or 0) - (t.get("sold_qty") or 0)
        fill = t.get("fill_px")
        pos.append({"coin": p["coin"], "status": t["status"], "qty": q or None, "entry": fill or p.get("entry"),
                    "price": px, "stop": p.get("stop"), "tp": p.get("tp"), "filled": bool(fill),
                    "upnl": round(q * (px - fill), 2) if (px and fill and q) else None,
                    "upnl_pct": round((px / fill - 1) * 100, 2) if (px and fill) else None})
    out["positions"] = pos
    out["proposals"] = [dict(p, reason=redact(p.get("reason", ""))[:300], refusal=redact(p.get("refusal", ""))[:200])
                        for p in props[::-1][:40]]
    # cumulative P&L curves: real (button buys) and hypothetical (every non-refused proposal at its own size, prop_size)
    real, hypo = [], []
    for p in props:
        t = p.get("trade") or {}
        if t.get("status") == "closed" and isinstance(t.get("pnl_usdt"), (int, float)) and t.get("exit_ms"):
            real.append((t["exit_ms"], t["pnl_usdt"]))
        h = p.get("hypo") or {}
        if p["decision"] != "refused" and isinstance(h.get("pnl_pct"), (int, float)) and h.get("exit_ms"):
            hypo.append((h["exit_ms"], h["pnl_pct"] * prop_size(p, per_trade) / 100))
    t_first = min([p["created_ms"] for p in props if p.get("created_ms")] or [0])
    def cum(xs):
        s, o = 0.0, ([[t_first, 0.0]] if t_first and xs else [])
        for t, v in sorted(xs):
            s += v; o.append([t, round(s, 2)])
        return o
    out["real_curve"] = cum(real); out["hypo_curve"] = cum(hypo)
    out["real_pnl"] = out["real_curve"][-1][1] if out["real_curve"] else 0.0
    return out

# ---------------------------------------------------------------- futures bots (s7bot_futures · scalpbot_futures), v2
FUT_OPEN = ("sending", "buy_open", "unprotected", "protected")

def pick_mode_f(d, cfg, prefix, ext):
    """Same rule as the futures bots: dry -> *_dry, testnet real orders -> *_testnet, live -> plain name."""
    c = cfg or {}
    if "dry_run" in c:
        dry, tn = bool(c["dry_run"]), bool(c.get("testnet"))
    else:   # no config: newest existing state file
        cands = [(n, f) for n, f in (("live", "state.json"), ("testnet", "state_testnet.json"), ("dry", "state_dry.json"))
                 if os.path.exists(os.path.join(d, f))]
        cands.sort(key=lambda x: os.path.getmtime(os.path.join(d, x[1])), reverse=True)
        k = cands[0][0] if cands else "dry"
        dry, tn = k == "dry", k == "testnet"
    suf = "_dry" if dry else "_testnet" if tn else ""
    name = f"{prefix}{suf}{ext}"
    others = [f"{prefix}{s}{ext}" for s in ("", "_testnet", "_dry") if s != suf and os.path.exists(os.path.join(d, f"{prefix}{s}{ext}"))]
    mode = "모의" if dry else ("테스트넷" if tn else "실전")
    return dry, tn, mode, os.path.join(d, name), others

def _f(x, d=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return d

def bot_logs(d, logname):
    logs = read_log_entries(os.path.join(d, "logs", logname))
    last = ({"t": logs[-1]["t"], "msg": redact(logs[-1]["msg"].split("\n")[0])[:200]} if logs else None)
    errs = [{"t": e["t"], "msg": redact(e["msg"])[:400]} for e in logs if ERR_RE.search(e["msg"].split("\n")[0])]
    probs = cron_problems(os.path.join(d, "logs", "cron.log")) + cron_problems(os.path.join(d, "logs", "tick.log"))
    return last, (errs[-6:] + probs)[::-1]

def s7f_undo(h, cash, qty, fee):
    """Undo one history row of s7bot_futures on (cash, qty) dicts (inverse of dry_fill/dry_close/live_fill/record_close)."""
    c = h.get("coin")
    if c not in cash:
        return
    q = _f(h.get("qty")); px = _f(h.get("price")); dry = bool(h.get("dry"))
    quote = _f(h["quote"]) if h.get("quote") is not None else q * px
    if h.get("side") == "BUY":
        cash[c] += (quote / (1 - fee)) if dry else (quote + _f(h.get("fee")))
        qty[c] = max(0.0, qty[c] - q)
    else:
        got = quote * (1 - fee) if dry else quote - _f(h.get("fee"))
        cash[c] -= got + _f(h.get("funding")); qty[c] += q

def s7f_equity(mk, st, cfg, prices):
    """Daily equity (cash + qty x close, the bot's own formula) rebuilt backwards from the current sleeves. Exact at 'now'."""
    sleeves = st.get("sleeves") or {}
    fee = _f((cfg or {}).get("dry_fee", 0.0005), 0.0005)
    created = parse_iso_ms(st.get("created")) or int(time.time() * 1000)
    cash = {c: _f(s.get("cash")) for c, s in sleeves.items()}
    qty = {c: _f(s.get("qty")) for c, s in sleeves.items()}
    hist = sorted((dict(h, _ms=parse_iso_ms(h.get("t")) or 0) for h in st.get("history") or []), key=lambda h: h["_ms"])
    now_ms = int(time.time() * 1000)
    now_val = sum(cash.values()) + sum(qty[c] * prices.get(c + "USDT", 0) for c in qty if qty[c] > 0)
    traded = {h.get("coin") for h in hist} | {c for c in qty if qty[c] > 0}
    days = int((now_ms - created) / DAY_MS) + 3
    closes = {}
    for c in traded:
        try:
            closes[c] = {r[0]: r[4] for r in mk.daily(c, min(1000, max(days, 30)), futures=True)}
        except Exception as e:
            mk.note(f"{c} 일봉 조회 실패: {e}"); closes[c] = {}
    stamps, t = [], (created // DAY_MS + 1) * DAY_MS
    while t < now_ms:
        stamps.append(t); t += DAY_MS
    pts, hi = [], len(hist)
    for t in reversed(stamps):
        while hi > 0 and hist[hi - 1]["_ms"] > t:
            hi -= 1; s7f_undo(hist[hi], cash, qty, fee)
        v = sum(cash.values()) + sum(q * closes.get(c, {}).get(t - DAY_MS, prices.get(c + "USDT", 0)) for c, q in qty.items() if q > 1e-12)
        pts.append([t, round(v, 2)])
    pts.reverse()
    while hi > 0:
        hi -= 1; s7f_undo(hist[hi], cash, qty, fee)
    pts.insert(0, [created, round(sum(cash.values()), 2)])
    pts.append([now_ms, round(now_val, 2)])
    return pts, round(now_val, 2)

def s7f_trades(st, cfg):
    fee = _f((cfg or {}).get("dry_fee", 0.0005), 0.0005)
    margin, efee, out, opened = {}, {}, [], {}
    for h in st.get("history") or []:
        c = h.get("coin"); q = _f(h.get("qty")); px = _f(h.get("price")); dry = bool(h.get("dry"))
        quote = _f(h["quote"]) if h.get("quote") is not None else q * px
        lev = _f(h.get("lev"), 1.0) or 1.0
        row = {"t": (h.get("t") or "")[:16].replace("T", " "), "coin": c, "side": h.get("side"), "qty": q, "price": px,
               "usdt": round(quote, 2), "dry": dry, "fee": round(_f(h.get("fee")), 4) if h.get("fee") is not None else None,
               "funding": round(_f(h.get("funding")), 4) if h.get("funding") is not None else None,
               "reason": h.get("reason", ""), "pnl_usdt": None, "pnl_pct": None}
        if h.get("pnl_usdt") is not None and h.get("side") != "BUY":
            row["_ms"] = parse_iso_ms(h.get("t"))
        if h.get("side") == "BUY":
            margin[c] = (quote / (1 - fee) if dry else quote + _f(h.get("fee"))) / lev
            efee[c] = _f(h.get("fee")) if h.get("fee") is not None else None
            opened[c] = int(h.get("entry_ms") or ((parse_iso_ms(h.get("t")) or 0) - 30 * 60_000))
        elif h.get("pnl_usdt") is not None:
            row["pnl_usdt"] = round(_f(h["pnl_usdt"]), 2)
            ef = efee.pop(c, None)
            if not dry and ef is not None and h.get("fee") is not None:      # (2.2) before fees / funding
                row["fees_trade"] = round(ef + _f(h.get("fee")), 4)
                row["gross_usdt"] = round(_f(h["pnl_usdt"]) + row["fees_trade"] - _f(h.get("funding")), 2)
            m = margin.pop(c, None)
            row["pnl_pct"] = round(_f(h["pnl_usdt"]) / m * 100, 2) if m else None
            a = opened.pop(c, None); se = parse_iso_ms(h.get("t"))
            if not dry and a and se:                         # (2.2.2) income window for the journal-vs-exchange check
                row["_win"] = (str(c) + "USDT", a - 60_000, se + 15 * 60_000, m or 0.0, _f(h["pnl_usdt"]))
            if h.get("src") and h.get("src") != "fills":
                row["src"] = h["src"]
        out.append(row)
    return out

def read_s7f(mk, d):
    out = {"kind": "s7f", "name": "스윙 선물 (S7F)", "installed": os.path.isdir(d) and os.path.exists(os.path.join(d, "s7bot_futures.py"))}
    if not out["installed"]:
        out["note"] = f"{d} 에 s7bot_futures 가 아직 설치되지 않았어요."
        return out
    cfg = read_bot_cfg(d); c = cfg or {}
    dry, tn, mode, sp, others = pick_mode_f(d, cfg, "state", ".json")
    out.update(mode=mode, dry=dry or tn, kill=kill_info(d, cfg), config_found=cfg is not None, state_file=os.path.basename(sp),
               other_state_exists=bool(others), other_states=others, leverage=c.get("leverage", 1),
               settings={k: c.get(k) for k in ("capital_usdt", "coins", "leverage", "max_order_usdt", "budget_cap_usdt", "hold_days",
                                               "max_funding_rate", "disaster_stop_pct") if c.get(k) is not None})
    out["controls"] = {"available": cfg is not None, "values": current_settings("s7f", cfg), "leverage_choices": [1, 2],
                       "usdt_min": USDT_MIN, "usdt_max": USDT_MAX}
    out["last_log"], out["errors"] = bot_logs(d, "s7bot_futures.log")
    plans = latest_plans(d, 1)
    out["plan"] = plan_summary(plans[0] if plans else None)
    st = read_json(sp, None)
    exp = expected_plan_id((1, 0))     # run 09:15 / retry 09:45 KST -> plan must exist by 10:00
    out["missed_run"] = bool(st and exp and (not plans or not plans[0] or (plans[0].get("plan_id") or "") < exp))
    out["_coins"] = list(c.get("coins") or [])
    if not st:
        out["note"] = (f"아직 {os.path.basename(sp)} 이 없어요 (첫 {mode} 실행 전). 다음 09:15 실행 때 생겨요."
                       + (f" 지금 있는 다른 모드 파일: {', '.join(others)}" if others else ""))
        return out
    coins = st.get("coins") or list((st.get("sleeves") or {}).keys())
    out["_coins"] = sorted(set(coins) | set((st.get("sleeves") or {}).keys()) | set(c.get("coins") or []))
    prices = mk.price_map([cc + "USDT" for cc in coins], futures=True)
    funding_now = mk.funding_map([cc + "USDT" for cc in coins])
    pos, cash_total, open_fund, open_fees = [], 0.0, 0.0, 0.0
    for cn in coins:
        sl = (st.get("sleeves") or {}).get(cn) or {}
        cash = _f(sl.get("cash")); q = _f(sl.get("qty")); cash_total += cash
        if q <= 1e-12:
            continue
        p = sl.get("pos") or {}
        entry = p.get("entry_px"); px = prices.get(cn + "USDT")
        stop = p.get("stop") or {}
        trig = stop.get("trigger") or p.get("stop_trigger")
        r = {"coin": cn, "qty": q, "entry": entry, "price": px, "value": round(q * px, 2) if px else None,
             "margin": p.get("margin"), "leverage": p.get("leverage", c.get("leverage", 1)),
             "upnl": round(q * (px - entry), 2) if (px and entry) else None,
             "upnl_pct": round((px / entry - 1) * 100 * _f(p.get("leverage"), 1), 2) if (px and entry) else None,
             "stop_line": p.get("signal_low"), "stop_trigger": trig,
             "stop_state": ("dry" if stop.get("kind") == "dry" else "on" if stop.get("kind") in ("algo", "legacy") else "missing"),
             "liq_px": p.get("liq_px") or None, "funding": round(_f(p.get("funding")), 4), "fees": round(_f(p.get("fees")), 4),
             "funding_rate": funding_now.get(cn + "USDT"),
             "closing": bool(sl.get("closing")), "pending_entry": bool(sl.get("pending_entry"))}
        if p.get("signal_t"):
            r["signal_day"] = datetime.fromtimestamp(p["signal_t"] / 1000, timezone.utc).strftime("%Y-%m-%d")
            r["days_held"] = int((time.time() * 1000 - p["signal_t"] - DAY_MS) // DAY_MS)
        open_fund += _f(p.get("funding")); open_fees += _f(p.get("fees"))
        pos.append(r)
    out["positions"] = pos
    out["controls"]["sleeve_cash"] = {cn: round(_f(((st.get("sleeves") or {}).get(cn) or {}).get("cash")), 2) for cn in coins}
    out["cash"] = round(cash_total, 2)
    out["margin_used"] = round(sum(_f(p.get("margin")) for p in pos), 2)
    out["funding_total"] = round(_f(st.get("funding_total")) + open_fund, 4)
    out["fees_total"] = round(_f(st.get("fees_total")) + open_fees, 4)
    allt = s7f_trades(st, cfg)
    out["_pnlrows"] = pnl_rows_s7f(allt)
    out["_strades"] = [r.pop("_win") + (r,) for r in allt if "_win" in r]
    out["trades"] = allt[::-1][:25]
    eq, now_val = s7f_equity(mk, st, cfg, prices)
    out["equity_curve"] = eq; out["equity"] = now_val
    start = eq[0][1] if eq else None
    out["start_value"] = start
    out["pnl"] = round(now_val - start, 2) if start else None
    out["pnl_pct"] = round((now_val / start - 1) * 100, 2) if start else None
    out["created"] = (st.get("created") or "")[:16].replace("T", " ")
    lines = plan_line_by_coin(plans[0] if plans else None)
    rows = []
    for coin in coins:
        try:
            r = s7_metrics(mk, coin, _f(c.get("body_ratio"), 0.6), _f(c.get("vol_mult"), 2.0), int(c.get("lookback_days", 20)), futures=True)
        except Exception as e:
            r = {"coin": coin, "error": str(e)[:100]}
        r["plan"] = lines.get(coin, ""); r["holding"] = any(p["coin"] == coin for p in pos)
        r["funding_rate"] = funding_now.get(coin + "USDT")
        rows.append(r)
    out["signals"] = rows
    if set(coins) != set(c.get("coins") or coins):
        out["coin_note"] = (f"상태 파일 코인 {coins} 와 config 코인 {c.get('coins')} 이 달라요. "
                            "봇은 상태 파일 코인을 그대로 써요 (새 코인 구성은 상태 파일을 새로 만들 때 반영).")
    return out

def scalpf_from_journal(path):
    props = scalp_from_journal(path)
    if props is None:
        return None
    try:
        with open(path, encoding="utf-8-sig", newline="") as f:
            extra = [r for r in csv.DictReader(f)]
    except OSError:
        extra = []
    for p, r in zip(props, extra):
        if p.get("trade"):
            p["trade"]["fees_usdt"] = _f(r.get("fees_usdt"), None) if r.get("fees_usdt") not in (None, "") else None
            p["trade"]["funding_usdt"] = _f(r.get("funding_usdt"), None) if r.get("funding_usdt") not in (None, "") else None
        p["funding_rate"] = _f(r.get("funding_rate_at_proposal"), None) if r.get("funding_rate_at_proposal") not in (None, "") else None
        p["created_ms"] = parse_iso_ms(r.get("time_kst"))
    return props

SCALP_OPEN_STATES = ("sending", "buy_open", "unprotected", "protected", "closing")   # = 단타봇F OPEN_STATES

def scalp_open_money(st):
    """(2.7) Money 단타F has in open / resting trades (same rule as the bot's budget(): resting entry = max(usdt, cost),
    filled = cost). Shown next to the size controls; usable = wallet available + this."""
    n, tot = 0, 0.0
    for p in ((st or {}).get("proposals") or {}).values():
        t = (p or {}).get("trade") or {}
        if t.get("status") not in SCALP_OPEN_STATES:
            continue
        n += 1
        if t["status"] in ("sending", "buy_open"):
            tot += max(_f(t.get("usdt")), _f(t.get("cost")))
        elif _f(t.get("filled_qty")) > 0:
            tot += _f(t.get("cost")) or _f(t.get("usdt"))
    return {"n": n, "usdt": round(tot, 2)}

def read_scalpf(mk, d):
    out = {"kind": "scalpf", "name": "단타 선물 (단타F)", "installed": os.path.isdir(d) and os.path.exists(os.path.join(d, "scalpbot_futures.py"))}
    if not out["installed"]:
        out["note"] = f"{d} 에 scalpbot_futures 가 아직 설치되지 않았어요."
        return out
    cfg = read_bot_cfg(d); c = cfg or {}
    dry, tn, mode, sp, others = pick_mode_f(d, cfg, "state", ".json")
    jp = pick_mode_f(d, cfg, "journal", ".csv")[3]
    out.update(mode=mode, dry=dry or tn, kill=kill_info(d, cfg), config_found=cfg is not None, state_file=os.path.basename(sp),
               other_state_exists=bool(others), other_states=others, leverage=1,
               settings={k: c.get(k) for k in ("proposal_source", "auto_fallback", "per_trade_usdt", "daily_budget_usdt",
                                                "total_cap_usdt", "max_open_trades", "max_hold_hours", "min_stop_distance_pct",
                                                "auto_enabled", "auto_max_per_run", "run_hours") if c.get(k) is not None})
    out["controls"] = {"available": cfg is not None, "values": current_settings("scalpf", cfg), "leverage_fixed": 1,
                       "usdt_min": USDT_MIN, "usdt_max": USDT_MAX, "max_open_range": [1, 20], "buffer": SIZE_BUFFER}
    out["last_log"], out["errors"] = bot_logs(d, "scalpbot_futures.log")
    st = read_json(sp, None)
    out["controls"]["scalp_open"] = scalp_open_money(st)
    if st:
        props = scalp_from_state(st); out["source_file"] = os.path.basename(sp)
        for p in props:
            raw = (st.get("proposals") or {}).get(p["pid"]) or {}
            t = raw.get("trade") or {}
            p["funding_rate"] = raw.get("funding_rate")
            if p.get("trade") is not None:
                p["trade"].update({k: t.get(k) for k in ("fees_usdt", "funding_usdt", "entry_fee", "leverage", "placed_ms")})
                p["trade"]["symbol"] = raw.get("symbol")
                p["trade"]["sl_trigger"] = (t.get("sl") or {}).get("trigger")
                p["trade"]["sl_on"] = bool(t.get("sl")); p["trade"]["tp_on"] = bool(t.get("tp_oid"))
                # (2.5) 봇보드 '관리' 창: 지금 걸린 값(수정 반영), 끈 쪽, 수정 기록
                p["trade"]["om"] = order_mgmt_info(raw, t)
        cms = [p.get("created_ms") for p in props if p.get("created_ms")]
        out["last_proposal"] = kst(max(cms)) if cms else ""
        out["bad_sig"] = st.get("bad_sig", 0)
    else:
        props = scalpf_from_journal(jp)
        out["source_file"] = os.path.basename(jp) if props is not None else ""
        props = props or []
        out["last_proposal"] = max([p["created"] for p in props] or [""])
        if props is not None and not props:
            out["note"] = f"아직 {os.path.basename(sp)} 이 없어요 (첫 {mode} 제안 전). 다음 09:00/21:00 제안부터 생겨요."
    per_trade = _f(c.get("per_trade_usdt"), 20.0)
    out["summary"] = scalp_summary(props, per_trade)
    out["_pnlrows"] = pnl_rows_scalpf(props, per_trade)
    syms = [p.get("symbol") or (str(p["coin"]) + "USDT") for p in props if (p.get("trade") or {}).get("status") in FUT_OPEN]
    prices = mk.price_map(syms, futures=True) if syms else {}
    fr = mk.funding_map(syms) if syms else {}
    pos, upnl = [], 0.0
    for p in props:
        t = p.get("trade") or {}
        if t.get("status") not in FUT_OPEN:
            continue
        sym = p.get("symbol") or (str(p["coin"]) + "USDT"); px = prices.get(sym)
        q = (t.get("net_qty") or 0) - (t.get("sold_qty") or 0)
        fill = t.get("fill_px")
        u = round(q * (px - fill), 2) if (px and fill and q) else None
        upnl += u or 0
        pos.append({"pid": p.get("pid"), "coin": p["coin"], "status": t["status"], "qty": q or None, "entry": fill or p.get("entry"), "usdt": t.get("usdt"),
                    "price": px, "stop": p.get("stop"), "tp": p.get("tp"), "filled": bool(fill),
                    "sl_on": t.get("sl_on"), "tp_on": t.get("tp_on"), "mode": t.get("mode"),
                    "hold_left_h": (round(_f(c.get("max_hold_hours"), 24) - (time.time() * 1000 - t["filled_ms"]) / 3_600_000, 1)
                                    if t.get("filled_ms") else None),
                    "funding_rate": fr.get(sym), "upnl": u, "upnl_pct": round((px / fill - 1) * 100, 2) if (px and fill) else None,
                    "funding_paid": None})
        t["_pos"] = pos[-1]
    sync = read_order_sync(d)
    for x, p in zip(pos, [p for p in props if (p.get("trade") or {}).get("status") in FUT_OPEN]):
        om = (p.get("trade") or {}).get("om") or {}
        if om:
            x.update(stop=om["sl"], tp=om["tp"], orig_stop=om["orig_sl"], orig_tp=om["orig_tp"], sl_off=om["sl_off"], tp_off=om["tp_off"],
                     edits=om["edits"], fill_px=om["fill_px"], valid=p.get("valid"))
        sy = (sync.get("trades") or {}).get(p.get("pid")) if sync.get("fresh") else None
        if sy and sy.get("ok") is False:
            x["mismatch"] = [redact(i)[:200] for i in (sy.get("issues") or [])][:6]
            x["mismatch_kst"] = sync.get("checked_kst")
    out["positions"] = pos
    # (2.2) gross (before fees / funding) per booked trade + real trade windows for the income ledger
    now_ms_ = int(time.time() * 1000); out["_trades"] = []
    for p in props:
        t = p.get("trade") or {}
        if isinstance(t.get("pnl_usdt"), (int, float)) and isinstance(t.get("fees_usdt"), (int, float)):
            t["gross_usdt"] = round(t["pnl_usdt"] + t["fees_usdt"] - _f(t.get("funding_usdt")), 4)
        start = t.get("placed_ms") or t.get("filled_ms") or p.get("created_ms")
        if not t or t.get("mode") == "dry" or not start or (t.get("status") == "cancelled" and not t.get("fill_px")):
            t.pop("_pos", None); continue
        sym = t.get("symbol") or p.get("symbol") or (str(p["coin"]) + "USDT")
        end = int(t["exit_ms"]) + 15 * 60_000 if t.get("exit_ms") else now_ms_
        t["_coin"] = p.get("coin")
        out["_trades"].append((sym, int(start) - 60_000, end, t, t.pop("_pos", None)))
    out["upnl"] = round(upnl, 2)
    out["in_use"] = round(sum(_f(x.get("usdt")) for x in pos), 2)
    closed = [p["trade"] for p in props if (p.get("trade") or {}).get("status") == "closed"]
    out["fees_total"] = round(sum(_f(t.get("fees_usdt")) for t in closed), 4)
    out["funding_total"] = round(sum(_f(t.get("funding_usdt")) for t in closed), 4)
    out["proposals"] = [dict(p, reason=redact(p.get("reason", ""))[:300], refusal=redact(p.get("refusal", ""))[:200])
                        for p in props[::-1][:40]]
    real, hypo = [], []
    for p in props:
        t = p.get("trade") or {}
        if t.get("status") == "closed" and isinstance(t.get("pnl_usdt"), (int, float)) and t.get("exit_ms"):
            real.append((t["exit_ms"], t["pnl_usdt"]))
        h = p.get("hypo") or {}
        if p["decision"] != "refused" and isinstance(h.get("pnl_pct"), (int, float)) and h.get("exit_ms"):
            hypo.append((h["exit_ms"], h["pnl_pct"] * prop_size(p, per_trade) / 100))
    t_first = min([p["created_ms"] for p in props if p.get("created_ms")] or [0])
    def cum(xs):
        s, o = 0.0, ([[t_first, 0.0]] if t_first and xs else [])
        for tt, v in sorted(xs):
            s += v; o.append([tt, round(s, 2)])
        return o
    out["real_curve"] = cum(real); out["hypo_curve"] = cum(hypo)
    out["real_pnl"] = out["real_curve"][-1][1] if out["real_curve"] else 0.0
    return out

# ---------------------------------------------------------------- income ledger (2.2.0): funding + commission + realized P&L
# 단타봇F 1.3+ (whole wallet, its own key) and 스윙F 1.1+ (its coins only) write income_ledger.csv from Binance's income
# history. Botboard only reads those files (never keys, never the signed API). Both bots share ONE futures wallet, so rows
# are attributed: swing coins -> 스윙, a symbol inside a real scalp trade window (order - 1 min .. exit + 15 min) -> 단타,
# both -> 겹침 (flagged), anything else -> 기타 (manual trades etc.). TRANSFER-like rows are not P&L.
INCOME_NON_PNL = ("TRANSFER", "INTERNAL_TRANSFER", "CROSS_COLLATERAL_TRANSFER", "STRATEGY_UMFUTURES_TRANSFER",
                  "COIN_SWAP_DEPOSIT", "COIN_SWAP_WITHDRAW", "AUTO_EXCHANGE")
INCOME_CAT = {"REALIZED_PNL": "realized", "COMMISSION": "commission", "FUNDING_FEE": "funding"}
INCOME_OWNERS = ("s7f", "scalpf", "other", "overlap")
_income_cache = {}

def _read_income_file(path):
    try:
        mt = os.path.getmtime(path)
    except OSError:
        return []
    c = _income_cache.get(path)
    if c and c[0] == mt:
        return c[1]
    rows = []
    try:
        with open(path, encoding="utf-8", newline="") as f:
            for r in csv.DictReader(f):
                try:
                    rows.append({"time_ms": int(r["time_ms"]), "symbol": r.get("symbol") or "", "income_type": r.get("income_type") or "",
                                 "income_usdt": float(r.get("income_usdt") or 0), "key": r.get("key") or ""})
                except (TypeError, ValueError, KeyError):
                    continue
    except OSError:
        return []
    _income_cache[path] = (mt, rows)
    return rows

def read_income_rows(paths):
    seen, out = set(), []
    for p in paths:
        for r in _read_income_file(p):
            k = r["key"] or f'{r["income_type"]}:{r["symbol"]}:{r["time_ms"]}:{r["income_usdt"]}'
            if k in seen:
                continue
            seen.add(k); out.append(r)
    out.sort(key=lambda r: r["time_ms"])
    return out

def income_owner_fn(swing, windows):
    def f(r):
        sym = r.get("symbol") or ""
        if not sym:
            return "account"
        base = sym[:-4] if sym.endswith("USDT") else sym
        sw = base in swing
        sc = any(a <= r["time_ms"] <= b for a, b in windows.get(sym, ()))
        return "overlap" if (sw and sc) else "s7f" if sw else "scalpf" if sc else "other"
    return f

def _bucket():
    return {"realized": 0.0, "commission": 0.0, "funding": 0.0, "etc": 0.0, "net": 0.0, "n": 0}

def _badd(b, r):
    if r["income_type"] in INCOME_NON_PNL:
        return
    v = r["income_usdt"]; b[INCOME_CAT.get(r["income_type"], "etc")] += v; b["net"] += v; b["n"] += 1

def _bround(b):
    return {k: (round(v, 4) if isinstance(v, float) else v) for k, v in b.items()}

def income_sum(rows, sym=None, start=0, end=None):
    b = _bucket()
    for r in rows:
        if (sym and r["symbol"] != sym) or r["time_ms"] < start or (end is not None and r["time_ms"] > end):
            continue
        _badd(b, r)
    return _bround(b)

def income_view(rows, owner, now=None):
    """{period: {owner: bucket}} for today (since 09:00 KST = Binance UTC day), 7 days, 30 days, whole record."""
    now = int(now or time.time() * 1000)
    d0 = utc_day_start(now)
    periods = {"today": d0, "d7": d0 - 6 * DAY_MS, "d30": d0 - 29 * DAY_MS, "total": 0}
    out = {k: {o: _bucket() for o in INCOME_OWNERS + ("all",)} for k in periods}
    for r in rows:
        o = owner(r)
        if o == "account":
            continue
        for k, s in periods.items():
            if r["time_ms"] >= s:
                _badd(out[k][o], r); _badd(out[k]["all"], r)
    return {k: {o: _bround(b) for o, b in v.items()} for k, v in out.items()}

def journal_flag(t):
    """(2.2.1) Booked live scalp trade that disagrees with the exchange: exit price 0 / nothing sold (old 1.3.0 time-stop bug),
    or |journal net - income net| >= max($0.10, 2% of the trade). -> {'journal','exchange','diff','why'} or None."""
    if t.get("status") != "closed" or t.get("mode") == "dry" or not isinstance(t.get("pnl_usdt"), (int, float)):
        return None
    j = t["pnl_usdt"]; x = t.get("x")
    xn = x["net"] if x and x.get("realized") else None        # no REALIZED_PNL in the window -> nothing to compare
    px = t.get("exit_px")
    if isinstance(px, (int, float)) and px <= 0:
        return {"journal": j, "exchange": xn, "diff": round(j - xn, 4) if xn is not None else None, "why": "종료가 0"}
    if xn is not None and abs(j - xn) >= max(0.10, 0.02 * _f(t.get("usdt") or t.get("cost"), 20.0)):
        return {"journal": j, "exchange": xn, "diff": round(j - xn, 4), "why": "거래소와 차이"}
    return None

def swing_flag(row, pnl, margin, x):
    """(2.2.2) Closed live swing (S7F) trade vs exchange income over [entry-1min, exit+15min] (entry + exit commission,
    funding, realized): exit price 0 / nothing sold (fill-delay bug before 1.2) or |journal - exchange| >= max($0.10, 2% margin)."""
    xn = x["net"] if x and x.get("realized") else None
    px = row.get("price")
    if not isinstance(px, (int, float)) or px <= 0 or _f(row.get("qty")) <= 0:
        return {"journal": pnl, "exchange": xn, "diff": round(pnl - xn, 4) if xn is not None else None, "why": "종료가 0"}
    if xn is not None and abs(pnl - xn) >= max(0.10, 0.02 * (margin or 20.0)):
        return {"journal": pnl, "exchange": xn, "diff": round(pnl - xn, 4), "why": "거래소와 차이"}
    return None

def read_income(conf, bots, now=None):
    """Ledger view for /api/data + attach exchange numbers to scalp trades / open positions. Never raises."""
    now = int(now or time.time() * 1000)
    dirs = {k: os.path.expanduser(conf["bots"].get(k) or {"s7f": "~/s7bot_futures", "scalpf": "~/scalpbot_futures"}[k]) for k in FUTURE_KINDS}
    paths = [os.path.join(dirs["scalpf"], "income_ledger.csv"), os.path.join(dirs["s7f"], "income_ledger.csv")]
    rows = read_income_rows(paths)
    syncs = {}
    for k in FUTURE_KINDS:
        sj = read_json(os.path.join(dirs[k], "income_sync.json"), None)
        if sj:
            syncs[k] = {"time": str(sj.get("checked_kst") or "").replace("T", " ")[:16], "first": str(sj.get("first_kst") or "")[:10],
                        "error": redact(sj.get("error") or "")[:160] or None, "rows": sj.get("rows")}
    s7 = next((b for b in bots if b.get("kind") == "s7f"), {})
    sc = next((b for b in bots if b.get("kind") == "scalpf"), {})
    swing = set(s7.get("_coins") or [])
    windows = {}
    for sym, a, b, t, pos in sc.get("_trades") or []:
        windows.setdefault(sym, []).append((a, b))
    owner = income_owner_fn(swing, windows)
    bad = []
    for sym, a, b, t, pos in sc.get("_trades") or []:
        x = income_sum(rows, sym, a, b)
        if x["n"]:
            t["x"] = x
            if pos is not None:
                pos["funding_paid"] = x["funding"]
        f = journal_flag(t)
        if f:
            t["x_flag"] = f; bad.append(dict(f, bot="scalpf", coin=t.get("_coin") or sym.replace("USDT", ""), exit_kst=kst(t["exit_ms"]) if t.get("exit_ms") else ""))
        t.pop("_coin", None)
    for sym, a, b, margin, pnl, row in s7.get("_strades") or []:
        x = income_sum(rows, sym, a, b) if rows else None
        f = swing_flag(row, pnl, margin, x if x and x["n"] else None)
        if f:
            row["x_flag"] = f; bad.append(dict(f, bot="s7f", coin=row.get("coin"), exit_kst=row.get("t") or ""))
    out = {"available": bool(rows), "sync": syncs, "first": min([r["time_ms"] for r in rows] or [0]), "mismatch": bad}
    out["first_kst"] = kst(out["first"]) if out["first"] else ""
    if rows:
        out["periods"] = income_view(rows, owner, now)
        out["overlap"] = out["periods"]["total"]["overlap"]["n"] > 0
    real = [r for r in (sc.get("_pnlrows") or []) if r.get("kind") == "real"]
    out["calendar"] = scalpf_calendar(rows, owner, real, datetime.fromtimestamp(now / 1000, KST))
    return out


# ---------------------------------------------------------------- (2.6.0) 단타 월간 달력: 거래소 실현 손익(있으면) + 일지 승률, 한국 시간 0시 기준
# Binance 앱 자산 리포트와 같은 달력. "오늘"은 한국 날짜(0시~24시)이고, 거래소 카드의 오늘(09:00 KST=UTC 0시)과는 다르다.
# Trade PNL = REALIZED_PNL only (수수료·펀딩은 net 에만). 승률 = 그날 실제 종료 건 중 이익 건 (미체결·가상 제외).
CAL_SRC_LABEL = {
    "income": "거래소 실현 손익(단타 귀속, income_ledger) · 날짜는 한국 시간 0시 기준 · 승률은 단타 일지 실제 종료 건",
    "journal": "단타 일지 실제 체결 손익(가상 결과 아님) · 날짜는 한국 시간 0시 기준",
}

def kst_day(ms):
    """Civil date in KST for a unix-ms timestamp, 'YYYY-MM-DD'."""
    return datetime.fromtimestamp(ms / 1000, KST).strftime("%Y-%m-%d") if ms else ""

def _cal_empty():
    return {"pnl": 0.0, "net": 0.0, "closed": 0, "win": 0, "income_n": 0}

def _cal_sum(days, keys):
    pnl = net = closed = win = n = 0
    for k in keys:
        d = days.get(k)
        if not d:
            continue
        n += 1; pnl += d["pnl"]; net += d["net"]; closed += d["closed"]; win += d["win"]
    return {"days_traded": n, "closed": closed, "win": win,
            "winrate": round(win / closed * 100, 1) if closed else None,
            "pnl": round(pnl, 2), "net": round(net, 2)}

def _cal_keys_between(start, end):
    """Inclusive YYYY-MM-DD range in KST civil dates."""
    a = datetime.fromisoformat(start).replace(tzinfo=KST)
    b = datetime.fromisoformat(end).replace(tzinfo=KST)
    out = []
    while a <= b:
        out.append(a.strftime("%Y-%m-%d")); a += timedelta(days=1)
    return out

def scalpf_calendar(income_rows, owner_fn, real_rows, now=None):
    """Monthly calendar payload for the 단타 선물 tab (and a compact copy on 요약).
    Prefer exchange REALIZED_PNL attributed to scalpf for $ PnL; always take win/closed from
    journal real (filled+closed) rows. Day boundary is KST midnight, not Binance 09:00."""
    now = now or now_kst()
    today = now.strftime("%Y-%m-%d")
    days = {}
    has_realized = False
    if income_rows:
        for r in income_rows:
            if r.get("income_type") in INCOME_NON_PNL:
                continue
            o = owner_fn(r) if owner_fn else "scalpf"
            if o != "scalpf":
                continue
            key = kst_day(r.get("time_ms"))
            if not key:
                continue
            b = days.setdefault(key, _cal_empty())
            v = float(r.get("income_usdt") or 0)
            cat = INCOME_CAT.get(r.get("income_type"), "etc")
            if cat == "realized":
                b["pnl"] += v; b["income_n"] += 1; has_realized = True
            b["net"] += v
    source = "income" if has_realized else "journal"
    for r in real_rows or []:
        if r.get("kind") not in (None, "real"):
            continue
        key = kst_day(r.get("ms"))
        if not key:
            continue
        b = days.setdefault(key, _cal_empty())
        b["closed"] += 1
        usd = r.get("usd"); pct = r.get("pct")
        won = (isinstance(usd, (int, float)) and usd > 0) or (usd in (None, 0) and isinstance(pct, (int, float)) and pct > 0)
        if won:
            b["win"] += 1
        if source == "journal":
            if isinstance(usd, (int, float)):
                b["pnl"] += usd; b["net"] += usd
    out_days = {}
    for k, b in days.items():
        if source == "income" and b["income_n"] == 0 and b["closed"] == 0:
            continue
        if source == "journal" and b["closed"] == 0:
            continue
        out_days[k] = {"pnl": round(b["pnl"], 2), "net": round(b["net"], 2),
                       "closed": b["closed"], "win": b["win"],
                       "winrate": round(b["win"] / b["closed"] * 100, 1) if b["closed"] else None}
    d7_start = (now - timedelta(days=6)).strftime("%Y-%m-%d")
    return {"source": source, "source_label": CAL_SRC_LABEL[source],
            "day_boundary": "kst_midnight", "now": today,
            "days": out_days, "d7": _cal_sum(out_days, _cal_keys_between(d7_start, today))}

# ---------------------------------------------------------------- account (Binance-app style asset card, 2.1.0)
# 단타봇F 1.1.2+ writes ~/scalpbot_futures/account_snapshot.json (every 5 min) + account_history.csv. Botboard only reads
# those files (never API keys). P&L = margin-balance change - net transfers (deposits/withdrawals), like the Binance app.
# "Today" resets at 00:00 UTC = 09:00 KST (Binance).
_hist_cache = {}

def _read_account_history(path):
    try:
        st = os.stat(path)
    except OSError:
        return []
    key = (st.st_mtime_ns, st.st_size)
    c = _hist_cache.get(path)
    if c and c[0] == key:
        return c[1]
    rows = []
    with open(path, encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            try:
                rows.append((int(r["time_ms"]), float(r["margin_balance"]), float(r["wallet_balance"]),
                             float(r["unrealized_pnl"]), float(r.get("net_transfers") or 0)))
            except (KeyError, TypeError, ValueError):
                continue
    rows.sort()
    _hist_cache[path] = (key, rows)
    return rows

def utc_day_start(ms):
    return (int(ms) // DAY_MS) * DAY_MS

def _pnl_since(rows, start_ms, now_eq, now_net):
    """P&L from the last history row at/before start_ms (or the first row if history starts later) to now."""
    if not rows:
        return None
    base = None
    for r in rows:
        if r[0] <= start_ms:
            base = r
        else:
            break
    partial = base is None
    if base is None:
        base = rows[0]
    dnet = now_net - base[4]
    pnl = (now_eq - base[1]) - dnet
    denom = base[1] + max(0.0, dnet)
    return {"pnl": round(pnl, 2), "pct": round(pnl / denom * 100, 2) if denom > 0 else None, "from": kst(base[0]),
            "partial": partial, "base": round(base[1], 2), "net_transfers": round(dnet, 2)}

def _downsample(pts, n=360):
    if len(pts) <= n:
        return pts
    step = len(pts) / float(n)
    out = [pts[int(i * step)] for i in range(n)]
    if out[-1] != pts[-1]:
        out.append(pts[-1])
    return out

def read_account(conf, now=None):
    jp = os.path.expanduser(conf.get("account_snapshot") or DEFAULT_CONF["account_snapshot"])
    snap = read_json(jp, None)
    if not isinstance(snap, dict) or "margin_balance" not in snap:
        return {"available": False, "path": jp}
    if not _f(snap.get("time_ms")):
        return {"available": False, "path": jp, "error": "계좌 스냅샷 형식이 이상해요 (time_ms 없음)"}
    now = int(now or time.time() * 1000)
    hist_name = os.path.basename(str(snap.get("history_file") or "account_history.csv"))   # same folder only
    rows = _read_account_history(os.path.join(os.path.dirname(jp), hist_name))
    eq, net = _f(snap.get("margin_balance")), _f((snap.get("transfers") or {}).get("net"))
    t = int(snap.get("time_ms") or 0)
    if not rows or rows[-1][0] < t:
        rows = rows + [(t, eq, _f(snap.get("wallet_balance")), _f(snap.get("unrealized_pnl")), net)]
    today0 = utc_day_start(now)
    out = {"available": True, "time": kst(t), "age_min": round((now - t) / 60000, 1) if t else None,
           "stale": (now - t) > 20 * 60_000, "error": redact(snap.get("error"))[:200] if snap.get("error") else None,
           "equity": round(eq, 2), "wallet": round(_f(snap.get("wallet_balance")), 2), "upnl": round(_f(snap.get("unrealized_pnl")), 2),
           "available_balance": round(_f(snap.get("available_balance")), 2),
           "today": _pnl_since(rows, today0, eq, net), "d7": _pnl_since(rows, today0 - 6 * DAY_MS, eq, net),
           "d30": _pnl_since(rows, today0 - 29 * DAY_MS, eq, net), "total": _pnl_since(rows, rows[0][0], eq, net),
           "since": kst(rows[0][0]), "net_transfers_total": round(net - rows[0][4], 2), "today_reset": "09:00 KST (UTC 00:00)",
           "transfers_recent": [{"t": kst(x.get("time_ms")), "amount": round(_f(x.get("amount")), 2)}
                                for x in ((snap.get("transfers") or {}).get("recent") or [])[-5:]]}
    out["equity_curve"] = _downsample([[r[0], round(r[1], 2)] for r in rows if r[0] >= now - 30 * DAY_MS])
    daily = []                                        # Binance-style daily P&L, last 7 UTC days (09:00 KST boundaries)
    for i in range(6, -1, -1):
        d0 = today0 - i * DAY_MS; d1 = d0 + DAY_MS
        inside = [r for r in rows if r[0] <= min(d1, now)]
        if not inside or inside[-1][0] < d0 and i:
            continue
        e = inside[-1]
        p = _pnl_since(rows, d0, e[1], e[4])
        if p:
            daily.append({"day": datetime.fromtimestamp(d0 / 1000, KST).strftime("%m/%d"), "pnl": p["pnl"], "pct": p["pct"], "partial": p["partial"]})
    out["daily"] = daily
    return out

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
            "open": {"scalpf": len(sc.get("positions") or []), "s7f": len(s7.get("positions") or [])},
            "mode": {"scalpf": sc.get("mode"), "s7f": s7.get("mode")}, "btc": btc_regime(mk)}

def read_econ(conf, now=None):
    """Read-only weekly economy notes (botboard/weekly_econ.json, updated by a git push + update.sh). Plain text only:
    strings are length-capped and rendered escaped on the page; anything malformed -> available False."""
    path = os.path.expanduser(conf.get("weekly_econ") or os.path.join(HERE, "weekly_econ.json"))
    try:
        with open(path, encoding="utf-8") as f:
            raw = json.loads(f.read(64_000))
    except FileNotFoundError:
        return {"available": False, "note": "경제 흐름 파일(weekly_econ.json)이 아직 없어요."}
    except Exception as e:
        return {"available": False, "note": f"경제 흐름 파일을 못 읽었어요 ({type(e).__name__})."}
    if not isinstance(raw, dict):
        return {"available": False, "note": "경제 흐름 파일 형식이 달라요."}
    def lines(k):
        v = raw.get(k) or []
        return [str(x)[:ECON_MAX_CHARS] for x in v if isinstance(x, (str, int, float))][:ECON_MAX_LINES] if isinstance(v, list) else []
    out = {"available": True, "period": str(raw.get("period") or "")[:60], "updated": str(raw.get("updated") or "")[:20],
           "lines": lines("lines"), "next": lines("next"), "note": str(raw.get("note") or "")[:ECON_MAX_CHARS]}
    up = parse_iso_ms(out["updated"])
    now = now or now_kst()
    out["stale"] = bool(up and int(now.timestamp() * 1000) - up > 10 * DAY_MS)
    return out

def collect(conf, mk):
    t0 = time.time()
    bots = []
    for kind in FUTURE_KINDS:
        d = os.path.expanduser(conf["bots"].get(kind) or {"s7f": "~/s7bot_futures", "scalpf": "~/scalpbot_futures"}[kind])
        try:
            b = read_s7f(mk, d) if kind == "s7f" else read_scalpf(mk, d)
        except Exception as e:
            b = {"kind": kind, "name": kind, "installed": True, "error": f"읽기 오류: {type(e).__name__}: {redact(e)[:200]}"}
        bots.append(b)
    archive = []
    if conf.get("show_spot_archive"):
        for kind in SPOT_KINDS:
            d = os.path.expanduser(conf["bots"].get(kind, f"~/{kind}bot"))
            if not os.path.isdir(d):
                continue
            try:
                b = read_scalp(mk, d) if kind == "scalp" else read_trend_bot(mk, kind, d)
            except Exception as e:
                b = {"kind": kind, "name": kind, "installed": True, "error": f"읽기 오류: {type(e).__name__}: {redact(e)[:200]}"}
            archive.append(b)
    s7 = next((b for b in bots if b.get("kind") == "s7f"), {})
    sc = next((b for b in bots if b.get("kind") == "scalpf"), {})
    s7_pnl = s7.get("pnl") or 0.0
    sc_real = sc.get("real_pnl") or 0.0
    sc_upnl = sc.get("upnl") or 0.0
    pnl = round(s7_pnl + sc_real, 2)
    fw = conf.get("futures_wallet_start")
    wallet = None
    if isinstance(fw, (int, float)) and fw > 0:
        wallet = {"start": round(fw, 2), "est": round(fw + s7_pnl + sc_real + sc_upnl, 2)}
    try:
        account = read_account(conf)
    except Exception as e:
        account = {"available": False, "error": f"읽기 오류: {type(e).__name__}: {redact(e)[:160]}"}
    try:
        income = read_income(conf, bots)
    except Exception as e:
        income = {"available": False, "error": f"읽기 오류: {type(e).__name__}: {redact(e)[:160]}"}
    rows = [r for b in bots for r in (b.get("_pnlrows") or [])]
    calendar = (income or {}).pop("calendar", None)
    if not calendar:
        try:
            calendar = scalpf_calendar([], None, [r for r in rows if r.get("bot") == "scalpf" and r.get("kind") == "real"])
        except Exception as e:
            calendar = {"source": "none", "days": {}, "error": f"읽기 오류: {type(e).__name__}: {redact(e)[:160]}"}
    try:
        weekly = weekly_summary(rows, bots, mk)
    except Exception as e:
        weekly = {"error": f"읽기 오류: {type(e).__name__}: {redact(e)[:160]}"}
    try:
        periods = pnl_periods(rows)
    except Exception as e:
        periods = {"error": f"읽기 오류: {type(e).__name__}: {redact(e)[:160]}"}
    try:
        econ = read_econ(conf)
    except Exception as e:
        econ = {"available": False, "note": f"읽기 오류: {type(e).__name__}"}
    for b in bots:
        b.pop("_coins", None); b.pop("_trades", None); b.pop("_strades", None); b.pop("_pnlrows", None)
    for t in (b_.get("trades") or [] for b_ in bots):
        for r in t:
            r.pop("_ms", None)
    return {"generated": now_kst().strftime("%Y-%m-%d %H:%M:%S"), "version": VERSION, "bots": bots, "archive": archive,
            "account": account, "income": income, "calendar": calendar, "weekly": weekly, "periods": periods, "econ": econ,
            "combined": {"curve": futures_curve(bots), "pnl": pnl, "s7f_pnl": round(s7_pnl, 2), "scalpf_pnl": round(sc_real, 2),
                         "scalpf_upnl": round(sc_upnl, 2), "s7f_equity": s7.get("equity"), "s7f_start": s7.get("start_value"),
                         "funding": round((s7.get("funding_total") or 0) + (sc.get("funding_total") or 0), 4),
                         "fees": round((s7.get("fees_total") or 0) + (sc.get("fees_total") or 0), 4),
                         "wallet": wallet},
            "market_errors": list(mk.errors), "took_ms": int((time.time() - t0) * 1000)}

# ---------------------------------------------------------------- (2.3.0) controls: settings write + manual close via the bot CLI
def _hostname(h):
    """Host header or Origin netloc without the port. IPv6 stays bracketed ([::1])."""
    h = (h or "").strip().lower()
    if h.startswith("["):
        m = re.match(r"^(\[[^\]]+\])(?::\d+)?$", h)
        return m.group(1) if m else h
    return re.sub(r":\d+$", "", h)

def _allowed_hosts(conf):
    return {"localhost", "127.0.0.1", "[::1]"} | {h.lower() for h in (conf or {}).get("allowed_hosts") or []}

BOT_SCRIPT = {"s7f": "s7bot_futures.py", "scalpf": "scalpbot_futures.py"}
USDT_MIN, USDT_MAX = 1.0, 50000.0
# editable non-secret fields per bot: ("usdt",) | ("choice", values) | ("int", lo, hi). Nothing else can be written.
EDITABLE = {
    "s7f": {"leverage": ("choice", (1, 2)), "max_order_usdt": ("usdt",), "capital_usdt": ("usdt",), "budget_cap_usdt": ("usdt",)},
    "scalpf": {"per_trade_usdt": ("usdt",), "daily_budget_usdt": ("usdt",), "total_cap_usdt": ("usdt",), "max_open_trades": ("int", 1, 20)},
}
BOT_DEFAULTS = {   # the bots' own DEFAULT_CFG values for these fields (used when config.json does not set them)
    "s7f": {"leverage": 1, "max_order_usdt": 40.0, "capital_usdt": 100.0, "budget_cap_usdt": 150.0},
    "scalpf": {"per_trade_usdt": 20.0, "daily_budget_usdt": 80.0, "total_cap_usdt": 80.0, "max_open_trades": 4},
}
FIELD_KO = {"leverage": "추후 배율", "max_order_usdt": "1회 한도", "capital_usdt": "자본", "budget_cap_usdt": "총 한도",
            "per_trade_usdt": "1회 금액", "daily_budget_usdt": "하루 한도", "total_cap_usdt": "총 한도", "max_open_trades": "동시 건수"}
CLOSE_ID_RE = {"s7f": re.compile(r"[A-Z0-9]{1,20}"), "scalpf": re.compile(r"[A-Za-z0-9]{1,40}")}
CLOSE_TIMEOUT = 90                  # seconds; the bot itself waits <= 45 s for its lock

class ActionError(Exception):
    def __init__(self, msg, code=400):
        super().__init__(msg); self.code = code

def bot_dir(conf, bot):
    if bot not in BOT_SCRIPT:
        raise ActionError("bot 은 s7f 또는 scalpf 만 돼요.")
    d = os.path.expanduser((conf.get("bots") or {}).get(bot) or {"s7f": "~/s7bot_futures", "scalpf": "~/scalpbot_futures"}[bot])
    if not os.path.isfile(os.path.join(d, BOT_SCRIPT[bot])):
        raise ActionError(f"{d} 에 {BOT_SCRIPT[bot]} 이 없어요.", 404)
    return d

def _num(v, name):
    if isinstance(v, bool) or not isinstance(v, (int, float, str)):
        raise ActionError(f"{FIELD_KO.get(name, name)}: 숫자를 넣어 주세요.")
    try:
        x = float(v)
    except ValueError:
        raise ActionError(f"{FIELD_KO.get(name, name)}: 숫자를 넣어 주세요.")
    if x != x or x in (float("inf"), float("-inf")):
        raise ActionError(f"{FIELD_KO.get(name, name)}: 숫자를 넣어 주세요.")
    return x

SIZE_BUFFER = 1.01                  # same 1% fee margin as 단타봇F live_place_buy / balance_refusal
BAL_TIMEOUT = 40                    # seconds for `scalpbot_futures.py balance-json`

def _money(x):
    x = round(float(x), 2)
    return int(x) if x == int(x) else x

def scalp_sizing(per, n):
    """(2.7) 총 한도(자동) = 1회 금액 x 동시 건수; 필요 증거금 = that x 1.01 (1x, fee margin)."""
    tot = _money(per * n)
    return {"total_calc": tot, "required": round(per * n * SIZE_BUFFER, 2), "buffer": SIZE_BUFFER}

def validate_settings(bot, fields, current, balance_fn=None, info=None):
    """-> dict of cleaned new values. Raises ActionError (Korean) on anything outside the whitelist / bounds / caps.
    current: the bot's current values (config.json + bot defaults). s7f caps are checked on the merged result, never auto-scaled.
    (2.7) scalpf: changing 1회 금액 or 동시 건수 auto-sets 총 한도 = 1회 x 동시 (and keeps 하루 한도 at the same number of
    trades per day) unless that field is sent explicitly; an explicit 총 한도 must stay between 1회 and 1회 x 동시.
    Any change that raises 1회 x 동시 must fit the futures wallet: balance_fn() -> {"usable", ...} (fetched at save time);
    no balance_fn / fetch error -> refused. Lowering the size never needs the balance. info (dict) gets the balance + auto keys."""
    spec = EDITABLE.get(bot)
    if spec is None:
        raise ActionError("bot 은 s7f 또는 scalpf 만 돼요.")
    if not isinstance(fields, dict) or not fields:
        raise ActionError("바꿀 값이 없어요.")
    if bot == "scalpf" and "leverage" in fields:
        raise ActionError("단타F 배율은 1배 고정이에요 (코드에 고정, 설정으로 못 바꿔요).")
    out = {}
    for k, v in fields.items():
        if k not in spec:
            raise ActionError(f"'{str(k)[:40]}' 은 봇보드에서 바꿀 수 없는 항목이에요.")
        kind = spec[k]
        if kind[0] == "choice":
            x = _num(v, k)
            if x != int(x) or int(x) not in kind[1]:
                raise ActionError(f"{FIELD_KO[k]}: {' 또는 '.join(map(str, kind[1]))} 만 돼요.")
            out[k] = int(x)
        elif kind[0] == "int":
            x = _num(v, k)
            if x != int(x) or not kind[1] <= int(x) <= kind[2]:
                raise ActionError(f"{FIELD_KO[k]}: {kind[1]}~{kind[2]} 사이 정수만 돼요.")
            out[k] = int(x)
        else:
            x = _num(v, k)
            if not USDT_MIN <= x <= USDT_MAX:
                raise ActionError(f"{FIELD_KO[k]}: ${USDT_MIN:g} ~ ${USDT_MAX:,.0f} 사이로 넣어 주세요 (오타 방지).")
            x = round(x, 2)
            out[k] = int(x) if x == int(x) else x      # 200 not 200.0 in config.json
    m = dict(BOT_DEFAULTS[bot]); m.update({k: v for k, v in (current or {}).items() if k in spec and v is not None}); m.update(out)
    if bot == "s7f":
        if m["max_order_usdt"] > m["capital_usdt"] + 1e-9:
            raise ActionError(f"1회 한도 ${m['max_order_usdt']:g} 가 자본 ${m['capital_usdt']:g} 보다 커요. 자본도 같이 올려 주세요.")
        if m["max_order_usdt"] > m["budget_cap_usdt"] + 1e-9:
            raise ActionError(f"1회 한도 ${m['max_order_usdt']:g} 가 총 한도 ${m['budget_cap_usdt']:g} 보다 커요. 총 한도도 같이 올려 주세요.")
    else:
        m0 = dict(BOT_DEFAULTS[bot]); m0.update({k: v for k, v in (current or {}).items() if k in spec and v is not None})
        auto = []
        size_changed = any(k in out and float(out[k]) != float(m0[k]) for k in ("per_trade_usdt", "max_open_trades"))
        if size_changed and "total_cap_usdt" not in out:
            out["total_cap_usdt"] = _money(m["per_trade_usdt"] * m["max_open_trades"]); auto.append("total_cap_usdt")
        if "per_trade_usdt" in out and float(out["per_trade_usdt"]) != float(m0["per_trade_usdt"]) and "daily_budget_usdt" not in out:
            ratio = max(1, int(round(float(m0["daily_budget_usdt"]) / float(m0["per_trade_usdt"]))))
            out["daily_budget_usdt"] = _money(m["per_trade_usdt"] * ratio); auto.append("daily_budget_usdt")
        for k in auto:
            if not USDT_MIN <= out[k] <= USDT_MAX:
                raise ActionError(f"{FIELD_KO[k]}(자동) ${out[k]:g} 가 범위 ${USDT_MIN:g} ~ ${USDT_MAX:,.0f} 를 벗어나요. 1회 금액·동시 건수를 확인해 주세요.")
        m.update(out)
        exp = m["per_trade_usdt"] * m["max_open_trades"]
        if "total_cap_usdt" in out and "total_cap_usdt" not in auto and m["total_cap_usdt"] > exp + 1e-9:
            raise ActionError(f"총 한도 ${m['total_cap_usdt']:g} 가 1회 ${m['per_trade_usdt']:g} × 동시 {m['max_open_trades']}건 = ${_money(exp):g} 보다 커요. "
                              f"총 한도는 ${_money(exp):g} 이하로 넣거나 비워 두면 자동으로 맞춰요.")
        if info is not None:
            info["auto"] = auto
        if m["per_trade_usdt"] > m["total_cap_usdt"] + 1e-9:
            raise ActionError(f"1회 금액 ${m['per_trade_usdt']:g} 가 총 한도 ${m['total_cap_usdt']:g} 보다 커요. 총 한도도 같이 올려 주세요.")
        if m["per_trade_usdt"] > m["daily_budget_usdt"] + 1e-9:
            raise ActionError(f"1회 금액 ${m['per_trade_usdt']:g} 가 하루 한도 ${m['daily_budget_usdt']:g} 보다 커요. 하루 한도도 같이 올려 주세요.")
        old_exp = float(m0["per_trade_usdt"]) * float(m0["max_open_trades"])
        if exp > old_exp + 1e-9:                         # more money at once than before -> must fit the wallet
            sz = scalp_sizing(m["per_trade_usdt"], m["max_open_trades"])
            if balance_fn is None:
                raise ActionError("선물 지갑 보유금을 확인할 수 없어서 저장을 막았어요.", 503)
            bal = balance_fn()
            usable = float(bal.get("usable") or 0)
            if info is not None:
                info["balance"] = bal; info["sizing"] = sz
            if sz["required"] > usable + 1e-9:
                raise ActionError(
                    f"보유금 초과라 저장 안 했어요: 1회 ${m['per_trade_usdt']:g} × 동시 {m['max_open_trades']}건 = ${sz['total_calc']:g} "
                    f"(수수료 여유 1% 포함 필요 증거금 ${sz['required']:,.2f}) > 보유금 ${usable:,.2f} "
                    f"(사용 가능 ${float(bal.get('available_balance') or 0):,.2f} + 단타 진행 중 ${float(bal.get('scalp_open_usdt') or 0):,.2f}). "
                    f"1회 금액이나 동시 건수를 줄이거나, 선물 지갑에 USDT를 더 넣은 뒤 다시 해 주세요.", 422)
    return out

def fetch_scalp_balance(d, popen=None, timeout=None):
    """(2.7) Ask 단타봇F for the live futures wallet (`balance-json`, read-only, the bot reads its own keys; botboard never does).
    -> {"usable", "available_balance", "scalp_open_usdt", "margin_balance", ...}. Any failure -> ActionError (save blocked)."""
    argv = [bot_python(d), BOT_SCRIPT["scalpf"], "balance-json"]
    ok, text = run_cli(argv, d, popen=popen, timeout=timeout or BAL_TIMEOUT, scrub_n=4000)
    js = None
    for line in reversed((text or "").splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                js = json.loads(line)
            except ValueError:
                js = None
            break
    if ok and isinstance(js, dict) and js.get("ok") and isinstance(js.get("usable"), (int, float)):
        return {k: js.get(k) for k in ("usable", "available_balance", "margin_balance", "wallet_balance", "scalp_open_usdt", "scalp_open_n", "time_ms")}
    why = (js or {}).get("error") if isinstance(js, dict) else None
    if not why:
        lines = [x for x in (text or "").splitlines() if x.strip()]
        why = lines[-1] if lines else "응답 없음"
    why = redact(why)[:160]
    raise ActionError(f"선물 지갑 잔고를 바이낸스에서 확인하지 못해서 저장을 막았어요 ({why}). 금액을 줄이는 변경은 확인 없이 돼요. "
                      "봇 서버의 API 키·네트워크를 확인한 뒤 다시 해 주세요.", 503)

def current_settings(bot, cfg):
    """Editable values shown on the page (from the secret-free view of config.json, bot defaults filled in)."""
    c = cfg or {}
    out = {k: c.get(k, BOT_DEFAULTS[bot][k]) for k in EDITABLE[bot]}
    if bot == "scalpf":
        out["leverage"] = 1        # display only: hard-coded in the bot
    return out

def write_bot_settings(d, bot, fields, balance_fn=None, info=None):
    """Atomic in-place update of ONLY the whitelisted keys of <d>/config.json. Every other key (secrets included) is kept as
    loaded; the parsed file is never returned, logged or cached. -> {key: (old, new)}."""
    path = os.path.join(d, "config.json")
    if not os.path.isfile(path):
        raise ActionError("config.json 이 없어요 (봇 설치 확인).", 404)
    with open(path, encoding="utf-8") as f:
        try:
            raw = json.load(f)
        except ValueError:
            raise ActionError("config.json 을 읽을 수 없어요 (JSON 형식 오류). 서버에서 직접 확인해 주세요.", 500)
    if not isinstance(raw, dict):
        raise ActionError("config.json 형식이 이상해요.", 500)
    if bot == "scalpf" and raw.get("leverage", 1) not in (1, 1.0):
        raise ActionError("config.json 의 leverage 가 1 이 아니에요. 서버에서 확인해 주세요 (봇은 1배만 시작해요).", 409)
    cur = {k: raw.get(k) for k in EDITABLE[bot]}
    if bot == "scalpf" and balance_fn is None:
        balance_fn = lambda: fetch_scalp_balance(d)
    new = validate_settings(bot, fields, cur, balance_fn=balance_fn, info=info)
    changes = {k: (cur.get(k), v) for k, v in new.items() if cur.get(k) != v}
    if not changes:
        return changes
    for k, (_, v) in changes.items():
        raw[k] = v
    mode = os.stat(path).st_mode & 0o777
    fd, tmp = tempfile.mkstemp(prefix=".config.json.", suffix=".tmp", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(raw, f, ensure_ascii=False, indent=2); f.write("\n"); f.flush(); os.fsync(f.fileno())
        os.chmod(tmp, mode or 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    finally:
        raw = None
    return changes

def bot_python(d):
    v = os.path.join(d, ".venv", "bin", "python")
    return v if os.path.isfile(v) and os.access(v, os.X_OK) else (sys.executable or "python3")

def close_argv(conf, bot, ident):
    """-> (argv list, cwd). Only s7f / scalpf, strict COIN / PID pattern, never a shell."""
    d = bot_dir(conf, bot)
    ident = str(ident or "").strip()
    if bot == "s7f":
        ident = ident.upper()
    if not CLOSE_ID_RE[bot].fullmatch(ident):
        raise ActionError("코인/pid 형식이 이상해요 (영문·숫자만).")
    return [bot_python(d), BOT_SCRIPT[bot], "close", ident], d

def child_env():
    """Environment for the bot CLI without anything secret-looking (the bot reads its own .env / config.json)."""
    return {k: v for k, v in os.environ.items() if not SECRET_RE.search(k)}

def scrub(text, n=1500):
    lines = [redact(x) for x in str(text or "").splitlines() if x.strip()]
    t = "\n".join(lines)
    return t[-n:] if len(t) > n else t

def run_close(conf, bot, ident, popen=None, timeout=None, on_late=None):
    """Run `<bot> close <ident>` in the bot folder. -> (ok, Korean message). A run that outlives the timeout is NOT killed
    (it may be in the middle of booking an order); its result is reported later through on_late."""
    argv, cwd = close_argv(conf, bot, ident)
    ok, text = run_cli(argv, cwd, popen=popen, timeout=timeout, on_late=on_late)
    if ok:
        return True, text or "종료 명령을 보냈어요."
    return False, text

def run_cli(argv, cwd, popen=None, timeout=None, on_late=None, scrub_n=1500):
    """(2.5) shared runner for close / order: argv list (no shell), bot folder, secret-free env, output scrubbed."""
    popen = popen or subprocess.Popen
    try:
        pr = popen(argv, cwd=cwd, env=child_env(), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                   start_new_session=True)
    except OSError as e:
        return False, f"봇 명령을 실행하지 못했어요: {type(e).__name__}"
    try:
        out, _ = pr.communicate(timeout=timeout or CLOSE_TIMEOUT)
    except subprocess.TimeoutExpired:
        def late():
            try:
                o, _ = pr.communicate()
                if on_late:
                    on_late(pr.returncode == 0, scrub((o or b"").decode("utf-8", "replace"), scrub_n))
            except Exception:
                pass
        threading.Thread(target=late, daemon=True).start()
        return False, (f"{timeout or CLOSE_TIMEOUT}초 안에 끝나지 않았어요. 봇이 아직 처리 중일 수 있어요 (중지하지 않았어요). "
                       "1~2분 뒤 새로고침해서 포지션을 확인해 주세요. 결과는 actions.log 에 남아요.")
    text = scrub((out or b"").decode("utf-8", "replace") if isinstance(out, (bytes, bytearray)) else out, scrub_n)
    if pr.returncode == 0:
        return True, text
    return False, text or f"실패 (종료 코드 {pr.returncode})"

def audit(action, bot, detail, ok, msg, path=None):
    """One line per action in botboard/actions.log (KST, action, bot, fields or coin/pid, result). No secrets, no IPs."""
    one = lambda x, n: re.sub(r"[\x00-\x1f\x7f]+", " | ", redact(x)).strip()[:n]          # one line, no forged columns
    line = f"{now_kst():%Y-%m-%d %H:%M:%S} KST\t{one(action, 20)}\t{one(bot, 10)}\t{one(detail, 300)}\t{'OK' if ok else 'FAIL'}\t{one(msg, 500)}\n"
    try:
        p = path or os.path.join(HERE, "actions.log")
        if os.path.exists(p) and os.path.getsize(p) > 2_000_000:
            os.replace(p, p + ".1")
        with open(p, "a", encoding="utf-8") as f:
            f.write(line)
        os.chmod(p, 0o600)
    except OSError:
        pass

def _fmt(v):
    return f"{v:g}" if isinstance(v, (int, float)) and not isinstance(v, bool) else str(v)

def do_settings(conf, body):
    bot = body.get("bot")
    fields = body.get("fields")
    if fields is None:
        fields = {k: v for k, v in body.items() if k not in ("bot", "csrf")}
    d = bot_dir(conf, bot)
    info = {}
    changes = write_bot_settings(d, bot, fields, info=info)
    if not changes:
        return {"ok": True, "message": "바뀐 값이 없어요.", "changed": {}}
    auto = set(info.get("auto") or ())
    txt = ", ".join(f"{FIELD_KO.get(k, k)}{'(자동)' if k in auto else ''} {_fmt(o) if o is not None else '기본값'} → {_fmt(n)}" for k, (o, n) in changes.items())
    bal, sz = info.get("balance"), info.get("sizing")
    extra = (f" 보유금 확인: 필요 증거금 ${sz['required']:,.2f} ≤ 보유금 ${float(bal.get('usable') or 0):,.2f} "
             f"(사용 가능 ${float(bal.get('available_balance') or 0):,.2f} + 단타 진행 중 ${float(bal.get('scalp_open_usdt') or 0):,.2f}).") if bal and sz else ""
    return {"ok": True, "changed": {k: n for k, (o, n) in changes.items()},
            "message": f"저장했어요: {txt}. 다음 신규 진입부터 적용돼요 (이미 열린 포지션의 배율·크기는 그대로).{extra}"}

def do_close(conf, body, popen=None, on_late=None):
    bot = body.get("bot")
    ident = (body.get("pid") or body.get("coin")) if bot == "scalpf" else body.get("coin")
    ok, msg = run_close(conf, bot, ident, popen=popen, on_late=on_late)
    return {"ok": ok, "message": msg}

# ---------------------------------------------------------------- (2.5.0) order management ('관리' 창) via the bot CLI `order`
SYNC_FRESH_MS = 10 * 60_000           # order_sync.json older than this -> no badge (tick not running; nothing to compare)
ORDER_ACTIONS = ("preview", "set", "cancel-entry", "cancel-tp", "cancel-sl")
ORDER_KO = {"preview": "미리보기", "set": "익절/손절 수정", "cancel-entry": "진입 주문 취소", "cancel-tp": "익절만 취소", "cancel-sl": "손절만 취소"}

def order_mgmt_info(p, t):
    """Current levels of an open scalp trade (edited values first), original proposal values, off flags, last edits."""
    def f(x):
        try:
            return float(x)
        except (TypeError, ValueError):
            return None
    tp = None if t.get("tp_off") else (f(t.get("tp_live")) or f(p.get("tp")))
    sl = None if t.get("sl_off") else (f(t.get("sl_live")) or f(p.get("stop")))
    ed = [{"kst": str(e.get("kst", ""))[:19], "what": redact(str(e.get("what", "")))[:120], "src": str(e.get("src", ""))[:10]}
          for e in (t.get("edits") or [])[-8:]]
    return {"tp": tp, "sl": sl, "orig_tp": f(p.get("tp")), "orig_sl": f(p.get("stop")), "tp_off": bool(t.get("tp_off")),
            "sl_off": bool(t.get("sl_off")), "edits": ed, "fill_px": f(t.get("fill_px"))}

def read_order_sync(d, now=None):
    s = read_json(os.path.join(d, "order_sync.json"), {}) or {}
    now = now or int(time.time() * 1000)
    s["fresh"] = isinstance(s.get("checked_ms"), (int, float)) and now - s["checked_ms"] <= SYNC_FRESH_MS
    return s

def _px_arg(v, name):
    x = _num(v, name)
    if not 0 < x < 1e7:
        raise ActionError(f"{name}: 0 보다 큰 가격을 넣어 주세요.")
    return repr(float(x))

def order_argv(conf, body):
    """-> (argv list, cwd, detail). Only scalpf, strict pid, whitelisted action, numeric prices; never a shell."""
    if body.get("bot") != "scalpf":
        raise ActionError("주문 관리는 단타F(scalpf)만 돼요.")
    d = bot_dir(conf, "scalpf")
    pid = str(body.get("pid") or "").strip()
    if not CLOSE_ID_RE["scalpf"].fullmatch(pid):
        raise ActionError("pid 형식이 이상해요 (영문·숫자만).")
    action = body.get("action")
    if action not in ORDER_ACTIONS:
        raise ActionError("알 수 없는 동작이에요.")
    argv = [bot_python(d), BOT_SCRIPT["scalpf"], "order", pid, action]
    detail = f"{pid} {action}"
    if action in ("preview", "set"):
        tp, sl = body.get("tp"), body.get("sl")
        if tp in (None, "") and sl in (None, ""):
            raise ActionError("바꿀 익절가나 손절가를 넣어 주세요.")
        if tp not in (None, ""):
            argv += ["--tp", _px_arg(tp, "익절가")]; detail += f" tp={argv[-1]}"
        if sl not in (None, ""):
            argv += ["--sl", _px_arg(sl, "손절가")]; detail += f" sl={argv[-1]}"
    argv += ["--src", "botboard"]
    return argv, d, detail

def parse_order_out(text):
    for line in reversed(str(text or "").splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                r = json.loads(line)
                if isinstance(r, dict) and "ok" in r:
                    return r
            except ValueError:
                pass
    return None

def do_order(conf, body, popen=None, on_late=None):
    argv, d, _ = order_argv(conf, body)
    ok, raw = run_cli(argv, d, popen=popen, timeout=CLOSE_TIMEOUT, on_late=on_late, scrub_n=6000)
    r = parse_order_out(raw)
    if r is None:
        return {"ok": False, "message": scrub(raw) or "봇 응답을 읽지 못했어요."}
    plan = r.get("plan") if isinstance(r.get("plan"), dict) else None
    if plan:
        plan = dict({k: plan.get(k) for k in ("coin", "status", "mode", "entry", "mark", "tick", "tp", "sl", "old_tp", "old_sl", "orig_tp",
                                              "orig_sl", "tp_pct", "sl_pct", "r_mult", "changes")},
                    warnings=[redact(str(w))[:200] for w in (plan.get("warnings") or [])][:8])
    return {"ok": bool(r.get("ok")) and ok, "message": redact(str(r.get("message") or ""))[:800], "plan": plan}

def csrf_for(key, sid):
    return hmac.new(key, ("bb-csrf:" + (sid or "local")).encode(), hashlib.sha256).hexdigest()

# ---------------------------------------------------------------- auth (phone mode only)
def hash_password(pw, iters=200_000):
    salt = secrets.token_hex(16)
    h = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), iters).hex()
    return f"pbkdf2_sha256${iters}${salt}${h}"

def check_password(pw, stored):
    try:
        algo, iters, salt, h = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        x = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), int(iters)).hex()
        return hmac.compare_digest(x, h)
    except Exception:
        return False

def is_local_bind(b):
    return b in ("127.0.0.1", "localhost", "::1")

class Auth:
    def __init__(self, conf):
        self.required = not is_local_bind(conf["bind"])
        self.hash = conf.get("password_hash") or ""
        self.ttl = float(conf.get("session_hours", 12)) * 3600
        self.sessions = {}; self.fails = {}; self.lock = threading.Lock()
    def ok(self, cookie_header):
        if not self.required:
            return True
        m = re.search(r"(?:^|;\s*)bb_session=([A-Za-z0-9_-]{20,})", cookie_header or "")
        if not m:
            return False
        with self.lock:
            exp = self.sessions.get(m.group(1))
            if exp and exp > time.time():
                return True
            self.sessions.pop(m.group(1), None)
        return False
    def blocked(self, ip):
        with self.lock:
            f = self.fails.get(ip)
            return bool(f and f[0] >= 5 and time.time() - f[1] < 900)
    def login(self, ip, pw):
        if self.blocked(ip):
            return None
        time.sleep(0.5)
        if self.hash and check_password(pw, self.hash):
            tok = secrets.token_urlsafe(32)
            with self.lock:
                self.sessions[tok] = time.time() + self.ttl; self.fails.pop(ip, None)
                for k in [k for k, v in self.sessions.items() if v < time.time()]:
                    self.sessions.pop(k, None)
            return tok
        with self.lock:
            n, _ = self.fails.get(ip, (0, 0)); self.fails[ip] = (n + 1, time.time())
        return None
    def sid(self, cookie_header):
        """Session id the CSRF token is bound to: the bb_session token (password mode) or 'local' (127.0.0.1 tunnel mode)."""
        if not self.required:
            return "local"
        m = re.search(r"(?:^|;\s*)bb_session=([A-Za-z0-9_-]{20,})", cookie_header or "")
        return m.group(1) if m else ""
    def logout(self, cookie_header):
        m = re.search(r"(?:^|;\s*)bb_session=([A-Za-z0-9_-]{20,})", cookie_header or "")
        if m:
            with self.lock:
                self.sessions.pop(m.group(1), None)

# ---------------------------------------------------------------- HTTP server
def load_conf():
    conf = json.loads(json.dumps(DEFAULT_CONF))
    p = os.path.join(HERE, "botboard.json")
    if os.path.exists(p):
        with open(p, encoding="utf-8") as f:
            user = json.load(f)
        for k, v in user.items():
            if k == "bots" and isinstance(v, dict):
                conf["bots"].update(v)
            else:
                conf[k] = v
    if os.environ.get("BOTBOARD_BIND"):
        conf["bind"] = os.environ["BOTBOARD_BIND"]
    if os.environ.get("BOTBOARD_PORT"):
        conf["port"] = int(os.environ["BOTBOARD_PORT"])
    return conf

def asset(name):
    with open(os.path.join(HERE, "static", name), "rb") as f:
        return f.read()

LOGIN_HTML = """<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>봇보드 로그인</title><link rel="stylesheet" href="/style.css"></head><body class="login">
<form method="post" action="/login"><b>🔒 봇보드</b><div class="e">%ERR%</div><input type="password" name="pw" placeholder="비밀번호" autofocus autocomplete="current-password"><button>로그인</button></form></body></html>"""

class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "botboard"
    sys_version = ""
    def log_message(self, fmt, *a):
        pass   # no access log (keeps memory/disk low, no IPs written)

    def _send(self, code, body, ctype="text/html; charset=utf-8", extra=None):
        if isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; "
                         "connect-src 'self'; img-src 'self' data:; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _host_ok(self):
        app = self.server.app
        host = (self.headers.get("Host") or "").lower()
        if not is_local_bind(app["conf"]["bind"]):
            return True     # public mode: password protects it
        return _hostname(host) in _allowed_hosts(app["conf"])    # blocks DNS-rebinding pages from reading the dashboard

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        app = self.server.app
        if not self._host_ok():
            return self._send(421, "잘못된 Host", "text/plain; charset=utf-8")
        path = urllib.parse.urlparse(self.path).path
        if path == "/healthz":
            return self._send(200, f"ok {VERSION}", "text/plain")
        if path == "/login":
            return self._send(200, LOGIN_HTML.replace("%ERR%", ""))
        if path in ("/app.js", "/style.css"):
            return self._send(200, asset(path[1:]), "application/javascript; charset=utf-8" if path.endswith(".js") else "text/css; charset=utf-8")
        if not app["auth"].ok(self.headers.get("Cookie")):
            if path == "/api/data":
                return self._send(401, '{"error":"login"}', "application/json")
            return self._send(303, "", extra={"Location": "/login"})
        if path == "/":
            return self._send(200, asset("index.html"))
        if path == "/logout":
            app["auth"].logout(self.headers.get("Cookie"))
            return self._send(303, "", extra={"Location": "/login", "Set-Cookie": "bb_session=; Max-Age=0; Path=/; HttpOnly; SameSite=Strict"})
        if path == "/api/data":
            with app["lock"]:          # one collection at a time; reuse result for 20 s (dropped after a settings / close action)
                if time.time() - app["cache"][1] > 20:
                    app["cache"] = (json.dumps(collect(app["conf"], app["mk"]), ensure_ascii=False, allow_nan=False, default=str), time.time())
                body = app["cache"][0]
            tok = csrf_for(app["csrf_key"], app["auth"].sid(self.headers.get("Cookie")))   # per session, not in the shared cache
            body = '{"csrf":"' + tok + '",' + body[1:] if body.startswith("{") else body
            return self._send(200, body, "application/json; charset=utf-8")
        return self._send(404, "없는 페이지", "text/plain; charset=utf-8")

    def _json(self, code, obj):
        return self._send(code, json.dumps(obj, ensure_ascii=False), "application/json; charset=utf-8")

    def _api_post(self, path):
        """(2.3.0) POST /api/settings · /api/close · (2.5.0) /api/order: same Host + session gate as /api/data, JSON only, same-origin, CSRF token."""
        app = self.server.app
        if not app["auth"].ok(self.headers.get("Cookie")):
            return self._json(401, {"ok": False, "error": "login", "message": "로그인이 필요해요."})
        origin = self.headers.get("Origin")
        if origin == "null":
            return self._json(403, {"ok": False, "message": "다른 사이트에서 온 요청이라 막았어요."})
        if origin:
            oh = _hostname(urllib.parse.urlparse(origin).netloc)
            hh = _hostname(self.headers.get("Host"))
            # same host (port ignored), or the Origin host is already in allowed_hosts (Tailscale HTTPS
            # name when a proxy has rewritten Host to 127.0.0.1:8080)
            if oh != hh and oh not in _allowed_hosts(app["conf"]):
                return self._json(403, {"ok": False, "message": "다른 사이트에서 온 요청이라 막았어요."})
        if (self.headers.get("Content-Type") or "").split(";")[0].strip().lower() != "application/json":
            return self._json(415, {"ok": False, "message": "JSON 요청만 받아요."})
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = -1
        if not 0 < n <= 8192:
            return self._json(400, {"ok": False, "message": "요청 크기가 이상해요."})
        try:
            body = json.loads(self.rfile.read(n).decode("utf-8"))
            assert isinstance(body, dict)
        except Exception:
            return self._json(400, {"ok": False, "message": "JSON 형식이 이상해요."})
        want = csrf_for(app["csrf_key"], app["auth"].sid(self.headers.get("Cookie")))
        got = str(self.headers.get("X-CSRF-Token") or body.get("csrf") or "")
        if not got or not hmac.compare_digest(got, want):
            return self._json(403, {"ok": False, "message": "보안 토큰(CSRF)이 맞지 않아요. 페이지를 새로고침한 뒤 다시 해 주세요."})
        action = {"/api/settings": "settings", "/api/close": "close", "/api/order": "order"}[path]
        bot = str(body.get("bot") or "")[:10]
        if action == "order":
            try:
                detail = order_argv(app["conf"], body)[2]
            except ActionError as e:
                audit("order", bot, f"{str(body.get('pid') or '')[:40]} {str(body.get('action') or '')[:20]}", False, str(e))
                return self._json(e.code, {"ok": False, "message": str(e)})
            except Exception as e:
                return self._json(500, {"ok": False, "message": f"처리 중 오류: {type(e).__name__}"})
            if body.get("action") == "preview":      # read-only: no action lock, no audit line, cache kept
                try:
                    res = do_order(app["conf"], body)
                    return self._json(200 if res.get("ok") else 422, res)
                except ActionError as e:
                    return self._json(e.code, {"ok": False, "message": str(e)})
        else:
            detail = (json.dumps(body.get("fields") if isinstance(body.get("fields"), dict) else
                                 {k: v for k, v in body.items() if k not in ("bot", "csrf")}, ensure_ascii=False)[:300]
                      if action == "settings" else f"{body.get('pid') or body.get('coin') or ''}"[:60])
        if not app["act_lock"].acquire(blocking=False):
            return self._json(409, {"ok": False, "message": "다른 저장/종료 요청을 처리 중이에요. 잠시 뒤 다시 해 주세요."})
        try:
            if action == "settings":
                res = do_settings(app["conf"], body)
            elif action == "order":
                res = do_order(app["conf"], body, on_late=lambda ok, msg: audit("order(late)", bot, detail, ok, msg))
            else:
                res = do_close(app["conf"], body, on_late=lambda ok, msg: audit("close(late)", bot, detail, ok, msg))
            code = 200 if res.get("ok") else 502
        except ActionError as e:
            res, code = {"ok": False, "message": str(e)}, e.code
        except Exception as e:
            res, code = {"ok": False, "message": f"처리 중 오류: {type(e).__name__}: {redact(e)[:200]}"}, 500
        finally:
            app["act_lock"].release()
        audit(action, bot, detail, res.get("ok"), res.get("message", ""))
        with app["lock"]:
            app["cache"] = ("", 0.0)          # next /api/data shows the new settings / position state right away
        return self._json(code, res)

    def do_POST(self):
        app = self.server.app
        if not self._host_ok():
            return self._send(421, "잘못된 Host", "text/plain; charset=utf-8")
        path = urllib.parse.urlparse(self.path).path
        if path in ("/api/settings", "/api/close", "/api/order"):
            return self._api_post(path)
        if path != "/login":
            return self._send(404, "없는 주소예요", "text/plain; charset=utf-8")
        n = min(int(self.headers.get("Content-Length") or 0), 4096)
        pw = urllib.parse.parse_qs(self.rfile.read(n).decode(errors="replace")).get("pw", [""])[0]
        if not app["auth"].required:
            return self._send(303, "", extra={"Location": "/"})
        ip = self.client_address[0]
        if app["auth"].blocked(ip):
            return self._send(429, LOGIN_HTML.replace("%ERR%", "실패가 많아서 15분 동안 막았어요."))
        tok = app["auth"].login(ip, pw)
        if not tok:
            return self._send(401, LOGIN_HTML.replace("%ERR%", "비밀번호가 틀렸어요."))
        return self._send(303, "", extra={"Location": "/", "Set-Cookie":
                          f"bb_session={tok}; Max-Age={int(app['auth'].ttl)}; Path=/; HttpOnly; SameSite=Strict"})

def make_app(conf, mk=None):
    return {"conf": conf, "mk": mk or Market(conf), "auth": Auth(conf), "lock": threading.Lock(), "cache": ("", 0.0),
            "csrf_key": secrets.token_bytes(32), "act_lock": threading.Lock()}

class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True

def cmd_serve():
    conf = load_conf()
    if not is_local_bind(conf["bind"]) and not conf.get("password_hash"):
        sys.exit(f'bind 가 {conf["bind"]} (외부 공개) 인데 비밀번호가 없어요. 먼저 python3 botboard.py set-password 를 실행하세요.')
    app = make_app(conf)
    try:
        srv = Server((conf["bind"], int(conf["port"])), Handler)
    except OSError as e:
        sys.exit(f"포트 {conf['port']} 를 열 수 없어요 ({e}). 옛 봇보드 프로세스가 아직 떠 있을 수 있어요: "
                 "pkill -u $USER -f 'botboard.py serve' 후 ./setup.sh 를 다시 실행하세요.")
    srv.app = app
    mode = "외부 공개 + 비밀번호" if app["auth"].required else "이 서버 안에서만 (SSH 터널로 접속)"
    print(f"[{now_kst():%Y-%m-%d %H:%M:%S} KST] botboard {VERSION} 시작: http://{conf['bind']}:{conf['port']}  ({mode})", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass

def cmd_set_password():
    p1 = getpass.getpass("대시보드 비밀번호 (12자 이상, 화면에 안 보여요): ")
    if len(p1) < 12:
        sys.exit("12자 이상으로 해 주세요.")
    if getpass.getpass("한 번 더: ") != p1:
        sys.exit("두 번 입력한 값이 달라요.")
    path = os.path.join(HERE, "botboard.json")
    conf = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            conf = json.load(f)
    conf["password_hash"] = hash_password(p1)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(conf, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path); os.chmod(path, 0o600)
    print("저장 완료 (botboard.json 에는 해시만 저장돼요). 적용: systemctl --user restart botboard")

def cmd_selftest():
    import tempfile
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
    _selftest_controls()
    _selftest_order_mgmt()
    _selftest_pnl()
    _selftest_calendar()
    print("selftest OK (2.7.0 단타 총 한도 자동(1회×동시, 하루 한도 건수 유지, 직접 값 우선·상한 검사)·저장 시 보유금 확인(balance-json, 부족 422·조회 실패 503·줄이면 확인 없음)·보유금 표시, 2.6.0 단타 월간 달력(거래소 실현 손익 우선·일지 승률·KST 0시, 호버/탭 툴팁), 2.5.0 주문 관리(/api/order: 미리보기 읽기 전용·수정/취소 봇 CLI·pid/동작/가격 검사·감사 로그·캐시 무효화, 수정된 익절/손절 표시, 불일치 배지는 불일치·최근 확인일 때만), 2.4.0 이번 주 요약·경제 흐름 파일·기간별 손익(주간/월별/연간, 실제·가상 분리), 2.3.0 설정 저장(화이트리스트·비밀값 보존·원자적 쓰기·범위/한도 불일치 거부·단타 배율 거부)·종료(봇 CLI argv·셸 없음·시간 초과 시 중지 안 함·비밀값 가림)·CSRF/로그인/Host/Origin 검사·actions.log·캐시 무효화, 비밀번호 해시, 비밀값 제거·가림, 로그 파싱, 진입가·실현손익, 합계 곡선, 선물 모드·장부·펀딩, 계좌 자산 카드·오늘/7일/30일 손익·이체 제외, 단타F 자동주문 구분, 거래소 기준 손익(income 기록·봇별 귀속·중복 제거·거래별 수수료 전 손익), 2.2.1 일지↔거래소 불일치 표시, 2.2.2 스윙 포함, 2.2.3 가상 손익 제안별 금액)")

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
    g = globals(); saved_here = g["HERE"]
    class _Mk:
        errors = []
        def price_map(self, syms, futures=False): return {s_: 0.0293 for s_ in syms}
        def funding_map(self, syms): return {s_: 0.0001 for s_ in syms}
        def __getattr__(self, name): return lambda *a, **k: []
    srv = None
    try:
        with tempfile.TemporaryDirectory() as tmp:
            g["HERE"] = tmp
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
            st_, b_ = req("GET", "/healthz"); assert st_ == 200 and b_ == "ok 2.7.0-futures"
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
        g["HERE"] = saved_here
        if srv:
            srv.shutdown(); srv.server_close()

def _selftest_controls():
    """(2.3.0) settings write + close API: whitelist, secret-preserving atomic write, bounds/caps, CSRF/auth/Host/Origin, CLI argv."""
    import http.client
    g = globals(); saved_here = g["HERE"]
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
            g["HERE"] = tmp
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
        g["HERE"] = saved_here

def main():
    a = sys.argv[1:] or ["serve"]
    c = a[0]
    if c == "serve": cmd_serve()
    elif c == "set-password": cmd_set_password()
    elif c == "selftest": cmd_selftest()
    elif c == "snapshot":
        conf = load_conf(); print(json.dumps(collect(conf, Market(conf)), ensure_ascii=False, indent=1, default=str))
    else: print(__doc__)

if __name__ == "__main__":
    main()
