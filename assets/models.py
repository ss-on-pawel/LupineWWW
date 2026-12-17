import os
import uuid
from decimal import Decimal, ROUND_HALF_UP

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.utils import timezone


def _attachment_upload_path(instance, filename):
    basename = os.path.basename(filename)
    prefix = uuid.uuid4().hex[:8]
    return f"assets/attachments/{instance.asset_id}/{prefix}_{basename}"


class Asset(models.Model):
    class AssetType(models.TextChoices):
        FIXED = "fixed", "Środek trwały"
        LOW_VALUE = "low_value", "Wyposażenie / niskocenne"
        INTANGIBLE = "intangible", "WNiP"
        QUANTITY = "quantity", "Ilościówka"
        OTHER = "other", "Inne"

    class Status(models.TextChoices):
        ACTIVE = "active", "Aktywny"
        INACTIVE = "inactive", "Nieaktywny"
        LIQUIDATED = "liquidated", "Wycofany"

    class TechnicalCondition(models.TextChoices):
        NEW = "new", "Nowy"
        VERY_GOOD = "very_good", "Bardzo dobry"
        GOOD = "good", "Dobry"
        AVERAGE = "average", "Średni"
        POOR = "poor", "Słaby"
        DAMAGED = "damaged", "Uszkodzony"

    name = models.CharField(max_length=255, verbose_name="Nazwa")
    inventory_number = models.CharField(
        max_length=100,
        blank=True,
        verbose_name="Numer inwentarzowy",
    )
    asset_type = models.CharField(
        max_length=32,
        choices=AssetType.choices,
        blank=True,
        db_index=True,
        verbose_name="Rodzaj",
    )
    asset_type_ref = models.ForeignKey(
        "assets.AssetTypeDictionary",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="assets",
        verbose_name="Rodzaj (słownik)",
    )
    record_quantity = models.PositiveIntegerField(default=1, verbose_name="Ilość ewidencyjna")
    current_quantity = models.PositiveIntegerField(default=1, db_index=True, verbose_name="Aktualna ilość")
    category = models.CharField(
        max_length=120,
        blank=True,
        db_index=True,
        verbose_name="Kategoria",
    )
    manufacturer = models.CharField(
        max_length=120,
        blank=True,
        db_index=True,
        verbose_name="Producent",
    )
    model = models.CharField(max_length=120, blank=True, verbose_name="Model")
    serial_number = models.CharField(
        max_length=120,
        blank=True,
        db_index=True,
        verbose_name="Numer seryjny",
    )
    barcode = models.CharField(
        max_length=120,
        verbose_name="Kod kreskowy",
    )
    is_catalogued = models.BooleanField(default=False, db_index=True, verbose_name="Katalogowany",
        help_text="Etykieta przechowywana w segregatorze zamiast na przedmiocie.")
    description = models.TextField(blank=True, verbose_name="Opis")
    purchase_date = models.DateField(
        null=True,
        blank=True,
        db_index=True,
        verbose_name="Data zakupu",
    )
    commissioning_date = models.DateField(
        null=True,
        blank=True,
        db_index=True,
        verbose_name="Data przyjęcia do użytkowania",
    )
    purchase_value = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
        verbose_name="Wartość zakupu",
    )
    ot_document_number = models.CharField(
        max_length=120, blank=True, db_index=True, verbose_name="Dokument OT",
    )
    invoice_number = models.CharField(
        max_length=120,
        blank=True,
        db_index=True,
        verbose_name="Nr dokumentu",
    )
    external_id = models.CharField(
        max_length=120,
        blank=True,
        db_index=True,
        verbose_name="Identyfikator zewnętrzny",
    )
    cost_center = models.CharField(
        max_length=120,
        blank=True,
        db_index=True,
        verbose_name="MPK / centrum kosztów",
    )
    organizational_unit = models.CharField(
        max_length=120,
        blank=True,
        db_index=True,
        verbose_name="Jednostka organizacyjna",
    )
    department = models.CharField(
        max_length=120,
        blank=True,
        db_index=True,
        verbose_name="Dział",
    )
    location = models.CharField(
        max_length=120,
        blank=True,
        db_index=True,
        verbose_name="Lokalizacja",
    )
    location_fk = models.ForeignKey(
        "locations.Location",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="assets",
        verbose_name="Lokalizacja relacyjna",
    )
    room = models.CharField(max_length=60, blank=True, verbose_name="Pomieszczenie")
    responsible_person = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="responsible_assets",
        verbose_name="Osoba odpowiedzialna",
    )
    current_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="used_assets",
        verbose_name="Aktualny użytkownik",
    )
    status = models.CharField(
        max_length=30,
        choices=Status.choices,
        default=Status.ACTIVE,
        db_index=True,
        verbose_name="Status",
    )
    technical_condition = models.CharField(
        max_length=20,
        choices=TechnicalCondition.choices,
        default=TechnicalCondition.GOOD,
        db_index=True,
        verbose_name="Stan techniczny",
    )
    last_inventory_date = models.DateField(
        null=True,
        blank=True,
        db_index=True,
        verbose_name="Data ostatniej inwentaryzacji",
    )
    last_inventory_quantity = models.PositiveIntegerField(
        null=True,
        blank=True,
        db_index=True,
        verbose_name="Ilość z ostatniej inwentaryzacji",
    )
    last_inventory_session = models.ForeignKey(
        "inventory.InventorySession",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="applied_assets",
        verbose_name="Sesja ostatniej inwentaryzacji",
    )
    last_inventory_at = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
        verbose_name="Data naniesienia ostatniej inwentaryzacji",
    )
    next_review_date = models.DateField(
        null=True,
        blank=True,
        db_index=True,
        verbose_name="Data następnego przeglądu",
    )
    warranty_until = models.DateField(
        null=True,
        blank=True,
        db_index=True,
        verbose_name="Gwarancja do",
    )
    insurance_until = models.DateField(
        null=True,
        blank=True,
        db_index=True,
        verbose_name="Ubezpieczenie do",
    )
    is_active = models.BooleanField(default=True, verbose_name="Aktywny")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Data utworzenia")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="Data aktualizacji")

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Składnik majątku"
        verbose_name_plural = "Składniki majątku"
        indexes = [
            models.Index(fields=["name"], name="asset_name_idx"),
            models.Index(fields=["asset_type", "category"], name="asset_type_cat_idx"),
            models.Index(fields=["status", "technical_condition"], name="asset_status_cond_idx"),
            models.Index(fields=["organizational_unit", "department"], name="asset_org_dept_idx"),
            models.Index(fields=["location", "room"], name="asset_location_room_idx"),
            models.Index(fields=["manufacturer", "model"], name="asset_mfr_model_idx"),
            models.Index(fields=["is_active", "created_at"], name="asset_active_created_idx"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["barcode"],
                condition=~models.Q(barcode=""),
                name="asset_unique_non_empty_barcode",
                violation_error_message="Składnik o tym kodzie kreskowym już istnieje.",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.inventory_number})"

    @transaction.atomic
    def save(self, *args, **kwargs):
        if self.pk:
            # Serialize edits with collection membership and financial checks.
            type(self).objects.select_for_update().filter(pk=self.pk).exists()
        return self._save_asset(*args, **kwargs)

    def _save_asset(self, *args, **kwargs):
        synced_location_fields = self._sync_location_cache()
        synced_fields = self._sync_asset_type_fields()
        synced_active_fields = self._sync_active_from_status()
        update_fields = kwargs.get("update_fields")
        all_synced_fields = synced_fields | synced_location_fields | synced_active_fields
        if update_fields is not None and all_synced_fields:
            kwargs["update_fields"] = set(update_fields) | all_synced_fields
        from .collection_safety import validate_asset_set_state
        validate_asset_set_state(self, update_fields=kwargs.get("update_fields"))
        if self.ot_document_number and (update_fields is None or "ot_document_number" in update_fields):
            with transaction.atomic():
                previous = type(self).objects.filter(pk=self.pk).values_list("ot_document_number", flat=True).first() if self.pk else None
                super().save(*args, **kwargs)
                if previous != self.ot_document_number:
                    from .ot_numbering import reserve_ot_number
                    reserve_ot_number(self.ot_document_number, self.pk)
        else:
            super().save(*args, **kwargs)

    def _sync_active_from_status(self) -> set[str]:
        is_active = self.status != self.Status.LIQUIDATED
        if self.is_active == is_active:
            return set()
        self.is_active = is_active
        return {"is_active"}

    def _sync_location_cache(self) -> set[str]:
        if not self.location_fk_id:
            return set()
        location_path = self.location_fk.path
        if self.location == location_path:
            return set()
        self.location = location_path
        return {"location"}

    def _sync_asset_type_fields(self) -> set[str]:
        synced_fields = set()
        if self.asset_type:
            asset_type = self._get_asset_type_dictionary_by_code(self.asset_type)
            if asset_type is None:
                asset_type = self._get_asset_type_dictionary_by_code(Asset.AssetType.OTHER)
            if asset_type is not None:
                if self.asset_type != asset_type.code:
                    self.asset_type = asset_type.code
                    synced_fields.add("asset_type")
                if self.asset_type_ref_id != asset_type.pk:
                    self.asset_type_ref = asset_type
                    synced_fields.add("asset_type_ref")
            return synced_fields

        if self.asset_type_ref_id:
            if self.asset_type_ref.code != self.asset_type:
                self.asset_type = self.asset_type_ref.code
                synced_fields.add("asset_type")
        return synced_fields

    @staticmethod
    def _get_asset_type_dictionary_by_code(code):
        try:
            return AssetTypeDictionary.objects.get(code=code)
        except AssetTypeDictionary.DoesNotExist:
            return None


