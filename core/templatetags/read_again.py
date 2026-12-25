from django import template

from activities.reprocess_campaign import read_again

register = template.Library()


@register.simple_tag(takes_context=True)
def days_read_again(context) -> bool:
    """Whether the page's user is told that their days were read again."""
    user = context["request"].user
    return user.is_authenticated and read_again(user)
