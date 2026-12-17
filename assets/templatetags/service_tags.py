from datetime import timedelta

from django import template
from django.utils import timezone

from accounts.utils import get_accessible_location_ids
from assets.service_models import ServiceOccurrence

register = template.Library()


@register.simple_tag(takes_context=True)
def service_due_count(context):
    user = context['request'].user
    qs = ServiceOccurrence.objects.filter(status__in=['open', 'scheduled', 'in_progress'],
        due_date__lte=timezone.localdate() + timedelta(days=7), plan__asset__is_active=True,
        plan__asset__status='active')
    allowed = get_accessible_location_ids(user)
    if allowed is not None:
        qs = qs.filter(plan__asset__location_fk_id__in=allowed)
    return qs.count()
