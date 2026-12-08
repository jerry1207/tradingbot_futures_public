"""한국·미국 정규장 시각. 타임존은 KST 로 받고, 미국은 서머타임(EDT/EST)을 구분해요.

KRX 정규장 09:00–15:30 KST.
미국 정규장: 겨울(EST) 23:30–06:00 KST, 여름(EDT) 22:30–05:00 KST.
토스 장 캘린더가 있으면 그 값(휴장일은 regularMarket/integrated 가 null)을 우선해요.
"""
from datetime import date, datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))

# 진입 창. 미국은 정규장 시작/종료에서 분으로 떨어져 계산해요 (서머타임이 바뀌어도 유지).
WINDOWS = {
    "kr_morning": {"market": "KR", "clock": "kst", "start": (9, 30), "end": (10, 30)},
    "kr_afternoon": {"market": "KR", "clock": "kst", "start": (14, 30), "end": (15, 0)},
    "us_open30": {"market": "US", "minutes_after_open": 30, "length_min": 30},
    "us_preclose": {"market": "US", "minutes_before_close": 60, "length_min": 30},
}


def nth_sunday(year, month, n):
    d = date(year, month, 1)
    first = 1 + (6 - d.weekday()) % 7
    return date(year, month, first + 7 * (n - 1))


def us_dst(dt_utc):
    """True 면 미국 동부 서머타임(EDT, UTC-4). 3월 둘째 일요일 07:00 UTC ~ 11월 첫째 일요일 06:00 UTC."""
    y = dt_utc.year
    start = nth_sunday(y, 3, 2)
    end = nth_sunday(y, 11, 1)
    start_utc = datetime(y, start.month, start.day, 7, tzinfo=timezone.utc)
    end_utc = datetime(y, end.month, end.day, 6, tzinfo=timezone.utc)
    return start_utc <= dt_utc.astimezone(timezone.utc) < end_utc


def as_kst(now):
    if now.tzinfo is None:
        return now.replace(tzinfo=KST)
    return now.astimezone(KST)


def _parse_iso(s):
    if not s:
        return None
    return datetime.fromisoformat(s)


def kr_regular_bounds(now, calendar=None):
    """정규장 (start, end) KST. 휴장이면 None."""
    now = as_kst(now)
    if calendar:
        today = (calendar or {}).get("today") or {}
        integrated = today.get("integrated")
        if not integrated:
            return None
        reg = integrated.get("regularMarket")
        if not reg:
            return None
        return _parse_iso(reg.get("startTime")), _parse_iso(reg.get("endTime"))
    if now.weekday() >= 5:
        return None
    start = now.replace(hour=9, minute=0, second=0, microsecond=0)
    end = now.replace(hour=15, minute=30, second=0, microsecond=0)
    return start, end


def us_regular_bounds(now, calendar=None):
    """정규장 (start, end) KST. 자정을 넘어요. 휴장이면 None.

    캘린더의 today.regularMarket 은 '오늘 날짜의 미국 거래일' 이라, 자정 넘은 새벽(KST)은
    전 거래일의 regularMarket 에 속할 수 있어요. 둘 다 보고 지금이 들어가면 그 구간을 써요.
    """
    now = as_kst(now)
    if calendar:
        spans = []
        for key in ("previousBusinessDay", "today", "nextBusinessDay"):
            day = calendar.get(key) or {}
            reg = day.get("regularMarket")
            if not reg:
                continue
            spans.append((_parse_iso(reg.get("startTime")), _parse_iso(reg.get("endTime"))))
        for start, end in spans:
            if start and end and start <= now < end:
                return start, end
        # 캘린더를 받았으면 로컬 추측으로 넘어가지 않아요. 휴장·세션 밖은 둘 다 None.
        return None
    if us_dst(now.astimezone(timezone.utc)):
        # 여름 22:30–05:00. 05:00 이전은 전날 22:30 에 시작한 세션.
        if now.hour < 5 or (now.hour == 5 and now.minute == 0 and now.second == 0):
            start = (now - timedelta(days=1)).replace(hour=22, minute=30, second=0, microsecond=0)
            end = now.replace(hour=5, minute=0, second=0, microsecond=0)
        else:
            start = now.replace(hour=22, minute=30, second=0, microsecond=0)
            end = (now + timedelta(days=1)).replace(hour=5, minute=0, second=0, microsecond=0)
        if start <= now < end:
            return start, end
        return None
    # 겨울 23:30–06:00
    if now.hour < 6 or (now.hour == 6 and now.minute == 0 and now.second == 0):
        start = (now - timedelta(days=1)).replace(hour=23, minute=30, second=0, microsecond=0)
        end = now.replace(hour=6, minute=0, second=0, microsecond=0)
    else:
        start = now.replace(hour=23, minute=30, second=0, microsecond=0)
        end = (now + timedelta(days=1)).replace(hour=6, minute=0, second=0, microsecond=0)
    # 주말: 금요일 밤에 시작한 세션(토요일 새벽)은 허용, 토요일 밤·일요일은 제외.
    session_day = start.weekday()
    if session_day >= 5:
        return None
    if start <= now < end:
        return start, end
    return None


