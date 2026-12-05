import io
import json
import textwrap
from datetime import timedelta

from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction
from django.http import FileResponse
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.exceptions import ValidationError
from rest_framework.generics import get_object_or_404
from rest_framework.negotiation import DefaultContentNegotiation
from rest_framework.response import Response
from rest_framework.views import APIView

from ai_tutor.services import Conflict
from coursework.services import fingerprint
from reporting.services import audit
from skills.graph import lock_catalogue

from .access import active_memberships, staff_cohorts
from .faculty import cohort_report
from .models import CohortMembership, Department, Institution, InstitutionReport


class ReportQuerySerializer(serializers.Serializer):
    institution_id = serializers.UUIDField(required=False)
    department_id = serializers.UUIDField(required=False)
    term_id = serializers.UUIDField(required=False)


class ExportQuerySerializer(serializers.Serializer):
    format = serializers.ChoiceField(choices=["pdf", "xlsx"])


class ReportSerializer(serializers.ModelSerializer):
    class Meta:
        model = InstitutionReport
        fields = ["id", "institution", "department", "created_at", "snapshot"]
        read_only_fields = fields


def admin_institutions(user):
    return Institution.objects.filter(
        pk__in=active_memberships(user)
        .filter(role="institution_admin")
        .values("institution_id"),
        status="active",
    )


def select_scope(user, values, department_required=False):
    if values.get("institution_id"):
        institution = get_object_or_404(
            admin_institutions(user), pk=values["institution_id"]
        )
    else:
        options = list(admin_institutions(user)[:2])
        if len(options) != 1:
            raise ValidationError(
                "Specify an institution_id for an active institution administrator membership."
            )
        institution = options[0]
    department = None
    if values.get("department_id"):
        department = get_object_or_404(
            Department,
            pk=values["department_id"],
            institution=institution,
            is_active=True,
        )
    elif department_required:
        raise ValidationError("department_id is required.")
    return institution, department


def build_report(user, institution, department=None, term_id=None):
    cohorts = staff_cohorts(user).filter(institution=institution)
    if department:
        cohorts = cohorts.filter(program__department=department)
    if term_id:
        from .models import Term

        get_object_or_404(Term, pk=term_id, institution=institution, is_active=True)
        cohorts = cohorts.filter(term_id=term_id)
    if cohorts.count() > 100:
        raise ValidationError(
            "Select a department/term; synchronous reports support up to 100 cohorts."
        )
    if (
        CohortMembership.objects.filter(cohort__in=cohorts, is_active=True).count()
        > 2000
    ):
        raise ValidationError(
            "Select a smaller department/term scope; synchronous reports support up to 2000 active enrollments."
        )
    rows, scope = [], []
    for cohort in cohorts.select_related(
        "program__department", "term", "readiness_policy", "target_role"
    ):
        scope.append(
            {
                "cohort_id": cohort.pk,
                "members": list(
                    cohort.enrollments.values_list(
                        "membership__user_id",
                        "is_active",
                        "membership__status",
                        "membership__role",
                        "membership__share_learning_data",
                        "membership__share_readiness_data",
                        "membership__user__is_active",
                        "membership__user__status",
                    )
                ),
                "updated_at": cohort.updated_at,
            }
        )
        configured = (
            cohort.target_role_id
            and cohort.readiness_policy_id
            and cohort.readiness_policy.status == "approved"
        )
        if configured:
            result = cohort_report(user, cohort.pk)
            result.pop("generated_at", None)
        else:
            # Never silently score an unapproved rubric.
            result = {
                "cohort_id": str(cohort.pk),
                "suppressed": True,
                "configuration_required": True,
                "mean_readiness_percent": None,
                "skill_gaps": [],
                "subject_performance": [],
                "limitations": [
                    "An active target role and approved rubric are required for readiness reporting."
                ],
            }
        rows.append(
            {
                "department_id": str(cohort.program.department_id),
                "department_name": cohort.program.department.name,
                "term_id": str(cohort.term_id),
                "academic_year": cohort.term.academic_year,
                "cohort_name": cohort.name,
                "role_id": str(cohort.target_role_id)
                if cohort.target_role_id
                else None,
                "policy_id": str(cohort.readiness_policy_id)
                if cohort.readiness_policy_id
                else None,
                **result,
            }
        )
    payload = {
        "institution_id": str(institution.pk),
        "institution_name": institution.name,
        "department_id": str(department.pk) if department else None,
        "term_id": str(term_id) if term_id else None,
        "cohorts": rows,
        "limitations": [
            "Only this institution's active consented enrollments are included.",
            "Groups below five measured students are suppressed; missing scores are unknown, not zero.",
            "Cohorts can overlap; no pooled student average or cross-institution ranking is inferred.",
            "Compare readiness only for identical role and approved rubric; this is not placement probability.",
        ],
    }
    payload = json.loads(json.dumps(payload, cls=DjangoJSONEncoder))
    return payload, fingerprint({"payload": payload, "scope": scope})


