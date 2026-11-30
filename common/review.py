from django.conf import settings
from django.db import models, transaction
from django.db.models import Max
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from .models import TimestampedModel


class Revision(TimestampedModel):
    class State(models.TextChoices):
        DRAFT = "draft", "Draft"
        REVIEW = "review", "In review"
        PUBLISHED = "published", "Published"
        REJECTED = "rejected", "Rejected"

    number = models.PositiveIntegerField()
    status = models.CharField(max_length=12, choices=State.choices, default=State.DRAFT)
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    reviewer = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT, related_name="+"
    )
    review_note = models.TextField(blank=True)
    published_at = models.DateTimeField(null=True)

    class Meta:
        abstract = True
        constraints = [
            models.CheckConstraint(
                condition=models.Q(
                    status__in=["draft", "review", "published", "rejected"]
                ),
                name="%(app_label)s_%(class)s_valid_state",
            ),
            models.CheckConstraint(
                condition=~models.Q(status="published")
                | (
                    models.Q(reviewer__isnull=False, published_at__isnull=False)
                    & ~models.Q(reviewer=models.F("author"))
                ),
                name="%(app_label)s_%(class)s_independent_review",
            ),
        ]


@transaction.atomic
def new_revision(parent, model, field, actor, data):
    parent = type(parent).objects.select_for_update().get(pk=parent.pk)
    number = (
        model.objects.filter(**{field: parent}).aggregate(n=Max("number"))["n"] or 0
    ) + 1
    instance = model.objects.create(**{field: parent}, number=number, author=actor, **data)
    from reporting.services import audit
    audit(actor, 'revision.create', instance)
    return instance


@transaction.atomic
def edit_revision(instance, actor, data):
    instance = type(instance).objects.select_for_update().get(pk=instance.pk)
    if instance.status not in (Revision.State.DRAFT, Revision.State.REJECTED):
        raise ValidationError(
            "Only draft or rejected versions can be edited. Create a new version otherwise."
        )
    for field, value in data.items():
        setattr(instance, field, value)
    instance.author = actor
    instance.status = Revision.State.DRAFT
    instance.reviewer = None
    instance.review_note = ""
    if hasattr(instance, "tested_fingerprint"):
        instance.tested_fingerprint = ""
        instance.tested_at = None
    instance.save()
    from reporting.services import audit
    audit(actor, 'revision.edit', instance)
    return instance


@transaction.atomic
def transition(instance, field, actor, operation, note=""):
    # Lock the parent first for consistent publish/rollback lock ordering.
    parent = getattr(instance, field)
    parent = type(parent).objects.select_for_update().get(pk=parent.pk)
    instance = type(instance).objects.select_for_update().get(pk=instance.pk)
    if operation == "submit":
        if instance.status != Revision.State.DRAFT:
            raise ValidationError("Only drafts can be submitted.")
        instance.validate_publication()
        instance.status = Revision.State.REVIEW
    elif operation in ("publish", "reject"):
        if instance.status != Revision.State.REVIEW:
            raise ValidationError("This version is not awaiting review.")
        if instance.author_id == actor.pk:
            raise ValidationError(
                "A different reviewer must approve or reject this version."
            )
        if operation == "publish":
            instance.validate_publication()
            instance.status = Revision.State.PUBLISHED
            instance.published_at = timezone.now()
            parent.active_version = instance
            parent.save(update_fields=["active_version", "updated_at"])
        else:
            if not note.strip():
                raise ValidationError({"note": "A rejection reason is required."})
            instance.status = Revision.State.REJECTED
        instance.reviewer = actor
        instance.review_note = note
    elif operation == "rollback":
        if instance.status != Revision.State.PUBLISHED:
            raise ValidationError("Rollback requires a previously published version.")
        if instance.author_id == actor.pk:
            raise ValidationError("A different reviewer must activate this version.")
        instance.validate_publication()
        parent.active_version = instance
        parent.save(update_fields=["active_version", "updated_at"])
    else:
        raise ValidationError("Unknown review operation.")
    instance.save()
    from reporting.services import audit
    audit(actor, 'revision.' + operation, instance)
    return instance
