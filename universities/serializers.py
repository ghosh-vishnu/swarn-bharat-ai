from rest_framework import serializers

from .models import (
    Cohort,
    CohortMembership,
    Department,
    FacultyFeedback,
    Institution,
    InstitutionMembership,
    Program,
    Term,
)


class InstitutionSerializer(serializers.ModelSerializer):
    description = serializers.CharField(
        max_length=10000, required=False, allow_blank=True
    )

    class Meta:
        model = Institution
        fields = "__all__"
        read_only_fields = [
            "id",
            "status",
            "requested_by",
            "approved_by",
            "created_at",
            "updated_at",
        ]


class InstitutionStatusSerializer(serializers.Serializer):
    active = serializers.BooleanField()


class TenantRecordSerializer(serializers.ModelSerializer):
    expected_updated_at = serializers.DateTimeField(required=False, write_only=True)

    class Meta:
        fields = "__all__"
        read_only_fields = ["id", "institution", "created_at", "updated_at"]

    def validate(self, attrs):
        institution_id = self.context["view"].kwargs["institution_pk"]
        for name in ["department", "program", "term"]:
            row = attrs.get(name, getattr(self.instance, name, None))
            if row and (
                str(row.institution_id) != str(institution_id) or not row.is_active
            ):
                raise serializers.ValidationError(
                    {name: "Select an active record in this institution."}
                )
        if isinstance(self.instance, (Program, Cohort)):
            for name in ["department", "program", "term"]:
                if (
                    name in attrs
                    and getattr(self.instance, name + "_id", None) != attrs[name].pk
                ):
                    raise serializers.ValidationError(
                        {
                            name: "Create another record instead of moving an existing academic structure."
                        }
                    )
        if (
            self.Meta.model is Program
            and "subjects" in attrs
            and (
                len(attrs["subjects"]) > 100
                or any(not row.is_active for row in attrs["subjects"])
            )
        ):
            raise serializers.ValidationError(
                {"subjects": "Select at most 100 active subjects."}
            )
        if self.Meta.model is Term:
            start = attrs.get("starts_on", getattr(self.instance, "starts_on", None))
            end = attrs.get("ends_on", getattr(self.instance, "ends_on", None))
            if start and end and end < start:
                raise serializers.ValidationError(
                    {"ends_on": "End date must not precede start date."}
                )
        if self.Meta.model is Cohort:
            role = attrs.get("target_role", getattr(self.instance, "target_role", None))
            policy = attrs.get(
                "readiness_policy", getattr(self.instance, "readiness_policy", None)
            )
            from careers.views import visible_roles

            if (
                bool(role) != bool(policy)
                or (role and not visible_roles().filter(pk=role.pk).exists())
                or (policy and policy.status != "approved")
            ):
                raise serializers.ValidationError(
                    "Configure an active target role and approved readiness policy together."
                )
        return attrs

    def get_fields(self):
        fields = super().get_fields()
        view = self.context.get("view")
        institution_id = view.kwargs.get("institution_pk") if view else None
        if institution_id:
            for name in ["department", "program", "term"]:
                if name in fields:
                    fields[name].queryset = fields[name].queryset.filter(
                        institution_id=institution_id, is_active=True
                    )
        return fields

    def create(self, validated_data):
        validated_data.pop("expected_updated_at", None)
        return super().create(validated_data)

    def update(self, instance, validated_data):
        validated_data.pop("expected_updated_at", None)
        return super().update(instance, validated_data)


class DepartmentSerializer(TenantRecordSerializer):
    class Meta(TenantRecordSerializer.Meta):
        model = Department


class ProgramSerializer(TenantRecordSerializer):
    class Meta(TenantRecordSerializer.Meta):
        model = Program


class TermSerializer(TenantRecordSerializer):
    class Meta(TenantRecordSerializer.Meta):
        model = Term


class CohortSerializer(TenantRecordSerializer):
    class Meta(TenantRecordSerializer.Meta):
        model = Cohort


class MembershipInputSerializer(serializers.Serializer):
    institution_id = serializers.UUIDField()
    user_id = serializers.UUIDField()
    role = serializers.ChoiceField(
        choices=InstitutionMembership._meta.get_field("role").choices
    )


class MembershipSerializer(serializers.ModelSerializer):
    class Meta:
        model = InstitutionMembership
        fields = "__all__"
        read_only_fields = [field.name for field in InstitutionMembership._meta.fields]


class MembershipConsentSerializer(serializers.Serializer):
    share_learning_data = serializers.BooleanField()
    share_readiness_data = serializers.BooleanField()


class CohortMembershipInputSerializer(serializers.Serializer):
    cohort_id = serializers.UUIDField()
    membership_id = serializers.UUIDField()
    is_active = serializers.BooleanField(default=True)


class CohortMembershipSerializer(serializers.ModelSerializer):
    class Meta:
        model = CohortMembership
        fields = "__all__"
        read_only_fields = [field.name for field in CohortMembership._meta.fields]


class FacultyFeedbackInputSerializer(serializers.Serializer):
    cohort_id = serializers.UUIDField()
    student_id = serializers.UUIDField()
    request_id = serializers.UUIDField()
    text = serializers.CharField(max_length=10000)
    kind = serializers.ChoiceField(
        choices=FacultyFeedback._meta.get_field("kind").choices, default="academic"
    )


class FacultyFeedbackSerializer(serializers.ModelSerializer):
    class Meta:
        model = FacultyFeedback
        exclude = ["payload_hash"]
        read_only_fields = [
            "id",
            "cohort",
            "student",
            "author",
            "request_id",
            "text",
            "kind",
            "created_at",
            "updated_at",
        ]


class FacultyStudentQuerySerializer(serializers.Serializer):
    cohort_id = serializers.UUIDField()


class FacultySummarySerializer(serializers.Serializer):
    cohorts = serializers.IntegerField()
    students = serializers.IntegerField()
    learning_consent = serializers.IntegerField()
    readiness_consent = serializers.IntegerField()


class FacultyStudentSerializer(serializers.Serializer):
    user_id = serializers.UUIDField()
    full_name = serializers.CharField()
    membership_id = serializers.UUIDField()
    cohort_id = serializers.UUIDField()
    institution_id = serializers.UUIDField()


class FacultyProgressSerializer(serializers.Serializer):
    student_id = serializers.UUIDField()
    cohort_id = serializers.UUIDField()
    subjects = serializers.ListField(child=serializers.DictField())
    scope = serializers.CharField()
    readiness = serializers.DictField(allow_null=True)


class CohortReportSerializer(serializers.Serializer):
    cohort_id = serializers.UUIDField()
    generated_at = serializers.DateTimeField()
    suppressed = serializers.BooleanField()
    minimum_group_size = serializers.IntegerField()
    enrolled_students = serializers.IntegerField()
    consenting_students = serializers.IntegerField()
    mean_readiness_percent = serializers.FloatField(allow_null=True)
    mean_evidence_coverage_percent = serializers.FloatField(allow_null=True)
    skill_gaps = serializers.ListField(child=serializers.DictField())
    subject_performance = serializers.ListField(child=serializers.DictField())
    policy = serializers.DictField(allow_null=True)
    limitations = serializers.ListField(child=serializers.CharField())
