"""What the browser is told to delete at sign-out, and what every page deletes of anybody but its user."""

import json
import os
import re
import shutil
import subprocess
from unittest import mock

from django.contrib.auth.models import AnonymousUser, User
from django.contrib.gis.geos import LineString, MultiPolygon, Polygon
from django.core.exceptions import SuspiciousOperation
from django.db import OperationalError
from django.template.loader import render_to_string
from django.test import Client, RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils.crypto import get_random_string
from django.views import defaults

from core.models import UserProfile
from core.tests import make_activity
from core.unsubscribe import make_token
from osm.models import SkiArea

HEADER = "Clear-Site-Data"
SCRIPT = re.compile(r"<script>\s*(\(function \(user\).*?)</script>", re.S)

# Runs the script with invented storage, and prints what is left
HARNESS = """
const { script, local, session, names, cookie, answer, again } = JSON.parse(require("fs").readFileSync(0));
const storage = (items) => Object.defineProperties({ ...items }, {
  getItem: { value(key) { return Object.hasOwn(this, key) ? this[key] : null; } },
  removeItem: { value(key) { delete this[key]; } },
});
globalThis.localStorage = storage(local);
globalThis.sessionStorage = storage(session);
const left = new Set(names);
globalThis.caches = { keys: async () => [...left], delete: async (name) => left.delete(name) };
const page = { posts: [], went: [], stopped: 0, style: {}, body: "" };
const button = { focus() {} };
const documentElement = {
  style: page.style,
  set innerHTML(html) { page.body = html; },
  querySelector: () => button,
};
let reads = 0;
// Somebody signs in after the script has looked `answer.looks` times
globalThis.document = {
  documentElement,
  body: { style: {} },
  get cookie() { return (reads += 1) > answer.looks ? "csrftoken=two" : cookie; },
};
globalThis.location = { pathname: "/home/", search: "?a=1", replace: (address) => page.went.push(address) };
globalThis.window = { stop: () => (page.stopped += 1) };
// Ten seconds are over at once
const wait = setTimeout;
globalThis.setTimeout = (run, ms) => wait(run, ms === 10000 ? 10 : ms);
globalThis.fetch = async (address, { headers, ...init }) => {
  // What there is while the session is being ended
  page.posts.push([address, headers["X-CSRFToken"], init, page.style.display, Object.keys(localStorage)]);
  if (answer.fails) throw new TypeError("Failed to fetch");
  return answer.silent ? new Promise(() => {}) : answer;
};
new Function(script)();
const report = () => {
  console.log(JSON.stringify([Object.keys(localStorage), Object.keys(sessionStorage), [...left], page]));
  process.exit();
};
if (again) wait(() => button.onclick(), 40);
wait(report, 80);
"""


def script_of(html):
    """The clearing script of a page, or None."""
    found = SCRIPT.search(html)
    return found and found.group(1)


class SignOutHeaderTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="device", email="device@example.com")
        self.client.force_login(self.user)

    def test_signing_out(self):
        response = self.client.post(reverse("account_logout"))
        self.assertRedirects(response, "/", fetch_redirect_response=False)
        self.assertEqual(response[HEADER], '"storage"')
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_next_address_is_kept(self):
        response = self.client.post(reverse("account_logout"), {"next": "/coverage/"})
        self.assertRedirects(response, "/coverage/", fetch_redirect_response=False)
        self.assertEqual(response[HEADER], '"storage"')

    def test_question_page(self):
        response = self.client.get(reverse("account_logout"))
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(HEADER, response)

    def test_nobody_signed_in(self):
        self.client.logout()
        for method in (self.client.get, self.client.post):
            self.assertNotIn(HEADER, method(reverse("account_logout")))

    def test_refused_without_a_token(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        for name in ("account_logout", "account_delete"):
            with self.subTest(name=name):
                response = client.post(reverse(name), {"confirm": "DELETE"})
                self.assertEqual(response.status_code, 403)
                self.assertNotIn(HEADER, response)
                self.assertIn("_auth_user_id", client.session)


class DeletionHeaderTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="device", email="device@example.com")
        self.client.force_login(self.user)

    def delete(self, **data):
        with mock.patch("core.views.clean_up_deleted_user.delay"):
            return self.client.post(reverse("account_delete"), data)

    def test_deleted(self):
        response = self.delete(confirm="DELETE")
        self.assertRedirects(response, reverse("home"), fetch_redirect_response=False)
        self.assertEqual(response[HEADER], '"storage"')
        self.assertFalse(User.objects.filter(pk=self.user.pk).exists())

    def test_deleted_by_another_request(self):
        with mock.patch("core.views.delete_account", return_value=None):
            self.assertEqual(self.delete(confirm="DELETE")[HEADER], '"storage"')

    def test_not_deleted(self):
        self.assertNotIn(HEADER, self.client.get(reverse("account_delete")))
        self.assertNotIn(HEADER, self.delete())
        with (
            mock.patch("core.views.delete_account", side_effect=OperationalError),
            mock.patch("core.views.is_busy", return_value=True),
        ):
            response = self.delete(confirm="DELETE")
        self.assertEqual(response.status_code, 503)
        self.assertNotIn(HEADER, response)


class OwnerScriptTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="device", email="device@example.com")

    def assertNames(self, html, number):
        script = script_of(html)
        self.assertIsNotNone(script)
        self.assertTrue(script.rstrip().endswith(f"}})('{number}');"), script[-40:])

    def test_first_in_the_head(self):
        html = self.client.get("/").content.decode()
        head = html[html.index("<head>") : html.index("(function (user)")]
        self.assertEqual(re.findall(r"<(\w+)", head), ["head", "meta", "script"])

    def test_pages_name_their_user_only(self):
        for path in ("/", "/accounts/login/", "/coverage/", "/nothing-here/"):
            with self.subTest(path=path):
                self.assertNames(self.client.get(path).content.decode(), "")
        self.client.force_login(self.user)
        for path in (reverse("home"), "/coverage/", "/nothing-here/"):
            with self.subTest(path=path, signed_in=True):
                html = self.client.get(path).content.decode()
                self.assertNames(html, self.user.pk)
                self.assertNotIn("device", script_of(html).lower())

    def test_sign_in_pages(self):
        UserProfile.objects.get_or_create(user=self.user)
        unsubscribe = reverse("summary_email_unsubscribe", args=[make_token(self.user.pk)])
        names = ("account_login", "account_signup", "account_reset_password", "account_reset_password_done")
        code_page = reverse("account_email_verification_sent")
        pages = [*map(reverse, names), unsubscribe, code_page]
        for signed_in, paths in ((False, pages), (True, [reverse("account_logout"), unsubscribe])):
            if signed_in:
                self.client.force_login(self.user)
            for path in paths:
                with self.subTest(path=path.replace(unsubscribe, "unsubscribe"), signed_in=signed_in):
                    if path == code_page:
                        value = get_random_string(20)
                        form = {"email": "new@example.test", "password1": value, "password2": value}
                        with mock.patch("core.tasks.send_email_async.delay"):
                            self.client.post(reverse("account_signup"), form)
                    response = self.client.get(path)
                    self.assertTemplateUsed(response, "base/account.html")
                    html = response.content.decode()
                    self.assertNames(html, self.user.pk if signed_in else "")
                    self.assertEqual(
                        re.findall(r"<(\w+)", html[html.index("<head>") :])[:3], ["head", "meta", "script"]
                    )

    def test_the_map_of_a_day(self):
        square = Polygon(((7, 46), (7.1, 46), (7.1, 46.1), (7, 46.1), (7, 46)))
        activity = make_activity(self.user)
        activity.ski_area = SkiArea.objects.create(osm_id=424243, name="Invented", geom=MultiPolygon(square))
        activity.geom = LineString((7, 46), (7.01, 46.01), srid=4326)
        activity.save()
        self.client.force_login(self.user)
        response = self.client.get(reverse("activity_map", args=[activity.pk]))
        self.assertTemplateUsed(response, "segment_map.html")
        html = response.content.decode()
        self.assertNames(html, self.user.pk)
        self.assertEqual(re.findall(r"<(\w+)", html[html.index("<head>") :])[:3], ["head", "meta", "script"])

    @override_settings(NEW_CLIENT_ENABLED=True, NEW_CLIENT_USER_IDS=frozenset())
    def test_a_user_who_is_not_listed(self):
        self.client.force_login(self.user)
        response = self.client.get("/app/", follow=True)
        self.assertRedirects(response, "/home/")
        self.assertNames(response.content.decode(), self.user.pk)

    def test_large_numbers_are_plain(self):
        self.user = User.objects.create_user(id=1234567, username="large")
        self.client.force_login(self.user)
        with self.settings(USE_THOUSAND_SEPARATOR=True):
            self.assertNames(self.client.get("/coverage/").content.decode(), 1234567)

    def test_a_bad_request_of_a_known_user(self):
        request = RequestFactory().get("/")
        request.user = self.user
        response = defaults.bad_request(request, SuspiciousOperation())
        self.assertEqual(response.status_code, 400)
        self.assertNames(response.content.decode(), self.user.pk)

    def test_nothing_where_the_user_is_unknown(self):
        # Refused before anybody has asked who it is
        self.client.force_login(self.user)
        response = self.client.get("/coverage/", HTTP_HOST="not a host")
        self.assertContains(response, "Bad request", status_code=400)
        self.assertIsNone(script_of(response.content.decode()))
        for context in ({}, {"request": RequestFactory().get("/")}):
            with self.subTest(context=context):
                self.assertNotIn("<script", render_to_string("includes/device_owner.html", context))


