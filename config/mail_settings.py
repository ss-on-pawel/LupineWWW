"""Optional transactional SMTP settings; credentials come from the process env."""
import os


def environment_mail_settings():
    values = {}
    strings = ('EMAIL_HOST', 'EMAIL_HOST_USER', 'EMAIL_HOST_PASSWORD', 'DEFAULT_FROM_EMAIL',
               'SERVER_EMAIL', 'LUPINE_PUBLIC_URL')
    for name in strings:
        if os.environ.get(name):
            values[name] = os.environ[name]
    if values.get('EMAIL_HOST'):
        values['EMAIL_BACKEND'] = 'django.core.mail.backends.smtp.EmailBackend'
        values['EMAIL_PORT'] = int(os.environ.get('EMAIL_PORT', '587'))
        values['EMAIL_USE_TLS'] = os.environ.get('EMAIL_USE_TLS', 'true').lower() in ('1', 'true', 'yes')
        values['EMAIL_USE_SSL'] = os.environ.get('EMAIL_USE_SSL', 'false').lower() in ('1', 'true', 'yes')
    values['EMAIL_TIMEOUT'] = int(os.environ.get('EMAIL_TIMEOUT', '10'))
    return values
