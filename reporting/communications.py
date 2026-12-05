import hashlib
import hmac
from datetime import timedelta

from django.conf import settings
from django.core.mail import EmailMessage
from django.db import transaction
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import User
from ai_tutor.services import Conflict
from common.permissions import IsAcademyAdmin
from coursework.services import fingerprint
from skills.graph import lock_catalogue
from universities.models import Institution, InstitutionMembership

from .models import (
    Announcement,
    EmailCallback,
    EmailDelivery,
    Notification,
    NotificationPreference,
)
from .notifications import visible_notifications
from .services import audit


class PreferenceSerializer(serializers.ModelSerializer):
    class Meta:
        model = NotificationPreference
        exclude = ["id", "owner", "created_at", "updated_at"]


class NotificationPreferencesView(APIView):
    serializer_class = PreferenceSerializer

    def get(self, request):
        row, _ = NotificationPreference.objects.get_or_create(owner=request.user)
        return Response(PreferenceSerializer(row).data)

    @transaction.atomic
    def patch(self, request):
        User.objects.select_for_update().get(pk=request.user.pk)
        row, _ = NotificationPreference.objects.get_or_create(owner=request.user)
        s = PreferenceSerializer(row, data=request.data, partial=True)
        s.is_valid(raise_exception=True)
        if s.validated_data.get("revision") != row.revision:
            raise Conflict("Provide the current notification preference revision.")
        s.save(revision=row.revision + 1)
        audit(request.user, "notification.preferences.update", row)
        return Response(s.data)


class AnnouncementInputSerializer(serializers.Serializer):
    request_id = serializers.UUIDField()
    institution_id = serializers.UUIDField(required=False)
    segment = serializers.ChoiceField(choices=["all", "student", "professor"])
    title = serializers.CharField(max_length=200)
    body = serializers.CharField(max_length=10000)
    expires_at = serializers.DateTimeField()


class AnnouncementSerializer(serializers.ModelSerializer):
    class Meta:
        model = Announcement
        exclude = ["payload_hash"]
        read_only_fields = [field.name for field in Announcement._meta.fields]


class AnnouncementViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [IsAcademyAdmin]
    serializer_class = AnnouncementSerializer
    queryset = Announcement.objects.all()

    @extend_schema(
        request=AnnouncementInputSerializer, responses=AnnouncementSerializer
    )
    @transaction.atomic
    def create(self, request):
        lock_catalogue(request.user)
        s = AnnouncementInputSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        values = s.validated_data
        signature = fingerprint(values)
        old = Announcement.objects.filter(request_id=values["request_id"]).first()
        if old:
            if old.author_id != request.user.pk or old.payload_hash != signature:
                raise Conflict("Announcement request key already used.")
            return Response(self.get_serializer(old).data)
        if (
            not timezone.now()
            < values["expires_at"]
            <= timezone.now() + timedelta(days=90)
        ):
            raise ValidationError(
                "Announcement expiry must be within the next 90 days."
            )
        if values.get("institution_id"):
            from rest_framework.generics import get_object_or_404

            get_object_or_404(Institution, pk=values["institution_id"], status="active")
        row = Announcement.objects.create(
            author=request.user, payload_hash=signature, **values
        )
        audit(request.user, "announcement.create", row)
        return Response(self.get_serializer(row).data, status=201)

    @action(detail=True, methods=["post"])
    @transaction.atomic
    def revoke(self, request, pk=None):
        lock_catalogue(request.user)
        row = self.get_object()
        row.state = "revoked"
        row.save(update_fields=["state", "updated_at"])
        audit(request.user, "announcement.revoke", row)
        return Response(self.get_serializer(row).data)


@transaction.atomic
def publish_announcement(row_id):
    row = Announcement.objects.select_for_update().get(pk=row_id)
    if row.state != "queued":
        return
    if row.expires_at <= timezone.now() or (
        row.institution_id and row.institution.status != "active"
    ):
        row.state = "failed"
        row.save(update_fields=["state", "updated_at"])
        return
    recipients = User.objects.filter(is_active=True, status="active")
    memberships = InstitutionMembership.objects.filter(
        status="active", institution__status="active"
    )
    if row.institution_id:
        memberships = memberships.filter(institution_id=row.institution_id)
        recipients = recipients.filter(pk__in=memberships.values("user_id"))
    if row.segment == "professor":
        recipients = recipients.filter(
            pk__in=memberships.filter(role="faculty").values("user_id")
        )
    elif row.segment == "student":
        recipients = (
            recipients.filter(
                pk__in=memberships.filter(role="student").values("user_id")
            )
            if row.institution_id
            else recipients.filter(groups__name="student")
        )
    ids = list(recipients.distinct().values_list("pk", flat=True)[:10001])
    if len(ids) > 10000:
        row.state = "failed"
        row.save(update_fields=["state", "updated_at"])
        return
    Notification.objects.bulk_create(
        [
            Notification(
                owner_id=pk,
                kind="announcement",
                title=row.title,
                body=row.body,
                announcement=row,
                expires_at=row.expires_at,
                deduplication_key=f"announcement:{row.pk}",
            )
            for pk in ids
        ],
        ignore_conflicts=True,
    )
    row.state, row.recipient_count = "published", len(ids)
    row.save(update_fields=["state", "recipient_count", "updated_at"])


