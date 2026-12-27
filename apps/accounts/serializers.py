from rest_framework import serializers

from .models import User, UserPreference


class AccountSerializer(serializers.ModelSerializer):
    theme = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = ("id", "email", "first_name", "last_name", "email_verified_at", "theme")

    def get_theme(self, user):
        preference = getattr(user, "preferences", None)
        return preference.theme if preference else UserPreference.Theme.SYSTEM


class ProfileSerializer(serializers.Serializer):
    first_name = serializers.CharField(max_length=150, allow_blank=True, required=False)
    last_name = serializers.CharField(max_length=150, allow_blank=True, required=False)
    theme = serializers.ChoiceField(choices=UserPreference.Theme.choices, required=False)


class AccountActionSerializer(serializers.Serializer):
    def to_internal_value(self, data):
        if not isinstance(data, dict):
            raise serializers.ValidationError("Submit an object containing the account fields.")
        form = self.context["form_class"](data)
        if not form.is_valid():
            errors = dict(form.errors)
            if "__all__" in errors:
                errors["non_field_errors"] = errors.pop("__all__")
            raise serializers.ValidationError(errors)
        return form.cleaned_data
