"""토스증권 Open API 클라이언트. 표준 라이브러리만.

스펙: https://openapi.tossinvest.com/openapi-docs/latest/openapi.json (이 코드를 쓸 때 1.2.32).
- 토큰은 클라이언트당 1개. 새로 발급하면 이전 토큰은 즉시 무효(401 token-revoked).
- 계좌·주문은 헤더 X-Tossinvest-Account.
- 429 면 Retry-After 만큼 기다리고 다시 시도.
- TossReadClient 는 POST /oauth2/token 외의 쓰기를 거절해요.
"""
import json, os, ssl, time, urllib.error, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone

from market_hours import KST

BASE = "https://openapi.tossinvest.com"
WS_URL = "wss://openapi-ws.tossinvest.com/ws/v1"

# 그룹별 초당 한도 (스펙 Rate Limits). 피크 시간은 더 낮춰요.
RATE = {
    "AUTH": 5, "ACCOUNT": 1, "ASSET": 5, "ORDER": 10, "ORDER_HISTORY": 5,
    "ORDER_INFO": 6, "CONDITIONAL_ORDER": 5, "CONDITIONAL_ORDER_HISTORY": 10,
    "MARKET_DATA": 15, "MARKET_DATA_CHART": 8, "MARKET_INFO": 3,
}
# 차트는 스펙상 20/s 이지만, 유니버스 스캔이 남용처럼 보이지 않게 8/s 로 스스로 낮춰요.
PATH_GROUP = [
    ("/oauth2/token", "AUTH"),
    ("/api/v1/accounts", "ACCOUNT"),
    ("/api/v1/holdings", "ASSET"),
    ("/api/v1/buying-power", "ORDER_INFO"),
    ("/api/v1/sellable-quantity", "ORDER_INFO"),
    ("/api/v1/commissions", "ORDER_INFO"),
    ("/api/v1/conditional-orders", "CONDITIONAL_ORDER"),
    ("/api/v1/orders", "ORDER"),
    ("/api/v1/candles", "MARKET_DATA_CHART"),
    ("/api/v1/prices", "MARKET_DATA"),
    ("/api/v1/exchange-rate", "MARKET_INFO"),
    ("/api/v1/market-calendar/", "MARKET_INFO"),
]


class TossError(RuntimeError):
    def __init__(self, status, code, message="", request_id="", data=None):
        self.status = status
        self.code = code or ""
        self.request_id = request_id or ""
        self.data = data
        super().__init__(f"HTTP {status} {self.code}".strip())


def _group(path):
    for prefix, name in PATH_GROUP:
        if path.startswith(prefix):
            if path.startswith("/api/v1/orders") and path.count("/") == 3:
                return "ORDER"  # POST create
            if "/conditional-orders" in path and path.rstrip("/").endswith("conditional-orders"):
                return "CONDITIONAL_ORDER"
            return name
    if "/orders" in path:
        return "ORDER_HISTORY" if path.endswith("/orders") or "/orders?" in path else "ORDER"
    return "MARKET_DATA"


def _group_for(method, path):
    if path.startswith("/api/v1/orders") and method == "GET":
        return "ORDER_HISTORY"
    if path.startswith("/api/v1/conditional-orders") and method == "GET":
        return "CONDITIONAL_ORDER_HISTORY"
    if path.startswith("/api/v1/orders"):
        return "ORDER"
    if path.startswith("/api/v1/conditional-orders"):
        return "CONDITIONAL_ORDER"
    return _group(path)


class _Limiter:
    def __init__(self, sleep, now):
        self.sleep = sleep
        self.now = now
        self.hits = {}

    def wait(self, group, now_kst=None):
        limit = RATE.get(group, 5)
        if group == "ORDER_INFO" and now_kst is not None:
            if now_kst.hour == 9 and now_kst.minute < 10:
                limit = min(limit, 3)
        hist = self.hits.setdefault(group, [])
        t = self.now()
        hist[:] = [x for x in hist if t - x < 1.0]
        if len(hist) >= limit:
            delay = 1.0 - (t - hist[0]) + 0.02
            if delay > 0:
                self.sleep(delay)
            t = self.now()
            hist[:] = [x for x in hist if t - x < 1.0]
        hist.append(self.now())


