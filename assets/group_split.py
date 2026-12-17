"""Atomic conversion of a quantity card into individually scanned group members."""
from decimal import Decimal
from copy import copy

from django.core.exceptions import ValidationError
from django.db import transaction

from .collections import _actor, _assets, _ids, _key, _record, _replay
from .collection_components import next_component_code
from .models import Asset, AssetCollection, AssetCollectionEvent, AssetCollectionMembership, AssetDepreciationPlan
from .services import record_asset_history


def preview_group_split(source):
    quantity = source.current_quantity
    if quantity <= 1:
        return []
    if quantity > 200:
        raise ValidationError('Jednorazowo można utworzyć grupę do 200 pojedynczych środków.')
    code_source = copy(source)
    first = next_component_code(code_source)
    prefix, suffix = first.rsplit('/', 1)
    cents, remainder = divmod(int(source.purchase_value * 100), quantity) if source.purchase_value is not None else (0, 0)
    rows = []
    for index in range(quantity):
        code = f'{prefix}/{int(suffix) + index}'
        if len(code) > Asset._meta.get_field('barcode').max_length:
            raise ValidationError('Kod jest za długi na końcówkę sztuki grupy.')
        rows.append(dict(code=code, value=Decimal(cents + (index < remainder)) / 100
            if source.purchase_value is not None else None))
    return rows


@transaction.atomic
def create_split_group(*, operator, name, asset_ids, request_id):
    _actor(operator)
    ids = _ids(asset_ids)
    key = _key(request_id)
    name = str(name or '').strip()
    if not name or len(name) > 255:
        raise ValidationError('Podaj nazwę grupy do 255 znaków.')
    payload = dict(action='create', kind='group', name=name, asset_ids=ids, split=True)
    assets = _assets(operator, ids)
    previous = AssetCollectionEvent.objects.filter(request_id=key).first()
    replay_payload = previous.payload if previous and {
        k: v for k, v in previous.payload.items() if k != 'split_sources'} == payload else payload
    replay = _replay(key, operator, replay_payload)
    if replay:
        return replay
    if AssetCollectionMembership.objects.filter(asset_id__in=ids, left_at__isnull=True).exists():
        raise ValidationError('Środek już należy do zestawu lub grupy.')
    split = [asset for asset in assets if asset.current_quantity > 1]
    if sum(asset.current_quantity for asset in assets) > 200:
        raise ValidationError('Jednorazowo można utworzyć grupę do 200 pojedynczych środków.')
    from inventory.models import InventorySnapshotItem, InventorySession
    if InventorySnapshotItem.objects.filter(asset_id_snapshot__in=[a.pk for a in split],
            session__status=InventorySession.Status.ACTIVE).exists():
        raise ValidationError('Nie rozbijaj środka podczas otwartej inwentaryzacji.')
    if AssetDepreciationPlan.objects.filter(asset_id__in=[a.pk for a in split]).exists():
        raise ValidationError('Podział środka z planem amortyzacji wymaga osobnego uzgodnienia rozliczeń.')
    members = []
    payload['split_sources'] = []
    for source in assets:
        if source.current_quantity <= 1:
            members.append(source)
            continue
        quantity = source.current_quantity
        original_code = source.barcode
        original_number = source.inventory_number
        original_value = source.purchase_value
        payload['split_sources'].append(dict(asset_id=source.pk, barcode=original_code,
            inventory_number=original_number,
            quantity=quantity, record_quantity=source.record_quantity,
            purchase_value=str(original_value) if original_value is not None else None))
        code_source = copy(source)
        values = {field.attname: getattr(source, field.attname) for field in Asset._meta.concrete_fields
                  if not field.primary_key and field.name not in {'created_at', 'updated_at'}}
        cents, remainder = divmod(int(original_value * 100), quantity) if original_value is not None else (0, 0)
        for index in range(quantity):
            # Keep the source PK/history on the first piece; no source card is deleted.
            code = next_component_code(code_source)
            piece = source if index == 0 else Asset(**values)
            piece.barcode = code
            piece.record_quantity = piece.current_quantity = 1
            piece.purchase_value = (Decimal(cents + (index < remainder)) / 100
                                    if original_value is not None else None)
            # This is the same historical receipt, not a newly issued OT.
            inherited_ot = piece.ot_document_number if index else ''
            if inherited_ot:
                piece.ot_document_number = ''
            piece.save()
            if inherited_ot:
                Asset.objects.filter(pk=piece.pk).update(ot_document_number=inherited_ot)
                piece.ot_document_number = inherited_ot
            record_asset_history(asset=piece, operator=operator,
                event_type='updated' if index == 0 else 'created',
                description=f'Podział {original_code}: sztuka {index + 1}/{quantity}; wartość źródłowa {original_value}',
                field_name='barcode', old_value=original_code, new_value=code)
            members.append(piece)
    collection = AssetCollection.objects.create(kind='group', name=name, created_by=operator)
    AssetCollectionMembership.objects.bulk_create([
        AssetCollectionMembership(collection=collection, asset=asset, joined_by=operator)
        for asset in members])
    return _record(collection, operator, key, payload, [])