class InstitutionReportView(APIView):
    serializer_class = ReportSerializer
    department_required = False

    @extend_schema(parameters=[ReportQuerySerializer], responses=ReportSerializer)
    @transaction.atomic
    def get(self, request):
        lock_catalogue(request.user)
        s = ReportQuerySerializer(data=request.query_params)
        s.is_valid(raise_exception=True)
        institution, department = select_scope(
            request.user, s.validated_data, self.department_required
        )
        payload, signature = build_report(
            request.user, institution, department, s.validated_data.get("term_id")
        )
        row = InstitutionReport.objects.filter(
            institution=institution,
            department=department,
            scope_hash=signature,
            created_at__gt=timezone.now() - timedelta(hours=24),
        ).first()
        if row is None:
            row = InstitutionReport.objects.create(
                institution=institution,
                department=department,
                generated_by=request.user,
                snapshot=payload,
                scope_hash=signature,
            )
        audit(request.user, "institution_report.generate", row)
        return Response(
            ReportSerializer(row).data, headers={"Cache-Control": "private, no-store"}
        )


class DepartmentReportView(InstitutionReportView):
    department_required = True


class BenchmarkView(APIView):
    serializer_class = ReportQuerySerializer

    @extend_schema(parameters=[ReportQuerySerializer], responses=OpenApiTypes.OBJECT)
    @transaction.atomic
    def get(self, request):
        lock_catalogue(request.user)
        s = ReportQuerySerializer(data=request.query_params)
        s.is_valid(raise_exception=True)
        institution, department = select_scope(request.user, s.validated_data)
        payload, _ = build_report(
            request.user, institution, department, s.validated_data.get("term_id")
        )
        groups = {}
        for row in payload["cohorts"]:
            key = (row["role_id"], row["policy_id"])
            if all(key):
                groups.setdefault(key, []).append(row)
        return Response(
            {
                "institution_id": str(institution.pk),
                "groups": [
                    {"role_id": key[0], "policy_id": key[1], "cohorts": rows}
                    for key, rows in groups.items()
                ],
                "limitations": payload["limitations"],
            }
        )


def report_tables(payload):
    if "cohorts" not in payload:
        return [
            (
                "Certificate",
                ["Field", "Value"],
                [[key, value] for key, value in payload.items()],
            )
        ]
    cohorts, skills, subjects = [], [], []
    for row in payload["cohorts"]:
        cohorts.append(
            [
                row["cohort_name"],
                row["department_name"],
                row["academic_year"],
                row["role_id"],
                row["policy_id"],
                row.get("enrolled_students"),
                row.get("consenting_students"),
                row.get("mean_readiness_percent"),
                row.get("mean_evidence_coverage_percent"),
                row["suppressed"],
                row.get("configuration_required", False),
            ]
        )
        for skill in row["skill_gaps"]:
            skills.append(
                [
                    row["cohort_name"],
                    skill["skill_name"],
                    skill["measured_students"],
                    skill["mean_assessment_percent"],
                    skill["unknown_students"],
                    skill["below_target_students"],
                ]
            )
        for subject in row["subject_performance"]:
            subjects.append(
                [
                    row["cohort_name"],
                    subject["subject_name"],
                    subject["measured_students"],
                    subject["answers"],
                    subject["accuracy_percent"],
                    subject["suppressed"],
                ]
            )
    return [
        (
            "Scope",
            ["Field", "Value"],
            [
                ["Institution", payload["institution_name"]],
                ["Department ID", payload["department_id"]],
                ["Term ID", payload["term_id"]],
            ],
        ),
        (
            "Cohorts",
            [
                "Cohort",
                "Department",
                "Academic year",
                "Role ID",
                "Policy ID",
                "Enrolled",
                "Consenting",
                "Readiness %",
                "Evidence coverage %",
                "Suppressed",
                "Configuration required",
            ],
            cohorts,
        ),
        (
            "Skill gaps",
            [
                "Cohort",
                "Skill",
                "Measured students",
                "Mean assessment %",
                "Unknown students",
                "Below target students",
            ],
            skills,
        ),
        (
            "Subject accuracy",
            [
                "Cohort",
                "Subject",
                "Measured students",
                "Answers",
                "Accuracy %",
                "Suppressed",
            ],
            subjects,
        ),
        ("Limitations", ["Explanation"], [[line] for line in payload["limitations"]]),
    ]


