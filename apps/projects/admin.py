from django.contrib import admin

from .models import Material, Project, ProjectMaterial, ProjectSignal, ProjectWatchTrigger


class ProjectMaterialInline(admin.TabularInline):
    model = ProjectMaterial
    extra = 0


class ProjectWatchTriggerInline(admin.TabularInline):
    model = ProjectWatchTrigger
    extra = 0


@admin.register(Project)
class ProjectAdmin(admin.ModelAdmin):
    list_display = (
        "project_name",
        "operator",
        "country",
        "current_stage",
        "overall_priority",
        "last_checked_at",
    )
    list_filter = ("country", "current_stage", "stage_confidence", "asset_type")
    search_fields = ("project_id", "project_name", "operator", "region")
    inlines = (ProjectMaterialInline, ProjectWatchTriggerInline)


admin.site.register(Material)
admin.site.register(ProjectSignal)
