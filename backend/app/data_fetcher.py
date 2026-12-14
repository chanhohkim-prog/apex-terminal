import logging
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from urllib.parse import quote, urlsplit
from zoneinfo import ZoneInfo

from app.database import get_bundle_from_db, save_bundle_to_db
from app.listings import validate_symbol
from app.market_history import read_market_history
from app.sources import DAY, DataError, download, iso, number, recent_epoch, unavailable

CHART = "https://query1.finance.yahoo.com/v8/finance/chart/"
NEWS = "https://query1.finance.yahoo.com/v1/finance/search"
DB_CACHE_TTL_SECONDS = 300
EXCHANGE_TZ = ZoneInfo("America/New_York")
GLOBAL_INDICES = {"^GSPC": "S&P 500", "^IXIC": "NASDAQ", "^DJI": "DOW JONES",
                  "^VIX": "VIX VOLATILITY", "^TNX": "US 10Y YIELD", "BTC-USD": "BITCOIN"}
_indices = None
_yahoo_chart_retry_at = 0.0
log = logging.getLogger(__name__)


def market_date(epoch, tz=EXCHANGE_TZ):
    return datetime.fromtimestamp(epoch, tz).date().isoformat()


def price(value):
    return value if number(value) and value > 0 else None


def read_chart(symbol, period, interval):
    url = CHART + quote(symbol, safe="")
    global _yahoo_chart_retry_at
    if time.monotonic() < _yahoo_chart_retry_at:
        raise DataError("provider_unavailable", "Yahoo Finance 호출 제한 대기 중입니다.", url, upstreamStatus=429)
    params = {"range": period, "interval": interval, "events": "splits"}
    try:
        raw = download(url, params=params)
    except DataError as exc:
        if exc.detail.get("upstreamStatus") == 429:
            _yahoo_chart_retry_at = time.monotonic() + max(1, exc.detail.get("retryAfterSeconds", 60))
        raise
    try:
        result = raw["chart"]["result"][0]
        meta = result["meta"]
        current = price(meta["regularMarketPrice"])
        as_of = meta["regularMarketTime"]
        if (meta["symbol"] != symbol or meta["dataGranularity"] != interval
                or not meta.get("currency") or not current or not number(as_of) or as_of <= 0):
            raise ValueError("Invalid quote")
        times = result["timestamp"]
        quotes = result["indicators"]["quote"][0]
        fields = ("open", "high", "low", "close", "volume")
        if not isinstance(times, list) or any(len(quotes[k]) != len(times) for k in fields):
            raise ValueError("Unaligned OHLCV arrays")
        tz = ZoneInfo(meta["exchangeTimezoneName"])
        bars = []
        # The chartPreviousClose field refers to the start of the requested range.
        # Only the immediately preceding daily session can supply the daily change.
        prev = price(meta.get("previousClose"))
        day = market_date(as_of, tz)
        prior_closes = []
        close_from_quote = False
        regular = (meta.get("currentTradingPeriod") or {}).get("regular") or {}
        session_end = regular.get("end")
        session_start = regular.get("start")
        for i, epoch in enumerate(times):
            if not number(epoch) or epoch <= 0 or epoch > time.time() or (i and epoch <= times[i-1]):
                raise ValueError("Invalid chart timestamp")
            date = market_date(epoch, tz)
            if date > day:
                raise ValueError("Bar after quote date")
            if interval == "1d" and date < day:
                prior_closes.append(price(quotes["close"][i]))
            o, h, low, c, v = (quotes[k][i] for k in fields)
            # A final daily row can omit only the close while the same response already
            # contains the closing print. Bind it to the exchange's own session boundary.
            if (c is None and i == len(times) - 1 and interval == "1d" and date == day
                    and number(session_start) and number(session_end)
                    and session_start <= epoch < session_end <= time.time()
                    and market_date(session_end, tz) == day and 0 <= as_of - session_end <= 60
                    and price(low) and price(h) and low <= current <= h
                    and price(o) and number(v) and v >= 0 and int(v) == v):
                c = current
                close_from_quote = True
            if any(price(x) is None for x in (o, h, low, c)) or not number(v) or v < 0 or int(v) != v:
                continue
            if low > min(o, c) or h < max(o, c) or (bars and date <= bars[-1]["time"]):
                raise ValueError("Inconsistent chart bar")
            bars.append(dict(time=date, open=o, high=h, low=low, close=c, volume=int(v)))
        if prev is None and prior_closes:
            prev = prior_closes[-1]
        change = round(current - prev, 6) if prev else None
        splits = result.get("events", {}).get("splits", {})
        if not isinstance(splits, dict):
            raise ValueError("Invalid split data")
        split_dates = [market_date(event["date"], tz) for event in splits.values()]
        now = time.time()
        overview = {"symbol": symbol, "name": meta.get("shortName") or symbol,
                    "currency": meta["currency"], "currentPrice": current, "previousClose": prev,
                    "change": change, "changePct": round((current / prev - 1) * 100, 2) if prev else None,
                    "dayHigh": price(meta.get("regularMarketDayHigh")), "dayLow": price(meta.get("regularMarketDayLow")),
                    "fiftyTwoWeekHigh": price(meta.get("fiftyTwoWeekHigh")), "fiftyTwoWeekLow": price(meta.get("fiftyTwoWeekLow")),
                    "isDbCached": False, "cacheAgeSeconds": 0}
        source = {"source": url, "provider": "Yahoo Finance", "asOf": iso(as_of),
                  "fetchedAt": iso(now), "period": period, "interval": interval,
                  "chartFrom": bars[0]["time"] if bars else None, "chartThrough": bars[-1]["time"] if bars else None}
        if close_from_quote:
            source["lastBarCloseSource"] = "meta.regularMarketPrice"
        if interval == "1d" and (not bars or bars[-1]["time"] != day):
            source["awaitingLatestBar"] = True
        return {"overview": overview, "chartBars": bars, "incompleteBars": len(times) - len(bars),
                "splitDates": split_dates, "quoteTime": as_of, "fetchedAt": now, "priceSource": source}
    except (KeyError, IndexError, TypeError, AttributeError, ValueError, OverflowError, OSError) as exc:
        raise unavailable(url) from exc


