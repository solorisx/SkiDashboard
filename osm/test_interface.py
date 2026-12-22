import ast
import contextlib
import gzip
import tempfile
from pathlib import Path
from unittest import mock

from django.test import SimpleTestCase
import overpy

from osm import osm_downloader, osm_interface


class OutboundTimeoutTests(SimpleTestCase):
    def test_every_requests_call_has_a_timeout(self):
        calls = [
            (path.name, node)
            for path in Path(osm_interface.__file__).parent.rglob("*.py")
            for node in ast.walk(ast.parse(path.read_text()))
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "requests"
        ]

        self.assertEqual({name for name, _ in calls}, {"osm_interface.py", "osm_downloader.py"})
        for name, call in calls:
            self.assertIn("timeout", [keyword.arg for keyword in call.keywords], f"{name}:{call.lineno}")

    def test_overpass_query_is_sent_with_timeouts(self):
        response = mock.Mock(status_code=200, headers={"Content-Type": "application/json"}, content=b'{"elements": []}')

        with mock.patch.object(osm_interface.requests, "post", return_value=response) as post:
            result = osm_interface.get_osm_data(1, "Way")

        self.assertEqual(result.ways, [])
        self.assertEqual(post.call_args.kwargs["data"], "[timeout:25];way(1);out;")
        self.assertEqual(post.call_args.kwargs["timeout"], osm_interface.OVERPASS_CLIENT_TIMEOUT)


def fake_response(content=b"", content_type="application/json", status_code=200, **attributes):
    return mock.Mock(
        status_code=status_code, headers={"Content-Type": content_type}, content=content, ok=True, **attributes
    )


class OutboundIdentificationTests(SimpleTestCase):
    """Patches the session that every requests call goes through, so nothing reaches the network."""

    def assert_identified(self, send):
        self.assertTrue(send.call_args_list)
        for call in send.call_args_list:
            self.assertEqual(call.kwargs["headers"]["User-Agent"], osm_interface.OSM_USER_AGENT)
            self.assertTrue(call.kwargs["timeout"])

    def test_overpass_and_nominatim_requests(self):
        elements = (
            b'{"elements": [{"type": "way", "id": 1, "nodes": [2]},'
            b' {"type": "node", "id": 2, "lat": 46.0, "lon": 7.0}]}'
        )
        nominatim = fake_response(json=mock.Mock(return_value={"address": {"country_code": "ch"}}))

        with mock.patch("requests.Session.request", side_effect=[fake_response(elements), nominatim]) as send:
            self.assertEqual(osm_interface.get_country_code(1, "Way"), "ch")

        self.assertEqual(send.call_count, 2)
        self.assert_identified(send)
        self.assertEqual(send.call_args_list[0].kwargs["headers"]["Content-Type"], "application/x-www-form-urlencoded")

    def test_download_requests(self):
        download = fake_response(iter_content=mock.Mock(return_value=[gzip.compress(b"<osm/>")]))
        responses = [fake_response(text="1"), download]

        with tempfile.TemporaryDirectory() as directory, contextlib.chdir(directory):
            with mock.patch("requests.Session.request", side_effect=responses) as send:
                self.assertTrue(osm_downloader.load_osm())

        self.assertEqual(send.call_count, 2)
        self.assert_identified(send)
        for call in send.call_args_list:
            self.assertEqual(call.kwargs["timeout"], osm_downloader.DOWNLOAD_TIMEOUT)


class OverpassErrorTests(SimpleTestCase):
    def test_bad_request_carries_the_server_messages(self):
        body = (
            b'<html><body>\n<p><strong style="color:#FF0000">Error</strong>: line 1: parse error </p>\n'
            b'<p><strong style="color:#FF0000">Error</strong>: line 2: static error </p>\n</body></html>'
        )
        response = fake_response(body, content_type="text/html", status_code=400)

        with mock.patch("requests.Session.request", return_value=response):
            with self.assertRaises(overpy.exception.OverpassBadRequest) as raised:
                osm_interface.get_osm_data(1, "Way")

        self.assertEqual(raised.exception.msgs, ["Error: line 1: parse error ", "Error: line 2: static error "])
