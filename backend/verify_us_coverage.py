"""Opt-in live API checks, isolated from the application's price cache and history."""
import json
import os
import sys
import tempfile
from pathlib import Path
from urllib.parse import quote

from fastapi.testclient import TestClient


def inspect(client, symbol):
    path = quote(symbol, safe="")
    listing = client.get("/api/market/listing/" + path)
    deep = client.get("/api/analysis/deep-dive/" + path)
    payload = deep.json()
    row = {"input": symbol, "listing": listing.status_code, "analysis": deep.status_code}
    if listing.is_success:
        verified = listing.json()
        row.update(symbol=verified["symbol"], securityType=verified["listing"]["securityType"])
    if not deep.is_success:
        assert "overview" not in payload and "committee" not in payload
        reason = payload["detail"]
        if reason["code"] == "symbol_not_found":
            assert listing.status_code == deep.status_code == 404
        return {**row, "reason": reason["code"], "fallback": reason.get("fallback", {}).get("code")}

    assert listing.is_success and row["symbol"] == payload["symbol"]
    assert row["securityType"] == payload["coverage"]["securityType"]
    overview = client.get("/api/market/overview/" + path)
    history = client.get("/api/market/history/" + path)
    assert overview.is_success and history.is_success
    assert overview.json()["symbol"] == row["symbol"]
    assert overview.json()["currentPrice"] == payload["overview"]["currentPrice"]
    assert history.json() == payload["chartData"]
    complete = payload["analysisStatus"] == "complete"
    assert complete == bool(payload["committee"]) == (not payload["issues"])
    if row["securityType"] != "common_stock":
        assert not complete and payload["fundamentalMetrics"] is None
    sources = payload["sources"]
    filing = sources.get("financials") or sources.get("fund") or {}
    if filing:
        assert filing["filingUrl"] and filing["source"]
    if filing.get("issuerTickerCount", 0) > 1 or filing.get("form", "").startswith(("20-F", "40-F")):
        assert not complete and payload["fundamentalMetrics"] is None
    return {**row, "mode": payload["coverage"]["mode"], "bars": len(payload["chartData"]),
            "provider": sources["prices"]["provider"], "asOf": sources["prices"]["asOf"],
            "form": filing.get("form"), "currency": filing.get("currency"), "filing": filing.get("filingUrl"),
            "committee": complete, "issues": [issue["code"] for issue in payload["issues"]]}


if __name__ == "__main__":
    # app.database initializes the database when it is imported.
    with tempfile.TemporaryDirectory() as temp:
        os.environ["APEX_DB_PATH"] = str(Path(temp) / "coverage.db")
        from app.main import app

        with TestClient(app) as client:
            for ticker in sys.argv[1:] or ["NVDA", "BRK.B", "BABA", "SPY", "MICR"]:
                print(json.dumps(inspect(client, ticker), ensure_ascii=False), flush=True)
