from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models

from apps.projects.models import Project


class ProjectEvent(models.Model):
    class EventType(models.TextChoices):
        FAST41_ADDED = "permitting_fast41_added", "FAST-41 added"
        PERMIT_POSITIVE = "permitting_milestone_positive", "Permitting milestone"
        PERMIT_DELAY = "permitting_delay_or_litigation", "Permitting delay or litigation"
        FINANCING_COMMITMENT = "financing_commitment", "Financing commitment"
        FINANCING_RISK = "financing_risk", "Financing risk"
        OFFTAKE = "offtake_signed", "Offtake signed"
        STRATEGIC_INVESTOR = "strategic_investor", "Strategic investor"
        OWNERSHIP = "ownership_change", "Ownership change"
        TECHNICAL_REPORT = "technical_report", "Technical report"
        CONSTRUCTION_START = "construction_start", "Construction start"
        CONSTRUCTION_DELAY = "construction_delay", "Construction delay"
        PRODUCTION = "production_start_or_restart", "Production start or restart"
        PROCESSING = "processing_capacity_added", "Processing capacity added"
        INFRASTRUCTURE = "infrastructure_access", "Infrastructure access"
        COMMUNITY_AGREEMENT = "community_or_indigenous_agreement", "Community or Indigenous agreement"
        COMMUNITY_OPPOSITION = "community_or_indigenous_opposition", "Community or Indigenous opposition"

    class Direction(models.TextChoices):
        POSITIVE = "positive", "Positive"
        NEGATIVE = "negative", "Negative"
        MIXED = "mixed", "Mixed"
        NEUTRAL = "neutral", "Neutral"

    class SourceTier(models.TextChoices):
        GOVERNMENT = "government", "Government"
        COMPANY = "company", "Company"
        FILING = "filing", "Filing"
        TECHNICAL_REPORT = "technical_report", "Technical report"
        TRADE_PRESS = "trade_press", "Trade press"
        LOCAL_PRESS = "local_press", "Local press"

    event_id = models.CharField(max_length=80, primary_key=True)
    candidate = models.OneToOneField(
        "ingestion.CandidateEvent",
        on_delete=models.PROTECT,
        related_name="accepted_event",
    )
    project = models.ForeignKey("projects.Project", on_delete=models.PROTECT, related_name="events")
    source = models.ForeignKey("ingestion.Source", on_delete=models.PROTECT, related_name="accepted_events")
    event_date = models.DateField()
    detected_at = models.DateTimeField()
    reviewed_at = models.DateTimeField()
    reviewer = models.CharField(max_length=255)
    event_type = models.CharField(max_length=48, choices=EventType.choices)
    direction = models.CharField(max_length=12, choices=Direction.choices)
    severity = models.PositiveSmallIntegerField(validators=[MinValueValidator(1), MaxValueValidator(5)])
    stage_before = models.CharField(max_length=20, choices=Project.Stage.choices, blank=True)
    stage_after = models.CharField(max_length=20, choices=Project.Stage.choices, blank=True)
    summary = models.TextField()
    why_it_matters = models.TextField()
    source_url = models.URLField(max_length=2048)
    source_tier = models.CharField(max_length=24, choices=SourceTier.choices)
    confidence = models.CharField(max_length=12, choices=Project.Confidence.choices)
    score_updates = models.JSONField(default=dict)
    evidence = models.JSONField(default=dict)
    raw_record = models.JSONField(default=dict)

    class Meta:
        ordering = ["-event_date", "event_id"]
        indexes = [
            models.Index(fields=["project", "-event_date"]),
            models.Index(fields=["event_type", "direction", "-event_date"]),
        ]

    def __str__(self) -> str:
        return self.event_id


class CandidateDecision(models.Model):
    class Decision(models.TextChoices):
        ACCEPTED = "accepted", "Accepted"
        REJECTED = "rejected", "Rejected"

    decision_id = models.CharField(max_length=80, primary_key=True)
    candidate = models.OneToOneField(
        "ingestion.CandidateEvent",
        on_delete=models.PROTECT,
        related_name="decision",
    )
    decision = models.CharField(max_length=12, choices=Decision.choices)
    event = models.OneToOneField(
        ProjectEvent,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="decision",
    )
    reviewed_at = models.DateTimeField()
    reviewer = models.CharField(max_length=255)
    reason = models.TextField()
    evidence_verified = models.BooleanField(default=False)
    raw_record = models.JSONField(default=dict)

    class Meta:
        ordering = ["-reviewed_at", "decision_id"]
        permissions = [("review_candidate", "Can review candidate events")]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(decision="accepted", event__isnull=False)
                    | models.Q(decision="rejected", event__isnull=True)
                ),
                name="candidate_decision_event_consistent",
            )
        ]

    def __str__(self) -> str:
        return self.decision_id


class SnapshotBatch(models.Model):
    """One immutable full-universe state capture produced by analyst review."""

    SCHEMA_VERSION = "critical-minerals-radar.django-snapshot-batch.v1"

    batch_id = models.CharField(max_length=180, primary_key=True)
    snapshot_date = models.DateField(db_index=True)
    trigger_event = models.OneToOneField(
        ProjectEvent,
        on_delete=models.PROTECT,
        related_name="snapshot_batch",
    )
    schema_version = models.CharField(max_length=80, default=SCHEMA_VERSION)
    project_count = models.PositiveIntegerField()
    manifest_sha256 = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-snapshot_date"]

    def __str__(self) -> str:
        return self.batch_id


class ProjectSnapshot(models.Model):
    class Origin(models.TextChoices):
        FILE_IMPORT = "file_import", "Preserved file import"
        ANALYST_REVIEW = "analyst_review", "Analyst review"

    snapshot_id = models.CharField(max_length=180, primary_key=True)
    snapshot_date = models.DateField()
    project = models.ForeignKey("projects.Project", on_delete=models.PROTECT, related_name="snapshots")
    batch = models.ForeignKey(
        SnapshotBatch,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="snapshots",
    )
    origin = models.CharField(max_length=20, choices=Origin.choices, default=Origin.FILE_IMPORT)
    stage = models.CharField(max_length=20, choices=Project.Stage.choices)
    scores = models.JSONField()
    known_bottlenecks = models.JSONField(default=list)
    latest_signal = models.ForeignKey(
        "projects.ProjectSignal",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="latest_in_snapshots",
    )
    latest_event = models.ForeignKey(
        ProjectEvent,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="latest_in_snapshots",
    )
    row_hash = models.CharField(max_length=64)
    source_snapshot_path = models.CharField(max_length=1024)
    source_manifest_sha256 = models.CharField(max_length=64)

    class Meta:
        ordering = ["-snapshot_date", "project_id"]
        constraints = [
            models.UniqueConstraint(
                fields=["snapshot_date", "project"],
                condition=models.Q(origin="file_import"),
                name="file_project_snapshot_unique_date",
            ),
            models.UniqueConstraint(
                fields=["batch", "project"],
                condition=models.Q(batch__isnull=False),
                name="batch_project_snapshot_unique",
            ),
        ]
        indexes = [models.Index(fields=["project", "-snapshot_date"])]

    def __str__(self) -> str:
        return self.snapshot_id
