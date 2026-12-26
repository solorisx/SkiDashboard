"""/api/v1/settings: each field, what a change refreshes, two changes at once and whose settings they are."""

import os
import threading
from unittest.mock import patch

from django.contrib.auth.models import User
from django.db import connection
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext

from activities.utils import completeness_cache
from core import profile_settings
from core.forms import UserProfileForm, timezone_names
from core.models import UserProfile
from osm.models import Aerialway, LiftFilterConfig, Way

URL = "/api/v1/settings"
DETECTED = "/api/v1/settings/detected-time-zone"
OFFERED = [("chair_lift", "Chair Lift"), ("t-bar", "T-Bar"), ("magic_carpet", "Magic Carpet")]


class SettingsSetup:
    def setUp(self):
        self.user = User.objects.create_user("skier", "skier@example.com", "pw")
        UserProfile.objects.filter(user=self.user).delete()
        self.profile = UserProfile.objects.create(user=self.user)
        allowed = override_settings(NEW_CLIENT_ENABLED=True, NEW_CLIENT_USER_IDS={self.user.pk})
        allowed.enable()
        self.addCleanup(allowed.disable)
        self.offered = patch.object(LiftFilterConfig, "get_popular_lift_types", return_value=OFFERED)
        self.offered.start()
        self.addCleanup(self.offered.stop)
        self.cluster = self.patched("core.profile_settings.recluster_user_trips")
        self.costs = self.patched("cost.tasks.recompute_activity_costs.delay")
        self.badges = self.patched("activities.tasks.reassign_badges_task.delay")
        self.completeness = self.patched("activities.tasks.recalculate_completeness_task.delay")
        self.client.force_login(self.user)

    def patched(self, target):
        patcher = patch(target)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def change(self, body, client=None):
        with self.captureOnCommitCallbacks(execute=True):
            return (client or self.client).patch(URL, body, content_type="application/json")

    def detect(self, zone, client=None):
        with self.captureOnCommitCallbacks(execute=True):
            return (client or self.client).post(DETECTED, {"time_zone": zone}, content_type="application/json")

    def stored(self, user=None):
        return UserProfile.objects.get(user=user or self.user)

    def set_stored(self, **values):
        UserProfile.objects.filter(user=self.user).update(**values)

    def assert_refused(self, body, field, code=None):
        before = self.stored().modified_on
        response = self.change(body)
        self.assertEqual(response.status_code, 422, body)
        fields = response.json()["error"]["fields"]
        self.assertTrue(any(field in found["path"] for found in fields), fields)
        if code:
            self.assertIn(code, [found["code"] for found in fields])
        self.assertEqual(self.stored().modified_on, before)

    def assert_nothing_refreshed(self):
        for mock in (self.cluster, self.costs, self.badges, self.completeness):
            mock.assert_not_called()


class Read(SettingsSetup, TestCase):
    def test_own_values(self):
        self.set_stored(
            timezone="Europe/Zurich",
            season_start_month=9,
            season_start_day=15,
            excluded_lift_types=["t-bar"],
            opt_in_summary_email=True,
            dark_mode=True,
        )

        body = self.client.get(URL).json()

        self.assertEqual(body.pop("time_zones"), list(timezone_names()))
        self.assertEqual(
            body,
            {
                "language": "en",
                "languages": ["en"],
                "time_zone": "Europe/Zurich",
                "season_start": {"month": 9, "day": 15},
                "excluded_lift_types": ["t-bar"],
                "lift_types": ["chair_lift", "t-bar", "magic_carpet"],
                "summary_email": True,
                "newsletter": False,
                "theme": "dark",
            },
        )

    def test_without_a_profile_the_defaults_and_nothing_saved(self):
        UserProfile.objects.filter(user=self.user).delete()

        body = self.client.get(URL).json()

        self.assertEqual((body["time_zone"], body["season_start"]), ("UTC", {"month": 7, "day": 1}))
        self.assertFalse(UserProfile.objects.filter(user=self.user).exists())

    def test_a_stored_zone_that_is_not_offered_reads_as_utc(self):
        self.set_stored(timezone="Mars/Olympus")

        self.assertEqual(self.client.get(URL).json()["time_zone"], "UTC")


