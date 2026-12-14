"""Offline API and SQLite regression tests. Run with unittest discover -s tests."""
import json
import os
import shutil
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

import requests
from fastapi.testclient import TestClient

# The database module initializes its schema on import. Never touch the shipped DB.
_sandbox = tempfile.TemporaryDirectory()
with patch.dict(os.environ, APEX_DB_PATH=str(Path(_sandbox.name) / "bootstrap.db")):
    from app import data_fetcher, database, financials, listings, market_history
    from app.main import app
    from app.sources import unavailable

DAY = 86400
DEEP = "/api/analysis/deep-dive/"
SEC = financials.FACTS.format(1234)


def directory():
    stamp = datetime.now(ZoneInfo("America/New_York")).strftime("%m%d%Y%H:%M")
    return ("Nasdaq Traded|Symbol|Security Name|Test Issue\n"
            "Y|ABC|ABC Common Stock|N\nN|BRK.A|BRK Class A Common Stock|N\nY|BRK.B|BRK Class B Common Stock|N\n"
            "Y|TEST|Test issue|Y\nFile Creation Time: " + stamp + "|||||")


def statement():
    end = datetime.now(timezone.utc).date() - timedelta(days=90)
    previous = end - timedelta(days=365)
    start = previous + timedelta(days=1)
    prior_start = start - timedelta(days=365)
    facts = {}
    def add(tag, unit, value, last=end, first=start):
        obs = {"accn": "0000001234-26-000001", "form": "10-K", "fp": "FY",
               "end": str(last), "filed": str(end + timedelta(days=50)), "val": value}
        if first:
            obs["start"] = str(first)
        facts.setdefault(tag, {"units": {unit: []}})["units"][unit].append(obs)
    add("NetIncomeLoss", "USD", 40)
    add("StockholdersEquity", "USD", 100, first=None)
    add("StockholdersEquity", "USD", 80, previous, None)
    add("Revenues", "USD", 200)
    add("Revenues", "USD", 180, previous, prior_start)
    add("EarningsPerShareDiluted", "USD/shares", 4)
    add("WeightedAverageNumberOfDilutedSharesOutstanding", "shares", 10)
    add("PaymentsToAcquirePropertyPlantAndEquipment", "USD", 8)
    add("NetCashProvidedByUsedInOperatingActivities", "USD", 48)
    return {"cik": 1234, "facts": {"us-gaap": facts}}


def chart(size=210, symbol="ABC", interval="1d"):
    now = int(time.time()) - 60
    quote = {k: [v] * size for k, v in (("open", 70), ("high", 75), ("low", 68),
                                          ("close", 72), ("volume", 1000))}
    return {"chart": {"result": [{
        "meta": {"symbol": symbol, "currency": "USD", "dataGranularity": interval,
                 "regularMarketPrice": 74, "regularMarketTime": now, "chartPreviousClose": 11,
                 "exchangeTimezoneName": "America/New_York"},
        "timestamp": [now - i * DAY for i in reversed(range(size))],
        "indicators": {"quote": [quote]}}]}}


