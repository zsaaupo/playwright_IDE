from django import forms
from django.contrib import admin, messages
from django.contrib.auth.admin import UserAdmin
from django.contrib.auth.forms import AdminUserCreationForm, UserChangeForm
from django.db import transaction

from apps.terminal.operator import OperatorSettingError, configured_operator_id, set_terminal_operator

from .models import OTPVerification, User, UserPreference


class AccountCreationForm(AdminUserCreationForm):
    class Meta(AdminUserCreationForm.Meta):
        model = User
        fields = ("email",)


class AccountChangeForm(UserChangeForm):
    trusted_terminal_operator = forms.BooleanField(
        label="Trusted terminal operator",
        required=False,
        help_text=(
            "Allows this verified account to use local PowerShell when AI credentials are configured. "
            "Enabling it transfers the role from any previous operator."
        ),
    )

    class Meta(UserChangeForm.Meta):
        model = User
        fields = "__all__"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk is not None and "trusted_terminal_operator" in self.fields:
            try:
                self.initial["trusted_terminal_operator"] = configured_operator_id() == str(self.instance.pk)
            except OperatorSettingError:
                self.fields["trusted_terminal_operator"].help_text = "The saved operator setting is unavailable."

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("trusted_terminal_operator") and (
            not cleaned.get("is_active") or cleaned.get("email_verified_at") is None
        ):
            self.add_error("trusted_terminal_operator", "Choose an active account with a verified email address.")
        return cleaned


@admin.register(User)
class AccountAdmin(UserAdmin):
    add_form = AccountCreationForm
    form = AccountChangeForm
    list_display = ("email", "first_name", "last_name", "is_staff", "is_active", "email_verified_at")
    search_fields = ("email", "first_name", "last_name")
    ordering = ("email",)
    fieldsets = (
        (None, {"fields": ("email", "password")}),
        ("Profile", {"fields": ("first_name", "last_name", "email_verified_at")}),
        ("Access", {"fields": ("is_active", "is_staff", "is_superuser", "groups", "user_permissions")}),
        ("Dates", {"fields": ("last_login", "date_joined")}),
    )
    add_fieldsets = (
        (None, {"fields": ("email", "usable_password", "password1", "password2")}),
    )

    def get_fieldsets(self, request, obj=None):
        fieldsets = super().get_fieldsets(request, obj)
        if obj is None:
            return fieldsets
        if request.user.is_superuser:
            return (*fieldsets, ("Terminal", {"fields": ("trusted_terminal_operator",)}))
        return tuple(
            (title, {"fields": ("is_active",)}) if title == "Access" else (title, options)
            for title, options in fieldsets
        )

    def has_change_permission(self, request, obj=None):
        allowed = super().has_change_permission(request, obj)
        if not allowed or obj is None or request.user.is_superuser:
            return allowed
        try:
            return not obj.is_superuser and configured_operator_id() != str(obj.pk)
        except OperatorSettingError:
            return False

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        if not change or not request.user.is_superuser or "trusted_terminal_operator" not in form.changed_data:
            return
        enabled = form.cleaned_data["trusted_terminal_operator"]

        def save_operator():
            try:
                set_terminal_operator(obj.pk, enabled)
            except OperatorSettingError as error:
                self.message_user(request, str(error), level=messages.ERROR)

        transaction.on_commit(save_operator, using=obj._state.db)


@admin.register(OTPVerification)
class OTPVerificationAdmin(admin.ModelAdmin):
    list_display = ("user", "purpose", "attempts", "expires_at", "consumed_at")
    fields = readonly_fields = (*list_display, "created_at", "updated_at")
    search_fields = ("user__email",)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(UserPreference)
class UserPreferenceAdmin(admin.ModelAdmin):
    list_display = ("user", "theme", "updated_at")
    search_fields = ("user__email",)
