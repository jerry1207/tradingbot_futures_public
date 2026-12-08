import csv, hashlib, hmac, http.server, io, json, os, re, secrets, socketserver, subprocess, sys, tempfile, threading, time
import urllib.error, urllib.parse, urllib.request
from datetime import datetime, timezone, timedelta
import bb.runtime as rt
from bb.runtime import KST, DAY_MS, VERSION
from bb.config import *
from bb.util import *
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

def _f(x, d=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return d

def _num_ok(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and x == x and x not in (float("inf"), float("-inf"))

class ActionError(Exception):
    def __init__(self, msg, code=400):
        super().__init__(msg); self.code = code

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

__all__ = [k for k in globals() if not k.startswith("__")]
