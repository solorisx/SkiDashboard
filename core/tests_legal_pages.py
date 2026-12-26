"""The privacy page and the terms exist as one whole text per language. These tests keep the three together."""

import hashlib
import re
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils.html import strip_tags

from core.languages import KNOWN
from core.tests_languages import live_languages
from core.tests_privacy_page import DEFAULT_TILES, SWITCHES_OFF, SWITCHES_ON

TEMPLATES = Path(settings.BASE_DIR) / "core/templates/base"
PAGES = {"privacy": "privacy_policy", "terms": "terms_of_service"}
TRANSLATIONS = [language for language in KNOWN if language != "en"]
FIRST = {
    "de": "Das ist eine Übersetzung. Weicht sie vom englischen Text ab, gilt der englische.",
    "fr": "Ceci est une traduction. Si elle diffère du texte anglais, c’est le texte anglais qui fait foi.",
}
DATES = {
    "privacy": ("26 December 2026", "26. Dezember 2026", "26 décembre 2026"),
    "terms": ("3 February 2027", "3. Februar 2027", "3 février 2027"),
}
PARTS = re.compile(r"<(h[1-6]|p|li|ul|ol|table|strong)\b")
FIRST_SENTENCE = re.compile(r'\s*<p id="translation">(.*?)</p>', re.S)


def source(page, language="en"):
    return (TEMPLATES / (f"{page}.html" if language == "en" else f"{page}_{language}.html")).read_text()


def plain(html):
    return " ".join(strip_tags(html).split())


class SourceTests(SimpleTestCase):
    def test_a_change_of_the_english_text_reaches_the_translations(self):
        for page in PAGES:
            english = hashlib.sha256(source(page).encode()).hexdigest()
            for language in TRANSLATIONS:
                with self.subTest(page, language=language):
                    self.assertEqual(
                        re.search(r"{# English text: (\w+) #}", source(page, language))[1],
                        english,
                        f"base/{page}.html is not the text that base/{page}_{language}.html translates. Change the "
                        f"translation too, also its date, and then its line to: {{# English text: {english} #}}",
                    )

    def test_the_same_switches_and_values(self):
        """In the source, so no part behind a switch is missed."""
        for page in PAGES:
            english = re.findall(r"{% (?:if|else|endif)[^%]*%}|{{[^}]*}}", source(page))
            for language in TRANSLATIONS:
                with self.subTest(page, language=language):
                    found = re.findall(r"{% (?:if|else|endif)[^%]*%}|{{[^}]*}}", source(page, language))
                    self.assertEqual(found, english)

    def test_the_tone(self):
        for page in PAGES:
            german = plain(source(page, "de"))
            self.assertNotRegex(german, r"ß|\bSie (?!werden nicht verkauft)|\bIhr(e[mnrs])?\b|\bIhnen\b|„|“|« | »")
            french = re.sub(r"<[^>]+>|{[{%].*?[}%]}", "", source(page, "fr").split("{% block main %}")[1])
            self.assertNotRegex(french, r"\b([Tt]u|[Tt]on|[Tt]es|[Tt]a|[Tt]oi)\b|'")
            self.assertNotRegex(french, r"[^\u202f][;:!?](\s|$)|«[^\u202f]|[^\u202f]»")


@override_settings(**DEFAULT_TILES)
class SameInAllTests(TestCase):
    def setUp(self):
        self.enterContext(live_languages("de,fr"))

    def article(self, page, language):
        name = PAGES[page] if language == "en" else f"{language}:{PAGES[page]}"
        response = self.client.get(reverse(name))
        self.assertContains(response, f'<html lang="{language}"')
        return re.search(r"<article.*?</article>", response.content.decode(), re.S)[0]

    def test_the_same_headings_paragraphs_entries_and_links(self):
        for switches in (SWITCHES_ON, SWITCHES_OFF):
            for page in PAGES:
                with override_settings(**switches):
                    english = self.article(page, "en")
                    others = {language: self.article(page, language) for language in TRANSLATIONS}
                self.assertGreater(len(PARTS.findall(english)), 25)
                for language, html in others.items():
                    with self.subTest(page, language=language, on=switches["PREMIUM_ENABLED"]):
                        html, taken = FIRST_SENTENCE.subn("", html)
                        self.assertEqual(taken, 1)
                        self.assertEqual(PARTS.findall(html), PARTS.findall(english))
                        for part in (r'href="([^"]*)"', r"\d+"):  # figures: 24 hours, 30 days, 100%
                            self.assertEqual(re.findall(part, html), re.findall(part, english))

    def test_the_first_sentence_says_which_text_counts(self):
        for page, name in PAGES.items():
            self.assertNotIn('id="translation"', self.article(page, "en"))
            for language in TRANSLATIONS:
                with self.subTest(page, language=language):
                    html = self.article(page, language)
                    first = re.search(r"</h1>" + FIRST_SENTENCE.pattern, html, re.S)
                    self.assertEqual(plain(first[1]), FIRST[language])
                    self.assertEqual(re.findall(r'href="([^"]*)"', first[1]), [reverse(name)])

    def test_the_same_date(self):
        # The terms name the day on which they are read
        with mock.patch("django.template.defaulttags.datetime") as clock:
            clock.now.return_value = datetime(2027, 2, 3, 12, tzinfo=timezone.utc)
            for page, dates in DATES.items():
                for language, date in zip(KNOWN, dates):
                    with self.subTest(page, language=language):
                        said = plain(re.search(r'<p class="help">(.*?)</p>', self.article(page, language))[1])
                        self.assertEqual(said.split(": ")[1], date)

    def test_the_named_heading_is_there(self):
        for language, quoted in (("en", '"(What[^"]*)"'), ("de", "«(.*?)»"), ("fr", "« (.*?) »")):
            html = self.article("privacy", language)
            self.assertIn(f"<h2>{re.search(quoted, plain(html))[1]}</h2>", html)

    def test_mails_the_app_and_strava_lead_to_the_english_address(self):
        self.assertEqual([reverse(name) for name in PAGES.values()], ["/privacy/", "/terms/"])
        with live_languages(""):
            for page in PAGES:
                self.article(page, "en")
                self.assertEqual(self.client.get(f"/de/{page}/").status_code, 404)
