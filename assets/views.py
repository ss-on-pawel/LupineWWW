import uuid
import csv
import io
import json
from functools import wraps
from datetime import date

from accounts.utils import get_accessible_location_ids
from config.features import FeatureRequiredMixin, require_feature
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.core.paginator import EmptyPage, Paginator
from django.db import transaction, IntegrityError
from django.db.models import DateField, Exists, OuterRef, Q, Subquery
from django.http import FileResponse, Http404, HttpResponse, JsonResponse, StreamingHttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST, require_http_methods
from django.views.generic import CreateView, DetailView, ListView, TemplateView, UpdateView

import urllib.parse
from .csv_utils import safe_csv_value

from .withdrawals import withdraw_asset
from .models import AssetWithdrawal
from .filters import apply_asset_filters, get_asset_filter_ui_schema, parse_asset_filters
from .forms import AssetWithdrawalForm, AssetAttachmentForm, AssetForm, AssetTypeDictionaryForm, DepreciationPlanForm, OtDocumentForm
from .models import Asset, AssetAttachment, AssetChangeRequest, AssetDepreciationPlan, AssetHistoryEntry, AssetServiceAlert, AssetTypeDictionary
from .services import (
    approve_asset_change_request,
    capture_asset_history_values,
    get_asset_withdraw_capabilities,
    reject_asset_change_request,
    record_asset_field_changes,
    record_asset_history,
    serialize_asset_form_payload,
    user_requires_asset_change_approval,
)
from inventory.models import InventorySession, InventorySnapshotItem
from .importer import build_import_template_xlsx, import_assets_from_rows, parse_import_xlsx
from .report_utils import build_depreciation_report
from locations.models import Location, OrganizationSettings


ASSET_WITHDRAW_STATUSES = {
    Asset.Status.LIQUIDATED,
}


def _scoped_assets(user):
    ids = get_accessible_location_ids(user)
    return Asset.objects.all() if ids is None else Asset.objects.filter(location_fk_id__in=ids)


def _format_csv_date(value):
    return value.isoformat() if value else ""


def _format_csv_datetime(value):
    if not value:
        return ""
    return timezone.localtime(value).strftime("%Y-%m-%d %H:%M")


def _format_csv_decimal(value):
    return str(value) if value is not None else ""


def _format_csv_bool(value):
    return "Tak" if value else "Nie"


def _get_asset_current_quantity(asset):
    return asset.current_quantity


EXPORTABLE_ASSET_COLUMNS = {
    "inventory_number": {
        "label": "Nr inwentarzowy",
        "value": lambda asset, context: getattr(asset, 'effective_inventory_number', asset.inventory_number),
    },
    "name": {
        "label": "Nazwa",
        "value": lambda asset, context: asset.name,
    },
    "status": {
        "label": "Status",
        "value": lambda asset, context: asset.get_status_display(),
    },
    "location": {
        "label": "Lokalizacja",
        "value": lambda asset, context: asset.location,
    },
    "category": {
        "label": "Kategoria",
        "value": lambda asset, context: asset.category,
    },
    "updated_at": {
        "label": "Data modyfikacji",
        "value": lambda asset, context: _format_csv_datetime(asset.updated_at),
    },
    "purchase_value": {
        "label": "Wartość",
        "value": lambda asset, context: _format_csv_decimal(asset.purchase_value),
    },
    "current_quantity": {
        "label": "Ilość",
        "value": lambda asset, context: _get_asset_current_quantity(asset),
    },
    "asset_type": {
        "label": "Rodzaj",
        "value": lambda asset, context: _format_asset_type_display(asset, context["asset_type_names_by_code"]),
    },
    "manufacturer": {
        "label": "Producent",
        "value": lambda asset, context: asset.manufacturer,
    },
    "model": {
        "label": "Model",
        "value": lambda asset, context: asset.model,
    },
    "barcode": {
        "label": "Kod kreskowy",
        "value": lambda asset, context: asset.barcode,
    },
    "department": {
        "label": "Dział",
        "value": lambda asset, context: asset.department,
    },
    "organizational_unit": {
        "label": "Jednostka org.",
        "value": lambda asset, context: asset.organizational_unit,
    },
    "room": {
        "label": "Pomieszczenie",
        "value": lambda asset, context: asset.room,
    },
    "responsible_person": {
        "label": "Osoba odpowiedzialna",
        "value": lambda asset, context: _format_person(asset.responsible_person),
    },
    "current_user": {
        "label": "Aktualny użytkownik",
        "value": lambda asset, context: _format_person(asset.current_user),
    },
    "technical_condition": {
        "label": "Stan techniczny",
        "value": lambda asset, context: asset.get_technical_condition_display(),
    },
    "purchase_date": {
        "label": "Data zakupu",
        "value": lambda asset, context: _format_csv_date(asset.purchase_date),
    },
    "commissioning_date": {
        "label": "Przyjęcie do użycia",
        "value": lambda asset, context: _format_csv_date(asset.commissioning_date),
    },
    "ot_document_number": {
        "label": "Dokument OT",
        "value": lambda asset, context: asset.ot_document_number,
    },
    "invoice_number": {
        "label": "Nr dokumentu",
        "value": lambda asset, context: asset.invoice_number,
    },
    "external_id": {
        "label": "ID zewnętrzne",
        "value": lambda asset, context: asset.external_id,
    },
    "cost_center": {
        "label": "MPK / koszt",
        "value": lambda asset, context: asset.cost_center,
    },
    "last_inventory_date": {
        "label": "Ost. inwentaryzacja",
        "value": lambda asset, context: _format_csv_date(timezone.localtime(asset.last_inventory_at).date() if asset.last_inventory_at else asset.last_inventory_date),
    },
    "last_inventory_at": {
        "label": "Data inwent.",
        "value": lambda asset, context: _format_csv_datetime(asset.last_inventory_at),
    },
    "last_inventory_session_number": {
        "label": "Sesja inwent.",
        "value": lambda asset, context: (
            asset.last_inventory_session.number if asset.last_inventory_session_id else ""
        ),
    },
    "next_review_date": {
        "label": "Nast. przegląd",
        "value": lambda asset, context: _format_csv_date(asset.next_review_date),
    },
    "warranty_until": {
        "label": "Gwarancja do",
        "value": lambda asset, context: _format_csv_date(asset.warranty_until),
    },
    "insurance_until": {
        "label": "Ubezpieczenie do",
        "value": lambda asset, context: _format_csv_date(asset.insurance_until),
    },
    "serial_number": {
        "label": "Nr seryjny",
        "value": lambda asset, context: asset.serial_number,
    },
    "is_active": {
        "label": "Aktywny",
        "value": lambda asset, context: _format_csv_bool(asset.is_active),
    },
}


EXPORTABLE_ASSET_COLUMNS.update({
    "own_inventory_number": {"label": "Własny numer przed powiązaniem", "value": lambda asset, context: asset.inventory_number},
    "collection_kind": {"label": "Rodzaj powiązania", "value": lambda asset, context: {"set": "Zestaw", "group": "Grupa środków"}.get(getattr(asset, "collection_kind", None), "")},
    "collection_id": {"label": "ID zestawu / grupy", "value": lambda asset, context: getattr(asset, "collection_id_display", None)},
    "collection_role": {"label": "Rola w powiązaniu", "value": lambda asset, context: {"parent": "Środek nadrzędny", "member": "Element / członek"}.get(getattr(asset, "collection_role_display", None), "")},
})

def _user_can_review_asset_changes(user):
    if not getattr(user, "is_authenticated", False):
        return False
    if user.is_superuser:
        return True
    try:
        profile = user.profile
    except ObjectDoesNotExist:
        return False
    if profile.role in {profile.Role.ADMIN, profile.Role.MANAGER}:
        return True
    if profile.role == profile.Role.USER:
        return False
    return profile.can_approve_asset_changes


def _user_can_manage_asset_types(user):
    if not getattr(user, "is_authenticated", False):
        return False
    if user.is_superuser:
        return True
    if user.is_staff:
        return True
    try:
        profile = user.profile
    except ObjectDoesNotExist:
        return False
    if profile.role in {profile.Role.ADMIN, profile.Role.MANAGER}:
        return True
    return profile.can_approve_asset_changes


def _user_can_restore_asset(user):
    return bool(getattr(user, "is_authenticated", False))


def _user_can_bulk_withdraw_assets(user):
    return _user_can_restore_asset(user)


def _get_asset_form_location_queryset(user):
    accessible_location_ids = get_accessible_location_ids(user)
    queryset = Location.objects.filter(is_active=True).order_by("name", "id")
    if accessible_location_ids is None:
        return queryset
    if not accessible_location_ids:
        return queryset.none()
    return queryset.filter(id__in=accessible_location_ids)


class AssetTypeManagePermissionMixin(LoginRequiredMixin):
    def dispatch(self, request, *args, **kwargs):
        require_feature(request, "asset_type_settings")
        if not _user_can_manage_asset_types(request.user):
            raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)


class AssetTypeListView(AssetTypeManagePermissionMixin, ListView):
    model = AssetTypeDictionary
    template_name = "settings/asset_types.html"
    context_object_name = "asset_types"

    def get_queryset(self):
        return AssetTypeDictionary.objects.all().order_by("sort_order", "name")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "Rodzaje środków"
        return context


class AssetTypeCreateView(AssetTypeManagePermissionMixin, CreateView):
    model = AssetTypeDictionary
    form_class = AssetTypeDictionaryForm
    template_name = "settings/asset_type_form.html"
    success_url = reverse_lazy("settings:asset-types")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "Dodaj rodzaj"
        return context

    def form_valid(self, form):
        messages.success(self.request, "Rodzaj środka został zapisany.")
        return super().form_valid(form)


class AssetTypeUpdateView(AssetTypeManagePermissionMixin, UpdateView):
    model = AssetTypeDictionary
    form_class = AssetTypeDictionaryForm
    template_name = "settings/asset_type_form.html"
    success_url = reverse_lazy("settings:asset-types")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "Edytuj rodzaj"
        return context

    def form_valid(self, form):
        messages.success(self.request, "Rodzaj środka został zaktualizowany.")
        return super().form_valid(form)


@login_required
@require_POST
def asset_type_deactivate(request, pk):
    require_feature(request, "asset_type_settings")
    if not _user_can_manage_asset_types(request.user):
        raise PermissionDenied
    asset_type = get_object_or_404(AssetTypeDictionary, pk=pk)
    asset_type.is_active = False
    asset_type.save(update_fields=["is_active", "updated_at"])
    messages.success(request, "Rodzaj środka został dezaktywowany.")
    return redirect("settings:asset-types")


@login_required
@require_POST
def asset_type_activate(request, pk):
    require_feature(request, "asset_type_settings")
    if not _user_can_manage_asset_types(request.user):
        raise PermissionDenied
    asset_type = get_object_or_404(AssetTypeDictionary, pk=pk)
    asset_type.is_active = True
    asset_type.save(update_fields=["is_active", "updated_at"])
    messages.success(request, "Rodzaj środka został aktywowany.")
    return redirect("settings:asset-types")


def _can_review_queue(request):
    from config.features import feature_enabled
    return _user_can_review_asset_changes(request.user) and feature_enabled(request, "approval_queue")


def _change_error_message(error):
    if isinstance(error, ValidationError):
        return "; ".join(error.messages)
    if isinstance(error, PermissionDenied):
        return str(error) or "Brak uprawnień do rozpatrzenia tej zmiany."
    if isinstance(error, Http404):
        return "Dane źródłowe nie istnieją lub zgłaszający utracił do nich dostęp."
    return "Dane kolidują z istniejącym zapisem. Sprawdź kartotekę i zgłoś aktualną zmianę."


