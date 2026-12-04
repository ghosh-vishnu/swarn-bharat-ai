import base64
import hashlib
import io
import warnings
from datetime import timedelta
from uuid import uuid4

from django.conf import settings
from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import Sum
from django.http import FileResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from PIL import Image, ImageOps
from rest_framework import serializers
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from accounts.models import User
from common.generation import GenerationUnavailable
from common.uploads import BoundedUploadMixin
from documents.storage import private_storage
from subscriptions.services import consume, refund
from usage.models import UsageAttempt
from usage.services import complete_reservation, reserve

from .models import Message, TutorImage, VoiceRequest
from .services import Conflict


def image_data(image):
    with private_storage().open(image.storage_key, "rb") as file:
        return "data:image/png;base64," + base64.b64encode(
            file.read(settings.TUTOR_IMAGE_MAX_BYTES + 1)
        ).decode("ascii")


def save_image(user, file):
    if file.size > settings.TUTOR_IMAGE_MAX_BYTES:
        raise serializers.ValidationError("Image exceeds the allowed upload size.")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(
                io.BytesIO(file.read(settings.TUTOR_IMAGE_MAX_BYTES + 1))
            ) as image:
                if (
                    image.format not in ["PNG", "JPEG", "WEBP"]
                    or image.width * image.height > 4_000_000
                    or getattr(image, "n_frames", 1) != 1
                ):
                    raise ValueError
                image.load()
                clean = ImageOps.exif_transpose(image).convert("RGB")
                output = io.BytesIO()
                clean.save(output, format="PNG")
                data = output.getvalue()
                if len(data) > settings.TUTOR_IMAGE_MAX_BYTES:
                    raise ValueError
    except (
        OSError,
        ValueError,
        Image.DecompressionBombWarning,
        Image.DecompressionBombError,
    ):
        raise serializers.ValidationError(
            "Use a valid, single-frame PNG, JPEG or WebP image of at most 4 megapixels."
        ) from None
    key = private_storage().save(
        f"tutor/{user.pk}/{uuid4().hex}.png", ContentFile(data)
    )
    try:
        with transaction.atomic():
            User.objects.select_for_update().get(pk=user.pk)
            used = (
                TutorImage.objects.filter(owner=user).aggregate(total=Sum("size"))[
                    "total"
                ]
                or 0
            )
            if used + len(data) > settings.TUTOR_IMAGE_STORAGE_BYTES:
                raise serializers.ValidationError(
                    "Image storage quota reached. Delete unused images first."
                )
            return TutorImage.objects.create(
                owner=user, storage_key=key, size=len(data)
            )
    except Exception:
        private_storage().delete(key)
        raise


@transaction.atomic
def delete_image(user, pk):
    User.objects.select_for_update().get(pk=user.pk)
    image = get_object_or_404(TutorImage.objects.select_for_update(), pk=pk, owner=user)
    if image.messages.exists():
        raise Conflict(
            "Delete the referencing conversation before removing this image."
        )
    private_storage().delete(image.storage_key)
    image.delete()


def finish_voice(job_id, successful, text="", key="", error=""):
    with transaction.atomic():
        owner_id = VoiceRequest.objects.values_list("owner_id", flat=True).get(
            pk=job_id
        )
        user = User.objects.select_for_update().get(pk=owner_id)
        job = VoiceRequest.objects.select_for_update().get(pk=job_id)
        if job.state != "running":
            return False
        successful = (
            successful
            and job.deadline > timezone.now()
            and user.is_active
            and user.status == "active"
        )
        job.state = "completed" if successful else "failed"
        job.text, job.storage_key = (text, key) if successful else ("", "")
        job.error_code = "" if successful else error or "voice_request_expired"
        job.save()
        if job.usage_window_id:
            complete_reservation(job.usage_window_id, successful)
        if not successful:
            refund(
                user,
                "voice_transcribe" if job.kind == "transcription" else "voice_speech",
                job.request_id,
            )
        if job.attempt_id:
            UsageAttempt.objects.filter(pk=job.attempt_id).update(
                status="completed" if successful else "failed",
                error_code=job.error_code,
                latency_ms=max(
                    0, round((timezone.now() - job.created_at).total_seconds() * 1000)
                ),
            )
        return successful