class ScriptRunner(SimpleTestCase):
    KEYS = {"slopelog-owner": "1", "slopelog-areas": "x", "slopelog-theme": "dark", "slopelog-theme-device": "1"}
    OLD = {"sidebarCollapsed": "1"}
    NOTES = {"import-unsent:1": "2", "timezoneSent": "1"}
    DATA = ["slopelog-data-1-a.js", "slopelog-data-1-b.js"]
    PROGRAM = ["slopelog-app-0", "slopelog-shell-v3"]

    def run_as(self, *args, **kwargs):
        """What is left in both storages and the caches after a page of user `number` (None: nobody)."""
        return self.run_page(*args, **kwargs)[:3]

    def run_page(self, number, local=None, session=None, cookie="", answer=None, again=False):
        """As `run_as`, and what the page did."""
        node = shutil.which("node")
        if node is None:
            if os.environ.get("CI"):
                self.fail("Node is required to run the JavaScript tests in CI")
            self.skipTest("Node is not installed")
        request = RequestFactory().get("/")
        request.user = AnonymousUser() if number is None else User(pk=number)
        given = {
            "script": script_of(render_to_string("includes/device_owner.html", {"request": request})),
            "local": {**self.KEYS, **self.OLD} if local is None else local,
            "session": self.NOTES if session is None else session,
            "names": self.DATA + self.PROGRAM,
            "cookie": cookie,
            "answer": answer or {},
            "again": again,
        }
        result = subprocess.run(
            [node, "-e", HARNESS], input=json.dumps(given), capture_output=True, text=True, timeout=60
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)


