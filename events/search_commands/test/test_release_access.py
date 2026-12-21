# Copyright (C) 2025 All rights reserved.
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
        self.assertEqual(self.texts(run_query("a_saved")), [SECRET])
        self.assertEqual(self.texts(run_query(str(self.query_a.pk))), [SECRET])
        qb = Query.objects.create(name="b_saved", text="search index=t", user=self.b)
        self.assertEqual(self.texts(run_query("b_saved")), ["B-OWN"])

    def test_adhoc_text_without_owner_sees_nothing(self):
        rows = run_query("search index=t")
        self.assertNotIn(SECRET, str(rows))
        self.assertNotIn("B-OWN", str(rows))

    def test_inactive_owner_sees_nothing(self):
        self.a.is_active = False
        self.a.save()
        rows = run_query("a_saved")
        self.assertNotIn(SECRET, str(rows))

    def test_duplicate_names_do_not_crash(self):
        Query.objects.create(name="dup", text="search index=t", user=self.b)
        Query.objects.create(name="dup", text="search index=t", user=self.b)
        self.assertEqual(self.texts(run_query("dup")), ["B-OWN"])

    def test_unattended_query_cannot_use_request_without_permission(self):
        Query.objects.create(name="r", text="request GET http://127.0.0.1:9/", user=self.b)
        rows = run_query("r")
        self.assertIn("exception", rows[0])

    def test_unattended_query_cannot_run_other_users_saved_query(self):
        Query.objects.create(name="wrap", text="run_query a_saved", user=self.b)
        self.assertNotIn(SECRET, str(run_query("wrap")))
