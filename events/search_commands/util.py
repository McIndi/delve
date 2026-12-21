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
        return queryset
    return queryset.filter(user=request.user)


def assert_owner_joins_only(queryset) -> None:
    """Refuse a queryset that follows relations beyond the owner row.

    A path such as ``user__groups__user`` would reach rows that belong to
    other users. The only join allowed is the one to the owner's own row,
    which the owner filter already pins to the signed-in user.
    """
    if not isinstance(queryset, QuerySet):
        return
    query = queryset.query
    if query.is_sliced:
        query = query.clone()
        query.clear_limits()
    compiler = query.get_compiler(using=queryset.db)
    try:
        compiler.as_sql()  # builds every join that ordering, values and filters need
    except Exception:
        # A query that cannot be compiled cannot run either; still check the
        # joins built so far.
        pass
    owner_table = None
    try:
        owner_field = queryset.model._meta.get_field("user")
        owner_table = owner_field.related_model._meta.db_table
    except Exception:
        pass
    base = queryset.model._meta.db_table
    for alias, join in compiler.query.alias_map.items():
        table = getattr(join, "table_name", None)
        if getattr(join, "join_type", None) is None:  # the base table
            continue
        parent = getattr(join, "parent_alias", None)
        base_alias = compiler.query.get_initial_alias()
        if table == owner_table and parent == base_alias:
            continue
        raise PermissionError("Following relations beyond the owner is not allowed")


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
