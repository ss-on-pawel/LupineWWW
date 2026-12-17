import io
import uuid
from datetime import date, timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.test import TransactionTestCase, skipUnlessDBFeature
from django.urls import reverse
from django.utils import timezone

from locations.models import Location
from .models import Asset, AssetAttachment, AssetChangeRequest, AssetServiceAlert
from .change_queue import approve_command
from .service_models import ServicePlan, ServiceOccurrence, ServiceCompletion, ServiceNotificationDelivery, ServiceSchedulerRun
from .service_forms import ServicePlanForm, ServiceCompletionForm
from .service_logic import shifted, make_occurrence, generate_fixed, complete_occurrence


@override_settings(LUPINE_EDITION='enterprise', LUPINE_PRESENTATION_MODE=False,
                   EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend', LUPINE_PUBLIC_URL='https://ams.example.test')
class ServicePlanningTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.admin = User.objects.create_user(username='service-admin', email='admin@example.test')
        self.admin.profile.role = 'admin'
        self.admin.profile.interface_mode = 'enterprise'
        self.admin.profile.save()
        self.user = User.objects.create_user(username='service-user', email='user@example.test')
        self.user.profile.interface_mode = 'full'
        self.user.profile.save()
        self.root = Location.objects.create(name='Serwis lokalizacja', code='SERVICE-ROOT')
        self.other = Location.objects.create(name='Obca filia', code='SERVICE-OTHER')
        self.user.profile.allowed_locations.add(self.root)
        self.asset = Asset.objects.create(name='Sprężarka', barcode='SERVICE-1', location_fk=self.root)
        self.client.force_login(self.admin)

    def plan(self, **kw):
        params = dict(asset=self.asset, title='Konserwacja', coordinator=self.user,
                      first_due=date(2026, 1, 31), unit='months', interval=1,
                      basis='fixed', protocol_required=False)
        params.update(kw)
        plan = ServicePlan.objects.create(**params)
        make_occurrence(plan, 0, plan.first_due)
        return plan

    def completion(self, **kw):
        data = dict(performed_on=date(2026, 2, 1), executor='Serwis testowy', result='positive',
                    notes='Wykonano zgodnie z instrukcją', protocol=None, next_due=None, request_id=uuid.uuid4())
        data.update(kw)
        return data

    def create_data(self, **kw):
        data = dict(title='Badanie', kind='formal', requirement='Decyzja testowa', coordinator=self.user.pk,
                    first_due='2027-01-31', unit='months', interval=1, basis='fixed', reminder_days='30,14,7,1,0')
        data.update(kw)
        return data

    def test_calendar_anchor_keeps_month_end_and_leap_day(self):
        self.assertEqual(shifted(date(2026, 1, 31), 'months', 1), date(2026, 2, 28))
        self.assertEqual(shifted(date(2026, 1, 31), 'months', 1, 2), date(2026, 3, 31))
        self.assertEqual(shifted(date(2024, 2, 29), 'years', 1), date(2025, 2, 28))

    def test_fixed_generation_keeps_all_missed_obligations_and_is_idempotent(self):
        plan = self.plan()
        self.assertEqual(generate_fixed(plan, date(2026, 3, 5)), 2)
        self.assertEqual(generate_fixed(plan, date(2026, 3, 5)), 0)
        self.assertEqual(list(plan.occurrences.values_list('due_date', flat=True)), [date(2026, 1, 31), date(2026, 2, 28), date(2026, 3, 31)])

    def test_late_fixed_completion_does_not_move_schedule(self):
        plan = self.plan()
        complete_occurrence(plan.occurrences.first(), self.completion(performed_on=date(2026, 3, 4)), self.admin)
        generate_fixed(plan, date(2026, 3, 5))
        self.assertTrue(plan.occurrences.filter(due_date=date(2026, 2, 28), status='open').exists())

    def test_completion_based_cycle_uses_actual_date(self):
        plan = self.plan(basis='completion')
        complete_occurrence(plan.occurrences.first(), self.completion(performed_on=date(2026, 3, 4)), self.admin)
        self.assertEqual(plan.occurrences.order_by('-sequence').first().due_date, date(2026, 4, 4))

    def test_document_can_override_completion_cycle(self):
        plan = self.plan(basis='completion')
        complete_occurrence(plan.occurrences.first(), self.completion(next_due=date(2026, 6, 15)), self.admin)
        self.assertEqual(plan.occurrences.order_by('-sequence').first().due_date, date(2026, 6, 15))

    def test_negative_and_conditional_results_keep_open(self):
        plan = self.plan(basis='completion')
        occurrence = plan.occurrences.first()
        for result in ('negative', 'conditional'):
            complete_occurrence(occurrence, self.completion(result=result), self.admin)
        occurrence.refresh_from_db()
        self.assertEqual(occurrence.status, 'open')
        self.assertEqual(plan.occurrences.count(), 1)
        self.assertEqual(occurrence.completions.count(), 2)

    def test_protocol_required_blocks_positive_completion(self):
        plan = self.plan(protocol_required=True)
        with self.assertRaises(ValidationError):
            complete_occurrence(plan.occurrences.first(), self.completion(), self.admin)
        self.assertFalse(ServiceCompletion.objects.exists())

    def test_protocol_from_other_asset_is_rejected(self):
        other = Asset.objects.create(name='Inne urządzenie', barcode='SERVICE-2', location_fk=self.other)
        attachment = AssetAttachment.objects.create(asset=other, file='private/test.pdf', title='Protokół', original_filename='test.pdf', size_bytes=1)
        with self.assertRaises(ValidationError):
            complete_occurrence(self.plan().occurrences.first(), self.completion(protocol=attachment), self.admin)

    def test_completion_retry_is_idempotent_and_changed_payload_is_rejected(self):
        occurrence = self.plan(basis='completion').occurrences.first()
        data = self.completion()
        first = complete_occurrence(occurrence, data, self.admin)
        self.assertEqual(complete_occurrence(occurrence, data, self.admin).pk, first.pk)
        with self.assertRaises(ValidationError):
            complete_occurrence(occurrence, dict(data, notes='Inna treść'), self.admin)
        self.assertEqual(ServiceCompletion.objects.count(), 1)

    def test_month_precision_stores_end_and_displays_only_month(self):
        form = ServicePlanForm(self.create_data(first_due='2027-02-02', month_precision='on'), asset=self.asset)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data['first_due'], date(2027, 2, 28))
        plan = self.plan(first_due=date(2026, 1, 31), month_precision=True)
        generate_fixed(plan, date(2026, 2, 1))
        self.assertEqual(plan.occurrences.last().due_label, '02.2026')

    def test_form_validates_basis_days_and_formal_requirement(self):
        form = ServicePlanForm(self.create_data(requirement='', reminder_days='-1,abc'), asset=self.asset)
        self.assertFalse(form.is_valid())
        self.assertIn('requirement', form.errors)
        self.assertIn('reminder_days', form.errors)

    def test_future_completion_and_fixed_override_are_invalid(self):
        occurrence = self.plan().occurrences.first()
        data = self.completion(performed_on=timezone.localdate() + timedelta(days=1), next_due=date(2030, 1, 1))
        form = ServiceCompletionForm(data, occurrence=occurrence)
        self.assertFalse(form.is_valid())
        self.assertIn('performed_on', form.errors)
        self.assertIn('next_due', form.errors)

    def test_paused_or_inactive_asset_stops_generation(self):
        plan = self.plan(active=False)
        self.assertEqual(generate_fixed(plan, date(2026, 3, 5)), 0)
        plan.active = True
        plan.save()
        self.asset.is_active = False
        self.asset.status = 'inactive'
        self.asset.save()
        self.assertEqual(generate_fixed(plan, date(2026, 3, 5)), 0)

    def test_dashboard_scopes_detail_export_and_legacy_alerts(self):
        plan = self.plan()
        other_asset = Asset.objects.create(name='TAJNE', barcode='SECRET-SERVICE', location_fk=self.other)
        hidden = self.plan(asset=other_asset, title='UKRYTY')
        AssetServiceAlert.objects.create(asset=other_asset, reason='UKRYTY ALERT', alert_date=date(2026, 1, 1))
        self.client.force_login(self.user)
        response = self.client.get(reverse('assets:service-dashboard'))
        self.assertContains(response, 'Konserwacja')
        self.assertNotContains(response, 'UKRYTY')
        self.assertEqual(self.client.get(reverse('assets:service-plan-detail', args=[hidden.pk])).status_code, 404)
        self.assertNotIn('UKRYTY', self.client.get(reverse('assets:service-dashboard'), {'export': 'csv'}).content.decode('utf8'))
        self.assertEqual(self.client.get(reverse('assets:service-plan-detail', args=[plan.pk])).status_code, 200)

    def test_lite_and_anonymous_cannot_open_service(self):
        self.client.logout()
        self.assertEqual(self.client.get(reverse('assets:service-dashboard')).status_code, 302)
        self.user.profile.interface_mode = 'lite'
        self.user.profile.save()
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(reverse('assets:service-dashboard')).status_code, 403)

    def test_visit_keeps_due_date_and_history(self):
        occurrence = self.plan().occurrences.first()
        response = self.client.post(reverse('assets:service-occurrence-action', args=[occurrence.pk, 'visit']),
            {'visit_date': '2027-01-01', 'status': 'scheduled', 'executor': 'Firma', 'notes': 'Umówiono wizytę'})
        self.assertEqual(response.status_code, 302)
        occurrence.refresh_from_db()
        self.assertEqual(occurrence.due_date, date(2026, 1, 31))
        self.assertEqual(occurrence.visit_date, date(2027, 1, 1))
        self.assertEqual(occurrence.plan.events.count(), 1)

    def test_user_cannot_close_even_via_queue(self):
        occurrence = self.plan().occurrences.first()
        self.user.profile.changes_require_approval = True
        self.user.profile.save()
        self.client.force_login(self.user)
        self.assertEqual(self.client.post(reverse('assets:service-occurrence-action', args=[occurrence.pk, 'cancel']), {'reason': 'Test'}).status_code, 403)
        self.assertFalse(AssetChangeRequest.objects.exists())

    def test_plan_creation_waits_for_approval_and_rechecks_scope(self):
        self.user.profile.changes_require_approval = True
        self.user.profile.save()
        self.client.force_login(self.user)
        response = self.client.post(reverse('assets:service-plan-create', args=[self.asset.pk]), self.create_data())
        self.assertEqual(response.status_code, 302)
        self.assertFalse(ServicePlan.objects.exists())
        proposal = AssetChangeRequest.objects.get()
        self.user.profile.allowed_locations.clear()
        from django.core.exceptions import PermissionDenied
        with self.assertRaises(PermissionDenied):
            approve_command(proposal, self.admin)
        self.assertFalse(ServicePlan.objects.exists())

    def test_approval_creates_plan_and_preserves_legacy_alert(self):
        old = AssetServiceAlert.objects.create(asset=self.asset, reason='Stary alert', alert_date=date(2026, 1, 1))
        self.user.profile.changes_require_approval = True
        self.user.profile.save()
        self.client.force_login(self.user)
        self.client.post(reverse('assets:service-plan-create', args=[self.asset.pk]), self.create_data())
        approve_command(AssetChangeRequest.objects.get(), self.admin)
        self.assertEqual(ServicePlan.objects.count(), 1)
        old.refresh_from_db()
        self.assertEqual(old.status, 'active')

    def test_completion_approval_does_not_close_until_accepted(self):
        reviewer = get_user_model().objects.create_superuser(username='service-reviewer', email='reviewer@example.test')
        reviewer.profile.interface_mode = 'enterprise'
        reviewer.profile.save()
        occurrence = self.plan(basis='completion').occurrences.first()
        self.admin.profile.changes_require_approval = True
        self.admin.profile.save()
        self.client.post(reverse('assets:service-occurrence-action', args=[occurrence.pk, 'complete']), {k: v for k, v in self.completion().items() if v is not None})
        occurrence.refresh_from_db()
        self.assertEqual(occurrence.status, 'open')
        self.assertFalse(ServiceCompletion.objects.exists())
        approve_command(AssetChangeRequest.objects.get(), reviewer)
        occurrence.refresh_from_db()
        self.assertEqual(occurrence.status, 'done')

    def command(self, *args):
        call_command('process_service_reminders', *args, stdout=io.StringIO())

    def test_daily_email_is_deduplicated(self):
        self.plan(first_due=timezone.localdate() + timedelta(days=7), email_enabled=True)
        self.command('--send')
        self.command('--send')
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.user.email])
        self.assertIn('/service/', mail.outbox[0].body)
        self.assertEqual(ServiceNotificationDelivery.objects.get().status, 'sent')

    def test_moved_asset_does_not_email_previous_user(self):
        self.plan(first_due=timezone.localdate() + timedelta(days=7), email_enabled=True)
        self.asset.location_fk = self.other
        self.asset.save()
        self.command('--send')
        self.assertEqual([m.to for m in mail.outbox], [[self.admin.email]])
        self.assertEqual(ServiceSchedulerRun.objects.get().summary['recipient_issues'], 1)

    def test_overdue_escalates_to_manager(self):
        self.plan(first_due=timezone.localdate() - timedelta(days=1), unit='once', email_enabled=True)
        self.command('--send')
        self.assertEqual({m.to[0] for m in mail.outbox}, {self.user.email, self.admin.email})

    def test_disabled_email_and_dry_run_do_not_send(self):
        self.plan(first_due=timezone.localdate(), email_enabled=False)
        self.command('--dry-run', '--send')
        self.assertFalse(ServiceSchedulerRun.objects.exists())
        self.command('--send')
        self.assertEqual(len(mail.outbox), 0)
        self.assertFalse(ServiceNotificationDelivery.objects.exists())

    def test_uncertain_smtp_does_not_retry(self):
        self.plan(first_due=timezone.localdate(), email_enabled=True)
        with patch('assets.management.commands.process_service_reminders.send_system_email', side_effect=TimeoutError):
            self.command('--send')
        self.command('--send')
        self.assertEqual(ServiceNotificationDelivery.objects.get().status, 'uncertain')
        self.assertEqual(len(mail.outbox), 0)

    def test_definitive_connection_failure_retries_with_limit(self):
        self.plan(first_due=timezone.localdate(), email_enabled=True)
        with patch('assets.management.commands.process_service_reminders.send_system_email', side_effect=ConnectionRefusedError):
            for _ in range(4):
                self.command('--send')
        delivery = ServiceNotificationDelivery.objects.get()
        self.assertEqual(delivery.attempts, 3)
        self.assertEqual(delivery.status, 'failed')

    def test_html_forms_render(self):
        plan = self.plan()
        urls = [reverse('assets:service-dashboard'), reverse('assets:service-plan-detail', args=[plan.pk]),
                reverse('assets:service-plan-create', args=[self.asset.pk]), reverse('assets:service-plan-toggle', args=[plan.pk]), reverse('assets:service-plan-settings', args=[plan.pk])]
        urls += [reverse('assets:service-occurrence-action', args=[plan.occurrences.first().pk, action]) for action in ('complete', 'visit', 'cancel')]
        for url in urls:
            self.assertEqual(self.client.get(url).status_code, 200, url)

    def test_settings_edit_preserves_anchor_and_logs_old_values(self):
        plan = self.plan()
        response = self.client.post(reverse('assets:service-plan-settings', args=[plan.pk]), {
            'title': 'Nowa nazwa', 'kind': 'internal', 'coordinator': self.admin.pk,
            'reminder_days': '7,1', 'email_enabled': 'on', 'reason': 'Zmiana odpowiedzialności'})
        self.assertEqual(response.status_code, 302)
        plan.refresh_from_db()
        self.assertEqual(plan.coordinator_id, self.admin.pk)
        self.assertEqual(plan.first_due, date(2026, 1, 31))
        self.assertIn('Konserwacja', plan.events.get().detail)
        self.assertTrue(plan.email_enabled)

    def test_overdue_after_scheduler_outage_is_not_lost(self):
        self.plan(first_due=timezone.localdate() - timedelta(days=4), unit='once', email_enabled=True)
        self.command('--send')
        self.assertEqual(len(mail.outbox), 2)

    def test_completed_protocol_cannot_be_deleted(self):
        from django.db.models.deletion import ProtectedError
        attachment = AssetAttachment.objects.create(asset=self.asset, file='private/test.pdf', title='Protokół', original_filename='test.pdf', size_bytes=1)
        occurrence = self.plan(protocol_required=True).occurrences.first()
        complete_occurrence(occurrence, self.completion(protocol=attachment), self.admin)
        with self.assertRaises(ProtectedError):
            attachment.delete()
        response = self.client.post(reverse('assets:attachment-delete', args=[self.asset.pk, attachment.pk]))
        self.assertEqual(response.status_code, 302)
        self.assertTrue(AssetAttachment.objects.filter(pk=attachment.pk).exists())


