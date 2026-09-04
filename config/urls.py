from django.contrib import admin
from django.urls import path

from apps.common.views import healthz, home, readyz

urlpatterns = [
    path("", home, name="home"),
    path("admin/", admin.site.urls),
    path("healthz/", healthz, name="healthz"),
    path("readyz/", readyz, name="readyz"),
]