class Change(SettingsSetup, TestCase):
    def test_each_field_is_stored_and_answered(self):
        for sent, column, value in (
            ({"time_zone": "Europe/Zurich"}, "timezone", "Europe/Zurich"),
            ({"season_start": {"month": 9, "day": 1}}, "season_start_month", 9),
            ({"excluded_lift_types": ["t-bar"]}, "excluded_lift_types", ["t-bar"]),
            ({"summary_email": True}, "opt_in_summary_email", True),
            ({"newsletter": True}, "opt_in_newsletter", True),
            ({"theme": "dark"}, "dark_mode", True),
        ):
            with self.subTest(sent=sent):
                response = self.change(sent)

                self.assertEqual(response.status_code, 200)
                self.assertEqual({name: response.json()[name] for name in sent}, sent)
                self.assertEqual(getattr(self.stored(), column), value)

    def test_invalid_values_change_nothing(self):
        self.assert_refused({"time_zone": "Mars/Olympus"}, "time_zone", "unknown_time_zone")
        self.assert_refused({"time_zone": "EST"}, "time_zone")
        for month, day in ((2, 29), (4, 31), (13, 1), (1, 0), (10**30, 1)):
            with self.subTest(month=month, day=day):
                self.assert_refused({"season_start": {"month": month, "day": day}}, "season_start", "no_such_day")
        self.assert_refused({"season_start": {"month": 9}}, "season_start")
        self.assert_refused({"excluded_lift_types": ["hovercraft"]}, "excluded_lift_types", "unknown_lift_type")
        self.assert_refused({"excluded_lift_types": "t-bar"}, "excluded_lift_types")
        self.assert_refused({"summary_email": "yes"}, "summary_email")
        self.assert_refused({"newsletter": None}, "newsletter")
        self.assert_refused({"theme": "auto"}, "theme")
        for name in ("lift_types", "time_zones", "user_id"):
            with self.subTest(name=name):
                self.assert_refused({name: []}, "body")
        self.assert_nothing_refreshed()

    def test_one_invalid_field_keeps_the_others_unsaved(self):
        self.assert_refused({"newsletter": True, "excluded_lift_types": ["hovercraft"]}, "excluded_lift_types")
        self.assertFalse(self.stored().opt_in_newsletter)

    def test_the_same_verdict_as_the_old_form(self):
        data = {"username": "skier", "timezone": "UTC", "season_start_month": 7, "season_start_day": 1}
        cases = [({"time_zone": name}, {"timezone": name}) for name in ("UTC", "Europe/Zurich", "EST", "Mars/Olympus")]
        cases += [
            ({"season_start": {"month": month, "day": day}}, {"season_start_month": month, "season_start_day": day})
            for month, day in ((2, 28), (2, 29), (4, 30), (4, 31), (12, 31), (0, 1))
        ]
        cases += [({"excluded_lift_types": [name]}, {"excluded_lift_types": [name]}) for name in ("t-bar", "goods")]
        for sent, form_data in cases:
            with self.subTest(sent=sent):
                form = UserProfileForm({**data, **form_data}, instance=self.stored())
                self.assertEqual(self.change(sent).status_code == 200, form.is_valid())

    def test_unchanged_values_refresh_nothing(self):
        self.set_stored(timezone="Europe/Zurich", profile_confirmed=True, excluded_lift_types=["t-bar", "chair_lift"])
        before = self.stored().modified_on
        version = completeness_cache.user_version(self.user.id)

        response = self.change(
            {
                "time_zone": "Europe/Zurich",
                "season_start": {"month": 7, "day": 1},
                "excluded_lift_types": ["chair_lift", "t-bar"],
                "summary_email": False,
                "newsletter": False,
                "theme": "light",
            }
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.stored().modified_on, before)
        self.assertEqual(completeness_cache.user_version(self.user.id), version)
        self.assert_nothing_refreshed()

    def test_a_sent_time_zone_confirms_the_profile(self):
        self.change({"time_zone": "UTC"})

        self.assertTrue(self.stored().profile_confirmed)
        self.assertEqual(self.detect("Europe/Zurich").json(), {"updated": False})
        self.assertEqual(self.stored().timezone, "UTC")
        self.assert_nothing_refreshed()

    def test_other_fields_do_not_confirm_the_profile(self):
        self.change({"newsletter": True, "season_start": {"month": 9, "day": 1}})

        self.assertFalse(self.stored().profile_confirmed)

    def test_no_profile_creates_one(self):
        UserProfile.objects.filter(user=self.user).delete()

        self.assertEqual(self.change({"newsletter": True}).status_code, 200)

        self.assertTrue(self.stored().opt_in_newsletter)

    def test_a_stored_lift_type_that_is_not_offered_is_never_lost(self):
        self.set_stored(excluded_lift_types=["funicular"])

        for sent, kept in (
            (["funicular", "t-bar"], ["t-bar", "funicular"]),
            (["chair_lift"], ["chair_lift", "funicular"]),
            ([], ["funicular"]),
        ):
            with self.subTest(sent=sent):
                response = self.change({"excluded_lift_types": sent})

                self.assertEqual(response.json()["excluded_lift_types"], kept)
                self.assertEqual(self.stored().excluded_lift_types, kept)

    def test_only_the_changed_columns_are_written(self):
        with CaptureQueriesContext(connection) as queries:
            self.change({"newsletter": True})

        [update] = [q["sql"] for q in queries.captured_queries if q["sql"].startswith('UPDATE "core_userprofile"')]
        self.assertIn("opt_in_newsletter", update)
        self.assertNotIn("opt_in_summary_email", update)
        self.assertNotIn("season_start_month", update)


