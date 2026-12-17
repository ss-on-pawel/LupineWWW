from django.contrib.auth import views as auth_views
from django.urls import path

from . import views
from .access_views import AccountAccessConfirmView

app_name = "accounts"

urlpatterns = [
    path('access/complete/', auth_views.PasswordResetCompleteView.as_view(
        template_name='accounts/access_complete.html'), name='access-complete'),
    path('access/<uidb64>/<token>/', AccountAccessConfirmView.as_view(), name='access-confirm'),
    path(
        "login/",
        auth_views.LoginView.as_view(
            template_name="accounts/login.html",
            redirect_authenticated_user=True,
        ),
        name="login",
    ),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("ui-mode/", views.ui_mode_switch, name="ui-mode-switch"),
    path("users/", views.user_list, name="user-list"),
    path("users/new/", views.user_create, name="user-create"),
    path("users/<int:pk>/edit/", views.user_edit, name="user-edit"),
    path("users/<int:pk>/reset-password/", views.user_reset_password, name="user-reset-password"),
]
