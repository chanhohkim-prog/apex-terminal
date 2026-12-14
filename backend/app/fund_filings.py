"""Public SEC Form N-PORT fund series assets and class-specific total returns."""
import math
import re
import time
import xml.etree.ElementTree as ET
from datetime import date, datetime, timezone

from app.financials import TICKERS as EXCHANGE_TICKERS, issuer_info
from app.sources import DAY, DataError, download, download_xml, iso, recent_epoch, unavailable

TICKERS = "https://www.sec.gov/files/company_tickers_mf.json"
SERIES = ("https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={}"
          "&type=NPORT-P&owner=exclude&count=10&output=atom")
ARCHIVE = "https://www.sec.gov/Archives/edgar/data/{}/{}/"
ATOM = {"": "http://www.w3.org/2005/Atom"}
NPORT = {"": "http://www.sec.gov/edgar/nport"}
_directory = None
_reports = {}


def _fund_for(symbol, force):
    global _directory
    if not _directory or force or not recent_epoch(_directory[0], DAY):
        raw = download(TICKERS)
        try:
            indices = [raw["fields"].index(k) for k in ("symbol", "cik", "seriesId", "classId")]
            funds = {}
            for row in raw["data"]:
                ticker, cik, series, share_class = (row[i] for i in indices)
                if not ticker:
                    continue
                if (type(cik) is not int or not 0 < cik < 10**10
                        or not re.fullmatch(r"S[0-9]{9}", series)
                        or not re.fullmatch(r"C[0-9]{9}", share_class)):
                    raise ValueError("Invalid fund identifier")
                funds.setdefault(ticker.upper().replace(".", "-"), set()).add((cik, series, share_class))
            if not funds:
                raise ValueError("Empty SEC fund directory")
        except (KeyError, IndexError, TypeError, ValueError, AttributeError) as exc:
            raise unavailable(TICKERS) from exc
        _directory = time.time(), funds
    matches = _directory[1].get(symbol, set())
    if len(matches) == 1:
        return next(iter(matches))
    if matches:
        raise DataError("fund_not_mapped", "SEC 목록에서 이 티커에 여러 펀드 시리즈·클래스가 연결됩니다.", TICKERS, 422)

    # Some stand-alone trusts have no series or class IDs in EDGAR. Require a
    # unique exchange mapping AND a matching unclassed filing before using it.
    try:
        cik, count = issuer_info(symbol, force)
    except DataError as exc:
        if exc.detail["code"] != "insufficient_fundamentals":
            raise
        raise DataError("fund_not_mapped", "SEC 목록에서 이 종목의 펀드 또는 단일 신탁을 특정할 수 없습니다.",
                        EXCHANGE_TICKERS, 422) from exc
    if count != 1:
        raise DataError("fund_not_mapped", "발행사에 여러 티커가 있고 이 종목의 펀드 클래스를 확인할 수 없습니다.",
                        EXCHANGE_TICKERS, 422)
    return cik, None, None


def _xml(url, namespace, root_tag):
    root = ET.fromstring(download_xml(url))
    if root.tag != "{" + namespace[""] + "}" + root_tag:
        raise unavailable(url)
    return root


def _latest_filing(feed_url, cik):
    # EDGAR filters by series ID, not just by the registrant covering many funds.
    feed = _xml(feed_url, ATOM, "feed")
    if int(feed.findtext("company-info/cik", namespaces=ATOM)) != cik:
        raise unavailable(feed_url)
    entry = feed.find("entry", ATOM)
    if entry is None:
        raise DataError("insufficient_fund_data", "이 펀드 시리즈의 공개 N-PORT 보고서가 없습니다.", feed_url, 422)
    item = entry.find("content", ATOM)
    form = item.findtext("filing-type", namespaces=ATOM)
    accession = item.findtext("accession-number", namespaces=ATOM)
    filed = date.fromisoformat(item.findtext("filing-date", namespaces=ATOM))
    if form not in ("NPORT-P", "NPORT-P/A") or not re.fullmatch(r"[0-9]{10}-[0-9]{2}-[0-9]{6}", accession):
        raise unavailable(feed_url)
    return accession, filed, form


def _reported_return(fund, share_class):
    # Form N-PORT B.5 supplies percentages, not decimal factors. Never substitute
    # another class's performance when this class lacks a full three months.
    rows = fund.findall("returnInfo/monthlyTotReturns/monthlyTotReturn", NPORT)
    matched = [row for row in rows if row.get("classId") == share_class]
    if len(matched) != 1:
        return None
    try:
        values = [float(matched[0].get(key)) for key in ("rtn1", "rtn2", "rtn3")]
    except (TypeError, ValueError):
        return None
    compounded = (math.prod(1 + v / 100 for v in values) - 1) * 100
    if min(values) >= -100 and math.isfinite(compounded):
        return round(compounded, 4)
    return None


