from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction
from django.db.models import Q
from django.http import FileResponse, Http404
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import serializers, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.generics import get_object_or_404
from rest_framework.response import Response

from accounts.models import User
from ai_tutor.services import Conflict
from common.permissions import IsAcademyAdmin, IsContentReviewer
from coursework.services import fingerprint
from documents.models import Document
from documents.services import scan_cleared
from documents.storage import private_storage
from reporting.services import audit
from skills.graph import lock_catalogue
from universities.reports import export_file

from .models import (
    Challenge,
    ChallengeCertificate,
    ChallengeParticipant,
    ChallengeRegistration,
    ChallengeReview,
    ChallengeSubmission,
)
from .serializers import (
    ChallengeReviewInputSerializer,
    ChallengeSerializer,
    ChallengeStatusSerializer,
    ChallengeSubmissionInputSerializer,
    ChallengeSubmissionSerializer,
    RegistrationInputSerializer,
)


def registration_data(row, user):
    staff = IsContentReviewer().has_permission(
        type("Context", (), {"user": user})(), None
    )
    captain = row.captain_id == user.pk
    participants = row.participants.exclude(status="withdrawn")
    return {
        "id": str(row.pk),
        "challenge_id": str(row.challenge_id),
        "team_name": row.team_name,
        "status": row.status,
        "captain_id": str(row.captain_id),
        "participants": [
            {"user_id": str(item.user_id), "status": item.status}
            for item in participants
            if captain or staff or item.user_id == user.pk
        ],
    }


def source_valid(submission):
    documents = {str(row.pk): row for row in submission.documents.all()}
    snapshots = {
        item["id"]: item["generation"] for item in submission.snapshot["documents"]
    }
    return set(documents) == set(snapshots) and all(
        row.state == "completed"
        and scan_cleared(row)
        and str(row.generation) == snapshots[key]
        for key, row in documents.items()
    )


class ChallengeViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Challenge.objects.all()
    serializer_class = ChallengeSerializer

    def get_queryset(self):
        qs = self.queryset.select_related("industry").prefetch_related("skills")
        if not IsAcademyAdmin().has_permission(self.request, self):
            qs = qs.filter(status__in=["published", "closed"], industry__is_active=True)
        return qs

    def get_permissions(self):
        if self.action in ["create", "set_status"]:
            return [IsAcademyAdmin()]
        return super().get_permissions()

    @transaction.atomic
    def create(self, request):
        lock_catalogue(request.user)
        s = self.get_serializer(data=request.data)
        s.is_valid(raise_exception=True)
        row = s.save(author=request.user)
        audit(request.user, "challenge.create", row)
        return Response(self.get_serializer(row).data, status=201)

    @extend_schema(request=ChallengeStatusSerializer, responses=ChallengeSerializer)
    @action(detail=True, methods=["post"], url_path="status")
    @transaction.atomic
    def set_status(self, request, pk=None):
        lock_catalogue(request.user)
        row = self.get_object()
        s = ChallengeStatusSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        desired = s.validated_data["status"]
        if desired == row.status:
            return Response(self.get_serializer(row).data)
        if row.revision != s.validated_data["revision"]:
            raise Conflict("Challenge changed; reload its revision.")
        if desired == "published":
            if row.status != "draft":
                raise Conflict("Only draft challenges can be published.")
            if row.author_id == request.user.pk:
                raise PermissionDenied(
                    "An independent administrator must approve publication."
                )
            if (
                row.registration_closes_at <= timezone.now()
                or not row.industry.is_active
                or row.skills.filter(is_active=False).exists()
            ):
                raise ValidationError(
                    "Challenge dates and catalogue references must be active."
                )
            row.publisher = request.user
        elif desired == "closed":
            if row.status != "published" or timezone.now() < row.submissions_close_at:
                raise Conflict(
                    "Close a published challenge only after submissions end."
                )
        elif row.status not in ["draft", "published"]:
            raise Conflict("Closed/cancelled challenges cannot be cancelled again.")
        row.status, row.revision = desired, row.revision + 1
        row.save()
        audit(request.user, "challenge.status", row, {"status": desired})
        return Response(self.get_serializer(row).data)

    @extend_schema(request=RegistrationInputSerializer, responses=OpenApiTypes.OBJECT)
    @action(detail=True, methods=["get", "post"])
    @transaction.atomic
    def registrations(self, request, pk=None):
        lock_catalogue(request.user)
        challenge = self.get_object()
        if request.method == "GET":
            rows = challenge.registrations.filter(
                participants__user=request.user
            ).distinct()
            return Response([registration_data(row, request.user) for row in rows])
        s = RegistrationInputSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        values = s.validated_data
        operation = values["action"]
        if operation == "create":
            signature = fingerprint({"challenge_id": challenge.pk, **values})
            old = ChallengeRegistration.objects.filter(
                captain=request.user, request_id=values["request_id"]
            ).first()
            if old:
                if old.payload_hash != signature:
                    raise Conflict("Registration key was already used.")
                return Response(registration_data(old, request.user))
        if (
            challenge.status != "published"
            or timezone.now() >= challenge.registration_closes_at
        ):
            raise Conflict("Registration is closed.")
        if (
            request.user.pk in [challenge.author_id, challenge.publisher_id]
            or challenge.reviewers.filter(pk=request.user.pk).exists()
        ):
            raise PermissionDenied(
                "Challenge authors, publishers and assigned reviewers cannot participate."
            )
        if operation == "create":
            members = set(values["member_ids"])
            if request.user.pk in members or len(members) + 1 > challenge.max_team_size:
                raise ValidationError("Invalid team size or duplicate captain.")
            if members and not values.get("team_name"):
                raise ValidationError("Team registrations require a team name.")
            people = list(
                User.objects.filter(pk__in=members, is_active=True, status="active")
                .exclude(pk__in=[challenge.author_id, challenge.publisher_id])
                .exclude(pk__in=challenge.reviewers.all())
            )
            if len(people) != len(members):
                raise ValidationError("One or more invited members are unavailable.")
            if ChallengeParticipant.objects.filter(
                challenge=challenge,
                user_id__in=members | {request.user.pk},
                status__in=["invited", "accepted"],
            ).exists():
                raise Conflict(
                    "A participant already has a registration or pending invitation."
                )
            row = ChallengeRegistration.objects.create(
                challenge=challenge,
                captain=request.user,
                request_id=values["request_id"],
                payload_hash=signature,
                team_name=values.get("team_name", ""),
            )
            ChallengeParticipant.objects.create(
                challenge=challenge,
                registration=row,
                user=request.user,
                status="accepted",
            )
            ChallengeParticipant.objects.bulk_create(
                [
                    ChallengeParticipant(
                        challenge=challenge,
                        registration=row,
                        user=person,
                        status="invited",
                    )
                    for person in people
                ]
            )
            audit(request.user, "challenge.register", row)
            return Response(registration_data(row, request.user), status=201)
        row = get_object_or_404(
            ChallengeRegistration, pk=values["registration_id"], challenge=challenge
        )
        participant = get_object_or_404(row.participants, user=request.user)
        if row.status != "active":
            if operation == "withdraw":
                return Response(registration_data(row, request.user))
            raise Conflict("Registration was withdrawn.")
        if ChallengeSubmission.objects.filter(registration=row).exists():
            raise Conflict("Submitted team membership is immutable.")
        if operation == "withdraw":
            if row.captain_id != request.user.pk:
                raise PermissionDenied(
                    "Only the captain can withdraw the whole registration."
                )
            row.status = "withdrawn"
            row.save(update_fields=["status", "updated_at"])
            row.participants.update(status="withdrawn")
        elif operation == "accept":
            if participant.status == "withdrawn":
                raise Conflict("Invitation was declined or withdrawn.")
            participant.status = "accepted"
            participant.save(update_fields=["status", "updated_at"])
        else:
            if row.captain_id == request.user.pk:
                raise ValidationError("Captains must withdraw the registration.")
            participant.status = "withdrawn"
            participant.save(update_fields=["status", "updated_at"])
        audit(request.user, "challenge.registration." + operation, row)
        return Response(registration_data(row, request.user))

    @extend_schema(
        request=ChallengeSubmissionInputSerializer,
        responses=ChallengeSubmissionSerializer,
    )
    @action(detail=True, methods=["post"])
    @transaction.atomic
    def submissions(self, request, pk=None):
        lock_catalogue(request.user)
        challenge = self.get_object()
        s = ChallengeSubmissionInputSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        values = s.validated_data
        signature = fingerprint({"challenge_id": challenge.pk, **values})
        old = ChallengeSubmission.objects.filter(
            owner=request.user, request_id=values["request_id"]
        ).first()
        if old:
            if old.payload_hash != signature:
                raise Conflict("Submission key was already used.")
            return Response(ChallengeSubmissionSerializer(old).data)
        now = timezone.now()
        if (
            challenge.status != "published"
            or not challenge.submissions_open_at <= now < challenge.submissions_close_at
        ):
            raise Conflict("Submissions are not open.")
        registration = get_object_or_404(
            ChallengeRegistration,
            pk=values["registration_id"],
            challenge=challenge,
            captain=request.user,
            status="active",
        )
        if registration.participants.filter(status="invited").exists():
            raise Conflict(
                "All pending team invitations must be accepted or declined before submission."
            )
        members = registration.participants.filter(status="accepted")
        if members.filter(
            Q(user__is_active=False) | ~Q(user__status="active")
        ).exists():
            raise Conflict(
                "A team member is inactive; contact the challenge administrator."
            )
        if ChallengeSubmission.objects.filter(registration=registration).exists():
            raise Conflict(
                "This registration already has an immutable final submission."
            )
        documents = list(
            Document.objects.filter(
                pk__in=values["document_ids"], owner=request.user, state="completed"
            )
        )
        if len(documents) != len(values["document_ids"]) or any(
            not scan_cleared(doc) for doc in documents
        ):
            raise ValidationError("Attachments must be owned, processed and scanned.")
        if sum(doc.size for doc in documents) > 40 * 1024 * 1024:
            raise ValidationError("Total attachments cannot exceed 40 MiB.")
        row = ChallengeSubmission.objects.create(
            registration=registration,
            owner=request.user,
            request_id=values["request_id"],
            payload_hash=signature,
            text=values["text"],
            links=values["links"],
            snapshot={
                "challenge_title": challenge.title,
                "challenge_revision": challenge.revision,
                "rubric": challenge.rubric,
                "certificate_pass_percent": challenge.certificate_pass_percent,
                "participants": [str(item.user_id) for item in members],
                "documents": [
                    {"id": str(doc.pk), "generation": str(doc.generation)}
                    for doc in documents
                ],
            },
        )
        row.documents.set(documents)
        audit(request.user, "challenge.submit", row)
        return Response(ChallengeSubmissionSerializer(row).data, status=201)


class ChallengeSubmissionViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = ChallengeSubmission.objects.none()
    serializer_class = ChallengeSubmissionSerializer

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return self.queryset
        qs = ChallengeSubmission.objects.all().select_related("registration__challenge")
        if IsAcademyAdmin().has_permission(self.request, self):
            return qs
        if not IsContentReviewer().has_permission(self.request, self):
            return qs.filter(
                registration__participants__user=self.request.user,
                registration__participants__status="accepted",
            ).distinct()
        return qs.filter(
            Q(registration__challenge__reviewers=self.request.user)
            | Q(
                registration__participants__user=self.request.user,
                registration__participants__status="accepted",
            )
        ).distinct()

    @extend_schema(
        parameters=[
            OpenApiParameter("document_id", OpenApiTypes.UUID, OpenApiParameter.PATH)
        ],
        responses={(200, "application/octet-stream"): bytes},
    )
    @action(
        detail=True,
        methods=["get"],
        url_path=r"documents/(?P<document_id>[^/.]+)/download",
    )
    def download_document(self, request, pk=None, document_id=None):
        row = self.get_object()
        doc_id = serializers.UUIDField().run_validation(document_id)
        if not source_valid(row):
            raise Http404("Submission artifact unavailable.")
        document = get_object_or_404(row.documents, pk=doc_id)
        try:
            stream = private_storage().open(document.storage_key, "rb")
        except FileNotFoundError:
            raise Http404("Submission artifact unavailable.") from None
        response = FileResponse(
            stream,
            as_attachment=True,
            filename=document.name,
            content_type="application/octet-stream",
        )
        response["Cache-Control"] = "private, no-store"
        response["X-Content-Type-Options"] = "nosniff"
        return response

    @extend_schema(
        request=ChallengeReviewInputSerializer, responses=ChallengeSubmissionSerializer
    )
    @action(detail=True, methods=["post"])
    @transaction.atomic
    def reviews(self, request, pk=None):
        if not IsContentReviewer().has_permission(request, self):
            raise PermissionDenied("A platform challenge reviewer is required.")
        lock_catalogue(request.user)
        row = self.get_object()
        challenge = row.registration.challenge
        if (
            not IsAcademyAdmin().has_permission(request, self)
            and not challenge.reviewers.filter(pk=request.user.pk).exists()
        ):
            raise PermissionDenied("This challenge is not assigned to you for review.")
        if (
            request.user.pk == challenge.author_id
            or str(request.user.pk) in row.snapshot["participants"]
        ):
            raise PermissionDenied("Independent review is required.")
        s = ChallengeReviewInputSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        values = s.validated_data
        signature = fingerprint({"submission_id": row.pk, **values})
        old = ChallengeReview.objects.filter(
            reviewer=request.user, request_id=values["request_id"]
        ).first()
        if old:
            if old.payload_hash != signature:
                raise Conflict("Review key was already used.")
            return Response(self.get_serializer(row).data)
        if challenge.status == "cancelled" or not source_valid(row):
            raise Conflict("Challenge or submission attachments are unavailable.")
        if ChallengeReview.objects.filter(submission=row).exists():
            raise Conflict("This submission already has an immutable review.")
        rubric = row.snapshot["rubric"]
        if set(values["rubric_scores"]) != {criterion["key"] for criterion in rubric}:
            raise ValidationError(
                "Scores must match every published rubric criterion exactly."
            )
        score = (
            sum(
                Decimal(values["rubric_scores"][item["key"]]) * item["weight"]
                for item in rubric
            )
            / 100
        ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        review = ChallengeReview.objects.create(
            submission=row,
            reviewer=request.user,
            request_id=values["request_id"],
            payload_hash=signature,
            rubric_scores=values["rubric_scores"],
            score_percent=score,
            feedback=values["feedback"],
        )
        if score >= row.snapshot["certificate_pass_percent"]:
            ChallengeCertificate.objects.bulk_create(
                [
                    ChallengeCertificate(review=review, participant=person)
                    for person in row.registration.participants.filter(
                        status="accepted"
                    )
                ]
            )
        audit(request.user, "challenge.review", row, {"review_id": str(review.pk)})
        return Response(self.get_serializer(row).data)

    @extend_schema(responses=OpenApiTypes.OBJECT)
    @action(detail=True, methods=["get"])
    def certificate(self, request, pk=None):
        row = self.get_object()
        certificate = get_object_or_404(
            ChallengeCertificate.objects.select_related("review", "participant__user"),
            review__submission=row,
            participant__user=request.user,
        )
        if row.registration.challenge.status == "cancelled" or not source_valid(row):
            raise Conflict("Certificate source is unavailable.")
        payload = {
            "certificate_id": str(certificate.pk),
            "student_name": certificate.participant.user.full_name,
            "challenge": row.snapshot["challenge_title"],
            "score_percent": str(certificate.review.score_percent),
            "issued_at": certificate.created_at.isoformat(),
            "assurance": "Platform-issued challenge completion; not a proctored or external accreditation.",
        }
        if request.query_params.get("download") == "pdf":
            return export_file(payload, "pdf", "challenge-certificate")
        return Response(payload)
