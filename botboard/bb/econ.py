import csv, hashlib, hmac, http.server, io, json, os, re, secrets, socketserver, subprocess, sys, tempfile, threading, time
import urllib.error, urllib.parse, urllib.request
from datetime import datetime, timezone, timedelta
import bb.runtime as rt
from bb.runtime import KST, DAY_MS, VERSION
from bb.config import *
from bb.util import *
def read_econ(conf, now=None):
    """Read-only weekly economy notes (botboard/weekly_econ.json, updated by a git push + update.sh). Plain text only:
    strings are length-capped and rendered escaped on the page; anything malformed -> available False."""
    path = os.path.expanduser(conf.get("weekly_econ") or os.path.join(rt.HERE, "weekly_econ.json"))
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
    out["age_days"] = int((int(now.timestamp() * 1000) - up) // DAY_MS) if up else None
    return out


# ---------------------------------------------------------------- (2.8.0) 경제 흐름: 실시간 지표 자동 갱신 (무료·키 없음)
# 문장(lines/next)은 weekly_econ.json 에 사람이/에이전트가 써서 git push 해야 바뀐다 (그래서 11/15 이후 멈춰 있었음).
# 숫자 지표는 서버가 직접 받는다: Yahoo Finance 공개 차트 주소(비공식, 키 없음) -> 실패한 항목만 Binance(금=PAXG, BTC)·open.er-api(원/달러)로 보충.
# 백그라운드 스레드가 10분마다 갱신하고, 화면 요청은 절대 기다리지 않는다. 전부 실패해도 나머지 화면은 그대로.
ECON_SYMS = (("kospi", "코스피", "^KS11", "idx"), ("kosdaq", "코스닥", "^KQ11", "idx"), ("sp500", "S&P 500", "^GSPC", "idx"),
             ("nasdaq", "나스닥", "^IXIC", "idx"), ("dow", "다우", "^DJI", "idx"), ("us10y", "미 10년물 금리", "^TNX", "yield"),
             ("usdkrw", "원/달러", "KRW=X", "fx"), ("wti", "WTI 유가", "CL=F", "usd"), ("gold", "금(선물)", "GC=F", "usd"),
             ("vix", "VIX", "^VIX", "idx"))
ECON_TTL = 600
ECON_STALE_MIN = 90                 # 이보다 오래된 값은 '오래됨' 표시
# rt.ECON_NET_ENABLED starts True in runtime.py. selftest sets it False. Do not assign it here
# (that would turn the network back on in the middle of the suite).

def _num_ok(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and x == x and x not in (float("inf"), float("-inf"))

def parse_yahoo_chart(js):
    """Yahoo v8 chart JSON -> (price, prev_close, market_time_ms) or None. Pure (tested offline)."""
    try:
        res = js["chart"]["result"][0]
        meta = res.get("meta") or {}
        price = meta.get("regularMarketPrice")
        closes = [c for c in (((res.get("indicators") or {}).get("quote") or [{}])[0].get("close") or []) if _num_ok(c)]
        if not _num_ok(price) and closes:
            price = closes[-1]
        if not _num_ok(price) or price <= 0:
            return None
        prev = None
        chg = meta.get("regularMarketChangePercent")
        if _num_ok(chg) and chg > -100:
            prev = price / (1 + chg / 100.0)
        elif len(closes) >= 2:
            prev = closes[-2] if abs(closes[-1] - price) <= abs(price) * 0.02 else closes[-1]
        elif _num_ok(meta.get("chartPreviousClose")):
            prev = meta["chartPreviousClose"]
        mt = meta.get("regularMarketTime")
        return float(price), (float(prev) if _num_ok(prev) and prev > 0 else None), (int(mt) * 1000 if _num_ok(mt) else None)
    except (KeyError, IndexError, TypeError, AttributeError, ValueError):
        return None

def _http_json(url, timeout=6):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 botboard/" + VERSION, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read(400_000).decode("utf-8", "replace"))

def fetch_econ_live(http=_http_json):
    """-> list of {k, name, kind, price, pct, t} for the symbols that could be read. http is injectable for tests."""
    out, missing = {}, []
    for k, name, sym, kind in ECON_SYMS:
        try:
            r = parse_yahoo_chart(http("https://query1.finance.yahoo.com/v8/finance/chart/" + urllib.parse.quote(sym, safe="") + "?range=5d&interval=1d"))
        except Exception:
            r = None
        if r:
            price, prev, mt = r
            out[k] = {"k": k, "name": name, "kind": kind, "price": round(price, 4), "pct": round((price / prev - 1) * 100, 2) if prev else None, "t": mt, "src": "yahoo"}
        else:
            missing.append(k)
    for key, code in (("kospi", "KOSPI"), ("kosdaq", "KOSDAQ")):
        if key not in missing:
            continue
        try:
            j = http("https://polling.finance.naver.com/api/realtime?query=SERVICE_INDEX:" + code)
            row = (((j.get("result") or {}).get("areas") or [{}])[0].get("datas") or [{}])[0]
            px = float(row["nv"]) / 100.0
            pct = float(row["cr"]) if row.get("cr") not in (None, "") else None
            if px > 0:
                name = "코스피" if key == "kospi" else "코스닥"
                out[key] = {"k": key, "name": name, "kind": "idx", "price": round(px, 2), "pct": round(pct, 2) if pct is not None else None, "t": None, "src": "naver"}
                missing.remove(key)
        except Exception:
            pass
    if "gold" in missing:        # PAXG = 금 1온스 토큰 (바이낸스 공개 시세) -> 금 현물 근사
        try:
            j = http("https://api.binance.com/api/v3/ticker/24hr?symbol=PAXGUSDT")
            out["gold"] = {"k": "gold", "name": "금(PAXG 근사)", "kind": "usd", "price": round(float(j["lastPrice"]), 2), "pct": round(float(j["priceChangePercent"]), 2), "t": None, "src": "binance"}
        except Exception:
            pass
    if "usdkrw" in missing:
        try:
            j = http("https://open.er-api.com/v6/latest/USD")
            out["usdkrw"] = {"k": "usdkrw", "name": "원/달러", "kind": "fx", "price": round(float(j["rates"]["KRW"]), 2), "pct": None, "t": None, "src": "er-api"}
        except Exception:
            pass
    try:
        j = http("https://api.binance.com/api/v3/ticker/24hr?symbol=BTCUSDT")
        out["btc"] = {"k": "btc", "name": "비트코인(USDT)", "kind": "usd", "price": round(float(j["lastPrice"]), 2), "pct": round(float(j["priceChangePercent"]), 2), "t": None, "src": "binance"}
    except Exception:
        pass
    order = [x[0] for x in ECON_SYMS] + ["btc"]
    return [out[k] for k in order if k in out]

# Forex Factory's public weekly JSON. No key. The hand-written weekly_econ.json "next" line does not
# move unless someone edits the file, so a past event (e.g. the November jobs report) stayed on screen.
CAL_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
CAL_KO = {
    "Federal Funds Rate": "미 기준금리", "FOMC Statement": "FOMC 성명", "FOMC Press Conference": "FOMC 기자회견",
    "FOMC Economic Projections": "FOMC 경제전망", "CPI m/m": "미국 CPI 전월비", "CPI y/y": "미국 CPI 전년비",
    "Core CPI m/m": "미국 근원 CPI 전월비", "Core CPI y/y": "미국 근원 CPI 전년비",
    "Non-Farm Employment Change": "미국 비농업고용", "Unemployment Rate": "미국 실업률",
    "PPI m/m": "미국 PPI 전월비", "Retail Sales m/m": "미국 소매판매", "GDP q/q": "미국 GDP",
    "ISM Manufacturing PMI": "ISM 제조업", "ISM Services PMI": "ISM 서비스업",
    "Unemployment Claims": "미국 신규 실업수당", "ADP Non-Farm Employment Change": "ADP 고용",
    "Core PCE Price Index m/m": "근원 PCE", "Fed Chair Powell Speaks": "파월 의장 발언",
}
_WD = "월화수목금토일"

def parse_econ_calendar(events, now=None, limit=8):
    """USD high-impact events that have not already passed, as short Korean lines in KST. Pure."""
    now = now or now_kst()
    if not isinstance(events, list):
        return []
    cutoff = now.timestamp() * 1000 - 2 * 3_600_000
    out = []
    for e in events:
        if not isinstance(e, dict) or e.get("country") != "USD" or e.get("impact") != "High":
            continue
        try:
            dt = datetime.fromisoformat(str(e.get("date")))
        except (TypeError, ValueError):
            continue
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        ms = int(dt.timestamp() * 1000)
        if ms < cutoff:
            continue
        title = CAL_KO.get(str(e.get("title") or ""), str(e.get("title") or "일정"))
        kdt = dt.astimezone(KST)
        fc, pv = str(e.get("forecast") or "").strip(), str(e.get("previous") or "").strip()
        extra = (f" · 예상 {fc or '-'} / 이전 {pv or '-'}") if (fc or pv) else ""
        line = f"{kdt.month}/{kdt.day}({_WD[kdt.weekday()]}) {kdt:%H:%M} {title}{extra}"
        out.append({"t": ms, "title": title[:40], "line": line[:ECON_MAX_CHARS]})
    out.sort(key=lambda x: (x["t"], x["title"]))
    seen, uniq = set(), []
    for x in out:
        k = (x["t"], x["title"])
        if k in seen:
            continue
        seen.add(k); uniq.append(x)
        if len(uniq) >= limit:
            break
    return uniq

def fetch_econ_calendar(http=_http_json, now=None):
    try:
        raw = http(CAL_URL)
    except Exception:
        return []
    return parse_econ_calendar(raw, now)

def fetch_econ_bundle(http=_http_json):
    return {"items": fetch_econ_live(http), "events": fetch_econ_calendar(http)}

class EconFeed:
    """Cache + one background refresher. get() never blocks and never raises."""
    def __init__(self, fetch=None, ttl=ECON_TTL):
        self.fetch = fetch or fetch_econ_bundle; self.ttl = ttl
        self.lock = threading.Lock(); self.items = []; self.events = []; self.at = 0.0; self.busy = False; self.last_error = ""; self.tries = 0; self._next = 0.0

    def _run(self):
        try:
            raw = self.fetch()
            events = None
            if isinstance(raw, dict) and "items" in raw:
                items = raw.get("items") or []
                events = raw.get("events") if isinstance(raw.get("events"), list) else []
            else:
                items = raw if isinstance(raw, list) else []
            with self.lock:
                if items:
                    self.items = items; self.at = time.time(); self.last_error = ""
                elif events is None:
                    self.last_error = "시세를 하나도 못 받았어요 (서버에서 외부 접속이 막혔을 수 있어요)"
                else:
                    self.last_error = self.last_error or "시세를 하나도 못 받았어요 (서버에서 외부 접속이 막혔을 수 있어요)"
                if events is not None:
                    self.events = events
        except Exception as e:
            with self.lock:
                self.last_error = f"{type(e).__name__}"
        finally:
            with self.lock:
                self.busy = False; self.tries += 1; self._next = time.time()

    def refresh(self, wait=False):
        with self.lock:
            if self.busy:
                return
            self.busy = True
        th = threading.Thread(target=self._run, daemon=True)
        th.start()
        if wait:
            th.join(30)

    def get(self, enabled=True):
        if not enabled or not rt.ECON_NET_ENABLED:
            return {"available": False, "disabled": True}
        now = time.time()
        with self.lock:
            due = now - max(self.at, self._next) > (self.ttl if self.items else 60)
            items, at, err, busy = list(self.items), self.at, self.last_error, self.busy
            events = list(self.events)
        if due and not busy:
            self.refresh()
        extra = {"events": events} if events else {}
        if not items:
            out = {"available": False, "note": err or "시세를 불러오는 중이에요 (처음 한두 분)."}
            out.update(extra)
            return out
        age = round((now - at) / 60, 1)
        out = {"available": True, "items": items, "asof": kst(int(at * 1000)), "age_min": age, "stale": age > ECON_STALE_MIN,
               "error": err or None, "note": "무료 공개 시세(Yahoo Finance·Binance) · 지연·오차가 있을 수 있어요 · 10분마다 갱신"}
        out.update(extra)
        return out

ECON_FEED = EconFeed()
