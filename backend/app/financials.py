"""Read issuer-level SEC facts separately from eligibility for per-share valuation."""
import re
import time
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone

from app.filing_instance import fetch_filing_instance
from app.listings import classify_security
from app.sources import DAY, DataError, download, iso, number, recent_epoch, unavailable

TICKERS = "https://www.sec.gov/files/company_tickers_exchange.json"
FACTS = "https://data.sec.gov/api/xbrl/companyfacts/CIK{:010d}.json"
FORMS = {"10-K", "10-K/A", "20-F", "20-F/A", "40-F", "40-F/A"}
# Prefer total revenue over a narrower customer-contract subtotal when both exist.
TAGS = {
    "us-gaap": {
        "revenue": ("Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet"),
        "netIncome": ("NetIncomeLoss", "ProfitLoss"),
        "equity": ("StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"),
        "operatingIncome": ("OperatingIncomeLoss",),
        "cashFromOperations": ("NetCashProvidedByUsedInOperatingActivities",),
        "capitalExpenditures": ("PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets"),
        "dilutedShares": ("WeightedAverageNumberOfDilutedSharesOutstanding",),
        "dilutedEPS": ("EarningsPerShareDiluted",),
    },
    "ifrs-full": {
        "revenue": ("Revenue", "RevenueFromContractsWithCustomers"),
        "netIncome": ("ProfitLossAttributableToOwnersOfParent", "ProfitLoss"),
        "equity": ("EquityAttributableToOwnersOfParent", "Equity"),
        "operatingIncome": ("ProfitLossFromOperatingActivities",),
        "cashFromOperations": ("CashFlowsFromUsedInOperatingActivities",),
        "capitalExpenditures": ("PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities",),
    },
}
REQUIRED = {
    "revenue": "매출", "previousRevenue": "전년 매출", "netIncome": "순이익",
    "equity": "기말 자본", "previousEquity": "기초 자본", "cashFromOperations": "영업현금흐름",
    "capitalExpenditures": "자본적 지출", "dilutedShares": "희석주식 수", "dilutedEPS": "희석 EPS",
}
_issuers = None
_statements = {}


def insufficient(source, reason, **details):
    return DataError("insufficient_fundamentals", reason, source, 422, **details)


def issuer_info(symbol, force=False):
    """Resolve a unique issuer. Count distinct ticker aliases only once per CIK."""
    global _issuers
    if not _issuers or force or not recent_epoch(_issuers[0], DAY):
        raw = download(TICKERS)
        try:
            fields = raw["fields"]
            ticker, cik = fields.index("ticker"), fields.index("cik")
            issuers = defaultdict(set)
            for row in raw["data"]:
                if row[ticker]:
                    if not re.fullmatch(r"[0-9]{1,10}", str(row[cik])) or not int(row[cik]):
                        raise ValueError("Malformed SEC CIK")
                    issuers[row[ticker].strip().upper().replace(".", "-")].add(int(row[cik]))
            if not issuers:
                raise ValueError("Empty SEC mapping")
        except (TypeError, AttributeError, ValueError, KeyError, IndexError) as exc:
            raise unavailable(TICKERS) from exc
        _issuers = time.time(), issuers, Counter(c for ids in issuers.values() for c in ids)
    _, issuers, counts = _issuers
    candidates = issuers.get(symbol.upper().replace(".", "-"))
    if not candidates:
        raise insufficient(TICKERS, "SEC 발행사 목록에 이 티커와 연결되는 CIK가 없습니다.")
    if len(candidates) != 1:
        raise insufficient(TICKERS, "이 티커에 여러 SEC 발행사(CIK)가 연결되어 공시를 특정할 수 없습니다.")
    cik = next(iter(candidates))
    return cik, counts[cik]


def issuer_for(symbol, force=False):
    return issuer_info(symbol, force)[0]


def _annual_rows(facts, tags, today):
    for tag in tags:
        for unit, rows in facts.get(tag, {}).get("units", {}).items():
            for row in rows:
                if row.get("form") not in FORMS or row.get("fp") != "FY" or not number(row.get("val")):
                    continue
                if not re.fullmatch(r"[0-9]{10}-[0-9]{2}-[0-9]{6}", row.get("accn", "")):
                    continue
                end = date.fromisoformat(row["end"])
                if end > date.fromisoformat(row["filed"]) or row["filed"] > today.isoformat():
                    continue
                if "start" in row and not 350 <= (end - date.fromisoformat(row["start"])).days <= 380:
                    continue
                yield tag, unit, row


def _filing_url(cik, accession):
    return f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}/{accession}-index.htm"