def voice_request(user, request_id, kind, data, subject=None):
    model = (
        settings.TUTOR_TRANSCRIPTION_MODEL
        if kind == "transcription"
        else settings.TUTOR_SPEECH_MODEL
    )
    voice = settings.TUTOR_SPEECH_VOICE
    digest = hashlib.sha256(
        data + f"{kind}:{model}:{voice}:{getattr(subject, 'pk', subject)}".encode()
    ).hexdigest()
    with transaction.atomic():
        User.objects.select_for_update().get(pk=user.pk)
        old = VoiceRequest.objects.filter(owner=user, request_id=request_id).first()
        if old:
            if old.kind != kind or old.input_hash != digest:
                raise Conflict(
                    "Voice request key was reused with different content or configuration."
                )
            if old.state == "running":
                if old.deadline <= timezone.now():
                    finish_voice(old.pk, False, error="voice_request_expired")
                    old.refresh_from_db()
                else:
                    raise Conflict("Voice request is still running.")
            return old
        if (
            not model
            or not settings.AI_PROVIDER_KEYS.get("openai")
            or (kind == "speech" and not voice)
        ):
            raise GenerationUnavailable(
                "Configure the OpenAI key and the corresponding tutor audio model/voice."
            )
        if (
            VoiceRequest.objects.filter(
                owner=user, state="running", deadline__gt=timezone.now()
            ).count()
            >= settings.AI_MAX_CONCURRENT_CHATS
        ):
            raise Conflict("Too many voice requests in progress.")
        feature = "voice_transcribe" if kind == "transcription" else "voice_speech"
        consume(user, feature, request_id, subject=subject)
        window = reserve(user)
        attempt = UsageAttempt.objects.create(
            user=user,
            request_id=request_id,
            feature=feature,
            provider_code="openai",
            model_name=model,
        )
        job = VoiceRequest.objects.create(
            owner=user,
            request_id=request_id,
            kind=kind,
            input_hash=digest,
            usage_window_id=window,
            attempt=attempt,
            deadline=timezone.now() + timedelta(seconds=90),
        )
    key = ""
    try:
        from openai import OpenAI

        with OpenAI(
            api_key=settings.AI_PROVIDER_KEYS["openai"], timeout=60, max_retries=0
        ) as client:
            if kind == "transcription":
                name = (
                    "question.wav"
                    if data.startswith(b"RIFF")
                    else "question.webm"
                    if data.startswith(bytes.fromhex("1a45dfa3"))
                    else "question.mp3"
                )
                response = client.audio.transcriptions.create(
                    model=model, file=(name, data), response_format="json"
                )
                text = response.text.strip()
                if not text or len(text) > 12000:
                    raise ValueError
            else:
                response = client.audio.speech.create(
                    model=model, input=data.decode(), voice=voice, response_format="mp3"
                )
                audio = response.content
                if not audio or len(audio) > 10_000_000:
                    raise ValueError
                key = private_storage().save(
                    f"tutor/{user.pk}/{job.pk}.mp3", ContentFile(audio)
                )
                text = ""
        if not finish_voice(job.pk, True, text=text, key=key):
            if key:
                private_storage().delete(key)
            raise Conflict("Voice request expired or account status changed.")
        job.refresh_from_db()
        return job
    except Exception as exc:
        finish_voice(job.pk, False, error="voice_generation_failed")
        if isinstance(exc, Conflict):
            raise
        if key:
            private_storage().delete(key)
        raise GenerationUnavailable(
            "Voice processing failed. Check request status before retrying with a new request key."
        ) from None


class ImageUploadSerializer(serializers.Serializer):
    file = serializers.FileField()


class ImageResultSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    size = serializers.IntegerField()


class ImageUploadView(BoundedUploadMixin, APIView):
    upload_limit_setting = "TUTOR_IMAGE_MAX_BYTES"
    parser_classes = [MultiPartParser, FormParser]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "ai"

    @extend_schema(
        request=ImageUploadSerializer, responses={201: ImageResultSerializer}
    )
    def post(self, request):
        serializer = ImageUploadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        image = save_image(request.user, serializer.validated_data["file"])
        return Response({"id": image.pk, "size": image.size}, status=201)


