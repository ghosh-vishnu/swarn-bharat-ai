from rest_framework import serializers

from .models import CreditTransaction, Payment, Plan, Subscription
from .services import validate_entitlements


class PlanSerializer(serializers.ModelSerializer):
    included_credits = serializers.IntegerField(min_value=0, max_value=10000000, required=False)
    class Meta:
        model = Plan
        fields = "__all__"

    def validate_entitlements(self, value):
        return validate_entitlements(value)

    def validate(self, attrs):
        subject = attrs.get("subject", getattr(self.instance, "subject", None))
        if subject is None:
            raise serializers.ValidationError(
                {"subject": "Every plan must belong to a learning domain."}
            )
        if not subject.is_active:
            raise serializers.ValidationError(
                {"subject": "Plans can only be assigned to active domains."}
            )
        if (
            self.instance
            and self.instance.subject_id
            and self.instance.subject_id != subject.pk
        ):
            raise serializers.ValidationError(
                {"subject": "A plan's domain cannot change after it is created."}
            )
        price = attrs.get("price", getattr(self.instance, "price", None))
        currency = attrs.get("currency", getattr(self.instance, "currency", ""))
        if price is not None and (
            len(currency) != 3 or not currency.isalpha() or not currency.isupper()
        ):
            raise serializers.ValidationError(
                "Price requires a three-letter uppercase currency."
            )
        if attrs.get("duration_days", getattr(self.instance, "duration_days", 0)) < 1:
            raise serializers.ValidationError("Plan duration must be positive.")
        return attrs


class SubscriptionSerializer(serializers.ModelSerializer):
    subject = serializers.UUIDField(source='subject_id', read_only=True, allow_null=True)
    class Meta:
        model = Subscription
        fields = "__all__"
        read_only_fields = [f.name for f in Subscription._meta.fields]


class GrantSerializer(serializers.Serializer):
    user_id = serializers.UUIDField()
    plan_id = serializers.UUIDField()
    promotional = serializers.BooleanField(default=False)


class PlanSelectionSerializer(serializers.Serializer):
    plan_id = serializers.UUIDField()


class RenewalSerializer(serializers.Serializer):
    external_reference = serializers.CharField(max_length=200)
    amount = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=0)
    currency = serializers.CharField(max_length=3, min_length=3)


class CreditSerializer(serializers.ModelSerializer):
    class Meta:
        model = CreditTransaction
        fields = "__all__"


class PaymentSerializer(serializers.ModelSerializer):
    class Meta:
        model = Payment
        fields = "__all__"
