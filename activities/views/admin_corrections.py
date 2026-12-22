"""Staff-only download of the manual ride corrections (ADR-0011)."""

import csv
import json

from django.contrib.admin.views.decorators import staff_member_required
from django.http import HttpResponse
from django.views.decorators.http import require_GET

from activities.models import RideCorrection

COLUMNS = (
    "id",
    "created_at",
    "kind",
    "activity_id",
    "ski_area_id",
    "ride_id",
    "activity_version",
    "current_version",
    "parsed_on",
    "before",
    "after",
)


def _json(value):
    return "" if value is None else json.dumps(value)


@staff_member_required
@require_GET
def corrections_csv(request):
    """All corrections, oldest first; ids only, no names or email addresses."""
    response = HttpResponse(content_type="text/csv")
    response["Content-Disposition"] = 'attachment; filename="corrections.csv"'
    writer = csv.writer(response)
    writer.writerow(COLUMNS)
    corrections = (
        RideCorrection.objects.select_related("activity")
        .only(
            "created_at",
            "kind",
            "ride_id",
            "activity_version",
            "parsed_on",
            "before",
            "after",
            "activity__ski_area_id",
            "activity__version",
        )
        .order_by("created_at", "pk")
    )
    for correction in corrections.iterator():
        writer.writerow(
            (
                correction.pk,
                correction.created_at.isoformat(),
                correction.kind,
                correction.activity_id,
                correction.activity.ski_area_id,
                correction.ride_id,
                correction.activity_version,
                correction.activity.version,
                "" if correction.parsed_on is None else correction.parsed_on.isoformat(),
                _json(correction.before),
                _json(correction.after),
            )
        )
    return response
