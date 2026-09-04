from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models

from apps.common.models import AuditModel

SCORE_VALIDATORS = [MinValueValidator(1), MaxValueValidator(5)]


class Project(AuditModel):
    class AssetType(models.TextChoices):
        MINE = "mine", "Mine"
        PROCESSING = "processing", "Processing"
        INTEGRATED = "integrated_mine_processing", "Integrated mine and processing"
        RECYCLING = "recycling", "Recycling"
        INFRASTRUCTURE = "infrastructure", "Infrastructure"

    class Country(models.TextChoices):
        US = "US", "United States"
        CANADA = "Canada", "Canada"
        MEXICO = "Mexico", "Mexico"

    class Stage(models.TextChoices):
        EXPLORATION = "exploration", "Exploration"
        FEASIBILITY = "feasibility", "Feasibility"
        PERMITTING = "permitting", "Permitting"
        FINANCING = "financing", "Financing"
        CONSTRUCTION = "construction", "Construction"
        PRODUCTION = "production", "Production"
        RESTART = "restart", "Restart"
        PAUSED = "paused", "Paused"

    class Confidence(models.TextChoices):
        HIGH = "high", "High"
        MEDIUM = "medium", "Medium"
        LOW = "low", "Low"

    project_id = models.SlugField(max_length=120, primary_key=True)
    project_name = models.CharField(max_length=255)
    operator = models.CharField(max_length=255)
    asset_type = models.CharField(max_length=32, choices=AssetType.choices)
    country = models.CharField(max_length=12, choices=Country.choices)
    region = models.CharField(max_length=120)
    current_stage = models.CharField(max_length=20, choices=Stage.choices)
    stage_confidence = models.CharField(max_length=12, choices=Confidence.choices)
    strategic_importance = models.PositiveSmallIntegerField(validators=SCORE_VALIDATORS)
    project_maturity = models.PositiveSmallIntegerField(validators=SCORE_VALIDATORS)
    momentum = models.PositiveSmallIntegerField(validators=SCORE_VALIDATORS)
    capital_strength = models.PositiveSmallIntegerField(validators=SCORE_VALIDATORS)
    bottleneck_impact = models.PositiveSmallIntegerField(validators=SCORE_VALIDATORS)
    overall_priority = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(100)]
    )
    last_checked_at = models.DateField()

    class Meta:
        ordering = ["-overall_priority", "project_id"]
        indexes = [
            models.Index(fields=["current_stage", "-overall_priority"]),
            models.Index(fields=["country", "region"]),
        ]

    def __str__(self) -> str:
        return f"{self.project_name} ({self.project_id})"


class Material(AuditModel):
    name = models.SlugField(max_length=120, unique=True)

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name


class ProjectMaterial(AuditModel):
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="project_materials")
    material = models.ForeignKey(Material, on_delete=models.PROTECT, related_name="project_materials")
    ordinal = models.PositiveSmallIntegerField()

    class Meta:
        ordering = ["project_id", "ordinal"]
        constraints = [
            models.UniqueConstraint(fields=["project", "ordinal"], name="project_material_unique_ordinal"),
            models.UniqueConstraint(fields=["project", "material"], name="project_material_unique_material"),
        ]

    def __str__(self) -> str:
        return f"{self.project_id}:{self.ordinal}:{self.material.name}"


class ProjectSignal(AuditModel):
    signal_id = models.CharField(max_length=180, primary_key=True)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="signals")
    signal_date = models.DateField()
    summary = models.TextField()
    issue_angle = models.TextField()
    confidence = models.CharField(max_length=12, choices=Project.Confidence.choices)

    class Meta:
        ordering = ["-signal_date", "signal_id"]
        indexes = [models.Index(fields=["project", "-signal_date"])]

    def __str__(self) -> str:
        return self.signal_id


class ProjectWatchTrigger(AuditModel):
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="watch_triggers")
    ordinal = models.PositiveSmallIntegerField()
    trigger = models.CharField(max_length=500)

    class Meta:
        ordering = ["project_id", "ordinal"]
        constraints = [
            models.UniqueConstraint(fields=["project", "ordinal"], name="project_trigger_unique_ordinal"),
            models.UniqueConstraint(fields=["project", "trigger"], name="project_trigger_unique_value"),
        ]

    def __str__(self) -> str:
        return f"{self.project_id}:{self.trigger}"
