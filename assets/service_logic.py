"""Domain rules shared by UI, approval replay and scheduler."""
import calendar
from datetime import timedelta

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from accounts.utils import get_accessible_location_ids
from .service_models import ServicePlan, ServiceOccurrence, ServiceCompletion, ServiceEvent

OPEN_STATUSES = ['open', 'scheduled', 'in_progress']


def eligible_recipient(user, asset):
    if not user or not user.is_active:
        return False
    from config.features import get_product_edition
    profile = getattr(user, 'profile', None)
    if get_product_edition() == 'lite' or not profile or profile.interface_mode not in {'full', 'enterprise'}:
        return False
    allowed = get_accessible_location_ids(user)
    return allowed is None or asset.location_fk_id in allowed


def shifted(anchor, unit, interval, multiplier=1):
    amount = interval * multiplier
    if unit == 'days':
        return anchor + timedelta(days=amount)
    if unit == 'weeks':
        return anchor + timedelta(weeks=amount)
    if unit in {'months', 'years'}:
        months = anchor.year * 12 + anchor.month - 1 + amount * (12 if unit == 'years' else 1)
        year, month = divmod(months, 12)
        month += 1
        return anchor.replace(year=year, month=month, day=min(anchor.day, calendar.monthrange(year, month)[1]))
    raise ValidationError('Plan jednorazowy nie ma kolejnego terminu.')


def month_end(value):
    return value.replace(day=calendar.monthrange(value.year, value.month)[1])


def make_occurrence(plan, sequence, due):
    if plan.month_precision:
        due = month_end(due)
    return ServiceOccurrence.objects.get_or_create(plan=plan, sequence=sequence, defaults={
        'due_date': due, 'month_precision': plan.month_precision,
        'location_snapshot': str(plan.asset.location_fk or plan.asset.location or ''),
        'coordinator_snapshot': plan.coordinator.get_username(),
    })[0]


def log_event(plan, actor, action, detail, occurrence=None):
    return ServiceEvent.objects.create(plan=plan, actor=actor, action=action, detail=detail, occurrence=occurrence)


@transaction.atomic
def generate_fixed(plan, today=None):
    """Keep every missed fixed obligation, plus the next one; bounded catch-up."""
    today = today or timezone.localdate()
    plan = ServicePlan.objects.select_for_update(of=('self',)).select_related('asset', 'coordinator').get(pk=plan.pk)
    if not plan.active or not plan.asset.is_active or plan.asset.status != 'active':
        return 0
    last = plan.occurrences.order_by('-sequence').first()
    if not last:
        last = make_occurrence(plan, 0, plan.first_due)
    if plan.unit == 'once' or plan.basis != 'fixed':
        return 0
    count = 0
    while last.due_date <= today and count < 366:
        due = shifted(plan.first_due, plan.unit, plan.interval, last.sequence + 1)
        last = make_occurrence(plan, last.sequence + 1, due)
        count += 1
    return count


@transaction.atomic
def complete_occurrence(occurrence, data, actor):
    # Lock plan first, matching scheduler order; request middleware locks assets first.
    plan = ServicePlan.objects.select_for_update(of=('self',)).select_related('asset', 'coordinator').get(pk=occurrence.plan_id)
    occurrence = ServiceOccurrence.objects.select_for_update().get(pk=occurrence.pk)
    existing = ServiceCompletion.objects.filter(request_id=data['request_id']).first()
    if existing:
        if existing.occurrence_id != occurrence.pk or existing.recorded_by_id != actor.pk:
            raise ValidationError('Identyfikator wykonania został już wykorzystany.')
        if any(getattr(existing, key) != data.get(key) for key in ('performed_on', 'executor', 'result', 'notes', 'protocol', 'next_due')):
            raise ValidationError('Ponowienie zawiera inne dane niż zapisane wykonanie.')
        return existing
    if occurrence.status not in OPEN_STATUSES:
        raise ValidationError('Ten obowiązek został już zamknięty.')
    if not plan.active or not plan.asset.is_active or plan.asset.status != 'active':
        raise ValidationError('Plan wstrzymany lub urządzenie nieaktywne. Najpierw wyjaśnij stan.')
    positive = data['result'] == 'positive'
    if positive and plan.protocol_required and not data.get('protocol'):
        raise ValidationError('Do zamknięcia wymagany jest protokół w załącznikach kartoteki.')
    if data.get('protocol') and data['protocol'].asset_id != plan.asset_id:
        raise ValidationError('Protokół musi należeć do tej kartoteki.')
    completion = ServiceCompletion.objects.create(occurrence=occurrence, recorded_by=actor,
        **{key: data.get(key) for key in ('performed_on', 'executor', 'result', 'notes', 'protocol', 'next_due', 'request_id')})
    log_event(plan, actor, 'completion', f'{completion.get_result_display()}; wykonano {completion.performed_on}; {completion.executor}; {completion.notes}', occurrence)
    if positive:
        occurrence.status = 'done'
        occurrence.save(update_fields=['status', 'updated_at'])
        if data.get('next_due'):
            # An explicit next deadline is attached to a one-off successor. It does
            # not silently move already generated fixed obligations or their anchor.
            log_event(plan, actor, 'next_due', f'Następny termin z dokumentu: {data["next_due"]}.', occurrence)
        if plan.unit != 'once' and plan.basis == 'completion':
            due = data.get('next_due') or shifted(completion.performed_on, plan.unit, plan.interval)
            make_occurrence(plan, occurrence.sequence + 1, due)
        elif plan.unit == 'once' and data.get('next_due'):
            make_occurrence(plan, occurrence.sequence + 1, data['next_due'])
    return completion
