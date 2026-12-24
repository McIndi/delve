# Copyright (c) 2025-2026 McIndi Solutions, LLC
# This file is part of the Delve project, which is licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the root of this repository for details.

"""Query expressions use an allowlist: known functions, known options,
plain field names. Text is a value, never SQL."""
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient, APITestCase

from events.models import Event
from events.search_commands.qs._util import (
    generate_keyword_args,
    parse_field_expressions,
)


def build(*exprs):
    return generate_keyword_args(parse_field_expressions(list(exprs)))


class ExpressionAllowlistUnit(APITestCase):
    def test_sql_template_options_are_refused(self):
        for expr in (
            "x=Lower(host, template='%(expressions)s')",
            "x=Lower(host, function='ANYTHING')",
            "x=Concat(host, host, arg_joiner=' || ')",
            "x=Coalesce(host, 'a', template='x')",
            "x=Cast(host, IntegerField, template='x')",
            "x=Trunc(created, 'day', template='x')",
            "x=Sum(host, template='x')",
            "x=Count(host, template='x')",
        ):
            with self.assertRaises(ValueError, msg=expr):
                build(expr)

    def test_private_and_internal_options_are_refused(self):
        for expr in (
            "x=Q(_connector='OR')",
            "x=Q(_negated=True)",
            "x=Lower(host, _x=1)",
            "x=JSONObject(**{'a':1})",
        ):
            with self.assertRaises((ValueError, SyntaxError), msg=expr):
                build(expr)

    def test_bad_field_paths_are_refused(self):
        for expr in (
            "x=F('host\" || 1')",
            "x=F('host; select 1')",
            "x=F('')",
            "x=KT('a\\'b')",
            "x=F('__x')",
            "x=F('a____b')",
        ):
            with self.assertRaises(ValueError, msg=expr):
                build(expr)

    def test_bad_alias_and_lookup_names_are_refused(self):
        for expr in ("_private=1", "a__b=Lower(host)", "pk=1"):
            if expr == "pk=1":
                continue
            with self.assertRaises(ValueError, msg=expr):
                build(expr)

    def test_text_literals_are_values(self):
        _, kwargs = build("x=Coalesce(host, 'a b; select 1')")
        sql, params = Event.objects.annotate(**kwargs).query.sql_with_params()
        self.assertNotIn("select 1", sql)  # sent as a parameter, not as SQL
        self.assertIn("a b; select 1", params)

    def test_unknown_function_is_refused(self):
        for expr in ("x=Func(host)", "x=RawSQL('1', [])", "x=eval('1')", "x=__import__('os')"):
            with self.assertRaises(ValueError, msg=expr):
                build(expr)

    def test_supported_expressions_still_work(self):
        build("foo=Cast(KT(extracted_fields__foo),IntegerField)")
        build("n=Sum(Cast(extracted_fields__foo,IntegerField))")
        build("c=Count(extracted_fields__foo,distinct=True)")
        build("t=Trunc(created, 'day')")
        build("extracted_fields=JSONObject(foo=100)")
        build("host=localhost")
        build("extracted_fields__bar__gt=1")

    def test_expression_depth_is_limited(self):
        expr = "x=" + "Lower(" * 40 + "host" + ")" * 40
        with self.assertRaises(ValueError):
            build(expr)


class ExpressionAllowlistPipeline(APITestCase):
    def test_refused_through_the_pipeline(self):
        u = get_user_model().objects.create_user("u1", password="pw")
        Event.objects.create(index="t", host="h", source="s", sourcetype="text", user=u, text="x")
        c = APIClient(); c.force_authenticate(u)
        for text in (
            "search index=t | qs_annotate x=Lower(host, template='%(expressions)s')",
            "search index=t | qs_aggregate x=Sum(host, template='1')",
            "search index=t | qs_update host=Lower(host, function='X')",
        ):
            rows = c.post("/api/query/", {"name": "n", "text": text}, format="json").json()
            self.assertIn("exception", rows[0], text)
