"""Bounded, projected catalogue queries. No deferred model field reads."""
import csv
import hashlib
import json
from .csv_utils import safe_csv_value
from datetime import date, datetime

from accounts.utils import get_accessible_location_ids
from config.features import feature_enabled, require_feature
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.db.models import Case, CharField, Exists, F, OuterRef, Q, Subquery, Value, When
from django.db.models.functions import Coalesce, Concat, NullIf, Trim, TruncDate
from django.http import JsonResponse, StreamingHttpResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from inventory.models import InventorySession, InventorySnapshotItem
from .filters import ParsedFilters, apply_asset_filters, get_asset_filter_ui_schema, parse_asset_filters
from .models import Asset, AssetCollectionMembership, AssetTypeDictionary


DEFAULT_FIELDS = ('barcode', 'inventory_number', 'name', 'location', 'current_quantity', 'status')
# Public column keys, labels, and database expressions. Arbitrary ORM paths are forbidden.
COLUMNS = {
    key: {'key': key, 'label': label, 'expression': expression}
    for key, label, expression in [
        ('barcode', 'Kod', 'barcode'),
        ('inventory_number', 'Nr inwentarzowy', 'effective_inventory_number'),
        ('name', 'Nazwa', 'name'), ('location', 'Lokalizacja', 'location'),
        ('current_quantity', 'Ilość', 'current_quantity'), ('status', 'Status', 'status'),
        ('asset_type', 'Rodzaj', 'catalog_asset_type'), ('category', 'Kategoria', 'category'),
        ('manufacturer', 'Producent', 'manufacturer'), ('model', 'Model', 'model'),
        ('serial_number', 'Nr seryjny', 'serial_number'), ('room', 'Pomieszczenie', 'room'),
        ('purchase_date', 'Data zakupu', 'purchase_date'),
        ('commissioning_date', 'Data przyjęcia', 'commissioning_date'),
        ('purchase_value', 'Wartość zakupu', 'purchase_value'),
        ('invoice_number', 'Nr dokumentu', 'invoice_number'),
        ('ot_document_number', 'Dokument OT', 'ot_document_number'),
        ('external_id', 'ID zewnętrzne', 'external_id'),
        ('cost_center', 'MPK', 'cost_center'),
        ('organizational_unit', 'Jednostka', 'organizational_unit'),
        ('department', 'Dział', 'department'),
        ('technical_condition', 'Stan techniczny', 'technical_condition'),
        ('last_inventory_date', 'Ostatni spis', 'effective_inventory_date'),
        ('next_review_date', 'Następny przegląd', 'next_review_date'),
        ('warranty_until', 'Gwarancja do', 'warranty_until'),
        ('insurance_until', 'Ubezpieczenie do', 'insurance_until'),
        ('updated_at', 'Ostatnia zmiana', 'updated_at'),
        ('is_catalogued', 'Katalogowany', 'is_catalogued'),
        ('is_active', 'Aktywny', 'is_active'),
        ('responsible_person', 'Osoba odpowiedzialna', 'catalog_responsible_person'),
        ('current_user', 'Użytkownik', 'catalog_current_user'),
        ('last_inventory_at', 'Data ostatniego spisu', 'last_inventory_at'),
        ('last_inventory_session_number', 'Sesja ostatniego spisu', 'last_inventory_session__number'),
    ]
}


def scoped(user):
    ids = get_accessible_location_ids(user)
    return Asset.objects.all() if ids is None else Asset.objects.filter(location_fk_id__in=ids)


def with_number(qs, user, allowed_qs=None):
    links = AssetCollectionMembership.objects.filter(asset_id=OuterRef('pk'), left_at__isnull=True,
                                                     role='member', collection__kind='set')
    parent_number = links.filter(collection__memberships__role='parent',
        collection__memberships__left_at__isnull=True,
        collection__memberships__asset_id__in=(allowed_qs if allowed_qs is not None else scoped(user)).values('pk')).values(
            'collection__memberships__asset__inventory_number')[:1]
    return qs.annotate(effective_inventory_number=Case(
        When(Exists(links), then=Coalesce(Subquery(parent_number), Value('—'))),
        default=F('inventory_number'), output_field=CharField()))


