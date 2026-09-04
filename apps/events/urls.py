from django.urls import path

from . import views

app_name = "events"

urlpatterns = [
    path("", views.review_queue, name="review_queue"),
    path("<str:candidate_id>/", views.candidate_detail, name="candidate_detail"),
    path("<str:candidate_id>/accept/", views.accept_candidate, name="accept_candidate"),
    path("<str:candidate_id>/reject/", views.reject_candidate, name="reject_candidate"),
    path(
        "<str:candidate_id>/evidence/<str:version>/",
        views.download_evidence,
        name="download_evidence",
    ),
]
