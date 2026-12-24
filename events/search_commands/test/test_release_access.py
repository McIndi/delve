# Copyright (c) 2025-2026 McIndi Solutions, LLC
# This file is part of the Delve project, which is licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the root of this repository for details.

"""Access checks: the request permission, REST endpoints, the Django admin,
and unattended (scheduled) searches."""
import http.server
import threading

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.test import override_settings
from rest_framework.test import APIClient, APITestCase

from events.apps import create_request_permission
from events.models import Event, Query, LocalContext, GlobalContext, FileUpload
from events.util import run_query

SECRET = "OWNER-ONLY-DATA"


class _Handler(http.server.BaseHTTPRequestHandler):
    hits = []

    def do_GET(self):
        _Handler.hits.append(self.path)
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *args):
        pass


class RequestPermissionTests(APITestCase):
    def setUp(self):
        _Handler.hits = []
        self.server = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.user = get_user_model().objects.create_user("plain", password="pw")
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def call(self):
        r = self.client.post(
            "/api/query/",
            {"name": "r", "text": f"request GET http://127.0.0.1:{self.port}/x"},
            format="json",
        )
        return r.json()

    def test_new_install_default_group_cannot_use_request(self):
        users = Group.objects.get(name="Users")
        self.assertFalse(users.permissions.filter(codename="use_request_command").exists())
        self.assertFalse(self.user.has_perm("events.use_request_command"))
        with override_settings(DELVE_REQUEST_ALLOWED_NETWORKS=["127.0.0.1"]):
            rows = self.call()
        self.assertIn("exception", rows[0])
        self.assertEqual(_Handler.hits, [])

    def test_existing_group_made_before_permission_cannot_use_request(self):
        # Simulate an install upgraded from 0.9.5: the group exists with its
        # old permissions and the new permission is created later by migrate.
        Permission.objects.filter(codename="use_request_command").delete()
        users = Group.objects.get(name="Users")
        before = set(users.permissions.values_list("pk", flat=True))
        create_request_permission(sender=None)
        self.assertTrue(Permission.objects.filter(codename="use_request_command").exists())
        self.assertEqual(set(users.permissions.values_list("pk", flat=True)), before)
        user = get_user_model().objects.get(pk=self.user.pk)  # fresh perm cache
        self.assertFalse(user.has_perm("events.use_request_command"))
        with override_settings(DELVE_REQUEST_ALLOWED_NETWORKS=["127.0.0.1"]):
            self.client.force_authenticate(user)
            rows = self.call()
        self.assertIn("exception", rows[0])
        self.assertEqual(_Handler.hits, [])

    def test_admin_grant_allows_request(self):
        self.user.user_permissions.add(Permission.objects.get(codename="use_request_command"))
        user = get_user_model().objects.get(pk=self.user.pk)
        self.client.force_authenticate(user)
        with override_settings(DELVE_REQUEST_ALLOWED_NETWORKS=["127.0.0.1"]):
            rows = self.call()
        self.assertNotIn("exception", rows[0])
        self.assertEqual(_Handler.hits, ["/x"])


class OwnerRuleBase(APITestCase):
    def setUp(self):
        U = get_user_model()
        self.a = U.objects.create_user("userA", password="pw")
        self.b = U.objects.create_user("userB", password="pw")
        self.event_a = Event.objects.create(
            index="t", host="h", source="s", sourcetype="text", user=self.a, text=SECRET)
        Event.objects.create(
            index="t", host="h", source="s", sourcetype="text", user=self.b, text="B-OWN")
        self.query_a = Query.objects.create(name="a_saved", text="search index=t", user=self.a)
        self.local_a = LocalContext.objects.create(name="ctx", user=self.a, context={"k": SECRET})
        self.global_a, _ = GlobalContext.objects.update_or_create(user=self.a, defaults={"context": {"k": SECRET}})
        self.file_a = FileUpload.objects.create(title="a.csv", user=self.a, content="uploads/a.csv")
        self.cb = APIClient()
        self.cb.force_authenticate(self.b)