@login_required
def change_request_file_download(request, pk, file_id):
    queryset = AssetChangeRequest.objects.all()
    if not _can_review_queue(request):
        queryset = queryset.filter(requested_by=request.user)
    proposal = get_object_or_404(queryset, pk=pk)
    upload = get_object_or_404(proposal.proposal_files, pk=file_id)
    response = FileResponse(io.BytesIO(bytes(upload.data)), as_attachment=True,
        filename=upload.original_filename, content_type="application/octet-stream")
    response["X-Content-Type-Options"] = "nosniff"
    response["Cache-Control"] = "private, no-store"
    return response


def _scope_asset_change_request_queryset(queryset, user):
    accessible_location_ids = get_accessible_location_ids(user)
    if accessible_location_ids is None:
        return queryset
    if not accessible_location_ids:
        return queryset.none()
    loc_ids = list(accessible_location_ids)
    return queryset.filter(
        Q(operation=AssetChangeRequest.Operation.UPDATE, asset__location_fk_id__in=loc_ids)
        | Q(operation=AssetChangeRequest.Operation.CREATE, payload__location_fk__in=loc_ids)
    )


def get_asset_change_diff(change_request):
    payload = change_request.payload if isinstance(change_request.payload, dict) else {}
    if change_request.operation != AssetChangeRequest.Operation.UPDATE:
        return []

    current = payload.get("current")
    proposed = payload.get("proposed")
    if not isinstance(current, dict) or not isinstance(proposed, dict):
        return []

    field_names = sorted(set(current) | set(proposed))
    return [
        {
            "field": field_name,
            "current": current.get(field_name),
            "proposed": proposed.get(field_name),
        }
        for field_name in field_names
        if current.get(field_name) != proposed.get(field_name)
    ]


CHANGE_LIST_FIELD_LABELS = {
    "name": "Nazwa",
    "inventory_number": "Nr inw.",
    "value": "Wartość",
    "purchase_value": "Wartość",
    "location": "Lokalizacja",
    "status": "Status",
    "type": "Typ",
    "asset_type": "Typ",
    "condition": "Stan",
    "technical_condition": "Stan",
    "responsible_person": "Odpowiedzialny",
}

CHANGE_LIST_FIELD_ORDER = [
    "name",
    "inventory_number",
    "value",
    "purchase_value",
    "location",
    "status",
    "type",
    "asset_type",
    "condition",
    "technical_condition",
    "responsible_person",
]


def _format_change_list_value(value):
    if value is None:
        return "-"
    return value


def get_asset_change_list_summary(change_request):
    if change_request.operation == AssetChangeRequest.Operation.CREATE:
        return {"create": True, "rows": [], "remaining_count": 0}

    diff_rows = get_asset_change_diff(change_request)
    diff_by_field = {row["field"]: row for row in diff_rows}
    ordered_fields = [
        field_name
        for field_name in CHANGE_LIST_FIELD_ORDER
        if field_name in diff_by_field
    ]
    ordered_fields.extend(
        row["field"]
        for row in diff_rows
        if row["field"] not in ordered_fields
    )
    rows = [
        {
            "label": CHANGE_LIST_FIELD_LABELS.get(field_name, field_name),
            "current": _format_change_list_value(diff_by_field[field_name]["current"]),
            "proposed": _format_change_list_value(diff_by_field[field_name]["proposed"]),
        }
        for field_name in ordered_fields
    ]
    return {
        "create": False,
        "rows": rows[:3],
        "remaining_count": max(len(rows) - 3, 0),
    }


@method_decorator(never_cache, name="dispatch")
class AssetListView(LoginRequiredMixin, TemplateView):
    template_name = "assets/asset_list.html"
    asset_list_mode = "active"
    page_title = "Ewidencja środków"
    api_url = reverse_lazy("assets:api-list")
    mode_description = ""
    mode_switch_label = "Archiwum"
    mode_switch_url_name = "assets:archive"

    def _get_asset_change_decision_summary(self):
        user = self.request.user
        if _user_can_review_asset_changes(user):
            return None

        try:
            profile = user.profile
        except ObjectDoesNotExist:
            return None

        if profile.role != profile.Role.USER:
            return None

        decided_requests = AssetChangeRequest.objects.filter(
            requested_by=user,
            status__in=[
                AssetChangeRequest.Status.APPROVED,
                AssetChangeRequest.Status.REJECTED,
            ],
        )
        approved_count = decided_requests.filter(status=AssetChangeRequest.Status.APPROVED).count()
        rejected_count = decided_requests.filter(status=AssetChangeRequest.Status.REJECTED).count()

        if not approved_count and not rejected_count:
            return None

        return {
            "approved_count": approved_count,
            "rejected_count": rejected_count,
        }

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = self.page_title
        context["status_options"] = Asset.Status.choices
        location_assets = _scoped_assets(self.request.user)
        branch = None
        if self.request.GET.get('branch'):
            from locations.branch_services import get_branch_scope
            branch, ids, _ = get_branch_scope(self.request, self.request.GET['branch'])
            location_assets = location_assets.filter(location_fk_id__in=ids)
        context['asset_branch'] = branch
        context["location_options"] = list(
            location_assets.exclude(location="")
            .order_by("location")
            .values_list("location", flat=True)
            .distinct()
        )
        context["filter_schema"] = get_asset_filter_ui_schema()
        context["asset_change_decision_summary"] = self._get_asset_change_decision_summary()
        context["asset_list_mode"] = self.asset_list_mode
        context["asset_list_description"] = self.mode_description
        context["asset_api_url"] = self.api_url
        context["asset_export_url"] = reverse("assets:api-export")
        context["asset_mode_switch_label"] = self.mode_switch_label
        context["asset_mode_switch_url"] = reverse(self.mode_switch_url_name)
        if branch:
            context['asset_mode_switch_url'] += '?branch=' + str(branch.pk)
        return context


class AssetArchiveListView(FeatureRequiredMixin, AssetListView):
    feature_key = "asset_archive"
    asset_list_mode = "archive"
    page_title = "Archiwum środków"
    api_url = "/api/assets/?asset_scope=archive"
    mode_description = "Widok środków wycofanych z aktywnej ewidencji."
    mode_switch_label = "Aktywna Ewidencja"
    mode_switch_url_name = "assets:list"


class AssetChangeRequestListView(LoginRequiredMixin, ListView):
    feature_key = "approval_queue"
    model = AssetChangeRequest
    template_name = "assets/asset_change_list.html"
    context_object_name = "change_requests"
    paginate_by = 50

    def get_queryset(self):
        queryset = (
            AssetChangeRequest.objects
            .select_related("requested_by", "reviewed_by", "asset")
            .order_by("-created_at")
        )
        if _can_review_queue(self.request) and self.request.GET.get("mine") != "1":
            queryset = _scope_asset_change_request_queryset(queryset, self.request.user)
        else:
            queryset = queryset.filter(requested_by=self.request.user)

        status = self.request.GET.get("status", AssetChangeRequest.Status.PENDING)
        if status != "all":
            if status not in AssetChangeRequest.Status.values:
                status = AssetChangeRequest.Status.PENDING
            queryset = queryset.filter(status=status)

        operation = self.request.GET.get("operation", "all")
        if operation != "all":
            if operation in AssetChangeRequest.Operation.values:
                queryset = queryset.filter(operation=operation)

        return queryset

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        status = self.request.GET.get("status", AssetChangeRequest.Status.PENDING)
        if status != "all" and status not in AssetChangeRequest.Status.values:
            status = AssetChangeRequest.Status.PENDING
        operation = self.request.GET.get("operation", "all")
        if operation != "all" and operation not in AssetChangeRequest.Operation.values:
            operation = "all"
        context["page_title"] = "Kolejka zmian" if _can_review_queue(self.request) else "Moje wnioski"
        context["can_review_queue"] = _can_review_queue(self.request)
        context["selected_status"] = status
        context["selected_operation"] = operation
        context["status_options"] = AssetChangeRequest.Status.choices
        context["operation_options"] = AssetChangeRequest.Operation.choices
        for change_request in context["change_requests"]:
            change_request.change_list_summary = get_asset_change_list_summary(change_request)
            change_request.can_decide = _can_review_queue(self.request) and change_request.requested_by_id != self.request.user.pk
        return context


class AssetChangeRequestDetailView(LoginRequiredMixin, DetailView):
    feature_key = "approval_queue"
    model = AssetChangeRequest
    template_name = "assets/asset_change_detail.html"
    context_object_name = "change_request"

    def get_queryset(self):
        queryset = AssetChangeRequest.objects.select_related("requested_by", "reviewed_by", "asset")
        if _can_review_queue(self.request):
            return _scope_asset_change_request_queryset(queryset, self.request.user)
        return queryset.filter(requested_by=self.request.user)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "Szczegóły zmiany"
        context["change_diff"] = get_asset_change_diff(self.object)
        context["can_decide"] = _can_review_queue(self.request) and self.object.requested_by_id != self.request.user.pk
        if self.object.operation == "command":
            from .change_queue import proposal_rows
            context["proposal_rows"] = proposal_rows(self.object)
            context["proposal_files"] = self.object.proposal_files.all()
            sources = self.object.payload.get("baseline", [])
            context["proposal_target_count"] = len(sources)
            context["proposal_targets"] = [
                row["values"].get("name") or row["values"].get("full_name") or f'{row["model"]} #{row["pk"]}'
                for row in sources if row["model"] in {"assets.asset", "locations.location", "assets.assetcollection", "assets.assettypedictionary", "locations.organizationsettings"}
            ][:20]
        context["payload_items"] = (
            self.object.payload.items()
            if isinstance(self.object.payload, dict)
            else []
        )
        return context


@login_required
@require_POST
def asset_change_approve(request, pk):
    require_feature(request, "approval_queue")
    if not _user_can_review_asset_changes(request.user):
        raise PermissionDenied

    queryset = _scope_asset_change_request_queryset(
        AssetChangeRequest.objects.select_related("requested_by", "reviewed_by", "asset"),
        request.user,
    )
    change_request = get_object_or_404(queryset, pk=pk)

    try:
        if change_request.operation == "command":
            from .change_queue import approve_command
            approve_command(change_request, request.user, request)
        else:
            approve_asset_change_request(change_request, request.user)
        messages.success(request, "Zmiana została zatwierdzona i zapisana.")
    except (ValidationError, PermissionDenied, Http404, IntegrityError) as error:
        messages.error(request, _change_error_message(error))

    return redirect("assets:change-detail", pk=change_request.pk)


@login_required
@require_POST
def asset_change_bulk_approve(request):
    require_feature(request, "approval_queue")
    if not _user_can_review_asset_changes(request.user):
        raise PermissionDenied

    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "Invalid JSON"}, status=400)

    ids = payload.get("ids")
    if not isinstance(ids, list) or any(not isinstance(item, int) or isinstance(item, bool) for item in ids):
        return JsonResponse({"error": "ids must be a list of integers"}, status=400)

    queryset = _scope_asset_change_request_queryset(
        AssetChangeRequest.objects.select_related("requested_by", "reviewed_by", "asset"),
        request.user,
    ).filter(
        pk__in=ids,
        status=AssetChangeRequest.Status.PENDING,
    )

    approved_count = 0
    failures = []
    for change_request in queryset:
        try:
            if change_request.operation == "command":
                from .change_queue import approve_command
                approve_command(change_request, request.user, request)
            else:
                approve_asset_change_request(change_request, request.user)
        except (ValidationError, PermissionDenied, Http404, IntegrityError) as error:
            failures.append({"id": change_request.pk, "error": _change_error_message(error)})
            continue
        approved_count += 1

    return JsonResponse({
        "approved_count": approved_count,
        "skipped_count": len(ids) - approved_count,
        "failures": failures,
    })


