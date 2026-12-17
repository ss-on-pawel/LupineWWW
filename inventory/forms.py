from django import forms

from assets.models import Asset
from locations.models import BranchProfile
from .start_scope import StartLocationTree
from .scope import UNASSIGNED_ASSET_TYPE, UNASSIGNED_ASSET_TYPE_LABEL, get_inventory_asset_type_choices


DEFAULT_ASSET_TYPES = [Asset.AssetType.FIXED, Asset.AssetType.LOW_VALUE]

START_ASSET_TYPE_CHOICES = [
    (Asset.AssetType.FIXED, "Środek trwały"),
    (Asset.AssetType.LOW_VALUE, "Niskocenny"),
    (Asset.AssetType.INTANGIBLE, "WNiP"),
    (Asset.AssetType.QUANTITY, "Ilościowy"),
    (Asset.AssetType.OTHER, "Inny"),
    (UNASSIGNED_ASSET_TYPE, UNASSIGNED_ASSET_TYPE_LABEL),
]


class InventorySessionStartForm(forms.Form):
    scope_mode = forms.ChoiceField(
        choices=[("all", "Cały dostępny zakres"), ("selected", "Wybrane lokalizacje")],
        widget=forms.RadioSelect, initial="all", required=False, label="Zakres spisu",
    )
    branch = forms.ModelChoiceField(
        queryset=BranchProfile.objects.none(), required=False, label="Filia",
        empty_label="Cała organizacja",
    )
    root_locations = forms.ModelMultipleChoiceField(
        queryset=None,
        widget=forms.CheckboxSelectMultiple,
        label="Lokalizacje",
        required=False,
        error_messages={"required": "Wybierz co najmniej jedną lokalizację."},
    )
    asset_types = forms.MultipleChoiceField(
        choices=START_ASSET_TYPE_CHOICES,
        widget=forms.CheckboxSelectMultiple,
        label="Rodzaj",
        required=True,
        initial=DEFAULT_ASSET_TYPES,
        error_messages={"required": "Wybierz co najmniej jeden rodzaj."},
    )

    def __init__(self, *args, available_locations, branches=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.tree = StartLocationTree(available_locations)
        self.fields["root_locations"].queryset = available_locations
        self.fields["root_locations"].label_from_instance = lambda node: self.tree.paths[node.pk]
        self.fields["asset_types"].choices = get_inventory_asset_type_choices()
        self.branches_enabled = branches is not None
        if self.branches_enabled:
            self.fields["branch"].queryset = branches
            self.fields["branch"].label_from_instance = lambda branch: f"{branch.location.name} · {branch.location.code}"
        else:
            del self.fields["branch"]

    def clean(self):
        data = super().clean()
        if not self.branches_enabled and self.data.get("branch"):
            raise forms.ValidationError("Wybór filii nie jest dostępny w tym widoku.")
        if "branch" in self.errors or "root_locations" in self.errors or "scope_mode" in self.errors:
            return data
        branch = data.get("branch")
        ids = self.tree.subtree([branch.location_id]) if branch else set(self.tree.by_id)
        if data.get("scope_mode") == "all":
            roots = self.tree.minimal_roots(ids)
        else:
            selected = {node.pk for node in data.get("root_locations", [])}
            if not selected.issubset(ids):
                self.add_error("root_locations", "Wybrane lokalizacje nie należą do wskazanej filii.")
                return data
            roots = self.tree.minimal_roots(selected)
        if not roots:
            self.add_error("root_locations", "Wybierz co najmniej jedną lokalizację.")
        data["root_locations"] = roots
        return data


class SimpleInventorySessionStartForm(forms.Form):
    def __init__(self, *args, root_locations, **kwargs):
        super().__init__(*args, **kwargs)
        self.root_locations = list(root_locations)

    def clean(self):
        cleaned_data = super().clean()
        if not self.root_locations:
            raise forms.ValidationError("Nie masz przypisanych lokalizacji do inwentaryzacji.")
        return cleaned_data
