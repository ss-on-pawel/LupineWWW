from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.conf import settings


class OrganizationSettings(models.Model):
    full_name = models.CharField(max_length=255, blank=True, verbose_name="Pełna nazwa organizacji")
    short_name = models.CharField(max_length=64, blank=True, verbose_name="Krótka nazwa / skrót")
    report_footer = models.TextField(blank=True, verbose_name="Stopka raportów i dokumentów")

    class Meta:
        verbose_name = "Dane organizacji"
        verbose_name_plural = "Dane organizacji"

    def __str__(self) -> str:
        return self.short_name or "Organizacja"

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    @classmethod
    def get(cls) -> "OrganizationSettings":
        obj, _ = cls.objects.get_or_create(pk=1, defaults={"full_name": "", "short_name": "", "report_footer": ""})
        return obj


class Location(models.Model):
    name = models.CharField(max_length=255, verbose_name="Nazwa")
    code = models.CharField(
        max_length=120,
        unique=True,
        blank=True,
        editable=True,
        verbose_name="Kod",
    )
    parent = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="children",
        verbose_name="Lokalizacja nadrzędna",
    )
    is_active = models.BooleanField(default=True, verbose_name="Aktywna")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Data utworzenia")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="Data aktualizacji")

    class Meta:
        ordering = ["name", "id"]
        verbose_name = "Lokalizacja"
        verbose_name_plural = "Lokalizacje"
        constraints = [
            models.UniqueConstraint(
                fields=["parent", "name"],
                name="location_unique_name_per_parent",
            ),
        ]
        indexes = [
            models.Index(fields=["parent", "name"], name="location_parent_name_idx"),
            models.Index(fields=["is_active", "name"], name="location_active_name_idx"),
        ]

    def __str__(self) -> str:
        return self.path

    @property
    def parent_name(self) -> str:
        return self.parent.name if self.parent else "—"

    @property
    def path(self) -> str:
        return " / ".join(self.get_ancestors(include_self=True))

    def get_ancestors(self, include_self=False) -> list[str]:
        nodes: list[str] = []
        current = self if include_self else self.parent
        while current is not None:
            nodes.append(current.name)
            current = current.parent
        return list(reversed(nodes))

    def clean(self):
        from assets.scan_codes import validate_scan_code
        try:
            validate_scan_code(self.code, kind='location', owner_id=self.pk)
        except ValidationError as error:
            raise ValidationError({'code': error.messages})
        sibling_query = type(self).objects.filter(name=self.name)
        if self.parent_id is None:
            sibling_query = sibling_query.filter(parent__isnull=True)
        else:
            sibling_query = sibling_query.filter(parent=self.parent)

        if self.pk:
            sibling_query = sibling_query.exclude(pk=self.pk)

        if sibling_query.exists():
            raise ValidationError(
                {"name": "Lokalizacja o tej nazwie już istnieje w tym samym miejscu struktury."}
            )

    @transaction.atomic
    def save(self, *args, **kwargs):
        is_new = self.pk is None
        if not is_new:
            type(self).objects.select_for_update().filter(pk=self.pk).first()
        previous = type(self).objects.filter(pk=self.pk).values('name', 'parent_id').first() if not is_new else None
        fields = kwargs.get('update_fields')
        moving = previous and previous['parent_id'] != self.parent_id and (fields is None or 'parent' in fields or 'parent_id' in fields)
        if moving and BranchProfile.objects.filter(location_id=self.pk).exists():
            raise ValidationError("Reorganizacja filii wymaga osobnego uzgodnienia. Zachowaj jej lokalizację nadrzędną.")
        if is_new and not self.code:
            from .codes import save_with_automatic_code
            return save_with_automatic_code(self, args, kwargs)
        if not kwargs.get("update_fields"):
            self.full_clean()
        super().save(*args, **kwargs)
        changed_fields = kwargs.get('update_fields')
        renamed = previous and previous['name'] != self.name and (changed_fields is None or 'name' in changed_fields)
        moved = previous and previous['parent_id'] != self.parent_id and (changed_fields is None or 'parent' in changed_fields or 'parent_id' in changed_fields)
        if renamed or moved:
            # Derived current paths only. Never rewrite snapshots or old documents.
            from assets.models import Asset
            from inventory.services import _build_location_paths, _get_location_subtree_ids
            nodes = {pk: (name, parent) for pk, name, parent in
                     type(self).objects.values_list('id', 'name', 'parent_id')}
            descendants = _get_location_subtree_ids([self], nodes=nodes)
            paths = _build_location_paths(nodes, descendants)
            for pk in descendants:
                Asset.objects.filter(location_fk_id=pk).update(location=paths[pk])


class BranchProfile(models.Model):
    location = models.OneToOneField(Location, on_delete=models.PROTECT, related_name="branch_profile")
    country_code = models.CharField("Kod kraju ISO", max_length=2, blank=True)
    city = models.CharField("Miasto", max_length=120, blank=True)
    address = models.CharField("Adres", max_length=255, blank=True)
    timezone = models.CharField("Strefa czasowa IANA", max_length=64, blank=True)
    contact = models.CharField("Kontakt służbowy", max_length=255, blank=True)
    description = models.TextField("Opis", blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    def clean(self):
        import re
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
        if self.country_code and not re.fullmatch(r"[A-Z]{2}", self.country_code):
            raise ValidationError({"country_code": "Podaj dwuliterowy kod kraju, np. PL."})
        if self.timezone:
            try:
                ZoneInfo(self.timezone)
            except (ZoneInfoNotFoundError, ValueError):
                raise ValidationError({"timezone": "Nieprawidłowa strefa IANA, np. Europe/Warsaw."})

    @transaction.atomic
    def save(self, *args, **kwargs):
        if self.location_id:
            self.location = Location.objects.select_for_update().get(pk=self.location_id)
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return self.location.name


class BranchRevision(models.Model):
    branch = models.ForeignKey(BranchProfile, on_delete=models.PROTECT, related_name="revisions")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)
    changes = models.JSONField(default=dict)
