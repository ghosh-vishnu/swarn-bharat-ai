from rest_framework import serializers

from careers.models import IndustrySkill

from .models import (
    CareerSimulation,
    ReadinessPolicy,
    ReadinessProfile,
    ReadinessScore,
    SkillAssessment,
    SkillAttempt,
    SkillEvidence,
    SkillGapReport,
    SkillQuestion,
    SkillRelationship,
)


class RelationshipInputSerializer(serializers.Serializer):
    related_skill = serializers.PrimaryKeyRelatedField(
        queryset=IndustrySkill.objects.filter(is_active=True)
    )
    kind = serializers.ChoiceField(
        choices=SkillRelationship._meta.get_field("kind").choices
    )


class RelationshipSerializer(serializers.ModelSerializer):
    class Meta:
        model = SkillRelationship
        fields = ["id", "skill", "related_skill", "kind", "created_at"]
        read_only_fields = fields


class SkillMappingInputSerializer(serializers.Serializer):
    skill = serializers.PrimaryKeyRelatedField(
        queryset=IndustrySkill.objects.filter(is_active=True)
    )
    target_type = serializers.ChoiceField(
        choices=["subject", "topic", "course", "role"]
    )
    target_id = serializers.UUIDField()
    required_level = serializers.ChoiceField(
        choices=["beginner", "intermediate", "advanced"], default="beginner"
    )
    importance = serializers.IntegerField(min_value=1, max_value=5, default=1)


class SkillMappingProjectionSerializer(serializers.Serializer):
    id = serializers.UUIDField(read_only=True)
    skill = serializers.UUIDField(read_only=True)
    target_type = serializers.CharField(read_only=True)
    target_id = serializers.UUIDField(read_only=True)
    required_level = serializers.CharField(read_only=True)
    importance = serializers.IntegerField(read_only=True)
    created_at = serializers.DateTimeField(read_only=True)
    updated_at = serializers.DateTimeField(read_only=True)


class SkillAssessmentSerializer(serializers.ModelSerializer):
    description = serializers.CharField(
        max_length=20000, allow_blank=True, required=False
    )
    duration_seconds = serializers.IntegerField(
        min_value=60, max_value=14400, default=1800
    )
    max_attempts = serializers.IntegerField(min_value=1, max_value=10, default=3)
    retry_after_seconds = serializers.IntegerField(
        min_value=0, max_value=2592000, default=3600
    )
    expected_updated_at = serializers.DateTimeField(required=False, write_only=True)

    class Meta:
        model = SkillAssessment
        fields = "__all__"
        read_only_fields = [
            "id",
            "author",
            "reviewer",
            "status",
            "published_at",
            "revoked",
            "revocation_reason",
            "created_at",
            "updated_at",
        ]


class SkillQuestionSerializer(serializers.ModelSerializer):
    prompt = serializers.CharField(max_length=12000)
    explanation = serializers.CharField(max_length=12000)
    options = serializers.ListField(
        child=serializers.CharField(max_length=3000), min_length=2, max_length=8
    )
    answer_index = serializers.IntegerField(min_value=0, max_value=7)
    weight = serializers.IntegerField(min_value=1, max_value=100, default=1)
    position = serializers.IntegerField(min_value=0, max_value=99, default=0)

    class Meta:
        model = SkillQuestion
        fields = "__all__"
        read_only_fields = ["id", "created_at", "updated_at"]

    def validate(self, attrs):
        value = lambda key: attrs.get(key, getattr(self.instance, key, None))
        if value("answer_index") >= len(value("options")) or len(
            set(value("options"))
        ) != len(value("options")):
            raise serializers.ValidationError(
                "Options must be distinct and answer_index must reference an option."
            )
        if (
            not value("skill").is_active
            or value("skill").dimension != value("assessment").dimension
        ):
            raise serializers.ValidationError(
                {"skill": "Select an active skill matching the assessment dimension."}
            )
        return attrs


class SkillAttemptStartSerializer(serializers.Serializer):
    request_id = serializers.UUIDField()
    domain_id = serializers.UUIDField(required=False, allow_null=True)


class SkillAnswerInputSerializer(serializers.Serializer):
    question_id = serializers.UUIDField()
    answer = serializers.IntegerField(min_value=0, max_value=7, allow_null=True)


class SkillAttemptSaveSerializer(serializers.Serializer):
    revision = serializers.IntegerField(min_value=1)
    answers = serializers.ListField(
        child=SkillAnswerInputSerializer(), max_length=100, required=False, default=list
    )


class SkillAttemptSerializer(serializers.ModelSerializer):
    assessment_title = serializers.CharField(source="assessment.title", read_only=True)
    questions = serializers.SerializerMethodField()
    result = serializers.SerializerMethodField()
    server_time = serializers.SerializerMethodField()

    class Meta:
        model = SkillAttempt
        fields = [
            "id",
            "assessment",
            "assessment_title",
            "billing_subject",
            "request_id",
            "questions",
            "answers",
            "revision",
            "state",
            "deadline",
            "submitted_at",
            "result",
            "server_time",
            "created_at",
        ]
        read_only_fields = fields

    def get_questions(self, obj) -> list[dict]:
        return [
            {
                key: value
                for key, value in question.items()
                if key not in ["answer_index", "explanation"]
            }
            for question in obj.questions
        ]

    def get_result(self, obj) -> dict:
        return obj.result if obj.state == "submitted" else {}

    def get_server_time(self, obj) -> str:
        from django.utils import timezone

        return timezone.now().isoformat()


