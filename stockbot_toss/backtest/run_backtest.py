#!/usr/bin/env python3
"""거래량 급증 vs 눌림, 진입 시각·보유·손절·익절 격자.

선택 규칙 (결과를 보기 전에 고정):
  시장마다, 아래 유니버스에서 2022–2023 과 2024년 이후가
  각각 거래 30건 이상이고 평균이 둘 다 플러스인 칸만 후보.
  그 중 min(전기간 평균, 후기간 평균) 이 가장 큰 칸을 고른다.
  없으면 '엣지 없음' 이고 봇 기본값은 strategy.py 의 BASELINE 그대로.
  한국은 1주 가격이 50만 원 이하인 거래만 (소수점 매수 불가).
  미국 시가+30분(next_open)은 금액주문이 되므로 전체 유니버스.
  미국 마감 1시간 전(late_close)은 금액주문이 막히므로 1주가 예산 안인 거래만.

비용 (2026-12 확인):
  한국 왕복 0.23% = 수수료 0.015%×2 + 매도세 0.20%.
  매도세는 2026-01-02 결제분부터 코스피 0.05+농특 0.15=0.20%, 코스닥 0.20%.
  토스 국내 수수료는 2026-07-01 무료 이벤트 종료 후 KRX 0.015%.
  미국 기본 0.40% = 수수료 0.10%×2 (스펙 예시 0.001) + 환율 왕복 0.20% (미리 환전했다고 본 가정).
  가혹 0.10%×2 + 0.80%. 0.80% 는 스펙 환율 예시가 중간값에서 40bp 벌어진 것을
  사고 팔 때 양쪽에서 낸다고 본 값. 가혹 비용으로 칸을 고르지는 않아요.

일봉만으로는 '09:30' 과 '시가' 를 구분하지 못해요.
  next_open = 신호 다음날 시가 (한국 아침·미국 개장+30분의 자리, 시가 대비 슬리피지는 시간봉에서 따로).
  late_close = 신호 다음날 종가 (한국 14:30–15:00·미국 마감 1시간 전 자리).
  종가 대용은 그 시각의 가격이 아니므로 낙관도 비관도 될 수 있어요.

생존 편향: 지금 지수에 들어 있는 종목만. 상장폐지는 빠집니다.
코스닥150 공식 구성은 이 환경에서 받지 못해, 코스닥 시가총액 상위 150(보통주)으로 대신합니다.
"""
import json, os, sys, time, urllib.request
from datetime import date, datetime

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
from strategy import pullback_score, volume_surge_score  # noqa: E402

CACHE = os.path.join(HERE, "cache")
START = "2021-01-01"
END = "2026-12-07"
KR_COST = 0.00015 * 2 + 0.0020
US_COST = 0.001 * 2 + 0.0020
US_COST_HARSH = 0.001 * 2 + 0.0080
KR_BUDGET = 500_000
US_BUDGET_KRW = 300_000
HOLDS = (1, 2, 3, 5)
STOPS = (0.03, 0.05)
TPS = (0.03, 0.05, 0.08)
UA = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}


def http_json(url):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode())


def kpi200_codes():
    seen = []
    for page in range(1, 15):
        url = f"https://m.stock.naver.com/api/index/KPI200/enrollStocks?page={page}&pageSize=20"
        try:
            data = http_json(url)
        except Exception as e:
            print("KPI200 page fail", page, e)
            break
        if not data:
            break
        new = 0
        for row in data:
            code = str(row.get("itemCode") or "").zfill(6)
            if code not in seen:
                seen.append(code)
                new += 1
        if new == 0:
            break
    return seen


def nasdaq100_codes():
    doc = http_json("https://api.nasdaq.com/api/quote/list-type/nasdaq100")
    rows = doc["data"]["data"]["rows"]
    return [r["symbol"].replace(".", "-") for r in rows]


def krx_table():
    """KRX 시세 사이트는 타임아웃 없이 멈추는 날이 있어, 공개 CSV 캐시를 날짜를 바꿔 가며 받아요."""
    import io
    last_err = None
    for day in ("2026-12-04", "2026-12-03", "2026-12-02", "2026-12-01", "2026-11-28"):
        url = f"https://raw.githubusercontent.com/FinanceData/fdr_krx_data_cache/master/data/listing/krx/{day}.csv"
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=20) as r:
                raw = r.read()
            df = pd.read_csv(io.BytesIO(raw), dtype={"Code": str, "Dept": str})
            print("krx csv", day, df.shape, flush=True)
            return df
        except Exception as e:
            last_err = e
            print("krx csv miss", day, type(e).__name__, flush=True)
    raise RuntimeError(f"KR 시가총액 목록을 받지 못했어요: {last_err}")


