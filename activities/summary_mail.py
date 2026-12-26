"""The mail after a ski day: what was new on it, by the rule of the Day page, in subject, HTML and text."""

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.formats import date_format

from activities import days
from activities.devices import shown_device
from activities.utils.seasons import local_date
from core.new_client import client_enabled_for, day_path
from core.templatetags.sl_format import num
from core.unsubscribe import make_token

MAX_NAMES = 8


def _count(number, word):
    return f"{num(number)} {word}{'' if number == 1 else 's'}"


def _counts(counts, adjective=""):
    """ "3 new pistes, 1 new lift", as web/src/days/newText.ts, or "" """
    return ", ".join(
        _count(counts[kind], adjective + word)
        for kind, word in (("pistes", "piste"), ("lifts", "lift"))
        if counts[kind]
    )


def _one_line(text):
    """A name from the map without line breaks, which a subject must not have. None gives ""."""
    return " ".join((text or "").split())


def _new_names(laps):
    """Names of what was new ever, pistes first."""
    pistes = [
        _one_line(piste["name"]) or f"Piste {_one_line(piste['ref'])}"
        for lap in laps
        for piste in lap["pistes"]
        if piste["is_new_ever"]
    ]
    lifts = [_one_line(lift["name"]) or "Unnamed lift" for lap in laps for lift in lap["lifts"] if lift["is_new_ever"]]
    return pistes + lifts


def _headline(laps, area, date):
    new, first = days.new_counts(laps), days.new_counts(laps, "is_new_season")
    if any(new.values()):
        what = _counts(new, "new ")
    elif any(first.values()):
        what = f"First this season: {_counts(first)}"
    else:
        # A lap with nothing but unnamed pistes that don't count is no run
        runs = sum(bool(lap["lifts"] or lap["pistes"]) for lap in laps)
        lifts = len({lift["lift_id"] for lap in laps for lift in lap["lifts"]})
        what = ", ".join(_count(number, word) for number, word in ((runs, "run"), (lifts, "lift")) if number)
        if not what:
            return f"Your ski day at {area}" if area else f"Your ski day on {date}"
    return f"{what} at {area}" if area else what


def _context(activity):
    from api.base import Scope  # imports the parser

    user = activity.user
    scope = Scope(user)
    bounds = days.season_of(activity)[1]
    laps = list(days.day_rides(scope, user, [activity.pk], bounds)[activity.pk].values())
    area = _one_line(activity.ski_area.name) if activity.ski_area else ""
    date = date_format(local_date(activity), "j F Y")

    descent = round(activity.total_descent or 0)
    lift_rides = sum(len(lap["lifts"]) for lap in laps)
    figures = [
        f"{num(descent)} m down" if descent > 0 else "",
        _count(lift_rides, "lift ride") if lift_rides else "",
        f"day {days.season_day(scope, activity, bounds)} of your season",
    ]
    names = _new_names(laps)
    headline = _headline(laps, area, date)

    site_url = getattr(settings, "SITE_URL", None)
    if not site_url:
        allowed_hosts = getattr(settings, "ALLOWED_HOSTS", [])
        if allowed_hosts and allowed_hosts[0]:
            site_url = f"https://{allowed_hosts[0]}"
        else:
            site_url = "https://www.slopelog.com"  # fallback

    return {
        "headline": headline,
        # The headline names the area, and the date of a day without rides or area: neither is said twice
        "date_line": "" if date in headline else date,
        # Data from a device names it, directly under the heading
        "device": shown_device(activity.device_name) or "",
        "names": names[:MAX_NAMES],
        "more_names": max(len(names) - MAX_NAMES, 0),
        "figures": " · ".join(filter(None, figures)),
        "day_url": f"{site_url}{day_path(user, activity.pk)}",
        "next_url": f"{site_url}/app/next" if not names and client_enabled_for(user) else "",
        "settings_url": f"{site_url}{reverse('profile_management')}",
        "unsubscribe_url": f"{site_url}{reverse('summary_email_unsubscribe', args=[make_token(user.pk)])}",
    }


def build(activity, from_email) -> EmailMultiAlternatives:
    """The mail for the day, not yet sent."""
    context = _context(activity)
    email = EmailMultiAlternatives(
        subject=context["headline"],
        body=render_to_string("emails/activity_summary.txt", context),
        from_email=from_email,
        to=[activity.user.email],
        headers={
            "List-Unsubscribe": f"<{context['unsubscribe_url']}>",
            "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
        },
    )
    email.attach_alternative(render_to_string("emails/activity_summary.html", context), "text/html")
    return email
