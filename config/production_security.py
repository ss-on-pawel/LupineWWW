"""Explicit production policy, applied after instance-specific settings are loaded."""
from django.core.exceptions import ImproperlyConfigured


def apply_production_security(values, *, trust_https_proxy=False):
    key = values.get('SECRET_KEY', '')
    hosts = values.get('ALLOWED_HOSTS', [])
    if values.get('DEBUG') is not False:
        raise ImproperlyConfigured('Production requires DEBUG=False.')
    if len(key) < 50 or len(set(key)) < 5 or key.startswith('django-insecure-'):
        raise ImproperlyConfigured('Production requires a private strong SECRET_KEY.')
    if not hosts or '*' in hosts:
        raise ImproperlyConfigured('Production requires explicit ALLOWED_HOSTS.')
    values.update(
        SESSION_COOKIE_SECURE=True,
        CSRF_COOKIE_SECURE=True,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE='Lax',
        SECURE_CONTENT_TYPE_NOSNIFF=True,
        X_FRAME_OPTIONS='DENY',
        SECURE_HSTS_SECONDS=3600,
        SECURE_HSTS_INCLUDE_SUBDOMAINS=False,
        SECURE_HSTS_PRELOAD=False,
    )
    if trust_https_proxy:
        # Enable only after checking that the trusted reverse proxy overwrites
        # this header and the application listener is not publicly reachable.
        values['SECURE_PROXY_SSL_HEADER'] = ('HTTP_X_FORWARDED_PROTO', 'https')
        values['SECURE_SSL_REDIRECT'] = True
