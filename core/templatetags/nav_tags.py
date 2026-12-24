from allauth.account.adapter import get_adapter
from django import template

from core.new_client import client_enabled_for

register = template.Library()

# URL name -> navigation section, shared by the sidebar and the tab bar.
NAV_SECTIONS = {
    "home": "home",
    "activity_list": "activities",
    "activity_detail": "activities",
    "activity_upload": "upload",
    "trip_list": "trips",
    "trip_detail": "trips",
    "activity_insights": "insights",
    "activity_insights_season": "insights",
    "lift_insights": "lift_insights",
    "lift_insights_season": "lift_insights",
    "piste_insights": "piste_insights",
    "piste_insights_season": "piste_insights",
    "lift_ride_list": "lift_statistics",
    "lift_ride_list_all": "lift_statistics",
    "lift_ride_list_year": "lift_statistics",
    "lift_ride_list_season": "lift_statistics",
    "lift_ride_list_season_all": "lift_statistics",
    "skiarea_detail": "ski_areas",
    "skiarea_detail_season": "ski_areas",
    "ski_area_completeness_all": "ski_areas",
    "ski_area_completeness_all_season": "ski_areas",
    "ski_area_completeness_detail": "ski_areas",
    "ski_area_completeness_detail_season": "ski_areas",
    "ski_area_piste_completeness_all": "ski_areas",
    "ski_area_piste_completeness_all_season": "ski_areas",
    "ski_area_piste_completeness_detail": "ski_areas",
    "ski_area_piste_completeness_detail_season": "ski_areas",
    "cost": "season_passes",
    "cost_home": "season_passes",
    "season_pass_detail": "season_passes",
}


@register.simple_tag(takes_context=True)
def nav_section(context):
    """Return the navigation section of the current page, or "" if it has none."""
    match = getattr(context.get("request"), "resolver_match", None)
    return NAV_SECTIONS.get(match.url_name, "") if match else ""


register.filter("has_new_client", client_enabled_for)


@register.filter
def own_url(url):
    """``url`` if allauth would redirect there, else the start page."""
    try:
        return url if url and get_adapter().is_safe_url(url) else "/"
    except ValueError:  # not an address at all
        return "/"
