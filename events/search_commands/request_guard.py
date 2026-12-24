# Copyright (c) 2025-2026 McIndi Solutions, LLC
# This file is part of the Delve project, which is licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the root of this repository for details.

"""Destination rules for the request search command.

By default a request may only reach public addresses. Loopback, link-local,
private, unspecified, multicast and reserved ranges (IPv4 and IPv6) are
refused. Admins can allow chosen hosts or networks with the
DELVE_REQUEST_ALLOWED_NETWORKS setting.

The check runs inside the connection code, on the address that is then used
for the connection. This means there is no gap between the check and the
connect, and every redirect hop is checked the same way.
"""
import ipaddress
import socket
from typing import Iterable, List, Optional

import requests
from django.conf import settings
from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool
from urllib3.exceptions import NewConnectionError
from urllib3.util import connection as urllib3_connection

REQUEST_PERMISSION = "events.use_request_command"
MAX_REDIRECTS = 5


class DestinationNotAllowed(Exception):
    """The destination is not allowed by the request rules."""


# Special-use ranges blocked by name, in addition to the standard library's
# is_global check, so the result does not depend on the Python version.
_BLOCKED_V6 = tuple(ipaddress.ip_network(n) for n in (
    "::/96",              # unspecified, loopback, IPv4-compatible
    "fc00::/7",           # unique local
    "fe80::/10",          # link local
    "fec0::/10",          # site local (deprecated)
    "2001::/23",          # protocol assignments, includes Teredo (2001::/32)
    "2001:db8::/32",      # documentation
    "3fff::/20",          # documentation
    "5f00::/16",          # segment routing SIDs
    "64:ff9b:1::/48",     # local-use NAT64
    "100::/64",           # discard only
    "ff00::/8",           # multicast
))


def _embedded_ipv4(ip: ipaddress.IPv6Address) -> Optional[ipaddress.IPv4Address]:
    if ip.ipv4_mapped:
        return ip.ipv4_mapped
    if ip.sixtofour:
        return ip.sixtofour
    if ip in ipaddress.ip_network("64:ff9b::/96"):
        return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    return None


def is_blocked_ip(ip) -> bool:
    """Return True if the address is not a public unicast address."""
    if isinstance(ip, ipaddress.IPv6Address):
        inner = _embedded_ipv4(ip)
        if inner is not None:
            return is_blocked_ip(inner)
        if any(ip in net for net in _BLOCKED_V6):
            return True
    return (not ip.is_global) or ip.is_multicast


def _allowed_entries() -> List[str]:
    value = getattr(settings, "DELVE_REQUEST_ALLOWED_NETWORKS", [])
    if isinstance(value, str):
        value = value.split(",")
    return [str(v).strip().lower() for v in value if str(v).strip()]


def is_allowed_by_setting(host: str, ip) -> bool:
    """Check a host name and resolved address against the admin allowlist."""
    host = (host or "").strip("[]").lower()
    for entry in _allowed_entries():
        try:
            if ip in ipaddress.ip_network(entry, strict=False):
                return True
        except ValueError:
            if entry == host:
                return True
    return False


def resolve_allowed(host: str, port: int) -> List[str]:
    """Resolve a host and return the addresses a request may use.

    Raises DestinationNotAllowed if none are permitted.
    """
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as e:
        raise NewConnectionError(None, f"Name resolution failed for {host}: {e}") from e
    addresses = []
    for info in infos:
        text = info[4][0].split("%", 1)[0]
        ip = ipaddress.ip_address(text)
        if not is_blocked_ip(ip) or is_allowed_by_setting(host, ip):
            addresses.append(text)
    if not addresses:
        raise DestinationNotAllowed(
            f"Destination {host} is not allowed by the request rules"
        )
    return addresses


def _guarded_new_conn(self):
    addresses = resolve_allowed(self._dns_host, self.port)
    last_error = None
    for address in addresses:
        try:
            return urllib3_connection.create_connection(
                (address, self.port),
                self.timeout,
                source_address=self.source_address,
                socket_options=self.socket_options,
            )
        except OSError as e:
            last_error = e
    raise NewConnectionError(self, f"Failed to establish a new connection: {last_error}")


class GuardedHTTPConnection(HTTPConnection):
    _new_conn = _guarded_new_conn


class GuardedHTTPSConnection(HTTPSConnection):
    _new_conn = _guarded_new_conn


class GuardedHTTPPool(HTTPConnectionPool):
    ConnectionCls = GuardedHTTPConnection


class GuardedHTTPSPool(HTTPSConnectionPool):
    ConnectionCls = GuardedHTTPSConnection


class GuardedAdapter(HTTPAdapter):
    def init_poolmanager(self, *args, **kwargs):
        super().init_poolmanager(*args, **kwargs)
        self.poolmanager.pool_classes_by_scheme = {
            "http": GuardedHTTPPool,
            "https": GuardedHTTPSPool,
        }


def guarded_session() -> requests.Session:
    """Return a session that applies the destination rules to every hop."""
    session = requests.Session()
    session.trust_env = False  # ignore proxy variables, which would bypass the checks
    session.max_redirects = MAX_REDIRECTS
    adapter = GuardedAdapter()
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    return session