@login_required
@require_POST
def asset_change_bulk_reject(request):
    require_feature(request, "approval_queue")
    if not _user_can_review_asset_changes(request.user):
        raise PermissionDenied

    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "Invalid JSON"}, status=400)

    ids = payload.get("ids")
    if not isinstance(ids, list) or any(not isinstance(item, int) or isinstance(item, bool) for item in ids):
        return JsonResponse({"error": "ids must be a list of integers"}, status=400)

    comment = payload.get("comment")
    if not isinstance(comment, str):
        return JsonResponse({"error": "comment must be a string"}, status=400)

    comment = comment.strip()
    if not comment:
        return JsonResponse({"error": "comment is required"}, status=400)

    queryset = _scope_asset_change_request_queryset(
        AssetChangeRequest.objects.select_related("requested_by", "reviewed_by", "asset"),
        request.user,
    ).filter(
        pk__in=ids,
        status=AssetChangeRequest.Status.PENDING,
    )

    rejected_count = 0
    for change_request in queryset:
        try:
            reject_asset_change_request(change_request, request.user, comment)
        except (ValidationError, PermissionDenied):
            continue
        rejected_count += 1

    return JsonResponse({
        "rejected": rejected_count,
        "skipped": len(ids) - rejected_count,
    })


@login_required
@require_POST
def asset_change_reject(request, pk):
    require_feature(request, "approval_queue")
    if not _user_can_review_asset_changes(request.user):
        raise PermissionDenied

    queryset = _scope_asset_change_request_queryset(
        AssetChangeRequest.objects.select_related("requested_by", "reviewed_by", "asset"),
        request.user,
    )
    change_request = get_object_or_404(queryset, pk=pk)
    comment = request.POST.get("comment", "")

    try:
        reject_asset_change_request(change_request, request.user, comment)
    except (ValidationError, PermissionDenied) as error:
        messages.error(request, _change_error_message(error))

    return redirect("assets:change-detail", pk=change_request.pk)


def _ot_number_conflicts_as_form_errors(method):
    @wraps(method)
    def wrapped(self, form):
        try:
            return method(self, form)
        except (ValidationError, IntegrityError) as error:
            from .scan_codes import is_scan_code_conflict, MESSAGE
            if isinstance(error, IntegrityError) and is_scan_code_conflict(error):
                form.add_error('barcode', MESSAGE)
                return self.form_invalid(form)
            if hasattr(error, "message_dict") and "ot_document_number" in error.message_dict:
                form.add_error("ot_document_number", error.message_dict["ot_document_number"])
                return self.form_invalid(form)
            raise
    return wrapped


class AssetCreateView(LoginRequiredMixin, CreateView):
    model = Asset
    form_class = AssetForm
    template_name = "assets/asset_form.html"
    success_url = reverse_lazy("assets:list")

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['location_queryset'] = _get_asset_form_location_queryset(self.request.user)
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "Dodaj składnik majątku"
        return context

    @_ot_number_conflicts_as_form_errors
    def form_valid(self, form):
        if user_requires_asset_change_approval(self.request.user):
            AssetChangeRequest.objects.create(
                requested_by=self.request.user,
                operation=AssetChangeRequest.Operation.CREATE,
                status=AssetChangeRequest.Status.PENDING,
                asset=None,
                payload=serialize_asset_form_payload(form.cleaned_data, exclude_system_managed=True),
            )
            messages.success(self.request, "Zmiana została przekazana do akceptacji.")
            return redirect(self.success_url)

        response = super().form_valid(form)
        record_asset_history(
            asset=self.object,
            operator=self.request.user,
            event_type="created",
            description="Utworzono środek",
        )
        messages.success(self.request, "Składnik majątku został zapisany.")
        return response


class AssetUpdateView(LoginRequiredMixin, UpdateView):
    model = Asset
    form_class = AssetForm
    template_name = "assets/asset_form.html"
    context_object_name = "asset"

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["location_queryset"] = _get_asset_form_location_queryset(self.request.user)
        kwargs["preserve_catalogued"] = True
        return kwargs

    def get_queryset(self):
        queryset = super().get_queryset()
        queryset = queryset.filter(is_active=True)
        accessible_location_ids = get_accessible_location_ids(self.request.user)
        if accessible_location_ids is None:
            return queryset
        return queryset.filter(location_fk_id__in=accessible_location_ids)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "Edytuj składnik majątku"
        return context

    @_ot_number_conflicts_as_form_errors
    @transaction.atomic
    def form_valid(self, form):
        current = self.get_queryset().select_for_update().get(pk=self.object.pk)
        expected = form.cleaned_data.get('expected_updated_at')
        if expected and expected != current.updated_at.isoformat():
            form.add_error(None, 'Kartoteka zmieniła się od otwarcia formularza. Odśwież kartę i ponów edycję.')
            return self.form_invalid(form)
        if user_requires_asset_change_approval(self.request.user):
            current_asset = self.get_queryset().get(pk=self.object.pk)
            current_payload = {
                field_name: getattr(current_asset, field_name)
                for field_name in form.fields
            }
            payload = {
                "current": serialize_asset_form_payload(current_payload, exclude_system_managed=True),
                "proposed": serialize_asset_form_payload(form.cleaned_data, exclude_system_managed=True),
            }
            existing_pending = AssetChangeRequest.objects.filter(
                operation=AssetChangeRequest.Operation.UPDATE,
                status=AssetChangeRequest.Status.PENDING,
                asset=current_asset,
            ).first()
            if existing_pending and existing_pending.requested_by_id != self.request.user.pk:
                messages.error(self.request, "Dla tego środka istnieje już oczekujący wniosek innego użytkownika.")
                return redirect(self.get_success_url())
            if existing_pending:
                existing_pending.payload = payload
                existing_pending.save(update_fields=["payload", "updated_at"])
                messages.success(self.request, "Oczekująca zmiana została zaktualizowana.")
            else:
                AssetChangeRequest.objects.create(
                    requested_by=self.request.user,
                    operation=AssetChangeRequest.Operation.UPDATE,
                    status=AssetChangeRequest.Status.PENDING,
                    asset=current_asset,
                    payload=payload,
                )
                messages.success(self.request, "Zmiana została przekazana do akceptacji.")
            return redirect(self.get_success_url())

        before_asset = (
            self.get_queryset()
            .select_related("asset_type_ref", "location_fk", "responsible_person", "current_user")
            .get(pk=self.object.pk)
        )
        before_values = capture_asset_history_values(before_asset)
        response = super().form_valid(form)
        record_asset_field_changes(
            asset=self.object,
            operator=self.request.user,
            before_values=before_values,
        )
        messages.success(self.request, "Składnik majątku został zaktualizowany.")
        return response

    def get_success_url(self):
        return reverse("assets:detail", kwargs={"id": self.object.pk})


@login_required
def asset_detail(request, id):
    asset = get_object_or_404(Asset.objects.select_related("asset_type_ref"), pk=id)
    if not asset.is_active:
        require_feature(request, "asset_archive")
    accessible_location_ids = get_accessible_location_ids(request.user)
    if accessible_location_ids is not None and asset.location_fk_id not in accessible_location_ids:
        raise Http404

    branch_return_url = ''
    if request.GET.get('branch'):
        from locations.branch_services import get_branch_scope
        from django.utils.http import url_has_allowed_host_and_scheme
        branch, ids, _ = get_branch_scope(request, request.GET['branch'])
        if asset.location_fk_id not in ids:
            raise Http404
        branch_return_url = reverse('assets:list') + '?branch=' + str(branch.pk)
        legacy_return_url = reverse('branches:catalog', args=[branch.pk])
        candidate = request.GET.get('next', '')
        if candidate.startswith(legacy_return_url + '?') and url_has_allowed_host_and_scheme(candidate, allowed_hosts={request.get_host()}):
            branch_return_url = candidate
        from urllib.parse import urlsplit, parse_qs
        target = urlsplit(candidate)
        if (target.path in (reverse('assets:list'), reverse('assets:archive'))
                and parse_qs(target.query).get('branch') == [str(branch.pk)]
                and url_has_allowed_host_and_scheme(candidate, allowed_hosts={request.get_host()})):
            branch_return_url = candidate

    asset_type_names_by_code = dict(AssetTypeDictionary.objects.values_list("code", "name"))
    from .collection_views import collection_context
    collection_info = collection_context(asset, request.user, request=request)
    history_entries = asset.history_entries.select_related("operator").order_by("-occurred_at", "-id")[:50]
    is_in_active_inventory = InventorySnapshotItem.objects.filter(
        asset_id_snapshot=asset.pk,
        session__status=InventorySession.Status.ACTIVE,
    ).exists()
    attachments = asset.attachments.select_related("uploaded_by").order_by("-uploaded_at")
    return render(
        request,
        "assets/asset_detail.html",
        {
            "asset": asset,
            "collection_info": collection_info,
            "can_restore_asset": (not asset.is_active) and _user_can_restore_asset(request.user),
            "can_delete_attachment": _user_can_restore_asset(request.user),
            "asset_type_display": _format_asset_type_display(asset, asset_type_names_by_code),
            "withdraw_capabilities": get_asset_withdraw_capabilities(asset),
            "withdrawal_form": AssetWithdrawalForm(initial={"action_date": timezone.localdate(), "request_id": uuid.uuid4(), "expected_quantity": asset.current_quantity}),
            "withdrawals": asset.withdrawals.select_related("operator").all(),
            "history_entries": history_entries,
            "is_in_active_inventory": is_in_active_inventory,
            "runtime_status": "inventory" if is_in_active_inventory else "",
            "runtime_status_display": "Inwentaryzowany" if is_in_active_inventory else "",
            "withdraw_status_options": [
                (Asset.Status.LIQUIDATED, dict(Asset.Status.choices)[Asset.Status.LIQUIDATED]),
            ],
            "page_title": "Karta środka",
            "branch_return_url": branch_return_url,
            "attachments": attachments,
            "attachment_form": AssetAttachmentForm(),
            "service_alerts": asset.service_alerts.filter(status=AssetServiceAlert.Status.ACTIVE).order_by("alert_date"),
            "can_manage_service_alerts": _user_can_restore_asset(request.user),
        },
    )


@login_required
@require_POST
def asset_set_catalogued(request, id):
    value = request.POST.get("is_catalogued", "0")
    expected = request.POST.get("expected_catalogued")
    if value not in {"0", "1"} or expected not in {"0", "1"}:
        return HttpResponse("Nieprawidłowa wartość oznaczenia.", status=400)
    desired = value == "1"
    with transaction.atomic():
        asset = get_object_or_404(Asset.objects.select_for_update(), pk=id, is_active=True)
        location_ids = get_accessible_location_ids(request.user)
        if location_ids is not None and asset.location_fk_id not in location_ids:
            raise Http404
        if asset.is_catalogued == desired:
            return redirect("assets:detail", id=asset.pk)
        if asset.is_catalogued != (expected == "1"):
            return HttpResponse("Oznaczenie zmieniło się w innej karcie. Odśwież kartę środka.", status=409)
        if user_requires_asset_change_approval(request.user) and AssetChangeRequest.objects.filter(asset=asset, status=AssetChangeRequest.Status.PENDING).exists():
            return HttpResponse("Środek ma oczekującą zmianę. Najpierw rozpatrz wniosek.", status=409)
        if user_requires_asset_change_approval(request.user):
            current = serialize_asset_form_payload(
                {name: getattr(asset, name) for name in AssetForm.Meta.fields},
                exclude_system_managed=True,
            )
            proposed = dict(current, is_catalogued=desired)
            AssetChangeRequest.objects.create(asset=asset, requested_by=request.user,
                operation=AssetChangeRequest.Operation.UPDATE,
                payload={"current": current, "proposed": proposed})
            messages.success(request, "Zmiana katalogowania została przekazana do akceptacji.")
        else:
            # A one-field action must not normalize unrelated legacy asset data.
            Asset.objects.filter(pk=asset.pk).update(is_catalogued=desired, updated_at=timezone.now())
            record_asset_history(asset=asset, operator=request.user,
                event_type=AssetHistoryEntry.EventType.UPDATED,
                description="Zmieniono oznaczenie katalogowania", field_name="is_catalogued",
                old_value="Tak" if asset.is_catalogued else "Nie",
                new_value="Tak" if desired else "Nie")
            messages.success(request, "Oznaczenie katalogowania zapisane.")
    return redirect("assets:detail", id=asset.pk)


