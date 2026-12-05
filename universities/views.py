from types import SimpleNamespace

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.generics import get_object_or_404
from rest_framework.response import Response

from accounts.models import User
from ai_tutor.services import Conflict
from common.permissions import IsAcademyAdmin
from reporting.services import audit
from skills.graph import lock_catalogue

from .access import active_memberships, tenant_admin
from .models import (
    Cohort,
    CohortMembership,
    Department,
    Institution,
    InstitutionMembership,
    Program,
    Term,
)
from .serializers import (
    CohortMembershipInputSerializer,
    CohortMembershipSerializer,
    CohortSerializer,
    DepartmentSerializer,
    InstitutionSerializer,
    InstitutionStatusSerializer,
    MembershipConsentSerializer,
    MembershipInputSerializer,
    MembershipSerializer,
    ProgramSerializer,
    TermSerializer,
)


def can_manage(user, institution_id):
    if not IsAcademyAdmin().has_permission(SimpleNamespace(user=user), None):
        tenant_admin(user, institution_id)
    return get_object_or_404(Institution, pk=institution_id, status="active")


class InstitutionViewSet(viewsets.ModelViewSet):
    queryset = Institution.objects.all()
    serializer_class = InstitutionSerializer
    http_method_names = ["get", "post", "patch", "head", "options"]

    def get_queryset(self):
        if IsAcademyAdmin().has_permission(self.request, self):
            return Institution.objects.all()
        return Institution.objects.filter(
            Q(requested_by=self.request.user)
            | Q(pk__in=active_memberships(self.request.user).values("institution_id"))
        ).distinct()

    @transaction.atomic
    def perform_create(self, serializer):
        lock_catalogue(self.request.user)
        if (
            Institution.objects.filter(
                requested_by=self.request.user, status="pending"
            ).count()
            >= 3
        ):
            raise ValidationError("Maximum three pending institution registrations.")
        row = serializer.save(requested_by=self.request.user)
        audit(self.request.user, "institution.register", row)

    @transaction.atomic
    def perform_update(self, serializer):
        lock_catalogue(self.request.user)
        can_manage(self.request.user, serializer.instance.pk)
        audit(self.request.user, "institution.update", serializer.save())

    @extend_schema(request=InstitutionStatusSerializer, responses=InstitutionSerializer)
    @action(detail=True, methods=["post"], url_path="status")
    @transaction.atomic
    def set_status(self, request, pk=None):
        if not IsAcademyAdmin().has_permission(request, self):
            raise PermissionDenied("Platform administrator approval is required.")
        lock_catalogue(request.user)
        row = self.get_object()
        serializer = InstitutionStatusSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        activate = serializer.validated_data["active"]
        first_approval = activate and row.approved_by_id is None
        row.status = "active" if activate else "inactive"
        if first_approval:
            owner = get_object_or_404(
                User, pk=row.requested_by_id, is_active=True, status="active"
            )
            row.approved_by = request.user
            InstitutionMembership.objects.create(
                institution=row,
                user=owner,
                role="institution_admin",
                status="active",
                invited_by=request.user,
                accepted_at=timezone.now(),
            )
        row.save(update_fields=["status", "approved_by", "updated_at"])
        audit(request.user, "institution.status", row, {"status": row.status})
        return Response(self.get_serializer(row).data)


