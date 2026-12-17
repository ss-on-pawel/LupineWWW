import csv
import io
from datetime import date

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accounts.models import UserProfile
from locations.models import Location
from .models import Asset, AssetCollection, AssetCollectionMembership


@override_settings(LUPINE_PRESENTATION_MODE=True)
class CatalogTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.admin = User.objects.create_superuser('catalog-admin', password='test-only')
        cls.user = User.objects.create_user('catalog-user', password='test-only')
        cls.manager = User.objects.create_user('catalog-manager', password='test-only')
        UserProfile.objects.update_or_create(user=cls.manager, defaults={'role': 'manager'})
        cls.root = Location.objects.create(name='Oddział A', code='CAT-A')
        cls.child = Location.objects.create(name='Pokój', code='CAT-A1', parent=cls.root)
        cls.other = Location.objects.create(name='Oddział B', code='CAT-B')
        profile, _ = UserProfile.objects.get_or_create(user=cls.user)
        profile.allowed_locations.add(cls.root)
        cls.a = Asset.objects.create(name='Monitor', barcode='CAT-1', inventory_number='A-1', location_fk=cls.root, purchase_value='123.45', purchase_date=date(2026, 1, 2))
        cls.b = Asset.objects.create(name='Klawiatura', barcode='CAT-2', inventory_number='B-2', location_fk=cls.child)
        cls.secret = Asset.objects.create(name='Ukryty', barcode='CAT-3', inventory_number='SECRET', location_fk=cls.other)
        cls.archived = Asset.objects.create(name='Archiwalny', barcode='CAT-4', location_fk=cls.root, is_active=False)
        Asset.objects.filter(pk=cls.archived.pk).update(is_active=False, status='liquidated')

    def setUp(self):
        self.client.force_login(self.admin)
        self.url = reverse('assets:catalog-api')

    def api(self, **params):
        return self.client.get(self.url, params)

    def collection(self, parent=None, member=None):
        parent = parent or self.a
        member = member or self.b
        group = AssetCollection.objects.create(kind='set', name='Test', created_by=self.admin)
        AssetCollectionMembership.objects.create(collection=group, asset=parent, role='parent', joined_by=self.admin)
        AssetCollectionMembership.objects.create(collection=group, asset=member, role='member', joined_by=self.admin)
        return group

    def test_only_requested_columns_are_selected_and_sent(self):
        with CaptureQueriesContext(connection) as captured:
            response = self.api(fields='name,barcode')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(response.json()['results'][0]['cells']), {'name', 'barcode'})
        asset_sql = [q['sql'] for q in captured if 'FROM "assets_asset"' in q['sql']]
        self.assertTrue(asset_sql)
        self.assertFalse(any('purchase_value' in sql or 'rejected_update_comment' in sql or 'assets_assetservicealert' in sql for sql in asset_sql))

    def test_all_locations_scoped_to_assigned_subtree(self):
        self.client.force_login(self.user)
        ids = {row['id'] for row in self.api().json()['results']}
        self.assertEqual(ids, {self.a.pk, self.b.pk})
        self.assertEqual(self.api(location=self.secret.location).json()['pagination']['total_items'], 0)

    def test_manager_has_all_locations(self):
        self.client.force_login(self.manager)
        self.assertEqual(self.api().json()['pagination']['total_items'], 3)

    def test_no_assignments_means_no_data(self):
        self.user.profile.allowed_locations.clear()
        self.client.force_login(self.user)
        self.assertEqual(self.api().json()['results'], [])

    def test_anonymous_redirected(self):
        self.client.logout()
        self.assertEqual(self.api().status_code, 302)

    def test_filter_and_sort_on_unselected_field(self):
        response = self.api(fields='name', ordering='purchase_date', **{'filter__purchase_value__gt': '100'})
        self.assertEqual([r['id'] for r in response.json()['results']], [self.a.pk])
        self.assertEqual(response.json()['results'][0]['cells'], {'name': 'Monitor'})

    def test_strict_fields_and_filter_validation(self):
        for params in [{'fields': 'name,description'}, {'fields': 'responsible_person__password'}, {'ordering': 'description'}, {'filter__name__bogus': 'x'}, {'page': 'bad'}, {'fields': ''}]:
            with self.subTest(params=params):
                self.assertEqual(self.api(**params).status_code, 400)

    def test_cap_and_empty_page(self):
        data = self.api(page_size=100000, page=100000).json()
        self.assertEqual(data['pagination']['page_size'], 200)
        self.assertEqual(data['pagination']['page'], 1)
        self.assertEqual(self.api(search='nothing-matches').json()['pagination']['total_items'], 0)

    def test_archive_respects_lite(self):
        self.assertEqual(self.api(asset_scope='archive').json()['results'][0]['id'], self.archived.pk)
        session = self.client.session
        session['lupine_ui_mode'] = 'lite'
        session.save()
        self.assertEqual(self.api(asset_scope='archive').status_code, 403)
        self.assertEqual(self.api().status_code, 200)
        self.assertEqual(self.client.get(reverse('assets:catalog')).status_code, 200)

    def test_hierarchy_keeps_matched_child_parent_context(self):
        self.collection()
        data = self.api(hierarchy=1, search='Klawiatura', fields='name,inventory_number').json()
        self.assertEqual([r['id'] for r in data['results']], [self.a.pk])
        self.assertTrue(data['results'][0]['context_only'])
        self.assertTrue(data['results'][0]['has_children'])
        child = self.api(child_of=self.a.pk, search='Klawiatura', fields='inventory_number').json()['results'][0]
        self.assertEqual(child['cells']['inventory_number'], 'A-1')

    def test_hidden_parent_never_leaks_number_or_name(self):
        self.collection(parent=self.secret, member=self.b)
        self.client.force_login(self.user)
        data = self.api(hierarchy=1, search='Klawiatura', fields='name,inventory_number').json()
        self.assertEqual(data['results'][0]['cells']['inventory_number'], '—')
        self.assertNotIn('SECRET', str(data))
        self.assertEqual(self.api(child_of=self.secret.pk).status_code, 404)
        self.assertEqual(self.api(search='SECRET').json()['results'], [])

    def test_parent_number_search_includes_parts_flat(self):
        self.collection()
        ids = {r['id'] for r in self.api(search='A-1').json()['results']}
        self.assertEqual(ids, {self.a.pk, self.b.pk})

    def test_signed_cursor_no_duplicates_and_bound_to_filter(self):
        first = self.api(page_size=1).json()
        cursor = first['pagination']['next_cursor']
        second = self.api(page_size=1, page=2, cursor=cursor).json()
        self.assertNotEqual(first['results'][0]['id'], second['results'][0]['id'])
        offset = self.api(page_size=1, page=2).json()
        self.assertEqual(second['results'], offset['results'])
        self.assertEqual(self.api(page_size=1, page=2, cursor=cursor, search='x').status_code, 400)
        self.assertEqual(self.api(page_size=1, page=2, cursor=cursor+'bad').status_code, 400)

    def test_cursor_rechecks_permissions(self):
        self.client.force_login(self.user)
        first = self.api(page_size=1).json()
        cursor = first['pagination']['next_cursor']
        self.user.profile.allowed_locations.clear()
        # The changed empty scope clamps the page, invalidating this cursor.
        response = self.api(page_size=1, page=2, cursor=cursor)
        self.assertIn(response.status_code, [200, 400])
        if response.status_code == 200:
            self.assertEqual(response.json()['results'], [])

    def test_csv_has_requested_columns_scoped_and_formula_safe(self):
        Asset.objects.filter(pk=self.a.pk).update(name='=1+1')
        self.client.force_login(self.user)
        response = self.client.get(reverse('assets:catalog-export'), {'fields': 'name,barcode'})
        text = b''.join(response.streaming_content).decode('utf-8-sig')
        rows = list(csv.reader(io.StringIO(text), delimiter=';'))
        self.assertEqual(rows[0], ['Nazwa', 'Kod'])
        self.assertTrue(any(row[0] == "'=1+1" for row in rows[1:]))
        self.assertNotIn('CAT-3', text)

    def test_screen_contains_scope_switch_and_only_safe_location_options(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse('assets:catalog'))
        self.assertContains(response, 'Lokalizacje')
        self.assertNotContains(response, 'Oddział B')

    def test_query_count_is_bounded(self):
        with CaptureQueriesContext(connection) as small:
            self.api(page_size=1)
        with CaptureQueriesContext(connection) as large:
            self.api(page_size=100)
        self.assertEqual(len(small), len(large))

    def test_every_optional_column_is_a_valid_projection_and_order(self):
        from .catalog import COLUMNS
        response = self.api(fields=','.join(COLUMNS))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(response.json()['results'][0]['cells']), set(COLUMNS))
        for key in COLUMNS:
            with self.subTest(key=key):
                self.assertEqual(self.api(fields='name', ordering=key).status_code, 200)

    def test_repeated_filter_conditions_are_combined(self):
        response = self.client.get(self.url + '?fields=name&filter__name__contains=Mon&filter__name__contains=tor')
        self.assertEqual([r['id'] for r in response.json()['results']], [self.a.pk])
        response = self.client.get(self.url + '?fields=name&filter__name__contains=Mon&filter__name__contains=xyz')
        self.assertEqual(response.json()['results'], [])

    def test_every_cursor_order_matches_offset_and_no_duplicate_rows(self):
        for ordering in ['updated_at', '-updated_at', 'id', '-id']:
            with self.subTest(ordering=ordering):
                first = self.api(fields='name', page_size=1, ordering=ordering).json()
                cursor = first['pagination']['next_cursor']
                actual = self.api(fields='name', page_size=1, page=2, ordering=ordering, cursor=cursor)
                expected = self.api(fields='name', page_size=1, page=2, ordering=ordering)
                self.assertEqual(actual.status_code, 200)
                self.assertEqual(actual.json()['results'], expected.json()['results'])
