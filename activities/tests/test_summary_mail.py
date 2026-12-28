"""The mail after a ski day. Invented rows; mail only goes to ``mail.outbox``."""

import json
import re
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core import mail
from django.test import TestCase, override_settings
from django.utils import translation

from activities import summary_mail, tasks
from activities.activity_parser import ActivityParser, process_track, sync_strava_activity
from activities.ingest.track import track_to_streams
from activities.models import Activity, LiftRide
from api.tests.support import make_activity, make_lap
from core.models import UserProfile
from core.tests_languages import live_languages
from osm.models import Aerialway, Piste, SkiArea, Station

from .test_days import DayRidesTestCase, at, make_lift, make_piste
from .test_process_track import make_track
from .test_strava_attach import strava_payload

SITE = "https://slopelog.example.test"


@override_settings(SITE_URL=SITE, DEFAULT_FROM_EMAIL="from@example.test", NEW_CLIENT_ENABLED=False)
class SummaryMailTestCase(DayRidesTestCase):
    def setUp(self):
        super().setUp()
        self.user.email = "skier@example.test"
        self.user.save()
        UserProfile.objects.update_or_create(user=self.user, defaults={"opt_in_summary_email": True})
        self.area = SkiArea.objects.create(osm_id=1, name="Test Area")

    def in_area(self, activity, area=None, **fields):
        Activity.objects.filter(pk=activity.pk).update(ski_area=area or self.area, **fields)
        return Activity.objects.get(pk=activity.pk)

    def send(self, activity):
        mail.outbox.clear()
        self.assertTrue(ActivityParser().send_activity_summary_email(activity))
        (message,) = mail.outbox
        return message.subject, message.body, message.alternatives[0][0]

    def assert_headline(self, activity, headline):
        subject, text, html = self.send(activity)
        self.assertEqual(subject, headline)
        self.assertIn(f"\n{headline}\n", text)
        self.assertIn(f">{headline}</h1>", html)


