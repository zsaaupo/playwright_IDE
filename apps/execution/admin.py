from django.contrib import admin

from .models import TestRun


@admin.register(TestRun)
class TestRunAdmin(admin.ModelAdmin):
    list_display = ("id", "project", "status", "outcome", "report_status", "created_at")
    list_filter = ("status", "outcome", "report_status")
    list_select_related = ("project",)
    search_fields = ("project__name",)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