class ScanCode(models.Model):
    code = models.CharField(max_length=120, primary_key=True)
    asset_id = models.BigIntegerField(null=True, db_index=True)
    location_id = models.BigIntegerField(null=True, db_index=True)


class OtDocumentSequence(models.Model):
    year = models.PositiveSmallIntegerField(unique=True)
    next_number = models.PositiveBigIntegerField(default=1)


class OtDocumentNumber(models.Model):
    key = models.CharField(max_length=360, unique=True)
    asset = models.ForeignKey(Asset, on_delete=models.PROTECT)


class AssetTypeDictionary(models.Model):
    name = models.CharField(max_length=120, verbose_name="Nazwa")
    code = models.SlugField(max_length=64, unique=True, verbose_name="Kod")
    barcode_prefix = models.CharField(max_length=3, blank=True, verbose_name="Prefix kodu")
    is_quantity_based = models.BooleanField(default=False, verbose_name="Ilościowy")
    is_active = models.BooleanField(default=True, verbose_name="Aktywny")
    sort_order = models.PositiveIntegerField(default=0, verbose_name="Kolejność")
    is_system = models.BooleanField(default=False, verbose_name="Systemowy")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Data utworzenia")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="Data aktualizacji")

    class Meta:
        ordering = ["sort_order", "name"]
        verbose_name = "Rodzaj środka"
        verbose_name_plural = "Rodzaje środków"

    def __str__(self) -> str:
        return self.name

    def save(self, *args, **kwargs):
        self._validate_collection_quantity_type()
        if self.barcode_prefix:
            self.barcode_prefix = self.barcode_prefix.strip().upper()
        super().save(*args, **kwargs)

    def _validate_collection_quantity_type(self):
        if self.pk and self.is_quantity_based:
            from .collection_safety import strict_memberships
            if strict_memberships(Asset.objects.filter(asset_type_ref=self).values('pk')).exists():
                raise ValidationError({'is_quantity_based': 'Rodzaj jest używany w zestawie; nie można zmienić go na ilościowy.'})

    def clean(self):
        super().clean()
        self._validate_collection_quantity_type()
        prefix = (self.barcode_prefix or "").strip().upper()
        self.barcode_prefix = prefix
        if prefix and (len(prefix) not in {2, 3} or not all(ch.isdigit() or "A" <= ch <= "Z" for ch in prefix)):
            raise ValidationError({
                "barcode_prefix": "Prefix kodu musi miec 2-3 znaki i zawierac tylko wielkie litery oraz cyfry.",
            })