@skipUnlessDBFeature('has_select_for_update')
class ServiceConcurrencyTests(TransactionTestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username='parallel-service')
        location = Location.objects.create(name='Test', code='SERVICE-PARALLEL')
        asset = Asset.objects.create(name='Test machine', barcode='SERVICE-PARALLEL-ASSET', location_fk=location)
        self.plan = ServicePlan.objects.create(asset=asset, title='Parallel', coordinator=self.user,
            first_due=date(2026, 1, 31), unit='months', basis='completion', protocol_required=False)
        self.occurrence = make_occurrence(self.plan, 0, self.plan.first_due)

    def parallel(self, action):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from django.db import connections
        barrier = Barrier(2)
        def worker():
            try:
                barrier.wait(timeout=10)
                return action()
            finally:
                connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(worker) for _ in range(2)]
            return [future.result(timeout=30) for future in futures]

    def test_parallel_same_completion_creates_one_record_and_successor(self):
        data = dict(performed_on=date(2026, 2, 1), executor='Test', result='positive', notes='OK',
                    protocol=None, next_due=None, request_id=uuid.uuid4())
        self.parallel(lambda: complete_occurrence(self.occurrence, data, self.user).pk)
        self.assertEqual(ServiceCompletion.objects.count(), 1)
        self.assertEqual(self.plan.occurrences.count(), 2)

    def test_parallel_fixed_generation_is_unique(self):
        self.plan.basis = 'fixed'
        self.plan.save()
        self.parallel(lambda: generate_fixed(self.plan, date(2026, 3, 5)))
        self.assertEqual(self.plan.occurrences.count(), 3)
