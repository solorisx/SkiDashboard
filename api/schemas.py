"""Types and paging shared by the endpoints."""

from decimal import Decimal

from ninja import Schema
from ninja.pagination import PageNumberPagination, paginate
from pydantic import AwareDatetime, Field, field_validator

Instant = AwareDatetime  # a point in time; a naive datetime is rejected
Metres = float

PAGE_SIZE = 50
MAX_PAGE_SIZE = 100
MAX_PAGE = 1_000_000  # keeps the database offset in range


class NamedArea(Schema):
    id: int
    name: str


class MoneyOut(Schema):
    """A djmoney value, e.g. {"amount": "12.50", "currency": "CHF"}."""

    amount: str
    currency: str

    @field_validator("amount", mode="before")
    @classmethod
    def _amount(cls, value):
        return f"{value:.2f}" if isinstance(value, Decimal) else value

    @field_validator("currency", mode="before")
    @classmethod
    def _currency(cls, value):
        return str(value)


class Paging(PageNumberPagination):
    class Input(PageNumberPagination.Input):
        page: int = Field(1, ge=1, le=MAX_PAGE)


def paged(view_func):
    """Page-number paging: the response is ``items`` and ``count``. Declare the response as ``list[Row]``."""
    return paginate(Paging, page_size=PAGE_SIZE, max_page_size=MAX_PAGE_SIZE)(view_func)
