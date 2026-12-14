"""Free, regular-session US equity daily bars, as traded. The free dated range is two years."""
import calendar
import threading
import time
from datetime import date, datetime
from urllib.parse import quote, urlencode
from zoneinfo import ZoneInfo

from app.sources import DAY, DataError, download, iso, number, recent_epoch, unavailable

BASE = "https://getmarkethistory.com/api/v1/bars/stocks/us/"
NEW_YORK = ZoneInfo("America/New_York")
MONTHS = {"1mo": 1, "3mo": 3, "6mo": 6, "1y": 12, "2y": 24, "5y": 60}
_range_lock = threading.Lock()
_next_range = 0.0


def start_date(today, months):
    year, month = divmod(today.year * 12 + today.month - 1 - months, 12)
    return date(year, month + 1, min(today.day, calendar.monthrange(year, month + 1)[1]))


def reserve_range():
    # Other requests can still use the documented newest-100-bars preview.
    global _next_range
    with _range_lock:
        now = time.monotonic()
        if now < _next_range:
            return False
        _next_range = now + 31
        return True


def daily_bars(url, params, symbol, now, start):
    raw = download(url, params=params)
    try:
        rows = raw["bars"]
        if not isinstance(rows, list) or raw.get("next_cursor") or raw["count"] != len(rows):
            raise ValueError("Incomplete response")
        bars = []
        gaps = 0
        previous = None
        for row in rows:
            stamp = datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00"))
            if stamp.tzinfo is None or row["symbol"] != symbol:
                raise ValueError("Unknown session or instrument")
            day = stamp.astimezone(NEW_YORK).date()
            if (previous and day <= previous) or day > now.date():
                raise ValueError("Unexpected date order")
            previous = day
            if day < start or (day == now.date() and now.hour < 16):
                continue
            if row["is_gap"] is not False or row["gap_fill_method"] != 0:
                gaps += 1
                continue
            o, h, low, c, v = (row[k] for k in ("open", "high", "low", "close", "volume"))
            if (not all(number(x) and x > 0 for x in (o, h, low, c)) or
                    low > min(o, c) or h < max(o, c) or not number(v) or v < 0 or int(v) != v):
                raise ValueError("Invalid OHLCV")
            bars.append(dict(time=day.isoformat(), open=o, high=h, low=low, close=c, volume=int(v)))
        if not bars:
            raise ValueError("No observed completed sessions")
        return bars, gaps
    except (KeyError, IndexError, AttributeError, ValueError, OverflowError, TypeError) as exc:
        raise unavailable(url) from exc


def period_bars(bars, interval):
    if interval == "1d":
        return bars
    groups = []
    last_key = None
    for bar in bars:
        day = date.fromisoformat(bar["time"])
        key = day.isocalendar()[:2] if interval == "1wk" else (day.year, day.month)
        if key != last_key:
            groups.append(bar.copy())
            last_key = key
        else:
            bucket = groups[-1]
            bucket.update(high=max(bucket["high"], bar["high"]), low=min(bucket["low"], bar["low"]),
                          close=bar["close"], volume=bucket["volume"] + bar["volume"])
    return groups


def read_market_history(symbol, period, interval, name, instrument):
    url = BASE + quote(instrument, safe="") + "/1d"
    now = datetime.now(NEW_YORK)
    months = MONTHS[period]
    start = start_date(now.date(), min(months, 24))
    preview = {"format": "json"}
    # Keep the small, independently usable preview if the dated download is throttled.
    bars = []
    preview_error = None
    try:
        bars, gaps = daily_bars(url, preview, instrument, now, start)
    except DataError as exc:
        if exc.detail.get("upstreamStatus") == 429:
            raise
        preview_error = exc
    used_params = preview
    if (not bars or months > 3) and reserve_range():
        dated = {**preview, "start": start.isoformat(), "end": now.date().isoformat()}
        try:
            ranged, ranged_gaps = daily_bars(url, dated, instrument, now, start)
            if not bars or (ranged[0]["time"] <= bars[0]["time"] and ranged[-1]["time"] >= bars[-1]["time"]):
                bars, gaps, used_params = ranged, ranged_gaps, dated
        except DataError:
            if not bars:
                raise
    if not bars:
        raise preview_error or unavailable(url)
    last = bars[-1]
    # Daily data carries a trading date, not an exchange-reported time of the last trade.
    session = datetime.combine(date.fromisoformat(last["time"]), datetime.min.time(), NEW_YORK)
    if not recent_epoch(session.timestamp(), 5 * DAY):
        raise DataError("stale_quote", "대체 제공처의 일봉 기준일이 유효 기간을 벗어났습니다.", url, asOf=last["time"])
    prev = bars[-2]["close"] if len(bars) > 1 and not gaps else None
    close = last["close"]
    fetched = time.time()
    source = {"source": url + "?" + urlencode(used_params), "provider": "Market History",
              "providerSymbol": instrument,
              "quoteKind": "daily_close", "asOf": last["time"], "fetchedAt": iso(fetched),
              "period": period, "interval": interval, "chartFrom": bars[0]["time"], "chartThrough": last["time"]}
    if months > 24 or (used_params == preview and months > 3):
        source["limitedHistory"] = True
    return {"overview": {"symbol": symbol, "name": name, "currency": "USD", "currentPrice": close,
                         "previousClose": prev, "change": round(close-prev, 6) if prev else None,
                         "changePct": round((close/prev-1)*100, 2) if prev else None,
                         "dayHigh": last["high"], "dayLow": last["low"],
                         "fiftyTwoWeekHigh": None, "fiftyTwoWeekLow": None,
                         "isDbCached": False, "cacheAgeSeconds": 0},
            "chartBars": period_bars(bars, interval), "incompleteBars": gaps, "splitDates": None,
            "priceSource": source, "quoteTime": session.timestamp(), "fetchedAt": fetched}
