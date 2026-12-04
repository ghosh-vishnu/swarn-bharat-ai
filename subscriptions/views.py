from django.contrib.auth import get_user_model
from django.db import transaction
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from common.permissions import IsAcademyAdmin
from reporting.services import audit

from .models import CreditTransaction, Payment, Plan, Subscription
from .serializers import (
    CreditSerializer,
    GrantSerializer,
    PaymentSerializer,
    PlanSelectionSerializer,
    PlanSerializer,
    RenewalSerializer,
    SubscriptionSerializer,
)
from .services import activate, quota_summary


class PlanViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = PlanSerializer
    queryset = Plan.objects.filter(is_active=True, price__isnull=False).order_by(
        "name", "id"
    )

    def get_queryset(self):
        subject_id = self.request.query_params.get("subject")
        if not subject_id:
            return self.queryset.none()
        subject_id = serializers.UUIDField().run_validation(subject_id)
        return self.queryset.filter(
            subject_id=subject_id, subject__is_active=True
        ).select_related("subject")


class PlanAdminViewSet(viewsets.ModelViewSet):
    permission_classes = [IsAcademyAdmin]
    serializer_class = PlanSerializer
    queryset = Plan.objects.select_related("subject").all().order_by("name", "id")

    @transaction.atomic
    def perform_create(self, serializer):
        plan = serializer.save()
        audit(self.request.user, "plan.create", plan)

    @transaction.atomic
    def perform_update(self, serializer):
        was_unassigned = serializer.instance.subject_id is None
        plan = serializer.save()
        if was_unassigned and plan.subject_id:
            Subscription.objects.filter(plan=plan, subject__isnull=True).update(
                subject_id=plan.subject_id
            )
        audit(self.request.user, "plan.update", plan)

    @transaction.atomic
    def perform_destroy(self, instance):
        instance.is_active = False
        instance.save()
        audit(self.request.user, "plan.deactivate", instance)


class SubscriptionViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = SubscriptionSerializer
    queryset = Subscription.objects.all()

    def get_queryset(self):
        return Subscription.objects.filter(user=self.request.user).order_by(
            "-created_at", "-id"
        )

    @extend_schema(
        request=PlanSelectionSerializer, responses={201: SubscriptionSerializer}
    )
    def create(self, request):
        from .services import request_subscription

        s = PlanSelectionSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        plan = get_object_or_404(
            Plan,
            pk=s.validated_data["plan_id"],
            is_active=True,
            subject__is_active=True,
            price__isnull=False,
        )
        return Response(
            SubscriptionSerializer(request_subscription(request.user, plan)).data,
            status=201,
        )

    @action(detail=False, methods=["get"])
    def current(self, request):
        subject_id = request.query_params.get("subject")
        if subject_id:
            subject_id = serializers.UUIDField().run_validation(subject_id)
        return Response(quota_summary(request.user, subject_id))

    @action(detail=True, methods=["post"])
    @transaction.atomic
    def cancel(self, request, pk=None):
        get_user_model().objects.select_for_update().get(pk=request.user.pk)
        sub = get_object_or_404(
            Subscription.objects.select_for_update(), user=request.user, pk=pk
        )
        sub.cancel_at_end = True
        if sub.status == "pending":
            sub.status = "cancelled"
        sub.save()
        audit(request.user, "subscription.cancel_at_end", sub)
        return Response(SubscriptionSerializer(sub).data)


class SubscriptionAdminViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [IsAcademyAdmin]
    serializer_class = SubscriptionSerializer
    queryset = Subscription.objects.select_related("user", "plan").order_by(
        "-created_at", "-id"
    )

    @extend_schema(request=GrantSerializer, responses={201: SubscriptionSerializer})
    def create(self, request):
        s = GrantSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        user = get_object_or_404(get_user_model(), pk=s.validated_data["user_id"])
        plan = get_object_or_404(Plan, pk=s.validated_data["plan_id"])
        return Response(
            SubscriptionSerializer(
                activate(request.user, user, plan, s.validated_data["promotional"])
            ).data,
            status=201,
        )

    @action(detail=True, methods=["post"])
    @transaction.atomic
    def suspend(self, request, pk=None):
        original = self.get_object()
        get_user_model().objects.select_for_update().get(pk=original.user_id)
        sub = Subscription.objects.select_for_update().get(pk=original.pk)
        sub.status = "suspended"
        sub.save()
        audit(request.user, "subscription.suspend", sub)
        return Response(SubscriptionSerializer(sub).data)

    @extend_schema(request=RenewalSerializer, responses=SubscriptionSerializer)
    @action(detail=True, methods=["post"])
    @transaction.atomic
    def reconcile_payment(self, request, pk=None):
        # Manual, privileged reconciliation only. No public endpoint can assert payment success.
        s = RenewalSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        from .services import reconcile_payment

        sub = reconcile_payment(request.user, self.get_object().pk, s.validated_data)
        return Response(SubscriptionSerializer(sub).data)


class CreditViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = CreditSerializer
    queryset = CreditTransaction.objects.all()

    def get_queryset(self):
        return CreditTransaction.objects.filter(user=self.request.user).order_by(
            "-created_at", "-id"
        )


class PaymentAdminViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [IsAcademyAdmin]
    serializer_class = PaymentSerializer
    queryset = Payment.objects.order_by("-created_at", "-id")
