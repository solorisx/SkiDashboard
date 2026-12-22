"""Compares the parser's output for synthetic ski days with committed results. See README.md."""

import json
import os
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase

from activities.activity_parser import ActivityParser, ProfileManager, process_track, sync_strava_activity
from activities.ingest.track import track_to_streams
from activities.models import ActivityPisteSegment, LiftRide, PisteRide

from .resort import build_resort
from .tracks import day

EXPECTED = Path(__file__).parent / "expected"
UPDATE = os.environ.get("REGRESSION_UPDATE") == "1"
TOLERANCES = {"total_distance": 1.0, "total_descent": 1.0, "total_ascent": 1.0, "avg_speed": 0.1}

# Defects visible in today's expected results; they are written into the JSON files
_NOISE = "#164: descent and ascent include raw altitude noise"
_BUFFER = "#162: wide buffer counts pistes that were not skied"
_TWIN_PEAK = "#163: two equal altitude maxima at a summit split off an extra lap"
KNOWN = {
    "gondola_and_chair": [_BUFFER, _NOISE],
    "tbar_laps": [_BUFFER, _NOISE],
    "same_lift_twice": [_NOISE],
    "parallel_chairs": [
        "#161: Bravo West is ridden but Bravo East is reported (lift chosen by endpoints)",
        _TWIN_PEAK + "; the two laps overlap and a third Bravo ride is counted",
        _BUFFER,
        _NOISE,
    ],
    "recording_gap": ["#161: the gondola ride before the gap is lost (lifts chosen by lap endpoints)", _BUFFER, _NOISE],
    "lift_without_stations": ["#161: a lift without stations is never found", _NOISE],
    "two_areas": [_NOISE],
    "start_at_top": ["#163: first run lost", _NOISE],
    "short_vertical_laps": ["#163: laps under 100 m vertical are dropped (configured prominence ignored)"],
    "beside_lift_piste": [_TWIN_PEAK + "; the first run's lap has no lift ride", _BUFFER, _NOISE],
    "mid_station": [_NOISE],
    "device_laps": [
        "#211: 1 km device laps are taken as ski laps, so the second gondola ride is missed and ascent counts lift climbs",
        _NOISE,
    ],
}


def _strava_import(user, track):
    """Import ``track`` through the Strava path, with device laps every kilometre."""
    streams = track_to_streams(track)
    distance, altitude, time = (streams[key].data for key in ("distance", "altitude", "time"))
    starts = [0]
    for i, metres in enumerate(distance):
        if metres - distance[starts[-1]] >= 1000:
            starts.append(i)
    if starts[-1] != len(distance) - 1:
        starts.append(len(distance) - 1)

    laps = []
    for index, (start, end) in enumerate(zip(starts, starts[1:]), 1):
        seconds = time[end] - time[start]
        metres = distance[end] - distance[start]
        climbs = [b - a for a, b in zip(altitude[start:end], altitude[start + 1 : end + 1]) if b > a]
        laps.append(
            SimpleNamespace(
                lap_index=index,
                start_index=start,
                end_index=end,
                elapsed_time=seconds,
                moving_time=seconds,
                distance=metres,
                total_elevation_gain=sum(climbs),
                average_speed=metres / seconds,
                max_speed=None,
                average_heartrate=None,
                max_heartrate=None,
            )
        )

    seconds = track.duration.total_seconds()
    strava_activity = SimpleNamespace(
        type="AlpineSki",
        name="Synthetic day",
        start_date=track.start_time,
        start_date_local=(track.start_time + timedelta(hours=1)).replace(tzinfo=None),
        timezone="(GMT+01:00) Europe/Zurich",
        map=SimpleNamespace(summary_polyline=None),
        elapsed_time=seconds,
        moving_time=seconds,
        distance=distance[-1],
        total_elevation_gain=0.0,
        average_speed=distance[-1] / seconds,
        max_speed=None,
        calories=None,
        average_heartrate=None,
        max_heartrate=None,
        device_name=None,
    )
    with (
        patch("activities.activity_parser.load_activity", return_value=strava_activity),
        patch("activities.activity_parser.load_activity_streams", return_value=streams),
        patch("activities.activity_parser.load_activity_laps", return_value=laps),
    ):
        return sync_strava_activity(user, "1")


