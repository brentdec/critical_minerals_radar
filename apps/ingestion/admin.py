from django.contrib import admin

from .models import CandidateEvent, ImportRun, ProjectSourceLink, Source, SourceFetch, SourceMonitor


@admin.register(Source)
class SourceAdmin(admin.ModelAdmin):
    list_display = ("source_id", "owner", "source_type", "reliability", "url")
    list_filter = ("source_type", "reliability")
    search_fields = ("source_id", "owner", "url")


@admin.register(SourceFetch)
class SourceFetchAdmin(admin.ModelAdmin):
    list_display = ("fetch_id", "source", "project", "fetched_at", "status", "change_kind")
    list_filter = ("status", "change_kind")
    search_fields = ("fetch_id", "source__source_id", "project__project_id")
    readonly_fields = [field.name for field in SourceFetch._meta.fields]


admin.site.register(SourceMonitor)
admin.site.register(ProjectSourceLink)
admin.site.register(CandidateEvent)
admin.site.register(ImportRun)
