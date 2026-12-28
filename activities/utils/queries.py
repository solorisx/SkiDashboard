from django.db.models import Count, IntegerField, OuterRef, Prefetch, Q, Subquery
from django.db.models.functions import Coalesce
from .seasons import aware_limits, parse_season_string


def get_filter_query(request, season):
    """Build filter query for activities based on season parameter."""
    filter_query = Q()

    if season:
        start_date, end_date = aware_limits(*parse_season_string(season, request.user), request.user)
        filter_query = Q(timestamp__range=(start_date, end_date))

    return filter_query


def get_user_activities_base_query(user):
    """Get base queryset for user activities with common optimizations."""
    from activities.badges import shown
    from activities.models import Activity, ActivityBadge

    # A subquery, not Count("badges"): a join would repeat each activity once per badge in later values() groupings
    badge_count = (
        ActivityBadge.objects.filter(shown(), activity=OuterRef("pk"))
        .values("activity")
        .annotate(count=Count("pk"))
        .values("count")
    )

    return (
        Activity.objects.filter(user=user)
        .select_related("ski_area", "user", "user__userprofile")
        .prefetch_related(
            Prefetch(
                "badges",
                queryset=ActivityBadge.objects.filter(shown()).select_related("badge").order_by("badge__sort_key"),
            )
        )
        .annotate(badge_count=Coalesce(Subquery(badge_count, output_field=IntegerField()), 0))
    )
