# Copyright (C) 2025 All rights reserved.
# This file is part of the Delve project, which is licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the root of this repository for details.

"""Throttles for the REST API.

Scopes and settings (see docs/admin/Configuration.md):

* ``anon``: per client IP, for requests with no authenticated user.
* ``user``: per authenticated user.
* ``ingest``: per authenticated user, for the ``ingress/`` endpoint and for
  the ingest service user (``DELVE_INGEST_USERNAME``). These requests do not
  count against ``user``, so shipping events cannot use up the budget of
  other API calls, and the other way round.
* wrong Basic auth passwords: counted per client IP by ``BasicAttemptLimiter``
  against the ``anon`` rate.
"""

import time

from django.conf import settings
from django.core.cache import cache

from rest_framework.throttling import SimpleRateThrottle, UserRateThrottle


def is_ingest_request(request, view):
    user = getattr(request, 'user', None)
    if user is None or not user.is_authenticated:
        return False
    if getattr(view, 'ingest_throttle', False):
        return True
    if getattr(settings, 'DELVE_INGEST_ENABLED', False):
        name = getattr(settings, 'DELVE_INGEST_USERNAME', None)
        return bool(name) and user.get_username() == name
    return False


class GeneralUserRateThrottle(UserRateThrottle):
    """The ``user`` scope, skipped for requests the ingest scope covers."""

    def get_cache_key(self, request, view):
        if is_ingest_request(request, view):
            return None
        return super().get_cache_key(request, view)


class IngestRateThrottle(SimpleRateThrottle):
    scope = 'ingest'

    def get_cache_key(self, request, view):
        if not is_ingest_request(request, view):
            return None
        return self.cache_format % {'scope': self.scope, 'ident': request.user.pk}


class BasicAttemptLimiter:
    """Fixed-window counter of Basic auth attempts per client IP.

    ``reserve`` adds one attempt and tells the caller if it is over the limit.
    It uses ``cache.add`` and ``cache.incr``, which are atomic in the cache
    backends Django ships, so parallel requests cannot all read "under the
    limit" and then all go on to check a password. ``release`` takes the
    attempt back after a correct password, so only wrong passwords stay counted.
    """

    scope = 'basic_attempts'

    def __init__(self, ident):
        self.ident = ident
        # The anon rate. Reading it through SimpleRateThrottle keeps one parser.
        throttle = SimpleRateThrottle.__new__(SimpleRateThrottle)
        throttle.scope = 'anon'
        self.num_requests, self.duration = throttle.parse_rate(throttle.get_rate())
        self.key = f'throttle_{self.scope}_{ident}'
        self.start_key = f'{self.key}_start'

    def reserve(self):
        """Return 0 if the attempt may go ahead, else seconds to wait."""
        if cache.add(self.key, 0, self.duration):
            cache.set(self.start_key, time.time(), self.duration)
        try:
            count = cache.incr(self.key)
        except ValueError:
            # The window ended between add and incr. Start a new one.
            cache.add(self.key, 0, self.duration)
            cache.set(self.start_key, time.time(), self.duration)
            count = cache.incr(self.key)
        if count <= self.num_requests:
            return 0
        started = cache.get(self.start_key)
        if started is None:
            return self.duration
        return max(1, int(self.duration - (time.time() - started)) + 1)

    def release(self):
        try:
            cache.decr(self.key)
        except ValueError:
            pass
