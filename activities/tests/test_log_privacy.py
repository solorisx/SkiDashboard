"""Log lines identify users by id, and hold no usernames, emails, form contents or activity names."""

import ast
import contextlib
import logging
import smtplib
import traceback
from pathlib import Path
from unittest import mock

from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount, SocialApp, SocialToken
from django.conf import settings
from django.contrib.auth.models import User
from django.core import mail
from django.core.mail import EmailMultiAlternatives
from django.core.management import call_command
from django.db import IntegrityError
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from stravalib.exc import ObjectNotFound

from activities import strava_interface
from activities.activity_parser import ActivityParser
from activities.badges import reassign_all_badges
from activities.models import Activity
from activities.strava_interface import StravaWritePermissionError
from activities.tasks import (
    delete_strava_activity_task,
    parse_strava_activities_task,
    recalculate_completeness_task,
    reassign_badges_task,
    sync_strava_activity_task,
)
from activities.tests.helpers import make_activity
from activities.trips import cluster_activities_into_trips
from core.tests_account_deletion import confirmed
from core.forms import UserProfileForm
from core.models import UserProfile
from core.tasks import send_email_async
from osm.models import SkiArea

USERNAME = "privacy_probe_name"
EMAIL = "privacy_probe@example.com"
ACTIVITY_NAME = "privacy_probe_activity"
NEW_ACTIVITY_NAME = "privacy_probe_renamed"
TYPED = "privacy_probe_typed"

LOG_METHODS = {"debug", "info", "warning", "warn", "error", "exception", "critical", "log"}
PRIVATE_ATTRIBUTES = {
    "username",
    "get_username",
    "email",
    "first_name",
    "last_name",
    "get_full_name",
    "cleaned_data",
    "POST",
    "body",
}
# Private only on these objects: ``area.name`` or ``response.data`` are fine
PRIVATE_MEMBERS = {
    ("activity", "name"),
    ("form", "errors"),
    ("form", "data"),
    ("request", "GET"),
    ("activity_instance", "name"),
    ("upload_form", "errors"),
}
PRIVATE_VALUES = {"username", "new_username", "email"}
# Logging the object itself prints private data; one of its attributes may not
PRIVATE_OBJECTS = {"user", "user_obj", "profile", "activity"}
PRIVATE_OBJECT_ATTRIBUTES = {"user", "profile", "activity"}
# Sorting one of these dicts yields its field names only
FIELD_NAME_SOURCES = {"POST", "GET", "cleaned_data", "data", "errors"}
# Calls whose result holds nothing of the argument
HARMLESS_CALLS = {"bool", "len"}
GUARDED_PACKAGES = ("activities", "api", "core", "cost", "osm")


def _is_logger_call(node):
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in LOG_METHODS):
        return False
    receiver = node.func.value
    if isinstance(receiver, ast.Call):
        receiver = receiver.func
    name = receiver.attr if isinstance(receiver, ast.Attribute) else getattr(receiver, "id", "")
    return name == "getLogger" or "log" in name.lower()


def _holds_private_data(node, followed_by_attribute=False):
    if isinstance(node, ast.IfExp):  # the condition is not logged
        return _holds_private_data(node.body) or _holds_private_data(node.orelse)
    if isinstance(node, ast.Compare) and all(isinstance(op, (ast.Is, ast.IsNot)) for op in node.ops):
        return False
    if isinstance(node, ast.Call):
        function = getattr(node.func, "id", "")
        if function in HARMLESS_CALLS:
            return False
        if function == "sorted" and len(node.args) == 1:
            if getattr(node.args[0], "attr", "") in FIELD_NAME_SOURCES:
                return False
    if isinstance(node, ast.Attribute):
        owner = getattr(node.value, "attr", getattr(node.value, "id", ""))
        if node.attr in PRIVATE_ATTRIBUTES or (owner, node.attr) in PRIVATE_MEMBERS:
            return True
        if node.attr in PRIVATE_OBJECT_ATTRIBUTES and not followed_by_attribute:
            return True
        return _holds_private_data(node.value, followed_by_attribute=True)
    if isinstance(node, ast.Name):
        return node.id in PRIVATE_VALUES or (node.id in PRIVATE_OBJECTS and not followed_by_attribute)
    return any(_holds_private_data(child) for child in ast.iter_child_nodes(node))


