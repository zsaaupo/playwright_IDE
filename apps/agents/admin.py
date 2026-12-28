from django.contrib import admin

from .models import AIConnection


@admin.register(AIConnection)
class AIConnectionAdmin(admin.ModelAdmin):
    list_display = ("provider", "enabled", "updated_at")
    fields = ("provider", "enabled", "model_ids", "updated_at")
    readonly_fields = fields
    actions = None

    def get_queryset(self, request):
        return super().get_queryset(request).filter(owner=request.user).defer("encrypted_key")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
