import json
import io
import uuid
from datetime import date
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.forms import UserCreateForm, UserEditForm
from accounts.models import UserProfile
from locations.models import Location
from .change_queue import approve_command
from .models import Asset, AssetChangeRequest, AssetAttachment, AssetTypeDictionary

User = get_user_model()


class ChangeQueueTests(TestCase):
    def setUp(self):
        self.root = Location.objects.create(name='Dostępna', code='QUEUE-ROOT')
        self.other = Location.objects.create(name='Obca', code='QUEUE-OTHER')
        self.author = self.user('author', 'user', queued=True)
        self.author.profile.allowed_locations.add(self.root)
        self.reviewer = self.user('reviewer', 'manager')
        self.asset = Asset.objects.create(name='Krzesło', barcode='QUEUE-001', location_fk=self.root)
        self.client.force_login(self.author)

    def user(self, name, role, queued=False):
        user = User.objects.create_user(username=name, password='test-password')
        user.profile.role = role
        user.profile.changes_require_approval = queued
        user.profile.interface_mode = 'full'
        user.profile.save()
        return user

    def move(self, ids=None, target=None):
        return self.client.post(reverse('assets:api-bulk-move'),
            data=json.dumps({'asset_ids': ids or [self.asset.pk], 'target_location_id': target or self.root.pk}),
            content_type='application/json')

    def proposal(self):
        return AssetChangeRequest.objects.get(operation='command')

    def approve(self, proposal=None):
        self.client.force_login(self.reviewer)
        return self.client.post(reverse('assets:change-approve', args=[(proposal or self.proposal()).pk]))

    def test_existing_account_default_is_autonomous(self):
        self.assertFalse(self.reviewer.profile.changes_require_approval)

    def test_bulk_move_waits_for_approval(self):
        child = Location.objects.create(name='Pokój', code='QUEUE-CHILD', parent=self.root)
        response = self.move(target=child.pk)
        self.assertEqual(response.status_code, 202)
        self.assertTrue(response.json()['queued'])
        self.asset.refresh_from_db()
        self.assertEqual(self.asset.location_fk_id, self.root.pk)
        self.approve()
        self.asset.refresh_from_db()
        self.assertEqual(self.asset.location_fk_id, child.pk)
        self.assertEqual(self.proposal().status, 'approved')

    def test_autonomy_change_does_not_approve_pending(self):
        self.move()
        self.author.profile.changes_require_approval = False
        self.author.profile.save()
        self.assertEqual(self.proposal().status, 'pending')
        self.approve()
        self.assertEqual(self.proposal().status, 'approved')

    def test_legacy_profile_flags_do_not_remove_autonomy(self):
        self.author.profile.asset_changes_require_approval = True
        self.author.profile.changes_require_approval = False
        self.author.profile.save()
        self.assertEqual(self.move().status_code, 200)
        self.assertFalse(AssetChangeRequest.objects.exists())

    def test_cannot_propose_outside_source_scope(self):
        foreign = Asset.objects.create(name='Obcy', barcode='QUEUE-FOREIGN', location_fk=self.other)
        self.assertEqual(self.move(ids=[foreign.pk]).status_code, 403)
        self.assertFalse(AssetChangeRequest.objects.exists())

    def test_cannot_propose_outside_target_scope(self):
        self.assertEqual(self.move(target=self.other.pk).status_code, 403)
        self.assertFalse(AssetChangeRequest.objects.exists())

    def test_lost_scope_blocks_approval(self):
        self.move()
        self.author.profile.allowed_locations.clear()
        response = self.approve()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.proposal().status, 'pending')

    def test_changed_data_blocks_approval(self):
        self.move()
        Asset.objects.filter(pk=self.asset.pk).update(name='Nowsze dane')
        response = self.approve()
        self.assertEqual(self.proposal().status, 'pending')
        self.assertIn('Dane zmieniły', ' '.join(str(m) for m in response.wsgi_request._messages))

    def test_inactive_author_blocks_approval(self):
        self.move()
        self.author.is_active = False
        self.author.save()
        self.approve()
        self.assertEqual(self.proposal().status, 'pending')

    def test_manager_cannot_approve_own_command(self):
        self.client.force_login(self.reviewer)
        self.reviewer.profile.changes_require_approval = True
        self.reviewer.profile.save()
        self.move()
        self.approve()
        self.assertEqual(self.proposal().status, 'pending')

    def test_cannot_approve_twice(self):
        self.move()
        self.approve()
        with self.assertRaises(ValidationError):
            approve_command(self.proposal(), self.reviewer)

    def test_identical_pending_submission_is_idempotent(self):
        self.move()
        self.move()
        self.assertEqual(AssetChangeRequest.objects.count(), 1)

    def test_rejection_requires_reason_and_does_not_apply(self):
        self.move()
        self.client.force_login(self.reviewer)
        url = reverse('assets:change-reject', args=[self.proposal().pk])
        self.client.post(url, {'comment': ''})
        self.assertEqual(self.proposal().status, 'pending')
        self.client.post(url, {'comment': 'Do poprawy'})
        self.assertEqual(self.proposal().status, 'rejected')
        self.assertEqual(self.proposal().review_comment, 'Do poprawy')

    def test_lite_author_sees_only_own_requests_and_details(self):
        self.move()
        proposal = self.proposal()
        self.author.profile.interface_mode = 'lite'
        self.author.profile.save()
        response = self.client.get(reverse('assets:change-list'))
        self.assertContains(response, 'Moje wnioski')
        self.assertEqual(self.client.get(reverse('assets:change-detail', args=[proposal.pk])).status_code, 200)
        self.client.force_login(self.user('stranger', 'user'))
        self.assertEqual(self.client.get(reverse('assets:change-detail', args=[proposal.pk])).status_code, 404)
        self.assertNotContains(self.client.get(reverse('assets:change-list')), 'Przeniesienie kartotek')

    def test_regular_user_cannot_approve(self):
        self.move()
        self.assertEqual(self.client.post(reverse('assets:change-approve', args=[self.proposal().pk])).status_code, 403)

    def test_location_update_is_deferred(self):
        response = self.client.post(reverse('locations:update', args=[self.root.pk]), {'name': 'Nowa nazwa', 'code': self.root.code, 'is_active': 'on'})
        self.assertEqual(response.status_code, 302)
        self.root.refresh_from_db()
        self.assertEqual(self.root.name, 'Dostępna')
        self.approve()
        self.root.refresh_from_db()
        self.assertEqual(self.root.name, 'Nowa nazwa')

    def test_attachment_bytes_are_private_and_preserved(self):
        response = self.client.post(reverse('assets:attachment-upload', args=[self.asset.pk]),
            {'title': 'Dowód', 'file': SimpleUploadedFile('dowod.txt', b'evidence', content_type='text/plain')})
        self.assertEqual(response.status_code, 302)
        self.assertFalse(AssetAttachment.objects.exists())
        proposal = self.proposal()
        upload = proposal.proposal_files.get()
        url = reverse('assets:change-file', args=[proposal.pk, upload.pk])
        self.assertEqual(self.client.get(url).status_code, 200)
        self.client.force_login(self.user('outsider', 'user'))
        self.assertEqual(self.client.get(url).status_code, 404)
        self.approve()
        self.assertEqual(self.proposal().status, 'approved')
        self.assertTrue(AssetAttachment.objects.filter(asset=self.asset).exists())
        self.assertEqual(bytes(upload.data), b'evidence')

    def test_bulk_withdrawal_is_atomic_pending_command(self):
        self.author.profile.role = 'manager'
        self.author.profile.save()
        response = self.client.post(reverse('assets:api-bulk-withdraw'), data=json.dumps({
            'asset_ids': [self.asset.pk], 'method': 'liquidation', 'action_date': date.today().isoformat(),
            'request_id': str(uuid.uuid4()), 'notes': '', 'document_number': ''}), content_type='application/json')
        self.assertEqual(response.status_code, 202)
        self.asset.refresh_from_db()
        self.assertTrue(self.asset.is_active)
        self.approve()
        self.asset.refresh_from_db()
        self.assertFalse(self.asset.is_active)

    def test_inventory_exception_does_not_create_proposals(self):
        # A real, invalid inventory request must reach its own validation, not queue.
        response = self.client.post(reverse('inventory:session-apply-to-assets', args=[99999]))
        self.assertIn(response.status_code, (403, 404))
        self.assertFalse(AssetChangeRequest.objects.exists())

    def test_unknown_write_fails_closed(self):
        response = self.client.post(reverse('assets:catalog'))
        self.assertEqual(response.status_code, 403)
        self.assertFalse(AssetChangeRequest.objects.exists())

    def test_bulk_approval_reports_conflict_per_request(self):
        self.move()
        Asset.objects.filter(pk=self.asset.pk).update(name='Zmiana po zgłoszeniu')
        self.client.force_login(self.reviewer)
        response = self.client.post(reverse('assets:bulk-approve'), data=json.dumps({'ids': [self.proposal().pk]}), content_type='application/json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['approved_count'], 0)
        self.assertEqual(response.json()['failures'][0]['id'], self.proposal().pk)

    def test_create_form_checkbox(self):
        form = UserCreateForm({'username': 'new', 'email': 'new@example.test', 'role': 'user',
            'is_active': 'true', 'interface_mode': 'full', 'changes_require_approval': 'on'})
        self.assertTrue(form.is_valid(), form.errors)
        self.assertTrue(form.save().profile.changes_require_approval)

    def test_edit_form_initial_and_save(self):
        self.assertTrue(UserEditForm(instance=self.author).initial['changes_require_approval'])
        form = UserEditForm({'username': self.author.username, 'role': 'user', 'is_active': 'true', 'interface_mode': 'full'}, instance=self.author)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertFalse(form.save().profile.changes_require_approval)

    def test_admin_cannot_grant_self_autonomy(self):
        self.author.profile.role = 'admin'
        self.author.profile.save()
        self.client.post(reverse('accounts:user-edit', args=[self.author.pk]),
            {'username': self.author.username, 'role': 'admin', 'is_active': 'true', 'interface_mode': 'full'})
        self.author.profile.refresh_from_db()
        self.assertTrue(self.author.profile.changes_require_approval)

    def test_existing_pending_records_are_preserved(self):
        legacy = AssetChangeRequest.objects.create(requested_by=self.author, asset=self.asset,
            operation='update', payload={'current': {}, 'proposed': {}})
        self.move()
        self.assertEqual(AssetChangeRequest.objects.count(), 2)
        legacy.refresh_from_db()
        self.assertEqual(legacy.status, 'pending')

    def asset_data(self, **changes):
        data = dict(name='Nowa nazwa', barcode=self.asset.barcode, asset_type='fixed',
            location_fk=self.root.pk, current_quantity=1, status='active', technical_condition='good')
        data.update(changes)
        return data

    def test_asset_create_and_new_fields_are_deferred(self):
        self.client.post(reverse('assets:create'), self.asset_data(barcode='QUEUE-NEW',
            description='Opis', warranty_until='2028-01-01'))
        self.assertFalse(Asset.objects.filter(barcode='QUEUE-NEW').exists())
        self.approve()
        created = Asset.objects.get(barcode='QUEUE-NEW')
        self.assertEqual(created.description, 'Opis')
        self.assertEqual(created.warranty_until, date(2028, 1, 1))

    def test_asset_update_uses_full_form_and_detects_omitted_booleans(self):
        self.client.post(reverse('assets:update', args=[self.asset.pk]), self.asset_data(description='Propozycja'))
        self.asset.refresh_from_db()
        self.assertEqual(self.asset.name, 'Krzesło')
        self.approve()
        self.asset.refresh_from_db()
        self.assertEqual(self.asset.description, 'Propozycja')
        self.assertEqual(self.asset.name, 'Nowa nazwa')

    def test_invalid_asset_form_does_not_enqueue(self):
        self.client.post(reverse('assets:create'), {'name': ''})
        self.assertFalse(AssetChangeRequest.objects.exists())

    def test_group_operation_is_one_deferred_command(self):
        from .models import AssetCollection
        other = Asset.objects.create(name='Drugi', barcode='QUEUE-SECOND', location_fk=self.root)
        self.client.post(reverse('assets:group-create', args=[self.asset.pk]),
            {'name': 'Grupa', 'request_id': str(uuid.uuid4()), 'asset_ids': [other.pk]})
        self.assertFalse(AssetCollection.objects.exists())
        self.approve()
        self.assertEqual(self.proposal().status, 'approved')
        self.assertEqual(AssetCollection.objects.get().memberships.count(), 2)

    def import_file(self, rows):
        import openpyxl
        workbook = openpyxl.Workbook()
        sheet = workbook.active
        sheet.append(['Numer', 'Nazwa', 'Ilość', 'Wartość', 'Lokalizacja'])
        for row in rows:
            sheet.append(row)
        buffer = io.BytesIO()
        workbook.save(buffer)
        return SimpleUploadedFile('import.xlsx', buffer.getvalue(), content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')

    def test_import_is_deferred_and_keeps_source_file(self):
        asset_type = AssetTypeDictionary.objects.get(code='fixed')
        self.client.post(reverse('assets:import'), {'root_location': self.root.pk, 'asset_type': asset_type.pk,
            'import_file': self.import_file([['IMP-1', 'Importowany', 1, '', 'Sala']])})
        self.assertFalse(Asset.objects.filter(name='Importowany').exists())
        self.approve()
        self.assertEqual(self.proposal().status, 'approved')
        self.assertTrue(Asset.objects.filter(name='Importowany').exists())
        self.assertTrue(self.proposal().proposal_files.exists())

    def test_invalid_import_rolls_back_all_rows(self):
        asset_type = AssetTypeDictionary.objects.get(code='fixed')
        self.client.post(reverse('assets:import'), {'root_location': self.root.pk, 'asset_type': asset_type.pk,
            'import_file': self.import_file([['IMP-1', 'Poprawny', 1, '', 'Sala'], ['IMP-2', '', 1, '', 'Sala']])})
        self.approve()
        self.assertEqual(self.proposal().status, 'pending')
        self.assertFalse(Asset.objects.filter(inventory_number='IMP-1').exists())

    def test_ot_number_and_pdf_are_created_only_after_approval(self):
        from .models import AssetAttachment
        self.client.post(reverse('assets:ot-generate', args=[self.asset.pk]),
            {'document_number': '', 'expected_document_number': '', 'expected_commissioning_date': '',
             'date_of_action': '2026-11-27'})
        self.asset.refresh_from_db()
        self.assertEqual(self.asset.ot_document_number, '')
        self.assertFalse(AssetAttachment.objects.filter(document_type='ot').exists())
        self.approve()
        self.assertEqual(self.proposal().status, 'approved')
        self.assertTrue(AssetAttachment.objects.filter(document_type='ot').exists())

    def test_inventory_start_works_for_account_requiring_approval(self):
        self.asset.asset_type = 'fixed'
        self.asset.save()
        self.author.profile.role = 'manager'
        self.author.profile.save()
        from inventory.models import InventorySession
        response = self.client.post(reverse('inventory:session-start'),
            {'scope_mode': 'selected', 'root_locations': [self.root.pk], 'asset_types': ['fixed']})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(InventorySession.objects.exists())
        self.assertFalse(AssetChangeRequest.objects.exists())

    def test_revoked_reviewer_role_is_rechecked(self):
        self.move()
        self.reviewer.profile.role  # Populate the caller's cached profile.
        UserProfile.objects.filter(user=self.reviewer).update(role='user')
        with self.assertRaises(PermissionDenied):
            approve_command(self.proposal(), self.reviewer)
        self.assertEqual(self.proposal().status, 'pending')

    def test_failed_approval_rolls_back_database_and_new_files(self):
        from pathlib import Path
        from django.conf import settings
        self.client.post(reverse('assets:attachment-upload', args=[self.asset.pk]),
            {'title': 'Dowód', 'file': SimpleUploadedFile('rollback.txt', b'evidence', content_type='text/plain')})
        before = {path for path in Path(settings.MEDIA_ROOT).rglob('*') if path.is_file()}
        with patch('assets.models.AssetChangeRequest.save', side_effect=IntegrityError('synthetic failure')):
            self.approve()
        after = {path for path in Path(settings.MEDIA_ROOT).rglob('*') if path.is_file()}
        self.assertEqual(before, after)
        self.assertFalse(AssetAttachment.objects.exists())
        self.assertEqual(self.proposal().status, 'pending')


from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from django.db import close_old_connections
from django.test import TransactionTestCase, skipUnlessDBFeature


class QueueConcurrencyTests(TransactionTestCase):
    @skipUnlessDBFeature('has_select_for_update')
    def test_two_reviewers_apply_command_once(self):
        root = Location.objects.create(name='Concurrency root', code='QUEUE-CONCURRENT')
        author = User.objects.create_user(username='parallel-author')
        author.profile.role = 'manager'
        author.profile.changes_require_approval = True
        author.profile.save()
        asset = Asset.objects.create(name='Original', barcode='QUEUE-PARALLEL', location_fk=root)
        reviewers = []
        for index in range(2):
            user = User.objects.create_user(username=f'parallel-reviewer-{index}')
            user.profile.role = 'manager'
            user.profile.save()
            reviewers.append(user.pk)
        self.client.force_login(author)
        self.client.post(reverse('assets:api-bulk-move'), data=json.dumps({
            'asset_ids': [asset.pk], 'target_location_id': root.pk}), content_type='application/json')
        proposal_id = AssetChangeRequest.objects.get().pk
        barrier = Barrier(2)
        def apply(user_id):
            close_old_connections()
            try:
                reviewer = User.objects.get(pk=user_id)
                proposal = AssetChangeRequest.objects.get(pk=proposal_id)
                barrier.wait(timeout=10)
                try:
                    approve_command(proposal, reviewer)
                    return 'approved'
                except ValidationError:
                    return 'already decided'
            finally:
                close_old_connections()
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(apply, reviewers))
        self.assertCountEqual(results, ['approved', 'already decided'])
        self.assertEqual(AssetChangeRequest.objects.get().status, 'approved')
