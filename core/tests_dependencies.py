from importlib.metadata import version

import redis
from django.test import SimpleTestCase
from packaging.version import Version


class BrokerDependencyTests(SimpleTestCase):
    def test_redis_py_satisfies_kombu_redis_transport(self):
        """kombu >= 5.7 raises VersionMismatch on start (kombu/transport/redis.py ``_get_client``) if redis-py < 6.1."""
        if Version(version("kombu")) < Version("5.7"):
            self.skipTest("kombu < 5.7 accepts older redis-py")
        self.assertGreaterEqual(redis.VERSION, (6, 1, 0))
