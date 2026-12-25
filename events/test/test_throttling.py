# Copyright (C) 2025 All rights reserved.
# This file is part of the Delve project, which is licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the root of this repository for details.

import base64
import os
import subprocess
import sys
import threading
import time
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
from rest_framework.request import Request
from rest_framework.exceptions import AuthenticationFailed, Throttled
from rest_framework.test import APIClient, APIRequestFactory, APITestCase
from rest_framework.throttling import SimpleRateThrottle

from delve.throttle_config import num_proxies_from_env, rate_from_env
from django.core.exceptions import ImproperlyConfigured
from events.authentication import IngestJWTAuthentication, ThrottledBasicAuthentication, _IngestTokenVerifier


# Real hashers take seconds per login on slow machines and are not under test.
FAST_HASHERS = ['django.contrib.auth.hashers.MD5PasswordHasher']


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


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class ThrottlingTests(APITestCase):
    """Rates are patched low so the limit can be reached in a few requests.

    DRF reads THROTTLE_RATES once at import, so the class attribute is patched
    rather than using override_settings.
    """

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        patcher = mock.patch.object(
            SimpleRateThrottle, 'THROTTLE_RATES', {'anon': '3/min', 'user': '5/min', 'ingest': '8/min'}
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

    def test_429_has_retry_after_for_basic_limit(self):
        self.client.credentials(HTTP_AUTHORIZATION=basic('throttled', 'wrong'))
        for _ in range(3):
            self.client.get(self.url)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
        self.assertTrue(1 <= int(response['Retry-After']) <= 60)

    def test_users_sharing_an_address_are_not_locked_out_by_valid_logins(self):
        users = [
            get_user_model().objects.create_user(username=f'shared{n}', password='pw-shared')
            for n in range(10)
        ]
        for user in users:
            self.client.credentials(HTTP_AUTHORIZATION=basic(user.username, 'pw-shared'))
            self.assertEqual(self.client.get(self.url).status_code, status.HTTP_200_OK)

    def test_one_users_user_limit_does_not_block_another_on_same_address(self):
        other = get_user_model().objects.create_user(username='other', password='pw')
        self.client.force_authenticate(self.user)
        for _ in range(6):
            self.client.get(self.url)
        self.client.force_authenticate(other)
        self.assertEqual(self.client.get(self.url).status_code, status.HTTP_200_OK)

    def test_wrong_passwords_from_one_address_do_not_block_another_address(self):
        self.client.credentials(HTTP_AUTHORIZATION=basic('throttled', 'wrong'))
        for _ in range(4):
            self.client.get(self.url, REMOTE_ADDR='203.0.113.1')
        self.client.credentials(HTTP_AUTHORIZATION=basic('throttled', 'correct-password'))
        self.assertEqual(
            self.client.get(self.url, REMOTE_ADDR='203.0.113.2').status_code,
            status.HTTP_200_OK,
        )

    def test_basic_limit_is_exact_under_concurrent_requests(self):
        """20 threads send a wrong password at once. Exactly 3 may be checked."""
        factory = APIRequestFactory()
        results = []
        lock = threading.Lock()
        barrier = threading.Barrier(20)

        def slow_wrong_password(self, userid, password, request=None):
            time.sleep(0.05)  # stands in for the password hash
            raise AuthenticationFailed('Invalid username/password.')

        def attempt():
            try:
                request = Request(factory.get('/', HTTP_AUTHORIZATION=basic('nobody', 'x')))
                barrier.wait()
                try:
                    ThrottledBasicAuthentication().authenticate(request)
                    outcome = 'ok'
                except Throttled:
                    outcome = 'throttled'
                except AuthenticationFailed:
                    outcome = 'checked'
                with lock:
                    results.append(outcome)
            except Exception as exc:
                with lock:
                    results.append(repr(exc))

        threads = [threading.Thread(target=attempt) for _ in range(20)]
        with mock.patch.object(
            ThrottledBasicAuthentication, 'authenticate_credentials', slow_wrong_password
        ):
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(results.count('checked'), 3)
        self.assertEqual(results.count('throttled'), 17)


def _drf_settings(**changes):
    config = dict(settings.REST_FRAMEWORK)
    config.update(changes)
    return config


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class ProxyTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        patcher = mock.patch.object(
            SimpleRateThrottle, 'THROTTLE_RATES', {'anon': '3/min', 'user': '5/min', 'ingest': '8/min'}
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        get_user_model().objects.create_user(username='p', password='pw')
        self.url = reverse('event-list')

    def fail(self, forwarded):
        self.client.credentials(HTTP_AUTHORIZATION=basic('p', 'wrong'))
        return self.client.get(self.url, HTTP_X_FORWARDED_FOR=forwarded, REMOTE_ADDR='10.1.1.1')

    def test_trusted_proxy_mode_uses_the_entry_the_proxy_added(self):
        with override_settings(REST_FRAMEWORK=_drf_settings(NUM_PROXIES=1)):
            # The client controls the first entry. The proxy added the last.
            for n in range(3):
                self.assertEqual(self.fail(f'forged{n}, 198.51.100.7').status_code, 401)
            self.assertEqual(self.fail('forged9, 198.51.100.7').status_code, 429)
            # A different real client is counted on its own.
            self.assertEqual(self.fail('forged9, 198.51.100.8').status_code, 401)

    def test_default_mode_ignores_forwarded_for(self):
        for n in range(3):
            self.assertEqual(self.fail(f'198.51.100.{n}').status_code, 401)
        self.assertEqual(self.fail('198.51.100.99').status_code, 429)


@override_settings(PASSWORD_HASHERS=FAST_HASHERS, DELVE_INGEST_ENABLED=True, DELVE_INGEST_USERNAME='delve-ingest')
class IngestScopeTests(APITestCase):
    """Uses the real IngestJWTAuthentication. Only the JWKS signature check is
    replaced, because it needs a network call to an issuer."""

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        patcher = mock.patch.object(
            SimpleRateThrottle, 'THROTTLE_RATES', {'anon': '3/min', 'user': '5/min', 'ingest': '8/min'}
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        claims = {'azp': 'delve-ingest', 'aud': ['delve-ingest'], 'exp': time.time() + 300}
        verify = mock.patch.object(_IngestTokenVerifier, 'verify_token', return_value=claims)
        verify.start()
        self.addCleanup(verify.stop)
        settings_patch = override_settings(
            DELVE_INGEST_AUDIENCE='delve-ingest',
            DELVE_INGEST_JWKS_URL='https://issuer.invalid/certs',
            DELVE_INGEST_SIGN_ALGO='RS256',
            DELVE_INGEST_LEEWAY=30,
        )
        settings_patch.enable()
        self.addCleanup(settings_patch.disable)
        self.client.credentials(HTTP_AUTHORIZATION='Bearer fake.token.value')
        self.ingress = reverse('ingress', args=['main', 'src', 'json'])

    def post(self):
        return self.client.post(self.ingress, data='{"a": 1}', content_type='application/json')

    def test_jwt_identity_is_the_ingest_service_user(self):
        self.assertEqual(self.post().status_code, 201)
        self.assertEqual(
            get_user_model().objects.get(username='delve-ingest').events.count(), 1
        )

    def test_ingest_posts_are_not_stopped_by_the_user_limit(self):
        # User limit is 5/min. Ingest limit is 8/min.
        for _ in range(8):
            self.assertEqual(self.post().status_code, 201)
        response = self.post()
        self.assertEqual(response.status_code, 429)
        self.assertIn('Retry-After', response)

    def test_ingest_user_api_calls_use_ingest_bucket_not_user_bucket(self):
        url = reverse('event-list')
        for _ in range(8):
            self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual(self.client.get(url).status_code, 429)

    def test_ingest_traffic_does_not_use_up_a_normal_users_bucket(self):
        for _ in range(8):
            self.post()
        normal = APIClient()
        user = get_user_model().objects.create_user(username='normal', password='pw')
        normal.force_authenticate(user)
        for _ in range(5):
            self.assertEqual(normal.get(reverse('event-list')).status_code, 200)

    def test_one_user_has_separate_buckets_on_ingress_and_other_routes(self):
        user = get_user_model().objects.create_user(username='both', password='pw')
        client = APIClient()
        client.force_authenticate(user)
        listing = reverse('event-list')
        post = lambda: client.post(self.ingress, data='{"a": 1}', content_type='application/json')
        # Use up the user scope (5/min) on a normal route.
        for _ in range(5):
            self.assertEqual(client.get(listing).status_code, 200)
        self.assertEqual(client.get(listing).status_code, 429)
        # The same user can still ship, up to the ingest scope (8/min).
        for _ in range(8):
            self.assertEqual(post().status_code, 201)
        self.assertEqual(post().status_code, 429)
        # Each scope stopped on its own count.
        self.assertEqual(client.get(listing).status_code, 429)
        # The real bearer-token identity is the ingest service user, and it is counted
        # in the ingest scope only: its own 8 requests across both routes.
        for _ in range(4):
            self.assertEqual(self.post().status_code, 201)
        for _ in range(4):
            self.assertEqual(self.client.get(listing).status_code, 200)
        self.assertEqual(self.post().status_code, 429)
        self.assertEqual(self.client.get(listing).status_code, 429)

    def test_normal_api_calls_do_not_use_up_the_ingest_bucket(self):
        user = get_user_model().objects.create_user(username='normal2', password='pw')
        normal = APIClient()
        normal.force_authenticate(user)
        for _ in range(6):
            normal.get(reverse('event-list'))
        self.assertEqual(self.post().status_code, 201)


class StartupValidationTests(APITestCase):
    def test_rate_accepts_valid_values(self):
        with mock.patch.dict(os.environ, {'X_RATE': '6000/min'}):
            self.assertEqual(rate_from_env('X_RATE', '1/sec'), '6000/min')
        self.assertEqual(rate_from_env('X_UNSET_RATE', '60/hour'), '60/hour')

    def test_rate_rejects_bad_values(self):
        for bad in ['', 'fast', '60', '60/', '/min', '0/min', '-5/min', '60/minute', '60/fortnight', '6o/min']:
            with mock.patch.dict(os.environ, {'X_RATE': bad}):
                with self.assertRaises(ImproperlyConfigured, msg=bad) as ctx:
                    rate_from_env('X_RATE', '1/sec')
                self.assertIn('X_RATE', str(ctx.exception))

    def test_num_proxies_rejects_negative_and_non_integer(self):
        for bad in ['-1', 'one', '1.5', '']:
            with mock.patch.dict(os.environ, {'X_PROXIES': bad}):
                with self.assertRaises(ImproperlyConfigured, msg=bad):
                    num_proxies_from_env('X_PROXIES')
        with mock.patch.dict(os.environ, {'X_PROXIES': '2'}):
            self.assertEqual(num_proxies_from_env('X_PROXIES'), 2)

    def test_server_does_not_start_with_a_bad_rate(self):
        env = dict(os.environ, DELVE_API_THROTTLE_ANON='sixty')
        result = subprocess.run(
            [sys.executable, 'manage.py', 'check'],
            cwd=settings.BASE_DIR, env=env, capture_output=True, text=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('DELVE_API_THROTTLE_ANON', result.stderr)
