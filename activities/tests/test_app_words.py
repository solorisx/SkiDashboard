"""The mail after a ski day and the pictures call things as the app does, in every language."""

import re

from django.conf import settings
from django.test import SimpleTestCase
from django.utils import translation

from core.languages import KNOWN

# Our English text (a plural as a pair) -> the app's text in web/src/messages/<language>/<file>.ts
SAME = {
    ("%(count)s piste", "%(count)s pistes"): ("app", "count.pistes"),
    ("%(count)s lift", "%(count)s lifts"): ("app", "count.lifts"),
    ("%(count)s run", "%(count)s runs"): ("app", "count.runs"),
    ("%(count)s new piste", "%(count)s new pistes"): ("app", "new.pistes"),
    ("%(count)s new lift", "%(count)s new lifts"): ("app", "new.lifts"),
    ("%(count)s lift ride", "%(count)s lift rides"): ("app", "day.liftRides"),
    ("%(count)s day", "%(count)s days"): ("app", "line.days"),
    ("%(count)s ski day", "%(count)s ski days"): ("season", "recap.days"),
    "%(metres)s m down": ("app", "day.descent"),
    "First this season: %(what)s": ("app", "day.seasonFirsts"),
    "First this season": ("app", "day.newSeason"),
    "Unnamed lift": ("app", "day.unnamedLift"),
    "Unnamed piste": ("app", "day.unnamedPiste"),
    "Piste %(ref)s": ("app", "day.pisteNumber"),
    "and %(more_names)s more": ("app", "day.moreNew"),
    "This day is still being analysed": ("app", "day.processing"),
    "metres down": ("app", "stat.descent"),
    "Distance skied": ("app", "stat.distance"),
    "Longest run": ("app", "stat.longestRun"),
    "Lift rides": ("app", "stat.liftRides"),
    "Day of the season": ("app", "stat.seasonDay"),
    "Season %(season)s": ("app", "days.season"),
    "%(amount)s a ski day": ("season", "recap.cost.aDay"),
    "At least %(amount)s a ski day": ("season", "recap.cost.aDay.atLeast"),
}


def plain(text):
    """The names of the figures differ: "%(count)s lifts" and "{count} lifts"."""
    return re.sub(r"%\(\w+\)s|\{\w+\}", "{}", text)


class AppWordTests(SimpleTestCase):
    def test_the_words_of_the_app(self):
        for language in KNOWN:
            folder = settings.BASE_DIR / "web" / "src" / "messages" / language
            app = {
                name: dict(re.findall(r'^\s*"([\w.]+)":\s*"([^"]*)"', (folder / f"{name}.ts").read_text(), re.M))
                for name in ("app", "season")
            }
            for ours, (file, key) in SAME.items():
                with self.subTest(language=language, text=ours), translation.override(language):
                    if isinstance(ours, str):
                        found, theirs = [translation.gettext(ours)], [app[file][key]]
                    else:
                        found = [translation.ngettext(*ours, number) for number in (1, 2)]
                        theirs = [app[file][f"{key}.{form}"] for form in ("one", "other")]
                    self.assertEqual([plain(text) for text in found], [plain(text) for text in theirs])
