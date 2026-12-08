"""토스 계좌 잔고를 파일로만 남겨요. 봇보드는 이 파일만 읽어요.

토스 토큰은 클라이언트당 하나라, 봇보드가 따로 접속하면 이 봇의 토큰이 끊깁니다.
그래서 주식봇이 이미 가진 읽기 클라이언트로 조회하고, 비밀(키·토큰·계좌번호)은 파일에 넣지 않아요.

  realty = 리얼티인컴 (심볼 O, 미국) 평가금액의 원화
  stock  = 그 밖 전부 (다른 종목 + 원화 현금 + 달러 현금) 의 원화

달러는 조회한 환율(rate, 없으면 midRate)로 바꿉니다. 파일 권한은 600.
"""
import json, os, re, stat, tempfile, time
from datetime import datetime

from market_hours import KST

SNAPSHOT_NAME = "balance_snapshot.json"
DEFAULT_INTERVAL_SEC = 15 * 60
REALTY_SYMBOL = "O"
_SECRET_KEY = re.compile(r"(token|secret|password|account_?no|client_id|client_secret)", re.I)


class SnapshotError(RuntimeError):
    """조회는 됐지만 잔고를 파일로 남기면 안 되는 경우. 메시지에 응답 본문은 넣지 않아요."""


def is_realty(symbol, market=""):
    if str(symbol or "").strip().upper() != REALTY_SYMBOL:
        return False
    m = str(market or "").strip().upper()
    return m in ("", "US")


def _num(v):
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        if v != v or v in (float("inf"), float("-inf")):
            return None
        return float(v)
    try:
        x = float(str(v).strip())
    except (TypeError, ValueError):
        return None
    if x != x or x in (float("inf"), float("-inf")):
        return None
    return x


def _won(x):
    return int(round(float(x)))


def _clean(s, n=40):
    return re.sub(r"[\x00-\x1f\x7f]+", " ", str(s or "")).strip()[:n]


def _fx_rate(fx):
    fx = fx or {}
    for key in ("rate", "midRate"):
        x = _num(fx.get(key))
        if x and x > 0:
            return x, key
    return None, None


def _cash_amount(doc):
    if not isinstance(doc, dict):
        raise SnapshotError("현금 응답이 비어 있어요")
    x = _num(doc.get("cashBuyingPower"))
    if x is None or x < 0:
        raise SnapshotError("현금 금액을 읽지 못했어요")
    return x


def _items(holdings):
    if isinstance(holdings, list):
        return holdings
    if isinstance(holdings, dict):
        items = holdings.get("items")
        if isinstance(items, list):
            return items
    raise SnapshotError("보유 종목 응답이 이상해요")


def _one_holding(it):
    if not isinstance(it, dict):
        raise SnapshotError("보유 종목 한 줄이 이상해요")
    symbol = _clean(it.get("symbol"), 32)
    market = str(it.get("marketCountry") or it.get("market") or "").strip().upper()
    if market not in ("", "KR", "US"):
        market = ""
    currency = str(it.get("currency") or "").strip().upper()
    qty = _num(it.get("quantity"))
    mv = it.get("marketValue")
    if isinstance(mv, dict):
        val = _num(mv.get("amount"))
    else:
        val = _num(mv)
    if qty is None or val is None or qty < 0 or val < 0:
        raise SnapshotError("보유 수량이나 평가금액을 읽지 못했어요")
    if qty == 0 and val == 0:
        return None
    if currency not in ("KRW", "USD"):
        raise SnapshotError("보유 통화가 KRW·USD 가 아니에요")
    return {"symbol": symbol, "name": _clean(it.get("name")), "market": market,
            "currency": currency, "quantity": round(qty, 8), "valuation": round(val, 4)}


