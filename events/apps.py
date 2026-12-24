# Copyright (c) 2025-2026 McIndi Solutions, LLC
# This file is part of the Delve project, which is licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the root of this repository for details.

from django.apps import AppConfig


class EventsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'events'

    def ready(self):
        from .signals import (
            validate_global_context,
            create_global_context,
        )

        from django.db.models.signals import post_migrate
        post_migrate.connect(create_request_permission, sender=self)


def create_request_permission(sender, **kwargs):
    """Create the permissions that an admin grants on purpose.

    ``use_request_command`` gates the request search command.
    ``search_all_users_events`` lets a user search and read events of all
    users (read only). Neither is granted to any group or user.
    """
    from django.contrib.auth.models import Permission
    from django.contrib.contenttypes.models import ContentType
    from django.apps import apps

    using = kwargs.get("using", "default")
    try:
        event = apps.get_model("events", "Event")
    except LookupError:
        return
    content_type = ContentType.objects.db_manager(using).get_for_model(event)
    for codename, name in (
        ("use_request_command", "Can use the request search command"),
        ("search_all_users_events", "Can search and read the events of all users"),
    ):
        Permission.objects.using(using).get_or_create(
            content_type=content_type,
            codename=codename,
            defaults={"name": name},
        )