class Headlines(SummaryMailTestCase):
    def test_new_ever_in_singular_and_plural(self):
        one = self.ride(at(2026, 1, 10), make_lift(), make_piste("A"))
        self.assert_headline(self.in_area(one), "1 new piste, 1 new lift at Test Area")
        two = self.ride(at(2026, 1, 11), make_lift(), make_lift(), make_piste("B"), make_piste("C"))
        self.assert_headline(self.in_area(two), "2 new pistes, 2 new lifts at Test Area")

    def test_new_this_season(self):
        lift, other, piste = make_lift(), make_lift(), make_piste("A")
        self.ride(at(2025, 1, 10), lift, other, piste)
        self.assert_headline(
            self.in_area(self.ride(at(2026, 1, 10), lift, piste)), "First this season: 1 piste, 1 lift at Test Area"
        )
        self.assert_headline(self.in_area(self.ride(at(2026, 1, 11), other)), "First this season: 1 lift at Test Area")

    def test_an_unnamed_piste_is_new_on_its_first_day(self):
        lift, piste = make_lift(), make_piste()
        self.ride(at(2025, 1, 10), lift)
        first = self.in_area(self.ride(at(2026, 1, 10), lift, piste))
        self.assert_headline(first, "1 new piste at Test Area")
        self.assertIn("- Unnamed piste\n", self.send(first)[1])
        second = self.in_area(self.ride(at(2026, 1, 11), lift, piste))
        self.assert_headline(second, "1 run, 1 lift at Test Area")
        self.assertNotIn("Unnamed piste", self.send(second)[1])

    def test_an_unnamed_piste_is_called_after_its_lift_with_its_colour(self):
        lift = make_lift("Sonnbahn")
        for node in lift.way.nodes.all():
            lift.station_nodes.add(Station.objects.create(node=node))
        self.ride(at(2025, 1, 10), lift)
        # From the top of the lift
        piste = make_piste(difficulty="intermediate", line=((7.0, 46.01), (7.001, 46.005)))
        activity = self.ride(at(2026, 1, 10), lift, piste)
        self.assertIn("- Piste from Sonnbahn (red)\n", self.send(self.in_area(activity))[1])
        for language, name in (("de", "Piste ab Sonnbahn (rot)"), ("fr", "Piste depuis Sonnbahn (rouge)")):
            with self.subTest(language), live_languages("de,fr"):
                UserProfile.objects.filter(user=self.user).update(language=language)
                self.assertIn(f"- {name}\n", self.send(Activity.objects.get(pk=activity.pk))[1])
        Piste.objects.filter(pk=piste.pk).update(piste_difficulty=None)
        UserProfile.objects.filter(user=self.user).update(language="en")
        self.assertIn("- Piste from Sonnbahn\n", self.send(Activity.objects.get(pk=activity.pk))[1])

    def test_an_unnamed_new_lift_is_still_listed(self):
        activity = self.in_area(self.ride(at(2026, 1, 10), make_lift("Unnamed aerialway 1"), make_piste(length=200)))
        subject, text, _ = self.send(activity)
        self.assertEqual(subject, "1 new lift at Test Area")
        self.assertIn("- Unnamed lift\n", text)

    def test_nothing_new(self):
        lift, other, piste = make_lift(), make_lift(), make_piste("A")
        self.ride(at(2026, 1, 10), lift, other, piste)
        one = self.in_area(self.ride(at(2026, 1, 11), lift))
        self.assert_headline(one, "1 run, 1 lift at Test Area")
        two = self.ride(at(2026, 1, 12), lift)
        LiftRide.objects.create(lap=make_lap(two, 2), aerialway=other, timestamp=at(2026, 1, 12, 10))
        self.assert_headline(self.in_area(two), "2 runs, 2 lifts at Test Area")

    def test_no_rides(self):
        activity = make_activity(self.user, start_time=at(2026, 1, 10))
        self.assert_headline(activity, "Your ski day on 10 January 2026")
        self.assert_headline(self.in_area(activity), "Your ski day at Test Area")

    def test_area_and_date_are_said_once(self):
        activity = self.ride(at(2026, 1, 10), make_lift())
        _, text, html = self.send(self.in_area(activity))
        self.assertIn("\n1 new lift at Test Area\n10 January 2026\n\n", text)
        self.assertIn(">10 January 2026</p>", html)
        self.assertEqual(text.count("Test Area"), 1)
        self.assertEqual(html.count("Test Area"), 2)  # the title and the headline
        _, text, html = self.send(make_activity(self.user, start_time=at(2026, 1, 11)))
        self.assertEqual(text.count("11 January 2026"), 1)
        self.assertEqual(html.count("11 January 2026"), 2)

    def test_no_area(self):
        self.assert_headline(self.ride(at(2026, 1, 10), make_lift()), "1 new lift")