def split_krw(holdings, cash_krw, cash_usd, usdkrw):
    """(realty_krw, stock_krw). 달러 자산이 있는데 환율이 없으면 SnapshotError."""
    realty = 0
    stock = 0
    need_fx = abs(float(cash_usd or 0)) > 1e-8
    rows = []
    for h in holdings:
        if h["currency"] == "USD" and h["valuation"] > 0:
            need_fx = True
        rows.append(h)
    if need_fx and not (usdkrw and usdkrw > 0):
        raise SnapshotError("달러 자산이 있는데 환율이 없어요")

    def to_krw(amount, currency):
        if currency == "KRW":
            return _won(amount)
        return _won(float(amount) * float(usdkrw))

    for h in rows:
        krw = to_krw(h["valuation"], h["currency"])
        if is_realty(h["symbol"], h.get("market")):
            realty += krw
        else:
            stock += krw
    stock += to_krw(cash_krw or 0, "KRW")
    if cash_usd:
        stock += to_krw(cash_usd, "USD")
    return realty, stock


def build_snapshot(holdings_doc, cash_krw_doc, cash_usd_doc, fx_doc, now=None):
    """API 응답(result 객체)으로 스냅샷 dict. 계좌번호·토큰 칸은 복사하지 않아요."""
    now = time.time() if now is None else float(now)
    holdings = []
    for it in _items(holdings_doc):
        row = _one_holding(it)
        if row:
            holdings.append(row)
    if len(holdings) > 200:
        raise SnapshotError("보유 종목이 너무 많아요")
    cash_krw = _cash_amount(cash_krw_doc)
    cash_usd = _cash_amount(cash_usd_doc)
    usdkrw, fx_field = _fx_rate(fx_doc)
    realty, stock = split_krw(holdings, cash_krw, cash_usd, usdkrw)
    ts = datetime.fromtimestamp(now, KST).isoformat(timespec="seconds")
    return {
        "v": 1,
        "ts": ts,
        "ts_unix": round(now, 3),
        "usdkrw": round(usdkrw, 4) if usdkrw else None,
        "fx_field": fx_field,
        "cash": {"KRW": round(cash_krw, 4), "USD": round(cash_usd, 4)},
        "cash_kind": "cashBuyingPower",
        "holdings": holdings,
        "realty_symbol": REALTY_SYMBOL,
        "realty_krw": realty,
        "stock_krw": stock,
    }


def forbidden_keys(obj):
    found = []

    def walk(x):
        if isinstance(x, dict):
            for k, v in x.items():
                if _SECRET_KEY.search(str(k)):
                    found.append(str(k))
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)

    walk(obj)
    return found