def load_prices(symbol, period, interval, listing):
    primary = None
    primary_error = None
    try:
        primary = read_chart(symbol, period, interval)
        if not recent_epoch(primary["quoteTime"], 5 * DAY):
            raise DataError("stale_quote", "제공처의 최근 시세가 유효 기간을 벗어났습니다.",
                            primary["priceSource"]["source"], asOf=primary["priceSource"]["asOf"])
        # A newly listed or thinly traded warrant may have only a single
        # Yahoo point despite a longer, independently observed daily series.
        if (len(primary["chartBars"]) >= (2 if interval == "1d" else 1)
                and not primary["priceSource"].get("awaitingLatestBar")):
            return primary
    except DataError as exc:
        primary, primary_error = None, exc
    try:
        instrument = listing["marketHistorySymbol"]
        if not instrument:
            raise DataError("unverified_provider_symbol", "대체 제공처의 종목 코드를 확인할 수 없습니다.",
                            listing["source"], 422)
        backup = read_market_history(symbol, period, interval, listing["name"], instrument)
    except DataError as exc:
        if primary is not None:
            return primary  # The observed quote and earlier complete bars remain usable.
        primary_error.detail["fallback"] = exc.detail
        raise primary_error from exc
    if primary is not None and len(primary["chartBars"]) == 1 and not primary["priceSource"].get("awaitingLatestBar"):
        if (len(backup["chartBars"]) < 2 or backup["incompleteBars"]
                or backup["priceSource"]["asOf"] != market_date(primary["quoteTime"])
                or backup["overview"]["currentPrice"] != primary["overview"]["currentPrice"]):
            return primary
    if primary is not None and backup["priceSource"]["asOf"] < market_date(primary["quoteTime"]):
        # Keep the newer actual quote. Never splice two providers' OHLCV or replace it
        # with yesterday's close. If Yahoo supplied zero bars, use the labelled backup.
        if primary["chartBars"]:
            return primary
    return backup


