from uuid import uuid4

from django.db import models

from apps.common.models import TimestampedModel


ACTIVE_STATUSES = ("queued", "preparing", "running", "reporting", "cleaning")


class TestRun(TimestampedModel):
    class Status(models.TextChoices):
        QUEUED = "queued", "Queued"
        PREPARING = "preparing", "Preparing"
        RUNNING = "running", "Running"
        REPORTING = "reporting", "Generating report"
        CLEANING = "cleaning", "Cleaning up"
        FINISHED = "finished", "Finished"
        FAILED = "failed", "Infrastructure failure"
        CANCELLED = "cancelled", "Cancelled"

    class Outcome(models.TextChoices):
        UNKNOWN = "", "Pending"
        PASSED = "passed", "Passed"
        FAILED = "failed", "Failed"
        FLAKY = "flaky", "Flaky"
        SKIPPED = "skipped", "Skipped"
        NO_TESTS = "no_tests", "No tests"

    class ReportStatus(models.TextChoices):
        PENDING = "pending", "Pending"
        AVAILABLE = "available", "Available"
        UNAVAILABLE = "unavailable", "Unavailable"

    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    project = models.ForeignKey("projects.Project", related_name="test_runs", on_delete=models.CASCADE)
    project_revision = models.PositiveIntegerField()
    snapshot_id = models.UUIDField()
    retry_of = models.UUIDField(null=True, blank=True)
    configuration = models.JSONField()
    selection = models.JSONField()
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.QUEUED)
    outcome = models.CharField(max_length=10, choices=Outcome.choices, default="", blank=True)
    report_status = models.CharField(max_length=12, choices=ReportStatus.choices, default=ReportStatus.PENDING)
    counts = models.JSONField(default=dict, blank=True)
    detail = models.CharField(max_length=300, blank=True)
    cancel_requested = models.BooleanField(default=False)
    rerun_available = models.BooleanField(default=False)
    lease = models.UUIDField(null=True, editable=False)
    heartbeat_at = models.DateTimeField(null=True)
    finished_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["project"], condition=models.Q(status__in=ACTIVE_STATUSES),
                name="execution_one_active_per_project",
            ),
        ]
        indexes = [models.Index(fields=["status", "created_at"], name="execution_queue_idx")]

    def __str__(self):
        return f"Run {self.pk}"