def _extract(rows, tags, currency, start, end):
    previous_end = (date.fromisoformat(start) - timedelta(days=1)).isoformat()
    values, concepts = {}, {}

    def take(field, tag, unit, day, instant=False):
        matches = {(r.get("start"), r["val"]) for r in rows.get((tag, unit), ())
                   if r["end"] == day and ("start" not in r) == instant
                   and (instant or day == previous_end or r["start"] == start)}
        if not matches:
            return False
        if len(matches) == 1:
            values[field] = matches.pop()[1]
            concepts[field] = tag
        # A conflicting total must not fall through to a different, narrower concept.
        return True

    for field, options in tags.items():
        # Match owners' earnings with owners' equity, consolidated earnings with total equity.
        if field == "equity" and "netIncome" in concepts:
            options = (options[tags["netIncome"].index(concepts["netIncome"])],)
        unit = {"dilutedShares": "shares", "dilutedEPS": currency + "/shares"}.get(field, currency)
        for tag in options:
            if take(field, tag, unit, end, field == "equity"):
                if field == "revenue" and field in values:
                    take("previousRevenue", tag, currency, previous_end)
                if field == "equity" and field in values:
                    take("previousEquity", tag, currency, previous_end, True)
                break
    return values, concepts


def parse_statement(raw, cik, url, *, fetch_missing=None):
    """Select one annual filing and unit. Never backfill gaps from another accession."""
    if (not isinstance(raw, dict) or type(raw.get("cik")) is not int
            or raw["cik"] != cik or not isinstance(raw.get("facts"), dict)):
        raise unavailable(url)
    today = datetime.now(timezone.utc).date()
    facts = raw["facts"]
    reports = {}
    for taxonomy, tags in TAGS.items():
        anchors = tags["netIncome"] + tags["revenue"]
        for _, unit, row in _annual_rows(facts.get(taxonomy, {}), anchors, today):
            if "start" not in row or not re.fullmatch("[A-Z]{3}", unit):
                continue
            # Prior-year columns also carry fp=FY and the current accession. A number
            # from a full year before filing may be a comparative, never our anchor.
            if (date.fromisoformat(row["filed"]) - date.fromisoformat(row["end"])).days >= 350:
                continue
            key = row["end"], row["filed"], row["accn"], row["form"], row["start"], taxonomy
            reports.setdefault(key, set()).add(unit)
    # In some Company Facts responses only the cover page of the newest 20-F is tagged.
    covers = _annual_rows(facts.get("dei", {}), ("EntityCommonStockSharesOutstanding",), today)
    latest_filed = max((key[1] for key in reports), default="")
    newer = max((r for _, unit, r in covers if unit == "shares" and "start" not in r and r["filed"] > latest_filed
                 and not r["form"].endswith("/A")),
                key=lambda r: r["filed"], default=None)
    if newer:
        if (fetch_missing and newer["form"] in ("20-F", "40-F")
                and (today - date.fromisoformat(newer["end"])).days <= 460):
            instance, instance_url = fetch_missing(cik, newer)
            statement, source = parse_statement(instance, cik, instance_url)
            if (source["accession"], source["form"], source["filed"], source["asOf"]) != (
                    newer["accn"], newer["form"], newer["filed"], newer["end"]):
                raise unavailable(instance_url)
            return statement, {**source, "companyFacts": url}
        raise insufficient(url, f"SEC의 {newer['filed']} 제출 {newer['form']}에서 연간 매출·순이익을 확인할 수 없습니다.",
                           filingUrl=_filing_url(cik, newer["accn"]))
    if not reports:
        raise insufficient(url, "SEC 연간 10-K·20-F·40-F에서 매출 또는 순이익을 확인할 수 없습니다.")
    current = max(reports)
    end, filed, accession, form, start, taxonomy = current
    if sum(key[:2] == current[:2] for key in reports) != 1:
        raise insufficient(url, "같은 결산일과 제출일에 공시·회계기간·회계기준이 여러 개여서 구분할 수 없습니다.")
    if (today - date.fromisoformat(end)).days > 460:
        raise insufficient(url, f"확인 가능한 최근 {form}의 결산일({end})이 460일을 넘었습니다.",
                           filingUrl=_filing_url(cik, accession))

    tags = TAGS[taxonomy]
    rows = defaultdict(list)
    wanted = {tag for options in tags.values() for tag in options}
    for tag, unit, row in _annual_rows(facts[taxonomy], wanted, today):
        if (row["accn"], row["form"], row["filed"]) == (accession, form, filed):
            rows[tag, unit].append(row)
    candidates = {unit: _extract(rows, tags, unit, start, end) for unit in reports[current]}
    if len(candidates) > 1:
        # A convenience USD translation often omits all comparative periods.
        candidates = {u: pair for u, pair in candidates.items()
                      if {"previousRevenue", "previousEquity"} & pair[0].keys()}
    if len(candidates) != 1:
        raise insufficient(url, "동일 공시에서 비교 가능한 단일 재무 통화를 확인할 수 없습니다.")
    currency, (values, concepts) = candidates.popitem()
    if not ({"revenue", "netIncome"} & values.keys()):
        raise insufficient(url, "같은 공시와 회계기간의 재무 수치가 일치하지 않습니다.")
    source = {"source": url, "issuerDirectory": TICKERS, "cik": cik, "accession": accession,
              "filingUrl": _filing_url(cik, accession), "asOf": end, "periodStart": start,
              "filed": filed, "currency": currency, "form": form, "taxonomy": taxonomy,
              "concepts": concepts, "fetchedAt": iso(time.time())}
    if "capitalExpenditures" in concepts:
        broader = concepts["capitalExpenditures"] == "PaymentsToAcquireProductiveAssets"
        source["capexBasis"] = "productive_assets" if broader else "ppe"
    return values, source


