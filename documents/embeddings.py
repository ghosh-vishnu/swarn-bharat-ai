import math
import time
from uuid import uuid4

import requests
from django.conf import settings

from .parsers import ProcessingError


def embed(
    texts, *, expected_model=None, expected_dimensions=None, user=None, request_id=None
):
    model = settings.EMBEDDING_MODEL
    dimensions = settings.EMBEDDING_DIMENSIONS
    if not model or not settings.EMBEDDING_API_URL or not settings.EMBEDDING_API_KEY:
        raise ProcessingError("embedding_provider_not_configured")
    if expected_model and (
        model != expected_model or dimensions != expected_dimensions
    ):
        raise ProcessingError("embedding_model_changed_reprocess_document")
    result = []
    for start in range(0, len(texts), settings.EMBEDDING_BATCH_SIZE):
        started = time.monotonic()
        usage = None
        if user is not None:
            from usage.models import UsageAttempt

            usage = UsageAttempt.objects.create(
                user=user,
                request_id=request_id or uuid4(),
                feature="embedding",
                model=None,
                provider_code="embedding",
                model_name=model,
                input_rate=settings.EMBEDDING_INPUT_RATE,
                output_rate=0,
                currency=settings.EMBEDDING_CURRENCY,
            )
        try:
            response = requests.post(
                settings.EMBEDDING_API_URL,
                headers={"Authorization": "Bearer " + settings.EMBEDDING_API_KEY},
                json={
                    "model": model,
                    "input": texts[start : start + settings.EMBEDDING_BATCH_SIZE],
                    "dimensions": dimensions,
                },
                timeout=(5, settings.EMBEDDING_TIMEOUT),
            )
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, dict):
                raise ProcessingError("invalid_embedding_response")
            vectors = validate_batch(
                payload,
                len(texts[start : start + settings.EMBEDDING_BATCH_SIZE]),
                dimensions,
            )
        except Exception:
            if usage:
                usage.status = "failed"
                usage.error_code = "embedding_request_failed"
                usage.latency_ms = round((time.monotonic() - started) * 1000)
                usage.save()
            raise
        if usage:
            details = payload.get("usage")
            tokens = details.get("total_tokens") if isinstance(details, dict) else None
            usage.input_tokens = tokens if type(tokens) is int and tokens >= 0 else None
            usage.output_tokens = 0
            usage.status = "completed"
            usage.latency_ms = round((time.monotonic() - started) * 1000)
            from usage.services import calculate_cost

            usage.estimated_cost = calculate_cost(usage)
            usage.save()
        result.extend(vectors)
    return result


def validate_batch(payload, count, dimensions):
    rows = payload.get("data", [])
    if (
        not isinstance(rows, list)
        or len(rows) != count
        or any(not isinstance(row, dict) for row in rows)
    ):
        raise ProcessingError("invalid_embedding_response")
    if any(type(row.get("index")) is not int for row in rows):
        raise ProcessingError("invalid_embedding_order")
    rows = sorted(rows, key=lambda row: row["index"])
    if [r["index"] for r in rows] != list(range(len(rows))):
        raise ProcessingError("invalid_embedding_order")
    vectors = []
    for row in rows:
        vector = row.get("embedding")
        if (
            not isinstance(vector, list)
            or len(vector) != dimensions
            or any(type(x) not in (int, float) or not math.isfinite(x) for x in vector)
            or not any(vector)
        ):
            raise ProcessingError("invalid_embedding_vector")
        vectors.append(vector)
    return vectors