class AssetBarcodeSequence(models.Model):
    prefix = models.CharField(max_length=3, verbose_name="Prefix")
    year = models.PositiveSmallIntegerField(verbose_name="Rok")
    next_number = models.PositiveIntegerField(default=1, verbose_name="Następny numer")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Data utworzenia")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="Data aktualizacji")

    class Meta:
        ordering = ["prefix", "year"]
        verbose_name = "Licznik kodów kreskowych"
        verbose_name_plural = "Liczniki kodów kreskowych"
        constraints = [
            models.UniqueConstraint(
                fields=["prefix", "year"],
                name="asset_barcode_seq_unique_prefix_year",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.prefix}/{self.year}: {self.next_number}"


class AssetChangeRequest(models.Model):
    class Operation(models.TextChoices):
        CREATE = "create", "Create"
        UPDATE = "update", "Update"
        COMMAND = "command", "Zmiana danych"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"

    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="requested_asset_change_requests",
    )
    operation = models.CharField(max_length=20, choices=Operation.choices)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    asset = models.ForeignKey(
        Asset,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="change_requests",
    )
    payload = models.JSONField()
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="reviewed_asset_change_requests",
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_comment = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.operation} request by {self.requested_by} ({self.status})"


class ChangeRequestFile(models.Model):
    """Private proposal evidence; never exposed through MEDIA_URL or discarded on rejection."""
    change_request = models.ForeignKey(AssetChangeRequest, on_delete=models.PROTECT, related_name="proposal_files")
    field_name = models.CharField(max_length=100)
    original_filename = models.CharField(max_length=255)
    content_type = models.CharField(max_length=120, default="application/octet-stream")
    data = models.BinaryField()


