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


def scope_to_user(queryset, request: HttpRequest):
    """Limit a queryset to rows owned by the signed-in user.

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
    if queryset.query.is_sliced:
        # Already scoped by search before it was sliced; Django cannot filter a slice.
        return guard_queryset(queryset)
    return guard_queryset(queryset.filter(user=request.user))


def _check_joins(query, compiler) -> None:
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
    for alias, join in query.alias_map.items():
        if getattr(join, "join_type", None) is None:  # the base table
            continue
        if (
            owner_field is not None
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
            _check_joins(compiler.query, compiler)
            return result

        compiler.as_sql = as_sql
        return compiler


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


def guard_queryset(queryset):
    """Return the queryset with the owner join check built in."""
    query = queryset.query
    if isinstance(query, OwnerQuery) and isinstance(queryset, OwnerQuerySet):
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
