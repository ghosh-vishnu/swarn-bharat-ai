import hashlib
import hmac

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.generics import get_object_or_404
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import User
from ai_tutor.services import Conflict
from common.permissions import IsAcademyAdmin
from operations.policy import platform_policy
from reporting.services import audit
from universities.reports import export_file

from . import gateway
from .models import (
    CreditPack,
    CreditPricing,
    Invoice,
    Payment,
    PurchaseOrder,
    TrialAllocation,
    WalletEntry,
)
from .payments import (
    apply_verified_payment,
    bind_order,
    checkout,
    process_webhook,
    validate_payment,
)
from .payments import fulfill as fulfill_order
from .serializers import PaymentSerializer
from .services import FEATURES
from .wallet import claim_trial, grant_credits, wallet_summary


class CreditPackSerializer(serializers.ModelSerializer):
    credits = serializers.IntegerField(min_value=1, max_value=10000000)
    price = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=1)
    validity_days = serializers.IntegerField(
        min_value=1, max_value=3650, allow_null=True, required=False
    )

    class Meta:
        model = CreditPack
        fields = "__all__"
        read_only_fields = ["id", "created_at", "updated_at"]

    def validate_currency(self, value):
        if value != "INR":
            raise ValidationError(
                "Only INR credit packs are supported by this gateway integration."
            )
        return value


class CreditPackViewSet(viewsets.ModelViewSet):
    serializer_class = CreditPackSerializer
    queryset = CreditPack.objects.all()
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def get_permissions(self):
        if self.action in ["create", "partial_update", "destroy"]:
            return [IsAcademyAdmin()]
        return super().get_permissions()

    def get_queryset(self):
        return (
            self.queryset
            if IsAcademyAdmin().has_permission(self.request, self)
            else self.queryset.filter(is_active=True)
        )

    @transaction.atomic
    def perform_create(self, serializer):
        audit(self.request.user, "credit_pack.create", serializer.save())

    @transaction.atomic
    def perform_update(self, serializer):
        audit(self.request.user, "credit_pack.update", serializer.save())

    @transaction.atomic
    def perform_destroy(self, instance):
        instance.is_active = False
        instance.save(update_fields=["is_active", "updated_at"])
        audit(self.request.user, "credit_pack.deactivate", instance)


class CreditPricingSerializer(serializers.ModelSerializer):
    feature = serializers.ChoiceField(choices=sorted(FEATURES))
    units_per_operation = serializers.IntegerField(min_value=1, max_value=10000)

    class Meta:
        model = CreditPricing
        fields = "__all__"
        read_only_fields = ["id", "created_at", "updated_at"]


class CreditPricingViewSet(viewsets.ModelViewSet):
    permission_classes = [IsAcademyAdmin]
    serializer_class = CreditPricingSerializer
    queryset = CreditPricing.objects.order_by("feature")
    http_method_names = ["get", "post", "patch", "head", "options"]

    def perform_create(self, serializer):
        audit(self.request.user, "credit_pricing.create", serializer.save())

    def perform_update(self, serializer):
        audit(self.request.user, "credit_pricing.update", serializer.save())


class WalletEntrySerializer(serializers.ModelSerializer):
    class Meta:
        model = WalletEntry
        exclude = ["wallet"]
        read_only_fields = [field.name for field in WalletEntry._meta.fields]


class WalletView(APIView):
    serializer_class = WalletEntrySerializer

    @extend_schema(responses=OpenApiTypes.OBJECT)
    def get(self, request):
        return Response(wallet_summary(request.user))


class WalletLedgerViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = WalletEntrySerializer
    queryset = WalletEntry.objects.none()

    def get_queryset(self):
        return WalletEntry.objects.filter(
            wallet__user=self.request.user
        ).select_related("grant")


class CreditEstimateQuerySerializer(serializers.Serializer):
    feature = serializers.ChoiceField(choices=sorted(FEATURES))
    units = serializers.IntegerField(min_value=1, max_value=100, default=1)


class CreditEstimateView(APIView):
    serializer_class = CreditEstimateQuerySerializer

    @extend_schema(
        parameters=[CreditEstimateQuerySerializer], responses=OpenApiTypes.OBJECT
    )
    def get(self, request):
        s = CreditEstimateQuerySerializer(data=request.query_params)
        s.is_valid(raise_exception=True)
        rate = CreditPricing.objects.filter(feature=s.validated_data["feature"]).first()
        units = (
            rate.units_per_operation if rate else platform_policy().default_credit_rate
        ) * s.validated_data["units"]
        return Response(
            {
                "feature": s.validated_data["feature"],
                "estimated_credits": units,
                "enabled": rate.is_active if rate else True,
                "pricing_method": "fixed_credits_per_feature_operation",
                "wallet_enforced": settings.CREDIT_WALLET_ENFORCED,
                "limitations": [
                    "Provider monetary/token costs are separately recorded in AI usage; credits use the published operation rate."
                ],
            }
        )


