import asyncio
import json
from contextlib import suppress

from asgiref.sync import async_to_sync, sync_to_async
from django.db import transaction
from django.http import StreamingHttpResponse
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import extend_schema
from rest_framework import generics, mixins, viewsets
from rest_framework.decorators import action
from rest_framework.renderers import BaseRenderer
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from common.permissions import IsContentReviewer
from common.renderers import EnvelopeRenderer

from . import serializers as s
from .models import AnswerFeedback, ChatRun, Conversation
from .services import (
    answer_chat,
    delete_conversation,
    finalize,
    prepare_chat,
    recover_expired,
)


def sse(event):
    return f"event: {event['event']}\ndata: {json.dumps(event['data'], ensure_ascii=False, default=str)}\n\n".encode()


class EventStreamRenderer(BaseRenderer):
    media_type = "text/event-stream"
    format = "event-stream"
    charset = "utf-8"

    def render(self, data, accepted_media_type=None, renderer_context=None):
        return sse({"event": "error", "data": data})


class ChatView(APIView):
    renderer_classes = [EnvelopeRenderer, EventStreamRenderer]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "ai"

    @extend_schema(
        request=s.ChatSerializer,
        responses={
            200: s.RunSerializer,
            (200, "text/event-stream"): {"type": "string"},
        },
    )
    def post(self, request):
        serializer = s.ChatSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        prepared = prepare_chat(request.user, serializer.validated_data)
        run = prepared.run
        streaming = (
            serializer.validated_data["stream"]
            or request.accepted_renderer.format == "event-stream"
        )
        replay_message = (
            s.MessageSerializer(run.assistant_message).data if prepared.replay else None
        )

        async def stream_response():
            try:
                yield sse(
                    {
                        "event": "meta",
                        "data": {
                            "request_id": str(run.idempotency_key),
                            "conversation_id": str(run.conversation_id),
                            "message_id": str(run.assistant_message_id),
                            "replayed": prepared.replay,
                        },
                    }
                )
                if prepared.replay:
                    if run.state == "completed":
                        yield sse(
                            {
                                "event": "delta",
                                "data": {"text": run.assistant_message.body},
                            }
                        )
                        yield sse(
                            {
                                "event": "done",
                                "data": {
                                    "request_id": str(run.idempotency_key),
                                    "status": run.state,
                                    "conversation_id": str(run.conversation_id),
                                    "message_id": str(run.assistant_message_id),
                                    "text": replay_message["body"],
                                    "sources": replay_message["sources"],
                                    "answer_kind": replay_message["answer_kind"],
                                },
                            }
                        )
                    else:
                        yield sse(
                            {
                                "event": "error",
                                "data": {
                                    "code": run.error_code,
                                    "status": run.state,
                                    "detail": "Previous request failed; use a new request_id to retry.",
                                },
                            }
                        )
                    return
                generator = answer_chat(prepared)
                pending = None
                try:
                    while True:
                        if pending is None:
                            pending = asyncio.create_task(anext(generator))
                        ready, _ = await asyncio.wait({pending}, timeout=15)
                        if not ready:
                            yield b": keep-alive\n\n"
                            continue
                        try:
                            event = pending.result()
                        except StopAsyncIteration:
                            break
                        pending = None
                        yield sse(event)
                finally:
                    if pending is not None:
                        pending.cancel()
                        with suppress(asyncio.CancelledError, StopAsyncIteration):
                            await pending
                    await generator.aclose()
            finally:
                if not prepared.replay:
                    await asyncio.shield(
                        sync_to_async(finalize)(
                            run.pk, "cancelled", error="client_disconnected"
                        )
                    )

        if streaming:
            response = StreamingHttpResponse(
                stream_response(), content_type="text/event-stream"
            )
            response["Cache-Control"] = "no-cache, no-store"
            response["X-Accel-Buffering"] = "no"
            response["X-Content-Type-Options"] = "nosniff"
            return response
        if not prepared.replay:

            async def collect():
                async for _ in answer_chat(prepared):
                    pass

            async_to_sync(collect)()
        result = (
            ChatRun.objects.select_related("assistant_message")
            .prefetch_related("assistant_message__sources")
            .get(pk=run.pk)
        )
        payload = s.RunSerializer(result).data
        # Failed requests retain stable identities; retries require a new request UUID.
        return Response(payload, status=200 if result.state == "completed" else 503)


class ConversationViewSet(
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.UpdateModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    serializer_class = s.ConversationSerializer
    queryset = Conversation.objects.all()
    http_method_names = ["get", "patch", "delete", "head", "options"]

    def get_queryset(self):
        return Conversation.objects.filter(owner=self.request.user)

    def perform_destroy(self, instance):
        delete_conversation(instance)

    @action(detail=True, methods=["get"], serializer_class=s.MessageSerializer)
    def messages(self, request, pk=None):
        conversation = self.get_object()
        messages = conversation.messages.prefetch_related("sources", 'images').order_by(
            "position"
        )
        page = self.paginate_queryset(messages)
        return self.get_paginated_response(s.MessageSerializer(page, many=True).data)


class RequestStatusView(generics.RetrieveAPIView):
    serializer_class = s.RunSerializer
    lookup_field = "idempotency_key"
    lookup_url_kwarg = "request_id"

    def get_queryset(self):
        recover_expired(self.request.user)
        return (
            ChatRun.objects.filter(owner=self.request.user)
            .select_related("assistant_message")
            .prefetch_related("assistant_message__sources")
        )


class FeedbackView(generics.CreateAPIView):
    serializer_class = s.FeedbackSerializer

    @transaction.atomic
    def perform_create(self, serializer):
        from django.contrib.auth import get_user_model

        get_user_model().objects.select_for_update().get(pk=self.request.user.pk)
        data = serializer.validated_data.copy()
        message = data.pop("message")
        instance, _ = AnswerFeedback.objects.update_or_create(
            owner=self.request.user,
            message=message,
            defaults={
                **data,
                "review_state": "open",
                "reviewer": None,
                "resolution": "",
            },
        )
        serializer.instance = instance


class FeedbackAdminViewSet(
    mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet
):
    permission_classes = [IsContentReviewer]
    serializer_class = s.FeedbackAdminSerializer
    queryset = (
        AnswerFeedback.objects.select_related(
            "message__conversation", "message__run__user_message", "owner"
        )
        .prefetch_related("message__sources")
        .order_by("-updated_at", "-id")
    )

    @extend_schema(request=s.FeedbackReviewSerializer, responses=s.FeedbackSerializer)
    @action(detail=True, methods=["post"], serializer_class=s.FeedbackReviewSerializer)
    @transaction.atomic
    def review(self, request, pk=None):
        instance = get_object_or_404(
            self.get_queryset().select_for_update(of=("self",)), pk=pk
        )
        if instance.owner_id == request.user.pk:
            from rest_framework.exceptions import ValidationError

            raise ValidationError("A different reviewer must resolve your own report.")
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        instance.review_state = serializer.validated_data["review_state"]
        instance.resolution = serializer.validated_data["resolution"]
        instance.reviewer = request.user
        instance.save()
        return Response(s.FeedbackSerializer(instance).data)
