"""Types and paging shared by the endpoints."""

from decimal import Decimal
from typing import Literal

from django.conf import settings
from djmoney.money import Money
from moneyed import CURRENCIES
from ninja import Schema
from ninja.pagination import PageNumberPagination, paginate
from pydantic import AwareDatetime, ConfigDict, Field, field_validator, model_validator
from pydantic_core import PydanticCustomError

Instant = AwareDatetime  # a point in time; a naive datetime is rejected
Metres = float
Rarity = Literal["bronze", "silver", "gold", "platinum", "legendary"]
# ``activities.area_badges.parse_key``
BadgeFamily = Literal[
    "visit", "lifts", "pistes", "blue", "red", "black", "network_visited", "network_half", "region", "country"
]

PAGE_SIZE = 50
MAX_PAGE_SIZE = 100
MAX_PAGE = 1_000_000  # keeps the database offset in range


class NamedArea(Schema):
    id: int
    name: str


class NamedPlace(Schema):
    """A country or a region of one, from ``Region``."""

    code: str  # ISO 3166: "CH", "CH-VS"; "XK" for Kosovo
    name: str  # in the local language
    name_en: str
    name_de: str
    name_fr: str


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


class MoneyIn(Schema):
    """An amount as text, e.g. {"amount": "12.50", "currency": "CHF"}; never a JSON number."""

    model_config = ConfigDict(extra="forbid")

    amount: str = Field(pattern=r"^[0-9]{1,7}(\.[0-9]{1,2})?$")
    currency: str = Field(max_length=3)

    @field_validator("currency")
    @classmethod
    def _known(cls, value):
        if value not in settings.CURRENCIES:
            raise PydanticCustomError("unknown_currency", "Unknown currency")
        return value

    @model_validator(mode="after")
    def _whole(self):
        if CURRENCIES[self.currency].sub_unit == 1 and Decimal(self.amount) % 1:
            raise PydanticCustomError("whole_amount", "This currency has no cents")
        return self

    def money(self):
        return Money(Decimal(self.amount), self.currency)


class Paging(PageNumberPagination):
    class Input(PageNumberPagination.Input):
        page: int = Field(1, ge=1, le=MAX_PAGE)


def paged(view_func):
    """Page-number paging: the response is ``items`` and ``count``. Declare the response as ``list[Row]``."""
    return paginate(Paging, page_size=PAGE_SIZE, max_page_size=MAX_PAGE_SIZE)(view_func)
