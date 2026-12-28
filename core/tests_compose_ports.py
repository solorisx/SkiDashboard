"""The ports of the local services in docker-compose.yaml, read as plain text."""

import re

from django.conf import settings
from django.test import SimpleTestCase

OPEN_TO_THE_NETWORK = {"web"}  # the app itself, also opened from a phone


def published_ports():
    """``(service, entry)`` for each line of a ``ports:`` list; another way of writing one gives the line itself."""
    service, in_ports = None, False
    for line in (settings.BASE_DIR / "docker-compose.yaml").read_text().splitlines():
        text = line.split("#")[0].rstrip()
        if not text:
            continue
        if name := re.fullmatch(r"  ([\w-]+):", text):
            service, in_ports = name[1], False
        elif text.lstrip().startswith("ports:"):
            in_ports = text.strip() == "ports:"
            if not in_ports:
                yield service, text.strip()
        elif in_ports and text.lstrip().startswith("- "):
            yield service, text.lstrip()[2:].strip().strip("\"'")
        else:
            in_ports = False


class ComposePortsTests(SimpleTestCase):
    def test_ports_are_published_on_this_computer_only(self):
        ports = list(published_ports())
        self.assertLessEqual({"web", "db", "redis"}, {service for service, _ in ports})
        for service, entry in ports:
            if service not in OPEN_TO_THE_NETWORK:
                with self.subTest(service=service):
                    self.assertTrue(entry.startswith("127.0.0.1:"), entry)