def export_file(payload, file_format, name):
    """Export server-generated data without executable spreadsheet values or HTML."""
    stream = io.BytesIO()
    tables = report_tables(payload)
    if file_format == "pdf":
        import pymupdf

        document = pymupdf.open()
        from html import escape

        lines = []
        for title, headers, rows in tables:
            lines.extend([title, " | ".join(headers)])
            lines.extend(
                " | ".join(
                    "Unknown / suppressed" if value is None else str(value)
                    for value in row
                )
                for row in rows
            )
            lines.append("")
        wrapped = [
            part
            for line in lines
            for part in (
                textwrap.wrap(line, width=90, replace_whitespace=False) or [""]
            )
        ]
        for index in range(0, len(wrapped), 45):
            page = document.new_page()
            html = "<pre>" + escape("\n".join(wrapped[index : index + 45])) + "</pre>"
            page.insert_htmlbox(
                pymupdf.Rect(36, 36, 559, 806),
                html,
                css="pre {font-size: 9pt; white-space: pre-wrap;}",
            )
        stream.write(document.tobytes())
        document.close()
        content_type = "application/pdf"
    else:
        import xlsxwriter

        workbook = xlsxwriter.Workbook(
            stream,
            {"in_memory": True, "strings_to_formulas": False, "strings_to_urls": False},
        )
        heading = workbook.add_format({"bold": True, "bg_color": "#E2E8F0"})
        for title, headers, rows in tables:
            worksheet = workbook.add_worksheet(title)
            worksheet.freeze_panes(1, 0)
            worksheet.set_column(0, len(headers) - 1, 25)
            worksheet.write_row(0, 0, headers, heading)
            for index, row in enumerate(rows, 1):
                for column, value in enumerate(row):
                    if value is None:
                        worksheet.write_string(index, column, "Unknown / suppressed")
                    elif isinstance(value, (int, float, bool)):
                        worksheet.write(index, column, value)
                    else:
                        worksheet.write_string(index, column, str(value)[:32767])
            worksheet.autofilter(0, 0, len(rows), len(headers) - 1)
        workbook.close()
        content_type = (
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
    stream.seek(0)
    response = FileResponse(
        stream,
        as_attachment=True,
        filename=f"{name}.{file_format}",
        content_type=content_type,
    )
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response


class ExportNegotiation(DefaultContentNegotiation):
    def select_renderer(self, request, renderers, format_suffix=None):
        return renderers[0], renderers[0].media_type


class ReportExportView(APIView):
    serializer_class = ExportQuerySerializer
    content_negotiation_class = ExportNegotiation

    # DRF's ?format renderer override otherwise intercepts the export format parameter.
    def get_format_suffix(self, **kwargs):
        return None

    @extend_schema(
        parameters=[ExportQuerySerializer],
        responses={
            (200, "application/pdf"): bytes,
            (
                200,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            ): bytes,
        },
    )
    @transaction.atomic
    def get(self, request, report_id):
        lock_catalogue(request.user)
        s = ExportQuerySerializer(data=request.query_params)
        s.is_valid(raise_exception=True)
        row = get_object_or_404(
            InstitutionReport.objects.select_related("institution", "department"),
            pk=report_id,
            institution__in=admin_institutions(request.user),
        )
        if row.created_at < timezone.now() - timedelta(hours=24):
            raise Conflict("Report expired; generate a fresh report.")
        if row.department_id and not row.department.is_active:
            raise Conflict("Report department is no longer active.")
        _, signature = build_report(
            request.user, row.institution, row.department, row.snapshot.get("term_id")
        )
        if signature != row.scope_hash:
            raise Conflict(
                "Report scope, consent or evidence changed; generate a fresh report."
            )
        audit(
            request.user,
            "institution_report.export",
            row,
            {"format": s.validated_data["format"]},
        )
        return export_file(
            row.snapshot, s.validated_data["format"], "institution-report"
        )
