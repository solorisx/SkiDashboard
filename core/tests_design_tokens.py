"""Dependency-free WCAG contrast check for the design tokens (ADR-0003 §7)."""

import re
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

BASE = Path(settings.BASE_DIR) / "static" / "css"
TOKENS_CSS = BASE / "design-tokens.css"
BOOTSTRAP_CSS = BASE / "bootstrap-tokens.css"
MIN_RATIO = 4.5

TEXT_TOKENS = [
    "--sl-text-primary",
    "--sl-text-secondary",
    "--sl-text-muted",
    "--sl-text-faint",
    "--sl-link",
    "--sl-success-text",
    "--sl-danger-text",
    "--sl-warning-text",
]
SURFACES = ["--sl-bg-page", "--sl-bg-card", "--sl-bg-subtle"]
# (foreground, background) pairs that must reach MIN_RATIO in each theme
FILL_PAIRS = [
    ("--sl-on-primary", "--sl-btn-primary-bg"),
    ("--sl-on-primary", "--sl-success-bg"),
    ("--sl-on-primary", "--sl-danger-bg"),
    ("--sl-on-primary", "--sl-info-bg"),
    ("--sl-on-warning", "--sl-warning-bg"),
    ("--sl-on-primary", "--sl-neutral-bg"),
    ("--sl-on-primary", "--sl-accent-bg"),
    ("--sl-on-primary", "--sl-sign-green"),
    ("--sl-on-primary", "--sl-sign-blue"),
    ("--sl-on-primary", "--sl-sign-red"),
    ("--sl-on-primary", "--sl-sign-black"),
    ("--sl-on-new", "--sl-new"),
    ("--sl-on-ridden", "--sl-ridden"),
]
PAIRS = [(t, s) for t in TEXT_TOKENS for s in SURFACES] + FILL_PAIRS

HEX = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
VAR = re.compile(r"^var\(\s*(--[\w-]+)\s*\)$")


