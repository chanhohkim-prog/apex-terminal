import csv
import re
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from app.sources import DAY, DataError, download, iso, recent_epoch, unavailable

DIRECTORY = "https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqtraded.txt"
_directory = None


def validate_symbol(symbol, force=False):
    global _directory
    symbol = symbol.strip().upper()
    if re.fullmatch(r"[0-9]{6}", symbol) or symbol.endswith((".KS", ".KQ")):
        raise DataError("unsupported_market", "이 터미널의 분석 범위는 미국 상장 종목입니다.", DIRECTORY, 422)
    symbol = symbol.replace(".", "-")
    if not re.fullmatch(r"[A-Z0-9]+(?:-[A-Z0-9]+)*", symbol) or len(symbol) > 24:
        raise DataError("invalid_symbol", "미국 상장 종목의 티커 형식을 확인해 주세요.", DIRECTORY, 422)
    if not _directory or force or not recent_epoch(_directory[0], 3600) or not recent_epoch(_directory[1], 5 * DAY):
        lines = download(DIRECTORY, plain=True).strip().splitlines()
        try:
            stamp = lines[-1].split("|")[0]
            as_of = datetime.strptime(stamp, "File Creation Time: %m%d%Y%H:%M").replace(
                tzinfo=ZoneInfo("America/New_York")).timestamp()
            if not recent_epoch(as_of, 5 * DAY):
                raise unavailable(DIRECTORY)
            entries = {}
            for row in csv.DictReader(lines[:-1], delimiter="|"):
                if (not row["Symbol"] or not row["Security Name"] or row["Test Issue"] not in ("Y", "N")
                        or row["Nasdaq Traded"] not in ("Y", "N")):
                    raise ValueError("Incomplete directory")
                if row["Test Issue"] == "N":
                    entries[row["Symbol"].replace(".", "-")] = row["Security Name"].strip()
            if not entries:
                raise ValueError("Empty directory")
        except (IndexError, KeyError, TypeError, ValueError) as exc:
            raise unavailable(DIRECTORY) from exc
        _directory = time.time(), as_of, entries
    fetched, as_of, entries = _directory
    if symbol not in entries:
        raise DataError("symbol_not_found", "해당하는 종목이 없습니다.", DIRECTORY, 404, asOf=iso(as_of))
    return symbol, {"source": DIRECTORY, "asOf": iso(as_of), "fetchedAt": iso(fetched), "name": entries[symbol]}
