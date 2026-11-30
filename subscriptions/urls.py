from rest_framework.routers import SimpleRouter

from .views import (
    CreditViewSet,
    PaymentAdminViewSet,
    PlanAdminViewSet,
    PlanViewSet,
    SubscriptionAdminViewSet,
    SubscriptionViewSet,
)

router = SimpleRouter(trailing_slash=False)
router.register("plans", PlanViewSet, basename="plan")
router.register("admin/plans", PlanAdminViewSet, basename="plan-admin")
router.register("subscriptions", SubscriptionViewSet, basename="subscription")
router.register(
    "admin/subscriptions", SubscriptionAdminViewSet, basename="subscription-admin"
)
router.register("credits", CreditViewSet, basename="credit")
router.register("admin/payments", PaymentAdminViewSet, basename="payment-admin")
urlpatterns = router.urls
