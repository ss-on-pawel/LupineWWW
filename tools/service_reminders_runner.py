"""Cron entry point: load this instance's protected SMTP environment, no shell eval."""
import argparse
from datetime import datetime
import os
from pathlib import Path
import shlex
import subprocess
import sys
from zoneinfo import ZoneInfo


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--mail-env', required=True)
    parser.add_argument('--force', action='store_true', help='Ignore the 07:00–19:59 Warsaw execution window')
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args()
    if not args.force and not 7 <= datetime.now(ZoneInfo('Europe/Warsaw')).hour <= 19:
        return 0
    allowed = {'EMAIL_HOST', 'EMAIL_HOST_USER', 'EMAIL_HOST_PASSWORD', 'DEFAULT_FROM_EMAIL',
               'SERVER_EMAIL', 'LUPINE_PUBLIC_URL', 'EMAIL_PORT', 'EMAIL_USE_TLS', 'EMAIL_USE_SSL', 'EMAIL_TIMEOUT'}
    env = dict(os.environ, DJANGO_SETTINGS_MODULE='config.settings', PYTHONDONTWRITEBYTECODE='1')
    for line in Path(args.mail_env).read_text().splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        key, value = line.split('=', 1)
        if key.strip() in allowed:
            parts = shlex.split(value, comments=False)
            env[key.strip()] = ' '.join(parts)
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run([sys.executable, '-B', str(root / 'manage.py'), 'process_service_reminders',
                             '--dry-run' if args.dry_run else '--send'], cwd=root, env=env,
                            capture_output=True, text=True, timeout=600)
    if result.returncode:
        # Django/SMTP exceptions may contain credentials; private application logs
        # and delivery states are the diagnostic source, never echo arbitrary env.
        print('Service scheduler failed; inspect application state. Exit:', result.returncode)
    else:
        print(datetime.now(ZoneInfo('Europe/Warsaw')).isoformat(), result.stdout.strip())
    return result.returncode


if __name__ == '__main__':
    raise SystemExit(main())