class Masts(SettingsSetup, TestCase):
    """A mast is mapped as a lift by mistake, often enough to be offered as a type."""

    def setUp(self):
        super().setUp()
        self.offered.stop()  # the real list of offered types, from the stored lifts
        ways = Way.objects.bulk_create(Way(osm_id=number) for number in range(1, 101))
        Aerialway.objects.bulk_create(
            Aerialway(way=way, aerialway="pylon" if way.osm_id <= 50 else "chair_lift") for way in ways
        )
        self.set_stored(excluded_lift_types=["pylon"])

    def test_a_mast_is_not_offered(self):
        self.assertEqual(self.client.get(URL).json()["lift_types"], ["chair_lift"])

    def test_a_profile_that_leaves_masts_out_saves_and_keeps_that(self):
        with patch("activities.tasks.reassign_badges_task.delay"):
            with patch("activities.tasks.recalculate_completeness_task.delay"):
                response = self.change({"excluded_lift_types": ["chair_lift"]})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.stored().excluded_lift_types, ["chair_lift", "pylon"])

    def test_the_old_form_saves_that_profile(self):
        data = {"username": "skier", "timezone": "UTC", "season_start_month": 7, "season_start_day": 1}

        form = UserProfileForm({**data, "excluded_lift_types": ["chair_lift"]}, instance=self.stored())

        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        self.assertEqual(self.stored().excluded_lift_types, ["chair_lift"])

    def test_masts_cannot_be_newly_left_out(self):
        self.set_stored(excluded_lift_types=[])

        self.assert_refused({"excluded_lift_types": ["pylon"]}, "excluded_lift_types", "unknown_lift_type")


