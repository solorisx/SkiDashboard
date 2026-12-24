"""Where "Back to settings" leads on the account pages. Decided by the user alone, never by a parameter."""

from django import template
from django.urls import reverse

from core.new_client import client_enabled_for

register = template.Library()


@register.simple_tag(takes_context=True)
def settings_path(context):
    return "/app/settings" if client_enabled_for(context["request"].user) else reverse("profile_management")
