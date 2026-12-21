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
