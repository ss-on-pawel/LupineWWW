"""Branch scope is an ID intersection, independent of names and browser state."""
from collections import defaultdict

from accounts.utils import get_accessible_location_ids
from config.features import require_feature
from django.db.models import Count
from django.http import Http404

from assets.models import Asset
from inventory.models import InventorySession, InventorySnapshotItem
from .models import BranchProfile, Location


def tree_scope(user):
    nodes = dict(Location.objects.values_list('id', 'parent_id'))
    children = defaultdict(list)
    for pk, parent in nodes.items():
        children[parent].append(pk)
    allowed = get_accessible_location_ids(user)
    def subtree(root):
        result, pending = set(), [root]
        while pending:
            pk = pending.pop()
            if pk in result:
                continue
            result.add(pk)
            pending.extend(children[pk])
        return result
    return allowed, subtree


def get_branch_scope(request, branch_id):
    require_feature(request, 'branches')
    try:
        branch = BranchProfile.objects.select_related('location').get(pk=branch_id)
    except (BranchProfile.DoesNotExist, ValueError, TypeError):
        raise Http404
    allowed, subtree = tree_scope(request.user)
    all_ids = subtree(branch.location_id)
    ids = all_ids if allowed is None else all_ids & allowed
    if not ids:
        raise Http404
    return branch, ids, ids == all_ids


def branch_rows(request):
    require_feature(request, 'branches')
    allowed, subtree = tree_scope(request.user)
    rows = []
    covered_ids = set()
    for branch in BranchProfile.objects.select_related('location').order_by('location__name', 'pk'):
        all_ids = subtree(branch.location_id)
        ids = all_ids if allowed is None else all_ids & allowed
        if not ids:
            continue
        # Only the name/code context is public for a partially accessible branch.
        full = ids == all_ids
        rows.append(dict(branch=branch, ids=ids, full=full, asset_count=0, location_count=len(ids)))
        covered_ids.update(ids)
    counts = dict(Asset.objects.filter(location_fk_id__in=covered_ids, is_active=True)
                  .values('location_fk_id').annotate(n=Count('pk')).values_list('location_fk_id', 'n'))
    for row in rows:
        row['asset_count'] = sum(counts.get(pk, 0) for pk in row['ids'])
    decorate_statuses(rows)
    return rows


def decorate_statuses(rows):
    """Report only existing evidence; never infer a lock or live operator."""
    ids = set().union(*(r['ids'] for r in rows)) if rows else set()
    active = set(InventorySession.objects.filter(status='active').values_list('pk', flat=True))
    coverage = defaultdict(set)
    for session_id, root in InventorySession.scope_root_locations.through.objects.filter(
            inventorysession_id__in=active).values_list('inventorysession_id', 'location_id'):
        coverage[session_id].add(root)
    snapshots = defaultdict(set)
    for session_id, location_id in InventorySnapshotItem.objects.filter(
            session_id__in=active, location_fk_id_snapshot__in=ids).values_list('session_id', 'location_fk_id_snapshot').distinct():
        snapshots[session_id].add(location_id)
    # Root coverage includes empty locations; snapshot membership only proves a partial scope.
    nodes = dict(Location.objects.values_list('id', 'parent_id')) if rows else {}
    root_for = {}
    for pk in ids:
        chain, cursor = set(), pk
        while cursor is not None and cursor not in chain:
            chain.add(cursor)
            cursor = nodes.get(cursor)
        root_for[pk] = chain
    for row in rows:
        matching, covered = set(), set()
        for session_id in active:
            scoped = {pk for pk in row['ids'] if root_for[pk] & coverage[session_id]}
            if scoped or snapshots[session_id] & row['ids']:
                matching.add(session_id)
                covered |= scoped
        row['session_count'] = len(matching)
        row['status_label'] = ('Inwentaryzacja w toku' if covered == row['ids'] else 'Spis częściowy') if matching else 'Bez aktywnego spisu'
        row['status_variant'] = 'process' if matching else 'neutral'
        row['status_note'] = 'Zmiany podlegają dotychczasowym regułom AMS.' if matching else ''
        row['partial_access'] = not row['full']


def catalog_scope(request, branch_id=None):
    if branch_id is None:
        branch_id = getattr(request, 'catalog_branch_id', None) or request.GET.get('branch')
    if branch_id:
        branch, ids, full = get_branch_scope(request, branch_id)
        return Asset.objects.filter(location_fk_id__in=ids), branch, full
    allowed = get_accessible_location_ids(request.user)
    return (Asset.objects.all() if allowed is None else Asset.objects.filter(location_fk_id__in=allowed)), None, True
