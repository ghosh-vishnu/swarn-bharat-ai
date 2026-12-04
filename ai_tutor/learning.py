from django.conf import settings
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from ai_providers.services import configured_routes
from assessments.generation import generate_quiz
from assessments.serializers import AssessmentSerializer, GenerateSerializer
from knowledge.models import Topic, visible_topic_ids
from reporting.analytics import progress


class LearningQuerySerializer(serializers.Serializer):
    topic = serializers.UUIDField(required=False)


class LearningResponseSerializer(serializers.Serializer):
    possible_concept_gaps = serializers.ListField(child=serializers.DictField())
    practice_recommendations = serializers.ListField(child=serializers.DictField())
    limitation = serializers.CharField()


class TutorLearningView(APIView):
    @extend_schema(
        parameters=[LearningQuerySerializer], responses=LearningResponseSerializer
    )
    def get(self, request):
        query = LearningQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        topic = (
            get_object_or_404(
                Topic, pk=query.validated_data["topic"], pk__in=visible_topic_ids()
            )
            if query.validated_data.get("topic")
            else None
        )
        evidence = progress(request.user, topic.subject if topic else None)
        return Response(
            {
                "possible_concept_gaps": [
                    row
                    for row in evidence["weak_topics"]
                    if not topic or row["topic_id"] == str(topic.pk)
                ],
                "practice_recommendations": [
                    row
                    for row in evidence["recommendations"]
                    if not topic or row["topic_id"] == str(topic.pk)
                ],
                "limitation": "Low accuracy with the configured minimum sample suggests a concept to revisit; it does not diagnose a misconception. Chat activity alone is not used as proficiency evidence.",
            }
        )


class PracticeResponseSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    state = serializers.CharField()
    error_code = serializers.CharField()
    assessment = AssessmentSerializer(allow_null=True)


class TutorPracticeView(APIView):
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "ai"

    @extend_schema(request=GenerateSerializer, responses=PracticeResponseSerializer)
    def post(self, request):
        serializer = GenerateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        job = generate_quiz(request.user, serializer.validated_data)
        return Response(
            {
                "id": job.pk,
                "state": job.state,
                "error_code": job.error_code,
                "assessment": AssessmentSerializer(job.assessment).data
                if job.assessment_id
                else None,
            }
        )


class CapabilitiesSerializer(serializers.Serializer):
    image_questions = serializers.BooleanField()
    transcription = serializers.BooleanField()
    speech = serializers.BooleanField()
    image_max_bytes = serializers.IntegerField()
    audio_max_bytes = serializers.IntegerField()
    answer_styles = serializers.ListField(child=serializers.CharField())


class TutorCapabilitiesView(APIView):
    serializer_class = CapabilitiesSerializer

    def get(self, request):
        return Response(
            {
                "image_questions": any(
                    route.model.supports_vision
                    and settings.AI_PROVIDER_KEYS.get(route.model.provider.code)
                    for route in configured_routes("tutor")
                ),
                "transcription": bool(
                    settings.TUTOR_TRANSCRIPTION_MODEL
                    and settings.AI_PROVIDER_KEYS.get("openai")
                ),
                "speech": bool(
                    settings.TUTOR_SPEECH_MODEL
                    and settings.TUTOR_SPEECH_VOICE
                    and settings.AI_PROVIDER_KEYS.get("openai")
                ),
                "image_max_bytes": settings.TUTOR_IMAGE_MAX_BYTES,
                "audio_max_bytes": settings.TUTOR_AUDIO_MAX_BYTES,
                "answer_styles": ["simple", "detailed", "step_by_step", "hint", "exam"],
            }
        )
