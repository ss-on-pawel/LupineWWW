from django.conf import settings
from django.core.mail import get_connection, send_mail


def send_system_email(subject, body, recipients):
    sent = send_mail(
        subject=subject,
        message=body,
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=recipients,
        fail_silently=False,
        connection=get_connection(timeout=getattr(settings, 'EMAIL_TIMEOUT', None) or 10),
    )
    if sent != 1:
        raise RuntimeError('Serwer poczty nie przyjął wiadomości.')