class Refresh(SettingsSetup, TestCase):
    def assert_date_refresh(self, body):
        version = completeness_cache.user_version(self.user.id)

        with self.captureOnCommitCallbacks() as callbacks:
            self.client.patch(URL, body, content_type="application/json")
        self.costs.assert_not_called()
        self.badges.assert_not_called()
        for callback in callbacks:
            callback()

        self.assertNotEqual(completeness_cache.user_version(self.user.id), version)
        self.cluster.assert_called_once_with(self.user.pk)
        self.costs.assert_called_once_with(self.user.id)
        self.badges.assert_called_once_with(self.user.id)

    def test_a_zone_change_refreshes_once_after_the_commit(self):
        self.assert_date_refresh({"time_zone": "Europe/Zurich"})

    def test_a_season_change_refreshes_once_after_the_commit(self):
        self.assert_date_refresh({"season_start": {"month": 9, "day": 1}})

    def test_lift_types_are_counted_again_after_the_commit(self):
        version = completeness_cache.user_version(self.user.id)

        with self.captureOnCommitCallbacks() as callbacks:
            self.client.patch(URL, {"excluded_lift_types": ["t-bar"]}, content_type="application/json")
        self.completeness.assert_not_called()
        self.badges.assert_not_called()
        for callback in callbacks:
            callback()

        self.completeness.assert_called_once_with(self.user.id)
        self.badges.assert_called_once_with(self.user.id)
        self.assertNotEqual(completeness_cache.user_version(self.user.id), version)
        self.cluster.assert_not_called()
        self.costs.assert_not_called()

    def test_the_tasks_are_queued_also_when_the_trips_fail(self):
        self.cluster.side_effect = RuntimeError("trips")

        with self.captureOnCommitCallbacks(execute=True), self.assertRaises(RuntimeError):
            profile_settings.refresh(self.user, ["timezone"])

        self.costs.assert_called_once_with(self.user.id)
        self.badges.assert_called_once_with(self.user.id)

    def test_the_cache_is_emptied_again_after_the_commit(self):
        for body in ({"excluded_lift_types": ["t-bar"]}, {"season_start": {"month": 9, "day": 1}}):
            with self.subTest(body=body):
                with self.captureOnCommitCallbacks() as callbacks:
                    self.client.patch(URL, body, content_type="application/json")
                # What another request computed until now holds the old setting
                before = completeness_cache.user_version(self.user.id)

                for callback in callbacks:
                    callback()

                self.assertNotEqual(completeness_cache.user_version(self.user.id), before)

    def test_an_unreachable_broker_still_saves(self):
        for mock in (self.costs, self.badges, self.completeness):
            mock.side_effect = OSError("broker down")

        with self.assertLogs("django.test", "ERROR"):
            response = self.change({"time_zone": "Europe/Zurich", "excluded_lift_types": ["t-bar"]})

        self.assertEqual(response.status_code, 200)
        self.assertEqual((self.stored().timezone, self.stored().excluded_lift_types), ("Europe/Zurich", ["t-bar"]))


class Detected(SettingsSetup, TestCase):
    def test_stores_the_zone_of_a_user_on_utc(self):
        self.assertEqual(self.detect("Europe/Zurich").json(), {"updated": True})

        self.assertEqual(self.stored().timezone, "Europe/Zurich")
        self.assertFalse(self.stored().profile_confirmed)
        self.cluster.assert_called_once_with(self.user.pk)
        self.costs.assert_called_once_with(self.user.id)

    def test_a_chosen_zone_stays(self):
        for values in ({"timezone": "Asia/Tokyo"}, {"timezone": "UTC", "profile_confirmed": True}):
            with self.subTest(**values):
                self.set_stored(**values)

                self.assertEqual(self.detect("Europe/Zurich").json(), {"updated": False})

                self.assertEqual(self.stored().timezone, values["timezone"])
        self.assert_nothing_refreshed()

    def test_refuses_utc_and_unknown_zones(self):
        for zone in ("UTC", "Etc/UTC", "Zulu", "EST", "Mars/Olympus", None):
            with self.subTest(zone=zone):
                self.assertEqual(self.detect(zone).status_code, 422)
        self.assertEqual(self.stored().timezone, "UTC")


def live_languages(value):
    return patch.dict(os.environ, {"APP_LANGUAGES": value})


