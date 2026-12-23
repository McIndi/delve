# Copyright (c) 2025-2026 McIndi Solutions, LLC
# This file is part of the Delve project, which is licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the root of this repository for details.

"""The owner join is the model's own owner field, and unattended runs are
bound to an explicit owner and one saved query."""
from django.contrib.auth import get_user_model
from django.db import connection, models
from django.test import TestCase, TransactionTestCase
from django.test.utils import isolate_apps

from events.models import Query
from events.search_commands.util import scope_to_user
from events.util import run_query


class OwnerFieldJoinTests(TransactionTestCase):
    def test_other_relation_to_the_user_table_is_refused(self):
        with isolate_apps("events"):
            User = get_user_model()

            class Reviewed(models.Model):
                user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="+")
                reviewer = models.ForeignKey(User, on_delete=models.CASCADE, related_name="+")
                note = models.CharField(max_length=20)

                class Meta:
                    app_label = "events"

            with connection.schema_editor() as editor:
                editor.create_model(Reviewed)
            try:
                owner = User.objects.create_user("own", password="pw")
                other = User.objects.create_user("oth", password="pw")
                Reviewed.objects.create(user=owner, reviewer=other, note="n")

                class Req:
                    user = owner

                scoped = scope_to_user(Reviewed.objects.all(), Req)
                # following the owner field is allowed
                self.assertEqual(len(list(scoped.order_by("user__username"))), 1)
                # following any other relation to the same table is refused
                for call in (
                    lambda: list(scoped.order_by("reviewer__username")),
                    lambda: list(scoped.values("reviewer__username")),
                    lambda: scoped.filter(reviewer__username="oth").count(),
                    lambda: scoped.filter(reviewer__username="oth").delete(),
                ):
                    with self.assertRaises(PermissionError):
                        call()
                self.assertEqual(Reviewed.objects.count(), 1)
            finally:
                with connection.schema_editor() as editor:
                    editor.delete_model(Reviewed)


class BoundScheduleTests(TestCase):
    def setUp(self):
        U = get_user_model()
        self.a = U.objects.create_user("userA", password="pw")
        self.b = U.objects.create_user("userB", password="pw")
        self.qa = Query.objects.create(name="q", text="search index=t", user=self.a)
        self.qb = Query.objects.create(name="q", text="search index=t", user=self.b)

    def test_name_only_schedule_is_refused(self):
        with self.assertRaises(ValueError):
            run_query("q")
        with self.assertRaises(ValueError):
            run_query(str(self.qa.pk))

    def test_unsaved_text_is_refused(self):
        with self.assertRaises(ValueError):
            run_query("name:search index=t", owner="username:userA")

    def test_lookup_is_one_query_bound_to_the_owner(self):
        from django.test.utils import CaptureQueriesContext
        with CaptureQueriesContext(connection) as ctx:
            run_query("name:q", owner="username:userA")
        lookups = [x for x in ctx.captured_queries if 'FROM "events_query"' in x["sql"]]
        self.assertEqual(len(lookups), 1)
        # the principal cannot switch: a new query for another user changes nothing
        Query.objects.create(name="q", text="search index=t", user=self.b)
        with self.assertRaises(ValueError):
            run_query("name:q", owner="username:userB")  # now two matches for userB: fail

    def test_owner_scoped_name_must_match_exactly_one(self):
        Query.objects.create(name="dup", text="search index=t", user=self.a)
        Query.objects.create(name="dup", text="search index=t", user=self.a)
        with self.assertRaises(ValueError):
            run_query("name:dup", owner="username:userA")
        with self.assertRaises(ValueError):
            run_query("name:missing", owner="username:userA")

    def test_id_must_belong_to_the_stated_owner(self):
        run_query(f"id:{self.qa.pk}", owner="username:userA")
        with self.assertRaises(ValueError):
            run_query(f"id:{self.qa.pk}", owner="username:userB")
        run_query(f"id:{self.qa.pk}", owner=f"id:{self.a.pk}")

    def test_inactive_or_unknown_owner_is_refused(self):
        self.a.is_active = False
        self.a.save()
        with self.assertRaises(PermissionError):
            run_query("name:q", owner="username:userA")
        with self.assertRaises(ValueError):
            run_query("name:q", owner="username:nobody")


class ExplicitIdentifierTests(TestCase):
    """Owner and query identifiers use one explicit form each; never both."""

    def setUp(self):
        U = get_user_model()
        self.real = U.objects.create_user("realuser", password="pw")
        # A username that looks exactly like another account's id.
        self.lookalike = U.objects.create_user(str(self.real.pk), password="pw")
        self.q_real = Query.objects.create(name="n", text="search index=t", user=self.real)
        # A query whose name looks exactly like another query's id.
        self.q_named_like_id = Query.objects.create(
            name=str(self.q_real.pk), text="search index=t", user=self.real)

    def test_bare_identifiers_are_refused(self):
        with self.assertRaises(ValueError):
            run_query("name:n", owner="realuser")
        with self.assertRaises(ValueError):
            run_query("name:n", owner=str(self.real.pk))
        with self.assertRaises(ValueError):
            run_query("n", owner="username:realuser")
        with self.assertRaises(ValueError):
            run_query(str(self.q_real.pk), owner="username:realuser")

    def test_username_that_looks_like_an_id_is_only_a_username(self):
        Query.objects.create(name="n", text="search index=t", user=self.lookalike)
        # explicit id form selects the real account's query, not the lookalike's
        run_query("name:n", owner=f"id:{self.real.pk}")
        from django.test.utils import CaptureQueriesContext
        captured = {}
        import events.models as m
        original = m.require_active_identity
        def spy(user):
            captured["user"] = user
            return original(user)
        m.require_active_identity = spy
        try:
            run_query("name:n", owner=f"id:{self.real.pk}")
            self.assertEqual(captured["user"].pk, self.real.pk)
            run_query("name:n", owner=f"username:{self.lookalike.username}")
            self.assertEqual(captured["user"].pk, self.lookalike.pk)
        finally:
            m.require_active_identity = original

    def test_username_form_never_matches_an_id(self):
        # No account has the username "<real id>" except the lookalike; the
        # username form must not fall back to matching ids.
        self.lookalike.delete()
        with self.assertRaises(ValueError):
            run_query("name:n", owner=f"username:{self.real.pk}")

    def test_query_name_that_looks_like_an_id_is_only_a_name(self):
        # name form finds the query called like an id; id form finds by id.
        rows = run_query(f"name:{self.q_real.pk}", owner=f"id:{self.real.pk}")
        self.assertIsInstance(rows, list)
        # id form never falls back to a name
        with self.assertRaises(ValueError):
            run_query(f"id:{self.q_named_like_id.name}-x", owner=f"id:{self.real.pk}")
        run_query(f"id:{self.q_real.pk}", owner=f"id:{self.real.pk}")

    def test_malformed_forms_are_refused(self):
        for q, o in (("id:notauuid", f"id:{self.real.pk}"),
                     ("name:n", "id:notauuid"),
                     ("name:", f"id:{self.real.pk}"),
                     ("name:n", "username:"),
                     ("other:n", f"id:{self.real.pk}")):
            with self.assertRaises(ValueError, msg=(q, o)):
                run_query(q, owner=o)
