"""Location-based start scope shared by the form, preview and snapshot creation."""
from collections import defaultdict

from assets.models import Asset


class StartLocationTree:
    def __init__(self, locations):
        self.locations = list(locations)
        self.by_id = {location.pk: location for location in self.locations}
        self.children = defaultdict(list)
        for location in self.locations:
            self.children[location.parent_id].append(location.pk)
        self.paths = {}
        for location in self.locations:
            names, cursor, seen = [], location.pk, set()
            while cursor in self.by_id and cursor not in seen:
                seen.add(cursor)
                node = self.by_id[cursor]
                names.append(node.name)
                cursor = node.parent_id
            self.paths[location.pk] = " / ".join(reversed(names))
        self.locations.sort(key=lambda node: (self.paths[node.pk].casefold(), node.pk))

    def subtree(self, roots):
        pending, result = list(roots), set()
        while pending:
            pk = pending.pop()
            if pk not in self.by_id or pk in result:
                continue
            result.add(pk)
            pending.extend(self.children[pk])
        return result

    def minimal_roots(self, ids):
        ids = set(ids)
        result = []
        for location in self.locations:
            if location.pk not in ids:
                continue
            cursor, seen = location.parent_id, {location.pk}
            while cursor in self.by_id and cursor not in seen and cursor not in ids:
                seen.add(cursor)
                cursor = self.by_id[cursor].parent_id
            if cursor not in ids:
                result.append(location)
        return result

    def summary(self, roots, asset_types):
        ids = self.subtree(location.pk for location in roots)
        return {
            "location_count": len(ids),
            "asset_count": Asset.objects.filter(
                location_fk_id__in=ids, asset_type__in=asset_types, is_active=True,
            ).count(),
            "roots": [self.paths[location.pk] for location in roots],
        }
