"""Batch card summaries: same physical-position semantics as session details."""
from collections import Counter

from django.db.models import Count, Exists, Max, OuterRef, Q

from accounts.utils import get_accessible_location_ids
from assets.models import AssetTypeDictionary, ScanCode
from .models import (InventoryObservedItem, InventoryRawScan, InventoryScanBatch,
                     InventorySessionManualConfirmation, InventorySessionManualQuantity, InventorySnapshotItem)
from .sql_analysis import SUMMARY_KEYS, inventory_summaries


def _portable_summaries(sessions, allowed):
    ids = [session.pk for session in sessions]
    result = {pk: dict.fromkeys(SUMMARY_KEYS, 0) for pk in ids}
    query = InventorySnapshotItem.objects.filter(session_id__in=ids)
    if allowed is not None:
        query = query.filter(location_fk_id_snapshot__in=allowed)
    snapshots = list(query.values('session_id','asset_id_snapshot','asset_type','barcode',
        'record_quantity_snapshot','asset__current_quantity','collection_snapshot'))
    keys = {(row['session_id'],row['asset_id_snapshot']) for row in snapshots}
    observed = {}
    for row in InventoryObservedItem.objects.filter(session_id__in=ids).values(
            'session_id','asset_id','status','asset__location_fk_id','scanned_location_id'):
        key = row['session_id'],row['asset_id']
        visible = allowed is None or key in keys or row['asset__location_fk_id'] in allowed or (
            row['asset_id'] is None and row['scanned_location_id'] in allowed)
        if visible:
            if row['status'] == 'unknown_code':
                result[row['session_id']]['unknown_code_count'] += 1
            if row['status'] == 'found_out_of_scope':
                result[row['session_id']]['found_out_of_scope_count'] += 1
        if key in keys:
            observed[key] = row['status']
    quantities = {(sid,aid):n for sid,aid,n in InventorySessionManualQuantity.objects.filter(
        session_id__in=ids).values_list('session_id','asset_id','quantity')}
    confirmations = set(InventorySessionManualConfirmation.objects.filter(
        session_id__in=ids).values_list('session_id','asset_id'))
    quantity_types = set(AssetTypeDictionary.objects.filter(is_quantity_based=True).values_list('code',flat=True))
    wanted = {row['barcode'] for row in snapshots if row['asset_type'] in quantity_types and row['barcode']}
    counts = Counter()
    if wanted:
        location_codes = set(ScanCode.objects.filter(code__in=wanted,location_id__isnull=False).values_list('code',flat=True))
        for sid,text in InventoryScanBatch.objects.filter(session_id__in=ids).values_list('session_id','raw_text').iterator():
            lines = [line.strip() for line in str(text).splitlines() if line.strip()]
            counts.update((sid,code) for code in lines[1:] if code in wanted and code not in location_codes)
        for row in InventoryRawScan.objects.filter(session_id__in=ids,code__in=wanted).exclude(
                processing_status__in=['location','error']).values('session_id','code').annotate(n=Count('pk')):
            if row['code'] not in location_codes:
                counts[row['session_id'],row['code']] += row['n']
    for row in snapshots:
        if row['collection_snapshot'].get('role') == 'parent':
            continue
        key = row['session_id'],row['asset_id_snapshot']
        summary = result[row['session_id']]
        expected = row['record_quantity_snapshot']
        if expected is None:
            expected = row['asset__current_quantity'] if row['asset__current_quantity'] is not None else 1
        quantity_based = row['asset_type'] in quantity_types
        uses_quantity = quantity_based or expected > 1
        read = counts[row['session_id'],row['barcode']] if quantity_based else int(key in observed)
        confirmed = key in confirmations and not uses_quantity
        actual = read + quantities.get(key,0) if uses_quantity else int(read == 1 or confirmed)
        summary['snapshot_total'] += 1
        summary['read_count'] += actual > 0
        summary['matching_count'] += actual == expected
        summary['shortage_count'] += actual < expected
        summary['surplus_count'] += actual > expected
        summary['no_read_count'] += actual == 0
        summary['wrong_location_count'] += observed.get(key) == 'found_other_location'
        summary['manual_confirmation_count'] += confirmed
        summary['quantity_difference_count'] += uses_quantity and actual != expected
    return result


def session_list_summaries(sessions, user):
    sessions = list(sessions)
    if not sessions:
        return {}, {}, set()
    ids = [session.pk for session in sessions]
    allowed = get_accessible_location_ids(user)
    summaries = inventory_summaries(sessions,user)
    if summaries is None:
        summaries = _portable_summaries(sessions,allowed)
    visible_snapshot = InventorySnapshotItem.objects.filter(session_id=OuterRef('session_id'),
        asset_id_snapshot=OuterRef('asset_id'))
    if allowed is not None:
        visible_snapshot = visible_snapshot.filter(location_fk_id_snapshot__in=allowed)
    observations = InventoryObservedItem.objects.filter(session_id__in=ids)
    if allowed is not None:
        observations = observations.annotate(in_snapshot=Exists(visible_snapshot)).filter(
            Q(in_snapshot=True) | Q(asset__location_fk_id__in=allowed) |
            Q(asset_id__isnull=True,scanned_location_id__in=allowed))
    last = dict(observations.values('session_id').annotate(last=Max('last_seen_at')).values_list('session_id','last'))
    for model,field in [(InventorySessionManualConfirmation,'confirmed_at'),(InventorySessionManualQuantity,'updated_at')]:
        rows = model.objects.filter(session_id__in=ids).annotate(in_snapshot=Exists(visible_snapshot)).filter(in_snapshot=True)
        for sid,stamp in rows.values('session_id').annotate(last=Max(field)).values_list('session_id','last'):
            if stamp and (last.get(sid) is None or stamp > last[sid]):
                last[sid] = stamp
    hidden_snapshots = set()
    if allowed is not None:
        hidden_snapshots = set(InventorySnapshotItem.objects.filter(session_id__in=ids).exclude(
            location_fk_id_snapshot__in=allowed).values_list('session_id',flat=True).distinct())
    return summaries,last,hidden_snapshots
