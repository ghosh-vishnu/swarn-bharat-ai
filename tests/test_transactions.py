from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.core import mail
from django.db import connections
from rest_framework.exceptions import APIException
from rest_framework_simplejwt.exceptions import TokenError

from accounts.serializers import LoginSerializer, RefreshSerializer
from accounts.services import consume_account_token, issue_account_token, register_student

pytestmark = pytest.mark.django_db(transaction=True)


def run_together(operation):
    barrier = Barrier(2)

    def worker():
        try:
            barrier.wait(timeout=10)
            operation()
            return 'ok'
        except (APIException, TokenError):
            return 'rejected'
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(worker) for _ in range(2)]
        return sorted(future.result(timeout=30) for future in futures)


def test_concurrent_refresh_only_rotates_once():
    register_student({'email': 'concurrent@example.com', 'full_name': 'Student', 'password': 'Strong-study-password-25!'})
    serializer = LoginSerializer(data={'email': 'concurrent@example.com', 'password': 'Strong-study-password-25!'})
    serializer.is_valid(raise_exception=True)
    refresh = serializer.validated_data['refresh']

    def rotate():
        serializer = RefreshSerializer(data={'refresh': refresh})
        serializer.is_valid(raise_exception=True)

    assert run_together(rotate) == ['ok', 'rejected']


def test_concurrent_verification_token_is_single_use():
    import re
    user = register_student({'email': 'verify@example.com', 'full_name': 'Student', 'password': 'Strong-study-password-25!'})
    issue_account_token(user, 'email')
    raw = re.search(r'One-time token: (\S+)', mail.outbox[-1].body).group(1)
    assert run_together(lambda: consume_account_token(raw, 'email')) == ['ok', 'rejected']
