"""The public pages below /de/ and /fr/: every page, its links, the lines for search engines, and what isn't there."""

import re
from datetime import date
from unittest import mock

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import get_resolver, reverse
from django.utils import translation
from django_countries import countries

from core.languages import KNOWN
from core.models import UserProfile
from core.moved import OLD_APP_COOKIE
from core.public_pages import by_name, country_name
from core.templatetags.sl_format import sl_date
from core.tests_account_languages import Said
from core.tests_account_pages import Page
from core.tests_coverage import make_area, make_lift, square
from core.tests_languages import live_languages
from cost.models import ComparisonRate
from cost.tests.test_calculator import NOW, PRESALE_UNTIL, make_network, make_offer, make_ticket
from osm.models import SkiAreaNetworkMember

PUBLIC = {
    "landing": "",
    "coverage": "coverage/",
    "coverage_passes": "coverage/passes/",
    "season_pass_calculator": "season-pass-calculator/",
    "privacy_policy": "privacy/",
    "terms_of_service": "terms/",
}
# Whole texts of their own in each language: core/tests_legal_pages.py
LEGAL = ("privacy_policy", "terms_of_service")
# What else can be read signed out, and why it isn't below /de/
NOT_PUBLIC = {
    "account_inactive": "signing in: in the language of the browser",
    "account_login": "signing in: in the language of the browser",
    "account_reset_password": "signing in: in the language of the browser",
    "account_reset_password_done": "signing in: in the language of the browser",
    "account_reset_password_from_key": "signing in: in the language of the browser",
    "account_reset_password_from_key_done": "signing in: in the language of the browser",
    "account_signup": "signing in: in the language of the browser",
    "account_email_verification_sent": "signing in: in the language of the browser",
    "account_confirm_email": "signing in: in the language of the browser",
    "socialaccount_login_cancelled": "signing in: in the language of the browser",
    "admin:login": "Django's own, for staff",
}
ADDRESSES = re.compile(r'\s*<link rel="(?:canonical|alternate)"[^>]*>')
SWITCH = re.compile(r'<nav class="languages".*?</nav>', re.S)
# The same in every language: names, codes and figures
NAMES = re.compile(
    r"Slopelog|Strava|Railway|OpenStreetMap|Maintenance|solor\.dev|contact@slopelog\.com|English|Deutsch|Français|Marmot Alp|Larch Ridge|Évolène|Zermatt|Gebiet \d+|Two Peaks Card|Kosovo|France"
    r"|Larch Ridge \+ Marmot Alp|[\W\d]*(?:CHF|EUR)?[\W\d]*"
)


def name_of(language, name):
    return name if language == "en" else f"{language}:{name}"


def figures(html):
    """The amounts and numbers of a page in their order, without the words between them, dates and addresses."""
    main = re.search(r'(?s)<ol class="results">.*?</ol>', html)[0]
    text = re.sub(r"\d+\.? \S+ 20\d\d", "DATE", re.sub(r"<[^>]+>", " ", main))
    return re.findall(r"\d+(?:[\u202f.]\d+)*", text), re.findall(r'(?:width|x1|x2)="([^"]*)"', main)


