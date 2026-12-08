"""시그널만 만들어요. 주문·잔고·토큰은 여기서 다루지 않아요.

백테스트(`backtest/run_backtest.py`)와 실전 스캔이 같은 함수를 써요.
수치는 백테스트를 돌리기 전에 적어 둔 기준이에요. 결과를 보고 칸을 고르는 규칙은
백테스트 스크립트에 있고, 여기서의 BASELINE 은 그 규칙을 통과한 칸이 없을 때의 기본값이에요.
"""
from datetime import date, datetime, timedelta

# 백테스트 선택 규칙이 고른 한국 기본값.
# 사전 등록했던 '다음날 시가 · 3일 · 익절 +8%' 는 2024년 이후 평균이 마이너스라 탈락했어요.
# 규칙을 통과한 칸: 거래량 2배+20일 돌파, 다음날 종가(14:30–15:00 창), 5거래일, -5%/+5%.
# 미국은 어떤 칸도 두 기간 플러스를 넘기지 못해 기본은 주문을 꺼 둡니다 (config trade=false).
BASELINE = {
    "style": "volume_surge",
    "window": {"KR": "kr_afternoon", "US": "us_open30"},
    "hold_days": 5,
    "stop_pct": 0.05,
    "tp_pct": 0.05,
    "vol_mult": 2.0,
    "lookback": 20,
    "pullback_fast": 20,
    "pullback_slow": 50,
}


def volume_surge_score(close, open_, volume, i, vol_mult=2.0, lookback=20, min_value=0.0):
    """i 봉의 종가 시점에서만 판단. 당일 거래량은 포함하고, 평균·신고가는 그 이전 lookback 봉."""
    if i < lookback:
        return None
    prior_v = volume[i - lookback:i]
    avg_v = prior_v.mean()
    if avg_v <= 0 or volume[i] <= 0:
        return None
    if min_value:
        traded = (close[i - lookback:i] * prior_v).mean()
        if traded < min_value:
            return None
    mult = float(volume[i] / avg_v)
    if mult < vol_mult:
        return None
    if close[i] <= open_[i]:
        return None
    if close[i] <= close[i - lookback:i].max():
        return None
    return mult


def pullback_score(close, open_, low, volume, i, fast=20, slow=50, min_value=0.0):
    """상승 추세(종가>SMA slow)에서 저가가 SMA fast 근처까지 밀렸다가 그 위에서 양봉으로 마감."""
    if i < max(slow, 20):
        return None
    sma_f = close[i - fast + 1:i + 1].mean()
    sma_s = close[i - slow + 1:i + 1].mean()
    if sma_f <= 0:
        return None
    if not (close[i] > sma_s and close[i] >= sma_f and low[i] <= sma_f * 1.01 and close[i] > open_[i]):
        return None
    prior_v = volume[i - 20:i]
    avg_v = prior_v.mean()
    if avg_v <= 0 or volume[i] < 0.8 * avg_v:
        return None
    if min_value and (close[i - 20:i] * prior_v).mean() < min_value:
        return None
    return float((sma_f - low[i]) / sma_f)


def score_at(style, close, open_, low, volume, i, params):
    if style == "volume_surge":
        return volume_surge_score(
            close, open_, volume, i,
            vol_mult=params.get("vol_mult", 2.0),
            lookback=params.get("lookback", 20),
            min_value=params.get("min_value", 0.0),
        )
    if style == "pullback":
        return pullback_score(
            close, open_, low, volume, i,
            fast=params.get("pullback_fast", 20),
            slow=params.get("pullback_slow", 50),
            min_value=params.get("min_value", 0.0),
        )
    raise ValueError("unknown style")


def levels_from_entry(entry, stop_pct, tp_pct):
    return entry * (1.0 - stop_pct), entry * (1.0 + tp_pct)


def screen_last_bar(bars_by_symbol, market, params, asof=None):
    """각 종목의 마지막 봉으로 시그널. bars 는 오래된 순 dict 리스트(date/open/high/low/close/volume).

    주문 가격은 여기서 정하지 않아요. 진입가·손절·익절은 실행 쪽이 현재가로 계산해요.
    """
    import numpy as np
    out = []
    for symbol, bars in bars_by_symbol.items():
        if len(bars) < 60:
            continue
        close = np.asarray([b["close"] for b in bars], dtype=float)
        open_ = np.asarray([b["open"] for b in bars], dtype=float)
        low = np.asarray([b["low"] for b in bars], dtype=float)
        volume = np.asarray([b["volume"] for b in bars], dtype=float)
        i = len(bars) - 1
        sc = score_at(params.get("style", "volume_surge"), close, open_, low, volume, i, params)
        if sc is None:
            continue
        out.append({
            "market": market,
            "symbol": symbol,
            "style": params.get("style", "volume_surge"),
            "score": sc,
            "source": "builtin",
            "asof": bars[-1].get("date") or asof,
            "reason": f"{params.get('style')} score={sc:.2f}",
            "side": "BUY",
        })
    out.sort(key=lambda s: s["score"], reverse=True)
    limit = int(params.get("max_picks", 2))
    return out[:limit]


def signal_from_feed(payload, now=None):
    """외부 피드 payload → 시그널. 방향이 BUY 가 아니면 None. 만료됐으면 None."""
    now = now or datetime.now().timestamp()
    if payload.get("type") not in (None, "proposal"):
        return None
    if payload.get("v") not in (None, 1):
        return None
    exp = payload.get("exp")
    if exp is not None and float(exp) < now:
        return None
    market = str(payload.get("market") or "").upper()
    symbol = str(payload.get("symbol") or payload.get("coin") or "").upper()
    if market not in ("KR", "US") or not symbol:
        return None
    side = str(payload.get("side") or "BUY").upper()
    if side != "BUY":
        return None
    sig = {
        "market": market,
        "symbol": symbol,
        "style": payload.get("style") or "feed",
        "score": float(payload.get("score") or 0),
        "source": "feed",
        "asof": payload.get("id"),
        "reason": str(payload.get("reason") or "")[:300],
        "side": "BUY",
    }
    for k in ("entry", "stop", "tp"):
        if payload.get(k) is not None:
            sig[k] = float(payload[k])
    return sig


def pick_top(signals, per_market=2):
    """시장마다 점수 상위 per_market 개. 같은 종목은 한 번만."""
    best = {"KR": [], "US": []}
    seen = set()
    for sig in sorted(signals, key=lambda s: s.get("score") or 0, reverse=True):
        m = sig["market"]
        key = (m, sig["symbol"])
        if key in seen or m not in best:
            continue
        if len(best[m]) >= per_market:
            continue
        seen.add(key)
        best[m].append(sig)
    return best["KR"] + best["US"]
