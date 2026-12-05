import re

import requests
from django.conf import settings
from rest_framework.exceptions import APIException


class GatewayUnavailable(APIException):
    status_code = 503
    default_detail = "Payment gateway is unavailable or not configured."
    default_code = "gateway_unavailable"


def request_gateway(method, path, **kwargs):
    if not settings.RAZORPAY_KEY_ID or not settings.RAZORPAY_KEY_SECRET:
        raise GatewayUnavailable()
    try:
        response = requests.request(
            method,
            "https://api.razorpay.com/v1/" + path,
            auth=(settings.RAZORPAY_KEY_ID, settings.RAZORPAY_KEY_SECRET),
            timeout=(5, 20),
            allow_redirects=False,
            **kwargs,
        )
        if response.status_code not in [200, 201]:
            raise GatewayUnavailable()
        result = response.json()
        if not isinstance(result, dict):
            raise GatewayUnavailable()
        return result
    except (requests.RequestException, ValueError):
        raise GatewayUnavailable() from None


def create_order(order):
    return request_gateway(
        "POST",
        "orders",
        json={
            "amount": int(order.amount * 100),
            "currency": order.currency,
            "receipt": order.pk.hex,
            "partial_payment": False,
            "notes": {"purchase_id": str(order.pk)},
        },
    )


def fetch_payment(payment_id):
    if not re.fullmatch(r"pay_[A-Za-z0-9]+", payment_id):
        raise GatewayUnavailable()
    return request_gateway("GET", "payments/" + payment_id)


def recover_order(order):
    return request_gateway(
        "GET", "orders", params={"receipt": order.pk.hex, "count": 100}
    ).get("items", [])