class OwnerScriptRunTests(ScriptRunner):
    def test_own_page_deletes_nothing(self):
        self.assertEqual(self.run_as(1), [[*self.KEYS, *self.OLD], list(self.NOTES), self.DATA + self.PROGRAM])

    def test_anybody_elses_data_goes(self):
        for number in (None, 2, 11):
            with self.subTest(number=number):
                self.assertEqual(self.run_as(number), [list(self.OLD), ["timezoneSent"], self.PROGRAM])

    def test_data_without_an_owner_goes(self):
        for number in (None, 1):
            with self.subTest(number=number):
                self.assertEqual(self.run_as(number, local={})[2], self.PROGRAM)

    def test_that_the_install_hint_is_over_stays_and_nothing_else_of_it(self):
        for value, left in (("over", ["slopelog-install"]), ('{"first":"Sat Jan 10 2026","shown":[]}', [])):
            with self.subTest(value=value):
                local = {**self.KEYS, "slopelog-install": value}
                self.assertEqual(self.run_as(None, local=local)[0], left)

    def test_note_of_an_ended_session_waits_for_its_user(self):
        # The client has deleted the rest already
        for number, left in ((None, True), (1, True), (2, False)):
            with self.subTest(number=number):
                self.assertEqual("import-unsent:1" in self.run_as(number, local={})[1], left)


class SignedOutHereTests(ScriptRunner):
    """Somebody signed out on this device without a signal: the next page ends the session."""

    MARK = "slopelog-signing-out"
    REDIRECT = {"type": "opaqueredirect", "status": 0}

    def open(self, number=1, cookie="a=b; csrftoken=one", **kwargs):
        """The page, by default of the user who has left, on whose device is still something."""
        return self.run_page(number, {**self.KEYS, **self.OLD, self.MARK: "one"}, cookie=cookie, **kwargs)

    def test_the_choice_about_installing_goes_too(self):
        local = {**self.KEYS, self.MARK: "one", "slopelog-install": "over"}
        page = self.run_page(1, local, cookie="a=b; csrftoken=one", answer=self.REDIRECT)
        self.assertEqual(page[0], [])

    def test_ends_the_session_before_anything_is_shown(self):
        local, session, names, page = self.open(answer=self.REDIRECT)
        init = {"method": "POST", "redirect": "manual"}
        # Everything but the mark has gone by the time it is asked for
        self.assertEqual(page["posts"], [["/accounts/logout/", "one", init, "none", ["sidebarCollapsed", self.MARK]]])
        self.assertEqual((page["stopped"], page["went"], page["body"]), (1, ["/"], ""))
        self.assertEqual((local, session, names), (list(self.OLD), ["timezoneSent"], self.PROGRAM))

    def test_somebody_has_signed_in_since(self):
        for number in (1, 2):
            with self.subTest(number=number):
                local, _, _, page = self.open(number, cookie="csrftoken=two", answer=self.REDIRECT)
                self.assertEqual((page["posts"], page["stopped"], page["went"]), ([], 0, []))
                self.assertNotIn("display", page["style"])
                self.assertNotIn(self.MARK, local)
                # Their own things stay
                self.assertEqual("slopelog-owner" in local, number == 1)

    def test_somebody_signs_in_meanwhile(self):
        # The mark is sent, not the cookie: the newer session refuses it
        local, _, _, page = self.open(answer={"status": 403, "looks": 2})
        self.assertEqual([post[1] for post in page["posts"]], ["one"])
        self.assertEqual(page["went"], ["/home/?a=1"])
        self.assertNotIn(self.MARK, local)

    def test_no_answer(self):
        for answer in ({"status": 403}, {"status": 500}, {"status": 200}, {"fails": True}, {"silent": True}):
            with self.subTest(answer=answer):
                local, _, _, page = self.open(answer=answer)
                self.assertEqual((len(page["posts"]), page["went"]), (1, []))
                self.assertIn(self.MARK, local)
                self.assertEqual(page["style"]["display"], "")
                self.assertIn("You signed out here, but Slopelog didn't answer.", page["body"])
                self.assertIn("Try again</button>", page["body"])

    def test_try_again(self):
        _, _, _, page = self.open(answer={"status": 500}, again=True)
        self.assertEqual((len(page["posts"]), page["went"]), (2, []))

    def test_nobody_is_signed_in(self):
        local, _, names, page = self.open(None, answer=self.REDIRECT)
        self.assertEqual((page["posts"], page["stopped"], page["went"]), ([], 0, []))
        self.assertEqual((local, names), (list(self.OLD), self.PROGRAM))
