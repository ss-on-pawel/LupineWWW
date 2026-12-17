from __future__ import annotations

from functools import wraps

from django.conf import settings
from django.core.exceptions import PermissionDenied


FULL = "full"
LITE = "lite"
STANDARD = "standard"
ENTERPRISE = "enterprise"
EDITION_LABELS = {LITE: "Lite", STANDARD: "Standard", ENTERPRISE: "Enterprise"}
UI_MODE_SESSION_KEY = "lupine_ui_mode"


FEATURES = {
    "assets_core",
    "asset_archive",
    "asset_attachments",
    "asset_import",
    "asset_labels",
    "asset_lt_documents",
    "asset_ot_documents",
    "asset_type_settings",
    "asset_withdraw",
    "approval_queue",
    "depreciation",
    "inventory_core",
    "inventory_reports",
    "locations_core",
    "service_alerts",
    "terminal",
    "user_admin",
    "branches",
}

LITE_DISABLED_FEATURES = {
    "asset_archive",
    "asset_attachments",
    "asset_import",
    "asset_lt_documents",
    "asset_ot_documents",
    "asset_type_settings",
    "approval_queue",
    "depreciation",
    "service_alerts",
}


def get_product_edition() -> str:
    edition = str(getattr(settings, "LUPINE_EDITION", FULL) or FULL).strip().lower()
    return STANDARD if edition == FULL else edition if edition in EDITION_LABELS else LITE


def get_ui_mode(request) -> str:
    edition = get_product_edition()
    user = getattr(request, "user", None)
    # Preserve login redirects: anonymous requests have no account entitlement yet.
    if not getattr(user, 'is_authenticated', False):
        return LITE if edition == LITE else FULL
    profile = getattr(user, "profile", None) if getattr(user, "is_authenticated", False) else None
    assigned = getattr(profile, "interface_mode", LITE)
    if presentation_switch_allowed(request):
        # APP can demonstrate each edition without changing account assignments.
        assigned = getattr(request, 'session', {}).get(UI_MODE_SESSION_KEY, ENTERPRISE if edition == ENTERPRISE else FULL)
    modes = {LITE: LITE, FULL: STANDARD, STANDARD: STANDARD, ENTERPRISE: ENTERPRISE}
    ranks = {LITE: 0, STANDARD: 1, ENTERPRISE: 2}
    effective = min((modes.get(assigned, LITE), edition), key=lambda mode: ranks[mode])
    return FULL if effective == STANDARD else effective


def presentation_switch_allowed(request) -> bool:
    return bool(getattr(settings, 'LUPINE_PRESENTATION_MODE', False) is True
                and user_can_switch_ui_mode(getattr(request, 'user', None)))


def current_view(request) -> str:
    mode = get_ui_mode(request)
    return STANDARD if mode == FULL else mode


def available_presentation_views():
    return [LITE, STANDARD, ENTERPRISE][:list(EDITION_LABELS).index(get_product_edition()) + 1]


def user_can_switch_ui_mode(user) -> bool:
    if not getattr(user, "is_authenticated", False):
        return False
    if getattr(user, "is_superuser", False) or getattr(user, "is_staff", False):
        return True
    profile = getattr(user, "profile", None)
    return bool(profile and getattr(profile, "role", None) == profile.Role.ADMIN)


def is_lite_mode(request) -> bool:
    return get_ui_mode(request) == LITE


def feature_enabled(request, feature_key: str) -> bool:
    if feature_key not in FEATURES:
        return False
    if feature_key == "branches":
        return current_view(request) == ENTERPRISE
    if not is_lite_mode(request):
        return True
    return feature_key not in LITE_DISABLED_FEATURES


def require_feature(request, feature_key: str) -> None:
    if not feature_enabled(request, feature_key):
        raise PermissionDenied


def feature_required(feature_key: str):
    def decorator(view_func):
        @wraps(view_func)
        def wrapped(request, *args, **kwargs):
            require_feature(request, feature_key)
            return view_func(request, *args, **kwargs)

        return wrapped

    return decorator


class FeatureRequiredMixin:
    feature_key = None

    def dispatch(self, request, *args, **kwargs):
        if self.feature_key:
            require_feature(request, self.feature_key)
        return super().dispatch(request, *args, **kwargs)


def build_feature_map(request) -> dict[str, bool]:
    return {feature_key: feature_enabled(request, feature_key) for feature_key in FEATURES}


def feature_context(request) -> dict:
    view = current_view(request)
    choices = available_presentation_views()
    next_view = choices[(choices.index(view) + 1) % len(choices)]
    return {
        "features": build_feature_map(request),
        "lupine_product_edition": get_product_edition(),
        "lupine_edition_label": EDITION_LABELS[get_product_edition()],
        "lupine_view": view,
        "lupine_view_label": EDITION_LABELS[view],
        "lupine_next_view": next_view,
        "lupine_next_view_label": EDITION_LABELS[next_view],
        "lupine_can_choose_view": presentation_switch_allowed(request) and len(choices) > 1,
        "lupine_ui_mode": get_ui_mode(request),
        "lupine_is_lite_mode": is_lite_mode(request),
        "lupine_can_switch_ui_mode": presentation_switch_allowed(request) and len(choices) > 1,
    }