@override_settings(TURNSTILE_SITE_KEY="")
class PublicPagesTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.marmot = make_area(1, "Marmot Alp", geom=square(7.0, 46.0))
        cls.larch = make_area(2, "Larch Ridge", "AT", geom=square(8.0, 46.0))
        cls.evolene = make_area(3, "Évolène", geom=square(9.0, 46.0))
        cls.zermatt = make_area(4, "Zermatt", "DE", geom=square(10.0, 46.0))
        for number in range(4):
            make_lift(100 + number, 7.0 + number, 46.0)
        for number, country in enumerate(("FR", "SE", "SI", "XK", "MK", "", "US", "NO"), 10):
            make_area(number, f"Gebiet {number}", country, geom=square(number, 46.0))
            make_lift(200 + number, number, 46.0)
        cls.unmapped = make_area(30, "Gebiet 30", geom=None)
        cls.network = make_network("Two Peaks Card", cls.marmot, cls.larch, cls.evolene, cls.zermatt, cls.unmapped)
        SkiAreaNetworkMember.objects.filter(member=cls.larch).update(max_days=2)
        make_offer(cls.network, 850)
        make_offer(cls.marmot, 700, presale_price=600, presale_until=PRESALE_UNTIL)
        make_ticket(cls.marmot, 70)
        make_ticket(cls.larch, 60, 72)

    def setUp(self):
        cache.clear()
        patcher = mock.patch("django.utils.timezone.now", return_value=NOW)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.enterContext(live_languages("de,fr"))

    def get(self, language, name, query="", status=200, **headers):
        cache.clear()  # the calculator's limit
        response = self.client.get(reverse(name_of(language, name)) + query, headers=headers)
        self.assertEqual(response.status_code, status)
        return response

    def queries(self):
        a, b, c = self.marmot.pk, self.larch.pk, self.zermatt.pk
        return {
            "a result": f"?in={a}:10&in={b}:4",
            "a price is missing": f"?in={a}:3&in={c}:4",
            "own price": f"?in={a}:3&in={c}:4:67.5-EUR",
            "unknown area": f"?in={a}:1&in=999999:3",
            "refused": f"?in={a}:101",
            "refused price": f"?in={a}:1:5-USD",
            "refused price of an area": f"?in={a}:1:1000-CHF",
            "nothing chosen": "?area=&days=",
        }

    def pages(self):
        """(name of the page and its state, URL name, query, status)"""
        yield from ((name, name, "", 200) for name in PUBLIC)
        for state, query in self.queries().items():
            refused = state.startswith(("refused", "nothing"))
            yield f"calculator, {state}", "season_pass_calculator", query, 400 if refused else 200


