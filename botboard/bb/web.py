import csv, hashlib, hmac, http.server, io, json, os, re, secrets, socketserver, subprocess, sys, tempfile, threading, time
import urllib.error, urllib.parse, urllib.request
from datetime import datetime, timezone, timedelta
import bb.runtime as rt
from bb.runtime import KST, DAY_MS, VERSION
from bb.config import *
from bb.util import *
from bb.market import Market
from bb.collectors import *
from bb.calc import *
from bb.econ import *
from bb.actions import *
def collect(conf, mk):
    t0 = time.time()
    bots = []
    for kind in FUTURE_KINDS:
        d = os.path.expanduser(conf["bots"].get(kind) or {"s7f": "~/s7bot_futures", "scalpf": "~/scalpbot_futures"}[kind])
        try:
            b = read_s7f(mk, d) if kind == "s7f" else read_scalpf(mk, d)
        except Exception as e:
            b = {"kind": kind, "name": kind, "installed": True, "error": f"읽기 오류: {type(e).__name__}: {redact(e)[:200]}"}
        bots.append(b)
    archive = []
    if conf.get("show_spot_archive"):
        for kind in SPOT_KINDS:
            d = os.path.expanduser(conf["bots"].get(kind, f"~/{kind}bot"))
            if not os.path.isdir(d):
                continue
            try:
                b = read_scalp(mk, d) if kind == "scalp" else read_trend_bot(mk, kind, d)
            except Exception as e:
                b = {"kind": kind, "name": kind, "installed": True, "error": f"읽기 오류: {type(e).__name__}: {redact(e)[:200]}"}
            archive.append(b)
    s7 = next((b for b in bots if b.get("kind") == "s7f"), {})
    sc = next((b for b in bots if b.get("kind") == "scalpf"), {})
    s7_pnl = s7.get("pnl") or 0.0
    sc_real = sc.get("real_pnl") or 0.0
    sc_upnl = sc.get("upnl") or 0.0
    pnl = round(s7_pnl + sc_real, 2)
    fw = conf.get("futures_wallet_start")
    wallet = None
    if isinstance(fw, (int, float)) and fw > 0:
        wallet = {"start": round(fw, 2), "est": round(fw + s7_pnl + sc_real + sc_upnl, 2)}
    try:
        account = read_account(conf)
    except Exception as e:
        account = {"available": False, "error": f"읽기 오류: {type(e).__name__}: {redact(e)[:160]}"}
    try:
        income = read_income(conf, bots)
    except Exception as e:
        income = {"available": False, "error": f"읽기 오류: {type(e).__name__}: {redact(e)[:160]}"}
    rows = [r for b in bots for r in (b.get("_pnlrows") or [])]
    calendar = (income or {}).pop("calendar", None)
    if not calendar:
        try:
            calendar = scalpf_calendar([], None, [r for r in rows if r.get("bot") == "scalpf" and r.get("kind") == "real"])
        except Exception as e:
            calendar = {"source": "none", "days": {}, "error": f"읽기 오류: {type(e).__name__}: {redact(e)[:160]}"}
    try:
        weekly = weekly_summary(rows, bots, mk)
    except Exception as e:
        weekly = {"error": f"읽기 오류: {type(e).__name__}: {redact(e)[:160]}"}
    try:
        periods = pnl_periods(rows)
    except Exception as e:
        periods = {"error": f"읽기 오류: {type(e).__name__}: {redact(e)[:160]}"}
    try:
        econ = read_econ(conf)
    except Exception as e:
        econ = {"available": False, "note": f"읽기 오류: {type(e).__name__}"}
    try:
        live = ECON_FEED.get(bool(conf.get("econ_live")))
        events = live.pop("events", None) if isinstance(live, dict) else None
        econ["markets"] = live
        if events:
            econ["schedule"] = events
            econ["next"] = [e.get("line") if isinstance(e, dict) else str(e) for e in events][:ECON_MAX_LINES]
            econ["next_label"] = "이번 주 경제 일정 (자동)"
            econ["schedule_note"] = "미국 중요 지표 · 공개 달력에서 10분마다 갱신해요. 이미 지난 일정은 빼요."
    except Exception as e:
        econ["markets"] = {"available": False, "note": f"읽기 오류: {type(e).__name__}"}
    try:
        capital = read_capital(conf, account, bots)
    except Exception as e:
        capital = {"error": f"읽기 오류: {type(e).__name__}: {redact(e)[:160]}"}
    try:
        stock = read_stock(conf)
    except Exception as e:
        stock = {"connected": False, "note": f"읽기 오류: {type(e).__name__}", "limits": {"entries_per_day": 2, "test_krw": {"kr": 500000, "us": 300000}}}
    try:
        manual, aerr = read_allocation(conf)
        rate = None
        for it in ((econ.get("markets") or {}).get("items") or []):
            if it.get("k") == "usdkrw" and _num_ok(it.get("price")):
                rate = it["price"]
        coin_usd = account.get("equity") if account and account.get("available") else None
        allocation = allocation_view(manual, coin_usd, rate, load_toss_allocation(conf))
        allocation["error"] = aerr
    except Exception as e:
        allocation = {"error": f"읽기 오류: {type(e).__name__}: {redact(e)[:160]}"}
    for b in bots:
        b.pop("_coins", None); b.pop("_trades", None); b.pop("_strades", None); b.pop("_pnlrows", None)
    for t in (b_.get("trades") or [] for b_ in bots):
        for r in t:
            r.pop("_ms", None)
    return {"generated": now_kst().strftime("%Y-%m-%d %H:%M:%S"), "version": VERSION, "bots": bots, "archive": archive,
            "account": account, "income": income, "calendar": calendar, "weekly": weekly, "periods": periods, "econ": econ, "capital": capital,
            "stock": stock, "allocation": allocation,
            "combined": {"curve": futures_curve(bots), "pnl": pnl, "s7f_pnl": round(s7_pnl, 2), "scalpf_pnl": round(sc_real, 2),
                         "scalpf_upnl": round(sc_upnl, 2), "s7f_equity": s7.get("equity"), "s7f_start": s7.get("start_value"),
                         "funding": round((s7.get("funding_total") or 0) + (sc.get("funding_total") or 0), 4),
                         "fees": round((s7.get("fees_total") or 0) + (sc.get("fees_total") or 0), 4),
                         "wallet": wallet},
            "market_errors": list(mk.errors), "took_ms": int((time.time() - t0) * 1000)}

