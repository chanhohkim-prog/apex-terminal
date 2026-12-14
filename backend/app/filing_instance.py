"""Recover issuer-level facts from one SEC-extracted foreign annual XBRL instance."""
import re
from datetime import date, datetime, timedelta, timezone
from xml.etree import ElementTree as ET

from app.sources import DataError, download, download_xml, unavailable

ARCHIVE = "https://www.sec.gov/Archives/edgar/data"
X = "{http://www.xbrl.org/2003/instance}"
ISO = "http://www.xbrl.org/2003/iso4217"
TAXONOMIES = {
    "ifrs-full": r"https?://xbrl\.ifrs\.org/taxonomy/[0-9]{4}-[0-9]{2}-[0-9]{2}/ifrs-full",
    "us-gaap": r"https?://fasb\.org/us-gaap/[0-9]{4}",
    "dei": r"https?://xbrl\.sec\.gov/dei/[0-9]{4}",
}


class _InstanceTree(ET.TreeBuilder):
    """Measure text is a QName. Only resolve unambiguous root-level bindings."""
    def __init__(self):
        super().__init__()
        self.namespaces = {}
        self.count = 0

    def start_ns(self, prefix, uri):
        if not self.count:
            self.namespaces[prefix] = uri
        elif prefix in self.namespaces and self.namespaces[prefix] != uri:
            raise ValueError("Rebound namespace")

    def doctype(self, name, pubid, system):
        raise ValueError("Unexpected DTD")

    def start(self, tag, attrs):
        self.count += 1
        if self.count > 150_000:
            raise ValueError("Oversized filing")
        return super().start(tag, attrs)


def _contexts(root, cik):
    contexts = {}
    for context in root.findall(X + "context"):
        key = context.attrib["id"]
        if key in contexts:
            raise ValueError("Ambiguous context")
        contexts[key] = None
        # A bare entity identifier and a period exclude all segment/scenario dimensions.
        if (len(context) != 2 or context[0].tag != X + "entity" or len(context[0]) != 1
                or context[1].tag != X + "period"):
            continue
        identifier = context[0][0]
        if (identifier.tag != X + "identifier" or identifier.get("scheme") != "http://www.sec.gov/CIK"
                or identifier.text != f"{cik:010d}"):
            continue
        period = context[1]
        if len(period) == 1:
            contexts[key] = {"end": date.fromisoformat(period.findtext(X + "instant")).isoformat()}
        elif len(period) == 2:
            start = date.fromisoformat(period.findtext(X + "startDate"))
            end = date.fromisoformat(period.findtext(X + "endDate"))
            if 350 <= (end - start).days <= 380:
                contexts[key] = {"start": start.isoformat(), "end": end.isoformat()}
    return contexts


def _extract(xml, cik, filing):
    tree = _InstanceTree()
    root = ET.fromstring(xml, parser=ET.XMLParser(target=tree))
    if root.tag != X + "xbrl":
        raise ValueError("Not an XBRL instance")
    contexts = _contexts(root, cik)
    units = {}
    for unit in root.findall(X + "unit"):
        key = unit.attrib["id"]
        if key in units:
            raise ValueError("Ambiguous unit")
        units[key] = None
        if len(unit) == 1 and unit[0].tag == X + "measure":
            prefix, _, code = (unit[0].text or "").strip().partition(":")
            if tree.namespaces.get(prefix) == ISO and re.fullmatch("[A-Z]{3}", code):
                units[key] = code

    taxonomy = {f"{{{uri}}}": name for name, pattern in TAXONOMIES.items()
                for uri in tree.namespaces.values() if re.fullmatch(pattern, uri)}
    expected = {"EntityCentralIndexKey": f"{cik:010d}", "DocumentFiscalPeriodFocus": "FY",
                "DocumentType": filing["form"], "DocumentPeriodEndDate": filing["end"]}
    identity, observations = set(), []
    for fact in root:
        context = fact.get("contextRef")
        if (not contexts.get(context) or len(fact) or not fact.text or
                fact.get("{http://www.w3.org/2001/XMLSchema-instance}nil") in ("true", "1")):
            continue
        ns, sep, tag = fact.tag.partition("}")
        name = taxonomy.get(ns + sep)
        if name == "dei" and tag in expected:
            if fact.text.strip() != expected[tag]:
                raise ValueError("Wrong filing identity")
            identity.add((context, tag))
        elif name in ("ifrs-full", "us-gaap") and units.get(fact.get("unitRef")):
            observations.append((name, tag, contexts[context], units[fact.get("unitRef")], fact.text.strip()))

    if len(identity) != len(expected) or len({ctx for ctx, _ in identity}) != 1:
        raise ValueError("Incomplete filing identity")
    current = contexts[next(iter(identity))[0]]
    if current["end"] != filing["end"] or "start" not in current:
        raise ValueError("Wrong reporting period")
    previous_end = (date.fromisoformat(current["start"]) - timedelta(days=1)).isoformat()
    facts = {}
    for name, tag, period, currency, text in observations:
        if period["end"] != previous_end and period not in (current, {"end": current["end"]}):
            continue
        if not re.fullmatch(r"[+-]?[0-9]{1,30}(?:\.[0-9]{1,20})?", text):
            continue
        value = float(text) if "." in text else int(text)
        values = facts.setdefault(name, {}).setdefault(tag, {"units": {}})["units"]
        values.setdefault(currency, []).append({**period, "val": value, "fp": "FY", "form": filing["form"],
                                                "accn": filing["accn"], "filed": filing["filed"]})
    return {"cik": cik, "facts": facts}


def fetch_filing_instance(cik, filing):
    """Validate archive identity, then return only non-dimensional monetary facts and their URL."""
    url = ARCHIVE
    try:
        accession = filing["accn"]
        if (type(cik) is not int or not 0 < cik < 10**10 or filing["form"] not in ("20-F", "40-F")
                or not re.fullmatch(r"[0-9]{10}-[0-9]{2}-[0-9]{6}", accession)
                or not date.fromisoformat(filing["end"]) <= date.fromisoformat(filing["filed"])
                <= datetime.now(timezone.utc).date()):
            raise ValueError("Invalid DEI reference")
        base = f"{ARCHIVE}/{cik}/{accession.replace('-', '')}"
        url = base + "/index.json"
        directory = download(url)["directory"]
        if "https://www.sec.gov" + directory["name"] != base:
            raise ValueError("Wrong filing directory")
        items = [i for i in directory["item"] if i["name"].endswith("_htm.xml")]
        if len(items) != 1:
            raise DataError("insufficient_fundamentals", "해당 해외 연차보고서의 XBRL 원문을 하나로 특정할 수 없습니다.",
                            url, 422)
        filename = items[0]["name"]
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,180}_htm\.xml", filename):
            raise ValueError("Invalid SEC file name")
        url = base + "/" + filename
        return _extract(download_xml(url), cik, filing), url
    except (ET.ParseError, TypeError, AttributeError, ValueError, OverflowError, LookupError) as exc:
        raise unavailable(url) from exc
