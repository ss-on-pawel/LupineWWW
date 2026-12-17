"""Calendar service planning. Existing AssetServiceAlert records remain independent."""
import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone


class ServicePlan(models.Model):
    class Kind(models.TextChoices):
        FORMAL = 'formal', 'Obowiązkowy / formalny'
        MANUFACTURER = 'manufacturer', 'Zalecenie producenta'
        WARRANTY = 'warranty', 'Warunek gwarancji'
        INTERNAL = 'internal', 'Wewnętrzny'

    class Unit(models.TextChoices):
        ONCE = 'once', 'Jednorazowo'
        DAYS = 'days', 'Dni'
        WEEKS = 'weeks', 'Tygodnie'
        MONTHS = 'months', 'Miesiące'
        YEARS = 'years', 'Lata'

    class Basis(models.TextChoices):
        FIXED = 'fixed', 'Stały harmonogram'
        COMPLETION = 'completion', 'Od daty wykonania'

    asset = models.ForeignKey('assets.Asset', on_delete=models.PROTECT, related_name='service_plans')
    title = models.CharField('Nazwa czynności', max_length=255)
    kind = models.CharField('Rodzaj', max_length=20, choices=Kind.choices, default=Kind.INTERNAL)
    requirement = models.TextField('Podstawa / wymagania', blank=True, max_length=5000)
    coordinator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='coordinated_service_plans', verbose_name='Koordynator')
    first_due = models.DateField('Pierwszy termin')
    month_precision = models.BooleanField('Termin określony jako miesiąc i rok', default=False)
    unit = models.CharField('Powtarzanie', max_length=12, choices=Unit.choices, default=Unit.ONCE)
    interval = models.PositiveSmallIntegerField('Co ile', default=1)
    basis = models.CharField('Sposób wyznaczania', max_length=12, choices=Basis.choices, default=Basis.FIXED)
    protocol_required = models.BooleanField('Protokół wymagany do zamknięcia', default=True)
    email_enabled = models.BooleanField('Przypomnienia e-mail', default=False)
    reminder_days = models.CharField('Dni przed terminem', max_length=100, default='30,14,7,1,0')
    active = models.BooleanField(default=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['title', 'pk']
        constraints = [models.CheckConstraint(condition=models.Q(interval__gte=1), name='service_plan_positive_interval')]

    def __str__(self):
        return self.title


class ServiceOccurrence(models.Model):
    class Status(models.TextChoices):
        OPEN = 'open', 'Do wykonania'
        SCHEDULED = 'scheduled', 'Zaplanowany'
        IN_PROGRESS = 'in_progress', 'W realizacji'
        DONE = 'done', 'Wykonany'
        CANCELLED = 'cancelled', 'Anulowany'

    plan = models.ForeignKey(ServicePlan, on_delete=models.PROTECT, related_name='occurrences')
    sequence = models.PositiveIntegerField(default=0)
    due_date = models.DateField('Termin obowiązku', db_index=True)
    month_precision = models.BooleanField(default=False)
    visit_date = models.DateField('Planowana wizyta', null=True, blank=True)
    status = models.CharField('Status', max_length=16, choices=Status.choices, default=Status.OPEN, db_index=True)
    executor = models.CharField('Wykonawca', max_length=255, blank=True)
    notes = models.TextField('Uwagi', blank=True)
    location_snapshot = models.CharField(max_length=500, blank=True)
    coordinator_snapshot = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['due_date', 'pk']
        constraints = [models.UniqueConstraint(fields=['plan', 'sequence'], name='service_plan_occurrence_sequence')]

    @property
    def overdue(self):
        return self.status not in {'done', 'cancelled'} and self.due_date < timezone.localdate()

    @property
    def due_label(self):
        return self.due_date.strftime('%m.%Y' if self.month_precision else '%d.%m.%Y')


class ServiceCompletion(models.Model):
    class Result(models.TextChoices):
        POSITIVE = 'positive', 'Pozytywny'
        NEGATIVE = 'negative', 'Negatywny — obowiązek pozostaje otwarty'
        CONDITIONAL = 'conditional', 'Warunkowy — obowiązek pozostaje otwarty'

    occurrence = models.ForeignKey(ServiceOccurrence, on_delete=models.PROTECT, related_name='completions')
    performed_on = models.DateField('Data wykonania')
    executor = models.CharField('Wykonawca', max_length=255)
    result = models.CharField('Wynik', max_length=16, choices=Result.choices)
    notes = models.TextField('Wynik / uwagi', max_length=5000)
    protocol = models.ForeignKey('assets.AssetAttachment', null=True, blank=True, on_delete=models.PROTECT, related_name='service_completions', verbose_name='Protokół z załączników kartoteki')
    next_due = models.DateField('Następny termin z dokumentu', null=True, blank=True)
    request_id = models.UUIDField(default=uuid.uuid4, unique=True)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name='+')
    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-recorded_at', '-pk']


class ServiceEvent(models.Model):
    plan = models.ForeignKey(ServicePlan, on_delete=models.PROTECT, related_name='events')
    occurrence = models.ForeignKey(ServiceOccurrence, null=True, on_delete=models.PROTECT)
    action = models.CharField(max_length=30)
    detail = models.TextField()
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-pk']


class ServiceNotificationDelivery(models.Model):
    recipient = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    day = models.DateField()
    status = models.CharField(max_length=16, default='pending')
    occurrence_ids = models.JSONField(default=list)
    attempts = models.PositiveSmallIntegerField(default=0)
    last_attempt = models.DateTimeField(null=True)
    sent_at = models.DateTimeField(null=True)
    error = models.CharField(max_length=255, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['recipient', 'day'], name='service_daily_digest_unique')]


class ServiceSchedulerRun(models.Model):
    started_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True)
    summary = models.JSONField(default=dict)
