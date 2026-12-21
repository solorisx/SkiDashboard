from django.contrib.auth.models import AnonymousUser, User
from django.template import RequestContext, Template
from django.test import RequestFactory, TestCase
from django.urls import reverse

PROBE = """{% extends 'base/base.html' %}
{% block title %}probe-title{% endblock %}
{% block extra_head %}<meta name="probe-head">{% endblock %}
{% block extra_css %}<meta name="probe-css">{% endblock %}
"""


class BaseLayoutHeadTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="layout", email="layout@example.com", password="x")

    def render(self, source):
        for user in (AnonymousUser(), self.user):
            request = RequestFactory().get("/")
            request.user = user
            with self.subTest(authenticated=user.is_authenticated):
                yield Template(source).render(RequestContext(request))

    def assertSingleHead(self, html):
        for tag in ("<head>", "</head>", "<title>", "</title>"):
            self.assertEqual(html.count(tag), 1, tag)

    def test_child_blocks_render_in_head_after_base_styles(self):
        for html in self.render(PROBE):
            self.assertSingleHead(html)
            self.assertIn("<title>probe-title</title>", html)
            head = html[html.index("<head>") : html.index("</head>")]
            base_style_end = head.index("</style>")
            for marker in ('<meta name="probe-head">', '<meta name="probe-css">'):
                self.assertEqual(html.count(marker), 1, marker)
                self.assertIn(marker, head)
                self.assertGreater(head.index(marker), base_style_end)
            self.assertLess(head.index("probe-head"), head.index("probe-css"))

    def test_default_title(self):
        for html in self.render("{% extends 'base/base.html' %}"):
            self.assertSingleHead(html)
            self.assertIn("<title>SlopeLog</title>", html)

    def test_landing_title(self):
        response = self.client.get(reverse("landing"))
        self.assertContains(response, "<title>SlopeLog - Track Your Adventures</title>", html=False)