def _parse_filing(url, identity, filed, form):
    cik, series, share_class = identity
    root = _xml(url, NPORT, "edgarSubmission")
    header = root.find("headerData", NPORT)
    classes = header.find("filerInfo/seriesClassInfo", NPORT)
    info = root.find("formData/genInfo", NPORT)
    if (header.findtext("submissionType", namespaces=NPORT) != form
            or int(info.findtext("regCik", namespaces=NPORT)) != cik
            or int(header.findtext("filerInfo/filer/issuerCredentials/cik", namespaces=NPORT)) != cik):
        raise unavailable(url)
    if series is None:
        if (classes is not None or root.find(".//seriesId", NPORT) is not None
                or root.find(".//classId", NPORT) is not None or root.find(".//*[@classId]", NPORT) is not None
                or info.findtext("seriesName", namespaces=NPORT) not in (None, "", "N/A")):
            raise DataError("fund_not_mapped", "공시에 시리즈·클래스 구분이 있어 발행사만으로 펀드를 특정할 수 없습니다.",
                            url, 422)
    elif (info.findtext("seriesId", namespaces=NPORT) != series
          or classes.findtext("seriesId", namespaces=NPORT) != series
          or share_class not in {c.text for c in classes.findall("classId", NPORT)}):
        raise DataError("provider_unavailable", "SEC 보고서의 발행사·시리즈·클래스가 조회한 펀드와 일치하지 않습니다.", url)
    # repPdEnd is the *fiscal year* end, not the date of the portfolio.
    as_of = date.fromisoformat(info.findtext("repPdDate", namespaces=NPORT))
    today = datetime.now(timezone.utc).date()
    if not as_of <= filed <= today:
        raise unavailable(url)
    if (today - as_of).days > 180:
        raise DataError("stale_fund_filing", "N-PORT 기준일이 180일을 초과해 펀드 지표를 보류합니다.",
                        url, 422, asOf=as_of.isoformat())

    fund = root.find("formData/fundInfo", NPORT)
    assets, liabilities, net = (float(fund.findtext(key, namespaces=NPORT))
                                for key in ("totAssets", "totLiabs", "netAssets"))
    if (not all(math.isfinite(x) for x in (assets, liabilities, net))
            or min(assets, liabilities) < 0 or abs(assets - liabilities - net) > 2):
        raise unavailable(url)
    metrics = {"totalAssets": assets, "totalLiabilities": liabilities, "netAssets": net}
    positions = root.findall("formData/invstOrSecs/invstOrSec", NPORT)
    if positions:
        metrics["reportedPositions"] = len(positions)
    performance = _reported_return(fund, share_class)
    if performance is not None:
        metrics["classReturn3mPct" if share_class else "fundReturn3mPct"] = performance
    return metrics, as_of.isoformat(), info.findtext("seriesName" if series else "regName", namespaces=NPORT)


def get_fund_metrics(symbol, force=False):
    """Use an already listing-validated symbol. Never treat series assets as per-share NAV."""
    identity = _fund_for(symbol, force)
    cached = _reports.get(identity)
    if (cached and not force and recent_epoch(cached[0], 3600)
            and (datetime.now(timezone.utc).date() - date.fromisoformat(cached[1][1]["asOf"])).days <= 180):
        return cached[1]
    _reports.pop(identity, None)
    cik, series, share_class = identity
    url = feed_url = SERIES.format(series or f"{cik:010d}")
    try:
        accession, filed, form = _latest_filing(feed_url, cik)
        directory = ARCHIVE.format(cik, accession.replace("-", ""))
        url = directory + "primary_doc.xml"
        metrics, as_of, name = _parse_filing(url, identity, filed, form)
    except (ET.ParseError, AttributeError, TypeError, ValueError, OverflowError, LookupError) as exc:
        raise unavailable(url) from exc
    now = time.time()
    source = {"source": url, "filingUrl": directory + accession + "-index.htm",
              "fundDirectory": TICKERS if series else EXCHANGE_TICKERS, "seriesDirectory": feed_url,
              "scope": "series" if series else "trust", "cik": cik,
              "seriesId": series, "classId": share_class, "seriesName": name,
              "accession": accession, "filed": filed.isoformat(), "form": form,
              "asOf": as_of, "fetchedAt": iso(now), "currency": "USD"}
    _reports[identity] = now, (metrics, source)
    return metrics, source