class AssetHistoryEntry(models.Model):
    class EventType(models.TextChoices):
        CREATED = "created", "Created"
        UPDATED = "updated", "Updated"
        MOVED = "moved", "Moved"
        INVENTORY_APPLIED = "inventory_applied", "Inventory applied"
        WITHDRAWN = "withdrawn", "Withdrawn"
        RESTORED = "restored", "Restored"

    asset = models.ForeignKey(
        Asset,
        on_delete=models.CASCADE,
        related_name="history_entries",
        verbose_name="Środek",
    )
    occurred_at = models.DateTimeField(default=timezone.now, db_index=True, verbose_name="Czas")
    operator = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="asset_history_entries",
        verbose_name="Operator",
    )
    event_type = models.CharField(max_length=50, choices=EventType.choices, verbose_name="Typ zdarzenia")
    description = models.CharField(max_length=255, verbose_name="Opis")
    old_value = models.TextField(blank=True, verbose_name="Poprzednia wartość")
    new_value = models.TextField(blank=True, verbose_name="Nowa wartość")
    field_name = models.CharField(max_length=100, blank=True, verbose_name="Pole")
    source_object_type = models.CharField(max_length=100, blank=True, verbose_name="Typ źródła")
    source_object_id = models.PositiveBigIntegerField(null=True, blank=True, verbose_name="ID źródła")

    class Meta:
        ordering = ["-occurred_at", "-id"]
        verbose_name = "Wpis historii środka"
        verbose_name_plural = "Wpisy historii środków"

    def __str__(self) -> str:
        return f"{self.asset_id}: {self.description}"


