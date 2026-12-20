"""#274: a person's name and mark in a template — ``names`` is
``people.names()``, read once by the view."""

from django import template

from explore import people

register = template.Library()


@register.filter
def person(username, names):
    return people.name_of(username, names or {})


@register.filter
def initials(name):
    return people.initials(name)
