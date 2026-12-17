from django.conf import settings
from django.core.checks import Error, register


@register()
def edition_check(app_configs, **kwargs):
    edition = str(getattr(settings, "LUPINE_EDITION", "full") or "full").strip().lower()
    if edition not in {"lite", "full", "standard", "enterprise"}:
        return [Error("Nieznana edycja AMS. Wybierz lite, standard (alias full) lub enterprise.", id="locations.E001")]
    return []
