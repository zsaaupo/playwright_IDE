from django.contrib import admin

from .models import Project, ProjectRevision, ProjectSettings, ProjectTarget


class ProjectInspectionAdmin(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Project)
class ProjectAdmin(ProjectInspectionAdmin):
    list_display = ("name", "owner", "revision", "last_opened_at", "updated_at")
    list_select_related = ("owner",)
    search_fields = ("name", "owner__email")


@admin.register(ProjectTarget)
class ProjectTargetAdmin(ProjectInspectionAdmin):
    list_display = ("project", "url", "updated_at")
    list_select_related = ("project",)
    search_fields = ("project__name", "url")


@admin.register(ProjectSettings)
class ProjectSettingsAdmin(ProjectInspectionAdmin):
    list_display = ("project", "browser", "headless", "workers", "updated_at")
    list_select_related = ("project",)
    list_filter = ("browser", "headless")


@admin.register(ProjectRevision)
class ProjectRevisionAdmin(ProjectInspectionAdmin):
    list_display = ("project", "number", "created_at")
    list_select_related = ("project",)
    search_fields = ("project__name", "project__owner__email")
