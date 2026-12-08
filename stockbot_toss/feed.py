"""외부 후보 피드. 단타봇 feed_send 와 같이 HMAC 서명한 JSON 만 받아요.

실행 한도(금액, 롱만, 횟수)는 시그널이 못 이기고 execution 이 다시 걸러요.
"""
import hashlib, hmac, json, os, time, urllib.request


def canonical(payload):
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def sign(payload, secret):
    p = canonical(payload)
    sig = hmac.new(secret.encode(), p.encode(), hashlib.sha256).hexdigest()
    return json.dumps({"p": p, "sig": sig}, ensure_ascii=False)


def verify(raw, secret):
    """envelope(문자열 또는 dict) → payload. 서명이 틀리면 None."""
    if not secret:
        return None
    try:
        env = json.loads(raw) if isinstance(raw, str) else raw
        p = env.get("p")
        sig = env.get("sig") or ""
        if not isinstance(p, str):
            return None
        expect = hmac.new(secret.encode(), p.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expect, str(sig)):
            return None
        return json.loads(p)
    except (ValueError, TypeError, AttributeError):
        return None


def load_inbox(directory, secret, now=None):
    """inbox/*.json 을 읽고, 통과한 payload 목록을 돌려요. 파일은 지우지 않아요(호출자가 처리)."""
    now = now if now is not None else time.time()
    out = []
    if not directory or not os.path.isdir(directory):
        return out
    for name in sorted(os.listdir(directory)):
        if not name.endswith(".json"):
            continue
        path = os.path.join(directory, name)
        try:
            with open(path, encoding="utf-8") as f:
                raw = f.read()
        except OSError:
            continue
        payload = verify(raw, secret)
        if payload is None:
            out.append({"_file": path, "_error": "bad-signature"})
            continue
        payload["_file"] = path
        out.append(payload)
    return out


def poll_url(url, secret, timeout=15):
    """피드 URL 한 번. ntfy 형식({"message": envelope})과 envelope 본문을 둘 다 받아요."""
    if not url or not secret:
        return []
    req = urllib.request.Request(url, headers={"User-Agent": "stockbot-toss/0.1"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read().decode()
    try:
        doc = json.loads(raw)
    except ValueError:
        return []
    messages = []
    if isinstance(doc, dict) and "message" in doc:
        messages.append(doc["message"])
    elif isinstance(doc, list):
        for item in doc:
            if isinstance(item, dict) and "message" in item:
                messages.append(item["message"])
            else:
                messages.append(item)
    else:
        messages.append(doc)
    out = []
    for msg in messages:
        payload = verify(msg if isinstance(msg, str) else json.dumps(msg), secret)
        if payload is None and isinstance(msg, dict) and "p" in msg:
            payload = verify(msg, secret)
        if payload:
            out.append(payload)
    return out
