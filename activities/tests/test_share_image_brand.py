"""Both share images carry the Slopelog mark and name."""

import io
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.gis.geos import LineString
from django.test import override_settings
from django.urls import reverse
from PIL import Image, ImageDraw

from activities.tests.test_ski_days import SkiDaysBase
from activities.utils import image_basics

YELLOW = (255, 208, 51)


def render(create):
    """What ``create`` returns and its ``ImageDraw.text`` calls as ((x, y), text, keywords)."""
    drawn = []
    real_text = ImageDraw.ImageDraw.text

    def record(draw, xy, text, *args, **kwargs):
        drawn.append((xy, text, kwargs))
        return real_text(draw, xy, text, *args, **kwargs)

    with mock.patch.object(ImageDraw.ImageDraw, "text", record):
        return create(), drawn


class BrandTests(SkiDaysBase):
    def setUp(self):
        super().setUp()
        line = LineString((7.1, 46.5), (7.11, 46.51), srid=4326)
        activity = self.add(2026, 1, 10, 9, timezone="Europe/Zurich", geom=line, device_name="suunto 34")
        self.urls = {
            "day": reverse("generate_share_image", args=[activity.pk]),
            "season": reverse("generate_season_share_image", args=["2025-2026"]),
        }

    def test_mark_and_name_at_the_top_left_and_the_address_at_the_foot(self):
        for picture, url in self.urls.items():
            with self.subTest(picture):
                response, drawn = render(lambda: self.client.get(url))
                image = Image.open(io.BytesIO(response.content)).convert("RGB")

                [((x, y), _, kwargs)] = [call for call in drawn if call[1] == "Slopelog"]
                self.assertEqual((y, kwargs["anchor"], kwargs["font"].size), (146, "lm", 42))
                self.assertEqual(kwargs["font"].getname()[1], "Bold")
                self.assertEqual(kwargs["fill"], image_basics.hex_to_rgb(image_basics.COLOR_TEXT))
                mark = Image.open(settings.BASE_DIR / "static" / "brand" / "mark-dark.png").convert("RGBA")
                width = round(mark.width * 72 / mark.height)
                self.assertEqual(x, 84 + width + 20)
                # Pasted with its own mask: the background shows through, and there is no box around it
                background = image_basics.hex_to_rgb(image_basics.COLOR_BG)
                expected = Image.new("RGB", (width, 72), background)
                mark = mark.resize((width, 72), Image.Resampling.LANCZOS)
                expected.paste(mark, (0, 0), mark)
                crop = image.crop((84, 110, 84 + width, 182))
                self.assertEqual(crop.tobytes(), expected.tobytes())
                self.assertEqual(crop.getpixel((0, 0)), background)
                colours = [colour for _, colour in crop.getcolors(1 << 16)]
                self.assertTrue(any(max(abs(a - b) for a, b in zip(colour, YELLOW)) < 8 for colour in colours))

                addresses = [(xy, kwargs) for xy, text, kwargs in drawn if text.lower() == "slopelog.com"]
                self.assertEqual(len(addresses), 1)
                [((x, y), kwargs)] = addresses
                self.assertEqual((x, kwargs["anchor"], kwargs["font"].getname()[1]), (996, "rm", "Bold"))
                self.assertGreater(y, 1800)
                self.assertNotIn("SlopeLog.com", [text for _, text, _ in drawn])

    def test_a_missing_mark_is_an_error(self):
        with override_settings(BASE_DIR=Path("/nonexistent")), self.assertRaises(FileNotFoundError):
            image_basics.draw_brand(image_basics.Picture())
