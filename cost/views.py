from django.shortcuts import render
from django.db.models import Count, Sum
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.http import HttpResponse, JsonResponse
from django.views.generic import View
from django.shortcuts import get_object_or_404, redirect
from .forms import SeasonPassAPIForm, SeasonPassForm
from .models import SeasonPass
import json
import logging
from osm.models import SkiAreaNetwork
from activities.models import Activity
from activities.utils.seasons import get_season_dates
from django.db.models.functions import Round
from core.premium import is_premium_user, premium_required
from django.views.decorators.http import require_POST

logger = logging.getLogger(__name__)


@login_required
@premium_required
def cost_home(request):

    passes = SeasonPass.objects.filter(user=request.user).select_related("user__userprofile").order_by("-valid_until")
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


class SeasonPassAPI(LoginRequiredMixin, View):
    """
    API endpoint to get, create, update, or delete a season pass.
    Requires an active Premium subscription.
    """

    def _check_premium(self, request):
        if not is_premium_user(request.user):
            return JsonResponse({"error": "Season pass tracking requires a Premium membership."}, status=403)
        return None

    def _read_payload(self, request):
        """The JSON object in the request body as form data, or None if there is no such object."""
        try:
            data = json.loads(request.body)
        except (ValueError, RecursionError):
            return None
        if not isinstance(data, dict):
            return None
        # Form fields expect text: a number or a list sent as a date would otherwise raise
        return {key: value if value is None or isinstance(value, str) else str(value) for key, value in data.items()}

    def _save(self, request, season_pass, status):
        data = self._read_payload(request)
        if data is None:
            return JsonResponse({"errors": {"__all__": ["The request is not valid JSON."]}}, status=400)
        logger.debug("Received season pass fields: %s", sorted(data))
        form = SeasonPassAPIForm(data, instance=season_pass)
        if not form.is_valid():
            return JsonResponse({"errors": form.errors}, status=400)
        form.save()
        return HttpResponse(status=status)

    def post(self, request, season_pass_id=None):
        # A new pass has no id yet; both addresses lead here
        if season_pass_id is not None:
            return self.http_method_not_allowed(request)
        err = self._check_premium(request)
        if err:
            return err
        return self._save(request, SeasonPass(user=request.user), status=201)

    def patch(self, request, season_pass_id=None):
        if season_pass_id is None:
            return self.http_method_not_allowed(request)
        err = self._check_premium(request)
        if err:
            return err
        season_pass = SeasonPass.objects.filter(id=season_pass_id, user=request.user).first()
        if not season_pass:
            return JsonResponse({"error": "Season pass not found or does not belong to user."}, status=404)
        return self._save(request, season_pass, status=204)

    def delete(self, request, season_pass_id=None):
        if season_pass_id is None:
            return self.http_method_not_allowed(request)
        err = self._check_premium(request)
        if err:
            return err
        season_pass = SeasonPass.objects.filter(id=season_pass_id, user=request.user).first()
        if not season_pass:
            return JsonResponse({"error": "Season pass not found or does not belong to user."}, status=404)
        season_pass.delete()
        return HttpResponse(status=204)