class SkillEvidenceSerializer(serializers.ModelSerializer):
    revoked = serializers.BooleanField(
        source="attempt.assessment.revoked", read_only=True
    )
    assurance = serializers.SerializerMethodField()

    class Meta:
        model = SkillEvidence
        fields = [
            "id",
            "attempt",
            "skill",
            "dimension",
            "score_percent",
            "question_count",
            "earned_at",
            "revoked",
            "assurance",
        ]
        read_only_fields = fields

    def get_assurance(self, obj) -> str:
        return "objective_auto_scored_unproctored"


class ReadinessPolicySerializer(serializers.ModelSerializer):
    scoring_rules = serializers.SerializerMethodField()

    def get_scoring_rules(self, obj) -> dict:
        return {
            "method": obj.scoring_method,
            "skill_formula": "min(100, measured_score / required_level_threshold * 100)",
            "dimension_formula": "Role-importance-weighted mean of skill achievement.",
            "overall_formula": "Approved dimension weights, renormalized over dimensions required by the target role.",
            "missing_evidence": "Unknown; contributes zero to the conservative score and is reported separately from measured deficiencies.",
            "evidence_selection": "Latest qualifying objective skill-assessment evidence, not historical maximum.",
            "evidence_exclusions": [
                "Revoked assessments",
                "Expired evidence",
                "Insufficient question coverage",
                "Author/reviewer self-assessment",
                "Unreviewed assessments",
                "Academic quiz scores, chat activity, self-ratings and course completion",
            ],
            "assurance": "Unproctored assessment evidence; not certified proficiency, statistical confidence or a placement probability.",
        }

    minimum_items_per_skill = serializers.IntegerField(
        min_value=1, max_value=100, default=5
    )
    evidence_max_age_days = serializers.IntegerField(
        min_value=1, max_value=730, default=90
    )
    version = serializers.IntegerField(min_value=1)
    expected_updated_at = serializers.DateTimeField(required=False, write_only=True)

    class Meta:
        model = ReadinessPolicy
        fields = "__all__"
        read_only_fields = [
            "id",
            "author",
            "approver",
            "status",
            "approved_at",
            "scoring_method",
            "created_at",
            "updated_at",
        ]

    def validate(self, attrs):
        weights = attrs.get(
            "dimension_weights", getattr(self.instance, "dimension_weights", {})
        )
        thresholds = attrs.get(
            "level_thresholds", getattr(self.instance, "level_thresholds", {})
        )
        if (
            not isinstance(weights, dict)
            or not weights
            or set(weights) - set(IndustrySkill.Dimension.values)
            or any(
                type(value) is not int or not 1 <= value <= 100
                for value in weights.values()
            )
            or sum(weights.values()) != 100
        ):
            raise serializers.ValidationError(
                {
                    "dimension_weights": "Use known dimensions, positive integer weights totaling 100."
                }
            )
        if (
            not isinstance(thresholds, dict)
            or set(thresholds) != {"beginner", "intermediate", "advanced"}
            or any(type(value) is not int for value in thresholds.values())
            or not 0
            < thresholds["beginner"]
            < thresholds["intermediate"]
            < thresholds["advanced"]
            <= 100
        ):
            raise serializers.ValidationError(
                {
                    "level_thresholds": "Require 0 < beginner < intermediate < advanced <= 100."
                }
            )
        return attrs


class ApprovalSerializer(serializers.Serializer):
    expected_updated_at = serializers.DateTimeField()


class RevocationSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=1000)


class RoleReportInputSerializer(serializers.Serializer):
    request_id = serializers.UUIDField()
    role_id = serializers.UUIDField()
    policy_id = serializers.UUIDField()


class ReadinessProfileSerializer(serializers.ModelSerializer):
    class Meta:
        model = ReadinessProfile
        fields = ["id", "role", "created_at"]
        read_only_fields = ["id", "created_at"]


class ReadinessScoreInputSerializer(serializers.Serializer):
    request_id = serializers.UUIDField()
    profile_id = serializers.UUIDField()
    policy_id = serializers.UUIDField()


class ReportSerializer(serializers.ModelSerializer):
    evidence_status = serializers.SerializerMethodField()

    def get_evidence_status(self, obj) -> dict:
        from datetime import timedelta

        from django.utils import timezone

        evidence = list(obj.evidence.all())
        cutoff = timezone.now() - timedelta(
            days=obj.report["policy"]["evidence_max_age_days"]
        )
        from careers.models import CareerRole

        from .reports import role_requirement_signature

        role = CareerRole.objects.select_related("category", "industry").get(
            pk=obj.report["role"]["id"]
        )
        return {
            "as_of_snapshot": obj.report["generated_at"],
            "revoked_ids": [
                str(row.pk) for row in evidence if row.attempt.assessment.revoked
            ],
            "expired_ids": [str(row.pk) for row in evidence if row.earned_at < cutoff],
            "policy_currently_approved": obj.policy.status == "approved",
            "requirements_changed": role_requirement_signature(role)
            != obj.report["requirements_fingerprint"],
        }

    class Meta:
        exclude = ["owner", "payload_hash", "evidence"]
        read_only_fields = [
            "id",
            "request_id",
            "policy",
            "report",
            "created_at",
            "updated_at",
        ]


class SkillGapReportSerializer(ReportSerializer):
    class Meta(ReportSerializer.Meta):
        model = SkillGapReport


class ReadinessScoreSerializer(ReportSerializer):
    class Meta(ReportSerializer.Meta):
        model = ReadinessScore


class CareerSimulationSerializer(ReportSerializer):
    class Meta(ReportSerializer.Meta):
        model = CareerSimulation


class AlternativesSerializer(serializers.Serializer):
    method = serializers.CharField()
    alternatives = serializers.ListField(child=serializers.DictField())
    limitations = serializers.ListField(child=serializers.CharField())
