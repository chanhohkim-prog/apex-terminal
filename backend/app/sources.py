"""Transport, timestamps and errors shared by the free public data sources."""
import math
import os
import re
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


def download_xml(url):
    """Read a public SEC XML file, with a limit on decompressed bytes and no redirects."""
    limit = 20 * 1024 * 1024
    body = bytearray()
    try:
        with requests.get(url, headers=HEADERS, timeout=(10, 15), stream=True,
                          allow_redirects=False) as response:
            if response.status_code != 200:
                exc = unavailable(url)
                exc.detail["upstreamStatus"] = response.status_code
                raise exc
            for part in response.iter_content(65536):
                if len(body) + len(part) > limit:
                    raise unavailable(url)
                body.extend(part)
        # The older EDGAR Atom feed uses Latin-1. Neither accepted encoding
        # can conceal a DTD in a multibyte representation.
        if not body.strip() or b"\x00" in body or b"<!DOCTYPE" in body or b"<!ENTITY" in body:
            raise unavailable(url)
        if body.startswith((b"<?xml", b"\xef\xbb\xbf<?xml")):
            declaration = body[:512].partition(b"?>")
            if not declaration[1]:
                raise unavailable(url)
            encoding = re.search(br"""encoding\s*=\s*['"]([^'"]+)['"]""", declaration[0], re.I)
            if encoding and encoding[1].lower() not in (b"utf-8", b"iso-8859-1"):
                raise unavailable(url)
        return bytes(body)
    except (requests.RequestException, ValueError) as exc:
        raise unavailable(url) from exc