class Content(SummaryMailTestCase):
    def test_figures_and_the_local_date(self):
        lift = make_lift()
        self.ride(at(2026, 1, 8), lift)
        # 23:30 UTC is the next day in Tokyo
        activity = self.ride(at(2026, 1, 9).replace(hour=23, minute=30), lift, lift)
        activity = self.in_area(activity, timezone="Asia/Tokyo", total_descent=4210.4)
        _, text, html = self.send(activity)
        for part in (text, html):
            self.assertIn("10 January 2026", part)
            self.assertIn("4\u202f210 m down · 2 lift rides · day 2 of your season", part)
            # Nothing of the old mail
            for word in ("km/h", "Distance", "Completeness", "Badges", "New to you", "Where is something new?"):
                self.assertNotIn(word, part)

    @override_settings(NEW_CLIENT_ENABLED=True)
    def test_counts_equal_those_of_the_day_endpoint(self):
        lift, again, piste = make_lift(), make_lift(), make_piste("A")
        self.ride(at(2025, 1, 10), lift)
        activity = self.ride(at(2026, 1, 10), lift, again, piste)
        with override_settings(NEW_CLIENT_USER_IDS=frozenset({self.user.pk})):
            self.client.force_login(self.user)
            day = self.client.get(f"/api/v1/days/{activity.pk}").json()
        self.assertEqual((day["new"], day["new_in_season"]), ({"lifts": 1, "pistes": 1}, {"lifts": 2, "pistes": 1}))
        self.assert_headline(activity, "1 new piste, 1 new lift")

    def test_an_older_day_imported_later_has_its_own_new(self):
        lift = make_lift()
        newer = self.ride(at(2026, 1, 20), lift)
        older = self.ride(at(2025, 1, 20), lift)
        self.assert_headline(older, "1 new lift")
        self.assert_headline(newer, "First this season: 1 lift")

    def test_more_than_eight_names(self):
        lifts = [make_lift(f"Chair {number}") for number in range(5)]
        pistes = [make_piste(f"Run {number}") for number in range(7)]
        _, text, html = self.send(self.ride(at(2026, 1, 10), *lifts, *pistes))
        self.assertIn("- Run 0\n- Run 1\n", text)
        self.assertIn("- Run 6\n- Chair 0\nand 4 more\n", text)
        self.assertIn(">and 4 more</p>", html)
        self.assertEqual(html.count("<li "), 8)
        self.assertNotIn("Chair 1", text + html)

    def test_unnamed_numbered_and_excluded(self):
        unnamed = make_lift("Unnamed aerialway 123")
        carpet = make_lift("Carpet", kind="magic_carpet")
        UserProfile.objects.filter(user=self.user).update(excluded_lift_types=["magic_carpet"])
        self.user = User.objects.get(pk=self.user.pk)
        self.user.email = "skier@example.test"
        _, text, html = self.send(self.ride(at(2026, 1, 10), unnamed, carpet, make_piste(ref="5"), make_piste()))
        for name in ("Piste 5", "Unnamed lift"):
            self.assertIn(f"- {name}\n", text)
            self.assertIn(f">{name}</li>", html)
        self.assertNotIn("Carpet", text + html)
        self.assertNotIn("Unnamed piste", text + html)
        self.assertIn("1 new piste, 1 new lift", text)

    def test_names_are_escaped_in_html_only_and_keep_the_subject_on_one_line(self):
        area = SkiArea.objects.create(osm_id=2, name="Tom's\r\nAlp & <b>Co</b>")
        lift = make_lift("O'Hara &\n<Sons>")
        subject, text, html = self.send(self.in_area(self.ride(at(2026, 1, 10), lift), area))
        self.assertEqual(subject, "1 new lift at Tom's Alp & <b>Co</b>")
        self.assertIn("- O'Hara & <Sons>\n", text)
        self.assertIn("1 new lift at Tom's Alp & <b>Co</b>\n", text)
        self.assertIn("O&#x27;Hara &amp; &lt;Sons&gt;", html)
        self.assertIn("Tom&#x27;s Alp &amp; &lt;b&gt;Co&lt;/b&gt;", html)
        self.assertNotIn("<Sons>", html)
        self.assertNotIn("<b>", html)

    def test_links_without_the_client(self):
        activity = self.ride(at(2026, 1, 10), make_lift())
        self.ride(at(2025, 1, 10), LiftRide.objects.get().aerialway)
        _, text, html = self.send(activity)
        for part in (text, html):
            self.assertIn(f"{SITE}/activities/{activity.pk}/", part)
            self.assertNotIn("/app/", part)

    @override_settings(NEW_CLIENT_ENABLED=True)
    def test_links_with_the_client(self):
        lift = make_lift()
        first = self.ride(at(2026, 1, 10), lift)
        second = self.ride(at(2026, 1, 11), lift)
        with override_settings(NEW_CLIENT_USER_IDS=frozenset({self.user.pk})):
            for activity, asks in ((first, False), (second, True)):
                _, text, html = self.send(activity)
                for part in (text, html):
                    self.assertIn(f"{SITE}/app/days/{activity.pk}", part)
                    self.assertNotIn("/activities/", part)
                    self.assertEqual(f"{SITE}/app/next" in part, asks)


