"""Alpine date, time and number formats, in one place. German and French as web/src/format.ts writes them.

Dates and numbers are in the active language. The pages of the old app have none, and are English.

The date filters use ``expects_localtime`` so they follow the active time zone, ``{% timezone %}`` included.
``static/js/format.js`` applies the same number rule in the browser.
"""

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django import template
from django.template.defaultfilters import date
from django.utils.translation import get_language

register = template.Library()

DATE_FORMAT = "j M Y"
SHORT_DATE_FORMAT = "d.m.Y"
DAY_MONTH_FORMAT = "j M"  # start of a date range, where the end carries the year
LONG_DATE_FORMAT = "j F Y"
TIME_FORMAT = "H:i"
THOUSANDS_SEPARATOR = "\u202f"  # narrow no-break space

# Ours, because Django's short names differ ("24 Dez 2026"). As ``Intl`` writes them for de-CH and fr-CH in the app
SHORT_MONTHS = {
    "de": "Jan. Feb. März Apr. Mai Juni Juli Aug. Sept. Okt. Nov. Dez.".split(),
    "fr": "janv. févr. mars avr. mai juin juil. août sept. oct. nov. déc.".split(),
}
LONG_MONTHS = {
    "de": "Januar Februar März April Mai Juni Juli August September Oktober November Dezember".split(),
    "fr": "janvier février mars avril mai juin juillet août septembre octobre novembre décembre".split(),
}


def _language():
    return (get_language() or "en")[:2]


def _date(value, english):
    """``value`` in the active language, by the ``english`` format of the day, the month and perhaps the year."""
    language = _language()
    if language not in SHORT_MONTHS:
        return date(value, english)
    numbers = date(value, "j n Y").split()
    if not numbers:
        return ""
    day, month, year = numbers
    name = (LONG_MONTHS if "F" in english else SHORT_MONTHS)[language][int(month) - 1]
    text = f"{day}{'.' if language == 'de' else ''} {name}"
    return f"{text} {year}" if "Y" in english else text


@register.filter(expects_localtime=True)
def sl_date(value):
    return _date(value, DATE_FORMAT)


@register.filter(expects_localtime=True)
def sl_long_date(value):
    return _date(value, LONG_DATE_FORMAT)


@register.filter(expects_localtime=True)
def sl_datetime(value):
    day = sl_date(value)
    return f"{day}, {sl_time(value)}" if day else ""


@register.filter(expects_localtime=True)
def sl_short_date(value):
    return date(value, SHORT_DATE_FORMAT)


@register.filter(expects_localtime=True)
def sl_day_month(value):
    return _date(value, DAY_MONTH_FORMAT)


@register.filter(expects_localtime=True)
def sl_time(value):
    return date(value, TIME_FORMAT)


@register.filter
def num(value, decimals=0):
    """Group thousands, rounding halves away from zero; "" for None and anything that is not a number.

    In French with a decimal comma: for money use ``amount``. An explicit leading "+" (as on the dashboard's season deltas) is kept.
    """
    text = str(value).strip()
    try:
        number = Decimal(text).quantize(Decimal(1).scaleb(-int(decimals)), rounding=ROUND_HALF_UP)
    except (InvalidOperation, TypeError, ValueError):
        return ""
    if not number.is_finite():
        return ""
    if not number:
        number = abs(number)  # no "-0"
    sign = "+" if text.startswith("+") and number else ""
    text = sign + f"{number:,f}".replace(",", THOUSANDS_SEPARATOR)
    return text.replace(".", ",") if _language() == "fr" else text


def amount(value, decimals=0):
    """As ``num``, for the figure of an amount of money: with a point in every language."""
    return num(value, decimals).replace(",", ".")
