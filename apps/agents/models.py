from django.conf import settings
from django.db import models

from apps.common.models import TimestampedModel


class AIConnection(TimestampedModel):
    class Provider(models.TextChoices):
        OPENAI = "openai", "OpenAI"
        ANTHROPIC = "anthropic", "Anthropic Claude"
        GEMINI = "gemini", "Google Gemini"
        GITHUB = "github", "GitHub Copilot"

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="ai_connections")
    provider = models.CharField(max_length=16, choices=Provider.choices)
    encrypted_key = models.TextField(editable=False)
    model_ids = models.JSONField(default=list)
    enabled = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["owner", "provider"], name="one_ai_connection_per_owner_provider"),
            models.CheckConstraint(
                condition=models.Q(provider__in=("openai", "anthropic", "gemini", "github")),
                name="known_ai_provider",
            ),
        ]

    def __str__(self):
        return self.get_provider_display()
