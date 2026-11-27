"""Root URL configuration for Atlas WMS API."""

from django.contrib import admin
from django.urls import include, path

from warehouse.views import HealthCheckView

urlpatterns = [
    path("", HealthCheckView.as_view(), name="root-status"),
    path("health/", HealthCheckView.as_view(), name="health-root"),
    path("api/health/", HealthCheckView.as_view(), name="health-api"),
    path("admin/", admin.site.urls),
    path("api/", include("warehouse.urls")),
]
