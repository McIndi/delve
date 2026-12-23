# Copyright (c) 2025-2026 McIndi Solutions, LLC
# This file is part of the Delve project, which is licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the root of this repository for details.

import sys
import ast
import logging
import inspect
from io import StringIO
from itertools import chain
from types import GeneratorType
from collections.abc import Mapping
import django.core.exceptions
from django.utils.timezone import get_current_timezone

from django.db.models.query import (
    QuerySet,
    ValuesIterable,
)
from django.conf import settings
from django.utils import timezone
from zoneinfo import ZoneInfo

from django.db.models import Model
from django.forms.models import model_to_dict

def deep_update(d, u, depth=-1):
    """
    Recursively merge or update dict-like objects. 
    >>> update({'k1': {'k2': 2}}, {'k1': {'k2': {'k3': 3}}, 'k4': 4})
    {'k1': {'k2': {'k3': 3}}, 'k4': 4}
    """
    for k, v in u.items():
        if isinstance(v, Mapping) and not depth == 0:
            r = deep_update(d.get(k, {}), v, depth=max(depth - 1, -1))
            d[k] = r
        elif isinstance(d, Mapping):
            d[k] = u[k]
        else:
            d = {k: u[k]}
    return d


def _explicit(value, forms, what):
    """Split ``form:value`` where the form is one of ``forms``. No guessing."""
    text = str(value) if value is not None else ""
    form, sep, rest = text.partition(":")
    if not sep or form not in forms or rest == "":
        raise ValueError(
            f"{what} must be written as one of: "
            + ", ".join(f"{f}:<value>" for f in forms)
        )
    return form, rest


def run_query(id, owner=None, **kwargs):
    """Run a saved query without a signed-in user (for example from a schedule).

    Both arguments are required and use one explicit form each; nothing is
    guessed.

    ``id``: ``id:<query uuid>`` or ``name:<query name>``.
    ``owner``: ``id:<user uuid>`` or ``username:<username>``.

    The query is looked up once, bound to that owner, and must match exactly
    one saved query. The search runs as that owner, who must be active, and
    sees only that owner's data. Anything else is refused.
    """
    from uuid import UUID
    from django.db.models import Q
    from events.models import Query, require_active_identity

    if owner is None:
        raise ValueError("run_query needs an owner: owner='username:<name>' or owner='id:<uuid>'")
    owner_form, owner_value = _explicit(owner, ("id", "username"), "owner")
    query_form, query_value = _explicit(id, ("id", "name"), "query")
    try:
        who = Q(user__pk=UUID(owner_value)) if owner_form == "id" else Q(user__username=owner_value)
        what = Q(pk=UUID(query_value)) if query_form == "id" else Q(name=query_value)
    except ValueError:
        raise ValueError("An id must be a UUID")
    # One lookup. More than one match, or none, is refused.
    matches = list(Query.objects.select_related("user").filter(who, what)[:2])
    if len(matches) != 1:
        raise ValueError(
            "Expected exactly one saved query for this owner and id or name, "
            f"found {len(matches)}"
        )
    query = matches[0]

    class fake_request:
        user = require_active_identity(query.user)
    events = query.resolve(request=fake_request, context=kwargs)
    return events


def cast(value):
    try:
        return ast.literal_eval(value)
    except SyntaxError:
        try:
            from dateutil.parser import parse
            return parse(value)
        except ValueError:
            return value
    except ValueError:
        return value

def is_results(data):
    if isinstance(data, GeneratorType) or inspect.isgeneratorfunction(data) or isinstance(data, list) or isinstance(data, QuerySet):
        return True
    return False

def ensure_list(data):
    if isinstance(data, GeneratorType) or inspect.isgeneratorfunction(data):
        return list(data)
    elif isinstance(data, QuerySet):
        return list(data.values())
    elif isinstance(data, list):
        return data
    else:
        raise ValueError(f"Cannot convert {type(data)} to list.")
    
def custom_model_to_dict(instance):
    """
    Convert a model instance to a dictionary, including all fields.
    """
    opts = instance._meta
    data = {}
    for f in chain(opts.concrete_fields, opts.private_fields, opts.many_to_many):
        data[f.name] = f.value_from_object(instance)
    return data

user_tz = ZoneInfo(settings.TIME_ZONE)
def localize_datetimes(obj):
    for key, value in obj.items():
        if isinstance(value, timezone.datetime):
            if timezone.is_naive(value):
                value = timezone.make_aware(value, get_current_timezone())
            obj[key] = value.astimezone(user_tz)
    return obj

def resolve(events):
    from events.models import BaseEvent
    log = logging.getLogger(__name__)
    # if isinstance(events, QuerySet):
    #     log.debug(f"Casting matching events, detected {type(events)}")
    #     events = list(events.values())
    if hasattr(events, "_iterable_class") and events._iterable_class == ValuesIterable:
        log.debug(f"Casting matching events, detected {type(events)}")
        # log.info(f"Found {type(events)=}")
        events = list(events)
    elif isinstance(events, Model):
        log.debug(f"Casting matching events, detected {type(events)}")
        # log.info(f"Found {type(events)=}")
        # events = events.as_dict()
        events = custom_model_to_dict(events)
    elif isinstance(events, QuerySet):
        log.debug(f"Casting matching events, detected {type(events)}")
        log.info(f"Found {type(events)=}")
        events = list(events.values())
    while isinstance(events, GeneratorType) or inspect.isgeneratorfunction(events):
        log.debug(f"Casting matching events, detected {type(events)}({events})")
        log.debug("swapping stdout and stderr")
        orig_stderr = sys.stderr
        orig_stdout = sys.stdout
        sys.stderr = StringIO()
        sys.stdout = StringIO()
        try:
            log.debug(f"Attempting to cast events to list")
            events = list(events)
            log.debug(f"Successfully cast events as list, {len(events)} events found")
        except (Exception, SystemExit) as exception:
            log.exception("An unhandled exception occurred")
            try:
                sys.stderr.seek(0)
                sys.stdout.seek(0)
            except:
                log.exception("An Unhandled exception occurred.")
            return [
                {
                    "stdout": sys.stdout.read(),
                    "stderr": sys.stderr.read(),
                    "exception": str(exception),
                    "matching_events": events,
                },
            ]
        finally:
            log.debug("replacing original stdout and stderr")
            sys.stderr = orig_stderr
            sys.stdout = orig_stdout

    if isinstance(events, list):
        log.debug(f"Found matching_events: {events}")
        # Peek at the data type of the first item
        if events and isinstance(events[0], BaseEvent):
            log.debug(f"Found list of Events, converting to dicts")
            events = [custom_model_to_dict(event) for event in events]
            log.debug(f"Successfully converted to dicts")
        if events and isinstance(events[0], dict):
            # keys is a set of all keys from all events in matching_events
            log.debug(f"Found list of dicts, attempting to ensure all keys are present in each event.")
            keys = set(chain.from_iterable(events))
            log.debug(f"Found keys: {keys}")
            for item in events:
                # Add None to fill any missing values
                # log.debug(f"Found item: {item}")
                if isinstance(item, dict):
                    localize_datetimes(item)
                    # log.debug(f"Adding missing keys")
                    try:
                        item.update({key: item.get(key, None) for key in keys})
                    except:
                        log.debug(f"Found item: {type(item)}({item})")
                        raise
    return events