def _result(activity):
    """The parts of a parsed activity that the expected files record."""
    activity.refresh_from_db()
    laps = []
    for lap in activity.laps.order_by("lap_index"):
        lifts = LiftRide.objects.filter(lap=lap).select_related("aerialway").order_by("timestamp", "id")
        pistes = PisteRide.objects.filter(lap=lap).select_related("piste")
        laps.append(
            {
                "index": lap.lap_index,
                "start": lap.start_index_stream,
                "end": lap.end_index_stream,
                "lift_rides": [{"name": r.aerialway.name, "uphill": r.uphill} for r in lifts],
                # sorted: the parser's order within a lap is the database's row order
                "piste_rides": sorted(r.piste.name for r in pistes),
            }
        )
    return {
        "laps": laps,
        "total_distance": round(activity.total_distance, 1),
        "total_descent": round(float(activity.total_descent), 1),
        "total_ascent": round(float(activity.total_ascent), 1),
        "avg_speed": round(activity.avg_speed, 2),
        "segment_count": ActivityPisteSegment.objects.filter(activity=activity).count(),
    }


def _differences(expected, actual):
    """One line per difference, naming the lap or the day total."""
    lines = []
    for number in range(max(len(expected["laps"]), len(actual["laps"]))):
        old, new = (side["laps"][number] if number < len(side["laps"]) else None for side in (expected, actual))
        if old is None or new is None:
            lines.append(f"lap {number + 1}: expected {old}, actual {new}")
            continue
        lines += [
            f"lap {number + 1} {key}: expected {old[key]}, actual {new[key]}" for key in old if old[key] != new[key]
        ]
    for key in actual.keys() - {"laps"}:
        if abs(expected[key] - actual[key]) > TOLERANCES.get(key, 0):
            lines.append(f"{key}: expected {expected[key]}, actual {actual[key]}")
    return sorted(lines)


class ParserRegressionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        build_resort()

    def setUp(self):
        cache.clear()  # lift graphs are cached across parser instances
        for target, attribute in (
            (ActivityParser, "send_activity_summary_email"),
            (ActivityParser, "update_strava_description"),
            (ProfileManager, "notify_admin"),
        ):
            patcher = patch.object(target, attribute)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch("activities.activity_parser.assign_badges")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.user = get_user_model().objects.create_user("skier", "skier@example.com")

    def check(self, scenario, activity):
        actual = _result(activity)
        path = EXPECTED / f"{scenario}.json"
        if UPDATE:
            path.write_text(json.dumps({"known": KNOWN[scenario], **actual}, indent=2) + "\n")
            return
        expected = json.loads(path.read_text())
        self.assertEqual(expected.pop("known"), KNOWN[scenario], f"{scenario}: known list is out of date")
        differences = _differences(expected, actual)
        if differences:
            self.fail(f"{scenario} differs from expected/{path.name}:\n  " + "\n  ".join(differences))

    def run_day(self, scenario):
        self.check(scenario, process_track(self.user, day(scenario)))

    def test_gondola_and_chair(self):
        self.run_day("gondola_and_chair")

    def test_tbar_laps(self):
        self.run_day("tbar_laps")

    def test_same_lift_twice(self):
        self.run_day("same_lift_twice")

    def test_parallel_chairs(self):
        self.run_day("parallel_chairs")

    def test_recording_gap(self):
        self.run_day("recording_gap")

    def test_lift_without_stations(self):
        self.run_day("lift_without_stations")

    def test_two_areas(self):
        self.run_day("two_areas")

    def test_start_at_top(self):
        self.run_day("start_at_top")

    def test_short_vertical_laps(self):
        self.run_day("short_vertical_laps")

    def test_beside_lift_piste(self):
        self.run_day("beside_lift_piste")

    def test_mid_station(self):
        self.run_day("mid_station")

    def test_device_laps(self):
        self.check("device_laps", _strava_import(self.user, day("device_laps")))