class EveryPageTests(PublicPagesTestCase):
    def test_the_addresses(self):
        """Search engines know them: they stay."""
        for name, path in PUBLIC.items():
            self.assertEqual(reverse(name), f"/{path}")
            self.assertEqual(reverse(f"de:{name}"), f"/de/{path}")
            self.assertEqual(reverse(f"fr:{name}"), f"/fr/{path}")

    def test_nothing_is_left_in_english(self):
        for state, name, query, status in self.pages():
            english = set(Said(self.get("en", name, query, status).content.decode()).texts)
            for language in ("de", "fr"):
                with self.subTest(state, language=language):
                    response = self.get(language, name, query, status)
                    html = response.content.decode()
                    self.assertIn(f'<html lang="{language}"', html)
                    self.assertEqual(response["Content-Language"], language)
                    same = {text for text in english & set(Said(html).texts) if not NAMES.fullmatch(text)}
                    self.assertEqual(same, set())
                    said = re.search(r"<title>(.*?)</title>", html)[1]
                    self.assertNotIn(said, self.get("en", name, query, status).content.decode())

    def test_descriptions(self):
        for name in ("landing", "season_pass_calculator"):
            found = {
                re.search(r'<meta name="description" content="([^"]+)"', self.get(code, name).content.decode())[1]
                for code in KNOWN
            }
            self.assertEqual(len(found), 3)

    def test_links_stay_in_the_language(self):
        english = {f"/{path}" for path in PUBLIC.values()}
        one_address = {reverse(name) for name in ("account_login", "account_signup")}
        # The pages of the account, and other sites
        of_legal = {reverse(name) for name in ("home", "data_export", "strava-connection", "account_delete")}
        of_legal |= {"mailto:contact@slopelog.com", "https://railway.com/"}
        of_legal.add("https://wiki.osmfoundation.org/wiki/Privacy_Policy")
        for state, name, query, status in self.pages():
            for language in KNOWN:
                with self.subTest(state, language=language):
                    html = self.get(language, name, query, status).content.decode()
                    page = SWITCH.sub("", html)
                    links = set(re.findall(r'(?:<a [^>]*href|<form [^>]*action)="([^"#?]+)', page))
                    prefix = "" if language == "en" else f"/{language}"
                    elsewhere = one_address
                    if name in LEGAL:  # the translations also lead to the English text, which counts
                        elsewhere = of_legal | {reverse(name)}
                    self.assertEqual(links - elsewhere - {prefix + path for path in english}, set())
                    for legal in LEGAL:
                        self.assertIn(reverse(name_of(language, legal)), links)
                    self.assertIn(f"{prefix}/", links)

    def test_whatever_the_browser_and_the_profile_say(self):
        user = User.objects.create_user("anna", "anna@example.com", "pw")
        UserProfile.objects.update_or_create(user=user, defaults={"language": "fr", "profile_confirmed": True})
        for signed_in in (False, True):
            if signed_in:
                self.client.force_login(user)
            for name in PUBLIC.keys() - ({"landing"} if signed_in else set()):
                for language in KNOWN:
                    with self.subTest(name, language=language, signed_in=signed_in):
                        page = self.get(language, name, **{"accept-language": "fr"})
                        self.assertContains(page, f'<html lang="{language}"')
            self.assertEqual(translation.get_language(), "en")

    def test_nothing_from_another_host(self):
        for state, name, query, status in self.pages():
            with self.subTest(state):
                html = ADDRESSES.sub("", self.get("de", name, query, status).content.decode())
                if name in LEGAL:
                    html = re.sub(r"<a [^>]*>", "", html)  # a link loads nothing
                self.assertNotRegex(html, r'(?:src|href|action)="(?:https?:)?//')

    def test_signed_in_the_front_page_leads_where_the_english_one_does(self):
        user = User.objects.create_user("anna", "anna@example.com", "pw")
        self.client.force_login(user)
        with override_settings(NEW_CLIENT_ENABLED=True, NEW_CLIENT_USER_IDS=frozenset([user.pk])):
            for address in ("/", "/de/", "/fr/"):
                self.assertRedirects(self.client.get(address), "/app/", fetch_redirect_response=False)
            self.client.cookies[OLD_APP_COOKIE] = "1"
            for address in ("/", "/de/", "/fr/"):
                self.assertRedirects(self.client.get(address), "/home/", fetch_redirect_response=False)

    def test_too_many_tries(self):
        address = reverse("de:season_pass_calculator") + f"?in={self.marmot.pk}:1"
        answers = [self.client.get(address, headers={"accept-language": "fr"}) for _ in range(11)]
        self.assertContains(answers[-1], "Zu viele Versuche", status_code=429)
        self.assertContains(answers[-1], '<a class="button" href="/de/">', status_code=429)
        self.assertNotContains(answers[-1], "hreflang", status_code=429)


