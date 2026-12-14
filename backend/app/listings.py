"""Validate listings first. ACT, Nasdaq and price-provider symbols need not match."""
import csv
import re
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from app.sources import DAY, DataError, download, iso, recent_epoch, unavailable

DIRECTORY = "https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqtraded.txt"
_directory = None


def classify_security(name, etf=None):
    """Classify the listed instrument, not the securities it represents or holds."""
    name = " ".join(name.lower().split())
    # The directory's ETF flag also covers some exchange-traded notes. Conversely,
    # an ETF can itself track a stock whose ticker appears in the name as 'ETN'.
    if re.search(r"\b(etfs?|exchange[- ]traded funds?)\b", name):
        return "etf"
    if re.search(r"\b(etns?|exchange[- ]traded notes?)\b", name):
        return "etn"
    if etf is True or etf == "Y":
        return "etf"

    issue = name.rsplit(" - ", 1)[-1]
    if re.search(r"\b(american deposit[oa]ry|adrs?|adss?)\b(?!-)", issue):
        return "adr"
    if re.search(r"\b(preferred|preference|pfd)\b(?!.*\bfund\b)", issue):
        return "preferred"
    # A unit can contain both a common share and a fraction of a warrant.
    instrument = re.search(r"\b(unit|warrant|right)s?\b", issue)
    if instrument:
        return instrument.group(1)
    if re.search(r"\b(notes?|debentures?|bonds?)\b.*\bdue\b|\bdebentures?\b", issue):
        return "debt"
    if re.search(r"\b(fund|closed[- ]end)\b", name):
        return "fund"
    if re.search(r"\b(notes?|bonds?|debt securities)\b", issue):
        return "debt"
    if re.search(r"\bdeposit[oa]ry\b", issue):
        return "other"
    if re.search(r"\b(common stock|common shares?|ordinary shares?|capital stock|voting shares?)\b", issue):
        return "common_stock"
    return "other"


def _symbols(raw, nasdaq, kind):
    # Nasdaq's integrated symbol is also Market History's daily identifier.
    # Do not turn a preferred (ABC$A, Nasdaq ABC-A) into Class A (ABC.A).
    # https://www.nasdaqtrader.com/Trader.aspx?id=CQSSymbolConvention
    root, _, suffix = raw.partition(".")
    if "$" in raw:
        return raw.replace("$", "-P"), raw.replace("$", "-"), "preferred"
    if suffix and (kind == "warrant" or "+" in (nasdaq or "")):
        series = (nasdaq or "").partition("+")[2]
        if suffix != (series or "W"):
            return None, None, "warrant"
        return root + "-WT" + series, root + "+" + series, "warrant"
    if suffix == "U" and (kind == "unit" or nasdaq == root + "="):
        return root + "-UN", root + "=", "unit"
    if suffix == "R" and (kind == "right" or nasdaq == root + "^"):
        return root + "-RI", root + "^", "right"
    return raw.replace(".", "-"), raw, kind


def _read_entries(lines):
    entries = {}
    for row in csv.DictReader(lines, delimiter="|"):
        raw, name = row["Symbol"].strip(), row["Security Name"].strip()
        flag = row.get("ETF")
        if (not raw or not name or row["Test Issue"] not in ("Y", "N")
                or row["Nasdaq Traded"] not in ("Y", "N")):
            raise ValueError("Incomplete directory")
        if row["Test Issue"] == "Y":
            continue
        nasdaq = row.get("NASDAQ Symbol")
        if ("NASDAQ Symbol" in row and not nasdaq) or ("ETF" in row and flag not in ("Y", "N")):
            raise ValueError("Incomplete listing")
        symbol, history, kind = _symbols(raw, nasdaq, classify_security(name, flag))
        if nasdaq is not None and history != nasdaq:
            # Never query a different issue, even if a new suffix appears.
            history = None
        entry = {"name": name, "directorySymbol": raw, "exchange": row.get("Listing Exchange"),
                 "securityType": kind, "etf": flag == "Y" if flag else None,
                 "marketHistorySymbol": history}
        for alias in {raw, raw.replace(".", "-"), symbol} - {None}:
            if alias in entries:
                entries[alias] = None
            else:
                entries[alias] = symbol, entry
    if not entries:
        raise ValueError("Empty directory")
    return entries


def validate_symbol(symbol, force=False):
    global _directory
    symbol = symbol.strip().upper()
    if re.fullmatch(r"[0-9]{6}", symbol) or symbol.endswith((".KS", ".KQ")):
        raise DataError("unsupported_market", "이 터미널의 분석 범위는 미국 상장 종목입니다.", DIRECTORY, 422)
    if len(symbol) > 24 or not re.fullmatch(r"[A-Z0-9]+(?:(?:[.-][A-Z0-9]+)*|\$[A-Z]?)", symbol):
        raise DataError("invalid_symbol", "미국 상장 종목의 티커 형식을 확인해 주세요.", DIRECTORY, 422)
    if not _directory or force or not recent_epoch(_directory[0], 3600) or not recent_epoch(_directory[1], 5 * DAY):
        lines = download(DIRECTORY, plain=True).strip().splitlines()
        try:
            stamp = lines[-1].split("|")[0]
            as_of = datetime.strptime(stamp, "File Creation Time: %m%d%Y%H:%M").replace(
                tzinfo=ZoneInfo("America/New_York")).timestamp()
            if not recent_epoch(as_of, 5 * DAY):
                raise unavailable(DIRECTORY)
            entries = _read_entries(lines[:-1])
        except (IndexError, KeyError, TypeError, AttributeError, ValueError, csv.Error) as exc:
            raise unavailable(DIRECTORY) from exc
        _directory = time.time(), as_of, entries
    fetched, as_of, entries = _directory
    if symbol not in entries:
        raise DataError("symbol_not_found", "해당하는 종목이 없습니다.", DIRECTORY, 404, asOf=iso(as_of))
    match = entries[symbol]
    if match and not match[0]:
        raise DataError("unverified_provider_symbol", "시세 제공처의 종목 코드를 확인할 수 없습니다.", DIRECTORY, 422)
    if not match or not entries[match[0]]:
        raise DataError("ambiguous_symbol", "종목 목록에서 이 티커에 여러 증권이 연결됩니다.", DIRECTORY, 422)
    canonical, entry = match
    return canonical, {"source": DIRECTORY, "asOf": iso(as_of), "fetchedAt": iso(fetched), **entry}