class AssetAttachment(models.Model):
    class DocumentType(models.TextChoices):
        LT = "lt", "LT — Likwidacja"
        OT = "ot", "OT — Przyjęcie"

    asset = models.ForeignKey(
        Asset,
        on_delete=models.CASCADE,
        related_name="attachments",
        verbose_name="Środek",
    )
    file = models.FileField(upload_to=_attachment_upload_path, verbose_name="Plik")
    title = models.CharField(max_length=255, verbose_name="Tytuł")
    original_filename = models.CharField(max_length=255, verbose_name="Oryginalna nazwa pliku")
    content_type = models.CharField(max_length=120, verbose_name="Typ MIME")
    size_bytes = models.PositiveIntegerField(verbose_name="Rozmiar (bajty)")
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="uploaded_attachments",
        verbose_name="Dodany przez",
    )
    uploaded_at = models.DateTimeField(auto_now_add=True, verbose_name="Data dodania")
    document_type = models.CharField(
        max_length=20,
        choices=DocumentType.choices,
        blank=True,
        db_index=True,
        verbose_name="Typ dokumentu",
    )
    lt_document = models.ForeignKey('LtDocument', null=True, blank=True,
        on_delete=models.PROTECT, related_name='attachments')
    document_number = models.CharField(
        max_length=120, blank=True, db_index=True, verbose_name="Numer dokumentu",
    )
    date_of_action = models.DateField(
        null=True,
        blank=True,
        verbose_name="Data czynności",
    )
    is_system_generated = models.BooleanField(
        default=False,
        verbose_name="Wygenerowany przez system",
    )
    is_protected = models.BooleanField(
        default=False,
        verbose_name="Chroniony",
    )

    class Meta:
        ordering = ["-uploaded_at"]
        verbose_name = "Załącznik"
        verbose_name_plural = "Załączniki"

    def __str__(self) -> str:
        return f"{self.title} ({self.original_filename})"


class AssetDepreciationPlan(models.Model):
    MONEY_QUANT = Decimal("0.01")

    class Method(models.TextChoices):
        LINEAR = "linear", "Liniowa"
        ONE_TIME = "one_time", "Jednorazowa"

    asset = models.OneToOneField(
        Asset,
        on_delete=models.CASCADE,
        related_name="depreciation_plan",
        verbose_name="Środek",
    )
    enabled = models.BooleanField(default=False, verbose_name="Włączono naliczanie")
    method = models.CharField(
        max_length=20,
        choices=Method.choices,
        blank=True,
        verbose_name="Metoda",
    )
    kst_category = models.CharField(max_length=120, blank=True, verbose_name="KŚT")
    initial_value = models.DecimalField(
        max_digits=12, decimal_places=2,
        null=True, blank=True,
        verbose_name="Wartość początkowa (zł)",
    )
    residual_value = models.DecimalField(
        max_digits=12, decimal_places=2,
        null=True, blank=True,
        verbose_name="Wartość rezydualna (zł)",
    )
    depreciation_start_date = models.DateField(null=True, blank=True, verbose_name="Data rozpoczęcia")
    annual_rate_percent = models.DecimalField(
        max_digits=6, decimal_places=2,
        null=True, blank=True,
        verbose_name="Stawka roczna (%)",
    )
    useful_life_months = models.PositiveIntegerField(null=True, blank=True, verbose_name="Okres (miesiące)")
    monthly_depreciation_amount = models.DecimalField(
        max_digits=12, decimal_places=2,
        null=True, blank=True,
        verbose_name="Miesięczny odpis amortyzacyjny (zł)",
    )
    annual_depreciation_amount = models.DecimalField(
        max_digits=12, decimal_places=2,
        null=True, blank=True,
        verbose_name="Roczny odpis amortyzacyjny (zł)",
    )
    notes = models.TextField(blank=True, verbose_name="Uwagi")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Data utworzenia")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="Data aktualizacji")

    class Meta:
        verbose_name = "Plan amortyzacji"
        verbose_name_plural = "Plany amortyzacji"

    def __str__(self) -> str:
        return f"{self.asset}: plan amortyzacji"

    @transaction.atomic
    def save(self, *args, **kwargs):
        # A component cannot acquire a plan between membership validation and save.
        Asset.objects.select_for_update().get(pk=self.asset_id)
        from .collection_safety import validate_component_depreciation
        validate_component_depreciation(self.asset_id)
        return super().save(*args, **kwargs)

    def calculate_depreciation_amounts(self):
        """Return (monthly, annual) computed from current parameters, or (None, None) if data is insufficient."""
        if not self.enabled or self.initial_value is None:
            return None, None
        residual = self.residual_value or Decimal("0")
        base = self.initial_value - residual
        if base < 0:
            return None, None
        base = base.quantize(self.MONEY_QUANT, rounding=ROUND_HALF_UP)
        if self.method == self.Method.ONE_TIME:
            return base, base
        if self.method == self.Method.LINEAR and self.annual_rate_percent:
            annual = (base * self.annual_rate_percent / Decimal("100")).quantize(
                self.MONEY_QUANT, rounding=ROUND_HALF_UP
            )
            monthly = (annual / Decimal("12")).quantize(self.MONEY_QUANT, rounding=ROUND_HALF_UP)
            return monthly, annual
        return None, None


