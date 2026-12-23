from io import BytesIO
from pathlib import Path

from django.contrib import messages
from django.contrib.auth.decorators import login_required, permission_required
from django.http import FileResponse, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from apps.ingestion.models import CandidateEvent
from critical_minerals_radar.monitoring import STIBNITE_DOJ_SOURCE_ID

from .forms import AcceptCandidateForm, RejectCandidateForm
from .models import CandidateDecision
from .services.review import (
    EvidenceIntegrityError,
    ReviewWorkflowError,
    accept_candidate_review,
    compare_candidate_evidence,
    evidence_archive_document,
    reject_candidate_review,
)

REVIEW_PERMISSION = "events.review_candidate"


def _reviewer_name(user) -> str:
    return user.get_full_name().strip() or user.email.strip() or user.get_username()


def _candidate_queryset():
    return CandidateEvent.objects.select_related(
        "project",
        "source",
        "previous_fetch",
        "current_fetch",
    )


@login_required
@permission_required(REVIEW_PERMISSION, raise_exception=True)
@require_GET
def review_queue(request):
    pending = _candidate_queryset().filter(decision__isnull=True).order_by("-detected_at")
    decisions = CandidateDecision.objects.select_related("candidate__project", "event").order_by(
        "-reviewed_at"
    )[:20]
    return render(
        request,
        "events/review_queue.html",
        {
            "pending_candidates": pending,
            "pending_count": pending.count(),
            "recent_decisions": decisions,
            "accepted_count": CandidateDecision.objects.filter(
                decision=CandidateDecision.Decision.ACCEPTED
            ).count(),
            "rejected_count": CandidateDecision.objects.filter(
                decision=CandidateDecision.Decision.REJECTED
            ).count(),
        },
    )


@login_required
@permission_required(REVIEW_PERMISSION, raise_exception=True)
@require_GET
def candidate_detail(request, candidate_id: str):
    candidate = get_object_or_404(_candidate_queryset(), candidate_id=candidate_id)
    return _render_candidate(request, candidate)


@login_required
@permission_required(REVIEW_PERMISSION, raise_exception=True)
@require_POST
def accept_candidate(request, candidate_id: str):
    candidate = get_object_or_404(_candidate_queryset(), candidate_id=candidate_id)
    form = AcceptCandidateForm(request.POST, project=candidate.project)
    response_status = 400
    if form.is_valid():
        try:
            event = accept_candidate_review(
                candidate_id=candidate.candidate_id,
                reviewer=_reviewer_name(request.user),
                event_date=form.cleaned_data["event_date"],
                event_type=form.cleaned_data["event_type"],
                direction=form.cleaned_data["direction"],
                severity=form.cleaned_data["severity"],
                summary=form.cleaned_data["summary"],
                why_it_matters=form.cleaned_data["why_it_matters"],
                confidence=form.cleaned_data["confidence"],
                stage_after=form.cleaned_data["stage_after"],
                score_updates=form.score_updates(),
            )
        except ReviewWorkflowError as exc:
            form.add_error(None, str(exc))
            response_status = 409
        else:
            messages.success(
                request,
                f"Accepted {candidate.candidate_id} as {event.get_event_type_display()} and captured a new snapshot.",
            )
            return redirect("events:candidate_detail", candidate_id=candidate.candidate_id)
    return _render_candidate(
        request,
        candidate,
        accept_form=form,
        reject_form=RejectCandidateForm(),
        status=response_status,
    )


@login_required
@permission_required(REVIEW_PERMISSION, raise_exception=True)
@require_POST
def reject_candidate(request, candidate_id: str):
    candidate = get_object_or_404(_candidate_queryset(), candidate_id=candidate_id)
    form = RejectCandidateForm(request.POST)
    response_status = 400
    if form.is_valid():
        try:
            reject_candidate_review(
                candidate_id=candidate.candidate_id,
                reviewer=_reviewer_name(request.user),
                reason=form.cleaned_data["reason"],
            )
        except ReviewWorkflowError as exc:
            form.add_error(None, str(exc))
            response_status = 409
        else:
            messages.success(request, f"Rejected {candidate.candidate_id}; the decision remains auditable.")
            return redirect("events:candidate_detail", candidate_id=candidate.candidate_id)
    return _render_candidate(
        request,
        candidate,
        accept_form=_initial_accept_form(candidate),
        reject_form=form,
        status=response_status,
    )


@login_required
@permission_required(REVIEW_PERMISSION, raise_exception=True)
@require_GET
def download_evidence(request, candidate_id: str, version: str):
    candidate = get_object_or_404(_candidate_queryset(), candidate_id=candidate_id)
    try:
        document = evidence_archive_document(candidate, version)
    except EvidenceIntegrityError as exc:
        return HttpResponse(str(exc), status=409, content_type="text/plain")
    fetch, path = document.fetch, document.path
    suffix = Path(path).suffix or ".bin"
    stream = BytesIO(document.body) if fetch.source_id == STIBNITE_DOJ_SOURCE_ID else path.open("rb")
    response = FileResponse(
        stream,
        as_attachment=True,
        filename=f"{candidate.candidate_id}-{version}-{fetch.fetch_id}{suffix}",
        content_type="application/octet-stream",
    )
    response["X-Content-Type-Options"] = "nosniff"
    return response


def _initial_accept_form(candidate: CandidateEvent) -> AcceptCandidateForm:
    detected_date = timezone.localdate(candidate.detected_at)
    return AcceptCandidateForm(
        project=candidate.project,
        initial={
            "event_date": min(detected_date, timezone.localdate()),
            "direction": "neutral",
            "severity": 3,
            "confidence": candidate.project.stage_confidence,
        },
    )


def _render_candidate(
    request,
    candidate: CandidateEvent,
    *,
    accept_form: AcceptCandidateForm | None = None,
    reject_form: RejectCandidateForm | None = None,
    status: int = 200,
):
    decision = CandidateDecision.objects.filter(candidate=candidate).select_related("event").first()
    comparison = None
    evidence_error = ""
    try:
        comparison = compare_candidate_evidence(candidate)
    except EvidenceIntegrityError as exc:
        evidence_error = str(exc)
    if decision is not None:
        accept_form = None
        reject_form = None
    else:
        accept_form = accept_form or _initial_accept_form(candidate)
        reject_form = reject_form or RejectCandidateForm()
    return render(
        request,
        "events/candidate_detail.html",
        {
            "candidate": candidate,
            "decision": decision,
            "comparison": comparison,
            "evidence_error": evidence_error,
            "accept_form": accept_form,
            "reject_form": reject_form,
            "queue_url": reverse("events:review_queue"),
        },
        status=status,
    )