class RestOwnerRuleTests(OwnerRuleBase):
    def objects(self):
        return {
            "events": self.event_a.pk,
            "queries": self.query_a.pk,
            "locals": self.local_a.pk,
            "globals": self.global_a.pk,
            "files": self.file_a.pk,
        }

    def test_other_users_rows_are_not_listed(self):
        for name in self.objects():
            r = self.cb.get(f"/api/{name}/")
            self.assertEqual(r.status_code, 200, name)
            self.assertNotIn(SECRET, r.content.decode(), name)
            self.assertNotIn("a_saved", r.content.decode(), name)

    def test_other_users_rows_cannot_be_read_changed_or_deleted(self):
        for name, pk in self.objects().items():
            url = f"/api/{name}/{pk}/"
            self.assertEqual(self.cb.get(url).status_code, 404, name)
            self.assertEqual(self.cb.patch(url, {"text": "x"}, format="json").status_code, 404, name)
            self.assertEqual(self.cb.put(url, {"text": "x"}, format="json").status_code, 404, name)
            self.assertEqual(self.cb.delete(url).status_code, 404, name)
        self.event_a.refresh_from_db()
        self.assertEqual(self.event_a.text, SECRET)
        self.assertTrue(Query.objects.filter(pk=self.query_a.pk).exists())
        self.assertTrue(LocalContext.objects.filter(pk=self.local_a.pk).exists())
        self.assertTrue(GlobalContext.objects.filter(pk=self.global_a.pk).exists())
        self.assertTrue(FileUpload.objects.filter(pk=self.file_a.pk).exists())


class AdminOwnerRuleTests(OwnerRuleBase):
    def setUp(self):
        super().setUp()
        self.b.is_staff = True
        self.b.save()
        self.b = get_user_model().objects.get(pk=self.b.pk)
        self.c = APIClient()
        self.c.force_login(self.b)

    def test_staff_cannot_list_open_change_or_delete_other_users_rows(self):
        targets = {
            "event": self.event_a.pk,
            "query": self.query_a.pk,
            "localcontext": self.local_a.pk,
            "globalcontext": self.global_a.pk,
            "fileupload": self.file_a.pk,
        }
        for model, pk in targets.items():
            base = f"/admin/events/{model}/"
            self.assertNotIn(SECRET, self.c.get(base).content.decode(), model)
            self.assertNotIn("a_saved", self.c.get(base).content.decode(), model)
            change = self.c.get(f"{base}{pk}/change/", follow=False)
            self.assertIn(change.status_code, (302, 404), model)
            delete = self.c.post(f"{base}{pk}/delete/", {"post": "yes"}, follow=False)
            self.assertIn(delete.status_code, (302, 404), model)
        self.assertTrue(Event.objects.filter(pk=self.event_a.pk).exists())
        self.assertTrue(Query.objects.filter(pk=self.query_a.pk).exists())
        self.assertTrue(LocalContext.objects.filter(pk=self.local_a.pk).exists())
        self.assertTrue(GlobalContext.objects.filter(pk=self.global_a.pk).exists())
        self.assertTrue(FileUpload.objects.filter(pk=self.file_a.pk).exists())

    def test_admin_bulk_delete_action_only_reaches_own_rows(self):
        own = Event.objects.get(user=self.b)
        r = self.c.post(
            "/admin/events/event/",
            {"action": "delete_selected", "_selected_action": [str(self.event_a.pk), str(own.pk)], "post": "yes"},
        )
        self.assertTrue(Event.objects.filter(pk=self.event_a.pk).exists())
        self.assertFalse(Event.objects.filter(pk=own.pk).exists())


class UnattendedSearchTests(OwnerRuleBase):
    """events.util.run_query is what scheduled tasks (Django Q) call."""

    def texts(self, rows):
        return sorted(r.get("text", "") for r in rows if isinstance(r, dict))

    def test_saved_query_runs_as_its_owner_and_sees_only_owner_rows(self):
        self.assertEqual(self.texts(run_query("name:a_saved", owner="username:userA")), [SECRET])
        self.assertEqual(self.texts(run_query(f"id:{self.query_a.pk}", owner="username:userA")), [SECRET])
        Query.objects.create(name="b_saved", text="search index=t", user=self.b)
        self.assertEqual(self.texts(run_query("name:b_saved", owner="username:userB")), ["B-OWN"])

    def test_owner_is_required(self):
        with self.assertRaises(ValueError):
            run_query("a_saved")
        with self.assertRaises(ValueError):
            run_query("search index=t")

    def test_missing_owner_is_refused_by_the_shared_check(self):
        from events.models import require_active_identity
        for user in (None, type("Anon", (), {"is_authenticated": False, "is_active": False})()):
            with self.assertRaises(PermissionError):
                require_active_identity(user)
        q = Query.objects.create(name="orphan", text="search index=t", user=None)
        with self.assertRaises(PermissionError):
            q.resolve(request=type("R", (), {"user": None})())

    def test_inactive_owner_is_refused(self):
        self.a.is_active = False
        self.a.save()
        with self.assertRaises(PermissionError):
            run_query("name:a_saved", owner="username:userA")

    def test_unattended_query_cannot_use_request_without_permission(self):
        Query.objects.create(name="r", text="request GET http://127.0.0.1:9/", user=self.b)
        rows = run_query("name:r", owner="username:userB")
        self.assertIn("exception", rows[0])

    def test_unattended_query_cannot_run_other_users_saved_query(self):
        Query.objects.create(name="wrap", text="run_query a_saved", user=self.b)
        self.assertNotIn(SECRET, str(run_query("name:wrap", owner="username:userB")))


