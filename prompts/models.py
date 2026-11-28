import hashlib
import json
from string import Template

from django.conf import settings
from django.db import models
from rest_framework.exceptions import ValidationError

from ai_providers.models import Task
from common.models import TimestampedModel
from common.review import Revision


class PromptTemplate(TimestampedModel):
    task = models.CharField(max_length=20, choices=Task.choices, unique=True)
    name = models.CharField(max_length=150)
    is_active = models.BooleanField(default=True)
    active_version = models.ForeignKey(
        "PromptVersion",
        null=True,
        editable=False,
        on_delete=models.PROTECT,
        related_name="+",
    )


class PromptVersion(Revision):
    template = models.ForeignKey(
        PromptTemplate, on_delete=models.CASCADE, related_name="versions"
    )
    instructions = models.TextField()
    variables = models.JSONField(default=list)
    tested_at = models.DateTimeField(null=True, editable=False)
    tested_fingerprint = models.CharField(max_length=64, blank=True, editable=False)
    test_request_id = models.UUIDField(null=True, editable=False)

    class Meta:
        ordering = ["-number"]
        constraints = Revision._meta.constraints + [
            models.UniqueConstraint(
                fields=["template", "number"], name="unique_prompt_version"
            )
        ]

    def fingerprint(self):
        return hashlib.sha256(
            json.dumps([self.instructions, self.variables], sort_keys=True).encode()
        ).hexdigest()

    def render(self, variables):
        if set(variables) != set(self.variables):
            raise ValidationError(
                {"variables": "Provide exactly the declared prompt variables."}
            )
        try:
            return Template(self.instructions).substitute(variables)
        except (KeyError, ValueError):
            raise ValidationError({"instructions": "Invalid prompt variable syntax."})

    def validate_publication(self):
        if not self.tested_at or self.tested_fingerprint != self.fingerprint():
            raise ValidationError(
                "Test this exact prompt version successfully before submitting or publishing."
            )


class PromptTestResult(TimestampedModel):
    """Immutable successful test evidence available to the independent reviewer."""

    version = models.ForeignKey(
        PromptVersion, on_delete=models.CASCADE, related_name="test_results"
    )
    tester = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    request_id = models.UUIDField(unique=True)
    fingerprint = models.CharField(max_length=64)
    variables = models.JSONField()
    question = models.TextField()
    answer = models.TextField()

    class Meta:
        ordering = ["-created_at", "-id"]
