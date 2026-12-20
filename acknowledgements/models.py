from django.conf import settings
from django.db import models


class Acknowledgement(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    category = models.CharField(max_length=24)
    object_id = models.PositiveBigIntegerField()
    version = models.DateTimeField()
    priority = models.CharField(max_length=16)
    acknowledged_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "category", "object_id", "version"],
                name="unique_notice_acknowledgement",
            )
        ]
        ordering = ["-acknowledged_at"]
