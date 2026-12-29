"""After an account's deletion nothing with a reference to the user, and no admin log entry about it, is left."""

from datetime import date, timedelta

from allauth.account.models import EmailAddress
from allauth.mfa.models import Authenticator
from allauth.socialaccount.models import SocialAccount
from django.apps import apps
from django.contrib.admin.models import CHANGE, DELETION, LogEntry
from django.contrib.auth.models import Group, Permission, User
from django.contrib.contenttypes.models import ContentType
from django.contrib.sessions.models import Session
from django.core.cache import cache
from django.db import connection, transaction
from django.test import TestCase, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from activities.models import PolarConnection
from core.models import DataDownload, UserProfile
from core import admin_log
from core.tasks import clean_up_deleted_user, clear_expired_sessions_and_admin_log, purge_unverified_users
from core.tests_account_deletion import AccountTestMixin
from core.tests_data_export import make_everything, make_user, make_world
from cost.models import SeasonPass

LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "deleted-user-rows"}}


def user_references():
    """Every column of an installed model that points at a user, also in the tables of many-to-many fields."""
    return [
        (model, field)
        for model in apps.get_models(include_auto_created=True)
        for field in model._meta.local_fields
        if field.is_relation and field.related_model is User
    ]


def rows_of(user_id):
    return {
        f"{model._meta.label}.{field.name}": model._default_manager.filter(**{field.attname: user_id}).count()
        for model, field in user_references()
    }


def log(by, about, repr_=None):
    return LogEntry.objects.create(
        user=by,
        content_type=ContentType.objects.get_for_model(type(about)),
        object_id=str(about.pk),
        object_repr=repr_ or str(about),
        action_flag=CHANGE,
    )


def entries_about(user, profile_pk):
    return LogEntry.objects.filter(
        content_type=ContentType.objects.get_for_model(User), object_id=str(user.pk)
    ) | LogEntry.objects.filter(content_type=ContentType.objects.get_for_model(UserProfile), object_id=str(profile_pk))


@override_settings(CACHES=LOCMEM)
class NothingLeftTests(AccountTestMixin, TransactionTestCase):
    def setUp(self):
        cache.clear()
        self.patch_tasks()
        self.start_patch("cost.signals.recompute_activity_costs.delay")
        self.start_patch("core.views.disconnect_strava", return_value=True)

    def seed(self, user, other, world, number):
        make_everything(user, world, number, f"person{number}")
        PolarConnection.objects.create(user=user, access_token="a", refresh_token="r", expires_at=timezone.now())
        DataDownload.objects.create(user=user, requested_on=timezone.now())
        Authenticator.objects.create(user=user, type=Authenticator.Type.RECOVERY_CODES, data={})
        user.groups.add(Group.objects.get_or_create(name="testers")[0])
        user.user_permissions.add(Permission.objects.first())
        UserProfile.objects.filter(user=other).update(premium_granted_by=user)

    def test_no_row_of_the_user_is_left(self):
        world = make_world()
        user, other = make_user("leaving"), make_user("staying")
        with transaction.atomic():  # the trips are clustered once, after the commit
            self.seed(user, other, world, 1)
        profile_pk = user.userprofile.pk
        log(user, other)  # made by the user: goes with the account
        log(other, user)
        log(other, user.userprofile)
        client = self.client_for(user)

        before = rows_of(user.pk)
        # A new table with a user reference has to get a row in seed()
        self.assertEqual([name for name, count in before.items() if not count], [])

        response = self.delete_account(client)()
        self.assertEqual(response.status_code, 302)
        self.assertFalse(User.objects.filter(pk=user.pk).exists())
        self.clean_up.assert_called_once_with(user.pk)
        clean_up_deleted_user(user.pk)

        self.assertEqual({name: count for name, count in rows_of(user.pk).items() if count}, {})
        self.assertFalse(entries_about(user, profile_pk).exists())
        # These tables say whose a row is only inside its data
        self.assertEqual([s for s in Session.objects.all() if s.get_decoded().get("_auth_user_id") == str(user.pk)], [])


NAMES = ("leaving", "Givenname", "Familyname")  # the username and address, and the connected account's name