@login_required
@require_POST
@transaction.atomic
def asset_restore(request, id):
    require_feature(request, "asset_archive")
    if not _user_can_restore_asset(request.user):
        raise PermissionDenied

    asset = get_object_or_404(Asset.objects.select_for_update(of=("self",)).select_related("asset_type_ref", "location_fk"), pk=id)
    accessible_location_ids = get_accessible_location_ids(request.user)
    if accessible_location_ids is not None and asset.location_fk_id not in accessible_location_ids:
        raise Http404

    from .collection_safety import validate_individual_withdrawal
    try:
        validate_individual_withdrawal([asset.pk])
    except ValidationError as error:
        return HttpResponse('; '.join(error.messages), status=409)
    if asset.is_active:
        return HttpResponse("Asset is already active.", status=400)

    asset.status = Asset.Status.ACTIVE
    asset.is_active = True
    asset.updated_at = timezone.now()
    asset.save(update_fields=["status", "is_active", "updated_at"])

    record_asset_history(
        asset=asset,
        operator=request.user,
        event_type=AssetHistoryEntry.EventType.RESTORED,
        description="Przywrócono środek z Archiwum do Ewidencji.",
        old_value="Archiwum",
        new_value="Aktywna Ewidencja",
        field_name="is_active",
    )
    messages.success(request, "Środek został przywrócony do Ewidencji.")
    return redirect("assets:detail", id=asset.pk)


@login_required
@require_POST
@transaction.atomic
def asset_withdraw(request, id):
    require_feature(request, "asset_withdraw")
    asset = get_object_or_404(Asset.objects.select_for_update(of=("self",)).select_related("asset_type_ref", "location_fk"), pk=id)
    accessible_location_ids = get_accessible_location_ids(request.user)
    if accessible_location_ids is not None and asset.location_fk_id not in accessible_location_ids:
        raise Http404

    if request.POST.get("status") not in (None, "", Asset.Status.LIQUIDATED):
        return HttpResponse("Invalid withdraw status.", status=400)
    if not asset.is_active and not AssetWithdrawal.objects.filter(asset=asset, request_id=request.POST.get("request_id") or None).exists():
        return HttpResponse("Asset is already archived.", status=400)
    form = AssetWithdrawalForm(request.POST)
    if not form.is_valid():
        messages.error(request, " ".join(str(e) for errors in form.errors.values() for e in errors))
        return redirect("assets:detail", id=asset.pk)
    try:
        raw_quantity = request.POST.get("withdraw_quantity", "").strip()
        quantity = int(raw_quantity) if raw_quantity else None
        withdraw_asset(asset_id=asset.pk, operator=request.user, data=form.cleaned_data, quantity=quantity)
    except (ValidationError, ValueError) as error:
        messages.error(request, "; ".join(error.messages) if isinstance(error, ValidationError) else "Nieprawidłowa ilość.")
    else:
        messages.success(request, "Zapisano wycofanie z ewidencji.")
    return redirect("assets:detail", id=asset.pk)


@login_required
@require_POST
def asset_attachment_upload(request, asset_id):
    require_feature(request, "asset_attachments")
    asset = get_object_or_404(Asset, pk=asset_id)
    accessible_location_ids = get_accessible_location_ids(request.user)
    if accessible_location_ids is not None and asset.location_fk_id not in accessible_location_ids:
        raise Http404

    form = AssetAttachmentForm(request.POST, request.FILES)
    if not form.is_valid():
        messages.error(request, "Nie udało się dodać załącznika: nieprawidłowe dane.")
        return redirect("assets:detail", id=asset.pk)

    uploaded_file = form.cleaned_data["file"]
    AssetAttachment.objects.create(
        asset=asset,
        file=uploaded_file,
        title=form.cleaned_data["title"],
        original_filename=uploaded_file.name,
        content_type=uploaded_file.content_type or "application/octet-stream",
        size_bytes=uploaded_file.size,
        uploaded_by=request.user,
    )
    messages.success(request, "Załącznik został dodany.")
    return redirect("assets:detail", id=asset.pk)


@login_required
def asset_attachment_download(request, asset_id, attachment_id):
    require_feature(request, "asset_attachments")
    asset = get_object_or_404(Asset, pk=asset_id)
    accessible_location_ids = get_accessible_location_ids(request.user)
    if accessible_location_ids is not None and asset.location_fk_id not in accessible_location_ids:
        raise Http404

    attachment = get_object_or_404(AssetAttachment, pk=attachment_id, asset=asset)
    try:
        file_handle = attachment.file.open("rb")
    except FileNotFoundError:
        raise Http404

    encoded_name = urllib.parse.quote(attachment.original_filename, safe="")
    response = FileResponse(file_handle, content_type="application/octet-stream")
    response["Content-Disposition"] = f"attachment; filename*=UTF-8''{encoded_name}"
    response["X-Content-Type-Options"] = "nosniff"
    return response


@login_required
@require_POST
def asset_attachment_delete(request, asset_id, attachment_id):
    require_feature(request, "asset_attachments")
    if not _user_can_restore_asset(request.user):
        raise PermissionDenied

    asset = get_object_or_404(Asset, pk=asset_id)
    accessible_location_ids = get_accessible_location_ids(request.user)
    if accessible_location_ids is not None and asset.location_fk_id not in accessible_location_ids:
        raise Http404

    attachment = get_object_or_404(AssetAttachment, pk=attachment_id, asset=asset)
    if attachment.is_protected:
        messages.error(request, "Nie można usunąć chronionego dokumentu formalnego.")
        return redirect("assets:detail", id=asset.pk)
    if attachment.service_completions.exists():
        messages.error(request, "Nie można usunąć protokołu powiązanego z historią serwisu.")
        return redirect("assets:detail", id=asset.pk)
    storage, filename = attachment.file.storage, attachment.file.name
    attachment.delete()
    transaction.on_commit(lambda: storage.delete(filename))
    messages.success(request, "Załącznik został usunięty.")
    return redirect("assets:detail", id=asset.pk)


@login_required
@require_POST
def asset_service_alert_create(request, asset_id):
    require_feature(request, "service_alerts")
    asset = get_object_or_404(Asset, pk=asset_id)
    accessible_location_ids = get_accessible_location_ids(request.user)
    if accessible_location_ids is not None and asset.location_fk_id not in accessible_location_ids:
        raise Http404

    reason = request.POST.get("reason", "").strip()
    alert_date_raw = request.POST.get("alert_date", "").strip()

    if not reason:
        messages.error(request, "Powód alertu nie może być pusty.")
        return redirect("assets:detail", id=asset.pk)

    if not alert_date_raw:
        messages.error(request, "Data alertu jest wymagana.")
        return redirect("assets:detail", id=asset.pk)

    try:
        alert_date = date.fromisoformat(alert_date_raw)
    except ValueError:
        messages.error(request, "Nieprawidłowy format daty alertu.")
        return redirect("assets:detail", id=asset.pk)

    AssetServiceAlert.objects.create(
        asset=asset,
        reason=reason,
        alert_date=alert_date,
        status=AssetServiceAlert.Status.ACTIVE,
        created_by=request.user,
    )
    messages.success(request, "Alert serwisowy został dodany.")
    return redirect("assets:detail", id=asset.pk)


@login_required
@require_POST
def asset_service_alert_resolve(request, alert_id):
    require_feature(request, "service_alerts")
    if not _user_can_restore_asset(request.user):
        raise PermissionDenied

    alert = get_object_or_404(
        AssetServiceAlert.objects.select_related("asset"),
        pk=alert_id,
        status=AssetServiceAlert.Status.ACTIVE,
    )
    asset = alert.asset
    accessible_location_ids = get_accessible_location_ids(request.user)
    if accessible_location_ids is not None and asset.location_fk_id not in accessible_location_ids:
        raise Http404

    new_status = request.POST.get("status", "").strip()
    if new_status not in {AssetServiceAlert.Status.DONE, AssetServiceAlert.Status.CANCELLED}:
        messages.error(request, "Nieprawidłowy status zamknięcia alertu.")
        return redirect("assets:detail", id=asset.pk)

    alert.status = new_status
    alert.resolved_by = request.user
    alert.resolved_at = timezone.now()
    alert.save(update_fields=["status", "resolved_by", "resolved_at"])

    messages.success(request, "Alert serwisowy został zamknięty.")
    return redirect("assets:detail", id=asset.pk)


def _format_asset_type_display(asset, asset_type_names_by_code=None):
    if asset.asset_type_ref_id and asset.asset_type_ref:
        return asset.asset_type_ref.name

    asset_type_names_by_code = asset_type_names_by_code or {}
    dictionary_name = asset_type_names_by_code.get(asset.asset_type)
    if dictionary_name:
        return dictionary_name

    legacy_display = asset.get_asset_type_display()
    return legacy_display or asset.asset_type


