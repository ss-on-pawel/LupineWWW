"""Generate calendar obligations and send one authorized digest per user/day."""
import smtplib
from collections import defaultdict

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from accounts.mail import send_system_email
from assets.service_logic import generate_fixed, eligible_recipient, OPEN_STATUSES
from assets.service_models import ServicePlan, ServiceOccurrence, ServiceNotificationDelivery, ServiceSchedulerRun


def collect_notifications(today):
    groups = defaultdict(list)
    recent = {}
    uncertain = set()
    for delivery in ServiceNotificationDelivery.objects.filter(status__in=['sent', 'sending', 'uncertain']).iterator():
        for occurrence_id in delivery.occurrence_ids:
            key = (delivery.recipient_id, occurrence_id)
            if delivery.status in {'sending', 'uncertain'}:
                uncertain.add(key)
            elif delivery.sent_at:
                recent[key] = max(recent.get(key, delivery.day), delivery.day)
    managers = list(get_user_model().objects.filter(is_active=True).filter(
        Q(is_superuser=True) | Q(profile__role__in=['admin', 'manager'])
    ).select_related('profile'))
    issues = 0
    occurrences = ServiceOccurrence.objects.filter(status__in=OPEN_STATUSES, plan__active=True,
        plan__email_enabled=True, plan__asset__is_active=True, plan__asset__status='active').select_related('plan__asset', 'plan__coordinator__profile')
    for occurrence in occurrences:
        days = (occurrence.due_date - today).days
        thresholds = {int(v) for v in occurrence.plan.reminder_days.split(',')}
        if days not in thresholds and days >= 0:
            continue
        owner = occurrence.plan.coordinator
        owner_ok = eligible_recipient(owner, occurrence.plan.asset) and bool(owner.email)
        recipients = [owner] if owner_ok else []
        if days < 0 or not owner_ok:
            recipients += [user for user in managers if eligible_recipient(user, occurrence.plan.asset) and user.email]
        if not owner_ok:
            issues += 1
        for recipient in {u.pk: u for u in recipients}.values():
            key = (recipient.pk, occurrence.pk)
            if key in uncertain:
                continue
            if days < 0 and key in recent and (today - recent[key]).days < 7:
                continue
            groups[recipient.pk].append(occurrence)
    return groups, issues


class Command(BaseCommand):
    help = 'Planowanie serwisów i zbiorcze przypomnienia. E-maile tylko z --send; --dry-run nic nie zapisuje.'

    def add_arguments(self, parser):
        parser.add_argument('--send', action='store_true')
        parser.add_argument('--dry-run', action='store_true')

    def handle(self, *args, **options):
        today = timezone.localdate()
        public_url = getattr(settings, 'LUPINE_PUBLIC_URL', '').rstrip('/')
        if options['send'] and not public_url.startswith('https://'):
            raise CommandError('Wysyłka wymaga poprawnego HTTPS LUPINE_PUBLIC_URL.')
        stats = dict(generated=0, sent=0, failed=0, uncertain=0, skipped=0, recipient_issues=0)
        if options['dry_run']:
            groups, issues = collect_notifications(today)
            self.stdout.write(f'DRY RUN: recipients={len(groups)}; recipient_issues={issues}; no writes or emails')
            return
        run = ServiceSchedulerRun.objects.create()
        for plan in ServicePlan.objects.filter(active=True, asset__is_active=True, asset__status='active').iterator():
            stats['generated'] += generate_fixed(plan, today)
        groups, stats['recipient_issues'] = collect_notifications(today)
        if options['send']:
            for user_id in groups:
                # Claim is committed before SMTP. A crash in sending state is
                # deliberately not auto-retried: delivery may already have occurred.
                with transaction.atomic():
                    delivery, _ = ServiceNotificationDelivery.objects.get_or_create(recipient_id=user_id, day=today)
                    delivery = ServiceNotificationDelivery.objects.select_for_update().get(pk=delivery.pk)
                    if delivery.status not in {'pending', 'failed'} or delivery.attempts >= 3:
                        stats['skipped'] += 1
                        continue
                    user = get_user_model().objects.select_related('profile').get(pk=user_id)
                    # Check permissions again immediately before dispatch.
                    fresh, _ = collect_notifications(today)
                    items = fresh.get(user_id, [])
                    if not user.email or not items:
                        delivery.status = 'skipped'
                        delivery.save(update_fields=['status'])
                        stats['skipped'] += 1
                        continue
                    delivery.status = 'sending'
                    delivery.attempts += 1
                    delivery.last_attempt = timezone.now()
                    delivery.occurrence_ids = [o.pk for o in items]
                    delivery.save()
                lines = ['Serwis i przeglądy — terminy wymagające uwagi', '']
                for item in items:
                    overdue = 'PO TERMINIE' if item.due_date < today else 'NADCHODZĄCY'
                    lines.append(f'{overdue}: {item.plan.asset.name} [{item.plan.asset.barcode}] — {item.plan.title}; termin {item.due_label}')
                lines += ['', public_url + '/service/', 'Zmiana daty wizyty nie zmienia terminu obowiązku.']
                try:
                    send_system_email('Lupine AMS — przypomnienia serwisowe', '\n'.join(lines), [user.email])
                except (smtplib.SMTPRecipientsRefused, smtplib.SMTPConnectError, ConnectionRefusedError):
                    ServiceNotificationDelivery.objects.filter(pk=delivery.pk).update(status='failed', error='Odrzucono odbiorcę lub połączenie. Ponowienie do 3 prób w tym dniu.')
                    stats['failed'] += 1
                except Exception:
                    ServiceNotificationDelivery.objects.filter(pk=delivery.pk).update(status='uncertain', error='Niepewny wynik SMTP. Wymaga kontroli administratora; bez automatycznego ponowienia.')
                    stats['uncertain'] += 1
                else:
                    ServiceNotificationDelivery.objects.filter(pk=delivery.pk).update(status='sent', sent_at=timezone.now(), error='')
                    stats['sent'] += 1
        run.finished_at = timezone.now()
        run.summary = stats
        run.save(update_fields=['finished_at', 'summary'])
        self.stdout.write(str(stats))
