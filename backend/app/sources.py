"""Transport, timestamps and errors shared by the free public data sources."""
import math
import os
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import requests
from fastapi import HTTPException

HEADERS = {"User-Agent": os.getenv("APEX_USER_AGENT") or
           "Apex Terminal (https://github.com/chanhohkim-prog/apex-terminal)"}
DAY = 86400


class DataError(HTTPException):
    def __init__(self, code, message, source, status=503, **details):
        super().__init__(status, {"code": code, "message": message, "source": source, **details})


def unavailable(source):
    return DataError("provider_unavailable", "데이터 제공처 응답을 확인할 수 없습니다.", source)


def download(url, *, params=None, plain=False):
    try:
        response = requests.get(url, params=params, headers=HEADERS, timeout=(10, 15))
        response.raise_for_status()
        return response.text if plain else response.json()
    except requests.HTTPError as exc:
        error = unavailable(url)
        error.detail["upstreamStatus"] = response.status_code
        retry = response.headers.get("Retry-After")
        if response.status_code == 429 and isinstance(retry, str):
            try:
                seconds = int(retry) if retry.isdigit() else int(parsedate_to_datetime(retry).timestamp() - time.time())
                error.detail["retryAfterSeconds"] = max(0, seconds)
            except (TypeError, ValueError, OverflowError):
                pass
        raise error from exc
    except (requests.RequestException, ValueError) as exc:
        raise unavailable(url) from exc


def number(value):
    return type(value) in (float, int) and math.isfinite(value)


def recent_epoch(value, max_age):
    return number(value) and 0 <= time.time() - value <= max_age


def iso(timestamp):
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat()
