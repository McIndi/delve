# Copyright (c) 2025-2026 McIndi Solutions, LLC
# This file is part of the Delve project, which is licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the root of this repository for details.

"""This test module is meant to test the request search
command, located at events.search_commands.request.
"""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import MagicMock, patch
from typing import Any

from django.urls import reverse
from django.contrib.auth import get_user_model
from django.conf import settings
from django.contrib.auth.models import Permission
from django.test import override_settings

from rest_framework import status
from rest_framework.authtoken.models import Token
from rest_framework.test import (
    APITestCase,
    APIRequestFactory,
    APIClient,
)

from events.search_commands.request_guard import is_blocked_ip
from events.models import (
    Event,
    Query,
)

TEST_USER = "testuser"
TEST_USER_PASS = "testuser"
TEST_ADMIN = "testadmin"
TEST_ADMIN_PASS = "testadmin"

class RequestTests(APITestCase):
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
        self.grant_request_permission(self.user)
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
                    }
                )
            )
            event.extract_fields()
            event.process()
            event.save()
            self.events.append(event)
        super().setUp(*args, **kwargs)

    @staticmethod
    def grant_request_permission(user):
        user.user_permissions.add(
            Permission.objects.get(codename="use_request_command")
        )

    @patch('requests.Session.request')
    def test_request(self, mock_request) -> None:
        """Test the request command to ensure it correctly issues
        an HTTP request and processes the response.
        """
        mock_response = MagicMock()
        mock_response.json.return_value = {"key": "value"}
        mock_response.status_code = 200
        mock_request.return_value = mock_response

        query = Query(
            name="test",
            text="request GET --extract-fields http://example.com",
            user=self.user,
        )
        results = query.resolve(
            request=MagicMock(user=self.user),
        )
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]['extracted_fields']['status_code'], 200)
        self.assertEqual(results[0]['extracted_fields']['key'], "value")

    def run_request(self, url, user=None):
        query = Query(
            name="test",
            text=f"request GET --extract-fields {url}",
            user=user or self.user,
        )
        return query.resolve(request=MagicMock(user=user or self.user))

    def assert_denied(self, url, text, user=None):
        results = self.run_request(url, user=user)
        self.assertIn("exception", results[0], results)
        self.assertIn(text, results[0]["exception"])

    def test_request_requires_permission(self) -> None:
        other = get_user_model().objects.create_user(
            username="noperm", email="n@test.com", password="x"
        )
        self.assert_denied("http://example.com", "Permission denied", user=other)

    def test_request_blocks_loopback(self) -> None:
        server, port = start_listener()
        try:
            self.assert_denied(f"http://127.0.0.1:{port}/", "not allowed by the request rules")
            self.assert_denied(f"http://localhost:{port}/", "not allowed by the request rules")
            self.assert_denied(f"http://[::1]:{port}/", "not allowed by the request rules")
            self.assertEqual(server.hits, 0)
        finally:
            server.shutdown()

    def test_request_blocks_metadata_ip(self) -> None:
        self.assert_denied("http://169.254.169.254/latest/meta-data/", "not allowed by the request rules")
        self.assert_denied("http://[::ffff:169.254.169.254]/", "not allowed by the request rules")

    def test_request_blocks_redirect_to_private(self) -> None:
        # The first hop is allowed by the allowlist, the redirect target is not.
        server, port = start_listener(redirect_to="http://169.254.169.254/")
        try:
            with override_settings(DELVE_REQUEST_ALLOWED_NETWORKS=["127.0.0.1"]):
                self.assert_denied(f"http://127.0.0.1:{port}/", "not allowed by the request rules")
            self.assertEqual(server.hits, 1)
        finally:
            server.shutdown()

    def test_request_allowlist_cidr_and_host(self) -> None:
        server, port = start_listener()
        try:
            for allowed in (["127.0.0.0/8"], ["localhost"]):
                with override_settings(DELVE_REQUEST_ALLOWED_NETWORKS=allowed):
                    results = self.run_request(f"http://localhost:{port}/")
                self.assertEqual(results[0]["extracted_fields"]["status_code"], 200)
                self.assertEqual(results[0]["extracted_fields"]["ok"], True)
            with override_settings(DELVE_REQUEST_ALLOWED_NETWORKS=["10.0.0.0/8"]):
                self.assert_denied(f"http://127.0.0.1:{port}/", "not allowed by the request rules")
        finally:
            server.shutdown()

    def test_blocked_ip_ranges(self) -> None:
        import ipaddress
        for text in ("127.0.0.1", "10.1.2.3", "172.16.0.1", "192.168.1.1",
                     "169.254.169.254", "0.0.0.0", "::1", "::", "fe80::1",
                     "fc00::1", "::ffff:127.0.0.1", "64:ff9b::7f00:1"):
            self.assertTrue(is_blocked_ip(ipaddress.ip_address(text)), text)
        for text in ("8.8.8.8", "93.184.216.34", "2606:4700::1111"):
            self.assertFalse(is_blocked_ip(ipaddress.ip_address(text)), text)


def start_listener(redirect_to=None):
    """Start an HTTP listener bound to 127.0.0.1 only, on a free port."""
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.server.hits += 1
            if redirect_to:
                self.send_response(302)
                self.send_header("Location", redirect_to)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            body = b'{"ok": true}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    server.hits = 0
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, server.server_address[1]


class IPv6SpecialUseTests(APITestCase):
    def test_special_use_ipv6_ranges_are_blocked(self) -> None:
        import ipaddress
        for text in (
            "fc00::1", "fd12:3456::1", "fe80::1", "fec0::1",
            "2002:7f00:1::1", "2002:0a00:1::", "2001:0:4136:e378:8000:63bf:3fff:fdd2",
            "64:ff9b::7f00:1", "64:ff9b::a9fe:a9fe", "64:ff9b:1::1",
            "2001:db8::1", "3fff::1", "::ffff:127.0.0.1", "::ffff:10.0.0.1",
            "::127.0.0.1", "::10.0.0.1", "::1", "::", "5f00::1", "ff02::1",
        ):
            self.assertTrue(is_blocked_ip(ipaddress.ip_address(text)), text)

    def test_public_ipv6_is_not_blocked(self) -> None:
        import ipaddress
        for text in ("2606:4700::1111", "2a00:1450:4001::1", "2002:0808:0808::", "64:ff9b::0808:0808"):
            self.assertFalse(is_blocked_ip(ipaddress.ip_address(text)), text)
