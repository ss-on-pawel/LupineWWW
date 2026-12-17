from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from config.features import UI_MODE_SESSION_KEY


@override_settings(LUPINE_EDITION='enterprise', LUPINE_PRESENTATION_MODE=False)
class ViewTileTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = get_user_model().objects.create_superuser('tile-admin', password=None)
        cls.user = get_user_model().objects.create_user('tile-limited', password=None)

    def setUp(self):
        self.client.force_login(self.admin)

    def assign(self, mode, user=None):
        user = user or self.admin
        user.profile.interface_mode = mode
        user.profile.save(update_fields=['interface_mode'])

    def test_commercial_tile_is_account_assigned_and_not_clickable(self):
        for mode, label in [('lite','Lite'),('full','Standard'),('enterprise','Enterprise')]:
            with self.subTest(mode=mode):
                self.assign(mode)
                response = self.client.get(reverse('assets:catalog'))
                self.assertEqual(response.context['lupine_view_label'],label)
                self.assertFalse(response.context['lupine_can_switch_ui_mode'])
                self.assertContains(response,f'<span class="app-view-tile app-view-tile--{label.lower()}">Widok {label}</span>',html=True)
                self.assertNotContains(response,'action="'+reverse('accounts:ui-mode-switch')+'"')
                self.assertEqual(response.context['features']['branches'],mode=='enterprise')

    def test_commercial_admin_cannot_switch_by_post_or_old_session(self):
        self.assign('full')
        session=self.client.session;session[UI_MODE_SESSION_KEY]='enterprise';session.save()
        self.assertEqual(self.client.get(reverse('assets:catalog')).context['lupine_view'],'standard')
        self.assertEqual(self.client.post(reverse('accounts:ui-mode-switch'),{'ui_mode':'enterprise'}).status_code,403)
        self.assertEqual(self.client.get(reverse('branches:list')).status_code,403)

    def test_commercial_account_downgrade_ignores_previous_session_immediately(self):
        self.assign('enterprise')
        self.assertEqual(self.client.get(reverse('branches:list')).status_code,200)
        self.assign('lite')
        response=self.client.get(reverse('assets:catalog'))
        self.assertEqual(response.context['lupine_view'],'lite')
        self.assertEqual(self.client.get(reverse('branches:list')).status_code,403)

    @override_settings(LUPINE_PRESENTATION_MODE=True)
    def test_presentation_cycles_all_three_states_and_changes_features(self):
        expected=[('enterprise','lite'),('lite','standard'),('standard','enterprise'),('enterprise','lite')]
        for current,next_view in expected:
            response=self.client.get(reverse('assets:catalog'))
            self.assertEqual(response.context['lupine_view'],current)
            self.assertEqual(response.context['lupine_next_view'],next_view)
            self.assertEqual(response.context['features']['branches'],current=='enterprise')
            self.assertContains(response,'class="app-view-tile app-view-tile--'+current+'"')
            self.assertEqual(self.client.post(reverse('accounts:ui-mode-switch'),{'ui_mode':next_view,'next':'/assets/catalog/'}).status_code,302)

    @override_settings(LUPINE_PRESENTATION_MODE=True)
    def test_standard_leaving_branch_redirects_to_safe_page(self):
        response=self.client.post(reverse('accounts:ui-mode-switch'),{'ui_mode':'standard','next':'/filie/'})
        self.assertEqual(response.url,'/')

    @override_settings(LUPINE_PRESENTATION_MODE=True, LUPINE_EDITION='standard')
    def test_presentation_cannot_exceed_installed_edition(self):
        self.assertEqual(self.client.post(reverse('accounts:ui-mode-switch'),{'ui_mode':'enterprise'}).status_code,403)
        session=self.client.session;session[UI_MODE_SESSION_KEY]='enterprise';session.save()
        response=self.client.get(reverse('assets:catalog'))
        self.assertEqual(response.context['lupine_view'],'standard')
        self.assertFalse(response.context['features']['branches'])

    @override_settings(LUPINE_EDITION='lite')
    def test_commercial_ceiling_caps_enterprise_profile_at_lite(self):
        self.assign('enterprise')
        self.assertEqual(self.client.get(reverse('assets:catalog')).context['lupine_view'],'lite')

    @override_settings(LUPINE_PRESENTATION_MODE=True)
    def test_regular_account_cannot_use_presentation_switch(self):
        self.assign('lite',self.user)
        self.client.force_login(self.user)
        self.assertEqual(self.client.post(reverse('accounts:ui-mode-switch'),{'ui_mode':'enterprise'}).status_code,403)
        self.assertEqual(self.client.get(reverse('assets:catalog')).context['lupine_view'],'lite')

    @override_settings(LUPINE_PRESENTATION_MODE=True)
    def test_invalid_target_and_external_redirect(self):
        self.assertEqual(self.client.post(reverse('accounts:ui-mode-switch'),{'ui_mode':'nonsense'}).status_code,403)
        response=self.client.post(reverse('accounts:ui-mode-switch'),{'ui_mode':'lite','next':'https://example.com/'})
        self.assertEqual(response.url,'/')

    def test_account_form_supports_three_assignments(self):
        response=self.client.get(reverse('accounts:user-create'))
        self.assertEqual({k for k,_ in response.context['form'].fields['interface_mode'].choices},{'lite','full','enterprise'})
