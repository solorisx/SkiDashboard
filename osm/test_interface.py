import ast
from pathlib import Path
from unittest import mock

from django.test import SimpleTestCase

from osm import osm_interface


class OutboundTimeoutTests(SimpleTestCase):
    def test_every_requests_call_has_a_timeout(self):
        tree = ast.parse(Path(osm_interface.__file__).read_text())
        calls = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "requests"
        ]

        self.assertTrue(calls)
        for call in calls:
            self.assertIn("timeout", [keyword.arg for keyword in call.keywords], f"line {call.lineno}")

    def test_overpass_query_is_sent_with_timeouts(self):
        response = mock.Mock(status_code=200, headers={"Content-Type": "application/json"}, content=b'{"elements": []}')

        with mock.patch.object(osm_interface.requests, "post", return_value=response) as post:
            result = osm_interface.get_osm_data(1, "Way")

        self.assertEqual(result.ways, [])
        self.assertEqual(post.call_args.kwargs["data"], "[timeout:25];way(1);out;")
        self.assertEqual(post.call_args.kwargs["timeout"], osm_interface.OVERPASS_CLIENT_TIMEOUT)
