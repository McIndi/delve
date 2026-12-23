# Copyright (c) 2025-2026 McIndi Solutions, LLC
# This file is part of the Delve project, which is licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the root of this repository for details.

from django.contrib import admin

from .models import (
    Query,
    Event,
    GlobalContext,
    LocalContext,
    FileUpload,
)

class OwnRowsAdminMixin:
    """Staff who are not superusers see and change only their own rows."""

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        if request.user.is_superuser:
            return qs
        return qs.filter(user=request.user)

    def get_readonly_fields(self, request, obj=None):
        fields = list(super().get_readonly_fields(request, obj))
        if not request.user.is_superuser and "user" not in fields:
            fields.append("user")
        return fields

    def save_model(self, request, obj, form, change):
        if not request.user.is_superuser:
            obj.user = request.user
        super().save_model(request, obj, form, change)


@admin.register(FileUpload)
class FileUploadAdmin(OwnRowsAdminMixin, admin.ModelAdmin):
    list_display = (
        "id",
        "created",
        "modified",
        "user",
        "content",
        "title",
    )
    search_fields = (
        "id",
        "created",
        "modified",
        "user",
        "title",
    )

@admin.register(GlobalContext)
class GlobalContextAdmin(OwnRowsAdminMixin, admin.ModelAdmin):
    list_display = (
        "id",
        "created",
        "modified",
        "user",
        "context",
    )
    search_fields = (
        "id",
        "created",
        "modified",
        "user",
        "context",
    )

@admin.register(LocalContext)
class LocalContextAdmin(OwnRowsAdminMixin, admin.ModelAdmin):
    list_display = (
        "id",
        "created",
        "modified",
        "user",
        "name",
        "context",
    )
    search_fields = (
        "id",
        "created",
        "modified",
        "user",
        "name",
        "context",
    )

@admin.register(Event)
class EventAdmin(OwnRowsAdminMixin, admin.ModelAdmin):
    list_display = (
        "id",
        "created",
        # "modified",
        "host",
        "index",
        "source",
        "sourcetype",
        "text",
        "extracted_fields",
    )
    search_fields = (
        "id",
        "created",
        # "modified",
        "host",
        "index",
        "source",
        "sourcetype",
        "text",
        "extracted_fields",
    )

@admin.register(Query)
class QueryAdmin(OwnRowsAdminMixin, admin.ModelAdmin):
    list_display = (
        "name",
        "id",
        "created",
        "modified",
        "text",
    )
    search_fields = (
        "id",
        "created",
        "modified",
        "text",
    )
