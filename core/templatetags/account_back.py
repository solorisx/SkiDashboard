"""Where "Back to settings" leads on the account pages, and "Cancel" on the question before them.

Only fixed pages of this site: an address from a parameter is never used, only compared.
"""

from django import template
from django.urls import reverse

from core.confirm_first import CLIENT_CONNECT_PAGES
from core.new_client import client_enabled_for

register = template.Library()


@register.simple_tag(takes_context=True)
def settings_path(context):
    return "/app/settings" if client_enabled_for(context["request"].user) else reverse("profile_management")


@register.simple_tag(takes_context=True)
def cancel_path(context):
    """Back to the "Connect" button that led to the question, else to the settings."""
    came_from = context.get("redirect_field_value")
    if came_from == reverse("strava-connection"):
        return came_from
    settings_page = settings_path(context)
    if settings_page == "/app/settings" and came_from in CLIENT_CONNECT_PAGES:
        return came_from
    return settings_page
