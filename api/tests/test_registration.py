"""What cannot be registered, and what the endpoint modules may not use."""

from pathlib import Path

from django.test import SimpleTestCase
from ninja import Router
from ninja.errors import ConfigError

from api.base import ScopedRouter, V1Api
from api.testing import banned_names

API_DIR = Path(__file__).resolve().parent.parent
EXEMPT = {"base.py", "testing.py"}


class Registration(SimpleTestCase):
    def test_forbidden_registrations_raise(self):
        def f(request):
            return 1

        async def af(request):
            return 1

        def exempt(request):
            return 1

        exempt.csrf_exempt = True

        def duplicate():
            api = V1Api("duplicate")
            one, two = ScopedRouter(), ScopedRouter()
            one.get("/1", response=int)(f)
            two.get("/2", response=int)(f)
            api.add_router("/a", one)
            api.add_router("/b", two)
            return api.urls

        cases = {
            "auth": lambda: ScopedRouter().get("/x", response=int, auth=None)(f),
            "throttle": lambda: ScopedRouter().get("/x", response=int, throttle=[])(f),
            "hidden": lambda: ScopedRouter().get("/x", response=int, include_in_schema=False)(f),
            "no response": lambda: ScopedRouter().get("/x")(f),
            "async": lambda: ScopedRouter().get("/x", response=int)(af),
            "csrf_exempt": lambda: ScopedRouter().get("/x", response=int)(exempt),
            "methods": lambda: ScopedRouter().api_operation(["GET", "POST"], "/x", response=int)(f),
            "api default router": lambda: V1Api("a").get("/x", response=int, auth=None)(f),
            "plain router": lambda: ScopedRouter().add_router("/x", Router()),
            "plain router on api": lambda: V1Api("b").add_router("/x", Router()),
            "mount options": lambda: V1Api("c").add_router("/x", ScopedRouter(), auth=None),
            "duplicate operation_id": duplicate,
        }
        for name, register in cases.items():
            with self.subTest(name), self.assertRaises(ConfigError):
                register()
        with self.assertRaises(TypeError):
            ScopedRouter(auth=None)


class BannedNames(SimpleTestCase):
    def test_finds_ways_around_the_scope(self):
        for source in (
            "X.objects",
            "X._base_manager",
            "X.raw('')",
            "from django.db import connection",
            "request.body",
            "request.GET",
            "get_object_or_404(X)",
        ):
            self.assertTrue(list(banned_names(source)), source)
        self.assertEqual(list(banned_names("request.scope.mine(X).filter(a=1); body.items; request.user")), [])

    def test_api_modules_are_clean(self):
        files = [
            path
            for path in sorted(API_DIR.rglob("*.py"))
            if "tests" not in path.relative_to(API_DIR).parts and str(path.relative_to(API_DIR)) not in EXEMPT
        ]
        self.assertIn(API_DIR / "me.py", files)
        for path in files:
            with self.subTest(path=path.name):
                self.assertEqual(list(banned_names(path.read_text(encoding="utf-8"))), [])