class TenantRecordViewSet(viewsets.ModelViewSet):
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def get_queryset(self):
        institution_id = self.kwargs["institution_pk"]
        if self.action in ["create", "partial_update", "destroy"]:
            can_manage(self.request.user, institution_id)
        elif not IsAcademyAdmin().has_permission(self.request, self):
            get_object_or_404(
                active_memberships(self.request.user), institution_id=institution_id
            )
        return self.queryset.filter(institution_id=institution_id)

    @transaction.atomic
    def create(self, request, *args, **kwargs):
        lock_catalogue(request.user)
        self.get_queryset()
        return super().create(request, *args, **kwargs)

    def perform_create(self, serializer):
        row = serializer.save(institution_id=self.kwargs["institution_pk"])
        audit(self.request.user, "institution_record.create", row)

    @transaction.atomic
    def partial_update(self, request, *args, **kwargs):
        lock_catalogue(request.user)
        return super().partial_update(request, *args, **kwargs)

    def perform_update(self, serializer):
        expected = serializer.validated_data.get("expected_updated_at")
        if expected and serializer.instance.updated_at != expected:
            raise Conflict("Record changed; reload before editing.")
        audit(self.request.user, "institution_record.update", serializer.save())

    @transaction.atomic
    def destroy(self, request, *args, **kwargs):
        lock_catalogue(request.user)
        return super().destroy(request, *args, **kwargs)

    def perform_destroy(self, instance):
        audit(self.request.user, "institution_record.delete", instance)
        instance.delete()


class DepartmentViewSet(TenantRecordViewSet):
    queryset = Department.objects.all()
    serializer_class = DepartmentSerializer


class ProgramViewSet(TenantRecordViewSet):
    queryset = Program.objects.all()
    serializer_class = ProgramSerializer


class TermViewSet(TenantRecordViewSet):
    queryset = Term.objects.all()
    serializer_class = TermSerializer


class CohortViewSet(TenantRecordViewSet):
    queryset = Cohort.objects.all()
    serializer_class = CohortSerializer


class MembershipViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = InstitutionMembership.objects.none()
    serializer_class = MembershipSerializer

    def get_queryset(self):
        mine = (
            active_memberships(self.request.user)
            .filter(role="institution_admin")
            .values("institution_id")
        )
        return InstitutionMembership.objects.filter(
            Q(user=self.request.user)
            | Q(institution_id__in=mine, institution__status="active")
        )

    @extend_schema(request=MembershipInputSerializer, responses=MembershipSerializer)
    @transaction.atomic
    def create(self, request):
        lock_catalogue(request.user)
        serializer = MembershipInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        values = serializer.validated_data
        institution = can_manage(request.user, values["institution_id"])
        user = get_object_or_404(
            User, pk=values["user_id"], is_active=True, status="active"
        )
        old = InstitutionMembership.objects.filter(
            institution=institution, user=user
        ).first()
        if old:
            if old.role == values["role"] and old.status in ["invited", "active"]:
                return Response(self.get_serializer(old).data)
            if old.status == "revoked":
                previous_role = old.role
                old.role, old.status, old.invited_by = (
                    values["role"],
                    "invited",
                    request.user,
                )
                old.accepted_at, old.share_learning_data, old.share_readiness_data = (
                    None,
                    False,
                    False,
                )
                old.save(
                    update_fields=[
                        "role",
                        "status",
                        "invited_by",
                        "accepted_at",
                        "share_learning_data",
                        "share_readiness_data",
                        "updated_at",
                    ]
                )
                old.cohort_enrollments.update(
                    is_active=False, updated_at=timezone.now()
                )
                audit(
                    request.user,
                    "institution_membership.reinvite",
                    old,
                    {"previous_role": previous_role},
                )
                return Response(self.get_serializer(old).data, status=201)
            raise Conflict(
                "Membership already exists; revoke it before issuing a new invitation."
            )
        row = InstitutionMembership.objects.create(
            institution=institution,
            user=user,
            role=values["role"],
            invited_by=request.user,
        )
        audit(request.user, "institution_membership.invite", row)
        return Response(self.get_serializer(row).data, status=201)

    @extend_schema(request=MembershipConsentSerializer, responses=MembershipSerializer)
    @action(detail=True, methods=["post"])
    @transaction.atomic
    def accept(self, request, pk=None):
        lock_catalogue(request.user)
        row = get_object_or_404(
            InstitutionMembership,
            pk=pk,
            user=request.user,
            institution__status="active",
        )
        serializer = MembershipConsentSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        if row.status not in ["invited", "active"]:
            raise Conflict("This invitation has been revoked.")
        row.status, row.accepted_at = "active", row.accepted_at or timezone.now()
        row.share_learning_data = serializer.validated_data["share_learning_data"]
        row.share_readiness_data = serializer.validated_data["share_readiness_data"]
        row.save(
            update_fields=[
                "status",
                "accepted_at",
                "share_learning_data",
                "share_readiness_data",
                "updated_at",
            ]
        )
        audit(request.user, "institution_membership.accept", row)
        return Response(self.get_serializer(row).data)

    @extend_schema(request=MembershipConsentSerializer, responses=MembershipSerializer)
    @action(detail=True, methods=["patch"])
    @transaction.atomic
    def consent(self, request, pk=None):
        lock_catalogue(request.user)
        row = get_object_or_404(
            InstitutionMembership,
            pk=pk,
            user=request.user,
            status="active",
            institution__status="active",
        )
        serializer = MembershipConsentSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        for key, value in serializer.validated_data.items():
            setattr(row, key, value)
        row.save(
            update_fields=["share_learning_data", "share_readiness_data", "updated_at"]
        )
        audit(request.user, "institution_membership.consent", row)
        return Response(self.get_serializer(row).data)

    @extend_schema(request=None, responses=MembershipSerializer)
    @action(detail=True, methods=["post"])
    @transaction.atomic
    def revoke(self, request, pk=None):
        lock_catalogue(request.user)
        # User can leave their membership; tenant admins can revoke only their tenant.
        row = get_object_or_404(InstitutionMembership, pk=pk)
        if row.user_id != request.user.pk:
            can_manage(request.user, row.institution_id)
        if (
            row.role == "institution_admin"
            and row.status == "active"
            and not InstitutionMembership.objects.filter(
                institution=row.institution,
                role="institution_admin",
                status="active",
                user__is_active=True,
                user__status="active",
            )
            .exclude(pk=row.pk)
            .exists()
        ):
            raise Conflict(
                "Appoint another active institution administrator before revoking the last one."
            )
        row.status, row.share_learning_data, row.share_readiness_data = (
            "revoked",
            False,
            False,
        )
        row.save(
            update_fields=[
                "status",
                "share_learning_data",
                "share_readiness_data",
                "updated_at",
            ]
        )
        audit(request.user, "institution_membership.revoke", row)
        return Response(self.get_serializer(row).data)


class CohortMembershipViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = CohortMembership.objects.none()
    serializer_class = CohortMembershipSerializer

    def get_queryset(self):
        admins = (
            active_memberships(self.request.user)
            .filter(role="institution_admin")
            .values("institution_id")
        )
        return CohortMembership.objects.filter(
            Q(membership__user=self.request.user)
            | Q(cohort__institution_id__in=admins),
            cohort__institution__status="active",
        )

    @extend_schema(
        request=CohortMembershipInputSerializer, responses=CohortMembershipSerializer
    )
    @transaction.atomic
    def create(self, request):
        lock_catalogue(request.user)
        serializer = CohortMembershipInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        values = serializer.validated_data
        # Resolve cohort through the administrator's institution scope.
        cohort = get_object_or_404(
            Cohort,
            pk=values["cohort_id"],
            is_active=True,
            institution__status="active",
            program__is_active=True,
            program__department__is_active=True,
            term__is_active=True,
        )
        can_manage(request.user, cohort.institution_id)
        member = get_object_or_404(
            InstitutionMembership,
            pk=values["membership_id"],
            institution=cohort.institution,
            status="active",
            user__is_active=True,
            user__status="active",
        )
        row, created = CohortMembership.objects.get_or_create(
            cohort=cohort,
            membership=member,
            defaults={"is_active": values["is_active"]},
        )
        if not created:
            row.is_active = values["is_active"]
            row.save(update_fields=["is_active", "updated_at"])
        audit(request.user, "cohort_membership.set", row, {"is_active": row.is_active})
        return Response(self.get_serializer(row).data, status=201 if created else 200)
