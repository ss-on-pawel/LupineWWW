import copy
import uuid
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from users.models import User
from locations.models import Location
from inventory.services import start_inventory_session
from .change_queue import approve_command, proposal_rows
from .collections import create_collection, _rows
from .models import Asset, AssetChangeRequest, AssetCollectionEvent, AssetDepreciationPlan, AssetHistoryEntry
from .set_value_split import dissolve_set_with_values, value_split_state


class SetValueSplitTests(TestCase):
    def setUp(self):
        self.room = Location.objects.create(name='Dostępna', code='SPLIT-ROOM')
        self.other = Location.objects.create(name='Obca', code='SPLIT-OTHER')
        self.user = User.objects.create_user(username='split-user')
        self.user.profile.allowed_locations.add(self.room)
        self.assets = [Asset.objects.create(name=f'Wyposażenie {i}', barcode=f'SPLIT-{i}',
            inventory_number=f'OWN-{i}', asset_type='low_value', location_fk=self.room,
            purchase_value=Decimal('900.01') if i == 0 else None) for i in range(3)]
        self.collection = create_collection(operator=self.user, kind='set', name='Zestaw',
            parent_id=self.assets[0].pk, asset_ids=[a.pk for a in self.assets], request_id=uuid.uuid4())
        self.url = reverse('assets:set-value-split', args=[self.collection.pk])
        self.client.force_login(self.user)

    def values(self):
        return {str(a.pk): v for a, v in zip(self.assets, ('0.00', '600.00', '300.01'))}

    def data(self):
        self.collection.refresh_from_db()
        return dict(allocations=self.values(), action_date=timezone.localdate().isoformat(),
            reason='Podział na osobno użytkowane elementy', expected_state=value_split_state(
                self.collection, list(Asset.objects.filter(pk__in=[a.pk for a in self.assets]).order_by('pk')), _rows(self.collection)))

    def apply(self, data=None, **kwargs):
        return dissolve_set_with_values(operator=kwargs.pop('operator', self.user), collection_id=self.collection.pk,
            expected_version=kwargs.pop('expected_version', 1), request_id=kwargs.pop('request_id', uuid.uuid4()),
            data=data or self.data(), **kwargs)

    def preview(self, **changes):
        response = self.client.get(self.url)
        data = dict(step='preview', state_token=response.context['form'].initial['state_token'],
            action_date=timezone.localdate().isoformat(), reason='Podział uzgodniony')
        data.update({f'value_{pk}': v for pk, v in self.values().items()})
        data.update(changes)
        return self.client.post(self.url, data)

    def confirm(self, preview=None, **changes):
        preview = preview or self.preview()
        data = dict(step='confirm', confirmation=preview.context['confirmation'])
        data.update(changes)
        return self.client.post(self.url, data)

    def test_conservation_exact_cents_history_and_all_other_fields_preserved(self):
        Asset.objects.filter(pk=self.assets[1].pk).update(location='Historyczny opis lokalizacji')
        before = list(Asset.objects.order_by('pk').values())
        self.apply()
        after = list(Asset.objects.order_by('pk').values())
        self.assertEqual(sum(a['purchase_value'] for a in after), Decimal('900.01'))
        for old, new in zip(before, after):
            self.assertEqual({k: v for k, v in old.items() if k not in {'purchase_value', 'updated_at'}},
                             {k: v for k, v in new.items() if k not in {'purchase_value', 'updated_at'}})
        self.assertEqual(self.collection.memberships.filter(left_at__isnull=True).count(), 0)
        self.assertEqual(self.collection.memberships.count(), 3)
        event = self.collection.events.get(action='allocate_set')
        self.assertEqual(len(event.before), 3)
        self.assertEqual(event.after, [])
        self.assertEqual(event.payload['data']['reason'], 'Podział na osobno użytkowane elementy')
        self.assertEqual(AssetHistoryEntry.objects.filter(source_object_type='AssetCollectionEvent',
            source_object_id=event.pk, field_name='purchase_value').count(), 3)

    def test_parent_can_retain_part_of_value_without_being_deleted(self):
        data = self.data()
        data['allocations'] = {str(a.pk): v for a, v in zip(self.assets, ('100.00', '500.00', '300.01'))}
        self.apply(data)
        self.assets[0].refresh_from_db()
        self.assertEqual(self.assets[0].purchase_value, Decimal('100'))
        self.assertEqual(Asset.objects.count(), 3)

    def test_bad_amounts_and_wrong_member_ids_do_not_write(self):
        invalid = ['-0.01', '1.001', 'NaN', 'Infinity', '10000000000', 600.0, True]
        for value in invalid:
            data = self.data()
            data['allocations'][str(self.assets[1].pk)] = value
            with self.subTest(value=value), self.assertRaises(ValidationError):
                self.apply(data)
        for mutation in ('missing', 'extra', 'wrong_sum'):
            data = self.data()
            if mutation == 'missing':
                data['allocations'].pop(str(self.assets[1].pk))
            elif mutation == 'extra':
                data['allocations']['999999'] = '0'
            else:
                data['allocations'][str(self.assets[1].pk)] = '600.01'
            with self.subTest(mutation=mutation), self.assertRaises(ValidationError):
                self.apply(data)
        self.assertEqual(self.collection.memberships.filter(left_at__isnull=True).count(), 3)
        self.assertFalse(self.collection.events.filter(action='allocate_set').exists())

    def test_unknown_source_amount_is_not_assumed_zero(self):
        Asset.objects.filter(pk=self.assets[0].pk).update(purchase_value=None)
        with self.assertRaisesMessage(ValidationError, 'nieustalonej kwoty'):
            self.apply()

    def test_reason_and_date_required_future_date_blocked(self):
        for changes in (dict(reason=''), dict(action_date='bad'),
                        dict(action_date=(timezone.localdate()+timedelta(days=1)).isoformat())):
            data = dict(self.data(), **changes)
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                self.apply(data)

    def test_stale_card_even_with_same_amount_is_blocked(self):
        data = self.data()
        Asset.objects.filter(pk=self.assets[1].pk).update(name='Nowa nazwa')
        with self.assertRaisesMessage(ValidationError, 'Dane zestawu zmieniły się'):
            self.apply(data)
        with self.assertRaisesMessage(ValidationError, 'Skład zmienił się'):
            self.apply(expected_version=99)

    def test_inventory_and_depreciation_block_split_including_disabled_configured_plan(self):
        for fields in (dict(enabled=True), dict(enabled=False, method='linear')):
            plan = AssetDepreciationPlan.objects.create(asset=self.assets[0], **fields)
            with self.subTest(fields=fields), self.assertRaisesMessage(ValidationError, 'uzgodnienia finansowego'):
                self.apply()
            plan.delete()
        start_inventory_session(created_by=self.user, root_locations=[self.room], asset_types=['low_value'])
        with self.assertRaisesMessage(ValidationError, 'otwartej inwentaryzacji'):
            self.apply()

    def test_empty_disabled_plan_and_missing_component_are_preserved(self):
        plan = AssetDepreciationPlan.objects.create(asset=self.assets[0], enabled=False)
        before = dict(AssetDepreciationPlan.objects.values().get(pk=plan.pk))
        Asset.objects.filter(pk=self.assets[1].pk).update(current_quantity=0)
        self.apply()
        self.assertEqual(AssetDepreciationPlan.objects.values().get(pk=plan.pk), before)
        self.assets[1].refresh_from_db()
        self.assertEqual(self.assets[1].current_quantity, 0)

    def test_scope_and_archived_asset_block_split(self):
        data = self.data()
        Asset.objects.filter(pk=self.assets[0].pk).update(location_fk=self.other)
        with self.assertRaises(PermissionDenied):
            self.apply(data)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        Asset.objects.filter(pk=self.assets[0].pk).update(location_fk=self.room, is_active=False)
        with self.assertRaises(ValidationError):
            self.apply()

    def test_replay_does_not_redistribute_again_and_cannot_reuse_uuid(self):
        data, key = self.data(), uuid.uuid4()
        self.apply(data, request_id=key)
        before = list(Asset.objects.order_by('pk').values())
        self.apply(data, request_id=key)
        self.assertEqual(list(Asset.objects.order_by('pk').values()), before)
        self.assertEqual(self.collection.events.filter(action='allocate_set').count(), 1)
        altered = copy.deepcopy(data)
        altered['reason'] = 'Inny powód'
        with self.assertRaisesMessage(ValidationError, 'innych danych'):
            self.apply(altered, request_id=key)
        self.user.profile.allowed_locations.clear()
        with self.assertRaises(PermissionDenied):
            self.apply(data, request_id=key)

    def test_history_failure_rolls_back_money_memberships_and_event(self):
        before = list(Asset.objects.order_by('pk').values())
        with patch('assets.set_value_split.record_asset_history', side_effect=RuntimeError('synthetic failure')):
            with self.assertRaises(RuntimeError):
                self.apply()
        self.assertEqual(list(Asset.objects.order_by('pk').values()), before)
        self.assertEqual(self.collection.memberships.filter(left_at__isnull=True).count(), 3)
        self.assertFalse(self.collection.events.filter(action='allocate_set').exists())

    def test_preview_does_not_write_confirmation_uses_signed_values_and_is_idempotent(self):
        before = list(Asset.objects.order_by('pk').values())
        preview = self.preview()
        self.assertContains(preview, 'Sprawdź podział przed zapisem')
        self.assertContains(preview, '900,01 zł')
        self.assertEqual(list(Asset.objects.order_by('pk').values()), before)
        self.assertEqual(self.confirm(preview, **{f'value_{self.assets[0].pk}': '900.01'}).status_code, 302)
        self.assertEqual(self.confirm(preview).status_code, 302)
        self.assets[0].refresh_from_db()
        self.assertEqual(self.assets[0].purchase_value, Decimal('0'))

    def test_bad_sum_and_comma_input_and_stale_preview(self):
        response = self.preview(**{f'value_{self.assets[1].pk}': '600,01'})
        self.assertContains(response, 'Suma po podziale')
        self.assertIsNone(response.context['confirmation'])
        response = self.preview(**{f'value_{self.assets[1].pk}': '600,00'})
        self.assertIsNotNone(response.context['confirmation'])
        Asset.objects.filter(pk=self.assets[0].pk).update(purchase_value=Decimal('1000'))
        self.assertContains(self.confirm(response), 'Dane zestawu zmieniły się')

    def test_tampered_confirmation_or_different_actor_cannot_split(self):
        preview = self.preview()
        self.assertContains(self.confirm(preview, confirmation=preview.context['confirmation'] + 'x'), 'Podgląd jest nieprawidłowy')
        other = User.objects.create_superuser(username='other-split-user')
        self.client.force_login(other)
        self.assertContains(self.confirm(preview), 'Podgląd jest nieprawidłowy')
        self.assertFalse(self.collection.events.filter(action='allocate_set').exists())

    def test_queue_preview_is_readonly_and_confirmation_waits_for_reviewer(self):
        self.user.profile.changes_require_approval = True
        self.user.profile.save()
        preview = self.preview()
        self.assertFalse(AssetChangeRequest.objects.exists())
        self.assertContains(preview, 'Przekaż podział do zatwierdzenia')
        before = list(Asset.objects.order_by('pk').values())
        self.assertEqual(self.confirm(preview).status_code, 302)
        self.assertEqual(list(Asset.objects.order_by('pk').values()), before)
        proposal = AssetChangeRequest.objects.get(operation='command')
        self.assertTrue(any('SPLIT-1' in row['label'] for row in proposal_rows(proposal)))
        reviewer = User.objects.create_superuser(username='split-reviewer')
        approve_command(proposal, reviewer)
        self.assertEqual(self.collection.memberships.filter(left_at__isnull=True).count(), 0)
        proposal.refresh_from_db()
        self.assertEqual(proposal.status, 'approved')

    def test_queue_stale_data_blocks_approval_and_raw_confirm_is_rejected(self):
        self.user.profile.changes_require_approval = True
        self.user.profile.save()
        self.client.post(self.url, {'step': 'confirm', 'confirmation': 'bad'})
        self.assertFalse(AssetChangeRequest.objects.exists())
        self.confirm()
        proposal = AssetChangeRequest.objects.get(operation='command')
        Asset.objects.filter(pk=self.assets[1].pk).update(name='Zmieniona')
        reviewer = User.objects.create_superuser(username='split-stale-reviewer')
        with self.assertRaisesMessage(ValidationError, 'Dane zmieniły się'):
            approve_command(proposal, reviewer)
        self.assertEqual(self.collection.memberships.filter(left_at__isnull=True).count(), 3)
