"""Transport checks shared by SEC Atom, N-PORT and annual filing XML."""
from unittest import TestCase
from unittest.mock import patch

from app.sources import DataError, download_xml

URL = "https://www.sec.gov/Archives/edgar/example.xml"


class XMLTransport(TestCase):
    def setUp(self):
        self.request = self.enterContext(patch("app.sources.requests.get"))
        self.response = self.request.return_value.__enter__.return_value
        self.response.status_code = 200

    def test_accepts_both_sec_encodings_and_preserves_bytes(self):
        for encoding in ("ISO-8859-1", "UTF-8"):
            body = f'<?xml version="1.0" encoding="{encoding}"?><feed>café</feed>'.encode(encoding)
            self.response.iter_content.return_value = [body[:10], body[10:]]
            self.assertEqual(download_xml(URL), body)
            self.assertFalse(self.request.call_args.kwargs["allow_redirects"])

    def test_no_redirects_empty_documents_dtd_or_oversized_files(self):
        for parts in ([b"  "], [b"<!DOC", b"TYPE xml><xml/>"], ["<xml/>".encode("utf-16")],
                      [b'<?xml version="1.0" encoding="utf-7"?><xml/>'], [b"z" * 65536] * 321):
            self.response.iter_content.return_value = parts
            with self.assertRaises(DataError) as error:
                download_xml(URL)
            self.assertEqual(error.exception.detail["code"], "provider_unavailable")
        self.response.status_code = 302
        with self.assertRaises(DataError) as error:
            download_xml(URL)
        self.assertEqual(error.exception.detail["upstreamStatus"], 302)
