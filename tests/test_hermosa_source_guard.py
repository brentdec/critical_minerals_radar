"""Read-only fixture checks for the source-specific Hermosa acquisition guard."""

from __future__ import annotations

import datetime as dt
import io
import unittest
from dataclasses import replace
from unittest.mock import patch
from urllib.request import Request

from critical_minerals_radar import monitoring

CHAIN = (
    "https://south32hermosa.com/en_US/",
    "https://south32hermosa.com/en_US",
    "https://www.south32hermosa.com/en_US",
    "https://www.south32hermosa.com/en_us",
)
BODY = b"<html><body>South32 Hermosa: zinc and manganese.</body></html>"
TIME = dt.datetime(2026, 12, 22, 18, 14, 45, tzinfo=dt.UTC)
SOURCE = monitoring.SourceDefinition(
    "src-2cd703b1f0c8037b", "hermosa", "company_project_page", "South32 Hermosa",
    CHAIN[0], "weekly", "html", 4, True,
)


class _Response(io.BytesIO):
    def __init__(self, *, body=BODY, status=200, url=CHAIN[-1], content_type="text/html; charset=utf-8"):
        super().__init__(body)
        self.status = status
        self.url = url
        self.headers = {"Content-Type": content_type, "Last-Modified": "Tue, 22 Dec 2026 15:48:37 GMT"}


class _FixtureOpener:
    """Call actual redirect handler without ever opening a socket."""

    def __init__(self, guard, redirects, response):
        self.guard = guard
        self.redirects = redirects
        self.response = response
        self.followed = []

    def open(self, request, *, timeout):
        if request.full_url != CHAIN[0] or timeout != 30.0:
            raise AssertionError("unexpected request")
        for code, target in self.redirects:
            request = self.guard.redirect_request(request, None, code, "fixture", {}, target)
            self.followed.append(request.full_url)
        return self.response


class HermosaSourceGuardTests(unittest.TestCase):
    def setUp(self):
        self.redirects = [(301, target) for target in CHAIN[1:]]

    def fetch(self, *, redirects=None, response=None, source=SOURCE):
        redirects = self.redirects if redirects is None else redirects
        response = _Response() if response is None else response
        self.opener = None

        def factory(guard):
            self.opener = _FixtureOpener(guard, redirects, response)
            return self.opener

        with patch.object(monitoring, "build_opener", side_effect=factory), patch.object(
            monitoring, "urlopen", side_effect=AssertionError("real network forbidden")
        ):
            return monitoring.fetch_document(source, fetched_at=TIME)

    def test_actual_fetch_accepts_exact_redirect_chain_and_visible_identity(self):
        doc = self.fetch()
        self.assertEqual(self.opener.followed, list(CHAIN[1:]))
        self.assertEqual((doc.body, doc.http_status, doc.final_url, doc.fetched_at),
                         (BODY, 200, CHAIN[-1], TIME))
        self.assertEqual(doc.last_modified, "Tue, 22 Dec 2026 15:48:37 GMT")

    def test_unknown_redirect_rejected_before_follow(self):
        for target in ("https://example.test/en_US", "http://south32hermosa.com/en_US",
                       CHAIN[1] + "?tracking=1", CHAIN[2], CHAIN[1] + "/extra"):
            with self.subTest(target=target):
                with self.assertRaisesRegex(monitoring.MonitoringError, "redirect held"):
                    self.fetch(redirects=[(301, target)])
                self.assertEqual(self.opener.followed, [])

    def test_unexpected_redirect_status_rejected_before_follow(self):
        for status in (302, 303, 307, 308):
            with self.subTest(status=status):
                with self.assertRaisesRegex(monitoring.MonitoringError, "redirect held"):
                    self.fetch(redirects=[(status, CHAIN[1])])
                self.assertEqual(self.opener.followed, [])

    def test_fourth_redirect_and_missing_hops_held(self):
        with self.assertRaisesRegex(monitoring.MonitoringError, "redirect held"):
            self.fetch(redirects=self.redirects + [(301, CHAIN[-1])])
        self.assertEqual(self.opener.followed, list(CHAIN[1:]))
        with self.assertRaisesRegex(monitoring.MonitoringError, "response held"):
            self.fetch(redirects=self.redirects[:-1])

    def test_wrong_final_response_status_or_url_held(self):
        for response in (_Response(status=204), _Response(url=CHAIN[2])):
            with self.subTest(status=response.status, url=response.url):
                with self.assertRaisesRegex(monitoring.MonitoringError, "response held"):
                    self.fetch(response=response)

    def test_wrong_content_type_and_script_only_markers_held(self):
        with self.assertRaisesRegex(monitoring.MonitoringError, "content type held"):
            self.fetch(response=_Response(content_type="application/pdf"))
        for body in (b"<html>Hermosa South32 zinc</html>",
                     b"<html><body>Unavailable</body><script>Hermosa South32 zinc manganese</script></html>",
                     b""):
            with self.subTest(body=body):
                with self.assertRaisesRegex(monitoring.MonitoringError, "content identity held"):
                    self.fetch(response=_Response(body=body))

    def test_changed_canonical_registry_identity_held_before_fetch(self):
        for source in (replace(SOURCE, url=CHAIN[-1]), replace(SOURCE, project_id="stibnite"),
                       replace(SOURCE, parser_strategy="pdf")):
            with self.subTest(source=source):
                with self.assertRaisesRegex(monitoring.MonitoringError, "definition held"):
                    self.fetch(source=source)
                self.assertIsNone(self.opener)

    def test_existing_byte_limit_held(self):
        with patch.object(monitoring, "MAX_SOURCE_BYTES", 2):
            with self.assertRaisesRegex(monitoring.MonitoringError, "exceeds"):
                self.fetch()

    def test_other_source_preserves_previous_urlopen_path_and_content_behavior(self):
        other = replace(SOURCE, source_id="src-0123456789abcdef", project_id="stibnite",
                        url="https://example.test/project")
        response = _Response(body=b"not HTML", url=other.url, content_type="text/plain")
        with patch.object(monitoring, "build_opener", side_effect=AssertionError("unexpected guard")), patch.object(
            monitoring, "urlopen", return_value=response
        ) as original:
            doc = monitoring.fetch_document(other, fetched_at=TIME)
        self.assertIsInstance(original.call_args.args[0], Request)
        self.assertEqual(original.call_args.args[0].full_url, other.url)
        self.assertEqual(doc.body, b"not HTML")


if __name__ == "__main__":
    unittest.main()
