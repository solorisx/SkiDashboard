"""Signed tokens for the one-click unsubscribe link in the activity summary email."""

from django.core import signing

SALT = "slopelog.unsubscribe.summary"


def make_token(user_id: int) -> str:
    """Token naming the user. No expiry: a link in an old email keeps working."""
    return signing.dumps(user_id, salt=SALT)


def read_token(token: str) -> int | None:
    """The user id in ``token``, or ``None`` if the signature or the payload is wrong."""
    try:
        user_id = signing.loads(token, salt=SALT)
    except signing.BadSignature:
        return None
    return user_id if type(user_id) is int else None
