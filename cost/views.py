from django.shortcuts import render
from django.db.models import Sum
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect
from .forms import SeasonPassForm
from .models import SeasonPass
import logging
from osm.models import SkiAreaNetwork
from django.db.models.functions import Round
from core.premium import premium_required
from django.views.decorators.http import require_POST

logger = logging.getLogger(__name__)


@login_required
@premium_required
def cost_home(request):

    logger.debug(request)

    if request.method == "POST":
        form = SeasonPassForm(request.POST)
        logger.debug(form)
        if form.is_valid():
            pass_form = form.save(commit=False)
            pass_form.user = request.user
            pass_form.save()
            return redirect("cost_home")
        else:
            logger.debug(form.errors)
            message = "There were errors in your form. Please correct them."

    passes = SeasonPass.objects.filter(user=request.user).order_by("-valid_until")

    context = {
        "passes": passes,
        "networks_dropdown": SkiAreaNetwork.objects.all().order_by("name"),
        "message": message if "message" in locals() else None,
        "form": SeasonPassForm(),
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
    return redirect("home")
