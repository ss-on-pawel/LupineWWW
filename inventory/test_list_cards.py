import uuid
from datetime import timedelta

from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from assets.collections import create_collection
from assets.models import Asset, AssetTypeDictionary
from locations.models import Location
from users.models import User
from .list_summary import session_list_summaries
from .models import InventoryObservedItem, InventorySession, InventorySessionManualConfirmation, InventorySessionManualQuantity
from .services import import_inventory_scan_text, start_inventory_session
from .sql_analysis import SUMMARY_KEYS, inventory_summaries, inventory_summary
from .views import _build_inventory_session_analysis


@override_settings(LUPINE_EDITION='enterprise', LUPINE_PRESENTATION_MODE=False)
class InventoryListCardTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_superuser('list-cards-admin')
        cls.admin.profile.interface_mode = 'enterprise'
        cls.admin.profile.save()
        cls.user = User.objects.create_user('list-cards-lite')
        cls.user.profile.interface_mode = 'lite'
        cls.user.profile.save()
        cls.root = Location.objects.create(name='Filia Alfa')
        cls.room = Location.objects.create(name='Pokój dostępny',parent=cls.root)
        cls.hidden_room = Location.objects.create(name='Pokój ukryty',parent=cls.root)
        cls.empty = Location.objects.create(name='Filia pusta')
        cls.user.profile.allowed_locations.add(cls.room)
        AssetTypeDictionary.objects.update_or_create(code='quantity',defaults={'name':'Ilościowy','is_quantity_based':True})
        cls.a = Asset.objects.create(name='Jawny A',barcode='LIST-A',asset_type='fixed',location_fk=cls.room)
        cls.b = Asset.objects.create(name='Jawny B',barcode='LIST-B',asset_type='fixed',location_fk=cls.room)
        cls.q = Asset.objects.create(name='Ilościowy',barcode='LIST-Q',asset_type='quantity',current_quantity=5,location_fk=cls.room)
        cls.h = Asset.objects.create(name='Ukryty',barcode='LIST-H',asset_type='fixed',location_fk=cls.hidden_room)

    def setUp(self):
        self.client.force_login(self.admin)
        self.url = reverse('inventory:session-list')

    def start(self, root=None):
        return start_inventory_session(created_by=self.admin,root_locations=[root or self.root],asset_types=['fixed','quantity'])

    def fill(self, session):
        import_inventory_scan_text('\n'.join([session.number,self.room.code,self.a.barcode,self.q.barcode,self.q.barcode,'UNRECOGNIZED']),uploaded_by=self.admin)
        InventorySessionManualConfirmation.objects.create(session=session,asset=self.b,confirmed_by=self.admin)
        InventorySessionManualQuantity.objects.create(session=session,asset=self.q,quantity=1)
        import_inventory_scan_text('\n'.join([session.number,self.hidden_room.code,self.h.barcode]),uploaded_by=self.admin)

    def test_tiles_default_table_switch_and_status_filters(self):
        active, closed, applied = self.start(), self.start(), self.start()
        closed.status = 'closed'; closed.closed_at = timezone.now(); closed.save()
        applied.status = 'closed'; applied.applied_to_assets_at = timezone.now(); applied.save()
        response = self.client.get(self.url)
        self.assertEqual(response.context['layout'],'tiles')
        self.assertContains(response,'inventory-session-grid')
        self.assertContains(response,'W toku')
        self.assertContains(response,'Wyniki naniesione')
        self.assertContains(response,'Wyniki jeszcze nienaniesione')
        for status, expected in [('active',active),('closed',closed),('applied',applied)]:
            response = self.client.get(self.url,{'layout':'table','status':status,'q':expected.number})
            self.assertEqual([s.pk for s in response.context['sessions']],[expected.pk])
            self.assertContains(response,'inventory-session-table')
            self.assertIn('layout=tiles',response.context['tiles_url'])
            self.assertIn('status='+status,response.context['tiles_url'])
            self.assertIn('q='+expected.number,response.context['tiles_url'])

    def test_progress_is_coverage_not_completion_and_empty_is_not_100_percent(self):
        session = self.start()
        self.fill(session)
        row = self.client.get(self.url).context['sessions'][0]
        self.assertEqual(row.progress_percent,100)
        self.assertEqual(row.progress['matching_count'],3)
        self.assertEqual(row.process_label,'W toku')
        self.assertIsNotNone(row.last_result_at)
        self.start(self.empty)
        row = self.client.get(self.url).context['sessions'][0]
        self.assertIsNone(row.progress_percent)
        self.assertEqual(row.progress['snapshot_total'],0)
        self.assertIsNone(row.last_result_at)

    def test_card_summary_matches_details_and_does_not_mix_sessions(self):
        first, second = self.start(), self.start()
        self.fill(first)
        import_inventory_scan_text('\n'.join([second.number,self.room.code,self.q.barcode]),uploaded_by=self.admin)
        for user in [self.admin,self.user]:
            summaries, _, _ = session_list_summaries([first,second],user)
            for session in [first,second]:
                analysis = _build_inventory_session_analysis(session,user=user)
                for key in SUMMARY_KEYS:
                    self.assertEqual(summaries[session.pk][key],analysis.get(key,0),(session.pk,user.pk,key))
            self.assertNotEqual(summaries[first.pk]['read_count'],summaries[second.pk]['read_count'])

    def test_lite_scope_counts_and_last_result_do_not_include_hidden_room(self):
        session = self.start()
        self.fill(session)
        hidden_time = timezone.now()+timedelta(days=3)
        InventoryObservedItem.objects.filter(session=session,asset=self.h).update(last_seen_at=hidden_time)
        self.client.force_login(self.user)
        for layout in ['tiles','table']:
            response = self.client.get(self.url,{'layout':layout})
            row = response.context['sessions'][0]
            self.assertEqual(row.progress['snapshot_total'],3)
            self.assertEqual(row.progress['matching_count'],2)
            self.assertEqual(row.progress['unknown_code_count'],1)
            self.assertLess(row.last_result_at,hidden_time)
            self.assertTrue(row.partial_scope)
            self.assertContains(response,'Twój zakres')
            self.assertNotContains(response,self.hidden_room.name)
        self.user.profile.allowed_locations.clear()
        self.assertFalse(self.client.get(self.url).context['sessions'].exists())

    def test_set_accounting_parent_does_not_inflate_positions(self):
        parts = [Asset.objects.create(name=f'Element {i}',barcode=f'CARD-SET-{i}',asset_type='fixed',location_fk=self.room) for i in range(3)]
        create_collection(operator=self.admin,kind='set',name='Zestaw',parent_id=parts[0].pk,asset_ids=[a.pk for a in parts],request_id=uuid.uuid4())
        session = self.start()
        import_inventory_scan_text('\n'.join([session.number,self.room.code,parts[0].barcode,parts[1].barcode]),uploaded_by=self.admin)
        summaries, _, _ = session_list_summaries([session],self.admin)
        analysis = _build_inventory_session_analysis(session,user=self.admin)
        for key in SUMMARY_KEYS:
            self.assertEqual(summaries[session.pk][key],analysis.get(key,0),key)
        self.assertEqual(summaries[session.pk]['snapshot_total'],6)

    def test_pagination_and_batch_query_count(self):
        sessions = [self.start() for _ in range(26)]
        with CaptureQueriesContext(connection) as small:
            session_list_summaries(sessions[:1],self.admin)
        with CaptureQueriesContext(connection) as large:
            session_list_summaries(sessions[:24],self.admin)
        self.assertLessEqual(len(large),len(small)+1)
        response = self.client.get(self.url)
        self.assertEqual(len(response.context['sessions']),24)
        response = self.client.get(self.url,{'layout':'table','page':2})
        self.assertEqual(len(response.context['sessions']),2)
        self.assertIn('layout=table',response.context['previous_url'])

    def test_empty_snapshot_still_reports_visible_unknown_codes(self):
        session = self.start(self.empty)
        import_inventory_scan_text('\n'.join([session.number,self.empty.code,'EMPTY-UNKNOWN']),uploaded_by=self.admin)
        summary, _, _ = session_list_summaries([session],self.admin)
        self.assertEqual(summary[session.pk]['snapshot_total'],0)
        self.assertEqual(summary[session.pk]['unknown_code_count'],1)

    def test_postgresql_single_summary_api_keeps_batch_results(self):
        if connection.vendor != 'postgresql':
            self.skipTest('PostgreSQL aggregate implementation')
        first, second = self.start(), self.start()
        self.fill(first)
        with self.assertNumQueries(1):
            result = inventory_summaries([first,second],self.admin)
        self.assertEqual(inventory_summary(first,self.admin),result[first.pk])