class ImageDetailView(APIView):
    @extend_schema(responses={(200, "image/png"): bytes})
    def get(self, request, pk):
        image = get_object_or_404(TutorImage, pk=pk, owner=request.user)
        response = FileResponse(
            private_storage().open(image.storage_key, "rb"), content_type="image/png"
        )
        response["Cache-Control"] = "private, no-store"
        response["X-Content-Type-Options"] = "nosniff"
        return response

    @extend_schema(responses={204: None})
    def delete(self, request, pk):
        delete_image(request.user, pk)
        return Response(status=204)


class TranscriptionSerializer(serializers.Serializer):
    request_id = serializers.UUIDField()
    file = serializers.FileField()
    subject = serializers.UUIDField(required=False)


class SpeechSerializer(serializers.Serializer):
    request_id = serializers.UUIDField()
    message_id = serializers.UUIDField()


class VoiceSerializer(serializers.ModelSerializer):
    class Meta:
        model = VoiceRequest
        fields = ["request_id", "kind", "state", "text", "error_code", "created_at"]
        read_only_fields = fields


class TranscriptionView(BoundedUploadMixin, APIView):
    upload_limit_setting = "TUTOR_AUDIO_MAX_BYTES"
    parser_classes = [MultiPartParser, FormParser]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "ai"

    @extend_schema(request=TranscriptionSerializer, responses=VoiceSerializer)
    def post(self, request):
        serializer = TranscriptionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        values = serializer.validated_data
        file = values["file"]
        if not 12 <= file.size <= settings.TUTOR_AUDIO_MAX_BYTES:
            raise serializers.ValidationError(
                "Audio file size is outside the allowed range."
            )
        data = file.read(settings.TUTOR_AUDIO_MAX_BYTES + 1)
        if not (
            data.startswith(b"RIFF")
            and data[8:12] == b"WAVE"
            or data.startswith((b"ID3", bytes.fromhex("1a45dfa3")))
            or data[:2] in [b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"]
        ):
            raise serializers.ValidationError("Use a WAV, MP3 or WebM audio recording.")
        subject = None
        if values.get("subject"):
            from knowledge.models import Subject

            subject = get_object_or_404(Subject, pk=values["subject"], is_active=True)
        return Response(
            VoiceSerializer(
                voice_request(
                    request.user, values["request_id"], "transcription", data, subject
                )
            ).data
        )


class SpeechView(APIView):
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "ai"

    @extend_schema(request=SpeechSerializer, responses=VoiceSerializer)
    def post(self, request):
        serializer = SpeechSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        values = serializer.validated_data
        message = get_object_or_404(
            Message.objects.select_related("conversation"),
            pk=values["message_id"],
            conversation__owner=request.user,
            role="assistant",
            status="completed",
        )
        if not 1 <= len(message.body) <= 4000:
            raise serializers.ValidationError(
                "Voice responses support answers of 1–4000 characters."
            )
        return Response(
            VoiceSerializer(
                voice_request(
                    request.user,
                    values["request_id"],
                    "speech",
                    message.body.encode(),
                    message.conversation.subject_id,
                )
            ).data
        )


class VoiceStatusView(APIView):
    @extend_schema(responses=VoiceSerializer)
    def get(self, request, request_id):
        job = get_object_or_404(VoiceRequest, owner=request.user, request_id=request_id)
        if job.state == "running" and job.deadline <= timezone.now():
            finish_voice(job.pk, False, error="voice_request_expired")
            job.refresh_from_db()
        return Response(VoiceSerializer(job).data)


class VoiceAudioView(APIView):
    @extend_schema(responses={(200, "audio/mpeg"): bytes})
    def get(self, request, request_id):
        job = get_object_or_404(
            VoiceRequest,
            owner=request.user,
            request_id=request_id,
            kind="speech",
            state="completed",
        )
        if not job.storage_key:
            raise GenerationUnavailable("Voice response is unavailable.")
        response = FileResponse(
            private_storage().open(job.storage_key, "rb"), content_type="audio/mpeg"
        )
        response["Cache-Control"] = "private, no-store"
        response["X-Content-Type-Options"] = "nosniff"
        response["X-AI-Generated-Audio"] = "true"
        return response