def build_asset_list_queryset(request):
    search = request.GET.get("search", "").strip()
    status = request.GET.get("status", "").strip()
    location = request.GET.get("location", "").strip()
    ordering = request.GET.get("ordering", "-updated_at").strip() or "-updated_at"
    asset_scope = request.GET.get("asset_scope", "active").strip()
    if asset_scope == 'archive':
        require_feature(request, 'asset_archive')
    if asset_scope not in {"active", "archive"}:
        asset_scope = "active"

    queryset = (
        Asset.objects.select_related("responsible_person", "current_user", "asset_type_ref", "last_inventory_session")
        .only(
            "id",
            "inventory_number",
            "name",
            "asset_type",
            "asset_type_ref",
            "asset_type_ref__code",
            "asset_type_ref__name",
            "current_quantity",
            "category",
            "manufacturer",
            "model",
            "serial_number",
            "barcode",
            "purchase_date",
            "commissioning_date",
            "purchase_value",
            "invoice_number",
            "ot_document_number",
            "external_id",
            "cost_center",
            "organizational_unit",
            "department",
            "location",
            "room",
            "status",
            "technical_condition",
            "last_inventory_date",
            "last_inventory_session",
            "last_inventory_session__number",
            "last_inventory_at",
            "next_review_date",
            "warranty_until",
            "insurance_until",
            "is_active",
            "updated_at",
            "responsible_person__username",
            "responsible_person__first_name",
            "responsible_person__last_name",
            "current_user__username",
            "current_user__first_name",
            "current_user__last_name",
        )
    )

    location_ids = get_accessible_location_ids(request.user)
    if location_ids is not None:
        queryset = queryset.filter(location_fk_id__in=location_ids)

    branch_ids = None
    if request.GET.get('branch'):
        from locations.branch_services import get_branch_scope
        _, branch_ids, _ = get_branch_scope(request, request.GET['branch'])
        queryset = queryset.filter(location_fk_id__in=branch_ids)

    from .models import AssetCollectionMembership
    from django.db.models import F, Case, When, Value, CharField
    from django.db.models.functions import Coalesce
    visible_parent_assets = _scoped_assets(request.user)
    if branch_ids is not None:
        visible_parent_assets = visible_parent_assets.filter(location_fk_id__in=branch_ids)
    visible_parent_assets = visible_parent_assets.values('pk')
    member_links = AssetCollectionMembership.objects.filter(asset_id=OuterRef('pk'), left_at__isnull=True)
    parent_number = member_links.filter(role='member', collection__kind='set',
        collection__memberships__role='parent', collection__memberships__left_at__isnull=True,
        collection__memberships__asset_id__in=visible_parent_assets).values('collection__memberships__asset__inventory_number')[:1]
    queryset = queryset.annotate(effective_inventory_number=Case(When(Exists(member_links.filter(role='member', collection__kind='set')), then=Coalesce(Subquery(parent_number), Value('—'))), default=F('inventory_number'), output_field=CharField()),
        collection_kind=Subquery(member_links.values('collection__kind')[:1]),
        collection_id_display=Subquery(member_links.values('collection_id')[:1]),
        collection_role_display=Subquery(member_links.values('role')[:1]))
    if search:
        queryset = queryset.filter(
            Q(effective_inventory_number__icontains=search) | Q(inventory_number__icontains=search) | Q(barcode__icontains=search)
            | Q(name__icontains=search)
            | Q(location__icontains=search)
        )

    if status:
        queryset = queryset.filter(status=status)

    if location:
        queryset = queryset.filter(location=location)

    active_inventory_items = InventorySnapshotItem.objects.filter(
        asset_id_snapshot=OuterRef("pk"),
        session__status=InventorySession.Status.ACTIVE,
    )
    pending_update_requests = AssetChangeRequest.objects.filter(
        operation=AssetChangeRequest.Operation.UPDATE,
        status=AssetChangeRequest.Status.PENDING,
        asset=OuterRef("pk"),
    )
    rejected_update_requests = AssetChangeRequest.objects.filter(
        operation=AssetChangeRequest.Operation.UPDATE,
        status=AssetChangeRequest.Status.REJECTED,
        asset=OuterRef("pk"),
    )
    rejected_update_comment_requests = rejected_update_requests
    if not _user_can_review_asset_changes(request.user):
        rejected_update_comment_requests = rejected_update_comment_requests.filter(requested_by=request.user)

    queryset = queryset.annotate(
        is_in_active_inventory=Exists(active_inventory_items),
        has_pending_update=Exists(pending_update_requests),
        has_rejected_update=Exists(rejected_update_requests),
        rejected_update_comment=Subquery(
            rejected_update_comment_requests
            .exclude(review_comment="")
            .order_by("-reviewed_at", "-updated_at", "-pk")
            .values("review_comment")[:1]
        ),
        has_active_service_alert=Exists(
            AssetServiceAlert.objects.filter(
                asset=OuterRef("pk"),
                status=AssetServiceAlert.Status.ACTIVE,
            )
        ),
        service_alert_overdue=Exists(
            AssetServiceAlert.objects.filter(
                asset=OuterRef("pk"),
                status=AssetServiceAlert.Status.ACTIVE,
                alert_date__lt=timezone.localdate(),
            )
        ),
        service_alert_label=Subquery(
            AssetServiceAlert.objects.filter(
                asset=OuterRef("pk"),
                status=AssetServiceAlert.Status.ACTIVE,
            ).order_by("alert_date").values("reason")[:1]
        ),
        service_alert_next_date=Subquery(
            AssetServiceAlert.objects.filter(
                asset=OuterRef("pk"),
                status=AssetServiceAlert.Status.ACTIVE,
            ).order_by("alert_date").values("alert_date")[:1],
            output_field=DateField(),
        ),
    )
    from django.db.models.functions import Coalesce, TruncDate
    from .models import AssetCollectionMembership
    queryset = queryset.annotate(has_collection=Exists(AssetCollectionMembership.objects.filter(
        asset_id=OuterRef('pk'), left_at__isnull=True)))
    queryset = queryset.annotate(effective_inventory_date=Coalesce(
        TruncDate('last_inventory_at'), 'last_inventory_date', output_field=DateField()))
    parsed_filters = parse_asset_filters(request.GET)
    queryset = apply_asset_filters(queryset, parsed_filters)
    queryset = queryset.filter(is_active=(asset_scope == "active"))

    ordering_field = _resolve_asset_ordering(ordering)
    actual_order = ordering_field.replace('inventory_number', 'effective_inventory_number') if ordering_field.lstrip('-') == 'inventory_number' else ordering_field
    queryset = queryset.order_by(actual_order, "id")

    return queryset, {
        "search": search,
        "status": status,
        "location": location,
        "ordering": ordering_field,
        "asset_scope": asset_scope,
    }


@login_required
def asset_list_api(request):
    page = max(_parse_positive_int(request.GET.get("page"), default=1), 1)
    page_size = min(max(_parse_positive_int(request.GET.get("page_size"), default=50), 1), 200)
    queryset, active_filters = build_asset_list_queryset(request)
    matching_queryset = queryset
    hierarchy = request.GET.get('hierarchy') == '1' and not request.GET.get('child_of')
    from .collection_views import hierarchical_queryset, child_queryset
    if request.GET.get('child_of'):
        try:
            parent_id = int(request.GET['child_of'])
        except (TypeError, ValueError):
            return JsonResponse({'error': 'Nieprawidłowy środek nadrzędny.'}, status=400)
        queryset = child_queryset(queryset, request, parent_id)
    elif hierarchy:
        queryset = hierarchical_queryset(queryset, request)

    paginator = Paginator(queryset, page_size)

    try:
        page_obj = paginator.page(page)
    except EmptyPage:
        page_obj = paginator.page(paginator.num_pages or 1)

    page_assets = list(page_obj.object_list)
    asset_type_names_by_code = {}
    if any(asset.asset_type and not asset.asset_type_ref_id for asset in page_assets):
        asset_type_names_by_code = dict(AssetTypeDictionary.objects.values_list("code", "name"))
    results = [
        {
            "id": asset.id,
            "inventory_number": asset.inventory_number,
            "name": asset.name,
            "has_pending_update": asset.has_pending_update,
            "has_rejected_update": asset.has_rejected_update,
            "rejected_update_comment": asset.rejected_update_comment or "",
            "asset_type": asset.asset_type,
            "asset_type_display": _format_asset_type_display(asset, asset_type_names_by_code),
            "current_quantity": asset.current_quantity,
            "category": asset.category,
            "manufacturer": asset.manufacturer,
            "model": asset.model,
            "serial_number": asset.serial_number,
            "barcode": asset.barcode,
            "purchase_date": asset.purchase_date.isoformat() if asset.purchase_date else "",
            "commissioning_date": asset.commissioning_date.isoformat() if asset.commissioning_date else "",
            "purchase_value": str(asset.purchase_value) if asset.purchase_value is not None else "",
            "purchase_value_display": f"{asset.purchase_value} zł" if asset.purchase_value is not None else "-",
            "invoice_number": asset.invoice_number,
            "ot_document_number": asset.ot_document_number,
            "external_id": asset.external_id,
            "cost_center": asset.cost_center,
            "organizational_unit": asset.organizational_unit,
            "department": asset.department,
            "location": asset.location,
            "room": asset.room,
            "responsible_person": _format_person(asset.responsible_person),
            "current_user": _format_person(asset.current_user),
            "status": asset.status,
            "status_display": asset.get_status_display(),
            "is_in_active_inventory": asset.is_in_active_inventory,
            "runtime_status": "inventory" if asset.is_in_active_inventory else "",
            "runtime_status_display": "Inwentaryzowany" if asset.is_in_active_inventory else "",
            "technical_condition": asset.technical_condition,
            "technical_condition_display": asset.get_technical_condition_display(),
            "last_inventory_date": (timezone.localtime(asset.last_inventory_at).date().isoformat() if asset.last_inventory_at else (asset.last_inventory_date.isoformat() if asset.last_inventory_date else "")),
            "last_inventory_at": asset.last_inventory_at.isoformat() if asset.last_inventory_at else "",
            "last_inventory_at_display": (
                timezone.localtime(asset.last_inventory_at).strftime("%Y-%m-%d %H:%M") if asset.last_inventory_at else ""
            ),
            "last_inventory_session_id": asset.last_inventory_session_id,
            "last_inventory_session_number": (
                asset.last_inventory_session.number if asset.last_inventory_session_id else ""
            ),
            "next_review_date": asset.next_review_date.isoformat() if asset.next_review_date else "",
            "warranty_until": asset.warranty_until.isoformat() if asset.warranty_until else "",
            "insurance_until": asset.insurance_until.isoformat() if asset.insurance_until else "",
            "is_active": asset.is_active,
            "is_active_display": "Tak" if asset.is_active else "Nie",
            "updated_at": asset.updated_at.isoformat(),
            "updated_at_display": timezone.localtime(asset.updated_at).strftime("%Y-%m-%d %H:%M"),
            "has_active_service_alert": asset.has_active_service_alert,
            "service_alert_overdue": asset.service_alert_overdue,
            "service_alert_label": asset.service_alert_label or "",
            "service_alert_next_date": asset.service_alert_next_date.isoformat() if asset.service_alert_next_date else "",
        }
        for asset in page_assets
    ]
    from .collection_views import decorate_collection_rows
    if any(asset.has_collection for asset in page_assets):
        decorate_collection_rows(results, request.user, request=request)
    if hierarchy:
        matching_ids = set(matching_queryset.filter(pk__in=[asset.pk for asset in page_assets]).values_list('pk', flat=True))
        for row in results:
            row['context_only'] = row['id'] not in matching_ids

    return JsonResponse(
        {
            "results": results,
            "pagination": {
                "page": page_obj.number,
                "page_size": page_size,
                "total_pages": paginator.num_pages,
                "total_items": paginator.count,
                "has_next": page_obj.has_next(),
                "has_previous": page_obj.has_previous(),
            },
            **({"hierarchy": hierarchy} if 'hierarchy' in request.GET or 'child_of' in request.GET else {}),
            "filters": active_filters,
        }
    )