@override_settings(
    CACHES=LOCMEM,
    STORAGES={"staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}},
)
class AdminLogTests(TestCase):
    def setUp(self):
        cache.clear()
        self.staff = User.objects.create_superuser("staff", "staff@example.com")
        self.world = make_world()
        self.other = make_user("staying")
        self.kept = self.entries_about(self.other)
        group = Group.objects.create(name="testers")
        # Another type, though its text names the person: the record of what staff did
        self.kept.append(log(self.staff, group, repr_="group of leaving"))

    def person(self, username):
        user = make_user(username)
        return user, self.entries_about(user)

    def entries_about(self, user, purged=False):
        """One entry of each type that is cleaned up."""
        email = EmailAddress.objects.create(user=user, email=user.email, primary=True)
        objects = [user, user.userprofile, email]
        name = "Otherfirst Otherlast" if user.username == "staying" else "Givenname Familyname"
        if not purged:
            account = SocialAccount.objects.create(
                user=user, provider="strava", uid=f"{user.pk}", extra_data={"firstname": name}
            )
            objects.append(account)
        season_pass = SeasonPass.objects.create(
            user=user,
            skiarea=self.world["area"],
            price=500,
            valid_from=date(2025, 11, 1),
            valid_until=date(2026, 4, 30),
        )
        objects.append(season_pass)
        return [log(self.staff, o, repr_=f"{o} {name}" if o._meta.model is SocialAccount else None) for o in objects]

    def left(self):
        return set(LogEntry.objects.values_list("pk", flat=True))

    def assert_gone(self):
        kept = {entry.pk for entry in self.kept}
        self.assertEqual(self.left(), kept)
        texts = LogEntry.objects.exclude(content_type=ContentType.objects.get_for_model(Group))
        for entry in texts:
            for name in NAMES:
                self.assertNotIn(name, f"{entry.object_repr} {entry.change_message}")

    def test_own_deletion(self):
        user, _ = self.person("leaving")
        pk = user.pk
        user.delete()
        for _ in range(2):
            clean_up_deleted_user(pk)
            self.assert_gone()

    def test_deletion_in_the_admin_then_the_daily_task(self):
        user, _ = self.person("leaving")
        self.client.force_login(self.staff, backend="django.contrib.auth.backends.ModelBackend")
        response = self.client.post(f"/admin/auth/user/{user.pk}/delete/", {"post": "yes"})
        self.assertEqual(response.status_code, 302)
        self.assertFalse(User.objects.filter(pk=user.pk).exists())
        # The admin's own entry of the deletion names the user
        self.assertTrue(LogEntry.objects.filter(action_flag=DELETION, object_repr="leaving").exists())

        clear_expired_sessions_and_admin_log()

        self.assert_gone()

    def test_purge_then_the_daily_task(self):
        user = make_user("leaving")
        self.entries_about(user, purged=True)  # an account with a connection is not purged
        User.objects.filter(pk=user.pk).update(date_joined=timezone.now() - timedelta(days=400))
        purge_unverified_users()
        self.assertFalse(User.objects.filter(pk=user.pk).exists())

        clear_expired_sessions_and_admin_log()

        self.assert_gone()

    def test_entries_without_a_usable_id(self):
        kept = []
        for model in admin_log.MODELS:
            about = {"user": self.staff, "content_type": ContentType.objects.get_for_model(model)}
            about |= {"object_repr": "x", "action_flag": CHANGE}
            kept.append(LogEntry.objects.create(object_id=None, **about))
            for object_id in ("", "abc", "1 OR 1=1", "9" * 40):
                LogEntry.objects.create(object_id=object_id, **about)

        clear_expired_sessions_and_admin_log()

        # Without an id it is about no object; a text that is no number names none that exists
        self.assertEqual(self.left(), {entry.pk for entry in self.kept + kept})

    def test_one_delete_per_type(self):
        with CaptureQueriesContext(connection) as queries:
            admin_log.delete_entries_about_missing_objects()
        deletes = [q["sql"] for q in queries if q["sql"].startswith("DELETE")]
        self.assertEqual(len(deletes), len(admin_log.MODELS))

    def test_entries_made_by_a_deleted_user_go_with_the_account(self):
        self.staff.delete()
        self.assertEqual(self.left(), set())
