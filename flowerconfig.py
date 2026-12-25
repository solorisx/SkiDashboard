"""Settings the job monitor (Flower) reads from its working directory.

It starts only with a login, the login covers ``/metrics``, and it asks workers neither for their settings nor for
waiting and scheduled tasks. The rules and what skips this file: docs/dev-guide.md, "Job monitor (Flower)".
"""

import sys

from flower.inspector import Inspector
from flower.views.monitor import Metrics
from tornado.options import options
from tornado.web import authenticated


def _is_login(entry):
    name, colon, password = entry.partition(":")
    return bool(name and colon) and len(password) >= 16 and entry.isascii()


# The message never quotes the value
if not options.basic_auth or not all(map(_is_login, options.basic_auth)):
    sys.exit(
        "Flower not started: set FLOWER_BASIC_AUTH to name:password, with a name, a password of 16 characters or more, "
        "and only ASCII characters. A comma separates logins."
    )

Metrics.get = authenticated(Metrics.get)

# The monitor shows jobs, not settings or what jobs were called with
Inspector.inspect_methods = tuple(
    method for method in Inspector.inspect_methods if method not in ("conf", "reserved", "scheduled")
)
