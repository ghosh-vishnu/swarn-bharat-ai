from copy import deepcopy
from threading import Thread
from socketserver import StreamRequestHandler, TCPServer
from uuid import uuid4

import pytest
from django.core.cache import cache
from django.test import override_settings
from rest_framework.test import APIClient

from accounts.models import AccountToken
from accounts.services import issue_account_token, register_student
from config.settings import CACHES, REDIS_URL

pytestmark = pytest.mark.django_db


def test_real_redis_cache_and_auth_throttling():
    assert REDIS_URL, 'Configure REDIS_URL before running integration tests.'
    config = deepcopy(CACHES)
    config['default']['KEY_PREFIX'] = 'phase1-test-' + uuid4().hex
    config['default']['OPTIONS']['SOCKET_CONNECT_TIMEOUT'] = 3
    config['default']['OPTIONS']['SOCKET_TIMEOUT'] = 3
    with override_settings(CACHES=config):
        try:
            cache.set('connectivity', 'verified', timeout=30)
            assert cache.get('connectivity') == 'verified'
            client = APIClient()
            for _ in range(20):
                response = client.post('/api/v1/auth/login', {'email': 'missing@example.com', 'password': 'invalid'})
                assert response.status_code == 401
            response = client.post('/api/v1/auth/login', {'email': 'missing@example.com', 'password': 'invalid'})
            assert response.status_code == 429
        finally:
            # Only this test's UUID-prefixed keys; never flush the shared Redis DB.
            cache.delete_pattern('*')


class SMTPHandler(StreamRequestHandler):
    def handle(self):
        def reply(line):
            self.wfile.write(line + b'\r\n')
            self.wfile.flush()

        reply(b'220 localhost test SMTP')
        while line := self.rfile.readline():
            command = line.upper()
            if command.startswith((b'EHLO', b'HELO')):
                reply(b'250 localhost')
            elif command.startswith((b'MAIL', b'RCPT', b'RSET')):
                reply(b'250 OK')
            elif command.startswith(b'DATA'):
                reply(b'354 End with dot')
                data = bytearray()
                while (line := self.rfile.readline()) not in (b'.\r\n', b''):
                    data.extend(line)
                self.server.messages.append(bytes(data))
                reply(b'250 Accepted')
            elif command.startswith(b'QUIT'):
                reply(b'221 Bye')
                return
            else:
                reply(b'500 Unknown command')


def test_smtp_transport_delivers_token_over_local_socket():
    user = register_student({'email': 'smtp@example.com', 'full_name': 'Student', 'password': 'Strong-study-password-25!'})
    with TCPServer(('127.0.0.1', 0), SMTPHandler) as server:
        server.messages = []
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with override_settings(
                EMAIL_BACKEND='django.core.mail.backends.smtp.EmailBackend',
                EMAIL_HOST='127.0.0.1', EMAIL_PORT=server.server_address[1],
                EMAIL_HOST_USER='', EMAIL_HOST_PASSWORD='',
                EMAIL_USE_TLS=False, EMAIL_USE_SSL=False, EMAIL_TIMEOUT=3,
            ):
                issue_account_token(user, 'email')
            assert len(server.messages) == 1
            assert b'To: smtp@example.com' in server.messages[0]
            assert b'One-time token:' in server.messages[0]
            assert AccountToken.objects.filter(user=user).count() == 1
        finally:
            server.shutdown()
            thread.join(timeout=5)
