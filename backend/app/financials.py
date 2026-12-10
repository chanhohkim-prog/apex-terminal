"""Read comparable, USD-denominated fiscal-year observations from one SEC filing."""
import re
import time
from collections import Counter
from datetime import date, datetime, timedelta, timezone

from app.sources import DAY, DataError, download, iso, number, recent_epoch, unavailable

TICKERS = "https://www.sec.gov/files/company_tickers_exchange.json"
FACTS = "https://data.sec.gov/api/xbrl/companyfacts/CIK{:010d}.json"
REVENUE = ("RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet")
_fields = {"cashFromOperations": ("NetCashProvidedByUsedInOperatingActivities", "USD"),
           "capitalExpenditures": ("PaymentsToAcquirePropertyPlantAndEquipment", "USD"),
           "dilutedShares": ("WeightedAverageNumberOfDilutedSharesOutstanding", "shares"),
           "dilutedEPS": ("EarningsPerShareDiluted", "USD/shares")}
_issuers = None
_statements = {}


def insufficient(source, reason):
    return DataError("insufficient_fundamentals", reason, source, 422)


def issuer_for(symbol, force):
    global _issuers
    if not _issuers or force or not recent_epoch(_issuers[0], DAY):
        raw = download(TICKERS)
        try:
            fields = raw["fields"]
            ticker, cik = fields.index("ticker"), fields.index("cik")
            issuers = {r[ticker].upper().replace(".", "-"): int(r[cik]) for r in raw["data"] if r[ticker]}
            if not issuers:
                raise ValueError("Empty SEC mapping")
        except (TypeError, AttributeError, ValueError, KeyError, IndexError) as exc:
            raise unavailable(TICKERS) from exc
        _issuers = time.time(), issuers, Counter(issuers.values())
    _, issuers, counts = _issuers
    if symbol not in issuers or counts[issuers[symbol]] != 1:
        raise insufficient(TICKERS, "이 종목의 주당 재무 수치를 단일 SEC 발행사와 연결할 수 없습니다.")
    return issuers[symbol]


def parse_statement(raw, cik, url):
    if not isinstance(raw, dict) or raw.get("cik") != cik or not isinstance(raw.get("facts"), dict):
        raise unavailable(url)
    gaap = raw["facts"].get("us-gaap", {})
    today = datetime.now(timezone.utc).date()

    def facts(tag, unit):
        return [f for f in gaap.get(tag, {}).get("units", {}).get(unit, [])
                if f.get("form") in ("10-K", "10-K/A") and f.get("fp") == "FY"
                and f["filed"] <= today.isoformat() and number(f.get("val"))]

    def annual(f):
        return "start" in f and 350 <= (date.fromisoformat(f["end"]) - date.fromisoformat(f["start"])).days <= 380

    def select(records, end, start=None):
        values = {f["val"] for f in records if f["accn"] == accession and f["end"] == end
                  and f.get("start") == start}
        if len(values) != 1:
            raise insufficient(url, "같은 10-K 보고서에서 필수 재무 항목과 기간을 일치시킬 수 없습니다.")
        return values.pop()

    income = facts("NetIncomeLoss", "USD")
    annual_income = [f for f in income if annual(f)]
    if not annual_income:
        raise insufficient(url, "분석에 필요한 미국 회계기준 연간 10-K 재무정보가 부족합니다.")
    anchor = max(annual_income, key=lambda f: (f["end"], f["filed"], f["accn"]))
    start, end, accession = anchor["start"], anchor["end"], anchor["accn"]
    if not 0 <= (today - date.fromisoformat(end)).days <= 460:
        raise insufficient(url, "최근 회계연도의 10-K 재무정보가 없습니다.")
    previous_end = (date.fromisoformat(start) - timedelta(days=1)).isoformat()
    values = {key: select(facts(tag, unit), end, start) for key, (tag, unit) in _fields.items()}
    equity = facts("StockholdersEquity", "USD")
    values.update(netIncome=select(income, end, start), equity=select(equity, end),
                  previousEquity=select(equity, previous_end))
    for tag in REVENUE:
        revenue = [f for f in facts(tag, "USD") if f["accn"] == accession and annual(f)]
        previous_starts = {f["start"] for f in revenue if f["end"] == previous_end}
        if len(previous_starts) == 1 and any(f["end"] == end for f in revenue):
            values.update(revenue=select(revenue, end, start),
                          previousRevenue=select(revenue, previous_end, previous_starts.pop()))
            break
    if ("revenue" not in values or min(values["revenue"], values["previousRevenue"],
            values["dilutedShares"], values["equity"], values["previousEquity"]) <= 0
            or values["capitalExpenditures"] < 0):
        raise insufficient(url, "재무비율 산출에 필요한 매출·자본·주식 수를 확인할 수 없습니다.")
    if values["cashFromOperations"] <= values["capitalExpenditures"]:
        raise insufficient(url, "잉여현금흐름이 0 이하이므로 이 가치평가 모형을 적용할 수 없습니다.")
    return values, {"source": url, "issuerDirectory": TICKERS, "cik": cik, "accession": accession,
                    "filingUrl": f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}/{accession}-index.htm",
                    "asOf": end, "periodStart": start, "filed": anchor["filed"], "currency": "USD",
                    "fetchedAt": iso(time.time())}


def get_financials(symbol, listing, force=False):
    name = listing["name"].lower()
    if (not re.search(r"common stock|common shares|ordinary shares", name)
            or re.search(r"depositary|preferred|warrant|\bunits?\b", name)):
        raise insufficient(listing["source"], "이 증권에는 보통주 가치평가 모형을 적용할 수 없습니다.")
    cik = issuer_for(symbol, force)
    cached = _statements.get(cik)
    if cached and not force and recent_epoch(cached[0], 3600):
        return cached[1]
    url = FACTS.format(cik)
    try:
        raw = download(url)
    except DataError as exc:
        if exc.detail.get("upstreamStatus") == 404:
            raise insufficient(url, "SEC에 이 발행사의 XBRL 재무정보가 없습니다.") from exc
        raise
    try:
        result = parse_statement(raw, cik, url)
    except (ValueError, TypeError, AttributeError, KeyError, IndexError) as exc:
        raise unavailable(url) from exc
    _statements[cik] = time.time(), result
    return result
