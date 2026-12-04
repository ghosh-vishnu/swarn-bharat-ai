import hashlib

from django.db import transaction
from django.http import FileResponse, Http404
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, OpenApiTypes, extend_schema
from rest_framework import mixins, serializers, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.generics import get_object_or_404
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from documents.services import scan_cleared
from documents.storage import private_storage
from reporting.services import audit
from skills.graph import lock_catalogue

from .models import LearningPath, PassportEvidence, PassportShareLink, SkillPassport
from .passports import (
    create_share,
    evidence_scope,
    public_valid,
    source_valid,
    submit_evidence,
    verify_evidence,
)
from .paths import create_path, update_path
from .serializers import (
    ArtifactSerializer,
    LearningPathSerializer,
    PassportEvidenceInputSerializer,
    PassportEvidenceSerializer,
    PassportSerializer,
    PathInputSerializer,
    PathProgressSerializer,
    ShareCreatedSerializer,
    SharedPassportSerializer,
    ShareInputSerializer,
    ShareSerializer,
    VerificationInputSerializer,
)


class LearningPathViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = LearningPath.objects.none()
    serializer_class = LearningPathSerializer

    def get_queryset(self):
        return (
            LearningPath.objects.filter(owner=self.request.user)
            .select_related(
                "owner",
                "source_report__policy",
                "source_report__role__category",
                "source_report__role__industry",
            )
            .prefetch_related("steps")
        )

    @extend_schema(request=PathInputSerializer, responses=LearningPathSerializer)
    def create(self, request):
        serializer = PathInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        row = create_path(request.user, serializer.validated_data)
        return Response(self.get_serializer(row).data, status=201)

    @extend_schema(request=PathProgressSerializer, responses=LearningPathSerializer)
    @action(detail=True, methods=["post"])
    def progress(self, request, pk=None):
        self.get_object()
        serializer = PathProgressSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        row = update_path(request.user, pk, serializer.validated_data)
        return Response(self.get_serializer(row).data)


class PassportViewSet(
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.UpdateModelMixin,
    viewsets.GenericViewSet,
):
    queryset = SkillPassport.objects.none()
    serializer_class = PassportSerializer
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def get_queryset(self):
        return SkillPassport.objects.filter(owner=self.request.user)

    @transaction.atomic
    def create(self, request):
        lock_catalogue(request.user)
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        old = SkillPassport.objects.filter(owner=request.user).first()
        if old:
            if any(
                getattr(old, key) != value
                for key, value in serializer.validated_data.items()
            ):
                raise ValidationError(
                    "Passport already exists. Use PATCH to edit its profile."
                )
            return Response(self.get_serializer(old).data)
        row = serializer.save(owner=request.user)
        audit(request.user, "skill_passport.create", row)
        return Response(self.get_serializer(row).data, status=201)

    @transaction.atomic
    def perform_update(self, serializer):
        lock_catalogue(self.request.user)
        audit(self.request.user, "skill_passport.update", serializer.save())

    @extend_schema(methods=["GET"], responses=ShareSerializer(many=True))
    @extend_schema(
        methods=["POST"], request=ShareInputSerializer, responses=ShareCreatedSerializer
    )
    @action(detail=True, methods=["get", "post"], url_path="share-links")
    def share_links(self, request, pk=None):
        passport = self.get_object()
        if request.method == "GET":
            rows = passport.share_links.all()
            return self.get_paginated_response(
                ShareSerializer(self.paginate_queryset(rows), many=True).data
            )
        serializer = ShareInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        row, token = create_share(request.user, passport.pk, serializer.validated_data)
        return Response(
            {
                **ShareSerializer(row).data,
                "share_url": "/api/v1/shared/skill-passports/" + token,
            },
            status=201,
        )

    @extend_schema(
        request=None,
        responses={204: None},
        parameters=[
            OpenApiParameter("link_id", OpenApiTypes.UUID, OpenApiParameter.PATH)
        ],
    )
    @action(
        detail=True, methods=["delete"], url_path=r"share-links/(?P<link_id>[^/.]+)"
    )
    @transaction.atomic
    def revoke_share(self, request, pk=None, link_id=None):
        lock_catalogue(request.user)
        passport = self.get_object()
        row = get_object_or_404(
            PassportShareLink,
            passport=passport,
            pk=serializers.UUIDField().run_validation(link_id),
        )
        if row.revoked_at is None:
            row.revoked_at = timezone.now()
            row.save(update_fields=["revoked_at", "updated_at"])
            audit(request.user, "passport_share.revoke", row)
        return Response(status=204)


class PassportEvidenceViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = PassportEvidence.objects.none()
    serializer_class = PassportEvidenceSerializer

    def get_queryset(self):
        return (
            evidence_scope(self.request.user)
            .select_related(
                "passport__owner",
                "verification_institution",
                "skill_evidence__attempt__assessment",
                "skill_evidence__skill",
                "enrollment__course__subject",
                "submission",
                "document",
            )
            .prefetch_related("verifications")
        )

    @extend_schema(
        request=PassportEvidenceInputSerializer, responses=PassportEvidenceSerializer
    )
    def create(self, request):
        serializer = PassportEvidenceInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        row = submit_evidence(request.user, serializer.validated_data)
        return Response(self.get_serializer(row).data, status=201)

    @extend_schema(
        request=VerificationInputSerializer, responses=PassportEvidenceSerializer
    )
    @action(detail=True, methods=["post"])
    def verify(self, request, pk=None):
        serializer = VerificationInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        row = verify_evidence(request.user, pk, serializer.validated_data)
        return Response(self.get_serializer(row).data)

    @extend_schema(request=None, responses=PassportEvidenceSerializer)
    @action(detail=True, methods=["post"])
    @transaction.atomic
    def withdraw(self, request, pk=None):
        lock_catalogue(request.user)
        row = get_object_or_404(PassportEvidence, pk=pk, passport__owner=request.user)
        row.status = "withdrawn"
        row.save(update_fields=["status", "updated_at"])
        audit(request.user, "passport_evidence.withdraw", row)
        return Response(self.get_serializer(row).data)

    @extend_schema(responses=ArtifactSerializer)
    @action(detail=True, methods=["get"])
    def artifact(self, request, pk=None):
        row = self.get_object()
        if not source_valid(row):
            raise ValidationError("Artifact source changed or is unavailable.")
        details = {}
        if row.kind == "skill_assessment":
            details = {
                "questions": [
                    item
                    for item in row.skill_evidence.attempt.result.get("questions", [])
                    if item["skill_id"] == str(row.skill_evidence.skill_id)
                ],
                "assurance": "unproctored",
            }
        elif row.kind == "project":
            details = {
                "text": row.submission.text,
                "links": row.submission.links,
                "documents": [
                    {"id": str(doc.pk), "name": doc.name}
                    for doc in row.submission.documents.filter(state="completed")
                ],
            }
        elif row.kind == "certificate":
            details = {"document_id": str(row.document_id), "name": row.document.name}
        return Response(
            {"kind": row.kind, "source": row.source_snapshot, "details": details}
        )

    @extend_schema(responses={(200, "application/octet-stream"): bytes})
    @action(
        detail=True,
        methods=["get"],
        url_path=r"documents/(?P<document_id>[^/.]+)/download",
    )
    def download(self, request, pk=None, document_id=None):
        row = self.get_object()
        doc_id = serializers.UUIDField().run_validation(document_id)
        if not source_valid(row):
            raise Http404("Artifact unavailable.")
        if row.kind == "certificate" and row.document_id == doc_id:
            doc = row.document
        elif row.kind == "project":
            doc = get_object_or_404(
                row.submission.documents.all(), pk=doc_id, state="completed"
            )
        else:
            raise Http404("Artifact unavailable.")
        if not scan_cleared(doc):
            raise Http404("Artifact unavailable.")
        try:
            stream = private_storage().open(doc.storage_key, "rb")
        except FileNotFoundError:
            raise Http404("Artifact unavailable.") from None
        result = FileResponse(
            stream,
            as_attachment=True,
            filename=doc.name,
            content_type="application/octet-stream",
        )
        result["Cache-Control"] = "private, no-store"
        result["X-Content-Type-Options"] = "nosniff"
        return result


class SharedPassportView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    serializer_class = SharedPassportSerializer

    def get(self, request, token):
        if len(token) > 150:
            raise Http404("Share link unavailable.")
        digest = hashlib.sha256(token.encode()).hexdigest()
        row = get_object_or_404(
            PassportShareLink.objects.select_related("passport__owner"),
            token_hash=digest,
            revoked_at__isnull=True,
            expires_at__gt=timezone.now(),
            passport__owner__is_active=True,
            passport__owner__status="active",
        )
        evidence = [
            item
            for item in row.evidence.select_related(
                "passport__owner", "verification_institution"
            ).all()
            if public_valid(item)
        ]
        if not evidence:
            raise Http404("Share link unavailable.")
        profile = (
            {
                "name": row.passport.owner.full_name,
                "headline": row.passport.headline,
                "bio": row.passport.bio,
            }
            if row.include_profile
            else None
        )
        result = Response(
            {
                "profile": profile,
                "evidence": [
                    {
                        "title": item.title,
                        "kind": item.kind,
                        "skill_name": item.skill.name if item.skill_id else None,
                        "issuer": item.verification_institution.name,
                        "verified_at": item.verified_at,
                        "valid_until": item.valid_until,
                        "assurance": item.source_snapshot["assurance"],
                    }
                    for item in evidence
                ],
                "expires_at": row.expires_at,
                "limitations": [
                    "Institution verification attests the submitted artifact and review; it does not guarantee employability.",
                    "Private documents, assessment answers, contact details and private review notes are never shared.",
                ],
            }
        )
        result["Cache-Control"] = "private, no-store"
        result["Referrer-Policy"] = "no-referrer"
        result["X-Robots-Tag"] = "noindex, nofollow"
        return result
