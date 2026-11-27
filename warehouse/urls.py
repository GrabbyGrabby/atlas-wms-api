"""URL routing for warehouse API endpoints."""

from django.urls import path

from warehouse.views import (
    AdminResetPasswordView,
    AdminUserDetailView,
    AdminUserListCreateView,
    AuditorDashboardView,
    CurrentUserView,
    LoadPalletView,
    LoginView,
    RefreshTokenView,
    ShuttleStatusView,
    UnloadPalletView,
    WarehouseMapView,
)

urlpatterns = [
    path("auth/login/", LoginView.as_view(), name="auth-login"),
    path("auth/refresh/", RefreshTokenView.as_view(), name="auth-refresh"),
    path("auth/me/", CurrentUserView.as_view(), name="auth-me"),
    path("warehouse/map/", WarehouseMapView.as_view(), name="warehouse-map"),
    path("warehouse/load/", LoadPalletView.as_view(), name="warehouse-load"),
    path("warehouse/unload/", UnloadPalletView.as_view(), name="warehouse-unload"),
    path("shuttle/", ShuttleStatusView.as_view(), name="shuttle-status"),
    path("auditor/dashboard/", AuditorDashboardView.as_view(), name="auditor-dashboard"),
    path("users/", AdminUserListCreateView.as_view(), name="admin-users"),
    path("users/<int:user_id>/", AdminUserDetailView.as_view(), name="admin-user-detail"),
    path(
        "users/<int:user_id>/reset-password/",
        AdminResetPasswordView.as_view(),
        name="admin-user-reset-password",
    ),
]