def in_regular_session(market, now, calendar=None):
    bounds = kr_regular_bounds(now, calendar) if market == "KR" else us_regular_bounds(now, calendar)
    if not bounds or not bounds[0] or not bounds[1]:
        return False
    now = as_kst(now)
    return bounds[0] <= now < bounds[1]


def window_bounds(name, now, calendar=None):
    """진입 창 (start, end) KST. 정규장 밖이면 None."""
    spec = WINDOWS[name]
    now = as_kst(now)
    if spec["market"] == "KR":
        if not in_regular_session("KR", now, calendar if spec["market"] == "KR" else None):
            # 창 자체는 날짜만 맞으면 계산하고, 호출자가 정규장 여부를 따로 봐요.
            pass
        sh, sm = spec["start"]
        eh, em = spec["end"]
        start = now.replace(hour=sh, minute=sm, second=0, microsecond=0)
        end = now.replace(hour=eh, minute=em, second=0, microsecond=0)
        return start, end
    bounds = us_regular_bounds(now, calendar)
    if not bounds:
        # 세션 밖에서도 '오늘 세션이 몇 시였는지'는 폴백 시계로 계산할 수 있게, 가장 가까운 세션을 만들어요.
        bounds = _us_fallback_span_containing_or_next(now)
    if not bounds or not bounds[0]:
        return None
    open_, close = bounds
    if "minutes_after_open" in spec:
        start = open_ + timedelta(minutes=spec["minutes_after_open"])
        end = start + timedelta(minutes=spec["length_min"])
    else:
        end = close - timedelta(minutes=spec["minutes_before_close"] - spec["length_min"])
        start = close - timedelta(minutes=spec["minutes_before_close"])
    return start, end


def _us_fallback_span_containing_or_next(now):
    """캘린더 없이, now 가 들어 있는 정규장. 없으면 다음 평일 세션."""
    now = as_kst(now)
    for extra in range(0, 5):
        day = (now + timedelta(days=extra - 1)).date()
        summer = us_dst(datetime(day.year, day.month, day.day, 18, tzinfo=timezone.utc))
        start = datetime(day.year, day.month, day.day, 22 if summer else 23, 30, tzinfo=KST)
        end = start + timedelta(hours=6, minutes=30)
        if start.weekday() >= 5:
            continue
        if start <= now < end or (extra > 0 and end > now and now < start and extra >= 1):
            if start <= now < end:
                return start, end
    for extra in range(0, 6):
        day = (now + timedelta(days=extra)).date()
        summer = us_dst(datetime(day.year, day.month, day.day, 18, tzinfo=timezone.utc))
        start = datetime(day.year, day.month, day.day, 22 if summer else 23, 30, tzinfo=KST)
        end = start + timedelta(hours=6, minutes=30)
        if start.weekday() >= 5:
            continue
        if end > now:
            return start, end
    return None


def in_window(name, now, calendar=None):
    span = window_bounds(name, now, calendar)
    if not span:
        return False
    now = as_kst(now)
    if not (span[0] <= now < span[1]):
        return False
    market = WINDOWS[name]["market"]
    return in_regular_session(market, now, calendar)


def amount_order_allowed(now, calendar=None):
    """미국 금액주문·소수점 수량은 정규장 시작~종료 1시간 전만. 그 외는 422."""
    bounds = us_regular_bounds(now, calendar)
    if not bounds:
        return False
    now = as_kst(now)
    return bounds[0] <= now < (bounds[1] - timedelta(hours=1))


def holding_days_inclusive(opened_on, today):
    """진입일 포함 평일 수. 캘린더 휴장은 빼지 못해요(폴백). 진입 당일이 1."""
    if isinstance(opened_on, datetime):
        opened_on = opened_on.date()
    if isinstance(today, datetime):
        today = today.date()
    if today < opened_on:
        return 0
    n = 0
    d = opened_on
    while d <= today:
        if d.weekday() < 5:
            n += 1
        d += timedelta(days=1)
    return n
