"""Offline SEC schema fixtures. No network access, current market data or recommendations."""
import unittest
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

from app import financials as sec
from app.sources import DataError

CIK = 1234
URL = sec.FACTS.format(CIK)
ACCESSION = "0000001234-26-000001"
END = datetime.now(timezone.utc).date() - timedelta(days=100)
START = END - timedelta(days=364)
PRIOR = START - timedelta(days=1)


def report(form="10-K", unit="USD", taxonomy="us-gaap", end=END):
    """Schematic SEC annual facts showing year-on-year amounts and EPS."""
    tags = sec.TAGS[taxonomy]
    data = {}
    start = end - timedelta(days=364)
    previous = start - timedelta(days=1)
    for field, value, prior in (("revenue", 125, 100), ("netIncome", 25, None), ("equity", 110, 90),
                                ("cashFromOperations", 20, None), ("capitalExpenditures", 12, None),
                                ("dilutedEPS", 2.5, None), ("dilutedShares", 10, None)):
        if field not in tags:
            continue
        measure = {"dilutedEPS": unit + "/shares", "dilutedShares": "shares"}.get(field, unit)
        rows = []
        for day, amount in [(end, value), (previous, prior)]:
            if amount is None:
                continue
            row = {"form": form, "filed": str(end + timedelta(days=60)), "fp": "FY",
                   "accn": ACCESSION, "end": str(day), "val": amount}
            if field != "equity":
                row["start"] = str(day - timedelta(days=364))
            rows.append(row)
        data[tags[field][0]] = {"units": {measure: rows}}
    return {"cik": CIK, "facts": {taxonomy: data}}