def query(request):
    """Only annotate expressions actually needed by a filter/order/projection."""
    params = request.GET
    fields = tuple(dict.fromkeys(params.get('fields', ','.join(DEFAULT_FIELDS)).split(',')))
    if not fields or any(key not in COLUMNS for key in fields):
        raise ValueError('Nieprawidłowy wybór kolumn.')
    scope = params.get('asset_scope', 'active')
    if scope not in {'active', 'archive'}:
        raise ValueError('Nieprawidłowy zakres kartoteki.')
    if scope == 'archive':
        require_feature(request, 'asset_archive')
    ordering = params.get('ordering', '-updated_at')
    if ordering.lstrip('-') not in COLUMNS and ordering not in {'id', '-id'}:
        raise ValueError('Nieprawidłowe sortowanie.')
    conditions, errors = [], []
    for key, values in params.lists():
        if not key.startswith('filter__'):
            continue
        for value in values:
            parsed_value = parse_asset_filters({key: value})
            conditions.extend(parsed_value.conditions)
            errors.extend(parsed_value.errors)
    parsed = ParsedFilters(tuple(conditions), tuple(errors))
    if len(parsed.conditions) > 20:
        raise ValueError('Można zastosować maksymalnie 20 warunków.')
    if parsed.errors:
        raise ValueError('Nieprawidłowe warunki filtrowania.')
    from locations.branch_services import catalog_scope
    allowed_qs, _, _ = catalog_scope(request)
    base = allowed_qs.filter(is_active=scope == 'active').order_by()
    qs = base
    search = params.get('search', '').strip()
    needed = set(fields) | {c.field for c in parsed.conditions} | {ordering.lstrip('-')}
    def enrich(queryset):
        if 'inventory_number' in needed:
            queryset = with_number(queryset, request.user, allowed_qs)
        if 'last_inventory_date' in needed:
            queryset = queryset.annotate(effective_inventory_date=Coalesce(TruncDate('last_inventory_at'), 'last_inventory_date'))
        if 'asset_type' in needed:
            queryset = queryset.annotate(catalog_asset_type=Coalesce('asset_type_ref__name',
                Subquery(AssetTypeDictionary.objects.filter(code=OuterRef('asset_type')).values('name')[:1]),
                F('asset_type'), output_field=CharField()))
        for person in ('responsible_person', 'current_user'):
            if person in needed:
                queryset = queryset.annotate(**{'catalog_' + person: Coalesce(
                    NullIf(Trim(Concat(person + '__first_name', Value(' '), person + '__last_name')), Value('')),
                    F(person + '__username'), Value(''), output_field=CharField())})
        return queryset
    qs = enrich(qs)
    if 'is_in_active_inventory' in needed:
        qs = qs.annotate(is_in_active_inventory=Exists(InventorySnapshotItem.objects.filter(
            asset_id_snapshot=OuterRef('pk'), session__status=InventorySession.Status.ACTIVE)))
    if search:
        # Parent numbers are resolved to IDs once, instead of evaluating a correlated
        # expression for every candidate in the broad text OR.
        parents = AssetCollectionMembership.objects.filter(left_at__isnull=True, role='parent',
            collection__kind='set', asset_id__in=allowed_qs.filter(
                inventory_number__icontains=search).values('pk')).values('collection_id')
        children = AssetCollectionMembership.objects.filter(left_at__isnull=True, role='member',
            collection_id__in=parents).values('asset_id')
        qs = qs.filter(Q(name__icontains=search) | Q(barcode__icontains=search) |
                       Q(inventory_number__icontains=search) | Q(location__icontains=search) |
                       Q(pk__in=children))
    if params.get('location'):
        qs = qs.filter(location=params['location'])
    if params.get('status'):
        qs = qs.filter(status=params['status'])
    qs = apply_asset_filters(qs, parsed)
    matching = qs
    hierarchy = params.get('hierarchy') == '1' and not params.get('child_of')
    if params.get('child_of'):
        try:
            parent_id = int(params['child_of'])
        except ValueError:
            raise ValueError('Nieprawidłowy zestaw.')
        parent = get_object_or_404(AssetCollectionMembership, asset_id=parent_id,
            role='parent', left_at__isnull=True, collection__kind='set',
            asset_id__in=base.values('pk'))
        qs = qs.filter(pk__in=AssetCollectionMembership.objects.filter(
            collection=parent.collection, role='member', left_at__isnull=True).values('asset_id'))
    elif hierarchy:
        parents = AssetCollectionMembership.objects.filter(role='parent', left_at__isnull=True,
            collection__kind='set', asset_id__in=base.values('pk'))
        children = AssetCollectionMembership.objects.filter(role='member', left_at__isnull=True,
            collection_id__in=parents.values('collection_id'))
        context = parents.filter(collection_id__in=children.filter(
            asset_id__in=qs.values('pk')).values('collection_id')).values('asset_id')
        root_ids = qs.exclude(pk__in=children.values('asset_id')).values('pk')
        # Start from the filtered projection's annotations, but not its WHERE:
        qs = base.filter(Q(pk__in=root_ids) | Q(pk__in=context))
        qs = enrich(qs)
    order_field = COLUMNS.get(ordering.lstrip('-'), {}).get('expression', 'id')
    actual_order = ('-' if ordering.startswith('-') else '') + order_field
    return qs.order_by(actual_order, 'id'), matching, fields, ordering, hierarchy


