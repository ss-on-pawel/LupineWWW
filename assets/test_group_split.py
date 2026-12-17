import uuid
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from users.models import User
from locations.models import Location
from .models import Asset, AssetCollection, AssetDepreciationPlan, ScanCode
from .group_split import create_split_group


class GroupSplitTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser(username='split-admin', password='test')
        self.room = Location.objects.create(name='Room', code='SPLIT-ROOM')
        self.asset = Asset.objects.create(name='Krzesło', barcode='000123',
            inventory_number='LD-024983', record_quantity=3, current_quantity=3,
            purchase_value=Decimal('100.00'), location_fk=self.room,
            manufacturer='Firma', serial_number='SER', description='Opis', asset_type='fixed')

    def split(self, **kwargs):
        return create_split_group(operator=self.user, name='Krzesła',
            asset_ids=[self.asset.pk], request_id=kwargs.get('key', uuid.uuid4()))

    def test_split_preserves_sum_parameters_and_source_identity_and_replay(self):
        self.asset.ot_document_number = 'OT/001/2026'
        self.asset.save()
        key = uuid.uuid4()
        group = self.split(key=key)
        self.assertEqual(self.split(key=key).pk, group.pk)
        pieces = list(Asset.objects.order_by('barcode'))
        self.assertEqual([a.barcode for a in pieces], ['000123/1', '000123/2', '000123/3'])
        self.assertEqual([a.purchase_value for a in pieces], [Decimal('33.34'), Decimal('33.33'), Decimal('33.33')])
        self.assertIn(self.asset.pk, [a.pk for a in pieces])
        for piece in pieces:
            self.assertEqual(piece.inventory_number, self.asset.inventory_number)
            self.assertEqual((piece.current_quantity, piece.record_quantity), (1, 1))
            for field in ['name', 'manufacturer', 'serial_number', 'description', 'location_fk_id', 'ot_document_number']:
                self.assertEqual(getattr(piece, field), getattr(self.asset, field))
            self.assertTrue(ScanCode.objects.filter(code=piece.barcode, asset_id=piece.pk).exists())
        self.assertEqual(group.memberships.count(), 3)

    def test_suffix_collision_skipped_and_null_value_preserved(self):
        Location.objects.create(name='Reserved', code='000123/4')
        self.asset.purchase_value = None
        self.asset.save()
        self.split()
        self.assertEqual(set(Asset.objects.values_list('barcode', flat=True)), {'000123/5', '000123/6', '000123/7'})
        self.assertFalse(Asset.objects.exclude(purchase_value=None).exists())

    def test_plan_blocks_all_writes(self):
        AssetDepreciationPlan.objects.create(asset=self.asset, enabled=False)
        with self.assertRaises(ValidationError):
            self.split()
        self.assertEqual(Asset.objects.count(), 1)
        self.assertFalse(AssetCollection.objects.exists())

    def test_current_quantity_drives_split_and_original_record_quantity_is_audited(self):
        self.asset.record_quantity = 5
        self.asset.current_quantity = 4
        self.asset.purchase_value = Decimal('26179.00')
        self.asset.save()
        group = self.split()
        pieces = Asset.objects.filter(collection_memberships__collection=group)
        self.assertEqual(pieces.count(), 4)
        self.assertEqual(set(pieces.values_list('purchase_value', flat=True)), {Decimal('6544.75')})
        event = group.events.get()
        self.assertEqual(event.payload['split_sources'][0]['record_quantity'], 5)
        self.assertEqual(event.payload['split_sources'][0]['quantity'], 4)
        self.assertFalse(Asset.objects.filter(barcode='000123').exists())
        self.assertEqual(Asset.objects.filter(inventory_number='LD-024983').count(), 4)

    def test_preview_and_result_list_show_four_suffixed_cards(self):
        Asset.objects.create(name='Unrelated',barcode='UNRELATED',location_fk=self.room)
        self.asset.current_quantity = 4
        self.asset.record_quantity = 5
        self.asset.purchase_value = Decimal('26179')
        self.asset.save()
        self.client.force_login(self.user)
        url = reverse('assets:group-create',args=[self.asset.pk])
        preview = self.client.get(url)
        self.assertContains(preview, '000123/4')
        self.assertEqual(len(preview.context['split_preview']), 4)
        self.assertEqual({row['value'] for row in preview.context['split_preview']}, {Decimal('6544.75')})
        response = self.client.post(url,dict(name='Krzesła',request_id=str(uuid.uuid4())))
        self.assertEqual(response.url, reverse('assets:list')+'?search=LD-024983')
        rows = self.client.get(reverse('assets:api-list'),dict(search='LD-024983',hierarchy=1)).json()['results']
        self.assertEqual(len(rows),4)
        self.assertEqual({row['barcode'] for row in rows}, {f'000123/{i}' for i in range(1,5)})
        self.assertEqual({row['collection']['kind'] for row in rows},{'group'})

    def test_blank_inventory_number_uses_barcode_as_base(self):
        self.asset.inventory_number = ''
        self.asset.save()
        self.split()
        self.assertEqual(set(Asset.objects.values_list('barcode',flat=True)),{f'000123/{i}' for i in range(1,4)})

    def test_legacy_plus_url_redirects_quantity_card_to_group_form(self):
        self.client.force_login(self.user)
        self.assertRedirects(self.client.get(reverse('assets:set-component-create',args=[self.asset.pk])),
            reverse('assets:group-create',args=[self.asset.pk]))

    def test_form_splits_and_retry_does_not_duplicate(self):
        self.client.force_login(self.user)
        url = reverse('assets:group-create', args=[self.asset.pk])
        self.assertContains(self.client.get(url), 'zachowaniem sumy')
        data = dict(name='Krzesła', request_id=str(uuid.uuid4()))
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.assertEqual(Asset.objects.count(), 3)

    def test_open_inventory_blocks_split_and_keeps_snapshot_unchanged(self):
        from inventory.services import start_inventory_session
        session = start_inventory_session(created_by=self.user, root_locations=[self.room], asset_types=['fixed'])
        before = list(session.snapshot_items.values())
        with self.assertRaises(ValidationError):
            self.split()
        self.assertEqual(list(session.snapshot_items.values()), before)
        self.assertEqual(Asset.objects.count(), 1)

    def test_later_invalid_source_rolls_back_earlier_split(self):
        bad = Asset.objects.create(name='Bad', barcode='X' * 120,
            record_quantity=2, current_quantity=2)
        with self.assertRaises(ValidationError):
            create_split_group(operator=self.user, name='Rollback',
                asset_ids=[self.asset.pk, bad.pk], request_id=uuid.uuid4())
        self.asset.refresh_from_db()
        self.assertEqual(self.asset.barcode, '000123')
        self.assertEqual(self.asset.current_quantity, 3)
        self.assertEqual(Asset.objects.count(), 2)
        self.assertFalse(AssetCollection.objects.exists())