def fetch_ticker_bundle(symbol, range_period="1y", force_refresh=False, interval="1d"):
    symbol, listing = validate_symbol(symbol, force_refresh)
    if range_period not in ("1mo", "3mo", "6mo", "1y", "2y", "5y") or interval not in ("1d", "1wk", "1mo"):
        raise DataError("invalid_period", "조회 기간 또는 간격을 확인해 주세요.", CHART, 422)
    try:
        cached = get_bundle_from_db(symbol, range_period, interval)
    except (ValueError, sqlite3.Error):
        log.exception("Could not read price cache")
        cached = None
    if cached and (cached["overview"]["symbol"] != symbol or
                   (cached["priceSource"].get("provider") == "Market History" and
                    cached["priceSource"].get("providerSymbol") != listing["marketHistorySymbol"])):
        cached = None
    ttl = DB_CACHE_TTL_SECONDS
    if cached and (cached["priceSource"].get("limitedHistory") or cached["priceSource"].get("awaitingLatestBar")):
        ttl = 30
    fresh = cached and recent_epoch(cached["fetchedAt"], ttl)
    if fresh and not force_refresh:
        bundle = cached
        bundle["overview"].update(isDbCached=True, cacheAgeSeconds=round(time.time()-cached["fetchedAt"], 1))
    else:
        try:
            bundle = load_prices(symbol, range_period, interval, listing)
        except DataError as exc:
            exc.detail.update(symbol=symbol, listing=listing)
            if cached and not fresh and exc.detail["code"] == "provider_unavailable":
                raise DataError("stale_cache", "시세 갱신에 실패했고 저장된 시세가 만료되었습니다.",
                                cached["priceSource"]["source"], asOf=cached["priceSource"]["asOf"],
                                fetchedAt=cached["priceSource"]["fetchedAt"], cause=exc.detail["code"],
                                symbol=symbol, listing=listing) from exc
            raise
    if not recent_epoch(bundle["quoteTime"], 5 * DAY):
        raise DataError("stale_quote", "제공처의 최근 시세가 유효 기간을 벗어났습니다.",
                        bundle["priceSource"]["source"], asOf=bundle["priceSource"]["asOf"],
                        symbol=symbol, listing=listing)
    if bundle["overview"]["currency"] != "USD":
        raise DataError("unsupported_currency", "USD 시세만 분석할 수 있습니다.", CHART, 422,
                        symbol=symbol, listing=listing)
    for field in ("sector", "industry", "marketCap", "peRatio", "forwardPE", "pegRatio", "beta",
                  "dividendYield", "targetMeanPrice", "recommendationKey", "numberOfAnalystOpinions"):
        bundle["overview"].setdefault(field, None)
    if not bundle["overview"]["isDbCached"]:
        try:
            save_bundle_to_db(bundle, range_period, interval)
        except sqlite3.Error:
            log.exception("Could not cache sourced prices")
    bundle["listing"] = listing
    return bundle


def fetch_single_index(symbol, name):
    try:
        bundle = read_chart(symbol, "5d", "1d")
        o = bundle["overview"]
        if recent_epoch(bundle["quoteTime"], 5 * DAY) and o["change"] is not None:
            return {"symbol": symbol, "name": name, "price": o["currentPrice"], "change": o["change"],
                    "changePct": o["changePct"], **bundle["priceSource"]}
    except DataError:
        pass
    return None


def get_market_indices():
    global _indices
    if _indices and recent_epoch(_indices[0], 30):
        return _indices[1]
    with ThreadPoolExecutor(max_workers=len(GLOBAL_INDICES)) as pool:
        results = list(pool.map(fetch_single_index, GLOBAL_INDICES, GLOBAL_INDICES.values()))
    _indices = time.time(), [item for item in results if item]
    return _indices[1]


def get_ticker_news(symbol):
    symbol, _ = validate_symbol(symbol)
    result = download(NEWS, params={"q": symbol, "newsCount": 12, "quotesCount": 0})
    if not isinstance(result, dict) or not isinstance(result.get("news"), list):
        raise unavailable(NEWS)
    items, links = [], set()
    for article in result["news"]:
        if not isinstance(article, dict):
            continue
        published = article.get("providerPublishTime")
        tickers = article.get("relatedTickers")
        title, publisher, link = (article.get(k) for k in ("title", "publisher", "link"))
        if not all(isinstance(x, str) and x.strip() for x in (title, publisher, link)):
            continue
        if not isinstance(tickers, list) or symbol not in tickers or not recent_epoch(published, 14 * DAY):
            continue
        try:
            url = urlsplit(link)
            if url.scheme not in ("https", "http") or not url.hostname or link in links:
                continue
        except ValueError:
            continue
        links.add(link)
        items.append({"title": title, "publisher": publisher, "link": link, "time": iso(published),
                      "source": NEWS})
    return items
