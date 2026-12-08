#!/usr/bin/env python3
"""토스증권 계좌를 읽기만 해요. 주문은 내지 않아요.

오늘 밤 키와 허용 IP 를 넣은 뒤 가장 먼저 실행하는 스크립트예요.

  python3 check_readonly.py

키 위치 (앞이 우선, 값은 화면에 안 나와요):
  환경변수 ST_CLIENT_ID / ST_CLIENT_SECRET  또는  TOSS_CLIENT_ID / TOSS_CLIENT_SECRET
  이 폴더의 .env
  이 폴더의 config.json (git 에 올리지 않음)

하는 일: 토큰 발급(또는 캐시 재사용) → 계좌 → 보유 → 매수가능(KRW·USD) → 수수료 → 삼성전자·SK하이닉스·AAPL·MSFT 현재가.
POST /oauth2/token 이외의 쓰기는 TossReadClient 가 거절해요.
"""
import json, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from toss_client import TossError, TossReadClient  # noqa: E402

DEFAULT_SYMBOLS = ["005930", "000660", "AAPL", "MSFT"]


def load_dotenv(path=None):
    path = path or os.path.join(HERE, ".env")
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def credentials():
    load_dotenv()
    cid = os.environ.get("ST_CLIENT_ID") or os.environ.get("TOSS_CLIENT_ID") or ""
    sec = os.environ.get("ST_CLIENT_SECRET") or os.environ.get("TOSS_CLIENT_SECRET") or ""
    account_seq = os.environ.get("ST_ACCOUNT_SEQ") or None
    cfg_path = os.path.join(HERE, "config.json")
    if os.path.exists(cfg_path):
        try:
            with open(cfg_path, encoding="utf-8") as f:
                cfg = json.load(f)
        except ValueError:
            cfg = {}
        cid = cid or str(cfg.get("client_id") or "")
        sec = sec or str(cfg.get("client_secret") or "")
        if account_seq is None and cfg.get("account_seq") not in (None, ""):
            account_seq = cfg.get("account_seq")
    if account_seq not in (None, ""):
        try:
            account_seq = int(account_seq)
        except (TypeError, ValueError):
            account_seq = None
    else:
        account_seq = None
    return cid.strip(), sec.strip(), account_seq


def mask_account(no):
    s = "".join(ch for ch in str(no or "") if ch.isalnum())
    if len(s) <= 4:
        return "****"
    return ("*" * (len(s) - 4)) + s[-4:]


def _money(obj, *keys):
    if obj is None:
        return "-"
    if not isinstance(obj, dict):
        return str(obj)
    for k in keys:
        if obj.get(k) not in (None, ""):
            return str(obj[k])
    return "-"


def format_report(accounts, holdings, buying, commissions, prices, write_calls, token_note):
    lines = ["토스증권 읽기 전용 점검 (주문 없음)", f"토큰: {token_note}"]
    lines.append(f"계좌: {len(accounts or [])}개")
    for a in accounts or []:
        lines.append(
            f"  - seq={a.get('accountSeq')} type={a.get('accountType')} 계좌번호={mask_account(a.get('accountNo'))}"
        )
    items = (holdings or {}).get("items") or []
    lines.append(f"보유: {len(items)}종목")
    for it in items:
        mv = _money(it.get("marketValue"), "amount")
        lines.append(
            f"  - {it.get('symbol')} {it.get('name')} {it.get('quantity')}주 "
            f"평가 {mv} {it.get('currency')} 현재가 {it.get('lastPrice')}"
        )
    lines.append("매수가능(현금, 미수 제외):")
    for cur, doc in buying.items():
        lines.append(f"  - {cur} {((doc or {}).get('cashBuyingPower'))}")
    lines.append("수수료(계좌에 적용 중인 비율):")
    for c in commissions or []:
        rate = c.get("commissionRate")
        try:
            pct = float(rate) * 100
            shown = f"{pct:.4f}%"
        except (TypeError, ValueError):
            shown = str(rate)
        lines.append(
            f"  - {c.get('marketCountry')} {shown} ({c.get('startDate') or '시작 없음'} ~ {c.get('endDate') or '무기한'})"
        )
    lines.append("시세:")
    for p in prices or []:
        lines.append(f"  - {p.get('symbol')} {p.get('lastPrice')} {p.get('currency')}")
    lines.append(f"쓰기 호출(토큰 발급 제외): {write_calls}")
    lines.append("이 스크립트는 주문·정정·취소·조건주문을 호출하지 않아요.")
    return "\n".join(lines)


def run(symbols=None, client=None):
    symbols = symbols or DEFAULT_SYMBOLS
    if client is None:
        cid, sec, account_seq = credentials()
        if not cid or not sec:
            print("API 키가 없어요. .env 또는 환경변수 ST_CLIENT_ID / ST_CLIENT_SECRET 을 넣어 주세요. 주문은 하지 않았어요.")
            return 2
        client = TossReadClient(
            cid, sec,
            token_path=os.path.join(HERE, "token_cache.json"),
            account_seq=account_seq,
        )
    if not isinstance(client, TossReadClient) or isinstance(client, tuple):
        print("읽기 전용 클라이언트가 아니에요.")
        return 2
    try:
        client.token()
        accounts = client.accounts()
        if client.account_seq is None and accounts:
            client.ensure_account()
        holdings = client.holdings() if client.account_seq is not None else {"items": []}
        buying = {}
        for cur in ("KRW", "USD"):
            if client.account_seq is None:
                break
            buying[cur] = client.buying_power(cur)
        commissions = client.commissions() if client.account_seq is not None else []
        prices = client.prices(symbols)
    except TossError as e:
        # 코드만. 응답 본문 원문은 키가 섞일 수 있어 그대로 찍지 않아요.
        print(f"조회 실패: {e} (requestId={e.request_id or '-'})")
        print("주문은 호출하지 않았어요.")
        return 1
    exp_left_h = max(0.0, (client._token_exp - client.wall()) / 3600.0)
    note = f"사용 가능, 만료까지 약 {exp_left_h:.1f}시간 (값은 표시 안 함)"
    print(format_report(accounts, holdings, buying, commissions, prices, client.write_calls, note))
    if client.write_calls:
        print("경고: 쓰기 호출이 기록됐어요. 이 스크립트는 그러면 안 돼요.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(run())