def sp500_codes():
    import io
    url = "https://raw.githubusercontent.com/datasets/s-and-p-500-companies/master/data/constituents.csv"
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=20) as r:
        df = pd.read_csv(io.BytesIO(r.read()))
    return df["Symbol"].astype(str).str.replace(".", "-", regex=False).tolist()


def build_universes():
    krx = krx_table()
    krx["Code"] = krx["Code"].astype(str).str.zfill(6)
    market = dict(zip(krx["Code"], krx["Market"]))
    kospi = kpi200_codes()
    print("kpi200", len(kospi), flush=True)
    kospi = [c for c in kospi if market.get(c) in ("KOSPI", "KOSDAQ", None)]
    kq = krx[krx["Market"] == "KOSDAQ"].copy()
    kq = kq[kq["Code"].str.endswith("0")]
    if "Dept" in kq.columns:
        dept = kq["Dept"].astype(str)
        kq = kq[~dept.str.contains("관리|정리|환기", regex=True)]
    if "Name" in kq.columns:
        kq = kq[~kq["Name"].astype(str).str.contains("스팩")]
    kq = kq.sort_values("Marcap", ascending=False).head(150)
    kosdaq = kq["Code"].tolist()
    us = sorted(set(sp500_codes()) | set(nasdaq100_codes()))
    print("us", len(us), flush=True)
    os.makedirs(os.path.join(ROOT, "universes"), exist_ok=True)
    with open(os.path.join(ROOT, "universes", "kr.txt"), "w", encoding="utf-8") as f:
        f.write("# KOSPI200 (네이버 KPI200, 받은 날 기준) + 코스닥 시총 상위 150 보통주\n")
        for c in kospi:
            f.write(c + "\tKOSPI200\n")
        for c in kosdaq:
            if c not in kospi:
                f.write(c + "\tKOSDAQ_MARCAP150\n")
    with open(os.path.join(ROOT, "universes", "us.txt"), "w", encoding="utf-8") as f:
        f.write("# S&P500 ∪ Nasdaq-100\n")
        for s in us:
            f.write(s + "\n")
    symbols = []
    for c in kospi:
        symbols.append((c, "KR", "KOSPI200", c + ".KS"))
    for c in kosdaq:
        if c in kospi:
            continue
        suf = ".KQ" if market.get(c) == "KOSDAQ" else ".KS"
        symbols.append((c, "KR", "KOSDAQ150_PROXY", c + suf))
    for s in us:
        symbols.append((s, "US", "SPX_NDX", s))
    print(f"universe KR {sum(1 for s in symbols if s[1]=='KR')} (kospi200 {len(kospi)}, kosdaq {len(kosdaq)}) US {len(us)}")
    return symbols


def _close_frame(df):
    """yfinance 단일 종목 결과를 Close 열 하나로."""
    if df is None or len(df) == 0:
        return None
    if isinstance(df.columns, pd.MultiIndex):
        if "Close" in df.columns.get_level_values(0):
            close = df["Close"]
            if isinstance(close, pd.DataFrame):
                close = close.iloc[:, 0]
            out = close.to_frame("Close")
        else:
            out = df.copy()
            out.columns = out.columns.get_level_values(-1)
            out = out[["Close"]]
    else:
        out = df[["Close"]].copy()
    return out.astype(float)


