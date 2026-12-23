# Copyright (C) 2025 All rights reserved.
# This file is part of the Delve project, which is licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the root of this repository for details.

"""Read and check the REST API throttle settings at startup.

DRF only looks at the first letter of the period and fails with a KeyError on
the first request when a rate is malformed. These helpers fail at startup
with a message that names the setting.
"""

import os
import re

from django.core.exceptions import ImproperlyConfigured

RATE_PATTERN = re.compile(r'^(\d+)/(sec|min|hour|day)$')


def rate_from_env(name, default):
    """Return the rate string in env var ``name``, or fail if it is malformed."""
    value = os.getenv(name, default).strip()
    match = RATE_PATTERN.match(value)
    if not match or int(match.group(1)) < 1:
        raise ImproperlyConfigured(
            f"{name}={value!r} is not a valid rate. Use 'count/period' with a "
            f"count of 1 or more and a period of sec, min, hour or day, "
            f"for example '60/min'."
        )
    return value


def num_proxies_from_env(name, default=0):
    """Return the proxy count in env var ``name``, or fail if it is not an integer of 0 or more."""
    raw = os.getenv(name, str(default)).strip()
    try:
        value = int(raw)
    except ValueError:
        raise ImproperlyConfigured(f"{name}={raw!r} is not an integer.")
    if value < 0:
        raise ImproperlyConfigured(f"{name}={value} must be 0 or more.")
    return value
