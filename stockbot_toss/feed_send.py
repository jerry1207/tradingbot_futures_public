#!/usr/bin/env python3
"""외부 후보를 주식봇 피드로 보내요. 표준 라이브러리만.

비밀값은 환경변수 ST_FEED_URL, ST_FEED_SECRET (출력하지 않아요).
봇의 signal_source 가 feed 또는 both 일 때, 서명이 맞는 제안만 받아요.
금액·횟수·롱 전용 한도는 봇이 다시 걸러요. 이 스크립트는 주문을 내지 않아요.

  python3 feed_send.py proposal --market KR --symbol 005930 --reason "거래량 급증" [--entry 190000 --stop 180000 --tp 205000]
  python3 feed_send.py proposal ... --inbox ~/stockbot_toss/inbox     # URL 없이 파일로
  python3 feed_send.py none --note "오늘 후보 없음"
"""
import argparse, json, os, sys, time, urllib.request
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from feed import sign  # noqa: E402

KST = timezone(timedelta(hours=9))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("kind", choices=["proposal", "none"])
    ap.add_argument("--market", choices=["KR", "US"])
    ap.add_argument("--symbol")
    ap.add_argument("--reason", default="")
    ap.add_argument("--note", default="")
    ap.add_argument("--entry", type=float)
    ap.add_argument("--stop", type=float)
    ap.add_argument("--tp", type=float)
    ap.add_argument("--score", type=float, default=1.0)
    ap.add_argument("--valid-hours", type=float, default=12)
    ap.add_argument("--inbox", help="이 폴더에 envelope json 을 써요 (URL 전송 안 함)")
    ap.add_argument("--dry", action="store_true", help="전송 대신 envelope 을 출력")
    a = ap.parse_args()
    now = int(time.time())
    if a.kind == "proposal":
        if not a.market or not a.symbol:
            sys.exit("--market 과 --symbol 이 필요해요.")
        payload = {
            "v": 1, "type": "proposal", "market": a.market, "symbol": a.symbol.upper(),
            "side": "BUY", "score": a.score, "reason": a.reason[:300],
            "iat": now, "exp": now + int(a.valid_hours * 3600),
            "id": datetime.fromtimestamp(now, KST).strftime("%y%m%d%H%M") + "-" + a.symbol.upper(),
        }
        for k in ("entry", "stop", "tp"):
            v = getattr(a, k)
            if v is not None:
                payload[k] = v
    else:
        payload = {"v": 1, "type": "none", "iat": now, "exp": now + 3600, "note": a.note[:300]}
    secret = os.environ.get("ST_FEED_SECRET") or ("x" * 16 if a.dry or a.inbox else "")
    if not secret:
        sys.exit("ST_FEED_SECRET 이 없어요.")
    body = sign(payload, secret)
    if a.dry:
        print(body)
        return
    if a.inbox:
        os.makedirs(a.inbox, exist_ok=True)
        name = payload.get("id") or datetime.now(KST).strftime("%y%m%d%H%M%S")
        path = os.path.join(a.inbox, name + ".json")
        with open(path, "w", encoding="utf-8") as f:
            f.write(body)
        print("wrote", os.path.basename(path))
        return
    url = os.environ.get("ST_FEED_URL") or ""
    if not url.startswith("https://"):
        sys.exit("ST_FEED_URL 이 없어요.")
    req = urllib.request.Request(url, data=body.encode(), method="POST", headers={"User-Agent": "stockbot-feed/0.1"})
    with urllib.request.urlopen(req, timeout=20) as r:
        print("sent", payload.get("id") or payload.get("type"), r.status)


if __name__ == "__main__":
    main()
