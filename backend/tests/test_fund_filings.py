"""Network-free SEC fund parser tests. Values are synthetic test inputs only."""
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from app import fund_filings as funds
from app.sources import DataError, unavailable


class FundFilings(unittest.TestCase):
    def setUp(self):
        self.directory = {"fields": ["cik", "seriesId", "classId", "symbol"],
                          "data": [[123, "S000000123", "C000000456", "FND"]]}
        self.feed = funds.SERIES.format("S000000123")
        self.url = funds.ARCHIVE.format(123, "000000012326000001") + "primary_doc.xml"
        today = datetime.now(timezone.utc).date()
        self.as_of = str(today - timedelta(days=90))
        self.docs = {
            self.feed: f"""<feed xmlns="http://www.w3.org/2005/Atom">
              <company-info><cik>0000000123</cik></company-info>
              <entry><content><filing-type>NPORT-P</filing-type>
                <accession-number>0000000123-26-000001</accession-number>
                <filing-date>{today}</filing-date>
              </content></entry></feed>""",
            self.url: f"""<edgarSubmission xmlns="http://www.sec.gov/edgar/nport">
              <headerData><submissionType>NPORT-P</submissionType><filerInfo>
                <filer><issuerCredentials><cik>123</cik></issuerCredentials></filer>
                <seriesClassInfo><seriesId>S000000123</seriesId>
                  <classId>C000000455</classId><classId>C000000456</classId>
                </seriesClassInfo>
              </filerInfo></headerData>
              <formData><genInfo><regCik>123</regCik><seriesId>S000000123</seriesId>
                <repPdDate>{self.as_of}</repPdDate><repPdEnd>2099-12-31</repPdEnd>
                <seriesName>Fund Series</seriesName></genInfo>
              <fundInfo><totAssets>120</totAssets><totLiabs>20</totLiabs><netAssets>100</netAssets>
                <returnInfo><monthlyTotReturns>
                  <monthlyTotReturn classId="C000000455" rtn1="25" rtn2="30" rtn3="30"/>
                  <monthlyTotReturn classId="C000000456" rtn1="10" rtn2="-10" rtn3="0"/>
                </monthlyTotReturns></returnInfo></fundInfo>
              <invstOrSecs><invstOrSec/><invstOrSec/></invstOrSecs></formData>
            </edgarSubmission>"""}
        self.enterContext(patch.object(funds, "_directory", None))
        self.enterContext(patch.object(funds, "_reports", {}))
        self.get = self.enterContext(patch.object(funds, "download", return_value=self.directory))
        self.xml = self.enterContext(patch.object(funds, "download_xml", side_effect=lambda u: self.docs[u].encode()))
        self.issuer = self.enterContext(patch.object(funds, "issuer_info", return_value=(123, 2)))

    def check_error(self, code):
        with self.assertRaises(DataError) as result:
            funds.get_fund_metrics("FND", force=True)
        self.assertEqual(result.exception.detail["code"], code)

    def test_series_assets_class_specific_compounding_provenance_and_refresh(self):
        metrics, source = funds.get_fund_metrics("FND")
        self.assertEqual(metrics, {"totalAssets": 120, "totalLiabilities": 20, "netAssets": 100,
                                   "reportedPositions": 2, "classReturn3mPct": -1})
        self.assertEqual(source["asOf"], self.as_of)
        self.assertEqual(source["classId"], "C000000456")
        self.assertEqual(source["currency"], "USD")
        self.assertEqual(source["source"], self.url)
        self.assertIn("0000000123-26-000001-index.htm", source["filingUrl"])
        self.xml.side_effect = unavailable(self.feed)
        self.assertEqual(funds.get_fund_metrics("FND"), (metrics, source))
        self.assertEqual(self.xml.call_count, 2)
        self.check_error("provider_unavailable")

    def test_invalid_and_ambiguous_mapping(self):
        self.directory["data"].append([123, "S000000123", "C000000455", "FND"])
        self.check_error("fund_not_mapped")
        self.issuer.assert_not_called()
        self.directory["data"] = [[123, "S000000123", "C000000455", "OTHER"]]
        self.check_error("fund_not_mapped")
        self.directory["data"] = []
        self.check_error("provider_unavailable")
        self.xml.assert_not_called()

    def test_standalone_filing_requires_unique_mapping_and_no_class_or_series(self):
        self.directory["data"][0][3] = "OTHER"
        self.issuer.return_value = (123, 1)
        self.docs[funds.SERIES.format("0000000123")] = self.docs[self.feed]
        self.check_error("fund_not_mapped")
        doc = self.docs[self.url]
        doc = doc.split("<seriesClassInfo>")[0] + doc.split("</seriesClassInfo>")[1]
        doc = doc.replace("<seriesId>S000000123</seriesId>", "")
        doc = doc.replace("<seriesName>Fund Series</seriesName>", "<regName>Example Trust</regName>")
        doc = doc.replace('<monthlyTotReturn classId="C000000455" rtn1="25" rtn2="30" rtn3="30"/>', "")
        self.docs[self.url] = doc
        self.check_error("fund_not_mapped")
        self.docs[self.url] = doc.replace(' classId="C000000456"', '')
        metrics, source = funds.get_fund_metrics("FND")
        self.assertEqual(metrics["fundReturn3mPct"], -1)
        self.assertNotIn("classReturn3mPct", metrics)
        self.assertEqual(source["scope"], "trust")
        self.assertEqual(source["seriesName"], "Example Trust")
        self.assertIsNone(source["classId"])
        self.issuer.side_effect = unavailable(funds.EXCHANGE_TICKERS)
        self.check_error("provider_unavailable")

    def test_malformed_or_mismatched_document_is_never_used(self):
        original = self.docs[self.url]
        for bad in ("<html/>", "<", original.replace("C000000456", "C000000454"),
                    original.replace("S000000123", "S000000113"), original.replace("123</regCik>", "777</regCik>"),
                    original.replace("100</netAssets>", "1010</netAssets>"),
                    original.replace("100</netAssets>", "NaN</netAssets>")):
            self.docs[self.url] = bad
            self.check_error("provider_unavailable")

    def test_partial_class_returns_cannot_borrow_other_classes(self):
        self.docs[self.url] = self.docs[self.url].replace('rtn1="10"', '')
        metrics, _ = funds.get_fund_metrics("FND")
        self.assertNotIn("classReturn3mPct", metrics)
        self.assertEqual(metrics["netAssets"], 100)

    def test_stale_and_absent_report_are_distinct(self):
        self.docs[self.url] = self.docs[self.url].replace(self.as_of, "2000-01-01")
        self.check_error("stale_fund_filing")
        self.docs[self.feed] = self.docs[self.feed].split("<entry>")[0] + "</feed>"
        self.check_error("insufficient_fund_data")
