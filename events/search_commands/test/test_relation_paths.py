# Copyright (c) 2025-2026 McIndi Solutions, LLC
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


# Calls that do not exist at all are refused as unsupported functions.
UNSUPPORTED = {
    "search | qs_filter Exists(user__queries)": "is not supported",
    "search | qs_annotate n=Subquery(user__queries)": "is not supported",
    "search | qs_filter id__in=Subquery(user__queries)": "is not supported",
    # list literals are not accepted by the expression parser at all
    "search | qs_filter user__queries__name__in=['a_saved']": "Unsupported AST node type: List",
}

# Owner and relation names, with and without a lookup suffix.
OWNER_NAME_TERMS = [
    "search user=1",
    "search user_id=1",
    "search user_id__in=[1]",
    "search user_id__in=[1,2]",
    "search user__username=userA",
    "search user__id=1",
    "search user__pk=1",
    "search user__isnull=False",
    "search !user_id=1",
    "search --order-by=user",
    "search --order-by=-user_id",
    "search --latest-by user_id",
    "search | qs_filter user_id=1",
    "search | qs_filter user_id__in=1",
    "search | qs_filter user__username='userA'",
    "search | qs_exclude user_id__in=1",
    "search | qs_filter Q(user_id=1)",
    "search | qs_order_by user_id",
    "search | qs_values user_id",
    "search | qs_values user",
    "search | qs_only user_id",
    "search | qs_defer user",
    "search | qs_distinct user_id",
    "search | qs_annotate n=F(user_id)",
    "search | qs_aggregate n=Max(user_id)",
    "search | qs_group_by user_id",
    "search | qs_update user_id=1",
    "search | qs_latest user_id",
]

# Reverse relation names on the owner model and on others, reached from Event.
REVERSE_TERMS = [
    "search queries__name=a_saved",
    "search local_contexts__name=ctx",
    "search | qs_filter queries__name='a_saved'",
]

