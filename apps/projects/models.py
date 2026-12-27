from uuid import uuid4

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models

from apps.common.models import TimestampedModel

from .validators import validate_website_url


class Project(TimestampedModel):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="projects"
    )
    name = models.CharField(max_length=120)
    description = models.TextField(max_length=2000, blank=True)
    revision = models.PositiveIntegerField(default=1, editable=False)
    last_opened_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["owner", "-last_opened_at"], name="proj_owner_recent_idx"),
        ]

    def __str__(self):
        return self.name


class ProjectTarget(TimestampedModel):
    project = models.OneToOneField(Project, on_delete=models.CASCADE, related_name="target")
    url = models.URLField(max_length=2048, validators=[validate_website_url])

    def __str__(self):
        return self.project.name


class ProjectSettings(TimestampedModel):
    class Browser(models.TextChoices):
        CHROMIUM = "chromium", "Chromium"
        FIREFOX = "firefox", "Firefox"
        WEBKIT = "webkit", "WebKit"

    class Screenshot(models.TextChoices):
        OFF = "off", "Off"
        ALWAYS = "on", "Always"
        FAILURE = "only-on-failure", "On failure"

    class Recording(models.TextChoices):
        OFF = "off", "Off"
        ALWAYS = "on", "Always"
        FAILURE = "retain-on-failure", "Retain on failure"

    browser = models.CharField(max_length=10, choices=Browser.choices, default=Browser.CHROMIUM)
    headless = models.BooleanField(default=True)
    workers = models.PositiveSmallIntegerField(default=1, validators=[MinValueValidator(1)])
    retries = models.PositiveSmallIntegerField(default=0)
    timeout_ms = models.PositiveIntegerField(
        default=30_000, validators=[MinValueValidator(1)], verbose_name="Test timeout (ms)"
    )
    screenshot = models.CharField(
        max_length=20, choices=Screenshot.choices, default=Screenshot.FAILURE
    )
    video = models.CharField(max_length=20, choices=Recording.choices, default=Recording.OFF)
    trace = models.CharField(max_length=20, choices=Recording.choices, default=Recording.FAILURE)
    project = models.OneToOneField(Project, on_delete=models.CASCADE, related_name="settings")

    CONFIG_FIELDS = ("browser", "headless", "workers", "retries", "timeout_ms", "screenshot", "video", "trace")

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(workers__gte=1), name="proj_workers_at_least_one"),
            models.CheckConstraint(condition=models.Q(timeout_ms__gte=1), name="proj_timeout_at_least_one"),
        ]

    def __str__(self):
        return self.project.name


class ProjectRevision(models.Model):
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="revisions")
    number = models.PositiveIntegerField()
    configuration = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-number"]
        constraints = [
            models.UniqueConstraint(fields=["project", "number"], name="proj_unique_revision"),
        ]

    def __str__(self):
        return f"{self.project.name} (revision {self.number})"