@override_settings(DEFAULT_FROM_EMAIL="from@example.test")
class Device(SummaryMailTestCase):
    def day(self, device):
        return self.in_area(self.ride(at(2026, 1, 10), make_lift()), device_name=device)

    def test_named_once_under_the_heading_and_not_in_the_subject(self):
        subject, text, html = self.send(self.day("Garmin fēnix 6X"))
        self.assertNotIn("Garmin", subject)
        self.assertIn(f"\n{subject}\n10 January 2026 · Garmin fēnix 6X\n\n", text)
        self.assertIn(">10 January 2026 · Garmin fēnix 6X</p>", html)
        self.assertIn("margin: 0 0 8px; font-size: 26px", html)
        self.assertEqual((text.count("Garmin"), html.count("Garmin")), (1, 1))

    def test_as_it_is_shown(self):
        _, text, html = self.send(self.day("garmin edge_530"))
        for part in (text, html):
            self.assertIn("10 January 2026 · Garmin edge 530", part)

    def test_no_device_leaves_the_mail_as_it_was(self):
        activity = self.day(None)
        _, text, html = self.send(activity)
        self.assertIn("\n1 new lift at Test Area\n10 January 2026\n\n", text)
        self.assertIn(">10 January 2026</p>", html)
        with patch("activities.summary_mail.make_token", return_value="token"):  # it holds the second it is made in
            _, text, html = self.send(activity)
            self.assertEqual(self.send(self.in_area(activity, device_name="StravaGPX"))[1:], (text, html))

    def test_alone_where_the_heading_holds_the_date(self):
        activity = make_activity(self.user, start_time=at(2026, 1, 10))
        subject, text, html = self.send(activity)
        self.assertNotIn("</p>\n        <p", html.split("</h1>")[1].split("m down")[0])
        self.assertIn("margin: 0 0 24px; font-size: 26px", html)
        Activity.objects.filter(pk=activity.pk).update(device_name="Garmin fēnix 6X")
        subject, text, html = self.send(Activity.objects.get(pk=activity.pk))
        self.assertIn(f"\n{subject}\nGarmin fēnix 6X\n\n", text)
        self.assertIn(">Garmin fēnix 6X</p>", html)
        self.assertNotIn(" · Garmin", text + html)

    def test_escaped_in_html_only(self):
        _, text, html = self.send(self.day('A<b>&"x"'))
        self.assertIn(' · A<b>&"x"\n', text)
        self.assertIn(" · A&lt;b&gt;&amp;&quot;x&quot;</p>", html)
        self.assertNotIn("<b>", html)


