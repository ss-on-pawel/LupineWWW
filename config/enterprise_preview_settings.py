"""Opt-in local synthetic preview. Never used by default or by production."""
from .settings import *  # noqa: F401,F403

LUPINE_EDITION = 'enterprise'
LUPINE_PRESENTATION_MODE = True
ALLOWED_HOSTS = ['127.0.0.1', 'localhost', 'testserver']
DATABASES = {'default': {'ENGINE': 'django.db.backends.sqlite3',
                         'NAME': BASE_DIR.parent / 'enterprise-stage-1' / 'local-preview.sqlite3'}}
LUPINE_SYNTHETIC_PREVIEW = True
