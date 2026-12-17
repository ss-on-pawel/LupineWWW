from unittest.mock import patch

from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse

from config.features import LITE, UI_MODE_SESSION_KEY
from users.models import User

from .models import UserProfile


class UserProfileSignalTests(TestCase):
    def test_profile_is_created_for_new_user(self):
        user = User.objects.create_user(username="alice", password="test-pass-123")

        self.assertTrue(UserProfile.objects.filter(user=user).exists())
        self.assertEqual(user.profile.role, UserProfile.Role.USER)
        self.assertFalse(user.profile.can_approve_asset_changes)
        self.assertFalse(user.profile.asset_changes_require_approval)


class LoginViewTests(TestCase):
    def test_login_page_is_available(self):
        response = self.client.get(reverse("accounts:login"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Logowanie")


@override_settings(LUPINE_PRESENTATION_MODE=True)
class UiModeFeatureTests(TestCase):
    def setUp(self):
        self.superuser = User.objects.create_superuser(username="ui-mode-admin", password="pass123")
        self.client.force_login(self.superuser)

    def test_full_view_shows_advanced_navigation(self):
        response = self.client.get(reverse("assets:list"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Widok Standard")
        self.assertContains(response, "Kolejka zmian")
        self.assertContains(response, "Amortyzacja")
        self.assertContains(response, "Import XLSX")

    def test_session_lite_view_hides_advanced_navigation_and_blocks_url(self):
        session = self.client.session
        session[UI_MODE_SESSION_KEY] = LITE
        session.save()

        response = self.client.get(reverse("assets:list"))
        blocked_response = self.client.get(reverse("assets:depreciation-report"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Widok Lite")
        self.assertNotContains(response, "Kolejka zmian")
        self.assertNotContains(response, "Amortyzacja")
        self.assertNotContains(response, "Import XLSX")
        self.assertContains(response, "Drukuj etykiety")
        self.assertContains(response, "assetLabels: true")
        self.assertEqual(blocked_response.status_code, 403)

    def test_switch_to_lite_redirects_advanced_page_to_asset_list(self):
        response = self.client.post(
            reverse("accounts:ui-mode-switch"),
            {"ui_mode": "lite", "next": reverse("assets:depreciation-report")},
        )

        self.assertRedirects(response, reverse("assets:list"))
        self.assertEqual(self.client.session[UI_MODE_SESSION_KEY], LITE)

    @override_settings(LUPINE_EDITION="lite")
    def test_lite_product_edition_keeps_user_admin_available_for_admin(self):
        response = self.client.get(reverse("accounts:user-list"))

        self.assertEqual(response.status_code, 200)

    def test_user_profile_lite_mode_hides_advanced_navigation_without_switch_button(self):
        user = User.objects.create_user(username="lite-assigned-user", password="pass123")
        user.profile.interface_mode = UserProfile.InterfaceMode.LITE
        user.profile.save(update_fields=["interface_mode"])
        self.client.force_login(user)

        response = self.client.get(reverse("assets:list"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Widok Lite")
        self.assertNotContains(response, 'aria-label="Widok Lite. Przełącz')
        self.assertNotContains(response, "Widok Standard")
        self.assertNotContains(response, "Kolejka zmian")
        self.assertNotContains(response, "Amortyzacja")

    def test_regular_user_cannot_switch_ui_mode(self):
        user = User.objects.create_user(username="mode-switch-user", password="pass123")
        self.client.force_login(user)

        response = self.client.post(reverse("accounts:ui-mode-switch"), {"ui_mode": "lite"})

        self.assertEqual(response.status_code, 403)

    def test_create_form_in_lite_mode_uses_two_roles_and_lite_initial_mode(self):
        session = self.client.session
        session[UI_MODE_SESSION_KEY] = LITE
        session.save()

        response = self.client.get(reverse("accounts:user-create"))

        self.assertEqual(response.status_code, 200)
        role_values = [value for value, _label in response.context["form"].fields["role"].choices]
        self.assertEqual(role_values, [UserProfile.Role.ADMIN, UserProfile.Role.USER])
        self.assertEqual(response.context["form"].fields["interface_mode"].initial, LITE)


class UserListAccessTests(TestCase):
    def setUp(self):
        self.staff = User.objects.create_user(
            username="staffuser", password="pass123", is_staff=True
        )
        self.superuser = User.objects.create_superuser(
            username="superuser", password="pass123"
        )
        self.admin_role = User.objects.create_user(
            username="adminrole", password="pass123"
        )
        self.admin_role.profile.role = UserProfile.Role.ADMIN
        self.admin_role.profile.save()

        self.regular = User.objects.create_user(
            username="regular", password="pass123"
        )

    def test_user_list_redirects_anonymous(self):
        response = self.client.get(reverse("accounts:user-list"))
        self.assertEqual(response.status_code, 302)
        self.assertIn("login", response["Location"])

    def test_user_list_denied_to_staff_without_admin_role(self):
        self.client.force_login(self.staff)
        response = self.client.get(reverse("accounts:user-list"))
        self.assertEqual(response.status_code, 403)


    def test_user_list_accessible_by_superuser(self):
        self.client.force_login(self.superuser)
        response = self.client.get(reverse("accounts:user-list"))
        self.assertEqual(response.status_code, 200)

    def test_user_list_accessible_by_admin_role(self):
        self.client.force_login(self.admin_role)
        response = self.client.get(reverse("accounts:user-list"))
        self.assertEqual(response.status_code, 200)

    def test_user_list_forbidden_for_regular_user(self):
        self.client.force_login(self.regular)
        response = self.client.get(reverse("accounts:user-list"))
        self.assertEqual(response.status_code, 403)


@override_settings(LUPINE_PUBLIC_URL='')
class UserCreateTests(TestCase):
    def setUp(self):
        self.staff = User.objects.create_user(
            username="staffuser", password="pass123", is_staff=True
        )
        self.staff.profile.role = UserProfile.Role.ADMIN
        self.staff.profile.save()
        self.client.force_login(self.staff)

    def test_create_form_renders(self):
        response = self.client.get(reverse("accounts:user-create"))
        self.assertEqual(response.status_code, 200)

    def test_create_user_basic(self):
        response = self.client.post(
            reverse("accounts:user-create"),
            {
                "username": "newuser",
                "first_name": "Jan",
                "last_name": "Kowalski",
                "email": "jan@example.com",
                "role": "user",
                "is_active": True,
                "allowed_locations": [],
            },
        )
        self.assertRedirects(response, reverse("accounts:user-list"))
        self.assertTrue(User.objects.filter(username="newuser").exists())

    def test_manager_role_sets_can_approve(self):
        self.client.post(
            reverse("accounts:user-create"),
            {
                "username": "mgruser",
                "first_name": "",
                "last_name": "",
                "email": "created@example.com",
                "role": "manager",
                "is_active": True,
                "allowed_locations": [],
            },
        )
        user = User.objects.get(username="mgruser")
        self.assertEqual(user.profile.role, UserProfile.Role.MANAGER)
        self.assertTrue(user.profile.can_approve_asset_changes)

    def test_user_role_clears_can_approve(self):
        self.client.post(
            reverse("accounts:user-create"),
            {
                "username": "basicuser",
                "first_name": "",
                "last_name": "",
                "email": "created@example.com",
                "role": "user",
                "is_active": True,
                "allowed_locations": [],
            },
        )
        user = User.objects.get(username="basicuser")
        self.assertEqual(user.profile.role, UserProfile.Role.USER)
        self.assertFalse(user.profile.can_approve_asset_changes)

    def test_admin_role_sets_can_approve(self):
        self.client.post(
            reverse("accounts:user-create"),
            {
                "username": "adminuser",
                "first_name": "",
                "last_name": "",
                "email": "created@example.com",
                "role": "admin",
                "is_active": True,
                "allowed_locations": [],
            },
        )
        user = User.objects.get(username="adminuser")
        self.assertEqual(user.profile.role, UserProfile.Role.ADMIN)
        self.assertTrue(user.profile.can_approve_asset_changes)


class UserEditTests(TestCase):
    def setUp(self):
        self.staff = User.objects.create_user(
            username="staffuser", password="pass123", is_staff=True
        )
        self.target = User.objects.create_user(
            username="targetuser",
            password="pass123",
            first_name="Anna",
            last_name="Nowak",
        )
        self.staff.profile.role = UserProfile.Role.ADMIN
        self.staff.profile.save()
        self.client.force_login(self.staff)

    def test_edit_form_renders(self):
        response = self.client.get(
            reverse("accounts:user-edit", args=[self.target.pk])
        )
        self.assertEqual(response.status_code, 200)

    def test_edit_user_changes_role(self):
        self.client.post(
            reverse("accounts:user-edit", args=[self.target.pk]),
            {
                "username": "targetuser",
                "first_name": "Anna",
                "last_name": "Nowak",
                "email": "",
                "role": "manager",
                "is_active": True,
                "allowed_locations": [],
            },
        )
        self.target.profile.refresh_from_db()
        self.assertEqual(self.target.profile.role, UserProfile.Role.MANAGER)
        self.assertTrue(self.target.profile.can_approve_asset_changes)

    def test_edit_downgrade_role_clears_approve(self):
        self.target.profile.role = UserProfile.Role.MANAGER
        self.target.profile.can_approve_asset_changes = True
        self.target.profile.save()

        self.client.post(
            reverse("accounts:user-edit", args=[self.target.pk]),
            {
                "username": "targetuser",
                "first_name": "Anna",
                "last_name": "Nowak",
                "email": "",
                "role": "user",
                "is_active": True,
                "allowed_locations": [],
            },
        )
        self.target.profile.refresh_from_db()
        self.assertEqual(self.target.profile.role, UserProfile.Role.USER)
        self.assertFalse(self.target.profile.can_approve_asset_changes)

    def test_edit_requires_login(self):
        self.client.logout()
        response = self.client.get(
            reverse("accounts:user-edit", args=[self.target.pk])
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn("login", response["Location"])

    def test_edit_forbidden_for_regular_user(self):
        regular = User.objects.create_user(username="reguser", password="pass123")
        self.client.force_login(regular)
        response = self.client.get(
            reverse("accounts:user-edit", args=[self.target.pk])
        )
        self.assertEqual(response.status_code, 403)


@override_settings(LUPINE_PUBLIC_URL='')
class UserPasswordResetTests(TestCase):
    def setUp(self):
        self.staff = User.objects.create_user(
            username="resetstaff", password="pass123", is_staff=True
        )
        self.target = User.objects.create_user(
            username="resetarget",
            password="oldpassword",
            email="target@example.com",
        )
        self.staff.profile.role = UserProfile.Role.ADMIN
        self.staff.profile.save()
        self.client.force_login(self.staff)

    def _reset_url(self):
        return reverse("accounts:user-reset-password", args=[self.target.pk])

    def test_reset_preserves_password_and_sends_link(self):
        before = self.target.password
        self.client.post(self._reset_url())
        self.target.refresh_from_db()
        self.assertEqual(self.target.password, before)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['target@example.com'])
        self.assertIn('/accounts/access/', mail.outbox[0].body)
        self.assertNotIn('oldpassword', mail.outbox[0].body)

    def test_missing_email_leaves_password_unchanged(self):
        self.target.email = ''
        self.target.save(update_fields=['email'])
        before = self.target.password
        response = self.client.post(self._reset_url(), follow=True)
        self.target.refresh_from_db()
        self.assertEqual(self.target.password, before)
        self.assertContains(response, 'Uzupełnij adres e-mail')
        self.assertEqual(len(mail.outbox), 0)

    def test_reset_forbidden_for_regular_user(self):
        regular = User.objects.create_user(username="resetregular", password="pass123")
        self.client.force_login(regular)
        response = self.client.post(self._reset_url())
        self.assertEqual(response.status_code, 403)

    def test_reset_redirects_anonymous_to_login(self):
        self.client.logout()
        response = self.client.post(self._reset_url())
        self.assertEqual(response.status_code, 302)
        self.assertIn("login", response["Location"])

    def test_reset_rejects_get_request(self):
        response = self.client.get(self._reset_url())
        self.assertEqual(response.status_code, 405)



class ManagerPanelAccessRegressionTests(TestCase):
    """Manager role must never access the user management panel."""

    def setUp(self):
        self.manager = User.objects.create_user(
            username="regressionmgr", password="pass123"
        )
        self.manager.profile.role = UserProfile.Role.MANAGER
        self.manager.profile.can_approve_asset_changes = True
        self.manager.profile.save()
        self.client.force_login(self.manager)

        self.other = User.objects.create_user(username="regressionother", password="pass123")

    def test_manager_cannot_access_user_list(self):
        response = self.client.get(reverse("accounts:user-list"))
        self.assertEqual(response.status_code, 403)

    def test_manager_cannot_get_user_create(self):
        response = self.client.get(reverse("accounts:user-create"))
        self.assertEqual(response.status_code, 403)

    def test_manager_cannot_post_user_create(self):
        response = self.client.post(
            reverse("accounts:user-create"),
            {
                "username": "newbymanager",
                "password": "somepass99",
                "role": "user",
                "is_active": True,
                "allowed_locations": [],
            },
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(User.objects.filter(username="newbymanager").exists())

    def test_manager_cannot_get_user_edit(self):
        response = self.client.get(reverse("accounts:user-edit", args=[self.other.pk]))
        self.assertEqual(response.status_code, 403)

    def test_manager_cannot_post_user_edit(self):
        response = self.client.post(
            reverse("accounts:user-edit", args=[self.other.pk]),
            {
                "username": "regressionother",
                "role": "admin",
                "is_active": True,
                "allowed_locations": [],
            },
        )
        self.assertEqual(response.status_code, 403)
        self.other.profile.refresh_from_db()
        self.assertNotEqual(self.other.profile.role, UserProfile.Role.ADMIN)

    def test_manager_cannot_reset_password(self):
        response = self.client.post(
            reverse("accounts:user-reset-password", args=[self.other.pk])
        )
        self.assertEqual(response.status_code, 403)

    def test_panel_still_accessible_by_superuser(self):
        su = User.objects.create_superuser(username="regression_su", password="pass123")
        self.client.force_login(su)
        response = self.client.get(reverse("accounts:user-list"))
        self.assertEqual(response.status_code, 200)

    def test_panel_denied_to_staff_without_admin_role(self):
        staff = User.objects.create_user(
            username="regression_staff", password="pass123", is_staff=True
        )
        self.client.force_login(staff)
        response = self.client.get(reverse("accounts:user-list"))
        self.assertEqual(response.status_code, 403)


    def test_panel_still_accessible_by_admin_role(self):
        admin = User.objects.create_user(username="regression_adminrole", password="pass123")
        admin.profile.role = UserProfile.Role.ADMIN
        admin.profile.save()
        self.client.force_login(admin)
        response = self.client.get(reverse("accounts:user-list"))
        self.assertEqual(response.status_code, 200)