def queue_notification_emails():
    # Only recent durable notifications, and only explicit email opt-ins.
    rows = (
        Notification.objects.filter(
            created_at__gte=timezone.now() - timedelta(days=2),
            email_delivery__isnull=True,
            owner__is_active=True,
            owner__status="active",
            owner__email_verified=True,
        )
        .select_related("owner")
        .order_by("created_at")[:1000]
    )
    for row in rows:
        preference = NotificationPreference.objects.filter(owner=row.owner).first()
        enabled = preference and (
            preference.email_announcements
            if row.kind == "announcement"
            else preference.email_reminders
        )
        if (
            enabled
            and visible_notifications(row.owner, respect_preferences=False)
            .filter(pk=row.pk)
            .exists()
        ):
            EmailDelivery.objects.get_or_create(notification=row)


def send_email_delivery(delivery_id):
    with transaction.atomic():
        row = (
            EmailDelivery.objects.select_for_update()
            .select_related("notification__owner")
            .get(pk=delivery_id)
        )
        if row.state not in ["pending", "failed"] or row.attempts >= 5:
            return
        if row.lease_until and row.lease_until > timezone.now():
            return
        owner = row.notification.owner
        preference = NotificationPreference.objects.filter(owner=owner).first()
        allowed = preference and (
            preference.email_announcements
            if row.notification.kind == "announcement"
            else preference.email_reminders
        )
        if (
            not allowed
            or not owner.is_active
            or not owner.email_verified
            or EmailDelivery.objects.filter(
                recipient=owner.email, state__in=["bounced", "complained"]
            ).exists()
            or not visible_notifications(owner, respect_preferences=False)
            .filter(pk=row.notification_id)
            .exists()
        ):
            row.state = "suppressed"
            row.save(update_fields=["state", "updated_at"])
            return
        row.state, row.recipient = "sending", owner.email
        row.lease_until = timezone.now() + timedelta(minutes=5)
        row.attempts += 1
        row.save()
    try:
        message = EmailMessage(
            row.notification.title,
            row.notification.body,
            settings.DEFAULT_FROM_EMAIL,
            [row.recipient],
            headers={
                "X-Swarn-Delivery-ID": str(row.pk),
                "Message-ID": f"<{row.pk}@notifications.swarn-bharat.invalid>",
            },
        )
        if message.send(fail_silently=False) != 1:
            raise RuntimeError("delivery_not_accepted")
        EmailDelivery.objects.filter(pk=row.pk, state="sending").update(
            state="accepted", lease_until=None, error_code=""
        )
    except Exception:  # noqa: BLE001 - Record sanitized integration failures; never expose provider credentials.
        EmailDelivery.objects.filter(pk=row.pk, state="sending").update(
            state="failed",
            lease_until=timezone.now() + timedelta(minutes=min(2**row.attempts, 60)),
            error_code="smtp_unavailable",
        )


class EmailCallbackInputSerializer(serializers.Serializer):
    event_id = serializers.UUIDField()
    delivery_id = serializers.UUIDField()
    timestamp = serializers.IntegerField()
    status = serializers.ChoiceField(choices=["delivered", "bounced", "complained"])


class EmailDeliverySerializer(serializers.ModelSerializer):
    class Meta:
        model = EmailDelivery
        fields = ["id", "notification", "state", "attempts", "error_code", "created_at", "updated_at"]
        read_only_fields = fields


class EmailDeliveryViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [IsAcademyAdmin]
    serializer_class = EmailDeliverySerializer
    queryset = EmailDelivery.objects.order_by("-created_at", "id")


class EmailDeliveryCallbackView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    serializer_class = EmailCallbackInputSerializer

    @transaction.atomic
    def post(self, request):
        if not settings.EMAIL_CALLBACK_SECRET:
            from accounts.services import DeliveryUnavailable

            raise DeliveryUnavailable()
        raw = request.body
        if len(raw) > 8192:
            raise ValidationError("Callback body too large.")
        expected = hmac.new(
            settings.EMAIL_CALLBACK_SECRET.encode(), raw, hashlib.sha256
        ).hexdigest()
        if not hmac.compare_digest(
            expected, request.headers.get("X-Swarn-Signature", "")
        ):
            raise PermissionDenied("Invalid email callback signature.")
        s = EmailCallbackInputSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        values = s.validated_data
        digest = hashlib.sha256(raw).hexdigest()
        old = EmailCallback.objects.filter(event_id=values["event_id"]).first()
        if old:
            if old.payload_hash != digest:
                raise Conflict("Callback event ID was reused.")
            return Response({"received": True})
        if abs(timezone.now().timestamp() - values["timestamp"]) > 300:
            raise PermissionDenied("Callback timestamp is stale.")
        from rest_framework.generics import get_object_or_404

        row = get_object_or_404(
            EmailDelivery.objects.select_for_update(), pk=values["delivery_id"]
        )
        if row.state in ["pending", "suppressed"]:
            raise Conflict("This email has not been dispatched.")
        rank = {"accepted": 1, "delivered": 2, "bounced": 3, "complained": 4}
        if rank.get(values["status"], 0) > rank.get(row.state, 0):
            row.state = values["status"]
            row.save(update_fields=["state", "updated_at"])
        EmailCallback.objects.create(
            event_id=values["event_id"],
            payload_hash=digest,
            delivery=row,
            status=values["status"],
        )
        return Response({"received": True})
