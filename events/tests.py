# Copyright (c) 2025-2026 McIndi Solutions, LLC
# This file is part of the Delve project, which is licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the root of this repository for details.

from django.test import TestCase

# Create your tests here.


class ContentSecurityPolicyTests(TestCase):
    """Pages must send a policy that blocks inline script."""

    def assert_blocks_inline_script(self, response):
        policy = response.headers.get("Content-Security-Policy", "")
        directives = {
            d.split()[0]: d.split()[1:] for d in policy.split(";") if d.strip()
        }
        self.assertEqual(directives.get("script-src"), ["'self'"])
        self.assertNotIn("unsafe-inline", policy)
        self.assertNotIn("unsafe-eval", policy)

    def test_login_page_sends_policy(self):
        response = self.client.get("/accounts/login/")
        self.assertEqual(response.status_code, 200)
        self.assert_blocks_inline_script(response)

    def test_admin_login_sends_policy_and_has_no_inline_script(self):
        response = self.client.get("/admin/login/")
        self.assertEqual(response.status_code, 200)
        self.assert_blocks_inline_script(response)
        import re
        inline = re.findall(
            r"<script(?![^>]*\bsrc=)(?![^>]*application/json)[^>]*>",
            response.content.decode(),
        )
        self.assertEqual(inline, [])

    def test_browsable_api_has_no_inline_handlers(self):
        from django.contrib.auth import get_user_model
        import re
        get_user_model().objects.create_user("csp-user", password="pw-csp-1234")
        self.client.login(username="csp-user", password="pw-csp-1234")
        response = self.client.get("/api/", HTTP_ACCEPT="text/html")
        self.assertEqual(response.status_code, 200)
        self.assert_blocks_inline_script(response)
        html = response.content.decode()
        self.assertEqual(re.findall(r"\son[a-z]+\s*=", html), [])
        self.assertIn('id="logoutForm"', html)


class BaseTemplateStaticTests(TestCase):
    """The base template must not link static files that do not exist."""

    def test_dense_assets(self):
        from django.contrib.staticfiles import finders
        from django.template.loader import render_to_string

        html = render_to_string("events/base.html")
        self.assertNotIn("js/dense.js", html)
        self.assertIn("css/dense.css", html)
        self.assertIsNotNone(finders.find("css/dense.css"))
