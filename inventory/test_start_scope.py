from django.test import TestCase, override_settings
from django.urls import reverse
from django.db import connection
from django.test.utils import CaptureQueriesContext

from assets.models import Asset
from locations.models import BranchProfile, Location
from users.models import User
from .models import InventorySession


@override_settings(LUPINE_EDITION='enterprise', LUPINE_PRESENTATION_MODE=False)
class InventoryStartScopeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_superuser('start-enterprise-admin')
        cls.admin.profile.interface_mode = 'enterprise'
        cls.admin.profile.save()
        cls.user = User.objects.create_user('start-lite-user')
        cls.user.profile.interface_mode = 'lite'
        cls.user.profile.save()
        cls.root = Location.objects.create(name='Organizacja')
        cls.branch_location = Location.objects.create(name='Filia Alfa', parent=cls.root)
        cls.room = Location.objects.create(name='Sala A', parent=cls.branch_location)
        cls.other_room = Location.objects.create(name='Sala B', parent=cls.branch_location)
        cls.other = Location.objects.create(name='Poza filiami', parent=cls.root)
        cls.empty = Location.objects.create(name='Filia pusta')
        cls.branch = BranchProfile.objects.create(location=cls.branch_location)
        cls.empty_branch = BranchProfile.objects.create(location=cls.empty)
        cls.user.profile.allowed_locations.add(cls.room)
        cls.visible = Asset.objects.create(name='Jawna kartoteka', barcode='START-J', asset_type='fixed', location_fk=cls.room)
        cls.hidden = Asset.objects.create(name='Obca kartoteka', barcode='START-O', asset_type='fixed', location_fk=cls.other_room)
        cls.outside = Asset.objects.create(name='Poza filiami', barcode='START-P', asset_type='fixed', location_fk=cls.other)
        cls.unassigned = Asset.objects.create(name='Bez lokalizacji', barcode='START-U', asset_type='fixed')

    def setUp(self):
        self.client.force_login(self.admin)
        self.url = reverse('inventory:session-start')

    def preview(self, **data):
        return self.client.post(self.url, dict(action='preview', asset_types=['fixed'], **data), HTTP_ACCEPT='application/json')

    def test_nested_branch_preview_and_start_have_identical_scope(self):
        data = dict(scope_mode='all', branch=self.branch.pk)
        response = self.preview(**data)
        self.assertTrue(response.json()['ok'])
        self.assertEqual(response.json()['summary']['asset_count'], 2)
        self.assertEqual(response.json()['summary']['location_count'], 3)
        self.assertFalse(InventorySession.objects.exists())
        self.assertEqual(self.client.post(self.url, dict(asset_types=['fixed'], **data)).status_code, 302)
        session = InventorySession.objects.get()
        self.assertEqual(list(session.scope_root_locations.all()), [self.branch_location])
        self.assertEqual(set(session.snapshot_items.values_list('asset_id_snapshot', flat=True)), {self.visible.pk, self.hidden.pk})

    def test_all_includes_locations_outside_branches_but_not_unlocated_assets(self):
        response = self.preview(scope_mode='all').json()
        self.assertEqual(response['summary']['asset_count'], 3)
        self.assertEqual(response['summary']['location_count'], 6)

    def test_branch_link_is_validated_and_preserves_initial_context(self):
        response = self.client.get(self.url, {'branch': self.branch.pk})
        self.assertEqual(str(response.context['form']['branch'].value()), str(self.branch.pk))
        self.assertEqual(self.client.get(self.url, {'branch': 999999}).status_code, 404)
        with override_settings(LUPINE_EDITION='full'):
            self.assertEqual(self.client.get(self.url, {'branch': self.branch.pk}).status_code, 403)

    def test_selected_room_and_overlapping_parent_roots_are_normalized(self):
        response = self.preview(scope_mode='selected', branch=self.branch.pk, root_locations=[self.branch_location.pk, self.room.pk]).json()
        self.assertTrue(response['ok'])
        self.assertEqual(response['summary']['location_count'], 3)
        self.assertEqual(response['summary']['roots'], ['Organizacja / Filia Alfa'])
        self.assertEqual(self.preview(scope_mode='selected', root_locations=[self.room.pk]).json()['summary']['asset_count'], 1)

    def test_foreign_location_unknown_branch_and_empty_selection_are_rejected(self):
        for data in [dict(scope_mode='selected', branch=self.branch.pk, root_locations=[self.other.pk]),
                     dict(scope_mode='all', branch=999999), dict(scope_mode='selected'),
                     dict(scope_mode='selected', root_locations=[999999]), dict(scope_mode='forged')]:
            with self.subTest(data=data):
                self.assertFalse(self.preview(**data).json()['ok'])
                self.assertEqual(self.client.post(self.url, dict(asset_types=['fixed'], **data)).status_code, 200)
        self.assertFalse(InventorySession.objects.exists())

    def test_empty_branch_is_explicit_and_preview_does_not_start_session(self):
        response = self.preview(scope_mode='all', branch=self.empty_branch.pk).json()
        self.assertTrue(response['ok'])
        self.assertEqual(response['summary']['asset_count'], 0)
        self.assertEqual(response['summary']['location_count'], 1)
        html = self.client.post(self.url, {'action': 'preview', 'scope_mode': 'all', 'branch': self.empty_branch.pk, 'asset_types': ['fixed']})
        self.assertContains(html, 'nie zawiera aktywnych kartotek')
        self.assertFalse(InventorySession.objects.exists())

    def test_root_branch_and_nested_branch_do_not_duplicate_snapshot_items(self):
        root_branch = BranchProfile.objects.create(location=self.root)
        response = self.preview(scope_mode='all', branch=root_branch.pk).json()
        self.assertEqual(response['summary']['asset_count'], 3)
        self.assertEqual(self.client.post(self.url, {'scope_mode': 'all', 'branch': root_branch.pk, 'asset_types': ['fixed']}).status_code, 302)
        self.assertEqual(InventorySession.objects.get().snapshot_items.count(), 3)

    def test_location_paths_and_branch_labels_do_not_query_each_ancestor(self):
        with CaptureQueriesContext(connection) as small:
            self.client.get(self.url)
        for index in range(82):
            location = Location.objects.create(name=f'Filia skala {index}', parent=self.root)
            BranchProfile.objects.create(location=location)
            for room in range(7):
                Location.objects.create(name=f'Pokój {room}', parent=location)
        with CaptureQueriesContext(connection) as large:
            response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertLessEqual(len(large), len(small) + 1)

    @override_settings(LUPINE_EDITION='full')
    def test_without_enterprise_same_location_picker_and_no_branch_requirement(self):
        response = self.client.get(self.url)
        self.assertContains(response, 'inventory-location-search')
        self.assertNotContains(response, 'name="branch"')
        self.assertFalse(self.preview(scope_mode='all', branch=self.branch.pk).json()['ok'])
        self.assertTrue(self.preview(scope_mode='selected', root_locations=[self.room.pk]).json()['ok'])

    def test_enterprise_without_branches_uses_the_same_form(self):
        BranchProfile.objects.all().delete()
        self.assertNotContains(self.client.get(self.url), 'name="branch"')
        self.assertTrue(self.preview(scope_mode='all').json()['ok'])

    def test_lite_user_sees_admin_branch_session_and_only_own_rows(self):
        self.client.post(self.url, {'scope_mode': 'all', 'branch': self.branch.pk, 'asset_types': ['fixed']})
        session = InventorySession.objects.get()
        self.client.force_login(self.user)
        response = self.client.get(reverse('inventory:session-list'))
        self.assertContains(response, session.number)
        self.assertEqual(response.context['lupine_view'], 'lite')
        self.assertEqual(response.context['sessions'][0].snapshot_items_count, 1)
        response = self.client.get(reverse('inventory:session-detail', args=[session.pk]))
        self.assertContains(response, self.visible.name)
        self.assertNotContains(response, self.hidden.name)
        self.assertEqual(response.context['snapshot_total'], 1)
        self.assertFalse(response.context['can_manage_session'])
        self.assertEqual(self.client.get(reverse('branches:list')).status_code, 403)
        terminal = self.client.get(reverse('inventory:terminal-sessions-api')).json()
        self.assertEqual(terminal['sessions'][0]['id'], session.pk)
        self.assertEqual(terminal['sessions'][0]['snapshot_items_count'], 1)
        self.assertEqual(self.client.post(reverse('inventory:session-close', args=[session.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse('inventory:session-apply-to-assets', args=[session.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse('inventory:manual-confirmation-api', args=[session.pk]),
            {'asset_id': self.visible.pk, 'confirmed': True}, content_type='application/json').status_code, 200)
        self.assertEqual(self.client.post(reverse('inventory:manual-confirmation-api', args=[session.pk]),
            {'asset_id': self.hidden.pk, 'confirmed': True}, content_type='application/json').status_code, 403)

    def test_lite_cannot_force_foreign_scope_and_loses_session_after_access_revoked(self):
        self.client.post(self.url, {'scope_mode': 'all', 'branch': self.branch.pk, 'asset_types': ['fixed']})
        session = InventorySession.objects.get()
        self.client.force_login(self.user)
        response = self.preview(scope_mode='all', branch=self.empty_branch.pk)
        self.assertEqual(response.json()['summary']['asset_count'], 1)
        self.user.profile.allowed_locations.clear()
        self.assertFalse(self.client.get(reverse('inventory:session-list')).context['sessions'].exists())
        self.assertEqual(self.client.get(reverse('inventory:session-detail', args=[session.pk])).status_code, 404)