def projection(qs, fields):
    # values() drops unused annotations and avoids deferred-field/N+1 access.
    return qs.values('id', **{'cell_' + key: F(COLUMNS[key]['expression']) for key in fields})


def display(key, value):
    if value is None:
        return ''
    if key == 'status':
        return dict(Asset.Status.choices).get(value, value)
    if key == 'technical_condition':
        return dict(Asset.TechnicalCondition.choices).get(value, value)
    if key == 'asset_type':
        return dict(Asset.AssetType.choices).get(value, value)
    if isinstance(value, bool):
        return 'Tak' if value else 'Nie'
    if isinstance(value, datetime):
        return timezone.localtime(value).strftime('%Y-%m-%d %H:%M')
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def context_key(request):
    params = sorted((k, request.GET.getlist(k)) for k in request.GET if k not in {'cursor', 'page'})
    return hashlib.sha256(json.dumps([request.user.pk, getattr(request, 'catalog_branch_id', None), params], sort_keys=True).encode()).hexdigest()


@login_required
@require_GET
@never_cache
def catalog_api(request, branch_id=None):
    request.catalog_branch_id = branch_id
    try:
        qs, matching, fields, ordering, hierarchy = query(request)
        page = max(1, int(request.GET.get('page', 1)))
        size = min(200, max(1, int(request.GET.get('page_size', 100))))
        total = qs.count()
        page = min(page, max(1, (total + size - 1) // size))
        offset = (page - 1) * size
        selected = qs
        cursor = request.GET.get('cursor')
        cursor_order = ordering in {'-updated_at', 'updated_at', 'id', '-id'}
        if cursor:
            token = signing.loads(cursor, salt='asset-catalog', max_age=3600)
            if not cursor_order or token['context'] != context_key(request) or token['page'] != page:
                raise ValueError('Kursor nie pasuje do bieżącego widoku.')
            last = token['value']
            if ordering.lstrip('-') == 'updated_at':
                last = datetime.fromisoformat(last)
                selected = selected.filter(Q(**{'updated_at__lt' if ordering.startswith('-') else 'updated_at__gt': last}) |
                                           Q(updated_at=last, id__gt=token['id']))
            else:
                selected = selected.filter(**{'id__lt' if ordering.startswith('-') else 'id__gt': token['id']})
            offset = 0
        # Select narrow IDs before enriching only this bounded page.
        id_fields = ['id', 'updated_at'] if cursor_order and 'updated_at' in ordering else ['id']
        ids = list(selected.values(*id_fields)[offset:offset + size])
        page_ids = [item['id'] for item in ids]
        records = {r['id']: r for r in projection(qs.filter(pk__in=page_ids), fields)}
        matched_ids = set(matching.filter(pk__in=page_ids).values_list('pk', flat=True)) if hierarchy else set(page_ids)
        parent_ids = set(AssetCollectionMembership.objects.filter(asset_id__in=page_ids,
            role='parent', left_at__isnull=True, collection__kind='set').values_list('asset_id', flat=True)) if hierarchy else set()
        results = [dict(id=pk, cells={key: display(key, records[pk]['cell_' + key]) for key in fields},
                        context_only=pk not in matched_ids, has_children=pk in parent_ids) for pk in page_ids if pk in records]
        next_cursor = None
        if ids and cursor_order and page * size < total:
            last = ids[-1]
            next_cursor = signing.dumps(dict(context=context_key(request), page=page + 1, id=last['id'],
                value=last.get('updated_at').isoformat() if 'updated_at' in last else last['id']), salt='asset-catalog', compress=True)
        return JsonResponse(dict(results=results, fields=list(fields), hierarchy=hierarchy,
            pagination=dict(page=page, page_size=size, total_items=total, total_pages=max(1, (total+size-1)//size),
                            has_next=page*size<total, next_cursor=next_cursor)))
    except (ValueError, TypeError, KeyError, signing.BadSignature) as exc:
        return JsonResponse({'error': str(exc) if isinstance(exc, ValueError) else 'Nieprawidłowe żądanie kartoteki.'}, status=400)


@login_required
@require_GET
@never_cache
def catalog_view(request, branch_id=None):
    from locations.branch_services import catalog_scope
    from locations.branch_views import branch_context
    request.catalog_branch_id = branch_id
    qs, branch, full = catalog_scope(request)
    locations = list(qs.exclude(location='').order_by('location').values_list('location', flat=True).distinct())
    context = branch_context(request, branch, full) if branch else {}
    context['catalog_config'] = {
        'branch': branch.pk if branch else None,
        'allLocationsLabel': 'Wszystkie lokalizacje filii' if branch else 'Wszystkie lokalizacje',
        'api': reverse('branches:catalog-api', args=[branch.pk]) if branch else reverse('assets:catalog-api'),
        'export': reverse('branches:catalog-export', args=[branch.pk]) if branch else reverse('assets:catalog-export'),
        'columns': [{k: v for k, v in c.items() if k != 'expression'} for c in COLUMNS.values()],
        'defaults': DEFAULT_FIELDS, 'locations': locations, 'filters': get_asset_filter_ui_schema(),
        'archive': feature_enabled(request, 'asset_archive'),
    }
    return render(request, 'assets/catalog.html', context)


@login_required
@require_GET
@never_cache
def catalog_export(request, branch_id=None):
    request.catalog_branch_id = branch_id
    try:
        qs, _, fields, _, _ = query(request)
    except (ValueError, TypeError):
        return JsonResponse({'error': 'Nieprawidłowe parametry eksportu.'}, status=400)
    class Echo:
        def write(self, value):
            return value
    writer = csv.writer(Echo(), delimiter=';')
    def rows():
        yield '\ufeff'
        yield writer.writerow([COLUMNS[key]['label'] for key in fields])
        for row in projection(qs, fields).iterator(chunk_size=200):
            yield writer.writerow([safe_csv_value(display(key, row['cell_' + key])) for key in fields])
    response = StreamingHttpResponse(rows(), content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = 'attachment; filename="kartoteka.csv"'
    return response