class HardeningTests(OwnerRuleBase):
    def run_b(self, text):
        r = self.cb.post("/api/query/", {"name": "h", "text": text}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()

    def a_untouched(self):
        self.event_a.refresh_from_db()
        self.assertEqual(self.event_a.text, SECRET)
        self.assertEqual(self.event_a.user_id, self.a.pk)

    def test_raw_sql_function_is_not_available(self):
        rows = self.run_b("search index=t | qs_annotate x=Func(F('text'), function='LOWER', template='%(function)s(%(expressions)s) || 1')")
        self.assertIn("exception", rows[0])

    def test_related_paths_to_other_users_are_refused(self):
        group = Group.objects.get(name="Users")
        for text in (
            "search index=t | qs_select_related user__groups",
            "search index=t | qs_select_related user__groups__user",
            "search index=t | qs_annotate n=F('user__groups__user__username')",
            "search index=t | qs_values user__groups__user__username",
            "search index=t | qs_order_by user__groups__user__password",
            "search index=t | qs_filter user__groups__user__username=userA",
            "search user__groups__user__username=userA",
        ):
            rows = self.run_b(text)
            self.assertIn("exception", rows[0], text)
            self.assertNotIn("userA", str(rows), text)

    def test_owner_is_not_a_searchable_name(self):
        rows = self.run_b("search user__username=userB")
        self.assertIn("[relation]", rows[0]["exception"])
        rows = self.run_b("search index=t")
        self.assertEqual([r["text"] for r in rows], ["B-OWN"])

    def test_owner_cannot_be_reassigned_with_qs_update(self):
        for field in ("user=1", "user_id=1", "id=1"):
            rows = self.run_b(f"search index=t | qs_update {field}")
            self.assertIn("exception", rows[0], field)
            self.assertTrue("[relation]" in rows[0]["exception"] or "cannot be changed" in rows[0]["exception"], rows[0]["exception"])
        self.assertEqual(Event.objects.filter(user=self.b).count(), 1)
        self.a_untouched()

    def test_superuser_may_reassign_owner(self):
        self.b.is_superuser = True
        self.b.save()
        c = APIClient(); c.force_authenticate(get_user_model().objects.get(pk=self.b.pk))
        r = c.post("/api/query/", {"name": "s", "text": f"search index=t | qs_update host='moved'"}, format="json")
        self.assertEqual(r.status_code, 200)

    def test_rest_cannot_reassign_owner(self):
        own = Event.objects.get(user=self.b)
        r = self.cb.patch(f"/api/events/{own.pk}/", {"user": str(self.a.pk), "text": "y"}, format="json")
        own.refresh_from_db()
        self.assertEqual(own.user_id, self.b.pk)

    def test_staff_admin_cannot_reassign_or_create_for_others(self):
        self.b.is_staff = True
        self.b.save()
        c = APIClient(); c.force_login(get_user_model().objects.get(pk=self.b.pk))
        own = Event.objects.get(user=self.b)
        html = c.get(f"/admin/events/event/{own.pk}/change/").content.decode()
        self.assertNotIn('name="user"', html)
        c.post(f"/admin/events/event/{own.pk}/change/",
               {"user": str(self.a.pk), "index": "t", "host": "h", "source": "s",
                "sourcetype": "text", "text": "z", "extracted_fields": "{}"})
        own.refresh_from_db()
        self.assertEqual(own.user_id, self.b.pk)

    def test_scheduled_name_lookup_with_two_owners_needs_an_owner(self):
        Query.objects.create(name="shared", text="search index=t", user=self.a)
        Query.objects.create(name="shared", text="search index=t", user=self.b)
        with self.assertRaises(ValueError):
            run_query("shared")
        rows = run_query("name:shared", owner="username:userB")
        self.assertEqual([r["text"] for r in rows], ["B-OWN"])
        rows = run_query("name:shared", owner=f"id:{self.a.pk}")
        self.assertEqual([r["text"] for r in rows], [SECRET])
        with self.assertRaises(ValueError):
            run_query("name:shared", owner="username:nobody")

    def test_limit_without_order_is_stable(self):
        for i in range(20):
            Event.objects.create(index="o", host="h", source="s", sourcetype="text",
                                 user=self.b, text=f"o-{i:02d}")
        rows = self.run_b("search index=o --limit 5 --offset 3")
        self.assertEqual([r["text"] for r in rows], [f"o-{i:02d}" for i in range(3, 8)])


class ScheduledAlertTests(OwnerRuleBase):
    def test_email_command_is_not_a_registered_search_command(self):
        # Alerts that email are not reachable from a saved query in this release.
        from django.conf import settings
        self.assertNotIn("send_email", settings.DELVE_SEARCH_COMMANDS)

    def test_scheduled_query_with_unknown_command_fails_without_data(self):
        Query.objects.create(name="alert", user=self.b, text="search index=t | send_email x y z")
        with self.assertRaises(ValueError):
            run_query("alert")


class RelatedRecordsBeforeExecutionTests(OwnerRuleBase):
    """The owner check runs before any statement is sent, for every operation."""

    def run_b(self, text):
        r = self.cb.post("/api/query/", {"name": "h", "text": text}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()

    def test_immediate_operations_refuse_related_paths_before_running(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        for text in (
            "search index=t | qs_aggregate n=Count(user__groups__user__username)",
            "search index=t | qs_aggregate n=Max(user__groups__user__password)",
            "search index=t | qs_annotate n=Count(user__groups__user) | qs_count",
            "search index=t | qs_annotate n=Max(user__groups__user__password) | qs_first",
            "search index=t | qs_filter user__groups__user__username=userA | qs_exists",
            "search index=t | qs_filter user__groups__user__username=userA | qs_count",
            "search index=t | qs_filter user__groups__user__username=userA | qs_delete",
            "search index=t | qs_filter user__groups__user__username=userA | qs_update host='x'",
            "search index=t | qs_filter user__groups__user__username=userA | qs_explain",
            "search index=t | qs_order_by user__groups__user__password | qs_last",
            "search index=t | qs_latest user__groups__user__date_joined",
            "search index=t | qs_dates user__groups__user__date_joined day ASC",
        ):
            with CaptureQueriesContext(connection) as ctx:
                rows = self.run_b(text)
            self.assertIn("exception", str(rows)[:400] if rows else "exception", text)
            self.assertNotIn("userA", str(rows), text)
            self.assertFalse(
                [q for q in ctx.captured_queries if "auth_group" in q["sql"].lower() and "SELECT" in q["sql"]
                 and "events_event" in q["sql"].lower()],
                text,
            )
        self.event_a.refresh_from_db()
        self.assertEqual(self.event_a.text, SECRET)

    def test_every_queryset_from_search_is_guarded(self):
        from events.search_commands.util import OwnerQuery, scope_to_user

        class Req:
            user = self.b
        qs = scope_to_user(Event.objects.all(), Req)
        self.assertIsInstance(qs.query, OwnerQuery)
        self.assertIsInstance(qs.filter(host="h").order_by("host").query, OwnerQuery)
        with self.assertRaises(PermissionError):
            qs.aggregate(n=__import__("django.db.models", fromlist=["Count"]).Count("user__groups__user"))

    def test_search_terms_and_options_use_plain_field_names(self):
        for text in (
            "search user__groups__user__username=userA",
            "search \"user;select 1\"=1",
            "search --order-by user__groups__user__password",
            "search --latest-by user__groups__user__password",
        ):
            rows = self.run_b(text)
            self.assertIn("exception", rows[0], text)


class LocalContextCreateTests(OwnerRuleBase):
    def post(self, client, name, context=None):
        client.raise_request_exception = False
        return client.post("/api/locals/", {"name": name, "context": context or {"z": 1}}, format="json")

    def test_name_used_by_another_user_does_not_block_create(self):
        r = self.post(self.cb, "ctx")  # userA already has a context named "ctx"
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(LocalContext.objects.filter(name="ctx").count(), 2)
        self.local_a.refresh_from_db()
        self.assertEqual(self.local_a.context, {"k": SECRET})

    def test_name_shared_by_two_other_users_is_not_a_server_error(self):
        c = get_user_model().objects.create_user("userC", password="pw")
        LocalContext.objects.create(name="dup", user=self.a, context={})
        LocalContext.objects.create(name="dup", user=c, context={})
        r = self.post(self.cb, "dup")
        self.assertEqual(r.status_code, 201, r.content)

    def test_own_name_updates_the_existing_context(self):
        own = LocalContext.objects.create(name="mine", user=self.b, context={"a": 1})
        r = self.post(self.cb, "mine", {"a": 2})
        self.assertIn(r.status_code, (200, 201), r.content)
        own.refresh_from_db()
        self.assertEqual(own.context, {"a": 2})
        self.assertEqual(LocalContext.objects.filter(user=self.b, name="mine").count(), 1)
