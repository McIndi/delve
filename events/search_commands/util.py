# Copyright (C) 2025 All rights reserved.
# This file is part of the Delve project, which is licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the root of this repository for details.

import ast
# TODO: import logging
import inspect
from types import GeneratorType

from django.db.models.query import QuerySet
from django.contrib.auth.models import Permission
from django.db import models
from django.db.models import sql
from django.http import HttpRequest, HttpResponse

from events.util import cast

def has_permission_for_model(permission_string: str, model: models.Model, request: HttpRequest) -> bool:
    permission_names = [
        f"{model._meta.app_label}.{perm.codename}" for perm in
        Permission.objects.filter(
            content_type__model=model._meta.model_name
        )
        if permission_string in perm.codename
    ]
    if len(permission_names) > 1:
        raise ValueError(f"Ambiguous permissions found: {permission_names}")
    elif len(permission_names) < 1:
        raise ValueError(f"No {permission_string} permissions found for {model}")
    else:
        if not request.user.has_perm(permission_names[0]):
            return False
    return True


SEARCH_ALL_EVENTS_PERMISSION = "search_all_users_events"


def can_search_all_users_events(user) -> bool:
    """True only if the permission was granted to this user or one of their
    groups. Superusers get no shortcut: it must be granted on purpose."""
    if not getattr(user, "is_authenticated", False) or not getattr(user, "is_active", False):
        return False
    return Permission.objects.filter(
        models.Q(user=user) | models.Q(group__user=user),
        content_type__app_label="events",
        codename=SEARCH_ALL_EVENTS_PERMISSION,
    ).exists()


def scope_to_user(queryset, request: HttpRequest, mode: str = "write"):
    """Limit a queryset to rows owned by the signed-in user.

    ``mode="write"`` (the default) always means own rows only. ``mode="read"``
    lets a holder of the ``search_all_users_events`` permission read all
    events; the result refuses delete and update, and follows no relations.

    Fails closed: a model with no ``user`` relation to the user model is
    refused rather than returned whole.
    """
    model = queryset.model
    if not getattr(request.user, "is_authenticated", False):
        raise PermissionError("Permission denied")
    try:
        field = model._meta.get_field("user")
    except Exception:
        field = None
    user_model = request.user.__class__
    if (
        field is None
        or not getattr(field, "concrete", False)
        or not (field.many_to_one or field.one_to_one)
        or field.related_model is None
        or not issubclass(user_model, field.related_model)
    ):
        raise PermissionError(
            f"{model._meta.label} cannot be searched: it has no per-user ownership"
        )
    already_shared = isinstance(queryset, SharedReadQuerySet)
    if mode == "read" and (
        already_shared
        or (model._meta.label == "events.Event" and can_search_all_users_events(request.user))
    ):
        return guard_queryset(queryset, shared=True)
    if already_shared:
        # Writes and related reads go back to the caller's own rows.
        if queryset.query.is_sliced:
            raise PermissionError(
                "A limited search of all users' events cannot be written to"
            )
        queryset = guard_queryset(queryset, shared=False, force=True)
    if queryset.query.is_sliced:
        # Already scoped by search before it was sliced; Django cannot filter a slice.
        return guard_queryset(queryset)
    return guard_queryset(queryset.filter(user=request.user))


import contextvars

# The queryset a command is working on: (model, annotation names, shared?).
_scope = contextvars.ContextVar("delve_path_scope", default=None)


def set_path_scope(queryset):
    """Remember what field paths may refer to while a command runs."""
    if not isinstance(queryset, QuerySet):
        return None
    annotations = set(queryset.query.annotations) | set(getattr(queryset.query, "extra", {}) or {})
    return _scope.set((queryset.model, annotations, isinstance(queryset, SharedReadQuerySet)))


def reset_path_scope(token) -> None:
    if token is not None:
        _scope.reset(token)


def validate_lookup_path(model, path, annotations=(), shared=False, extra_aliases=()):
    """Allow only the model's own plain fields (and their JSON keys and
    lookups) and, for a normal search, the owner's own plain fields.

    A path that crosses a relation to any other model is refused before a
    query is built, so it cannot compile into a join or a nested subquery.
    """
    from events.search_commands.qs._util import validate_field_path
    path = validate_field_path(path)
    parts = path.split("__")
    first = parts[0]
    # Real fields and relations come first. An annotation can never stand in
    # for one, so a name that is also a real field gets the relation rules.
    try:
        field = model._meta.get_field(first) if first != "pk" else model._meta.pk
    except Exception:
        field = None
    if field is None:
        if first in annotations or first in extra_aliases:
            return path
        raise ValueError(f"Unknown field: {first!r}")
    if not getattr(field, "is_relation", False):
        return path
    owner = None
    try:
        owner = model._meta.get_field("user")
    except Exception:
        pass
    if first == "user_id" or (first == "user" and len(parts) == 1 and not shared):
        return path
    if shared or field is not owner or not field.concrete:
        raise PermissionError(f"Following the relation {first!r} is not allowed")
    # The owner's own record: plain fields only, never the password hash.
    related = field.related_model
    try:
        inner = related._meta.get_field(parts[1])
    except Exception:
        raise PermissionError(f"Following the relation {first!r} is not allowed")
    if inner.is_relation or inner.name == "password":
        raise PermissionError(f"Following the relation {first!r} is not allowed")
    return path