class SearchEngineTests(PublicPagesTestCase):
    def addresses(self, language, name, query="", status=200):
        page = Page(self.get(language, name, query, status))
        links = [link for link in page.all("link") if link.get("rel") in ("canonical", "alternate")]
        self.assertEqual([link.get("rel") for link in links].count("canonical"), 1)
        (canonical,) = [link["href"] for link in links if link["rel"] == "canonical"]
        return canonical, {link["hreflang"]: link["href"] for link in links if link["rel"] == "alternate"}

    def test_each_page_names_itself_and_the_others(self):
        for state, name, query, status in self.pages():
            path = PUBLIC[name]
            every = {
                "en": f"http://testserver/{path}",
                "de": f"http://testserver/de/{path}",
                "fr": f"http://testserver/fr/{path}",
            }
            for language in KNOWN:
                with self.subTest(state, language=language):
                    canonical, others = self.addresses(language, name, query, status)
                    self.assertEqual(canonical, every[language])
                    self.assertEqual(others, every | {"x-default": every["en"]})

    def test_only_live_languages(self):
        with live_languages("de"):
            for language in ("en", "de"):
                self.assertEqual(set(self.addresses(language, "coverage")[1]), {"en", "de", "x-default"})
                self.assertNotContains(self.get(language, "coverage"), "/fr/")
        with live_languages(""):
            self.assertEqual(self.addresses("en", "coverage"), ("http://testserver/coverage/", {}))

    def test_the_switch(self):
        for state, name, query, status in self.pages():
            for language in KNOWN:
                with self.subTest(state, language=language):
                    html = self.get(language, name, query, status).content.decode()
                    (switch,) = SWITCH.findall(html)
                    links = re.findall(
                        r'<a href="([^"]*)" lang="(\w+)" hreflang="(\w+)"( aria-current="page")?>(\w+)', switch
                    )
                    kept = query.replace("&", "&amp;")
                    self.assertEqual(
                        links,
                        [
                            (
                                reverse(name_of(code, name)) + kept,
                                code,
                                code,
                                ' aria-current="page"' * (code == language),
                                word,
                            )
                            for code, word in zip(KNOWN, ("English", "Deutsch", "Français"))
                        ],
                    )
                    self.assertEqual(list(self.client.cookies), [])

    def test_the_switch_keeps_any_input(self):
        """Browsers send the query encoded, but a link by hand need not be: its bytes go on as they came."""
        query = b'area=1&days=\xc3\xa9"<%C3%A9 +'
        response = self.client.get("/season-pass-calculator/", QUERY_STRING=query.decode("latin-1"))
        self.assertEqual(response.context["request"].GET["days"], 'é"<é  ')
        (switch,) = SWITCH.findall(response.content.decode())
        self.assertIn('href="/de/season-pass-calculator/?area=1&amp;days=%C3%A9%22%3C%C3%A9%20+"', switch)

    def test_no_switch_elsewhere_or_with_one_language(self):
        self.assertNotContains(self.client.get(reverse("account_login")), 'class="languages"')
        with live_languages(""):
            self.assertNotContains(self.get("en", "landing"), 'class="languages"')


class NotThereTests(PublicPagesTestCase):
    def test_a_language_that_is_not_live(self):
        with live_languages("de"):
            for path in PUBLIC.values():
                for signed_in in (False, True):
                    with self.subTest(path, signed_in=signed_in):
                        if signed_in:
                            self.client.force_login(User.objects.get_or_create(username="anna")[0])
                        response = self.client.get(f"/fr/{path}")
                        self.assertEqual(response.status_code, 404)
                        self.assertNotContains(response, "/fr/", status_code=404)
                self.client.logout()

    def test_staff_read_it_before(self):
        self.client.force_login(User.objects.create_user("root", "root@example.com", "pw", is_staff=True))
        with live_languages(""):
            page = self.get("fr", "coverage")
            self.assertContains(page, "Domaines skiables couverts")
            self.assertNotContains(page, "hreflang")

    def test_only_the_public_pages(self):
        for path in (
            "app/",
            "app/sw.js",
            "api/v1/",
            "api/season-stats/",
            "accounts/login/",
            "home/",
            "premium/",
            "xx/",
        ):
            with self.subTest(path):
                self.assertEqual(self.client.get(f"/de/{path}").status_code, 404)
        self.assertEqual(self.client.get("/en/").status_code, 404)
        self.assertEqual(self.client.get("/it/").status_code, 404)

    def test_every_page_that_can_be_read_signed_out_is_translated_or_has_a_reason(self):
        values = {
            "uidb36": "1",
            "key": "x",
            "token": "x",
            "season": "2026-27",
            "extra_context": "x",
            "url": "x",
            "app_label": "auth",
            "content_type_id": 1,
            "object_id": 1,
        }

        def walk(patterns, namespace=""):
            for pattern in patterns:
                if hasattr(pattern, "url_patterns"):
                    inner = f"{namespace}{pattern.namespace}:" if pattern.namespace else namespace
                    if pattern.namespace not in ("silk", "de", "fr"):
                        yield from walk(pattern.url_patterns, inner)
                elif pattern.name:
                    fields = pattern.pattern.regex.groupindex
                    yield namespace + pattern.name, {name: values.get(name, 1) for name in fields}

        found, tried = set(), 0
        self.client.raise_request_exception = False
        for name, kwargs in walk(get_resolver().url_patterns):
            try:
                address = reverse(name, kwargs=kwargs)
            except Exception:
                continue  # part of the admin's own catch-all patterns
            tried += 1
            response = self.client.get(address)
            if response.status_code == 200 and response["Content-Type"].startswith("text/html"):
                found.add(name)
        self.assertGreater(tried, 150)
        self.assertEqual(found - set(PUBLIC) - set(NOT_PUBLIC), set(), "translate it or say why not")
        self.assertEqual(set(PUBLIC) | set(NOT_PUBLIC), found)


