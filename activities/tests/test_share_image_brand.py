"""Both share images carry the Slopelog mark and name."""

from datetime import timedelta
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.gis.geos import LineString, Point
from django.test import override_settings
from django.urls import reverse
from PIL import ImageChops

from activities.models import Lap, LiftRide, PisteRide
from activities.tests.test_ski_days import SkiDaysBase
from activities.utils import image_generator
from activities.utils.image_generator import Image, ImageDraw
from osm.models import Aerialway, Piste, Way

WHITE = (255, 255, 255)
YELLOW = (255, 208, 51)


def render(create):
    """The image made by ``create`` and its ``ImageDraw.text`` calls as ((x, y), text, keywords)."""
    drawn = []
    real_text = ImageDraw.ImageDraw.text

    def record(draw, xy, text, *args, **kwargs):
        drawn.append((xy, text, kwargs))
        return real_text(draw, xy, text, *args, **kwargs)

    with mock.patch.object(ImageDraw.ImageDraw, "text", record):
        image = create()
    return image, drawn


class BrandAssertions:
    def assert_brand(self, image, drawn, text, middle_y, mark_height, font_size, background):
        """``text`` is drawn once, with the mark left of it and the two centred together."""
        calls = [call for call in drawn if call[1] == text]
        self.assertEqual(len(calls), 1)
        (x, y), _, kwargs = calls[0]
        self.assertEqual((y, kwargs["anchor"], kwargs["fill"]), (middle_y, "lm", WHITE))
        self.assertEqual(kwargs["font"].size, font_size)
        self.assertEqual(kwargs["font"].getname()[1], "Bold")

        mark = Image.open(settings.BASE_DIR / "static" / "brand" / "mark-dark.png").convert("RGBA")
        width = round(mark.width * mark_height / mark.height)
        mark = mark.resize((width, mark_height), Image.Resampling.LANCZOS)
        left, top = x - 20 - width, middle_y - mark_height // 2
        box = (left, top, left + width, top + mark_height)
        # Pasted with its own mask: the background shows through, and there is no box around it
        expected = Image.new("RGB", (width, mark_height), background)
        expected.paste(mark, (0, 0), mark)
        crop = image.crop(box)
        self.assertEqual(crop.tobytes(), expected.tobytes())
        self.assertEqual(crop.getpixel((0, 0)), background)
        self.assertTrue(
            any(max(abs(a - b) for a, b in zip(colour, YELLOW)) < 8 for _, colour in crop.getcolors(1 << 16))
        )

        # What is visible on the two lines' band is centred on the image
        band = image.crop((0, top, image.width, top + mark_height))
        plain = Image.new("RGB", band.size, background)
        ink_left, _, ink_right, _ = ImageChops.difference(band, plain).getbbox()
        self.assertAlmostEqual((ink_left + ink_right) / 2, image.width / 2, delta=2)
        return box


class DayImageBrandTests(BrandAssertions, SkiDaysBase):
    def setUp(self):
        super().setUp()
        line = LineString((7.1, 46.5), (7.11, 46.51), srid=4326)
        self.activity = self.add(2026, 1, 10, 9, timezone="Europe/Zurich", geom=line)

    def render(self):
        return render(lambda: image_generator.create_shareable_image(self.activity))

    def fill_lists(self):
        """Six lifts and six pistes, so each column has its five rows and "Other"."""
        when = self.activity.start_time
        lap = Lap.objects.create(
            activity=self.activity,
            lap_index=0,
            timestamp=when,
            start_time=when,
            start_position=Point(7.1, 46.5, srid=4326),
            end_position=Point(7.11, 46.5, srid=4326),
            total_elapsed_time=timedelta(minutes=10),
            total_timer_time=timedelta(minutes=10),
            total_distance=1000,
        )
        line = LineString((7.1, 46.5), (7.11, 46.5), srid=4326)
        for index in range(6):
            lift = Aerialway.objects.create(name=f"Lift {index}", aerialway="chair_lift", geom=line)
            LiftRide.objects.create(lap=lap, aerialway=lift, timestamp=when)
            way = Way.objects.create(osm_id=index + 1)
            piste = Piste.objects.create(way=way, name=f"Piste {index}", geom=line)
            PisteRide.objects.create(lap=lap, piste=piste, timestamp=when)

    def test_mark_and_address(self):
        image, drawn = self.render()

        background = image_generator.hex_to_rgb(image_generator.COLOR_BG)
        self.assert_brand(image, drawn, "slopelog.com", 1866, 64, 48, background)
        self.assertNotIn("SlopeLog.com", [text for _, text, _ in drawn])

    def test_full_lists_end_above_the_mark(self):
        self.fill_lists()

        image, drawn = self.render()

        background = image_generator.hex_to_rgb(image_generator.COLOR_BG)
        box = self.assert_brand(image, drawn, "slopelog.com", 1866, 64, 48, background)
        measure = ImageDraw.Draw(image)
        others = [call for call in drawn if call[1] in ("1× Other lifts", "1× Other pistes")]
        self.assertEqual(len(others), 2)
        for xy, text, kwargs in others:
            bottom = measure.textbbox(xy, text, font=kwargs["font"], anchor=kwargs["anchor"])[3]
            self.assertLess(bottom, box[1])

    def test_a_missing_mark_is_an_error(self):
        with override_settings(BASE_DIR=Path("/nonexistent")), self.assertRaises(FileNotFoundError):
            image_generator.create_shareable_image(self.activity)


class SeasonImageBrandTests(BrandAssertions, SkiDaysBase):
    def setUp(self):
        super().setUp()
        self.add(2026, 1, 10, 9, device_name="suunto 34")

    def render(self):
        url = reverse("generate_season_share_image", args=["2025-2026"])
        real = image_generator.create_season_share_image
        images = []

        def create(*args, **kwargs):
            images.append(real(*args, **kwargs))
            return images[-1]

        def request():
            with mock.patch.object(image_generator, "create_season_share_image", create):
                self.assertEqual(self.client.get(url).status_code, 200)
            return images[0]

        return render(request)

    def test_mark_and_name(self):
        image, drawn = self.render()

        background = image_generator.hex_to_rgb(image_generator.COLOR_SEASON_BG)
        self.assert_brand(image, drawn, "Slopelog", 80, 84, 68, background)
        self.assertNotIn("SlopeLog", [text for _, text, _ in drawn])

    def test_no_triangle_and_the_rest_stays(self):
        image, drawn = self.render()

        # The triangle and the old name were in the accent colour, below the stripe at the very top
        accent = image_generator.hex_to_rgb(image_generator.COLOR_SEASON_ACCENT)
        head = image.crop((0, 6, image.width, 140))
        self.assertNotIn(accent, [colour for _, colour in head.getcolors(1 << 16)])
        self.assertFalse(hasattr(image_generator, "_draw_mountain_icon"))
        self.assertEqual(
            [(xy, text) for xy, text, _ in drawn[1:4]],
            [
                ((540, 148), "S E A S O N   R E C A P"),
                ((540, 200), "2025 · 2026"),
                ((540, 308), "Jul 2025  –  Jun 2026"),
            ],
        )
