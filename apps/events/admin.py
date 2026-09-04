from django.contrib import admin

from .models import CandidateDecision, ProjectEvent, ProjectSnapshot


class ImmutableEvidenceAdmin(admin.ModelAdmin):
    def get_readonly_fields(self, request, obj=None):
        return [field.name for field in self.model._meta.fields] if obj else []

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ProjectEvent)
class ProjectEventAdmin(ImmutableEvidenceAdmin):
    list_display = ("event_id", "project", "event_date", "event_type", "direction", "severity")
    list_filter = ("event_type", "direction", "severity", "confidence")
    search_fields = ("event_id", "project__project_id", "summary")


@admin.register(ProjectSnapshot)
class ProjectSnapshotAdmin(ImmutableEvidenceAdmin):
    list_display = ("snapshot_id", "project", "snapshot_date", "stage", "row_hash")
    list_filter = ("snapshot_date", "stage")
    search_fields = ("snapshot_id", "project__project_id", "row_hash")


admin.site.register(CandidateDecision, ImmutableEvidenceAdmin)
