import json
from unittest import mock

from django.contrib.auth.models import User
from django.template import Context, Template
from django.test import TestCase
from django.utils import timezone

from activities.models import Activity

from .helpers import make_activity


class JsonJsFilterTests(TestCase):
    def render(self, value):
        return Template("{% load custom_filters %}{{ value|json_js }}").render(Context({"value": value}))

    def test_escapes_script_breakout_in_json_string(self):
        out = self.render(json.dumps({"name": "</script><script>alert(1)</script>"}))
        self.assertNotIn("<", out)
        self.assertEqual(json.loads(out)["name"], "</script><script>alert(1)</script>")

    def test_serializes_python_objects(self):
        out = self.render([{"name": "A & <B>"}])
        self.assertNotIn("<", out)
        self.assertEqual(json.loads(out), [{"name": "A & <B>"}])


class StravaWebhookDeleteTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user("owner", "owner@example.com")
        self.owner.socialaccount_set.create(provider="strava", uid="111")
        self.other = User.objects.create_user("other", "other@example.com")
        self.other.socialaccount_set.create(provider="strava", uid="222")

    @mock.patch("activities.tasks.load_activity")
    def test_task_keeps_activity_that_still_exists_on_strava(self, load):
        from activities.tasks import delete_strava_activity_task

        activity = make_activity(self.owner, timezone.now(), 999)
        delete_strava_activity_task(self.owner.id, 999)
        load.assert_called_once()
        self.assertTrue(Activity.objects.filter(pk=activity.pk).exists())

    @mock.patch("activities.tasks.load_activity")
    def test_task_deletes_activity_gone_from_strava(self, load):
        from stravalib.exc import ObjectNotFound
        from activities.tasks import delete_strava_activity_task

        load.side_effect = ObjectNotFound("gone")
        activity = make_activity(self.owner, timezone.now(), 999)
        kept = make_activity(self.other, timezone.now(), 998)
        delete_strava_activity_task(self.owner.id, 999)
        self.assertFalse(Activity.objects.filter(pk=activity.pk).exists())
        self.assertTrue(Activity.objects.filter(pk=kept.pk).exists())
