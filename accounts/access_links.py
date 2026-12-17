"""Instance-bound, single-use password links for administrator-managed accounts."""
from urllib.parse import urlsplit

from django.conf import settings
from django.contrib.auth.tokens import PasswordResetTokenGenerator
from django.core.exceptions import ImproperlyConfigured
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import base36_to_int, urlsafe_base64_encode

LINK_LIFETIME_SECONDS = 3600


def instance_origin(request):
    origin = getattr(settings, 'LUPINE_PUBLIC_URL', '') or 'https://' + request.get_host()
    parsed = urlsplit(origin)
    if (parsed.scheme != 'https' or parsed.netloc != request.get_host()
            or parsed.username or parsed.password or parsed.path not in ('', '/')
            or parsed.query or parsed.fragment):
        raise ImproperlyConfigured('Nieprawidłowy publiczny adres instancji AMS.')
    return origin.rstrip('/')


class AccountAccessTokenGenerator(PasswordResetTokenGenerator):
    key_salt = 'lupine.accounts.AccountAccessTokenGenerator'

    def __init__(self, origin):
        super().__init__()
        self.origin = origin

    def _make_hash_value(self, user, timestamp):
        return super()._make_hash_value(user, timestamp) + '|' + self.origin + '|' + str(user.is_active)

    def check_token(self, user, token):
        if not user or not user.is_active or not super().check_token(user, token):
            return False
        age = self._num_seconds(self._now()) - base36_to_int(token.split('-', 1)[0])
        return 0 <= age <= LINK_LIFETIME_SECONDS


def access_link_email(request, user):
    origin = instance_origin(request)
    generator = AccountAccessTokenGenerator(origin)
    path = reverse('accounts:access-confirm', kwargs={
        'uidb64': urlsafe_base64_encode(force_bytes(user.pk)), 'token': generator.make_token(user)})
    invitation = not user.has_usable_password()
    subject = 'Lupine AMS — zaproszenie do systemu' if invitation else 'Lupine AMS — ustawienie nowego hasła'
    body = '\n'.join([
        'Utworzono dla Ciebie konto w Lupine AMS.' if invitation else 'Administrator przesłał link do ustawienia nowego hasła w Lupine AMS.',
        '', 'Login: ' + user.get_username(), 'System: ' + origin, '',
        'Ustaw hasło, otwierając poniższy link:', origin + path, '',
        'Link jest jednorazowy i ważny przez godzinę.',
        'Dotychczasowe hasło, jeśli zostało ustawione, działa do czasu zatwierdzenia nowego.',
        'Jeśli nie oczekujesz tej wiadomości, skontaktuj się z administratorem swojej organizacji.',
    ])
    return subject, body