class IssuerFinancials(unittest.TestCase):
    def setUp(self):
        patcher = patch.multiple(sec, _issuers=None, _statements={})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.directory = {"fields": ["ticker", "cik"], "data": [["ABC", CIK]]}
        self.raw = report()
        self.download = self.enterContext(patch.object(sec, "download", side_effect=self.fetch))

    def fetch(self, url):
        return {URL: self.raw, sec.TICKERS: self.directory}[url]

    def get(self, kind="common_stock", symbol="ABC"):
        return sec.get_financials(symbol, {"securityType": kind, "source": "test directory"})

    def blocked(self, values, source, kind="common_stock", code="unverified_share_basis"):
        with self.assertRaises(DataError) as ctx:
            sec.require_valuation_inputs(values, source, kind)
        self.assertEqual(ctx.exception.detail["code"], code)

    def test_one_issuer_many_tickers_and_no_share_leakage_on_cache_hit(self):
        self.directory["data"] = [["ABC", CIK], ["ABC.B", CIK], ["ABC-B", CIK]]
        for symbol in ("ABC", "ABC-B"):
            values, source = self.get(symbol=symbol)
            self.assertEqual(source["issuerTickerCount"], 2)
            self.assertNotIn("dilutedEPS", values)
            self.assertNotIn("dilutedShares", source["concepts"])
            self.assertEqual(sec.compute_issuer_metrics(values)["roePct"], 25)
            self.blocked(values, source)
        self.assertEqual(self.download.call_count, 2)

    def test_one_ticker_many_issuers_ambiguous_before_fact_lookup(self):
        self.directory["data"].append(["ABC", CIK + 1])
        with self.assertRaises(DataError) as ctx:
            self.get()
        self.assertEqual(ctx.exception.detail["code"], "insufficient_fundamentals")
        self.download.assert_called_once_with(sec.TICKERS)

    def test_adr_or_uncertain_listing_cannot_reuse_common_stock_per_share_data(self):
        values, source = self.get()
        sec.require_valuation_inputs(values, source, "common_stock")
        for kind in ("adr", "other"):
            restricted, provenance = self.get(kind)
            self.assertNotIn("dilutedEPS", restricted)
            self.blocked(restricted, provenance, kind)
        self.assertEqual(self.get()[0]["dilutedEPS"], 2.5)

    def test_20f_comparatives_in_original_currency_exclude_usd_translation(self):
        self.raw = report("20-F", "CNY")
        for item in self.raw["facts"]["us-gaap"].values():
            if "CNY" in item["units"]:
                row = item["units"]["CNY"][0]
                item["units"]["USD"] = [{**row, "val": 5}]
        values, source = self.get("adr")
        self.assertEqual((source["form"], source["currency"]), ("20-F", "CNY"))
        self.assertEqual(values["revenue"], 125)
        self.assertEqual(sec.compute_issuer_metrics(values)["revenueGrowthPct"], 25)
        self.blocked(values, source, "adr")

    def test_two_complete_currencies_are_ambiguous(self):
        self.raw = report("20-F", "CNY")
        for item in self.raw["facts"]["us-gaap"].values():
            if "CNY" in item["units"]:
                item["units"]["USD"] = deepcopy(item["units"]["CNY"])
        with self.assertRaises(DataError) as ctx:
            self.get("adr")
        self.assertEqual(ctx.exception.detail["code"], "insufficient_fundamentals")

    def test_foreign_annual_even_in_dollars_requires_share_verification(self):
        self.raw = report("20-F")
        self.blocked(*self.get())

    def test_ifrs_40f_parent_earnings_do_not_use_aggregate_equity(self):
        self.raw = report("40-F", "CAD", "ifrs-full")
        facts = self.raw["facts"]["ifrs-full"]
        facts["Equity"] = facts.pop("EquityAttributableToOwnersOfParent")
        values, source = self.get()
        self.assertEqual((source["currency"], source["taxonomy"]), ("CAD", "ifrs-full"))
        self.assertEqual(sec.compute_issuer_metrics(values),
                         {"netMarginPct": 20, "revenueGrowthPct": 25, "freeCashFlow": 8})
        self.blocked(values, source)

    def test_productive_assets_fallback_is_labelled_and_never_summed(self):
        facts = self.raw["facts"]["us-gaap"]
        ppe = facts.pop("PaymentsToAcquirePropertyPlantAndEquipment")
        facts["PaymentsToAcquireProductiveAssets"] = deepcopy(ppe)
        values, source = self.get()
        self.assertEqual(source["capexBasis"], "productive_assets")
        sec.require_valuation_inputs(values, source, "common_stock")
        self.assertEqual(sec.compute_issuer_metrics(values)["freeCashFlow"], 8)
        ppe["units"]["USD"][0]["val"] = 10
        facts["PaymentsToAcquirePropertyPlantAndEquipment"] = ppe
        values, source = sec.get_financials("ABC", {"securityType": "common_stock"}, force=True)
        self.assertEqual(source["capexBasis"], "ppe")
        self.assertEqual(sec.compute_issuer_metrics(values)["freeCashFlow"], 10)

    def test_refresh_cannot_resurrect_old_complete_statement(self):
        self.get()
        del self.raw["facts"]["us-gaap"]["EarningsPerShareDiluted"]
        sec.get_financials("ABC", {"securityType": "common_stock"}, force=True)
        self.blocked(*self.get(), code="insufficient_fundamentals")

    def test_comparative_column_is_not_a_current_annual_report(self):
        self.raw = report(end=datetime.now(timezone.utc).date() - timedelta(days=70))
        facts = self.raw["facts"]["us-gaap"]
        facts["Revenues"]["units"]["USD"].pop(0)
        del facts["NetIncomeLoss"]
        with self.assertRaises(DataError) as ctx:
            self.get()
        self.assertEqual(ctx.exception.detail["code"], "insufficient_fundamentals")

    def test_negative_cash_flow_kept_without_dcf(self):
        self.raw["facts"]["us-gaap"]["NetCashProvidedByUsedInOperatingActivities"]["units"]["USD"][0]["val"] = -5
        values, source = self.get()
        self.assertEqual(sec.compute_issuer_metrics(values)["freeCashFlow"], -17)
        self.blocked(values, source, code="insufficient_fundamentals")

    def test_no_mixing_accession_currency_period_or_conflicts(self):
        facts = self.raw["facts"]["us-gaap"]
        facts["Revenues"]["units"]["USD"][1]["accn"] = "0000001234-25-000002"
        capex = facts["PaymentsToAcquirePropertyPlantAndEquipment"]["units"]
        capex["EUR"] = capex.pop("USD")
        facts["StockholdersEquity"]["units"]["USD"][1]["end"] = str(PRIOR - timedelta(days=1))
        eps = facts["EarningsPerShareDiluted"]["units"]["USD/shares"]
        eps.append({**eps[0], "val": 0.4})
        values, source = self.get()
        self.assertEqual(sec.compute_issuer_metrics(values), {"netMarginPct": 20})
        self.assertNotIn("dilutedEPS", values)
        self.blocked(values, source, code="insufficient_fundamentals")

    def test_stale_without_newer_cover_is_withheld(self):
        self.raw = report(end=END - timedelta(days=365))
        with self.assertRaises(DataError) as ctx:
            self.get()
        self.assertEqual(ctx.exception.detail["code"], "insufficient_fundamentals")

    def test_newer_dei_cover_uses_only_matching_foreign_instance(self):
        cover = {"end": str(END), "form": "20-F", "fp": "FY", "filed": str(END + timedelta(days=60)),
                 "accn": ACCESSION, "val": 10}
        raw = {"cik": CIK, "facts": {"dei": {"EntityCommonStockSharesOutstanding": {"units": {"shares": [cover]}}}}}
        instance = report("20-F", "TWD", "ifrs-full")
        fetch = Mock(return_value=(instance, "instance.xml"))
        values, source = sec.parse_statement(raw, CIK, URL, fetch_missing=fetch)
        fetch.assert_called_once_with(CIK, cover)
        self.assertEqual((source["source"], source["companyFacts"]), ("instance.xml", URL))
        self.assertEqual(values["previousRevenue"], 100)
        cover["end"] = str(END + timedelta(days=1))
        with self.assertRaises(DataError) as ctx:
            sec.parse_statement(raw, CIK, URL, fetch_missing=fetch)
        self.assertEqual(ctx.exception.detail["code"], "provider_unavailable")