class Languages(SummaryMailTestCase):
    """The language of the receiver, whatever the worker did before."""

    def setUp(self):
        super().setUp()
        self.enterContext(live_languages("de,fr"))

    def send_in(self, language, activity):
        UserProfile.objects.filter(user=self.user).update(language=language)
        return self.send(Activity.objects.get(pk=activity.pk))

    def assert_headlines(self, activity, german, french):
        for language, headline in (("de", german), ("fr", french)):
            with self.subTest(language=language):
                subject, text, html = self.send_in(language, activity)
                self.assertEqual(subject, headline)
                self.assertIn(f"\n{headline}\n", text)
                self.assertIn(f">{headline}</h1>", html)
                self.assertIn(f'<html lang="{language}">', html)

    def test_one_and_many_new(self):
        one = self.ride(at(2026, 1, 10), make_lift(), make_piste("A"))
        self.assert_headlines(one, "1 neue Piste, 1 neue Bahn", "1 nouvelle piste, 1 nouvelle remontée")
        two = self.in_area(self.ride(at(2026, 1, 11), make_lift(), make_lift(), make_piste("B"), make_piste("C")))
        self.assert_headlines(
            two,
            "Test Area: 2 neue Pisten, 2 neue Bahnen",
            "Test Area\u202f: 2 nouvelles pistes, 2 nouvelles remontées",
        )

    def test_first_this_season(self):
        lift, other, piste = make_lift(), make_lift(), make_piste("A")
        self.ride(at(2025, 1, 10), lift, other, piste)
        one = self.ride(at(2026, 1, 10), lift, piste)
        self.assert_headlines(
            one, "Erstmals diese Saison: 1 Piste, 1 Bahn", "Première fois cette saison\u202f: 1 piste, 1 remontée"
        )
        self.assert_headlines(
            self.in_area(one),
            "Test Area, erstmals diese Saison: 1 Piste, 1 Bahn",
            "Test Area, première fois cette saison\u202f: 1 piste, 1 remontée",
        )

    def test_nothing_new(self):
        lift, other = make_lift(), make_lift()
        self.ride(at(2026, 1, 10), lift, other)
        activity = self.in_area(self.ride(at(2026, 1, 11), lift))
        self.assert_headlines(activity, "Test Area: 1 Abfahrt, 1 Bahn", "Test Area\u202f: 1 descente, 1 remontée")
        LiftRide.objects.create(lap=make_lap(activity, 2), aerialway=other, timestamp=at(2026, 1, 11, 10))
        self.assert_headlines(activity, "Test Area: 2 Abfahrten, 2 Bahnen", "Test Area\u202f: 2 descentes, 2 remontées")

    def test_no_rides(self):
        activity = make_activity(self.user, start_time=at(2026, 3, 1))
        self.assert_headlines(activity, "Dein Skitag vom 1. März 2026", "Votre journée de ski du 1 mars 2026")
        self.assertEqual(self.send_in("fr", activity)[1].count("1 mars 2026"), 1)
        self.assert_headlines(self.in_area(activity), "Test Area: dein Skitag", "Test Area\u202f: votre journée de ski")

    @override_settings(NEW_CLIENT_ENABLED=True)
    def test_the_whole_text(self):
        activity = self.ride(at(2026, 1, 10), make_lift("Unnamed aerialway 1"), make_piste(ref="5"))
        activity = self.in_area(activity, total_descent=4210.4, device_name="Garmin fēnix 6X")
        again = self.ride(at(2026, 1, 11), LiftRide.objects.get().aerialway)
        links = r"https://\S+"
        with override_settings(NEW_CLIENT_USER_IDS=frozenset({self.user.pk})):
            for language, first, second in (
                (
                    "de",
                    "Slopelog\n\nTest Area: 1 neue Piste, 1 neue Bahn\n10. Januar 2026 · Garmin fēnix 6X\n\n"
                    "NEU FÜR DICH\n\n- Piste 5\n- Bahn ohne Namen\n\n"
                    "4\u202f210 m abwärts · 1 Fahrt · Skitag 1 deiner Saison\n\nDeinen Tag ansehen:\nLINK\n\n---\n"
                    "Du bekommst diese E-Mail, weil du E-Mails nach einem Skitag eingeschaltet hast.\n"
                    "E-Mail-Einstellungen ändern: LINK\nAbbestellen: LINK\n\n",
                    "Wo gibt es Neues?",
                ),
                (
                    "fr",
                    "Slopelog\n\nTest Area\u202f: 1 nouvelle piste, 1 nouvelle remontée\n"
                    "10 janvier 2026 · Garmin fēnix 6X\n\nNOUVEAU POUR VOUS\n\n- Piste 5\n- Remontée sans nom\n\n"
                    "4\u202f210 m de descente · 1 trajet en remontée · jour 1 de votre saison\n\n"
                    "Voir votre journée\u202f:\nLINK\n\n---\n"
                    "Vous recevez cet e-mail, car vous avez activé les e-mails après une journée de ski.\n"
                    "Modifier les réglages des e-mails\u202f: LINK\nSe désabonner\u202f: LINK\n\n",
                    "Où trouver du nouveau\u202f?",
                ),
            ):
                with self.subTest(language):
                    _, text, html = self.send_in(language, activity)
                    self.assertEqual(re.sub(links, "LINK", text), first)
                    words = re.sub(r"<style.*?</style>|<[^>]+>", "", html)
                    for line in first.replace("LINK", "").replace("---", "").splitlines():
                        for part in line.removeprefix("- ").rstrip(": \u202f").split(" · "):
                            self.assertIn(part.lower(), words.lower())
                    _, text, html = self.send_in(language, again)
                    self.assertIn(f"\n{second}\n{SITE}/app/next\n", text)
                    self.assertIn(f">{second}</a>", html)

    def test_more_than_eight_names(self):
        activity = self.ride(at(2026, 1, 10), *[make_lift(f"Chair {number}") for number in range(12)])
        for language, more in (("de", "und 4 weitere"), ("fr", "et 4 de plus")):
            _, text, html = self.send_in(language, activity)
            self.assertIn(f"\n{more}\n", text)
            self.assertIn(f">{more}</p>", html)

    def test_names_keep_the_subject_on_one_line_and_are_escaped_in_html(self):
        area = SkiArea.objects.create(osm_id=2, name="L'Alpe\r\n& <b>100%(area)s</b>")
        activity = self.in_area(self.ride(at(2026, 1, 10), make_lift()), area)
        subject, text, html = self.send_in("fr", activity)
        self.assertEqual(subject, "L'Alpe & <b>100%(area)s</b>\u202f: 1 nouvelle remontée")
        self.assertIn("L&#x27;Alpe &amp; &lt;b&gt;100%(area)s&lt;/b&gt;\u202f: 1 nouvelle remontée", html)
        self.assertNotIn("<b>", html)

    def test_what_the_worker_did_before_does_not_count(self):
        activity = self.ride(at(2026, 1, 10), make_lift())
        for before in ("fr", "de", "en"):
            for language, headline in (("en", "1 new lift"), ("de", "1 neue Bahn"), ("fr", "1 nouvelle remontée")):
                with self.subTest(before=before, language=language), translation.override(before):
                    self.assertEqual(self.send_in(language, activity)[0], headline)
                    self.assertEqual(translation.get_language(), before)

    def test_restored_after_an_error(self):
        activity = self.ride(at(2026, 1, 10), make_lift())
        UserProfile.objects.filter(user=self.user).update(language="de")
        activity = Activity.objects.get(pk=activity.pk)
        found = []

        def fail(*args):
            found.append(translation.get_language())
            raise ValueError

        with translation.override("fr"), patch("activities.summary_mail.render_to_string", fail):
            with self.assertRaises(ValueError):
                summary_mail.build(activity, "from@example.test")
            self.assertEqual((found, translation.get_language()), (["de"], "fr"))

    def test_english_until_the_language_is_live(self):
        activity = self.ride(at(2026, 1, 10), make_lift())
        with live_languages("de"):
            self.assertEqual(self.send_in("fr", activity)[0], "1 new lift")


