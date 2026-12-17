import csv
from datetime import timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from accounts.utils import get_accessible_location_ids
from config.features import require_feature
from .models import Asset, AssetServiceAlert
from .service_models import ServicePlan, ServiceOccurrence, ServiceSchedulerRun, ServiceNotificationDelivery
from .service_forms import ServicePlanForm, ServiceVisitForm, ServiceCompletionForm, ServiceReasonForm, ServiceToggleForm, ServiceSettingsForm
from .service_logic import OPEN_STATUSES, make_occurrence, complete_occurrence, log_event, generate_fixed


def visible_assets(user):
    qs = Asset.objects.all()
    allowed = get_accessible_location_ids(user)
    return qs if allowed is None else qs.filter(location_fk_id__in=allowed)


def can_manage(user):
    return bool(user.is_superuser or getattr(getattr(user, 'profile', None), 'role', '') in {'admin', 'manager'})


def scoped_plan(request, plan_id):
    return get_object_or_404(ServicePlan.objects.select_related('asset', 'asset__location_fk', 'coordinator'), pk=plan_id, asset__in=visible_assets(request.user))


def scoped_occurrence(request, occurrence_id):
    return get_object_or_404(ServiceOccurrence.objects.select_related('plan__asset', 'plan__coordinator'), pk=occurrence_id, plan__asset__in=visible_assets(request.user))


def build_form(request, *, asset_id=None, occurrence_id=None, action=None, plan_id=None):
    """Used before enqueueing as well as by the actual mutation."""
    if asset_id is not None:
        asset = get_object_or_404(visible_assets(request.user), pk=asset_id)
        return ServicePlanForm(request.POST if request.method == 'POST' else None, asset=asset)
    if not can_manage(request.user):
        raise PermissionDenied
    if plan_id is not None:
        plan = scoped_plan(request, plan_id)
        if request.resolver_match.view_name == 'assets:service-plan-settings':
            return ServiceSettingsForm(request.POST if request.method == 'POST' else None, instance=plan, asset=plan.asset)
        return ServiceToggleForm(request.POST if request.method == 'POST' else None, initial={'active': 'no' if plan.active else 'yes'})
    occurrence = scoped_occurrence(request, occurrence_id)
    if occurrence.status not in OPEN_STATUSES:
        # A retry is still handled idempotently by the completion domain rule.
        if action != 'complete':
            raise Http404('Ten obowiązek został już zamknięty.')
    data = request.POST if request.method == 'POST' else None
    if action == 'complete':
        return ServiceCompletionForm(data, occurrence=occurrence)
    if action == 'visit':
        return ServiceVisitForm(data, initial={f: getattr(occurrence, f) for f in ('visit_date', 'status', 'executor', 'notes')})
    if action == 'cancel':
        return ServiceReasonForm(data)
    raise Http404


def service_proposal_display(request):
    kw = request.resolver_match.kwargs
    form = build_form(request, **kw)
    if not form.is_valid():
        raise ValidationError([str(e) for errors in form.errors.values() for e in errors])
    display = {}
    for key, value in form.cleaned_data.items():
        if key == 'request_id':
            continue
        field = form.fields[key]
        if isinstance(value, bool):
            value = 'Tak' if value else 'Nie'
        elif getattr(field, 'choices', None) and not hasattr(field, 'queryset'):
            value = dict(field.choices).get(value, value)
        display[key] = {'label': field.label, 'value': str(value or '—'), 'before': '—'}
    return display


