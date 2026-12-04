from django.urls import path
from rest_framework.routers import SimpleRouter
from .media import ImageUploadView, ImageDetailView, TranscriptionView, SpeechView, VoiceStatusView, VoiceAudioView
from .learning import TutorCapabilitiesView, TutorLearningView, TutorPracticeView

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
    path('ai/capabilities', TutorCapabilitiesView.as_view()),
    path('ai/learning-insights', TutorLearningView.as_view()),
    path('ai/practice', TutorPracticeView.as_view()),
    path('ai/images', ImageUploadView.as_view()),
    path('ai/images/<uuid:pk>', ImageDetailView.as_view()),
    path('ai/transcriptions', TranscriptionView.as_view()),
    path('ai/speech', SpeechView.as_view()),
    path('ai/voice-requests/<uuid:request_id>', VoiceStatusView.as_view()),
    path('ai/voice-requests/<uuid:request_id>/audio', VoiceAudioView.as_view()),
    path("ai/chat", ChatView.as_view()),
    path("ai/requests/<uuid:request_id>", RequestStatusView.as_view()),
    path("feedback", FeedbackView.as_view()),
] + router.urls