class CalculatorTests(PublicPagesTestCase):
    def test_the_same_result_in_every_language(self):
        ComparisonRate.objects.create(currency="EUR", chf="0.95", valid_from=date(2026, 1, 1))
        for state, query in self.queries().items():
            if state.startswith(("refused", "nothing")):
                continue
            with self.subTest(state):
                pages = [self.get(code, "season_pass_calculator", query).content.decode() for code in KNOWN]
                english, *others = [figures(page) for page in pages]
                self.assertTrue(english[1])
                # "Covers 3 of your 7 days" has its numbers in this order in all of them
                for found in others:
                    self.assertEqual(found, english)
                fields = [re.findall(r'(?:value|min|max|step|id|for|name)="([^"]*)"', page) for page in pages]
                self.assertEqual(*[sorted(values) for values in fields[1:]])

    def test_a_price_with_a_comma_is_the_one_with_a_point(self):
        area = self.zermatt.pk
        for language in KNOWN:
            for price in ("67.50", "67,50", " 67,5 "):
                with self.subTest(price, language=language):
                    query = f"?area={area}&days=4&own-{area}-EUR={price}"
                    response = self.get(language, "season_pass_calculator", query, 302)
                    address = reverse(name_of(language, "season_pass_calculator"))
                    self.assertEqual(response["Location"], f"{address}?in={area}:4:67.5-EUR#result")
            page = self.get(language, "season_pass_calculator", f"?in={area}:4:67.5-EUR")
            self.assertContains(page, 'value="67.5"')
            # A number field drops the comma while one types: "6,50" would become 650
            field = re.search(r'<input id="own-[^>]*>', page.content.decode())[0]
            self.assertIn('type="text" ', field)
            self.assertIn('inputmode="decimal"', field)
            wrong = self.get(language, "season_pass_calculator", f"?area={area}&days=4&own-{area}-EUR=1000,50", 400)
            self.assertContains(wrong, 'role="alert"', status_code=400)
            refused = self.get(language, "season_pass_calculator", f"?area={area}&days=101&own-{area}-EUR=67,50", 400)
            self.assertContains(refused, 'value="67.5"', status_code=400)
        self.get("de", "season_pass_calculator", f"?area={area}&days=4&own-{area}-EUR=1,000", 400)

    def test_a_large_number_has_no_separator_where_a_browser_reads_it(self):
        area = make_area(5, "Large")
        type(area).objects.filter(pk=area.pk).update(id=1234567)
        make_offer(type(area).objects.get(pk=1234567), 700)
        for language in KNOWN:
            self.assertContains(self.get(language, "season_pass_calculator"), '<option value="1234567">')

    def test_dates(self):
        with translation.override("de"):
            self.assertEqual(sl_date(date(2027, 4, 30)), "30. Apr. 2027")
        with translation.override("fr"):
            self.assertEqual(sl_date(date(2027, 4, 30)), "30 avr. 2027")
            self.assertEqual(sl_date(date(2027, 2, 4)), "4 févr. 2027")
            self.assertEqual(sl_date(None), "")
        self.assertContains(self.get("de", "season_pass_calculator"), "CHF\xa0600 bis 30. Apr. 2027, danach CHF\xa0700")


