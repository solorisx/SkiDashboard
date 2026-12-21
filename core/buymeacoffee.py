"""Parsing and verification helpers for Buy Me a Coffee webhook deliveries.

This module is deliberately free of Django model access: it only deals with bytes, JSON and decimals.
"""

import hashlib
import hmac
import json
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

SUPPORTED_CURRENCY = "USD"


class InvalidEvent(ValueError):
    """The body cannot be classified as a webhook event at all."""


@dataclass(frozen=True)
class BmcEvent:
    type: str
    live_mode: bool
    data: dict
    event_id: int | None = None
    created: int | None = None
    attempt: int | None = None


@dataclass(frozen=True)
class DonationPayment:
    payment_id: Any
    object: Any
    status: Any
    refunded: Any
    amount: Decimal | None
    currency: Any
    supporter_email: str


def verify_signature(raw_body: bytes, header_value: str, secret: str) -> bool:
    """Check the hex HMAC-SHA256 of ``raw_body`` against the header, comparing bytes."""
    if not secret or not isinstance(header_value, str):
        return False
    expected = hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()
    try:
        received = header_value.strip().lower().encode("ascii")
    except UnicodeEncodeError:
        return False
    return hmac.compare_digest(expected.encode(), received)


def _optional_int(value):
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def parse_event(raw_body: bytes) -> BmcEvent:
    """Parse the envelope. Raises ``InvalidEvent`` only when it cannot be classified."""
    try:
        payload = json.loads(raw_body)
    except (ValueError, RecursionError):
        raise InvalidEvent("body is not valid JSON") from None
    if not isinstance(payload, dict):
        raise InvalidEvent("body is not a JSON object")
    bad = []
    if not isinstance(payload.get("type"), str):
        bad.append("type")
    if not isinstance(payload.get("live_mode"), bool):
        bad.append("live_mode")
    if not isinstance(payload.get("data"), dict):
        bad.append("data")
    if bad:
        raise InvalidEvent("invalid or missing fields: " + ", ".join(bad))
    return BmcEvent(
        type=payload["type"],
        live_mode=payload["live_mode"],
        data=payload["data"],
        event_id=_optional_int(payload.get("event_id")),
        created=_optional_int(payload.get("created")),
        attempt=_optional_int(payload.get("attempt")),
    )


def _parse_amount(value) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        amount = Decimal(str(value).strip())
    except InvalidOperation:
        return None
    if not amount.is_finite():
        return None
    return amount


def parse_donation(data: dict) -> DonationPayment:
    email = data.get("supporter_email")
    return DonationPayment(
        payment_id=data.get("id"),
        object=data.get("object"),
        status=data.get("status"),
        refunded=data.get("refunded"),
        amount=_parse_amount(data.get("amount")),
        currency=data.get("currency"),
        supporter_email=email.strip() if isinstance(email, str) else "",
    )


def payment_id_of(data: dict) -> int | None:
    """The payment id if it is a real integer, for logging."""
    return _optional_int(data.get("id"))


def normalized_currency(currency) -> str | None:
    return currency.strip().upper() if isinstance(currency, str) else None


def eligibility_reason(payment: DonationPayment) -> str | None:
    """Return a reason code when the payment must not grant anything, else ``None``."""
    if _optional_int(payment.payment_id) is None:
        return "invalid_payment_id"
    if payment.object is not None and payment.object != "payment":
        return "unexpected_object"
    if payment.status != "succeeded":
        return "status_not_succeeded"
    # An absent or null ``refunded`` means "not refunded"; only a real False or "false" is also accepted.
    refunded_flag = payment.refunded
    if refunded_flag is not None and refunded_flag is not False and refunded_flag != "false":
        return "refunded"
    if payment.amount is None or payment.amount <= 0 or not payment.amount.is_finite():
        return "invalid_amount"
    if not payment.supporter_email:
        return "missing_email"
    if normalized_currency(payment.currency) != SUPPORTED_CURRENCY:
        return "unsupported_currency"
    return None
