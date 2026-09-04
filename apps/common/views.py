from django.db import connections
from django.db.utils import OperationalError, ProgrammingError
from django.http import JsonResponse
from django.shortcuts import render

from apps.events.models import ProjectEvent, ProjectSnapshot
from apps.ingestion.models import CandidateEvent, SourceFetch, SourceMonitor
from apps.projects.models import Project


def home(request):
    context = {
        "database_ready": True,
        "project_count": 0,
        "high_priority_count": 0,
        "monitor_count": 0,
        "fetch_count": 0,
        "pending_candidate_count": 0,
        "event_count": 0,
        "latest_snapshot_date": None,
        "latest_fetch_at": None,
        "top_projects": [],
    }
    try:
        context.update(
            {
                "project_count": Project.objects.count(),
                "high_priority_count": Project.objects.filter(overall_priority__gte=80).count(),
                "monitor_count": SourceMonitor.objects.filter(active=True).count(),
                "fetch_count": SourceFetch.objects.count(),
                "pending_candidate_count": CandidateEvent.objects.filter(
                    status=CandidateEvent.Status.PENDING,
                    decision__isnull=True,
                ).count(),
                "event_count": ProjectEvent.objects.count(),
                "latest_snapshot_date": ProjectSnapshot.objects.order_by("-snapshot_date")
                .values_list("snapshot_date", flat=True)
                .first(),
                "latest_fetch_at": SourceFetch.objects.order_by("-fetched_at")
                .values_list("fetched_at", flat=True)
                .first(),
                "top_projects": Project.objects.order_by("-overall_priority", "project_name")[:6],
            }
        )
    except (OperationalError, ProgrammingError):
        context["database_ready"] = False
    return render(request, "common/home.html", context)


def healthz(_request):
    return JsonResponse({"status": "ok", "service": "critical-minerals-radar"})


def readyz(_request):
    try:
        with connections["default"].cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
    except OperationalError:
        return JsonResponse({"status": "not_ready", "database": "unavailable"}, status=503)
    return JsonResponse({"status": "ready", "database": "ok"})
