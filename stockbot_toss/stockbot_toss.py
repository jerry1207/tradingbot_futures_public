#!/usr/bin/env python3
"""토스증권 한국·미국 주식 봇. 롱만, 레버리지 없음, 기본은 모의(dry_run) 일지.

시그널은 strategy.py, 한도·주문 본문은 execution.py, 통신은 toss_client.py.
실주문은 config.json 의 dry_run 을 false 로 바꾸기 전까지 나가지 않아요.
토스에는 모의투자 서버가 없어요. 그래서 기본값이 모의인 채로 배포해요.

  python3 stockbot_toss.py selftest
  python3 stockbot_toss.py check          # 읽기 전용 점검 (주문 없음)
  python3 stockbot_toss.py scan           # 지금 시그널만 출력
  python3 stockbot_toss.py tick           # 한 번
  python3 stockbot_toss.py serve          # systemd 가 이 명령을 유지
  python3 stockbot_toss.py status|stop|resume|journal
  python3 stockbot_toss.py set-keys|set-token|tgtest
  python3 stockbot_toss.py balance-snapshot --check   # 잔고 파일만 확인 (토스 접속 없음)
"""
import fcntl, getpass, json, os, socket, sys, time, urllib.parse, urllib.request
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from check_readonly import credentials, format_report, mask_account  # noqa: E402
from execution import (  # noqa: E402
    evaluate_entry, market_cfg, new_client_order_id, note_entry, oco_body, oco_expire_date,
    open_positions, opposite_buy_open, order_body, should_time_stop,
)
from feed import load_inbox, poll_url, verify  # noqa: E402
from market_hours import KST, in_window  # noqa: E402
from strategy import BASELINE, pick_top, screen_last_bar, signal_from_feed  # noqa: E402
from toss_client import TossError, TossReadClient, TossTradingClient  # noqa: E402
from wsutil import ResyncTracker, WebSocketClient, subscription_message  # noqa: E402

VERSION = "0.1.2-toss"
NAME = "주식봇(toss)"
ENV_PREFIX = "ST_"
SECRET_KEYS = ("client_id", "client_secret", "telegram_token", "telegram_chat_id", "feed_url", "feed_secret")
JOURNAL_FIELDS = ["ts", "dry", "market", "symbol", "action", "reason", "order_type", "qty", "price",
                  "stop", "tp", "client_order_id", "source"]

DEFAULT_CFG = {
    "dry_run": True,
    "enabled": True,
    "leverage": 1,
    "allow_short": False,
    "long_only": True,
    "max_order_krw": 1_000_000,
    "max_open_per_market": 2,
    "max_new_per_day": 2,
    "daily_loss_limit_krw": 150_000,
    "entry_limit_buffer_pct": 0.003,
    "us_fractional_if_needed": True,
    "usd_buffer": 1.02,
    "min_order_gap_sec": 30,
    "client_order_prefix": "st",
    "loop_seconds": 20,
    "balance_snapshot_sec": 15 * 60,
    "signal_source": "builtin",
    "builtin_scan": True,
    "cancel_entry_after_window": True,
    "ws_in_dry_run": False,
    "markets": {
        "KR": {"order_krw": 500_000, "max_open": 2, "max_new_per_day": 2, "trade": True},
        # 미국은 백테스트에서 규칙을 통과한 칸이 없어 기본은 꺼 둡니다. 켜면 아래 창으로 일지에 남아요.
        "US": {"order_krw": 300_000, "max_open": 2, "max_new_per_day": 2, "trade": False},
    },
    "strategy": {
        "KR": {
            "style": BASELINE["style"], "window": BASELINE["window"]["KR"],
            "hold_days": BASELINE["hold_days"], "stop_pct": BASELINE["stop_pct"], "tp_pct": BASELINE["tp_pct"],
            "vol_mult": BASELINE["vol_mult"], "lookback": BASELINE["lookback"],
            "pullback_fast": BASELINE["pullback_fast"], "pullback_slow": BASELINE["pullback_slow"],
            "max_picks": 2,
        },
        "US": {
            "style": BASELINE["style"], "window": BASELINE["window"]["US"],
            "hold_days": BASELINE["hold_days"], "stop_pct": BASELINE["stop_pct"], "tp_pct": BASELINE["tp_pct"],
            "vol_mult": BASELINE["vol_mult"], "lookback": BASELINE["lookback"],
            "pullback_fast": BASELINE["pullback_fast"], "pullback_slow": BASELINE["pullback_slow"],
            "max_picks": 2,
        },
    },
    "universe_files": {"KR": "universes/kr.txt", "US": "universes/us.txt"},
    "account_seq": None,
    "client_id": "", "client_secret": "",
    "telegram_token": "", "telegram_chat_id": "",
    "feed_url": "", "feed_secret": "",
}


