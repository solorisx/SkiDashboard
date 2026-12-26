"""Alpine date, time and number formats, in one place.

The date filters use ``expects_localtime`` so they follow the active time zone, ``{% timezone %}`` included.
``static/js/format.js`` applies the same number rule in the browser.
"""

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django import template
from django.template.defaultfilters import date
from django.utils.translation import get_language

register = template.Library()

DATE_FORMAT = "j M Y"
DATE_FORMATS = {"de": "j. N Y", "fr": "j N Y"}  # "30. Apr. 2027", "30 avr. 2027"
# Months that Django and the app (web/src/format.ts) shorten differently
MONTHS = {("de", 4): ("April", "Apr."), ("fr", 2): ("fév.", "févr.")}
DATETIME_FORMAT = "j M Y, H:i"
SHORT_DATE_FORMAT = "d.m.Y"
DAY_MONTH_FORMAT = "j M"  # start of a date range, where the end carries the year
TIME_FORMAT = "H:i"
THOUSANDS_SEPARATOR = "\u202f"  # narrow no-break space


@register.filter(expects_localtime=True)
def sl_date(value):
    language = (get_language() or "")[:2]
    text = date(value, DATE_FORMATS.get(language, DATE_FORMAT))
    month = MONTHS.get((language, value.month)) if text else None
    return text.replace(*month) if month else text


@register.filter(expects_localtime=True)
def sl_datetime(value):
    return date(value, DATETIME_FORMAT)


@register.filter(expects_localtime=True)
def sl_short_date(value):
    return date(value, SHORT_DATE_FORMAT)


@register.filter(expects_localtime=True)
def sl_day_month(value):
    return date(value, DAY_MONTH_FORMAT)


@register.filter(expects_localtime=True)
def sl_time(value):
    return date(value, TIME_FORMAT)


@register.filter
def num(value, decimals=0):
    """Group thousands, rounding halves away from zero; "" for None and anything that is not a number.

    An explicit leading "+" (as on the dashboard's season deltas) is kept.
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
    return sign + f"{number:,f}".replace(",", THOUSANDS_SEPARATOR)
