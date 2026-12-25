"""While tests run, connections to other hosts are refused. ``manage.py test`` puts ``network_guard`` around the run.

It covers ``connect``, ``connect_ex`` and ``getaddrinfo`` in this process and the processes forked from it, not UDP
``sendto``, ``gethostbyname``, C libraries such as libpq or child processes a test starts.
"""

import ipaddress
import socket
import sys
import urllib.request
from contextlib import contextmanager
from unittest import mock
from urllib.parse import urlsplit

from django.conf import settings

PROXY_PORTS = {"http": 80, "https": 443, "socks4": 1080, "socks5": 1080, "socks5h": 1080}


class OutsideRequest(BaseException):
    """A test reached for another host. Not an ``Exception``, so that ``except Exception`` can't swallow it."""

    def __init__(self, host, port):
        super().__init__(host, port)  # both in args, so that it can be pickled (--parallel)
        self.host, self.port = host, port

    def __str__(self):
        return f"a test tried to reach {self.host}, port {self.port}; patch the call"


def _text(value):
    return value.decode("ascii", "replace") if isinstance(value, bytes) else value


def _is_local(host):
    if host.lower() in ("", "localhost"):
        return True
    try:
        address = ipaddress.ip_address(host.partition("%")[0])
    except ValueError:
        return False
    address = getattr(address, "ipv4_mapped", None) or address
    return address.is_loopback or address.is_unspecified


def _is_proxy(host, port):
    """Whether this is a proxy named in the environment: what is sent there goes on to another host."""
    for scheme, url in urllib.request.getproxies().items():
        if scheme == "no":
            continue
        try:
            proxy = urlsplit(url if "//" in url else f"//{url}")
            proxy_port = proxy.port or PROXY_PORTS.get(proxy.scheme or scheme)
        except ValueError:
            continue
        if proxy.hostname and str(port) == str(proxy_port):
            if proxy.hostname == host.lower() or (_is_local(proxy.hostname) and _is_local(host)):
                return True
    return False


def _broker_name():
    """The broker's host if it is a service name as in Docker Compose (no dot, and no IPv6 address)."""
    host = urlsplit(settings.CELERY_BROKER_URL or "").hostname
    return host if host and "." not in host and ":" not in host else None


def _database_names():
    """psycopg looks the database's host name up with Python before libpq connects."""
    return {database["HOST"].lower() for database in settings.DATABASES.values() if database.get("HOST")}


@contextmanager
def network_guard():
    """Refuse connections and name lookups for other hosts until the block ends."""
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex
    real_getaddrinfo = socket.getaddrinfo
    broker_addresses = set()

    def check(host, port, *names):
        if not _is_proxy(host, port):
            if _is_local(host) or host.lower() in (_broker_name(), *names) or (host, port) in broker_addresses:
                return
        print(f"Refused during tests: {host}, port {port}", file=sys.__stderr__, flush=True)
        raise OutsideRequest(host, port)

    def getaddrinfo(host, port, *args, **kwargs):
        if host is None:  # to listen on
            return real_getaddrinfo(host, port, *args, **kwargs)
        check(_text(host), port, *_database_names())  # before the name is looked up
        result = real_getaddrinfo(host, port, *args, **kwargs)
        if _text(host).lower() == _broker_name():
            broker_addresses.update(info[4][:2] for info in result)
        return result

    def check_socket(sock, address):
        if sock.family in (socket.AF_INET, socket.AF_INET6):  # everything else, Unix sockets too, stays here
            check(_text(address[0]), address[1])

    def connect(sock, address):
        check_socket(sock, address)
        return real_connect(sock, address)

    def connect_ex(sock, address):
        check_socket(sock, address)
        return real_connect_ex(sock, address)

    with (
        mock.patch.object(socket.socket, "connect", connect),
        mock.patch.object(socket.socket, "connect_ex", connect_ex),
        mock.patch.object(socket, "getaddrinfo", getaddrinfo),
    ):
        yield