def download(symbols):
    import yfinance as yf
    os.makedirs(CACHE, exist_ok=True)
    path = os.path.join(CACHE, "daily.pkl")
    if os.path.exists(path):
        got = pd.read_pickle(path)
        print("cache", len(got))
        return got
    yf_symbols = [s[3] for s in symbols]
    frames = {}
    batch = 40
    for i in range(0, len(yf_symbols), batch):
        chunk = yf_symbols[i:i + batch]
        t0 = time.time()
        try:
            df = yf.download(chunk, start=START, end=END, auto_adjust=True, threads=True,
                             progress=False, group_by="ticker")
        except Exception as e:
            print("batch fail", i, e)
            continue
        if df is None or len(df) == 0:
            print("empty", i)
            continue
        if isinstance(df.columns, pd.MultiIndex):
            have = set(df.columns.get_level_values(0))
            for tkr in chunk:
                if tkr not in have:
                    continue
                sub = df[tkr].dropna(how="all")
                if len(sub) > 80 and "Close" in sub.columns:
                    frames[tkr] = sub[["Open", "High", "Low", "Close", "Volume"]].astype(float)
        elif len(chunk) == 1:
            sub = df.dropna(how="all")
            if len(sub) > 80:
                frames[chunk[0]] = sub[["Open", "High", "Low", "Close", "Volume"]].astype(float)
        print(f"batch {i//batch+1} +{len(frames)} {time.time()-t0:.1f}s")
        time.sleep(0.3)
    frames["__FX__"] = _close_frame(yf.download("KRW=X", start=START, end=END, auto_adjust=True, progress=False))
    for idx, name in (("^KS11", "__KS11__"), ("^GSPC", "__GSPC__"), ("^IXIC", "__IXIC__")):
        try:
            frames[name] = _close_frame(yf.download(idx, start="2022-01-01", end=END, auto_adjust=True, progress=False))
        except Exception as e:
            print("index fail", name, e)
    pd.to_pickle(frames, path)
    print("saved", len(frames))
    return frames


def as_arrays(df):
    df = df.dropna(subset=["Open", "High", "Low", "Close"])
    df = df[df["Close"] > 0]
    idx = [ts.date() if hasattr(ts, "date") else ts for ts in df.index]
    return {
        "date": idx,
        "o": df["Open"].to_numpy(float),
        "h": df["High"].to_numpy(float),
        "l": df["Low"].to_numpy(float),
        "c": df["Close"].to_numpy(float),
        "v": df["Volume"].fillna(0).to_numpy(float),
    }


def fx_table(fx_df):
    """날짜 → 원/달러. 비는 날은 앞값으로 채워요."""
    if fx_df is None or fx_df.empty:
        return {}
    series = fx_df["Close"].dropna()
    if isinstance(series, pd.DataFrame):
        series = series.iloc[:, 0]
    idx = series.index
    if getattr(idx, "tz", None) is not None:
        idx = idx.tz_localize(None)
    s = pd.Series(series.to_numpy(float), index=pd.to_datetime(idx).normalize())
    s = s[~s.index.duplicated(keep="last")].sort_index()
    full = s.reindex(pd.date_range(s.index.min(), s.index.max(), freq="D")).ffill()
    return {ts.date(): float(v) for ts, v in full.items() if pd.notna(v)}


def fx_on(table, day):
    if not table:
        return 1400.0
    if day in table:
        return table[day]
    prev = [d for d in table if d <= day]
    return table[max(prev)] if prev else 1400.0


def signals_for(arr, style, min_value):
    c, o, l, v = arr["c"], arr["o"], arr["l"], arr["v"]
    out = []
    for i in range(60, len(c) - 1):
        if style == "volume_surge":
            sc = volume_surge_score(c, o, v, i, 2.0, 20, min_value)
        else:
            sc = pullback_score(c, o, l, v, i, 20, 50, min_value)
        if sc is None:
            continue
        out.append((i, sc))
    return out


def walk(arr, entry_i, entry_px, stop_pct, tp_pct, hold, mode):
    o, h, l, c = arr["o"], arr["h"], arr["l"], arr["c"]
    stop_px = entry_px * (1 - stop_pct)
    tp_px = entry_px * (1 + tp_pct)
    if mode == "next_open":
        first, last = entry_i, entry_i + hold - 1
    else:
        first, last = entry_i + 1, entry_i + hold
    if first >= len(c):
        return None
    last = min(last, len(c) - 1)
    if last < first:
        return None
    for i in range(first, last + 1):
        op, hi, lo = o[i], h[i], l[i]
        if op <= stop_px:
            return i, float(op), "stop"
        if op >= tp_px:
            return i, float(op), "tp"
        hit_s, hit_t = lo <= stop_px, hi >= tp_px
        if hit_s:
            return i, float(stop_px), "stop"
        if hit_t:
            return i, float(tp_px), "tp"
    return last, float(c[last]), "time"