@login_required
@require_GET
def asset_export_csv_api(request):
    selected_columns = _parse_export_columns(request.GET.get("columns", ""))
    if not selected_columns:
        return JsonResponse({"error": "No exportable columns selected."}, status=400)

    queryset, _active_filters = build_asset_list_queryset(request)
    today = timezone.localdate().isoformat()
    class Echo:
        def write(self, value):
            return value
    writer = csv.writer(Echo(), delimiter=';')
    context = {'asset_type_names_by_code': dict(AssetTypeDictionary.objects.values_list('code','name'))}
    def rows():
        yield '\ufeff'
        yield writer.writerow([EXPORTABLE_ASSET_COLUMNS[column]['label'] for column in selected_columns])
        for asset in queryset.iterator(chunk_size=500):
            yield writer.writerow([_normalize_csv_value(EXPORTABLE_ASSET_COLUMNS[column]['value'](asset,context))
                                   for column in selected_columns])
    response = StreamingHttpResponse(rows(), content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = f'attachment; filename="assets-export-{today}.csv"'

    return response


def _parse_export_columns(raw_columns):
    columns = []
    seen = set()
    for column in str(raw_columns).split(","):
        column = column.strip()
        if not column or column in seen or column not in EXPORTABLE_ASSET_COLUMNS:
            continue
        columns.append(column)
        seen.add(column)
    return columns


def _normalize_csv_value(value):
    return safe_csv_value(value)


def _parse_asset_id_list_payload(payload):
    raw_asset_ids = payload.get("asset_ids")
    if not isinstance(raw_asset_ids, list) or not raw_asset_ids or len(raw_asset_ids) > 1000:
        return None, JsonResponse({"success": False, "error": "asset_ids must be a non-empty list."}, status=400)

    asset_ids = []
    for raw_asset_id in raw_asset_ids:
        try:
            asset_id = int(raw_asset_id)
        except (TypeError, ValueError):
            return None, JsonResponse({"success": False, "error": "asset_ids must contain valid asset IDs."}, status=400)
        if asset_id <= 0:
            return None, JsonResponse({"success": False, "error": "asset_ids must contain valid asset IDs."}, status=400)
        asset_ids.append(asset_id)

    return set(asset_ids), None


@login_required
@never_cache
@require_GET
def asset_catalogued_pdf(request):
    require_feature(request, "asset_labels")
    from .catalogue_printing import generate_catalogued_pdf
    from locations.models import OrganizationSettings
    assets = Asset.objects.filter(is_active=True, is_catalogued=True).select_related("location_fk")
    location_ids = get_accessible_location_ids(request.user)
    if location_ids is not None:
        assets = assets.filter(location_fk_id__in=location_ids)
    assets = list(assets.order_by("location_fk_id", "barcode", "pk"))
    if not assets:
        return HttpResponse("Brak katalogowanych środków do wydruku.", status=404)
    org = OrganizationSettings.objects.first()
    organization = (org.full_name or org.short_name) if org else "LUPINE"
    try:
        buffer = generate_catalogued_pdf(assets, organization)
    except ValueError as exc:
        return HttpResponse(str(exc), status=400)
    return FileResponse(buffer, content_type="application/pdf", filename="ewidencja-katalogowanych-A4.pdf")


@login_required
@require_GET
def asset_labels_pdf(request):
    require_feature(request, "asset_labels")
    from .labels import generate_labels_pdf
    from locations.models import OrganizationSettings

    raw = request.GET.get("ids", "").strip()
    if not raw:
        return HttpResponse("Nie podano identyfikatorów.", status=400)

    try:
        ids = [int(i) for i in raw.split(",") if i.strip()]
    except ValueError:
        return HttpResponse("Nieprawidłowe parametry.", status=400)

    if not ids or len(ids) > 200:
        return HttpResponse("Nieprawidłowa liczba identyfikatorów.", status=400)

    queryset = Asset.objects.filter(id__in=ids, is_active=True)
    allowed = get_accessible_location_ids(request.user)
    if allowed is not None:
        queryset = queryset.filter(location_fk_id__in=allowed)
    assets = list(queryset.order_by('id'))
    if not assets:
        return HttpResponse("Brak środków do wydruku.", status=404)

    org = OrganizationSettings.get()
    org_short_name = getattr(settings, "ASSET_LABEL_ORGANIZATION_NAME", "") or org.short_name or org.full_name or "LUPINE"

    from .collection_views import label_assets
    assets = label_assets(assets, request.user)
    buffer = generate_labels_pdf(
        assets, org_short_name,
        layout=getattr(settings, "ASSET_LABEL_LAYOUT", "standard"),
        name_source=getattr(settings, "ASSET_LABEL_NAME_SOURCE", "name"),
    )
    return FileResponse(buffer, content_type="application/pdf", filename="etykiety.pdf")


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def asset_generate_ot_pdf(request, asset_id):
    require_feature(request, "asset_ot_documents")
    from django.core.files.base import ContentFile
    from django.utils.text import slugify
    from .documents import generate_ot_pdf

    asset = get_object_or_404(Asset, pk=asset_id)
    location_ids = get_accessible_location_ids(request.user)
    if location_ids is not None and asset.location_fk_id not in location_ids:
        raise Http404
    from .collection_safety import validate_component_depreciation
    try:
        validate_component_depreciation(asset.pk)
    except ValidationError:
        messages.error(request, 'Dokument OT zestawu jest wystawiany na środek nadrzędny, nie na jego element.')
        return redirect('assets:detail', id=asset.pk)
    from .ot_numbering import allocate_ot_number, reserve_ot_number, suggest_ot_number
    form = OtDocumentForm(request.POST if request.method == "POST" else None, initial={
        "document_number": asset.ot_document_number,
        "expected_document_number": asset.ot_document_number,
        "expected_commissioning_date": asset.commissioning_date.isoformat() if asset.commissioning_date else "",
        "date_of_action": asset.commissioning_date,
    })
    form.fields["document_number"].widget.attrs["placeholder"] = suggest_ot_number()
    if request.method == "POST" and form.is_valid():
        attachment = None
        try:
            with transaction.atomic():
                asset = Asset.objects.select_for_update().get(pk=asset_id)
                if location_ids is not None and asset.location_fk_id not in location_ids:
                    raise Http404
                number = form.cleaned_data["document_number"] or asset.ot_document_number
                action_date = form.cleaned_data["date_of_action"]
                current_date = asset.commissioning_date.isoformat() if asset.commissioning_date else ""
                if (form.cleaned_data["expected_document_number"] != asset.ot_document_number
                        and number != asset.ot_document_number):
                    form.add_error(None, "Numer OT zmienił się w innej karcie. Otwórz formularz ponownie.")
                elif (form.cleaned_data["expected_commissioning_date"] != current_date
                        and action_date != asset.commissioning_date):
                    form.add_error(None, "Data przyjęcia zmieniła się w innej karcie. Otwórz formularz ponownie.")
                elif (not number or number != asset.ot_document_number) and user_requires_asset_change_approval(request.user):
                    form.add_error("document_number", "Zmiana numeru wymaga zatwierdzenia. Zgłoś ją przez edycję kartoteki, a po zatwierdzeniu wygeneruj OT.")
                elif action_date != asset.commissioning_date and user_requires_asset_change_approval(request.user):
                    form.add_error("date_of_action", "Zmiana daty wymaga zatwierdzenia. Zgłoś ją przez edycję kartoteki, a po zatwierdzeniu wygeneruj OT.")
                else:
                    if not number:
                        number = allocate_ot_number(asset.pk)
                    else:
                        reserve_ot_number(number, asset.pk, allow_existing=(number == asset.ot_document_number))
                    now = timezone.now()
                    pdf = generate_ot_pdf(
                        assets=[asset], org=OrganizationSettings.get(),
                        date_of_action=form.cleaned_data["date_of_action"],
                        generated_by=request.user, generated_at=now,
                        issuing_unit_text=form.cleaned_data["issuing_unit_text"],
                        notes=form.cleaned_data["notes"], doc_number=number,
                    ).getvalue()
                    filename = f"OT_{slugify(number)[:80] or asset.pk}_{now.strftime('%Y%m%d%H%M%S')}.pdf"
                    attachment = AssetAttachment(
                        asset=asset, title=f"OT — Przyjęcie ({number})",
                        original_filename=filename, content_type="application/pdf",
                        size_bytes=len(pdf), uploaded_by=request.user,
                        document_type=AssetAttachment.DocumentType.OT, document_number=number,
                        date_of_action=form.cleaned_data["date_of_action"],
                        is_system_generated=True, is_protected=True,
                    )
                    from .change_queue import track_file
                    track_file(attachment.file)
                    attachment.file.save(filename, ContentFile(pdf), save=True)
                    before = capture_asset_history_values(asset)
                    if number != asset.ot_document_number or action_date != asset.commissioning_date:
                        asset.ot_document_number = number
                        asset.commissioning_date = action_date
                        asset.updated_at = now
                        Asset.objects.filter(pk=asset.pk).update(
                            ot_document_number=number, commissioning_date=action_date, updated_at=now,
                        )
                        record_asset_field_changes(asset=asset, operator=request.user, before_values=before,
                                                   source_object=attachment)
                    record_asset_history(
                        asset=asset, operator=request.user, event_type=AssetHistoryEntry.EventType.UPDATED,
                        description="Wygenerowano dokument OT", new_value=number, source_object=attachment,
                    )
            if not form.errors:
                return FileResponse(io.BytesIO(pdf), content_type="application/pdf", as_attachment=True, filename=filename)
        except Exception as error:
            # A database rollback cannot remove a newly written storage object.
            if attachment is not None and attachment.file and attachment.file._committed:
                attachment.file.delete(save=False)
            if isinstance(error, ValidationError) and hasattr(error, "message_dict") and "ot_document_number" in error.message_dict:
                form.add_error("document_number", error.message_dict["ot_document_number"])
            else:
                raise
    return render(request, "assets/asset_ot_generate.html", {"asset": asset, "form": form})


@login_required
@require_GET
def asset_lt_document(request):
    require_feature(request, "asset_lt_documents")
    from locations.models import OrganizationSettings

    raw = request.GET.get("ids", "").strip()
    if not raw:
        return HttpResponse("Nie podano identyfikatorów.", status=400)

    try:
        ids = [int(i) for i in raw.split(",") if i.strip()]
    except ValueError:
        return HttpResponse("Nieprawidłowe parametry.", status=400)

    if not ids or len(ids) > 200:
        return HttpResponse("Nieprawidłowa liczba identyfikatorów.", status=400)

    queryset = Asset.objects.filter(id__in=ids, is_active=False).select_related(
        "asset_type_ref", "location_fk"
    )

    location_ids = get_accessible_location_ids(request.user)
    if location_ids is not None:
        queryset = queryset.filter(location_fk_id__in=location_ids)

    assets = list(queryset.order_by("id"))
    from .collection_safety import accounting_document_assets
    try:
        assets = accounting_document_assets(assets)
    except ValidationError as error:
        msg = '; '.join(error.messages)
        if request.method == 'POST' and request.POST.get('format') == 'json':
            return JsonResponse({'ok': False, 'error': msg}, status=400)
        return HttpResponse(msg, status=400)
    if not assets:
        return HttpResponse("Brak archiwalnych środków do wygenerowania LT.", status=404)

    total_quantity = sum(a.current_quantity for a in assets)
    ids_raw = ",".join(str(a.pk) for a in assets)

    return render(request, "assets/asset_lt.html", {
        "assets": assets,
        "org": OrganizationSettings.get(),
        "generated_at": timezone.now(),
        "ids_raw": ids_raw,
        "total_quantity": total_quantity,
    })


@login_required
def asset_generate_lt_pdf(request):
    require_feature(request, "asset_lt_documents")
    from django.core.files.base import ContentFile
    from locations.models import OrganizationSettings
    from .documents import generate_lt_pdf

    raw = (request.GET if request.method == "GET" else request.POST).get("ids", "").strip()
    if not raw:
        return HttpResponse("Nie podano identyfikatorów.", status=400)

    try:
        ids = [int(i) for i in raw.split(",") if i.strip()]
    except ValueError:
        return HttpResponse("Nieprawidłowe parametry.", status=400)

    if not ids or len(ids) > 200:
        return HttpResponse("Nieprawidłowa liczba identyfikatorów.", status=400)

    queryset = Asset.objects.filter(id__in=ids, is_active=False).select_related("asset_type_ref", "location_fk")
    location_ids = get_accessible_location_ids(request.user)
    if location_ids is not None:
        queryset = queryset.filter(location_fk_id__in=location_ids)

    assets = list(queryset.order_by("id"))
    from .collection_safety import accounting_document_assets
    try:
        assets = accounting_document_assets(assets)
    except ValidationError as error:
        msg = '; '.join(error.messages)
        if request.method == 'POST' and request.POST.get('format') == 'json':
            return JsonResponse({'ok': False, 'error': msg}, status=400)
        return HttpResponse(msg, status=400)
    ids_raw = ",".join(str(a.pk) for a in assets)

    if request.method == "GET":
        return render(request, "assets/asset_lt_generate.html", {
            "assets": assets,
            "ids_raw": ids_raw,
        })

    # POST — validate and generate
    is_json = request.POST.get("format") == "json"

    def _form_error(msg):
        if is_json:
            return JsonResponse({"ok": False, "error": msg}, status=400)
        return render(request, "assets/asset_lt_generate.html", {
            "assets": assets,
            "ids_raw": ids_raw,
            "form_error": msg,
        })

    date_of_action_raw = request.POST.get("date_of_action", "").strip()
    if not date_of_action_raw:
        return _form_error("Data czynności jest wymagana.")

    try:
        date_of_action = date.fromisoformat(date_of_action_raw)
    except ValueError:
        return _form_error("Nieprawidłowy format daty.")

    if not assets:
        return _form_error("Brak archiwalnych środków pasujących do podanych identyfikatorów.")

    issuing_unit_text = request.POST.get("issuing_unit_text", "").strip()
    notes = request.POST.get("notes", "").strip()

    from .lt_documents import create_lt_document
    try:
        document, first_att, pdf_bytes, filename = create_lt_document(
            assets=assets, org=OrganizationSettings.get(), date_of_action=date_of_action,
            operator=request.user, issuing_unit_text=issuing_unit_text, notes=notes)
    except ValidationError as error:
        return _form_error("; ".join(error.messages))
    doc_number = document.number

    if is_json:
        pdf_url = reverse("assets:attachment-download", kwargs={
            "asset_id": first_att.asset_id,
            "attachment_id": first_att.pk,
        })
        return JsonResponse({
            "ok": True,
            "message": f"Dokument LT {doc_number} został wygenerowany i zapisany dla {len(assets)} środków.",
            "pdf_url": pdf_url,
        })

    return FileResponse(
        io.BytesIO(pdf_bytes),
        content_type="application/pdf",
        as_attachment=True,
        filename=filename,
    )


@login_required
@require_POST
def asset_bulk_withdraw_api(request):
    require_feature(request, "asset_withdraw")
    if not _user_can_bulk_withdraw_assets(request.user):
        return JsonResponse({"success": False, "error": "Forbidden."}, status=403)

    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError):
        return JsonResponse({"success": False, "error": "Invalid JSON body."}, status=400)

    unique_asset_ids, error_response = _parse_asset_id_list_payload(payload)
    if error_response is not None:
        return error_response

    accessible_location_ids = get_accessible_location_ids(request.user)
    if accessible_location_ids is not None:
        withdrawable_assets = Asset.objects.filter(
            id__in=unique_asset_ids,
            location_fk_id__in=accessible_location_ids,
        )
        if withdrawable_assets.count() != len(unique_asset_ids):
            return JsonResponse({"success": False, "error": "One or more assets are outside your allowed scope."}, status=403)
    else:
        withdrawable_assets = Asset.objects.filter(id__in=unique_asset_ids)
        if withdrawable_assets.count() != len(unique_asset_ids):
            return JsonResponse({"success": False, "error": "One or more assets were not found."}, status=404)

    form = AssetWithdrawalForm({**payload, "expected_quantity": 0})
    if not form.is_valid():
        return JsonResponse({"success": False, "error": " ".join(str(e) for errors in form.errors.values() for e in errors)}, status=400)
    try:
        with transaction.atomic():
            assets = list(withdrawable_assets.select_for_update().order_by("pk"))
            for asset in assets:
                data = dict(form.cleaned_data)
                data["expected_quantity"] = asset.current_quantity
                data["request_id"] = uuid.uuid5(form.cleaned_data["request_id"], str(asset.pk))
                withdraw_asset(asset_id=asset.pk, operator=request.user, data=data)
    except ValidationError as error:
        return JsonResponse({"success": False, "error": "; ".join(error.messages)}, status=400)
    return JsonResponse({"success": True, "updated_count": len(assets), "message": f"Wycofano {len(assets)} środków do Archiwum."})