@login_required
def service_dashboard(request):
    require_feature(request, 'service_alerts')
    assets = visible_assets(request.user)
    qs = ServiceOccurrence.objects.filter(plan__asset__in=assets).select_related('plan__asset__location_fk', 'plan__coordinator')
    today = timezone.localdate()
    counts = {key: qs.filter(status__in=OPEN_STATUSES).filter(condition).count() for key, condition in {
        'overdue': Q(due_date__lt=today), 'today': Q(due_date=today),
        'soon': Q(due_date__gte=today, due_date__lte=today + timedelta(days=30)),
    }.items()}
    bucket = request.GET.get('bucket', 'open')
    if bucket == 'history':
        qs = qs.filter(status__in=['done', 'cancelled'])
    else:
        qs = qs.filter(status__in=OPEN_STATUSES)
        if bucket == 'overdue':
            qs = qs.filter(due_date__lt=today)
        elif bucket == 'today':
            qs = qs.filter(due_date=today)
        elif bucket in {'7', '30', '90'}:
            qs = qs.filter(due_date__gte=today, due_date__lte=today + timedelta(days=int(bucket)))
    search = request.GET.get('q', '').strip()[:255]
    if search:
        qs = qs.filter(Q(plan__title__icontains=search) | Q(plan__asset__name__icontains=search) | Q(plan__asset__barcode__icontains=search) | Q(plan__asset__inventory_number__icontains=search))
    for key, field in [('asset', 'plan__asset_id'), ('coordinator', 'plan__coordinator_id')]:
        value = request.GET.get(key, '')
        if value:
            try:
                qs = qs.filter(**{field: int(value)})
            except ValueError:
                qs = qs.none()
    location = request.GET.get('location', '')
    if location:
        try:
            from locations.models import Location
            ids = {int(location)}
            nodes = list(Location.objects.values_list('pk', 'parent_id'))
            while True:
                expanded = ids | {pk for pk, parent in nodes if parent in ids}
                if ids == expanded:
                    break
                ids = expanded
            qs = qs.filter(plan__asset__location_fk_id__in=ids)
        except ValueError:
            qs = qs.none()
    if request.GET.get('kind'):
        qs = qs.filter(plan__kind=request.GET['kind'])
    if request.GET.get('export') == 'csv':
        response = HttpResponse(content_type='text/csv; charset=utf-8')
        response['Content-Disposition'] = 'attachment; filename="serwis.csv"'
        response.write('\ufeff')
        writer = csv.writer(response, delimiter=';')
        writer.writerow(['Urządzenie', 'Kod', 'Czynność', 'Termin', 'Wizyta', 'Status', 'Koordynator', 'Plan aktywny'])
        for item in qs.iterator(chunk_size=500):
            def safe(v):
                v = str(v or '')
                return "'" + v if v.lstrip().startswith(('=', '+', '-', '@', '\t', '\r')) else v
            writer.writerow([safe(v) for v in [item.plan.asset.name, item.plan.asset.barcode, item.plan.title, item.due_label, item.visit_date, item.get_status_display(), item.plan.coordinator.get_username(), 'Tak' if item.plan.active else 'Nie']])
        return response
    from locations.models import Location
    locations = Location.objects.filter(pk__in=assets.exclude(location_fk=None).values('location_fk_id')).order_by('name')
    page = Paginator(qs, 50).get_page(request.GET.get('page'))
    params = request.GET.copy()
    params.pop('page', None)
    params.pop('export', None)
    return render(request, 'assets/service_dashboard.html', {
        'page_obj': page, 'counts': counts, 'bucket': bucket, 'kinds': ServicePlan.Kind.choices,
        'locations': locations, 'query_string': params.urlencode(),
        'coordinators': ServicePlan.objects.filter(asset__in=assets).values('coordinator_id', 'coordinator__username').distinct(),
        'filtered_asset': assets.filter(pk=int(request.GET['asset'])).first() if request.GET.get('asset', '').isdigit() else None,
        'legacy_alerts': AssetServiceAlert.objects.filter(asset__in=assets, status='active').select_related('asset')[:20],
        'last_run': ServiceSchedulerRun.objects.filter(finished_at__isnull=False).order_by('-finished_at').first(),
        'can_manage': can_manage(request.user),
        'delivery_issues': ServiceNotificationDelivery.objects.filter(status__in=['failed', 'uncertain', 'sending']).count() if can_manage(request.user) else 0,
    })


@login_required
@require_http_methods(['GET', 'POST'])
def service_plan_create(request, asset_id):
    require_feature(request, 'service_alerts')
    asset = get_object_or_404(visible_assets(request.user), pk=asset_id)
    form = build_form(request, asset_id=asset_id)
    if request.method == 'POST' and form.is_valid():
        with transaction.atomic():
            plan = form.save(commit=False)
            plan.asset = asset
            plan.created_by = request.user
            plan.save()
            make_occurrence(plan, 0, plan.first_due)
            generate_fixed(plan)
            log_event(plan, request.user, 'create', 'Utworzono plan; terminy i wymagania zapisane w planie.')
        messages.success(request, 'Plan serwisowy został utworzony.')
        return redirect('assets:service-plan-detail', plan_id=plan.pk)
    return render(request, 'assets/service_form.html', {'form': form, 'asset': asset, 'heading': 'Nowy plan serwisowy'})