def collect_candidates(market_symbols, frames, fx_map):
    """style, mode 별로 (entry_date, score, symbol, arr, entry_i, entry_px, affordable) """
    bags = {}
    for style in ("volume_surge", "pullback"):
        for mode in ("next_open", "late_close"):
            bags[(style, mode)] = []
    for sym, market, _grp, ysym in market_symbols:
        df = frames.get(ysym)
        if df is None:
            continue
        arr = as_arrays(df)
        min_value = 5e9 if market == "KR" else 2e7
        for style in ("volume_surge", "pullback"):
            sigs = signals_for(arr, style, min_value)
            for i, sc in sigs:
                entry_i = i + 1
                if entry_i >= len(arr["c"]):
                    continue
                entry_date = arr["date"][entry_i]
                if entry_date < date(2022, 1, 1):
                    continue
                for mode, px in (("next_open", arr["o"][entry_i]), ("late_close", arr["c"][entry_i])):
                    if not np.isfinite(px) or px <= 0:
                        continue
                    if market == "KR":
                        afford = px <= KR_BUDGET
                    else:
                        rate = fx_on(fx_map, entry_date)
                        afford = px <= (US_BUDGET_KRW / rate)
                    bags[(style, mode)].append({
                        "symbol": sym, "market": market, "score": sc, "date": entry_date,
                        "entry_i": entry_i, "px": float(px), "afford": afford, "arr": arr,
                    })
    for k in bags:
        bags[k].sort(key=lambda r: (r["date"], -r["score"]))
        print(f"candidates {k[0]} {k[1]} {len(bags[k])}")
    return bags


def simulate_cell(cands, stop, tp, hold, mode, cost, affordable_only):
    """하루 신규 2, 동시 2. 슬롯은 청산일 다음 날 비워요."""
    by_day = {}
    for row in cands:
        if affordable_only and not row["afford"]:
            continue
        by_day.setdefault(row["date"], []).append(row)
    trades = []
    open_slots = []  # (exit_date, symbol)
    for day in sorted(by_day):
        open_slots = [s for s in open_slots if s[0] >= day]
        busy = {s[1] for s in open_slots}
        room = 2 - len(open_slots)
        if room <= 0:
            continue
        picked = []
        for row in sorted(by_day[day], key=lambda r: -r["score"]):
            if row["symbol"] in busy:
                continue
            picked.append(row)
            busy.add(row["symbol"])
            if len(picked) >= min(2, room):
                break
        for row in picked:
            walked = walk(row["arr"], row["entry_i"], row["px"], stop, tp, hold, mode)
            if not walked:
                continue
            exit_i, exit_px, why = walked
            gross = exit_px / row["px"] - 1.0
            net = gross - cost
            exit_day = row["arr"]["date"][exit_i]
            trades.append({
                "symbol": row["symbol"], "entry": day, "exit": exit_day, "net": net,
                "why": why, "year": day.year, "afford": row["afford"],
            })
            open_slots.append((exit_day, row["symbol"]))
    return trades


def summarize(trades):
    if not trades:
        return {"n": 0, "win": 0.0, "avg": 0.0, "sum": 0.0, "mdd": 0.0}
    n = len(trades)
    nets = [t["net"] for t in trades]
    ordered = sorted(trades, key=lambda t: (t["exit"], t["entry"]))
    eq, peak, mdd = 2.0, 2.0, 0.0
    for t in ordered:
        eq += t["net"]
        peak = max(peak, eq)
        if peak > 0:
            mdd = max(mdd, (peak - eq) / peak)
    return {
        "n": n,
        "win": sum(x > 0 for x in nets) / n,
        "avg": float(np.mean(nets)),
        "sum": float(np.sum(nets)),
        "mdd": mdd,
    }


def split_stats(trades):
    def sub(pred):
        return summarize([t for t in trades if pred(t)])
    out = {
        "full": sub(lambda t: t["year"] >= 2022),
        "early": sub(lambda t: 2022 <= t["year"] <= 2023),
        "late": sub(lambda t: t["year"] >= 2024),
    }
    for y in (2022, 2023, 2024, 2025, 2026):
        out[str(y)] = sub(lambda t, y=y: t["year"] == y)
    return out


def fmt_pct(x):
    return f"{x*100:+.2f}%"


def fmt_row(st):
    if st["n"] == 0:
        return "n=0"
    return f"n={st['n']} 승률={st['win']*100:.1f}% 평균={fmt_pct(st['avg'])} 합={fmt_pct(st['sum'])} MDD={st['mdd']*100:.1f}%"