class TossReadClient:
    """읽기 전용. 주문 메서드가 없고, POST 는 토큰 발급만 허용해요."""

    def __init__(self, client_id, client_secret, transport=None, token_path=None,
                 sleep=time.sleep, now=time.monotonic, wall=None, account_seq=None):
        self.client_id = (client_id or "").strip()
        self.client_secret = (client_secret or "").strip()
        self.transport = transport
        self.token_path = token_path
        self.sleep = sleep
        self.now = now
        self.wall = wall or time.time
        self.account_seq = account_seq
        self._token = None
        self._token_exp = 0.0
        self.limiter = _Limiter(sleep, now)
        self.write_calls = 0  # 토큰 발급을 제외한 쓰기. 읽기 클라이언트에서는 항상 0.
        self.allow_orders = False
        self.calls = []

    def _clock_kst(self):
        return datetime.fromtimestamp(self.wall(), KST)

    def _http(self, method, url, headers, body, timeout=20):
        if self.transport:
            return self.transport(method, url, headers, body)
        data = body if isinstance(body, bytes) or body is None else body.encode()
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=ssl.create_default_context()) as r:
                return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read()
        except urllib.error.HTTPError as e:
            return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read()

    def _read_cache(self):
        if not self.token_path or not os.path.exists(self.token_path):
            return None
        try:
            with open(self.token_path, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    def _write_cache(self, token, exp_wall):
        if not self.token_path:
            return
        os.makedirs(os.path.dirname(self.token_path) or ".", exist_ok=True)
        payload = json.dumps({"access_token": token, "expires_at": exp_wall})
        fd = os.open(self.token_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(payload)
        os.chmod(self.token_path, 0o600)

    def _mint(self):
        if not self.client_id or not self.client_secret:
            raise TossError(0, "missing-client", "API 키가 없어요")
        self.limiter.wait("AUTH", self._clock_kst())
        form = urllib.parse.urlencode({
            "grant_type": "client_credentials",
            "client_id": self.client_id,
            "client_secret": self.client_secret,
        }).encode()
        status, headers, raw = self._http(
            "POST", BASE + "/oauth2/token",
            {"Content-Type": "application/x-www-form-urlencoded"}, form,
        )
        try:
            doc = json.loads(raw.decode() or "{}")
        except ValueError:
            doc = {}
        if status != 200 or "access_token" not in doc:
            err = doc.get("error")
            if isinstance(err, dict):
                raise TossError(status, err.get("code") or "", err.get("message") or "", err.get("requestId") or "")
            raise TossError(status, str(err or "token-failed"), str(doc.get("error_description") or "")[:200])
        ttl = int(doc.get("expires_in") or 3600)
        exp = self.wall() + ttl
        self._token = doc["access_token"]
        self._token_exp = exp
        self._write_cache(self._token, exp)
        return self._token

    def token(self):
        """유효한 토큰. 메모리 → 파일 캐시 → 신규 발급. 만료 2분 전이면 갱신."""
        if self._token and self.wall() < self._token_exp - 120:
            return self._token
        cached = self._read_cache()
        if cached and cached.get("access_token") and float(cached.get("expires_at") or 0) - 120 > self.wall():
            self._token = cached["access_token"]
            self._token_exp = float(cached["expires_at"])
            return self._token
        return self._mint()

    def invalidate(self):
        self._token = None
        self._token_exp = 0.0

    def _request(self, method, path, query=None, body=None, account=False, timeout=20):
        if method != "GET" and path != "/oauth2/token":
            if not self.allow_orders:
                raise TossError(0, "read-only", "읽기 전용 클라이언트는 주문을 보내지 않아요")
            self.write_calls += 1
        group = _group_for(method, path)
        retries = 0
        while True:
            self.limiter.wait(group, self._clock_kst())
            headers = {"Authorization": "Bearer " + self.token(), "Accept": "application/json"}
            if account:
                if self.account_seq is None:
                    raise TossError(400, "account-header-required")
                headers["X-Tossinvest-Account"] = str(self.account_seq)
            url = BASE + path
            if query:
                url += "?" + urllib.parse.urlencode({k: v for k, v in query.items() if v is not None})
            data = None
            if body is not None:
                data = json.dumps(body).encode()
                headers["Content-Type"] = "application/json"
            self.calls.append((method, path))
            status, hdrs, raw = self._http(method, url, headers, data, timeout=timeout)
            if status == 429 and retries < 3:
                retry = hdrs.get("retry-after") or "1"
                try:
                    delay = float(retry)
                except ValueError:
                    delay = 1.0
                self.sleep(max(0.0, delay))
                retries += 1
                continue
            if status == 401 and retries < 1:
                code = ""
                try:
                    code = json.loads(raw.decode() or "{}").get("error", {}).get("code", "")
                except (ValueError, AttributeError):
                    code = ""
                if code in ("expired-token", "token-revoked", "invalid-token", ""):
                    used = self._token
                    self.invalidate()
                    cached = self._read_cache()
                    # 다른 프로세스가 이미 새 토큰을 써 두었으면 그걸 쓰고, 아닐 때만 새로 발급.
                    if not (cached and cached.get("access_token") and cached.get("access_token") != used
                            and float(cached.get("expires_at") or 0) > self.wall() + 30):
                        self._mint()
                    retries += 1
                    continue
            if status >= 400:
                err = {}
                try:
                    err = json.loads(raw.decode() or "{}").get("error") or {}
                except ValueError:
                    err = {}
                if not isinstance(err, dict):
                    err = {"code": str(err)}
                raise TossError(status, err.get("code"), err.get("message") or "", err.get("requestId") or "", err.get("data"))
            try:
                doc = json.loads(raw.decode() or "{}")
            except ValueError:
                raise TossError(status, "bad-json")
            if isinstance(doc, dict) and "result" in doc:
                return doc["result"]
            return doc

    def ensure_account(self):
        if self.account_seq is not None:
            return self.account_seq
        accounts = self.accounts()
        for a in accounts:
            if a.get("accountType") in (None, "BROKERAGE"):
                self.account_seq = a.get("accountSeq")
                return self.account_seq
        if accounts:
            self.account_seq = accounts[0].get("accountSeq")
        return self.account_seq

    def accounts(self):
        return self._request("GET", "/api/v1/accounts") or []

    def holdings(self, symbol=None):
        self.ensure_account()
        return self._request("GET", "/api/v1/holdings", {"symbol": symbol} if symbol else None, account=True)

    def buying_power(self, currency):
        self.ensure_account()
        return self._request("GET", "/api/v1/buying-power", {"currency": currency}, account=True)

    def commissions(self):
        self.ensure_account()
        return self._request("GET", "/api/v1/commissions", account=True) or []

    def prices(self, symbols):
        if isinstance(symbols, (list, tuple)):
            symbols = ",".join(symbols)
        return self._request("GET", "/api/v1/prices", {"symbols": symbols}) or []

    def candles(self, symbol, interval="1d", count=120):
        return self._request("GET", "/api/v1/candles", {
            "symbol": symbol, "interval": interval, "count": count, "adjusted": "true",
        }) or []

    def exchange_rate(self, base="USD", quote="KRW"):
        return self._request("GET", "/api/v1/exchange-rate", {"baseCurrency": base, "quoteCurrency": quote})

    def market_calendar(self, market, day=None):
        q = {"date": day} if day else None
        return self._request("GET", f"/api/v1/market-calendar/{market}", q)

    def orders(self, status="OPEN", symbol=None, limit=100):
        self.ensure_account()
        out, cursor = [], None
        while True:
            q = {"status": status, "symbol": symbol, "limit": limit, "cursor": cursor}
            page = self._request("GET", "/api/v1/orders", q, account=True) or {}
            out.extend(page.get("orders") or [])
            if status == "OPEN" or not page.get("hasNext") or not page.get("nextCursor"):
                break
            cursor = page["nextCursor"]
            if len(out) > 1000:
                break
        return out

    def conditional_orders(self, status="OPEN", symbol=None):
        self.ensure_account()
        out, cursor = [], None
        while True:
            q = {"status": status, "symbol": symbol, "limit": 100, "cursor": cursor}
            page = self._request("GET", "/api/v1/conditional-orders", q, account=True) or {}
            out.extend(page.get("conditionalOrders") or [])
            if not page.get("hasNext") or not page.get("nextCursor"):
                break
            cursor = page["nextCursor"]
            if len(out) > 1000:
                break
        return out

    def sellable_quantity(self, symbol):
        self.ensure_account()
        return self._request("GET", "/api/v1/sellable-quantity", {"symbol": symbol}, account=True)


class TossTradingClient(TossReadClient):
    """주문·조건주문. clientOrderId 를 항상 넣어요. 1억 이상 확인 플래그는 자동으로 켜지 않아요."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.allow_orders = True

    def create_order(self, body):
        if not body.get("clientOrderId"):
            raise TossError(0, "missing-client-order-id")
        if body.get("confirmHighValueOrder"):
            raise TossError(0, "high-value-blocked", "1억 이상 확인 플래그는 자동으로 켜지 않아요")
        self.ensure_account()
        return self._request("POST", "/api/v1/orders", body=body, account=True)

    def cancel_order(self, order_id):
        self.ensure_account()
        return self._request("POST", f"/api/v1/orders/{urllib.parse.quote(str(order_id))}/cancel", body={}, account=True)

    def create_conditional(self, body):
        if not body.get("clientOrderId"):
            raise TossError(0, "missing-client-order-id")
        if body.get("confirmHighValueOrder"):
            raise TossError(0, "high-value-blocked")
        self.ensure_account()
        return self._request("POST", "/api/v1/conditional-orders", body=body, account=True)

    def cancel_conditional(self, conditional_order_id):
        self.ensure_account()
        cid = urllib.parse.quote(str(conditional_order_id))
        return self._request("DELETE", f"/api/v1/conditional-orders/{cid}", account=True)
