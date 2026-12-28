"""The mail after a ski day: what was new on it, by the rule of the Day page, in subject, HTML and text.

It is in the language of its receiver.
"""

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import translation
from django.utils.translation import gettext

from activities import days
from activities.devices import shown_device
from activities.utils.counts import count_text, count_texts
from activities.utils.day_image import _colours as grade_colours, _name as ride_name
from activities.utils.image_basics import one_line
from activities.utils.seasons import activity_timezone, local_date
from core.languages import language_of
from core.new_client import client_enabled_for, day_path
from core.templatetags.sl_format import num, sl_long_date
from core.unsubscribe import make_token

MAX_NAMES = 8


def _piste_name(piste, colours):
    """As in the picture of the day; of one called after a lift also the colour, which a sign shows there."""
    name = ride_name(piste)
    colour = colours.get(piste["difficulty"])
    if piste["name"] or piste["ref"] or not (piste["place"] and colour):
        return name
    colour = {"green": gettext("green"), "blue": gettext("blue"), "red": gettext("red"), "black": gettext("black")}[
        colour
    ]
    return f"{name} ({colour})"  # the same in every language of ours


def _new_names(laps, colours):
    """Names of what was new ever, pistes first. ``colours`` are those of the grades where the day was."""
    pistes = [_piste_name(piste, colours) for lap in laps for piste in lap["pistes"] if piste["is_new_ever"]]
    lifts = [ride_name(lift) for lap in laps for lift in lap["lifts"] if lift["is_new_ever"]]
    return pistes + lifts


def _headline(laps, area, date):
    new, first = days.new_counts(laps), days.new_counts(laps, "is_new_season")
    if any(new.values()):
        what = ", ".join(count_texts(new, new=True))
    elif any(first.values()):
        text = gettext("First this season: %(what)s at %(area)s") if area else gettext("First this season: %(what)s")
        return text % {"what": ", ".join(count_texts(first)), "area": area}
    else:
        # A lap with nothing but unnamed pistes that don't count is no run
        runs = sum(bool(lap["lifts"] or lap["pistes"]) for lap in laps)
        lifts = len({lift["lift_id"] for lap in laps for lift in lap["lifts"]})
        what = ", ".join(count_text(kind, number) for kind, number in (("runs", runs), ("lifts", lifts)) if number)
        if not what:
            text = gettext("Your ski day at %(area)s") if area else gettext("Your ski day on %(date)s")
            return text % {"area": area, "date": date}
    return gettext("%(what)s at %(area)s") % {"what": what, "area": area} if area else what


def _context(activity):
    from api.base import Scope  # imports the parser

    user = activity.user
    scope = Scope(user)
    bounds = days.season_of(activity)[1]
    laps = list(days.day_rides(scope, user, [activity.pk], bounds, place_names=True)[activity.pk].values())
    area = one_line(activity.ski_area.name) if activity.ski_area else ""
    date = sl_long_date(local_date(activity))

    descent = round(activity.total_descent or 0)
    lift_rides = sum(len(lap["lifts"]) for lap in laps)
    figures = [
        gettext("%(metres)s m down") % {"metres": num(descent)} if descent > 0 else "",
        count_text("lift rides", lift_rides) if lift_rides else "",
        gettext("day %(day)s of your season") % {"day": days.season_day(scope, activity, bounds)},
    ]
    names = _new_names(laps, grade_colours(str(activity_timezone(activity))))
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
    # The worker's language is that of whatever it did before
    with translation.override(language_of(activity.user)):
        context = _context(activity)
        text = render_to_string("emails/activity_summary.txt", context)
        html = render_to_string("emails/activity_summary.html", context)
    email = EmailMultiAlternatives(
        subject=context["headline"],
        body=text,
        from_email=from_email,
        to=[activity.user.email],
        headers={
            "List-Unsubscribe": f"<{context['unsubscribe_url']}>",
            "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
        },
    )
    email.attach_alternative(html, "text/html")
    return email
