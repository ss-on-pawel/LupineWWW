from datetime import datetime, timedelta
import re
from unittest.mock import patch
from unittest import skipUnless
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from urllib.parse import urlsplit

from django.core import mail
from django.test import Client, RequestFactory, TestCase, TransactionTestCase, SimpleTestCase, override_settings
from django.db import connection, close_old_connections
from django.urls import reverse

from users.models import User
from locations.models import Location
from .access_links import AccountAccessTokenGenerator, instance_origin


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
                   LUPINE_PUBLIC_URL='', ALLOWED_HOSTS=['testserver','primary.example.test','secondary.example.test'])
class AccountAccessLinkTests(TestCase):
    def setUp(self):
        self.admin=User.objects.create_superuser(username='mail-admin',password='Admin-Test-2026!')
        self.user=User.objects.create_user(username='mail-user',password='Previous-Pass-2026!',email='user@example.com')
        self.client.force_login(self.admin)
        self.room=Location.objects.create(name='Mail room',code='MAIL-ROOM')

    def reset(self, **kwargs):
        return self.client.post(reverse('accounts:user-reset-password',args=[self.user.pk]),follow=True,**kwargs)

    def link(self):
        return urlsplit(re.search(r'https://[^\s]+/accounts/access/[^\s]+',mail.outbox[-1].body)[0]).path

    def open_link(self, client):
        response=client.get(self.link(),secure=True)
        self.assertEqual(response.status_code,302)
        self.assertIn('/set-password/',response.url)
        self.assertEqual(response['Referrer-Policy'],'strict-origin')
        form=client.get(response.url,secure=True)
        self.assertContains(form,'new_password1')
        self.assertEqual(form['Referrer-Policy'],'strict-origin')
        return response.url

    def test_https_confirmation_without_origin_accepts_origin_only_referer(self):
        self.reset()
        browser=Client(enforce_csrf_checks=True)
        form_url=self.open_link(browser)
        data=dict(new_password1='Referer-Password-2026!Strong',
                  new_password2='Referer-Password-2026!Strong',
                  csrfmiddlewaretoken=browser.cookies['csrftoken'].value)
        # Previous no-referrer policy leaves this HTTPS request unverifiable.
        self.assertEqual(browser.post(form_url,data,secure=True).status_code,403)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password('Previous-Pass-2026!'))
        self.assertEqual(browser.post(form_url,data,secure=True,
                         HTTP_REFERER='https://foreign.example/').status_code,403)
        response=browser.post(form_url,data,secure=True,HTTP_REFERER='https://testserver/')
        self.assertRedirects(response,reverse('accounts:access-complete'))
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password('Referer-Password-2026!Strong'))

    def test_create_invites_without_plaintext_password_and_keeps_role_scope(self):
        response=self.client.post(reverse('accounts:user-create'),dict(username='invited',email='invite@example.com',
            password='Ignore-this-input!',role='user',interface_mode='lite',is_active='true',allowed_locations=[self.room.pk]))
        self.assertEqual(response.status_code,302)
        invited=User.objects.get(username='invited')
        self.assertFalse(invited.has_usable_password())
        self.assertFalse(invited.is_staff)
        self.assertFalse(invited.is_superuser)
        self.assertEqual(invited.profile.interface_mode,'lite')
        self.assertEqual(list(invited.profile.allowed_locations.all()),[self.room])
        self.assertEqual(mail.outbox[-1].to,['invite@example.com'])
        self.assertIn('zaproszenie',mail.outbox[-1].subject)
        self.assertNotIn('Ignore-this-input!',mail.outbox[-1].body)
        self.assertIn('https://testserver/accounts/access/',mail.outbox[-1].body)

    def test_creation_requires_email_and_has_no_password_input(self):
        self.assertNotContains(self.client.get(reverse('accounts:user-create')),'name="password"')
        response=self.client.post(reverse('accounts:user-create'),dict(username='missing-mail',role='user',is_active='true'))
        self.assertEqual(response.status_code,200)
        self.assertFalse(User.objects.filter(username='missing-mail').exists())

    def test_delivery_failure_keeps_created_account_for_retry_without_duplicates(self):
        data=dict(username='retry-invite',email='retry@example.com',role='user',is_active='true')
        with patch('accounts.views.send_system_email',side_effect=ConnectionRefusedError):
            response=self.client.post(reverse('accounts:user-create'),data,follow=True)
        self.assertContains(response,'Konto zostało utworzone.')
        self.assertContains(response,'Nie udało się wysłać')
        user=User.objects.get(username='retry-invite')
        self.assertFalse(user.has_usable_password())
        self.assertContains(response,'Wyślij ponownie zaproszenie')
        self.client.post(reverse('accounts:user-create'),data)
        self.assertEqual(User.objects.filter(username='retry-invite').count(),1)
        self.client.post(reverse('accounts:user-reset-password',args=[user.pk]))
        self.assertEqual(len(mail.outbox),1)

    def test_reset_sends_link_and_preserves_current_password_until_confirmation(self):
        before=self.user.password
        self.reset()
        self.user.refresh_from_db()
        self.assertEqual(self.user.password,before)
        self.assertNotIn('Previous-Pass-2026!',mail.outbox[-1].body)
        browser=Client(enforce_csrf_checks=True,HTTP_ORIGIN='https://testserver')
        form_url=self.open_link(browser)
        response=browser.post(form_url,dict(new_password1='A-New-Password-2026!Strong',
            new_password2='A-New-Password-2026!Strong',csrfmiddlewaretoken=browser.cookies['csrftoken'].value),secure=True)
        self.assertRedirects(response,reverse('accounts:access-complete'))
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password('A-New-Password-2026!Strong'))
        self.assertFalse(self.user.check_password('Previous-Pass-2026!'))
        self.assertContains(Client().get(self.link(),secure=True),'został już wykorzystany')

    def test_invited_user_can_set_password_without_existing_usable_password(self):
        self.user.set_unusable_password();self.user.save(update_fields=['password'])
        self.reset()
        browser=Client();form_url=self.open_link(browser)
        self.assertEqual(browser.post(form_url,dict(new_password1='Invited-Password-2026!',new_password2='Invited-Password-2026!'),secure=True).status_code,302)
        self.user.refresh_from_db();self.assertTrue(self.user.check_password('Invited-Password-2026!'))

    def test_failed_delivery_and_missing_email_do_not_reset_password(self):
        before=self.user.password
        with patch('accounts.views.send_system_email',side_effect=TimeoutError):
            self.assertContains(self.reset(),'Nie udało się wysłać')
        self.user.refresh_from_db();self.assertEqual(self.user.password,before)
        self.user.email='';self.user.save(update_fields=['email'])
        self.assertContains(self.reset(),'Uzupełnij adres e-mail')
        self.user.refresh_from_db();self.assertEqual(self.user.password,before)

    def test_zero_messages_accepted_is_reported_as_failure(self):
        with patch('accounts.mail.send_mail',return_value=0):
            self.assertContains(self.reset(),'Nie udało się wysłać')

    def test_expiration_tampering_and_wrong_instance(self):
        generator=AccountAccessTokenGenerator('https://primary.example.test')
        now=datetime.now()
        with patch.object(generator,'_now',return_value=now):token=generator.make_token(self.user)
        self.assertTrue(generator.check_token(self.user,token))
        with patch.object(generator,'_now',return_value=now+timedelta(seconds=3601)):
            self.assertFalse(generator.check_token(self.user,token))
        self.assertFalse(generator.check_token(self.user,token+'bad'))
        self.assertFalse(AccountAccessTokenGenerator('https://secondary.example.test').check_token(self.user,token))

    def test_disabled_accounts_and_changed_email_invalidate_links(self):
        self.reset();link=self.link()
        self.user.is_active=False;self.user.save(update_fields=['is_active'])
        self.assertContains(Client().get(link,secure=True),'Link jest nieprawidłowy')
        count=len(mail.outbox)
        self.reset();self.assertEqual(len(mail.outbox),count)
        self.user.is_active=True;self.user.email='changed@example.com';self.user.save()
        self.assertContains(Client().get(link,secure=True),'Link jest nieprawidłowy')

    def test_confirmation_requires_csrf_and_rejects_weak_password(self):
        self.reset();browser=Client(enforce_csrf_checks=True,HTTP_ORIGIN='https://testserver');form_url=self.open_link(browser)
        self.assertEqual(browser.post(form_url,dict(new_password1='x',new_password2='x'),secure=True).status_code,403)
        response=browser.post(form_url,dict(new_password1='x',new_password2='x',csrfmiddlewaretoken=browser.cookies['csrftoken'].value),secure=True)
        self.assertEqual(response.status_code,200)
        self.user.refresh_from_db();self.assertTrue(self.user.check_password('Previous-Pass-2026!'))

    def test_two_open_forms_cannot_reuse_token_after_first_submission(self):
        self.reset();first=Client();second=Client()
        path1=self.open_link(first);path2=self.open_link(second)
        self.assertEqual(first.post(path1,dict(new_password1='First-Password-2026!',new_password2='First-Password-2026!'),secure=True).status_code,302)
        response=second.post(path2,dict(new_password1='Second-Password-2026!',new_password2='Second-Password-2026!'),secure=True)
        self.assertContains(response,'Link jest nieprawidłowy')
        self.user.refresh_from_db();self.assertTrue(self.user.check_password('First-Password-2026!'))

    def test_invalid_uid_is_handled_without_error(self):
        self.assertContains(Client().get(reverse('accounts:access-confirm',kwargs={'uidb64':'invalid','token':'bad'}),secure=True),'Link jest nieprawidłowy')

    def test_public_origin_must_match_this_instance(self):
        request=RequestFactory().get('/',HTTP_HOST='primary.example.test')
        self.assertEqual(instance_origin(request),'https://primary.example.test')
        with self.settings(LUPINE_PUBLIC_URL='https://secondary.example.test'):
            from django.core.exceptions import ImproperlyConfigured
            with self.assertRaises(ImproperlyConfigured):instance_origin(request)

    def test_creation_rolls_back_if_profile_save_fails(self):
        with patch('accounts.models.UserProfile.save',side_effect=RuntimeError('fixture-only')):
            with self.assertRaises(RuntimeError):
                self.client.post(reverse('accounts:user-create'),dict(username='rollback-user',email='rollback@example.com',role='user',is_active='true'))
        self.assertFalse(User.objects.filter(username='rollback-user').exists())
        self.assertEqual(len(mail.outbox),0)


