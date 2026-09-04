import uuid

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models

from apps.common.models import AuditModel


class Source(AuditModel):
    class SourceType(models.TextChoices):
        FEDERAL_DASHBOARD = "federal_dashboard", "Federal dashboard"
        AGENCY_PAGE = "agency_page", "Agency page"
        COMPANY_PROJECT_PAGE = "company_project_page", "Company project page"
        COMPANY_NEWSROOM = "company_newsroom", "Company newsroom"
        FILING_FEED = "filing_feed", "Filing feed"
        TECHNICAL_REPORT = "technical_report", "Technical report"
        PERMIT_PAGE = "permit_page", "Permit page"
        LOCAL_NEWS = "local_news", "Local news"

    source_id = models.CharField(max_length=80, primary_key=True)
    url = models.URLField(max_length=2048, unique=True)
    source_type = models.CharField(max_length=32, choices=SourceType.choices, blank=True)
    owner = models.CharField(max_length=255, blank=True)
    reliability = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(5)],
    )

    class Meta:
        ordering = ["source_id"]

    def __str__(self) -> str:
        return f"{self.source_id}: {self.url}"


class SourceMonitor(AuditModel):
    class Cadence(models.TextChoices):
        DAILY = "daily", "Daily"
        WEEKLY = "weekly", "Weekly"
        MONTHLY = "monthly", "Monthly"
        EVENT_DRIVEN = "event_driven", "Event driven"

    class ParserStrategy(models.TextChoices):
        HTML = "html", "HTML"
        RSS = "rss", "RSS"
        PDF = "pdf", "PDF"
        SEC = "sec", "SEC"
        SEDAR = "sedar", "SEDAR+"
        MANUAL_REVIEW = "manual_review", "Manual review"

    source = models.OneToOneField(Source, on_delete=models.CASCADE, primary_key=True, related_name="monitor")
    project = models.ForeignKey("projects.Project", on_delete=models.CASCADE, related_name="source_monitors")
    refresh_cadence = models.CharField(max_length=20, choices=Cadence.choices)
    parser_strategy = models.CharField(max_length=20, choices=ParserStrategy.choices)
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["project_id", "source_id"]

    def __str__(self) -> str:
        return f"{self.project_id}:{self.source_id}"


class ProjectSourceLink(AuditModel):
    class Role(models.TextChoices):
        PRIMARY = "primary", "Primary"
        SECONDARY = "secondary", "Secondary"

    project = models.ForeignKey("projects.Project", on_delete=models.CASCADE, related_name="source_links")
    signal = models.ForeignKey("projects.ProjectSignal", on_delete=models.CASCADE, related_name="source_links")
    source = models.ForeignKey(Source, on_delete=models.PROTECT, related_name="project_links")
    source_role = models.CharField(max_length=12, choices=Role.choices)

    class Meta:
        ordering = ["project_id", "signal_id", "source_role"]
        constraints = [
            models.UniqueConstraint(fields=["signal", "source_role"], name="signal_source_unique_role")
        ]

    def __str__(self) -> str:
        return f"{self.signal_id}:{self.source_role}"


class ImportRun(models.Model):
    class Status(models.TextChoices):
        RUNNING = "running", "Running"
        SUCCEEDED = "succeeded", "Succeeded"
        FAILED = "failed", "Failed"

    run_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    source_manifest_sha256 = models.CharField(max_length=64)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.RUNNING)
    started_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    counts = models.JSONField(default=dict)
    error = models.TextField(blank=True)

    class Meta:
        ordering = ["-started_at"]
        indexes = [models.Index(fields=["source_manifest_sha256", "-started_at"])]


class SourceFetch(models.Model):
    class Status(models.TextChoices):
        SUCCESS = "success", "Success"
        ERROR = "error", "Error"

    class ChangeKind(models.TextChoices):
        BASELINE = "baseline", "Baseline"
        UNCHANGED = "unchanged", "Unchanged"
        CHANGED = "changed", "Changed"

    fetch_id = models.CharField(max_length=80, primary_key=True)
    source = models.ForeignKey(Source, on_delete=models.PROTECT, related_name="fetches")
    project = models.ForeignKey("projects.Project", on_delete=models.PROTECT, related_name="source_fetches")
    fetched_at = models.DateTimeField()
    status = models.CharField(max_length=12, choices=Status.choices)
    requested_url = models.URLField(max_length=2048)
    final_url = models.URLField(max_length=2048)
    http_status = models.PositiveSmallIntegerField(null=True, blank=True)
    content_type = models.CharField(max_length=255, blank=True)
    content_length = models.PositiveIntegerField(default=0)
    content_sha256 = models.CharField(max_length=64)
    semantic_sha256 = models.CharField(max_length=64)
    semantic_character_count = models.PositiveIntegerField(default=0)
    etag = models.CharField(max_length=500, blank=True)
    last_modified = models.CharField(max_length=255, blank=True)
    archive_path = models.CharField(max_length=1024)
    previous_fetch = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="next_fetches",
    )
    previous_semantic_sha256 = models.CharField(max_length=64, blank=True)
    exact_content_changed = models.BooleanField(default=False)
    change_kind = models.CharField(max_length=12, choices=ChangeKind.choices)
    raw_record = models.JSONField(default=dict)

    class Meta:
        ordering = ["fetched_at", "fetch_id"]
        indexes = [
            models.Index(fields=["source", "-fetched_at"]),
            models.Index(fields=["project", "change_kind", "-fetched_at"]),
        ]

    def __str__(self) -> str:
        return self.fetch_id


class CandidateEvent(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending_analyst_review", "Pending analyst review"

    candidate_id = models.CharField(max_length=80, primary_key=True)
    project = models.ForeignKey("projects.Project", on_delete=models.PROTECT, related_name="candidate_events")
    source = models.ForeignKey(Source, on_delete=models.PROTECT, related_name="candidate_events")
    detected_at = models.DateTimeField()
    status = models.CharField(max_length=32, choices=Status.choices, default=Status.PENDING)
    change_summary = models.TextField()
    previous_fetch = models.ForeignKey(
        SourceFetch,
        on_delete=models.PROTECT,
        related_name="candidate_previous_evidence",
    )
    current_fetch = models.OneToOneField(
        SourceFetch,
        on_delete=models.PROTECT,
        related_name="candidate_current_evidence",
    )
    source_record = models.JSONField(default=dict)
    evidence = models.JSONField(default=dict)
    raw_record = models.JSONField(default=dict)

    class Meta:
        ordering = ["-detected_at", "candidate_id"]
        indexes = [models.Index(fields=["status", "-detected_at"])]

    def __str__(self) -> str:
        return self.candidate_id