@login_required
@require_POST
def asset_bulk_move_api(request):
    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError):
        return JsonResponse({"success": False, "error": "Invalid JSON body."}, status=400)

    unique_asset_ids, error_response = _parse_asset_id_list_payload(payload)
    if error_response is not None:
        return error_response

    if "target_location_id" not in payload:
        return JsonResponse({"success": False, "error": "target_location_id is required."}, status=400)

    raw_target_location_id = payload.get("target_location_id")
    try:
        target_location_id = int(raw_target_location_id)
    except (TypeError, ValueError):
        return JsonResponse({"success": False, "error": "target_location_id must be a positive integer."}, status=400)

    if target_location_id <= 0:
        return JsonResponse({"success": False, "error": "target_location_id must be a positive integer."}, status=400)

    try:
        target_location = Location.objects.get(pk=target_location_id, is_active=True)
    except Location.DoesNotExist:
        return JsonResponse({"success": False, "error": "target_location_id does not point to an active location."}, status=400)

    accessible_location_ids = get_accessible_location_ids(request.user)

    if accessible_location_ids is not None:
        if target_location.id not in accessible_location_ids:
            return JsonResponse({"success": False, "error": "Target location is outside your allowed scope."}, status=403)

        movable_assets = Asset.objects.filter(
            id__in=unique_asset_ids,
            location_fk_id__in=accessible_location_ids,
        )
        if movable_assets.count() != len(unique_asset_ids):
            return JsonResponse({"success": False, "error": "One or more assets are outside your allowed scope."}, status=403)
    else:
        movable_assets = Asset.objects.filter(id__in=unique_asset_ids)

    if movable_assets.filter(is_active=False).exists():
        return JsonResponse({"success": False, "error": "Archived assets cannot be moved."}, status=400)

    with transaction.atomic():
        movable_asset_snapshots = list(movable_assets.select_for_update(of=('self',)).order_by('pk'))
        if len(movable_asset_snapshots) != len(unique_asset_ids):
            return JsonResponse({'success': False, 'error': 'Zakres środków zmienił się. Odśwież listę.'}, status=409)
        if any(not asset.is_active for asset in movable_asset_snapshots):
            return JsonResponse({'success': False, 'error': 'Archived assets cannot be moved.'}, status=400)
        from .collection_safety import validate_individual_move
        try:
            validate_individual_move([asset.pk for asset in movable_asset_snapshots])
        except ValidationError as error:
            return JsonResponse({'success': False, 'error': '; '.join(error.messages)}, status=409)
        target_path = target_location.path
        history_entries = [AssetHistoryEntry(asset=asset, operator=request.user,
            event_type=AssetHistoryEntry.EventType.MOVED, description='Przeniesiono środek',
            old_value=asset.location, new_value=target_path, field_name='location_fk')
            for asset in movable_asset_snapshots if asset.location != target_path]
        updated_count = Asset.objects.filter(pk__in=[asset.pk for asset in movable_asset_snapshots]).update(
            location=target_path, location_fk=target_location, updated_at=timezone.now())
        AssetHistoryEntry.objects.bulk_create(history_entries, batch_size=500)

    return JsonResponse(
        {
            "success": True,
            "updated_count": updated_count,
            "target_location_id": target_location.id,
            "target_location_path": target_location.path,
        }
    )


def _format_person(user):
    if not user:
        return ""
    full_name = user.get_full_name().strip()
    return full_name or user.username


def _parse_positive_int(raw_value, default):
    try:
        value = int(raw_value)
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


def _resolve_asset_ordering(raw_ordering):
    allowed_fields = {
        "inventory_number": "inventory_number",
        "name": "name",
        "asset_type": "asset_type",
        "status": "status",
        "location": "location",
        "category": "category",
        "manufacturer": "manufacturer",
        "model": "model",
        "serial_number": "serial_number",
        "barcode": "barcode",
        "department": "department",
        "organizational_unit": "organizational_unit",
        "room": "room",
        "responsible_person": "responsible_person__username",
        "current_user": "current_user__username",
        "technical_condition": "technical_condition",
        "purchase_date": "purchase_date",
        "commissioning_date": "commissioning_date",
        "purchase_value": "purchase_value",
        "value": "purchase_value",
        "last_inventory_at": "last_inventory_at",
        "last_inventory_session_number": "last_inventory_session__number",
        "invoice_number": "invoice_number",
        "ot_document_number": "ot_document_number",
        "external_id": "external_id",
        "cost_center": "cost_center",
        "last_inventory_date": "last_inventory_date",
        "next_review_date": "next_review_date",
        "warranty_until": "warranty_until",
        "insurance_until": "insurance_until",
        "is_active": "is_active",
        "updated_at": "updated_at",
    }
    is_desc = raw_ordering.startswith("-")
    field = raw_ordering[1:] if is_desc else raw_ordering
    resolved = allowed_fields.get(field, "updated_at")
    return f"-{resolved}" if is_desc else resolved


def _user_can_import_assets(user):
    return bool(getattr(user, "is_authenticated", False))


@login_required

def asset_import(request):
    require_feature(request, "asset_import")
    if not _user_can_import_assets(request.user):
        raise PermissionDenied

    root_locations = _get_asset_form_location_queryset(request.user)
    if get_accessible_location_ids(request.user) is None:
        root_locations = root_locations.filter(parent=None)
    asset_types = (
        AssetTypeDictionary.objects
        .filter(is_active=True)
        .exclude(barcode_prefix="")
        .order_by("sort_order", "name")
    )

    context = {
        "page_title": "Import środków",
        "root_locations": root_locations,
        "asset_types": asset_types,
        "report": None,
        "form_errors": [],
    }

    if request.method != "POST":
        return render(request, "assets/import_assets.html", context)

    form_errors = []
    root_location = None
    asset_type_ref = None

    root_id = request.POST.get("root_location", "").strip()
    asset_type_id = request.POST.get("asset_type", "").strip()
    import_file = request.FILES.get("import_file")

    if not root_id:
        form_errors.append("Wybierz lokalizację root / filię.")
    else:
        try:
            root_location = root_locations.get(pk=root_id)
        except Location.DoesNotExist:
            form_errors.append("Wybrana lokalizacja nie istnieje.")

    if not asset_type_id:
        form_errors.append("Wybierz rodzaj środka.")
    else:
        try:
            asset_type_ref = AssetTypeDictionary.objects.get(pk=asset_type_id, is_active=True)
            if not asset_type_ref.barcode_prefix:
                form_errors.append(
                    f'Rodzaj "{asset_type_ref.name}" nie ma prefiksu kodu kreskowego.'
                )
                asset_type_ref = None
        except AssetTypeDictionary.DoesNotExist:
            form_errors.append("Wybrany rodzaj środka nie istnieje.")

    if not import_file:
        form_errors.append("Wybierz plik XLSX.")
    elif not import_file.name.lower().endswith(".xlsx"):
        form_errors.append("Plik musi być w formacie .xlsx.")
        import_file = None

    if form_errors:
        context["form_errors"] = form_errors
        return render(request, "assets/import_assets.html", context)

    import hashlib
    digest = hashlib.sha256()
    for chunk in import_file.chunks():
        digest.update(chunk)
    import_file.seek(0)
    try:
        rows = parse_import_xlsx(import_file)
    except Exception as exc:
        context["form_errors"] = [f"Nie udało się odczytać pliku: {exc}"]
        return render(request, "assets/import_assets.html", context)

    if not rows:
        context["form_errors"] = ["Plik nie zawiera żadnych danych do importu."]
        return render(request, "assets/import_assets.html", context)

    report = import_assets_from_rows(
        rows,
        root_location=root_location,
        asset_type_ref=asset_type_ref,
        operator=request.user,
        idempotency_key=digest.hexdigest(),
    )
    if report.get('already_imported'):
        messages.info(request, 'Ten plik był już przetworzony w tej lokalizacji i rodzaju. Nie utworzono kolejnych kartotek.')
    if report.get('error_rows'):
        messages.warning(request, 'Import jest częściowy. Po poprawieniu danych prześlij tylko wiersze, których nie zaimportowano.')
    context["report"] = report
    context["selected_root"] = root_location
    context["selected_asset_type"] = asset_type_ref
    return render(request, "assets/import_assets.html", context)


