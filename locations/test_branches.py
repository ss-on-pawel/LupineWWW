from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from assets.models import Asset, AssetCollection, AssetCollectionMembership
from inventory.models import InventorySession
from .models import BranchProfile, BranchRevision, Location


@override_settings(LUPINE_EDITION='enterprise', LUPINE_PRESENTATION_MODE=True)
class BranchTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.admin = User.objects.create_superuser('branch-admin', password='test-only')
        cls.user = User.objects.create_user('branch-room-user', password='test-only')
        cls.manager = User.objects.create_user('branch-manager', password='test-only')
        cls.manager.profile.role = 'manager'
        cls.manager.profile.save()
        for user in (cls.admin, cls.user, cls.manager):
            user.profile.interface_mode = 'enterprise'
            user.profile.save(update_fields=['interface_mode'])
        cls.root = Location.objects.create(name='Filia Alfa', code='BR-A')
        cls.room = Location.objects.create(name='Pokój jawny', code='BR-A1', parent=cls.root)
        cls.room2 = Location.objects.create(name='Pokój obcy', code='BR-A2', parent=cls.root)
        cls.other = Location.objects.create(name='Filia Sekretna', code='BR-B')
        cls.empty = Location.objects.create(name='Filia Pusta', code='BR-E')
        cls.a = BranchProfile.objects.create(location=cls.root, contact='PRYWATNY-KONTAKT', country_code='PL', city='Warszawa')
        cls.b = BranchProfile.objects.create(location=cls.other)
        cls.e = BranchProfile.objects.create(location=cls.empty)
        cls.user.profile.allowed_locations.add(cls.room)
        cls.at_root = Asset.objects.create(name='Korzeń', barcode='BR-1', location_fk=cls.root)
        cls.at_room = Asset.objects.create(name='Widoczny', barcode='BR-2', location_fk=cls.room)
        cls.at_room2 = Asset.objects.create(name='Obcy pokój', barcode='BR-3', location_fk=cls.room2)
        cls.secret = Asset.objects.create(name='TAJNY-SRODEK', barcode='BR-4', inventory_number='TAJNY-NUMER', location_fk=cls.other)

    def setUp(self):
        self.client.force_login(self.admin)

    def url(self, name, branch=None):
        return reverse('branches:' + name, args=[(branch or self.a).pk])

    def test_list_tiles_table_filters_and_empty(self):
        self.assertContains(self.client.get(reverse('branches:list')), 'Filia Pusta')
        self.assertContains(self.client.get(reverse('branches:list'), {'layout': 'table'}), 'branch-table')
        response = self.client.get(reverse('branches:list'), {'q': 'Filia Alfa'})
        self.assertContains(response, 'Filia Alfa')
        self.assertNotContains(response, 'Filia Sekretna')
        self.assertEqual(self.client.get(self.url('catalog-api', self.e)).json()['results'], [])

    def test_locations_branch_tools_follow_visible_scope(self):
        response = self.client.get(reverse('locations:list'))
        self.assertTrue(response.context['show_branches'])
        self.assertContains(response, 'Utwórz filię')
        self.client.force_login(self.user)
        response = self.client.get(reverse('locations:list'))
        self.assertFalse(response.context['show_branches'])
        self.assertNotContains(response, 'Utwórz filię')
        self.client.force_login(self.admin)
        BranchProfile.objects.exclude(pk=self.a.pk).delete()
        response = self.client.get(reverse('locations:list'))
        self.assertFalse(response.context['show_branches'])
        self.assertContains(response, 'Utwórz filię')

    @override_settings(LUPINE_EDITION='standard')
    def test_locations_standard_has_no_branch_tools(self):
        response = self.client.get(reverse('locations:list'))
        self.assertFalse(response.context['show_branches'])
        self.assertNotContains(response, 'Utwórz filię')

    def test_catalog_root_and_descendants_never_other_branch(self):
        data = self.client.get(self.url('catalog-api')).json()
        self.assertEqual({r['id'] for r in data['results']}, {self.at_root.pk, self.at_room.pk, self.at_room2.pk})
        self.assertEqual(self.client.get(self.url('catalog-api'), {'location': self.secret.location}).json()['results'], [])
        # Query string cannot override the path's hard scope.
        self.assertNotIn('TAJNY', str(self.client.get(self.url('catalog-api'), {'branch': self.b.pk}).json()))

    def test_partial_scope_counts_metadata_options_and_export(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse('branches:list'))
        self.assertContains(response, 'Filia Alfa')
        self.assertNotContains(response, 'Filia Sekretna')
        row = response.context['page'].object_list[0]
        self.assertEqual((row['asset_count'], row['location_count']), (1, 1))
        self.assertEqual(self.client.get(self.url('catalog-api')).json()['results'][0]['id'], self.at_room.pk)
        self.assertNotContains(self.client.get(self.url('catalog')), 'Pokój obcy')
        self.assertNotContains(self.client.get(self.url('info'), follow=True), 'PRYWATNY-KONTAKT')
        text = b''.join(self.client.get(self.url('catalog-export')).streaming_content).decode()
        self.assertIn('Widoczny', text)
        self.assertNotIn('Obcy pokój', text)
        self.assertNotIn('TAJNY', text)

    def test_no_assignments_and_foreign_id(self):
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(self.url('info', self.b)).status_code, 404)
        self.assertEqual(self.client.get(self.url('catalog-api', self.b)).status_code, 404)
        self.user.profile.allowed_locations.clear()
        self.assertEqual(self.client.get(reverse('branches:list')).context['page'].paginator.count, 0)
        self.assertEqual(self.client.get(self.url('catalog')).status_code, 404)

    def test_downgrade_and_lite_mode_block_all_endpoints_preserve_profiles(self):
        for edition in ['full', 'standard', 'lite']:
            with self.subTest(edition=edition), override_settings(LUPINE_EDITION=edition):
                for name in ['catalog', 'catalog-api', 'catalog-export', 'info', 'locations', 'edit']:
                    self.assertEqual(self.client.get(self.url(name)).status_code, 403)
                self.assertEqual(self.client.get(reverse('branches:list')).status_code, 403)
        session = self.client.session
        session['lupine_ui_mode'] = 'lite'
        session.save()
        self.assertEqual(self.client.get(self.url('catalog-api')).status_code, 403)
        self.assertEqual(BranchProfile.objects.count(), 3)

    def test_cross_branch_set_does_not_leak_number_context_or_search(self):
        group = AssetCollection.objects.create(kind='set', name='Zestaw', created_by=self.admin)
        AssetCollectionMembership.objects.create(collection=group, asset=self.secret, role='parent', joined_by=self.admin)
        AssetCollectionMembership.objects.create(collection=group, asset=self.at_room, role='member', joined_by=self.admin)
        data = self.client.get(self.url('catalog-api'), {'fields': 'name,inventory_number', 'hierarchy': '1'}).json()
        self.assertNotIn('TAJNY', str(data))
        row = next(r for r in data['results'] if r['id'] == self.at_room.pk)
        self.assertEqual(row['cells']['inventory_number'], '—')
        self.assertEqual(self.client.get(self.url('catalog-api'), {'search': 'TAJNY-NUMER'}).json()['results'], [])
        self.assertEqual(self.client.get(self.url('catalog-api'), {'child_of': self.secret.pk}).status_code, 404)

    def test_cursor_cannot_cross_branch_and_permissions_rechecked(self):
        first = self.client.get(self.url('catalog-api'), {'page_size': 1}).json()
        token = first['pagination']['next_cursor']
        response = self.client.get(self.url('catalog-api', self.b), {'page_size': 1, 'page': 2, 'cursor': token})
        self.assertEqual(response.status_code, 400)
        self.client.force_login(self.user)
        self.user.profile.allowed_locations.clear()
        self.assertEqual(self.client.get(self.url('catalog-api'), {'cursor': token}).status_code, 404)

    def test_old_profile_links_redirect_without_editing_metadata(self):
        before = list(Asset.objects.values_list('pk', 'barcode', 'location_fk_id', 'name'))
        response = self.client.get(self.url('edit'))
        self.assertRedirects(response, reverse('locations:update', args=[self.root.pk]))
        self.assertRedirects(self.client.get(self.url('info')), self.url('locations'))
        self.assertEqual(self.client.post(self.url('edit'), {'city': 'Zmiana'}).status_code, 405)
        self.a.refresh_from_db()
        self.assertEqual(self.a.city, 'Warszawa')
        self.assertEqual(list(Asset.objects.values_list('pk', 'barcode', 'location_fk_id', 'name')), before)
        self.assertNotContains(self.client.get(reverse('branches:list')), 'Warszawa')
        self.assertNotContains(self.client.get(self.url('catalog')), 'Informacje</a>')
        self.client.force_login(self.manager)
        self.assertEqual(self.client.get(self.url('edit')).status_code, 403)

    def test_location_tree_marks_branch_but_not_regular_location(self):
        response = self.client.get(reverse('locations:list'))
        rows = {row.pk: row for row in response.context['locations']}
        self.assertEqual(rows[self.root.pk].branch_id, self.a.pk)
        self.assertIsNone(rows[self.room.pk].branch_id)
        self.assertContains(response, 'locations-branch-badge')
        self.assertContains(response, 'data-branch-create')
        self.assertContains(response, 'branch-create-dialog')

    def test_real_process_status_not_fake_lock_or_live_scanning(self):
        spis = InventorySession.objects.create(number='BR-SPIS', created_by=self.admin)
        spis.scope_root_locations.add(self.room)
        response = self.client.get(reverse('branches:list'))
        self.assertContains(response, 'Spis częściowy')
        self.assertNotContains(response, 'Blokada zmian')
        self.assertNotContains(response, 'Skanowanie aktywne')
        spis.scope_root_locations.add(self.root)
        self.assertContains(self.client.get(self.url('catalog')), 'Inwentaryzacja w toku')
        spis.status = 'closed'
        spis.save()
        self.assertContains(self.client.get(self.url('info'), follow=True), 'Bez aktywnego spisu')

    def test_query_count_does_not_grow_per_branch(self):
        with CaptureQueriesContext(connection) as small:
            self.client.get(reverse('branches:list'))
        for n in range(25):
            BranchProfile.objects.create(location=Location.objects.create(name=f'Nowa {n}', code=f'BR-N{n}'))
        with CaptureQueriesContext(connection) as large:
            response = self.client.get(reverse('branches:list'))
        self.assertEqual(len(small), len(large))
        self.assertEqual(len(response.context['page'].object_list), 24)
        self.assertTrue(response.context['page'].has_next())

    def test_editions_labels_and_invalid_configuration(self):
        from config.features import get_product_edition, feature_enabled
        from .checks import edition_check
        for old in ['full', 'standard']:
            with override_settings(LUPINE_EDITION=old):
                self.assertEqual(get_product_edition(), 'standard')
                self.assertContains(self.client.get(reverse('assets:catalog')), 'Standard')
        with override_settings(LUPINE_EDITION='typo'):
            self.assertEqual(edition_check(None)[0].id, 'locations.E001')
            self.assertEqual(get_product_edition(), 'lite')

    def test_asset_return_preserves_branch_and_rejects_external_redirect(self):
        target = self.url('catalog') + '?search=Widoczny'
        response = self.client.get(reverse('assets:detail', args=[self.at_room.pk]), {'branch': self.a.pk, 'next': target})
        self.assertEqual(response.context['branch_return_url'], target)
        response = self.client.get(reverse('assets:detail', args=[self.at_room.pk]), {'branch': self.a.pk, 'next': 'https://example.com/'})
        self.assertEqual(response.context['branch_return_url'], reverse('assets:list') + '?branch=' + str(self.a.pk))
        self.assertEqual(self.client.get(reverse('assets:detail', args=[self.secret.pk]), {'branch': self.a.pk}).status_code, 404)

    def test_name_only_creation_has_code_audit_and_no_asset_changes(self):
        before = list(Asset.objects.values_list('pk', 'barcode', 'location_fk_id', 'name'))
        response = self.client.post(reverse('branches:create'), {'name': '  Zlikwidowane w 2025 r.  ', 'city': 'IGNORED'})
        self.assertRedirects(response, reverse('locations:list'))
        root = Location.objects.get(name='Zlikwidowane w 2025 r.')
        branch = BranchProfile.objects.get(location=root)
        self.assertTrue(root.code.startswith('LOK'))
        self.assertEqual(branch.city, '')
        self.assertEqual(branch.revisions.get().actor, self.admin)
        self.assertEqual(list(Asset.objects.values_list('pk', 'barcode', 'location_fk_id', 'name')), before)
        self.assertRedirects(self.client.get(reverse('branches:create')), reverse('locations:list'))

    def test_creation_rejects_empty_duplicate_long_and_unauthorized(self):
        count = Location.objects.count()
        for name in ['', '   ', self.root.name, 'A' * 256]:
            response = self.client.post(reverse('branches:create'), {'name': name})
            self.assertEqual(response.status_code, 400)
            self.assertTrue(response.context['branch_name_form'].errors)
            self.assertContains(response, 'data-has-errors="true"', status_code=400)
        self.assertEqual(Location.objects.count(), count)
        for user in (self.user, self.manager):
            self.client.force_login(user)
            self.assertEqual(self.client.post(reverse('branches:create'), {'name': 'Obca'}).status_code, 403)
        self.assertEqual(Location.objects.count(), count)

    def test_create_from_branches_stays_on_branch_list_and_selected_layout(self):
        response = self.client.post(reverse('branches:create') + '?layout=table&q=Alfa&status=inactive&page=2',
                                    {'name': 'Zlikwidowane 2025', 'return_to': 'branches'})
        self.assertRedirects(response, reverse('branches:list') + '?layout=table')
        response = self.client.get(response.url)
        self.assertEqual(response.context['layout'], 'table')
        self.assertContains(response, 'Zlikwidowane 2025')
        response = self.client.post(reverse('branches:create'), {'name': 'Nowy katalog', 'return_to': 'branches'})
        self.assertRedirects(response, reverse('branches:list'))

    def test_create_error_stays_on_branches_with_filters_and_dialog(self):
        response = self.client.post(reverse('branches:create') + '?layout=table&q=Alfa',
                                    {'name': self.root.name, 'return_to': 'branches'})
        self.assertEqual(response.status_code, 400)
        self.assertTemplateUsed(response, 'locations/branch_list.html')
        self.assertEqual(response.context['layout'], 'table')
        self.assertEqual(response.context['query'], 'Alfa')
        self.assertContains(response, 'data-has-errors="true"', status_code=400)
        self.assertEqual(response.context['branch_name_form']['name'].value(), self.root.name)

    def test_create_return_target_cannot_redirect_outside_application(self):
        response = self.client.post(reverse('branches:create'),
                                    {'name': 'Bezpieczny katalog', 'return_to': 'https://example.com/'})
        self.assertRedirects(response, reverse('locations:list'))

    def test_export_requires_get_and_authenticated_user(self):
        self.assertEqual(self.client.post(self.url('catalog-export')).status_code, 405)
        self.client.logout()
        self.assertEqual(self.client.get(self.url('catalog-api')).status_code, 302)

    def test_new_active_process_wins_over_old_closed_session(self):
        closed = InventorySession.objects.create(number='BR-CLOSED', created_by=self.admin, status='closed')
        closed.scope_root_locations.add(self.root)
        active = InventorySession.objects.create(number='BR-ACTIVE', created_by=self.admin)
        active.scope_root_locations.add(self.room)
        response = self.client.get(self.url('info'), follow=True)
        self.assertContains(response, 'Spis częściowy')
        self.assertNotContains(response, 'Spis rozliczony')

    def test_branch_opens_normal_asset_list_filtered_by_ids(self):
        response = self.client.get(reverse('locations:list'))
        self.assertContains(response, 'href="/?branch=%s"' % self.a.pk)
        response = self.client.get(reverse('assets:list'), {'branch': self.a.pk})
        self.assertEqual(response.context['asset_branch'], self.a)
        self.assertContains(response, 'asset-branch-filter')
        self.assertContains(response, 'Cała ewidencja')
        self.assertNotIn(self.secret.location, response.context['location_options'])
        data = self.client.get(reverse('assets:api-list'), {'branch': self.a.pk, 'hierarchy': '1'}).json()
        self.assertEqual({row['id'] for row in data['results']}, {self.at_root.pk, self.at_room.pk, self.at_room2.pk})
        response = self.client.get(reverse('assets:api-export'), {'branch': self.a.pk, 'columns': 'name,barcode'})
        text = b''.join(response.streaming_content).decode()
        self.assertIn('Widoczny', text)
        self.assertNotIn('TAJNY', text)
        target = reverse('assets:list') + '?branch=' + str(self.a.pk)
        response = self.client.get(reverse('assets:detail', args=[self.at_room.pk]), {'branch': self.a.pk, 'next': target})
        self.assertEqual(response.context['branch_return_url'], target)

    def test_existing_nested_branch_keeps_tree_and_counts_parent_and_child(self):
        nested = BranchProfile.objects.create(location=self.room)
        rows = {row['branch'].pk: row for row in self.client.get(reverse('branches:list')).context['page']}
        self.assertEqual(rows[self.a.pk]['asset_count'], 3)
        self.assertEqual(rows[nested.pk]['asset_count'], 1)
        self.room.name = 'Pokój po zmianie nazwy'
        self.room.save()
        self.room.refresh_from_db()
        self.assertEqual(self.room.parent_id, self.root.pk)
        self.room.parent = self.other
        with self.assertRaises(ValidationError):
            self.room.save()
        self.client.force_login(self.user)
        data = self.client.get(reverse('assets:api-list'), {'branch': nested.pk}).json()
        self.assertEqual([row['id'] for row in data['results']], [self.at_room.pk])

    def test_normal_asset_branch_filter_respects_access_and_empty_branch(self):
        self.client.force_login(self.user)
        data = self.client.get(reverse('assets:api-list'), {'branch': self.a.pk}).json()
        self.assertEqual([row['id'] for row in data['results']], [self.at_room.pk])
        for endpoint in ('list', 'api-list', 'api-export'):
            params = {'branch': self.b.pk, 'columns': 'name'}
            self.assertEqual(self.client.get(reverse('assets:' + endpoint), params).status_code, 404)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse('assets:api-list'), {'branch': self.e.pk}).json()['results'], [])
        with override_settings(LUPINE_EDITION='standard'):
            self.assertEqual(self.client.get(reverse('assets:api-list'), {'branch': self.a.pk}).status_code, 403)

    def test_normal_asset_branch_filter_keeps_cross_branch_sets_filtered(self):
        group = AssetCollection.objects.create(kind='set', name='Zestaw', created_by=self.admin)
        AssetCollectionMembership.objects.create(collection=group, asset=self.secret, role='parent', joined_by=self.admin)
        AssetCollectionMembership.objects.create(collection=group, asset=self.at_room, role='member', joined_by=self.admin)
        data = self.client.get(reverse('assets:api-list'), {'branch': self.a.pk, 'hierarchy': '1'}).json()
        self.assertEqual({row['id'] for row in data['results']}, {self.at_root.pk, self.at_room.pk, self.at_room2.pk})
        self.assertNotIn('TAJNY', str(data))
