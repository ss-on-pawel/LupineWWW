"""Isolated local queue tests; never use client settings or production media."""
from .settings import *

SECRET_KEY = 'synthetic-queue-tests-only'
ALLOWED_HOSTS = ['testserver', 'localhost', '127.0.0.1']
DATABASES = {'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': ':memory:'}}
if os.environ.get('QUEUE_TEST_POSTGRES') == '1':
    DATABASES = {'default': {'ENGINE': 'django.db.backends.postgresql', 'NAME': 'postgres',
        'USER': 'queue_test', 'HOST': '127.0.0.1', 'PORT': '55461', 'TEST': {'NAME': 'test_change_queue'}}}
MEDIA_ROOT = BASE_DIR.parent / 'change-queue-tests' / 'media'
EMAIL_BACKEND = 'django.core.mail.backends.locmem.EmailBackend'
PASSWORD_HASHERS = ['django.contrib.auth.hashers.MD5PasswordHasher']
