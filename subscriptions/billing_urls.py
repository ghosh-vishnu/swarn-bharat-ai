from django.urls import path
from rest_framework.routers import SimpleRouter

from .billing_api import (
    AdminCreditGrantView,
    AdminOrderViewSet,
    CreditEstimateView,
    CreditPackViewSet,
    CreditPricingViewSet,
    InvoiceViewSet,
    PaymentHistoryViewSet,
    PaymentVerifyView,
    PaymentWebhookView,
    PurchaseOrderViewSet,
    TrialClaimView,
    WalletLedgerViewSet,
    WalletView,
)

router = SimpleRouter(trailing_slash=False)
router.register("credit-packs", CreditPackViewSet, basename="credit-pack")
router.register("admin/credit-pricing", CreditPricingViewSet, basename="credit-pricing")
router.register("wallet/ledger", WalletLedgerViewSet, basename="wallet-ledger")
router.register("payments/orders", PurchaseOrderViewSet, basename="purchase-order")
router.register(
    "admin/payment-orders", AdminOrderViewSet, basename="admin-purchase-order"
)
router.register("payments", PaymentHistoryViewSet, basename="payment-history")
router.register("invoices", InvoiceViewSet, basename="invoice")
urlpatterns = [
    path("wallet", WalletView.as_view()),
    path("credits/estimate", CreditEstimateView.as_view()),
    path("trials", TrialClaimView.as_view()),
    path("admin/credit-grants", AdminCreditGrantView.as_view()),
    path("payments/verify", PaymentVerifyView.as_view()),
    path("payments/webhook", PaymentWebhookView.as_view()),
] + router.urls