@login_required
def service_plan_detail(request, plan_id):
    require_feature(request, 'service_alerts')
    plan = scoped_plan(request, plan_id)
    return render(request, 'assets/service_plan.html', {'plan': plan, 'occurrences': plan.occurrences.prefetch_related('completions__protocol', 'completions__recorded_by').order_by('-sequence')[:100], 'events': plan.events.select_related('actor')[:100], 'can_manage': can_manage(request.user)})


@login_required
@require_http_methods(['GET', 'POST'])
def service_occurrence_action(request, occurrence_id, action):
    require_feature(request, 'service_alerts')
    occurrence = scoped_occurrence(request, occurrence_id)
    form = build_form(request, occurrence_id=occurrence_id, action=action)
    if request.method == 'POST' and form.is_valid():
        try:
            with transaction.atomic():
                plan = ServicePlan.objects.select_for_update().get(pk=occurrence.plan_id)
                occurrence = ServiceOccurrence.objects.select_for_update().get(pk=occurrence.pk)
                if action == 'complete':
                    complete_occurrence(occurrence, form.cleaned_data, request.user)
                    generate_fixed(plan)
                else:
                    if occurrence.status not in OPEN_STATUSES:
                        raise ValidationError('Obowiązek został już zamknięty.')
                    if action == 'visit':
                        before = f'{occurrence.visit_date or "—"}; {occurrence.get_status_display()}; {occurrence.executor}'
                        for key, value in form.cleaned_data.items():
                            setattr(occurrence, key, value)
                        log_event(plan, request.user, 'visit', f'Przed: {before}. Po: {occurrence.visit_date or "—"}; {occurrence.get_status_display()}; {occurrence.executor}. {occurrence.notes}', occurrence)
                    else:
                        occurrence.status = 'cancelled'
                        log_event(plan, request.user, 'cancel', form.cleaned_data['reason'], occurrence)
                    occurrence.save()
            messages.success(request, 'Zapisano czynność serwisową.')
            return redirect('assets:service-plan-detail', plan_id=occurrence.plan_id)
        except ValidationError as error:
            form.add_error(None, error)
    return render(request, 'assets/service_form.html', {'form': form, 'asset': occurrence.plan.asset, 'occurrence': occurrence, 'heading': {'visit': 'Zaplanuj wizytę', 'complete': 'Zarejestruj wynik serwisu', 'cancel': 'Anuluj obowiązek'}[action]})


@login_required
@require_http_methods(['GET', 'POST'])
def service_plan_toggle(request, plan_id):
    require_feature(request, 'service_alerts')
    plan = scoped_plan(request, plan_id)
    form = build_form(request, plan_id=plan_id)
    if request.method == 'POST' and form.is_valid():
        with transaction.atomic():
            plan = ServicePlan.objects.select_for_update().get(pk=plan.pk)
            plan.active = form.cleaned_data['active'] == 'yes'
            plan.save(update_fields=['active', 'updated_at'])
            log_event(plan, request.user, 'resume' if plan.active else 'pause', form.cleaned_data['reason'])
            if plan.active:
                generate_fixed(plan)
        messages.success(request, 'Zmieniono aktywność planu. Historia i otwarte obowiązki zostały zachowane.')
        return redirect('assets:service-plan-detail', plan_id=plan.pk)
    return render(request, 'assets/service_form.html', {'form': form, 'asset': plan.asset, 'heading': 'Wstrzymaj plan' if plan.active else 'Wznów plan'})


@login_required
@require_http_methods(['GET', 'POST'])
def service_plan_settings(request, plan_id):
    require_feature(request, 'service_alerts')
    plan = scoped_plan(request, plan_id)
    before = {key: str(getattr(plan, key)) for key in ServiceSettingsForm.Meta.fields}
    form = build_form(request, plan_id=plan_id)
    if request.method == 'POST' and form.is_valid():
        with transaction.atomic():
            plan = form.save()
            after = {key: str(getattr(plan, key)) for key in ServiceSettingsForm.Meta.fields}
            changes = '; '.join(f'{form.fields[key].label}: {before[key]} → {after[key]}' for key in before if before[key] != after[key])
            log_event(plan, request.user, 'settings', changes + '. Uzasadnienie: ' + form.cleaned_data['reason'])
        messages.success(request, 'Ustawienia zapisane. Terminy i harmonogram pozostały zachowane.')
        return redirect('assets:service-plan-detail', plan_id=plan.pk)
    return render(request, 'assets/service_form.html', {'form': form, 'asset': plan.asset, 'heading': 'Ustawienia planu serwisowego'})