def private_log_lines(source):
    """Line numbers of the logger calls in ``source`` whose arguments hold private data."""
    return sorted(
        node.lineno
        for node in ast.walk(ast.parse(source))
        if _is_logger_call(node)
        and any(_holds_private_data(arg) for arg in [*node.args, *(keyword.value for keyword in node.keywords)])
    )


class LogSourceGuardTests(SimpleTestCase):
    def test_no_line_logs_private_data(self):
        lines = []
        for package in GUARDED_PACKAGES:
            for path in sorted(Path(settings.BASE_DIR, package).rglob("*.py")):
                relative = path.relative_to(settings.BASE_DIR)
                if {"tests", "migrations"} & set(relative.parts) or path.name.startswith("test"):
                    continue
                for line in private_log_lines(path.read_text(encoding="utf-8")):
                    lines.append(f"{relative.as_posix()}:{line}")
        self.assertEqual(lines, [])

    def test_reports_private_data(self):
        for snippet in (
            'logger.info(f"for {user.username}")',
            'logger.info("for %s", user)',
            'logger.info("for %s", str(user))',
            'logger.info(f"by {request.user}")',
            'logging.getLogger(__name__).info("by %s", request.user)',
            'self.logger.debug("to %s", self.account.email)',
            'logger.debug("got %s", request.POST)',
            'logger.debug("got %s", sorted(request.body))',
            'logger.debug("got %s", sorted(user.email))',
            'logger.info("x", extra={"who": user_obj})',
            'logger.log(10, "%s", form.cleaned_data)',
            'logger.info("%s", user.username if user else "nobody")',
            'logger.info("%s", username)',
            'logger.info("%s", new_username)',
            'logger.info(f"to {email}")',
            'logger.info("%s", profile)',
            'logger.info("%s", activity)',
            'logger.info("%s", self.profile)',
            'logger.info("%s", user.profile)',
            'logger.info("%s", activity.name)',
            'logger.info("%s", lap.activity.name)',
            'logger.info("%s", user.get_username())',
            'logger.info("%s", form.errors)',
            'logger.info("%s", form.errors.as_json())',
            'logger.info("%s", self.form.data)',
            'logger.info("%s", request.GET)',
            'logger.info("%s", lap.activity)',
            'logger.info("%s", activity_instance.name)',
            'logger.info("%s", upload_form.errors)',
        ):
            with self.subTest(snippet=snippet):
                self.assertEqual(private_log_lines(snippet), [1])

    def test_passes_ids_and_field_names(self):
        for snippet in (
            'logger.info(f"user {user.id}")',
            'logger.info("user %s", user_id)',
            'logger.info("user %s", request.user.id)',
            'logger.info("fields %s", sorted(request.POST))',
            'logger.info("fields %s", sorted(self.cleaned_data))',
            'logger.info("%s", "one user" if user else "all users")',
            'messages.info(request, f"Hello {user.username}")',
            'logger.info("%s", user is None)',
            'logger.info("%s", activity is not None)',
            'logger.info("%s", bool(user))',
            'logger.info("%s", len(request.body))',
            'logger.info("%s %s", activity.id, profile.pk)',
            'logger.info("%s", area.name)',
            'logger.info("%s", response.data)',
            'logger.info("%s", activity.start_date)',
            'logger.info("fields %s %s", sorted(form.errors), sorted(request.GET))',
            'logger.info("%s %s", lap.activity.id, activity_instance.pk)',
            'logger.info("fields %s", sorted(upload_form.errors))',
        ):
            with self.subTest(snippet=snippet):
                self.assertEqual(private_log_lines(snippet), [])


class LogPrivacyTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username=USERNAME, email=EMAIL, password="x")
        self.profile, _ = UserProfile.objects.get_or_create(user=self.user)

    def assert_id_only(self, logs):
        # logs.output leaves out exception text, so format each record the way a handler would
        formatter = logging.Formatter()
        output = "\n".join(formatter.format(record) for record in logs.records)
        self.assertIn(f"user {self.user.id}", output.lower())
        self.assertNotIn(USERNAME, output)
        self.assertNotIn(EMAIL, output)

    def capture(self, run):
        """Run ``run`` and check everything the app's loggers write at DEBUG."""
        with self.assertLogs("activities", "DEBUG") as activities, self.assertLogs("core", "DEBUG") as core:
            with self.assertLogs("cost", "DEBUG") as cost:
                # assertLogs fails on a silent logger, and not every path logs in all three
                for name in ("activities", "core", "cost"):
                    logging.getLogger(name).debug("start")
                result = run()
        formatter = logging.Formatter()
        records = activities.records + core.records + cost.records
        output = "\n".join(formatter.format(record) for record in records)
        for private in (USERNAME, EMAIL, ACTIVITY_NAME, NEW_ACTIVITY_NAME, TYPED):
            self.assertNotIn(private, output)
        return result, output

    def profile_data(self, **changes):
        form = UserProfileForm(instance=self.profile)
        data = {name: form[name].value() for name in form.fields}
        return {name: value for name, value in data.items() if value not in (None, False)} | changes

    def test_rename_and_delete_activity(self):
        activity = make_activity(self.user, timezone.now(), 42)
        activity.name = ACTIVITY_NAME
        activity.save(update_fields=["name"])
        self.client.force_login(self.user)
        url = reverse("activity_api", args=[activity.pk])

        response, output = self.capture(
            lambda: self.client.patch(url, {"name": NEW_ACTIVITY_NAME}, content_type="application/json")
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(f"by user {self.user.id}", output)

        with mock.patch("activities.tasks.recalculate_completeness_task.delay"):
            response, output = self.capture(lambda: self.client.delete(url))
        self.assertEqual(response.status_code, 204)
        self.assertIn(f"by user {self.user.id}", output)

    def test_change_username(self):
        self.client.force_login(self.user)
        data = self.profile_data(username=TYPED)
        response, output = self.capture(lambda: self.client.post(reverse("profile_management"), data))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(User.objects.get(pk=self.user.pk).username, TYPED)
        self.assertIn(f"Updated username of user {self.user.id}", output)

    def test_invalid_profile_form(self):
        self.client.force_login(self.user)
        data = self.profile_data(timezone=TYPED)
        response, output = self.capture(lambda: self.client.post(reverse("profile_management"), data))
        self.assertEqual(response.status_code, 200)
        self.assertIn("UserProfileForm is not valid: ['timezone']", output)

    def test_unlink_strava(self):
        self.make_token()
        EmailAddress.objects.update_or_create(user=self.user, email=self.user.email, defaults={"verified": True})
        self.client.force_login(self.user)
        with mock.patch("activities.strava_link.disconnect_strava", return_value=True):
            _, output = self.capture(lambda: self.client.post(reverse("strava-unlink")))
        self.assertIn(f"for user {self.user.id}", output)

    def test_delete_account_with_failing_strava_call(self):
        self.make_token()
        self.client.force_login(self.user)
        confirmed(self.client)
        user_id = self.user.id
        error = RuntimeError(f"{TYPED} {USERNAME}")
        with (
            mock.patch("core.account_deletion.Client", side_effect=error),
            mock.patch("core.views.clean_up_deleted_user"),
        ):
            _, output = self.capture(
                lambda: self.client.post(reverse("account_delete"), {"confirm": "DELETE"}),
            )
        self.assertFalse(User.objects.filter(pk=user_id).exists())
        self.assertIn(f"Failed to deauthorize Strava for user {user_id}: RuntimeError", output)

    def test_season_pass_data(self):
        self.client.force_login(self.user)
        response, output = self.capture(
            lambda: self.client.post(reverse("season_pass_api"), {"valid_from": TYPED}, content_type="application/json")
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("season pass fields: ['valid_from']", output)

    def test_lift_ride_data(self):
        self.client.force_login(self.user)
        response, output = self.capture(
            lambda: self.client.post(reverse("lift_ride_api"), {"lap": TYPED}, content_type="application/json")
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("lift ride fields: ['lap']", output)

    def test_change_lift_types(self):
        self.profile.excluded_lift_types = ["rope_tow"]
        with mock.patch("activities.tasks.recalculate_completeness_task.delay"):
            with mock.patch("activities.tasks.reassign_badges_task.delay"):
                _, output = self.capture(self.profile.save)
        self.assertIn(f"User {self.user.id} changed excluded_lift_types", output)

    def test_trips_badges_and_reprocess_command(self):
        make_activity(self.user, timezone.now(), 42)

        def run():
            cluster_activities_into_trips(self.user)
            reassign_all_badges(self.user)
            call_command("reprocess", self.user.id, segments=True)

        _, output = self.capture(run)
        for expected in ("trips for user", "activities for user", "segments for user"):
            self.assertIn(f"{expected} {self.user.id}", output)

    def make_token(self):
        app = SocialApp.objects.create(provider="strava", name="Strava", client_id="1", secret="s")
        account = SocialAccount.objects.create(user=self.user, provider="strava", uid="1")
        return app, SocialToken.objects.create(
            app=app, account=account, token="old", token_secret="refresh", expires_at=timezone.now()
        )

    def test_token_refresh_success(self):
        app, token = self.make_token()
        with mock.patch.object(strava_interface, "_client") as client:
            client.return_value.refresh_access_token.return_value = {
                "access_token": "new",
                "refresh_token": "new-refresh",
                "expires_at": 2000000000,
            }
            with self.assertLogs("activities.strava_interface", "DEBUG") as logs:
                strava_interface.refresh_strava_token(self.user, token, app)
        self.assert_id_only(logs)

    def test_token_refresh_failure_names_the_place_and_nothing_of_the_answer(self):
        app, token = self.make_token()
        with mock.patch.object(strava_interface, "_client") as client:
            client.return_value.refresh_access_token.side_effect = RuntimeError("answer-of-strava")
            with self.assertLogs("activities.strava_interface", "DEBUG") as logs:
                with self.assertRaises(RuntimeError):
                    strava_interface.refresh_strava_token(self.user, token, app)
        written = logging.Formatter().format(logs.records[0])
        self.assertIn("RuntimeError", written)
        self.assertIn("in refresh_strava_token", written)
        self.assertNotIn("answer-of-strava", written)
        self.assert_id_only(logs)

    def test_deauthorize_and_description_update(self):
        with mock.patch.object(strava_interface, "get_access_token"), mock.patch.object(strava_interface, "_client"):
            with self.assertLogs("activities.strava_interface", "DEBUG") as logs:
                strava_interface.deauthorize_strava(self.user)
                strava_interface.update_activity_description(self.user, 42, "text")
        self.assertEqual(len(logs.records), 2)
        self.assert_id_only(logs)

    def test_missing_account_and_token_errors(self):
        for create_account in (False, True):
            if create_account:
                SocialAccount.objects.create(user=self.user, provider="strava", uid="1")
            with self.assertRaises(ValueError) as raised:
                strava_interface.get_access_token(self.user)
            self.assertIn(f"user {self.user.id}".lower(), str(raised.exception).lower())
            self.assertNotIn(USERNAME, str(raised.exception))

    def test_delete_task_success(self):
        make_activity(self.user, timezone.now(), 42)
        with mock.patch("activities.tasks.load_activity", side_effect=ObjectNotFound("gone")):
            with self.assertLogs("activities.tasks", "DEBUG") as logs:
                delete_strava_activity_task.apply(args=(self.user.id, 42), throw=True)
        self.assert_id_only(logs)

    def test_sync_skips_manually_modified_activity(self):
        with mock.patch("activities.tasks.load_activities", return_value=[mock.Mock(id=42, type="AlpineSki")]):
            with mock.patch("activities.tasks.find_strava_imports", return_value={"42": True}):
                with self.assertLogs("activities.tasks", "DEBUG") as logs:
                    parse_strava_activities_task.apply(args=(self.user.id,), kwargs={"update": True}, throw=True)
        self.assert_id_only(logs)

    def test_parser_strava_write_paths(self):
        activity = make_activity(self.user, timezone.now(), 42)
        with self.assertLogs("core", "DEBUG") as logs:
            ActivityParser().update_strava_description(activity)  # not opted in
        self.assert_id_only(logs)

        self.profile.opt_in_strava_write = True
        self.profile.save()
        with mock.patch("activities.activity_parser.load_activity", side_effect=StravaWritePermissionError("missing")):
            with self.assertLogs("core", "DEBUG") as logs:
                with self.assertRaises(StravaWritePermissionError):
                    ActivityParser().update_strava_description(activity)
        self.assert_id_only(logs)

        self.profile.delete()
        with self.assertLogs("core", "DEBUG") as logs:
            ActivityParser().update_strava_description(activity)  # no profile
        self.assert_id_only(logs)

    def test_summary_email_without_address(self):
        self.profile.opt_in_summary_email = True
        self.profile.save()
        activity = make_activity(self.user, timezone.now(), 42)
        activity.user.email = ""
        with self.assertLogs("core", "DEBUG") as logs:
            self.assertFalse(ActivityParser().send_activity_summary_email(activity))
        self.assert_id_only(logs)

    @override_settings(DEFAULT_FROM_EMAIL="noreply@example.com")
    def test_summary_email_sent(self):
        self.profile.opt_in_summary_email = True
        self.profile.save()
        activity = make_activity(self.user, timezone.now(), 42)
        with self.assertLogs("core", "DEBUG") as logs:
            self.assertTrue(ActivityParser().send_activity_summary_email(activity))
        self.assertEqual(mail.outbox[0].to, [EMAIL])
        self.assert_id_only(logs)

    def assert_database_error_is_described(self, lock, run):
        """Make ``run`` hit a real constraint error, whose message quotes the row, where ``lock`` is called."""
        activity = make_activity(self.user, timezone.now(), 41)
        Activity.objects.filter(pk=activity.pk).update(name=ACTIVITY_NAME)

        def violate(*args):
            Activity.objects.filter(pk=activity.pk).update(start_time=None)

        def failing():
            with mock.patch(lock, side_effect=violate), self.assertRaises(IntegrityError) as raised:
                run()
            return raised.exception

        error, output = self.capture(failing)
        # The raised error is what Celery and Django log
        self.assertNotIn(ACTIVITY_NAME, "".join(traceback.format_exception(error)))
        # Otherwise the test proves nothing: the database's own message quotes the row
        self.assertIn(ACTIVITY_NAME, str(error.__context__))
        self.assertIn("IntegrityError (SQL state 23502)", output)
        self.assertIn('File "', output)
        return output

    def test_database_error_in_parser(self):
        output = self.assert_database_error_is_described(
            "activities.activity_parser.lock_user_imports",
            lambda: ActivityParser().sync_strava_activity(self.user, 42),
        )
        self.assertIn("Error parsing Strava activity 42: IntegrityError", output)

    def test_database_error_in_sync_task(self):
        with mock.patch("activities.tasks.load_activity", return_value=mock.Mock(type="AlpineSki")):
            with mock.patch("activities.tasks.load_activity_streams"):
                output = self.assert_database_error_is_described(
                    "activities.tasks.lock_user_imports",
                    lambda: sync_strava_activity_task(self.user.id, 42),
                )
        self.assertIn("Failed to sync Strava activity in task: IntegrityError", output)

    def test_database_error_in_celery_line(self):
        with mock.patch("activities.tasks.load_activity", return_value=mock.Mock(type="AlpineSki")):
            with mock.patch("activities.tasks.load_activity_streams"):
                activity = make_activity(self.user, timezone.now(), 41)
                Activity.objects.filter(pk=activity.pk).update(name=ACTIVITY_NAME)
                violate = lambda *args: Activity.objects.filter(pk=activity.pk).update(start_time=None)
                with mock.patch("activities.activity_parser.lock_user_imports", side_effect=violate):
                    with self.assertLogs("celery", "DEBUG") as logs:
                        result = sync_strava_activity_task.apply(args=(self.user.id, 42))
        self.assertIsInstance(result.result, IntegrityError)
        formatter = logging.Formatter()
        output = "\n".join(f"{formatter.format(record)} {record.__dict__}" for record in logs.records)
        self.assertIn("IntegrityError('SQL state 23502, message left out')", output)
        self.assertNotIn(ACTIVITY_NAME, output + result.traceback)

    def test_badge_task(self):
        for user_id, expected in ((self.user.id, f"for user {self.user.id}"), (None, "for all users")):
            with self.subTest(user_id=user_id):
                _, output = self.capture(lambda: reassign_badges_task.apply(args=(user_id,), throw=True))
                self.assertIn(f"Reassigned badges {expected}", output)

    def test_completeness_task(self):
        area = SkiArea.objects.create(name="Invented Area", osm_id=1)
        activity = make_activity(self.user, timezone.now(), 42)
        Activity.objects.filter(pk=activity.pk).update(ski_area=area)
        # Without a ski area argument, the areas come from the user's activities
        for args, expected in (((self.user.id,), f"user {self.user.id}"), ((None, area.id), "all users")):
            with self.subTest(args=args):
                # The calculation itself needs a user; only the task's own lines matter for "all users"
                stub = mock.patch("activities.utils.completeness.calculate_ski_area_completeness", return_value={})
                with stub if args[0] is None else contextlib.nullcontext():
                    _, output = self.capture(lambda: recalculate_completeness_task.apply(args=args, throw=True))
                self.assertIn(f"Recalculating completeness for ski area Invented Area and {expected}", output)
                self.assertIn(f"Recalculated completeness for {expected}", output)

    def send_summary(self, *replies):
        """Run the e-mail task, each send attempt ending in the next reply; return the calls and the log."""
        subject = f"Summary of {ACTIVITY_NAME}"
        with mock.patch.object(EmailMultiAlternatives, "send", side_effect=replies) as send:
            result, output = self.capture(
                lambda: send_email_async.apply(args=(subject, TYPED, "noreply@example.com", [EMAIL]))
            )
        return send.call_count, result, output

    def test_email_task_sent(self):
        calls, result, output = self.send_summary(1)
        self.assertEqual((calls, result.get()), (1, True))
        self.assertIn(f"Email sent successfully to 1 recipient(s), task {result.id}", output)

    def test_email_task_permanent_failure(self):
        calls, result, output = self.send_summary(smtplib.SMTPResponseException(554, "rejected"))
        self.assertEqual((calls, result.get()), (1, False))
        self.assertIn(f"Permanent failure sending email to 1 recipient(s), task {result.id}", output)

    def test_email_task_retried_until_it_gives_up(self):
        calls, result, output = self.send_summary(*[smtplib.SMTPServerDisconnected("gone")] * 4)
        self.assertEqual(calls, 4)
        self.assertTrue(result.failed())
        self.assertIn(f"task {result.id} (attempt 4 of 4)", output)