# ---------------------------------------------------------------- HTTP server
def load_conf():
    conf = json.loads(json.dumps(DEFAULT_CONF))
    p = os.path.join(rt.HERE, "botboard.json")
    if os.path.exists(p):
        with open(p, encoding="utf-8") as f:
            user = json.load(f)
        for k, v in user.items():
            if k == "bots" and isinstance(v, dict):
                conf["bots"].update(v)
            else:
                conf[k] = v
    if os.environ.get("BOTBOARD_BIND"):
        conf["bind"] = os.environ["BOTBOARD_BIND"]
    if os.environ.get("BOTBOARD_PORT"):
        conf["port"] = int(os.environ["BOTBOARD_PORT"])
    return conf

def asset(name):
    with open(os.path.join(rt.HERE, "static", name), "rb") as f:
        return f.read()

PWA_FILES = {"/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json; charset=utf-8"),
             "/sw.js": ("sw.js", "application/javascript; charset=utf-8"),
             "/icon-192.png": ("icon-192.png", "image/png"), "/icon-512.png": ("icon-512.png", "image/png"),
             "/icon-maskable-512.png": ("icon-maskable-512.png", "image/png"), "/apple-touch-icon.png": ("apple-touch-icon.png", "image/png")}

LOGIN_HTML = """<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>봇보드 로그인</title><link rel="stylesheet" href="/style.css"><link rel="manifest" href="/manifest.webmanifest">
<meta name="theme-color" content="#0d1117"></head><body class="login">
<form method="post" action="/login"><b>🔒 봇보드</b><div class="e">%ERR%</div><input type="password" name="pw" placeholder="비밀번호" autofocus autocomplete="current-password"><button>로그인</button></form></body></html>"""