def write_snapshot_file(path, doc):
    if forbidden_keys(doc):
        raise SnapshotError("스냅샷에 비밀 항목이 있어요")
    d = os.path.dirname(path) or "."
    os.makedirs(d, exist_ok=True)
    data = json.dumps(doc, ensure_ascii=False, indent=1) + "\n"
    fd, tmp = tempfile.mkstemp(prefix=".balance_snapshot.", suffix=".tmp", dir=d)
    try:
        os.chmod(tmp, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
        os.chmod(path, 0o600)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def write_from_client(client, path, now=None):
    """읽기 전용 메서드만 호출해요 (holdings, buying_power, exchange_rate)."""
    holdings = client.holdings()
    cash_krw = client.buying_power("KRW")
    cash_usd = client.buying_power("USD")
    fx = client.exchange_rate("USD", "KRW")
    doc = build_snapshot(holdings, cash_krw, cash_usd, fx, now=now)
    write_snapshot_file(path, doc)
    return {"ts": doc["ts"], "realty_krw": doc["realty_krw"], "stock_krw": doc["stock_krw"],
            "n": len(doc["holdings"]), "path": path}


def maybe_write(client, path, state, interval, now=None):
    """state['next'] 이전이면 아무것도 안 해요. 실패하면 5분(또는 interval) 뒤에 다시."""
    now = time.time() if now is None else float(now)
    state = state if isinstance(state, dict) else {}
    if client is None or float(state.get("next") or 0) > now:
        return None
    try:
        interval = float(interval)
    except (TypeError, ValueError):
        interval = DEFAULT_INTERVAL_SEC
    interval = min(86400.0, max(60.0, interval))
    try:
        info = write_from_client(client, path, now=now)
    except Exception:
        state["next"] = now + min(interval, 300.0)
        raise
    state["next"] = now + interval
    return info


def check_file(path):
    """파일만 읽어요. 토스에 접속하지 않고, 비밀 값은 출력하지 않아요."""
    if not path or not os.path.isfile(path):
        print("snapshot 없음")
        return 1
    mode = os.stat(path).st_mode & 0o777
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.loads(f.read(200_000))
        if not isinstance(doc, dict) or forbidden_keys(doc):
            print("snapshot 형식 이상")
            return 1
    except Exception as e:
        print(f"snapshot 읽기 실패 {type(e).__name__}")
        return 1
    print(
        f"snapshot ts={doc.get('ts')} realty_krw={doc.get('realty_krw')} "
        f"stock_krw={doc.get('stock_krw')} holdings={len(doc.get('holdings') or [])} mode={oct(mode)}"
    )
    return 0 if mode == 0o600 else 1


def run_selftest(check):
    """가짜 토스 응답으로 스냅샷을 쓰고, 권한·비밀·리얼티/그 외 나눔·재시도 간격을 확인해요."""
    import toss_client

    calls = []

    def transport(method, url, headers, body):
        path = url.split("?")[0].replace(toss_client.BASE, "")
        calls.append((method, path))
        if path == "/oauth2/token":
            return 200, {}, json.dumps({"access_token": "tok-test", "expires_in": 3600, "token_type": "Bearer"}).encode()
        if path.endswith("/holdings"):
            result = {"items": [
                {"symbol": "O", "name": "Realty Income", "marketCountry": "US", "currency": "USD",
                 "quantity": "86", "lastPrice": "58.14",
                 "marketValue": {"purchaseAmount": "4000", "amount": "5000", "amountAfterCost": "4990"}},
                {"symbol": "QYLD", "name": "Global X QYLD", "marketCountry": "US", "currency": "USD",
                 "quantity": "10", "marketValue": {"amount": "180.5"}},
                {"symbol": "EC", "name": "Ecopetrol", "marketCountry": "US", "currency": "USD",
                 "quantity": "4", "marketValue": {"amount": "20"}},
                {"symbol": "005930", "name": "삼성전자", "marketCountry": "KR", "currency": "KRW",
                 "quantity": "1", "marketValue": {"amount": "300000"}},
                {"symbol": "ORCL", "name": "Oracle", "marketCountry": "US", "currency": "USD",
                 "quantity": "0", "marketValue": {"amount": "0"}},
            ]}
            return 200, {}, json.dumps({"result": result}).encode()
        if path.endswith("/buying-power"):
            cur = "USD" if "currency=USD" in url else "KRW"
            amt = "0.5" if cur == "USD" else "1000"
            return 200, {}, json.dumps({"result": {"currency": cur, "cashBuyingPower": amt}}).encode()
        if path.endswith("/exchange-rate"):
            return 200, {}, json.dumps({"result": {"baseCurrency": "USD", "quoteCurrency": "KRW", "rate": "1400", "midRate": "1390"}}).encode()
        if path.endswith("/accounts"):
            return 200, {}, json.dumps({"result": [{"accountNo": "12345678901", "accountSeq": 1}]}).encode()
        return 200, {}, json.dumps({"result": {}}).encode()

    td = tempfile.mkdtemp()
    path = os.path.join(td, SNAPSHOT_NAME)
    client = toss_client.TossReadClient("id", "secret", transport=transport, account_seq=1,
                                         token_path=os.path.join(td, "token_cache.json"))
    info = write_from_client(client, path, now=1_700_000_000)
    text = open(path, encoding="utf-8").read()
    doc = json.loads(text)
    # 5000*1400 + 그 외: 180.5*1400=252700, 20*1400=28000, 300000, 현금 1000 + 0.5*1400=700
    check("snapshot realty", info["realty_krw"] == 7_000_000 and doc["realty_krw"] == 7_000_000)
    check("snapshot stock", info["stock_krw"] == 252_700 + 28_000 + 300_000 + 1_000 + 700)
    check("snapshot drops zero qty", all(h["symbol"] != "ORCL" for h in doc["holdings"]))
    check("snapshot holdings fields", set(doc["holdings"][0]) <= {"symbol", "name", "market", "currency", "quantity", "valuation"})
    check("snapshot mode 600", stat.S_IMODE(os.stat(path).st_mode) == 0o600)
    leaked = ("tok-test", "12345678901", "accountNo", "access_token", "client_secret", "client_id")
    check("snapshot no secret", not any(s in text for s in leaked))
    check("snapshot read only", client.write_calls == 0 and all(m == "GET" or p == "/oauth2/token" for m, p in calls)
          and not any(p.endswith("/orders") for _, p in calls))
    check("check file line", check_file(path) == 0)

    # 환율이 없으면 달러 평가를 0으로 만들지 않고, 기존 파일을 그대로 둬요.
    def no_fx(method, url, headers, body):
        path_ = url.split("?")[0].replace(toss_client.BASE, "")
        if path_ == "/oauth2/token":
            return 200, {}, json.dumps({"access_token": "tok-test", "expires_in": 3600}).encode()
        if path_.endswith("/holdings"):
            return 200, {}, json.dumps({"result": {"items": [
                {"symbol": "O", "currency": "USD", "quantity": "1", "marketValue": {"amount": "10"}, "marketCountry": "US"}]}}).encode()
        if path_.endswith("/buying-power"):
            return 200, {}, json.dumps({"result": {"cashBuyingPower": "0"}}).encode()
        if path_.endswith("/exchange-rate"):
            return 200, {}, json.dumps({"result": {"rate": None, "midRate": None}}).encode()
        return 200, {}, json.dumps({"result": {}}).encode()

    client2 = toss_client.TossReadClient("id", "secret", transport=no_fx, account_seq=1)
    before = open(path, encoding="utf-8").read()
    failed = False
    try:
        write_from_client(client2, path, now=1_700_000_100)
    except SnapshotError:
        failed = True
    check("fx missing keeps file", failed and open(path, encoding="utf-8").read() == before)

    # 15분 간격. 시작 직후 한 번, 그 안에서는 다시 조회하지 않아요.
    class Fake:
        def __init__(self):
            self.n = 0
            self.write_calls = 0

        def holdings(self):
            self.n += 1
            return {"items": [{"symbol": "O", "name": "Realty Income", "marketCountry": "US", "currency": "USD",
                               "quantity": "86", "marketValue": {"amount": "5000"}}]}

        def buying_power(self, cur):
            self.n += 1
            return {"cashBuyingPower": "0"}

        def exchange_rate(self, base="USD", quote="KRW"):
            self.n += 1
            return {"rate": "1400"}

    fake = Fake()
    path2 = os.path.join(td, "again.json")
    state = {"next": 0}
    first = maybe_write(fake, path2, state, DEFAULT_INTERVAL_SEC, now=1_000_000)
    n1 = fake.n
    second = maybe_write(fake, path2, state, DEFAULT_INTERVAL_SEC, now=1_000_000 + 60)
    check("interval writes once", first and first["realty_krw"] == 7_000_000 and second is None and fake.n == n1)
    check("interval next", state["next"] == 1_000_000 + DEFAULT_INTERVAL_SEC)
    check("default interval 15m", DEFAULT_INTERVAL_SEC == 900)