class TrialSerializer(serializers.ModelSerializer):
    class Meta:
        model = TrialAllocation
        fields = ["id", "segment", "grant", "entitlements", "created_at"]
        read_only_fields = fields


class TrialClaimView(APIView):
    serializer_class = TrialSerializer

    def get(self, request):
        row = TrialAllocation.objects.filter(user=request.user).first()
        return Response(
            {
                "allocated": row is not None,
                "trial": TrialSerializer(row).data if row else None,
                "credits": 50,
            }
        )

    @extend_schema(request=None, responses=TrialSerializer)
    def post(self, request):
        return Response(TrialSerializer(claim_trial(request.user)).data)


class AdminCreditGrantSerializer(serializers.Serializer):
    user_id = serializers.UUIDField()
    request_id = serializers.UUIDField()
    credits = serializers.IntegerField(min_value=1, max_value=10000000)
    kind = serializers.ChoiceField(choices=["promotion", "adjustment"])
    expires_at = serializers.DateTimeField(required=False)
    reason = serializers.CharField(max_length=1000)


class AdminCreditGrantView(APIView):
    permission_classes = [IsAcademyAdmin]
    serializer_class = AdminCreditGrantSerializer

    def post(self, request):
        s = AdminCreditGrantSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        values = s.validated_data
        user = get_object_or_404(User, pk=values["user_id"])
        expires = values.get("expires_at")
        if expires and expires <= timezone.now():
            raise ValidationError("Grant expiry must be in the future.")
        row = grant_credits(
            user,
            values["credits"],
            values["kind"],
            f"admin:{request.user.pk}:{values['request_id']}",
            expires_at=expires,
            actor=request.user,
            metadata={"reason": values["reason"]},
        )
        return Response({"grant_id": str(row.pk), "wallet": wallet_summary(user)})


class CheckoutInputSerializer(serializers.Serializer):
    request_id = serializers.UUIDField()
    plan_id = serializers.UUIDField(required=False)
    pack_id = serializers.UUIDField(required=False)

    def validate(self, attrs):
        if ("plan_id" in attrs) == ("pack_id" in attrs):
            raise ValidationError("Select exactly one plan or credit pack.")
        return attrs


class PurchaseOrderSerializer(serializers.ModelSerializer):
    checkout_key_id = serializers.SerializerMethodField()

    class Meta:
        model = PurchaseOrder
        exclude = ["payload_hash", "user"]
        read_only_fields = [field.name for field in PurchaseOrder._meta.fields]

    def get_checkout_key_id(self, obj) -> str:
        return settings.RAZORPAY_KEY_ID


class PurchaseOrderViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = PurchaseOrderSerializer
    queryset = PurchaseOrder.objects.none()

    def get_queryset(self):
        return PurchaseOrder.objects.filter(user=self.request.user)

    @extend_schema(request=CheckoutInputSerializer, responses=PurchaseOrderSerializer)
    def create(self, request):
        s = CheckoutInputSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        return Response(
            self.get_serializer(checkout(request.user, s.validated_data)).data,
            status=201,
        )


class AdminOrderViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [IsAcademyAdmin]
    serializer_class = PurchaseOrderSerializer
    queryset = PurchaseOrder.objects.all()

    @extend_schema(request=OpenApiTypes.OBJECT, responses=PurchaseOrderSerializer)
    @action(detail=True, methods=["post"])
    def fulfill(self, request, pk=None):
        reason = serializers.CharField(max_length=1000).run_validation(
            request.data.get("reason")
        )
        row = self.get_object()
        payment = get_object_or_404(
            Payment, order=row, status="paid", refunded_amount=0
        )
        entity = gateway.fetch_payment(payment.external_reference)
        with transaction.atomic():
            list(
                User.objects.select_for_update()
                .filter(pk__in={row.user_id, request.user.pk})
                .order_by("id")
            )
            row = PurchaseOrder.objects.select_related("user", "plan", "pack").get(
                pk=row.pk
            )
            payment.refresh_from_db()
            if (
                row.state != "review_required"
                or row.error_code == "duplicate_order_payment"
            ):
                raise Conflict(
                    "Only held, uniquely paid orders can be fulfilled through this action."
                )
            validate_payment(entity, row)
            if (
                entity.get("id") != payment.external_reference
                or entity.get("amount_refunded", 0)
                or payment.refunded_amount
            ):
                raise Conflict(
                    "Refunded or mismatched payments require financial reconciliation."
                )
            fulfill_order(row, payment)
            if row.state != "paid":
                raise Conflict(
                    "Account or subscription conflicts still prevent fulfilment."
                )
            audit(request.user, "payment_order.held.fulfilled", row, {"reason": reason})
        return Response(self.get_serializer(row).data)

    @extend_schema(request=None, responses=PurchaseOrderSerializer)
    @action(detail=True, methods=["post"])
    def recover(self, request, pk=None):
        row = self.get_object()
        if row.provider_order_id:
            return Response(self.get_serializer(row).data)
        if (timezone.now() - row.created_at).total_seconds() < 120:
            raise Conflict(
                "Wait for the in-flight order request to complete before reconciliation."
            )
        responses = gateway.recover_order(row)
        if len(responses) != 1:
            raise Conflict(
                "No unique provider order was found; manual gateway reconciliation is required."
            )
        with transaction.atomic():
            User.objects.select_for_update().get(pk=row.user_id)
            row.refresh_from_db()
            if row.provider_order_id is None:
                bind_order(row, responses[0])
            audit(request.user, "payment_order.recovered", row)
        return Response(self.get_serializer(row).data)


class PaymentVerifySerializer(serializers.Serializer):
    razorpay_order_id = serializers.CharField(max_length=100)
    razorpay_payment_id = serializers.CharField(max_length=100)
    razorpay_signature = serializers.CharField(max_length=64, min_length=64)


class PaymentVerifyView(APIView):
    serializer_class = PaymentVerifySerializer

    @extend_schema(request=PaymentVerifySerializer, responses=PurchaseOrderSerializer)
    def post(self, request):
        if not settings.RAZORPAY_KEY_SECRET:
            raise gateway.GatewayUnavailable()
        s = PaymentVerifySerializer(data=request.data)
        s.is_valid(raise_exception=True)
        values = s.validated_data
        order = get_object_or_404(
            PurchaseOrder,
            user=request.user,
            provider_order_id=values["razorpay_order_id"],
        )
        expected = hmac.new(
            settings.RAZORPAY_KEY_SECRET.encode(),
            f"{order.provider_order_id}|{values['razorpay_payment_id']}".encode(),
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(expected, values["razorpay_signature"]):
            raise PermissionDenied("Invalid checkout signature.")
        entity = gateway.fetch_payment(values["razorpay_payment_id"])
        if (
            entity.get("id") != values["razorpay_payment_id"]
            or entity.get("order_id") != order.provider_order_id
        ):
            raise ValidationError("Payment identity mismatch.")
        return Response(PurchaseOrderSerializer(apply_verified_payment(entity)).data)


class PaymentWebhookView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    serializer_class = PaymentVerifySerializer

    @extend_schema(request=OpenApiTypes.OBJECT, responses=OpenApiTypes.OBJECT)
    def post(self, request):
        process_webhook(
            request.body,
            request.headers.get("X-Razorpay-Signature"),
            request.headers.get("X-Razorpay-Event-Id"),
        )
        return Response({"received": True})


class InvoiceSerializer(serializers.ModelSerializer):
    refunded_amount = serializers.DecimalField(
        source="payment.refunded_amount",
        max_digits=12,
        decimal_places=2,
        read_only=True,
    )

    class Meta:
        model = Invoice
        fields = [
            "id",
            "number",
            "payment",
            "snapshot",
            "created_at",
            "refunded_amount",
        ]
        read_only_fields = fields


class InvoiceViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = InvoiceSerializer
    queryset = Invoice.objects.none()

    def get_queryset(self):
        return Invoice.objects.filter(user=self.request.user).select_related("payment")

    @extend_schema(responses={(200, "application/pdf"): bytes})
    @action(detail=True, methods=["get"])
    def download(self, request, pk=None):
        row = self.get_object()
        return export_file(
            {
                "number": row.number,
                **row.snapshot,
                "refunded_amount": str(row.payment.refunded_amount),
            },
            "pdf",
            "payment-receipt",
        )


class PaymentHistoryViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = PaymentSerializer
    queryset = Payment.objects.none()

    def get_queryset(self):
        return self.queryset.model.objects.filter(
            Q(order__user=self.request.user) | Q(subscription__user=self.request.user)
        ).order_by("-created_at", "id")
