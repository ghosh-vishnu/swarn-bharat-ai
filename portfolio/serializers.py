from rest_framework import serializers

from .models import (
    EvidenceVerification,
    LearningPath,
    PassportEvidence,
    PassportShareLink,
    SkillPassport,
)
from .passports import source_valid
from .paths import current_evidence, step_satisfied


class PathInputSerializer(serializers.Serializer):
    request_id = serializers.UUIDField()
    gap_report_id = serializers.UUIDField()


class PathProgressSerializer(serializers.Serializer):
    request_id = serializers.UUIDField()
    revision = serializers.IntegerField(min_value=1)
    step_id = serializers.UUIDField()
    status = serializers.ChoiceField(choices=["planned", "in_progress", "completed"])


class LearningPathSerializer(serializers.ModelSerializer):
    steps = serializers.SerializerMethodField()
    summary = serializers.SerializerMethodField()

    class Meta:
        model = LearningPath
        exclude = ["owner", "payload_hash"]
        read_only_fields = [
            "id",
            "request_id",
            "source_report",
            "snapshot",
            "revision",
            "created_at",
            "updated_at",
        ]

    def state(self, obj):
        if not hasattr(obj, "_computed_steps"):
            evidence = current_evidence(obj)
            thresholds = obj.source_report.policy.level_thresholds
            steps = list(obj.steps.all())
            dependencies = {str(step.skill_id): step.prerequisites for step in steps}
            requirements = {
                str(step.skill_id): step.required_score_percent for step in steps
            }
            obj._computed_steps = [
                {
                    "id": str(step.pk),
                    "skill_id": str(step.skill_id),
                    "title": step.title,
                    "position": step.position,
                    "required_level": step.required_level,
                    "required_score_percent": step.required_score_percent,
                    "prerequisites": step.prerequisites,
                    "resources": step.resources,
                    "status": step.status,
                    "evidence_currently_valid": step_satisfied(
                        step, evidence, thresholds, dependencies, requirements
                    ),
                    "evidence_id": str(step.evidence_id) if step.evidence_id else None,
                }
                for step in steps
            ]
        return obj._computed_steps

    def get_steps(self, obj) -> list[dict]:
        return self.state(obj)

    def get_summary(self, obj) -> dict:
        from skills.reports import role_requirement_signature

        steps = self.state(obj)
        completed = sum(
            row["status"] == "completed" and row["evidence_currently_valid"]
            for row in steps
        )
        return {
            "total_steps": len(steps),
            "completed_steps": completed,
            "progress_percent": round(completed * 100 / len(steps), 2) if steps else 0,
            "policy_currently_approved": obj.source_report.policy.status == "approved",
            "requirements_changed": role_requirement_signature(obj.source_report.role)
            != obj.snapshot["requirements_fingerprint"],
            "method": "evidence_gated_skill_checklist_v1",
            "limitations": [
                "Study checkboxes and course completion do not independently prove skill proficiency.",
                "This is a rule-based learning path, not an AI-generated career guarantee.",
            ],
        }


class PassportSerializer(serializers.ModelSerializer):
    bio = serializers.CharField(max_length=5000, required=False, allow_blank=True)

    class Meta:
        model = SkillPassport
        exclude = ["owner"]
        read_only_fields = ["id", "created_at", "updated_at"]


class PassportEvidenceInputSerializer(serializers.Serializer):
    passport_id = serializers.UUIDField()
    request_id = serializers.UUIDField()
    institution_id = serializers.UUIDField()
    kind = serializers.ChoiceField(
        choices=PassportEvidence._meta.get_field("kind").choices
    )
    source_id = serializers.UUIDField()
    skill_id = serializers.UUIDField(required=False, allow_null=True)
    title = serializers.CharField(max_length=200)


class VerificationInputSerializer(serializers.Serializer):
    request_id = serializers.UUIDField()
    cohort_id = serializers.UUIDField()
    decision = serializers.ChoiceField(choices=["verified", "rejected", "revoked"])
    reason = serializers.CharField(max_length=5000)
    valid_for_days = serializers.IntegerField(min_value=1, max_value=365, default=90)


class VerificationSerializer(serializers.ModelSerializer):
    class Meta:
        model = EvidenceVerification
        exclude = ["payload_hash", "request_id"]
        read_only_fields = [field.name for field in EvidenceVerification._meta.fields]


class PassportEvidenceSerializer(serializers.ModelSerializer):
    source_currently_valid = serializers.SerializerMethodField()
    verifications = VerificationSerializer(many=True, read_only=True)

    class Meta:
        model = PassportEvidence
        exclude = ["payload_hash"]
        read_only_fields = [field.name for field in PassportEvidence._meta.fields]

    def get_source_currently_valid(self, obj) -> bool:
        return source_valid(obj)


class ShareInputSerializer(serializers.Serializer):
    request_id = serializers.UUIDField()
    evidence_ids = serializers.ListField(
        child=serializers.UUIDField(), min_length=1, max_length=100
    )
    expires_in_days = serializers.IntegerField(min_value=1, max_value=30, default=7)
    include_profile = serializers.BooleanField(default=False)


class ShareSerializer(serializers.ModelSerializer):
    class Meta:
        model = PassportShareLink
        fields = [
            "id",
            "passport",
            "include_profile",
            "expires_at",
            "revoked_at",
            "created_at",
        ]
        read_only_fields = fields


class ShareCreatedSerializer(ShareSerializer):
    share_url = serializers.CharField()

    class Meta(ShareSerializer.Meta):
        fields = ShareSerializer.Meta.fields + ["share_url"]
        read_only_fields = fields


class SharedPassportSerializer(serializers.Serializer):
    profile = serializers.DictField(allow_null=True)
    evidence = serializers.ListField(child=serializers.DictField())
    expires_at = serializers.DateTimeField()
    limitations = serializers.ListField(child=serializers.CharField())


class ArtifactSerializer(serializers.Serializer):
    kind = serializers.CharField()
    source = serializers.DictField()
    details = serializers.DictField()
