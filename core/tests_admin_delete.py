"""The admin's deletion of users and ski days: counts instead of every row, and only for superusers."""

from django.contrib import admin
from django.contrib.auth.models import Permission, User
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from activities.models import Activity, ActivitySource, Lap, LiftRide, UploadedFile
from activities.tests.test_account_deletion_speed import seed

FILE_DATA = '"activities_uploadedfile"."data"'
BACKEND = "django.contrib.auth.backends.ModelBackend"


def make_user(username, days, files, laps=1):
    """A user with ski days of ``laps`` rides each, and ``files`` uploaded files, all on the first day."""
    user = seed(username, days, laps, piste_rides=False)
    add_files(user, Activity.objects.filter(user=user).first(), files)
    return user


def add_files(user, day, files):
    start = UploadedFile.objects.count()
    for number in range(start, start + files):
        source = ActivitySource.objects.create(activity=day, user=user, provider="file", external_id=str(number))
        UploadedFile.objects.create(
            user=user,
            source=source,
            sha256=f"{number:064}",
            original_name=f"{number}.gpx",
            data=b"made up",
            size_bytes=7,
            compressed_bytes=7,
        )
    # One that no day came of: the user's, but no day's
    UploadedFile.objects.create(
        user=user, sha256=f"f{user.pk:063}", original_name="x.gpx", data=b"made up", size_bytes=7, compressed_bytes=7
    )


def url(name, *args):
    return reverse(f"admin:{name}", args=args)


def delete_url(obj):
    return url(f"{obj._meta.app_label}_{obj._meta.model_name}_delete", obj.pk)