class SourcedAnalysis(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "apex.db"
        db = patch.object(database, "DB_PATH", str(self.path))
        db.start()
        self.addCleanup(db.stop)
        database.init_db()
        listings._directory = financials._issuers = data_fetcher._indices = None
        financials._statements.clear()
        data_fetcher._yahoo_chart_retry_at = market_history._next_range = 0.0
        self.responses = {
            listings.DIRECTORY: directory(),
            data_fetcher.CHART + "ABC": chart(),
            financials.TICKERS: {"fields": ["ticker", "cik"], "data": [["ABC", 1234]]},
            SEC: statement(),
            data_fetcher.NEWS: {"news": [{"relatedTickers": ["ABC"], "title": "ABC reports earnings",
                "publisher": "Example wire", "link": "https://example.org/earnings", "providerPublishTime": int(time.time())-3600}]},
        }
        mock = patch("app.sources.requests.get", side_effect=self.fetch)
        self.get = mock.start()
        self.addCleanup(mock.stop)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def fetch(self, url, **kwargs):
        value = self.responses.get(url, requests.Timeout())
        if isinstance(value, Exception):
            raise value
        response = Mock()
        response.text = value if isinstance(value, str) else ""
        response.json.return_value = value
        return response

    def history(self):
        return self.client.get("/api/analysis/history").json()

    def withheld(self, expected):
        r = self.client.get(DEEP + "ABC")
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertEqual(data["analysisStatus"], "withheld")
        self.assertIsNone(data["committee"])
        self.assertIn(expected, [i["code"] for i in data["issues"]])
        self.assertEqual(self.history(), [])
        return data

    def test_complete_sourced_model_and_persisted_inputs(self):
        data = self.client.get(DEEP + "abc").json()
        self.assertEqual(data["analysisStatus"], "complete", data.get("issues"))
        self.assertEqual(data["overview"]["previousClose"], 72)
        self.assertIsNone(data["overview"]["targetMeanPrice"])
        self.assertIsNone(data["overview"]["peRatio"])
        self.assertEqual(data["fundamentalMetrics"]["fiscalYearPE"], 18.5)
        self.assertEqual(data["fundamentalMetrics"]["freeCashFlowPerShare"], 4)
        self.assertEqual(data["sources"]["financials"]["source"], SEC)
        self.assertEqual(data["sources"]["prices"]["source"], data_fetcher.CHART + "ABC")
        self.assertEqual(data["sources"]["listing"]["source"], listings.DIRECTORY)
        self.assertEqual(data["news"][0]["link"], "https://example.org/earnings")
        self.assertEqual(self.history()[0]["trustStatus"], "sourced_inputs")
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(json.loads(db.execute("select full_payload_json from analysis_history").fetchone()[0]), data)

    def test_missing_ticker_after_authoritative_lookup(self):
        for symbol in ("NOPE", "TEST"):
            r = self.client.get(DEEP + symbol)
            self.assertEqual(r.status_code, 404)
            self.assertEqual(r.json()["detail"]["message"], "해당하는 종목이 없습니다.")
        self.assertEqual(self.get.call_count, 1)
        self.assertEqual(self.history(), [])

    def test_alias_is_validated_before_chart(self):
        symbol, _ = listings.validate_symbol("brk.b")
        self.assertEqual(symbol, "BRK-B")

    def test_nyse_listing_without_nasdaq_trading(self):
        self.assertEqual(listings.validate_symbol("BRK.A")[0], "BRK-A")

    def test_unsupported_market_and_malformed_input(self):
        for symbol, code in (("005930.KS", "unsupported_market"), ("ABC!", "invalid_symbol")):
            r = self.client.get(DEEP + symbol)
            self.assertEqual((r.status_code, r.json()["detail"]["code"]), (422, code))
        self.get.assert_not_called()

    def test_directory_timeout_truncated_or_stale_is_not_a_negative_lookup(self):
        for value in (requests.Timeout(), "Symbol|Test Issue\nA|N", directory().split("File Creation")[0] +
                      "File Creation Time: 0101202012:00|||||"):
            self.responses[listings.DIRECTORY] = value
            r = self.client.get(DEEP + "NOPE")
            self.assertEqual((r.status_code, r.json()["detail"]["code"]), (503, "provider_unavailable"))

    def test_no_cache_or_provider_identity_mismatch(self):
        for response in (requests.Timeout(), chart(symbol="OTHER"), {"chart": {"result": None}}):
            self.responses[data_fetcher.CHART + "ABC"] = response
            for path in (DEEP, "/api/market/overview/", "/api/market/history/"):
                r = self.client.get(path + "ABC")
                self.assertEqual(r.status_code, 503)
                self.assertNotIn("overview", r.json())
        self.assertFalse(self.history())

    def test_expired_cache_cannot_generate_or_refresh_an_opinion(self):
        first = self.client.get("/api/market/overview/ABC").json()
        self.assertFalse(first["isDbCached"])
        self.responses[data_fetcher.CHART + "ABC"] = requests.Timeout()
        self.assertTrue(self.client.get("/api/market/overview/ABC").json()["isDbCached"])
        self.assertEqual(self.client.get(DEEP+"ABC?period=1mo").json()["detail"]["code"], "provider_unavailable")
        self.assertEqual(self.client.get(DEEP+"ABC?force_refresh=true").status_code, 503)
        with closing(sqlite3.connect(self.path)) as db, db:
            row = json.loads(db.execute("select payload from sourced_prices_v1").fetchone()[0])
            row["fetchedAt"] -= 400
            db.execute("update sourced_prices_v1 set payload=?, fetched_at=?", (json.dumps(row), row["fetchedAt"]))
        r = self.client.get(DEEP+"ABC")
        self.assertEqual(r.json()["detail"]["code"], "stale_cache")
        self.assertFalse(self.history())

    def test_stale_observations_in_new_response(self):
        raw = chart()
        block = raw["chart"]["result"][0]
        block["meta"]["regularMarketTime"] -= 10 * DAY
        block["timestamp"] = [t-10*DAY for t in block["timestamp"]]
        self.responses[data_fetcher.CHART + "ABC"] = raw
        self.assertEqual(self.client.get(DEEP+"ABC").json()["detail"]["code"], "stale_quote")
        self.assertFalse(self.history())

    def test_too_few_bars_and_missing_fields_never_fabricate_inputs(self):
        self.responses[data_fetcher.CHART + "ABC"] = chart(6)
        data = self.withheld("insufficient_history")
        self.assertEqual(data["technicalIndicators"], {})
        self.assertEqual(len(data["chartData"]), 6)

    def test_incomplete_ohlcv(self):
        raw = self.responses[data_fetcher.CHART + "ABC"]
        raw["chart"]["result"][0]["indicators"]["quote"][0]["volume"][0] = None
        self.assertEqual(len(self.withheld("insufficient_history")["chartData"]), 209)

    def backup_rows(self, symbol="ABC", days=10):
        today = datetime.now(market_history.NEW_YORK).date()
        rows = []
        for offset in range(days, 0, -1):
            day = today - timedelta(days=offset)
            stamp = datetime.combine(day, datetime.min.time(), market_history.NEW_YORK)
            rows.append({"symbol": symbol, "timestamp": stamp.astimezone(timezone.utc).isoformat(),
                         "open": 100, "high": 105, "low": 98, "close": 104, "volume": 123456,
                         "is_gap": False, "gap_fill_method": 0})
        return {"bars": rows, "count": len(rows), "next_cursor": None}

    def rate_limit_yahoo(self):
        original = self.get.side_effect
        def fetch(url, **kwargs):
            if url != data_fetcher.CHART + "ABC":
                return original(url, **kwargs)
            response = Mock(status_code=429, headers={"Retry-After": "90"})
            response.raise_for_status.side_effect = requests.HTTPError(response=response)
            return response
        self.get.side_effect = fetch

    def test_yahoo_429_returns_actual_backup_bars_and_caches_provenance(self):
        self.rate_limit_yahoo()
        self.responses[market_history.BASE + "ABC/1d"] = self.backup_rows()
        data = self.withheld("unverified_share_basis")
        self.assertEqual(data["overview"]["currentPrice"], 104)
        self.assertEqual(data["chartData"][-1]["volume"], 123456)
        self.assertEqual(data["sources"]["prices"]["asOf"], data["chartData"][-1]["time"])
        self.assertEqual(data["sources"]["prices"]["provider"], "Market History")
        self.assertEqual(data["sources"]["prices"]["quoteKind"], "daily_close")
        self.assertGreater(data_fetcher._yahoo_chart_retry_at, time.monotonic()+80)
        cached = self.client.get("/api/market/overview/ABC").json()
        self.assertTrue(cached["isDbCached"])
        self.assertEqual(cached["prices"], data["sources"]["prices"])
        self.client.get(DEEP+"ABC?force_refresh=true")
        self.assertEqual(sum(c.args[0] == data_fetcher.CHART + "ABC" for c in self.get.call_args_list), 1)

    def test_dated_limit_serves_only_the_verified_preview(self):
        self.responses[data_fetcher.CHART + "ABC"] = requests.Timeout()
        url = market_history.BASE+"ABC/1d"
        self.responses[url] = self.backup_rows()
        original = self.get.side_effect
        def fetch(url_, **kwargs):
            if url_ == url and "start" in kwargs["params"]:
                response = Mock(status_code=429, headers={})
                response.raise_for_status.side_effect = requests.HTTPError(response=response)
                return response
            return original(url_, **kwargs)
        self.get.side_effect = fetch
        d = self.client.get(DEEP + "ABC").json()
        self.assertTrue(d["sources"]["prices"]["limitedHistory"])
        self.assertEqual(len(d["chartData"]), 10)
        self.assertNotIn("start=", d["sources"]["prices"]["source"])

    def test_backup_rejects_wrong_symbol_stale_and_fabricated_gap_rows(self):
        self.responses[data_fetcher.CHART + "ABC"] = requests.Timeout()
        url = market_history.BASE+"ABC/1d"
        wrong = self.backup_rows("OTHER")
        old = self.backup_rows()
        for r in old["bars"]:
            r["timestamp"] = r["timestamp"].replace(r["timestamp"][:4], "2020")
        gaps = self.backup_rows()
        for r in gaps["bars"]:
            r["is_gap"] = True
        for backup in (wrong, old, gaps):
            self.responses[url] = backup
            r = self.client.get(DEEP+"ABC")
            self.assertEqual(r.status_code, 503)
            self.assertNotIn("chartData", r.json())
        self.assertFalse(self.history())

    def test_daily_closing_print_bound_to_exact_session(self):
        result = self.responses[data_fetcher.CHART + "ABC"]["chart"]["result"][0]
        quotes = result["indicators"]["quote"][0]
        quotes["close"][-1] = None
        today = datetime.now(market_history.NEW_YORK).date() - timedelta(days=1)
        close = datetime.combine(today, datetime.min.time(), market_history.NEW_YORK).replace(hour=16)
        start = close.replace(hour=9, minute=30)
        result["timestamp"] = [int(start.timestamp()) - i*DAY for i in reversed(range(len(result["timestamp"])))]
        result["meta"].update(regularMarketTime=int(close.timestamp())+1,
                              currentTradingPeriod={"regular": {"start": int(start.timestamp()), "end": int(close.timestamp())}})
        data = self.client.get(DEEP+"ABC").json()
        self.assertEqual(data["chartData"][-1]["close"], 74)
        self.assertEqual(data["sources"]["prices"]["lastBarCloseSource"], "meta.regularMarketPrice")
        self.assertEqual(len(data["chartData"]), 210)
        self.assertFalse(any(market_history.BASE in c.args[0] for c in self.get.call_args_list))

    def test_missing_volume_and_intraday_print_never_complete_a_bar(self):
        result = self.responses[data_fetcher.CHART + "ABC"]["chart"]["result"][0]
        quotes = result["indicators"]["quote"][0]
        quotes["close"][-1] = None
        as_of = result["meta"]["regularMarketTime"]
        result["meta"]["currentTradingPeriod"] = {"regular": {"start": as_of-3600, "end": as_of+3600}}
        r = self.client.get(DEEP+"ABC").json()
        self.assertIsNone(r["committee"])
        self.assertTrue(r["sources"]["prices"]["awaitingLatestBar"])
        self.assertEqual(r["overview"]["currentPrice"], 74)
        self.assertEqual(len(r["chartData"]), 209)
        self.assertEqual(r["chartData"][-1]["close"], 72)
        quotes["volume"][-1] = None
        result["meta"]["currentTradingPeriod"]["regular"]["end"] = as_of
        r = self.client.get(DEEP+"ABC?force_refresh=true").json()
        self.assertEqual(len(r["chartData"]), 209)
        self.assertNotIn("lastBarCloseSource", r["sources"]["prices"])

    def test_backup_aggregates_real_daily_bars_for_weekly_history(self):
        self.responses[data_fetcher.CHART+"ABC"] = requests.Timeout()
        self.responses[market_history.BASE+"ABC/1d"] = self.backup_rows(days=13)
        daily = self.client.get("/api/market/history/ABC?interval=1d").json()
        weekly = self.client.get("/api/market/history/ABC?interval=1wk").json()
        self.assertLess(len(weekly), len(daily))
        self.assertEqual(sum(b["volume"] for b in weekly), sum(b["volume"] for b in daily))
        self.assertEqual(weekly[-1]["close"], daily[-1]["close"])

    def test_absent_financials_vs_provider_outage(self):
        del self.responses[SEC]["facts"]["us-gaap"]["PaymentsToAcquirePropertyPlantAndEquipment"]
        self.assertIsNone(self.withheld("insufficient_fundamentals")["fundamentalMetrics"])
        self.responses[SEC] = requests.Timeout()
        self.assertIsNone(self.withheld("provider_unavailable")["fundamentalMetrics"])

    def test_split_after_fiscal_year_end_blocks_per_share_model(self):
        self.responses[data_fetcher.CHART+"ABC"]["chart"]["result"][0]["events"] = {
            "splits": {"split": {"date": int(time.time()) - DAY}}}
        self.assertIsNone(self.withheld("unverified_share_basis")["fundamentalMetrics"])

    def test_sec_404_means_no_financial_coverage(self):
        original = self.get.side_effect
        def fetch(url, **kwargs):
            if url != SEC:
                return original(url, **kwargs)
            response = Mock(status_code=404)
            response.raise_for_status.side_effect = requests.HTTPError(response=response)
            return response
        self.get.side_effect = fetch
        self.withheld("insufficient_fundamentals")

    def test_mixed_filings_and_wrong_issuer(self):
        obs = self.responses[SEC]["facts"]["us-gaap"]["EarningsPerShareDiluted"]["units"]["USD/shares"][0]
        obs["accn"] = "different"
        self.withheld("insufficient_fundamentals")
        self.responses[SEC]["cik"] = 999
        self.withheld("provider_unavailable")

    def test_unrelated_unattributed_old_or_unsafe_news(self):
        item = self.responses[data_fetcher.NEWS]["news"][0]
        self.responses[data_fetcher.NEWS]["news"] = [{**item, **bad} for bad in (
            {"link": "#"}, {"publisher": ""}, {"relatedTickers": ["OTHER"]},
            {"providerPublishTime": int(time.time())-15*DAY}, {"link": "javascript:void(0)"})]
        self.assertEqual(self.withheld("insufficient_news")["news"], [])
        self.responses[data_fetcher.NEWS] = requests.Timeout()
        self.withheld("provider_unavailable")

    def test_listing_lookup_survives_price_outage_without_guessing_a_quote(self):
        self.responses[data_fetcher.CHART + "ABC"] = requests.Timeout()
        reply = self.client.get("/api/market/listing/ABC").json()
        self.assertEqual(reply["listing"]["securityType"], "common_stock")
        self.get.assert_called_once()
        error = self.client.get(DEEP + "ABC")
        self.assertEqual(error.status_code, 503)
        self.assertEqual(error.json()["detail"]["listing"], reply["listing"])
        self.assertNotIn("overview", error.json())
        self.assertEqual(self.history(), [])

    def test_multi_ticker_issuer_is_useful_even_without_a_per_share_basis(self):
        self.responses[financials.TICKERS]["data"].append(["ABC-B", 1234])
        data = self.withheld("unverified_share_basis")
        self.assertEqual(data["coverage"]["mode"], "issuer")
        self.assertEqual(data["issuerMetrics"]["revenueGrowthPct"], 11.11)
        self.assertEqual(data["issuerMetrics"]["freeCashFlow"], 40)
        self.assertEqual(data["sources"]["financials"]["issuerTickerCount"], 2)
        self.assertNotIn("dilutedEPS", data["financialInputs"])
        self.assertIsNone(data["fundamentalMetrics"])

    def test_adr_retains_foreign_statement_without_a_usd_valuation(self):
        self.responses[listings.DIRECTORY] = directory().replace("ABC Common Stock", "ABC American Depositary Shares")
        for fact in self.responses[SEC]["facts"]["us-gaap"].values():
            units = fact["units"]
            for unit in list(units):
                rows = units.pop(unit)
                for row in rows:
                    row["form"] = "20-F"
                units[unit.replace("USD", "CNY")] = rows
        data = self.withheld("unverified_share_basis")
        self.assertEqual(data["coverage"]["securityType"], "adr")
        self.assertEqual(data["sources"]["financials"]["currency"], "CNY")
        self.assertEqual(data["overview"]["currency"], "USD")
        self.assertEqual(data["issuerMetrics"]["netMarginPct"], 20)
        self.assertIsNone(data["fundamentalMetrics"])

    def test_incomplete_statements_preserve_supported_ratios(self):
        del self.responses[SEC]["facts"]["us-gaap"]["PaymentsToAcquirePropertyPlantAndEquipment"]
        data = self.withheld("insufficient_fundamentals")
        self.assertEqual(data["issuerMetrics"]["netMarginPct"], 20)
        self.assertNotIn("freeCashFlow", data["issuerMetrics"])
        self.assertIsNone(data["fundamentalMetrics"])
        self.assertEqual(data["coverage"]["mode"], "issuer")

    def test_fund_returns_and_price_returns_are_independent(self):
        self.responses[listings.DIRECTORY] = directory().replace("ABC Common Stock", "ABC ETF")
        source = {"source": "https://www.sec.gov/fund.xml", "form": "NPORT-P", "currency": "USD"}
        with patch("app.routers.analysis.get_fund_metrics",
                   return_value=({"netAssets": 3000, "classReturn3mPct": 8}, source)) as get_report:
            data = self.withheld("valuation_not_applicable")
        get_report.assert_called_once_with("ABC", False)
        self.assertEqual(data["coverage"]["mode"], "fund")
        self.assertEqual(data["fundMetrics"]["classReturn3mPct"], 8)
        self.assertEqual(data["marketMetrics"]["priceReturnPct"], 0)
        self.assertEqual(data["marketMetrics"]["sessions"], 210)
        self.assertEqual(data["marketMetrics"]["maxDrawdownPct"], 0)
        self.assertEqual(data["marketMetrics"]["averageDailyVolume"], 1000)
        self.assertNotIn("financials", data["sources"])
        self.assertIsNone(data["fundamentalMetrics"])
        self.assertFalse(any(c.args[0] == SEC for c in self.get.call_args_list))

    def test_missing_fund_report_keeps_market_evidence(self):
        self.responses[listings.DIRECTORY] = directory().replace("ABC Common Stock", "ABC ETF")
        with patch("app.routers.analysis.get_fund_metrics", side_effect=unavailable("SEC")):
            data = self.withheld("provider_unavailable")
        self.assertEqual(data["coverage"]["mode"], "market")
        self.assertIsNone(data["fundMetrics"])
        self.assertNotIn("fund", data["sources"])
        self.assertTrue(data["marketMetrics"])

    def test_non_equity_instruments_never_inherit_a_common_stock_verdict(self):
        for label, kind in (("ETN", "etn"), ("Preferred Shares", "preferred"),
                            ("Warrants", "warrant"), ("Units", "unit"),
                            ("Rights", "right"), ("Senior Notes due 2030", "debt")):
            with self.subTest(kind=kind):
                listings._directory = None
                self.responses[listings.DIRECTORY] = directory().replace("ABC Common Stock", "ABC " + label)
                data = self.withheld("valuation_not_applicable")
                self.assertEqual(data["coverage"]["securityType"], kind)
                self.assertEqual(data["coverage"]["mode"], "market")
                self.assertIsNone(data["financialInputs"])
                self.assertIsNone(data["fundamentalMetrics"])
                self.assertIsNone(data["fundMetrics"])
        self.assertFalse(any(c.args[0] in (SEC, financials.TICKERS) for c in self.get.call_args_list))

    def test_preferred_fallback_does_not_query_a_common_share_class(self):
        self.responses[listings.DIRECTORY] = directory().replace("Y|ABC|ABC Common Stock", "Y|ABC$A|ABC Preferred")
        self.responses[market_history.BASE + "ABC-A/1d"] = self.backup_rows(symbol="ABC-A")
        data = self.client.get(DEEP + "ABC$A").json()
        self.assertEqual(data["symbol"], "ABC-PA")
        self.assertEqual(data["sources"]["prices"]["providerSymbol"], "ABC-A")
        self.assertEqual(data["coverage"]["securityType"], "preferred")
        self.assertNotIn("priceReturnPct", data["marketMetrics"])
        self.assertIsNone(data["committee"])
        self.assertFalse(any("ABC.A/1d" in c.args[0] for c in self.get.call_args_list))

    def test_single_daily_observation_uses_longer_series_only_if_last_quote_matches(self):
        raw = chart(1)
        result = raw["chart"]["result"][0]
        result["meta"]["regularMarketTime"] -= DAY
        result["timestamp"][0] -= DAY
        self.responses[data_fetcher.CHART + "ABC"] = raw
        self.responses[market_history.BASE + "ABC/1d"] = self.backup_rows()
        data = self.withheld("insufficient_history")
        self.assertEqual(len(data["chartData"]), 1)
        self.assertEqual(data["sources"]["prices"]["provider"], "Yahoo Finance")
        result["meta"]["regularMarketPrice"] = 104
        data = self.client.get(DEEP + "ABC?force_refresh=true").json()
        self.assertEqual(len(data["chartData"]), 10)
        self.assertEqual(data["sources"]["prices"]["provider"], "Market History")
        self.assertNotIn("priceReturnPct", data["marketMetrics"])
        self.assertIsNone(data["committee"])

    def test_short_market_window_does_not_invent_volatility(self):
        raw = chart(3)
        raw["chart"]["result"][0]["indicators"]["quote"][0]["close"] = [70, 71, 74]
        self.responses[data_fetcher.CHART + "ABC"] = raw
        data = self.withheld("insufficient_history")
        market = data["marketMetrics"]
        self.assertEqual(market["priceReturnPct"], 5.71)
        self.assertNotIn("annualizedVolatilityPct", market)
        self.assertNotIn("maxDrawdownPct", market)

    def test_split_slices_the_price_window_and_gaps_suppress_return(self):
        result = self.responses[data_fetcher.CHART+"ABC"]["chart"]["result"][0]
        result["events"] = {"splits": {"s": {"date": result["timestamp"][-7]}}}
        data = self.withheld("unverified_share_basis")
        self.assertEqual(data["marketMetrics"]["sessions"], 7)
        self.assertFalse(data["technicalIndicators"])
        result["indicators"]["quote"][0]["volume"][-3] = None
        data = self.client.get(DEEP+"ABC?force_refresh=true").json()
        self.assertIsNone(data["marketMetrics"])
        self.assertIsNone(data["committee"])
        self.assertFalse(self.history())

    def test_market_tape_never_uses_placeholder_prices(self):
        self.assertEqual(self.client.get("/api/market/indices").json(), [])

    def test_shipped_legacy_rows_are_preserved_and_quarantined(self):
        source = Path(database.__file__).resolve().parents[1] / "apex_terminal.db"
        shutil.copyfile(source, self.path)
        def originals():
            with closing(sqlite3.connect(self.path)) as conn:
                return conn.execute("select * from analysis_history order by id").fetchall()
        before = originals()
        database.init_db()
        database.init_db()
        history = self.history()
        self.assertTrue(before)
        self.assertEqual(len(history), len(before))
        self.assertTrue(all(h["trustStatus"] == "legacy_unverified" and h["recommendation"] is None for h in history))
        self.assertIsNone(database.get_bundle_from_db("AAPL", "1y", "1d"))
        self.assertEqual(originals(), before)


if __name__ == "__main__":
    unittest.main()
