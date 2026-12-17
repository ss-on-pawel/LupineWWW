import csv
import io
from decimal import Decimal

from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from users.models import User
from .csv_utils import safe_csv_value
from .models import Asset


class CsvValuesTests(SimpleTestCase):
    def test_untrusted_text_is_literal_and_numbers_remain_numbers(self):
        for text in ('=1+1', '+SUM(A1)', '-1+1', '@SUM(A1)', ' \t=1', '\r\n+1'):
            with self.subTest(text=text):
                self.assertEqual(safe_csv_value(text), "'" + text)
        for value in (0, -12, Decimal('-1.25'), 'Zwykły tekst', "'=1"):
            self.assertEqual(safe_csv_value(value), value)
        self.assertEqual(safe_csv_value(None), '')


class CsvExportTests(TestCase):
    def test_both_exports_escape_formula_names_without_changing_asset(self):
        actor = User.objects.create_superuser(username='csv-auditor')
        asset = Asset.objects.create(name=' \t=1+1', barcode='CSV-SECURITY', asset_type='fixed')
        self.client.force_login(actor)
        for name in ('assets:api-export', 'assets:catalog-export'):
            with self.subTest(export=name):
                response = self.client.get(reverse(name), {'columns': 'name'})
                self.assertEqual(response.status_code, 200)
                body = b''.join(response.streaming_content) if response.streaming else response.content
                rows = list(csv.reader(io.StringIO(body.decode('utf-8-sig')), delimiter=';'))
                self.assertTrue(any("' \t=1+1" in row for row in rows))
        asset.refresh_from_db()
        self.assertEqual(asset.name, ' \t=1+1')
