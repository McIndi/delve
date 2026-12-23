# Copyright (C) 2025 All rights reserved.
# This file is part of the Delve project, which is licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the root of this repository for details.

import base64
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import override_settings
from django.urls import path, reverse

from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.test import APIClient, APITestCase
from rest_framework.throttling import SimpleRateThrottle


def basic(username, password):
    token = base64.b64encode(f'{username}:{password}'.encode()).decode()
    return f'Basic {token}'


@api_view(['GET'])
@permission_classes([AllowAny])
def public_view(request):
    return Response({'ok': True})


# Protected endpoints answer 401 at the permission check, before throttles
# run, so the anon limit is tested on a public view.
urlpatterns = [path('public/', public_view, name='public')]


class ThrottlingTests(APITestCase):
    """Rates are patched low so the limit can be reached in a few requests.

    DRF reads THROTTLE_RATES once at import, so the class attribute is patched
    rather than using override_settings.
    """

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        patcher = mock.patch.object(
            SimpleRateThrottle, 'THROTTLE_RATES', {'anon': '3/min', 'user': '5/min'}
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.url = reverse('event-list')
        self.user = get_user_model().objects.create_user(
            username='throttled', password='correct-password'
        )
        self.client = APIClient()

    def test_default_rates_are_configured(self):
        rates = settings.REST_FRAMEWORK['DEFAULT_THROTTLE_RATES']
        self.assertEqual(rates['anon'], '60/min')
        self.assertEqual(rates['user'], '600/min')
        self.assertEqual(settings.REST_FRAMEWORK['NUM_PROXIES'], 0)

    def test_under_limit_works(self):
        self.client.force_authenticate(self.user)
        for _ in range(5):
            self.assertEqual(self.client.get(self.url).status_code, status.HTTP_200_OK)

    @override_settings(ROOT_URLCONF='events.test.test_throttling')
    def test_anon_gets_429_after_limit(self):
        for _ in range(3):
            self.assertEqual(self.client.get('/public/').status_code, status.HTTP_200_OK)
        response = self.client.get('/public/')
        self.assertEqual(response.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
        self.assertIn('Retry-After', response)

    def test_user_gets_429_after_limit(self):
        self.client.force_authenticate(self.user)
        for _ in range(5):
            self.assertEqual(self.client.get(self.url).status_code, status.HTTP_200_OK)
        self.assertEqual(
            self.client.get(self.url).status_code, status.HTTP_429_TOO_MANY_REQUESTS
        )

    def test_user_limit_does_not_use_up_anon_limit(self):
        self.client.force_authenticate(self.user)
        for _ in range(5):
            self.client.get(self.url)
        self.client.force_authenticate(None)
        self.assertEqual(self.client.get(self.url).status_code, status.HTTP_401_UNAUTHORIZED)

    def test_wrong_basic_auth_is_limited(self):
        self.client.credentials(HTTP_AUTHORIZATION=basic('throttled', 'wrong'))
        for _ in range(3):
            self.assertEqual(self.client.get(self.url).status_code, status.HTTP_401_UNAUTHORIZED)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, status.HTTP_429_TOO_MANY_REQUESTS)

    def test_correct_password_refused_once_limit_is_hit(self):
        self.client.credentials(HTTP_AUTHORIZATION=basic('throttled', 'wrong'))
        for _ in range(3):
            self.client.get(self.url)
        self.client.credentials(HTTP_AUTHORIZATION=basic('throttled', 'correct-password'))
        self.assertEqual(
            self.client.get(self.url).status_code, status.HTTP_429_TOO_MANY_REQUESTS
        )

    def test_correct_basic_auth_under_limit_works(self):
        self.client.credentials(HTTP_AUTHORIZATION=basic('throttled', 'wrong'))
        self.client.get(self.url)
        self.client.credentials(HTTP_AUTHORIZATION=basic('throttled', 'correct-password'))
        self.assertEqual(self.client.get(self.url).status_code, status.HTTP_200_OK)

    def test_good_basic_auth_does_not_count_as_failure(self):
        self.client.credentials(HTTP_AUTHORIZATION=basic('throttled', 'correct-password'))
        for _ in range(5):
            self.assertEqual(self.client.get(self.url).status_code, status.HTTP_200_OK)

    def test_forwarded_for_header_cannot_dodge_limit(self):
        self.client.credentials(HTTP_AUTHORIZATION=basic('throttled', 'wrong'))
        for n in range(3):
            self.client.get(self.url, HTTP_X_FORWARDED_FOR=f'10.0.0.{n}')
        response = self.client.get(self.url, HTTP_X_FORWARDED_FOR='10.0.0.99')
        self.assertEqual(response.status_code, status.HTTP_429_TOO_MANY_REQUESTS)

    def test_cache_backend_supports_throttling(self):
        cache.set('throttle-probe', [1], 5)
        self.assertEqual(cache.get('throttle-probe'), [1])