# JSON keys and plain fields stay usable.
JSON_AND_PLAIN_TERMS = [
    "search extracted_fields__foo=1",
    "search extracted_fields__foo__bar__gt=1",
    "search | qs_filter extracted_fields__foo__gt=1",
    "search | qs_order_by extracted_fields__foo",
    "search | qs_values extracted_fields__foo",
    "search index=t host=h",
    "search | qs_filter pk__isnull=False",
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
            code = UNSUPPORTED.get(text, "[relation]")
            self.assertIn(code, rows[0]["exception"], f"{user.username}: {text}")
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
        for text in ("search index=t", "search host=h --order-by=-created",
                     "search | qs_filter extracted_fields__foo__gt=1", "search | qs_order_by host",
                     "search | qs_values host text", "search | qs_annotate n=Lower(host) | qs_filter n='h'",
                     "search | qs_aggregate n=Count(id)", "search | qs_filter pk__isnull=False"):
            rows = self.search_as(self.b, text)
            self.assertFalse(any("exception" in r for r in rows), text)

    def test_descending_order_really_sorts_descending(self):
        for n in range(3):
            Event.objects.create(index="t", host="h", source="s", sourcetype="text", user=self.b, text=f"B-{n}")
        asc = [r["created"] for r in self.search_as(self.b, "search index=t --order-by=created")]
        desc = [r["created"] for r in self.search_as(self.b, "search index=t --order-by=-created")]
        self.assertEqual(len(desc), 4)
        self.assertEqual(desc, sorted(desc, reverse=True))
        self.assertEqual(desc, asc[::-1])
        spaced = [r["created"] for r in self.search_as(self.b, "search index=t --order-by -created")]
        self.assertEqual(spaced, desc)

    def test_owner_and_relation_names_are_refused_in_both_modes(self):
        for user in (self.b, self.analyst):
            for text in OWNER_NAME_TERMS:
                rows = self.search_as(user, text)
                self.assertTrue(rows and "exception" in rows[0], f"{user.username}: {text}")
                self.assertIn("[relation]", rows[0]["exception"], f"{user.username}: {text}")

    def test_reverse_relation_names_are_refused(self):
        for user in (self.b, self.analyst):
            for text in REVERSE_TERMS:
                rows = self.search_as(user, text)
                self.assertTrue(rows and "exception" in rows[0], f"{user.username}: {text}")
                self.assertIn("[unknown_field]", rows[0]["exception"], f"{user.username}: {text}")

    def test_json_keys_and_plain_fields_work_in_both_modes(self):
        for user in (self.b, self.analyst):
            for text in JSON_AND_PLAIN_TERMS:
                rows = self.search_as(user, text)
                self.assertNotIn("exception", str(rows)[:300], f"{user.username}: {text}")

    def test_the_validator_raises_the_specific_refusal(self):
        from events.search_commands.util import PathRefused, validate_lookup_path
        cases = [("user", "relation"), ("user_id", "relation"), ("user_id__in", "relation"),
                 ("user__username", "relation"), ("nothing", "unknown_field"),
                 ("queries__name", "unknown_field")]
        for shared in (False, True):
            for path, code in cases:
                with self.assertRaises(PathRefused) as ctx:
                    validate_lookup_path(Event, path, (), shared)
                self.assertEqual(ctx.exception.code, code, path)
                self.assertIn(f"[{code}]", str(ctx.exception))
        # an annotation may not take the place of a real field
        with self.assertRaises(PathRefused) as ctx:
            validate_lookup_path(Event, "user__username", ("user",), False)
        self.assertEqual(ctx.exception.code, "relation")
        for ok in ("host", "extracted_fields__a__b", "pk", "created__gt", "lowhost"):
            validate_lookup_path(Event, ok, ("lowhost",), False)


ALIAS_TERMS = {
    # an alias that is named like a real field or relation must not hide it
    "search | qs_filter user=Lower(host) user__groups__name='Users'": "[relation]",
    "search | qs_filter user=Lower(host) user__queries__name='a_saved'": "[relation]",
    "search | qs_filter user_id=Lower(host) user_id__in=1": "[relation]",
    "search | qs_exclude user=Lower(host) user__groups__name='Users'": "[relation]",
    "search | qs_order_by user=Lower(host) user__groups__name": "[relation]",
    "search | qs_having user=Lower(host) user__groups__name='x'": "[relation]",
    "search | qs_annotate user=Lower(host)": "[alias_shadows_field]",
    "search | qs_annotate user_id=Lower(host)": "[alias_shadows_field]",
    "search | qs_annotate host=Lower(text)": "[alias_shadows_field]",
    "search | qs_annotate pk=Lower(text)": "[alias_shadows_field]",
    "search | qs_alias user=Lower(host)": "[alias_shadows_field]",
    "search | qs_alias user_id=Lower(host)": "[alias_shadows_field]",
    "search | qs_aggregate user=Count(id) n=Max(user__queries__name)": "[alias_shadows_field]",
    "search | qs_values user=Lower(host) user__groups__name": "[alias_shadows_field]",
    "search | qs_group_by user=Lower(host) user__groups__name": "[alias_shadows_field]",
    "search | qs_update user=Lower(host)": "cannot be changed",
    "search | qs_annotate n=F(user__groups__name)": "[relation]",
    "search | qs_annotate n=Lower(host) m=F(n__groups)": "Unsupported lookup",
}


class AliasShadowTests(RelationPathBase):
    def test_an_alias_cannot_hide_a_real_field_or_relation(self):
        for user in (self.b, self.analyst):
            for text, code in ALIAS_TERMS.items():
                rows = self.search_as(user, text)
                self.assertTrue(rows and "exception" in rows[0], f"{user.username}: {text} -> {str(rows)[:120]}")
                self.assertIn(code, rows[0]["exception"], f"{user.username}: {text}")

    def test_an_alias_from_an_earlier_step_still_works(self):
        for user in (self.b, self.analyst):
            rows = self.search_as(user, "search | qs_annotate lowhost=Lower(host) | qs_filter lowhost='h'")
            self.assertNotIn("exception", str(rows)[:200])
            rows = self.search_as(user, "search | qs_annotate lowhost=Lower(host) | qs_order_by lowhost")
            self.assertNotIn("exception", str(rows)[:200])

    def test_an_alias_that_was_never_defined_is_refused(self):
        rows = self.search_as(self.b, "search | qs_filter nothing_here='x'")
        self.assertIn("[unknown_field]", rows[0]["exception"])

    def test_alias_named_like_a_relation_on_another_model_is_refused(self):
        for text in ("search --model events.models.Query | qs_annotate user=Lower(name)",
                     "search --model events.models.Query | qs_filter user=Lower(name) user__groups__name='x'",
                     "search --model events.models.LocalContext | qs_annotate user=Lower(name)"):
            rows = self.search_as(self.b, text)
            self.assertTrue(rows and "exception" in rows[0], text)
            self.assertIn("[alias_shadows_field]" if "qs_annotate" in text else "[relation]", rows[0]["exception"], text)


class SingleValidatorGuard(APITestCase):
    """Every qs command that turns user text into a field name must go through
    the shared validator. A new command that does not is caught here."""

    # commands that take no field names at all
    NO_NAMES = {"count", "exists", "first", "last", "limit", "reverse", "sql", "using",
                "delete", "select_related", "explain"}
    SHARED = ("generate_keyword_args", "validate_field_names", "check_current_path")

    def test_every_qs_command_uses_the_shared_validator(self):
        import pathlib
        import events.search_commands.qs as pkg
        for path in sorted(pathlib.Path(pkg.__file__).parent.glob("*.py")):
            name = path.stem
            if name.startswith("_") or name in self.NO_NAMES:
                continue
            src = path.read_text(encoding="utf-8")
            self.assertTrue(any(w in src for w in self.SHARED),
                            f"qs_{name} must validate names with the shared validator")
            # no private copy of the name checks
            self.assertNotIn("validate_field_path", src, name)
            self.assertNotIn("validate_lookup_path", src, name)

    def test_search_and_join_use_the_same_lookup_validator(self):
        import pathlib
        base = pathlib.Path(__file__).resolve().parent.parent
        for name in ("search.py", "join.py"):
            src = (base / name).read_text(encoding="utf-8")
            self.assertIn("validate_lookup_path", src, name)
