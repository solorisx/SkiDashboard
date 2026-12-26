"""Counts in words, in the active language: for the mail after a ski day and the pictures. As in web/src/messages/."""

from django.utils.translation import ngettext

from core.templatetags.sl_format import num


def count_text(what, number):
    """ "1 lift", "3 new pistes"; ``what`` is a key of the table."""
    text = {
        "pistes": ngettext("%(count)s piste", "%(count)s pistes", number),
        "lifts": ngettext("%(count)s lift", "%(count)s lifts", number),
        "new pistes": ngettext("%(count)s new piste", "%(count)s new pistes", number),
        "new lifts": ngettext("%(count)s new lift", "%(count)s new lifts", number),
        "runs": ngettext("%(count)s run", "%(count)s runs", number),
        "lift rides": ngettext("%(count)s lift ride", "%(count)s lift rides", number),
        "ski days": ngettext("%(count)s ski day", "%(count)s ski days", number),
        "days": ngettext("%(count)s day", "%(count)s days", number),
        "in areas": ngettext("in %(count)s area", "in %(count)s areas", number),
        # Lifts and pistes together, and areas
        "new": ngettext("%(count)s new", "%(count)s new", number),
        "more areas": ngettext("+ %(count)s more", "+ %(count)s more", number),
    }[what]
    return text % {"count": num(number)}


def count_texts(counts, new=False):
    """["3 new pistes", "1 new lift"] of {"pistes": 3, "lifts": 1}, without those that are zero."""
    return [count_text(f"new {kind}" if new else kind, counts[kind]) for kind in ("pistes", "lifts") if counts[kind]]
