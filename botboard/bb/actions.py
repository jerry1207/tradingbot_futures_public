import csv, hashlib, hmac, http.server, io, json, os, re, secrets, socketserver, subprocess, sys, tempfile, threading, time
import urllib.error, urllib.parse, urllib.request
from datetime import datetime, timezone, timedelta
import bb.runtime as rt
from bb.runtime import KST, DAY_MS, VERSION
from bb.config import *
from bb.util import *
from bb.collectors import *
from bb.calc import *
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

def bot_dir(conf, bot):
    if bot not in BOT_SCRIPT:
        raise ActionError("bot 은 s7f 또는 scalpf 만 돼요.")
    d = os.path.expanduser((conf.get("bots") or {}).get(bot) or {"s7f": "~/s7bot_futures", "scalpf": "~/scalpbot_futures"}[bot])
    if not os.path.isfile(os.path.join(d, BOT_SCRIPT[bot])):
        raise ActionError(f"{d} 에 {BOT_SCRIPT[bot]} 이 없어요.", 404)
    return d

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
        p = path or os.path.join(rt.HERE, "actions.log")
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

__all__ = [k for k in globals() if not k.startswith("__")]
