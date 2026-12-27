from django.urls import path

from apps.targets.views import ProjectImport

from . import views

app_name = "projects"

urlpatterns = [
    path("", views.ProjectDashboard.as_view(), name="dashboard"),
    path("new/", views.ProjectEditor.as_view(), name="create"),
    path("import/", ProjectImport.as_view(), name="import"),
    path("<uuid:project_id>/", views.ProjectDetail.as_view(), name="detail"),
    path("<uuid:project_id>/open/", views.ProjectOpen.as_view(), name="open"),
    path("<uuid:project_id>/workspace/", views.ProjectWorkspace.as_view(), name="workspace"),
    path("<uuid:project_id>/settings/", views.ProjectEditor.as_view(), name="settings"),
    path("<uuid:project_id>/delete/", views.ProjectDelete.as_view(), name="delete"),
]
