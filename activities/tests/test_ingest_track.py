from dataclasses import FrozenInstanceError
from datetime import datetime, timedelta, timezone

from django.test import SimpleTestCase

from activities.ingest import ActivityAdapter, Track, TrackPoint, track_to_streams

T0 = datetime(2026, 1, 10, 9, 0, 0, tzinfo=timezone.utc)


def pt(seconds=0, lat=46.0, lon=7.0, altitude=2000.0, **kwargs):
    return TrackPoint(time=T0 + timedelta(seconds=seconds), lat=lat, lon=lon, altitude=altitude, **kwargs)


class TrackPointTests(SimpleTestCase):
    def test_frozen_and_slotted(self):
        p = pt()
        with self.assertRaises(FrozenInstanceError):
            p.lat = 1.0
        self.assertFalse(hasattr(p, "__dict__"))

    def test_optional_fields_default_to_none(self):
        p = TrackPoint(time=T0, lat=1.0, lon=2.0)
        self.assertIsNone(p.altitude)
        self.assertIsNone(p.distance)
        self.assertIsNone(p.speed)
        self.assertIsNone(p.heart_rate)

    def test_validation(self):
        with self.assertRaises(ValueError):
            TrackPoint(time=datetime(2026, 1, 1), lat=0, lon=0)
        for lat in (-90.1, 90.1):
            with self.assertRaises(ValueError):
                pt(lat=lat)
        for lon in (-180.1, 180.1):
            with self.assertRaises(ValueError):
                pt(lon=lon)
        pt(lat=90, lon=-180)  # boundaries are valid


class TrackTests(SimpleTestCase):
    def test_properties(self):
        track = Track(provider="file", external_id="abc", points=[pt(0), pt(60)], timezone="Europe/Zurich")
        self.assertEqual(len(track), 2)
        self.assertEqual(track.start_time, T0)
        self.assertEqual(track.end_time, T0 + timedelta(seconds=60))
        self.assertEqual(track.duration, timedelta(seconds=60))
        self.assertEqual(track.device, {})

    def test_empty_track(self):
        track = Track(provider="file", external_id=None)
        self.assertEqual(len(track), 0)
        self.assertIsNone(track.start_time)
        self.assertIsNone(track.end_time)
        self.assertIsNone(track.duration)

    def test_times_going_backwards_raise(self):
        with self.assertRaises(ValueError):
            Track(provider="file", external_id=None, points=[pt(10), pt(5)])

    def test_extend_adds_and_drops_overlap(self):
        track = Track(provider="live", external_id="x", points=[pt(0), pt(10)])
        added = track.extend([pt(5), pt(10), pt(20), pt(30)])
        self.assertEqual(added, 2)
        self.assertEqual(len(track), 4)
        self.assertEqual(track.end_time, T0 + timedelta(seconds=30))

    def test_extend_empty_track_and_retry(self):
        track = Track(provider="live", external_id="x")
        batch = [pt(0), pt(10)]
        self.assertEqual(track.extend(batch), 2)
        self.assertEqual(track.extend(batch), 0)

    def test_extend_invalid_raises_and_leaves_track_unchanged(self):
        track = Track(provider="live", external_id="x", points=[pt(0)])
        with self.assertRaises(ValueError):
            track.extend([pt(20), pt(15)])
        self.assertEqual(len(track), 1)


class TrackToStreamsTests(SimpleTestCase):
    def test_shapes_and_values(self):
        track = Track(
            provider="file",
            external_id="a",
            points=[pt(0, 46.0, 7.0, 2000), pt(5, 46.001, 7.0, 1990), pt(12, 46.002, 7.0, 1975)],
        )
        streams = track_to_streams(track)
        self.assertEqual(set(streams), {"time", "latlng", "distance", "altitude"})
        for stream in streams.values():
            self.assertEqual(len(stream.data), 3)
        self.assertEqual(streams["time"].data, [0, 5, 12])
        self.assertEqual(streams["latlng"].data[1], [46.001, 7.0])
        self.assertEqual(streams["altitude"].data, [2000, 1990, 1975])

    def test_haversine_distance_fallback(self):
        # 0.001 degrees of latitude is ~111.19 m
        track = Track(provider="file", external_id="a", points=[pt(0, 46.0), pt(5, 46.001)])
        distance = track_to_streams(track)["distance"].data
        self.assertEqual(distance[0], 0)
        self.assertAlmostEqual(distance[1], 111.19, delta=1)

    def test_distance_taken_from_points_when_complete(self):
        track = Track(provider="file", external_id="a", points=[pt(0, distance=0.0), pt(5, 46.001, distance=500.0)])
        self.assertEqual(track_to_streams(track)["distance"].data, [0.0, 500.0])

    def test_partial_distance_uses_haversine(self):
        track = Track(provider="file", external_id="a", points=[pt(0, distance=0.0), pt(5, 46.001)])
        self.assertAlmostEqual(track_to_streams(track)["distance"].data[1], 111.19, delta=1)

    def test_too_few_points(self):
        for points in ([], [pt(0)]):
            with self.assertRaises(ValueError):
                track_to_streams(Track(provider="file", external_id="a", points=points))

    def test_missing_altitude(self):
        track = Track(provider="file", external_id="a", points=[pt(0), pt(5, altitude=None)])
        with self.assertRaises(ValueError):
            track_to_streams(track)


class ActivityAdapterTests(SimpleTestCase):
    def test_runtime_checkable(self):
        class Dummy:
            provider = "dummy"

            def fetch(self, user, external_id):
                return Track(provider=self.provider, external_id=external_id)

        self.assertIsInstance(Dummy(), ActivityAdapter)
        self.assertNotIsInstance(object(), ActivityAdapter)
