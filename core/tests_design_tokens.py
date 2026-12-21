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
PAIRS = [(t, s) for t in TEXT_TOKENS for s in SURFACES] + [("#ffffff", "--sl-btn-primary-bg")]

HEX = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
VAR = re.compile(r"^var\(\s*(--[\w-]+)\s*\)$")
LIGHT_SELECTOR = ":root"
DARK_SELECTOR = 'html.dark,\n[data-bs-theme="dark"]'


def parse_block(css, selector):
    start = css.index(selector + " {")
    body = css[css.index("{", start) + 1 : css.index("\n}", start)]
    body = re.sub(r"/\*.*?\*/", "", body, flags=re.S)
    return dict(re.findall(r"(--[\w-]+)\s*:\s*([^;]+);", body))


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
    css = TOKENS_CSS.read_text()
    light = parse_block(css, LIGHT_SELECTOR)
    dark = {**light, **parse_block(css, DARK_SELECTOR)}
    return {"light": light, "dark": dark}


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
            "--sl-chart-1": "#0ea5e9",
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
        # allowed literals: white button text on the dark primary background
        stripped = stripped.replace("#fff", "")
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
        ]:
            self.assertIn(sel, self.css)

    def test_head_loads_after_tokens_and_old_overrides_gone(self):
        head = (Path(settings.BASE_DIR) / "core/templates/base/head.html").read_text()
        self.assertLess(head.index("design-tokens.css"), head.index("bootstrap-tokens.css"))
        self.assertLess(head.index("bootstrap.min.css"), head.index("bootstrap-tokens.css"))
        self.assertNotIn("html.dark .text-muted", head)
        self.assertNotIn("rgba(14, 165, 233", head)
        self.assertIn("--bs-focus-ring-color", head)