class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "botboard"
    sys_version = ""
    def log_message(self, fmt, *a):
        pass   # no access log (keeps memory/disk low, no IPs written)

    def _send(self, code, body, ctype="text/html; charset=utf-8", extra=None):
        if isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; "
                         "connect-src 'self'; img-src 'self' data:; manifest-src 'self'; worker-src 'self'; form-action 'self'; "
                         "frame-ancestors 'none'; base-uri 'none'")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _host_ok(self):
        app = self.server.app
        host = (self.headers.get("Host") or "").lower()
        if not is_local_bind(app["conf"]["bind"]):
            return True     # public mode: password protects it
        return _hostname(host) in _allowed_hosts(app["conf"])    # blocks DNS-rebinding pages from reading the dashboard

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        app = self.server.app
        if not self._host_ok():
            return self._send(421, "잘못된 Host", "text/plain; charset=utf-8")
        path = urllib.parse.urlparse(self.path).path
        if path == "/healthz":
            return self._send(200, f"ok {VERSION}", "text/plain")
        if path == "/login":
            return self._send(200, LOGIN_HTML.replace("%ERR%", ""))
        if path in ("/app.js", "/format.js", "/cards.js", "/style.css"):
            return self._send(200, asset(path[1:]), "application/javascript; charset=utf-8" if path.endswith(".js") else "text/css; charset=utf-8")
        if path in PWA_FILES:              # (2.9.0) 홈 화면 앱(PWA): 정적 파일만, 로그인 없이 (실시간 데이터 없음)
            name, ctype = PWA_FILES[path]
            return self._send(200, asset(name), ctype)
        if not app["auth"].ok(self.headers.get("Cookie")):
            if path in ("/api/data", "/api/real_trades"):
                return self._send(401, '{"error":"login"}', "application/json")
            return self._send(303, "", extra={"Location": "/login"})
        if path == "/":
            return self._send(200, asset("index.html"))
        if path == "/logout":
            app["auth"].logout(self.headers.get("Cookie"))
            return self._send(303, "", extra={"Location": "/login", "Set-Cookie": "bb_session=; Max-Age=0; Path=/; HttpOnly; SameSite=Strict"})
        if path in ("/api/real_trades", "/api/real_trades.csv"):   # (2.9.0) 실전 체결 (로그인 필요, 읽기만)
            d = os.path.expanduser(app["conf"]["bots"].get("scalpf") or "~/scalpbot_futures")
            try:
                v, rows, fp = read_real_fills(d)
            except Exception as e:
                return self._json(500, {"ok": False, "message": f"읽기 오류: {type(e).__name__}"})
            if path == "/api/real_trades":
                return self._json(200, {"ok": True, "view": v, "rows": rows or []})
            if rows is None:
                return self._send(404, "real_trades.csv 가 아직 없어요", "text/plain; charset=utf-8")
            buf = io.StringIO(); keys = list(rows[0].keys()) if rows else ["pid"]
            w = csv.DictWriter(buf, fieldnames=keys, extrasaction="ignore"); w.writeheader()
            for r in rows:
                w.writerow({k: ("" if r.get(k) is None else r.get(k)) for k in keys})
            fn = f"real_trades_{now_kst():%Y%m%d_%H%M}.csv"
            return self._send(200, "\ufeff" + buf.getvalue(), "text/csv; charset=utf-8", {"Content-Disposition": f'attachment; filename="{fn}"'})
        if path == "/api/data":
            with app["lock"]:          # one collection at a time; reuse result for 20 s (dropped after a settings / close action)
                if time.time() - app["cache"][1] > 20:
                    app["cache"] = (json.dumps(collect(app["conf"], app["mk"]), ensure_ascii=False, allow_nan=False, default=str), time.time())
                body = app["cache"][0]
            tok = csrf_for(app["csrf_key"], app["auth"].sid(self.headers.get("Cookie")))   # per session, not in the shared cache
            body = '{"csrf":"' + tok + '",' + body[1:] if body.startswith("{") else body
            return self._send(200, body, "application/json; charset=utf-8")
        return self._send(404, "없는 페이지", "text/plain; charset=utf-8")

    def _json(self, code, obj):
        return self._send(code, json.dumps(obj, ensure_ascii=False), "application/json; charset=utf-8")

    def _api_post(self, path):
        """(2.3.0) POST /api/settings · /api/close · (2.5.0) /api/order: same Host + session gate as /api/data, JSON only, same-origin, CSRF token."""
        app = self.server.app
        if not app["auth"].ok(self.headers.get("Cookie")):
            return self._json(401, {"ok": False, "error": "login", "message": "로그인이 필요해요."})
        origin = self.headers.get("Origin")
        if origin == "null":
            return self._json(403, {"ok": False, "message": "다른 사이트에서 온 요청이라 막았어요."})
        if origin:
            oh = _hostname(urllib.parse.urlparse(origin).netloc)
            hh = _hostname(self.headers.get("Host"))
            # same host (port ignored), or the Origin host is already in allowed_hosts (Tailscale HTTPS
            # name when a proxy has rewritten Host to 127.0.0.1:8080)
            if oh != hh and oh not in _allowed_hosts(app["conf"]):
                return self._json(403, {"ok": False, "message": "다른 사이트에서 온 요청이라 막았어요."})
        if (self.headers.get("Content-Type") or "").split(";")[0].strip().lower() != "application/json":
            return self._json(415, {"ok": False, "message": "JSON 요청만 받아요."})
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = -1
        if not 0 < n <= 8192:
            return self._json(400, {"ok": False, "message": "요청 크기가 이상해요."})
        try:
            body = json.loads(self.rfile.read(n).decode("utf-8"))
            assert isinstance(body, dict)
        except Exception:
            return self._json(400, {"ok": False, "message": "JSON 형식이 이상해요."})
        want = csrf_for(app["csrf_key"], app["auth"].sid(self.headers.get("Cookie")))
        got = str(self.headers.get("X-CSRF-Token") or body.get("csrf") or "")
        if not got or not hmac.compare_digest(got, want):
            return self._json(403, {"ok": False, "message": "보안 토큰(CSRF)이 맞지 않아요. 페이지를 새로고침한 뒤 다시 해 주세요."})
        action = {"/api/settings": "settings", "/api/close": "close", "/api/order": "order", "/api/capital": "capital", "/api/allocation": "allocation"}[path]
        bot = str(body.get("bot") or "")[:10]
        if action == "capital":
            detail = json.dumps({k: v for k, v in body.items() if k in ("action", "date", "amount", "memo", "kind", "id", "start_capital")}, ensure_ascii=False)[:300]
        elif action == "allocation":
            detail = json.dumps({k: v for k, v in body.items() if k in ("realty_krw", "stock_krw", "usdkrw", "realty_label")}, ensure_ascii=False)[:300]
        elif action == "order":
            try:
                detail = order_argv(app["conf"], body)[2]
            except ActionError as e:
                audit("order", bot, f"{str(body.get('pid') or '')[:40]} {str(body.get('action') or '')[:20]}", False, str(e))
                return self._json(e.code, {"ok": False, "message": str(e)})
            except Exception as e:
                return self._json(500, {"ok": False, "message": f"처리 중 오류: {type(e).__name__}"})
            if body.get("action") == "preview":      # read-only: no action lock, no audit line, cache kept
                try:
                    res = do_order(app["conf"], body)
                    return self._json(200 if res.get("ok") else 422, res)
                except ActionError as e:
                    return self._json(e.code, {"ok": False, "message": str(e)})
        else:
            detail = (json.dumps(body.get("fields") if isinstance(body.get("fields"), dict) else
                                 {k: v for k, v in body.items() if k not in ("bot", "csrf")}, ensure_ascii=False)[:300]
                      if action == "settings" else f"{body.get('pid') or body.get('coin') or ''}"[:60])
        if not app["act_lock"].acquire(blocking=False):
            return self._json(409, {"ok": False, "message": "다른 저장/종료 요청을 처리 중이에요. 잠시 뒤 다시 해 주세요."})
        try:
            if action == "settings":
                res = do_settings(app["conf"], body)
            elif action == "capital":
                res = do_capital(app["conf"], body)
            elif action == "allocation":
                res = do_allocation(app["conf"], body)
            elif action == "order":
                res = do_order(app["conf"], body, on_late=lambda ok, msg: audit("order(late)", bot, detail, ok, msg))
            else:
                res = do_close(app["conf"], body, on_late=lambda ok, msg: audit("close(late)", bot, detail, ok, msg))
            code = 200 if res.get("ok") else 502
        except ActionError as e:
            res, code = {"ok": False, "message": str(e)}, e.code
        except Exception as e:
            res, code = {"ok": False, "message": f"처리 중 오류: {type(e).__name__}: {redact(e)[:200]}"}, 500
        finally:
            app["act_lock"].release()
        audit(action, bot, detail, res.get("ok"), res.get("message", ""))
        with app["lock"]:
            app["cache"] = ("", 0.0)          # next /api/data shows the new settings / position state right away
        return self._json(code, res)

    def do_POST(self):
        app = self.server.app
        if not self._host_ok():
            return self._send(421, "잘못된 Host", "text/plain; charset=utf-8")
        path = urllib.parse.urlparse(self.path).path
        if path in ("/api/settings", "/api/close", "/api/order", "/api/capital", "/api/allocation"):
            return self._api_post(path)
        if path != "/login":
            return self._send(404, "없는 주소예요", "text/plain; charset=utf-8")
        n = min(int(self.headers.get("Content-Length") or 0), 4096)
        pw = urllib.parse.parse_qs(self.rfile.read(n).decode(errors="replace")).get("pw", [""])[0]
        if not app["auth"].required:
            return self._send(303, "", extra={"Location": "/"})
        ip = self.client_address[0]
        if app["auth"].blocked(ip):
            return self._send(429, LOGIN_HTML.replace("%ERR%", "실패가 많아서 15분 동안 막았어요."))
        tok = app["auth"].login(ip, pw)
        if not tok:
            return self._send(401, LOGIN_HTML.replace("%ERR%", "비밀번호가 틀렸어요."))
        return self._send(303, "", extra={"Location": "/", "Set-Cookie":
                          f"bb_session={tok}; Max-Age={int(app['auth'].ttl)}; Path=/; HttpOnly; SameSite=Strict"})