class MailEnvironmentTests(SimpleTestCase):
    def test_brevo_credentials_are_read_from_environment(self):
        from config.mail_settings import environment_mail_settings
        with patch.dict(os.environ,{'EMAIL_HOST':'smtp-relay.brevo.com','EMAIL_HOST_USER':'test-user',
                'EMAIL_HOST_PASSWORD':'fixture-only','DEFAULT_FROM_EMAIL':'Lupine AMS <notify@example.com>'},clear=True):
            values=environment_mail_settings()
        self.assertEqual(values['EMAIL_PORT'],587)
        self.assertTrue(values['EMAIL_USE_TLS'])
        self.assertFalse(values['EMAIL_USE_SSL'])
        self.assertEqual(values['EMAIL_TIMEOUT'],10)
        self.assertEqual(values['EMAIL_HOST_PASSWORD'],'fixture-only')

    def test_missing_environment_keeps_existing_mail_configuration(self):
        from config.mail_settings import environment_mail_settings
        with patch.dict(os.environ,{},clear=True):
            self.assertEqual(environment_mail_settings(),{'EMAIL_TIMEOUT':10})


@skipUnless(connection.vendor=='postgresql','Requires actual row locks')
@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',LUPINE_PUBLIC_URL='',ALLOWED_HOSTS=['testserver'])
class ConcurrentAccessLinkTests(TransactionTestCase):
    def test_only_one_concurrent_submission_changes_password(self):
        from .access_links import access_link_email
        from .access_views import AccountAccessConfirmView
        user=User.objects.create_user(username='concurrent-link',email='concurrent@example.com',password='Previous-Pass-2026!')
        request=RequestFactory().get('/')
        _,body=access_link_email(request,user)
        path=urlsplit(re.search(r'https://[^\s]+/accounts/access/[^\s]+',body)[0]).path
        browsers=[Client(),Client()]
        for browser in browsers:
            response=browser.get(path,secure=True)
            self.assertEqual(response.status_code,302)
            self.assertEqual(browser.get(response.url,secure=True).status_code,200)
        clean_path=response.url
        barrier=Barrier(2)
        original=AccountAccessConfirmView.form_valid
        def simultaneous(view,form):
            barrier.wait(timeout=15)
            return original(view,form)
        def submit(index):
            close_old_connections()
            try:
                password=f'Concurrent-{index}-Password-2026!'
                return browsers[index].post(clean_path,dict(new_password1=password,new_password2=password),secure=True).status_code
            finally:close_old_connections()
        with patch.object(AccountAccessConfirmView,'form_valid',simultaneous):
            with ThreadPoolExecutor(max_workers=2) as executor:
                statuses=list(executor.map(submit,[0,1]))
        self.assertEqual(sorted(statuses),[200,302])
        user.refresh_from_db()
        self.assertEqual(sum(user.check_password(f'Concurrent-{i}-Password-2026!') for i in [0,1]),1)