class OncePerDay(TestCase):
    """What queues the mail, with the queued task run here: there is no worker."""

    def setUp(self):
        self.user = User.objects.create_user("once", "once@example.test")
        self.profile, _ = UserProfile.objects.update_or_create(
            user=self.user, defaults={"opt_in_summary_email": True, "profile_confirmed": True}
        )
        patcher = patch.object(tasks.send_activity_summary_email_task, "delay", tasks.send_activity_summary_email_task)
        patcher.start()
        self.addCleanup(patcher.stop)
        for task in ("refresh_badges_task", "update_strava_description_task"):  # no broker here
            patcher = patch(f"activities.tasks.{task}.delay")
            patcher.start()
            self.addCleanup(patcher.stop)

    def process(self, **kwargs):
        with self.captureOnCommitCallbacks(execute=True):
            return process_track(self.user, make_track(), **kwargs)

    def test_not_again_after_parsing_again_or_a_correction(self):
        activity = self.process()
        self.assertEqual(len(mail.outbox), 1)
        self.process(activity=activity, force=True)

        lift = Aerialway.objects.create(aerialway="gondola", name="Added")
        lap = activity.laps.first() or make_lap(activity)
        self.client.force_login(self.user)
        body = {"aerialway": lift.pk, "lap": lap.pk, "timestamp": "10:00", "uphill": "true"}
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post("/api/lift-ride/", json.dumps(body), content_type="application/json")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(len(mail.outbox), 1)

    def test_not_again_after_a_changed_strava_title(self):
        streams = track_to_streams(make_track())
        with patch("activities.activity_parser.load_activity_streams", return_value=streams):
            for name in ("Morning", "Renamed"):
                summary = strava_payload()
                summary.name = name
                with (
                    patch("activities.activity_parser.load_activity", return_value=summary),
                    self.captureOnCommitCallbacks(execute=True),
                ):
                    sync_strava_activity(self.user, "42", update=name == "Renamed")
        self.assertEqual(Activity.objects.get().version, 2)  # it was parsed again
        self.assertEqual(len(mail.outbox), 1)

    def test_none_for_a_quiet_import_or_when_switched_off(self):
        self.process(notify=False)
        self.assertEqual(mail.outbox, [])
        Activity.objects.all().delete()
        self.profile.opt_in_summary_email = False
        self.profile.save()
        self.process()
        self.assertEqual(mail.outbox, [])

    def test_no_address_name_or_token_in_logs(self):
        with self.assertLogs("core", "DEBUG") as logs:
            self.process()
        output = "\n".join(logs.output)
        for secret in ("once@example.test", "unsubscribe/", "Ski day"):
            self.assertNotIn(secret, output)