def compute_issuer_metrics(statement):
    """Issuer ratios in percent and cash flow in the original filing currency."""
    result = {}
    revenue = statement.get("revenue")
    if revenue is not None and statement.get("previousRevenue", 0) > 0:
        result["revenueGrowthPct"] = round(100 * (revenue / statement["previousRevenue"] - 1), 2)
    if revenue is not None and revenue > 0:
        for field, key in (("netIncome", "netMarginPct"), ("operatingIncome", "operatingMarginPct")):
            if field in statement:
                result[key] = round(100 * statement[field] / revenue, 2)
    if "netIncome" in statement and min(statement.get("equity", 0), statement.get("previousEquity", 0)) > 0:
        result["roePct"] = round(200 * statement["netIncome"] / (statement["equity"] + statement["previousEquity"]), 2)
    if "cashFromOperations" in statement and statement.get("capitalExpenditures", -1) >= 0:
        result["freeCashFlow"] = statement["cashFromOperations"] - statement["capitalExpenditures"]
    return result


def _share_limitation(source, security_type):
    if security_type == "adr":
        return "예탁증권의 원주 교환 비율과 주당 수치 기준을 확인할 수 없습니다."
    if security_type != "common_stock":
        return "보통주 여부와 공시의 주당 수치 기준을 확인할 수 없습니다."
    if source["issuerTickerCount"] != 1:
        return "한 발행사에 여러 티커가 있어 공시 주당 수치를 해당 종목에 귀속할 수 없습니다."
    if source["form"] not in ("10-K", "10-K/A") or source["taxonomy"] != "us-gaap":
        return f"{source['form']}의 주당 수치가 미국 거래 단위와 일치하는지 확인할 수 없습니다."
    return None


def require_valuation_inputs(statement, source, security_type):
    reason = _share_limitation(source, security_type)
    if reason:
        raise DataError("unverified_share_basis", reason, source["source"], 422)
    if source["currency"] != "USD":
        raise DataError("unsupported_currency", f"{source['currency']} 공시와 USD 시세를 직접 비교할 수 없습니다.",
                        source["source"], 422)
    missing = [label for key, label in REQUIRED.items() if key not in statement]
    if missing:
        raise insufficient(source["source"], f"같은 연간 공시에서 {', '.join(missing)} 항목을 확인할 수 없습니다.")
    if source["concepts"]["netIncome"] != "NetIncomeLoss":
        raise insufficient(source["source"], "지배기업 주주에게 귀속되는 순이익을 확인할 수 없습니다.")
    if (min(statement[k] for k in ("revenue", "previousRevenue", "dilutedShares", "equity", "previousEquity")) <= 0
            or statement["capitalExpenditures"] < 0):
        raise insufficient(source["source"], "매출·자본·주식 수가 0 이하이거나 자본적 지출이 음수입니다.")
    if statement["cashFromOperations"] <= statement["capitalExpenditures"]:
        raise insufficient(source["source"], "잉여현금흐름이 0 이하이므로 이 가치평가 모형을 적용할 수 없습니다.")


def get_financials(symbol, listing, force=False):
    security_type = listing.get("securityType") or classify_security(listing["name"], listing.get("etf"))
    if security_type not in ("common_stock", "adr", "other"):
        raise insufficient(listing["source"], "이 증권에는 기업 재무 분석을 적용할 수 없습니다.")
    cik, count = issuer_info(symbol, force)
    cached = _statements.get(cik)
    if (cached and not force and recent_epoch(cached[0], 3600)
            and (datetime.now(timezone.utc).date() - date.fromisoformat(cached[2]["asOf"])).days <= 460):
        _, statement, provenance = cached
    else:
        # A forced refresh returning a partial filing must invalidate a prior full valuation.
        _statements.pop(cik, None)
        url = FACTS.format(cik)
        try:
            raw = download(url)
        except DataError as exc:
            if exc.detail.get("upstreamStatus") == 404:
                raise insufficient(url, "SEC에 이 발행사의 XBRL 재무정보가 없습니다.") from exc
            raise
        try:
            statement, provenance = parse_statement(raw, cik, url, fetch_missing=fetch_filing_instance)
        except (ValueError, TypeError, AttributeError, KeyError, IndexError, OverflowError) as exc:
            raise unavailable(url) from exc
        if (count > 1 or security_type == "adr" or provenance["form"].startswith(("20-F", "40-F"))
                or REQUIRED.keys() <= statement.keys()):
            _statements[cik] = time.time(), statement, provenance
    source = {**provenance, "issuerTickerCount": count}
    if _share_limitation(source, security_type) or source["currency"] != "USD":
        statement = {k: v for k, v in statement.items() if k not in ("dilutedShares", "dilutedEPS")}
        source["concepts"] = {k: tag for k, tag in source["concepts"].items() if k in statement}
    return statement, source
