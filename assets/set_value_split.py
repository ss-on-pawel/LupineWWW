"""Explicit, atomic dissolution with a conserved allocation of purchase values."""
import hashlib
import json
from datetime import date
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from .collections import (_actor, _assets, _key, _record, _replay, _rows,
                          _set_assets, _validate_unlink_depreciation)
from .models import Asset, AssetCollection, AssetCollectionEvent, AssetDepreciationPlan
from .services import record_asset_history


def value_split_state(collection, assets, members):
    """Include all card/plan fields: same amount with changed context is stale too."""
    def fields(obj):
        return {f.attname: f.value_to_string(obj) for f in obj._meta.concrete_fields}
    state = {'collection': fields(collection), 'members': members,
             'assets': [fields(a) for a in sorted(assets, key=lambda a: a.pk)],
             'plans': [fields(p) for p in AssetDepreciationPlan.objects.filter(
                 asset_id__in=[a.pk for a in assets]).order_by('asset_id')]}
    return hashlib.sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()


def money(value):
    if not isinstance(value, (str, Decimal)):
        raise ValidationError('Podaj kwoty z dokładnością do dwóch miejsc po przecinku.')
    try:
        amount = Decimal(value)
        if (not amount.is_finite() or amount < 0 or amount > Decimal('9999999999.99')
                or amount != amount.quantize(Decimal('0.01'))):
            raise InvalidOperation
    except (InvalidOperation, ValueError):
        raise ValidationError('Kwoty muszą być nieujemne, skończone i podane z dokładnością do grosza.')
    return amount.quantize(Decimal('0.01'))


def allocation_data(data):
    if not isinstance(data, dict) or set(data) != {'allocations', 'action_date', 'reason', 'expected_state'}:
        raise ValidationError('Nieprawidłowe dane podziału wartości.')
    values = data['allocations']
    if not isinstance(values, dict) or not 2 <= len(values) <= 200 or any(
            not isinstance(pk, str) or not pk.isascii() or not pk.isdecimal() or str(int(pk)) != pk or int(pk) <= 0 for pk in values):
        raise ValidationError('Podaj kwotę dla każdej kartoteki zestawu.')
    try:
        action_date = date.fromisoformat(data['action_date'])
    except (ValueError, TypeError):
        raise ValidationError('Podaj poprawną datę operacji.')
    # No backdated accounting engine exists; this command changes current cards.
    if action_date > timezone.localdate():
        raise ValidationError('Data operacji nie może być z przyszłości.')
    reason = data['reason']
    digest = data['expected_state']
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 1000:
        raise ValidationError('Podaj uzasadnienie do 1000 znaków.')
    if not isinstance(digest, str) or len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest):
        raise ValidationError('Nieprawidłowy stan zestawu. Otwórz formularz ponownie.')
    return {'allocations': {pk: str(money(values[pk])) for pk in sorted(values, key=int)},
            'action_date': action_date.isoformat(), 'reason': reason.strip(), 'expected_state': digest}


def validate_allocation(collection, assets, members, data, expected_version):
    if type(expected_version) is not int or collection.version != expected_version:
        raise ValidationError('Skład zmienił się. Otwórz formularz ponownie.')
    parents = [row['asset_id'] for row in members if row['role'] == 'parent']
    if len(parents) != 1 or not 2 <= len(members) <= 200:
        raise ValidationError('Niekompletny zestaw.')
    if {str(a.pk) for a in assets} != set(data['allocations']):
        raise ValidationError('Podaj kwotę dla każdej kartoteki aktualnego zestawu.')
    if any(not a.is_active for a in assets):
        raise ValidationError('Podział wymaga całego zestawu w aktywnej ewidencji.')
    if value_split_state(collection, assets, members) != data['expected_state']:
        raise ValidationError('Dane zestawu zmieniły się. Otwórz formularz i przygotuj nowy podgląd.')
    _set_assets(assets, parents[0], existing_ids=[a.pk for a in assets], unlink=True)
    _validate_unlink_depreciation(assets)
    parent = next(a for a in assets if a.pk == parents[0])
    if parent.purchase_value is None:
        raise ValidationError('Najpierw uzupełnij wartość kartoteki nadrzędnej; nie można dzielić nieustalonej kwoty.')
    original = sum((money(str(a.purchase_value)) for a in assets if a.purchase_value is not None), Decimal('0'))
    target = sum((Decimal(v) for v in data['allocations'].values()), Decimal('0'))
    if original != target:
        raise ValidationError(f'Suma po podziale ({target:.2f} zł) musi być równa wartości przed podziałem ({original:.2f} zł).')
    return original


@transaction.atomic
def dissolve_set_with_values(*, operator, collection_id, expected_version, request_id, data):
    _actor(operator)
    key = _key(request_id)
    data = allocation_data(data)
    collection = AssetCollection.objects.select_for_update().get(pk=collection_id, kind='set')
    payload = dict(action='allocate_set', collection_id=collection.pk,
                   expected_version=expected_version, data=data)
    previous = AssetCollectionEvent.objects.filter(request_id=key).first()
    if previous:
        if {k: v for k, v in previous.payload.items() if k != 'value_changes'} != payload:
            raise ValidationError('Identyfikator operacji został już użyty dla innych danych.')
        return _replay(key, operator, previous.payload)
    before = _rows(collection)
    assets = _assets(operator, sorted(row['asset_id'] for row in before))
    validate_allocation(collection, assets, before, data, expected_version)
    payload['value_changes'] = [dict(asset_id=a.pk,
        before=str(a.purchase_value) if a.purchase_value is not None else None,
        after=data['allocations'][str(a.pk)]) for a in assets]
    # End memberships and change values in one transaction, under all asset locks.
    collection.memberships.filter(left_at__isnull=True).update(left_at=timezone.now(), left_by=operator)
    for asset in assets:
        new_value = Decimal(data['allocations'][str(asset.pk)])
        if asset.purchase_value != new_value:
            asset.purchase_value = new_value
            asset.updated_at = timezone.now()
            # All set/scope/financial checks ran above. Deliberately update only
            # these fields: Asset.save also synchronizes unrelated legacy caches.
            Asset.objects.filter(pk=asset.pk).update(purchase_value=new_value, updated_at=asset.updated_at)
    collection.version += 1
    collection.save(update_fields=['version', 'updated_at'])
    _record(collection, operator, key, payload, before)
    event = AssetCollectionEvent.objects.get(request_id=key)
    for row in payload['value_changes']:
        record_asset_history(asset=next(a for a in assets if a.pk == row['asset_id']), operator=operator,
            event_type='updated', description=f"Podział wartości zestawu; data {data['action_date']}; {data['reason']}"[:255],
            field_name='purchase_value', old_value=row['before'] if row['before'] is not None else 'Nieustalona',
            new_value=row['after'], source_object=event)
    return collection
