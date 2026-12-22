"""Raw Strava JSON on the local disk, one file per activity, so that Strava days can be re-parsed offline.

The files hold GPS tracks, which are personal data: they are readable by their owner only and never belong
inside the project.
"""

import json
import os
import tempfile
from pathlib import Path

from django.conf import settings
from stravalib.model import DetailedActivity, Lap, Stream

FORMAT = 1


def is_inside_project(path):
    return Path(path).resolve().is_relative_to(Path(settings.BASE_DIR).resolve())


def cache_path(directory, strava_id):
    return Path(directory) / f"{int(strava_id)}.json"


def write_private_json(path, data):
    """Write ``data`` readable by the owner only; ``path`` never holds a partial file."""
    path = Path(path)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, suffix=".tmp")  # mkstemp creates it 0600
    try:
        with open(descriptor, "w", encoding="utf-8") as handle:
            json.dump(data, handle)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def write_payload(path, payload):
    """Write the payload of one activity, as ``write_private_json``."""
    write_private_json(path, {"format": FORMAT, **payload})


def load_payload(path):
    """``(activity, streams, laps)`` as the stravalib loaders would return them."""
    with open(path, encoding="utf-8") as handle:
        payload = json.load(handle)
    if payload.get("format") != FORMAT:
        raise ValueError("Unknown Strava cache format")
    return (
        DetailedActivity.model_validate(payload["detail"]),
        {name: Stream.model_validate(stream) for name, stream in payload["streams"].items()},
        [Lap.model_validate(lap) for lap in payload["laps"]],
    )
