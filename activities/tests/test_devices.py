from django.test import SimpleTestCase

from activities.devices import is_garmin, shown_device


class ShownDevice(SimpleTestCase):
    def check(self, cases):
        for stored, shown in cases.items():
            with self.subTest(stored=stored):
                self.assertEqual(shown_device(stored), shown)

    def test_a_garmin_with_its_model(self):
        self.check(
            {
                "Garmin fēnix 6X": "Garmin fēnix 6X",
                "garmin fr745": "Garmin fr745",
                "GARMIN Forerunner 955": "Garmin Forerunner 955",
                "garmin edge_530": "Garmin edge 530",
                " garmin \t fenix\n7 ": "Garmin fenix 7",
                "garmin_fenix6": "Garmin fenix6",
            }
        )

    def test_a_garmin_without_a_model(self):
        self.check(
            dict.fromkeys(
                (
                    "garmin",
                    "Garmin",
                    "garmin 9999",
                    "Garmin Connect",
                    "Garmin Connect Mobile",
                    "Garmin Desktop App",
                    "garmin basecamp",
                    "Garmin International",
                ),
                "Garmin",
            )
        )

    def test_no_device(self):
        self.check(
            dict.fromkeys(
                (
                    None,
                    "",
                    "   ",
                    "_",
                    "1234",
                    "12.5 - 3",
                    "StravaGPX",
                    "My GPX Tool",
                    "GPSBabel 1.8",
                    "http://example.org",
                    "Tracker.com",
                    "Slopelog",
                    "slopelog export",
                    "strava",
                    "Strava 2",
                    "development",
                    "Development 1",
                )
            )
        )

    def test_a_maker_in_lower_case(self):
        self.check({"suunto 34": "Suunto", "suunto": "Suunto", "polar 1.5": "Polar", "coros_12": "Coros"})

    def test_anything_else_as_stored(self):
        self.check(
            {
                name: name
                for name in (
                    "Suunto 9",
                    "Apple Watch Series 9",
                    "Strava iPhone App",
                    "iPhone",
                    "fr745",
                    "suunto vertical",
                    "Watch",
                )
            }
        )


class IsGarmin(SimpleTestCase):
    def test_garmin_devices(self):
        for name in ("Garmin fēnix 6X", "garmin", "garmin edge_530", "Garmin Connect"):
            with self.subTest(name=name):
                self.assertTrue(is_garmin(name))

    def test_other_devices(self):
        for name in (None, "", "StravaGPX", "suunto 34", "Apple Watch Series 9", "Garminette 2", "My Garmin"):
            with self.subTest(name=name):
                self.assertFalse(is_garmin(name))
