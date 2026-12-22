from django.shortcuts import render
from django.db.models import Count, Sum
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect
from .forms import SeasonPassForm
from .models import SeasonPass
import logging
from osm.models import SkiAreaNetwork
from activities.models import Activity
from activities.utils.seasons import get_season_dates
from django.db.models.functions import Round
from core.premium import premium_required
from django.views.decorators.http import require_POST

logger = logging.getLogger(__name__)


@login_required
@premium_required
def cost_home(request):

    passes = SeasonPass.objects.filter(user=request.user).order_by("-valid_until")
    season_start, season_end = get_season_dates(user=request.user)
    top_areas = (
        Activity.objects.filter(user=request.user, ski_area__name__isnull=False)
        .values("ski_area_id", "ski_area__name")
        .annotate(activity_count=Count("id"))
        .order_by("-activity_count", "ski_area__name")[:5]
    )

    context = {
        "passes": passes,
        "networks_dropdown": SkiAreaNetwork.objects.all().order_by("name"),
        "form": SeasonPassForm(),
        "season_start": season_start.date(),
        "season_end": season_end.date(),
        "top_areas": [{"id": row["ski_area_id"], "name": row["ski_area__name"]} for row in top_areas],
    }
    return render(request, "cost/cost_home.html", context)


@login_required
@premium_required
def season_pass_detail(request, pass_id):
    season_pass = get_object_or_404(SeasonPass, id=pass_id, user=request.user)
    activities = season_pass.covered_activities().order_by("-timestamp")

    activities = activities.annotate(total_distance_km=Round(Sum("total_distance") / 1000, 2))

    context = {
        "season_pass": season_pass,
        "activities": activities,
        "cost_per_day": season_pass.cost_per_day,
        "sum_cost": activities.aggregate(Sum("cost"))["cost__sum"],
        "sum_value": activities.aggregate(Sum("value"))["value__sum"],
    }

    return render(request, "cost/season_pass_detail.html", context)


@login_required
@premium_required
@require_POST
def delete_season_pass(request, pass_id):
    season_pass = get_object_or_404(SeasonPass, id=pass_id, user=request.user)
    season_pass.delete()
    return redirect("cost_home")
