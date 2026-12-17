"""PostgreSQL read-only aggregates shared by detail and paginated session cards."""
from django.db import connection
from accounts.utils import get_accessible_location_ids


SUMMARY_KEYS = (
    'snapshot_total', 'read_count', 'matching_count', 'shortage_count', 'surplus_count',
    'no_read_count', 'wrong_location_count', 'manual_confirmation_count',
    'quantity_difference_count', 'unknown_code_count', 'found_out_of_scope_count',
)


def inventory_summary(session, user):
    summaries = inventory_summaries([session], user)
    return None if summaries is None else summaries[session.pk]


def inventory_summaries(sessions, user):
    if connection.vendor != 'postgresql':
        return None
    session_ids = list(dict.fromkeys(session.pk for session in sessions))
    if not session_ids:
        return {}
    allowed = get_accessible_location_ids(user)
    scope = '' if allowed is None else 'AND s.location_fk_id_snapshot = ANY(%(allowed)s)'
    observed_scope = '' if allowed is None else '''AND (
        EXISTS (SELECT 1 FROM scoped v WHERE v.session_id=o.session_id AND v.asset_id_snapshot=o.asset_id)
        OR a.location_fk_id = ANY(%(allowed)s)
        OR (o.asset_id IS NULL AND o.scanned_location_id = ANY(%(allowed)s)))'''
    # Match Python str.splitlines()/str.strip(), including Unicode whitespace.
    whitespace = ''.join(chr(c) for c in [9,10,11,12,13,28,29,30,31,32,133,160,5760,
                                         *range(8192,8203),8232,8233,8239,8287,12288])
    separators = '[' + ''.join(chr(c) for c in [10,11,12,13,28,29,30,133,8232,8233]) + ']'
    sql = f'''
    WITH wanted AS (SELECT unnest(%(sessions)s::bigint[]) AS session_id), scoped AS (
        SELECT s.* FROM inventory_inventorysnapshotitem s WHERE s.session_id=ANY(%(sessions)s) {scope}
        AND COALESCE(s.collection_snapshot->>'role', '') <> 'parent'
    ), file_lines AS (
        SELECT b.session_id, btrim(line, %(whitespace)s) AS code,
               row_number() OVER (PARTITION BY b.id ORDER BY ordinal) AS line_number
        FROM inventory_inventoryscanbatch b
        CROSS JOIN LATERAL regexp_split_to_table(b.raw_text, %(separators)s) WITH ORDINALITY AS l(line, ordinal)
        WHERE b.session_id=ANY(%(sessions)s) AND btrim(line, %(whitespace)s)<>''
    ), event_counts AS (
        SELECT session_id, code, count(*) AS n FROM file_lines WHERE line_number>1 GROUP BY session_id,code
        UNION ALL
        SELECT session_id, code, count(*) AS n FROM inventory_inventoryrawscan
        WHERE session_id=ANY(%(sessions)s) AND processing_status NOT IN ('location','error') GROUP BY session_id,code
    ), counts AS (
        SELECT e.session_id, e.code, sum(e.n)::bigint AS n FROM event_counts e
        WHERE e.code<>'' AND NOT EXISTS (SELECT 1 FROM assets_scancode c WHERE c.code=e.code AND c.location_id IS NOT NULL)
        GROUP BY e.session_id,e.code
    ), basis AS (
        SELECT s.session_id, s.id, s.asset_id_snapshot, COALESCE(s.record_quantity_snapshot,a.current_quantity,1)::bigint AS expected,
            COALESCE(t.is_quantity_based,false) AS quantity_based,
            o.status AS observed_status, o.id IS NOT NULL AS observed,
            CASE WHEN COALESCE(t.is_quantity_based,false) THEN COALESCE(c.n,0)
                 WHEN o.id IS NOT NULL THEN 1 ELSE 0 END::bigint AS read_quantity,
            COALESCE(m.quantity,0)::bigint AS manual_quantity,
            f.id IS NOT NULL AS confirmed
        FROM scoped s
        LEFT JOIN assets_asset a ON a.id=s.asset_id
        LEFT JOIN assets_assettypedictionary t ON t.code=s.asset_type
        LEFT JOIN inventory_inventoryobserveditem o ON o.session_id=s.session_id AND o.asset_id=s.asset_id_snapshot
        LEFT JOIN counts c ON c.session_id=s.session_id AND c.code=s.barcode
        LEFT JOIN inventory_inventorysessionmanualquantity m ON m.session_id=s.session_id AND m.asset_id=s.asset_id_snapshot
        LEFT JOIN inventory_inventorysessionmanualconfirmation f ON f.session_id=s.session_id AND f.asset_id=s.asset_id_snapshot
    ), computed AS (
        SELECT *, (quantity_based OR expected>1) AS uses_quantity,
            CASE WHEN quantity_based OR expected>1 THEN read_quantity+manual_quantity
                 WHEN observed OR confirmed THEN 1 ELSE 0 END AS actual
        FROM basis
    ), visible_observations AS (
        SELECT o.session_id,o.status FROM inventory_inventoryobserveditem o LEFT JOIN assets_asset a ON a.id=o.asset_id
        WHERE o.session_id=ANY(%(sessions)s) {observed_scope}
    ), grouped AS (
        SELECT session_id, count(*) AS snapshot_total,
            count(*) FILTER (WHERE actual>0) AS read_count,
            count(*) FILTER (WHERE actual=expected) AS matching_count,
            count(*) FILTER (WHERE actual<expected) AS shortage_count,
            count(*) FILTER (WHERE actual>expected) AS surplus_count,
            count(*) FILTER (WHERE actual=0) AS no_read_count,
            count(*) FILTER (WHERE observed_status='found_other_location') AS wrong_location_count,
            count(*) FILTER (WHERE NOT uses_quantity AND confirmed) AS manual_confirmation_count,
            count(*) FILTER (WHERE uses_quantity AND actual<>expected) AS quantity_difference_count
        FROM computed GROUP BY session_id
    )
    SELECT w.session_id, COALESCE(g.snapshot_total,0) AS snapshot_total,
        COALESCE(g.read_count,0) AS read_count, COALESCE(g.matching_count,0) AS matching_count,
        COALESCE(g.shortage_count,0) AS shortage_count, COALESCE(g.surplus_count,0) AS surplus_count,
        COALESCE(g.no_read_count,0) AS no_read_count, COALESCE(g.wrong_location_count,0) AS wrong_location_count,
        COALESCE(g.manual_confirmation_count,0) AS manual_confirmation_count,
        COALESCE(g.quantity_difference_count,0) AS quantity_difference_count,
        (SELECT count(*) FROM visible_observations o WHERE o.session_id=w.session_id AND status='unknown_code') AS unknown_code_count,
        (SELECT count(*) FROM visible_observations o WHERE o.session_id=w.session_id AND status='found_out_of_scope') AS found_out_of_scope_count
    FROM wanted w LEFT JOIN grouped g ON g.session_id=w.session_id
    '''
    with connection.cursor() as cursor:
        cursor.execute(sql, {'sessions':session_ids, 'allowed':list(allowed or []),
                             'whitespace':whitespace, 'separators':separators})
        columns = [column[0] for column in cursor.description][1:]
        return {row[0]: dict(zip(columns,row[1:])) for row in cursor.fetchall()}
