from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from reportlab.graphics.barcode.code128 import Code128

from .labels import _label_name, generate_labels_pdf
from django.contrib.auth import get_user_model
from django.test import TestCase as DjangoTestCase, override_settings
from django.urls import reverse

from .models import Asset


class ImportedShortNameLabelTests(TestCase):
    def asset(self, description):
        return SimpleNamespace(name="Pełna nazwa kartoteki", description=description,
                               barcode=" 00012/ABC ", inventory_number="INW/00001/2026")

    def test_import_metadata_takes_precedence_over_free_text(self):
        asset = self.asset("nazwa skrócona: BŁĘDNY OPIS\n"
                           "[Dane ze starego programu Organizacja testowa]\n"
                           "nazwa skrócona : KRZESŁO\nGRUPY: I")
        self.assertEqual(_label_name(asset, "imported_short_name"), "KRZESŁO")
        self.assertEqual(_label_name(asset, "name"), asset.name)

    def test_empty_short_name_does_not_consume_the_next_field(self):
        asset = self.asset("[Dane ze starego programu Organizacja testowa]\n"
                           "nazwa skrócona :   \nGRUPY: IX")
        self.assertEqual(_label_name(asset, "imported_short_name"), asset.name)

    def test_free_description_is_not_an_imported_short_name(self):
        self.assertEqual(_label_name(self.asset("nazwa skrócona: PRZYKŁAD"), "imported_short_name"),
                         "Pełna nazwa kartoteki")

    def test_last_import_block_and_windows_newlines(self):
        asset = self.asset("[Dane ze starego programu Inny klient]\r\n"
                           "nazwa skrócona: STARA\r\n"
                           "[Dane ze starego programu Organizacja testowa]\r\n"
                           "NAZWA SKRÓCONA :  NOWA  \r\nGRUPY: X")
        self.assertEqual(_label_name(asset, "imported_short_name"), "NOWA")

    def test_render_preserves_raw_barcode_and_source_asset(self):
        asset = self.asset("[Dane ze starego programu Organizacja testowa]\n"
                           "nazwa skrócona: KRZESŁO")
        before = vars(asset).copy()
        with patch("assets.labels.Code128", wraps=Code128) as barcode:
            generate_labels_pdf([asset], "Organizacja testowa", layout="asset-50x30", name_source="imported_short_name")
        self.assertEqual(barcode.call_args.args[0], " 00012/ABC ")
        self.assertEqual(vars(asset), before)

    def test_invalid_configuration_fails_explicitly(self):
        with self.assertRaises(ValueError):
            generate_labels_pdf([], "Test", name_source="typo")


class ConfiguredLabelEndpointTests(DjangoTestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser('label-profile-admin', password='synthetic-only')
        self.asset = Asset.objects.create(name='Pełna nazwa', barcode='TEST00001', inventory_number='INW0001',
                                         description='[Dane ze starego programu Test]\nnazwa skrócona: SZAFA')
        self.client.force_login(self.user)

    @override_settings(ASSET_LABEL_LAYOUT='asset-50x30', ASSET_LABEL_NAME_SOURCE='imported_short_name')
    def test_selected_client_profile_reaches_generator(self):
        with patch('assets.labels.generate_labels_pdf', wraps=generate_labels_pdf) as generator:
            response = self.client.get(reverse('assets:labels-pdf'), {'ids': self.asset.pk})
            self.assertEqual(response.status_code, 200)
            self.assertTrue(b''.join(response.streaming_content).startswith(b'%PDF'))
        self.assertEqual(generator.call_args.kwargs, {'layout': 'asset-50x30', 'name_source': 'imported_short_name'})

    def test_unconfigured_client_keeps_the_existing_profile(self):
        with patch('assets.labels.generate_labels_pdf', wraps=generate_labels_pdf) as generator:
            response = self.client.get(reverse('assets:labels-pdf'), {'ids': self.asset.pk})
            self.assertEqual(response.status_code, 200)
            b''.join(response.streaming_content)
        self.assertEqual(generator.call_args.kwargs, {'layout': 'standard', 'name_source': 'name'})
