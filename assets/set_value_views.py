"""Two-step value allocation: explicit amounts, then a signed confirmation."""
import uuid
from decimal import Decimal

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from config.features import require_feature
from .collection_views import visible_request_assets
from .collections import _assets, _rows
from .models import AssetCollection
from .set_value_split import (allocation_data, dissolve_set_with_values,
                              validate_allocation, value_split_state)

SALT = 'assets.set-value-split.v1'


def _load(token, request, collection_id, kind):
    try:
        payload = signing.loads(token, salt=SALT + kind)
        if (not isinstance(payload, dict) or payload.get('actor') != request.user.pk
                or payload.get('collection_id') != collection_id):
            raise signing.BadSignature
        return payload
    except (signing.BadSignature, TypeError, ValueError):
        raise ValidationError('Podgląd jest nieprawidłowy. Otwórz formularz ponownie.')


def load_submission(request, collection_id):
    payload = _load(request.POST.get('confirmation', ''), request, collection_id, 'confirm')
    if set(payload) != {'actor', 'collection_id', 'request_id', 'expected_version', 'data'}:
        raise ValidationError('Nieprawidłowe potwierdzenie podziału.')
    payload['data'] = allocation_data(payload['data'])
    return payload


def locked_context(request, collection_id):
    collection = get_object_or_404(AssetCollection.objects.select_for_update(), pk=collection_id, kind='set')
    members = _rows(collection)
    if not members:
        raise ValidationError('Zestaw nie ma już aktywnych powiązań.')
    assets = _assets(request.user, sorted(row['asset_id'] for row in members))
    # Same edition-aware visibility as the existing collection screens.
    if set(a.pk for a in assets) != set(visible_request_assets(request).filter(pk__in=[a.pk for a in assets]).values_list('pk', flat=True)):
        raise PermissionDenied
    return collection, members, assets


class ValueAllocationForm(forms.Form):
    state_token = forms.CharField(widget=forms.HiddenInput)
    action_date = forms.DateField(label='Data operacji', widget=forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d'))
    reason = forms.CharField(label='Uzasadnienie podziału', max_length=1000, widget=forms.Textarea(attrs={'rows': 3}))

    def __init__(self, *args, assets, **kwargs):
        super().__init__(*args, **kwargs)
        self.value_fields = {f'value_{a.pk}' for a in assets}
        for asset in assets:
            self.fields[f'value_{asset.pk}'] = forms.DecimalField(label=f'Wartość po podziale: {asset.name}',
                max_digits=12, decimal_places=2, min_value=Decimal('0'), localize=True,
                widget=forms.TextInput(attrs={'inputmode': 'decimal', 'autocomplete': 'off'}))

    def clean(self):
        result = super().clean()
        if {key for key in self.data if key.startswith('value_')} != self.value_fields:
            raise forms.ValidationError('Podaj kwoty wyłącznie dla wszystkich aktualnych kartotek zestawu.')
        return result


@login_required
@require_http_methods(['GET', 'POST'])
def set_value_split(request, pk):
    require_feature(request, 'assets_core')
    error = None
    if request.method == 'POST' and request.POST.get('step') == 'confirm':
        try:
            submission = load_submission(request, pk)
            dissolve_set_with_values(operator=request.user, collection_id=pk,
                **{key: submission[key] for key in ('request_id', 'expected_version', 'data')})
        except (ValidationError, IntegrityError) as exc:
            error = '; '.join(exc.messages) if isinstance(exc, ValidationError) else 'Stan zestawu zmienił się. Otwórz formularz ponownie.'
        else:
            messages.success(request, 'Rozwiązano zestaw i zapisano wskazany podział wartości. Kartoteki i historia zostały zachowane.')
            return redirect('assets:list')
    with transaction.atomic():
        try:
            collection, members, assets = locked_context(request, pk)
        except ValidationError as exc:
            return render(request, 'assets/set_value_split.html', {'error': error or '; '.join(exc.messages), 'collection_id': pk}, status=400)
        role_by_id = {row['asset_id']: row['role'] for row in members}
        assets.sort(key=lambda a: (role_by_id[a.pk] != 'parent', a.pk))
        baseline = dict(actor=request.user.pk, collection_id=pk, expected_version=collection.version,
                        expected_state=value_split_state(collection, assets, members), request_id=str(uuid.uuid4()))
        initial = {'state_token': signing.dumps(baseline, salt=SALT + 'state'), 'action_date': timezone.localdate()}
        form = ValueAllocationForm(request.POST if request.method == 'POST' and request.POST.get('step') == 'preview' else None,
                                   assets=assets, initial=initial)
        preview, confirmation = None, None
        if request.method == 'POST' and request.POST.get('step') == 'preview' and form.is_valid():
            try:
                original = _load(form.cleaned_data['state_token'], request, pk, 'state')
                data = allocation_data(dict(allocations={str(a.pk): str(form.cleaned_data[f'value_{a.pk}']) for a in assets},
                    action_date=form.cleaned_data['action_date'].isoformat(), reason=form.cleaned_data['reason'],
                    expected_state=original['expected_state']))
                total = validate_allocation(collection, assets, members, data, original['expected_version'])
                submission = dict(actor=request.user.pk, collection_id=pk, request_id=original['request_id'],
                                  expected_version=original['expected_version'], data=data)
                confirmation = signing.dumps(submission, salt=SALT + 'confirm')
                preview = dict(total=total, action_date=data['action_date'], reason=data['reason'])
            except ValidationError as exc:
                form.add_error(None, '; '.join(exc.messages))
        rows = [dict(asset=a, parent=role_by_id[a.pk] == 'parent', field=form[f'value_{a.pk}'],
                     after=Decimal(data['allocations'][str(a.pk)]) if preview else None) for a in assets]
        source_known = all(a.purchase_value is not None for a in assets if role_by_id[a.pk] == 'parent')
        return render(request, 'assets/set_value_split.html', dict(collection=collection, collection_id=pk,
            form=form, rows=rows, preview=preview, confirmation=confirmation, error=error,
            source_total=sum((a.purchase_value or Decimal('0') for a in assets), Decimal('0')) if source_known else None))


def value_split_proposal_display(request, pk):
    """Validate before queueing and show amounts instead of an opaque token."""
    if request.POST.get('step') != 'confirm':
        raise ValidationError('Najpierw przygotuj i sprawdź podgląd podziału wartości.')
    submission = load_submission(request, pk)
    with transaction.atomic():
        # Match queue ordering (locations -> collection -> assets), including
        # before its baseline snapshot, rather than acquiring locations last.
        from .change_queue import _ordered_targets
        for queryset in _ordered_targets(request):
            list(queryset.select_for_update().order_by('pk').values_list('pk', flat=True))
        collection, members, assets = locked_context(request, pk)
        validate_allocation(collection, assets, members, submission['data'], submission['expected_version'])
        display = {f'value_{a.pk}': dict(label=f'{a.name} ({a.barcode}) — wartość zakupu',
            before=str(a.purchase_value) if a.purchase_value is not None else 'Nieustalona',
            value=submission['data']['allocations'][str(a.pk)]) for a in assets}
    display['action_date'] = dict(label='Data operacji', before='', value=submission['data']['action_date'])
    display['reason'] = dict(label='Uzasadnienie', before='', value=submission['data']['reason'])
    display['membership'] = dict(label='Powiązania', before='Zestaw', value='Samodzielne kartoteki (także dotychczasowa nadrzędna)')
    return display