def index_line(frames, key, label):
    df = frames.get(key)
    if df is None or getattr(df, "empty", True):
        return f"{label}: 없음"
    s = df["Close"].dropna()
    if isinstance(s.index, pd.DatetimeIndex) and s.index.tz is not None:
        s.index = s.index.tz_localize(None)

    def ret(since):
        part = s[s.index >= pd.Timestamp(since)]
        if len(part) < 2:
            return None
        return float(part.iloc[-1] / part.iloc[0] - 1)

    a, b = ret("2022-01-01"), ret("2024-01-01")
    return f"{label}: 2022년 이후 {fmt_pct(a) if a is not None else '-'} / 2024년 이후 {fmt_pct(b) if b is not None else '-'}"


def choose(cells, market):
    """사전 등록 규칙. 점수가 같으면 보유가 짧고 손절이 넓은 쪽(과최적화 완화용 동점 규칙)."""
    best = None
    for cell in cells:
        mode = cell["mode"]
        if market == "KR":
            use_aff = True
        else:
            use_aff = mode == "late_close"
        st = cell["aff" if use_aff else "full"]
        early, late = st["early"], st["late"]
        if early["n"] < 30 or late["n"] < 30:
            continue
        if early["avg"] <= 0 or late["avg"] <= 0:
            continue
        score = min(early["avg"], late["avg"])
        rank = (score, -cell["hold"], cell["stop"])
        if best is None or rank > best[0]:
            best = (rank, cell, use_aff, score)
    return best


def hourly_note(symbols_us):
    """미국 시간봉으로 시가 vs 개장+약 1시간 vs 마감 1시간 전 진입가 차이. 실패하면 이유만."""
    import yfinance as yf
    # 1시간봉은 약 730일. 신호는 일봉 돌파가 아니라, 같은 날 시가 대비 각 시각 가격의 평균 차이만 봐요.
    tickers = [s[3] for s in symbols_us][:40]
    try:
        df = yf.download(tickers, period="730d", interval="1h", auto_adjust=True, threads=True,
                         progress=False, group_by="ticker")
    except Exception as e:
        return f"시간봉을 받지 못했어요: {type(e).__name__}"
    if df is None or len(df) == 0:
        return "시간봉이 비었어요."
    # 바 시각 확인
    if not isinstance(df.columns, pd.MultiIndex):
        return "시간봉 형식이 예상과 달라 집계하지 않았어요."
    sample = None
    for t in tickers:
        if t in df.columns.get_level_values(0):
            sample = df[t].dropna(how="all")
            if len(sample):
                break
    if sample is None:
        return "시간봉 표본이 없어요."
    hours = sorted({ts.hour for ts in sample.index[:400]})
    # yfinance 미국 1시간봉은 보통 9,10,11,...15 (시작 시각). 9시대 시가, 10시대(개장+30~90), 15시대(마감 1시간).
    gaps = []
    for t in tickers:
        if t not in set(df.columns.get_level_values(0)):
            continue
        sub = df[t].dropna(subset=["Open"])
        if sub.empty:
            continue
        sub = sub.copy()
        sub["day"] = sub.index.date
        for day, g in sub.groupby("day"):
            by_h = {ts.hour: float(px) for ts, px in zip(g.index, g["Open"])}
            if 9 not in by_h or by_h[9] <= 0:
                continue
            base = by_h[9]
            rec = {"d10": (by_h[10] / base - 1) if 10 in by_h else None,
                   "d15": (by_h[15] / base - 1) if 15 in by_h else None}
            gaps.append(rec)
    if not gaps:
        return f"시간봉 시각 목록 {hours}. 9시 시가 기준으로 비교할 봉이 없었어요."
    d10 = [g["d10"] for g in gaps if g["d10"] is not None]
    d15 = [g["d15"] for g in gaps if g["d15"] is not None]
    def avg(xs):
        return float(np.mean(xs)) if xs else None
    return (
        f"미국 1시간봉(최근 약 2년, 유동성 표본 {len(tickers)}종목, 봉 시각 {hours}). "
        f"9시 봉 시가 대비 10시 봉 시가 평균 {fmt_pct(avg(d10)) if d10 else '-'} (n={len(d10)}), "
        f"15시 봉 시가 평균 {fmt_pct(avg(d15)) if d15 else '-'} (n={len(d15)}). "
        f"일봉 백테스트의 '시가'와 '개장+30분'은 이 차이만큼 어긋날 수 있어요. "
        f"30분봉은 최근 60일만 열려 있어 쓰지 않았어요."
    )