def parse_blocks(css):
    """Return [(selector, {--token: value})] for every top-level rule that declares custom properties."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    blocks = []
    for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
        props = dict(re.findall(r"(--[\w-]+)\s*:\s*([^;]+);", body))
        if props:
            blocks.append((" ".join(selector.split()), props))
    return blocks


def resolve(name, tokens):
    value = tokens[name].strip()
    for _ in range(10):
        m = VAR.match(value)
        if not m:
            return value
        value = tokens[m.group(1)].strip()
    raise AssertionError("alias loop at %s" % name)


def to_rgb(value):
    if not HEX.match(value):
        raise AssertionError("not a hex colour: %r" % value)
    h = value[1:]
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return [int(h[i : i + 2], 16) / 255 for i in (0, 2, 4)]


def luminance(value):
    r, g, b = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in to_rgb(value)]
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(fg, bg):
    hi, lo = sorted([luminance(fg), luminance(bg)], reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def theme_tokens():
    light, dark = {}, {}
    for selector, props in parse_blocks(TOKENS_CSS.read_text()):
        parts = [p.strip() for p in selector.split(",")]
        if ":root" in parts:
            light.update(props)
        if '[data-bs-theme="dark"]' in parts:
            dark.update(props)
    if not light or not dark:
        raise AssertionError("light (:root) or dark ([data-bs-theme=dark]) token block not found")
    return {"light": light, "dark": {**light, **dark}}


def lookup(ref, tokens):
    """A pair member is a token name or a literal hex colour; unknown tokens fail."""
    if ref.startswith("#"):
        return ref
    if ref not in tokens:
        raise AssertionError("unknown token %s" % ref)
    return resolve(ref, tokens)


class ContrastTests(SimpleTestCase):
    def test_text_pairs_meet_aa_in_both_themes(self):
        failures = []
        for theme, tokens in theme_tokens().items():
            for fg, bg in PAIRS:
                ratio = contrast(lookup(fg, tokens), lookup(bg, tokens))
                if ratio < MIN_RATIO:
                    failures.append("%s: %s on %s = %.2f" % (theme, fg, bg, ratio))
        self.assertEqual(failures, [])

    def test_ridden_fill_is_visible_on_page_and_card(self):
        for theme, tokens in theme_tokens().items():
            for surface in ("--sl-bg-page", "--sl-bg-card"):
                with self.subTest(theme=theme, surface=surface):
                    self.assertGreaterEqual(contrast(lookup("--sl-ridden", tokens), lookup(surface, tokens)), 3)

    def test_fill_of_what_was_ridden_before_the_day_is_visible_on_the_page(self):
        for theme, tokens in theme_tokens().items():
            with self.subTest(theme=theme):
                before = lookup("--sl-ridden-before", tokens)
                self.assertGreaterEqual(contrast(before, lookup("--sl-bg-page", tokens)), 3)
                self.assertNotEqual(before, lookup("--sl-ridden", tokens))

    def test_first_and_fourth_chart_colours_are_visible_on_cards(self):
        themes = theme_tokens()
        for name in ["--sl-chart-1", "--sl-chart-4"]:
            for theme, tokens in themes.items():
                with self.subTest(theme=theme, token=name):
                    self.assertGreaterEqual(contrast(lookup(name, tokens), lookup("--sl-bg-card", tokens)), 3)
        self.assertEqual(themes["dark"]["--sl-chart-1"], "#0ea5e9")
        self.assertEqual(themes["dark"]["--sl-chart-4"], "#f59e0b")

    def test_chart_colours_are_visible_on_cards_and_distinct(self):
        for theme, tokens in theme_tokens().items():
            colours = [lookup("--sl-chart-%d" % i, tokens) for i in range(1, 7)]
            self.assertEqual(len(set(colours)), 6, theme)
            for i, colour in enumerate(colours, 1):
                with self.subTest(theme=theme, token=i):
                    self.assertGreaterEqual(contrast(colour, lookup("--sl-bg-card", tokens)), 3)

    def test_chart_alpha_matches_first_chart_colour(self):
        for theme, tokens in theme_tokens().items():
            with self.subTest(theme=theme):
                expected = [round(c * 255) for c in to_rgb(lookup("--sl-chart-1", tokens))]
                actual = re.findall(r"\d+", tokens["--sl-chart-1-alpha"])[:3]
                self.assertEqual([int(c) for c in actual], expected)

    def test_second_chart_alpha_matches_second_chart_colour(self):
        for theme, tokens in theme_tokens().items():
            with self.subTest(theme=theme):
                expected = [round(c * 255) for c in to_rgb(lookup("--sl-chart-2", tokens))]
                actual = re.findall(r"\d+", tokens["--sl-chart-2-alpha"])[:3]
                self.assertEqual([int(c) for c in actual], expected)

    def test_sixth_chart_colour_is_slate(self):
        themes = theme_tokens()
        self.assertEqual(lookup("--sl-chart-6", themes["light"]), "#64748b")
        self.assertEqual(lookup("--sl-chart-6", themes["dark"]), "#94a3b8")

    def test_brand_hover_meets_aa_on_both_brand_backgrounds(self):
        css = (BASE / "layouts" / "sidebar.css").read_text()
        for selector, background in [
            (".sl-sidebar-brand:hover", "--sl-sidebar-bg"),
            (".mobile-topbar-brand:hover", "--sl-bg-card"),
        ]:
            token = re.search(re.escape(selector) + r"\s*\{\s*color:\s*var\((--[\w-]+)\)", css).group(1)
            for theme, tokens in theme_tokens().items():
                with self.subTest(theme=theme, selector=selector):
                    self.assertGreaterEqual(contrast(lookup(token, tokens), lookup(background, tokens)), MIN_RATIO)

    def test_solid_rarity_pill_text_meets_aa(self):
        # Fills and text are literals, so every declared text colour must work on the fill in both themes.
        css = re.sub(r"/\*.*?\*/", "", (BASE / "components" / "badges.css").read_text(), flags=re.S)
        for rarity in ["bronze", "silver", "gold", "platinum"]:
            selector = re.compile(r"\.badge-rarity-pill-%s\b" % rarity)
            body = ";".join(b for s, b in re.findall(r"([^{}]+)\{([^{}]*)\}", css) if selector.search(s))
            fills = re.findall(r"background(?:-color)?:\s*(#\w+)", body)
            texts = re.findall(r"(?<![\w-])color:\s*(#\w+|white)", body)
            self.assertEqual(len(fills), 1, rarity)
            self.assertTrue(texts, rarity)
            for text in texts:
                with self.subTest(rarity=rarity, text=text):
                    ratio = contrast("#ffffff" if text == "white" else text, fills[0])
                    self.assertGreaterEqual(ratio, MIN_RATIO)

    def test_legendary_gradient_stops_meet_aa(self):
        # Gradient stops and text are literals, so they are the same in light and dark themes.
        css = re.sub(r"/\*.*?\*/", "", (BASE / "components" / "badges.css").read_text(), flags=re.S)
        for selector in [".badge-rarity-pill-legendary", ".badge-icon-legendary"]:
            pattern = re.compile(re.escape(selector) + r"\b")
            body = ";".join(b for s, b in re.findall(r"([^{}]+)\{([^{}]*)\}", css) if pattern.search(s))
            stops = re.findall(
                r"#[0-9a-fA-F]{6}\b|#[0-9a-fA-F]{3}\b", " ".join(re.findall(r"background(?:-color)?:[^;]*", body))
            )
            texts = re.findall(r"(?<![\w-])color:\s*(#\w+|white)", body)
            self.assertGreaterEqual(len(stops), 2, selector)
            self.assertEqual(texts, ["white"], selector)
            for stop in stops:
                with self.subTest(selector=selector, stop=stop):
                    self.assertGreaterEqual(contrast("#ffffff", stop), MIN_RATIO)

    def test_primary_and_info_badges_differ(self):
        css = (BASE / "components" / "cards.css").read_text()
        fills = [
            re.search(re.escape(sel) + r"\s*\{\s*background-color:\s*var\((--[\w-]+)\)", css).group(1)
            for sel in (".type-primary", ".type-info")
        ]
        for theme, tokens in theme_tokens().items():
            with self.subTest(theme=theme):
                self.assertNotEqual(lookup(fills[0], tokens), lookup(fills[1], tokens))

    def test_unknown_token_fails(self):
        with self.assertRaises(AssertionError):
            lookup("--sl-does-not-exist", theme_tokens()["light"])

    def test_non_hex_text_value_fails(self):
        with self.assertRaises(AssertionError):
            contrast(lookup("--sl-shadow-sm", theme_tokens()["light"]), "#ffffff")

    def test_alias_is_resolved(self):
        self.assertEqual(resolve("--b", {"--a": "#fff", "--b": "var(--a)"}), "#fff")

    def test_known_ratio(self):
        self.assertAlmostEqual(contrast("#000000", "#ffffff"), 21.0, places=1)

    def test_dark_block_selector_includes_bs_theme(self):
        self.assertIn('[data-bs-theme="dark"]', TOKENS_CSS.read_text())

    def test_brand_tokens_unchanged(self):
        light = theme_tokens()["light"]
        expected = {
            "--sl-slope": "#0ea5e9",
            "--sl-slope-dark": "#0284c7",
            "--sl-pine": "#10b981",
            "--sl-summit": "#6366f1",
            "--sl-sun": "#f59e0b",
            "--sl-danger": "#ef4444",
            "--sl-chart-1": "#0284c7",
            "--sl-chart-5": "#ef4444",
            "--sl-diff-novice": "#4ade80",
            "--sl-diff-expert": "#1e293b",
            "--sl-rarity-bronze": "#cd7f32",
            "--sl-rarity-legendary": "#9400d3",
        }
        for name, value in expected.items():
            self.assertEqual(light[name], value, name)


class BootstrapMappingTests(SimpleTestCase):
    def setUp(self):
        self.css = BOOTSTRAP_CSS.read_text()

    def test_only_token_variables_for_colours(self):
        stripped = re.sub(r"/\*.*?\*/", "", self.css, flags=re.S)
        self.assertIsNone(re.search(r"#[0-9a-fA-F]{3,6}\b|rgba?\(\s*\d", stripped))

    def test_maps_required_bootstrap_variables(self):
        for var in [
            "--bs-body-bg",
            "--bs-body-color",
            "--bs-secondary-color",
            "--bs-tertiary-bg",
            "--bs-border-color",
            "--bs-emphasis-color",
            "--bs-link-color",
            "--bs-primary:",
            "--bs-primary-rgb",
            "--bs-success:",
            "--bs-danger:",
            "--bs-warning:",
            "--bs-focus-ring-color",
        ]:
            self.assertIn(var, self.css)
        self.assertIn(":root,\n[data-bs-theme]", self.css)

    def test_component_selectors_present(self):
        for sel in [
            ".btn-primary",
            ".btn-outline-primary",
            ".form-control:focus",
            ".card",
            ".table",
            ".modal-content",
            ".dropdown-menu",
            ".alert",
            ".input-group-text",
            ".pagination",
            ".nav-tabs",
            ".list-group",
            ".badge",
            ".toast",
            ".accordion",
            ".offcanvas",
            ".text-bg-warning",
        ]:
            self.assertIn(sel, self.css)

    def test_head_loads_after_tokens_and_old_overrides_gone(self):
        head = (Path(settings.BASE_DIR) / "core/templates/base/head.html").read_text()
        self.assertLess(head.index("design-tokens.css"), head.index("bootstrap-tokens.css"))
        self.assertLess(head.index("bootstrap.min.css"), head.index("bootstrap-tokens.css"))
        self.assertNotIn("html.dark .text-muted", head)
        self.assertNotIn("rgba(14, 165, 233", head)
        self.assertNotIn(".form-control:focus", head)  # focus ring lives in bootstrap-tokens.css

    def test_fill_and_text_colours_are_separate(self):
        self.assertIn("--bs-success: var(--sl-success-bg);", self.css)
        self.assertIn("--bs-warning-rgb: var(--sl-warning-bg-rgb);", self.css)
        self.assertIn(".text-warning { color: rgba(var(--sl-warning-text-rgb)", self.css)


PAGE_CSS = [
    "static/css/pages/activity-detail.css",
    "static/css/layouts/page-header.css",
    "static/css/components/empty-states.css",
    "static/css/components/cards.css",
]
PAGE_TEMPLATES = [
    "core/templates/activities/activity_map.html",
    "core/templates/admin/skiarea_network_upload.html",
]
# Theme-independent fills: map data colours in the legend
FIXED_COLOUR_SELECTORS = (".legend-line",)
COLOUR_PROPERTY = re.compile(r"^(color|background(-color)?|border(-(top|right|bottom|left))?(-color)?)$")
LITERAL_COLOUR = re.compile(r"#[0-9a-fA-F]{3,8}\b|\b(white|black)\b|rgba?\(")


def literal_colours(css):
    """Return 'selector { property: value }' for every hard-coded colour outside FIXED_COLOUR_SELECTORS."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    found = []
    for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
        selector = " ".join(selector.split())
        if all(part.strip().startswith(FIXED_COLOUR_SELECTORS) for part in selector.split(",")):
            continue
        for declaration in body.split(";"):
            prop, _, value = declaration.partition(":")
            if COLOUR_PROPERTY.match(prop.strip()) and LITERAL_COLOUR.search(value):
                found.append("%s { %s: %s }" % (selector, prop.strip(), value.strip()))
    return found


