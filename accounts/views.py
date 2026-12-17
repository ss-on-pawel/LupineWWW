import logging
from functools import wraps

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST
from django.db import transaction, IntegrityError

from config.features import FULL, LITE, STANDARD, ENTERPRISE, EDITION_LABELS, UI_MODE_SESSION_KEY, is_lite_mode, require_feature, presentation_switch_allowed, available_presentation_views

from .forms import UserCreateForm, UserEditForm
from .mail import send_system_email
from .access_links import access_link_email

User = get_user_model()

logger = logging.getLogger(__name__)
LITE_UNSAFE_PATH_PREFIXES = (
    "/filie/",
    "/assets/archive/",
    "/assets/changes/",
    "/assets/import/",
    "/assets/reports/",
    "/settings/",
    "/accounts/users/",
)
LITE_UNSAFE_PATH_PARTS = (
    "/depreciation/",
    "/attachments/",
    "/service-alerts/",
)


def _is_panel_admin(user):
    if user.is_superuser:
        return True
    try:
        return user.profile.role == "admin"
    except Exception:
        return False


def _can_manage_account(actor, target):
    # Application administrators must not cross the Django privilege boundary.
    if actor.is_superuser:
        return True
    if target.is_superuser:
        return False
    return not target.is_staff or actor.is_staff


def panel_admin_required(view_func):
    @wraps(view_func)
    def check_admin(request, *args, **kwargs):
        if _is_panel_admin(request.user):
            return view_func(request, *args, **kwargs)
        return HttpResponseForbidden()

    return login_required(check_admin)


@panel_admin_required
def user_list(request):
    require_feature(request, "user_admin")
    users = (
        User.objects.select_related("profile")
        .prefetch_related("profile__allowed_locations")
        .order_by("username")
    )
    for user in users:
        user.can_manage_account = _can_manage_account(request.user, user)
    return render(request, "accounts/user_list.html", {"users": users})


@panel_admin_required
def user_create(request):
    require_feature(request, "user_admin")
    if request.method == "POST":
        form = UserCreateForm(request.POST, lite_mode=is_lite_mode(request))
        if form.is_valid():
            try:
                with transaction.atomic():
                    user = form.save()
            except IntegrityError:
                if not User.objects.filter(username=form.cleaned_data['username']).exists():
                    raise
                form.add_error('username', 'Ten login jest już zajęty. Otwórz istniejące konto na liście użytkowników.')
            else:
                _send_access_message(request, user, created=True)
                return redirect("accounts:user-list")
    else:
        form = UserCreateForm(lite_mode=is_lite_mode(request))
    return render(request, "accounts/user_form.html", {"form": form, "is_create": True})


@panel_admin_required
@transaction.atomic
def user_edit(request, pk):
    require_feature(request, "user_admin")
    edited_user = get_object_or_404(User, pk=pk)
    if not _can_manage_account(request.user, edited_user):
        return HttpResponseForbidden()
    if request.method == "POST":
        form = UserEditForm(request.POST, instance=edited_user, lite_mode=is_lite_mode(request))
        if form.is_valid():
            if edited_user.pk == request.user.pk and edited_user.profile.changes_require_approval != form.cleaned_data['changes_require_approval']:
                form.add_error('changes_require_approval', 'Sposób zatwierdzania własnych zmian może zmienić inny administrator.')
                return render(request, 'accounts/user_form.html', {'form': form, 'is_create': False, 'edited_user': edited_user})
            form.save()
            messages.success(request, "Dane użytkownika zostały zaktualizowane.")
            return redirect("accounts:user-list")
    else:
        form = UserEditForm(instance=edited_user, lite_mode=is_lite_mode(request))
    return render(
        request,
        "accounts/user_form.html",
        {"form": form, "is_create": False, "edited_user": edited_user},
    )


@panel_admin_required
@require_POST
def user_reset_password(request, pk):
    require_feature(request, "user_admin")
    user = get_object_or_404(User, pk=pk)
    if not _can_manage_account(request.user, user):
        return HttpResponseForbidden()
    _send_access_message(request, user)
    return redirect("accounts:user-list")


@login_required
@require_POST
def ui_mode_switch(request):
    if not presentation_switch_allowed(request):
        return HttpResponseForbidden()

    mode = request.POST.get("ui_mode", '')
    mode = STANDARD if mode == FULL else mode
    if mode not in available_presentation_views():
        return HttpResponseForbidden()
    request.session[UI_MODE_SESSION_KEY] = FULL if mode == STANDARD else mode
    messages.info(request, f"Włączono widok {EDITION_LABELS[mode]}.")

    next_url = request.POST.get("next") or request.META.get("HTTP_REFERER") or "/"
    if not url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
        next_url = "/"
    if mode != ENTERPRISE and next_url.startswith('/filie/'):
        next_url = '/'
    if mode == LITE:
        for prefix in LITE_UNSAFE_PATH_PREFIXES:
            if next_url.startswith(prefix):
                next_url = "/"
                break
        for path_part in LITE_UNSAFE_PATH_PARTS:
            if path_part in next_url:
                next_url = "/"
                break
    return redirect(next_url)


def _send_access_message(request, user, created=False):
    prefix = 'Konto zostało utworzone. ' if created else ''
    if not user.is_active:
        messages.warning(request, prefix + 'Konto jest nieaktywne. Aktywuj je przed wysłaniem linku do ustawienia hasła.')
        return
    if not user.email:
        messages.warning(request, prefix + 'Uzupełnij adres e-mail użytkownika, aby wysłać link. Hasło nie zostało zmienione.')
        return
    try:
        subject, body = access_link_email(request, user)
        send_system_email(subject=subject, body=body, recipients=[user.email])
    except Exception as error:
        # SMTP exceptions can contain addresses or credentials; do not log the
        # exception text, message body, token or password.
        logger.warning('Account link delivery failed: user_id=%s error_type=%s', user.pk, type(error).__name__)
        messages.warning(request, prefix + 'Nie udało się wysłać wiadomości. Hasło nie zostało zmienione. Ponów wysyłkę na liście użytkowników lub sprawdź konfigurację poczty.')
    else:
        messages.success(request, prefix + 'Wiadomość z jednorazowym linkiem do ustawienia hasła została przekazana do wysyłki. Link jest ważny przez godzinę.')
