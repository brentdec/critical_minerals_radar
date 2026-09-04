from django.db import models


class AuditModel(models.Model):
    """Shared timestamps for mutable canonical and operational records."""

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True