class PageCssTokenTests(SimpleTestCase):
    def read(self, path):
        return (Path(settings.BASE_DIR) / path).read_text()

    def test_page_stylesheets_use_tokens(self):
        for path in PAGE_CSS:
            with self.subTest(path=path):
                self.assertEqual(literal_colours(self.read(path)), [])

    def test_template_styles_use_tokens(self):
        for path in PAGE_TEMPLATES:
            with self.subTest(path=path):
                style = re.search(r"<style>(.*?)</style>", self.read(path), re.S)
                self.assertIsNotNone(style)
                self.assertEqual(literal_colours(style.group(1)), [])

    def test_leaflet_and_stats_boxes_set_text_colour(self):
        css = self.read("core/templates/activities/activity_map.html")
        for selector in [".map-legend", ".stats-container"]:
            body = re.search(re.escape(selector) + r"\s*\{([^{}]*)\}", css).group(1)
            self.assertRegex(body, r"(?<![\w-])color:\s*var\(--sl-text-primary\)", selector)

    def test_activity_map_stat_values_have_no_inline_colour(self):
        # Popup markup in the page script is left alone: Leaflet popups are white in both themes.
        html = self.read("core/templates/activities/activity_map.html")
        tags = re.findall(r'<div class="stat-value[^>]*>', html)
        self.assertEqual(len(tags), 4)
        self.assertEqual([tag for tag in tags if "style=" in tag], [])

    def rule(self, css, selector):
        return re.search(r"(?m)^\s*" + re.escape(selector) + r"\s*\{([^{}]*)\}", css).group(1)

    def test_border_and_background_differ(self):
        for path, selector in [
            ("static/css/components/empty-states.css", ".empty-state"),
            ("core/templates/admin/skiarea_network_upload.html", ".format-info"),
        ]:
            with self.subTest(selector=selector):
                body = self.rule(self.read(path), selector)
                background = re.search(r"background:\s*var\((--[\w-]+)\)", body).group(1)
                border = re.search(r"border:[^;]*var\((--[\w-]+)\)", body).group(1)
                self.assertNotEqual(background, border)

    def test_stats_summary_gradient_ends_differ_in_both_themes(self):
        body = self.rule(self.read("static/css/layouts/page-header.css"), ".stats-summary")
        start, end = re.findall(r"var\((--[\w-]+)\)", re.search(r"linear-gradient\((.*?)\);", body).group(1))
        for theme, tokens in theme_tokens().items():
            with self.subTest(theme=theme):
                self.assertNotEqual(lookup(start, tokens), lookup(end, tokens))
