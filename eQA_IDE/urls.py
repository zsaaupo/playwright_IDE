from django.contrib import admin
from django.urls import include, path

from apps.common.views import health
from apps.agents.setup import ai_setup

admin.site.site_header = "eQA administration"

urlpatterns = [
    path("admin/", admin.site.urls),
    path("health/", health, name="health"),
    path("ai/setup/", ai_setup, name="ai-setup"),
    path("ai/setup/<slug:provider>/", ai_setup, name="ai-provider"),
    path("api/auth/", include("apps.accounts.urls_api")),
    path("api/projects/", include("apps.projects.urls_api")),
    path("projects/", include("apps.projects.urls")),
    path("", include("apps.accounts.urls")),
]
