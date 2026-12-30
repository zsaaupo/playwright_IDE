from django.urls import include, path

from apps.targets.views import ProjectImportAPI
from apps.terminal.views import LocalTerminalTicketAPI

from . import view_api

app_name = "projects_api"

urlpatterns = [
    path("", view_api.ProjectListAPI.as_view(), name="list"),
    path("import/", ProjectImportAPI.as_view(), name="import"),
    path("<uuid:project_id>/", view_api.ProjectDetailAPI.as_view(), name="detail"),
    path("<uuid:project_id>/open/", view_api.ProjectOpenAPI.as_view(), name="open"),
    path("<uuid:project_id>/files/", include("apps.files.urls")),
    path("<uuid:project_id>/assistant/", include("apps.common.ai.urls")),
    path("<uuid:project_id>/terminal-ticket/", LocalTerminalTicketAPI.as_view(), name="terminal-ticket"),
]
