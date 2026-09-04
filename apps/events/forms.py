from django import forms
from django.utils import timezone

from apps.projects.models import Project

from .models import ProjectEvent


class AcceptCandidateForm(forms.Form):
    event_date = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))
    event_type = forms.ChoiceField(choices=ProjectEvent.EventType.choices)
    direction = forms.ChoiceField(choices=ProjectEvent.Direction.choices)
    severity = forms.TypedChoiceField(
        choices=[(value, f"{value} — {label}") for value, label in (
            (1, "Context only"),
            (2, "Minor de-risking or risk"),
            (3, "Meaningful bottleneck milestone"),
            (4, "Major de-risking or impairment"),
            (5, "Production-probability reset"),
        )],
        coerce=int,
    )
    confidence = forms.ChoiceField(choices=Project.Confidence.choices)
    stage_after = forms.ChoiceField(
        choices=[("", "No stage change"), *Project.Stage.choices],
        required=False,
        label="New project stage",
    )
    summary = forms.CharField(
        min_length=10,
        max_length=1000,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="State the material fact without interpretation.",
    )
    why_it_matters = forms.CharField(
        min_length=10,
        max_length=2000,
        widget=forms.Textarea(attrs={"rows": 4}),
        help_text="Explain the change in production probability, timing, scale, or strategic value.",
    )
    strategic_importance = forms.IntegerField(min_value=1, max_value=5, required=False)
    project_maturity = forms.IntegerField(min_value=1, max_value=5, required=False)
    momentum = forms.IntegerField(min_value=1, max_value=5, required=False)
    capital_strength = forms.IntegerField(min_value=1, max_value=5, required=False)
    bottleneck_impact = forms.IntegerField(min_value=1, max_value=5, required=False)
    confirm_evidence = forms.BooleanField(
        label="I reviewed both archived responses and confirm this is a material project event."
    )

    score_fields = (
        "strategic_importance",
        "project_maturity",
        "momentum",
        "capital_strength",
        "bottleneck_impact",
    )

    def __init__(self, *args, project: Project, **kwargs):
        super().__init__(*args, **kwargs)
        self.project = project
        for field in self.score_fields:
            self.fields[field].initial = getattr(project, field)

    def clean_event_date(self):
        value = self.cleaned_data["event_date"]
        if value > timezone.localdate():
            raise forms.ValidationError("The event date cannot be in the future.")
        return value

    def score_updates(self) -> dict[str, int]:
        return {
            field: value
            for field in self.score_fields
            if (value := self.cleaned_data.get(field)) is not None and value != getattr(self.project, field)
        }


class RejectCandidateForm(forms.Form):
    reason = forms.CharField(
        min_length=10,
        max_length=2000,
        widget=forms.Textarea(attrs={"rows": 4}),
        help_text="Record why this source change is not a material Radar event.",
    )