def main():
    import socket
    socket.setdefaulttimeout(30)
    t0 = time.time()
    print("start", flush=True)
    symbols = build_universes()
    frames = download(symbols)
    fx_map = fx_table(frames.get("__FX__"))
    print("fx days", len(fx_map))
    bags = collect_candidates(symbols, frames, fx_map)
    lines = []
    lines.append("토스 주식봇 백테스트")
    lines.append(f"생성 {datetime.now().isoformat(timespec='minutes')}  데이터 {START} ~ {END} (진입은 2022-01-01 이후)")
    lines.append("비용 KR 왕복 0.23% (수수료 0.015%×2 + 매도세 0.20%). US 기본 왕복 0.40% (수수료 0.1%×2 + 환율 0.20%).")
    lines.append("가혹 US 1.00% 는 참고만. 칸 선택에 쓰지 않아요.")
    lines.append("유니버스: 코스피200(네이버 구성) + 코스닥 시총 상위 150 보통주(공식 코스닥150 목록은 받지 못함) / S&P500∪나스닥100.")
    lines.append("생존 편향 있음(지금 편입 종목의 과거만). 하루 2종목, 동시 2종목.")
    lines.append("같은 봉에서 손절과 익절이 같이 닿으면 손절 우선. 갭은 시가에 청산.")
    lines.append(index_line(frames, "__KS11__", "코스피"))
    lines.append(index_line(frames, "__GSPC__", "S&P500"))
    lines.append(index_line(frames, "__IXIC__", "나스닥종합"))
    lines.append("")

    chosen = {}
    all_cells = {"KR": [], "US": []}
    for market, cost in (("KR", KR_COST), ("US", US_COST)):
        lines.append(f"===== {market} =====")
        for style in ("volume_surge", "pullback"):
            for mode in ("next_open", "late_close"):
                cands = [c for c in bags[(style, mode)] if c["market"] == market]
                for hold in HOLDS:
                    for stop in STOPS:
                        for tp in TPS:
                            full_tr = simulate_cell(cands, stop, tp, hold, mode, cost, False)
                            # 1주 예산 시뮬레이션은 비싼 종목이 슬롯을 차지하지 않게 따로 돌려요.
                            aff_only = simulate_cell(cands, stop, tp, hold, mode, cost, True)
                            cell = {
                                "market": market, "style": style, "mode": mode, "hold": hold,
                                "stop": stop, "tp": tp,
                                "full": split_stats(full_tr),
                                "aff": split_stats(aff_only),
                                "full_trades": full_tr,
                                "aff_trades": aff_only,
                            }
                            all_cells[market].append(cell)
        # 표
        lines.append("style mode hold stop tp | 전체 2022+ | 1주가능 2022+ | 전기간(22-23) | 후기간(24+) | 선택기준")
        ranked = []
        for cell in all_cells[market]:
            use_aff = True if market == "KR" else cell["mode"] == "late_close"
            st = cell["aff" if use_aff else "full"]
            ranked.append((min(st["early"]["avg"], st["late"]["avg"]) if st["early"]["n"] and st["late"]["n"] else -9, cell, use_aff, st))
        ranked.sort(key=lambda x: -x[0])
        for score, cell, use_aff, st in ranked:
            tag = "AFF" if use_aff else "FULL"
            lines.append(
                f"{cell['style']} {cell['mode']} h={cell['hold']} sl={cell['stop']:.0%} tp={cell['tp']:.0%} | "
                f"전체 {fmt_row(cell['full']['full'])} | 1주 {fmt_row(cell['aff']['full'])} | "
                f"22-23 {fmt_row(st['early'])} | 24+ {fmt_row(st['late'])} | {tag} min={fmt_pct(score) if score > -1 else '-'}"
            )
        pick = choose(all_cells[market], market)
        lines.append("")
        if pick is None:
            lines.append(f"{market}: 선택 규칙을 통과한 칸이 없어요 (두 기간 모두 거래 30건 이상이고 평균 플러스).")
            chosen[market] = None
        else:
            _rank, cell, use_aff, score = pick
            st = cell["aff" if use_aff else "full"]
            chosen[market] = {"cell": cell, "use_aff": use_aff, "score": score, "stats": st}
            lines.append(
                f"{market} 선택: {cell['style']} {cell['mode']} 보유 {cell['hold']}일 "
                f"손절 {cell['stop']:.0%} 익절 {cell['tp']:.0%} "
                f"({'1주 예산 안' if use_aff else '전체(금액주문 포함)'})"
            )
            lines.append(f"  전기간 {fmt_row(st['early'])}")
            lines.append(f"  2024년 이후 {fmt_row(st['late'])}")
            lines.append(f"  전체 {fmt_row(st['full'])}  MDD {st['full']['mdd']*100:.1f}%")
            for y in ("2022", "2023", "2024", "2025", "2026"):
                lines.append(f"  {y}: {fmt_row(st[y])}")
            # 가혹 비용은 같은 청산가에 비용만 더함 (미국만 의미 있음)
            if market == "US":
                trades = cell["aff_trades"] if use_aff else cell["full_trades"]
                harsh = []
                for t in trades:
                    # net = gross - US_COST, gross = net + US_COST
                    gross = t["net"] + US_COST
                    harsh.append({**t, "net": gross - US_COST_HARSH})
                hs = split_stats(harsh)
                lines.append(f"  가혹비용(왕복 1.00%) 2024년 이후 {fmt_row(hs['late'])} / 전기간 {fmt_row(hs['early'])}")
        # baseline 칸 명시
        base = next(c for c in all_cells[market]
                    if c["style"] == "volume_surge" and c["mode"] == "next_open" and c["hold"] == 3 and c["stop"] == 0.05 and c["tp"] == 0.08)
        use_aff = True if market == "KR" else False
        bst = base["aff" if use_aff else "full"]
        lines.append(
            f"  사전등록 BASELINE (거래량2배·20일돌파·다음날시가·3일·-5%·+8%) "
            f"{'1주' if use_aff else '전체'}: 22-23 {fmt_row(bst['early'])} | 24+ {fmt_row(bst['late'])}"
        )
        lines.append("")

    lines.append(hourly_note([s for s in symbols if s[1] == "US"]))
    lines.append("")
    lines.append("과최적화: 시장마다 2×2×4×2×3=96칸을 같은 데이터에서 비교했어요. 규칙을 미리 적어도, 그 규칙을 통과한 최댓값은 아직 같은 표본의 최댓값이에요. 2022–2023 과 2024년을 둘 다 요구한 것은 한 구간에만 맞는 칸을 버리려는 장치이지, 미래 수익을 보장하지 않아요.")
    lines.append("실전 2주는 이 칸이 비용과 슬리피지 뒤에도 남는지 보는 기간이에요. 기본은 dry_run 일지이고, 수익을 약속하지 않아요.")
    lines.append(f"소요 {time.time()-t0:.0f}초")

    text = "\n".join(lines) + "\n"
    out = os.path.join(HERE, "results.txt")
    with open(out, "w", encoding="utf-8") as f:
        f.write(text)
    # 선택 칸의 거래 (비밀 없음)
    for market, info in chosen.items():
        if not info:
            continue
        cell = info["cell"]
        trades = cell["aff_trades"] if info["use_aff"] else cell["full_trades"]
        path = os.path.join(HERE, f"trades_{market}.txt")
        with open(path, "w", encoding="utf-8") as f:
            f.write("entry exit symbol net why\n")
            for t in trades:
                if t["year"] < 2024:
                    continue
                f.write(f"{t['entry']} {t['exit']} {t['symbol']} {t['net']*100:.3f} {t['why']}\n")
    meta = {}
    for market, info in chosen.items():
        if not info:
            meta[market] = None
            continue
        c = info["cell"]
        meta[market] = {
            "style": c["style"], "mode": c["mode"], "hold": c["hold"], "stop": c["stop"], "tp": c["tp"],
            "use_aff": info["use_aff"],
            "window": {"next_open": "kr_morning" if market == "KR" else "us_open30",
                       "late_close": "kr_afternoon" if market == "KR" else "us_preclose"}[c["mode"]],
            "late_avg": info["stats"]["late"]["avg"],
            "early_avg": info["stats"]["early"]["avg"],
            "late_n": info["stats"]["late"]["n"],
            "early_n": info["stats"]["early"]["n"],
            "late_win": info["stats"]["late"]["win"],
            "mdd": info["stats"]["full"]["mdd"],
        }
    with open(os.path.join(HERE, "chosen.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    print(text)
    print("CHOSEN", json.dumps(meta, ensure_ascii=False))


if __name__ == "__main__":
    main()
