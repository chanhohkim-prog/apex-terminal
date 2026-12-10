import logging
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from urllib.parse import quote, urlsplit
from zoneinfo import ZoneInfo

from app.database import get_bundle_from_db, save_bundle_to_db
from app.listings import validate_symbol
from app.sources import DAY, DataError, download, iso, number, recent_epoch, unavailable

CHART = "https://query1.finance.yahoo.com/v8/finance/chart/"
NEWS = "https://query1.finance.yahoo.com/v1/finance/search"
DB_CACHE_TTL_SECONDS = 300
EXCHANGE_TZ = ZoneInfo("America/New_York")
GLOBAL_INDICES = {"^GSPC": "S&P 500", "^IXIC": "NASDAQ", "^DJI": "DOW JONES",
                  "^VIX": "VIX VOLATILITY", "^TNX": "US 10Y YIELD", "BTC-USD": "BITCOIN"}
_indices = None
log = logging.getLogger(__name__)


def market_date(epoch, tz=EXCHANGE_TZ):
    return datetime.fromtimestamp(epoch, tz).date().isoformat()


def price(value):
    return value if number(value) and value > 0 else None


def read_chart(symbol, period, interval):
    url = CHART + quote(symbol, safe="")
    raw = download(url, params={"range": period, "interval": interval, "events": "splits"})
    try:
        result = raw["chart"]["result"][0]
        meta = result["meta"]
        current = price(meta["regularMarketPrice"])
        as_of = meta["regularMarketTime"]
        if (meta["symbol"] != symbol or meta["dataGranularity"] != interval
                or not current or not number(as_of) or as_of <= 0):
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
        for i, epoch in enumerate(times):
            if not number(epoch) or epoch <= 0 or epoch > time.time() or (i and epoch <= times[i-1]):
                raise ValueError("Invalid chart timestamp")
            date = market_date(epoch, tz)
            if date > day:
                raise ValueError("Bar after quote date")
            if interval == "1d" and date < day:
                prior_closes.append(price(quotes["close"][i]))
            o, h, low, c, v = (quotes[k][i] for k in fields)
            if any(price(x) is None for x in (o, h, low, c)) or not number(v) or v < 0 or int(v) != v:
                continue
            if low > min(o, c) or h < max(o, c) or (bars and date <= bars[-1]["time"]):
                raise ValueError("Inconsistent chart bar")
            bars.append(dict(time=date, open=o, high=h, low=low, close=c, volume=int(v)))
        if bars and times and bars[-1]["time"] != market_date(times[-1], tz):
            raise DataError("insufficient_history", "최신 봉의 OHLCV가 불완전합니다.", url, 422)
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
        for field in ("sector", "industry", "marketCap", "peRatio", "forwardPE", "pegRatio", "beta",
                      "dividendYield", "targetMeanPrice", "recommendationKey", "numberOfAnalystOpinions"):
            overview[field] = None
        return {"overview": overview, "chartBars": bars, "incompleteBars": len(times) - len(bars), "splitDates": split_dates, "quoteTime": as_of, "fetchedAt": now,
                "priceSource": {"source": url, "asOf": iso(as_of), "fetchedAt": iso(now),
                                "period": period, "interval": interval}}
    except (KeyError, IndexError, TypeError, AttributeError, ValueError, OverflowError, OSError) as exc:
        raise unavailable(url) from exc


def fetch_ticker_bundle(symbol, range_period="1y", force_refresh=False, interval="1d"):
    symbol, listing = validate_symbol(symbol, force_refresh)
    if range_period not in ("1mo", "3mo", "6mo", "1y", "2y", "5y") or interval not in ("1d", "1wk", "1mo"):
        raise DataError("invalid_period", "조회 기간 또는 간격을 확인해 주세요.", CHART, 422)
    try:
        cached = get_bundle_from_db(symbol, range_period, interval)
    except (ValueError, sqlite3.Error):
        log.exception("Could not read price cache")
        cached = None
    fresh = cached and recent_epoch(cached["fetchedAt"], DB_CACHE_TTL_SECONDS)
    if fresh and not force_refresh:
        bundle = cached
        bundle["overview"].update(isDbCached=True, cacheAgeSeconds=round(time.time()-cached["fetchedAt"], 1))
    else:
        try:
            bundle = read_chart(symbol, range_period, interval)
        except DataError as exc:
            if cached and not fresh and exc.detail["code"] == "provider_unavailable":
                raise DataError("stale_cache", "시세 갱신에 실패했고 저장된 시세가 만료되었습니다.",
                                cached["priceSource"]["source"], asOf=cached["priceSource"]["asOf"],
                                fetchedAt=cached["priceSource"]["fetchedAt"], cause=exc.detail["code"]) from exc
            raise
    if not recent_epoch(bundle["quoteTime"], 5 * DAY):
        raise DataError("stale_quote", "제공처의 최근 시세가 유효 기간을 벗어났습니다.",
                        bundle["priceSource"]["source"], asOf=bundle["priceSource"]["asOf"])
    if bundle["overview"]["currency"] != "USD":
        raise DataError("unsupported_currency", "USD 시세만 분석할 수 있습니다.", CHART, 422)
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