class ListTests(PublicPagesTestCase):
    def countries(self, language):
        return [name for name, _areas in self.get(language, "coverage").context["countries"]]

    def test_countries_by_their_names_in_the_language(self):
        self.assertEqual(
            self.countries("de"),
            ["Deutschland", "Frankreich", "Kosovo", "Nordmazedonien", "Norwegen", "Österreich", "Schweden", "Schweiz"]
            + ["Slowenien", "Vereinigte Staaten von Amerika", "Andere"],
        )
        self.assertEqual(
            self.countries("fr"),
            ["Allemagne", "Autriche", "États-Unis d’Amérique", "France", "Kosovo", "Macédoine du Nord", "Norvège"]
            + ["Slovénie", "Suède", "Suisse", "Autres"],
        )

    def test_english_as_before(self):
        self.assertEqual(
            self.countries("en"),
            ["Austria", "France", "Germany", "Kosovo", "North Macedonia", "Norway", "Slovenia", "Sweden"]
            + ["Switzerland", "United States of America", "Other"],
        )

    def test_areas_of_the_calculator(self):
        make_offer(self.evolene, 500)
        for language in KNOWN:
            names = [name for _id, name in self.get(language, "season_pass_calculator").context["areas"]]
            self.assertLess(names.index("Évolène"), names.index("Larch Ridge"))

    def test_areas_and_passes_by_name_in_every_language(self):
        oetz = make_area(40, "Ötzhang", geom=square(40, 46.0))
        zinne = make_area(41, "Zinnenberg", geom=square(41, 46.0))
        for number in (40, 41):
            make_lift(number, number, 46.0)
        make_network("Écrins Card", oetz, zinne)
        make_network("Fox Card", oetz, zinne)
        for language in KNOWN:
            with self.subTest(language):
                lists = [self.get(language, "coverage").context["countries"]]
                passes = self.get(language, "coverage_passes").context["passes"]
                self.assertEqual([one["name"] for one in passes], ["Écrins Card", "Fox Card", "Two Peaks Card"])
                lists += [one["countries"] for one in passes]
                swiss = [
                    [area["name"] for area in areas]
                    for one in lists
                    for name, areas in one
                    if name in ("Switzerland", "Schweiz", "Suisse")
                ]
                self.assertEqual(
                    swiss,
                    [["Évolène", "Marmot Alp", "Ötzhang", "Zinnenberg"]]
                    + [["Ötzhang", "Zinnenberg"]] * 2
                    + [["Évolène", "Gebiet 30", "Marmot Alp"]],
                )

    def test_the_number_on_the_front_page(self):
        with mock.patch("core.views._covered_areas", return_value=[{}] * 1234):
            for language, number in (("en", "1,230+"), ("de", "1\u202f230+"), ("fr", "1\u202f230+")):
                self.assertContains(self.get(language, "landing"), number)


class NameTests(SimpleTestCase):
    def test_by_name(self):
        names = ["Zermatt", "Évolène", "Ötztal", "Olten", "Oz", "evian"]
        for language in ("en-us", "de", "fr"):
            with translation.override(language):
                self.assertEqual(sorted(names, key=by_name), ["evian", "Évolène", "Olten", "Ötztal", "Oz", "Zermatt"])
        names = ["Zell", "Øvre", "Oz", "Łomnica", "Lyss", "Loma", "Ærø", "Affe"]
        ordered = ["Ærø", "Affe", "Loma", "Łomnica", "Lyss", "Øvre", "Oz", "Zell"]
        self.assertEqual(sorted(names, key=by_name), ordered)
        # The order doesn't depend on the one before
        self.assertEqual(sorted(["Évian", "Evian"], key=by_name), sorted(["Evian", "Évian"], key=by_name))

    def test_no_german_country_with_sharp_s(self):
        with translation.override("de"):
            self.assertEqual(country_name("BY"), "Belarus")
            self.assertEqual([code for code in countries.countries if "ß" in country_name(code)], [])

    def test_country_names(self):
        for language, name in (("en", "Austria"), ("de", "Österreich"), ("fr", "Autriche")):
            with translation.override(language):
                self.assertEqual(country_name("AT"), name)
                self.assertEqual((country_name(""), country_name(None), country_name("ZZ")), ("", "", ""))
