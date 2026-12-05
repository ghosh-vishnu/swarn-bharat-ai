from django.contrib.auth.models import Group, Permission
from django.contrib.auth.password_validation import validate_password
from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import User
from ai_tutor.services import Conflict
from common.permissions import IsAcademyAdmin
from reporting.services import audit
from skills.graph import lock_catalogue

from .models import PlatformPolicy
from .policy import platform_policy
from .security import security_event

ROLES = {"student", "content_reviewer", "admin"}


def lock_privilege_change(actor, target_id=None):
    # Lock every affected account before the permission lock, in deterministic order.
    ids = {actor.pk}
    if target_id:
        ids.add(serializers.UUIDField().run_validation(target_id))
    users = list(User.objects.select_for_update().filter(pk__in=ids).order_by("id"))
    current = next((user for user in users if user.pk == actor.pk), None)
    if (
        not current
        or not current.is_active
        or current.status != "active"
        or not (current.is_superuser or current.groups.filter(name="admin").exists())
    ):
        raise PermissionDenied("Administrator access was revoked.")
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [731928])


class AdminUserSerializer(serializers.ModelSerializer):
    roles = serializers.SlugRelatedField(
        source="groups", slug_field="name", many=True, read_only=True
    )

    class Meta:
        model = User
        fields = [
            "id",
            "email",
            "full_name",
            "status",
            "is_active",
            "is_staff",
            "is_superuser",
            "email_verified",
            "date_joined",
            "roles",
            "updated_at",
        ]
        read_only_fields = fields


class AdminUserCreateSerializer(serializers.Serializer):
    email = serializers.EmailField()
    full_name = serializers.CharField(max_length=150)
    password = serializers.CharField(write_only=True, min_length=8, max_length=128)
    roles = serializers.ListField(
        child=serializers.ChoiceField(choices=sorted(ROLES)), allow_empty=False
    )

    def validate(self, attrs):
        validate_password(
            attrs["password"], User(email=attrs["email"], full_name=attrs["full_name"])
        )
        if len(set(attrs["roles"])) != len(attrs["roles"]):
            raise ValidationError("Duplicate role.")
        return attrs


class AdminUserUpdateSerializer(serializers.Serializer):
    expected_updated_at = serializers.DateTimeField()
    full_name = serializers.CharField(max_length=150, required=False)
    status = serializers.ChoiceField(choices=User.Status.choices, required=False)


class RolesInputSerializer(serializers.Serializer):
    expected_updated_at = serializers.DateTimeField()
    roles = serializers.ListField(
        child=serializers.ChoiceField(choices=sorted(ROLES)), allow_empty=False
    )
    reason = serializers.CharField(max_length=1000)


def protect_account(actor, user):
    if user.pk == actor.pk or user.is_superuser:
        raise PermissionDenied(
            "Self privilege changes and superuser changes are unavailable through this API."
        )


def assign_roles(actor, user, roles):
    protect_account(actor, user)
    if "admin" in roles and not actor.is_superuser:
        raise PermissionDenied(
            "Only a superuser can grant platform administrator access."
        )
    if user.groups.filter(name="admin").exists() and "admin" not in roles:
        if not actor.is_superuser:
            raise PermissionDenied("Only a superuser can remove administrator access.")
        if (
            not User.objects.filter(is_active=True, status="active")
            .filter(Q(is_superuser=True) | Q(groups__name="admin"))
            .exclude(pk=user.pk)
            .exists()
        ):
            raise Conflict("Cannot remove the last active administrator.")
    user.groups.set(
        [Group.objects.get_or_create(name=name)[0] for name in sorted(set(roles))]
    )
    user.is_staff = "admin" in roles
    user.token_version += 1
    # Role changes revoke JWTs; User.save deliberately recalculates status revisions.
    User.objects.filter(pk=user.pk).update(
        is_staff=user.is_staff,
        token_version=user.token_version,
        updated_at=timezone.now(),
    )
    user.refresh_from_db()


class AdminUserViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [IsAcademyAdmin]
    serializer_class = AdminUserSerializer
    queryset = User.objects.prefetch_related("groups").order_by("-date_joined", "id")

    @extend_schema(request=AdminUserCreateSerializer, responses=AdminUserSerializer)
    @transaction.atomic
    def create(self, request):
        lock_privilege_change(request.user)
        s = AdminUserCreateSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        values = dict(s.validated_data)
        roles = values.pop("roles")
        row = User.objects.create_user(**values)
        assign_roles(request.user, row, roles)
        audit(request.user, "admin.user.create", row)
        return Response(self.get_serializer(row).data, status=201)

    @extend_schema(request=AdminUserUpdateSerializer, responses=AdminUserSerializer)
    @transaction.atomic
    def partial_update(self, request, pk=None):
        lock_privilege_change(request.user, pk)
        row = self.get_object()
        protect_account(request.user, row)
        if row.groups.filter(name="admin").exists() and not request.user.is_superuser:
            raise PermissionDenied("Only a superuser may modify another administrator.")
        s = AdminUserUpdateSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        if row.updated_at != s.validated_data["expected_updated_at"]:
            raise Conflict("Account changed; reload before editing.")
        for key in ["full_name", "status"]:
            if key in s.validated_data:
                setattr(row, key, s.validated_data[key])
        row.is_active = row.status == "active"
        row.save()
        audit(request.user, "admin.user.update", row)
        return Response(self.get_serializer(row).data)

    @extend_schema(request=RolesInputSerializer, responses=AdminUserSerializer)
    @action(detail=True, methods=["patch"])
    @transaction.atomic
    def roles(self, request, pk=None):
        lock_privilege_change(request.user, pk)
        row = self.get_object()
        s = RolesInputSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        if row.updated_at != s.validated_data["expected_updated_at"]:
            raise Conflict("Account changed; reload before editing.")
        assign_roles(request.user, row, s.validated_data["roles"])
        audit(
            request.user,
            "admin.user.roles",
            row,
            {"roles": s.validated_data["roles"], "reason": s.validated_data["reason"]},
        )
        security_event(
            "privileges_changed", request.user, metadata={"user_id": str(row.pk)}
        )
        return Response(self.get_serializer(row).data)


class AdminRoleSerializer(serializers.ModelSerializer):
    permissions = serializers.SlugRelatedField(
        slug_field="codename", read_only=True, many=True
    )

    class Meta:
        model = Group
        fields = ["id", "name", "permissions"]


class RolePermissionsSerializer(serializers.Serializer):
    permission_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1), max_length=300
    )
    reason = serializers.CharField(max_length=1000)


class PermissionSerializer(serializers.ModelSerializer):
    app_label = serializers.CharField(source="content_type.app_label", read_only=True)

    class Meta:
        model = Permission
        fields = ["id", "app_label", "codename", "name"]
        read_only_fields = fields


class PermissionViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [IsAcademyAdmin]
    serializer_class = PermissionSerializer
    queryset = Permission.objects.select_related("content_type").order_by("content_type__app_label", "codename", "id")


class RoleViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [IsAcademyAdmin]
    serializer_class = AdminRoleSerializer
    queryset = Group.objects.filter(name__in=ROLES).order_by("name")

    @extend_schema(request=RolePermissionsSerializer, responses=AdminRoleSerializer)
    @transaction.atomic
    def partial_update(self, request, pk=None):
        if not request.user.is_superuser:
            raise PermissionDenied(
                "Only superusers may change Django model permissions."
            )
        lock_catalogue(request.user)
        row = self.get_object()
        s = RolePermissionsSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        ids = set(s.validated_data["permission_ids"])
        permissions = list(Permission.objects.filter(pk__in=ids))
        if len(permissions) != len(ids):
            raise ValidationError("Unknown permission.")
        row.permissions.set(permissions)
        audit(
            request.user,
            "admin.role.permissions",
            row,
            {"permission_ids": sorted(ids), "reason": s.validated_data["reason"]},
        )
        return Response(self.get_serializer(row).data)


class PolicyInputSerializer(serializers.Serializer):
    revision = serializers.IntegerField(min_value=1)
    registration_enabled = serializers.BooleanField(required=False)
    trial_enabled = serializers.BooleanField(required=False)
    trial_valid_days = serializers.IntegerField(
        min_value=1, max_value=90, required=False
    )
    default_credit_rate = serializers.IntegerField(
        min_value=1, max_value=10000, required=False
    )
    alert_failure_percent = serializers.IntegerField(
        min_value=1, max_value=100, required=False
    )
    backup_max_age_hours = serializers.IntegerField(
        min_value=1, max_value=720, required=False
    )


def policy_data(row):
    return {key: getattr(row, key) for key in PolicyInputSerializer().fields}


class PlatformSettingsView(APIView):
    permission_classes = [IsAcademyAdmin]
    serializer_class = PolicyInputSerializer

    def get(self, request):
        return Response(policy_data(platform_policy()))

    @extend_schema(request=PolicyInputSerializer, responses=OpenApiTypes.OBJECT)
    @transaction.atomic
    def patch(self, request):
        lock_catalogue(request.user)
        s = PolicyInputSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        row, _ = PlatformPolicy.objects.get_or_create(key="default")
        if row.revision != s.validated_data["revision"]:
            raise Conflict("Settings changed; reload before editing.")
        for key, value in s.validated_data.items():
            if key != "revision":
                setattr(row, key, value)
        row.revision += 1
        row.save()
        audit(request.user, "admin.settings.update", row, {"revision": row.revision})
        return Response(policy_data(row))
