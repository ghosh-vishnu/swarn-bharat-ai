from django.urls import path
from rest_framework.routers import SimpleRouter

from .views import (
    ChatView,
    ConversationViewSet,
    FeedbackAdminViewSet,
    FeedbackView,
    RequestStatusView,
)

router = SimpleRouter(trailing_slash=False)
router.register("conversations", ConversationViewSet, basename="conversation")
router.register(
    "admin/answer-feedback", FeedbackAdminViewSet, basename="answer-feedback"
)
urlpatterns = [
    path("ai/chat", ChatView.as_view()),
    path("ai/requests/<uuid:request_id>", RequestStatusView.as_view()),
    path("feedback", FeedbackView.as_view()),
] + router.urls
