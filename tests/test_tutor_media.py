import io
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image
from rest_framework.test import APIClient

from ai_tutor.media import finish_voice
from ai_tutor.models import Conversation, Message, TutorImage, VoiceRequest
from subscriptions.models import CreditTransaction
from usage.models import UsageWindow

pytestmark = pytest.mark.django_db


def client_for(user):
    client = APIClient()
    client.force_authenticate(user)
    return client


@pytest.fixture
def media_setup(settings, tmp_path, monkeypatch):
    settings.STORAGES = {
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "documents": {
            "BACKEND": "django.core.files.storage.FileSystemStorage",
            "OPTIONS": {"location": str(tmp_path)},
        },
    }
    settings.SUBSCRIPTIONS_ENFORCED = False
    settings.AI_PROVIDER_KEYS = {"openai": "unit-test-only"}
    settings.TUTOR_TRANSCRIPTION_MODEL = "test-transcription"
    settings.TUTOR_SPEECH_MODEL = "test-speech"
    settings.TUTOR_SPEECH_VOICE = "test-voice"
    calls = []

    class FakeClient:
        def __init__(self, **kwargs):
            self.audio = SimpleNamespace(
                transcriptions=SimpleNamespace(create=self.transcribe),
                speech=SimpleNamespace(create=self.speak),
            )

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def transcribe(self, **kwargs):
            calls.append(("transcription", kwargs))
            return SimpleNamespace(text="Explain vector embeddings.")

        def speak(self, **kwargs):
            calls.append(("speech", kwargs))
            return SimpleNamespace(content=b"ID3-test-generated-audio")

    monkeypatch.setattr("openai.OpenAI", FakeClient)
    return calls


def test_image_upload_privacy_sanitization_and_tutor_history(phase2, media_setup):
    phase2["model"].supports_vision = True
    phase2["model"].save()
    client = client_for(phase2["student"])
    image = io.BytesIO()
    Image.new("RGB", (12, 12), "white").save(image, format="JPEG")
    response = client.post(
        "/api/v1/ai/images",
        {
            "file": SimpleUploadedFile(
                "question.jpg", image.getvalue(), content_type="image/jpeg"
            )
        },
        format="multipart",
    )
    assert response.status_code == 201, response.data
    image_id = response.data["id"]
    assert "storage_key" not in response.data
    preview = client.get(f"/api/v1/ai/images/{image_id}")
    assert preview.status_code == 200 and preview["Content-Type"] == "image/png"
    assert b"".join(preview.streaming_content).startswith(b"\x89PNG")
    assert (
        client_for(phase2["author"]).get(f"/api/v1/ai/images/{image_id}").status_code
        == 404
    )
    data = {
        "request_id": str(uuid4()),
        "message": "Explain this diagram",
        "mode": "tutor",
        "subject_id": str(phase2["subject"].pk),
        "image_id": str(image_id),
    }
    answer = client.post("/api/v1/ai/chat", data, format="json")
    assert answer.status_code == 200, answer.data
    assert phase2["calls"][0][2][-1]["images"][0].startswith("data:image/png;base64,")
    assert client.delete(f"/api/v1/ai/images/{image_id}").status_code == 409
    followup = client.post(
        "/api/v1/ai/chat",
        {
            "request_id": str(uuid4()),
            "message": "Explain more simply",
            "mode": "tutor",
            "conversation_id": str(answer.data["conversation"]),
        },
        format="json",
    )
    assert followup.status_code == 200, followup.data
    assert any(message.get("images") for message in phase2["calls"][-1][2][:-1])
    assert (
        client.delete(
            f"/api/v1/conversations/{answer.data['conversation']}"
        ).status_code
        == 204
    )
    assert client.delete(f"/api/v1/ai/images/{image_id}").status_code == 204


