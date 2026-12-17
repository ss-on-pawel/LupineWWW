from django.contrib.auth.views import PasswordResetConfirmView, INTERNAL_RESET_SESSION_TOKEN
from django.db import transaction
from django.urls import reverse_lazy

from .access_links import AccountAccessTokenGenerator, instance_origin


class AccountAccessConfirmView(PasswordResetConfirmView):
    template_name = 'accounts/access_confirm.html'
    success_url = reverse_lazy('accounts:access-complete')
    title = 'Ustaw hasło'

    def dispatch(self, request, *args, **kwargs):
        self.token_generator = AccountAccessTokenGenerator(instance_origin(request))
        response = super().dispatch(request, *args, **kwargs)
        # Send only the origin: HTTPS CSRF checks need a Referer when the
        # browser omits Origin, while invitation tokens must never leak.
        response['Referrer-Policy'] = 'strict-origin'
        response['X-Robots-Tag'] = 'noindex, nofollow'
        return response

    def form_valid(self, form):
        # Recheck after acquiring the user lock: simultaneous submissions of the
        # same link must not both replace the password.
        with transaction.atomic():
            user = type(self.user).objects.select_for_update().get(pk=self.user.pk)
            token = self.request.session.get(INTERNAL_RESET_SESSION_TOKEN)
            if not self.token_generator.check_token(user, token):
                self.validlink = False
                return self.render_to_response(self.get_context_data())
            self.user = form.user = user
            return super().form_valid(form)
