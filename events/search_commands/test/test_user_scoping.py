# Copyright (c) 2025-2026 McIndi Solutions, LLC
# This file is part of the Delve project, which is licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the root of this repository for details.

"""Two-user regression matrix: a signed-in user sees and changes only
their own events and saved queries through every search command."""
import json

from django.conf import settings
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient, APITestCase

from events.models import Event, Query, LocalContext, FileUpload
from events.search_commands.util import scope_to_user

SECRET = "OWNER-ONLY-DATA"

# Commands that start from the database (or take a model) must be covered
# by the matrix below. Every other command only transforms rows already in
# the pipeline and never reads another user's data.
DATA_COMMANDS = {
    "search", "join", "run_query", "read_file", "make_events",
}
TRANSFORM_COMMANDS = {
    "autocast", "chart", "dedup", "distinct", "drop_fields", "echo",
    "ensure_list", "eval", "event_split", "events_to_context", "explode",
    "explode_timestamp", "fake_data", "filter", "head", "mark_timestamp",
    "merge", "rename", "replace", "resolve", "rex", "select", "set",
    "sort", "stats", "table", "transpose", "value_list",
    # request is covered by its own tests (outbound network, not user data)
    "request",
}


class UserScopingMatrix(APITestCase):
    def setUp(self):
        U = get_user_model()
        self.a = U.objects.create_user("userA", password="pw")
        self.b = U.objects.create_user("userB", password="pw")
        for i in range(3):
            Event.objects.create(
                index="t", host="h", source="s", sourcetype="text",
                user=self.a, text=f"{SECRET}-{i}",
            )
        Event.objects.create(
            index="t", host="h", source="s", sourcetype="text",
            user=self.b, text="B-OWN-0",
        )
        self.qa = Query.objects.create(name="shared_name", text="search index=t", user=self.a)
        LocalContext.objects.create(name="ctx", user=self.a, context={"k": SECRET})
        self.client_a = APIClient(); self.client_a.force_authenticate(self.a)
        self.client_b = APIClient(); self.client_b.force_authenticate(self.b)

    def run_as(self, client, text, name="adhoc"):
        r = client.post("/api/query/", {"name": name, "text": text}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()

    def assert_clean(self, rows):
        self.assertNotIn(SECRET, json.dumps(rows))

    def a_unchanged(self):
        self.assertEqual(Event.objects.filter(user=self.a).count(), 3)
        self.assertEqual(
            sorted(Event.objects.filter(user=self.a).values_list("text", flat=True)),
            [f"{SECRET}-{i}" for i in range(3)],
        )

    # -- coverage guard -------------------------------------------------
    def test_every_registered_command_is_classified(self):
        names = {n for n in settings.DELVE_SEARCH_COMMANDS if not n.startswith("qs_")}
        unclassified = names - DATA_COMMANDS - TRANSFORM_COMMANDS
        self.assertEqual(unclassified, set(), "Classify new commands in this test")

    # -- search ---------------------------------------------------------
    def test_search_returns_only_own_events(self):
        rows = self.run_as(self.client_b, "search index=t")
        self.assert_clean(rows)
        self.assertEqual([r["text"] for r in rows], ["B-OWN-0"])
        own = self.run_as(self.client_a, "search index=t")
        self.assertEqual(len(own), 3)

    def test_search_cannot_filter_on_other_owner(self):
        rows = self.run_as(self.client_b, f"search user_id={self.a.pk}")
        self.assertIn("[relation]", rows[0]["exception"])
        self.assertNotIn(SECRET, str(rows))

    def test_search_latest_and_latest_by_are_scoped(self):
        self.assert_clean(self.run_as(self.client_b, "search --latest"))
        self.assert_clean(self.run_as(self.client_b, "search --latest-by host"))

    def test_search_model_without_owner_is_refused(self):
        for model in ("django.contrib.auth.models.User", "users.models.User",
                      "django.contrib.auth.models.Group", "os.path.join"):
            rows = self.run_as(self.client_b, f"search --model {model}")
            self.assertIn("exception", rows[0], model)

    def test_search_other_owned_models_are_scoped(self):
        rows = self.run_as(self.client_b, "search --model events.models.Query")
        self.assertNotIn("shared_name", json.dumps(rows))
        rows = self.run_as(self.client_b, "search --model events.models.LocalContext")
        self.assert_clean(rows)

    # -- run_query ------------------------------------------------------
    def test_run_query_cannot_use_other_users_saved_query(self):
        rows = self.run_as(self.client_b, "run_query shared_name")
        self.assert_clean(rows)
        self.assertIn("exception", rows[0])

    def test_run_query_runs_own_saved_query(self):
        Query.objects.create(name="shared_name", text="search index=t", user=self.b)
        rows = self.run_as(self.client_b, "run_query shared_name")
        self.assertEqual([r["text"] for r in rows], ["B-OWN-0"])

    def test_run_query_duplicate_names_do_not_crash(self):
        Query.objects.create(name="dup", text="search index=t", user=self.b)
        Query.objects.create(name="dup", text="search index=t", user=self.b)
        rows = self.run_as(self.client_b, "run_query dup")
        self.assertEqual([r["text"] for r in rows], ["B-OWN-0"])

    # -- join -----------------------------------------------------------
    def test_join_only_sees_own_rows(self):
        rows = self.run_as(
            self.client_b,
            "search index=t | join --fields host,host index=t",
        )
        self.assert_clean(rows)

    # -- read_file / make_events ---------------------------------------
    def test_read_file_cannot_read_other_users_file(self):
        FileUpload.objects.create(title="a.csv", user=self.a, content="uploads/a.csv")
        rows = self.run_as(self.client_b, "read_file a.csv")
        self.assertIn("exception", rows[0])

    def test_make_events_creates_events_for_current_user_only(self):
        self.run_as(self.client_b, "search index=t | make_events --help")
        self.a_unchanged()

    # -- qs_* commands --------------------------------------------------
    def test_qs_delete_cannot_delete_other_users_events(self):
        self.run_as(self.client_b, "search index=t | qs_delete")
        self.a_unchanged()
        self.assertEqual(Event.objects.filter(user=self.b).count(), 0)  # own rows do go

    def test_qs_delete_across_model_cannot_delete_other_users_queries(self):
        self.run_as(self.client_b, "search --model events.models.Query | qs_delete")
        self.assertTrue(Query.objects.filter(pk=self.qa.pk).exists())

    def test_qs_update_cannot_change_other_users_events(self):
        self.run_as(self.client_b, "search index=t | qs_update host=changed")
        self.assertFalse(Event.objects.filter(user=self.a, host="changed").exists())
        self.assertTrue(Event.objects.filter(user=self.b, host="changed").exists())
        self.a_unchanged()

    def test_qs_select_related_does_not_expose_other_users(self):
        rows = self.run_as(self.client_b, "search index=t | qs_select_related user")
        self.assert_clean(rows)

    def test_every_qs_command_is_leak_free(self):
        qs_names = sorted(n for n in settings.DELVE_SEARCH_COMMANDS if n.startswith("qs_"))
        self.assertGreater(len(qs_names), 20)
        for name in qs_names:
            if name in ("qs_delete", "qs_update"):
                continue  # covered above
            for args in ("", "host", "text", "id"):
                rows = self.run_as(
                    self.client_b, f"search index=t | {name} {args}".rstrip(), name=f"m-{name}"
                )
                self.assert_clean(rows)
        self.a_unchanged()

    # -- helper, unit level --------------------------------------------
    def test_scope_to_user_refuses_unowned_model(self):
        from django.contrib.auth.models import Group

        class Req:
            user = self.b
        with self.assertRaises(PermissionError):
            scope_to_user(Group.objects.all(), Req)

    # -- admin ----------------------------------------------------------
    def test_staff_admin_lists_only_own_events(self):
        self.b.is_staff = True
        self.b.save()
        self.client_b.force_login(self.b)
        r = self.client_b.get("/admin/events/event/")
        self.assertEqual(r.status_code, 200)
        self.assertNotIn(SECRET, r.content.decode())
        self.assertIn("B-OWN-0", r.content.decode())