def test_invalid_images_audio_and_missing_configuration_do_not_charge(
    academy_users, media_setup, settings
):
    client = client_for(academy_users["student"])
    bad = client.post(
        "/api/v1/ai/images",
        {"file": SimpleUploadedFile("fake.png", b"<script>bad</script>")},
        format="multipart",
    )
    assert bad.status_code == 400 and not TutorImage.objects.exists()
    bad_audio = client.post(
        "/api/v1/ai/transcriptions",
        {
            "request_id": str(uuid4()),
            "file": SimpleUploadedFile("fake.wav", b"<script>bad</script>"),
        },
        format="multipart",
    )
    assert bad_audio.status_code == 400 and not CreditTransaction.objects.exists()
    settings.TUTOR_TRANSCRIPTION_MODEL = ""
    response = client.post(
        "/api/v1/ai/transcriptions",
        {
            "request_id": str(uuid4()),
            "file": SimpleUploadedFile("question.wav", b"RIFF0000WAVEdata"),
        },
        format="multipart",
    )
    assert response.status_code == 503
    assert not VoiceRequest.objects.exists() and not CreditTransaction.objects.exists()


def test_transcription_and_speech_are_idempotent_owner_scoped_and_accounted(
    academy_users, media_setup
):
    user = academy_users["student"]
    client = client_for(user)
    key = str(uuid4())

    def transcribe():
        return client.post(
            "/api/v1/ai/transcriptions",
            {
                "request_id": key,
                "file": SimpleUploadedFile("question.wav", b"RIFF0000WAVEdata"),
            },
            format="multipart",
        )

    first = transcribe()
    assert (
        first.status_code == 200 and first.data["text"] == "Explain vector embeddings."
    )
    assert transcribe().status_code == 200 and len(media_setup) == 1
    assert (
        client_for(academy_users["author"])
        .get(f"/api/v1/ai/voice-requests/{key}")
        .status_code
        == 404
    )
    conversation = Conversation.objects.create(owner=user, title="Tutor response")
    message = Message.objects.create(
        conversation=conversation,
        role="assistant",
        position=1,
        body="Vectors represent data.",
        status="completed",
    )
    speech_key = str(uuid4())
    data = {"request_id": speech_key, "message_id": str(message.pk)}
    assert client.post("/api/v1/ai/speech", data).status_code == 200
    assert client.post("/api/v1/ai/speech", data).status_code == 200
    assert len(media_setup) == 2
    stream = client.get(f"/api/v1/ai/voice-requests/{speech_key}/audio")
    assert stream.status_code == 200 and stream["X-AI-Generated-Audio"] == "true"
    assert b"".join(stream.streaming_content) == b"ID3-test-generated-audio"
    assert (
        client_for(academy_users["author"])
        .post(
            "/api/v1/ai/speech",
            {"request_id": str(uuid4()), "message_id": str(message.pk)},
        )
        .status_code
        == 404
    )
    assert CreditTransaction.objects.filter(kind="consume").count() == 2
    assert UsageWindow.objects.get(user=user).successful_requests == 2


def test_voice_failures_refund_and_expiry_is_finalized_once(
    academy_users, media_setup, monkeypatch
):
    import openai

    class Broken:
        def __init__(self, **kwargs):
            raise ConnectionError("Do not expose provider secrets")

    monkeypatch.setattr(openai, "OpenAI", Broken)
    client = client_for(academy_users["student"])
    key = str(uuid4())
    result = client.post(
        "/api/v1/ai/transcriptions",
        {
            "request_id": key,
            "file": SimpleUploadedFile("question.wav", b"RIFF0000WAVEdata"),
        },
        format="multipart",
    )
    assert result.status_code == 503 and "secrets" not in str(result.data)
    job = VoiceRequest.objects.get()
    assert job.state == "failed"
    assert CreditTransaction.objects.filter(kind="refund").count() == 1
    assert finish_voice(job.pk, False) is False
    assert UsageWindow.objects.get(user=academy_users["student"]).failed_requests == 1


def test_upload_limits_apply_before_files_are_stored(
    academy_users, media_setup, settings
):
    settings.TUTOR_IMAGE_MAX_BYTES = 50
    client = client_for(academy_users["student"])
    response = client.post(
        "/api/v1/ai/images",
        {"file": SimpleUploadedFile("large.png", b"x" * 200)},
        format="multipart",
    )
    assert response.status_code == 413, response.data
    assert not TutorImage.objects.exists()
    settings.TUTOR_AUDIO_MAX_BYTES = 50
    response = client.post(
        "/api/v1/ai/transcriptions",
        {
            "request_id": str(uuid4()),
            "file": SimpleUploadedFile("large.wav", b"RIFF0000WAVE" + b"x" * 200),
        },
        format="multipart",
    )
    assert response.status_code == 413, response.data
    assert not VoiceRequest.objects.exists()
