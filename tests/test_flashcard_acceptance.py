import uuid

import pytest
from rest_framework.test import APIClient

from student_tools.models import Flashcard, FlashcardDeck, FlashcardReview

pytestmark = pytest.mark.django_db


def client(user):
    api = APIClient()
    api.force_authenticate(user)
    return api


def test_review_retry_is_idempotent_and_private(academy_users):
    user = academy_users["student"]
    deck = FlashcardDeck.objects.create(owner=user, title="Revision")
    card = Flashcard.objects.create(deck=deck, front="Question", back="Answer")
    api = client(user)
    body = {"request_id": str(uuid.uuid4()), "outcome": "difficult"}
    url = f"/api/v1/flashcards/{card.pk}/review"
    assert api.post(url, body, format="json").status_code == 200
    assert api.post(url, body, format="json").status_code == 200
    assert FlashcardReview.objects.filter(card=card).count() == 1
    assert (
        api.post(url, {**body, "outcome": "remembered"}, format="json").status_code
        == 409
    )
    assert (
        client(academy_users["author"]).post(url, body, format="json").status_code
        == 404
    )
    assert (
        api.get(f"/api/v1/flashcard-reviews?deck={deck.pk}").json()["data"]["count"]
        == 1
    )
    assert (
        client(academy_users["author"])
        .get(f"/api/v1/flashcard-reviews?deck={deck.pk}")
        .json()["data"]["count"]
        == 0
    )


def test_card_edits_cannot_attach_to_another_users_deck(academy_users):
    own = FlashcardDeck.objects.create(owner=academy_users["student"], title="Own")
    other = FlashcardDeck.objects.create(owner=academy_users["author"], title="Other")
    card = Flashcard.objects.create(deck=own, front="Question", back="Answer")
    api = client(academy_users["student"])
    assert (
        api.patch(
            f"/api/v1/flashcards/{card.pk}", {"deck": str(other.pk)}, format="json"
        ).status_code
        == 400
    )
    assert (
        api.post(
            "/api/v1/flashcards",
            {"deck": str(own.pk), "front": "x" * 12001, "back": "Bounded"},
            format="json",
        ).status_code
        == 400
    )
