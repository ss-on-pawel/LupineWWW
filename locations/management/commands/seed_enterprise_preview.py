from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from assets.models import Asset
from inventory.services import start_inventory_session
from locations.models import BranchProfile, Location


class Command(BaseCommand):
    help = 'Create only synthetic local branch examples; requires explicit preview settings.'

    @transaction.atomic
    def handle(self, *args, **options):
        from pathlib import Path
        expected = settings.BASE_DIR.parent / 'enterprise-stage-1' / 'local-preview.sqlite3'
        if not getattr(settings, 'LUPINE_SYNTHETIC_PREVIEW', False) or settings.DATABASES['default']['ENGINE'] != 'django.db.backends.sqlite3' or Path(settings.DATABASES['default']['NAME']).resolve() != expected.resolve():
            raise CommandError('Polecenie działa wyłącznie z lokalną bazą enterprise_preview_settings.')
        User = get_user_model()
        user, _ = User.objects.get_or_create(username='preview-admin', defaults={'is_superuser': True, 'is_staff': True})
        # No published login password: preview authentication uses a local test session.
        user.set_unusable_password()
        user.save()
        roots = []
        for name, code, country, city in [('Filia Alfa', 'DEMO-F01', 'DE', 'Berlin'), ('Filia Beta', 'DEMO-F02', 'FR', 'Paryż'), ('Filia Pusta', 'DEMO-F03', '', '')]:
            root, _ = Location.objects.get_or_create(code=code, defaults={'name': name})
            BranchProfile.objects.get_or_create(location=root, defaults={'country_code': country, 'city': city})
            roots.append(root)
        room, _ = Location.objects.get_or_create(code='DEMO-L01', defaults={'name': 'Sala 1', 'parent': roots[0]})
        for code, name, loc in [('DEMO-A01', 'Laptop szkolny', room), ('DEMO-A02', 'Projektor', room), ('DEMO-A03', 'Szafa', roots[0]), ('DEMO-A04', 'Drukarka', roots[1])]:
            Asset.objects.get_or_create(barcode=code, defaults={'name': name, 'location_fk': loc})
        if not roots[0].inventory_sessions.filter(status='active').exists():
            start_inventory_session(created_by=user, root_locations=[roots[0]],
                                    asset_types=list(Asset.objects.values_list('asset_type', flat=True).distinct()))
        self.stdout.write(self.style.SUCCESS('Syntetyczne dane podglądu gotowe. Bez hasła do logowania.'))
