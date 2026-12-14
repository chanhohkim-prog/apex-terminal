"""Offline tests of SEC archive selection, document identity and context filtering."""
import unittest
from unittest.mock import patch

from app import filing_instance as instance
from app.sources import DataError, unavailable

FILING = {"form": "20-F", "accn": "0001628280-26-025362", "filed": "2026-04-16", "end": "2025-12-31"}
PATH = "/Archives/edgar/data/1046179/000162828026025362"
FILE = "tsm-20251231_htm.xml"
# Reduced TSM example. Only the undimensioned current and prior annual facts belong together.
XML = b"""<xbrl xmlns="http://www.xbrl.org/2003/instance"
    xmlns:dei="http://xbrl.sec.gov/dei/2025" xmlns:iso4217="http://www.xbrl.org/2003/iso4217"
    xmlns:ifrs="https://xbrl.ifrs.org/taxonomy/2025-03-27/ifrs-full" xmlns:ext="urn:custom">
  <context id="fy"><entity><identifier scheme="http://www.sec.gov/CIK">0001046179</identifier></entity>
    <period><startDate>2025-01-01</startDate><endDate>2025-12-31</endDate></period></context>
  <context id="previous"><entity><identifier scheme="http://www.sec.gov/CIK">0001046179</identifier></entity>
    <period><startDate>2024-01-01</startDate><endDate>2024-12-31</endDate></period></context>
  <context id="segment"><entity><identifier scheme="http://www.sec.gov/CIK">0001046179</identifier>
    <segment><ext:member/></segment></entity>
    <period><startDate>2025-01-01</startDate><endDate>2025-12-31</endDate></period></context>
  <unit id="currency"><measure>iso4217:TWD</measure></unit>
  <unit id="shares"><measure>shares</measure></unit>
  <dei:EntityCentralIndexKey contextRef="fy">0001046179</dei:EntityCentralIndexKey>
  <dei:DocumentType contextRef="fy">20-F</dei:DocumentType>
  <dei:DocumentFiscalPeriodFocus contextRef="fy">FY</dei:DocumentFiscalPeriodFocus>
  <dei:DocumentPeriodEndDate contextRef="fy">2025-12-31</dei:DocumentPeriodEndDate>
  <ifrs:RevenueFromContractsWithCustomers contextRef="fy" unitRef="currency">3809054300000</ifrs:RevenueFromContractsWithCustomers>
  <ifrs:RevenueFromContractsWithCustomers contextRef="previous" unitRef="currency">2894307700000</ifrs:RevenueFromContractsWithCustomers>
  <ifrs:Revenue contextRef="segment" unitRef="currency">123</ifrs:Revenue>
  <ifrs:ProfitLoss contextRef="fy" unitRef="shares">43</ifrs:ProfitLoss>
  <ext:Revenue contextRef="fy" unitRef="currency">456</ext:Revenue>
</xbrl>"""


class ArchiveInstanceTests(unittest.TestCase):
    def setUp(self):
        self.directory = {"name": PATH, "item": [{"name": FILE}, {"name": "exhibit.htm"}]}
        self.index = self.enterContext(patch.object(instance, "download", return_value={"directory": self.directory}))
        self.xml = self.enterContext(patch.object(instance, "download_xml", return_value=XML))

    def test_same_filing_annual_monetary_facts_only(self):
        raw, url = instance.fetch_filing_instance(1046179, FILING)
        self.index.assert_called_once_with("https://www.sec.gov" + PATH + "/index.json")
        self.assertEqual(url, f"https://www.sec.gov{PATH}/{FILE}")
        self.xml.assert_called_once_with(url)
        self.assertEqual(raw["cik"], 1046179)
        facts = raw["facts"]["ifrs-full"]
        self.assertEqual(list(facts), ["RevenueFromContractsWithCustomers"])
        rows = facts["RevenueFromContractsWithCustomers"]["units"]["TWD"]
        self.assertEqual(rows, [{**FILING, "start": "2025-01-01", "val": 3809054300000, "fp": "FY"},
                                {**FILING, "start": "2024-01-01", "end": "2024-12-31",
                                 "val": 2894307700000, "fp": "FY"}])

    def test_wrong_context_or_document_identity_is_not_a_filing(self):
        for original, replacement in [(b"0001046179", b"0001046178"), (b"20-F", b"40-F"), (b">FY<", b">Q4<"),
                                      (b"2025-12-31", b"2025-12-30"), (b'id="segment"', b'id="fy"'),
                                      (b"</xbrl>", b"")]:
            self.xml.return_value = XML.replace(original, replacement)
            with self.subTest(original=original), self.assertRaises(DataError) as ctx:
                instance.fetch_filing_instance(1046179, FILING)
            self.assertEqual(ctx.exception.detail["code"], "provider_unavailable")

    def test_40f_us_gaap_and_measure_namespace(self):
        filing = {**FILING, "form": "40-F"}
        xml = XML.replace(b">20-F<", b">40-F<").replace(
            b"https://xbrl.ifrs.org/taxonomy/2025-03-27/ifrs-full", b"http://fasb.org/us-gaap/2025"
        ).replace(b"RevenueFromContractsWithCustomers", b"Revenues").replace(b":TWD", b":CAD")
        self.xml.return_value = xml
        raw, _ = instance.fetch_filing_instance(1046179, filing)
        self.assertEqual(len(raw["facts"]["us-gaap"]["Revenues"]["units"]["CAD"]), 2)
        self.xml.return_value = xml.replace(b"http://www.xbrl.org/2003/iso4217", b"urn:unverified")
        raw, _ = instance.fetch_filing_instance(1046179, filing)
        self.assertFalse(raw["facts"])

    def test_archive_refs_are_bounded_and_unique(self):
        for field, value in (("form", "10-K"), ("accn", "../123"), ("filed", "2024-04-16")):
            with self.assertRaises(DataError):
                instance.fetch_filing_instance(1046179, {**FILING, field: value})
        self.index.assert_not_called()
        self.directory["item"] = [{"name": "../bad_htm.xml"}]
        with self.assertRaises(DataError):
            instance.fetch_filing_instance(1046179, FILING)
        self.directory["item"] = [{"name": FILE}, {"name": "extra_htm.xml"}]
        with self.assertRaises(DataError) as ctx:
            instance.fetch_filing_instance(1046179, FILING)
        self.assertEqual(ctx.exception.detail["code"], "insufficient_fundamentals")
        self.xml.assert_not_called()

    def test_provider_error_survives(self):
        self.xml.side_effect = unavailable("https://www.sec.gov")
        with self.assertRaises(DataError) as ctx:
            instance.fetch_filing_instance(1046179, FILING)
        self.assertEqual(ctx.exception.status_code, 503)