@login_required
def asset_import_template(request):
    require_feature(request, "asset_import")
    if not _user_can_import_assets(request.user):
        raise PermissionDenied
    buf = build_import_template_xlsx()
    response = HttpResponse(
        buf.read(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = 'attachment; filename="szablon_importu.xlsx"'
    return response


@login_required
def asset_depreciation_plan(request, asset_id):
    require_feature(request, "depreciation")
    asset = get_object_or_404(Asset, pk=asset_id)
    accessible_location_ids = get_accessible_location_ids(request.user)
    if accessible_location_ids is not None and asset.location_fk_id not in accessible_location_ids:
        raise Http404

    plan = AssetDepreciationPlan.objects.filter(asset=asset).first()
    from .collection_safety import validate_component_depreciation
    try:
        validate_component_depreciation(asset.pk)
    except ValidationError as error:
        messages.error(request, '; '.join(error.messages))
        return redirect('assets:detail', id=asset.pk)
    is_readonly = not asset.is_active
    monthly_depreciation_amount = None
    annual_depreciation_amount = None

    if request.method == "POST":
        if is_readonly:
            messages.error(request, "Nie można edytować planu amortyzacji dla archiwalnego środka.")
            return redirect("assets:detail", id=asset.pk)

        action = request.POST.get("action", "save")
        post_data = request.POST.copy()
        if action == "generate":
            post_data["enabled"] = "on"
        form = DepreciationPlanForm(post_data, instance=plan)

        if action == "generate":
            if form.is_valid():
                preview = form.save(commit=False)
                preview.asset = asset
                monthly_depreciation_amount, annual_depreciation_amount = preview.calculate_depreciation_amounts()
            # Re-render without saving
        else:
            if form.is_valid():
                obj = form.save(commit=False)
                obj.asset = asset
                obj.monthly_depreciation_amount, obj.annual_depreciation_amount = obj.calculate_depreciation_amounts()
                obj.save()
                messages.success(request, "Plan amortyzacji został zapisany.")
                return redirect("assets:detail", id=asset.pk)
    else:
        initial = {}
        if plan is None:
            if asset.purchase_value is not None:
                initial["initial_value"] = asset.purchase_value
        form = DepreciationPlanForm(instance=plan, initial=initial if plan is None else {})
        if plan:
            monthly_depreciation_amount = plan.monthly_depreciation_amount
            annual_depreciation_amount = plan.annual_depreciation_amount

    if is_readonly:
        for field in form.fields.values():
            field.disabled = True

    return render(request, "assets/asset_depreciation_plan.html", {
        "asset": asset,
        "form": form,
        "is_readonly": is_readonly,
        "commissioning_date": asset.commissioning_date,
        "monthly_depreciation_amount": monthly_depreciation_amount,
        "annual_depreciation_amount": annual_depreciation_amount,
    })


@login_required
def depreciation_report(request):
    require_feature(request, "depreciation")
    today = date.today()
    period_type = request.GET.get("period_type", "monthly")
    year_str = request.GET.get("year", "")
    month_str = request.GET.get("month", "")
    fmt = request.GET.get("format", "html")

    year = None
    month = None
    error = None
    rows = []
    totals = {}
    label = ""

    if year_str:
        try:
            year = int(year_str)
            if not (1900 <= year <= 2100):
                raise ValueError
        except ValueError:
            error = "Nieprawidłowy rok."

        if not error and period_type == "monthly":
            try:
                month = int(month_str) if month_str else None
                if month is not None and not (1 <= month <= 12):
                    raise ValueError
                if month is None:
                    error = "Dla okresu miesięcznego należy wybrać miesiąc."
            except ValueError:
                error = "Nieprawidłowy miesiąc."

    show_results = year is not None and error is None

    if show_results:
        rows, totals, label = build_depreciation_report(year, month, location_ids=get_accessible_location_ids(request.user))

        if fmt == "pdf":
            from .documents import generate_depreciation_report_pdf
            org = OrganizationSettings.get()
            buf = generate_depreciation_report_pdf(rows, totals, label, org, timezone.now())
            fname = f"amortyzacja_{year}_{month:02d}.pdf" if month else f"amortyzacja_{year}.pdf"
            return FileResponse(buf, content_type="application/pdf", as_attachment=True, filename=fname)

        if fmt == "xlsx":
            buf = _build_depreciation_xlsx(rows, totals, label)
            fname = f"amortyzacja_{year}_{month:02d}.xlsx" if month else f"amortyzacja_{year}.xlsx"
            response = HttpResponse(
                buf.read(),
                content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
            response["Content-Disposition"] = f'attachment; filename="{fname}"'
            return response

    return render(request, "assets/depreciation_report.html", {
        "year": year if year is not None else today.year,
        "month": month if month is not None else today.month,
        "period_type": period_type,
        "rows": rows,
        "totals": totals,
        "period_label": label,
        "error": error,
        "show_results": show_results,
    })


def _build_depreciation_xlsx(rows, totals, period_label):
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Amortyzacja"

    ws.merge_cells("A1:M1")
    ws["A1"] = f"Zestawienie odpisów amortyzacyjnych — {period_label}"
    ws["A1"].font = Font(bold=True, size=12)
    ws["A1"].alignment = Alignment(horizontal="center")

    ws.append([])
    headers = [
        "Lp.", "Nr inw.", "Nazwa środka", "KST",
        "Data startu", "Wartość pocz. (zł)", "Wartość rez. (zł)", "Podstawa (zł)",
        "Metoda", "Stawka %", "Odpis za okres (zł)", "Skumulowana (zł)", "Wartość netto (zł)",
    ]
    ws.append(headers)
    hdr_row = ws.max_row
    hdr_fill = PatternFill(start_color="E8E8E8", end_color="E8E8E8", fill_type="solid")
    for col, _ in enumerate(headers, 1):
        cell = ws.cell(row=hdr_row, column=col)
        cell.font = Font(bold=True)
        cell.fill = hdr_fill
        cell.alignment = Alignment(horizontal="center", wrap_text=True)

    for i, row in enumerate(rows, 1):
        rate = float(row["annual_rate_percent"]) if row["annual_rate_percent"] else ""
        ws.append([
            i,
            row["inventory_number"],
            row["name"],
            row["kst_category"],
            row["start_date"].strftime("%Y-%m-%d"),
            float(row["initial_value"]),
            float(row["residual_value"]),
            float(row["depreciation_base"]),
            row["method_display"],
            rate,
            float(row["period_charge"]),
            float(row["accumulated"]),
            float(row["net_value"]),
        ])

    sum_fill = PatternFill(start_color="EEEEEE", end_color="EEEEEE", fill_type="solid")
    ws.append([
        "", "RAZEM:", "", "", "",
        float(totals["initial_value"]), "",
        float(totals["depreciation_base"]), "", "",
        float(totals["period_charge"]),
        float(totals["accumulated"]),
        float(totals["net_value"]),
    ])
    sum_row = ws.max_row
    for col in range(1, len(headers) + 1):
        cell = ws.cell(row=sum_row, column=col)
        cell.font = Font(bold=True)
        cell.fill = sum_fill

    for col, width in enumerate([5, 16, 32, 14, 12, 18, 18, 16, 10, 10, 20, 20, 20], 1):
        ws.column_dimensions[get_column_letter(col)].width = width

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


@login_required
def depreciation_report_monthly(request):
    require_feature(request, "depreciation")
    from .report_utils import build_depreciation_report_full_year

    today = date.today()
    year_str = request.GET.get("year", "")
    fmt = request.GET.get("format", "html")

    year = None
    error = None
    rows = []
    totals = {}

    if year_str:
        try:
            year = int(year_str)
            if not (1900 <= year <= 2100):
                raise ValueError
        except ValueError:
            error = "Nieprawidłowy rok."

    show_results = year is not None and error is None

    if show_results:
        rows, totals = build_depreciation_report_full_year(year, location_ids=get_accessible_location_ids(request.user))

        if fmt == "pdf":
            from .documents import generate_depreciation_full_year_pdf
            org = OrganizationSettings.get()
            buf = generate_depreciation_full_year_pdf(rows, totals, year, org, timezone.now())
            fname = f"amortyzacja_miesiecznie_{year}.pdf"
            return FileResponse(buf, content_type="application/pdf", as_attachment=True, filename=fname)

        if fmt == "xlsx":
            buf = _build_depreciation_full_year_xlsx(rows, totals, year)
            fname = f"amortyzacja_miesiecznie_{year}.xlsx"
            response = HttpResponse(
                buf.read(),
                content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
            response["Content-Disposition"] = f'attachment; filename="{fname}"'
            return response

    return render(request, "assets/depreciation_report_monthly.html", {
        "year": year if year is not None else today.year,
        "rows": rows,
        "totals": totals,
        "show_results": show_results,
        "error": error,
    })


def _build_depreciation_full_year_xlsx(rows, totals, year):
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    MONTHS_ROM = ["I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X", "XI", "XII"]
    N_COLS = 18  # Lp + Kod + Nazwa + BO + 12 months + Suma + BZ

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = f"Amortyzacja {year}"

    ws.merge_cells(f"A1:{get_column_letter(N_COLS)}1")
    ws["A1"] = f"Zestawienie odpisów amortyzacyjnych — {year}"
    ws["A1"].font = Font(bold=True, size=12)
    ws["A1"].alignment = Alignment(horizontal="center")
    ws.append([])

    headers = ["Lp.", "Kod", "Nazwa", "BO"] + MONTHS_ROM + ["Suma", "BZ"]
    ws.append(headers)

    hdr_row = ws.max_row
    hdr_font = Font(bold=True, size=9)
    hdr_fill = PatternFill(start_color="D9D9D9", end_color="D9D9D9", fill_type="solid")
    for cell in ws[hdr_row]:
        cell.font = hdr_font
        cell.fill = hdr_fill
        cell.alignment = Alignment(horizontal="center", wrap_text=True)

    num_fmt = "#,##0.00"

    for i, row in enumerate(rows, 1):
        data = [i, row["inventory_number"], row["name"], float(row["bo"])]
        data += [float(m) for m in row["months"]]
        data += [float(row["suma"]), float(row["bz"])]
        ws.append(data)
        r = ws.max_row
        for col in range(4, N_COLS + 1):
            ws.cell(r, col).number_format = num_fmt

    t_data = ["", "RAZEM", "", float(totals["bo"])]
    t_data += [float(m) for m in totals["months"]]
    t_data += [float(totals["suma"]), float(totals["bz"])]
    ws.append(t_data)
    t_row = ws.max_row
    t_fill = PatternFill(start_color="EEEEEE", end_color="EEEEEE", fill_type="solid")
    for cell in ws[t_row]:
        cell.font = Font(bold=True, size=9)
        cell.fill = t_fill
    for col in range(4, N_COLS + 1):
        ws.cell(t_row, col).number_format = num_fmt

    ws.column_dimensions["A"].width = 5
    ws.column_dimensions["B"].width = 13
    ws.column_dimensions["C"].width = 38
    for col in range(4, N_COLS + 1):
        ws.column_dimensions[get_column_letter(col)].width = 13

    ws.freeze_panes = "D4"

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf
