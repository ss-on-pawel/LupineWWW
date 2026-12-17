"""Deferred business commands. Reuse domain validation; never replay a browser session.

New fields are included automatically in POST data and concrete-field snapshots.
New mutating routes must register an operation and its scope; unknown writes fail closed.
Only an internal ContextVar may bypass the queue, while an approved command executes.
"""
import json
from contextlib import contextmanager
from contextvars import ContextVar

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.messages.storage.fallback import FallbackStorage
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.db.models import FileField
from django.db.models.signals import pre_save
from django.http import Http404, JsonResponse
from django.shortcuts import redirect
from django.test.client import RequestFactory
from django.urls import resolve, reverse
from django.utils import timezone

from accounts.utils import get_accessible_location_ids
from config.features import require_feature
from .models import Asset, AssetChangeRequest, ChangeRequestFile

_executing = ContextVar("approved_business_command", default=False)
_new_files = ContextVar("approval_new_files", default=None)


class _TrackedStorage:
    def __init__(self, storage):
        self.storage = storage

    def __getattr__(self, name):
        return getattr(self.storage, name)

    def save(self, name, content, max_length=None):
        name = self.storage.save(name, content, max_length=max_length)
        _new_files.get().append((self.storage, name))
        return name


def _track_file_saves(sender, instance, **kwargs):
    if _new_files.get() is None:
        return
    for field in instance._meta.concrete_fields:
        if isinstance(field, FileField):
            file = getattr(instance, field.name)
            if file and not file._committed and not isinstance(file.storage, _TrackedStorage):
                file.storage = _TrackedStorage(file.storage)


def track_file(file):
    if _new_files.get() is not None and not isinstance(file.storage, _TrackedStorage):
        file.storage = _TrackedStorage(file.storage)


pre_save.connect(_track_file_saves, dispatch_uid="approval_track_new_files", weak=False)


@contextmanager
def _file_transaction():
    files = []
    token = _new_files.set(files)
    try:
        yield
    except BaseException:
        for storage, name in files:
            storage.delete(name)
        raise
    finally:
        _new_files.reset(token)

# label, feature, global scope required. No implicit namespace or URL-prefix exceptions.
OPERATIONS = {
    "assets:service-plan-create": ("Nowy plan serwisowy", "service_alerts", False),
    "assets:service-plan-toggle": ("Wstrzymanie / wznowienie planu serwisowego", "service_alerts", True),
    "assets:service-plan-settings": ("Ustawienia planu serwisowego", "service_alerts", True),
    "assets:service-occurrence-action": ("Czynność serwisowa", "service_alerts", True),
    "assets:create": ("Dodanie kartoteki", "assets_core", False),
    "assets:update": ("Edycja kartoteki", "assets_core", False),
    "assets:set-catalogued": ("Oznaczenie katalogowania", "assets_core", False),
    "assets:asset-restore": ("Przywrócenie kartoteki", "asset_archive", True),
    "assets:asset-withdraw": ("Wycofanie kartoteki", "asset_withdraw", False),
    "assets:api-bulk-move": ("Przeniesienie kartotek", "assets_core", False),
    "assets:api-bulk-withdraw": ("Wycofanie kartotek", "asset_withdraw", True),
    "assets:attachment-upload": ("Dodanie załącznika", "asset_attachments", False),
    "assets:attachment-delete": ("Usunięcie załącznika", "asset_attachments", True),
    "assets:service-alert-create": ("Dodanie alertu", "service_alerts", False),
    "assets:service-alert-resolve": ("Zamknięcie alertu", "service_alerts", True),
    "assets:ot-generate": ("Wystawienie OT", "asset_ot_documents", False),
    "assets:lt-generate": ("Wystawienie LT", "asset_lt_documents", False),
    "assets:import": ("Import kartotek", "asset_import", False),
    "assets:depreciation-plan": ("Plan amortyzacji", "depreciation", False),
    "assets:group-create": ("Utworzenie grupy", "assets_core", False),
    "assets:set-create": ("Utworzenie zestawu", "assets_core", False),
    "assets:collection-member-create": ("Dodanie elementu", "assets_core", False),
    "assets:set-component-create": ("Dodanie składnika zestawu", "assets_core", False),
    "assets:collection-detail": ("Zmiana składu", "assets_core", False),
    "assets:set-operation": ("Operacja zestawu", "assets_core", False),
    "assets:set-value-split": ("Rozwiązanie zestawu z podziałem wartości", "assets_core", False),
    "locations:create": ("Dodanie lokalizacji", "locations_core", True),
    "locations:create-child": ("Dodanie podlokalizacji", "locations_core", False),
    "locations:update": ("Edycja lokalizacji", "locations_core", False),
    "locations:delete": ("Usunięcie lokalizacji", "locations_core", False),
    "locations:organization-settings": ("Dane organizacji", "locations_core", True),
    "branches:create": ("Utworzenie filii", "branches", True),
    "settings:asset-type-create": ("Dodanie rodzaju środka", "asset_type_settings", True),
    "settings:asset-type-update": ("Edycja rodzaju środka", "asset_type_settings", True),
    "settings:asset-type-activate": ("Aktywacja rodzaju środka", "asset_type_settings", True),
    "settings:asset-type-deactivate": ("Dezaktywacja rodzaju środka", "asset_type_settings", True),
}

# Explicit inventory actions: opening a card from inventory is not an exception.
INVENTORY_ACTIONS = {
    "session-start", "session-close", "session-apply-to-assets", "manual-quantity-api",
    "manual-confirmation-api", "scan-file-import-api", "mobile-scan-api",
    "terminal-create-api", "terminal-sync-api", "terminal-session-bootstrap-api",
    "terminal-login", "terminal-logout-api",
}
QUEUE_ACTIONS = {"assets:" + name for name in (
    "change-approve", "change-reject", "bulk-approve", "bulk-reject",
)}
# Reports accepting POST do not change business data.
READ_ACTIONS = {"assets:labels-pdf", "assets:catalogued-pdf", "locations:labels-pdf"}
ACCOUNT_ACTIONS = {"accounts:" + name for name in (
    "login", "logout", "ui-mode-switch", "access-confirm", "user-create", "user-edit", "user-reset-password",
)}


def _ordered_targets(request):
    priority = {"locations.location": 0, "assets.assetcollection": 1, "assets.asset": 2,
                "assets.serviceplan": 3, "assets.serviceoccurrence": 4, "assets.servicecompletion": 5, "assets.serviceevent": 6}
    return sorted(target_querysets(request), key=lambda qs: (priority.get(qs.model._meta.label_lower, 3), qs.model._meta.label_lower))


def requires_approval(user):
    return bool(getattr(getattr(user, "profile", None), "changes_require_approval", False))


def _lock_people(*user_ids):
    from accounts.models import UserProfile
    users = {user.pk: user for user in get_user_model().objects.select_for_update(no_key=True).filter(pk__in=user_ids).order_by("pk")}
    for profile in UserProfile.objects.select_for_update(no_key=True).filter(user_id__in=user_ids).order_by("user_id"):
        users[profile.user_id].profile = profile
    return users


def is_executing():
    return _executing.get()


def proposal_rows(proposal):
    """Human field names and submitted values, including future form fields."""
    labels = {field.name: str(field.verbose_name) for field in Asset._meta.concrete_fields}
    from locations.models import Location
    labels.update({field.name: str(field.verbose_name) for field in Location._meta.concrete_fields if field.name not in labels})
    labels.update(asset_ids="Kartoteki", ids="Kartoteki", target_location_id="Lokalizacja docelowa",
        target_location="Lokalizacja docelowa", action="Operacja", root_location="Lokalizacja importu",
        asset_type="Rodzaj środka", method="Sposób wycofania", notes="Uwagi", action_date="Data czynności")
    ignored = {"request_id", "expected_version", "expected_updated_at", "expected_quantity", "format", "return_to"}
    baseline = proposal.payload.get("baseline", [])
    primary = next((row["values"] for row in baseline if row["model"] == "assets.asset"), {})
    if proposal.payload.get("route", "").startswith("locations:"):
        primary = next((row["values"] for row in baseline if row["model"] == "locations.location"), {})
    rows = []
    display = proposal.payload.get("display")
    submitted = {key: item["value"] for key, item in display.items()} if display else proposal.payload.get("post", {})
    for key, value in submitted.items():
        if key in ignored or key.startswith("expected_"):
            continue
        if isinstance(value, list):
            value = ", ".join(str(item) for item in value)
        before = primary.get(key, primary.get(key + "_id", "—"))
        if display:
            before = display[key].get("before", "—")
        if str(before) != str(value):
            label = display[key]["label"] if display else labels.get(key, key.replace("_", " "))
            rows.append({"label": label, "before": before or "—", "after": value or "—"})
    return rows


def can_review(user):
    return bool(user.is_authenticated and user.is_active and (
        user.is_superuser or getattr(getattr(user, "profile", None), "role", "") in {"admin", "manager"}))


def request_data(request):
    if request.content_type == "application/json":
        try:
            data = json.loads(request.body)
        except (ValueError, UnicodeDecodeError):
            raise ValidationError("Nieprawidłowe dane JSON.")
        if not isinstance(data, dict):
            raise ValidationError("Oczekiwano obiektu JSON.")
        return data
    return request.POST


def _ids(value):
    if value in (None, ""):
        return []
    if isinstance(value, str):
        value = value.split(",")
    if not isinstance(value, (tuple, list)):
        value = [value]
    try:
        if any(isinstance(v, bool) for v in value):
            raise ValueError
        result = sorted({int(v) for v in value})
        if any(v <= 0 for v in result):
            raise ValueError
        return result
    except (TypeError, ValueError):
        raise ValidationError("Nieprawidłowe identyfikatory danych.")


def target_querysets(request):
    """Resolve and authorize every source/target, for submission AND execution."""
    from locations.models import Location, OrganizationSettings
    from .models import AssetTypeDictionary, AssetAttachment, AssetServiceAlert, AssetDepreciationPlan
    from .collection_models import AssetCollection, AssetCollectionMembership
    match = request.resolver_match
    name, kw = match.view_name, match.kwargs
    if name not in OPERATIONS:
        raise ValidationError("Ta operacja nie ma zdefiniowanej obsługi kolejki.")
    _, feature, global_only = OPERATIONS[name]
    require_feature(request, feature)
    allowed = get_accessible_location_ids(request.user)
    if global_only and allowed is not None:
        raise PermissionDenied
    if name == "branches:create" and not (request.user.is_superuser or request.user.profile.role == "admin"):
        raise PermissionDenied
    data = request_data(request)
    result, asset_ids, location_ids = [], [], []
    if name in {"assets:service-plan-toggle", "assets:service-plan-settings", "assets:service-occurrence-action"}:
        from .service_models import ServicePlan, ServiceOccurrence
        if 'occurrence_id' in kw:
            occurrence = ServiceOccurrence.objects.filter(pk=kw['occurrence_id'])
            if not occurrence.exists():
                raise Http404
            plans = ServicePlan.objects.filter(pk__in=occurrence.values('plan_id'))
        else:
            plans = ServicePlan.objects.filter(pk=kw['plan_id'])
        if not plans.exists():
            raise Http404
        asset_ids += list(plans.values_list('asset_id', flat=True))
        result += [plans, ServiceOccurrence.objects.filter(plan__in=plans)]
    if name.startswith("assets:"):
        for key in ("asset_id", "id"):
            asset_ids += _ids(kw.get(key))
        if name == "assets:update":
            asset_ids += _ids(kw["pk"])
        selected = data.getlist("asset_ids") if hasattr(data, "getlist") else data.get("asset_ids", [])
        asset_ids += _ids(selected)
        if name == "assets:lt-generate":
            asset_ids += _ids(data.get("ids"))
        if name in {"assets:collection-detail", "assets:collection-member-create", "assets:set-operation", "assets:set-value-split"} and "pk" in kw:
            collection = AssetCollection.objects.filter(pk=kw["pk"])
            if not collection.exists():
                raise Http404
            result += [collection, AssetCollectionMembership.objects.filter(collection_id=kw["pk"])]
            asset_ids += list(AssetCollectionMembership.objects.filter(collection_id=kw["pk"], left_at__isnull=True).values_list("asset_id", flat=True))
        if "alert_id" in kw:
            alerts = AssetServiceAlert.objects.filter(pk=kw["alert_id"])
            if not alerts.exists():
                raise Http404
            result.append(alerts)
            asset_ids += list(alerts.values_list("asset_id", flat=True))
        if "attachment_id" in kw:
            attachments = AssetAttachment.objects.filter(pk=kw["attachment_id"], asset_id=kw["asset_id"])
            if not attachments.exists():
                raise Http404
            result.append(attachments)
        for key in ("location_fk", "parent-location_fk", "target_location_id", "target_location", "root_location"):
            location_ids += _ids(data.get(key))
        if name == "assets:import":
            types = AssetTypeDictionary.objects.filter(pk__in=_ids(data.get("asset_type")))
            if not types.exists() or not data.get("root_location") or not request.FILES.get("import_file"):
                raise ValidationError("Wybierz lokalizację, rodzaj środka i plik XLSX.")
            result.append(types)
    elif name.startswith("locations:"):
        location_ids += _ids(kw.get("id"))
        if name == "locations:organization-settings":
            result.append(OrganizationSettings.objects.all())
    elif name.startswith("settings:") and "pk" in kw:
        types = AssetTypeDictionary.objects.filter(pk=kw["pk"])
        if not types.exists():
            raise Http404
        result.append(types)
    asset_ids = sorted(set(asset_ids))
    if asset_ids:
        assets = Asset.objects.filter(pk__in=asset_ids)
        if assets.count() != len(asset_ids):
            raise Http404
        if allowed is not None and assets.exclude(location_fk_id__in=allowed).exists():
            raise PermissionDenied
        result += [assets, AssetDepreciationPlan.objects.filter(asset_id__in=asset_ids),
                   AssetCollectionMembership.objects.filter(asset_id__in=asset_ids)]
        location_ids += list(assets.exclude(location_fk_id=None).values_list("location_fk_id", flat=True))
        collection_ids = AssetCollectionMembership.objects.filter(asset_id__in=asset_ids, left_at__isnull=True).values_list("collection_id", flat=True)
        result.append(AssetCollection.objects.filter(pk__in=collection_ids))
    location_ids = sorted(set(location_ids))
    if name in {"locations:update", "locations:delete"}:
        descendants = set(location_ids)
        nodes = list(Location.objects.values_list("pk", "parent_id"))
        while True:
            expanded = descendants | {pk for pk, parent in nodes if parent in descendants}
            if expanded == descendants:
                break
            descendants = expanded
        location_ids = sorted(descendants)
        result.append(Asset.objects.filter(location_fk_id__in=location_ids))
    if location_ids:
        locations = Location.objects.filter(pk__in=location_ids)
        if locations.count() != len(location_ids):
            raise Http404
        if allowed is not None and not set(location_ids).issubset(allowed):
            raise PermissionDenied
        result.append(locations)
    return result


def snapshot(request, *, lock=False):
    rows = {}
    for queryset in _ordered_targets(request):
        if lock:
            queryset = queryset.select_for_update()
        for obj in queryset.order_by("pk"):
            label = obj._meta.label_lower
            rows[(label, obj.pk)] = {"model": label, "pk": obj.pk,
                "values": {field.attname: field.value_to_string(obj) for field in obj._meta.concrete_fields},
                "m2m": {field.name: list(getattr(obj, field.name).order_by("pk").values_list("pk", flat=True)) for field in obj._meta.many_to_many}}
    return [rows[key] for key in sorted(rows)]


def _validate_form(request):
    """Validate ordinary forms before queueing, without saving or allocating numbers."""
    from .forms import AssetForm, AssetAttachmentForm, AssetWithdrawalForm, OtDocumentForm
    from locations.forms import LocationForm, OrganizationSettingsForm, BranchNameForm
    from locations.models import Location, OrganizationSettings
    name, kw = request.resolver_match.view_name, request.resolver_match.kwargs
    form = None
    if name in {"assets:service-plan-create", "assets:service-plan-toggle", "assets:service-plan-settings", "assets:service-occurrence-action"}:
        from .service_views import service_proposal_display
        return service_proposal_display(request)
    if name == 'assets:set-value-split':
        from .set_value_views import value_split_proposal_display
        return value_split_proposal_display(request, kw['pk'])
    if name in {"assets:create", "assets:update"}:
        allowed = get_accessible_location_ids(request.user)
        locations = Location.objects.filter(is_active=True)
        if allowed is not None:
            locations = locations.filter(pk__in=allowed)
        form = AssetForm(request.POST, instance=Asset.objects.get(pk=kw["pk"]) if name.endswith(":update") else None,
                         location_queryset=locations, preserve_catalogued=name.endswith(":update"))
    elif name == "assets:attachment-upload":
        form = AssetAttachmentForm(request.POST, request.FILES)
    elif name == "assets:asset-withdraw":
        form = AssetWithdrawalForm(request.POST)
    elif name == "assets:ot-generate":
        form = OtDocumentForm(request.POST)
    elif name in {"locations:create", "locations:create-child", "locations:update"}:
        instance = Location.objects.get(pk=kw["id"]) if name == "locations:update" else None
        parent = Location.objects.get(pk=kw["id"]) if name == "locations:create-child" else instance.parent if instance else None
        form = LocationForm(request.POST, instance=instance, parent=parent)
    elif name == "locations:organization-settings":
        form = OrganizationSettingsForm(request.POST, instance=OrganizationSettings.objects.first())
    elif name == "branches:create":
        form = BranchNameForm(request.POST)
    if form is not None and not form.is_valid():
        raise ValidationError([str(error) for errors in form.errors.values() for error in errors])
    if form is None:
        return None
    def text(value):
        if isinstance(value, bool):
            return "Tak" if value else "Nie"
        return str(value) if value is not None else ""
    display = {}
    for key, value in form.cleaned_data.items():
        if key not in form.fields or key.startswith("expected_"):
            continue
        if isinstance(form, AssetForm):
            from .forms import SYSTEM_MANAGED_ASSET_FIELDS
            if key in SYSTEM_MANAGED_ASSET_FIELDS:
                continue
        if getattr(getattr(form, "instance", None), "pk", None) and key not in form.changed_data:
            continue
        field = form.fields[key]
        before = form.initial.get(key)
        if hasattr(field, "queryset") and before:
            before = field.queryset.filter(pk=before).first() or before
        if getattr(field, "choices", None) and not hasattr(field, "queryset"):
            choices = dict(field.choices)
            before, value = choices.get(before, before), choices.get(value, value)
        display[key] = {"label": str(field.label or key), "value": text(value), "before": text(before)}
    return display


def enqueue(request):
    from django.conf import settings
    display = _validate_form(request)
    source = request_data(request)
    json_body = request.content_type == "application/json"
    post = source if json_body else {key: source.getlist(key) for key in source if key != "csrfmiddlewaretoken"}
    uploads, size = [], 0
    for key in request.FILES:
        for upload in request.FILES.getlist(key):
            size += upload.size
            if size > getattr(settings, "CHANGE_QUEUE_MAX_FILE_BYTES", 25 * 1024 * 1024):
                raise ValidationError("Pliki wniosku przekraczają limit 25 MB.")
            upload.seek(0)
            uploads.append((key, upload.name, upload.content_type, upload.read()))
    with transaction.atomic():
        _lock_people(request.user.pk)
        baseline = snapshot(request, lock=True)
        payload = {"schema": 1, "route": request.resolver_match.view_name,
            "kwargs": request.resolver_match.kwargs, "query": request.GET.urlencode(),
            "json": json_body, "post": post, "baseline": baseline,
            "title": OPERATIONS[request.resolver_match.view_name][0], "display": display}
        existing = AssetChangeRequest.objects.filter(requested_by=request.user,
            operation="command", status="pending", payload=payload).first()
        if existing:
            old_files = [(file.field_name, file.original_filename, file.content_type, bytes(file.data)) for file in existing.proposal_files.all()]
            if old_files == uploads:
                return existing
        proposal = AssetChangeRequest.objects.create(requested_by=request.user,
            operation=AssetChangeRequest.Operation.COMMAND, payload=payload)
        ChangeRequestFile.objects.bulk_create([ChangeRequestFile(change_request=proposal,
            field_name=key, original_filename=name, content_type=content_type or "application/octet-stream", data=data)
            for key, name, content_type, data in uploads])
    return proposal


def reconstructed_request(proposal, reviewer_request):
    payload = proposal.payload
    if payload.get("schema") != 1 or payload.get("route") not in OPERATIONS:
        raise ValidationError("Nieobsługiwana wersja wniosku.")
    path = reverse(payload["route"], kwargs=payload["kwargs"])
    if payload["query"]:
        path += "?" + payload["query"]
    factory = RequestFactory()
    if payload["json"]:
        request = factory.post(path, data=payload["post"], content_type="application/json")
    else:
        data = dict(payload["post"])
        for upload in proposal.proposal_files.all():
            data.setdefault(upload.field_name, []).append(SimpleUploadedFile(upload.original_filename,
                bytes(upload.data), content_type=upload.content_type))
        request = factory.post(path, data=data)
    # Current author permissions, never the reviewer's privileges or saved session.
    request.user = get_user_model().objects.select_related("profile").get(pk=proposal.requested_by_id)
    if not request.user.is_active:
        raise ValidationError("Konto zgłaszającego jest nieaktywne.")
    request.resolver_match = resolve(request.path_info)
    request.session = {}
    request._messages = FallbackStorage(request)
    if reviewer_request is not None:
        request.META["HTTP_HOST"] = reviewer_request.get_host()
        request.META["wsgi.url_scheme"] = "https" if reviewer_request.is_secure() else "http"
    return request


def approve_command(proposal, reviewer, reviewer_request=None):
    if not can_review(reviewer) or proposal.requested_by_id == reviewer.pk:
        raise PermissionDenied("Nie można zatwierdzić własnego wniosku.")
    with _file_transaction(), transaction.atomic():
        proposal = AssetChangeRequest.objects.select_for_update().get(pk=proposal.pk)
        if proposal.status != AssetChangeRequest.Status.PENDING:
            raise ValidationError("Wniosek został już rozpatrzony.")
        people = _lock_people(proposal.requested_by_id, reviewer.pk)
        reviewer = people[reviewer.pk]
        if not can_review(reviewer) or proposal.requested_by_id == reviewer.pk:
            raise PermissionDenied("Brak uprawnień do zatwierdzenia tego wniosku.")
        request = reconstructed_request(proposal, reviewer_request)
        current = snapshot(request, lock=True)
        if current != proposal.payload["baseline"]:
            raise ValidationError("Dane zmieniły się od zgłoszenia wniosku, także wskutek inwentaryzacji. Odrzuć wniosek i zgłoś aktualną zmianę.")
        token = _executing.set(True)
        try:
            response = request.resolver_match.func(request, **request.resolver_match.kwargs)
            if hasattr(response, "render"):
                response.render()
            errors = [str(message) for message in request._messages if message.level >= messages.ERROR]
            if response.status_code >= 400:
                errors.append("Operacja nie przeszła bieżącej kontroli danych lub uprawnień.")
            if response.get("Content-Type", "").startswith("application/json"):
                result = json.loads(response.content)
                if result.get("success") is False or result.get("ok") is False:
                    errors.append(result.get("error", "Nie udało się zapisać zmiany."))
            # Forms normally redirect on success. A rendered form contains errors or no save.
            if response.status_code == 200 and response.get("Content-Type", "").startswith("text/html"):
                if request.resolver_match.view_name != "assets:import":
                    errors.append("Formularz wymaga poprawienia. Odrzuć wniosek i zgłoś go ponownie.")
                else:
                    # Imports may return a partial report; approval requires a complete transaction.
                    from .models import AssetImportReceipt
                    import hashlib
                    upload = proposal.proposal_files.filter(field_name="import_file").first()
                    receipt = AssetImportReceipt.objects.filter(source_sha256=hashlib.sha256(bytes(upload.data)).hexdigest(),
                        root_id_snapshot=int(request.POST["root_location"]), asset_type_id_snapshot=int(request.POST["asset_type"])).first() if upload else None
                    if receipt is None or receipt.report.get("error_rows"):
                        errors.append("Import zawiera błędy. Popraw plik i zgłoś nowy wniosek.")
            # This is an internal response, not the end of the outer HTTP request.
            # HttpResponse.close() emits request_finished and would close the DB
            # connection while the approval transaction is still in progress.
            stream = getattr(response, "file_to_stream", None)
            if stream is not None:
                stream.close()
            if errors:
                raise ValidationError(errors)
            proposal.status = AssetChangeRequest.Status.APPROVED
            proposal.reviewed_by = reviewer
            proposal.reviewed_at = timezone.now()
            proposal.save(update_fields=["status", "reviewed_by", "reviewed_at", "updated_at"])
        finally:
            _executing.reset(token)
    return proposal


def queue_response(request, proposal):
    url = reverse("assets:change-detail", kwargs={"pk": proposal.pk})
    message = f"Zmiana #{proposal.pk} oczekuje na zatwierdzenie. Dane nie zostały jeszcze zmienione."
    if request.content_type == "application/json" or request.POST.get("format") == "json" or "application/json" in request.headers.get("Accept", ""):
        return JsonResponse({"success": True, "ok": True, "queued": True, "request_id": proposal.pk,
            "request_url": url, "message": message}, status=202)
    messages.info(request, message)
    return redirect(url)


class ChangeQueueMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        if request.method in {"GET", "HEAD", "OPTIONS"} or not request.user.is_authenticated or is_executing():
            return None
        name = request.resolver_match.view_name
        # This branch only renders a preview; confirmation remains a queued write.
        if name == 'assets:set-value-split' and request.POST.get('step') == 'preview':
            return None
        if name in QUEUE_ACTIONS or name in READ_ACTIONS:
            return None
        if name == "assets:depreciation-plan" and request.POST.get("action") == "generate":
            return None
        if name.startswith("inventory:") and name.split(":", 1)[1] in INVENTORY_ACTIONS:
            return None
        # Authentication, own password/preferences and administrative account controls.
        if name in ACCOUNT_ACTIONS:
            return None
        if name in OPERATIONS:
            try:
                with transaction.atomic():
                    request.user = _lock_people(request.user.pk)[request.user.pk]
                    if requires_approval(request.user):
                        return queue_response(request, enqueue(request))
                    # Share source locks with approval; views retain their error responses.
                    try:
                        targets = _ordered_targets(request)
                    except (ValidationError, PermissionDenied, Http404):
                        targets = []
                    for queryset in targets:
                        list(queryset.select_for_update().order_by('pk').values_list('pk', flat=True))
                    return view_func(request, *view_args, **view_kwargs)
            except ValidationError as error:
                if request.content_type == "application/json" or request.POST.get("format") == "json":
                    return JsonResponse({"success": False, "ok": False, "error": "; ".join(error.messages)}, status=400)
                messages.error(request, "; ".join(error.messages))
                return redirect(request.path)
        if requires_approval(request.user):
            raise PermissionDenied("Ta operacja nie ma jeszcze obsługi zatwierdzania. Skontaktuj się z administratorem.")
        return None