def check_alias_name(name):
    """Refuse an alias that equals a real field or relation of the model."""
    scope = _scope.get()
    if scope is None:
        return name
    model = scope[0]
    names = set()
    for f in model._meta.get_fields():
        names.add(f.name)
        if getattr(f, "attname", None):
            names.add(f.attname)
        if getattr(f, "related_name", None):
            names.add(f.related_name)
    names.add("pk")
    if name in names:
        raise ValueError(f"The name {name!r} is already a field of this model")
    return name


def check_current_path(path, extra_aliases=()):
    """Validate ``path`` against the queryset the running command works on."""
    scope = _scope.get()
    if scope is None:
        return path
    model, annotations, shared = scope
    return validate_lookup_path(model, path, annotations, shared, extra_aliases)


def _check_joins(query, compiler, sql_text=None) -> None:
    """Refuse a compiled query that follows relations beyond the owner row.

    A path such as ``user__groups__user`` would reach rows that belong to
    other users. The only join allowed is the model's own owner field, from
    the base table. Any other relation, even to the same user table, is refused.
    """
    model = query.model
    if model is None:
        return
    try:
        owner_field = model._meta.get_field("user")
    except Exception:
        owner_field = None
    base_alias = query.get_initial_alias() if query.alias_map else None
    shared = isinstance(query, SharedReadQuery)
    for alias, join in query.alias_map.items():
        if getattr(join, "join_type", None) is None:  # the base table
            continue
        if sql_text is not None:
            quoted = compiler.connection.ops.quote_name(getattr(join, "table_name", ""))
            if f"JOIN {quoted}" not in sql_text:
                continue  # trimmed: the statement does not contain this join
        if (
            not shared
            and owner_field is not None
            and getattr(join, "join_field", None) is owner_field
            and getattr(join, "parent_alias", None) == base_alias
        ):
            continue
        raise PermissionError("Following relations beyond the owner is not allowed")


class OwnerQuery(sql.Query):
    """A query that checks its joins every time it is compiled, so the check
    runs before any statement is sent, for every operation (iteration,
    aggregate, count, update, delete, explain)."""

    def get_compiler(self, using=None, connection=None, elide_empty=True):
        compiler = super().get_compiler(using, connection, elide_empty)
        original = compiler.as_sql

        def as_sql(*args, **kwargs):
            result = original(*args, **kwargs)
            text = None
            if isinstance(result, tuple) and result and isinstance(result[0], str):
                text = result[0]
            _check_joins(compiler.query, compiler, text)
            return result

        compiler.as_sql = as_sql
        return compiler


class SharedReadQuery(OwnerQuery):
    """All users' events, read only: no joins at all, not even to the owner."""


class OwnerQuerySet(QuerySet):
    """Delete and update build their own query objects, so check first."""

    def _check_owner_joins(self):
        self.query.get_compiler(using=self.db).as_sql()

    def delete(self):
        self._check_owner_joins()
        return super().delete()

    def update(self, **kwargs):
        self._check_owner_joins()
        return super().update(**kwargs)


class SharedReadQuerySet(OwnerQuerySet):
    """A search of all users' events. It can be read and filtered, never
    written: later commands that write must go back to the caller's own rows."""

    def delete(self):
        raise PermissionError("A search of all users' events is read only")

    def update(self, **kwargs):
        raise PermissionError("A search of all users' events is read only")

    def _raw_delete(self, using):
        raise PermissionError("A search of all users' events is read only")

    def bulk_update(self, *args, **kwargs):
        raise PermissionError("A search of all users' events is read only")


def guard_queryset(queryset, shared=False, force=False):
    """Return the queryset with the owner join check built in.

    ``shared`` builds the read-only all-users form. ``force`` rebuilds a
    shared queryset as an ordinary owner-checked one.
    """
    query = queryset.query
    if shared:
        if isinstance(query, SharedReadQuery) and isinstance(queryset, SharedReadQuerySet):
            return queryset
        guarded = query.clone()
        guarded.__class__ = SharedReadQuery
        return SharedReadQuerySet(model=queryset.model, query=guarded, using=queryset._db)
    if isinstance(query, OwnerQuery) and isinstance(queryset, OwnerQuerySet) and not (
        force or isinstance(queryset, SharedReadQuerySet)
    ):
        return queryset
    guarded = query.clone()
    guarded.__class__ = OwnerQuery
    result = OwnerQuerySet(model=queryset.model, query=guarded, using=queryset._db)
    return result


def assert_owner_joins_only(queryset) -> None:
    """Compile the queryset now and refuse it if it leaves the owner row."""
    if isinstance(queryset, QuerySet):
        queryset = guard_queryset(queryset)
        queryset.query.get_compiler(using=queryset.db).as_sql()


def resolve_model(path: str):
    """Import a model class from a dotted path, refusing anything else."""
    from django.utils.module_loading import import_string
    model = import_string(path)
    if not (inspect.isclass(model) and issubclass(model, models.Model)):
        raise ValueError(f"{path} is not a model")
    return model


# def cast(value):
#     if value.isdigit():
#         return int(value)
#     elif value.replace(".", "", 1).isdigit():
#         return float(value)
#     elif value in ["True", "False"]:
#         return True if value=="True" else False
#     elif value.startswith(("[", "{")):
#         return ast.literal_eval(value)
#     return value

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
