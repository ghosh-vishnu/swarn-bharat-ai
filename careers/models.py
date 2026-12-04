from django.conf import settings
from django.db import models

from common.models import TimestampedModel


class CatalogueItem(TimestampedModel):
    name = models.CharField(max_length=200, unique=True)
    description = models.TextField(blank=True)
    is_active = models.BooleanField(default=False, db_index=True)

    class Meta:
        abstract = True
        ordering = ["name", "id"]


class CareerCategory(CatalogueItem):
    pass


class Industry(CatalogueItem):
    requirements = models.TextField(blank=True)


class IndustrySkill(CatalogueItem):
    class Dimension(models.TextChoices):
        TECHNICAL = 'technical', 'Technical'
        APTITUDE = 'aptitude', 'Aptitude'
        COMMUNICATION = 'communication', 'Communication'
        REASONING = 'reasoning', 'Logical reasoning'
        DOMAIN = 'domain', 'Domain'
        SUBJECT = 'subject', 'Subject'

    dimension = models.CharField(max_length=20, choices=Dimension.choices, default=Dimension.TECHNICAL, db_index=True)
    category = models.CharField(max_length=100, blank=True)
    kind = models.CharField(
        max_length=20,
        choices=[("skill", "Skill"), ("technology", "Technology"), ("tool", "Tool")],
        default="skill",
    )


class CareerRole(CatalogueItem):
    category = models.ForeignKey(
        CareerCategory, on_delete=models.PROTECT, related_name="roles"
    )
    industry = models.ForeignKey(
        Industry, on_delete=models.PROTECT, related_name="roles"
    )
    education_requirements = models.TextField(blank=True)
    responsibilities = models.TextField(blank=True)
    emerging = models.BooleanField(default=False)


class RoleSkillMapping(TimestampedModel):
    role = models.ForeignKey(
        CareerRole, on_delete=models.PROTECT, related_name="skill_mappings"
    )
    skill = models.ForeignKey(
        IndustrySkill, on_delete=models.PROTECT, related_name="role_mappings"
    )
    required_level = models.CharField(
        max_length=20,
        choices=[
            ("beginner", "Beginner"),
            ("intermediate", "Intermediate"),
            ("advanced", "Advanced"),
        ],
    )
    importance = models.PositiveSmallIntegerField(default=1)
    requirement = models.TextField(blank=True)

    class Meta:
        ordering = ["-importance", "id"]
        constraints = [
            models.UniqueConstraint(fields=["role", "skill"], name="unique_role_skill"),
            models.CheckConstraint(
                condition=models.Q(importance__gte=1, importance__lte=5),
                name="role_skill_importance_range",
            ),
        ]


class IndustryTrend(TimestampedModel):
    industry = models.ForeignKey(
        Industry, on_delete=models.PROTECT, related_name="trends"
    )
    role = models.ForeignKey(
        CareerRole, null=True, blank=True, on_delete=models.PROTECT
    )
    skill = models.ForeignKey(
        IndustrySkill, null=True, blank=True, on_delete=models.PROTECT
    )
    title = models.CharField(max_length=200)
    summary = models.TextField()
    source_url = models.URLField(max_length=1000)
    source_name = models.CharField(max_length=200)
    observed_on = models.DateField()
    expires_on = models.DateField()
    region = models.CharField(max_length=100)
    direction = models.CharField(
        max_length=12,
        choices=[
            ("rising", "Rising"),
            ("stable", "Stable"),
            ("declining", "Declining"),
        ],
    )
    is_active = models.BooleanField(default=False)

    class Meta:
        ordering = ["-observed_on", "id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(expires_on__gte=models.F("observed_on")),
                name="industry_trend_dates",
            )
        ]


class CareerInterest(TimestampedModel):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    role = models.ForeignKey(CareerRole, on_delete=models.PROTECT)

    class Meta:
        ordering = ["-created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["owner", "role"], name="unique_student_career_interest"
            )
        ]
