# Copyright (C) 2025 All rights reserved.
# This file is part of the Delve project, which is licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the root of this repository for details.

"""Field paths are checked before any query is built: no path may cross a
relation to another model, whatever SQL Django would compile it into."""
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient, APITestCase

from events.models import Event, Query, LocalContext

RELATION_TERMS = [
    # search terms (filter, exclude with "!", lookups, subquery-style lookups)
    "search user__groups__name=Users",
    "search !user__groups__name=Users",
    "search !user__queries__name=a_saved",
    "search user__queries__name=a_saved",
    "search user__queries__name__in=['a_saved']",
    "search user__local_contexts__name=ctx",
    "search user__groups__user__username__startswith=user",
    "search user__password__startswith=pbkdf2",
    "search user__user_permissions__codename=view_event",
    "search --order-by user__groups__name",
    "search --order-by user__queries__name",
    "search --latest-by user__groups__name",
    # query commands
    "search | qs_filter user__groups__name=Users",
    "search | qs_exclude user__groups__name=Users",
    "search | qs_exclude user__queries__name=a_saved",
    "search | qs_exclude user__local_contexts__name=ctx",
    "search | qs_filter user__queries__name__in=['a_saved']",
    "search | qs_filter Q(user__queries__name='a_saved')",
    "search | qs_exclude Q(user__groups__name='Users')",
    "search | qs_order_by user__groups__name",
    "search | qs_order_by user__queries__name",
    "search | qs_values user__queries__name",
    "search | qs_values user__groups__name",
    "search | qs_defer user__password",
    "search | qs_distinct user__groups__name",
    "search | qs_annotate n=Count('user__queries')",
    "search | qs_annotate n=Count(user__groups)",
    "search | qs_aggregate n=Count(user__queries)",
    "search | qs_aggregate n=Max(user__local_contexts__name)",
    "search | qs_group_by user__groups__name",
    "search | qs_having user__queries__name__gt=a",
    "search | qs_latest user__groups__name",
    "search | qs_earliest user__queries__created",
    "search | qs_dates user__queries__created day ASC",
    "search | qs_alias n=F('user__queries__name') | qs_count",
    "search | qs_annotate n=KT(user__queries__text)",
    # subquery and exists style expressions are not available at all
    "search | qs_filter Exists(user__queries)",
    "search | qs_annotate n=Subquery(user__queries)",
    "search | qs_filter id__in=Subquery(user__queries)",
]


class RelationPathBase(APITestCase):
    def setUp(self):
        U = get_user_model()
        self.a = U.objects.create_user("userA", password="pw")
        self.b = U.objects.create_user("userB", password="pw")
        self.analyst = U.objects.create_user("analyst", password="pw")
        self.analyst.user_permissions.add(Permission.objects.get(codename="search_all_users_events"))
        self.analyst = U.objects.get(pk=self.analyst.pk)
        for u, t in ((self.a, "A-EVENT"), (self.b, "B-EVENT")):
            Event.objects.create(index="t", host="h", source="s", sourcetype="text", user=u, text=t)
        Query.objects.create(name="a_saved", text="search index=t", user=self.a)
        LocalContext.objects.create(name="ctx", user=self.a, context={})

    def search_as(self, user, text):
        c = APIClient()
        c.force_authenticate(user)
        r = c.post("/api/query/", {"name": "n", "text": text}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()


class RelationPathTests(RelationPathBase):
    def check(self, user):
        for text in RELATION_TERMS:
            with CaptureQueriesContext(connection) as ctx:
                rows = self.search_as(user, text)
            self.assertTrue(rows and "exception" in rows[0], f"{user.username}: {text} -> {str(rows)[:120]}")
            # nothing about the protected tables was read
            sql = " ".join(q["sql"].lower() for q in ctx.captured_queries
                           if "events_event" in q["sql"].lower() and q["sql"].lower().startswith("select"))
            for table in ("auth_group", "events_query", "events_localcontext", "auth_permission"):
                self.assertNotIn(table, sql, f"{user.username}: {text}")

    def test_normal_search_refuses_every_relation_path(self):
        self.check(self.b)

    def test_shared_search_refuses_every_relation_path(self):
        self.check(self.analyst)

    def test_shared_search_refuses_the_owner_relation_too(self):
        for text in ("search user__username=userA", "search | qs_values user__username",
                     "search | qs_order_by user__username", "search | qs_order_by user",
                     "search | qs_filter user__date_joined__gt='2000-01-01'"):
            rows = self.search_as(self.analyst, text)
            self.assertIn("exception", rows[0], text)

    def test_own_plain_fields_and_json_keys_still_work(self):
        for text in ("search index=t", "search host=h --order-by -created", "search user_id=" + repr(str(self.b.pk)),
                     "search | qs_filter extracted_fields__foo__gt=1", "search | qs_order_by host",
                     "search | qs_values host text", "search | qs_annotate n=Lower(host) | qs_filter n='h'",
                     "search | qs_aggregate n=Count(id)", "search | qs_filter pk__isnull=False"):
            rows = self.search_as(self.b, text)
            self.assertNotIn("exception", str(rows)[:200], text)

    def test_owner_relation_allows_only_plain_own_fields_in_normal_search(self):
        rows = self.search_as(self.b, "search user__username=userB")
        self.assertEqual([r["text"] for r in rows], ["B-EVENT"])
        self.assertIn("exception", self.search_as(self.b, "search user__password__startswith=x")[0])
        self.assertIn("exception", self.search_as(self.b, "search user__groups__name=Users")[0])
