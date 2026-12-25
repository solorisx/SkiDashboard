"""Checks of text that a person sends."""


def is_storable(text: str) -> bool:
    """Whether the database can take ``text``: no NUL character and no surrogate, which JSON can carry alone."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return "\x00" not in text