def make_app(conf, mk=None):
    return {"conf": conf, "mk": mk or Market(conf), "auth": Auth(conf), "lock": threading.Lock(), "cache": ("", 0.0),
            "csrf_key": secrets.token_bytes(32), "act_lock": threading.Lock()}

class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True

def cmd_serve():
    conf = load_conf()
    if not is_local_bind(conf["bind"]) and not conf.get("password_hash"):
        sys.exit(f'bind 가 {conf["bind"]} (외부 공개) 인데 비밀번호가 없어요. 먼저 python3 botboard.py set-password 를 실행하세요.')
    app = make_app(conf)
    try:
        srv = Server((conf["bind"], int(conf["port"])), Handler)
    except OSError as e:
        sys.exit(f"포트 {conf['port']} 를 열 수 없어요 ({e}). 옛 봇보드 프로세스가 아직 떠 있을 수 있어요: "
                 "pkill -u $USER -f 'botboard.py serve' 후 ./setup.sh 를 다시 실행하세요.")
    srv.app = app
    mode = "외부 공개 + 비밀번호" if app["auth"].required else "이 서버 안에서만 (SSH 터널로 접속)"
    print(f"[{now_kst():%Y-%m-%d %H:%M:%S} KST] botboard {VERSION} 시작: http://{conf['bind']}:{conf['port']}  ({mode})", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass

def cmd_set_password():
    p1 = getpass.getpass("대시보드 비밀번호 (12자 이상, 화면에 안 보여요): ")
    if len(p1) < 12:
        sys.exit("12자 이상으로 해 주세요.")
    if getpass.getpass("한 번 더: ") != p1:
        sys.exit("두 번 입력한 값이 달라요.")
    path = os.path.join(rt.HERE, "botboard.json")
    conf = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            conf = json.load(f)
    conf["password_hash"] = hash_password(p1)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(conf, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path); os.chmod(path, 0o600)
    print("저장 완료 (botboard.json 에는 해시만 저장돼요). 적용: systemctl --user restart botboard")
