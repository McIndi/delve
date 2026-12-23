# Copyright (c) 2025-2026 McIndi Solutions, LLC
# This file is part of the Delve project, which is licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the root of this repository for details.

"""The search_all_users_events permission: read events of all users, nothing else."""
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient, APITestCase

from events.apps import create_request_permission
from events.models import Event, Query, LocalContext
from events.util import run_query

PERM = "search_all_users_events"
SECRET = "A-ONLY-EVENT"


def grant(user):
    user.user_permissions.add(Permission.objects.get(codename=PERM, content_type__app_label="events"))
    return get_user_model().objects.get(pk=user.pk)  # fresh permission cache


class SharedSearchBase(APITestCase):
    def setUp(self):
        U = get_user_model()
        self.a = U.objects.create_user("userA", password="pw")
        self.b = U.objects.create_user("userB", password="pw")
        self.svc = U.objects.create_user("delve-ingest", password="pw")  # collector account
        for i in range(2):
            Event.objects.create(index="t", host="h", source="s", sourcetype="text",
                                 user=self.a, text=f"{SECRET}-{i}")
        Event.objects.create(index="t", host="h", source="s", sourcetype="text",
                             user=self.b, text="B-OWN")
        for i in range(3):
            Event.objects.create(index="logs", host="web1", source="tail", sourcetype="text",
                                 user=self.svc, text=f"collector-line-{i}")
        self.qa = Query.objects.create(name="a_saved", text="search index=t", user=self.a)
        self.ctx_a = LocalContext.objects.create(name="ctx", user=self.a, context={"k": SECRET})

    def client_for(self, user):
        c = APIClient()
        c.force_authenticate(user)
        return c

    def search_as(self, user, text, name="n"):
        r = self.client_for(user).post("/api/query/", {"name": name, "text": text}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()

    def texts(self, rows):
        return sorted(r.get("text", "") for r in rows if isinstance(r, dict) and "text" in r)


class PermissionCreationTests(SharedSearchBase):
    def test_permission_exists_and_no_group_or_user_has_it(self):
        perm = Permission.objects.get(codename=PERM, content_type__app_label="events")
        self.assertFalse(Group.objects.filter(permissions=perm).exists())
        self.assertFalse(get_user_model().objects.filter(user_permissions=perm).exists())

    def test_upgraded_database_gets_it_with_no_grants(self):
        Permission.objects.filter(codename=PERM).delete()  # an install from before 0.9.6
        users = Group.objects.get(name="Users")
        before = set(users.permissions.values_list("pk", flat=True))
        create_request_permission(sender=None)
        perm = Permission.objects.get(codename=PERM)
        self.assertEqual(set(users.permissions.values_list("pk", flat=True)), before)
        self.assertFalse(Group.objects.filter(permissions=perm).exists())
        self.assertFalse(get_user_model().objects.filter(user_permissions=perm).exists())

    def test_codename_does_not_break_permission_lookup(self):
        from events.search_commands.util import has_permission_for_model

        class Req:
            user = self.a
        for word in ("view", "add", "change", "delete"):
            has_permission_for_model(word, Event, Req)  # must not raise Ambiguous


class WithoutThePermissionNothingChanges(SharedSearchBase):
    def test_user_sees_only_own_events(self):
        self.assertEqual(self.texts(self.search_as(self.b, "search index=t")), ["B-OWN"])
        self.assertEqual(self.texts(self.search_as(self.b, "search index=logs")), [])

    def test_superuser_without_the_permission_sees_only_own_events(self):
        self.b.is_superuser = True
        self.b.save()
        b = get_user_model().objects.get(pk=self.b.pk)
        self.assertTrue(b.has_perm(f"events.{PERM}"))  # Django's shortcut says yes
        self.assertEqual(self.texts(self.search_as(b, "search index=t")), ["B-OWN"])
        self.assertEqual(self.texts(self.search_as(b, "search index=logs")), [])

    def test_superuser_with_the_permission_granted_on_purpose_reads_all(self):
        self.b.is_superuser = True
        self.b.save()
        b = grant(self.b)
        self.assertEqual(len(self.search_as(b, "search index=logs")), 3)


class WithThePermission(SharedSearchBase):
    def setUp(self):
        super().setUp()
        self.analyst = grant(get_user_model().objects.create_user("analyst", password="pw"))

    def test_user_with_the_permission_reads_all_users_events(self):
        self.assertEqual(len(self.search_as(self.analyst, "search index=t")), 3)
        self.assertEqual(len(self.search_as(self.analyst, "search")), 6)

    def test_permission_through_a_group_works(self):
        g = Group.objects.create(name="analysts")
        g.permissions.add(Permission.objects.get(codename=PERM))
        u = get_user_model().objects.create_user("grp", password="pw")
        u.groups.add(g)
        u = get_user_model().objects.get(pk=u.pk)
        self.assertEqual(len(self.search_as(u, "search index=logs")), 3)

    def test_collector_case_analyst_searches_service_account_events(self):
        rows = self.search_as(self.analyst, "search index=logs host=web1")
        self.assertEqual(self.texts(rows), [f"collector-line-{i}" for i in range(3)])
        self.assertEqual(self.search_as(self.b, "search index=logs"), [])

    def test_still_needs_the_view_event_permission(self):
        u = get_user_model().objects.create_user("noview", password="pw")
        u.groups.clear()
        u = grant(u)
        rows = self.search_as(u, "search index=t")
        self.assertIn("exception", rows[0])

    def test_inactive_holder_is_refused(self):
        self.analyst.is_active = False
        self.analyst.save()
        with self.assertRaises(PermissionError):
            Query(text="search index=t", user=self.analyst).resolve(request=type("R", (), {"user": self.analyst})())

    def test_does_not_open_other_models(self):
        for model in ("events.models.Query", "events.models.LocalContext", "events.models.FileUpload"):
            rows = self.search_as(self.analyst, f"search --model {model}")
            self.assertNotIn("a_saved", str(rows), model)
            self.assertNotIn(SECRET, str(rows), model)
        rows = self.search_as(self.analyst, "search --model users.models.User")
        self.assertIn("exception", rows[0])

    def test_saved_queries_of_others_stay_invisible(self):
        rows = self.search_as(self.analyst, "run_query a_saved")
        self.assertIn("exception", rows[0])
        self.assertNotIn(SECRET, str(rows))

    def test_joins_and_related_reads_do_not_widen(self):
        for text in (
            "search index=t | qs_select_related user",
            "search index=t | qs_values user__username",
            "search index=t | qs_order_by user__username",
            "search index=t | qs_annotate n=F('user__groups__user__username')",
            "search user__username=userA",
        ):
            rows = self.search_as(self.analyst, text)
            self.assertIn("exception", rows[0], text)
            self.assertNotIn("userA", str(rows), text)

    def test_join_right_side_is_shared_for_events_only(self):
        rows = self.search_as(self.analyst, "search index=logs | join --fields host,host index=t")
        self.assertIsInstance(rows, list)
        rows = self.search_as(self.analyst, "search index=logs | join --fields host,host --model events.models.Query")
        self.assertNotIn("a_saved", str(rows))


class WritesStayOwnerOnly(SharedSearchBase):
    def setUp(self):
        super().setUp()
        self.analyst = grant(get_user_model().objects.create_user("analyst", password="pw"))
        Event.objects.create(index="mine", host="h", source="s", sourcetype="text",
                             user=self.analyst, text="ANALYST-OWN")

    def others(self):
        return Event.objects.exclude(user=self.analyst).count()

    def test_shared_search_piped_into_qs_delete_only_deletes_own(self):
        before = self.others()
        self.search_as(self.analyst, "search | qs_delete")
        self.assertEqual(self.others(), before)
        self.assertEqual(Event.objects.filter(user=self.analyst).count(), 0)

    def test_shared_search_piped_into_qs_update_only_changes_own(self):
        self.search_as(self.analyst, "search | qs_update host='changed'")
        self.assertFalse(Event.objects.exclude(user=self.analyst).filter(host="changed").exists())
        self.assertTrue(Event.objects.filter(user=self.analyst, host="changed").exists())

    def test_limited_shared_search_cannot_be_written(self):
        before = self.others()
        for text in ("search --limit 10 | qs_delete", "search --limit 10 | qs_update host='x'"):
            rows = self.search_as(self.analyst, text)
            self.assertIn("exception", str(rows)[:300] if rows else "exception", text)
        self.assertEqual(self.others(), before)
        self.assertFalse(Event.objects.filter(host="x").exists())

    def test_filters_after_a_shared_search_do_not_unlock_writes(self):
        before = self.others()
        self.search_as(self.analyst, "search | qs_filter host='web1' | qs_delete")
        self.search_as(self.analyst, "search | qs_order_by host | qs_update source='z'")
        self.assertEqual(self.others(), before)
        self.assertFalse(Event.objects.exclude(user=self.analyst).filter(source="z").exists())

    def test_shared_queryset_refuses_direct_writes(self):
        from events.search_commands.util import scope_to_user

        class Req:
            user = self.analyst
        qs = scope_to_user(Event.objects.all(), Req, mode="read")
        self.assertEqual(qs.count(), Event.objects.count())
        with self.assertRaises(PermissionError):
            qs.delete()
        with self.assertRaises(PermissionError):
            qs.update(host="x")
        with self.assertRaises(PermissionError):
            qs.filter(host="web1").delete()

    def test_owner_cannot_be_reassigned_after_a_shared_search(self):
        self.search_as(self.analyst, f"search index=logs | qs_update user_id='{self.analyst.pk}'")
        self.assertEqual(Event.objects.filter(user=self.svc).count(), 3)

    def test_make_events_after_a_shared_search_creates_only_the_callers_events(self):
        before = self.others()
        self.search_as(self.analyst, "search index=logs | make_events --index copy")
        self.assertEqual(self.others(), before)

    def test_rest_stays_owner_only_for_a_holder(self):
        c = self.client_for(self.analyst)
        ids = [e["id"] for e in c.get("/api/events/").json()["results"]]
        self.assertEqual(len(ids), 1)
        other = Event.objects.filter(user=self.svc).first()
        self.assertEqual(c.get(f"/api/events/{other.pk}/").status_code, 404)
        self.assertEqual(c.delete(f"/api/events/{other.pk}/").status_code, 404)
        self.assertEqual(c.patch(f"/api/events/{other.pk}/", {"text": "x"}, format="json").status_code, 404)
        self.assertTrue(Event.objects.filter(pk=other.pk).exists())

    def test_admin_stays_owner_only_for_a_holder(self):
        self.analyst.is_staff = True
        self.analyst.save()
        analyst = grant(self.analyst)
        c = APIClient()
        c.force_login(analyst)
        other = Event.objects.filter(user=self.svc).first()
        self.assertNotIn("collector-line", c.get("/admin/events/event/").content.decode())
        self.assertIn(c.get(f"/admin/events/event/{other.pk}/change/").status_code, (302, 404))
        c.post(f"/admin/events/event/{other.pk}/delete/", {"post": "yes"})
        self.assertTrue(Event.objects.filter(pk=other.pk).exists())


class SchedulesRunWithTheirOwnersPermissions(SharedSearchBase):
    def test_schedule_of_a_holder_reads_all_events(self):
        analyst = grant(get_user_model().objects.create_user("analyst", password="pw"))
        Query.objects.create(name="all", text="search index=logs", user=analyst)
        rows = run_query("name:all", owner="username:analyst")
        self.assertEqual(len(rows), 3)

    def test_schedule_of_a_non_holder_stays_owner_only(self):
        Query.objects.create(name="all", text="search index=logs", user=self.b)
        self.assertEqual(run_query("name:all", owner="username:userB"), [])

    def test_schedule_does_not_gain_the_callers_or_anyone_elses_permission(self):
        analyst = grant(get_user_model().objects.create_user("analyst", password="pw"))
        Query.objects.create(name="mine", text="search index=logs", user=self.b)
        rows = run_query("name:mine", owner="username:userB")
        self.assertEqual(rows, [])
        # the holder's own query is not runnable as userB
        Query.objects.create(name="holder_q", text="search index=logs", user=analyst)
        with self.assertRaises(ValueError):
            run_query("name:holder_q", owner="username:userB")

    def test_schedule_loses_access_when_the_permission_is_removed(self):
        analyst = grant(get_user_model().objects.create_user("analyst", password="pw"))
        Query.objects.create(name="all", text="search index=logs", user=analyst)
        self.assertEqual(len(run_query("name:all", owner="username:analyst")), 3)
        analyst.user_permissions.clear()
        self.assertEqual(run_query("name:all", owner="username:analyst"), [])
