from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase
from .production_security import apply_production_security


class ProductionSecurityTests(SimpleTestCase):
    def settings(self):
        return {'DEBUG': False, 'SECRET_KEY': 'synthetic-private-key-for-test-only-0123456789-abcdef-ABCDEFGHIJ',
                'ALLOWED_HOSTS': ['test.invalid'], 'SECURE_PROXY_SSL_HEADER': None,
                'SECURE_SSL_REDIRECT': False, 'LUPINE_EDITION': 'enterprise'}

    def test_rejects_unsafe_production_settings(self):
        for change in ({'DEBUG': True}, {'SECRET_KEY': 'django-insecure-change-me-in-production'},
                       {'ALLOWED_HOSTS': []}, {'ALLOWED_HOSTS': ['*']}):
            with self.subTest(change=change), self.assertRaises(ImproperlyConfigured):
                apply_production_security(dict(self.settings(), **change))

    def test_preserves_instance_configuration_and_does_not_trust_proxy_by_default(self):
        values = self.settings()
        key = values['SECRET_KEY']
        apply_production_security(values)
        self.assertTrue(values['SESSION_COOKIE_SECURE'])
        self.assertTrue(values['CSRF_COOKIE_SECURE'])
        self.assertIsNone(values['SECURE_PROXY_SSL_HEADER'])
        self.assertFalse(values['SECURE_SSL_REDIRECT'])
        self.assertEqual(values['SECRET_KEY'], key)
        self.assertEqual(values['LUPINE_EDITION'], 'enterprise')
        self.assertFalse(values['SECURE_HSTS_INCLUDE_SUBDOMAINS'])

    def test_explicit_verified_proxy_enables_https_redirect_and_hsts(self):
        values = self.settings()
        apply_production_security(values, trust_https_proxy=True)
        self.assertEqual(values['SECURE_PROXY_SSL_HEADER'], ('HTTP_X_FORWARDED_PROTO', 'https'))
        self.assertTrue(values['SECURE_SSL_REDIRECT'])
        self.assertEqual(values['SECURE_HSTS_SECONDS'], 3600)
