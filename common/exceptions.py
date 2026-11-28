import logging

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, OperationalError
from redis.exceptions import RedisError
from rest_framework.response import Response
from rest_framework.views import exception_handler

logger = logging.getLogger(__name__)


def api_exception_handler(exc, context):
    response = exception_handler(exc, context)
    if response is not None:
        return response
    if isinstance(exc, DjangoValidationError):
        return Response(
            {
                "detail": "Invalid input or resource identifier.",
                "code": "invalid_input",
            },
            status=400,
        )
    if isinstance(exc, IntegrityError):
        return Response(
            {
                "detail": "This change conflicts with existing records.",
                "code": "conflict",
            },
            status=409,
        )
    if isinstance(exc, (OperationalError, RedisError)):
        logger.error("Required service unavailable (%s).", type(exc).__name__)
        return Response(
            {
                "detail": "A required service is temporarily unavailable.",
                "code": "service_unavailable",
            },
            status=503,
        )
    logger.error(
        "Unexpected API error in %s (%s).",
        type(context.get("view")).__name__,
        type(exc).__name__,
    )
    return Response(
        {"detail": "An internal error occurred.", "code": "internal_error"}, status=500
    )