@override_settings(STORAGES={"staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}})
class AdminDeleteTestCase(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser("admin", "admin@example.com", "pw")
        self.client.force_login(self.admin, backend=BACKEND)

    def ask(self, obj):
        return self.client.get(delete_url(obj))

    def confirm(self, obj):
        return self.client.post(delete_url(obj), {"post": "yes"})

    def selected(self, objs, confirmed=False):
        opts = objs[0]._meta
        data = {"action": "delete_selected", "_selected_action": [obj.pk for obj in objs]}
        if confirmed:
            data["post"] = "yes"
        return self.client.post(url(f"{opts.app_label}_{opts.model_name}_changelist"), data)

    def queries(self, request):
        with CaptureQueriesContext(connection) as captured:
            response = request()
        self.assertIn(response.status_code, (200, 302))
        return [query["sql"] for query in captured.captured_queries]

    def assert_no_file_data(self, request):
        sql = self.queries(request)
        self.assertFalse([statement for statement in sql if FILE_DATA in statement])


class UploadedFileDataTests(AdminDeleteTestCase):
    def setUp(self):
        super().setUp()
        self.user = make_user("skier", days=2, files=3)
        self.day = ActivitySource.objects.filter(user=self.user).first().activity

    def test_user_page(self):
        self.assert_no_file_data(lambda: self.ask(self.user))

    def test_user_confirmed(self):
        self.assert_no_file_data(lambda: self.confirm(self.user))
        self.assertFalse(User.objects.filter(pk=self.user.pk).exists())

    def test_users_selected(self):
        self.assert_no_file_data(lambda: self.selected([self.user]))
        self.assert_no_file_data(lambda: self.selected([self.user], confirmed=True))
        self.assertFalse(User.objects.filter(pk=self.user.pk).exists())

    def test_day_page(self):
        self.assert_no_file_data(lambda: self.ask(self.day))

    def test_day_confirmed(self):
        self.assert_no_file_data(lambda: self.confirm(self.day))
        self.assertFalse(Activity.objects.filter(pk=self.day.pk).exists())

    def test_days_selected(self):
        self.assert_no_file_data(lambda: self.selected([self.day]))
        self.assert_no_file_data(lambda: self.selected([self.day], confirmed=True))
        self.assertFalse(Activity.objects.filter(pk=self.day.pk).exists())


class QueryCountTests(AdminDeleteTestCase):
    def setUp(self):
        super().setUp()
        self.small = make_user("small", days=1, files=1)
        self.large = make_user("large", days=20, files=15, laps=10)

    def day_of(self, user):
        return ActivitySource.objects.filter(user=user).first().activity

    def assert_same_number(self, request, small, large):
        # The first request of a test also fills caches
        request(small)
        self.assertEqual(len(self.queries(lambda: request(small))), len(self.queries(lambda: request(large))))

    def test_user_pages(self):
        self.assert_same_number(self.ask, self.small, self.large)
        self.assert_same_number(lambda user: self.selected([user]), self.small, self.large)

    def test_day_pages(self):
        # More files and laps on the large user's day
        small, large = self.day_of(self.small), self.day_of(self.large)
        self.assert_same_number(self.ask, small, large)
        self.assert_same_number(lambda day: self.selected([day]), small, large)

    def test_user_confirmed(self):
        # As in AccountDeletionQueryTests, the deletion itself batches: allow one query per hundred rows
        self.ask(self.small)
        small = len(self.queries(lambda: self.confirm(self.small)))
        large = len(self.queries(lambda: self.confirm(self.large)))
        self.assertLessEqual(large - small, (20 * 10) // 100)


class CountTests(AdminDeleteTestCase):
    def setUp(self):
        super().setUp()
        self.anna = make_user("anna", days=3, files=2)
        self.ben = make_user("ben", days=2, files=4)
        make_user("other", days=5, files=6)

    def assert_shows(self, response, names, counts):
        listed = [f"<li>{name}</li>" for name in names] + [f"<li>{label}: {n}</li>" for label, n in counts.items()]
        for item in listed:
            self.assertContains(response, item, html=True)
        self.assertEqual(dict(response.context["model_count"]), counts)

    def test_one_user(self):
        # The two files attached to a day and the one that no day came of
        self.assert_shows(self.ask(self.anna), [f"User: anna ({self.anna.pk})"], {"Ski days": 3, "Uploaded files": 3})

    def test_several_users(self):
        response = self.selected([self.anna, self.ben])
        self.assert_shows(
            response,
            [f"User: anna ({self.anna.pk})", f"User: ben ({self.ben.pk})"],
            {"Ski days": 5, "Uploaded files": 8},
        )

    def test_one_day(self):
        day = ActivitySource.objects.filter(user=self.ben).first().activity
        self.assert_shows(self.ask(day), [f"Activity: Ski day ({day.pk})"], {"Uploaded files": 4})

    def test_several_days(self):
        days = [ActivitySource.objects.filter(user=user).first().activity for user in (self.anna, self.ben)]
        self.assert_shows(self.selected(days), [f"Activity: Ski day ({day.pk})" for day in days], {"Uploaded files": 6})

    def test_names_are_escaped(self):
        User.objects.filter(pk=self.anna.pk).update(username="<b>anna</b>")
        self.assertContains(self.ask(self.anna), "User: &lt;b&gt;anna&lt;/b&gt; (")


class ConfirmedDeletionTests(AdminDeleteTestCase):
    def setUp(self):
        super().setUp()
        self.users = [make_user(name, days=2, files=2, laps=2) for name in ("anna", "ben")]
        self.other = make_user("other", days=2, files=2, laps=2)

    def assert_only_others_left(self):
        self.assertEqual(set(User.objects.all()), {self.admin, self.other})
        for model in (Activity, ActivitySource, UploadedFile):
            self.assertEqual(set(model.objects.values_list("user", flat=True)), {self.other.pk}, model)
        self.assertEqual(Activity.objects.count(), 2)
        self.assertEqual(UploadedFile.objects.count(), 3)
        self.assertEqual(Lap.objects.count(), 4)
        self.assertEqual(LiftRide.objects.count(), 4)

    def test_users_one_by_one(self):
        for user in self.users:
            self.assertRedirects(self.confirm(user), url("auth_user_changelist"))
        self.assert_only_others_left()

    def test_users_selected(self):
        self.assertEqual(self.selected(self.users, confirmed=True).status_code, 302)
        self.assert_only_others_left()

    def test_day(self):
        day = ActivitySource.objects.filter(user=self.other).first().activity
        self.confirm(day)
        self.assertFalse(Activity.objects.filter(pk=day.pk).exists())
        self.assertFalse(UploadedFile.objects.filter(source__activity=day.pk).exists())
        self.assertEqual(UploadedFile.objects.filter(user=self.other).count(), 1)
        self.assertEqual(Activity.objects.filter(user=self.other).count(), 1)


class StaffTests(AdminDeleteTestCase):
    """Staff with every permission, but not a superuser."""

    def setUp(self):
        super().setUp()
        self.user = make_user("skier", days=1, files=1)
        self.day = Activity.objects.get(user=self.user)
        staff = User.objects.create_user("staff", "staff@example.com", "pw", is_staff=True)
        staff.user_permissions.set(Permission.objects.all())
        self.client.force_login(staff, backend=BACKEND)

    def assert_refused(self, obj):
        for response in (self.ask(obj), self.selected([obj])):
            self.assertEqual(response.context["perms_lacking"], {str(obj._meta.verbose_name)})
            self.assertNotContains(response, 'name="post"')
        self.assertEqual(self.confirm(obj).status_code, 403)
        self.assertEqual(self.selected([obj], confirmed=True).status_code, 403)
        self.assertTrue(type(obj).objects.filter(pk=obj.pk).exists())
        self.assertEqual(UploadedFile.objects.filter(user=self.user).count(), 2)

    def test_user(self):
        self.assert_refused(self.user)

    def test_day(self):
        self.assert_refused(self.day)


class UserAdminPagesTests(AdminDeleteTestCase):
    def test_the_users_other_pages(self):
        user = User.objects.create_user("skier", "skier@example.com", "pw")
        self.assertContains(self.client.get(url("auth_user_changelist")), "skier@example.com")
        self.assertContains(self.client.get(url("auth_user_change", user.pk)), "skier@example.com")
        self.assertContains(self.client.get(url("auth_user_add")), 'name="password1"')
        password = url("auth_user_password_change", user.pk)
        self.assertContains(self.client.get(password), 'name="password1"')
        response = self.client.post(password, {"password1": "a-new-made-up-word", "password2": "a-new-made-up-word"})
        self.assertEqual(response.status_code, 302)
        user.refresh_from_db()
        self.assertTrue(user.check_password("a-new-made-up-word"))

    def test_registered_with_the_django_user_admin(self):
        from django.contrib.auth.admin import UserAdmin

        self.assertIsInstance(admin.site.get_model_admin(User), UserAdmin)
