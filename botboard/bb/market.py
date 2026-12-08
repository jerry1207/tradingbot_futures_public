import csv, hashlib, hmac, http.server, io, json, os, re, secrets, socketserver, subprocess, sys, tempfile, threading, time
import urllib.error, urllib.parse, urllib.request
from datetime import datetime, timezone, timedelta
import bb.runtime as rt
from bb.runtime import KST, DAY_MS, VERSION
from bb.config import *
from bb.util import *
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
