from .settings import *  # noqa: F403

# Django creates an isolated test_<DB_NAME> PostgreSQL database for tests.
DATABASES['default']['CONN_MAX_AGE'] = 0  # noqa: F405
CACHES = {'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}}
EMAIL_BACKEND = 'django.core.mail.backends.locmem.EmailBackend'
PASSWORD_HASHERS = ['django.contrib.auth.hashers.MD5PasswordHasher']
CREDIT_WALLET_ENFORCED = False  # Legacy quota tests; wallet acceptance tests enable it explicitly.
