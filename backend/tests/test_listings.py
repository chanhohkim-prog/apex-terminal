"""Offline checks for directory classifications and unambiguous symbol aliases."""
import unittest
from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

from app import listings
from app.sources import DataError


def directory(*rows):
    stamp = datetime.now(ZoneInfo("America/New_York")).strftime("%m%d%Y%H:%M")
    return "\n".join((
        "Nasdaq Traded|Symbol|Security Name|Listing Exchange|ETF|Test Issue|NASDAQ Symbol",
        *rows, f"File Creation Time: {stamp}|||||",
    ))


class DirectoryCoverage(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(listings, "_directory", None))
        self.download = self.enterContext(patch.object(listings, "download"))

    def test_instrument_comes_before_underlying(self):
        for name, etf, expected in (
            ("Invesco QQQ Trust, Series 1", "Y", "etf"),
            ("iShares Preferred and Income Securities ETF", "Y", "etf"),
            ("Leverage Shares 2X Long ETN Daily ETF", "Y", "etf"),
            ("MicroSectors FANG+ 3X Leveraged ETNs", "Y", "etn"),
            ("iPath Series B S&P 500 VIX Short-Term Futures ETN", "N", "etn"),
            ("Alibaba American Depositary Shares each representing eight Ordinary share", "N", "adr"),
            ("Nanobiotix S.A. - ADSs", "N", "adr"),
            ("Petrobras American Depositary Shares representing Preferred Shares", "N", "adr"),
            ("Bank Depositary Shares, representing Preferred Stock, Series GG", "N", "preferred"),
            ("Bank Non Cumulative Perpetual Conv Pfd Ser L", "N", "preferred"),
            ("Alphabet Inc. - Class C Capital Stock", "N", "common_stock"),
            ("Shopify Inc. - Class A Subordinate Voting Shares", "N", "common_stock"),
            ("Preferred Bank - Common Stock", "N", "common_stock"),
            ("Right to receive one ordinary share", "N", "right"),
            ("Units consisting of one Common Stock and one warrant", "N", "unit"),
            ("Warrants to purchase Class B Common Stock", "N", "warrant"),
            ("Senior Notes due 2030", "N", "debt"),
            ("Nuveen Preferred & Income Opportunities Fund", "N", "fund"),
            ("Income Fund 7.375% Term Preferred Shares due 2028", "N", "preferred"),
            ("Taiwan Semiconductor Manufacturing Company Ltd.", "N", "other"),
            ("Depositary Shares", "N", "other"),
        ):
            with self.subTest(name=name):
                self.assertEqual(listings.classify_security(name, etf), expected)

    def test_class_and_preferred_are_distinct_in_both_quote_providers(self):
        self.download.return_value = directory(
            "Y|ABC.A|Class A Common Stock|N|N|N|ABC.A",
            "Y|ABC$A|Series A Preferred Stock|N|N|N|ABC-A",
            "Y|BRK.B|Berkshire Hathaway Inc. New Common Stock|N|N|N|BRK.B",
            "Y|BAC$L|Bank of America Corporation Non Cumulative Perpetual Conv Pfd Ser L|N|N|N|BAC-L",
            "Y|TY$|Tri Continental Corporation Preferred Stock|N|N|N|TY-",
            "Y|AAC.W|Warrants to purchase one Class A ordinary share|N|N|N|AAC+",
            "Y|AAC.U|Units, each consisting of one ordinary share and one warrant|N|N|N|AAC=",
            "Y|AIIA.R|Rights to receive one Class A Ordinary Share|N|N|N|AIIA^",
            "Y|NE.A|Noble Corporation plc Tranche 2 Warrants|N|N|N|NE+A",
            "Y|QQQ|Invesco QQQ Trust, Series 1|Q|Y|N|QQQ",
        )
        for raw, yahoo, history, kind in (
            ("ABC.A", "ABC-A", "ABC.A", "common_stock"),
            ("ABC$A", "ABC-PA", "ABC-A", "preferred"),
            ("BRK.B", "BRK-B", "BRK.B", "common_stock"),
            ("BAC$L", "BAC-PL", "BAC-L", "preferred"),
            ("TY$", "TY-P", "TY-", "preferred"),
            ("AAC.W", "AAC-WT", "AAC+", "warrant"),
            ("AAC.U", "AAC-UN", "AAC=", "unit"),
            ("AIIA.R", "AIIA-RI", "AIIA^", "right"),
            ("NE.A", "NE-WTA", "NE+A", "warrant"),
            ("QQQ", "QQQ", "QQQ", "etf"),
        ):
            with self.subTest(symbol=raw):
                result = listings.validate_symbol(raw.lower())
                self.assertEqual(result, listings.validate_symbol(yahoo))
                canonical, listing = result
                self.assertEqual((canonical, listing["directorySymbol"], listing["marketHistorySymbol"],
                                  listing["securityType"]), (yahoo, raw, history, kind))
        # Provider-only codes must not select a preferred share or a different class.
        for absent in ("BAC-L", "TY.P", "ABC", "BRK-A", "QQQP"):
            with self.assertRaises(DataError) as missing:
                listings.validate_symbol(absent)
            self.assertEqual(missing.exception.detail["code"], "symbol_not_found")
        self.download.assert_called_once_with(listings.DIRECTORY, plain=True)

    def test_unknown_identifiers_cannot_be_used_to_fetch_another_instrument(self):
        self.download.return_value = directory("Y|AAA|First Common Stock|N|N|N|BBB",
                                               "Y|ABC.A|Series B Warrants|N|N|N|ABC+B")
        _, listing = listings.validate_symbol("AAA")
        self.assertIsNone(listing["marketHistorySymbol"])
        with self.assertRaises(DataError) as unverified:
            listings.validate_symbol("ABC.A")
        self.assertEqual(unverified.exception.detail["code"], "unverified_provider_symbol")

    def test_ambiguous_alias_does_not_leak_a_different_listing(self):
        self.download.return_value = directory("Y|AAA$|Preferred Stock|N|N|N|AAA-",
                                               "Y|AAA.P|Class P Common Stock|N|N|N|AAA.P",
                                               "Y|BBB|Unrelated Common Stock|N|N|N|BBB")
        for alias in ("AAA$", "AAA.P", "AAA-P"):
            with self.assertRaises(DataError) as ambiguous:
                listings.validate_symbol(alias)
            self.assertEqual(ambiguous.exception.detail["code"], "ambiguous_symbol")
        self.assertEqual(listings.validate_symbol("BBB")[0], "BBB")

    def test_bad_etf_field_is_a_directory_failure(self):
        self.download.return_value = directory("Y|QQQ|Invesco QQQ Trust, Series 1|Q||N|QQQ")
        with self.assertRaises(DataError) as failure:
            listings.validate_symbol("QQQ")
        self.assertEqual(failure.exception.detail["code"], "provider_unavailable")
