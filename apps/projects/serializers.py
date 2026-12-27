from rest_framework import serializers

from .models import Project, ProjectSettings
from .validators import validate_website_url


class ProjectSettingsSerializer(serializers.ModelSerializer):
    class Meta:
        model = ProjectSettings
        fields = ProjectSettings.CONFIG_FIELDS


class ProjectSerializer(serializers.ModelSerializer):
    target_url = serializers.URLField(source="target.url", read_only=True)
    settings = ProjectSettingsSerializer(read_only=True)

    class Meta:
        model = Project
        fields = (
            "id", "name", "description", "target_url", "settings",
            "revision", "created_at", "updated_at", "last_opened_at",
        )


class ProjectCreateSerializer(serializers.ModelSerializer):
    target_url = serializers.URLField(max_length=2048, validators=[validate_website_url])
    settings = ProjectSettingsSerializer(required=False)

    class Meta:
        model = Project
        fields = ("name", "description", "target_url", "settings")


class ProjectUpdateSerializer(ProjectCreateSerializer):
    revision = serializers.IntegerField(min_value=1, required=False)

    class Meta(ProjectCreateSerializer.Meta):
        fields = (*ProjectCreateSerializer.Meta.fields, "revision")