class Language(SettingsSetup, TestCase):
    def read(self):
        body = self.client.get(URL).json()
        return body["language"], body["languages"]

    def test_what_the_person_sees_and_may_choose(self):
        self.set_stored(language="fr")

        with live_languages("de"):
            # Stored but not offered: seen is English
            self.assertEqual(self.read(), ("en", ["en", "de"]))
        with live_languages("de,fr"):
            self.assertEqual(self.read(), ("fr", ["en", "de", "fr"]))
        with live_languages(""):
            self.user.is_staff = True
            self.user.save()
            self.assertEqual(self.read(), ("fr", ["en", "de", "fr"]))

    def test_without_a_profile_it_is_english(self):
        UserProfile.objects.filter(user=self.user).delete()

        self.assertEqual(self.read(), ("en", ["en"]))

    def test_an_offered_language_is_stored_and_nothing_is_refreshed(self):
        self.set_stored(language="en")

        with live_languages("de"):
            body = self.change({"language": "de"}).json()

        self.assertEqual((body["language"], self.stored().language), ("de", "de"))
        self.assert_nothing_refreshed()

    def test_only_an_offered_one(self):
        with live_languages("de"):
            for language in ("fr", "it", "de-CH", "DE", ""):
                with self.subTest(language):
                    self.assert_refused({"language": language, "newsletter": True}, "language", "unknown_language")
            self.assert_refused({"language": None}, "language")
        self.assertEqual((self.stored().language, self.stored().opt_in_newsletter), ("en", False))

    def test_staff_may_choose_a_language_before_it_is_live(self):
        self.user.is_staff = True
        self.user.save()

        with live_languages(""):
            self.assertEqual(self.change({"language": "fr"}).status_code, 200)

        self.assertEqual(self.stored().language, "fr")

    def test_only_the_callers_language_and_no_csrf_no_change(self):
        other = User.objects.create_user("other", "other@example.com", "pw")
        UserProfile.objects.update_or_create(user=other, defaults={"language": "en"})
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)

        with live_languages("de"):
            self.assertEqual(self.change({"language": "de"}, client=client).status_code, 403)
            self.assertEqual(self.change({"language": "de"}, client=Client()).status_code, 401)
            self.assertEqual(self.stored().language, "en")
            self.change({"language": "de"})

        self.assertEqual((self.stored().language, self.stored(other).language), ("de", "en"))


class Access(SettingsSetup, TestCase):
    def test_only_the_callers_profile(self):
        other = User.objects.create_user("other", "other@example.com", "pw")
        UserProfile.objects.filter(user=other).delete()
        UserProfile.objects.create(user=other)

        self.assertEqual(self.change({"newsletter": True, "user": other.pk}).status_code, 422)
        self.change({"newsletter": True, "time_zone": "Europe/Zurich"})
        self.client.patch(f"{URL}?user_id={other.pk}", {"theme": "dark"}, content_type="application/json")

        profile = self.stored(other)
        self.assertEqual((profile.opt_in_newsletter, profile.timezone, profile.dark_mode), (False, "UTC", False))

    def test_signed_out_is_401(self):
        client = Client()
        self.assertEqual(client.get(URL).status_code, 401)
        self.assertEqual(self.change({"newsletter": True}, client=client).status_code, 401)
        self.assertEqual(self.detect("Europe/Zurich", client=client).status_code, 401)

    def test_without_the_csrf_token_403_and_nothing_changes(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)

        self.assertEqual(self.change({"newsletter": True}, client=client).status_code, 403)
        self.assertEqual(self.detect("Europe/Zurich", client=client).status_code, 403)

        self.assertEqual((self.stored().opt_in_newsletter, self.stored().timezone), (False, "UTC"))


class TwoAtOnce(TransactionTestCase):
    def test_changes_to_different_fields_are_both_kept(self):
        user = User.objects.create_user("skier", "skier@example.com", "pw")
        UserProfile.objects.get_or_create(user=user)
        holding, go_on = threading.Event(), threading.Event()

        def slow(stored, wanted):  # under the first change's lock, after it has read the row
            holding.set()
            go_on.wait(5)
            return wanted

        def change(changes):
            try:
                profile_settings.apply(User.objects.get(pk=user.pk), changes)
            finally:
                connection.close()

        with (
            patch.object(profile_settings, "_lift_types", slow),
            patch.object(profile_settings, "recluster_user_trips"),
            patch("activities.tasks.recalculate_completeness_task.delay"),
            patch("activities.tasks.reassign_badges_task.delay"),
        ):
            first = threading.Thread(target=change, args=({"excluded_lift_types": ["t-bar"]},))
            first.start()
            self.assertTrue(holding.wait(5))
            second = threading.Thread(target=change, args=({"opt_in_newsletter": True},))
            second.start()
            second.join(1)
            self.assertTrue(second.is_alive(), "the second change waits for the lock")
            go_on.set()
            first.join(5)
            second.join(5)

        profile = UserProfile.objects.get(user=user)
        self.assertEqual((profile.excluded_lift_types, profile.opt_in_newsletter), (["t-bar"], True))