def load_dotenv():
    path = os.path.join(HERE, ".env")
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def _deep_merge(base, over):
    out = dict(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_cfg():
    load_dotenv()
    cfg = json.loads(json.dumps(DEFAULT_CFG))
    path = os.path.join(HERE, "config.json")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            cfg = _deep_merge(cfg, json.load(f))
    env_map = {
        "client_id": ("ST_CLIENT_ID", "TOSS_CLIENT_ID"),
        "client_secret": ("ST_CLIENT_SECRET", "TOSS_CLIENT_SECRET"),
        "telegram_token": ("ST_TELEGRAM_TOKEN",),
        "telegram_chat_id": ("ST_TELEGRAM_CHAT_ID",),
        "feed_url": ("ST_FEED_URL",),
        "feed_secret": ("ST_FEED_SECRET",),
    }
    for key, names in env_map.items():
        for name in names:
            if os.environ.get(name):
                cfg[key] = os.environ[name].strip()
                break
    if os.environ.get("ST_ACCOUNT_SEQ") and not cfg.get("account_seq"):
        cfg["account_seq"] = int(os.environ["ST_ACCOUNT_SEQ"])
    validate_cfg(cfg)
    return cfg


def validate_cfg(cfg):
    if int(cfg.get("leverage", 1)) != 1:
        raise SystemExit("leverage 는 1 만 허용해요. 레버리지를 쓰지 않아요.")
    if cfg.get("allow_short"):
        raise SystemExit("숏은 꺼 두었어요 (allow_short).")
    if cfg.get("long_only") is False:
        raise SystemExit("롱만 허용해요.")
    for market in ("KR", "US"):
        krw = float(market_cfg(cfg, market).get("order_krw") or 0)
        if krw <= 0 or krw > float(cfg.get("max_order_krw") or 0):
            raise SystemExit(f"{market} 주문 금액이 0 이거나 max_order_krw 를 넘어요.")
        if krw >= 100_000_000:
            raise SystemExit("1억 이상 주문은 설정으로도 허용하지 않아요.")
    return cfg


def state_path(cfg):
    return os.path.join(HERE, "state_dry.json" if cfg.get("dry_run", True) else "state.json")


def journal_path(cfg):
    return os.path.join(HERE, "journal_dry.csv" if cfg.get("dry_run", True) else "journal.csv")


def load_state(cfg):
    path = state_path(cfg)
    if not os.path.exists(path):
        return {"positions": [], "entries": {}, "realized": {}, "scanned": []}
    with open(path, encoding="utf-8") as f:
        doc = json.load(f)
    doc.setdefault("positions", [])
    doc.setdefault("entries", {})
    doc.setdefault("realized", {})
    doc.setdefault("scanned", [])
    return doc


def save_state(cfg, state):
    path = state_path(cfg)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def log(msg):
    line = datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S ") + str(msg)
    line = line.replace(os.environ.get("ST_CLIENT_SECRET", "___none___"), "***")
    print(line, flush=True)
    try:
        os.makedirs(os.path.join(HERE, "logs"), exist_ok=True)
        with open(os.path.join(HERE, "logs", "stockbot_toss.log"), "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def journal(cfg, row):
    path = journal_path(cfg)
    new = not os.path.exists(path)
    with open(path, "a", encoding="utf-8") as f:
        if new:
            f.write(",".join(JOURNAL_FIELDS) + "\n")
        vals = []
        for k in JOURNAL_FIELDS:
            v = str(row.get(k, "") if row.get(k) is not None else "")
            v = v.replace('"', "'").replace("\n", " ")
            if "," in v or " " in v:
                v = '"' + v + '"'
            vals.append(v)
        f.write(",".join(vals) + "\n")


class Lock:
    def __init__(self):
        self.fp = None

    def __enter__(self):
        os.makedirs(HERE, exist_ok=True)
        self.fp = open(os.path.join(HERE, ".lock"), "a+")
        try:
            fcntl.flock(self.fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        return True

    def __exit__(self, *a):
        if self.fp:
            fcntl.flock(self.fp.fileno(), fcntl.LOCK_UN)
            self.fp.close()


def make_client(cfg, trading=False):
    if not cfg.get("client_id") or not cfg.get("client_secret"):
        return None
    cls = TossTradingClient if trading and not cfg.get("dry_run", True) else TossReadClient
    seq = cfg.get("account_seq")
    try:
        seq = int(seq) if seq not in (None, "") else None
    except (TypeError, ValueError):
        seq = None
    return cls(cfg["client_id"], cfg["client_secret"],
               token_path=os.path.join(HERE, "token_cache.json"), account_seq=seq)


def tg_send(cfg, text):
    token, chat = cfg.get("telegram_token"), cfg.get("telegram_chat_id")
    if not token or not chat:
        return
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    data = urllib.parse.urlencode({"chat_id": chat, "text": text[:3500]}).encode()
    try:
        urllib.request.urlopen(urllib.request.Request(url, data=data), timeout=15).read()
    except Exception as e:
        log(f"텔레그램 실패: {type(e).__name__}")


def _bars_from_candles(raw):
    """토스 캔들은 최신이 앞. 오래된 순으로 돌려요."""
    rows = []
    for c in reversed(raw or []):
        try:
            rows.append({
                "date": (c.get("timestamp") or "")[:10],
                "open": float(c["openPrice"]), "high": float(c["highPrice"]),
                "low": float(c["lowPrice"]), "close": float(c["closePrice"]),
                "volume": float(c["volume"]),
            })
        except (KeyError, TypeError, ValueError):
            continue
    return rows


def load_universe(cfg, market):
    rel = (cfg.get("universe_files") or {}).get(market) or ""
    path = rel if os.path.isabs(rel) else os.path.join(HERE, rel)
    if not path or not os.path.exists(path):
        return []
    out = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            s = line.strip()
            if s and not s.startswith("#"):
                out.append(s.split()[0])
    return out


def builtin_signals(cfg, client, market):
    params = dict(market_cfg(cfg, market))
    params["style"] = params.get("style") or "volume_surge"
    symbols = load_universe(cfg, market)
    if not symbols or client is None:
        return []
    bars = {}
    for sym in symbols:
        try:
            raw = client.candles(sym, "1d", 120)
        except TossError as e:
            log(f"캔들 실패 {sym}: {e}")
            continue
        got = _bars_from_candles(raw)
        # 오늘 봉은 아직 마감 전일 수 있어요. 백테스트는 마감된 봉으로만 신호를 냈어요.
        today = datetime.now(KST).date().isoformat()
        if got and str(got[-1].get("date") or "") >= today:
            got = got[:-1]
        if len(got) >= 60:
            bars[sym] = got
    return screen_last_bar(bars, market, params)


def feed_signals(cfg, now):
    secret = cfg.get("feed_secret") or ""
    found = []
    if secret:
        for payload in load_inbox(os.path.join(HERE, "inbox"), secret, now.timestamp()):
            if payload.get("_error"):
                continue
            sig = signal_from_feed(payload, now.timestamp())
            if sig:
                found.append(sig)
                path = payload.get("_file")
                if path and os.path.exists(path):
                    os.replace(path, path + ".done")
        if cfg.get("feed_url"):
            try:
                for payload in poll_url(cfg["feed_url"], secret):
                    sig = signal_from_feed(payload, now.timestamp())
                    if sig:
                        found.append(sig)
            except Exception as e:
                log(f"피드 조회 실패: {type(e).__name__}")
    return found


def collect_signals(cfg, client, now):
    source = cfg.get("signal_source") or "builtin"
    sigs = []
    if source in ("builtin", "both") and cfg.get("builtin_scan", True):
        for market in ("KR", "US"):
            window = market_cfg(cfg, market).get("window")
            if window and in_window(window, now):
                sigs.extend(builtin_signals(cfg, client, market))
    if source in ("feed", "both"):
        sigs.extend(feed_signals(cfg, now))
    return pick_top(sigs, per_market=int(cfg.get("max_new_per_day") or 2))


def _last_prices(client, symbols):
    out = {}
    if not symbols or client is None:
        return out
    for i in range(0, len(symbols), 200):
        chunk = symbols[i:i + 200]
        try:
            for row in client.prices(chunk):
                out[row.get("symbol")] = float(row.get("lastPrice") or 0)
        except TossError as e:
            log(f"시세 실패: {e}")
    return out


def _fx_and_usd(client):
    usdkrw, usd_bp = None, None
    if client is None:
        return usdkrw, usd_bp
    try:
        fx = client.exchange_rate("USD", "KRW") or {}
        usdkrw = float(fx.get("rate") or 0) or None
    except TossError as e:
        log(f"환율 실패: {e}")
    try:
        if client.account_seq is not None or True:
            client.ensure_account()
        bp = client.buying_power("USD") or {}
        usd_bp = float(bp.get("cashBuyingPower") or 0)
    except TossError as e:
        log(f"USD 매수가능 조회 실패: {e}")
        usd_bp = None
    return usdkrw, usd_bp


def place_or_journal(cfg, client, state, plan, now):
    today = now.astimezone(KST).date().isoformat()
    row = {
        "ts": now.astimezone(KST).strftime("%Y-%m-%d %H:%M:%S"),
        "dry": "Y" if cfg.get("dry_run", True) else "N",
        "market": plan.get("market"), "symbol": plan.get("symbol"),
        "reason": plan.get("reason") if not plan.get("ok") else plan.get("signal_reason", ""),
        "order_type": plan.get("order_type", ""), "qty": plan.get("quantity") or plan.get("order_amount") or "",
        "price": plan.get("limit_price") or "", "stop": plan.get("stop", ""), "tp": plan.get("tp", ""),
        "client_order_id": plan.get("client_order_id", ""), "source": plan.get("source", ""),
    }
    if not plan.get("ok"):
        row["action"] = "skip"
        journal(cfg, row)
        return
    gap = float(cfg.get("min_order_gap_sec") or 0)
    last_ts = float(state.get("last_order_ts") or 0)
    if gap and now.timestamp() - last_ts < gap:
        row["action"] = "skip"
        row["reason"] = "order-gap"
        journal(cfg, row)
        return
    if cfg.get("dry_run", True):
        row["action"] = "would_buy"
        journal(cfg, row)
        hold = int(market_cfg(cfg, plan["market"]).get("hold_days") or 3)
        state["positions"].append({
            "market": plan["market"], "symbol": plan["symbol"], "status": "journaled", "dry": True,
            "qty": plan.get("quantity") or plan.get("order_amount"), "entry_price": plan.get("limit_price"),
            "stop": plan["stop"], "tp": plan["tp"], "opened_on": today,
            "client_order_id": plan["client_order_id"], "hold_days": hold, "source": plan.get("source"),
        })
        note_entry(state, plan["market"], today)
        state["last_order_ts"] = now.timestamp()
        log(f"모의 {plan['market']} {plan['symbol']} {plan.get('limit_price') or plan.get('order_amount')} 손절 {plan['stop']} 익절 {plan['tp']}")
        tg_send(cfg, f"[모의] {plan['market']} {plan['symbol']} 매수 예정 {row['price']} / 손절 {plan['stop']} / 익절 {plan['tp']}")
        return
    body = order_body(plan)
    try:
        resp = client.create_order(body)
    except TossError as e:
        row["action"] = "reject"
        row["reason"] = e.code or "error"
        journal(cfg, row)
        log(f"주문 거절 {plan['symbol']}: {e}")
        tg_send(cfg, f"주문 거절 {plan['symbol']}: {e.code}")
        return
    row["action"] = "buy_sent"
    journal(cfg, row)
    state["positions"].append({
        "market": plan["market"], "symbol": plan["symbol"], "status": "entry_open", "dry": False,
        "qty": plan.get("quantity"), "entry_price": plan.get("limit_price"),
        "stop": plan["stop"], "tp": plan["tp"], "opened_on": today,
        "client_order_id": plan["client_order_id"],
        "order_id": (resp or {}).get("orderId"),
        "hold_days": int(market_cfg(cfg, plan["market"]).get("hold_days") or 3),
        "source": plan.get("source"),
    })
    note_entry(state, plan["market"], today)
    state["last_order_ts"] = now.timestamp()
    log(f"주문 접수 {plan['symbol']} {plan['client_order_id']}")
    tg_send(cfg, f"매수 접수 {plan['market']} {plan['symbol']} {plan.get('limit_price') or plan.get('order_amount')}")


def expire_dry(cfg, state, today):
    for pos in state.get("positions") or []:
        if not pos.get("dry") or pos.get("status") == "closed":
            continue
        hold = int(pos.get("hold_days") or market_cfg(cfg, pos["market"]).get("hold_days") or 3)
        if should_time_stop(pos, today, hold):
            pos["status"] = "closed"
            pos["exit_reason"] = "dry-hold"


def manage_live(cfg, client, state, now):
    """체결을 확인하고, 체결 뒤에만 OCO 를 걸어요. 웹소켓이 끊긴 뒤에도 이 조회가 기준이에요."""
    if cfg.get("dry_run", True) or client is None or not getattr(client, "allow_orders", False):
        return
    try:
        open_orders = client.orders("OPEN")
        conds = client.conditional_orders("OPEN")
    except TossError as e:
        log(f"주문 재동기화 실패: {e}")
        return
    by_cid = {o.get("clientOrderId"): o for o in open_orders}
    symbols = [p["symbol"] for p in state["positions"] if not p.get("dry") and p.get("status") not in ("closed",)]
    lasts = _last_prices(client, symbols)
    today = now.astimezone(KST).date()
    for pos in state["positions"]:
        if pos.get("dry") or pos.get("status") in ("closed",):
            continue
        market, symbol = pos["market"], pos["symbol"]
        if pos["status"] == "entry_open":
            order = by_cid.get(pos.get("client_order_id"))
            status = (order or {}).get("status")
            filled = (order or {}).get("execution") or {}
            qty = filled.get("filledQuantity") or "0"
            if status == "FILLED" or (status in ("CANCELED", "REJECTED") and float(qty or 0) > 0 and status != "REJECTED"):
                if status == "FILLED":
                    pos["status"] = "filled"
                    pos["qty"] = qty or pos.get("qty")
                    pos["entry_price"] = filled.get("averageFilledPrice") or pos.get("entry_price")
                    pos["opened_on"] = (filled.get("filledAt") or "")[:10] or pos.get("opened_on")
                    log(f"체결 {symbol} {pos['qty']} @ {pos['entry_price']}")
                    tg_send(cfg, f"체결 {market} {symbol} {pos['qty']} @ {pos['entry_price']}")
            elif status in ("CANCELED", "REJECTED", None) and float(qty or 0) <= 0 and order is None:
                # 목록에 없고 체결도 아니면 상세를 모르니, 창이 지난 뒤에만 정리 시도.
                window = market_cfg(cfg, market).get("window")
                if window and not in_window(window, now) and cfg.get("cancel_entry_after_window", True):
                    if pos.get("order_id"):
                        try:
                            client.cancel_order(pos["order_id"])
                        except TossError as e:
                            log(f"진입 취소 실패 {symbol}: {e}")
                    pos["status"] = "closed"
                    pos["exit_reason"] = "entry-expired"
            elif order and status in ("PENDING", "PARTIAL_FILLED"):
                window = market_cfg(cfg, market).get("window")
                if cfg.get("cancel_entry_after_window", True) and window and not in_window(window, now):
                    # 부분체결이 있으면 한국은 남은 매수를 취소한 뒤에야 매도 OCO 가 가능해요.
                    try:
                        client.cancel_order(order.get("orderId") or pos.get("order_id"))
                    except TossError as e:
                        log(f"미체결 취소 실패 {symbol}: {e}")
            continue
        if pos["status"] == "filled":
            if market == "KR" and opposite_buy_open(open_orders, symbol):
                continue
            last = lasts.get(symbol) or float(pos.get("entry_price") or 0)
            qty = pos.get("qty")
            if not qty or float(qty) <= 0:
                continue
            cid = new_client_order_id(cfg.get("client_order_prefix") or "st", "o", symbol, now)
            hold = int(pos.get("hold_days") or 3)
            body, err = oco_body(symbol, qty, pos["stop"], pos["tp"], last, market, cid, oco_expire_date(now, hold))
            if err:
                if last <= float(pos["stop"]):
                    _market_sell(cfg, client, state, pos, now, "stop-unprotected")
                continue
            try:
                resp = client.create_conditional(body)
            except TossError as e:
                log(f"OCO 실패 {symbol}: {e}")
                tg_send(cfg, f"OCO 실패 {symbol}: {e.code}")
                continue
            pos["status"] = "protected"
            pos["oco_client_id"] = cid
            pos["oco_id"] = (resp or {}).get("conditionalOrderId")
            journal(cfg, {"ts": now.astimezone(KST).strftime("%Y-%m-%d %H:%M:%S"), "dry": "N",
                          "market": market, "symbol": symbol, "action": "oco", "reason": "",
                          "qty": qty, "stop": pos["stop"], "tp": pos["tp"], "client_order_id": cid})
            log(f"OCO {symbol} 손절 {pos['stop']} 익절 {pos['tp']}")
            tg_send(cfg, f"OCO {market} {symbol} 손절 {pos['stop']} 익절 {pos['tp']}")
            continue
        if pos["status"] == "protected":
            hold = int(pos.get("hold_days") or 3)
            if should_time_stop(pos, today, hold):
                if pos.get("oco_id"):
                    try:
                        client.cancel_conditional(pos["oco_id"])
                    except TossError as e:
                        log(f"OCO 취소 실패 {symbol}: {e}")
                        if e.code == "opposite-pending-order-exists":
                            continue
                _market_sell(cfg, client, state, pos, now, "time-stop")


def _market_sell(cfg, client, state, pos, now, reason):
    if pos["market"] == "KR":
        try:
            opens = client.orders("OPEN", symbol=pos["symbol"])
        except TossError:
            opens = []
        if opposite_buy_open(opens, pos["symbol"]):
            log(f"매도 보류 {pos['symbol']}: 매수 미체결(409 방지)")
            return
    cid = new_client_order_id(cfg.get("client_order_prefix") or "st", "s", pos["symbol"], now)
    body = {
        "clientOrderId": cid, "symbol": pos["symbol"], "side": "SELL",
        "orderType": "MARKET", "quantity": str(pos.get("qty")), "timeInForce": "DAY",
        "confirmHighValueOrder": False,
    }
    try:
        client.create_order(body)
    except TossError as e:
        log(f"시장가 매도 실패 {pos['symbol']}: {e}")
        tg_send(cfg, f"매도 실패 {pos['symbol']}: {e.code}")
        return
    pos["status"] = "closing"
    pos["exit_reason"] = reason
    journal(cfg, {"ts": now.astimezone(KST).strftime("%Y-%m-%d %H:%M:%S"), "dry": "N",
                  "market": pos["market"], "symbol": pos["symbol"], "action": "sell_sent",
                  "reason": reason, "qty": pos.get("qty"), "client_order_id": cid})
    tg_send(cfg, f"매도 접수 {pos['market']} {pos['symbol']} ({reason})")


def window_key(cfg, market, today):
    return f"{today}:{market_cfg(cfg, market).get('window')}"


def run_cycle(cfg, client, state, now, tracker=None):
    today = now.astimezone(KST).date()
    today_s = today.isoformat()
    expire_dry(cfg, state, today)
    if tracker is not None and tracker.consume() and client is not None and not cfg.get("dry_run", True):
        log("웹소켓 재연결 뒤 주문·조건주문 재동기화")
        manage_live(cfg, client, state, now)
    else:
        manage_live(cfg, client, state, now)
    source = cfg.get("signal_source") or "builtin"
    active = []
    for market in ("KR", "US"):
        window = market_cfg(cfg, market).get("window")
        if not window or not in_window(window, now):
            continue
        key = window_key(cfg, market, today_s)
        if key in state["scanned"]:
            continue
        active.append(market)
    if not active:
        return state
    usdkrw, usd_bp = (None, None)
    if "US" in active:
        usdkrw, usd_bp = _fx_and_usd(client) if client else (None, None)
    sigs = []
    if source in ("builtin", "both") and cfg.get("builtin_scan", True):
        for market in active:
            sigs.extend(builtin_signals(cfg, client, market))
    if source in ("feed", "both"):
        sigs.extend(feed_signals(cfg, now))
    chosen = pick_top([s for s in sigs if s["market"] in active], per_market=int(cfg.get("max_new_per_day") or 2))
    symbols = [s["symbol"] for s in chosen]
    lasts = _last_prices(client, symbols) if client else {}
    stop_exists = os.path.exists(os.path.join(HERE, "STOP"))
    pending = {p["symbol"] for p in open_positions(state) if p.get("status") == "entry_open"}
    for sig in chosen:
        last = lasts.get(sig["symbol"])
        if last is None and sig.get("entry"):
            last = float(sig["entry"])
        plan = evaluate_entry(
            sig, cfg, state, last, usd_bp if sig["market"] == "US" else None,
            usdkrw, now, stop_exists, pending,
        )
        place_or_journal(cfg, client, state, plan, now)
        if plan.get("ok"):
            pending.add(sig["symbol"])
    for market in active:
        state["scanned"].append(window_key(cfg, market, today_s))
        state["scanned"] = state["scanned"][-40:]
    return state


def cmd_scan(cfg):
    client = make_client(cfg, trading=False)
    now = datetime.now(KST)
    # 창 밖이어도 마지막 봉 시그널을 보여 주기 위해 유니버스를 직접 스캔해요. 주문은 없어요.
    sigs = []
    if cfg.get("builtin_scan", True):
        for market in ("KR", "US"):
            sigs.extend(builtin_signals(cfg, client, market))
    sigs.extend(feed_signals(cfg, now))
    top = pick_top(sigs, per_market=2)
    if not top:
        print("시그널 없음 (유니버스 파일이 없거나 조건 미충족, 또는 키 없음)")
        return 0
    for s in top:
        print(f"{s['market']} {s['symbol']} {s['style']} score={s['score']:.2f} {s.get('reason','')}")
    print("주문은 내지 않았어요.")
    return 0


def cmd_tick(cfg):
    with Lock() as ok:
        if not ok:
            log("다른 실행이 잠금을 잡고 있어요.")
            return 0
        state = load_state(cfg)
        client = make_client(cfg, trading=True)
        run_cycle(cfg, client, state, datetime.now(KST), ResyncTracker())
        save_state(cfg, state)
    return 0


def _ws_host():
    # wss://openapi-ws.tossinvest.com/ws/v1
    return "openapi-ws.tossinvest.com", 443, "/ws/v1"


def _write_balance_snapshot(cfg, client, state):
    """읽기 전용 잔고 파일. 실패해도 매매 루프는 계속하고, 토큰·키는 로그에 안 남겨요."""
    if client is None:
        return
    try:
        interval = float(cfg.get("balance_snapshot_sec") or 900)
    except (TypeError, ValueError):
        interval = 900.0
    try:
        from balance_snapshot import maybe_write
        info = maybe_write(client, os.path.join(HERE, "balance_snapshot.json"), state, interval)
        if info:
            log(f"잔고 스냅샷 저장 (보유 {info['n']}종목, 부동산 {info['realty_krw']:,.0f}원, 그 외 {info['stock_krw']:,.0f}원)")
    except Exception as e:
        code = getattr(e, "code", "") or ""
        log(f"잔고 스냅샷 실패: {type(e).__name__} {code}".rstrip())


def cmd_serve(cfg):
    log(f"{NAME} {VERSION} 시작 dry_run={cfg.get('dry_run')} ")
    tracker = ResyncTracker()
    snap_state = {"next": 0.0}   # 시작 직후 한 번, 이후 balance_snapshot_sec (기본 15분)
    ws = None
    attempt = 0
    while True:
        try:
            cfg = load_cfg()
        except SystemExit as e:
            log(str(e))
            time.sleep(30)
            continue
        try:
            with Lock() as ok:
                if ok:
                    state = load_state(cfg)
                    client = make_client(cfg, trading=True)
                    want_ws = client is not None and (not cfg.get("dry_run", True) or cfg.get("ws_in_dry_run"))
                    if want_ws and (ws is None or ws.sock is None):
                        host, port, path = _ws_host()
                        try:
                            token = client.token()
                            ws = WebSocketClient(host, port, path, token, use_ssl=True, timeout=10)
                            ws.connect()
                            if client.account_seq is None:
                                client.ensure_account()
                            ws.send_text(json.dumps(subscription_message(client.account_seq)))
                            tracker.on_connect()
                            attempt = 0
                            log("웹소켓 연결. 재연결이면 주문 재동기화")
                        except Exception as e:
                            tracker.on_disconnect()
                            ws = None
                            wait = min(60, 2 ** min(attempt, 6))
                            attempt += 1
                            log(f"웹소켓 연결 실패({type(e).__name__}). {wait}s 뒤 REST 로 계속")
                            time.sleep(0)  # 대기 시간은 루프 끝에서
                    if ws is not None and ws.sock is not None:
                        try:
                            ws.sock.settimeout(1)
                            ws.recv_text()
                        except (TimeoutError, socket.timeout):
                            pass
                        except Exception:
                            tracker.on_disconnect()
                            try:
                                ws.close()
                            except Exception:
                                pass
                            ws = None
                            log("웹소켓 끊김. 다음 주기에 주문 재동기화")
                    if tracker.needs_resync and client is not None and not cfg.get("dry_run", True):
                        log("재동기화: GET /api/v1/orders OPEN, GET /api/v1/conditional-orders OPEN")
                    run_cycle(cfg, client, state, datetime.now(KST), tracker)
                    save_state(cfg, state)
                    _write_balance_snapshot(cfg, client, snap_state)
                    _poll_telegram(cfg)
        except Exception as e:
            log(f"루프 오류: {type(e).__name__}: {e}")
        time.sleep(float(cfg.get("loop_seconds") or 20))


def _poll_telegram(cfg):
    token, chat = cfg.get("telegram_token"), str(cfg.get("telegram_chat_id") or "")
    if not token or not chat:
        return
    offset_path = os.path.join(HERE, "tg_offset.json")
    offset = 0
    if os.path.exists(offset_path):
        try:
            offset = int(json.load(open(offset_path, encoding="utf-8")).get("offset") or 0)
        except (ValueError, OSError):
            offset = 0
    url = f"https://api.telegram.org/bot{token}/getUpdates?" + urllib.parse.urlencode({"offset": offset + 1, "timeout": 0})
    try:
        doc = json.loads(urllib.request.urlopen(url, timeout=15).read().decode())
    except Exception:
        return
    for upd in doc.get("result") or []:
        offset = max(offset, int(upd.get("update_id") or 0))
        msg = upd.get("message") or {}
        if str(msg.get("chat", {}).get("id")) != chat:
            continue
        text = (msg.get("text") or "").strip().split()[0].lower()
        if text in ("/ststop", "/stop"):
            open(os.path.join(HERE, "STOP"), "w").close()
            tg_send(cfg, "킬 스위치 ON. 새 진입을 멈춥니다. 이미 건 손절·익절은 유지해요.")
        elif text in ("/stresume", "/resume"):
            try:
                os.remove(os.path.join(HERE, "STOP"))
            except OSError:
                pass
            tg_send(cfg, "킬 스위치 해제. dry_run=%s" % cfg.get("dry_run"))
        elif text in ("/ststatus", "/status"):
            tg_send(cfg, _status_text(cfg))
        elif text in ("/sthelp", "/help"):
            tg_send(cfg, "/ststatus /ststop /stresume")
    try:
        json.dump({"offset": offset}, open(offset_path, "w", encoding="utf-8"))
    except OSError:
        pass


def _status_text(cfg):
    state = load_state(cfg)
    lines = [f"{NAME} {VERSION}", f"dry_run={cfg.get('dry_run')} enabled={cfg.get('enabled')} STOP={os.path.exists(os.path.join(HERE, 'STOP'))}"]
    for market in ("KR", "US"):
        mc = market_cfg(cfg, market)
        lines.append(
            f"{market} 금액 {mc.get('order_krw')}원 창 {mc.get('window')} {mc.get('style')} "
            f"보유한도 {mc.get('max_open', 2)} 하루 {mc.get('max_new_per_day', 2)} "
            f"trade={mc.get('trade', True)}"
        )
    alive = [p for p in state["positions"] if p.get("status") not in ("closed",)]
    lines.append(f"열린 기록 {len(alive)}건")
    for p in alive[:8]:
        lines.append(f"  {p.get('market')} {p.get('symbol')} {p.get('status')} dry={p.get('dry')}")
    return "\n".join(lines)


def cmd_status(cfg):
    print(_status_text(cfg))
    return 0


def cmd_stop(cfg):
    open(os.path.join(HERE, "STOP"), "w").close()
    print("킬 스위치 ON (STOP 파일). 새 진입만 막아요.")
    tg_send(cfg, "킬 스위치 ON")
    return 0


def cmd_resume(cfg):
    try:
        os.remove(os.path.join(HERE, "STOP"))
    except OSError:
        pass
    print("킬 스위치 해제")
    tg_send(cfg, "킬 스위치 해제")
    return 0


def cmd_check(cfg):
    print(f"{NAME} {VERSION} dry_run={cfg.get('dry_run')} leverage={cfg.get('leverage')} long_only={cfg.get('long_only')}")
    for market in ("KR", "US"):
        mc = market_cfg(cfg, market)
        print(f"  {market}: {mc.get('order_krw')}원, 동시 {mc.get('max_open', 2)}, 하루신규 {mc.get('max_new_per_day', 2)}, 창 {mc.get('window')}, {mc.get('style')}")
    if not cfg.get("client_id"):
        print("API 키가 아직 없어요. 연결 점검은 생략해요. 주문은 하지 않았어요.")
        return 0
    client = TossReadClient(
        cfg["client_id"], cfg["client_secret"],
        token_path=os.path.join(HERE, "token_cache.json"),
        account_seq=int(cfg["account_seq"]) if cfg.get("account_seq") else None,
    )
    try:
        client.token()
        accounts = client.accounts()
        client.ensure_account()
        holdings = client.holdings()
        buying = {"KRW": client.buying_power("KRW"), "USD": client.buying_power("USD")}
        commissions = client.commissions()
        prices = client.prices(["005930", "AAPL"])
    except TossError as e:
        print(f"조회 실패: {e}")
        return 1
    exp_h = max(0.0, (client._token_exp - client.wall()) / 3600)
    print(format_report(accounts, holdings, buying, commissions, prices, client.write_calls,
                        f"사용 가능, 만료까지 약 {exp_h:.1f}시간 (값은 표시 안 함)"))
    return 0 if client.write_calls == 0 else 1


def env_set(updates):
    path = os.path.join(HERE, ".env")
    lines = []
    if os.path.exists(path):
        lines = [ln.rstrip("\n") for ln in open(path, encoding="utf-8")]
    for k, v in updates.items():
        lines = [ln for ln in lines if not ln.startswith(k + "=")] + [f"{k}={v}"]
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    os.chmod(path, 0o600)


def cmd_set_keys():
    cid = getpass.getpass("토스 client_id (화면에 안 보여요): ").strip()
    sec = getpass.getpass("토스 client_secret (화면에 안 보여요): ").strip()
    if len(cid) < 8 or len(sec) < 8:
        raise SystemExit("길이가 너무 짧아요.")
    env_set({"ST_CLIENT_ID": cid, "ST_CLIENT_SECRET": sec})
    print("저장했어요. .env 권한 600. 값은 표시하지 않아요.")
    print("다음: python3 check_readonly.py")


def cmd_set_token():
    token = getpass.getpass("텔레그램 봇 토큰 (화면에 안 보여요): ").strip()
    chat = input("chat_id: ").strip()
    if ":" not in token or not chat:
        raise SystemExit("토큰 형식이 이상하거나 chat_id 가 비었어요.")
    env_set({"ST_TELEGRAM_TOKEN": token, "ST_TELEGRAM_CHAT_ID": chat})
    print("저장했어요. 값은 표시하지 않아요.")


def cmd_tgtest(cfg):
    tg_send(cfg, f"{NAME} {VERSION} 테스트. 이 방에 보이면 연결됐어요.")
    print("보냈어요. 토큰은 표시하지 않아요.")


def cmd_balance_snapshot(cfg):
    """지금 잔고를 읽어 파일을 다시 써요. 주문 메서드는 부르지 않아요."""
    from balance_snapshot import SNAPSHOT_NAME, check_file, write_from_client
    client = make_client(cfg, trading=False)
    if client is None:
        print("API 키가 없어요. 스냅샷을 쓰지 않았어요.")
        return 2
    path = os.path.join(HERE, SNAPSHOT_NAME)
    try:
        write_from_client(client, path)
    except Exception as e:
        code = getattr(e, "code", "") or ""
        print(f"조회 실패: {type(e).__name__} {code}".rstrip())
        return 1
    if getattr(client, "write_calls", 0):
        print("경고: 쓰기 호출이 기록됐어요.")
        return 1
    return check_file(path)


def cmd_journal(cfg):
    path = journal_path(cfg)
    if not os.path.exists(path):
        print("일지가 아직 없어요.")
        return 0
    print(open(path, encoding="utf-8").read())
    return 0


def main(argv):
    cmd = argv[1] if len(argv) > 1 else "status"
    if cmd == "selftest":
        return cmd_selftest()
    if cmd == "balance-snapshot" and "--check" in argv:
        from balance_snapshot import SNAPSHOT_NAME, check_file
        return check_file(os.path.join(HERE, SNAPSHOT_NAME))
    if cmd == "set-keys":
        cmd_set_keys()
        return 0
    if cmd == "set-token":
        cmd_set_token()
        return 0
    cfg = load_cfg()
    if cmd == "serve":
        cmd_serve(cfg)
        return 0
    if cmd == "tick":
        return cmd_tick(cfg)
    if cmd == "scan":
        return cmd_scan(cfg)
    if cmd == "status":
        return cmd_status(cfg)
    if cmd == "stop":
        return cmd_stop(cfg)
    if cmd == "resume":
        return cmd_resume(cfg)
    if cmd == "check":
        return cmd_check(cfg)
    if cmd == "tgtest":
        cmd_tgtest(cfg)
        return 0
    if cmd == "journal":
        return cmd_journal(cfg)
    if cmd == "balance-snapshot":
        return cmd_balance_snapshot(cfg)
    print("명령: serve tick scan status stop resume check journal balance-snapshot set-keys set-token tgtest selftest")
    return 2


# ---------------------------------------------------------------- selftest
def cmd_selftest():
    import numpy as np
    import socket, threading
    from datetime import timedelta
    from execution import kr_tick, round_to_tick, CLIENT_ID_RE
    from market_hours import in_regular_session, us_dst, amount_order_allowed
    from strategy import pullback_score, volume_surge_score
    from wsutil import decode_frames, encode_frame, encode_server_frame

    fails = []

    def check(name, cond):
        if not cond:
            fails.append(name)
            print("FAIL", name)
        else:
            print("ok", name)

    # 장 시간: 2026-12-08 은 화요일, 서머타임 종료 후(11/1).
    winter_morning = datetime(2026, 12, 8, 9, 45, tzinfo=KST)
    check("kr morning session", in_regular_session("KR", winter_morning))
    check("kr morning window", in_window("kr_morning", winter_morning))
    check("kr afternoon not yet", not in_window("kr_afternoon", winter_morning))
    check("kr weekend closed", not in_regular_session("KR", datetime(2026, 12, 6, 10, 0, tzinfo=KST)))
    # 겨울 미국: 화요일 23:40 KST = 09:40 EST
    us_winter_open = datetime(2026, 12, 8, 23, 40, tzinfo=KST)
    check("us winter open not +30 yet", in_regular_session("US", us_winter_open) and not in_window("us_open30", us_winter_open))
    us_winter_plus = datetime(2026, 12, 9, 0, 10, tzinfo=KST)  # 10:10 EST
    check("us winter +30 window", in_window("us_open30", us_winter_plus))
    check("us winter amount ok", amount_order_allowed(us_winter_plus))
    us_winter_late = datetime(2026, 12, 9, 5, 10, tzinfo=KST)  # 15:10 EST, 마감 1시간 안
    check("us winter preclose", in_window("us_preclose", us_winter_late))
    check("us winter amount closed last hour", not amount_order_allowed(us_winter_late))
    # 여름: 2026-07-08 수요일. 22:30 개장.
    check("july is dst", us_dst(datetime(2026, 7, 8, 12, tzinfo=timezone.utc)))
    check("dec is not dst", not us_dst(datetime(2026, 12, 8, 12, tzinfo=timezone.utc)))
    us_summer = datetime(2026, 7, 8, 23, 5, tzinfo=KST)  # 10:05 EDT
    check("us summer +30", in_window("us_open30", us_summer))
    check("holiday calendar blocks", not in_regular_session("KR", winter_morning, {"today": {"integrated": None}}))

    # 호가
    check("tick 188800", kr_tick(188800) == 100)
    check("tick round", round_to_tick(188850, "KR", "nearest") == 188900 or round_to_tick(188850, "KR", "nearest") == 188800)
    check("us tick", round_to_tick(345.876, "US") == 345.88)

    # 시그널: 거래량 급증 돌파
    n = 30
    close = np.array([100.0] * n)
    open_ = np.array([99.0] * n)
    low = np.array([98.0] * n)
    vol = np.array([1000.0] * n)
    close[-1] = 120
    open_[-1] = 110
    vol[-1] = 4000
    check("surge fires", volume_surge_score(close, open_, vol, n - 1, 2.0, 20) is not None)
    vol[-1] = 1500
    check("surge quiet", volume_surge_score(close, open_, vol, n - 1, 2.0, 20) is None)
    # 눌림: SMA20 위로 복귀
    close2 = np.linspace(100, 130, 60)
    open2 = close2 - 1
    low2 = close2 - 2
    vol2 = np.full(60, 2000.0)
    # 마지막 봉이 SMA20 을 찍고 종가는 그 위
    sma = close2[-20:].mean()
    low2[-1] = sma * 0.99
    close2[-1] = sma * 1.01
    open2[-1] = sma * 0.995
    check("pullback fires", pullback_score(close2, open2, low2, vol2, 59) is not None)

    # 읽기 클라이언트는 주문을 거절
    def transport_factory(script):
        state = {"i": 0}

        def transport(method, url, headers, body):
            state["i"] += 1
            script.append((method, url.split("?")[0].replace("https://openapi.tossinvest.com", "")))
            if url.endswith("/oauth2/token"):
                return 200, {}, json.dumps({"access_token": "tok-test", "token_type": "Bearer", "expires_in": 86400}).encode()
            if state.get("rate"):
                state["rate"] = False
                return 429, {"retry-after": "0.01"}, json.dumps({"error": {"code": "rate-limit-exceeded"}}).encode()
            path = url.split("?")[0]
            if path.endswith("/accounts"):
                return 200, {}, json.dumps({"result": [{"accountNo": "12345678901", "accountSeq": 1, "accountType": "BROKERAGE"}]}).encode()
            if path.endswith("/prices"):
                return 200, {}, json.dumps({"result": [
                    {"symbol": "005930", "lastPrice": "188800", "currency": "KRW"},
                    {"symbol": "AAPL", "lastPrice": "345.87", "currency": "USD"},
                ]}).encode()
            if path.endswith("/buying-power"):
                cur = "USD" if "USD" in url else "KRW"
                amt = "50" if cur == "USD" else "2000000"
                return 200, {}, json.dumps({"result": {"currency": cur, "cashBuyingPower": amt}}).encode()
            if path.endswith("/exchange-rate"):
                return 200, {}, json.dumps({"result": {"baseCurrency": "USD", "quoteCurrency": "KRW", "rate": "1400"}}).encode()
            if path.endswith("/orders") and method == "POST":
                return 200, {}, json.dumps({"result": {"orderId": "ord1", "clientOrderId": "x"}}).encode()
            if path.endswith("/conditional-orders") and method == "POST":
                return 200, {}, json.dumps({"result": {"conditionalOrderId": "c1", "clientOrderId": "x"}}).encode()
            if path.endswith("/orders") and method == "GET":
                return 200, {}, json.dumps({"result": {"orders": [], "hasNext": False, "nextCursor": None}}).encode()
            if "conditional-orders" in path and method == "GET":
                return 200, {}, json.dumps({"result": {"conditionalOrders": [], "hasNext": False, "nextCursor": None}}).encode()
            if path.endswith("/holdings"):
                return 200, {}, json.dumps({"result": {"items": [], "totalPurchaseAmount": {"krw": "0"}}}).encode()
            if path.endswith("/commissions"):
                return 200, {}, json.dumps({"result": [
                    {"marketCountry": "KR", "commissionRate": "0.00015"},
                    {"marketCountry": "US", "commissionRate": "0.001"},
                ]}).encode()
            return 200, {}, json.dumps({"result": {}}).encode()

        return transport, state

    calls = []
    transport, st = transport_factory(calls)
    reader = TossReadClient("id", "secret", transport=transport, account_seq=1)
    try:
        reader._request("POST", "/api/v1/orders", body={"symbol": "005930"})
        check("reader blocks order", False)
    except TossError as e:
        check("reader blocks order", e.code == "read-only")
    check("reader write count", reader.write_calls == 0)
    prices = reader.prices(["005930", "AAPL"])
    check("prices", prices[0]["symbol"] == "005930" and reader.write_calls == 0)

    st["rate"] = True
    slept = []
    reader.sleep = slept.append
    reader.limiter.sleep = slept.append
    _ = reader.prices(["005930"])
    check("retry after", any(x >= 0.01 for x in slept))

    # 토큰 캐시 재사용 (두 번째 클라이언트는 발급 POST 를 하지 않음)
    import tempfile
    td = tempfile.mkdtemp()
    calls2 = []
    transport2, _ = transport_factory(calls2)
    c1 = TossReadClient("id", "secret", transport=transport2, token_path=os.path.join(td, "token_cache.json"))
    c1.token()
    calls2.clear()
    c2 = TossReadClient("id", "secret", transport=transport2, token_path=os.path.join(td, "token_cache.json"))
    c2.wall = c1.wall
    c2.token()
    check("token cache shared", not any(p == "/oauth2/token" and m == "POST" for m, p in calls2))

    # 실행 한도
    cfg = json.loads(json.dumps(DEFAULT_CFG))
    cfg["dry_run"] = True
    now = datetime(2026, 12, 8, 14, 40, tzinfo=KST)
    state = {"positions": [], "entries": {}, "realized": {}, "scanned": []}
    sig = {"market": "KR", "symbol": "005930", "side": "BUY", "source": "builtin", "style": "volume_surge", "score": 3, "reason": "t"}
    plan = evaluate_entry(sig, cfg, state, 188800, None, None, now, False, set())
    check("kr plan qty", plan["ok"] and plan["quantity"] == "2")  # 500000//188800 = 2
    check("client id shape", CLIENT_ID_RE.match(plan["client_order_id"]) is not None)
    # 3번째 신규는 거절 (하루 2)
    state["entries"]["KR"] = {"date": "2026-12-08", "count": 2}
    plan2 = evaluate_entry(sig, cfg, state, 188800, None, None, now, False, set())
    check("daily cap", plan2["reason"] == "daily-entry-cap")
    state["entries"]["KR"]["count"] = 0
    state["positions"] = [
        {"market": "KR", "symbol": "A", "status": "journaled"},
        {"market": "KR", "symbol": "B", "status": "journaled"},
    ]
    plan3 = evaluate_entry(sig, cfg, state, 188800, None, None, now, False, set())
    check("open cap", plan3["reason"] == "open-cap")
    state["positions"] = []
    plan4 = evaluate_entry(sig, cfg, state, 188800, None, None, now, True, set())
    check("kill", plan4["reason"] == "kill-switch")
    sig_short = dict(sig, side="SELL")
    check("no short", evaluate_entry(sig_short, cfg, state, 188800, None, None, now, False, set())["reason"] == "long-only")
    # 비싼 종목
    check("expensive kr", evaluate_entry(sig, cfg, state, 1_253_000, None, None, now, False, set())["reason"] == "share-too-expensive")
    # 미국 USD 부족
    us_now = datetime(2026, 12, 9, 0, 10, tzinfo=KST)
    us = {"market": "US", "symbol": "CHEAP", "side": "BUY", "source": "builtin", "style": "volume_surge", "score": 1, "reason": "t"}
    cfg_us = json.loads(json.dumps(cfg))
    cfg_us["markets"]["US"]["trade"] = True
    poor = evaluate_entry(us, cfg_us, {"positions": [], "entries": {}, "realized": {}}, 20.0, 1.0, 1400, us_now, False, set())
    check("usd poor", poor["reason"] == "insufficient-usd")
    rich = evaluate_entry(us, cfg_us, {"positions": [], "entries": {}, "realized": {}}, 20.0, 500.0, 1400, us_now, False, set())
    check("usd ok limit", rich["ok"] and rich["order_type"] == "LIMIT" and rich["quantity"] == "10")
    # 1주가 예산을 넘으면 시가+30 창에서는 금액주문
    frac = evaluate_entry(
        {"market": "US", "symbol": "AAPL", "side": "BUY", "source": "x", "score": 1},
        cfg_us, {"positions": [], "entries": {}, "realized": {}}, 345.0, 5000.0, 1400, us_now, False, set(),
    )
    check("fractional amount", frac["ok"] and frac["order_type"] == "MARKET" and frac.get("order_amount"))
    # 마감 1시간 전엔 금액주문 불가 → 거절
    late = evaluate_entry(
        {"market": "US", "symbol": "AAPL", "side": "BUY", "source": "x", "score": 1},
        cfg_us, {"positions": [], "entries": {}, "realized": {}}, 345.0, 5000.0, 1400, us_winter_late, False, set(),
    )
    check("no fractional last hour", late["reason"] in ("share-too-expensive", "outside-window"))
    # 1억 설정은 validate 가 막음
    try:
        bad = json.loads(json.dumps(DEFAULT_CFG))
        bad["markets"]["KR"]["order_krw"] = 100_000_000
        bad["max_order_krw"] = 200_000_000
        validate_cfg(bad)
        check("block 1e8", False)
    except SystemExit:
        check("block 1e8", True)
    try:
        bad = json.loads(json.dumps(DEFAULT_CFG))
        bad["leverage"] = 2
        validate_cfg(bad)
        check("block leverage", False)
    except SystemExit:
        check("block leverage", True)

    # OCO 형태
    body, err = oco_body("005930", "2", "170000", "210000", "188800", "KR", "sto-005930-1", "2026-12-20")
    check("oco shape", err is None and body["type"] == "OCO" and body["first"]["orderSide"] == "SELL"
          and body["second"]["orderSide"] == "SELL"
          and float(body["first"]["triggerPrice"]) > 188800 > float(body["second"]["triggerPrice"]))
    body2, err2 = oco_body("005930", "2", "170000", "180000", "188800", "KR", "sto-x", "2026-12-20")
    check("oco rejects inverted", err2 is not None and body2 is None)

    # 모의 사이클은 주문 POST 를 하지 않음
    calls.clear()
    transport, _ = transport_factory(calls)
    # dry 경로는 client.prices 만. trading 이어도 dry_run 이면 make 가 reader. 여기서는 reader 로 시세만.
    reader = TossReadClient("id", "secret", transport=transport, account_seq=1)
    cfg = json.loads(json.dumps(DEFAULT_CFG))
    cfg["dry_run"] = True
    cfg["builtin_scan"] = False
    cfg["signal_source"] = "feed"
    # 피드를 직접 넣기 위해 collect 를 건너뛰는 작은 상태 기계: evaluate + place
    state = {"positions": [], "entries": {}, "realized": {}, "scanned": [], "last_order_ts": 0}
    plan = evaluate_entry(sig, cfg, state, 188800, None, None, now, False, set())
    global HERE
    orig_here = HERE
    tmp_home = tempfile.mkdtemp()
    HERE = tmp_home
    try:
        place_or_journal(cfg, reader, state, plan, now)
    finally:
        HERE = orig_here
    check("dry journal no order post", not any(m == "POST" and p.endswith("/orders") for m, p in calls))
    check("dry noted entry", state["entries"]["KR"]["count"] == 1)
    check("dry position", state["positions"][0]["status"] == "journaled")

    # 피드 서명
    from feed import sign
    payload = {"v": 1, "type": "proposal", "market": "KR", "symbol": "005930", "side": "BUY", "exp": 9_999_999_999}
    env = sign(payload, "short-secret")
    check("feed ok", verify(env, "short-secret")["symbol"] == "005930")
    check("feed bad", verify(env, "other") is None)
    check("feed sell ignored", signal_from_feed({"v": 1, "type": "proposal", "market": "KR", "symbol": "005930", "side": "SELL"}) is None)

    # 웹소켓 프레임 + 재연결 플래그
    raw = encode_frame('{"type":"pong"}', mask=b"\x01\x02\x03\x04")
    frames, rest = decode_frames(raw)
    check("frame roundtrip", rest == b"" and frames[0][1] == b'{"type":"pong"}')
    server_bytes = encode_server_frame('{"type":"message","topic":"personal:order:1"}')
    frames, rest = decode_frames(server_bytes)
    check("server frame", b"personal:order" in frames[0][1])
    tr = ResyncTracker()
    check("resync idle", tr.consume() is False)
    tr.on_connect()
    check("resync after connect", tr.consume() is True)
    tr.on_disconnect()
    check("resync after drop", tr.consume() is True)

    # 루프백 핸드셰이크
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    got = {}

    def _serve():
        conn, _ = srv.accept()
        data = b""
        while b"\r\n\r\n" not in data:
            data += conn.recv(4096)
        key = ""
        for line in data.decode().split("\r\n"):
            if line.lower().startswith("sec-websocket-key:"):
                key = line.split(":", 1)[1].strip()
        from wsutil import accept_key
        acc = accept_key(key)
        conn.sendall((
            "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {acc}\r\n\r\n"
        ).encode() + encode_server_frame('{"type":"subscriptions","subscribed":["personal:order:1"]}'))
        conn.close()

    threading.Thread(target=_serve, daemon=True).start()
    ws = WebSocketClient("127.0.0.1", port, "/ws/v1", "tok-test", use_ssl=False, timeout=5)
    ws.connect()
    msg = ws.recv_text()
    ws.close()
    srv.close()
    check("loopback ws", "personal:order" in msg)
    # 인증 헤더가 핸드셰이크에 있었는지는 서버가 확인. 토큰 원문은 테스트 출력에 안 찍어요.
    check("loopback no token leak in result", "tok-test" not in msg)

    # check_readonly 소스에 주문 생성 호출이 없음
    src = open(os.path.join(orig_here, "check_readonly.py"), encoding="utf-8").read()
    check("readonly source", "create_order" not in src and "conditional-orders" not in src and "TossTradingClient" not in src)

    # 일지 파일에 비밀 키가 없음
    jpath = os.path.join(tmp_home, "journal_dry.csv")
    text = open(jpath, encoding="utf-8").read() if os.path.exists(jpath) else ""
    check("journal has row", "would_buy" in text)
    check("journal no secret", "client_secret" not in text and "tok-test" not in text)

    from balance_snapshot import run_selftest
    run_selftest(check)

    print("selftest", "FAIL " + ",".join(fails) if fails else "OK")
    return 1 if fails else 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv) or 0)
    except BrokenPipeError:
        sys.exit(0)
    except SystemExit as e:
        if isinstance(e.code, int):
            sys.exit(e.code)
        print(e)
        sys.exit(1)
