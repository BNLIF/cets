"""#274: a person's name and mark in a template — ``names`` is
``people.names()``, read once by the view."""

from django import template

from django.utils.safestring import mark_safe

from explore import issues, people

register = template.Library()


@register.filter
def person(username, names):
    return people.name_of(username, names or {})


@register.filter
def mentions(html, names):
    """#275: a text already drawn (``clmd_block``), its @username's marked."""
    return mark_safe(issues.mentions_html(str(html), names or {}))


@register.filter
def initials(name):
    return people.initials(name)
