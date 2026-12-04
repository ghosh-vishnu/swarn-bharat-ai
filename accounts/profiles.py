from django.db import transaction
from rest_framework.exceptions import ValidationError

from .models import Qualification, StudentProfile, User

ACADEMIC_FIELDS = {
    "degree": "qualification",
    "institution": "institution",
    "field_of_study": "course",
    "department": "department",
}
COMPLETION_FIELDS = {
    "full_name": "Add your full name.",
    "institution": "Add your institution.",
    "qualification": "Add your qualification.",
    "course": "Add your course or field of study.",
    "department": "Add your department.",
    "semester": "Add your semester or academic stage.",
    "academic_history": "Describe your academic history.",
    "career_interests": "Add the career areas you want to explore.",
    "learning_goal": "Describe a concrete learning goal.",
    "preferred_language": "Choose your learning language.",
    "ai_experience": "Choose your AI experience level.",
}


def completeness(user):
    profile = StudentProfile.objects.select_related("user").get(user_id=user.pk)
    missing = [
        key
        for key in COMPLETION_FIELDS
        if not str(
            getattr(profile.user if key == "full_name" else profile, key) or ""
        ).strip()
    ]
    total = len(COMPLETION_FIELDS)
    return {
        "percent": round((total - len(missing)) * 100 / total),
        "completed_fields": total - len(missing),
        "total_fields": total,
        "missing_fields": missing,
        "suggestions": [
            {
                "field": key,
                "message": COMPLETION_FIELDS[key],
                "action_url": "/api/v1/me"
                if key == "full_name"
                else "/api/v1/me/preferences",
            }
            for key in missing
        ],
        "method": "Equal weight for each listed field; this measures profile data completeness, not academic ability.",
    }


def _sync_primary(owner):
    primary = Qualification.objects.filter(owner=owner, is_primary=True).first()
    if primary:
        profile = StudentProfile.objects.select_for_update().get(user=owner)
        for source, destination in ACADEMIC_FIELDS.items():
            setattr(profile, destination, getattr(primary, source))
        profile.save()


@transaction.atomic
def save_qualification(owner, values, instance=None):
    User.objects.select_for_update().get(pk=owner.pk)
    if instance:
        instance = Qualification.objects.select_for_update().get(
            pk=instance.pk, owner=owner
        )
        from .serializers import QualificationSerializer

        checked = QualificationSerializer(instance, data=values, partial=True)
        checked.is_valid(raise_exception=True)
        if instance.is_primary and values.get("is_primary") is False:
            raise ValidationError(
                {
                    "is_primary": "Select another qualification as primary before clearing this one."
                }
            )
    else:
        if Qualification.objects.filter(owner=owner).count() >= 50:
            raise ValidationError("At most 50 qualifications are supported.")
        instance = Qualification(owner=owner)
    primary = (
        values.get("is_primary", instance.is_primary)
        or not Qualification.objects.filter(owner=owner, is_primary=True).exists()
    )
    if primary:
        Qualification.objects.filter(owner=owner, is_primary=True).exclude(
            pk=instance.pk
        ).update(is_primary=False)
    for key, value in values.items():
        setattr(instance, key, value)
    instance.is_primary = primary
    instance.save()
    _sync_primary(owner)
    return instance


@transaction.atomic
def delete_qualification(owner, instance):
    User.objects.select_for_update().get(pk=owner.pk)
    instance = Qualification.objects.select_for_update().get(
        pk=instance.pk, owner=owner
    )
    was_primary = instance.is_primary
    instance.delete()
    if was_primary:
        replacement = Qualification.objects.filter(owner=owner).first()
        if replacement:
            replacement.is_primary = True
            replacement.save(update_fields=["is_primary", "updated_at"])
        else:
            profile = StudentProfile.objects.select_for_update().get(user=owner)
            for field in ACADEMIC_FIELDS.values():
                setattr(profile, field, "")
            profile.onboarding_completed_at = None
            profile.save()
        _sync_primary(owner)
