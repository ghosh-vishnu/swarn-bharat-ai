from django.db import transaction
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from ai_tutor.services import Conflict
from common.permissions import IsAcademyAdmin
from reporting.services import audit
from skills.graph import lock_catalogue

from .backups import backup_configured
from .models import DatabaseBackup


class BackupSerializer(serializers.ModelSerializer):
    class Meta:
        model = DatabaseBackup
        exclude = ["storage_name"]
        read_only_fields = [field.name for field in DatabaseBackup._meta.fields]


class BackupViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [IsAcademyAdmin]
    serializer_class = BackupSerializer
    queryset = DatabaseBackup.objects.order_by("-created_at", "id")

    @extend_schema(request=None, responses={202: BackupSerializer})
    @transaction.atomic
    def create(self, request):
        lock_catalogue(request.user)
        backup_configured()
        if DatabaseBackup.objects.filter(status__in=["queued", "running"]).exists():
            raise Conflict("A backup is already queued or running.")
        row = DatabaseBackup.objects.create(requested_by=request.user)
        audit(request.user, "backup.requested", row)
        return Response(self.get_serializer(row).data, status=202)

    @extend_schema(request=None, responses={202: BackupSerializer})
    @action(detail=True, methods=["post"])
    @transaction.atomic
    def verify(self, request, pk=None):
        lock_catalogue(request.user)
        row = self.get_object()
        if row.status != "completed":
            raise Conflict("Only completed backups can be verified.")
        if row.verification_state in ["queued", "running"]:
            return Response(self.get_serializer(row).data, status=202)
        row.verification_state = "queued"
        row.verified_at = None
        row.save(update_fields=["verification_state", "verified_at", "updated_at"])
        audit(request.user, "backup.verification.requested", row)
        return Response(self.get_serializer(row).data, status=202)