class AssetServiceAlert(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "active", "Aktywny"
        DONE = "done", "Wykonany"
        CANCELLED = "cancelled", "Anulowany"

    asset = models.ForeignKey(
        Asset,
        on_delete=models.CASCADE,
        related_name="service_alerts",
        verbose_name="Środek",
    )
    reason = models.CharField(max_length=500, verbose_name="Powód / opis")
    alert_date = models.DateField(db_index=True, verbose_name="Data alertu")
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.ACTIVE,
        db_index=True,
        verbose_name="Status",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
        verbose_name="Utworzony przez",
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Data utworzenia")
    resolved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
        verbose_name="Zamknięty przez",
    )
    resolved_at = models.DateTimeField(null=True, blank=True, verbose_name="Data zamknięcia")

    class Meta:
        ordering = ["alert_date", "created_at"]
        verbose_name = "Alert serwisowy"
        verbose_name_plural = "Alerty serwisowe"

    def __str__(self) -> str:
        return f"{self.asset_id}: {self.reason[:60]} ({self.alert_date})"


class AssetWithdrawal(models.Model):
    class Method(models.TextChoices):
        SALE = "sale", "Sprzedaż"
        TRANSFER = "transfer", "Przekazanie"
        LIQUIDATION = "liquidation", "Likwidacja"
        OTHER = "other", "Inny"
        UNKNOWN = "unknown", "Nieustalony / dane historyczne"

    asset = models.ForeignKey(Asset, on_delete=models.CASCADE, related_name="withdrawals")
    method = models.CharField(max_length=20, choices=Method.choices)
    action_date = models.DateField(null=True, blank=True)
    notes = models.TextField(blank=True)
    document_number = models.CharField(max_length=120, blank=True)
    quantity = models.PositiveIntegerField(null=True, blank=True)
    quantity_before = models.PositiveIntegerField(null=True, blank=True)
    quantity_after = models.PositiveIntegerField(null=True, blank=True)
    is_full = models.BooleanField(default=True)
    is_historical = models.BooleanField(default=False)
    operator = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    registered_at = models.DateTimeField(default=timezone.now)
    request_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    source_reference = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["-registered_at", "-pk"]


def _lt_document_path(instance, filename):
    return f"documents/lt/{uuid.uuid4().hex}.pdf"


class LtDocumentSequence(models.Model):
    year = models.PositiveSmallIntegerField(unique=True)
    next_number = models.PositiveIntegerField(default=1)


class LtDocument(models.Model):
    number = models.CharField(max_length=120, unique=True)
    year = models.PositiveSmallIntegerField()
    sequence = models.PositiveIntegerField()
    file = models.FileField(upload_to=_lt_document_path)
    date_of_action = models.DateField()
    issued_by = models.ForeignKey('users.User', null=True, on_delete=models.SET_NULL)
    asset_ids = models.JSONField(default=list)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['year', 'sequence'], name='lt_document_year_sequence_unique')]


class AssetImportReceipt(models.Model):
    source_sha256 = models.CharField(max_length=64)
    root_id_snapshot = models.PositiveBigIntegerField()
    asset_type_id_snapshot = models.PositiveBigIntegerField()
    report = models.JSONField(default=dict)
    created_by = models.ForeignKey('users.User', null=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['source_sha256','root_id_snapshot','asset_type_id_snapshot'], name='asset_import_receipt_unique_source')]

# Collection models are imported here for Django model discovery.
from .collection_models import AssetCollection, AssetCollectionMembership, AssetCollectionEvent
from .service_models import ServicePlan, ServiceOccurrence, ServiceCompletion, ServiceEvent, ServiceNotificationDelivery, ServiceSchedulerRun
