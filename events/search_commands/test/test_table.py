# Copyright (c) 2025-2026 McIndi Solutions, LLC
# This file is part of the Delve project, which is licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the root of this repository for details.

"""This test module is meant to test the table search
command, located at events.search_commands.table.
"""
import json
from unittest.mock import MagicMock
from typing import Any

from django.urls import reverse
from django.contrib.auth import get_user_model
from django.conf import settings

from rest_framework import status
from rest_framework.authtoken.models import Token
from rest_framework.test import (
    APITestCase,
    APIRequestFactory,
    APIClient,
)

from events.models import (
    Event,
    Query,
)

TEST_USER = "testuser"
TEST_USER_PASS = "testuser"
TEST_ADMIN = "testadmin"
TEST_ADMIN_PASS = "testadmin"

class TableTests(APITestCase):
    def setUp(self, *args: Any, **kwargs: Any) -> None:
        """For preparation, we are going to setup a user and
        an APIClient and add ten Events.
        """
        self.factory = APIRequestFactory()
        self.client = APIClient()
        self.user = get_user_model().objects.create_user(
            username='testuser',
            email='testuser@test.com',
            password='testuser',
        )
        self.user.save()
        self.events = []
        for i in range(10):
            event = Event.objects.create(
                index="test",
                host="127.0.0.1",
                source="test",
                sourcetype="json",
                user=self.user,
                text=json.dumps(
                    {
                        "foo": i,
                        "bar": i % 2,
                    }
                )
            )
            event.extract_fields()
            event.process()
            event.save()
            self.events.append(event)
        super().setUp(*args, **kwargs)

    def test_table(self) -> None:
        """Test the table command to ensure it correctly selects
        specific fields from the result set and formats them as a table.
        """
        query = Query(
            name="test",
            text="search index=test | table -f foo",
            user=self.user,
        )
        results = query.resolve(
            request=MagicMock(user=self.user),
        )
        self.assertEqual(len(results['data']), 10)
        self.assertEqual(results['visualization'], 'table')

    def test_cells_are_raw_json_not_html_escaped(self) -> None:
        """The table command returns values as they are. A string with markup
        and a structured value with literal entity text must come back
        unchanged; the client is responsible for showing them as text.
        """
        markup = "<b data-probe=1>X</b>"
        entity_text = {"note": "&amp;lt; and &lt;", "n": 1}
        event = Event.objects.create(
            index="raw",
            host="127.0.0.1",
            source=markup,
            sourcetype="json",
            user=self.user,
            text=json.dumps({"markup": markup, "structured": entity_text}),
        )
        event.extract_fields()
        event.process()
        event.save()
        query = Query(
            name="raw",
            text="search index=raw | table -f source extracted_fields",
            user=self.user,
        )
        results = query.resolve(request=MagicMock(user=self.user))
        source_cell, structured_cell = results['data'][0]
        self.assertEqual(source_cell, json.dumps(markup))
        self.assertEqual(
            json.loads(structured_cell),
            {"markup": markup, "structured": entity_text},
        )
        self.assertIn("&amp;lt; and &lt;", structured_cell)
