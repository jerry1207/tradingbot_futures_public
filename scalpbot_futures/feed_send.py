#!/usr/bin/env python3
"""Assistant side: publish one HMAC-signed proposal (or "none") to the scalpbot_futures feed (only needed when it uses its OWN feed; with set-feed --copy-spot use ~/scalpbot/feed_send.py). Standard library only.

Env (secrets, never printed): SCALPF_FEED_URL, SCALPF_FEED_SECRET
  python3 feed_send.py proposal --coin AVA --entry 0.368 --stop 0.349 --tp 0.400 --reason "..." [--chg24 28 --vol-x 3.6 --rsi1h 58] [--valid-hours 12]
  python3 feed_send.py proposal ... --auto     (03:00 run only) the bot orders it without the 롱 button (if auto_enabled)
  python3 feed_send.py none --note "후보 없음: ..."
Envelope posted as the message body:  {"p": "<payload JSON string>", "sig": hex(HMAC-SHA256(secret, p))}
Payload: {"v":1,"type":"proposal"|"none","id":"...","iat":unix,"exp":unix,"coin","entry","stop","tp","reason",...[,"auto":true]}
"""
import argparse, hashlib, hmac, json, os, sys, time, urllib.request, secrets
from datetime import datetime, timezone, timedelta

KST = timezone(timedelta(hours=9))
RUN_HOURS = (3, 9, 16, 21)   # must match the bot's run_hours (scalpbot_futures 1.2 default)

def next_slot(ts):
    t = datetime.fromtimestamp(ts, KST)
    for d in (0, 1, 2):
        for h in RUN_HOURS:
            s = (t + timedelta(days=d)).replace(hour=h, minute=0, second=0, microsecond=0)
            if s.timestamp() > ts + 3600:   # proposal made around a slot is valid until the following slot
                return int(s.timestamp())

def build(payload, secret):
    p = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return json.dumps({"p": p, "sig": hmac.new(secret.encode(), p.encode(), hashlib.sha256).hexdigest()}, ensure_ascii=False)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("type", choices=["proposal", "none"])
    ap.add_argument("--coin"); ap.add_argument("--entry", type=float); ap.add_argument("--stop", type=float)
    ap.add_argument("--tp", type=float); ap.add_argument("--reason", default=""); ap.add_argument("--note", default="")
    ap.add_argument("--chg24", type=float); ap.add_argument("--vol-x", type=float); ap.add_argument("--rsi1h", type=float)
    ap.add_argument("--valid-hours", type=float, default=0, help="default: until the next run (03/09/16/21 KST)")
    ap.add_argument("--auto", action="store_true", help="mark the proposal auto (signed): auto-ordered in the bot's auto run (03:00)")
    ap.add_argument("--dry", action="store_true", help="print the envelope instead of sending")
    a = ap.parse_args()
    url, secret = os.environ.get("SCALPF_FEED_URL", ""), os.environ.get("SCALPF_FEED_SECRET", "")
    if not a.dry and (not url.startswith("https://") or len(secret) < 32):
        sys.exit("SCALPF_FEED_URL / SCALPF_FEED_SECRET 환경변수가 없어요.")
    now = int(time.time())
    exp = now + int(a.valid_hours * 3600) if a.valid_hours else next_slot(now)
    exp = min(exp, now + 12 * 3600)
    pl = {"v": 1, "type": a.type, "iat": now, "exp": exp,
          "id": datetime.fromtimestamp(now, KST).strftime("%y%m%d%H%M") + "-" + (a.coin or "none").upper() + "-" + secrets.token_hex(3)}
    if a.type == "proposal":
        if not (a.coin and a.entry and a.stop and a.tp):
            sys.exit("--coin --entry --stop --tp 가 필요해요.")
        pl.update(coin=a.coin.upper(), entry=a.entry, stop=a.stop, tp=a.tp, reason=a.reason[:500])
        if a.auto:
            pl["auto"] = True
        for k, v in (("chg24", a.chg24), ("vol_x", a.vol_x), ("rsi1h", a.rsi1h)):
            if v is not None:
                pl[k] = v
    else:
        pl["note"] = a.note[:300]
    body = build(pl, secret or "x" * 32)
    if a.dry:
        print(body); return
    req = urllib.request.Request(url, data=body.encode(), method="POST", headers={"User-Agent": "scalp-feed/1.0", "Title": "scalp"})
    with urllib.request.urlopen(req, timeout=20) as r:
        print("sent", pl["id"], r.status, "(auto)" if pl.get("auto") else "")

if __name__ == "__main__":
    main()
